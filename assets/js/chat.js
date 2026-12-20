import { api, clear, el, loadAuthImage, readChatImages, readFileAsBase64, renderRefGrid, reqId } from './api.js';
import { renderMarkdownInto } from './markdown.js';

const $ = (id) => document.getElementById(id);
const KIND_LABELS = { draw: '正在绘制整页漫画', revise: '正在定向修订页面', redraw: '正在重画该页', check: '正在核对文字与画面' };
const DEFAULT_ATTACH_PROMPT = '请帮我诊断这张画稿的问题，并给出具体修改方案。';
const DEFAULT_CHAT_IMG_PROMPT = '请看我发的图片，结合它聊聊想法。';
const DEFAULT_PUB_REFINE_PROMPT = '请帮我打磨这条发布文案，聊聊更好的切入角度和改写方向。';
const DEFAULT_PUB_GEN_REFINE_TEXT = '请围绕这条参考候选，帮我打磨并整理新的发布文案候选。';
const DEFAULT_PUB_GEN_TEXT = '请结合讨论记录与分镜，整理发布文案候选。';
const ACTION_MODE_LABELS = { revise: '建议：按方案局部微调', clean_redraw: '建议：不改分镜，带说明干净重画', rewrite_and_redraw: '建议：更新本页分镜并干净重画' };
const FOCUS_MODES = [
  { id: 'auto', label: '自动', hint: '按进度推进，不抢先出分镜', placeholder: '' },
  { id: 'topic', label: '聊选题', hint: '先定主选题与切入角度，不展开分镜', placeholder: '说说你想聊的方向、困惑或目标读者，先一起收敛主选题…' },
  { id: 'research', label: '查资料', hint: '联网核实事实与案例，可一键存参考材料', placeholder: '写下想查证的事实、案例、概念或来源，让助手定向检索…' },
  { id: 'structure', label: '聊表达', hint: '打磨故事线、例子与大致分页', placeholder: '聊聊你想用什么比喻、最小例子或大概几页把这件事讲顺…' },
];
const FOCUS_BY_ID = Object.fromEntries(FOCUS_MODES.map((m) => [m.id, m]));
const focusTagLabel = (mode) => (mode && mode !== 'auto' && FOCUS_BY_ID[mode] ? `讨论重点：${FOCUS_BY_ID[mode].label}` : '');
const formatResearchSnippet = (title, notes) => {
  const cleanNotes = String(notes || '').trim(), cleanTitle = String(title || '').trim();
  return cleanNotes ? (cleanTitle ? `【${cleanTitle}】\n${cleanNotes}` : cleanNotes) : '';
};
const normBlock = (s) => String(s || '').replace(/\r\n/g, '\n').trim();
const STREAM_MARKER_NAMES = ['TITLE', 'ACTION', 'RESEARCH_NOTES', 'RULE_SUGGESTION'];
const CANCELLABLE_ACTIVITY_KINDS = new Set(['discussion', 'storyboard', 'rewrite', 'intent', 'publication']);
const ACTIVITY_OP_PREFIX = {
  discussion: '正在思考回复',
  storyboard: '正在生成分镜',
  rewrite: '正在改写分镜',
  intent: '正在提炼创作意图',
  publication: '正在整理发布文案',
};
const RULE_SCOPE_OPTS = [
  ['storyboard_review', '分镜与复核（推荐，不占绘图字数）'],
  ['review', '仅视觉复核'],
  ['all', '全流程（含绘图硬约束，最多 3 条）'],
  ['storyboard_draw', '分镜与绘图硬约束'],
];
const RULE_SCOPE_SHORT = {
  storyboard_review: '分镜与复核',
  review: '仅视觉复核',
  all: '全流程·含绘图',
  storyboard_draw: '分镜与绘图',
};
const ruleScopeLabel = (scope) => RULE_SCOPE_SHORT[scope] || '分镜与复核';
const INTENT_SRC_LABELS = { manual: '手动编辑', extract: '模型提炼', extract_confirmed: '提炼确认', restore: '历史恢复' };
const INTENT_FIELDS = [
  ['core_question', '核心问题', '这篇漫画最想帮读者搞懂的具体问题…', 'text'],
  ['thesis', '想表达的观点', '你真正想让读者带走的核心判断或观点…', 'area'],
  ['reader_takeaway', '读者收获', '读完后读者能马上记住或用上的收获…', 'area'],
  ['target_reader', '目标读者', '例如：用过 Agent 但还不熟悉底层原理的读者…', 'text'],
  ['opening_question', '开头提问', '开头先抛给读者的具体问题或困惑…', 'text'],
  ['must_keep', '必须保留的关键情节与对照（每行一条）', '每行一条不能删掉的例子、对照或关键情节…', 'list'],
  ['confirmed_decisions', '已确认的创作决定（每行一条）', '每行一条已经拍板的讲法或结构决定…', 'list'],
  ['exclusions', '明确排除或不可偏离的方向（每行一条）', '每行一条不想跑偏的方向或排除项…', 'list'],
];
const linesToList = (t) => String(t || '').split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
const cloneIntent = (src) => {
  const d = src && typeof src === 'object' ? src : {}, out = {};
  for (const [k, , , m] of INTENT_FIELDS) out[k] = m === 'list' ? (Array.isArray(d[k]) ? d[k].map((x) => String(x || '').trim()).filter(Boolean) : []) : String(d[k] || '');
  return out;
};
const shortTime = (iso) => String(iso || '').replace('T', ' ').slice(0, 16);
const EFFORT_OPTS = [['low', 'low'], ['medium', 'medium'], ['high', 'high (recommended)'], ['xhigh', 'xhigh']];
const FOLLOW_THRESHOLD = 32;
const normEffort = (v) => (EFFORT_OPTS.some(([k]) => k === v) ? v : 'high');
const emptyBox = (h, p) => el('div', { className: 'empty-state' }, el('h2', { text: h }), el('p', { text: p }));
const attLabel = (att) => {
  const mark = att.display_mark || att.displayMark || att.page_key || att.pageKey || '', ver = att.version_label || att.versionLabel || '';
  return ver ? `已附画稿：${mark} · ${ver}` : `已附画稿：${mark}`;
};
const shortPubText = (text) => { const c = String(text || '').replace(/\s+/g, ' ').trim(); return c.length > 28 ? `${c.slice(0, 28)}…` : c; };
const pubFocusLabel = (pf) => {
  if (!pf || typeof pf !== 'object') return '';
  if (pf.mode !== 'refine') return '讨论发布方向';
  const short = shortPubText(pf.text);
  return short ? `打磨 ${pf.label || '发布候选'}：「${short}」` : `打磨 ${pf.label || '发布候选'}`;
};
const userBubble = (text, att = null, pubFocus = null, imgs = null, wid = null, onZoom = null, focusMode = 'auto', msgId = null, extra = null) => {
  const tagText = att ? attLabel(att) : (pubFocus ? pubFocusLabel(pubFocus) : focusTagLabel(focusMode));
  let imgBox = null;
  if (Array.isArray(imgs) && imgs.length) {
    imgBox = el('div', { className: 'msg-images' });
    for (const im of imgs) {
      const alt = im?.name || '讨论图片';
      if (im?.dataUrl) imgBox.append(el('img', { className: 'msg-img-thumb', src: im.dataUrl, alt, onClick: () => onZoom?.(im.dataUrl, alt) }));
      else if (im?.id && wid) {
        const u = `/api/works/${encodeURIComponent(wid)}/chat-images/${encodeURIComponent(im.id)}`;
        const node = el('img', { className: 'msg-img-thumb', alt, onClick: () => onZoom?.(u, alt) });
        loadAuthImage(node, u); imgBox.append(node);
      }
    }
  }
  const attrs = { className: 'message user', ...(msgId != null ? { dataset: { msgId: String(msgId) } } : {}) };
  return el('article', attrs, el('div', { className: 'author', text: '你' }), tagText ? el('div', { className: 'msg-attachment', text: tagText }) : null, imgBox, extra?.editor || el('div', { className: 'body', text }), extra?.actions || null);
};
const stripStreamMarkers = (raw) => {
  let text = String(raw || '').replace(/(?:\r?\n)*\[\[\s*(?:TITLE|ACTION|RESEARCH_NOTES|RULE_SUGGESTION)\s*[:：][\s\S]*$/u, '');
  const m = text.match(/(?:\r?\n)*\[\[\s*([A-Z_]*)\s*$/u);
  if (m && STREAM_MARKER_NAMES.some((n) => n.startsWith(m[1]))) text = text.slice(0, m.index);
  return text.trimEnd();
};

export function createChat(cb) {
  const messagesEl = $('messages'), composerEl = $('composerInput'), projectBadge = $('composerProject');
  const attachEl = $('composerAttachment'), imgsEl = $('composerImages'), pubHintEl = $('composerPubHint'), focusBarEl = $('composerFocusBar');
  const modelSel = $('composerModelSelect'), effortSel = $('composerEffortSelect');
  const chatImgFile = $('chatImageFile'), attachImgBtn = $('attachChatImgBtn');
  const composeBox = composerEl.closest?.('.compose-box') || composerEl.parentNode;
  const DEFAULT_COMPOSER_PH = composerEl.placeholder || '聊个模糊想法、确定选题，或贴上材料继续讨论…';
  const draftStatus = $('draftStatus'), sendBtn = $('sendDiscussBtn'), stopDiscussBtn = $('stopDiscussBtn'), sbBtn = $('generateStoryboardBtn'), pubBtn = $('generatePublicationBtn');
  const matDrawer = $('materialsDrawer'), matInput = $('materialsInput'), matStatus = $('materialsStatus'), saveMatBtn = $('saveMaterialsBtn');
  const refsList = $('workRefsList'), refFile = $('workRefFile'), uploadRefBtn = $('uploadWorkRefBtn');
  const jobBanner = $('activeJobBanner'), interBox = $('interactionsBox'), activityEl = $('chatActivityBar');
  const intentDrawer = $('intentDrawer'), intentSummary = $('intentSummary'), intentBody = $('intentBody');

  let workId = null, projectId = null, sending = false, acting = false, appendingMat = false, hasStoryboard = false, streamText = '', streamNode = null, streamRaf = null, draftTimer = null;
  let discussionActiveWorkId = null, stoppingDiscuss = false, editingMsgId = null, editingText = '', editingFocus = 'auto', lastMessages = [], replayMessages = null;
  let lastSavedDraft = '', lastSavedMaterials = '', activeJobs = [], allPagesBusy = false;
  let draftDirty = false, matDirty = false, pendingUserText = '', pendingAttachment = null, pendingPubFocus = null, pendingFocus = 'auto';
  let pendingImages = [], pendingSentImages = [], attachedCand = null, pubContext = null, discussionFocus = 'auto', lastMsgCount = 0;
  let currentSettings = null, availableModels = [], desiredConfig = null, saveSeq = 0, pendingSettingsSave = null;
  let activityState = null, activityTimer = null;
  let autoFollow = true, lastScrollTop = 0, syncingScroll = false;
  let intentServer = null, intentDraft = cloneIntent(), intentDirty = false, intentSource = 'manual';
  let intentCandidate = null, intentBusyMode = '', intentHistoryOpen = false, intentCtrls = null;
  const savedRuleMsgs = new Map();
  const editingRuleMsgs = new Set();
  const ruleDrafts = new Map();
  const busyPages = new Set(), busyPagesByJob = new Map(), progressByJob = new Map(), extPubBusyWorks = new Set(), pubGenWorks = new Set(), actionButtons = [], researchAppendBtns = [], msgActionButtons = [];
  const isPageBusy = (pk) => allPagesBusy || (pk ? busyPages.has(pk) : activeJobs.length > 0);
  const isExtPubBusy = () => Boolean(workId && extPubBusyWorks.has(workId));
  const isPubGenBusy = () => Boolean(workId && pubGenWorks.has(workId));
  const isDiscussionRunning = () => Boolean(workId && discussionActiveWorkId === workId);
  const modelLabelOf = (id) => { const m = String(id || '').trim(); return m ? (availableModels.find((x) => x?.id === m)?.name || m) : '默认模型'; };

  async function handleStopActivity() {
    if (!activityState) return;
    if (activityState.kind === 'discussion') { await handleStopDiscussion(); return; }
    const targetId = activityState.workId || workId;
    const kind = activityState.kind;
    if (!targetId || !CANCELLABLE_ACTIVITY_KINDS.has(kind) || activityState.stopping) return;
    const curState = activityState;
    curState.stopping = true; renderActivity();
    try {
      await api('POST', `/api/works/${encodeURIComponent(targetId)}/chat-ops/cancel`, { kind });
    } catch (err) {
      if (activityState === curState) { curState.stopping = false; renderActivity(); }
      cb.onNotify(err.message, 'error');
    }
  }

  function renderActivity() {
    if (!activityEl) return;
    clear(activityEl);
    if (!activityState) { activityEl.hidden = true; return; }
    activityEl.hidden = false;
    const sec = Math.max(0, Math.floor((Date.now() - activityState.startedAt) / 1000));
    const isDisc = activityState.kind === 'discussion';
    const showStop = isDisc ? (isDiscussionRunning() || Boolean(activityState.restored)) : CANCELLABLE_ACTIVITY_KINDS.has(activityState.kind);
    const isStopping = isDisc ? (stoppingDiscuss || Boolean(activityState.stopping)) : Boolean(activityState.stopping);
    const stopBtnAttrs = {
      type: 'button', className: 'sm danger', text: isStopping ? '停止中…' : '停止', disabled: isStopping,
      dataset: isDisc ? { stopDiscuss: '1', stopActivity: '1' } : { stopActivity: '1', stopActivityKind: activityState.kind },
      onClick: handleStopActivity,
    };
    activityEl.append(
      el('div', { className: 'chat-activity-info' }, el('span', { className: 'pulse-dot', 'aria-hidden': 'true' }), el('span', { className: 'chat-activity-msg', text: `${activityState.prefix}：${activityState.message}` })),
      el('div', { className: 'chat-activity-right' },
        el('span', { className: 'chat-activity-elapsed', text: `已用 ${sec}s` }),
        showStop ? el('button', stopBtnAttrs) : null,
      ),
    );
  }
  const stopActivity = () => { if (activityTimer) { clearInterval(activityTimer); activityTimer = null; } activityState = null; if (activityEl) { clear(activityEl); activityEl.hidden = true; } };
  function startActivity(kind, prefix, message = '正在连接创作助手…', boundWorkId = workId, opts = {}) {
    stopActivity();
    activityState = {
      workId: boundWorkId, kind, prefix, message,
      startedAt: opts.startedAt || Date.now(),
      stopping: Boolean(opts.stopping),
      restored: Boolean(opts.restored),
    };
    renderActivity();
    activityTimer = setInterval(renderActivity, 1000);
    activityTimer?.unref?.();
  }
  function updateChatProgress(payload) {
    if (!activityState || !payload || (payload.work_id && payload.work_id !== (activityState.workId || workId)) || (payload.kind && payload.kind !== activityState.kind)) return;
    const msg = [payload.message, payload.detail].filter(Boolean).join(' · ');
    if (msg) { activityState.message = msg; renderActivity(); }
  }

  function renderModelConfig({ settings, models } = {}) {
    if (settings && typeof settings === 'object') currentSettings = { ...settings };
    if (Array.isArray(models)) availableModels = models.slice();
    const eff = desiredConfig || currentSettings || {};
    const selectedModel = String(eff.model || '');
    if (modelSel) {
      clear(modelSel);
      modelSel.append(el('option', { value: '', text: '跟随默认模型' }));
      const seen = new Set(['']);
      for (const m of availableModels) {
        if (!m?.id || seen.has(m.id)) continue;
        seen.add(m.id);
        modelSel.append(el('option', { value: m.id, text: m.name || m.id }));
      }
      if (selectedModel && !seen.has(selectedModel)) modelSel.append(el('option', { value: selectedModel, text: selectedModel }));
      modelSel.value = selectedModel;
    }
    if (effortSel) {
      clear(effortSel);
      effortSel.append(...EFFORT_OPTS.map(([v, text]) => el('option', { value: v, text })));
      effortSel.value = normEffort(eff.reasoning_effort);
      effortSel.dataset.val = effortSel.value;
    }
  }

  async function putSettingsWithRetry(patch) {
    const mkBody = () => (currentSettings?.revision != null ? { revision: currentSettings.revision, ...patch } : { ...patch });
    try { return await api('PUT', '/api/settings', mkBody()); }
    catch (err) {
      if (err?.status !== 409) throw err;
      currentSettings = await api('GET', '/api/settings');
      return api('PUT', '/api/settings', mkBody());
    }
  }

  function saveSettingsPatch(patch) {
    const seq = ++saveSeq;
    desiredConfig = { model: String(currentSettings?.model || ''), reasoning_effort: normEffort(currentSettings?.reasoning_effort), ...(desiredConfig || {}), ...patch };
    const run = async () => {
      try {
        const saved = await putSettingsWithRetry(patch);
        currentSettings = saved;
        if (seq === saveSeq) desiredConfig = null;
        renderModelConfig();
        cb.onSettingsUpdated?.(saved);
        if (seq === saveSeq) {
          const cfg = `${modelLabelOf(saved?.model)} · ${normEffort(saved?.reasoning_effort)}`;
          const tail = activeJobs.length > 0 ? '当前运行中的任务沿用原配置，新任务起生效' : '后续讨论、分镜与绘制生效';
          cb.onNotify(`已切换为 ${cfg}（${tail}）`, 'info');
        }
      } catch (err) {
        if (seq === saveSeq) desiredConfig = null;
        else if (desiredConfig) {
          for (const k of Object.keys(patch)) {
            if (desiredConfig[k] === patch[k]) desiredConfig[k] = k === 'reasoning_effort' ? normEffort(currentSettings?.reasoning_effort) : String(currentSettings?.model || '');
          }
        }
        renderModelConfig();
        cb.onNotify(err.message, 'error');
      }
    };
    const prev = pendingSettingsSave || Promise.resolve();
    const next = prev.then(run, run);
    pendingSettingsSave = next;
    next.finally(() => { if (pendingSettingsSave === next) pendingSettingsSave = null; });
    return next;
  }

  const clearDraftTimer = () => { if (draftTimer) { clearTimeout(draftTimer); draftTimer = null; } };
  const cancelStreamFrame = () => { if (streamRaf !== null) { (typeof cancelAnimationFrame === 'function' ? cancelAnimationFrame : clearTimeout)(streamRaf); streamRaf = null; } };
  const scrollGap = () => (messagesEl.clientHeight > 0 ? Math.max(0, messagesEl.scrollHeight - messagesEl.clientHeight - messagesEl.scrollTop) : 0);
  const setScrollTop = (top) => { syncingScroll = true; try { messagesEl.scrollTop = top; lastScrollTop = messagesEl.scrollTop; } finally { syncingScroll = false; } };
  const scrollToBottom = () => setScrollTop(messagesEl.scrollHeight);
  const flushStreamRender = () => {
    streamRaf = null;
    if (!streamText) return;
    const savedTop = messagesEl.scrollTop, visible = stripStreamMarkers(streamText);
    if (visible) renderMarkdownInto(ensureStreamNode(), visible);
    else if (streamNode) clear(streamNode);
    if (autoFollow) scrollToBottom();
    else if (messagesEl.scrollTop !== savedTop) setScrollTop(savedTop);
  };
  function ensureStreamNode() {
    if (!streamNode) { streamNode = el('div', { className: 'body md-body' }); messagesEl.append(el('article', { className: 'message assistant streaming' }, el('div', { className: 'author', text: '创作助手（正在回复…）' }), streamNode)); }
    return streamNode;
  }

  function syncComposerPlaceholder() {
    if (pubContext && workId) return;
    const mode = !attachedCand && FOCUS_BY_ID[discussionFocus] ? FOCUS_BY_ID[discussionFocus] : FOCUS_BY_ID.auto;
    composerEl.placeholder = mode.placeholder || DEFAULT_COMPOSER_PH;
  }

  function renderFocusBar() {
    syncComposerPlaceholder();
    if (!focusBarEl) return;
    clear(focusBarEl);
    if ((attachedCand && workId) || (pubContext && workId)) { focusBarEl.hidden = true; return; }
    focusBarEl.hidden = false;
    const locked = sending || acting || isPubGenBusy();
    const active = FOCUS_BY_ID[discussionFocus] || FOCUS_BY_ID.auto;
    const sw = el('div', { className: 'focus-switch' });
    for (const m of FOCUS_MODES) {
      sw.append(el('button', {
        type: 'button', className: 'sm', text: m.label, 'aria-pressed': String(active.id === m.id),
        dataset: { focusMode: m.id }, disabled: locked,
        onClick: () => { if (discussionFocus !== m.id) { discussionFocus = m.id; renderFocusBar(); } },
      }));
    }
    focusBarEl.append(sw, el('span', { className: 'focus-hint', text: active.hint }));
  }

  function renderAttachment() {
    if (!attachEl) return;
    clear(attachEl);
    if (!attachedCand || !workId) { attachEl.hidden = true; return; }
    attachEl.hidden = false;
    const imgPath = `/api/works/${encodeURIComponent(workId)}/candidates/${encodeURIComponent(attachedCand.candidateId)}/image`;
    const thumb = el('img', { className: 'composer-att-thumb', alt: `${attachedCand.displayMark || attachedCand.pageKey} 画稿缩略图`, onClick: () => cb.onOpenLightbox?.(imgPath, `${attachedCand.displayMark || attachedCand.pageKey} · ${attachedCand.versionLabel}`) });
    loadAuthImage(thumb, imgPath);
    attachEl.append(thumb, el('span', { className: 'composer-att-label', text: attLabel(attachedCand) }), el('button', { type: 'button', className: 'sm quiet', text: '移除', 'aria-label': '移除所附画稿', disabled: sending || acting || isPubGenBusy(), onClick: () => { attachedCand = null; renderAttachment(); renderFocusBar(); syncButtons(); } }));
  }

  function renderPendingImages() {
    if (!imgsEl) return;
    clear(imgsEl);
    if (!pendingImages.length) { imgsEl.hidden = true; return; }
    imgsEl.hidden = false;
    const locked = sending || acting || isPubGenBusy();
    pendingImages.forEach((im, idx) => imgsEl.append(el('div', { className: 'composer-img-item' },
      el('img', { className: 'composer-img-thumb', src: im.dataUrl, alt: im.name, onClick: () => cb.onOpenLightbox?.(im.dataUrl, im.name) }),
      el('button', { type: 'button', className: 'composer-img-rm', text: '×', 'aria-label': `移除图片 ${im.name}`, disabled: locked, onClick: () => { pendingImages.splice(idx, 1); renderPendingImages(); syncButtons(); } }),
    )));
  }
  const syncComposerBars = () => { renderAttachment(); renderPendingImages(); renderPubHint(); renderFocusBar(); };
  async function addChatImages(files) {
    if (sending || acting || isPubGenBusy() || !files?.length) return;
    const { added, errors } = await readChatImages(files, pendingImages.length);
    if (added.length) { pendingImages.push(...added); renderPendingImages(); syncButtons(); }
    if (errors.length) cb.onNotify(errors.join(' '), 'error');
  }

  function renderPubHint() {
    if (!pubContext || !workId) { if (pubHintEl) { clear(pubHintEl); pubHintEl.hidden = true; } syncComposerPlaceholder(); return; }
    const isRefine = pubContext.mode === 'refine' && pubContext.text;
    const hintText = isRefine ? `正在打磨 ${pubContext.label || '发布候选'}：「${shortPubText(pubContext.text)}」 · 发消息和助手共创，或点「整理发布文案」围绕它落稿` : '正在讨论发布方向：输入你的真实看法点「发送讨论」，聊定后点「整理发布文案」落稿';
    composerEl.placeholder = isRefine ? '输入你想调整的方向、语气或补充观点（留空可直接发送讨论或整理落稿）…' : '写下你对这篇漫画的真实看法、想打动的读者或想避开的套路…';
    if (!pubHintEl) return;
    clear(pubHintEl); pubHintEl.hidden = false;
    pubHintEl.append(el('span', { className: 'composer-pub-hint-text', text: hintText }), el('button', { type: 'button', className: 'sm quiet', text: '关闭', 'aria-label': '关闭发布讨论提示', disabled: sending || acting || isPubGenBusy(), onClick: () => { pubContext = null; renderPubHint(); renderFocusBar(); syncButtons(); } }));
  }

  function attachCandidate(info) {
    if (!info?.candidateId || !info?.pageKey) return;
    pubContext = null; renderPubHint();
    attachedCand = { pageKey: info.pageKey, candidateId: info.candidateId, displayMark: info.displayMark || info.pageKey, versionLabel: info.versionLabel || '版本 1' };
    renderAttachment(); renderFocusBar(); syncButtons();
  }

  async function runProposalAction(mode, act) {
    if (!workId || acting || sending || isPubGenBusy() || !act?.page_key || isPageBusy(act.page_key)) return;
    const targetId = workId, pk = act.page_key, cid = act.candidate_id || '';
    const posNote = String(act.positive_instruction || '').trim();
    const rwInst = String(act.storyboard_rewrite_instruction || '').trim() || posNote;
    acting = true; syncButtons(); syncComposerBars();
    try {
      if (pendingSettingsSave) await pendingSettingsSave.catch(() => {});
      if (mode === 'revise') {
        await api('POST', `/api/works/${encodeURIComponent(targetId)}/pages/${encodeURIComponent(pk)}/revise`, { candidate_id: cid, selected_issue_ids: [], note: posNote, request_id: reqId() });
        cb.onNotify(`已按方案发起页面 ${pk} 的局部微调。`, 'good'); cb.onSwitchTab?.('gallery'); await cb.onRefreshWork();
      } else if (mode === 'clean_redraw') {
        await api('POST', `/api/works/${encodeURIComponent(targetId)}/pages/${encodeURIComponent(pk)}/redraw`, { note: posNote, source_candidate_id: cid, request_id: reqId() });
        cb.onNotify(`已按方案发起页面 ${pk} 的干净重画。`, 'good'); cb.onSwitchTab?.('gallery'); await cb.onRefreshWork();
      } else if (mode === 'rewrite_and_redraw') {
        startActivity('rewrite', `正在改写 ${pk} 分镜`, '正在连接创作助手…', targetId);
        const rwRes = await api('POST', `/api/works/${encodeURIComponent(targetId)}/storyboard/pages/${encodeURIComponent(pk)}/rewrite`, { instruction: rwInst });
        stopActivity();
        if (rwRes?.stopped) { cb.onNotify('已停止改写分镜，未发起重画。', 'info'); return; }
        cb.onStoryboardResetDirty?.();
        try { await api('POST', `/api/works/${encodeURIComponent(targetId)}/pages/${encodeURIComponent(pk)}/redraw`, { source_candidate_id: cid, request_id: reqId() }); }
        catch (err) { cb.onNotify(`本页分镜已更新，但发起重画失败：${err.message}`, 'error'); await cb.onRefreshWork(); return; }
        cb.onNotify(`已更新页面 ${pk} 分镜并开始干净重画。`, 'good'); cb.onSwitchTab?.('gallery'); await cb.onRefreshWork();
      }
    } catch (err) { cb.onNotify(err.message, 'error'); }
    finally { if (activityState?.kind === 'rewrite') stopActivity(); acting = false; syncButtons(); syncComposerBars(); }
  }

  function renderActionProposal(act) {
    if (!act?.page_key || !act?.positive_instruction) return null;
    const rec = act.recommended_mode, locked = Boolean(sending || acting || isPubGenBusy() || isPageBusy(act.page_key));
    const mkBtn = (label, mode) => {
      const btn = el('button', {
        type: 'button', className: `sm${rec === mode ? ' primary' : ''}`, text: label,
        disabled: locked, onClick: () => runProposalAction(mode, act),
      });
      actionButtons.push({ btn, pageKey: act.page_key });
      return btn;
    };
    const targetTag = act.version_label ? `${act.display_mark || act.page_key} · ${act.version_label}` : (act.display_mark || act.page_key);
    return el('div', { className: 'action-proposal' },
      el('div', { className: 'action-proposal-head' },
        el('strong', { text: '可执行修改方案' }),
        el('span', { className: 'pill accent', text: ACTION_MODE_LABELS[rec] || '建议：按方案修改' }),
        el('span', { className: 'pill', text: targetTag }),
      ),
      el('p', { className: 'action-proposal-text', text: act.positive_instruction }),
      act.storyboard_rewrite_instruction ? el('p', { className: 'hint', text: `单页分镜改写：${act.storyboard_rewrite_instruction}` }) : null,
      el('div', { className: 'action-proposal-btns' },
        mkBtn('按方案微调此页', 'revise'),
        mkBtn('更新本页分镜并重画', 'rewrite_and_redraw'),
        mkBtn('不改分镜，带说明干净重画', 'clean_redraw'),
      ),
    );
  }

  const isSnippetSaved = (snippet) => { const s = normBlock(snippet); return Boolean(s && normBlock(matDirty ? matInput.value : (matInput.value || lastSavedMaterials)).includes(s)); };
  const openMaterialsDrawer = () => { if (matDrawer) matDrawer.open = true; matInput?.focus?.(); };

  function syncResearchButtons() {
    const locked = Boolean(sending || acting || isPubGenBusy() || appendingMat || !workId);
    for (const item of researchAppendBtns) {
      const saved = isSnippetSaved(item.snippet);
      item.btn.disabled = locked || saved;
      item.btn.textContent = saved ? '已存入参考材料' : item.label;
    }
  }

  async function appendToMaterials(title, notes) {
    const snippet = formatResearchSnippet(title, notes);
    if (!workId || !snippet || sending || acting || isPubGenBusy() || appendingMat) return;
    if (isSnippetSaved(snippet)) { syncResearchButtons(); cb.onNotify('这段资料已在「本篇参考材料」中，无需重复追加。', 'info'); return; }
    const targetId = workId, prevVal = matInput.value, cur = prevVal.trim(), merged = cur ? `${cur}\n\n${snippet}` : snippet;
    appendingMat = true; syncButtons();
    try {
      await persistMaterials(targetId, merged);
      if (workId !== targetId) return;
      if (matInput.value === prevVal) { matInput.value = lastSavedMaterials; matDirty = false; }
      matStatus.textContent = '已追加并保存';
      cb.onNotify('已追加到「本篇参考材料」，可在上方抽屉随时编辑。', 'good');
    } catch (err) {
      if (workId === targetId) cb.onNotify(err.message, 'error');
    } finally { appendingMat = false; syncButtons(); }
  }

  function renderRuleSuggestionCard(msg) {
    const rs = msg?.meta?.rule_suggestion;
    if (!rs || typeof rs !== 'object' || !String(rs.content || '').trim()) return null;
    const msgKey = msg.id != null ? String(msg.id) : `${rs.title}:${rs.content}`;
    const savedTarget = savedRuleMsgs.get(msgKey) || '';
    const initScope = RULE_SCOPE_OPTS.some(([v]) => v === rs.scope) ? rs.scope : 'storyboard_review';
    const cur = ruleDrafts.get(msgKey) || { title: String(rs.title || '').trim(), scope: initScope, content: String(rs.content || '').trim() };
    const isEditing = !savedTarget && editingRuleMsgs.has(msgKey);
    const saveDraft = (patch) => { ruleDrafts.set(msgKey, { ...cur, ...patch }); };
    const copyRuleBtn = el('button', {
      type: 'button', className: 'sm quiet', text: '复制规则',
      dataset: { copyRuleSuggestion: msgKey },
      onClick: () => {
        const d = ruleDrafts.get(msgKey) || cur;
        const formatted = `【${d.title.trim() || '创作规则'}】（${ruleScopeLabel(d.scope)}）\n${d.content.trim()}`;
        copyMessageText(formatted, copyRuleBtn, '复制规则', '已复制规则');
      },
    });
    const saveBtns = [];
    const doSave = async (target) => {
      const d = ruleDrafts.get(msgKey) || cur;
      const title = d.title.trim(), content = d.content.trim();
      if (!title || !content) { cb.onNotify('请先填写规则标题和内容。', 'info'); return; }
      for (const b of saveBtns) b.disabled = true;
      try {
        const body = { target, title, content, scope: d.scope, source: 'distilled' };
        if (target === 'project') body.project_id = projectId;
        const res = await api('POST', '/api/craft-rules', body);
        savedRuleMsgs.set(msgKey, target);
        editingRuleMsgs.delete(msgKey);
        if (res?.settings) { currentSettings = res.settings; cb.onSettingsUpdated?.(res.settings); }
        else if (target === 'project') await cb.onRefreshLibrary?.();
        cb.onNotify(
          res?.duplicate ? '规则库中已存在相同规则，无需重复添加。' : (target === 'project' ? '已沉淀为当前项目专属规则。' : '已沉淀为全局规则，可在「创作设置」随时开关。'),
          res?.duplicate ? 'info' : 'good',
        );
        renderMessages(lastMessages, false);
      } catch (err) {
        for (const b of saveBtns) b.disabled = false;
        cb.onNotify(err.message, 'error');
      }
    };
    const globalBtn = el('button', {
      type: 'button', className: 'sm primary',
      text: savedTarget === 'global' ? '已沉淀为全局规则' : '存入全局规则',
      disabled: Boolean(savedTarget),
      dataset: { saveRuleGlobal: msgKey },
      onClick: () => doSave('global'),
    });
    saveBtns.push(globalBtn);
    const projBtn = projectId ? el('button', {
      type: 'button', className: 'sm',
      text: savedTarget === 'project' ? '已沉淀为项目规则' : '存入当前项目规则',
      disabled: Boolean(savedTarget),
      dataset: { saveRuleProject: msgKey },
      onClick: () => doSave('project'),
    }) : null;
    if (projBtn) saveBtns.push(projBtn);
    const editToggleBtn = !savedTarget ? el('button', {
      type: 'button', className: 'sm', text: isEditing ? '完成编辑' : '编辑',
      dataset: { editRuleSuggestion: msgKey },
      onClick: () => {
        if (isEditing) editingRuleMsgs.delete(msgKey);
        else { if (!ruleDrafts.has(msgKey)) ruleDrafts.set(msgKey, { ...cur }); editingRuleMsgs.add(msgKey); }
        renderMessages(lastMessages, false);
      },
    }) : null;
    const bodyNodes = isEditing ? [
      el('div', { className: 'craft-rule-meta' },
        el('input', {
          type: 'text', className: 'field', maxlength: 40, value: cur.title, placeholder: '规则标题（不超过 40 字）',
          'aria-label': '沉淀规则标题', dataset: { ruleSuggestTitle: msgKey },
          onInput: (e) => { cur.title = e.target.value; saveDraft({ title: cur.title }); },
        }),
        (() => {
          const sel = el('select', {
            className: 'field', 'aria-label': '沉淀规则适用阶段', dataset: { ruleSuggestScope: msgKey },
            onChange: (e) => { cur.scope = e.target.value; saveDraft({ scope: cur.scope }); },
          }, ...RULE_SCOPE_OPTS.map(([v, text]) => el('option', { value: v, text })));
          sel.value = cur.scope;
          return sel;
        })(),
      ),
      el('textarea', {
        rows: 5, className: 'field', maxlength: 400, value: cur.content,
        'aria-label': '沉淀规则内容', dataset: { ruleSuggestContent: msgKey },
        onInput: (e) => { cur.content = e.target.value; saveDraft({ content: cur.content }); },
      }),
    ] : [
      el('div', { className: 'rule-suggestion-title', text: cur.title || '（未命名规则）', dataset: { ruleSuggestTitleView: msgKey } }),
      el('div', { className: 'rule-suggestion-body', text: cur.content, dataset: { ruleSuggestContentView: msgKey } }),
    ];
    return el('div', { className: 'rule-suggestion-card', dataset: { ruleSuggestionCard: msgKey } },
      el('div', { className: 'rule-suggestion-head' },
        el('strong', { text: '可沉淀为长期规则' }),
        el('span', { className: 'pill', text: ruleScopeLabel(cur.scope), dataset: { ruleSuggestScopeView: msgKey } }),
        el('span', { className: 'pill accent', text: savedTarget ? '已沉淀' : '建议核对后保存' }),
      ),
      ...bodyNodes,
      el('div', { className: 'rule-suggestion-actions' }, globalBtn, projBtn, editToggleBtn, copyRuleBtn),
    );
  }

  function renderResearchBlock(msg) {
    if (msg.meta?.action) return null;
    const rn = msg.meta?.research_notes, usedSearch = Boolean(msg.meta?.used_search), isResearchFocus = msg.meta?.discussion_focus === 'research';
    if (rn && typeof rn === 'object' && String(rn.notes || '').trim()) {
      const title = String(rn.title || '').trim(), notes = String(rn.notes || '').trim(), snippet = formatResearchSnippet(title, notes);
      const label = '追加到本篇参考材料', saved = isSnippetSaved(snippet);
      const addBtn = el('button', { type: 'button', className: 'sm primary', text: saved ? '已存入参考材料' : label, disabled: Boolean(sending || acting || isPubGenBusy() || appendingMat || !workId || saved), dataset: { appendMaterials: '1' }, onClick: () => appendToMaterials(title, notes) });
      researchAppendBtns.push({ btn: addBtn, snippet, label });
      return el('div', { className: 'research-card', dataset: { researchCard: '1' } },
        el('div', { className: 'research-card-head' }, el('strong', { text: '可沉淀的参考资料' }), title ? el('span', { className: 'pill', text: title }) : null, usedSearch ? el('span', { className: 'pill accent', text: '已联网查证' }) : null),
        el('div', { className: 'research-card-body', text: notes }),
        el('div', { className: 'research-card-actions' }, addBtn, el('button', { type: 'button', className: 'sm', text: '打开参考材料', dataset: { openMaterials: '1' }, onClick: openMaterialsDrawer })),
      );
    }
    if ((usedSearch || isResearchFocus) && String(msg.content || '').trim()) {
      const notes = String(msg.content || '').trim(), snippet = formatResearchSnippet('', notes), label = '把本条整理追加到参考材料', saved = isSnippetSaved(snippet);
      const addBtn = el('button', { type: 'button', className: 'sm', text: saved ? '已存入参考材料' : label, disabled: Boolean(sending || acting || isPubGenBusy() || appendingMat || !workId || saved), dataset: { appendMaterials: '1' }, onClick: () => appendToMaterials('', notes) });
      researchAppendBtns.push({ btn: addBtn, snippet, label });
      return el('div', { className: 'msg-research-bar', dataset: { researchFallback: '1' } }, addBtn, el('button', { type: 'button', className: 'sm quiet', text: '打开参考材料', dataset: { openMaterials: '1' }, onClick: openMaterialsDrawer }));
    }
    return null;
  }

  async function copyMessageText(text, btn, idleLabel = '复制', doneLabel = '已复制') {
    const content = String(text || '');
    try {
      if (globalThis.navigator?.clipboard?.writeText) await globalThis.navigator.clipboard.writeText(content);
      else {
        const ta = el('textarea', { className: 'sr-only', value: content });
        document.body?.appendChild(ta); ta.select?.();
        const ok = document.execCommand?.('copy'); ta.remove?.();
        if (!ok) throw new Error('copy unsupported');
      }
      if (btn) {
        btn.textContent = doneLabel;
        const t = setTimeout(() => { if (btn.textContent === doneLabel) btn.textContent = idleLabel; }, 1500);
        t?.unref?.();
      }
    } catch { cb.onNotify('复制失败，请手动选中文字复制。', 'error'); }
  }

  const findReplayAnchor = (messages, idx) => {
    const m = messages[idx];
    if (!m || m.meta?.publication_request || m.meta?.publication_result) return null;
    if (m.role === 'user') return m;
    if (m.role === 'assistant') {
      for (let i = idx - 1; i >= 0; i -= 1) {
        if (messages[i]?.role === 'user') return messages[i].meta?.publication_request ? null : messages[i];
      }
    }
    return null;
  };

  function renderMessageActions(m, messages, idx) {
    if (m?.id == null) return null;
    const mid = String(m.id), locked = Boolean(sending || acting || appendingMat || isPubGenBusy());
    const copyBtn = el('button', { type: 'button', className: 'sm quiet', text: '复制', title: m.role === 'assistant' ? '复制助手回复正文' : '复制消息内容', dataset: { msgCopy: mid }, onClick: () => copyMessageText(m.content, copyBtn) });
    const btns = [copyBtn];
    const anchor = findReplayAnchor(messages, idx);
    if (m.role === 'user' && anchor) {
      const editBtn = el('button', {
        type: 'button', className: 'sm quiet', text: '编辑', disabled: locked, dataset: { msgEdit: mid },
        onClick: () => {
          if (sending || acting || appendingMat || isPubGenBusy()) return;
          editingMsgId = m.id; editingText = String(m.content || ''); editingFocus = m.meta?.discussion_focus || 'auto';
          renderMessages(lastMessages, false);
          const inp = messagesEl.querySelector?.(`[data-msg-edit-input="${mid}"]`);
          inp?.focus?.();
          if (inp && typeof inp.setSelectionRange === 'function') inp.setSelectionRange(inp.value.length, inp.value.length);
        },
      });
      const retryBtn = el('button', {
        type: 'button', className: 'sm quiet', text: '重试', disabled: locked, dataset: { msgRetry: mid },
        onClick: () => handleRetryMessage(m),
      });
      msgActionButtons.push({ btn: editBtn }, { btn: retryBtn });
      btns.push(editBtn, retryBtn);
    } else if (m.role === 'assistant' && anchor) {
      const retryBtn = el('button', {
        type: 'button', className: 'sm quiet', text: '重新生成', disabled: locked, dataset: { msgRetry: mid },
        onClick: () => handleRetryMessage(m),
      });
      msgActionButtons.push({ btn: retryBtn });
      btns.push(retryBtn);
    }
    return el('div', { className: 'msg-actions', dataset: { msgActions: mid } }, ...btns);
  }

  function renderInlineEditor(m) {
    const mid = String(m.id), locked = Boolean(sending || acting || appendingMat || isPubGenBusy());
    const canPickFocus = !m.meta?.attachment && !m.meta?.publication_focus;
    const submitBtn = el('button', {
      type: 'button', className: 'sm primary', text: '保存并重发',
      disabled: locked || !editingText.trim(), dataset: { msgEditSubmit: mid },
      onClick: () => handleEditMessage(m),
    });
    const cancelBtn = el('button', {
      type: 'button', className: 'sm', text: '取消', disabled: locked, dataset: { msgEditCancel: mid },
      onClick: () => { editingMsgId = null; editingText = ''; renderMessages(lastMessages, false); },
    });
    const ta = el('textarea', {
      className: 'field msg-edit-input', rows: 3, value: editingText, 'aria-label': '编辑消息内容',
      dataset: { msgEditInput: mid },
      onInput: (e) => { editingText = e.target.value; submitBtn.disabled = Boolean(sending || acting || appendingMat || isPubGenBusy() || !editingText.trim()); },
    });
    ta.addEventListener('keydown', (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && !submitBtn.disabled) { e.preventDefault(); handleEditMessage(m); }
      else if (e.key === 'Escape' && !cancelBtn.disabled) { e.preventDefault(); editingMsgId = null; editingText = ''; renderMessages(lastMessages, false); }
    });
    let focusSel = null;
    if (canPickFocus) {
      focusSel = el('select', { className: 'msg-edit-focus', 'aria-label': '编辑后的讨论重点', dataset: { msgEditFocus: mid }, disabled: locked });
      for (const fm of FOCUS_MODES) focusSel.append(el('option', { value: fm.id, text: `讨论重点：${fm.label}` }));
      focusSel.value = FOCUS_BY_ID[editingFocus] ? editingFocus : 'auto';
      focusSel.addEventListener('change', () => { editingFocus = FOCUS_BY_ID[focusSel.value] ? focusSel.value : 'auto'; });
    }
    msgActionButtons.push({ btn: submitBtn, guard: () => !editingText.trim() }, { btn: cancelBtn });
    return el('div', { className: 'msg-edit-box', dataset: { msgEditor: mid } }, ta, el('div', { className: 'msg-edit-actions' }, focusSel || el('span', { className: 'hint', text: '将保留原有附图与上下文' }), el('div', { className: 'row-wrap' }, cancelBtn, submitBtn)));
  }

  function renderMessages(messages, switched = false) {
    const savedTop = switched ? 0 : messagesEl.scrollTop;
    const displayList = Array.isArray(replayMessages) ? replayMessages : messages;
    cancelStreamFrame(); clear(messagesEl); streamNode = null; actionButtons.length = 0; researchAppendBtns.length = 0; msgActionButtons.length = 0;
    if (!workId) {
      messagesEl.append(emptyBox('开始你的下一篇知识漫画', '直接在这里输入想法或参考材料即可自动创建新主题开始创作，也可以点击左侧「+ 新主题」或选择已有作品。'));
      setScrollTop(0); return;
    }
    const hasPending = Boolean(pendingUserText) && !displayList.slice(lastMsgCount).some((m) => m.role === 'user' && m.content === pendingUserText);
    if (!displayList.length && !hasPending && !streamText) {
      messagesEl.append(emptyBox('先聊聊这篇想讲清什么', '先随便聊聊模糊想法定个主选题，也可以切到「查资料」核实事实，等想法清楚了再点「生成分镜」。'));
      setScrollTop(0); return;
    }
    displayList.forEach((m, idx) => {
      if (m.role === 'user') {
        const isEditing = editingMsgId != null && m.id === editingMsgId && !replayMessages;
        const extra = isEditing ? { editor: renderInlineEditor(m) } : { actions: replayMessages ? null : renderMessageActions(m, displayList, idx) };
        messagesEl.append(userBubble(m.content, m.meta?.attachment || null, m.meta?.publication_focus || null, m.meta?.images || null, workId, cb.onOpenLightbox, m.meta?.discussion_focus || 'auto', m.id, extra));
      } else {
        const body = el('div', { className: 'body md-body' });
        renderMarkdownInto(body, m.content);
        const badges = [
          m.meta?.used_search ? el('span', { className: 'pill accent', text: '已联网查证' }) : null,
          m.meta?.stopped ? el('span', { className: 'pill warn', text: '已停止' }) : null,
        ].filter(Boolean);
        const author = badges.length ? el('div', { className: 'author row-wrap' }, el('span', { text: '创作助手' }), ...badges) : el('div', { className: 'author', text: '创作助手' });
        const attrs = { className: `message ${m.role}`, ...(m.id != null ? { dataset: { msgId: String(m.id) } } : {}) };
        messagesEl.append(el('article', attrs, author, body, replayMessages ? null : renderMessageActions(m, displayList, idx), m.meta?.action ? renderActionProposal(m.meta.action) : renderResearchBlock(m), m.meta?.rule_suggestion ? renderRuleSuggestionCard(m) : null));
      }
    });
    if (hasPending) messagesEl.append(userBubble(pendingUserText, pendingAttachment, pendingPubFocus, pendingSentImages, workId, cb.onOpenLightbox, pendingFocus));
    if (streamText) {
      const visible = stripStreamMarkers(streamText);
      if (visible) renderMarkdownInto(ensureStreamNode(), visible);
    }
    if (switched || autoFollow) scrollToBottom();
    else setScrollTop(savedTop);
  }

  function appendDelta(targetWorkId, delta) {
    if (targetWorkId !== workId || !delta) return;
    if (activityState?.kind === 'discussion') stopActivity();
    messagesEl.querySelector('.empty-state')?.remove();
    const hadNode = Boolean(streamNode);
    streamText += delta; ensureStreamNode();
    if (!hadNode && autoFollow) scrollToBottom();
    if (streamRaf === null) streamRaf = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(flushStreamRender) : setTimeout(flushStreamRender, 16);
  }
  const clearStream = () => { cancelStreamFrame(); streamText = ''; streamNode = null; if (activityState?.kind === 'discussion') stopActivity(); };

  const formatJobProgress = (job) => {
    const st = progressByJob.get(job.id), snapKeys = Array.isArray(job?.snapshot?.page_keys) ? job.snapshot.page_keys : [];
    const progKeys = st?.pages ? [...st.pages.keys()] : [], multi = snapKeys.length > 1 ? snapKeys : (progKeys.length > 1 ? progKeys : []);
    if (snapKeys.length > 1) {
      const live = busyPagesByJob.get(job.id);
      const rem = live ? snapKeys.filter((k) => live.has(k)) : [];
      if (rem.length > 0 && rem.length < snapKeys.length) {
        if (rem.length === 1 && st?.pages?.get(rem[0])) return `剩余 1/${snapKeys.length} 页（${rem[0]} · ${st.pages.get(rem[0])}）`;
        return `剩余 ${rem.length}/${snapKeys.length} 页（${rem.join('、')}）· 详见各页卡片`;
      }
    }
    if (multi.length > 1) return job.status === 'queued' ? `${multi.join('、')} · 排队等待并行空位…` : `共 ${multi.length} 页并行（${multi.join('、')}）· 详见各页卡片`;
    if (st?.pages?.size === 1) { const [[pk, msg]] = st.pages.entries(); return `${pk} · ${msg}`; }
    if (st?.line) return st.line;
    if (job.status === 'queued') return snapKeys.length ? `${snapKeys.join('、')} · 排队等待并行空位…` : '排队等待并行空位…';
    return snapKeys.length === 1 && job.kind !== 'draw' ? `${snapKeys[0]} · 处理中…` : '';
  };

  function renderJobs(jobs) {
    activeJobs = Array.isArray(jobs) ? jobs.map((j) => ({ ...j })) : [];
    const liveIds = new Set(activeJobs.map((j) => j.id));
    for (const id of [...progressByJob.keys()]) if (!liveIds.has(id)) progressByJob.delete(id);
    for (const id of [...busyPagesByJob.keys()]) if (!liveIds.has(id)) busyPagesByJob.delete(id);
    clear(jobBanner);
    if (!activeJobs.length) { jobBanner.hidden = true; return; }
    jobBanner.hidden = false;
    jobBanner.className = activeJobs.length > 1 ? 'job-banner multi' : 'job-banner';
    const list = el('div', { className: 'job-banner-list' });
    for (const job of activeJobs) {
      const label = KIND_LABELS[job.kind] || '正在处理任务', summary = formatJobProgress(job), s = job?.snapshot?.settings;
      const cfgPill = s && typeof s === 'object' ? el('span', { className: 'pill job-config-pill', text: `${modelLabelOf(s.model)} · ${normEffort(s.reasoning_effort)}` }) : null;
      list.append(el('div', { className: 'job-banner-row', dataset: { jobId: job.id } },
        el('div', { className: 'job-banner-info' },
          el('span', { className: `pulse-dot${job.status === 'queued' ? ' queued' : ''}`, 'aria-hidden': 'true' }),
          el('span', { className: 'job-banner-text', text: summary ? `${label}：${summary}` : `${label}…` }),
          cfgPill,
        ),
        el('button', { type: 'button', className: 'sm danger', text: '停止', dataset: { cancelJob: job.id }, onClick: async () => {
          try { await api('POST', `/api/jobs/${encodeURIComponent(job.id)}/cancel`, {}); } catch (err) { cb.onNotify(err.message, 'error'); }
        } }),
      ));
    }
    jobBanner.append(list);
  }

  async function submitInteraction(jobId, requestId, answer) {
    try { await api('POST', `/api/jobs/${encodeURIComponent(jobId)}/respond`, { request_id: requestId, answer }); await cb.onRefreshWork(); }
    catch (err) { cb.onNotify(err.message, 'error'); }
  }

  function renderInteractions(list) {
    clear(interBox);
    if (!activeJobs.length || !list?.length) { interBox.hidden = true; return; }
    interBox.hidden = false;
    for (const item of list) {
      const targetJobId = item.job_id || activeJobs[0]?.id;
      if (!targetJobId) continue;
      const inter = item.interaction || {};
      const card = el('div', { className: 'interaction-card' },
        el('strong', { text: inter.title || '需要你确认' }),
        inter.message ? el('p', { text: inter.message }) : null,
        inter.detail ? el('pre', { text: inter.detail }) : null);
      if (inter.kind === 'approval') {
        card.append(el('div', { className: 'row-end' },
          el('button', { type: 'button', className: 'sm', text: '拒绝', onClick: () => submitInteraction(targetJobId, item.request_id, { decision: 'decline' }) }),
          el('button', { type: 'button', className: 'sm primary', text: '允许本次', onClick: () => submitInteraction(targetJobId, item.request_id, { decision: 'accept' }) })));
      } else if (inter.kind === 'question') {
        const inputs = new Map();
        for (const q of inter.questions || []) {
          const inp = el('input', { className: 'field', type: 'text', placeholder: '输入你的回答…', 'aria-label': q.question || q.header || '回答' });
          inputs.set(q.id, inp);
          card.append(el('label', { text: q.question || q.header || '请回答' }), inp);
          if (q.options?.length) card.append(el('div', { className: 'row-wrap' }, q.options.map((o) => el('button', { type: 'button', className: 'sm', text: o.label, onClick: () => { inp.value = o.label; } }))));
        }
        card.append(el('div', { className: 'row-end' },
          el('button', { type: 'button', className: 'sm', text: '停止并保留', onClick: () => submitInteraction(targetJobId, item.request_id, { decision: 'decline' }) }),
          el('button', { type: 'button', className: 'sm primary', text: '提交回答', onClick: () => {
            const answers = {}; inputs.forEach((inp, qid) => { answers[qid] = inp.value.trim(); });
            submitInteraction(targetJobId, item.request_id, { decision: 'accept', answers });
          } })));
      }
      interBox.append(card);
    }
  }

  function updateProgress(payload) {
    const job = activeJobs.find((j) => j.id === payload?.job_id);
    if (!job) return;
    let st = progressByJob.get(job.id);
    if (!st) { st = { pages: new Map(), line: '' }; progressByJob.set(job.id, st); }
    if (payload.phase === 'queued' || payload.phase === 'running') job.status = payload.phase;
    if ((payload.phase === 'page_done' || payload.phase === 'page_failed' || payload.phase === 'skipped_uncertain') && payload.page_key) {
      busyPages.delete(payload.page_key);
      busyPagesByJob.get(job.id)?.delete(payload.page_key);
      st.pages.delete(payload.page_key);
      renderJobs(activeJobs);
      syncButtons();
      return;
    }
    const msg = [payload.message, payload.detail].filter(Boolean).join(' · ');
    if (payload.page_key) { if (msg) st.pages.set(payload.page_key, msg); }
    else if (msg) st.line = msg;
    renderJobs(activeJobs);
  }

  const syncButtons = () => {
    const busy = sending || acting || appendingMat || isPubGenBusy();
    const hasText = Boolean(composerEl.value.trim()), hasMat = Boolean(matInput.value.trim()), hasImgs = pendingImages.length > 0;
    sendBtn.disabled = busy || (!hasText && !hasImgs && !attachedCand && pubContext?.mode !== 'refine');
    if (stopDiscussBtn) {
      const running = isDiscussionRunning();
      stopDiscussBtn.hidden = !running;
      stopDiscussBtn.disabled = !running || stoppingDiscuss;
      stopDiscussBtn.textContent = stoppingDiscuss ? '停止中…' : '停止回复';
    }
    if (attachImgBtn) attachImgBtn.disabled = busy || pendingImages.length >= 4;
    sbBtn.disabled = busy || (!workId && !hasText && !hasMat);
    sbBtn.title = hasStoryboard ? '基于当前分镜与最新讨论/输入要求更新整篇分镜' : '根据讨论与参考材料生成可编辑分镜';
    if (pubBtn) { pubBtn.hidden = !hasStoryboard; pubBtn.textContent = isPubGenBusy() ? '整理中…' : '整理发布文案'; pubBtn.disabled = busy || !workId || !hasStoryboard || isExtPubBusy(); }
    saveMatBtn.disabled = busy || (!workId && !hasMat);
    uploadRefBtn.disabled = busy || (!workId && !refFile?.files?.length);
    for (const { btn, pageKey } of actionButtons) btn.disabled = Boolean(busy || isPageBusy(pageKey));
    for (const { btn, guard } of msgActionButtons) btn.disabled = Boolean(busy || guard?.());
    syncResearchButtons();
    syncIntentButtons();
  };

  function updateIntentSummary() {
    if (!intentSummary) return;
    const rev = intentServer?.revision || 0, brief = intentServer && !intentServer.is_empty && rev > 0 ? shortPubText(intentServer.intent?.core_question || intentServer.intent?.thesis || '') : '';
    const base = intentServer && !intentServer.is_empty && rev > 0 ? (brief ? `创作意图（已确认第 ${rev} 版 · ${brief}）` : `创作意图（已确认第 ${rev} 版）`) : '创作意图（可选 · 点击提炼或编辑）';
    intentSummary.textContent = intentCandidate ? `${base} · 有待确认建议` : base;
  }

  function syncIntentButtons() {
    if (!intentCtrls) return;
    const busy = Boolean(sending || acting || isPubGenBusy() || intentBusyMode), c = intentCtrls;
    c.extractBtn.disabled = busy || !workId; c.extractBtn.textContent = intentBusyMode === 'extract' ? '提炼中…' : '从讨论提炼候选';
    c.saveBtn.disabled = busy || !workId; c.saveBtn.textContent = intentBusyMode === 'save' ? '保存中…' : '确认保存意图';
    c.discardBtn.hidden = !intentDirty; c.discardBtn.disabled = busy; c.dirtyPill.hidden = !intentDirty;
    for (const b of c.candBtns) b.disabled = busy;
    for (const { btn, isCurrent } of c.restoreBtns) btn.disabled = busy || isCurrent;
  }

  const markIntentDirty = () => { if (!intentDirty) { intentDirty = true; if (intentCtrls) { intentCtrls.dirtyPill.hidden = false; intentCtrls.discardBtn.hidden = false; } } };

  async function runIntentOp(mode, task) {
    if (!workId || sending || acting || isPubGenBusy() || intentBusyMode) return;
    const targetId = workId; intentBusyMode = mode; syncButtons();
    if (mode === 'extract') startActivity('intent', '正在提炼创作意图', '正在梳理讨论与分镜脉络…', targetId);
    try { await task(targetId); }
    catch (err) { if (workId === targetId) cb.onNotify(mode === 'save' && err?.status === 409 ? '创作意图已被其他操作更新，请先刷新后再保存（当前编辑已保留）。' : err.message, 'error'); }
    finally {
      if (mode === 'extract' && activityState?.kind === 'intent') stopActivity();
      intentBusyMode = '';
      if (workId === targetId && mode === 'extract') renderIntent();
      syncButtons();
    }
  }

  const handleExtractIntent = () => runIntentOp('extract', async (targetId) => {
    if (pendingSettingsSave) await pendingSettingsSave.catch(() => {});
    const res = await api('POST', `/api/works/${encodeURIComponent(targetId)}/intent/extract`, {});
    if (workId !== targetId) return;
    if (res?.stopped) { cb.onNotify('已停止提炼创作意图。', 'info'); return; }
    intentCandidate = { candidate: cloneIntent(res?.candidate), note: String(res?.note || '').trim(), based_on_revision: res?.based_on_revision ?? 0 };
    if (intentDrawer) intentDrawer.open = true;
    cb.onNotify('已提炼出创作意图建议，请核对后再决定是否填入保存。', 'good');
  });

  const applySavedIntent = async (saved, msg, clearCand = false) => {
    intentServer = saved; intentDraft = cloneIntent(saved?.intent); intentDirty = false; intentSource = 'manual';
    if (clearCand) intentCandidate = null;
    cb.onNotify(msg, 'good'); renderIntent(); await cb.onRefreshWork();
  };
  const handleSaveIntent = () => runIntentOp('save', async (targetId) => {
    const saved = await api('PUT', `/api/works/${encodeURIComponent(targetId)}/intent`, { intent: cloneIntent(intentDraft), expected_revision: intentServer?.revision ?? 0, source: intentSource || 'manual' });
    if (workId === targetId) await applySavedIntent(saved, saved?.is_empty ? '已清空并保存创作意图。' : `创作意图已确认保存（第 ${saved?.revision || 1} 版）。`);
  });
  const handleRestoreIntent = (revision) => runIntentOp('restore', async (targetId) => {
    const saved = await api('POST', `/api/works/${encodeURIComponent(targetId)}/intent/restore`, { revision });
    if (workId === targetId) await applySavedIntent(saved, `已恢复创作意图第 ${revision} 版（新版本号第 ${saved?.revision || revision} 版）。`, true);
  });

  function renderIntent() {
    updateIntentSummary();
    if (!intentBody) return;
    clear(intentBody); intentCtrls = null;
    if (!workId) { intentBody.append(el('p', { className: 'hint', text: '先开始讨论或输入想法后，可随时提炼或填写本篇创作意图。' })); return; }
    const dirtyPill = el('span', { className: 'pill warn', text: '有未保存修改', hidden: !intentDirty, dataset: { intentDirtyPill: '1' } });
    const extractBtn = el('button', { type: 'button', className: 'sm', text: '从讨论提炼候选', dataset: { intentExtract: '1' }, onClick: handleExtractIntent });
    const discardBtn = el('button', { type: 'button', className: 'sm', text: '放弃修改', hidden: !intentDirty, dataset: { intentDiscard: '1' }, onClick: () => { intentDraft = cloneIntent(intentServer?.intent); intentDirty = false; intentSource = 'manual'; renderIntent(); } });
    const saveBtn = el('button', { type: 'button', className: 'sm primary', text: '确认保存意图', dataset: { intentSave: '1' }, onClick: handleSaveIntent });
    const candBtns = [], restoreBtns = [];
    intentBody.append(el('div', { className: 'row-between' },
      el('div', { className: 'row-wrap' }, intentServer && !intentServer.is_empty && intentServer.revision > 0 ? el('span', { className: 'pill good', text: `已确认第 ${intentServer.revision} 版` }) : el('span', { className: 'hint', text: '所有条目均可选填，不填也可正常创作' }), dirtyPill),
      el('div', { className: 'row-wrap' }, extractBtn, discardBtn, saveBtn),
    ));
    if (intentCandidate) {
      const preview = el('div', { className: 'intent-candidate-preview' }), c = intentCandidate.candidate || cloneIntent();
      for (const [k, label, , m] of INTENT_FIELDS) {
        const val = m === 'list' ? (c[k]?.length ? c[k].join('；') : '') : c[k];
        if (val) preview.append(el('div', null, el('strong', { text: `${label.replace(/（每行一条）$/, '')}：` }), val));
      }
      if (!preview.firstChild) preview.append(el('span', { className: 'hint', text: '当前讨论信息较少，暂未提炼出明确条目，可直接手动填写。' }));
      const dismissBtn = el('button', { type: 'button', className: 'sm', text: '暂不采用', dataset: { intentDismissCand: '1' }, onClick: () => { intentCandidate = null; renderIntent(); } });
      const applyBtn = el('button', { type: 'button', className: 'sm primary', text: '填入编辑框核对', dataset: { intentApplyCand: '1' }, onClick: () => { intentDraft = cloneIntent(intentCandidate.candidate); intentDirty = true; intentSource = 'extract_confirmed'; intentCandidate = null; cb.onNotify('已填入编辑框，请核对修改后点击「确认保存意图」保存。', 'info'); renderIntent(); } });
      candBtns.push(dismissBtn, applyBtn);
      intentBody.append(el('div', { className: 'intent-candidate', dataset: { intentCandidate: '1' } },
        el('div', { className: 'row-between' }, el('strong', { text: '模型提炼建议 · 尚未覆盖已确认意图' }), el('span', { className: 'pill warn', text: '待核对' })),
        intentCandidate.note ? el('p', { className: 'hint', text: intentCandidate.note }) : null, preview, el('div', { className: 'row-end' }, dismissBtn, applyBtn)));
    }
    const form = el('div', { className: 'intent-form' });
    for (const [k, label, ph, m] of INTENT_FIELDS) {
      const val = m === 'list' ? (intentDraft[k] || []).join('\n') : (intentDraft[k] || '');
      const onInput = (e) => { intentDraft[k] = m === 'list' ? linesToList(e.target.value) : e.target.value; markIntentDirty(); };
      form.append(el('label', { text: label }), el(m === 'text' ? 'input' : 'textarea', { ...(m === 'text' ? { type: 'text' } : { rows: 2 }), className: 'field', placeholder: ph, 'aria-label': label, value: val, dataset: { intentField: k }, onInput }));
    }
    intentBody.append(form);
    const history = Array.isArray(intentServer?.history) ? intentServer.history : [];
    if (history.length) {
      const histBody = el('div', { className: 'review-drawer-body' });
      for (const h of history) {
        const isCurrent = h.revision === intentServer?.revision;
        const rBtn = el('button', { type: 'button', className: 'sm', text: isCurrent ? '当前版本' : '恢复此版', disabled: isCurrent, dataset: { intentRestore: String(h.revision) }, onClick: () => handleRestoreIntent(h.revision) });
        restoreBtns.push({ btn: rBtn, isCurrent });
        histBody.append(el('div', { className: 'intent-history-row' }, el('div', { className: 'intent-history-meta' },
          el('div', { className: 'row-wrap' }, el('span', { className: `pill${isCurrent ? ' good' : ''}`, text: `第 ${h.revision} 版` }), el('span', { className: 'pill', text: INTENT_SRC_LABELS[h.source] || h.source || '手动编辑' }), h.created_at ? el('span', { className: 'hint', text: shortTime(h.created_at) }) : null),
          el('span', { className: 'hint', text: shortPubText(h.core_question || h.thesis || '') || '（空意图）' })), rBtn));
      }
      const histDetails = el('details', { className: 'sb-sub-drawer intent-history', open: intentHistoryOpen, dataset: { intentHistory: '1' } }, el('summary', { text: `历史版本（共 ${history.length} 版）` }), histBody);
      histDetails.addEventListener('toggle', () => { intentHistoryOpen = histDetails.open; });
      intentBody.append(histDetails);
    }
    intentCtrls = { extractBtn, saveBtn, discardBtn, dirtyPill, candBtns, restoreBtns };
    syncIntentButtons();
  }

  function prefillSuggestion(text) {
    const clean = String(text || '').trim();
    if (!clean) { composerEl.focus(); return; }
    composerEl.value = composerEl.value.trim() ? `${composerEl.value.trimEnd()}\n\n${clean}` : clean;
    draftDirty = true; syncButtons();
    if (workId) { draftStatus.textContent = '草稿待保存…'; clearDraftTimer(); draftTimer = setTimeout(saveDraftNow, 350); }
    composerEl.focus();
  }

  function render(detail) {
    const nextId = detail?.work?.id || null, switched = nextId !== workId;
    if (switched) {
      clearDraftTimer(); clearStream(); stopActivity(); autoFollow = true;
      pendingUserText = ''; pendingAttachment = null; pendingPubFocus = null; pendingFocus = 'auto'; pendingImages = []; pendingSentImages = []; attachedCand = null; pubContext = null; discussionFocus = 'auto'; lastMsgCount = 0;
      editingMsgId = null; editingText = ''; editingFocus = 'auto'; lastMessages = []; replayMessages = null;
      progressByJob.clear(); busyPagesByJob.clear(); activeJobs = [];
      editingRuleMsgs.clear(); ruleDrafts.clear();
      intentServer = null; intentDraft = cloneIntent(); intentDirty = false; intentSource = 'manual'; intentCandidate = null; intentBusyMode = ''; intentHistoryOpen = false;
      if (refFile) refFile.value = ''; if (chatImgFile) chatImgFile.value = '';
    }
    workId = nextId;
    projectId = detail?.work?.project_id || detail?.project?.id || null;
    if (detail && 'intent' in detail) intentServer = detail.intent || null;
    if (switched || !intentDirty) { intentDraft = cloneIntent(intentServer?.intent); intentDirty = false; intentSource = 'manual'; renderIntent(); }
    else { updateIntentSummary(); syncIntentButtons(); }
    if (switched && workId && pubGenWorks.has(workId)) startActivity('publication', '正在整理发布文案', '正在整合分镜与讨论脉络…', workId);
    hasStoryboard = Boolean(detail?.storyboard);
    projectBadge.hidden = !detail?.project;
    if (detail?.project) projectBadge.textContent = `项目 · ${detail.project.name}`;

    const sDraft = detail?.work?.composer_draft ?? '';
    const busySend = sending || isPubGenBusy();
    const draftChanged = switched || (!busySend && sDraft !== lastSavedDraft);
    if (switched) { draftDirty = false; composerEl.value = sDraft; }
    else if (!busySend && !draftDirty && document.activeElement !== composerEl && composerEl.value === lastSavedDraft) composerEl.value = sDraft;
    if (switched || !busySend) lastSavedDraft = sDraft;
    if (draftChanged && !draftDirty) draftStatus.textContent = '';

    const sMat = detail?.work?.materials ?? '';
    const matChanged = switched || (!busySend && sMat !== lastSavedMaterials);
    if (switched) { matDirty = false; matInput.value = sMat; }
    else if (!busySend && !matDirty && document.activeElement !== matInput && matInput.value === lastSavedMaterials) matInput.value = sMat;
    if (switched || !busySend) lastSavedMaterials = sMat;
    if (matChanged && !matDirty) matStatus.textContent = '';

    renderRefGrid(refsList, detail?.references || [], '暂无本篇参考图', async (ref) => {
      try { await api('DELETE', `/api/works/${encodeURIComponent(workId)}/references/${encodeURIComponent(ref.id)}`); await cb.onRefreshWork(); }
      catch (err) { cb.onNotify(err.message, 'error'); }
    }, cb.onOpenLightbox);
    const nextJobs = Array.isArray(detail?.active_jobs) ? detail.active_jobs : (detail?.active_job ? [detail.active_job] : []);
    busyPages.clear(); busyPagesByJob.clear(); allPagesBusy = false;
    if (detail?.busy_pages && typeof detail.busy_pages === 'object') {
      for (const [pk, info] of Object.entries(detail.busy_pages)) {
        busyPages.add(pk);
        const jid = info?.job_id;
        if (!jid) continue;
        (busyPagesByJob.get(jid) || busyPagesByJob.set(jid, new Set()).get(jid)).add(pk);
        if (info.message) (progressByJob.get(jid) || progressByJob.set(jid, { pages: new Map(), line: '' }).get(jid)).pages.set(pk, info.message);
      }
      for (const [jid, st] of progressByJob.entries()) {
        const live = busyPagesByJob.get(jid);
        for (const pk of [...st.pages.keys()]) if (!live || !live.has(pk)) st.pages.delete(pk);
      }
    } else {
      for (const j of nextJobs) {
        const keys = Array.isArray(j?.snapshot?.page_keys) ? j.snapshot.page_keys : [];
        if (keys.length) { if (j?.id) busyPagesByJob.set(j.id, new Set(keys)); for (const pk of keys) busyPages.add(pk); }
        else allPagesBusy = true;
      }
    }
    renderJobs(nextJobs);
    renderInteractions(detail?.pending_interactions || []);
    const chatOps = Array.isArray(detail?.active_chat_ops) ? detail.active_chat_ops : [];
    const activeOp = chatOps.find((o) => o && CANCELLABLE_ACTIVITY_KINDS.has(o.kind));
    if (activeOp && (!activityState || activityState.restored)) {
      const startedMs = Date.parse(activeOp.started_at || '') || Date.now();
      const prefix = activeOp.kind === 'rewrite' && activeOp.page_key
        ? `正在改写 ${activeOp.page_key} 分镜`
        : (ACTIVITY_OP_PREFIX[activeOp.kind] || '正在处理任务');
      if (!activityState || activityState.workId !== workId || activityState.kind !== activeOp.kind || !activityState.restored) {
        startActivity(activeOp.kind, prefix, activeOp.message || '正在处理中…', workId, { startedAt: startedMs, stopping: Boolean(activeOp.stopping), restored: true });
      } else {
        activityState.stopping = Boolean(activeOp.stopping);
        if (activeOp.message) activityState.message = activeOp.message;
        renderActivity();
      }
    } else if (!activeOp && activityState?.restored) {
      stopActivity();
    }
    const msgs = detail?.messages || [];
    const prevMsgs = lastMessages;
    lastMessages = msgs.slice();
    if (editingMsgId != null && !msgs.some((m) => m.id === editingMsgId && m.role === 'user')) { editingMsgId = null; editingText = ''; }
    if (!pendingUserText) lastMsgCount = msgs.length;
    const keepInlineEditor = !switched && editingMsgId != null && !replayMessages && prevMsgs.length === msgs.length && prevMsgs.at(-1)?.id === msgs.at(-1)?.id;
    if (!keepInlineEditor) renderMessages(msgs, switched);
    syncComposerBars(); syncButtons();
  }

  async function saveDraftNow() {
    if (!workId || composerEl.value === lastSavedDraft) { draftDirty = false; return; }
    const targetId = workId, text = composerEl.value;
    try {
      await api('PUT', `/api/works/${encodeURIComponent(targetId)}/draft`, { text });
      if (workId !== targetId) return;
      lastSavedDraft = text;
      if (composerEl.value === text) { draftDirty = false; draftStatus.textContent = text ? '草稿已自动保存' : ''; }
    } catch { /* ignore transient error */ }
  }

  async function ensureWorkReady() {
    if (workId) return workId;
    const id = await cb.onEnsureWork?.();
    if (!id) throw new Error('创建新主题失败，请重试。');
    workId = id; lastSavedDraft = ''; lastSavedMaterials = ''; lastMsgCount = 0;
    return id;
  }
  async function persistMaterials(targetId, text) {
    const saved = await api('PUT', `/api/works/${encodeURIComponent(targetId)}/materials`, { text });
    if (workId !== targetId) return;
    const canonical = typeof saved?.materials === 'string' ? saved.materials : text.trim();
    lastSavedMaterials = canonical;
    if (matInput.value === text) { matInput.value = canonical; matDirty = false; matStatus.textContent = '已保存'; }
  }
  async function flushMaterialsIfNeeded(hadWork, targetId) {
    const text = matInput.value;
    if (hadWork ? !(matDirty && text !== lastSavedMaterials) : !text.trim()) return;
    matDirty = true;
    await persistMaterials(targetId, text);
  }

  messagesEl.addEventListener('scroll', () => {
    if (syncingScroll || !(messagesEl.clientHeight > 0)) return;
    const top = messagesEl.scrollTop, delta = top - lastScrollTop, gap = scrollGap();
    if (Math.abs(delta) <= 0.5) return;
    if (gap > FOLLOW_THRESHOLD || (delta < 0 && gap > 4)) autoFollow = false;
    else if (delta > 0 && gap <= FOLLOW_THRESHOLD) autoFollow = true;
    lastScrollTop = top;
  }, { passive: true });
  messagesEl.addEventListener('wheel', (e) => {
    if (e.deltaY < 0 && messagesEl.scrollHeight > (messagesEl.clientHeight || 0) + 2) autoFollow = false;
    else if (e.deltaY > 0 && !autoFollow && scrollGap() <= FOLLOW_THRESHOLD) autoFollow = true;
  }, { passive: true });

  composerEl.addEventListener('input', () => {
    draftDirty = true; syncButtons();
    if (!workId) return;
    draftStatus.textContent = '草稿待保存…'; clearDraftTimer();
    draftTimer = setTimeout(saveDraftNow, 350);
  });
  matInput.addEventListener('input', () => { matDirty = true; matStatus.textContent = ''; syncButtons(); });
  refFile?.addEventListener('change', syncButtons);
  composerEl.addEventListener('blur', () => { if (draftTimer) { clearDraftTimer(); saveDraftNow(); } });
  composerEl.addEventListener('keydown', (e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && !sendBtn.disabled) { e.preventDefault(); handleDiscuss(); } });
  composerEl.addEventListener('paste', (e) => {
    const cd = e.clipboardData;
    if (!cd) return;
    const files = [];
    for (const it of cd.items || []) if (it.kind === 'file' && String(it.type || '').startsWith('image/')) { const f = it.getAsFile?.(); if (f) files.push(f); }
    if (!files.length) for (const f of cd.files || []) if (String(f?.type || '').startsWith('image/')) files.push(f);
    if (files.length) { e.preventDefault(); addChatImages(files); }
  });
  attachImgBtn?.addEventListener('click', () => { if (!attachImgBtn.disabled) chatImgFile?.click(); });
  chatImgFile?.addEventListener('change', async () => { const files = [...(chatImgFile.files || [])]; chatImgFile.value = ''; await addChatImages(files); });
  if (composeBox) {
    let dragDepth = 0;
    const hasFiles = (e) => { const t = e.dataTransfer?.types; return !t || [...t].includes('Files'); };
    const setDrag = (on) => { if (composeBox.classList) composeBox.classList.toggle('drag-over', on); else composeBox.className = on ? 'compose-box drag-over' : 'compose-box'; };
    composeBox.addEventListener('dragenter', (e) => { if (hasFiles(e)) { dragDepth += 1; setDrag(true); } });
    composeBox.addEventListener('dragover', (e) => { if (hasFiles(e)) { e.preventDefault(); setDrag(true); } });
    composeBox.addEventListener('dragleave', () => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) setDrag(false); });
    composeBox.addEventListener('drop', (e) => { dragDepth = 0; setDrag(false); const files = [...(e.dataTransfer?.files || [])]; if (files.length) { e.preventDefault(); addChatImages(files); } });
  }
  modelSel?.addEventListener('change', () => saveSettingsPatch({ model: modelSel.value }));
  effortSel?.addEventListener('change', () => { const eff = normEffort(effortSel.value); effortSel.dataset.val = eff; return saveSettingsPatch({ reasoning_effort: eff }); });

  async function handleStopDiscussion() {
    if (!workId || !isDiscussionRunning() || stoppingDiscuss) return;
    const targetId = workId;
    stoppingDiscuss = true; syncButtons(); renderActivity();
    try {
      await api('POST', `/api/works/${encodeURIComponent(targetId)}/discussion/cancel`, {});
    } catch (err) {
      if (discussionActiveWorkId === targetId) { stoppingDiscuss = false; syncButtons(); renderActivity(); }
      cb.onNotify(err.message, 'error');
    }
  }

  async function confirmTruncateIfNeeded(anchorMsg) {
    if (!anchorMsg || anchorMsg.id == null) return true;
    const idx = lastMessages.findIndex((m) => m.id === anchorMsg.id);
    if (idx === -1) return true;
    const after = lastMessages.slice(idx + 1);
    const hasLaterTurns = after.some((m) => m.role === 'user');
    if (!hasLaterTurns && after.length <= 1) return true;
    if (typeof cb.onConfirm !== 'function') return true;
    return cb.onConfirm(
      '从这条消息重新生成？',
      `将清除这条消息之后的 ${after.length} 条后续对话，并按新回复继续（不会影响已生成的分镜、创作意图和画稿）。`,
      '确认并重新生成',
    );
  }

  async function runReplay(targetMsg, { mode, newText = '', overrideFocus = '' }) {
    if (!workId || sending || acting || appendingMat || isPubGenBusy() || targetMsg?.id == null) return;
    const idx = lastMessages.findIndex((m) => m.id === targetMsg.id);
    const anchor = idx >= 0 ? findReplayAnchor(lastMessages, idx) : (targetMsg.role === 'user' ? targetMsg : null);
    if (!anchor) return;
    if (!await confirmTruncateIfNeeded(anchor)) return;
    const targetId = workId, anchorIdx = lastMessages.findIndex((m) => m.id === anchor.id);
    const isPlain = !anchor.meta?.attachment && !anchor.meta?.publication_focus;
    const effFocus = isPlain ? (overrideFocus || anchor.meta?.discussion_focus || 'auto') : 'auto';
    const nextMeta = { ...(anchor.meta || {}) };
    if (isPlain) { if (effFocus !== 'auto') nextMeta.discussion_focus = effFocus; else delete nextMeta.discussion_focus; }
    const optimisticAnchor = { ...anchor, content: mode === 'edit' ? newText : anchor.content, meta: Object.keys(nextMeta).length ? nextMeta : null };
    clearDraftTimer(); sending = true; discussionActiveWorkId = targetId; stoppingDiscuss = false;
    editingMsgId = null; editingText = ''; clearStream();
    replayMessages = anchorIdx >= 0 ? [...lastMessages.slice(0, anchorIdx), optimisticAnchor] : [optimisticAnchor];
    autoFollow = true; renderMessages(lastMessages, false); scrollToBottom();
    syncButtons(); syncComposerBars();
    try {
      if (pendingSettingsSave) await pendingSettingsSave.catch(() => {});
      await flushMaterialsIfNeeded(true, targetId);
      const body = mode === 'edit' ? { text: newText } : {};
      if (isPlain && overrideFocus) body.discussion_focus = overrideFocus;
      const endpoint = mode === 'edit' ? 'edit' : 'retry';
      startActivity('discussion', effFocus === 'research' ? '正在查资料与整理要点' : '正在重新生成回复', '正在连接创作助手…', targetId);
      const res = await api('POST', `/api/works/${encodeURIComponent(targetId)}/messages/${encodeURIComponent(targetMsg.id)}/${endpoint}`, body);
      replayMessages = null; clearStream();
      if (res?.stopped) cb.onNotify('已停止本次回复，可随时点击重试或编辑。', 'info');
      await cb.onRefreshWork(); await cb.onRefreshLibrary();
    } catch (err) {
      replayMessages = null; clearStream();
      cb.onNotify(err.message, 'error');
      if (workId) await cb.onRefreshWork();
    } finally {
      if (activityState?.kind === 'discussion') stopActivity();
      discussionActiveWorkId = null; stoppingDiscuss = false; sending = false; replayMessages = null;
      syncButtons(); syncComposerBars();
    }
  }

  function handleRetryMessage(msg) {
    return runReplay(msg, { mode: 'retry', overrideFocus: '' });
  }

  function handleEditMessage(msg) {
    const clean = editingText.trim();
    if (!clean) return;
    const isPlain = !msg?.meta?.attachment && !msg?.meta?.publication_focus;
    return runReplay(msg, { mode: 'edit', newText: clean, overrideFocus: isPlain ? (editingFocus || 'auto') : '' });
  }

  async function handleDiscuss() {
    const rawText = composerEl.value.trim(), hadWork = Boolean(workId), sentAtt = attachedCand, sentPub = pubContext, sentImgs = pendingImages.slice();
    const sentFocus = sentAtt || sentPub ? 'auto' : discussionFocus;
    if (sending || acting || appendingMat || isPubGenBusy() || (!rawText && !sentImgs.length && !sentAtt && sentPub?.mode !== 'refine')) return;
    const text = rawText || (sentAtt ? DEFAULT_ATTACH_PROMPT : (sentImgs.length ? DEFAULT_CHAT_IMG_PROMPT : DEFAULT_PUB_REFINE_PROMPT));
    clearDraftTimer(); sending = true; editingMsgId = null; editingText = ''; clearStream(); syncButtons(); syncComposerBars();
    let optimisticShown = false;
    try {
      if (pendingSettingsSave) await pendingSettingsSave.catch(() => {});
      const targetId = await ensureWorkReady();
      discussionActiveWorkId = targetId; stoppingDiscuss = false; syncButtons();
      await flushMaterialsIfNeeded(hadWork, targetId);
      draftDirty = false; pendingUserText = text; pendingAttachment = sentAtt; pendingPubFocus = sentPub; pendingFocus = sentFocus; pendingSentImages = sentImgs; optimisticShown = true;
      attachedCand = null; pubContext = null; pendingImages = []; syncComposerBars();
      messagesEl.querySelector('.empty-state')?.remove();
      messagesEl.append(userBubble(text, sentAtt, sentPub, sentImgs, targetId, cb.onOpenLightbox, sentFocus));
      autoFollow = true; scrollToBottom(); composerEl.value = ''; draftStatus.textContent = '';
      if (hadWork && (rawText || lastSavedDraft)) { await api('PUT', `/api/works/${encodeURIComponent(targetId)}/draft`, { text: '' }); lastSavedDraft = ''; }
      const body = sentAtt ? { text, candidate_id: sentAtt.candidateId, page_key: sentAtt.pageKey } : (sentPub ? { text, publication_context: sentPub } : { text });
      if (sentFocus !== 'auto') body.discussion_focus = sentFocus;
      if (sentImgs.length) body.images = sentImgs.map((i) => ({ name: i.name, data_base64: i.dataUrl }));
      startActivity('discussion', sentFocus === 'research' ? '正在查资料与整理要点' : '正在思考回复', '正在连接创作助手…', targetId);
      const res = await api('POST', `/api/works/${encodeURIComponent(targetId)}/messages`, body);
      pendingUserText = ''; pendingAttachment = null; pendingPubFocus = null; pendingFocus = 'auto'; pendingSentImages = []; clearStream();
      if (res?.stopped) cb.onNotify('已停止本次回复，可随时点击重试或编辑。', 'info');
      await cb.onRefreshWork(); await cb.onRefreshLibrary();
    } catch (err) {
      pendingUserText = ''; pendingAttachment = null; pendingPubFocus = null; pendingFocus = 'auto'; pendingSentImages = [];
      if (optimisticShown) {
        composerEl.value = rawText;
        if (sentAtt) attachedCand = sentAtt;
        if (sentPub) pubContext = sentPub;
        if (sentImgs.length) pendingImages = sentImgs;
        syncComposerBars();
      }
      if (composerEl.value) draftDirty = true;
      clearStream(); cb.onNotify(`${err.message}（输入已保留）`, 'error');
      if (workId) await cb.onRefreshWork();
    } finally { if (activityState?.kind === 'discussion') stopActivity(); discussionActiveWorkId = null; stoppingDiscuss = false; sending = false; syncButtons(); syncComposerBars(); }
  }

  async function handleGenerateStoryboard() {
    const instruction = composerEl.value.trim(), hadWork = Boolean(workId);
    if (sending || acting || isPubGenBusy() || (!hadWork && !instruction && !matInput.value.trim())) return;
    clearDraftTimer(); sending = true; sbBtn.textContent = '生成中…'; syncButtons(); renderPendingImages();
    startActivity('storyboard', '正在生成分镜', '正在连接创作助手…');
    try {
      if (pendingSettingsSave) await pendingSettingsSave.catch(() => {});
      const targetId = await ensureWorkReady();
      if (activityState) activityState.workId = targetId;
      await flushMaterialsIfNeeded(hadWork, targetId);
      const res = await api('POST', `/api/works/${encodeURIComponent(targetId)}/storyboard/generate`, { instruction });
      if (res?.stopped) {
        cb.onNotify('已停止生成分镜，原有分镜与输入内容已保留。', 'info');
        if (!hadWork && workId) await cb.onRefreshWork();
        return;
      }
      if (instruction) { composerEl.value = ''; draftDirty = false; draftStatus.textContent = ''; if (hadWork) await api('PUT', `/api/works/${encodeURIComponent(targetId)}/draft`, { text: '' }); lastSavedDraft = ''; }
      cb.onNotify('分镜与文案已生成，请在右侧核对或微调。', 'good'); await cb.onStoryboardReady();
    } catch (err) {
      if (composerEl.value) draftDirty = true;
      cb.onNotify(err.message, 'error'); if (!hadWork && workId) await cb.onRefreshWork();
    } finally { if (activityState?.kind === 'storyboard') stopActivity(); sbBtn.textContent = '生成分镜'; sending = false; syncButtons(); renderPendingImages(); }
  }

  function startPublicationDiscussion(ctx = { mode: 'discuss' }) {
    attachedCand = null; renderAttachment();
    const raw = ctx && typeof ctx === 'object' ? ctx : {}, text = String(raw.text || '').trim();
    pubContext = raw.mode === 'refine' && text
      ? { mode: 'refine', part: String(raw.part || '').trim(), option_id: String(raw.option_id || '').trim(), label: String(raw.label || '').trim(), angle: String(raw.angle || '').trim(), text }
      : { mode: 'discuss' };
    renderPubHint(); renderFocusBar(); syncButtons(); composerEl.focus();
  }

  async function handleGeneratePublication() {
    if (sending || acting || isPubGenBusy() || !workId || !hasStoryboard || isExtPubBusy()) return;
    const rawText = composerEl.value.trim(), sentPub = pubContext, targetId = workId;
    const reqDraft = cb.getPublicationRequirements?.(targetId);
    const focusOpt = sentPub?.mode === 'refine' && sentPub.text ? sentPub : null;
    const displayText = rawText || (focusOpt ? DEFAULT_PUB_GEN_REFINE_TEXT : DEFAULT_PUB_GEN_TEXT);
    clearDraftTimer(); pubGenWorks.add(targetId);
    pubContext = null; syncComposerBars(); syncButtons();
    let optimisticShown = false;
    try {
      if (pendingSettingsSave) await pendingSettingsSave.catch(() => {});
      if (workId === targetId) {
        draftDirty = false; pendingUserText = displayText; pendingAttachment = null; pendingPubFocus = focusOpt; optimisticShown = true;
        messagesEl.querySelector('.empty-state')?.remove(); messagesEl.append(userBubble(displayText, null, focusOpt));
        autoFollow = true; scrollToBottom(); composerEl.value = ''; draftStatus.textContent = '';
        startActivity('publication', '正在整理发布文案', '正在整合分镜与讨论脉络…', targetId);
      }
      cb.onPublicationStart?.(targetId);
      if (rawText || lastSavedDraft) { await api('PUT', `/api/works/${encodeURIComponent(targetId)}/draft`, { text: '' }); if (workId === targetId) lastSavedDraft = ''; }
      const body = { instruction: rawText, record_in_chat: true };
      if (typeof reqDraft === 'string') body.requirements = reqDraft;
      if (focusOpt) body.focus_option = focusOpt;
      const pubRes = await api('POST', `/api/works/${encodeURIComponent(targetId)}/publication/generate`, body);
      if (pubRes?.stopped) {
        if (workId === targetId) {
          pendingUserText = ''; pendingPubFocus = null;
          if (optimisticShown) { composerEl.value = rawText; if (sentPub) { pubContext = sentPub; renderPubHint(); } }
          if (composerEl.value) draftDirty = true;
          cb.onNotify('已停止整理发布文案，输入已保留。', 'info');
          await cb.onRefreshWork();
        }
        return;
      }
      if (workId === targetId) { pendingUserText = ''; pendingPubFocus = null; cb.onNotify('发布文案候选已整理完成，请查看会话摘要与右侧混搭区。', 'good'); await cb.onRefreshWork(); }
      await cb.onRefreshLibrary();
    } catch (err) {
      if (workId === targetId) {
        pendingUserText = ''; pendingPubFocus = null;
        if (optimisticShown) { composerEl.value = rawText; if (sentPub) { pubContext = sentPub; renderPubHint(); } }
        if (composerEl.value) draftDirty = true;
        cb.onNotify(`${err.message}（输入已保留）`, 'error'); await cb.onRefreshWork();
      }
    } finally { pubGenWorks.delete(targetId); cb.onPublicationEnd?.(targetId); if (activityState?.kind === 'publication' && activityState.workId === targetId) stopActivity(); syncButtons(); syncComposerBars(); }
  }

  function setExternalPubBusy(wid, flag) { if (!wid) return; if (flag) extPubBusyWorks.add(wid); else extPubBusyWorks.delete(wid); if (wid === workId) syncButtons(); }

  sendBtn.addEventListener('click', handleDiscuss);
  stopDiscussBtn?.addEventListener('click', handleStopDiscussion);
  sbBtn.addEventListener('click', handleGenerateStoryboard);
  pubBtn?.addEventListener('click', handleGeneratePublication);
  saveMatBtn.addEventListener('click', async () => {
    const text = matInput.value, hadWork = Boolean(workId);
    if (sending || acting || appendingMat || isPubGenBusy() || (!hadWork && !text.trim())) return;
    sending = true; saveMatBtn.textContent = '保存中…'; syncButtons(); renderPendingImages();
    try { await persistMaterials(await ensureWorkReady(), text); if (!hadWork) await cb.onRefreshWork(); }
    catch (err) { if (matInput.value !== lastSavedMaterials) matDirty = true; cb.onNotify(err.message, 'error'); if (!hadWork && workId) await cb.onRefreshWork(); }
    finally { saveMatBtn.textContent = '保存参考材料'; sending = false; syncButtons(); renderPendingImages(); }
  });
  uploadRefBtn.addEventListener('click', async () => {
    const file = refFile?.files?.[0], hadWork = Boolean(workId);
    if (sending || acting || isPubGenBusy() || !file) return;
    sending = true; uploadRefBtn.textContent = '上传中…'; syncButtons(); renderPendingImages();
    try {
      const dataUrl = await readFileAsBase64(file), targetId = await ensureWorkReady();
      await api('POST', `/api/works/${encodeURIComponent(targetId)}/references`, { name: file.name.replace(/\.[^.]+$/, '') || '本篇参考图', use_mode: $('workRefMode').value, data_base64: dataUrl });
      refFile.value = ''; await cb.onRefreshWork();
    } catch (err) { cb.onNotify(err.message, 'error'); if (!hadWork && workId) await cb.onRefreshWork(); }
    finally { uploadRefBtn.textContent = '上传参考图'; sending = false; syncButtons(); renderPendingImages(); }
  });

  syncComposerBars();
  syncButtons();
  return { render, renderModelConfig, appendDelta, clearStream, updateProgress, updateChatProgress, attachCandidate, startPublicationDiscussion, setExternalPubBusy, prefillSuggestion, flushDraft: saveDraftNow, focusComposer: () => composerEl.focus() };
}
