"""Unit tests for Comic Workbench v1.0 domain services (library, chat, export)."""

from __future__ import annotations

import ast
import inspect
import io
import json
import sys
import tempfile
import threading
import unittest
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PIL import Image

PKG_ROOT = Path(__file__).resolve().parents[1]
if str(PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(PKG_ROOT))

from comic_workbench import prompts
from comic_workbench.backend import (
    ExecutionBackend,
    ExecutionError,
    ExecutionRequest,
    ExecutionResult,
)
from comic_workbench.chat import (
    DEFAULT_CHAT_IMAGE_PROMPT,
    MAX_CHAT_IMAGE_BYTES,
    ChatService,
    _validate_chat_image,
)
from comic_workbench.db import (
    ConflictError,
    Database,
    NotFoundError,
    atomic_write_bytes,
    new_id,
    now_iso,
)
from comic_workbench.export import ExportService
from comic_workbench.library import MAX_REF_BYTES, LibraryService
from comic_workbench.models import (
    MAX_STORYBOARD_PAGES,
    effective_page_header,
    page_manuscript_sha256,
    sha256_bytes,
)


def _make_img(fmt: str = "PNG", color: tuple[int, int, int] = (30, 120, 210), size: tuple[int, int] = (24, 24)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def _sample_spec(p1_text: str = "握手从 SYN 开始。", with_appendix: bool = False) -> dict[str, Any]:
    pages: list[dict[str, Any]] = [
        {
            "page_key": "p1", "role": "main", "subtitle": "第一次握手", "page_label": "", "purpose": "引出 SYN",
            "panels": [{
                "scene": "终端前工程师点击连接", "shot_focus": "终端窗口",
                "dialogue": [{"speaker": "小图", "text": p1_text}],
                "screen_text": "SYN seq=100", "interface_label": "TCP 客户端",
                "diagram": {"rows": [{"items": ["Client", "SYN", "Server"]}]},
            }],
        },
        {
            "page_key": "p2", "role": "main", "subtitle": "二次确认", "page_label": "", "purpose": "展示 SYN-ACK",
            "panels": [{
                "scene": "服务器返回确认包", "shot_focus": "数据包箭头",
                "dialogue": [{"speaker": "阿维", "text": "收到，回你 SYN-ACK。"}],
                "screen_text": "SYN-ACK ack=101", "interface_label": "服务端", "diagram": {},
            }],
        },
    ]
    if with_appendix:
        pages.append({
            "page_key": "a1", "role": "appendix", "subtitle": "一图复习", "page_label": "附页", "purpose": "总结互动",
            "panels": [{
                "scene": "白板总结三步流程图", "shot_focus": "三步清单",
                "dialogue": [{"speaker": "小图", "text": "你能画出四次挥手吗？"}],
                "screen_text": "", "interface_label": "复习卡", "diagram": {},
            }],
        })
    return {
        "title": "TCP 三次握手", "subtitle": "为什么不是两次", "footer": "@知识漫画",
        "core_question": "为什么建立可靠连接需要三次握手？", "art_direction": "清爽线条技术漫画",
        "characters": [{"name": "小图", "appearance": "蓝色连帽衫"}, {"name": "阿维", "appearance": "眼镜工程师"}],
        "pages": pages,
    }


class FakeBackend:
    """Deterministic synthetic ExecutionBackend for service tests."""

    def __init__(
        self,
        handler: Callable[[ExecutionRequest, Callable[[dict], None]], ExecutionResult],
        on_cancel: Callable[[str], None] | None = None,
    ) -> None:
        self._handler = handler
        self._on_cancel = on_cancel
        self.requests: list[ExecutionRequest] = []
        self.cancelled: list[str] = []

    def probe(self) -> dict[str, Any]:
        return {"ok": True, "backend": "fake"}

    def start(self, request: ExecutionRequest, on_event: Callable[[dict], None]) -> ExecutionResult:
        self.requests.append(request)
        return self._handler(request, on_event)

    def respond(self, task_id: str, request_id: str, answer: dict) -> None:
        return None

    def cancel(self, task_id: str) -> None:
        self.cancelled.append(task_id)
        if self._on_cancel is not None:
            self._on_cancel(task_id)


def _insert_candidate(
    db: Database, work_id: str, page_key: str, png_bytes: bytes, manuscript_sha: str,
    *, adopt: bool = True, storyboard_rev: int = 1,
    text_check: dict[str, Any] | None = None, review: dict[str, Any] | None = None,
) -> str:
    cid, digest, ts = new_id(), sha256_bytes(png_bytes), now_iso()
    rel = f"works/{work_id}/pages/{page_key}/{cid}.png"
    atomic_write_bytes(db.safe_path(rel), png_bytes)
    with db.transaction():
        db.execute(
            "INSERT INTO candidates(id, work_id, page_key, storyboard_rev, manuscript_sha256, image_path, "
            "image_sha256, text_check_json, review_json, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cid, work_id, page_key, storyboard_rev, manuscript_sha, rel, digest,
                json.dumps(text_check, ensure_ascii=False) if text_check is not None else None,
                json.dumps(review, ensure_ascii=False) if review is not None else None, ts,
            ),
        )
        if adopt:
            db.execute(
                "UPDATE pages SET adopted_candidate_id = ?, adopted_at = ? WHERE work_id = ? AND page_key = ?",
                (cid, ts, work_id, page_key),
            )
    return cid


class BaseServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(self.tmp.name)
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.emit = lambda ev, pl: self.events.append((ev, pl))
        self.library = LibraryService(self.db, emit=self.emit)
        self.export = ExportService(self.db)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()


class TestLibraryService(BaseServiceTest):
    def test_project_work_crud_settings_and_moves(self) -> None:
        proj = self.library.create_project(
            "网络基础", "计算机网络系列",
            {"characters": "小图", "default_appendix": True, "publication_counts": {"titles": 2, "bodies": 4}},
        )
        self.assertEqual(proj["settings"]["publication_counts"], {"titles": 2, "bodies": 4, "hashtags": 3})
        self.assertTrue(proj["settings"]["default_appendix"])

        with self.assertRaises(ValueError):
            self.library.create_project("", "空名称")
        with self.assertRaises(ValueError):
            self.library.create_project("x" * 81)
        with self.assertRaises(ValueError):
            self.library.create_project("长描述", "d" * 501)
        with self.assertRaises(ValueError):
            self.library.create_project("坏设定", settings={"unknown": 1})
        with self.assertRaises(ValueError):
            self.library.create_project("坏数量", settings={"publication_counts": {"titles": 7}})
        with self.assertRaises(ValueError):
            self.library.create_project("布尔数量", settings={"publication_counts": {"titles": True}})
        # Project header defaults: empty string (inherit) and valid enum values accepted; invalid rejected
        self.assertEqual(proj["settings"]["default_title_display"], "")
        self.assertEqual(proj["settings"]["default_subtitle_display"], "")
        p_hdr = self.library.create_project(
            "页眉配置项目",
            settings={"default_title_display": "every_page", "default_subtitle_display": "first_both"},
        )
        self.assertEqual(p_hdr["settings"]["default_title_display"], "every_page")
        self.assertEqual(p_hdr["settings"]["default_subtitle_display"], "first_both")
        p_hdr_reset = self.library.update_project(
            p_hdr["id"],
            settings={"default_title_display": "", "default_subtitle_display": "none"},
        )
        self.assertEqual(p_hdr_reset["settings"]["default_title_display"], "")
        self.assertEqual(p_hdr_reset["settings"]["default_subtitle_display"], "none")
        for bad_val in ("invalid", " ", 123, True, None):
            with self.assertRaises(ValueError):
                self.library.create_project("坏页眉1", settings={"default_title_display": bad_val})
            with self.assertRaises(ValueError):
                self.library.update_project(p_hdr["id"], settings={"default_subtitle_display": bad_val})
        # Corrupted stored value safely falls back to "" via _parse_ps
        with self.db.transaction():
            self.db.execute(
                "UPDATE projects SET settings_json = ? WHERE id = ?",
                (json.dumps({"default_title_display": "corrupted", "default_subtitle_display": 99}), p_hdr["id"]),
            )
        reloaded = self.library.get_project(p_hdr["id"])
        self.assertEqual(reloaded["settings"]["default_title_display"], "")
        self.assertEqual(reloaded["settings"]["default_subtitle_display"], "")
        self.library.delete_project(p_hdr["id"])
        self.library.empty_trash("project", p_hdr["id"])

        self.events.clear()
        updated_proj = self.library.update_project(proj["id"], name="网络核心", settings={"palette": "蓝白清爽"})
        self.assertEqual(updated_proj["name"], "网络核心")
        self.assertEqual(updated_proj["settings"]["palette"], "蓝白清爽")
        self.assertEqual(updated_proj["settings"]["characters"], "小图")
        self.assertTrue(any(ev == "library.updated" for ev, _ in self.events))

        w_proj = self.library.create_work("第一篇", project_id=proj["id"])
        w_solo = self.library.create_work()
        self.assertEqual(w_solo["title"], "未命名主题")
        self.assertIsNone(w_solo["project_id"])

        lib = self.library.list_library()
        self.assertEqual(len(lib["projects"]), 1)
        self.assertEqual([w["id"] for w in lib["projects"][0]["works"]], [w_proj["id"]])
        self.assertEqual([w["id"] for w in lib["standalone_works"]], [w_solo["id"]])
        self.assertEqual(lib["trash_count"], 0)

        # Move work out to standalone and another into project
        moved_out = self.library.update_work(w_proj["id"], project_id=None, materials="参考资料", composer_draft="草稿 ")
        self.assertIsNone(moved_out["project_id"])
        self.assertEqual(moved_out["composer_draft"], "草稿 ")
        moved_in = self.library.update_work(w_solo["id"], project_id=proj["id"], title="移入作品")
        self.assertEqual(moved_in["project_id"], proj["id"])

        with self.assertRaises(NotFoundError):
            self.library.create_work("无效归属", project_id="missing")

        # App settings delegation + optimistic concurrency
        s0 = self.library.get_settings()
        s1 = self.library.update_settings({"model": "gpt-5"}, expected_revision=s0["revision"])
        self.assertEqual(s1["model"], "gpt-5")
        with self.assertRaises(ConflictError):
            self.library.update_settings({"model": "old"}, expected_revision=s0["revision"])

    def test_trash_cascade_restore_detach_and_physical_empty(self) -> None:
        proj = self.library.create_project("系列 A")
        w1 = self.library.create_work("活跃 1", proj["id"])
        w2 = self.library.create_work("活跃 2", proj["id"])
        w3 = self.library.create_work("提前删除", proj["id"])
        ref_proj = self.library.add_reference_image("project", proj["id"], _make_img(color=(1, 2, 3)), "项目参考")
        ref_w2 = self.library.add_reference_image("work", w2["id"], _make_img(color=(4, 5, 6)), "作品参考")
        w2_asset = self.db.safe_path(f"works/{w2['id']}/pages/p1/a.png")
        atomic_write_bytes(w2_asset, _make_img())

        # Individually trash w3 BEFORE deleting project
        self.library.delete_work(w3["id"])
        self.assertEqual(self.library.list_library()["trash_count"], 1)

        # Delete project: cascades to w1 & w2 ONLY; w3 keeps deleted_with_project = 0
        self.library.delete_project(proj["id"])
        self.assertEqual(self.library.list_library()["trash_count"], 2)
        trash = self.library.list_trash()
        self.assertEqual(len(trash["projects"]), 1)
        self.assertEqual(trash["projects"][0]["member_count"], 2)
        self.assertEqual([w["id"] for w in trash["works"]], [w3["id"]])
        self.assertEqual(self.library.get_work(w3["id"], include_deleted=True)["deleted_with_project"], 0)
        self.assertEqual(self.library.get_work(w1["id"], include_deleted=True)["deleted_with_project"], 1)

        # Restore project: restores w1 & w2, leaves w3 in trash!
        restored_p = self.library.restore_trash("project", proj["id"])
        self.assertEqual({w["id"] for w in restored_p["works"]}, {w1["id"], w2["id"]})
        self.assertEqual([w["id"] for w in self.library.list_trash()["works"]], [w3["id"]])

        # Delete project again, then restore w1 while project is still deleted -> detaches to standalone
        self.library.delete_project(proj["id"])
        detached = self.library.restore_trash("work", w1["id"])
        self.assertIsNone(detached["project_id"])
        self.assertEqual([w["id"] for w in self.library.list_library()["standalone_works"]], [w1["id"]])

        # Permanently delete ONLY the trashed project -> deletes proj + w2, keeps individually-trashed w3!
        res_p = self.library.empty_trash("project", proj["id"])
        self.assertEqual(res_p, {"deleted_projects": 1, "deleted_works": 1})
        self.assertFalse(w2_asset.parent.parent.parent.exists())
        self.assertFalse(self.db.safe_path(ref_proj["rel_path"]).exists())
        self.assertFalse(self.db.safe_path(ref_w2["rel_path"]).exists())
        self.assertIsNone(self.db.query_one("SELECT id FROM projects WHERE id = ?", (proj["id"],)))
        self.assertIsNone(self.db.query_one("SELECT id FROM works WHERE id = ?", (w2["id"],)))
        # w3 remains in trash with project_id cleared by ON DELETE SET NULL
        w3_row = self.library.get_work(w3["id"], include_deleted=True)
        self.assertIsNone(w3_row["project_id"])
        self.assertEqual(self.library.list_library()["trash_count"], 1)

        # Permanently empty remaining trash (w3)
        res_all = self.library.empty_trash()
        self.assertEqual(res_all, {"deleted_projects": 0, "deleted_works": 1})
        self.assertIsNone(self.db.query_one("SELECT id FROM works WHERE id = ?", (w3["id"],)))
        self.assertEqual(self.library.list_library()["trash_count"], 0)

    def test_reference_images_validation_adopt_and_shared_unlink(self) -> None:
        proj = self.library.create_project("参考测试")
        work = self.library.create_work("来源作品", proj["id"])

        # PNG, JPEG, WEBP all normalized to PNG
        for fmt, col in (("PNG", (10, 20, 30)), ("JPEG", (40, 50, 60)), ("WEBP", (70, 80, 90))):
            ref = self.library.add_reference_image("project", proj["id"], _make_img(fmt, col), f"图-{fmt}", "style")
            data, mime, name = self.library.read_reference_image(ref["id"])
            self.assertEqual(mime, "image/png")
            self.assertEqual(name, f"图-{fmt}")
            self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))

        # Validation failures
        with self.assertRaises(ValueError):
            self.library.add_reference_image("project", proj["id"], b"short", "太小")
        with self.assertRaises(ValueError):
            self.library.add_reference_image("project", proj["id"], b"\x00" * (MAX_REF_BYTES + 1), "超大")
        with self.assertRaises(ValueError):
            self.library.add_reference_image("project", proj["id"], b"not-an-image-" * 10, "损坏")
        # Truncated and CRC-corrupted PNG streams must raise ValueError (not SyntaxError/EOFError/zlib.error)
        valid_png = _make_img("PNG", (120, 130, 140), size=(64, 64))
        truncated_png = valid_png[:45]
        crc_corrupted = bytearray(valid_png)
        idat_idx = crc_corrupted.find(b"IDAT")
        self.assertGreater(idat_idx, 0)
        crc_corrupted[idat_idx + 6] ^= 0xFF
        with self.assertRaisesRegex(ValueError, "已损坏或无法解析"):
            self.library.add_reference_image("project", proj["id"], truncated_png, "截断PNG")
        with self.assertRaisesRegex(ValueError, "已损坏或无法解析"):
            self.library.add_reference_image("project", proj["id"], bytes(crc_corrupted), "CRC损坏PNG")
        with self.assertRaisesRegex(ValueError, "仅支持 PNG、JPEG 或 WEBP"):
            self.library.add_reference_image("project", proj["id"], _make_img("GIF"), "不支持格式")
        with self.assertRaises(ValueError):
            self.library.add_reference_image("project", proj["id"], _make_img(), "坏用途", use_mode="invalid")

        # Shared rel_path unlink safety (same normalized PNG added twice to same owner)
        same_png = _make_img("PNG", (200, 100, 50))
        r1 = self.library.add_reference_image("work", work["id"], same_png, "副本1")
        r2 = self.library.add_reference_image("work", work["id"], same_png, "副本2")
        self.assertEqual(r1["rel_path"], r2["rel_path"])
        self.library.delete_reference_image(r1["id"])
        self.assertTrue(self.db.safe_path(r2["rel_path"]).is_file())
        self.library.delete_reference_image(r2["id"])
        self.assertFalse(self.db.safe_path(r2["rel_path"]).exists())

        # adopt_page_as_reference copies image bytes only (no dialogue/storyboard)
        chat = ChatService(self.db, FakeBackend(lambda _r, _e: ExecutionResult()))
        chat.save_storyboard(work["id"], _sample_spec())
        with self.assertRaises(ValueError):
            self.library.adopt_page_as_reference("project", proj["id"], work["id"], "p1")
        page_png = _make_img("PNG", (12, 34, 56))
        _insert_candidate(self.db, work["id"], "p1", page_png, page_manuscript_sha256(_sample_spec(), "p1"))
        target_work = self.library.create_work("目标作品")
        adopted_ref = self.library.adopt_page_as_reference("work", target_work["id"], work["id"], "p1", "composition")
        self.assertEqual(adopted_ref["source_work_id"], work["id"])
        self.assertEqual(adopted_ref["source_page_key"], "p1")
        self.assertEqual(self.db.query_all("SELECT id FROM messages WHERE work_id = ?", (target_work["id"],)), [])
        self.assertIsNone(chat.get_storyboard(target_work["id"]))


class TestChatAndExportServices(BaseServiceTest):
    def test_streaming_discussion_and_title_extraction(self) -> None:
        work = self.library.create_work()  # 未命名主题
        turns = iter([
            ("好主意，我们可以用快递签收来比喻。\n[[TITLE: TCP 三次握手]]", ["好主意，", "我们可以用快递签收来比喻。"]),
            ("第二轮补充细节。\n[[TITLE: 不应覆盖的新标题]]", ["第二轮", "补充细节。"]),
        ])

        def handle(req: ExecutionRequest, on_event: Callable[[dict], None]) -> ExecutionResult:
            full, chunks = next(turns)
            for ch in chunks:
                on_event({"type": "delta", "text": ch})
            return ExecutionResult(text=full)

        backend = FakeBackend(handle)
        self.assertIsInstance(backend, ExecutionBackend)
        chat = ChatService(self.db, backend, emit=self.emit)

        r1 = chat.send_message(work["id"], "想画一篇讲 TCP 握手的漫画", task_id="t1")
        self.assertEqual(r1["title"], "TCP 三次握手")
        self.assertEqual(r1["assistant_message"]["content"], "好主意，我们可以用快递签收来比喻。")
        self.assertEqual(self.library.get_work(work["id"])["title"], "TCP 三次握手")
        deltas = [pl["delta"] for ev, pl in self.events if ev == "chat.delta" and pl["task_id"] == "t1"]
        self.assertEqual(deltas, ["好主意，", "我们可以用快递签收来比喻。"])
        self.assertTrue(any(ev == "chat.done" for ev, _ in self.events))
        self.assertTrue(any(ev == "library.updated" and pl.get("title") == "TCP 三次握手" for ev, pl in self.events))

        # Subsequent turn does NOT overwrite already-renamed title
        r2 = chat.send_message(work["id"], "再加上超时重传")
        self.assertEqual(r2["title"], "TCP 三次握手")
        self.assertEqual(self.library.get_work(work["id"])["title"], "TCP 三次握手")
        self.assertNotIn("[[TITLE:", backend.requests[1].prompt)
        self.assertEqual(backend.requests[1].images, ())
        self.assertIsNone(r2["user_message"]["meta"])
        self.assertIsNone(r2["assistant_message"]["meta"])

    def test_attached_candidate_discussion_passes_image_and_persists_meta(self) -> None:
        work = self.library.create_work("画稿诊断作品")
        other_work = self.library.create_work("另一篇作品")
        spec = _sample_spec()
        chat_stub = ChatService(self.db, FakeBackend(lambda _r, _e: ExecutionResult()))
        chat_stub.save_storyboard(work["id"], spec)
        p1_sha = page_manuscript_sha256(spec, "p1")
        c_old = _insert_candidate(
            self.db, work["id"], "p1", _make_img(color=(10, 20, 30)), p1_sha, adopt=False,
            text_check={"summary": "发现 1 处对白差异。", "issues": [{"id": "t1", "location": "第 1 格", "observed": "错字", "expected": "正字"}]},
            review={"summary": "笔记本存在双屏透视冲突。", "issues": [{"id": "r1", "location": "第 1 格", "observed": "双屏", "expected": "单面屏"}]},
        )
        _insert_candidate(self.db, work["id"], "p1", _make_img(color=(40, 50, 60)), p1_sha, adopt=True)

        action_json = json.dumps({
            "recommended_mode": "rewrite_and_redraw",
            "positive_instruction": "第1格采用角色右后方视角，笔记本单面屏朝内，充电线接左侧边。",
            "storyboard_rewrite_instruction": "将第1格改为侧后方视角并明确单面屏结构。",
        }, ensure_ascii=False)

        def handle(req: ExecutionRequest, on_event: Callable[[dict], None]) -> ExecutionResult:
            full = f"根因是分镜机位描述冲突，建议先改单页分镜再干净重画。\n[[ACTION: {action_json}]]"
            on_event({"type": "delta", "text": "根因是分镜机位描述冲突"})
            return ExecutionResult(text=full)

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)
        self.events.clear()

        res = chat.send_message(work["id"], "第1格为什么画出了双屏？", candidate_id=c_old, page_key="p1")
        self.assertEqual(len(backend.requests), 1)
        req = backend.requests[0]
        self.assertEqual(req.operation, "discussion")
        self.assertEqual(len(req.images), 1)
        self.assertTrue(req.images[0].is_file())
        self.assertIn("版本 1", req.prompt)
        self.assertIn("1/2", req.prompt)
        self.assertIn("发现 1 处对白差异", req.prompt)
        self.assertIn("笔记本存在双屏透视冲突", req.prompt)
        self.assertIn("[[ACTION:", req.prompt)

        expected_att = {
            "page_key": "p1", "candidate_id": c_old,
            "version_label": "版本 1", "display_mark": "1/2",
        }
        self.assertEqual(res["user_message"]["meta"], {"attachment": expected_att})
        self.assertEqual(res["assistant_message"]["content"], "根因是分镜机位描述冲突，建议先改单页分镜再干净重画。")
        self.assertNotIn("[[ACTION:", res["assistant_message"]["content"])
        self.assertEqual(res["assistant_message"]["meta"], {
            "action": {
                **expected_att,
                "recommended_mode": "rewrite_and_redraw",
                "positive_instruction": "第1格采用角色右后方视角，笔记本单面屏朝内，充电线接左侧边。",
                "storyboard_rewrite_instruction": "将第1格改为侧后方视角并明确单面屏结构。",
            },
        })
        done_ev = [pl for ev, pl in self.events if ev == "chat.done"][-1]
        self.assertEqual(done_ev["message"]["meta"], res["assistant_message"]["meta"])

        # Cross-work, missing, mismatched page_key -> NotFoundError; page_key without candidate_id -> ValueError
        with self.assertRaises(NotFoundError):
            chat.send_message(other_work["id"], "跨作品引用", candidate_id=c_old)
        with self.assertRaises(NotFoundError):
            chat.send_message(work["id"], "不存在候选", candidate_id="missing-cand")
        with self.assertRaises(NotFoundError):
            chat.send_message(work["id"], "页码不匹配", candidate_id=c_old, page_key="p2")
        with self.assertRaises(ValueError):
            chat.send_message(work["id"], "缺少候选图", page_key="p1")

        # Corrupted candidate bytes fail closed
        row = self.db.query_one("SELECT image_path FROM candidates WHERE id = ?", (c_old,))
        self.db.safe_path(row["image_path"]).write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            chat.send_message(work["id"], "损坏文件", candidate_id=c_old)

    def test_discussion_cross_page_isolation_scoped_context_and_tags(self) -> None:
        work = self.library.create_work("跨页隔离作品")
        spec = {
            **_sample_spec(),
            "title_display": "first_page",
            "subtitle_display": "page_override",
        }
        replies = iter([
            "好的，我们可以分两页讲清三次握手。",
            "第2页服务器回包的箭头的确偏歪了。\n"
            + '[[ACTION: {"recommended_mode":"revise","positive_instruction":"把第2页服务器回包箭头拉直","storyboard_rewrite_instruction":""}]]',
            "第1页笔记本屏幕方向建议改成侧后方视角。\n"
            + '[[ACTION: {"recommended_mode":"clean_redraw","positive_instruction":"第1页改为侧后方单面屏视角","storyboard_rewrite_instruction":""}]]',
            "明白，本轮只改第1页这句台词，走先改分镜再重画。\n"
            + '[[ACTION: {"recommended_mode":"rewrite_and_redraw","positive_instruction":"按更新后的台词干净重画第1页","storyboard_rewrite_instruction":"把第1格小图台词改为：先发 SYN 探个路！"}]]',
            "整体复盘：两页节奏已经顺畅。",
            json.dumps(spec, ensure_ascii=False),
        ])

        backend = FakeBackend(lambda _req, _ev: ExecutionResult(text=next(replies)))
        chat = ChatService(self.db, backend, emit=self.emit)
        chat.save_storyboard(work["id"], spec)

        c_p1 = _insert_candidate(self.db, work["id"], "p1", _make_img(color=(11, 22, 33)), page_manuscript_sha256(spec, "p1"))
        c_p2 = _insert_candidate(self.db, work["id"], "p2", _make_img(color=(44, 55, 66)), page_manuscript_sha256(spec, "p2"))

        # Turn 1: general brainstorming (no attachment)
        chat.send_message(work["id"], "整篇构思：用快递签收类比 TCP 三次握手。")
        # Turn 2: attached review on p2 (both user attachment + assistant action saved in meta_json)
        chat.send_message(work["id"], "P2审稿吐槽：服务器回包箭头歪了。", candidate_id=c_p2, page_key="p2")
        # Turn 3: attached review on p1 (both user attachment + assistant action saved in meta_json)
        chat.send_message(work["id"], "P1历史诊断：第1格笔记本有点像双屏。", candidate_id=c_p1, page_key="p1")
        # Turn 4: new attached review on p1 -> MUST isolate p2 history & p2 panels, keep brainstorming + p1 history
        chat.send_message(work["id"], "把第1格小图的台词改成：先发 SYN 探个路！", candidate_id=c_p1, page_key="p1")

        p1_prompt = backend.requests[3].prompt
        # Keeps general brainstorming and p1 history with explicit page tags
        self.assertIn("用户：整篇构思：用快递签收类比 TCP 三次握手。", p1_prompt)
        self.assertIn("助手：好的，我们可以分两页讲清三次握手。", p1_prompt)
        self.assertIn("用户[针对页面 p1（1/2）]：P1历史诊断：第1格笔记本有点像双屏。", p1_prompt)
        self.assertIn("助手[针对页面 p1（1/2）]：第1页笔记本屏幕方向建议改成侧后方视角。", p1_prompt)
        # Completely excludes p2 history (both user attachment & assistant action messages)
        self.assertNotIn("P2审稿吐槽", p1_prompt)
        self.assertNotIn("第2页服务器回包的箭头的确偏歪了", p1_prompt)
        self.assertNotIn("[针对页面 p2", p1_prompt)
        # Completely excludes p2 panels/dialogue/screen_text while keeping scoped context
        self.assertNotIn("收到，回你 SYN-ACK。", p1_prompt)
        self.assertNotIn("SYN-ACK ack=101", p1_prompt)
        self.assertNotIn("服务器返回确认包", p1_prompt)
        self.assertIn("【整篇上下文与本页生效页眉】", p1_prompt)
        self.assertNotIn("【当前分镜】", p1_prompt)

        # Parse scoped context JSON and verify effective_header + pages_overview fields
        scoped_marker = "【整篇上下文与本页生效页眉】\n"
        scoped_start = p1_prompt.index(scoped_marker) + len(scoped_marker)
        scoped_block = p1_prompt[scoped_start:p1_prompt.index("\n\n", scoped_start)]
        scoped_lines = scoped_block.splitlines()
        self.assertIn("主标题：本页应印「TCP 三次握手」", scoped_lines[0])
        self.assertIn("副标题：本页仅印「第一次握手」", scoped_lines[0])
        scoped_ctx = json.loads(scoped_lines[1])
        self.assertEqual(scoped_ctx["effective_header"], effective_page_header(spec, "p1"))
        self.assertEqual(scoped_ctx["title"], "TCP 三次握手")
        self.assertEqual(scoped_ctx["title_display"], "first_page")
        self.assertEqual(scoped_ctx["subtitle_display"], "page_override")
        self.assertNotIn("subtitle", scoped_ctx)
        self.assertEqual(
            scoped_ctx["pages_overview"],
            [
                {"page_key": "p1", "role": "main", "mark": "1/2", "subtitle": "第一次握手", "purpose": "引出 SYN"},
                {"page_key": "p2", "role": "main", "mark": "2/2", "subtitle": "二次确认", "purpose": "展示 SYN-ACK"},
            ],
        )
        for ov in scoped_ctx["pages_overview"]:
            for forbidden in ("panels", "dialogue", "screen_text", "diagram"):
                self.assertNotIn(forbidden, ov)

        # Verify hard constraints in attached discussion prompt
        self.assertIn("严禁擅自增删或修改原稿对白、界面文字、主标题或副标题", p1_prompt)
        self.assertIn("绝不擅自按旧习惯或整篇副标题强行“补齐”", p1_prompt)
        self.assertIn("diagram、screen_text 或 interface_label", p1_prompt)
        self.assertIn('必须优先选 "rewrite_and_redraw"', p1_prompt)
        self.assertIn("避免盲读核验拿旧原稿报错", p1_prompt)
        self.assertIn("以作者明确诉求为主", p1_prompt)
        self.assertIn("进度条 1%～10% 肉眼比例微差", p1_prompt)
        self.assertIn("人体自然度优先（做减法）", p1_prompt)
        self.assertIn("系统更新分镜后会直接按干净的新分镜重画", p1_prompt)

        # Turn 5: normal whole-work discussion (no attachment) retains ALL history with tags + full storyboard + header hint
        chat.send_message(work["id"], "现在整体看一下两页的衔接。")
        plain_prompt = backend.requests[4].prompt
        self.assertIn("【当前分镜】", plain_prompt)
        self.assertIn("收到，回你 SYN-ACK。", plain_prompt)
        self.assertIn("用户：整篇构思：用快递签收类比 TCP 三次握手。", plain_prompt)
        self.assertIn("用户[针对页面 p2（2/2）]：P2审稿吐槽：服务器回包箭头歪了。", plain_prompt)
        self.assertIn("助手[针对页面 p2（2/2）]：第2页服务器回包的箭头的确偏歪了。", plain_prompt)
        self.assertIn("用户[针对页面 p1（1/2）]：P1历史诊断：第1格笔记本有点像双屏。", plain_prompt)
        self.assertIn("主标题/副标题显示方式（默认仅第 1 页印主标题、每页印本页副标题）", plain_prompt)
        self.assertIn("漫画画风（未指定时可提议清晰墨线的手绘叙事漫画）", plain_prompt)
        self.assertIn("不要在聊天气泡里重复手打一整篇长文分镜", plain_prompt)
        self.assertIn("直接点击下方「生成分镜」按钮", plain_prompt)

        # Turn 6: generate_storyboard passes meta_json through to storyboard_prompt and tags page-specific history without dropping it
        chat.generate_storyboard(work["id"], "按最新讨论更新分镜")
        sb_prompt = backend.requests[5].prompt
        self.assertIn("art_direction 开头必须明确写出具体的 2D 漫画插画画风与媒介", sb_prompt)
        self.assertIn("主标题（title）与整篇/分页副标题（subtitle）末尾不要加句号「。」", sb_prompt)
        self.assertIn("characters[].appearance 必须写清角色的年龄段、漫画语境下的成年人物比例", sb_prompt)
        self.assertIn("人体自然度与顺手机位优先（做减法）", sb_prompt)
        self.assertIn("严禁堆砌毫米级手臂绕行路线、避让小灯或次要道具压角次序等微操", sb_prompt)
        self.assertIn("用户：整篇构思：用快递签收类比 TCP 三次握手。", sb_prompt)
        self.assertIn("用户[针对页面 p2（2/2）]：P2审稿吐槽：服务器回包箭头歪了。", sb_prompt)
        self.assertIn("助手[针对页面 p2（2/2）]：第2页服务器回包的箭头的确偏歪了。", sb_prompt)
        self.assertIn("用户[针对页面 p1（1/2）]：P1历史诊断：第1格笔记本有点像双屏。", sb_prompt)
        self.assertIn("助手[针对页面 p1（1/2）]：明白，本轮只改第1页这句台词，走先改分镜再重画。", sb_prompt)

    def test_format_history_tolerance_and_page_rewrite_prompt_contract(self) -> None:
        # _format_history tolerates malformed/non-object/empty meta_json, handles meta dict & missing display_mark
        mixed_history = [
            {"role": "user", "content": "构思消息", "meta_json": ""},
            {"role": "assistant", "content": "损坏JSON容错", "meta_json": "{broken-json"},
            {"role": "user", "content": "数组JSON容错", "meta_json": "[1, 2, 3]"},
            {"role": "assistant", "content": "数字JSON容错", "meta_json": "42"},
            {"role": "user", "content": "空值容错", "meta": None, "meta_json": None},
            {
                "role": "user",
                "content": "无页码标签消息",
                "meta_json": json.dumps({"attachment": {"page_key": "lid-hook"}}, ensure_ascii=False),
            },
            {
                "role": "assistant",
                "content": "同页码去重标签",
                "meta": {"action": {"page_key": "lid-hook", "display_mark": "lid-hook"}},
            },
            {
                "role": "user",
                "content": "带页码消息",
                "meta": {
                    "attachment": {"page_key": "lid-hook", "display_mark": "1/6"},
                    "action": {"page_key": "other-page", "display_mark": "2/6"},
                },
            },
            {
                "role": "assistant",
                "content": "其他页回复",
                "meta_json": json.dumps({"action": {"page_key": "other-page", "display_mark": "2/6"}}, ensure_ascii=False),
            },
        ]

        full_hist = prompts._format_history(mixed_history)
        self.assertIn("用户：构思消息", full_hist)
        self.assertIn("助手：损坏JSON容错", full_hist)
        self.assertIn("用户：数组JSON容错", full_hist)
        self.assertIn("助手：数字JSON容错", full_hist)
        self.assertIn("用户：空值容错", full_hist)
        self.assertIn("用户[针对页面 lid-hook]：无页码标签消息", full_hist)
        self.assertIn("助手[针对页面 lid-hook]：同页码去重标签", full_hist)
        self.assertIn("用户[针对页面 lid-hook（1/6）]：带页码消息", full_hist)
        self.assertIn("助手[针对页面 other-page（2/6）]：其他页回复", full_hist)

        scoped_hist = prompts._format_history(mixed_history, target_page_key="lid-hook")
        self.assertIn("用户：构思消息", scoped_hist)
        self.assertIn("助手：损坏JSON容错", scoped_hist)
        self.assertIn("用户[针对页面 lid-hook]：无页码标签消息", scoped_hist)
        self.assertIn("用户[针对页面 lid-hook（1/6）]：带页码消息", scoped_hist)
        self.assertNotIn("其他页回复", scoped_hist)
        self.assertNotIn("other-page", scoped_hist)

        # discussion_prompt safely falls back when attached page_key is missing from storyboard
        spec = {**_sample_spec(), "title_display": "first_page", "subtitle_display": "page_override"}
        fallback_prompt = prompts.discussion_prompt(
            "参考资料", mixed_history, "检查旧页", storyboard=spec,
            attached_page={"page_key": "deleted-page", "display_mark": "deleted-page"},
        )
        self.assertIn("pages_overview", fallback_prompt)
        self.assertNotIn("其他页回复", fallback_prompt)

        # page_rewrite_prompt passes effective_header, avoids bare global subtitle, and forbids diagram/copy smuggling
        rw_p2 = prompts.page_rewrite_prompt(spec, "p2", "调整第1格服务器视角")
        self.assertIn("【单页改写硬性约束】", rw_p2)
        self.assertIn("主标题：本页不印整篇主标题（严禁擅自补印）", rw_p2)
        self.assertIn("副标题：本页仅印「二次确认」", rw_p2)
        self.assertIn("严禁把整篇主标题、整篇副标题、本页副标题或页码写入任何分格的 diagram、screen_text 或 interface_label", rw_p2)
        self.assertIn("严格保留原分镜的 subtitle 与各格既定文案，不得擅自增删或从整篇副标题/其他页面搬运文案", rw_p2)
        self.assertIn("做减法、人体自然度优先", rw_p2)
        self.assertIn("严禁通过堆砌毫米级手臂绕行路线或装饰道具压角细则来硬补旧机位", rw_p2)
        self.assertIn("人体自然度与顺手机位优先（做减法）", rw_p2)
        ctx_marker = "【整篇上下文】\n"
        ctx_start = rw_p2.index(ctx_marker) + len(ctx_marker)
        ctx_obj = json.loads(rw_p2[ctx_start:rw_p2.index("\n\n", ctx_start)])
        self.assertEqual(ctx_obj["effective_header"], effective_page_header(spec, "p2"))
        self.assertEqual(ctx_obj["effective_header"]["title"], "")
        self.assertEqual(ctx_obj["effective_header"]["subtitles"], ["二次确认"])
        self.assertNotIn("subtitle", ctx_obj)
        self.assertEqual(ctx_obj["global_subtitle_reference"], "为什么不是两次")
        self.assertEqual(ctx_obj["pages_overview"][1]["subtitle"], "二次确认")

    def test_storyboard_schema_limit_and_narrative_prompt_guidance(self) -> None:
        pages_schema = prompts.STORYBOARD_SCHEMA["properties"]["pages"]
        self.assertEqual(MAX_STORYBOARD_PAGES, 16)
        self.assertEqual(pages_schema["minItems"], 1)
        self.assertEqual(pages_schema["maxItems"], 16)
        # Keep panel cap (1..12) and publication cap untouched
        self.assertEqual(prompts._PAGE_SCHEMA["properties"]["panels"]["minItems"], 1)
        self.assertEqual(prompts._PAGE_SCHEMA["properties"]["panels"]["maxItems"], 12)
        self.assertEqual(prompts.PUBLICATION_SCHEMA["properties"]["titles"]["maxItems"], 10)

        sb_prompt = prompts.storyboard_prompt("参考材料：锂电池恒流与恒压充电阶段", [], "按叙事需要自然分页")
        self.assertIn("1 到 16 页，每页 1 到 12 格", sb_prompt)
        self.assertNotIn("1 到 6 页", sb_prompt)
        for phrase in (
            "核心问题",
            "常见误解",
            "递进式",
            "对照式",
            "悬念揭晓式",
            "因果推演式",
            "日常冲突式",
            "实验验证式",
            "反直觉式",
            "人物成长式",
            "可选参考",
            "严禁套用固定模板",
            "冲突、反转、互动页或金句",
            "篇幅服从叙事需要",
            "不硬凑也不硬砍",
            "为什么需要这一页 / 读者看完产生什么认知变化",
            "逻辑衔接",
            "视觉反差",
            "通过人物行动",
            "带插画的知识卡片",
        ):
            self.assertIn(phrase, sb_prompt)

        rw_prompt = prompts.page_rewrite_prompt(_sample_spec(), "p2", "加强与第 1 页的因果递进")
        for phrase in (
            "pages_overview",
            "逻辑衔接",
            "为什么需要这一页 / 读者看完产生什么认知变化",
            "人物行动",
            "视觉反差",
            "带插画的知识卡片",
            "严禁套用固定模板",
        ):
            self.assertIn(phrase, rw_prompt)

    def test_no_action_and_legacy_empty_meta_assistant_isolation(self) -> None:
        work = self.library.create_work("防无动作助手泄漏作品")
        spec = {**_sample_spec(), "title_display": "first_page", "subtitle_display": "page_override"}
        replies = iter([
            # Turn 1 (p2 attached): assistant omits [[ACTION]] completely
            "第2页目前文字准确，只是箭头略细，可以先保留观察。",
            # Turn 2 (p2 attached): assistant outputs malformed [[ACTION]]
            "第2页右下角气泡留白可以再放宽。\n[[ACTION: {malformed-json]]",
            # Turn 3 (plain): normal whole-work follow-up after legacy p2 turn
            "好的，整篇节奏保持清爽即可。",
            # Turn 4 (p1 attached): p1 diagnostic turn
            "第1页聚焦当前镜头即可。",
            # Turn 5 (plain): whole-work review turn
            "两页整体无问题。",
            # Turn 6 (generate_storyboard): full history with tags
            json.dumps(spec, ensure_ascii=False),
        ])
        backend = FakeBackend(lambda _req, _ev: ExecutionResult(text=next(replies)))
        chat = ChatService(self.db, backend, emit=self.emit)
        chat.save_storyboard(work["id"], spec)

        c_p1 = _insert_candidate(self.db, work["id"], "p1", _make_img(color=(12, 34, 56)), page_manuscript_sha256(spec, "p1"))
        c_p2 = _insert_candidate(self.db, work["id"], "p2", _make_img(color=(65, 43, 21)), page_manuscript_sha256(spec, "p2"))

        # Turn 1: p2 attached, no [[ACTION]] -> assistant meta persists page_context (and MUST NOT include action)
        r_no_act = chat.send_message(work["id"], "P2纯讨论：箭头是不是偏细？", candidate_id=c_p2, page_key="p2")
        expected_p2_ctx = {
            "page_key": "p2", "candidate_id": c_p2,
            "version_label": "版本 1", "display_mark": "2/2",
        }
        self.assertEqual(r_no_act["assistant_message"]["meta"], {"page_context": expected_p2_ctx})
        self.assertNotIn("action", r_no_act["assistant_message"]["meta"])

        # Turn 2: p2 attached, malformed [[ACTION]] -> same page_context persistence, no action card
        r_bad_act = chat.send_message(work["id"], "P2畸形动作：气泡太挤了吗？", candidate_id=c_p2, page_key="p2")
        self.assertEqual(r_bad_act["assistant_message"]["meta"], {"page_context": expected_p2_ctx})
        self.assertNotIn("action", r_bad_act["assistant_message"]["meta"])

        # Seed legacy DB rows: p2 user with attachment followed by assistant with meta_json=""
        ts = now_iso()
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'user', ?, ?, ?)",
                (work["id"], "P2历史旧库提问：服务端字号够大吗？", ts, json.dumps({"attachment": expected_p2_ctx}, ensure_ascii=False)),
            )
            self.db.execute(
                "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'assistant', ?, ?, ?)",
                (work["id"], "P2历史旧库无meta回复：服务端字号偏小，建议放大。", ts, ""),
            )

        # Turn 3: switch back to plain (unattached) user/assistant discussion -> MUST reset inheritance
        chat.send_message(work["id"], "切回整篇讨论：全篇保持蓝白清爽色调。")

        # Turn 4: p1 attached diagnostic -> MUST filter all three p2 assistant replies & keep subsequent plain turn untagged
        chat.send_message(work["id"], "检查第1页构图。", candidate_id=c_p1, page_key="p1")
        p1_prompt = backend.requests[3].prompt
        for leaked in (
            "P2纯讨论",
            "第2页目前文字准确，只是箭头略细",
            "P2畸形动作",
            "第2页右下角气泡留白可以再放宽",
            "P2历史旧库提问",
            "P2历史旧库无meta回复",
            "[针对页面 p2",
        ):
            self.assertNotIn(leaked, p1_prompt)
        self.assertIn("用户：切回整篇讨论：全篇保持蓝白清爽色调。", p1_prompt)
        self.assertIn("助手：好的，整篇节奏保持清爽即可。", p1_prompt)

        # Turn 5 & Turn 6: plain discussion & generate_storyboard keep all p2 replies tagged [针对页面 p2（2/2）]
        # while keeping the switched-back plain turn untagged
        chat.send_message(work["id"], "总结一下目前全篇修改点。")
        chat.generate_storyboard(work["id"], "按最新意见更新分镜")
        for full_prompt in (backend.requests[4].prompt, backend.requests[5].prompt):
            self.assertIn("助手[针对页面 p2（2/2）]：第2页目前文字准确，只是箭头略细，可以先保留观察。", full_prompt)
            self.assertIn("助手[针对页面 p2（2/2）]：第2页右下角气泡留白可以再放宽。", full_prompt)
            self.assertIn("助手[针对页面 p2（2/2）]：P2历史旧库无meta回复：服务端字号偏小，建议放大。", full_prompt)
            self.assertIn("用户：切回整篇讨论：全篇保持蓝白清爽色调。", full_prompt)
            self.assertIn("助手：好的，整篇节奏保持清爽即可。", full_prompt)
            self.assertNotIn("用户[针对页面 p2（2/2）]：切回整篇讨论", full_prompt)
            self.assertNotIn("助手[针对页面 p2（2/2）]：好的，整篇节奏保持清爽即可。", full_prompt)

    def test_storyboard_generate_stale_tracking_and_page_rewrite(self) -> None:
        proj = self.library.create_project("技术漫画", settings={"default_appendix": True})
        work = self.library.create_work("握手", proj["id"])

        def handle(req: ExecutionRequest, _on_event: Callable[[dict], None]) -> ExecutionResult:
            if req.output_schema and "summary" in req.output_schema.get("properties", {}):
                rewritten = _sample_spec(with_appendix=True)["pages"][0]
                rewritten["page_key"] = "wrong_key"  # ChatService MUST preserve original page_key
                rewritten["panels"][0]["dialogue"] = [{"speaker": "小图", "text": "改写后的 SYN 对白。"}]
                return ExecutionResult(text=json.dumps({"page": rewritten, "summary": "压缩了第一页对白"}, ensure_ascii=False))
            return ExecutionResult(text=json.dumps(_sample_spec(), ensure_ascii=False))

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)

        sb1 = chat.generate_storyboard(work["id"], "请保持两页正文")
        self.assertEqual(sb1["revision"], 1)
        self.assertEqual(sb1["page_marks"], {"p1": "1/2", "p2": "2/2"})
        self.assertEqual(sb1["spec"]["title_display"], "first_page")
        self.assertEqual(sb1["spec"]["subtitle_display"], "page_override")
        self.assertIn("总结与互动附页", backend.requests[0].prompt)

        # Adopt candidates matching rev 1 manuscripts
        c1 = _insert_candidate(self.db, work["id"], "p1", _make_img(color=(1, 1, 1)), page_manuscript_sha256(sb1["spec"], "p1"))
        c2 = _insert_candidate(self.db, work["id"], "p2", _make_img(color=(2, 2, 2)), page_manuscript_sha256(sb1["spec"], "p2"))
        self.assertEqual(chat.get_storyboard(work["id"])["stale_pages"], [])

        # Adding appendix page must NOT mark main pages stale and must preserve adopted_candidate_id
        hdr_keep = {"title_display": sb1["spec"]["title_display"], "subtitle_display": sb1["spec"]["subtitle_display"]}
        sb2 = chat.save_storyboard(work["id"], {**_sample_spec(with_appendix=True), **hdr_keep})
        self.assertEqual(sb2["revision"], 2)
        self.assertEqual(sb2["page_marks"], {"p1": "1/2", "p2": "2/2", "a1": "附页"})
        self.assertEqual(sb2["stale_pages"], [])
        pages = {r["page_key"]: r["adopted_candidate_id"] for r in self.db.query_all("SELECT page_key, adopted_candidate_id FROM pages WHERE work_id = ?", (work["id"],))}
        self.assertEqual(pages, {"p1": c1, "p2": c2, "a1": None})

        # Editing p1 marks ONLY p1 stale
        sb3 = chat.save_storyboard(work["id"], {**_sample_spec(p1_text="改了第一页文案", with_appendix=True), **hdr_keep})
        self.assertEqual(sb3["stale_pages"], ["p1"])

        # rewrite_page keeps page_key='p1' fixed and updates only target page
        rw = chat.rewrite_page(work["id"], "p1", "对白更精炼")
        self.assertEqual(rw["summary"], "压缩了第一页对白")
        self.assertEqual([p["page_key"] for p in rw["spec"]["pages"]], ["p1", "p2", "a1"])
        self.assertEqual(rw["spec"]["pages"][0]["panels"][0]["dialogue"][0]["text"], "改写后的 SYN 对白。")
        self.assertEqual(rw["spec"]["pages"][1]["panels"][0]["dialogue"][0]["text"], "收到，回你 SYN-ACK。")

    def test_generate_storyboard_header_priority_and_preservation(self) -> None:
        responses: list[dict[str, Any]] = []

        def handle(_req: ExecutionRequest, _on_event: Callable[[dict], None]) -> ExecutionResult:
            return ExecutionResult(text=json.dumps(responses.pop(0), ensure_ascii=False))

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)

        # 1. System default: standalone work with untouched global settings -> (first_page, page_override)
        w_sys = self.library.create_work("系统默认作品")
        responses.append(_sample_spec())
        sb_sys = chat.generate_storyboard(w_sys["id"])
        self.assertIn('title_display="first_page"', backend.requests[-1].prompt)
        self.assertIn('subtitle_display="page_override"', backend.requests[-1].prompt)
        self.assertEqual(sb_sys["spec"]["title_display"], "first_page")
        self.assertEqual(sb_sys["spec"]["subtitle_display"], "page_override")

        # 2. Global settings override system default (when project is absent or leaves fields empty)
        s0 = self.library.get_settings()
        self.library.update_settings(
            {"default_title_display": "none", "default_subtitle_display": "global_only"},
            expected_revision=s0["revision"],
        )
        proj_inherit = self.library.create_project("继承全局项目")
        w_global = self.library.create_work("继承全局作品", proj_inherit["id"])
        responses.append(_sample_spec())
        sb_global = chat.generate_storyboard(w_global["id"])
        self.assertIn('title_display="none"', backend.requests[-1].prompt)
        self.assertIn('subtitle_display="global_only"', backend.requests[-1].prompt)
        self.assertEqual(sb_global["spec"]["title_display"], "none")
        self.assertEqual(sb_global["spec"]["subtitle_display"], "global_only")

        # 3. Project setting overrides global (including partial override: title from project, subtitle from global)
        proj_override = self.library.create_project(
            "覆盖页眉项目",
            settings={"default_title_display": "every_page", "default_subtitle_display": ""},
        )
        w_proj = self.library.create_work("项目覆盖作品", proj_override["id"])
        responses.append(_sample_spec())
        sb_proj = chat.generate_storyboard(w_proj["id"])
        self.assertIn('title_display="every_page"', backend.requests[-1].prompt)
        self.assertIn('subtitle_display="global_only"', backend.requests[-1].prompt)
        self.assertEqual(sb_proj["spec"]["title_display"], "every_page")
        self.assertEqual(sb_proj["spec"]["subtitle_display"], "global_only")

        # 4. Updating existing storyboard preserves existing header modes if LLM omits them
        chat.save_storyboard(
            w_proj["id"],
            {**_sample_spec(), "title_display": "none", "subtitle_display": "first_both"},
        )
        responses.append(_sample_spec(p1_text="更新第一页内容"))
        sb_keep = chat.generate_storyboard(w_proj["id"], "微调第一页台词")
        self.assertIn("保留现有分镜的 title_display 与 subtitle_display", backend.requests[-1].prompt)
        self.assertEqual(sb_keep["spec"]["title_display"], "none")
        self.assertEqual(sb_keep["spec"]["subtitle_display"], "first_both")

        # 5. Updating existing storyboard applies explicit valid LLM change
        responses.append({**_sample_spec(), "title_display": "first_page", "subtitle_display": "none"})
        sb_explicit = chat.generate_storyboard(w_proj["id"], "改成首页显示主标题、不显示副标题")
        self.assertEqual(sb_explicit["spec"]["title_display"], "first_page")
        self.assertEqual(sb_explicit["spec"]["subtitle_display"], "none")

        # 6. Invalid enum or explicit null returned by LLM fails closed (both new and update)
        for bad_payload in (
            {**_sample_spec(), "title_display": "bogus_mode"},
            {**_sample_spec(), "title_display": None},
            {**_sample_spec(), "subtitle_display": None},
        ):
            responses.append(bad_payload)
            with self.assertRaises(ExecutionError):
                chat.generate_storyboard(w_proj["id"])
        w_fresh_null = self.library.create_work("新作品显式空值")
        responses.append({**_sample_spec(), "title_display": None})
        with self.assertRaises(ExecutionError):
            chat.generate_storyboard(w_fresh_null["id"])

    def test_publication_mix_match_and_staleness(self) -> None:
        proj = self.library.create_project("发布测试", settings={"publication_counts": {"titles": 2, "bodies": 4, "hashtags": 2}})
        work = self.library.create_work("握手", proj["id"])

        def handle(req: ExecutionRequest, _ev: Callable[[dict], None]) -> ExecutionResult:
            return ExecutionResult(text=json.dumps({
                "titles": [{"angle": "角度 1", "text": "标题 A"}, {"angle": "角度 2", "text": "标题 B"}],
                "bodies": [{"angle": f"角度 {i}", "text": f"正文 {i}"} for i in range(1, 5)],
                "hashtags": [{"text": "#TCP #网络"}, {"text": "#程序员 #漫画"}],
            }, ensure_ascii=False))

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)
        with self.assertRaises(ValueError):
            chat.generate_publication(work["id"])  # no storyboard yet

        chat.save_storyboard(work["id"], _sample_spec())
        pub1 = chat.generate_publication(work["id"], requirements="面向初学者")
        self.assertIn("titles 恰好 2 条、bodies 恰好 4 条", backend.requests[0].prompt)
        self.assertEqual((len(pub1["titles"]), len(pub1["bodies"]), len(pub1["hashtags"])), (2, 4, 2))
        self.assertFalse(pub1["stale"])

        # Manual option preserves old options
        pub2 = chat.add_publication_option(work["id"], "titles", "手动标题 C")
        self.assertEqual(len(pub2["titles"]), 3)
        with self.assertRaises(ValueError):
            chat.add_publication_option(work["id"], "titles", "x" * 121)

        # Mix-and-match selection + reject invalid ID
        sel_pub = chat.select_publication(work["id"], {
            "title_id": pub2["titles"][2]["id"],
            "body_id": pub2["bodies"][1]["id"],
            "hashtag_id": pub2["hashtags"][0]["id"],
        })
        self.assertEqual(sel_pub["selected"]["title_id"], pub2["titles"][2]["id"])
        with self.assertRaises(ValueError):
            chat.select_publication(work["id"], {"title_id": "nonexistent"})

        # Editing storyboard flips stale == True
        spec2 = _sample_spec(p1_text="改稿后")
        chat.save_storyboard(work["id"], spec2)
        _insert_candidate(self.db, work["id"], "p1", _make_img(color=(5, 6, 7)), page_manuscript_sha256(spec2, "p1"))
        self.assertTrue(chat.get_publication(work["id"])["stale"])

        # Manually adding 1 option after storyboard edit must NOT falsely clear stale
        chat.add_publication_option(work["id"], "titles", "改稿后手写标题")
        self.assertTrue(chat.get_publication(work["id"])["stale"])

        # Regenerate preserves old options; while an old option is still selected, stale stays True
        old_title_id = sel_pub["selected"]["title_id"]
        pub_regen = chat.generate_publication(work["id"])
        self.assertEqual(len(pub_regen["titles"]), 6)  # 2 initial + 1 manual + 1 manual + 2 regenerated
        self.assertTrue(pub_regen["stale"])

        # Selecting brand-new regenerated options clears stale in BOTH get_publication and export_zip
        new_t, new_b, new_h = pub_regen["titles"][-1]["id"], pub_regen["bodies"][-1]["id"], pub_regen["hashtags"][-1]["id"]
        fresh_pub = chat.select_publication(work["id"], {"title_id": new_t, "body_id": new_b, "hashtag_id": new_h})
        self.assertFalse(fresh_pub["stale"])
        fresh_zip, _ = self.export.export_zip(work["id"])
        with zipfile.ZipFile(io.BytesIO(fresh_zip)) as zf:
            self.assertFalse(json.loads(zf.read("publication.json").decode("utf-8"))["stale"])
            self.assertIn("状态：最新", zf.read("publication.md").decode("utf-8"))

        # Re-selecting an outdated option flips stale back to True in BOTH get_publication and export_zip
        re_stale = chat.select_publication(work["id"], {"title_id": old_title_id})
        self.assertTrue(re_stale["stale"])
        stale_zip, _ = self.export.export_zip(work["id"])
        with zipfile.ZipFile(io.BytesIO(stale_zip)) as zf:
            self.assertTrue(json.loads(zf.read("publication.json").decode("utf-8"))["stale"])
            self.assertIn("已过期", zf.read("publication.md").decode("utf-8"))

    def test_export_zip_snapshot_verification_and_failures(self) -> None:
        work = self.library.create_work("TCP 三次握手")
        chat = ChatService(self.db, FakeBackend(lambda _r, _e: ExecutionResult()))
        spec = _sample_spec(with_appendix=True)
        chat.save_storyboard(work["id"], spec)

        # Empty adopted pages raises exact Chinese ValueError
        with self.assertRaisesRegex(ValueError, "还没有已采用的成品页"):
            self.export.export_zip(work["id"])

        png_p1 = _make_img("PNG", (11, 22, 33))
        png_unadopted = _make_img("PNG", (99, 99, 99))
        png_a1 = _make_img("PNG", (44, 55, 66))
        _insert_candidate(self.db, work["id"], "p1", png_unadopted, page_manuscript_sha256(spec, "p1"), adopt=False)
        _insert_candidate(
            self.db, work["id"], "p1", png_p1, page_manuscript_sha256(spec, "p1"), adopt=True,
            text_check={"status": "issues", "diffs": [{"expected": "SYN"}]},
        )
        _insert_candidate(self.db, work["id"], "a1", png_a1, page_manuscript_sha256(spec, "a1"), adopt=True)

        pub = chat.add_publication_option(work["id"], "titles", "选中的标题")
        pub = chat.add_publication_option(work["id"], "titles", "备选标题")
        chat.select_publication(work["id"], {"title_id": pub["titles"][0]["id"]})

        fp = self.export.export_fingerprint(work["id"])
        with self.assertRaises(ConflictError):
            self.export.export_zip(work["id"], expected_fingerprint="wrong-fp")

        zip_bytes, filename = self.export.export_zip(work["id"], expected_fingerprint=fp)
        self.assertEqual(filename, "TCP-三次握手-comic.zip")
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            names = set(zf.namelist())
            self.assertEqual(names, {
                "pages/01_p1.png", "pages/02_a1.png",
                "storyboard.json", "storyboard.md",
                "publication.json", "publication.md", "report.json",
            })
            self.assertEqual(zf.read("pages/01_p1.png"), png_p1)
            self.assertEqual(zf.read("pages/02_a1.png"), png_a1)
            sb_md = zf.read("storyboard.md").decode("utf-8")
            self.assertIn("1/2", sb_md)
            self.assertIn("附页", sb_md)
            pub_md = zf.read("publication.md").decode("utf-8")
            self.assertIn("选中的标题", pub_md)
            self.assertIn("备选标题", pub_md)
            self.assertIn("未选用", pub_md)
            report = json.loads(zf.read("report.json").decode("utf-8"))
            self.assertEqual(report["fingerprint"], fp)
            self.assertEqual(report["pages"][0]["text_check"], {"status": "issues", "diffs": [{"expected": "SYN"}]})
            self.assertIsNone(report["pages"][0]["review"])
            self.assertIsNone(report["pages"][1]["text_check"])
            self.assertFalse(report["pages"][0]["stale"])

        # Fingerprint changes on back-to-back same-second publication edits (content-hashed, not updated_at)
        chat.add_publication_option(work["id"], "titles", "同秒新增标题1")
        fp_same_1 = self.export.export_fingerprint(work["id"])
        chat.add_publication_option(work["id"], "titles", "同秒新增标题2")
        fp_same_2 = self.export.export_fingerprint(work["id"])
        self.assertNotEqual(fp_same_1, fp_same_2)

        # Fingerprint changes after publication selection update -> ConflictError on stale fp
        chat.select_publication(work["id"], {"title_id": pub["titles"][1]["id"]})
        with self.assertRaises(ConflictError):
            self.export.export_zip(work["id"], expected_fingerprint=fp)

        # Editing storyboard marks p1 and publication stale in exported bundle
        chat.save_storyboard(work["id"], _sample_spec(p1_text="导出前改稿", with_appendix=True))
        stale_zip, _ = self.export.export_zip(work["id"])
        with zipfile.ZipFile(io.BytesIO(stale_zip)) as zf:
            self.assertIn("已过期", zf.read("publication.md").decode("utf-8"))
            self.assertTrue(json.loads(zf.read("publication.json").decode("utf-8"))["stale"])
            rep = json.loads(zf.read("report.json").decode("utf-8"))
            self.assertTrue(rep["pages"][0]["stale"])
            self.assertFalse(rep["pages"][1]["stale"])

        # Corrupted PNG on disk fails closed; missing PNG fails closed!
        row = self.db.query_one("SELECT image_path FROM candidates WHERE work_id = ? AND page_key = 'a1'", (work["id"],))
        img_file = self.db.safe_path(row["image_path"])
        img_file.write_bytes(b"corrupted-bytes")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            self.export.export_zip(work["id"])
        img_file.unlink()
        with self.assertRaisesRegex(ValueError, "文件缺失"):
            self.export.export_zip(work["id"])

    def test_chat_service_forwards_reasoning_effort(self) -> None:
        work = self.library.create_work("推理深度透传")

        def handle(req: ExecutionRequest, _ev: Callable[[dict], None]) -> ExecutionResult:
            if req.operation == "discussion":
                return ExecutionResult(text="讨论回复")
            if req.operation == "storyboard":
                if req.output_schema and "summary" in (req.output_schema.get("properties") or {}):
                    return ExecutionResult(text=json.dumps({"page": _sample_spec()["pages"][0], "summary": "已改写"}, ensure_ascii=False))
                return ExecutionResult(text=json.dumps(_sample_spec(), ensure_ascii=False))
            if req.operation == "publication":
                return ExecutionResult(text=json.dumps({
                    "titles": [{"angle": "直击", "text": "标题 1"}],
                    "bodies": [{"angle": "直击", "text": "正文 1"}],
                    "hashtags": [{"text": "#知识漫画"}],
                }, ensure_ascii=False))
            raise AssertionError(req.operation)

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)

        for expected in ("high", "xhigh", "low"):
            if expected != "high":
                rev = self.library.get_settings()["revision"]
                self.library.update_settings({"reasoning_effort": expected}, expected_revision=rev)
            backend.requests.clear()
            chat.send_message(work["id"], f"测试 {expected}")
            chat.generate_storyboard(work["id"], f"整理 {expected}")
            chat.rewrite_page(work["id"], "p1", f"改写 {expected}")
            chat.generate_publication(work["id"], f"发布 {expected}")
            self.assertEqual(
                [(r.operation, r.reasoning_effort) for r in backend.requests],
                [
                    ("discussion", expected),
                    ("storyboard", expected),
                    ("storyboard", expected),
                    ("publication", expected),
                ],
            )

    def test_chat_progress_sse_events_across_discussion_storyboard_and_rewrite(self) -> None:
        work = self.library.create_work("实时进度作品")
        wid = work["id"]
        fail_next_storyboard = False
        fail_next_publication = False

        def handle(req: ExecutionRequest, on_event: Callable[[dict], None]) -> ExecutionResult:
            on_event({"type": "activity"})  # non-progress noise must be ignored
            if req.operation == "discussion":
                on_event({"type": "progress", "phase": "search", "message": "正在联网检索资料…", "detail": "TCP RFC 9293"})
                on_event({"type": "delta", "text": "先确认核心机制，"})
                on_event({"type": "progress", "phase": "reading", "message": "正在读取资料页面…"})
                on_event({"type": "delta", "text": "再落分镜。"})
                return ExecutionResult(text="先确认核心机制，再落分镜。")
            if req.operation == "storyboard":
                if req.output_schema and "summary" in (req.output_schema.get("properties") or {}):
                    on_event({"type": "progress", "phase": "tool", "message": "正在调用工具核对上下文…", "detail": "p2"})
                    rewritten = _sample_spec()["pages"][1]
                    rewritten["panels"][0]["dialogue"] = [{"speaker": "阿维", "text": "精简后的确认台词。"}]
                    return ExecutionResult(text=json.dumps({"page": rewritten, "summary": "精简了第2页台词"}, ensure_ascii=False))
                on_event({"type": "progress", "phase": "tool", "message": "正在调用工具处理资料…", "detail": "materials"})
                if fail_next_storyboard:
                    return ExecutionResult(text=json.dumps({**_sample_spec(), "title_display": "invalid_mode"}, ensure_ascii=False))
                return ExecutionResult(text=json.dumps(_sample_spec(), ensure_ascii=False))
            if req.operation == "publication":
                on_event({"type": "progress", "phase": "thinking", "message": "正在提炼核心观点与发布角度…", "detail": "publication"})
                if fail_next_publication:
                    return ExecutionResult(text=json.dumps({
                        "titles": [{"text": "缺少 angle 字段"}],
                        "bodies": [{"angle": "拆解", "text": "正文 1"}],
                        "hashtags": [{"text": "#知识漫画"}],
                    }, ensure_ascii=False))
                return ExecutionResult(text=json.dumps({
                    "titles": [{"angle": "拆解", "text": "标题 1"}],
                    "bodies": [{"angle": "拆解", "text": "正文 1"}],
                    "hashtags": [{"text": "#知识漫画"}],
                }, ensure_ascii=False))
            raise AssertionError(req.operation)

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)

        # 1a. Plain send_message emits chat.progress (page_key="") interleaved with chat.delta, before chat.done
        self.events.clear()
        chat.send_message(wid, "聊聊三次握手", task_id="task-disc-plain")
        self.assertEqual(
            [ev for ev, _ in self.events],
            ["chat.op.started", "chat.progress", "chat.delta", "chat.progress", "chat.delta", "chat.done", "chat.op.finished"],
        )
        disc_prog = [pl for ev, pl in self.events if ev == "chat.progress"]
        self.assertEqual(disc_prog, [
            {
                "work_id": wid, "task_id": "task-disc-plain", "kind": "discussion", "page_key": "",
                "phase": "search", "message": "正在联网检索资料…", "detail": "TCP RFC 9293",
            },
            {
                "work_id": wid, "task_id": "task-disc-plain", "kind": "discussion", "page_key": "",
                "phase": "reading", "message": "正在读取资料页面…", "detail": "",
            },
        ])

        # 2. generate_storyboard emits backend progress + phase="saving" BEFORE storyboard.updated
        self.events.clear()
        sb = chat.generate_storyboard(wid, "生成两页分镜", task_id="task-sb-1")
        self.assertEqual([ev for ev, _ in self.events], ["chat.op.started", "chat.progress", "chat.progress", "storyboard.updated", "chat.op.finished"])
        sb_prog = [pl for ev, pl in self.events if ev == "chat.progress"]
        self.assertEqual(sb_prog, [
            {
                "work_id": wid, "task_id": "task-sb-1", "kind": "storyboard", "page_key": "",
                "phase": "tool", "message": "正在调用工具处理资料…", "detail": "materials",
            },
            {
                "work_id": wid, "task_id": "task-sb-1", "kind": "storyboard", "page_key": "",
                "phase": "saving", "message": "正在校验并保存分镜…", "detail": "",
            },
        ])

        # Validation failure in generate_storyboard must NOT emit phase="saving" or storyboard.updated
        fail_next_storyboard = True
        self.events.clear()
        with self.assertRaises(ExecutionError):
            chat.generate_storyboard(wid, "触发校验失败")
        fail_tid = backend.requests[-1].task_id
        self.assertEqual([ev for ev, _ in self.events], ["chat.op.started", "chat.progress", "chat.op.finished"])
        self.assertEqual(self.events[1][1]["task_id"], fail_tid)
        self.assertEqual(self.events[1][1]["phase"], "tool")
        fail_next_storyboard = False

        # 1b. Attached-candidate send_message resolves attached page_key (even when page_key arg omitted)
        c_p2 = _insert_candidate(self.db, wid, "p2", _make_img(color=(20, 40, 60)), page_manuscript_sha256(sb["spec"], "p2"))
        self.events.clear()
        chat.send_message(wid, "看看第2页箭头", candidate_id=c_p2)
        att_tid = backend.requests[-1].task_id
        att_prog = [pl for ev, pl in self.events if ev == "chat.progress"]
        self.assertEqual(len(att_prog), 2)
        self.assertTrue(all(
            p["work_id"] == wid and p["task_id"] == att_tid and p["kind"] == "discussion" and p["page_key"] == "p2"
            for p in att_prog
        ))

        # 3. rewrite_page emits backend progress + phase="saving" with kind="rewrite" & page_key BEFORE storyboard.updated
        self.events.clear()
        rw = chat.rewrite_page(wid, "p2", "精简第2页台词", task_id="task-rw-p2")
        self.assertEqual(rw["summary"], "精简了第2页台词")
        self.assertEqual([ev for ev, _ in self.events], ["chat.op.started", "chat.progress", "chat.progress", "storyboard.updated", "chat.op.finished"])
        rw_prog = [pl for ev, pl in self.events if ev == "chat.progress"]
        self.assertEqual(rw_prog, [
            {
                "work_id": wid, "task_id": "task-rw-p2", "kind": "rewrite", "page_key": "p2",
                "phase": "tool", "message": "正在调用工具核对上下文…", "detail": "p2",
            },
            {
                "work_id": wid, "task_id": "task-rw-p2", "kind": "rewrite", "page_key": "p2",
                "phase": "saving", "message": "正在保存页面 p2 的新版分镜…", "detail": "",
            },
        ])

        # 4. generate_publication emits backend progress + phase="saving" BEFORE publication.updated
        self.events.clear()
        chat.generate_publication(wid, requirements="简短有力", task_id="task-pub-1")
        self.assertEqual([ev for ev, _ in self.events], ["chat.op.started", "chat.progress", "chat.progress", "publication.updated", "chat.op.finished"])
        pub_prog = [pl for ev, pl in self.events if ev == "chat.progress"]
        self.assertEqual(pub_prog, [
            {
                "work_id": wid, "task_id": "task-pub-1", "kind": "publication", "page_key": "",
                "phase": "thinking", "message": "正在提炼核心观点与发布角度…", "detail": "publication",
            },
            {
                "work_id": wid, "task_id": "task-pub-1", "kind": "publication", "page_key": "",
                "phase": "saving", "message": "正在保存发布文案候选…", "detail": "",
            },
        ])

        # JSON validation failure in generate_publication must NOT emit phase="saving" or publication.updated
        fail_next_publication = True
        self.events.clear()
        with self.assertRaises(ExecutionError):
            chat.generate_publication(wid, requirements="触发校验失败")
        fail_pub_tid = backend.requests[-1].task_id
        self.assertEqual([ev for ev, _ in self.events], ["chat.op.started", "chat.progress", "chat.op.finished"])
        self.assertEqual(self.events[1][1]["task_id"], fail_pub_tid)
        self.assertEqual(self.events[1][1]["kind"], "publication")
        self.assertEqual(self.events[1][1]["phase"], "thinking")
        fail_next_publication = False

    def test_publication_context_history_filtering_anti_ai_and_title_angle(self) -> None:
        proj = self.library.create_project("协议深潜系列", "给一线开发者看的底层原理连载")
        work = self.library.create_work("三次握手真意", proj["id"])
        self.library.update_work(work["id"], materials="RFC 9293 摘录：延迟到达的旧 SYN 会制造半开连接。")
        spec = _sample_spec()

        # Verify discussion_prompt adds natural publication discussion hint only when storyboard exists & no attached image
        no_sb_prompt = prompts.discussion_prompt("资料", [], "先聊聊选题")
        self.assertNotIn("发布观点碰撞", no_sb_prompt)
        with_sb_prompt = prompts.discussion_prompt("资料", [], "这篇我想聊点真实感受", storyboard=spec)
        self.assertIn("发布观点碰撞", with_sb_prompt)
        self.assertIn("整理为发布文案", with_sb_prompt)
        att_prompt = prompts.discussion_prompt(
            "资料", [], "看看第1页", storyboard=spec, attached_page={"page_key": "p1", "display_mark": "1/2"},
        )
        self.assertNotIn("发布观点碰撞", att_prompt)

        replies = iter([
            "同意，核心不在背流程，而在为什么不能两次。",
            "第1页笔记本画面像双屏，建议改为单面屏。\n"
            + '[[ACTION: {"recommended_mode":"clean_redraw","positive_instruction":"单面屏朝内","storyboard_rewrite_instruction":""}]]',
            "说得太对了，真正让人卡壳的是旧包幽灵重现。",
            json.dumps({
                "titles": [
                    {"angle": " 反常识追问 ", "text": " 为什么 TCP 非要多一次握手？ "},
                    {"angle": "踩坑复盘", "text": "旧 SYN 幽灵包如何拖垮服务"},
                ],
                "bodies": [
                    {"angle": "反常识追问", "text": "当年面试背三次握手时我也觉得多余。\n直到线上遇到延迟重传包。"},
                    {"angle": "踩坑复盘", "text": "很多连接泄露不是代码写漏了，而是协议边界没对齐。"},
                ],
                "hashtags": [{"text": "#计算机网络 #TCP"}],
            }, ensure_ascii=False),
            json.dumps({
                "titles": [{"angle": "现实对照", "text": "像电话确认听清一样建立连接"}],
                "bodies": [{"angle": "现实对照", "text": "双向信道确认从不是多此一举。"}],
                "hashtags": [{"text": "#知识漫画 #网络协议"}],
            }, ensure_ascii=False),
        ])
        backend = FakeBackend(lambda _req, _ev: ExecutionResult(text=next(replies)))
        chat = ChatService(self.db, backend, emit=self.emit)
        chat.save_storyboard(work["id"], spec)
        c_p1 = _insert_candidate(self.db, work["id"], "p1", _make_img(color=(15, 25, 35)), page_manuscript_sha256(spec, "p1"))

        # General brainstorming -> page-scoped visual diagnosis -> legacy empty-meta assistant reply -> publish angle chat
        chat.send_message(work["id"], "我想把重点放在为什么不能两次握手。")
        chat.send_message(work["id"], "P1视觉诊断：第1格笔记本画成双屏了。", candidate_id=c_p1, page_key="p1")
        ts = now_iso()
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'user', ?, ?, ?)",
                (work["id"], "P1旧库截图问错字。", ts, json.dumps({"attachment": {"page_key": "p1", "display_mark": "1/2"}}, ensure_ascii=False)),
            )
            self.db.execute(
                "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'assistant', ?, ?, ?)",
                (work["id"], "P1旧库无meta视觉修字回复。", ts, ""),
            )
        chat.send_message(work["id"], "发布时我想强调：三次握手本质是防历史旧包幽灵。")

        pub1 = chat.generate_publication(work["id"], requirements="克制直接，面向工程师")
        p1_prompt = backend.requests[-1].prompt
        self.assertIn("【所属系列说明】\n给一线开发者看的底层原理连载", p1_prompt)
        self.assertIn("【参考资料】\nRFC 9293 摘录：延迟到达的旧 SYN 会制造半开连接。", p1_prompt)
        self.assertIn("【作者构思与发布讨论记录】", p1_prompt)
        self.assertIn("我想把重点放在为什么不能两次握手。", p1_prompt)
        self.assertIn("发布时我想强调：三次握手本质是防历史旧包幽灵。", p1_prompt)
        # Page-scoped visual diagnostic turns (both current & legacy empty-meta assistant) MUST be excluded
        for excluded in ("P1视觉诊断", "第1页笔记本画面像双屏", "P1旧库截图问错字", "P1旧库无meta视觉修字回复"):
            self.assertNotIn(excluded, p1_prompt)
        # Anti-AI tone rules & paired angle instructions present; no existing candidates section on first run
        self.assertIn("同源成套构思与自由混搭", p1_prompt)
        self.assertIn("你是否也曾遇到", p1_prompt)
        self.assertIn("今天用一幅漫画带你秒懂", p1_prompt)
        self.assertIn("不要按分格逐格复述", p1_prompt)
        self.assertNotIn("【已有候选摘要", p1_prompt)
        # Persisted titles carry trimmed angle
        self.assertEqual(pub1["titles"][0]["angle"], "反常识追问")
        self.assertEqual(pub1["titles"][0]["text"], "为什么 TCP 非要多一次握手？")
        self.assertEqual(pub1["titles"][1]["angle"], "踩坑复盘")

        # Second generation injects existing candidate summary to avoid repetition
        pub2 = chat.generate_publication(work["id"])
        p2_prompt = backend.requests[-1].prompt
        self.assertIn("【已有候选摘要（请提供新视角或更锋利的表达，避免重复车轱辘话）】", p2_prompt)
        self.assertIn("[反常识追问] 为什么 TCP 非要多一次握手？", p2_prompt)
        self.assertIn("[反常识追问] 当年面试背三次握手时我也觉得多余。", p2_prompt)
        self.assertEqual(pub2["titles"][-1]["angle"], "现实对照")

        # Boundary checks: long materials (>12000), long history (>16000 keeps tail), >12 existing items keeps latest 12
        long_mat = "头" * 12000 + "TAIL_MAT_MARKER"
        long_hist = [
            {"role": "user", "content": "OLD_HIST_MARKER " + ("旧" * 16500)},
            {"role": "user", "content": "LATEST_PUBLISH_IDEA"},
        ]
        many_existing = {
            "titles": [{"angle": f"A{i}", "text": f"TITLE_{i}"} for i in range(15)],
            "bodies": [{"angle": f"B{i}", "text": f"BODY_{i}\n第二行"} for i in range(15)],
        }
        trunc_prompt = prompts.publication_prompt(
            spec, materials=long_mat, history=long_hist, existing_publication=many_existing,
        )
        self.assertNotIn("TAIL_MAT_MARKER", trunc_prompt)
        self.assertIn("保留前 12000 字", trunc_prompt)
        self.assertNotIn("OLD_HIST_MARKER", trunc_prompt)
        self.assertIn("LATEST_PUBLISH_IDEA", trunc_prompt)
        self.assertNotIn("TITLE_0", trunc_prompt)
        self.assertNotIn("TITLE_2", trunc_prompt)
        self.assertIn("TITLE_3", trunc_prompt)
        self.assertIn("TITLE_14", trunc_prompt)
        self.assertNotIn("BODY_2", trunc_prompt)
        self.assertIn("BODY_14", trunc_prompt)

    def test_publication_discussion_context_prompt_meta_validation_and_isolation(self) -> None:
        work = self.library.create_work("发布方向讨论作品")
        spec = _sample_spec()
        replies = iter([
            "第2页服务器箭头略细。\n"
            + '[[ACTION: {"recommended_mode":"revise","positive_instruction":"加粗箭头","storyboard_rewrite_instruction":""}]]',
            "从陌生读者视角看，直接抛『为什么多一次握手』更有抓手。",
            "这条标题种子张力很足，可以延伸成 2 个更克制的问句方向。",
            "第1页聚焦当前镜头即可。",
        ])
        backend = FakeBackend(lambda _req, _ev: ExecutionResult(text=next(replies)))
        chat = ChatService(self.db, backend, emit=self.emit)
        chat.save_storyboard(work["id"], spec)
        c_p1 = _insert_candidate(self.db, work["id"], "p1", _make_img(color=(10, 20, 30)), page_manuscript_sha256(spec, "p1"))
        c_p2 = _insert_candidate(self.db, work["id"], "p2", _make_img(color=(30, 20, 10)), page_manuscript_sha256(spec, "p2"))

        # Turn 1: p2 attached review
        chat.send_message(work["id"], "P2视觉诊断：箭头太细。", candidate_id=c_p2, page_key="p2")

        # Turn 2: publication_context discuss mode (mode omitted with empty text -> auto-inferred discuss)
        r_disc = chat.send_message(work["id"], "帮我聊聊这篇怎么发更能引发共鸣", publication_context={})
        disc_prompt = backend.requests[1].prompt
        self.assertIn("【发布文案方向讨论模式】", disc_prompt)
        self.assertIn("资深内容主编", disc_prompt)
        self.assertIn("不要把话题扯回改分镜", disc_prompt)
        self.assertIn("整理发布文案", disc_prompt)
        self.assertNotIn("主标题/副标题显示方式", disc_prompt)
        self.assertNotIn("生成分镜", disc_prompt)
        self.assertNotIn("【本次聚焦打磨的候选】", disc_prompt)
        self.assertEqual(
            r_disc["user_message"]["meta"],
            {"publication_focus": {"mode": "discuss", "part": "", "option_id": "", "label": "", "angle": "", "text": ""}},
        )

        # Turn 3: publication_context refine mode
        refine_ctx = {
            "mode": "refine",
            "part": "titles",
            "option_id": "opt-t1",
            "label": "标题候选",
            "angle": "反常识追问",
            "text": "为什么 TCP 非要多一次握手？",
        }
        r_ref = chat.send_message(work["id"], "我想沿着这条标题再打磨一下", publication_context=refine_ctx)
        ref_prompt = backend.requests[2].prompt
        self.assertIn("【发布文案方向讨论模式】", ref_prompt)
        self.assertIn("【本次聚焦打磨的候选】", ref_prompt)
        self.assertIn("标题候选", ref_prompt)
        self.assertIn("反常识追问", ref_prompt)
        self.assertIn("为什么 TCP 非要多一次握手？", ref_prompt)
        self.assertNotIn("主标题/副标题显示方式", ref_prompt)
        self.assertEqual(r_ref["user_message"]["meta"], {"publication_focus": refine_ctx})

        # Turn 4: p1 attached review after publication_context turns -> p2 remains strictly isolated;
        # publication_context turns are NOT mis-tagged as p2
        chat.send_message(work["id"], "检查第1页构图。", candidate_id=c_p1, page_key="p1")
        p1_prompt = backend.requests[3].prompt
        self.assertNotIn("P2视觉诊断", p1_prompt)
        self.assertNotIn("第2页服务器箭头略细", p1_prompt)
        self.assertIn("用户：帮我聊聊这篇怎么发更能引发共鸣", p1_prompt)
        self.assertIn("用户：我想沿着这条标题再打磨一下", p1_prompt)

        # discussion_prompt directly: attached_page takes precedence over publication_context
        both_prompt = prompts.discussion_prompt(
            "资料", [], "看看图", storyboard=spec,
            attached_page={"page_key": "p1", "display_mark": "1/2"},
            publication_context=refine_ctx,
        )
        self.assertNotIn("【发布文案方向讨论模式】", both_prompt)
        self.assertIn("【本轮附带审阅画稿】", both_prompt)

        # Validation failures (before DB write)
        msg_count_before = len(self.db.query_all("SELECT id FROM messages WHERE work_id = ?", (work["id"],)))
        with self.assertRaisesRegex(ValueError, "不能同时附带画稿与发布文案上下文"):
            chat.send_message(work["id"], "混传", candidate_id=c_p1, publication_context={"mode": "discuss"})
        for bad_ctx in (
            "not-a-dict",
            123,
            {"unknown_field": "x"},
            {"mode": "bogus"},
            {"mode": "refine", "text": "   "},
            {"part": "invalid_part"},
            {"option_id": "x" * 81},
            {"label": "x" * 81},
            {"angle": "x" * 121},
            {"text": "x" * 4001},
            {"text": 123},
        ):
            with self.assertRaises(ValueError, msg=f"bad_ctx={bad_ctx!r}"):
                chat.send_message(work["id"], "坏参数", publication_context=bad_ctx)  # type: ignore[arg-type]
        msg_count_after = len(self.db.query_all("SELECT id FROM messages WHERE work_id = ?", (work["id"],)))
        self.assertEqual(msg_count_after, msg_count_before)

    def test_generate_publication_chat_sync_focus_instruction_and_atomicity(self) -> None:
        work = self.library.create_work("同步发布作品")
        spec = _sample_spec()
        fail_next = False

        def handle(req: ExecutionRequest, _ev: Callable[[dict], None]) -> ExecutionResult:
            if fail_next:
                raise ExecutionError("模拟后端执行失败")
            return ExecutionResult(text=json.dumps({
                "titles": [
                    {"angle": "直击犀利", "text": "连接建立前，最怕旧消息借尸还魂"},
                    {"angle": "", "text": "多一次确认，省掉一半线上排查"},
                ],
                "bodies": [{"angle": "直击犀利", "text": "很多人背过三次握手，却没想过延迟旧包会怎样。"}],
                "hashtags": [{"text": "#计算机网络 #技术漫画"}],
            }, ensure_ascii=False))

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)
        chat.save_storyboard(work["id"], spec)

        # 1. Initial generate with requirements & record_in_chat=False -> NO messages inserted, NO chat.done
        self.events.clear()
        pub0 = chat.generate_publication(work["id"], requirements="长期要求：克制面向工程师", record_in_chat=False)
        self.assertEqual(pub0["requirements"], "长期要求：克制面向工程师")
        self.assertEqual(self.db.query_all("SELECT id FROM messages WHERE work_id = ?", (work["id"],)), [])
        self.assertEqual([ev for ev, _ in self.events if ev in ("publication.updated", "chat.done")], ["publication.updated"])

        # 2. Generate with instruction + focus_option + record_in_chat=True (requirements omitted -> MUST NOT overwrite!)
        focus = {
            "part": "titles",
            "option_id": "t-seed",
            "label": "标题候选",
            "angle": "反常识追问",
            "text": "为什么两次握手不够用？",
        }
        self.events.clear()
        pub1 = chat.generate_publication(
            work["id"],
            task_id="task-pub-chat-1",
            instruction="全部围绕旧包幽灵这个核心张力写，不要提角色名",
            record_in_chat=True,
            focus_option=focus,
        )
        p_prompt = backend.requests[-1].prompt
        self.assertIn("【陌生读者视角与防自嗨铁律】", p_prompt)
        self.assertIn("还没点开漫画的陌生读者", p_prompt)
        self.assertIn("内部角色名", p_prompt)
        self.assertIn("【方向锚定最高优先级】", p_prompt)
        self.assertIn("【作者指定的锚点候选（请围绕此核心方向打磨、延展标题与配套正文）】", p_prompt)
        self.assertIn("为什么两次握手不够用？", p_prompt)
        self.assertIn("【本轮整理要求（最高优先级，请严格落实）】\n全部围绕旧包幽灵这个核心张力写，不要提角色名", p_prompt)
        self.assertEqual(pub1["requirements"], "长期要求：克制面向工程师")

        msgs = self.db.query_all("SELECT * FROM messages WHERE work_id = ? ORDER BY id ASC", (work["id"],))
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertEqual(msgs[0]["content"], "全部围绕旧包幽灵这个核心张力写，不要提角色名")
        self.assertEqual(
            json.loads(msgs[0]["meta_json"]),
            {
                "publication_request": True,
                "publication_focus": {
                    "mode": "refine",
                    "part": "titles",
                    "option_id": "t-seed",
                    "label": "标题候选",
                    "angle": "反常识追问",
                    "text": "为什么两次握手不够用？",
                },
            },
        )
        self.assertEqual(msgs[1]["role"], "assistant")
        self.assertIn("2 条标题、1 条正文、1 组标签", msgs[1]["content"])
        self.assertIn("- **直击犀利**：连接建立前，最怕旧消息借尸还魂", msgs[1]["content"])
        self.assertIn("- 多一次确认，省掉一半线上排查", msgs[1]["content"])
        self.assertIn("发到讨论区打磨", msgs[1]["content"])
        self.assertEqual(
            json.loads(msgs[1]["meta_json"]),
            {"publication_result": {"titles": 2, "bodies": 1, "hashtags": 1}},
        )

        emitted_names = [ev for ev, _ in self.events if ev in ("publication.updated", "chat.done")]
        self.assertEqual(emitted_names, ["publication.updated", "chat.done"])
        done_pl = [pl for ev, pl in self.events if ev == "chat.done"][-1]
        self.assertEqual(done_pl["work_id"], work["id"])
        self.assertEqual(done_pl["task_id"], "task-pub-chat-1")
        self.assertEqual(done_pl["title"], "同步发布作品")
        self.assertEqual(done_pl["message"]["id"], msgs[1]["id"])
        self.assertEqual(done_pl["message"]["meta"], {"publication_result": {"titles": 2, "bodies": 1, "hashtags": 1}})

        # 3. Empty instruction default user prompts (with focus_option vs without focus_option)
        chat.generate_publication(work["id"], instruction="   ", record_in_chat=True, focus_option=focus)
        chat.generate_publication(work["id"], instruction="", record_in_chat=True)
        msgs2 = self.db.query_all("SELECT role, content, meta_json FROM messages WHERE work_id = ? ORDER BY id ASC", (work["id"],))
        self.assertEqual(len(msgs2), 6)
        self.assertEqual(msgs2[2]["content"], "请围绕这条参考候选，帮我打磨并整理新的发布文案候选。")
        self.assertEqual(msgs2[4]["content"], "请结合讨论记录与分镜，整理发布文案候选。")
        self.assertEqual(json.loads(msgs2[4]["meta_json"]), {"publication_request": True})

        # 4. ExecutionError -> zero orphan messages, no publication.updated / chat.done
        fail_next = True
        self.events.clear()
        with self.assertRaises(ExecutionError):
            chat.generate_publication(work["id"], instruction="会失败的整理", record_in_chat=True, focus_option=focus)
        self.assertEqual(
            len(self.db.query_all("SELECT id FROM messages WHERE work_id = ?", (work["id"],))),
            6,
        )
        self.assertEqual([ev for ev, _ in self.events if ev in ("publication.updated", "chat.done")], [])
        fail_next = False

        # 5. Parameter validation errors
        with self.assertRaises(ValueError):
            chat.generate_publication(work["id"], instruction=123)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            chat.generate_publication(work["id"], instruction="x" * 4001)
        with self.assertRaises(ValueError):
            chat.generate_publication(work["id"], record_in_chat="yes")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            chat.generate_publication(work["id"], focus_option={"mode": "refine", "text": ""})

    def test_chat_images_validation_persistence_prompt_and_guards(self) -> None:
        # 1. Pure stdlib image validator: PNG, JPEG (baseline + progressive), WebP (lossy/lossless/VP8X)
        png_bytes = _make_img("PNG", (30, 120, 210), (48, 32))
        jpg_buf = io.BytesIO()
        Image.new("RGB", (40, 28), (180, 90, 40)).save(jpg_buf, format="JPEG", progressive=True)
        jpg_bytes = jpg_buf.getvalue()
        webp_lossy_buf = io.BytesIO()
        Image.new("RGB", (36, 24), (70, 150, 90)).save(webp_lossy_buf, format="WEBP", lossless=False)
        webp_lossy = webp_lossy_buf.getvalue()
        webp_lossless_buf = io.BytesIO()
        Image.new("RGB", (36, 24), (70, 150, 90)).save(webp_lossless_buf, format="WEBP", lossless=True)
        webp_lossless = webp_lossless_buf.getvalue()
        webp_vp8x_buf = io.BytesIO()
        Image.new("RGBA", (32, 32), (70, 150, 90, 128)).save(webp_vp8x_buf, format="WEBP", icc_profile=b"\x00" * 16)
        webp_vp8x = webp_vp8x_buf.getvalue()

        self.assertEqual(_validate_chat_image(png_bytes), ("image/png", "png"))
        self.assertEqual(_validate_chat_image(jpg_bytes), ("image/jpeg", "jpg"))
        self.assertEqual(_validate_chat_image(webp_lossy), ("image/webp", "webp"))
        self.assertEqual(_validate_chat_image(webp_lossless), ("image/webp", "webp"))
        self.assertEqual(_validate_chat_image(webp_vp8x), ("image/webp", "webp"))

        # Reject empty, non-image, GIF, truncated, oversized, and impossible dimensions
        gif_buf = io.BytesIO()
        Image.new("RGB", (16, 16), (10, 20, 30)).save(gif_buf, format="GIF")
        zero_png = bytearray(png_bytes)
        zero_png[16:24] = b"\x00" * 8
        huge_dim_png = bytearray(png_bytes)
        huge_dim_png[16:20] = (20000).to_bytes(4, "big")
        for bad in (b"", b"not an image", gif_buf.getvalue(), png_bytes[:18], jpg_bytes[:10], b"RIFF\x10\x00\x00\x00WEBP", bytes(zero_png), bytes(huge_dim_png)):
            with self.assertRaisesRegex(ValueError, "仅支持 PNG、JPEG、WebP"):
                _validate_chat_image(bad)
        with self.assertRaisesRegex(ValueError, "单张图片不能超过 8 MB"):
            _validate_chat_image(png_bytes + b"\x00" * (MAX_CHAT_IMAGE_BYTES + 1))

        # 2. Send image-only message (empty text -> DEFAULT_CHAT_IMAGE_PROMPT), persist to chat_images, zero ref pollution
        backend = FakeBackend(lambda req, on_ev: ExecutionResult(text="已结合图片给出建议。", capabilities={"text"}))
        chat = ChatService(self.db, backend, emit=self.emit)
        w1 = self.library.create_work(title="看图讨论作品")
        w2 = self.library.create_work(title="其他作品")

        res1 = chat.send_message(w1["id"], "", images=[(png_bytes, "草图.png"), (webp_lossless, "配色参考.webp")])
        self.assertEqual(res1["user_message"]["content"], DEFAULT_CHAT_IMAGE_PROMPT)
        imgs_meta = res1["user_message"]["meta"]["images"]
        self.assertEqual(len(imgs_meta), 2)
        self.assertEqual([i["mime"] for i in imgs_meta], ["image/png", "image/webp"])
        self.assertEqual([i["ext"] for i in imgs_meta], ["png", "webp"])
        self.assertEqual([i["name"] for i in imgs_meta], ["草图.png", "配色参考.webp"])

        req1 = backend.requests[-1]
        self.assertEqual(len(req1.images), 2)
        self.assertTrue(all(p.is_file() and f"works/{w1['id']}/chat_images/" in p.as_posix() for p in req1.images))
        self.assertIn("【本轮作者附图】", req1.prompt)
        self.assertIn("2 张讨论图片", req1.prompt)
        self.assertIn("不会自动加入参考图", req1.prompt)
        self.assertEqual(self.db.query_all("SELECT * FROM reference_images"), [])

        # 3. Coexistence with attached candidate: candidate path precedes chat images
        sb = chat.save_storyboard(w1["id"], _sample_spec())
        cid = _insert_candidate(self.db, w1["id"], "p1", png_bytes, page_manuscript_sha256(sb["spec"], "p1"))
        res2 = chat.send_message(
            w1["id"], "结合草图帮我改这张画稿", candidate_id=cid, page_key="p1", images=[(jpg_bytes, "参考草图.jpg")],
        )
        self.assertIn("attachment", res2["user_message"]["meta"])
        self.assertEqual(len(res2["user_message"]["meta"]["images"]), 1)
        req2 = backend.requests[-1]
        self.assertEqual(len(req2.images), 2)
        self.assertIn(f"works/{w1['id']}/pages/p1/{cid}.png", req2.images[0].as_posix())
        self.assertIn(f"works/{w1['id']}/chat_images/", req2.images[1].as_posix())
        self.assertIn("排在审阅画稿之后", req2.prompt)

        # 4. read_chat_image normal read + cross-work / invalid ID / trashed / tampered guards
        img0 = imgs_meta[0]
        raw_read, mime_read, fname_read = chat.read_chat_image(w1["id"], img0["id"])
        self.assertEqual(raw_read, png_bytes)
        self.assertEqual(mime_read, "image/png")
        self.assertEqual(fname_read, "草图.png")

        with self.assertRaises(NotFoundError):
            chat.read_chat_image(w2["id"], img0["id"])
        for bad_id in ("../etc/passwd", "not-hex", img0["id"].upper(), "0" * 32):
            with self.assertRaises(NotFoundError):
                chat.read_chat_image(w1["id"], bad_id)

        # 5. Validation errors (over 4 images, total > 20 MB, empty text + no images, None text) leave zero orphan files
        img_dir = self.db.safe_path(f"works/{w2['id']}/chat_images")
        with self.assertRaisesRegex(ValueError, "最多附带 4 张"):
            chat.send_message(w2["id"], "五张图", images=[(png_bytes, f"{i}.png") for i in range(5)])
        big_png = png_bytes + b"\x00" * (6_000_000 - len(png_bytes))
        with self.assertRaisesRegex(ValueError, "总大小不能超过 20 MB"):
            chat.send_message(w2["id"], "超总上限", images=[(big_png, f"b{i}.png") for i in range(4)])
        with self.assertRaisesRegex(ValueError, "消息内容不能为空"):
            chat.send_message(w2["id"], "   ", images=[])
        with self.assertRaisesRegex(ValueError, "消息内容不能为空"):
            chat.send_message(w2["id"], None, images=[(png_bytes, "a.png")])  # type: ignore[arg-type]
        self.assertFalse(img_dir.exists())

        # Tampered image file -> ValueError; trashed work -> NotFoundError
        saved_file = self.db.safe_path(f"works/{w1['id']}/chat_images/{img0['id']}.png")
        saved_file.write_bytes(b"corrupted")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            chat.read_chat_image(w1["id"], img0["id"])
        self.library.delete_work(w1["id"])
        with self.assertRaises(NotFoundError):
            chat.read_chat_image(w1["id"], imgs_meta[1]["id"])

    def test_creative_intent_versioning_extract_no_overwrite_prompt_anchoring_and_export(self) -> None:
        work_a = self.library.create_work("创作意图作品 A")
        work_b = self.library.create_work("隔离对比作品 B")
        wid_a, wid_b = work_a["id"], work_b["id"]
        self.library.update_work(wid_a, materials="参考资料：TCP 三次握手防旧包半开连接。")

        def handle(req: ExecutionRequest, on_event: Callable[[dict], None]) -> ExecutionResult:
            props = (req.output_schema or {}).get("properties") or {}
            if req.operation == "discussion":
                return ExecutionResult(text="明白，我们紧扣已确认的核心观点展开。")
            if req.operation == "storyboard":
                if "intent" in props:
                    on_event({"type": "progress", "phase": "thinking", "message": "正在提炼候选创作意图…", "detail": "intent"})
                    return ExecutionResult(text=json.dumps({
                        "intent": {
                            "target_reader": "后端与网络初学者",
                            "core_question": "为什么两次握手挡不住旧包重现？",
                            "thesis": "多一次确认是为了让双方核对本次连接的真实起点。",
                            "reader_takeaway": "能用日常类比讲清历史旧包风险。",
                            "opening_question": "两次握手明明通了，为什么还要多发一次？",
                            "must_keep": ["旧 SYN 延迟到达的对照", "旧 SYN 延迟到达的对照"],
                            "confirmed_decisions": ["全程用快递签收类比"],
                            "exclusions": ["不展开滑动窗口公式"],
                        },
                        "note": "已根据讨论提炼候选意图，助手之前随口提的四次挥手彩蛋未写入已确认决定。",
                    }, ensure_ascii=False))
                if "summary" in props:
                    return ExecutionResult(text=json.dumps({
                        "page": _sample_spec()["pages"][0],
                        "summary": "已按创作意图调整第 1 页节奏。",
                    }, ensure_ascii=False))
                return ExecutionResult(text=json.dumps(_sample_spec(), ensure_ascii=False))
            if req.operation == "publication":
                return ExecutionResult(text=json.dumps({
                    "titles": [{"angle": "反常识追问", "text": "为什么两次握手挡不住幽灵旧包？"}],
                    "bodies": [{"angle": "反常识追问", "text": "真正要防的不是丢包，而是迟到的旧请求。"}],
                    "hashtags": [{"text": "#计算机网络 #知识漫画"}],
                }, ensure_ascii=False))
            raise AssertionError(req.operation)

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)

        # 1. Fresh work starts with empty intent (rev 0)
        v0 = chat.get_intent(wid_a)
        self.assertEqual(v0["revision"], 0)
        self.assertTrue(v0["is_empty"])
        self.assertEqual(v0["content_sha256"], "")
        self.assertEqual(v0["updated_at"], "")
        self.assertEqual(v0["history"], [])

        # 2. Save rev 1 with expected_revision=0; emits intent.updated
        self.events.clear()
        intent_v1 = {
            "target_reader": "对网络协议感到抽象的开发者",
            "core_question": "为什么建立可靠连接必须三次握手？",
            "thesis": "三次握手核心是防历史延迟 SYN 制造半开连接。",
            "reader_takeaway": "一眼看懂双向序列号同步的必要性。",
            "opening_question": "只握两次手到底会出什么乱子？",
            "must_keep": ["旧 SYN 幽灵包对照", "终端抓包界面", "旧 SYN 幽灵包对照"],
            "confirmed_decisions": ["采用双角色对话", "保留最小三格对照"],
            "exclusions": ["不讲拥塞控制算法"],
        }
        v1 = chat.save_intent(wid_a, intent_v1, expected_revision=0, source="manual")
        self.assertEqual(v1["revision"], 1)
        self.assertFalse(v1["is_empty"])
        self.assertEqual(len(v1["content_sha256"]), 64)
        self.assertEqual(v1["intent"]["must_keep"], ["旧 SYN 幽灵包对照", "终端抓包界面"])
        self.assertEqual(len(v1["history"]), 1)
        self.assertEqual(v1["history"][0]["revision"], 1)
        self.assertEqual(v1["history"][0]["source"], "manual")
        self.assertEqual(v1["history"][0]["core_question"], intent_v1["core_question"])
        self.assertEqual(v1["history"][0]["thesis"], intent_v1["thesis"])
        self.assertEqual(
            [ev for ev, _ in self.events],
            ["intent.updated"],
        )

        # 3. Optimistic lock conflict & invalid params do NOT modify DB
        with self.assertRaises(ConflictError):
            chat.save_intent(wid_a, {"core_question": "冲突写入"}, expected_revision=0)
        for bad_rev in (True, False, -1, "1"):
            with self.assertRaises(ValueError):
                chat.save_intent(wid_a, {"core_question": "坏版本"}, expected_revision=bad_rev)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            chat.save_intent(wid_a, {"core_question": "坏来源"}, source="unknown_source")
        self.assertEqual(chat.get_intent(wid_a)["revision"], 1)

        # 4. Save rev 2 and restore rev 1 -> rev 3 (lossless history, source='restore')
        v2 = chat.save_intent(
            wid_a,
            {**intent_v1, "core_question": "改版核心问题：二次握手为什么不安全？", "thesis": "第二版观点"},
            expected_revision=1,
            source="extract_confirmed",
        )
        self.assertEqual(v2["revision"], 2)
        self.assertEqual([h["revision"] for h in v2["history"]], [2, 1])

        self.events.clear()
        v3 = chat.restore_intent(wid_a, 1)
        self.assertEqual(v3["revision"], 3)
        self.assertEqual(v3["intent"], v1["intent"])
        self.assertEqual(v3["content_sha256"], v1["content_sha256"])
        self.assertEqual([h["revision"] for h in v3["history"]], [3, 2, 1])
        self.assertEqual([h["source"] for h in v3["history"]], ["restore", "extract_confirmed", "manual"])
        self.assertEqual([ev for ev, _ in self.events], ["intent.updated"])

        # Restore validation & cross-work isolation
        with self.assertRaises(NotFoundError):
            chat.restore_intent(wid_a, 99)
        with self.assertRaises(NotFoundError):
            chat.restore_intent(wid_b, 1)
        for bad_r in (0, -2, True, "1"):
            with self.assertRaises(ValueError):
                chat.restore_intent(wid_a, bad_r)  # type: ignore[arg-type]

        # 5. extract_intent uses read-only storyboard sandbox, emits chat.progress(kind='intent'),
        #    and NEVER overwrites confirmed intent or DB rows!
        self.events.clear()
        extracted = chat.extract_intent(wid_a, instruction="帮我梳理核心对照", task_id="task-intent-1")
        req_ext = backend.requests[-1]
        self.assertEqual(req_ext.operation, "storyboard")
        self.assertEqual(req_ext.output_schema, prompts.INTENT_EXTRACT_SCHEMA)
        assert req_ext.stage_policy is not None
        self.assertFalse(req_ext.stage_policy.allow_image)
        self.assertFalse(req_ext.stage_policy.allow_commands)
        self.assertIn("作者已确认的决定", req_ext.prompt)
        self.assertIn("绝不编造", req_ext.prompt)
        self.assertIn("帮我梳理核心对照", req_ext.prompt)
        self.assertIn(intent_v1["thesis"], req_ext.prompt)
        self.assertEqual(extracted["based_on_revision"], 3)
        self.assertEqual(extracted["based_on_sha256"], v3["content_sha256"])
        self.assertEqual(extracted["candidate"]["must_keep"], ["旧 SYN 延迟到达的对照"])
        self.assertIn("四次挥手彩蛋", extracted["note"])
        # Zero DB mutation & zero intent.updated event
        self.assertEqual(chat.get_intent(wid_a)["revision"], 3)
        self.assertEqual(chat.get_intent(wid_a)["intent"], v1["intent"])
        self.assertEqual([ev for ev, _ in self.events], ["chat.op.started", "chat.progress", "chat.op.finished"])
        self.assertEqual(self.events[1][1]["kind"], "intent")
        self.assertEqual(self.events[1][1]["task_id"], "task-intent-1")

        # 6. Full-flow prompt anchoring: discussion, storyboard, page_rewrite, publication
        backend.requests.clear()
        chat.send_message(wid_a, "我们怎么设计第一页开场？")
        chat.generate_storyboard(wid_a, "按创作意图生成分镜")
        chat.rewrite_page(wid_a, "p1", "加强第一格反差")
        chat.generate_publication(wid_a, requirements="克制面向工程师")
        disc_p, sb_p, rw_p, pub_p = (r.prompt for r in backend.requests)
        for p in (disc_p, sb_p, rw_p, pub_p):
            self.assertIn("【已确认的创作意图", p)
            self.assertIn("对网络协议感到抽象的开发者", p)
            self.assertIn("为什么建立可靠连接必须三次握手？", p)
            self.assertIn("三次握手核心是防历史延迟 SYN 制造半开连接。", p)
            self.assertIn("旧 SYN 幽灵包对照", p)
            self.assertIn("不讲拥塞控制算法", p)
        # Hard rule forbidding printing intent metadata into comic panels/bubbles
        self.assertIn("严禁把上述创作意图字段", sb_p)
        self.assertIn("直接当作需要印在漫画画面", sb_p)
        self.assertIn("严禁把创作意图说明文字直接当作需要印进漫画画面", rw_p)
        self.assertIn("紧扣上述核心问题", pub_p)

        # Cross-work prompt isolation: work_b has empty intent -> NO creative intent block in prompts
        backend.requests.clear()
        chat.send_message(wid_b, "独立作品讨论")
        self.assertNotIn("【已确认的创作意图", backend.requests[-1].prompt)
        self.assertNotIn("旧 SYN 幽灵包对照", backend.requests[-1].prompt)

        # 7. Publication staleness & export consistency when creative intent changes
        sb = chat.get_storyboard(wid_a)
        assert sb is not None
        _insert_candidate(self.db, wid_a, "p1", _make_img(color=(10, 80, 160)), page_manuscript_sha256(sb["spec"], "p1"))
        pub_fresh = chat.generate_publication(wid_a)
        chat.select_publication(wid_a, {
            "title_id": pub_fresh["titles"][-1]["id"],
            "body_id": pub_fresh["bodies"][-1]["id"],
            "hashtag_id": pub_fresh["hashtags"][-1]["id"],
        })
        self.assertFalse(chat.get_publication(wid_a)["stale"])
        fp_before = self.export.export_fingerprint(wid_a)
        zip1, _ = self.export.export_zip(wid_a, expected_fingerprint=fp_before)
        with zipfile.ZipFile(io.BytesIO(zip1)) as zf:
            self.assertEqual(set(zf.namelist()), {
                "pages/01_p1.png", "storyboard.json", "storyboard.md",
                "publication.json", "publication.md", "report.json",
            })
            self.assertFalse(json.loads(zf.read("publication.json").decode("utf-8"))["stale"])
            rep1 = json.loads(zf.read("report.json").decode("utf-8"))
            self.assertEqual(rep1["creative_intent"]["revision"], 3)
            self.assertEqual(rep1["creative_intent"]["intent"], v1["intent"])

        # Updating confirmed intent marks publication stale & updates export fingerprint + report.json
        v4 = chat.save_intent(wid_a, {**v1["intent"], "thesis": "更新后的核心观点，触发发布文案过期"}, expected_revision=3)
        self.assertEqual(v4["revision"], 4)
        self.assertTrue(chat.get_publication(wid_a)["stale"])
        with self.assertRaises(ConflictError):
            self.export.export_zip(wid_a, expected_fingerprint=fp_before)
        zip2, _ = self.export.export_zip(wid_a)
        with zipfile.ZipFile(io.BytesIO(zip2)) as zf:
            self.assertTrue(json.loads(zf.read("publication.json").decode("utf-8"))["stale"])
            self.assertIn("已过期", zf.read("publication.md").decode("utf-8"))
            rep2 = json.loads(zf.read("report.json").decode("utf-8"))
            self.assertEqual(rep2["creative_intent"]["revision"], 4)
            self.assertEqual(rep2["creative_intent"]["intent"]["thesis"], "更新后的核心观点，触发发布文案过期")

        # Clearing creative intent to empty omits creative_intent block from prompts & report.json
        v5 = chat.save_intent(wid_a, {}, expected_revision=4)
        self.assertTrue(v5["is_empty"])
        self.assertEqual(v5["content_sha256"], "")
        backend.requests.clear()
        chat.send_message(wid_a, "清空意图后的普通讨论")
        self.assertNotIn("【已确认的创作意图", backend.requests[-1].prompt)
        zip3, _ = self.export.export_zip(wid_a)
        with zipfile.ZipFile(io.BytesIO(zip3)) as zf:
            self.assertNotIn("creative_intent", json.loads(zf.read("report.json").decode("utf-8")))

    def test_narrative_review_case1_fragmented_blind_read_isolation_and_editorial(self) -> None:
        # Signature check: blind_reader_prompt accepts ONLY storyboard
        sig = inspect.signature(prompts.blind_reader_prompt)
        self.assertEqual(list(sig.parameters.keys()), ["storyboard"])
        # No 100-point score fields in review schemas
        for schema in (prompts.NARRATIVE_EDITORIAL_SCHEMA, prompts.WORK_FINISHED_REVIEW_SCHEMA):
            for forbidden_key in ("score", "rating", "points"):
                self.assertNotIn(forbidden_key, schema["properties"])

        # Configure personal_prompt & project settings to verify Step 1 NEVER receives them
        st0 = self.library.get_settings()
        self.library.update_settings(
            {"personal_prompt": "个人偏好_绝不可泄漏给盲读"}, expected_revision=st0["revision"],
        )
        proj = self.library.create_project(
            "独立测试项目", settings={"characters": "项目设定_绝不可泄漏给盲读"},
        )
        work = self.library.create_work("书法与咖啡割裂样本", project_id=proj["id"])
        wid = work["id"]
        self.library.update_work(wid, materials="参考资料_绝不可泄漏给盲读")

        # Seed chat history to verify Step 1 NEVER receives discussion history
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO messages(work_id, role, content, created_at) VALUES(?, 'user', ?, ?)",
                (wid, "作者历史讨论_绝不可泄漏给盲读", now_iso()),
            )
            self.db.execute(
                "INSERT INTO messages(work_id, role, content, created_at) VALUES(?, 'assistant', ?, ?)",
                (wid, "助手历史建议_绝不可泄漏给盲读", now_iso()),
            )

        fragmented_spec = {
            "title": "专注的力量",
            "subtitle": "从笔尖到杯沿",
            "title_display": "first_page",
            "subtitle_display": "page_override",
            "footer": "@独立案例",
            "core_question": "分镜核心问题_绝不可泄漏给盲读",
            "art_direction": "分镜画风设定_绝不可泄漏给盲读",
            "characters": [{"name": "阿墨", "appearance": "角色内部外观设定_绝不可泄漏给盲读"}],
            "pages": [
                {
                    "page_key": "p1",
                    "role": "main",
                    "subtitle": "起笔悬腕",
                    "purpose": "第一页隐藏目的_绝不可泄漏给盲读",
                    "panels": [{
                        "scene": "阿墨在书桌前铺开宣纸练习毛笔楷书",
                        "dialogue": [{"speaker": "阿墨", "text": "写好横画要稳住手腕呼吸。"}],
                    }],
                },
                {
                    "page_key": "p2",
                    "role": "main",
                    "subtitle": "九十二度注水",
                    "purpose": "第二页隐藏目的_绝不可泄漏给盲读",
                    "panels": [{
                        "scene": "画面突然切到吧台，阿墨举着手冲壶给滤杯画圈注水",
                        "dialogue": [{"speaker": "阿墨", "text": "闷蒸三十秒再绕圈，萃取才均匀。"}],
                        "screen_text": "92°C · 1:15",
                    }],
                },
                {
                    "page_key": "p3",
                    "role": "main",
                    "subtitle": "匠心相通",
                    "purpose": "第三页隐藏目的_绝不可泄漏给盲读",
                    "panels": [{
                        "scene": "阿墨端着咖啡站在毛笔字旁微笑",
                        "dialogue": [{"speaker": "阿墨", "text": "万物皆专注，慢下来就是最好的匠心！"}],
                    }],
                },
            ],
        }

        blind_reply = {
            "perceived_story": "第1页讲练毛笔字稳住手腕，第2页突然讲手冲咖啡闷蒸注水，第3页用一句匠心口号把两件事硬绑在一起。",
            "opening_question": "",
            "question_answered": "no",
            "answer_evidence": "开头没有抛出明确问题，后两页也未解释书法与咖啡的因果关联。",
            "confusing_jumps": [{
                "page_key": "p2",
                "description": "从书桌练字毫无铺垫地跳到吧台冲咖啡。",
                "evidence": "第1页还在讲横画悬腕，第2页直接写92°C闷蒸三十秒。",
            }],
            "missing_links": [{
                "page_keys": ["p1", "p2"],
                "description": "缺少两个场景之间共通机制或节奏过渡的说明。",
                "evidence": "两页分别展示不同技艺细节，没有任何衔接句或视觉对应。",
            }],
            "without_slogan_clear": "no",
            "without_slogan_note": "遮掉第3页“万物皆专注”金句后，前两页像两篇互不相干的科普碎片。",
            "reader_takeaway": "练字要稳、手冲要控温，但不清楚这篇漫画真正想说明什么机制。",
            "drop_off_pages": [{"page_key": "p2", "reason": "突然换话题让人以为翻错了漫画。"}],
        }
        editorial_reply = {
            "verdict": "suggest_changes",
            "narrative_coherence": "needs_attention",
            "narrative_coherence_summary": "跨页场景跳跃且依赖结尾金句硬拔，缺少共同机制的叙事桥梁。",
            "intent_alignment": "drifted",
            "intent_alignment_summary": "作者想讲手部微动作反馈闭环，但读者只看到两段孤立技艺和一句空泛口号。",
            "summary": "整篇存在明显叙事割裂，建议先补齐核心机制桥梁，再删去结尾说教口号。",
            "strengths": ["单格场景具体，人物动作清楚。"],
            "issues": [{
                "id": "nr-1",
                "category": "narrative_gap",
                "where": "p1 到 p2 转场",
                "affected_pages": ["p1", "p2", "ghost-p99"],
                "problem": "从书法练字直接切到手冲咖啡缺少机制过渡，读者无法理解二者为何并置。",
                "evidence": "盲读反馈第2页突然换话题，遮掉第3页口号后完全看不出共同主线。",
                "reader_impact": "陌生读者在翻到第2页时会困惑出戏。",
                "minimal_fix": "在 p1 末格与 p2 首格加入相同的“即时手感微调”视觉对照，用同一核心问题串起两页。",
            }],
        }

        def handle(req: ExecutionRequest, on_event: Callable[[dict], None]) -> ExecutionResult:
            props = (req.output_schema or {}).get("properties") or {}
            if "perceived_story" in props:
                on_event({"type": "progress", "phase": "thinking", "message": "盲读思考中"})
                return ExecutionResult(text=json.dumps(blind_reply, ensure_ascii=False))
            if "narrative_coherence_summary" in props:
                on_event({"type": "progress", "phase": "thinking", "message": "编辑对照中"})
                return ExecutionResult(text=json.dumps(editorial_reply, ensure_ascii=False))
            raise AssertionError(f"Unexpected schema: {props.keys()}")

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)
        sb = chat.save_storyboard(wid, fragmented_spec)
        intent = chat.save_intent(
            wid,
            {
                "target_reader": "对技能习得感兴趣的普通读者",
                "core_question": "创作意图核心问题_绝不可泄漏给盲读",
                "thesis": "创作意图观点_绝不可泄漏给盲读",
                "must_keep": ["用同一反馈闭环拆解微动作控制"],
                "exclusions": ["不用鸡汤金句强行收尾"],
            },
            expected_revision=0,
        )
        self.events.clear()

        res = chat.run_narrative_review(wid, task_id="nr-case1")
        self.assertEqual(len(backend.requests), 2)
        req1, req2 = backend.requests

        # Step 1: strict physical isolation verification
        self.assertEqual(req1.operation, "review")
        assert req1.stage_policy is not None
        self.assertFalse(req1.stage_policy.allow_image)
        self.assertFalse(req1.stage_policy.allow_commands)
        self.assertEqual(req1.instructions, prompts.BLIND_READER_INSTRUCTIONS)
        self.assertNotIn("个人偏好_绝不可泄漏给盲读", req1.instructions)
        self.assertNotIn("项目设定_绝不可泄漏给盲读", req1.instructions)
        self.assertEqual(req1.output_schema, prompts.BLIND_READER_SCHEMA)
        for secret in (
            "参考资料_绝不可泄漏给盲读",
            "作者历史讨论_绝不可泄漏给盲读",
            "助手历史建议_绝不可泄漏给盲读",
            "创作意图核心问题_绝不可泄漏给盲读",
            "创作意图观点_绝不可泄漏给盲读",
            "分镜核心问题_绝不可泄漏给盲读",
            "分镜画风设定_绝不可泄漏给盲读",
            "角色内部外观设定_绝不可泄漏给盲读",
            "第一页隐藏目的_绝不可泄漏给盲读",
            "第二页隐藏目的_绝不可泄漏给盲读",
            "第三页隐藏目的_绝不可泄漏给盲读",
            '"core_question"',
            '"purpose"',
        ):
            self.assertNotIn(secret, req1.prompt)
        # Step 1 DOES include visible story content
        self.assertIn("写好横画要稳住手腕呼吸。", req1.prompt)
        self.assertIn("92°C · 1:15", req1.prompt)
        self.assertIn("万物皆专注，慢下来就是最好的匠心！", req1.prompt)

        # Step 2: receives blind_read + creative_intent + storyboard
        self.assertEqual(req2.operation, "review")
        self.assertEqual(req2.output_schema, prompts.NARRATIVE_EDITORIAL_SCHEMA)
        self.assertIn("创作意图核心问题_绝不可泄漏给盲读", req2.prompt)
        self.assertIn("从书桌练字毫无铺垫地跳到吧台冲咖啡。", req2.prompt)

        # Result structure, bogus affected_pages filtered out, storyboard & intent untouched
        self.assertEqual(res["kind"], "narrative")
        self.assertFalse(res["stale"])
        self.assertEqual(res["stale_reasons"], [])
        self.assertFalse(res["reused"])
        self.assertEqual(res["blind_read"]["without_slogan_clear"], "no")
        self.assertEqual(res["editorial"]["verdict"], "suggest_changes")
        self.assertEqual(res["editorial"]["narrative_coherence"], "needs_attention")
        self.assertEqual(len(res["editorial"]["issues"]), 1)
        self.assertEqual(res["editorial"]["issues"][0]["affected_pages"], ["p1", "p2"])
        self.assertEqual(chat.get_storyboard(wid)["revision"], sb["revision"])
        self.assertEqual(chat.get_intent(wid)["revision"], intent["revision"])

        # Progress & review.updated SSE events emitted
        progress_kinds = [pl["kind"] for ev, pl in self.events if ev == "chat.progress"]
        self.assertTrue(progress_kinds and all(k == "narrative_review" for k in progress_kinds))
        self.assertIn(("review.updated", {"work_id": wid, "kind": "narrative"}), self.events)

    def test_narrative_review_case2_topic_drift_and_no_intent_pass(self) -> None:
        # Independent 5-page fluent comic that drifts from confirmed intent (knee injury pacing vs shoe buying guide)
        work_drift = self.library.create_work("流畅但主题漂移样本")
        wid_d = work_drift["id"]
        five_page_spec = {
            "title": "第一次挑跑鞋怎么不踩坑",
            "subtitle": "五步选对缓震与支撑",
            "title_display": "first_page",
            "subtitle_display": "page_override",
            "core_question": "如何按足弓挑一双舒服的跑鞋？",
            "pages": [
                {
                    "page_key": f"p{i}",
                    "role": "main",
                    "subtitle": f"选鞋第 {i} 步",
                    "purpose": f"说明选鞋第 {i} 步",
                    "panels": [{
                        "scene": f"小周在跑鞋店试穿第 {i} 双不同中底结构的跑鞋",
                        "dialogue": [{"speaker": "小周", "text": f"第 {i} 步看中底回弹和足弓贴合度，走起来真稳。"}],
                    }],
                }
                for i in range(1, 6)
            ],
        }
        blind_fluent = {
            "perceived_story": "一位新手按足弓、缓震、前掌弯折等五个步骤流畅挑到合适跑鞋。",
            "opening_question": "新手如何按足型挑对跑鞋？",
            "question_answered": "yes",
            "answer_evidence": "p1 到 p5 循序渐进给出了完整判断步骤。",
            "confusing_jumps": [],
            "missing_links": [],
            "without_slogan_clear": "yes",
            "without_slogan_note": "每页试穿对照清晰，不靠口号就能读懂。",
            "reader_takeaway": "学会按足弓和缓震结构挑选入门跑鞋。",
            "drop_off_pages": [],
        }
        editorial_drifted = {
            "verdict": "suggest_changes",
            "narrative_coherence": "pass",
            "narrative_coherence_summary": "5 页推进顺畅自然，开篇问题得到完整回答。",
            "intent_alignment": "drifted",
            "intent_alignment_summary": "故事本身很流畅，但整体跑偏成了跑鞋导购，未回答“新手长跑膝盖受伤与配速循序渐进机制”，触碰了排除方向。",
            "summary": "叙事连贯但主题明显漂移，建议把重心拉回配速与负荷递增机制。",
            "strengths": ["五页节奏连贯，读起来轻松顺畅。"],
            "issues": [{
                "id": "drift-1",
                "category": "intent_drift",
                "where": "整篇主线（p1–p5）",
                "affected_pages": ["p1", "p2", "p3", "p4", "p5"],
                "problem": "整篇围绕挑跑鞋展开，与已确认的“配速循序渐进防膝伤”意图偏离，且触碰排除项。",
                "evidence": "陌生读者读完带走的是“挑入门跑鞋”，完全未接收到配速与关节负荷适应机制。",
                "reader_impact": "读者以为这是一篇装备导购，错失核心健康科普价值。",
                "minimal_fix": "保留小周跑步主线，把 5 页改为“配速过快引发负荷超限 -> 10% 递增量原则”的对照演进。",
            }],
        }
        editorial_no_intent = {
            "verdict": "pass",
            "narrative_coherence": "pass",
            "narrative_coherence_summary": "叙事完整清晰，前后衔接顺畅。",
            "intent_alignment": "pass",  # Deliberately wrong from mock -> service must force "no_intent"
            "intent_alignment_summary": "当前未设置创作意图，仅做叙事连贯性评价。",
            "summary": "整篇叙事连贯，可直接推进绘制。",
            "strengths": ["节奏自然，案例易懂。"],
            "issues": [],
        }

        mode = {"current": "drift"}

        def handle(req: ExecutionRequest, _ev: Callable[[dict], None]) -> ExecutionResult:
            props = (req.output_schema or {}).get("properties") or {}
            if "perceived_story" in props:
                return ExecutionResult(text=json.dumps(blind_fluent, ensure_ascii=False))
            return ExecutionResult(
                text=json.dumps(
                    editorial_drifted if mode["current"] == "drift" else editorial_no_intent,
                    ensure_ascii=False,
                )
            )

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)
        chat.save_storyboard(wid_d, five_page_spec)
        chat.save_intent(
            wid_d,
            {
                "core_question": "为什么新手长跑容易膝盖受伤？",
                "thesis": "决定膝盖承受力的是配速与周跑量的循序渐进，而不是盲目换贵装备。",
                "exclusions": ["不写成跑鞋选购导购"],
            },
            expected_revision=0,
        )
        res_drift = chat.run_narrative_review(wid_d)
        self.assertEqual(res_drift["editorial"]["narrative_coherence"], "pass")
        self.assertEqual(res_drift["editorial"]["intent_alignment"], "drifted")
        self.assertEqual(res_drift["editorial"]["verdict"], "suggest_changes")
        self.assertEqual(res_drift["editorial"]["issues"][0]["category"], "intent_drift")

        # Work without confirmed creative intent -> no_intent enforced, direct pass allowed
        mode["current"] = "no_intent"
        work_plain = self.library.create_work("无意图直接通过样本")
        chat.save_storyboard(work_plain["id"], five_page_spec)
        res_plain = chat.run_narrative_review(work_plain["id"])
        self.assertIn('必须填 "no_intent"', backend.requests[-1].prompt)
        self.assertEqual(res_plain["editorial"]["verdict"], "pass")
        self.assertEqual(res_plain["editorial"]["intent_alignment"], "no_intent")
        self.assertEqual(res_plain["editorial"]["issues"], [])

    def test_narrative_review_cache_staleness_midflight_edit_concurrency_fail_closed_and_isolation(self) -> None:
        work_a = self.library.create_work("审查状态与并发作品 A")
        work_b = self.library.create_work("审查隔离作品 B")
        wid_a, wid_b = work_a["id"], work_b["id"]

        blind_ok = {
            "perceived_story": "两页清晰解释了 TCP 三次握手。",
            "opening_question": "为什么不是两次握手？",
            "question_answered": "yes",
            "answer_evidence": "p1 发出 SYN，p2 返回 SYN-ACK。",
            "confusing_jumps": [],
            "missing_links": [],
            "without_slogan_clear": "yes",
            "without_slogan_note": "靠抓包画面即可理解。",
            "reader_takeaway": "理解握手的双向确认。",
            "drop_off_pages": [],
        }
        editorial_ok = {
            "verdict": "pass",
            "narrative_coherence": "pass",
            "narrative_coherence_summary": "连贯清晰。",
            "intent_alignment": "pass",
            "intent_alignment_summary": "与创作意图一致。",
            "summary": "叙事连贯，可直接进入绘制。",
            "strengths": ["机制清晰"],
            "issues": [],
        }

        state: dict[str, Any] = {
            "mode": "ok",
            "midflight_edit": False,
            "started": None,
            "release": None,
        }

        def handle(req: ExecutionRequest, _ev: Callable[[dict], None]) -> ExecutionResult:
            props = (req.output_schema or {}).get("properties") or {}
            if state["started"] is not None:
                state["started"].set()
            if state["release"] is not None:
                state["release"].wait(timeout=5.0)
            if state["mode"] == "bad_json":
                return ExecutionResult(text="{not-valid-json")
            if state["mode"] == "too_many_issues" and "narrative_coherence_summary" in props:
                four = [{
                    "id": f"i{k}", "category": "other", "where": "p1", "affected_pages": ["p1"],
                    "problem": "p", "evidence": "e", "reader_impact": "r", "minimal_fix": "m",
                } for k in range(4)]
                return ExecutionResult(text=json.dumps({**editorial_ok, "issues": four}, ensure_ascii=False))
            if "perceived_story" in props:
                if state["midflight_edit"]:
                    state["midflight_edit"] = False
                    chat.save_storyboard(wid_a, _sample_spec(p1_text="审查中途用户改过的新台词！"))
                return ExecutionResult(text=json.dumps(blind_ok, ensure_ascii=False))
            return ExecutionResult(text=json.dumps(editorial_ok, ensure_ascii=False))

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)

        # Missing storyboard rejected
        with self.assertRaisesRegex(ValueError, "先生成或保存分镜"):
            chat.run_narrative_review(wid_a)
        with self.assertRaisesRegex(ValueError, "布尔值"):
            chat.run_narrative_review(wid_a, force="yes")  # type: ignore[arg-type]

        chat.save_storyboard(wid_a, _sample_spec())
        chat.save_intent(wid_a, {"core_question": "为什么需要三次握手？"}, expected_revision=0)

        # 1. First run -> 2 backend calls, reused=False, stale=False
        r1 = chat.run_narrative_review(wid_a)
        self.assertEqual(len(backend.requests), 2)
        self.assertFalse(r1["reused"])
        self.assertFalse(r1["stale"])

        # 2. Second run without changes -> cache hit (reused=True, 0 new calls)
        r2 = chat.run_narrative_review(wid_a)
        self.assertEqual(len(backend.requests), 2)
        self.assertTrue(r2["reused"])
        self.assertEqual(r2["id"], r1["id"])

        # 3. force=True -> re-runs 2 calls, new record, reused=False
        r3 = chat.run_narrative_review(wid_a, force=True)
        self.assertEqual(len(backend.requests), 4)
        self.assertFalse(r3["reused"])
        self.assertNotEqual(r3["id"], r1["id"])

        # 4. Cross-work isolation: work_b has None
        self.assertIsNone(chat.get_narrative_review(wid_b))
        self.assertIsNone(chat.get_work_review(wid_b))

        # 5. Editing intent marks review stale with "创作意图已更新"
        chat.save_intent(wid_a, {"core_question": "修改后的意图问题"}, expected_revision=1)
        g_int = chat.get_narrative_review(wid_a)
        assert g_int is not None
        self.assertTrue(g_int["stale"])
        self.assertEqual(g_int["stale_reasons"], ["创作意图已更新"])

        # 6. Editing storyboard adds "分镜已更新"
        chat.save_storyboard(wid_a, _sample_spec(p1_text="第二版分镜台词"))
        g_both = chat.get_narrative_review(wid_a)
        assert g_both is not None
        self.assertTrue(g_both["stale"])
        self.assertEqual(g_both["stale_reasons"], ["分镜已更新", "创作意图已更新"])

        # 7. Mid-flight storyboard edit: frozen snapshot saved, newer storyboard NOT overwritten, result immediately stale!
        rev_before_mid = chat.get_storyboard(wid_a)["revision"]
        state["midflight_edit"] = True
        r_mid = chat.run_narrative_review(wid_a)
        sb_after_mid = chat.get_storyboard(wid_a)
        assert sb_after_mid is not None
        self.assertEqual(sb_after_mid["revision"], rev_before_mid + 1)
        self.assertEqual(sb_after_mid["spec"]["pages"][0]["panels"][0]["dialogue"][0]["text"], "审查中途用户改过的新台词！")
        self.assertEqual(r_mid["storyboard_rev"], rev_before_mid)
        self.assertTrue(r_mid["stale"])
        self.assertIn("分镜已更新", r_mid["stale_reasons"])
        g_mid = chat.get_narrative_review(wid_a)
        assert g_mid is not None
        self.assertTrue(g_mid["stale"])

        # 8. Invalid JSON & schema overflow (>3 issues) fail closed without corrupting previous review
        prev_id = g_mid["id"]
        for bad_mode in ("bad_json", "too_many_issues"):
            state["mode"] = bad_mode
            with self.assertRaises(ExecutionError):
                chat.run_narrative_review(wid_a, force=True)
            self.assertEqual(chat.get_narrative_review(wid_a)["id"], prev_id)
        state["mode"] = "ok"

        # 9. Concurrent double-click raises ConflictError and releases slot cleanly afterwards
        started, release = threading.Event(), threading.Event()
        state["started"], state["release"] = started, release
        holder: dict[str, Any] = {}

        def worker() -> None:
            holder["result"] = chat.run_narrative_review(wid_a, force=True)

        t = threading.Thread(target=worker)
        t.start()
        self.assertTrue(started.wait(timeout=3.0))
        calls_during = len(backend.requests)
        with self.assertRaises(ConflictError):
            chat.run_narrative_review(wid_a)
        self.assertEqual(len(backend.requests), calls_during)
        release.set()
        t.join(timeout=5.0)
        state["started"], state["release"] = None, None
        self.assertFalse(holder["result"]["stale"])
        # Slot released: subsequent cache hit works
        self.assertTrue(chat.run_narrative_review(wid_a)["reused"])

    def test_work_finished_review_images_adoption_switch_and_guards(self) -> None:
        work = self.library.create_work("整篇成稿图片复核作品")
        wid = work["id"]
        spec = _sample_spec(with_appendix=True)

        finished_reply = {
            "verdict": "suggest_changes",
            "narrative_coherence": "pass",
            "intent_alignment": "drifted",
            "visual_consistency": "needs_attention",
            "summary": "第2页画面丢失了确认箭头对照且主角帽衫颜色漂移。",
            "strengths": ["第1页终端界面清晰易读。"],
            "issues": [{
                "id": "wr-1",
                "category": "character_drift",
                "where": "第2页第1格",
                "affected_pages": ["p2", "nonexistent-page"],
                "problem": "小图在第2页换成了绿色外套，与第1页蓝色连帽衫不一致。",
                "evidence": "对比第1张附图与第2张附图，主角服饰颜色明显变化。",
                "reader_impact": "读者容易误以为换了新角色。",
                "minimal_fix": "保持第2页小图蓝色连帽衫外观并重画第2页。",
            }],
        }

        state: dict[str, Any] = {"started": None, "release": None}

        def handle(req: ExecutionRequest, on_event: Callable[[dict], None]) -> ExecutionResult:
            if state["started"] is not None:
                state["started"].set()
            if state["release"] is not None:
                state["release"].wait(timeout=5.0)
            on_event({"type": "progress", "phase": "thinking", "message": "正在逐图核查成稿…"})
            return ExecutionResult(text=json.dumps(finished_reply, ensure_ascii=False))

        backend = FakeBackend(handle)
        chat = ChatService(self.db, backend, emit=self.emit)

        # Reject before storyboard and before any adopted page
        with self.assertRaisesRegex(ValueError, "先生成或保存分镜"):
            chat.run_work_review(wid)
        chat.save_storyboard(wid, spec)
        with self.assertRaisesRegex(ValueError, "还没有已采用的成稿页面"):
            chat.run_work_review(wid)

        chat.save_intent(wid, {"core_question": "三次握手核心机制", "must_keep": ["双向确认箭头对照"]}, expected_revision=0)
        p1_sha = page_manuscript_sha256(spec, "p1")
        png1 = _make_img("PNG", (20, 100, 200))
        png2 = _make_img("PNG", (60, 140, 220))
        c_p1_v1 = _insert_candidate(self.db, wid, "p1", png1, p1_sha, adopt=True)
        # p2 adopted from stale manuscript hash; a1 left missing (unadopted)
        c_p2 = _insert_candidate(self.db, wid, "p2", png2, "stale-manuscript-sha", adopt=True)

        self.events.clear()
        res = chat.run_work_review(wid, task_id="wr-task-1")
        self.assertEqual(len(backend.requests), 1)
        req = backend.requests[0]
        self.assertEqual(req.operation, "review")
        self.assertEqual(req.output_schema, prompts.WORK_FINISHED_REVIEW_SCHEMA)
        assert req.stage_policy is not None
        self.assertFalse(req.stage_policy.allow_image)
        self.assertFalse(req.stage_policy.allow_commands)
        # Real PNG paths passed in reading order [p1, p2]
        self.assertEqual(len(req.images), 2)
        self.assertTrue(all(p.is_file() for p in req.images))
        self.assertIn(c_p1_v1, req.images[0].name)
        self.assertIn(c_p2, req.images[1].name)
        # Prompt explicitly maps attachments, missing page a1, and stale page p2
        self.assertIn("第 1 张附图：页面 p1", req.prompt)
        self.assertIn("第 2 张附图：页面 p2", req.prompt)
        self.assertIn("页面 a1", req.prompt)
        self.assertIn("严禁假装已核查其画稿", req.prompt)
        self.assertIn("已落后于当前分镜", req.prompt)

        self.assertEqual(res["kind"], "finished")
        self.assertFalse(res["stale"])
        self.assertFalse(res["reused"])
        self.assertEqual(res["coverage"]["inspected_count"], 2)
        self.assertEqual(res["coverage"]["total_pages"], 3)
        self.assertEqual([p["page_key"] for p in res["coverage"]["missing_pages"]], ["a1"])
        self.assertEqual([p["page_key"] for p in res["coverage"]["stale_pages"]], ["p2"])
        self.assertEqual(res["editorial"]["issues"][0]["affected_pages"], ["p2"])
        self.assertIn(("review.updated", {"work_id": wid, "kind": "finished"}), self.events)
        self.assertTrue(any(ev == "chat.progress" and pl["kind"] == "work_review" for ev, pl in self.events))

        # Cache hit without changes
        r_cached = chat.run_work_review(wid)
        self.assertTrue(r_cached["reused"])
        self.assertEqual(len(backend.requests), 1)

        # Switching adopted candidate on p1 marks work_review stale!
        c_p1_v2 = _insert_candidate(self.db, wid, "p1", _make_img("PNG", (90, 180, 120)), p1_sha, adopt=True)
        self.assertNotEqual(c_p1_v1, c_p1_v2)
        g_switched = chat.get_work_review(wid)
        assert g_switched is not None
        self.assertTrue(g_switched["stale"])
        self.assertEqual(g_switched["stale_reasons"], ["已采用画稿版本已变更"])

        # Concurrent guard on run_work_review
        started, release = threading.Event(), threading.Event()
        state["started"], state["release"] = started, release
        t = threading.Thread(target=lambda: chat.run_work_review(wid, force=True))
        t.start()
        self.assertTrue(started.wait(timeout=3.0))
        with self.assertRaises(ConflictError):
            chat.run_work_review(wid)
        release.set()
        t.join(timeout=5.0)
        state["started"], state["release"] = None, None

        # Tampered or missing PNG file fails closed
        p1_row = self.db.query_one("SELECT image_path FROM candidates WHERE id = ?", (c_p1_v2,))
        assert p1_row is not None
        p1_file = self.db.safe_path(p1_row["image_path"])
        p1_file.write_bytes(b"corrupted-bytes")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            chat.run_work_review(wid)
        p1_file.unlink()
        with self.assertRaises(NotFoundError):
            chat.run_work_review(wid)

    def test_discussion_focus_modes_research_notes_and_search_metadata(self) -> None:
        work = self.library.create_work("未命名主题")
        wid = work["id"]
        spec = _sample_spec()
        seen_prompts: list[str] = []

        notes_json = json.dumps(
            {
                "title": "缓存失效关键案例",
                "notes": "- 缓存穿透：查询不存在的键直击数据库\n- 来源：Redis 官方文档",
            },
            ensure_ascii=False,
        )
        outcomes = iter([
            ExecutionResult(text="先看 2 个切入角度：1) 缓存为什么会骗人；2) 什么时候不该加缓存。你更想聊哪一个？"),
            ExecutionResult(
                text=f"已为你联网核实了 Redis 缓存失效的典型案例。\n[[RESEARCH_NOTES: {notes_json}]]\n[[TITLE: 缓存为什么会骗人]]",
                capabilities={"search"},
            ),
            ExecutionResult(text="可以用“便签贴过期”做主比喻，3 页讲清。"),
            ExecutionResult(text="普通自动讨论回复。"),
        ])

        def handler(req: ExecutionRequest, _ev: Any) -> ExecutionResult:
            seen_prompts.append(req.prompt)
            return next(outcomes)

        chat = ChatService(self.db, FakeBackend(handler), emit=self.emit)

        # Invalid focus mode rejected
        with self.assertRaisesRegex(ValueError, "讨论重点只能是"):
            chat.send_message(wid, "聊聊选题", discussion_focus="invalid")

        # Mutually exclusive with publication_context and candidate_id
        with self.assertRaisesRegex(ValueError, "不能同时指定创作讨论重点"):
            chat.send_message(
                wid,
                "聊发布",
                publication_context={"mode": "discuss"},
                discussion_focus="topic",
            )
        chat.save_storyboard(wid, spec)
        cand_id = _insert_candidate(self.db, wid, "p1", _make_img(), page_manuscript_sha256(spec, "p1"))
        with self.assertRaisesRegex(ValueError, "不能同时指定创作讨论重点"):
            chat.send_message(wid, "看图", candidate_id=cand_id, page_key="p1", discussion_focus="research")

        # Reset work without storyboard for clean topic -> research -> structure -> auto flow
        work2 = self.library.create_work("未命名主题")
        wid2 = work2["id"]

        r_topic = chat.send_message(wid2, "想画一篇缓存相关的漫画，但没定角度", discussion_focus="topic")
        self.assertEqual(r_topic["user_message"]["meta"], {"discussion_focus": "topic"})
        self.assertEqual(r_topic["assistant_message"]["meta"], {"discussion_focus": "topic"})
        self.assertEqual(r_topic["title"], "未命名主题")
        self.assertIn("本轮讨论重点：聊选题", seen_prompts[-1])

        r_res = chat.send_message(wid2, "就定角度 1，帮我查一下真实案例和出处", discussion_focus="research")
        self.assertEqual(r_res["user_message"]["meta"], {"discussion_focus": "research"})
        self.assertEqual(r_res["assistant_message"]["content"], "已为你联网核实了 Redis 缓存失效的典型案例。")
        self.assertNotIn("[[RESEARCH_NOTES:", r_res["assistant_message"]["content"])
        self.assertNotIn("[[TITLE:", r_res["assistant_message"]["content"])
        self.assertEqual(
            r_res["assistant_message"]["meta"],
            {
                "discussion_focus": "research",
                "used_search": True,
                "research_notes": {
                    "title": "缓存失效关键案例",
                    "notes": "- 缓存穿透：查询不存在的键直击数据库\n- 来源：Redis 官方文档",
                },
            },
        )
        self.assertEqual(r_res["title"], "缓存为什么会骗人")
        self.assertIn("本轮讨论重点：查资料与核实事实", seen_prompts[-1])

        r_struct = chat.send_message(wid2, "聊聊怎么用最小例子讲顺", discussion_focus="structure")
        self.assertEqual(r_struct["user_message"]["meta"], {"discussion_focus": "structure"})
        self.assertEqual(r_struct["assistant_message"]["meta"], {"discussion_focus": "structure"})
        self.assertIn("本轮讨论重点：聊表达与结构", seen_prompts[-1])

        r_auto = chat.send_message(wid2, "继续聊聊", discussion_focus="auto")
        self.assertIsNone(r_auto["user_message"]["meta"])
        self.assertIsNone(r_auto["assistant_message"]["meta"])
        self.assertIn("讨论节奏与克制原则（自动推进）", seen_prompts[-1])

        # Verify messages with discussion_focus/research_notes stay in non-page-scoped history for intent extraction
        msgs = self.db.query_all("SELECT * FROM messages WHERE work_id = ? ORDER BY id ASC", (wid2,))
        ext_prompt = prompts.intent_extract_prompt("", msgs)
        self.assertIn("已为你联网核实了 Redis 缓存失效的典型案例", ext_prompt)

    def test_message_retry_edit_truncation_image_cleanup_and_cancel_discussion(self) -> None:
        work = self.library.create_work("未命名主题")
        wid = work["id"]
        gate = threading.Event()
        started = threading.Event()
        cancel_mode: dict[str, str] = {"mode": ""}
        recorded: list[ExecutionRequest] = []

        def handler(req: ExecutionRequest, on_event: Callable[[dict], None]) -> ExecutionResult:
            recorded.append(req)
            if cancel_mode["mode"]:
                mode = cancel_mode["mode"]
                if mode == "partial":
                    on_event({"type": "delta", "text": "已经输出了一半的分析。\n[[TITLE: 不该生效"})
                started.set()
                gate.wait(timeout=5.0)
                raise InterruptedError()
            return ExecutionResult(text=f"回复#{len(recorded)}：已处理。")

        backend = FakeBackend(handler, on_cancel=lambda _tid: gate.set())
        chat = ChatService(self.db, backend, emit=self.emit)

        # Turn 1 with image A, Turn 2 with image B
        r1 = chat.send_message(wid, "第一轮：看图聊选题", images=[(_make_img(color=(10, 20, 30)), "img1.png")], discussion_focus="topic")
        r2 = chat.send_message(wid, "第二轮：再看一张图", images=[(_make_img(color=(40, 50, 60)), "img2.png")])
        m1_id = int(r1["user_message"]["id"])
        img1_id = r1["user_message"]["meta"]["images"][0]["id"]
        img2_id = r2["user_message"]["meta"]["images"][0]["id"]
        img1_path = self.db.safe_path(f"works/{wid}/chat_images/{img1_id}.png")
        img2_path = self.db.safe_path(f"works/{wid}/chat_images/{img2_id}.png")
        self.assertTrue(img1_path.is_file() and img2_path.is_file())

        # Edit turn 1 -> truncates turn 1 assistant + turn 2 (3 messages), keeps img1, cleans orphan img2, updates focus
        edited = chat.edit_message(wid, m1_id, "修改后的第一轮：帮我查资料", discussion_focus="research")
        self.assertEqual(edited["deleted_count"], 3)
        self.assertFalse(edited["stopped"])
        self.assertEqual(edited["user_message"]["content"], "修改后的第一轮：帮我查资料")
        self.assertEqual(edited["user_message"]["meta"]["discussion_focus"], "research")
        self.assertEqual(len(recorded[-1].images), 1)
        self.assertEqual(recorded[-1].images[0], img1_path)
        self.assertTrue(img1_path.is_file())
        self.assertFalse(img2_path.exists(), "Orphan chat image from truncated turn must be cleaned up")
        self.assertIn("本轮讨论重点：查资料", recorded[-1].prompt)

        # Retry triggered from assistant message id -> locates anchor user msg & keeps img1 and research focus
        a1_id = int(edited["assistant_message"]["id"])
        retried = chat.retry_message(wid, a1_id)
        self.assertEqual(retried["deleted_count"], 1)
        self.assertEqual(retried["user_message"]["id"], m1_id)
        self.assertEqual(len(recorded[-1].images), 1)
        self.assertIn("本轮讨论重点：查资料", recorded[-1].prompt)

        # Editing assistant message is rejected without touching DB
        with self.assertRaisesRegex(ValueError, "只能编辑你发出的用户消息"):
            chat.edit_message(wid, int(retried["assistant_message"]["id"]), "不应允许")

        # Publication chat record rejects both edit & retry
        with self.db.transaction():
            cur_u = self.db.execute(
                "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'user', ?, ?, ?)",
                (wid, "整理发布文案", now_iso(), json.dumps({"publication_request": True})),
            )
            pub_u_id = int(cur_u.lastrowid)
            cur_a = self.db.execute(
                "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'assistant', ?, ?, ?)",
                (wid, "已整理候选", now_iso(), json.dumps({"publication_result": {"titles": 1}})),
            )
            pub_a_id = int(cur_a.lastrowid)
        with self.assertRaisesRegex(ValueError, "整理发布文案"):
            chat.retry_message(wid, pub_u_id)
        with self.assertRaisesRegex(ValueError, "整理发布文案"):
            chat.retry_message(wid, pub_a_id)
        with self.assertRaisesRegex(ValueError, "整理发布文案"):
            chat.edit_message(wid, pub_u_id, "改写")

        # Cancel discussion while streaming partial text -> cleans trailing partial marker, stores stopped=True, rejects concurrent send
        cancel_mode["mode"] = "partial"
        gate.clear()
        started.clear()
        box: dict[str, Any] = {}

        def run_partial() -> None:
            box["res"] = chat.send_message(wid, "慢速流式回复")

        t = threading.Thread(target=run_partial)
        t.start()
        self.assertTrue(started.wait(timeout=3.0))
        with self.assertRaises(ConflictError):
            chat.send_message(wid, "并发消息应被拒")
        cancel_res = chat.cancel_discussion(wid)
        self.assertTrue(cancel_res["cancelled"])
        t.join(timeout=5.0)
        self.assertTrue(box["res"]["stopped"])
        self.assertEqual(box["res"]["assistant_message"]["content"], "已经输出了一半的分析。")
        self.assertTrue(box["res"]["assistant_message"]["meta"]["stopped"])
        self.assertEqual(self.library.get_work(wid)["title"], "未命名主题")

        # Cancel before any delta -> no blank assistant message inserted; idle cancel is idempotent
        cancel_mode["mode"] = "empty"
        gate.clear()
        started.clear()
        box.clear()
        t2 = threading.Thread(target=run_partial)
        t2.start()
        self.assertTrue(started.wait(timeout=3.0))
        self.assertTrue(chat.cancel_discussion(wid)["cancelled"])
        t2.join(timeout=5.0)
        self.assertTrue(box["res"]["stopped"])
        self.assertIsNone(box["res"]["assistant_message"])
        self.assertEqual(chat.cancel_discussion(wid), {"cancelled": False, "task_id": ""})

    def test_unified_chat_op_cancel_across_lifecycle_storyboard_restore_and_craft_rules(self) -> None:
        proj = self.library.create_project("规则测试系列")
        work = self.library.create_work("全链路取消与回滚", proj["id"])
        wid = work["id"]
        spec_v1 = _sample_spec()
        spec_v2 = {
            **spec_v1,
            "subtitle": "第二版副标题",
            "pages": [
                {**spec_v1["pages"][0], "purpose": "改写后的第1页目标"},
                spec_v1["pages"][1],
            ],
        }
        png_bytes = _make_img(color=(40, 90, 140))

        block_ev = threading.Event()
        started_ev = threading.Event()
        gate_target: dict[str, str] = {"match": ""}
        cancelled_ids: set[str] = set()

        def maybe_block(label: str, req: ExecutionRequest) -> None:
            if gate_target["match"] == label:
                started_ev.set()
                block_ev.wait(timeout=5.0)
                if req.task_id in cancelled_ids:
                    raise InterruptedError()

        def handle(req: ExecutionRequest, _on_event: Callable[[dict], None]) -> ExecutionResult:
            op = req.operation
            props = (req.output_schema or {}).get("properties") or {}
            if op == "storyboard":
                if "intent" in props:
                    maybe_block("intent", req)
                    return ExecutionResult(text=json.dumps({"intent": {"thesis": "新观点"}, "note": "ok"}, ensure_ascii=False))
                if "summary" in props:
                    maybe_block("rewrite", req)
                    return ExecutionResult(text=json.dumps({"page": spec_v2["pages"][0], "summary": "改写完成"}, ensure_ascii=False))
                maybe_block("storyboard", req)
                return ExecutionResult(text=json.dumps(spec_v1, ensure_ascii=False))
            if op == "publication":
                maybe_block("publication", req)
                return ExecutionResult(text=json.dumps({
                    "titles": [{"angle": "实操", "text": "标题"}],
                    "bodies": [{"angle": "实操", "text": "正文"}],
                    "hashtags": [{"text": "#漫画"}],
                }, ensure_ascii=False))
            if op == "review":
                if "perceived_story" in props:
                    maybe_block("narrative_blind", req)
                    return ExecutionResult(text=json.dumps({
                        "perceived_story": "故事概要", "opening_question": "问题", "question_answered": "yes",
                        "answer_evidence": "证据", "confusing_jumps": [], "missing_links": [],
                        "without_slogan_clear": "yes", "without_slogan_note": "清晰",
                        "reader_takeaway": "收获", "drop_off_pages": [],
                    }, ensure_ascii=False))
                if "narrative_coherence_summary" in props:
                    maybe_block("narrative_editorial", req)
                    return ExecutionResult(text=json.dumps({
                        "verdict": "pass", "narrative_coherence": "pass", "narrative_coherence_summary": "连贯",
                        "intent_alignment": "pass", "intent_alignment_summary": "一致",
                        "summary": "通过", "strengths": ["清晰"], "issues": [],
                    }, ensure_ascii=False))
                if "visual_consistency" in props:
                    maybe_block("work_review", req)
                    return ExecutionResult(text=json.dumps({
                        "verdict": "pass", "summary": "整篇通过", "visual_consistency": "pass",
                        "visual_consistency_summary": "一致", "text_readability": "pass",
                        "text_readability_summary": "清晰", "narrative_flow": "pass",
                        "narrative_flow_summary": "流畅", "issues": [],
                    }, ensure_ascii=False))
            raise AssertionError(f"Unexpected op: {op}")

        backend = FakeBackend(handle)
        orig_cancel = backend.cancel

        def tracked_cancel(tid: str) -> None:
            cancelled_ids.add(tid)
            orig_cancel(tid)
            block_ev.set()

        backend.cancel = tracked_cancel  # type: ignore[method-assign]
        chat = ChatService(self.db, backend, emit=self.emit)

        # Save initial storyboard rev 1, insert adopted candidate on p1, then save rev 2
        sb1 = chat.save_storyboard(wid, spec_v1)
        cid_p1 = _insert_candidate(self.db, wid, "p1", png_bytes, page_manuscript_sha256(sb1["spec"], "p1"))
        with self.db.transaction():
            self.db.execute(
                "UPDATE pages SET adopted_candidate_id = ?, adopted_at = ? WHERE work_id = ? AND page_key = 'p1'",
                (cid_p1, now_iso(), wid),
            )
        sb2 = chat.save_storyboard(wid, spec_v2)
        self.assertEqual(sb2["revision"], 2)
        self.assertEqual([h["revision"] for h in chat.get_storyboard(wid)["history"]], [2, 1])

        # Helper to run one op in background and cancel it cleanly
        def assert_cancels(label: str, expected_kind: str, fn: Callable[[], dict[str, Any]]) -> None:
            block_ev.clear()
            started_ev.clear()
            gate_target["match"] = label
            out: dict[str, Any] = {}
            th = threading.Thread(target=lambda: out.update(res=fn()))
            th.start()
            self.assertTrue(started_ev.wait(timeout=3.0), f"{label} did not start")
            ops_now = chat.active_ops(wid)
            self.assertTrue(any(o["kind"] == expected_kind for o in ops_now), ops_now)
            cancel_res = chat.cancel_operation(wid, kind=expected_kind)
            self.assertTrue(cancel_res["cancelled"], f"cancel failed for {label}")
            th.join(timeout=5.0)
            self.assertFalse(th.is_alive(), f"{label} hung on cancel")
            self.assertEqual(out["res"].get("stopped"), True)
            self.assertEqual(out["res"].get("kind"), expected_kind)
            self.assertEqual(chat.active_ops(wid), [])

        assert_cancels("storyboard", "storyboard", lambda: chat.generate_storyboard(wid, "重生成"))
        self.assertEqual(chat.get_storyboard(wid)["revision"], 2)
        assert_cancels("rewrite", "rewrite", lambda: chat.rewrite_page(wid, "p1", "再改"))
        self.assertEqual(chat.get_storyboard(wid)["revision"], 2)
        assert_cancels("intent", "intent", lambda: chat.extract_intent(wid, "提炼"))
        self.assertEqual(chat.get_intent(wid)["revision"], 0)
        assert_cancels("publication", "publication", lambda: chat.generate_publication(wid, requirements="写文案"))
        self.assertEqual(self.db.query_all("SELECT work_id FROM publications WHERE work_id = ?", (wid,)), [])
        assert_cancels("narrative_blind", "narrative_review", lambda: chat.run_narrative_review(wid, force=True))
        assert_cancels("narrative_editorial", "narrative_review", lambda: chat.run_narrative_review(wid, force=True))
        assert_cancels("work_review", "work_review", lambda: chat.run_work_review(wid, force=True))
        self.assertEqual(chat.cancel_operation(wid), {"cancelled": False, "kinds": [], "task_ids": []})

        # Restore storyboard rev 1 -> creates rev 3, keeps adopted candidate row intact
        restored = chat.restore_storyboard(wid, 1)
        self.assertEqual(restored["revision"], 3)
        self.assertEqual(restored["spec"]["subtitle"], spec_v1["subtitle"])
        adopted_rows = self.db.query_all("SELECT adopted_candidate_id FROM pages WHERE work_id = ? AND page_key = 'p1'", (wid,))
        self.assertEqual(adopted_rows[0]["adopted_candidate_id"], cid_p1)

        # Craft rules: add global, dedup + re-enable, add project, reset built-ins preserving custom
        g1 = self.library.add_craft_rule("global", "避免超宽屏幕", "显示器保持 16:9 正常比例。", scope="storyboard_draw", source="distilled")
        self.assertTrue(g1["added"])
        self.assertFalse(g1["duplicate"])
        g_dup = self.library.add_craft_rule("global", "避免超宽屏幕", "显示器保持 16:9 正常比例。", scope="storyboard_draw", source="distilled")
        self.assertFalse(g_dup["added"])
        self.assertTrue(g_dup["duplicate"])
        s_now = self.library.get_settings()
        disabled_list = [{**r, "enabled": False} if r["id"] == g1["rule"]["id"] else r for r in s_now["craft_rules"]]
        s_upd = self.library.update_settings({"revision": s_now["revision"], "craft_rules": disabled_list})
        g_re = self.library.add_craft_rule("global", "避免超宽屏幕", "显示器保持 16:9 正常比例。", scope="storyboard_draw", source="distilled")
        self.assertTrue(g_re["duplicate"])
        self.assertTrue(g_re["rule"]["enabled"])
        s_now = self.library.get_settings()
        s_reset = self.library.update_settings({"revision": s_now["revision"], "reset_craft_rules": True})
        reset_ids = {r["id"] for r in s_reset["craft_rules"]}
        self.assertTrue({"builtin_panel_density_aspect", "builtin_desk_ergonomics_ots", "builtin_static_pose_gesture"} <= reset_ids)
        self.assertIn(g1["rule"]["id"], reset_ids)
        self.assertGreater(s_reset["revision"], s_upd["revision"])

        p_add = self.library.add_craft_rule("project", "猫咪配色", "白袜保持橘白条纹。", scope="review", project_id=proj["id"], source="distilled")
        self.assertTrue(p_add["added"])
        self.assertEqual(len(self.library.get_project(proj["id"])["settings"]["craft_rules"]), 1)


class TestImportDAG(unittest.TestCase):
    def _imports_of(self, rel_path: str) -> tuple[set[str], set[str]]:
        tree = ast.parse((PKG_ROOT / "comic_workbench" / rel_path).read_text(encoding="utf-8"))
        external: set[str] = set()
        internal: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                external.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    if node.module:
                        internal.add(node.module.split(".")[0])
                    else:
                        internal.update(alias.name for alias in node.names)
                elif node.module:
                    top = node.module.split(".")[0]
                    (internal if top == "comic_workbench" else external).add(
                        node.module.split(".")[1] if top == "comic_workbench" and "." in node.module else top
                    )
        return external, internal

    def test_strict_service_import_boundaries(self) -> None:
        lib_ext, lib_int = self._imports_of("library.py")
        self.assertEqual(lib_int, {"db", "models"})
        self.assertLessEqual(lib_ext - set(sys.stdlib_module_names), {"PIL"})

        chat_ext, chat_int = self._imports_of("chat.py")
        self.assertEqual(chat_int, {"backend", "db", "models", "prompts"})
        self.assertEqual(chat_ext - set(sys.stdlib_module_names), set())

        exp_ext, exp_int = self._imports_of("export.py")
        self.assertEqual(exp_int, {"db", "models"})
        self.assertEqual(exp_ext - set(sys.stdlib_module_names), set())


if __name__ == "__main__":
    unittest.main()
