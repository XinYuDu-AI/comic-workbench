#!/usr/bin/env python3
"""Run the offline v1.0 regression suites. Paths resolve from this file, not cwd.

COMIC_TEST_SUITES is an internal test seam. When unset, the fixed suite manifest
below runs directly without scanning.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
TESTS = REPO / "tests"
DEFAULT_TIMEOUT = 600
DEFAULT_NAMES: tuple[str, ...] = (
    "test_v1_db_models.py",
    "test_v1_backend.py",
    "test_v1_text_check.py",
    "test_v1_services.py",
    "test_v1_pipeline.py",
    "test_v1_http_sse.py",
    "test_v1_frontend.js",
    "test_v1_packaging.py",
)


def command_for(path: str | Path) -> list[str]:
    target = Path(path)
    if target.suffix == ".py":
        return [sys.executable, "-B", str(target)]
    if target.suffix == ".js":
        return ["node", "--test", str(target)]
    raise ValueError("测试套件需要是 .py 或 .js 文件。")


def default_suites() -> list[tuple[str, list[str]]]:
    return [(name, command_for(TESTS / name)) for name in DEFAULT_NAMES]


def suites_from_env() -> list[tuple[str, list[str]]]:
    raw = os.environ.get("COMIC_TEST_SUITES")
    if not raw:
        return default_suites()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("COMIC_TEST_SUITES 不是有效的测试清单。") from exc
    if not isinstance(payload, list) or not payload:
        raise ValueError("COMIC_TEST_SUITES 需要是非空清单。")
    suites: list[tuple[str, list[str]]] = []
    for item in payload:
        if isinstance(item, str):
            path = Path(item)
            suites.append((path.name, command_for(path)))
        elif (
            isinstance(item, dict)
            and isinstance(item.get("name"), str)
            and isinstance(item.get("argv"), list)
        ):
            if not item["argv"] or any(not isinstance(part, str) for part in item["argv"]):
                raise ValueError("替身套件的命令无效。")
            suites.append((item["name"], item["argv"]))
        else:
            raise TypeError("测试清单中的套件无效。")
    return suites


def python_version() -> str:
    return ".".join(str(part) for part in sys.version_info[:3])


def _parse_version(raw: str) -> tuple[int, ...] | None:
    parts: list[int] = []
    for segment in raw.strip().split("."):
        match = re.match(r"^(\d+)", segment)
        if not match:
            break
        parts.append(int(match.group(1)))
    return tuple(parts) if parts else None


def _pad_versions(
    a: tuple[int, ...], b: tuple[int, ...]
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)), b + (0,) * (width - len(b))


def pillow_status() -> tuple[str | None, str | None]:
    try:
        import PIL
    except ImportError:
        return None, "未能导入 Pillow。请按 requirements.txt 安装，测试不会自动安装依赖。"
    spec_op: str | None = None
    spec_ver: str | None = None
    requirements = REPO / "requirements.txt"
    if not requirements.is_file():
        return PIL.__version__, "找不到 requirements.txt，无法核对 Pillow 版本。"
    for line in requirements.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = re.match(
            r"^Pillow\s*(>=|==)\s*([0-9]+(?:\.[0-9]+)*)", stripped, re.IGNORECASE
        )
        if match:
            spec_op, spec_ver = match.group(1), match.group(2)
            break
    if spec_op is None or spec_ver is None:
        return PIL.__version__, "requirements.txt 没有指定 Pillow 版本要求。"
    installed_tuple = _parse_version(PIL.__version__)
    required_tuple = _parse_version(spec_ver)
    if installed_tuple is None or required_tuple is None:
        return PIL.__version__, f"无法解析 Pillow 版本（已安装 {PIL.__version__}，要求 {spec_op}{spec_ver}）。"
    inst_pad, req_pad = _pad_versions(installed_tuple, required_tuple)
    ok = inst_pad == req_pad if spec_op == "==" else inst_pad >= req_pad
    if not ok:
        return (
            PIL.__version__,
            f"Pillow 版本是 {PIL.__version__}，requirements.txt 要求 {spec_op}{spec_ver}。",
        )
    return PIL.__version__, None


def node_status() -> tuple[str | None, str | None]:
    executable = shutil.which("node")
    if not executable:
        return None, "找不到 Node。需要 Node 18 或更高版本，测试不会自动安装。"
    result = subprocess.run([executable, "--version"], capture_output=True, text=True, check=False)
    version = (result.stdout or result.stderr).strip()
    digits = version.lstrip("v").split(".")
    try:
        major = int(digits[0])
    except (ValueError, IndexError):
        major = 0
    if result.returncode != 0 or major < 18:
        return version or None, f"Node 版本不可用（{version or '未知'}）。需要 Node 18 或更高版本。"
    return version, None


def environment() -> dict[str, str | None]:
    pillow, _ = pillow_status()
    node, _ = node_status()
    return {"python": python_version(), "pillow": pillow, "node": node}


def preflight_errors(selected: list[tuple[str, list[str]]]) -> list[str]:
    errors: list[str] = []
    if sys.version_info < (3, 10):  # noqa: UP036
        errors.append(f"Python 版本是 {python_version()}，需要 3.10 或更高版本。")
    _, pillow_error = pillow_status()
    if pillow_error:
        errors.append(pillow_error)
    if any(cmd and cmd[0] == "node" for _, cmd in selected):
        _, node_error = node_status()
        if node_error:
            errors.append(node_error)
    return errors


def group_has_members(pgid: int) -> bool:
    """Return True when a member remains, or probe cannot prove the group exited."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def terminate_group(process: subprocess.Popen[Any], grace: float = 2.0) -> None:
    """Stop the whole suite process group after a timeout."""
    pgid = process.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        if process.poll() is None:
            process.wait(timeout=1)
        return
    except PermissionError:
        pass
    deadline = time.monotonic() + grace
    while group_has_members(pgid) and time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if process.poll() is None:
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=min(0.1, remaining))
        else:
            time.sleep(min(0.05, remaining))
    if group_has_members(pgid):
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)
    if process.poll() is None:
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=2)
    settle = time.monotonic() + 2
    while group_has_members(pgid) and time.monotonic() < settle:
        time.sleep(0.05)


def run_suite(name: str, argv: list[str], timeout: float) -> dict[str, Any]:
    started = time.perf_counter()
    print(f"=== {name} ===", flush=True)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        process = subprocess.Popen(argv, start_new_session=True, env=env)
    except OSError as exc:
        dur = round(time.perf_counter() - started, 3)
        print(f"--- {name} error exit=null {dur:.3f}s ---", flush=True)
        print(f"{name} 无法启动：{exc}", file=sys.stderr, flush=True)
        return {"name": name, "status": "error", "exit_code": None, "duration_seconds": dur}
    try:
        exit_code = process.wait(timeout=timeout)
        status = "passed" if exit_code == 0 else "failed"
        code: int | None = exit_code
    except subprocess.TimeoutExpired:
        terminate_group(process)
        status = "timed_out"
        code = None
    duration = round(time.perf_counter() - started, 3)
    shown = "null" if code is None else str(code)
    print(f"--- {name} {status} exit={shown} {duration:.3f}s ---", flush=True)
    return {"name": name, "status": status, "exit_code": code, "duration_seconds": duration}


def overall_status(suites: list[dict[str, Any]]) -> str:
    statuses = {item["status"] for item in suites}
    if statuses == {"passed"}:
        return "passed"
    if "error" in statuses:
        return "error"
    return "failed"


def write_report(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(temporary, path)
    except OSError as exc:
        if temporary.exists():
            with suppress(OSError):
                temporary.unlink()
        raise RuntimeError("报告无法写入，结果没有静默丢弃。") from exc


def validate_report(path: Path | None) -> Path | None:
    if path is None:
        return None
    report = Path(path)
    if not report.is_absolute():
        report = Path.cwd() / report
    if report.exists() and report.is_dir():
        raise ValueError("报告路径是目录，无法写入测试结果。")
    if not report.parent.is_dir():
        raise ValueError("报告目录不存在。请先建立目录；测试不会自动创建报告目录。")
    if not os.access(report.parent, os.W_OK):
        raise ValueError("报告目录不可写。")
    return report


def finish(report: Path | None, payload: dict[str, Any], code: int) -> int:
    if report is not None:
        try:
            write_report(report, payload)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    label = {"passed": "通过", "failed": "失败", "error": "错误"}[payload["overall"]]
    print(f"汇总：{label}", flush=True)
    return code


def timeout_rejection(value: Any) -> str | None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        return "超时需要是有限且大于零的秒数。"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="运行漫画工作台的离线程序回归。")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help="每个套件的秒数上限，必须是有限正数。",
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="可选的 JSON 报告路径。相对路径按当前工作目录解析。",
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    rejection = timeout_rejection(args.timeout)
    if rejection:
        print(rejection, file=sys.stderr)
        return 2
    try:
        report = validate_report(args.report)
        selected = suites_from_env()
    except (ValueError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    problems = preflight_errors(selected)
    detected = environment()
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        return finish(report, {"overall": "error", "environment": detected, "suites": []}, 2)
    results = [run_suite(name, command, args.timeout) for name, command in selected]
    status = overall_status(results)
    code = 0 if status == "passed" else 1
    return finish(report, {"overall": status, "environment": detected, "suites": results}, code)


if __name__ == "__main__":
    sys.exit(main())
