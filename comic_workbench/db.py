"""Structured SQLite storage, schema guard, transactions, and atomic file I/O."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NoReturn

from .models import (
    DEFAULT_SETTINGS,
    DRAW_REASONING_EFFORTS,
    MAX_GLOBAL_CRAFT_RULES,
    REASONING_EFFORTS,
    SUBTITLE_DISPLAY_MODES,
    TITLE_DISPLAY_MODES,
    default_craft_rules,
    validate_craft_rules,
)


class ConflictError(ValueError):
    """Raised on optimistic concurrency version conflict."""


class NotFoundError(ValueError):
    """Raised when a requested record does not exist."""


class SchemaIncompatibleError(RuntimeError):
    """Raised when opening an incompatible legacy or unknown database root."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_id() -> str:
    return uuid.uuid4().hex


def atomic_write_bytes(path: Path, data: bytes) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent, prefix=f".{target.name}.", suffix=".tmp", delete=False
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def _fresh_default_settings() -> dict[str, Any]:
    return {**DEFAULT_SETTINGS, "craft_rules": default_craft_rules()}


def _normalize_settings_data(raw_json: str | None) -> dict[str, Any]:
    parsed = json.loads(raw_json) if raw_json else {}
    data = _fresh_default_settings()
    if isinstance(parsed, dict):
        data.update({k: v for k, v in parsed.items() if k != "craft_rules"})
        if "craft_rules" in parsed:
            try:
                data["craft_rules"] = validate_craft_rules(
                    parsed["craft_rules"], max_items=MAX_GLOBAL_CRAFT_RULES
                )
            except ValueError:
                data["craft_rules"] = default_craft_rules()
    if not isinstance(data.get("reasoning_effort"), str) or data["reasoning_effort"] not in REASONING_EFFORTS:
        data["reasoning_effort"] = DEFAULT_SETTINGS["reasoning_effort"]
    if not isinstance(data.get("draw_reasoning_effort"), str) or data["draw_reasoning_effort"] not in DRAW_REASONING_EFFORTS:
        data["draw_reasoning_effort"] = DEFAULT_SETTINGS["draw_reasoning_effort"]
    if not isinstance(data.get("default_title_display"), str) or data["default_title_display"] not in TITLE_DISPLAY_MODES:
        data["default_title_display"] = DEFAULT_SETTINGS["default_title_display"]
    if not isinstance(data.get("default_subtitle_display"), str) or data["default_subtitle_display"] not in SUBTITLE_DISPLAY_MODES:
        data["default_subtitle_display"] = DEFAULT_SETTINGS["default_subtitle_display"]
    return data


def _bad(msg: str) -> NoReturn:
    raise ValueError(msg)


_LEGACY_DROP_ORDER = (
    "events", "revisions", "jobs", "archived_works", "trashed_works", "works", "meta",
)

_SCHEMA_STMTS: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY, revision INTEGER NOT NULL,
        value_json TEXT NOT NULL, updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS projects (
        id TEXT PRIMARY KEY, name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '', settings_json TEXT NOT NULL,
        deleted_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS reference_images (
        id TEXT PRIMARY KEY,
        owner_type TEXT NOT NULL CHECK(owner_type IN ('project','work')),
        owner_id TEXT NOT NULL, name TEXT NOT NULL,
        use_mode TEXT NOT NULL CHECK(use_mode IN ('appearance','style','composition')),
        rel_path TEXT NOT NULL, sha256 TEXT NOT NULL,
        source_work_id TEXT NOT NULL DEFAULT '',
        source_page_key TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS works (
        id TEXT PRIMARY KEY,
        project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
        title TEXT NOT NULL, materials TEXT NOT NULL DEFAULT '',
        composer_draft TEXT NOT NULL DEFAULT '',
        active_storyboard_rev INTEGER NOT NULL DEFAULT 0,
        active_intent_rev INTEGER NOT NULL DEFAULT 0,
        deleted_at TEXT, deleted_with_project INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
        content TEXT NOT NULL, created_at TEXT NOT NULL,
        meta_json TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS storyboards (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL, spec_json TEXT NOT NULL,
        content_sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
        UNIQUE(work_id, revision)
    )""",
    """CREATE TABLE IF NOT EXISTS pages (
        id TEXT PRIMARY KEY,
        work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
        page_key TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('main','appendix')),
        sort_order INTEGER NOT NULL,
        adopted_candidate_id TEXT, adopted_at TEXT,
        UNIQUE(work_id, page_key)
    )""",
    """CREATE TABLE IF NOT EXISTS candidates (
        id TEXT PRIMARY KEY,
        work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
        page_key TEXT NOT NULL, job_id TEXT NOT NULL DEFAULT '',
        storyboard_rev INTEGER NOT NULL DEFAULT 0,
        manuscript_sha256 TEXT NOT NULL DEFAULT '',
        prompt_sha256 TEXT NOT NULL DEFAULT '',
        image_path TEXT NOT NULL, image_sha256 TEXT NOT NULL,
        text_check_json TEXT, review_json TEXT,
        status TEXT NOT NULL DEFAULT 'ready', created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY,
        work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, status TEXT NOT NULL,
        request_id TEXT NOT NULL DEFAULT '',
        snapshot_json TEXT NOT NULL DEFAULT '{}',
        error TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS calls (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
        page_key TEXT NOT NULL DEFAULT '', stage TEXT NOT NULL,
        status TEXT NOT NULL, image_attempts INTEGER NOT NULL DEFAULT 0,
        uncertain INTEGER NOT NULL DEFAULT 0,
        fingerprint TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL, finished_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS work_intents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL,
        source TEXT NOT NULL DEFAULT 'manual',
        intent_json TEXT NOT NULL,
        content_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(work_id, revision)
    )""",
    """CREATE TABLE IF NOT EXISTS work_reviews (
        id TEXT PRIMARY KEY,
        work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('narrative','finished')),
        storyboard_rev INTEGER NOT NULL DEFAULT 0,
        storyboard_sha256 TEXT NOT NULL DEFAULT '',
        intent_rev INTEGER NOT NULL DEFAULT 0,
        intent_sha256 TEXT NOT NULL DEFAULT '',
        adopted_fingerprint TEXT NOT NULL DEFAULT '',
        blind_read_json TEXT NOT NULL DEFAULT '{}',
        editorial_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'ready',
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS publications (
        work_id TEXT PRIMARY KEY REFERENCES works(id) ON DELETE CASCADE,
        requirements TEXT NOT NULL DEFAULT '',
        titles_json TEXT NOT NULL DEFAULT '[]',
        bodies_json TEXT NOT NULL DEFAULT '[]',
        hashtags_json TEXT NOT NULL DEFAULT '[]',
        selected_json TEXT NOT NULL DEFAULT '{}',
        content_sha256 TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_projects_deleted ON projects(deleted_at)",
    "CREATE INDEX IF NOT EXISTS idx_ref_images_owner ON reference_images(owner_type, owner_id)",
    "CREATE INDEX IF NOT EXISTS idx_works_project ON works(project_id, deleted_at)",
    "CREATE INDEX IF NOT EXISTS idx_works_updated ON works(updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_messages_work ON messages(work_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_storyboards_work ON storyboards(work_id, revision)",
    "CREATE INDEX IF NOT EXISTS idx_work_intents_work ON work_intents(work_id, revision)",
    "CREATE INDEX IF NOT EXISTS idx_work_reviews_work_kind ON work_reviews(work_id, kind, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_pages_work ON pages(work_id, sort_order)",
    "CREATE INDEX IF NOT EXISTS idx_candidates_work_page ON candidates(work_id, page_key, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_work_status ON jobs(work_id, status, updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_calls_job ON calls(job_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_calls_work ON calls(work_id, page_key)",
)

_STR_SETTING_LIMITS: dict[str, int] = {
    "codex_path": 1000, "model": 200, "system_prompt": 16000, "personal_prompt": 16000,
}
_BOOL_SETTINGS = ("enable_visual_review", "enable_auto_repair")


class Database:
    """Thread-safe SQLite database with clean-break schema guards and transactions."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        if (self.root / "workbench.json").exists():
            raise SchemaIncompatibleError("含 workbench.json 的旧目录不能作为数据根。")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.root / "workbench.sqlite3"
        self.lock = threading.RLock()
        self._tx_depth = 0
        self._closed = False
        self._conn = sqlite3.connect(
            str(self.db_path), check_same_thread=False, isolation_level=None
        )
        try:
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._init_schema()
        except BaseException:
            self.close()
            raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            depth = self._tx_depth
            self._conn.execute("BEGIN IMMEDIATE" if depth == 0 else f"SAVEPOINT sp_{depth}")
            self._tx_depth += 1
            try:
                yield self._conn
            except BaseException:
                self._tx_depth -= 1
                if depth == 0:
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                else:
                    self._conn.execute(f"ROLLBACK TO SAVEPOINT sp_{depth}")
                    self._conn.execute(f"RELEASE SAVEPOINT sp_{depth}")
                raise
            else:
                self._tx_depth -= 1
                if depth == 0:
                    if self._conn.in_transaction:
                        self._conn.execute("COMMIT")
                else:
                    self._conn.execute(f"RELEASE SAVEPOINT sp_{depth}")

    def _table_names(self) -> set[str]:
        rows = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        return {str(r["name"]) for r in rows}

    def _has_nonempty_legacy_catalog(self) -> bool:
        cols = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(meta)").fetchall()}
        val_col = "data" if "data" in cols else ("value" if "value" in cols else "")
        if not val_col:
            return False
        row = self._conn.execute(
            f"SELECT {val_col} FROM meta WHERE key = 'series_catalog'"
        ).fetchone()
        if row is None:
            return False
        try:
            parsed = json.loads(row[0])
        except (TypeError, ValueError):
            return bool(row[0])
        return isinstance(parsed, list) and len(parsed) > 0

    def _init_schema(self) -> None:
        tables = self._table_names()
        if "schema_meta" in tables:
            row = self._conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is not None and row["value"] == "1":
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._ensure_tables_and_seeds()
                return
            ver = row["value"] if row is not None else None
            raise SchemaIncompatibleError(f"不支持的数据库架构版本：{ver!r}")

        has_legacy = any(t in tables for t in _LEGACY_DROP_ORDER)
        if has_legacy:
            work_count = (
                int(self._conn.execute("SELECT COUNT(*) FROM works").fetchone()[0])
                if "works" in tables
                else 0
            )
            has_catalog = "meta" in tables and self._has_nonempty_legacy_catalog()
            if work_count > 0 or has_catalog:
                raise SchemaIncompatibleError(
                    "检测到非空旧版 0.8 作品库，v1.0 拒绝静默覆盖。请先归档或使用新目录。"
                )

        self._conn.execute("PRAGMA journal_mode=WAL")
        with self.transaction():
            if has_legacy:
                for name in _LEGACY_DROP_ORDER:
                    if name in tables:
                        self._conn.execute(f"DROP TABLE IF EXISTS {name}")
            self._ensure_tables_and_seeds()

    def _ensure_tables_and_seeds(self) -> None:
        with self.transaction():
            for stmt in _SCHEMA_STMTS:
                self._conn.execute(stmt)
            msg_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(messages)").fetchall()
            }
            if "meta_json" not in msg_cols:
                self._conn.execute(
                    "ALTER TABLE messages ADD COLUMN meta_json TEXT NOT NULL DEFAULT ''"
                )
            work_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(works)").fetchall()
            }
            if "active_intent_rev" not in work_cols:
                self._conn.execute(
                    "ALTER TABLE works ADD COLUMN active_intent_rev INTEGER NOT NULL DEFAULT 0"
                )
            self._conn.execute(
                "INSERT OR IGNORE INTO schema_meta(key, value) VALUES('schema_version', '1')"
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO settings(key, revision, value_json, updated_at) "
                "VALUES('app', 1, ?, ?)",
                (json.dumps(DEFAULT_SETTINGS, ensure_ascii=False), now_iso()),
            )

    def safe_path(self, rel_path: str | Path) -> Path:
        raw = os.fspath(rel_path)
        if not isinstance(raw, str) or "\x00" in raw or not raw.strip():
            _bad("文件路径无效。")
        rel = Path(raw)
        if rel.is_absolute() or raw.startswith(("/", "\\")) or ".." in rel.parts:
            _bad("文件路径不能为绝对路径或包含上级目录跳转。")
        resolved = (self.root / rel).resolve(strict=False)
        if resolved == self.root or not resolved.is_relative_to(self.root):
            _bad("文件路径超出数据目录范围。")
        return resolved

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self.lock:
            return self._conn.execute(sql, params)

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        with self.lock:
            row = self._conn.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def query_all(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def get_settings(self) -> dict[str, Any]:
        row = self.query_one("SELECT revision, value_json FROM settings WHERE key = 'app'")
        if row is None:
            return {**_fresh_default_settings(), "revision": 1}
        return {**_normalize_settings_data(row["value_json"]), "revision": int(row["revision"])}

    def update_settings(
        self, patch: dict[str, Any], expected_revision: int | None = None
    ) -> dict[str, Any]:
        if not isinstance(patch, dict):
            _bad("设置内容必须是对象。")
        allowed = set(DEFAULT_SETTINGS) | {"reset_system", "reset_craft_rules", "revision"}
        unknown = [k for k in patch if k not in allowed]
        if unknown:
            _bad(f"不支持的设置项：{unknown[0]}")
        for rev_val in (expected_revision, patch.get("revision")):
            if rev_val is not None and (isinstance(rev_val, bool) or not isinstance(rev_val, int)):
                _bad("设置版本号必须是整数。")
        with self.transaction():
            row = self.query_one("SELECT revision, value_json FROM settings WHERE key = 'app'")
            current_rev = int(row["revision"]) if row else 1
            exp = expected_revision if expected_revision is not None else patch.get("revision")
            if exp is not None and exp != current_rev:
                raise ConflictError("设置已被其他操作修改，请刷新后再保存。")
            data = _normalize_settings_data(row["value_json"] if row else None)
            for key, cap in _STR_SETTING_LIMITS.items():
                if key in patch:
                    val = patch[key]
                    if not isinstance(val, str) or len(val) > cap:
                        _bad(f"设置项 {key} 必须是文字且不能超过 {cap} 字。")
                    data[key] = val
            for key in _BOOL_SETTINGS:
                if key in patch:
                    val = patch[key]
                    if not isinstance(val, bool):
                        _bad(f"设置项 {key} 必须是开关布尔值。")
                    data[key] = val
            if "draw_concurrency" in patch:
                val = patch["draw_concurrency"]
                if type(val) is not int or not (1 <= val <= 4):
                    _bad("并行绘制页数必须是 1 到 4 之间的整数。")
                data["draw_concurrency"] = val
            if "reasoning_effort" in patch:
                val = patch["reasoning_effort"]
                if not isinstance(val, str) or val not in REASONING_EFFORTS:
                    _bad("推理深度只能是 low、medium、high 或 xhigh。")
                data["reasoning_effort"] = val
            if "draw_reasoning_effort" in patch:
                val = patch["draw_reasoning_effort"]
                if not isinstance(val, str) or val not in DRAW_REASONING_EFFORTS:
                    _bad("绘图推理深度只能是 low、medium、high 或留空（跟随全局）。")
                data["draw_reasoning_effort"] = val
            if "default_title_display" in patch:
                val = patch["default_title_display"]
                if not isinstance(val, str) or val not in TITLE_DISPLAY_MODES:
                    _bad("默认主标题显示方式只能是 first_page、every_page 或 none。")
                data["default_title_display"] = val
            if "default_subtitle_display" in patch:
                val = patch["default_subtitle_display"]
                if not isinstance(val, str) or val not in SUBTITLE_DISPLAY_MODES:
                    _bad("默认副标题显示方式只能是 page_override、first_both、global_only 或 none。")
                data["default_subtitle_display"] = val
            if "craft_rules" in patch:
                data["craft_rules"] = validate_craft_rules(
                    patch["craft_rules"], max_items=MAX_GLOBAL_CRAFT_RULES
                )
            if "reset_system" in patch:
                if not isinstance(patch["reset_system"], bool):
                    _bad("reset_system 必须是布尔值。")
                if patch["reset_system"]:
                    data["system_prompt"] = DEFAULT_SETTINGS["system_prompt"]
            if "reset_craft_rules" in patch:
                if not isinstance(patch["reset_craft_rules"], bool):
                    _bad("reset_craft_rules 必须是布尔值。")
                if patch["reset_craft_rules"]:
                    builtins = default_craft_rules()
                    builtin_ids = {r["id"] for r in builtins}
                    custom = [
                        dict(r)
                        for r in data.get("craft_rules", [])
                        if isinstance(r, dict) and not r.get("builtin") and r.get("id") not in builtin_ids
                    ]
                    data["craft_rules"] = (builtins + custom)[:MAX_GLOBAL_CRAFT_RULES]
            new_rev = current_rev + 1
            self.execute(
                "UPDATE settings SET revision = ?, value_json = ?, updated_at = ? WHERE key = 'app'",
                (new_rev, json.dumps(data, ensure_ascii=False), now_iso()),
            )
            return {**data, "revision": new_rev}

    def close(self) -> None:
        with self.lock:
            if not self._closed:
                self._closed = True
                self._conn.close()
