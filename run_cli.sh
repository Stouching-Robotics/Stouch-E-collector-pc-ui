#!/usr/bin/env bash
set -euo pipefail
ui_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
runtime_dir="${COLLECTOR_UI_CACHE:-$ui_dir/.runtime}"
sdk_dir="${COLLECTOR_SDK_DIR:-$ui_dir/sdk}"
if [[ ! -d "$sdk_dir/collector" ]]; then
  sdk_dir="$ui_dir/../sdk"
fi
if [[ -n "${COLLECTOR_UI_PYTHON:-}" ]]; then
  py="$COLLECTOR_UI_PYTHON"
elif [[ -x "$runtime_dir/venv/bin/python" ]]; then
  py="$runtime_dir/venv/bin/python"
else
  py="python3"
fi
export PYTHONPATH="$sdk_dir:$ui_dir${PYTHONPATH:+:$PYTHONPATH}"
exec "$py" -m collector.apps.cli "$@"
