#!/usr/bin/env bash
set -euo pipefail
bundle_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
runtime_dir="${COLLECTOR_UI_CACHE:-$bundle_dir/.runtime}"
base_python="${COLLECTOR_BASE_PYTHON:-python3}"

if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
  printf '%s\n' \
    'Usage: ./install.sh' \
    'Creates an isolated virtualenv under .runtime/venv and installs collector-sdk + collector-ui.'
  exit 0
fi

dev_mode=0
if [[ "${1:-}" == --dev ]]; then
  dev_mode=1
elif [[ $# != 0 ]]; then
  printf '%s\n' 'Unknown option. Use ./install.sh --help.' >&2
  exit 2
fi

source "$bundle_dir/tools/linux_runtime.sh"
if ! command -v "$base_python" >/dev/null || ! "$base_python" -c 'import sys; sys.exit(sys.version_info < (3,10))'; then
  echo '在线安装需要 Python 3.10 或更高版本和 venv。没有 Python 的电脑可直接使用 Linux x86_64 离线包。' >&2
  exit 1
fi

if [[ ! -d "$bundle_dir/sdk/collector" ]]; then
  echo '[install] ERROR: sdk/collector directory not found. Run git submodule update --init --recursive or download a release bundle.' >&2
  exit 1
fi

mkdir -p "$runtime_dir"
if [[ ! -x "$runtime_dir/venv/bin/python" ]]; then
  "$base_python" -m venv "$runtime_dir/venv"
fi
py="$runtime_dir/venv/bin/python"
"$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else "Existing venv requires Python 3.10+")'
# PEP 600 wheel tags and PEP 660 editable installs both need a recent pip.
if ! "$py" -m pip --version >/dev/null 2>&1; then
  "$py" -m ensurepip --upgrade
fi
if ! "$py" -c 'import pip,sys; sys.exit(tuple(map(int,pip.__version__.split(".")[:2])) < (21,3))'; then
  "$py" -m pip install --upgrade 'pip>=21.3'
fi

sdk_extras='hardware,reference,codecs-ffmpeg'
if [[ "$dev_mode" -eq 1 ]]; then
  sdk_extras+=',test'
fi

constraint_args=()
if [[ -f "$bundle_dir/constraints-linux.txt" ]]; then
  constraint_args=(-c "$bundle_dir/constraints-linux.txt")
fi

"$py" -m pip install "${constraint_args[@]}" -e "$bundle_dir/sdk[$sdk_extras]"
"$py" -m pip install --no-deps -e "$bundle_dir"
"$py" -m pip install "${constraint_args[@]}" 'PySide6-Essentials>=6.6,!=6.12.0' 'av>=12'
if [[ "$dev_mode" -eq 1 ]]; then
  "$py" -m pip install 'pytest>=7'
fi

plugin_dir="$("$py" -c 'from pathlib import Path; import PySide6; print(Path(PySide6.__file__).parent / "Qt/plugins/platforms")')"
if [[ -f "$plugin_dir/libqxcb.so" ]] && ldd "$plugin_dir/libqxcb.so" | awk '/not found/ {print $1}' | grep -q '^libxcb-cursor.so.0$'; then
  if command -v apt-get >/dev/null && command -v dpkg-deb >/dev/null; then
    mkdir -p "$runtime_dir/packages" "$runtime_dir/qt"
    (cd "$runtime_dir/packages" && apt-get download libxcb-cursor0)
    for deb in "$runtime_dir"/packages/libxcb-cursor0_*_*.deb; do
      [[ -f "$deb" ]] || continue
      dpkg-deb -x "$deb" "$runtime_dir/qt"
    done
  fi
fi

COLLECTOR_UI_CACHE="$runtime_dir" "$bundle_dir/run_collector_ui.sh" --check
printf '%s\n' 'Installed successfully. Start with: ./run_collector_ui.sh'
