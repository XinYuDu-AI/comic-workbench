const ESCAPABLE = new Set(['\\', '`', '*', '_', '[', ']', '(', ')']);
const SAFE_URL_RE = /^https?:\/\/[^\s\u0000-\u001f\u007f]+$/i;
const FENCE_RE = /^[ \t]*(`{3,})([^`]*)$/;
const HEADING_RE = /^[ \t]*(#{1,4})[ \t]+(\S.*)$/;
const QUOTE_RE = /^[ \t]*>[ \t]?(.*)$/;
const UL_RE = /^[ \t]*[-*+][ \t]+(.*)$/;
const OL_RE = /^[ \t]*\d+\.[ \t]+(.*)$/;
const MAX_DEPTH = 6, id = (x) => x, getPos = (x) => x.pos;

function countRun(str, pos, ch) {
  let end = pos;
  while (end < str.length && str[end] === ch) end += 1;
  return end - pos;
}

function upperBound(arr, target, keyFn = id) {
  let lo = 0, hi = arr.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (keyFn(arr[mid]) <= target) lo = mid + 1; else hi = mid; }
  return lo;
}

function findCodeEnd(after, ticks, ticksIdx) {
  const list = ticksIdx.get(ticks), idx = list ? upperBound(list, after - 1) : -1;
  return idx !== -1 && idx < list.length ? list[idx] : -1;
}

function skipCodeSpan(str, pos, ticksIdx) {
  const ticks = countRun(str, pos, '`'), close = findCodeEnd(pos + ticks, ticks, ticksIdx);
  return (close === -1 ? pos : close) + ticks;
}

function buildIndex(str) {
  const ticksIdx = new Map();
  for (let i = 0; i < str.length;) {
    if (str[i] !== '`') { i += 1; continue; }
    const len = countRun(str, i, '`');
    let list = ticksIdx.get(len);
    if (!list) ticksIdx.set(len, (list = []));
    list.push(i); i += len;
  }
  const parenMatch = new Map(), pStack = [];
  for (let i = 0; i < str.length;) {
    const ch = str[i];
    if (ch === '\\') { i += 2; continue; }
    if (ch === '(') pStack.push(i);
    else if (ch === ')' && pStack.length) parenMatch.set(pStack.pop(), i);
    i += 1;
  }
  const bracketMatch = new Map(), bStack = [];
  const singleStars = [], closeSingle = [], closeTriple = [], closeMulti = [];
  for (let i = 0; i < str.length;) {
    const ch = str[i];
    if (ch === '\\' && i + 1 < str.length && ESCAPABLE.has(str[i + 1])) { i += 2; continue; }
    if (ch === '`') { i = skipCodeSpan(str, i, ticksIdx); continue; }
    if (ch === '[') { bStack.push(i); i += 1; continue; }
    if (ch === ']' && bStack.length) {
      bracketMatch.set(bStack.pop(), i);
      if (!bStack.length && str[i + 1] === '(' && parenMatch.has(i + 1)) { i = parenMatch.get(i + 1) + 1; continue; }
      i += 1; continue;
    }
    if (ch !== '*') { i += 1; continue; }
    const len = countRun(str, i, '*'), canClose = i > 0 && !/\s/.test(str[i - 1]);
    if (len === 1) { if (canClose) closeSingle.push(i); singleStars.push(i); }
    else if (canClose) { closeMulti.push({ pos: i, len, singlesBefore: singleStars.length }); if (len === 3) closeTriple.push(i); }
    i += len;
  }
  return { ticksIdx, parenMatch, bracketMatch, singleStars, closeSingle, closeTriple, closeMulti };
}

function findBoldEnd(str, start, to, idx) {
  if (start >= to || /\s/.test(str[start])) return -1;
  const r = idx.closeMulti[upperBound(idx.closeMulti, start, getPos)];
  if (!r || r.pos + 2 > to) return -1;
  if (Math.min(r.pos + r.len, to) - r.pos === 3) {
    const lead = str[start] === '*' && str[start + 1] !== '*' ? 1 : 0;
    if ((lead + r.singlesBefore - upperBound(idx.singleStars, start)) % 2 === 1) return r.pos + 1;
  }
  return r.pos;
}

function findItalicEnd(str, start, to, idx) {
  if (start >= to || /\s/.test(str[start])) return -1;
  let best = -1;
  const pick = (c) => { if (c < to && (best === -1 || c < best)) best = c; };
  const s = idx.closeSingle[upperBound(idx.closeSingle, start)];
  if (s !== undefined) pick(s);
  const t = idx.closeTriple[upperBound(idx.closeTriple, start)];
  if (t !== undefined) pick(t + 2);
  const m = idx.closeMulti[upperBound(idx.closeMulti, to - 1, getPos) - 1];
  if (m && m.pos > start && to - m.pos === 1) pick(m.pos);
  return best;
}

function parseInlineRange(str, from, to, idx, parent, doc, inLink, depth) {
  if (from >= to) return;
  if (depth > MAX_DEPTH) { parent.appendChild(doc.createTextNode(str.slice(from, to))); return; }
  let buf = '';
  const flush = () => { if (buf) { parent.appendChild(doc.createTextNode(buf)); buf = ''; } };

  for (let i = from; i < to;) {
    const ch = str[i];
    if (ch === '\\' && i + 1 < to && ESCAPABLE.has(str[i + 1])) { buf += str[i + 1]; i += 2; continue; }
    if (ch === '`') {
      const ticks = countRun(str, i, '`'), close = findCodeEnd(i + ticks, ticks, idx.ticksIdx);
      if (close !== -1 && close + ticks <= to) {
        flush();
        let codeText = str.slice(i + ticks, close);
        if (codeText.length >= 2 && codeText.startsWith(' ') && codeText.endsWith(' ') && codeText.trim()) codeText = codeText.slice(1, -1);
        const code = doc.createElement('code');
        code.appendChild(doc.createTextNode(codeText));
        parent.appendChild(code);
        i = close + ticks; continue;
      }
      const runEnd = Math.min(i + ticks, to);
      buf += str.slice(i, runEnd); i = runEnd; continue;
    }
    if (ch === '*') {
      const isBold = i + 1 < to && str[i + 1] === '*', step = isBold ? 2 : 1;
      const close = isBold ? findBoldEnd(str, i + 2, to, idx) : findItalicEnd(str, i + 1, to, idx);
      if (close !== -1) {
        flush();
        const node = doc.createElement(isBold ? 'strong' : 'em');
        parseInlineRange(str, i + step, close, idx, node, doc, inLink, depth + 1);
        parent.appendChild(node);
        i = close + step; continue;
      }
      buf += isBold ? '**' : '*'; i += step; continue;
    }
    if (ch === '[' && !inLink) {
      const closeB = idx.bracketMatch.get(i);
      const closeP = closeB !== undefined && closeB + 1 < to && str[closeB + 1] === '(' ? idx.parenMatch.get(closeB + 1) : undefined;
      if (closeP !== undefined && closeP < to) {
        const rawUrl = str.slice(closeB + 2, closeP).trim();
        if (str.slice(i + 1, closeB).trim() && SAFE_URL_RE.test(rawUrl)) {
          flush();
          const a = doc.createElement('a');
          a.setAttribute('href', rawUrl);
          a.setAttribute('target', '_blank');
          a.setAttribute('rel', 'noopener noreferrer');
          parseInlineRange(str, i + 1, closeB, idx, a, doc, true, depth + 1);
          parent.appendChild(a);
        } else buf += str.slice(i, closeP + 1);
        i = closeP + 1; continue;
      }
    }
    buf += ch; i += 1;
  }
  flush();
}

const parseInline = (str, parent, doc) => { if (str) parseInlineRange(str, 0, str.length, buildIndex(str), parent, doc, false, 0); };

function isHr(line) {
  const s = line.replace(/[ \t]+/g, '');
  return s.length >= 3 && (s[0] === '-' || s[0] === '*' || s[0] === '_') && s === s[0].repeat(s.length);
}

function cleanHeading(raw) {
  let s = raw.trimEnd(), end = s.length;
  while (end > 0 && s[end - 1] === '#') end -= 1;
  return end < s.length && (end === 0 || s[end - 1] === ' ' || s[end - 1] === '\t') ? s.slice(0, end).trimEnd() : s;
}

const isBlockStart = (line) => FENCE_RE.test(line) || HEADING_RE.test(line)
  || isHr(line) || QUOTE_RE.test(line) || UL_RE.test(line) || OL_RE.test(line);

function renderBlocks(lines, parent, doc, depth = 0) {
  for (let i = 0; i < lines.length;) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }
    const fence = line.match(FENCE_RE);
    if (fence) {
      const closeRe = new RegExp(`^[ \\t]*\`{${fence[1].length},}[ \\t]*$`), body = [];
      for (i += 1; i < lines.length && !closeRe.test(lines[i]); i += 1) body.push(lines[i]);
      if (i < lines.length) i += 1;
      const pre = doc.createElement('pre'), code = doc.createElement('code');
      code.appendChild(doc.createTextNode(body.join('\n')));
      pre.appendChild(code); parent.appendChild(pre); continue;
    }
    const heading = line.match(HEADING_RE);
    if (heading) {
      const h = doc.createElement(`h${heading[1].length}`);
      parseInline(cleanHeading(heading[2]), h, doc);
      parent.appendChild(h); i += 1; continue;
    }
    if (isHr(line)) { parent.appendChild(doc.createElement('hr')); i += 1; continue; }
    if (QUOTE_RE.test(line)) {
      const qLines = [];
      for (; i < lines.length && QUOTE_RE.test(lines[i]); i += 1) qLines.push(lines[i].match(QUOTE_RE)[1]);
      const bq = doc.createElement('blockquote');
      if (depth < MAX_DEPTH) renderBlocks(qLines, bq, doc, depth + 1);
      else { const p = doc.createElement('p'); p.appendChild(doc.createTextNode(qLines.join('\n'))); bq.appendChild(p); }
      parent.appendChild(bq); continue;
    }
    if (UL_RE.test(line) || OL_RE.test(line)) {
      const ordered = OL_RE.test(line), itemRe = ordered ? OL_RE : UL_RE;
      const list = doc.createElement(ordered ? 'ol' : 'ul');
      for (; i < lines.length && !isHr(lines[i]) && itemRe.test(lines[i]); i += 1) {
        const li = doc.createElement('li');
        parseInline(lines[i].match(itemRe)[1], li, doc);
        list.appendChild(li);
      }
      parent.appendChild(list); continue;
    }
    const para = [line];
    for (i += 1; i < lines.length && lines[i].trim() && !isBlockStart(lines[i]); i += 1) para.push(lines[i]);
    const p = doc.createElement('p');
    para.forEach((ln, k) => { if (k > 0) p.appendChild(doc.createElement('br')); parseInline(ln, p, doc); });
    parent.appendChild(p);
  }
}

export function renderMarkdown(text, doc = document) {
  const frag = doc.createDocumentFragment();
  const normalized = String(text ?? '').replace(/\r\n?/g, '\n');
  if (normalized) renderBlocks(normalized.split('\n'), frag, doc, 0);
  return frag;
}

export function renderMarkdownInto(container, text, doc = container?.ownerDocument || document) {
  while (container.firstChild) container.removeChild(container.firstChild);
  container.appendChild(renderMarkdown(text, doc));
}
