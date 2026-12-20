'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { execFileSync } = require('node:child_process');
const { performance } = require('node:perf_hooks');

const ROOT = path.resolve(__dirname, '..');
const ASSETS = path.join(ROOT, 'assets');
const JS_DIR = path.join(ASSETS, 'js');
const SERVER_PY = path.join(ROOT, 'comic_workbench', 'server.py');

const EXPECTED_JS = ['api.js', 'markdown.js', 'sidebar.js', 'chat.js', 'storyboard.js', 'gallery.js', 'publication.js', 'settings.js', 'app.js'];
const LINE_CAPS = {
  'index.html': 245,
  'style.css': 575,
  'js/api.js': 240,
  'js/markdown.js': 240,
  'js/sidebar.js': 360,
  'js/chat.js': 1370,
  'js/storyboard.js': 930,
  'js/gallery.js': 1010,
  'js/publication.js': 400,
  'js/settings.js': 380,
  'js/app.js': 440,
};

async function loadJsModule(filename) {
  const modPath = path.join(JS_DIR, filename);
  try {
    return await import(pathToFileURL(modPath).href);
  } catch {
    let src = fs.readFileSync(modPath, 'utf8');
    for (const dep of ['api.js', 'markdown.js']) {
      if (src.includes(`./${dep}`)) {
        const depSrc = fs.readFileSync(path.join(JS_DIR, dep), 'utf8');
        const depUrl = `data:text/javascript;base64,${Buffer.from(depSrc, 'utf8').toString('base64')}`;
        src = src.replace(new RegExp(`(['"])\\./${dep.replace('.', '\\.')}\\1`, 'g'), JSON.stringify(depUrl));
      }
    }
    return import(`data:text/javascript;base64,${Buffer.from(src, 'utf8').toString('base64')}`);
  }
}

const loadApiModule = () => loadJsModule('api.js');
const loadMarkdownModule = () => loadJsModule('markdown.js');
const loadChatModule = () => loadJsModule('chat.js');
const loadGalleryModule = () => loadJsModule('gallery.js');

test('parseSseChunk handles complete frames, comments, multiline data, and flush', async () => {
  const { parseSseChunk } = await loadApiModule();
  const raw = [
    ': connected\n\n',
    'id: 1\nevent: chat.delta\ndata: {"delta":"你好"}\n\n',
    ': ping\n\n',
    'id: 2\ndata: line-a\ndata: line-b\n\n',
    'id: 3\nevent: job.finished\ndata: {"status":"completed"}',
  ].join('');

  const step1 = parseSseChunk(raw, false);
  assert.equal(step1.events.length, 2);
  assert.deepEqual(step1.events[0], { id: '1', event: 'chat.delta', data: '{"delta":"你好"}' });
  assert.deepEqual(step1.events[1], { id: '2', event: 'message', data: 'line-a\nline-b' });
  assert.match(step1.rest, /job\.finished/);

  const step2 = parseSseChunk(step1.rest, true);
  assert.equal(step2.events.length, 1);
  assert.deepEqual(step2.events[0], { id: '3', event: 'job.finished', data: '{"status":"completed"}' });
  assert.equal(step2.rest, '');
});

test('parseSseChunk handles arbitrary byte/UTF-8/CRLF chunk boundaries', async () => {
  const { parseSseChunk } = await loadApiModule();
  const wire = Buffer.from(
    ': connected\r\n\r\n'
    + 'id: 10\r\nevent: chat.delta\r\ndata: {"delta":"漫画工作台：中文多字节测试🚀"}\r\n\r\n'
    + 'id: 11\r\nevent: page.adopted\r\ndata: {"page_key":"p1"}\r\n\r\n',
    'utf8',
  );

  for (const chunkSize of [1, 2, 3, 7, 13]) {
    const decoder = new TextDecoder('utf-8');
    let buf = '';
    const collected = [];
    for (let i = 0; i < wire.length; i += chunkSize) {
      buf += decoder.decode(wire.subarray(i, i + chunkSize), { stream: true });
      const parsed = parseSseChunk(buf, false);
      buf = parsed.rest;
      collected.push(...parsed.events);
    }
    buf += decoder.decode();
    collected.push(...parseSseChunk(buf, true).events);
    assert.equal(collected.length, 2, `failed at chunkSize=${chunkSize}`);
    assert.deepEqual(JSON.parse(collected[0].data), { delta: '漫画工作台：中文多字节测试🚀' });
    assert.deepEqual(JSON.parse(collected[1].data), { page_key: 'p1' });
  }
});

test('all server.py STATIC_FILES exist on disk and legacy 0.8.0 assets are removed', () => {
  const serverSrc = fs.readFileSync(SERVER_PY, 'utf8');
  assert.match(serverSrc, /"index\.html"/);
  assert.match(serverSrc, /"style\.css"/);
  for (const file of EXPECTED_JS) {
    const stem = file.replace(/\.js$/, '');
    assert.match(serverSrc, new RegExp(`"${stem}"`), `server.py missing ${file}`);
  }

  for (const [rel, cap] of Object.entries(LINE_CAPS)) {
    const full = path.join(ASSETS, rel);
    assert.ok(fs.existsSync(full), `Missing static asset: ${rel}`);
    const content = fs.readFileSync(full, 'utf8');
    assert.ok(content.trim().length > 0, `Empty static asset: ${rel}`);
    const lines = content.split('\n').length - (content.endsWith('\n') ? 1 : 0);
    assert.ok(lines <= cap, `${rel} has ${lines} lines, exceeding cap ${cap}`);
  }

  for (const legacy of ['studio.html', 'studio.js', 'studio.css', 'job_progress.js']) {
    assert.ok(!fs.existsSync(path.join(ASSETS, legacy)), `Legacy asset still present: ${legacy}`);
  }
  for (const kept of ['desktop_launcher.m', 'launch.command']) {
    assert.ok(fs.existsSync(path.join(ASSETS, kept)), `Launcher asset must remain: ${kept}`);
  }
});

test('index.html strictly complies with CSP and zero external dependencies', () => {
  const html = fs.readFileSync(path.join(ASSETS, 'index.html'), 'utf8');
  assert.ok(!/<style[\s>]/i.test(html), 'index.html must not contain <style> tags');
  assert.ok(!/\sstyle\s*=/i.test(html), 'index.html must not contain inline style attributes');
  assert.ok(!/\son[a-z]+\s*=/i.test(html), 'index.html must not contain inline event handlers');
  assert.ok(!/https?:\/\//i.test(html), 'index.html must not reference external URLs');

  const scripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)];
  assert.equal(scripts.length, 1, 'index.html must contain exactly one <script> tag');
  assert.match(scripts[0][1], /type="module"/);
  assert.match(scripts[0][1], /src="\/assets\/js\/app\.js"/);
  assert.equal(scripts[0][2].trim(), '', 'index.html must not contain inline script body');

  const links = [...html.matchAll(/<link\b([^>]*)>/gi)];
  assert.equal(links.length, 1);
  assert.match(links[0][1], /rel="stylesheet"/);
  assert.match(links[0][1], /href="\/assets\/style\.css"/);
});

test('all JS modules pass syntax check, XSS/CSP audit, and single-direction DAG', () => {
  const forbidden = [
    { re: /\binnerHTML\b/, name: 'innerHTML' },
    { re: /\bouterHTML\b/, name: 'outerHTML' },
    { re: /\binsertAdjacentHTML\b/, name: 'insertAdjacentHTML' },
    { re: /\bdocument\.write\b/, name: 'document.write' },
    { re: /\beval\s*\(/, name: 'eval()' },
    { re: /\bnew\s+Function\b/, name: 'new Function' },
    { re: /setAttribute\s*\(\s*['"]style['"]/, name: 'setAttribute("style")' },
    { re: /[?&]token=/, name: 'query string token' },
  ];

  for (const file of EXPECTED_JS) {
    const full = path.join(JS_DIR, file);
    const src = fs.readFileSync(full, 'utf8');
    execFileSync(process.execPath, ['--check', '--input-type=module'], { input: src, stdio: ['pipe', 'pipe', 'pipe'] });
    for (const rule of forbidden) {
      assert.ok(!rule.re.test(src), `${file} violates security rule: ${rule.name}`);
    }
    const imports = [...src.matchAll(/^\s*import\s+[\s\S]*?\s+from\s+['"]([^'"]+)['"]/gm)].map((m) => m[1]);
    if (file === 'api.js' || file === 'markdown.js') {
      assert.deepEqual(imports, [], `${file} must have zero imports`);
    } else if (file === 'chat.js') {
      assert.deepEqual([...imports].sort(), ['./api.js', './markdown.js'], 'chat.js may import only ./api.js and ./markdown.js');
    } else if (file !== 'app.js') {
      assert.deepEqual(imports, ['./api.js'], `${file} may import only ./api.js`);
    } else {
      for (const imp of imports) {
        assert.ok(imp.startsWith('./') && imp.endsWith('.js'), `app.js unexpected import: ${imp}`);
      }
    }
  }
});

function createMockDoc() {
  class MockNode {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.attrs = {};
      this.childNodes = [];
    }
    get firstChild() { return this.childNodes[0] || null; }
    appendChild(child) {
      if (child.nodeType === 11) {
        while (child.childNodes.length) this.childNodes.push(child.childNodes.shift());
      } else {
        this.childNodes.push(child);
      }
      return child;
    }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) this.childNodes.splice(idx, 1);
      return child;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    get textContent() {
      return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join('');
    }
  }
  const doc = {
    createDocumentFragment: () => new MockNode(11, '#fragment'),
    createElement: (tag) => { const n = new MockNode(1, tag); n.ownerDocument = doc; return n; },
    createTextNode: (text) => new MockNode(3, text),
  };
  return doc;
}

function serializeMock(node) {
  if (node.nodeType === 3) {
    return node.data.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }
  if (node.nodeType === 11) return node.childNodes.map(serializeMock).join('');
  const attrs = Object.entries(node.attrs)
    .map(([k, v]) => ` ${k}="${v.replace(/&/g, '&amp;').replace(/"/g, '&quot;')}"`)
    .join('');
  if (node.tag === 'br' || node.tag === 'hr') return `<${node.tag}${attrs}>`;
  return `<${node.tag}${attrs}>${node.childNodes.map(serializeMock).join('')}</${node.tag}>`;
}

function findElements(root, tag) {
  const out = [];
  for (const child of root.childNodes || []) {
    if (child.nodeType === 1) {
      if (!tag || child.tag === tag) out.push(child);
      out.push(...findElements(child, tag));
    }
  }
  return out;
}

test('markdown.js renders Chinese bold with CJK punctuation accurately', async () => {
  const { renderMarkdown } = await loadMarkdownModule();
  const doc = createMockDoc();
  const sample = [
    '我建议把主题定成 **《合上电脑以后，谁帮我盯着？》**。',
    '',
    '核心讲清 **怎么把一件会反复发生的事托付给 Agent**，也就是 **Always On** 的本质：第一页查清**这一次**，第二页交代**以后怎么办**。',
  ].join('\n');

  const frag = renderMarkdown(sample, doc);
  const strongs = findElements(frag, 'strong').map((n) => n.textContent);
  assert.deepEqual(strongs, [
    '《合上电脑以后，谁帮我盯着？》',
    '怎么把一件会反复发生的事托付给 Agent',
    'Always On',
    '这一次',
    '以后怎么办',
  ]);
  assert.ok(!frag.textContent.includes('**'), 'no raw ** markers should remain');
  assert.equal(
    serializeMock(frag),
    '<p>我建议把主题定成 <strong>《合上电脑以后，谁帮我盯着？》</strong>。</p>'
    + '<p>核心讲清 <strong>怎么把一件会反复发生的事托付给 Agent</strong>，也就是 <strong>Always On</strong> 的本质：第一页查清<strong>这一次</strong>，第二页交代<strong>以后怎么办</strong>。</p>',
  );
});

test('markdown.js renders blocks, lists, quotes, code, br, escapes, and italic safely', async () => {
  const { renderMarkdown } = await loadMarkdownModule();
  const doc = createMockDoc();
  const md = [
    '# 一级标题 **重点**',
    '## 二级标题',
    '### C#',
    '#### 四级标题',
    '',
    '第一行',
    '第二行带 *斜体*、2 * 3 = 6、空 **** 和转义 \\*不斜体\\* \\`非代码\\`',
    '',
    '> 引用中的 **加粗**',
    '> - 引用列表项',
    '',
    '---',
    '',
    '- 无序一 `**不是粗体**`',
    '* 无序二',
    '+ 无序三',
    '',
    '1. 第一步',
    '2. 第二步 ***粗斜体***',
    '',
    '```python',
    'def check(x):',
    '    return x ** 2',
    '```',
  ].join('\n');

  const frag = renderMarkdown(md, doc);
  assert.equal(findElements(frag, 'h1')[0].textContent, '一级标题 重点');
  assert.equal(findElements(frag, 'h2')[0].textContent, '二级标题');
  assert.equal(findElements(frag, 'h3')[0].textContent, 'C#');
  assert.equal(findElements(frag, 'h4')[0].textContent, '四级标题');
  assert.equal(findElements(frag, 'hr').length, 1);
  assert.equal(findElements(frag, 'br').length, 1);
  assert.equal(findElements(frag, 'blockquote').length, 1);
  assert.equal(findElements(frag, 'ul').length, 2); // one inside blockquote + one top-level
  assert.equal(findElements(frag, 'ol').length, 1);

  const inlineCodes = findElements(frag, 'code').filter((c) => c.textContent === '**不是粗体**');
  assert.equal(inlineCodes.length, 1);
  assert.equal(findElements(inlineCodes[0], 'strong').length, 0, '** inside inline code must not bold');

  const pres = findElements(frag, 'pre');
  assert.equal(pres.length, 1);
  assert.equal(pres[0].textContent, 'def check(x):\n    return x ** 2');

  const paraHtml = serializeMock(findElements(frag, 'p')[0]);
  assert.equal(
    paraHtml,
    '<p>第一行<br>第二行带 <em>斜体</em>、2 * 3 = 6、空 **** 和转义 *不斜体* `非代码`</p>',
  );
  assert.ok(serializeMock(frag).includes('<strong><em>粗斜体</em></strong>'));
});

test('markdown.js allows safe http(s) links and neutralizes XSS/unsafe schemes and raw HTML', async () => {
  const { renderMarkdown } = await loadMarkdownModule();
  const doc = createMockDoc();
  const md = [
    '安全链接：[查看 **文档**](https://example.com/a_(b)) 和 [旧站](HTTP://example.org/p)。',
    '',
    '危险链接：[点我](javascript:alert(1)) [大写](JAVASCRIPT:alert(2)) [数据](data:text/html,<script>alert(1)</script>) [脚本](vbscript:msgbox(1)) [本地](file:///etc/passwd) [相对](/api/settings)',
    '',
    '原始标签：<script>alert(1)</script> <img src=x onerror=alert(1)>',
  ].join('\n');

  const frag = renderMarkdown(md, doc);
  const links = findElements(frag, 'a');
  assert.equal(links.length, 2);
  assert.equal(links[0].getAttribute('href'), 'https://example.com/a_(b)');
  assert.equal(links[0].getAttribute('target'), '_blank');
  assert.equal(links[0].getAttribute('rel'), 'noopener noreferrer');
  assert.equal(findElements(links[0], 'strong')[0].textContent, '文档');
  assert.equal(links[1].getAttribute('href'), 'HTTP://example.org/p');

  assert.equal(findElements(frag, 'script').length, 0);
  assert.equal(findElements(frag, 'img').length, 0);
  assert.ok(frag.textContent.includes('[点我](javascript:alert(1))'));
  assert.ok(frag.textContent.includes('[数据](data:text/html,<script>alert(1)</script>)'));
  assert.ok(frag.textContent.includes('<script>alert(1)</script>'));
  assert.ok(frag.textContent.includes('<img src=x onerror=alert(1)>'));
});

test('markdown.js handles streaming unclosed markers and renderMarkdownInto updates cleanly', async () => {
  const { renderMarkdown, renderMarkdownInto } = await loadMarkdownModule();
  const doc = createMockDoc();

  const streamingCases = [
    '**未闭合',
    '**foo*',
    '*未闭合',
    '`未闭合',
    '[foo](ht',
    '```py\nx = 1',
  ];
  for (const text of streamingCases) {
    const frag = renderMarkdown(text, doc);
    assert.ok(frag.textContent.length > 0, `must not drop text for ${text}`);
  }
  assert.equal(serializeMock(renderMarkdown('**未闭合', doc)), '<p>**未闭合</p>');
  assert.equal(serializeMock(renderMarkdown('**foo*', doc)), '<p>**foo*</p>');
  assert.equal(serializeMock(renderMarkdown('`未闭合', doc)), '<p>`未闭合</p>');
  assert.equal(serializeMock(renderMarkdown('[foo](ht', doc)), '<p>[foo](ht</p>');
  assert.equal(serializeMock(renderMarkdown('```py\nx = 1', doc)), '<pre><code>x = 1</code></pre>');

  const container = doc.createElement('div');
  renderMarkdownInto(container, '**第一步', doc);
  assert.equal(serializeMock(container), '<div><p>**第一步</p></div>');
  renderMarkdownInto(container, '**第一步** 完成', doc);
  assert.equal(serializeMock(container), '<div><p><strong>第一步</strong> 完成</p></div>');
});

test('markdown.js keeps unclosed multi-backtick runs semantically consistent across scanners', async () => {
  const { renderMarkdown } = await loadMarkdownModule();
  const doc = createMockDoc();

  const boldFrag = renderMarkdown('**hello ``a**b` c**', doc);
  assert.equal(serializeMock(boldFrag), '<p><strong>hello ``a</strong>b` c**</p>');
  assert.equal(findElements(boldFrag, 'code').length, 0);

  const linkFrag = renderMarkdown('[hello ``a]b`(https://example.com) c](https://evil.test)', doc);
  assert.equal(findElements(linkFrag, 'a').length, 0, 'unclosed `` must not be split to forge a link');
  assert.equal(serializeMock(linkFrag), '<p>[hello ``a]b`(https://example.com) c](https://evil.test)</p>');
});

test('markdown.js stays linear and fast (<100ms) on pathological inputs', async () => {
  const { renderMarkdown } = await loadMarkdownModule();
  const doc = createMockDoc();

  const cases = [
    ['heading spaces', `# ${' '.repeat(15000)}`],
    ['unmatched italic stars', '*a '.repeat(3333)],
    ['unmatched bold stars', '**a '.repeat(2500)],
    ['unmatched brackets', '['.repeat(10000)],
    ['unmatched brackets+parens', `${'['.repeat(5000)}](${'('.repeat(5000)}`],
    ['brackets+backticks', '['.repeat(500) + '`'.repeat(500)],
    ['brackets+varying backticks', '['.repeat(1000) + Array.from({ length: 100 }, (_, i) => `${'`'.repeat(i + 1)}a`).join('')],
    ['unmatched strikethrough', '~~a '.repeat(3000)],
    ['many pipe rows', `${'| a '.repeat(200)}|\n`.repeat(50)],
    ['deep nested lists', Array.from({ length: 200 }, (_, i) => `${'  '.repeat(i % 12)}- item ${i}`).join('\n')],
  ];
  for (const [label, input] of cases) {
    const start = performance.now();
    const frag = renderMarkdown(input, doc);
    const elapsed = performance.now() - start;
    assert.ok(elapsed < 100, `${label} took ${elapsed.toFixed(1)}ms (expected < 100ms)`);
    assert.ok(frag.childNodes.length >= 1, `${label} should render output`);
  }
});

test('markdown.js preserves ordered list numbering across nested lists, loose blank lines, and non-1 start', async () => {
  const { renderMarkdown } = await loadMarkdownModule();
  const doc = createMockDoc();

  // 1. Ordered list with indented unordered sub-lists (both 3-space and 2-space indent)
  const nestedStoryboard = [
    '1. 第 1 页',
    '   - 画面：读者站在书架前',
    '   - 对白：馆长递出卡片',
    '2. 第 2 页',
    '  - 画面：目录抽屉特写',
    '  - 对白：**按首字母定位**',
  ].join('\n');
  const f1 = renderMarkdown(nestedStoryboard, doc);
  const ols1 = findElements(f1, 'ol');
  assert.equal(ols1.length, 1, 'nested unordered sublists must keep outer <ol> intact');
  assert.equal(ols1[0].getAttribute('start'), null);
  const topLis = ols1[0].childNodes.filter((n) => n.tag === 'li');
  assert.equal(topLis.length, 2);
  assert.equal(findElements(topLis[0], 'ul').length, 1);
  assert.equal(findElements(topLis[0], 'li').length, 2);
  assert.equal(findElements(topLis[1], 'ul').length, 1);
  assert.equal(findElements(topLis[1], 'strong')[0].textContent, '按首字母定位');

  // 2. Loose ordered list separated by blank lines stays in a single <ol>
  const looseOl = '1. 第一点\n\n2. 第二点\n\n3. 第三点';
  const f2 = renderMarkdown(looseOl, doc);
  assert.equal(findElements(f2, 'ol').length, 1);
  assert.equal(findElements(f2, 'li').length, 3);

  // 3. Non-1 starting ordered list sets start attribute
  const nonOne = '3. 第三步\n4. 第四步';
  const f3 = renderMarkdown(nonOne, doc);
  const ols3 = findElements(f3, 'ol');
  assert.equal(ols3.length, 1);
  assert.equal(ols3[0].getAttribute('start'), '3');
  assert.equal(findElements(f3, 'li').length, 2);

  // 4. Multi-level nested unordered lists + indented blockquote/fence inside list item
  const multiUl = [
    '- 一级 A',
    '  - 二级 A1',
    '    - 三级 A1a',
    '    - 三级 A1b',
    '  - 二级 A2',
    '- 一级 B',
    '  > 子引用',
    '  ~~~js',
    '  const ok = 1;',
    '  ~~~',
  ].join('\n');
  const f4 = renderMarkdown(multiUl, doc);
  assert.equal(findElements(f4, 'ul').length, 3);
  assert.equal(findElements(f4, 'blockquote').length, 1);
  assert.equal(findElements(f4, 'pre').length, 1);
  assert.equal(findElements(f4, 'pre')[0].textContent, 'const ok = 1;');
});

test('markdown.js renders GFM tables with wrapper, alignments, inline syntax, escaped pipes, and tight paragraph split', async () => {
  const { renderMarkdown } = await loadMarkdownModule();
  const doc = createMockDoc();

  const md = [
    '下面是指标对比：',
    '| 方案 | 耗时 | 备注 |',
    '| :--- | :---: | ---: |',
    '| **索引** | `O(log N)` | A \\| B |',
    '| ~~线性扫描~~ | [参考](https://example.com) | C \\\\|',
  ].join('\n');

  const frag = renderMarkdown(md, doc);
  const ps = findElements(frag, 'p');
  assert.equal(ps.length, 1);
  assert.equal(ps[0].textContent, '下面是指标对比：');

  const wraps = findElements(frag, 'div').filter((d) => d.getAttribute('class') === 'md-table-wrap');
  assert.equal(wraps.length, 1);
  const tables = findElements(wraps[0], 'table');
  assert.equal(tables.length, 1);
  const ths = findElements(tables[0], 'th');
  const tds = findElements(tables[0], 'td');
  assert.equal(ths.length, 3);
  assert.equal(tds.length, 6);
  assert.equal(ths[0].getAttribute('data-align'), null);
  assert.equal(ths[1].getAttribute('data-align'), 'center');
  assert.equal(ths[2].getAttribute('data-align'), 'right');
  assert.equal(tds[1].getAttribute('data-align'), 'center');
  assert.equal(tds[2].getAttribute('data-align'), 'right');
  assert.equal(findElements(tds[0], 'strong')[0].textContent, '索引');
  assert.equal(findElements(tds[1], 'code')[0].textContent, 'O(log N)');
  assert.equal(tds[2].textContent, 'A | B');
  assert.equal(findElements(tds[3], 'del')[0].textContent, '线性扫描');
  assert.equal(findElements(tds[4], 'a')[0].getAttribute('href'), 'https://example.com');
  assert.equal(tds[5].textContent, 'C \\');

  // Strictly no inline style attribute anywhere in rendered table
  for (const el of findElements(frag)) {
    assert.equal(el.getAttribute('style'), null, `element <${el.tag}> must not carry inline style`);
  }
});

test('markdown.js renders h5/h6, tilde code fences, strikethrough, and blocks XSS inside new constructs', async () => {
  const { renderMarkdown } = await loadMarkdownModule();
  const doc = createMockDoc();

  const md = [
    '##### 五级标题',
    '###### 六级标题',
    '',
    '这是~~旧文案~~新文案，还有~~**粗删**~~、`~~代码内不删~~` 和 \\~~转义不删\\~~',
    '',
    '~~ 空白不删 ~~',
    '',
    '~~未闭合',
    '',
    '~~~~md',
    '```',
    '~~~',
    'fence body',
    '~~~~',
    '',
    '| 名称 | 链接 |',
    '| --- | --- |',
    '| ~~[点我](javascript:alert(1))~~ | <script>alert(2)</script> |',
  ].join('\n');

  const frag = renderMarkdown(md, doc);
  assert.equal(findElements(frag, 'h5')[0].textContent, '五级标题');
  assert.equal(findElements(frag, 'h6')[0].textContent, '六级标题');

  const dels = findElements(frag, 'del').map((d) => d.textContent);
  assert.deepEqual(dels, ['旧文案', '粗删', '[点我](javascript:alert(1))']);
  assert.equal(findElements(frag, 'code').some((c) => c.textContent === '~~代码内不删~~'), true);
  assert.ok(frag.textContent.includes('~~转义不删~~'));
  assert.ok(frag.textContent.includes('~~ 空白不删 ~~'));
  assert.ok(frag.textContent.includes('~~未闭合'));
  assert.equal(findElements(renderMarkdown('\\~~仅首部转义~~', doc), 'del').length, 0);

  const pres = findElements(frag, 'pre');
  assert.equal(pres.length, 1);
  assert.equal(pres[0].textContent, '```\n~~~\nfence body');

  // XSS neutralization inside table & del
  assert.equal(findElements(frag, 'a').length, 0);
  assert.equal(findElements(frag, 'script').length, 0);
  assert.ok(frag.textContent.includes('<script>alert(2)</script>'));
});

test('frontend state-safety regressions stay guarded', () => {
  const settingsSrc = fs.readFileSync(path.join(JS_DIR, 'settings.js'), 'utf8');
  assert.match(settingsSrc, /saving = false;[\s\S]*else if \(dlg\.open\) draw\(\);/, 'settings submit must reset saving before redraw on failure');
  assert.match(settingsSrc, /let currentSettings = null, draft = null/, 'settings must track draft state across redraws');

  const chatSrc = fs.readFileSync(path.join(JS_DIR, 'chat.js'), 'utf8');
  assert.match(chatSrc, /if \(draftChanged && !draftDirty\) draftStatus\.textContent = '';/, 'chat must not wipe draftStatus on unchanged SSE refresh');
  assert.match(chatSrc, /if \(matChanged && !matDirty\) matStatus\.textContent = '';/, 'chat must not wipe matStatus on unchanged SSE refresh');
  assert.match(chatSrc, /!draftDirty && document\.activeElement !== composerEl/, 'chat must preserve dirty draft across blur/SSE');
  assert.match(chatSrc, /!matDirty && document\.activeElement !== matInput/, 'chat must preserve dirty materials across blur/SSE');

  const gallerySrc = fs.readFileSync(path.join(JS_DIR, 'gallery.js'), 'utf8');
  assert.match(gallerySrc, /for \(const id of \[\.\.\.selSet\]\) if \(!validIds\.has\(id\)\) selSet\.delete\(id\);/, 'gallery must prune stale checked issue IDs');
  assert.match(gallerySrc, /selected_issue_ids:\s*selectedIds/, 'gallery revise must submit pruned issue IDs');

  const sbSrc = fs.readFileSync(path.join(JS_DIR, 'storyboard.js'), 'utf8');
  const appSrc = fs.readFileSync(path.join(JS_DIR, 'app.js'), 'utf8');
  assert.match(sbSrc, /resetDirty:\s*\(\)\s*=>\s*\{\s*dirty = false;\s*\}/, 'storyboard must expose resetDirty');
  assert.match(appSrc, /onStoryboardReady:[\s\S]*storyboard\.resetDirty\(\)/, 'app must reset storyboard dirty flag on generate');
  assert.match(appSrc, /gallery\.onJobFinished\(/, 'app must forward job.finished to gallery');
  assert.match(appSrc, /gallery\.retryRevise\(pk,\s*targetWorkId\)/, 'app notice must bind originating work_id for revise retry');
  assert.match(appSrc, /async function selectWork\(id\)[\s\S]*?if \(id !== activeWorkId\) notify\(''\);/, 'app must clear top notice when switching works');
  assert.match(appSrc, /className:\s*'notice-detail'/, 'app notice must support collapsible tech details');
  assert.match(appSrc, /p\.phase === 'page_done' \|\| p\.phase === 'page_failed' \|\| p\.phase === 'skipped_uncertain'/, 'app must refresh work on single-page release events');
  assert.match(appSrc, /p\.phase === 'page_failed' \? 'error' : 'info'/, 'app must notify page_failed as persistent error with detail');

  const sidebarSrc = fs.readFileSync(path.join(JS_DIR, 'sidebar.js'), 'utf8');
  assert.match(sidebarSrc, /try\s*\{\s*\$\('trashError'\)\.textContent = '';\s*await api\('POST', '\/api\/trash\/restore'[\s\S]*catch\s*\(err\)\s*\{\s*\$\('trashError'\)\.textContent = err\.message;/, 'sidebar trash restore must catch and display errors');
  assert.match(appSrc, /onEnsureWork:\s*\(\)\s*=>\s*ensureWork\(\)/, 'app must wire onEnsureWork to chat');
  assert.match(appSrc, /async function ensureWork\(\)[\s\S]*?api\('POST', '\/api\/works', \{ title: '未命名主题', project_id: null \}\)/, 'app ensureWork must auto-create standalone work');
  assert.match(appSrc, /const seq = \+\+libSeq;[\s\S]*?if \(seq !== libSeq\) return;/, 'app refreshLibrary must ignore stale out-of-order responses');
  assert.match(appSrc, /async function ensureWork\(\)[\s\S]*?libSeq \+= 1;/, 'app ensureWork must invalidate in-flight refreshLibrary requests');
  assert.match(chatSrc, /if \(switched\)[\s\S]*?if \(refFile\) refFile\.value = '';/, 'chat must clear workRefFile when switching works or returning to empty state');
});

test('gallery.js formats structured and legacy issues into plain Chinese with major/minor tiers', async () => {
  const { humanLocation, formatIssue } = await loadGalleryModule();
  assert.equal(humanLocation('title'), '主标题');
  assert.equal(humanLocation('subtitle'), '副标题');
  assert.equal(humanLocation('footer'), '页脚');
  assert.equal(humanLocation('page_mark'), '页码');
  assert.equal(humanLocation('panel_4.dialogue_1'), '第 4 格 · 对白 1');
  assert.equal(humanLocation('panel_2.screen_text.row1'), '第 2 格 · 屏幕文字');
  assert.equal(humanLocation('panel_2.interface_label'), '第 2 格 · 界面标签');
  assert.equal(humanLocation('panel_1.diagram_1_2'), '第 1 格 · 示意图');
  assert.equal(humanLocation('对白顺序'), '对白顺序');

  // Legacy missing + extra + uncertain decorative symbol from older SQLite records
  const legacyMissing = formatIssue({ id: 'text-missing-p4_d1', location: 'panel_4.dialogue_1', observed: '（没有读到）', expected: '等会儿有人再推代码，测试又挂了呢？' });
  assert.equal(legacyMissing.severity, 'major');
  assert.equal(legacyMissing.tag, '疑似漏字');
  assert.equal(legacyMissing.text, '第 4 格 · 对白 1：原稿有「等会儿有人再推代码，测试又挂了呢？」，画面未识别到');
  assert.ok(!legacyMissing.text.includes('实际读到'));

  const legacyExtra = formatIssue({ id: 'text-extra-abc-1', location: 'panel_1.dialogue_1', observed: '多余文字', expected: '（原稿没有这处文字）' });
  assert.equal(legacyExtra.severity, 'major');
  assert.equal(legacyExtra.tag, '多出文字');
  assert.equal(legacyExtra.text, '第 1 格 · 对白 1：画面多出「多余文字」（原稿未写）');
  assert.ok(!legacyExtra.text.includes('原稿没有这处文字'));

  const legacySym = formatIssue({ id: 'text-uncertain-abc-1', location: '画面中未能确认的文字', observed: '>', expected: '（原稿没有这处文字）' });
  assert.equal(legacySym.kind, 'decorative_symbol');
  assert.equal(legacySym.severity, 'minor');
  assert.equal(legacySym.tag, '界面符号');
  assert.equal(legacySym.text, '界面小符号：画面读到「>」（常见界面装饰，如需去除可勾选）');

  const legacyUncText = formatIssue({ id: 'text-uncertain-abc-2', location: '画面中未能确认的文字', observed: '看不清的句子', expected: '（原稿没有这处文字）' });
  assert.equal(legacyUncText.kind, 'uncertain_text');
  assert.equal(legacyUncText.severity, 'major');
  assert.equal(legacyUncText.tag, '字迹不清');
  assert.equal(legacyUncText.tagCls, 'danger');

  // New structured issues
  const uncMatch = formatIssue({ id: 'text-uncertain-match-title', kind: 'uncertain_match', severity: 'minor', location: '主标题', observed: '缓存机制', expected: '缓存机制' });
  assert.equal(uncMatch.severity, 'minor');
  assert.equal(uncMatch.tag, '目视确认');
  assert.equal(uncMatch.text, '主标题：读出「缓存机制」与原稿一致，字形或标点建议目视确认');

  const diff = formatIssue({ id: 'text-difference-p1_d1', kind: 'difference', severity: 'major', location: '第 1 格 · 对白 1', observed: '结过', expected: '结果' });
  assert.equal(diff.tag, '文字差异');
  assert.equal(diff.text, '第 1 格 · 对白 1：画面读到「结过」，原稿为「结果」');

  const spk = formatIssue({ id: 'text-speaker-p4_d1', kind: 'speaker', severity: 'major', location: '第 4 格 · 对白 1', observed: '老王：你好', expected: '小林：你好' });
  assert.equal(spk.tag, '说话人有误');
  assert.equal(spk.text, '第 4 格 · 对白 1：画面像「老王：你好」，原稿为「小林：你好」');

  const pmStruct = formatIssue({ id: 'text-panel-p4_s1', kind: 'panel_mismatch', severity: 'major', location: '第 4 格 · 屏幕文字', observed: '在第 6 格读到「测试助手」', expected: '应在第 4 格显示「测试助手」' });
  assert.equal(pmStruct.kind, 'panel_mismatch');
  assert.equal(pmStruct.severity, 'major');
  assert.equal(pmStruct.tag, '位置偏差');
  assert.equal(pmStruct.tagCls, 'warn');
  assert.equal(pmStruct.text, '第 4 格 · 屏幕文字：在第 6 格读到「测试助手」，应在第 4 格显示「测试助手」');

  const pmLegacy = formatIssue({ id: 'text-panel-diag', location: 'panel_1.diagram_1_1', observed: '在第 2 格读到「12」', expected: '应在第 1 格显示「12」' });
  assert.equal(pmLegacy.kind, 'panel_mismatch');
  assert.equal(pmLegacy.severity, 'major');
  assert.equal(pmLegacy.tag, '位置偏差');
  assert.equal(pmLegacy.tagCls, 'warn');
  assert.equal(pmLegacy.text, '第 1 格 · 示意图：在第 2 格读到「12」，应在第 1 格显示「12」');

  const rev = formatIssue({ id: 'comp-1', requirement: 'composition', location: '第 2 格', observed: '气泡遮脸', expected: '移开气泡' });
  assert.equal(rev.severity, 'major');
  assert.equal(rev.tag, '画面可读');
});

test('gallery.js preserves revision note & checkboxes on failure, supports inline retry/dismiss, and clears note only on completion', async () => {
  class El {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) {
      for (const n of nodes) {
        this.childNodes.push(typeof n === 'string' ? new El(3, n) : n);
      }
    }
    appendChild(child) { this.childNodes.push(child); return child; }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) this.childNodes.splice(idx, 1);
      return child;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) {
      for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev });
    }
    get textContent() {
      return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join('');
    }
    set textContent(v) {
      this.childNodes = v === '' ? [] : [new El(3, String(v))];
    }
  }

  const paneGallery = new El(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const postCalls = [];
  let jobSeq = 0;

  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new El(1, tag),
    createTextNode: (text) => new El(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    if (opts.method === 'POST') {
      jobSeq += 1;
      const body = opts.body ? JSON.parse(opts.body) : null;
      postCalls.push({ url, body });
      return {
        ok: true, status: 200,
        headers: { get: () => 'application/json' },
        json: async () => ({ id: `job-${jobSeq}`, kind: 'revise', status: 'running' }),
      };
    }
    return { ok: false, status: 404, headers: { get: () => '' }, blob: async () => ({}) };
  };

  try {
    const { createGallery } = await loadGalleryModule();
    const notices = [];
    const workDetail = {
      work: { id: 'w1', project_id: null },
      active_job: null,
      pages: [{
        page_key: 'p1',
        display_mark: '1/2',
        role: 'main',
        image_attempts: 1,
        adopted_candidate_id: null,
        candidates: [{
          id: 'cand-1',
          text_check: {
            decision: 'differ',
            summary: '发现 2 处文字差异。',
            issues: [
              { id: 'iss-1', kind: 'difference', severity: 'major', location: '第 1 格 · 对白 1', observed: '结过', expected: '结果' },
              { id: 'iss-2', kind: 'difference', severity: 'major', location: '第 2 格 · 对白 1', observed: '错字', expected: '正字' },
            ],
          },
          review: null,
        }],
      }],
    };
    const gallery = createGallery({
      onNotify: (msg, kind) => notices.push({ msg, kind }),
      onRefreshWork: async () => gallery.render({ ...workDetail, active_job: { id: `job-${jobSeq}` } }),
      onOpenLightbox: () => {},
    });
    gallery.render(workDetail);

    const findByClass = (root, cls) => findElements(root).filter((n) => n.className.split(/\s+/).includes(cls));
    const findButton = (root, text) => findElements(root, 'button').find((b) => b.textContent === text);
    const findNoteInput = (root) => findElements(root, 'input').find((i) => i.attrs.type === 'text');
    const findIssueChecks = (root) => findByClass(root, 'issue-item').map((lbl) => findElements(lbl, 'input')[0]);

    // Check first issue and enter a revision note
    const checks1 = findIssueChecks(paneGallery);
    assert.equal(checks1.length, 2);
    checks1[0].checked = true;
    await checks1[0].trigger('change');
    const note1 = findNoteInput(paneGallery);
    note1.value = '把气泡留白调大一点';
    await note1.trigger('input');

    // Submit revise -> note MUST NOT be cleared on POST!
    const reviseBtn = findButton(paneGallery, '按勾选问题修此页');
    await reviseBtn.trigger('click');
    assert.equal(postCalls.length, 1);
    assert.equal(postCalls[0].url, '/api/works/w1/pages/p1/revise');
    assert.deepEqual(postCalls[0].body.selected_issue_ids, ['iss-1']);
    assert.equal(postCalls[0].body.note, '把气泡留白调大一点');
    assert.equal(findNoteInput(paneGallery).value, '把气泡留白调大一点', 'note must stay preserved while revise job runs');
    assert.equal(findIssueChecks(paneGallery)[0].checked, true, 'checked issue must stay checked while revise job runs');

    // Simulate job.finished failure with structured tech detail
    gallery.onJobFinished({
      work_id: 'w1',
      job: {
        id: 'job-1',
        kind: 'revise',
        status: 'failed',
        error: '助手在本阶段尝试执行终端命令或改动文件，工作台已自动拦下以保护你的文件。',
        snapshot: { page_keys: ['p1'], source_candidate_id: 'cand-1' },
      },
      error_detail: '错误类型：policy_violation\n拦截详情：commandExecution /bin/zsh -lc "rm -rf ."',
      error_category: 'policy_violation',
    });

    // Note & checkboxes MUST still be preserved; inline error box with collapsible detail & retry/close MUST render!
    assert.equal(findNoteInput(paneGallery).value, '把气泡留白调大一点');
    assert.equal(findIssueChecks(paneGallery)[0].checked, true);
    const errBoxes = findByClass(paneGallery, 'page-error-box');
    assert.equal(errBoxes.length, 1);
    assert.ok(errBoxes[0].textContent.includes('工作台已自动拦下'));
    assert.ok(errBoxes[0].textContent.includes('你填写的修改意见和勾选已保留'));
    const detailEl = findElements(errBoxes[0], 'details')[0];
    assert.ok(detailEl);
    assert.equal(findElements(detailEl, 'summary')[0].textContent, '查看技术详情');
    assert.ok(findElements(detailEl, 'pre')[0].textContent.includes('policy_violation'));

    // One-click inline retry sends a fresh request_id with preserved candidate, checked issues, and note!
    const retryBtn = findButton(errBoxes[0], '重试本次修订');
    assert.ok(retryBtn && !retryBtn.disabled);
    await retryBtn.trigger('click');
    assert.equal(postCalls.length, 2);
    assert.equal(postCalls[1].body.candidate_id, 'cand-1');
    assert.deepEqual(postCalls[1].body.selected_issue_ids, ['iss-1']);
    assert.equal(postCalls[1].body.note, '把气泡留白调大一点');
    assert.notEqual(postCalls[1].body.request_id, postCalls[0].body.request_id);
    assert.equal(findByClass(paneGallery, 'page-error-box').length, 0);

    // Another failure + dismiss button hides error box while preserving note & checkboxes
    gallery.onJobFinished({
      work_id: 'w1',
      job: { id: 'job-2', kind: 'revise', status: 'failed', error: '临时超时。', snapshot: { page_keys: ['p1'], source_candidate_id: 'cand-1' } },
      error_detail: '错误类型：timeout',
    });
    const closeBtn = findButton(findByClass(paneGallery, 'page-error-box')[0], '关闭');
    await closeBtn.trigger('click');
    assert.equal(findByClass(paneGallery, 'page-error-box').length, 0);
    assert.equal(findNoteInput(paneGallery).value, '把气泡留白调大一点');
    assert.equal(findIssueChecks(paneGallery)[0].checked, true);

    // Submit again and complete -> note is finally cleared ONLY on status === 'completed'!
    await findButton(paneGallery, '按勾选问题修此页').trigger('click');
    assert.equal(postCalls.length, 3);
    gallery.onJobFinished({
      work_id: 'w1',
      job: { id: 'job-3', kind: 'revise', status: 'completed', error: '', snapshot: { page_keys: ['p1'] } },
      error_detail: '',
    });
    assert.equal(findNoteInput(paneGallery).value, '', 'note must clear once revise job completes');
    assert.equal(notices.some((n) => n.kind === 'good'), true);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('gallery.js guards retryRevise across works, restores failed candidateId after chip switch, and ignores onJobFinished when workId is null', async () => {
  class El {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) {
      for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new El(3, n) : n);
    }
    appendChild(child) { this.childNodes.push(child); return child; }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) this.childNodes.splice(idx, 1);
      return child;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) {
      for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev });
    }
    get textContent() {
      return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join('');
    }
    set textContent(v) {
      this.childNodes = v === '' ? [] : [new El(3, String(v))];
    }
  }

  const paneGallery = new El(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const postCalls = [];
  let jobSeq = 0;

  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new El(1, tag),
    createTextNode: (text) => new El(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    if (opts.method === 'POST') {
      jobSeq += 1;
      postCalls.push({ url, body: opts.body ? JSON.parse(opts.body) : null });
      return {
        ok: true, status: 200,
        headers: { get: () => 'application/json' },
        json: async () => ({ id: `job-${jobSeq}`, kind: 'revise', status: 'running' }),
      };
    }
    return { ok: false, status: 404, headers: { get: () => '' }, blob: async () => ({}) };
  };

  try {
    const { createGallery } = await loadGalleryModule();
    const w1Detail = {
      work: { id: 'w1', project_id: null },
      active_job: null,
      pages: [{
        page_key: 'p1',
        display_mark: '1/1',
        role: 'main',
        image_attempts: 2,
        adopted_candidate_id: 'c1',
        candidates: [
          {
            id: 'c1',
            text_check: {
              decision: 'differ',
              summary: '发现 1 处差异。',
              issues: [{ id: 'iss-c1', kind: 'difference', severity: 'major', location: '第 1 格 · 对白 1', observed: '错', expected: '对' }],
            },
            review: null,
          },
          {
            id: 'c2',
            text_check: {
              decision: 'differ',
              summary: '发现 1 处差异。',
              issues: [{ id: 'iss-c2', kind: 'difference', severity: 'major', location: '第 2 格 · 对白 1', observed: '旧', expected: '新' }],
            },
            review: null,
          },
        ],
      }],
    };
    const w2Detail = {
      work: { id: 'w2', project_id: null },
      active_job: null,
      pages: [{
        page_key: 'p1',
        display_mark: '1/1',
        role: 'main',
        image_attempts: 1,
        adopted_candidate_id: 'w2-c1',
        candidates: [{ id: 'w2-c1', text_check: null, review: null }],
      }],
    };

    let currentDetail = null;
    const gallery = createGallery({
      onNotify: () => {},
      onRefreshWork: async () => gallery.render(currentDetail ? { ...currentDetail, active_job: { id: `job-${jobSeq}` } } : null),
      onOpenLightbox: () => {},
    });

    const findByClass = (root, cls) => findElements(root).filter((n) => n.className.split(/\s+/).includes(cls));
    const findButton = (root, text) => findElements(root, 'button').find((b) => b.textContent === text);
    const findNoteInput = (root) => findElements(root, 'input').find((i) => i.attrs.type === 'text');
    const findIssueChecks = (root) => findByClass(root, 'issue-item').map((lbl) => findElements(lbl, 'input')[0]);

    // 1. onJobFinished MUST be a strict no-op when workId is null
    gallery.render(null);
    gallery.onJobFinished({
      work_id: 'w1',
      job: { id: 'j-null-1', kind: 'revise', status: 'failed', error: '不应写入', snapshot: { page_keys: ['p1'], source_candidate_id: 'c1' } },
      error_detail: 'detail',
    });
    gallery.onJobFinished({
      job: { id: 'j-null-2', kind: 'revise', status: 'failed', error: '无 work_id 也不应写入', snapshot: { page_keys: ['p1'], source_candidate_id: 'c1' } },
      error_detail: 'detail',
    });
    assert.equal(findByClass(paneGallery, 'page-error-box').length, 0);
    await gallery.retryRevise('p1', 'w1');
    assert.equal(postCalls.length, 0);

    // 2. Check iss-c1 on c1, submit revise, fail, switch view chip to c2, then retry -> MUST still target c1 + iss-c1 and restore view to c1
    currentDetail = w1Detail;
    gallery.render(w1Detail);
    const c1Checks = findIssueChecks(paneGallery);
    assert.equal(c1Checks.length, 1);
    c1Checks[0].checked = true;
    await c1Checks[0].trigger('change');
    const noteEl = findNoteInput(paneGallery);
    noteEl.value = '保留第一版构图';
    await noteEl.trigger('input');

    await findButton(paneGallery, '按勾选问题修此页').trigger('click');
    assert.equal(postCalls.length, 1);
    assert.equal(postCalls[0].body.candidate_id, 'c1');
    assert.deepEqual(postCalls[0].body.selected_issue_ids, ['iss-c1']);

    gallery.onJobFinished({
      work_id: 'w1',
      job: { id: 'job-1', kind: 'revise', status: 'failed', error: '修订失败。', snapshot: { page_keys: ['p1'], source_candidate_id: 'c1' } },
      error_detail: '错误类型：timeout',
    });

    // Switch candidate chip to c2 ("版本 1")
    const c2Chip = findButton(paneGallery, '版本 1');
    assert.ok(c2Chip);
    await c2Chip.trigger('click');
    assert.ok(findButton(paneGallery, '版本 1').className.includes('selected'));
    assert.equal(findIssueChecks(paneGallery)[0].checked, false, 'c2 should not inherit c1 checkbox state');

    // Click inline "重试本次修订" -> must restore c1 and submit c1 + iss-c1
    const inlineRetry = findButton(findByClass(paneGallery, 'page-error-box')[0], '重试本次修订');
    assert.ok(inlineRetry);
    await inlineRetry.trigger('click');
    assert.equal(postCalls.length, 2);
    assert.equal(postCalls[1].body.candidate_id, 'c1');
    assert.deepEqual(postCalls[1].body.selected_issue_ids, ['iss-c1']);
    assert.equal(postCalls[1].body.note, '保留第一版构图');
    assert.ok(findButton(paneGallery, '版本 2（已采用）').className.includes('selected'), 'retry must restore view to failed candidate c1');
    assert.equal(findIssueChecks(paneGallery)[0].checked, true);

    // Fail again, switch to c2 again, and invoke retryRevise('p1', 'w1') (simulating top #notice retry)
    gallery.onJobFinished({
      work_id: 'w1',
      job: { id: 'job-2', kind: 'revise', status: 'failed', error: '再次失败。', snapshot: { page_keys: ['p1'], source_candidate_id: 'c1' } },
      error_detail: '',
    });
    await findButton(paneGallery, '版本 1').trigger('click');
    assert.ok(findButton(paneGallery, '版本 1').className.includes('selected'));
    await gallery.retryRevise('p1', 'w1');
    assert.equal(postCalls.length, 3);
    assert.equal(postCalls[2].body.candidate_id, 'c1');
    assert.deepEqual(postCalls[2].body.selected_issue_ids, ['iss-c1']);
    assert.ok(findButton(paneGallery, '版本 2（已采用）').className.includes('selected'));

    // 3. Cross-work guard: switching to w2 makes retryRevise('p1', 'w1') a strict no-op
    currentDetail = w2Detail;
    gallery.render(w2Detail);
    await gallery.retryRevise('p1', 'w1');
    assert.equal(postCalls.length, 3, 'stale expectedWorkId from w1 must not trigger revise on w2');
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

const jsonResp = (data, status = 200) => ({
  ok: status >= 200 && status < 300,
  status,
  headers: { get: () => 'application/json' },
  json: async () => data,
});

async function withChatHarness(opts, fn) {
  class ChatEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this._value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.files = [];
      this.scrollTop = 0;
      this.scrollHeight = 120;
    }
    get value() { return this._value; }
    set value(v) { this._value = String(v); if (this._value === '') this.files = []; }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) {
      for (const raw of nodes) {
        const n = typeof raw === 'string' ? new ChatEl(3, raw) : raw;
        if (n.nodeType === 11) {
          while (n.childNodes.length) this.appendChild(n.childNodes.shift());
        } else {
          this.appendChild(n);
        }
      }
    }
    appendChild(child) {
      if (child.nodeType === 11) {
        while (child.childNodes.length) this.appendChild(child.childNodes.shift());
        return child;
      }
      child.parentNode = this;
      this.childNodes.push(child);
      return child;
    }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) { this.childNodes.splice(idx, 1); child.parentNode = null; }
      return child;
    }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    querySelector(sel) {
      if (!sel.startsWith('.')) return null;
      const cls = sel.slice(1);
      for (const c of this.childNodes) {
        if (c.nodeType !== 1) continue;
        if (c.className.split(/\s+/).includes(cls)) return c;
        const found = c.querySelector(sel);
        if (found) return found;
      }
      return null;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) {
      for (const fn of this.listeners[type] || []) await fn({ target: this, preventDefault() {}, ...ev });
    }
    focus() { doc.activeElement = this; }
    click() { this.clickCount = (this.clickCount || 0) + 1; }
    setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }
    get textContent() {
      return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join('');
    }
    set textContent(v) {
      this.childNodes = v === '' ? [] : [new ChatEl(3, String(v))];
    }
  }

  const ids = [
    'messages', 'composerInput', 'composerProject', 'composerAttachment', 'composerImages', 'composerPubHint', 'chatActivityBar', 'draftStatus', 'sendDiscussBtn',
    'generateStoryboardBtn', 'generatePublicationBtn', 'materialsInput', 'materialsStatus', 'saveMaterialsBtn',
    'workRefsList', 'workRefFile', 'uploadWorkRefBtn', 'workRefMode', 'activeJobBanner', 'interactionsBox', 'chatImageFile', 'attachChatImgBtn',
  ];
  const els = Object.fromEntries(ids.map((id) => [id, new ChatEl(1, id.endsWith('Btn') ? 'button' : 'div')]));
  els.composeBox = new ChatEl(1, 'div');
  els.composeBox.className = 'compose-box';
  els.composerInput.closest = (sel) => (sel === '.compose-box' ? els.composeBox : null);
  els.composerInput.placeholder = '输入想画的知识主题、修改意见或分镜想法…';
  els.composerImages.hidden = true;
  els.composerPubHint.hidden = true;
  if (opts.withModelControls) {
    els.composerModelSelect = new ChatEl(1, 'select');
    els.composerEffortSelect = new ChatEl(1, 'select');
  }
  if (opts.withIntentDrawer) {
    els.intentDrawer = new ChatEl(1, 'details');
    els.intentDrawer.open = false;
    els.intentSummary = new ChatEl(1, 'summary');
    els.intentSummary.textContent = '创作意图（可选 · 点击提炼或编辑）';
    els.intentBody = new ChatEl(1, 'div');
  }
  if (opts.withFocusBar) {
    els.composerFocusBar = new ChatEl(1, 'div');
    els.materialsDrawer = new ChatEl(1, 'details');
    els.materialsDrawer.open = false;
  }
  if (opts.withStopBtn) {
    els.stopDiscussBtn = new ChatEl(1, 'button');
    els.stopDiscussBtn.hidden = true;
  }
  els.workRefMode.value = 'appearance';

  const doc = {
    activeElement: null,
    getElementById: (id) => els[id] || null,
    createDocumentFragment: () => new ChatEl(11, '#fragment'),
    createElement: (tag) => { const n = new ChatEl(1, tag); n.ownerDocument = doc; return n; },
    createTextNode: (text) => new ChatEl(3, text),
  };

  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const prevFileReader = globalThis.FileReader;
  const calls = [];
  const notices = [];
  const switchedTabs = [];
  const updatedSettings = [];
  const lightboxOpens = [];
  let ensureCount = 0, refreshWorkCount = 0, refreshLibCount = 0, storyboardReadyCount = 0, resetDirtyCount = 0;

  globalThis.document = doc;
  globalThis.FileReader = class MockFileReader {
    readAsDataURL(file) {
      queueMicrotask(() => {
        if (file?.failRead) { this.onerror?.(new Error('read failed')); return; }
        this.result = file?.dataUrl || 'data:image/png;base64,QUJD';
        this.onload?.();
      });
    }
  };
  globalThis.fetch = async (url, fetchOpts = {}) => {
    const method = fetchOpts.method || 'GET';
    const body = fetchOpts.body ? JSON.parse(fetchOpts.body) : null;
    calls.push({ method, url, body });
    if (opts.onFetch) return opts.onFetch(method, url, body, calls);
    return jsonResp({ ok: true });
  };

  try {
    const { createChat } = await loadChatModule();
    const chat = createChat({
      onNotify: (msg, kind) => notices.push({ msg, kind }),
      onConfirm: opts.onConfirm,
      onEnsureWork: async () => {
        ensureCount += 1;
        if (opts.onEnsureWork) return opts.onEnsureWork(ensureCount);
        return `w-auto-${ensureCount}`;
      },
      onRefreshWork: async () => {
        refreshWorkCount += 1;
        if (opts.onRefreshWork) return opts.onRefreshWork(chat, refreshWorkCount);
      },
      onRefreshLibrary: async () => {
        refreshLibCount += 1;
        if (opts.onRefreshLibrary) return opts.onRefreshLibrary(chat, refreshLibCount);
      },
      onStoryboardReady: async () => {
        storyboardReadyCount += 1;
        if (opts.onStoryboardReady) return opts.onStoryboardReady(chat, storyboardReadyCount);
      },
      onSwitchTab: (tab) => { switchedTabs.push(tab); opts.onSwitchTab?.(tab); },
      onStoryboardResetDirty: () => { resetDirtyCount += 1; opts.onStoryboardResetDirty?.(); },
      getPublicationRequirements: opts.getPublicationRequirements,
      onPublicationStart: (wid) => { opts.onPublicationStart?.(wid); },
      onPublicationEnd: (wid) => { opts.onPublicationEnd?.(wid); },
      onOpenLightbox: (url, title) => { lightboxOpens.push({ url, title }); opts.onOpenLightbox?.(url, title); },
      onSettingsUpdated: (saved) => { updatedSettings.push(saved); opts.onSettingsUpdated?.(saved); },
    });
    const byClass = (root, cls) => findElements(root).filter((n) => n.className.split(/\s+/).includes(cls));
    await fn({
      chat, els, calls, notices, byClass, switchedTabs, updatedSettings, lightboxOpens,
      counts: () => ({ ensureCount, refreshWorkCount, refreshLibCount, storyboardReadyCount, resetDirtyCount }),
    });
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
    globalThis.FileReader = prevFileReader;
  }
}

test('chat.js empty-state disables buttons initially, enables dynamically on input/file, preserves dirty inputs across SSE, and supports Cmd/Ctrl+Enter', async () => {
  await withChatHarness({}, async ({ chat, els, calls, counts }) => {
    chat.render(null);
    assert.ok(els.messages.textContent.includes('自动创建新主题'), 'empty-state copy should explain auto-create');
    assert.equal(els.sendDiscussBtn.disabled, true);
    assert.equal(els.generateStoryboardBtn.disabled, true);
    assert.equal(els.saveMaterialsBtn.disabled, true);
    assert.equal(els.uploadWorkRefBtn.disabled, true);

    // Whitespace-only input must keep buttons disabled and ignore Cmd+Enter
    els.composerInput.value = '   \n ';
    await els.composerInput.trigger('input');
    assert.equal(els.sendDiscussBtn.disabled, true);
    assert.equal(els.generateStoryboardBtn.disabled, true);
    await els.composerInput.trigger('keydown', { metaKey: true, key: 'Enter' });
    assert.equal(counts().ensureCount, 0);

    // Non-empty composer enables discuss + storyboard, preserves across SSE render(null)
    els.composerInput.value = '讲清布隆过滤器';
    await els.composerInput.trigger('input');
    assert.equal(els.sendDiscussBtn.disabled, false);
    assert.equal(els.generateStoryboardBtn.disabled, false);
    assert.equal(els.saveMaterialsBtn.disabled, true);
    assert.equal(els.uploadWorkRefBtn.disabled, true);
    chat.render(null);
    assert.equal(els.composerInput.value, '讲清布隆过滤器', 'SSE render(null) must not wipe empty-state composer input');

    // Clearing composer back to whitespace re-disables buttons
    els.composerInput.value = '   ';
    await els.composerInput.trigger('input');
    assert.equal(els.sendDiscussBtn.disabled, true);
    assert.equal(els.generateStoryboardBtn.disabled, true);

    // Materials input enables storyboard + saveMaterials, preserves across SSE render(null)
    els.materialsInput.value = '术语：位数组与多个哈希函数';
    await els.materialsInput.trigger('input');
    assert.equal(els.sendDiscussBtn.disabled, true);
    assert.equal(els.generateStoryboardBtn.disabled, false);
    assert.equal(els.saveMaterialsBtn.disabled, false);
    chat.render(null);
    assert.equal(els.materialsInput.value, '术语：位数组与多个哈希函数', 'SSE render(null) must not wipe empty-state materials');

    // Clearing materials re-disables buttons
    els.materialsInput.value = '  ';
    await els.materialsInput.trigger('input');
    assert.equal(els.generateStoryboardBtn.disabled, true);
    assert.equal(els.saveMaterialsBtn.disabled, true);

    // Selecting a reference file enables uploadWorkRefBtn; clearing disables it
    els.workRefFile.files = [{ name: 'role.png' }];
    await els.workRefFile.trigger('change');
    assert.equal(els.uploadWorkRefBtn.disabled, false);
    els.workRefFile.files = [];
    await els.workRefFile.trigger('change');
    assert.equal(els.uploadWorkRefBtn.disabled, true);

    // Ctrl+Enter works directly from empty state
    els.composerInput.value = '用 Ctrl+Enter 发起讨论';
    await els.composerInput.trigger('input');
    let prevented = false;
    await els.composerInput.trigger('keydown', { ctrlKey: true, key: 'Enter', preventDefault() { prevented = true; } });
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(prevented, true);
    assert.equal(counts().ensureCount, 1);
    assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), ['POST /api/works/w-auto-1/messages']);
  });

  // Cmd+Enter also works directly from empty state
  await withChatHarness({}, async ({ chat, els, calls, counts }) => {
    chat.render(null);
    els.composerInput.value = '用 Cmd+Enter 发起讨论';
    await els.composerInput.trigger('input');
    await els.composerInput.trigger('keydown', { metaKey: true, key: 'Enter' });
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(counts().ensureCount, 1);
    assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), ['POST /api/works/w-auto-1/messages']);
  });
});

test('chat.js empty-state discuss creates work once, flushes materials before messages, and survives concurrent SSE render', async () => {
  const msgGate = deferred();
  const finalDetail = {
    work: { id: 'w-auto-1', title: 'LSM-Tree 写入原理', materials: '核心材料：LSM-Tree', composer_draft: '' },
    messages: [
      { role: 'user', content: '请讲清 LSM-Tree 为什么写得快' },
      { role: 'assistant', content: '它把随机写变成了**顺序写**。' },
    ],
  };

  await withChatHarness({
    onFetch: async (method, url) => {
      if (method === 'POST' && url.endsWith('/messages')) {
        await msgGate.promise;
        return jsonResp({ title: 'LSM-Tree 写入原理' });
      }
      return jsonResp({ ok: true });
    },
    onRefreshWork: async (chat) => chat.render(finalDetail),
  }, async ({ chat, els, calls, counts, byClass }) => {
    chat.render(null);
    els.materialsInput.value = '核心材料：LSM-Tree';
    await els.materialsInput.trigger('input');
    els.composerInput.value = '请讲清 LSM-Tree 为什么写得快';
    await els.composerInput.trigger('input');

    const sendPromise = els.sendDiscussBtn.trigger('click');
    await new Promise((r) => setTimeout(r, 10));

    // Order must be: ensureWork -> PUT /materials -> POST /messages (no spurious PUT /draft on brand-new work)
    assert.equal(counts().ensureCount, 1);
    assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), [
      'PUT /api/works/w-auto-1/materials',
      'POST /api/works/w-auto-1/messages',
    ]);
    assert.equal(calls[0].body.text, '核心材料：LSM-Tree');
    assert.equal(els.materialsStatus.textContent, '已保存');
    assert.equal(els.sendDiscussBtn.disabled, true);
    assert.equal(els.generateStoryboardBtn.disabled, true);
    assert.equal(byClass(els.messages, 'user').length, 1);

    // Concurrent stale SSE render(detail) before POST /messages finishes must NOT wipe user bubble or materials
    chat.render({ work: { id: 'w-auto-1', title: '未命名主题', materials: '', composer_draft: '' }, messages: [] });
    const userBubbles = byClass(els.messages, 'user');
    assert.equal(userBubbles.length, 1, 'optimistic user bubble must survive concurrent SSE render');
    assert.ok(userBubbles[0].textContent.includes('请讲清 LSM-Tree 为什么写得快'));
    assert.equal(els.materialsInput.value, '核心材料：LSM-Tree', 'saved materials must not be rolled back by stale SSE');
    assert.equal(els.materialsStatus.textContent, '已保存');

    // Streaming delta for the newly created work must render cleanly
    chat.appendDelta('w-auto-1', '正在分析**顺序写**…');
    assert.equal(byClass(els.messages, 'streaming').length, 1);

    msgGate.resolve();
    await sendPromise;

    assert.equal(counts().refreshWorkCount, 1);
    assert.equal(counts().refreshLibCount, 1);
    assert.equal(byClass(els.messages, 'user').length, 1, 'no duplicate user bubble after refresh');
    assert.equal(byClass(els.messages, 'assistant').length, 1);
    assert.equal(els.sendDiscussBtn.disabled, true, 'empty composer keeps send disabled');
    assert.equal(els.generateStoryboardBtn.disabled, false, 'existing work keeps storyboard enabled');
  });
});

test('chat.js prevents duplicate work creation and double send under concurrent clicks and Cmd+Enter', async () => {
  const ensureGate = deferred();
  await withChatHarness({
    onEnsureWork: async () => {
      await ensureGate.promise;
      return 'w-once';
    },
  }, async ({ chat, els, calls, counts }) => {
    chat.render(null);
    els.composerInput.value = '只应创建一个主题并发送一条消息';
    await els.composerInput.trigger('input');

    const p1 = els.sendDiscussBtn.trigger('click');
    const p2 = els.sendDiscussBtn.trigger('click');
    const p3 = els.composerInput.trigger('keydown', { metaKey: true, key: 'Enter' });

    assert.equal(counts().ensureCount, 1);
    assert.equal(els.sendDiscussBtn.disabled, true);
    ensureGate.resolve();
    await Promise.all([p1, p2, p3]);

    assert.equal(counts().ensureCount, 1);
    assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), ['POST /api/works/w-once/messages']);
  });
});

test('chat.js keeps newly created work and restores input on POST /messages or PUT /materials failure, and reuses workId on retry', async () => {
  // Subcase A: ensureWork + PUT /materials succeed, POST /messages fails once then succeeds on retry
  let msgAttempts = 0;
  await withChatHarness({
    onFetch: async (method, url) => {
      if (method === 'POST' && url.endsWith('/messages')) {
        msgAttempts += 1;
        if (msgAttempts === 1) return jsonResp({ error: '模型暂时繁忙' }, 503);
      }
      return jsonResp({ ok: true });
    },
    onRefreshWork: async (chat) => chat.render({
      work: { id: 'w-auto-1', title: '未命名主题', materials: '参考A', composer_draft: '' },
      messages: [],
    }),
  }, async ({ chat, els, calls, notices, counts }) => {
    chat.render(null);
    els.materialsInput.value = '参考A';
    await els.materialsInput.trigger('input');
    els.composerInput.value = '第一次发送尝试';
    await els.composerInput.trigger('input');

    await els.sendDiscussBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.equal(els.composerInput.value, '第一次发送尝试', 'composer input must be restored after POST /messages failure');
    assert.equal(els.materialsInput.value, '参考A');
    assert.equal(els.sendDiscussBtn.disabled, false);
    assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('模型暂时繁忙') && n.msg.includes('输入已保留')));

    // Retry: must reuse w-auto-1 without calling onEnsureWork or re-saving already-saved materials
    await els.sendDiscussBtn.trigger('click');
    assert.equal(counts().ensureCount, 1, 'retry must not create a second work');
    const matCalls = calls.filter((c) => c.url.endsWith('/materials'));
    const msgCalls = calls.filter((c) => c.url.endsWith('/messages'));
    assert.equal(matCalls.length, 1, 'already-saved materials need not be re-PUT on retry');
    assert.deepEqual(msgCalls.map((c) => c.url), ['/api/works/w-auto-1/messages', '/api/works/w-auto-1/messages']);
  });

  // Subcase B: ensureWork succeeds, PUT /materials fails -> aborts POST /messages, preserves inputs, retries both on same workId
  let matAttempts = 0;
  await withChatHarness({
    onFetch: async (method, url) => {
      if (method === 'PUT' && url.endsWith('/materials')) {
        matAttempts += 1;
        if (matAttempts === 1) return jsonResp({ error: '写入参考材料失败' }, 500);
      }
      return jsonResp({ ok: true });
    },
    onRefreshWork: async (chat) => chat.render({
      work: { id: 'w-auto-1', title: '未命名主题', materials: '', composer_draft: '' },
      messages: [],
    }),
  }, async ({ chat, els, calls, notices, counts }) => {
    chat.render(null);
    els.materialsInput.value = '参考B';
    await els.materialsInput.trigger('input');
    els.composerInput.value = '带材料发送';
    await els.composerInput.trigger('input');

    await els.sendDiscussBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.equal(calls.some((c) => c.url.endsWith('/messages')), false, 'must abort POST /messages when PUT /materials fails');
    assert.equal(els.composerInput.value, '带材料发送');
    assert.equal(els.materialsInput.value, '参考B');
    assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('写入参考材料失败')));

    // Retry reuses w-auto-1, retries PUT /materials, then sends POST /messages
    await els.sendDiscussBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.deepEqual(
      calls.filter((c) => c.url.endsWith('/materials') || c.url.endsWith('/messages')).map((c) => `${c.method} ${c.url}`),
      [
        'PUT /api/works/w-auto-1/materials',
        'PUT /api/works/w-auto-1/materials',
        'POST /api/works/w-auto-1/messages',
      ],
    );
  });
});

test('chat.js stays in empty state and preserves all inputs when onEnsureWork fails', async () => {
  await withChatHarness({
    onEnsureWork: async () => { throw new Error('无法创建新主题'); },
  }, async ({ chat, els, calls, notices, counts }) => {
    chat.render(null);
    els.composerInput.value = '别丢掉我的想法';
    await els.composerInput.trigger('input');
    els.materialsInput.value = '别丢掉我的参考材料';
    await els.materialsInput.trigger('input');

    await els.sendDiscussBtn.trigger('click');
    assert.equal(calls.length, 0);
    assert.equal(counts().refreshWorkCount, 0);
    assert.equal(els.composerInput.value, '别丢掉我的想法');
    assert.equal(els.materialsInput.value, '别丢掉我的参考材料');
    assert.ok(els.messages.querySelector('.empty-state'), 'must remain in empty state');
    assert.equal(els.sendDiscussBtn.disabled, false);
    assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('无法创建新主题')));

    // Save materials failure on ensureWork also preserves materials and empty state
    await els.saveMaterialsBtn.trigger('click');
    assert.equal(calls.length, 0);
    assert.equal(els.materialsInput.value, '别丢掉我的参考材料');
    assert.equal(notices.filter((n) => n.kind === 'error').length, 2);
  });
});

test('chat.js empty-state generateStoryboard works with instruction-only and materials-only inputs', async () => {
  // Instruction-only from empty state
  await withChatHarness({}, async ({ chat, els, calls, notices, counts }) => {
    chat.render(null);
    els.composerInput.value = '4页讲透 TCP 三次握手';
    await els.composerInput.trigger('input');
    assert.equal(els.generateStoryboardBtn.disabled, false);

    await els.generateStoryboardBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), ['POST /api/works/w-auto-1/storyboard/generate']);
    assert.deepEqual(calls[0].body, { instruction: '4页讲透 TCP 三次握手' });
    assert.equal(els.composerInput.value, '');
    assert.equal(counts().storyboardReadyCount, 1);
    assert.ok(notices.some((n) => n.kind === 'good'));
  });

  // Materials-only (empty composer) from empty state
  await withChatHarness({}, async ({ chat, els, calls, counts }) => {
    chat.render(null);
    els.materialsInput.value = 'SYN -> SYN-ACK -> ACK 握手过程';
    await els.materialsInput.trigger('input');
    assert.equal(els.sendDiscussBtn.disabled, true);
    assert.equal(els.generateStoryboardBtn.disabled, false);

    await els.generateStoryboardBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), [
      'PUT /api/works/w-auto-1/materials',
      'POST /api/works/w-auto-1/storyboard/generate',
    ]);
    assert.deepEqual(calls[0].body, { text: 'SYN -> SYN-ACK -> ACK 握手过程' });
    assert.deepEqual(calls[1].body, { instruction: '' });
    assert.equal(els.materialsStatus.textContent, '已保存');
    assert.equal(counts().storyboardReadyCount, 1);
  });
});

test('chat.js empty-state saveMaterials and uploadWorkRef auto-create work and complete operation', async () => {
  // Save materials from empty state
  await withChatHarness({}, async ({ chat, els, calls, counts }) => {
    chat.render(null);
    els.materialsInput.value = '专有名词：写时复制 COW';
    await els.materialsInput.trigger('input');
    assert.equal(els.saveMaterialsBtn.disabled, false);

    await els.saveMaterialsBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), ['PUT /api/works/w-auto-1/materials']);
    assert.deepEqual(calls[0].body, { text: '专有名词：写时复制 COW' });
    assert.equal(els.materialsStatus.textContent, '已保存');
  });

  // Upload reference image from empty state
  await withChatHarness({}, async ({ chat, els, calls, counts }) => {
    chat.render(null);
    els.workRefMode.value = 'style';
    els.workRefFile.value = 'C:\\fakepath\\mascot.png';
    els.workRefFile.files = [{ name: 'mascot.png', dataUrl: 'data:image/png;base64,QUJD' }];
    await els.workRefFile.trigger('change');
    assert.equal(els.uploadWorkRefBtn.disabled, false);

    await els.uploadWorkRefBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), ['POST /api/works/w-auto-1/references']);
    assert.deepEqual(calls[0].body, { name: 'mascot', use_mode: 'style', data_base64: 'data:image/png;base64,QUJD' });
    assert.equal(els.workRefFile.value, '');
    assert.equal(counts().refreshWorkCount, 1);
  });
});

test('chat.js keeps generateStoryboardBtn and saveMaterialsBtn enabled on existing works even when inputs are empty', async () => {
  await withChatHarness({}, async ({ chat, els, calls, counts }) => {
    chat.render({
      work: { id: 'w-existing', title: '已有主题', composer_draft: '', materials: '旧参考材料' },
      messages: [
        { role: 'user', content: '聊聊索引' },
        { role: 'assistant', content: '好的，我们用图书馆卡片类比。' },
      ],
    });
    assert.equal(els.sendDiscussBtn.disabled, true, 'empty composer disables sendDiscussBtn even on existing work');
    assert.equal(els.generateStoryboardBtn.disabled, false, 'existing work allows generateStoryboard with empty composer');
    assert.equal(els.saveMaterialsBtn.disabled, false);
    assert.equal(els.uploadWorkRefBtn.disabled, false);

    // Clearing existing materials must stay allowed without auto-creating a work
    els.materialsInput.value = '';
    await els.materialsInput.trigger('input');
    assert.equal(els.saveMaterialsBtn.disabled, false);
    await els.saveMaterialsBtn.trigger('click');
    assert.equal(counts().ensureCount, 0);
    assert.deepEqual(calls[0], { method: 'PUT', url: '/api/works/w-existing/materials', body: { text: '' } });

    // Generating storyboard with empty composer and empty materials works on existing work
    await els.generateStoryboardBtn.trigger('click');
    assert.equal(counts().ensureCount, 0);
    assert.deepEqual(calls[1], { method: 'POST', url: '/api/works/w-existing/storyboard/generate', body: { instruction: '' } });

    // Existing work with dirty materials flushes PUT /materials before POST /messages on discuss
    els.materialsInput.value = '补充参考材料';
    await els.materialsInput.trigger('input');
    els.composerInput.value = '结合补充材料继续讨论';
    await els.composerInput.trigger('input');
    await els.sendDiscussBtn.trigger('click');
    assert.equal(counts().ensureCount, 0);
    assert.deepEqual(
      calls.slice(2).map((c) => `${c.method} ${c.url}`),
      [
        'PUT /api/works/w-existing/materials',
        'PUT /api/works/w-existing/draft',
        'POST /api/works/w-existing/messages',
      ],
    );
    assert.equal(els.materialsStatus.textContent, '已保存');
  });
});

test('chat.js resets workRefFile, inputs, and buttons when returning from existing work to empty state, then auto-creates on next input', async () => {
  await withChatHarness({}, async ({ chat, els, calls, counts }) => {
    chat.render({
      work: { id: 'w-last', title: '最后一篇作品', composer_draft: '旧草稿', materials: '旧材料' },
      messages: [],
    });
    els.workRefFile.value = 'C:\\fakepath\\stale.png';
    els.workRefFile.files = [{ name: 'stale.png' }];
    await els.workRefFile.trigger('change');
    assert.equal(els.composerInput.value, '旧草稿');
    assert.equal(els.materialsInput.value, '旧材料');
    assert.equal(els.uploadWorkRefBtn.disabled, false);

    // Delete last work -> render(null) must reset file input + draft + materials and disable all 4 buttons
    chat.render(null);
    assert.equal(els.composerInput.value, '');
    assert.equal(els.materialsInput.value, '');
    assert.equal(els.workRefFile.value, '');
    assert.equal(els.workRefFile.files.length, 0);
    assert.equal(els.sendDiscussBtn.disabled, true);
    assert.equal(els.generateStoryboardBtn.disabled, true);
    assert.equal(els.saveMaterialsBtn.disabled, true);
    assert.equal(els.uploadWorkRefBtn.disabled, true);

    // Typing again after returning to empty state auto-creates a fresh work
    els.composerInput.value = '删除后再直接输入新建主题';
    await els.composerInput.trigger('input');
    assert.equal(els.sendDiscussBtn.disabled, false);
    await els.sendDiscussBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), ['POST /api/works/w-auto-1/messages']);
  });
});

test('chat.js empty-state saveMaterials, uploadWorkRef, and generateStoryboard preserve inputs, refresh work immediately, normalize trailing whitespace, and handle failures', async () => {
  // 1. Empty-state saveMaterials with unsaved draft + trailing newline: refreshes immediately, keeps draft, keeps '已保存' across SSE
  await withChatHarness({
    onFetch: async (method, url, body) => {
      if (method === 'PUT' && url.endsWith('/materials')) return jsonResp({ id: 'w-auto-1', materials: body.text.trim() });
      return jsonResp({ ok: true });
    },
    onRefreshWork: async (chat) => chat.render({
      work: { id: 'w-auto-1', title: '未命名主题', materials: '关键术语A', composer_draft: '' },
      messages: [],
    }),
  }, async ({ chat, els, counts }) => {
    chat.render(null);
    els.composerInput.value = '尚未发送的构思草稿';
    await els.composerInput.trigger('input');
    els.materialsInput.value = '  关键术语A\n\n';
    await els.materialsInput.trigger('input');

    await els.saveMaterialsBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.equal(counts().refreshWorkCount, 1, 'empty-state saveMaterials must refresh work immediately');
    assert.equal(els.materialsInput.value, '关键术语A', 'materialsInput must sync canonical stripped value');
    assert.equal(els.materialsStatus.textContent, '已保存');
    assert.equal(els.composerInput.value, '尚未发送的构思草稿', 'unsaved draft must survive onRefreshWork');
    assert.ok(els.messages.textContent.includes('先聊聊这篇想讲清什么'));

    // Subsequent SSE render with stripped materials must NOT clear '已保存'
    chat.render({ work: { id: 'w-auto-1', title: '未命名主题', materials: '关键术语A', composer_draft: '' }, messages: [] });
    assert.equal(els.materialsStatus.textContent, '已保存');
    assert.equal(els.composerInput.value, '尚未发送的构思草稿');
  });

  // 2. Empty-state saveMaterials fails after ensureWork: refreshes work, keeps matDirty & inputs, retry reuses workId
  let saveMatAttempts = 0;
  await withChatHarness({
    onFetch: async (method, url, body) => {
      if (method === 'PUT' && url.endsWith('/materials')) {
        saveMatAttempts += 1;
        if (saveMatAttempts === 1) return jsonResp({ error: '保存失败' }, 500);
        return jsonResp({ id: 'w-auto-1', materials: body.text.trim() });
      }
      return jsonResp({ ok: true });
    },
    onRefreshWork: async (chat) => chat.render({
      work: { id: 'w-auto-1', title: '未命名主题', materials: '', composer_draft: '' },
      messages: [],
    }),
  }, async ({ chat, els, notices, counts }) => {
    chat.render(null);
    els.materialsInput.value = '待保存材料';
    await els.materialsInput.trigger('input');
    await els.saveMaterialsBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.equal(counts().refreshWorkCount, 1, 'failed empty-state saveMaterials after ensureWork must still refresh work');
    assert.equal(els.materialsInput.value, '待保存材料');
    assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('保存失败')));

    await els.saveMaterialsBtn.trigger('click');
    assert.equal(counts().ensureCount, 1, 'retry must reuse existing workId');
    assert.equal(els.materialsStatus.textContent, '已保存');
  });

  // 3. Empty-state uploadWorkRef: preserves draft & materials across onRefreshWork; read failure does not create work; POST failure keeps workId & file for retry
  await withChatHarness({
    onRefreshWork: async (chat) => chat.render({
      work: { id: 'w-auto-1', title: '未命名主题', materials: '', composer_draft: '' },
      messages: [], references: [],
    }),
  }, async ({ chat, els, counts }) => {
    chat.render(null);
    els.composerInput.value = '未发草稿';
    await els.composerInput.trigger('input');
    els.materialsInput.value = '未存材料';
    await els.materialsInput.trigger('input');
    els.workRefFile.value = 'C:\\fakepath\\hero.png';
    els.workRefFile.files = [{ name: 'hero.png' }];
    await els.workRefFile.trigger('change');

    await els.uploadWorkRefBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.equal(counts().refreshWorkCount, 1);
    assert.equal(els.composerInput.value, '未发草稿', 'draft must survive upload onRefreshWork');
    assert.equal(els.materialsInput.value, '未存材料', 'materials must survive upload onRefreshWork');
    assert.equal(els.workRefFile.value, '');
    assert.equal(els.workRefFile.files.length, 0);
  });

  await withChatHarness({}, async ({ chat, els, calls, notices, counts }) => {
    chat.render(null);
    els.workRefFile.value = 'C:\\fakepath\\broken.png';
    els.workRefFile.files = [{ name: 'broken.png', failRead: true }];
    await els.workRefFile.trigger('change');

    await els.uploadWorkRefBtn.trigger('click');
    assert.equal(counts().ensureCount, 0, 'unreadable file must not auto-create a work');
    assert.equal(calls.length, 0);
    assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('无法读取')));
  });

  let refAttempts = 0;
  await withChatHarness({
    onFetch: async (method, url) => {
      if (method === 'POST' && url.endsWith('/references')) {
        refAttempts += 1;
        if (refAttempts === 1) return jsonResp({ error: '参考图过大' }, 413);
      }
      return jsonResp({ ok: true });
    },
    onRefreshWork: async (chat) => chat.render({
      work: { id: 'w-auto-1', title: '未命名主题', materials: '', composer_draft: '' },
      messages: [], references: [],
    }),
  }, async ({ chat, els, calls, notices, counts }) => {
    chat.render(null);
    els.workRefFile.value = 'C:\\fakepath\\role.png';
    els.workRefFile.files = [{ name: 'role.png' }];
    await els.workRefFile.trigger('change');

    await els.uploadWorkRefBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.equal(counts().refreshWorkCount, 1, 'failed empty-state upload after ensureWork must refresh work');
    assert.equal(els.workRefFile.files.length, 1, 'selected file must be preserved on upload failure');
    assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('参考图过大')));

    await els.uploadWorkRefBtn.trigger('click');
    assert.equal(counts().ensureCount, 1, 'retry upload must reuse workId');
    assert.equal(calls.filter((c) => c.url === '/api/works/w-auto-1/references').length, 2);
    assert.equal(els.workRefFile.value, '');
    assert.equal(els.workRefFile.files.length, 0);
  });

  // 4. Empty-state generateStoryboard when PUT /materials fails: aborts generate, refreshes work, preserves inputs, retry reuses workId
  let sbMatAttempts = 0;
  await withChatHarness({
    onFetch: async (method, url, body) => {
      if (method === 'PUT' && url.endsWith('/materials')) {
        sbMatAttempts += 1;
        if (sbMatAttempts === 1) return jsonResp({ error: '材料写入超时' }, 500);
        return jsonResp({ id: 'w-auto-1', materials: body.text.trim() });
      }
      return jsonResp({ ok: true });
    },
    onRefreshWork: async (chat) => chat.render({
      work: { id: 'w-auto-1', title: '未命名主题', materials: '', composer_draft: '' },
      messages: [],
    }),
  }, async ({ chat, els, calls, notices, counts }) => {
    chat.render(null);
    els.composerInput.value = '按 3 页拆解';
    await els.composerInput.trigger('input');
    els.materialsInput.value = '核心术语：幂等性';
    await els.materialsInput.trigger('input');

    await els.generateStoryboardBtn.trigger('click');
    assert.equal(counts().ensureCount, 1);
    assert.equal(counts().refreshWorkCount, 1);
    assert.equal(calls.some((c) => c.url.endsWith('/storyboard/generate')), false, 'must abort generate when PUT /materials fails');
    assert.equal(els.composerInput.value, '按 3 页拆解');
    assert.equal(els.materialsInput.value, '核心术语：幂等性');
    assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('材料写入超时')));

    await els.generateStoryboardBtn.trigger('click');
    assert.equal(counts().ensureCount, 1, 'retry generate must reuse workId');
    assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), [
      'PUT /api/works/w-auto-1/materials',
      'PUT /api/works/w-auto-1/materials',
      'POST /api/works/w-auto-1/storyboard/generate',
      'PUT /api/works/w-auto-1/draft',
    ]);
    assert.equal(counts().storyboardReadyCount, 1);
  });
});

function buildModuleDataUrl(filename, cache, salt) {
  if (cache.has(filename)) return cache.get(filename);
  let src = fs.readFileSync(path.join(JS_DIR, filename), 'utf8');
  src = src.replace(/(\bfrom\s+)(['"])\.\/([^'"]+\.js)\2/g, (_m, pre, _q, dep) => `${pre}${JSON.stringify(buildModuleDataUrl(dep, cache, salt))}`);
  const url = `data:text/javascript;base64,${Buffer.from(`${src}\n// ${salt}\n`, 'utf8').toString('base64')}`;
  cache.set(filename, url);
  return url;
}

test('app.js + chat.js runtime integration ignores stale in-flight GET /api/library resolving after ensureWork()', async () => {
  class AppEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.style = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this._value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.files = [];
      this.scrollTop = 0;
      this.scrollHeight = 120;
    }
    get value() { return this._value; }
    set value(v) { this._value = String(v); if (this._value === '') this.files = []; }
    get parentElement() { return this.parentNode; }
    get firstChild() { return this.childNodes[0] || null; }
    get firstElementChild() { return this.childNodes.find((c) => c.nodeType === 1) || null; }
    append(...nodes) {
      for (const raw of nodes) {
        const n = typeof raw === 'string' ? new AppEl(3, raw) : raw;
        if (n.nodeType === 11) {
          while (n.childNodes.length) this.appendChild(n.childNodes.shift());
        } else {
          this.appendChild(n);
        }
      }
    }
    appendChild(child) {
      if (child.nodeType === 11) {
        while (child.childNodes.length) this.appendChild(child.childNodes.shift());
        return child;
      }
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      this.childNodes.push(child);
      return child;
    }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) { this.childNodes.splice(idx, 1); child.parentNode = null; }
      return child;
    }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    contains(target) {
      if (target === this) return true;
      return this.childNodes.some((c) => c === target || (c.nodeType === 1 && c.contains(target)));
    }
    querySelector(sel) {
      if (!sel.startsWith('.')) return null;
      const cls = sel.slice(1);
      for (const c of this.childNodes) {
        if (c.nodeType !== 1) continue;
        if (c.className.split(/\s+/).includes(cls)) return c;
        const found = c.querySelector(sel);
        if (found) return found;
      }
      return null;
    }
    querySelectorAll(tag) { return findElements(this, tag); }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    removeAttribute(k) { delete this.attrs[k]; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
    async trigger(type, ev = {}) {
      for (const fn of this.listeners[type] || []) await fn({ target: this, preventDefault() {}, stopPropagation() {}, ...ev });
    }
    showModal() { this.open = true; }
    close() { this.open = false; }
    focus() { doc.activeElement = this; }
    click() { this.clickCount = (this.clickCount || 0) + 1; }
    setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }
    get textContent() {
      return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join('');
    }
    set textContent(v) {
      this.childNodes = v === '' ? [] : [new AppEl(3, String(v))];
    }
  }

  const byId = new Map();
  const getEl = (id) => {
    if (!byId.has(id)) byId.set(id, new AppEl(1, id.endsWith('Btn') ? 'button' : 'div'));
    return byId.get(id);
  };
  getEl('workRefMode').value = 'appearance';
  getEl('workTitle').textContent = '漫画工作台';
  const bodyEl = new AppEl(1, 'body');
  const doc = {
    body: bodyEl,
    activeElement: null,
    getElementById: getEl,
    addEventListener() {},
    createDocumentFragment: () => new AppEl(11, '#fragment'),
    createElement: (tag) => { const n = new AppEl(1, tag); n.ownerDocument = doc; return n; },
    createTextNode: (text) => new AppEl(3, text),
  };

  const store = new Map();
  const mockSession = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
  };
  const sseChunks = [];
  let sseWaiter = null;
  let sseClosed = false;
  const pushSse = (text) => {
    const bytes = new TextEncoder().encode(text);
    if (sseWaiter) { const w = sseWaiter; sseWaiter = null; w.resolve({ value: bytes, done: false }); }
    else sseChunks.push(bytes);
  };
  const closeSse = () => {
    sseClosed = true;
    if (sseWaiter) {
      const w = sseWaiter; sseWaiter = null;
      const err = new Error('aborted'); err.name = 'AbortError';
      w.reject(err);
    }
  };

  const staleLibStarted = deferred();
  const staleLibGate = deferred();
  const msgStarted = deferred();
  const msgGate = deferred();
  let libFetchCount = 0;
  let currentWork = null;
  let currentMessages = [];

  const prev = {
    document: globalThis.document,
    window: globalThis.window,
    location: globalThis.location,
    history: globalThis.history,
    sessionStorage: globalThis.sessionStorage,
    fetch: globalThis.fetch,
  };
  globalThis.document = doc;
  globalThis.window = { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280, innerHeight: 800 };
  globalThis.location = { hash: '', pathname: '/', search: '' };
  globalThis.history = { replaceState() {} };
  globalThis.sessionStorage = mockSession;
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    if (url === '/api/events') {
      if (sseClosed) { const err = new Error('aborted'); err.name = 'AbortError'; throw err; }
      return {
        ok: true, status: 200, headers: { get: () => 'text/event-stream' },
        body: {
          getReader: () => ({
            read: () => {
              if (sseChunks.length) return Promise.resolve({ value: sseChunks.shift(), done: false });
              if (sseClosed) { const err = new Error('aborted'); err.name = 'AbortError'; return Promise.reject(err); }
              return new Promise((resolve, reject) => { sseWaiter = { resolve, reject }; });
            },
          }),
        },
      };
    }
    if (url === '/api/connection') return jsonResp({ ready: true });
    if (url === '/api/library') {
      libFetchCount += 1;
      if (libFetchCount === 1) return jsonResp({ projects: [], standalone_works: [], trash_count: 0 });
      if (libFetchCount === 2) {
        staleLibStarted.resolve();
        await staleLibGate.promise;
        return jsonResp({ projects: [], standalone_works: [], trash_count: 0 });
      }
      return jsonResp({ projects: [], standalone_works: currentWork ? [currentWork] : [], trash_count: 0 });
    }
    if (method === 'POST' && url === '/api/works') {
      currentWork = { id: 'w-race-1', title: '未命名主题', project_id: null, materials: '', composer_draft: '' };
      return jsonResp(currentWork);
    }
    if (method === 'PUT' && url === '/api/works/w-race-1/materials') {
      currentWork = { ...currentWork, materials: body.text.trim() };
      return jsonResp(currentWork);
    }
    if (method === 'POST' && url === '/api/works/w-race-1/messages') {
      msgStarted.resolve();
      await msgGate.promise;
      currentWork = { ...currentWork, title: '竞态保护成功' };
      currentMessages = [
        { role: 'user', content: body.text },
        { role: 'assistant', content: '已收到，旧库响应没有覆盖新建主题。' },
      ];
      return jsonResp({ title: currentWork.title });
    }
    if (method === 'GET' && url === '/api/works/w-race-1') {
      return jsonResp({
        work: currentWork, project: null, messages: currentMessages,
        storyboard: null, pages: [], references: [], publication: null, active_job: null, pending_interactions: [],
      });
    }
    if (method === 'POST' && url === '/api/shutdown') return jsonResp({ ok: true });
    return jsonResp({ ok: true });
  };

  try {
    await import(buildModuleDataUrl('app.js', new Map(), `race-${Date.now()}`));
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(getEl('workTitle').textContent, '漫画工作台');
    assert.equal(getEl('sendDiscussBtn').disabled, true);

    // 1. Trigger a stale in-flight GET /api/library BEFORE user starts auto-create
    pushSse('event: library.updated\ndata: {}\n\n');
    await staleLibStarted.promise;

    // 2. While stale GET /api/library is still in flight, user enters materials + message and clicks Send
    getEl('materialsInput').value = '参考材料Z\n';
    await getEl('materialsInput').trigger('input');
    getEl('composerInput').value = '验证旧库响应不会回滚新建主题';
    await getEl('composerInput').trigger('input');
    const sendPromise = getEl('sendDiscussBtn').trigger('click');
    await msgStarted.promise;

    assert.equal(mockSession.getItem('cw_active_work'), 'w-race-1');
    assert.equal(getEl('workTitle').textContent, '未命名主题');
    assert.ok(getEl('libraryNav').textContent.includes('未命名主题'));
    assert.equal(findElements(getEl('messages')).filter((n) => n.className.includes('user')).length, 1);

    // 3. Stale GET /api/library now resolves with EMPTY standalone_works -> MUST be ignored via libSeq!
    staleLibGate.resolve();
    await new Promise((r) => setTimeout(r, 20));

    assert.equal(mockSession.getItem('cw_active_work'), 'w-race-1');
    assert.equal(getEl('workTitle').textContent, '未命名主题', 'stale GET /api/library must not roll back workTitle');
    assert.ok(getEl('libraryNav').textContent.includes('未命名主题'), 'stale GET /api/library must not wipe sidebar');
    assert.equal(getEl('materialsInput').value, '参考材料Z');
    assert.equal(getEl('materialsStatus').textContent, '已保存');
    assert.equal(
      findElements(getEl('messages')).filter((n) => n.className.includes('user')).length, 1,
      'stale GET /api/library must not clear optimistic user bubble',
    );

    // 4. Finish POST /messages and allow scheduled refreshLibrary timer (150ms) to settle cleanly
    msgGate.resolve();
    await sendPromise;
    await new Promise((r) => setTimeout(r, 180));

    assert.equal(getEl('workTitle').textContent, '竞态保护成功');
    assert.equal(findElements(getEl('messages')).filter((n) => n.className.includes('user')).length, 1);
    assert.equal(findElements(getEl('messages')).filter((n) => n.className.includes('assistant')).length, 1);
  } finally {
    closeSse();
    await new Promise((r) => setTimeout(r, 10));
    Object.assign(globalThis, prev);
  }
});

test('api.js loadAuthImage assigns cached img.src synchronously, refreshes LRU order, and preserves race protection', async () => {
  const prevFetch = globalThis.fetch;
  const prevCreate = URL.createObjectURL;
  const prevRevoke = URL.revokeObjectURL;
  let fetchCount = 0;
  const slowGate = deferred();
  const revoked = [];

  globalThis.fetch = async (url) => {
    fetchCount += 1;
    if (url === '/api/img/slow') await slowGate.promise;
    return { ok: true, status: 200, blob: async () => ({ url }) };
  };
  URL.createObjectURL = (blob) => `blob:${blob.url}`;
  URL.revokeObjectURL = (u) => { revoked.push(u); };

  try {
    const { loadAuthImage, revokeImageCache } = await import(buildModuleDataUrl('api.js', new Map(), `img-${Date.now()}`));

    // 1. Cold load is async; warm hit sets img.src synchronously before awaiting promise
    const img1 = { dataset: {}, src: '' };
    const p1 = loadAuthImage(img1, '/api/img/0');
    assert.equal(img1.src, '');
    assert.equal(await p1, 'blob:/api/img/0');
    assert.equal(img1.src, 'blob:/api/img/0');
    assert.equal(fetchCount, 1);

    const img2 = { dataset: {}, src: '' };
    const p2 = loadAuthImage(img2, '/api/img/0');
    assert.equal(img2.src, 'blob:/api/img/0', 'cache hit must assign img.src synchronously');
    assert.equal(img2.dataset.authSrc, '/api/img/0');
    assert.equal(await p2, 'blob:/api/img/0');
    assert.equal(fetchCount, 1, 'cache hit must not re-fetch');

    // 2. Race protection: in-flight slow request superseded by synchronous cache hit must not overwrite img.src
    const img3 = { dataset: {}, src: '' };
    const pSlow = loadAuthImage(img3, '/api/img/slow');
    const pCached = loadAuthImage(img3, '/api/img/0');
    assert.equal(img3.src, 'blob:/api/img/0');
    assert.equal(await pCached, 'blob:/api/img/0');
    slowGate.resolve();
    await pSlow;
    assert.equal(img3.src, 'blob:/api/img/0', 'stale async response must not overwrite synchronous cache hit');

    // 3. LRU refresh on synchronous hit: fill up to cap (60), touch /api/img/0, then add one more -> evicts /api/img/slow (or /api/img/1), NOT /api/img/0
    for (let i = 1; i <= 58; i += 1) {
      await loadAuthImage({ dataset: {}, src: '' }, `/api/img/${i}`);
    }
    const imgTouch = { dataset: {}, src: '' };
    loadAuthImage(imgTouch, '/api/img/0');
    assert.equal(imgTouch.src, 'blob:/api/img/0');
    await loadAuthImage({ dataset: {}, src: '' }, '/api/img/overflow');
    assert.ok(!revoked.includes('blob:/api/img/0'), 'touched LRU entry must not be evicted');
    assert.equal(revoked.length, 1);

    revokeImageCache();
  } finally {
    globalThis.fetch = prevFetch;
    URL.createObjectURL = prevCreate;
    URL.revokeObjectURL = prevRevoke;
  }
});

test('gallery.js updates target card in-place on chip switch & error dismiss, preserves placeholder & scroll anchor on SSE, and resets on work switch', async () => {
  const cardHeights = new Map();
  let paneRemoveCount = 0;

  const cardHeight = (card) => {
    if (card?.dataset?.galleryBar) return 0;
    const base = cardHeights.get(card.dataset.pageKey) || 600;
    const issueCount = findElements(card).filter((n) => n.className.split(/\s+/).includes('issue-item')).length;
    return base + issueCount * 70;
  };
  const paneMaxScroll = () => Math.max(0, paneGallery.children.reduce((sum, c) => sum + cardHeight(c), 0) - 600);

  class GalleryEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this._src = '';
      this.naturalWidth = 0;
      this.naturalHeight = 0;
      this._scrollTop = 0;
    }
    get scrollTop() { return this._scrollTop; }
    set scrollTop(v) {
      const n = Math.max(0, Number(v) || 0);
      this._scrollTop = this === paneGallery ? Math.min(n, paneMaxScroll()) : n;
    }
    get src() { return this._src; }
    set src(v) {
      this._src = String(v || '');
      if (this._src.startsWith('blob:')) { this.naturalWidth = 640; this.naturalHeight = 860; }
    }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) {
      for (const raw of nodes) {
        const n = typeof raw === 'string' ? new GalleryEl(3, raw) : raw;
        this.appendChild(n);
      }
    }
    appendChild(child) {
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      this.childNodes.push(child);
      return child;
    }
    removeChild(child) {
      if (this === paneGallery) paneRemoveCount += 1;
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) { this.childNodes.splice(idx, 1); child.parentNode = null; }
      if (this === paneGallery && this.childNodes.length === 0) this._scrollTop = 0; // mimic browser collapse on clear()
      return child;
    }
    replaceWith(newNode) {
      if (!this.parentNode) return;
      const idx = this.parentNode.childNodes.indexOf(this);
      if (idx === -1) return;
      const parent = this.parentNode;
      newNode.parentNode = parent;
      parent.childNodes[idx] = newNode;
      this.parentNode = null;
      if (parent === paneGallery) parent.scrollTop = parent._scrollTop; // mimic browser maxScroll clamping on height shrink
    }
    querySelector(sel) {
      const cls = sel.startsWith('.') ? sel.slice(1) : (sel.includes('.') ? sel.split('.')[1] : '');
      if (!cls) return null;
      for (const c of this.childNodes) {
        if (c.nodeType !== 1) continue;
        if (c.className.split(/\s+/).includes(cls)) return c;
        const found = c.querySelector(sel);
        if (found) return found;
      }
      return null;
    }
    getBoundingClientRect() {
      if (this === paneGallery) return { top: 100, bottom: 700, height: 600 };
      if (this.parentNode === paneGallery && this.dataset.pageKey) {
        let y = 100 - paneGallery.scrollTop;
        for (const sibling of paneGallery.children) {
          const h = cardHeight(sibling);
          if (sibling === this) return { top: y, bottom: y + h, height: h };
          y += h;
        }
      }
      return { top: 0, bottom: 0, height: 0 };
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) {
      for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev });
    }
    get textContent() {
      return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join('');
    }
    set textContent(v) {
      this.childNodes = v === '' ? [] : [new GalleryEl(3, String(v))];
    }
  }

  const paneGallery = new GalleryEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const prevCreate = URL.createObjectURL;
  const prevRevoke = URL.revokeObjectURL;
  const c6v2Gate = deferred();
  const w2Gate = deferred();

  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new GalleryEl(1, tag),
    createTextNode: (text) => new GalleryEl(3, text),
  };
  globalThis.fetch = async (url) => {
    if (url.includes('/candidates/c6-2/image')) await c6v2Gate.promise;
    if (url.includes('/candidates/w2-c1/image')) await w2Gate.promise;
    return { ok: true, status: 200, headers: { get: () => 'image/png' }, blob: async () => ({ url }) };
  };
  URL.createObjectURL = (blob) => `blob:${blob.url}`;
  URL.revokeObjectURL = () => {};

  const fiveIssues = Array.from({ length: 5 }, (_, i) => ({
    id: `iss-p6-${i + 1}`, kind: 'difference', severity: 'major',
    location: `第 ${i + 1} 格 · 对白 1`, observed: `误读${i + 1}`, expected: `原稿${i + 1}`,
  }));
  const makePage = (idx, extraCands = [], baseIssues = []) => {
    const pk = `p${idx}`;
    const base = { id: `c${idx}-1`, text_check: { decision: baseIssues.length ? 'differ' : 'pass', summary: baseIssues.length ? `${baseIssues.length}处差异` : '一致', issues: baseIssues }, review: null };
    return { page_key: pk, display_mark: `${idx}/6`, role: 'main', image_attempts: 1 + extraCands.length, adopted_candidate_id: base.id, candidates: [...extraCands, base] };
  };
  const w1Detail = {
    work: { id: 'w1', project_id: null },
    active_job: null,
    pages: [
      makePage(1), makePage(2), makePage(3), makePage(4), makePage(5),
      makePage(6, [{ id: 'c6-2', text_check: { decision: 'pass', summary: '一致', issues: [] }, review: null }], fiveIssues),
    ],
  };
  const w2Detail = {
    work: { id: 'w2', project_id: null },
    active_job: null,
    pages: [{ page_key: 'p1', display_mark: '1/1', role: 'main', image_attempts: 1, adopted_candidate_id: 'w2-c1', candidates: [{ id: 'w2-c1', text_check: null, review: null }] }],
  };

  try {
    const { createGallery } = await import(buildModuleDataUrl('gallery.js', new Map(), `gal-${Date.now()}`));
    const gallery = createGallery({ onNotify: () => {}, onRefreshWork: async () => {}, onOpenLightbox: () => {} });

    gallery.render(w1Detail);
    await new Promise((r) => setTimeout(r, 10));

    // Scroll to the very bottom of p6 (c6-1 has 5 issues -> height 950px, maxScroll = 3350)
    const getCards = () => paneGallery.children.filter((c) => c.dataset.pageKey);
    assert.equal(paneGallery.children[0].dataset.galleryBar, '1');
    paneGallery.scrollTop = 3350;
    assert.equal(paneGallery.scrollTop, 3350);
    const beforeCards = getCards();
    assert.equal(beforeCards.length, 6);
    assert.equal(cardHeight(beforeCards[5]), 950);
    assert.equal(beforeCards[5].querySelector('.gallery-img').src, 'blob:/api/works/w1/candidates/c6-1/image');
    paneRemoveCount = 0;

    // 1. Click uncached "版本 2" (0 issues -> p6 shrinks 950px -> 600px, maxScroll shrinks 3350 -> 3000):
    //    only p6 replaced in-place, scrollTop clamps cleanly to new maxScroll (3000, NOT 0), old blob placeholder kept until async load finishes
    const v2Btn = findElements(beforeCards[5], 'button').find((b) => b.textContent === '版本 2');
    assert.ok(v2Btn);
    await v2Btn.trigger('click');

    assert.equal(paneRemoveCount, 0, 'switching candidate chip must not clear paneGallery');
    for (let i = 0; i < 5; i += 1) {
      assert.strictEqual(getCards()[i], beforeCards[i], `p${i + 1} card must not be rebuilt`);
    }
    const afterP6 = getCards()[5];
    assert.notStrictEqual(afterP6, beforeCards[5], 'target p6 card should be replaced in-place');
    assert.equal(cardHeight(afterP6), 600);
    assert.equal(paneGallery.scrollTop, 3000, 'shrinking bottom card must clamp cleanly to new maxScroll without jumping to 0');
    assert.equal(afterP6.getBoundingClientRect().top, 100);
    assert.equal(afterP6.getBoundingClientRect().bottom, 700);
    const p6Img = afterP6.querySelector('.gallery-img');
    assert.equal(p6Img.src, 'blob:/api/works/w1/candidates/c6-1/image', 'uncached candidate must keep previous src placeholder');
    assert.equal(p6Img.getAttribute('width'), '640');
    assert.equal(p6Img.getAttribute('height'), '860');

    // Finish async fetch for c6-2 -> img.src swaps seamlessly to c6-2
    c6v2Gate.resolve();
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(p6Img.src, 'blob:/api/works/w1/candidates/c6-2/image');

    // 2. Click cached "版本 1（已采用）" (0 -> 5 issues, p6 grows 600px -> 950px) -> synchronously swaps to c6-1 & keeps p6 top anchored at 100
    const cardsBeforeBack = getCards();
    const v1Btn = findElements(afterP6, 'button').find((b) => b.textContent === '版本 1（已采用）');
    await v1Btn.trigger('click');
    assert.equal(paneRemoveCount, 0);
    for (let i = 0; i < 5; i += 1) assert.strictEqual(getCards()[i], cardsBeforeBack[i]);
    assert.equal(getCards()[5].querySelector('.gallery-img').src, 'blob:/api/works/w1/candidates/c6-1/image', 'cached candidate must set img.src synchronously');
    assert.equal(cardHeight(getCards()[5]), 950);
    assert.equal(paneGallery.scrollTop, 3000);
    assert.equal(getCards()[5].getBoundingClientRect().top, 100);

    // 2b. Non-clamped target height change (scrollTop = 2900 < new maxScroll 3000): p6 top stays pinned with 0px shift on both shrink & grow
    paneGallery.scrollTop = 2900;
    assert.equal(getCards()[5].getBoundingClientRect().top, 200);
    await findElements(getCards()[5], 'button').find((b) => b.textContent === '版本 2').trigger('click');
    assert.equal(paneGallery.scrollTop, 2900);
    assert.equal(getCards()[5].getBoundingClientRect().top, 200);
    await findElements(getCards()[5], 'button').find((b) => b.textContent === '版本 1（已采用）').trigger('click');
    assert.equal(paneGallery.scrollTop, 2900);
    assert.equal(getCards()[5].getBoundingClientRect().top, 200);
    paneGallery.scrollTop = 3000;

    // 3. Dismiss inline page error on p6 -> replaces only p6 in-place and preserves scrollTop
    gallery.onJobFinished({
      work_id: 'w1',
      job: { id: 'j-err', kind: 'revise', status: 'failed', error: '临时错误。', snapshot: { page_keys: ['p6'], source_candidate_id: 'c6-1' } },
    });
    assert.equal(paneRemoveCount, 0);
    assert.equal(paneGallery.scrollTop, 3000);
    const cardsBeforeClose = getCards();
    const closeBtn = findElements(cardsBeforeClose[5], 'button').find((b) => b.textContent === '关闭');
    assert.ok(closeBtn);
    await closeBtn.trigger('click');
    assert.equal(paneRemoveCount, 0);
    for (let i = 0; i < 5; i += 1) assert.strictEqual(getCards()[i], cardsBeforeClose[i]);
    assert.equal(paneGallery.scrollTop, 3000);

    // 4. SSE refresh on same workId where an earlier page (p2) grows by +150px -> in-place update + scroll anchor compensates to keep p6 pinned!
    cardHeights.set('p2', 600);
    const p6TopBeforeSse = getCards()[5].getBoundingClientRect().top;
    const origReplaceWith = GalleryEl.prototype.replaceWith;
    GalleryEl.prototype.replaceWith = function wrappedReplace(node) {
      if (this.dataset.pageKey === 'p2') cardHeights.set('p2', 750);
      return origReplaceWith.call(this, node);
    };
    try {
      gallery.render(w1Detail);
    } finally {
      GalleryEl.prototype.replaceWith = origReplaceWith;
    }
    assert.equal(paneRemoveCount, 0, 'same page_key list SSE refresh must update cards in-place without clear()');
    assert.equal(paneGallery.scrollTop, 3150, 'scrollTop must compensate +150px so visible p6 stays anchored');
    assert.equal(getCards()[5].getBoundingClientRect().top, p6TopBeforeSse);

    // 5. Same workId with changed page list (p7 added) -> falls back to clear() + rebuild, still restores anchor!
    const w1WithP7 = { ...w1Detail, pages: [...w1Detail.pages, makePage(7)] };
    gallery.render(w1WithP7);
    assert.equal(getCards().length, 7);
    assert.equal(paneGallery.scrollTop, 3150, 'same-work structural change must still restore scroll anchor');

    // 6. Switch to a different work -> clears DOM, resets scrollTop to 0, and does NOT reuse w1 image placeholder!
    gallery.render(w2Detail);
    assert.equal(paneGallery.scrollTop, 0, 'switching work must reset scrollTop to 0');
    assert.equal(getCards()[0].querySelector('.gallery-img').src, '', 'different work must not reuse old work placeholder src');
    w2Gate.resolve();
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(getCards()[0].querySelector('.gallery-img').src, 'blob:/api/works/w2/candidates/w2-c1/image');

    // 7. Graceful degradation without getBoundingClientRect: preserves scrollTop on same-work refresh and resets on work switch
    paneGallery.getBoundingClientRect = undefined;
    gallery.render(w1Detail);
    paneGallery.scrollTop = 1800;
    gallery.render(w1Detail);
    assert.equal(paneGallery.scrollTop, 1800, 'without getBoundingClientRect, same-work render must keep scrollTop');
    gallery.render(w2Detail);
    assert.equal(paneGallery.scrollTop, 0, 'without getBoundingClientRect, work switch must reset scrollTop to 0');
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
    URL.createObjectURL = prevCreate;
    URL.revokeObjectURL = prevRevoke;
  }
});

test('storyboard.js preserves scrollTop across edits and same-work refreshes and resets on work switch', async () => {
  class SbEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.disabled = false;
      this.hidden = false;
      this.scrollTop = 0;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) {
      for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new SbEl(3, n) : n);
    }
    appendChild(child) { this.childNodes.push(child); return child; }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) this.childNodes.splice(idx, 1);
      if (this === paneStoryboard && this.childNodes.length === 0) this.scrollTop = 0;
      return child;
    }
    querySelector() { return null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) {
      for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev });
    }
    get textContent() {
      return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join('');
    }
    set textContent(v) {
      this.childNodes = v === '' ? [] : [new SbEl(3, String(v))];
    }
  }

  const paneStoryboard = new SbEl(1, 'div');
  const prevDoc = globalThis.document;
  globalThis.document = {
    getElementById: (id) => (id === 'paneStoryboard' ? paneStoryboard : null),
    createElement: (tag) => new SbEl(1, tag),
    createTextNode: (text) => new SbEl(3, text),
  };

  const makeDetail = (id, title) => ({
    work: { id, title },
    active_job: null,
    storyboard: {
      revision: 1,
      stale_pages: [],
      spec: {
        title, subtitle: '', footer: '', core_question: '', art_direction: '', characters: [],
        pages: [
          { page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '第一页', panels: [{ scene: '场景1', shot_focus: '', dialogue: [{ speaker: '甲', text: '一' }], screen_text: '', interface_label: '', diagram: {} }] },
          { page_key: 'p2', role: 'main', subtitle: '', page_label: '', purpose: '第二页', panels: [{ scene: '场景2', shot_focus: '', dialogue: [{ speaker: '乙', text: '二' }], screen_text: '', interface_label: '', diagram: {} }] },
        ],
      },
    },
  });

  try {
    const { createStoryboard } = await import(buildModuleDataUrl('storyboard.js', new Map(), `sb-${Date.now()}`));
    const sb = createStoryboard({ onNotify: () => {}, onRefreshWork: async () => {}, onSwitchTab: () => {} });
    const w1 = makeDetail('w1', '作品一');
    const w2 = makeDetail('w2', '作品二');

    sb.render(w1);
    paneStoryboard.scrollTop = 920;

    // Add & delete dialogue on page 2 -> drawUI() must preserve scrollTop
    const addDlgBtns = findElements(paneStoryboard, 'button').filter((b) => b.textContent === '+ 添加对白');
    assert.equal(addDlgBtns.length, 2);
    await addDlgBtns[1].trigger('click');
    assert.equal(paneStoryboard.scrollTop, 920, 'adding dialogue must preserve storyboard scrollTop');
    const delDlgBtns = findElements(paneStoryboard, 'button').filter((b) => b.textContent === '删');
    assert.equal(delDlgBtns.length, 3);
    await delDlgBtns[2].trigger('click');
    assert.equal(paneStoryboard.scrollTop, 920, 'deleting dialogue must preserve storyboard scrollTop');

    // Same-work forced refresh -> must preserve scrollTop
    sb.render(w1, { force: true });
    assert.equal(paneStoryboard.scrollTop, 920, 'same-work render must preserve storyboard scrollTop');

    // Switch to another work -> must reset scrollTop to 0
    sb.render(w2);
    assert.equal(paneStoryboard.scrollTop, 0, 'switching work must reset storyboard scrollTop to 0');
  } finally {
    globalThis.document = prevDoc;
  }
});

test('storyboard.js default draw selection, toggles, single-page draw, auto-save before draw, and explicit page_keys submission', async () => {
  class SbEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.scrollTop = 0;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) {
      for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new SbEl(3, n) : n);
    }
    appendChild(child) { this.childNodes.push(child); return child; }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) this.childNodes.splice(idx, 1);
      return child;
    }
    querySelector(sel) {
      const m = sel.match(/^\[data-([a-z-]+)\]$/);
      if (!m) return null;
      const key = m[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      return findElements(this).find((n) => Object.prototype.hasOwnProperty.call(n.dataset, key)) || null;
    }
    querySelectorAll(sel) {
      const m = sel.match(/^\[data-([a-z-]+)\]$/);
      if (!m) return [];
      const key = m[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      return findElements(this).filter((n) => Object.prototype.hasOwnProperty.call(n.dataset, key));
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) {
      for (const fn of this.listeners[type] || []) await fn({ target: this, preventDefault() {}, ...ev });
    }
    get textContent() {
      return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join('');
    }
    set textContent(v) {
      this.childNodes = v === '' ? [] : [new SbEl(3, String(v))];
    }
  }

  const paneStoryboard = new SbEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const calls = [];
  const switchedTabs = [];
  const notices = [];
  let rev = 1;

  globalThis.document = {
    getElementById: (id) => (id === 'paneStoryboard' ? paneStoryboard : null),
    createElement: (tag) => new SbEl(1, tag),
    createTextNode: (text) => new SbEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ method, url, body });
    if (method === 'PUT' && url.endsWith('/storyboard')) {
      rev += 1;
      return jsonResp({ revision: rev, spec: body.spec, stale_pages: [] });
    }
    return jsonResp({ id: 'job-1', status: 'running' });
  };

  const makeSpec = (title) => ({
    title, subtitle: '', footer: '', core_question: '', art_direction: '', characters: [],
    pages: [
      { page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '页一', panels: [{ scene: '场景1', shot_focus: '', dialogue: [{ speaker: '甲', text: '一' }], screen_text: '', interface_label: '', diagram: {} }] },
      { page_key: 'p2', role: 'main', subtitle: '', page_label: '', purpose: '页二', panels: [{ scene: '场景2', shot_focus: '', dialogue: [{ speaker: '乙', text: '二' }], screen_text: '', interface_label: '', diagram: {} }] },
      { page_key: 'p3', role: 'main', subtitle: '', page_label: '', purpose: '页三', panels: [{ scene: '场景3', shot_focus: '', dialogue: [{ speaker: '丙', text: '三' }], screen_text: '', interface_label: '', diagram: {} }] },
    ],
  });
  const makeDetail = (overrides = {}) => ({
    work: { id: overrides.workId || 'w1', title: overrides.title || '精准选页测试' },
    active_job: null,
    storyboard: { revision: overrides.revision ?? rev, stale_pages: overrides.stalePages || ['p3'], spec: makeSpec(overrides.title || '精准选页测试') },
    pages: overrides.pages || [
      { page_key: 'p1', has_current_candidate: true, stale: false, candidates: [{ id: 'c1' }] },
      { page_key: 'p2', has_current_candidate: false, stale: false, candidates: [] },
      { page_key: 'p3', has_current_candidate: false, stale: true, candidates: [{ id: 'c3' }] },
    ],
  });

  const getCheck = (pk) => findElements(paneStoryboard, 'input').find((i) => i.dataset.drawCheck === pk);
  const getDrawBtn = () => findElements(paneStoryboard, 'button').find((b) => b.dataset.drawBtn === '1');
  const getPageDrawBtn = (pk) => findElements(paneStoryboard, 'button').find((b) => b.dataset.drawPageBtn === pk);
  const getPageCard = (pk) => findElements(paneStoryboard, 'article').find((a) => a.dataset.pageKey === pk);

  try {
    const { createStoryboard } = await import(buildModuleDataUrl('storyboard.js', new Map(), `sb-sel-${Date.now()}`));
    const sb = createStoryboard({
      onNotify: (msg, kind) => notices.push({ msg, kind }),
      onRefreshWork: async () => {},
      onSwitchTab: (tab) => switchedTabs.push(tab),
    });

    // 1. Default selection: p1 ready (unchecked), p2 todo (checked), p3 changed (checked)
    sb.render(makeDetail());
    assert.ok(getPageCard('p1').textContent.includes('已有最新画稿'));
    assert.ok(getPageCard('p2').textContent.includes('待绘制'));
    assert.ok(getPageCard('p3').textContent.includes('分镜已改，待重画'));
    assert.equal(getCheck('p1').checked, false);
    assert.equal(getCheck('p2').checked, true);
    assert.equal(getCheck('p3').checked, true);
    assert.equal(getDrawBtn().textContent, '绘制选中页（2）');
    assert.equal(getDrawBtn().disabled, false);

    // 2. Same rev SSE update where p2 finishes drawing (user hasn't manually touched selection) -> auto-deselects p2
    sb.render(makeDetail({
      pages: [
        { page_key: 'p1', has_current_candidate: true, stale: false, candidates: [{ id: 'c1' }] },
        { page_key: 'p2', has_current_candidate: true, stale: false, candidates: [{ id: 'c2' }] },
        { page_key: 'p3', has_current_candidate: false, stale: true, candidates: [{ id: 'c3' }] },
      ],
    }));
    assert.equal(getCheck('p2').checked, false);
    assert.equal(getCheck('p3').checked, true);
    assert.equal(getDrawBtn().textContent, '绘制选中页（1）');

    // 3. Reset to initial state (rev=2), manually check p1 -> select all / deselect all / select pending
    rev = 2;
    sb.render(makeDetail({ revision: 2 }));
    assert.equal(getDrawBtn().textContent, '绘制选中页（2）');
    const p1Chk = getCheck('p1');
    p1Chk.checked = true;
    await p1Chk.trigger('change');
    assert.equal(getDrawBtn().textContent, '绘制选中页（3）');
    // Same-rev unchanged SSE refresh preserves manual user selection
    sb.render(makeDetail({ revision: 2 }));
    assert.equal(getCheck('p1').checked, true);
    assert.equal(getDrawBtn().textContent, '绘制选中页（3）');

    // Toggle "取消全选" -> 0 selected, draw button disabled + plain Chinese hint shown
    const selectAllBtn = findElements(paneStoryboard, 'button').find((b) => b.dataset.selectAllBtn === '1');
    assert.equal(selectAllBtn.textContent, '取消全选');
    await selectAllBtn.trigger('click');
    assert.equal(getDrawBtn().textContent, '绘制选中页（0）');
    assert.equal(getDrawBtn().disabled, true);
    assert.ok(paneStoryboard.textContent.includes('请先勾选要绘制的页面'));

    // Click "仅选待绘" -> restores p2 & p3
    const selectPendingBtn = findElements(paneStoryboard, 'button').find((b) => b.dataset.selectPendingBtn === '1');
    await selectPendingBtn.trigger('click');
    assert.equal(getCheck('p1').checked, false);
    assert.equal(getCheck('p2').checked, true);
    assert.equal(getCheck('p3').checked, true);
    assert.equal(getDrawBtn().textContent, '绘制选中页（2）');

    // 4. Click top "绘制选中页（2）" -> sends explicit page_keys: ['p2', 'p3'] and switches to gallery
    await getDrawBtn().trigger('click');
    assert.equal(calls.length, 1);
    assert.equal(calls[0].method, 'POST');
    assert.equal(calls[0].url, '/api/works/w1/draw');
    assert.deepEqual(calls[0].body.page_keys, ['p2', 'p3']);
    assert.ok(calls[0].body.request_id);
    assert.deepEqual(switchedTabs, ['gallery']);

    // 5. Dirty edit + click single-page "绘制此页" on p1 -> auto-saves storyboard first, then draws ONLY ['p1']
    const titleInput = findElements(paneStoryboard, 'input').find((i) => i.attrs['aria-label'] === '漫画标题');
    titleInput.value = '修改后标题';
    await titleInput.trigger('input');
    assert.equal(sb.isDirty(), true);
    await getPageDrawBtn('p1').trigger('click');
    assert.equal(calls.length, 3);
    assert.equal(calls[1].method, 'PUT');
    assert.equal(calls[1].url, '/api/works/w1/storyboard');
    assert.equal(calls[1].body.spec.title, '修改后标题');
    assert.equal(calls[2].method, 'POST');
    assert.equal(calls[2].url, '/api/works/w1/draw');
    assert.deepEqual(calls[2].body.page_keys, ['p1']);
    assert.deepEqual(switchedTabs, ['gallery', 'gallery']);
    assert.ok(notices.some((n) => n.kind === 'good' && n.msg.includes('p1')));

    // 6. Regression: cancel-all -> single-page draw p1 -> same-rev refresh after p1 becomes ready auto-checks remaining todo pages (p2/p3) and unchecks p1!
    rev = 10;
    const twoPageSpec = {
      title: '两页选页同步', subtitle: '', footer: '', core_question: '', art_direction: '', characters: [],
      pages: [
        { page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '页一', panels: [{ scene: '场景1', shot_focus: '', dialogue: [{ speaker: '甲', text: '一' }], screen_text: '', interface_label: '', diagram: {} }] },
        { page_key: 'app1', role: 'appendix', subtitle: '', page_label: '附页', purpose: '页二', panels: [{ scene: '场景2', shot_focus: '', dialogue: [{ speaker: '乙', text: '二' }], screen_text: '', interface_label: '', diagram: {} }] },
      ],
    };
    const twoDetail = (p1Ready, app1Ready) => ({
      work: { id: 'w-sync', title: '两页选页同步' },
      active_job: null,
      storyboard: { revision: 1, stale_pages: [], spec: twoPageSpec },
      pages: [
        { page_key: 'p1', has_current_candidate: p1Ready, stale: false, candidates: p1Ready ? [{ id: 'cp1' }] : [] },
        { page_key: 'app1', has_current_candidate: app1Ready, stale: false, candidates: app1Ready ? [{ id: 'ca1' }] : [] },
      ],
    });
    sb.render(twoDetail(false, false));
    assert.equal(getDrawBtn().textContent, '绘制选中页（2）');
    // Uncheck all (sets selectionUserTouched = true)
    await findElements(paneStoryboard, 'button').find((b) => b.dataset.selectAllBtn === '1').trigger('click');
    assert.equal(getDrawBtn().textContent, '绘制选中页（0）');
    // Click single-page draw on p1 -> startDraw resets selectionUserTouched so SSE refresh syncs cleanly
    await getPageDrawBtn('p1').trigger('click');
    sb.render(twoDetail(true, false));
    assert.equal(getCheck('p1').checked, false, 'p1 became ready and must be unchecked');
    assert.equal(getCheck('app1').checked, true, 'remaining todo app1 must be auto-checked');
    assert.equal(getDrawBtn().textContent, '绘制选中页（1）');

    // 7. Regression: manually check ready p1 -> click 绘制选中页 -> same-rev refresh after draw completes auto-unchecks ready p1
    getCheck('p1').checked = true;
    await getCheck('p1').trigger('change');
    assert.equal(getDrawBtn().textContent, '绘制选中页（2）');
    await getDrawBtn().trigger('click');
    sb.render(twoDetail(true, true));
    assert.equal(getCheck('p1').checked, false);
    assert.equal(getCheck('app1').checked, false);
    assert.equal(getDrawBtn().textContent, '绘制选中页（0）');
    assert.equal(getDrawBtn().disabled, true);

    // 8. Regression: manual selection + incremental sync when one page changes state externally while unchanged pages keep user choice
    sb.render(makeDetail({
      workId: 'w-inc',
      revision: 1,
      stalePages: [],
      pages: [
        { page_key: 'p1', has_current_candidate: true, stale: false, candidates: [{ id: 'c1' }] },
        { page_key: 'p2', has_current_candidate: false, stale: false, candidates: [] },
        { page_key: 'p3', has_current_candidate: false, stale: false, candidates: [] },
      ],
    }));
    // User manually checks p1 (ready) and unchecks p3 (todo) -> {p1, p2}
    getCheck('p1').checked = true;
    await getCheck('p1').trigger('change');
    getCheck('p3').checked = false;
    await getCheck('p3').trigger('change');
    assert.equal(getCheck('p1').checked, true);
    assert.equal(getCheck('p2').checked, true);
    assert.equal(getCheck('p3').checked, false);
    // Gallery finishes drawing p2 -> p2 transitions todo -> ready; p1 & p3 states unchanged!
    sb.render(makeDetail({
      workId: 'w-inc',
      revision: 1,
      stalePages: [],
      pages: [
        { page_key: 'p1', has_current_candidate: true, stale: false, candidates: [{ id: 'c1' }] },
        { page_key: 'p2', has_current_candidate: true, stale: false, candidates: [{ id: 'c2' }] },
        { page_key: 'p3', has_current_candidate: false, stale: false, candidates: [] },
      ],
    }));
    assert.equal(getCheck('p1').checked, true, 'unchanged ready p1 must keep manual check');
    assert.equal(getCheck('p2').checked, false, 'newly ready p2 must be incrementally unchecked');
    assert.equal(getCheck('p3').checked, false, 'unchanged todo p3 must keep manual uncheck');

    // 9. Regression: click "仅选待绘" restores default & resets selectionUserTouched so subsequent state updates auto-sync
    await findElements(paneStoryboard, 'button').find((b) => b.dataset.selectPendingBtn === '1').trigger('click');
    assert.equal(getCheck('p1').checked, false);
    assert.equal(getCheck('p2').checked, false);
    assert.equal(getCheck('p3').checked, true);
    sb.render(makeDetail({
      workId: 'w-inc',
      revision: 1,
      stalePages: [],
      pages: [
        { page_key: 'p1', has_current_candidate: true, stale: false, candidates: [{ id: 'c1' }] },
        { page_key: 'p2', has_current_candidate: true, stale: false, candidates: [{ id: 'c2' }] },
        { page_key: 'p3', has_current_candidate: true, stale: false, candidates: [{ id: 'c3' }] },
      ],
    }));
    assert.equal(getCheck('p3').checked, false, 'after 仅选待绘, subsequent ready update must auto-sync');
    assert.equal(getDrawBtn().textContent, '绘制选中页（0）');

    // 10. Regression: add page & delete page update selectedDrawPages and draw button count
    await findElements(paneStoryboard, 'button').find((b) => b.textContent === '+ 添加页面').trigger('click');
    assert.equal(getCheck('p4').checked, true, 'newly added page must be selected for draw');
    assert.equal(getDrawBtn().textContent, '绘制选中页（1）');
    const delBtnP4 = findElements(getPageCard('p4'), 'button').find((b) => b.textContent === '删页');
    await delBtnP4.trigger('click');
    assert.equal(getCheck('p4'), undefined);
    assert.equal(getDrawBtn().textContent, '绘制选中页（0）');
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('settings.js loads, edits, and saves draw_concurrency and renders updated auto-repair copy', async () => {
  class SetEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.open = false;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) {
      for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new SetEl(3, n) : n);
    }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) this.childNodes.splice(idx, 1);
      return child;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) {
      for (const fn of this.listeners[type] || []) await fn({ target: this, preventDefault() {}, ...ev });
    }
    showModal() { this.open = true; }
    close() { this.open = false; }
    get textContent() {
      return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join('');
    }
    set textContent(v) {
      this.childNodes = v === '' ? [] : [new SetEl(3, String(v))];
    }
  }

  const dlg = new SetEl(1, 'dialog');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const putPayloads = [];
  let connUpdated = 0;
  let settingsGate = null;
  let failSettingsGet = false;

  globalThis.document = {
    getElementById: (id) => (id === 'settingsDialog' ? dlg : null),
    createElement: (tag) => new SetEl(1, tag),
    createTextNode: (text) => new SetEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    if (method === 'GET' && url === '/api/settings') {
      if (settingsGate) await settingsGate.promise;
      if (failSettingsGet) return jsonResp({ error: '读取设置失败' }, 500);
      return jsonResp({
        revision: 2, model: 'gpt-5.4', system_prompt: 'sys', personal_prompt: 'per',
        enable_visual_review: false, enable_auto_repair: true, draw_concurrency: 2, codex_path: '',
      });
    }
    if (method === 'GET' && url === '/api/runtime') return jsonResp({ build: { label: 'test' } });
    if (method === 'GET' && url === '/api/connection') return jsonResp({ ready: true, models: [{ id: 'gpt-5.4', name: 'GPT-5.4' }] });
    if (method === 'PUT' && url === '/api/settings') {
      const body = JSON.parse(opts.body);
      putPayloads.push(body);
      return jsonResp({ ...body, revision: 3 });
    }
    return jsonResp({});
  };

  try {
    const { createSettings } = await import(buildModuleDataUrl('settings.js', new Map(), `set-${Date.now()}`));
    const settings = createSettings({
      onNotify: () => {},
      onConnectionLoaded: () => {},
      onConnectionUpdated: async () => { connUpdated += 1; },
    });
    await settings.open();
    assert.equal(dlg.open, true);

    const getConcSel = () => findElements(dlg, 'select').find((s) => s.attrs.id === 'settingsDrawConcurrency');
    const getPerInput = () => findElements(dlg, 'textarea').find((t) => t.attrs.id === 'settingsPersonalPrompt');
    assert.ok(getConcSel(), 'draw_concurrency select must exist');
    assert.equal(getConcSel().value, '2');
    assert.ok(dlg.textContent.includes('发现明确文字差异时自动发起一次定向修复（视觉复核建议留待人工审阅）'));

    // Edit draft then cancel -> reopening must NOT flash or retain canceled dirty draft while GET is in-flight or fails
    getConcSel().value = '1';
    await getConcSel().trigger('change');
    getPerInput().value = '已取消的脏草稿';
    await getPerInput().trigger('input');
    const cancelBtn = findElements(dlg, 'button').find((b) => b.textContent === '取消');
    await cancelBtn.trigger('click');
    assert.equal(dlg.open, false);

    settingsGate = deferred();
    failSettingsGet = true;
    const reopenPromise = settings.open();
    // Synchronously before GET /api/settings resolves, dialog already shows clean saved values (2 & 'per')
    assert.equal(getConcSel().value, '2', 'reopen must not flash canceled draw_concurrency draft');
    assert.equal(getPerInput().value, 'per', 'reopen must not flash canceled personal_prompt draft');
    settingsGate.resolve();
    await reopenPromise;
    assert.equal(getConcSel().value, '2', 'failed GET /api/settings must not leave canceled draft');
    assert.equal(getPerInput().value, 'per');
    assert.ok(dlg.textContent.includes('读取设置失败'));

    settingsGate = null;
    failSettingsGet = false;
    await settings.open();
    getConcSel().value = '4';
    await getConcSel().trigger('change');
    const form = findElements(dlg, 'form')[0];
    await form.trigger('submit');

    assert.equal(putPayloads.length, 1);
    assert.strictEqual(putPayloads[0].draw_concurrency, 4);
    assert.equal(putPayloads[0].revision, 2);
    assert.equal(dlg.open, false);
    assert.equal(connUpdated, 1);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('chat.js tracks multi-page parallel progress in activeJobBanner and clears on job change, completion, and work switch', async () => {
  await withChatHarness({}, async ({ chat, els }) => {
    const baseDetail = (workId, activeJob) => ({
      work: { id: workId, title: '并发进度', materials: '', composer_draft: '' },
      messages: [],
      active_job: activeJob,
      pending_interactions: [],
    });

    chat.render(baseDetail('w1', { id: 'job-1', kind: 'draw' }));
    assert.equal(els.activeJobBanner.hidden, false);
    assert.ok(els.activeJobBanner.textContent.includes('正在绘制整页漫画…'));

    // Single page progress
    chat.updateProgress({ job_id: 'job-1', page_key: 'p1', message: '正在生成画面…' });
    assert.ok(els.activeJobBanner.textContent.includes('正在绘制整页漫画：p1 · 正在生成画面…'));

    // Second page joins concurrently -> compact single-line multi-page summary
    chat.updateProgress({ job_id: 'job-1', page_key: 'p2', message: '正在核对文字…' });
    assert.ok(els.activeJobBanner.textContent.includes('正在绘制整页漫画：共 2 页并行（p1、p2）· 详见各页卡片'));

    // Update p1 in place + ignore unrelated job_id
    chat.updateProgress({ job_id: 'job-1', page_key: 'p1', message: '正在核对文字…' });
    chat.updateProgress({ job_id: 'other-job', page_key: 'p3', message: '不应显示' });
    assert.ok(els.activeJobBanner.textContent.includes('共 2 页并行（p1、p2）· 详见各页卡片'));
    assert.ok(!els.activeJobBanner.textContent.includes('p3'));

    // New job_id clears old pageProgress
    chat.render(baseDetail('w1', { id: 'job-2', kind: 'draw' }));
    assert.ok(!els.activeJobBanner.textContent.includes('p1'));
    assert.ok(els.activeJobBanner.textContent.includes('正在绘制整页漫画…'));

    // Job finishes -> banner hidden and progress cleared
    chat.updateProgress({ job_id: 'job-2', page_key: 'p3', message: '收尾中…' });
    assert.ok(els.activeJobBanner.textContent.includes('p3 · 收尾中…'));
    chat.render(baseDetail('w1', null));
    assert.equal(els.activeJobBanner.hidden, true);

    // Switching work clears stale progress
    chat.render(baseDetail('w1', { id: 'job-3', kind: 'draw' }));
    chat.updateProgress({ job_id: 'job-3', page_key: 'p1', message: '绘制中…' });
    chat.render(baseDetail('w2', { id: 'job-3', kind: 'draw' }));
    assert.ok(!els.activeJobBanner.textContent.includes('p1'));
  });
});

test('gallery.js supports AI refine toggle, guided clean redraw payload, empty-note guard, failure retry, and work-switch reset', async () => {
  class El {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) {
      for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new El(3, n) : n);
    }
    appendChild(child) { this.childNodes.push(child); return child; }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) this.childNodes.splice(idx, 1);
      return child;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) {
      for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev });
    }
    get textContent() {
      return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join('');
    }
    set textContent(v) {
      this.childNodes = v === '' ? [] : [new El(3, String(v))];
    }
  }

  const paneGallery = new El(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const postCalls = [];
  let jobSeq = 0;

  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new El(1, tag),
    createTextNode: (text) => new El(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    if (opts.method === 'POST') {
      jobSeq += 1;
      const body = opts.body ? JSON.parse(opts.body) : null;
      postCalls.push({ url, body });
      const kind = url.endsWith('/redraw') ? 'redraw' : 'revise';
      return {
        ok: true, status: 200,
        headers: { get: () => 'application/json' },
        json: async () => ({ id: `job-${jobSeq}`, kind, status: 'running' }),
      };
    }
    return { ok: false, status: 404, headers: { get: () => '' }, blob: async () => ({}) };
  };

  try {
    const { createGallery } = await loadGalleryModule();
    const notices = [];
    const makeWork = (wid, cid) => ({
      work: { id: wid, project_id: null },
      active_job: null,
      pages: [{
        page_key: 'p1',
        display_mark: '1/1',
        role: 'main',
        image_attempts: 1,
        adopted_candidate_id: null,
        candidates: [{
          id: cid,
          text_check: {
            decision: 'differ',
            summary: '发现 1 处差异。',
            issues: [
              { id: 'iss-1', kind: 'difference', severity: 'major', location: '第 1 格 · 对白 1', observed: '错字', expected: '正字', instruction: '改为正字' },
            ],
          },
          review: null,
        }],
      }],
    });
    const w1 = makeWork('w1', 'cand-1');
    const gallery = createGallery({
      onNotify: (msg, kind) => notices.push({ msg, kind }),
      onRefreshWork: async () => gallery.render({ ...w1, active_job: { id: `job-${jobSeq}` } }),
      onOpenLightbox: () => {},
    });
    gallery.render(w1);

    const findByClass = (root, cls) => findElements(root).filter((n) => n.className.split(/\s+/).includes(cls));
    const findButton = (root, text) => findElements(root, 'button').find((b) => b.textContent === text);
    const findNoteInput = (root) => findElements(root, 'input').find((i) => i.attrs.type === 'text');
    const findIssueChecks = (root) => findByClass(root, 'issue-item').map((lbl) => findElements(lbl, 'input')[0]);
    const findRefineCheck = (root) => findElements(root, 'label')
      .find((lbl) => lbl.textContent.includes('先由 AI 看图润色定位指令'))
      ?.childNodes.find((n) => n.tag === 'input');

    // Default refine checkbox is unchecked
    const refineChk0 = findRefineCheck(paneGallery);
    assert.ok(refineChk0, 'AI refine checkbox must render');
    assert.equal(refineChk0.checked, false);

    // 1. Clicking 带说明重画此页 with empty note & no checked issues shows friendly reminder without POST
    await findButton(paneGallery, '带说明重画此页').trigger('click');
    assert.equal(postCalls.length, 0);
    assert.ok(notices.some((n) => n.msg.includes('请先填写补充说明或勾选问题') && n.msg.includes('重画此页')));

    // 2. Check issue + fill note + enable AI refine -> click 带说明重画此页 sends guided redraw payload
    const chk = findIssueChecks(paneGallery)[0];
    chk.checked = true;
    await chk.trigger('change');
    const noteEl = findNoteInput(paneGallery);
    noteEl.value = '第1格笔记本顶盖背面不要显示文字';
    await noteEl.trigger('input');
    refineChk0.checked = true;
    await refineChk0.trigger('change');

    await findButton(paneGallery, '带说明重画此页').trigger('click');
    assert.equal(postCalls.length, 1);
    assert.equal(postCalls[0].url, '/api/works/w1/pages/p1/redraw');
    assert.equal(postCalls[0].body.refine_prompt, true);
    assert.equal(postCalls[0].body.source_candidate_id, 'cand-1');
    assert.ok(postCalls[0].body.note.includes('第1格笔记本顶盖背面不要显示文字'));
    assert.ok(postCalls[0].body.note.includes('第 1 格 · 对白 1'));
    assert.ok(postCalls[0].body.note.includes('改为正字'));
    assert.equal(findRefineCheck(paneGallery).checked, true);

    // 3. Guided redraw failure preserves note, checked issue, refine checkbox and shows 重试本次重画
    gallery.onJobFinished({
      work_id: 'w1',
      job: {
        id: 'job-1', kind: 'redraw', status: 'failed', error: '临时绘图超时。',
        snapshot: { page_keys: ['p1'], note: postCalls[0].body.note, source_candidate_id: 'cand-1' },
      },
      error_detail: '错误类型：timeout',
    });
    assert.equal(findNoteInput(paneGallery).value, '第1格笔记本顶盖背面不要显示文字');
    assert.equal(findIssueChecks(paneGallery)[0].checked, true);
    assert.equal(findRefineCheck(paneGallery).checked, true);
    const errBox = findByClass(paneGallery, 'page-error-box')[0];
    assert.ok(errBox);
    assert.ok(errBox.textContent.includes('你填写的修改意见和勾选已保留'));
    const retryRedrawBtn = findButton(errBox, '重试本次重画');
    assert.ok(retryRedrawBtn && !retryRedrawBtn.disabled);

    // 4. Clicking 重试本次重画 resends guided redraw with fresh request_id and refine_prompt=true
    await retryRedrawBtn.trigger('click');
    assert.equal(postCalls.length, 2);
    assert.equal(postCalls[1].url, '/api/works/w1/pages/p1/redraw');
    assert.equal(postCalls[1].body.refine_prompt, true);
    assert.equal(postCalls[1].body.source_candidate_id, 'cand-1');
    assert.notEqual(postCalls[1].body.request_id, postCalls[0].body.request_id);

    // 5. Completing guided redraw clears note and error box
    gallery.onJobFinished({
      work_id: 'w1',
      job: { id: 'job-2', kind: 'redraw', status: 'completed', error: '', snapshot: { page_keys: ['p1'], note: postCalls[1].body.note } },
      error_detail: '',
    });
    assert.equal(findNoteInput(paneGallery).value, '');
    assert.equal(findByClass(paneGallery, 'page-error-box').length, 0);

    // 6. Revise also forwards refine_prompt=true when checked
    await findButton(paneGallery, '按勾选问题修此页').trigger('click');
    assert.equal(postCalls.length, 3);
    assert.equal(postCalls[2].url, '/api/works/w1/pages/p1/revise');
    assert.equal(postCalls[2].body.refine_prompt, true);

    // 7. Switching work resets refineByPage to unchecked
    gallery.render(makeWork('w2', 'cand-2'));
    assert.equal(findRefineCheck(paneGallery).checked, false);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('gallery.js triggers onDiscussCandidate with accurate pageKey, candidateId, displayMark, and versionLabel', async () => {
  class El {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new El(3, n) : n); }
    appendChild(child) { this.childNodes.push(child); return child; }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) this.childNodes.splice(i, 1); return child; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new El(3, String(v))]; }
  }

  const paneGallery = new El(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new El(1, tag),
    createTextNode: (text) => new El(3, text),
  };
  globalThis.fetch = async () => ({ ok: false, status: 404, headers: { get: () => '' }, blob: async () => ({}) });

  try {
    const { createGallery } = await loadGalleryModule();
    const discussed = [];
    const gallery = createGallery({
      onNotify: () => {},
      onRefreshWork: async () => {},
      onOpenLightbox: () => {},
      onDiscussCandidate: (info) => discussed.push(info),
    });
    gallery.render({
      work: { id: 'w1', project_id: null },
      active_job: null,
      pages: [{
        page_key: 'p1', display_mark: '1/3', role: 'main', image_attempts: 2, adopted_candidate_id: null,
        candidates: [
          { id: 'c-v2', text_check: null, review: null },
          { id: 'c-v1', text_check: null, review: null },
        ],
      }],
    });
    const findBtn = (txt) => findElements(paneGallery, 'button').find((b) => b.textContent === txt);
    await findBtn('发到讨论区诊断').trigger('click');
    assert.deepEqual(discussed[0], { pageKey: 'p1', candidateId: 'c-v2', displayMark: '1/3', versionLabel: '版本 2' });

    await findBtn('版本 1').trigger('click');
    await findBtn('发到讨论区诊断').trigger('click');
    assert.deepEqual(discussed[1], { pageKey: 'p1', candidateId: 'c-v1', displayMark: '1/3', versionLabel: '版本 1' });
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('chat.js supports attached candidate preview/remove/blank-send/failure-restore, stream marker hiding, and 3 one-click action buttons', async () => {
  let failMessageOnce = false;
  let failRedrawOnRewrite = false;
  await withChatHarness({
    onFetch: async (method, url) => {
      if (method === 'GET' && url.endsWith('/image')) {
        return { ok: true, status: 200, headers: { get: () => 'image/png' }, blob: async () => new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' }) };
      }
      if (method === 'POST' && url.endsWith('/messages') && failMessageOnce) {
        failMessageOnce = false;
        return jsonResp({ error: '讨论服务暂时超时' }, 503);
      }
      if (method === 'POST' && url.endsWith('/redraw') && failRedrawOnRewrite) {
        failRedrawOnRewrite = false;
        return jsonResp({ error: '绘制队列正忙' }, 409);
      }
      return jsonResp({ ok: true });
    },
  }, async ({ chat, els, calls, notices, byClass, switchedTabs, counts }) => {
    const baseDetail = (messages = [], activeJob = null) => ({
      work: { id: 'w1', title: '诊断联动', materials: '', composer_draft: '' },
      messages, active_job: activeJob, pending_interactions: [],
    });
    chat.render(baseDetail());
    assert.equal(els.composerAttachment.hidden, true);
    assert.equal(els.sendDiscussBtn.disabled, true);

    // 1. Attach candidate -> renders thumbnail + label + remove button, enables send even with empty composer
    chat.attachCandidate({ pageKey: 'p1', candidateId: 'c4', displayMark: '1/6', versionLabel: '版本 4' });
    assert.equal(els.composerAttachment.hidden, false);
    assert.ok(els.composerAttachment.textContent.includes('已附画稿：1/6 · 版本 4'));
    assert.equal(findElements(els.composerAttachment, 'img').length, 1);
    assert.equal(els.sendDiscussBtn.disabled, false);

    // Clicking remove hides attachment and disables empty send
    const removeBtn = findElements(els.composerAttachment, 'button').find((b) => b.attrs['aria-label'] === '移除所附画稿');
    assert.ok(removeBtn);
    await removeBtn.trigger('click');
    assert.equal(els.composerAttachment.hidden, true);
    assert.equal(els.sendDiscussBtn.disabled, true);

    // 2. Attach again + blank composer send -> uses default Chinese prompt + candidate_id + page_key
    chat.attachCandidate({ pageKey: 'p1', candidateId: 'c4', displayMark: '1/6', versionLabel: '版本 4' });
    await els.sendDiscussBtn.trigger('click');
    const msgCalls1 = calls.filter((c) => c.method === 'POST' && c.url === '/api/works/w1/messages');
    assert.equal(msgCalls1.length, 1);
    assert.deepEqual(msgCalls1[0].body, {
      text: '请帮我诊断这张画稿的问题，并给出具体修改方案。',
      candidate_id: 'c4',
      page_key: 'p1',
    });
    assert.equal(els.composerAttachment.hidden, true);

    // 3. Failure restores both attachment and typed draft
    chat.attachCandidate({ pageKey: 'p1', candidateId: 'c4', displayMark: '1/6', versionLabel: '版本 4' });
    els.composerInput.value = '第2格笔记本背面怎么又有字了？';
    await els.composerInput.trigger('input');
    failMessageOnce = true;
    await els.sendDiscussBtn.trigger('click');
    assert.equal(els.composerInput.value, '第2格笔记本背面怎么又有字了？');
    assert.equal(els.composerAttachment.hidden, false);
    assert.ok(els.composerAttachment.textContent.includes('已附画稿：1/6 · 版本 4'));

    // Switching work clears attachment
    chat.render({ work: { id: 'w2', title: '另一篇', materials: '', composer_draft: '' }, messages: [] });
    assert.equal(els.composerAttachment.hidden, true);

    // 4. Streaming delta hides trailing [[ACTION:...]] and [[TITLE:...]] markers
    chat.render(baseDetail());
    chat.appendDelta('w1', '问题根因是机位冲突。\n[[ACTION: {"recommended_mode":"rewrite_and_redraw","positive_instruction":"侧后方');
    await new Promise((r) => setTimeout(r, 30));
    const streamEl = byClass(els.messages, 'streaming')[0];
    assert.ok(streamEl);
    assert.ok(streamEl.textContent.includes('问题根因是机位冲突。'));
    assert.ok(!streamEl.textContent.includes('[[ACTION:'));
    assert.ok(!streamEl.textContent.includes('recommended_mode'));
    chat.clearStream();

    // 5. Render user attachment tag + assistant 3 one-click action buttons (and disabled when activeJob is running)
    const actionMeta = {
      page_key: 'p1', candidate_id: 'c4', version_label: '版本 4', display_mark: '1/6',
      recommended_mode: 'rewrite_and_redraw',
      positive_instruction: '第2格采用角色右后方视角，笔记本单面屏幕朝向角色，顶盖背面纯色空白。',
      storyboard_rewrite_instruction: '将第2格机位改为侧后方视角，明确单面屏幕结构。',
    };
    const diagMessages = [
      { id: 1, role: 'user', content: '第2格双屏怎么修？', meta: { attachment: { page_key: 'p1', candidate_id: 'c4', version_label: '版本 4', display_mark: '1/6' } } },
      { id: 2, role: 'assistant', content: '这是**分镜机位冲突**，建议先改本页分镜再干净重画。', meta: { action: actionMeta } },
    ];
    chat.render(baseDetail(diagMessages, { id: 'job-busy', kind: 'draw' }));
    assert.equal(byClass(els.messages, 'msg-attachment').length, 1);
    assert.ok(byClass(els.messages, 'msg-attachment')[0].textContent.includes('已附画稿：1/6 · 版本 4'));
    const proposalBusy = byClass(els.messages, 'action-proposal')[0];
    assert.ok(proposalBusy);
    assert.ok(proposalBusy.textContent.includes('建议：更新本页分镜并干净重画'));
    assert.ok(findElements(proposalBusy, 'button').every((b) => b.disabled), 'action buttons must be disabled while activeJob runs');

    // Idle state enables all 3 buttons; recommended button has primary class
    chat.render(baseDetail(diagMessages, null));
    const getActionBtn = (label) => findElements(byClass(els.messages, 'action-proposal')[0], 'button').find((b) => b.textContent === label);
    assert.ok(getActionBtn('更新本页分镜并重画').className.includes('primary'));
    assert.ok(!getActionBtn('按方案微调此页').className.includes('primary'));
    assert.ok(!getActionBtn('不改分镜，带说明干净重画').className.includes('primary'));

    // 5a. Click 按方案微调此页 -> POST /pages/p1/revise + switch gallery
    const beforeA = calls.length;
    await getActionBtn('按方案微调此页').trigger('click');
    const afterA = calls.slice(beforeA).filter((c) => c.method === 'POST');
    assert.equal(afterA.length, 1);
    assert.equal(afterA[0].url, '/api/works/w1/pages/p1/revise');
    assert.equal(afterA[0].body.candidate_id, 'c4');
    assert.deepEqual(afterA[0].body.selected_issue_ids, []);
    assert.equal(afterA[0].body.note, actionMeta.positive_instruction);
    assert.ok(afterA[0].body.request_id);
    assert.equal(switchedTabs.at(-1), 'gallery');

    // 5b. Click 不改分镜，带说明干净重画 -> POST /pages/p1/redraw + switch gallery
    const beforeB = calls.length;
    await getActionBtn('不改分镜，带说明干净重画').trigger('click');
    const afterB = calls.slice(beforeB).filter((c) => c.method === 'POST');
    assert.equal(afterB.length, 1);
    assert.equal(afterB[0].url, '/api/works/w1/pages/p1/redraw');
    assert.equal(afterB[0].body.note, actionMeta.positive_instruction);
    assert.equal(afterB[0].body.source_candidate_id, 'c4');
    assert.ok(afterB[0].body.request_id);
    assert.equal(switchedTabs.at(-1), 'gallery');

    // 5c. Click 更新本页分镜并重画 -> POST /storyboard/pages/p1/rewrite, resetDirty, then clean POST /pages/p1/redraw without duplicated note
    const beforeC = calls.length;
    const beforeResetC = counts().resetDirtyCount;
    await getActionBtn('更新本页分镜并重画').trigger('click');
    const afterC = calls.slice(beforeC).filter((c) => c.method === 'POST');
    assert.deepEqual(afterC.map((c) => c.url), [
      '/api/works/w1/storyboard/pages/p1/rewrite',
      '/api/works/w1/pages/p1/redraw',
    ]);
    assert.deepEqual(afterC[0].body, { instruction: actionMeta.storyboard_rewrite_instruction });
    assert.equal('note' in afterC[1].body, false, 'rewrite_and_redraw must not stack duplicated long note onto updated storyboard');
    assert.equal(afterC[1].body.source_candidate_id, 'c4');
    assert.ok(afterC[1].body.request_id);
    assert.equal(counts().resetDirtyCount, beforeResetC + 1);
    assert.equal(switchedTabs.at(-1), 'gallery');

    // 5d. Partial failure: rewrite succeeds, redraw fails -> clear plain-Chinese notice + refreshWork
    failRedrawOnRewrite = true;
    const beforeRefreshD = counts().refreshWorkCount;
    await getActionBtn('更新本页分镜并重画').trigger('click');
    assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('本页分镜已更新，但发起重画失败：绘制队列正忙')));
    assert.equal(counts().refreshWorkCount, beforeRefreshD + 1);
  });
});

test('gallery.js unlocks independent pages while another page runs, shows busy pills, and scopes onJobFinished to finished page only', async () => {
  class El {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
    }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new El(3, n) : n); }
    appendChild(child) { child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; } return child; }
    replaceWith(node) { const i = this.parentNode?.childNodes.indexOf(this) ?? -1; if (i !== -1) { node.parentNode = this.parentNode; this.parentNode.childNodes[i] = node; this.parentNode = null; } }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new El(3, String(v))]; }
  }

  const paneGallery = new El(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const postCalls = [];
  let seq = 0;

  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new El(1, tag),
    createTextNode: (text) => new El(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    if (opts.method === 'POST') {
      seq += 1;
      postCalls.push({ url, body: opts.body ? JSON.parse(opts.body) : null });
      return jsonResp({ id: `job-${seq}`, kind: 'redraw', status: 'running' });
    }
    return { ok: false, status: 404, headers: { get: () => '' }, blob: async () => ({}) };
  };

  try {
    const { createGallery } = await loadGalleryModule();
    const makeDetail = (busyPages) => ({
      work: { id: 'w-conc', project_id: null },
      active_job: Object.values(busyPages)[0] ? { id: Object.values(busyPages)[0].job_id } : null,
      active_jobs: Object.entries(busyPages).map(([pk, bp]) => ({ id: bp.job_id, kind: bp.kind, status: bp.status, snapshot: { page_keys: [pk] } })),
      busy_pages: busyPages,
      pages: [
        { page_key: 'p1', display_mark: '1/2', role: 'main', image_attempts: 1, adopted_candidate_id: null, candidates: [{ id: 'c1', text_check: null, review: null }] },
        { page_key: 'p2', display_mark: '2/2', role: 'main', image_attempts: 1, adopted_candidate_id: null, candidates: [{ id: 'c2', text_check: null, review: null }] },
      ],
    });
    const gallery = createGallery({ onNotify: () => {}, onRefreshWork: async () => {}, onOpenLightbox: () => {} });
    const cardOf = (pk) => paneGallery.children.find((c) => c.dataset.pageKey === pk);
    const btnIn = (card, txt) => findElements(card, 'button').find((b) => b.textContent === txt);
    const noteIn = (card) => findElements(card, 'input').find((i) => i.attrs.type === 'text');

    // Render with p1 busy (redraw running) and p2 idle
    gallery.render(makeDetail({ p1: { job_id: 'j-p1', kind: 'redraw', status: 'running' } }));
    assert.ok(cardOf('p1').textContent.includes('重画中…'));
    assert.equal(btnIn(cardOf('p1'), '重画此页').disabled, true);
    assert.equal(btnIn(cardOf('p1'), '核对文字').disabled, true);
    assert.equal(btnIn(cardOf('p1'), '按勾选问题修此页').disabled, true);
    assert.equal(btnIn(cardOf('p1'), '带说明重画此页').disabled, true);
    assert.equal(btnIn(cardOf('p1'), '设为采用').disabled, false, 'adopt remains usable on busy page');
    assert.equal(btnIn(cardOf('p1'), '发到讨论区诊断').disabled, false, 'discuss remains usable on busy page');

    // p2 buttons are ALL unlocked and can submit concurrent redraw immediately!
    assert.equal(btnIn(cardOf('p2'), '重画此页').disabled, false);
    assert.equal(btnIn(cardOf('p2'), '核对文字').disabled, false);
    assert.equal(btnIn(cardOf('p2'), '按勾选问题修此页').disabled, false);
    assert.equal(btnIn(cardOf('p2'), '带说明重画此页').disabled, false);
    noteIn(cardOf('p2')).value = '保留 p2 的重画说明';
    await noteIn(cardOf('p2')).trigger('input');
    await btnIn(cardOf('p2'), '带说明重画此页').trigger('click');
    assert.equal(postCalls.length, 1);
    assert.equal(postCalls[0].url, '/api/works/w-conc/pages/p2/redraw');

    // Now simulate both p1 (running) and p2 (queued) busy
    gallery.render(makeDetail({
      p1: { job_id: 'j-p1', kind: 'redraw', status: 'running' },
      p2: { job_id: 'job-1', kind: 'redraw', status: 'queued' },
    }));
    assert.ok(cardOf('p2').textContent.includes('排队中…'));
    assert.equal(btnIn(cardOf('p2'), '重画此页').disabled, true);

    // Finishing j-p1 MUST unlock p1 only and MUST NOT clear p2's busy state or note!
    gallery.onJobFinished({
      work_id: 'w-conc',
      job: { id: 'j-p1', kind: 'redraw', status: 'completed', error: '', snapshot: { page_keys: ['p1'], note: 'p1 说明' } },
    });
    assert.equal(btnIn(cardOf('p1'), '重画此页').disabled, false, 'p1 unlocked after j-p1 finished');
    assert.equal(btnIn(cardOf('p2'), '重画此页').disabled, true, 'p2 must remain locked while job-1 runs');
    assert.ok(cardOf('p2').textContent.includes('排队中…'));
    assert.equal(noteIn(cardOf('p2')).value, '保留 p2 的重画说明', 'p2 note must survive p1 completion');
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('storyboard.js locks only busy pages while allowing idle pages to draw concurrently', async () => {
  class SbEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.scrollTop = 0;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new SbEl(3, n) : n); }
    appendChild(child) { this.childNodes.push(child); return child; }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) this.childNodes.splice(i, 1); return child; }
    querySelector() { return null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SbEl(3, String(v))]; }
  }

  const paneStoryboard = new SbEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const calls = [];
  globalThis.document = {
    getElementById: (id) => (id === 'paneStoryboard' ? paneStoryboard : null),
    createElement: (tag) => new SbEl(1, tag),
    createTextNode: (text) => new SbEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    calls.push({ method: opts.method || 'GET', url, body: opts.body ? JSON.parse(opts.body) : null });
    return jsonResp({ id: 'job-p2', status: 'running' });
  };

  try {
    const { createStoryboard } = await import(buildModuleDataUrl('storyboard.js', new Map(), `sb-conc-${Date.now()}`));
    const sb = createStoryboard({ onNotify: () => {}, onRefreshWork: async () => {}, onSwitchTab: () => {} });
    sb.render({
      work: { id: 'w1', title: '分镜并行' },
      active_job: { id: 'j-p1', kind: 'draw', status: 'running', snapshot: { page_keys: ['p1'] } },
      active_jobs: [{ id: 'j-p1', kind: 'draw', status: 'running', snapshot: { page_keys: ['p1'] } }],
      busy_pages: { p1: { job_id: 'j-p1', kind: 'draw', status: 'running' } },
      storyboard: {
        revision: 1, stale_pages: [],
        spec: {
          title: '分镜并行', subtitle: '', footer: '', core_question: '', art_direction: '', characters: [],
          pages: [
            { page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '一', panels: [{ scene: '1', shot_focus: '', dialogue: [], screen_text: '', interface_label: '', diagram: {} }] },
            { page_key: 'p2', role: 'main', subtitle: '', page_label: '', purpose: '二', panels: [{ scene: '2', shot_focus: '', dialogue: [], screen_text: '', interface_label: '', diagram: {} }] },
          ],
        },
      },
      pages: [
        { page_key: 'p1', has_current_candidate: false, stale: false, candidates: [] },
        { page_key: 'p2', has_current_candidate: false, stale: false, candidates: [] },
      ],
    });

    const getDrawBtn = () => findElements(paneStoryboard, 'button').find((b) => b.dataset.drawBtn === '1');
    const getPageBtn = (pk) => findElements(paneStoryboard, 'button').find((b) => b.dataset.drawPageBtn === pk);
    const getCheck = (pk) => findElements(paneStoryboard, 'input').find((i) => i.dataset.drawCheck === pk);

    // p1 busy -> disabled with 绘制中…; p2 idle -> enabled with 绘制此页!
    assert.equal(getPageBtn('p1').disabled, true);
    assert.equal(getPageBtn('p1').textContent, '绘制中…');
    assert.equal(getPageBtn('p2').disabled, false);
    assert.equal(getPageBtn('p2').textContent, '绘制此页');

    // Both p1 & p2 checked by default -> top button disabled with explanatory title; unchecking p1 enables top button!
    assert.equal(getDrawBtn().disabled, true);
    assert.ok((getDrawBtn().attrs.title || '').includes('正在处理中'));
    getCheck('p1').checked = false;
    await getCheck('p1').trigger('change');
    assert.equal(getDrawBtn().disabled, false);

    // Clicking p2 single-page draw submits POST /draw for ['p2'] directly while p1 is still busy
    await getPageBtn('p2').trigger('click');
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, '/api/works/w1/draw');
    assert.deepEqual(calls[0].body.page_keys, ['p2']);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('chat.js renders multi-job banner with per-job cancel/progress, unlocks idle-page proposal actions, and routes interaction job_id', async () => {
  await withChatHarness({}, async ({ chat, els, calls, byClass }) => {
    const p1Act = { page_key: 'p1', candidate_id: 'c1', recommended_mode: 'clean_redraw', positive_instruction: '重画 p1' };
    const p2Act = { page_key: 'p2', candidate_id: 'c2', recommended_mode: 'clean_redraw', positive_instruction: '重画 p2' };
    const detail = {
      work: { id: 'w1', title: '多任务横幅', materials: '', composer_draft: '' },
      messages: [
        { id: 1, role: 'assistant', content: 'p1 方案', meta: { action: p1Act } },
        { id: 2, role: 'assistant', content: 'p2 方案', meta: { action: p2Act } },
      ],
      active_job: { id: 'job-1', kind: 'redraw', status: 'running', snapshot: { page_keys: ['p1'] } },
      active_jobs: [
        { id: 'job-1', kind: 'redraw', status: 'running', snapshot: { page_keys: ['p1'] } },
        { id: 'job-2', kind: 'redraw', status: 'queued', snapshot: { page_keys: ['p3'] } },
      ],
      busy_pages: {
        p1: { job_id: 'job-1', kind: 'redraw', status: 'running' },
        p3: { job_id: 'job-2', kind: 'redraw', status: 'queued' },
      },
      pending_interactions: [{
        job_id: 'job-2',
        request_id: 'req-inter-2',
        interaction: { kind: 'approval', title: '确认 p3', message: '允许吗？' },
      }],
    };
    chat.render(detail);

    // Multi-job banner shows 2 independent rows & queued hint
    assert.equal(els.activeJobBanner.hidden, false);
    assert.ok(els.activeJobBanner.className.includes('multi'));
    const rows = byClass(els.activeJobBanner, 'job-banner-row');
    assert.equal(rows.length, 2);
    assert.ok(rows[1].textContent.includes('排队等待并行空位…'));

    // Per-job isolated progress update
    chat.updateProgress({ job_id: 'job-1', page_key: 'p1', message: '正在绘制 p1…' });
    const rowsAfterProg = byClass(els.activeJobBanner, 'job-banner-row');
    assert.ok(rowsAfterProg[0].textContent.includes('p1 · 正在绘制 p1…'));
    assert.ok(rowsAfterProg[1].textContent.includes('排队等待并行空位…'));

    // Independent stop button cancels ONLY job-2
    const cancelBtn2 = findElements(rowsAfterProg[1], 'button').find((b) => b.dataset.cancelJob === 'job-2');
    assert.ok(cancelBtn2);
    await cancelBtn2.trigger('click');
    assert.equal(calls.at(-1).url, '/api/jobs/job-2/cancel');

    // Interaction approval routes to item.job_id ('job-2'), NOT activeJobs[0] ('job-1')
    const allowBtn = findElements(els.interactionsBox, 'button').find((b) => b.textContent === '允许本次');
    assert.ok(allowBtn);
    await allowBtn.trigger('click');
    assert.equal(calls.at(-1).url, '/api/jobs/job-2/respond');
    assert.equal(calls.at(-1).body.request_id, 'req-inter-2');

    // Proposal cards: p1 (busy) disabled, p2 (idle) ENABLED and clickable!
    const proposals = byClass(els.messages, 'action-proposal');
    assert.equal(proposals.length, 2);
    assert.ok(findElements(proposals[0], 'button').every((b) => b.disabled), 'busy p1 proposal must be disabled');
    assert.ok(findElements(proposals[1], 'button').every((b) => !b.disabled), 'idle p2 proposal must stay enabled');
    const p2RedrawBtn = findElements(proposals[1], 'button').find((b) => b.textContent === '不改分镜，带说明干净重画');
    await p2RedrawBtn.trigger('click');
    assert.equal(calls.at(-1).url, '/api/works/w1/pages/p2/redraw');
  });
});

test('gallery.js collapses review drawer by default, counts issues accurately, remembers toggle, auto-opens on error/checked/note, and resets on work switch', async () => {
  class DrawerEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
    }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new DrawerEl(3, n) : n); }
    appendChild(child) { child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; } return child; }
    replaceWith(node) { const i = this.parentNode?.childNodes.indexOf(this) ?? -1; if (i !== -1) { node.parentNode = this.parentNode; this.parentNode.childNodes[i] = node; this.parentNode = null; } }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new DrawerEl(3, String(v))]; }
  }

  const paneGallery = new DrawerEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new DrawerEl(1, tag),
    createTextNode: (text) => new DrawerEl(3, text),
  };
  globalThis.fetch = async () => ({ ok: false, status: 404, headers: { get: () => '' }, blob: async () => ({}) });

  try {
    const { createGallery } = await loadGalleryModule();
    const gallery = createGallery({ onNotify: () => {}, onRefreshWork: async () => {}, onOpenLightbox: () => {} });
    const cardOf = (pk) => paneGallery.children.find((c) => c.dataset.pageKey === pk);
    const drawerOf = (pk) => findElements(cardOf(pk), 'details').find((d) => d.dataset.reviewDrawer === pk);
    const summaryOf = (pk) => drawerOf(pk).children.find((c) => c.tag === 'summary');
    const byClass = (node, cls) => findElements(node).filter((n) => n.className.split(/\s+/).includes(cls));

    const detail = {
      work: { id: 'w-drawer', project_id: null },
      pages: [
        {
          page_key: 'p1', display_mark: '1/3', role: 'main', image_attempts: 1, adopted_candidate_id: 'c1',
          candidates: [
            {
              id: 'c1',
              text_check: {
                decision: 'differ', summary: '发现文字差异',
                issues: [
                  { id: 't1', kind: 'difference', severity: 'major', location: 'panel_1.dialogue_1', observed: '错', expected: '对' },
                  { id: 't2', kind: 'decorative_symbol', severity: 'minor', location: '画面中未能确认的文字', observed: '>', expected: '' },
                ],
              },
              review: {
                decision: 'change', summary: '构图需微调', checks: [{ requirement: 'composition', status: 'change', evidence: '遮挡' }],
                issues: [{ id: 'v1', requirement: 'composition', location: '第 1 格', observed: '遮挡', expected: '移开' }],
              },
            },
            { id: 'c1-old', text_check: { decision: 'pass', summary: '全部准确', issues: [] }, review: null },
          ],
        },
        {
          page_key: 'p2', display_mark: '2/3', role: 'main', image_attempts: 1, adopted_candidate_id: 'c2',
          candidates: [{ id: 'c2', text_check: { decision: 'pass', summary: '全部一致', issues: [] }, review: { decision: 'pass', summary: '通过', checks: [], issues: [] } }],
        },
        {
          page_key: 'p3', display_mark: '3/3', role: 'main', image_attempts: 1, adopted_candidate_id: 'c3',
          candidates: [{ id: 'c3', text_check: { decision: 'pass', summary: '全部一致', issues: [] }, review: null }],
        },
      ],
    };
    gallery.render(detail);

    // 1. Default collapsed across all 3 cards with accurate titles & counts (never '0 项')
    assert.equal(drawerOf('p1').open, false);
    assert.equal(summaryOf('p1').textContent, '人工核对与手动修订（文字 2 项 · 视觉 1 项，点击展开）');
    assert.ok(cardOf('p1').textContent.includes('盲读比对：发现文字差异（文字 2 项 · 视觉 1 项）'));
    assert.ok(drawerOf('p1').textContent.includes('改画面或修错字可用此处；若要改台词原稿本身，建议发到讨论区或直接改分镜。'));
    assert.equal(byClass(drawerOf('p1'), 'issue-list').length, 2, 'major and minor lists stay inside review drawer');
    assert.equal(byClass(drawerOf('p1'), 'panel-box').length, 1, '5-dim review card stays inside review drawer');
    assert.equal(byClass(drawerOf('p1'), 'revise-bar').length, 1, 'revise bar stays inside review drawer');

    assert.equal(drawerOf('p2').open, false);
    assert.equal(summaryOf('p2').textContent, '5 维复核与手动修订（点击展开）');
    assert.ok(!summaryOf('p2').textContent.includes('0 项'));

    assert.equal(drawerOf('p3').open, false);
    assert.equal(summaryOf('p3').textContent, '手动补充修订（点击展开）');
    assert.ok(!summaryOf('p3').textContent.includes('0 项'));

    // 2. Manual open remembered across candidate switch & same-work refresh; manual close remembered
    drawerOf('p1').open = true;
    await drawerOf('p1').trigger('toggle');
    await findElements(cardOf('p1'), 'button').find((b) => b.textContent === '版本 1').trigger('click');
    assert.equal(drawerOf('p1').open, true, 'manual open must survive candidate switch');
    assert.equal(summaryOf('p1').textContent, '手动补充修订（点击展开）');
    await findElements(cardOf('p1'), 'button').find((b) => b.textContent === '版本 2（已采用）').trigger('click');
    assert.equal(drawerOf('p1').open, true);

    drawerOf('p1').open = false;
    await drawerOf('p1').trigger('toggle');
    gallery.render(detail);
    assert.equal(drawerOf('p1').open, false, 'manual close must be remembered on refresh');

    // 3. Checked issue updates summary live and auto-opens drawer on re-render
    const p1IssueChk = byClass(drawerOf('p1'), 'issue-item')[0].children.find((c) => c.tag === 'input');
    p1IssueChk.checked = true;
    await p1IssueChk.trigger('change');
    assert.equal(summaryOf('p1').textContent, '人工核对与手动修订（文字 2 项 · 视觉 1 项 · 已选 1 项，点击展开）');
    gallery.render(detail);
    assert.equal(drawerOf('p1').open, true, 'checked issue must auto-open drawer');

    // 4. Non-empty note auto-opens p2 drawer
    const p2Note = findElements(drawerOf('p2'), 'input').find((i) => i.attrs.type === 'text');
    p2Note.value = '把背景调暖一点';
    await p2Note.trigger('input');
    gallery.render(detail);
    assert.equal(drawerOf('p2').open, true, 'non-empty note must auto-open drawer');

    // 5. Failure error box renders OUTSIDE drawer (always visible) AND auto-opens p3 drawer
    gallery.onJobFinished({
      work_id: 'w-drawer',
      job: { id: 'j-fail', kind: 'revise', status: 'failed', error: '网络超时', snapshot: { page_keys: ['p3'], source_candidate_id: 'c3' } },
    });
    const p3ErrBoxes = cardOf('p3').children.filter((c) => c.className.split(/\s+/).includes('page-error-box'));
    assert.equal(p3ErrBoxes.length, 1, 'error box must remain visible directly on card outside drawer');
    assert.equal(drawerOf('p3').open, true, 'page error must auto-open drawer');

    // 6. Switching work resets drawerOpen memory so new work starts collapsed
    gallery.render({
      work: { id: 'w-other', project_id: null },
      pages: [{ page_key: 'p1', display_mark: '1/1', role: 'main', image_attempts: 1, adopted_candidate_id: 'cx', candidates: [{ id: 'cx', text_check: null, review: null }] }],
    });
    assert.equal(drawerOf('p1').open, false, 'work switch must reset drawerOpen state');
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('settings.js loads, normalizes, edits, and saves default header display options and triggers onSettingsSaved', async () => {
  class SetEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.open = false;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new SetEl(3, n) : n); }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) this.childNodes.splice(i, 1); return child; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, preventDefault() {}, ...ev }); }
    showModal() { this.open = true; }
    close() { this.open = false; }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SetEl(3, String(v))]; }
  }

  const dlg = new SetEl(1, 'dialog');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const putPayloads = [];
  let savedCb = 0;

  globalThis.document = {
    getElementById: (id) => (id === 'settingsDialog' ? dlg : null),
    createElement: (tag) => new SetEl(1, tag),
    createTextNode: (text) => new SetEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    if (method === 'GET' && url === '/api/settings') {
      return jsonResp({
        revision: 4, model: '', system_prompt: 'sys', personal_prompt: '',
        enable_visual_review: false, enable_auto_repair: false, draw_concurrency: 3,
        default_title_display: 'invalid_val', default_subtitle_display: 'first_both', codex_path: '',
      });
    }
    if (method === 'GET' && url === '/api/runtime') return jsonResp({ build: { label: 'test' } });
    if (method === 'GET' && url === '/api/connection') return jsonResp({ ready: true, models: [] });
    if (method === 'PUT' && url === '/api/settings') {
      const body = JSON.parse(opts.body);
      putPayloads.push(body);
      return jsonResp({ ...body, revision: 5 });
    }
    return jsonResp({});
  };

  try {
    const { createSettings } = await import(buildModuleDataUrl('settings.js', new Map(), `set-hdr-${Date.now()}`));
    const settings = createSettings({
      onNotify: () => {},
      onConnectionLoaded: () => {},
      onConnectionUpdated: async () => {},
      onSettingsSaved: async () => { savedCb += 1; },
    });
    await settings.open();

    const titleSel = findElements(dlg, 'select').find((s) => s.attrs.id === 'settingsDefaultTitleDisplay');
    const subSel = findElements(dlg, 'select').find((s) => s.attrs.id === 'settingsDefaultSubtitleDisplay');
    assert.ok(titleSel && subSel);
    assert.equal(titleSel.value, 'first_page', 'invalid title_display must fall back to first_page');
    assert.equal(subSel.value, 'first_both');
    assert.deepEqual(findElements(titleSel, 'option').map((o) => [o.value, o.textContent]), [
      ['first_page', '仅第 1 页印主标题（推荐）'],
      ['every_page', '每页都印主标题'],
      ['none', '不印主标题'],
    ]);
    assert.deepEqual(findElements(subSel, 'option').map((o) => [o.value, o.textContent]), [
      ['page_override', '每页印本页副标题（未填用整篇副标题）'],
      ['first_both', '第 1 页印整篇与本页副标题，其余页印本页'],
      ['global_only', '每页只印整篇副标题'],
      ['none', '不印副标题'],
    ]);

    titleSel.value = 'none';
    await titleSel.trigger('change');
    subSel.value = 'global_only';
    await subSel.trigger('change');
    await findElements(dlg, 'form')[0].trigger('submit');

    assert.equal(putPayloads.length, 1);
    assert.equal(putPayloads[0].default_title_display, 'none');
    assert.equal(putPayloads[0].default_subtitle_display, 'global_only');
    assert.equal(savedCb, 1);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('sidebar.js project dialog reads and submits default_title_display and default_subtitle_display', async () => {
  class SideEl {
    constructor(tag = 'div') {
      this.nodeType = 1;
      this.tag = tag;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.style = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.files = [];
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.childNodes.push(n); }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) this.childNodes.splice(i, 1); return child; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, preventDefault() {}, stopPropagation() {}, ...ev }); }
    showModal() { this.open = true; }
    close() { this.open = false; }
    contains() { return false; }
    querySelectorAll() { return []; }
    get textContent() { return this._text || ''; }
    set textContent(v) { this._text = String(v); }
  }

  const ids = [
    'libraryNav', 'trashBtn', 'connectionStatus', 'actionMenu', 'projectDialog', 'workDialog', 'trashDialog',
    'newWorkBtn', 'newProjectBtn', 'projectCancelBtn', 'workCancelBtn', 'trashCloseBtn', 'emptyTrashBtn',
    'uploadProjectRefBtn', 'projectForm', 'workForm', 'projectDialogTitle', 'projectError', 'projectNameInput',
    'projectDescInput', 'projectCharsInput', 'projectPaletteInput', 'projectTextStyleInput', 'projectAppendixInput',
    'projectTitleDisplay', 'projectSubtitleDisplay', 'projectTitlesCount', 'projectBodiesCount', 'projectTagsCount',
    'projectRefsFieldset', 'projectRefsList', 'projectRefFile', 'projectRefMode',
  ];
  const els = Object.fromEntries(ids.map((id) => [id, new SideEl()]));
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const calls = [];
  let refreshWorkCount = 0;

  globalThis.document = {
    getElementById: (id) => els[id] || null,
    createElement: (tag) => new SideEl(tag),
    createTextNode: (t) => ({ nodeType: 3, textContent: String(t) }),
    addEventListener: () => {},
  };
  globalThis.fetch = async (url, opts = {}) => {
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ method: opts.method || 'GET', url, body });
    return jsonResp({ id: 'proj-new', ...(body || {}) });
  };

  try {
    const { createSidebar } = await import(buildModuleDataUrl('sidebar.js', new Map(), `side-hdr-${Date.now()}`));
    const sidebar = createSidebar({
      onSelectWork: () => {}, onCreateWork: () => {}, onDeleteWork: () => {}, onDeleteProject: () => {},
      onRefreshLibrary: async () => {}, onRefreshWork: async () => { refreshWorkCount += 1; },
      onConfirm: async () => true, onOpenLightbox: () => {},
    });

    // Edit existing project -> echoes saved settings & PATCHes updated header defaults + refreshes active work
    sidebar.openProjectDialog({
      id: 'p-1', name: '专栏 A', description: '说明', references: [],
      settings: { default_title_display: 'every_page', default_subtitle_display: '', publication_counts: { titles: 3, bodies: 3, hashtags: 3 } },
    });
    assert.equal(els.projectTitleDisplay.value, 'every_page');
    assert.equal(els.projectSubtitleDisplay.value, '');
    els.projectTitleDisplay.value = 'none';
    els.projectSubtitleDisplay.value = 'first_both';
    await els.projectForm.trigger('submit');
    assert.equal(calls.length, 1);
    assert.equal(calls[0].method, 'PATCH');
    assert.equal(calls[0].url, '/api/projects/p-1');
    assert.equal(calls[0].body.settings.default_title_display, 'none');
    assert.equal(calls[0].body.settings.default_subtitle_display, 'first_both');
    assert.equal(refreshWorkCount, 1);

    // Create new project -> defaults to empty (follow global)
    sidebar.openProjectDialog(null);
    assert.equal(els.projectTitleDisplay.value, '');
    assert.equal(els.projectSubtitleDisplay.value, '');
    els.projectNameInput.value = '新系列';
    els.projectTitleDisplay.value = 'first_page';
    await els.projectForm.trigger('submit');
    assert.equal(calls[1].method, 'POST');
    assert.equal(calls[1].body.settings.default_title_display, 'first_page');
    assert.equal(calls[1].body.settings.default_subtitle_display, '');
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('storyboard.js echoes legacy header defaults, edits & saves header display modes, and inherits header_defaults on manual blank spec', async () => {
  class SbEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.scrollTop = 0;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new SbEl(3, n) : n); }
    appendChild(child) { this.childNodes.push(child); return child; }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) this.childNodes.splice(i, 1); return child; }
    querySelector() { return null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SbEl(3, String(v))]; }
  }

  const paneStoryboard = new SbEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const puts = [];
  globalThis.document = {
    getElementById: (id) => (id === 'paneStoryboard' ? paneStoryboard : null),
    createElement: (tag) => new SbEl(1, tag),
    createTextNode: (text) => new SbEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const body = opts.body ? JSON.parse(opts.body) : null;
    if (opts.method === 'PUT') puts.push({ url, body });
    return jsonResp({ revision: 2, spec: body?.spec, stale_pages: [] });
  };

  try {
    const { createStoryboard } = await import(buildModuleDataUrl('storyboard.js', new Map(), `sb-hdr-${Date.now()}`));
    const sb = createStoryboard({ onNotify: () => {}, onRefreshWork: async () => {}, onSwitchTab: () => {} });
    const getSel = (label) => findElements(paneStoryboard, 'select').find((s) => s.attrs['aria-label'] === label);

    // 1. Legacy storyboard without title_display/subtitle_display -> falls back to every_page / page_override
    sb.render({
      work: { id: 'w-legacy', title: '老分镜' },
      header_defaults: { title_display: 'first_page', subtitle_display: 'none' },
      storyboard: {
        revision: 1, stale_pages: [],
        spec: {
          title: '老分镜', subtitle: '', footer: '', core_question: '', art_direction: '', characters: [],
          pages: [{ page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '一', panels: [{ scene: '1', shot_focus: '', dialogue: [], screen_text: '', interface_label: '', diagram: {} }] }],
        },
      },
      pages: [{ page_key: 'p1', has_current_candidate: false, stale: false, candidates: [] }],
    });
    assert.equal(getSel('主标题显示').value, 'every_page');
    assert.equal(getSel('副标题显示').value, 'page_override');
    assert.equal(sb.isDirty(), false);

    // Edit both selects -> markDirty & submit in PUT /storyboard
    getSel('主标题显示').value = 'none';
    await getSel('主标题显示').trigger('change');
    assert.equal(sb.isDirty(), true);
    getSel('副标题显示').value = 'global_only';
    await getSel('副标题显示').trigger('change');
    const saveBtn = findElements(paneStoryboard, 'button').find((b) => b.dataset.saveBtn === '1');
    await saveBtn.trigger('click');
    assert.equal(puts.length, 1);
    assert.equal(puts[0].body.spec.title_display, 'none');
    assert.equal(puts[0].body.spec.subtitle_display, 'global_only');

    // 2. Empty work with header_defaults -> '+ 手动新建分镜' inherits header_defaults
    sb.render({
      work: { id: 'w-blank', title: '空白作品' },
      header_defaults: { title_display: 'none', subtitle_display: 'first_both' },
      storyboard: null,
      pages: [],
    });
    await findElements(paneStoryboard, 'button').find((b) => b.textContent === '+ 手动新建分镜').trigger('click');
    assert.equal(getSel('主标题显示').value, 'none');
    assert.equal(getSel('副标题显示').value, 'first_both');
    assert.equal(sb.isDirty(), true);

    // 3. Empty work without header_defaults -> falls back to first_page / page_override
    sb.render({ work: { id: 'w-blank-2', title: '无默认作品' }, storyboard: null, pages: [] });
    await findElements(paneStoryboard, 'button').find((b) => b.textContent === '+ 手动新建分镜').trigger('click');
    assert.equal(getSel('主标题显示').value, 'first_page');
    assert.equal(getSel('副标题显示').value, 'page_override');
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('settings.js renders clean model names without descriptions, English reasoning_effort options, style placeholder, and sync callbacks', async () => {
  class SetEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new SetEl(3, n) : n); }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) this.childNodes.splice(i, 1); return child; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, preventDefault() {}, ...ev }); }
    showModal() { this.open = true; }
    close() { this.open = false; }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SetEl(3, String(v))]; }
  }

  const dlg = new SetEl(1, 'dialog');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const putPayloads = [];
  const loadedSnapshots = [];
  const savedSnapshots = [];
  let serverSettings = {
    revision: 6, model: 'custom-saved-model', reasoning_effort: 'invalid_legacy',
    system_prompt: 'sys', personal_prompt: '', enable_visual_review: false, enable_auto_repair: false,
    draw_concurrency: 3, default_title_display: 'first_page', default_subtitle_display: 'page_override', codex_path: '',
  };

  globalThis.document = {
    getElementById: (id) => (id === 'settingsDialog' ? dlg : null),
    createElement: (tag) => new SetEl(1, tag),
    createTextNode: (text) => new SetEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    if (method === 'GET' && url === '/api/settings') return jsonResp(serverSettings);
    if (method === 'GET' && url === '/api/runtime') return jsonResp({ build: { label: 'test' } });
    if (method === 'GET' && url === '/api/connection') {
      return jsonResp({
        ready: true,
        models: [
          { id: 'gpt-6.2-sol', name: 'GPT-6.2-Sol', description: 'Fast, go-to model for daily tasks' },
          { id: 'gpt-6.2-astra', name: 'GPT-6.2-Astra', description: 'Deep reasoning model for complex work' },
          { id: 'plain-model', name: '', description: 'Verbose English blurb' },
        ],
      });
    }
    if (method === 'PUT' && url === '/api/settings') {
      const body = JSON.parse(opts.body);
      putPayloads.push(body);
      serverSettings = { ...serverSettings, ...body, revision: serverSettings.revision + 1 };
      return jsonResp(serverSettings);
    }
    return jsonResp({});
  };

  try {
    const { createSettings } = await import(buildModuleDataUrl('settings.js', new Map(), `set-eff-${Date.now()}`));
    const callbackOrder = [];
    const settings = createSettings({
      onNotify: () => {},
      onConnectionLoaded: () => {},
      onConnectionUpdated: async () => { callbackOrder.push('connUpdated'); },
      onSettingsLoaded: (s) => loadedSnapshots.push(s),
      onSettingsSaved: async (s) => { callbackOrder.push('saved'); savedSnapshots.push(s); },
    });
    await settings.open();

    const modelSel = findElements(dlg, 'select').find((s) => s.attrs.id === 'settingsModelSelect');
    const modelDesc = findElements(dlg, 'p').find((p) => p.attrs.id === 'settingsModelDesc');
    const effortSel = findElements(dlg, 'select').find((s) => s.attrs.id === 'settingsReasoningEffort');
    const perInput = findElements(dlg, 'textarea').find((t) => t.attrs.id === 'settingsPersonalPrompt');
    assert.ok(modelSel && effortSel && perInput);
    assert.equal(modelDesc, undefined, '#settingsModelDesc must be removed');
    assert.ok(String(perInput.attrs.placeholder || '').includes('画风'), 'personal_prompt placeholder should guide comic style writing');
    assert.equal(loadedSnapshots.length, 1);
    assert.equal(loadedSnapshots[0].revision, 6);

    // Model option text shows clean names only (no English description, no parenthesized id, no extra suffix)
    const modelOpts = findElements(modelSel, 'option').map((o) => [o.value, o.textContent]);
    assert.deepEqual(modelOpts, [
      ['', '跟随 Codex 默认模型'],
      ['gpt-6.2-sol', 'GPT-6.2-Sol'],
      ['gpt-6.2-astra', 'GPT-6.2-Astra'],
      ['plain-model', 'plain-model'],
      ['custom-saved-model', 'custom-saved-model'],
    ]);
    assert.equal(modelSel.value, 'custom-saved-model');

    // Reasoning effort select options are pure English, fallback for invalid value, and plain-Chinese hint remains
    assert.equal(effortSel.attrs['aria-label'], '推理深度');
    assert.equal(effortSel.value, 'high', 'invalid reasoning_effort must safely fall back to high');
    assert.deepEqual(findElements(effortSel, 'option').map((o) => [o.value, o.textContent]), [
      ['low', 'low'],
      ['medium', 'medium'],
      ['high', 'high (recommended)'],
      ['xhigh', 'xhigh'],
    ]);
    assert.ok(dlg.textContent.includes('生图默认 low 可显著提速；讨论、分镜与视觉复核仍使用全局推理深度；轻量盲读固定保持 medium。'));

    // Edit model & reasoning_effort -> submit -> persisted, synced via onSettingsSaved(currentSettings), and echoed on reopen
    modelSel.value = 'gpt-6.2-astra';
    await modelSel.trigger('change');
    effortSel.value = 'xhigh';
    await effortSel.trigger('change');
    await findElements(dlg, 'form')[0].trigger('submit');
    assert.equal(putPayloads.length, 1);
    assert.equal(putPayloads[0].reasoning_effort, 'xhigh');
    assert.equal(putPayloads[0].model, 'gpt-6.2-astra');
    assert.equal(savedSnapshots.length, 1);
    assert.equal(savedSnapshots[0].model, 'gpt-6.2-astra');
    assert.equal(savedSnapshots[0].reasoning_effort, 'xhigh');
    assert.equal(savedSnapshots[0].revision, 7);
    assert.deepEqual(callbackOrder, ['saved', 'connUpdated'], 'onSettingsSaved must run before onConnectionUpdated');

    await settings.open();
    assert.equal(findElements(dlg, 'select').find((s) => s.attrs.id === 'settingsReasoningEffort').value, 'xhigh');

    // Missing reasoning_effort also safely defaults to high
    delete serverSettings.reasoning_effort;
    await settings.open();
    assert.equal(findElements(dlg, 'select').find((s) => s.attrs.id === 'settingsReasoningEffort').value, 'high');
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('gallery.js ref-guide banner visibility, one-click add (work vs project), anti-double-click, dismiss memory, and in-place scroll anchor preservation', async () => {
  let paneRemoveCount = 0;
  const cardHeight = (node) => (node?.dataset?.galleryBar ? 48 : (node?.dataset?.refGuide ? 80 : 600));
  const paneMaxScroll = () => Math.max(0, paneGallery.children.reduce((sum, c) => sum + cardHeight(c), 0) - 600);

  class BannerEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this._src = '';
      this.naturalWidth = 0;
      this.naturalHeight = 0;
      this._scrollTop = 0;
    }
    get scrollTop() { return this._scrollTop; }
    set scrollTop(v) {
      const n = Math.max(0, Number(v) || 0);
      this._scrollTop = this === paneGallery ? Math.min(n, paneMaxScroll()) : n;
    }
    get src() { return this._src; }
    set src(v) { this._src = String(v || ''); if (this._src.startsWith('blob:')) { this.naturalWidth = 640; this.naturalHeight = 860; } }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const r of nodes) this.appendChild(typeof r === 'string' ? new BannerEl(3, r) : r); }
    prepend(node) { if (node.parentNode) node.parentNode.removeChild(node); node.parentNode = this; this.childNodes.unshift(node); }
    appendChild(child) { if (child.parentNode) child.parentNode.removeChild(child); child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) {
      if (this === paneGallery) paneRemoveCount += 1;
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) { this.childNodes.splice(idx, 1); child.parentNode = null; }
      return child;
    }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    replaceWith(newNode) {
      if (!this.parentNode) return;
      const idx = this.parentNode.childNodes.indexOf(this);
      if (idx === -1) return;
      newNode.parentNode = this.parentNode;
      this.parentNode.childNodes[idx] = newNode;
      this.parentNode = null;
    }
    querySelector(sel) {
      const cls = sel.startsWith('.') ? sel.slice(1) : '';
      if (!cls) return null;
      for (const c of this.childNodes) {
        if (c.nodeType !== 1) continue;
        if (c.className.split(/\s+/).includes(cls)) return c;
        const found = c.querySelector(sel);
        if (found) return found;
      }
      return null;
    }
    getBoundingClientRect() {
      if (this === paneGallery) return { top: 100, bottom: 700, height: 600 };
      if (this.parentNode === paneGallery) {
        let y = 100 - paneGallery.scrollTop;
        for (const sibling of paneGallery.children) {
          const h = cardHeight(sibling);
          if (sibling === this) return { top: y, bottom: y + h, height: h };
          y += h;
        }
      }
      return { top: 0, bottom: 0, height: 0 };
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new BannerEl(3, String(v))]; }
  }

  const paneGallery = new BannerEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const prevCreate = URL.createObjectURL;
  const prevRevoke = URL.revokeObjectURL;
  const postCalls = [];
  const notices = [];
  let postGate = null;
  let currentDetail = null;

  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new BannerEl(1, tag),
    createTextNode: (text) => new BannerEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    if (opts.method === 'POST') {
      postCalls.push({ url, body: JSON.parse(opts.body) });
      if (postGate) await postGate.promise;
      return jsonResp({ id: `ref-${postCalls.length}` });
    }
    return { ok: true, status: 200, headers: { get: () => 'image/png' }, blob: async () => ({ url }) };
  };
  URL.createObjectURL = (blob) => `blob:${blob.url}`;
  URL.revokeObjectURL = () => {};

  const mkPages = (adopted = true) => [
    {
      page_key: 'p1', display_mark: '1/2', role: 'main', image_attempts: 1,
      adopted_candidate_id: adopted ? 'c1' : null,
      candidates: [{ id: 'c2', text_check: null, review: null }, { id: 'c1', text_check: null, review: null }],
    },
    {
      page_key: 'p2', display_mark: '2/2', role: 'main', image_attempts: 1,
      adopted_candidate_id: null,
      candidates: [{ id: 'c3', text_check: null, review: null }],
    },
  ];
  const findBanner = () => paneGallery.children.find((c) => c.className.split(/\s+/).includes('ref-guide-banner')) || null;

  try {
    const { createGallery } = await import(buildModuleDataUrl('gallery.js', new Map(), `gal-ref-${Date.now()}`));
    const gallery = createGallery({
      onNotify: (msg, kind) => notices.push({ msg, kind }),
      onRefreshWork: async () => {
        if (currentDetail) gallery.render({ ...currentDetail, references: [{ id: 'ref-new' }] });
      },
      onOpenLightbox: () => {},
    });

    // 1. No adopted pages -> banner hidden
    gallery.render({ work: { id: 'w1', project_id: null }, references: [], pages: mkPages(false) });
    assert.equal(findBanner(), null);

    // 2. Existing work ref or project ref -> banner hidden
    gallery.render({ work: { id: 'w1', project_id: null }, references: [{ id: 'r1' }], pages: mkPages(true) });
    assert.equal(findBanner(), null);
    gallery.render({ work: { id: 'w1', project_id: 'proj-1' }, project: { id: 'proj-1', references: [{ id: 'pr1' }] }, references: [], pages: mkPages(true) });
    assert.equal(findBanner(), null);

    // 3. Standalone work with adopted page & 0 refs -> toolbar at index 0, banner right below it at index 1
    currentDetail = { work: { id: 'w-ind', project_id: null }, references: [], pages: mkPages(true) };
    gallery.render(currentDetail);
    const banner1 = findBanner();
    assert.ok(banner1);
    assert.equal(paneGallery.children[0].dataset.galleryBar, '1');
    assert.strictEqual(paneGallery.children[1], banner1);
    assert.ok(banner1.textContent.includes('当前尚未设置角色参考图'));
    assert.ok(banner1.textContent.includes('「1/2 · p1」'));

    // 4. With toolbar & banner present, chip switch & SSE refresh stay in-place (paneRemoveCount === 0) and keep scroll anchor!
    paneGallery.scrollTop = 728; // p2 top is 100 + 48 + 80 + 600 - 728 = 100
    const p2Before = paneGallery.children[3];
    assert.equal(p2Before.dataset.pageKey, 'p2');
    assert.equal(p2Before.getBoundingClientRect().top, 100);
    paneRemoveCount = 0;

    // Switch candidate chip on p1 -> only p1 replaced, banner & p2 untouched, zero clear()
    const p1Card = paneGallery.children[2];
    await findElements(p1Card, 'button').find((b) => b.textContent === '版本 2').trigger('click');
    assert.equal(paneRemoveCount, 0, 'chip switch with ref-guide banner must not clear paneGallery');
    assert.strictEqual(paneGallery.children[1], banner1);
    assert.strictEqual(paneGallery.children[3], p2Before);

    // Same-work SSE refresh -> cards, toolbar and banner updated in-place, zero clear(), scroll anchor preserved
    gallery.render(currentDetail);
    assert.equal(paneRemoveCount, 0, 'SSE refresh with ref-guide banner must update in-place without clear()');
    assert.equal(paneGallery.scrollTop, 728);
    assert.equal(paneGallery.children[3].getBoundingClientRect().top, 100);

    // 5. One-click add reference on standalone work -> anti-double-click + POST /api/works/:id/references + hides on refresh
    postGate = deferred();
    const addBtn = findElements(findBanner(), 'button').find((b) => b.textContent === '一键加入角色参考图');
    const clickP1 = addBtn.trigger('click');
    const busyBtn = findElements(findBanner(), 'button').find((b) => b.textContent === '加入中…');
    assert.ok(busyBtn && busyBtn.disabled);
    await busyBtn.trigger('click'); // double-click blocked
    assert.equal(postCalls.length, 1);
    assert.equal(postCalls[0].url, '/api/works/w-ind/references');
    assert.deepEqual(postCalls[0].body, { adopt: true, source_work_id: 'w-ind', source_page_key: 'p1', use_mode: 'appearance' });
    postGate.resolve();
    await clickP1;
    postGate = null;
    assert.equal(findBanner(), null, 'banner must hide after reference is added');
    assert.ok(notices.some((n) => n.kind === 'good' && n.msg.includes('本篇参考图')));

    // 6. Project work with 0 work refs & 0 project refs -> posts to /api/projects/:pid/references
    currentDetail = { work: { id: 'w-proj', project_id: 'proj-9' }, project: { id: 'proj-9', references: [] }, references: [], pages: mkPages(true) };
    gallery.render(currentDetail);
    assert.ok(findBanner());
    await findElements(findBanner(), 'button').find((b) => b.textContent === '一键加入角色参考图').trigger('click');
    assert.equal(postCalls.length, 2);
    assert.equal(postCalls[1].url, '/api/projects/proj-9/references');
    assert.deepEqual(postCalls[1].body, { adopt: true, source_work_id: 'w-proj', source_page_key: 'p1', use_mode: 'appearance' });
    assert.ok(notices.some((n) => n.kind === 'good' && n.msg.includes('所属项目的共享参考图')));

    // 7. Dismiss ("暂不需要") removes banner immediately without scroll jump and remembers per workId across work switches
    const wDismiss = { work: { id: 'w-dis', project_id: null }, references: [], pages: mkPages(true) };
    const wOther = { work: { id: 'w-other', project_id: null }, references: [], pages: mkPages(true) };
    gallery.render(wDismiss);
    assert.ok(findBanner());
    paneGallery.scrollTop = 728; // p2 top = 100 (48 + 80 + 600 - 728)
    assert.equal(paneGallery.children[3].getBoundingClientRect().top, 100);
    await findElements(findBanner(), 'button').find((b) => b.textContent === '暂不需要').trigger('click');
    assert.equal(findBanner(), null);
    assert.equal(paneGallery.scrollTop, 648, 'dismissing banner must adjust scrollTop by -80px so p2 stays anchored');
    assert.equal(paneGallery.children[2].getBoundingClientRect().top, 100);

    // Same-work refresh keeps dismissed
    gallery.render(wDismiss);
    assert.equal(findBanner(), null);
    // Another work still shows its own banner
    gallery.render(wOther);
    assert.ok(findBanner());
    // Switching back to dismissed work remembers dismissal
    gallery.render(wDismiss);
    assert.equal(findBanner(), null);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
    URL.createObjectURL = prevCreate;
    URL.revokeObjectURL = prevRevoke;
  }
});

test('chat.js composer model/effort quick switch renders clean options, serializes saves, retries 409, rolls back on error, and awaits before submit', async () => {
  let serverSettings = { revision: 1, model: 'custom-m', reasoning_effort: 'invalid_val' };
  let firstPutGate = null;
  let forceConflictOnce = false;
  let failNextPut = false;
  const order = [];

  await withChatHarness({
    withModelControls: true,
    onFetch: async (method, url, body) => {
      order.push(`${method} ${url}`);
      if (method === 'GET' && url === '/api/settings') return jsonResp(serverSettings);
      if (method === 'PUT' && url === '/api/settings') {
        if (firstPutGate) {
          const g = firstPutGate;
          firstPutGate = null;
          await g.promise;
        }
        if (forceConflictOnce) {
          forceConflictOnce = false;
          serverSettings = { ...serverSettings, revision: serverSettings.revision + 5 };
          return jsonResp({ error: '设置已更新，请重试。' }, 409);
        }
        if (failNextPut) {
          failNextPut = false;
          return jsonResp({ error: '保存设置失败' }, 500);
        }
        serverSettings = { ...serverSettings, ...body, revision: serverSettings.revision + 1 };
        return jsonResp(serverSettings);
      }
      if (method === 'POST' && url.endsWith('/messages')) return jsonResp({ title: '测试主题' });
      if (method === 'POST' && url.endsWith('/storyboard/generate')) return jsonResp({ revision: 1 });
      if (method === 'POST' && url.endsWith('/revise')) return jsonResp({ id: 'job-r1', status: 'running' });
      return jsonResp({ ok: true });
    },
  }, async ({ chat, els, calls, notices, updatedSettings }) => {
    const modelSel = els.composerModelSelect;
    const effortSel = els.composerEffortSelect;

    // 1. renderModelConfig before models arrive preserves saved custom model & normalizes invalid effort to high
    chat.renderModelConfig({ settings: serverSettings });
    assert.deepEqual(findElements(modelSel, 'option').map((o) => [o.value, o.textContent]), [
      ['', '跟随默认模型'],
      ['custom-m', 'custom-m'],
    ]);
    assert.equal(modelSel.value, 'custom-m');
    assert.deepEqual(findElements(effortSel, 'option').map((o) => [o.value, o.textContent]), [
      ['low', 'low'],
      ['medium', 'medium'],
      ['high', 'high (recommended)'],
      ['xhigh', 'xhigh'],
    ]);
    assert.equal(effortSel.value, 'high');

    // 2. Models arrive later -> clean names only (no English description), custom model still preserved
    chat.renderModelConfig({
      models: [
        { id: 'gpt-6.2-sol', name: 'GPT-6.2-Sol', description: 'Fast go-to model' },
        { id: 'gpt-6.2-astra', name: 'GPT-6.2-Astra', description: 'Flagship deep model' },
      ],
    });
    assert.deepEqual(findElements(modelSel, 'option').map((o) => [o.value, o.textContent]), [
      ['', '跟随默认模型'],
      ['gpt-6.2-sol', 'GPT-6.2-Sol'],
      ['gpt-6.2-astra', 'GPT-6.2-Astra'],
      ['custom-m', 'custom-m'],
    ]);
    assert.equal(modelSel.value, 'custom-m');

    // 3. Rapid sequential switch (model then effort) serializes PUTs using updated revision without flicker
    const gate0 = deferred();
    firstPutGate = gate0;
    modelSel.value = 'gpt-6.2-sol';
    const pModel = modelSel.trigger('change');
    effortSel.value = 'xhigh';
    const pEffort = effortSel.trigger('change');
    gate0.resolve();
    await Promise.all([pModel, pEffort]);

    const putCalls = calls.filter((c) => c.method === 'PUT' && c.url === '/api/settings');
    assert.equal(putCalls.length, 2);
    assert.deepEqual(putCalls[0].body, { revision: 1, model: 'gpt-6.2-sol' });
    assert.deepEqual(putCalls[1].body, { revision: 2, reasoning_effort: 'xhigh' });
    assert.equal(modelSel.value, 'gpt-6.2-sol');
    assert.equal(effortSel.value, 'xhigh');
    assert.equal(updatedSettings.length, 2);
    assert.equal(updatedSettings[1].revision, 3);

    // 4. 409 conflict automatically GETs latest revision and retries PUT once
    forceConflictOnce = true;
    modelSel.value = 'gpt-6.2-astra';
    await modelSel.trigger('change');
    const getSettingsCalls = calls.filter((c) => c.method === 'GET' && c.url === '/api/settings');
    assert.equal(getSettingsCalls.length, 1);
    assert.equal(modelSel.value, 'gpt-6.2-astra');
    assert.equal(serverSettings.model, 'gpt-6.2-astra');
    assert.equal(serverSettings.revision, 9);

    // 5. PUT failure rolls dropdown back to currentSettings and notifies error
    failNextPut = true;
    effortSel.value = 'low';
    await effortSel.trigger('change');
    assert.equal(effortSel.value, 'xhigh', 'failed PUT must roll back dropdown');
    assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('保存设置失败')));

    // 6. Zero-race submit guard: discuss, generateStoryboard, and runProposalAction all await pendingSettingsSave
    chat.render({
      work: { id: 'w-sync', title: '同步测试', materials: '', composer_draft: '' },
      messages: [{
        role: 'assistant',
        content: '建议按方案微调',
        meta: { action: { page_key: 'p1', candidate_id: 'c1', recommended_mode: 'revise', positive_instruction: '调大标题字号' } },
      }],
      active_jobs: [],
      pending_interactions: [],
    });

    // 6a. sendMessage awaits pendingSettingsSave
    order.length = 0;
    const gate1 = deferred();
    firstPutGate = gate1;
    effortSel.value = 'medium';
    const save1 = effortSel.trigger('change');
    els.composerInput.value = '马上发送讨论';
    await els.composerInput.trigger('input');
    const sendP = els.sendDiscussBtn.trigger('click');
    await new Promise((r) => setTimeout(r, 10));
    assert.deepEqual(order, ['PUT /api/settings'], 'POST /messages must wait until PUT /api/settings finishes');
    gate1.resolve();
    await Promise.all([save1, sendP]);
    assert.ok(order.indexOf('PUT /api/settings') < order.indexOf('POST /api/works/w-sync/messages'));

    // 6b. generateStoryboard awaits pendingSettingsSave
    order.length = 0;
    const gate2 = deferred();
    firstPutGate = gate2;
    modelSel.value = 'gpt-6.2-sol';
    const save2 = modelSel.trigger('change');
    const sbP = els.generateStoryboardBtn.trigger('click');
    await new Promise((r) => setTimeout(r, 10));
    assert.deepEqual(order, ['PUT /api/settings'], 'POST /storyboard/generate must wait until PUT /api/settings finishes');
    gate2.resolve();
    await Promise.all([save2, sbP]);
    assert.ok(order.indexOf('PUT /api/settings') < order.indexOf('POST /api/works/w-sync/storyboard/generate'));

    // 6c. runProposalAction awaits pendingSettingsSave
    order.length = 0;
    const gate3 = deferred();
    firstPutGate = gate3;
    effortSel.value = 'high';
    const save3 = effortSel.trigger('change');
    const reviseBtn = findElements(els.messages, 'button').find((b) => b.textContent === '按方案微调此页');
    assert.ok(reviseBtn);
    const actP = reviseBtn.trigger('click');
    await new Promise((r) => setTimeout(r, 10));
    assert.deepEqual(order, ['PUT /api/settings'], 'proposal action must wait until PUT /api/settings finishes');
    gate3.resolve();
    await Promise.all([save3, actP]);
    assert.ok(order.indexOf('PUT /api/settings') < order.indexOf('POST /api/works/w-sync/pages/p1/revise'));
  });
});

test('app.js boots with parallel settings/connection fetch and keeps composer and settings dialog bidirectionally synced', async () => {
  class SyncEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.style = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this._value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.files = [];
      this.scrollTop = 0;
      this.scrollHeight = 120;
    }
    get value() { return this._value; }
    set value(v) { this._value = String(v); if (this._value === '') this.files = []; }
    get parentElement() { return this.parentNode; }
    get firstChild() { return this.childNodes[0] || null; }
    get firstElementChild() { return this.childNodes.find((c) => c.nodeType === 1) || null; }
    append(...nodes) {
      for (const raw of nodes) {
        const n = typeof raw === 'string' ? new SyncEl(3, raw) : raw;
        if (n.nodeType === 11) { while (n.childNodes.length) this.appendChild(n.childNodes.shift()); }
        else this.appendChild(n);
      }
    }
    appendChild(child) {
      if (child.nodeType === 11) { while (child.childNodes.length) this.appendChild(child.childNodes.shift()); return child; }
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      this.childNodes.push(child);
      return child;
    }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) { this.childNodes.splice(idx, 1); child.parentNode = null; }
      return child;
    }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    contains(target) { return target === this || this.childNodes.some((c) => c === target || (c.nodeType === 1 && c.contains(target))); }
    querySelector(sel) {
      if (!sel.startsWith('.')) return null;
      const cls = sel.slice(1);
      for (const c of this.childNodes) {
        if (c.nodeType !== 1) continue;
        if (c.className.split(/\s+/).includes(cls)) return c;
        const found = c.querySelector(sel);
        if (found) return found;
      }
      return null;
    }
    querySelectorAll(tag) { return findElements(this, tag); }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    removeAttribute(k) { delete this.attrs[k]; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
    async trigger(type, ev = {}) {
      for (const fn of this.listeners[type] || []) await fn({ target: this, preventDefault() {}, stopPropagation() {}, ...ev });
    }
    showModal() { this.open = true; }
    close() { this.open = false; }
    focus() { doc.activeElement = this; }
    click() { this.clickCount = (this.clickCount || 0) + 1; }
    setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SyncEl(3, String(v))]; }
  }

  const byId = new Map();
  const getEl = (id) => {
    if (!byId.has(id)) byId.set(id, new SyncEl(1, id.endsWith('Btn') ? 'button' : (id.endsWith('Select') ? 'select' : 'div')));
    return byId.get(id);
  };
  getEl('workRefMode').value = 'appearance';
  getEl('workTitle').textContent = '漫画工作台';
  const doc = {
    body: new SyncEl(1, 'body'),
    activeElement: null,
    getElementById: getEl,
    addEventListener() {},
    createDocumentFragment: () => new SyncEl(11, '#fragment'),
    createElement: (tag) => { const n = new SyncEl(1, tag); n.ownerDocument = doc; return n; },
    createTextNode: (text) => new SyncEl(3, text),
  };

  let sseClosed = false;
  let sseWaiter = null;
  const closeSse = () => {
    sseClosed = true;
    if (sseWaiter) { const w = sseWaiter; sseWaiter = null; const e = new Error('aborted'); e.name = 'AbortError'; w.reject(e); }
  };

  let serverSettings = {
    revision: 1, model: 'gpt-6.2-sol', reasoning_effort: 'medium',
    system_prompt: 'sys', personal_prompt: '', enable_visual_review: false, enable_auto_repair: false,
    draw_concurrency: 3, default_title_display: 'first_page', default_subtitle_display: 'page_override', codex_path: '',
  };
  const models = [
    { id: 'gpt-6.2-sol', name: 'GPT-6.2-Sol', description: 'Fast model' },
    { id: 'gpt-6.2-astra', name: 'GPT-6.2-Astra', description: 'Deep model' },
  ];
  let workRefreshCalls = 0;

  const prev = {
    document: globalThis.document, window: globalThis.window, location: globalThis.location,
    history: globalThis.history, sessionStorage: globalThis.sessionStorage, fetch: globalThis.fetch,
  };
  const store = new Map();
  globalThis.document = doc;
  globalThis.window = { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280, innerHeight: 800 };
  globalThis.location = { hash: '', pathname: '/', search: '' };
  globalThis.history = { replaceState() {} };
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    if (url === '/api/events') {
      if (sseClosed) { const e = new Error('aborted'); e.name = 'AbortError'; throw e; }
      return {
        ok: true, status: 200, headers: { get: () => 'text/event-stream' },
        body: { getReader: () => ({ read: () => new Promise((resolve, reject) => { sseWaiter = { resolve, reject }; }) }) },
      };
    }
    if (method === 'GET' && url === '/api/connection') return jsonResp({ ready: true, models });
    if (method === 'GET' && url === '/api/runtime') return jsonResp({ build: { label: 'test' } });
    if (method === 'GET' && url === '/api/settings') return jsonResp(serverSettings);
    if (method === 'PUT' && url === '/api/settings') {
      serverSettings = { ...serverSettings, ...body, revision: serverSettings.revision + 1 };
      return jsonResp(serverSettings);
    }
    if (method === 'GET' && url === '/api/library') {
      return jsonResp({ projects: [], standalone_works: [{ id: 'w1', title: '双向同步作品', project_id: null }], trash_count: 0 });
    }
    if (method === 'GET' && url === '/api/works/w1') {
      workRefreshCalls += 1;
      return jsonResp({
        work: { id: 'w1', title: '双向同步作品', materials: '', composer_draft: '' },
        project: null, messages: [], storyboard: null, pages: [], references: [], publication: null, active_jobs: [], pending_interactions: [],
      });
    }
    return jsonResp({ ok: true });
  };

  try {
    await import(buildModuleDataUrl('app.js', new Map(), `sync-${Date.now()}`));
    await new Promise((r) => setTimeout(r, 30));

    // 1. Boot synced settings & models into composer selects
    const cModel = getEl('composerModelSelect');
    const cEffort = getEl('composerEffortSelect');
    assert.equal(cModel.value, 'gpt-6.2-sol');
    assert.equal(cEffort.value, 'medium');
    assert.deepEqual(findElements(cModel, 'option').map((o) => [o.value, o.textContent]), [
      ['', '跟随默认模型'],
      ['gpt-6.2-sol', 'GPT-6.2-Sol'],
      ['gpt-6.2-astra', 'GPT-6.2-Astra'],
    ]);

    // 2. Composer change persists, triggers refreshWork, and reflects immediately when opening settings dialog
    const refreshesBefore = workRefreshCalls;
    cModel.value = 'gpt-6.2-astra';
    await cModel.trigger('change');
    cEffort.value = 'xhigh';
    await cEffort.trigger('change');
    await new Promise((r) => setTimeout(r, 20));
    assert.ok(workRefreshCalls > refreshesBefore, 'composer settings update must trigger refreshWork');
    assert.equal(serverSettings.model, 'gpt-6.2-astra');
    assert.equal(serverSettings.reasoning_effort, 'xhigh');

    await getEl('settingsBtn').trigger('click');
    await new Promise((r) => setTimeout(r, 20));
    const dlg = getEl('settingsDialog');
    const sModel = findElements(dlg, 'select').find((s) => s.attrs.id === 'settingsModelSelect');
    const sEffort = findElements(dlg, 'select').find((s) => s.attrs.id === 'settingsReasoningEffort');
    assert.equal(sModel.value, 'gpt-6.2-astra');
    assert.equal(sEffort.value, 'xhigh');

    // 3. Editing & saving inside settings dialog immediately syncs back to composer selects
    sModel.value = '';
    await sModel.trigger('change');
    sEffort.value = 'low';
    await sEffort.trigger('change');
    await findElements(dlg, 'form')[0].trigger('submit');
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(cModel.value, '');
    assert.equal(cEffort.value, 'low');
    await findElements(getEl('notice'), 'button').find((b) => b.textContent === '关闭')?.trigger('click');
  } finally {
    closeSse();
    await new Promise((r) => setTimeout(r, 10));
    Object.assign(globalThis, prev);
  }
});

test('chat.js drives #chatActivityBar across storyboard, discussion, rewrite, filters wrong kind/work_id, and clears on work switch', async () => {
  const deferred = () => { let resolve; const p = new Promise((r) => { resolve = r; }); return { p, resolve }; };
  let sbGate = null, msgGate = null, rwGate = null;

  await withChatHarness({
    onFetch: async (method, url) => {
      if (method === 'POST' && url.endsWith('/storyboard/generate')) { await sbGate.p; return jsonResp({ revision: 1 }); }
      if (method === 'POST' && url.endsWith('/messages')) { await msgGate.p; return jsonResp({ ok: true }); }
      if (method === 'POST' && url.endsWith('/rewrite')) { await rwGate.p; return jsonResp({ revision: 2 }); }
      return jsonResp({ ok: true });
    },
  }, async ({ chat, els, notices, byClass }) => {
    const actProposal = {
      page_key: 'p1', candidate_id: 'c1', recommended_mode: 'rewrite_and_redraw',
      positive_instruction: '改写后重画', storyboard_rewrite_instruction: '优化第1格镜头',
    };
    chat.render({
      work: { id: 'w1', title: '活动条测试', materials: '', composer_draft: '' },
      messages: [{ id: 1, role: 'assistant', content: '方案', meta: { action: actProposal } }],
      active_jobs: [], pending_interactions: [],
    });
    assert.equal(els.chatActivityBar.hidden, true);

    // 1. generateStoryboard: button text -> 生成中…, activity bar visible & updated via updateChatProgress, no info notify
    sbGate = deferred();
    const sbRun = els.generateStoryboardBtn.trigger('click');
    await Promise.resolve();
    assert.equal(els.generateStoryboardBtn.textContent, '生成中…');
    assert.equal(els.chatActivityBar.hidden, false);
    assert.ok(els.chatActivityBar.textContent.includes('正在生成分镜：正在连接创作助手…'));
    assert.ok(els.chatActivityBar.textContent.includes('已用 0s'));
    assert.ok(!notices.some((n) => n.kind === 'info'), 'must not emit 5s info toast for storyboard generate');

    // Wrong kind / wrong work_id ignored
    chat.updateChatProgress({ work_id: 'w-other', kind: 'storyboard', message: '错作品' });
    chat.updateChatProgress({ work_id: 'w1', kind: 'discussion', message: '错类型' });
    assert.ok(!els.chatActivityBar.textContent.includes('错作品'));
    assert.ok(!els.chatActivityBar.textContent.includes('错类型'));

    // Matching progress updates bar text
    chat.updateChatProgress({ work_id: 'w1', kind: 'storyboard', message: '正在规划分镜格数…', detail: '3 页' });
    assert.ok(els.chatActivityBar.textContent.includes('正在生成分镜：正在规划分镜格数… · 3 页'));

    sbGate.resolve();
    await sbRun;
    assert.equal(els.chatActivityBar.hidden, true);
    assert.equal(els.generateStoryboardBtn.textContent, '生成分镜');
    assert.ok(notices.some((n) => n.kind === 'good' && n.msg.includes('分镜与文案已生成')));

    // 2. handleDiscuss: shows bar -> updateChatProgress -> first non-empty appendDelta hides immediately
    msgGate = deferred();
    els.composerInput.value = '聊聊索引';
    await els.composerInput.trigger('input');
    const msgRun = els.sendDiscussBtn.trigger('click');
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(els.chatActivityBar.hidden, false);
    assert.ok(els.chatActivityBar.textContent.includes('正在思考回复：'));
    chat.updateChatProgress({ work_id: 'w1', kind: 'discussion', message: '正在检索背景知识…' });
    assert.ok(els.chatActivityBar.textContent.includes('正在思考回复：正在检索背景知识…'));

    chat.appendDelta('w1', '先看最小例子');
    assert.equal(els.chatActivityBar.hidden, true, 'first non-empty delta must hide chatActivityBar');
    msgGate.resolve();
    await msgRun;

    // 3. rewrite_and_redraw: shows rewrite bar, hides right after rewrite completes, no info toast
    notices.length = 0;
    rwGate = deferred();
    const rwBtn = findElements(byClass(els.messages, 'action-proposal')[0], 'button')
      .find((b) => b.textContent === '更新本页分镜并重画');
    const rwRun = rwBtn.trigger('click');
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(els.chatActivityBar.hidden, false);
    assert.ok(els.chatActivityBar.textContent.includes('正在改写 p1 分镜：'));
    assert.ok(!notices.some((n) => n.kind === 'info'), 'must not emit info toast for rewrite_and_redraw');
    chat.updateChatProgress({ work_id: 'w1', kind: 'rewrite', message: '正在校验单页结构…' });
    assert.ok(els.chatActivityBar.textContent.includes('正在改写 p1 分镜：正在校验单页结构…'));
    rwGate.resolve();
    await rwRun;
    assert.equal(els.chatActivityBar.hidden, true);

    // 4. Switching work clears active bar
    sbGate = deferred();
    const sbRun2 = els.generateStoryboardBtn.trigger('click');
    await Promise.resolve();
    assert.equal(els.chatActivityBar.hidden, false);
    chat.render({ work: { id: 'w2', title: '另一作品', materials: '', composer_draft: '' }, messages: [], active_jobs: [], pending_interactions: [] });
    assert.equal(els.chatActivityBar.hidden, true);
    sbGate.resolve();
    await sbRun2;
  });
});

test('chat.js distinguishes idle vs running config switch notices, syncs effort data-val, and renders frozen job config pills', async () => {
  let rev = 1;
  let curSettings = { revision: 1, model: 'gpt-6.2-sol', reasoning_effort: 'high' };
  const models = [
    { id: 'gpt-6.2-sol', name: 'GPT-6.2-Sol' },
    { id: 'gpt-6.2-astra', name: 'GPT-6.2-Astra' },
  ];
  await withChatHarness({
    withModelControls: true,
    onFetch: async (method, url, body) => {
      if (method === 'PUT' && url === '/api/settings') {
        rev += 1;
        curSettings = { ...curSettings, ...body, revision: rev };
        return jsonResp(curSettings);
      }
      return jsonResp({ ok: true });
    },
  }, async ({ chat, els, notices, byClass }) => {
    chat.renderModelConfig({ settings: curSettings, models });
    assert.equal(els.composerEffortSelect.dataset.val, 'high');
    chat.render({ work: { id: 'w1', title: '切换提示', materials: '', composer_draft: '' }, messages: [], active_jobs: [], pending_interactions: [] });

    // Rapid consecutive changes while idle -> only final change emits idle notice
    els.composerModelSelect.value = 'gpt-6.2-astra';
    const p1 = els.composerModelSelect.trigger('change');
    els.composerEffortSelect.value = 'xhigh';
    const p2 = els.composerEffortSelect.trigger('change');
    assert.equal(els.composerEffortSelect.dataset.val, 'xhigh');
    await Promise.all([p1, p2]);
    assert.equal(notices.length, 1);
    assert.equal(notices[0].kind, 'info');
    assert.equal(notices[0].msg, '已切换为 GPT-6.2-Astra · xhigh（后续讨论、分镜与绘制生效）');

    // Render running batch job with frozen snapshot settings -> banner shows frozen pill & single-line multi-page summary
    chat.render({
      work: { id: 'w1', title: '切换提示', materials: '', composer_draft: '' },
      messages: [],
      active_jobs: [
        { id: 'job-batch', kind: 'draw', status: 'running', snapshot: { page_keys: ['p1', 'p2', 'p3'], settings: { model: 'gpt-6.2-sol', reasoning_effort: 'high' } } },
        { id: 'job-q', kind: 'draw', status: 'queued', snapshot: { page_keys: ['p4', 'p5'], settings: { model: '', reasoning_effort: 'medium' } } },
      ],
      pending_interactions: [],
    });
    const rows = byClass(els.activeJobBanner, 'job-banner-row');
    assert.equal(rows.length, 2);
    assert.ok(rows[0].textContent.includes('正在绘制整页漫画：共 3 页并行（p1、p2、p3）· 详见各页卡片'));
    assert.equal(byClass(rows[0], 'job-config-pill')[0].textContent, 'GPT-6.2-Sol · high');
    assert.ok(rows[1].textContent.includes('p4、p5 · 排队等待并行空位…'));
    assert.equal(byClass(rows[1], 'job-config-pill')[0].textContent, '默认模型 · medium');

    // Switch config while job is running -> notice explains running job keeps frozen config
    notices.length = 0;
    els.composerModelSelect.value = '';
    await els.composerModelSelect.trigger('change');
    assert.equal(notices.length, 1);
    assert.equal(notices[0].msg, '已切换为 默认模型 · xhigh（当前运行中的任务沿用原配置，新任务起生效）');
  });
});

test('gallery.js renders per-page .page-live-bar with frozen config, local stop, busy tip, and updates progress in place without DOM rebuild', async () => {
  let removeChildCount = 0;
  class LiveEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.scrollTop = 0;
    }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new LiveEl(3, n) : n); }
    appendChild(child) { child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) {
      removeChildCount += 1;
      const i = this.childNodes.indexOf(child);
      if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; }
      return child;
    }
    replaceWith(node) { const i = this.parentNode?.childNodes.indexOf(this) ?? -1; if (i !== -1) { node.parentNode = this.parentNode; this.parentNode.childNodes[i] = node; this.parentNode = null; } }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new LiveEl(3, String(v))]; }
  }

  const paneGallery = new LiveEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const postCalls = [];
  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new LiveEl(1, tag),
    createTextNode: (text) => new LiveEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    if (opts.method === 'POST') { postCalls.push(url); return jsonResp({ ok: true }); }
    return { ok: false, status: 404, headers: { get: () => '' }, blob: async () => ({}) };
  };

  try {
    const { createGallery } = await loadGalleryModule();
    const gallery = createGallery({
      onNotify: () => {},
      onRefreshWork: async () => {},
      onOpenLightbox: () => {},
      formatModel: (id) => (id === 'gpt-6.2-sol' ? 'GPT-6.2-Sol' : (id || '默认模型')),
    });
    const cardOf = (pk) => paneGallery.children.find((c) => c.dataset.pageKey === pk);
    const byClass = (node, cls) => findElements(node).filter((n) => n.className.split(/\s+/).includes(cls));

    gallery.render({
      work: { id: 'w-live', project_id: null },
      references: [{ id: 'r1' }],
      active_jobs: [
        { id: 'job-batch', kind: 'draw', status: 'running', snapshot: { page_keys: ['p1', 'p3'], settings: { model: 'gpt-6.2-sol', reasoning_effort: 'xhigh' } } },
        { id: 'job-p2', kind: 'redraw', status: 'queued', snapshot: { page_keys: ['p2'], settings: { model: '', reasoning_effort: 'medium' } } },
      ],
      busy_pages: {
        p1: { job_id: 'job-batch', kind: 'draw', status: 'running' },
        p2: { job_id: 'job-p2', kind: 'redraw', status: 'queued' },
      },
      pages: [
        { page_key: 'p1', display_mark: '1/2', role: 'main', image_attempts: 0, candidates: [] },
        { page_key: 'p2', display_mark: '2/2', role: 'main', image_attempts: 1, adopted_candidate_id: 'c2', candidates: [{ id: 'c2', text_check: { decision: 'pass', summary: '一致', issues: [] } }] },
      ],
    });

    const p1Card = cardOf('p1');
    const p2Card = cardOf('p2');
    // p1 (no candidate, batch draw): .page-live-bar appears before .card-empty, shows 停止批绘, frozen config pill & busy tip
    const p1Live = byClass(p1Card, 'page-live-bar')[0];
    const p1Empty = byClass(p1Card, 'card-empty')[0];
    assert.ok(p1Live && p1Empty);
    assert.ok(p1Card.children.indexOf(p1Live) < p1Card.children.indexOf(p1Empty));
    assert.ok(p1Live.textContent.includes('正在绘制本页：正在准备与规划步骤…'));
    assert.equal(byClass(p1Live, 'job-config-pill')[0].textContent, 'GPT-6.2-Sol · xhigh');
    const stopBatchBtn = findElements(p1Live, 'button').find((b) => b.dataset.cancelPageJob === 'job-batch');
    assert.equal(stopBatchBtn.textContent, '停止批绘');
    assert.ok(byClass(p1Card, 'page-busy-tip')[0].textContent.includes('本页正在处理中，完成后即可继续修订（其他空闲页可同时操作）。'));

    // p2 (has candidate, queued single redraw): .page-live-bar.queued after .gallery-img-wrap, shows 停止本页 & drawer busy tip
    const p2Live = byClass(p2Card, 'page-live-bar')[0];
    const p2ImgWrap = byClass(p2Card, 'gallery-img-wrap')[0];
    assert.ok(p2Live.className.includes('queued'));
    assert.ok(p2Card.children.indexOf(p2Live) === p2Card.children.indexOf(p2ImgWrap) + 1);
    assert.ok(p2Live.textContent.includes('本页排队中：等待并行空位…'));
    assert.equal(byClass(p2Live, 'job-config-pill')[0].textContent, '默认模型 · medium');
    const stopP2Btn = findElements(p2Live, 'button').find((b) => b.dataset.cancelPageJob === 'job-p2');
    assert.equal(stopP2Btn.textContent, '停止本页');
    assert.ok(byClass(p2Card, 'page-busy-tip')[0].textContent.includes('本页正在处理中，完成后即可继续修订'));

    await stopP2Btn.trigger('click');
    assert.equal(postCalls.at(-1), '/api/jobs/job-p2/cancel');

    // In-place updateProgress: zero removeChild, card reference & scrollTop unchanged, other work ignored
    paneGallery.scrollTop = 420;
    const beforeRemoves = removeChildCount;
    gallery.updateProgress({ work_id: 'other-work', job_id: 'job-batch', page_key: 'p1', message: '不应出现' });
    assert.ok(!byClass(p1Card, 'page-live-msg')[0].textContent.includes('不应出现'));

    gallery.updateProgress({ work_id: 'w-live', job_id: 'job-batch', page_key: 'p1', phase: 'drawing', message: '正在绘制画面', detail: '第 1 次尝试' });
    assert.equal(removeChildCount, beforeRemoves, 'updateProgress must update in place with zero removeChild');
    assert.strictEqual(cardOf('p1'), p1Card, 'card node reference must stay identical');
    assert.equal(paneGallery.scrollTop, 420, 'scrollTop must remain untouched');
    assert.equal(byClass(p1Card, 'page-live-msg')[0].textContent, '正在绘制本页：正在绘制画面 · 第 1 次尝试');

    // p2 queued -> running transition in place updates bar class, dot class, message & header busy pill
    gallery.updateProgress({ work_id: 'w-live', job_id: 'job-p2', page_key: 'p2', phase: 'running', message: '正在重画画面…' });
    assert.equal(removeChildCount, beforeRemoves);
    assert.strictEqual(cardOf('p2'), p2Card);
    assert.ok(!p2Live.className.includes('queued'));
    assert.ok(!byClass(p2Live, 'pulse-dot')[0].className.includes('queued'));
    assert.equal(byClass(p2Card, 'page-live-msg')[0].textContent, '正在重画本页：正在重画画面…');
    const p2BusyPill = findElements(p2Card, 'span').find((s) => Boolean(s.dataset.pageBusy));
    assert.equal(p2BusyPill.dataset.pageBusy, 'running');
    assert.equal(p2BusyPill.textContent, '重画中…');

    // onJobFinished clears p2 live bar while keeping p1 live bar
    gallery.onJobFinished({ work_id: 'w-live', job: { id: 'job-p2', kind: 'redraw', status: 'completed', snapshot: { page_keys: ['p2'] } } });
    assert.equal(byClass(cardOf('p2'), 'page-live-bar').length, 0);
    assert.equal(byClass(cardOf('p1'), 'page-live-bar').length, 1);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('gallery.js switches stage prefixes in place, releases single pages on page_done/page_failed/skipped_uncertain, keeps partial-failure errors, and restores message on reload', async () => {
  let removeChildCount = 0;
  class StageEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.scrollTop = 0;
    }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new StageEl(3, n) : n); }
    appendChild(child) { child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) {
      removeChildCount += 1;
      const i = this.childNodes.indexOf(child);
      if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; }
      return child;
    }
    replaceWith(node) { const i = this.parentNode?.childNodes.indexOf(this) ?? -1; if (i !== -1) { node.parentNode = this.parentNode; this.parentNode.childNodes[i] = node; this.parentNode = null; } }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new StageEl(3, String(v))]; }
  }

  const paneGallery = new StageEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new StageEl(1, tag),
    createTextNode: (text) => new StageEl(3, text),
  };
  globalThis.fetch = async () => ({ ok: false, status: 404, headers: { get: () => '' }, blob: async () => ({}) });

  try {
    const { createGallery } = await loadGalleryModule();
    const gallery = createGallery({ onNotify: () => {}, onRefreshWork: async () => {}, onOpenLightbox: () => {} });
    const cardOf = (pk) => paneGallery.children.find((c) => c.dataset.pageKey === pk);
    const byClass = (node, cls) => findElements(node).filter((n) => n.className.split(/\s+/).includes(cls));
    const busyPillOf = (card) => findElements(card, 'span').find((s) => Boolean(s.dataset.pageBusy));
    const btnOf = (card, label) => findElements(card, 'button').find((b) => b.textContent === label);

    // 1. Reload recovery: render(detail) restores busy_pages[pk].message & stage prefix/pill
    gallery.render({
      work: { id: 'w-stage', project_id: null },
      references: [{ id: 'r1' }],
      active_jobs: [{ id: 'job-b', kind: 'draw', status: 'running', snapshot: { page_keys: ['p1', 'p2', 'p3', 'app1'] } }],
      busy_pages: {
        p1: { job_id: 'job-b', kind: 'draw', status: 'running', stage: 'text_read', message: '正在逐处盲读画面文字…' },
        p2: { job_id: 'job-b', kind: 'draw', status: 'running', stage: 'image', message: '正在绘制整页画稿…' },
        p3: { job_id: 'job-b', kind: 'draw', status: 'running', stage: 'image', message: '' },
        app1: { job_id: 'job-b', kind: 'draw', status: 'running', stage: 'image', message: '正在绘制总结附页…' },
      },
      pages: [
        { page_key: 'p1', display_mark: '1/3', role: 'main', image_attempts: 1, candidates: [{ id: 'c1', text_check: null, review: null }] },
        { page_key: 'p2', display_mark: '2/3', role: 'main', image_attempts: 0, candidates: [] },
        { page_key: 'p3', display_mark: '3/3', role: 'main', image_attempts: 0, candidates: [] },
        { page_key: 'app1', display_mark: '总结附页', role: 'appendix', image_attempts: 0, candidates: [] },
      ],
    });

    const p1Card = cardOf('p1');
    const app1Card = cardOf('app1');
    assert.equal(byClass(p1Card, 'page-live-msg')[0].textContent, '正在盲读核字：正在逐处盲读画面文字…');
    assert.equal(busyPillOf(p1Card).textContent, '核字中…');
    assert.equal(btnOf(p1Card, '重画此页').disabled, true);
    assert.equal(byClass(cardOf('p2'), 'page-live-msg')[0].textContent, '正在绘制本页：正在绘制整页画稿…');

    // 2. Dynamic stage prefix transitions in place (zero removeChild, same node ref, preserved scrollTop)
    paneGallery.scrollTop = 360;
    const beforeRemoves = removeChildCount;
    gallery.updateProgress({ work_id: 'w-stage', job_id: 'job-b', page_key: 'p1', stage: 'review', phase: 'reviewing', message: '正在进行 5 维视觉复核…' });
    assert.equal(removeChildCount, beforeRemoves);
    assert.strictEqual(cardOf('p1'), p1Card);
    assert.equal(paneGallery.scrollTop, 360);
    assert.equal(byClass(p1Card, 'page-live-msg')[0].textContent, '正在 5 维复核：正在进行 5 维视觉复核…');
    assert.equal(busyPillOf(p1Card).textContent, '复核中…');

    gallery.updateProgress({ work_id: 'w-stage', job_id: 'job-b', page_key: 'p1', stage: 'repair', phase: 'repairing', message: '发现明确文字差异，正在自动定向修复…' });
    assert.equal(removeChildCount, beforeRemoves);
    assert.strictEqual(cardOf('p1'), p1Card);
    assert.equal(byClass(p1Card, 'page-live-msg')[0].textContent, '正在自动修复：发现明确文字差异，正在自动定向修复…');
    assert.equal(busyPillOf(p1Card).textContent, '修复中…');

    gallery.updateProgress({ work_id: 'w-stage', job_id: 'job-b', page_key: 'p1', stage: 'text_read', phase: 'checking', message: '正在复核自动修复后的文字…' });
    assert.equal(byClass(p1Card, 'page-live-msg')[0].textContent, '正在盲读核字：正在复核自动修复后的文字…');
    assert.equal(busyPillOf(p1Card).textContent, '核字中…');

    // 3. page_done releases p1 immediately without touching app1 card node
    gallery.updateProgress({ work_id: 'w-stage', job_id: 'job-b', page_key: 'p1', stage: 'done', phase: 'page_done', message: '本页已完成' });
    assert.equal(byClass(cardOf('p1'), 'page-live-bar').length, 0);
    assert.equal(busyPillOf(cardOf('p1')), undefined);
    assert.equal(btnOf(cardOf('p1'), '重画此页').disabled, false);
    assert.strictEqual(cardOf('app1'), app1Card, 'other busy page card must stay untouched');
    assert.equal(byClass(app1Card, 'page-live-bar').length, 1);

    // 4. skipped_uncertain releases p3 immediately
    gallery.updateProgress({ work_id: 'w-stage', job_id: 'job-b', page_key: 'p3', stage: 'image', phase: 'skipped_uncertain', warning: true, message: '存在未确认的绘图调用' });
    assert.equal(byClass(cardOf('p3'), 'page-live-bar').length, 0);
    assert.equal(btnOf(cardOf('p3'), '重画此页').disabled, false);

    // 5. page_failed releases p2 immediately and lands persistent .page-error-box with tech detail
    gallery.updateProgress({
      work_id: 'w-stage', job_id: 'job-b', page_key: 'p2', stage: 'image', phase: 'page_failed', warning: true,
      message: '页面 p2 绘制失败：助手本轮未调用绘图工具，没有生成图片。',
      error_detail: '错误类型：image_unavailable',
    });
    assert.equal(byClass(cardOf('p2'), 'page-live-bar').length, 0);
    assert.equal(btnOf(cardOf('p2'), '重画此页').disabled, false);
    const p2ErrBefore = byClass(cardOf('p2'), 'page-error-box');
    assert.equal(p2ErrBefore.length, 1);
    assert.ok(p2ErrBefore[0].textContent.includes('未调用绘图工具'));
    assert.ok(findElements(p2ErrBefore[0], 'pre')[0].textContent.includes('image_unavailable'));

    // 6. Batch completes with status='completed' and page_errors -> p2 keeps error box, p1/app1 stay clean
    gallery.onJobFinished({
      work_id: 'w-stage',
      job: { id: 'job-b', kind: 'draw', status: 'completed', snapshot: { page_keys: ['p1', 'p2', 'p3', 'app1'] } },
      page_errors: { p2: { message: '页面 p2 绘制失败：助手本轮未调用绘图工具，没有生成图片。', detail: '错误类型：image_unavailable' } },
    });
    assert.equal(byClass(cardOf('app1'), 'page-live-bar').length, 0);
    assert.equal(byClass(cardOf('p1'), 'page-error-box').length, 0);
    assert.equal(byClass(cardOf('app1'), 'page-error-box').length, 0);
    const p2ErrAfter = byClass(cardOf('p2'), 'page-error-box');
    assert.equal(p2ErrAfter.length, 1, 'partial failure error box must survive completed batch job.finished');
    assert.ok(p2ErrAfter[0].textContent.includes('未调用绘图工具'));
    assert.ok(findElements(p2ErrAfter[0], 'pre')[0].textContent.includes('image_unavailable'));
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('chat.js shrinks #activeJobBanner remaining pages on page_done/page_failed and unlocks finished page action buttons immediately', async () => {
  await withChatHarness({}, async ({ chat, els, byClass }) => {
    const mkAct = (pk) => ({
      page_key: pk, candidate_id: `c-${pk}`, display_mark: pk, version_label: '版本 1',
      recommended_mode: 'clean_redraw', positive_instruction: `优化 ${pk} 构图`,
    });
    const batchJob = {
      id: 'job-batch', kind: 'draw', status: 'running',
      snapshot: { page_keys: ['p1', 'p2', 'app1'], settings: { model: '', reasoning_effort: 'high' } },
    };
    const baseDetail = {
      work: { id: 'w-rem', title: '剩余页测试', materials: '', composer_draft: '' },
      messages: [
        { id: 1, role: 'assistant', content: 'p1 方案', meta: { action: mkAct('p1') } },
        { id: 2, role: 'assistant', content: 'app1 方案', meta: { action: mkAct('app1') } },
      ],
      active_jobs: [batchJob],
      busy_pages: {
        p1: { job_id: 'job-batch', kind: 'draw', status: 'running', stage: 'image', message: '' },
        p2: { job_id: 'job-batch', kind: 'draw', status: 'running', stage: 'image', message: '' },
        app1: { job_id: 'job-batch', kind: 'draw', status: 'running', stage: 'image', message: '' },
      },
      pending_interactions: [],
    };
    chat.render(baseDetail);

    const proposals = byClass(els.messages, 'action-proposal');
    assert.equal(proposals.length, 2);
    const p1Btns = findElements(proposals[0], 'button');
    const app1Btns = findElements(proposals[1], 'button');
    assert.ok(p1Btns.every((b) => b.disabled), 'p1 action buttons start locked while busy');
    assert.ok(app1Btns.every((b) => b.disabled), 'app1 action buttons start locked while busy');
    assert.ok(els.activeJobBanner.textContent.includes('共 3 页并行（p1、p2、app1）· 详见各页卡片'));

    // p1 completes -> banner shrinks to 2/3, p1 action buttons unlock immediately while app1 stays locked
    chat.updateProgress({ job_id: 'job-batch', work_id: 'w-rem', page_key: 'p1', stage: 'done', phase: 'page_done', message: '本页已完成' });
    assert.ok(els.activeJobBanner.textContent.includes('剩余 2/3 页（p2、app1）· 详见各页卡片'));
    assert.ok(p1Btns.every((b) => !b.disabled), 'p1 action buttons must unlock right after page_done');
    assert.ok(app1Btns.every((b) => b.disabled), 'app1 action buttons must remain locked');

    // app1 reports stage message, then p2 fails -> banner switches to single remaining page with live message
    chat.updateProgress({ job_id: 'job-batch', work_id: 'w-rem', page_key: 'app1', stage: 'text_read', phase: 'checking', message: '正在逐处盲读画面文字…' });
    chat.updateProgress({ job_id: 'job-batch', work_id: 'w-rem', page_key: 'p2', stage: 'image', phase: 'page_failed', warning: true, message: '失败' });
    assert.ok(els.activeJobBanner.textContent.includes('剩余 1/3 页（app1 · 正在逐处盲读画面文字…）'));
    assert.ok(app1Btns.every((b) => b.disabled));

    // Reload mid-batch with only app1 still in busy_pages -> banner & button locks match immediately
    chat.render({
      ...baseDetail,
      busy_pages: { app1: { job_id: 'job-batch', kind: 'draw', status: 'running', stage: 'image', message: '慢速绘制 app1 中…' } },
    });
    const reloaded = byClass(els.messages, 'action-proposal');
    assert.ok(els.activeJobBanner.textContent.includes('剩余 1/3 页（app1 · 慢速绘制 app1 中…）'));
    assert.ok(findElements(reloaded[0], 'button').every((b) => !b.disabled));
    assert.ok(findElements(reloaded[1], 'button').every((b) => b.disabled));
  });
});

test('publication.js shows live progress bar with model pill & timer, updates in place, supports angle pairing, saving state, discuss handoff, and work-switch cleanup', async () => {
  let removeChildCount = 0;
  class PubEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.disabled = false;
      this.hidden = false;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new PubEl(3, n) : n); }
    appendChild(child) { child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) {
      removeChildCount += 1;
      const i = this.childNodes.indexOf(child);
      if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; }
      return child;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    focus() { globalThis.document.activeElement = this; this.focused = true; }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new PubEl(3, String(v))]; }
  }

  const panePub = new PubEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const calls = [];
  const notices = [];
  const discussPayloads = [];
  const busyChanges = [];
  let genGate = null, saveGate = null;

  const generatedPub = {
    requirements: '保持克制',
    stale: false,
    titles: [
      { id: 't1', angle: '反常识机制', text: '标题 A', created_at: '2026-01-01T00:00:00Z' },
      { id: 't2', angle: '故事共鸣', text: '标题 B', created_at: '2026-01-01T00:00:00Z' },
      { id: 't3', angle: '孤立角度', text: '标题 C', created_at: '2026-01-01T00:00:00Z' },
    ],
    bodies: [
      { id: 'b1', angle: '反常识机制', text: '正文 A', created_at: '2026-01-01T00:00:00Z' },
      { id: 'b2', angle: '故事共鸣', text: '正文 B', created_at: '2026-01-01T00:00:00Z' },
    ],
    hashtags: [{ id: 'h1', text: '#知识漫画 #索引' }],
    selected: { title_id: null, body_id: null, hashtag_id: 'h1' },
  };
  let curPub = { requirements: '', stale: false, titles: [], bodies: [], hashtags: [], selected: { title_id: null, body_id: null, hashtag_id: null } };

  globalThis.document = {
    activeElement: null,
    getElementById: (id) => (id === 'panePublication' ? panePub : null),
    createElement: (tag) => new PubEl(1, tag),
    createTextNode: (text) => new PubEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ method, url, body });
    if (method === 'POST' && url.endsWith('/publication/generate')) {
      if (genGate) await genGate.promise;
      curPub = JSON.parse(JSON.stringify(generatedPub));
      return jsonResp(curPub);
    }
    if (method === 'PUT' && url.endsWith('/publication/selection')) {
      curPub = { ...curPub, selected: { ...curPub.selected, ...body.selection } };
      return jsonResp(curPub);
    }
    if (method === 'POST' && url.endsWith('/publication/options')) {
      if (saveGate) await saveGate.promise;
      curPub = { ...curPub, titles: [...curPub.titles, { id: 't-new', text: body.text }] };
      return jsonResp(curPub);
    }
    return jsonResp(curPub);
  };

  const byClass = (node, cls) => findElements(node).filter((n) => n.className.split(/\s+/).includes(cls));
  const btnOf = (label) => findElements(panePub, 'button').find((b) => b.textContent === label);

  try {
    const { createPublication } = await loadJsModule('publication.js');
    const pub = createPublication({
      onNotify: (msg, kind) => notices.push({ msg, kind }),
      onRefreshWork: async () => {
        pub.render({ work: { id: 'w1' }, storyboard: { revision: 1 }, publication: curPub });
      },
      formatModel: (id) => (id === 'gpt-5' ? 'GPT-5' : '默认模型'),
      getModelConfig: () => ({ model: 'gpt-5', reasoning_effort: 'high' }),
      onDiscussPublication: (ctx) => { discussPayloads.push(ctx); },
      onPublicationBusyChange: (wid, busy) => { busyChanges.push({ wid, busy }); },
    });

    pub.render({ work: { id: 'w1' }, storyboard: { revision: 1 }, publication: curPub });
    assert.ok(panePub.textContent.includes('想写出更贴近你想法的文案？建议先在左侧聊定发布方向'));
    await btnOf('去讨论区聊方向').trigger('click');
    assert.deepEqual(discussPayloads, [{ mode: 'discuss' }]);

    // 1. triggerGenerate shows .page-live-bar with pulse dot, model pill, timer & disabled 生成中… button + notifies busy change
    genGate = deferred();
    const genRun = pub.triggerGenerate();
    await Promise.resolve();
    assert.deepEqual(busyChanges, [{ wid: 'w1', busy: true }]);
    assert.equal(btnOf('生成中…').disabled, true);
    const liveBar = byClass(panePub, 'page-live-bar')[0];
    assert.ok(liveBar && liveBar.dataset.pubLive === '1');
    assert.equal(byClass(liveBar, 'pulse-dot').length, 1);
    assert.equal(byClass(liveBar, 'job-config-pill')[0].textContent, 'GPT-5 · high');
    assert.ok(byClass(liveBar, 'page-live-msg')[0].textContent.includes('正在整合分镜与讨论脉络…'));
    assert.equal(byClass(liveBar, 'chat-activity-elapsed')[0].textContent, '已用 0s');

    // 2. updateChatProgress updates live bar in place with zero DOM rebuild & filters wrong kind/work_id
    const beforeRemoves = removeChildCount;
    pub.updateChatProgress({ work_id: 'w-other', kind: 'publication', message: '错作品' });
    pub.updateChatProgress({ work_id: 'w1', kind: 'rewrite', message: '错类型' });
    assert.ok(!byClass(liveBar, 'page-live-msg')[0].textContent.includes('错'));

    pub.updateChatProgress({ work_id: 'w1', kind: 'publication', message: '正在提炼作者观点', detail: '3 个角度' });
    assert.equal(removeChildCount, beforeRemoves, 'updateChatProgress must update in place without rebuilding DOM');
    assert.equal(byClass(liveBar, 'page-live-msg')[0].textContent, '正在生成发布文案：正在提炼作者观点 · 3 个角度');

    genGate.resolve();
    await genRun;
    assert.equal(byClass(panePub, 'page-live-bar').length, 0);
    assert.equal(btnOf('生成文案候选').disabled, false);
    assert.deepEqual(busyChanges, [{ wid: 'w1', busy: true }, { wid: 'w1', busy: false }]);

    // 2b. 发到讨论区打磨 & 手动改写 (fills manual input + angle + focuses input)
    const titleSecInit = findElements(panePub, 'section').find((s) => s.dataset.pubPart === 'titles');
    await findElements(titleSecInit, 'button').find((b) => b.textContent === '发到讨论区打磨').trigger('click');
    assert.deepEqual(discussPayloads[1], {
      mode: 'refine', part: 'titles', option_id: 't1', label: '标题 #1', angle: '反常识机制', text: '标题 A',
    });
    const bodySecInit = findElements(panePub, 'section').find((s) => s.dataset.pubPart === 'bodies');
    await findElements(bodySecInit, 'button').find((b) => b.textContent === '手动改写').trigger('click');
    const bodyManualArea = findElements(panePub, 'textarea').find((t) => t.dataset.manualInput === 'bodies');
    const bodyAngleInp = findElements(findElements(panePub, 'section').find((s) => s.dataset.pubPart === 'bodies'), 'input')[0];
    assert.equal(bodyManualArea.value, '正文 A');
    assert.equal(bodyAngleInp.value, '反常识机制');
    assert.equal(globalThis.document.activeElement, bodyManualArea);
    assert.equal(pub.getRequirementsDraft(), '保持克制');
    assert.equal(pub.getRequirementsDraft('w1'), '保持克制');
    assert.equal(pub.getRequirementsDraft('w-other'), undefined);

    // 2c. External generate sync (beginExternalGenerate / endExternalGenerate) isolates by workId
    pub.beginExternalGenerate('w1');
    assert.equal(byClass(panePub, 'page-live-bar').length, 1);
    assert.equal(btnOf('生成中…').disabled, true);
    pub.updateChatProgress({ work_id: 'w1', kind: 'publication', message: '左侧发起的进度' });
    assert.ok(byClass(panePub, 'page-live-msg')[0].textContent.includes('左侧发起的进度'));
    pub.render({ work: { id: 'w2' }, storyboard: { revision: 1 }, publication: { requirements: '', stale: false, titles: [], bodies: [], hashtags: [], selected: {} } });
    assert.equal(byClass(panePub, 'page-live-bar').length, 0);
    assert.equal(btnOf('生成文案候选').disabled, false, 'external generate on w1 must not lock w2');
    pub.render({ work: { id: 'w1' }, storyboard: { revision: 1 }, publication: curPub });
    assert.equal(byClass(panePub, 'page-live-bar').length, 1);
    pub.endExternalGenerate('w1');
    assert.equal(byClass(panePub, 'page-live-bar').length, 0);
    assert.equal(btnOf('生成文案候选').disabled, false);

    // 3. Angle pairing: titles/bodies with matching angle show 选用同角度成套,孤立角度 does not; clicking pairs title+body & keeps hashtag
    const titleSec = findElements(panePub, 'section').find((s) => s.dataset.pubPart === 'titles');
    const pairBtns = findElements(titleSec, 'button').filter((b) => b.textContent === '选用同角度成套');
    assert.equal(pairBtns.length, 2, 'only titles with matching body angle should show 选用同角度成套');
    await pairBtns[0].trigger('click');
    const selCall = calls.findLast((c) => c.method === 'PUT' && c.url.endsWith('/publication/selection'));
    assert.deepEqual(selCall.body.selection, { title_id: 't1', body_id: 'b1' });
    assert.equal(curPub.selected.hashtag_id, 'h1', 'existing selected hashtag must stay preserved');

    // 4. Manual add option shows 保存中… only on that section
    const titleInput = findElements(titleSec, 'input')[0];
    titleInput.value = '手写新标题';
    await titleInput.trigger('input');
    saveGate = deferred();
    const saveRun = findElements(titleSec, 'button').find((b) => b.textContent === '保存为新候选').trigger('click');
    await Promise.resolve();
    const savingTitleSec = findElements(panePub, 'section').find((s) => s.dataset.pubPart === 'titles');
    const bodySec = findElements(panePub, 'section').find((s) => s.dataset.pubPart === 'bodies');
    assert.ok(findElements(savingTitleSec, 'button').some((b) => b.textContent === '保存中…' && b.disabled));
    assert.ok(findElements(bodySec, 'button').some((b) => b.textContent === '保存为新候选' && b.disabled));
    saveGate.resolve();
    await saveRun;

    // 5. Work switch while generating clears timer/bar and prevents stale response from overwriting new work
    genGate = deferred();
    const genRun2 = pub.triggerGenerate();
    await Promise.resolve();
    assert.equal(byClass(panePub, 'page-live-bar').length, 1);
    pub.render({ work: { id: 'w2' }, storyboard: { revision: 1 }, publication: { requirements: '', stale: false, titles: [], bodies: [], hashtags: [], selected: {} } });
    assert.equal(byClass(panePub, 'page-live-bar').length, 0);
    assert.equal(btnOf('生成文案候选').disabled, false);
    genGate.resolve();
    await genRun2;
    assert.equal(byClass(panePub, 'page-live-bar').length, 0);

    // 6. Work switch while run() (manual save) is in flight must not lock new work buttons during or after completion
    pub.render({ work: { id: 'w1' }, storyboard: { revision: 1 }, publication: curPub });
    const tSec = findElements(panePub, 'section').find((s) => s.dataset.pubPart === 'titles');
    const tInp = findElements(tSec, 'input')[0];
    tInp.value = '在途标题';
    await tInp.trigger('input');
    saveGate = deferred();
    const inFlightSave = findElements(tSec, 'button').find((b) => b.textContent === '保存为新候选').trigger('click');
    await Promise.resolve();
    pub.render({ work: { id: 'w2' }, storyboard: { revision: 1 }, publication: { requirements: '', stale: false, titles: [], bodies: [], hashtags: [], selected: {} } });
    assert.equal(btnOf('生成文案候选').disabled, false, 'switching away during w1 run() must not disable w2 generate button');
    const w2TitleSec = findElements(panePub, 'section').find((s) => s.dataset.pubPart === 'titles');
    assert.equal(findElements(w2TitleSec, 'button').find((b) => b.textContent === '保存为新候选').disabled, false);
    saveGate.resolve();
    await inFlightSave;
    assert.equal(btnOf('生成文案候选').disabled, false, 'w1 run() settling must keep w2 buttons unlocked');
    assert.equal(findElements(findElements(panePub, 'section').find((s) => s.dataset.pubPart === 'titles'), 'button').find((b) => b.textContent === '保存为新候选').disabled, false);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('storyboard.js renders persistent per-page rewrite live bar, updates in place, separates saving vs rewriting button states, and cleans up on work switch', async () => {
  let removeChildCount = 0;
  class SbEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.scrollTop = 0;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new SbEl(3, n) : n); }
    appendChild(child) { child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) {
      removeChildCount += 1;
      const i = this.childNodes.indexOf(child);
      if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; }
      return child;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    querySelector(sel) {
      const m = sel.match(/^\[data-([a-z-]+)\]$/);
      if (!m) return null;
      const key = m[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      return findElements(this).find((n) => Object.prototype.hasOwnProperty.call(n.dataset, key)) || null;
    }
    querySelectorAll() { return []; }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SbEl(3, String(v))]; }
  }

  const paneSb = new SbEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const notices = [];
  let saveGate = null, rwGate = null;

  const baseSpec = {
    title: '单页改写测试', subtitle: '', footer: '', core_question: '', art_direction: '',
    title_display: 'first_page', subtitle_display: 'page_override', characters: [],
    pages: [
      { page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '原目的', panels: [{ scene: '场景1', shot_focus: '', dialogue: [], screen_text: '', interface_label: '', diagram: {} }] },
      { page_key: 'p2', role: 'main', subtitle: '', page_label: '', purpose: '第2页', panels: [{ scene: '场景2', shot_focus: '', dialogue: [], screen_text: '', interface_label: '', diagram: {} }] },
    ],
  };

  globalThis.document = {
    getElementById: (id) => (id === 'paneStoryboard' ? paneSb : null),
    createElement: (tag) => new SbEl(1, tag),
    createTextNode: (text) => new SbEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    if (method === 'PUT' && url.endsWith('/storyboard')) {
      if (saveGate) await saveGate.promise;
      return jsonResp({ revision: 2, spec: baseSpec, stale_pages: [] });
    }
    if (method === 'POST' && url.includes('/rewrite')) {
      if (rwGate) await rwGate.promise;
      const next = JSON.parse(JSON.stringify(baseSpec));
      next.pages[0].purpose = '已改写目的';
      return jsonResp({ revision: 3, spec: next, stale_pages: ['p1'], summary: '完成改写' });
    }
    return jsonResp({ ok: true });
  };

  const byClass = (node, cls) => findElements(node).filter((n) => n.className.split(/\s+/).includes(cls));
  const cardOf = (pk) => findElements(paneSb, 'article').find((a) => a.dataset.pageKey === pk);

  try {
    const { createStoryboard } = await loadJsModule('storyboard.js');
    const sb = createStoryboard({
      onNotify: (msg, kind) => notices.push({ msg, kind }),
      onRefreshWork: async () => {},
      onSwitchTab: () => {},
    });
    sb.render({ work: { id: 'w1', title: '单页改写测试' }, storyboard: { revision: 1, spec: baseSpec, stale_pages: [] }, pages: [] });

    // 1. Save storyboard shows 保存中… on save button only
    saveGate = deferred();
    const saveRun = findElements(paneSb, 'button').find((b) => b.dataset.saveBtn === '1').trigger('click');
    await Promise.resolve();
    assert.equal(findElements(paneSb, 'button').find((b) => b.dataset.saveBtn === '1').textContent, '保存中…');
    assert.ok(findElements(cardOf('p1'), 'button').some((b) => b.textContent === '重写本页' && b.disabled));
    saveGate.resolve();
    await saveRun;
    assert.equal(findElements(paneSb, 'button').find((b) => b.dataset.saveBtn === '1').textContent, '保存分镜');

    // 2. Rewrite p1 shows persistent .page-live-bar above .revise-bar, button 改写中…, no info toast, save button remains 保存分镜
    notices.length = 0;
    rwGate = deferred();
    const p1Card = cardOf('p1');
    const rwInput = findElements(p1Card, 'input').find((i) => i.getAttribute('aria-label') === '重写 p1 要求');
    rwInput.value = '把第 1 格改成终端对比';
    const rwRun = findElements(p1Card, 'button').find((b) => b.textContent === '重写本页').trigger('click');
    await Promise.resolve();
    assert.ok(!notices.some((n) => n.kind === 'info'), 'rewrite must use persistent live bar instead of 5s info toast');
    assert.equal(findElements(paneSb, 'button').find((b) => b.dataset.saveBtn === '1').textContent, '保存分镜');
    const activeP1 = cardOf('p1');
    const liveBar = byClass(activeP1, 'page-live-bar')[0];
    const panelsDrawer = findElements(activeP1, 'details').find((d) => d.dataset.panelsDrawer === 'p1');
    const reviseBar = byClass(panelsDrawer, 'revise-bar')[0];
    assert.ok(liveBar && liveBar.dataset.rewriteLive === 'p1');
    assert.ok(panelsDrawer && reviseBar);
    assert.ok(activeP1.childNodes.indexOf(liveBar) >= 0 && activeP1.childNodes.indexOf(liveBar) < activeP1.childNodes.indexOf(panelsDrawer));
    assert.equal(findElements(activeP1, 'button').find((b) => b.textContent === '改写中…').disabled, true);
    assert.equal(byClass(cardOf('p2'), 'page-live-bar').length, 0);

    // 3. updateChatProgress updates in place (zero removeChild) and filters wrong kind/work_id/page_key
    const beforeRemoves = removeChildCount;
    sb.updateChatProgress({ work_id: 'w-other', kind: 'rewrite', page_key: 'p1', message: '错作品' });
    sb.updateChatProgress({ work_id: 'w1', kind: 'publication', page_key: 'p1', message: '错类型' });
    sb.updateChatProgress({ work_id: 'w1', kind: 'rewrite', page_key: 'p2', message: '错页' });
    assert.ok(!byClass(liveBar, 'page-live-msg')[0].textContent.includes('错'));

    sb.updateChatProgress({ work_id: 'w1', kind: 'rewrite', page_key: 'p1', message: '正在重构本页镜头与对白…' });
    assert.equal(removeChildCount, beforeRemoves, 'updateChatProgress must update in place with zero DOM rebuild');
    assert.equal(byClass(liveBar, 'page-live-msg')[0].textContent, '正在改写 p1 分镜：正在重构本页镜头与对白…');

    rwGate.resolve();
    await rwRun;
    assert.equal(byClass(cardOf('p1'), 'page-live-bar').length, 0);
    assert.ok(notices.some((n) => n.kind === 'good' && n.msg.includes('完成改写')));

    // 4. Work switch while rewriting cleans up live bar, keeps w2 unlocked during & after w1 completion, and ignores stale response
    rwGate = deferred();
    const p1Card2 = cardOf('p1');
    findElements(p1Card2, 'input').find((i) => i.getAttribute('aria-label') === '重写 p1 要求').value = '二次改写';
    const rwRun2 = findElements(p1Card2, 'button').find((b) => b.textContent === '重写本页').trigger('click');
    await Promise.resolve();
    assert.equal(byClass(paneSb, 'page-live-bar').length, 1);
    sb.render({ work: { id: 'w2', title: '作品2' }, storyboard: { revision: 1, spec: baseSpec, stale_pages: [] }, pages: [] });
    assert.equal(byClass(paneSb, 'page-live-bar').length, 0);
    assert.equal(findElements(paneSb, 'button').find((b) => b.dataset.saveBtn === '1').disabled, false, 'w2 save button must stay enabled while w1 rewrite is in flight');
    assert.equal(findElements(paneSb, 'button').find((b) => b.dataset.drawBtn === '1').disabled, false, 'w2 draw button must stay enabled while w1 rewrite is in flight');
    assert.equal(findElements(cardOf('p1'), 'button').find((b) => b.textContent === '重写本页').disabled, false, 'w2 rewrite button must stay enabled while w1 rewrite is in flight');
    rwGate.resolve();
    await rwRun2;
    assert.equal(byClass(paneSb, 'page-live-bar').length, 0);
    assert.equal(findElements(paneSb, 'button').find((b) => b.dataset.saveBtn === '1').disabled, false);
    assert.equal(findElements(paneSb, 'button').find((b) => b.dataset.drawBtn === '1').disabled, false);
    assert.equal(findElements(cardOf('p1'), 'button').find((b) => b.textContent === '重写本页').disabled, false);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('gallery.js top adopt-all toolbar handles clean direct adopt, risk confirm/cancel, busy/all-adopted states, and single-page submitting/downloading labels', async () => {
  class GalEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.scrollTop = 0;
    }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new GalEl(3, n) : n); }
    prepend(n) { n.parentNode = this; this.childNodes.unshift(n); }
    appendChild(child) { child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; } return child; }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    replaceWith(node) { const i = this.parentNode?.childNodes.indexOf(this) ?? -1; if (i !== -1) { node.parentNode = this.parentNode; this.parentNode.childNodes[i] = node; this.parentNode = null; } }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    click() {}
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new GalEl(3, String(v))]; }
  }

  const paneGallery = new GalEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const prevCreate = URL.createObjectURL;
  const prevRevoke = URL.revokeObjectURL;
  const postCalls = [];
  const confirms = [];
  const notices = [];
  let confirmResult = false;
  let adoptGate = null, dlGate = null;

  globalThis.document = {
    body: new GalEl(1, 'body'),
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new GalEl(1, tag),
    createTextNode: (text) => new GalEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    if (method === 'POST') {
      postCalls.push({ url, body: JSON.parse(opts.body) });
      if (adoptGate) await adoptGate.promise;
      return jsonResp({ ok: true });
    }
    if (url.includes('/image') && dlGate) await dlGate.promise;
    return { ok: true, status: 200, headers: { get: () => 'image/png' }, blob: async () => ({ url }) };
  };
  URL.createObjectURL = (b) => `blob:${b.url || 'dl'}`;
  URL.revokeObjectURL = () => {};

  const adoptAllBtn = () => findElements(paneGallery, 'button').find((b) => b.dataset.adoptAllBtn === '1');
  const cardOf = (pk) => paneGallery.children.find((c) => c.dataset.pageKey === pk);
  const btnIn = (node, label) => findElements(node, 'button').find((b) => b.textContent === label);

  try {
    const { createGallery } = await loadGalleryModule();
    const gallery = createGallery({
      onNotify: (msg, kind) => notices.push({ msg, kind }),
      onRefreshWork: async () => {},
      onOpenLightbox: () => {},
      onConfirm: async (title, msg, okLabel) => { confirms.push({ title, msg, okLabel }); return confirmResult; },
    });

    // 1. Clean pages (all pass + current) -> direct POST /pages/adopt-all with zero confirm dialog
    gallery.render({
      work: { id: 'w1', project_id: null }, references: [{ id: 'r1' }],
      pages: [
        { page_key: 'p1', display_mark: '1/2', role: 'main', has_current_candidate: true, stale: false, adopted_candidate_id: null, candidates: [{ id: 'c1', text_check: { decision: 'pass', issues: [] } }] },
        { page_key: 'p2', display_mark: '2/2', role: 'main', has_current_candidate: true, stale: false, adopted_candidate_id: null, candidates: [{ id: 'c2', text_check: { decision: 'pass', issues: [] } }] },
      ],
    });
    assert.equal(paneGallery.children[0].dataset.galleryBar, '1');
    assert.ok(paneGallery.children[0].textContent.includes('已采用 0 / 2 页'));
    assert.equal(adoptAllBtn().textContent, '一键采用全部（2）');
    assert.equal(adoptAllBtn().disabled, false);

    await adoptAllBtn().trigger('click');
    assert.equal(confirms.length, 0, 'clean pages must adopt directly without confirmation');
    assert.equal(postCalls.length, 1);
    assert.equal(postCalls[0].url, '/api/works/w1/pages/adopt-all');
    assert.deepEqual(postCalls[0].body, { items: [{ page_key: 'p1', candidate_id: 'c1' }, { page_key: 'p2', candidate_id: 'c2' }] });
    assert.ok(notices.some((n) => n.kind === 'good' && n.msg.includes('已一键采用 2 页画稿')));

    // 2. Risk pages (differ + stale/non-current) -> shows confirm listing reasons; cancel skips API; confirm calls API
    postCalls.length = 0;
    gallery.render({
      work: { id: 'w2', project_id: null }, references: [{ id: 'r1' }],
      pages: [
        { page_key: 'p1', display_mark: '1/2', role: 'main', has_current_candidate: true, stale: false, adopted_candidate_id: null, candidates: [{ id: 'c1', text_check: { decision: 'differ', issues: [] } }] },
        { page_key: 'p2', display_mark: '2/2', role: 'main', has_current_candidate: false, stale: false, adopted_candidate_id: null, candidates: [{ id: 'c2', text_check: { decision: 'pass', issues: [] } }] },
      ],
    });
    confirmResult = false;
    await adoptAllBtn().trigger('click');
    assert.equal(confirms.length, 1);
    assert.ok(confirms[0].msg.includes('文字核验有差异'));
    assert.ok(confirms[0].msg.includes('分镜已改，画稿过期'));
    assert.equal(postCalls.length, 0, 'cancelling confirm must not call adopt-all');

    confirmResult = true;
    await adoptAllBtn().trigger('click');
    assert.equal(postCalls.length, 1);
    assert.equal(postCalls[0].url, '/api/works/w2/pages/adopt-all');

    // 3. Busy pending page -> 一键采用全部（待空闲）disabled; all adopted -> 已全部采用 disabled
    gallery.render({
      work: { id: 'w3', project_id: null }, references: [{ id: 'r1' }],
      busy_pages: { p1: { job_id: 'j1', kind: 'redraw', status: 'running' } },
      pages: [
        { page_key: 'p1', display_mark: '1/1', role: 'main', has_current_candidate: true, stale: false, adopted_candidate_id: null, candidates: [{ id: 'c1', text_check: { decision: 'pass', issues: [] } }] },
      ],
    });
    assert.equal(adoptAllBtn().textContent, '一键采用全部（待空闲）');
    assert.equal(adoptAllBtn().disabled, true);

    gallery.render({
      work: { id: 'w4', project_id: null }, references: [{ id: 'r1' }],
      pages: [
        {
          page_key: 'p1', display_mark: '1/1', role: 'main', has_current_candidate: true, stale: false, adopted_candidate_id: 'c1',
          candidates: [
            { id: 'c2', text_check: { decision: 'pass', issues: [] } },
            { id: 'c1', text_check: { decision: 'pass', issues: [] } },
          ],
        },
      ],
    });
    assert.ok(paneGallery.children[0].textContent.includes('已采用 1 / 1 页'));
    assert.equal(adoptAllBtn().textContent, '已全部采用');
    assert.equal(adoptAllBtn().disabled, true);

    // 3b. Switching candidate chip on an adopted page immediately updates top bar to 一键采用全部（1）enabled
    await btnIn(cardOf('p1'), '版本 2').trigger('click');
    assert.equal(adoptAllBtn().textContent, '一键采用全部（1）');
    assert.equal(adoptAllBtn().disabled, false);

    // 3c. Partial drawn & adopted (1/2 adopted, 1 page undrawn) must NOT display 已全部采用
    gallery.render({
      work: { id: 'w4b', project_id: null }, references: [{ id: 'r1' }],
      pages: [
        { page_key: 'p1', display_mark: '1/2', role: 'main', has_current_candidate: true, stale: false, adopted_candidate_id: 'c1', candidates: [{ id: 'c1', text_check: { decision: 'pass', issues: [] } }] },
        { page_key: 'p2', display_mark: '2/2', role: 'main', has_current_candidate: false, stale: false, adopted_candidate_id: null, candidates: [] },
      ],
    });
    assert.ok(paneGallery.children[0].textContent.includes('已采用 1 / 2 页'));
    assert.equal(adoptAllBtn().textContent, '一键采用全部');
    assert.notEqual(adoptAllBtn().textContent, '已全部采用');
    assert.equal(adoptAllBtn().disabled, true);

    // 4. Single-page submitting & downloading states (采用中…, 加入中…, 下载中…)
    gallery.render({
      work: { id: 'w5', project_id: null }, references: [{ id: 'r1' }],
      pages: [
        { page_key: 'p1', display_mark: '1/1', role: 'main', has_current_candidate: true, stale: false, adopted_candidate_id: null, candidates: [{ id: 'c1', text_check: { decision: 'pass', issues: [] } }] },
      ],
    });
    adoptGate = deferred();
    const singleAdopt = btnIn(cardOf('p1'), '设为采用').trigger('click');
    await Promise.resolve();
    assert.equal(btnIn(cardOf('p1'), '采用中…').disabled, true);
    adoptGate.resolve();
    await singleAdopt;

    adoptGate = null;
    dlGate = deferred();
    const dlRun = btnIn(cardOf('p1'), '下载原图').trigger('click');
    await Promise.resolve();
    assert.equal(btnIn(cardOf('p1'), '下载中…').disabled, true);
    dlGate.resolve();
    await dlRun;
    assert.equal(btnIn(cardOf('p1'), '下载原图').disabled, false);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
    URL.createObjectURL = prevCreate;
    URL.revokeObjectURL = prevRevoke;
  }
});

test('chat.js + app.js wire publication discussion handoff, generatePublicationBtn, material/ref button states, ZIP export guard, and chat.progress fan-out', async () => {
  // Part A: chat.js unit assertions
  let matGate = null, refGate = null, pubStartIds = [], pubEndIds = [];
  await withChatHarness({
    onFetch: async (method, url) => {
      if (method === 'PUT' && url.endsWith('/materials')) { if (matGate) await matGate.promise; return jsonResp({ materials: '材料' }); }
      if (method === 'POST' && url.endsWith('/references')) { if (refGate) await refGate.promise; return jsonResp({ id: 'ref1' }); }
      return jsonResp({ ok: true });
    },
    getPublicationRequirements: () => '保持克制语气',
    onPublicationStart: (wid) => { pubStartIds.push(wid); },
    onPublicationEnd: (wid) => { pubEndIds.push(wid); },
  }, async ({ chat, els, calls }) => {
    // Hidden without storyboard, shown with storyboard
    chat.render({ work: { id: 'w1', title: '测试', materials: '', composer_draft: '' }, storyboard: null, messages: [], active_jobs: [], pending_interactions: [] });
    assert.equal(els.generatePublicationBtn.hidden, true);

    chat.render({ work: { id: 'w1', title: '测试', materials: '', composer_draft: '' }, storyboard: { revision: 1 }, messages: [], active_jobs: [], pending_interactions: [] });
    assert.equal(els.generatePublicationBtn.hidden, false);
    assert.equal(els.generatePublicationBtn.disabled, false);

    // startPublicationDiscussion mounts #composerPubHint without touching composerEl.value and focuses composer
    chat.startPublicationDiscussion({ mode: 'discuss' });
    assert.equal(els.composerInput.value, '');
    assert.equal(els.composerPubHint.hidden, false);
    assert.ok(els.composerPubHint.textContent.includes('正在讨论发布方向'));
    assert.equal(globalThis.document.activeElement, els.composerInput);

    els.composerInput.value = '我已写好自己的观点';
    chat.startPublicationDiscussion({ mode: 'discuss' });
    assert.equal(els.composerInput.value, '我已写好自己的观点');
    assert.equal(globalThis.document.activeElement, els.composerInput);

    // Clicking generatePublicationBtn sends POST /publication/generate with record_in_chat: true & clears composer immediately
    await els.generatePublicationBtn.trigger('click');
    assert.deepEqual(pubStartIds, ['w1']);
    assert.deepEqual(pubEndIds, ['w1']);
    assert.equal(els.composerInput.value, '');
    const genCall = calls.findLast((c) => c.method === 'POST' && c.url.endsWith('/publication/generate'));
    assert.deepEqual(genCall.body, { instruction: '我已写好自己的观点', record_in_chat: true, requirements: '保持克制语气' });

    // Saving materials & uploading ref show 保存中… / 上传中…
    matGate = deferred();
    els.materialsInput.value = '新材料';
    const matRun = els.saveMaterialsBtn.trigger('click');
    await Promise.resolve();
    assert.equal(els.saveMaterialsBtn.textContent, '保存中…');
    matGate.resolve();
    await matRun;
    assert.equal(els.saveMaterialsBtn.textContent, '保存参考材料');

    refGate = deferred();
    els.workRefFile.files = [{ name: 'hero.png' }];
    const refRun = els.uploadWorkRefBtn.trigger('click');
    await new Promise((r) => setTimeout(r, 5));
    assert.equal(els.uploadWorkRefBtn.textContent, '上传中…');
    refGate.resolve();
    await refRun;
    assert.equal(els.uploadWorkRefBtn.textContent, '上传参考图');
  });

  // Part B: app.js integration for chat.progress fan-out + ZIP export guard
  class AppEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.scrollTop = 0;
      this.scrollHeight = 100;
    }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    get firstElementChild() { return this.children[0] || null; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new AppEl(3, n) : n); }
    prepend(n) { n.parentNode = this; this.childNodes.unshift(n); }
    appendChild(child) {
      if (child.nodeType === 11) { while (child.childNodes.length) this.appendChild(child.childNodes.shift()); return child; }
      child.parentNode = this; this.childNodes.push(child); return child;
    }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; } return child; }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    replaceWith(node) { const i = this.parentNode?.childNodes.indexOf(this) ?? -1; if (i !== -1) { node.parentNode = this.parentNode; this.parentNode.childNodes[i] = node; this.parentNode = null; } }
    contains(t) { return t === this || this.childNodes.some((c) => c === t || (c.nodeType === 1 && c.contains(t))); }
    querySelector() { return null; }
    querySelectorAll() { return []; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    removeAttribute(k) { delete this.attrs[k]; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, preventDefault() {}, stopPropagation() {}, ...ev }); }
    showModal() { this.open = true; }
    close() { this.open = false; }
    focus() { doc.activeElement = this; }
    setSelectionRange(s, e) { this.selectionStart = s; this.selectionEnd = e; }
    click() {}
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new AppEl(3, String(v))]; }
  }

  const byId = new Map();
  const getEl = (id) => {
    if (!byId.has(id)) byId.set(id, new AppEl(1, id.endsWith('Btn') ? 'button' : 'div'));
    return byId.get(id);
  };
  getEl('workRefMode').value = 'appearance';
  const doc = {
    body: new AppEl(1, 'body'), activeElement: null, getElementById: getEl, addEventListener() {},
    createDocumentFragment: () => new AppEl(11, '#fragment'),
    createElement: (tag) => new AppEl(1, tag), createTextNode: (t) => new AppEl(3, t),
  };

  const sseQueue = [];
  let sseWaiter = null, sseClosed = false;
  const pushSse = (event, data) => {
    const chunk = new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
    if (sseWaiter) { const w = sseWaiter; sseWaiter = null; w.resolve({ value: chunk, done: false }); }
    else sseQueue.push(chunk);
  };
  const closeSse = () => {
    sseClosed = true;
    if (sseWaiter) { const w = sseWaiter; sseWaiter = null; const e = new Error('aborted'); e.name = 'AbortError'; w.reject(e); }
  };

  let pubGate = null, zipGate = null, zipCount = 0;
  const spec = {
    title: '集成联动', subtitle: '', footer: '', core_question: '', art_direction: '',
    title_display: 'first_page', subtitle_display: 'page_override', characters: [],
    pages: [{ page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '演示', panels: [{ scene: '场景', shot_focus: '', dialogue: [], screen_text: '', interface_label: '', diagram: {} }] }],
  };
  const prev = {
    document: globalThis.document, window: globalThis.window, location: globalThis.location,
    history: globalThis.history, sessionStorage: globalThis.sessionStorage, fetch: globalThis.fetch,
    createObjectURL: URL.createObjectURL, revokeObjectURL: URL.revokeObjectURL,
  };
  const store = new Map();
  globalThis.document = doc;
  globalThis.window = { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280, innerHeight: 800 };
  globalThis.location = { hash: '', pathname: '/', search: '' };
  globalThis.history = { replaceState() {} };
  globalThis.sessionStorage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) };
  URL.createObjectURL = () => 'blob:zip';
  URL.revokeObjectURL = () => {};
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    if (url === '/api/events') {
      if (sseClosed) { const e = new Error('aborted'); e.name = 'AbortError'; throw e; }
      return {
        ok: true, status: 200, headers: { get: () => 'text/event-stream' },
        body: { getReader: () => ({ read: () => (sseQueue.length ? Promise.resolve({ value: sseQueue.shift(), done: false }) : new Promise((resolve, reject) => { sseWaiter = { resolve, reject }; })) }) },
      };
    }
    if (url === '/api/connection') return jsonResp({ ready: true, models: [{ id: 'gpt-5', name: 'GPT-5' }] });
    if (url === '/api/settings') return jsonResp({ revision: 1, model: 'gpt-5', reasoning_effort: 'high' });
    if (url === '/api/library') return jsonResp({ projects: [], standalone_works: [{ id: 'w1', title: '集成联动', project_id: null }], trash_count: 0 });
    if (url === '/api/works/w1') {
      return jsonResp({
        work: { id: 'w1', title: '集成联动', materials: '', composer_draft: '' },
        project: null, messages: [], storyboard: { revision: 1, spec, stale_pages: [] },
        pages: [{ page_key: 'p1', display_mark: '1/1', role: 'main', has_current_candidate: true, stale: false, adopted_candidate_id: 'c1', candidates: [{ id: 'c1', text_check: { decision: 'pass', issues: [] } }] }],
        references: [{ id: 'r1' }], publication: { requirements: '', stale: false, titles: [], bodies: [], hashtags: [], selected: {} },
        active_jobs: [], pending_interactions: [], export_fingerprint: 'fp-1',
      });
    }
    if (method === 'POST' && url.endsWith('/publication/generate')) {
      if (pubGate) await pubGate.promise;
      return jsonResp({ requirements: '', stale: false, titles: [{ id: 't1', angle: '切入A', text: '标A' }], bodies: [{ id: 'b1', angle: '切入A', text: '正A' }], hashtags: [], selected: {} });
    }
    if (url.includes('/export')) {
      zipCount += 1;
      if (zipGate) await zipGate.promise;
      return { ok: true, status: 200, headers: { get: () => 'application/zip' }, blob: async () => ({}) };
    }
    return jsonResp({ ok: true });
  };

  try {
    await import(buildModuleDataUrl('app.js', new Map(), `app-s2-${Date.now()}`));
    await new Promise((r) => setTimeout(r, 30));

    // 1. Clicking #generatePublicationBtn switches to publication tab, shows optimistic bubble & drives BOTH #chatActivityBar and #panePublication via SSE chat.progress
    pubGate = deferred();
    getEl('composerInput').value = '把核心反差写透一点';
    const pubClick = getEl('generatePublicationBtn').trigger('click');
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(getEl('composerInput').value, '');
    assert.ok(getEl('messages').textContent.includes('把核心反差写透一点'));
    assert.equal(getEl('tabPublication').getAttribute('aria-selected'), 'true');
    assert.equal(getEl('panePublication').hidden, false);
    assert.equal(getEl('chatActivityBar').hidden, false);
    pushSse('chat.progress', { work_id: 'w1', kind: 'publication', message: 'SSE 推送发布进度' });
    await new Promise((r) => setTimeout(r, 20));
    assert.ok(getEl('chatActivityBar').textContent.includes('SSE 推送发布进度'));
    assert.ok(getEl('panePublication').textContent.includes('SSE 推送发布进度'));
    pubGate.resolve();
    await pubClick;
    assert.equal(getEl('chatActivityBar').hidden, true);

    // 2. #downloadZip disables & shows 导出中… while exporting, blocks double-click, restores & notifies on finish
    zipGate = deferred();
    const zipBtn = getEl('downloadZip');
    const dl1 = zipBtn.trigger('click');
    await Promise.resolve();
    assert.equal(zipBtn.disabled, true);
    assert.equal(zipBtn.textContent, '导出中…');
    await zipBtn.trigger('click');
    assert.equal(zipCount, 1, 'double-click on downloadZip must be ignored while exporting');
    zipGate.resolve();
    await dl1;
    assert.equal(zipBtn.disabled, false);
    assert.equal(zipBtn.textContent, '下载成品 ZIP');
    assert.ok(getEl('notice').textContent.includes('成品 ZIP 已开始下载。'));
    await findElements(getEl('notice'), 'button').find((b) => b.textContent === '关闭')?.trigger('click');
  } finally {
    closeSse();
    await new Promise((r) => setTimeout(r, 10));
    globalThis.document = prev.document;
    globalThis.window = prev.window;
    globalThis.location = prev.location;
    globalThis.history = prev.history;
    globalThis.sessionStorage = prev.sessionStorage;
    globalThis.fetch = prev.fetch;
    URL.createObjectURL = prev.createObjectURL;
    URL.revokeObjectURL = prev.revokeObjectURL;
  }
});

test('storyboard.js layered drawers default collapsed, sync dynamic summaries, hide page_label on main pages, remember open state, and auto-open new pages', async () => {
  let removeCount = 0;
  class SbEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.scrollTop = 0;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new SbEl(3, n) : n); }
    appendChild(child) { this.childNodes.push(child); return child; }
    removeChild(child) {
      const i = this.childNodes.indexOf(child);
      if (i !== -1) { this.childNodes.splice(i, 1); removeCount += 1; }
      return child;
    }
    querySelector(sel) {
      const m = sel.match(/^\[data-([a-z-]+)\]$/);
      if (!m) return null;
      const key = m[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      return findElements(this).find((n) => Object.prototype.hasOwnProperty.call(n.dataset, key)) || null;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SbEl(3, String(v))]; }
  }

  const paneSb = new SbEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  let savedRev = 1;
  globalThis.document = {
    getElementById: (id) => (id === 'paneStoryboard' ? paneSb : null),
    createElement: (tag) => new SbEl(1, tag),
    createTextNode: (text) => new SbEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    if (opts.method === 'PUT' && url.endsWith('/storyboard')) {
      savedRev += 1;
      const body = JSON.parse(opts.body);
      return jsonResp({ revision: savedRev, spec: body.spec, stale_pages: [] });
    }
    return jsonResp({ ok: true });
  };

  const makeSpec = (title = '分层展开测试') => ({
    title, subtitle: '整篇副标题', footer: '', core_question: '核心问题', art_direction: '手绘风格',
    title_display: 'first_page', subtitle_display: 'page_override', characters: [],
    pages: [
      {
        page_key: 'p1', role: 'main', subtitle: '第一页副题', page_label: '', purpose: '引出主题',
        panels: [
          { scene: '场景一', shot_focus: '中景', dialogue: [{ speaker: '甲', text: '第一句' }, { speaker: '乙', text: '第二句' }], screen_text: 'SELECT 1', interface_label: '终端', diagram: {} },
          { scene: '场景二', shot_focus: '近景', dialogue: [], screen_text: '', interface_label: '', diagram: {} },
        ],
      },
      {
        page_key: 'app1', role: 'appendix', subtitle: '总结页', page_label: '要点附页', purpose: '总结要点',
        panels: [{ scene: '白板总结', shot_focus: '全景', dialogue: [{ speaker: '甲', text: '记住三点' }], screen_text: '', interface_label: '', diagram: {} }],
      },
    ],
  });

  const getHeaderDrawer = () => findElements(paneSb, 'details').find((d) => d.dataset.headerSettings === '1');
  const getPanelsDrawer = (pk) => findElements(paneSb, 'details').find((d) => d.dataset.panelsDrawer === pk);
  const getToggleAllBtn = () => findElements(paneSb, 'button').find((b) => b.dataset.togglePanelsAll === '1');
  const getCard = (pk) => findElements(paneSb, 'article').find((a) => a.dataset.pageKey === pk);
  const summaryOf = (d) => findElements(d, 'summary')[0];

  try {
    const { createStoryboard } = await loadJsModule('storyboard.js');
    const sb = createStoryboard({ onNotify: () => {}, onRefreshWork: async () => {}, onSwitchTab: () => {} });
    const w1 = { work: { id: 'w1', title: '分层展开测试' }, storyboard: { revision: 1, stale_pages: [], spec: makeSpec() }, pages: [] };
    sb.render(w1);

    // 1. Default collapsed: header settings + all page panel drawers; summaries & panel count pills accurate
    const hdr = getHeaderDrawer();
    assert.equal(hdr.open, false);
    assert.equal(summaryOf(hdr).textContent, '页眉显示与页脚设置（主标题：仅第 1 页 · 副标题：每页本页，点击展开）');
    assert.equal(getPanelsDrawer('p1').open, false);
    assert.equal(getPanelsDrawer('app1').open, false);
    assert.equal(getToggleAllBtn().textContent, '展开全部分格');
    assert.equal(summaryOf(getPanelsDrawer('p1')).textContent, '分格与文案详情（共 2 格 · 2 句对白 · 含屏幕字，点击展开编辑）');
    assert.equal(summaryOf(getPanelsDrawer('app1')).textContent, '分格与文案详情（共 1 格 · 1 句对白，点击展开编辑）');
    assert.ok(getCard('p1').textContent.includes('2 格'));
    assert.ok(getCard('app1').textContent.includes('1 格'));

    // 2. Main page hides page_label; appendix shows page_label; toggling role updates immediately
    assert.equal(findElements(getCard('p1'), 'label').some((l) => l.textContent.includes('页码标签')), false);
    assert.equal(findElements(getCard('app1'), 'label').some((l) => l.textContent.includes('页码标签')), true);

    // 3. Editing header settings updates summary in place without rebuilding DOM
    const beforeHdrEdit = removeCount;
    const titleSel = findElements(hdr, 'select').find((s) => s.getAttribute('aria-label') === '主标题显示');
    const subSel = findElements(hdr, 'select').find((s) => s.getAttribute('aria-label') === '副标题显示');
    const footerIn = findElements(hdr, 'input').find((i) => i.getAttribute('aria-label') === '页脚');
    titleSel.value = 'none';
    await titleSel.trigger('change');
    subSel.value = 'first_both';
    await subSel.trigger('change');
    footerIn.value = '知识专栏';
    await footerIn.trigger('input');
    assert.equal(removeCount, beforeHdrEdit, 'updating header settings summary must happen in place');
    assert.equal(summaryOf(hdr).textContent, '页眉显示与页脚设置（主标题：不印 · 副标题：首页双副标题 · 页脚：知识专栏，点击展开）');

    // Open header settings drawer -> remembered across edits & save
    hdr.open = true;
    await hdr.trigger('toggle');

    // 4. Single-page toggle updates openPages and syncs top button in place without DOM rebuild
    const beforeToggle = removeCount;
    const p1Drawer = getPanelsDrawer('p1');
    p1Drawer.open = true;
    await p1Drawer.trigger('toggle');
    assert.equal(removeCount, beforeToggle, 'single drawer toggle must not rebuild DOM');
    assert.equal(getToggleAllBtn().textContent, '展开全部分格');

    // 4b. Editing dialogue & screen_text updates panelsSummary in place with zero DOM rebuild
    const beforePanelEdit = removeCount;
    const p1Spk1 = findElements(p1Drawer, 'input').find((i) => i.getAttribute('aria-label') === '第1格说话人1');
    const p1Dlg1 = findElements(p1Drawer, 'input').find((i) => i.getAttribute('aria-label') === '第1格对白1');
    const p1Screen1 = findElements(p1Drawer, 'textarea').find((t) => t.className.split(/\s+/).includes('mono'));
    p1Spk1.value = '';
    await p1Spk1.trigger('input');
    p1Dlg1.value = '';
    await p1Dlg1.trigger('input');
    p1Screen1.value = '';
    await p1Screen1.trigger('input');
    assert.equal(removeCount, beforePanelEdit, 'editing dialogue/screen_text must update panelsSummary in place');
    assert.equal(summaryOf(p1Drawer).textContent, '分格与文案详情（共 2 格 · 1 句对白，点击展开编辑）');
    p1Screen1.value = 'SELECT 2';
    await p1Screen1.trigger('input');
    assert.equal(removeCount, beforePanelEdit);
    assert.equal(summaryOf(p1Drawer).textContent, '分格与文案详情（共 2 格 · 1 句对白 · 含屏幕字，点击展开编辑）');

    const app1Drawer = getPanelsDrawer('app1');
    app1Drawer.open = true;
    await app1Drawer.trigger('toggle');
    assert.equal(removeCount, beforeToggle);
    assert.equal(getToggleAllBtn().textContent, '收起全部分格');

    // Collapse app1, keep p1 open -> switching p1 role to appendix shows page_label and preserves p1 open + header open + scrollTop
    app1Drawer.open = false;
    await app1Drawer.trigger('toggle');
    assert.equal(getToggleAllBtn().textContent, '展开全部分格');
    paneSb.scrollTop = 480;
    const p1RoleSel = findElements(getCard('p1'), 'select').find((s) => s.getAttribute('aria-label') === '第 1 页类型');
    p1RoleSel.value = 'appendix';
    await p1RoleSel.trigger('change');
    assert.equal(findElements(getCard('p1'), 'label').some((l) => l.textContent.includes('页码标签')), true);
    assert.equal(getPanelsDrawer('p1').open, true);
    assert.equal(getPanelsDrawer('app1').open, false);
    assert.equal(getHeaderDrawer().open, true);
    assert.equal(paneSb.scrollTop, 480);

    // 5. Save & same-work SSE refresh preserve open state and scrollTop
    await findElements(paneSb, 'button').find((b) => b.dataset.saveBtn === '1').trigger('click');
    assert.equal(getPanelsDrawer('p1').open, true);
    assert.equal(getPanelsDrawer('app1').open, false);
    assert.equal(getHeaderDrawer().open, true);
    assert.equal(paneSb.scrollTop, 480);

    sb.render({ ...w1, storyboard: { revision: savedRev, stale_pages: [], spec: makeSpec('同作品刷新') } }, { force: true });
    assert.equal(getPanelsDrawer('p1').open, true);
    assert.equal(getPanelsDrawer('app1').open, false);
    assert.equal(getHeaderDrawer().open, true);
    assert.equal(paneSb.scrollTop, 480);

    // 6. Top toggle-all button expands all & collapses all
    await getToggleAllBtn().trigger('click');
    assert.equal(getPanelsDrawer('p1').open, true);
    assert.equal(getPanelsDrawer('app1').open, true);
    assert.equal(getToggleAllBtn().textContent, '收起全部分格');

    await getToggleAllBtn().trigger('click');
    assert.equal(getPanelsDrawer('p1').open, false);
    assert.equal(getPanelsDrawer('app1').open, false);
    assert.equal(getToggleAllBtn().textContent, '展开全部分格');

    // 7. "+ 添加页面" auto-opens the new page; "删页" cleans up openPages; "放弃修改" prunes unsaved page key & preserves saved open page
    await findElements(paneSb, 'button').find((b) => b.textContent === '+ 添加页面').trigger('click');
    assert.equal(getPanelsDrawer('p1').open, false);
    assert.equal(getPanelsDrawer('app1').open, false);
    assert.equal(getPanelsDrawer('p2').open, true, 'newly added page must auto-open');
    await findElements(getCard('p2'), 'button').find((b) => b.textContent === '删页').trigger('click');
    assert.equal(getPanelsDrawer('p2'), undefined);

    const p1ForDiscard = getPanelsDrawer('p1');
    p1ForDiscard.open = true;
    await p1ForDiscard.trigger('toggle');
    await findElements(paneSb, 'button').find((b) => b.textContent === '+ 添加页面').trigger('click');
    assert.equal(getPanelsDrawer('p1').open, true);
    assert.equal(getPanelsDrawer('p2').open, true);
    await findElements(paneSb, 'button').find((b) => b.dataset.discardBtn === '1').trigger('click');
    assert.equal(getPanelsDrawer('p2'), undefined, 'discard must drop unsaved page');
    assert.equal(getPanelsDrawer('p1').open, true, 'discard must preserve open state of saved page');
    assert.equal(getPanelsDrawer('app1').open, false);
    assert.equal(getToggleAllBtn().textContent, '展开全部分格');

    // 8. Switching work resets openPages and headerSettingsOpen
    sb.render({ work: { id: 'w2', title: '另一篇作品' }, storyboard: { revision: 1, stale_pages: [], spec: makeSpec('另一篇作品') }, pages: [] });
    assert.equal(getHeaderDrawer().open, false);
    assert.equal(getPanelsDrawer('p1').open, false);
    assert.equal(getPanelsDrawer('app1').open, false);
    assert.equal(paneSb.scrollTop, 0);

    // 9. "+ 手动新建分镜" auto-opens p1 and keeps header settings collapsed
    sb.render({ work: { id: 'w3', title: '空白作品' }, storyboard: null, pages: [] });
    await findElements(paneSb, 'button').find((b) => b.textContent === '+ 手动新建分镜').trigger('click');
    assert.equal(getHeaderDrawer().open, false);
    assert.equal(getPanelsDrawer('p1').open, true, 'manual blank storyboard must auto-open p1');
    assert.equal(getToggleAllBtn().textContent, '收起全部分格');
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('chat.js publication co-creation hint, mutual exclusion, refine discuss, left-side generate recovery, and per-work busy isolation', async () => {
  let failNextMsg = false, failNextGen = false, genGate = null, draftGate = null;
  let activePubWorkId = 'w1';
  const reqByWork = { w1: '突出工程原理，语气克制', w2: '作品二完全不同的要求' };
  const started = [], ended = [];
  await withChatHarness({
    onFetch: async (method, url) => {
      if (method === 'PUT' && url.endsWith('/draft')) {
        if (draftGate) await draftGate.promise;
        return jsonResp({ ok: true });
      }
      if (method === 'POST' && url.endsWith('/messages')) {
        if (failNextMsg) { failNextMsg = false; return jsonResp({ error: '讨论发送失败' }, 500); }
        return jsonResp({ ok: true });
      }
      if (method === 'POST' && url.endsWith('/publication/generate')) {
        if (genGate) await genGate.promise;
        if (failNextGen) { failNextGen = false; return jsonResp({ error: '文案整理失败' }, 500); }
        return jsonResp({ ok: true });
      }
      return jsonResp({ ok: true });
    },
    getPublicationRequirements: (wid) => (!wid || wid === activePubWorkId ? reqByWork[activePubWorkId] : undefined),
    onPublicationStart: (wid) => started.push(wid),
    onPublicationEnd: (wid) => ended.push(wid),
  }, async ({ chat, els, calls, notices, byClass }) => {
    const w1Detail = {
      work: { id: 'w1', title: '作品一', materials: '', composer_draft: '' },
      storyboard: { revision: 1 },
      messages: [
        { role: 'user', content: '历史打磨消息', meta: { publication_focus: { mode: 'refine', label: '标题 #2', text: '这是一段超过二十八个字符用于验证前端截断省略号逻辑的长发布候选文案内容' } } },
        { role: 'user', content: '历史方向讨论', meta: { publication_focus: { mode: 'discuss' } } },
      ],
      active_jobs: [], pending_interactions: [],
    };
    const w2Detail = {
      work: { id: 'w2', title: '作品二', materials: '', composer_draft: '' },
      storyboard: { revision: 1 }, messages: [], active_jobs: [], pending_interactions: [],
    };
    chat.render(w1Detail);

    // 1. History messages render publication_focus tags (with 28-char truncation on refine + discuss label)
    const histTags = byClass(els.messages, 'msg-attachment').map((n) => n.textContent);
    assert.equal(histTags[0], '打磨 标题 #2：「这是一段超过二十八个字符用于验证前端截断省略号逻辑的长发…」');
    assert.equal(histTags[1], '讨论发布方向');

    // 2. Mutual exclusion between candidate attachment and publication hint; close button restores placeholder
    chat.attachCandidate({ pageKey: 'p1', candidateId: 'c1', displayMark: '1/2', versionLabel: '版本 1' });
    assert.equal(els.composerAttachment.hidden, false);
    const defaultPh = els.composerInput.placeholder;
    chat.startPublicationDiscussion({ mode: 'discuss' });
    assert.equal(els.composerAttachment.hidden, true, 'publication discussion must clear candidate attachment');
    assert.equal(els.composerPubHint.hidden, false);
    assert.equal(els.composerInput.value, '', 'startPublicationDiscussion must never overwrite composerInput');
    assert.notEqual(els.composerInput.placeholder, defaultPh);
    assert.equal(els.sendDiscussBtn.disabled, true, 'discuss mode with empty input keeps sendDiscussBtn disabled');

    // Attaching candidate clears pub hint & restores placeholder
    chat.attachCandidate({ pageKey: 'p1', candidateId: 'c1', displayMark: '1/2', versionLabel: '版本 1' });
    assert.equal(els.composerPubHint.hidden, true);
    assert.equal(els.composerInput.placeholder, defaultPh);

    // Refine mode mounts hint, enables empty-input send, and close button clears it
    const refineCtx = { mode: 'refine', part: 'titles', option_id: 't1', label: '标题 #1', angle: '反常识机制', text: '索引到底省了什么时间？' };
    chat.startPublicationDiscussion(refineCtx);
    assert.equal(els.composerAttachment.hidden, true);
    assert.equal(els.composerPubHint.hidden, false);
    assert.ok(els.composerPubHint.textContent.includes('正在打磨 标题 #1：「索引到底省了什么时间？」'));
    assert.equal(els.sendDiscussBtn.disabled, false, 'refine mode allows sending discussion directly');

    await findElements(els.composerPubHint, 'button').find((b) => b.textContent === '关闭').trigger('click');
    assert.equal(els.composerPubHint.hidden, true);
    assert.equal(els.composerInput.placeholder, defaultPh);
    assert.equal(els.sendDiscussBtn.disabled, true);

    // 3. Refine discussion: failure restores pubContext & input; retry sends publication_context & optimistic bubble tag
    chat.startPublicationDiscussion(refineCtx);
    els.composerInput.value = '再尖锐一点';
    failNextMsg = true;
    await els.sendDiscussBtn.trigger('click');
    assert.equal(els.composerInput.value, '再尖锐一点');
    assert.equal(els.composerPubHint.hidden, false, 'failed discuss must restore pubContext hint');
    assert.ok(notices.at(-1).msg.includes('输入已保留'));

    els.composerInput.value = '';
    await els.sendDiscussBtn.trigger('click');
    const msgCall = calls.findLast((c) => c.method === 'POST' && c.url.endsWith('/messages'));
    assert.equal(msgCall.body.text, '请帮我打磨这条发布文案，聊聊更好的切入角度和改写方向。');
    assert.deepEqual(msgCall.body.publication_context, refineCtx);
    assert.equal(els.composerPubHint.hidden, true);

    // 4. Left-side generatePublicationBtn with refine focus: failure restores input + pubContext; success clears composer/draft, sends focus_option + record_in_chat + requirements, and isolates busy state by workId
    chat.startPublicationDiscussion(refineCtx);
    els.composerInput.value = '保留这条钩子，正文补一个真实排障场景';
    failNextGen = true;
    await els.generatePublicationBtn.trigger('click');
    assert.equal(els.composerInput.value, '保留这条钩子，正文补一个真实排障场景');
    assert.equal(els.composerPubHint.hidden, false, 'failed publication generate must restore pubContext');
    assert.ok(notices.at(-1).msg.includes('文案整理失败（输入已保留）'));

    genGate = deferred();
    const genRun = els.generatePublicationBtn.trigger('click');
    try {
      await Promise.resolve();
      assert.equal(els.composerInput.value, '', 'composer must clear immediately on generate click');
      assert.equal(els.generatePublicationBtn.textContent, '整理中…');
      assert.equal(els.generatePublicationBtn.disabled, true);
      assert.equal(els.chatActivityBar.hidden, false);
      assert.ok(els.chatActivityBar.textContent.includes('正在整理发布文案'));
      assert.ok(els.messages.textContent.includes('保留这条钩子，正文补一个真实排障场景'));
      assert.ok(byClass(els.messages, 'msg-attachment').some((n) => n.textContent.includes('打磨 标题 #1')));
      assert.equal(started.at(-1), 'w1');

      // Switching to w2 while w1 is generating MUST NOT lock w2 buttons!
      activePubWorkId = 'w2';
      chat.render(w2Detail);
      assert.equal(els.generatePublicationBtn.textContent, '整理发布文案');
      assert.equal(els.generatePublicationBtn.disabled, false, 'switching to w2 during w1 left-side generate must not lock w2');
      assert.equal(els.composerPubHint.hidden, true);
      assert.equal(els.chatActivityBar.hidden, true);

      // Switch back to w1 -> restores #chatActivityBar, shows 整理中… and locked until resolved
      activePubWorkId = 'w1';
      chat.render(w1Detail);
      assert.equal(els.generatePublicationBtn.textContent, '整理中…');
      assert.equal(els.generatePublicationBtn.disabled, true);
      assert.equal(els.chatActivityBar.hidden, false);
      assert.ok(els.chatActivityBar.textContent.includes('正在整理发布文案'));
    } finally {
      genGate.resolve();
      await genRun;
    }
    assert.equal(ended.at(-1), 'w1');
    assert.equal(els.generatePublicationBtn.textContent, '整理发布文案');
    assert.equal(els.generatePublicationBtn.disabled, false);
    const pubGenCall = calls.findLast((c) => c.method === 'POST' && c.url.endsWith('/publication/generate'));
    assert.deepEqual(pubGenCall.body, {
      instruction: '保留这条钩子，正文补一个真实排障场景',
      record_in_chat: true,
      requirements: '突出工程原理，语气克制',
      focus_option: refineCtx,
    });
    assert.ok(calls.some((c) => c.method === 'PUT' && c.url === '/api/works/w1/draft' && c.body.text === ''));

    // 4b. Switching w1 -> w2 while PUT /draft is pending must keep w1's captured requirements (never leak w2's requirements)
    activePubWorkId = 'w1';
    chat.render(w1Detail);
    els.composerInput.value = '在途切作品防串味测试';
    draftGate = deferred();
    const raceRun = els.generatePublicationBtn.trigger('click');
    try {
      await Promise.resolve();
      activePubWorkId = 'w2';
      chat.render(w2Detail);
      assert.equal(els.generatePublicationBtn.disabled, false);
    } finally {
      draftGate.resolve();
      draftGate = null;
      await raceRun;
    }
    const raceGenCall = calls.findLast((c) => c.method === 'POST' && c.url === '/api/works/w1/publication/generate');
    assert.equal(raceGenCall.body.requirements, '突出工程原理，语气克制', 'w1 generate must keep w1 requirements captured before await PUT /draft');
    assert.notEqual(raceGenCall.body.requirements, '作品二完全不同的要求');
    activePubWorkId = 'w1';
    chat.render(w1Detail);

    // 5. Right-side external busy mutex (setExternalPubBusy) locks only target workId, never sibling work
    chat.setExternalPubBusy('w1', true);
    assert.equal(els.generatePublicationBtn.disabled, true);
    chat.render(w2Detail);
    assert.equal(els.generatePublicationBtn.disabled, false, 'external busy on w1 must not lock w2');
    chat.render(w1Detail);
    assert.equal(els.generatePublicationBtn.disabled, true);
    chat.setExternalPubBusy('w1', false);
    assert.equal(els.generatePublicationBtn.disabled, false);
  });
});

test('chat.js sticky auto-follow follows at bottom, yields on scroll/wheel up, survives same-work refresh, ignores bounce/async scroll, and resumes on bottom/send/switch', async () => {
  const prevRaf = globalThis.requestAnimationFrame;
  const prevCancelRaf = globalThis.cancelAnimationFrame;
  let rafSeq = 0;
  const rafQueue = new Map();
  globalThis.requestAnimationFrame = (fn) => { const id = ++rafSeq; rafQueue.set(id, fn); return id; };
  globalThis.cancelAnimationFrame = (id) => { rafQueue.delete(id); };
  const flushRaf = () => {
    const entries = [...rafQueue.entries()];
    rafQueue.clear();
    for (const [, fn] of entries) fn();
  };

  try {
    let latestMessages = [];
    await withChatHarness({
      onFetch: async (method, url) => {
        if (method === 'POST' && url.endsWith('/messages')) return jsonResp({ ok: true });
        if (method === 'POST' && url.endsWith('/publication/generate')) return jsonResp({ ok: true });
        return jsonResp({ ok: true });
      },
      onRefreshWork: async (chat) => {
        chat.render({
          work: { id: 'w1', title: '滚动测试', materials: '', composer_draft: '' },
          storyboard: { revision: 1 },
          messages: latestMessages,
          active_jobs: [],
          pending_interactions: [],
        });
      },
    }, async ({ chat, els }) => {
      // Install realistic scroll geometry + clamping on #messages
      const clientHeight = 300;
      let scrollTopVal = 0;
      let extraHeight = 0;
      const calcScrollHeight = () => (
        els.messages.childNodes.length === 0
          ? clientHeight
          : Math.max(clientHeight, els.messages.childNodes.length * 90 + els.messages.textContent.length * 4 + extraHeight)
      );
      const maxScroll = () => Math.max(0, calcScrollHeight() - clientHeight);
      Object.defineProperties(els.messages, {
        clientHeight: { get: () => clientHeight, configurable: true },
        scrollHeight: { get: () => calcScrollHeight(), configurable: true },
        scrollTop: {
          get: () => scrollTopVal,
          set: (v) => { scrollTopVal = Math.max(0, Math.min(Number(v) || 0, maxScroll())); },
          configurable: true,
        },
      });
      const origRemoveChild = els.messages.removeChild.bind(els.messages);
      els.messages.removeChild = (child) => {
        const res = origRemoveChild(child);
        scrollTopVal = Math.min(scrollTopVal, maxScroll());
        return res;
      };
      const userScrollTo = async (top) => {
        els.messages.scrollTop = top;
        await els.messages.trigger('scroll');
      };

      const longSeedMessages = Array.from({ length: 6 }, (_, i) => ({
        role: i % 2 === 0 ? 'user' : 'assistant',
        content: `第 ${i + 1} 条历史消息：${'用于撑开滚动区域的较长对话内容。'.repeat(3)}`,
      }));
      latestMessages = longSeedMessages.slice();
      const mkDetail = (id, messages) => ({
        work: { id, title: `作品 ${id}`, materials: '', composer_draft: '' },
        storyboard: { revision: 1 },
        messages,
        active_jobs: [],
        pending_interactions: [],
      });

      // 1. Initial render & bottom streaming auto-follow
      chat.render(mkDetail('w1', longSeedMessages));
      assert.ok(maxScroll() > 500, 'seed conversation should overflow #messages');
      assert.equal(els.messages.scrollTop, maxScroll(), 'initial load must scroll to bottom');

      chat.appendDelta('w1', '第一段流式回复内容，正在逐步输出。\n\n');
      assert.equal(els.messages.scrollTop, maxScroll(), 'first delta creating stream node must stay at bottom');
      flushRaf();
      const afterChunk1 = maxScroll();
      assert.equal(els.messages.scrollTop, afterChunk1);

      chat.appendDelta('w1', '第二段流式回复内容：'.repeat(8) + '\n\n');
      flushRaf();
      const afterChunk2 = maxScroll();
      assert.ok(afterChunk2 > afterChunk1);
      assert.equal(els.messages.scrollTop, afterChunk2, 'streaming at bottom must keep auto-following');

      // 5a. Bottom rubber-band bounce (gap <= 4) & programmatic async scroll (delta === 0) must NOT disable autoFollow
      await userScrollTo(maxScroll() - 3);
      chat.appendDelta('w1', '橡皮筋回弹后的流式增量内容。'.repeat(6) + '\n\n');
      flushRaf();
      assert.equal(els.messages.scrollTop, maxScroll(), 'small rubber-band gap <= 4 must not break autoFollow');

      // Simulate content growing before an already-queued async scroll event fires at unchanged scrollTop
      const pinnedTop = els.messages.scrollTop;
      extraHeight = 160;
      assert.ok(maxScroll() - els.messages.scrollTop > 32, 'gap is > threshold while scrollTop did not move');
      await els.messages.trigger('scroll');
      assert.equal(els.messages.scrollTop, pinnedTop);
      extraHeight = 0;
      chat.appendDelta('w1', '异步 scroll 事件后的流式增量。'.repeat(6) + '\n\n');
      flushRaf();
      assert.equal(els.messages.scrollTop, maxScroll(), 'async scroll with zero scrollTop delta must not break autoFollow');

      // 2a. User scrolls up via scroll event (even slight upward move with gap > 4) -> stops auto-follow
      const readTop1 = maxScroll() - 12;
      await userScrollTo(readTop1);
      chat.appendDelta('w1', '上滑阅读期间到达的增量一。'.repeat(10) + '\n\n');
      flushRaf();
      assert.equal(els.messages.scrollTop, readTop1, 'slight upward scroll (gap > 4) must detach autoFollow');
      chat.appendDelta('w1', '上滑阅读期间到达的增量二。'.repeat(10) + '\n\n');
      flushRaf();
      assert.equal(els.messages.scrollTop, readTop1, 'subsequent deltas must not yank user back to bottom');
      assert.ok(maxScroll() > readTop1 + 100);

      // 3. Same-work chat.render(detail) (simulating chat.done / background SSE refresh) keeps scrollTop
      latestMessages = [
        ...longSeedMessages,
        { role: 'assistant', content: '流式完成后落库的完整回复内容。'.repeat(30) },
      ];
      chat.clearStream();
      chat.render(mkDetail('w1', latestMessages));
      assert.equal(els.messages.scrollTop, readTop1, 'same-work render after stream done must keep user scrollTop');
      assert.notEqual(els.messages.scrollTop, 0);
      assert.notEqual(els.messages.scrollTop, maxScroll());

      // 4a. User scrolls back down into FOLLOW_THRESHOLD -> autoFollow resumes
      await userScrollTo(maxScroll() - 20);
      chat.appendDelta('w1', '滚回底部附近后的新流式段落。'.repeat(10) + '\n\n');
      flushRaf();
      assert.equal(els.messages.scrollTop, maxScroll(), 'scrolling back within threshold must resume autoFollow');

      // 2b. User nudges up via wheel (deltaY < 0) before rAF fires -> immediately detaches autoFollow
      const wheelPinnedTop = els.messages.scrollTop;
      await els.messages.trigger('wheel', { deltaY: -40 });
      chat.appendDelta('w1', '滚轮上滑后立即到达的新段落。'.repeat(10) + '\n\n');
      flushRaf();
      assert.equal(els.messages.scrollTop, wheelPinnedTop, 'wheel deltaY < 0 must detach before next rAF flush');
      assert.ok(maxScroll() > wheelPinnedTop + 80);

      // 4b. Wheel deltaY > 0 near bottom re-enables autoFollow even if scrollTop cannot advance further
      await userScrollTo(maxScroll() - 16); // still detached if moving up or already detached; ensure detached then nudge wheel down
      await els.messages.trigger('wheel', { deltaY: -10 }); // detach while within FOLLOW_THRESHOLD
      await els.messages.trigger('wheel', { deltaY: 20 }); // wheel down while gap <= FOLLOW_THRESHOLD -> re-enables
      chat.appendDelta('w1', '底部附近向下滚轮恢复跟随后的增量。'.repeat(10) + '\n\n');
      flushRaf();
      assert.equal(els.messages.scrollTop, maxScroll(), 'wheel deltaY > 0 within threshold must resume autoFollow');

      // 6a. User scrolled way up, then sends a new discussion message -> restores autoFollow and scrolls to bottom
      chat.clearStream();
      await userScrollTo(120);
      assert.equal(els.messages.scrollTop, 120);
      els.composerInput.value = '继续深入讲讲这部分';
      latestMessages = [...latestMessages, { role: 'user', content: '继续深入讲讲这部分' }];
      await els.sendDiscussBtn.trigger('click');
      assert.equal(els.messages.scrollTop, maxScroll(), 'sending a new message must restore autoFollow and scroll to bottom');
      chat.appendDelta('w1', '新提问后的流式回复。'.repeat(10) + '\n\n');
      flushRaf();
      assert.equal(els.messages.scrollTop, maxScroll(), 'streaming after user send must auto-follow');

      // 6b. User scrolled up on same work, then clicks generatePublicationBtn -> restores autoFollow and scrolls to bottom
      chat.clearStream();
      await userScrollTo(60);
      assert.equal(els.messages.scrollTop, 60);
      els.composerInput.value = '帮我整理一版发布文案';
      latestMessages = [...latestMessages, { role: 'user', content: '帮我整理一版发布文案' }];
      await els.generatePublicationBtn.trigger('click');
      assert.equal(els.messages.scrollTop, maxScroll(), 'handleGeneratePublication must restore autoFollow and scroll to bottom');

      // 6c. User scrolled up, then switches to another work -> resets autoFollow and scrolls new work to bottom
      chat.clearStream();
      await userScrollTo(80);
      assert.equal(els.messages.scrollTop, 80);
      const w2Messages = Array.from({ length: 6 }, (_, i) => ({
        role: i % 2 === 0 ? 'user' : 'assistant',
        content: `作品二第 ${i + 1} 条消息：${'用于撑开另一篇作品对话区的内容。'.repeat(3)}`,
      }));
      chat.render(mkDetail('w2', w2Messages));
      assert.equal(els.messages.scrollTop, maxScroll(), 'switching work must reset autoFollow and scroll to bottom');
      chat.appendDelta('w2', '作品二的流式增量内容。'.repeat(8) + '\n\n');
      flushRaf();
      assert.equal(els.messages.scrollTop, maxScroll(), 'streaming in newly switched work must auto-follow');
    });
  } finally {
    globalThis.requestAnimationFrame = prevRaf;
    globalThis.cancelAnimationFrame = prevCancelRaf;
  }
});

test('chat.js supports chat images via picker, paste, drag-drop, validation guards, image-only auto-create, lightbox preview, failure restore, and work-switch reset', async () => {
  const prevCreateObjUrl = URL.createObjectURL;
  const prevRevokeObjUrl = URL.revokeObjectURL;
  let blobSeq = 0;
  URL.createObjectURL = () => `blob:chat-img-${++blobSeq}`;
  URL.revokeObjectURL = () => {};

  try {
    let failNextMsg = false;
    const mkFile = (name, type, size = 1024, dataUrl = `data:${type || 'image/png'};base64,QUJD`) => ({ name, type, size, dataUrl });
    const waitAsync = () => new Promise((r) => setTimeout(r, 15));
    await withChatHarness({
      onFetch: async (method, url) => {
        if (method === 'GET' && url.includes('/chat-images/')) {
          return { ok: true, status: 200, headers: { get: () => 'image/png' }, blob: async () => new Blob(['png']) };
        }
        if (method === 'POST' && url.endsWith('/messages')) {
          if (failNextMsg) return jsonResp({ error: '发送讨论图片失败' }, 500);
          return jsonResp({ ok: true });
        }
        return jsonResp({ ok: true });
      },
    }, async ({ chat, els, calls, notices, byClass, lightboxOpens, counts }) => {
      // 1. Empty state: button disabled initially; clicking 发图片 triggers file input
      chat.render(null);
      assert.equal(els.sendDiscussBtn.disabled, true);
      assert.equal(els.composerImages.hidden, true);
      await els.attachChatImgBtn.trigger('click');
      assert.equal(els.chatImageFile.clickCount, 1);

      // 2. Picker adds valid PNG, rejects non-image & >8MB with plain Chinese notice
      els.chatImageFile.files = [
        mkFile('草图1.png', 'image/png', 2048, 'data:image/png;base64,SU1HMQ=='),
        mkFile('说明.txt', 'text/plain', 100),
        mkFile('超大图.png', 'image/png', 9_000_000),
      ];
      await els.chatImageFile.trigger('change');
      assert.equal(els.chatImageFile.value, '');
      assert.equal(els.composerImages.hidden, false);
      assert.equal(byClass(els.composerImages, 'composer-img-item').length, 1);
      assert.equal(els.sendDiscussBtn.disabled, false, 'image-only must enable sendDiscussBtn');
      assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('PNG、JPEG、WebP')));
      assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('8 MB')));

      // Click pending preview thumb -> opens lightbox with dataUrl
      await byClass(els.composerImages, 'composer-img-thumb')[0].trigger('click');
      assert.equal(lightboxOpens.at(-1).url, 'data:image/png;base64,SU1HMQ==');
      assert.equal(lightboxOpens.at(-1).title, '草图1.png');

      // 3. Paste: plain text does NOT call preventDefault; pasted image calls preventDefault & appends
      let plainPrevented = false;
      await els.composerInput.trigger('paste', {
        clipboardData: { items: [{ kind: 'string', type: 'text/plain' }], files: [] },
        preventDefault() { plainPrevented = true; },
      });
      assert.equal(plainPrevented, false);

      let imgPrevented = false;
      const pasteFile = mkFile('截图.png', 'image/png', 1024, 'data:image/png;base64,SU1HMg==');
      await els.composerInput.trigger('paste', {
        clipboardData: {
          items: [{ kind: 'file', type: 'image/png', getAsFile: () => pasteFile }],
          files: [pasteFile],
        },
        preventDefault() { imgPrevented = true; },
      });
      await waitAsync();
      assert.equal(imgPrevented, true);
      assert.equal(byClass(els.composerImages, 'composer-img-item').length, 2, 'paste must not duplicate items+files');

      // 4. Drag-and-drop: dragover adds .drag-over, drop clears it, adds up to 4 max, blocks 5th
      let dragOverPrevented = false;
      await els.composeBox.trigger('dragover', { dataTransfer: { types: ['Files'] }, preventDefault() { dragOverPrevented = true; } });
      assert.equal(dragOverPrevented, true);
      assert.ok(els.composeBox.className.includes('drag-over'));

      notices.length = 0;
      await els.composeBox.trigger('drop', {
        dataTransfer: {
          files: [
            mkFile('图3.jpg', 'image/jpeg', 1024, 'data:image/jpeg;base64,SU1HMw=='),
            mkFile('图4.webp', 'image/webp', 1024, 'data:image/webp;base64,SU1HNA=='),
            mkFile('图5.png', 'image/png', 1024, 'data:image/png;base64,SU1HNQ=='),
          ],
        },
        preventDefault() {},
      });
      await waitAsync();
      assert.ok(!els.composeBox.className.includes('drag-over'));
      assert.equal(byClass(els.composerImages, 'composer-img-item').length, 4);
      assert.equal(els.attachChatImgBtn.disabled, true, 'reaching 4 images disables attachChatImgBtn');
      assert.ok(notices.some((n) => n.kind === 'error' && n.msg.includes('最多附带 4 张')));

      // Remove 2nd image -> count drops to 3 and attachChatImgBtn re-enables
      await byClass(els.composerImages, 'composer-img-rm')[1].trigger('click');
      assert.equal(byClass(els.composerImages, 'composer-img-item').length, 3);
      assert.equal(els.attachChatImgBtn.disabled, false);

      // 5. Image-only send from empty state auto-creates work & sends default prompt + images payload
      await els.sendDiscussBtn.trigger('click');
      assert.equal(counts().ensureCount, 1);
      const post1 = calls.findLast((c) => c.method === 'POST' && c.url.endsWith('/messages'));
      assert.equal(post1.url, '/api/works/w-auto-1/messages');
      assert.equal(post1.body.text, '请看我发的图片，结合它聊聊想法。');
      assert.equal(post1.body.images.length, 3);
      assert.equal(post1.body.images[0].name, '草图1.png');
      assert.equal(els.composerImages.hidden, true);

      // 6. Persisted message renders .msg-images thumbnails via loadAuthImage and opens lightbox on click
      chat.render({
        work: { id: 'w-auto-1', title: '看图新主题', materials: '', composer_draft: '' },
        messages: [
          {
            role: 'user',
            content: '请看我发的图片，结合它聊聊想法。',
            meta: { images: [{ id: 'a'.repeat(32), name: '草图1.png', mime: 'image/png', ext: 'png' }] },
          },
        ],
        active_jobs: [],
        pending_interactions: [],
      });
      await waitAsync();
      const persistedThumbs = byClass(els.messages, 'msg-img-thumb');
      assert.equal(persistedThumbs.length, 1);
      assert.equal(persistedThumbs[0].dataset.authSrc, `/api/works/w-auto-1/chat-images/${'a'.repeat(32)}`);
      assert.ok(String(persistedThumbs[0].src || '').startsWith('blob:chat-img-'));
      await persistedThumbs[0].trigger('click');
      assert.equal(lightboxOpens.at(-1).url, `/api/works/w-auto-1/chat-images/${'a'.repeat(32)}`);

      // 7. Send failure restores both composer text and pendingImages
      els.composerInput.value = '帮我看看这张构图';
      els.chatImageFile.files = [mkFile('失败恢复.png', 'image/png', 1024, 'data:image/png;base64,RkFJTA==')];
      await els.chatImageFile.trigger('change');
      failNextMsg = true;
      await els.sendDiscussBtn.trigger('click');
      failNextMsg = false;
      assert.equal(els.composerInput.value, '帮我看看这张构图');
      assert.equal(byClass(els.composerImages, 'composer-img-item').length, 1);
      assert.equal(els.composerImages.hidden, false);

      // 8. Switching work clears pendingImages
      chat.render({
        work: { id: 'w-other', title: '另一作品', materials: '', composer_draft: '' },
        messages: [],
        active_jobs: [],
        pending_interactions: [],
      });
      assert.equal(els.composerImages.hidden, true);
      assert.equal(byClass(els.composerImages, 'composer-img-item').length, 0);
      assert.equal(els.sendDiscussBtn.disabled, true);
    });
  } finally {
    URL.createObjectURL = prevCreateObjUrl;
    URL.revokeObjectURL = prevRevokeObjUrl;
  }
});

test('storyboard.js allows adding pages beyond 6 up to 16 and shows plain-Chinese local-edit hint on adopted or changed pages', async () => {
  class SbEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.scrollTop = 0;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new SbEl(3, n) : n); }
    appendChild(child) { this.childNodes.push(child); return child; }
    removeChild(child) {
      const i = this.childNodes.indexOf(child);
      if (i !== -1) this.childNodes.splice(i, 1);
      return child;
    }
    querySelector(sel) {
      const m = sel.match(/^\[data-([a-z-]+)\]$/);
      if (!m) return null;
      const key = m[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      return findElements(this).find((n) => Object.prototype.hasOwnProperty.call(n.dataset, key)) || null;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SbEl(3, String(v))]; }
  }

  const paneSb = new SbEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const savedSpecs = [];
  let savedRev = 1;
  globalThis.document = {
    getElementById: (id) => (id === 'paneStoryboard' ? paneSb : null),
    createElement: (tag) => new SbEl(1, tag),
    createTextNode: (text) => new SbEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    if (opts.method === 'PUT' && url.endsWith('/storyboard')) {
      savedRev += 1;
      const body = JSON.parse(opts.body);
      savedSpecs.push(body.spec);
      return jsonResp({ revision: savedRev, spec: body.spec, stale_pages: [] });
    }
    return jsonResp({ ok: true });
  };

  const makePage = (i) => ({
    page_key: `p${i}`, role: 'main', subtitle: `第 ${i} 页副标题`, page_label: '', purpose: `推进第 ${i} 步认知`,
    panels: [{ scene: `第 ${i} 页场景`, shot_focus: '', dialogue: [{ speaker: '甲', text: `第 ${i} 页台词` }], screen_text: '', interface_label: '', diagram: {} }],
  });
  const makeSpec = (count) => ({
    title: '多页长篇知识漫画', subtitle: '逐步展开', footer: '', core_question: '核心问题', art_direction: '手绘叙事漫画',
    title_display: 'first_page', subtitle_display: 'page_override', characters: [],
    pages: Array.from({ length: count }, (_, idx) => makePage(idx + 1)),
  });

  const getAddPageBtn = () => findElements(paneSb, 'button').find((b) => b.textContent === '+ 添加页面');
  const getSaveBtn = () => findElements(paneSb, 'button').find((b) => b.dataset.saveBtn === '1');
  const getPageCards = () => findElements(paneSb, 'article').filter((a) => Boolean(a.dataset.pageKey));
  const getCard = (pk) => getPageCards().find((a) => a.dataset.pageKey === pk);
  const getLocalHint = (pk) => findElements(getCard(pk), 'p').find((p) => p.dataset.localEditHint === pk) || null;
  const getLimitHint = () => findElements(paneSb, 'p').find((p) => p.dataset.pageLimitHint === '1') || null;

  try {
    const { createStoryboard } = await loadJsModule('storyboard.js');
    const sb = createStoryboard({ onNotify: () => {}, onRefreshWork: async () => {}, onSwitchTab: () => {} });

    // 1. Start at 6 pages -> "+ 添加页面" MUST still be available; add to 8 pages and save
    sb.render({
      work: { id: 'w-multi', title: '多页长篇知识漫画' },
      storyboard: { revision: 1, stale_pages: [], spec: makeSpec(6) },
      pages: [],
    });
    assert.equal(getPageCards().length, 6);
    assert.ok(getAddPageBtn(), 'at 6 pages, "+ 添加页面" must remain visible');

    await getAddPageBtn().trigger('click');
    await getAddPageBtn().trigger('click');
    assert.equal(getPageCards().length, 8);
    assert.ok(getCard('p8').textContent.includes('8/8'));
    assert.ok(getAddPageBtn(), 'at 8 pages, "+ 添加页面" must remain visible');

    await getSaveBtn().trigger('click');
    assert.equal(savedSpecs.length, 1);
    assert.equal(savedSpecs[0].pages.length, 8);

    // 2. Continue adding up to 16 pages -> "+ 添加页面" hides at 16 and limit hint appears; deleting 1 restores button
    for (let i = 0; i < 8; i++) {
      await getAddPageBtn().trigger('click');
    }
    assert.equal(getPageCards().length, 16);
    assert.ok(getCard('p16').textContent.includes('16/16'));
    assert.equal(getAddPageBtn(), undefined, 'at 16 pages, "+ 添加页面" must hide');
    assert.ok(getLimitHint()?.textContent.includes('16 页'));

    const delLast = findElements(getCard('p16'), 'button').find((b) => b.textContent === '删页');
    await delLast.trigger('click');
    assert.equal(getPageCards().length, 15);
    assert.ok(getAddPageBtn(), 'deleting back to 15 pages must restore "+ 添加页面"');

    // 3. Local-edit hint visibility across todo, un-adopted ready, adopted ready, stale adopted, and un-adopted changed
    sb.render({
      work: { id: 'w-hints', title: '局部修改提示测试' },
      storyboard: { revision: 2, stale_pages: ['p4'], spec: makeSpec(5) },
      pages: [
        { page_key: 'p1', has_current_candidate: false, adopted_candidate_id: null, stale: false, candidates: [] },
        { page_key: 'p2', has_current_candidate: true, adopted_candidate_id: null, stale: false, candidates: [{ id: 'c2' }] },
        { page_key: 'p3', has_current_candidate: true, adopted_candidate_id: 'c3', stale: false, candidates: [{ id: 'c3' }] },
        { page_key: 'p4', has_current_candidate: false, adopted_candidate_id: 'c4', stale: true, candidates: [{ id: 'c4' }] },
        { page_key: 'p5', has_current_candidate: false, adopted_candidate_id: null, stale: false, candidates: [{ id: 'c5' }] },
      ],
    }, { force: true });

    assert.equal(getLocalHint('p1'), null, 'todo page without candidates must not show local-edit hint');
    assert.equal(getLocalHint('p2'), null, 'un-adopted up-to-date page must not show local-edit hint');

    for (const pk of ['p3', 'p4', 'p5']) {
      const hint = getLocalHint(pk);
      assert.ok(hint, `${pk} must show local-edit hint`);
      assert.equal(hint.getAttribute('style'), null, 'hint must not carry inline style');
      assert.ok(hint.textContent.includes('仅修改本页文案只会让本页过期'));
      assert.ok(hint.textContent.includes('不会重画其他页或丢失历史采用版本'));
      assert.ok(hint.textContent.includes('原生整页重绘可能会微调本页画面细节'));
    }
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('chat.js creative intent drawer separates extract suggestions from confirmed intent, enforces optimistic lock, supports restore/switch reset, and stays compatible without drawer nodes', async () => {
  // Part A: Backward compatibility when #intentDrawer nodes are absent
  await withChatHarness({}, async ({ chat, els }) => {
    chat.render({
      work: { id: 'w-compat', title: '兼容测试', materials: '', composer_draft: '' },
      messages: [],
      intent: {
        revision: 2, is_empty: false, content_sha256: 'sha2', updated_at: '2026-01-01T10:00:00Z',
        intent: { target_reader: '工程师', core_question: '为什么需要索引', thesis: '索引减少扫描', reader_takeaway: '', opening_question: '', must_keep: [], confirmed_decisions: [], exclusions: [] },
        history: [{ revision: 2, source: 'manual', core_question: '为什么需要索引', thesis: '索引减少扫描', created_at: '2026-01-01T10:00:00Z' }],
      },
      active_jobs: [], pending_interactions: [],
    });
    chat.prefillSuggestion('先聊聊第一页开头提问');
    assert.equal(els.composerInput.value, '先聊聊第一页开头提问');
    chat.prefillSuggestion('再补充一条例子');
    assert.equal(els.composerInput.value, '先聊聊第一页开头提问\n\n再补充一条例子');
  });

  // Part B: Full creative intent drawer workflow
  let resolveExtract = null;
  let failNextPut409 = false;
  let serverIntentState = {
    revision: 0, is_empty: true, content_sha256: '', updated_at: '',
    intent: { target_reader: '', core_question: '', thesis: '', reader_takeaway: '', opening_question: '', must_keep: [], confirmed_decisions: [], exclusions: [] },
    history: [],
  };
  await withChatHarness({
    withIntentDrawer: true,
    onFetch: async (method, url, body) => {
      if (method === 'POST' && url.endsWith('/intent/extract')) {
        return new Promise((resolve) => {
          resolveExtract = () => resolve(jsonResp({
            candidate: {
              target_reader: '对技术感兴趣的产品经理',
              core_question: '为什么合上电脑后 Agent 还能继续盯着任务？',
              thesis: 'Always On 的核心是把重复事务做成显式状态与触发器',
              reader_takeaway: '分清一次性指令与长期托付机制',
              opening_question: '合上电脑后，谁来盯着定时任务？',
              must_keep: ['第一页对比一次性问答', '第二页画出后台触发回路'],
              confirmed_decisions: ['不用抽象架构框图'],
              exclusions: ['不展开云厂商计费细节'],
            },
            note: '已从前 3 轮讨论提炼出初步方向，请核对是否贴合你的真实意图。',
            based_on_revision: serverIntentState.revision,
            based_on_sha256: serverIntentState.content_sha256,
          }));
        });
      }
      if (method === 'PUT' && url.endsWith('/intent')) {
        if (failNextPut409) {
          return { ok: false, status: 409, headers: { get: () => 'application/json' }, json: async () => ({ error: '创作意图已被其他操作修改，请刷新后再保存。' }) };
        }
        const nextRev = serverIntentState.revision + 1;
        const saved = {
          revision: nextRev,
          is_empty: false,
          content_sha256: `sha-${nextRev}`,
          updated_at: `2026-04-01T12:0${nextRev}:00Z`,
          intent: body.intent,
          history: [
            { revision: nextRev, source: body.source, core_question: body.intent.core_question, thesis: body.intent.thesis, created_at: `2026-04-01T12:0${nextRev}:00Z` },
            ...serverIntentState.history,
          ],
        };
        serverIntentState = saved;
        return jsonResp(saved);
      }
      if (method === 'POST' && url.endsWith('/intent/restore')) {
        const target = serverIntentState.history.find((h) => h.revision === body.revision);
        const nextRev = serverIntentState.revision + 1;
        const restored = {
          revision: nextRev,
          is_empty: false,
          content_sha256: `sha-${nextRev}`,
          updated_at: '2026-04-01T12:30:00Z',
          intent: { target_reader: '恢复后的读者', core_question: target.core_question, thesis: target.thesis, reader_takeaway: '', opening_question: '', must_keep: ['保留原例'], confirmed_decisions: [], exclusions: [] },
          history: [
            { revision: nextRev, source: 'restore', core_question: target.core_question, thesis: target.thesis, created_at: '2026-04-01T12:30:00Z' },
            ...serverIntentState.history,
          ],
        };
        serverIntentState = restored;
        return jsonResp(restored);
      }
      return jsonResp({ ok: true });
    },
    onRefreshWork: async (chat) => {
      chat.render({
        work: { id: 'w-intent', title: '意图测试作品', materials: '', composer_draft: '' },
        messages: [], intent: serverIntentState, active_jobs: [], pending_interactions: [],
      });
    },
  }, async ({ chat, els, calls, notices, byClass }) => {
    const findBtn = (key) => findElements(els.intentBody, 'button').find((b) => b.dataset[key] === '1');
    const findField = (k) => findElements(els.intentBody).find((n) => n.dataset.intentField === k);

    chat.render({
      work: { id: 'w-intent', title: '意图测试作品', materials: '', composer_draft: '' },
      messages: [{ id: 1, role: 'user', content: '想画 Always On Agent' }],
      intent: serverIntentState, active_jobs: [], pending_interactions: [],
    });
    assert.equal(els.intentSummary.textContent, '创作意图（可选 · 点击提炼或编辑）');
    assert.equal(findBtn('intentDiscard').hidden, true, 'discard button must stay hidden when clean');

    // 1. Trigger extract -> anti-double-click + #chatActivityBar consumes kind="intent"
    const extractBtn = findBtn('intentExtract');
    const pExtract = extractBtn.trigger('click');
    assert.equal(extractBtn.disabled, true);
    assert.equal(extractBtn.textContent, '提炼中…');
    assert.equal(els.chatActivityBar.hidden, false);
    chat.updateChatProgress({ work_id: 'w-intent', kind: 'intent', phase: 'extracting', message: '正在分析讨论记录', detail: '提炼 8 项核心方向' });
    assert.ok(els.chatActivityBar.textContent.includes('正在分析讨论记录'));
    assert.ok(els.chatActivityBar.textContent.includes('提炼 8 项核心方向'));
    // Second click while extracting is ignored
    await extractBtn.trigger('click');
    assert.equal(calls.filter((c) => c.url.endsWith('/intent/extract')).length, 1);

    resolveExtract();
    await pExtract;
    assert.equal(els.chatActivityBar.hidden, true);
    assert.equal(els.intentDrawer.open, true);
    assert.ok(els.intentSummary.textContent.includes('有待确认建议'));
    // Extract MUST NOT auto-save
    assert.equal(calls.filter((c) => c.method === 'PUT' && c.url.endsWith('/intent')).length, 0);
    const candCard = byClass(els.intentBody, 'intent-candidate')[0];
    assert.ok(candCard, 'must render independent .intent-candidate suggestion card');
    assert.ok(candCard.textContent.includes('模型提炼建议 · 尚未覆盖已确认意图'));
    assert.ok(candCard.textContent.includes('已从前 3 轮讨论提炼出初步方向'));

    // 2. Click "填入编辑框核对" -> populates draft only, still no PUT until user confirms
    await findBtn('intentApplyCand').trigger('click');
    assert.equal(byClass(els.intentBody, 'intent-candidate').length, 0);
    assert.equal(calls.filter((c) => c.method === 'PUT' && c.url.endsWith('/intent')).length, 0);
    assert.equal(findBtn('intentDiscard').hidden, false, 'discard button must show when dirty');
    assert.equal(findField('core_question').value, '为什么合上电脑后 Agent 还能继续盯着任务？');
    assert.equal(findField('must_keep').value, '第一页对比一次性问答\n第二页画出后台触发回路');

    // Edit list field using "one item per line" and click "确认保存意图"
    const mustKeepField = findField('must_keep');
    mustKeepField.value = '第一页对比一次性问答\n\n第三页收束回开头问题';
    await mustKeepField.trigger('input');
    await findBtn('intentSave').trigger('click');

    const putCalls = calls.filter((c) => c.method === 'PUT' && c.url.endsWith('/intent'));
    assert.equal(putCalls.length, 1);
    assert.equal(putCalls[0].body.expected_revision, 0);
    assert.equal(putCalls[0].body.source, 'extract_confirmed');
    assert.deepEqual(putCalls[0].body.intent.must_keep, ['第一页对比一次性问答', '第三页收束回开头问题']);
    assert.match(els.intentSummary.textContent, /^创作意图（已确认第 1 版 · 为什么合上电脑后 Agent 还能继续盯着任务？/);
    assert.equal(findBtn('intentDiscard').hidden, true);
    assert.equal(byClass(els.intentBody, 'intent-history').length, 1);

    // 3. Save a second manual revision, then test 409 conflict preserves draft and notice mentions refresh
    const cq = findField('core_question');
    cq.value = '改版后的核心问题';
    await cq.trigger('input');
    await findBtn('intentSave').trigger('click');
    assert.equal(calls.filter((c) => c.method === 'PUT' && c.url.endsWith('/intent')).at(-1).body.expected_revision, 1);
    assert.equal(calls.filter((c) => c.method === 'PUT' && c.url.endsWith('/intent')).at(-1).body.source, 'manual');
    assert.match(els.intentSummary.textContent, /^创作意图（已确认第 2 版 · 改版后的核心问题/);

    const cq2 = findField('core_question');
    cq2.value = '冲突未保存草稿';
    await cq2.trigger('input');
    failNextPut409 = true;
    await findBtn('intentSave').trigger('click');
    failNextPut409 = false;
    assert.ok(notices.at(-1).msg.includes('刷新'), '409 must guide user to refresh');
    assert.equal(notices.at(-1).kind, 'error');
    assert.equal(findField('core_question').value, '冲突未保存草稿', '409 must preserve user draft');

    // Discard restores confirmed v2
    await findBtn('intentDiscard').trigger('click');
    assert.equal(findField('core_question').value, '改版后的核心问题');

    // 4. Restore history v1 -> POST /intent/restore { revision: 1 }
    const restoreV1 = findElements(els.intentBody, 'button').find((b) => b.dataset.intentRestore === '1');
    assert.ok(restoreV1 && !restoreV1.disabled);
    const currentV2Btn = findElements(els.intentBody, 'button').find((b) => b.dataset.intentRestore === '2');
    assert.equal(currentV2Btn.disabled, true);
    await restoreV1.trigger('click');
    const restoreCalls = calls.filter((c) => c.url.endsWith('/intent/restore'));
    assert.equal(restoreCalls.length, 1);
    assert.deepEqual(restoreCalls[0].body, { revision: 1 });
    assert.match(els.intentSummary.textContent, /^创作意图（已确认第 3 版/);

    // Verify zero inline style across rendered intent drawer DOM
    for (const node of findElements(els.intentBody)) {
      assert.equal(node.getAttribute('style'), null, `intent node <${node.tag}> must not carry inline style`);
    }

    // 5. Switch work clears draft, candidate, and resets summary
    const pExtract2 = findBtn('intentExtract').trigger('click');
    resolveExtract();
    await pExtract2;
    assert.equal(byClass(els.intentBody, 'intent-candidate').length, 1);
    chat.render({
      work: { id: 'w-other', title: '另一作品', materials: '', composer_draft: '' },
      messages: [],
      intent: { revision: 0, is_empty: true, content_sha256: '', updated_at: '', intent: { target_reader: '', core_question: '', thesis: '', reader_takeaway: '', opening_question: '', must_keep: [], confirmed_decisions: [], exclusions: [] }, history: [] },
      active_jobs: [], pending_interactions: [],
    });
    assert.equal(byClass(els.intentBody, 'intent-candidate').length, 0);
    assert.equal(els.intentSummary.textContent, '创作意图（可选 · 点击提炼或编辑）');
    assert.equal(findField('core_question').value, '');
  });
});

test('storyboard.js narrative review auto-saves dirty spec, streams 2-step progress, separates coherence vs intent alignment, supports locate/discuss/single-page rewrite/dismiss/reuse/rerun/stale', async () => {
  class SbEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.scrollTop = 0;
      this.scrolledIntoView = 0;
      this.focused = 0;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new SbEl(3, n) : n); }
    appendChild(child) { this.childNodes.push(child); return child; }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) this.childNodes.splice(i, 1); return child; }
    querySelector(sel) {
      const m = sel.match(/^\[data-([a-z-]+)\]$/);
      if (!m) return null;
      const key = m[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      return findElements(this).find((n) => Object.prototype.hasOwnProperty.call(n.dataset, key)) || null;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    scrollIntoView() { this.scrolledIntoView += 1; }
    focus() { this.focused += 1; }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SbEl(3, String(v))]; }
  }

  const paneSb = new SbEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const fetchCalls = [];
  const notices = [];
  const discussed = [];
  let resolveRun = null;
  let nextReviewResp = null;

  const makeSpec = () => ({
    title: 'Always On Agent 原理', subtitle: '合上电脑后谁帮我盯着', footer: '', core_question: '为什么合上电脑还能继续盯着', art_direction: '暖白漫画',
    title_display: 'first_page', subtitle_display: 'page_override', characters: [],
    pages: [
      { page_key: 'p1', role: 'main', subtitle: '第一页', page_label: '', purpose: '提出问题', panels: [{ scene: '合上笔记本', shot_focus: '', dialogue: [{ speaker: '小林', text: '合上电脑谁盯着？' }], screen_text: '', interface_label: '', diagram: {} }] },
      { page_key: 'p2', role: 'main', subtitle: '第二页', page_label: '', purpose: '解释触发机制', panels: [{ scene: '后台服务运行', shot_focus: '', dialogue: [{ speaker: '导师', text: '靠事件队列和定时器。' }], screen_text: '', interface_label: '', diagram: {} }] },
    ],
  });

  const driftedReview = {
    id: 'rev-1', work_id: 'w-nar', kind: 'narrative', status: 'ready',
    storyboard_rev: 2, storyboard_sha256: 'sb2', intent_rev: 1, intent_sha256: 'in1',
    stale: false, stale_reasons: [], reused: false, created_at: '2026-04-01T10:00:00Z',
    blind_read: {
      perceived_story: '一位开发者问合上电脑后任务怎么跑，导师介绍了后台队列。',
      opening_question: '合上电脑后谁来盯着任务？',
      question_answered: 'partial',
      answer_evidence: '第 2 页提到了队列，但没有演完一次完整触发闭环。',
      confusing_jumps: [{ page_key: 'p2', description: '从日常提问直接跳到抽象队列术语', evidence: '第 2 页第 1 格未过渡' }],
      missing_links: [{ page_keys: ['p1', 'p2'], description: '缺少具体对比案例', evidence: '未对比一次性问答与长期托付' }],
      without_slogan_clear: 'partial',
      without_slogan_note: '删去结论金句后，触发器如何醒来仍略显模糊。',
      reader_takeaway: '后台有队列在跑',
      drop_off_pages: [{ page_key: 'p2', reason: '术语偏抽象容易走神' }],
    },
    editorial: {
      verdict: 'suggest_changes',
      narrative_coherence: 'pass',
      narrative_coherence_summary: '两页起承连贯，陌生读者能顺畅读完。',
      intent_alignment: 'drifted',
      intent_alignment_summary: '讲法偏向底层队列概念，偏离了「把重复事务显式托付」的创作意图。',
      summary: '故事本身读得顺，但第 2 页偏离了你最想表达的「显式托付」主线。',
      strengths: ['第 1 页开场问题生活化、有代入感'],
      issues: [{
        id: 'iss-drift-1', category: 'intent_drift', where: '第 2 页（p2）第 1 格',
        affected_pages: ['p2'],
        problem: '用抽象队列术语替代了「一次性问答 vs 长期托付」的核心对照。',
        evidence: '陌生读者读完只记住「后台有队列」，未读出托付边界。',
        reader_impact: '读者难以建立可迁移的使用心智模型。',
        minimal_fix: '把 p2 第 1 格改成左右分屏对照：左边一次性问完即止，右边交代触发条件后自动盯梢。',
      }],
    },
  };

  const passReview = {
    ...driftedReview,
    id: 'rev-2', reused: false,
    editorial: {
      verdict: 'pass',
      narrative_coherence: 'pass',
      narrative_coherence_summary: '全篇起承转合清晰自然。',
      intent_alignment: 'pass',
      intent_alignment_summary: '精准命中核心问题与必须保留的对照情节。',
      summary: '整篇叙事与创作意图高度一致，可直接进入绘制。',
      strengths: ['对照直观，收束回开头问题'],
      issues: [],
    },
  };

  globalThis.document = {
    getElementById: (id) => (id === 'paneStoryboard' ? paneSb : null),
    createElement: (tag) => new SbEl(1, tag),
    createTextNode: (text) => new SbEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    fetchCalls.push({ method, url, body });
    if (method === 'PUT' && url.endsWith('/storyboard')) {
      return jsonResp({ revision: 2, spec: body.spec, stale_pages: [] });
    }
    if (method === 'POST' && url.endsWith('/narrative-review/run')) {
      if (nextReviewResp) {
        const r = nextReviewResp; nextReviewResp = null;
        return jsonResp(r);
      }
      return new Promise((resolve) => { resolveRun = (data) => resolve(jsonResp(data)); });
    }
    if (method === 'POST' && url.endsWith('/storyboard/pages/p2/rewrite')) {
      const updated = makeSpec();
      updated.pages[1].purpose = '用左右分屏对照一次性问答与长期托付';
      return jsonResp({ revision: 3, spec: updated, stale_pages: ['p2'], summary: '已改为对照分屏' });
    }
    return jsonResp({ ok: true });
  };

  try {
    const { createStoryboard } = await loadJsModule('storyboard.js');
    const sb = createStoryboard({
      onNotify: (msg, kind) => notices.push({ msg, kind }),
      onRefreshWork: async () => {},
      onSwitchTab: () => {},
      onDiscussSuggestion: (text) => discussed.push(text),
    });
    sb.render({
      work: { id: 'w-nar', title: 'Always On Agent 原理' },
      storyboard: { revision: 1, stale_pages: [], spec: makeSpec() },
      narrative_review: null,
      pages: [],
    });

    // 1. Make spec dirty, then click "整篇叙事试读" -> auto-saves first, then POSTs { force: false }
    const titleInput = findElements(paneSb, 'input').find((i) => i.getAttribute('aria-label') === '漫画标题');
    titleInput.value = 'Always On Agent 原理（修订）';
    await titleInput.trigger('input');
    assert.equal(sb.isDirty(), true);

    const reviewBtn = findElements(paneSb, 'button').find((b) => b.dataset.narrativeReviewBtn === '1');
    assert.ok(reviewBtn, 'must render optional narrative review button');
    const pRun = reviewBtn.trigger('click');
    await new Promise((r) => setTimeout(r, 0));

    assert.equal(fetchCalls[0].method, 'PUT');
    assert.ok(fetchCalls[0].url.endsWith('/storyboard'));
    assert.equal(fetchCalls[1].method, 'POST');
    assert.ok(fetchCalls[1].url.endsWith('/narrative-review/run'));
    assert.deepEqual(fetchCalls[1].body, { force: false });

    // Live progress bar updates in place across step 1 -> step 2
    const liveBar = findElements(paneSb).find((n) => n.dataset.narrativeLive === '1');
    assert.ok(liveBar, 'must render live progress bar while narrative review runs');
    assert.ok(liveBar.textContent.includes('第 1/2 步：陌生读者盲读'));
    sb.updateChatProgress({ work_id: 'w-nar', kind: 'narrative_review', phase: 'blind_read', message: '正在通读全篇分镜' });
    assert.ok(liveBar.textContent.includes('正在通读全篇分镜'));
    sb.updateChatProgress({ work_id: 'w-nar', kind: 'narrative_review', phase: 'editorial', message: '正在对照意图做编辑审查' });
    assert.ok(liveBar.textContent.includes('第 2/2 步：对照意图编辑审查'));

    resolveRun(driftedReview);
    await pRun;

    // 2. Coherent story + drifted intent: both pills independent, zero numeric score, blind read drawer has all 8 observations
    const card = findElements(paneSb).find((n) => n.dataset.narrativeReviewCard === '1');
    assert.ok(card, 'must render .review-card after review finishes');
    assert.equal(findElements(card).find((n) => n.dataset.reviewVerdict === 'suggest_changes').textContent, '建议关注以下问题');
    assert.equal(findElements(card).find((n) => n.dataset.reviewCoherence === 'pass').textContent, '叙事连贯');
    assert.equal(findElements(card).find((n) => n.dataset.reviewIntent === 'drifted').textContent, '疑似偏离意图');
    assert.ok(!/\/100|得分|评分/.test(card.textContent), 'must not display numeric scores');
    assert.ok(card.textContent.includes('两页起承连贯'));
    assert.ok(card.textContent.includes('偏离了「把重复事务显式托付」'));
    assert.ok(card.textContent.includes('第 1 页开场问题生活化'));

    const blindDrawer = findElements(card, 'details').find((d) => d.dataset.blindReadDrawer === '1');
    assert.ok(blindDrawer, 'must render blind-read details drawer');
    for (const expectedText of ['读到的故事', '开头疑问', '结尾是否回答', '删去金句是否仍能看懂', '读者收获', '令人困惑的跳跃', '缺失的衔接/断链', '可能流失的页面']) {
      assert.ok(blindDrawer.textContent.includes(expectedText), `blind-read drawer missing ${expectedText}`);
    }

    // 3. Issue card actions: locatePage -> focusPage opens p2 drawer & focuses field; discuss -> onDiscussSuggestion; rewrite -> only p2
    const locateBtn = findElements(card, 'button').find((b) => b.dataset.locatePage === 'p2');
    await locateBtn.trigger('click');
    const p2Card = findElements(paneSb, 'article').find((a) => a.dataset.pageKey === 'p2');
    const p2Drawer = findElements(p2Card, 'details').find((d) => d.dataset.panelsDrawer === 'p2');
    assert.equal(p2Drawer.open, true, 'locate button must expand target page panels drawer');
    assert.equal(p2Card.scrolledIntoView, 1);

    const cardAfterLocate = findElements(paneSb).find((n) => n.dataset.narrativeReviewCard === '1');
    const discussBtn = findElements(cardAfterLocate, 'button').find((b) => b.dataset.discussIssue === 'iss-drift-1');
    await discussBtn.trigger('click');
    assert.equal(discussed.length, 1);
    assert.ok(discussed[0].includes('偏离意图'));
    assert.ok(discussed[0].includes('左右分屏对照'));

    const rewriteBtn = findElements(cardAfterLocate, 'button').find((b) => b.dataset.rewriteIssuePage === 'p2');
    assert.equal(rewriteBtn.textContent, '按建议重写 p2');
    await rewriteBtn.trigger('click');
    const rwCall = fetchCalls.find((c) => c.url.endsWith('/storyboard/pages/p2/rewrite'));
    assert.ok(rwCall, 'must call single-page rewrite only for p2');
    assert.ok(rwCall.body.instruction.includes('左右分屏对照'));

    // 4. Dismiss hides card; clicking top narrative review button again reuses cached result and reopens with reuse notice
    const card2 = findElements(paneSb).find((n) => n.dataset.narrativeReviewCard === '1');
    await findElements(card2, 'button').find((b) => b.dataset.narrativeDismiss === '1').trigger('click');
    assert.equal(findElements(paneSb).find((n) => n.dataset.narrativeReviewCard === '1'), undefined);

    nextReviewResp = { ...driftedReview, reused: true };
    await findElements(paneSb, 'button').find((b) => b.dataset.narrativeReviewBtn === '1').trigger('click');
    assert.ok(findElements(paneSb).find((n) => n.dataset.narrativeReviewCard === '1'), 're-clicking top review button reopens card');
    assert.ok(notices.at(-1).msg.includes('已复用'));

    // 5. Re-run sends { force: true } and renders pass green box with 0 issues
    nextReviewResp = passReview;
    await findElements(paneSb, 'button').find((b) => b.dataset.narrativeRerun === '1').trigger('click');
    const rerunCall = fetchCalls.filter((c) => c.url.endsWith('/narrative-review/run')).at(-1);
    assert.deepEqual(rerunCall.body, { force: true });
    const passCard = findElements(paneSb).find((n) => n.dataset.narrativeReviewCard === '1');
    assert.equal(findElements(passCard).find((n) => n.dataset.reviewVerdict === 'pass').textContent, '整篇通过');
    assert.ok(findElements(passCard).find((n) => n.dataset.reviewPass === '1'), 'pass with 0 issues shows green pass banner');

    // 6. Stale banner renders stale_reasons clearly
    sb.render({
      work: { id: 'w-nar', title: 'Always On Agent 原理' },
      storyboard: { revision: 3, stale_pages: [], spec: makeSpec() },
      narrative_review: { ...passReview, stale: true, stale_reasons: ['分镜已更新', '创作意图已更新'] },
      pages: [],
    }, { force: true });
    const staleBanner = findElements(paneSb).find((n) => n.dataset.reviewStale === '1');
    assert.ok(staleBanner);
    assert.ok(staleBanner.textContent.includes('结论已过期（分镜已更新、创作意图已更新）'));

    // Zero inline style anywhere in rendered storyboard review UI
    for (const node of findElements(paneSb)) {
      assert.equal(node.getAttribute('style'), null, `storyboard node <${node.tag}> must not carry inline style`);
    }

    // 7. Switching work resets review card and dismiss state
    sb.render({
      work: { id: 'w-other', title: '另一作品' },
      storyboard: { revision: 1, stale_pages: [], spec: makeSpec() },
      narrative_review: null,
      pages: [],
    });
    assert.equal(findElements(paneSb).find((n) => n.dataset.narrativeReviewCard === '1'), undefined);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('app.js wires storyboard onDiscussSuggestion to chat.prefillSuggestion and index.html defines minimal intentDrawer container', () => {
  const appSrc = fs.readFileSync(path.join(JS_DIR, 'app.js'), 'utf8');
  assert.match(appSrc, /onDiscussSuggestion:\s*\(text\)\s*=>\s*\{\s*if \(narrowMq\.matches\) setPane\('chat'\);\s*chat\.prefillSuggestion\(text\);\s*\}/);
  assert.match(appSrc, /onOpenStoryboardPage:\s*\(pk\)\s*=>\s*\{\s*switchTab\('storyboard',\s*true\);\s*storyboard\.focusPage\?\.\(pk\);\s*\}/);
  assert.match(appSrc, /chat\.updateChatProgress\(p\);[\s\S]*storyboard\.updateChatProgress\(p\);[\s\S]*gallery\.updateChatProgress\(p\);/);

  const html = fs.readFileSync(path.join(ASSETS, 'index.html'), 'utf8');
  assert.match(html, /<details id="intentDrawer" class="materials-drawer">[\s\S]*<summary id="intentSummary">创作意图（可选 · 点击提炼或编辑）<\/summary>[\s\S]*<div id="intentBody" class="materials-body"><\/div>[\s\S]*<\/details>/);
});

test('gallery.js reader mode summarizes missing/unadopted/stale pages, supports version compare, jumps back to cards & storyboard, and resets on work switch', async () => {
  class GalEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.scrollTop = 0;
      this.scrolledIntoView = 0;
    }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new GalEl(3, n) : n); }
    appendChild(child) { child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; } return child; }
    replaceWith(node) { const i = this.parentNode?.childNodes.indexOf(this) ?? -1; if (i !== -1) { node.parentNode = this.parentNode; this.parentNode.childNodes[i] = node; this.parentNode = null; } }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    scrollIntoView() { this.scrolledIntoView += 1; }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new GalEl(3, String(v))]; }
  }

  const paneGallery = new GalEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const openedStoryboard = [];
  const lightboxCalls = [];
  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new GalEl(1, tag),
    createTextNode: (text) => new GalEl(3, text),
  };
  globalThis.fetch = async () => ({ ok: false, status: 404, headers: { get: () => '' }, blob: async () => ({}) });

  try {
    const { createGallery } = await loadGalleryModule();
    const gallery = createGallery({
      onNotify: () => {},
      onRefreshWork: async () => {},
      onOpenLightbox: (url, title) => lightboxCalls.push({ url, title }),
      onOpenStoryboardPage: (pk) => openedStoryboard.push(pk),
    });

    gallery.render({
      work: { id: 'w-reader', project_id: null },
      references: [{ id: 'r1' }],
      pages: [
        {
          page_key: 'p1', display_mark: '1/3', role: 'main', adopted_candidate_id: 'c1-v1', stale: false,
          candidates: [
            { id: 'c1-v2', text_check: { decision: 'pass', summary: '一致', issues: [] } },
            { id: 'c1-v1', text_check: { decision: 'pass', summary: '一致', issues: [] } },
          ],
        },
        {
          page_key: 'p2', display_mark: '2/3', role: 'main', adopted_candidate_id: null, stale: false,
          candidates: [{ id: 'c2-v1', text_check: { decision: 'pass', summary: '一致', issues: [] } }],
        },
        { page_key: 'p3', display_mark: '3/3', role: 'main', adopted_candidate_id: null, stale: false, candidates: [] },
        {
          page_key: 'app1', display_mark: '附页', role: 'appendix', adopted_candidate_id: 'ca-v1', stale: true,
          candidates: [{ id: 'ca-v1', text_check: { decision: 'pass', summary: '一致', issues: [] } }],
        },
      ],
    });

    // Default mode is cards ('逐页审阅')
    assert.equal(findElements(paneGallery, 'button').find((b) => b.dataset.galleryMode === 'cards').getAttribute('aria-pressed'), 'true');
    assert.equal(findElements(paneGallery).find((n) => n.dataset.readerView === '1'), undefined);

    // Switch to reader mode ('连贯预览')
    await findElements(paneGallery, 'button').find((b) => b.dataset.galleryMode === 'reader').trigger('click');
    const readerView = findElements(paneGallery).find((n) => n.dataset.readerView === '1');
    assert.ok(readerView, 'must render data-reader-view="1" in reader mode');
    assert.equal(findElements(paneGallery, 'button').find((b) => b.dataset.galleryMode === 'reader').getAttribute('aria-pressed'), 'true');

    // Summary nav shows total, adopted, missing, unadopted, stale counts + jump buttons for all 4 pages
    const nav = findElements(readerView).find((n) => n.dataset.readerNav === '1');
    for (const txt of ['共 4 页', '已采用 2 页', '缺页 1 页', '未采用 1 页', '过期 1 页']) {
      assert.ok(nav.textContent.includes(txt), `reader nav missing ${txt}`);
    }
    const jumpBtns = findElements(nav, 'button').filter((b) => b.dataset.readerJump);
    assert.deepEqual(jumpBtns.map((b) => b.dataset.readerJump), ['p1', 'p2', 'p3', 'app1']);

    // Jump scrolls target reader page into view
    const app1Reader = findElements(readerView, 'article').find((a) => a.dataset.readerPage === 'app1');
    await jumpBtns[3].trigger('click');
    assert.equal(app1Reader.scrolledIntoView, 1);

    // p1 prioritizes adopted candidate (版本 1) and supports switching to 版本 2 for side-by-side comparison
    const p1Reader = findElements(readerView, 'article').find((a) => a.dataset.readerPage === 'p1');
    assert.equal(findElements(p1Reader).find((n) => n.dataset.readerVerLabel === 'p1').textContent, '已采用 · 版本 1');
    const p1Img = findElements(p1Reader, 'img')[0];
    await p1Img.trigger('click');
    assert.ok(lightboxCalls.at(-1).url.includes('/candidates/c1-v1/image'));

    await findElements(p1Reader, 'button').find((b) => b.dataset.readerVerBtn === 'p1:c1-v2').trigger('click');
    const p1AfterSwitch = findElements(paneGallery, 'article').find((a) => a.dataset.readerPage === 'p1');
    assert.equal(findElements(p1AfterSwitch).find((n) => n.dataset.readerVerLabel === 'p1').textContent, '对比预览 · 版本 2');

    // p2 unadopted banner, p3 missing placeholder, app1 stale banner
    assert.ok(findElements(paneGallery).find((n) => n.dataset.readerUnadopted === 'p2'));
    assert.ok(findElements(paneGallery).find((n) => n.dataset.readerMissing === 'p3'));
    assert.ok(findElements(paneGallery).find((n) => n.dataset.readerStale === 'app1'));

    // "去改分镜" invokes onOpenStoryboardPage(pk)
    await findElements(paneGallery, 'button').find((b) => b.dataset.openStoryboardPage === 'p3').trigger('click');
    assert.deepEqual(openedStoryboard, ['p3']);

    // Zero inline style in reader mode
    for (const node of findElements(paneGallery)) {
      assert.equal(node.getAttribute('style'), null, `reader node <${node.tag}> must not carry inline style`);
    }

    // "去逐页审阅" switches back to cards mode and scrolls target page card into view
    await findElements(paneGallery, 'button').find((b) => b.dataset.openCardsPage === 'p2').trigger('click');
    assert.equal(findElements(paneGallery).find((n) => n.dataset.readerView === '1'), undefined);
    const p2Card = paneGallery.children.find((c) => c.dataset.pageKey === 'p2');
    assert.ok(p2Card);
    assert.equal(p2Card.scrolledIntoView, 1);

    // Switch back to reader, then switch work -> resets viewMode to cards
    await findElements(paneGallery, 'button').find((b) => b.dataset.galleryMode === 'reader').trigger('click');
    assert.ok(findElements(paneGallery).find((n) => n.dataset.readerView === '1'));
    gallery.render({
      work: { id: 'w-other', project_id: null },
      references: [{ id: 'r1' }],
      pages: [{ page_key: 'p1', display_mark: '1/1', role: 'main', adopted_candidate_id: null, candidates: [] }],
    });
    assert.equal(findElements(paneGallery).find((n) => n.dataset.readerView === '1'), undefined);
    assert.equal(findElements(paneGallery, 'button').find((b) => b.dataset.galleryMode === 'cards').getAttribute('aria-pressed'), 'true');
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('gallery.js whole-work finished review handles gating, live progress, real image coverage, actions, reuse, force rerun, stale banner, and work-switch reset', async () => {
  class RevEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.scrollTop = 0;
      this.scrolledIntoView = 0;
    }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new RevEl(3, n) : n); }
    appendChild(child) { child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; } return child; }
    replaceWith(node) { const i = this.parentNode?.childNodes.indexOf(this) ?? -1; if (i !== -1) { node.parentNode = this.parentNode; this.parentNode.childNodes[i] = node; this.parentNode = null; } }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    scrollIntoView() { this.scrolledIntoView += 1; }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new RevEl(3, String(v))]; }
  }

  const paneGallery = new RevEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const fetchCalls = [];
  const notices = [];
  const openedStoryboard = [];
  const discussed = [];
  let resolveRun = null;
  let nextResp = null;

  const partialReview = {
    id: 'wrev-1', work_id: 'w-fin', kind: 'finished', status: 'ready',
    storyboard_rev: 2, storyboard_sha256: 'sb2', intent_rev: 1, intent_sha256: 'in1', adopted_fingerprint: 'fp1',
    stale: false, stale_reasons: [], reused: false, created_at: '2026-04-02T10:00:00Z',
    coverage: {
      inspected_pages: [{ page_key: 'p1', page_mark: '1/2', role: 'main', candidate_id: 'c1', image_sha256: 'sha1', stale: true }],
      missing_pages: [{ page_key: 'p2', page_mark: '2/2', role: 'main' }],
      stale_pages: [{ page_key: 'p1', page_mark: '1/2', role: 'main', candidate_id: 'c1' }],
      inspected_count: 1, total_pages: 2,
    },
    editorial: {
      verdict: 'suggest_changes',
      narrative_coherence: 'pass',
      intent_alignment: 'drifted',
      visual_consistency: 'needs_attention',
      summary: '已核查第 1 页成稿图，第 2 页尚未采用未核查；首图主视觉弱化了核心对照。',
      strengths: ['线条清晰，标题辨识度好'],
      issues: [{
        id: 'fin-iss-1', category: 'intent_lost_in_drawing', where: '第 1 页（p1）第 1 格',
        affected_pages: ['p1'],
        problem: '画面只画了单侧界面，把原本要强调的左右对照画丢了。',
        evidence: '第 1 张已采用成稿图右下区域仅展示单卡。',
        reader_impact: '读者难以一眼看出前后方案差异。',
        minimal_fix: '回到 p1 补齐左右分屏对照并重绘。',
      }],
    },
  };

  const passReview = {
    ...partialReview, id: 'wrev-2', reused: false,
    coverage: { inspected_pages: [{ page_key: 'p1', page_mark: '1/2' }, { page_key: 'p2', page_mark: '2/2' }], missing_pages: [], stale_pages: [], inspected_count: 2, total_pages: 2 },
    editorial: { verdict: 'pass', narrative_coherence: 'pass', intent_alignment: 'pass', visual_consistency: 'pass', summary: '整篇 2 页成稿画风统一、紧扣意图。', strengths: ['跨页角色一致'], issues: [] },
  };

  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : null),
    createElement: (tag) => new RevEl(1, tag),
    createTextNode: (text) => new RevEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    if (method === 'POST') {
      fetchCalls.push({ method, url, body });
      if (url.endsWith('/work-review/run')) {
        if (nextResp) { const r = nextResp; nextResp = null; return jsonResp(r); }
        return new Promise((resolve) => { resolveRun = (data) => resolve(jsonResp(data)); });
      }
      return jsonResp({ ok: true });
    }
    return { ok: false, status: 404, headers: { get: () => '' }, blob: async () => ({}) };
  };

  try {
    const { createGallery } = await loadGalleryModule();
    const gallery = createGallery({
      onNotify: (msg, kind) => notices.push({ msg, kind }),
      onRefreshWork: async () => {},
      onOpenLightbox: () => {},
      onOpenStoryboardPage: (pk) => openedStoryboard.push(pk),
      onDiscussSuggestion: (text) => discussed.push(text),
    });

    // 1. No adopted pages -> work review button disabled
    gallery.render({
      work: { id: 'w-fin', project_id: null }, references: [{ id: 'r1' }], work_review: null,
      pages: [{ page_key: 'p1', display_mark: '1/2', role: 'main', adopted_candidate_id: null, candidates: [] }],
    });
    assert.equal(findElements(paneGallery, 'button').find((b) => b.dataset.workReviewBtn === '1').disabled, true);

    // 2. With 1 adopted page + 1 missing page -> button enabled, runs { force: false } with live progress bar
    gallery.render({
      work: { id: 'w-fin', project_id: null }, references: [{ id: 'r1' }], work_review: null,
      pages: [
        { page_key: 'p1', display_mark: '1/2', role: 'main', adopted_candidate_id: 'c1', stale: true, candidates: [{ id: 'c1', text_check: { decision: 'pass', summary: '一致', issues: [] } }] },
        { page_key: 'p2', display_mark: '2/2', role: 'main', adopted_candidate_id: null, stale: false, candidates: [] },
      ],
    });
    const runBtn = findElements(paneGallery, 'button').find((b) => b.dataset.workReviewBtn === '1');
    assert.equal(runBtn.disabled, false);
    const pRun = runBtn.trigger('click');
    await new Promise((r) => setTimeout(r, 0));

    assert.equal(fetchCalls[0].url, '/api/works/w-fin/work-review/run');
    assert.deepEqual(fetchCalls[0].body, { force: false });
    const liveBar = findElements(paneGallery).find((n) => n.dataset.workReviewLive === '1');
    assert.ok(liveBar, 'must show .page-live-bar while work review runs');
    gallery.updateChatProgress({ work_id: 'w-fin', kind: 'work_review', phase: 'reviewing', message: '正在核查 1 张真实成稿图' });
    assert.ok(liveBar.textContent.includes('整篇成稿复核：正在核查 1 张真实成稿图'));

    resolveRun(partialReview);
    await pRun;

    // 3. Result card renders verdict, coherence, intent, visual pills + honest real-image coverage & missing/stale disclosures
    const card = findElements(paneGallery).find((n) => n.dataset.workReviewCard === '1');
    assert.ok(card, 'must render data-work-review-card="1"');
    assert.equal(findElements(card).find((n) => n.dataset.workReviewVerdict === 'suggest_changes').textContent, '建议关注以下问题');
    assert.equal(findElements(card).find((n) => n.dataset.workReviewCoherence === 'pass').textContent, '叙事连贯');
    assert.equal(findElements(card).find((n) => n.dataset.workReviewIntent === 'drifted').textContent, '疑似偏离意图');
    assert.equal(findElements(card).find((n) => n.dataset.workReviewVisual === 'needs_attention').textContent, '视觉需关注');
    assert.ok(!/\/100|得分|评分/.test(card.textContent), 'must not display numeric scores');

    const covBox = findElements(card).find((n) => n.dataset.workReviewCoverage === '1');
    assert.ok(covBox.textContent.includes('已看真实成稿图 1 / 2 页'));
    assert.ok(findElements(covBox).find((n) => n.dataset.workReviewMissing === '1').textContent.includes('p2'));
    assert.ok(findElements(covBox).find((n) => n.dataset.workReviewStalePages === '1').textContent.includes('p1'));

    // Card stays visible in reader mode too, and actions work: locateGalleryPage, openStoryboardPage, discussWorkIssue
    await findElements(paneGallery, 'button').find((b) => b.dataset.galleryMode === 'reader').trigger('click');
    const readerCard = findElements(paneGallery).find((n) => n.dataset.workReviewCard === '1');
    assert.ok(readerCard, 'work review card must stay visible in reader mode');
    const p1Reader = findElements(paneGallery, 'article').find((a) => a.dataset.readerPage === 'p1');
    await findElements(readerCard, 'button').find((b) => b.dataset.locateGalleryPage === 'p1').trigger('click');
    assert.equal(p1Reader.scrolledIntoView, 1);
    await findElements(readerCard, 'button').find((b) => b.dataset.openStoryboardPage === 'p1').trigger('click');
    assert.deepEqual(openedStoryboard, ['p1']);
    await findElements(readerCard, 'button').find((b) => b.dataset.discussWorkIssue === 'fin-iss-1').trigger('click');
    assert.equal(discussed.length, 1);
    assert.ok(discussed[0].includes('整篇成稿复核') && discussed[0].includes('意图画丢'));

    // 4. Dismiss hides card; clicking top button again reuses valid review and reopens card
    await findElements(readerCard, 'button').find((b) => b.dataset.workReviewDismiss === '1').trigger('click');
    assert.equal(findElements(paneGallery).find((n) => n.dataset.workReviewCard === '1'), undefined);

    nextResp = { ...partialReview, reused: true };
    await findElements(paneGallery, 'button').find((b) => b.dataset.workReviewBtn === '1').trigger('click');
    assert.ok(findElements(paneGallery).find((n) => n.dataset.workReviewCard === '1'));
    assert.ok(notices.at(-1).msg.includes('已复用'));

    // 5. Rerun sends { force: true } and renders pass green box
    nextResp = passReview;
    await findElements(paneGallery, 'button').find((b) => b.dataset.workReviewRerun === '1').trigger('click');
    assert.deepEqual(fetchCalls.at(-1).body, { force: true });
    assert.ok(findElements(paneGallery).find((n) => n.dataset.workReviewPass === '1'));

    // 6. Stale banner renders stale_reasons clearly
    gallery.render({
      work: { id: 'w-fin', project_id: null }, references: [{ id: 'r1' }],
      work_review: { ...passReview, stale: true, stale_reasons: ['已采用画稿版本已变更', '分镜已更新'] },
      pages: [
        { page_key: 'p1', display_mark: '1/2', role: 'main', adopted_candidate_id: 'c1', candidates: [{ id: 'c1' }] },
        { page_key: 'p2', display_mark: '2/2', role: 'main', adopted_candidate_id: 'c2', candidates: [{ id: 'c2' }] },
      ],
    });
    const staleBanner = findElements(paneGallery).find((n) => n.dataset.workReviewStale === '1');
    assert.ok(staleBanner && staleBanner.textContent.includes('已采用画稿版本已变更、分镜已更新'));

    // Zero inline style
    for (const node of findElements(paneGallery)) {
      assert.equal(node.getAttribute('style'), null, `work-review node <${node.tag}> must not carry inline style`);
    }

    // 7. Switching work resets review card and dismiss state
    gallery.render({
      work: { id: 'w-other', project_id: null }, references: [{ id: 'r1' }], work_review: null,
      pages: [{ page_key: 'p1', display_mark: '1/1', role: 'main', adopted_candidate_id: null, candidates: [] }],
    });
    assert.equal(findElements(paneGallery).find((n) => n.dataset.workReviewCard === '1'), undefined);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('chat.js discussion focus switch, stream marker hiding, research notes append/dedup, fallback bar, and mutual exclusion', async () => {
  let savedMaterials = '已有笔记：主线问题';
  let failMatPut = false;
  await withChatHarness({
    withFocusBar: true,
    onFetch: (method, url, body) => {
      if (method === 'PUT' && url.endsWith('/materials')) {
        if (failMatPut) return jsonResp({ error: '保存参考材料失败' }, 500);
        savedMaterials = String(body?.text || '').trim();
        return jsonResp({ id: 'w1', materials: savedMaterials });
      }
      return jsonResp({ ok: true });
    },
  }, async ({ chat, els, calls, notices, byClass }) => {
    const focusBtns = () => findElements(els.composerFocusBar, 'button');
    const getFocusBtn = (mode) => focusBtns().find((b) => b.dataset.focusMode === mode);
    const defaultPh = els.composerInput.placeholder;

    // 1. Default focus bar renders 4 modes with auto pressed
    assert.equal(els.composerFocusBar.hidden, false);
    assert.deepEqual(focusBtns().map((b) => b.dataset.focusMode), ['auto', 'topic', 'research', 'structure']);
    assert.equal(getFocusBtn('auto').getAttribute('aria-pressed'), 'true');
    assert.ok(els.composerFocusBar.textContent.includes('按进度推进'));

    // 2. Switching to topic & research updates aria-pressed, hint, placeholder, and request payload
    chat.render({ work: { id: 'w1', title: '未命名主题', materials: savedMaterials, composer_draft: '' }, messages: [] });
    await getFocusBtn('topic').trigger('click');
    assert.equal(getFocusBtn('topic').getAttribute('aria-pressed'), 'true');
    assert.ok(els.composerInput.placeholder.includes('收敛主选题'));

    els.composerInput.value = '还没定好角度，帮我梳理下';
    await els.composerInput.trigger('input');
    await els.sendDiscussBtn.trigger('click');
    const topicCall = calls.find((c) => c.method === 'POST' && c.url === '/api/works/w1/messages');
    assert.equal(topicCall.body.discussion_focus, 'topic');

    // Focus stays locked until user switches it
    assert.equal(getFocusBtn('topic').getAttribute('aria-pressed'), 'true');

    // 3. Mutual exclusion with attachCandidate & startPublicationDiscussion
    chat.attachCandidate({ pageKey: 'p1', candidateId: 'c1', displayMark: '1/2', versionLabel: '版本 1' });
    assert.equal(els.composerFocusBar.hidden, true);
    assert.equal(els.composerInput.placeholder, defaultPh);
    const rmAttBtn = findElements(els.composerAttachment, 'button').find((b) => b.textContent === '移除');
    await rmAttBtn.trigger('click');
    assert.equal(els.composerFocusBar.hidden, false);
    assert.ok(els.composerInput.placeholder.includes('收敛主选题'));

    chat.startPublicationDiscussion({ mode: 'discuss' });
    assert.equal(els.composerFocusBar.hidden, true);
    const closePubBtn = findElements(els.composerPubHint, 'button').find((b) => b.textContent === '关闭');
    await closePubBtn.trigger('click');
    assert.equal(els.composerFocusBar.hidden, false);

    // 4. Streaming delta hides [[RESEARCH_NOTES: ...]] and partial prefixes
    chat.appendDelta('w1', '查证结论：Redis 缓存穿透需要布隆过滤器。\n[[RES');
    await new Promise((r) => setTimeout(r, 25));
    assert.ok(els.messages.textContent.includes('查证结论：Redis 缓存穿透需要布隆过滤器。'));
    assert.ok(!els.messages.textContent.includes('[[RES'));
    chat.appendDelta('w1', 'EARCH_NOTES: {"title":"缓存要点","notes":"- 穿透\\n- 击穿"}]]');
    await new Promise((r) => setTimeout(r, 25));
    assert.ok(!els.messages.textContent.includes('RESEARCH_NOTES'));
    chat.clearStream();

    // 5. Research notes card + fallback research bar render and append to materials with dedup & error preservation
    chat.render({
      work: { id: 'w1', title: '缓存原理', materials: savedMaterials, composer_draft: '' },
      messages: [
        { id: 1, role: 'user', content: '查下缓存穿透案例', meta: { discussion_focus: 'research' } },
        {
          id: 2, role: 'assistant', content: '已查证核心要点。',
          meta: {
            discussion_focus: 'research',
            used_search: true,
            research_notes: { title: '缓存穿透要点', notes: '- 不存在的键会直击数据库\n- 可用空值缓存或布隆过滤器' },
          },
        },
        {
          id: 3, role: 'assistant', content: '补充来源：RFC 9111 HTTP 缓存规范。',
          meta: { used_search: true },
        },
      ],
    });
    assert.ok(byClass(els.messages, 'msg-attachment').some((n) => n.textContent === '讨论重点：查资料'));
    const card = findElements(els.messages).find((n) => n.dataset.researchCard === '1');
    assert.ok(card && card.textContent.includes('缓存穿透要点') && card.textContent.includes('已联网查证'));
    const fallbackBar = findElements(els.messages).find((n) => n.dataset.researchFallback === '1');
    assert.ok(fallbackBar && fallbackBar.textContent.includes('把本条整理追加到参考材料'));

    // Open materials drawer button opens #materialsDrawer
    await findElements(card, 'button').find((b) => b.dataset.openMaterials === '1').trigger('click');
    assert.equal(els.materialsDrawer.open, true);

    // Failed append preserves existing materialsInput untouched
    failMatPut = true;
    const cardAppendBtn = findElements(card, 'button').find((b) => b.dataset.appendMaterials === '1');
    await cardAppendBtn.trigger('click');
    assert.equal(els.materialsInput.value, savedMaterials);
    assert.equal(cardAppendBtn.disabled, false);
    assert.equal(notices.at(-1).kind, 'error');

    // Successful append merges into existing materials and locks button as saved
    failMatPut = false;
    await cardAppendBtn.trigger('click');
    assert.ok(els.materialsInput.value.includes('已有笔记：主线问题'));
    assert.ok(els.materialsInput.value.includes('【缓存穿透要点】'));
    assert.ok(els.materialsInput.value.includes('布隆过滤器'));
    assert.equal(cardAppendBtn.disabled, true);
    assert.equal(cardAppendBtn.textContent, '已存入参考材料');

    // Manually clearing materialsInput re-enables the append button
    els.materialsInput.value = '';
    await els.materialsInput.trigger('input');
    assert.equal(cardAppendBtn.disabled, false);
    assert.equal(cardAppendBtn.textContent, '追加到本篇参考材料');

    // Fallback bar appends assistant content cleanly
    const fbAppendBtn = findElements(fallbackBar, 'button').find((b) => b.dataset.appendMaterials === '1');
    await fbAppendBtn.trigger('click');
    assert.equal(els.materialsInput.value, '补充来源：RFC 9111 HTTP 缓存规范。');
    assert.equal(fbAppendBtn.disabled, true);
    assert.equal(fbAppendBtn.textContent, '已存入参考材料');

    // 6. Switching to another work resets focus back to auto
    await getFocusBtn('research').trigger('click');
    assert.equal(getFocusBtn('research').getAttribute('aria-pressed'), 'true');
    chat.render({ work: { id: 'w2', title: '另一篇', materials: '', composer_draft: '' }, messages: [] });
    assert.equal(getFocusBtn('auto').getAttribute('aria-pressed'), 'true');
    assert.equal(els.composerInput.placeholder, defaultPh);
  });
});

test('chat.js message copy, inline edit, retry/regenerate, truncate confirmation, stopped badge, and stop button', async () => {
  const confirms = [];
  let confirmAnswer = false;
  let slowDiscuss = null;
  const copied = [];
  const prevNav = globalThis.navigator;
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: { clipboard: { writeText: async (t) => { copied.push(t); } } },
  });

  try {
    await withChatHarness({
      withFocusBar: true,
      withStopBtn: true,
      onConfirm: async (title, msg) => { confirms.push({ title, msg }); return confirmAnswer; },
      onFetch: async (method, url) => {
        if (method === 'POST' && url.endsWith('/messages') && slowDiscuss) return slowDiscuss.promise;
        if (method === 'POST' && url.endsWith('/discussion/cancel')) {
          slowDiscuss?.resolve(jsonResp({ user_message: { id: 9, role: 'user', content: '慢速发问' }, assistant_message: null, title: '测试', stopped: true }));
          return jsonResp({ cancelled: true, task_id: 't-1' });
        }
        return jsonResp({ user_message: { id: 1, role: 'user', content: '新内容' }, assistant_message: { id: 10, role: 'assistant', content: '新回复' }, title: '测试', deleted_count: 1, stopped: false });
      },
    }, async ({ chat, els, calls, notices }) => {
      const sampleMsgs = [
        { id: 1, role: 'user', content: '第一轮原始问题', meta: { discussion_focus: 'topic' } },
        { id: 2, role: 'assistant', content: '第一轮助手回复', meta: { discussion_focus: 'topic' } },
        { id: 3, role: 'user', content: '第二轮追问', meta: null },
        { id: 4, role: 'assistant', content: '半截已停回复', meta: { stopped: true } },
        { id: 5, role: 'user', content: '整理发布文案', meta: { publication_request: true } },
        { id: 6, role: 'assistant', content: '发布文案候选汇总', meta: { publication_result: { titles: 2 } } },
      ];
      chat.render({ work: { id: 'w1', title: '测试', materials: '', composer_draft: '' }, messages: sampleMsgs });

      // 1. Copy works on user/assistant messages; publication records expose copy only (no edit/retry)
      const copy1 = findElements(els.messages, 'button').find((b) => b.dataset.msgCopy === '1');
      await copy1.trigger('click');
      assert.deepEqual(copied, ['第一轮原始问题']);
      assert.equal(copy1.textContent, '已复制');

      assert.ok(findElements(els.messages, 'button').find((b) => b.dataset.msgCopy === '5'));
      assert.equal(findElements(els.messages, 'button').find((b) => b.dataset.msgEdit === '5'), undefined);
      assert.equal(findElements(els.messages, 'button').find((b) => b.dataset.msgRetry === '6'), undefined);

      // Stopped badge renders on stopped assistant message
      assert.ok(els.messages.textContent.includes('已停止'));

      // 2. Inline edit opens on turn 1, disables submit on empty text, cancels cleanly on Escape
      await findElements(els.messages, 'button').find((b) => b.dataset.msgEdit === '1').trigger('click');
      const editInput = findElements(els.messages, 'textarea').find((n) => n.dataset.msgEditInput === '1');
      const editFocus = findElements(els.messages, 'select').find((n) => n.dataset.msgEditFocus === '1');
      const editSubmit = findElements(els.messages, 'button').find((b) => b.dataset.msgEditSubmit === '1');
      assert.equal(editInput.value, '第一轮原始问题');
      assert.equal(editFocus.value, 'topic');

      editInput.value = '   ';
      await editInput.trigger('input');
      assert.equal(editSubmit.disabled, true);
      // Unrelated syncButtons (e.g. composer input) must NOT re-enable empty submit button
      await els.composerInput.trigger('input');
      assert.equal(editSubmit.disabled, true);

      // Update text & focus -> multi-turn confirm declined keeps editor open
      editInput.value = '修改后的第一轮：查下资料';
      await editInput.trigger('input');
      editFocus.value = 'research';
      await editFocus.trigger('change');
      assert.equal(editSubmit.disabled, false);

      confirmAnswer = false;
      await editSubmit.trigger('click');
      assert.equal(confirms.length, 1);
      assert.ok(confirms[0].msg.includes('5 条后续对话'));
      assert.equal(calls.filter((c) => c.url.includes('/edit')).length, 0);
      assert.ok(findElements(els.messages).find((n) => n.dataset.msgEditor === '1'));

      // Confirm accepted -> POST /messages/1/edit with updated text and discussion_focus
      confirmAnswer = true;
      await editSubmit.trigger('click');
      const editCall = calls.find((c) => c.url === '/api/works/w1/messages/1/edit');
      assert.ok(editCall);
      assert.deepEqual(editCall.body, { text: '修改后的第一轮：查下资料', discussion_focus: 'research' });

      // 3. Retry last assistant message does NOT prompt confirm and preserves original focus without being hijacked by composer focus bar
      chat.render({
        work: { id: 'w1', title: '测试', materials: '', composer_draft: '' },
        messages: [
          { id: 1, role: 'user', content: '最后一轮提问', meta: { discussion_focus: 'research' } },
          { id: 2, role: 'assistant', content: '最后一轮回答', meta: { stopped: true, discussion_focus: 'research' } },
        ],
      });
      await findElements(els.composerFocusBar, 'button').find((b) => b.dataset.focusMode === 'topic').trigger('click');
      const prevConfirms = confirms.length;
      await findElements(els.messages, 'button').find((b) => b.dataset.msgRetry === '2').trigger('click');
      assert.equal(confirms.length, prevConfirms, 'retrying last turn must not prompt confirmation');
      const retryCall = calls.find((c) => c.url === '/api/works/w1/messages/2/retry');
      assert.deepEqual(retryCall.body, {});

      // 4. In-flight discussion exposes #stopDiscussBtn and activity bar stop button -> cancel returns stopped=True gracefully
      slowDiscuss = deferred();
      els.composerInput.value = '慢速发问';
      await els.composerInput.trigger('input');
      const runP = els.sendDiscussBtn.trigger('click');
      await new Promise((r) => setTimeout(r, 10));
      assert.equal(els.stopDiscussBtn.hidden, false);
      assert.ok(findElements(els.chatActivityBar, 'button').find((b) => b.dataset.stopDiscuss === '1'));
      await els.stopDiscussBtn.trigger('click');
      await runP;
      assert.ok(calls.some((c) => c.method === 'POST' && c.url === '/api/works/w1/discussion/cancel'));
      assert.equal(els.stopDiscussBtn.hidden, true);
      assert.equal(els.composerInput.value, '', 'stopping a reply must not restore input as an error');
      assert.equal(notices.at(-1).kind, 'info');
      assert.ok(notices.at(-1).msg.includes('已停止本次回复'));
    });
  } finally {
    Object.defineProperty(globalThis, 'navigator', { configurable: true, value: prevNav });
  }
});

test('chat.js stops in-flight storyboard generation, restores active_chat_ops, and distills rule_suggestion cards', async () => {
  let sbGate = null;
  await withChatHarness({
    onFetch: async (method, url) => {
      if (method === 'POST' && url.endsWith('/storyboard/generate') && sbGate) return sbGate.promise;
      if (method === 'POST' && url.endsWith('/chat-ops/cancel')) {
        sbGate?.resolve(jsonResp({ stopped: true, kind: 'storyboard' }));
        return jsonResp({ cancelled: true, task_id: 'sb-t1' });
      }
      if (method === 'POST' && url === '/api/craft-rules') {
        return jsonResp({ action: 'created', rule: { id: 'r_dist_1', title: '越肩不硬画手', content: '近距离越肩默认不画双手。', scope: 'all' } });
      }
      return jsonResp({});
    },
  }, async ({ chat, els, calls, notices }) => {
    // 1. Stop in-flight storyboard generation preserves composer draft and shows info notice
    chat.render({
      work: { id: 'w1', title: '分镜停止测试', materials: '资料', composer_draft: '保留草稿' },
      messages: [{
        id: 11, role: 'assistant', content: '建议沉淀规则。',
        meta: { rule_suggestion: { title: '越肩不硬画手', content: '近距离越肩默认不画双手。', scope: 'all' } },
      }],
      active_chat_ops: [],
    });
    els.composerInput.value = '保留草稿';
    sbGate = deferred();
    const genP = els.generateStoryboardBtn.trigger('click');
    await new Promise((r) => setTimeout(r, 10));
    const stopBtn = findElements(els.chatActivityBar, 'button').find((b) => b.dataset.stopActivity === '1');
    assert.ok(stopBtn, 'storyboard activity bar must expose stop button');
    assert.equal(stopBtn.dataset.stopActivityKind, 'storyboard');
    await stopBtn.trigger('click');
    await genP;
    const cancelCall = calls.find((c) => c.url === '/api/works/w1/chat-ops/cancel');
    assert.ok(cancelCall);
    assert.deepEqual(cancelCall.body, { kind: 'storyboard' });
    assert.equal(els.composerInput.value, '保留草稿');
    assert.equal(notices.at(-1).kind, 'info');

    // 2. Restore activity bar from detail.active_chat_ops on render/reload
    chat.render({
      work: { id: 'w1', title: '分镜停止测试', materials: '资料', composer_draft: '保留草稿' },
      messages: [{
        id: 11, role: 'assistant', content: '建议沉淀规则。',
        meta: { rule_suggestion: { title: '越肩不硬画手', content: '近距离越肩默认不画双手。', scope: 'all' } },
      }],
      active_chat_ops: [{ task_id: 'sb-reload-1', kind: 'storyboard', phase: 'thinking', message: '正在构思分镜结构…' }],
    });
    const restoredStop = findElements(els.chatActivityBar, 'button').find((b) => b.dataset.stopActivityKind === 'storyboard');
    assert.ok(restoredStop, 'activity bar must restore from detail.active_chat_ops');
    assert.ok(els.chatActivityBar.textContent.includes('正在构思分镜结构'));

    // 3. Rule suggestion card defaults to full read mode, message actions sit ABOVE card, edit + independent copy rule + save
    const copiedTexts = [];
    const prevNav = globalThis.navigator;
    Object.defineProperty(globalThis, 'navigator', {
      configurable: true,
      value: { clipboard: { writeText: async (t) => { copiedTexts.push(t); } } },
    });
    try {
      const msgArticle = findElements(els.messages, 'article').find((n) => n.dataset.msgId === '11');
      assert.ok(msgArticle);
      const bodyIdx = msgArticle.childNodes.findIndex((c) => c.className && c.className.includes('body'));
      const actionsIdx = msgArticle.childNodes.findIndex((c) => c.className && c.className.includes('msg-actions'));
      const cardIdx = msgArticle.childNodes.findIndex((c) => c.dataset?.ruleSuggestionCard);
      assert.ok(bodyIdx >= 0 && actionsIdx > bodyIdx && cardIdx > actionsIdx, 'message actions must render between body and rule card');

      const card = msgArticle.childNodes[cardIdx];
      assert.equal(findElements(card, 'textarea').length, 0, 'read mode must not render clipped textarea');
      assert.ok(findElements(card).some((n) => n.dataset?.ruleSuggestTitleView === '11' && n.textContent === '越肩不硬画手'));
      assert.ok(findElements(card).some((n) => n.dataset?.ruleSuggestContentView === '11' && n.textContent === '近距离越肩默认不画双手。'));

      // Toggle edit mode, modify title/content/scope, copy rule independently, then save edited content
      await findElements(card, 'button').find((b) => b.dataset.editRuleSuggestion === '11').trigger('click');
      const cardEdit = findElements(els.messages).find((n) => n.dataset.ruleSuggestionCard === '11');
      const titleInp = findElements(cardEdit, 'input').find((n) => n.dataset.ruleSuggestTitle === '11');
      const scopeSel = findElements(cardEdit, 'select').find((n) => n.dataset.ruleSuggestScope === '11');
      const contentTa = findElements(cardEdit, 'textarea').find((n) => n.dataset.ruleSuggestContent === '11');
      assert.ok(titleInp && scopeSel && contentTa);
      titleInp.value = '越肩镜头留白';
      await titleInp.trigger('input');
      scopeSel.value = 'storyboard_review';
      await scopeSel.trigger('change');
      contentTa.value = '近距离越肩默认把双手留在画外。';
      await contentTa.trigger('input');

      const copyRuleBtn = findElements(cardEdit, 'button').find((b) => b.dataset.copyRuleSuggestion === '11');
      await copyRuleBtn.trigger('click');
      assert.equal(copyRuleBtn.textContent, '已复制规则');
      assert.deepEqual(copiedTexts, ['【越肩镜头留白】（分镜与复核）\n近距离越肩默认把双手留在画外。']);

      const saveGlobalBtn = findElements(cardEdit, 'button').find((b) => b.dataset.saveRuleGlobal);
      const saveProjBtn = findElements(cardEdit, 'button').find((b) => b.dataset.saveRuleProject);
      assert.ok(saveGlobalBtn);
      assert.equal(saveProjBtn, undefined, 'standalone work without project must not show project save button');
      await saveGlobalBtn.trigger('click');
      const ruleCall = calls.find((c) => c.method === 'POST' && c.url === '/api/craft-rules');
      assert.ok(ruleCall);
      assert.equal(ruleCall.body.target, 'global');
      assert.equal(ruleCall.body.title, '越肩镜头留白');
      assert.equal(ruleCall.body.content, '近距离越肩默认把双手留在画外。');
      assert.equal(ruleCall.body.scope, 'storyboard_review');
      assert.equal(ruleCall.body.source, 'distilled');
      assert.equal(saveGlobalBtn.disabled, true);
    } finally {
      Object.defineProperty(globalThis, 'navigator', { configurable: true, value: prevNav });
    }
    chat.render({
      work: { id: 'w1', title: '分镜停止测试', materials: '资料', composer_draft: '保留草稿' },
      messages: [],
      active_chat_ops: [],
    });
  });
});

test('storyboard.js pilot-first banner, history restore, and live stop buttons for rewrite and narrative review', async () => {
  class SbEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.open = false;
      this.scrollTop = 0;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new SbEl(3, n) : n); }
    appendChild(child) { child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) {
      const i = this.childNodes.indexOf(child);
      if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; }
      return child;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, preventDefault() {}, ...ev }); }
    querySelector(sel) {
      const m = sel.match(/^\[data-([a-z-]+)(?:="([^"]*)")?\]$/);
      if (!m) return null;
      const key = m[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      return findElements(this).find((n) => (m[2] !== undefined ? n.dataset[key] === m[2] : Object.prototype.hasOwnProperty.call(n.dataset, key))) || null;
    }
    querySelectorAll() { return []; }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SbEl(3, String(v))]; }
  }

  const paneSb = new SbEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const calls = [];
  const notices = [];
  const confirms = [];
  const spec = {
    title: '试水与历史回滚', subtitle: '', footer: '', core_question: '', art_direction: '',
    title_display: 'first_page', subtitle_display: 'page_override', characters: [],
    pages: [
      { page_key: 'p1', role: 'main', purpose: '第1页', layout: '', title: '', subtitle: '', page_label: '', footer: '', panels: [{ action: 'a', composition: '', dialogue: [], caption: '', interface_label: '', screen_text: '', code: '', diagram: {} }] },
      { page_key: 'p2', role: 'main', purpose: '第2页', layout: '', title: '', subtitle: '', page_label: '', footer: '', panels: [{ action: 'b', composition: '', dialogue: [], caption: '', interface_label: '', screen_text: '', code: '', diagram: {} }] },
      { page_key: 'p3', role: 'main', purpose: '第3页', layout: '', title: '', subtitle: '', page_label: '', footer: '', panels: [{ action: 'c', composition: '', dialogue: [], caption: '', interface_label: '', screen_text: '', code: '', diagram: {} }] },
    ],
  };

  globalThis.document = {
    getElementById: (id) => (id === 'paneStoryboard' ? paneSb : null),
    createElement: (tag) => new SbEl(1, tag),
    createTextNode: (text) => new SbEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ method, url, body });
    if (method === 'POST' && url.endsWith('/draw')) return jsonResp({ id: 'j-pilot' });
    if (method === 'POST' && url.endsWith('/storyboard/restore')) {
      return jsonResp({ revision: 3, spec, history: [{ revision: 3, created_at: '2026-12-19T00:00:00Z', page_count: 3, title: spec.title }] });
    }
    if (method === 'POST' && url.endsWith('/chat-ops/cancel')) return jsonResp({ cancelled: true, task_id: 'op-1' });
    return jsonResp({});
  };

  try {
    const { createStoryboard } = await import(buildModuleDataUrl('storyboard.js', new Map(), `sb-new-${Date.now()}`));
    const sb = createStoryboard({
      onNotify: (msg, kind) => notices.push({ msg, kind }),
      onRefreshWork: async () => {},
      onDrawStarted: () => {},
      onConfirm: async (t, m) => { confirms.push({ t, m }); return true; },
    });

    const baseDetail = {
      work: { id: 'w-sb', title: '试水与历史回滚', project_id: null },
      references: [],
      storyboard: {
        revision: 2, spec,
        history: [
          { revision: 2, created_at: '2026-12-19T00:02:00Z', page_count: 3, title: '第二版' },
          { revision: 1, created_at: '2026-12-19T00:01:00Z', page_count: 3, title: '第一版' },
        ],
      },
      pages: spec.pages.map((p) => ({ page_key: p.page_key, display_mark: '1/3', candidates: [] })),
      active_job: null,
      active_chat_ops: [
        { task_id: 'rw-1', kind: 'rewrite', page_key: 'p1', phase: 'thinking', message: '正在改写第1页…' },
        { task_id: 'nr-1', kind: 'narrative_review', phase: 'thinking', message: '正在盲读分镜…' },
      ],
    };
    sb.render(baseDetail);

    // 1. Pilot-first banner appears when >=3 pages, 0 refs, 0 candidates -> clicking draws only p1
    const pilot = findElements(paneSb).find((n) => n.dataset.pilotGuide === '1');
    assert.ok(pilot, 'pilot-first banner must show when pages>=3, 0 refs, 0 candidates');
    const pilotBtn = findElements(pilot, 'button').find((b) => b.textContent.includes('先只画第 1 页试水'));
    assert.ok(pilotBtn);
    await pilotBtn.trigger('click');
    const drawCall = calls.find((c) => c.method === 'POST' && c.url === '/api/works/w-sb/draw');
    assert.deepEqual(drawCall.body.page_keys, ['p1']);
    assert.ok(drawCall.body.request_id);

    // 2. Stop buttons restored from active_chat_ops for rewrite and narrative_review
    const stopRw = findElements(paneSb, 'button').find((b) => b.dataset.stopRewrite === '1');
    const stopNr = findElements(paneSb, 'button').find((b) => b.dataset.stopNarrative === '1');
    assert.ok(stopRw, 'rewrite stop button must restore from active_chat_ops');
    assert.ok(stopNr, 'narrative review stop button must restore from active_chat_ops');
    await stopRw.trigger('click');
    await stopNr.trigger('click');
    const cancelKinds = calls.filter((c) => c.url.endsWith('/chat-ops/cancel')).map((c) => c.body.kind);
    assert.deepEqual(cancelKinds, ['rewrite', 'narrative_review']);

    // 3. Storyboard history drawer & restore rev 1
    const histDrawer = findElements(paneSb).find((n) => n.dataset.sbHistory === '1');
    assert.ok(histDrawer);
    const restoreBtn = findElements(histDrawer, 'button').find((b) => b.dataset.sbRestore === '1');
    assert.ok(restoreBtn);
    await restoreBtn.trigger('click');
    const restoreCall = calls.find((c) => c.method === 'POST' && c.url === '/api/works/w-sb/storyboard/restore');
    assert.deepEqual(restoreCall.body, { revision: 1 });

    // 4. Hidden when candidate or reference exists
    sb.render({ ...baseDetail, references: [{ id: 'ref-1' }], active_chat_ops: [] });
    assert.equal(findElements(paneSb).find((n) => n.dataset.pilotGuide === '1'), undefined);
    // 4b. Rewrite input draft survives same-work refresh and clears on work switch
    const rwInput = findElements(paneSb, 'input').find((n) => n.attrs['aria-label'] === '重写 p1 要求');
    assert.ok(rwInput);
    rwInput.value = '保留未提交改写说明';
    await rwInput.trigger('input');
    sb.render({ ...baseDetail, references: [{ id: 'ref-1' }], active_chat_ops: [] });
    assert.equal(findElements(paneSb, 'input').find((n) => n.attrs['aria-label'] === '重写 p1 要求').value, '保留未提交改写说明');
    sb.render({ ...baseDetail, work: { id: 'w-other', title: '切换作品', project_id: null }, references: [{ id: 'ref-1' }], active_chat_ops: [] });
    assert.equal(findElements(paneSb, 'input').find((n) => n.attrs['aria-label'] === '重写 p1 要求').value, '');
    sb.render({
      ...baseDetail,
      pages: [{ page_key: 'p1', display_mark: '1/3', candidates: [{ id: 'c1' }] }, ...baseDetail.pages.slice(1)],
      active_chat_ops: [],
    });
    assert.equal(findElements(paneSb).find((n) => n.dataset.pilotGuide === '1'), undefined);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('gallery.js and publication.js restore active_chat_ops and trigger /chat-ops/cancel on stop click', async () => {
  class SimpleEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = {};
      this.value = '';
      this.disabled = false;
      this.hidden = false;
      this.scrollTop = 0;
    }
    get firstChild() { return this.childNodes[0] || null; }
    get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
    append(...nodes) { for (const n of nodes) this.appendChild(typeof n === 'string' ? new SimpleEl(3, n) : n); }
    appendChild(child) { child.parentNode = this; this.childNodes.push(child); return child; }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) { this.childNodes.splice(i, 1); child.parentNode = null; } return child; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, ...ev }); }
    querySelector(sel) {
      const m = sel.match(/^\[data-([a-z-]+)(?:="([^"]*)")?\]$/);
      if (!m) return null;
      const key = m[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      return findElements(this).find((n) => (m[2] !== undefined ? n.dataset[key] === m[2] : Object.prototype.hasOwnProperty.call(n.dataset, key))) || null;
    }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SimpleEl(3, String(v))]; }
  }

  const paneGallery = new SimpleEl(1, 'div');
  const panePub = new SimpleEl(1, 'div');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const calls = [];

  globalThis.document = {
    getElementById: (id) => (id === 'paneGallery' ? paneGallery : id === 'panePublication' ? panePub : null),
    createElement: (tag) => new SimpleEl(1, tag),
    createTextNode: (text) => new SimpleEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ method, url, body });
    return jsonResp({ cancelled: true, task_id: 't-stop' });
  };

  try {
    const { createGallery } = await import(buildModuleDataUrl('gallery.js', new Map(), `gal-stop-${Date.now()}`));
    const { createPublication } = await import(buildModuleDataUrl('publication.js', new Map(), `pub-stop-${Date.now()}`));
    const gallery = createGallery({ onNotify: () => {}, onRefreshWork: async () => {}, onOpenLightbox: () => {} });
    const pub = createPublication({ onNotify: () => {}, onRefreshWork: async () => {} });

    const detail = {
      work: { id: 'w-ops', project_id: null },
      pages: [{ page_key: 'p1', display_mark: '1/1', role: 'main', image_attempts: 0, candidates: [] }],
      publication: { requirements: '', options: { titles: [], bodies: [], hashtags: [] }, selection: {} },
      active_job: null,
      active_chat_ops: [
        { task_id: 'wr-1', kind: 'work_review', phase: 'thinking', message: '正在审阅整篇成稿…' },
        { task_id: 'pub-1', kind: 'publication', phase: 'thinking', message: '正在整理发布文案…' },
      ],
    };
    gallery.render(detail);
    pub.render(detail);

    const stopWr = findElements(paneGallery, 'button').find((b) => b.dataset.stopWorkReview === '1');
    const stopPub = findElements(panePub, 'button').find((b) => b.dataset.stopPubGen === '1');
    assert.ok(stopWr, 'workReviewLive must restore stop button');
    assert.ok(stopPub, 'pubLive must restore stop button');
    await stopWr.trigger('click');
    await stopPub.trigger('click');
    assert.deepEqual(
      calls.filter((c) => c.url === '/api/works/w-ops/chat-ops/cancel').map((c) => c.body.kind),
      ['work_review', 'publication'],
    );
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});

test('settings.js renders craft_rules drawer, saves edited/added rules, and resets built-in defaults', async () => {
  class SetEl {
    constructor(nodeType, tagOrText) {
      this.nodeType = nodeType;
      this.tag = nodeType === 1 ? tagOrText.toLowerCase() : null;
      this.data = nodeType === 3 ? String(tagOrText) : null;
      this.className = '';
      this.dataset = {};
      this.attrs = {};
      this.childNodes = [];
      this.listeners = {};
      this.value = '';
      this.checked = false;
      this.disabled = false;
      this.open = false;
    }
    get firstChild() { return this.childNodes[0] || null; }
    append(...nodes) { for (const n of nodes) this.childNodes.push(typeof n === 'string' ? new SetEl(3, n) : n); }
    removeChild(child) { const i = this.childNodes.indexOf(child); if (i !== -1) this.childNodes.splice(i, 1); return child; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    async trigger(type, ev = {}) { for (const fn of this.listeners[type] || []) await fn({ target: this, preventDefault() {}, ...ev }); }
    showModal() { this.open = true; }
    close() { this.open = false; }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((c) => c.textContent).join(''); }
    set textContent(v) { this.childNodes = v === '' ? [] : [new SetEl(3, String(v))]; }
  }

  const dlg = new SetEl(1, 'dialog');
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  const putPayloads = [];

  globalThis.document = {
    getElementById: (id) => (id === 'settingsDialog' ? dlg : null),
    createElement: (tag) => new SetEl(1, tag),
    createTextNode: (text) => new SetEl(3, text),
  };
  globalThis.fetch = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    if (method === 'GET' && url === '/api/settings') {
      return jsonResp({
        revision: 2, model: '', system_prompt: 'sys', personal_prompt: '',
        enable_visual_review: false, enable_auto_repair: false, draw_concurrency: 3,
        default_title_display: 'first_page', default_subtitle_display: 'page_override', codex_path: '',
        craft_rules: [{ id: 'builtin_panel_density_aspect', title: '竖版 3～4 格', scope: 'all', enabled: true, builtin: true, source: 'builtin', content: '防止拉伸显示器。' }],
      });
    }
    if (method === 'GET' && url === '/api/runtime') return jsonResp({ build: { label: 'test' } });
    if (method === 'GET' && url === '/api/connection') return jsonResp({ ready: true, models: [] });
    if (method === 'PUT' && url === '/api/settings') {
      const body = JSON.parse(opts.body);
      putPayloads.push(body);
      return jsonResp({
        ...body, revision: putPayloads.length + 2,
        craft_rules: body.reset_craft_rules
          ? [{ id: 'builtin_panel_density_aspect', title: '竖版 3～4 格', scope: 'all', enabled: true, builtin: true, source: 'builtin', content: '防止拉伸显示器。' }]
          : body.craft_rules,
      });
    }
    return jsonResp({});
  };

  try {
    const { createSettings } = await import(buildModuleDataUrl('settings.js', new Map(), `set-cr-${Date.now()}`));
    const settings = createSettings({
      onNotify: () => {}, onConnectionLoaded: () => {}, onConnectionUpdated: async () => {}, onSettingsSaved: async () => {},
    });
    await settings.open();

    // 1. Verify draw_reasoning_effort defaults to low, add custom rule (default storyboard_review) & save
    const drawEffortSel = findElements(dlg, 'select').find((s) => s.attrs.id === 'settingsDrawReasoningEffort');
    assert.ok(drawEffortSel, 'settings must expose draw reasoning effort select');
    assert.equal(drawEffortSel.value, 'low');
    drawEffortSel.value = 'medium';
    await drawEffortSel.trigger('change');
    const addBtn = findElements(dlg, 'button').find((b) => b.textContent.includes('新增规则'));
    assert.ok(addBtn);
    await addBtn.trigger('click');
    const titleInputs = findElements(dlg, 'input').filter((n) => n.attrs.maxlength === '40');
    const contentInputs = findElements(dlg, 'textarea').filter((n) => n.attrs.maxlength === '400');
    assert.equal(titleInputs.length, 2);
    titleInputs[1].value = '自定义避坑';
    await titleInputs[1].trigger('input');
    contentInputs[1].value = '保持桌面纵深关系。';
    await contentInputs[1].trigger('input');
    await findElements(dlg, 'form')[0].trigger('submit');
    assert.equal(putPayloads.length, 1);
    assert.equal(putPayloads[0].draw_reasoning_effort, 'medium');
    assert.equal(putPayloads[0].craft_rules.length, 2);
    assert.equal(putPayloads[0].craft_rules[1].title, '自定义避坑');
    assert.equal(putPayloads[0].craft_rules[1].scope, 'storyboard_review');

    // 2. Reset built-in defaults button sends reset_craft_rules: true
    await settings.open();
    const resetBtn = findElements(dlg, 'button').find((b) => b.dataset.resetCraftRules === '1');
    assert.ok(resetBtn);
    await resetBtn.trigger('click');
    assert.equal(putPayloads.length, 2);
    assert.equal(putPayloads[1].reset_craft_rules, true);
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  }
});
