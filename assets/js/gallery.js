import { api, clear, downloadFile, el, loadAuthImage, reqId } from './api.js';

const CHECK_BADGE = {
  pass: { text: '完全一致', cls: 'good' },
  differ: { text: '疑似差异', cls: 'warn' },
  uncertain: { text: '建议目视确认', cls: 'warn' },
  invalid: { text: '需重新核对', cls: 'danger' },
};
const REVIEW_DIM = { copy: '文案准确', meaning: '事实叙事', reference: '人物美术', composition: '画面可读', intent: '修订意图' };
const DIM_STATUS = { pass: '通过', change: '需改', uncertain: '待定' };
const STATIC_LOC = { title: '主标题', subtitle: '副标题', footer: '页脚', page_mark: '页码' };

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

const isSymbolOnly = (s) => {
  const t = String(s || '').trim();
  return t.length >= 1 && t.length <= 2 && !/[\p{L}\p{N}]/u.test(t);
};

function inferIssueKind(iss) {
  if (iss?.kind) return iss.kind;
  if (iss?.requirement && iss.requirement !== 'copy') return 'review';
  const id = String(iss?.id || ''), obs = String(iss?.observed || ''), exp = String(iss?.expected || '');
  if (id.startsWith('text-missing-')) return 'missing';
  if (id.startsWith('text-extra-')) return 'extra';
  if (id.startsWith('text-uncertain-match-')) return 'uncertain_match';
  if (id.startsWith('text-decorative-')) return 'decorative_symbol';
  if (id.startsWith('text-uncertain-')) return isSymbolOnly(obs) ? 'decorative_symbol' : 'uncertain_text';
  if (id.startsWith('text-speaker-')) return 'speaker';
  if (id.startsWith('text-status-')) return 'status';
  if (id.startsWith('text-order-')) return 'order';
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
  let workId = null, projectId = null, pages = [], hasActiveJob = false, busy = false, pendingRevise = null;
  const viewingByPage = new Map();
  const checkedIssues = new Map();
  const noteByPage = new Map();
  const deepByPage = new Map();
  const minorOpen = new Set();
  const pageErrors = new Map();

  function activeCand(page) {
    const cands = page.candidates || [];
    if (!cands.length) return null;
    const wanted = viewingByPage.get(page.page_key);
    if (wanted && cands.some((c) => c.id === wanted)) return cands.find((c) => c.id === wanted);
    const adopted = page.adopted_candidate_id && cands.find((c) => c.id === page.adopted_candidate_id);
    const chosen = adopted || cands[0];
    viewingByPage.set(page.page_key, chosen.id);
    return chosen;
  }

  function mergedIssues(cand) {
    const map = new Map();
    for (const src of [cand?.text_check, cand?.review]) {
      for (const iss of src?.issues || []) {
        if (iss?.id && !map.has(iss.id)) map.set(iss.id, iss);
      }
    }
    return [...map.values()];
  }

  async function runAction(fn, okMsg = '') {
    if (busy) return;
    busy = true; drawUI();
    try {
      const ok = await fn();
      if (okMsg && ok !== false) cb.onNotify(okMsg, 'good');
      await cb.onRefreshWork();
    } catch (err) { cb.onNotify(err.message, 'error'); }
    finally { busy = false; drawUI(); }
  }

  const jobRunning = (j) => !j?.status || j.status === 'running' || j.status === 'queued';
  const redrawPage = (pk, msg) => runAction(async () => {
    pageErrors.delete(pk);
    return jobRunning(await api('POST', `/api/works/${encodeURIComponent(workId)}/pages/${encodeURIComponent(pk)}/redraw`, { request_id: reqId() })) && !pageErrors.has(pk);
  }, msg);
  function submitRevise(pk, cand, validIds, selSet) {
    return runAction(async () => {
      const selectedIds = [...selSet].filter((id) => validIds.has(id));
      pageErrors.delete(pk);
      pendingRevise = { jobId: '', pageKey: pk, candidateId: cand.id };
      try {
        const job = await api('POST', `/api/works/${encodeURIComponent(workId)}/pages/${encodeURIComponent(pk)}/revise`, {
          candidate_id: cand.id, selected_issue_ids: selectedIds, note: (noteByPage.get(pk) || '').trim(), request_id: reqId(),
        });
        if (!pendingRevise || pageErrors.has(pk) || !jobRunning(job)) { pendingRevise = null; return false; }
        pendingRevise.jobId = job?.id || '';
      } catch (err) { pendingRevise = null; throw err; }
    }, `已发起页面 ${pk} 的定向修订。`);
  }

  function retryRevise(pk, expectedWorkId = null) {
    if (!workId || (expectedWorkId && expectedWorkId !== workId) || busy || hasActiveJob) return Promise.resolve();
    const page = pages.find((p) => p.page_key === pk);
    const errCandId = pageErrors.get(pk)?.candidateId || '';
    const cand = (errCandId && (page?.candidates || []).find((c) => c.id === errCandId)) || (page ? activeCand(page) : null);
    if (!cand) return Promise.resolve();
    viewingByPage.set(pk, cand.id);
    const validIds = new Set(mergedIssues(cand).map((i) => i.id));
    const selSet = checkedIssues.get(cand.id) || new Set();
    for (const id of [...selSet]) if (!validIds.has(id)) selSet.delete(id);
    return submitRevise(pk, cand, validIds, selSet);
  }

  function renderPageError(pk) {
    const err = pageErrors.get(pk);
    if (!err) return null;
    const boundWorkId = workId;
    const text = err.canRetryRevise && !err.message.includes('已保留') ? `${err.message} 你填写的修改意见和勾选已保留。` : err.message;
    return el('div', { className: 'page-error-box', role: 'alert' },
      el('div', { className: 'notice-row' },
        el('span', { className: 'notice-msg', text }),
        el('div', { className: 'notice-actions' },
          err.canRetryRevise ? el('button', { type: 'button', className: 'sm primary', text: '重试本次修订', disabled: busy || hasActiveJob, onClick: () => retryRevise(pk, boundWorkId) }) : null,
          el('button', { type: 'button', className: 'sm quiet', text: '关闭', 'aria-label': '关闭错误提示', onClick: () => { pageErrors.delete(pk); drawUI(); } }),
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
        title: c.evidence || '',
        text: `${REVIEW_DIM[c.requirement] || c.requirement}：${DIM_STATUS[c.status] || c.status}`,
      }))) : null,
    );
  }

  function renderPageCard(page) {
    const pk = page.page_key;
    const cands = page.candidates || [];
    const cand = activeCand(page);
    const tc = cand?.text_check || null;
    const badge = tc ? (CHECK_BADGE[tc.decision] || { text: '建议目视确认', cls: 'warn' }) : { text: '未检查', cls: '' };
    const issues = cand ? mergedIssues(cand) : [];
    const validIds = new Set(issues.map((i) => i.id));
    const selSet = checkedIssues.get(cand?.id) || new Set();
    for (const id of [...selSet]) if (!validIds.has(id)) selSet.delete(id);
    if (cand && !checkedIssues.has(cand.id)) checkedIssues.set(cand.id, selSet);

    const card = el('article', { className: 'card', dataset: { pageKey: pk } },
      el('div', { className: 'card-header' },
        el('div', { className: 'row-wrap' },
          el('strong', { text: `${page.display_mark || pk} · ${pk}` }),
          el('span', { className: 'pill', text: page.role === 'appendix' ? '总结附页' : '正文' }),
          el('span', { className: 'pill', text: `已绘 ${page.image_attempts || 0} 次` }),
          page.stale ? el('span', { className: 'pill warn', text: '分镜已改，画稿过期' }) : null,
        ),
        el('span', { className: `pill ${badge.cls}`, text: badge.text }),
      ),
    );

    if (page.has_uncertain) {
      card.append(el('div', { className: 'alert-banner', text: '该页存在未确认的绘图调用，自动批绘会跳过此页；如需重新绘制请点击「重画此页」。' }));
    }

    if (!cand) {
      const errBox = renderPageError(pk);
      card.append(
        el('div', { className: 'card-empty', text: '该页尚未绘制画稿。' }),
        ...(errBox ? [errBox] : []),
        el('div', { className: 'revise-bar' }, el('button', {
          type: 'button', className: 'sm primary', text: '重画此页', disabled: busy || hasActiveJob,
          onClick: () => redrawPage(pk, `已发起页面 ${pk} 绘制。`),
        })),
      );
      return card;
    }

    if (cands.length > 1) {
      card.append(el('div', { className: 'cand-strip' },
        el('span', { className: 'hint', text: '候选版本：' }),
        ...cands.map((c, idx) => {
          const isAdopted = c.id === page.adopted_candidate_id;
          const verNum = cands.length - idx;
          return el('button', {
            type: 'button',
            className: `cand-chip${c.id === cand.id ? ' selected' : ''}`,
            text: isAdopted ? `版本 ${verNum}（已采用）` : `版本 ${verNum}`,
            onClick: () => { viewingByPage.set(pk, c.id); drawUI(); },
          });
        }),
      ));
    }

    const imgPath = `/api/works/${encodeURIComponent(workId)}/candidates/${encodeURIComponent(cand.id)}/image`;
    const img = el('img', {
      className: 'gallery-img',
      alt: `${pk} 画稿预览`,
      onClick: () => cb.onOpenLightbox(imgPath, `${page.display_mark || pk}（${pk}）`),
    });
    loadAuthImage(img, imgPath);
    card.append(el('div', { className: 'gallery-img-wrap' }, img));

    const isAdopted = cand.id === page.adopted_candidate_id;
    const deepChk = el('input', {
      type: 'checkbox', checked: Boolean(deepByPage.get(pk)),
      onChange: (e) => deepByPage.set(pk, e.target.checked),
    });

    card.append(el('div', { className: 'row-wrap' },
      el('button', {
        type: 'button', className: `sm${isAdopted ? '' : ' primary'}`, text: isAdopted ? '已采用' : '设为采用', disabled: busy || isAdopted,
        onClick: () => runAction(() => api('POST', `/api/works/${encodeURIComponent(workId)}/pages/${encodeURIComponent(pk)}/adopt`, { candidate_id: cand.id }), `已采用 ${pk} 的当前版本。`),
      }),
      el('button', {
        type: 'button', className: 'sm', text: '核对文字', disabled: busy || hasActiveJob,
        onClick: () => runAction(() => api('POST', `/api/works/${encodeURIComponent(workId)}/candidates/${encodeURIComponent(cand.id)}/check`, { deep_review: Boolean(deepByPage.get(pk)), request_id: reqId() }), `已开始核对 ${pk} 的画面文字。`),
      }),
      el('label', { className: 'check-row hint' }, deepChk, '5 维深度复核'),
      el('button', {
        type: 'button', className: 'sm', text: '重画此页', disabled: busy || hasActiveJob,
        onClick: () => redrawPage(pk, `已开始重画页面 ${pk}。`),
      }),
      el('button', {
        type: 'button', className: 'sm', text: '下载原图',
        onClick: () => downloadFile(imgPath, `${pk}.png`).catch((err) => cb.onNotify(err.message, 'error')),
      }),
      el('button', {
        type: 'button', className: 'sm', text: '加入参考图', disabled: busy || !page.adopted_candidate_id,
        title: page.adopted_candidate_id ? '将本页已采用画稿加入参考图' : '请先设为采用再加入参考图',
        onClick: () => runAction(() => {
          const target = projectId ? `/api/projects/${encodeURIComponent(projectId)}/references` : `/api/works/${encodeURIComponent(workId)}/references`;
          return api('POST', target, { adopt: true, source_work_id: workId, source_page_key: pk, use_mode: 'appearance' });
        }, projectId ? '已加入所属项目的共享参考图。' : '已加入本篇参考图。'),
      }),
    ));

    if (tc?.summary) card.append(el('p', { className: 'hint', text: `盲读比对：${tc.summary}` }));

    if (issues.length) {
      const renderRow = (iss, info) => {
        const chk = el('input', {
          type: 'checkbox', checked: selSet.has(iss.id),
          onChange: (e) => (e.target.checked ? selSet.add(iss.id) : selSet.delete(iss.id)),
        });
        return el('label', { className: 'issue-item' },
          chk,
          el('span', { className: `pill issue-tag${info.tagCls ? ` ${info.tagCls}` : ''}`, text: info.tag }),
          el('span', { className: 'issue-text', text: info.text }),
        );
      };
      const items = issues.map((iss) => ({ iss, info: formatIssue(iss) }));
      const major = items.filter((x) => x.info.severity !== 'minor');
      const minor = items.filter((x) => x.info.severity === 'minor');
      if (major.length) card.append(el('div', { className: 'issue-list' }, major.map(({ iss, info }) => renderRow(iss, info))));
      if (minor.length) {
        card.append(el('details', {
          className: 'minor-issues', open: minorOpen.has(cand.id),
          onToggle: (e) => (e.target.open ? minorOpen.add(cand.id) : minorOpen.delete(cand.id)),
        },
          el('summary', { text: `轻微提示（${minor.length} 项，可展开目视确认或勾选修订）` }),
          el('div', { className: 'issue-list' }, minor.map(({ iss, info }) => renderRow(iss, info))),
        ));
      }
    }

    const revBox = renderReviewBox(cand.review);
    if (revBox) card.append(revBox);

    const errBox = renderPageError(pk);
    if (errBox) card.append(errBox);

    const noteInput = el('input', {
      type: 'text', placeholder: '补充修订说明（可单独填写或配合勾选问题）', value: noteByPage.get(pk) || '',
      'aria-label': `${pk} 补充修订说明`,
      onInput: (e) => noteByPage.set(pk, e.target.value),
    });
    card.append(el('div', { className: 'revise-bar' },
      noteInput,
      el('button', {
        type: 'button', className: 'sm primary', text: '按勾选问题修此页', disabled: busy || hasActiveJob,
        onClick: () => submitRevise(pk, cand, validIds, selSet),
      }),
    ));
    return card;
  }

  function onJobFinished(data) {
    if (!workId || (data?.work_id && data.work_id !== workId)) return { pageKey: '' };
    const job = data?.job;
    const keys = Array.isArray(job?.snapshot?.page_keys) ? job.snapshot.page_keys : [];
    const pk = pendingRevise?.pageKey || keys[0] || '';
    hasActiveJob = false;
    if (job?.status === 'completed') {
      if (job.kind === 'revise' && pk) noteByPage.delete(pk);
      if (pendingRevise && (!pendingRevise.jobId || pendingRevise.jobId === job.id || pendingRevise.pageKey === pk)) {
        noteByPage.delete(pendingRevise.pageKey); pendingRevise = null;
      }
      if (pk) pageErrors.delete(pk);
      for (const k of keys) pageErrors.delete(k);
      drawUI();
    } else if (job?.status === 'failed' || job?.status === 'cancelled') {
      if (pk && job.status === 'failed') {
        pageErrors.set(pk, {
          message: job.error || '本页修订未能完成，你填写的修改意见和勾选已保留。',
          detail: data?.error_detail || '',
          canRetryRevise: job.kind === 'revise',
          candidateId: job.snapshot?.source_candidate_id || pendingRevise?.candidateId || '',
        });
      }
      pendingRevise = null;
      drawUI();
    }
    return { pageKey: pk };
  }

  function drawUI() {
    clear(root);
    if (!workId) { root.append(el('div', { className: 'card-empty', text: '请先选择一篇作品。' })); return; }
    if (!pages.length) {
      root.append(el('div', { className: 'card-empty', text: '还没有画稿页面。请先在「分镜与文案」保存分镜并点击「开始绘制」。' }));
      return;
    }
    for (const p of pages) root.append(renderPageCard(p));
  }

  function render(detail) {
    const nextId = detail?.work?.id || null;
    if (nextId !== workId) {
      viewingByPage.clear(); checkedIssues.clear(); noteByPage.clear(); deepByPage.clear(); minorOpen.clear();
      pageErrors.clear(); pendingRevise = null;
    }
    workId = nextId;
    projectId = detail?.work?.project_id || null;
    pages = detail?.pages || [];
    hasActiveJob = Boolean(detail?.active_job);
    drawUI();
  }

  return { render, onJobFinished, retryRevise };
}
