#!/usr/bin/env python3
"""Package a macOS app bundle; never launches or automates a browser."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

APP_VERSION = "1.0.1"
APP_BUILD = "2"
_COPY_IGNORE = shutil.ignore_patterns(".DS_Store", "__pycache__", "*.pyc")


def _build_info(source: Path) -> dict[str, object]:
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    from comic_workbench.runtime import content_digest

    repo = source
    commit = os.environ.get("COMIC_SOURCE_COMMIT", "").strip()
    dirty = os.environ.get("COMIC_SOURCE_DIRTY", "")
    if not commit:
        try:
            commit = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip()
            dirty = subprocess.check_output(
                ["git", "-C", str(repo), "status", "--porcelain"], text=True
            )
        except (OSError, subprocess.CalledProcessError):
            commit = commit or "unknown"
    digest = hashlib.sha256()
    for path in sorted((source / "comic_workbench").rglob("*.py")):
        digest.update(path.relative_to(source).as_posix().encode())
        digest.update(path.read_bytes())
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    build_id = f"{stamp}-{commit[:12] or 'unknown'}"
    if dirty.strip():
        build_id += "-dirty"
    return {
        "id": build_id,
        "commit": commit,
        "dirty": bool(dirty.strip()),
        "content_sha256": content_digest(source),
        "python_sha256": digest.hexdigest(),
        "version": APP_VERSION,
        "build_number": APP_BUILD,
        "kind": "package",
    }


_CLT_DIR = Path("/Library/Developer/CommandLineTools")


def _compile_launcher(source_m: Path, executable: Path) -> None:
    cmd = [
        "xcrun",
        "clang",
        "-fobjc-arc",
        "-framework",
        "Cocoa",
        str(source_m),
        "-o",
        str(executable),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode == 0:
        return
    if not os.environ.get("DEVELOPER_DIR") and _CLT_DIR.is_dir():
        env = {**os.environ, "DEVELOPER_DIR": str(_CLT_DIR)}
        res2 = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
        if res2.returncode == 0:
            return
        res = res2
    raise SystemExit(
        f"编译原生启动器失败：{res.stderr.strip() or res.stdout.strip()}"
    )


def main(argv: list[str] | None = None) -> None:
    if sys.version_info < (3, 10):  # noqa: UP036
        raise SystemExit("打包需要 Python 3.10 或更高版本。")
    source = Path(__file__).resolve().parent.parent
    repo = source
    parser = argparse.ArgumentParser(description="构建 macOS 漫画工作台应用包。")
    parser.add_argument(
        "project",
        type=Path,
        nargs="?",
        default=repo / "dist",
        help="输出目录，默认输出到仓库 dist/。",
    )
    parser.add_argument(
        "--install-root-link",
        action="store_true",
        default=False,
        help="仅当输出到仓库 dist 目录时，更新仓库根目录的 漫画工作台.app 软链接。",
    )
    args = parser.parse_args(argv)
    project = args.project.resolve()
    if args.install_root_link and project != (repo / "dist").resolve():
        raise SystemExit("只有输出到仓库 dist 目录时才能使用 --install-root-link。")
    if (project / "workbench.json").exists() or "output" in project.parts:
        raise SystemExit("打包目录不能是旧作品数据目录，请使用独立 dist 目录。")
    if sys.platform != "darwin":
        raise SystemExit("此桌面入口用于 macOS；其他平台请直接运行 comic_studio.py。")
    project.mkdir(parents=True, exist_ok=True)
    app = project / "漫画工作台.app"
    launcher = project / "打开漫画工作台.command"
    with tempfile.TemporaryDirectory(prefix="comic-app-") as td:
        target = Path(td) / app.name
        contents = target / "Contents"
        executable = contents / "MacOS" / "ComicWorkbench"
        executable.parent.mkdir(parents=True)
        _compile_launcher(source / "assets/desktop_launcher.m", executable)
        executable.chmod(0o755)
        with (contents / "Info.plist").open("wb") as fh:
            plistlib.dump(
                {
                    "CFBundleName": "漫画工作台",
                    "CFBundleDisplayName": "漫画工作台",
                    "CFBundleIdentifier": "local.comicworkbench.desktop",
                    "CFBundleExecutable": "ComicWorkbench",
                    "CFBundlePackageType": "APPL",
                    "CFBundleVersion": APP_BUILD,
                    "CFBundleShortVersionString": APP_VERSION,
                    "LSUIElement": True,
                    "NSHighResolutionCapable": True,
                },
                fh,
            )
        runtime = contents / "Resources/runtime"
        (runtime / "scripts").mkdir(parents=True)
        (runtime / "python-path.txt").write_text(
            str(Path(sys.executable).absolute()) + "\n", encoding="utf-8"
        )
        for script in sorted((source / "scripts").glob("*.py")):
            if not script.name.startswith("test_"):
                shutil.copy2(script, runtime / "scripts" / script.name)
        shutil.copytree(source / "assets", runtime / "assets", ignore=_COPY_IGNORE)
        shutil.copytree(
            source / "comic_workbench",
            runtime / "comic_workbench",
            ignore=_COPY_IGNORE,
        )
        info = _build_info(source)
        (runtime / "build-info.json").write_text(
            json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print("build", info["id"])
        subprocess.run(
            ["codesign", "--force", "--sign", "-", str(target)],
            check=True,
            capture_output=True,
        )
        if app.exists():
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            backup = project / "backups" / f"desktop-{stamp}"
            backup.mkdir(parents=True)
            shutil.move(str(app), str(backup / app.name))
        shutil.copytree(target, app)
    if launcher.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = project / "backups" / f"launcher-{stamp}"
        backup.mkdir(parents=True)
        shutil.copy2(launcher, backup / launcher.name)
    shutil.copy2(source / "assets/launch.command", launcher)
    launcher.chmod(0o755)
    if args.install_root_link:
        link = repo / app.name
        if link.is_symlink():
            link.unlink()
        if not link.exists():
            link.symlink_to(Path("dist") / app.name)
    print(app)


if __name__ == "__main__":
    main()
