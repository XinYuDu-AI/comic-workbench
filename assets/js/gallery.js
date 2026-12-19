import { api, clear, downloadFile, el, loadAuthImage, reqId } from './api.js';

const CHECK_BADGE = {
  pass: { text: '完全一致', cls: 'good' }, differ: { text: '疑似差异', cls: 'warn' },
  uncertain: { text: '建议目视确认', cls: 'warn' }, invalid: { text: '需重新核对', cls: 'danger' },
};
const REVIEW_DIM = { copy: '文案准确', meaning: '事实叙事', reference: '人物美术', composition: '画面可读', intent: '修订意图' };
const DIM_STATUS = { pass: '通过', change: '需改', uncertain: '待定' };
const STATIC_LOC = { title: '主标题', subtitle: '副标题', footer: '页脚', page_mark: '页码' };
const BUSY_LABEL = { draw: '绘制中…', revise: '修订中…', redraw: '重画中…', check: '核对中…' };
const LIVE_PREFIX = { draw: '正在绘制本页', revise: '正在修订本页', redraw: '正在重画本页', check: '正在核对本页' };
const STAGE_PREFIX = { text_read: '正在盲读核字', review: '正在 5 维复核', repair: '正在自动修复' };
const STAGE_BUSY_LABEL = { text_read: '核字中…', review: '复核中…', repair: '修复中…' };
const RISK_TC_REASON = { differ: '文字核验有差异', uncertain: '文字建议目视确认', invalid: '文字需重新核对' };
const WORK_ISSUE_CATS = {
  intent_lost_in_drawing: '意图画丢', character_drift: '人物漂移', style_drift: '画风漂移',
  missing_contrast: '缺少对照', narrative_gap: '叙事断层', title_mismatch: '标题偏差', readability: '画面可读', other: '其他建议',
};
const formatWorkIssueDiscuss = (iss) => {
  const cat = WORK_ISSUE_CATS[iss.category] || '成稿建议';
  const pks = (iss.affected_pages || []).length ? `（涉及：${iss.affected_pages.join('、')}）` : '';
  return `【整篇成稿复核 · ${cat}】${iss.where || ''}${pks}\n问题：${iss.problem || ''}\n建议改法：${iss.minimal_fix || ''}\n想和你一起讨论怎么调整或返工这部分。`;
};
const busyLabelOf = (bp) => (bp.status === 'queued' ? '排队中…' : (STAGE_BUSY_LABEL[bp.stage] || BUSY_LABEL[bp.kind] || '处理中…'));
const EFFORTS = new Set(['low', 'medium', 'high', 'xhigh']);
const normEffort = (v) => (EFFORTS.has(v) ? v : 'high');
const hasCls = (n, cls) => String(n?.className || '').split(/\s+/).includes(cls);
const BUSY_REVISE_TIP = '本页正在处理中，完成后即可继续修订（其他空闲页可同时操作）。';
const findDesc = (node, pred) => {
  for (const c of node?.childNodes || []) if (c?.nodeType === 1) { if (pred(c)) return c; const hit = findDesc(c, pred); if (hit) return hit; }
  return null;
};

export function humanLocation(raw) {
  const s = String(raw || '').trim();
  if (!s) return '当前页';
  if (STATIC_LOC[s]) return STATIC_LOC[s];
  const m = s.match(/^panel_(\d+)(?:\.([a-z0-9_.-]+))?$/);
  if (!m) return s;
  const [, p, part = ''] = m;
  if (!part) return `第 ${p} 格`;
  const dm = part.match(/^dialogue_(\d+)$/);
  if (dm) return `第 ${p} 格 · 对白 ${dm[1]}`;
  if (part === 'screen_text' || part.startsWith('screen_text.')) return `第 ${p} 格 · 屏幕文字`;
  if (part === 'interface_label') return `第 ${p} 格 · 界面标签`;
  if (part === 'diagram' || part.startsWith('diagram_')) return `第 ${p} 格 · 示意图`;
  return `第 ${p} 格 · ${part}`;
}

const isSymbolOnly = (s) => { const t = String(s || '').trim(); return t.length >= 1 && t.length <= 2 && !/[\p{L}\p{N}]/u.test(t); };

const ID_PREFIX_KIND = [
  ['text-missing-', 'missing'], ['text-extra-', 'extra'], ['text-uncertain-match-', 'uncertain_match'],
  ['text-decorative-', 'decorative_symbol'], ['text-speaker-', 'speaker'], ['text-status-', 'status'], ['text-order-', 'order'], ['text-panel-', 'panel_mismatch'],
];

function inferIssueKind(iss) {
  if (iss?.kind) return iss.kind;
  if (iss?.requirement && iss.requirement !== 'copy') return 'review';
  const id = String(iss?.id || ''), obs = String(iss?.observed || ''), exp = String(iss?.expected || '');
  const matched = ID_PREFIX_KIND.find(([pre]) => id.startsWith(pre));
  if (matched) return matched[1];
  if (id.startsWith('text-uncertain-')) return isSymbolOnly(obs) ? 'decorative_symbol' : 'uncertain_text';
  if (obs === '（没有读到）' || obs === '（画面未识别到）') return 'missing';
  if (exp === '（原稿没有这处文字）') return 'extra';
  return 'difference';
}

export function formatIssue(iss) {
  const kind = inferIssueKind(iss);
  const severity = iss?.severity || (kind === 'uncertain_match' || kind === 'decorative_symbol' ? 'minor' : 'major');
  const rawLoc = humanLocation(iss?.location || iss?.id);
  const loc = kind === 'decorative_symbol' && rawLoc === '画面中未能确认的文字' ? '界面小符号' : rawLoc;
  const obs = String(iss?.observed || ''), exp = String(iss?.expected || '');
  switch (kind) {
    case 'missing': return { kind, severity, tag: '疑似漏字', tagCls: 'warn', text: `${loc}：原稿有「${exp}」，画面未识别到` };
    case 'speaker': return { kind, severity, tag: '说话人有误', tagCls: 'warn', text: `${loc}：画面像「${obs}」，原稿为「${exp}」` };
    case 'status': return { kind, severity, tag: '状态词有误', tagCls: 'warn', text: `${loc}：画面读到「${obs}」，原稿为「${exp}」` };
    case 'order': return { kind, severity, tag: '顺序有误', tagCls: 'warn', text: `${loc}：${obs}` };
    case 'panel_mismatch': return { kind, severity, tag: '位置偏差', tagCls: 'warn', text: `${loc}：${obs}，${exp}` };
    case 'extra': return { kind, severity, tag: '多出文字', tagCls: 'warn', text: `${loc}：画面多出「${obs}」（原稿未写）` };
    case 'uncertain_text': return { kind, severity, tag: '字迹不清', tagCls: 'danger', text: `${loc}：画面疑似有「${obs}」，建议目视核对` };
    case 'uncertain_match': return { kind, severity, tag: '目视确认', tagCls: '', text: `${loc}：读出「${obs}」与原稿一致，字形或标点建议目视确认` };
    case 'decorative_symbol': return { kind, severity, tag: '界面符号', tagCls: '', text: `${loc}：画面读到「${obs}」（常见界面装饰，如需去除可勾选）` };
    case 'review': return { kind, severity, tag: REVIEW_DIM[iss?.requirement] || '视觉复核', tagCls: 'warn', text: `${loc}：当前「${obs}」，期望「${exp}」` };
    default: return { kind: 'difference', severity, tag: '文字差异', tagCls: 'warn', text: `${loc}：画面读到「${obs}」，原稿为「${exp}」` };
  }
}

export function createGallery(cb) {
  const root = document.getElementById('paneGallery');
  let workId = null, projectId = null, pages = [], allPagesBusy = false, hasRefs = true, addingRefGuide = false, adoptingAll = false;
  let viewMode = 'cards', workReview = null, lastWorkReviewId = '', workReviewDismissed = false, workReviewState = null, workReviewTimer = null;
  const busyPages = new Map(), jobsById = new Map(), progressByPage = new Map(), submittingPages = new Set(), submittingActionByPage = new Map(), downloadingPages = new Set(), pendingByPage = new Map(), dismissedRefGuide = new Set();
  const viewingByPage = new Map(), readerViewingByPage = new Map(), checkedIssues = new Map(), noteByPage = new Map(), reviewingWorks = new Set();
  const deepByPage = new Map(), refineByPage = new Map(), minorOpen = new Set(), drawerOpen = new Set(), pageErrors = new Map();
  const isPageBusy = (pk) => allPagesBusy || submittingPages.has(pk) || busyPages.has(pk);
  const isWorkReviewing = () => Boolean(workId && reviewingWorks.has(workId));
  const formatModel = (id) => (typeof cb.formatModel === 'function' ? cb.formatModel(id) : (String(id || '').trim() || '默认模型'));
  const liveBarText = (pk, bp) => `${bp?.status === 'queued' ? '本页排队中' : (STAGE_PREFIX[bp?.stage] || LIVE_PREFIX[bp?.kind] || '正在处理本页')}：${progressByPage.get(pk) || (bp?.status === 'queued' ? '等待并行空位…' : '正在准备与规划步骤…')}`;
  function renderPageLiveBar(pk, bp) {
    if (!bp) return null;
    const q = bp.status === 'queued', job = bp.job_id ? jobsById.get(bp.job_id) : null, s = job?.snapshot?.settings;
    const cfg = s && typeof s === 'object' ? `${formatModel(s.model)} · ${normEffort(s.reasoning_effort)}` : '';
    const isBatch = Array.isArray(job?.snapshot?.page_keys) && job.snapshot.page_keys.length > 1;
    return el('div', { className: `page-live-bar${q ? ' queued' : ''}`, role: 'status', dataset: { pageLive: pk } },
      el('div', { className: 'page-live-info' }, el('span', { className: `pulse-dot${q ? ' queued' : ''}`, 'aria-hidden': 'true' }), el('span', { className: 'page-live-msg', text: liveBarText(pk, bp) })),
      el('div', { className: 'page-live-actions' },
        cfg ? el('span', { className: 'pill job-config-pill', text: cfg }) : null,
        bp.job_id ? el('button', {
          type: 'button', className: 'sm danger', text: isBatch ? '停止批绘' : '停止本页', dataset: { cancelPageJob: bp.job_id },
          onClick: async () => { try { await api('POST', `/api/jobs/${encodeURIComponent(bp.job_id)}/cancel`, {}); } catch (err) { cb.onNotify(err.message, 'error'); } },
        }) : null,
      ),
    );
  }

  const pageCards = () => [...(root.children || root.childNodes || [])].filter((n) => n?.dataset?.pageKey);
  const findGalleryBar = () => [...(root.children || root.childNodes || [])].find((n) => n?.dataset?.galleryBar) || null;
  const findWorkReviewLive = () => [...(root.children || root.childNodes || [])].find((n) => n?.dataset?.workReviewLive) || null;
  const findWorkReviewCard = () => [...(root.children || root.childNodes || [])].find((n) => n?.dataset?.workReviewCard) || null;
  const findRefBanner = () => [...(root.children || root.childNodes || [])].find((n) => n?.dataset?.refGuide) || null;
  const firstContentNode = () => [...(root.children || root.childNodes || [])].find((n) => n?.dataset?.pageKey || n?.dataset?.readerView) || null;
  const postReference = (wid, pid, pk) => api(
    'POST',
    pid ? `/api/projects/${encodeURIComponent(pid)}/references` : `/api/works/${encodeURIComponent(wid)}/references`,
    { adopt: true, source_work_id: wid, source_page_key: pk, use_mode: 'appearance' },
  );
  function removeNode(node) {
    if (!node) return;
    if (typeof node.remove === 'function') { node.remove(); return; }
    if (typeof root.removeChild === 'function') { root.removeChild(node); return; }
    const idx = Array.isArray(root.childNodes) ? root.childNodes.indexOf(node) : -1;
    if (idx !== -1) root.childNodes.splice(idx, 1);
  }
  function insertFirst(node) {
    if (typeof root.prepend === 'function') { root.prepend(node); return; }
    if (typeof root.insertBefore === 'function') { root.insertBefore(node, root.firstChild || null); return; }
    if (Array.isArray(root.childNodes)) { if ('parentNode' in node) node.parentNode = root; root.childNodes.unshift(node); }
  }
  function insertBeforeNode(refNode, node) {
    if (typeof root.insertBefore === 'function') { root.insertBefore(node, refNode || null); return; }
    if (Array.isArray(root.childNodes)) {
      if ('parentNode' in node) node.parentNode = root;
      const idx = refNode ? root.childNodes.indexOf(refNode) : -1;
      if (idx === -1) root.childNodes.push(node); else root.childNodes.splice(idx, 0, node);
    }
  }
  function cardImgInfo(card) {
    const img = (typeof card?.querySelector === 'function' && card.querySelector('.gallery-img'))
      || [...(card?.childNodes || [])].find((n) => String(n?.className || '').split(/\s+/).includes('gallery-img-wrap'))?.firstChild;
    if (!img) return null;
    return { src: img.src || '', w: img.naturalWidth || Number(img.getAttribute?.('width') || 0), h: img.naturalHeight || Number(img.getAttribute?.('height') || 0) };
  }
  function replaceCard(oldCard, newCard) {
    if (typeof oldCard.replaceWith === 'function') { oldCard.replaceWith(newCard); return true; }
    if (typeof root.replaceChild === 'function') { root.replaceChild(newCard, oldCard); return true; }
    const idx = Array.isArray(root.childNodes) ? root.childNodes.indexOf(oldCard) : -1;
    if (idx === -1) return false;
    if ('parentNode' in oldCard) { oldCard.parentNode = null; newCard.parentNode = root; }
    root.childNodes[idx] = newCard;
    return true;
  }
  function captureAnchor(preferredKey = '') {
    const savedTop = typeof root.scrollTop === 'number' ? root.scrollTop : null;
    if (typeof root.getBoundingClientRect !== 'function') return { savedTop, key: '', offset: 0 };
    const rootRect = root.getBoundingClientRect();
    if (!rootRect || rootRect.height <= 0) return { savedTop, key: '', offset: 0 };
    const cards = pageCards();
    const anchor = (preferredKey && cards.find((c) => c.dataset.pageKey === preferredKey))
      || cards.find((c) => typeof c.getBoundingClientRect === 'function' && c.getBoundingClientRect().bottom > rootRect.top + 1)
      || cards[cards.length - 1] || null;
    if (!anchor || typeof anchor.getBoundingClientRect !== 'function') return { savedTop, key: '', offset: 0 };
    return { savedTop, key: anchor.dataset.pageKey, offset: anchor.getBoundingClientRect().top - rootRect.top };
  }
  function restoreAnchor(anchor) {
    if (!anchor) return;
    if (anchor.key && typeof root.getBoundingClientRect === 'function') {
      const rootRect = root.getBoundingClientRect();
      const card = pageCards().find((c) => c.dataset.pageKey === anchor.key);
      if (rootRect && rootRect.height > 0 && card && typeof card.getBoundingClientRect === 'function') {
        const delta = (card.getBoundingClientRect().top - rootRect.top) - anchor.offset;
        if (Math.abs(delta) > 0.5 && typeof root.scrollTop === 'number') root.scrollTop = Math.max(0, root.scrollTop + delta);
        return;
      }
    }
    if (anchor.savedTop !== null) root.scrollTop = anchor.savedTop;
  }
  function refreshPageCard(pk) {
    const page = pages.find((p) => p.page_key === pk);
    const oldCard = pageCards().find((c) => c.dataset.pageKey === pk);
    if (!page || !oldCard) { drawUI(); return; }
    const anchor = captureAnchor(pk);
    if (!replaceCard(oldCard, renderPageCard(page, cardImgInfo(oldCard)))) { drawUI(); return; }
    syncGalleryBar();
    restoreAnchor(anchor);
  }

  function activeCand(page) {
    const cands = page.candidates || [];
    if (!cands.length) return null;
    const wanted = viewingByPage.get(page.page_key);
    if (wanted && cands.some((c) => c.id === wanted)) return cands.find((c) => c.id === wanted);
    const chosen = (page.adopted_candidate_id && cands.find((c) => c.id === page.adopted_candidate_id)) || cands[0];
    viewingByPage.set(page.page_key, chosen.id);
    return chosen;
  }

  function mergedIssues(cand) {
    const map = new Map();
    for (const src of [cand?.text_check, cand?.review]) {
      for (const iss of src?.issues || []) if (iss?.id && !map.has(iss.id)) map.set(iss.id, iss);
    }
    return [...map.values()];
  }

  async function runPageAction(pk, fn, okMsg = '', action = '') {
    if (submittingPages.has(pk)) return;
    const boundWorkId = workId;
    submittingPages.add(pk);
    if (action) submittingActionByPage.set(pk, action);
    refreshPageCard(pk);
    try {
      const ok = await fn();
      if (okMsg && ok !== false) cb.onNotify(okMsg, 'good');
      await cb.onRefreshWork();
    } catch (err) { cb.onNotify(err.message, 'error'); }
    finally { if (workId === boundWorkId) { submittingPages.delete(pk); submittingActionByPage.delete(pk); refreshPageCard(pk); } }
  }

  const jobRunning = (j) => !j?.status || j.status === 'running' || j.status === 'queued';
  const redrawPage = (pk, msg) => runPageAction(pk, async () => {
    pageErrors.delete(pk);
    return jobRunning(await api('POST', `/api/works/${encodeURIComponent(workId)}/pages/${encodeURIComponent(pk)}/redraw`, { request_id: reqId() })) && !pageErrors.has(pk);
  }, msg, 'redraw');
  function buildGuidedRedrawNote(pk, issues, selSet) {
    const rawNote = (noteByPage.get(pk) || '').trim();
    const picked = issues.filter((iss) => selSet.has(iss.id)).map((iss) => {
      const info = formatIssue(iss), req = String(iss.instruction || '').trim();
      return req ? `- ${info.text}（要求：${req}）` : `- ${info.text}`;
    });
    if (!rawNote && !picked.length) return '';
    if (!picked.length) return rawNote;
    return rawNote ? `${rawNote}\n\n勾选的重点问题：\n${picked.join('\n')}` : `请重点解决以下问题：\n${picked.join('\n')}`;
  }
  function submitPendingJob(pk, cand, kind, path, payload, okMsg) {
    return runPageAction(pk, async () => {
      pageErrors.delete(pk);
      const entry = { jobId: '', pageKey: pk, candidateId: cand.id, kind };
      pendingByPage.set(pk, entry);
      try {
        const job = await api('POST', path, payload);
        if (pendingByPage.get(pk) !== entry || pageErrors.has(pk) || !jobRunning(job)) { pendingByPage.delete(pk); return false; }
        entry.jobId = job?.id || '';
      } catch (err) { pendingByPage.delete(pk); throw err; }
    }, okMsg, kind);
  }
  function submitRevise(pk, cand, validIds, selSet) {
    const selectedIds = [...selSet].filter((id) => validIds.has(id));
    return submitPendingJob(pk, cand, 'revise', `/api/works/${encodeURIComponent(workId)}/pages/${encodeURIComponent(pk)}/revise`,
      { candidate_id: cand.id, selected_issue_ids: selectedIds, note: (noteByPage.get(pk) || '').trim(), refine_prompt: Boolean(refineByPage.get(pk)), request_id: reqId() },
      `已发起页面 ${pk} 的定向修订。`);
  }
  function submitGuidedRedraw(pk, cand, issues, selSet) {
    const combinedNote = buildGuidedRedrawNote(pk, issues, selSet);
    if (!combinedNote) { cb.onNotify('请先填写补充说明或勾选问题；如无需说明请点击上方「重画此页」。', 'info'); return Promise.resolve(); }
    return submitPendingJob(
      pk, cand, 'redraw', `/api/works/${encodeURIComponent(workId)}/pages/${encodeURIComponent(pk)}/redraw`,
      { note: combinedNote, refine_prompt: Boolean(refineByPage.get(pk)), source_candidate_id: cand.id, request_id: reqId() },
      `已发起页面 ${pk} 的带说明重画。`,
    );
  }

  function retryPageAction(pk, kind, expectedWorkId = null) {
    if (!workId || (expectedWorkId && expectedWorkId !== workId) || isPageBusy(pk)) return Promise.resolve();
    const page = pages.find((p) => p.page_key === pk);
    const errCandId = pageErrors.get(pk)?.candidateId || '';
    const cand = (errCandId && (page?.candidates || []).find((c) => c.id === errCandId)) || (page ? activeCand(page) : null);
    if (!cand) return Promise.resolve();
    viewingByPage.set(pk, cand.id);
    const issues = mergedIssues(cand), validIds = new Set(issues.map((i) => i.id));
    const selSet = checkedIssues.get(cand.id) || new Set();
    for (const id of [...selSet]) if (!validIds.has(id)) selSet.delete(id);
    return kind === 'redraw' ? submitGuidedRedraw(pk, cand, issues, selSet) : submitRevise(pk, cand, validIds, selSet);
  }
  const retryRevise = (pk, expectedWorkId = null) => retryPageAction(pk, 'revise', expectedWorkId);
  const retryRedraw = (pk, expectedWorkId = null) => retryPageAction(pk, 'redraw', expectedWorkId);

  function renderPageError(pk) {
    const err = pageErrors.get(pk);
    if (!err) return null;
    const boundWorkId = workId, pageBusy = isPageBusy(pk), canRetry = Boolean(err.canRetryRevise || err.canRetryRedraw);
    const text = canRetry && !err.message.includes('已保留') ? `${err.message} 你填写的修改意见和勾选已保留。` : err.message;
    return el('div', { className: 'page-error-box', role: 'alert' },
      el('div', { className: 'notice-row' },
        el('span', { className: 'notice-msg', text }),
        el('div', { className: 'notice-actions' },
          err.canRetryRevise ? el('button', { type: 'button', className: 'sm primary', text: '重试本次修订', disabled: pageBusy, onClick: () => retryRevise(pk, boundWorkId) }) : null,
          err.canRetryRedraw ? el('button', { type: 'button', className: 'sm primary', text: '重试本次重画', disabled: pageBusy, onClick: () => retryRedraw(pk, boundWorkId) }) : null,
          el('button', { type: 'button', className: 'sm quiet', text: '关闭', 'aria-label': '关闭错误提示', onClick: () => { pageErrors.delete(pk); refreshPageCard(pk); } }),
        ),
      ),
      err.detail ? el('details', { className: 'notice-detail' }, el('summary', { text: '查看技术详情' }), el('pre', { text: String(err.detail) })) : null,
    );
  }

  function renderReviewBox(review) {
    if (!review) return null;
    return el('div', { className: 'panel-box' },
      el('div', { className: 'row-between' },
        el('strong', { text: '5 维视觉复核' }),
        el('span', { className: `pill ${review.decision === 'pass' ? 'good' : 'warn'}`, text: review.decision === 'pass' ? '复核通过' : '建议复看' }),
      ),
      review.summary ? el('p', { className: 'hint', text: review.summary }) : null,
      review.stop_reason ? el('div', { className: 'alert-banner', text: review.stop_reason }) : null,
      review.checks?.length ? el('div', { className: 'row-wrap' }, review.checks.map((c) => el('span', {
        className: `pill ${c.status === 'pass' ? 'good' : (c.status === 'change' ? 'warn' : 'danger')}`,
        title: c.evidence || '', text: `${REVIEW_DIM[c.requirement] || c.requirement}：${DIM_STATUS[c.status] || c.status}`,
      }))) : null,
    );
  }

  function renderPageCard(page, prevImg = null) {
    const pk = page.page_key, cands = page.candidates || [], cand = activeCand(page), tc = cand?.text_check || null;
    const submitting = submittingPages.has(pk), pageBusy = isPageBusy(pk), bp = busyPages.get(pk);
    const busyLabel = bp ? busyLabelOf(bp) : '';
    const badge = tc ? (CHECK_BADGE[tc.decision] || { text: '建议目视确认', cls: 'warn' }) : { text: '未检查', cls: '' };
    const issues = cand ? mergedIssues(cand) : [], validIds = new Set(issues.map((i) => i.id));
    const selSet = checkedIssues.get(cand?.id) || new Set();
    for (const id of [...selSet]) if (!validIds.has(id)) selSet.delete(id);
    if (cand && !checkedIssues.has(cand.id)) checkedIssues.set(cand.id, selSet);

    const card = el('article', { className: 'card', dataset: { pageKey: pk } },
      el('div', { className: 'card-header' },
        el('div', { className: 'row-wrap' },
          el('strong', { text: `${page.display_mark || pk} · ${pk}` }),
          el('span', { className: 'pill', text: page.role === 'appendix' ? '总结附页' : '正文' }),
          el('span', { className: 'pill', text: `已绘 ${page.image_attempts || 0} 次` }),
          busyLabel ? el('span', { className: `pill ${bp.status === 'queued' ? 'warn' : 'accent'}`, text: busyLabel, dataset: { pageBusy: bp.status || 'running' } }) : null,
          page.stale ? el('span', { className: 'pill warn', text: '分镜已改，画稿过期' }) : null,
        ),
        el('span', { className: `pill ${badge.cls}`, text: badge.text }),
      ),
    );
    if (page.has_uncertain) card.append(el('div', { className: 'alert-banner', text: '该页存在未确认的绘图调用，自动批绘会跳过此页；如需重新绘制请点击「重画此页」。' }));
    const liveBar = renderPageLiveBar(pk, bp);
    if (!cand) {
      const errBox = renderPageError(pk);
      card.append(...(liveBar ? [liveBar] : []), el('div', { className: 'card-empty', text: '该页尚未绘制画稿。' }), ...(errBox ? [errBox] : []),
        el('div', { className: 'revise-bar' },
          el('button', { type: 'button', className: 'sm primary', text: '重画此页', disabled: pageBusy, onClick: () => redrawPage(pk, `已发起页面 ${pk} 绘制。`) }),
          pageBusy ? el('p', { className: 'hint page-busy-tip', text: BUSY_REVISE_TIP }) : null,
        ));
      return card;
    }
    if (cands.length > 1) {
      card.append(el('div', { className: 'cand-strip' }, el('span', { className: 'hint', text: '候选版本：' }),
        ...cands.map((c, idx) => {
          const verNum = cands.length - idx;
          return el('button', {
            type: 'button', className: `cand-chip${c.id === cand.id ? ' selected' : ''}`,
            text: c.id === page.adopted_candidate_id ? `版本 ${verNum}（已采用）` : `版本 ${verNum}`,
            onClick: () => { if (viewingByPage.get(pk) !== c.id) { viewingByPage.set(pk, c.id); refreshPageCard(pk); } },
          });
        }),
      ));
    }

    const imgPath = `/api/works/${encodeURIComponent(workId)}/candidates/${encodeURIComponent(cand.id)}/image`;
    const img = el('img', {
      className: 'gallery-img', alt: `${pk} 画稿预览`,
      ...(prevImg?.w && prevImg?.h ? { width: prevImg.w, height: prevImg.h } : {}),
      onClick: () => cb.onOpenLightbox(imgPath, `${page.display_mark || pk}（${pk}）`),
    });
    loadAuthImage(img, imgPath);
    if (prevImg?.src && !img.src) img.src = prevImg.src;
    card.append(el('div', { className: 'gallery-img-wrap' }, img));
    if (liveBar) card.append(liveBar);

    const isAdopted = cand.id === page.adopted_candidate_id;
    const subAct = submittingActionByPage.get(pk) || '';
    const downloading = downloadingPages.has(pk);
    const candIdx = cands.findIndex((c) => c.id === cand.id);
    const verNum = candIdx >= 0 ? cands.length - candIdx : 1;
    const deepChk = el('input', { type: 'checkbox', checked: Boolean(deepByPage.get(pk)), onChange: (e) => deepByPage.set(pk, e.target.checked) });
    card.append(el('div', { className: 'row-wrap' },
      el('button', {
        type: 'button', className: `sm${isAdopted ? '' : ' primary'}`,
        text: subAct === 'adopt' ? '采用中…' : (isAdopted ? '已采用' : '设为采用'),
        disabled: submitting || adoptingAll || isAdopted,
        onClick: () => runPageAction(pk, () => api('POST', `/api/works/${encodeURIComponent(workId)}/pages/${encodeURIComponent(pk)}/adopt`, { candidate_id: cand.id }), `已采用 ${pk} 的当前版本。`, 'adopt'),
      }),
      el('button', {
        type: 'button', className: 'sm', text: '核对文字', disabled: pageBusy,
        onClick: () => runPageAction(pk, () => api('POST', `/api/works/${encodeURIComponent(workId)}/candidates/${encodeURIComponent(cand.id)}/check`, { deep_review: Boolean(deepByPage.get(pk)), request_id: reqId() }), `已开始核对 ${pk} 的画面文字。`, 'check'),
      }),
      el('label', { className: 'check-row hint' }, deepChk, '5 维深度复核'),
      el('button', {
        type: 'button', className: 'sm', text: '发到讨论区诊断', disabled: submitting,
        onClick: () => cb.onDiscussCandidate?.({ pageKey: pk, candidateId: cand.id, displayMark: page.display_mark || pk, versionLabel: `版本 ${verNum}` }),
      }),
      el('button', { type: 'button', className: 'sm', text: '重画此页', disabled: pageBusy, onClick: () => redrawPage(pk, `已开始重画页面 ${pk}。`) }),
      el('button', {
        type: 'button', className: 'sm', text: downloading ? '下载中…' : '下载原图', disabled: downloading,
        onClick: async () => {
          if (downloadingPages.has(pk)) return;
          const boundWorkId = workId;
          downloadingPages.add(pk); refreshPageCard(pk);
          try { await downloadFile(imgPath, `${pk}.png`); }
          catch (err) { cb.onNotify(err.message, 'error'); }
          finally { if (workId === boundWorkId) { downloadingPages.delete(pk); refreshPageCard(pk); } }
        },
      }),
      el('button', {
        type: 'button', className: 'sm', text: subAct === 'ref' ? '加入中…' : '加入参考图', disabled: submitting || !page.adopted_candidate_id,
        title: page.adopted_candidate_id ? '将本页已采用画稿加入参考图' : '请先设为采用再加入参考图',
        onClick: () => runPageAction(pk, () => postReference(workId, projectId, pk), projectId ? '已加入所属项目的共享参考图。' : '已加入本篇参考图。', 'ref'),
      }),
    ));

    const textIds = new Set((tc?.issues || []).map((i) => i?.id).filter(Boolean));
    const textCount = issues.filter((i) => textIds.has(i.id)).length, visualCount = issues.length - textCount;
    const countParts = [...(textCount ? [`文字 ${textCount} 项`] : []), ...(visualCount ? [`视觉 ${visualCount} 项`] : [])];
    const countTag = countParts.length ? `（${countParts.join(' · ')}）` : '';
    if (tc?.summary) card.append(el('p', { className: 'hint', text: `盲读比对：${tc.summary}${countTag}` }));
    else if (cand.review?.summary) card.append(el('p', { className: 'hint', text: `5 维复核：${cand.review.summary}${countTag}` }));
    else if (countParts.length) card.append(el('p', { className: 'hint', text: `核验发现：${countParts.join(' · ')}` }));

    const errBox = renderPageError(pk);
    if (errBox) card.append(errBox);

    const summaryText = () => {
      const parts = [...countParts, ...(selSet.size ? [`已选 ${selSet.size} 项`] : [])];
      if (parts.length) return `人工核对与手动修订（${parts.join(' · ')}，点击展开）`;
      return cand.review ? '5 维复核与手动修订（点击展开）' : '手动补充修订（点击展开）';
    };
    const drawerSummary = el('summary', { text: summaryText() });
    const drawerBody = el('div', { className: 'review-drawer-body' });
    if (issues.length) {
      const renderRow = (iss, info) => el('label', { className: 'issue-item' },
        el('input', {
          type: 'checkbox', checked: selSet.has(iss.id),
          onChange: (e) => { if (e.target.checked) selSet.add(iss.id); else selSet.delete(iss.id); drawerSummary.textContent = summaryText(); },
        }),
        el('span', { className: `pill issue-tag${info.tagCls ? ` ${info.tagCls}` : ''}`, text: info.tag }),
        el('span', { className: 'issue-text', text: info.text }),
      );
      const items = issues.map((iss) => ({ iss, info: formatIssue(iss) }));
      const major = items.filter((x) => x.info.severity !== 'minor'), minor = items.filter((x) => x.info.severity === 'minor');
      if (major.length) drawerBody.append(el('div', { className: 'issue-list' }, major.map(({ iss, info }) => renderRow(iss, info))));
      if (minor.length) {
        drawerBody.append(el('details', {
          className: 'minor-issues', open: minorOpen.has(cand.id),
          onToggle: (e) => (e.target.open ? minorOpen.add(cand.id) : minorOpen.delete(cand.id)),
        },
          el('summary', { text: `轻微提示（${minor.length} 项，可展开目视确认或勾选修订）` }),
          el('div', { className: 'issue-list' }, minor.map(({ iss, info }) => renderRow(iss, info))),
        ));
      }
    }
    const revBox = renderReviewBox(cand.review);
    if (revBox) drawerBody.append(revBox);
    const refineChk = el('input', {
      type: 'checkbox', checked: Boolean(refineByPage.get(pk)),
      onChange: (e) => refineByPage.set(pk, e.target.checked),
    });
    const noteText = noteByPage.get(pk) || '';
    drawerBody.append(el('div', { className: 'revise-bar' },
      el('div', { className: 'revise-row' },
        el('input', { type: 'text', placeholder: '补充修订说明（可单独填写或配合勾选问题）', value: noteText, 'aria-label': `${pk} 补充修订说明`, onInput: (e) => noteByPage.set(pk, e.target.value) }),
        el('button', { type: 'button', className: 'sm primary', text: '按勾选问题修此页', disabled: pageBusy, onClick: () => submitRevise(pk, cand, validIds, selSet) }),
        el('button', { type: 'button', className: 'sm', text: '带说明重画此页', disabled: pageBusy, title: '不沿用旧图，按分镜与说明全新干净重画', onClick: () => submitGuidedRedraw(pk, cand, issues, selSet) }),
      ),
      el('div', { className: 'revise-options' },
        el('label', { className: 'check-inline hint', title: '开启后先让 AI 结合当前画稿润色正向空间定位指令，适合双屏或接口错位等顽固结构错误' }, refineChk, '先由 AI 看图润色定位指令'),
      ),
      pageBusy ? el('p', { className: 'hint page-busy-tip', text: BUSY_REVISE_TIP }) : null,
      el('p', { className: 'hint revise-tip', text: '改画面或修错字可用此处；若要改台词原稿本身，建议发到讨论区或直接改分镜。' }),
    ));
    const isDrawerOpen = drawerOpen.has(pk) || pageErrors.has(pk) || selSet.size > 0 || noteText.trim().length > 0;
    const drawer = el('details', { className: 'review-drawer', dataset: { reviewDrawer: pk }, open: isDrawerOpen }, drawerSummary, drawerBody);
    let lastOpen = isDrawerOpen;
    drawer.addEventListener('toggle', () => {
      if (drawer.open === lastOpen) return;
      lastOpen = drawer.open;
      if (drawer.open) drawerOpen.add(pk); else drawerOpen.delete(pk);
    });
    card.append(drawer);
    return card;
  }

  function onJobFinished(data) {
    if (!workId || (data?.work_id && data.work_id !== workId)) return { pageKey: '' };
    const job = data?.job, keys = Array.isArray(job?.snapshot?.page_keys) ? job.snapshot.page_keys : [];
    const matched = [...pendingByPage.values()].find((p) => (job?.id && p.jobId === job.id) || (keys.length && keys.includes(p.pageKey))) || null;
    const pk = keys[0] || matched?.pageKey || '';
    const affected = new Set(keys);
    if (pk) affected.add(pk);
    for (const [k, info] of [...busyPages.entries()]) {
      if ((job?.id && info?.job_id === job.id) || affected.has(k)) { busyPages.delete(k); progressByPage.delete(k); }
    }
    if (job?.id) jobsById.delete(job.id);
    for (const k of affected) progressByPage.delete(k);
    if (allPagesBusy && !busyPages.size) allPagesBusy = false;
    const pe = data?.page_errors && typeof data.page_errors === 'object' ? data.page_errors : {};
    const peEntries = Object.entries(pe).filter(([, err]) => Boolean(err));
    if (job?.status === 'completed') {
      if ((job.kind === 'revise' || (job.kind === 'redraw' && job.snapshot?.note)) && pk) noteByPage.delete(pk);
      if (matched) { noteByPage.delete(matched.pageKey); pendingByPage.delete(matched.pageKey); }
      for (const k of affected) { if (!pe[k]) pageErrors.delete(k); pendingByPage.delete(k); }
      for (const [k, err] of peEntries) {
        pageErrors.set(k, { message: err.message || '本页未能完成。', detail: err.detail || '', canRetryRevise: false, canRetryRedraw: false, candidateId: '' });
      }
      drawUI();
    } else if (job?.status === 'failed' || job?.status === 'cancelled') {
      if (job.status === 'failed' && peEntries.length) {
        for (const [k, err] of peEntries) {
          pageErrors.set(k, { message: err.message || '本页未能完成。', detail: err.detail || '', canRetryRevise: false, canRetryRedraw: false, candidateId: '' });
        }
      } else if (pk && job.status === 'failed') {
        const isGuidedRedraw = job.kind === 'redraw' && Boolean(job.snapshot?.note || (matched?.kind === 'redraw' && matched.pageKey === pk));
        pageErrors.set(pk, {
          message: job.error || '本页未能完成，你填写的修改意见和勾选已保留。',
          detail: data?.error_detail || '', canRetryRevise: job.kind === 'revise', canRetryRedraw: isGuidedRedraw,
          candidateId: job.snapshot?.source_candidate_id || matched?.candidateId || '',
        });
      }
      for (const k of affected) pendingByPage.delete(k);
      drawUI();
    }
    return { pageKey: pk };
  }

  function renderRefGuideBanner(adoptedPage) {
    const pk = adoptedPage.page_key, mark = adoptedPage.display_mark || pk;
    const busy = addingRefGuide || submittingPages.has(pk);
    return el('div', { className: 'ref-guide-banner', role: 'note', dataset: { refGuide: '1' } },
      el('span', { className: 'ref-guide-text', text: `当前尚未设置角色参考图，跨页重画时人物长相与年龄容易漂移。可一键将已采用的「${mark} · ${pk}」加入角色外观参考图，锁定人物形象。` }),
      el('div', { className: 'ref-guide-actions' },
        el('button', {
          type: 'button', className: 'sm primary', text: addingRefGuide ? '加入中…' : '一键加入角色参考图', disabled: busy,
          onClick: async () => {
            if (addingRefGuide || submittingPages.has(pk) || !workId) return;
            const boundWorkId = workId, boundProjId = projectId;
            addingRefGuide = true; syncRefGuideBanner();
            try {
              await postReference(boundWorkId, boundProjId, pk);
              cb.onNotify(boundProjId ? '已加入所属项目的共享参考图。' : '已加入本篇参考图。', 'good');
              await cb.onRefreshWork();
            } catch (err) { cb.onNotify(err.message, 'error'); }
            finally { if (workId === boundWorkId) { addingRefGuide = false; syncRefGuideBanner(); } }
          },
        }),
        el('button', {
          type: 'button', className: 'sm quiet', text: '暂不需要', disabled: addingRefGuide,
          onClick: () => {
            if (!workId) return;
            const anchor = captureAnchor();
            dismissedRefGuide.add(workId);
            syncRefGuideBanner();
            restoreAnchor(anchor);
          },
        }),
      ),
    );
  }
  function galleryAdoptStats() {
    const adoptedCount = pages.filter((p) => Boolean(p.adopted_candidate_id)).length;
    const targets = [];
    let pendingCount = 0;
    for (const p of pages) {
      const cand = activeCand(p);
      if (!cand || cand.id === p.adopted_candidate_id) continue;
      pendingCount += 1;
      if (!isPageBusy(p.page_key)) targets.push({ page: p, cand });
    }
    return { adoptedCount, targets, pendingCount };
  }

  async function handleAdoptAll() {
    if (!workId || adoptingAll) return;
    const boundWorkId = workId;
    const { targets } = galleryAdoptStats();
    if (!targets.length) return;
    const warnings = [];
    for (const { page, cand } of targets) {
      const reasons = [];
      const tcReason = cand.text_check ? RISK_TC_REASON[cand.text_check.decision] : '';
      if (tcReason) reasons.push(tcReason);
      if (page.stale || !page.has_current_candidate) reasons.push('分镜已改，画稿过期');
      if (reasons.length) warnings.push(`· ${page.display_mark || page.page_key}（${page.page_key}）：${reasons.join('、')}`);
    }
    if (warnings.length) {
      const ok = await cb.onConfirm?.(
        '确认一键采用这些画稿？',
        `以下页面存在待确认项：\n${warnings.join('\n')}\n\n确认后将按各页当前预览版本批量采用。`,
        '仍然全部采用',
      );
      if (!ok || workId !== boundWorkId) return;
    }
    adoptingAll = true;
    syncGalleryBar();
    try {
      await api('POST', `/api/works/${encodeURIComponent(boundWorkId)}/pages/adopt-all`, {
        items: targets.map(({ page, cand }) => ({ page_key: page.page_key, candidate_id: cand.id })),
      });
      if (workId !== boundWorkId) return;
      adoptingAll = false;
      cb.onNotify(`已一键采用 ${targets.length} 页画稿。`, 'good');
      await cb.onRefreshWork();
    } catch (err) {
      if (workId === boundWorkId) cb.onNotify(err.message, 'error');
    } finally {
      if (workId === boundWorkId && adoptingAll) { adoptingAll = false; drawUI(); }
    }
  }

  const stopWorkReview = () => { if (workReviewTimer) { clearInterval(workReviewTimer); workReviewTimer = null; } workReviewState = null; };
  function syncWorkReviewBar() {
    if (!workReviewState) return;
    const bar = findWorkReviewLive();
    if (!bar) return;
    const msgEl = findDesc(bar, (n) => hasCls(n, 'page-live-msg')), secEl = findDesc(bar, (n) => hasCls(n, 'chat-activity-elapsed'));
    const stopBtn = findDesc(bar, (n) => n.dataset?.stopWorkReview === '1');
    if (msgEl) msgEl.textContent = `整篇成稿复核：${workReviewState.message}`;
    if (secEl) secEl.textContent = `已用 ${Math.max(0, Math.floor((Date.now() - workReviewState.startedAt) / 1000))}s`;
    if (stopBtn) {
      stopBtn.disabled = Boolean(workReviewState.stopping);
      stopBtn.textContent = workReviewState.stopping ? '停止中…' : '停止';
    }
  }
  async function handleStopWorkReview() {
    if (!workId || !workReviewState || workReviewState.stopping) return;
    const boundWorkId = workId;
    workReviewState.stopping = true; syncWorkReviewBar();
    try {
      await api('POST', `/api/works/${encodeURIComponent(boundWorkId)}/chat-ops/cancel`, { kind: 'work_review' });
    } catch (err) {
      if (workReviewState?.workId === boundWorkId) { workReviewState.stopping = false; syncWorkReviewBar(); }
      cb.onNotify(err.message, 'error');
    }
  }
  function updateChatProgress(payload) {
    if (!payload || payload.kind !== 'work_review' || !workReviewState) return;
    if (payload.work_id && payload.work_id !== (workReviewState.workId || workId)) return;
    const msg = [payload.message, payload.detail].filter(Boolean).join(' · ');
    if (msg) { workReviewState.message = msg; syncWorkReviewBar(); }
  }
  function focusGalleryPage(pk) {
    if (!pk) return false;
    const target = viewMode === 'reader' ? findDesc(root, (n) => n.dataset?.readerPage === pk) : pageCards().find((c) => c.dataset.pageKey === pk);
    if (!target) return false;
    target.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
    return true;
  }
  const openInCards = (pk) => { if (viewMode !== 'cards') { viewMode = 'cards'; drawUI(true); } focusGalleryPage(pk); };

  async function runWorkReview(force = false) {
    if (!workId || reviewingWorks.has(workId) || !pages.some((p) => p.adopted_candidate_id)) return;
    const boundWorkId = workId, adoptedCount = pages.filter((p) => p.adopted_candidate_id).length;
    workReviewDismissed = false; reviewingWorks.add(boundWorkId); stopWorkReview();
    workReviewState = { workId: boundWorkId, message: `正在审阅 ${adoptedCount} 张已采用成稿并核对整篇一致性…`, startedAt: Date.now(), stopping: false, restored: false };
    workReviewTimer = setInterval(syncWorkReviewBar, 1000);
    workReviewTimer?.unref?.();
    drawUI();
    try {
      const res = await api('POST', `/api/works/${encodeURIComponent(boundWorkId)}/work-review/run`, { force: Boolean(force) });
      if (workId !== boundWorkId) return;
      stopWorkReview();
      if (res?.stopped) { cb.onNotify('已停止整篇成稿复核。', 'info'); return; }
      workReview = res; lastWorkReviewId = res?.id || ''; workReviewDismissed = false;
      if (res?.reused) cb.onNotify('已复用当前分镜、意图与采用版本对应的有效成稿复核结论（如需重新核查可点「重新复核」）。', 'info');
      else { cb.onNotify('整篇成稿复核已完成。', 'good'); await cb.onRefreshWork(); }
    } catch (err) {
      if (workId === boundWorkId) { stopWorkReview(); cb.onNotify(err.message, 'error'); }
    } finally {
      if (workReviewState?.workId === boundWorkId) stopWorkReview();
      reviewingWorks.delete(boundWorkId);
      if (workId === boundWorkId) drawUI();
    }
  }

  function renderWorkReviewLiveBar() {
    if (!workReviewState || workReviewState.workId !== workId) return null;
    return el('div', { className: 'page-live-bar', role: 'status', dataset: { workReviewLive: '1' } },
      el('div', { className: 'page-live-info' }, el('span', { className: 'pulse-dot', 'aria-hidden': 'true' }), el('span', { className: 'page-live-msg', text: `整篇成稿复核：${workReviewState.message}` })),
      el('div', { className: 'page-live-actions' },
        el('span', { className: 'chat-activity-elapsed', text: `已用 ${Math.max(0, Math.floor((Date.now() - workReviewState.startedAt) / 1000))}s` }),
        el('button', {
          type: 'button', className: 'sm danger', text: workReviewState.stopping ? '停止中…' : '停止',
          disabled: Boolean(workReviewState.stopping), dataset: { stopWorkReview: '1' }, onClick: handleStopWorkReview,
        }),
      ),
    );
  }

  function renderWorkReviewCard() {
    if (!workReview || workReviewDismissed) return null;
    const ed = workReview.editorial || {}, cov = workReview.coverage || {};
    const inspected = Array.isArray(cov.inspected_pages) ? cov.inspected_pages : [], missing = Array.isArray(cov.missing_pages) ? cov.missing_pages : [], stalePages = Array.isArray(cov.stale_pages) ? cov.stale_pages : [];
    const inspectedCount = Number.isFinite(cov.inspected_count) ? cov.inspected_count : inspected.length;
    const totalPages = Number.isFinite(cov.total_pages) ? cov.total_pages : (inspectedCount + missing.length || pages.length);
    const marks = Object.fromEntries(pages.map((p) => [p.page_key, p.display_mark || p.page_key])), validKeys = new Set(pages.map((p) => p.page_key));
    const fmtList = (arr) => arr.map((x) => (x.page_mark && x.page_mark !== x.page_key ? `${x.page_key}（${x.page_mark}）` : x.page_key)).join('、');
    const passVerdict = ed.verdict === 'pass', cohPass = ed.narrative_coherence === 'pass', visPass = ed.visual_consistency === 'pass';
    const intentPill = ed.intent_alignment === 'pass' ? ['good', '贴合创作意图'] : (ed.intent_alignment === 'drifted' ? ['danger', '疑似偏离意图'] : ['', '未设创作意图']);
    const issues = Array.isArray(ed.issues) ? ed.issues : [], strengths = Array.isArray(ed.strengths) ? ed.strengths : [], hasAdopted = pages.some((p) => p.adopted_candidate_id);
    return el('section', { className: 'card review-card', dataset: { workReviewCard: '1' } },
      el('div', { className: 'card-header' },
        el('div', { className: 'row-wrap' },
          el('strong', { text: '整篇成稿复核' }),
          el('span', { className: `pill ${passVerdict ? 'good' : 'warn'}`, text: passVerdict ? '成稿通过' : '建议关注以下问题', dataset: { workReviewVerdict: ed.verdict || '' } }),
          el('span', { className: `pill ${cohPass ? 'good' : 'warn'}`, text: cohPass ? '叙事连贯' : '叙事需关注', dataset: { workReviewCoherence: ed.narrative_coherence || '' } }),
          el('span', { className: `pill${intentPill[0] ? ` ${intentPill[0]}` : ''}`, text: intentPill[1], dataset: { workReviewIntent: ed.intent_alignment || 'no_intent' } }),
          el('span', { className: `pill ${visPass ? 'good' : 'warn'}`, text: visPass ? '视觉一致' : '视觉需关注', dataset: { workReviewVisual: ed.visual_consistency || '' } }),
          workReview.reused ? el('span', { className: 'pill', text: '已复用有效结论' }) : null,
        ),
        el('div', { className: 'row-wrap' },
          el('button', { type: 'button', className: 'sm', text: isWorkReviewing() ? '复核中…' : '重新复核', disabled: isWorkReviewing() || !hasAdopted, dataset: { workReviewRerun: '1' }, onClick: () => runWorkReview(true) }),
          el('button', { type: 'button', className: 'sm quiet', text: '收起', dataset: { workReviewDismiss: '1' }, onClick: () => { workReviewDismissed = true; drawUI(); } }),
        ),
      ),
      el('div', { className: 'review-coverage', dataset: { workReviewCoverage: '1' } },
        el('div', { className: 'row-wrap' },
          el('span', { className: `pill ${missing.length ? 'warn' : 'good'}`, text: `已核查真实成稿 ${inspectedCount} / ${totalPages} 页` }),
          inspected.length ? el('span', { className: 'hint', text: `真实成稿核查范围：已看真实成稿图 ${inspectedCount} / ${totalPages} 页（${fmtList(inspected)}）` }) : null,
        ),
        missing.length ? el('p', { className: 'hint', dataset: { workReviewMissing: '1' }, text: `未采用/缺页（未核查图片）：${fmtList(missing)}` }) : null,
        stalePages.length ? el('p', { className: 'hint', dataset: { workReviewStalePages: '1' }, text: `已落后分镜的采用页：${fmtList(stalePages)}` }) : null,
      ),
      workReview.stale ? el('div', { className: 'alert-banner', dataset: { workReviewStale: '1' }, text: `复核结论已过期（${(workReview.stale_reasons || []).join('、') || '内容或采用版本已更新'}），建议点击「重新复核」重新核查最新成稿。` }) : null,
      ed.summary ? el('p', { className: 'review-summary', text: ed.summary }) : null,
      strengths.length ? el('div', { className: 'review-strengths' }, el('strong', { text: '已成立的亮点' }), el('ul', null, ...strengths.map((s) => el('li', { text: s })))) : null,
      issues.length ? el('div', { className: 'review-issues' }, ...issues.map((iss) => {
        const affected = Array.isArray(iss.affected_pages) ? iss.affected_pages : [], firstPk = affected.find((pk) => validKeys.has(pk)) || '';
        return el('div', { className: 'review-issue', dataset: { workIssueId: iss.id || '' } },
          el('div', { className: 'row-wrap' },
            el('span', { className: `pill ${iss.category === 'intent_lost_in_drawing' ? 'danger' : 'warn'}`, text: WORK_ISSUE_CATS[iss.category] || '成稿建议' }),
            el('strong', { text: iss.where || '整篇成稿' }),
            ...affected.map((pk) => el('span', { className: 'pill accent', text: marks[pk] && marks[pk] !== pk ? `${pk}（${marks[pk]}）` : pk })),
          ),
          el('p', { text: iss.problem || '' }),
          iss.evidence ? el('p', { className: 'hint', text: `画面依据：${iss.evidence}` }) : null,
          iss.reader_impact ? el('p', { className: 'hint', text: `读者影响：${iss.reader_impact}` }) : null,
          iss.minimal_fix ? el('p', { text: `建议改法：${iss.minimal_fix}` }) : null,
          el('div', { className: 'row-wrap' },
            firstPk ? el('button', { type: 'button', className: 'sm', text: '定位画稿', dataset: { locateGalleryPage: firstPk }, onClick: () => focusGalleryPage(firstPk) }) : null,
            firstPk ? el('button', { type: 'button', className: 'sm', text: '去改分镜', dataset: { openStoryboardPage: firstPk }, onClick: () => cb.onOpenStoryboardPage?.(firstPk) }) : null,
            el('button', { type: 'button', className: 'sm', text: '发到讨论区', dataset: { discussWorkIssue: iss.id || '' }, onClick: () => cb.onDiscussSuggestion?.(formatWorkIssueDiscuss(iss)) }),
          ),
        );
      })) : (passVerdict ? el('div', { className: 'review-pass-box', dataset: { workReviewPass: '1' }, text: '已核查的成稿页面整体连贯统一，可直接导出交付或按需微调单页。' }) : null),
    );
  }

  const readerCand = (page) => {
    const cands = page.candidates || [], wanted = readerViewingByPage.get(page.page_key);
    return (wanted && cands.find((c) => c.id === wanted)) || (page.adopted_candidate_id && cands.find((c) => c.id === page.adopted_candidate_id)) || cands[0] || null;
  };

  function renderReaderPage(page, idx) {
    const pk = page.page_key, cands = page.candidates || [], cand = readerCand(page);
    const candIdx = cand ? cands.findIndex((c) => c.id === cand.id) : -1, verNum = candIdx >= 0 ? cands.length - candIdx : 0;
    const isAdopted = Boolean(cand && cand.id === page.adopted_candidate_id);
    const verLabel = !cand ? '尚未绘制' : (isAdopted ? `已采用 · 版本 ${verNum}` : (page.adopted_candidate_id ? `对比预览 · 版本 ${verNum}` : `未采用 · 对比预览 · 版本 ${verNum}`));
    const card = el('article', { className: 'card reader-page', dataset: { readerPage: pk } },
      el('div', { className: 'card-header' },
        el('div', { className: 'row-wrap' },
          el('strong', { text: `第 ${idx + 1} 页 · ${page.display_mark || pk}（${pk}）` }),
          el('span', { className: 'pill', text: page.role === 'appendix' ? '总结附页' : '正文' }),
          el('span', { className: `pill ${isAdopted ? 'good' : 'warn'}`, text: verLabel, dataset: { readerVerLabel: pk } }),
          page.stale ? el('span', { className: 'pill warn', text: '分镜已改，画稿过期' }) : null,
        ),
        el('div', { className: 'row-wrap' },
          el('button', { type: 'button', className: 'sm', text: '去逐页审阅', dataset: { openCardsPage: pk }, onClick: () => openInCards(pk) }),
          el('button', { type: 'button', className: 'sm', text: '去改分镜', dataset: { openStoryboardPage: pk }, onClick: () => cb.onOpenStoryboardPage?.(pk) }),
        ),
      ),
    );
    if (page.stale) card.append(el('div', { className: 'alert-banner', dataset: { readerStale: pk }, text: '本页分镜已更新，当前画稿可能落后于最新文案或画面，建议前往逐页审阅或重新绘制。' }));
    if (cand && !page.adopted_candidate_id) card.append(el('div', { className: 'alert-banner', dataset: { readerUnadopted: pk }, text: '本页已有候选画稿但尚未设为采用，当前预览最新候选版本；确认后请前往逐页审阅设为采用。' }));
    if (cands.length > 1) {
      card.append(el('div', { className: 'cand-strip', dataset: { readerCompare: pk } }, el('span', { className: 'hint', text: '版本对比：' }),
        ...cands.map((c, cIdx) => {
          const vn = cands.length - cIdx;
          return el('button', {
            type: 'button', className: `cand-chip${c.id === cand.id ? ' selected' : ''}`, text: c.id === page.adopted_candidate_id ? `版本 ${vn}（已采用）` : `版本 ${vn}`,
            dataset: { readerVerBtn: `${pk}:${c.id}` }, onClick: () => { if (readerViewingByPage.get(pk) !== c.id) { readerViewingByPage.set(pk, c.id); drawUI(); } },
          });
        })));
    }
    if (!cand) { card.append(el('div', { className: 'card-empty reader-placeholder', dataset: { readerMissing: pk }, text: '本页尚未绘制画稿（缺页），可点击上方「去逐页审阅」绘制此页或「去改分镜」调整内容。' })); return card; }
    const imgPath = `/api/works/${encodeURIComponent(workId)}/candidates/${encodeURIComponent(cand.id)}/image`;
    const img = el('img', { className: 'gallery-img reader-img', alt: `${pk} 连贯预览`, onClick: () => cb.onOpenLightbox(imgPath, `${page.display_mark || pk}（${pk} · ${verLabel}）`) });
    loadAuthImage(img, imgPath);
    card.append(el('div', { className: 'gallery-img-wrap reader-stage' }, img));
    return card;
  }

  function renderReaderView() {
    const total = pages.length, adoptedCount = pages.filter((p) => Boolean(p.adopted_candidate_id)).length;
    const missingCount = pages.filter((p) => !(p.candidates?.length)).length, unadoptedCount = pages.filter((p) => (p.candidates?.length > 0) && !p.adopted_candidate_id).length;
    const staleCount = pages.filter((p) => Boolean(p.stale)).length;
    return el('section', { className: 'reader-view', dataset: { readerView: '1' } },
      el('div', { className: 'card reader-nav', dataset: { readerNav: '1' } },
        el('div', { className: 'row-wrap' },
          el('strong', { text: '连贯阅读预览' }), el('span', { className: 'pill', text: `共 ${total} 页` }),
          el('span', { className: `pill${adoptedCount === total ? ' good' : ''}`, text: `已采用 ${adoptedCount} 页` }),
          missingCount ? el('span', { className: 'pill warn', text: `缺页 ${missingCount} 页` }) : null,
          unadoptedCount ? el('span', { className: 'pill warn', text: `未采用 ${unadoptedCount} 页` }) : null,
          staleCount ? el('span', { className: 'pill warn', text: `过期 ${staleCount} 页` }) : null,
        ),
        el('div', { className: 'reader-jump-row' }, ...pages.map((p) => {
          const stCls = !(p.candidates?.length) || !p.adopted_candidate_id ? ' warn' : (p.stale ? ' stale' : ' good');
          const label = p.display_mark && p.display_mark !== p.page_key ? `${p.display_mark} · ${p.page_key}` : p.page_key;
          return el('button', { type: 'button', className: `sm reader-jump-btn${stCls}`, text: label, dataset: { readerJump: p.page_key }, onClick: () => focusGalleryPage(p.page_key) });
        })),
      ),
      el('div', { className: 'reader-stream' }, ...pages.map((p, i) => renderReaderPage(p, i))),
    );
  }

  function renderGalleryToolbar() {
    const { adoptedCount, targets, pendingCount } = galleryAdoptStats(), allAdopted = pages.length > 0 && adoptedCount === pages.length;
    let btnText = '一键采用全部', btnCls = 'sm', btnDisabled = true;
    if (adoptingAll) { btnText = '批量采用中…'; btnCls = 'sm primary'; }
    else if (targets.length > 0) { btnText = `一键采用全部（${targets.length}）`; btnCls = 'sm primary'; btnDisabled = false; }
    else if (pendingCount > 0) btnText = '一键采用全部（待空闲）';
    else if (allAdopted) btnText = '已全部采用';
    const modeBtn = (mode, label) => el('button', {
      type: 'button', className: 'sm', text: label, 'aria-pressed': String(viewMode === mode), dataset: { galleryMode: mode },
      onClick: () => { if (viewMode !== mode) { viewMode = mode; drawUI(true); } },
    });
    return el('div', { className: 'sticky-bar gallery-toolbar', dataset: { galleryBar: '1' } },
      el('div', { className: 'row-wrap' },
        el('div', { className: 'view-switch', role: 'group', 'aria-label': '画稿视图模式' }, modeBtn('cards', '逐页审阅'), modeBtn('reader', '连贯预览')),
        el('span', { className: `pill${allAdopted ? ' good' : ''}`, text: `已采用 ${adoptedCount} / ${pages.length} 页` }),
      ),
      el('div', { className: 'row-wrap' },
        el('button', {
          type: 'button', className: 'sm', text: isWorkReviewing() ? '复核中…' : '整篇成稿复核', disabled: isWorkReviewing() || adoptedCount === 0,
          dataset: { workReviewBtn: '1' }, title: adoptedCount === 0 ? '请先至少采用 1 页画稿后再发起整篇成稿复核' : '按阅读顺序核查已采用成稿图的叙事、意图与视觉一致性',
          onClick: () => runWorkReview(false),
        }),
        el('button', { type: 'button', className: btnCls, text: btnText, disabled: btnDisabled, dataset: { adoptAllBtn: '1' }, onClick: handleAdoptAll }),
      ),
    );
  }

  function syncSlot(existing, next, beforeNode) {
    if (!next) { if (existing) removeNode(existing); return; }
    if (existing) { if (!replaceCard(existing, next)) { removeNode(existing); insertBeforeNode(beforeNode, next); } }
    else insertBeforeNode(beforeNode, next);
  }
  function syncGalleryBar() {
    if (!workId || !pages.length) return;
    const existing = findGalleryBar(), next = renderGalleryToolbar();
    if (existing) { if (!replaceCard(existing, next)) { removeNode(existing); insertFirst(next); } }
    else insertFirst(next);
  }
  function syncWorkReviewSlots() {
    syncSlot(findWorkReviewLive(), renderWorkReviewLiveBar(), findWorkReviewCard() || findRefBanner() || firstContentNode() || null);
    syncSlot(findWorkReviewCard(), renderWorkReviewCard(), findRefBanner() || firstContentNode() || null);
  }
  function syncRefGuideBanner() {
    const adoptedPage = (workId && !hasRefs && !dismissedRefGuide.has(workId)) ? (pages.find((p) => p.adopted_candidate_id) || null) : null;
    syncSlot(findRefBanner(), adoptedPage ? renderRefGuideBanner(adoptedPage) : null, firstContentNode() || null);
  }

  function drawUI(resetScroll = false) {
    if (!workId || !pages.length) {
      clear(root); root.scrollTop = 0;
      root.append(el('div', { className: 'card-empty', text: !workId ? '请先选择一篇作品。' : '还没有画稿页面。请先在「分镜与文案」保存分镜并点击「开始绘制」。' }));
      return;
    }
    if (viewMode === 'reader') {
      const savedTop = !resetScroll && typeof root.scrollTop === 'number' ? root.scrollTop : 0;
      clear(root); syncGalleryBar(); syncWorkReviewSlots(); syncRefGuideBanner(); root.append(renderReaderView());
      root.scrollTop = resetScroll ? 0 : savedTop;
      return;
    }
    if (resetScroll) { clear(root); syncGalleryBar(); syncWorkReviewSlots(); syncRefGuideBanner(); for (const p of pages) root.append(renderPageCard(p)); root.scrollTop = 0; return; }
    const anchor = captureAnchor(), existing = pageCards();
    const headerSlots = [findGalleryBar(), findWorkReviewLive(), findWorkReviewCard(), findRefBanner()].filter(Boolean).length;
    const prevImgs = new Map(existing.map((c) => [c.dataset.pageKey, cardImgInfo(c)]));
    const rebuild = () => { clear(root); syncGalleryBar(); syncWorkReviewSlots(); syncRefGuideBanner(); for (const p of pages) root.append(renderPageCard(p, prevImgs.get(p.page_key))); };
    const nonBannerCount = (root.children || root.childNodes || []).length - headerSlots;
    const sameKeys = existing.length === pages.length && existing.length === nonBannerCount && existing.every((c, i) => c.dataset.pageKey === pages[i].page_key);
    if (!sameKeys || existing.some((old, i) => !replaceCard(old, renderPageCard(pages[i], prevImgs.get(pages[i].page_key))))) rebuild();
    else { syncGalleryBar(); syncWorkReviewSlots(); syncRefGuideBanner(); }
    restoreAnchor(anchor);
  }

  function updateProgress(payload) {
    if (!payload || !workId || (payload.work_id && payload.work_id !== workId)) return;
    const jid = payload.job_id || '', pk = payload.page_key || '', msg = [payload.message, payload.detail].filter(Boolean).join(' · ');
    const job = jid ? jobsById.get(jid) : null;
    if (job && (payload.phase === 'queued' || payload.phase === 'running')) job.status = payload.phase;
    if (!pk) return;
    if (payload.phase === 'page_done' || payload.phase === 'page_failed' || payload.phase === 'skipped_uncertain') {
      busyPages.delete(pk); progressByPage.delete(pk);
      if (payload.phase === 'page_failed') {
        pageErrors.set(pk, { message: payload.message || '本页未能完成。', detail: payload.error_detail || '', canRetryRevise: false, canRetryRedraw: false, candidateId: '' });
      }
      refreshPageCard(pk);
      return;
    }
    const bp = busyPages.get(pk), wasQueued = bp?.status === 'queued';
    if (bp) {
      if (payload.phase === 'queued' || payload.phase === 'running') bp.status = payload.phase;
      else if (wasQueued && payload.phase && payload.phase !== 'queued') bp.status = 'running';
      if (payload.stage && payload.stage !== 'queue') bp.stage = payload.stage;
    }
    if (msg) progressByPage.set(pk, msg);
    else if (wasQueued && bp?.status === 'running') progressByPage.delete(pk);
    const card = pageCards().find((c) => c.dataset.pageKey === pk);
    if (!card || !bp) return;
    const q = bp.status === 'queued', bar = findDesc(card, (n) => n.dataset?.pageLive === pk);
    if (bar) {
      bar.className = `page-live-bar${q ? ' queued' : ''}`;
      const dot = findDesc(bar, (n) => hasCls(n, 'pulse-dot')), msgEl = findDesc(bar, (n) => hasCls(n, 'page-live-msg'));
      if (dot) dot.className = `pulse-dot${q ? ' queued' : ''}`;
      if (msgEl) msgEl.textContent = liveBarText(pk, bp);
    }
    const pill = findDesc(card, (n) => Boolean(n.dataset?.pageBusy));
    if (pill) { pill.dataset.pageBusy = bp.status || 'running'; pill.className = `pill ${q ? 'warn' : 'accent'}`; pill.textContent = busyLabelOf(bp); }
  }

  function render(detail) {
    const nextId = detail?.work?.id || null;
    const switched = nextId !== workId;
    if (switched) {
      viewingByPage.clear(); readerViewingByPage.clear(); checkedIssues.clear(); noteByPage.clear(); deepByPage.clear(); refineByPage.clear();
      minorOpen.clear(); drawerOpen.clear(); pageErrors.clear(); pendingByPage.clear(); submittingPages.clear();
      submittingActionByPage.clear(); downloadingPages.clear();
      jobsById.clear(); progressByPage.clear(); addingRefGuide = false; adoptingAll = false;
      stopWorkReview(); viewMode = 'cards'; workReview = null; lastWorkReviewId = ''; workReviewDismissed = false;
    }
    workId = nextId; projectId = detail?.work?.project_id || null;
    if (detail && 'work_review' in detail) {
      const nextRev = detail.work_review || null;
      if (nextRev?.id && nextRev.id !== lastWorkReviewId) workReviewDismissed = false;
      workReview = nextRev;
      lastWorkReviewId = nextRev?.id || '';
    }
    pages = detail?.pages || [];
    hasRefs = !Array.isArray(detail?.references) || detail.references.length > 0 || Boolean(detail?.project?.references?.length);
    const jobs = Array.isArray(detail?.active_jobs) ? detail.active_jobs : (detail?.active_job ? [detail.active_job] : []);
    jobsById.clear();
    for (const j of jobs) if (j?.id) jobsById.set(j.id, { ...j });
    busyPages.clear(); allPagesBusy = false;
    if (detail?.busy_pages && typeof detail.busy_pages === 'object') {
      for (const [k, info] of Object.entries(detail.busy_pages)) {
        busyPages.set(k, { ...info });
        if (info?.message) progressByPage.set(k, info.message);
      }
    } else {
      for (const j of jobs) {
        const keys = Array.isArray(j?.snapshot?.page_keys) ? j.snapshot.page_keys : [];
        if (keys.length) for (const k of keys) busyPages.set(k, { job_id: j.id, kind: j.kind || 'draw', status: j.status || 'running' });
        else allPagesBusy = true;
      }
    }
    for (const pk of [...progressByPage.keys()]) if (!busyPages.has(pk)) progressByPage.delete(pk);
    const ops = Array.isArray(detail?.active_chat_ops) ? detail.active_chat_ops : [];
    const wrOp = ops.find((o) => o?.kind === 'work_review');
    if (wrOp && !reviewingWorks.has(workId)) {
      const startedMs = Date.parse(wrOp.started_at || '') || Date.now();
      if (!workReviewState || workReviewState.workId !== workId || !workReviewState.restored) {
        stopWorkReview();
        workReviewState = { workId, message: wrOp.message || '正在审阅已采用成稿…', startedAt: startedMs, stopping: Boolean(wrOp.stopping), restored: true };
        workReviewTimer = setInterval(syncWorkReviewBar, 1000);
        workReviewTimer?.unref?.();
      } else {
        workReviewState.stopping = Boolean(wrOp.stopping);
        if (wrOp.message) workReviewState.message = wrOp.message;
      }
    } else if (!wrOp && workReviewState?.restored) {
      stopWorkReview();
    }
    drawUI(switched);
  }

  return { render, onJobFinished, updateProgress, updateChatProgress, retryRevise, retryRedraw };
}
