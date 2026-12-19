import { api, clear, el, reqId } from './api.js';

const MAX_STORYBOARD_PAGES = 16;
const TITLE_DISPLAY_OPTS = [
  ['first_page', '仅第 1 页印主标题（推荐）'],
  ['every_page', '每页都印主标题'],
  ['none', '不印主标题'],
];
const SUBTITLE_DISPLAY_OPTS = [
  ['page_override', '每页印本页副标题（未填用整篇副标题）'],
  ['first_both', '第 1 页印整篇与本页副标题，其余页印本页'],
  ['global_only', '每页只印整篇副标题'],
  ['none', '不印副标题'],
];
const TITLE_SHORT = { first_page: '仅第 1 页', every_page: '每页都印', none: '不印' };
const SUBTITLE_SHORT = { page_override: '每页本页', first_both: '首页双副标题', global_only: '仅整篇副标题', none: '不印' };
const ISSUE_CAT_LABELS = { narrative_gap: '叙事断层', intent_drift: '偏离意图', unanswered_question: '问题未答', slogan_leap: '金句跳步', pacing_drop: '节奏流失', title_mismatch: '标题偏差', other: '其他建议' };
const YES_PARTIAL_NO = { yes: '已回答', partial: '部分回答', no: '未回答' };
const SLOGAN_CLEAR = { yes: '依然清晰', partial: '部分清晰', no: '较难看懂' };
const formatNarrativeProgress = (p) => {
  const phase = String(p?.phase || ''), msg = [p?.message, p?.detail].filter(Boolean).join(' · ');
  if (phase === 'blind_read') return msg ? `第 1/2 步：陌生读者盲读 · ${msg}` : '第 1/2 步：陌生读者盲读…';
  if (phase === 'editorial') return msg ? `第 2/2 步：对照意图编辑审查 · ${msg}` : '第 2/2 步：对照意图编辑审查…';
  return msg || '正在进行整篇叙事试读…';
};
const formatIssueDiscuss = (iss) => {
  const cat = ISSUE_CAT_LABELS[iss.category] || '叙事建议';
  const pages = (iss.affected_pages || []).length ? `（涉及：${iss.affected_pages.join('、')}）` : '';
  return `【整篇叙事试读 · ${cat}】${iss.where || ''}${pages}\n问题：${iss.problem || ''}\n建议改法：${iss.minimal_fix || ''}\n想和你一起讨论怎么调整这部分分镜。`;
};
const normMode = (val, opts, fallback) => (opts.some(([v]) => v === val) ? val : fallback);
const hasCls = (n, cls) => String(n?.className || '').split(/\s+/).includes(cls);
const findDesc = (node, pred) => {
  for (const c of node?.childNodes || []) if (c?.nodeType === 1) { if (pred(c)) return c; const hit = findDesc(c, pred); if (hit) return hit; }
  return null;
};

function panelsSummaryText(panels) {
  const list = panels || [];
  const dlgCount = list.reduce((sum, p) => sum + (p.dialogue || []).filter((d) => (d?.text || '').trim() || (d?.speaker || '').trim()).length, 0);
  const hasScreen = list.some((p) => (p.screen_text || '').trim());
  const parts = [`共 ${list.length} 格`, ...(dlgCount ? [`${dlgCount} 句对白`] : []), ...(hasScreen ? ['含屏幕字'] : [])];
  return `分格与文案详情（${parts.join(' · ')}，点击展开编辑）`;
}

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

function blankSpec(title, defaults = {}) {
  return {
    title: title || '未命名漫画',
    subtitle: '', footer: '', core_question: '', art_direction: '',
    title_display: normMode(defaults.title_display, TITLE_DISPLAY_OPTS, 'first_page'),
    subtitle_display: normMode(defaults.subtitle_display, SUBTITLE_DISPLAY_OPTS, 'page_override'),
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
  let headerDefaults = { title_display: 'first_page', subtitle_display: 'page_override' };
  let stalePages = new Set(), pageInfoByKey = new Map(), selectedDrawPages = new Set(), prevPageStates = new Map();
  let busyPages = new Set(), dirty = false, allPagesBusy = false, selectionUserTouched = false, lastStateSig = '';
  const busyWorks = new Set(), savingWorks = new Set(), reviewingWorks = new Set(), openPages = new Set(), dismissedPilotGuide = new Set(), rewriteDrafts = new Map();
  let rewriteState = null, rewriteTimer = null, headerSettingsOpen = false, sbHistoryOpen = false, restoringRev = false;
  let hasRefs = true, hasAnyCandidates = false, sbHistory = [];
  let narrativeReview = null, lastReviewId = '', reviewDismissed = false, blindReadOpen = false, reviewState = null, reviewTimer = null;
  const shortTime = (iso) => String(iso || '').replace('T', ' ').slice(0, 16);
  const isBusy = () => Boolean(workId && busyWorks.has(workId));
  const isSaving = () => Boolean(workId && savingWorks.has(workId));
  const isReviewing = () => Boolean(workId && reviewingWorks.has(workId));
  const isPageBusy = (pk) => allPagesBusy || busyPages.has(pk);
  const isAllPanelsOpen = () => Boolean(draftSpec?.pages?.length) && draftSpec.pages.every((p) => openPages.has(p.page_key));
  const syncToggleAllBtn = () => {
    const btn = findDesc(root, (n) => n.dataset?.togglePanelsAll === '1');
    if (btn) btn.textContent = isAllPanelsOpen() ? '收起全部分格' : '展开全部分格';
  };
  const headerSummaryText = () => {
    const td = normMode(draftSpec.title_display, TITLE_DISPLAY_OPTS, 'every_page');
    const sd = normMode(draftSpec.subtitle_display, SUBTITLE_DISPLAY_OPTS, 'page_override');
    const ft = (draftSpec.footer || '').trim();
    const parts = [`主标题：${TITLE_SHORT[td]}`, `副标题：${SUBTITLE_SHORT[sd]}`, ...(ft ? [`页脚：${ft.length > 24 ? `${ft.slice(0, 24)}…` : ft}`] : [])];
    return `页眉显示与页脚设置（${parts.join(' · ')}，点击展开）`;
  };

  function stopRewrite() {
    if (rewriteTimer) { clearInterval(rewriteTimer); rewriteTimer = null; }
    rewriteState = null;
  }

  function stopReview() {
    if (reviewTimer) { clearInterval(reviewTimer); reviewTimer = null; }
    reviewState = null;
  }

  function syncRewriteBar() {
    if (!rewriteState) return;
    const bar = findDesc(root, (n) => n.dataset?.rewriteLive === rewriteState.pageKey);
    if (!bar) return;
    const msgEl = findDesc(bar, (n) => hasCls(n, 'page-live-msg'));
    const secEl = findDesc(bar, (n) => hasCls(n, 'chat-activity-elapsed'));
    const stopBtn = findDesc(bar, (n) => n.dataset?.stopRewrite === '1');
    if (msgEl) msgEl.textContent = `正在改写 ${rewriteState.pageKey} 分镜：${rewriteState.message}`;
    if (secEl) secEl.textContent = `已用 ${Math.max(0, Math.floor((Date.now() - rewriteState.startedAt) / 1000))}s`;
    if (stopBtn) {
      stopBtn.disabled = Boolean(rewriteState.stopping);
      stopBtn.textContent = rewriteState.stopping ? '停止中…' : '停止';
    }
  }

  function syncReviewBar() {
    if (!reviewState) return;
    const bar = findDesc(root, (n) => n.dataset?.narrativeLive === '1');
    if (!bar) return;
    const msgEl = findDesc(bar, (n) => hasCls(n, 'page-live-msg'));
    const secEl = findDesc(bar, (n) => hasCls(n, 'chat-activity-elapsed'));
    const stopBtn = findDesc(bar, (n) => n.dataset?.stopNarrative === '1');
    if (msgEl) msgEl.textContent = `整篇叙事试读：${reviewState.message}`;
    if (secEl) secEl.textContent = `已用 ${Math.max(0, Math.floor((Date.now() - reviewState.startedAt) / 1000))}s`;
    if (stopBtn) {
      stopBtn.disabled = Boolean(reviewState.stopping);
      stopBtn.textContent = reviewState.stopping ? '停止中…' : '停止';
    }
  }

  async function cancelChatOp(kind) {
    if (!workId) return;
    const stateObj = kind === 'rewrite' ? rewriteState : reviewState;
    if (!stateObj || stateObj.stopping) return;
    const boundWorkId = workId;
    stateObj.stopping = true;
    if (kind === 'rewrite') syncRewriteBar(); else syncReviewBar();
    try {
      await api('POST', `/api/works/${encodeURIComponent(boundWorkId)}/chat-ops/cancel`, { kind });
    } catch (err) {
      if (stateObj === (kind === 'rewrite' ? rewriteState : reviewState)) {
        stateObj.stopping = false;
        if (kind === 'rewrite') syncRewriteBar(); else syncReviewBar();
      }
      cb.onNotify(err.message, 'error');
    }
  }

  function updateChatProgress(payload) {
    if (!payload) return;
    if (payload.kind === 'rewrite' && rewriteState) {
      if (payload.work_id && payload.work_id !== (rewriteState.workId || workId)) return;
      if (payload.page_key && payload.page_key !== rewriteState.pageKey) return;
      const msg = [payload.message, payload.detail].filter(Boolean).join(' · ');
      if (msg) { rewriteState.message = msg; syncRewriteBar(); }
    } else if (payload.kind === 'narrative_review' && reviewState) {
      if (payload.work_id && payload.work_id !== (reviewState.workId || workId)) return;
      reviewState.message = formatNarrativeProgress(payload);
      syncReviewBar();
    }
  }

  const pageDrawState = (pk) => {
    const info = pageInfoByKey.get(pk);
    if (!info || !info.hasCandidates) return { key: 'todo', label: '待绘制', pill: '', defaultSelected: true };
    if (info.stale || stalePages.has(pk) || !info.hasCurrent) return { key: 'changed', label: '分镜已改，待重画', pill: 'warn', defaultSelected: true };
    return { key: 'ready', label: '已有最新画稿', pill: 'good', defaultSelected: false };
  };
  const getOrderedSelected = () => (draftSpec?.pages || []).map((p) => p.page_key).filter((k) => selectedDrawPages.has(k));
  const syncDefaultSelection = () => {
    selectedDrawPages = new Set((draftSpec?.pages || []).map((p) => p.page_key).filter((k) => pageDrawState(k).defaultSelected));
    selectionUserTouched = false;
  };

  const markDirty = () => {
    if (!dirty) {
      dirty = true;
      const badge = root.querySelector('[data-dirty-pill]');
      if (badge) badge.hidden = false;
      const saveBtn = root.querySelector('[data-save-btn]');
      if (saveBtn) saveBtn.disabled = isBusy();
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

  function bindSelect(opts, value, fallback, ariaLabel, setter) {
    const sel = el('select', { className: 'field', 'aria-label': ariaLabel }, ...opts.map(([v, text]) => el('option', { value: v, text })));
    sel.value = normMode(value, opts, fallback);
    sel.addEventListener('change', () => { setter(sel.value); markDirty(); });
    return sel;
  }

  async function saveStoryboard() {
    if (!workId || !draftSpec || busyWorks.has(workId)) return false;
    const boundWorkId = workId;
    busyWorks.add(boundWorkId); savingWorks.add(boundWorkId); drawUI();
    try {
      const saved = await api('PUT', `/api/works/${encodeURIComponent(boundWorkId)}/storyboard`, { spec: draftSpec });
      if (workId !== boundWorkId) return false;
      serverSpec = clone(saved.spec);
      draftSpec = clone(saved.spec);
      serverRev = saved.revision;
      stalePages = new Set(saved.stale_pages || []);
      dirty = false;
      selectionUserTouched = false; lastStateSig = ''; prevPageStates.clear();
      cb.onNotify(`分镜已保存（第 ${saved.revision} 版）。`, 'good');
      await cb.onRefreshWork();
      return true;
    } catch (err) {
      if (workId === boundWorkId) cb.onNotify(err.message, 'error');
      return false;
    } finally {
      savingWorks.delete(boundWorkId); busyWorks.delete(boundWorkId);
      if (workId === boundWorkId) drawUI();
    }
  }

  async function startDraw(explicitKeys = null) {
    if (!workId || !draftSpec || busyWorks.has(workId)) return;
    const requested = Array.isArray(explicitKeys) ? [...explicitKeys] : getOrderedSelected();
    if (!requested.length) { cb.onNotify('请先勾选要绘制的页面。', 'info'); return; }
    if (requested.some(isPageBusy)) { cb.onNotify('所选页面中有正在处理中的页面，请等待完成或取消勾选该页。', 'info'); return; }
    if (dirty && !(await saveStoryboard())) return;
    const boundWorkId = workId;
    if (!boundWorkId || busyWorks.has(boundWorkId)) return;
    const valid = new Set((draftSpec?.pages || []).map((p) => p.page_key));
    const targets = requested.filter((k) => valid.has(k));
    if (!targets.length) { cb.onNotify('请先勾选要绘制的页面。', 'info'); return; }
    if (targets.some(isPageBusy)) { cb.onNotify('所选页面中有正在处理中的页面，请等待完成或取消勾选该页。', 'info'); return; }
    busyWorks.add(boundWorkId); drawUI();
    try {
      await api('POST', `/api/works/${encodeURIComponent(boundWorkId)}/draw`, { page_keys: targets, request_id: reqId() });
      if (workId !== boundWorkId) return;
      selectionUserTouched = false; lastStateSig = ''; prevPageStates.clear();
      const msg = targets.length === 1
        ? `已开始绘制页面 ${targets[0]}，可在「画稿与审阅」实时查看进展。`
        : `已开始绘制选中的 ${targets.length} 页，可在「画稿与审阅」实时查看进展。`;
      cb.onNotify(msg, 'good');
      cb.onSwitchTab('gallery');
      await cb.onRefreshWork();
    } catch (err) { if (workId === boundWorkId) cb.onNotify(err.message, 'error'); }
    finally { busyWorks.delete(boundWorkId); if (workId === boundWorkId) drawUI(); }
  }

  async function rewritePage(pageKey, instruction) {
    if (!workId || !instruction.trim() || busyWorks.has(workId)) return;
    if (dirty && !(await saveStoryboard())) return;
    const boundWorkId = workId;
    if (!boundWorkId || busyWorks.has(boundWorkId)) return;
    busyWorks.add(boundWorkId);
    stopRewrite();
    rewriteState = { workId: boundWorkId, pageKey, message: '正在连接创作助手…', startedAt: Date.now(), stopping: false, restored: false };
    rewriteTimer = setInterval(syncRewriteBar, 1000);
    rewriteTimer?.unref?.();
    drawUI();
    try {
      const res = await api('POST', `/api/works/${encodeURIComponent(boundWorkId)}/storyboard/pages/${encodeURIComponent(pageKey)}/rewrite`, { instruction: instruction.trim() });
      if (workId !== boundWorkId) return;
      stopRewrite();
      if (res?.stopped) { cb.onNotify('已停止改写本页分镜，原分镜已保留。', 'info'); return; }
      rewriteDrafts.delete(pageKey);
      serverSpec = clone(res.spec);
      draftSpec = clone(res.spec);
      serverRev = res.revision;
      stalePages = new Set(res.stale_pages || []);
      sbHistory = Array.isArray(res.history) ? res.history : sbHistory;
      dirty = false;
      selectionUserTouched = false; lastStateSig = ''; prevPageStates.clear();
      cb.onNotify(res.summary ? `页面已改写：${res.summary}` : '页面分镜已改写。', 'good');
      await cb.onRefreshWork();
    } catch (err) {
      if (workId === boundWorkId) { stopRewrite(); cb.onNotify(err.message, 'error'); }
    } finally {
      if (rewriteState?.workId === boundWorkId) stopRewrite();
      busyWorks.delete(boundWorkId);
      if (workId === boundWorkId) drawUI();
    }
  }

  async function runNarrativeReview(force = false) {
    if (!workId || !draftSpec || busyWorks.has(workId) || reviewingWorks.has(workId)) return;
    reviewDismissed = false;
    if (dirty && !(await saveStoryboard())) return;
    const boundWorkId = workId;
    if (!boundWorkId || busyWorks.has(boundWorkId) || reviewingWorks.has(boundWorkId)) return;
    reviewingWorks.add(boundWorkId);
    stopReview();
    reviewState = { workId: boundWorkId, message: '第 1/2 步：陌生读者盲读…', startedAt: Date.now(), stopping: false, restored: false };
    reviewTimer = setInterval(syncReviewBar, 1000);
    reviewTimer?.unref?.();
    drawUI();
    try {
      const res = await api('POST', `/api/works/${encodeURIComponent(boundWorkId)}/narrative-review/run`, { force: Boolean(force) });
      if (workId !== boundWorkId) return;
      stopReview();
      if (res?.stopped) { cb.onNotify('已停止整篇叙事试读。', 'info'); return; }
      narrativeReview = res; lastReviewId = res?.id || ''; reviewDismissed = false;
      if (res?.reused) cb.onNotify('已复用当前分镜与意图对应的有效试读结论（如需重新审阅可点「重新试读」）。', 'info');
      else { cb.onNotify('整篇叙事试读已完成。', 'good'); await cb.onRefreshWork(); }
    } catch (err) {
      if (workId === boundWorkId) { stopReview(); cb.onNotify(err.message, 'error'); }
    } finally {
      if (reviewState?.workId === boundWorkId) stopReview();
      reviewingWorks.delete(boundWorkId);
      if (workId === boundWorkId) drawUI();
    }
  }

  function focusPage(pageKey) {
    if (!pageKey || !draftSpec?.pages?.some((p) => p.page_key === pageKey)) return false;
    openPages.add(pageKey);
    drawUI();
    const card = findDesc(root, (n) => n.dataset?.pageKey === pageKey);
    if (card) {
      const drawer = findDesc(card, (n) => n.dataset?.panelsDrawer === pageKey);
      if (drawer) drawer.open = true;
      card.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
      const fld = findDesc(drawer || card, (n) => n.tag === 'textarea' || n.tag === 'input' || n.tagName === 'TEXTAREA' || n.tagName === 'INPUT');
      fld?.focus?.();
    }
    return true;
  }

  function renderNarrativeReviewCard(marks) {
    if (!narrativeReview || reviewDismissed) return null;
    const ed = narrativeReview.editorial || {}, br = narrativeReview.blind_read || {};
    const validKeys = new Set((draftSpec?.pages || []).map((p) => p.page_key));
    const issues = Array.isArray(ed.issues) ? ed.issues : [], strengths = Array.isArray(ed.strengths) ? ed.strengths : [];
    const passVerdict = ed.verdict === 'pass', cohPass = ed.narrative_coherence === 'pass';
    const intentPill = ed.intent_alignment === 'pass' ? ['good', '贴合创作意图'] : (ed.intent_alignment === 'drifted' ? ['danger', '疑似偏离意图'] : ['', '未设创作意图']);
    const blindItem = (label, text, items = null, emptyText = '') => el('div', { className: 'blind-read-item' },
      el('strong', { text: `${label}：` }), text ? text : null,
      Array.isArray(items) ? (items.length ? el('ul', null, ...items.map((x) => el('li', { text: x }))) : el('span', { className: 'hint', text: emptyText })) : null);
    const blindDrawer = el('details', { className: 'sb-sub-drawer', dataset: { blindReadDrawer: '1' }, open: blindReadOpen },
      el('summary', { text: '查看陌生读者独立盲读反馈' }),
      el('div', { className: 'review-drawer-body blind-read-list' },
        blindItem('读到的故事', br.perceived_story || '（未记录）'),
        blindItem('开头疑问', br.opening_question || '（未识别出明确开头提问）'),
        blindItem('结尾是否回答', `${YES_PARTIAL_NO[br.question_answered] || br.question_answered || '未判定'}${br.answer_evidence ? ` · ${br.answer_evidence}` : ''}`),
        blindItem('删去金句是否仍能看懂', `${SLOGAN_CLEAR[br.without_slogan_clear] || br.without_slogan_clear || '未判定'}${br.without_slogan_note ? ` · ${br.without_slogan_note}` : ''}`),
        blindItem('读者收获', br.reader_takeaway || '（未记录）'),
        blindItem('令人困惑的跳跃', '', (br.confusing_jumps || []).map((j) => `${j.page_key}：${j.description}${j.evidence ? `（依据：${j.evidence}）` : ''}`), '未发现明显跳跃'),
        blindItem('缺失的衔接/断链', '', (br.missing_links || []).map((m) => `${(m.page_keys || []).join(' → ')}：${m.description}${m.evidence ? `（依据：${m.evidence}）` : ''}`), '未发现明显断链'),
        blindItem('可能流失的页面', '', (br.drop_off_pages || []).map((d) => `${d.page_key}：${d.reason}`), '未发现明显流失页'),
      ),
    );
    let lastBrOpen = blindReadOpen;
    blindDrawer.addEventListener('toggle', () => { if (blindDrawer.open !== lastBrOpen) { lastBrOpen = blindDrawer.open; blindReadOpen = blindDrawer.open; } });
    return el('section', { className: 'card review-card', dataset: { narrativeReviewCard: '1' } },
      el('div', { className: 'card-header' },
        el('div', { className: 'row-wrap' },
          el('strong', { text: '整篇叙事试读' }),
          el('span', { className: `pill ${passVerdict ? 'good' : 'warn'}`, text: passVerdict ? '整篇通过' : '建议关注以下问题', dataset: { reviewVerdict: ed.verdict || '' } }),
          el('span', { className: `pill ${cohPass ? 'good' : 'warn'}`, text: cohPass ? '叙事连贯' : '叙事需关注', dataset: { reviewCoherence: ed.narrative_coherence || '' } }),
          el('span', { className: `pill${intentPill[0] ? ` ${intentPill[0]}` : ''}`, text: intentPill[1], dataset: { reviewIntent: ed.intent_alignment || 'no_intent' } }),
          narrativeReview.reused ? el('span', { className: 'pill', text: '已复用有效结论' }) : null,
        ),
        el('div', { className: 'row-wrap' },
          el('button', { type: 'button', className: 'sm', text: isReviewing() ? '试读中…' : '重新试读', disabled: isBusy() || isReviewing(), dataset: { narrativeRerun: '1' }, onClick: () => runNarrativeReview(true) }),
          el('button', { type: 'button', className: 'sm quiet', text: '忽略，先继续绘制', dataset: { narrativeDismiss: '1' }, onClick: () => { reviewDismissed = true; drawUI(); } }),
        ),
      ),
      narrativeReview.stale ? el('div', { className: 'alert-banner', dataset: { reviewStale: '1' }, text: `结论已过期（${(narrativeReview.stale_reasons || []).join('、') || '内容已更新'}），建议点击「重新试读」获取最新反馈。` }) : null,
      ed.summary ? el('p', { className: 'review-summary', text: ed.summary }) : null,
      (ed.narrative_coherence_summary || ed.intent_alignment_summary) ? el('div', { className: 'review-notes' },
        ed.narrative_coherence_summary ? el('p', { className: 'hint' }, el('strong', { text: '叙事连贯：' }), ed.narrative_coherence_summary) : null,
        ed.intent_alignment_summary ? el('p', { className: 'hint' }, el('strong', { text: '意图对照：' }), ed.intent_alignment_summary) : null,
      ) : null,
      strengths.length ? el('div', { className: 'review-strengths' }, el('strong', { text: '已成立的亮点' }), el('ul', null, ...strengths.map((s) => el('li', { text: s })))) : null,
      issues.length ? el('div', { className: 'review-issues' }, ...issues.map((iss) => {
        const affected = Array.isArray(iss.affected_pages) ? iss.affected_pages : [];
        const firstPk = affected.find((pk) => validKeys.has(pk)) || '';
        return el('div', { className: 'review-issue', dataset: { issueId: iss.id || '' } },
          el('div', { className: 'row-wrap' },
            el('span', { className: `pill ${iss.category === 'intent_drift' ? 'danger' : 'warn'}`, text: ISSUE_CAT_LABELS[iss.category] || '叙事建议' }),
            el('strong', { text: iss.where || '整篇结构' }),
            ...affected.map((pk) => el('span', { className: 'pill accent', text: marks[pk] ? `${pk}（${marks[pk]}）` : pk })),
          ),
          el('p', { text: iss.problem || '' }),
          iss.evidence ? el('p', { className: 'hint', text: `判断依据：${iss.evidence}` }) : null,
          iss.reader_impact ? el('p', { className: 'hint', text: `为何影响理解：${iss.reader_impact}` }) : null,
          iss.minimal_fix ? el('p', { text: `最小修改方案：${iss.minimal_fix}` }) : null,
          el('div', { className: 'row-wrap' },
            firstPk ? el('button', { type: 'button', className: 'sm', text: '定位分镜', dataset: { locatePage: firstPk }, onClick: () => focusPage(firstPk) }) : null,
            el('button', { type: 'button', className: 'sm', text: '发到讨论区', dataset: { discussIssue: iss.id || '' }, onClick: () => cb.onDiscussSuggestion?.(formatIssueDiscuss(iss)) }),
            firstPk ? el('button', { type: 'button', className: 'sm primary', text: `按建议重写 ${firstPk}`, disabled: isBusy(), dataset: { rewriteIssuePage: firstPk }, onClick: () => rewritePage(firstPk, iss.minimal_fix || iss.problem || '') }) : null,
          ),
        );
      })) : (passVerdict ? el('div', { className: 'review-pass-box', dataset: { reviewPass: '1' }, text: '整篇叙事清晰连贯，可以直接进入绘制；如需局部微调也可随时继续编辑分镜。' }) : null),
      blindDrawer,
    );
  }

  function renderPanel(page, panel, pIdx, onSummary = null) {
    const dlgList = el('div', { className: 'dlg-list' });
    (panel.dialogue || []).forEach((dlg, dIdx) => {
      dlgList.append(el('div', { className: 'dialogue-row' },
        bindField(el('input', { type: 'text', placeholder: '说话人', 'aria-label': `第${pIdx + 1}格说话人${dIdx + 1}` }), () => dlg.speaker, (v) => { dlg.speaker = v; onSummary?.(); }),
        bindField(el('input', { type: 'text', placeholder: '对白内容（将准确画入画面）', 'aria-label': `第${pIdx + 1}格对白${dIdx + 1}` }), () => dlg.text, (v) => { dlg.text = v; onSummary?.(); }),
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
      el('div', { className: 'sb-meta-grid' },
        el('div', null, el('label', { text: '镜头焦点' }), bindField(el('input', { className: 'field', type: 'text' }), () => panel.shot_focus, (v) => { panel.shot_focus = v; })),
        el('div', null, el('label', { text: '界面标签' }), bindField(el('input', { className: 'field', type: 'text' }), () => panel.interface_label, (v) => { panel.interface_label = v; })),
      ),
      el('label', { text: '屏幕 / 代码文字（原样呈现）' }),
      bindField(el('textarea', { rows: 2, className: 'field mono' }), () => panel.screen_text, (v) => { panel.screen_text = v; onSummary?.(); }),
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
    const pk = page.page_key;
    const rewriteInput = el('input', {
      type: 'text', className: 'field', placeholder: '输入改写要求，例如：把第 2 格换成终端报错对比…',
      'aria-label': `重写 ${pk} 要求`, value: rewriteDrafts.get(pk) || '',
      onInput: (e) => { if (e.target.value) rewriteDrafts.set(pk, e.target.value); else rewriteDrafts.delete(pk); },
    });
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

    const st = pageDrawState(pk), pkBusy = isPageBusy(pk), isAppendix = page.role === 'appendix';
    const showLocalEditHint = Boolean(pageInfoByKey.get(pk)?.hasAdopted || st.key === 'changed');
    const isRewriting = Boolean(rewriteState && rewriteState.workId === workId && rewriteState.pageKey === pk);
    const drawChk = el('input', {
      type: 'checkbox', checked: selectedDrawPages.has(pk),
      'aria-label': `参与绘制 ${pk}`, dataset: { drawCheck: pk },
      onChange: (e) => {
        selectionUserTouched = true;
        if (e.target.checked) selectedDrawPages.add(pk);
        else selectedDrawPages.delete(pk);
        drawUI();
      },
    });
    const subField = el('div', null, el('label', { text: '本页副标题（留空沿用主副标题）' }), bindField(el('input', { className: 'field', type: 'text' }), () => page.subtitle, (v) => { page.subtitle = v; }));
    const purposeField = bindField(el('input', { className: 'field', type: 'text' }), () => page.purpose, (v) => { page.purpose = v; });
    const panelsSummary = el('summary', { text: panelsSummaryText(page.panels) });
    const syncPanelsSummary = () => { panelsSummary.textContent = panelsSummaryText(page.panels); };
    const isOpen = openPages.has(pk);
    const panelsDrawer = el('details', { className: 'sb-panels-drawer', dataset: { panelsDrawer: pk }, open: isOpen },
      panelsSummary,
      el('div', { className: 'review-drawer-body' },
        ...page.panels.map((panel, pIdx) => renderPanel(page, panel, pIdx, syncPanelsSummary)),
        el('div', { className: 'row-between sb-add-panel' },
          page.panels.length < 12 ? el('button', {
            type: 'button', className: 'sm', text: '+ 添加分格',
            onClick: () => { page.panels.push({ scene: '', shot_focus: '', dialogue: [], screen_text: '', interface_label: '', diagram: {} }); markDirty(); drawUI(); },
          }) : el('span', { className: 'hint', text: '单页最多 12 格' }),
        ),
        el('div', { className: 'revise-bar' },
          rewriteInput,
          el('button', { type: 'button', className: 'sm', text: isRewriting ? '改写中…' : '重写本页', disabled: isBusy(), onClick: () => rewritePage(pk, rewriteInput.value) }),
        ),
      ),
    );
    let lastOpen = isOpen;
    panelsDrawer.addEventListener('toggle', () => {
      if (panelsDrawer.open === lastOpen) return;
      lastOpen = panelsDrawer.open;
      if (panelsDrawer.open) openPages.add(pk); else openPages.delete(pk);
      syncToggleAllBtn();
    });

    return el('article', { className: 'card', dataset: { pageKey: pk } },
      el('div', { className: 'card-header' },
        el('div', { className: 'row-wrap' },
          el('strong', { text: `第 ${idx + 1} 页 · ${pk}` }),
          el('span', { className: 'pill accent', text: marks[pk] || '' }),
          el('span', { className: `pill${st.pill ? ` ${st.pill}` : ''}`, text: st.label, dataset: { drawStatus: st.key } }),
          el('span', { className: 'pill', text: `${page.panels.length} 格` }),
        ),
        el('div', { className: 'page-toolbar' },
          el('label', { className: 'check-inline page-draw-check' }, drawChk, '参与绘制'),
          el('button', {
            type: 'button', className: 'sm', text: pkBusy ? '绘制中…' : '绘制此页', disabled: isBusy() || pkBusy,
            dataset: { drawPageBtn: pk }, onClick: () => startDraw([pk]),
          }),
          roleSel,
          el('button', { type: 'button', className: 'sm quiet', text: '上移', disabled: idx === 0, onClick: () => move(-1) }),
          el('button', { type: 'button', className: 'sm quiet', text: '下移', disabled: idx === draftSpec.pages.length - 1, onClick: () => move(1) }),
          draftSpec.pages.length > 1 ? el('button', {
            type: 'button', className: 'sm quiet danger', text: '删页',
            onClick: () => { selectedDrawPages.delete(pk); openPages.delete(pk); draftSpec.pages.splice(idx, 1); markDirty(); drawUI(); },
          }) : null,
        ),
      ),
      showLocalEditHint ? el('p', {
        className: 'hint', dataset: { localEditHint: pk },
        text: '提示：仅修改本页文案只会让本页过期，不会重画其他页或丢失历史采用版本；但原生整页重绘可能会微调本页画面细节。',
      }) : null,
      isAppendix ? el('div', { className: 'sb-meta-grid' },
        el('div', null, el('label', { text: '页码标签（附页可选）' }), bindField(el('input', { className: 'field', type: 'text', placeholder: '附页' }), () => page.page_label, (v) => { page.page_label = v; }, true)),
        subField,
      ) : el('div', { className: 'sb-page-meta' },
        subField,
        el('div', null, el('label', { text: '本页叙事目标' }), purposeField),
      ),
      isAppendix ? el('label', { text: '本页叙事目标' }) : null,
      isAppendix ? purposeField : null,
      isRewriting ? el('div', { className: 'page-live-bar', role: 'status', dataset: { rewriteLive: pk } },
        el('div', { className: 'page-live-info' },
          el('span', { className: 'pulse-dot', 'aria-hidden': 'true' }),
          el('span', { className: 'page-live-msg', text: `正在改写 ${pk} 分镜：${rewriteState.message}` }),
        ),
        el('div', { className: 'page-live-actions' },
          el('span', { className: 'chat-activity-elapsed', text: `已用 ${Math.max(0, Math.floor((Date.now() - rewriteState.startedAt) / 1000))}s` }),
          el('button', {
            type: 'button', className: 'sm danger', text: rewriteState.stopping ? '停止中…' : '停止',
            disabled: Boolean(rewriteState.stopping), dataset: { stopRewrite: '1' }, onClick: () => cancelChatOp('rewrite'),
          }),
        ),
      ) : null,
      panelsDrawer,
    );
  }

  function drawUI(resetScroll = false) {
    const savedTop = !resetScroll && typeof root.scrollTop === 'number' ? root.scrollTop : 0;
    clear(root);
    if (!workId) { root.append(el('div', { className: 'card-empty', text: '请先选择或新建一篇作品。' })); root.scrollTop = 0; return; }
    if (!draftSpec) {
      root.append(el('div', { className: 'card-empty' },
        el('p', { text: '当前还没有分镜与文案。可在左侧点击「生成分镜」，或手动创建空白分镜开始编辑。' }),
        el('button', {
          type: 'button', className: 'primary', text: '+ 手动新建分镜',
          onClick: () => { draftSpec = blankSpec(workTitle, headerDefaults); dirty = true; openPages.clear(); openPages.add('p1'); headerSettingsOpen = false; syncDefaultSelection(); drawUI(true); },
        }),
      ));
      root.scrollTop = 0;
      return;
    }
    const marks = computeMarks(draftSpec.pages);
    const orderedSel = getOrderedSelected(), selCount = orderedSel.length, selHasBusy = orderedSel.some(isPageBusy);
    const allSelected = draftSpec.pages.length > 0 && selCount === draftSpec.pages.length;
    const allOpen = isAllPanelsOpen();
    root.append(el('div', { className: 'sticky-bar' },
      el('div', { className: 'row-wrap' },
        el('span', { className: 'pill', text: serverRev ? `分镜第 ${serverRev} 版` : '新建分镜' }),
        el('span', { className: 'pill warn', text: '有未保存修改', hidden: !dirty, dataset: { dirtyPill: '1' } }),
        el('button', {
          type: 'button', className: 'sm', text: '仅选待绘', dataset: { selectPendingBtn: '1' },
          onClick: () => { syncDefaultSelection(); drawUI(); },
        }),
        el('button', {
          type: 'button', className: 'sm', text: allSelected ? '取消全选' : '全选', dataset: { selectAllBtn: '1' },
          onClick: () => { selectedDrawPages = allSelected ? new Set() : new Set(draftSpec.pages.map((p) => p.page_key)); selectionUserTouched = true; drawUI(); },
        }),
        el('button', {
          type: 'button', className: 'sm', text: allOpen ? '收起全部分格' : '展开全部分格', dataset: { togglePanelsAll: '1' },
          onClick: () => {
            if (isAllPanelsOpen()) openPages.clear();
            else for (const p of draftSpec.pages) openPages.add(p.page_key);
            drawUI();
          },
        }),
        selCount === 0 ? el('span', { className: 'hint', text: '请先勾选要绘制的页面', dataset: { drawHint: '1' } }) : null,
      ),
      el('div', { className: 'row-wrap' },
        el('button', {
          type: 'button', className: 'sm', text: '放弃修改', hidden: !dirty || !serverSpec, dataset: { discardBtn: '1' },
          onClick: () => {
            draftSpec = clone(serverSpec); dirty = false;
            const valid = new Set(draftSpec.pages.map((p) => p.page_key));
            for (const k of [...openPages]) if (!valid.has(k)) openPages.delete(k);
            syncDefaultSelection(); drawUI();
          },
        }),
        el('button', { type: 'button', className: 'sm', text: isSaving() ? '保存中…' : '保存分镜', disabled: isBusy(), dataset: { saveBtn: '1' }, onClick: saveStoryboard }),
        el('button', { type: 'button', className: 'sm', text: isReviewing() ? '试读中…' : '整篇叙事试读', disabled: isBusy() || isReviewing(), dataset: { narrativeReviewBtn: '1' }, onClick: () => runNarrativeReview(false) }),
        el('button', {
          type: 'button', className: 'sm primary', text: `绘制选中页（${selCount}）`,
          title: selCount === 0 ? '请先勾选要绘制的页面' : (selHasBusy ? '选中页面中有正在处理中的页面，请等待完成或取消勾选该页' : `绘制选中的 ${selCount} 页`),
          disabled: isBusy() || selCount === 0 || selHasBusy, dataset: { drawBtn: '1' }, onClick: () => startDraw(),
        }),
      ),
    ));

    if (draftSpec.pages.length >= 3 && !hasRefs && !hasAnyCandidates && !dismissedPilotGuide.has(workId)) {
      const firstPk = draftSpec.pages[0].page_key;
      root.append(el('div', { className: 'ref-guide-banner', role: 'note', dataset: { pilotGuide: '1' } },
        el('span', { className: 'ref-guide-text', text: '当前还没有样页与角色参考图，一次性批量绘制多页时若画风、人物或工位构图不理想，后续返工成本较高。建议先只画第 1 页试水，满意后加入角色参考图再批量绘制其余页。' }),
        el('div', { className: 'ref-guide-actions' },
          el('button', {
            type: 'button', className: 'sm primary', text: '先只画第 1 页试水',
            disabled: isBusy() || isPageBusy(firstPk), dataset: { pilotDrawBtn: '1' },
            onClick: () => startDraw([firstPk]),
          }),
          el('button', {
            type: 'button', className: 'sm quiet', text: '暂不需要',
            dataset: { pilotDismissBtn: '1' },
            onClick: () => { dismissedPilotGuide.add(workId); drawUI(); },
          }),
        ),
      ));
    }

    if (reviewState && reviewState.workId === workId) {
      root.append(el('div', { className: 'page-live-bar', role: 'status', dataset: { narrativeLive: '1' } },
        el('div', { className: 'page-live-info' }, el('span', { className: 'pulse-dot', 'aria-hidden': 'true' }), el('span', { className: 'page-live-msg', text: `整篇叙事试读：${reviewState.message}` })),
        el('div', { className: 'page-live-actions' },
          el('span', { className: 'chat-activity-elapsed', text: `已用 ${Math.max(0, Math.floor((Date.now() - reviewState.startedAt) / 1000))}s` }),
          el('button', {
            type: 'button', className: 'sm danger', text: reviewState.stopping ? '停止中…' : '停止',
            disabled: Boolean(reviewState.stopping), dataset: { stopNarrative: '1' }, onClick: () => cancelChatOp('narrative_review'),
          }),
        ),
      ));
    }
    const reviewCard = renderNarrativeReviewCard(marks);
    if (reviewCard) root.append(reviewCard);

    const charsBox = el('div');
    (draftSpec.characters || []).forEach((ch, idx) => {
      charsBox.append(el('div', { className: 'char-row' },
        bindField(el('input', { type: 'text', placeholder: '角色名' }), () => ch.name, (v) => { ch.name = v; }),
        bindField(el('input', { type: 'text', placeholder: '外观与服装特征' }), () => ch.appearance, (v) => { ch.appearance = v; }),
        el('button', { type: 'button', className: 'sm danger', text: '删', onClick: () => { draftSpec.characters.splice(idx, 1); markDirty(); drawUI(); } }),
      ));
    });

    const headerSummary = el('summary', { text: headerSummaryText() });
    const syncHeaderSummary = () => { headerSummary.textContent = headerSummaryText(); };
    const headerDrawer = el('details', { className: 'sb-sub-drawer', dataset: { headerSettings: '1' }, open: headerSettingsOpen },
      headerSummary,
      el('div', { className: 'review-drawer-body' },
        el('div', { className: 'sb-meta-grid' },
          el('div', null, el('label', { text: '主标题显示' }), bindSelect(TITLE_DISPLAY_OPTS, draftSpec.title_display, 'every_page', '主标题显示', (v) => { draftSpec.title_display = v; syncHeaderSummary(); })),
          el('div', null, el('label', { text: '副标题显示' }), bindSelect(SUBTITLE_DISPLAY_OPTS, draftSpec.subtitle_display, 'page_override', '副标题显示', (v) => { draftSpec.subtitle_display = v; syncHeaderSummary(); })),
        ),
        el('label', { text: '页脚' }),
        bindField(el('input', { className: 'field', type: 'text', 'aria-label': '页脚' }), () => draftSpec.footer, (v) => { draftSpec.footer = v; syncHeaderSummary(); }),
      ),
    );
    let lastHeaderOpen = headerSettingsOpen;
    headerDrawer.addEventListener('toggle', () => {
      if (headerDrawer.open === lastHeaderOpen) return;
      lastHeaderOpen = headerDrawer.open;
      headerSettingsOpen = headerDrawer.open;
    });

    const handleRestoreStoryboard = async (revision) => {
      if (!workId || restoringRev || isBusy()) return;
      if (dirty && typeof cb.onConfirm === 'function') {
        const ok = await cb.onConfirm('恢复历史分镜？', `当前分镜有未保存修改，恢复第 ${revision} 版会丢弃未保存编辑（会生成新的分镜版本号，已有采用画稿映射尽量保留）。`, '确认恢复');
        if (!ok) return;
      }
      const boundWorkId = workId;
      restoringRev = true; busyWorks.add(boundWorkId); drawUI();
      try {
        const res = await api('POST', `/api/works/${encodeURIComponent(boundWorkId)}/storyboard/restore`, { revision });
        if (workId !== boundWorkId) return;
        serverSpec = clone(res.spec); draftSpec = clone(res.spec); serverRev = res.revision;
        stalePages = new Set(res.stale_pages || []);
        sbHistory = Array.isArray(res.history) ? res.history : sbHistory;
        dirty = false; selectionUserTouched = false; lastStateSig = ''; prevPageStates.clear();
        cb.onNotify(`已恢复分镜第 ${revision} 版（新版本号第 ${res.revision} 版）。`, 'good');
        await cb.onRefreshWork();
      } catch (err) {
        if (workId === boundWorkId) cb.onNotify(err.message, 'error');
      } finally {
        restoringRev = false; busyWorks.delete(boundWorkId);
        if (workId === boundWorkId) drawUI();
      }
    };

    let sbHistoryDrawer = null;
    if (serverRev > 0 && sbHistory.length > 0) {
      const histBody = el('div', { className: 'review-drawer-body' });
      for (const h of sbHistory) {
        const isCurrent = h.revision === serverRev;
        histBody.append(el('div', { className: 'intent-history-row' },
          el('div', { className: 'intent-history-meta' },
            el('div', { className: 'row-wrap' },
              el('span', { className: `pill${isCurrent ? ' good' : ''}`, text: `第 ${h.revision} 版` }),
              el('span', { className: 'pill', text: `${h.page_count ?? 0} 页` }),
              h.created_at ? el('span', { className: 'hint', text: shortTime(h.created_at) }) : null,
            ),
            el('span', { className: 'hint', text: h.title || '（无标题）' }),
          ),
          el('button', {
            type: 'button', className: 'sm', text: isCurrent ? '当前版本' : '恢复此版',
            disabled: isCurrent || isBusy() || restoringRev,
            dataset: { sbRestore: String(h.revision) },
            onClick: () => handleRestoreStoryboard(h.revision),
          }),
        ));
      }
      sbHistoryDrawer = el('details', { className: 'sb-sub-drawer intent-history', open: sbHistoryOpen, dataset: { sbHistory: '1' } },
        el('summary', { text: `分镜历史版本（共 ${sbHistory.length} 版）` }),
        histBody,
      );
      sbHistoryDrawer.addEventListener('toggle', () => { sbHistoryOpen = sbHistoryDrawer.open; });
    }

    root.append(el('section', { className: 'card' },
      el('h3', { text: '漫画抬头与整体风格' }),
      el('div', { className: 'sb-meta-grid' },
        el('div', null, el('label', { text: '漫画标题' }), bindField(el('input', { className: 'field', type: 'text', 'aria-label': '漫画标题' }), () => draftSpec.title, (v) => { draftSpec.title = v; })),
        el('div', null, el('label', { text: '副标题' }), bindField(el('input', { className: 'field', type: 'text', 'aria-label': '副标题' }), () => draftSpec.subtitle, (v) => { draftSpec.subtitle = v; })),
      ),
      el('label', { text: '核心问题' }),
      bindField(el('input', { className: 'field', type: 'text', 'aria-label': '核心问题' }), () => draftSpec.core_question, (v) => { draftSpec.core_question = v; }),
      el('label', { text: '画面与美术风格' }),
      bindField(el('textarea', { rows: 3, className: 'field', 'aria-label': '画面风格' }), () => draftSpec.art_direction, (v) => { draftSpec.art_direction = v; }),
      el('div', { className: 'row-between' },
        el('label', { text: '出场角色设定' }),
        el('button', {
          type: 'button', className: 'sm', text: '+ 添加角色',
          onClick: () => { draftSpec.characters = draftSpec.characters || []; draftSpec.characters.push({ name: '', appearance: '' }); markDirty(); drawUI(); },
        }),
      ),
      charsBox,
      headerDrawer,
      sbHistoryDrawer,
    ));

    draftSpec.pages.forEach((page, idx) => root.append(renderPage(page, idx, marks)));

    if (draftSpec.pages.length < MAX_STORYBOARD_PAGES) {
      root.append(el('button', {
        type: 'button', className: 'field', text: '+ 添加页面',
        onClick: () => {
          const nk = nextPageKey(draftSpec.pages);
          draftSpec.pages.push({
            page_key: nk, role: 'main', subtitle: '', page_label: '', purpose: '',
            panels: [{ scene: '补充画面场景描述', shot_focus: '', dialogue: [], screen_text: '', interface_label: '', diagram: {} }],
          });
          selectedDrawPages.add(nk);
          openPages.add(nk);
          markDirty(); drawUI();
        },
      }));
    } else {
      root.append(el('p', { className: 'hint', dataset: { pageLimitHint: '1' }, text: `单篇分镜最多 ${MAX_STORYBOARD_PAGES} 页。` }));
    }
    root.scrollTop = resetScroll ? 0 : savedTop;
  }

  function render(detail, opts = {}) {
    const nextId = detail?.work?.id || null;
    const switched = nextId !== workId;
    if (switched) { stopRewrite(); stopReview(); openPages.clear(); rewriteDrafts.clear(); headerSettingsOpen = false; sbHistoryOpen = false; restoringRev = false; narrativeReview = null; lastReviewId = ''; reviewDismissed = false; blindReadOpen = false; }
    const force = Boolean(opts?.force);
    const prevRev = serverRev;
    workId = nextId;
    hasRefs = !Array.isArray(detail?.references) || detail.references.length > 0 || Boolean(detail?.project?.references?.length);
    hasAnyCandidates = Array.isArray(detail?.pages) && detail.pages.some((p) => Array.isArray(p?.candidates) && p.candidates.length > 0);
    const ops = Array.isArray(detail?.active_chat_ops) ? detail.active_chat_ops : [];
    const rwOp = ops.find((o) => o?.kind === 'rewrite');
    if (rwOp && !busyWorks.has(workId)) {
      const startedMs = Date.parse(rwOp.started_at || '') || Date.now();
      if (!rewriteState || rewriteState.workId !== workId || rewriteState.pageKey !== rwOp.page_key || !rewriteState.restored) {
        stopRewrite();
        rewriteState = { workId, pageKey: rwOp.page_key || '', message: rwOp.message || '正在改写本页分镜…', startedAt: startedMs, stopping: Boolean(rwOp.stopping), restored: true };
        rewriteTimer = setInterval(syncRewriteBar, 1000);
        rewriteTimer?.unref?.();
      } else {
        rewriteState.stopping = Boolean(rwOp.stopping);
        if (rwOp.message) rewriteState.message = rwOp.message;
      }
    } else if (!rwOp && rewriteState?.restored) {
      stopRewrite();
    }
    const nrOp = ops.find((o) => o?.kind === 'narrative_review');
    if (nrOp && !reviewingWorks.has(workId)) {
      const startedMs = Date.parse(nrOp.started_at || '') || Date.now();
      if (!reviewState || reviewState.workId !== workId || !reviewState.restored) {
        stopReview();
        reviewState = { workId, message: nrOp.message || '第 1/2 步：陌生读者盲读…', startedAt: startedMs, stopping: Boolean(nrOp.stopping), restored: true };
        reviewTimer = setInterval(syncReviewBar, 1000);
        reviewTimer?.unref?.();
      } else {
        reviewState.stopping = Boolean(nrOp.stopping);
        if (nrOp.message) reviewState.message = nrOp.message;
      }
    } else if (!nrOp && reviewState?.restored) {
      stopReview();
    }
    if (detail && 'narrative_review' in detail) {
      const nextRev = detail.narrative_review || null;
      if (nextRev?.id && nextRev.id !== lastReviewId) reviewDismissed = false;
      narrativeReview = nextRev;
      lastReviewId = nextRev?.id || '';
    }
    workTitle = detail?.work?.title || '';
    const hd = detail?.header_defaults || {};
    headerDefaults = {
      title_display: normMode(hd.title_display, TITLE_DISPLAY_OPTS, 'first_page'),
      subtitle_display: normMode(hd.subtitle_display, SUBTITLE_DISPLAY_OPTS, 'page_override'),
    };
    busyPages = new Set(); allPagesBusy = false;
    if (detail?.busy_pages && typeof detail.busy_pages === 'object') {
      for (const pk of Object.keys(detail.busy_pages)) busyPages.add(pk);
    } else {
      const jobs = Array.isArray(detail?.active_jobs) ? detail.active_jobs : (detail?.active_job ? [detail.active_job] : []);
      for (const j of jobs) {
        const keys = Array.isArray(j?.snapshot?.page_keys) ? j.snapshot.page_keys : [];
        if (keys.length) for (const pk of keys) busyPages.add(pk);
        else allPagesBusy = true;
      }
    }
    const sb = detail?.storyboard || null;
    sbHistory = Array.isArray(sb?.history) ? sb.history : [];
    stalePages = new Set(sb?.stale_pages || []);
    pageInfoByKey = new Map((detail?.pages || []).map((p) => [p.page_key, {
      hasCurrent: Boolean(p.has_current_candidate),
      hasAdopted: Boolean(p.adopted_candidate_id),
      stale: Boolean(p.stale),
      hasCandidates: Boolean(p.candidates?.length),
    }]));
    if (!switched && !force && dirty) {
      const orderedSel = getOrderedSelected(), selHasBusy = orderedSel.some(isPageBusy);
      const drawBtn = root.querySelector('[data-draw-btn]');
      if (drawBtn) {
        drawBtn.disabled = isBusy() || orderedSel.length === 0 || selHasBusy;
        drawBtn.setAttribute('title', orderedSel.length === 0 ? '请先勾选要绘制的页面' : (selHasBusy ? '选中页面中有正在处理中的页面，请等待完成或取消勾选该页' : `绘制选中的 ${orderedSel.length} 页`));
      }
      root.querySelectorAll?.('[data-draw-page-btn]')?.forEach((b) => {
        const pkBusy = isPageBusy(b.dataset?.drawPageBtn || '');
        b.disabled = isBusy() || pkBusy; b.textContent = pkBusy ? '绘制中…' : '绘制此页';
      });
      return;
    }
    serverRev = sb?.revision || 0;
    serverSpec = sb?.spec ? clone(sb.spec) : null;
    draftSpec = sb?.spec ? clone(sb.spec) : null;
    dirty = false;
    const nextStates = new Map((draftSpec?.pages || []).map((p) => [p.page_key, pageDrawState(p.page_key).key]));
    for (const k of [...openPages]) if (!nextStates.has(k)) openPages.delete(k);
    const nextSig = [...nextStates.entries()].map(([k, v]) => `${k}:${v}`).join(',');
    if (switched || serverRev !== prevRev || (nextSig !== lastStateSig && !selectionUserTouched)) {
      syncDefaultSelection();
    } else {
      const valid = new Set(nextStates.keys());
      for (const k of [...selectedDrawPages]) if (!valid.has(k)) selectedDrawPages.delete(k);
      if (nextSig !== lastStateSig) {
        for (const [k, st] of nextStates) {
          if (prevPageStates.get(k) !== st) {
            if (st === 'ready') selectedDrawPages.delete(k);
            else selectedDrawPages.add(k);
          }
        }
      }
    }
    prevPageStates = nextStates;
    lastStateSig = nextSig;
    drawUI(switched);
  }

  return { render, updateChatProgress, focusPage, isDirty: () => dirty, resetDirty: () => { dirty = false; } };
}
