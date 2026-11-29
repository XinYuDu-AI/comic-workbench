"""Cross-platform local CLI entrypoint for Comic Workbench v1.0."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

if sys.version_info < (3, 10):  # noqa: UP036
    raise SystemExit("工作台需要 Python 3.10 或更高版本。")

from .app import WorkbenchApp
from .db import SchemaIncompatibleError, atomic_write_text
from .models import stable_json
from .runtime import build_info
from .server import WorkbenchHandler, WorkbenchServer


def default_data_root() -> Path:
    """Return the platform-appropriate default data directory for the workbench."""
    env_root = os.environ.get("COMIC_DATA_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ComicWorkbench"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "share")
    return base / "ComicWorkbench"


DEFAULT_ROOT = default_data_root()

__all__ = [
    "DEFAULT_ROOT",
    "WorkbenchApp",
    "WorkbenchHandler",
    "WorkbenchServer",
    "default_data_root",
    "main",
]


def _try_reopen(instance: Path, root: Path, open_browser: bool) -> bool:
    if not instance.exists():
        return False
    try:
        old = json.loads(instance.read_text(encoding="utf-8"))
        parsed = urlsplit(old["base"])
        if parsed.hostname != "127.0.0.1" or parsed.scheme != "http":
            return False
        req = urllib.request.Request(
            old["base"] + "/api/runtime",
            headers={"Authorization": "Bearer " + old["token"]},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=2) as res:
            if res.status == 200:
                active = json.load(res)
                expected = build_info()
                active_build = active.get("build") or {}
                if active.get("data_directory") != str(root) or any(
                    active_build.get(k) != expected.get(k)
                    for k in ("id", "content_sha256")
                ):
                    raise SystemExit(
                        "已有另一个构建的工作台正在使用此作品库。请先在原窗口退出工作台，"
                        "再从日常入口打开；没有连接到旧服务。"
                    )
                if open_browser:
                    webbrowser.open(old["url"])
                print("已打开现有漫画工作台。", flush=True)
                return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise SystemExit(
                "现有工作台无法核对构建。请先在原窗口退出工作台，再打开新入口。"
            ) from exc
    except (ValueError, OSError, KeyError):
        return False
    return False


def main(argv: list[str] | None = None) -> None:
    if sys.version_info < (3, 10):  # noqa: UP036
        raise SystemExit("工作台需要 Python 3.10 或更高版本。")
    ap = argparse.ArgumentParser(description="启动漫画工作台 v1.0 本地服务。")
    ap.add_argument(
        "root",
        type=Path,
        nargs="?",
        default=None,
        help="作品库数据目录（默认读取 COMIC_DATA_ROOT 或系统应用数据目录）。",
    )
    ap.add_argument(
        "--open",
        action="store_true",
        help="启动后自动在默认浏览器中打开工作台。",
    )
    args = ap.parse_args(argv)
    raw_root = args.root if args.root is not None else default_data_root()
    root = raw_root.expanduser().resolve()
    if (root / "workbench.json").exists():
        raise SystemExit("请使用新入口打开独立工作台。旧作品目录不会被转换。")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    instance = root / ".studio-session.json"

    with (root / ".studio.lock").open("a", encoding="utf-8") as lockfile:
        try:
            fcntl.flock(lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            for _attempt in range(10):
                if _try_reopen(instance, root, args.open):
                    return
                time.sleep(0.3)
            raise SystemExit("工作台正在启动，请稍候再打开。") from None

        try:
            app = WorkbenchApp(root)
        except SchemaIncompatibleError as exc:
            raise SystemExit(str(exc)) from exc

        token = secrets.token_urlsafe(32)
        server: WorkbenchServer | None = None
        try:
            server = WorkbenchServer(("127.0.0.1", 0), app, token)
            base = f"http://127.0.0.1:{server.server_address[1]}"
            url = base + "/#" + token
            atomic_write_text(
                instance,
                stable_json(
                    {"base": base, "url": url, "token": token, "pid": os.getpid()}
                ),
            )
            instance.chmod(0o600)
            print("漫画工作台已启动。", flush=True)
            if args.open:
                webbrowser.open(url)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if server is not None:
                server.server_close()
            app.close()
            with suppress(OSError, ValueError):
                if (
                    instance.exists()
                    and json.loads(instance.read_text(encoding="utf-8")).get("token")
                    == token
                ):
                    instance.unlink()
