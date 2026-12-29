#!/usr/bin/env bash
set -euo pipefail
ui_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$ui_dir/.runtime/environment.sh"
export PYTHONPATH="$ui_dir:$COLLECTOR_SDK_DIR"

if [[ "${1:-}" == --check ]]; then
  exec "$COLLECTOR_UI_PYTHON" -m collector_ui.self_check
fi
if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
  echo '使用 ./run_collector_ui.sh [--check] [--profile FILE] [--root DIRECTORY]'
  exit 0
fi
if [[ -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" && "${QT_QPA_PLATFORM:-}" != offscreen ]]; then
  echo '没有找到图形桌面，请从桌面终端启动。可用 --check 运行离屏自检。' >&2
  exit 1
fi
exec "$COLLECTOR_UI_PYTHON" -m collector_ui "$@"
