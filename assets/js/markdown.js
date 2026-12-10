const ESCAPABLE = new Set(['\\', '`', '*', '_', '[', ']', '(', ')', '~', '|', '#', '-', '>']);
const SAFE_URL_RE = /^https?:\/\/[^\s\u0000-\u001f\u007f]+$/i;
const FENCE_RE = /^[ \t]*(?:(`{3,})([^`]*)|(~{3,})(.*))$/;
const HEADING_RE = /^[ \t]*(#{1,6})[ \t]+(\S.*)$/;
const QUOTE_RE = /^[ \t]*>[ \t]?(.*)$/;
const LIST_RE = /^([ \t]*)(?:([-*+])|(\d+)\.)[ \t]+(.*)$/;
const SEP_CELL_RE = /^:?-+:?$/, SEP_LINE_RE = /^[ \t|:-]+$/;
const MAX_DEPTH = 6, id = (x) => x, getPos = (x) => x.pos;

const countRun = (str, pos, ch) => { let e = pos; while (e < str.length && str[e] === ch) e += 1; return e - pos; };
const upperBound = (arr, target, keyFn = id) => {
  let lo = 0, hi = arr.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (keyFn(arr[mid]) <= target) lo = mid + 1; else hi = mid; }
  return lo;
};
const findCodeEnd = (after, ticks, ticksIdx) => { const list = ticksIdx.get(ticks), idx = list ? upperBound(list, after - 1) : -1; return idx !== -1 && idx < list.length ? list[idx] : -1; };
const skipCodeSpan = (str, pos, ticksIdx) => { const t = countRun(str, pos, '`'), c = findCodeEnd(pos + t, t, ticksIdx); return (c === -1 ? pos : c) + t; };

function buildIndex(str) {
  const ticksIdx = new Map(), parenMatch = new Map(), pStack = [], bracketMatch = new Map(), bStack = [];
  const closeDel = [], singleStars = [], closeSingle = [], closeTriple = [], closeMulti = [];
  for (let i = 0; i < str.length;) {
    if (str[i] !== '`') { i += 1; continue; }
    const len = countRun(str, i, '`'); let list = ticksIdx.get(len);
    if (!list) ticksIdx.set(len, (list = [])); list.push(i); i += len;
  }
  for (let i = 0; i < str.length;) {
    if (str[i] === '\\') { i += 2; continue; }
    if (str[i] === '(') pStack.push(i); else if (str[i] === ')' && pStack.length) parenMatch.set(pStack.pop(), i);
    i += 1;
  }
  for (let i = 0; i < str.length;) {
    const ch = str[i];
    if (ch === '\\' && i + 1 < str.length && ESCAPABLE.has(str[i + 1])) { i += 2; continue; }
    if (ch === '`') { i = skipCodeSpan(str, i, ticksIdx); continue; }
    if (ch === '[') { bStack.push(i); i += 1; continue; }
    if (ch === ']' && bStack.length) {
      bracketMatch.set(bStack.pop(), i);
      i = !bStack.length && str[i + 1] === '(' && parenMatch.has(i + 1) ? parenMatch.get(i + 1) + 1 : i + 1; continue;
    }
    if (ch === '~') { const len = countRun(str, i, '~'); if (len === 2 && i > 0 && !/\s/.test(str[i - 1])) closeDel.push(i); i += len; continue; }
    if (ch !== '*') { i += 1; continue; }
    const len = countRun(str, i, '*'), canClose = i > 0 && !/\s/.test(str[i - 1]);
    if (len === 1) { if (canClose) closeSingle.push(i); singleStars.push(i); }
    else if (canClose) { closeMulti.push({ pos: i, len, singlesBefore: singleStars.length }); if (len === 3) closeTriple.push(i); }
    i += len;
  }
  return { ticksIdx, parenMatch, bracketMatch, closeDel, singleStars, closeSingle, closeTriple, closeMulti };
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
  const pick = (c) => { if (c !== undefined && c < to && (best === -1 || c < best)) best = c; };
  pick(idx.closeSingle[upperBound(idx.closeSingle, start)]);
  const t = idx.closeTriple[upperBound(idx.closeTriple, start)]; if (t !== undefined) pick(t + 2);
  const m = idx.closeMulti[upperBound(idx.closeMulti, to - 1, getPos) - 1]; if (m && m.pos > start && to - m.pos === 1) pick(m.pos);
  return best;
}

function parseInlineRange(str, from, to, idx, parent, doc, inLink, depth) {
  if (from >= to) return;
  if (depth > MAX_DEPTH) { parent.appendChild(doc.createTextNode(str.slice(from, to))); return; }
  let buf = '';
  const flush = () => { if (buf) { parent.appendChild(doc.createTextNode(buf)); buf = ''; } };
  const wrapNode = (tag, s, e, link) => { flush(); const n = doc.createElement(tag); parseInlineRange(str, s, e, idx, n, doc, link, depth + 1); parent.appendChild(n); return n; };
  for (let i = from; i < to;) {
    const ch = str[i];
    if (ch === '\\' && i + 1 < to && ESCAPABLE.has(str[i + 1])) { buf += str[i + 1]; i += 2; continue; }
    if (ch === '`') {
      const ticks = countRun(str, i, '`'), close = findCodeEnd(i + ticks, ticks, idx.ticksIdx);
      if (close !== -1 && close + ticks <= to) {
        flush(); let txt = str.slice(i + ticks, close);
        if (txt.length >= 2 && txt.startsWith(' ') && txt.endsWith(' ') && txt.trim()) txt = txt.slice(1, -1);
        const code = doc.createElement('code'); code.appendChild(doc.createTextNode(txt)); parent.appendChild(code);
        i = close + ticks; continue;
      }
      const end = Math.min(i + ticks, to); buf += str.slice(i, end); i = end; continue;
    }
    if (ch === '~') {
      const len = countRun(str, i, '~'), close = len === 2 && i + 2 < to && !/\s/.test(str[i + 2]) ? idx.closeDel[upperBound(idx.closeDel, i + 2)] : undefined;
      if (close !== undefined && close + 2 <= to) { wrapNode('del', i + 2, close, inLink); i = close + 2; continue; }
      const end = Math.min(i + len, to); buf += str.slice(i, end); i = end; continue;
    }
    if (ch === '*') {
      const isBold = i + 1 < to && str[i + 1] === '*', step = isBold ? 2 : 1;
      const close = isBold ? findBoldEnd(str, i + 2, to, idx) : findItalicEnd(str, i + 1, to, idx);
      if (close !== -1) { wrapNode(isBold ? 'strong' : 'em', i + step, close, inLink); i = close + step; continue; }
      buf += isBold ? '**' : '*'; i += step; continue;
    }
    if (ch === '[' && !inLink) {
      const closeB = idx.bracketMatch.get(i), closeP = closeB !== undefined && closeB + 1 < to && str[closeB + 1] === '(' ? idx.parenMatch.get(closeB + 1) : undefined;
      if (closeP !== undefined && closeP < to) {
        const rawUrl = str.slice(closeB + 2, closeP).trim();
        if (str.slice(i + 1, closeB).trim() && SAFE_URL_RE.test(rawUrl)) {
          const a = wrapNode('a', i + 1, closeB, true);
          a.setAttribute('href', rawUrl); a.setAttribute('target', '_blank'); a.setAttribute('rel', 'noopener noreferrer');
        } else buf += str.slice(i, closeP + 1);
        i = closeP + 1; continue;
      }
    }
    buf += ch; i += 1;
  }
  flush();
}
const parseInline = (str, parent, doc) => { if (str) parseInlineRange(str, 0, str.length, buildIndex(str), parent, doc, false, 0); };

const isHr = (line) => { const s = line.replace(/[ \t]+/g, ''); return s.length >= 3 && (s[0] === '-' || s[0] === '*' || s[0] === '_') && s === s[0].repeat(s.length); };
const cleanHeading = (raw) => {
  const s = raw.trimEnd(); let end = s.length; while (end > 0 && s[end - 1] === '#') end -= 1;
  return end < s.length && (end === 0 || s[end - 1] === ' ' || s[end - 1] === '\t') ? s.slice(0, end).trimEnd() : s;
};
const indentWidth = (s) => { let w = 0; for (let i = 0; i < s.length && (s[i] === ' ' || s[i] === '\t'); i += 1) w += s[i] === '\t' ? 4 - (w % 4) : 1; return w; };
function dedentLines(lines) {
  let min = Infinity; for (const ln of lines) if (ln.trim()) min = Math.min(min, indentWidth(ln));
  if (!Number.isFinite(min) || !min) return lines;
  return lines.map((ln) => {
    let i = 0, w = 0;
    while (i < ln.length && w < min) {
      if (ln[i] === ' ') { w += 1; i += 1; }
      else if (ln[i] === '\t') { const st = 4 - (w % 4); if (w + st > min) return ' '.repeat(w + st - min) + ln.slice(i + 1); w += st; i += 1; }
      else break;
    }
    return ln.slice(i);
  });
}
const parseListItem = (line) => { const m = isHr(line) ? null : line.match(LIST_RE); return m ? { indent: indentWidth(m[1]), ordered: Boolean(m[3]), start: m[3] ? Number(m[3]) : 1, text: m[4] } : null; };
function splitRow(line) {
  let s = line.trim(), hasPipe = false, cur = '', bs = 0;
  if (s.startsWith('|')) { s = s.slice(1); hasPipe = true; }
  if (s.endsWith('|')) { while (bs < s.length - 1 && s[s.length - 2 - bs] === '\\') bs += 1; if (bs % 2 === 0) { s = s.slice(0, -1); hasPipe = true; } }
  const cells = [];
  for (let i = 0; i < s.length; i += 1) {
    if (s[i] === '\\' && (s[i + 1] === '|' || s[i + 1] === '\\')) { cur += s[i + 1] === '|' ? '|' : '\\\\'; i += 1; }
    else if (s[i] === '|') { hasPipe = true; cells.push(cur.trim()); cur = ''; }
    else cur += s[i];
  }
  return hasPipe ? (cells.push(cur.trim()), cells) : null;
}
function parseTable(lines, i) {
  const h = lines[i], s = lines[i + 1];
  if (!h || !s || !h.includes('|') || !s.includes('|') || !s.includes('-') || !SEP_LINE_RE.test(s)) return null;
  const sep = splitRow(s), hdr = sep && sep.every((c) => SEP_CELL_RE.test(c)) ? splitRow(h) : null;
  return hdr && hdr.length === sep.length ? { hdr, aligns: sep.map((c) => (c.startsWith(':') && c.endsWith(':') ? 'center' : (c.endsWith(':') ? 'right' : ''))) } : null;
}
const isSimpleBlock = (ln) => FENCE_RE.test(ln) || HEADING_RE.test(ln) || isHr(ln) || QUOTE_RE.test(ln) || LIST_RE.test(ln);
const fenceCloseRe = (m) => { const mk = m[1] || m[3]; return new RegExp(`^[ \\t]*${mk[0]}{${mk.length},}[ \\t]*$`); };
const renderNested = (sub, el, doc, depth) => {
  if (depth < MAX_DEPTH) renderBlocks(sub, el, doc, depth + 1);
  else { const p = doc.createElement('p'); p.appendChild(doc.createTextNode(sub.join('\n'))); el.appendChild(p); }
};

function renderBlocks(lines, parent, doc, depth = 0) {
  for (let i = 0; i < lines.length;) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }
    const fence = line.match(FENCE_RE);
    if (fence) {
      const closeRe = fenceCloseRe(fence), body = [];
      for (i += 1; i < lines.length && !closeRe.test(lines[i]); i += 1) body.push(lines[i]);
      if (i < lines.length) i += 1;
      const pre = doc.createElement('pre'), code = doc.createElement('code');
      code.appendChild(doc.createTextNode(body.join('\n'))); pre.appendChild(code); parent.appendChild(pre); continue;
    }
    const heading = line.match(HEADING_RE);
    if (heading) { const h = doc.createElement(`h${heading[1].length}`); parseInline(cleanHeading(heading[2]), h, doc); parent.appendChild(h); i += 1; continue; }
    if (isHr(line)) { parent.appendChild(doc.createElement('hr')); i += 1; continue; }
    if (QUOTE_RE.test(line)) {
      const qLines = []; for (; i < lines.length && QUOTE_RE.test(lines[i]); i += 1) qLines.push(lines[i].match(QUOTE_RE)[1]);
      const bq = doc.createElement('blockquote'); renderNested(qLines, bq, doc, depth); parent.appendChild(bq); continue;
    }
    const tbl = parseTable(lines, i);
    if (tbl) {
      const wrap = doc.createElement('div'), table = doc.createElement('table'), thead = doc.createElement('thead'), tbody = doc.createElement('tbody');
      wrap.setAttribute('class', 'md-table-wrap');
      const addRow = (cells, tag, sec) => {
        const tr = doc.createElement('tr');
        for (let c = 0; c < tbl.hdr.length; c += 1) { const td = doc.createElement(tag); if (tbl.aligns[c]) td.setAttribute('data-align', tbl.aligns[c]); parseInline(cells[c] || '', td, doc); tr.appendChild(td); }
        sec.appendChild(tr);
      };
      addRow(tbl.hdr, 'th', thead);
      for (i += 2; i < lines.length && lines[i].trim() && !isSimpleBlock(lines[i]); i += 1) { const row = splitRow(lines[i]); if (!row) break; addRow(row, 'td', tbody); }
      table.appendChild(thead); table.appendChild(tbody); wrap.appendChild(table); parent.appendChild(wrap); continue;
    }
    const first = parseListItem(line);
    if (first) {
      const list = doc.createElement(first.ordered ? 'ol' : 'ul');
      if (first.ordered && first.start !== 1) list.setAttribute('start', String(first.start));
      while (i < lines.length) {
        const item = parseListItem(lines[i]); if (!item || item.indent !== first.indent || item.ordered !== first.ordered) break;
        const li = doc.createElement('li'); parseInline(item.text, li, doc);
        const sub = []; let fClose = null; i += 1;
        while (i < lines.length) {
          const ln = lines[i];
          if (fClose) { sub.push(ln); if (fClose.test(ln)) fClose = null; i += 1; continue; }
          if (!ln.trim()) {
            let next = i + 1; while (next < lines.length && !lines[next].trim()) next += 1;
            if (next < lines.length && indentWidth(lines[next]) > first.indent) { sub.push(''); i = next; continue; }
            i = next; break;
          }
          if (indentWidth(ln) > first.indent) { const fm = ln.match(FENCE_RE); if (fm) fClose = fenceCloseRe(fm); sub.push(ln); i += 1; continue; }
          break;
        }
        if (sub.length) renderNested(dedentLines(sub), li, doc, depth);
        list.appendChild(li);
      }
      parent.appendChild(list); continue;
    }
    const para = [line];
    for (i += 1; i < lines.length && lines[i].trim() && !isSimpleBlock(lines[i]) && !parseTable(lines, i); i += 1) para.push(lines[i]);
    const p = doc.createElement('p');
    para.forEach((ln, k) => { if (k > 0) p.appendChild(doc.createElement('br')); parseInline(ln, p, doc); });
    parent.appendChild(p);
  }
}

export function renderMarkdown(text, doc = document) {
  const frag = doc.createDocumentFragment(), normalized = String(text ?? '').replace(/\r\n?/g, '\n');
  if (normalized) renderBlocks(normalized.split('\n'), frag, doc, 0);
  return frag;
}
export function renderMarkdownInto(container, text, doc = container?.ownerDocument || document) {
  while (container.firstChild) container.removeChild(container.firstChild);
  container.appendChild(renderMarkdown(text, doc));
}
