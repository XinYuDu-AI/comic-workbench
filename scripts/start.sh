#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="$REPO_ROOT/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
REQ_FILE="$REPO_ROOT/requirements.txt"

usage() {
  cat <<'EOF'
用法：./scripts/start.sh [--no-open] [数据目录]

选项：
  --no-open   仅启动本地服务，不自动打开浏览器
  -h, --help  显示此帮助信息

环境变量：
  COMIC_PYTHON     指定 Python 3.10+ 可执行文件路径
  COMIC_DATA_ROOT  指定作品库数据目录
EOF
}

is_python_310() {
  [[ -n "${1:-}" && -x "$1" ]] && "$1" -B -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

has_pillow() {
  "$1" -B -c 'from PIL import Image' >/dev/null 2>&1
}

find_base_python() {
  local candidate
  local sys_py
  sys_py="$(command -v python3 2>/dev/null || true)"
  for candidate in \
    "$VENV_PYTHON" \
    "$sys_py" \
    /opt/homebrew/bin/python3 \
    /usr/local/bin/python3; do
    if is_python_310 "$candidate"; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

OPEN_FLAG=1
EXTRA_ARGS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --no-open)
      OPEN_FLAG=0
      shift
      ;;
    --open)
      OPEN_FLAG=1
      shift
      ;;
    --)
      shift
      while [[ $# -gt 0 ]]; do
        EXTRA_ARGS+=("$1")
        shift
      done
      ;;
    *)
      EXTRA_ARGS+=("$1")
      shift
      ;;
  esac
done

PYTHON=""
if [[ -n "${COMIC_PYTHON:-}" ]]; then
  if ! is_python_310 "$COMIC_PYTHON"; then
    echo "指定的 COMIC_PYTHON 不可用或版本低于 Python 3.10：$COMIC_PYTHON" >&2
    exit 1
  fi
  if ! has_pillow "$COMIC_PYTHON"; then
    echo "指定的 COMIC_PYTHON 缺少 Pillow 图像校验组件：$COMIC_PYTHON" >&2
    echo "请先执行 \"$COMIC_PYTHON\" -m pip install -r \"$REQ_FILE\"，或取消设置 COMIC_PYTHON 以自动使用项目 .venv。" >&2
    exit 1
  fi
  PYTHON="$COMIC_PYTHON"
fi

if [[ -z "$PYTHON" ]]; then
  if ! is_python_310 "$VENV_PYTHON"; then
    BASE_PYTHON="$(find_base_python || true)"
    if [[ -z "$BASE_PYTHON" ]]; then
      echo "找不到 Python 3.10 或更高版本。请先安装 Python 3.10+，或设置 COMIC_PYTHON。" >&2
      exit 1
    fi
    echo "首次启动：正在创建虚拟环境 .venv 并安装依赖..." >&2
    if ! "$BASE_PYTHON" -m venv "$VENV_DIR"; then
      echo "创建虚拟环境 .venv 失败。请确认已安装 Python venv 组件，或通过 COMIC_PYTHON 指定可用 Python。" >&2
      exit 1
    fi
    if ! "$VENV_PYTHON" -m pip install -r "$REQ_FILE"; then
      echo "安装依赖（Pillow）失败。请检查网络连接后手动执行：\"$VENV_PYTHON\" -m pip install -r \"$REQ_FILE\"" >&2
      exit 1
    fi
  fi
  PYTHON="$VENV_PYTHON"
  if ! has_pillow "$PYTHON"; then
    echo "正在安装依赖（Pillow）..." >&2
    if ! "$PYTHON" -m pip install -r "$REQ_FILE"; then
      echo "无法安装 Pillow 图像校验组件。请检查网络连接后手动执行：\"$PYTHON\" -m pip install -r \"$REQ_FILE\"" >&2
      exit 1
    fi
  fi
fi

if ! has_pillow "$PYTHON"; then
  echo "无法导入 Pillow 图像校验组件。请检查网络连接后手动执行：\"$PYTHON\" -m pip install -r \"$REQ_FILE\"" >&2
  exit 1
fi

export PYTHONDONTWRITEBYTECODE=1
CMD=("$PYTHON" -B "$REPO_ROOT/scripts/comic_studio.py")
if [[ "$OPEN_FLAG" -eq 1 ]]; then
  CMD+=(--open)
fi
if [[ ${#EXTRA_ARGS[@]} -gt 0 ]]; then
  CMD+=("${EXTRA_ARGS[@]}")
fi
exec "${CMD[@]}"
