# 漫画工作台：v1.0.1 架构文档

本文记录「漫画工作台 / Comic Workbench」v1.0.1 的目录布局、前后端单向依赖边界、SQLite 14 表结构、REST + SSE 通信链路、命令防护与失败恢复机制，以及测试与桌面打包隔离规则。

[返回 README](../README.md) · [使用指南](USER_GUIDE.md) · [贡献指南](../CONTRIBUTING.md) · [产品边界与规范](../AGENTS.md)

## 仓库目录布局

```text
comic-workbench/
├── comic_workbench/       # 后端 Python 包（17 个模块，Python 3.10+）
├── assets/                # 零构建前端资源（index.html、style.css、9 个 JS ES Modules）与 macOS 启动器源码
├── scripts/               # 跨平台启动脚本 start.sh、CLI 兼容入口、macOS 打包器与离线测试总入口
├── tests/                 # 8 组固定离线回归套件 + tests/browser/ Playwright 合成 E2E 回归
├── docs/                  # 公开文档（USER_GUIDE.md、ARCHITECTURE.md、CREATIVE_BRIEF.md）
├── pyproject.toml         # 标准 Python 包元数据与 comic-workbench 命令行入口
├── requirements.txt       # 最小运行依赖（Pillow>=10.0）
└── requirements-dev.txt   # 开发依赖（Pillow + ruff）
```

## 模块与单向依赖边界

整个代码库严格遵守**单向依赖 DAG**（无循环导入，无前端构建步骤，无外域 CDN 或运行时前端框架）。

### 后端 Python 模块（`comic_workbench/`，共 17 个文件）

| 模块 | 职责与依赖边界 |
|---|---|
| `comic_workbench/__init__.py` | 极简包命名空间入口与包级文档说明（版本号 `1.0.1` 维护在 `pyproject.toml` 与 `scripts/package_desktop.py`）。 |
| `comic_workbench/__main__.py` | `python -m comic_workbench` 模块执行入口，转发至 `cli.main()`。 |
| `comic_workbench/cli.py` | 跨平台本地 CLI 入口：按平台解析默认数据目录（macOS / XDG Linux / `COMIC_DATA_ROOT`）、单实例文件锁、已有实例构建摘要核对、随机令牌会话文件（`0600`）与浏览器拉起。 |
| `comic_workbench/models.py` | 纯领域模型：设置默认值（含全局默认主/副标题显示模式与默认推理深度 `reasoning_effort = "high"`）、项目共用设定（含可覆盖的页眉默认）、分镜校验（每篇 1–16 页，含 `title_display` / `subtitle_display` 与旧分镜兼容回落）、正文（`1/N`）与附页独立编号、创作意图（`CreativeIntent`）校验与指纹、盲读读者视角分镜投影（`build_reader_facing_storyboard`）、已采用页组合指纹（`adopted_pages_fingerprint`）、按页眉策略提取文字要求、稳定 JSON 与内容指纹。不依赖数据库、HTTP 或 AI。 |
| `comic_workbench/db.py` | SQLite 14 表结构（含 `work_intents`、`work_reviews` 与无损增量列 `messages.meta_json` / `works.active_intent_rev`，保持 `schema_version = 1`）、线程安全锁与嵌套事务（`BEGIN IMMEDIATE` / `SAVEPOINT`）、原子文件写入、设置项校验（含 `reasoning_effort` 四档白名单、`draw_concurrency` 1–4 与 `default_title_display` / `default_subtitle_display`），以及旧版含 `workbench.json` 目录与非空旧版 0.8.x 数据库拒绝保护。 |
| `comic_workbench/backend.py` | 薄的 `ExecutionBackend` 抽象协议、`BackendRegistry` 注册表、`StagePolicy` 阶段能力策略、`ExecutionLimits`、`OutputGuard` 流式输出守卫、有界 JSON Schema 严格校验与异常定义；不绑定厂商实现。 |
| `comic_workbench/codex.py` | 内置本机 Codex App Server 适配器：CLI 探测、模型列表（含模型说明 `description`）与连接检查、按阶段透传推理深度（讨论/分镜/绘图/复核使用用户配置，轻量盲读固定 `medium`）、只读沙箱与阶段命令防护（拦截越权命令、文件修改与排版代码尝试）、流式事件、交互审批与图片结果交接；沿用 ChatGPT 订阅登录，拒绝 API Key 计费模式。 |
| `comic_workbench/prompts.py` | 讨论（含已确认创作意图最高锚点注入、附带画稿看图诊断与 `[[ACTION: {...}]]` 动作标记提取）、首回合自动短标题、创作意图提炼（`INTENT_EXTRACT_SCHEMA`，严格区分已确认决定与未拍板建议）、分镜生成/单页重写（1–16 页，含自然叙事规范、物理常识、2D 漫画插画画风定位与镜头可画性规范）、两步整篇叙事试读（`BLIND_READER_SCHEMA` 隔离意图与讨论历史、`NARRATIVE_EDITORIAL_SCHEMA` 独立评估叙事连贯与意图一致）、整篇成稿图片复核（`WORK_FINISHED_REVIEW_SCHEMA`，基于真实已采用成稿图诚实标明覆盖边界）、原生整页绘图/带说明干净重画/按勾选修订（含 2D 漫画插画媒介防实拍跑偏、正向器物结构与人体自然度约束）、AI 看图润色定位指令（`REVISION_REFINE_SCHEMA`）、盲读字、可选 5 维视觉复核（含物理常识/人体自然度/防实拍风格漂移核查、微瑕降噪与无参考图修正）与发布文案的提示词和结构化输出契约。 |
| `comic_workbench/text_check.py` | 独立盲读（不含正确文案，契约版本 `contract: 3`）结果解析与程序比对：视觉换行按同对象/同格及空格续行合并、页眉（`panel == 0`）`title`/`subtitle` 区域兼容与同 `object_id` 折行防误吞保护、无说话人旁白/字幕跨 `dialogue`/`screen`/`interface`/`diagram`/`footer` 区域匹配与同对象折行合并、仅对明确气泡前缀或已知分镜角色名校验说话人归属（忽略泛称如「店主」「男生」）、支持跨格分格号单调顺延消歧与位置偏差（`panel_mismatch`）检测、消除矛盾的成对漏字/多字误报、保留重复次数、严格比对编号/日期/状态词/代码缩进，区分主要差异与轻微目视提示（`uncertain_match`、`decorative_symbol`）；同时负责可选 5 维视觉复核结果解析与证据绑定校验。 |
| `comic_workbench/library.py` | 项目与作品 CRUD、参考图管理（上限 8MB，Pillow 校验格式与尺寸，支持 `appearance`/`style`/`composition` 用途及从已有已采用画稿一键复用）、统一废纸篓恢复与清空、极简设置管理（乐观锁版本号校验）。 |
| `comic_workbench/chat.py` | 流式构思讨论、创作意图管理与提炼（`get_intent`/`save_intent` 乐观锁版本历史/`restore_intent`/`extract_intent` 仅产出待确认建议不自动覆写）、两步整篇叙事试读（`run_narrative_review`/`get_narrative_review`，按分镜与意图指纹优先复用、过期原因追踪与并发防重入）、整篇成稿图片复核（`run_work_review`/`get_work_review`，按阅读顺序直接传入真实已采用画稿图并记录覆盖页/缺页/过期页，按分镜+意图+采用指纹防误复用）、审稿联动「带图发到讨论区」看图诊断（附带候选原图及本页分镜/核验问题，带跨页历史隔离防止他页问题串扰，持久化 `messages.meta_json` 附图元信息与一键动作方案）、发布文案方向讨论/候选打磨共创（`publication_context` 持久化 `publication_focus`，按主编+陌生读者视角讨论不扯回改分镜）、输入草稿与参考材料保存、首回合自动短标题、分镜生成（自动继承项目/全局默认页眉策略并注入已确认意图）/编辑/单页重写、通过 `chat.progress` SSE 实时推送讨论思考/创作意图提炼/分镜生成/单页分镜改写/整篇叙事试读/整篇成稿复核/发布文案生成阶段进度、发布文案多候选生成（支持 `instruction` / `record_in_chat` / `focus_option` 将用户要求与助手汇总写入会话流，自动带入讨论记录、参考材料、项目说明与已有候选并输出同源 `angle` 标题与正文）、手工追加候选与自由混搭选用。 |
| `comic_workbench/pipeline.py` | 支持按页独立并发与共享并发池的原生生产流水线：启动前冻结分镜/设置/参考图快照、同页互斥（`_busy_pages` 按页追踪 `status`/`stage`/`message` 并在单页完工、失败或跳过时即时释放并推送 `page_done`/`page_failed`/`skipped_uncertain`）、全站共享动态并发槽位（`_page_slot` 实时读取 `draw_concurrency` 1–4，满槽自动入队 `queued` 并随空位释放自动转 `running`）、每页独立工作目录与单页失败隔离（0 次调用绘图工具明确报错且不标 `uncertain`，批绘终态随 `job.finished.page_errors` 透传部分失败详情）、默认跳过已有当前分镜最新候选的页、轻量盲读文字核验、按勾选问题定向修订、带说明干净重画（不沿用破损旧图）、可选 AI 看图润色定位指令、可选 5 维视觉复核与仅针对明确文字差异的单次自动修复、候选采用、支持单任务（含排队中任务）独立取消与重启中断恢复。 |
| `comic_workbench/export.py` | 固定采用版本快照与内容指纹计算；生成包含当前采用画稿、分镜原稿、发布文案候选与选用状态、核验记录的 ZIP 包。 |
| `comic_workbench/runtime.py` | 无凭据的运行与构建身份（`content_digest` 覆盖 `comic_workbench/`、`assets/` 与非测试 `scripts/`），供启动器与界面核对运行副本。 |
| `comic_workbench/app.py` | 薄应用门面 `WorkbenchApp`，组装 `Database`、后台适配器、`LibraryService`、`ChatService`、`ExportService`、`ProductionPipeline` 与事件回调，提供作品详情聚合视图（含 `header_defaults`、`intent`、`narrative_review`、`work_review`、`active_jobs`、`busy_pages`、兼容字段 `active_job` 与按任务路由的 `pending_interactions`）与安全退出检查。 |
| `comic_workbench/sse.py` | 线程安全 `SSEHub`，管理订阅队列、心跳与关闭哨兵，向浏览器实时推送流式回复（`chat.delta`）、讨论/分镜实时阶段进度（`chat.progress`）、绘图任务进度（`job.progress`）、候选返回与状态变更。 |
| `comic_workbench/server.py` | 多线程回环 `WorkbenchServer` / `WorkbenchHandler`：严格校验 `127.0.0.1` Host、Origin、Bearer 令牌与 CSP，提供静态资源白名单、REST API 与 `GET /api/events` SSE 长连接。 |

### 前端与启动资源（`assets/` 与 `scripts/`）

| 位置 | 职责 |
|---|---|
| `assets/index.html`、`assets/style.css` | 暖白三栏 + 窄屏抽屉界面骨架与样式，无内联脚本与内联样式。 |
| `assets/js/api.js` | 鉴权 REST 请求、SSE 流解析、文件下载、鉴权图片加载与安全 DOM 构建辅助函数 `el()` / `clear()`（严禁 `innerHTML`）。 |
| `assets/js/markdown.js` | 零依赖安全 Markdown 渲染器（用于讨论区实时流式回复与历史消息）：支持标题、段落、引用、有序/无序列表、围栏代码块、行内代码、加粗/斜体与仅限 `http/https` 的安全外链，全部通过原生 DOM 节点构建。 |
| `assets/js/sidebar.js` | 侧栏作品目录、项目折叠、上下文操作菜单、项目/作品对话框（含项目默认主/副标题显示配置）与废纸篓管理。 |
| `assets/js/chat.js` | 流式构思讨论消息流、顶部可选「创作意图」抽屉 `#intentDrawer`（支持从讨论提炼待核对建议且绝不自动覆盖已确认意图、手动编辑与乐观锁保存、历史版本一键恢复与切作品重置）、`prefillSuggestion()` 供叙事试读与成稿复核一键回填讨论建议、讨论框上方持久实时进度条 `#chatActivityBar`（消费 `chat.progress` 展示讨论首字前思考、创作意图提炼、生成分镜、单页分镜改写与左侧发布文案整理的实时阶段与已用秒数）、发布文案共创轻提示条 `#composerPubHint`（支持「去讨论区聊方向」与候选「发到讨论区打磨」，不改写输入框草稿、与画稿附件互斥、支持打磨模式免填直发并渲染用户气泡标签）、有分镜后显示的「整理发布文案」按钮 `#generatePublicationBtn`（携带当前输入 `instruction`、`record_in_chat: true`、右侧写作要求与可选 `focus_option` 直接落稿，乐观上屏用户气泡并立即清空输入框与草稿，驱动左右双边进度并按 `workId` 隔离互斥锁防跨作品锁死）、讨论输入框自适应宽度模型与推理深度快捷下拉（`field-sizing: content` + 回退宽度、串行 `PUT /api/settings` 持久化、`409` 自动刷新重试、失败回滚、提交前 `await` 防竞态，与「创作设置」双向同步，并按空闲/运行中区分提示生效范围）、审稿联动附带画稿缩略图预览与按页即时解锁的一键动作卡（「可执行修改方案」三选一执行）、输入草稿自动保存、本篇参考材料与参考图抽屉（含保存中/上传中按钮态）、多任务审批路由（`job_id`）与右侧工作区顶部单行任务总览 `#activeJobBanner`（随单页完工/失败实时缩减 `剩余 K/N 页`，含冻结模型·推理深度胶囊与单任务「停止」）。 |
| `assets/js/storyboard.js` | 分镜与文案编辑器（单篇上限 16 页，分层展开设计：默认展示「漫画抬头与整体风格」主信息与每页整页概览，页眉显示与页脚收纳至卡片底部动态摘要抽屉 `.sb-sub-drawer`，正文页隐藏附页页码标签，每页分格与单页重写收纳至默认折叠的一层抽屉 `.sb-panels-drawer` 并附格数/对白/屏幕字摘要、顶部「展开/收起全部分格」一键切换、同作品跨编辑/保存/SSE 刷新记住展开态、手动新建与新增页自动展开、切作品复位；正文 `1/N` 与附页独立编号、空白分镜继承 `header_defaults`、已采用或过期页附局部改稿不影响他页的白话提示）、保存分镜（含「保存中…」按钮态）、顶部「整篇叙事试读」按钮（未保存修改自动先存、消费 `chat.progress` 展示两步盲读→编辑审查实时进度条、渲染 `.review-card` 独立展示叙事连贯与意图一致胶囊、可折叠 8 项陌生读者盲读反馈、0–3 条高价值问题支持「定位分镜」「发到讨论区」「按建议重写单页」，以及复用/重新试读/忽略/过期提醒）、`focusPage(pk)` 供画稿区直达目标页、单页重写（对应卡片分格抽屉外侧上方渲染常驻 `.page-live-bar` 与秒表，消费 `chat.progress` 就地更新阶段文案且按钮显示「改写中…」）、每页状态标记与精准勾选绘制（「仅选待绘」「全选/取消全选」「绘制选中页」仅受所选页忙碌态约束）及按页解锁的单页「绘制此页」直画。 |
| `assets/js/gallery.js` | 顶部粘性 `.gallery-toolbar`（提供「逐页审阅 / 连贯预览」视图模式切换、`已采用 M / N 页` 进度胶囊、「整篇成稿复核」按钮与「一键采用全部」按钮：无差异/过期页直接调用 `POST /api/works/:id/pages/adopt-all` 批量采用，存在文字核验待确认或分镜过期页时先弹窗逐页列出原因再决定是否仍然全部采用）；「连贯预览」模式（`data-reader-view="1"`）模拟普通读者连续阅读体验，顶部 `.reader-nav` 汇总总页数/已采用/缺页/未采用/过期状态并提供全篇快捷定位按钮，按阅读顺序优先展示已采用画稿图（点击开大图灯箱）并支持多候选页就地切换版本对比、清晰标注「已采用 · 版本 X」或「对比预览 · 版本 Y」、缺页占位与过期横幅，以及「去逐页审阅」和「去改分镜」快捷跳转；「整篇成稿复核」（消费 `chat.progress` `work_review` 渲染 `.page-live-bar`，在两种视图模式均可见 `.review-card`，独立呈现总体/叙事/意图/视觉一致性胶囊与真实图片核查覆盖范围，明确标明未采用/缺页与过期页，支持「定位画稿」「去改分镜」「发到讨论区」、优先复用与「重新复核」/「收起」及过期横幅）；「逐页审阅」模式保留全部卡片契约、按页忙碌阶段胶囊与专属 `.page-live-bar`、首次采用且无参考图时的顶部「一键加入角色参考图」轻提示条、候选版本原地切换与滚动锚点保持、以及默认折叠的「人工核对与手动修订」抽屉。 |
| `assets/js/publication.js` | 发布文案多候选生成（消费 `chat.progress` 在要求卡内就地更新 `.page-live-bar` 实时阶段、当前模型·推理深度胶囊与已用秒数，支持右侧直接生成与左侧 `beginExternalGenerate`/`endExternalGenerate` 双边同步进度，全部异步忙碌态按 `workId` 隔离并在切作品时清理计时器）、与讨论区双向共创（「去讨论区聊方向」按钮、每条候选的「发到讨论区打磨」按钮与 `getRequirementsDraft()`）、标题与正文同源 `angle` 角度胶囊及「选用同角度成套」一键配对（保留当前已选标签，仍可随时自由混搭）、一键「手动改写」（填入对应分区输入框并自动聚焦，含分区「保存中…」态）与组合预览复制。 |
| `assets/js/settings.js` | 本机 Codex 连接检测、简洁模型名下拉（不拼接长说明）、纯英文推理深度选择（`low` / `medium` / `high (recommended)` / `xhigh`，默认 `high`；盲读核文字固定 `medium`）、与讨论输入框的设置双向同步、多页并行绘制数量（1–4，默认 3）、新建主题默认主/副标题显示方式、系统/个人默认说明（附漫画画风写法提示）、深度复核与明确文字差异自动修复开关、运行详情展示。 |
| `assets/js/app.js` | 顶层应用协调器，统一连接 SSE 并向 `chat` / `storyboard` / `gallery` / `publication` 四端分发 `chat.progress`、派发任务事件、接线分镜与画稿的「发到讨论区」(`chat.prefillSuggestion`) 与「去改分镜」(`switchTab('storyboard', true)` + `storyboard.focusPage`)、协调讨论区与发布文案双向切换、管理窄屏视图切换、ZIP 导出防连点（「导出中…」）与安全退出。 |
| `assets/desktop_launcher.m`、`assets/launch.command` | 可选 macOS `.app` 原生 Cocoa 启动器源码与壳层启动脚本。 |
| `scripts/` | `start.sh`（跨平台一键启动脚本）、`comic_studio.py`（兼容 CLI 脚本）、`package_desktop.py`（macOS 隔离打包器）、`test_all.py`（8 组离线回归总入口）。 |

## 数据流与创作流水线

```mermaid
flowchart LR
    UI["浏览器零构建 ES Modules (9 模块)"] <-->|Bearer REST + SSE| HTTP["server.py + sse.py"]
    HTTP --> APP["app.py · WorkbenchApp"]
    APP --> LIB["library.py"]
    APP --> CHAT["chat.py"]
    APP --> PIPE["pipeline.py"]
    APP --> EXP["export.py"]
    PIPE --> TC["text_check.py"]
    CHAT --> BE["backend.py -> codex.py"]
    PIPE --> BE
    LIB --> DB[("SQLite · workbench.sqlite3")]
    CHAT --> DB
    PIPE --> DB
    EXP --> DB
```

多页并行原生绘制、独立盲读核验与审阅修订闭环：

```mermaid
flowchart LR
    A["冻结分镜、设置与参考图快照 (默认跳过已有最新候选页)"] --> B["多页并行原生整页绘制 (1-4 并发 · 独立页目录 · 失败隔离)"]
    B --> C["独立盲读画面文字 (不提供正确文案)"]
    C --> D["程序比对原稿并分级标出差异与轻微提示"]
    D --> E{"开启 5 维视觉复核?"}
    E -->|"否，默认"| G{"开启自动修复且存在明确文字差异且预算允许?"}
    E -->|"是"| F["执行 5 维视觉深度复核 (含物理常识与无参考图修正)"]
    F --> G
    G -->|"否，默认"| I["实时推送候选与核验结果供用户审阅"]
    G -->|"是"| H["单次自动定向修订并重新核验 (仅限明确文字差异)"]
    H --> I
    I -->|"设为采用"| J["更新当前采用版本"]
    I -->|"按勾选微调 / 带说明干净重画 (可选 AI 看图润色定位)"| K["发起定向修订或无旧图干净重画 (失败保留勾选并支持重试)"]
    I -->|"发到讨论区诊断"| L["带图讨论定位根因并生成一键动作卡"]
    L --> K
    K --> C
```

### 多页并发、物理常识三层防线与审稿讨论联动

- **按页独立并发、共享并发池、单页即时解锁与失败隔离**：`pipeline.py` 将任务锁细化为同页互斥（`_busy_pages` 按页记录 `status`/`stage`/`message`）+ 全站共享动态并发槽位（`_page_slot`），不同页面或不同作品可随时并发发起绘制、修订、重画与补核对，不再相互锁死；所有任务共享设置中的 `draw_concurrency`（1–4，默认 3，运行时修改即时生效），超出并发上限的新页任务自动入队（`queued`）并在空位释放时自动切回 `running`。多页批绘使用 `ThreadPoolExecutor(max_workers=min(len(runnable), 4))` 配合 `_page_slot` 门控与独立页工作目录 `works/<work_id>/jobs/<job_id>/pages/<page_key>/`，单页失败不拖垮其余页面；任意单页完成、失败或因 `uncertain` 跳过时立即释放 `_busy_pages` 并推送 `page_done`/`page_failed`/`skipped_uncertain`，终态随 `job.finished.page_errors` 透传部分失败页错误；任意活跃或排队任务均可独立调用 `POST /api/jobs/:jid/cancel` 停止而不影响其他页。`GET /api/works/:id` 聚合返回 `active_jobs` 与 `busy_pages`（并保留向后兼容字段 `active_job`），前端按页粒度即时解锁画稿卡、分镜按钮与讨论区一键动作卡，在每张忙碌页卡片内展示专属 `.page-live-bar`（随真实阶段切换前缀与顶部胶囊、刷新继承当前进度、原地更新不跳滚动条、单页完结/失败立即隐藏红条并落地持久 `.page-error-box`），并在右侧工作区顶部保留随剩余页动态缩减的单行总览 `#activeJobBanner`。
- **跳过最新候选与自动修复收敛**：`start_draw` 未显式指定 `page_keys` 时，自动跳过已有对应当前分镜 `manuscript_sha256` 的就绪候选或已采用候选的页面；前端分镜页默认仅勾选「待绘制」与「分镜已改，待重画」页面，并提供「仅选待绘」「全选/取消全选」与单页「绘制此页」直画。自动修复收敛为**仅针对盲读确认的明确文字差异**（`text_check.decision == "differ"` 且排除 `uncertain` 项），视觉复核建议统一留待人工审阅，避免在无文字问题时盲目二次重绘。
- **盲读核对契约 `contract: 3` 消歧增强、旁白跨区匹配与说话人降噪**：`text_check.py` 引入空格视觉续行合并、分格号单调顺延校正、位置偏差（`panel_mismatch`）显式归类与矛盾的成对漏字/多字消除，并将核验契约升级为 `contract: 3`（自动触发旧契约核验失效，防止复用旧结论）。针对 `panel == 0` 页眉区支持 `title`/`subtitle` 区域双向兼容与折行防误吞保护；针对无说话人的旁白/字幕（`role == "dialogue"` 且 `speaker == ""`），允许跨 `dialogue`/`screen`/`interface`/`diagram`/`footer` 区域匹配并在同 `object_id` 连续块间合并视觉折行；针对说话人归属校验，仅在画面气泡前缀显式写出错误说话人、或盲读返回的 `speaker` 属于本页已知角色名且不匹配时才报 `speaker` 差异，避免盲读模型臆造「店主」「男生」等泛称引发误报。
- **物理常识与器物结构三层防线**：
  1. **分镜可画性规范**：`storyboard_prompt` 与 `page_rewrite_prompt` 注入单格瞬时定格、单面屏/空白顶盖背面、机身侧边接口、跨格道具场景一致性与对白站位顺序约束；
  2. **2D 漫画插画媒介约束、绘制正向约束与带说明干净重画**：`full_page_draw_prompt` 与 `targeted_revision_prompt` 明确锁定 2D 手绘漫画/知识插画媒介（防止模型跑偏为真人实拍摄影或 3D 渲染），并强化正向器物结构、人体比例/五官/肢体自然度与空间关系描述；遇到顽固透视/双屏/接口错位时，支持通过 `redraw_page(..., note, refine_prompt, source_candidate_id)` 发起**带说明干净重画**（仅附冻结参考图，绝不传入破损旧图）；定向修订与带说明重画均可选开启 `refine_prompt`，先经只读 `review` 阶段看当前画稿产出结构化正向定位指令（`REVISION_REFINE_SCHEMA`），解析异常时安全降级沿用原说明，`policy_violation` 则严格中断；
  3. **5 维视觉复核强化、微瑕降噪与无参考图修正**：`visual_review_prompt` 明确要求核查双屏/反面显示、接口错插、手指穿模、人体比例自然度、跨格道具泄漏与真人摄影风跑偏，同时指示仅报告清晰影响观感或理解的结构性缺陷、忽略不影响阅读的细微笔触/噪点瑕疵以降低误报噪音；未附外部参考图时传入 `has_references=False`，指示 `reference` 维度仅对照分镜角色与场景设定评估，避免因缺参考图误判 `uncertain`。
- **审稿联动「带图发到讨论区」、跨页历史隔离与一键动作卡**：画稿卡点击「发到讨论区诊断」后，`chat.js` 将候选缩略图挂载到输入区，发送时携带 `candidate_id` 与 `page_key` 调用 `POST /api/works/:id/messages`。`chat.py` 校验同作品候选及文件完整性，将候选原图、本页分镜与已发现核验问题送入 `discussion` 阶段，并对历史消息做跨页隔离（标注或过滤其他页面的诊断上下文，避免第 1 页的绘图问题串扰第 2 页诊断）；助手自然语言回复末尾可附 `[[ACTION: {...}]]` 动作标记（流式渲染时自动隐藏），后端提取并持久化到 `messages.meta_json`，前端在回复下渲染一键动作卡（按方案微调此页 / 更新本页分镜并重画 / 不改分镜，带说明干净重画；其中「更新本页分镜并重画」在重写单页分镜后直接发起不带重复 `note` 的干净重画，避免新分镜与长说明指令相互冲突）。
- **按阶段推理深度策略与讨论框快捷切换**：全局设置支持 `reasoning_effort`（纯英文档位 `low` / `medium` / `high (recommended)` / `xhigh`，默认 `high`），在讨论、分镜、绘图与 5 维视觉复核阶段生效；轻量盲读核文字固定保持 `medium` 档以兼顾准确与速度。讨论输入框内置自适应宽度的模型与推理深度快捷下拉，与「创作设置」弹窗保持双向实时同步，并在发送讨论、生成分镜或执行动作卡前等待设置保存落库，避免竞态；任务运行中仍可随时切换配置，正在运行的任务沿用启动时冻结的快照配置，新发起的任务立即按新配置生效，前端通过明确提示与任务配置胶囊标明生效边界。
- **三级页眉显示策略与兼容回落**：主标题显示（`first_page` / `every_page` / `none`）与副标题显示（`page_override` / `first_both` / `global_only` / `none`）按「项目设置覆盖（非空） > 全局创作设置 > 系统默认（`first_page` / `page_override`）」解析，通过 `GET /api/works/:id` 的 `header_defaults` 提供给前端空白分镜并在生成分镜时自动写入；单作品分镜可随时调整，历史缺失字段的旧分镜安全回落 `every_page` / `page_override`。绘图提示词与 `extract_page_text_requirements` 严格共用同一套页眉判定规则，避免“画面按设定不印标题，盲读却报漏字”。
- **画稿审阅默认折叠抽屉、参考图轻提示与滚动锚定**：`gallery.js` 卡片默认常显抬头状态、版本条、画稿图、主操作栏、一行摘要（含文字/视觉问题计数）与错误重试区，将逐条核验勾选清单、5 维复核卡与手动修订区收纳至默认折叠的 `<details class="review-drawer">`（按 `page_key` 记忆手动展开/收起并在失败、已勾选或已填说明时自动展开，切作品复位）。当作品及所属项目均未设置参考图且至少有 1 页已采用时，画稿区顶部展示柔和非侵入的「一键加入角色参考图」轻提示条（支持一键将已采用页加入外观参考图或按作品记住「暂不需要」），并与卡片列表分开原地同步；切换候选版本或刷新卡片时原地替换单页节点、继承上一帧图片占位尺寸并基于视口相对偏移恢复滚动锚点，减少切版跳动与闪烁。

## SQLite 14 表与本地文件布局

默认数据根目录按操作系统区分（可通过 `COMIC_DATA_ROOT` 或命令行位置参数覆盖）：

- **macOS**：`~/Library/Application Support/ComicWorkbench/`
- **Linux / WSL2**：`${XDG_DATA_HOME:-~/.local/share}/ComicWorkbench/`

| 表名 | 职责 |
|---|---|
| `schema_meta` | 记录 `schema_version = 1`，启动时校验并拒绝非空旧版 0.8.x 数据库静默覆盖。 |
| `settings` | 极简创作设置（Codex 路径、模型、推理深度 `reasoning_effort`、多页并行绘制数量 `draw_concurrency` 1–4、系统默认与个人默认说明、5 维视觉复核与明确文字差异自动修复开关）及乐观锁版本号。 |
| `projects` | 项目名称、说明、系列共用设定（角色、配色画风、文字风格、默认附页与文案候选数）及废纸篓删除时间。 |
| `reference_images` | 归属项目或单篇的参考图元数据、用途（`appearance`/`style`/`composition`）、相对路径、SHA-256 与来源追踪。 |
| `works` | 作品标题、所属项目、本篇参考材料、输入框草稿、当前生效分镜版本（`active_storyboard_rev`）、当前生效创作意图版本（`active_intent_rev`，旧 1.0 库无损增量补列）、废纸篓删除状态与随项目删除标记。 |
| `messages` | 每篇作品的讨论消息流（`user` / `assistant` / `system`），含无损增量列 `meta_json`（存储附带画稿元信息与助手结构化修改方案；旧 1.0 库启动时自动 `ALTER TABLE` 补列，保持 `schema_version = 1`）。 |
| `storyboards` | 作品分镜修订历史（`revision`、`spec_json`、`content_sha256`）。 |
| `work_intents` | 作品创作意图修订历史（`revision`、`source`：`manual`/`extract_confirmed`/`restore`、`intent_json`、`content_sha256`、`created_at`）。 |
| `work_reviews` | 整篇审查记录（`kind`：`narrative` 分镜叙事试读 / `finished` 整篇成稿图片复核），绑定 `storyboard_rev`/`storyboard_sha256`、`intent_rev`/`intent_sha256`、`adopted_fingerprint`，存储盲读/覆盖范围（`blind_read_json`）与编辑审查结论（`editorial_json`）。 |
| `pages` | 每页身份（`page_key`）、正文/附页角色（`main`/`appendix`）、排序与当前采用候选指针。 |
| `candidates` | 每次生成或修订的画稿候选，绑定 `storyboard_rev`、`manuscript_sha256`、`prompt_sha256`、`image_sha256`、盲读比对结果 `text_check_json` 与可选复核 `review_json`。 |
| `jobs` | 绘制、修订、重绘与补核验任务快照、状态、幂等 `request_id` 与错误信息。 |
| `calls` | 每次后台调用账本：阶段、状态、实际绘图次数 `image_attempts`、不确定标记 `uncertain` 与调用指纹。 |
| `publications` | 每篇作品的发布文案要求、标题/正文/标签多候选、当前自由混搭选择与绑定内容指纹。 |

数据目录内部文件结构：

```text
<数据根目录>/
  workbench.sqlite3          # 唯一结构化权威状态
  .studio.lock               # 单实例文件锁
  .studio-session.json       # 当前回环会话地址与随机令牌（0600，退出自动清理）
  .workbench.log             # 桌面启动器日志（可选）
  references/<owner_type>/<owner_id>/<sha256>.png           # 规范化后的 PNG 参考图（owner_type 为 project 或 work）
  works/<work_id>/candidates/<candidate_id>.png             # 各页候选画稿文件（统一存为 PNG）
  works/<work_id>/jobs/<job_id>/pages/<page_key>/           # 并行绘制期间每页独立临时工作目录
```

## REST API 与 SSE 实时推送

所有 `/api/*` 请求必须携带 `Authorization: Bearer <token>`，并校验 `Host` 与 `Origin` 为本机回环地址；静态页面下发严格 CSP（禁止内联脚本、内联样式与外域请求）。

- **运行与设置**：`GET /api/runtime`、`GET /api/connection`、`GET /api/settings`、`PUT /api/settings`（含 `reasoning_effort` 四档校验、`draw_concurrency` 1–4 校验与乐观锁）、`POST /api/shutdown`、`GET /api/events`（SSE）。
- **项目、作品、参考图与废纸篓**：`GET /api/library`、`POST/PATCH/DELETE /api/projects[/:id]`、`POST/PATCH/DELETE /api/works[/:id]`、`GET /api/works/:id`、`PUT /api/works/:id/draft`、`PUT /api/works/:id/materials`、`POST/DELETE /api/(projects|works)/:id/references[/:refId]`、`GET /api/references/:refId/image`、`GET /api/trash`、`POST /api/trash/restore`、`POST /api/trash/empty`。
- **讨论、创作意图、分镜、整篇审查与发布文案**：`POST /api/works/:id/messages`（可选附带 `images` 讨论图片、`candidate_id` / `page_key` 发起带图诊断，或附带 `publication_context` 进入发布方向/候选打磨讨论模式）、`GET /api/works/:id/chat-images/:imgId`、`PUT /api/works/:id/intent`（乐观锁保存确认版本）、`POST /api/works/:id/intent/extract`（提炼待确认候选建议，不自动覆盖）、`POST /api/works/:id/intent/restore`（恢复指定历史版本）、`POST /api/works/:id/storyboard/generate`、`PUT /api/works/:id/storyboard`、`POST /api/works/:id/storyboard/pages/:pk/rewrite`、`POST /api/works/:id/narrative-review/run`（两步分镜叙事试读，支持 `{ force }` 复用或重跑）、`POST /api/works/:id/work-review/run`（基于真实已采用画稿图的整篇成稿复核，支持 `{ force }` 复用或重跑）、`POST /api/works/:id/publication/generate`（支持 `requirements`、`instruction`、`record_in_chat` 与 `focus_option`）、`POST /api/works/:id/publication/options`、`PUT /api/works/:id/publication/selection`。
- **绘制、核验、任务与导出**：`POST /api/works/:id/draw`（支持 `page_keys` 精准绘制，留空则默认跳过已有最新候选页）、`POST /api/works/:id/pages/:pk/revise`（可选 `refine_prompt`）、`POST /api/works/:id/pages/:pk/redraw`（可选 `note` / `refine_prompt` / `source_candidate_id` 实现带说明干净重画）、`POST /api/works/:id/pages/:pk/adopt`、`POST /api/works/:id/pages/adopt-all`（单事务批量采用多页当前预览候选）、`POST /api/works/:id/candidates/:cid/check`、`GET /api/works/:id/candidates/:cid/image`、`POST /api/jobs/:jid/cancel`、`POST /api/jobs/:jid/respond`、`GET /api/works/:id/export?fingerprint=...`。
- **主要 SSE 事件（`GET /api/events`）**：
  - 讨论、意图、分镜与审查：`chat.delta`（流式回复分片）、`chat.progress`（讨论首字前思考 / 创作意图提炼 / 分镜生成 / 单页分镜改写 / 整篇叙事试读 / 整篇成稿复核 / 发布文案生成实时阶段进度）、`chat.done`（回复落库与自动短标题）、`intent.updated`（创作意图版本确认或恢复）、`storyboard.updated`（分镜修订与过期页通知）、`review.updated`（整篇叙事试读或整篇成稿复核结果更新）、`publication.updated`（发布文案更新）；
  - 绘制与审阅：`job.started` / `job.progress` / `job.finished`（按任务与页粒度推送排队、绘制、核验、看图润色及终态）、`job.interaction` / `job.interaction_resolved`（交互审批路由）、`candidate.created` / `candidate.checked` / `page.adopted`（画稿候选返回、盲读/复核结果与采用变更）；
  - 目录与同步兜底：`library.updated`（项目/作品/参考图/废纸篓变动）、`sync.required`（慢消费者队列满时通知前端全量重新同步）。

## 安全防护、失败恢复与打包隔离

- **阶段命令防护**：非绘图阶段以 `read-only` 沙箱运行并监控工具调用；绘图阶段仅允许图片生成与安全只读准备命令，自动拦截越权终端命令、文件改写与编写排版代码（如 `.py`/`.swift` 排字脚本）的行为，并返回白话原因，保留已有产物不自动盲目重试。
- **核验防复用**：盲读与深度复核结果严格绑定 `image_sha256`、`manuscript_sha256` 与契约版本（当前 `contract: 3`）；新图片或修改分镜文案后，旧核验结论自动失效，界面明确标出过期提示。
- **预算与失败恢复**：所有已触发的绘图尝试均记入 `calls` 账本，取消、恢复或重启不抹去成本；若模型本轮 0 次调用绘图工具且未生成图片，明确报错「助手本轮未调用绘图工具，没有生成图片」且记 `image_attempts=0, uncertain=0`（不误标为未确认绘图调用）；仅在实际触发过绘图但结果不明时才标记 `uncertain` 并跳过自动批绘，避免盲目重画。多页并行绘制中单页失败不影响其余页面交付，失败页卡片即时解除锁定并持久化保留 `.page-error-box` 与技术详情（整批以 `completed` 结束时不清空）；定向修订或带说明重画失败时，前端在对应页卡保留用户勾选的问题和修改说明，提供「重试本次修订」/「重试本次重画」按钮与可折叠技术详情。服务重启会将未完任务标为中断，不自动重放。
- **单实例与安全退出**：存在进行中的绘制或核验任务时，`POST /api/shutdown` 返回 `409` 拒绝退出；启动器发现同一作品库已被另一构建占用时拒绝误连。
- **隔离打包与测试**：`scripts/package_desktop.py` 从隔离临时副本构建 macOS `.app`、写入 `build-info.json`（含 `content_sha256`）并执行 ad-hoc 严格签名，默认绝不改动仓库根目录软链接。离线回归（`scripts/test_all.py`）与 Playwright 合成回归（`tests/browser/`）全部使用临时目录与替身后台，零真实模型调用。
