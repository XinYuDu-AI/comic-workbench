import { api, clear, connectEvents, downloadFile, el, initToken, loadAuthImage, revokeImageCache } from './api.js';
import { createChat } from './chat.js';
import { createGallery } from './gallery.js';
import { createPublication } from './publication.js';
import { createSettings } from './settings.js';
import { createSidebar } from './sidebar.js';
import { createStoryboard } from './storyboard.js';

const $ = (id) => document.getElementById(id);

const TABS = {
  storyboard: { btn: $('tabStoryboard'), pane: $('paneStoryboard') },
  gallery: { btn: $('tabGallery'), pane: $('paneGallery') },
  publication: { btn: $('tabPublication'), pane: $('panePublication') },
};

let library = { projects: [], standalone_works: [], trash_count: 0 };
let activeWorkId = null, workDetail = null, sse = null, isShutdown = false;
let noticeTimer = null, refreshWorkTimer = null, refreshLibTimer = null, libSeq = 0;
let appSettings = null, connModels = [], exportingZip = false;

function allWorks(lib) {
  return [...(lib.projects || []).flatMap((p) => p.works || []), ...(lib.standalone_works || [])];
}

function notify(msg, kind = 'info', opts = {}) {
  const bar = $('notice');
  if (noticeTimer) { clearTimeout(noticeTimer); noticeTimer = null; }
  clear(bar);
  if (!msg) { bar.hidden = true; return; }
  bar.className = `notice${kind === 'error' ? ' error' : (kind === 'good' ? ' good' : '')}`;
  const actions = [];
  if (opts?.action?.label && typeof opts.action.onClick === 'function') {
    actions.push(el('button', {
      type: 'button', className: 'sm primary', text: opts.action.label,
      onClick: () => { notify(''); opts.action.onClick(); },
    }));
  }
  actions.push(el('button', {
    type: 'button', className: 'sm quiet', text: '关闭', 'aria-label': '关闭提示',
    onClick: () => notify(''),
  }));
  bar.append(el('div', { className: 'notice-row' },
    el('span', { className: 'notice-msg', text: msg }),
    el('div', { className: 'notice-actions' }, actions),
  ));
  if (opts?.detail) {
    bar.append(el('details', { className: 'notice-detail' },
      el('summary', { text: '查看技术详情' }),
      el('pre', { text: String(opts.detail) }),
    ));
  }
  bar.hidden = false;
  if (kind !== 'error' && !opts?.detail && !opts?.action) {
    noticeTimer = setTimeout(() => { notify(''); }, 5000);
  }
}

function confirmModal(title, message, okLabel = '确认') {
  const dlg = $('confirmDialog');
  $('confirmTitle').textContent = title;
  $('confirmMessage').textContent = message;
  $('confirmOkBtn').textContent = okLabel;
  return new Promise((resolve) => {
    const finish = (val) => {
      $('confirmOkBtn').removeEventListener('click', onOk);
      $('confirmCancelBtn').removeEventListener('click', onCancel);
      dlg.removeEventListener('cancel', onCancel);
      if (dlg.open) dlg.close();
      resolve(val);
    };
    const onOk = () => finish(true);
    const onCancel = () => finish(false);
    $('confirmOkBtn').addEventListener('click', onOk);
    $('confirmCancelBtn').addEventListener('click', onCancel);
    dlg.addEventListener('cancel', onCancel);
    dlg.showModal();
  });
}

function openLightbox(imgPath, title) {
  const dlg = $('lightboxDialog');
  const img = $('lightboxImg');
  $('lightboxTitle').textContent = title || '画稿预览';
  img.removeAttribute('src');
  loadAuthImage(img, imgPath);
  dlg.showModal();
}

function setPane(pane) {
  $('layout').dataset.pane = pane;
  $('paneChat').setAttribute('aria-pressed', String(pane === 'chat'));
  $('paneStudio').setAttribute('aria-pressed', String(pane === 'studio'));
}

function switchTab(name, revealStudio = false) {
  for (const [k, pair] of Object.entries(TABS)) {
    const on = k === name;
    pair.btn.setAttribute('aria-selected', String(on));
    pair.pane.hidden = !on;
  }
  if (revealStudio && narrowMq.matches) setPane('studio');
}

const narrowMq = window.matchMedia('(max-width: 1099px)');
function syncShelfPlacement() {
  const sidebarEl = $('sidebar'), slot = $('shelfSlot'), drawer = $('shelfDrawer');
  if (narrowMq.matches) {
    if (sidebarEl.parentElement !== drawer) drawer.append(sidebarEl);
  } else {
    if (drawer.open) drawer.close();
    if (sidebarEl.parentElement !== slot) slot.append(sidebarEl);
  }
}
narrowMq.addEventListener('change', syncShelfPlacement);

function updateTopbar() {
  $('workTitle').textContent = workDetail?.work?.title || '漫画工作台';
  const hasAdopted = Boolean(workDetail?.pages?.some((p) => p.adopted_candidate_id));
  const zipBtn = $('downloadZip');
  zipBtn.disabled = exportingZip || !workDetail || !hasAdopted;
  zipBtn.textContent = exportingZip ? '导出中…' : '下载成品 ZIP';
}

const sidebar = createSidebar({
  onSelectWork: (id) => selectWork(id),
  onCreateWork: (pid) => createWork(pid),
  onDeleteWork: (id) => deleteWork(id),
  onDeleteProject: (pid) => deleteProject(pid),
  onRefreshLibrary: () => refreshLibrary(),
  onRefreshWork: () => refreshWork(),
  onConfirm: confirmModal,
  onOpenLightbox: openLightbox,
  getGlobalSettings: () => appSettings,
});

const chat = createChat({
  onNotify: notify,
  onConfirm: confirmModal,
  onEnsureWork: () => ensureWork(),
  onRefreshWork: () => refreshWork(),
  onRefreshLibrary: () => refreshLibrary(),
  onStoryboardReady: async () => { storyboard.resetDirty(); await refreshWork(); switchTab('storyboard', true); },
  onSwitchTab: (tab) => switchTab(tab, true),
  onStoryboardResetDirty: () => storyboard.resetDirty(),
  onOpenLightbox: openLightbox,
  onSettingsUpdated: (saved) => { syncModelConfig({ settings: saved }); refreshWork(); },
  getPublicationRequirements: (wid) => publication.getRequirementsDraft(wid),
  onPublicationStart: (wid) => { if (wid === activeWorkId) switchTab('publication', false); publication.beginExternalGenerate(wid); },
  onPublicationEnd: (wid) => publication.endExternalGenerate(wid),
});

const storyboard = createStoryboard({
  onNotify: notify,
  onConfirm: confirmModal,
  onRefreshWork: () => refreshWork(),
  onSwitchTab: (tab) => switchTab(tab, true),
  onDiscussSuggestion: (text) => { if (narrowMq.matches) setPane('chat'); chat.prefillSuggestion(text); },
});

const formatModelName = (id) => { const m = String(id || '').trim(); return m ? (connModels.find((x) => x?.id === m)?.name || m) : '默认模型'; };

const gallery = createGallery({
  onNotify: notify,
  onRefreshWork: () => refreshWork(),
  onOpenLightbox: openLightbox,
  onConfirm: confirmModal,
  onDiscussCandidate: (info) => { chat.attachCandidate(info); if (narrowMq.matches) setPane('chat'); chat.focusComposer(); },
  onOpenStoryboardPage: (pk) => { switchTab('storyboard', true); storyboard.focusPage?.(pk); },
  onDiscussSuggestion: (text) => { if (narrowMq.matches) setPane('chat'); chat.prefillSuggestion(text); },
  formatModel: formatModelName,
});

const publication = createPublication({
  onNotify: notify,
  onRefreshWork: () => refreshWork(),
  formatModel: formatModelName,
  getModelConfig: () => appSettings,
  onDiscussPublication: (ctx) => { if (narrowMq.matches) setPane('chat'); chat.startPublicationDiscussion(ctx); },
  onPublicationBusyChange: (wid, busy) => chat.setExternalPubBusy(wid, busy),
});

const settings = createSettings({
  onNotify: notify,
  onSettingsLoaded: (s) => syncModelConfig({ settings: s }),
  onConnectionLoaded: (conn) => { sidebar.renderConnection(conn); syncModelConfig({ models: conn?.models }); },
  onConnectionUpdated: () => refreshConnection(),
  onSettingsSaved: async (saved) => { if (saved) syncModelConfig({ settings: saved }); await refreshWork(); },
});

function syncModelConfig({ settings: s, models } = {}) {
  if (s && typeof s === 'object') appSettings = s;
  if (Array.isArray(models)) connModels = models;
  chat.renderModelConfig({ settings: appSettings, models: connModels });
}

function renderWorkViews() {
  updateTopbar();
  chat.render(workDetail);
  storyboard.render(workDetail);
  gallery.render(workDetail);
  publication.render(workDetail);
}

async function refreshConnection() {
  try {
    const conn = await api('GET', '/api/connection');
    sidebar.renderConnection(conn);
    syncModelConfig({ models: conn?.models });
  } catch (err) { sidebar.renderConnection({ ready: false, message: err.message }); }
}

async function refreshSettings() {
  try { syncModelConfig({ settings: await api('GET', '/api/settings') }); }
  catch { /* ignore transient settings load failure */ }
}

async function refreshLibrary() {
  if (isShutdown) return;
  const seq = ++libSeq;
  try {
    const nextLib = await api('GET', '/api/library');
    if (seq !== libSeq) return;
    library = nextLib;
    const works = allWorks(library);
    if (activeWorkId && !works.some((w) => w.id === activeWorkId)) {
      activeWorkId = works[0]?.id || null;
      workDetail = null;
      notify('');
    }
    sidebar.render(library, activeWorkId);
    if (activeWorkId && !workDetail) await refreshWork();
    else if (!activeWorkId) renderWorkViews();
  } catch (err) { if (seq === libSeq) notify(err.message, 'error'); }
}

async function refreshWork() {
  if (isShutdown) return;
  if (!activeWorkId) { workDetail = null; renderWorkViews(); return; }
  const targetId = activeWorkId;
  try {
    const detail = await api('GET', `/api/works/${encodeURIComponent(targetId)}`);
    if (targetId !== activeWorkId) return;
    workDetail = detail;
    renderWorkViews();
  } catch (err) {
    if (err.status === 404) { activeWorkId = null; workDetail = null; notify(''); await refreshLibrary(); }
    else notify(err.message, 'error');
  }
}

async function selectWork(id) {
  await chat.flushDraft();
  if (id !== activeWorkId) notify('');
  activeWorkId = id;
  try { if (id) sessionStorage.setItem('cw_active_work', id); else sessionStorage.removeItem('cw_active_work'); } catch { /* ignore */ }
  sidebar.render(library, activeWorkId);
  if ($('shelfDrawer').open) $('shelfDrawer').close();
  await refreshWork();
}

async function ensureWork() {
  if (activeWorkId) return activeWorkId;
  const created = await api('POST', '/api/works', { title: '未命名主题', project_id: null });
  libSeq += 1; activeWorkId = created.id; workDetail = null; notify('');
  try { sessionStorage.setItem('cw_active_work', created.id); } catch { /* ignore */ }
  if (!$('workTitle').textContent || $('workTitle').textContent === '漫画工作台') $('workTitle').textContent = created.title || '未命名主题';
  library = { ...library, standalone_works: [created, ...(library.standalone_works || []).filter((w) => w.id !== created.id)] };
  sidebar.render(library, activeWorkId); scheduleLibRefresh();
  return created.id;
}

async function createWork(projectId = null) {
  try {
    const created = await api('POST', '/api/works', { title: '未命名主题', project_id: projectId });
    await refreshLibrary();
    await selectWork(created.id);
    if (narrowMq.matches) setPane('chat');
    chat.focusComposer();
  } catch (err) { notify(err.message, 'error'); }
}

async function deleteWork(id) {
  const works = allWorks(library);
  const target = works.find((w) => w.id === id);
  const siblings = target?.project_id
    ? (library.projects.find((p) => p.id === target.project_id)?.works || []).filter((w) => w.id !== id)
    : works.filter((w) => w.id !== id);
  try {
    await api('DELETE', `/api/works/${encodeURIComponent(id)}`);
    if (activeWorkId === id) activeWorkId = siblings[0]?.id || works.find((w) => w.id !== id)?.id || null;
    workDetail = null;
    await refreshLibrary();
    if (activeWorkId) await selectWork(activeWorkId);
    else renderWorkViews();
    notify('已移入废纸篓，可随时恢复。', 'info');
  } catch (err) { notify(err.message, 'error'); }
}

async function deleteProject(pid) {
  try {
    await api('DELETE', `/api/projects/${encodeURIComponent(pid)}`);
    workDetail = null;
    await refreshLibrary();
    notify('项目及成员作品已移入废纸篓。', 'info');
  } catch (err) { notify(err.message, 'error'); }
}

function scheduleWorkRefresh() {
  if (refreshWorkTimer) return;
  refreshWorkTimer = setTimeout(() => { refreshWorkTimer = null; refreshWork(); }, 120);
}

function scheduleLibRefresh() {
  if (refreshLibTimer) return;
  refreshLibTimer = setTimeout(() => { refreshLibTimer = null; refreshLibrary(); }, 150);
}

function handleSseEvent({ event, data }) {
  if (isShutdown || !event) return;
  if (event === 'chat.delta') { chat.appendDelta(data?.work_id, data?.delta); return; }
  if (event === 'chat.progress') {
    const p = data || {};
    chat.updateChatProgress(p);
    storyboard.updateChatProgress(p);
    gallery.updateChatProgress(p);
    publication.updateChatProgress(p);
    return;
  }
  if (event === 'chat.op.started' || event === 'chat.op.finished') {
    if (!data?.work_id || data.work_id === activeWorkId) scheduleWorkRefresh();
    return;
  }
  if (event === 'chat.done') { chat.clearStream(); scheduleLibRefresh(); if (data?.work_id === activeWorkId) scheduleWorkRefresh(); return; }
  if (event === 'job.progress') {
    const p = data || {};
    chat.updateProgress(p);
    gallery.updateProgress(p);
    if (!p.work_id || p.work_id === activeWorkId) {
      if (p.phase === 'page_done' || p.phase === 'page_failed' || p.phase === 'skipped_uncertain') scheduleWorkRefresh();
      if (p.warning && p.message) notify(p.message, p.phase === 'page_failed' ? 'error' : 'info', p.phase === 'page_failed' ? { detail: p.error_detail || '' } : {});
    }
    return;
  }
  if (event === 'library.updated') { scheduleLibRefresh(); if (data?.work_id === activeWorkId || data?.owner_id === activeWorkId) scheduleWorkRefresh(); return; }
  if (event === 'sync.required') { scheduleLibRefresh(); scheduleWorkRefresh(); return; }
  if (event === 'job.finished') {
    if (activeWorkId && data?.work_id === activeWorkId) {
      const job = data?.job;
      const info = gallery.onJobFinished(data || {});
      const pk = info?.pageKey || job?.snapshot?.page_keys?.[0] || '';
      if (job?.status === 'failed') {
        const targetWorkId = data?.work_id || '';
        const action = pk && job.kind === 'revise'
          ? { label: '重试此页修订', onClick: () => gallery.retryRevise(pk, targetWorkId) }
          : (pk && job.kind === 'redraw' && job.snapshot?.note ? { label: '重试此页重画', onClick: () => gallery.retryRedraw(pk, targetWorkId) } : null);
        notify(job.error || '任务未能完成，已保存的候选已保留。', 'error', { detail: data?.error_detail || '', action });
      } else if (job?.status === 'cancelled') {
        notify(pk ? `页面 ${pk} 任务已停止，已保存的候选已保留。` : (job.error || '任务已停止，已保存的候选已保留。'), 'info');
      } else if (job?.error) {
        notify(job.error, 'info');
      }
      scheduleWorkRefresh();
    }
    return;
  }
  if (!data?.work_id || data.work_id === activeWorkId) scheduleWorkRefresh();
}

$('openShelf').addEventListener('click', () => { syncShelfPlacement(); $('shelfDrawer').showModal(); });
$('closeShelf').addEventListener('click', () => $('shelfDrawer').close());
$('paneChat').addEventListener('click', () => setPane('chat'));
$('paneStudio').addEventListener('click', () => setPane('studio'));
$('settingsBtn').addEventListener('click', () => settings.open());
$('lightboxCloseBtn').addEventListener('click', () => $('lightboxDialog').close());
$('lightboxDialog').addEventListener('click', (e) => { if (e.target === $('lightboxDialog')) $('lightboxDialog').close(); });
Object.entries(TABS).forEach(([k, pair]) => pair.btn.addEventListener('click', () => switchTab(k, false)));

$('downloadZip').addEventListener('click', async () => {
  if (exportingZip || !workDetail?.work?.id) return;
  const fp = workDetail.export_fingerprint ? `?fingerprint=${encodeURIComponent(workDetail.export_fingerprint)}` : '';
  exportingZip = true; updateTopbar();
  try {
    await downloadFile(`/api/works/${encodeURIComponent(workDetail.work.id)}/export${fp}`, `${workDetail.work.title || 'comic'}.zip`);
    notify('成品 ZIP 已开始下载。', 'good');
  } catch (err) {
    notify(err.message, 'error');
    if (err.message.includes('刷新')) await refreshWork();
  } finally {
    exportingZip = false; updateTopbar();
  }
});

$('quitBtn').addEventListener('click', async () => {
  if (!await confirmModal('退出漫画工作台？', '退出后将停止本机后台服务，已保存的作品和草稿不会丢失。', '退出工作台')) return;
  try {
    await chat.flushDraft();
    await api('POST', '/api/shutdown', {});
    isShutdown = true;
    sse?.close();
    revokeImageCache();
    clear(document.body);
    document.body.append(el('div', { className: 'shutdown-screen' },
      el('h1', { text: '工作台已关闭' }),
      el('p', { className: 'hint', text: '本机服务已安全停止，可以直接关闭此浏览器标签页。下次双击「漫画工作台」即可重新打开。' }),
    ));
  } catch (err) { notify(err.message, 'error'); }
});

async function boot() {
  initToken();
  syncShelfPlacement();
  sse = connectEvents(handleSseEvent, (status) => {
    if (status === 'reconnecting' && !isShutdown) notify('实时连接已断开，正在尝试重新连接…', 'info');
    else if (status === 'connected' && $('notice').textContent.includes('正在尝试重新连接')) notify('');
  });
  await Promise.all([refreshLibrary(), refreshConnection(), refreshSettings()]);
  const works = allWorks(library);
  let initialId = null;
  try { initialId = sessionStorage.getItem('cw_active_work'); } catch { /* ignore */ }
  if (!initialId || !works.some((w) => w.id === initialId)) initialId = works[0]?.id || null;
  if (initialId) await selectWork(initialId);
  else renderWorkViews();
}

boot();
