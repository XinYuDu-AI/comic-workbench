import { api, clear, el } from './api.js';

const PARTS = [
  { part: 'titles', selKey: 'title_id', label: '标题', placeholder: '输入新标题候选…', multiline: false },
  { part: 'bodies', selKey: 'body_id', label: '正文', placeholder: '输入新正文候选…', multiline: true, hasAngle: true },
  { part: 'hashtags', selKey: 'hashtag_id', label: 'Hashtag', placeholder: '例如：#知识漫画 #工程原理', multiline: false },
];

export function createPublication(cb) {
  const root = document.getElementById('panePublication');
  let workId = null, pub = null, hasStoryboard = false, busy = false;
  let reqDraft = '', serverReq = '';
  const manualDrafts = { titles: '', bodies: '', hashtags: '', angle: '' };

  async function run(fn, msg = '') {
    if (busy) return;
    busy = true; drawUI();
    try {
      pub = await fn();
      serverReq = pub?.requirements || '';
      if (msg) cb.onNotify(msg, 'good');
      await cb.onRefreshWork();
    } catch (err) { cb.onNotify(err.message, 'error'); }
    finally { busy = false; drawUI(); }
  }

  function buildCombined() {
    if (!pub) return '';
    const pick = (part, key) => (pub[part] || []).find((o) => o.id === pub.selected?.[key])?.text || '';
    return [pick('titles', 'title_id'), pick('bodies', 'body_id'), pick('hashtags', 'hashtag_id')].filter(Boolean).join('\n\n');
  }

  function renderSection(cfg) {
    const items = pub?.[cfg.part] || [];
    const selId = pub?.selected?.[cfg.selKey] || null;
    const angleInput = cfg.hasAngle ? el('input', {
      type: 'text', className: 'field', placeholder: '切入角度（可选）', value: manualDrafts.angle,
      'aria-label': '正文切入角度',
      onInput: (e) => { manualDrafts.angle = e.target.value; },
    }) : null;
    const textInput = cfg.multiline
      ? el('textarea', {
          rows: 3, className: 'field', placeholder: cfg.placeholder, value: manualDrafts[cfg.part],
          'aria-label': `新增${cfg.label}候选`,
          onInput: (e) => { manualDrafts[cfg.part] = e.target.value; },
        })
      : el('input', {
          type: 'text', className: 'field', placeholder: cfg.placeholder, value: manualDrafts[cfg.part],
          'aria-label': `新增${cfg.label}候选`,
          onInput: (e) => { manualDrafts[cfg.part] = e.target.value; },
        });

    const sec = el('section', { className: 'card', dataset: { pubPart: cfg.part } },
      el('div', { className: 'card-header' },
        el('h3', { text: `${cfg.label}候选（${items.length}）` }),
        selId ? el('button', {
          type: 'button', className: 'sm quiet', text: '清空已选', disabled: busy,
          onClick: () => run(() => api('PUT', `/api/works/${encodeURIComponent(workId)}/publication/selection`, {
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
        sec.append(el('div', { className: `pub-option${selected ? ' selected' : ''}` },
          el('div', { className: 'row-between' },
            el('div', { className: 'row-wrap' },
              el('span', { className: 'pill', text: `${cfg.label} #${idx + 1}` }),
              opt.angle ? el('span', { className: 'pill accent', text: opt.angle }) : null,
              selected ? el('span', { className: 'pill good', text: '已选用' }) : null,
            ),
            el('div', { className: 'row-wrap' },
              el('button', {
                type: 'button', className: 'sm', text: '基于此条修改',
                onClick: () => {
                  manualDrafts[cfg.part] = opt.text || '';
                  if (cfg.hasAngle) manualDrafts.angle = opt.angle || '';
                  drawUI();
                },
              }),
              el('button', {
                type: 'button', className: `sm${selected ? '' : ' primary'}`, disabled: busy,
                text: selected ? '取消选用' : '选用',
                'aria-label': `${selected ? '取消选用' : '选用'}${cfg.label}候选${idx + 1}`,
                onClick: () => run(() => api('PUT', `/api/works/${encodeURIComponent(workId)}/publication/selection`, {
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
          type: 'button', className: 'sm', text: '保存为新候选', disabled: busy,
          'aria-label': `保存${cfg.label}为新候选`,
          onClick: () => {
            const text = manualDrafts[cfg.part].trim();
            if (!text) return;
            run(async () => {
              const res = await api('POST', `/api/works/${encodeURIComponent(workId)}/publication/options`, {
                part: cfg.part, text, angle: cfg.hasAngle ? manualDrafts.angle.trim() : '', requirements: reqDraft,
              });
              manualDrafts[cfg.part] = '';
              if (cfg.hasAngle) manualDrafts.angle = '';
              return res;
            }, `已新增${cfg.label}候选。`);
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
        el('button', {
          type: 'button', className: 'sm primary', text: '生成文案候选', disabled: busy || !hasStoryboard,
          title: hasStoryboard ? '按当前分镜生成标题、正文和标签候选' : '请先生成或保存分镜',
          onClick: () => run(() => api('POST', `/api/works/${encodeURIComponent(workId)}/publication/generate`, { requirements: reqDraft }), '发布文案候选已生成，请自由混搭选用。'),
        }),
      ),
      el('label', { text: '写作要求（可选）' }),
      reqBox,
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
    workId = nextId;
    pub = detail?.publication || null;
    hasStoryboard = Boolean(detail?.storyboard);
    const nextServerReq = pub?.requirements || '';
    if (switched) {
      reqDraft = nextServerReq;
      manualDrafts.titles = ''; manualDrafts.bodies = ''; manualDrafts.hashtags = ''; manualDrafts.angle = '';
    } else if (reqDraft === serverReq) {
      reqDraft = nextServerReq;
    }
    serverReq = nextServerReq;
    drawUI();
  }

  return { render };
}
