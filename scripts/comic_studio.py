#!/usr/bin/env python3
"""Independent local entrypoint wrapper for Comic Workbench v1.0."""

from __future__ import annotations

import sys
from pathlib import Path

if sys.version_info < (3, 10):  # noqa: UP036
    raise SystemExit("工作台需要 Python 3.10 或更高版本。")

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

from comic_workbench.cli import (
    DEFAULT_ROOT,
    WorkbenchApp,
    WorkbenchHandler,
    WorkbenchServer,
    default_data_root,
    main,
)

__all__ = [
    "DEFAULT_ROOT",
    "WorkbenchApp",
    "WorkbenchHandler",
    "WorkbenchServer",
    "default_data_root",
    "main",
]

if __name__ == "__main__":
    main()
