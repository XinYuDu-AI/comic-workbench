"""Stage 6 HTTP REST + SSE + entrypoint + legacy-removal verification suite."""

from __future__ import annotations

import ast
import base64
import http.client
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from comic_workbench import cli, runtime
from comic_workbench import server as srv
from comic_workbench.app import WorkbenchApp
from comic_workbench.backend import (
    ExecutionBackend,
    ExecutionRequest,
    ExecutionResult,
)
from comic_workbench.server import WorkbenchServer
from comic_workbench.sse import SSEHub

EXPECTED_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'"
)
DELETED_LEGACY_MODULES = frozenset({
    "adoption",
    "art",
    "assessment",
    "codex_backend",
    "comic_content",
    "contracts",
    "creative",
    "execution",
    "http",
    "manuscript",
    "precise_layout",
    "production",
    "project",
    "project_creation",
    "rendering",
    "store",
    "studio_http",
    "versions",
    "visual",
    "visual_components",
    "workbench",
})


def make_png_bytes(color: tuple[int, int, int] = (40, 120, 210)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return buf.getvalue()


def sample_storyboard(title: str = "HTTP 测试漫画") -> dict[str, Any]:
    return {
        "title": title,
        "subtitle": "副标题",
        "footer": "页脚",
        "core_question": "HTTP 与 SSE 如何协作？",
        "art_direction": "干净的现代知识漫画风格",
        "characters": [{"name": "小蓝", "appearance": "蓝色连帽衫程序员"}],
        "pages": [
            {
                "page_key": "page-1",
                "role": "main",
                "subtitle": "",
                "page_label": "",
                "purpose": "演示请求与推送",
                "panels": [
                    {
                        "scene": "办公桌前盯着终端",
                        "shot_focus": "近景",
                        "dialogue": [{"speaker": "小蓝", "text": "连接成功！"}],
                        "interface_label": "状态栏",
                        "screen_text": "200 OK",
                        "diagram": {"rows": [{"items": ["请求", "响应"]}]},
                    }
                ],
            }
        ],
    }


class FakeHTTPBackend(ExecutionBackend):
    """Deterministic fake backend supporting chat deltas, draw, check, review, and gates."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.image_counter = 0
        self.block_image_event: threading.Event | None = None
        self.image_started_event: threading.Event | None = None
        self.interaction_mode = False
        self.interaction_gate: threading.Event | None = None
        self.interaction_answer: dict[str, Any] | None = None
        self.cancelled_tasks: set[str] = set()
        self.text_read_mismatch = False
        self.block_review_event: threading.Event | None = None
        self.review_started_event: threading.Event | None = None
        self.block_discussion_event: threading.Event | None = None
        self.discussion_started_event: threading.Event | None = None
        self.last_work_review_images: tuple[Path, ...] = ()

    def probe(self) -> dict[str, Any]:
        return {
            "available": True,
            "backend": "fake",
            "logged_in": True,
            "summary": "Fake backend ready",
            "image_capability": "verified",
        }

    def start(self, request: ExecutionRequest, on_event: Any) -> ExecutionResult:
        op = request.operation
        if op == "discussion":
            if self.block_discussion_event is not None:
                on_event({"type": "delta", "text": "半截已输出内容。"})
                if self.discussion_started_event is not None:
                    self.discussion_started_event.set()
                self.block_discussion_event.wait(timeout=5.0)
                if request.task_id in self.cancelled_tasks:
                    raise InterruptedError()
            if request.images:
                act = json.dumps({
                    "recommended_mode": "rewrite_and_redraw",
                    "positive_instruction": "第1格采用侧后方视角，笔记本单面屏朝内，接口在机身左侧。",
                    "storyboard_rewrite_instruction": "修改第1格机位为侧后方单面屏视角。",
                }, ensure_ascii=False)
                on_event({"type": "delta", "text": "已查看附图，根因是分镜机位冲突。"})
                return ExecutionResult(
                    text=f"已查看附图，根因是分镜机位冲突。\n[[ACTION: {act}]]",
                    capabilities=("text",),
                )
            if "本轮讨论重点：查资料" in request.prompt:
                notes = json.dumps(
                    {
                        "title": "SSE 协议资料要点",
                        "notes": "- SSE 基于标准 HTTP 长连接单向推送\n- 浏览器原生提供 EventSource 自动重连",
                    },
                    ensure_ascii=False,
                )
                on_event({"type": "progress", "phase": "search", "message": "正在联网检索资料…", "detail": "MDN EventSource"})
                on_event({"type": "delta", "text": "已查证 SSE 协议要点。"})
                return ExecutionResult(
                    text=f"已查证 SSE 协议要点。\n[[RESEARCH_NOTES: {notes}]]",
                    capabilities={"text", "search"},
                )
            on_event({"type": "delta", "text": "第一段回答。"})
            on_event({"type": "delta", "text": "第二段回答。\n[[TITLE: 自动生成的主题]]"})
            return ExecutionResult(
                text="第一段回答。第二段回答。\n[[TITLE: 自动生成的主题]]",
                capabilities=("text",),
            )
        if op == "storyboard":
            props = (request.output_schema or {}).get("properties") or {}
            if "intent" in props:
                on_event({"type": "progress", "phase": "thinking", "message": "正在提炼候选创作意图…"})
                payload = {
                    "intent": {
                        "target_reader": "对网络协议感兴趣的读者",
                        "core_question": "HTTP 与 SSE 如何配合实现实时推送？",
                        "thesis": "短连接负责写操作，长连接单向推送状态变化。",
                        "reader_takeaway": "理解 REST 与 SSE 的职责分工。",
                        "opening_question": "为什么不直接用轮询？",
                        "must_keep": ["客户端订阅事件流"],
                        "confirmed_decisions": ["保持单向推送"],
                        "exclusions": ["不引入 WebSocket"],
                    },
                    "note": "已从讨论提炼候选意图，请作者审阅后确认保存。",
                }
                return ExecutionResult(text=json.dumps(payload, ensure_ascii=False))
            if "改写" in request.prompt or "summary" in props:
                page = sample_storyboard()["pages"][0]
                page["purpose"] = "改写后的本页目标"
                payload = {"page": page, "summary": "已按要求精简本页节奏。"}
                return ExecutionResult(text=json.dumps(payload, ensure_ascii=False))
            return ExecutionResult(
                text=json.dumps(sample_storyboard(), ensure_ascii=False)
            )
        if op == "publication":
            payload = {
                "titles": [{"angle": "实操", "text": "标题方案一"}, {"angle": "反常识", "text": "标题方案二"}],
                "bodies": [{"angle": "实操", "text": "正文方案一"}],
                "hashtags": [{"text": "#知识漫画 #工程实践"}],
            }
            return ExecutionResult(text=json.dumps(payload, ensure_ascii=False))
        if op == "image":
            if self.image_started_event is not None:
                self.image_started_event.set()
            if self.interaction_mode:
                gate = threading.Event()
                self.interaction_gate = gate
                on_event({
                    "type": "approval_required",
                    "request_id": "req-approve-1",
                    "interaction": {
                        "kind": "approval",
                        "title": "确认绘图",
                        "message": "允许生成图片吗？",
                        "options": [
                            {"id": "accept", "label": "允许"},
                            {"id": "decline", "label": "拒绝"},
                        ],
                    },
                })
                gate.wait(timeout=5.0)
                if request.task_id in self.cancelled_tasks:
                    raise InterruptedError()
            if self.block_image_event is not None:
                self.block_image_event.wait(timeout=5.0)
                if request.task_id in self.cancelled_tasks:
                    raise InterruptedError()
            with self.lock:
                self.image_counter += 1
                idx = self.image_counter
            img_path = request.work_dir / f"gen_{idx}.png"
            img_path.parent.mkdir(parents=True, exist_ok=True)
            img_path.write_bytes(make_png_bytes((30 + idx * 10, 100, 190)))
            on_event({"type": "progress", "phase": "drawing", "message": "绘制完成"})
            return ExecutionResult(
                text="ok",
                artifacts=(img_path,),
                capabilities=("image",),
                image_attempts=1,
            )
        if op == "text_read":
            if self.text_read_mismatch:
                obs = {
                    "blocks": [
                        {"role": "title", "text": "错别字标题", "legibility": "clear"},
                        {"role": "dialogue", "text": "连接失败！", "legibility": "clear"},
                        {"role": "page_mark", "text": "1/1", "legibility": "clear"},
                    ],
                    "overall_legibility": "clear",
                    "notes": "",
                }
            else:
                obs = {
                    "blocks": [
                        {"role": "title", "text": "HTTP 测试漫画", "legibility": "clear"},
                        {"role": "subtitle", "text": "副标题", "legibility": "clear"},
                        {"role": "dialogue", "text": "连接成功！", "legibility": "clear"},
                        {"role": "interface", "text": "状态栏", "legibility": "clear"},
                        {"role": "screen", "text": "200 OK", "legibility": "clear"},
                        {"role": "diagram", "text": "请求 响应", "legibility": "clear"},
                        {"role": "footer", "text": "页脚", "legibility": "clear"},
                        {"role": "page_mark", "text": "1/1", "legibility": "clear"},
                    ],
                    "overall_legibility": "clear",
                    "notes": "",
                }
            return ExecutionResult(text=json.dumps(obs, ensure_ascii=False))
        if op == "review":
            props = (request.output_schema or {}).get("properties") or {}
            if self.review_started_event is not None:
                self.review_started_event.set()
            if self.block_review_event is not None:
                self.block_review_event.wait(timeout=5.0)
                if request.task_id in self.cancelled_tasks:
                    raise InterruptedError()
            if "perceived_story" in props:
                on_event({"type": "progress", "phase": "thinking", "message": "正在盲读整篇分镜…"})
                payload = {
                    "perceived_story": "工程师通过 HTTP 与 SSE 建立实时连接。",
                    "opening_question": "HTTP 与 SSE 如何协作？",
                    "question_answered": "yes",
                    "answer_evidence": "page-1 展示了 200 OK 与请求响应流。",
                    "confusing_jumps": [],
                    "missing_links": [],
                    "without_slogan_clear": "yes",
                    "without_slogan_note": "画面终端清晰展示连接成功。",
                    "reader_takeaway": "理解请求与推送配合。",
                    "drop_off_pages": [],
                }
                return ExecutionResult(text=json.dumps(payload, ensure_ascii=False))
            if "narrative_coherence_summary" in props:
                on_event({"type": "progress", "phase": "thinking", "message": "正在对照创作意图审查…"})
                payload = {
                    "verdict": "pass",
                    "narrative_coherence": "pass",
                    "narrative_coherence_summary": "整篇叙事清晰连贯。",
                    "intent_alignment": "pass",
                    "intent_alignment_summary": "与已确认创作意图保持一致。",
                    "summary": "叙事连贯且紧扣创作意图，可直接进入绘制。",
                    "strengths": ["终端画面直观易懂。"],
                    "issues": [],
                }
                return ExecutionResult(text=json.dumps(payload, ensure_ascii=False))
            if "visual_consistency" in props:
                self.last_work_review_images = request.images
                on_event({"type": "progress", "phase": "thinking", "message": "正在核查已采用成稿图片…"})
                payload = {
                    "verdict": "pass",
                    "narrative_coherence": "pass",
                    "intent_alignment": "pass",
                    "visual_consistency": "pass",
                    "summary": "整篇成稿图片视觉连贯，核心意图完整落地。",
                    "strengths": ["角色与画风稳定统一。"],
                    "issues": [],
                }
                return ExecutionResult(text=json.dumps(payload, ensure_ascii=False))
            if "positive_instruction" in props:
                payload = {
                    "diagnosis": "第1格设备视角需要调整。",
                    "recommended_mode": "clean_redraw",
                    "positive_instruction": "第1格采用侧后方视角，笔记本单面屏幕朝内，接口在机身左侧。",
                }
                return ExecutionResult(text=json.dumps(payload, ensure_ascii=False))
            payload = {
                "summary": "画面清晰，文字准确。",
                "dimensions": {
                    "text_fidelity": {"status": "pass", "detail": "文字准确"},
                    "page_mark": {"status": "pass", "detail": "页码正确"},
                    "visual_clarity": {"status": "pass", "detail": "构图清晰"},
                    "character_consistency": {"status": "pass", "detail": "角色一致"},
                    "story_flow": {"status": "pass", "detail": "节奏流畅"},
                },
                "issues": [],
            }
            return ExecutionResult(text=json.dumps(payload, ensure_ascii=False))
        raise AssertionError(f"Unexpected operation: {op}")

    def cancel(self, task_id: str) -> None:
        self.cancelled_tasks.add(task_id)
        if self.block_image_event is not None:
            self.block_image_event.set()
        if self.block_discussion_event is not None:
            self.block_discussion_event.set()
        if self.block_review_event is not None:
            self.block_review_event.set()
        if self.interaction_gate is not None:
            self.interaction_gate.set()

    def respond(self, task_id: str, request_id: str, answer: dict[str, Any]) -> None:
        self.interaction_answer = {"task_id": task_id, "request_id": request_id, "answer": answer}
        if self.interaction_gate is not None:
            self.interaction_gate.set()


def _probe_tcp_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv_sock:
            srv_sock.bind(("127.0.0.1", 0))
            srv_sock.listen(1)
            port = srv_sock.getsockname()[1]
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                return True
    except PermissionError:
        return False


TCP_LOOPBACK_ALLOWED = _probe_tcp_loopback()


class LiveServerHarness:
    """Manage a real loopback WorkbenchServer bound to 127.0.0.1:0 in a background thread.

    Uses real TCP loopback sockets when allowed, and seamlessly falls back to
    kernel socketpair() fed into WorkbenchServer.process_request() when the
    execution sandbox blocks AF_INET connect().
    """

    def __init__(self, root: Path, backend: FakeHTTPBackend, *, sse_heartbeat: float = 0.2) -> None:
        self.root = root
        self.backend = backend
        self.token = "test-secret-token-123456"
        self.app = WorkbenchApp(root, backend=backend)
        self.server = WorkbenchServer(
            ("127.0.0.1", 0), self.app, self.token, sse_heartbeat=sse_heartbeat
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def connect(self, timeout: float = 5.0) -> socket.socket:
        if TCP_LOOPBACK_ALLOWED:
            return socket.create_connection(("127.0.0.1", self.port), timeout=timeout)
        client_sock, server_sock = socket.socketpair()
        client_sock.settimeout(timeout)
        self.server.process_request(server_sock, ("127.0.0.1", 0))
        return client_sock

    def close(self) -> None:
        self.server.hub.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3.0)
        self.app.close()

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        token: str | None = ...,  # type: ignore[assignment]
        host: str | None = None,
        origin: str | None = None,
        content_type: str | None = "application/json",
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        if not TCP_LOOPBACK_ALLOWED:
            conn.sock = self.connect(timeout=10.0)
        headers: dict[str, str] = {"Host": host or f"127.0.0.1:{self.port}"}
        use_token = self.token if token is ... else token
        if use_token is not None:
            headers["Authorization"] = f"Bearer {use_token}"
        if origin is not None:
            headers["Origin"] = origin
        raw: bytes | None = None
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                raw = bytes(body)
            elif isinstance(body, str):
                raw = body.encode("utf-8")
            else:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            if content_type is not None:
                headers["Content-Type"] = content_type
            headers["Content-Length"] = str(len(raw))
        try:
            try:
                conn.request(method, path, body=raw, headers=headers)
            except (BrokenPipeError, ConnectionResetError):
                pass
            resp = conn.getresponse()
            data = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, data
        finally:
            conn.close()

    def json_req(self, method: str, path: str, body: Any = None, **kw: Any) -> tuple[int, Any]:
        status, headers, raw = self.request(method, path, body=body, **kw)
        self.assert_security_headers(headers)
        return status, json.loads(raw.decode("utf-8")) if raw else None

    @staticmethod
    def assert_security_headers(headers: dict[str, str]) -> None:
        assert headers.get("cache-control") == "no-store", headers
        assert headers.get("x-content-type-options") == "nosniff", headers
        assert headers.get("content-security-policy") == EXPECTED_CSP, headers


def read_sse_events(
    sock: socket.socket,
    *,
    stop_after: Any,
    initial: bytes = b"",
    timeout: float = 5.0,
) -> tuple[list[tuple[str, dict[str, Any]]], list[str]]:
    """Read SSE frames from a live socket until stop_after(events, comments) returns True."""
    sock.settimeout(0.5)
    buf = initial
    events: list[tuple[str, dict[str, Any]]] = []
    comments: list[str] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        while b"\n\n" in buf:
            raw_frame, buf = buf.split(b"\n\n", 1)
            lines = raw_frame.decode("utf-8", errors="replace").splitlines()
            ev_name = ""
            data_lines: list[str] = []
            for line in lines:
                if line.startswith(":"):
                    comments.append(line)
                elif line.startswith("event:"):
                    ev_name = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    data_lines.append(line.split(":", 1)[1].strip())
            if ev_name and data_lines:
                events.append((ev_name, json.loads("\n".join(data_lines))))
        if stop_after(events, comments):
            break
        try:
            chunk = sock.recv(4096)
        except TimeoutError:
            continue
        if not chunk:
            break
        buf += chunk
    return events, comments


class TestSSEHubUnit(unittest.TestCase):
    def test_publish_subscribe_unsubscribe_and_overflow(self) -> None:
        hub = SSEHub(queue_size=2)
        self.assertEqual(hub.subscriber_count(), 0)
        self.assertEqual(hub.publish("idle.event", {"n": 0}), 1)

        sid, q = hub.subscribe()
        self.assertEqual(hub.subscriber_count(), 1)
        hub.publish("ev.one", {"n": 1})
        hub.publish("ev.two", {"n": 2})
        # Queue is now full (size=2); publishing a 3rd drops oldest and pushes sync.required
        seq3 = hub.publish("ev.three", {"n": 3})
        self.assertEqual(seq3, 4)

        f1 = q.get_nowait()
        f2 = q.get_nowait()
        assert f1 is not None and f2 is not None
        self.assertIn(b"event: ev.two\n", f1)
        self.assertIn(b"event: sync.required\n", f2)
        self.assertIn(b'"reason":"slow_consumer"', f2)

        hub.unsubscribe(sid)
        self.assertEqual(hub.subscriber_count(), 0)

    def test_close_delivers_sentinel_even_when_queue_full(self) -> None:
        hub = SSEHub(queue_size=1)
        _sid, q = hub.subscribe()
        hub.publish("ev.fill", {"full": True})
        self.assertTrue(q.full())
        hub.close()
        self.assertIsNone(q.get_nowait())
        # Subscribing after close immediately yields None sentinel
        _sid2, q2 = hub.subscribe()
        self.assertIsNone(q2.get_nowait())


class TestHTTPAuthSecurityAndStatic(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(prefix="cw-v1-http-sec-")
        self.backend = FakeHTTPBackend()
        self.h = LiveServerHarness(Path(self.td.name), self.backend)

    def tearDown(self) -> None:
        self.h.close()
        self.td.cleanup()

    def test_auth_host_origin_and_headers(self) -> None:
        # Missing token
        st, hdrs, _ = self.h.request("GET", "/api/library", token=None)
        self.assertEqual(st, 403)
        self.h.assert_security_headers(hdrs)
        # Wrong token
        st, _, _ = self.h.request("GET", "/api/library", token="wrong-token")
        self.assertEqual(st, 403)
        # Wrong Host
        st, _, _ = self.h.request("GET", "/api/library", host="evil.example:80")
        self.assertEqual(st, 403)
        # Cross-origin Origin
        st, _, _ = self.h.request("GET", "/api/library", origin="http://evil.example")
        self.assertEqual(st, 403)
        # Same-origin Origin succeeds
        st, body = self.h.json_req(
            "GET", "/api/library", origin=f"http://127.0.0.1:{self.h.port}"
        )
        self.assertEqual(st, 200)
        self.assertEqual(body["projects"], [])

    def test_malformed_request_targets_and_static_traversal(self) -> None:
        # Raw socket test for //api/library (authorized -> 404, unauthorized -> 403)
        for auth, expected in ((f"Authorization: Bearer {self.h.token}\r\n", b"404"), ("", b"403")):
            with self.h.connect(timeout=5.0) as s:
                raw = (
                    f"GET //api/library HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{self.h.port}\r\n"
                    f"{auth}Connection: close\r\n\r\n"
                ).encode("ascii")
                s.sendall(raw)
                resp = s.recv(4096)
            self.assertTrue(
                resp.startswith((b"HTTP/1.0 " + expected, b"HTTP/1.1 " + expected)), resp
            )

        # Static path traversal & non-allowlisted files
        for bad_path in (
            "/assets/../comic_workbench/server.py",
            "/assets/js/../../server.py",
            "/assets/%2e%2e/server.py",
            "/assets/studio.js",
            "/assets/launch.command",
        ):
            st, hdrs, _ = self.h.request("GET", bad_path, token=None)
            self.assertEqual(st, 404, bad_path)
            self.h.assert_security_headers(hdrs)

        # Real index.html returns 200 HTML; favicon returns 204; missing index.html returns clean 404
        st, hdrs, raw = self.h.request("GET", "/", token=None)
        self.assertEqual(st, 200)
        self.assertIn("text/html", hdrs["content-type"])
        self.h.assert_security_headers(hdrs)
        self.assertIn(b"<!doctype html>", raw)
        st, _, _ = self.h.request("GET", "/favicon.ico", token=None)
        self.assertEqual(st, 204)
        with tempfile.TemporaryDirectory(prefix="cw-v1-empty-assets-") as empty_ad:
            old_assets = srv.ASSETS
            srv.ASSETS = Path(empty_ad)
            try:
                st, _, _ = self.h.request("GET", "/", token=None)
                self.assertEqual(st, 404)
            finally:
                srv.ASSETS = old_assets

        # Static routes must enforce Host == 127.0.0.1:<port> even without Authorization
        for static_path in ("/", "/favicon.ico", "/assets/index.html", "/assets/js/app.js"):
            st, hdrs, _ = self.h.request("GET", static_path, token=None, host="evil.example:80")
            self.assertEqual(st, 403, static_path)
            self.h.assert_security_headers(hdrs)

        # Non-export GET routes reject unexpected query parameters
        for bad_query_path in ("/api/library?foo=1", "/api/runtime?x=1", "/api/settings?k=v", "/api/events?foo=1"):
            st, hdrs, _ = self.h.request("GET", bad_query_path)
            self.assertEqual(st, 404, bad_query_path)
            self.h.assert_security_headers(hdrs)

        # Allowlisted assets work when present
        with tempfile.TemporaryDirectory(prefix="cw-v1-assets-") as ad:
            adir = Path(ad)
            (adir / "js").mkdir()
            (adir / "index.html").write_text("<!doctype html><html></html>", encoding="utf-8")
            (adir / "style.css").write_text("body{}", encoding="utf-8")
            (adir / "js" / "app.js").write_text("console.log(1);", encoding="utf-8")
            old_assets = srv.ASSETS
            srv.ASSETS = adir
            try:
                st, hdrs, raw = self.h.request("GET", "/", token=None)
                self.assertEqual(st, 200)
                self.assertIn("text/html", hdrs["content-type"])
                self.h.assert_security_headers(hdrs)
                self.assertIn(b"<!doctype html>", raw)

                st, hdrs, raw = self.h.request("GET", "/assets/js/app.js", token=None)
                self.assertEqual(st, 200)
                self.assertIn("application/javascript", hdrs["content-type"])
                self.assertEqual(raw, b"console.log(1);")
            finally:
                srv.ASSETS = old_assets

    def test_error_codes_413_415_422_404(self) -> None:
        # 415 wrong content type
        st, _ = self.h.json_req(
            "POST", "/api/projects", body='{"name":"x"}', content_type="text/plain"
        )
        self.assertEqual(st, 415)
        # 413 payload too large (server rejects via Content-Length before reading body)
        with self.h.connect(timeout=5.0) as s:
            s.sendall(
                (
                    f"POST /api/projects HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{self.h.port}\r\n"
                    f"Authorization: Bearer {self.h.token}\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {srv.MAX_BODY + 100}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("ascii")
            )
            raw_413 = s.recv(4096)
        self.assertTrue(b" 413 " in raw_413.splitlines()[0], raw_413)
        # 422 invalid JSON / non-dict JSON / empty body when required
        st, _ = self.h.json_req("POST", "/api/projects", body="{bad json")
        self.assertEqual(st, 422)
        st, _ = self.h.json_req("POST", "/api/projects", body=[1, 2, 3])
        self.assertEqual(st, 422)
        st, _ = self.h.json_req("POST", "/api/projects", body=None)
        self.assertEqual(st, 422)
        # 404 unknown route & missing resources
        st, _ = self.h.json_req("GET", "/api/unknown/route")
        self.assertEqual(st, 404)
        st, _ = self.h.json_req("GET", "/api/works/no-such-work")
        self.assertEqual(st, 404)
        st, _ = self.h.json_req("POST", "/api/works?unexpected=1", body={})
        self.assertEqual(st, 404)

    def test_cross_owner_and_trashed_reference_guards(self) -> None:
        png_b64 = base64.b64encode(make_png_bytes()).decode("ascii")
        st, pa = self.h.json_req("POST", "/api/projects", {"name": "项目A"})
        self.assertEqual(st, 200)
        st, pb = self.h.json_req("POST", "/api/projects", {"name": "项目B"})
        self.assertEqual(st, 200)
        st, work = self.h.json_req("POST", "/api/works", {"title": "作品W"})
        self.assertEqual(st, 200)

        st, ref_a = self.h.json_req(
            "POST", f"/api/projects/{pa['id']}/references", {"name": "A参考", "data_base64": png_b64}
        )
        self.assertEqual(st, 200)
        st, ref_w = self.h.json_req(
            "POST", f"/api/works/{work['id']}/references", {"name": "W参考", "data_base64": png_b64}
        )
        self.assertEqual(st, 200)

        # Cross-owner DELETE must return 404 and leave references intact
        for path in (
            f"/api/projects/{pb['id']}/references/{ref_a['id']}",
            f"/api/works/{work['id']}/references/{ref_a['id']}",
            f"/api/projects/{pa['id']}/references/{ref_w['id']}",
        ):
            st, _ = self.h.json_req("DELETE", path)
            self.assertEqual(st, 404, path)

        st, _, _ = self.h.request("GET", f"/api/references/{ref_a['id']}/image")
        self.assertEqual(st, 200)
        st, _, _ = self.h.request("GET", f"/api/references/{ref_w['id']}/image")
        self.assertEqual(st, 200)

        # Trashed owner blocks both reference image read and owner-scoped delete
        st, _ = self.h.json_req("DELETE", f"/api/projects/{pa['id']}")
        self.assertEqual(st, 200)
        st, _ = self.h.json_req("GET", f"/api/references/{ref_a['id']}/image")
        self.assertEqual(st, 404)
        st, _ = self.h.json_req("DELETE", f"/api/projects/{pa['id']}/references/{ref_a['id']}")
        self.assertEqual(st, 404)

        # Restoring project restores access; trashed work also blocks read
        st, _ = self.h.json_req("POST", "/api/trash/restore", {"kind": "project", "id": pa["id"]})
        self.assertEqual(st, 200)
        st, _, _ = self.h.request("GET", f"/api/references/{ref_a['id']}/image")
        self.assertEqual(st, 200)

        st, _ = self.h.json_req("DELETE", f"/api/works/{work['id']}")
        self.assertEqual(st, 200)
        st, _ = self.h.json_req("GET", f"/api/references/{ref_w['id']}/image")
        self.assertEqual(st, 404)

    def test_malformed_json_field_types_and_null_rejections_return_422(self) -> None:
        st, proj = self.h.json_req("POST", "/api/projects", {"name": "类型校验项目"})
        self.assertEqual(st, 200)
        pid = proj["id"]
        st, work = self.h.json_req("POST", "/api/works", {"title": "类型校验作品"})
        self.assertEqual(st, 200)
        wid = work["id"]

        bad_cases: list[tuple[str, str, dict[str, Any]]] = [
            ("PUT", f"/api/works/{wid}/draft", {}),
            ("PUT", f"/api/works/{wid}/draft", {"text": None}),
            ("PUT", f"/api/works/{wid}/draft", {"text": 123}),
            ("PUT", f"/api/works/{wid}/materials", {}),
            ("PUT", f"/api/works/{wid}/materials", {"text": None}),
            ("PUT", f"/api/works/{wid}/materials", {"text": ["a"]}),
            ("POST", "/api/projects", {"name": None}),
            ("POST", "/api/projects", {"name": "ok", "description": 123}),
            ("POST", "/api/projects", {"name": "ok", "settings": "bad"}),
            ("PATCH", f"/api/projects/{pid}", {"name": None}),
            ("PATCH", f"/api/projects/{pid}", {"description": None}),
            ("PATCH", f"/api/projects/{pid}", {"settings": None}),
            ("POST", "/api/works", {"title": None}),
            ("POST", "/api/works", {"project_id": 123}),
            ("PATCH", f"/api/works/{wid}", {"title": None}),
            ("PATCH", f"/api/works/{wid}", {"materials": 123}),
            ("PATCH", f"/api/works/{wid}", {"composer_draft": None}),
            ("PATCH", f"/api/works/{wid}", {"project_id": 99}),
            ("POST", f"/api/works/{wid}/messages", {"text": None}),
            ("POST", f"/api/works/{wid}/messages", {"text": "ok", "candidate_id": 123}),
            ("POST", f"/api/works/{wid}/messages", {"text": "ok", "candidate_id": None}),
            ("POST", f"/api/works/{wid}/messages", {"text": "ok", "page_key": 123}),
            ("POST", f"/api/works/{wid}/messages", {"text": "ok", "page_key": None}),
            ("POST", f"/api/works/{wid}/messages", {"text": "ok", "page_key": "page-1"}),
            ("POST", f"/api/works/{wid}/messages", {"text": "ok", "publication_context": "bad"}),
            ("POST", f"/api/works/{wid}/messages", {"text": "ok", "publication_context": 123}),
            ("POST", f"/api/works/{wid}/messages", {"text": "ok", "publication_context": {"unknown": 1}}),
            ("POST", f"/api/works/{wid}/messages", {"text": "ok", "publication_context": {"mode": "refine", "text": ""}}),
            ("POST", f"/api/works/{wid}/messages", {"text": "ok", "candidate_id": "c1", "publication_context": {"mode": "discuss"}}),
            ("POST", f"/api/works/{wid}/storyboard/generate", {"instruction": 123}),
            ("PUT", f"/api/works/{wid}/storyboard", {"spec": None}),
            ("PUT", f"/api/works/{wid}/storyboard", {"spec": []}),
            ("PUT", f"/api/works/{wid}/intent", {"intent": None}),
            ("PUT", f"/api/works/{wid}/intent", {"intent": []}),
            ("PUT", f"/api/works/{wid}/intent", {"intent": {}, "expected_revision": "0"}),
            ("PUT", f"/api/works/{wid}/intent", {"intent": {}, "expected_revision": True}),
            ("PUT", f"/api/works/{wid}/intent", {"intent": {}, "source": 123}),
            ("PUT", f"/api/works/{wid}/intent", {"intent": {}, "source": "invalid_src"}),
            ("POST", f"/api/works/{wid}/intent/extract", {"instruction": 123}),
            ("POST", f"/api/works/{wid}/intent/extract", {"instruction": None}),
            ("POST", f"/api/works/{wid}/intent/restore", {}),
            ("POST", f"/api/works/{wid}/intent/restore", {"revision": "1"}),
            ("POST", f"/api/works/{wid}/intent/restore", {"revision": True}),
            ("POST", f"/api/works/{wid}/intent/restore", {"revision": 0}),
            ("POST", f"/api/works/{wid}/storyboard/pages/page-1/rewrite", {"instruction": None}),
            ("POST", f"/api/works/{wid}/narrative-review/run", {"force": "yes"}),
            ("POST", f"/api/works/{wid}/narrative-review/run", {"force": None}),
            ("POST", f"/api/works/{wid}/work-review/run", {"force": "yes"}),
            ("POST", f"/api/works/{wid}/work-review/run", {"force": 1}),
            ("POST", f"/api/works/{wid}/draw", {"request_id": 123}),
            ("POST", f"/api/works/{wid}/draw", {"request_id": None}),
            ("POST", f"/api/works/{wid}/draw", {"page_keys": "page-1"}),
            ("POST", f"/api/works/{wid}/draw", {"page_keys": [123]}),
            ("POST", f"/api/works/{wid}/pages/page-1/revise", {"candidate_id": 123}),
            ("POST", f"/api/works/{wid}/pages/page-1/revise", {"candidate_id": "c1", "selected_issue_ids": None}),
            ("POST", f"/api/works/{wid}/pages/page-1/revise", {"candidate_id": "c1", "selected_issue_ids": [1]}),
            ("POST", f"/api/works/{wid}/pages/page-1/revise", {"candidate_id": "c1", "note": 99}),
            ("POST", f"/api/works/{wid}/pages/page-1/revise", {"candidate_id": "c1", "note": "ok", "refine_prompt": "yes"}),
            ("POST", f"/api/works/{wid}/pages/page-1/redraw", {"request_id": None}),
            ("POST", f"/api/works/{wid}/pages/page-1/redraw", {"note": 123}),
            ("POST", f"/api/works/{wid}/pages/page-1/redraw", {"note": "ok", "refine_prompt": "yes"}),
            ("POST", f"/api/works/{wid}/pages/page-1/redraw", {"source_candidate_id": 123}),
            ("POST", f"/api/works/{wid}/pages/page-1/adopt", {"candidate_id": None}),
            ("POST", f"/api/works/{wid}/pages/adopt-all", {}),
            ("POST", f"/api/works/{wid}/pages/adopt-all", {"items": None}),
            ("POST", f"/api/works/{wid}/pages/adopt-all", {"items": "bad"}),
            ("POST", f"/api/works/{wid}/pages/adopt-all", {"items": []}),
            ("POST", f"/api/works/{wid}/pages/adopt-all", {"items": ["not-obj"]}),
            ("POST", f"/api/works/{wid}/pages/adopt-all", {"items": [{"page_key": "page-1", "candidate_id": ""}]}),
            ("POST", f"/api/works/{wid}/candidates/c1/check", {"deep_review": "yes"}),
            ("POST", f"/api/works/{wid}/candidates/c1/check", {"request_id": 123}),
            ("POST", f"/api/works/{wid}/publication/generate", {"requirements": 123}),
            ("POST", f"/api/works/{wid}/publication/generate", {"instruction": 123}),
            ("POST", f"/api/works/{wid}/publication/generate", {"instruction": None}),
            ("POST", f"/api/works/{wid}/publication/generate", {"record_in_chat": "yes"}),
            ("POST", f"/api/works/{wid}/publication/generate", {"record_in_chat": None}),
            ("POST", f"/api/works/{wid}/publication/generate", {"focus_option": "bad"}),
            ("POST", f"/api/works/{wid}/publication/generate", {"focus_option": 123}),
            ("POST", f"/api/works/{wid}/publication/generate", {"focus_option": {"mode": "refine", "text": ""}}),
            ("POST", f"/api/works/{wid}/publication/options", {"part": "titles", "text": 123}),
            ("POST", f"/api/works/{wid}/publication/options", {"part": "titles", "text": "ok", "angle": 99}),
            ("PUT", f"/api/works/{wid}/publication/selection", {"selection": None}),
            ("PUT", f"/api/works/{wid}/publication/selection", {"selection": {}, "requirements": 123}),
            ("POST", "/api/jobs/j1/respond", {"request_id": 123, "answer": {}}),
            ("POST", "/api/jobs/j1/respond", {"request_id": "r1"}),
            ("POST", "/api/jobs/j1/respond", {"request_id": "r1", "answer": None}),
            ("POST", "/api/jobs/j1/respond", {"request_id": "r1", "answer": "bad"}),
            ("POST", "/api/trash/restore", {"kind": None, "id": "x"}),
            ("POST", "/api/trash/restore", {"kind": "work", "id": 123}),
            ("POST", "/api/trash/empty", {"kind": 123}),
        ]
        for method, path, payload in bad_cases:
            st, body = self.h.json_req(method, path, payload)
            self.assertEqual(st, 422, f"{method} {path} {payload!r} -> {st} {body}")
            self.assertIn("error", body)


class TestFullRESTFlowAndSSE(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(prefix="cw-v1-rest-")
        self.backend = FakeHTTPBackend()
        self.h = LiveServerHarness(Path(self.td.name), self.backend, sse_heartbeat=0.15)

    def tearDown(self) -> None:
        self.h.close()
        self.td.cleanup()

    def _open_sse(self) -> tuple[socket.socket, bytes]:
        sock = self.h.connect(timeout=5.0)
        req = (
            f"GET /api/events HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.h.port}\r\n"
            f"Authorization: Bearer {self.h.token}\r\n"
            f"\r\n"
        ).encode("ascii")
        sock.sendall(req)
        head = b""
        while b"\r\n\r\n" not in head:
            head += sock.recv(4096)
        header_raw, initial = head.split(b"\r\n\r\n", 1)
        header_text = header_raw.decode("latin-1")
        self.assertIn("200 OK", header_text)
        self.assertIn("text/event-stream", header_text.lower())
        self.assertIn("cache-control: no-cache, no-store", header_text.lower())
        self.assertIn("x-content-type-options: nosniff", header_text.lower())
        return sock, initial

    def test_end_to_end_rest_and_live_sse(self) -> None:
        # Runtime, connection, settings + 409 conflict
        st, rt = self.h.json_req("GET", "/api/runtime")
        self.assertEqual(st, 200)
        self.assertEqual(rt["data_directory"], str(Path(self.td.name).resolve()))
        st, conn = self.h.json_req("GET", "/api/connection")
        self.assertEqual(st, 200)
        self.assertTrue(conn["available"])
        st, settings = self.h.json_req("GET", "/api/settings")
        self.assertEqual(st, 200)
        self.assertEqual(settings["revision"], 1)
        self.assertEqual(settings["draw_concurrency"], 3)
        self.assertEqual(settings["reasoning_effort"], "high")
        self.assertEqual(settings["default_title_display"], "first_page")
        self.assertEqual(settings["default_subtitle_display"], "page_override")
        st, updated_settings = self.h.json_req(
            "PUT",
            "/api/settings",
            {
                "revision": 1,
                "personal_prompt": "偏好紧凑镜头",
                "draw_concurrency": 2,
                "reasoning_effort": "xhigh",
                "default_title_display": "every_page",
                "default_subtitle_display": "first_both",
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(updated_settings["revision"], 2)
        self.assertEqual(updated_settings["draw_concurrency"], 2)
        self.assertEqual(updated_settings["reasoning_effort"], "xhigh")
        self.assertEqual(updated_settings["default_title_display"], "every_page")
        self.assertEqual(updated_settings["default_subtitle_display"], "first_both")
        st, reloaded_settings = self.h.json_req("GET", "/api/settings")
        self.assertEqual(st, 200)
        self.assertEqual(reloaded_settings["reasoning_effort"], "xhigh")
        for bad_effort in ("ultra", "", None, True, 123):
            st, bad_body = self.h.json_req("PUT", "/api/settings", {"revision": 2, "reasoning_effort": bad_effort})
            self.assertEqual(st, 422, f"should reject reasoning_effort={bad_effort!r}")
            self.assertIn("推理深度", bad_body["error"])
        for bad_conc in (0, 5, True, "3"):
            st, bad_body = self.h.json_req("PUT", "/api/settings", {"revision": 2, "draw_concurrency": bad_conc})
            self.assertEqual(st, 422, f"should reject draw_concurrency={bad_conc!r}")
            self.assertIn("并行绘制页数", bad_body["error"])
        st, bad_td = self.h.json_req("PUT", "/api/settings", {"revision": 2, "default_title_display": "bad"})
        self.assertEqual(st, 422)
        self.assertIn("主标题显示方式", bad_td["error"])
        st, bad_sd = self.h.json_req("PUT", "/api/settings", {"revision": 2, "default_subtitle_display": ""})
        self.assertEqual(st, 422)
        self.assertIn("副标题显示方式", bad_sd["error"])
        st, _ = self.h.json_req(
            "PUT", "/api/settings", {"revision": 1, "personal_prompt": "过期修改"}
        )
        self.assertEqual(st, 409)

        # Open live SSE stream to observe chat + draw + check events
        sse_sock, sse_initial = self._open_sse()
        sse_events: list[tuple[str, dict[str, Any]]] = []
        sse_comments: list[str] = []
        sse_done = threading.Event()

        def sse_reader() -> None:
            evs, cmts = read_sse_events(
                sse_sock,
                initial=sse_initial,
                stop_after=lambda e, c: (
                    any(name == "chat.delta" for name, _ in e)
                    and any(name == "chat.done" for name, _ in e)
                    and any(name == "candidate.created" for name, _ in e)
                    and any(name == "candidate.checked" for name, _ in e)
                    and any("ping" in x for x in c)
                ),
                timeout=8.0,
            )
            sse_events.extend(evs)
            sse_comments.extend(cmts)
            sse_done.set()

        reader_thread = threading.Thread(target=sse_reader, daemon=True)
        reader_thread.start()

        # Project + references
        st, proj = self.h.json_req(
            "POST", "/api/projects", {"name": "系列项目", "description": "初版说明"}
        )
        self.assertEqual(st, 200)
        self.assertEqual(proj["settings"]["default_title_display"], "")
        self.assertEqual(proj["settings"]["default_subtitle_display"], "")
        pid = proj["id"]
        st, proj = self.h.json_req(
            "PATCH",
            f"/api/projects/{pid}",
            {"description": "更新说明", "settings": {"default_title_display": "first_page", "default_subtitle_display": ""}},
        )
        self.assertEqual(st, 200)
        self.assertEqual(proj["description"], "更新说明")
        self.assertEqual(proj["settings"]["default_title_display"], "first_page")
        self.assertEqual(proj["settings"]["default_subtitle_display"], "")
        st, bad_proj = self.h.json_req(
            "PATCH", f"/api/projects/{pid}", {"settings": {"default_title_display": "invalid"}}
        )
        self.assertEqual(st, 422)
        self.assertIn("主标题显示方式", bad_proj["error"])

        png_b64 = base64.b64encode(make_png_bytes()).decode("ascii")
        st, pref = self.h.json_req(
            "POST",
            f"/api/projects/{pid}/references",
            {"name": "主角设定", "data_base64": f"data:image/png;base64,{png_b64}", "use_mode": "appearance"},
        )
        self.assertEqual(st, 200)
        st, hdrs, img_bytes = self.h.request("GET", f"/api/references/{pref['id']}/image")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs["content-type"], "image/png")
        self.assertTrue(img_bytes.startswith(b"\x89PNG"))

        # Work creation, draft, materials, work reference, patch
        st, work = self.h.json_req("POST", "/api/works", {"project_id": pid})
        self.assertEqual(st, 200)
        wid = work["id"]
        st, _ = self.h.json_req("PUT", f"/api/works/{wid}/draft", {"text": "草稿内容"})
        self.assertEqual(st, 200)
        st, _ = self.h.json_req("PUT", f"/api/works/{wid}/materials", {"text": "参考资料文本"})
        self.assertEqual(st, 200)
        st, wref = self.h.json_req(
            "POST",
            f"/api/works/{wid}/references",
            {"name": "单篇参考", "data_base64": png_b64, "use_mode": "style"},
        )
        self.assertEqual(st, 200)
        st, _ = self.h.json_req("DELETE", f"/api/works/{wid}/references/{wref['id']}")
        self.assertEqual(st, 200)
        st, _ = self.h.json_req("PATCH", f"/api/works/{wid}", {"project_id": None})
        self.assertEqual(st, 200)
        st, solo_detail = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        self.assertEqual(
            solo_detail["header_defaults"],
            {"title_display": "every_page", "subtitle_display": "first_both"},
        )
        st, _ = self.h.json_req("PATCH", f"/api/works/{wid}", {"project_id": pid})
        self.assertEqual(st, 200)
        st, proj_detail = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        self.assertEqual(
            proj_detail["header_defaults"],
            {"title_display": "first_page", "subtitle_display": "first_both"},
        )

        # Chat message (streaming deltas + auto-title)
        st, chat_res = self.h.json_req(
            "POST", f"/api/works/{wid}/messages", {"text": "请帮我构思一集 HTTP SSE 漫画"}
        )
        self.assertEqual(st, 200)
        self.assertEqual(chat_res["title"], "自动生成的主题")

        # Storyboard generate, edit, page rewrite
        st, sb = self.h.json_req("POST", f"/api/works/{wid}/storyboard/generate", {})
        self.assertEqual(st, 200)
        self.assertEqual(sb["revision"], 1)
        edited = sb["spec"]
        edited["subtitle"] = "副标题"
        st, sb2 = self.h.json_req("PUT", f"/api/works/{wid}/storyboard", {"spec": edited})
        self.assertEqual(st, 200)
        self.assertEqual(sb2["revision"], 2)
        st, rw = self.h.json_req(
            "POST",
            f"/api/works/{wid}/storyboard/pages/page-1/rewrite",
            {"instruction": "更紧凑一点"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(rw["revision"], 3)

        # Before draw, page has_current_candidate is False
        st, pre_detail = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        self.assertFalse(pre_detail["pages"][0]["has_current_candidate"])

        # Draw page (async job) -> candidate.created + candidate.checked
        st, _job = self.h.json_req(
            "POST", f"/api/works/{wid}/draw", {"request_id": "draw-req-1"}
        )
        self.assertEqual(st, 200)
        self.assertTrue(self.h.app.pipeline.wait_active(timeout=5.0))
        st, detail = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        self.assertTrue(detail["pages"][0]["has_current_candidate"])
        cands = detail["pages"][0]["candidates"]
        self.assertEqual(len(cands), 1)
        cid1 = cands[0]["id"]

        # Read candidate image
        st, hdrs, cimg = self.h.request("GET", f"/api/works/{wid}/candidates/{cid1}/image")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs["content-type"], "image/png")
        self.assertTrue(cimg.startswith(b"\x89PNG"))

        # Attached-image discussion returns structured meta on messages & GET /works/:wid; cross-work candidate -> 404
        st, diag_res = self.h.json_req(
            "POST",
            f"/api/works/{wid}/messages",
            {"text": "帮我看看这张图的问题", "candidate_id": cid1, "page_key": "page-1"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(diag_res["user_message"]["meta"]["attachment"]["candidate_id"], cid1)
        self.assertEqual(diag_res["user_message"]["meta"]["attachment"]["version_label"], "版本 1")
        self.assertEqual(diag_res["assistant_message"]["meta"]["action"]["recommended_mode"], "rewrite_and_redraw")
        self.assertNotIn("[[ACTION:", diag_res["assistant_message"]["content"])

        st, detail_with_meta = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        self.assertIsNone(detail_with_meta["messages"][0]["meta"])
        self.assertEqual(detail_with_meta["messages"][-2]["meta"]["attachment"]["candidate_id"], cid1)
        self.assertEqual(detail_with_meta["messages"][-1]["meta"]["action"]["page_key"], "page-1")

        st, other_work = self.h.json_req("POST", "/api/works", {"title": "隔离测试作品"})
        self.assertEqual(st, 200)
        st, _ = self.h.json_req(
            "POST",
            f"/api/works/{other_work['id']}/messages",
            {"text": "跨作品附带", "candidate_id": cid1},
        )
        self.assertEqual(st, 404)
        st, _ = self.h.json_req("DELETE", f"/api/works/{other_work['id']}")
        self.assertEqual(st, 200)
        st, _ = self.h.json_req("POST", "/api/trash/empty", {"kind": "work", "id": other_work["id"]})
        self.assertEqual(st, 200)

        # Check candidate with deep_review=True
        st, _ = self.h.json_req(
            "POST",
            f"/api/works/{wid}/candidates/{cid1}/check",
            {"deep_review": True, "request_id": "chk-1"},
        )
        self.assertEqual(st, 200)
        self.assertTrue(self.h.app.pipeline.wait_active(timeout=5.0))

        # Revise page (with refine_prompt=True) + Guided Redraw page (note + refine_prompt + source_candidate_id) + Adopt candidate
        st, rev_job = self.h.json_req(
            "POST",
            f"/api/works/{wid}/pages/page-1/revise",
            {"candidate_id": cid1, "note": "把标题字号放大一点", "refine_prompt": True, "request_id": "rev-1"},
        )
        self.assertEqual(st, 200)
        self.assertTrue(rev_job["snapshot"]["refine_prompt"])
        self.assertTrue(self.h.app.pipeline.wait_active(timeout=5.0))

        st, redraw_job = self.h.json_req(
            "POST",
            f"/api/works/{wid}/pages/page-1/redraw",
            {"note": "去掉双面屏，接口改在侧面", "refine_prompt": True, "source_candidate_id": cid1, "request_id": "redraw-1"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(redraw_job["snapshot"]["note"], "去掉双面屏，接口改在侧面")
        self.assertTrue(redraw_job["snapshot"]["refine_prompt"])
        self.assertEqual(redraw_job["snapshot"]["source_candidate_id"], cid1)
        self.assertTrue(self.h.app.pipeline.wait_active(timeout=5.0))

        st, detail = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        newest_cid = detail["pages"][0]["candidates"][0]["id"]
        st, adopted = self.h.json_req(
            "POST",
            f"/api/works/{wid}/pages/page-1/adopt",
            {"candidate_id": newest_cid},
        )
        self.assertEqual(st, 200)
        self.assertEqual(adopted["adopted_candidate_id"], newest_cid)

        # Adopt page as reference image
        st, adopted_ref = self.h.json_req(
            "POST",
            f"/api/projects/{pid}/references",
            {"adopt": True, "source_work_id": wid, "source_page_key": "page-1", "use_mode": "style"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(adopted_ref["source_work_id"], wid)

        # Publication generate, add option, select
        st, pub = self.h.json_req(
            "POST", f"/api/works/{wid}/publication/generate", {"requirements": "简洁专业"}
        )
        self.assertEqual(st, 200)
        self.assertEqual(len(pub["titles"]), 2)
        st, pub = self.h.json_req(
            "POST",
            f"/api/works/{wid}/publication/options",
            {"part": "titles", "text": "手工补充标题"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(len(pub["titles"]), 3)
        st, pub = self.h.json_req(
            "PUT",
            f"/api/works/{wid}/publication/selection",
            {
                "selection": {
                    "title_id": pub["titles"][-1]["id"],
                    "body_id": pub["bodies"][0]["id"],
                    "hashtag_id": pub["hashtags"][0]["id"],
                }
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(pub["selected"]["title_id"], pub["titles"][-1]["id"])

        # Export ZIP with exact fingerprint, stale fingerprint (409), invalid query (422)
        st, detail = self.h.json_req("GET", f"/api/works/{wid}")
        fp = detail["export_fingerprint"]
        st, hdrs, zbytes = self.h.request("GET", f"/api/works/{wid}/export?fingerprint={fp}")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs["content-type"], "application/zip")
        self.assertIn("attachment;", hdrs["content-disposition"])
        with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
            names = set(zf.namelist())
            self.assertIn("storyboard.json", names)
            self.assertIn("publication.json", names)
            self.assertIn("report.json", names)
            self.assertTrue(any(n.startswith("pages/") for n in names))

        st, _ = self.h.json_req("GET", f"/api/works/{wid}/export?fingerprint=stale-fp")
        self.assertEqual(st, 409)
        st, _ = self.h.json_req("GET", f"/api/works/{wid}/export?bad=1")
        self.assertEqual(st, 422)

        # Wait for SSE reader to collect heartbeat + all expected live events
        sse_done.wait(timeout=6.0)
        sse_sock.close()
        reader_thread.join(timeout=2.0)

        ev_names = {name for name, _ in sse_events}
        self.assertIn("chat.delta", ev_names)
        self.assertIn("chat.done", ev_names)
        self.assertIn("candidate.created", ev_names)
        self.assertIn("candidate.checked", ev_names)
        self.assertTrue(any("ping" in c for c in sse_comments))

        # Wait for server SSE handler to notice closed socket and unsubscribe cleanly
        deadline = time.monotonic() + 3.0
        while self.h.server.hub.subscriber_count() > 0 and time.monotonic() < deadline:
            self.h.server.hub.publish("probe.disconnect", {})
            time.sleep(0.05)
        self.assertEqual(self.h.server.hub.subscriber_count(), 0)

        # Delete reference, delete work & project -> trash -> restore -> empty trash
        st, _ = self.h.json_req("DELETE", f"/api/projects/{pid}/references/{pref['id']}")
        self.assertEqual(st, 200)
        st, _ = self.h.json_req("DELETE", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        st, _ = self.h.json_req("DELETE", f"/api/projects/{pid}")
        self.assertEqual(st, 200)
        st, trash = self.h.json_req("GET", "/api/trash")
        self.assertEqual(st, 200)
        self.assertEqual(len(trash["projects"]), 1)
        self.assertEqual(len(trash["works"]), 1)

        st, _ = self.h.json_req("POST", "/api/trash/restore", {"kind": "project", "id": pid})
        self.assertEqual(st, 200)
        st, _ = self.h.json_req("POST", "/api/trash/restore", {"kind": "work", "id": wid})
        self.assertEqual(st, 200)
        st, _ = self.h.json_req("DELETE", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        st, emptied = self.h.json_req("POST", "/api/trash/empty", {})
        self.assertEqual(st, 200)
        self.assertEqual(emptied["deleted_works"], 1)

    def test_job_respond_cancel_and_shutdown_guards(self) -> None:
        st, work = self.h.json_req("POST", "/api/works", {"title": "交互测试"})
        self.assertEqual(st, 200)
        wid = work["id"]
        st, _ = self.h.json_req("PUT", f"/api/works/{wid}/storyboard", {"spec": sample_storyboard()})
        self.assertEqual(st, 200)

        # 1. Interaction respond + busy shutdown rejection (409)
        self.backend.interaction_mode = True
        self.backend.image_started_event = threading.Event()
        st, job = self.h.json_req("POST", f"/api/works/{wid}/draw", {"request_id": "int-1"})
        self.assertEqual(st, 200)
        jid = job["id"]
        self.assertTrue(self.backend.image_started_event.wait(timeout=3.0))

        # Wait until pending interaction appears
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            st, det = self.h.json_req("GET", f"/api/works/{wid}")
            if det["pending_interactions"]:
                break
            time.sleep(0.05)
        self.assertTrue(det["pending_interactions"])

        # Shutdown while busy must fail with 409
        st, _ = self.h.json_req("POST", "/api/shutdown", {})
        self.assertEqual(st, 409)

        # Respond to interaction -> job finishes
        st, res = self.h.json_req(
            "POST",
            f"/api/jobs/{jid}/respond",
            {"request_id": "req-approve-1", "answer": {"decision": "accept"}},
        )
        self.assertEqual(st, 200)
        self.assertEqual(res["status"], "submitted")
        self.assertTrue(self.h.app.pipeline.wait_active(timeout=5.0))
        self.backend.interaction_mode = False

        # 2. Per-page independent concurrency: p1 + p2 both return 200, same-page duplicate returns 409, GET /works/:id exposes active_jobs & busy_pages
        two_page_spec = sample_storyboard()
        two_page_spec["pages"].append({
            "page_key": "page-2",
            "role": "main",
            "subtitle": "",
            "page_label": "",
            "purpose": "并发第二页",
            "panels": [{
                "scene": "第二页场景",
                "shot_focus": "近景",
                "dialogue": [{"speaker": "小蓝", "text": "并行绘制！"}],
                "interface_label": "状态栏",
                "screen_text": "200 OK",
                "diagram": {},
            }],
        })
        st, _ = self.h.json_req("PUT", f"/api/works/{wid}/storyboard", {"spec": two_page_spec})
        self.assertEqual(st, 200)
        self.backend.block_image_event = threading.Event()
        self.backend.image_started_event = threading.Event()
        st, job2 = self.h.json_req(
            "POST", f"/api/works/{wid}/pages/page-1/redraw", {"request_id": "conc-p1"}
        )
        self.assertEqual(st, 200)
        self.assertTrue(self.backend.image_started_event.wait(timeout=3.0))
        st, job3 = self.h.json_req(
            "POST", f"/api/works/{wid}/pages/page-2/redraw", {"request_id": "conc-p2"}
        )
        self.assertEqual(st, 200)
        self.assertNotEqual(job3["id"], job2["id"])
        st, conflict = self.h.json_req(
            "POST", f"/api/works/{wid}/pages/page-1/redraw", {"request_id": "conc-p1-dup"}
        )
        self.assertEqual(st, 409)
        self.assertIn("page-1", conflict["error"])

        st, det_busy = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        self.assertEqual({j["id"] for j in det_busy["active_jobs"]}, {job2["id"], job3["id"]})
        self.assertEqual(set(det_busy["busy_pages"].keys()), {"page-1", "page-2"})
        self.assertEqual(det_busy["busy_pages"]["page-1"]["job_id"], job2["id"])
        self.assertEqual(det_busy["busy_pages"]["page-2"]["job_id"], job3["id"])

        # Cancel only job2 -> job3 keeps running cleanly when unblocked
        st, cancelled = self.h.json_req("POST", f"/api/jobs/{job2['id']}/cancel", {})
        self.assertEqual(st, 200)
        self.assertEqual(cancelled["status"], "cancelled")
        self.backend.block_image_event.set()
        self.assertTrue(self.h.app.pipeline.wait_active(timeout=5.0))
        self.assertEqual(self.h.app.pipeline.get_job(job2["id"])["status"], "cancelled")
        self.assertEqual(self.h.app.pipeline.get_job(job3["id"])["status"], "completed")
        self.backend.block_image_event = None

        # 3. Idle shutdown closes open SSE cleanly and stops serve_forever()
        sse_sock, sse_initial = self._open_sse()
        try:
            sse_sock.settimeout(3.0)
            greeting = sse_initial or sse_sock.recv(1024)
            self.assertIn(b": connected", greeting)

            st, shut = self.h.json_req("POST", "/api/shutdown", {})
            self.assertEqual(st, 200)
            self.assertTrue(shut["closed"])
            # Open SSE stream must receive EOF promptly without blocking
            chunks = b""
            while chunk := sse_sock.recv(1024):
                chunks += chunk
            self.assertEqual(chunk, b"")
        finally:
            sse_sock.close()
        self.h.thread.join(timeout=3.0)
        self.assertFalse(self.h.thread.is_alive())

    def test_adopt_all_http_route_atomic_and_errors(self) -> None:
        st, work = self.h.json_req("POST", "/api/works", {"title": "HTTP 批量采用"})
        self.assertEqual(st, 200)
        wid = work["id"]
        two_page_spec = sample_storyboard("批量采用测试")
        two_page_spec["pages"].append({
            "page_key": "page-2",
            "role": "main",
            "subtitle": "",
            "page_label": "",
            "purpose": "第二页",
            "panels": [{
                "scene": "第二页场景",
                "shot_focus": "近景",
                "dialogue": [{"speaker": "小蓝", "text": "连接成功！"}],
                "interface_label": "状态栏",
                "screen_text": "200 OK",
                "diagram": {},
            }],
        })
        st, _ = self.h.json_req("PUT", f"/api/works/{wid}/storyboard", {"spec": two_page_spec})
        self.assertEqual(st, 200)

        # Draw initial v1 and redraw v2 for both pages
        st, _ = self.h.json_req("POST", f"/api/works/{wid}/draw", {"request_id": "adopt-all-draw"})
        self.assertEqual(st, 200)
        self.assertTrue(self.h.app.pipeline.wait_active(timeout=5.0))
        st, d1 = self.h.json_req("GET", f"/api/works/{wid}")
        old_p1 = d1["pages"][0]["adopted_candidate_id"]
        old_p2 = d1["pages"][1]["adopted_candidate_id"]

        for pk in ("page-1", "page-2"):
            st, _ = self.h.json_req("POST", f"/api/works/{wid}/pages/{pk}/redraw", {"request_id": f"rd-{pk}"})
            self.assertEqual(st, 200)
        self.assertTrue(self.h.app.pipeline.wait_active(timeout=5.0))
        st, d2 = self.h.json_req("GET", f"/api/works/{wid}")
        new_p1 = d2["pages"][0]["candidates"][0]["id"]
        new_p2 = d2["pages"][1]["candidates"][0]["id"]
        self.assertNotEqual(new_p1, old_p1)
        self.assertNotEqual(new_p2, old_p2)

        # 422 on missing/non-list/duplicate page_key
        for bad_payload in (
            {},
            {"items": "not-list"},
            {"items": []},
            {"items": [{"page_key": "page-1", "candidate_id": new_p1}, {"page_key": "page-1", "candidate_id": old_p1}]},
        ):
            st, body = self.h.json_req("POST", f"/api/works/{wid}/pages/adopt-all", bad_payload)
            self.assertEqual(st, 422, bad_payload)
            self.assertIn("error", body)

        # 404 on missing candidate (atomic: page-1 stays old_p1) & missing work
        st, _ = self.h.json_req("POST", f"/api/works/{wid}/pages/adopt-all", {
            "items": [{"page_key": "page-1", "candidate_id": new_p1}, {"page_key": "page-2", "candidate_id": "missing-cid"}],
        })
        self.assertEqual(st, 404)
        st, _ = self.h.json_req("POST", "/api/works/no-such-work/pages/adopt-all", {
            "items": [{"page_key": "page-1", "candidate_id": new_p1}],
        })
        self.assertEqual(st, 404)
        st, d_check = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(d_check["pages"][0]["adopted_candidate_id"], old_p1)
        self.assertEqual(d_check["pages"][1]["adopted_candidate_id"], old_p2)

        # 200 atomic batch adopt
        st, res = self.h.json_req("POST", f"/api/works/{wid}/pages/adopt-all", {
            "items": [{"page_key": "page-1", "candidate_id": new_p1}, {"page_key": "page-2", "candidate_id": new_p2}],
        })
        self.assertEqual(st, 200)
        self.assertEqual(res["work_id"], wid)
        self.assertEqual(res["count"], 2)
        self.assertEqual([x["adopted_candidate_id"] for x in res["adopted"]], [new_p1, new_p2])
        st, d_after = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(d_after["pages"][0]["adopted_candidate_id"], new_p1)
        self.assertEqual(d_after["pages"][1]["adopted_candidate_id"], new_p2)

    def test_publication_context_messages_and_chat_synced_generate(self) -> None:
        st, work = self.h.json_req("POST", "/api/works", {"title": "发布协作 HTTP 测试"})
        self.assertEqual(st, 200)
        wid = work["id"]
        st, _ = self.h.json_req("PUT", f"/api/works/{wid}/storyboard", {"spec": sample_storyboard()})
        self.assertEqual(st, 200)

        # 1. POST /messages with publication_context (discuss & refine) -> 200
        st, msg1 = self.h.json_req(
            "POST",
            f"/api/works/{wid}/messages",
            {"text": "帮我聊聊这篇发布时怎么起标题", "publication_context": {"mode": "discuss"}},
        )
        self.assertEqual(st, 200)
        self.assertEqual(msg1["user_message"]["meta"]["publication_focus"]["mode"], "discuss")

        focus_opt = {
            "mode": "refine",
            "part": "titles",
            "option_id": "opt-1",
            "label": "标题候选",
            "angle": "反常识",
            "text": "标题方案二",
        }
        st, msg2 = self.h.json_req(
            "POST",
            f"/api/works/{wid}/messages",
            {"text": "沿着这条标题继续打磨", "publication_context": focus_opt},
        )
        self.assertEqual(st, 200)
        self.assertEqual(msg2["user_message"]["meta"], {"publication_focus": focus_opt})

        # Bad publication_context -> 422
        for bad_ctx in ("not-obj", {"extra": 1}, {"mode": "refine", "text": "  "}):
            st, body = self.h.json_req(
                "POST",
                f"/api/works/{wid}/messages",
                {"text": "坏上下文", "publication_context": bad_ctx},
            )
            self.assertEqual(st, 422, bad_ctx)
            self.assertIn("error", body)

        # 2. POST /publication/generate with {requirements, instruction, record_in_chat: true, focus_option} -> 200
        st, pub = self.h.json_req(
            "POST",
            f"/api/works/{wid}/publication/generate",
            {
                "requirements": "长期风格：克制有料",
                "instruction": "围绕反常识角度再出两版标题",
                "record_in_chat": True,
                "focus_option": focus_opt,
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(pub["requirements"], "长期风格：克制有料")
        self.assertEqual(len(pub["titles"]), 2)
        self.assertEqual(len(pub["bodies"]), 1)
        self.assertEqual(len(pub["hashtags"]), 1)

        # Verify GET /api/works/{wid} messages include the new Q&A pair
        st, detail = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        msgs = detail["messages"]
        self.assertEqual(len(msgs), 6)  # 2 chat turns (4 msgs) + 1 synced publication Q&A (2 msgs)
        self.assertEqual(msgs[-2]["role"], "user")
        self.assertEqual(msgs[-2]["content"], "围绕反常识角度再出两版标题")
        self.assertEqual(
            msgs[-2]["meta"],
            {"publication_request": True, "publication_focus": focus_opt},
        )
        self.assertEqual(msgs[-1]["role"], "assistant")
        self.assertIn("2 条标题、1 条正文、1 组标签", msgs[-1]["content"])
        self.assertIn("- **实操**：标题方案一", msgs[-1]["content"])
        self.assertIn("- **反常识**：标题方案二", msgs[-1]["content"])
        self.assertEqual(
            msgs[-1]["meta"],
            {"publication_result": {"titles": 2, "bodies": 1, "hashtags": 1}},
        )

        # 3. Calling again with instruction only preserves persisted requirements
        st, pub2 = self.h.json_req(
            "POST",
            f"/api/works/{wid}/publication/generate",
            {"instruction": "再补一轮更犀利的版本", "record_in_chat": True},
        )
        self.assertEqual(st, 200)
        self.assertEqual(pub2["requirements"], "长期风格：克制有料")

        # 4. Invalid parameter types -> 422
        for bad_payload in (
            {"instruction": 999},
            {"record_in_chat": "true"},
            {"focus_option": ["not-dict"]},
        ):
            st, body = self.h.json_req("POST", f"/api/works/{wid}/publication/generate", bad_payload)
            self.assertEqual(st, 422, bad_payload)
            self.assertIn("error", body)

    def test_chat_images_upload_and_authenticated_read(self) -> None:
        st, w1 = self.h.json_req("POST", "/api/works", {"title": "HTTP 讨论附图测试"})
        self.assertEqual(st, 200)
        wid1 = w1["id"]
        st, w2 = self.h.json_req("POST", "/api/works", {"title": "隔离对比作品"})
        self.assertEqual(st, 200)
        wid2 = w2["id"]

        png_bytes = make_png_bytes((20, 90, 180))
        png_b64 = base64.b64encode(png_bytes).decode("ascii")
        png_data_url = f"data:image/png;base64,{png_b64}"

        # 1. Image-only message (empty text) -> 200 with default prompt and persisted image meta
        st, res1 = self.h.json_req(
            "POST",
            f"/api/works/{wid1}/messages",
            {"text": "", "images": [{"name": "截图一.png", "data_base64": png_data_url}, {"name": "截图二.png", "data": png_b64}]},
        )
        self.assertEqual(st, 200)
        self.assertEqual(res1["user_message"]["content"], "请看我发的图片，结合它聊聊想法。")
        imgs = res1["user_message"]["meta"]["images"]
        self.assertEqual(len(imgs), 2)
        img_id = imgs[0]["id"]

        # 2. Image-only omitting text key also succeeds
        st, res2 = self.h.json_req(
            "POST",
            f"/api/works/{wid1}/messages",
            {"images": [{"name": "无文案.png", "data_base64": png_data_url}]},
        )
        self.assertEqual(st, 200)
        self.assertEqual(res2["user_message"]["content"], "请看我发的图片，结合它聊聊想法。")

        # 3. Authenticated GET /api/works/{wid}/chat-images/{img_id} returns exact bytes + CSP; unauth -> 403; cross-work/bad -> 404
        st, hdrs, raw = self.h.request("GET", f"/api/works/{wid1}/chat-images/{img_id}")
        self.assertEqual(st, 200)
        self.assertEqual(raw, png_bytes)
        self.assertEqual(hdrs["content-type"], "image/png")
        self.assertEqual(hdrs["content-security-policy"], EXPECTED_CSP)
        self.assertEqual(hdrs["x-content-type-options"], "nosniff")

        st, _, _ = self.h.request("GET", f"/api/works/{wid1}/chat-images/{img_id}", token=None)
        self.assertEqual(st, 403)
        st, _ = self.h.json_req("GET", f"/api/works/{wid2}/chat-images/{img_id}")
        self.assertEqual(st, 404)
        st, _ = self.h.json_req("GET", f"/api/works/{wid1}/chat-images/not-a-valid-id")
        self.assertEqual(st, 404)

        # Confirm references were NOT polluted
        st, detail1 = self.h.json_req("GET", f"/api/works/{wid1}")
        self.assertEqual(st, 200)
        self.assertEqual(detail1["references"], [])

        # 4. Malformed images payloads & text=None -> 422
        for bad_payload in (
            {"text": None, "images": [{"name": "a.png", "data_base64": png_data_url}]},
            {"text": "hi", "images": "not-a-list"},
            {"text": "hi", "images": ["not-a-dict"]},
            {"text": "hi", "images": [{"name": "a.png"}]},
            {"text": "hi", "images": [{"name": 123, "data_base64": png_data_url}]},
            {"text": "hi", "images": [{"name": "a.png", "data_base64": "!!!not-base64!!!"}]},
            {"text": "hi", "images": [{"name": "a.png", "data_base64": base64.b64encode(b"plain text").decode("ascii")}]},
            {"text": "hi", "images": [{"name": f"{i}.png", "data_base64": png_data_url} for i in range(5)]},
            {"text": "   ", "images": []},
        ):
            st, body = self.h.json_req("POST", f"/api/works/{wid1}/messages", bad_payload)
            self.assertEqual(st, 422, bad_payload)
            self.assertIn("error", body)

    def test_creative_intent_rest_endpoints_sse_and_conflict(self) -> None:
        st, work = self.h.json_req("POST", "/api/works", {"title": "HTTP 创作意图测试"})
        self.assertEqual(st, 200)
        wid = work["id"]

        # GET /api/works/:wid includes initial empty intent
        st, detail0 = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        self.assertEqual(detail0["intent"]["revision"], 0)
        self.assertTrue(detail0["intent"]["is_empty"])
        self.assertEqual(detail0["intent"]["history"], [])

        sse_sock, sse_init = self._open_sse()
        try:
            # 1. PUT /intent wrapped payload -> 200 rev 1
            intent_v1 = {
                "target_reader": "前端与后端工程师",
                "core_question": "为什么用 SSE 而不是轮询？",
                "thesis": "单向事件流更轻量且无需反复握手。",
                "must_keep": ["对比轮询延迟"],
                "confirmed_decisions": ["保持单向通道"],
                "exclusions": ["不讲 WebSocket 协议细节"],
            }
            st, res1 = self.h.json_req(
                "PUT",
                f"/api/works/{wid}/intent",
                {"intent": intent_v1, "expected_revision": 0, "source": "manual"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(res1["revision"], 1)
            self.assertFalse(res1["is_empty"])
            self.assertEqual(res1["intent"]["core_question"], "为什么用 SSE 而不是轮询？")

            # 2. PUT /intent direct intent object -> 200 rev 2
            st, res2 = self.h.json_req(
                "PUT",
                f"/api/works/{wid}/intent",
                {
                    "core_question": "直传对象更新核心问题",
                    "thesis": "第二版核心观点",
                    "expected_revision": 1,
                },
            )
            self.assertEqual(st, 200)
            self.assertEqual(res2["revision"], 2)
            self.assertEqual(res2["intent"]["core_question"], "直传对象更新核心问题")

            # 3. Stale expected_revision -> 409 Conflict
            st, err_409 = self.h.json_req(
                "PUT",
                f"/api/works/{wid}/intent",
                {"intent": {"core_question": "旧版本覆盖"}, "expected_revision": 0},
            )
            self.assertEqual(st, 409)
            self.assertIn("error", err_409)

            # 4. POST /intent/extract returns candidate without overwriting persisted intent
            st, ext1 = self.h.json_req(
                "POST",
                f"/api/works/{wid}/intent/extract",
                {"instruction": "结合最新讨论提炼"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(ext1["based_on_revision"], 2)
            self.assertEqual(ext1["based_on_sha256"], res2["content_sha256"])
            self.assertEqual(ext1["candidate"]["core_question"], "HTTP 与 SSE 如何配合实现实时推送？")
            self.assertIn("审阅后确认", ext1["note"])

            # Empty body POST /intent/extract also allowed
            st, ext2 = self.h.json_req("POST", f"/api/works/{wid}/intent/extract", body=None)
            self.assertEqual(st, 200)
            self.assertEqual(ext2["based_on_revision"], 2)

            # Confirm persisted intent remained at rev 2
            st, detail_mid = self.h.json_req("GET", f"/api/works/{wid}")
            self.assertEqual(st, 200)
            self.assertEqual(detail_mid["intent"]["revision"], 2)
            self.assertEqual(detail_mid["intent"]["intent"]["core_question"], "直传对象更新核心问题")

            # 5. POST /intent/restore restores rev 1 -> rev 3; missing revision -> 404
            st, res3 = self.h.json_req("POST", f"/api/works/{wid}/intent/restore", {"revision": 1})
            self.assertEqual(st, 200)
            self.assertEqual(res3["revision"], 3)
            self.assertEqual(res3["intent"]["core_question"], "为什么用 SSE 而不是轮询？")
            self.assertEqual([h["revision"] for h in res3["history"]], [3, 2, 1])
            self.assertEqual(res3["history"][0]["source"], "restore")

            st, _ = self.h.json_req("POST", f"/api/works/{wid}/intent/restore", {"revision": 99})
            self.assertEqual(st, 404)

            events, _ = read_sse_events(
                sse_sock,
                initial=sse_init,
                stop_after=lambda evs, _c: sum(1 for name, _ in evs if name == "intent.updated") >= 3,
                timeout=3.0,
            )
            intent_evs = [pl for name, pl in events if name == "intent.updated" and pl.get("work_id") == wid]
            self.assertEqual([e["revision"] for e in intent_evs], [1, 2, 3])
            self.assertEqual([e["source"] for e in intent_evs], ["manual", "manual", "restore"])
            progress_evs = [pl for name, pl in events if name == "chat.progress" and pl.get("kind") == "intent"]
            self.assertGreaterEqual(len(progress_evs), 1)
        finally:
            sse_sock.close()

    def test_narrative_and_work_review_rest_sse_cache_staleness_and_conflict(self) -> None:
        st, work = self.h.json_req("POST", "/api/works", {"title": "HTTP 整篇审查测试"})
        self.assertEqual(st, 200)
        wid = work["id"]

        # GET /api/works/:wid initially exposes null narrative_review & work_review
        st, detail0 = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        self.assertIsNone(detail0["narrative_review"])
        self.assertIsNone(detail0["work_review"])

        # Running reviews before storyboard / adopted pages returns 422
        st, err_nr = self.h.json_req("POST", f"/api/works/{wid}/narrative-review/run", body=None)
        self.assertEqual(st, 422)
        self.assertIn("分镜", err_nr["error"])
        st, err_wr = self.h.json_req("POST", f"/api/works/{wid}/work-review/run", body=None)
        self.assertEqual(st, 422)
        self.assertIn("error", err_wr)

        # Save storyboard & confirmed intent; still reject work-review with 0 adopted pages
        st, _ = self.h.json_req("PUT", f"/api/works/{wid}/storyboard", {"spec": sample_storyboard()})
        self.assertEqual(st, 200)
        st, _ = self.h.json_req(
            "PUT",
            f"/api/works/{wid}/intent",
            {"intent": {"core_question": "HTTP 与 SSE 如何协作？"}, "expected_revision": 0},
        )
        self.assertEqual(st, 200)
        st, err_wr0 = self.h.json_req("POST", f"/api/works/{wid}/work-review/run", {})
        self.assertEqual(st, 422)
        self.assertIn("成稿", err_wr0["error"])

        sse_sock, sse_init = self._open_sse()
        try:
            # 1. Run narrative review (empty body allowed) -> 200, fresh
            st, nr1 = self.h.json_req("POST", f"/api/works/{wid}/narrative-review/run", body=None)
            self.assertEqual(st, 200)
            self.assertEqual(nr1["kind"], "narrative")
            self.assertFalse(nr1["reused"])
            self.assertFalse(nr1["stale"])
            self.assertEqual(nr1["editorial"]["verdict"], "pass")
            self.assertIn("perceived_story", nr1["blind_read"])

            # 2. Second run without changes -> cache hit (reused=True)
            st, nr2 = self.h.json_req("POST", f"/api/works/{wid}/narrative-review/run", {})
            self.assertEqual(st, 200)
            self.assertTrue(nr2["reused"])
            self.assertEqual(nr2["id"], nr1["id"])

            # 3. Force rerun -> fresh
            st, nr3 = self.h.json_req("POST", f"/api/works/{wid}/narrative-review/run", {"force": True})
            self.assertEqual(st, 200)
            self.assertFalse(nr3["reused"])
            self.assertNotEqual(nr3["id"], nr1["id"])

            # 4. Concurrent POST returns 409 Conflict
            started, release = threading.Event(), threading.Event()
            self.backend.review_started_event = started
            self.backend.block_review_event = release
            holder: dict[str, Any] = {}

            def run_first() -> None:
                holder["resp"] = self.h.json_req(
                    "POST", f"/api/works/{wid}/narrative-review/run", {"force": True},
                )

            t = threading.Thread(target=run_first)
            t.start()
            self.assertTrue(started.wait(timeout=3.0))
            st_409, body_409 = self.h.json_req("POST", f"/api/works/{wid}/narrative-review/run", {})
            self.assertEqual(st_409, 409)
            self.assertIn("error", body_409)
            release.set()
            t.join(timeout=5.0)
            self.backend.review_started_event = None
            self.backend.block_review_event = None
            self.assertEqual(holder["resp"][0], 200)

            # 5. Draw and adopt page-1, then run finished work review
            st, draw_res = self.h.json_req("POST", f"/api/works/{wid}/draw", {"page_keys": ["page-1"]})
            self.assertEqual(st, 200)
            self.assertIn("id", draw_res)
            self.assertTrue(self.h.app.pipeline.wait_active(timeout=5.0))
            st, det = self.h.json_req("GET", f"/api/works/{wid}")
            self.assertEqual(st, 200)
            cands = det["pages"][0]["candidates"]
            self.assertEqual(len(cands), 1)
            cand_id = cands[0]["id"]
            st, _ = self.h.json_req("POST", f"/api/works/{wid}/pages/page-1/adopt", {"candidate_id": cand_id})
            self.assertEqual(st, 200)

            st, wr1 = self.h.json_req("POST", f"/api/works/{wid}/work-review/run", body=None)
            self.assertEqual(st, 200)
            self.assertEqual(wr1["kind"], "finished")
            self.assertFalse(wr1["reused"])
            self.assertFalse(wr1["stale"])
            self.assertEqual(wr1["editorial"]["visual_consistency"], "pass")
            self.assertEqual(len(self.backend.last_work_review_images), 1)
            self.assertTrue(self.backend.last_work_review_images[0].is_file())

            # 6. GET /api/works/:wid aggregates both fresh reviews
            st, detail_fresh = self.h.json_req("GET", f"/api/works/{wid}")
            self.assertEqual(st, 200)
            self.assertFalse(detail_fresh["narrative_review"]["stale"])
            self.assertFalse(detail_fresh["work_review"]["stale"])

            # 7. Updating intent marks BOTH narrative_review and work_review stale
            st, _ = self.h.json_req(
                "PUT",
                f"/api/works/{wid}/intent",
                {"intent": {"core_question": "更新后的核心问题"}, "expected_revision": 1},
            )
            self.assertEqual(st, 200)
            st, detail_stale = self.h.json_req("GET", f"/api/works/{wid}")
            self.assertEqual(st, 200)
            self.assertTrue(detail_stale["narrative_review"]["stale"])
            self.assertIn("创作意图已更新", detail_stale["narrative_review"]["stale_reasons"])
            self.assertTrue(detail_stale["work_review"]["stale"])
            self.assertIn("创作意图已更新", detail_stale["work_review"]["stale_reasons"])

            # 8. Verify live SSE events for both reviews (chat.progress + review.updated)
            events, _ = read_sse_events(
                sse_sock,
                initial=sse_init,
                stop_after=lambda evs, _c: (
                    any(n == "review.updated" and pl.get("kind") == "narrative" for n, pl in evs)
                    and any(n == "review.updated" and pl.get("kind") == "finished" for n, pl in evs)
                ),
                timeout=3.0,
            )
            rev_kinds = [pl["kind"] for n, pl in events if n == "review.updated" and pl.get("work_id") == wid]
            self.assertIn("narrative", rev_kinds)
            self.assertIn("finished", rev_kinds)
            prog_kinds = {pl["kind"] for n, pl in events if n == "chat.progress" and pl.get("work_id") == wid}
            self.assertIn("narrative_review", prog_kinds)
            self.assertIn("work_review", prog_kinds)
        finally:
            sse_sock.close()

    def test_discussion_focus_research_notes_and_validation_over_rest(self) -> None:
        st, work = self.h.json_req("POST", "/api/works", {"title": "未命名主题"})
        self.assertEqual(st, 200)
        wid = work["id"]

        # 1. Invalid discussion_focus -> 422
        st, err = self.h.json_req("POST", f"/api/works/{wid}/messages", {"text": "聊聊", "discussion_focus": "bogus"})
        self.assertEqual(st, 422)
        self.assertIn("讨论重点", err["error"])

        # 2. Mutually exclusive with publication_context -> 422
        st, err = self.h.json_req(
            "POST",
            f"/api/works/{wid}/messages",
            {"text": "聊聊发布", "publication_context": {"mode": "discuss"}, "discussion_focus": "topic"},
        )
        self.assertEqual(st, 422)
        self.assertIn("不能同时指定创作讨论重点", err["error"])

        # 3. Research focus returns cleaned reply + used_search + research_notes metadata and persists to detail
        st, res = self.h.json_req(
            "POST",
            f"/api/works/{wid}/messages",
            {"text": "帮我查一下 SSE 协议的事实要点", "discussion_focus": "research"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(res["user_message"]["meta"], {"discussion_focus": "research"})
        self.assertEqual(res["assistant_message"]["content"], "已查证 SSE 协议要点。")
        self.assertEqual(res["assistant_message"]["meta"]["discussion_focus"], "research")
        self.assertTrue(res["assistant_message"]["meta"]["used_search"])
        self.assertEqual(res["assistant_message"]["meta"]["research_notes"]["title"], "SSE 协议资料要点")
        self.assertIn("EventSource", res["assistant_message"]["meta"]["research_notes"]["notes"])

        st, detail = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        self.assertEqual(detail["messages"][-1]["meta"]["research_notes"]["title"], "SSE 协议资料要点")

    def test_message_edit_retry_and_discussion_cancel_over_rest(self) -> None:
        st, work = self.h.json_req("POST", "/api/works", {"title": "会话回溯测试"})
        self.assertEqual(st, 200)
        wid = work["id"]

        st, m1 = self.h.json_req("POST", f"/api/works/{wid}/messages", {"text": "第一问：聊聊选题"})
        self.assertEqual(st, 200)
        st, _m2 = self.h.json_req("POST", f"/api/works/{wid}/messages", {"text": "第二问：深入展开"})
        self.assertEqual(st, 200)
        u1_id = m1["user_message"]["id"]

        # Invalid & missing IDs fail cleanly
        st, _ = self.h.json_req("POST", f"/api/works/{wid}/messages/not-int/retry", body=None)
        self.assertEqual(st, 422)
        st, _ = self.h.json_req("POST", f"/api/works/{wid}/messages/999999/retry", body=None)
        self.assertEqual(st, 404)

        # Edit turn 1 with discussion_focus=research -> truncates 3 messages and generates research reply
        st, edited = self.h.json_req(
            "POST",
            f"/api/works/{wid}/messages/{u1_id}/edit",
            {"text": "修改第一问：帮我查 SSE 协议资料", "discussion_focus": "research"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(edited["deleted_count"], 3)
        self.assertEqual(edited["user_message"]["content"], "修改第一问：帮我查 SSE 协议资料")
        self.assertTrue(edited["assistant_message"]["meta"]["used_search"])

        # Editing assistant message rejected with 422
        a1_id = edited["assistant_message"]["id"]
        st, _ = self.h.json_req("POST", f"/api/works/{wid}/messages/{a1_id}/edit", {"text": "不应成功"})
        self.assertEqual(st, 422)

        # Retry from assistant message ID with empty body keeps research focus
        st, retried = self.h.json_req("POST", f"/api/works/{wid}/messages/{a1_id}/retry", body=None)
        self.assertEqual(st, 200)
        self.assertEqual(retried["deleted_count"], 1)
        self.assertEqual(retried["user_message"]["id"], u1_id)
        self.assertTrue(retried["assistant_message"]["meta"]["used_search"])

        # Cancel in-flight discussion -> returns stopped=True & preserves streamed prefix; idle cancel returns cancelled=False
        self.h.backend.block_discussion_event = threading.Event()
        self.h.backend.discussion_started_event = threading.Event()
        holder: dict[str, Any] = {}

        def send_slow() -> None:
            holder["resp"] = self.h.json_req("POST", f"/api/works/{wid}/messages", {"text": "慢速对话"})

        try:
            t = threading.Thread(target=send_slow)
            t.start()
            self.assertTrue(self.h.backend.discussion_started_event.wait(timeout=3.0))
            st, cancel_res = self.h.json_req("POST", f"/api/works/{wid}/discussion/cancel", body=None)
            self.assertEqual(st, 200)
            self.assertTrue(cancel_res["cancelled"])
            t.join(timeout=5.0)
            st_slow, slow_data = holder["resp"]
            self.assertEqual(st_slow, 200)
            self.assertTrue(slow_data["stopped"])
            self.assertEqual(slow_data["assistant_message"]["content"], "半截已输出内容。")
            self.assertTrue(slow_data["assistant_message"]["meta"]["stopped"])
        finally:
            self.h.backend.block_discussion_event = None
            self.h.backend.discussion_started_event = None

        st, idle_cancel = self.h.json_req("POST", f"/api/works/{wid}/discussion/cancel", body=None)
        self.assertEqual(st, 200)
        self.assertFalse(idle_cancel["cancelled"])

    def test_chat_ops_cancel_storyboard_restore_and_craft_rules_rest(self) -> None:
        # Project + work + storyboard rev 1 & rev 2
        st, proj = self.h.json_req("POST", "/api/projects", {"name": "规则系列"})
        self.assertEqual(st, 200)
        pid = proj["id"]
        st, work = self.h.json_req("POST", "/api/works", {"title": "REST 取消与规则测试", "project_id": pid})
        self.assertEqual(st, 200)
        wid = work["id"]
        spec1 = sample_storyboard()
        st, _sb1 = self.h.json_req("PUT", f"/api/works/{wid}/storyboard", {"spec": spec1})
        self.assertEqual(st, 200)
        spec2 = {**spec1, "subtitle": "修订副标题"}
        st, sb2 = self.h.json_req("PUT", f"/api/works/{wid}/storyboard", {"spec": spec2})
        self.assertEqual(st, 200)
        self.assertEqual(sb2["revision"], 2)
        st, det_sb = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        self.assertEqual([h["revision"] for h in det_sb["storyboard"]["history"]], [2, 1])

        # Restore rev 1 -> rev 3
        st, sb_res = self.h.json_req("POST", f"/api/works/{wid}/storyboard/restore", {"revision": 1})
        self.assertEqual(st, 200)
        self.assertEqual(sb_res["revision"], 3)
        self.assertEqual(sb_res["spec"]["subtitle"], spec1["subtitle"])
        st, bad_rev = self.h.json_req("POST", f"/api/works/{wid}/storyboard/restore", {"revision": "1"})
        self.assertEqual(st, 422)
        self.assertIn("revision", bad_rev["error"])

        # Cancel in-flight narrative review via unified POST /chat-ops/cancel & observe active_chat_ops
        self.h.backend.block_review_event = threading.Event()
        self.h.backend.review_started_event = threading.Event()
        holder: dict[str, Any] = {}
        try:
            t = threading.Thread(
                target=lambda: holder.update(resp=self.h.json_req("POST", f"/api/works/{wid}/narrative-review/run", {"force": True}))
            )
            t.start()
            self.assertTrue(self.h.backend.review_started_event.wait(timeout=3.0))
            st, det_busy = self.h.json_req("GET", f"/api/works/{wid}")
            self.assertEqual(st, 200)
            self.assertTrue(any(o["kind"] == "narrative_review" for o in det_busy["active_chat_ops"]))
            st, cancel_res = self.h.json_req("POST", f"/api/works/{wid}/chat-ops/cancel", {"kind": "narrative_review"})
            self.assertEqual(st, 200)
            self.assertTrue(cancel_res["cancelled"])
            t.join(timeout=5.0)
            st_r, r_body = holder["resp"]
            self.assertEqual(st_r, 200)
            self.assertTrue(r_body["stopped"])
            self.assertEqual(r_body["kind"], "narrative_review")
        finally:
            self.h.backend.block_review_event = None
            self.h.backend.review_started_event = None
        st, det_idle = self.h.json_req("GET", f"/api/works/{wid}")
        self.assertEqual(st, 200)
        self.assertEqual(det_idle["active_chat_ops"], [])
        st, idle_cancel = self.h.json_req("POST", f"/api/works/{wid}/chat-ops/cancel", body=None)
        self.assertEqual(st, 200)
        self.assertFalse(idle_cancel["cancelled"])

        # Craft rules REST: POST /api/craft-rules (global + project + dedup), PUT /api/settings (reset), PATCH /api/projects
        st, cr1 = self.h.json_req("POST", "/api/craft-rules", {
            "target": "global", "title": "避免越肩画手", "content": "近距离越肩默认不画双手。", "scope": "all",
        })
        self.assertEqual(st, 200)
        self.assertTrue(cr1["added"])
        self.assertFalse(cr1["duplicate"])
        st, cr_dup = self.h.json_req("POST", "/api/craft-rules", {
            "target": "global", "title": "避免越肩画手", "content": "近距离越肩默认不画双手。", "scope": "all",
        })
        self.assertEqual(st, 200)
        self.assertFalse(cr_dup["added"])
        self.assertTrue(cr_dup["duplicate"])
        st, cr_proj = self.h.json_req("POST", "/api/craft-rules", {
            "target": "project", "project_id": pid, "title": "系列线条要求", "content": "统一柔和墨线。", "scope": "storyboard_draw",
        })
        self.assertEqual(st, 200)
        self.assertTrue(cr_proj["added"])
        st, proj_upd = self.h.json_req("PATCH", f"/api/projects/{pid}", {
            "settings": {"disabled_rule_ids": ["builtin_desk_ergonomics_ots"]},
        })
        self.assertEqual(st, 200)
        self.assertEqual(proj_upd["settings"]["disabled_rule_ids"], ["builtin_desk_ergonomics_ots"])
        st, cr_default = self.h.json_req("POST", "/api/craft-rules", {
            "target": "global", "title": "默认分镜复核规则", "content": "默认只在分镜与复核生效。",
        })
        self.assertEqual(st, 200)
        self.assertEqual(cr_default["rule"]["scope"], "storyboard_review")
        st, s_cur = self.h.json_req("GET", "/api/settings")
        self.assertEqual(st, 200)
        self.assertEqual(s_cur["draw_reasoning_effort"], "low")
        st, bad_de = self.h.json_req("PUT", "/api/settings", {"revision": s_cur["revision"], "draw_reasoning_effort": "xhigh"})
        self.assertEqual(st, 422)
        self.assertIn("绘图推理深度", bad_de["error"])
        st, s_de = self.h.json_req("PUT", "/api/settings", {"revision": s_cur["revision"], "draw_reasoning_effort": "medium"})
        self.assertEqual(st, 200)
        self.assertEqual(s_de["draw_reasoning_effort"], "medium")
        st, s_rst = self.h.json_req("PUT", "/api/settings", {"revision": s_de["revision"], "reset_craft_rules": True})
        self.assertEqual(st, 200)
        self.assertIn(cr1["rule"]["id"], {r["id"] for r in s_rst["craft_rules"]})
        self.assertIn("builtin_panel_density_aspect", {r["id"] for r in s_rst["craft_rules"]})


class TestEntrypointRuntimeAndArchitecture(unittest.TestCase):
    def test_default_data_root_cross_platform(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("COMIC_DATA_ROOT", "XDG_DATA_HOME")
        }
        # 1. COMIC_DATA_ROOT override takes precedence on any platform
        with (
            mock.patch.dict(
                os.environ, {**clean_env, "COMIC_DATA_ROOT": "~/custom-comics"}, clear=True
            ),
            mock.patch.object(sys, "platform", "linux"),
        ):
            self.assertEqual(
                cli.default_data_root(), Path("~/custom-comics").expanduser()
            )

        # 2. macOS default -> ~/Library/Application Support/ComicWorkbench
        with (
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch.object(sys, "platform", "darwin"),
        ):
            self.assertEqual(
                cli.default_data_root(),
                Path.home() / "Library" / "Application Support" / "ComicWorkbench",
            )

        # 3. Linux without XDG_DATA_HOME -> ~/.local/share/ComicWorkbench
        with (
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch.object(sys, "platform", "linux"),
        ):
            self.assertEqual(
                cli.default_data_root(),
                Path.home() / ".local" / "share" / "ComicWorkbench",
            )

        # 4. Linux with XDG_DATA_HOME -> $XDG_DATA_HOME/ComicWorkbench
        with (
            mock.patch.dict(
                os.environ, {**clean_env, "XDG_DATA_HOME": "/tmp/xdg-data"}, clear=True
            ),
            mock.patch.object(sys, "platform", "linux"),
        ):
            self.assertEqual(
                cli.default_data_root(),
                Path("/tmp/xdg-data") / "ComicWorkbench",
            )

    def test_comic_studio_rejects_legacy_root_and_nonempty_v08_db(self) -> None:
        script = str(ROOT / "scripts" / "comic_studio.py")
        with tempfile.TemporaryDirectory(prefix="cw-v1-legacy-json-") as td:
            root = Path(td)
            (root / "workbench.json").write_text("{}", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-B", script, str(root)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("旧作品目录不会被转换", proc.stderr + proc.stdout)

        with tempfile.TemporaryDirectory(prefix="cw-v1-legacy-db-") as td:
            root = Path(td)
            db_path = root / "workbench.sqlite3"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE works (id TEXT PRIMARY KEY)")
            conn.execute("INSERT INTO works(id) VALUES('legacy-work-1')")
            conn.commit()
            conn.close()

            proc = subprocess.run(
                [sys.executable, "-B", script, str(root)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("旧版 0.8", proc.stderr + proc.stdout)
            # Confirm legacy row was NOT modified or destroyed
            conn = sqlite3.connect(db_path)
            count = conn.execute("SELECT COUNT(*) FROM works").fetchone()[0]
            conn.close()
            self.assertEqual(count, 1)

    def test_runtime_content_digest_covers_nested_assets_js(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cw-v1-digest-") as td:
            src = Path(td)
            (src / "comic_workbench").mkdir()
            (src / "assets" / "js").mkdir(parents=True)
            (src / "scripts").mkdir()
            (src / "comic_workbench" / "app.py").write_text("x = 1\n", encoding="utf-8")
            (src / "assets" / "js" / "app.js").write_text("export const v = 1;\n", encoding="utf-8")
            (src / "scripts" / "comic_studio.py").write_text("y = 1\n", encoding="utf-8")
            (src / "scripts" / "test_ignored.py").write_text("z = 1\n", encoding="utf-8")

            d1 = runtime.content_digest(src)
            # Changing test_*.py does not alter digest
            (src / "scripts" / "test_ignored.py").write_text("z = 2\n", encoding="utf-8")
            self.assertEqual(runtime.content_digest(src), d1)
            # Changing nested assets/js/app.js DOES alter digest
            (src / "assets" / "js" / "app.js").write_text("export const v = 2;\n", encoding="utf-8")
            self.assertNotEqual(runtime.content_digest(src), d1)

    def test_ast_zero_deleted_legacy_imports_and_strict_line_caps(self) -> None:
        # Verify strict line caps
        sse_lines = len((ROOT / "comic_workbench" / "sse.py").read_text(encoding="utf-8").splitlines())
        server_lines = len((ROOT / "comic_workbench" / "server.py").read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(sse_lines, 120, f"sse.py exceeds 120 lines: {sse_lines}")
        self.assertLessEqual(server_lines, 420, f"server.py exceeds 420 lines: {server_lines}")

        # Verify zero deleted legacy 0.8.0 modules exist or are imported anywhere
        pkg_dir = ROOT / "comic_workbench"
        for mod in DELETED_LEGACY_MODULES:
            self.assertFalse((pkg_dir / f"{mod}.py").exists(), f"Legacy module still exists: {mod}")
            self.assertFalse((pkg_dir / mod).exists(), f"Legacy package still exists: {mod}")

        py_files = [
            *pkg_dir.rglob("*.py"),
            *(
                p
                for p in (ROOT / "scripts").glob("*.py")
                if p.name != "package_desktop.py"
            ),
            *HERE.glob("*.py"),
        ]
        for path in py_files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        parts = alias.name.split(".")
                        if parts[0] == "comic_workbench" and len(parts) >= 2:
                            self.assertNotIn(parts[1], DELETED_LEGACY_MODULES, f"{path}: {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod_name = node.module or ""
                    if node.level > 0:
                        top = mod_name.split(".")[0] if mod_name else ""
                        if top:
                            self.assertNotIn(top, DELETED_LEGACY_MODULES, f"{path}: .{mod_name}")
                        for alias in node.names:
                            if not top:
                                self.assertNotIn(alias.name, DELETED_LEGACY_MODULES, f"{path}: .{alias.name}")
                    elif mod_name == "comic_workbench":
                        for alias in node.names:
                            self.assertNotIn(alias.name, DELETED_LEGACY_MODULES, f"{path}: {mod_name}.{alias.name}")
                    elif mod_name.startswith("comic_workbench."):
                        sub = mod_name.split(".")[1]
                        self.assertNotIn(sub, DELETED_LEGACY_MODULES, f"{path}: {mod_name}")

        # Verify sse.py and server.py internal import boundaries
        def local_imports(path: Path) -> set[str]:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            mods: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level > 0:
                    if node.module:
                        mods.add(node.module.split(".")[0])
                    else:
                        mods.update(a.name for a in node.names)
            return mods

        self.assertEqual(local_imports(pkg_dir / "sse.py"), {"models"})
        self.assertEqual(
            local_imports(pkg_dir / "server.py"),
            {"app", "backend", "db", "models", "runtime", "sse"},
        )
        self.assertEqual(
            local_imports(pkg_dir / "cli.py"),
            {"app", "db", "models", "runtime", "server"},
        )
        self.assertEqual(local_imports(pkg_dir / "__main__.py"), {"cli"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
