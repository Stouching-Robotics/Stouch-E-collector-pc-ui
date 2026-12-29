# Common preflight for source installs and the portable runtime. Run before Python.
if [[ "$(uname -s)" == Linux ]]; then
  libc="$(getconf GNU_LIBC_VERSION 2>/dev/null || true)"
  if [[ ! "$libc" =~ ^glibc[[:space:]]+([0-9]+)\.([0-9]+) ]] ||
     (( BASH_REMATCH[1] < 2 || (BASH_REMATCH[1] == 2 && BASH_REMATCH[2] < 28) )); then
    echo "当前系统 ${libc:-未检测到 glibc}。PySide6、av 和 pyarrow 的预编译包需要 glibc 2.28 或更高版本，建议使用 Ubuntu 20.04 及以上。" >&2
    exit 1
  fi
  if [[ -z "${QT_QPA_PLATFORM:-}" && -n "${DISPLAY:-}" ]]; then
    export QT_QPA_PLATFORM=xcb
  fi
fi
