"""Loopback REST + SSE HTTP server for Comic Workbench v1.0."""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import runtime
from .app import WorkbenchApp
from .backend import ExecutionError
from .db import ConflictError, NotFoundError
from .models import stable_json
from .sse import SSEHub

ASSETS = Path(__file__).resolve().parent.parent / "assets"
JSON_CT, JS_CT = "application/json; charset=utf-8", "application/javascript; charset=utf-8"
MAX_BODY, REF_BODY_MAX = 524_288, ((8_000_000 + 2) // 3) * 4 + 65_536
CHAT_BODY_MAX = ((20_000_000 + 2) // 3) * 4 + 262_144
_CSP = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'"
STATIC_FILES: dict[str, str] = {
    "index.html": "text/html; charset=utf-8", "style.css": "text/css; charset=utf-8",
    **{f"js/{n}.js": JS_CT for n in ("app", "api", "markdown", "sidebar", "chat", "storyboard", "gallery", "publication", "settings")},
}


def _bad(msg: str) -> NoReturn:
    raise ValueError(msg)


def _req_str(p: dict[str, Any], k: str) -> str:
    return p[k] if k in p and isinstance(p[k], str) else _bad(f"参数 {k} 必须是文字。")


def _opt_str(p: dict[str, Any], k: str, default: str | None = "") -> Any:
    if k not in p or (default is None and p[k] is None):
        return default
    return p[k] if isinstance(p[k], str) else _bad(f"参数 {k} 必须是文字。")


def _opt_bool(p: dict[str, Any], k: str, default: bool = False) -> bool:
    return default if k not in p else (p[k] if isinstance(p[k], bool) else _bad(f"参数 {k} 必须是布尔值。"))


def _opt_str_list(p: dict[str, Any], k: str, default: Any = None) -> Any:
    if k not in p or (default is None and p[k] is None):
        return default
    return p[k] if isinstance(p[k], list) and all(isinstance(x, str) for x in p[k]) else _bad(f"参数 {k} 必须是字符串数组。")


def _opt_dict(p: dict[str, Any], k: str, *, required: bool = False) -> dict[str, Any] | None:
    if k not in p or (not required and p[k] is None):
        return _bad(f"缺少参数 {k}。") if required else None
    return p[k] if isinstance(p[k], dict) else _bad(f"参数 {k} 必须是对象。")


def read_asset(name: str) -> tuple[bytes, str] | None:
    """Return bytes and MIME type for one allowlisted static asset."""
    kind = STATIC_FILES.get(name)
    return (path.read_bytes(), kind) if kind and (path := ASSETS / name).is_file() else None


def _content_disposition(filename: str) -> str:
    ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\;' else "_" for ch in filename).strip() or "download"
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(filename, safe="")}'


def _parse_fingerprint(raw_query: str) -> str | None:
    if not raw_query:
        return None
    query = parse_qs(raw_query, keep_blank_values=True)
    if set(query) - {"fingerprint"}:
        _bad("查询参数无效。")
    vals = query.get("fingerprint") or []
    return None if not vals else (vals[0] if len(vals) == 1 and vals[0] else _bad("导出校验参数无效。"))


def _decode_b64_image(raw: Any, label: str = "参考图") -> bytes:
    if not isinstance(raw, str) or not (text := raw.strip()):
        _bad(f"缺少{label}数据。")
    if text.startswith("data:") and ";base64," in text:
        text = text.split(";base64,", 1)[1]
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"{label}编码无效。") from exc


def _parse_chat_images(p: dict[str, Any]) -> list[tuple[bytes, str]] | None:
    if "images" not in p or p["images"] is None:
        return None
    if not isinstance(items := p["images"], list):
        _bad("参数 images 必须是数组。")
    if len(items) > 4:
        _bad("单条消息最多附带 4 张图片。")
    return [(_decode_b64_image(it["data_base64"] if "data_base64" in it else it.get("data"), "图片"), _opt_str(it, "name", "")) if isinstance(it, dict) else _bad("每张图片必须是对象。") for it in items]


def _add_reference(app: WorkbenchApp, owner_type: str, owner_id: str, p: dict[str, Any]) -> dict[str, Any]:
    use_mode = _opt_str(p, "use_mode", "appearance")
    if _opt_bool(p, "adopt", False) or ("source_work_id" in p and "data_base64" not in p and "data" not in p):
        return app.library.adopt_page_as_reference(owner_type, owner_id, _req_str(p, "source_work_id"), _req_str(p, "source_page_key"), use_mode=use_mode)
    raw = _decode_b64_image(p["data_base64"] if "data_base64" in p else p.get("data"))
    return app.library.add_reference_image(owner_type, owner_id, raw, _opt_str(p, "name", ""), use_mode=use_mode)


def _save_intent(app: WorkbenchApp, wid: str, p: dict[str, Any]) -> dict[str, Any]:
    raw = _opt_dict(p, "intent", required=True) if "intent" in p else {k: v for k, v in p.items() if k not in ("expected_revision", "source")}
    return app.chat.save_intent(wid, raw or {}, expected_revision=p.get("expected_revision"), source=_opt_str(p, "source", "manual"))


def _parse_msg_id(raw: str) -> int:
    return int(raw) if raw.isdigit() and int(raw) > 0 else _bad("消息编号必须是正整数。")


class WorkbenchHandler(BaseHTTPRequestHandler):
    """Thin authenticated REST + SSE handler delegating solely to WorkbenchApp."""

    server: WorkbenchServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:
        return None

    def send_data(self, status: int, data: Any, kind: str = JSON_CT, filename: str | None = None) -> None:
        body = stable_json(data).encode("utf-8") if isinstance(data, (dict, list)) else (data.encode("utf-8") if isinstance(data, str) else bytes(data))
        self.send_response(status)
        for k, v in (("Content-Type", kind), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"), ("Content-Security-Policy", _CSP), ("Content-Length", str(len(body)))):
            self.send_header(k, v)
        if filename:
            self.send_header("Content-Disposition", _content_disposition(filename))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _err(self, status: int, msg: str) -> None:
        self.send_data(status, {"error": msg})

    def _host_ok(self) -> bool:
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_address[1]}"

    def allowed(self) -> bool:
        origin = self.headers.get("Origin")
        return self._host_ok() and hmac.compare_digest(self.headers.get("Authorization") or "", f"Bearer {self.server.token}") and (origin is None or origin == f"http://127.0.0.1:{self.server.server_address[1]}")

    def request_url(self) -> Any | None:
        parts = self.requestline.split()
        target = parts[1] if len(parts) >= 2 else ""
        if not target.startswith("/") or target.startswith("//"):
            return self._err(404 if self.allowed() else 403, "请求路径无效。")
        try:
            return urlsplit(self.path)
        except ValueError:
            return self._err(400 if self.allowed() else 403, "请求路径无效。")

    def read_json(self, limit: int = MAX_BODY, *, allow_empty: bool = False) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._err(422, "请求格式不正确。")
        if length == 0 and allow_empty:
            return {}
        if length <= 0 or length > limit:
            return self._err(413 if length > limit else 422, "内容过长。" if length > limit else "请求格式不正确。")
        if self.headers.get_content_type() != "application/json":
            return self._err(415, "请求格式不正确。")
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeError, ValueError):
            return self._err(422, "请求格式不正确。")
        return payload if isinstance(payload, dict) else self._err(422, "请求格式不正确。")

    def _run_guarded(self, action: Any) -> None:
        try:
            action()
        except NotFoundError as exc:
            self._err(404, str(exc))
        except ConflictError as exc:
            self._err(409, str(exc))
        except (ValueError, KeyError, UnicodeError, ExecutionError) as exc:
            self._err(422, str(exc))
        except OSError as exc:
            self._err(500, str(exc))

    def _handle_sse(self) -> None:
        sub_id, q = self.server.hub.subscribe()
        try:
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-cache, no-store"), ("Connection", "keep-alive"), ("X-Content-Type-Options", "nosniff"), ("Content-Security-Policy", _CSP)):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    chunk = q.get(timeout=self.server.sse_heartbeat)
                except queue.Empty:
                    chunk = b": ping\n\n"
                if chunk is None:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.close_connection = True
            self.server.hub.unsubscribe(sub_id)

    def _shutdown(self) -> None:
        self.server.app.check_shutdown()
        self.send_data(200, {"closed": True})
        threading.Thread(target=lambda: (self.server.hub.close(), self.server.shutdown()), daemon=True).start()

    def _begin_write(self) -> list[str] | None:
        if (url := self.request_url()) is None:
            return None
        if not self.allowed():
            return self._err(403, "请双击漫画工作台重新打开。")
        if url.query:
            return self._err(404, "没有这个操作。")
        return [unquote(part) for part in url.path.split("/")[1:]]

    def do_GET(self) -> None:
        if (url := self.request_url()) is None:
            return
        if url.path in ("/", "/favicon.ico") or url.path.startswith("/assets/"):
            if not self._host_ok():
                return self._err(403, "请双击漫画工作台重新打开。")
            if url.path == "/favicon.ico":
                return self.send_data(204, b"")
            asset = read_asset("index.html" if url.path == "/" else url.path[len("/assets/"):])
            return self.send_data(200, asset[0], asset[1]) if asset else self._err(404, "没有这个文件。")
        if not self.allowed():
            return self._err(403, "请双击漫画工作台重新打开。")
        if url.path == "/api/events":
            return self._err(404, "没有这个操作。") if url.query else self._handle_sse()
        self._run_guarded(lambda: self._dispatch_get([unquote(p) for p in url.path.split("/")[1:]], url.query))

    def _dispatch_get(self, parts: list[str], raw_query: str) -> None:
        app = self.server.app
        if len(parts) == 4 and parts[:2] == ["api", "works"] and parts[3] == "export":
            data, name = app.export.export_zip(parts[2], expected_fingerprint=_parse_fingerprint(raw_query))
            return self.send_data(200, data, "application/zip", name)
        if raw_query:
            return self._err(404, "没有这个操作。")
        simple = {
            ("api", "runtime"): lambda: runtime.identity(app.root), ("api", "connection"): app.connection_status,
            ("api", "settings"): app.library.get_settings, ("api", "library"): app.library.list_library, ("api", "trash"): app.library.list_trash,
        }
        if (fn := simple.get(tuple(parts))) is not None:
            return self.send_data(200, fn())
        match parts:
            case ["api", "references", ref_id, "image"]:
                self.send_data(200, *app.library.read_reference_image(ref_id))
            case ["api", "works", wid]:
                self.send_data(200, app.get_work_detail(wid))
            case ["api", "works", wid, "candidates", cid, "image"]:
                self.send_data(200, *app.pipeline.read_candidate_image(wid, cid))
            case ["api", "works", wid, "chat-images", img_id]:
                self.send_data(200, *app.chat.read_chat_image(wid, img_id))
            case _:
                self._err(404, "没有这个操作。")

    def _resolve_post(self, parts: list[str]) -> tuple[Any, int, bool] | None:
        app = self.server.app
        match parts:
            case ["api", "shutdown"]:
                return None, MAX_BODY, True
            case ["api", "trash", "restore"]:
                return (lambda p: app.library.restore_trash(_req_str(p, "kind"), _req_str(p, "id"))), MAX_BODY, False
            case ["api", "trash", "empty"]:
                return (lambda p: app.library.empty_trash(_opt_str(p, "kind", None), _opt_str(p, "id", None))), MAX_BODY, True
            case ["api", "projects"]:
                return (lambda p: app.library.create_project(_req_str(p, "name"), description=_opt_str(p, "description", ""), settings=_opt_dict(p, "settings"))), MAX_BODY, False
            case ["api", ("projects" | "works") as kind, oid, "references"]:
                return (lambda p: _add_reference(app, "project" if kind == "projects" else "work", oid, p)), REF_BODY_MAX, False
            case ["api", "works"]:
                return (lambda p: app.library.create_work(title=_opt_str(p, "title", "未命名主题"), project_id=_opt_str(p, "project_id", None))), MAX_BODY, True
            case ["api", "works", wid, "messages"]:
                return (lambda p: app.chat.send_message(wid, _opt_str(p, "text", ""), candidate_id=_opt_str(p, "candidate_id", ""), page_key=_opt_str(p, "page_key", ""), publication_context=_opt_dict(p, "publication_context"), images=_parse_chat_images(p), discussion_focus=_opt_str(p, "discussion_focus", ""))), CHAT_BODY_MAX, False
            case ["api", "works", wid, "messages", mid, "retry"]:
                return (lambda p: app.chat.retry_message(wid, _parse_msg_id(mid), discussion_focus=_opt_str(p, "discussion_focus", ""))), MAX_BODY, True
            case ["api", "works", wid, "messages", mid, "edit"]:
                return (lambda p: app.chat.edit_message(wid, _parse_msg_id(mid), _req_str(p, "text"), discussion_focus=_opt_str(p, "discussion_focus", ""))), MAX_BODY, False
            case ["api", "works", wid, "discussion", "cancel"]:
                return (lambda _p: app.chat.cancel_discussion(wid)), MAX_BODY, True
            case ["api", "works", wid, "chat-ops", "cancel"]:
                return (lambda p: app.chat.cancel_operation(wid, kind=_opt_str(p, "kind", ""))), MAX_BODY, True
            case ["api", "craft-rules"]:
                return (lambda p: app.library.add_craft_rule(_opt_str(p, "target", "global"), _req_str(p, "title"), _req_str(p, "content"), scope=_opt_str(p, "scope", "storyboard_review"), project_id=_opt_str(p, "project_id", None), source=_opt_str(p, "source", "distilled"))), MAX_BODY, False
            case ["api", "works", wid, "intent", "extract"]:
                return (lambda p: app.chat.extract_intent(wid, _opt_str(p, "instruction", ""))), MAX_BODY, True
            case ["api", "works", wid, "intent", "restore"]:
                return (lambda p: app.chat.restore_intent(wid, p["revision"] if "revision" in p and type(p["revision"]) is int else _bad("参数 revision 必须是整数。"))), MAX_BODY, False
            case ["api", "works", wid, "storyboard", "generate"]:
                return (lambda p: app.chat.generate_storyboard(wid, _opt_str(p, "instruction", ""))), MAX_BODY, True
            case ["api", "works", wid, "storyboard", "restore"]:
                return (lambda p: app.chat.restore_storyboard(wid, p["revision"] if "revision" in p and type(p["revision"]) is int else _bad("参数 revision 必须是整数。"))), MAX_BODY, False
            case ["api", "works", wid, "storyboard", "pages", pk, "rewrite"]:
                return (lambda p: app.chat.rewrite_page(wid, pk, _req_str(p, "instruction"))), MAX_BODY, False
            case ["api", "works", wid, "narrative-review", "run"]:
                return (lambda p: app.chat.run_narrative_review(wid, force=_opt_bool(p, "force", False))), MAX_BODY, True
            case ["api", "works", wid, "work-review", "run"]:
                return (lambda p: app.chat.run_work_review(wid, force=_opt_bool(p, "force", False))), MAX_BODY, True
            case ["api", "works", wid, "draw"]:
                return (lambda p: app.pipeline.start_draw(wid, page_keys=_opt_str_list(p, "page_keys", None), request_id=_opt_str(p, "request_id", ""))), MAX_BODY, True
            case ["api", "works", wid, "pages", pk, "revise"]:
                return (lambda p: app.pipeline.revise_page(wid, pk, _req_str(p, "candidate_id"), selected_issue_ids=_opt_str_list(p, "selected_issue_ids", ()), note=_opt_str(p, "note", ""), request_id=_opt_str(p, "request_id", ""), refine_prompt=_opt_bool(p, "refine_prompt", False))), MAX_BODY, False
            case ["api", "works", wid, "pages", pk, "redraw"]:
                return (lambda p: app.pipeline.redraw_page(wid, pk, request_id=_opt_str(p, "request_id", ""), note=_opt_str(p, "note", ""), refine_prompt=_opt_bool(p, "refine_prompt", False), source_candidate_id=_opt_str(p, "source_candidate_id", ""))), MAX_BODY, True
            case ["api", "works", wid, "pages", pk, "adopt"]:
                return (lambda p: app.pipeline.adopt_candidate(wid, pk, _req_str(p, "candidate_id"))), MAX_BODY, False
            case ["api", "works", wid, "pages", "adopt-all"]:
                return (lambda p: app.pipeline.adopt_candidates(wid, p["items"] if isinstance(p.get("items"), list) else _bad("参数 items 必须是数组。"))), MAX_BODY, False
            case ["api", "works", wid, "candidates", cid, "check"]:
                return (lambda p: app.pipeline.check_candidate(wid, cid, deep_review=_opt_bool(p, "deep_review", False), request_id=_opt_str(p, "request_id", ""))), MAX_BODY, True
            case ["api", "works", wid, "publication", "generate"]:
                return (lambda p: app.chat.generate_publication(wid, requirements=_opt_str(p, "requirements", None), instruction=_opt_str(p, "instruction", ""), record_in_chat=_opt_bool(p, "record_in_chat", False), focus_option=_opt_dict(p, "focus_option"))), MAX_BODY, True
            case ["api", "works", wid, "publication", "options"]:
                return (lambda p: app.chat.add_publication_option(wid, _req_str(p, "part"), _req_str(p, "text"), angle=_opt_str(p, "angle", ""), requirements=_opt_str(p, "requirements", None))), MAX_BODY, False
            case ["api", "jobs", jid, "cancel"]:
                return (lambda _p: app.pipeline.cancel_job(jid)), MAX_BODY, True
            case ["api", "jobs", jid, "respond"]:
                return (lambda p: app.pipeline.respond_interaction(jid, _req_str(p, "request_id"), _opt_dict(p, "answer", required=True) or {})), MAX_BODY, False
            case _:
                return None

    def do_POST(self) -> None:
        if (parts := self._begin_write()) is None:
            return
        if (route := self._resolve_post(parts)) is None:
            return self._err(404, "没有这个操作。")
        fn, limit, allow_empty = route
        if (payload := self.read_json(limit, allow_empty=allow_empty)) is not None:
            self._run_guarded(self._shutdown if fn is None else (lambda: self.send_data(200, fn(payload))))

    def do_PUT(self) -> None:
        if (parts := self._begin_write()) is None:
            return
        app = self.server.app
        match parts:
            case ["api", "settings"]:
                fn: Any = app.library.update_settings
            case ["api", "works", wid, "draft"]:
                fn = lambda p: app.library.update_work(wid, composer_draft=_req_str(p, "text"))
            case ["api", "works", wid, "materials"]:
                fn = lambda p: app.library.update_work(wid, materials=_req_str(p, "text"))
            case ["api", "works", wid, "intent"]:
                fn = lambda p: _save_intent(app, wid, p)
            case ["api", "works", wid, "storyboard"]:
                fn = lambda p: app.chat.save_storyboard(wid, _opt_dict(p, "spec", required=True) if "spec" in p else p)
            case ["api", "works", wid, "publication", "selection"]:
                fn = lambda p: app.chat.select_publication(wid, _opt_dict(p, "selection", required=True) if "selection" in p else {k: v for k, v in p.items() if k != "requirements"}, requirements=_opt_str(p, "requirements", None))
            case _:
                return self._err(404, "没有这个操作。")
        if (payload := self.read_json()) is not None:
            self._run_guarded(lambda: self.send_data(200, fn(payload)))

    def do_PATCH(self) -> None:
        if (parts := self._begin_write()) is None:
            return
        app = self.server.app
        match parts:
            case ["api", "projects", pid]:
                if (p := self.read_json()) is not None:
                    self._run_guarded(lambda: self.send_data(200, app.library.update_project(pid, name=_req_str(p, "name") if "name" in p else None, description=_req_str(p, "description") if "description" in p else None, settings=_opt_dict(p, "settings", required=True) if "settings" in p else None)))
            case ["api", "works", wid]:
                if (p := self.read_json()) is not None:
                    self._run_guarded(lambda: self.send_data(200, app.library.update_work(wid, **{k: _req_str(p, k) for k in ("title", "materials", "composer_draft") if k in p}, **({"project_id": _opt_str(p, "project_id", None)} if "project_id" in p else {}))))
            case _:
                self._err(404, "没有这个操作。")

    def do_DELETE(self) -> None:
        if (parts := self._begin_write()) is None:
            return
        app = self.server.app
        match parts:
            case ["api", "projects", pid]:
                self._run_guarded(lambda: self.send_data(200, app.library.delete_project(pid)))
            case ["api", "works", wid]:
                self._run_guarded(lambda: self.send_data(200, app.library.delete_work(wid)))
            case ["api", ("projects" | "works") as kind, oid, "references", ref_id]:
                otype = "project" if kind == "projects" else "work"
                self._run_guarded(lambda: (app.library.delete_reference_image(ref_id, owner_type=otype, owner_id=oid), self.send_data(200, {"deleted": True, "id": ref_id})))
            case _:
                self._err(404, "没有这个操作。")


class WorkbenchServer(ThreadingHTTPServer):
    """Multi-threaded loopback HTTP/SSE server bound to one WorkbenchApp."""

    daemon_threads = True
    allow_reuse_address = True
    sse_heartbeat = 15.0

    def __init__(self, address: tuple[str, int], app: WorkbenchApp, token: str, *, sse_heartbeat: float = 15.0) -> None:
        self.app, self.token, self.hub, self.sse_heartbeat = app, token, SSEHub(), sse_heartbeat
        super().__init__(address, WorkbenchHandler)
        self.app.set_emitter(self.hub.publish)

    def server_close(self) -> None:
        self.hub.close()
        self.app.set_emitter(None)
        super().server_close()
