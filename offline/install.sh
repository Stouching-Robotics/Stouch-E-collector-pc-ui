#!/usr/bin/env bash
set -euo pipefail
echo '离线版已内置 Python 和依赖，正在执行本地自检。'
exec "$(dirname -- "$0")/run_collector_ui.sh" --check
