"""Chat, editable storyboard, and publication copy service for Comic Workbench v1.0."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

from . import prompts
from .backend import (
    ExecutionBackend,
    ExecutionRequest,
    limits_for,
    policy_for,
    validate_json_output,
)
from .db import Database, NotFoundError, new_id, now_iso
from .models import (
    DEFAULT_PROJECT_SETTINGS,
    page_display_marks,
    page_manuscript_sha256,
    sha256_text,
    stable_json,
    storyboard_sha256,
    validate_storyboard,
)

_UNTITLED = frozenset({"", "未命名主题", "新主题"})
_PUB_LIMITS = {"titles": 120, "bodies": 4000, "hashtags": 500}
_SEL_MAP = {"title_id": "titles", "body_id": "bodies", "hashtag_id": "hashtags"}


def _bad(msg: str) -> NoReturn:
    raise ValueError(msg)


def _noop(_ev: dict[str, Any]) -> None:
    return None


def _parse_ps(raw_json: str | None) -> dict[str, Any]:
    base = {**DEFAULT_PROJECT_SETTINGS, "publication_counts": dict(DEFAULT_PROJECT_SETTINGS["publication_counts"])}
    try:
        parsed = json.loads(raw_json) if raw_json else {}
    except (TypeError, ValueError):
        return base
    if not isinstance(parsed, dict):
        return base
    out = {**base, **{k: v for k, v in parsed.items() if k in base and k != "publication_counts"}}
    if isinstance(counts := parsed.get("publication_counts"), dict):
        out["publication_counts"] = {
            k: counts[k] if type(counts.get(k)) is int and 1 <= counts[k] <= 6 else base["publication_counts"][k]
            for k in ("titles", "bodies", "hashtags")
        }
    return out


def _parse_pub(row: dict[str, Any] | None) -> dict[str, Any]:
    if row is None:
        return {
            "requirements": "", "titles": [], "bodies": [], "hashtags": [],
            "selected": {"title_id": None, "body_id": None, "hashtag_id": None}, "content_sha256": "",
        }
    sel = json.loads(row["selected_json"]) if row["selected_json"] else {}
    return {
        "requirements": row["requirements"] or "",
        "titles": json.loads(row["titles_json"]) if row["titles_json"] else [],
        "bodies": json.loads(row["bodies_json"]) if row["bodies_json"] else [],
        "hashtags": json.loads(row["hashtags_json"]) if row["hashtags_json"] else [],
        "selected": {k: sel.get(k) for k in _SEL_MAP}, "content_sha256": row["content_sha256"] or "",
    }


def _check_req(requirements: str | None) -> str | None:
    if requirements is None:
        return None
    if not isinstance(requirements, str) or len(requirements) > 4000:
        _bad("发布要求必须是文字且不能超过 4000 字。")
    return requirements.strip()


class ChatService:
    """Manage streaming discussions, editable storyboards, and mix-and-match publication copy."""

    def __init__(
        self, db: Database, backend: ExecutionBackend, emit: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.backend = backend
        self._emit = emit or (lambda _ev, _pl: None)

    def _require_work(self, work_id: str) -> dict[str, Any]:
        if (row := self.db.query_one("SELECT * FROM works WHERE id = ? AND deleted_at IS NULL", (work_id,))) is None:
            raise NotFoundError(f"找不到作品：{work_id}")
        return row

    def _work_tmp_dir(self, work_id: str) -> Path:
        path = self.db.safe_path(f"works/{work_id}/tmp")
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _load_context(self, work_id: str) -> dict[str, Any]:
        work = self._require_work(work_id)
        ps = None
        if work["project_id"] and (
            proj := self.db.query_one("SELECT settings_json FROM projects WHERE id = ? AND deleted_at IS NULL", (work["project_id"],))
        ):
            ps = _parse_ps(proj["settings_json"])
        messages = self.db.query_all("SELECT id, work_id, role, content, created_at FROM messages WHERE work_id = ? ORDER BY id ASC", (work_id,))
        sb_row = (
            self.db.query_one("SELECT * FROM storyboards WHERE work_id = ? AND revision = ?", (work_id, int(work["active_storyboard_rev"])))
            if int(work["active_storyboard_rev"]) > 0 else None
        )
        return {
            "work": work, "project_settings": ps, "messages": messages,
            "storyboard": json.loads(sb_row["spec_json"]) if sb_row else None,
            "storyboard_row": sb_row, "settings": self.db.get_settings(),
        }

    def _instructions(self, ctx: dict[str, Any]) -> str:
        s = ctx["settings"]
        return prompts.compose_instructions(s["system_prompt"], s["personal_prompt"], ctx["project_settings"])

    def _run_json(self, work_id: str, ctx: dict[str, Any], op: str, prompt: str, schema: dict[str, Any], task_id: str | None) -> Any:
        req = ExecutionRequest(
            task_id=task_id or new_id(), operation=op, prompt=prompt, instructions=self._instructions(ctx),
            work_dir=self._work_tmp_dir(work_id), output_schema=schema, model=ctx["settings"]["model"] or None,
            stage_policy=policy_for(op), limits=limits_for(op),
        )
        return validate_json_output(self.backend.start(req, _noop).text, schema)

    def send_message(self, work_id: str, text: str, task_id: str | None = None) -> dict[str, Any]:
        if not isinstance(text, str) or not (clean := text.strip()) or len(clean) > 16000:
            _bad("消息内容不能为空，且不能超过 16000 字。")
        ctx, ts = self._load_context(work_id), now_iso()
        with self.db.transaction():
            cur = self.db.execute("INSERT INTO messages(work_id, role, content, created_at) VALUES(?, 'user', ?, ?)", (work_id, clean, ts))
            self.db.execute("UPDATE works SET updated_at = ? WHERE id = ?", (ts, work_id))
            user_msg = self.db.query_one("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,))
        need_title = ctx["work"]["title"].strip() in _UNTITLED
        prompt = prompts.discussion_prompt(ctx["work"]["materials"], ctx["messages"], clean, storyboard=ctx["storyboard"], need_title=need_title)
        tid = task_id or new_id()

        def on_event(ev: dict[str, Any]) -> None:
            if isinstance(ev, dict) and ev.get("type") == "delta" and isinstance(ev.get("text"), str):
                self._emit("chat.delta", {"work_id": work_id, "task_id": tid, "delta": ev["text"]})

        req = ExecutionRequest(
            task_id=tid, operation="discussion", prompt=prompt, instructions=self._instructions(ctx),
            work_dir=self._work_tmp_dir(work_id), model=ctx["settings"]["model"] or None,
            stage_policy=policy_for("discussion"), limits=limits_for("discussion"),
        )
        reply_text, extracted = prompts.extract_stream_title(self.backend.start(req, on_event).text)
        reply_ts, title_changed, final_title = now_iso(), False, ctx["work"]["title"]
        with self.db.transaction():
            if need_title and extracted:
                final_title, title_changed = extracted, True
                self.db.execute("UPDATE works SET title = ?, updated_at = ? WHERE id = ?", (final_title, reply_ts, work_id))
            else:
                self.db.execute("UPDATE works SET updated_at = ? WHERE id = ?", (reply_ts, work_id))
            cur = self.db.execute("INSERT INTO messages(work_id, role, content, created_at) VALUES(?, 'assistant', ?, ?)", (work_id, reply_text, reply_ts))
            assistant_msg = self.db.query_one("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,))
        self._emit("chat.done", {"work_id": work_id, "task_id": tid, "message": assistant_msg, "title": final_title})
        if title_changed:
            self._emit("library.updated", {"work_id": work_id, "title": final_title})
        return {"user_message": user_msg, "assistant_message": assistant_msg, "title": final_title}

    def get_storyboard(self, work_id: str) -> dict[str, Any] | None:
        work = self._require_work(work_id)
        if (rev := int(work["active_storyboard_rev"])) <= 0:
            return None
        if (row := self.db.query_one("SELECT * FROM storyboards WHERE work_id = ? AND revision = ?", (work_id, rev))) is None:
            return None
        spec = json.loads(row["spec_json"])
        marks = page_display_marks(spec)
        adopted = self.db.query_all(
            "SELECT p.page_key, c.manuscript_sha256 FROM pages p JOIN candidates c ON c.id = p.adopted_candidate_id "
            "WHERE p.work_id = ? AND p.adopted_candidate_id IS NOT NULL ORDER BY p.sort_order ASC", (work_id,),
        )
        stale = [r["page_key"] for r in adopted if r["page_key"] in marks and r["manuscript_sha256"] != page_manuscript_sha256(spec, r["page_key"])]
        return {"revision": int(row["revision"]), "spec": spec, "content_sha256": row["content_sha256"], "page_marks": marks, "stale_pages": stale}

    def save_storyboard(self, work_id: str, spec: dict[str, Any]) -> dict[str, Any]:
        norm = validate_storyboard(spec)
        digest, ts = storyboard_sha256(norm), now_iso()
        with self.db.transaction():
            work = self._require_work(work_id)
            new_rev = int(work["active_storyboard_rev"]) + 1
            self.db.execute(
                "INSERT INTO storyboards(work_id, revision, spec_json, content_sha256, created_at) VALUES(?, ?, ?, ?, ?)",
                (work_id, new_rev, stable_json(norm), digest, ts),
            )
            self.db.execute("UPDATE works SET active_storyboard_rev = ?, updated_at = ? WHERE id = ?", (new_rev, ts, work_id))
            existing = {r["page_key"] for r in self.db.query_all("SELECT page_key FROM pages WHERE work_id = ?", (work_id,))}
            for removed in existing - {p["page_key"] for p in norm["pages"]}:
                self.db.execute("DELETE FROM pages WHERE work_id = ? AND page_key = ?", (work_id, removed))
            for idx, page in enumerate(norm["pages"]):
                if (pk := page["page_key"]) in existing:
                    self.db.execute("UPDATE pages SET role = ?, sort_order = ? WHERE work_id = ? AND page_key = ?", (page["role"], idx, work_id, pk))
                else:
                    self.db.execute("INSERT INTO pages(id, work_id, page_key, role, sort_order) VALUES(?, ?, ?, ?, ?)", (new_id(), work_id, pk, page["role"], idx))
        view = self.get_storyboard(work_id)
        assert view is not None
        self._emit("storyboard.updated", {"work_id": work_id, "revision": view["revision"], "stale_pages": view["stale_pages"]})
        return view

    def generate_storyboard(self, work_id: str, instruction: str = "", task_id: str | None = None) -> dict[str, Any]:
        if not isinstance(instruction, str) or len(instruction) > 4000:
            _bad("整理要求必须是文字且不能超过 4000 字。")
        ctx = self._load_context(work_id)
        prompt = prompts.storyboard_prompt(
            ctx["work"]["materials"], ctx["messages"], instruction=instruction.strip(),
            current_storyboard=ctx["storyboard"],
            default_appendix=bool((ctx["project_settings"] or {}).get("default_appendix", False)),
        )
        parsed = self._run_json(work_id, ctx, "storyboard", prompt, prompts.STORYBOARD_SCHEMA, task_id)
        return self.save_storyboard(work_id, validate_storyboard(parsed))

    def rewrite_page(self, work_id: str, page_key: str, instruction: str, task_id: str | None = None) -> dict[str, Any]:
        if not isinstance(instruction, str) or not (clean := instruction.strip()) or len(clean) > 4000:
            _bad("改写要求不能为空，且不能超过 4000 字。")
        ctx = self._load_context(work_id)
        if ctx["storyboard"] is None:
            _bad("当前作品还没有分镜，无法改写单页。")
        pages = ctx["storyboard"]["pages"]
        if (idx := next((i for i, p in enumerate(pages) if p.get("page_key") == page_key), None)) is None:
            raise NotFoundError(f"分镜中找不到页面「{page_key}」。")
        parsed = self._run_json(work_id, ctx, "storyboard", prompts.page_rewrite_prompt(ctx["storyboard"], page_key, clean), prompts.PAGE_REWRITE_SCHEMA, task_id)
        new_page = {**parsed["page"], "page_key": page_key}
        view = self.save_storyboard(work_id, {**ctx["storyboard"], "pages": [new_page if i == idx else p for i, p in enumerate(pages)]})
        return {**view, "summary": parsed["summary"]}

    def publication_content_digest(self, work_id: str) -> str:
        work = self._require_work(work_id)
        rev = int(work["active_storyboard_rev"])
        sb = self.db.query_one("SELECT content_sha256 FROM storyboards WHERE work_id = ? AND revision = ?", (work_id, rev)) if rev > 0 else None
        adopted = self.db.query_all(
            "SELECT p.page_key, c.image_sha256 FROM pages p JOIN candidates c ON c.id = p.adopted_candidate_id "
            "WHERE p.work_id = ? AND p.adopted_candidate_id IS NOT NULL ORDER BY p.sort_order ASC, p.page_key ASC", (work_id,),
        )
        return sha256_text(stable_json({"storyboard_sha256": sb["content_sha256"] if sb else "", "adopted_pages": [[r["page_key"], r["image_sha256"]] for r in adopted]}))

    def _upsert_pub(self, work_id: str, pub: dict[str, Any], ts: str) -> None:
        self.db.execute(
            "INSERT INTO publications(work_id, requirements, titles_json, bodies_json, hashtags_json, selected_json, content_sha256, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(work_id) DO UPDATE SET requirements=excluded.requirements, titles_json=excluded.titles_json, "
            "bodies_json=excluded.bodies_json, hashtags_json=excluded.hashtags_json, selected_json=excluded.selected_json, "
            "content_sha256=excluded.content_sha256, updated_at=excluded.updated_at",
            (work_id, pub["requirements"], json.dumps(pub["titles"], ensure_ascii=False), json.dumps(pub["bodies"], ensure_ascii=False),
             json.dumps(pub["hashtags"], ensure_ascii=False), json.dumps(pub["selected"], ensure_ascii=False), pub["content_sha256"], ts),
        )
        self.db.execute("UPDATE works SET updated_at = ? WHERE id = ?", (ts, work_id))

    def get_publication(self, work_id: str) -> dict[str, Any]:
        cur = self.publication_content_digest(work_id)
        pub = _parse_pub(self.db.query_one("SELECT * FROM publications WHERE work_id = ?", (work_id,)))
        opts = [*pub["titles"], *pub["bodies"], *pub["hashtags"]]
        sel_opts = [o for sk, p in _SEL_MAP.items() if (oid := pub["selected"].get(sk)) for o in pub[p] if o.get("id") == oid]
        stale = bool(opts) and (pub["content_sha256"] != cur or any(o.get("content_sha256") != cur for o in sel_opts))
        return {**pub, "current_content_sha256": cur, "stale": stale}

    def generate_publication(self, work_id: str, requirements: str | None = None, task_id: str | None = None) -> dict[str, Any]:
        req_opt, ctx = _check_req(requirements), self._load_context(work_id)
        if ctx["storyboard"] is None:
            _bad("请先生成或保存分镜，再生成发布文案。")
        cur_pub = _parse_pub(self.db.query_one("SELECT * FROM publications WHERE work_id = ?", (work_id,)))
        req_text = cur_pub["requirements"] if req_opt is None else req_opt
        counts = (ctx["project_settings"] or DEFAULT_PROJECT_SETTINGS)["publication_counts"]
        parsed = self._run_json(work_id, ctx, "publication", prompts.publication_prompt(ctx["storyboard"], requirements=req_text, counts=counts), prompts.PUBLICATION_SCHEMA, task_id)
        ts = now_iso()
        with self.db.transaction():
            pub = _parse_pub(self.db.query_one("SELECT * FROM publications WHERE work_id = ?", (work_id,)))
            digest = self.publication_content_digest(work_id)
            pub["requirements"], pub["content_sha256"] = req_text, digest
            pub["titles"].extend({"id": new_id(), "text": i["text"].strip(), "content_sha256": digest, "created_at": ts} for i in parsed["titles"])
            pub["bodies"].extend({"id": new_id(), "angle": i["angle"].strip(), "text": i["text"].strip(), "content_sha256": digest, "created_at": ts} for i in parsed["bodies"])
            pub["hashtags"].extend({"id": new_id(), "text": i["text"].strip(), "content_sha256": digest, "created_at": ts} for i in parsed["hashtags"])
            self._upsert_pub(work_id, pub, ts)
        self._emit("publication.updated", {"work_id": work_id})
        return self.get_publication(work_id)

    def add_publication_option(
        self, work_id: str, part: str, text: str, angle: str = "", requirements: str | None = None,
    ) -> dict[str, Any]:
        if part not in _PUB_LIMITS:
            _bad("part 必须是 titles、bodies 或 hashtags。")
        if not isinstance(text, str) or not (clean := text.strip()) or len(clean) > _PUB_LIMITS[part]:
            _bad(f"发布文案不能为空，且不能超过 {_PUB_LIMITS[part]} 字。")
        if not isinstance(angle, str) or len(angle.strip()) > 120:
            _bad("切入角度必须是文字且不能超过 120 字。")
        req_opt, ts = _check_req(requirements), now_iso()
        with self.db.transaction():
            self._require_work(work_id)
            pub = _parse_pub(self.db.query_one("SELECT * FROM publications WHERE work_id = ?", (work_id,)))
            digest = self.publication_content_digest(work_id)
            opt: dict[str, Any] = {"id": new_id(), "text": clean, "content_sha256": digest, "created_at": ts}
            if part == "bodies" or angle.strip():
                opt["angle"] = angle.strip()
            pub[part].append(opt)
            if req_opt is not None:
                pub["requirements"] = req_opt
            if not pub["content_sha256"]:
                pub["content_sha256"] = digest
            self._upsert_pub(work_id, pub, ts)
        self._emit("publication.updated", {"work_id": work_id})
        return self.get_publication(work_id)

    def select_publication(self, work_id: str, selection: dict[str, Any], requirements: str | None = None) -> dict[str, Any]:
        if not isinstance(selection, dict):
            _bad("选择项必须是对象。")
        if unknown := [k for k in selection if k not in _SEL_MAP]:
            _bad(f"不支持的选用项：{unknown[0]}")
        req_opt, ts = _check_req(requirements), now_iso()
        with self.db.transaction():
            self._require_work(work_id)
            pub = _parse_pub(self.db.query_one("SELECT * FROM publications WHERE work_id = ?", (work_id,)))
            for key, val in selection.items():
                if val is None or val == "":
                    pub["selected"][key] = None
                elif not isinstance(val, str) or not any(o.get("id") == val for o in pub[_SEL_MAP[key]]):
                    _bad(f"找不到对应的发布候选：{val}")
                else:
                    pub["selected"][key] = val
            if req_opt is not None:
                pub["requirements"] = req_opt
            self._upsert_pub(work_id, pub, ts)
        self._emit("publication.updated", {"work_id": work_id})
        return self.get_publication(work_id)
