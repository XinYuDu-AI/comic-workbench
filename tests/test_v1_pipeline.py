"""Comprehensive tests for ProductionPipeline (pipeline.py) and WorkbenchApp (app.py)."""

from __future__ import annotations

import ast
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

from comic_workbench.app import WorkbenchApp
from comic_workbench.backend import (
    ExecutionBackend,
    ExecutionError,
    ExecutionRequest,
    ExecutionResult,
)
from comic_workbench.db import (
    ConflictError,
    NotFoundError,
    atomic_write_bytes,
    new_id,
    now_iso,
)
from comic_workbench.models import (
    extract_page_text_requirements,
    page_manuscript_sha256,
    sha256_bytes,
)
from comic_workbench.pipeline import AUTO_REPAIR_BUDGET


def _png_bytes(color: tuple[int, int, int] = (40, 120, 220), size: tuple[int, int] = (24, 24)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _sample_spec(p1_dialogue: str = "握手从 SYN 开始。") -> dict[str, Any]:
    return {
        "title": "TCP 三次握手",
        "subtitle": "为什么不是两次",
        "footer": "@知识漫画",
        "core_question": "为什么建立可靠连接需要三次握手？",
        "art_direction": "清爽线条技术漫画",
        "characters": [{"name": "小图", "appearance": "蓝色连帽衫"}],
        "pages": [
            {
                "page_key": "p1",
                "role": "main",
                "subtitle": "第一次握手",
                "page_label": "",
                "purpose": "引出 SYN",
                "panels": [{
                    "scene": "工程师点击连接",
                    "shot_focus": "终端",
                    "dialogue": [{"speaker": "小图", "text": p1_dialogue}],
                    "screen_text": "SYN seq=100",
                    "interface_label": "TCP 客户端",
                    "diagram": {"rows": [{"items": ["Client", "SYN", "Server"]}]},
                }],
            },
            {
                "page_key": "p2",
                "role": "main",
                "subtitle": "二次确认",
                "page_label": "",
                "purpose": "展示 SYN-ACK",
                "panels": [{
                    "scene": "服务器返回确认包",
                    "shot_focus": "数据包箭头",
                    "dialogue": [{"speaker": "小图", "text": "收到 SYN-ACK 了。"}],
                    "screen_text": "SYN-ACK ack=101",
                    "interface_label": "服务端",
                    "diagram": {},
                }],
            },
        ],
    }


def _blind_blocks_from_spec(
    spec: dict[str, Any], page_key: str, *, typo_on_id: str = "", typo_text: str = ""
) -> str:
    reqs = extract_page_text_requirements(spec, page_key)
    blocks = []
    for order, item in enumerate(reqs, 1):
        txt = typo_text if (typo_on_id and item["id"] == typo_on_id) else item["text"]
        blocks.append({
            "id": f"b{order}",
            "text": txt,
            "order": order,
            "readable": "readable",
            "speaker": item.get("speaker", ""),
            "object_id": f"obj{order}",
            "panel": int(item.get("panel", 0)),
            "region": item.get("role") or "unknown",
        })
    return json.dumps({"blocks": blocks}, ensure_ascii=False)


def _review_json(
    *,
    pass_all: bool = True,
    issues: list[dict[str, str]] | None = None,
    previous_issues: list[dict[str, str]] | None = None,
) -> str:
    change_reqs = {i["requirement"] for i in (issues or [])}
    checks = [
        {
            "requirement": req,
            "status": "change" if req in change_reqs else "pass",
            "evidence": f"{req} 存在需修改项" if req in change_reqs else f"{req} 符合分镜",
        }
        for req in ("copy", "meaning", "reference", "composition", "intent")
    ]
    return json.dumps({
        "summary": "复核通过" if pass_all and not issues else "发现需要修订的问题",
        "checks": checks,
        "issues": issues or [],
        "previous_issues": previous_issues or [],
    }, ensure_ascii=False)


class ScriptedBackend:
    """Thread-safe synthetic ExecutionBackend for deterministic & async pipeline testing."""

    def __init__(self, handler: Callable[[ExecutionRequest, Callable[[dict[str, Any]], None]], ExecutionResult]) -> None:
        self._handler = handler
        self.requests: list[ExecutionRequest] = []
        self.cancelled_tasks: list[str] = []
        self.responses: list[tuple[str, str, dict[str, Any]]] = []
        self._lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._reply_events: dict[str, tuple[threading.Event, dict[str, Any]]] = {}

    def probe(self) -> dict[str, Any]:
        return {"ready": True, "runtime": "synthetic", "cli_version": "test", "auth_mode": "chatgpt", "category": "ready", "message": "ok", "models": []}

    def start(self, request: ExecutionRequest, on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
        with self._lock:
            self.requests.append(request)
            self._cancel_events[request.task_id] = threading.Event()
        return self._handler(request, on_event)

    def cancel_event(self, task_id: str) -> threading.Event:
        with self._lock:
            return self._cancel_events.setdefault(task_id, threading.Event())

    def wait_reply(self, request_id: str, timeout: float = 5.0) -> dict[str, Any]:
        with self._lock:
            ev, box = self._reply_events.setdefault(request_id, (threading.Event(), {}))
        if not ev.wait(timeout=timeout):
            raise TimeoutError(f"Timed out waiting for reply to {request_id}")
        return box

    def respond(self, task_id: str, request_id: str, answer: dict[str, Any]) -> None:
        with self._lock:
            self.responses.append((task_id, request_id, answer))
            ev, box = self._reply_events.setdefault(request_id, (threading.Event(), {}))
            box.update(answer)
            ev.set()

    def cancel(self, task_id: str) -> None:
        with self._lock:
            self.cancelled_tasks.append(task_id)
            ev = self._cancel_events.setdefault(task_id, threading.Event())
            ev.set()


class TestV1PipelineAndApp(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="cw_v1_pipe_")
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_end_to_end_workflow_through_app(self) -> None:
        spec_v1 = _sample_spec("握手从 SYN 开始。")
        spec_v2 = _sample_spec("握手从 SYN 正式开始。")
        img_counter = {"n": 0}
        img_bytes_by_path: dict[str, bytes] = {}
        blind_prompts: list[str] = []

        def handler(req: ExecutionRequest, on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "discussion":
                on_event({"type": "delta", "text": "我们可以用终端对话讲清三次握手。"})
                return ExecutionResult(text="我们可以用终端对话讲清三次握手。\n[[TITLE: TCP 握手漫谈]]")
            if req.operation == "storyboard":
                return ExecutionResult(text=json.dumps(spec_v1, ensure_ascii=False))
            if req.operation == "image":
                assert req.stage_policy is not None and req.stage_policy.allow_image is True
                img_counter["n"] += 1
                n = img_counter["n"]
                data = _png_bytes((n * 30 % 255, 100, 180))
                out = req.work_dir / f"gen_{n}.png"
                out.write_bytes(data)
                img_bytes_by_path[str(out)] = data
                on_event({"type": "progress", "phase": "image", "message": f"正在生成第 {n} 张"})
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                assert req.stage_policy is not None and req.stage_policy.allow_image is False
                blind_prompts.append(req.prompt + "\n" + req.instructions)
                # Image 1 (p1 initial) has a typo; image 2 (p2) passes; image 3 (p1 revised) passes!
                n = img_counter["n"]
                if n == 1:
                    return ExecutionResult(text=_blind_blocks_from_spec(spec_v2, "p1", typo_on_id="p1_d1", typo_text="握手从 SYM 正式开始。"))
                if n == 2:
                    return ExecutionResult(text=_blind_blocks_from_spec(spec_v2, "p2"))
                return ExecutionResult(text=_blind_blocks_from_spec(spec_v2, "p1"))
            if req.operation == "publication":
                return ExecutionResult(text=json.dumps({
                    "titles": [{"text": "3 分钟看懂 TCP 三次握手"}, {"text": "为什么不是两次握手？"}],
                    "bodies": [{"angle": "场景切入", "text": "用生活对话讲透网络握手。"}],
                    "hashtags": [{"text": "#计算机网络 #知识漫画"}],
                }, ensure_ascii=False))
            raise AssertionError(f"Unexpected op: {req.operation}")

        backend = ScriptedBackend(handler)
        assert isinstance(backend, ExecutionBackend)
        events: list[tuple[str, dict[str, Any]]] = []
        app = WorkbenchApp(self.root / "data", backend=backend)
        app.set_emitter(lambda ev, pl: events.append((ev, pl)))
        try:
            proj = app.library.create_project("网络基础", "通俗图解", {"characters": "小图"})
            ref = app.library.add_reference_image("project", proj["id"], _png_bytes((10, 200, 30)), "小图设定", "appearance")
            work = app.library.create_work(project_id=proj["id"])
            chat_res = app.chat.send_message(work["id"], "帮我讲 TCP 三次握手")
            self.assertEqual(chat_res["title"], "TCP 握手漫谈")
            self.assertTrue(any(ev == "chat.delta" for ev, _ in events))

            sb1 = app.chat.generate_storyboard(work["id"])
            self.assertEqual(sb1["revision"], 1)
            sb2 = app.chat.save_storyboard(work["id"], spec_v2)
            self.assertEqual(sb2["revision"], 2)

            # Start draw: p1 has typo -> NOT adopted; p2 passes -> auto-adopted!
            job = app.pipeline.start_draw(work["id"], request_id="draw-1", sync=True)
            self.assertEqual(job["status"], "completed")
            # Verify blind read prompt contained ZERO manuscript copy!
            for bp in blind_prompts:
                self.assertNotIn("TCP 三次握手", bp)
                self.assertNotIn("SYN 正式开始", bp)

            detail = app.get_work_detail(work["id"])
            self.assertEqual(detail["project"]["id"], proj["id"])
            self.assertEqual(len(detail["pages"]), 2)
            p1, p2 = detail["pages"][0], detail["pages"][1]
            self.assertEqual(p1["display_mark"], "1/2")
            self.assertEqual(p2["display_mark"], "2/2")
            self.assertIsNone(p1["adopted_candidate_id"])  # Typo prevented auto-adopt!
            self.assertIsNotNone(p2["adopted_candidate_id"])  # Passed and auto-adopted!
            self.assertEqual(p1["image_attempts"], 1)
            self.assertFalse(p1["has_uncertain"])

            bad_cand = p1["candidates"][0]
            self.assertEqual(bad_cand["text_check"]["decision"], "differ")
            issue_id = bad_cand["text_check"]["issues"][0]["id"]

            # Reject revise without issues or note
            with self.assertRaises(ValueError):
                app.pipeline.revise_page(work["id"], "p1", bad_cand["id"], selected_issue_ids=[], note="", sync=True)

            # Targeted revise with selected issue ID -> new candidate passes, left un-adopted!
            rev_job = app.pipeline.revise_page(work["id"], "p1", bad_cand["id"], selected_issue_ids=[issue_id], note="字迹更清晰", sync=True)
            self.assertEqual(rev_job["status"], "completed")
            # Verify revise attached [candidate_image, *frozen_refs]
            rev_img_req = [r for r in backend.requests if r.operation == "image"][-1]
            self.assertEqual(len(rev_img_req.images), 2)
            self.assertIn("00_source_", rev_img_req.images[0].name)
            self.assertIn(ref["id"], rev_img_req.images[1].name)

            detail2 = app.get_work_detail(work["id"])
            p1_after = detail2["pages"][0]
            self.assertEqual(len(p1_after["candidates"]), 2)
            self.assertIsNone(p1_after["adopted_candidate_id"])  # Revise never auto-adopts!
            good_cand = p1_after["candidates"][0]  # newest-first
            self.assertNotEqual(good_cand["id"], bad_cand["id"])
            self.assertEqual(good_cand["text_check"]["decision"], "pass")

            # Read candidate image bytes
            raw_cand, mime, fname = app.pipeline.read_candidate_image(work["id"], good_cand["id"])
            self.assertEqual(mime, "image/png")
            self.assertTrue(fname.startswith("p1-"))
            self.assertEqual(sha256_bytes(raw_cand), good_cand["image_sha256"])

            # Adopt new p1 candidate
            app.pipeline.adopt_candidate(work["id"], "p1", good_cand["id"])
            self.assertTrue(any(ev == "page.adopted" for ev, _ in events))

            # Generate & select publication copy, then export ZIP
            pub = app.chat.generate_publication(work["id"])
            app.chat.select_publication(work["id"], {
                "title_id": pub["titles"][0]["id"],
                "body_id": pub["bodies"][0]["id"],
                "hashtag_id": pub["hashtags"][0]["id"],
            })
            fp = app.get_work_detail(work["id"])["export_fingerprint"]
            zip_bytes, zip_name = app.export.export_zip(work["id"], expected_fingerprint=fp)
            self.assertTrue(zip_name.endswith("-comic.zip"))
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                names = set(zf.namelist())
                self.assertTrue({"pages/01_p1.png", "pages/02_p2.png", "report.json", "publication.md", "storyboard.md"} <= names)
                self.assertEqual(zf.read("pages/01_p1.png"), raw_cand)
                report = json.loads(zf.read("report.json").decode("utf-8"))
                self.assertEqual(len(report["pages"]), 2)
                self.assertEqual(report["pages"][0]["candidate_id"], good_cand["id"])
                self.assertIn("3 分钟看懂 TCP 三次握手", zf.read("publication.md").decode("utf-8"))
                self.assertIn("握手从 SYN 正式开始", zf.read("storyboard.md").decode("utf-8"))
        finally:
            app.close()

    def test_async_nonblocking_concurrency_idempotency_and_conflict(self) -> None:
        spec_a = _sample_spec("作品A文案")
        spec_b = _sample_spec("作品B文案")
        entered = threading.Event()
        release = threading.Event()

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                entered.set()
                release.wait(timeout=5.0)
                out = req.work_dir / "a.png"
                out.write_bytes(_png_bytes((10, 20, 30)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec_a, "p1"))
            raise AssertionError(req.operation)

        backend = ScriptedBackend(handler)
        app = WorkbenchApp(self.root / "data", backend=backend)
        try:
            proj = app.library.create_project("并发项目")
            ref = app.library.add_reference_image("project", proj["id"], _png_bytes((200, 10, 10)), "参考A", "style")
            wa = app.library.create_work("作品A", project_id=proj["id"])
            app.chat.save_storyboard(wa["id"], spec_a)

            job = app.pipeline.start_draw(wa["id"], page_keys=["p1"], request_id="req-async-1", sync=False)
            self.assertTrue(entered.wait(timeout=3.0))
            self.assertTrue(app.pipeline.is_busy())

            # Shutdown guard rejects while busy
            with self.assertRaises(ConflictError):
                app.check_shutdown()

            # Duplicate request_id while running returns same job without ConflictError!
            same_job = app.pipeline.start_draw(wa["id"], page_keys=["p1"], request_id="req-async-1", sync=False)
            self.assertEqual(same_job["id"], job["id"])

            # Second concurrent draw raises ConflictError
            with self.assertRaises(ConflictError):
                app.pipeline.start_draw(wa["id"], page_keys=["p2"], request_id="req-other", sync=False)

            # Non-blocking: create & edit Work B, edit project settings, AND delete ref while Work A draws!
            wb = app.library.create_work("作品B", project_id=proj["id"])
            app.chat.save_storyboard(wb["id"], spec_b)
            app.library.update_project(proj["id"], settings={"palette": "新配色"})
            app.library.delete_reference_image(ref["id"])
            self.assertIsNotNone(app.get_work_detail(wa["id"])["active_job"])
            self.assertIsNone(app.get_work_detail(wb["id"])["active_job"])

            release.set()
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
            self.assertFalse(app.pipeline.is_busy())
            app.check_shutdown()  # Allowed once idle!

            final_job = app.pipeline.get_job(job["id"])
            self.assertEqual(final_job["status"], "completed")
            # Duplicate request_id after completion STILL returns same job without re-drawing!
            dup_after = app.pipeline.start_draw(wa["id"], page_keys=["p1"], request_id="req-async-1", sync=True)
            self.assertEqual(dup_after["id"], job["id"])
            self.assertEqual(sum(1 for r in backend.requests if r.operation == "image"), 1)
        finally:
            release.set()
            app.close()

    def test_uncertain_call_protection_and_explicit_redraw(self) -> None:
        spec = _sample_spec()
        fail_first = {"flag": True}

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                if fail_first["flag"]:
                    fail_first["flag"] = False
                    raise ExecutionError("绘图中断，结果尚未确认。", "image", uncertain=True, image_attempts=1, image_pending=True)
                out = req.work_dir / "ok.png"
                out.write_bytes(_png_bytes((80, 90, 100)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, "p1"))
            raise AssertionError(req.operation)

        backend = ScriptedBackend(handler)
        events: list[tuple[str, dict[str, Any]]] = []
        app = WorkbenchApp(self.root / "data", backend=backend, emit=lambda e, p: events.append((e, p)))
        try:
            work = app.library.create_work("不确定调用保护")
            app.library.add_reference_image("work", work["id"], _png_bytes((5, 5, 5)), "参考图", "appearance")
            app.chat.save_storyboard(work["id"], spec)

            j1 = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            self.assertEqual(j1["status"], "failed")
            stats = app.pipeline.page_call_stats(work["id"])
            self.assertTrue(stats["p1"]["has_uncertain"])
            self.assertEqual(stats["p1"]["image_attempts"], 1)

            # Subsequent start_draw skips p1 without calling backend image gen!
            img_calls_before = sum(1 for r in backend.requests if r.operation == "image")
            j2 = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            self.assertEqual(j2["status"], "completed")
            self.assertIn("未确认", j2["error"])
            self.assertEqual(sum(1 for r in backend.requests if r.operation == "image"), img_calls_before)
            self.assertTrue(any(e == "job.progress" and p.get("phase") == "skipped_uncertain" for e, p in events))

            # Explicit redraw_page DOES proceed and attaches only frozen references (1 ref, no old candidate)
            j3 = app.pipeline.redraw_page(work["id"], "p1", sync=True)
            self.assertEqual(j3["status"], "completed")
            self.assertEqual(sum(1 for r in backend.requests if r.operation == "image"), img_calls_before + 1)
            last_img = [r for r in backend.requests if r.operation == "image"][-1]
            self.assertEqual(len(last_img.images), 1)
            self.assertEqual(len(app.get_work_detail(work["id"])["pages"][0]["candidates"]), 1)
        finally:
            app.close()

    def test_check_candidate_policy_reuse_and_invalidation_after_edit(self) -> None:
        spec_v1 = _sample_spec("初始文案")
        spec_v2 = _sample_spec("修改后文案")
        text_reads = {"n": 0}
        reviews = {"n": 0}

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                out = req.work_dir / "p1.png"
                out.write_bytes(_png_bytes((20, 40, 60)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                assert req.stage_policy is not None and req.stage_policy.allow_image is False
                text_reads["n"] += 1
                return ExecutionResult(text=_blind_blocks_from_spec(spec_v1, "p1"))
            if req.operation == "review":
                assert req.stage_policy is not None and req.stage_policy.allow_image is False
                reviews["n"] += 1
                return ExecutionResult(text=_review_json(pass_all=True))
            raise AssertionError(req.operation)

        backend = ScriptedBackend(handler)
        app = WorkbenchApp(self.root / "data", backend=backend)
        try:
            work = app.library.create_work("复核复用")
            app.chat.save_storyboard(work["id"], spec_v1)
            app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            cand_id = app.get_work_detail(work["id"])["pages"][0]["candidates"][0]["id"]
            self.assertEqual(text_reads["n"], 1)

            # Re-checking unchanged storyboard reuses cached blind read!
            app.pipeline.check_candidate(work["id"], cand_id, deep_review=False, sync=True)
            self.assertEqual(text_reads["n"], 1)

            # Deep review still reuses text_read, runs 5D review with allow_image=False
            app.pipeline.check_candidate(work["id"], cand_id, deep_review=True, sync=True)
            self.assertEqual(text_reads["n"], 1)
            self.assertEqual(reviews["n"], 1)

            # Editing storyboard invalidates binding -> check_candidate MUST re-run text_read!
            app.chat.save_storyboard(work["id"], spec_v2)
            self.assertTrue(app.get_work_detail(work["id"])["pages"][0]["stale"])
            app.pipeline.check_candidate(work["id"], cand_id, deep_review=False, sync=True)
            self.assertEqual(text_reads["n"], 2)
            updated_cand = app.get_work_detail(work["id"])["pages"][0]["candidates"][0]
            self.assertEqual(updated_cand["text_check"]["decision"], "differ")
            # Verify check_candidate NEVER triggered image generation
            self.assertEqual(sum(1 for r in backend.requests if r.operation == "image"), 1)
        finally:
            app.close()

    def test_visual_review_and_bounded_auto_repair_budget_across_restart(self) -> None:
        spec = _sample_spec("严格文案")
        img_n = {"n": 0}
        review_prompts: list[str] = []

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                img_n["n"] += 1
                out = req.work_dir / f"auto_{img_n['n']}.png"
                out.write_bytes(_png_bytes((img_n["n"] * 40 % 255, 60, 120)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                # Always report typo so we verify budget strictly caps auto-repair at 1 (total 2)!
                return ExecutionResult(text=_blind_blocks_from_spec(spec, "p1", typo_on_id="p1_d1", typo_text="严格错字"))
            if req.operation == "review":
                review_prompts.append(req.prompt)
                if len(review_prompts) == 1:
                    return ExecutionResult(text=_review_json(pass_all=False, issues=[{
                        "id": "rev-1", "requirement": "composition", "location": "第1格",
                        "observed": "气泡遮挡手势", "expected": "气泡在上方", "instruction": "上移气泡",
                    }]))
                # Second review after auto-repair checks previous issues
                return ExecutionResult(text=_review_json(pass_all=False, issues=[{
                    "id": "rev-1", "requirement": "composition", "location": "第1格",
                    "observed": "气泡遮挡手势", "expected": "气泡在上方", "instruction": "上移气泡",
                }], previous_issues=[
                    {"id": "text-difference-p1_d1", "status": "remaining", "evidence": "仍有错字"},
                    {"id": "rev-1", "status": "remaining", "evidence": "气泡仍在原位"},
                ]))
            raise AssertionError(req.operation)

        backend = ScriptedBackend(handler)
        app = WorkbenchApp(self.root / "data", backend=backend)
        try:
            app.library.update_settings({"enable_visual_review": True, "enable_auto_repair": True})
            work = app.library.create_work("自动修复上限")
            app.chat.save_storyboard(work["id"], spec)

            j1 = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            self.assertEqual(j1["status"], "completed")
            # 1 initial draw + 1 bounded auto-repair = 2 total attempts!
            self.assertEqual(img_n["n"], AUTO_REPAIR_BUDGET)
            self.assertEqual(len(review_prompts), 2)
            self.assertIn("rev-1", review_prompts[1])
            p1 = app.get_work_detail(work["id"])["pages"][0]
            self.assertEqual(len(p1["candidates"]), 2)
            self.assertIsNone(p1["adopted_candidate_id"])
            wid = work["id"]
        finally:
            app.close()

        # Simulate restart and re-trigger start_draw for SAME manuscript_sha256:
        # Initial draw runs (attempt #3), but auto-repair MUST NOT run because budget (2) is exhausted!
        app2 = WorkbenchApp(self.root / "data", backend=backend)
        try:
            j2 = app2.pipeline.start_draw(wid, page_keys=["p1"], sync=True)
            self.assertEqual(j2["status"], "completed")
            self.assertEqual(img_n["n"], 3)  # Only 1 draw, ZERO auto-repair!
        finally:
            app2.close()

    def test_restart_recovery_preserves_saved_candidates(self) -> None:
        spec = _sample_spec()
        backend = ScriptedBackend(lambda _r, _e: ExecutionResult())
        app1 = WorkbenchApp(self.root / "data", backend=backend)
        try:
            work = app1.library.create_work("崩溃恢复")
            app1.chat.save_storyboard(work["id"], spec)
            wid, jid, cid = work["id"], new_id(), new_id()
            raw = _png_bytes((99, 88, 77))
            rel = f"works/{wid}/candidates/{cid}.png"
            atomic_write_bytes(app1.db.safe_path(rel), raw)
            ts = now_iso()
            with app1.db.transaction():
                app1.db.execute("INSERT INTO jobs(id, work_id, kind, status, request_id, snapshot_json, error, created_at, updated_at) VALUES(?,?, 'draw', 'running', '', '{}', '', ?, ?)", (jid, wid, ts, ts))
                app1.db.execute("INSERT INTO calls(id, job_id, work_id, page_key, stage, status, image_attempts, uncertain, fingerprint, error, created_at) VALUES(?,?,?, 'p1', 'image', 'pending', 0, 0, ?, '', ?)", (new_id(), jid, wid, page_manuscript_sha256(spec, "p1"), ts))
                app1.db.execute("INSERT INTO calls(id, job_id, work_id, page_key, stage, status, image_attempts, uncertain, fingerprint, error, created_at) VALUES(?,?,?, 'p1', 'text_read', 'pending', 0, 0, '', '', ?)", (new_id(), jid, wid, ts))
                app1.db.execute("INSERT INTO candidates(id, work_id, page_key, job_id, storyboard_rev, manuscript_sha256, prompt_sha256, image_path, image_sha256, status, created_at) VALUES(?,?,?,?,1,?,'',?,?,'ready',?)", (cid, wid, "p1", jid, page_manuscript_sha256(spec, "p1"), rel, sha256_bytes(raw), ts))
        finally:
            app1.close()

        app2 = WorkbenchApp(self.root / "data", backend=backend)
        try:
            recovered_job = app2.pipeline.get_job(jid)
            self.assertEqual(recovered_job["status"], "interrupted")
            calls = {c["stage"]: c for c in app2.db.query_all("SELECT * FROM calls WHERE job_id=?", (jid,))}
            self.assertEqual(calls["image"]["status"], "uncertain")
            self.assertEqual(calls["image"]["uncertain"], 1)
            self.assertIsNotNone(calls["image"]["finished_at"])
            self.assertEqual(calls["text_read"]["status"], "failed")
            self.assertEqual(calls["text_read"]["uncertain"], 0)
            self.assertIsNotNone(calls["text_read"]["finished_at"])
            # Already-saved candidate is preserved and readable!
            data, _, _ = app2.pipeline.read_candidate_image(wid, cid)
            self.assertEqual(data, raw)
        finally:
            app2.close()

    def test_interaction_approval_and_cancellation_preserves_artifacts(self) -> None:
        spec = _sample_spec()
        asked = threading.Event()
        page2_started = threading.Event()
        calls_seen = {"img": 0}

        def handler(req: ExecutionRequest, on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                calls_seen["img"] += 1
                if calls_seen["img"] == 1:
                    on_event({
                        "type": "approval_required",
                        "request_id": "ap-1",
                        "interaction": {"kind": "approval", "title": "确认权限", "message": "允许吗？", "detail": "image"},
                    })
                    asked.set()
                    reply = backend.wait_reply("ap-1", timeout=5.0)
                    assert reply.get("decision") == "accept"
                    out = req.work_dir / "p1_ok.png"
                    out.write_bytes(_png_bytes((11, 22, 33)))
                    return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
                # Page 2: emit artifact BEFORE cancellation!
                out2 = req.work_dir / "p2_partial.png"
                out2.write_bytes(_png_bytes((44, 55, 66)))
                on_event({"type": "artifact", "path": str(out2), "capability": "image"})
                page2_started.set()
                backend.cancel_event(req.task_id).wait(timeout=5.0)
                raise InterruptedError()
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, "p1"))
            raise AssertionError(req.operation)

        backend = ScriptedBackend(handler)
        app = WorkbenchApp(self.root / "data", backend=backend)
        try:
            work = app.library.create_work("交互与取消")
            app.chat.save_storyboard(work["id"], spec)
            job = app.pipeline.start_draw(work["id"], sync=False)
            self.assertTrue(asked.wait(timeout=3.0))

            detail = app.get_work_detail(work["id"])
            self.assertEqual(len(detail["pending_interactions"]), 1)
            self.assertEqual(detail["pending_interactions"][0]["request_id"], "ap-1")

            # Invalid answer fails validation
            with self.assertRaises(ValueError):
                app.pipeline.respond_interaction(job["id"], "ap-1", {"decision": "maybe"})
            # Unknown request_id raises NotFoundError
            with self.assertRaises(NotFoundError):
                app.pipeline.respond_interaction(job["id"], "missing", {"decision": "accept"})

            # Valid approval unblocks page 1
            res = app.pipeline.respond_interaction(job["id"], "ap-1", {"decision": "accept"})
            self.assertEqual(res["status"], "submitted")
            self.assertTrue(page2_started.wait(timeout=3.0))

            # Cancel while page 2 is running (after artifact emitted)
            cancelled = app.pipeline.cancel_job(job["id"])
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
            self.assertEqual(app.pipeline.get_job(job["id"])["status"], "cancelled")
            self.assertTrue(len(backend.cancelled_tasks) >= 1)

            # Both page 1 candidate AND salvaged page 2 artifact were preserved!
            final_detail = app.get_work_detail(work["id"])
            self.assertEqual(len(final_detail["pages"][0]["candidates"]), 1)
            self.assertEqual(len(final_detail["pages"][1]["candidates"]), 1)
        finally:
            app.close()

    def test_default_backend_connection_status_syncs_codex_path(self) -> None:
        app = WorkbenchApp(self.root / "data")
        try:
            app.library.update_settings({"codex_path": str(self.root / "nonexistent-codex")})
            status = app.connection_status()
            self.assertFalse(status["ready"])
            self.assertEqual(status["category"], "missing")
        finally:
            app.close()

    def test_validation_fail_closed_adopt_and_existing_adoption_preserved(self) -> None:
        spec_v1 = _sample_spec("版本一")
        spec_v2 = _sample_spec("版本二")
        cur_spec = {"s": spec_v1}
        n_img = {"n": 0}

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                n_img["n"] += 1
                out = req.work_dir / f"v_{n_img['n']}.png"
                out.write_bytes(_png_bytes((n_img["n"] * 50 % 255, 70, 90)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                pk = "p1" if n_img["n"] in (1, 3) else "p2"
                return ExecutionResult(text=_blind_blocks_from_spec(cur_spec["s"], pk))
            raise AssertionError(req.operation)

        app = WorkbenchApp(self.root / "data", backend=ScriptedBackend(handler))
        try:
            # Missing / trashed work and missing storyboard validations
            with self.assertRaises(NotFoundError):
                app.pipeline.start_draw("missing-work", sync=True)
            work = app.library.create_work("校验测试")
            with self.assertRaises(ValueError):
                app.pipeline.start_draw(work["id"], sync=True)

            app.chat.save_storyboard(work["id"], spec_v1)
            for bad_keys in ([], ["p1", "p1"], ["no_such_page"]):
                with self.assertRaises(ValueError):
                    app.pipeline.start_draw(work["id"], page_keys=bad_keys, sync=True)

            # Draw all pages -> both pass & auto-adopt
            app.pipeline.start_draw(work["id"], sync=True)
            # Re-drawing with page_keys=None when all pages are already up-to-date raises ValueError
            with self.assertRaises(ValueError):
                app.pipeline.start_draw(work["id"], sync=True)

            detail1 = app.get_work_detail(work["id"])
            old_p1_cand_id = detail1["pages"][0]["adopted_candidate_id"]
            self.assertIsNotNone(old_p1_cand_id)

            # Edit p1 storyboard -> p1 becomes stale; start_draw draws ONLY p1 and MUST NOT overwrite existing adoption!
            cur_spec["s"] = spec_v2
            app.chat.save_storyboard(work["id"], spec_v2)
            j_stale = app.pipeline.start_draw(work["id"], sync=True)
            self.assertEqual(j_stale["snapshot"]["page_keys"], ["p1"])
            detail2 = app.get_work_detail(work["id"])
            self.assertEqual(detail2["pages"][0]["adopted_candidate_id"], old_p1_cand_id)
            new_p1_cand = detail2["pages"][0]["candidates"][0]
            self.assertNotEqual(new_p1_cand["id"], old_p1_cand_id)

            # Wrong page_key on adopt_candidate -> NotFoundError
            with self.assertRaises(NotFoundError):
                app.pipeline.adopt_candidate(work["id"], "p2", new_p1_cand["id"])

            # Tampered candidate image file -> fail-closed ValueError, adoption unchanged!
            tamper_path = app.db.safe_path(new_p1_cand["image_path"])
            orig_bytes = tamper_path.read_bytes()
            tamper_path.write_bytes(b"corrupted")
            with self.assertRaises(ValueError):
                app.pipeline.adopt_candidate(work["id"], "p1", new_p1_cand["id"])
            self.assertEqual(app.get_work_detail(work["id"])["pages"][0]["adopted_candidate_id"], old_p1_cand_id)

            # Restore bytes -> adopt succeeds without modifying stored text_check/review
            tamper_path.write_bytes(orig_bytes)
            before_tc = new_p1_cand["text_check"]
            adopted = app.pipeline.adopt_candidate(work["id"], "p1", new_p1_cand["id"])
            self.assertEqual(adopted["candidate"]["text_check"], before_tc)
            self.assertIsNone(adopted["candidate"]["review"])

            # Trashed work rejects start_draw & read_candidate_image
            app.library.delete_work(work["id"])
            with self.assertRaises(NotFoundError):
                app.pipeline.start_draw(work["id"], sync=True)
            with self.assertRaises(NotFoundError):
                app.pipeline.read_candidate_image(work["id"], new_p1_cand["id"])
        finally:
            app.close()

    def test_question_interaction_submission(self) -> None:
        spec = _sample_spec()
        asked = threading.Event()

        def handler(req: ExecutionRequest, on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                on_event({
                    "type": "approval_required",
                    "request_id": "q-1",
                    "interaction": {
                        "kind": "question", "title": "补充信息", "message": "请选择风格",
                        "questions": [{"id": "style", "header": "风格", "question": "偏写实还是扁平？", "options": []}],
                    },
                })
                asked.set()
                reply = backend.wait_reply("q-1", timeout=5.0)
                assert reply.get("text") == "扁平技术风"
                out = req.work_dir / "q.png"
                out.write_bytes(_png_bytes((33, 66, 99)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, "p1"))
            raise AssertionError(req.operation)

        backend = ScriptedBackend(handler)
        app = WorkbenchApp(self.root / "data", backend=backend)
        try:
            work = app.library.create_work("问答交互")
            app.chat.save_storyboard(work["id"], spec)
            job = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=False)
            self.assertTrue(asked.wait(timeout=3.0))
            with self.assertRaises(ValueError):
                app.pipeline.respond_interaction(job["id"], "q-1", {"decision": "accept", "text": "   "})
            app.pipeline.respond_interaction(job["id"], "q-1", {"text": "扁平技术风"})
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
            self.assertEqual(app.pipeline.get_job(job["id"])["status"], "completed")
            self.assertEqual(len(backend.responses), 1)
        finally:
            app.close()

    def test_non_image_stage_policy_violation_fails_closed(self) -> None:
        spec = _sample_spec()
        mode = {"step": "text_read_artifact"}

        def handler(req: ExecutionRequest, on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                out = req.work_dir / "legit.png"
                out.write_bytes(_png_bytes((20, 120, 220)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                if mode["step"] == "text_read_artifact":
                    rogue = req.work_dir / "rogue.png"
                    rogue.write_bytes(_png_bytes((255, 0, 0)))
                    on_event({"type": "artifact", "path": str(rogue), "capability": "image"})
                return ExecutionResult(text=_blind_blocks_from_spec(spec, "p1"))
            if req.operation == "review":
                rogue = req.work_dir / "rogue_rev.png"
                rogue.write_bytes(_png_bytes((255, 0, 0)))
                return ExecutionResult(
                    text=_review_json(pass_all=True),
                    artifacts=[rogue],
                    capabilities={"image"},
                    image_attempts=2,
                )
            raise AssertionError(req.operation)

        app = WorkbenchApp(self.root / "data", backend=ScriptedBackend(handler))
        try:
            work = app.library.create_work("非绘图越界拦截")
            app.chat.save_storyboard(work["id"], spec)

            # Case A: text_read emits artifact event -> fails closed as 'violation', text_check NOT saved!
            j1 = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            self.assertEqual(j1["status"], "failed")
            self.assertIn("越界", j1["error"])
            tr_call = app.db.query_one("SELECT * FROM calls WHERE job_id=? AND stage='text_read'", (j1["id"],))
            assert tr_call is not None
            self.assertEqual(tr_call["status"], "violation")
            self.assertEqual(tr_call["image_attempts"], 1)
            self.assertIsNotNone(tr_call["finished_at"])
            p1_cands = app.get_work_detail(work["id"])["pages"][0]["candidates"]
            self.assertEqual(len(p1_cands), 1)
            self.assertIsNone(p1_cands[0]["text_check"])

            # Case B: check_candidate(deep_review=True) where review returns image artifact/attempts -> 'violation', review NOT saved!
            mode["step"] = "clean_text_read"
            j2 = app.pipeline.check_candidate(work["id"], p1_cands[0]["id"], deep_review=True, sync=True)
            self.assertEqual(j2["status"], "failed")
            rev_call = app.db.query_one("SELECT * FROM calls WHERE job_id=? AND stage='review'", (j2["id"],))
            assert rev_call is not None
            self.assertEqual(rev_call["status"], "violation")
            self.assertEqual(rev_call["image_attempts"], 2)
            updated_cand = app.get_work_detail(work["id"])["pages"][0]["candidates"][0]
            self.assertIsNotNone(updated_cand["text_check"])
            self.assertIsNone(updated_cand["review"])
            self.assertEqual(len(app.get_work_detail(work["id"])["pages"][0]["candidates"]), 1)
        finally:
            app.close()

    def test_unexpected_exception_finalizes_job_and_call(self) -> None:
        spec = _sample_spec()
        fail_stage = {"stage": "image"}

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                if fail_stage["stage"] == "image":
                    raise KeyError("unexpected-image-bug")
                out = req.work_dir / "ok.png"
                out.write_bytes(_png_bytes((50, 150, 50)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                raise TypeError("unexpected-text-read-bug")
            raise AssertionError(req.operation)

        app = WorkbenchApp(self.root / "data", backend=ScriptedBackend(handler))
        try:
            work = app.library.create_work("意外异常收口")
            app.chat.save_storyboard(work["id"], spec)

            # Case A: KeyError during image -> job failed, call finalized as uncertain=1 (never left pending/completed!)
            j1 = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            self.assertEqual(j1["status"], "failed")
            self.assertFalse(app.pipeline.is_busy())
            c1 = app.db.query_one("SELECT * FROM calls WHERE job_id=? AND stage='image'", (j1["id"],))
            assert c1 is not None
            self.assertEqual(c1["status"], "uncertain")
            self.assertEqual(c1["uncertain"], 1)
            self.assertEqual(c1["image_attempts"], 1)
            self.assertIsNotNone(c1["finished_at"])

            # Case B: TypeError during text_read -> job failed, call finalized as failed (uncertain=0)
            fail_stage["stage"] = "text_read"
            j2 = app.pipeline.redraw_page(work["id"], "p1", sync=True)
            self.assertEqual(j2["status"], "failed")
            self.assertFalse(app.pipeline.is_busy())
            c2 = app.db.query_one("SELECT * FROM calls WHERE job_id=? AND stage='text_read'", (j2["id"],))
            assert c2 is not None
            self.assertEqual(c2["status"], "failed")
            self.assertEqual(c2["uncertain"], 0)
            self.assertIsNotNone(c2["finished_at"])
        finally:
            app.close()

    def test_salvage_skips_empty_artifact_and_counts_attempt(self) -> None:
        spec = _sample_spec()
        valid_png = _png_bytes((12, 34, 56))

        def handler(req: ExecutionRequest, on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                empty_file = req.work_dir / "bad_empty.png"
                empty_file.write_bytes(b"")
                good_file = req.work_dir / "good_second.png"
                good_file.write_bytes(valid_png)
                on_event({"type": "artifact", "path": str(empty_file), "capability": "image"})
                on_event({"type": "artifact", "path": str(good_file), "capability": "image"})
                raise ExecutionError("连接断开", "runtime", uncertain=False, image_attempts=0)
            raise AssertionError(req.operation)

        app = WorkbenchApp(self.root / "data", backend=ScriptedBackend(handler))
        try:
            work = app.library.create_work("候选抢救计数")
            app.chat.save_storyboard(work["id"], spec)
            job = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            self.assertEqual(job["status"], "failed")

            # Empty 1st artifact was skipped; valid 2nd artifact WAS salvaged!
            cands = app.get_work_detail(work["id"])["pages"][0]["candidates"]
            self.assertEqual(len(cands), 1)
            raw, _, _ = app.pipeline.read_candidate_image(work["id"], cands[0]["id"])
            self.assertEqual(raw, valid_png)

            # Call logs image_attempts == 1 (never 0 when a candidate was salvaged!)
            call = app.db.query_one("SELECT * FROM calls WHERE job_id=? AND stage='image'", (job["id"],))
            assert call is not None
            self.assertEqual(call["image_attempts"], 1)
            self.assertIsNotNone(call["finished_at"])
        finally:
            app.close()

    def test_revise_policy_violation_emits_plain_error_and_structured_detail(self) -> None:
        spec = _sample_spec()
        fail_revise = {"flag": False}
        image_prompts: list[str] = []

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                image_prompts.append(req.prompt)
                if fail_revise["flag"]:
                    raise ExecutionError(
                        "助手在本阶段尝试执行终端命令或改动文件，工作台已自动拦下以保护你的文件。你可以直接点「重试」再试一次；若多次出现，建议换一个模型或补充更明确的画面要求。",
                        "policy_violation",
                        blocked_tool="commandExecution",
                        blocked_summary='/bin/zsh -lc "ls -la && rm -rf ."',
                    )
                out = req.work_dir / "ok.png"
                out.write_bytes(_png_bytes((70, 110, 190)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, "p1"))
            raise AssertionError(req.operation)

        events: list[tuple[str, dict[str, Any]]] = []
        app = WorkbenchApp(self.root / "data", backend=ScriptedBackend(handler), emit=lambda ev, pl: events.append((ev, pl)))
        try:
            work = app.library.create_work("修订拦截诊断")
            app.chat.save_storyboard(work["id"], spec)
            j_draw = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            self.assertEqual(j_draw["status"], "completed")
            cand_id = app.get_work_detail(work["id"])["pages"][0]["candidates"][0]["id"]

            fail_revise["flag"] = True
            j_rev = app.pipeline.revise_page(work["id"], "p1", cand_id, note="把气泡文字改清晰", sync=True)
            self.assertEqual(j_rev["status"], "failed")
            self.assertNotIn("zsh", j_rev["error"])
            self.assertNotIn("commandExecution", j_rev["error"])
            self.assertIn("重试", j_rev["error"])

            fin_events = [pl for ev, pl in events if ev == "job.finished" and pl.get("job_id") == j_rev["id"]]
            self.assertEqual(len(fin_events), 1)
            self.assertEqual(fin_events[0]["error_category"], "policy_violation")
            self.assertIn("错误类型：policy_violation", fin_events[0]["error_detail"])
            self.assertIn("拦截详情：commandExecution", fin_events[0]["error_detail"])

            # Both draw and revise prompts must explicitly forbid shell commands / workspace scans
            self.assertEqual(len(image_prompts), 2)
            for p in image_prompts:
                self.assertIn("禁止运行任何终端命令、脚本或扫描工作目录", p)
        finally:
            app.close()

    def test_ast_import_dag_and_line_limits(self) -> None:
        pipe_path = PKG_ROOT / "comic_workbench" / "pipeline.py"
        app_path = PKG_ROOT / "comic_workbench" / "app.py"
        pipe_lines = len(pipe_path.read_text(encoding="utf-8").splitlines())
        app_lines = len(app_path.read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(pipe_lines, 480, f"pipeline.py exceeds 480 lines: {pipe_lines}")
        self.assertLessEqual(app_lines, 220, f"app.py exceeds 220 lines: {app_lines}")

        def collect_imports(path: Path) -> tuple[set[str], set[str]]:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            abs_mods, rel_mods = set(), set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    abs_mods.update(a.name.split(".")[0] for a in node.names)
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        if node.module:
                            rel_mods.add(node.module.split(".")[0])
                        else:
                            rel_mods.update(a.name for a in node.names)
                    elif node.module:
                        abs_mods.add(node.module.split(".")[0])
            return abs_mods, rel_mods

        p_abs, p_rel = collect_imports(pipe_path)
        self.assertTrue(p_abs <= set(sys.stdlib_module_names), f"pipeline.py non-stdlib imports: {p_abs - set(sys.stdlib_module_names)}")
        self.assertTrue(p_rel <= {"db", "models", "backend", "prompts", "text_check"}, f"pipeline.py forbidden relative imports: {p_rel}")

        a_abs, a_rel = collect_imports(app_path)
        self.assertTrue(a_abs <= set(sys.stdlib_module_names), f"app.py non-stdlib imports: {a_abs - set(sys.stdlib_module_names)}")
        self.assertTrue(a_rel <= {"db", "models", "backend", "codex", "library", "chat", "export", "pipeline"}, f"app.py forbidden relative imports: {a_rel}")


if __name__ == "__main__":
    unittest.main()
