# Comic Workbench / 漫画工作台

[简体中文](README.md) | English

[![CI](https://github.com/XinYuDu-AI/comic-workbench/actions/workflows/ci.yml/badge.svg)](https://github.com/XinYuDu-AI/comic-workbench/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A local-first **knowledge comic creation workbench** (`v1.0.1`) built around a **native full-page drawing** workflow. The browser handles brainstorming, editable storyboarding, page-by-page visual review, and publication delivery, while the local Codex CLI handles conversation, storyboard drafting, native full-page illustration, and blind text verification.

Designed for non-coders and personal creators: zero frontend build step, zero extra API key billing (reuses your existing ChatGPT-subscribed local Codex CLI), and 100% local ownership via SQLite and plain files.

> **Note:** The web UI and default prompt copy are currently in **Simplified Chinese**. Contributions to documentation, platform support, and backend adapters are welcome.

## Key Features

- **3-Step Native Creation Workflow**:
  1. **Brainstorming**: Auto-creates a topic when typing directly from the empty state, with multi-turn discussion, real-time streaming Markdown rendering (headings, lists, blockquotes, fenced code, safe links), and automatic draft persistence. Includes adaptive-width **model and reasoning-effort** quick selectors in the composer (two-way synced with Settings, clearly distinguishing idle immediate effect vs. frozen config for running jobs), a **persistent live activity bar** (via `chat.progress` SSE) showing stage status and elapsed seconds during pre-first-token thinking, storyboard generation, and single-page rewrites, and a quick **"Draft Publication Copy"** shortcut in the composer footer once a storyboard exists.
  2. **Editable Storyboard & Copy Approval**: Features a **layered progressive-disclosure** editor—showing global title/style and each page's narrative overview cleanly by default, hiding appendix-only page labels on main pages, tucking header/footer display rules into a live-summary drawer, and collapsing per-page panel details with single-page expand memory plus a top **"Expand / Collapse All Panels"** toggle (auto-expanding newly created/added pages). Supports single-page **"Rewrite Page"** (with a **persistent outside-drawer live progress bar & stopwatch** visible even when collapsed). Main pages (`1/N`) and summary appendix pages are numbered separately; the storyboard is the sole source of truth for text and pagination. Supports 3-tier configurable **title/subtitle header display rules** (Global → Project → Work, defaulting to main title on page 1 only + per-page subtitles, aligned with blind text verification), selective page checkboxes, and single-page direct draw.
  3. **Page-by-Page Native Drawing & Review**: Freezes snapshots of the storyboard, settings, and reference images before drawing with **per-page independent concurrency and a shared concurrency pool** (default 3 pages in parallel, adjustable 1–4; sibling pages remain actionable while one page is busy, and excess tasks queue automatically). **Batch drawing releases each page's lock and unlocks actions immediately** upon completion or failure without waiting for the rest of the batch. No programmatic text overlay—backed by 2D hand-drawn comic medium, physical commonsense, and natural anatomy guardrails. Each busy page card embeds a **dedicated live progress bar & status pill** switching dynamically across real stages (`drawing`, `blind text check`, `5D review`, `auto-repair`, `queued`) with a frozen model/effort pill and local Stop button, alongside a compact studio-top summary banner that **shrinks dynamically with remaining page count** (`remaining K/N pages`). A top **one-click Adopt All** toolbar adopts clean pages in one step or pops up a smart confirmation listing specific reasons for any pages with verification diffs or stale storyboards. Detailed review controls fold cleanly into a collapsible review drawer, and switching candidates preserves scroll anchors without jump.
- **Blind Text Verification & Review-to-Fix Loop**:
  - Reads rendered text from each generated image **without showing the expected script** (lightweight blind checks stay pinned to balanced `medium` reasoning effort for speed), then compares transcriptions deterministically under **`contract: 3`** (covering Chinese text, code snippets, numbers, punctuation, repetition counts, wrapped-line merging, panel-shift / `panel_mismatch` detection, header title/subtitle region compatibility, **speakerless caption cross-region compatibility** across `dialogue`/`screen`/`interface`/`diagram`/`footer`, and **dialogue speaker-guess denoising** that flags speaker errors only for explicit wrong character names—eliminating contradictory missing+extra false positives).
  - Separates major discrepancies (missing text, typos, panel mismatch, extra text, speaker/status/order errors, illegible glyphs) from collapsible **minor hints** (visual-confirm punctuation/glyph notes and decorative UI symbols) to reduce review fatigue.
  - Beyond targeted checkbox revisions, supports **guided clean redraw** (draws fresh without carrying over a broken image, with optional **AI vision-refine** to polish spatial positioning instructions) and **image-attached chat diagnosis** (sends the candidate image to Discussion with cross-page history isolation and renders one-click action cards).
  - Optional 5-dimension visual deep review (with **micro-detail denoising** that ignores minor decorative blemishes not affecting semantics) and single-shot automatic targeted repair (scoped strictly to confirmed text discrepancies) can be toggled in Settings.
- **Stage Command Guard & Lossless Failure Recovery**:
  - Enforces read-only sandboxes and stage capability policies; blocks unauthorized shell commands, file mutations, or programmatic typesetting attempts with plain-language explanations.
  - Clearly distinguishes **0-attempt image failures** (explicit error when no image tool was invoked, never falsely flagged as `uncertain`) and retains **persistent partial-failure error boxes** (`.page-error-box` with collapsible technical details) even after the remaining batch pages finish. If a targeted revision or guided redraw fails, checked issues and custom notes remain preserved on the page card with one-click retry.
- **Series & Project Management**: Shared character/palette/typography defaults and project-level default header display rules across a series, project- and work-scoped reference images (`appearance`, `style`, `composition`, plus adopting an existing drawn page as a reference or using the gentle **one-click character reference quick-add** guide after the first adoption when no references exist), and a unified trash bin with restore support.
- **Publication Copy Co-Creation & Fingerprinted ZIP Export**: Automatically grounds publication copy in **left-pane discussion history (filtering out page-scoped visual-fix noise), work materials, series description, and existing candidate summaries (anti-repeat)** to produce anti-cliché copy with cohesive **`angle`-paired titles & bodies** (offering one-click same-angle pairing, auto-focusing manual rewrite, and free mix-and-match). Features a **bidirectional co-creation bridge**: "Discuss Direction" and per-candidate **"Refine in Discussion"** mount a non-destructive composer hint bar (never overwriting drafts) for editor/reader-perspective brainstorming; clicking **"Draft Publication Copy"** posts your instruction into chat, clears the composer immediately, drives synchronized live progress bars on both panes, writes an angle/title summary into chat, and updates the right-hand mix-and-match cards. Exports a content-fingerprinted ZIP containing adopted pages, storyboard manuscript, publication copy, and verification records with anti-double-click in-flight states across export and core actions.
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
    APP --> CHAT["chat.py · Streaming Chat / Image Diagnosis / Storyboard / Progress / Copy"]
    APP --> PIPE["pipeline.py · Concurrent Draw / Blind Check / Revise / Redraw"]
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
