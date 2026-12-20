import { api, clear, el } from './api.js';

const EFFORT_OPTS = [
  ['low', 'low'],
  ['medium', 'medium'],
  ['high', 'high (recommended)'],
  ['xhigh', 'xhigh'],
];
const DRAW_EFFORT_OPTS = [
  ['low', 'low（推荐，出图最快）'],
  ['medium', 'medium'],
  ['high', 'high'],
  ['', '跟随全局推理深度'],
];
const TITLE_OPTS = [
  ['first_page', '仅第 1 页印主标题（推荐）'],
  ['every_page', '每页都印主标题'],
  ['none', '不印主标题'],
];
const SUBTITLE_OPTS = [
  ['page_override', '每页印本页副标题（未填用整篇副标题）'],
  ['first_both', '第 1 页印整篇与本页副标题，其余页印本页'],
  ['global_only', '每页只印整篇副标题'],
  ['none', '不印副标题'],
];
const RULE_SCOPE_OPTS = [
  ['storyboard_review', '分镜与复核（推荐，不占绘图字数）'],
  ['review', '仅视觉复核'],
  ['all', '全流程（含绘图硬约束，最多 3 条）'],
  ['storyboard_draw', '分镜与绘图硬约束'],
];
const cloneRules = (list) => (Array.isArray(list) ? list.map((r) => ({
  id: String(r?.id || ''),
  title: String(r?.title || ''),
  scope: RULE_SCOPE_OPTS.some(([v]) => v === r?.scope) ? r.scope : 'storyboard_review',
  enabled: r?.enabled !== false,
  builtin: Boolean(r?.builtin),
  source: String(r?.source || (r?.builtin ? 'builtin' : 'manual')),
  content: String(r?.content || ''),
})) : []);
const normOpt = (val, opts, fallback) => (opts.some(([v]) => v === val) ? val : fallback);

export function createSettings(cb) {
  const dlg = document.getElementById('settingsDialog');
  let currentSettings = null, draft = null, currentConn = null, currentRuntime = null;
  let models = [], probing = false, saving = false, errMsg = '', rulesOpen = false;

  const toDraft = (s = {}) => {
    const rawConc = Number(s.draw_concurrency);
    return {
      model: s.model || '', reasoning_effort: normOpt(s.reasoning_effort, EFFORT_OPTS, 'high'),
      draw_reasoning_effort: normOpt(s.draw_reasoning_effort, DRAW_EFFORT_OPTS, 'low'),
      system_prompt: s.system_prompt || '', personal_prompt: s.personal_prompt || '',
      enable_visual_review: Boolean(s.enable_visual_review), enable_auto_repair: Boolean(s.enable_auto_repair),
      draw_concurrency: Number.isInteger(rawConc) && rawConc >= 1 && rawConc <= 4 ? rawConc : 3,
      default_title_display: normOpt(s.default_title_display, TITLE_OPTS, 'first_page'),
      default_subtitle_display: normOpt(s.default_subtitle_display, SUBTITLE_OPTS, 'page_override'),
      codex_path: s.codex_path || '',
      craft_rules: cloneRules(s.craft_rules),
    };
  };

  function renderModelSelect(selectedModel) {
    const sel = el('select', {
      id: 'settingsModelSelect', className: 'field', 'aria-label': 'Codex 模型',
      onChange: (e) => { if (draft) draft.model = e.target.value; },
    }, el('option', { value: '', text: '跟随 Codex 默认模型' }));
    const seen = new Set(['']);
    for (const m of models) {
      if (!m?.id || seen.has(m.id)) continue;
      seen.add(m.id);
      sel.append(el('option', { value: m.id, text: m.name || m.id }));
    }
    if (selectedModel && !seen.has(selectedModel)) {
      sel.append(el('option', { value: selectedModel, text: selectedModel }));
    }
    sel.value = selectedModel || '';
    return sel;
  }

  function draw() {
    clear(dlg);
    const s = draft || toDraft(currentSettings || {});
    const ok = Boolean(currentConn && (currentConn.ready ?? currentConn.available));
    const modelSel = renderModelSelect(s.model);
    const effortSel = el('select', {
      id: 'settingsReasoningEffort', className: 'field', 'aria-label': '推理深度',
      onChange: (e) => { if (draft) draft.reasoning_effort = e.target.value; },
    }, ...EFFORT_OPTS.map(([v, text]) => el('option', { value: v, text })));
    effortSel.value = normOpt(s.reasoning_effort, EFFORT_OPTS, 'high');
    const drawEffortSel = el('select', {
      id: 'settingsDrawReasoningEffort', className: 'field', 'aria-label': '绘图推理深度',
      onChange: (e) => { if (draft) draft.draw_reasoning_effort = e.target.value; },
    }, ...DRAW_EFFORT_OPTS.map(([v, text]) => el('option', { value: v, text })));
    drawEffortSel.value = normOpt(s.draw_reasoning_effort, DRAW_EFFORT_OPTS, 'low');
    const sysInput = el('textarea', {
      id: 'settingsSystemPrompt', rows: 4, className: 'field', value: s.system_prompt, 'aria-label': '系统创作默认',
      onInput: (e) => { if (draft) draft.system_prompt = e.target.value; },
    });
    const perInput = el('textarea', {
      id: 'settingsPersonalPrompt', rows: 4, className: 'field', value: s.personal_prompt, 'aria-label': '我的创作默认',
      placeholder: '可填写常用漫画画风与创作偏好，例如：默认清新叙事手绘漫画，清晰墨线与柔和上色，避免真人摄影风…',
      onInput: (e) => { if (draft) draft.personal_prompt = e.target.value; },
    });
    const reviewChk = el('input', {
      id: 'settingsVisualReview', type: 'checkbox', checked: s.enable_visual_review,
      onChange: (e) => { if (draft) draft.enable_visual_review = e.target.checked; },
    });
    const repairChk = el('input', {
      id: 'settingsAutoRepair', type: 'checkbox', checked: s.enable_auto_repair,
      onChange: (e) => { if (draft) draft.enable_auto_repair = e.target.checked; },
    });
    const concSel = el('select', {
      id: 'settingsDrawConcurrency', className: 'field', 'aria-label': '多页并行绘制数量',
      onChange: (e) => { if (draft) draft.draw_concurrency = Number(e.target.value) || 3; },
    },
      el('option', { value: '1', text: '1 页（串行逐页）' }),
      el('option', { value: '2', text: '2 页并行' }),
      el('option', { value: '3', text: '3 页并行（推荐）' }),
      el('option', { value: '4', text: '4 页并行' }),
    );
    concSel.value = String(s.draw_concurrency || 3);
    const titleSel = el('select', {
      id: 'settingsDefaultTitleDisplay', className: 'field', 'aria-label': '新建主题默认主标题',
      onChange: (e) => { if (draft) draft.default_title_display = e.target.value; },
    }, ...TITLE_OPTS.map(([v, text]) => el('option', { value: v, text })));
    titleSel.value = normOpt(s.default_title_display, TITLE_OPTS, 'first_page');
    const subtitleSel = el('select', {
      id: 'settingsDefaultSubtitleDisplay', className: 'field', 'aria-label': '新建主题默认副标题',
      onChange: (e) => { if (draft) draft.default_subtitle_display = e.target.value; },
    }, ...SUBTITLE_OPTS.map(([v, text]) => el('option', { value: v, text })));
    subtitleSel.value = normOpt(s.default_subtitle_display, SUBTITLE_OPTS, 'page_override');
    const pathInput = el('input', {
      id: 'settingsCodexPath', type: 'text', className: 'field', value: s.codex_path, placeholder: '留空自动查找本机 codex',
      onInput: (e) => { if (draft) draft.codex_path = e.target.value; },
    });

    const rt = currentRuntime || {}, build = rt.build || {};
    const runtimeLines = [
      `构建标识：${build.label || build.id || '未知'}`,
      build.content_sha256 ? `源码摘要：${build.content_sha256}` : '',
      rt.data_directory ? `数据目录：${rt.data_directory}` : '',
      rt.runtime_directory ? `运行目录：${rt.runtime_directory}` : '',
      rt.pid ? `服务进程：PID ${rt.pid}` : '',
      currentConn?.message ? `连接说明：${currentConn.message}` : '',
    ].filter(Boolean).join('\n');

    const rulesList = el('div', { className: 'craft-rules-list', dataset: { settingsRulesList: '1' } });
    const ruleItems = Array.isArray(s.craft_rules) ? s.craft_rules : [];
    if (!draft) draft = toDraft(s);
    if (!ruleItems.length) {
      rulesList.append(el('p', { className: 'hint', text: '当前暂无全局规则，可点击「+ 新增规则」或「恢复内置默认规则」。' }));
    } else {
      ruleItems.forEach((rule, idx) => {
        const enableChk = el('input', {
          type: 'checkbox', checked: rule.enabled !== false, 'aria-label': `启用规则 ${rule.title || idx + 1}`,
          dataset: { ruleEnabled: rule.id || String(idx) },
          onChange: (e) => { draft.craft_rules[idx].enabled = e.target.checked; },
        });
        const titleInp = el('input', {
          type: 'text', className: 'field', maxlength: 40, placeholder: '规则标题（不超过 40 字）',
          value: rule.title || '', 'aria-label': `规则标题 ${idx + 1}`,
          dataset: { ruleTitle: rule.id || String(idx) },
          onInput: (e) => { draft.craft_rules[idx].title = e.target.value; },
        });
        const scopeSel = el('select', {
          className: 'field', 'aria-label': `规则适用阶段 ${idx + 1}`,
          dataset: { ruleScope: rule.id || String(idx) },
          onChange: (e) => { draft.craft_rules[idx].scope = e.target.value; },
        }, ...RULE_SCOPE_OPTS.map(([v, text]) => el('option', { value: v, text })));
        scopeSel.value = normOpt(rule.scope, RULE_SCOPE_OPTS, 'storyboard_review');
        const contentInp = el('textarea', {
          rows: 3, className: 'field', maxlength: 400, placeholder: '用正向白话写出希望 AI 遵守的可复用规则…',
          value: rule.content || '', 'aria-label': `规则内容 ${idx + 1}`,
          dataset: { ruleContent: rule.id || String(idx) },
          onInput: (e) => { draft.craft_rules[idx].content = e.target.value; },
        });
        const delBtn = !rule.builtin ? el('button', {
          type: 'button', className: 'sm quiet danger', text: '删除',
          dataset: { ruleDelete: rule.id || String(idx) },
          onClick: () => { draft.craft_rules.splice(idx, 1); rulesOpen = true; draw(); },
        }) : null;
        rulesList.append(el('div', { className: 'craft-rule-item', dataset: { ruleId: rule.id || '' } },
          el('div', { className: 'craft-rule-head' },
            el('label', { className: 'check-inline' }, enableChk, rule.builtin ? '内置规则' : (rule.source === 'distilled' ? '诊断沉淀' : '自定义规则')),
            el('div', { className: 'row-wrap' },
              rule.builtin ? el('span', { className: 'pill', text: '内置' }) : null,
              delBtn,
            ),
          ),
          el('div', { className: 'craft-rule-meta' }, titleInp, scopeSel),
          contentInp,
        ));
      });
    }
    const rulesDrawer = el('details', { className: 'sb-sub-drawer', open: rulesOpen, dataset: { settingsRulesDrawer: '1' } },
      el('summary', { text: `创作与画面避坑规则（共 ${ruleItems.length} 条，按题材随时开关与演进）` }),
      el('div', { className: 'review-drawer-body' },
        el('p', { className: 'hint', text: '默认仅在分镜与复核生效，避免拖慢生图；显式勾选含绘图硬约束的规则最多注入 3 条。可在「项目设置」里按系列覆盖。' }),
        rulesList,
        el('div', { className: 'row-wrap' },
          el('button', {
            type: 'button', className: 'sm', text: '+ 新增规则', disabled: saving || ruleItems.length >= 20,
            dataset: { addCraftRule: '1' },
            onClick: () => {
              draft.craft_rules.push({
                id: `rule_${Date.now().toString(36)}_${draft.craft_rules.length}`,
                title: '', scope: 'storyboard_review', enabled: true, builtin: false, source: 'manual', content: '',
              });
              rulesOpen = true; draw();
            },
          }),
          el('button', {
            type: 'button', className: 'sm', text: '恢复内置默认规则', disabled: saving,
            dataset: { resetCraftRules: '1' },
            onClick: async () => {
              if (saving) return;
              saving = true; errMsg = ''; draw();
              try {
                currentSettings = await api('PUT', '/api/settings', { revision: currentSettings?.revision, reset_craft_rules: true });
                if (draft) draft.craft_rules = cloneRules(currentSettings.craft_rules);
                else draft = toDraft(currentSettings);
                rulesOpen = true;
                cb.onSettingsLoaded?.(currentSettings);
                cb.onNotify('已恢复内置默认避坑规则（自定义规则已保留）。', 'good');
              } catch (err) { errMsg = err.message; }
              finally { saving = false; if (dlg.open) draw(); }
            },
          }),
        ),
      ),
    );
    rulesDrawer.addEventListener('toggle', () => { rulesOpen = rulesDrawer.open; });

    const form = el('form', {
      onSubmit: async (e) => {
        e.preventDefault();
        if (saving) return;
        const cleanRules = cloneRules(draft?.craft_rules).filter((r) => r.title.trim() || r.content.trim());
        const payload = {
          revision: currentSettings?.revision,
          model: modelSel.value, reasoning_effort: normOpt(effortSel.value, EFFORT_OPTS, 'high'),
          draw_reasoning_effort: normOpt(drawEffortSel.value, DRAW_EFFORT_OPTS, 'low'),
          system_prompt: sysInput.value, personal_prompt: perInput.value,
          enable_visual_review: reviewChk.checked, enable_auto_repair: repairChk.checked,
          draw_concurrency: Number(concSel.value) || 3,
          default_title_display: normOpt(titleSel.value, TITLE_OPTS, 'first_page'),
          default_subtitle_display: normOpt(subtitleSel.value, SUBTITLE_OPTS, 'page_override'),
          codex_path: pathInput.value.trim(),
          ...(cleanRules.length || Array.isArray(currentSettings?.craft_rules) ? { craft_rules: cleanRules } : {}),
        };
        draft = { ...payload };
        saving = true; errMsg = ''; draw();
        let saved = false;
        try {
          currentSettings = await api('PUT', '/api/settings', payload);
          draft = toDraft(currentSettings);
          saved = true;
        } catch (err) { errMsg = err.message; }
        finally {
          saving = false;
          if (saved) { dlg.close(); cb.onNotify('创作设置已保存。', 'good'); await cb.onSettingsSaved?.(currentSettings); await cb.onConnectionUpdated(); }
          else if (dlg.open) draw();
        }
      },
    },
      el('h2', { id: 'settingsDialogTitle', text: '创作设置' }),
      el('p', { className: 'hint', text: '仅使用本机 Codex（沿用 ChatGPT 订阅登录），不引入额外 API Key 计费。' }),
      errMsg ? el('p', { className: 'dialog-error', text: errMsg }) : null,

      el('fieldset', null,
        el('legend', { text: '执行后台与模型' }),
        el('div', { className: 'row-between' },
          el('span', { className: `pill ${ok ? 'good' : 'warn'}`, text: ok ? '本机 Codex 已连接' : (currentConn?.message || '尚未检查或未连接') }),
          el('button', {
            type: 'button', className: 'sm', text: probing ? '正在检查…' : '检查可用模型', disabled: probing,
            onClick: async () => {
              probing = true; errMsg = ''; draw();
              try {
                currentConn = await api('GET', '/api/connection');
                models = currentConn.models || [];
                cb.onConnectionLoaded(currentConn);
              } catch (err) { errMsg = err.message; }
              finally { probing = false; if (dlg.open) draw(); }
            },
          }),
        ),
        el('label', { for: 'settingsModelSelect', text: 'Codex 模型' }),
        modelSel,
        el('label', { for: 'settingsReasoningEffort', text: '全局推理深度' }),
        effortSel,
        el('label', { for: 'settingsDrawReasoningEffort', text: '绘图推理深度' }),
        drawEffortSel,
        el('p', { className: 'hint', text: '生图默认 low 可显著提速；讨论、分镜与视觉复核仍使用全局推理深度；轻量盲读固定保持 medium。' }),
      ),

      el('fieldset', null,
        el('legend', { text: '绘制与核验开关（可选）' }),
        el('label', { for: 'settingsDrawConcurrency', text: '多页并行绘制数量' }),
        concSel,
        el('div', { className: 'sb-grid' },
          el('div', null, el('label', { for: 'settingsDefaultTitleDisplay', text: '新建主题默认主标题' }), titleSel),
          el('div', null, el('label', { for: 'settingsDefaultSubtitleDisplay', text: '新建主题默认副标题' }), subtitleSel),
        ),
        el('label', { className: 'check-row' }, reviewChk, '绘图后同时执行 5 维视觉深度复核（默认仅轻量盲读核验文字）'),
        el('label', { className: 'check-row' }, repairChk, '发现明确文字差异时自动发起一次定向修复（视觉复核建议留待人工审阅）'),
      ),

      el('fieldset', null,
        el('legend', { text: '创作默认说明' }),
        el('div', { className: 'row-between' },
          el('label', { for: 'settingsSystemPrompt', text: '系统创作默认' }),
          el('button', {
            type: 'button', className: 'sm', text: '恢复系统默认', disabled: saving,
            onClick: async () => {
              if (saving) return;
              saving = true; errMsg = ''; draw();
              try {
                currentSettings = await api('PUT', '/api/settings', { revision: currentSettings?.revision, reset_system: true });
                if (draft) draft.system_prompt = currentSettings.system_prompt;
                else draft = toDraft(currentSettings);
                cb.onSettingsLoaded?.(currentSettings);
                cb.onNotify('已恢复系统默认创作说明。', 'good');
              } catch (err) { errMsg = err.message; }
              finally { saving = false; if (dlg.open) draw(); }
            },
          }),
        ),
        sysInput,
        el('label', { for: 'settingsPersonalPrompt', text: '我的创作默认（个人风格与常驻偏好）' }),
        perInput,
        rulesDrawer,
      ),

      el('fieldset', null,
        el('legend', { text: '本机程序与运行详情' }),
        el('label', { for: 'settingsCodexPath', text: 'Codex 程序位置（可选）' }),
        pathInput,
        el('details', null,
          el('summary', { className: 'hint', text: '运行详情' }),
          el('pre', { id: 'runtimeInfo', className: 'mono', text: runtimeLines || '暂无运行详情' }),
        ),
      ),

      el('div', { className: 'dialog-buttons' },
        el('button', { type: 'button', text: '取消', onClick: () => dlg.close() }),
        el('button', { type: 'submit', className: 'primary', text: saving ? '保存中…' : '保存设置', disabled: saving }),
      ),
    );
    dlg.append(form);
  }

  async function open() {
    errMsg = ''; saving = false; probing = false;
    draft = currentSettings ? toDraft(currentSettings) : null;
    dlg.showModal();
    draw();
    try {
      const [settings, rt, conn] = await Promise.all([
        api('GET', '/api/settings'),
        api('GET', '/api/runtime'),
        api('GET', '/api/connection').catch((e) => ({ ready: false, message: e.message, models: [] })),
      ]);
      currentSettings = settings;
      draft = toDraft(settings);
      currentRuntime = rt;
      currentConn = conn;
      models = conn.models || [];
      cb.onSettingsLoaded?.(settings);
      cb.onConnectionLoaded(conn);
    } catch (err) { errMsg = err.message; }
    if (dlg.open) draw();
  }

  return { open };
}
