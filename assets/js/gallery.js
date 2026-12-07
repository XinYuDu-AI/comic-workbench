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
  const busyPages = new Map(), jobsById = new Map(), progressByPage = new Map(), submittingPages = new Set(), submittingActionByPage = new Map(), downloadingPages = new Set(), pendingByPage = new Map(), dismissedRefGuide = new Set();
  const viewingByPage = new Map(), checkedIssues = new Map(), noteByPage = new Map();
  const deepByPage = new Map(), refineByPage = new Map(), minorOpen = new Set(), drawerOpen = new Set(), pageErrors = new Map();
  const isPageBusy = (pk) => allPagesBusy || submittingPages.has(pk) || busyPages.has(pk);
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
  const findRefBanner = () => [...(root.children || root.childNodes || [])].find((n) => n?.dataset?.refGuide) || null;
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

  function renderGalleryToolbar() {
    const { adoptedCount, targets, pendingCount } = galleryAdoptStats();
    const allAdopted = pages.length > 0 && adoptedCount === pages.length;
    let btnText = '一键采用全部', btnCls = 'sm', btnDisabled = true;
    if (adoptingAll) { btnText = '批量采用中…'; btnCls = 'sm primary'; }
    else if (targets.length > 0) { btnText = `一键采用全部（${targets.length}）`; btnCls = 'sm primary'; btnDisabled = false; }
    else if (pendingCount > 0) { btnText = '一键采用全部（待空闲）'; }
    else if (allAdopted) { btnText = '已全部采用'; }
    return el('div', { className: 'sticky-bar gallery-toolbar', dataset: { galleryBar: '1' } },
      el('div', { className: 'row-wrap' },
        el('span', { className: `pill${allAdopted ? ' good' : ''}`, text: `已采用 ${adoptedCount} / ${pages.length} 页` }),
      ),
      el('div', { className: 'row-wrap' },
        el('button', {
          type: 'button', className: btnCls, text: btnText, disabled: btnDisabled,
          dataset: { adoptAllBtn: '1' }, onClick: handleAdoptAll,
        }),
      ),
    );
  }

  function syncGalleryBar() {
    if (!workId || !pages.length) return;
    const existing = findGalleryBar(), next = renderGalleryToolbar();
    if (existing) { if (!replaceCard(existing, next)) { removeNode(existing); insertFirst(next); } }
    else insertFirst(next);
  }

  function syncRefGuideBanner() {
    const existing = findRefBanner();
    const adoptedPage = (workId && !hasRefs && !dismissedRefGuide.has(workId)) ? (pages.find((p) => p.adopted_candidate_id) || null) : null;
    if (!adoptedPage) { if (existing) removeNode(existing); return; }
    const next = renderRefGuideBanner(adoptedPage);
    if (existing) { if (!replaceCard(existing, next)) { removeNode(existing); insertBeforeNode(pageCards()[0] || null, next); } }
    else insertBeforeNode(pageCards()[0] || null, next);
  }

  function drawUI(resetScroll = false) {
    if (!workId || !pages.length) {
      clear(root); root.scrollTop = 0;
      root.append(el('div', { className: 'card-empty', text: !workId ? '请先选择一篇作品。' : '还没有画稿页面。请先在「分镜与文案」保存分镜并点击「开始绘制」。' }));
      return;
    }
    if (resetScroll) { clear(root); syncGalleryBar(); syncRefGuideBanner(); for (const p of pages) root.append(renderPageCard(p)); root.scrollTop = 0; return; }
    const anchor = captureAnchor(), existing = pageCards(), existingBar = findGalleryBar(), existingBanner = findRefBanner();
    const prevImgs = new Map(existing.map((c) => [c.dataset.pageKey, cardImgInfo(c)]));
    const rebuild = () => { clear(root); syncGalleryBar(); syncRefGuideBanner(); for (const p of pages) root.append(renderPageCard(p, prevImgs.get(p.page_key))); };
    const nonBannerCount = (root.children || root.childNodes || []).length - (existingBar ? 1 : 0) - (existingBanner ? 1 : 0);
    const sameKeys = existing.length === pages.length && existing.length === nonBannerCount
      && existing.every((c, i) => c.dataset.pageKey === pages[i].page_key);
    if (!sameKeys || existing.some((old, i) => !replaceCard(old, renderPageCard(pages[i], prevImgs.get(pages[i].page_key))))) rebuild();
    else { syncGalleryBar(); syncRefGuideBanner(); }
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
      viewingByPage.clear(); checkedIssues.clear(); noteByPage.clear(); deepByPage.clear(); refineByPage.clear();
      minorOpen.clear(); drawerOpen.clear(); pageErrors.clear(); pendingByPage.clear(); submittingPages.clear();
      submittingActionByPage.clear(); downloadingPages.clear();
      jobsById.clear(); progressByPage.clear(); addingRefGuide = false; adoptingAll = false;
    }
    workId = nextId; projectId = detail?.work?.project_id || null;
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
    drawUI(switched);
  }

  return { render, onJobFinished, updateProgress, retryRevise, retryRedraw };
}
