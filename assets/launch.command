#!/bin/zsh
set -eu
umask 077
export PYTHONDONTWRITEBYTECODE=1
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"
COMIC_ENTRY="${0:A:h}"
COMIC_DATA="${COMIC_DATA_ROOT:-$HOME/Library/Application Support/ComicWorkbench}"
if [[ "$COMIC_DATA" != /* ]]; then
  print -u2 "工作台数据目录必须是绝对路径：$COMIC_DATA"
  exit 1
fi
COMIC_DATA="${COMIC_DATA:a}"
COMIC_PARENT="$COMIC_DATA"
COMIC_SUFFIX=""
while [[ ! -e "$COMIC_PARENT" && "$COMIC_PARENT" != / ]]; do
  COMIC_SUFFIX="/${COMIC_PARENT:t}$COMIC_SUFFIX"
  COMIC_PARENT="${COMIC_PARENT:h}"
done
COMIC_PARENT="${COMIC_PARENT:A}"
COMIC_DATA="${COMIC_PARENT%/}$COMIC_SUFFIX"
if [[ -z "$COMIC_DATA" ]]; then COMIC_DATA=/; fi
if [[ -e "$COMIC_DATA/workbench.json" ]]; then
  print -u2 "请使用新的独立工作台目录。旧作品目录不会被转换：$COMIC_DATA"
  exit 1
fi
export COMIC_DATA_ROOT="$COMIC_DATA"
COMIC_SCRIPT="$COMIC_ENTRY/漫画工作台.app/Contents/Resources/runtime/scripts/comic_studio.py"
if [[ ! -f "$COMIC_SCRIPT" ]]; then
  COMIC_SCRIPT="$COMIC_ENTRY/../scripts/comic_studio.py"
fi
if [[ ! -f "$COMIC_SCRIPT" ]]; then
  print '工作台程序不完整，请重新打包。'
  exit 1
fi
COMIC_RUNTIME_ROOT="${COMIC_SCRIPT:A:h:h}"
COMIC_RUNTIME=""
COMIC_PACKAGED_PYTHON="/nonexistent"
if [[ -f "$COMIC_RUNTIME_ROOT/python-path.txt" ]]; then
  IFS= read -r COMIC_PACKAGED_PYTHON < "$COMIC_RUNTIME_ROOT/python-path.txt"
fi
for candidate in \
  "${COMIC_PYTHON:-/nonexistent}" \
  "$COMIC_PACKAGED_PYTHON" \
  "$COMIC_ENTRY/../.venv/bin/python" \
  "$COMIC_ENTRY/../../../.venv/bin/python" \
  "$COMIC_ENTRY/../../../../.venv/bin/python" \
  "$(command -v python3 2>/dev/null || echo /nonexistent)" \
  /opt/homebrew/bin/python3 \
  /usr/local/bin/python3; do
  if [[ -x "$candidate" ]] && "$candidate" -B -c 'import sys; assert sys.version_info >= (3, 10); from PIL import Image' >/dev/null 2>&1; then
    COMIC_RUNTIME="$candidate"
    break
  fi
done
if [[ -z "$COMIC_RUNTIME" ]]; then
  print '找不到 Python 3.10+ 与 Pillow 图像校验组件。请创建项目 .venv 并安装 requirements.txt，或设置 COMIC_PYTHON。'
  exit 1
fi
if [[ "${1:-}" == "--diagnose" ]]; then
  exec "$COMIC_RUNTIME" -B -c 'import json,sys;print(json.dumps({"dataRoot":sys.argv[1],"pythonExecutable":sys.executable,"pythonVersion":sys.version.split()[0],"scriptPath":sys.argv[2]},ensure_ascii=False))' "$COMIC_DATA" "${COMIC_SCRIPT:A}"
fi
if ! mkdir -p -- "$COMIC_DATA"; then
  print -u2 "无法创建工作台数据目录：$COMIC_DATA"
  exit 1
fi
COMIC_LOG="$COMIC_DATA/.workbench.log"
if ! ( : >> "$COMIC_LOG" ); then
  print -u2 "无法打开工作台日志：$COMIC_LOG"
  exit 1
fi
if [[ "${1:-}" == "--no-open" ]]; then
  exec "$COMIC_RUNTIME" -B "$COMIC_SCRIPT" "$COMIC_DATA" >> "$COMIC_LOG" 2>&1
else
  exec "$COMIC_RUNTIME" -B "$COMIC_SCRIPT" "$COMIC_DATA" --open >> "$COMIC_LOG" 2>&1
fi
