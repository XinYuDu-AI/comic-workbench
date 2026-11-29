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
  'index.html': 200,
  'style.css': 440,
  'js/api.js': 240,
  'js/markdown.js': 240,
  'js/sidebar.js': 280,
  'js/chat.js': 280,
  'js/storyboard.js': 320,
  'js/gallery.js': 390,
  'js/publication.js': 240,
  'js/settings.js': 220,
  'js/app.js': 360,
};

async function loadJsModule(filename) {
  const modPath = path.join(JS_DIR, filename);
  try {
    return await import(pathToFileURL(modPath).href);
  } catch {
    let src = fs.readFileSync(modPath, 'utf8');
    if (src.includes('./api.js')) {
      const apiSrc = fs.readFileSync(path.join(JS_DIR, 'api.js'), 'utf8');
      const apiUrl = `data:text/javascript;base64,${Buffer.from(apiSrc, 'utf8').toString('base64')}`;
      src = src.replace(/(['"])\.\/api\.js\1/g, JSON.stringify(apiUrl));
    }
    return import(`data:text/javascript;base64,${Buffer.from(src, 'utf8').toString('base64')}`);
  }
}

const loadApiModule = () => loadJsModule('api.js');
const loadMarkdownModule = () => loadJsModule('markdown.js');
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
  ];
  for (const [label, input] of cases) {
    const start = performance.now();
    const frag = renderMarkdown(input, doc);
    const elapsed = performance.now() - start;
    assert.ok(elapsed < 100, `${label} took ${elapsed.toFixed(1)}ms (expected < 100ms)`);
    assert.ok(frag.childNodes.length >= 1, `${label} should render output`);
  }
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

  const sidebarSrc = fs.readFileSync(path.join(JS_DIR, 'sidebar.js'), 'utf8');
  assert.match(sidebarSrc, /try\s*\{\s*\$\('trashError'\)\.textContent = '';\s*await api\('POST', '\/api\/trash\/restore'[\s\S]*catch\s*\(err\)\s*\{\s*\$\('trashError'\)\.textContent = err\.message;/, 'sidebar trash restore must catch and display errors');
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
