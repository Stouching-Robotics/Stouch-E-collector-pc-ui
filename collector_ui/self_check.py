"""Local environment checks. Only virtual serial ports are opened."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import platform
import subprocess
import sys


def check_serial():
    from collector.transports.serial import SerialTransport

    master, slave = os.openpty()
    transport = SerialTransport(os.ttyname(slave))
    try:
        info = transport.open()
        if transport.backend != "native_c" or info["reader_backend"] != "native_c":
            raise RuntimeError("自检要求原生 C 串口，请取消 COLLECTOR_SERIAL_READER=pyserial 调试设置")
        transport.reset_input()
        os.write(master, b"U")
        if transport.read(1, 1.0) != b"U" or not transport.last_read_mono_ns:
            raise RuntimeError("原生串口时间戳或回读失败")
        print("PTY SRDR_OK native_c, timestamp OK", flush=True)
    finally:
        transport.close()
        os.close(slave)
        os.close(master)


def check_qt():
    import PySide6
    from PySide6.QtWidgets import QApplication
    from .theme import load_application_fonts

    if sys.platform.startswith("linux"):
        plugin = Path(PySide6.__file__).parent / "Qt/plugins/platforms/libqxcb.so"
        ctypes.CDLL(str(plugin))
        if not any(os.environ.get(k) for k in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")):
            os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication(["collector-ui-check"])
    load_application_fonts()
    print("Qt", PySide6.__version__, "platform", app.platformName(), flush=True)
    if app.platformName() == "offscreen":
        print("当前为离屏检查，桌面显示连接需要在图形会话中验证。")


def main():
    if sys.version_info < (3, 10):
        raise RuntimeError("需要 Python 3.10 或更高版本")
    if sys.argv[1:] == ["--qt"]:
        check_qt()
        return
    from collector import __version__ as sdk_version
    from . import __version__ as ui_version

    print("PC UI", ui_version, "SDK", sdk_version, "Python", platform.python_version(),
          platform.libc_ver(), flush=True)
    if sys.platform.startswith("linux"):
        from collector.transports.libuvc import LibuvcCapture
        capture = LibuvcCapture(None)
        capture._load_library()
        print("libuvc OK", capture.lib._name, flush=True)
        check_serial()
    import av, numpy, pyarrow, serial, yaml  # noqa: F401
    from .main_window import MainWindow  # noqa: F401
    from .playback import PlaybackDialog  # noqa: F401
    from collector.storage.config import ReferenceConfig

    config = ReferenceConfig.parse()
    # A missing QPA plugin can abort Qt before Python can raise an exception.
    result = subprocess.run([sys.executable, "-m", "collector_ui.self_check", "--qt"], timeout=15)
    if result.returncode:
        raise RuntimeError("Qt 平台插件加载失败，请检查桌面连接、XWayland 和 xcb 依赖")
    print("Reference queue:", config.queue_capacity, "packets /", config.queue_bytes, "bytes")
    print("PC UI / SDK environment ready (no physical device opened)")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(f"自检失败 [{type(exc).__name__}] {exc}")
