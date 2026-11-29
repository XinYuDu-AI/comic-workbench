# 漫画工作台 / Comic Workbench

简体中文 | [English](README.en.md)

[![CI](https://github.com/XinYuDu-AI/comic-workbench/actions/workflows/ci.yml/badge.svg)](https://github.com/XinYuDu-AI/comic-workbench/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

本地优先的知识漫画创作工作台（v1.0.1）。走**原生整页绘制**路线：浏览器负责讨论构思、分镜与文案编辑、逐页审阅与发布交付，本机 Codex CLI 负责对话、分镜、原生整页绘制与独立盲读字核验，程序负责项目共享设定、参考图与候选历史、盲读差异比对、命令防护、预算保护与固定快照 ZIP 导出。

面向不写代码的创作者设计——零前端构建步骤、零外部 API Key 计费，直接沿用本机已登录的 ChatGPT 订阅版 Codex CLI；全部数据以 SQLite + 本地文件保存在你自己的电脑上。

## 核心特性

- **三步原生创作流**：
  1. **讨论构思**：与创作助手多轮讨论选题与叙事，支持实时流式 Markdown 渲染（标题、列表、引用、代码块与安全链接）以及草稿自动保存。
  2. **可编辑分镜与文案确认**：一键生成或逐页编辑分镜、对白与屏幕文字，支持单页重写；正文（`1/N`）与总结附页独立编号，分镜与原稿是文字和页码的唯一权威。
  3. **逐页原生绘制与审阅**：冻结分镜与参考图快照后逐页整页出图并实时推送；不做程序叠字，文字直接画在画面中，靠盲读核验与定向修订打磨准确。
- **独立盲读核验 + 分级白话差异界面**：
  - 在**不提供正确文案**的前提下先由模型独立抄录画面文字，再由程序与分镜原稿逐项比对（覆盖中文、代码、数字、标点与重复次数）。
  - 区分主要差异（疑似漏字、文字差异、多出文字、说话人/状态词/顺序有误、字迹不清）与可折叠的**轻微提示**（字形/标点目视确认、常见界面装饰符号），避免告警噪音。
  - 可按需在「创作设置」中开启 5 维视觉深度复核与单次自动定向修复。
- **命令防护与失败无损恢复**：
  - 按阶段收紧只读沙箱与能力策略，自动拦下越权的终端命令、文件修改或排版代码尝试，并以白话说明原因。
  - 修订失败时自动保留用户在页卡上勾选的问题与补充说明，支持页内一键「重试本次修订」。
- **多项目系列管理**：支持项目共享角色/画风/文字设定、项目与单篇参考图（支持角色外观/画风/构图用途，或从已采用画稿一键加入）、统一废纸篓恢复与清空。
- **发布文案混搭与固定快照导出**：标题、正文、标签分别生成多组候选并支持手工改写与自由混搭；点击「下载成品 ZIP」按内容指纹导出当前采用画稿、分镜原稿、发布文案与核验记录。
- **本地安全与无厂商锁定**：仅监听 `127.0.0.1` 回环地址，启用每会话随机 Bearer 令牌、Host/Origin 校验、严格 CSP 与零 `innerHTML` 安全 DOM 渲染；后端保留薄的 `ExecutionBackend` 协议便于扩展自定义适配器。

## 运行环境

- **操作系统**：原生支持 **macOS** 与 **Linux**；Windows 可通过 **WSL2** 运行（欢迎提交原生 Windows 适配 PR）。
- **Python**：Python **3.10+**，唯一运行依赖为 `Pillow>=10.0`（用于参考图与画稿格式/尺寸校验，不用于程序排字）。
- **本机 Codex CLI**：已安装并完成 ChatGPT 订阅登录（不引入额外 API Key 计费）。
- **Node.js**（仅开发/测试需要）：Node 18+ 运行离线前端单元测试，Node 20+ 运行 Playwright 真实浏览器回归。

## 快速开始

### 1. 克隆仓库

```sh
git clone https://github.com/XinYuDu-AI/comic-workbench.git
cd comic-workbench
```

### 2. 启动工作台（二选一）

**方式 A：一键启动脚本（推荐）**

自动探测 Python 3.10+、按需创建 `.venv` 并安装 `Pillow`，随后启动本地服务并在浏览器中打开：

```sh
./scripts/start.sh
```

> 传入 `--no-open` 可仅启动服务不自动拉起浏览器，传入目录路径可指定独立作品库，例如 `./scripts/start.sh /tmp/comic-demo`。

**方式 B：pip 可编辑安装**

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
comic-workbench --open
```

也可以直接通过模块入口运行：`python -m comic_workbench --open`。

### 3. 数据存储目录

所有作品、对话、分镜、参考图与画稿默认保存在系统本地数据目录，不会写入 Git 仓库：

| 平台 | 默认数据目录 |
|---|---|
| macOS | `~/Library/Application Support/ComicWorkbench` |
| Linux / WSL2 | `${XDG_DATA_HOME:-~/.local/share}/ComicWorkbench` |

可通过环境变量 `COMIC_DATA_ROOT` 或命令行位置参数覆盖为任意隔离目录（例如 `COMIC_DATA_ROOT=/tmp/my-comics comic-workbench --open`）。

## 可选：构建 macOS 桌面应用（`.app`）

在 macOS（需已安装 Xcode Command Line Tools）上，可将工作台打包为双击打开的独立 `.app` 应用包：

```sh
python scripts/package_desktop.py dist --install-root-link
```

打包器从隔离临时目录构建、写入源码摘要 `build-info.json` 并执行 ad-hoc 严格签名；不传 `--install-root-link` 时不会修改仓库根目录的 `漫画工作台.app` 软链接。

## 架构概览

后端由 `comic_workbench/` 下 17 个 Python 模块构成，前端由 `assets/` 下的零构建原生 HTML/CSS 与 9 个 ES Modules（`assets/js/*.js`）构成，前后端均遵守严格单向依赖 DAG：

```mermaid
flowchart TD
    CLI["cli.py / __main__.py · 本机入口与单实例锁"] --> SRV["server.py + sse.py · 回环 REST + SSE"]
    UI["浏览器零构建 ES Modules (9 模块含 markdown.js)"] <-->|Bearer 鉴权 REST + SSE| SRV
    SRV --> APP["app.py · WorkbenchApp"]
    APP --> LIB["library.py · 项目/作品/参考图/废纸篓/设置"]
    APP --> CHAT["chat.py · 流式讨论/分镜/发布文案"]
    APP --> PIPE["pipeline.py · 逐页绘制/盲读核验/修订"]
    APP --> EXP["export.py · 固定快照 ZIP 导出"]
    PIPE --> TC["text_check.py · 盲读比对与 5 维复核"]
    CHAT --> PR["prompts.py · 提示词与输出契约"]
    PIPE --> PR
    LIB --> DB["db.py + models.py · SQLite 12 表"]
    CHAT --> DB
    PIPE --> DB
    EXP --> DB
    CHAT --> BE["backend.py · ExecutionBackend"]
    PIPE --> BE
    BE --> CDX["codex.py · 本机 Codex 适配器与命令防护"]
```

完整模块说明、SQLite 12 表结构与 REST/SSE 接口清单见 [架构文档](docs/ARCHITECTURE.md)。

## 测试与开发

所有自动化测试均使用临时目录与合成替身后台，不修改用户作品库，不发起真实模型或绘图调用：

```sh
# 安装开发依赖（Pillow + ruff）
pip install -r requirements-dev.txt

# 运行全部 8 组离线回归套件（Python 单元测试 + Node 前端测试 + 打包校验）
PYTHONDONTWRITEBYTECODE=1 python -B scripts/test_all.py

# 代码规范检查
ruff check comic_workbench scripts tests
```

真实浏览器端到端回归（基于独立 Playwright Chromium 与合成后台）详见 [浏览器回归说明](tests/browser/README.md)。

## 文档导航

- [使用指南](docs/USER_GUIDE.md)：面向创作者的完整操作说明（讨论、分镜、盲读核验、修订恢复、发布文案与导出）。
- [架构文档](docs/ARCHITECTURE.md)：v1.0.1 目录布局、17 个 Python 模块与 9 个 JS 模块职责、SQLite 表结构与安全机制。
- [知识漫画创作原则](docs/CREATIVE_BRIEF.md)：可选的内容叙事与分镜设计参考（应用不会自动载入为系统提示词）。
- [贡献指南](CONTRIBUTING.md)：开发环境、架构约束、测试要求与自定义 `ExecutionBackend` 接入说明。
- [项目约束与工作规范](AGENTS.md)：面向协作者与编程助手的产品边界、流程质量与安全隔离规范。

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
