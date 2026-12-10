const IMAGE_CACHE_CAP = 60;
const imageCache = new Map();
const imagePending = new Map();
const PROP_KEYS = new Set(['value', 'checked', 'disabled', 'hidden', 'open', 'selected', 'readOnly', 'required']);
export const REF_MODES = { appearance: '角色外观', style: '画风参考', composition: '构图参考' };
let authToken = '';

export function initToken() {
  if (typeof location === 'undefined') return '';
  const hashToken = location.hash ? decodeURIComponent(location.hash.slice(1)).trim() : '';
  if (hashToken) {
    authToken = hashToken;
    try { sessionStorage.setItem('cw_token', hashToken); } catch { /* ignore */ }
    try { history.replaceState(null, '', location.pathname + location.search); } catch { /* ignore */ }
    return authToken;
  }
  try { authToken = sessionStorage.getItem('cw_token') || ''; } catch { authToken = ''; }
  return authToken;
}

export const getToken = () => authToken || initToken();
export const reqId = () => (typeof crypto !== 'undefined' && crypto.randomUUID ? crypto.randomUUID() : `req-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`);
export const clear = (node) => { while (node.firstChild) node.removeChild(node.firstChild); };

export function el(tag, attrs = null, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'className') node.className = String(v);
      else if (k === 'text') node.textContent = String(v);
      else if (k === 'dataset' && typeof v === 'object') Object.entries(v).forEach(([dk, dv]) => { if (dv != null) node.dataset[dk] = String(dv); });
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (PROP_KEYS.has(k)) node[k] = v;
      else node.setAttribute(k, v === true ? '' : String(v));
    }
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined && child !== false) {
      node.append(typeof child === 'string' || typeof child === 'number' ? document.createTextNode(String(child)) : child);
    }
  }
  return node;
}

function parseFrame(frame) {
  let id = '', event = 'message';
  const dataLines = [];
  for (const line of frame.split('\n')) {
    if (!line || line.startsWith(':')) continue;
    const idx = line.indexOf(':');
    const field = idx === -1 ? line : line.slice(0, idx);
    let val = idx === -1 ? '' : line.slice(idx + 1);
    if (val.startsWith(' ')) val = val.slice(1);
    if (field === 'id') id = val;
    else if (field === 'event') event = val || 'message';
    else if (field === 'data') dataLines.push(val);
  }
  return dataLines.length ? { id, event, data: dataLines.join('\n') } : null;
}

export function parseSseChunk(buffer, flush = false) {
  let text = String(buffer || ''), trailingCr = '';
  if (!flush && text.endsWith('\r')) { trailingCr = '\r'; text = text.slice(0, -1); }
  text = text.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  const events = [];
  let cursor = 0, sep;
  while ((sep = text.indexOf('\n\n', cursor)) !== -1) {
    const parsed = parseFrame(text.slice(cursor, sep));
    if (parsed) events.push(parsed);
    cursor = sep + 2;
  }
  let rest = text.slice(cursor) + trailingCr;
  if (flush && rest.trim()) {
    const parsed = parseFrame(rest);
    if (parsed) events.push(parsed);
    rest = '';
  }
  return { events, rest };
}

const authHeaders = (extra = {}) => (getToken() ? { Authorization: `Bearer ${getToken()}`, ...extra } : { ...extra });

export async function api(method, path, body = undefined) {
  const opts = { method, headers: authHeaders() };
  if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
  const data = (res.headers.get('content-type') || '').includes('application/json') ? await res.json().catch(() => ({})) : await res.text();
  if (!res.ok) {
    const err = new Error((data && typeof data === 'object' && data.error) || `操作失败（状态 ${res.status}）。`);
    err.status = res.status;
    throw err;
  }
  return data;
}

export async function downloadFile(path, fallbackName = 'download') {
  const res = await fetch(path, { headers: authHeaders() });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || '下载失败，请刷新后重试。');
  const hdr = res.headers.get('content-disposition') || '';
  const u8 = hdr.match(/filename\*=UTF-8''([^;\s]+)/i);
  const plain = hdr.match(/filename="([^"]+)"/i);
  let name = plain ? plain[1] : fallbackName;
  if (u8) { try { name = decodeURIComponent(u8[1]); } catch { /* ignore */ } }
  const url = URL.createObjectURL(await res.blob());
  const a = el('a', { href: url, download: name, hidden: true });
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

function touchImageCache(path) {
  if (!imageCache.has(path)) return null;
  const url = imageCache.get(path);
  imageCache.delete(path);
  imageCache.set(path, url);
  return url;
}

async function fetchBlobUrl(path) {
  const cached = touchImageCache(path);
  if (cached !== null) return cached;
  if (imagePending.has(path)) return imagePending.get(path);
  const p = (async () => {
    const res = await fetch(path, { headers: authHeaders() });
    if (!res.ok) throw new Error('图片加载失败');
    const url = URL.createObjectURL(await res.blob());
    imageCache.set(path, url);
    while (imageCache.size > IMAGE_CACHE_CAP) {
      const [k, u] = imageCache.entries().next().value;
      imageCache.delete(k);
      URL.revokeObjectURL(u);
    }
    return url;
  })();
  imagePending.set(path, p);
  try { return await p; } finally { imagePending.delete(path); }
}

export function loadAuthImage(imgEl, path) {
  if (!imgEl || !path) return Promise.resolve('');
  imgEl.dataset.authSrc = path;
  if (path.startsWith('data:') || path.startsWith('blob:')) { imgEl.src = path; return Promise.resolve(path); }
  const cached = touchImageCache(path);
  if (cached !== null) {
    imgEl.src = cached;
    return Promise.resolve(cached);
  }
  return fetchBlobUrl(path).then((u) => { if (imgEl.dataset.authSrc === path) imgEl.src = u; return u; }).catch(() => '');
}

export function revokeImageCache() {
  for (const url of imageCache.values()) URL.revokeObjectURL(url);
  imageCache.clear();
}

export function renderRefGrid(container, refs, emptyText, onDelete, onZoom) {
  clear(container);
  if (!refs?.length) { container.append(el('span', { className: 'hint', text: emptyText })); return; }
  for (const ref of refs) {
    const url = `/api/references/${encodeURIComponent(ref.id)}/image`;
    const img = el('img', { alt: ref.name, onClick: () => onZoom(url, ref.name) });
    loadAuthImage(img, url);
    container.append(el('div', { className: 'ref-card' },
      img,
      el('span', { className: 'ref-name', text: ref.name }),
      el('span', { className: 'hint', text: REF_MODES[ref.use_mode] || ref.use_mode }),
      el('button', { type: 'button', className: 'sm danger', text: '删除', onClick: () => onDelete(ref) }),
    ));
  }
}

export function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result || ''));
    r.onerror = () => reject(new Error('无法读取所选图片文件。'));
    r.readAsDataURL(file);
  });
}

const CHAT_IMG_MIMES = new Set(['image/png', 'image/jpeg', 'image/webp']);
const CHAT_IMG_EXT = /\.(?:png|jpe?g|webp)$/i;
export async function readChatImages(files, curCount = 0) {
  const added = [], errs = new Set();
  for (const f of Array.from(files || [])) {
    const type = String(f?.type || '').toLowerCase(), name = String(f?.name || '').trim();
    if (!(CHAT_IMG_MIMES.has(type) || (!type && CHAT_IMG_EXT.test(name)))) { errs.add('仅支持 PNG、JPEG、WebP 格式的图片。'); continue; }
    if ((Number(f?.size) || 0) > 8_000_000) { errs.add('单张图片不能超过 8 MB。'); continue; }
    if (curCount + added.length >= 4) { errs.add('单条消息最多附带 4 张图片。'); break; }
    try { added.push({ name: name || '粘贴截图.png', dataUrl: await readFileAsBase64(f) }); }
    catch (e) { errs.add(e?.message || '无法读取所选图片文件。'); }
  }
  return { added, errors: [...errs] };
}

export function connectEvents(onEvent, onStatus = () => {}) {
  let closed = false, controller = null, retryTimer = null, delay = 500;
  const emitParsed = (ev) => {
    let data = ev.data;
    try { data = JSON.parse(ev.data); } catch { /* keep string */ }
    onEvent({ id: ev.id, event: ev.event, data });
  };
  (async function loop() {
    while (!closed) {
      controller = new AbortController();
      try {
        const res = await fetch('/api/events', { headers: authHeaders(), signal: controller.signal });
        if (!res.ok || !res.body) throw new Error(`SSE ${res.status}`);
        delay = 500;
        onStatus('connected');
        const reader = res.body.getReader(), decoder = new TextDecoder('utf-8');
        let buf = '';
        while (!closed) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          const parsed = parseSseChunk(buf, false);
          buf = parsed.rest;
          parsed.events.forEach(emitParsed);
        }
        buf += decoder.decode();
        parseSseChunk(buf, true).events.forEach(emitParsed);
      } catch (err) {
        if (closed || err?.name === 'AbortError') break;
        onStatus('reconnecting');
      }
      if (closed) break;
      await new Promise((r) => { retryTimer = setTimeout(r, delay); });
      delay = Math.min(delay * 2, 10000);
    }
  })();
  return { close() { closed = true; if (retryTimer) clearTimeout(retryTimer); if (controller) controller.abort(); } };
}
