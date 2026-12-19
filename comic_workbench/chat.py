"""Chat, editable storyboard, and publication copy service for Comic Workbench v1.0."""

from __future__ import annotations

import json
import re
import struct
import threading
from collections.abc import Callable
from contextlib import suppress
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
from .db import (
    ConflictError,
    Database,
    NotFoundError,
    atomic_write_bytes,
    new_id,
    now_iso,
)
from .models import (
    DEFAULT_PROJECT_SETTINGS,
    DISCUSSION_FOCUS_MODES,
    SUBTITLE_DISPLAY_MODES,
    TITLE_DISPLAY_MODES,
    adopted_pages_fingerprint,
    creative_intent_sha256,
    is_empty_creative_intent,
    normalize_project_settings,
    page_display_marks,
    page_manuscript_sha256,
    publication_digest,
    resolve_craft_rules,
    sha256_bytes,
    stable_json,
    storyboard_sha256,
    validate_creative_intent,
    validate_storyboard,
)

_UNTITLED = frozenset({"", "未命名主题", "新主题"})
_INTENT_SOURCES = frozenset({"manual", "extract", "extract_confirmed", "restore"})
_PUB_LIMITS = {"titles": 120, "bodies": 4000, "hashtags": 500}
_SEL_MAP = {"title_id": "titles", "body_id": "bodies", "hashtag_id": "hashtags"}
_PUB_CTX_FIELDS = frozenset({"mode", "part", "option_id", "label", "angle", "text"})
_PUB_CTX_MODES = frozenset({"discuss", "refine"})
_PUB_CTX_PARTS = frozenset({"", "titles", "bodies", "hashtags"})
_PUB_CTX_CAPS = {"option_id": 80, "label": 80, "angle": 120, "text": 4000}
_DISCUSSION_FOCUS_SET = frozenset(DISCUSSION_FOCUS_MODES)
_CHAT_OP_KINDS = frozenset({
    "discussion", "storyboard", "rewrite", "intent", "publication", "narrative_review", "work_review",
})
_CHAT_OP_LABELS = {
    "discussion": "生成回复",
    "storyboard": "生成或更新分镜",
    "rewrite": "改写单页分镜",
    "intent": "提炼创作意图",
    "publication": "整理发布文案",
    "narrative_review": "执行整篇叙事审查",
    "work_review": "执行整篇成稿复核",
}
MAX_CHAT_IMAGES = 4
MAX_CHAT_IMAGE_BYTES = 8_000_000
MAX_CHAT_IMAGES_TOTAL_BYTES = 20_000_000
DEFAULT_CHAT_IMAGE_PROMPT = "请看我发的图片，结合它聊聊想法。"
_CHAT_IMAGE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_PARTIAL_MARKER_RE = re.compile(r"(?:\r?\n)*\[\[\s*(?:TITLE|ACTION|RESEARCH_NOTES|RULE_SUGGESTION|[A-Z_]*)\s*(?:[:：][\s\S]*)?\Z")
_MAX_IMAGE_DIM = 16384
_JPEG_SOF_MARKERS = frozenset({
    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
})


def _bad(msg: str) -> NoReturn:
    raise ValueError(msg)


def _dims_ok(w: int, h: int) -> bool:
    return 1 <= w <= _MAX_IMAGE_DIM and 1 <= h <= _MAX_IMAGE_DIM


def _jpeg_dims(raw: bytes) -> tuple[int, int] | None:
    i, n = 2, len(raw)
    while i < n:
        if raw[i] != 0xFF:
            return None
        while i < n and raw[i] == 0xFF:
            i += 1
        if i >= n:
            return None
        marker = raw[i]
        i += 1
        if marker in (0x00, 0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
            continue
        if marker in (0xD9, 0xDA) or i + 2 > n:
            return None
        seg_len = struct.unpack(">H", raw[i : i + 2])[0]
        if seg_len < 2 or i + seg_len > n:
            return None
        if marker in _JPEG_SOF_MARKERS:
            if seg_len < 7:
                return None
            h, w = struct.unpack(">HH", raw[i + 3 : i + 7])
            return (w, h)
        i += seg_len
    return None


def _webp_dims(raw: bytes) -> tuple[int, int] | None:
    if len(raw) < 20 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
        return None
    chunk = raw[12:16]
    csize = struct.unpack("<I", raw[16:20])[0]
    if 20 + csize > len(raw):
        return None
    if chunk == b"VP8 " and csize >= 10 and len(raw) >= 30:
        if (raw[20] & 0x01) != 0 or raw[23:26] != b"\x9d\x01\x2a":
            return None
        return (struct.unpack("<H", raw[26:28])[0] & 0x3FFF, struct.unpack("<H", raw[28:30])[0] & 0x3FFF)
    if chunk == b"VP8L" and csize >= 5 and len(raw) >= 25 and raw[20] == 0x2F:
        bits = struct.unpack("<I", raw[21:25])[0]
        return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    if chunk == b"VP8X" and csize >= 10 and len(raw) >= 30:
        return (int.from_bytes(raw[24:27], "little") + 1, int.from_bytes(raw[27:30], "little") + 1)
    return None


def _validate_chat_image(raw: bytes) -> tuple[str, str]:
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        _bad("仅支持 PNG、JPEG、WebP 格式的有效图片。")
    data = bytes(raw)
    if len(data) > MAX_CHAT_IMAGE_BYTES:
        _bad("单张图片不能超过 8 MB。")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(data) >= 24 and data[12:16] == b"IHDR" and struct.unpack(">I", data[8:12])[0] == 13:
            w, h = struct.unpack(">II", data[16:24])
            if _dims_ok(w, h):
                return ("image/png", "png")
    elif data.startswith(b"\xff\xd8\xff"):
        dims = _jpeg_dims(data)
        if dims is not None and _dims_ok(*dims):
            return ("image/jpeg", "jpg")
    elif data.startswith(b"RIFF"):
        dims = _webp_dims(data)
        if dims is not None and _dims_ok(*dims):
            return ("image/webp", "webp")
    _bad("仅支持 PNG、JPEG、WebP 格式的有效图片。")


def _prepare_chat_images(images: list[tuple[bytes, str]] | None) -> list[tuple[bytes, str, str, str, str]]:
    if images is None:
        return []
    if not isinstance(images, (list, tuple)):
        _bad("附带图片参数必须是数组。")
    if len(images) > MAX_CHAT_IMAGES:
        _bad("单条消息最多附带 4 张图片。")
    out: list[tuple[bytes, str, str, str, str]] = []
    total_bytes = 0
    for idx, item in enumerate(images, 1):
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            _bad("附带图片格式不正确。")
        raw, name = item
        if not isinstance(raw, (bytes, bytearray)) or not isinstance(name, str):
            _bad("附带图片格式不正确。")
        data = bytes(raw)
        mime, ext = _validate_chat_image(data)
        total_bytes += len(data)
        if total_bytes > MAX_CHAT_IMAGES_TOTAL_BYTES:
            _bad("本条消息附带图片总大小不能超过 20 MB。")
        clean_name = name.strip()[:80] or f"图片 {idx}"
        out.append((data, clean_name, mime, ext, sha256_bytes(data)))
    return out


def _noop(_ev: dict[str, Any]) -> None:
    return None


def _parse_ps(raw_json: str | None) -> dict[str, Any]:
    out = normalize_project_settings(raw_json)
    if not isinstance(out.get("default_title_display"), str) or out["default_title_display"] not in ("", *TITLE_DISPLAY_MODES):
        out["default_title_display"] = ""
    if not isinstance(out.get("default_subtitle_display"), str) or out["default_subtitle_display"] not in ("", *SUBTITLE_DISPLAY_MODES):
        out["default_subtitle_display"] = ""
    return out


def _resolve_header_defaults(ctx: dict[str, Any]) -> tuple[str, str]:
    ps = ctx.get("project_settings") or {}
    gs = ctx.get("settings") or {}
    td = next(
        (v for v in (ps.get("default_title_display"), gs.get("default_title_display"), "first_page")
         if isinstance(v, str) and v in TITLE_DISPLAY_MODES),
        "first_page",
    )
    sd = next(
        (v for v in (ps.get("default_subtitle_display"), gs.get("default_subtitle_display"), "page_override")
         if isinstance(v, str) and v in SUBTITLE_DISPLAY_MODES),
        "page_override",
    )
    return td, sd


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


def _normalize_pub_context(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        _bad("发布文案上下文必须是对象。")
    if unknown := [k for k in raw if k not in _PUB_CTX_FIELDS]:
        _bad(f"不支持的发布文案上下文字段：{unknown[0]}")
    vals: dict[str, str] = {}
    for field, cap in _PUB_CTX_CAPS.items():
        if field in raw:
            val = raw[field]
            if not isinstance(val, str) or len(val) > cap:
                _bad(f"发布文案上下文的 {field} 必须是文字且不能超过 {cap} 字。")
            vals[field] = val.strip()
        else:
            vals[field] = ""
    if "part" in raw:
        raw_part = raw["part"]
        if not isinstance(raw_part, str) or raw_part.strip() not in _PUB_CTX_PARTS:
            _bad("发布文案上下文的 part 必须是 titles、bodies、hashtags 或留空。")
        part = raw_part.strip()
    else:
        part = ""
    if "mode" in raw:
        raw_mode = raw["mode"]
        if not isinstance(raw_mode, str) or raw_mode.strip() not in _PUB_CTX_MODES:
            _bad("发布文案上下文的 mode 必须是 discuss 或 refine。")
        mode = raw_mode.strip()
    else:
        mode = "refine" if vals["text"] else "discuss"
    if mode == "refine" and not vals["text"]:
        _bad("打磨候选内容不能为空。")
    return {"mode": mode, "part": part, **vals}


def _format_publication_chat_summary(parsed: dict[str, Any]) -> str:
    titles = parsed.get("titles") or []
    bodies = parsed.get("bodies") or []
    hashtags = parsed.get("hashtags") or []
    lines = [
        f"已为你整理本轮发布文案候选，共生成 {len(titles)} 条标题、{len(bodies)} 条正文、{len(hashtags)} 组标签：",
    ]
    if titles:
        lines.append("")
        lines.append("本次标题候选：")
        for item in titles:
            if not isinstance(item, dict):
                continue
            ang = str(item.get("angle") or "").strip()
            txt = str(item.get("text") or "").strip()
            if not txt:
                continue
            lines.append(f"- **{ang}**：{txt}" if ang else f"- {txt}")
    lines.append("")
    lines.append(
        "已同步写入右侧「发布文案」，可以直接选用同角度成套或自由混搭；"
        "如果想继续调整某个角度，直接在这里告诉我或点击候选旁的「发到讨论区打磨」。"
    )
    return "\n".join(lines)


def _jload_dict(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    with suppress(TypeError, ValueError):
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    return None


def _msg_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "work_id": row["work_id"],
        "role": row["role"],
        "content": row["content"],
        "created_at": row["created_at"],
        "meta": _jload_dict(row.get("meta_json")),
    }


def _sanitize_editorial(
    parsed: dict[str, Any], valid_page_keys: set[str], *, has_intent: bool,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in parsed.items():
        if key == "strengths":
            out[key] = [s.strip() for s in val if isinstance(s, str) and s.strip()][:4]
        elif key == "issues":
            clean_issues: list[dict[str, Any]] = []
            for item in val[:3]:
                seen_pks: set[str] = set()
                filtered_pks: list[str] = []
                for pk in item.get("affected_pages") or []:
                    if pk in valid_page_keys and pk not in seen_pks:
                        seen_pks.add(pk)
                        filtered_pks.append(pk)
                clean_issues.append({
                    "id": item["id"].strip(),
                    "category": item["category"],
                    "where": item["where"].strip(),
                    "affected_pages": filtered_pks,
                    "problem": item["problem"].strip(),
                    "evidence": item["evidence"].strip(),
                    "reader_impact": item["reader_impact"].strip(),
                    "minimal_fix": item["minimal_fix"].strip(),
                })
            out[key] = clean_issues
        elif isinstance(val, str):
            out[key] = val.strip()
        else:
            out[key] = val
    if not has_intent:
        out["intent_alignment"] = "no_intent"
    return out


class ChatService:
    """Manage streaming discussions, editable storyboards, and mix-and-match publication copy."""

    def __init__(
        self, db: Database, backend: ExecutionBackend, emit: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.backend = backend
        self._emit = emit or (lambda _ev, _pl: None)
        self._ops_lock = threading.RLock()
        self._active_ops: dict[tuple[str, str], dict[str, Any]] = {}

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
        ps, project_description = None, ""
        if work["project_id"] and (
            proj := self.db.query_one("SELECT description, settings_json FROM projects WHERE id = ? AND deleted_at IS NULL", (work["project_id"],))
        ):
            ps = _parse_ps(proj["settings_json"])
            project_description = proj["description"] or ""
        messages = self.db.query_all(
            "SELECT id, work_id, role, content, created_at, meta_json FROM messages WHERE work_id = ? ORDER BY id ASC",
            (work_id,),
        )
        sb_row = (
            self.db.query_one("SELECT * FROM storyboards WHERE work_id = ? AND revision = ?", (work_id, int(work["active_storyboard_rev"])))
            if int(work["active_storyboard_rev"]) > 0 else None
        )
        intent_rev = int(work.get("active_intent_rev") or 0)
        intent_row = (
            self.db.query_one("SELECT * FROM work_intents WHERE work_id = ? AND revision = ?", (work_id, intent_rev))
            if intent_rev > 0 else None
        )
        creative_intent: dict[str, Any] | None = None
        intent_sha = ""
        if intent_row is not None:
            parsed_intent = validate_creative_intent(json.loads(intent_row["intent_json"]))
            if not is_empty_creative_intent(parsed_intent):
                creative_intent = parsed_intent
                intent_sha = intent_row["content_sha256"] or creative_intent_sha256(parsed_intent)
        return {
            "work": work, "project_settings": ps, "project_description": project_description, "messages": messages,
            "storyboard": json.loads(sb_row["spec_json"]) if sb_row else None,
            "storyboard_row": sb_row, "creative_intent": creative_intent, "intent_sha256": intent_sha,
            "settings": self.db.get_settings(),
        }

    def _instructions(self, ctx: dict[str, Any]) -> str:
        s = ctx["settings"]
        return prompts.compose_instructions(s["system_prompt"], s["personal_prompt"], ctx["project_settings"])

    def _progress_emitter(
        self, work_id: str, task_id: str, kind: str, *, page_key: str = "",
    ) -> Callable[[dict[str, Any]], None]:
        def emit_progress(ev: dict[str, Any]) -> None:
            if isinstance(ev, dict) and ev.get("type") == "progress":
                phase = str(ev.get("phase") or "")
                msg = str(ev.get("message") or "")
                detail = str(ev.get("detail") or "")
                with self._ops_lock:
                    if (entry := self._active_ops.get((work_id, kind))) is not None:
                        if phase:
                            entry["phase"] = phase
                        joined = " · ".join(p for p in (msg, detail) if p)
                        if joined:
                            entry["message"] = joined
                self._emit(
                    "chat.progress",
                    {
                        "work_id": work_id,
                        "task_id": task_id,
                        "kind": kind,
                        "page_key": page_key,
                        "phase": phase,
                        "message": msg,
                        "detail": detail,
                    },
                )

        return emit_progress

    def _run_json(
        self, work_id: str, ctx: dict[str, Any], op: str, prompt: str, schema: dict[str, Any],
        task_id: str | None, on_event: Callable[[dict[str, Any]], None] = _noop,
    ) -> Any:
        req = ExecutionRequest(
            task_id=task_id or new_id(), operation=op, prompt=prompt, instructions=self._instructions(ctx),
            work_dir=self._work_tmp_dir(work_id), output_schema=schema, model=ctx["settings"]["model"] or None,
            reasoning_effort=ctx["settings"]["reasoning_effort"],
            stage_policy=policy_for(op), limits=limits_for(op),
        )
        return validate_json_output(self.backend.start(req, on_event).text, schema)

    def _resolve_attached_candidate(
        self, work_id: str, candidate_id: str, page_key: str, storyboard: dict[str, Any] | None,
    ) -> tuple[Path, dict[str, Any], dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM candidates WHERE id = ? AND work_id = ?", (candidate_id, work_id))
        if row is None or (page_key and row["page_key"] != page_key):
            raise NotFoundError("找不到对应的画稿候选。")
        img_path = self.db.safe_path(row["image_path"])
        if not img_path.is_file():
            raise NotFoundError("找不到对应的画稿图片文件。")
        if sha256_bytes(img_path.read_bytes()) != row["image_sha256"]:
            _bad("画稿图片文件校验失败，请重新绘制该页。")
        pk = row["page_key"]
        all_cands = self.db.query_all(
            "SELECT id FROM candidates WHERE work_id = ? AND page_key = ? ORDER BY created_at DESC, rowid DESC",
            (work_id, pk),
        )
        idx = next((i for i, r in enumerate(all_cands) if r["id"] == candidate_id), 0)
        version_label = f"版本 {max(1, len(all_cands) - idx)}"
        display_mark = page_display_marks(storyboard).get(pk, pk) if storyboard else pk
        page_spec = (
            next((p for p in (storyboard.get("pages") or []) if isinstance(p, dict) and p.get("page_key") == pk), None)
            if storyboard else None
        )
        tc, rev = _jload_dict(row.get("text_check_json")), _jload_dict(row.get("review_json"))
        issues: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for src in (tc, rev):
            for iss in (src or {}).get("issues") or []:
                if isinstance(iss, dict):
                    iid = str(iss.get("id") or "")
                    if iid and iid in seen_ids:
                        continue
                    if iid:
                        seen_ids.add(iid)
                    issues.append(iss)
        attached_meta = {
            "page_key": pk, "candidate_id": candidate_id,
            "version_label": version_label, "display_mark": display_mark,
        }
        attached_page = {
            **attached_meta, "page_spec": page_spec,
            "text_check_summary": str((tc or {}).get("summary") or "").strip(),
            "review_summary": str((rev or {}).get("summary") or "").strip(),
            "issues": issues,
        }
        return img_path, attached_meta, attached_page

    @staticmethod
    def _op_view(entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "kind": entry["kind"],
            "task_id": entry["task_id"],
            "page_key": entry["page_key"],
            "phase": entry["phase"],
            "message": entry["message"],
            "started_at": entry["started_at"],
            "stopping": bool(entry["stopping"]),
        }

    def _begin_op(
        self, work_id: str, kind: str, task_id: str, *, page_key: str = "", message: str = "",
    ) -> dict[str, Any]:
        with self._ops_lock:
            key = (work_id, kind)
            if key in self._active_ops:
                label = _CHAT_OP_LABELS.get(kind, "处理任务")
                raise ConflictError(f"当前作品正在{label}，请等待完成或先点击停止。")
            entry: dict[str, Any] = {
                "work_id": work_id,
                "kind": kind,
                "task_id": task_id,
                "task_ids": [task_id] if task_id else [],
                "page_key": page_key,
                "phase": "connecting",
                "message": message or "正在连接创作助手…",
                "started_at": now_iso(),
                "cancelled": False,
                "stopping": False,
            }
            self._active_ops[key] = entry
            view = self._op_view(entry)
        self._emit("chat.op.started", {"work_id": work_id, "op": view})
        return entry

    def _attach_op_task(self, entry: dict[str, Any], task_id: str) -> None:
        with self._ops_lock:
            if entry["cancelled"]:
                raise InterruptedError()
            if task_id and task_id not in entry["task_ids"]:
                entry["task_ids"].append(task_id)
            if task_id:
                entry["task_id"] = task_id

    def _end_op(
        self, work_id: str, kind: str, entry: dict[str, Any], *, stopped: bool = False,
    ) -> None:
        removed = False
        with self._ops_lock:
            key = (work_id, kind)
            cur = self._active_ops.get(key)
            if cur is entry:
                self._active_ops.pop(key, None)
                removed = True
        if removed:
            self._emit(
                "chat.op.finished",
                {
                    "work_id": work_id,
                    "kind": kind,
                    "page_key": entry.get("page_key", ""),
                    "stopped": bool(stopped),
                },
            )

    def active_ops(self, work_id: str) -> list[dict[str, Any]]:
        with self._ops_lock:
            items = [
                self._op_view(entry)
                for (wid, _kind), entry in self._active_ops.items()
                if wid == work_id
            ]
        items.sort(key=lambda x: (x["started_at"], x["kind"]))
        return items

    def cancel_operation(self, work_id: str, kind: str = "") -> dict[str, Any]:
        self._require_work(work_id)
        if not isinstance(kind, str):
            _bad("取消操作类型必须是文字。")
        clean_kind = kind.strip()
        if clean_kind and clean_kind not in _CHAT_OP_KINDS:
            _bad("不支持的取消操作类型。")
        kinds: list[str] = []
        task_ids: list[str] = []
        with self._ops_lock:
            targets = (
                [(work_id, clean_kind)]
                if clean_kind
                else [k for k in self._active_ops if k[0] == work_id]
            )
            for key in targets:
                entry = self._active_ops.get(key)
                if entry is None:
                    continue
                entry["cancelled"] = True
                entry["stopping"] = True
                kinds.append(entry["kind"])
                for tid in entry["task_ids"]:
                    if tid and tid not in task_ids:
                        task_ids.append(tid)
        for tid in task_ids:
            with suppress(Exception):
                self.backend.cancel(tid)
        return {"cancelled": bool(kinds), "kinds": kinds, "task_ids": task_ids}

    def _begin_discussion(self, work_id: str, task_id: str) -> dict[str, Any]:
        return self._begin_op(work_id, "discussion", task_id, message="正在连接创作助手…")

    def _end_discussion(self, work_id: str, entry: dict[str, Any], *, stopped: bool = False) -> None:
        self._end_op(work_id, "discussion", entry, stopped=stopped)

    def cancel_discussion(self, work_id: str) -> dict[str, Any]:
        res = self.cancel_operation(work_id, kind="discussion")
        return {
            "cancelled": bool(res["cancelled"]),
            "task_id": res["task_ids"][0] if res["task_ids"] else "",
        }

    def _resolve_existing_chat_images(
        self, work_id: str, raw_images: Any,
    ) -> tuple[list[Path], list[dict[str, Any]]]:
        if not isinstance(raw_images, list) or not raw_images:
            return [], []
        paths: list[Path] = []
        metas: list[dict[str, Any]] = []
        for item in raw_images:
            if not isinstance(item, dict):
                continue
            img_id = str(item.get("id") or "")
            ext = str(item.get("ext") or "")
            if not _CHAT_IMAGE_ID_RE.fullmatch(img_id) or ext not in ("png", "jpg", "webp"):
                raise NotFoundError("原消息附带的讨论图片已缺失，无法重新生成。")
            path = self.db.safe_path(f"works/{work_id}/chat_images/{img_id}.{ext}")
            if not path.is_file():
                raise NotFoundError("原消息附带的讨论图片文件已不存在，无法重新生成。")
            if sha256_bytes(path.read_bytes()) != item.get("sha256"):
                _bad("原消息附带的讨论图片文件校验失败，无法重新生成。")
            paths.append(path)
            metas.append(dict(item))
        return paths, metas

    def _cleanup_orphan_chat_images(self, work_id: str, deleted_rows: list[dict[str, Any]]) -> None:
        candidates: list[tuple[str, str]] = []
        for row in deleted_rows:
            meta = _jload_dict(row.get("meta_json"))
            imgs = (meta or {}).get("images")
            if isinstance(imgs, list):
                for item in imgs:
                    if isinstance(item, dict):
                        img_id, ext = str(item.get("id") or ""), str(item.get("ext") or "")
                        if _CHAT_IMAGE_ID_RE.fullmatch(img_id) and ext in ("png", "jpg", "webp"):
                            candidates.append((img_id, ext))
        if not candidates:
            return
        remaining_rows = self.db.query_all(
            "SELECT meta_json FROM messages WHERE work_id = ? AND meta_json != ''",
            (work_id,),
        )
        still_used: set[str] = set()
        for row in remaining_rows:
            meta = _jload_dict(row.get("meta_json"))
            imgs = (meta or {}).get("images")
            if isinstance(imgs, list):
                for item in imgs:
                    if isinstance(item, dict) and isinstance(item.get("id"), str):
                        still_used.add(item["id"])
        for img_id, ext in set(candidates):
            if img_id not in still_used:
                with suppress(OSError, ValueError):
                    self.db.safe_path(f"works/{work_id}/chat_images/{img_id}.{ext}").unlink(missing_ok=True)

    @staticmethod
    def _clean_stopped_reply(raw: str) -> str:
        t0, _ = prompts.extract_stream_rule_suggestion(raw)
        t1, _ = prompts.extract_stream_action(t0)
        t2, _ = prompts.extract_stream_research_notes(t1)
        t3, _ = prompts.extract_stream_title(t2)
        return _PARTIAL_MARKER_RE.sub("", t3).rstrip()

    def _execute_discussion(
        self,
        work_id: str,
        ctx: dict[str, Any],
        history: list[dict[str, Any]],
        user_msg: dict[str, Any],
        clean: str,
        *,
        tid: str,
        entry: dict[str, Any],
        focus: str,
        img_path: Path | None,
        attached_meta: dict[str, Any] | None,
        attached_page: dict[str, Any] | None,
        pub_ctx: dict[str, Any] | None,
        chat_img_paths: list[Path],
        chat_img_metas: list[dict[str, Any]],
    ) -> tuple[dict[str, Any] | None, str, bool]:
        need_title = ctx["work"]["title"].strip() in _UNTITLED
        prompt = prompts.discussion_prompt(
            ctx["work"]["materials"], history, clean,
            storyboard=ctx["storyboard"], need_title=need_title,
            attached_page=attached_page, publication_context=pub_ctx,
            chat_images=chat_img_metas or None,
            creative_intent=ctx["creative_intent"],
            discussion_focus=focus,
        )
        on_progress = self._progress_emitter(
            work_id, tid, "discussion", page_key=(attached_meta or {}).get("page_key", "")
        )
        streamed_parts: list[str] = []
        used_search_seen = False

        def on_event(ev: dict[str, Any]) -> None:
            nonlocal used_search_seen
            if not isinstance(ev, dict):
                return
            if ev.get("type") == "delta" and isinstance(ev.get("text"), str):
                streamed_parts.append(ev["text"])
                self._emit("chat.delta", {"work_id": work_id, "task_id": tid, "delta": ev["text"]})
            elif ev.get("type") == "progress":
                if ev.get("capability") == "search" and ev.get("state") == "completed":
                    used_search_seen = True
                on_progress(ev)

        req_images = ((img_path,) if img_path else ()) + tuple(chat_img_paths)
        req = ExecutionRequest(
            task_id=tid, operation="discussion", prompt=prompt, instructions=self._instructions(ctx),
            work_dir=self._work_tmp_dir(work_id), images=req_images,
            model=ctx["settings"]["model"] or None,
            reasoning_effort=ctx["settings"]["reasoning_effort"],
            stage_policy=policy_for("discussion"), limits=limits_for("discussion"),
        )
        try:
            if entry["cancelled"]:
                raise InterruptedError()
            exec_result = self.backend.start(req, on_event)
            if entry["cancelled"]:
                raise InterruptedError()
        except InterruptedError:
            partial_text = self._clean_stopped_reply("".join(streamed_parts))
            final_title = ctx["work"]["title"]
            assistant_msg: dict[str, Any] | None = None
            if partial_text:
                stop_meta: dict[str, Any] = {"stopped": True}
                if attached_meta:
                    stop_meta["page_context"] = attached_meta
                elif not pub_ctx:
                    if focus != "auto":
                        stop_meta["discussion_focus"] = focus
                    if used_search_seen:
                        stop_meta["used_search"] = True
                stop_ts = now_iso()
                with self.db.transaction():
                    self.db.execute("UPDATE works SET updated_at = ? WHERE id = ?", (stop_ts, work_id))
                    cur = self.db.execute(
                        "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'assistant', ?, ?, ?)",
                        (work_id, partial_text, stop_ts, json.dumps(stop_meta, ensure_ascii=False)),
                    )
                    assistant_row = self.db.query_one("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,))
                assert assistant_row is not None
                assistant_msg = _msg_view(assistant_row)
            self._emit("chat.done", {"work_id": work_id, "task_id": tid, "message": assistant_msg, "title": final_title, "stopped": True})
            return assistant_msg, final_title, True

        raw_reply = exec_result.text
        used_search = used_search_seen or ("search" in (exec_result.capabilities or set()))
        reply_no_rule, extracted_rule = prompts.extract_stream_rule_suggestion(raw_reply)
        reply_no_action, extracted_action = prompts.extract_stream_action(reply_no_rule)
        if extracted_rule is None:
            reply_no_action, extracted_rule = prompts.extract_stream_rule_suggestion(reply_no_action)
        reply_no_notes, extracted_notes = prompts.extract_stream_research_notes(reply_no_action)
        reply_text, extracted = prompts.extract_stream_title(reply_no_notes)
        if attached_meta:
            att_meta_obj: dict[str, Any] = {}
            if extracted_action:
                att_meta_obj["action"] = {**attached_meta, **extracted_action}
            else:
                att_meta_obj["page_context"] = attached_meta
            if extracted_rule:
                att_meta_obj["rule_suggestion"] = extracted_rule
            assistant_meta_json = json.dumps(att_meta_obj, ensure_ascii=False)
        else:
            assistant_meta: dict[str, Any] = {}
            if not pub_ctx:
                if focus != "auto":
                    assistant_meta["discussion_focus"] = focus
                if used_search:
                    assistant_meta["used_search"] = True
                if extracted_notes:
                    assistant_meta["research_notes"] = extracted_notes
            assistant_meta_json = json.dumps(assistant_meta, ensure_ascii=False) if assistant_meta else ""
        reply_ts, title_changed, final_title = now_iso(), False, ctx["work"]["title"]
        with self.db.transaction():
            if need_title and extracted:
                final_title, title_changed = extracted, True
                self.db.execute("UPDATE works SET title = ?, updated_at = ? WHERE id = ?", (final_title, reply_ts, work_id))
            else:
                self.db.execute("UPDATE works SET updated_at = ? WHERE id = ?", (reply_ts, work_id))
            cur = self.db.execute(
                "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'assistant', ?, ?, ?)",
                (work_id, reply_text, reply_ts, assistant_meta_json),
            )
            assistant_row = self.db.query_one("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,))
        assert assistant_row is not None
        assistant_msg = _msg_view(assistant_row)
        self._emit("chat.done", {"work_id": work_id, "task_id": tid, "message": assistant_msg, "title": final_title})
        if title_changed:
            self._emit("library.updated", {"work_id": work_id, "title": final_title})
        return assistant_msg, final_title, False

    def send_message(
        self, work_id: str, text: str, task_id: str | None = None,
        *, candidate_id: str = "", page_key: str = "",
        publication_context: dict[str, Any] | None = None,
        images: list[tuple[bytes, str]] | None = None,
        discussion_focus: str = "",
    ) -> dict[str, Any]:
        if not isinstance(text, str):
            _bad("消息内容不能为空，且不能超过 16000 字。")
        prepared_images = _prepare_chat_images(images)
        clean = text.strip()
        if not clean:
            if prepared_images:
                clean = DEFAULT_CHAT_IMAGE_PROMPT
            else:
                _bad("消息内容不能为空，且不能超过 16000 字。")
        if len(clean) > 16000:
            _bad("消息内容不能为空，且不能超过 16000 字。")
        if not isinstance(candidate_id, str) or not isinstance(page_key, str):
            _bad("附带画稿参数必须是文字。")
        cid, pk_arg = candidate_id.strip(), page_key.strip()
        if not cid and pk_arg:
            _bad("附带画稿讨论需要指定候选图。")
        pub_ctx = _normalize_pub_context(publication_context)
        if cid and pub_ctx:
            _bad("不能同时附带画稿与发布文案上下文。")
        if not isinstance(discussion_focus, str):
            _bad("讨论重点必须是文字。")
        focus = discussion_focus.strip() or "auto"
        if focus not in _DISCUSSION_FOCUS_SET:
            _bad("讨论重点只能是 auto、topic、research 或 structure。")
        if (cid or pub_ctx) and focus != "auto":
            _bad("附带画稿或发布文案讨论时不能同时指定创作讨论重点。")
        tid = task_id or new_id()
        entry = self._begin_discussion(work_id, tid)
        stopped = False
        try:
            ctx, ts = self._load_context(work_id), now_iso()
            img_path: Path | None = None
            attached_meta: dict[str, Any] | None = None
            attached_page: dict[str, Any] | None = None
            if cid:
                img_path, attached_meta, attached_page = self._resolve_attached_candidate(
                    work_id, cid, pk_arg, ctx["storyboard"]
                )
            chat_img_paths: list[Path] = []
            chat_img_metas: list[dict[str, Any]] = []
            try:
                for data, clean_name, mime, ext, digest in prepared_images:
                    img_id = new_id()
                    saved_path = self.db.safe_path(f"works/{work_id}/chat_images/{img_id}.{ext}")
                    atomic_write_bytes(saved_path, data)
                    chat_img_paths.append(saved_path)
                    chat_img_metas.append({
                        "id": img_id, "name": clean_name, "mime": mime, "ext": ext, "sha256": digest,
                    })
                user_meta: dict[str, Any] = {}
                if attached_meta:
                    user_meta["attachment"] = attached_meta
                elif pub_ctx:
                    user_meta["publication_focus"] = pub_ctx
                elif focus != "auto":
                    user_meta["discussion_focus"] = focus
                if chat_img_metas:
                    user_meta["images"] = chat_img_metas
                user_meta_json = json.dumps(user_meta, ensure_ascii=False) if user_meta else ""
                with self.db.transaction():
                    cur = self.db.execute(
                        "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'user', ?, ?, ?)",
                        (work_id, clean, ts, user_meta_json),
                    )
                    self.db.execute("UPDATE works SET updated_at = ? WHERE id = ?", (ts, work_id))
                    user_row = self.db.query_one("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,))
            except BaseException:
                for p in chat_img_paths:
                    with suppress(OSError):
                        p.unlink(missing_ok=True)
                raise
            assert user_row is not None
            user_msg = _msg_view(user_row)
            assistant_msg, final_title, stopped = self._execute_discussion(
                work_id, ctx, ctx["messages"], user_msg, clean,
                tid=tid, entry=entry, focus=focus,
                img_path=img_path, attached_meta=attached_meta, attached_page=attached_page,
                pub_ctx=pub_ctx, chat_img_paths=chat_img_paths, chat_img_metas=chat_img_metas,
            )
            res: dict[str, Any] = {"user_message": user_msg, "assistant_message": assistant_msg, "title": final_title}
            if stopped:
                res["stopped"] = True
            return res
        finally:
            self._end_discussion(work_id, entry, stopped=stopped)

    def _replay_user_message(
        self,
        work_id: str,
        message_id: int,
        *,
        new_text: str | None = None,
        discussion_focus: str = "",
        task_id: str | None = None,
        allow_assistant_target: bool = False,
    ) -> dict[str, Any]:
        if isinstance(message_id, bool) or not isinstance(message_id, int) or message_id <= 0:
            _bad("消息编号必须是正整数。")
        if new_text is not None:
            if not isinstance(new_text, str) or not (clean_new := new_text.strip()) or len(clean_new) > 16000:
                _bad("消息内容不能为空，且不能超过 16000 字。")
        else:
            clean_new = None
        if not isinstance(discussion_focus, str):
            _bad("讨论重点必须是文字。")
        raw_focus = discussion_focus.strip()
        if raw_focus and raw_focus not in _DISCUSSION_FOCUS_SET:
            _bad("讨论重点只能是 auto、topic、research 或 structure。")
        tid = task_id or new_id()
        entry = self._begin_discussion(work_id, tid)
        stopped = False
        try:
            ctx = self._load_context(work_id)
            target = self.db.query_one(
                "SELECT id, work_id, role, content, created_at, meta_json FROM messages WHERE id = ? AND work_id = ?",
                (message_id, work_id),
            )
            if target is None:
                raise NotFoundError("找不到对应的消息。")
            target_meta = _jload_dict(target.get("meta_json")) or {}
            if target["role"] == "assistant":
                if not allow_assistant_target:
                    _bad("只能编辑你发出的用户消息。")
                if target_meta.get("publication_result"):
                    _bad("这是发布文案整理记录，如需重新生成请使用「整理发布文案」按钮。")
                anchor = self.db.query_one(
                    "SELECT id, work_id, role, content, created_at, meta_json FROM messages "
                    "WHERE work_id = ? AND id < ? AND role = 'user' ORDER BY id DESC LIMIT 1",
                    (work_id, int(target["id"])),
                )
                if anchor is None:
                    _bad("找不到可重试的上一条用户消息。")
            elif target["role"] == "user":
                anchor = target
            else:
                _bad("该条消息不支持此操作。")

            anchor_id = int(anchor["id"])
            anchor_meta = _jload_dict(anchor.get("meta_json")) or {}
            if anchor_meta.get("publication_request"):
                _bad("这是发布文案整理记录，如需重新生成请使用「整理发布文案」按钮。")

            raw_att = anchor_meta.get("attachment")
            raw_pub = anchor_meta.get("publication_focus")
            img_path: Path | None = None
            attached_meta: dict[str, Any] | None = None
            attached_page: dict[str, Any] | None = None
            pub_ctx: dict[str, Any] | None = None
            if isinstance(raw_att, dict) and raw_att.get("candidate_id"):
                if raw_focus and raw_focus != "auto":
                    _bad("附带画稿或发布文案讨论时不能同时指定创作讨论重点。")
                img_path, attached_meta, attached_page = self._resolve_attached_candidate(
                    work_id, str(raw_att["candidate_id"]), str(raw_att.get("page_key") or ""), ctx["storyboard"]
                )
                focus = "auto"
            elif isinstance(raw_pub, dict) and raw_pub:
                if raw_focus and raw_focus != "auto":
                    _bad("附带画稿或发布文案讨论时不能同时指定创作讨论重点。")
                pub_ctx = _normalize_pub_context(raw_pub)
                focus = "auto"
            else:
                prev_focus = str(anchor_meta.get("discussion_focus") or "").strip()
                focus = raw_focus or (prev_focus if prev_focus in _DISCUSSION_FOCUS_SET else "auto")

            chat_img_paths, chat_img_metas = self._resolve_existing_chat_images(work_id, anchor_meta.get("images"))
            final_text = clean_new if clean_new is not None else str(anchor["content"] or "").strip()
            if not final_text:
                _bad("消息内容不能为空，且不能超过 16000 字。")

            updated_meta = dict(anchor_meta)
            if attached_meta:
                updated_meta["attachment"] = attached_meta
                updated_meta.pop("discussion_focus", None)
            elif pub_ctx:
                updated_meta["publication_focus"] = pub_ctx
                updated_meta.pop("discussion_focus", None)
            elif focus != "auto":
                updated_meta["discussion_focus"] = focus
            else:
                updated_meta.pop("discussion_focus", None)
            updated_meta_json = json.dumps(updated_meta, ensure_ascii=False) if updated_meta else ""

            ts = now_iso()
            with self.db.transaction():
                to_delete = self.db.query_all(
                    "SELECT id, meta_json FROM messages WHERE work_id = ? AND id > ?",
                    (work_id, anchor_id),
                )
                self.db.execute(
                    "UPDATE messages SET content = ?, meta_json = ? WHERE id = ? AND work_id = ?",
                    (final_text, updated_meta_json, anchor_id, work_id),
                )
                self.db.execute("DELETE FROM messages WHERE work_id = ? AND id > ?", (work_id, anchor_id))
                self.db.execute("UPDATE works SET updated_at = ? WHERE id = ?", (ts, work_id))
                anchor_row = self.db.query_one("SELECT * FROM messages WHERE id = ?", (anchor_id,))
            assert anchor_row is not None
            self._cleanup_orphan_chat_images(work_id, to_delete)
            user_msg = _msg_view(anchor_row)
            history = [m for m in ctx["messages"] if int(m["id"]) < anchor_id]
            assistant_msg, final_title, stopped = self._execute_discussion(
                work_id, ctx, history, user_msg, final_text,
                tid=tid, entry=entry, focus=focus,
                img_path=img_path, attached_meta=attached_meta, attached_page=attached_page,
                pub_ctx=pub_ctx, chat_img_paths=chat_img_paths, chat_img_metas=chat_img_metas,
            )
            return {
                "user_message": user_msg,
                "assistant_message": assistant_msg,
                "title": final_title,
                "deleted_count": len(to_delete),
                "stopped": stopped,
            }
        finally:
            self._end_discussion(work_id, entry, stopped=stopped)

    def retry_message(
        self, work_id: str, message_id: int, *, discussion_focus: str = "", task_id: str | None = None,
    ) -> dict[str, Any]:
        return self._replay_user_message(
            work_id, message_id, new_text=None, discussion_focus=discussion_focus,
            task_id=task_id, allow_assistant_target=True,
        )

    def edit_message(
        self, work_id: str, message_id: int, text: str, *, discussion_focus: str = "", task_id: str | None = None,
    ) -> dict[str, Any]:
        return self._replay_user_message(
            work_id, message_id, new_text=text, discussion_focus=discussion_focus,
            task_id=task_id, allow_assistant_target=False,
        )

    def read_chat_image(self, work_id: str, image_id: str) -> tuple[bytes, str, str]:
        self._require_work(work_id)
        if not isinstance(image_id, str) or not _CHAT_IMAGE_ID_RE.fullmatch(image_id):
            raise NotFoundError("找不到对应的讨论图片。")
        rows = self.db.query_all(
            "SELECT meta_json FROM messages WHERE work_id = ? AND meta_json LIKE ?",
            (work_id, f"%{image_id}%"),
        )
        meta_item: dict[str, Any] | None = None
        for row in rows:
            meta = _jload_dict(row.get("meta_json"))
            imgs = (meta or {}).get("images")
            if isinstance(imgs, list):
                for item in imgs:
                    if isinstance(item, dict) and item.get("id") == image_id:
                        meta_item = item
                        break
            if meta_item is not None:
                break
        if meta_item is None:
            raise NotFoundError("找不到对应的讨论图片。")
        ext = str(meta_item.get("ext") or "")
        if ext not in ("png", "jpg", "webp"):
            raise NotFoundError("找不到对应的讨论图片。")
        path = self.db.safe_path(f"works/{work_id}/chat_images/{image_id}.{ext}")
        if not path.is_file():
            raise NotFoundError("找不到对应的讨论图片文件。")
        data = path.read_bytes()
        if sha256_bytes(data) != meta_item.get("sha256"):
            _bad("讨论图片文件校验失败。")
        mime = str(meta_item.get("mime") or "application/octet-stream")
        base_name = str(meta_item.get("name") or f"image-{image_id[:8]}").strip() or f"image-{image_id[:8]}"
        filename = base_name if base_name.lower().endswith(f".{ext}") else f"{base_name}.{ext}"
        return data, mime, filename

    def get_intent(self, work_id: str) -> dict[str, Any]:
        work = self._require_work(work_id)
        active_rev = int(work.get("active_intent_rev") or 0)
        row = (
            self.db.query_one("SELECT * FROM work_intents WHERE work_id = ? AND revision = ?", (work_id, active_rev))
            if active_rev > 0 else None
        )
        if row is not None:
            intent = validate_creative_intent(json.loads(row["intent_json"]))
            is_empty = is_empty_creative_intent(intent)
            content_sha = "" if is_empty else (row["content_sha256"] or creative_intent_sha256(intent))
            revision = int(row["revision"])
            updated_at = row["created_at"]
        else:
            intent = validate_creative_intent({})
            is_empty = True
            content_sha = ""
            revision = 0
            updated_at = ""
        hist_rows = self.db.query_all(
            "SELECT revision, source, intent_json, content_sha256, created_at "
            "FROM work_intents WHERE work_id = ? ORDER BY revision DESC LIMIT 20",
            (work_id,),
        )
        history: list[dict[str, Any]] = []
        for hr in hist_rows:
            parsed = _jload_dict(hr.get("intent_json")) or {}
            history.append({
                "revision": int(hr["revision"]),
                "source": hr["source"],
                "content_sha256": hr["content_sha256"],
                "core_question": str(parsed.get("core_question") or ""),
                "thesis": str(parsed.get("thesis") or ""),
                "created_at": hr["created_at"],
            })
        return {
            "revision": revision,
            "intent": intent,
            "content_sha256": content_sha,
            "is_empty": is_empty,
            "updated_at": updated_at,
            "history": history,
        }

    def save_intent(
        self, work_id: str, intent: dict[str, Any], *,
        expected_revision: int | None = None, source: str = "manual",
    ) -> dict[str, Any]:
        if expected_revision is not None and (
            isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 0
        ):
            _bad("创作意图版本号必须是非负整数。")
        if not isinstance(source, str) or (clean_src := source.strip()) not in _INTENT_SOURCES:
            _bad("不支持的创作意图来源类型。")
        norm = validate_creative_intent(intent)
        digest, ts = creative_intent_sha256(norm), now_iso()
        with self.db.transaction():
            work = self._require_work(work_id)
            cur_rev = int(work.get("active_intent_rev") or 0)
            if expected_revision is not None and expected_revision != cur_rev:
                raise ConflictError("创作意图已被其他操作修改，请刷新后再保存。")
            new_rev = cur_rev + 1
            self.db.execute(
                "INSERT INTO work_intents(work_id, revision, source, intent_json, content_sha256, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (work_id, new_rev, clean_src, stable_json(norm), digest, ts),
            )
            self.db.execute(
                "UPDATE works SET active_intent_rev = ?, updated_at = ? WHERE id = ?",
                (new_rev, ts, work_id),
            )
        view = self.get_intent(work_id)
        self._emit(
            "intent.updated",
            {"work_id": work_id, "revision": view["revision"], "is_empty": view["is_empty"], "source": clean_src},
        )
        return view

    def restore_intent(self, work_id: str, revision: int) -> dict[str, Any]:
        if isinstance(revision, bool) or not isinstance(revision, int) or revision <= 0:
            _bad("要恢复的版本号必须是正整数。")
        ts = now_iso()
        with self.db.transaction():
            work = self._require_work(work_id)
            target = self.db.query_one(
                "SELECT intent_json FROM work_intents WHERE work_id = ? AND revision = ?",
                (work_id, revision),
            )
            if target is None:
                raise NotFoundError(f"找不到创作意图版本 v{revision}。")
            norm = validate_creative_intent(json.loads(target["intent_json"]))
            digest = creative_intent_sha256(norm)
            new_rev = int(work.get("active_intent_rev") or 0) + 1
            self.db.execute(
                "INSERT INTO work_intents(work_id, revision, source, intent_json, content_sha256, created_at) "
                "VALUES(?, ?, 'restore', ?, ?, ?)",
                (work_id, new_rev, stable_json(norm), digest, ts),
            )
            self.db.execute(
                "UPDATE works SET active_intent_rev = ?, updated_at = ? WHERE id = ?",
                (new_rev, ts, work_id),
            )
        view = self.get_intent(work_id)
        self._emit(
            "intent.updated",
            {"work_id": work_id, "revision": view["revision"], "is_empty": view["is_empty"], "source": "restore"},
        )
        return view

    def extract_intent(
        self, work_id: str, instruction: str = "", task_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(instruction, str) or len(instruction) > 4000:
            _bad("提炼补充说明必须是文字且不能超过 4000 字。")
        tid = task_id or new_id()
        entry = self._begin_op(work_id, "intent", tid, message="正在梳理讨论与分镜脉络…")
        stopped = False
        try:
            ctx = self._load_context(work_id)
            active_rev = int(ctx["work"].get("active_intent_rev") or 0)
            prompt = prompts.intent_extract_prompt(
                ctx["work"]["materials"], ctx["messages"],
                current_intent=ctx["creative_intent"],
                storyboard=ctx["storyboard"],
                instruction=instruction.strip(),
            )
            on_progress = self._progress_emitter(work_id, tid, "intent")
            if entry["cancelled"]:
                raise InterruptedError()
            parsed = self._run_json(
                work_id, ctx, "storyboard", prompt, prompts.INTENT_EXTRACT_SCHEMA, tid, on_event=on_progress,
            )
            if entry["cancelled"]:
                raise InterruptedError()
            return {
                "candidate": validate_creative_intent(parsed["intent"]),
                "note": str(parsed.get("note") or "").strip(),
                "based_on_revision": active_rev,
                "based_on_sha256": ctx["intent_sha256"],
            }
        except InterruptedError:
            stopped = True
            return {"stopped": True, "kind": "intent"}
        finally:
            self._end_op(work_id, "intent", entry, stopped=stopped)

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
        hist_rows = self.db.query_all(
            "SELECT revision, spec_json, content_sha256, created_at "
            "FROM storyboards WHERE work_id = ? ORDER BY revision DESC LIMIT 20",
            (work_id,),
        )
        history: list[dict[str, Any]] = []
        for hr in hist_rows:
            h_spec = _jload_dict(hr.get("spec_json")) or {}
            h_pages = h_spec.get("pages") if isinstance(h_spec.get("pages"), list) else []
            history.append({
                "revision": int(hr["revision"]),
                "title": str(h_spec.get("title") or "").strip(),
                "page_count": len(h_pages),
                "content_sha256": hr["content_sha256"],
                "created_at": hr["created_at"],
            })
        return {
            "revision": int(row["revision"]),
            "spec": spec,
            "content_sha256": row["content_sha256"],
            "page_marks": marks,
            "stale_pages": stale,
            "history": history,
        }

    def restore_storyboard(self, work_id: str, revision: int) -> dict[str, Any]:
        if isinstance(revision, bool) or not isinstance(revision, int) or revision <= 0:
            _bad("要恢复的分镜版本号必须是正整数。")
        self._require_work(work_id)
        target = self.db.query_one(
            "SELECT spec_json FROM storyboards WHERE work_id = ? AND revision = ?",
            (work_id, revision),
        )
        if target is None:
            raise NotFoundError(f"找不到分镜版本第 {revision} 版。")
        return self.save_storyboard(work_id, json.loads(target["spec_json"]))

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
        tid = task_id or new_id()
        entry = self._begin_op(work_id, "storyboard", tid, message="正在连接创作助手…")
        stopped = False
        try:
            ctx = self._load_context(work_id)
            default_td, default_sd = _resolve_header_defaults(ctx)
            cur_norm = validate_storyboard(ctx["storyboard"]) if ctx["storyboard"] is not None else None
            sb_rules = resolve_craft_rules(ctx["settings"].get("craft_rules"), ctx["project_settings"], stage="storyboard")
            prompt = prompts.storyboard_prompt(
                ctx["work"]["materials"], ctx["messages"], instruction=instruction.strip(),
                current_storyboard=cur_norm,
                default_appendix=bool((ctx["project_settings"] or {}).get("default_appendix", False)),
                default_title_display=default_td,
                default_subtitle_display=default_sd,
                creative_intent=ctx["creative_intent"],
                craft_rules=sb_rules,
            )
            on_progress = self._progress_emitter(work_id, tid, "storyboard")
            req = ExecutionRequest(
                task_id=tid, operation="storyboard", prompt=prompt, instructions=self._instructions(ctx),
                work_dir=self._work_tmp_dir(work_id), output_schema=prompts.STORYBOARD_SCHEMA, model=ctx["settings"]["model"] or None,
                reasoning_effort=ctx["settings"]["reasoning_effort"],
                stage_policy=policy_for("storyboard"), limits=limits_for("storyboard"),
            )
            if entry["cancelled"]:
                raise InterruptedError()
            raw_obj = validate_json_output(self.backend.start(req, on_progress).text, {"type": "object"})
            if entry["cancelled"]:
                raise InterruptedError()
            fb_td = cur_norm["title_display"] if cur_norm is not None else default_td
            fb_sd = cur_norm["subtitle_display"] if cur_norm is not None else default_sd
            if "title_display" not in raw_obj:
                raw_obj["title_display"] = fb_td
            if "subtitle_display" not in raw_obj:
                raw_obj["subtitle_display"] = fb_sd
            parsed = validate_json_output(json.dumps(raw_obj, ensure_ascii=False, allow_nan=False), prompts.STORYBOARD_SCHEMA)
            norm = validate_storyboard(parsed)
            on_progress({"type": "progress", "phase": "saving", "message": "正在校验并保存分镜…"})
            if entry["cancelled"]:
                raise InterruptedError()
            return self.save_storyboard(work_id, norm)
        except InterruptedError:
            stopped = True
            return {"stopped": True, "kind": "storyboard"}
        finally:
            self._end_op(work_id, "storyboard", entry, stopped=stopped)

    def rewrite_page(self, work_id: str, page_key: str, instruction: str, task_id: str | None = None) -> dict[str, Any]:
        if not isinstance(instruction, str) or not (clean := instruction.strip()) or len(clean) > 4000:
            _bad("改写要求不能为空，且不能超过 4000 字。")
        tid = task_id or new_id()
        entry = self._begin_op(work_id, "rewrite", tid, page_key=page_key, message="正在连接创作助手…")
        stopped = False
        try:
            ctx = self._load_context(work_id)
            if ctx["storyboard"] is None:
                _bad("当前作品还没有分镜，无法改写单页。")
            pages = ctx["storyboard"]["pages"]
            if (idx := next((i for i, p in enumerate(pages) if p.get("page_key") == page_key), None)) is None:
                raise NotFoundError(f"分镜中找不到页面「{page_key}」。")
            sb_rules = resolve_craft_rules(ctx["settings"].get("craft_rules"), ctx["project_settings"], stage="storyboard")
            on_progress = self._progress_emitter(work_id, tid, "rewrite", page_key=page_key)
            if entry["cancelled"]:
                raise InterruptedError()
            parsed = self._run_json(
                work_id, ctx, "storyboard",
                prompts.page_rewrite_prompt(
                    ctx["storyboard"], page_key, clean,
                    creative_intent=ctx["creative_intent"],
                    craft_rules=sb_rules,
                ),
                prompts.PAGE_REWRITE_SCHEMA, tid, on_event=on_progress,
            )
            if entry["cancelled"]:
                raise InterruptedError()
            new_page = {**parsed["page"], "page_key": page_key}
            norm = validate_storyboard({**ctx["storyboard"], "pages": [new_page if i == idx else p for i, p in enumerate(pages)]})
            on_progress({"type": "progress", "phase": "saving", "message": f"正在保存页面 {page_key} 的新版分镜…"})
            if entry["cancelled"]:
                raise InterruptedError()
            view = self.save_storyboard(work_id, norm)
            return {**view, "summary": parsed["summary"]}
        except InterruptedError:
            stopped = True
            return {"stopped": True, "kind": "rewrite", "page_key": page_key}
        finally:
            self._end_op(work_id, "rewrite", entry, stopped=stopped)

    def publication_content_digest(self, work_id: str) -> str:
        work = self._require_work(work_id)
        rev = int(work["active_storyboard_rev"])
        sb = self.db.query_one("SELECT content_sha256 FROM storyboards WHERE work_id = ? AND revision = ?", (work_id, rev)) if rev > 0 else None
        intent_rev = int(work.get("active_intent_rev") or 0)
        intent_row = self.db.query_one("SELECT content_sha256 FROM work_intents WHERE work_id = ? AND revision = ?", (work_id, intent_rev)) if intent_rev > 0 else None
        adopted = self.db.query_all(
            "SELECT p.page_key, c.image_sha256 FROM pages p JOIN candidates c ON c.id = p.adopted_candidate_id "
            "WHERE p.work_id = ? AND p.adopted_candidate_id IS NOT NULL ORDER BY p.sort_order ASC, p.page_key ASC", (work_id,),
        )
        return publication_digest(
            sb["content_sha256"] if sb else "",
            [[r["page_key"], r["image_sha256"]] for r in adopted],
            intent_row["content_sha256"] if intent_row else "",
        )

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

    def generate_publication(
        self, work_id: str, requirements: str | None = None, task_id: str | None = None,
        *, instruction: str = "", record_in_chat: bool = False,
        focus_option: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        req_opt = _check_req(requirements)
        if not isinstance(instruction, str) or len(instruction) > 4000:
            _bad("整理要求必须是文字且不能超过 4000 字。")
        if not isinstance(record_in_chat, bool):
            _bad("参数 record_in_chat 必须是布尔值。")
        clean_inst = instruction.strip()
        focus_opt = _normalize_pub_context(focus_option)
        tid = task_id or new_id()
        entry = self._begin_op(work_id, "publication", tid, message="正在整合分镜与讨论脉络…")
        stopped = False
        try:
            ctx = self._load_context(work_id)
            if ctx["storyboard"] is None:
                _bad("请先生成或保存分镜，再生成发布文案。")
            cur_pub = _parse_pub(self.db.query_one("SELECT * FROM publications WHERE work_id = ?", (work_id,)))
            req_text = cur_pub["requirements"] if req_opt is None else req_opt
            counts = (ctx["project_settings"] or DEFAULT_PROJECT_SETTINGS)["publication_counts"]
            on_progress = self._progress_emitter(work_id, tid, "publication")
            prompt = prompts.publication_prompt(
                ctx["storyboard"], requirements=req_text, counts=counts,
                materials=ctx["work"]["materials"], history=ctx["messages"],
                project_description=ctx.get("project_description", ""), existing_publication=cur_pub,
                instruction=clean_inst, focus_option=focus_opt,
                creative_intent=ctx["creative_intent"],
            )
            if entry["cancelled"]:
                raise InterruptedError()
            parsed = self._run_json(work_id, ctx, "publication", prompt, prompts.PUBLICATION_SCHEMA, tid, on_event=on_progress)
            if entry["cancelled"]:
                raise InterruptedError()
            on_progress({"type": "progress", "phase": "saving", "message": "正在保存发布文案候选…"})
            ts = now_iso()
            assistant_msg: dict[str, Any] | None = None
            with self.db.transaction():
                pub = _parse_pub(self.db.query_one("SELECT * FROM publications WHERE work_id = ?", (work_id,)))
                digest = self.publication_content_digest(work_id)
                pub["requirements"], pub["content_sha256"] = req_text, digest
                pub["titles"].extend({"id": new_id(), "angle": str(i.get("angle") or "").strip(), "text": i["text"].strip(), "content_sha256": digest, "created_at": ts} for i in parsed["titles"])
                pub["bodies"].extend({"id": new_id(), "angle": str(i.get("angle") or "").strip(), "text": i["text"].strip(), "content_sha256": digest, "created_at": ts} for i in parsed["bodies"])
                pub["hashtags"].extend({"id": new_id(), "text": i["text"].strip(), "content_sha256": digest, "created_at": ts} for i in parsed["hashtags"])
                self._upsert_pub(work_id, pub, ts)
                if record_in_chat:
                    user_text = clean_inst or (
                        "请围绕这条参考候选，帮我打磨并整理新的发布文案候选。"
                        if (focus_opt and focus_opt.get("text"))
                        else "请结合讨论记录与分镜，整理发布文案候选。"
                    )
                    user_meta = {"publication_request": True, **({"publication_focus": focus_opt} if focus_opt else {})}
                    self.db.execute(
                        "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'user', ?, ?, ?)",
                        (work_id, user_text, ts, json.dumps(user_meta, ensure_ascii=False)),
                    )
                    assistant_meta = {
                        "publication_result": {
                            "titles": len(parsed["titles"]),
                            "bodies": len(parsed["bodies"]),
                            "hashtags": len(parsed["hashtags"]),
                        }
                    }
                    cur = self.db.execute(
                        "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'assistant', ?, ?, ?)",
                        (work_id, _format_publication_chat_summary(parsed), ts, json.dumps(assistant_meta, ensure_ascii=False)),
                    )
                    assistant_row = self.db.query_one("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,))
                    assert assistant_row is not None
                    assistant_msg = _msg_view(assistant_row)
            self._emit("publication.updated", {"work_id": work_id})
            if record_in_chat and assistant_msg is not None:
                self._emit("chat.done", {"work_id": work_id, "task_id": tid, "message": assistant_msg, "title": ctx["work"]["title"]})
            return self.get_publication(work_id)
        except InterruptedError:
            stopped = True
            return {"stopped": True, "kind": "publication"}
        finally:
            self._end_op(work_id, "publication", entry, stopped=stopped)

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

    def _review_state_snapshot(self, work_id: str) -> dict[str, Any]:
        work = self._require_work(work_id)
        ps = None
        if work["project_id"] and (
            proj := self.db.query_one(
                "SELECT settings_json FROM projects WHERE id = ? AND deleted_at IS NULL",
                (work["project_id"],),
            )
        ):
            ps = _parse_ps(proj["settings_json"])
        sb_rev = int(work.get("active_storyboard_rev") or 0)
        sb_row = (
            self.db.query_one(
                "SELECT revision, spec_json, content_sha256 FROM storyboards WHERE work_id = ? AND revision = ?",
                (work_id, sb_rev),
            )
            if sb_rev > 0
            else None
        )
        spec = validate_storyboard(json.loads(sb_row["spec_json"])) if sb_row else None
        sb_sha = (sb_row["content_sha256"] or storyboard_sha256(spec)) if (sb_row and spec) else ""
        marks = page_display_marks(spec) if spec else {}

        intent_rev = int(work.get("active_intent_rev") or 0)
        intent_row = (
            self.db.query_one(
                "SELECT revision, intent_json, content_sha256 FROM work_intents WHERE work_id = ? AND revision = ?",
                (work_id, intent_rev),
            )
            if intent_rev > 0
            else None
        )
        creative_intent: dict[str, Any] | None = None
        intent_sha = ""
        if intent_row is not None:
            parsed_intent = validate_creative_intent(json.loads(intent_row["intent_json"]))
            if not is_empty_creative_intent(parsed_intent):
                creative_intent = parsed_intent
                intent_sha = intent_row["content_sha256"] or creative_intent_sha256(parsed_intent)

        adopted_rows = self.db.query_all(
            "SELECT p.page_key, p.role, p.sort_order, p.adopted_candidate_id AS candidate_id, "
            "c.manuscript_sha256, c.image_path, c.image_sha256 "
            "FROM pages p JOIN candidates c ON c.id = p.adopted_candidate_id AND c.work_id = p.work_id "
            "WHERE p.work_id = ? AND p.adopted_candidate_id IS NOT NULL "
            "ORDER BY p.sort_order ASC, p.page_key ASC",
            (work_id,),
        )
        adopted_in_order: list[dict[str, Any]] = []
        inspected_pages: list[dict[str, Any]] = []
        missing_pages: list[dict[str, Any]] = []
        stale_pages: list[dict[str, Any]] = []
        if spec is not None:
            by_key = {r["page_key"]: r for r in adopted_rows}
            for page in spec["pages"]:
                pk = page["page_key"]
                mark = marks[pk]
                role = page["role"]
                if (ar := by_key.get(pk)) is not None:
                    is_stale = ar["manuscript_sha256"] != page_manuscript_sha256(spec, pk)
                    adopted_in_order.append(ar)
                    inspected_pages.append({
                        "page_key": pk,
                        "page_mark": mark,
                        "role": role,
                        "candidate_id": ar["candidate_id"],
                        "image_sha256": ar["image_sha256"],
                        "stale": is_stale,
                    })
                    if is_stale:
                        stale_pages.append({
                            "page_key": pk,
                            "page_mark": mark,
                            "role": role,
                            "candidate_id": ar["candidate_id"],
                        })
                else:
                    missing_pages.append({"page_key": pk, "page_mark": mark, "role": role})
        else:
            adopted_in_order = adopted_rows

        return {
            "work": work,
            "project_settings": ps,
            "storyboard_rev": sb_rev,
            "storyboard_sha256": sb_sha,
            "spec": spec,
            "intent_rev": intent_rev,
            "intent_sha256": intent_sha,
            "creative_intent": creative_intent,
            "adopted_in_order": adopted_in_order,
            "adopted_fingerprint": adopted_pages_fingerprint(adopted_in_order),
            "inspected_pages": inspected_pages,
            "missing_pages": missing_pages,
            "stale_pages": stale_pages,
        }

    def _latest_review_row(self, work_id: str, kind: str) -> dict[str, Any] | None:
        return self.db.query_one(
            "SELECT * FROM work_reviews WHERE work_id = ? AND kind = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (work_id, kind),
        )

    def _review_view(
        self, row: dict[str, Any], cur_snap: dict[str, Any], *, reused: bool = False,
    ) -> dict[str, Any]:
        kind = row["kind"]
        stale_reasons: list[str] = []
        if row["storyboard_sha256"] != cur_snap["storyboard_sha256"]:
            stale_reasons.append("分镜已更新")
        if row["intent_sha256"] != cur_snap["intent_sha256"]:
            stale_reasons.append("创作意图已更新")
        if kind == "finished" and row["adopted_fingerprint"] != cur_snap["adopted_fingerprint"]:
            stale_reasons.append("已采用画稿版本已变更")
        view: dict[str, Any] = {
            "id": row["id"],
            "work_id": row["work_id"],
            "kind": kind,
            "status": row["status"],
            "storyboard_rev": int(row["storyboard_rev"]),
            "storyboard_sha256": row["storyboard_sha256"],
            "intent_rev": int(row["intent_rev"]),
            "intent_sha256": row["intent_sha256"],
            "editorial": _jload_dict(row.get("editorial_json")) or {},
            "stale": bool(stale_reasons),
            "stale_reasons": stale_reasons,
            "reused": reused,
            "created_at": row["created_at"],
        }
        if kind == "narrative":
            view["blind_read"] = _jload_dict(row.get("blind_read_json")) or {}
        else:
            view["adopted_fingerprint"] = row["adopted_fingerprint"] or ""
            view["coverage"] = _jload_dict(row.get("blind_read_json")) or {}
        return view

    def get_narrative_review(self, work_id: str) -> dict[str, Any] | None:
        snap = self._review_state_snapshot(work_id)
        if (row := self._latest_review_row(work_id, "narrative")) is None:
            return None
        return self._review_view(row, snap, reused=False)

    def run_narrative_review(
        self, work_id: str, *, force: bool = False, task_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(force, bool):
            _bad("参数 force 必须是布尔值。")
        tid = task_id or new_id()
        entry = self._begin_op(work_id, "narrative_review", f"{tid}-blind", message="第 1/2 步：陌生读者盲读…")
        stopped = False
        try:
            snap = self._review_state_snapshot(work_id)
            if snap["spec"] is None:
                _bad("请先生成或保存分镜，再发起整篇叙事审查。")
            if (
                not force
                and (existing := self._latest_review_row(work_id, "narrative")) is not None
                and existing["status"] == "ready"
                and existing["storyboard_sha256"] == snap["storyboard_sha256"]
                and existing["intent_sha256"] == snap["intent_sha256"]
            ):
                return self._review_view(existing, snap, reused=True)

            settings = self.db.get_settings()
            on_progress = self._progress_emitter(work_id, tid, "narrative_review")
            work_dir = self._work_tmp_dir(work_id)

            on_progress({"type": "progress", "phase": "blind_read", "message": "第一步：正在以陌生读者视角盲读整篇分镜…"})
            blind_tid = f"{tid}-blind"
            self._attach_op_task(entry, blind_tid)
            blind_req = ExecutionRequest(
                task_id=blind_tid,
                operation="review",
                prompt=prompts.blind_reader_prompt(snap["spec"]),
                instructions=prompts.BLIND_READER_INSTRUCTIONS,
                work_dir=work_dir,
                output_schema=prompts.BLIND_READER_SCHEMA,
                model=settings["model"] or None,
                reasoning_effort=settings["reasoning_effort"],
                stage_policy=policy_for("review"),
                limits=limits_for("review"),
            )
            blind_read = validate_json_output(
                self.backend.start(blind_req, on_progress).text,
                prompts.BLIND_READER_SCHEMA,
            )
            if entry["cancelled"]:
                raise InterruptedError()

            on_progress({"type": "progress", "phase": "editorial", "message": "第二步：正在对照创作意图与盲读反馈做编辑审查…"})
            editorial_tid = f"{tid}-editorial"
            self._attach_op_task(entry, editorial_tid)
            editorial_req = ExecutionRequest(
                task_id=editorial_tid,
                operation="review",
                prompt=prompts.narrative_editorial_prompt(
                    snap["spec"], blind_read, creative_intent=snap["creative_intent"],
                ),
                instructions=prompts.compose_instructions(
                    settings["system_prompt"], settings["personal_prompt"], snap["project_settings"],
                ),
                work_dir=work_dir,
                output_schema=prompts.NARRATIVE_EDITORIAL_SCHEMA,
                model=settings["model"] or None,
                reasoning_effort=settings["reasoning_effort"],
                stage_policy=policy_for("review"),
                limits=limits_for("review"),
            )
            raw_editorial = validate_json_output(
                self.backend.start(editorial_req, on_progress).text,
                prompts.NARRATIVE_EDITORIAL_SCHEMA,
            )
            if entry["cancelled"]:
                raise InterruptedError()
            valid_keys = {p["page_key"] for p in snap["spec"]["pages"]}
            editorial = _sanitize_editorial(
                raw_editorial, valid_keys, has_intent=snap["creative_intent"] is not None,
            )

            on_progress({"type": "progress", "phase": "saving", "message": "正在保存整篇叙事审查结果…"})
            rid, ts = new_id(), now_iso()
            with self.db.transaction():
                self._require_work(work_id)
                self.db.execute(
                    "INSERT INTO work_reviews(id, work_id, kind, storyboard_rev, storyboard_sha256, "
                    "intent_rev, intent_sha256, adopted_fingerprint, blind_read_json, editorial_json, status, created_at) "
                    "VALUES(?, ?, 'narrative', ?, ?, ?, ?, '', ?, ?, 'ready', ?)",
                    (
                        rid, work_id, snap["storyboard_rev"], snap["storyboard_sha256"],
                        snap["intent_rev"], snap["intent_sha256"],
                        stable_json(blind_read), stable_json(editorial), ts,
                    ),
                )
                self.db.execute("UPDATE works SET updated_at = ? WHERE id = ?", (ts, work_id))
                row = self.db.query_one("SELECT * FROM work_reviews WHERE id = ?", (rid,))
            assert row is not None
            cur_snap = self._review_state_snapshot(work_id)
            view = self._review_view(row, cur_snap, reused=False)
            self._emit("review.updated", {"work_id": work_id, "kind": "narrative"})
            return view
        except InterruptedError:
            stopped = True
            return {"stopped": True, "kind": "narrative_review"}
        finally:
            self._end_op(work_id, "narrative_review", entry, stopped=stopped)

    def get_work_review(self, work_id: str) -> dict[str, Any] | None:
        snap = self._review_state_snapshot(work_id)
        if (row := self._latest_review_row(work_id, "finished")) is None:
            return None
        return self._review_view(row, snap, reused=False)

    def run_work_review(
        self, work_id: str, *, force: bool = False, task_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(force, bool):
            _bad("参数 force 必须是布尔值。")
        tid = task_id or new_id()
        entry = self._begin_op(work_id, "work_review", tid, message="正在准备整篇成稿复核…")
        stopped = False
        try:
            snap = self._review_state_snapshot(work_id)
            if snap["spec"] is None:
                _bad("请先生成或保存分镜并采用至少 1 页成稿，再发起整篇成稿复核。")
            if not snap["adopted_in_order"]:
                _bad("当前作品还没有已采用的成稿页面，请先至少采用 1 页画稿后再复核。")

            image_paths: list[Path] = []
            for item in snap["adopted_in_order"]:
                img_path = self.db.safe_path(item["image_path"])
                if not img_path.is_file():
                    raise NotFoundError(f"页面「{item['page_key']}」的已采用画稿文件缺失，请重新绘制或切换版本。")
                if sha256_bytes(img_path.read_bytes()) != item["image_sha256"]:
                    _bad(f"页面「{item['page_key']}」的已采用画稿文件校验失败，请重新绘制该页。")
                image_paths.append(img_path)

            if (
                not force
                and (existing := self._latest_review_row(work_id, "finished")) is not None
                and existing["status"] == "ready"
                and existing["storyboard_sha256"] == snap["storyboard_sha256"]
                and existing["intent_sha256"] == snap["intent_sha256"]
                and existing["adopted_fingerprint"] == snap["adopted_fingerprint"]
            ):
                return self._review_view(existing, snap, reused=True)

            settings = self.db.get_settings()
            rev_rules = resolve_craft_rules(settings.get("craft_rules"), snap["project_settings"], stage="review")
            on_progress = self._progress_emitter(work_id, tid, "work_review")
            on_progress({
                "type": "progress",
                "phase": "reviewing",
                "message": f"正在审阅 {len(image_paths)} 张已采用成稿并核对整篇一致性…",
            })
            self._attach_op_task(entry, tid)
            req = ExecutionRequest(
                task_id=tid,
                operation="review",
                prompt=prompts.work_finished_review_prompt(
                    snap["spec"],
                    snap["inspected_pages"],
                    snap["missing_pages"],
                    snap["stale_pages"],
                    creative_intent=snap["creative_intent"],
                    craft_rules=rev_rules,
                ),
                instructions=prompts.compose_instructions(
                    settings["system_prompt"], settings["personal_prompt"], snap["project_settings"],
                ),
                work_dir=self._work_tmp_dir(work_id),
                images=tuple(image_paths),
                output_schema=prompts.WORK_FINISHED_REVIEW_SCHEMA,
                model=settings["model"] or None,
                reasoning_effort=settings["reasoning_effort"],
                stage_policy=policy_for("review"),
                limits=limits_for("review"),
            )
            raw_editorial = validate_json_output(
                self.backend.start(req, on_progress).text,
                prompts.WORK_FINISHED_REVIEW_SCHEMA,
            )
            if entry["cancelled"]:
                raise InterruptedError()
            valid_keys = {p["page_key"] for p in snap["spec"]["pages"]}
            editorial = _sanitize_editorial(
                raw_editorial, valid_keys, has_intent=snap["creative_intent"] is not None,
            )
            coverage = {
                "inspected_pages": snap["inspected_pages"],
                "missing_pages": snap["missing_pages"],
                "stale_pages": snap["stale_pages"],
                "inspected_count": len(snap["inspected_pages"]),
                "total_pages": len(snap["spec"]["pages"]),
            }

            on_progress({"type": "progress", "phase": "saving", "message": "正在保存整篇成稿复核结果…"})
            rid, ts = new_id(), now_iso()
            with self.db.transaction():
                self._require_work(work_id)
                self.db.execute(
                    "INSERT INTO work_reviews(id, work_id, kind, storyboard_rev, storyboard_sha256, "
                    "intent_rev, intent_sha256, adopted_fingerprint, blind_read_json, editorial_json, status, created_at) "
                    "VALUES(?, ?, 'finished', ?, ?, ?, ?, ?, ?, ?, 'ready', ?)",
                    (
                        rid, work_id, snap["storyboard_rev"], snap["storyboard_sha256"],
                        snap["intent_rev"], snap["intent_sha256"], snap["adopted_fingerprint"],
                        stable_json(coverage), stable_json(editorial), ts,
                    ),
                )
                self.db.execute("UPDATE works SET updated_at = ? WHERE id = ?", (ts, work_id))
                row = self.db.query_one("SELECT * FROM work_reviews WHERE id = ?", (rid,))
            assert row is not None
            cur_snap = self._review_state_snapshot(work_id)
            view = self._review_view(row, cur_snap, reused=False)
            self._emit("review.updated", {"work_id": work_id, "kind": "finished"})
            return view
        except InterruptedError:
            stopped = True
            return {"stopped": True, "kind": "work_review"}
        finally:
            self._end_op(work_id, "work_review", entry, stopped=stopped)
