---
name: staged-delivery
description: "漫画工作台多 Agent 分阶段交付工作流手册。除纯问答与单行文案勘误外，仓库内所有代码、配置与文档改动默认执行「Main 拆解 → Subagent A 执行 → Subagent B 独立只读验收 → 返工熔断 → Main 全量集成与原子 commit」闭环。"
---

# 多 Agent 分阶段交付工作流（Staged Delivery）

本手册是仓库根规则 [`AGENTS.md`](../../../AGENTS.md) 中「多 Agent 协作开发工作流」的详细操作规范。所有在本仓库协作的 Main Agent、Subagent A（执行者）与 Subagent B（独立验收者）均须照章执行。

---

## 1. 触发条件与豁免阈值

- **默认触发（无需用户重复要求）**：仓库内所有代码改动、测试补齐、配置文件调整、启动/打包脚本修改以及非微调文档更新，一律走多 Agent 分阶段闭环。
- **允许豁免（可直接处理）**：仅限以下两类极轻量场景：
  1. **纯问答 / 代码解读 / 方案讨论**：不修改、不新增、不删除任何仓库文件。
  2. **单行文案勘误**：仅修正单个错别字、标点或笔误，且不涉及任何逻辑、接口、架构、测试断言或规则语义变化。
- **边界判定**：拿不准是否属于豁免范围时，一律走标准闭环；禁止以“改动不大”为由跳过 Subagent B 独立验收。

---

## 2. 五步阶段流转

```mermaid
flowchart TD
    S1["1. Main Agent 阶段拆解（目标、文件白名单、验收标准、门禁）"] --> S2["2. 派发 Subagent A 执行（实现改动与单测并自测，禁 commit）"]
    S2 --> S3["3. 派发 Subagent B 独立验收（只读审 diff、查红线、独立跑测试）"]
    S3 --> D1{"Subagent B 裁决"}
    D1 -->|"VERDICT: PASS"| S5["5. Main Agent 全量集成终验（全量门禁 + 状态复核 + 本地原子 commit）"]
    D1 -->|"VERDICT: REJECT"| D2{"返工轮次 <= 2 ?"}
    D2 -->|"是（第 1~2 轮）"| S4["4. Main 整理缺陷回传 Subagent A 修复并交由 B 复验"]
    S4 --> S3
    D2 -->|"否（超 2 轮触发熔断）"| STOP["熔断介入（Main Agent 亲自诊断根因，或暂停升级向用户说明）"]
    S5 --> NEXT["推进下一阶段 / 向用户汇报"]
```

### 各步职责细则

1. **步骤 1｜阶段拆解（Main Agent）**
   - 将总体需求拆分为粒度适中、边界清晰、可独立回滚的顺序阶段（必要时可在单阶段内拆分文件互不重叠的并行子任务，见第 5 节）。
   - 为每个阶段书面明确：目标、允许改动的文件白名单（及显式禁改文件）、逐条可验证的验收标准、对应门禁检查命令。
2. **步骤 2｜子任务执行（Subagent A）**
   - 严格在允许改动的文件范围内实现功能/配置/文档变更，同步补齐或更新对应单元/集成测试，并执行相关自测与静态检查。
   - 不擅自扩大范围，不执行 `git commit` / `git push`，不替换 `dist/漫画工作台.app`。
3. **步骤 3｜独立测试与验收（Subagent B）**
   - 以**完全只读**方式介入，绝不修改仓库文件。
   - 坚持**反确认偏差原则**：把 Subagent A 的回报仅作参考线索，必须亲自阅读 `git status`、`git diff` 与目标源码，亲自运行测试与静态检查，逐条核对验收标准与项目红线，输出明确的 `VERDICT: PASS` 或 `VERDICT: REJECT` 与逐项实测证据。
4. **步骤 4｜返工与熔断机制（最多 2 轮）**
   - 当 Subagent B 输出 `VERDICT: REJECT` 时，Main Agent 汇总缺陷清单、复现证据与修复边界，回传 Subagent A 针对性修复，修复后再次交由 Subagent B 完整复验。
   - **熔断红线**：单个子任务最多允许返工 **2 轮**（即首次提交 + 最多 2 轮修复复验）。若第 2 轮复验仍为 `REJECT`，立即熔断停止循环：由 Main Agent 亲自下场诊断设计/环境根因，若涉及需求歧义、架构冲突或外部环境阻塞，暂停推进并携带完整证据向用户说明。
5. **步骤 5｜全量集成终验与本地原子 commit（Main Agent）**
   - 在本阶段全部子任务均获得 Subagent B 的 `VERDICT: PASS` 后，由 Main Agent 运行第 6 节规定的**全量集成测试门禁**。
   - 核对 `git status` 与 `git diff`，确认无遗留临时文件、无越界改动后，仅暂存本阶段目标文件执行本地原子 `git commit`（不自动 `git push`），随后进入下一阶段或向用户提交结构化报告。

---

## 3. Subagent A（执行者）派发契约模板

Main Agent 派发 Subagent A 时，应按以下模板提供完整上下文与硬边界：

```markdown
请执行【阶段 N：<阶段名称>】。

### 任务目标
- <清晰描述本阶段要交付的结果>

### 修改范围（硬边界）
- 仅允许改动/新建以下文件：
  1. `<绝对路径或相对路径 1>`
  2. `<绝对路径或相对路径 2>`
- 严禁修改范围外文件（特别注明禁止触碰的关键文件，例如 `CLAUDE.md`、`dist/漫画工作台.app` 等）。

### 验收标准
1. <可验证条件 1>
2. <可验证条件 2>
3. 补齐对应单元/集成测试并通过本地自测与 `ruff check`。

### 必守项目红线
- 严格遵守 `AGENTS.md` 与 `CONTRIBUTING.md`：Python 3.10+ 兼容、后端单向 DAG 与 17 模块集合、不新增第三方运行依赖、前端 9 个零构建 ES Modules 与 `LINE_CAPS`、零 `innerHTML`/内联样式/`setAttribute('style', ...)`、清晰白话中文、临时目录与替身后台隔离、零真实模型/绘图调用。
- 严禁执行 `git commit`、`git push`，严禁替换 `dist/漫画工作台.app` 或改写根目录 `漫画工作台.app` 软链接。

### 完成后回报格式
1. 改动文件清单（区分新建 / 修改）
2. 核心实现与设计取舍说明
3. 实际执行的测试与静态检查命令及结果摘要
4. 需 Main Agent / Subagent B 重点留意的边界事项
```

---

## 4. Subagent B（独立验收者）审阅与测试契约

### 核心原则

1. **反确认偏差（Anti-Confirmation Bias）**：
   - 将 Subagent A 的自述视为“待证声明”而非事实。
   - 严禁仅凭阅读 A 的报告就给出 `PASS`；所有核验项必须来自亲手查看 `git status`/`git diff`/源码与亲手执行测试命令的真实输出。
2. **只读禁改（Strict Read-Only）**：
   - 验收全程严禁修改、新建或删除仓库内任何受控文件；发现问题只记录缺陷并给 `REJECT`，绝不顺手“帮修一行”。
   - 执行 Python 测试务必携带 `PYTHONDONTWRITEBYTECODE=1` 与 `-B`，防止在仓库内遗留 `__pycache__` 或 `.pyc` 文件。

### 必查项目红线清单

Subagent B 验收时须按改动涉及面逐项核对以下仓库硬约束（不涉及的项注明“未触及，已核对 `git status`”）：

1. **改动范围与干净度**：
   - 运行 `git status --short` 与 `git diff`，确认改动完全落在本阶段允许文件清单内，无调试残留、无用户作品/会话令牌/凭据/日志/截图或 `.pyc` 污染。
2. **Python 3.10+ 兼容与最小依赖**：
   - 核查无 Python 3.11+/3.12+ 专属特性（如 `datetime.UTC` 须使用 `datetime.timezone.utc`；不使用 `type` 别名语句或 3.11+ 专属标准库）。
   - `requirements.txt` 保持最小运行依赖（仅 `Pillow>=10.0`），不擅自引入新第三方依赖。
3. **后端单向依赖 DAG、17 模块集合与行上限**：
   - `comic_workbench/` 严格保持 17 个模块（与 `tests/test_v1_packaging.py` 的 `EXPECTED_PY` 一致）：`__init__.py`、`__main__.py`、`app.py`、`backend.py`、`chat.py`、`cli.py`、`codex.py`、`db.py`、`export.py`、`library.py`、`models.py`、`pipeline.py`、`prompts.py`、`runtime.py`、`server.py`、`sse.py`、`text_check.py`。
   - 严格保持单向依赖 DAG，无循环导入；尤其确认 `tests/test_v1_services.py` 的 `TestImportDAG` 边界（`library.py` 仅内部导入 `db`/`models`，`chat.py` 仅内部导入 `backend`/`db`/`models`/`prompts`，`export.py` 仅内部导入 `db`/`models`）。
   - 严格不超过测试中定义的关键后端模块行数上限：
     - `comic_workbench/pipeline.py` <= 650，`comic_workbench/app.py` <= 220（`tests/test_v1_pipeline.py`）
     - `comic_workbench/sse.py` <= 120，`comic_workbench/server.py` <= 380（`tests/test_v1_http_sse.py`）
4. **前端 9 个 ES Modules、单向依赖与 `LINE_CAPS`**：
   - `assets/js/` 严格保持 9 个零构建原生 ES Modules：`api.js`、`markdown.js`、`sidebar.js`、`chat.js`、`storyboard.js`、`gallery.js`、`publication.js`、`settings.js`、`app.js`，无构建器、无第三方框架、无外域 CDN。
   - 单向依赖方向：`api.js` 与 `markdown.js` 零导入；`chat.js` 仅导入 `./api.js` 与 `./markdown.js`；其余 5 个视图模块仅导入 `./api.js`；`app.js` 作为顶层协调器导入子模块。
   - 严格不超过 `tests/test_v1_frontend.js` 中定义的 `LINE_CAPS` 行数上限：
     - `assets/index.html` <= 225，`assets/style.css` <= 440
     - `js/api.js` <= 240，`js/markdown.js` <= 240，`js/sidebar.js` <= 280，`js/chat.js` <= 470，`js/storyboard.js` <= 440，`js/gallery.js` <= 490，`js/publication.js` <= 240，`js/settings.js` <= 245，`js/app.js` <= 370
5. **CSP / XSS 安全禁令**：
   - 前端代码与 HTML 严禁出现：`innerHTML`、`outerHTML`、`insertAdjacentHTML`、`document.write`、`eval()`、`new Function`、内联 `<script>`/`<style>`、内联事件属性（`on*=`）、内联 `style=` 属性、`setAttribute('style', ...)` 以及 URL 查询串令牌（`?token=` / `&token=`）。
   - 所有动态 DOM 必须通过 `document.createElement` 或 `assets/js/api.js` 提供的 `el()` 安全构建。
6. **面向非程序员的白话中文与产品边界**：
   - 界面文案、进度提示、失败原因与下一步建议为清晰自然的白话中文，不要求用户填写或阅读原始 JSON、坐标或内部编号。
   - 遵守核心产品红线：不自动叠字、核验结果严格防复用、执行失败不静默切换后台、不绕过命令防护或旧版目录/旧版 0.8 数据库拒绝保护。
7. **测试隔离与零真实模型调用**：
   - 新增与已有测试一律使用 `tempfile.TemporaryDirectory` 等临时目录与替身后台，不读写默认用户作品库（如 `~/Library/Application Support/ComicWorkbench/`），不发起真实模型或绘图 API 调用。
8. **打包与正式入口保护**：
   - 确认未改写 `dist/漫画工作台.app` 与仓库根目录 `漫画工作台.app` 软链接。

### Subagent B 派发提示模板

```markdown
请作为 Subagent B 对【阶段 N：<阶段名称>】执行独立只读验收（当前为第 <0/1/2> 轮复验）。

- 允许改动文件范围：<本阶段白名单，验收须核对有无越界>
- 阶段验收标准：<逐条列出>
- 验收原则：严格只读、严禁修改仓库任何文件；坚持反确认偏差，不盲信执行者自述；亲自检查 `git status`、`git diff`、源码与 `AGENTS.md`/`CONTRIBUTING.md` 红线，亲自运行测试与静态检查（Python 命令须带 `PYTHONDONTWRITEBYTECODE=1` 与 `-B`）。
- 输出要求：必须明确给出 `VERDICT: PASS` 或 `VERDICT: REJECT`，并附逐项核查证据与实测命令输出；若为 `REJECT`，按严重级别列出具体缺陷位置与可验证修复要求。
```

### Subagent B 裁决输出格式（强制）

验收结论必须包含明确裁决标记与可核查证据：

```markdown
VERDICT: PASS   # 或 VERDICT: REJECT

### 1. 工作树与改动边界核查
- `git status --short`：<实测结果>
- `git diff --stat`：<实测结果>
- 是否严格落在允许文件范围内：<是/否 + 证据>

### 2. 验收标准与项目红线逐项核查
- [PASS/FAIL] 标准 1：<文件与行号或命令实测证据>
- [PASS/FAIL] 红线核查（DAG / 17+9 模块 / LINE_CAPS / CSP-XSS / Python 3.10+ / 白话中文 / 测试隔离）：<实测证据>

### 3. 独立执行的测试与静态检查
- 命令 1：`<完整命令>` → 退出码 `<N>`（关键输出摘要）
- 命令 2：`<完整命令>` → 退出码 `<N>`（关键输出摘要）

### 4. 缺陷清单（仅 REJECT 时必填）
1. [阻塞/高/中] `<文件路径:行号>` — `<问题描述>`；修复要求：`<明确可验证要求>`
```

---

## 5. 并行子任务规范

当一个阶段可以自然拆分为多个独立子任务时，必须遵守以下边界：

1. **强依赖必须顺序**：若子任务 B 依赖子任务 A 的接口/数据结构/文档输出，或两者需要修改同一个文件（例如共享修改 `comic_workbench/server.py`、`assets/js/app.js`、`assets/index.html`、`assets/style.css`），必须顺序拆分为前后阶段或前后批次执行，禁止并行。
2. **文件不重叠预检**：只有当同一阶段内多个子任务的「允许改动文件集合」**两两交集为空**且无隐式契约冲突时，Main Agent 才允许并行派发。派发前须在任务单中显式核对并声明各自文件白名单。
3. **隔离工作区与独立配对验收**：
   - 每个并行 Subagent A 必须在独立的隔离工作区（例如独立的 `git worktree` / 临时分支）内操作，互不干扰工作树。
   - 每个并行 Subagent A 必须配对各自的独立 Subagent B 在对应隔离工作区执行只读验收，并各自输出 `VERDICT: PASS`。
4. **统一合并与集成门禁**：
   - 全部并行子任务均通过独立验收后，由 Main Agent 按确定顺序合并回主工作区，排查跨子任务的语义/接口耦合，并**必须重新运行全量集成测试门禁**（第 6 节）通过后才可清理临时工作区并执行本地原子 commit。

---

## 6. Main Agent 集成测试门禁命令清单

在每个阶段执行本地原子 `git commit` 之前，Main Agent 必须在主工作区运行以下门禁（均在仓库根目录执行，零真实模型调用）：

```sh
# 1. 全量 8 组固定离线回归套件（Python 单测 + Node 前端单测 + macOS 隔离打包校验）
# 若本地未建 .venv，可替换为项目使用的 Python 3.10+ 可执行文件
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B scripts/test_all.py

# 2. Ruff 静态检查
.venv/bin/ruff check comic_workbench scripts tests

# 3. Shell 启动脚本语法检查
bash -n scripts/start.sh
zsh -n assets/launch.command
```

**条件必跑门禁（涉及前端 `assets/`、HTTP 接口 `server.py`、SSE `sse.py` 或前后端联调改动时必跑）**：

```sh
# 4. Playwright 合成浏览器 E2E 回归（独立临时库 + 合成后台，零真实模型调用）
# 需满足 Node 20+ 与 tests/browser 下已安装锁定版本的 Chromium
cd tests/browser && npm run test:synthetic
```

**汇报与诚实性约束**：
- 若某项门禁因环境缺失（如非 macOS 无 `zsh`、未安装 Playwright Chromium 等）受阻，必须在阶段报告中**如实写明受阻原因**，严禁伪称已通过。
- 汇报时严格将**程序测试**、**真实模型调用**、**视觉检查**与**安装状态**四栏分开写清；绝不把 Subagent A 自测当作独立验收，也不把自动化测试当作人工确认或日常 `.app` 入口验收。

---

## 7. 本地原子 Commit 约定与红线提醒

- **提交权归属**：仅 Main Agent 可在「Subagent B `VERDICT: PASS` + 全量集成门禁通过 + `git status` 复核干净」之后执行本地 `git commit`；Subagent A 与 Subagent B 一律禁止执行 `git commit` 或 `git push`。
- **原子提交要求**：
  - 每个阶段对应 1 个清晰、可独立回滚的原子 commit。
  - 使用约定式提交前缀：`feat:`、`fix:`、`refactor:`、`test:`、`docs:`、`chore:`，清晰概括本阶段交付内容。
  - 按文件清单显式暂存（`git add <path1> <path2> ...`），避免 `git add -A` 误将临时产物、截图、日志或敏感文件纳入版本库。
- **不可逾越的外部影响红线**：
  - 未经用户明确要求，**绝不执行 `git push`**。
  - 未经用户明确要求，**绝不替换正在使用的 `dist/漫画工作台.app`**，也**绝不改写仓库根目录的 `漫画工作台.app` 软链接**。
  - 未经用户明确要求，**绝不发布、部署、新增外部费用或调用真实计费模型**。
