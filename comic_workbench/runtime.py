"""Public local runtime identity, without credentials or session URLs."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

_DIGEST_FOLDERS = ("comic_workbench", "assets", "scripts")
_DIGEST_SUFFIXES = frozenset({".py", ".js", ".css", ".html", ".m", ".command"})


def content_digest(source: str | Path) -> str:
    """Compute a deterministic SHA-256 digest of runtime source and asset files."""
    root = Path(source)
    digest = hashlib.sha256()
    paths: list[Path] = []
    for folder in _DIGEST_FOLDERS:
        base = root / folder
        if not base.is_dir():
            continue
        paths.extend(
            p for p in base.rglob("*")
            if p.is_file()
            and p.suffix in _DIGEST_SUFFIXES
            and not p.name.startswith("test_")
            and "__pycache__" not in p.parts
        )
    for path in sorted(paths, key=lambda p: p.relative_to(root).as_posix()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def build_info() -> dict[str, Any]:
    """Return package build metadata if packaged, or live source digest otherwise."""
    source = Path(__file__).resolve().parents[1]
    path = source / "build-info.json"
    if path.is_file():
        info = json.loads(path.read_text(encoding="utf-8"))
        return {**info, "kind": "package", "label": "构建 " + str(info["id"])}
    return {
        "kind": "source",
        "id": "source",
        "label": "源码，尚未打包",
        "content_sha256": content_digest(source),
        "commit": "",
        "dirty": None,
    }


def identity(root: str | Path) -> dict[str, Any]:
    """Return non-sensitive runtime identity for loopback build verification."""
    return {
        "build": build_info(),
        "data_directory": str(Path(root).resolve()),
        "runtime_directory": str(Path(__file__).resolve().parents[1]),
        "pid": os.getpid(),
    }
