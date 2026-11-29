# 漫画工作台：v1.0.1 架构文档

本文记录「漫画工作台 / Comic Workbench」v1.0.1 的目录布局、前后端单向依赖边界、SQLite 12 表结构、REST + SSE 通信链路、命令防护与失败恢复机制，以及测试与桌面打包隔离规则。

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
| `comic_workbench/models.py` | 纯领域模型：设置默认值、项目共用设定、分镜校验（每篇 1–6 页）、正文（`1/N`）与附页独立编号、文字要求提取、稳定 JSON 与内容指纹。不依赖数据库、HTTP 或 AI。 |
| `comic_workbench/db.py` | SQLite 12 表结构、线程安全锁与嵌套事务（`BEGIN IMMEDIATE` / `SAVEPOINT`）、原子文件写入，以及旧版含 `workbench.json` 目录与非空旧版 0.8.x 数据库拒绝保护。 |
| `comic_workbench/backend.py` | 薄的 `ExecutionBackend` 抽象协议、`BackendRegistry` 注册表、`StagePolicy` 阶段能力策略、`ExecutionLimits`、`OutputGuard` 流式输出守卫、有界 JSON Schema 严格校验与异常定义；不绑定厂商实现。 |
| `comic_workbench/codex.py` | 内置本机 Codex App Server 适配器：CLI 探测、模型列表与连接检查、只读沙箱与阶段命令防护（拦截越权命令、文件修改与排版代码尝试）、流式事件、交互审批与图片结果交接；沿用 ChatGPT 订阅登录，拒绝 API Key 计费模式。 |
| `comic_workbench/prompts.py` | 讨论、首回合自动短标题、分镜生成/单页重写、原生整页绘图/按勾选修订、盲读字、可选 5 维视觉复核与发布文案的提示词和结构化输出契约。 |
| `comic_workbench/text_check.py` | 独立盲读（不含正确文案）结果解析与程序比对：视觉换行按同对象/同格合并、保留重复次数、严格比对编号/日期/状态词/代码缩进/说话人，区分主要差异与轻微目视提示（`uncertain_match`、`decorative_symbol`）；同时负责可选 5 维视觉复核结果解析与证据绑定校验。 |
| `comic_workbench/library.py` | 项目与作品 CRUD、参考图管理（上限 8MB，Pillow 校验格式与尺寸，支持 `appearance`/`style`/`composition` 用途及从已有已采用画稿一键复用）、统一废纸篓恢复与清空、极简设置管理（乐观锁版本号校验）。 |
| `comic_workbench/chat.py` | 流式构思讨论、输入草稿与参考材料保存、首回合自动短标题、分镜生成/编辑/单页重写、发布文案多候选生成、手工追加候选与自由混搭选用。 |
| `comic_workbench/pipeline.py` | 单机串行生产流水线：启动前冻结分镜/设置/参考图快照、逐页原生整页绘制、默认轻量盲读文字核验、按勾选问题定向修订、单页重绘、可选 5 维复核与单次自动修复、候选采用、取消与重启中断恢复。 |
| `comic_workbench/export.py` | 固定采用版本快照与内容指纹计算；生成包含当前采用画稿、分镜原稿、发布文案候选与选用状态、核验记录的 ZIP 包。 |
| `comic_workbench/runtime.py` | 无凭据的运行与构建身份（`content_digest` 覆盖 `comic_workbench/`、`assets/` 与非测试 `scripts/`），供启动器与界面核对运行副本。 |
| `comic_workbench/app.py` | 薄应用门面 `WorkbenchApp`，组装 `Database`、后台适配器、`LibraryService`、`ChatService`、`ExportService`、`ProductionPipeline` 与事件回调，提供作品详情聚合视图与安全退出检查。 |
| `comic_workbench/sse.py` | 线程安全 `SSEHub`，管理订阅队列、心跳与关闭哨兵，向浏览器实时推送流式回复、任务进度、候选返回与状态变更。 |
| `comic_workbench/server.py` | 多线程回环 `WorkbenchServer` / `WorkbenchHandler`：严格校验 `127.0.0.1` Host、Origin、Bearer 令牌与 CSP，提供静态资源白名单、REST API 与 `GET /api/events` SSE 长连接。 |

### 前端与启动资源（`assets/` 与 `scripts/`）

| 位置 | 职责 |
|---|---|
| `assets/index.html`、`assets/style.css` | 暖白三栏 + 窄屏抽屉界面骨架与样式，无内联脚本与内联样式。 |
| `assets/js/api.js` | 鉴权 REST 请求、SSE 流解析、文件下载、鉴权图片加载与安全 DOM 构建辅助函数 `el()` / `clear()`（严禁 `innerHTML`）。 |
| `assets/js/markdown.js` | 零依赖安全 Markdown 渲染器（用于讨论区实时流式回复与历史消息）：支持标题、段落、引用、有序/无序列表、围栏代码块、行内代码、加粗/斜体与仅限 `http/https` 的安全外链，全部通过原生 DOM 节点构建。 |
| `assets/js/sidebar.js` | 侧栏作品目录、项目折叠、上下文操作菜单、项目/作品对话框与废纸篓管理。 |
| `assets/js/chat.js` | 流式构思讨论消息流、输入草稿自动保存、本篇参考材料与参考图抽屉、审批交互与实时任务横幅。 |
| `assets/js/storyboard.js` | 分镜与文案编辑器（正文 `1/N` 与附页独立编号）、保存分镜、单页重写与触发绘制。 |
| `assets/js/gallery.js` | 逐页画稿卡片、候选版本切换、大图灯箱、分级盲读核验列表（主要差异与可折叠轻微提示）、可选 5 维复核展示、按勾选修订及修订失败后的意见保留与一键重试。 |
| `assets/js/publication.js` | 发布文案多候选生成、手工改写追加与标题/正文/标签自由混搭选用。 |
| `assets/js/settings.js` | 本机 Codex 连接检测、可用模型查询、系统/个人默认说明、深度复核开关与运行详情展示。 |
| `assets/js/app.js` | 顶层应用协调器，统一连接 SSE、派发事件、管理窄屏视图切换、ZIP 导出与安全退出。 |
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

逐页原生绘制、独立盲读核验与修订闭环：

```mermaid
flowchart LR
    A["冻结分镜、设置与参考图快照"] --> B["逐页原生整页绘制"]
    B --> C["独立盲读画面文字 (不提供正确文案)"]
    C --> D["程序比对原稿并分级标出差异与轻微提示"]
    D --> E{"开启 5 维视觉复核?"}
    E -->|否，默认| G{"开启自动修复且存在明确差异/需改且预算允许?"}
    E -->|是| F["执行 5 维视觉深度复核"]
    F --> G
    G -->|否，默认| I["实时推送候选与核验结果供用户审阅"]
    G -->|是| H["单次自动定向修订并重新核验"]
    H --> I
    I -->|设为采用| J["更新当前采用版本"]
    I -->|勾选问题并附说明| K["发起定向修订 (失败保留勾选并支持重试)"]
    K --> C
```

## SQLite 12 表与本地文件布局

默认数据根目录按操作系统区分（可通过 `COMIC_DATA_ROOT` 或命令行位置参数覆盖）：

- **macOS**：`~/Library/Application Support/ComicWorkbench/`
- **Linux / WSL2**：`${XDG_DATA_HOME:-~/.local/share}/ComicWorkbench/`

| 表名 | 职责 |
|---|---|
| `schema_meta` | 记录 v1.0 schema 版本号，启动时校验并拒绝非空旧版 0.8.x 数据库静默覆盖。 |
| `settings` | 极简创作设置（Codex 路径、模型、系统默认与个人默认说明、深度复核/自动修复开关）及乐观锁版本号。 |
| `projects` | 项目名称、说明、系列共用设定（角色、配色画风、文字风格、默认附页与文案候选数）及废纸篓删除时间。 |
| `reference_images` | 归属项目或单篇的参考图元数据、用途（`appearance`/`style`/`composition`）、相对路径、SHA-256 与来源追踪。 |
| `works` | 作品标题、所属项目、本篇参考材料、输入框草稿、当前生效分镜版本、废纸篓删除状态与随项目删除标记。 |
| `messages` | 每篇作品的讨论消息流（`user` / `assistant` / `system`）。 |
| `storyboards` | 作品分镜修订历史（`revision`、`spec_json`、`content_sha256`）。 |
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
  references/<owner_type>/<owner_id>/<sha256>.png  # 规范化后的 PNG 参考图（owner_type 为 project 或 work）
  works/<work_id>/candidates/<candidate_id>.png    # 各页候选画稿文件（统一存为 PNG）
```

## REST API 与 SSE 实时推送

所有 `/api/*` 请求必须携带 `Authorization: Bearer <token>`，并校验 `Host` 与 `Origin` 为本机回环地址；静态页面下发严格 CSP（禁止内联脚本、内联样式与外域请求）。

- **运行与设置**：`GET /api/runtime`、`GET /api/connection`、`GET /api/settings`、`PUT /api/settings`、`POST /api/shutdown`、`GET /api/events`（SSE）。
- **项目、作品、参考图与废纸篓**：`GET /api/library`、`POST/PATCH/DELETE /api/projects[/:id]`、`POST/PATCH/DELETE /api/works[/:id]`、`GET /api/works/:id`、`PUT /api/works/:id/draft`、`PUT /api/works/:id/materials`、`POST/DELETE /api/(projects|works)/:id/references[/:refId]`、`GET /api/references/:refId/image`、`GET /api/trash`、`POST /api/trash/restore`、`POST /api/trash/empty`。
- **讨论、分镜与发布文案**：`POST /api/works/:id/messages`、`POST /api/works/:id/storyboard/generate`、`PUT /api/works/:id/storyboard`、`POST /api/works/:id/storyboard/pages/:pk/rewrite`、`POST /api/works/:id/publication/generate`、`POST /api/works/:id/publication/options`、`PUT /api/works/:id/publication/selection`。
- **绘制、核验、任务与导出**：`POST /api/works/:id/draw`、`POST /api/works/:id/pages/:pk/revise`、`POST /api/works/:id/pages/:pk/redraw`、`POST /api/works/:id/pages/:pk/adopt`、`POST /api/works/:id/candidates/:cid/check`、`GET /api/works/:id/candidates/:cid/image`、`POST /api/jobs/:jid/cancel`、`POST /api/jobs/:jid/respond`、`GET /api/works/:id/export?fingerprint=...`。

## 安全防护、失败恢复与打包隔离

- **阶段命令防护**：非绘图阶段以 `read-only` 沙箱运行并监控工具调用；绘图阶段仅允许图片生成与安全只读准备命令，自动拦截越权终端命令、文件改写与编写排版代码（如 `.py`/`.swift` 排字脚本）的行为，并返回白话原因，保留已有产物不自动盲目重试。
- **核验防复用**：盲读与深度复核结果严格绑定 `image_sha256`、`manuscript_sha256` 与契约版本；新图片或修改分镜文案后，旧核验结论自动失效，界面明确标出过期提示。
- **预算与失败恢复**：所有已触发的绘图尝试均记入 `calls` 账本，取消、恢复或重启不抹去成本；绘图结果不明时标记 `uncertain` 并跳过自动批绘，避免盲目重画。修订任务失败时，前端在对应页卡保留用户勾选的问题和修改说明，提供「重试本次修订」按钮与可折叠技术详情。服务重启会将未完任务标为中断，不自动重放。
- **单实例与安全退出**：存在进行中的绘制或核验任务时，`POST /api/shutdown` 返回 `409` 拒绝退出；启动器发现同一作品库已被另一构建占用时拒绝误连。
- **隔离打包与测试**：`scripts/package_desktop.py` 从隔离临时副本构建 macOS `.app`、写入 `build-info.json`（含 `content_sha256`）并执行 ad-hoc 严格签名，默认绝不改动仓库根目录软链接。离线回归（`scripts/test_all.py`）与 Playwright 合成回归（`tests/browser/`）全部使用临时目录与替身后台，零真实模型调用。
