"""Release checks must exercise the shipped helper and respect the user's desktop."""
import os
from pathlib import Path
import platform
import subprocess
import sys

import pytest

from collector_ui import self_check

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux startup scripts")
ROOT = Path(self_check.__file__).resolve().parents[1]


@pytest.mark.parametrize("libc", ["glibc 2.27", "musl 1.2.0", ""])
def test_glibc_gate_stops_before_starting_python(libc):
    result = subprocess.run(
        ["bash", "-euc", 'getconf() { echo "$TEST_LIBC"; }; source "$1"; echo BAD',
         "test", ROOT / "tools/linux_runtime.sh"],
        env={**os.environ, "TEST_LIBC": libc}, capture_output=True, text=True,
    )
    assert result.returncode != 0 and "glibc 2.28" in result.stderr and "BAD" not in result.stdout


@pytest.mark.parametrize("display,platform_name,expected", [
    (":1", "", "xcb"), (":1", "wayland", "wayland"), (":1", "offscreen", "offscreen"), ("", "", ""),
])
def test_xwayland_respects_explicit_platform(display, platform_name, expected):
    result = subprocess.run([
        "bash", "-euc", 'getconf() { echo "glibc 2.28"; }; source "$1"; printf %s "${QT_QPA_PLATFORM:-}"',
        "test", ROOT / "tools/linux_runtime.sh",
    ], env={**os.environ, "DISPLAY": display, "WAYLAND_DISPLAY": "wayland-0",
            "QT_QPA_PLATFORM": platform_name}, check=True, capture_output=True, text=True)
    assert result.stdout == expected


@pytest.mark.skipif(platform.machine() not in {"x86_64", "aarch64"}, reason="Requires a native reader")
def test_pty_check_validates_c_reader_and_timestamp(monkeypatch, capsys):
    monkeypatch.delenv("COLLECTOR_SERIAL_READER", raising=False)
    self_check.check_serial()
    assert "SRDR_OK native_c, timestamp OK" in capsys.readouterr().out
    monkeypatch.setenv("COLLECTOR_SERIAL_READER", "pyserial")
    with pytest.raises(RuntimeError, match="原生 C 串口"):
        self_check.check_serial()
