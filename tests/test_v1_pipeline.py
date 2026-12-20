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
from unittest import mock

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


def _eight_page_charging_spec(p4_dialogue: str = "电芯电压快顶到上限，必须降流保安全。") -> dict[str, Any]:
    beats = [
        ("p1", "快充怎么突然慢下来了", "引出读者日常困惑：前半小时飙升，80% 后像蜗牛", "手机刚插上快充，电量从 20% 迅速跳到 78%", "半小时充了快六十格，怎么一到八十就卡住？"),
        ("p2", "先看大家常有的误解", "指出把限速误认为厂商故意负优化的常见误区", "两位角色在咖啡桌前对着充电曲线讨论", "难道是系统故意限速想让我换新电池？"),
        ("p3", "把电池想成停车场", "用直观类比建立锂离子嵌入电极的空间认知", "画中切到空旷停车场与整齐停入的车辆示意", "前 80% 像空停车场，锂离子随便找空位就能停。"),
        ("p4", "为什么 80% 是分水岭", "交代恒流切换到恒压阶段的物理触发条件", "屏幕显示 CC 恒流曲线切入 CV 恒压平稳线", p4_dialogue),
        ("p5", "硬挤进去会出什么事", "展示过流导致析锂与发热的风险，解释保护必要性", "电极表面出现尖刺状析锂警报动画与温度计上升", "如果还按大电流硬塞，锂离子就会在表面结晶发热。"),
        ("p6", "恒压阶段怎样慢慢收尾", "说明稳住电压、逐步降流如何安全填满最后 20%", "充电功率表从 65W 平缓回落到 18W 再到 8W", "稳住电压、慢慢放缓车流，才能把角落车位停满。"),
        ("p7", "低温与边玩边充的影响", "衔接真实使用场景，解释温度如何叠加触发限流", "角色边打大型游戏边充电，温控条亮起黄色提示", "一边散热一边快充，温控芯片会更早踩刹车。"),
        ("p8", "日常最省心的充电习惯", "落地为可执行的认知改变，而非死记参数", "清晨桌面手机停在 80% 保护模式，角色轻松拿起出门", "短途补电充到八成最快，长途出门再充满更从容。"),
    ]
    return {
        "title": "为什么手机快充到 80% 会突然变慢",
        "subtitle": "从停车场到恒流恒压看懂电池保护",
        "title_display": "first_page",
        "subtitle_display": "page_override",
        "footer": "@能量小课堂",
        "core_question": "为什么手机前 80% 充电飞快，最后 20% 却明显变慢？",
        "art_direction": "清新 2D 手绘墨线淡彩叙事漫画，暖白纸感背景配清晰仪表界面",
        "characters": [
            {"name": "林舟", "appearance": "28岁成年男性，短黑发，穿浅卡其衬衫"},
            {"name": "苏澄", "appearance": "26岁成年女性，齐肩发戴圆框眼镜，穿薄荷绿开衫"},
        ],
        "pages": [
            {
                "page_key": pk,
                "role": "main",
                "subtitle": sub,
                "page_label": "",
                "purpose": purpose,
                "panels": [{
                    "scene": scene,
                    "shot_focus": "人物动作与屏幕仪表同步呈现",
                    "dialogue": [{"speaker": "苏澄" if idx % 2 == 0 else "林舟", "text": dlg}],
                    "screen_text": f"STAGE-{idx:02d}",
                    "interface_label": f"电池监测 · 第{idx}步",
                    "diagram": {},
                }],
            }
            for idx, (pk, sub, purpose, scene, dlg) in enumerate(beats, 1)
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
        p1_reads = {"n": 0}
        h_lock = threading.Lock()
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
                with h_lock:
                    img_counter["n"] += 1
                    n = img_counter["n"]
                data = _png_bytes((n * 30 % 255, 100, 180))
                out = req.work_dir / f"gen_{n}.png"
                out.write_bytes(data)
                with h_lock:
                    img_bytes_by_path[str(out)] = data
                on_event({"type": "progress", "phase": "image", "message": f"正在生成第 {n} 张"})
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                assert req.stage_policy is not None and req.stage_policy.allow_image is False
                with h_lock:
                    blind_prompts.append(req.prompt + "\n" + req.instructions)
                    pk = req.work_dir.name
                    if pk == "p1":
                        p1_reads["n"] += 1
                        p1_try = p1_reads["n"]
                    else:
                        p1_try = 0
                # p1 initial has a typo; p2 passes; p1 revised passes!
                if pk == "p1" and p1_try == 1:
                    return ExecutionResult(text=_blind_blocks_from_spec(spec_v2, "p1", typo_on_id="p1_d1", typo_text="握手从 SYM 正式开始。"))
                return ExecutionResult(text=_blind_blocks_from_spec(spec_v2, pk))
            if req.operation == "publication":
                return ExecutionResult(text=json.dumps({
                    "titles": [{"angle": "场景切入", "text": "3 分钟看懂 TCP 三次握手"}, {"angle": "反常识追问", "text": "为什么不是两次握手？"}],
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
            self.assertTrue(p1["has_current_candidate"])
            self.assertTrue(p2["has_current_candidate"])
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
        p1_entered = threading.Event()
        p2_entered = threading.Event()
        release = threading.Event()

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                (p1_entered if pk == "p1" else p2_entered).set()
                release.wait(timeout=5.0)
                out = req.work_dir / f"{pk}.png"
                out.write_bytes(_png_bytes((10 if pk == "p1" else 90, 20, 30)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec_a, pk))
            raise AssertionError(req.operation)

        backend = ScriptedBackend(handler)
        app = WorkbenchApp(self.root / "data", backend=backend)
        try:
            proj = app.library.create_project("并发项目")
            ref = app.library.add_reference_image("project", proj["id"], _png_bytes((200, 10, 10)), "参考A", "style")
            wa = app.library.create_work("作品A", project_id=proj["id"])
            app.chat.save_storyboard(wa["id"], spec_a)

            job = app.pipeline.start_draw(wa["id"], page_keys=["p1"], request_id="req-async-1", sync=False)
            self.assertTrue(p1_entered.wait(timeout=3.0))
            self.assertTrue(app.pipeline.is_busy())

            # Shutdown guard rejects while busy
            with self.assertRaises(ConflictError):
                app.check_shutdown()

            # Duplicate request_id while running returns same job without ConflictError!
            same_job = app.pipeline.start_draw(wa["id"], page_keys=["p1"], request_id="req-async-1", sync=False)
            self.assertEqual(same_job["id"], job["id"])

            # Same-page concurrent draw with a different request_id raises ConflictError!
            with self.assertRaises(ConflictError) as cm:
                app.pipeline.start_draw(wa["id"], page_keys=["p1"], request_id="req-same-page", sync=False)
            self.assertIn("p1", str(cm.exception))

            # Different page (p2) succeeds concurrently without blocking!
            job2 = app.pipeline.start_draw(wa["id"], page_keys=["p2"], request_id="req-other", sync=False)
            self.assertNotEqual(job2["id"], job["id"])
            self.assertTrue(p2_entered.wait(timeout=3.0))
            self.assertEqual(len(app.pipeline.active_jobs(wa["id"])), 2)
            self.assertEqual(set(app.pipeline.busy_pages(wa["id"]).keys()), {"p1", "p2"})

            # Non-blocking: create & edit Work B, edit project settings, AND delete ref while Work A draws!
            wb = app.library.create_work("作品B", project_id=proj["id"])
            app.chat.save_storyboard(wb["id"], spec_b)
            app.library.update_project(proj["id"], settings={"palette": "新配色"})
            app.library.delete_reference_image(ref["id"])
            det_a = app.get_work_detail(wa["id"])
            det_b = app.get_work_detail(wb["id"])
            self.assertIsNotNone(det_a["active_job"])
            self.assertEqual(len(det_a["active_jobs"]), 2)
            self.assertEqual(set(det_a["busy_pages"].keys()), {"p1", "p2"})
            self.assertIsNone(det_b["active_job"])
            self.assertEqual(det_b["active_jobs"], [])
            self.assertEqual(det_b["busy_pages"], {})

            release.set()
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
            self.assertFalse(app.pipeline.is_busy())
            app.check_shutdown()  # Allowed once idle!

            self.assertEqual(app.pipeline.get_job(job["id"])["status"], "completed")
            self.assertEqual(app.pipeline.get_job(job2["id"])["status"], "completed")
            # Duplicate request_id after completion STILL returns same job without re-drawing!
            dup_after = app.pipeline.start_draw(wa["id"], page_keys=["p1"], request_id="req-async-1", sync=True)
            self.assertEqual(dup_after["id"], job["id"])
            self.assertEqual(sum(1 for r in backend.requests if r.operation == "image"), 2)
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
        spec = _sample_spec("严格文案测试")
        img_n = {"n": 0}
        image_prompts: list[str] = []
        review_prompts: list[str] = []

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                img_n["n"] += 1
                image_prompts.append(req.prompt)
                out = req.work_dir / f"auto_{img_n['n']}.png"
                out.write_bytes(_png_bytes((img_n["n"] * 40 % 255, 60, 120)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                # Always report typo so we verify budget strictly caps auto-repair at 1 (total 2)!
                return ExecutionResult(text=_blind_blocks_from_spec(spec, "p1", typo_on_id="p1_d1", typo_text="严格错字测试"))
            if req.operation == "review":
                review_prompts.append(req.prompt)
                if len(review_prompts) == 1:
                    return ExecutionResult(text=_review_json(pass_all=False, issues=[{
                        "id": "rev-1", "requirement": "composition", "location": "第1格",
                        "observed": "气泡遮挡手势", "expected": "气泡在上方", "instruction": "上移气泡",
                    }]))
                # Second review after auto-repair checks previous issues (text-difference only)
                return ExecutionResult(text=_review_json(pass_all=False, issues=[{
                    "id": "rev-1", "requirement": "composition", "location": "第1格",
                    "observed": "气泡遮挡手势", "expected": "气泡在上方", "instruction": "上移气泡",
                }], previous_issues=[
                    {"id": "text-difference-p1_d1", "status": "remaining", "evidence": "仍有错字"},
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
            # Auto-repair brings ONLY definite text-difference issues, NOT visual review issues
            self.assertIn("p1_d1", review_prompts[1])
            self.assertIn("严格错字", review_prompts[1])
            self.assertNotIn("rev-1", review_prompts[1])
            self.assertNotIn("气泡遮挡手势", image_prompts[1])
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

    def test_auto_repair_skips_when_text_passes_and_only_visual_review_revises(self) -> None:
        spec = _sample_spec("文字完全准确")
        counts = {"image": 0, "text_read": 0, "review": 0}

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            counts[req.operation] = counts.get(req.operation, 0) + 1
            if req.operation == "image":
                out = req.work_dir / f"v_{counts['image']}.png"
                out.write_bytes(_png_bytes((100, 140, 180)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, "p1"))
            if req.operation == "review":
                return ExecutionResult(text=_review_json(pass_all=False, issues=[{
                    "id": "rev-comp-1", "requirement": "composition", "location": "第1格",
                    "observed": "人物略小", "expected": "放大人物占比", "instruction": "拉近镜头",
                }]))
            raise AssertionError(req.operation)

        app = WorkbenchApp(self.root / "data", backend=ScriptedBackend(handler))
        try:
            app.library.update_settings({"enable_visual_review": True, "enable_auto_repair": True})
            work = app.library.create_work("仅视觉复核不自动修")
            app.chat.save_storyboard(work["id"], spec)

            job = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            self.assertEqual(job["status"], "completed")
            # Text passed -> NO auto-repair triggered even though visual review suggested revise!
            self.assertEqual(counts, {"image": 1, "text_read": 1, "review": 1})
            p1 = app.get_work_detail(work["id"])["pages"][0]
            self.assertEqual(len(p1["candidates"]), 1)
            self.assertEqual(p1["candidates"][0]["text_check"]["decision"], "pass")
            self.assertEqual(p1["candidates"][0]["review"]["decision"], "revise")
            self.assertIsNone(p1["adopted_candidate_id"])  # Left for manual user review!
        finally:
            app.close()

    def test_auto_repair_skips_non_substantive_text_issues_and_minor_prose_punct(self) -> None:
        spec = {
            "title": "TCP 三次握手",
            "subtitle": "为什么不是两次",
            "footer": "@知识漫画",
            "core_question": "为什么建立可靠连接需要三次握手？",
            "art_direction": "清爽线条技术漫画",
            "characters": [
                {"name": "小图", "appearance": "蓝色连帽衫"},
                {"name": "阿明", "appearance": "黑框眼镜"},
            ],
            "pages": [{
                "page_key": "p1",
                "role": "main",
                "subtitle": "第一次握手",
                "page_label": "",
                "purpose": "引出 SYN",
                "panels": [
                    {
                        "scene": "工程师点击连接",
                        "shot_focus": "终端",
                        "dialogue": [
                            {"speaker": "小图", "text": "握手从 SYN 开始，别跳过。"},
                            {"speaker": "阿明", "text": "先确认序号再发送。"},
                        ],
                        "screen_text": "SYN seq=100",
                        "interface_label": "TCP 客户端",
                        "diagram": {},
                    },
                    {
                        "scene": "服务器收到握手请求",
                        "shot_focus": "服务端状态灯",
                        "dialogue": [{"speaker": "小图", "text": "收到请求马上回复。"}],
                        "screen_text": "",
                        "interface_label": "",
                        "diagram": {},
                    },
                ],
            }],
        }

        def make_blocks(case: str) -> str:
            blocks = json.loads(_blind_blocks_from_spec(spec, "p1"))["blocks"]
            if case == "extra":
                blocks.append({
                    "id": "b_extra", "text": "界面多余小字", "order": 99, "readable": "readable",
                    "speaker": "", "object_id": "obj_extra", "panel": 1, "region": "interface",
                })
            elif case == "panel_mismatch":
                for b in blocks:
                    if b["text"] == "收到请求马上回复。":
                        b["panel"] = 1
            elif case == "order":
                d1 = next(b for b in blocks if b["text"] == "握手从 SYN 开始，别跳过。")
                d2 = next(b for b in blocks if b["text"] == "先确认序号再发送。")
                d1["order"], d2["order"] = d2["order"], d1["order"]
            elif case == "minor_prose_punct":
                for b in blocks:
                    if b["text"] == "握手从 SYN 开始，别跳过。":
                        b["text"] = "握手从SYN开始, 别跳过"
            else:
                raise AssertionError(case)
            return json.dumps({"blocks": blocks}, ensure_ascii=False)

        for case, exp_decision, exp_kind in (
            ("extra", "differ", "extra"),
            ("panel_mismatch", "differ", "panel_mismatch"),
            ("order", "differ", "order"),
            ("minor_prose_punct", "uncertain", "difference"),
        ):
            with self.subTest(case=case):
                counts = {"image": 0, "text_read": 0}

                def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None], _case: str = case, _counts: dict[str, int] = counts) -> ExecutionResult:
                    _counts[req.operation] = _counts.get(req.operation, 0) + 1
                    if req.operation == "image":
                        out = req.work_dir / f"{_case}_{_counts['image']}.png"
                        out.write_bytes(_png_bytes((70, 120, 160)))
                        return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
                    if req.operation == "text_read":
                        return ExecutionResult(text=make_blocks(_case))
                    raise AssertionError(req.operation)

                app = WorkbenchApp(self.root / f"data_skip_{case}", backend=ScriptedBackend(handler))
                try:
                    app.library.update_settings({"enable_auto_repair": True, "enable_visual_review": False})
                    work = app.library.create_work(f"跳过自动修-{case}")
                    app.chat.save_storyboard(work["id"], spec)
                    job = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
                    self.assertEqual(job["status"], "completed")
                    # Strictly drawn ONCE — zero auto-repair redraw!
                    self.assertEqual(counts, {"image": 1, "text_read": 1})
                    p1 = app.get_work_detail(work["id"])["pages"][0]
                    self.assertEqual(len(p1["candidates"]), 1)
                    self.assertIsNone(p1["adopted_candidate_id"])
                    tc = p1["candidates"][0]["text_check"]
                    self.assertEqual(tc["decision"], exp_decision)
                    self.assertEqual([i["kind"] for i in tc["issues"]], [exp_kind])
                finally:
                    app.close()

    def test_auto_repair_triggers_only_for_substantive_defects_and_filters_extra_noise(self) -> None:
        spec = _sample_spec("握手从 SYN 开始。")
        for case in ("missing", "difference"):
            with self.subTest(case=case):
                image_prompts: list[str] = []
                read_n = {"n": 0}

                def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None], _case: str = case, _prompts: list[str] = image_prompts, _read_n: dict[str, int] = read_n) -> ExecutionResult:
                    if req.operation == "image":
                        _prompts.append(req.prompt)
                        out = req.work_dir / f"{_case}_{len(_prompts)}.png"
                        out.write_bytes(_png_bytes((50 * len(_prompts) % 255, 110, 190)))
                        return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
                    if req.operation == "text_read":
                        _read_n["n"] += 1
                        if _read_n["n"] == 1:
                            blocks = json.loads(_blind_blocks_from_spec(spec, "p1"))["blocks"]
                            if _case == "missing":
                                blocks = [b for b in blocks if b["text"] != "握手从 SYN 开始。"]
                            else:
                                for b in blocks:
                                    if b["text"] == "握手从 SYN 开始。":
                                        b["text"] = "握手从 SYM 开始。"
                            blocks.append({
                                "id": "b_noise", "text": "多余界面噪声角标", "order": 99, "readable": "readable",
                                "speaker": "", "object_id": "obj_noise", "panel": 1, "region": "interface",
                            })
                            return ExecutionResult(text=json.dumps({"blocks": blocks}, ensure_ascii=False))
                        return ExecutionResult(text=_blind_blocks_from_spec(spec, "p1"))
                    raise AssertionError(req.operation)

                app = WorkbenchApp(self.root / f"data_repair_{case}", backend=ScriptedBackend(handler))
                try:
                    app.library.update_settings({"enable_auto_repair": True, "enable_visual_review": False})
                    work = app.library.create_work(f"定向自动修-{case}")
                    app.chat.save_storyboard(work["id"], spec)
                    job = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
                    self.assertEqual(job["status"], "completed")
                    # Initial draw + 1 bounded auto-repair = 2 draws
                    self.assertEqual(len(image_prompts), 2)
                    repair_prompt = image_prompts[1]
                    if case == "missing":
                        self.assertIn("text-missing-p1_d1", repair_prompt)
                    else:
                        self.assertIn("text-difference-p1_d1", repair_prompt)
                        self.assertIn("握手从 SYM 开始。", repair_prompt)
                    # Extra noise MUST NOT be forwarded into auto-repair prompt!
                    self.assertNotIn("多余界面噪声角标", repair_prompt)
                    self.assertNotIn("text-extra-", repair_prompt)
                    p1 = app.get_work_detail(work["id"])["pages"][0]
                    self.assertEqual(len(p1["candidates"]), 2)
                    self.assertEqual(p1["candidates"][0]["text_check"]["decision"], "pass")
                finally:
                    app.close()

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
            app.library.update_settings({"draw_concurrency": 1})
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
        h_lock = threading.Lock()

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                with h_lock:
                    n_img["n"] += 1
                    n = n_img["n"]
                out = req.work_dir / f"v_{n}.png"
                out.write_bytes(_png_bytes((n * 50 % 255, 70, 90)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(cur_spec["s"], req.work_dir.name))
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

    def test_default_start_draw_skips_unadopted_current_candidates_and_allows_explicit_redraw(self) -> None:
        spec = _sample_spec("第一页文案")
        spec["pages"].append({
            "page_key": "p3", "role": "main", "subtitle": "第三次握手", "page_label": "", "purpose": "发送 ACK",
            "panels": [{"scene": "客户端回复 ACK", "shot_focus": "确认包", "dialogue": [{"speaker": "小图", "text": "连接正式建立！"}], "screen_text": "ACK", "interface_label": "客户端", "diagram": {}}],
        })
        cur_spec = {"s": spec}
        img_lock = threading.Lock()
        img_seq = {"n": 0}
        p2_typo = {"flag": True}

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                with img_lock:
                    img_seq["n"] += 1
                    n = img_seq["n"]
                out = req.work_dir / f"page_{n}.png"
                out.write_bytes(_png_bytes((n * 35 % 255, 110, 170)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                pk = req.work_dir.name
                if pk == "p2" and p2_typo["flag"]:
                    return ExecutionResult(text=_blind_blocks_from_spec(cur_spec["s"], "p2", typo_on_id="p1_d1", typo_text="收到错字包了。"))
                return ExecutionResult(text=_blind_blocks_from_spec(cur_spec["s"], pk))
            raise AssertionError(req.operation)

        app = WorkbenchApp(self.root / "data", backend=ScriptedBackend(handler))
        try:
            work = app.library.create_work("默认跳过最新候选")
            app.chat.save_storyboard(work["id"], spec)

            # Draw p1 (passes & adopts) and p2 (typo -> NOT adopted, but has status='ready' current candidate)
            j1 = app.pipeline.start_draw(work["id"], page_keys=["p1", "p2"], sync=True)
            self.assertEqual(j1["status"], "completed")
            det1 = app.get_work_detail(work["id"])
            by_pk1 = {p["page_key"]: p for p in det1["pages"]}
            self.assertIsNotNone(by_pk1["p1"]["adopted_candidate_id"])
            self.assertIsNone(by_pk1["p2"]["adopted_candidate_id"])
            self.assertTrue(by_pk1["p1"]["has_current_candidate"])
            self.assertTrue(by_pk1["p2"]["has_current_candidate"])
            self.assertFalse(by_pk1["p3"]["has_current_candidate"])

            # Default start_draw (page_keys=None) skips BOTH adopted p1 AND unadopted-but-current p2, drawing ONLY p3!
            j2 = app.pipeline.start_draw(work["id"], sync=True)
            self.assertEqual(j2["status"], "completed")
            self.assertEqual(j2["snapshot"]["page_keys"], ["p3"])

            # Now all 3 pages have current candidates (p2 still unadopted) -> default start_draw refuses with plain Chinese message
            with self.assertRaises(ValueError) as cm:
                app.pipeline.start_draw(work["id"], sync=True)
            self.assertIn("所有页面都已有对应当前分镜的画稿", str(cm.exception))
            self.assertIn("勾选目标页", str(cm.exception))

            # Explicit page_keys=["p2"] STILL redraws p2 even though it already has a current candidate
            p2_typo["flag"] = False
            j3 = app.pipeline.start_draw(work["id"], page_keys=["p2"], sync=True)
            self.assertEqual(j3["status"], "completed")
            self.assertEqual(j3["snapshot"]["page_keys"], ["p2"])
            det3 = app.get_work_detail(work["id"])
            p2_after = next(p for p in det3["pages"] if p["page_key"] == "p2")
            self.assertEqual(len(p2_after["candidates"]), 2)

            # Editing p2 storyboard invalidates p2's has_current_candidate -> default start_draw targets ONLY p2
            edited = json.loads(json.dumps(spec))
            edited["pages"][1]["panels"][0]["dialogue"][0]["text"] = "更新后的二次确认对白。"
            cur_spec["s"] = edited
            app.chat.save_storyboard(work["id"], edited)
            by_pk4 = {p["page_key"]: p for p in app.get_work_detail(work["id"])["pages"]}
            self.assertTrue(by_pk4["p1"]["has_current_candidate"])
            self.assertFalse(by_pk4["p2"]["has_current_candidate"])
            self.assertTrue(by_pk4["p3"]["has_current_candidate"])
            j4 = app.pipeline.start_draw(work["id"], sync=True)
            self.assertEqual(j4["snapshot"]["page_keys"], ["p2"])
        finally:
            app.close()

    def test_parallel_draw_concurrency_isolation_and_sanitized_summary_log(self) -> None:
        spec = _sample_spec("绝密对白内容XYZ")
        spec["pages"].append({
            "page_key": "p3", "role": "main", "subtitle": "第三页", "page_label": "", "purpose": "并发第三页",
            "panels": [{"scene": "第三页场景", "shot_focus": "", "dialogue": [{"speaker": "小图", "text": "第三页对白"}], "screen_text": "", "interface_label": "", "diagram": {}}],
        })
        barrier = threading.Barrier(3, timeout=5.0)
        state_lock = threading.Lock()
        active = {"cur": 0, "peak": 0}
        work_dirs: dict[str, Path] = {}

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                pk = req.work_dir.name
                with state_lock:
                    active["cur"] += 1
                    active["peak"] = max(active["peak"], active["cur"])
                    work_dirs[pk] = req.work_dir
                try:
                    barrier.wait()
                    # Each page writes the same filename inside its isolated work_dir without collision!
                    out = req.work_dir / "generated-01.png"
                    color_seed = {"p1": 40, "p2": 120, "p3": 200}[pk]
                    out.write_bytes(_png_bytes((color_seed, 80, 160)))
                    return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
                finally:
                    with state_lock:
                        active["cur"] -= 1
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, req.work_dir.name))
            raise AssertionError(req.operation)

        stderr_buf = io.StringIO()
        app = WorkbenchApp(self.root / "data", backend=ScriptedBackend(handler))
        try:
            self.assertEqual(app.library.get_settings()["draw_concurrency"], 3)
            work = app.library.create_work("并发绘图与隔离")
            app.chat.save_storyboard(work["id"], spec)
            with mock.patch.object(sys, "stderr", stderr_buf):
                job = app.pipeline.start_draw(work["id"], sync=True)
            self.assertEqual(job["status"], "completed")
            self.assertEqual(job["snapshot"]["settings"]["draw_concurrency"], 3)
            self.assertGreaterEqual(active["peak"], 2)
            self.assertEqual(set(work_dirs.keys()), {"p1", "p2", "p3"})
            self.assertEqual(len(set(work_dirs.values())), 3)
            for pk, wdir in work_dirs.items():
                self.assertEqual(wdir.parent.name, "pages")
                self.assertEqual(wdir.name, pk)
            detail = app.get_work_detail(work["id"])
            for p in detail["pages"]:
                self.assertEqual(len(p["candidates"]), 1)
                self.assertIsNotNone(p["adopted_candidate_id"])
            # Verify sanitized stderr summary log
            log_text = stderr_buf.getvalue()
            self.assertIn(f"job={job['id'][:8]}", log_text)
            self.assertIn("event=start kind=draw pages=p1,p2,p3 concurrency=3", log_text)
            self.assertIn("event=finish kind=draw pages=p1,p2,p3 concurrency=3 status=completed elapsed=", log_text)
            self.assertNotIn("绝密对白内容XYZ", log_text)
            self.assertNotIn("TCP 三次握手", log_text)
        finally:
            app.close()

    def test_parallel_draw_cancel_cancels_all_active_tasks(self) -> None:
        spec = _sample_spec()
        spec["pages"].append({
            "page_key": "p3", "role": "main", "subtitle": "第三页", "page_label": "", "purpose": "并发取消",
            "panels": [{"scene": "场景3", "shot_focus": "", "dialogue": [{"speaker": "小图", "text": "等待取消"}], "screen_text": "", "interface_label": "", "diagram": {}}],
        })
        all_started = threading.Event()
        started_lock = threading.Lock()
        started_tasks: set[str] = set()

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                with started_lock:
                    started_tasks.add(req.task_id)
                    if len(started_tasks) == 3:
                        all_started.set()
                backend.cancel_event(req.task_id).wait(timeout=5.0)
                raise InterruptedError()
            raise AssertionError(req.operation)

        backend = ScriptedBackend(handler)
        app = WorkbenchApp(self.root / "data", backend=backend)
        try:
            work = app.library.create_work("并发取消测试")
            app.chat.save_storyboard(work["id"], spec)
            job = app.pipeline.start_draw(work["id"], sync=False)
            self.assertTrue(all_started.wait(timeout=5.0))

            cancelled = app.pipeline.cancel_job(job["id"])
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
            self.assertEqual(app.pipeline.get_job(job["id"])["status"], "cancelled")
            self.assertEqual(set(backend.cancelled_tasks), started_tasks)
            self.assertEqual(len(started_tasks), 3)
        finally:
            app.close()

    def test_parallel_draw_single_page_failure_isolation_and_all_failed_error_preservation(self) -> None:
        spec = _sample_spec()
        spec["pages"].append({
            "page_key": "p3", "role": "main", "subtitle": "第三页", "page_label": "", "purpose": "第三页",
            "panels": [{"scene": "第三页场景", "shot_focus": "", "dialogue": [{"speaker": "小图", "text": "第三页正常完成"}], "screen_text": "", "interface_label": "", "diagram": {}}],
        })
        mode = {"fail_pages": {"p2"}}

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                if pk in mode["fail_pages"]:
                    if len(mode["fail_pages"]) > 1:
                        raise ExecutionError(
                            "本阶段尝试执行命令已被拦下。", "policy_violation",
                            blocked_tool="commandExecution", blocked_summary="ls -la",
                        )
                    raise ExecutionError(f"{pk} 绘图服务临时超时。", "timeout", uncertain=False, image_attempts=1)
                out = req.work_dir / f"{pk}.png"
                out.write_bytes(_png_bytes((60, 120, 180)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, pk))
            raise AssertionError(req.operation)

        events: list[tuple[str, dict[str, Any]]] = []
        app = WorkbenchApp(self.root / "data", backend=ScriptedBackend(handler), emit=lambda ev, pl: events.append((ev, pl)))
        try:
            work = app.library.create_work("单页失败隔离")
            app.chat.save_storyboard(work["id"], spec)

            # Case A: p2 fails while p1 & p3 succeed -> job completes with warning, p1 & p3 candidates/checks preserved
            j1 = app.pipeline.start_draw(work["id"], sync=True)
            self.assertEqual(j1["status"], "completed")
            self.assertIn("p2", j1["error"])
            self.assertIn("临时超时", j1["error"])
            self.assertTrue(any(
                ev == "job.progress" and pl.get("page_key") == "p2" and pl.get("phase") == "page_failed" and pl.get("warning") is True
                for ev, pl in events
            ))
            by_pk = {p["page_key"]: p for p in app.get_work_detail(work["id"])["pages"]}
            self.assertEqual(len(by_pk["p1"]["candidates"]), 1)
            self.assertIsNotNone(by_pk["p1"]["adopted_candidate_id"])
            self.assertEqual(len(by_pk["p2"]["candidates"]), 0)
            self.assertEqual(len(by_pk["p3"]["candidates"]), 1)
            self.assertIsNotNone(by_pk["p3"]["adopted_candidate_id"])

            # Case B: all runnable pages fail -> job status='failed', preserving first ExecutionError category & detail
            mode["fail_pages"] = {"p1", "p2"}
            j2 = app.pipeline.start_draw(work["id"], page_keys=["p1", "p2"], sync=True)
            self.assertEqual(j2["status"], "failed")
            fin = [pl for ev, pl in events if ev == "job.finished" and pl.get("job_id") == j2["id"]]
            self.assertEqual(len(fin), 1)
            self.assertEqual(fin[0]["error_category"], "policy_violation")
            self.assertIn("错误类型：policy_violation", fin[0]["error_detail"])
            self.assertIn("commandExecution", fin[0]["error_detail"])
        finally:
            app.close()

    def test_cancel_startup_window_fallback_and_empty_error_warning_fallback(self) -> None:
        spec = _sample_spec()
        spec["pages"].append({
            "page_key": "p3", "role": "main", "subtitle": "第三页", "page_label": "", "purpose": "空错误兜底",
            "panels": [{"scene": "场景3", "shot_focus": "", "dialogue": [{"speaker": "小图", "text": "第三页"}], "screen_text": "", "interface_label": "", "diagram": {}}],
        })

        # Part A: backend misses initial cancel during startup window, then on_event re-triggers cancel(task_id)
        entered = threading.Event()
        first_cancel_done = threading.Event()
        second_cancel_received = threading.Event()
        cancel_counts: dict[str, int] = {}

        class LateRegisterBackend(ScriptedBackend):
            def cancel(self, task_id: str) -> None:
                with self._lock:
                    self.cancelled_tasks.append(task_id)
                    cancel_counts[task_id] = cancel_counts.get(task_id, 0) + 1
                    cnt = cancel_counts[task_id]
                if cnt == 1:
                    # Simulate startup window before backend registered task_id in active map
                    first_cancel_done.set()
                    return
                second_cancel_received.set()
                super().cancel(task_id)

        def cancel_handler(req: ExecutionRequest, on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                entered.set()
                first_cancel_done.wait(timeout=5.0)
                # Backend emits first progress after registering; pipeline's on_event must re-cancel!
                on_event({"type": "progress", "phase": "drawing", "message": "启动中"})
                if second_cancel_received.wait(timeout=5.0):
                    raise InterruptedError()
                raise AssertionError("Expected on_event fallback to re-trigger backend.cancel")
            raise AssertionError(req.operation)

        late_backend = LateRegisterBackend(cancel_handler)
        app1 = WorkbenchApp(self.root / "data_cancel_win", backend=late_backend)
        try:
            w1 = app1.library.create_work("启动窗口取消兜底")
            app1.chat.save_storyboard(w1["id"], spec)
            job = app1.pipeline.start_draw(w1["id"], page_keys=["p1"], sync=False)
            self.assertTrue(entered.wait(timeout=5.0))
            app1.pipeline.cancel_job(job["id"])
            self.assertTrue(app1.pipeline.wait_active(timeout=5.0))
            self.assertEqual(app1.pipeline.get_job(job["id"])["status"], "cancelled")
            self.assertTrue(second_cancel_received.is_set())
            self.assertGreaterEqual(len(late_backend.cancelled_tasks), 2)
        finally:
            app1.close()

        # Part B: empty InterruptedError & empty RuntimeError in multi-page batch produce plain fallback text (no dangling colon)
        def err_handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                if pk == "p2":
                    raise InterruptedError()
                if pk == "p3":
                    raise RuntimeError("   ")
                out = req.work_dir / "p1.png"
                out.write_bytes(_png_bytes((50, 100, 150)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, pk))
            raise AssertionError(req.operation)

        events: list[tuple[str, dict[str, Any]]] = []
        app2 = WorkbenchApp(self.root / "data_err_fallback", backend=ScriptedBackend(err_handler), emit=lambda ev, pl: events.append((ev, pl)))
        try:
            w2 = app2.library.create_work("空异常白话兜底")
            app2.chat.save_storyboard(w2["id"], spec)
            j_err = app2.pipeline.start_draw(w2["id"], sync=True)
            self.assertEqual(j_err["status"], "completed")
            self.assertIn("页面 p2 绘制失败：该页已停止", j_err["error"])
            self.assertIn("页面 p3 绘制失败：该页绘制失败", j_err["error"])
            self.assertFalse(j_err["error"].endswith("："))
            prog_msgs = [pl["message"] for ev, pl in events if ev == "job.progress" and pl.get("phase") == "page_failed"]
            self.assertIn("页面 p2 绘制失败：该页已停止", prog_msgs)
            self.assertIn("页面 p3 绘制失败：该页绘制失败", prog_msgs)
        finally:
            app2.close()

    def test_guided_clean_redraw_vision_refine_fallback_and_no_ref_review(self) -> None:
        spec = _sample_spec("保持原稿对白。")
        refine_mode = {"mode": "ok"}
        img_seq = {"n": 0}
        seen_review_reqs: list[ExecutionRequest] = []
        seen_image_reqs: list[ExecutionRequest] = []

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                seen_image_reqs.append(req)
                img_seq["n"] += 1
                out = req.work_dir / f"g_{img_seq['n']}.png"
                out.write_bytes(_png_bytes((40 + img_seq["n"] * 20, 120, 180)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, "p1"))
            if req.operation == "review":
                seen_review_reqs.append(req)
                props = (req.output_schema or {}).get("properties") or {}
                if "positive_instruction" in props:
                    assert req.stage_policy is not None and req.stage_policy.allow_image is False
                    if refine_mode["mode"] == "bad_json":
                        return ExecutionResult(text="{broken json")
                    if refine_mode["mode"] == "policy_violation":
                        raise ExecutionError("尝试执行命令被拦截", "policy_violation", blocked_tool="commandExecution")
                    return ExecutionResult(text=json.dumps({
                        "diagnosis": "第1格笔记本出现双面屏且充电线插在前缘。",
                        "recommended_mode": "clean_redraw",
                        "positive_instruction": "第1格采用侧后方视角，笔记本单面屏朝向角色、顶盖背面空白，电源线插在机身左侧边。",
                    }, ensure_ascii=False))
                return ExecutionResult(text=_review_json(pass_all=True))
            raise AssertionError(req.operation)

        events: list[tuple[str, dict[str, Any]]] = []
        app = WorkbenchApp(self.root / "data_guided", backend=ScriptedBackend(handler), emit=lambda e, p: events.append((e, p)))
        try:
            # 1. Visual review without references passes has_references=False
            work_no_ref = app.library.create_work("无参考图复核")
            app.chat.save_storyboard(work_no_ref["id"], spec)
            app.pipeline.start_draw(work_no_ref["id"], page_keys=["p1"], sync=True)
            cand0 = app.get_work_detail(work_no_ref["id"])["pages"][0]["candidates"][0]["id"]
            app.pipeline.check_candidate(work_no_ref["id"], cand0, deep_review=True, sync=True)
            self.assertEqual(len(seen_review_reqs), 1)
            self.assertIn("本轮未附外部参考图", seen_review_reqs[0].prompt)

            # 2. Add reference image -> deep_review passes has_references=True
            ref = app.library.add_reference_image("work", work_no_ref["id"], _png_bytes((10, 180, 90)), "角色参考", "appearance")
            app.pipeline.check_candidate(work_no_ref["id"], cand0, deep_review=True, sync=True)
            self.assertEqual(len(seen_review_reqs), 2)
            self.assertNotIn("本轮未附外部参考图", seen_review_reqs[1].prompt)

            # 3. Guided clean redraw without refine_prompt: passes note, attaches ONLY refs (never source image!)
            j_guided = app.pipeline.redraw_page(
                work_no_ref["id"], "p1", sync=True,
                note="第1格改为侧后方视角，顶盖背面留白", source_candidate_id=cand0,
            )
            self.assertEqual(j_guided["status"], "completed")
            img_guided = seen_image_reqs[-1]
            self.assertIn("作者本次干净重画说明", img_guided.prompt)
            self.assertIn("第1格改为侧后方视角，顶盖背面留白", img_guided.prompt)
            self.assertEqual(len(img_guided.images), 1)
            self.assertIn(ref["id"], img_guided.images[0].name)
            self.assertFalse(any("00_source_" in p.name for p in img_guided.images))

            # 4. Guided clean redraw WITH refine_prompt=True: calls review with source_path, then draws with ONLY refs!
            j_ref_redraw = app.pipeline.redraw_page(
                work_no_ref["id"], "p1", sync=True,
                note="笔记本不要双屏", refine_prompt=True, source_candidate_id=cand0,
            )
            self.assertEqual(j_ref_redraw["status"], "completed")
            refine_req = seen_review_reqs[-1]
            self.assertEqual(len(refine_req.images), 1)
            self.assertIn("00_source_", refine_req.images[0].name)
            self.assertIn("全新干净重画（clean_redraw", refine_req.prompt)
            img_refined = seen_image_reqs[-1]
            self.assertIn("AI 看图正向定位指令", img_refined.prompt)
            self.assertIn("顶盖背面空白，电源线插在机身左侧边", img_refined.prompt)
            self.assertEqual(len(img_refined.images), 1)
            self.assertFalse(any("00_source_" in p.name for p in img_refined.images))
            self.assertTrue(any(ev == "job.progress" and pl.get("phase") == "refined" for ev, pl in events))

            # 5. Revise WITH refine_prompt=True: calls review with source_path, then edits WITH [source_path, *refs]!
            j_ref_rev = app.pipeline.revise_page(
                work_no_ref["id"], "p1", cand0, note="修掉反面屏幕", refine_prompt=True, sync=True,
            )
            self.assertEqual(j_ref_rev["status"], "completed")
            self.assertTrue(j_ref_rev["snapshot"]["refine_prompt"])
            img_rev = seen_image_reqs[-1]
            self.assertIn("顶盖背面空白，电源线插在机身左侧边", img_rev.prompt)
            self.assertEqual(len(img_rev.images), 2)
            self.assertIn("00_source_", img_rev.images[0].name)
            self.assertIn(ref["id"], img_rev.images[1].name)

            # 6. Refine malformed JSON falls back safely to original note without blocking draw
            refine_mode["mode"] = "bad_json"
            j_fb = app.pipeline.redraw_page(
                work_no_ref["id"], "p1", sync=True,
                note="原始安全降级说明", refine_prompt=True, source_candidate_id=cand0,
            )
            self.assertEqual(j_fb["status"], "completed")
            self.assertIn("原始安全降级说明", seen_image_reqs[-1].prompt)
            self.assertNotIn("AI 看图正向定位指令", seen_image_reqs[-1].prompt)
            self.assertTrue(any(ev == "job.progress" and pl.get("phase") == "refine_fallback" for ev, pl in events))

            # 7. Refine policy_violation MUST propagate and fail the job
            refine_mode["mode"] = "policy_violation"
            j_pv = app.pipeline.redraw_page(
                work_no_ref["id"], "p1", sync=True,
                note="触发越界拦截", refine_prompt=True, source_candidate_id=cand0,
            )
            self.assertEqual(j_pv["status"], "failed")
            self.assertIn("拦截", j_pv["error"])

            # 8. Input validations (note > 4000, non-bool refine_prompt)
            with self.assertRaises(ValueError):
                app.pipeline.redraw_page(work_no_ref["id"], "p1", sync=True, note="字" * 4001)
            with self.assertRaises(ValueError):
                app.pipeline.redraw_page(work_no_ref["id"], "p1", sync=True, refine_prompt="yes")  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                app.pipeline.revise_page(work_no_ref["id"], "p1", cand0, note="ok", refine_prompt="yes", sync=True)  # type: ignore[arg-type]
        finally:
            app.close()

    def test_independent_page_jobs_true_parallel_and_same_page_conflicts(self) -> None:
        spec = _sample_spec("独立并行文案")
        phase = {"barrier_on": False}
        barrier = threading.Barrier(2, timeout=5.0)
        both_in_flight = threading.Event()
        release = threading.Event()
        lock = threading.Lock()
        reached = {"n": 0}

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                if phase["barrier_on"]:
                    barrier.wait()
                    with lock:
                        reached["n"] += 1
                        if reached["n"] == 2:
                            both_in_flight.set()
                    release.wait(timeout=5.0)
                out = req.work_dir / f"{pk}.png"
                out.write_bytes(_png_bytes((40 if pk == "p1" else 140, 120, 200)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, pk))
            raise AssertionError(req.operation)

        app = WorkbenchApp(self.root / "data_indep", backend=ScriptedBackend(handler))
        try:
            work = app.library.create_work("双页独立并行")
            app.chat.save_storyboard(work["id"], spec)
            app.pipeline.start_draw(work["id"], sync=True)
            p1_cand_id = app.get_work_detail(work["id"])["pages"][0]["candidates"][0]["id"]

            phase["barrier_on"] = True
            j1 = app.pipeline.redraw_page(work["id"], "p1", request_id="indep-p1", sync=False)
            j2 = app.pipeline.redraw_page(work["id"], "p2", request_id="indep-p2", sync=False)
            self.assertTrue(both_in_flight.wait(timeout=5.0))

            jobs = app.pipeline.active_jobs(work["id"])
            self.assertEqual([j["id"] for j in jobs], [j1["id"], j2["id"]])
            self.assertEqual((app.pipeline.active_job(work["id"]) or {}).get("id"), j1["id"])
            bp = app.pipeline.busy_pages(work["id"])
            self.assertEqual(set(bp.keys()), {"p1", "p2"})
            self.assertEqual(bp["p1"]["job_id"], j1["id"])
            self.assertEqual(bp["p2"]["job_id"], j2["id"])

            # Same-page revise / check / redraw MUST raise ConflictError
            with self.assertRaises(ConflictError):
                app.pipeline.revise_page(work["id"], "p1", p1_cand_id, note="修改", sync=False)
            with self.assertRaises(ConflictError):
                app.pipeline.check_candidate(work["id"], p1_cand_id, sync=False)
            with self.assertRaises(ConflictError):
                app.pipeline.redraw_page(work["id"], "p1", sync=False)

            release.set()
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
            self.assertEqual(app.pipeline.get_job(j1["id"])["status"], "completed")
            self.assertEqual(app.pipeline.get_job(j2["id"])["status"], "completed")
            detail = app.get_work_detail(work["id"])
            self.assertEqual(len(detail["pages"][0]["candidates"]), 2)
            self.assertEqual(len(detail["pages"][1]["candidates"]), 2)
        finally:
            release.set()
            app.close()

    def test_shared_concurrency_pool_queuing_cancel_queued_and_slot_handoff(self) -> None:
        spec = _sample_spec("共享并发池排队")
        spec["pages"].append({
            "page_key": "p3", "role": "main", "subtitle": "第三页", "page_label": "", "purpose": "排队接力",
            "panels": [{"scene": "第三页场景", "shot_focus": "", "dialogue": [{"speaker": "小图", "text": "排队后自动接力"}], "screen_text": "", "interface_label": "", "diagram": {}}],
        })
        p1_entered = threading.Event()
        p1_release = threading.Event()
        p3_entered = threading.Event()
        state_lock = threading.Lock()
        active_img = {"cur": 0, "peak": 0}
        entered_pages: list[str] = []

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                with state_lock:
                    entered_pages.append(pk)
                    active_img["cur"] += 1
                    active_img["peak"] = max(active_img["peak"], active_img["cur"])
                try:
                    if pk == "p1":
                        p1_entered.set()
                        p1_release.wait(timeout=5.0)
                    elif pk == "p3":
                        p3_entered.set()
                    out = req.work_dir / f"{pk}.png"
                    out.write_bytes(_png_bytes((30, 150, 210)))
                    return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
                finally:
                    with state_lock:
                        active_img["cur"] -= 1
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, pk))
            raise AssertionError(req.operation)

        events: list[tuple[str, dict[str, Any]]] = []
        app = WorkbenchApp(self.root / "data_pool", backend=ScriptedBackend(handler), emit=lambda e, p: events.append((e, p)))
        try:
            app.library.update_settings({"draw_concurrency": 1})
            work = app.library.create_work("共享池排队")
            app.chat.save_storyboard(work["id"], spec)

            j1 = app.pipeline.redraw_page(work["id"], "p1", request_id="pool-p1", sync=False)
            self.assertTrue(p1_entered.wait(timeout=5.0))
            j2 = app.pipeline.redraw_page(work["id"], "p2", request_id="pool-p2", sync=False)
            j3 = app.pipeline.redraw_page(work["id"], "p3", request_id="pool-p3", sync=False)

            self.assertEqual(j2["status"], "queued")
            self.assertEqual(j3["status"], "queued")
            bp = app.pipeline.busy_pages(work["id"])
            self.assertEqual(bp["p1"]["status"], "running")
            self.assertEqual(bp["p2"]["status"], "queued")
            self.assertEqual(bp["p3"]["status"], "queued")

            # Cancel queued j2 independently -> p1 keeps running, p2 never executes image!
            c2 = app.pipeline.cancel_job(j2["id"])
            self.assertEqual(c2["status"], "cancelled")
            # Wait for j2 runner thread to release p2 from busy_pages
            for _ in range(40):
                if "p2" not in app.pipeline.busy_pages(work["id"]):
                    break
                threading.Event().wait(0.05)
            self.assertNotIn("p2", app.pipeline.busy_pages(work["id"]))
            self.assertIn("p1", app.pipeline.busy_pages(work["id"]))
            self.assertIn("p3", app.pipeline.busy_pages(work["id"]))
            self.assertNotIn("p2", entered_pages)

            # Release p1 -> p3 automatically acquires slot, transitions to running, and completes!
            p1_release.set()
            self.assertTrue(p3_entered.wait(timeout=5.0))
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
            self.assertFalse(app.pipeline.is_busy())
            self.assertEqual(active_img["peak"], 1)
            self.assertEqual(app.pipeline.get_job(j1["id"])["status"], "completed")
            self.assertEqual(app.pipeline.get_job(j2["id"])["status"], "cancelled")
            self.assertEqual(app.pipeline.get_job(j3["id"])["status"], "completed")
            self.assertEqual(entered_pages, ["p1", "p3"])
            self.assertTrue(any(ev == "job.progress" and pl.get("job_id") == j3["id"] and pl.get("phase") == "running" for ev, pl in events))
        finally:
            p1_release.set()
            app.close()

    def test_pipeline_forwards_reasoning_effort_and_forces_medium_for_text_read(self) -> None:
        spec = _sample_spec("推理深度测试文案")
        img_seq = {"n": 0}

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                img_seq["n"] += 1
                out = req.work_dir / f"re_{img_seq['n']}.png"
                out.write_bytes(_png_bytes((20 + img_seq["n"] * 30, 100, 180)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, "p1"))
            if req.operation == "review":
                props = (req.output_schema or {}).get("properties") or {}
                if "positive_instruction" in props:
                    return ExecutionResult(text=json.dumps({
                        "diagnosis": "需要微调镜头",
                        "recommended_mode": "revise",
                        "positive_instruction": "微调第1格终端字体清晰度",
                    }, ensure_ascii=False))
                return ExecutionResult(text=_review_json(pass_all=True))
            raise AssertionError(req.operation)

        backend = ScriptedBackend(handler)
        app = WorkbenchApp(self.root / "data_effort", backend=backend)
        try:
            app.library.update_settings({"enable_visual_review": True})
            work = app.library.create_work("流水线推理深度")
            app.chat.save_storyboard(work["id"], spec)

            # 1. Default reasoning_effort='high', draw_reasoning_effort='low': image gets 'low', review gets 'high', text_read gets 'medium'
            j1 = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            self.assertEqual(j1["status"], "completed")
            self.assertEqual(j1["snapshot"]["settings"]["reasoning_effort"], "high")
            self.assertEqual(j1["snapshot"]["settings"]["draw_reasoning_effort"], "low")
            self.assertEqual(
                [(r.operation, r.reasoning_effort) for r in backend.requests],
                [("image", "low"), ("text_read", "medium"), ("review", "high")],
            )

            # 2. Switch global to 'xhigh' and draw_reasoning_effort='' (follow global): image follows 'xhigh', refine & review get 'xhigh', text_read stays 'medium'
            cand_id = app.get_work_detail(work["id"])["pages"][0]["candidates"][0]["id"]
            app.library.update_settings({"reasoning_effort": "xhigh", "draw_reasoning_effort": ""})
            backend.requests.clear()
            j2 = app.pipeline.revise_page(work["id"], "p1", cand_id, note="把屏幕字放大", refine_prompt=True, sync=True)
            self.assertEqual(j2["status"], "completed")
            self.assertEqual(j2["snapshot"]["settings"]["reasoning_effort"], "xhigh")
            self.assertEqual(j2["snapshot"]["settings"]["draw_reasoning_effort"], "")
            self.assertEqual(
                [(r.operation, r.reasoning_effort) for r in backend.requests],
                [("review", "xhigh"), ("image", "xhigh"), ("text_read", "medium"), ("review", "xhigh")],
            )

            # 3. Switch global to 'low' and draw_reasoning_effort='medium'; invalidate text_check via storyboard edit: check_candidate sends 'medium' for text_read and 'low' for deep review
            app.library.update_settings({"reasoning_effort": "low", "draw_reasoning_effort": "medium"})
            app.chat.save_storyboard(work["id"], _sample_spec("变更后文案触发重检"))
            backend.requests.clear()
            j3 = app.pipeline.check_candidate(work["id"], cand_id, deep_review=True, sync=True)
            self.assertEqual(j3["status"], "completed")
            self.assertEqual(j3["snapshot"]["settings"]["reasoning_effort"], "low")
            self.assertEqual(j3["snapshot"]["settings"]["draw_reasoning_effort"], "medium")
            self.assertEqual(
                [(r.operation, r.reasoning_effort) for r in backend.requests],
                [("text_read", "medium"), ("review", "low")],
            )
        finally:
            app.close()

    def test_batch_draw_per_page_immediate_release_stage_progress_and_page_errors(self) -> None:
        spec = _sample_spec("阶段进度与即时解锁")
        spec["pages"].append({
            "page_key": "p3", "role": "main", "subtitle": "第三页", "page_label": "", "purpose": "阻塞页",
            "panels": [{"scene": "第三页场景", "shot_focus": "", "dialogue": [{"speaker": "小图", "text": "第三页最后完成"}], "screen_text": "", "interface_label": "", "diagram": {}}],
        })
        p3_entered = threading.Event()
        p3_release = threading.Event()
        p1_repaired = {"done": False}
        p2_fail_once = {"flag": True}
        events: list[tuple[str, dict[str, Any]]] = []
        ev_lock = threading.Lock()

        def emit(ev: str, pl: dict[str, Any]) -> None:
            with ev_lock:
                events.append((ev, pl))

        def handler(req: ExecutionRequest, on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                on_event({"type": "progress", "phase": "thinking", "message": "正在分析要求并规划步骤…"})
                if pk == "p2" and p2_fail_once["flag"]:
                    p2_fail_once["flag"] = False
                    raise ExecutionError("p2 触发临时超时", "timeout", uncertain=False, image_attempts=1)
                if pk == "p3":
                    p3_entered.set()
                    p3_release.wait(timeout=5.0)
                out = req.work_dir / f"{pk}_{'r' if p1_repaired['done'] else 'i'}.png"
                out.write_bytes(_png_bytes((50 if pk == "p1" else 90 if pk == "p2" else 130, 120, 200)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                on_event({"type": "progress", "phase": "thinking", "message": "正在分析要求并规划步骤…"})
                if pk == "p1" and not p1_repaired["done"]:
                    p1_repaired["done"] = True
                    # Introduce a confirmed typo on first draw to trigger auto-repair stage
                    blocks = json.loads(_blind_blocks_from_spec(spec, "p1"))
                    for b in blocks["blocks"]:
                        if b["text"] == "阶段进度与即时解锁":
                            b["text"] = "阶段进度与错字"
                    return ExecutionResult(text=json.dumps(blocks, ensure_ascii=False))
                return ExecutionResult(text=_blind_blocks_from_spec(spec, pk))
            if req.operation == "review":
                on_event({"type": "progress", "phase": "thinking", "message": "正在分析要求并规划步骤…"})
                return ExecutionResult(text=_review_json(pass_all=True))
            raise AssertionError(req.operation)

        app = WorkbenchApp(self.root / "data_release", backend=ScriptedBackend(handler), emit=emit)
        try:
            app.library.update_settings({"enable_visual_review": True, "enable_auto_repair": True, "draw_concurrency": 3})
            work = app.library.create_work("批绘即时解锁")
            app.chat.save_storyboard(work["id"], spec)

            batch = app.pipeline.start_draw(work["id"], sync=False)
            self.assertTrue(p3_entered.wait(timeout=5.0))

            # Wait for p1 (done) and p2 (failed) to be released while p3 is still blocked
            for _ in range(100):
                bp = app.pipeline.busy_pages(work["id"])
                if "p1" not in bp and "p2" not in bp and "p3" in bp:
                    break
                threading.Event().wait(0.05)
            bp = app.pipeline.busy_pages(work["id"])
            self.assertNotIn("p1", bp)
            self.assertNotIn("p2", bp)
            self.assertIn("p3", bp)
            self.assertEqual(bp["p3"]["status"], "running")
            self.assertEqual(bp["p3"]["stage"], "image")
            self.assertEqual(bp["p3"]["message"], "正在构思画面与分格布局…")

            # Immediately invoke check_candidate on p1 and redraw_page on p2 while p3 is still running!
            p1_cand_id = app.get_work_detail(work["id"])["pages"][0]["candidates"][-1]["id"]
            chk_job = app.pipeline.check_candidate(work["id"], p1_cand_id, deep_review=True, sync=True)
            self.assertEqual(chk_job["status"], "completed")
            red_job = app.pipeline.redraw_page(work["id"], "p2", sync=True)
            self.assertEqual(red_job["status"], "completed")

            # Now let p3 finish
            p3_release.set()
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
            self.assertEqual(app.pipeline.busy_pages(work["id"]), {})

            with ev_lock:
                ev_copy = list(events)
            # Verify page_done & page_failed (with error_detail/category) & job.finished.page_errors
            p1_done = [pl for ev, pl in ev_copy if ev == "job.progress" and pl.get("job_id") == batch["id"] and pl.get("page_key") == "p1" and pl.get("phase") == "page_done"]
            p2_fail = [pl for ev, pl in ev_copy if ev == "job.progress" and pl.get("job_id") == batch["id"] and pl.get("page_key") == "p2" and pl.get("phase") == "page_failed"]
            self.assertEqual(len(p1_done), 1)
            self.assertEqual(len(p2_fail), 1)
            self.assertEqual(p2_fail[0]["error_category"], "timeout")
            self.assertIn("错误类型：timeout", p2_fail[0]["error_detail"])

            fin = [pl for ev, pl in ev_copy if ev == "job.finished" and pl.get("job_id") == batch["id"]]
            self.assertEqual(len(fin), 1)
            self.assertIn("p2", fin[0]["page_errors"])
            self.assertIn("临时超时", fin[0]["page_errors"]["p2"]["message"])
            self.assertIn("错误类型：timeout", fin[0]["page_errors"]["p2"]["detail"])

            # Verify stage progress events (image/text_read/review/repair) and thinking rewrite + repair stage preservation
            p1_progs = [pl for ev, pl in ev_copy if ev == "job.progress" and pl.get("job_id") == batch["id"] and pl.get("page_key") == "p1"]
            stages = [pl["stage"] for pl in p1_progs]
            for expected_stage in ("image", "text_read", "review", "repair", "done"):
                self.assertIn(expected_stage, stages)
            self.assertFalse(any(pl.get("message") == "正在分析要求并规划步骤…" for pl in p1_progs))
            self.assertTrue(any(pl.get("stage") == "repair" and pl.get("phase") == "thinking" and pl.get("message") == "正在构思画面与分格布局…" for pl in p1_progs))
            self.assertTrue(any(pl.get("stage") == "text_read" and pl.get("phase") == "thinking" and pl.get("message") == "正在逐处盲读画面文字…" for pl in p1_progs))
            self.assertTrue(any(pl.get("stage") == "review" and pl.get("phase") == "thinking" and pl.get("message") == "正在对照分镜执行 5 维视觉复核…" for pl in p1_progs))

            # Verify check_candidate progress events
            chk_progs = [pl for ev, pl in ev_copy if ev == "job.progress" and pl.get("job_id") == chk_job["id"]]
            self.assertTrue(any(pl.get("stage") == "text_read" and pl.get("phase") == "checking" for pl in chk_progs))
            self.assertTrue(any(pl.get("stage") == "review" and pl.get("phase") == "reviewing" for pl in chk_progs))
        finally:
            p3_release.set()
            app.close()

    def test_four_page_batch_marks_fourth_page_queued_individually(self) -> None:
        spec = _sample_spec("四页并发排队")
        for idx in (3, 4):
            spec["pages"].append({
                "page_key": f"p{idx}", "role": "main", "subtitle": f"第{idx}页", "page_label": "", "purpose": f"第{idx}页",
                "panels": [{"scene": f"场景{idx}", "shot_focus": "", "dialogue": [{"speaker": "小图", "text": f"第{idx}页台词"}], "screen_text": "", "interface_label": "", "diagram": {}}],
            })
        three_running = threading.Event()
        release = threading.Event()
        lock = threading.Lock()
        in_flight: set[str] = set()

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                with lock:
                    in_flight.add(pk)
                    if len(in_flight) == 3:
                        three_running.set()
                release.wait(timeout=5.0)
                out = req.work_dir / f"{pk}.png"
                out.write_bytes(_png_bytes((70, 130, 190)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, pk))
            raise AssertionError(req.operation)

        app = WorkbenchApp(self.root / "data_q4", backend=ScriptedBackend(handler))
        try:
            app.library.update_settings({"draw_concurrency": 3})
            work = app.library.create_work("四页批绘排队状态")
            app.chat.save_storyboard(work["id"], spec)

            app.pipeline.start_draw(work["id"], sync=False)
            self.assertTrue(three_running.wait(timeout=5.0))

            queued_seen = False
            for _ in range(80):
                bp = app.pipeline.busy_pages(work["id"])
                running_pks = [pk for pk, info in bp.items() if info["status"] == "running"]
                queued_pks = [pk for pk, info in bp.items() if info["status"] == "queued"]
                if len(running_pks) == 3 and len(queued_pks) == 1:
                    queued_seen = True
                    self.assertEqual(bp[queued_pks[0]]["stage"], "queue")
                    break
                threading.Event().wait(0.025)
            self.assertTrue(queued_seen, f"expected 3 running + 1 queued, got {app.pipeline.busy_pages(work['id'])}")

            release.set()
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
            self.assertEqual(app.pipeline.busy_pages(work["id"]), {})
        finally:
            release.set()
            app.close()

    def test_zero_attempt_no_image_vs_triggered_no_image_and_skipped_uncertain_release(self) -> None:
        spec = _sample_spec("零出图区分")
        mode = {"p1": "zero_attempt", "block_p2": False}
        p2_entered = threading.Event()
        p2_release = threading.Event()

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                if pk == "p1":
                    if mode["p1"] == "zero_attempt":
                        return ExecutionResult(text="我先确认一下您的分镜细节，本轮暂未调用绘图。", artifacts=[], capabilities=set(), image_attempts=0, image_pending=False)
                    if mode["p1"] == "triggered_no_artifact":
                        return ExecutionResult(text="已绘图但文件丢失", artifacts=[], capabilities={"image"}, image_attempts=1, image_pending=False)
                if pk == "p2" and mode["block_p2"]:
                    p2_entered.set()
                    p2_release.wait(timeout=5.0)
                out = req.work_dir / f"{pk}.png"
                out.write_bytes(_png_bytes((60, 140, 180)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, pk))
            raise AssertionError(req.operation)

        app = WorkbenchApp(self.root / "data_zero", backend=ScriptedBackend(handler))
        try:
            work = app.library.create_work("零次出图与跳过解锁")
            app.chat.save_storyboard(work["id"], spec)

            # 1. Zero image_attempts + empty artifacts -> status='failed', image_attempts=0, uncertain=0, snippet in error
            j1 = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            self.assertEqual(j1["status"], "failed")
            self.assertIn("助手本轮未调用绘图工具", j1["error"])
            self.assertIn("我先确认一下您的分镜细节", j1["error"])
            row1 = app.db.query_one("SELECT status, image_attempts, uncertain FROM calls WHERE job_id=? AND stage='image'", (j1["id"],))
            self.assertEqual((row1["status"], row1["image_attempts"], row1["uncertain"]), ("failed", 0, 0))
            stats1 = app.pipeline.page_call_stats(work["id"])
            self.assertEqual(stats1["p1"], {"image_attempts": 0, "has_uncertain": False})

            # Subsequent batch draw MUST NOT skip p1 because uncertain=0
            mode["p1"] = "triggered_no_artifact"
            j2 = app.pipeline.start_draw(work["id"], page_keys=["p1"], sync=True)
            self.assertEqual(j2["status"], "failed")
            self.assertIn("绘图完成但未返回可保存的图片", j2["error"])
            row2 = app.db.query_one("SELECT status, image_attempts, uncertain FROM calls WHERE job_id=? AND stage='image'", (j2["id"],))
            self.assertEqual((row2["status"], row2["image_attempts"], row2["uncertain"]), ("uncertain", 1, 1))
            stats2 = app.pipeline.page_call_stats(work["id"])
            self.assertEqual(stats2["p1"], {"image_attempts": 1, "has_uncertain": True})

            # 2. Now p1 is uncertain=1; batch draw [p1, p2] skips p1 and releases p1 immediately while p2 is still running
            mode["block_p2"] = True
            app.pipeline.start_draw(work["id"], page_keys=["p1", "p2"], sync=False)
            self.assertTrue(p2_entered.wait(timeout=5.0))
            bp = app.pipeline.busy_pages(work["id"])
            self.assertNotIn("p1", bp)
            self.assertIn("p2", bp)

            p2_release.set()
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
        finally:
            p2_release.set()
            app.close()

    def test_adopt_candidates_atomic_batch_and_fail_closed(self) -> None:
        spec = _sample_spec("批量采用测试")
        n_img = {"n": 0}
        h_lock = threading.Lock()

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                with h_lock:
                    n_img["n"] += 1
                    n = n_img["n"]
                out = req.work_dir / f"{pk}_{n}.png"
                out.write_bytes(_png_bytes((n * 35 % 255, 90, 170)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, pk))
            raise AssertionError(req.operation)

        events: list[tuple[str, dict[str, Any]]] = []
        app = WorkbenchApp(self.root / "data_adopt_all", backend=ScriptedBackend(handler), emit=lambda e, p: events.append((e, p)))
        try:
            work = app.library.create_work("批量采用原子性")
            wid = work["id"]
            app.chat.save_storyboard(wid, spec)
            # Initial draw creates & auto-adopts v1 for p1 and p2
            app.pipeline.start_draw(wid, sync=True)
            d1 = app.get_work_detail(wid)
            old_p1 = d1["pages"][0]["adopted_candidate_id"]
            old_p2 = d1["pages"][1]["adopted_candidate_id"]
            self.assertIsNotNone(old_p1)
            self.assertIsNotNone(old_p2)

            # Redraw both pages -> new candidates v2 are NOT auto-adopted
            app.pipeline.redraw_page(wid, "p1", sync=True)
            app.pipeline.redraw_page(wid, "p2", sync=True)
            d2 = app.get_work_detail(wid)
            new_p1 = d2["pages"][0]["candidates"][0]["id"]
            new_p2 = d2["pages"][1]["candidates"][0]["id"]
            self.assertNotEqual(new_p1, old_p1)
            self.assertNotEqual(new_p2, old_p2)
            self.assertEqual(d2["pages"][0]["adopted_candidate_id"], old_p1)
            self.assertEqual(d2["pages"][1]["adopted_candidate_id"], old_p2)

            # Validation failures fail closed with ZERO partial updates
            for bad_items in (
                [],
                "not-a-list",
                [{"page_key": "p1", "candidate_id": new_p1}] * 21,
                ["bad-item"],
                [{"page_key": "", "candidate_id": new_p1}],
                [{"page_key": "p1", "candidate_id": "  "}],
                [{"page_key": "p1", "candidate_id": new_p1}, {"page_key": "p1", "candidate_id": old_p1}],
            ):
                with self.assertRaises(ValueError):
                    app.pipeline.adopt_candidates(wid, bad_items)  # type: ignore[arg-type]

            with self.assertRaises(NotFoundError):
                app.pipeline.adopt_candidates("missing-work", [{"page_key": "p1", "candidate_id": new_p1}])
            # First item valid, second item missing / mismatched page_key -> atomic fail-closed
            with self.assertRaises(NotFoundError):
                app.pipeline.adopt_candidates(wid, [
                    {"page_key": "p1", "candidate_id": new_p1},
                    {"page_key": "p2", "candidate_id": "no-such-cand"},
                ])
            with self.assertRaises(NotFoundError):
                app.pipeline.adopt_candidates(wid, [
                    {"page_key": "p1", "candidate_id": new_p1},
                    {"page_key": "p2", "candidate_id": new_p1},
                ])
            # Tampered second candidate image -> ValueError, first page remains old_p1
            p2_path = app.db.safe_path(d2["pages"][1]["candidates"][0]["image_path"])
            orig_p2_bytes = p2_path.read_bytes()
            p2_path.write_bytes(b"corrupted-p2")
            try:
                with self.assertRaisesRegex(ValueError, "校验失败"):
                    app.pipeline.adopt_candidates(wid, [
                        {"page_key": "p1", "candidate_id": new_p1},
                        {"page_key": "p2", "candidate_id": new_p2},
                    ])
            finally:
                p2_path.write_bytes(orig_p2_bytes)

            # Missing page row for second item -> NotFoundError, first page remains old_p1
            p2_row = app.db.query_one("SELECT * FROM pages WHERE work_id=? AND page_key='p2'", (wid,))
            assert p2_row is not None
            with app.db.transaction():
                app.db.execute("DELETE FROM pages WHERE work_id=? AND page_key='p2'", (wid,))
            try:
                with self.assertRaises(NotFoundError):
                    app.pipeline.adopt_candidates(wid, [
                        {"page_key": "p1", "candidate_id": new_p1},
                        {"page_key": "p2", "candidate_id": new_p2},
                    ])
            finally:
                with app.db.transaction():
                    app.db.execute(
                        "INSERT INTO pages(id, work_id, page_key, role, sort_order, adopted_candidate_id, adopted_at) VALUES(?,?,?,?,?,?,?)",
                        (p2_row["id"], wid, "p2", p2_row["role"], p2_row["sort_order"], p2_row["adopted_candidate_id"], p2_row["adopted_at"]),
                    )

            d_unchanged = app.get_work_detail(wid)
            self.assertEqual(d_unchanged["pages"][0]["adopted_candidate_id"], old_p1)
            self.assertEqual(d_unchanged["pages"][1]["adopted_candidate_id"], old_p2)

            # Valid atomic batch adopt updates both pages and emits one page.adopted event
            events.clear()
            res = app.pipeline.adopt_candidates(wid, [
                {"page_key": "p1", "candidate_id": new_p1},
                {"page_key": "p2", "candidate_id": new_p2},
            ])
            self.assertEqual(res["work_id"], wid)
            self.assertEqual(res["count"], 2)
            self.assertEqual(len(res["adopted"]), 2)
            self.assertEqual(res["adopted"][0]["page_key"], "p1")
            self.assertEqual(res["adopted"][0]["adopted_candidate_id"], new_p1)
            self.assertEqual(res["adopted"][1]["page_key"], "p2")
            self.assertEqual(res["adopted"][1]["adopted_candidate_id"], new_p2)
            self.assertEqual(res["adopted"][0]["adopted_at"], res["adopted"][1]["adopted_at"])
            adopted_evs = [pl for ev, pl in events if ev == "page.adopted"]
            self.assertEqual(len(adopted_evs), 1)
            self.assertEqual(adopted_evs[0], res)

            d_after = app.get_work_detail(wid)
            self.assertEqual(d_after["pages"][0]["adopted_candidate_id"], new_p1)
            self.assertEqual(d_after["pages"][1]["adopted_candidate_id"], new_p2)
        finally:
            app.close()

    def test_eight_page_progressive_story_full_lifecycle_and_export(self) -> None:
        spec_v1 = _eight_page_charging_spec()
        spec_v2 = json.loads(json.dumps(spec_v1, ensure_ascii=False))
        spec_v2["pages"][4]["panels"][0]["dialogue"][0]["text"] = "大电流硬塞会在负极表面析出锂枝晶并迅速升温。"
        active_spec = {"val": spec_v1}
        img_seq = {"n": 0}
        lock = threading.Lock()

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                with lock:
                    img_seq["n"] += 1
                    n = img_seq["n"]
                out = req.work_dir / f"{pk}_{n}.png"
                out.write_bytes(_png_bytes((n * 23 % 255, (n * 41) % 255, 190)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(active_spec["val"], pk))
            if req.operation == "publication":
                return ExecutionResult(text=json.dumps({
                    "titles": [
                        {"angle": "日常反差", "text": "手机充到 80% 突然变慢，其实是在救电池"},
                        {"angle": "反常识追问", "text": "为什么最后 20% 电量总要多等半小时？"},
                    ],
                    "bodies": [
                        {"angle": "日常反差", "text": "前 80% 像开进空停车场，后面 20% 必须恒压慢停，这才是电池耐用的关键。"},
                    ],
                    "hashtags": [{"text": "#快充原理 #知识漫画 #数码科普"}],
                }, ensure_ascii=False))
            raise AssertionError(f"Unexpected op: {req.operation}")

        backend = ScriptedBackend(handler)
        data_dir = self.root / "data_case3_8pages"
        app1 = WorkbenchApp(data_dir, backend=backend)
        try:
            work = app1.library.create_work("快充为什么到80%变慢")
            wid = work["id"]
            sb1 = app1.chat.save_storyboard(wid, spec_v1)
            self.assertEqual(sb1["revision"], 1)
            self.assertEqual(len(sb1["spec"]["pages"]), 8)
            self.assertEqual(sb1["page_marks"], {f"p{i}": f"{i}/8" for i in range(1, 9)})
        finally:
            app1.close()

        # Simulate restart and verify all 8 pages recover cleanly without 6-page truncation
        app2 = WorkbenchApp(data_dir, backend=backend)
        try:
            recovered = app2.get_work_detail(wid)
            self.assertEqual([p["page_key"] for p in recovered["pages"]], [f"p{i}" for i in range(1, 9)])
            self.assertEqual([p["display_mark"] for p in recovered["pages"]], [f"{i}/8" for i in range(1, 9)])

            # Batch draw all 8 pages
            draw_job = app2.pipeline.start_draw(wid, request_id="draw-all-8", sync=True)
            self.assertEqual(draw_job["status"], "completed")
            self.assertEqual(sum(1 for r in backend.requests if r.operation == "image"), 8)

            d_drawn = app2.get_work_detail(wid)
            self.assertEqual(len(d_drawn["pages"]), 8)
            for idx, page in enumerate(d_drawn["pages"], 1):
                self.assertEqual(page["page_key"], f"p{idx}")
                self.assertEqual(page["display_mark"], f"{idx}/8")
                self.assertIsNotNone(page["adopted_candidate_id"])
                self.assertFalse(page["stale"])
                self.assertTrue(page["has_current_candidate"])

            # Edit page 5, redraw only page 5, and adopt the new candidate
            old_p5_cand = d_drawn["pages"][4]["adopted_candidate_id"]
            active_spec["val"] = spec_v2
            sb2 = app2.chat.save_storyboard(wid, spec_v2)
            self.assertEqual(sb2["stale_pages"], ["p5"])
            redraw_job = app2.pipeline.redraw_page(wid, "p5", sync=True)
            self.assertEqual(redraw_job["status"], "completed")

            d_after_p5 = app2.get_work_detail(wid)
            p5_page = d_after_p5["pages"][4]
            self.assertEqual(len(p5_page["candidates"]), 2)
            new_p5_cand = p5_page["candidates"][0]["id"]
            self.assertNotEqual(new_p5_cand, old_p5_cand)
            # Explicit redraw does not auto-adopt; adopt new p5 candidate manually
            self.assertEqual(p5_page["adopted_candidate_id"], old_p5_cand)
            app2.pipeline.adopt_candidate(wid, "p5", new_p5_cand)

            # Generate & select publication copy, then export ZIP and verify all 8 pages are intact
            pub = app2.chat.generate_publication(wid)
            app2.chat.select_publication(wid, {
                "title_id": pub["titles"][0]["id"],
                "body_id": pub["bodies"][0]["id"],
                "hashtag_id": pub["hashtags"][0]["id"],
            })
            fp = app2.get_work_detail(wid)["export_fingerprint"]
            zip_bytes, zip_name = app2.export.export_zip(wid, expected_fingerprint=fp)
            self.assertTrue(zip_name.endswith("-comic.zip"))
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                names = set(zf.namelist())
                expected_pngs = {f"pages/{i:02d}_p{i}.png" for i in range(1, 9)}
                self.assertTrue(expected_pngs <= names, f"Missing pages in ZIP: {expected_pngs - names}")
                report = json.loads(zf.read("report.json").decode("utf-8"))
                self.assertEqual(len(report["pages"]), 8)
                self.assertEqual([p["page_key"] for p in report["pages"]], [f"p{i}" for i in range(1, 9)])
                self.assertEqual([p["page_mark"] for p in report["pages"]], [f"{i}/8" for i in range(1, 9)])
                self.assertEqual(report["pages"][4]["candidate_id"], new_p5_cand)
                sb_md = zf.read("storyboard.md").decode("utf-8")
                self.assertIn("半小时充了快六十格", sb_md)
                self.assertIn("大电流硬塞会在负极表面析出锂枝晶", sb_md)
                self.assertIn("短途补电充到八成最快", sb_md)
                pub_md = zf.read("publication.md").decode("utf-8")
                self.assertIn("手机充到 80% 突然变慢，其实是在救电池", pub_md)
        finally:
            app2.close()

    def test_eight_page_single_line_edit_isolates_page4_and_preserves_history(self) -> None:
        spec_v1 = _eight_page_charging_spec("电芯电压快顶到上限，必须降流保安全。")
        spec_v2 = _eight_page_charging_spec("电压接近 4.4V 上限时，芯片会切到恒压慢充护芯。")
        active_spec = {"val": spec_v1}
        drawn_pages: list[str] = []
        img_seq = {"n": 0}
        lock = threading.Lock()

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                with lock:
                    img_seq["n"] += 1
                    n = img_seq["n"]
                    drawn_pages.append(pk)
                out = req.work_dir / f"{pk}_{n}.png"
                out.write_bytes(_png_bytes((n * 29 % 255, (n * 53) % 255, 140)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(active_spec["val"], pk))
            raise AssertionError(f"Unexpected op: {req.operation}")

        backend = ScriptedBackend(handler)
        app = WorkbenchApp(self.root / "data_case4_isolate_p4", backend=backend)
        try:
            work = app.library.create_work("局部修改第4页隔离")
            wid = work["id"]
            app.chat.save_storyboard(wid, spec_v1)

            # Initial draw of all 8 pages
            j1 = app.pipeline.start_draw(wid, request_id="case4-init-8", sync=True)
            self.assertEqual(j1["status"], "completed")
            self.assertEqual(len(drawn_pages), 8)

            d_before = app.get_work_detail(wid)
            adopted_before = {p["page_key"]: p["adopted_candidate_id"] for p in d_before["pages"]}
            self.assertTrue(all(adopted_before.values()))
            p4_old_cand_id = adopted_before["p4"]
            p4_old_bytes, _, _ = app.pipeline.read_candidate_image(wid, p4_old_cand_id)

            # Modify ONLY one line of dialogue on page 4
            active_spec["val"] = spec_v2
            sb_updated = app.chat.save_storyboard(wid, spec_v2)
            self.assertEqual(sb_updated["stale_pages"], ["p4"])

            d_stale = app.get_work_detail(wid)
            for page in d_stale["pages"]:
                pk = page["page_key"]
                if pk == "p4":
                    self.assertTrue(page["stale"])
                    self.assertFalse(page["has_current_candidate"])
                    self.assertEqual(page["adopted_candidate_id"], p4_old_cand_id)
                else:
                    self.assertFalse(page["stale"], f"{pk} must not become stale")
                    self.assertTrue(page["has_current_candidate"], f"{pk} must keep current candidate")
                    self.assertEqual(page["adopted_candidate_id"], adopted_before[pk])

            # Default batch draw (no page_keys) MUST redraw ONLY p4
            drawn_pages.clear()
            j2 = app.pipeline.start_draw(wid, request_id="case4-redraw-stale", sync=True)
            self.assertEqual(j2["status"], "completed")
            self.assertEqual(j2["snapshot"]["page_keys"], ["p4"])
            self.assertEqual(drawn_pages, ["p4"])

            d_after = app.get_work_detail(wid)
            p4_new_cand_id = ""
            for page in d_after["pages"]:
                pk = page["page_key"]
                if pk == "p4":
                    # New candidate exists for updated manuscript, while old adopted version is preserved without silent overwrite
                    self.assertTrue(page["stale"])
                    self.assertTrue(page["has_current_candidate"])
                    self.assertEqual(len(page["candidates"]), 2)
                    cand_ids = [c["id"] for c in page["candidates"]]
                    self.assertIn(p4_old_cand_id, cand_ids)
                    p4_new_cand_id = page["candidates"][0]["id"]
                    self.assertNotEqual(p4_new_cand_id, p4_old_cand_id)
                    self.assertEqual(page["adopted_candidate_id"], p4_old_cand_id)
                    # Native redraw produces a fresh image while historical adopted version remains intact
                    p4_old_still, _, _ = app.pipeline.read_candidate_image(wid, p4_old_cand_id)
                    p4_new_bytes, _, _ = app.pipeline.read_candidate_image(wid, p4_new_cand_id)
                    self.assertEqual(p4_old_still, p4_old_bytes)
                    self.assertNotEqual(p4_new_bytes, p4_old_bytes)
                else:
                    self.assertFalse(page["stale"])
                    self.assertTrue(page["has_current_candidate"])
                    self.assertEqual(len(page["candidates"]), 1)
                    self.assertEqual(page["adopted_candidate_id"], adopted_before[pk])

            # After user reviews and explicitly adopts new p4 candidate, p4 clears stale while keeping history
            app.pipeline.adopt_candidate(wid, "p4", p4_new_cand_id)
            d_final = app.get_work_detail(wid)
            p4_final = d_final["pages"][3]
            self.assertFalse(p4_final["stale"])
            self.assertEqual(p4_final["adopted_candidate_id"], p4_new_cand_id)
            self.assertEqual(len(p4_final["candidates"]), 2)
            self.assertIn(p4_old_cand_id, [c["id"] for c in p4_final["candidates"]])
        finally:
            app.close()

    def test_snapshot_freezes_craft_rules_across_mid_flight_settings_edit(self) -> None:
        spec = _sample_spec()
        draw_prompts: list[str] = []
        review_prompts: list[str] = []
        img_started = threading.Event()
        img_gate = threading.Event()

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            if req.operation == "image":
                draw_prompts.append(req.prompt)
                img_started.set()
                img_gate.wait(timeout=5.0)
                out = req.work_dir / "frozen.png"
                out.write_bytes(_png_bytes((60, 120, 180)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                return ExecutionResult(text=_blind_blocks_from_spec(spec, req.work_dir.name))
            if req.operation == "review":
                review_prompts.append(req.prompt)
                return ExecutionResult(text=json.dumps({
                    "verdict": "pass",
                    "summary": "ok",
                    "dimensions": {
                        "meaning": {"status": "pass", "detail": "ok"},
                        "reference": {"status": "pass", "detail": "ok"},
                        "composition": {"status": "pass", "detail": "ok"},
                        "intent": {"status": "pass", "detail": "ok"},
                        "clarity": {"status": "pass", "detail": "ok"},
                    },
                    "issues": [],
                }, ensure_ascii=False))
            raise AssertionError(f"Unexpected op: {req.operation}")

        app = WorkbenchApp(self.root / "data_craft_snapshot", backend=ScriptedBackend(handler))
        try:
            s0 = app.library.get_settings()
            app.library.update_settings({
                "revision": s0["revision"],
                "enable_visual_review": True,
                "craft_rules": [
                    *s0["craft_rules"],
                    {"id": "snap_draw_rule", "title": "快照绘图规则A", "scope": "storyboard_draw", "enabled": True, "builtin": False, "source": "manual", "content": "必须保留最初的绘图标注。"},
                    {"id": "snap_rev_rule", "title": "快照复核规则A", "scope": "review", "enabled": True, "builtin": False, "source": "manual", "content": "必须保留最初的复核标注。"},
                ],
            })
            work = app.library.create_work("规则快照冻结")
            wid = work["id"]
            app.chat.save_storyboard(wid, spec)
            job = app.pipeline.start_draw(wid, page_keys=["p1"], request_id="snap-rule-1")
            self.assertTrue(img_started.wait(timeout=3.0))
            # Mutate global rules mid-flight while image drawing is running
            s1 = app.library.get_settings()
            app.library.update_settings({
                "revision": s1["revision"],
                "craft_rules": [
                    {"id": "late_rule", "title": "中途新增规则B", "scope": "all", "enabled": True, "builtin": False, "source": "manual", "content": "不应污染已启动任务。"},
                ],
            })
            img_gate.set()
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
            done_job = app.pipeline.get_job(job["id"])
            self.assertEqual(done_job["status"], "completed")
            snap = done_job["snapshot"]
            self.assertIn("snap_draw_rule", {r["id"] for r in snap["craft_rules_draw"]})
            self.assertIn("snap_rev_rule", {r["id"] for r in snap["craft_rules_review"]})
            self.assertNotIn("late_rule", {r["id"] for r in snap["craft_rules_review"]})
            self.assertIn("快照绘图规则A", draw_prompts[0])
            self.assertNotIn("中途新增规则B", draw_prompts[0])
            self.assertIn("快照复核规则A", review_prompts[0])
            self.assertNotIn("中途新增规则B", review_prompts[0])
        finally:
            img_gate.set()
            app.close()

    def test_concurrency_slot_decoupled_image_releases_before_text_check(self) -> None:
        spec = _sample_spec("槽位解耦")
        p1_checking = threading.Event()
        p2_drawing = threading.Event()
        release_p1_check = threading.Event()

        def handler(req: ExecutionRequest, _on_event: Callable[[dict[str, Any]], None]) -> ExecutionResult:
            pk = req.work_dir.name
            if req.operation == "image":
                if pk == "p2":
                    p2_drawing.set()
                out = req.work_dir / f"{pk}.png"
                out.write_bytes(_png_bytes((90, 140, 200)))
                return ExecutionResult(text="ok", artifacts=[out], capabilities={"image"}, image_attempts=1)
            if req.operation == "text_read":
                if pk == "p1":
                    p1_checking.set()
                    release_p1_check.wait(timeout=5.0)
                return ExecutionResult(text=_blind_blocks_from_spec(spec, pk))
            raise AssertionError(req.operation)

        app = WorkbenchApp(self.root / "data_slot_decouple", backend=ScriptedBackend(handler))
        try:
            app.library.update_settings({"draw_concurrency": 1})
            work = app.library.create_work("槽位解耦测试")
            app.chat.save_storyboard(work["id"], spec)
            app.pipeline.start_draw(work["id"], page_keys=["p1", "p2"], sync=False)
            self.assertTrue(p1_checking.wait(timeout=3.0), "p1 never entered text_read")
            # With concurrency=1, p2 MUST enter image while p1 is still blocked inside text_read!
            self.assertTrue(p2_drawing.wait(timeout=3.0), "p2 waited behind p1 text_read instead of reusing freed image slot")
            release_p1_check.set()
            self.assertTrue(app.pipeline.wait_active(timeout=5.0))
        finally:
            release_p1_check.set()
            app.close()

    def test_ast_import_dag_and_line_limits(self) -> None:
        pipe_path = PKG_ROOT / "comic_workbench" / "pipeline.py"
        app_path = PKG_ROOT / "comic_workbench" / "app.py"
        pipe_lines = len(pipe_path.read_text(encoding="utf-8").splitlines())
        app_lines = len(app_path.read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(pipe_lines, 720, f"pipeline.py exceeds 720 lines: {pipe_lines}")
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
