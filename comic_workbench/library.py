"""Library domain service: projects, works, trash, reference images, and settings."""

from __future__ import annotations

import io
import json
import shutil
import struct
import zlib
from collections import defaultdict
from collections.abc import Callable
from typing import Any, NoReturn

from PIL import Image, UnidentifiedImageError

from .db import Database, NotFoundError, atomic_write_bytes, new_id, now_iso
from .models import (
    DEFAULT_PROJECT_SETTINGS,
    MAX_GLOBAL_CRAFT_RULES,
    MAX_PROJECT_CRAFT_RULES,
    SUBTITLE_DISPLAY_MODES,
    TITLE_DISPLAY_MODES,
    normalize_project_settings,
    sha256_bytes,
    validate_craft_rules,
    validate_disabled_rule_ids,
)

MAX_REF_BYTES = 8_000_000
REF_USE_MODES = ("appearance", "style", "composition")
_OWNERS = {"project": ("projects", "项目"), "work": ("works", "作品")}
_UNSET: Any = object()
_FORMATS = frozenset({"PNG", "JPEG", "WEBP"})
_PUB_KEYS = ("titles", "bodies", "hashtags")
_IMG_ERRS = (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError, EOFError, ValueError, zlib.error, struct.error)


def _bad(msg: str) -> NoReturn:
    raise ValueError(msg)


def _check_str(val: Any, lo: int, hi: int, label: str, *, strip: bool = True) -> str:
    if not isinstance(val, str):
        _bad(f"{label}必须是文字。")
    text = val.strip() if strip else val
    if len(text) < lo:
        _bad(f"{label}不能为空。")
    if len(text) > hi:
        _bad(f"{label}不能超过 {hi} 字。")
    return text


def _base_ps(src: dict[str, Any] | None = None) -> dict[str, Any]:
    return normalize_project_settings(src)


def _parse_ps(raw_json: str) -> dict[str, Any]:
    return normalize_project_settings(raw_json)


def _validate_ps(patch: dict[str, Any] | None, base: dict[str, Any] | None = None) -> dict[str, Any]:
    merged = _base_ps(base)
    if patch is None:
        return merged
    if not isinstance(patch, dict):
        _bad("项目设定必须是对象。")
    if bad := [k for k in patch if k not in DEFAULT_PROJECT_SETTINGS]:
        _bad(f"不支持的项目设定项：{bad[0]}")
    for k in ("characters", "palette", "text_style"):
        if k in patch:
            merged[k] = _check_str(patch[k], 0, 4000, f"项目设定 {k}")
    if "default_appendix" in patch:
        if not isinstance(patch["default_appendix"], bool):
            _bad("default_appendix 必须是布尔值。")
        merged["default_appendix"] = patch["default_appendix"]
    if "default_title_display" in patch:
        val = patch["default_title_display"]
        if not isinstance(val, str) or val not in ("", *TITLE_DISPLAY_MODES):
            _bad("项目默认主标题显示方式只能留空，或选择 first_page、every_page、none。")
        merged["default_title_display"] = val
    if "default_subtitle_display" in patch:
        val = patch["default_subtitle_display"]
        if not isinstance(val, str) or val not in ("", *SUBTITLE_DISPLAY_MODES):
            _bad("项目默认副标题显示方式只能留空，或选择 page_override、first_both、global_only、none。")
        merged["default_subtitle_display"] = val
    if "publication_counts" in patch:
        counts = patch["publication_counts"]
        if not isinstance(counts, dict) or any(k not in _PUB_KEYS for k in counts):
            _bad("publication_counts 必须是仅含 titles/bodies/hashtags 的对象。")
        for k, v in counts.items():
            if type(v) is not int or not (1 <= v <= 6):
                _bad(f"发布数量 {k} 必须是 1 到 6 之间的整数。")
            merged["publication_counts"][k] = v
    if "disabled_rule_ids" in patch:
        merged["disabled_rule_ids"] = validate_disabled_rule_ids(patch["disabled_rule_ids"])
    if "craft_rules" in patch:
        merged["craft_rules"] = validate_craft_rules(
            patch["craft_rules"], max_items=MAX_PROJECT_CRAFT_RULES, allow_builtin=False
        )
    return merged


def _normalize_png(data: bytes) -> bytes:
    if not isinstance(data, (bytes, bytearray)):
        _bad("参考图数据无效。")
    if not (32 <= len(raw := bytes(data)) <= MAX_REF_BYTES):
        _bad(f"参考图大小必须在 32 字节到 {MAX_REF_BYTES // 1_000_000}MB 之间。")
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if (fmt := img.format) in _FORMATS:
                img.verify()
        if fmt in _FORMATS:
            with Image.open(io.BytesIO(raw)) as img:
                img.load()
                img = img.convert("RGBA" if "A" in img.getbands() else "RGB") if img.mode not in ("RGB", "RGBA") else img
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                return buf.getvalue()
    except _IMG_ERRS as exc:
        raise ValueError("参考图文件已损坏或无法解析。") from exc
    _bad("参考图仅支持 PNG、JPEG 或 WEBP 格式。")


class LibraryService:
    """Manage unified projects, works, trash lifecycle, reference images, and settings."""

    def __init__(self, db: Database, emit: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self.db = db
        self._emit = emit or (lambda _ev, _pl: None)

    def _get_row(self, kind: str, item_id: str, *, include_deleted: bool = False, only_deleted: bool = False) -> dict[str, Any]:
        if kind not in _OWNERS:
            _bad("类型只能是 project 或 work。")
        table, label = _OWNERS[kind]
        cond = " AND deleted_at IS NOT NULL" if only_deleted else ("" if include_deleted else " AND deleted_at IS NULL")
        if (row := self.db.query_one(f"SELECT * FROM {table} WHERE id = ?{cond}", (item_id,))) is None:
            raise NotFoundError(f"{'回收站中' if only_deleted else ''}找不到{label}：{item_id}")
        return row

    def _proj_dict(self, row: dict[str, Any], **extra: Any) -> dict[str, Any]:
        return {
            "id": row["id"], "name": row["name"], "description": row["description"],
            "settings": _parse_ps(row["settings_json"]), "deleted_at": row["deleted_at"],
            "created_at": row["created_at"], "updated_at": row["updated_at"], **extra,
        }

    def list_library(self) -> dict[str, Any]:
        projects = self.db.query_all("SELECT * FROM projects WHERE deleted_at IS NULL ORDER BY updated_at DESC, created_at DESC")
        works = self.db.query_all("SELECT * FROM works WHERE deleted_at IS NULL ORDER BY updated_at DESC, created_at DESC")
        refs = self.db.query_all("SELECT * FROM reference_images WHERE owner_type = 'project' ORDER BY created_at ASC, id ASC")
        active_pids, by_proj, refs_by_p, standalone = {p["id"] for p in projects}, defaultdict(list), defaultdict(list), []
        for w in works:
            (by_proj[w["project_id"]] if w["project_id"] in active_pids else standalone).append(w)
        for r in refs:
            refs_by_p[r["owner_id"]].append(r)
        dp = self.db.query_one("SELECT COUNT(*) AS c FROM projects WHERE deleted_at IS NOT NULL")
        dw = self.db.query_one("SELECT COUNT(*) AS c FROM works WHERE deleted_at IS NOT NULL AND deleted_with_project = 0")
        return {
            "projects": [self._proj_dict(p, works=by_proj[p["id"]], references=refs_by_p[p["id"]]) for p in projects],
            "standalone_works": standalone,
            "trash_count": int(dp["c"] if dp else 0) + int(dw["c"] if dw else 0),
        }

    def create_project(self, name: str, description: str = "", settings: dict[str, Any] | None = None) -> dict[str, Any]:
        cname, cdesc, ps, pid, ts = _check_str(name, 1, 80, "项目名称"), _check_str(description, 0, 500, "项目说明"), _validate_ps(settings), new_id(), now_iso()
        with self.db.transaction():
            self.db.execute("INSERT INTO projects(id, name, description, settings_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?)", (pid, cname, cdesc, json.dumps(ps, ensure_ascii=False), ts, ts))
        self._emit("library.updated", {"project_id": pid})
        return self.get_project(pid)

    def get_project(self, project_id: str, include_deleted: bool = False) -> dict[str, Any]:
        row = self._get_row("project", project_id, include_deleted=include_deleted)
        works = self.db.query_all("SELECT * FROM works WHERE project_id = ? AND deleted_at IS NULL ORDER BY updated_at DESC, created_at DESC", (project_id,))
        return self._proj_dict(row, works=works, references=self.list_references("project", project_id))

    def update_project(self, project_id: str, name: str | None = None, description: str | None = None, settings: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.db.transaction():
            row = self._get_row("project", project_id)
            cur_ps = _parse_ps(row["settings_json"])
            self.db.execute(
                "UPDATE projects SET name = ?, description = ?, settings_json = ?, updated_at = ? WHERE id = ?",
                (row["name"] if name is None else _check_str(name, 1, 80, "项目名称"), row["description"] if description is None else _check_str(description, 0, 500, "项目说明"),
                 json.dumps(cur_ps if settings is None else _validate_ps(settings, cur_ps), ensure_ascii=False), now_iso(), project_id),
            )
        self._emit("library.updated", {"project_id": project_id})
        return self.get_project(project_id)

    def delete_project(self, project_id: str) -> dict[str, Any]:
        ts = now_iso()
        with self.db.transaction():
            self._get_row("project", project_id)
            self.db.execute("UPDATE projects SET deleted_at = ?, updated_at = ? WHERE id = ?", (ts, ts, project_id))
            deleted_works = self.db.execute("UPDATE works SET deleted_at = ?, deleted_with_project = 1, updated_at = ? WHERE project_id = ? AND deleted_at IS NULL", (ts, ts, project_id)).rowcount
        self._emit("library.updated", {"project_id": project_id})
        return {**self.get_project(project_id, include_deleted=True), "deleted_works": deleted_works}

    def create_work(self, title: str = "未命名主题", project_id: str | None = None) -> dict[str, Any]:
        clean, wid, ts = _check_str(title, 0, 120, "作品标题") or "未命名主题", new_id(), now_iso()
        with self.db.transaction():
            if project_id is not None:
                self._get_row("project", project_id)
            self.db.execute("INSERT INTO works(id, project_id, title, created_at, updated_at) VALUES(?, ?, ?, ?, ?)", (wid, project_id, clean, ts, ts))
        self._emit("library.updated", {"work_id": wid})
        return self.get_work(wid)

    def get_work(self, work_id: str, include_deleted: bool = False) -> dict[str, Any]:
        return self._get_row("work", work_id, include_deleted=include_deleted)

    def update_work(self, work_id: str, *, title: str | None = None, project_id: Any = _UNSET, materials: str | None = None, composer_draft: str | None = None) -> dict[str, Any]:
        with self.db.transaction():
            row = self._get_row("work", work_id)
            n_pid = row["project_id"] if project_id is _UNSET else project_id
            if project_id is not _UNSET and project_id is not None:
                self._get_row("project", project_id)
            self.db.execute(
                "UPDATE works SET title = ?, project_id = ?, materials = ?, composer_draft = ?, updated_at = ? WHERE id = ?",
                (row["title"] if title is None else _check_str(title, 1, 120, "作品标题"), n_pid,
                 row["materials"] if materials is None else _check_str(materials, 0, 100_000, "参考资料"),
                 row["composer_draft"] if composer_draft is None else _check_str(composer_draft, 0, 20_000, "草稿内容", strip=False), now_iso(), work_id),
            )
        self._emit("library.updated", {"work_id": work_id})
        return self.get_work(work_id)

    def delete_work(self, work_id: str) -> dict[str, Any]:
        ts = now_iso()
        with self.db.transaction():
            self._get_row("work", work_id)
            self.db.execute("UPDATE works SET deleted_at = ?, deleted_with_project = 0, updated_at = ? WHERE id = ?", (ts, ts, work_id))
        self._emit("library.updated", {"work_id": work_id})
        return self.get_work(work_id, include_deleted=True)

    def list_trash(self) -> dict[str, Any]:
        projects = [
            self._proj_dict(p, member_count=int((self.db.query_one("SELECT COUNT(*) AS c FROM works WHERE project_id = ? AND deleted_with_project = 1", (p["id"],)) or {"c": 0})["c"]))
            for p in self.db.query_all("SELECT * FROM projects WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC")
        ]
        works = self.db.query_all("SELECT * FROM works WHERE deleted_at IS NOT NULL AND deleted_with_project = 0 ORDER BY deleted_at DESC")
        return {"projects": projects, "works": works}

    def restore_trash(self, kind: str, item_id: str) -> dict[str, Any]:
        ts = now_iso()
        with self.db.transaction():
            row = self._get_row(kind, item_id, only_deleted=True)
            if kind == "project":
                self.db.execute("UPDATE projects SET deleted_at = NULL, updated_at = ? WHERE id = ?", (ts, item_id))
                self.db.execute("UPDATE works SET deleted_at = NULL, deleted_with_project = 0, updated_at = ? WHERE project_id = ? AND deleted_with_project = 1", (ts, item_id))
            else:
                pid = row["project_id"] if (row["project_id"] and self.db.query_one("SELECT id FROM projects WHERE id = ? AND deleted_at IS NULL", (row["project_id"],))) else None
                self.db.execute("UPDATE works SET project_id = ?, deleted_at = NULL, deleted_with_project = 0, updated_at = ? WHERE id = ?", (pid, ts, item_id))
        self._emit("library.updated", {f"{kind}_id": item_id})
        return self.get_project(item_id) if kind == "project" else self.get_work(item_id)

    def empty_trash(self, kind: str | None = None, item_id: str | None = None) -> dict[str, int]:
        if (kind is None) != (item_id is None) or (kind is not None and kind not in _OWNERS):
            _bad("清理回收站参数无效。")
        with self.db.transaction():
            if kind is None:
                pids = [r["id"] for r in self.db.query_all("SELECT id FROM projects WHERE deleted_at IS NOT NULL")]
                wids = [r["id"] for r in self.db.query_all("SELECT id FROM works WHERE deleted_at IS NOT NULL")]
            else:
                self._get_row(kind, str(item_id), only_deleted=True)
                pids = [str(item_id)] if kind == "project" else []
                wids = [r["id"] for r in self.db.query_all("SELECT id FROM works WHERE project_id = ? AND deleted_with_project = 1", (item_id,))] if kind == "project" else [str(item_id)]
            ref_paths = []
            for otype, oids in (("project", pids), ("work", wids)):
                for oid in oids:
                    ref_paths.extend(r["rel_path"] for r in self.db.query_all("SELECT rel_path FROM reference_images WHERE owner_type = ? AND owner_id = ?", (otype, oid)))
                    self.db.execute("DELETE FROM reference_images WHERE owner_type = ? AND owner_id = ?", (otype, oid))
            for wid in wids:
                self.db.execute("DELETE FROM works WHERE id = ?", (wid,))
            for pid in pids:
                self.db.execute("DELETE FROM projects WHERE id = ?", (pid,))
            unshared = [rp for rp in set(ref_paths) if not self.db.query_one("SELECT 1 FROM reference_images WHERE rel_path = ? LIMIT 1", (rp,))]
        for wid in wids:
            if (work_dir := self.db.safe_path(f"works/{wid}")).exists():
                shutil.rmtree(work_dir, ignore_errors=True)
        for rp in unshared:
            path = self.db.safe_path(rp)
            path.unlink(missing_ok=True)
            if path.parent.exists() and not any(path.parent.iterdir()):
                path.parent.rmdir()
        self._emit("library.updated", {"deleted_projects": len(pids), "deleted_works": len(wids)})
        return {"deleted_projects": len(pids), "deleted_works": len(wids)}

    def add_reference_image(
        self, owner_type: str, owner_id: str, data: bytes, name: str,
        use_mode: str = "appearance", source_work_id: str = "", source_page_key: str = "",
    ) -> dict[str, Any]:
        self._get_row(owner_type, owner_id)
        if use_mode not in REF_USE_MODES:
            _bad(f"参考图用途必须是 {', '.join(REF_USE_MODES)} 之一。")
        clean_name, png_bytes = _check_str(name, 0, 120, "参考图名称") or "参考图", _normalize_png(data)
        digest, ref_id, ts = sha256_bytes(png_bytes), new_id(), now_iso()
        rel_path = f"references/{owner_type}/{owner_id}/{digest}.png"
        atomic_write_bytes(self.db.safe_path(rel_path), png_bytes)
        with self.db.transaction():
            self._get_row(owner_type, owner_id)
            self.db.execute(
                "INSERT INTO reference_images(id, owner_type, owner_id, name, use_mode, rel_path, sha256, source_work_id, source_page_key, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ref_id, owner_type, owner_id, clean_name, use_mode, rel_path, digest, source_work_id or "", source_page_key or "", ts),
            )
        self._emit("library.updated", {"owner_type": owner_type, "owner_id": owner_id})
        return self.db.query_one("SELECT * FROM reference_images WHERE id = ?", (ref_id,)) or {}

    def adopt_page_as_reference(self, owner_type: str, owner_id: str, source_work_id: str, source_page_key: str, use_mode: str = "appearance") -> dict[str, Any]:
        work = self._get_row("work", source_work_id)
        if (page := self.db.query_one("SELECT adopted_candidate_id FROM pages WHERE work_id = ? AND page_key = ?", (source_work_id, source_page_key))) is None:
            raise NotFoundError(f"找不到页面：{source_page_key}")
        if not page["adopted_candidate_id"]:
            _bad("该页还没有已采用的成品图，无法设为参考图。")
        cand = self.db.query_one("SELECT image_path, image_sha256 FROM candidates WHERE id = ?", (page["adopted_candidate_id"],))
        if cand is None or not (img_path := self.db.safe_path(cand["image_path"])).is_file():
            raise NotFoundError("成品图文件不存在，无法设为参考图。")
        raw = img_path.read_bytes()
        if sha256_bytes(raw) != cand["image_sha256"]:
            _bad("成品图文件校验失败，无法设为参考图。")
        return self.add_reference_image(owner_type, owner_id, raw, name=f"{work['title']} · {source_page_key}"[:120], use_mode=use_mode, source_work_id=source_work_id, source_page_key=source_page_key)

    def list_references(self, owner_type: str, owner_id: str) -> list[dict[str, Any]]:
        if owner_type not in _OWNERS:
            _bad("owner_type 只能是 project 或 work。")
        return self.db.query_all("SELECT * FROM reference_images WHERE owner_type = ? AND owner_id = ? ORDER BY created_at ASC, id ASC", (owner_type, owner_id))

    def delete_reference_image(self, ref_id: str, owner_type: str | None = None, owner_id: str | None = None) -> None:
        if (owner_type is None) != (owner_id is None):
            _bad("参考图归属参数无效。")
        with self.db.transaction():
            if owner_type is not None and owner_id is not None:
                self._get_row(owner_type, owner_id)
            row = self.db.query_one("SELECT id, owner_type, owner_id, rel_path FROM reference_images WHERE id = ?", (ref_id,))
            if row is None or (owner_type is not None and (row["owner_type"], row["owner_id"]) != (owner_type, owner_id)):
                raise NotFoundError("参考图不存在。")
            self.db.execute("DELETE FROM reference_images WHERE id = ?", (ref_id,))
            shared = self.db.query_one("SELECT 1 FROM reference_images WHERE rel_path = ? LIMIT 1", (row["rel_path"],))
        if shared is None:
            self.db.safe_path(row["rel_path"]).unlink(missing_ok=True)
        self._emit("library.updated", {"ref_id": ref_id})

    def read_reference_image(self, ref_id: str) -> tuple[bytes, str, str]:
        row = self.db.query_one("SELECT owner_type, owner_id, name, rel_path, sha256 FROM reference_images WHERE id = ?", (ref_id,))
        if row is None or not (path := self.db.safe_path(row["rel_path"])).is_file():
            raise NotFoundError(f"找不到参考图：{ref_id}")
        self._get_row(row["owner_type"], row["owner_id"])
        data = path.read_bytes()
        if sha256_bytes(data) != row["sha256"]:
            _bad("参考图文件校验失败。")
        return data, "image/png", row["name"]

    def get_settings(self) -> dict[str, Any]:
        return self.db.get_settings()

    def update_settings(self, patch: dict[str, Any], expected_revision: int | None = None) -> dict[str, Any]:
        return self.db.update_settings(patch, expected_revision=expected_revision)

    def add_craft_rule(
        self,
        target: str,
        title: str,
        content: str,
        *,
        scope: str = "storyboard_review",
        project_id: str | None = None,
        source: str = "distilled",
    ) -> dict[str, Any]:
        clean_target = (target or "global").strip() if isinstance(target, str) else ""
        if clean_target not in ("global", "project"):
            _bad("规则保存目标只能是 global 或 project。")
        rule = validate_craft_rules(
            [{"title": title, "content": content, "scope": scope, "enabled": True, "builtin": False, "source": source}],
            max_items=1,
            allow_builtin=False,
        )[0]
        norm_key = (rule["title"].strip(), rule["content"].strip())
        if clean_target == "global":
            cur = self.db.get_settings()
            rules = [dict(r) for r in (cur.get("craft_rules") or [])]
            for existing in rules:
                if (str(existing.get("title") or "").strip(), str(existing.get("content") or "").strip()) == norm_key:
                    if not existing.get("enabled", True):
                        existing["enabled"] = True
                        saved = self.db.update_settings({"craft_rules": rules}, expected_revision=cur["revision"])
                        self._emit("settings.updated", {"revision": saved["revision"]})
                        return {"rule": existing, "added": False, "duplicate": True, "settings": saved}
                    return {"rule": existing, "added": False, "duplicate": True, "settings": cur}
            if len(rules) >= MAX_GLOBAL_CRAFT_RULES:
                _bad(f"全局规则最多保留 {MAX_GLOBAL_CRAFT_RULES} 条，请先在「创作设置」清理旧规则。")
            existing_ids = {str(r.get("id") or "") for r in rules}
            if rule["id"] in existing_ids:
                rule["id"] = f"rule_{new_id()[:12]}"
            rules.append(rule)
            saved = self.db.update_settings({"craft_rules": rules}, expected_revision=cur["revision"])
            self._emit("settings.updated", {"revision": saved["revision"]})
            return {"rule": rule, "added": True, "duplicate": False, "settings": saved}

        pid = (project_id or "").strip() if isinstance(project_id, str) else ""
        if not pid:
            _bad("保存到项目规则时必须指定项目。")
        proj = self.get_project(pid)
        ps = proj["settings"]
        rules = [dict(r) for r in (ps.get("craft_rules") or [])]
        for existing in rules:
            if (str(existing.get("title") or "").strip(), str(existing.get("content") or "").strip()) == norm_key:
                if not existing.get("enabled", True):
                    existing["enabled"] = True
                    saved_proj = self.update_project(pid, settings={"craft_rules": rules})
                    return {"rule": existing, "added": False, "duplicate": True, "project": saved_proj}
                return {"rule": existing, "added": False, "duplicate": True, "project": proj}
        if len(rules) >= MAX_PROJECT_CRAFT_RULES:
            _bad(f"单项目专属规则最多保留 {MAX_PROJECT_CRAFT_RULES} 条，请先在「项目设置」清理旧规则。")
        existing_ids = {str(r.get("id") or "") for r in rules}
        if rule["id"] in existing_ids:
            rule["id"] = f"rule_{new_id()[:12]}"
        rules.append(rule)
        saved_proj = self.update_project(pid, settings={"craft_rules": rules})
        return {"rule": rule, "added": True, "duplicate": False, "project": saved_proj}
