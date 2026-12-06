# 参与贡献 / Contributing to Comic Workbench

感谢关注和参与「漫画工作台 / Comic Workbench」开源开发！在提交 Issue 或 Pull Request 前，请先阅读本文档以及 [产品边界与规范](AGENTS.md) 和 [架构文档](docs/ARCHITECTURE.md)。

## 开发环境准备

需要 **Python 3.10+** 与 **Node.js 18+**（运行 Playwright 浏览器回归需要 Node.js 20+）：

```sh
git clone https://github.com/XinYuDu-AI/comic-workbench.git
cd comic-workbench

python3 -m venv .venv
source .venv/bin/activate
pip install -e .
pip install -r requirements-dev.txt
```

开发调试启动时，建议指定独立的临时数据目录，避免影响日常作品库：

```sh
comic-workbench --open /tmp/comic-workbench-dev
```

## 运行测试与代码检查

提交改动前请确保以下离线检查全部通过：

```sh
# 1. 全部 8 组固定离线回归套件（Python 单元测试 + Node 前端单测 + 打包校验）
PYTHONDONTWRITEBYTECODE=1 python -B scripts/test_all.py

# 2. Ruff 静态检查
ruff check comic_workbench scripts tests

# 3. Shell 启动脚本语法检查
bash -n scripts/start.sh
# macOS 上也可检查：
zsh -n assets/launch.command
```

如需运行 Playwright 真实浏览器合成 E2E 回归（独立 Chromium，无真实模型调用），请参阅 [tests/browser/README.md](tests/browser/README.md)。

## 必须遵守的架构约束

1. **严格单向依赖 DAG**：
   - Python 模块位于 `comic_workbench/`（17 个文件），不允许引入循环导入。
   - 前端模块位于 `assets/js/`（9 个 ES Modules：`api.js`、`markdown.js`、`sidebar.js`、`chat.js`、`storyboard.js`、`gallery.js`、`publication.js`、`settings.js`、`app.js`），保持 `app.js` 作为顶层协调器、`api.js` 和 `markdown.js` 作为底层基础模块的单向依赖。
2. **零构建前端与严格 CSP**：
   - 前端必须是原生 ES Modules，不引入打包器、第三方框架或外部 CDN。
   - 严禁使用 `innerHTML`、`outerHTML`、`insertAdjacentHTML`、`document.write`、`eval`、`new Function`、内联 `<script>`/`<style>`、HTML `style=` 属性或 `setAttribute('style', ...)`；常规样式应通过 `assets/style.css` 类名或 `data-*` 属性控制，所有 DOM 节点统一通过 `document.createElement` / `assets/js/api.js` 提供的 `el()` 安全构建。
3. **Python 3.10+ 兼容**：
   - 避免仅在 3.11+ / 3.12+ 可用的标准库或语法特性（如 `datetime.UTC` 请使用 `datetime.timezone.utc`，`type` 语句请使用常规类型注解）。
   - `requirements.txt` 保持最小依赖（目前仅 `Pillow>=10.0`）。
4. **面向非程序员的白话中文交互**：
   - 界面文案、进度提示、错误原因与下一步建议应使用自然清晰的简体中文，不暴露原始 JSON、坐标或晦涩内部编号。
5. **隔离与零真实计费测试**：
   - 所有自动化测试必须使用 `tempfile.TemporaryDirectory` 等临时目录，绝不读写用户真实数据目录，绝不发起真实模型或绘图 API 调用。
   - 不要将任何作品内容、会话令牌、日志或 `.app` 构建产物提交到 Git。

## 扩展执行后台（`ExecutionBackend`）

工作台默认仅内置本机 Codex CLI 适配器（`comic_workbench/codex.py`），同时在 `comic_workbench/backend.py` 中保留了薄的 `ExecutionBackend` 协议与 `BackendRegistry`：

```python
class ExecutionBackend(Protocol):
    def probe(self) -> dict: ...
    def start(self, request: ExecutionRequest, on_event: Callable[[dict], None]) -> ExecutionResult: ...
    def respond(self, task_id: str, request_id: str, answer: dict) -> None: ...
    def cancel(self, task_id: str) -> None: ...
```

如果你希望为其他本地代理或合规绘图后台编写适配器：

- 实现 `ExecutionBackend` 的 4 个方法，并严格尊重传入的 `ExecutionRequest.stage_policy`（尤其是 `allow_image` 与 `allow_commands`）和 `ExecutionLimits`。
- 对结构化阶段输出使用 `validate_json_output` 校验；流式文本输出使用 `OutputGuard` 做长度与空白防护。
- 通过 `BackendRegistry.register(name, factory)` 注册；执行失败时应明确报错并保留已有证据，不得静默切换到其他后台。
- 欢迎围绕原生 Windows 支持、新后台适配器、无障碍体验或文档完善提交 PR！
