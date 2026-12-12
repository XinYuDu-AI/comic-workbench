"""Fixed-snapshot ZIP export service for Comic Workbench v1.0."""

from __future__ import annotations

import io
import json
import re
import zipfile
from typing import Any

from .db import ConflictError, Database, NotFoundError, now_iso
from .models import (
    effective_subtitle,
    is_empty_creative_intent,
    page_display_marks,
    page_manuscript_sha256,
    publication_digest,
    sha256_bytes,
    sha256_text,
    stable_json,
    validate_creative_intent,
)

_SLUG_RE = re.compile(r"[^\w\u4e00-\u9fff-]+")


def _safe_slug(title: str) -> str:
    return _SLUG_RE.sub("-", (title or "").strip()).strip("-_")[:60].strip("-_") or "comic"


def _pick(items: list[dict[str, Any]], oid: str | None) -> dict[str, Any] | None:
    return next((i for i in items if i.get("id") == oid), None) if oid else None


def _render_storyboard_md(spec: dict[str, Any] | None, marks: dict[str, str]) -> str:
    if not spec:
        return "# 分镜\n\n（当前作品尚未保存分镜）\n"
    lines = [f"# {spec.get('title', '未命名作品')}"]
    for label, key in (("副标题", "subtitle"), ("页脚", "footer"), ("核心问题", "core_question"), ("画面风格", "art_direction")):
        if val := str(spec.get(key) or "").strip():
            lines.append(f"- **{label}**：{val}")
    if chars := spec.get("characters") or []:
        lines.append("\n## 角色设定")
        lines.extend(
            f"- {c.get('name', '')}" + (f"：{c['appearance']}" if c.get("appearance") else "")
            for c in chars
        )
    for page in spec.get("pages") or []:
        pk = page["page_key"]
        role_label = "正文页" if page.get("role", "main") == "main" else "附页"
        lines.append(f"\n## {pk}（{role_label} · {marks.get(pk, '')}）")
        if sub := effective_subtitle(spec, page):
            lines.append(f"- 副标题：{sub}")
        if purpose := str(page.get("purpose") or "").strip():
            lines.append(f"- 本页目标：{purpose}")
        for idx, panel in enumerate(page.get("panels") or [], 1):
            lines.extend([f"\n### 第 {idx} 格", f"- 场景：{panel.get('scene', '')}"])
            if focus := str(panel.get("shot_focus") or "").strip():
                lines.append(f"- 镜头：{focus}")
            for dlg in panel.get("dialogue") or []:
                spk = f"{dlg['speaker']}：" if dlg.get("speaker") else ""
                lines.append(f"- 对白：{spk}{dlg.get('text', '')}")
            if label := str(panel.get("interface_label") or "").strip():
                lines.append(f"- 界面标签：{label}")
            if screen := str(panel.get("screen_text") or "").strip():
                lines.append(f"- 屏幕文字：\n```\n{screen}\n```")
            rows = (panel.get("diagram") or {}).get("rows") or []
            if rendered := " | ".join(" / ".join(r.get("items") or []) for r in rows if r.get("items")):
                lines.append(f"- 示意图：{rendered}")
    return "\n".join(lines) + "\n"


def _build_pub(
    pub_row: dict[str, Any] | None, sb_sha: str, adopted: list[dict[str, Any]], intent_sha: str = "",
) -> tuple[dict[str, Any], str]:
    cur_digest = publication_digest(
        sb_sha, [[r["page_key"], r["image_sha256"]] for r in adopted], intent_sha,
    )
    titles = json.loads(pub_row["titles_json"]) if pub_row and pub_row["titles_json"] else []
    bodies = json.loads(pub_row["bodies_json"]) if pub_row and pub_row["bodies_json"] else []
    hashtags = json.loads(pub_row["hashtags_json"]) if pub_row and pub_row["hashtags_json"] else []
    sel_raw = json.loads(pub_row["selected_json"]) if pub_row and pub_row["selected_json"] else {}
    selected = {k: sel_raw.get(k) for k in ("title_id", "body_id", "hashtag_id")}
    pub_sha = (pub_row["content_sha256"] or "") if pub_row else ""
    all_opts = [*titles, *bodies, *hashtags]
    resolved = {"title": _pick(titles, selected["title_id"]), "body": _pick(bodies, selected["body_id"]), "hashtag": _pick(hashtags, selected["hashtag_id"])}
    stale = bool(all_opts) and (pub_sha != cur_digest or any(o.get("content_sha256") != cur_digest for o in resolved.values() if o))
    payload = {
        "requirements": (pub_row["requirements"] or "") if pub_row else "",
        "titles": titles, "bodies": bodies, "hashtags": hashtags,
        "selected": selected, "resolved_selected": resolved,
        "content_sha256": pub_sha, "current_content_sha256": cur_digest, "stale": stale,
    }
    status = "已过期（内容有更新，请复核后再发布）" if stale else ("最新" if all_opts else "未生成")
    lines = ["# 发布文案", f"- 状态：{status}"]
    for label, key in (("已选标题", "title"), ("已选正文", "body"), ("已选标签", "hashtag")):
        item = resolved[key]
        lines.append(f"\n## {label}\n{item['text']}" if item else f"\n## {label}\n未选用")
    for label, part, sel_key in (("其余标题候选", titles, "title_id"), ("其余正文候选", bodies, "body_id"), ("其余标签候选", hashtags, "hashtag_id")):
        if rest := [i for i in part if i.get("id") != selected[sel_key]]:
            lines.append(f"\n## {label}")
            lines.extend(
                "- " + (f"[{i['angle']}] " if i.get("angle") else "") + f"{i['text']}"
                for i in rest
            )
    return payload, "\n".join(lines) + "\n"


class ExportService:
    """Create deterministic fixed-snapshot ZIP bundles containing adopted pages and audit reports."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def _read_snapshot_in_tx(self, work_id: str) -> dict[str, Any]:
        work = self.db.query_one("SELECT * FROM works WHERE id = ? AND deleted_at IS NULL", (work_id,))
        if work is None:
            raise NotFoundError(f"找不到作品：{work_id}")
        rev = int(work["active_storyboard_rev"])
        sb_row = self.db.query_one("SELECT * FROM storyboards WHERE work_id = ? AND revision = ?", (work_id, rev)) if rev > 0 else None
        intent_rev = int(work.get("active_intent_rev") or 0)
        intent_row = (
            self.db.query_one(
                "SELECT revision, source, intent_json, content_sha256, created_at "
                "FROM work_intents WHERE work_id = ? AND revision = ?",
                (work_id, intent_rev),
            )
            if intent_rev > 0 else None
        )
        adopted = self.db.query_all(
            "SELECT p.page_key, p.role, p.sort_order, p.adopted_at, c.id AS candidate_id, c.storyboard_rev, "
            "c.manuscript_sha256, c.image_path, c.image_sha256, c.text_check_json, c.review_json "
            "FROM pages p JOIN candidates c ON c.id = p.adopted_candidate_id "
            "WHERE p.work_id = ? AND p.adopted_candidate_id IS NOT NULL ORDER BY p.sort_order ASC, p.page_key ASC",
            (work_id,),
        )
        pub_row = self.db.query_one("SELECT * FROM publications WHERE work_id = ?", (work_id,))
        pub_fp = {k: (pub_row[k] if pub_row else "") for k in ("requirements", "titles_json", "bodies_json", "hashtags_json", "selected_json", "content_sha256")}
        intent_sha = intent_row["content_sha256"] if intent_row else ""
        fp_payload: dict[str, Any] = {
            "active_storyboard_rev": rev,
            "adopted": [[r["page_key"], r["role"], r["candidate_id"], r["image_sha256"], r["manuscript_sha256"]] for r in adopted],
            "publication": pub_fp,
        }
        if intent_sha:
            fp_payload["intent_sha256"] = intent_sha
        fp = sha256_text(stable_json(fp_payload))
        return {"work": work, "sb_row": sb_row, "intent_row": intent_row, "adopted": adopted, "pub_row": pub_row, "fingerprint": fp}

    def export_fingerprint(self, work_id: str) -> str:
        with self.db.transaction():
            return self._read_snapshot_in_tx(work_id)["fingerprint"]

    def export_zip(self, work_id: str, expected_fingerprint: str | None = None) -> tuple[bytes, str]:
        verified: list[tuple[str, bytes, dict[str, Any]]] = []
        with self.db.transaction():
            snap = self._read_snapshot_in_tx(work_id)
            if expected_fingerprint is not None and expected_fingerprint != snap["fingerprint"]:
                raise ConflictError("作品在导出前已发生变化，请刷新后再导出。")
            if not snap["adopted"]:
                raise ValueError("当前作品还没有已采用的成品页，无法导出。")
            for idx, row in enumerate(snap["adopted"], 1):
                img_path = self.db.safe_path(row["image_path"])
                if not img_path.is_file():
                    raise ValueError(f"页面 {row['page_key']} 的成品图文件缺失，无法导出。")
                raw = img_path.read_bytes()
                if sha256_bytes(raw) != row["image_sha256"]:
                    raise ValueError(f"页面 {row['page_key']} 的成品图校验失败，文件可能已损坏。")
                verified.append((f"pages/{idx:02d}_{row['page_key']}.png", raw, row))
        spec = json.loads(snap["sb_row"]["spec_json"]) if snap["sb_row"] else None
        sb_sha = snap["sb_row"]["content_sha256"] if snap["sb_row"] else ""
        intent_row = snap["intent_row"]
        intent_sha = intent_row["content_sha256"] if intent_row else ""
        marks = page_display_marks(spec) if spec else {}
        sb_json = {"revision": int(snap["work"]["active_storyboard_rev"]), "content_sha256": sb_sha, "page_marks": marks, "spec": spec}
        pub_json, pub_md = _build_pub(snap["pub_row"], sb_sha, snap["adopted"], intent_sha)
        report: dict[str, Any] = {
            "work_id": work_id, "title": snap["work"]["title"], "active_storyboard_rev": int(snap["work"]["active_storyboard_rev"]),
            "fingerprint": snap["fingerprint"], "exported_at": now_iso(),
            "pages": [
                {
                    "index": idx, "page_key": r["page_key"], "role": r["role"], "page_mark": marks.get(r["page_key"], ""),
                    "zip_path": zp, "candidate_id": r["candidate_id"], "adopted_at": r["adopted_at"],
                    "storyboard_rev": int(r["storyboard_rev"]), "image_sha256": r["image_sha256"],
                    "manuscript_sha256": r["manuscript_sha256"],
                    "stale": bool(spec and r["page_key"] in marks and r["manuscript_sha256"] != page_manuscript_sha256(spec, r["page_key"])),
                    "text_check": json.loads(r["text_check_json"]) if r["text_check_json"] else None,
                    "review": json.loads(r["review_json"]) if r["review_json"] else None,
                }
                for idx, (zp, _raw, r) in enumerate(verified, 1)
            ],
        }
        if intent_row is not None:
            parsed_intent = validate_creative_intent(json.loads(intent_row["intent_json"]))
            if not is_empty_creative_intent(parsed_intent):
                report["creative_intent"] = {
                    "revision": int(intent_row["revision"]),
                    "source": intent_row["source"],
                    "content_sha256": intent_sha,
                    "updated_at": intent_row["created_at"],
                    "intent": parsed_intent,
                }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for zp, raw, _r in verified:
                zf.writestr(zp, raw)
            zf.writestr("storyboard.json", json.dumps(sb_json, ensure_ascii=False, indent=2))
            zf.writestr("storyboard.md", _render_storyboard_md(spec, marks))
            zf.writestr("publication.json", json.dumps(pub_json, ensure_ascii=False, indent=2))
            zf.writestr("publication.md", pub_md)
            zf.writestr("report.json", json.dumps(report, ensure_ascii=False, indent=2))
        return buf.getvalue(), f"{_safe_slug(snap['work']['title'])}-comic.zip"
