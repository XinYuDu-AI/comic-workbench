import { api, clear, el, readFileAsBase64, renderRefGrid } from './api.js';
import { renderMarkdownInto } from './markdown.js';

const $ = (id) => document.getElementById(id);
const KIND_LABELS = { draw: '正在绘制整页漫画', revise: '正在定向修订页面', redraw: '正在重画该页', check: '正在核对文字与画面' };

export function createChat(cb) {
  const messagesEl = $('messages'), composerEl = $('composerInput'), projectBadge = $('composerProject');
  const draftStatus = $('draftStatus'), sendBtn = $('sendDiscussBtn'), sbBtn = $('generateStoryboardBtn');
  const matInput = $('materialsInput'), matStatus = $('materialsStatus'), saveMatBtn = $('saveMaterialsBtn');
  const refsList = $('workRefsList'), uploadRefBtn = $('uploadWorkRefBtn');
  const jobBanner = $('activeJobBanner'), interBox = $('interactionsBox');

  let workId = null, sending = false, streamText = '', streamNode = null, streamRaf = null, draftTimer = null;
  let lastSavedDraft = '', lastSavedMaterials = '', progressLine = '', activeJob = null;
  let draftDirty = false, matDirty = false;

  const cancelStreamFrame = () => {
    if (streamRaf === null) return;
    (typeof cancelAnimationFrame === 'function' ? cancelAnimationFrame : clearTimeout)(streamRaf);
    streamRaf = null;
  };
  const flushStreamRender = () => {
    streamRaf = null;
    if (!streamText) return;
    renderMarkdownInto(ensureStreamNode(), streamText);
    messagesEl.scrollTop = messagesEl.scrollHeight;
  };

  function ensureStreamNode() {
    if (!streamNode) {
      streamNode = el('div', { className: 'body md-body' });
      messagesEl.append(el('article', { className: 'message assistant streaming' },
        el('div', { className: 'author', text: '创作助手（正在回复…）' }), streamNode));
    }
    return streamNode;
  }

  function renderMessages(messages) {
    cancelStreamFrame();
    clear(messagesEl);
    streamNode = null;
    if (!workId) {
      messagesEl.append(el('div', { className: 'empty-state' },
        el('h2', { text: '开始你的下一篇知识漫画' }),
        el('p', { text: '在左侧点击「+ 新主题」或选择已有作品，讨论构思、整理可编辑分镜并逐页原生绘制。' })));
      return;
    }
    if (!messages.length && !streamText) {
      messagesEl.append(el('div', { className: 'empty-state' },
        el('h2', { text: '先聊聊这篇想讲清什么' }),
        el('p', { text: '可以粘贴参考材料、说明目标读者，或直接点击「生成分镜」进入分镜与文案确认。' })));
      return;
    }
    for (const m of messages) {
      const isUser = m.role === 'user';
      const body = isUser ? el('div', { className: 'body', text: m.content }) : el('div', { className: 'body md-body' });
      if (!isUser) renderMarkdownInto(body, m.content);
      messagesEl.append(el('article', { className: `message ${m.role}` },
        el('div', { className: 'author', text: isUser ? '你' : '创作助手' }), body));
    }
    if (streamText) renderMarkdownInto(ensureStreamNode(), streamText);
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function appendDelta(targetWorkId, delta) {
    if (targetWorkId !== workId || !delta) return;
    messagesEl.querySelector('.empty-state')?.remove();
    streamText += delta;
    ensureStreamNode();
    if (streamRaf === null) streamRaf = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(flushStreamRender) : setTimeout(flushStreamRender, 16);
  }

  function clearStream() { cancelStreamFrame(); streamText = ''; streamNode = null; }

  function renderJob(job) {
    activeJob = job || null;
    clear(jobBanner);
    if (!activeJob) { jobBanner.hidden = true; progressLine = ''; return; }
    jobBanner.hidden = false;
    jobBanner.className = 'job-banner';
    const label = KIND_LABELS[activeJob.kind] || '正在处理任务';
    jobBanner.append(
      el('div', { className: 'job-banner-info' },
        el('span', { className: 'pulse-dot', 'aria-hidden': 'true' }),
        el('span', { text: progressLine ? `${label}：${progressLine}` : `${label}…` })),
      el('button', {
        type: 'button', className: 'sm danger', text: '停止',
        onClick: async () => {
          try { await api('POST', `/api/jobs/${encodeURIComponent(activeJob.id)}/cancel`, {}); }
          catch (err) { cb.onNotify(err.message, 'error'); }
        },
      }),
    );
  }

  async function submitInteraction(jobId, requestId, answer) {
    try {
      await api('POST', `/api/jobs/${encodeURIComponent(jobId)}/respond`, { request_id: requestId, answer });
      await cb.onRefreshWork();
    } catch (err) { cb.onNotify(err.message, 'error'); }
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
          if (q.options?.length) {
            card.append(el('div', { className: 'row-wrap' }, q.options.map((o) => el('button', { type: 'button', className: 'sm', text: o.label, onClick: () => { inp.value = o.label; } }))));
          }
        }
        card.append(el('div', { className: 'row-end' },
          el('button', { type: 'button', className: 'sm', text: '停止并保留', onClick: () => submitInteraction(job.id, item.request_id, { decision: 'decline' }) }),
          el('button', {
            type: 'button', className: 'sm primary', text: '提交回答',
            onClick: () => {
              const answers = {};
              inputs.forEach((inp, qid) => { answers[qid] = inp.value.trim(); });
              submitInteraction(job.id, item.request_id, { decision: 'accept', answers });
            },
          })));
      }
      interBox.append(card);
    }
  }

  function updateProgress(payload) {
    if (!activeJob || payload.job_id !== activeJob.id) return;
    progressLine = [payload.page_key, payload.message, payload.detail].filter(Boolean).join(' · ');
    renderJob(activeJob);
  }

  const syncButtons = () => {
    const off = !workId || sending;
    sendBtn.disabled = off; sbBtn.disabled = off;
    saveMatBtn.disabled = !workId; uploadRefBtn.disabled = !workId;
  };

  function render(detail) {
    const nextId = detail?.work?.id || null;
    const switched = nextId !== workId;
    if (switched && draftTimer) { clearTimeout(draftTimer); draftTimer = null; }
    workId = nextId;
    if (switched) clearStream();

    projectBadge.hidden = !detail?.project;
    if (detail?.project) projectBadge.textContent = `项目 · ${detail.project.name}`;

    const sDraft = detail?.work?.composer_draft ?? '';
    const draftChanged = switched || sDraft !== lastSavedDraft;
    if (switched) { draftDirty = false; composerEl.value = sDraft; }
    else if (!draftDirty && document.activeElement !== composerEl && composerEl.value === lastSavedDraft) composerEl.value = sDraft;
    lastSavedDraft = sDraft;
    if (draftChanged && !draftDirty) draftStatus.textContent = '';

    const sMat = detail?.work?.materials ?? '';
    const matChanged = switched || sMat !== lastSavedMaterials;
    if (switched) { matDirty = false; matInput.value = sMat; }
    else if (!matDirty && document.activeElement !== matInput && matInput.value === lastSavedMaterials) matInput.value = sMat;
    lastSavedMaterials = sMat;
    if (matChanged && !matDirty) matStatus.textContent = '';

    renderRefGrid(refsList, detail?.references || [], '暂无本篇参考图', async (ref) => {
      try { await api('DELETE', `/api/works/${encodeURIComponent(workId)}/references/${encodeURIComponent(ref.id)}`); await cb.onRefreshWork(); }
      catch (err) { cb.onNotify(err.message, 'error'); }
    }, cb.onOpenLightbox);
    renderJob(detail?.active_job || null);
    renderInteractions(detail?.active_job, detail?.pending_interactions || []);
    renderMessages(detail?.messages || []);
    syncButtons();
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

  composerEl.addEventListener('input', () => {
    if (!workId) return;
    draftDirty = true;
    draftStatus.textContent = '草稿待保存…';
    if (draftTimer) clearTimeout(draftTimer);
    draftTimer = setTimeout(saveDraftNow, 350);
  });
  matInput.addEventListener('input', () => { if (workId) { matDirty = true; matStatus.textContent = ''; } });
  composerEl.addEventListener('blur', () => { if (draftTimer) { clearTimeout(draftTimer); draftTimer = null; saveDraftNow(); } });
  composerEl.addEventListener('keydown', (e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && !sendBtn.disabled) { e.preventDefault(); handleDiscuss(); } });

  async function handleDiscuss() {
    if (!workId || sending) return;
    const text = composerEl.value.trim();
    if (!text) return;
    if (draftTimer) { clearTimeout(draftTimer); draftTimer = null; }
    sending = true; draftDirty = false; clearStream(); syncButtons();
    messagesEl.querySelector('.empty-state')?.remove();
    messagesEl.append(el('article', { className: 'message user' }, el('div', { className: 'author', text: '你' }), el('div', { className: 'body', text })));
    messagesEl.scrollTop = messagesEl.scrollHeight;
    composerEl.value = '';
    try {
      await api('PUT', `/api/works/${encodeURIComponent(workId)}/draft`, { text: '' });
      lastSavedDraft = '';
      await api('POST', `/api/works/${encodeURIComponent(workId)}/messages`, { text });
      clearStream();
      await cb.onRefreshWork();
      await cb.onRefreshLibrary();
    } catch (err) {
      composerEl.value = text; draftDirty = true; clearStream();
      cb.onNotify(`${err.message}（输入已保留）`, 'error');
      await cb.onRefreshWork();
    } finally { sending = false; syncButtons(); }
  }

  async function handleGenerateStoryboard() {
    if (!workId || sending) return;
    const instruction = composerEl.value.trim();
    sending = true; syncButtons();
    cb.onNotify('正在根据讨论内容整理分镜与文案…', 'info');
    try {
      await api('POST', `/api/works/${encodeURIComponent(workId)}/storyboard/generate`, { instruction });
      if (instruction) { composerEl.value = ''; draftDirty = false; await api('PUT', `/api/works/${encodeURIComponent(workId)}/draft`, { text: '' }); lastSavedDraft = ''; }
      cb.onNotify('分镜与文案已生成，请在右侧核对或微调。', 'good');
      await cb.onStoryboardReady();
    } catch (err) { cb.onNotify(err.message, 'error'); }
    finally { sending = false; syncButtons(); }
  }

  sendBtn.addEventListener('click', handleDiscuss);
  sbBtn.addEventListener('click', handleGenerateStoryboard);
  saveMatBtn.addEventListener('click', async () => {
    if (!workId) return;
    const targetId = workId, text = matInput.value;
    try {
      await api('PUT', `/api/works/${encodeURIComponent(targetId)}/materials`, { text });
      if (workId !== targetId) return;
      lastSavedMaterials = text;
      if (matInput.value === text) { matDirty = false; matStatus.textContent = '已保存'; }
    } catch (err) { cb.onNotify(err.message, 'error'); }
  });
  uploadRefBtn.addEventListener('click', async () => {
    const file = $('workRefFile').files?.[0];
    if (!workId || !file) return;
    try {
      await api('POST', `/api/works/${encodeURIComponent(workId)}/references`, {
        name: file.name.replace(/\.[^.]+$/, '') || '本篇参考图', use_mode: $('workRefMode').value, data_base64: await readFileAsBase64(file),
      });
      $('workRefFile').value = '';
      await cb.onRefreshWork();
    } catch (err) { cb.onNotify(err.message, 'error'); }
  });

  return { render, appendDelta, clearStream, updateProgress, flushDraft: saveDraftNow, focusComposer: () => composerEl.focus() };
}
