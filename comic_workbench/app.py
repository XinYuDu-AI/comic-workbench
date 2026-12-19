"""Thin application facade assembling Comic Workbench v1.0 services."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from . import models
from .backend import ExecutionBackend
from .chat import ChatService
from .codex import default_registry, find_codex
from .db import ConflictError, Database, NotFoundError
from .export import ExportService
from .library import LibraryService
from .pipeline import ProductionPipeline


def _jload(raw: str | None) -> Any:
    with suppress(TypeError, ValueError):
        return json.loads(raw) if raw else None
    return None


def _candidate_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "work_id": row["work_id"],
        "page_key": row["page_key"],
        "job_id": row["job_id"],
        "storyboard_rev": int(row["storyboard_rev"]),
        "manuscript_sha256": row["manuscript_sha256"],
        "prompt_sha256": row["prompt_sha256"],
        "image_path": row["image_path"],
        "image_sha256": row["image_sha256"],
        "text_check": _jload(row["text_check_json"]),
        "review": _jload(row["review_json"]),
        "status": row["status"],
        "created_at": row["created_at"],
    }


class WorkbenchApp:
    """Thin facade connecting storage, backend, library, chat, export, and pipeline."""

    def __init__(
        self,
        root: str | Path,
        backend: ExecutionBackend | None = None,
        emit: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.root = Path(root).resolve()
        self.db = Database(self.root)
        self._emit: Callable[[str, dict[str, Any]], None] | None = emit
        try:
            if backend is not None:
                self.backend: ExecutionBackend = backend
                self._custom_backend = True
            else:
                codex_path = self.db.get_settings().get("codex_path", "")
                self.backend = default_registry().create("codex", executable=codex_path)
                self._custom_backend = False
            self.library = LibraryService(self.db, emit=self._dispatch_event)
            self.chat = ChatService(self.db, self.backend, emit=self._dispatch_event)
            self.export = ExportService(self.db)
            self.pipeline = ProductionPipeline(
                self.db, self.backend, emit=self._dispatch_event
            )
        except BaseException:
            self.db.close()
            raise

    def _dispatch_event(self, event: str, payload: dict[str, Any]) -> None:
        if self._emit is not None:
            self._emit(event, payload)

    def set_emitter(
        self, emit: Callable[[str, dict[str, Any]], None] | None
    ) -> None:
        self._emit = emit

    def connection_status(self) -> dict[str, Any]:
        if not self._custom_backend:
            configured = self.db.get_settings().get("codex_path", "")
            self.backend.executable = find_codex(configured)  # type: ignore[attr-defined]
        return self.backend.probe()

    def get_work_detail(self, work_id: str) -> dict[str, Any]:
        work = self.library.get_work(work_id)
        project = None
        if work["project_id"]:
            with suppress(NotFoundError):
                project = self.library.get_project(work["project_id"])
        references = self.library.list_references("work", work_id)
        messages = [
            {
                "id": m["id"],
                "work_id": m["work_id"],
                "role": m["role"],
                "content": m["content"],
                "created_at": m["created_at"],
                "meta": _jload(m["meta_json"]),
            }
            for m in self.db.query_all(
                "SELECT id, work_id, role, content, created_at, meta_json FROM messages "
                "WHERE work_id = ? ORDER BY id ASC",
                (work_id,),
            )
        ]
        storyboard = self.chat.get_storyboard(work_id)
        spec = storyboard["spec"] if storyboard else None
        marks = storyboard["page_marks"] if storyboard else {}
        stale_pages = set(storyboard["stale_pages"]) if storyboard else set()
        cand_rows = self.db.query_all(
            "SELECT * FROM candidates WHERE work_id = ? "
            "ORDER BY created_at DESC, rowid DESC",
            (work_id,),
        )
        cands_by_page: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in cand_rows:
            cands_by_page[row["page_key"]].append(_candidate_view(row))
        call_stats = self.pipeline.page_call_stats(work_id)
        page_rows = self.db.query_all(
            "SELECT * FROM pages WHERE work_id = ? ORDER BY sort_order ASC, page_key ASC",
            (work_id,),
        )
        pages = []
        for prow in page_rows:
            pk = prow["page_key"]
            page_cands = cands_by_page.get(pk, [])
            cur_sha = models.page_manuscript_sha256(spec, pk) if (spec and pk in marks) else ""
            has_cur = bool(cur_sha) and any(
                c["status"] == "ready" and c["manuscript_sha256"] == cur_sha for c in page_cands
            )
            stats = call_stats.get(pk, {"image_attempts": 0, "has_uncertain": False})
            pages.append({
                "page_key": pk,
                "role": prow["role"],
                "display_mark": marks.get(pk, ""),
                "adopted_candidate_id": prow["adopted_candidate_id"],
                "adopted_at": prow["adopted_at"],
                "stale": bool(prow["adopted_candidate_id"] and pk in stale_pages),
                "has_current_candidate": has_cur,
                "candidates": page_cands,
                "image_attempts": stats["image_attempts"],
                "has_uncertain": stats["has_uncertain"],
            })
        active_jobs = self.pipeline.active_jobs(work_id)
        active_job = active_jobs[0] if active_jobs else None
        busy_pages = self.pipeline.busy_pages(work_id)
        pending = [
            {**item, "job_id": j["id"]}
            for j in active_jobs
            for item in j.get("pending_interactions", [])
        ]
        ps = project["settings"] if project else {}
        gs = self.db.get_settings()
        td = next(
            (v for v in (ps.get("default_title_display"), gs.get("default_title_display"), "first_page")
             if isinstance(v, str) and v in models.TITLE_DISPLAY_MODES),
            "first_page",
        )
        sd = next(
            (v for v in (ps.get("default_subtitle_display"), gs.get("default_subtitle_display"), "page_override")
             if isinstance(v, str) and v in models.SUBTITLE_DISPLAY_MODES),
            "page_override",
        )
        return {
            "work": work,
            "project": project,
            "header_defaults": {"title_display": td, "subtitle_display": sd},
            "references": references,
            "messages": messages,
            "intent": self.chat.get_intent(work_id),
            "storyboard": storyboard,
            "narrative_review": self.chat.get_narrative_review(work_id),
            "work_review": self.chat.get_work_review(work_id),
            "pages": pages,
            "publication": self.chat.get_publication(work_id),
            "export_fingerprint": self.export.export_fingerprint(work_id),
            "active_job": active_job,
            "active_jobs": active_jobs,
            "active_chat_ops": self.chat.active_ops(work_id),
            "busy_pages": busy_pages,
            "pending_interactions": pending,
        }

    def check_shutdown(self) -> None:
        if self.pipeline.is_busy():
            raise ConflictError("当前有绘制或复核任务正在进行，请等待完成或先停止。")

    def close(self) -> None:
        self.db.close()
