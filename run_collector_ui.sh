#!/usr/bin/env bash
set -euo pipefail
ui_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
runtime_dir="${COLLECTOR_UI_CACHE:-$ui_dir/.runtime}"

if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
  printf '%s\n' \
    'Usage: ./run_collector_ui.sh [--check] [--profile FILE] [--root DIRECTORY]' \
    'Run ./install.sh first, or set COLLECTOR_UI_PYTHON to an existing Python environment.'
  exit 0
fi

source "$ui_dir/tools/linux_runtime.sh"
if [[ -n "${COLLECTOR_SDK_DIR:-}" ]]; then
  sdk_dir="$COLLECTOR_SDK_DIR"
elif [[ -d "$ui_dir/sdk/collector" ]]; then
  sdk_dir="$ui_dir/sdk"
elif [[ -d "$ui_dir/../collector-sdk/collector" ]]; then
  sdk_dir="$ui_dir/../collector-sdk"
else
  sdk_dir="$ui_dir/../sdk"
fi

if [[ -n "${COLLECTOR_UI_PYTHON:-}" ]]; then
  py="$COLLECTOR_UI_PYTHON"
elif [[ -x "$runtime_dir/venv/bin/python" ]]; then
  py="$runtime_dir/venv/bin/python"
else
  py="python3"
fi

export PYTHONPATH="$ui_dir:$sdk_dir${PYTHONPATH:+:$PYTHONPATH}"
for lib_dir in "$runtime_dir"/qt/usr/lib/*-linux-gnu; do
  if [[ -d "$lib_dir" ]]; then
    export LD_LIBRARY_PATH="$lib_dir${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  fi
done

if [[ "${1:-}" == --check ]]; then
  exec "$py" -m collector_ui.self_check
fi

if [[ -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" && "${QT_QPA_PLATFORM:-}" != offscreen ]]; then
  printf '%s\n' 'No desktop display. Start this script from a desktop terminal.' >&2
  exit 1
fi

exec "$py" -m collector_ui "$@"
