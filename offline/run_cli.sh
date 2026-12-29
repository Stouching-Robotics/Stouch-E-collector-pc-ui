#!/usr/bin/env bash
set -euo pipefail
ui_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$ui_dir/.runtime/environment.sh"
export PYTHONPATH="$ui_dir:$COLLECTOR_SDK_DIR"
exec "$COLLECTOR_UI_PYTHON" -m collector.apps.cli "$@"
