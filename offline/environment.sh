# Sourced by the Linux x86_64 portable launchers, before starting any Python.
runtime_dir="$ui_dir/.runtime"
if [[ "$(uname -s)" != Linux || "$(uname -m)" != x86_64 ]]; then
  echo '本离线包需要 Linux x86_64。' >&2
  exit 1
fi
source "$ui_dir/tools/linux_runtime.sh"
os_version=""
if [[ -r /etc/os-release ]]; then
  os_version="$(. /etc/os-release && printf '%s' "${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}")" || os_version=""
fi
case "$os_version" in
  focal) libs=20.04 ;;
  jammy) libs=22.04 ;;
  noble) libs=24.04 ;;
  *) libs=""; echo '未识别 Ubuntu 版本，使用系统动态库。建议使用 Ubuntu 20.04、22.04 或 24.04。' >&2 ;;
esac
export COLLECTOR_UI_PYTHON="$runtime_dir/venv/bin/python"
export COLLECTOR_SDK_DIR="$ui_dir/sdk"
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONSAFEPATH=1
unset PYTHONHOME PYTHONPATH PYTHONUSERBASE QT_PLUGIN_PATH QT_QPA_PLATFORM_PLUGIN_PATH VIRTUAL_ENV
if [[ -n "$libs" ]]; then
  export LD_LIBRARY_PATH="$runtime_dir/linux-libs/$libs"
  # Prefer the installed USB and keyboard/cursor libraries. Only add a directory
  # for a missing SONAME, never shadow other libraries from the host.
  for file in "$runtime_dir"/linux-libs/fallback/*/*; do
    name="${file##*/}"
    if [[ -f "$file" && ! -e "/lib/x86_64-linux-gnu/$name" && ! -e "/usr/lib/x86_64-linux-gnu/$name" ]]; then
      LD_LIBRARY_PATH+=":${file%/*}"
    fi
  done
fi
export PATH="$runtime_dir/venv/bin:$PATH"
if [[ ! -x "$COLLECTOR_UI_PYTHON" || ! -d "$COLLECTOR_SDK_DIR/collector" ]]; then
  echo '离线运行文件不完整或没有执行权限，请在 Ubuntu 本地磁盘完整解压后再运行。' >&2
  exit 1
fi
