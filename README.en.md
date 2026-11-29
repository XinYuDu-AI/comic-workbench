# Comic Workbench / 漫画工作台

[简体中文](README.md) | English

[![CI](https://github.com/XinYuDu-AI/comic-workbench/actions/workflows/ci.yml/badge.svg)](https://github.com/XinYuDu-AI/comic-workbench/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A local-first **knowledge comic creation workbench** (`v1.0.1`) built around a **native full-page drawing** workflow. The browser handles brainstorming, editable storyboarding, page-by-page visual review, and publication delivery, while the local Codex CLI handles conversation, storyboard drafting, native full-page illustration, and blind text verification.

Designed for non-coders and personal creators: zero frontend build step, zero extra API key billing (reuses your existing ChatGPT-subscribed local Codex CLI), and 100% local ownership via SQLite and plain files.

> **Note:** The web UI and default prompt copy are currently in **Simplified Chinese**. Contributions to documentation, platform support, and backend adapters are welcome.

## Key Features

- **3-Step Native Creation Workflow**:
  1. **Brainstorming**: Multi-turn topic discussion with real-time streaming Markdown rendering (headings, lists, blockquotes, fenced code, safe links) and automatic draft persistence.
  2. **Editable Storyboard & Copy Approval**: Generate or edit each page's scene notes, speech bubbles, and on-screen text directly, or ask the assistant to rewrite a single page. Main pages (`1/N`) and summary appendix pages are numbered separately; the storyboard is the sole source of truth for text and pagination.
  3. **Page-by-Page Native Drawing & Review**: Freezes a snapshot of the storyboard, project settings, and reference images before drawing each full page natively and streaming candidates live to the UI—no programmatic text overlay.
- **Blind Text Verification & Tiered Diff UI**:
  - Reads rendered text from each generated image **without showing the expected script**, then programmatically compares the transcription against the storyboard (Chinese text, code snippets, numbers, punctuation, and repetition counts).
  - Separates major discrepancies (missing text, typos, extra text, speaker/status/order errors, illegible glyphs) from collapsible **minor hints** (visual-confirm punctuation/glyph notes and decorative UI symbols) to reduce review fatigue.
  - Optional 5-dimension visual deep review and single-shot automatic targeted repair can be toggled in Settings.
- **Stage Command Guard & Lossless Failure Recovery**:
  - Enforces read-only sandboxes and stage capability policies; blocks unauthorized shell commands, file mutations, or programmatic typesetting attempts with plain-language explanations.
  - If a revision fails, checked issues and custom revision notes remain preserved on the page card with a one-click retry action and collapsible technical details.
- **Series & Project Management**: Shared character/palette/typography defaults across a series, project- and work-scoped reference images (`appearance`, `style`, `composition`, plus adopting an existing drawn page as a reference), and a unified trash bin with restore support.
- **Mix-and-Match Publication Copy & Fingerprinted ZIP Export**: Generate and freely mix multiple candidates for titles, body copy, and hashtags; export a content-fingerprinted ZIP containing adopted pages, storyboard manuscript, publication copy, and verification records.
- **Local Security & Extensibility**: Bound strictly to `127.0.0.1` loopback with per-session Bearer tokens, Host/Origin checks, strict CSP, and zero `innerHTML` DOM construction. Includes a thin `ExecutionBackend` protocol for future backend adapters.

## Prerequisites

- **OS**: Native **macOS** and **Linux**; **Windows** is supported via **WSL2** (native Windows PRs are welcome).
- **Python**: **3.10+** with a single runtime dependency (`Pillow>=10.0` for image validation—not used for typesetting).
- **Codex CLI**: Installed locally and signed in with a ChatGPT subscription (no extra API key billing).
- **Node.js** (dev/testing only): Node 18+ for offline frontend tests; Node 20+ for Playwright browser E2E tests.

## Quick Start

### 1. Clone the repository

```sh
git clone https://github.com/XinYuDu-AI/comic-workbench.git
cd comic-workbench
```

### 2. Launch the workbench (choose one)

**Option A: One-command launcher (recommended)**

Finds Python 3.10+, creates `.venv` and installs `Pillow` on first run, starts the local server, and opens your browser:

```sh
./scripts/start.sh
```

Use `--no-open` to start without opening a browser, or pass a directory path to run against an isolated library (e.g. `./scripts/start.sh /tmp/comic-demo`).

**Option B: Editable pip install**

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
comic-workbench --open
```

You can also run it via `python -m comic_workbench --open`.

### 3. Default Data Directory

Works, chats, storyboards, reference images, and generated candidates are stored outside the repository:

| Platform | Default Data Directory |
|---|---|
| macOS | `~/Library/Application Support/ComicWorkbench` |
| Linux / WSL2 | `${XDG_DATA_HOME:-~/.local/share}/ComicWorkbench` |

Override with `COMIC_DATA_ROOT` or a positional CLI path argument.

## Optional: macOS `.app` Desktop Bundle

On macOS (with Xcode Command Line Tools installed), you can package a standalone double-clickable `.app` bundle:

```sh
python scripts/package_desktop.py dist --install-root-link
```

The packager builds from an isolated copy, writes a source digest (`build-info.json`), and applies strict ad-hoc signing. Omitting `--install-root-link` leaves any root symlink untouched.

## Architecture

The codebase follows a strict single-direction DAG across 17 Python modules in `comic_workbench/` and 9 zero-build ES Modules in `assets/js/` (including `markdown.js`):

```mermaid
flowchart TD
    CLI["cli.py / __main__.py · Local Entry & Lock"] --> SRV["server.py + sse.py · Loopback REST + SSE"]
    UI["Zero-Build Browser ES Modules (9 modules incl. markdown.js)"] <-->|Bearer REST + SSE| SRV
    SRV --> APP["app.py · WorkbenchApp"]
    APP --> LIB["library.py · Projects / Works / Refs / Trash / Settings"]
    APP --> CHAT["chat.py · Streaming Chat / Storyboard / Publication"]
    APP --> PIPE["pipeline.py · Native Draw / Blind Check / Revise"]
    APP --> EXP["export.py · Fingerprinted ZIP Export"]
    PIPE --> TC["text_check.py · Blind-Read Diff & 5D Review"]
    CHAT --> PR["prompts.py · Prompts & Contracts"]
    PIPE --> PR
    LIB --> DB["db.py + models.py · SQLite 12 Tables"]
    CHAT --> DB
    PIPE --> DB
    EXP --> DB
    CHAT --> BE["backend.py · ExecutionBackend"]
    PIPE --> BE
    BE --> CDX["codex.py · Local Codex Adapter & Command Guard"]
```

For full module boundaries, SQLite schema, and REST/SSE endpoints, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (Chinese).

## Testing & Development

All automated tests run against temporary directories with synthetic fake backends—no user libraries touched and no real model/drawing API calls made:

```sh
pip install -r requirements-dev.txt
PYTHONDONTWRITEBYTECODE=1 python -B scripts/test_all.py
ruff check comic_workbench scripts tests
```

For real-browser synthetic E2E testing with Playwright Chromium, see [tests/browser/README.md](tests/browser/README.md).

## Documentation & Contributing

- [Contributing Guide](CONTRIBUTING.md)
- [User Guide (中文)](docs/USER_GUIDE.md)
- [Architecture (中文)](docs/ARCHITECTURE.md)
- [Creative Brief Reference (中文)](docs/CREATIVE_BRIEF.md)
- [Project Rules & Boundaries (中文)](AGENTS.md)

## License

Released under the [MIT License](LICENSE).
