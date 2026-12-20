import { api, clear, el, readFileAsBase64, renderRefGrid } from './api.js';

const $ = (id) => document.getElementById(id);

export function createSidebar(cb) {
  const nav = $('libraryNav'), trashBtn = $('trashBtn'), connEl = $('connectionStatus'), menu = $('actionMenu');
  const projDlg = $('projectDialog'), workDlg = $('workDialog'), trashDlg = $('trashDialog');
  const openProjects = new Set();
  const RULE_SCOPE_OPTS = [
    ['storyboard_review', '分镜与复核（推荐，不占绘图字数）'],
    ['review', '仅视觉复核'],
    ['all', '全流程（含绘图硬约束，最多 3 条）'],
    ['storyboard_draw', '分镜与绘图硬约束'],
  ];
  let library = { projects: [], standalone_works: [], trash_count: 0 };
  let activeWorkId = null, editingProjectId = null, editingWork = null, menuAnchor = null;
  let projDisabledIds = new Set(), projRules = [];

  function closeMenu(restore = false) {
    if (menu.hidden) return;
    menu.hidden = true;
    clear(menu);
    if (menuAnchor) {
      menuAnchor.setAttribute('aria-expanded', 'false');
      if (restore) menuAnchor.focus();
      menuAnchor = null;
    }
  }

  function openMenu(anchor, items, pt = null) {
    closeMenu(false);
    menuAnchor = anchor;
    anchor?.setAttribute('aria-expanded', 'true');
    for (const it of items) {
      menu.append(el('button', {
        type: 'button', role: 'menuitem', className: it.danger ? 'danger' : '', text: it.label,
        onClick: () => { closeMenu(false); it.action(); },
      }));
    }
    menu.hidden = false;
    const r = pt ? { left: pt.x, bottom: pt.y } : anchor.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - (menu.offsetWidth || 160) - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min(r.bottom + 4, window.innerHeight - (menu.offsetHeight || 120) - 8))}px`;
    menu.firstElementChild?.focus();
  }

  document.addEventListener('click', (e) => { if (!menu.hidden && !menu.contains(e.target) && e.target !== menuAnchor) closeMenu(false); });
  menu.addEventListener('keydown', (e) => {
    const btns = [...menu.querySelectorAll('button')], idx = btns.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); closeMenu(true); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); btns[(idx + 1) % btns.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); btns[(idx - 1 + btns.length) % btns.length]?.focus(); }
    else if (e.key === 'Home') { e.preventDefault(); btns[0]?.focus(); }
    else if (e.key === 'End') { e.preventDefault(); btns[btns.length - 1]?.focus(); }
  });

  function workRow(work) {
    const more = el('button', {
      type: 'button', className: 'more-btn', 'aria-label': `${work.title}的更多操作`,
      'aria-haspopup': 'menu', 'aria-expanded': 'false', text: '⋯',
    });
    const show = (pt = null) => openMenu(more, [
      { label: '编辑 / 移动', action: () => openWorkDialog(work) },
      { label: '移到废纸篓', danger: true, action: () => confirmDeleteWork(work) },
    ], pt);
    more.addEventListener('click', (e) => { e.stopPropagation(); show(); });
    const btn = el('button', {
      type: 'button', className: 'work-btn', dataset: { workId: work.id },
      onClick: () => cb.onSelectWork(work.id),
      onContextmenu: (e) => { e.preventDefault(); show({ x: e.clientX, y: e.clientY }); },
      onKeydown: (e) => { if (e.shiftKey && e.key === 'F10') { e.preventDefault(); show(); } },
    }, el('span', { className: 'item-title', text: work.title || '未命名主题' }));
    return el('div', { className: `shelf-row${work.id === activeWorkId ? ' active' : ''}` }, btn, more);
  }

  function render(nextLib, nextWorkId) {
    library = nextLib || library;
    activeWorkId = nextWorkId ?? activeWorkId;
    clear(nav);
    if (library.projects.length) {
      nav.append(el('div', { className: 'shelf-section-label', text: '项目' }));
      for (const proj of library.projects) {
        if (proj.works.some((w) => w.id === activeWorkId)) openProjects.add(proj.id);
        const det = el('details', { className: 'project-group', open: openProjects.has(proj.id) });
        det.addEventListener('toggle', () => (det.open ? openProjects.add(proj.id) : openProjects.delete(proj.id)));
        const more = el('button', {
          type: 'button', className: 'more-btn', 'aria-label': `${proj.name}的更多操作`,
          'aria-haspopup': 'menu', 'aria-expanded': 'false', text: '⋯',
        });
        const show = (pt = null) => openMenu(more, [
          { label: '项目设置', action: () => openProjectDialog(proj) },
          { label: '新建作品', action: () => cb.onCreateWork(proj.id) },
          { label: '删除项目', danger: true, action: () => confirmDeleteProject(proj) },
        ], pt);
        more.addEventListener('click', (e) => { e.stopPropagation(); show(); });
        const summary = el('summary', {
          onContextmenu: (e) => { e.preventDefault(); show({ x: e.clientX, y: e.clientY }); },
        }, el('span', { className: 'item-title', text: proj.name }), more);
        const body = el('div', { className: 'project-body' },
          proj.description ? el('div', { className: 'project-desc', text: proj.description }) : null,
          ...proj.works.map(workRow),
          el('button', { type: 'button', className: 'quiet project-add-btn', text: '+ 新建作品', onClick: () => cb.onCreateWork(proj.id) }),
        );
        det.append(summary, body);
        nav.append(det);
      }
    }
    nav.append(el('div', { className: 'shelf-section-label', text: '独立主题' }));
    if (!library.standalone_works.length) {
      nav.append(el('p', { className: 'hint', text: library.projects.length ? '暂无独立主题' : '点击上方「+ 新主题」，或直接在右侧输入开始创作。' }));
    } else {
      library.standalone_works.forEach((w) => nav.append(workRow(w)));
    }
    const tc = Number(library.trash_count || 0);
    trashBtn.textContent = tc > 0 ? `废纸篓（${tc}）` : '废纸篓';
  }

  function refreshProjRefs(pid) {
    const proj = library.projects.find((p) => p.id === pid);
    renderRefGrid($('projectRefsList'), proj?.references || [], '暂无项目参考图', async (ref) => {
      try {
        await api('DELETE', `/api/projects/${encodeURIComponent(pid)}/references/${encodeURIComponent(ref.id)}`);
        await cb.onRefreshLibrary();
        refreshProjRefs(pid);
      } catch (err) { $('projectError').textContent = err.message; }
    }, cb.onOpenLightbox);
  }

  function renderProjectRulesBox() {
    const box = $('projectRulesBox');
    if (!box) return;
    clear(box);
    const globalRules = Array.isArray(cb.getGlobalSettings?.()?.craft_rules) ? cb.getGlobalSettings().craft_rules : [];
    const globalBox = el('div', { className: 'craft-rules-list' });
    if (globalRules.length) {
      box.append(el('label', { text: '继承的全局规则（取消勾选可仅在本系列关闭）' }));
      for (const gr of globalRules) {
        if (!gr?.id) continue;
        const chk = el('input', {
          type: 'checkbox', checked: gr.enabled !== false && !projDisabledIds.has(gr.id),
          disabled: gr.enabled === false, dataset: { projGlobalRule: gr.id },
          onChange: (e) => { if (e.target.checked) projDisabledIds.delete(gr.id); else projDisabledIds.add(gr.id); },
        });
        globalBox.append(el('label', { className: 'check-inline' }, chk, gr.enabled === false ? `${gr.title}（全局已关闭）` : gr.title));
      }
      box.append(globalBox);
    }
    box.append(el('div', { className: 'row-between' },
      el('label', { text: '本系列专属规则' }),
      el('button', {
        type: 'button', className: 'sm', text: '+ 新增系列规则', disabled: projRules.length >= 10,
        dataset: { projAddRule: '1' },
        onClick: () => {
          projRules.push({
            id: `prule_${Date.now().toString(36)}_${projRules.length}`,
            title: '', scope: 'storyboard_review', enabled: true, builtin: false, source: 'manual', content: '',
          });
          renderProjectRulesBox();
        },
      }),
    ));
    const listEl = el('div', { className: 'craft-rules-list' });
    if (!projRules.length) {
      listEl.append(el('p', { className: 'hint', text: '暂无本系列专属规则。' }));
    } else {
      projRules.forEach((rule, idx) => {
        const enableChk = el('input', {
          type: 'checkbox', checked: rule.enabled !== false,
          onChange: (e) => { projRules[idx].enabled = e.target.checked; },
        });
        const titleInp = el('input', {
          type: 'text', className: 'field', maxlength: 40, placeholder: '规则标题（不超过 40 字）',
          value: rule.title || '', onInput: (e) => { projRules[idx].title = e.target.value; },
        });
        const scopeSel = el('select', {
          className: 'field', onChange: (e) => { projRules[idx].scope = e.target.value; },
        }, ...RULE_SCOPE_OPTS.map(([v, text]) => el('option', { value: v, text })));
        scopeSel.value = RULE_SCOPE_OPTS.some(([v]) => v === rule.scope) ? rule.scope : 'storyboard_review';
        const contentInp = el('textarea', {
          rows: 3, className: 'field', maxlength: 400, placeholder: '填写本系列专属规则内容…',
          value: rule.content || '', onInput: (e) => { projRules[idx].content = e.target.value; },
        });
        listEl.append(el('div', { className: 'craft-rule-item' },
          el('div', { className: 'craft-rule-head' },
            el('label', { className: 'check-inline' }, enableChk, '启用'),
            el('button', { type: 'button', className: 'sm quiet danger', text: '删除', onClick: () => { projRules.splice(idx, 1); renderProjectRulesBox(); } }),
          ),
          el('div', { className: 'craft-rule-meta' }, titleInp, scopeSel),
          contentInp,
        ));
      });
    }
    box.append(listEl);
  }

  function openProjectDialog(proj = null) {
    editingProjectId = proj ? proj.id : null;
    $('projectDialogTitle').textContent = proj ? '项目设置' : '新建项目';
    $('projectError').textContent = '';
    $('projectNameInput').value = proj?.name || '';
    $('projectDescInput').value = proj?.description || '';
    const s = proj?.settings || {}, c = s.publication_counts || {};
    $('projectCharsInput').value = s.characters || '';
    $('projectPaletteInput').value = s.palette || '';
    $('projectTextStyleInput').value = s.text_style || '';
    $('projectAppendixInput').checked = Boolean(s.default_appendix);
    if ($('projectTitleDisplay')) $('projectTitleDisplay').value = s.default_title_display || '';
    if ($('projectSubtitleDisplay')) $('projectSubtitleDisplay').value = s.default_subtitle_display || '';
    $('projectTitlesCount').value = String(c.titles ?? 3);
    $('projectBodiesCount').value = String(c.bodies ?? 3);
    $('projectTagsCount').value = String(c.hashtags ?? 3);
    projDisabledIds = new Set(Array.isArray(s.disabled_rule_ids) ? s.disabled_rule_ids : []);
    projRules = Array.isArray(s.craft_rules) ? s.craft_rules.map((r) => ({ ...r })) : [];
    renderProjectRulesBox();
    $('projectRefsFieldset').hidden = !proj;
    if (proj) refreshProjRefs(proj.id);
    projDlg.showModal();
  }

  function openWorkDialog(work) {
    editingWork = work;
    $('workError').textContent = '';
    $('workTitleInput').value = work.title || '';
    const sel = $('workProjectSelect');
    clear(sel);
    sel.append(el('option', { value: '', text: '独立主题（不归属项目）' }), ...library.projects.map((p) => el('option', { value: p.id, text: p.name })));
    sel.value = work.project_id || '';
    workDlg.showModal();
  }

  async function confirmDeleteWork(work) {
    if (await cb.onConfirm('移到废纸篓？', `「${work.title}」将移入废纸篓，随时可以恢复。`, '移到废纸篓')) await cb.onDeleteWork(work.id);
  }

  async function confirmDeleteProject(proj) {
    const n = proj.works.length;
    const msg = n ? `项目「${proj.name}」及其中 ${n} 篇作品将一并移入废纸篓，随时可整组恢复。` : `项目「${proj.name}」将移入废纸篓。`;
    if (await cb.onConfirm('删除项目？', msg, '移到废纸篓')) await cb.onDeleteProject(proj.id);
  }

  async function renderTrash() {
    const list = $('trashList');
    clear(list);
    try {
      const data = await api('GET', '/api/trash');
      const total = data.projects.length + data.works.length;
      $('emptyTrashBtn').disabled = total === 0;
      if (!total) { list.append(el('p', { className: 'hint', text: '废纸篓是空的。' })); return; }
      const addRow = (kind, id, label, name) => list.append(el('div', { className: 'trash-row' },
        el('span', { text: label }),
        el('button', {
          type: 'button', className: 'sm', text: `恢复 ${name}`,
          onClick: async () => {
            try { $('trashError').textContent = ''; await api('POST', '/api/trash/restore', { kind, id }); await cb.onRefreshLibrary(); await renderTrash(); }
            catch (err) { $('trashError').textContent = err.message; }
          },
        }),
      ));
      data.projects.forEach((p) => addRow('project', p.id, `项目：${p.name}${p.member_count ? `（含 ${p.member_count} 篇作品）` : ''}`, p.name));
      data.works.forEach((w) => addRow('work', w.id, `作品：${w.title}`, w.title));
    } catch (err) { $('trashError').textContent = err.message; }
  }

  $('newWorkBtn').addEventListener('click', () => cb.onCreateWork(null));
  $('newProjectBtn').addEventListener('click', () => openProjectDialog(null));
  $('projectCancelBtn').addEventListener('click', () => projDlg.close());
  $('workCancelBtn').addEventListener('click', () => workDlg.close());
  $('trashCloseBtn').addEventListener('click', () => trashDlg.close());
  trashBtn.addEventListener('click', async () => { $('trashError').textContent = ''; trashDlg.showModal(); await renderTrash(); });

  $('emptyTrashBtn').addEventListener('click', async () => {
    if (!await cb.onConfirm('彻底清空废纸篓？', '清空后将永久删除废纸篓中的项目、作品和图片，无法撤销。', '彻底清空')) return;
    try { await api('POST', '/api/trash/empty', {}); await cb.onRefreshLibrary(); await renderTrash(); }
    catch (err) { $('trashError').textContent = err.message; }
  });

  let uploadingProjRef = false;
  $('uploadProjectRefBtn').addEventListener('click', async () => {
    const file = $('projectRefFile').files?.[0];
    if (uploadingProjRef || !editingProjectId || !file) return;
    const btn = $('uploadProjectRefBtn');
    uploadingProjRef = true; btn.disabled = true; btn.textContent = '上传中…';
    try {
      await api('POST', `/api/projects/${encodeURIComponent(editingProjectId)}/references`, {
        name: file.name.replace(/\.[^.]+$/, '') || '项目参考图',
        use_mode: $('projectRefMode').value,
        data_base64: await readFileAsBase64(file),
      });
      $('projectRefFile').value = '';
      await cb.onRefreshLibrary();
      refreshProjRefs(editingProjectId);
    } catch (err) { $('projectError').textContent = err.message; }
    finally { uploadingProjRef = false; btn.disabled = false; btn.textContent = '上传参考图'; }
  });

  $('projectForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    $('projectError').textContent = '';
    const clamp = (id) => Math.max(1, Math.min(6, Number.parseInt($(id).value, 10) || 3));
    const payload = {
      name: $('projectNameInput').value.trim(),
      description: $('projectDescInput').value.trim(),
      settings: {
        characters: $('projectCharsInput').value.trim(),
        palette: $('projectPaletteInput').value.trim(),
        text_style: $('projectTextStyleInput').value.trim(),
        default_appendix: $('projectAppendixInput').checked,
        default_title_display: $('projectTitleDisplay')?.value || '',
        default_subtitle_display: $('projectSubtitleDisplay')?.value || '',
        publication_counts: { titles: clamp('projectTitlesCount'), bodies: clamp('projectBodiesCount'), hashtags: clamp('projectTagsCount') },
        disabled_rule_ids: [...projDisabledIds],
        craft_rules: projRules.filter((r) => String(r.title || '').trim() || String(r.content || '').trim()),
      },
    };
    try {
      const wasEditing = Boolean(editingProjectId);
      if (editingProjectId) await api('PATCH', `/api/projects/${encodeURIComponent(editingProjectId)}`, payload);
      else openProjects.add((await api('POST', '/api/projects', payload)).id);
      projDlg.close();
      await cb.onRefreshLibrary();
      if (wasEditing) await cb.onRefreshWork?.();
    } catch (err) { $('projectError').textContent = err.message; }
  });

  $('workForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!editingWork) return;
    $('workError').textContent = '';
    try {
      await api('PATCH', `/api/works/${encodeURIComponent(editingWork.id)}`, {
        title: $('workTitleInput').value.trim(), project_id: $('workProjectSelect').value || null,
      });
      workDlg.close();
      await cb.onRefreshLibrary();
      if (editingWork.id === activeWorkId) await cb.onRefreshWork();
    } catch (err) { $('workError').textContent = err.message; }
  });

  function renderConnection(conn) {
    const ok = Boolean(conn && (conn.ready ?? conn.available));
    connEl.className = `connection ${ok ? 'good' : 'warn'}`;
    connEl.textContent = ok ? 'Codex 已连接' : (conn?.message || 'Codex 未就绪');
  }

  return { render, renderConnection, openProjectDialog };
}
