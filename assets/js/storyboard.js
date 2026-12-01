import { api, clear, el, reqId } from './api.js';

function clone(v) { return JSON.parse(JSON.stringify(v)); }

function computeMarks(pages) {
  const totalMain = pages.filter((p) => p.role !== 'appendix').length;
  let mainIdx = 0;
  const marks = {};
  for (const p of pages) {
    marks[p.page_key] = p.role === 'appendix' ? (p.page_label?.trim() || '附页') : `${++mainIdx}/${totalMain}`;
  }
  return marks;
}

function nextPageKey(pages) {
  const used = new Set(pages.map((p) => p.page_key));
  for (let i = 1; i < 99; i++) {
    if (!used.has(`p${i}`)) return `p${i}`;
  }
  return `p${Date.now().toString(36).slice(-4)}`;
}

function blankSpec(title) {
  return {
    title: title || '未命名漫画',
    subtitle: '', footer: '', core_question: '', art_direction: '',
    characters: [],
    pages: [{
      page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '',
      panels: [{ scene: '人物在工作场景中引入核心问题', shot_focus: '', dialogue: [{ speaker: '', text: '' }], screen_text: '', interface_label: '', diagram: {} }],
    }],
  };
}

export function createStoryboard(cb) {
  const root = document.getElementById('paneStoryboard');
  let workId = null, workTitle = '', serverRev = 0, serverSpec = null, draftSpec = null;
  let stalePages = new Set(), dirty = false, busy = false, hasActiveJob = false;

  const markDirty = () => {
    if (!dirty) {
      dirty = true;
      const badge = root.querySelector('[data-dirty-pill]');
      if (badge) badge.hidden = false;
      const saveBtn = root.querySelector('[data-save-btn]');
      if (saveBtn) saveBtn.disabled = busy;
      const discardBtn = root.querySelector('[data-discard-btn]');
      if (discardBtn) discardBtn.hidden = false;
    }
  };

  function bindField(node, getter, setter, rerenderOnChange = false) {
    node.value = getter() ?? '';
    node.addEventListener('input', () => { setter(node.value); markDirty(); });
    if (rerenderOnChange) node.addEventListener('change', () => { setter(node.value); markDirty(); drawUI(); });
    return node;
  }

  async function saveStoryboard() {
    if (!workId || !draftSpec || busy) return false;
    busy = true; drawUI();
    try {
      const saved = await api('PUT', `/api/works/${encodeURIComponent(workId)}/storyboard`, { spec: draftSpec });
      serverSpec = clone(saved.spec);
      draftSpec = clone(saved.spec);
      serverRev = saved.revision;
      stalePages = new Set(saved.stale_pages || []);
      dirty = false;
      cb.onNotify(`分镜已保存（第 ${saved.revision} 版）。`, 'good');
      await cb.onRefreshWork();
      return true;
    } catch (err) {
      cb.onNotify(err.message, 'error');
      return false;
    } finally { busy = false; drawUI(); }
  }

  async function startDraw() {
    if (!workId || !draftSpec || busy || hasActiveJob) return;
    if (dirty && !(await saveStoryboard())) return;
    busy = true; drawUI();
    try {
      await api('POST', `/api/works/${encodeURIComponent(workId)}/draw`, { request_id: reqId() });
      cb.onNotify('已开始逐页原生绘制，可在「画稿与审阅」实时查看进展。', 'good');
      cb.onSwitchTab('gallery');
      await cb.onRefreshWork();
    } catch (err) { cb.onNotify(err.message, 'error'); }
    finally { busy = false; drawUI(); }
  }

  async function rewritePage(pageKey, instruction) {
    if (!workId || !instruction.trim() || busy) return;
    if (dirty && !(await saveStoryboard())) return;
    busy = true; drawUI();
    cb.onNotify(`正在请创作助手改写页面 ${pageKey}…`, 'info');
    try {
      const res = await api('POST', `/api/works/${encodeURIComponent(workId)}/storyboard/pages/${encodeURIComponent(pageKey)}/rewrite`, { instruction: instruction.trim() });
      serverSpec = clone(res.spec);
      draftSpec = clone(res.spec);
      serverRev = res.revision;
      stalePages = new Set(res.stale_pages || []);
      dirty = false;
      cb.onNotify(res.summary ? `页面已改写：${res.summary}` : '页面分镜已改写。', 'good');
      await cb.onRefreshWork();
    } catch (err) { cb.onNotify(err.message, 'error'); }
    finally { busy = false; drawUI(); }
  }

  function renderPanel(page, panel, pIdx) {
    const dlgList = el('div', { className: 'dlg-list' });
    (panel.dialogue || []).forEach((dlg, dIdx) => {
      dlgList.append(el('div', { className: 'dialogue-row' },
        bindField(el('input', { type: 'text', placeholder: '说话人', 'aria-label': `第${pIdx + 1}格说话人${dIdx + 1}` }), () => dlg.speaker, (v) => { dlg.speaker = v; }),
        bindField(el('input', { type: 'text', placeholder: '对白内容（将准确画入画面）', 'aria-label': `第${pIdx + 1}格对白${dIdx + 1}` }), () => dlg.text, (v) => { dlg.text = v; }),
        el('button', {
          type: 'button', className: 'sm danger', text: '删',
          onClick: () => { panel.dialogue.splice(dIdx, 1); markDirty(); drawUI(); },
        }),
      ));
    });
    return el('div', { className: 'panel-box' },
      el('div', { className: 'row-between' },
        el('strong', { text: `第 ${pIdx + 1} 格` }),
        page.panels.length > 1 ? el('button', {
          type: 'button', className: 'sm danger', text: '删除分格',
          onClick: () => { page.panels.splice(pIdx, 1); markDirty(); drawUI(); },
        }) : null,
      ),
      el('label', { text: '画面场景' }),
      bindField(el('textarea', { rows: 2, className: 'field', 'aria-label': `${page.page_key}第${pIdx + 1}格场景` }), () => panel.scene, (v) => { panel.scene = v; }),
      el('div', { className: 'sb-grid' },
        el('div', null, el('label', { text: '镜头焦点' }), bindField(el('input', { className: 'field', type: 'text' }), () => panel.shot_focus, (v) => { panel.shot_focus = v; })),
        el('div', null, el('label', { text: '界面标签' }), bindField(el('input', { className: 'field', type: 'text' }), () => panel.interface_label, (v) => { panel.interface_label = v; })),
      ),
      el('label', { text: '屏幕 / 代码文字（原样呈现）' }),
      bindField(el('textarea', { rows: 2, className: 'field mono' }), () => panel.screen_text, (v) => { panel.screen_text = v; }),
      el('div', { className: 'row-between' },
        el('label', { text: '对白气泡' }),
        el('button', {
          type: 'button', className: 'sm', text: '+ 添加对白',
          onClick: () => { panel.dialogue = panel.dialogue || []; panel.dialogue.push({ speaker: '', text: '' }); markDirty(); drawUI(); },
        }),
      ),
      dlgList,
    );
  }

  function renderPage(page, idx, marks) {
    const rewriteInput = el('input', { type: 'text', className: 'field', placeholder: '输入改写要求，例如：把第 2 格换成终端报错对比…', 'aria-label': `重写 ${page.page_key} 要求` });
    const roleSel = el('select', { 'aria-label': `第 ${idx + 1} 页类型` },
      el('option', { value: 'main', text: '正文' }),
      el('option', { value: 'appendix', text: '总结附页' }),
    );
    roleSel.value = page.role || 'main';
    roleSel.addEventListener('change', () => { page.role = roleSel.value; markDirty(); drawUI(); });

    const move = (dir) => {
      const target = idx + dir;
      if (target < 0 || target >= draftSpec.pages.length) return;
      [draftSpec.pages[idx], draftSpec.pages[target]] = [draftSpec.pages[target], draftSpec.pages[idx]];
      markDirty(); drawUI();
    };

    return el('article', { className: 'card', dataset: { pageKey: page.page_key } },
      el('div', { className: 'card-header' },
        el('div', { className: 'row-wrap' },
          el('strong', { text: `第 ${idx + 1} 页 · ${page.page_key}` }),
          el('span', { className: 'pill accent', text: marks[page.page_key] || '' }),
          stalePages.has(page.page_key) ? el('span', { className: 'pill warn', text: '已采纳画稿已过期' }) : null,
        ),
        el('div', { className: 'page-toolbar' },
          roleSel,
          el('button', { type: 'button', className: 'sm', text: '上移', disabled: idx === 0, onClick: () => move(-1) }),
          el('button', { type: 'button', className: 'sm', text: '下移', disabled: idx === draftSpec.pages.length - 1, onClick: () => move(1) }),
          draftSpec.pages.length > 1 ? el('button', {
            type: 'button', className: 'sm danger', text: '删页',
            onClick: () => { draftSpec.pages.splice(idx, 1); markDirty(); drawUI(); },
          }) : null,
        ),
      ),
      el('div', { className: 'sb-grid' },
        el('div', null, el('label', { text: '页码标签（附页可选）' }), bindField(el('input', { className: 'field', type: 'text', placeholder: '附页' }), () => page.page_label, (v) => { page.page_label = v; }, true)),
        el('div', null, el('label', { text: '本页副标题（留空沿用主副标题）' }), bindField(el('input', { className: 'field', type: 'text' }), () => page.subtitle, (v) => { page.subtitle = v; })),
      ),
      el('label', { text: '本页叙事目标' }),
      bindField(el('input', { className: 'field', type: 'text' }), () => page.purpose, (v) => { page.purpose = v; }),
      ...page.panels.map((panel, pIdx) => renderPanel(page, panel, pIdx)),
      el('div', { className: 'row-between' },
        page.panels.length < 12 ? el('button', {
          type: 'button', className: 'sm', text: '+ 添加分格',
          onClick: () => { page.panels.push({ scene: '', shot_focus: '', dialogue: [], screen_text: '', interface_label: '', diagram: {} }); markDirty(); drawUI(); },
        }) : el('span', { className: 'hint', text: '单页最多 12 格' }),
      ),
      el('div', { className: 'revise-bar' },
        rewriteInput,
        el('button', { type: 'button', className: 'sm', text: '重写本页', disabled: busy, onClick: () => rewritePage(page.page_key, rewriteInput.value) }),
      ),
    );
  }

  function drawUI(resetScroll = false) {
    const savedTop = !resetScroll && typeof root.scrollTop === 'number' ? root.scrollTop : 0;
    clear(root);
    if (!workId) { root.append(el('div', { className: 'card-empty', text: '请先选择或新建一篇作品。' })); root.scrollTop = 0; return; }
    if (!draftSpec) {
      root.append(el('div', { className: 'card-empty' },
        el('p', { text: '当前还没有分镜与文案。可在左侧点击「生成分镜」，或手动创建空白分镜开始编辑。' }),
        el('button', { type: 'button', className: 'primary', text: '+ 手动新建分镜', onClick: () => { draftSpec = blankSpec(workTitle); dirty = true; drawUI(true); } }),
      ));
      root.scrollTop = 0;
      return;
    }
    const marks = computeMarks(draftSpec.pages);
    root.append(el('div', { className: 'sticky-bar' },
      el('div', { className: 'row-wrap' },
        el('span', { className: 'pill', text: serverRev ? `分镜第 ${serverRev} 版` : '新建分镜' }),
        el('span', { className: 'pill warn', text: '有未保存修改', hidden: !dirty, dataset: { dirtyPill: '1' } }),
      ),
      el('div', { className: 'row-wrap' },
        el('button', {
          type: 'button', className: 'sm', text: '放弃修改', hidden: !dirty || !serverSpec, dataset: { discardBtn: '1' },
          onClick: () => { draftSpec = clone(serverSpec); dirty = false; drawUI(); },
        }),
        el('button', { type: 'button', className: 'sm', text: '保存分镜', disabled: busy, dataset: { saveBtn: '1' }, onClick: saveStoryboard }),
        el('button', { type: 'button', className: 'sm primary', text: '开始绘制', disabled: busy || hasActiveJob, dataset: { drawBtn: '1' }, onClick: startDraw }),
      ),
    ));

    const charsBox = el('div');
    (draftSpec.characters || []).forEach((ch, idx) => {
      charsBox.append(el('div', { className: 'char-row' },
        bindField(el('input', { type: 'text', placeholder: '角色名' }), () => ch.name, (v) => { ch.name = v; }),
        bindField(el('input', { type: 'text', placeholder: '外观与服装特征' }), () => ch.appearance, (v) => { ch.appearance = v; }),
        el('button', { type: 'button', className: 'sm danger', text: '删', onClick: () => { draftSpec.characters.splice(idx, 1); markDirty(); drawUI(); } }),
      ));
    });

    root.append(el('section', { className: 'card' },
      el('h3', { text: '漫画抬头与整体风格' }),
      el('div', { className: 'sb-grid' },
        el('div', null, el('label', { text: '漫画标题' }), bindField(el('input', { className: 'field', type: 'text', 'aria-label': '漫画标题' }), () => draftSpec.title, (v) => { draftSpec.title = v; })),
        el('div', null, el('label', { text: '副标题' }), bindField(el('input', { className: 'field', type: 'text', 'aria-label': '副标题' }), () => draftSpec.subtitle, (v) => { draftSpec.subtitle = v; })),
        el('div', null, el('label', { text: '页脚' }), bindField(el('input', { className: 'field', type: 'text', 'aria-label': '页脚' }), () => draftSpec.footer, (v) => { draftSpec.footer = v; })),
        el('div', null, el('label', { text: '核心问题' }), bindField(el('input', { className: 'field', type: 'text', 'aria-label': '核心问题' }), () => draftSpec.core_question, (v) => { draftSpec.core_question = v; })),
      ),
      el('label', { text: '画面与美术风格' }),
      bindField(el('textarea', { rows: 2, className: 'field', 'aria-label': '画面风格' }), () => draftSpec.art_direction, (v) => { draftSpec.art_direction = v; }),
      el('div', { className: 'row-between' },
        el('label', { text: '出场角色设定' }),
        el('button', {
          type: 'button', className: 'sm', text: '+ 添加角色',
          onClick: () => { draftSpec.characters = draftSpec.characters || []; draftSpec.characters.push({ name: '', appearance: '' }); markDirty(); drawUI(); },
        }),
      ),
      charsBox,
    ));

    draftSpec.pages.forEach((page, idx) => root.append(renderPage(page, idx, marks)));

    if (draftSpec.pages.length < 6) {
      root.append(el('button', {
        type: 'button', className: 'field', text: '+ 添加页面',
        onClick: () => {
          draftSpec.pages.push({
            page_key: nextPageKey(draftSpec.pages), role: 'main', subtitle: '', page_label: '', purpose: '',
            panels: [{ scene: '补充画面场景描述', shot_focus: '', dialogue: [], screen_text: '', interface_label: '', diagram: {} }],
          });
          markDirty(); drawUI();
        },
      }));
    }
    root.scrollTop = resetScroll ? 0 : savedTop;
  }

  function render(detail, opts = {}) {
    const nextId = detail?.work?.id || null;
    const switched = nextId !== workId;
    const force = Boolean(opts?.force);
    workId = nextId;
    workTitle = detail?.work?.title || '';
    hasActiveJob = Boolean(detail?.active_job);
    const sb = detail?.storyboard || null;
    stalePages = new Set(sb?.stale_pages || []);
    if (!switched && !force && dirty) {
      const drawBtn = root.querySelector('[data-draw-btn]');
      if (drawBtn) drawBtn.disabled = busy || hasActiveJob;
      return;
    }
    serverRev = sb?.revision || 0;
    serverSpec = sb?.spec ? clone(sb.spec) : null;
    draftSpec = sb?.spec ? clone(sb.spec) : null;
    dirty = false;
    drawUI(switched);
  }

  return { render, isDirty: () => dirty, resetDirty: () => { dirty = false; } };
}
