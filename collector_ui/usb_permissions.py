"""One-time Linux USB/serial udev permission setup via Polkit (pkexec).

On Ubuntu desktop PCs, ordinary users do not have write access to raw USB
device nodes (/dev/bus/usb/BBB/DDD) required by libuvc/libusb cameras or
/dev/ttyACM* / /dev/ttyUSB* serial ports. Instead of running the GUI as root,
this helper checks once at startup whether /etc/udev/rules.d/99-stouch-collector.rules
is installed and offers a single graphical password prompt (pkexec) to install
class-based + device-specific udev rules permanently and immediately activate
permissions on already-connected hardware.
"""
from __future__ import annotations

import getpass
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

UDEV_RULES_PATH = Path("/etc/udev/rules.d/99-stouch-collector.rules")
UDEV_RULES_MARKER = "# stouch-collector-udev-version: 1"
CONFIG_FILE = Path.home() / ".config" / "stouch-collector" / "usb_permissions.json"

_STRIP_ENV_KEYS = (
    "LD_LIBRARY_PATH",
    "LD_PRELOAD",
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONUSERBASE",
    "PYTHONNOUSERSITE",
    "PYTHONSAFEPATH",
    "QT_PLUGIN_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH",
    "VIRTUAL_ENV",
)


def rules_installed(rules_path: Path = UDEV_RULES_PATH) -> bool:
    """Return True if the current Stouch Collector udev rules are already installed."""
    try:
        return UDEV_RULES_MARKER in rules_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def _in_unprivileged_userns(uid_map_path: Path = Path("/proc/self/uid_map")) -> bool:
    """Detect user-namespace sandboxes (e.g. bwrap) where setuid pkexec cannot elevate."""
    try:
        lines = [ln.split() for ln in uid_map_path.read_text(encoding="ascii").splitlines() if ln.strip()]
    except OSError:
        return False
    if not lines:
        return False
    # Host root namespace maps 0 -> 0 with full range (4294967295).
    for parts in lines:
        if len(parts) >= 3 and parts[0] == "0" and parts[1] == "0":
            try:
                if int(parts[2]) > 1:
                    return False
            except ValueError:
                continue
    return True


def find_pkexec() -> str | None:
    for candidate in ("/usr/bin/pkexec", shutil.which("pkexec") or ""):
        if not candidate:
            continue
        p = Path(candidate)
        try:
            st = p.stat()
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and st.st_uid == 0 and (st.st_mode & stat.S_ISUID) and os.access(p, os.X_OK):
            return str(p)
    return None


def can_elevate_with_pkexec() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return False
    if _in_unprivileged_userns():
        return False
    return find_pkexec() is not None


def find_setup_script() -> Path | None:
    app_root = Path(__file__).resolve().parents[1]
    for candidate in (
        app_root / "setup_usb_permissions.sh",
        app_root / "tools" / "setup_usb_permissions.sh",
    ):
        if candidate.is_file():
            return candidate
    return None


def clean_system_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return an environment stripped of bundled runtime paths before invoking host pkexec."""
    env = dict(os.environ if base_env is None else base_env)
    for key in _STRIP_ENV_KEYS:
        env.pop(key, None)
    env["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    return env


def _load_pref(config_path: Path = CONFIG_FILE) -> dict:
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_pref(data: dict, config_path: Path = CONFIG_FILE) -> None:
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError:
        pass


def run_permission_setup(*, script_path: Path | None = None) -> tuple[bool, str]:
    """Run setup_usb_permissions.sh via pkexec and return (ok, human_message)."""
    if not sys.platform.startswith("linux"):
        return True, "当前系统无需配置 Linux USB 规则。"
    script = script_path or find_setup_script()
    if script is None or not script.is_file():
        return False, "未找到 setup_usb_permissions.sh 权限配置脚本。"
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        cmd = ["/bin/bash", str(script), getpass.getuser()]
    else:
        if _in_unprivileged_userns():
            return (
                False,
                "当前处于隔离容器环境，无法直接提权。请在宿主机终端运行一次：\n"
                f"sudo {script}",
            )
        pkexec = find_pkexec()
        if not pkexec:
            return (
                False,
                "系统未检测到图形提权工具 pkexec，请在终端手动运行一次：\n"
                f"sudo {script}",
            )
        cmd = [pkexec, "/bin/bash", str(script), getpass.getuser()]

    try:
        proc = subprocess.run(
            cmd,
            env=clean_system_env(),
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return False, "等待管理员授权超时，请重试或在终端运行 sudo ./setup_usb_permissions.sh。"
    except OSError as exc:
        return False, f"无法启动权限配置程序：{exc}"

    if proc.returncode == 0:
        return True, "已完成采集设备 USB 与串口权限配置，立即生效且以后无需再次授权。"
    if proc.returncode in (126, 127):
        return False, "已取消管理员授权，设备权限暂未修改。后续可随时在「查找设备」中点击「配置 USB 权限」。"
    detail = (proc.stderr or proc.stdout).strip()
    return (
        False,
        f"权限配置失败（退出码 {proc.returncode}）：{detail or '请尝试在终端运行 sudo ./setup_usb_permissions.sh'}",
    )


def should_prompt_on_startup(
    *,
    rules_path: Path = UDEV_RULES_PATH,
    config_path: Path = CONFIG_FILE,
) -> bool:
    if not sys.platform.startswith("linux"):
        return False
    if os.environ.get("COLLECTOR_SKIP_USB_PERM_PROMPT") == "1":
        return False
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return False
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return False
    if rules_installed(rules_path):
        return False
    if _load_pref(config_path).get("dismissed_marker") == UDEV_RULES_MARKER:
        return False
    if not can_elevate_with_pkexec():
        return False
    if find_setup_script() is None:
        return False
    return True


def _run_permission_setup_nonblocking(parent=None, *, script_path: Path | None = None) -> tuple[bool, str]:
    """Run ``run_permission_setup`` on a worker QThread while pumping Qt events."""
    from PySide6.QtCore import QEventLoop, Qt, QThread, Signal
    from PySide6.QtWidgets import QProgressDialog

    class _Worker(QThread):
        finished_with_result = Signal(bool, str)

        def run(self) -> None:
            ok, msg = run_permission_setup(script_path=script_path)
            self.finished_with_result.emit(ok, msg)

    result: list[tuple[bool, str]] = []
    loop = QEventLoop(parent)
    progress = QProgressDialog("正在等待管理员授权配置 USB 权限…", None, 0, 0, parent)
    progress.setWindowTitle("配置 USB 权限")
    progress.setWindowModality(Qt.WindowModality.ApplicationModal)
    progress.setCancelButton(None)
    progress.setMinimumDuration(0)
    worker = _Worker(parent)

    def _done(ok: bool, msg: str) -> None:
        result.append((ok, msg))
        progress.close()
        loop.quit()

    worker.finished_with_result.connect(_done, Qt.ConnectionType.QueuedConnection)
    worker.start()
    progress.show()
    loop.exec()
    worker.wait(1000)
    return result[0] if result else (False, "权限配置意外中断。")


def PermissionSetupWorker(*, parent=None, script_path: Path | None = None):
    """Create a QThread worker that runs ``run_permission_setup`` off the GUI thread."""
    from PySide6.QtCore import QThread, Signal

    class _PermissionWorker(QThread):
        finished_with_result = Signal(bool, str)

        def run(self) -> None:
            ok, msg = run_permission_setup(script_path=script_path)
            self.finished_with_result.emit(ok, msg)

    return _PermissionWorker(parent)


def maybe_prompt_usb_permissions(parent=None) -> bool:
    """Show a one-time first-run USB/serial authorization dialog on Ubuntu desktops."""
    if not should_prompt_on_startup():
        return False
    from PySide6.QtWidgets import QMessageBox

    box = QMessageBox(parent)
    box.setWindowTitle("首次运行 · 配置采集设备 USB 权限")
    box.setIcon(QMessageBox.Information)
    box.setText("检测到本机尚未配置采集设备的 Linux USB / 串口权限。")
    box.setInformativeText(
        "若未配置权限，录制相机（Ego / DECXIN / 触觉 / UVC）或串口手套时会出现「权限不够」。\n\n"
        "点击「一键授权配置」后系统会弹出一次管理员密码框，写入标准 udev 规则并立即生效（免拔插线，以后不再提示）。"
    )
    btn_grant = box.addButton("一键授权配置（推荐）", QMessageBox.AcceptRole)
    btn_skip = box.addButton("暂不配置", QMessageBox.RejectRole)
    box.setDefaultButton(btn_grant)
    box.exec()

    if box.clickedButton() is btn_skip or box.clickedButton() is not btn_grant:
        _save_pref({"dismissed_marker": UDEV_RULES_MARKER})
        return False

    ok, msg = _run_permission_setup_nonblocking(parent)
    if ok:
        QMessageBox.information(parent, "USB 权限配置完成", msg)
        return True
    QMessageBox.warning(parent, "USB 权限未完成", msg)
    return False
