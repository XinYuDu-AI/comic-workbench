import { api, clear, el, readFileAsBase64, renderRefGrid } from './api.js';
import { renderMarkdownInto } from './markdown.js';

const $ = (id) => document.getElementById(id);
const KIND_LABELS = { draw: '正在绘制整页漫画', revise: '正在定向修订页面', redraw: '正在重画该页', check: '正在核对文字与画面' };
const emptyBox = (h, p) => el('div', { className: 'empty-state' }, el('h2', { text: h }), el('p', { text: p }));
const userBubble = (text) => el('article', { className: 'message user' }, el('div', { className: 'author', text: '你' }), el('div', { className: 'body', text }));

export function createChat(cb) {
  const messagesEl = $('messages'), composerEl = $('composerInput'), projectBadge = $('composerProject');
  const draftStatus = $('draftStatus'), sendBtn = $('sendDiscussBtn'), sbBtn = $('generateStoryboardBtn');
  const matInput = $('materialsInput'), matStatus = $('materialsStatus'), saveMatBtn = $('saveMaterialsBtn');
  const refsList = $('workRefsList'), refFile = $('workRefFile'), uploadRefBtn = $('uploadWorkRefBtn');
  const jobBanner = $('activeJobBanner'), interBox = $('interactionsBox');

  let workId = null, sending = false, streamText = '', streamNode = null, streamRaf = null, draftTimer = null;
  let lastSavedDraft = '', lastSavedMaterials = '', progressLine = '', activeJob = null, activeJobId = null;
  let draftDirty = false, matDirty = false, pendingUserText = '', lastMsgCount = 0;
  const pageProgress = new Map();

  const clearDraftTimer = () => { if (draftTimer) { clearTimeout(draftTimer); draftTimer = null; } };
  const cancelStreamFrame = () => { if (streamRaf !== null) { (typeof cancelAnimationFrame === 'function' ? cancelAnimationFrame : clearTimeout)(streamRaf); streamRaf = null; } };
  const flushStreamRender = () => { streamRaf = null; if (!streamText) return; renderMarkdownInto(ensureStreamNode(), streamText); messagesEl.scrollTop = messagesEl.scrollHeight; };
  function ensureStreamNode() {
    if (!streamNode) { streamNode = el('div', { className: 'body md-body' }); messagesEl.append(el('article', { className: 'message assistant streaming' }, el('div', { className: 'author', text: '创作助手（正在回复…）' }), streamNode)); }
    return streamNode;
  }

  function renderMessages(messages) {
    cancelStreamFrame(); clear(messagesEl); streamNode = null;
    if (!workId) {
      messagesEl.append(emptyBox('开始你的下一篇知识漫画', '直接在这里输入想法或参考材料即可自动创建新主题开始创作，也可以点击左侧「+ 新主题」或选择已有作品。'));
      return;
    }
    const hasPending = Boolean(pendingUserText) && !messages.slice(lastMsgCount).some((m) => m.role === 'user' && m.content === pendingUserText);
    if (!messages.length && !hasPending && !streamText) {
      messagesEl.append(emptyBox('先聊聊这篇想讲清什么', '可以粘贴参考材料、说明目标读者，或直接点击「生成分镜」进入分镜与文案确认。'));
      return;
    }
    for (const m of messages) {
      const isUser = m.role === 'user';
      const body = isUser ? el('div', { className: 'body', text: m.content }) : el('div', { className: 'body md-body' });
      if (!isUser) renderMarkdownInto(body, m.content);
      messagesEl.append(el('article', { className: `message ${m.role}` }, el('div', { className: 'author', text: isUser ? '你' : '创作助手' }), body));
    }
    if (hasPending) messagesEl.append(userBubble(pendingUserText));
    if (streamText) renderMarkdownInto(ensureStreamNode(), streamText);
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function appendDelta(targetWorkId, delta) {
    if (targetWorkId !== workId || !delta) return;
    messagesEl.querySelector('.empty-state')?.remove();
    streamText += delta; ensureStreamNode();
    if (streamRaf === null) streamRaf = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(flushStreamRender) : setTimeout(flushStreamRender, 16);
  }
  const clearStream = () => { cancelStreamFrame(); streamText = ''; streamNode = null; };

  const formatProgress = () => {
    if (pageProgress.size > 1) return [...pageProgress.entries()].map(([pk, msg]) => `${pk}：${msg}`).join(' ｜ ');
    if (pageProgress.size === 1) { const [[pk, msg]] = pageProgress.entries(); return `${pk} · ${msg}`; }
    return progressLine;
  };

  function renderJob(job) {
    const nextJobId = job?.id || null;
    if (!job || nextJobId !== activeJobId) { pageProgress.clear(); progressLine = ''; }
    activeJob = job || null; activeJobId = nextJobId; clear(jobBanner);
    if (!activeJob) { jobBanner.hidden = true; return; }
    jobBanner.hidden = false; jobBanner.className = 'job-banner';
    const label = KIND_LABELS[activeJob.kind] || '正在处理任务', summary = formatProgress();
    jobBanner.append(
      el('div', { className: 'job-banner-info' }, el('span', { className: 'pulse-dot', 'aria-hidden': 'true' }), el('span', { text: summary ? `${label}：${summary}` : `${label}…` })),
      el('button', { type: 'button', className: 'sm danger', text: '停止', onClick: async () => {
        try { await api('POST', `/api/jobs/${encodeURIComponent(activeJob.id)}/cancel`, {}); } catch (err) { cb.onNotify(err.message, 'error'); }
      } }),
    );
  }

  async function submitInteraction(jobId, requestId, answer) {
    try { await api('POST', `/api/jobs/${encodeURIComponent(jobId)}/respond`, { request_id: requestId, answer }); await cb.onRefreshWork(); }
    catch (err) { cb.onNotify(err.message, 'error'); }
  }

  function renderInteractions(job, list) {
    clear(interBox);
    if (!job || !list?.length) { interBox.hidden = true; return; }
    interBox.hidden = false;
    for (const item of list) {
      const inter = item.interaction || {};
      const card = el('div', { className: 'interaction-card' },
        el('strong', { text: inter.title || '需要你确认' }),
        inter.message ? el('p', { text: inter.message }) : null,
        inter.detail ? el('pre', { text: inter.detail }) : null);
      if (inter.kind === 'approval') {
        card.append(el('div', { className: 'row-end' },
          el('button', { type: 'button', className: 'sm', text: '拒绝', onClick: () => submitInteraction(job.id, item.request_id, { decision: 'decline' }) }),
          el('button', { type: 'button', className: 'sm primary', text: '允许本次', onClick: () => submitInteraction(job.id, item.request_id, { decision: 'accept' }) })));
      } else if (inter.kind === 'question') {
        const inputs = new Map();
        for (const q of inter.questions || []) {
          const inp = el('input', { className: 'field', type: 'text', placeholder: '输入你的回答…', 'aria-label': q.question || q.header || '回答' });
          inputs.set(q.id, inp);
          card.append(el('label', { text: q.question || q.header || '请回答' }), inp);
          if (q.options?.length) card.append(el('div', { className: 'row-wrap' }, q.options.map((o) => el('button', { type: 'button', className: 'sm', text: o.label, onClick: () => { inp.value = o.label; } }))));
        }
        card.append(el('div', { className: 'row-end' },
          el('button', { type: 'button', className: 'sm', text: '停止并保留', onClick: () => submitInteraction(job.id, item.request_id, { decision: 'decline' }) }),
          el('button', { type: 'button', className: 'sm primary', text: '提交回答', onClick: () => {
            const answers = {}; inputs.forEach((inp, qid) => { answers[qid] = inp.value.trim(); });
            submitInteraction(job.id, item.request_id, { decision: 'accept', answers });
          } })));
      }
      interBox.append(card);
    }
  }

  function updateProgress(payload) {
    if (!activeJob || payload.job_id !== activeJob.id) return;
    const msg = [payload.message, payload.detail].filter(Boolean).join(' · ');
    if (payload.page_key) { if (msg) pageProgress.set(payload.page_key, msg); }
    else if (msg) progressLine = msg;
    renderJob(activeJob);
  }

  const syncButtons = () => {
    const hasText = Boolean(composerEl.value.trim()), hasMat = Boolean(matInput.value.trim());
    sendBtn.disabled = sending || !hasText;
    sbBtn.disabled = sending || (!workId && !hasText && !hasMat);
    saveMatBtn.disabled = sending || (!workId && !hasMat);
    uploadRefBtn.disabled = sending || (!workId && !refFile?.files?.length);
  };

  function render(detail) {
    const nextId = detail?.work?.id || null, switched = nextId !== workId;
    if (switched) { clearDraftTimer(); clearStream(); pendingUserText = ''; lastMsgCount = 0; pageProgress.clear(); progressLine = ''; activeJobId = null; if (refFile) refFile.value = ''; }
    workId = nextId;
    projectBadge.hidden = !detail?.project;
    if (detail?.project) projectBadge.textContent = `项目 · ${detail.project.name}`;

    const sDraft = detail?.work?.composer_draft ?? '';
    const draftChanged = switched || (!sending && sDraft !== lastSavedDraft);
    if (switched) { draftDirty = false; composerEl.value = sDraft; }
    else if (!sending && !draftDirty && document.activeElement !== composerEl && composerEl.value === lastSavedDraft) composerEl.value = sDraft;
    if (switched || !sending) lastSavedDraft = sDraft;
    if (draftChanged && !draftDirty) draftStatus.textContent = '';

    const sMat = detail?.work?.materials ?? '';
    const matChanged = switched || (!sending && sMat !== lastSavedMaterials);
    if (switched) { matDirty = false; matInput.value = sMat; }
    else if (!sending && !matDirty && document.activeElement !== matInput && matInput.value === lastSavedMaterials) matInput.value = sMat;
    if (switched || !sending) lastSavedMaterials = sMat;
    if (matChanged && !matDirty) matStatus.textContent = '';

    renderRefGrid(refsList, detail?.references || [], '暂无本篇参考图', async (ref) => {
      try { await api('DELETE', `/api/works/${encodeURIComponent(workId)}/references/${encodeURIComponent(ref.id)}`); await cb.onRefreshWork(); }
      catch (err) { cb.onNotify(err.message, 'error'); }
    }, cb.onOpenLightbox);
    renderJob(detail?.active_job || null);
    renderInteractions(detail?.active_job, detail?.pending_interactions || []);
    const msgs = detail?.messages || [];
    if (!pendingUserText) lastMsgCount = msgs.length;
    renderMessages(msgs); syncButtons();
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

  async function handleDiscuss() {
    const text = composerEl.value.trim(), hadWork = Boolean(workId);
    if (sending || !text) return;
    clearDraftTimer(); sending = true; clearStream(); syncButtons();
    let optimisticShown = false;
    try {
      const targetId = await ensureWorkReady();
      await flushMaterialsIfNeeded(hadWork, targetId);
      draftDirty = false; pendingUserText = text; optimisticShown = true;
      messagesEl.querySelector('.empty-state')?.remove();
      messagesEl.append(userBubble(text));
      messagesEl.scrollTop = messagesEl.scrollHeight;
      composerEl.value = ''; draftStatus.textContent = '';
      if (hadWork) { await api('PUT', `/api/works/${encodeURIComponent(targetId)}/draft`, { text: '' }); lastSavedDraft = ''; }
      await api('POST', `/api/works/${encodeURIComponent(targetId)}/messages`, { text });
      pendingUserText = ''; clearStream();
      await cb.onRefreshWork(); await cb.onRefreshLibrary();
    } catch (err) {
      pendingUserText = '';
      if (optimisticShown) composerEl.value = text;
      if (composerEl.value) draftDirty = true;
      clearStream(); cb.onNotify(`${err.message}（输入已保留）`, 'error');
      if (workId) await cb.onRefreshWork();
    } finally { sending = false; syncButtons(); }
  }

  async function handleGenerateStoryboard() {
    const instruction = composerEl.value.trim(), hadWork = Boolean(workId);
    if (sending || (!hadWork && !instruction && !matInput.value.trim())) return;
    clearDraftTimer(); sending = true; syncButtons();
    try {
      const targetId = await ensureWorkReady();
      await flushMaterialsIfNeeded(hadWork, targetId);
      cb.onNotify('正在根据讨论内容整理分镜与文案…', 'info');
      await api('POST', `/api/works/${encodeURIComponent(targetId)}/storyboard/generate`, { instruction });
      if (instruction) { composerEl.value = ''; draftDirty = false; draftStatus.textContent = ''; if (hadWork) await api('PUT', `/api/works/${encodeURIComponent(targetId)}/draft`, { text: '' }); lastSavedDraft = ''; }
      cb.onNotify('分镜与文案已生成，请在右侧核对或微调。', 'good');
      await cb.onStoryboardReady();
    } catch (err) {
      if (composerEl.value) draftDirty = true;
      cb.onNotify(err.message, 'error');
      if (!hadWork && workId) await cb.onRefreshWork();
    } finally { sending = false; syncButtons(); }
  }

  sendBtn.addEventListener('click', handleDiscuss);
  sbBtn.addEventListener('click', handleGenerateStoryboard);
  saveMatBtn.addEventListener('click', async () => {
    const text = matInput.value, hadWork = Boolean(workId);
    if (sending || (!hadWork && !text.trim())) return;
    sending = true; syncButtons();
    try {
      await persistMaterials(await ensureWorkReady(), text);
      if (!hadWork) await cb.onRefreshWork();
    } catch (err) {
      if (matInput.value !== lastSavedMaterials) matDirty = true;
      cb.onNotify(err.message, 'error');
      if (!hadWork && workId) await cb.onRefreshWork();
    } finally { sending = false; syncButtons(); }
  });
  uploadRefBtn.addEventListener('click', async () => {
    const file = refFile?.files?.[0], hadWork = Boolean(workId);
    if (sending || !file) return;
    sending = true; syncButtons();
    try {
      const dataUrl = await readFileAsBase64(file), targetId = await ensureWorkReady();
      await api('POST', `/api/works/${encodeURIComponent(targetId)}/references`, {
        name: file.name.replace(/\.[^.]+$/, '') || '本篇参考图', use_mode: $('workRefMode').value, data_base64: dataUrl,
      });
      refFile.value = ''; await cb.onRefreshWork();
    } catch (err) {
      cb.onNotify(err.message, 'error');
      if (!hadWork && workId) await cb.onRefreshWork();
    } finally { sending = false; syncButtons(); }
  });

  syncButtons();
  return { render, appendDelta, clearStream, updateProgress, flushDraft: saveDraftNow, focusComposer: () => composerEl.focus() };
}
