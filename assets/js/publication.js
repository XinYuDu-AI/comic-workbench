import { api, clear, el } from './api.js';

const PARTS = [
  { part: 'titles', selKey: 'title_id', label: '标题', placeholder: '输入新标题候选…', multiline: false },
  { part: 'bodies', selKey: 'body_id', label: '正文', placeholder: '输入新正文候选…', multiline: true, hasAngle: true },
  { part: 'hashtags', selKey: 'hashtag_id', label: 'Hashtag', placeholder: '例如：#知识漫画 #工程原理', multiline: false },
];
const EFFORTS = new Set(['low', 'medium', 'high', 'xhigh']);
const normEffort = (v) => (EFFORTS.has(v) ? v : 'high');
const hasCls = (n, cls) => String(n?.className || '').split(/\s+/).includes(cls);
const findDesc = (node, pred) => {
  for (const c of node?.childNodes || []) if (c?.nodeType === 1) { if (pred(c)) return c; const hit = findDesc(c, pred); if (hit) return hit; }
  return null;
};

export function createPublication(cb) {
  const root = document.getElementById('panePublication');
  let workId = null, pub = null, hasStoryboard = false;
  let reqDraft = '', serverReq = '', genState = null, genTimer = null;
  const busyWorks = new Set(), extGenWorks = new Set(), savingPartByWork = new Map();
  const manualDrafts = { titles: '', bodies: '', hashtags: '', angle: '' };
  const isBusy = () => Boolean(workId && (busyWorks.has(workId) || genState?.workId === workId || extGenWorks.has(workId)));

  function currentCfgLabel() {
    const s = cb.getModelConfig?.();
    if (!s || typeof s !== 'object') return '';
    const m = typeof cb.formatModel === 'function' ? cb.formatModel(s.model) : (String(s.model || '').trim() || '默认模型');
    return `${m} · ${normEffort(s.reasoning_effort)}`;
  }

  function stopGen() {
    if (genTimer) { clearInterval(genTimer); genTimer = null; }
    genState = null;
  }

  function startGen(targetWorkId, opts = {}) {
    stopGen();
    genState = {
      workId: targetWorkId,
      message: opts.message || '正在整合分镜与讨论脉络…',
      startedAt: opts.startedAt || Date.now(),
      cfg: currentCfgLabel(),
      stopping: Boolean(opts.stopping),
      restored: Boolean(opts.restored),
    };
    genTimer = setInterval(syncLiveBar, 1000);
    genTimer?.unref?.();
  }

  async function handleStopGen() {
    if (!workId || !genState || genState.stopping) return;
    const boundWorkId = workId;
    genState.stopping = true; syncLiveBar();
    try {
      await api('POST', `/api/works/${encodeURIComponent(boundWorkId)}/chat-ops/cancel`, { kind: 'publication' });
    } catch (err) {
      if (genState?.workId === boundWorkId) { genState.stopping = false; syncLiveBar(); }
      cb.onNotify(err.message, 'error');
    }
  }

  function beginExternalGenerate(targetWorkId) {
    if (!targetWorkId) return;
    extGenWorks.add(targetWorkId);
    if (targetWorkId === workId) { startGen(targetWorkId); drawUI(); }
  }

  function endExternalGenerate(targetWorkId) {
    if (!targetWorkId) return;
    extGenWorks.delete(targetWorkId);
    if (genState?.workId === targetWorkId) stopGen();
    if (workId === targetWorkId) drawUI();
  }

  function syncLiveBar() {
    if (!genState) return;
    const bar = findDesc(root, (n) => n.dataset?.pubLive === '1');
    if (!bar) return;
    const msgEl = findDesc(bar, (n) => hasCls(n, 'page-live-msg'));
    const secEl = findDesc(bar, (n) => hasCls(n, 'chat-activity-elapsed'));
    const stopBtn = findDesc(bar, (n) => n.dataset?.stopPubGen === '1');
    if (msgEl) msgEl.textContent = `正在生成发布文案：${genState.message}`;
    if (secEl) secEl.textContent = `已用 ${Math.max(0, Math.floor((Date.now() - genState.startedAt) / 1000))}s`;
    if (stopBtn) {
      stopBtn.disabled = Boolean(genState.stopping);
      stopBtn.textContent = genState.stopping ? '停止中…' : '停止';
    }
  }

  function renderGenLiveBar() {
    if (!genState || genState.workId !== workId) return null;
    const sec = Math.max(0, Math.floor((Date.now() - genState.startedAt) / 1000));
    return el('div', { className: 'page-live-bar', role: 'status', dataset: { pubLive: '1' } },
      el('div', { className: 'page-live-info' },
        el('span', { className: 'pulse-dot', 'aria-hidden': 'true' }),
        el('span', { className: 'page-live-msg', text: `正在生成发布文案：${genState.message}` }),
      ),
      el('div', { className: 'page-live-actions' },
        genState.cfg ? el('span', { className: 'pill job-config-pill', text: genState.cfg }) : null,
        el('span', { className: 'chat-activity-elapsed', text: `已用 ${sec}s` }),
        el('button', {
          type: 'button', className: 'sm danger', text: genState.stopping ? '停止中…' : '停止',
          disabled: Boolean(genState.stopping), dataset: { stopPubGen: '1' }, onClick: handleStopGen,
        }),
      ),
    );
  }

  function updateChatProgress(payload) {
    if (!genState || !payload || payload.kind !== 'publication') return;
    if (payload.work_id && payload.work_id !== (genState.workId || workId)) return;
    const msg = [payload.message, payload.detail].filter(Boolean).join(' · ');
    if (msg) { genState.message = msg; syncLiveBar(); }
  }

  async function run(fn, msg = '', part = '') {
    if (!workId || isBusy()) return;
    const boundWorkId = workId;
    busyWorks.add(boundWorkId);
    if (part) savingPartByWork.set(boundWorkId, part);
    drawUI();
    try {
      const res = await fn(boundWorkId);
      if (workId !== boundWorkId) return;
      pub = res;
      serverReq = pub?.requirements || '';
      if (msg) cb.onNotify(msg, 'good');
      await cb.onRefreshWork();
    } catch (err) { if (workId === boundWorkId) cb.onNotify(err.message, 'error'); }
    finally {
      busyWorks.delete(boundWorkId);
      savingPartByWork.delete(boundWorkId);
      if (workId === boundWorkId) drawUI();
    }
  }

  async function triggerGenerate() {
    if (!workId || !hasStoryboard || isBusy()) return;
    const boundWorkId = workId;
    busyWorks.add(boundWorkId);
    startGen(boundWorkId);
    cb.onPublicationBusyChange?.(boundWorkId, true);
    drawUI();
    try {
      const res = await api('POST', `/api/works/${encodeURIComponent(boundWorkId)}/publication/generate`, { requirements: reqDraft });
      if (workId !== boundWorkId) return;
      stopGen();
      if (res?.stopped) { cb.onNotify('已停止生成发布文案。', 'info'); return; }
      pub = res;
      const nextReq = pub?.requirements || '';
      if (reqDraft === serverReq) reqDraft = nextReq;
      serverReq = nextReq;
      cb.onNotify('发布文案候选已生成，请自由混搭选用。', 'good');
      await cb.onRefreshWork();
    } catch (err) {
      if (workId === boundWorkId) { stopGen(); cb.onNotify(err.message, 'error'); }
    } finally {
      busyWorks.delete(boundWorkId);
      cb.onPublicationBusyChange?.(boundWorkId, false);
      if (genState?.workId === boundWorkId) stopGen();
      if (workId === boundWorkId) drawUI();
    }
  }

  function buildCombined() {
    if (!pub) return '';
    const pick = (part, key) => (pub[part] || []).find((o) => o.id === pub.selected?.[key])?.text || '';
    return [pick('titles', 'title_id'), pick('bodies', 'body_id'), pick('hashtags', 'hashtag_id')].filter(Boolean).join('\n\n');
  }

  function findAnglePair(part, opt) {
    const angle = String(opt?.angle || '').trim();
    if (!angle || (part !== 'titles' && part !== 'bodies')) return null;
    const otherPart = part === 'titles' ? 'bodies' : 'titles';
    const matches = (pub?.[otherPart] || []).filter((o) => String(o?.angle || '').trim() === angle);
    if (!matches.length) return null;
    const paired = (opt.created_at && matches.find((o) => o.created_at === opt.created_at)) || matches[matches.length - 1];
    return part === 'titles' ? { title_id: opt.id, body_id: paired.id } : { title_id: paired.id, body_id: opt.id };
  }

  function renderSection(cfg) {
    const items = pub?.[cfg.part] || [];
    const selId = pub?.selected?.[cfg.selKey] || null;
    const locked = isBusy();
    const angleInput = cfg.hasAngle ? el('input', {
      type: 'text', className: 'field', placeholder: '切入角度（可选）', value: manualDrafts.angle,
      'aria-label': '正文切入角度',
      onInput: (e) => { manualDrafts.angle = e.target.value; },
    }) : null;
    const textInput = cfg.multiline
      ? el('textarea', {
          rows: 3, className: 'field', placeholder: cfg.placeholder, value: manualDrafts[cfg.part],
          'aria-label': `新增${cfg.label}候选`, dataset: { manualInput: cfg.part },
          onInput: (e) => { manualDrafts[cfg.part] = e.target.value; },
        })
      : el('input', {
          type: 'text', className: 'field', placeholder: cfg.placeholder, value: manualDrafts[cfg.part],
          'aria-label': `新增${cfg.label}候选`, dataset: { manualInput: cfg.part },
          onInput: (e) => { manualDrafts[cfg.part] = e.target.value; },
        });

    const sec = el('section', { className: 'card', dataset: { pubPart: cfg.part } },
      el('div', { className: 'card-header' },
        el('h3', { text: `${cfg.label}候选（${items.length}）` }),
        selId ? el('button', {
          type: 'button', className: 'sm quiet', text: '清空已选', disabled: locked,
          onClick: () => run((wid) => api('PUT', `/api/works/${encodeURIComponent(wid)}/publication/selection`, {
            selection: { [cfg.selKey]: null }, requirements: reqDraft,
          })),
        }) : null,
      ),
    );

    if (!items.length) {
      sec.append(el('p', { className: 'hint', text: `暂无${cfg.label}候选，可点击上方生成或手动新增。` }));
    } else {
      items.forEach((opt, idx) => {
        const selected = opt.id === selId;
        const pair = findAnglePair(cfg.part, opt);
        sec.append(el('div', { className: `pub-option${selected ? ' selected' : ''}` },
          el('div', { className: 'row-between' },
            el('div', { className: 'row-wrap' },
              el('span', { className: 'pill', text: `${cfg.label} #${idx + 1}` }),
              opt.angle ? el('span', { className: 'pill accent', text: opt.angle }) : null,
              selected ? el('span', { className: 'pill good', text: '已选用' }) : null,
            ),
            el('div', { className: 'row-wrap' },
              pair ? el('button', {
                type: 'button', className: 'sm', text: '选用同角度成套', disabled: locked,
                title: `同时选用同为「${opt.angle}」的标题与正文，保留当前标签，之后仍可自由混搭`,
                onClick: () => run((wid) => api('PUT', `/api/works/${encodeURIComponent(wid)}/publication/selection`, {
                  selection: pair, requirements: reqDraft,
                }), `已按「${opt.angle}」成套选用标题与正文，仍可随时单独替换。`),
              }) : null,
              el('button', {
                type: 'button', className: 'sm', text: '发到讨论区打磨',
                onClick: () => cb.onDiscussPublication?.({
                  mode: 'refine', part: cfg.part, option_id: opt.id,
                  label: `${cfg.label} #${idx + 1}`, angle: opt.angle || '', text: opt.text || '',
                }),
              }),
              el('button', {
                type: 'button', className: 'sm', text: '手动改写',
                onClick: () => {
                  manualDrafts[cfg.part] = opt.text || '';
                  if (cfg.hasAngle) manualDrafts.angle = opt.angle || '';
                  drawUI();
                  findDesc(root, (n) => n.dataset?.manualInput === cfg.part)?.focus?.();
                },
              }),
              el('button', {
                type: 'button', className: `sm${selected ? '' : ' primary'}`, disabled: locked,
                text: selected ? '取消选用' : '选用',
                'aria-label': `${selected ? '取消选用' : '选用'}${cfg.label}候选${idx + 1}`,
                onClick: () => run((wid) => api('PUT', `/api/works/${encodeURIComponent(wid)}/publication/selection`, {
                  selection: { [cfg.selKey]: selected ? null : opt.id }, requirements: reqDraft,
                })),
              }),
            ),
          ),
          el('div', { className: 'pub-option-text', text: opt.text }),
        ));
      });
    }

    sec.append(
      el('div', { className: 'panel-box' },
        el('label', { text: `手动新增${cfg.label}（保留全部历史候选）` }),
        angleInput,
        textInput,
        el('div', { className: 'row-end' }, el('button', {
          type: 'button', className: 'sm', text: savingPartByWork.get(workId) === cfg.part ? '保存中…' : '保存为新候选', disabled: locked,
          'aria-label': `保存${cfg.label}为新候选`,
          onClick: () => {
            const text = manualDrafts[cfg.part].trim();
            if (!text) return;
            return run(async (wid) => {
              const res = await api('POST', `/api/works/${encodeURIComponent(wid)}/publication/options`, {
                part: cfg.part, text, angle: cfg.hasAngle ? manualDrafts.angle.trim() : '', requirements: reqDraft,
              });
              if (workId === wid) { manualDrafts[cfg.part] = ''; if (cfg.hasAngle) manualDrafts.angle = ''; }
              return res;
            }, `已新增${cfg.label}候选。`, cfg.part);
          },
        })),
      ),
    );
    return sec;
  }

  function drawUI() {
    clear(root);
    if (!workId) { root.append(el('div', { className: 'card-empty', text: '请先选择一篇作品。' })); return; }

    if (pub?.stale) {
      root.append(el('div', { className: 'alert-banner', text: '分镜或采用画稿已发生变化，当前发布文案已过期，请核对或重新生成候选。' }));
    }

    const reqBox = el('textarea', {
      rows: 2, className: 'field', value: reqDraft, 'aria-label': '发布文案写作要求',
      placeholder: '例如：面向程序员公众号/小红书，语气克制，突出核心机制，结尾抛一个讨论问题…',
      onInput: (e) => { reqDraft = e.target.value; },
    });

    root.append(el('section', { className: 'card' },
      el('div', { className: 'card-header' },
        el('h3', { text: '发布文案生成与要求' }),
        el('div', { className: 'row-wrap' },
          el('button', {
            type: 'button', className: 'sm', text: '去讨论区聊方向', disabled: !workId,
            onClick: () => cb.onDiscussPublication?.({ mode: 'discuss' }),
          }),
          el('button', {
            type: 'button', className: 'sm primary', text: (genState?.workId === workId || extGenWorks.has(workId)) ? '生成中…' : '生成文案候选',
            disabled: isBusy() || !hasStoryboard,
            title: hasStoryboard ? '结合讨论记录与分镜生成标题、正文和标签候选' : '请先生成或保存分镜',
            onClick: triggerGenerate,
          }),
        ),
      ),
      renderGenLiveBar(),
      el('label', { text: '写作要求（可选）' }),
      reqBox,
      el('p', { className: 'hint pub-req-hint', text: '想写出更贴近你想法的文案？建议先在左侧聊定发布方向，或点下方候选的「发到讨论区打磨」共创，再整理落稿。' }),
    ));

    const combined = buildCombined();
    root.append(el('section', { className: 'card' },
      el('div', { className: 'card-header' },
        el('h3', { text: '已选组合预览' }),
        el('button', {
          type: 'button', className: 'sm', text: '复制组合文案', disabled: !combined,
          onClick: async () => {
            try {
              await navigator.clipboard.writeText(combined);
              cb.onNotify('组合发布文案已复制到剪贴板。', 'good');
            } catch { cb.onNotify('浏览器未授权剪贴板，请直接选中下方预览复制。', 'info'); }
          },
        }),
      ),
      combined ? el('div', { className: 'pub-preview', text: combined }) : el('p', { className: 'hint', text: '在下方分别选用标题、正文与标签，即可在此预览最终发布文案。' }),
    ));

    for (const cfg of PARTS) root.append(renderSection(cfg));
  }

  function render(detail) {
    const nextId = detail?.work?.id || null;
    const switched = nextId !== workId;
    if (switched) stopGen();
    workId = nextId;
    pub = detail?.publication || null;
    hasStoryboard = Boolean(detail?.storyboard);
    const nextServerReq = pub?.requirements || '';
    if (switched) {
      reqDraft = nextServerReq;
      manualDrafts.titles = ''; manualDrafts.bodies = ''; manualDrafts.hashtags = ''; manualDrafts.angle = '';
      if (workId && extGenWorks.has(workId)) startGen(workId);
    } else if (reqDraft === serverReq) {
      reqDraft = nextServerReq;
    }
    serverReq = nextServerReq;
    const ops = Array.isArray(detail?.active_chat_ops) ? detail.active_chat_ops : [];
    const pubOp = ops.find((o) => o?.kind === 'publication');
    if (pubOp && !busyWorks.has(workId) && !extGenWorks.has(workId)) {
      const startedMs = Date.parse(pubOp.started_at || '') || Date.now();
      if (!genState || genState.workId !== workId || !genState.restored) {
        startGen(workId, { message: pubOp.message || '正在整合分镜与讨论脉络…', startedAt: startedMs, stopping: Boolean(pubOp.stopping), restored: true });
      } else {
        genState.stopping = Boolean(pubOp.stopping);
        if (pubOp.message) genState.message = pubOp.message;
      }
    } else if (!pubOp && genState?.restored) {
      stopGen();
    }
    drawUI();
  }

  return { render, updateChatProgress, triggerGenerate, getRequirementsDraft: (expectedWorkId) => (!expectedWorkId || expectedWorkId === workId ? reqDraft : undefined), beginExternalGenerate, endExternalGenerate };
}
