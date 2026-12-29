"""Main window: choose a profile, preview aggregated devices on a theater stage, start/stop, see the result.

The window only talks to RecordingController and PreviewHub. It never touches
devices or files of an episode directly.
"""
from __future__ import annotations

from dataclasses import asdict, replace
import json
from pathlib import Path
import sys

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from collector.apps.controller import (
    BASELINING,
    IDLE,
    RECORDING,
    STARTING,
    STOPPING,
    RecordingController,
    describe_profile,
)
from collector.core.bus import PreviewHub
from collector.core.profile import Profile
from collector.sdk import list_encode_paths, list_preview_decode_paths
from collector.storage.config import ReferenceConfig
from collector.storage.layout import configured_path

from .discovery import DeviceDiscoveryDialog
from .playback import PlaybackDialog
from .preview import PreviewThread
from .stage import (
    DEVICE_KIND_LABELS,
    DeviceViewport,
    StageWorkspace,
    display_devices_for_profile,
)
from .sync_dialog import SoftwareSyncDialog, has_software_devices
from .theme import (
    CollapsibleSection,
    PALETTE,
    StatusDot,
    apply_app_theme,
    disable_wheel_scroll,
    format_duration,
    make_divider,
)

STATE_TEXT = {
    IDLE: "空闲",
    BASELINING: "采集基线中",
    STARTING: "正在启动",
    RECORDING: "录制中",
    STOPPING: "正在停止",
}
STATE_DOT = {
    IDLE: "idle",
    BASELINING: "warn",
    STARTING: "warn",
    RECORDING: "rec",
    STOPPING: "warn",
}
STAGE_TEXT = {
    "": "—",
    "baseline": "采集空载基线",
    "baseline_done": "基线已完成",
    "prepare": "准备设备",
    "modules": "启动模块",
    "source": "启动同步源",
    "recording": "录制",
    "stopping": "停止并写盘",
    "finished": "已结束",
}
SYNC_TEXT = {"source": "同步源", "hw": "硬同步", "none": "无同步"}
HAND_DEVICE_TYPES = frozenset({"glove", "sim_glove", "fingertip", "sim_fingertip"})

FAT32_BLOCK_MESSAGE = (
    "当前保存目录所在磁盘为 FAT32 格式，禁止录制（单文件上限 4 GB，连续录制约 30 分钟会失败），"
    "请更换目录或备份数据后将磁盘格式化为 exFAT"
)


def check_output_dir_filesystem(root: str | Path, *, mounts_path: Path = Path("/proc/mounts")) -> str | None:
    """Return a blocking error string if ``root`` resides on a FAT32 volume, else None."""
    target = Path(root)
    try:
        resolved = target.resolve()
    except OSError:
        resolved = target.absolute()
    if sys.platform.startswith("linux"):
        try:
            best_mp = ""
            best_fs = ""
            for line in mounts_path.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) < 3:
                    continue
                mp = parts[1].replace("\\040", " ")
                fs = parts[2].lower()
                s_res = str(resolved)
                if s_res == mp or s_res.startswith(mp.rstrip("/") + "/") or mp == "/":
                    if len(mp) >= len(best_mp):
                        best_mp, best_fs = mp, fs
            if best_fs in ("vfat", "msdos"):
                return FAT32_BLOCK_MESSAGE
        except OSError:
            return None
    elif sys.platform == "win32":
        try:
            import ctypes

            anchor = str(resolved.anchor or resolved)
            fs_buf = ctypes.create_unicode_buffer(261)
            ok = ctypes.windll.kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(anchor), None, 0, None, None, None, fs_buf, 261
            )
            if ok and fs_buf.value.upper() in ("FAT32", "FAT"):
                return FAT32_BLOCK_MESSAGE
        except Exception:
            return None
    return None


def _app_window_title() -> str:
    from . import __version__ as ui_ver

    try:
        from collector import __version__ as sdk_ver
    except Exception:
        sdk_ver = ""
    return f"采集系统 v{ui_ver} (SDK v{sdk_ver})" if sdk_ver else f"采集系统 v{ui_ver}"


class _StageCountProxy:
    def __init__(self, stage: StageWorkspace):
        self._stage = stage

    def count(self) -> int:
        return self._stage.card_count()


class _CodecProbeThread(QThread):
    """Probe verified hardware/software encode & preview decode paths off the GUI thread."""
    ready = Signal(dict, dict)

    def run(self) -> None:
        try:
            enc = list_encode_paths()
        except Exception:
            enc = {
                "recommended": "libx264",
                "recommended_label": "CPU 软编 (libx264)",
                "options": [
                    {"id": "auto", "label": "自动推荐（当前：CPU 软编 (libx264)）", "available": True},
                    {"id": "libx264", "label": "CPU 软编 (libx264)", "available": True},
                ],
            }
        try:
            dec = list_preview_decode_paths()
        except Exception:
            dec = {
                "recommended": "software",
                "recommended_label": "CPU 软解 (PyAV)",
                "options": [
                    {"id": "auto", "label": "自动推荐（当前：CPU 软解 (PyAV)）", "available": True},
                    {"id": "software", "label": "CPU 软解 (PyAV)", "available": True},
                ],
            }
        self.ready.emit(enc, dec)


class MainWindow(QMainWindow):
    def __init__(
        self,
        *,
        profiles_dir: str | Path = "profiles",
        root: str | Path = "captures",
        profile: str | Path | None = None,
    ):
        super().__init__()
        apply_app_theme(self)
        self.setWindowTitle(_app_window_title())
        self.resize(1380, 860)

        self.hub = PreviewHub()
        self.controller = RecordingController(root, preview=self.hub)
        self.profile: Profile | None = None
        self.tiles: dict[str, DeviceViewport] = {}
        self.device_cards: dict[str, DeviceViewport] = {}
        self._stream_to_card: dict[str, DeviceViewport] = {}
        self._row_devices: list[str] = []
        self._counts_episode: str | None = None
        self._log_seen = 0
        self._log_count = 0
        self._has_error_log = False
        self._last_state = IDLE
        self._close_pending = False
        self._baselines: dict[str, dict] = {}
        self.discovery_dialog = None

        # --- Top control bar ---
        self.top_bar = QFrame()
        self.top_bar.setObjectName("topBar")
        self.top_bar.setFixedHeight(48)
        top = QHBoxLayout(self.top_bar)
        top.setContentsMargins(12, 6, 12, 6)
        top.setSpacing(6)

        self.profile_box = QComboBox()
        self.profile_box.setMinimumWidth(200)
        self.browse_button = QPushButton("加载配置…")
        self.save_profile_button = QPushButton("保存当前配置…")
        self.find_button = QPushButton("查找设备")
        self.playback_button = QPushButton("浏览录制…")

        # Recessed recording status instrument capsule (fixed readout widths prevent top-bar jitter)
        self.status_capsule = QFrame()
        self.status_capsule.setObjectName("statusCapsule")
        cap_layout = QHBoxLayout(self.status_capsule)
        cap_layout.setContentsMargins(10, 3, 12, 3)
        cap_layout.setSpacing(6)
        self.state_dot = StatusDot("idle", size=9, parent=self.status_capsule)
        self.state_label = QLabel("空闲", alignment=Qt.AlignCenter)
        self.state_label.setStyleSheet("font-weight: 600;")
        self.state_label.setFixedWidth(74)
        cap_sep = QLabel("·")
        cap_sep.setObjectName("mutedLabel")
        self.elapsed_label = QLabel("0.0 秒", objectName="monoReadout", alignment=Qt.AlignRight | Qt.AlignVCenter)
        self.elapsed_label.setFixedWidth(68)
        cap_layout.addWidget(self.state_dot)
        cap_layout.addWidget(self.state_label)
        cap_layout.addWidget(cap_sep)
        cap_layout.addWidget(self.elapsed_label)

        self.seconds = QDoubleSpinBox(decimals=0, minimum=0, maximum=86400, value=0)
        self.seconds.setSpecialValueText("手动停止")
        self.seconds.setSuffix(" 秒")
        self.seconds.setFixedWidth(96)

        self.root_edit = QLineEdit(str(root))
        self.root_edit.setMinimumWidth(140)
        self.choose_root_button = QPushButton("选择…")
        self.start_button = QPushButton("开始录制", objectName="start")
        self.stop_button = QPushButton("停止", objectName="stop")

        lbl_cfg = QLabel("配置")
        lbl_cfg.setObjectName("mutedLabel")
        lbl_dur = QLabel("时长")
        lbl_dur.setObjectName("mutedLabel")
        lbl_out = QLabel("保存目录")
        lbl_out.setObjectName("mutedLabel")

        top.addWidget(lbl_cfg)
        top.addWidget(self.profile_box)
        top.addWidget(self.browse_button)
        top.addWidget(self.save_profile_button)
        top.addWidget(make_divider(vertical=True))
        top.addWidget(self.find_button)
        top.addWidget(self.playback_button)
        top.addStretch(1)
        top.addWidget(self.status_capsule)
        top.addStretch(1)
        top.addWidget(lbl_dur)
        top.addWidget(self.seconds)
        top.addWidget(lbl_out)
        top.addWidget(self.root_edit, 1)
        top.addWidget(self.choose_root_button)
        top.addWidget(make_divider(vertical=True))
        top.addWidget(self.start_button)
        top.addWidget(self.stop_button)

        # --- Left sidebar ---
        self.left_panel = QFrame()
        self.left_panel.setObjectName("sidePanel")
        self.left_panel.setMinimumWidth(275)
        left_layout = QVBoxLayout(self.left_panel)
        left_layout.setContentsMargins(10, 10, 10, 10)
        left_layout.setSpacing(8)

        dev_header = QHBoxLayout()
        dev_title = QLabel("已选设备", objectName="sectionTitle")
        self.sync_config_button = QPushButton("软件同步配置…", objectName="cardTool")
        dev_header.addWidget(dev_title)
        dev_header.addStretch(1)
        dev_header.addWidget(self.sync_config_button)
        left_layout.addLayout(dev_header)

        self.device_table = QTableWidget(0, 4)
        self.device_table.setHorizontalHeaderLabels(["设备", "类型", "同步", "通道"])
        self.device_table.setAlternatingRowColors(True)
        self.device_table.setShowGrid(False)
        self.device_table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.device_table.setTextElideMode(Qt.ElideRight)
        self.device_table.verticalHeader().hide()
        self.device_table.verticalHeader().setDefaultSectionSize(28)
        self.device_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.device_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.device_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.device_table.horizontalHeader().setStretchLastSection(True)
        self.device_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.device_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.device_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.device_table.cellClicked.connect(self._on_device_row_clicked)
        left_layout.addWidget(self.device_table, 1)

        self.sync_status = QLabel("", objectName="tileInfo", wordWrap=True)
        self.sync_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.sync_status.setVisible(False)
        self.problem = QLabel("", objectName="problem", wordWrap=True)
        self.problem.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.problem.setMaximumHeight(72)
        self.problem.setVisible(False)
        left_layout.addWidget(self.sync_status)
        left_layout.addWidget(self.problem)

        # Baseline control sub-card (shown when hand/tactile devices are present)
        self.baseline_card = QFrame()
        self.baseline_card.setObjectName("subCard")
        bl_vbox = QVBoxLayout(self.baseline_card)
        bl_vbox.setContentsMargins(8, 8, 8, 8)
        bl_vbox.setSpacing(6)
        bl_head = QLabel("空载压力基线", objectName="sectionTitle")
        self.baseline_status = QLabel("", objectName="tileInfo", wordWrap=True)
        self.baseline_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.baseline_button = QPushButton("采集基线")
        self.baseline_button.setToolTip("录制前独立采集手套／指套空载基线（指套将临时使用 Ego 触发源，采集完立即恢复）")
        self.subtract_baseline_button = QPushButton("减去基线", objectName="toggle")
        self.subtract_baseline_button.setCheckable(True)
        self.subtract_baseline_button.setEnabled(False)
        self.subtract_baseline_button.setToolTip("仅在预览画面与数值卡片中减去空载基线，不改变录制保存的原始压力数据")
        self.auto_baseline_box = QCheckBox("录制前自动采集空载基线")
        self.auto_baseline_box.setToolTip("点击开始录制时，先在 SDK 录制启动前完成空载基线采集")
        bl_btns = QHBoxLayout()
        bl_btns.setSpacing(6)
        bl_btns.addWidget(self.baseline_button, 1)
        bl_btns.addWidget(self.subtract_baseline_button, 1)
        bl_vbox.addWidget(bl_head)
        bl_vbox.addWidget(self.baseline_status)
        bl_vbox.addLayout(bl_btns)
        bl_vbox.addWidget(self.auto_baseline_box)
        self.baseline_card.setVisible(False)
        left_layout.addWidget(self.baseline_card)

        # Recording telemetry sub-card (Ignored horizontal policy prevents long error/path strings from jumping layout)
        self.status_card = QFrame()
        self.status_card.setObjectName("subCard")
        st_form = QFormLayout(self.status_card)
        st_form.setContentsMargins(8, 8, 8, 8)
        st_form.setSpacing(5)
        self.stage_label = QLabel("—")
        self.stage_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.episode_label = QLabel("—", wordWrap=True)
        self.episode_label.setObjectName("tileInfo")
        self.episode_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.episode_label.setMaximumHeight(44)
        self.episode_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.result_label = QLabel("", wordWrap=True)
        self.result_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.result_label.setMaximumHeight(88)
        self.result_label.setVisible(False)
        lbl_stage = QLabel("阶段")
        lbl_stage.setObjectName("mutedLabel")
        lbl_ep = QLabel("目录")
        lbl_ep.setObjectName("mutedLabel")
        lbl_res = QLabel("结果")
        lbl_res.setObjectName("mutedLabel")
        self._result_row_label = lbl_res
        self._result_row_label.setVisible(False)
        st_form.addRow(lbl_stage, self.stage_label)
        st_form.addRow(lbl_ep, self.episode_label)
        st_form.addRow(lbl_res, self.result_label)
        left_layout.addWidget(self.status_card)

        # Collapsible advanced & performance settings
        self.advanced_section = CollapsibleSection("高级与缓冲设置", expanded=False)
        self.preview_fps_box = QComboBox()
        for fps in (5, 10, 15, 30):
            self.preview_fps_box.addItem(f"{fps} 帧/秒", fps)
        self.preview_fps_box.setCurrentIndex(2)
        self.preview_fps_box.setToolTip("只控制画面显示频率，不改变相机采集帧率或录制文件")

        self.decode_threads_box = QComboBox()
        for count in (1, 2, 4, 8):
            self.decode_threads_box.addItem(f"{count} 线程", count)
        self.decode_threads_box.setCurrentIndex(2)
        self.decode_threads_box.setToolTip("控制每路 H.264 / MJPEG 预览解码器的 SLICE 线程数（仅影响实时预览，不影响录制）")

        self.buffer_preset_box = QComboBox()
        for label, preset in (
            ("标准 (128 / 256 MB)", {"inbox_cap": 4096, "inbox_mb": 128, "write_cap": 8192, "write_mb": 256, "preview_cap": 60}),
            ("大缓冲 (256 / 512 MB)", {"inbox_cap": 8192, "inbox_mb": 256, "write_cap": 16384, "write_mb": 512, "preview_cap": 120}),
            ("超大 (512 / 1024 MB)", {"inbox_cap": 16384, "inbox_mb": 512, "write_cap": 32768, "write_mb": 1024, "preview_cap": 180}),
        ):
            self.buffer_preset_box.addItem(label, preset)
        self.buffer_preset_box.setToolTip("设置采集入口缓冲 / 落盘写队列 / 预览队列深度（开始录制时生效，Linux 与 Windows 通用）")

        self.encode_path_box = QComboBox()
        self.encode_path_box.addItem("自动推荐（检测中…）", "auto")
        self.encode_path_box.setToolTip("自动识别本机可用的录制硬件/软件视频编码通路，支持手动切换（开始录制时生效）")
        self._desired_encode_path = "auto"

        self.preview_decode_box = QComboBox()
        self.preview_decode_box.addItem("自动推荐（检测中…）", "auto")
        self.preview_decode_box.setToolTip("自动识别本机可用的 H.264 实时预览硬件/软件解码通路（仅影响预览，不影响录制）")
        self._desired_preview_decode = "auto"

        self.retain_h264 = QCheckBox("额外保留原始 H.264 码流")
        self.retain_h264.setToolTip("录制 MP4 的同时额外保留原始 H.264 码流文件（占用额外空间）")

        adv_form = QFormLayout()
        adv_form.setContentsMargins(0, 0, 0, 0)
        adv_form.setSpacing(6)
        adv_form.addRow(QLabel("预览刷新"), self.preview_fps_box)
        adv_form.addRow(QLabel("解码线程"), self.decode_threads_box)
        adv_form.addRow(QLabel("录制缓冲"), self.buffer_preset_box)
        adv_form.addRow(QLabel("录制编码"), self.encode_path_box)
        adv_form.addRow(QLabel("预览解码"), self.preview_decode_box)
        self.advanced_section.body_layout.addLayout(adv_form)
        self.advanced_section.body_layout.addWidget(self.retain_h264)
        left_layout.addWidget(self.advanced_section)
        disable_wheel_scroll(
            self.profile_box,
            self.seconds,
            self.preview_fps_box,
            self.decode_threads_box,
            self.buffer_preset_box,
            self.encode_path_box,
            self.preview_decode_box,
        )

        # --- Right main theater stage ---
        self.stage = StageWorkspace()
        self.grid = _StageCountProxy(self.stage)
        self.stage.focus_changed.connect(self._sync_table_selection)

        self.main_splitter = QSplitter(Qt.Horizontal)
        self.main_splitter.addWidget(self.left_panel)
        self.main_splitter.addWidget(self.stage)
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setSizes([310, 1050])

        workspace_wrap = QWidget()
        ws_layout = QHBoxLayout(workspace_wrap)
        ws_layout.setContentsMargins(8, 8, 8, 6)
        ws_layout.setSpacing(0)
        ws_layout.addWidget(self.main_splitter)

        # --- Bottom collapsible log drawer + 26px status bar ---
        self.log_view = QPlainTextEdit(readOnly=True, maximumBlockCount=1000)
        self.log_view.setFixedHeight(140)
        self.log_view.setVisible(False)

        self.bottom_bar = QFrame()
        self.bottom_bar.setObjectName("bottomBar")
        self.bottom_bar.setFixedHeight(26)
        bot_layout = QHBoxLayout(self.bottom_bar)
        bot_layout.setContentsMargins(12, 2, 10, 2)
        bot_layout.setSpacing(8)
        self.status_line_label = QLabel("就绪", objectName="mutedLabel")
        # Ignored horizontally so arbitrarily long log/error lines never widen the window.
        self.status_line_label.setMinimumWidth(0)
        self.status_line_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.log_toggle_button = QPushButton("运行日志 (0) ▲", objectName="drawerToggle")
        self.log_toggle_button.setCheckable(True)
        self.log_toggle_button.setProperty("hasError", False)
        self.log_toggle_button.toggled.connect(self._toggle_log_drawer)
        bot_layout.addWidget(self.status_line_label, 1)
        bot_layout.addWidget(self.log_toggle_button)

        central = QWidget()
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self.top_bar)
        root_layout.addWidget(workspace_wrap, 1)
        root_layout.addWidget(self.log_view)
        root_layout.addWidget(self.bottom_bar)
        self.setCentralWidget(central)

        # --- Signal wiring ---
        self.browse_button.clicked.connect(self._browse_profile)
        self.playback_button.clicked.connect(self.browse_recordings)
        self.choose_root_button.clicked.connect(self._choose_root)
        self.find_button.clicked.connect(self.find_devices)
        self.sync_config_button.clicked.connect(self.configure_software_sync)
        self.save_profile_button.clicked.connect(self.save_current_profile)
        self.profile_box.currentIndexChanged.connect(self._profile_selected)
        self.start_button.clicked.connect(self.start_recording)
        self.stop_button.clicked.connect(self.stop_recording)
        self.retain_h264.toggled.connect(self._retain_changed)
        self.auto_baseline_box.toggled.connect(self._auto_baseline_changed)
        self.baseline_button.clicked.connect(self.acquire_baselines)
        self.subtract_baseline_button.toggled.connect(self._subtract_baseline_toggled)

        self.preview_thread = PreviewThread(self.hub, self, decode_threads=self.decode_threads_box.currentData())
        self.preview_thread.image_ready.connect(self._show_image)
        self.preview_thread.preview_error.connect(self._preview_error)
        self.preview_fps_box.currentIndexChanged.connect(
            lambda _: self.preview_thread.set_fps(self.preview_fps_box.currentData())
        )
        self.decode_threads_box.currentIndexChanged.connect(
            lambda _: self.preview_thread.set_decode_threads(self.decode_threads_box.currentData())
        )
        self.buffer_preset_box.currentIndexChanged.connect(self._buffer_preset_changed)
        self.encode_path_box.currentIndexChanged.connect(self._encode_path_changed)
        self.preview_decode_box.currentIndexChanged.connect(self._preview_decode_changed)
        self.preview_thread.start()

        self._codec_probe_thread = _CodecProbeThread(self)
        self._codec_probe_thread.ready.connect(self._on_codec_probe_ready)
        self._codec_probe_thread.start()

        self.timer = QTimer(self, interval=150)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

        profile_paths = sorted(Path(profiles_dir).glob("*.json")) if Path(profiles_dir).is_dir() else []
        if profile_paths:
            self.profile_box.blockSignals(True)
            self.profile_box.addItem("请选择配置或点击「查找设备」", None)
            for path in profile_paths:
                self.profile_box.addItem(path.name, str(path))
            self.profile_box.setCurrentIndex(0)
            self.profile_box.blockSignals(False)
        if profile is not None:
            self._add_profile(Path(profile))
        self.refresh()

    # ---- Log drawer ----------------------------------------------------
    def _update_log_toggle_text(self) -> None:
        arrow = "▼" if self.log_view.isVisible() else "▲"
        suffix = " · 有错误" if self._has_error_log and not self.log_view.isVisible() else ""
        self.log_toggle_button.setText(f"运行日志 ({self._log_count}{suffix}) {arrow}")
        want_err = self._has_error_log and not self.log_view.isVisible()
        if bool(self.log_toggle_button.property("hasError")) != want_err:
            self.log_toggle_button.setProperty("hasError", want_err)
            self.log_toggle_button.style().unpolish(self.log_toggle_button)
            self.log_toggle_button.style().polish(self.log_toggle_button)

    def _toggle_log_drawer(self, expanded: bool) -> None:
        self.log_view.setVisible(expanded)
        if expanded:
            self._has_error_log = False
        self._update_log_toggle_text()

    def _append_log_line(self, line: str) -> None:
        self.log_view.appendPlainText(line)
        self._log_count += 1
        one_line = " ".join(line.splitlines())
        self.status_line_label.setText(one_line)
        self.status_line_label.setToolTip(line)
        if "[ERROR]" in line and not self.log_view.isVisible():
            self._has_error_log = True
        self._update_log_toggle_text()

    # ---- Profile & devices ---------------------------------------------
    def _add_profile(self, path: Path) -> None:
        blocked = self.profile_box.blockSignals(True)
        index = self.profile_box.findData(str(path))
        if index < 0:
            self.profile_box.addItem(path.name, str(path))
            index = self.profile_box.count() - 1
        self.profile_box.setCurrentIndex(index)
        self.profile_box.blockSignals(blocked)
        self._profile_selected(index)

    def _browse_profile(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "选择配置文件", "", "配置文件 (*.json)")
        if name:
            self._add_profile(Path(name))

    def _choose_root(self) -> None:
        name = QFileDialog.getExistingDirectory(self, "选择保存目录", self.root_edit.text())
        if name:
            self.root_edit.setText(name)

    def _set_problem(self, message: str) -> None:
        self.problem.setText(message)
        self.problem.setVisible(bool(message))

    def _profile_selected(self, index: int) -> None:
        path = self.profile_box.itemData(index)
        self.profile = None
        self._baselines = {}
        self.controller.clear_baselines()
        self.subtract_baseline_button.blockSignals(True)
        self.subtract_baseline_button.setChecked(False)
        self.subtract_baseline_button.blockSignals(False)
        self._sync_preview_baseline()
        self.device_table.setRowCount(0)
        self._row_devices = []

        if not path:
            self._set_problem("")
            self.sync_status.setText("")
            self.sync_status.setVisible(False)
            self.baseline_status.setText("")
            self.baseline_card.setVisible(False)
            self._build_device_stage([])
            self.refresh()
            return
        try:
            profile = path if isinstance(path, Profile) else Profile.load(path)
        except Exception as exc:
            self._set_problem(f"配置文件无法读取：{exc}")
            self.sync_status.setText("")
            self.sync_status.setVisible(False)
            self.baseline_status.setText("")
            self.baseline_card.setVisible(False)
            self._build_device_stage([])
            self.refresh()
            return

        info = describe_profile(profile)
        display_devices = display_devices_for_profile(profile, info["devices"]) if info["valid"] else info["devices"]
        sw_enabled = profile.software_sync is not None
        for row, device in enumerate(display_devices):
            self.device_table.insertRow(row)
            self._row_devices.append(device["name"])
            sync_text = SYNC_TEXT.get(device["sync"], device["sync"])
            sync_color = "#85C79F" if device["sync"] == "hw" else ("#8DBAE6" if device["sync"] == "source" else PALETTE["text_secondary"])
            if device["sync"] == "none" and sw_enabled:
                sync_text = "软件同步"
                sync_color = "#B3B9C4"
            type_label = DEVICE_KIND_LABELS.get(device["type"], device["type"])
            streams_short = "、".join(s.split("/", 1)[-1] for s in device["streams"])
            streams_full = "、".join(device["streams"])
            for column, (text, tip) in enumerate((
                (device["name"], device["name"]),
                (type_label, device["type"]),
                (sync_text, sync_text),
                (f"{len(device['streams'])} 路 ({streams_short})", streams_full),
            )):
                item = QTableWidgetItem(text)
                item.setToolTip(tip)
                if column == 2:
                    item.setForeground(QColor(sync_color))
                self.device_table.setItem(row, column, item)

        self._set_problem("" if info["valid"] else f"这个组合不能录制：{info['problem']}")
        self.profile = profile if info["valid"] else None
        storage_cfg = ReferenceConfig.parse(profile.storage)
        self._restore_buffer_preset(profile, storage_cfg)
        self._restore_encode_path(storage_cfg)
        self.retain_h264.blockSignals(True)
        self.retain_h264.setChecked(storage_cfg.retain_h264)
        self.retain_h264.blockSignals(False)
        self.auto_baseline_box.blockSignals(True)
        self.auto_baseline_box.setChecked(storage_cfg.acquire_baseline)
        self.auto_baseline_box.blockSignals(False)

        self._build_device_stage(display_devices if info["valid"] else [], software_sync_enabled=sw_enabled)
        self._update_sync_status()
        self._update_baseline_status()
        self.refresh()

    def _on_device_row_clicked(self, row: int, _column: int) -> None:
        if 0 <= row < len(self._row_devices):
            self.stage.set_focus(self._row_devices[row])

    def _sync_table_selection(self, device_name: str) -> None:
        if device_name in self._row_devices:
            idx = self._row_devices.index(device_name)
            self.device_table.selectRow(idx)

    def _update_sync_status(self) -> None:
        if self.profile is None:
            self.sync_status.setText("")
            self.sync_status.setVisible(False)
            return
        if not has_software_devices(self.profile):
            self.sync_status.setText("同步方式：硬件触发同步（按物理触发脉冲对齐）")
        elif self.profile.software_sync is not None:
            offsets = self.profile.software_sync.get("device_offsets_ms") or {}
            extra = "；".join(f"{k} {v:+g} ms" for k, v in offsets.items() if v)
            self.sync_status.setText("软件同步：已启用（生成 sync_ns" + (f" · {extra}" if extra else "") + "）")
        else:
            self.sync_status.setText("软件同步：未配置（可点击右上角配置各软件设备 sync_ns 偏差）")
        self.sync_status.setVisible(True)

    def configure_software_sync(self) -> None:
        if self.profile is None or self.controller.snapshot()["state"] != IDLE or self._discovering():
            return
        if not has_software_devices(self.profile):
            return
        dialog = SoftwareSyncDialog(self.profile, self)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.profile = replace(self.profile, software_sync=dialog.result_software_sync)
                info = describe_profile(self.profile)
                display_devices = display_devices_for_profile(self.profile, info["devices"])
                sw_enabled = self.profile.software_sync is not None
                for row, device in enumerate(display_devices):
                    sync_text = SYNC_TEXT.get(device["sync"], device["sync"])
                    if device["sync"] == "none" and sw_enabled:
                        sync_text = "软件同步"
                    item = self.device_table.item(row, 2)
                    if item is not None:
                        item.setText(sync_text)
                        item.setToolTip(sync_text)
                    card = self.device_cards.get(device["name"])
                    if card is not None:
                        card.set_sync_mode(sw_enabled, device["sync"])
                self._update_sync_status()
                self.refresh()
        finally:
            dialog.deleteLater()

    def _has_hand_devices(self) -> bool:
        return self.profile is not None and any(entry.type in HAND_DEVICE_TYPES for entry in self.profile.devices)

    def _update_baseline_status(self) -> None:
        has_hands = self._has_hand_devices()
        self.baseline_card.setVisible(has_hands)
        if not has_hands:
            self.baseline_status.setText("")
            return
        available = [
            f"{name} ({item.get('samples', 0)} 帧)"
            for name, item in self._baselines.items()
            if isinstance(item, dict) and item.get("available")
        ]
        if available:
            self.baseline_status.setText("已采集：" + "、".join(available))
        else:
            self.baseline_status.setText("尚未采集（可点击下方按钮独立采集，或勾选录前自动采集）")

    def _sync_preview_baseline(self) -> None:
        self.preview_thread.set_baseline_subtraction(
            self.subtract_baseline_button.isChecked(), self._baselines
        )

    def _auto_baseline_changed(self, value: bool) -> None:
        if self.profile is not None:
            config = ReferenceConfig.parse(self.profile.storage).as_dict()
            config["acquire_baseline"] = bool(value)
            self.profile = replace(self.profile, storage=config)

    def _subtract_baseline_toggled(self, checked: bool) -> None:
        self._sync_preview_baseline()
        for dev_name, card in self.device_cards.items():
            item = self._baselines.get(dev_name) if checked else None
            vec = item.get("baseline") if isinstance(item, dict) and item.get("available") else None
            card.reapply_baseline(vec, checked)

    def acquire_baselines(self) -> None:
        if (
            self.profile is None
            or not self._has_hand_devices()
            or self.controller.snapshot()["state"] != IDLE
            or self._discovering()
        ):
            return
        self.result_label.setText("")
        self.result_label.setVisible(False)
        self._result_row_label.setVisible(False)
        self.controller.acquire_baselines(self.profile)
        self.refresh()

    def _retain_changed(self, value: bool) -> None:
        if self.profile is not None:
            config = ReferenceConfig.parse(self.profile.storage).as_dict()
            config["retain_h264"] = value
            self.profile = replace(self.profile, storage=config)

    def _build_device_stage(self, devices: list[dict], *, software_sync_enabled: bool = False) -> None:
        self._counts_episode = None
        self.hub.reset()
        self.tiles = {}
        self.device_cards = {}
        self._stream_to_card = {}
        cards = self.stage.set_devices(devices, software_sync_enabled=software_sync_enabled)
        for dev in devices:
            card = cards[dev["name"]]
            self.device_cards[dev["name"]] = card
            self.tiles[card.primary_stream] = card
            for stream in dev.get("streams", []):
                self._stream_to_card[stream] = card
        if self.stage.focused_device:
            self._sync_table_selection(self.stage.focused_device)

    # ---- Actions -------------------------------------------------------
    def browse_recordings(self):
        if self.controller.snapshot()["state"] != IDLE or self._discovering():
            return
        manifest = self.controller.snapshot().get("manifest") or {}
        reference = (manifest.get("output") or {}).get("reference_path")
        directory = QFileDialog.getExistingDirectory(
            self, "选择录制目录或录制父目录", reference or self.root_edit.text() or "captures"
        )
        if directory:
            dialog = PlaybackDialog(directory, self)
            dialog.exec()
            dialog.deleteLater()

    def find_devices(self):
        if self.controller.snapshot()["state"] != IDLE or self._discovering():
            return
        if self.discovery_dialog is not None:
            self.discovery_dialog.deleteLater()
        dialog = self.discovery_dialog = DeviceDiscoveryDialog(self, current_profile=self.profile)
        dialog.start_scan()
        self.refresh()
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected_profile is not None:
            blocked = self.profile_box.blockSignals(True)
            self.profile_box.addItem("查找设备：当前选择", dialog.selected_profile)
            self.profile_box.setCurrentIndex(self.profile_box.count() - 1)
            self.profile_box.blockSignals(blocked)
            self._profile_selected(self.profile_box.currentIndex())
        self.refresh()

    def _discovering(self):
        return self.discovery_dialog is not None and self.discovery_dialog.scanning

    def save_current_profile(self):
        if self.profile is None or self.controller.snapshot()["state"] != IDLE or self._discovering():
            return
        name, _ = QFileDialog.getSaveFileName(self, "保存当前设备配置", "capture_profile.json", "配置文件 (*.json)")
        if not name:
            return
        try:
            Path(name).write_text(
                json.dumps(asdict(self._profile_with_buffer_preset(self.profile)), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            self._append_log_line(f"配置已保存：{name}")
        except OSError as exc:
            self._set_problem(f"配置保存失败：{exc}")

    def _restore_buffer_preset(self, profile: Profile, storage: ReferenceConfig) -> None:
        box = self.buffer_preset_box
        blocked = box.blockSignals(True)
        if box.itemData(box.count() - 1) is None:
            box.removeItem(box.count() - 1)
        actual = (profile.settings.queue_capacity, profile.settings.queue_bytes,
                  storage.queue_capacity, storage.queue_bytes)
        for index in range(box.count()):
            preset = box.itemData(index)
            if actual == (preset["inbox_cap"], preset["inbox_mb"] * 2**20,
                          preset["write_cap"], preset["write_mb"] * 2**20):
                box.setCurrentIndex(index)
                break
        else:
            # A non-preset configuration keeps its original byte and item limits.
            box.addItem(f"自定义 ({actual[1]/2**20:g} / {actual[3]/2**20:g} MB)", None)
            box.setCurrentIndex(box.count() - 1)
        box.blockSignals(blocked)
        self._buffer_preset_changed()

    def _buffer_preset_changed(self, _index: int = 0) -> None:
        preset = self.buffer_preset_box.currentData()
        self.hub.queued.capacity = int(preset["preview_cap"]) if isinstance(preset, dict) else 60

    def _on_codec_probe_ready(self, enc_info: dict, dec_info: dict) -> None:
        self._populate_codec_box(self.encode_path_box, enc_info.get("options") or [], self._desired_encode_path)
        self._populate_codec_box(self.preview_decode_box, dec_info.get("options") or [], self._desired_preview_decode)
        self._preview_decode_changed()
        enc_rec = enc_info.get("recommended_label") or enc_info.get("recommended") or "libx264"
        dec_rec = dec_info.get("recommended_label") or dec_info.get("recommended") or "software"
        self._append_log_line(f"[编解码检测] 录制编码推荐：{enc_rec}；H.264 预览解码推荐：{dec_rec}")

    @staticmethod
    def _populate_codec_box(box: QComboBox, options: list[dict], desired: str) -> None:
        blocked = box.blockSignals(True)
        box.clear()
        for item in options:
            if not item.get("available", True):
                continue
            box.addItem(str(item["label"]), str(item["id"]))
        if box.count() == 0:
            box.addItem("自动推荐", "auto")
        target = (desired or "auto").strip().lower()
        idx = box.findData(target)
        box.setCurrentIndex(idx if idx >= 0 else 0)
        box.blockSignals(blocked)

    def _restore_encode_path(self, storage: ReferenceConfig) -> None:
        desired = (getattr(storage, "encoder_path", "auto") or "auto").strip().lower()
        self._desired_encode_path = desired
        box = self.encode_path_box
        blocked = box.blockSignals(True)
        idx = box.findData(desired)
        box.setCurrentIndex(idx if idx >= 0 else 0)
        box.blockSignals(blocked)

    def _encode_path_changed(self, _index: int = 0) -> None:
        choice = self.encode_path_box.currentData()
        if isinstance(choice, str) and choice:
            self._desired_encode_path = choice
            if self.profile is not None:
                storage = ReferenceConfig.parse(self.profile.storage).as_dict()
                storage["encoder_path"] = choice
                self.profile = replace(self.profile, storage=ReferenceConfig.parse(storage).as_dict())

    def _preview_decode_changed(self, _index: int = 0) -> None:
        choice = self.preview_decode_box.currentData()
        if isinstance(choice, str) and choice:
            self._desired_preview_decode = choice
            self.preview_thread.set_decode_mode(choice)

    def _profile_with_buffer_preset(self, profile: Profile) -> Profile:
        storage = ReferenceConfig.parse(profile.storage).as_dict()
        enc_choice = self.encode_path_box.currentData()
        if isinstance(enc_choice, str) and enc_choice:
            storage["encoder_path"] = enc_choice
        preset = self.buffer_preset_box.currentData()
        if not isinstance(preset, dict):
            return replace(profile, storage=ReferenceConfig.parse(storage).as_dict())
        settings = replace(
            profile.settings,
            queue_capacity=int(preset["inbox_cap"]),
            queue_bytes=int(preset["inbox_mb"]) * 1024 * 1024,
        )
        storage["queue_capacity"] = int(preset["write_cap"])
        storage["queue_bytes"] = int(preset["write_mb"]) * 1024 * 1024
        return replace(profile, settings=settings, storage=ReferenceConfig.parse(storage).as_dict())

    def start_recording(self) -> None:
        if self.profile is None or self.controller.snapshot()["state"] != IDLE or self._discovering():
            return
        out_root = Path(self.root_edit.text() or "captures")
        storage = ReferenceConfig.parse(self.profile.storage)
        targets = []
        if storage.format in ("raw", "both"):
            targets.append(storage.raw_path)
        if storage.enabled:
            targets.append(storage.reference_path)
        if storage.diagnostics_path:
            targets.append(storage.diagnostics_path)
        for value in dict.fromkeys(targets):
            target = configured_path(out_root, value) if value else out_root
            fs_err = check_output_dir_filesystem(target)
            if fs_err is not None:
                self._set_result_banner(fs_err, passed=False)
                self._append_log_line(f"[ERROR] {fs_err} ({target})")
                return
        for card in self.device_cards.values():
            card.reset()
        self._has_error_log = False
        self._update_log_toggle_text()
        self.result_label.setText("")
        self.result_label.setToolTip("")
        self.result_label.setVisible(False)
        self._result_row_label.setVisible(False)
        self.controller.root = out_root
        auto_baseline = self._has_hand_devices() and self.auto_baseline_box.isChecked()
        passed_baselines = None if auto_baseline else (self._baselines or None)
        self._buffer_preset_changed()
        run_profile = self._profile_with_buffer_preset(self.profile)
        self._counts_episode = str(
            self.controller.start(
                run_profile,
                seconds=self.seconds.value() or None,
                acquire_baseline=auto_baseline,
                baselines=passed_baselines,
            )
        )
        self.refresh()

    def stop_recording(self) -> None:
        self.controller.stop()
        self.refresh()

    # ---- Display & polling ---------------------------------------------
    def _show_image(self, stream: str, image: QImage, info: dict) -> None:
        if info.get("generation") != self.hub.generation:
            return
        card = self._stream_to_card.get(stream)
        if card is not None:
            card.show_stream_image(stream, image, info)

    def _preview_error(self, stream: str, message: str) -> None:
        self._append_log_line(f"[PREVIEW] {stream}: {message}（仅预览，录制另行检查）")

    def refresh(self) -> None:
        snapshot = self.controller.snapshot()
        state = snapshot["state"]
        self.state_label.setText(STATE_TEXT[state])
        self.state_dot.set_status(STATE_DOT.get(state, "idle"))

        stage_text = STAGE_TEXT.get(snapshot["stage"], snapshot["stage"])
        sync = snapshot.get("software_sync")
        if sync is not None:
            stage_text += " · 软件同步" + ("就绪" if sync["status"] == "ready" else "建立中")
        self.stage_label.setText(stage_text)
        self.elapsed_label.setText(format_duration(snapshot["elapsed_s"]))
        self.episode_label.setText(snapshot["episode"] or "—")

        snap_baselines = snapshot.get("baselines") or {}
        if snap_baselines != self._baselines:
            self._baselines = dict(snap_baselines)
            self._sync_preview_baseline()
            self._update_baseline_status()

        if self._counts_episode is not None and snapshot["episode"] == self._counts_episode:
            counts = snapshot["counts"]
            for card in self.device_cards.values():
                card.set_stream_counts(counts)

        idle = state == IDLE and not self._close_pending
        has_hands = self._has_hand_devices()
        has_baselines = any(isinstance(item, dict) and item.get("available") for item in self._baselines.values())

        self.start_button.setEnabled(idle and self.profile is not None and not self._discovering())
        self.find_button.setEnabled(idle and not self._discovering())
        can_sync = idle and self.profile is not None and has_software_devices(self.profile) and not self._discovering()
        self.sync_config_button.setEnabled(can_sync)
        self.sync_config_button.setToolTip(
            "配置软件同步设备的 sync_ns 偏差（ms）" if can_sync else "硬件同步设备不允许配置软件同步偏差"
        )
        self.baseline_button.setEnabled(idle and has_hands and not self._discovering())
        self.auto_baseline_box.setEnabled(idle and has_hands and not self._discovering())
        self.subtract_baseline_button.setEnabled(has_hands and has_baselines)
        if not has_baselines and self.subtract_baseline_button.isChecked():
            self.subtract_baseline_button.blockSignals(True)
            self.subtract_baseline_button.setChecked(False)
            self.subtract_baseline_button.blockSignals(False)
            self._sync_preview_baseline()
        self.playback_button.setEnabled(idle and not self._discovering())
        self.save_profile_button.setEnabled(idle and self.profile is not None and not self._discovering())
        self.stop_button.setEnabled(state in (BASELINING, STARTING, RECORDING))
        for widget in (
            self.profile_box,
            self.seconds,
            self.root_edit,
            self.browse_button,
            self.choose_root_button,
            self.buffer_preset_box,
            self.encode_path_box,
            self.retain_h264,
        ):
            widget.setEnabled(idle)

        new_lines = self.controller.log_tail(self._log_seen)
        for line in new_lines:
            self._append_log_line(line)
        self._log_seen = max(self._log_seen + len(new_lines), snapshot["log_total"])
        if state == IDLE and self._last_state != IDLE:
            self._show_result(snapshot)
        self._last_state = state
        if self._close_pending:
            if state == IDLE and self.controller.wait(0):
                self._close_pending = False
                # A failed save needs to remain visible to the operator.
                failed = snapshot["error"] or (snapshot["manifest"] or {}).get("status") == "failed"
                if not failed and (snapshot["report"] or {}).get("passed", True):
                    self.close()
            else:
                self.stage_label.setText("正在停止并保存，完成后关闭窗口…")

    def _set_result_banner(self, text: str, *, passed: bool) -> None:
        target_name = "resultPass" if passed else "resultFail"
        changed = self.result_label.objectName() != target_name
        if changed:
            self.result_label.setObjectName(target_name)
        self.result_label.setText(text)
        self.result_label.setToolTip(text)
        self.result_label.setVisible(True)
        self._result_row_label.setVisible(True)
        one_line = " ".join(text.splitlines())
        self.status_line_label.setText(one_line)
        self.status_line_label.setToolTip(text)
        if changed:
            self.result_label.style().unpolish(self.result_label)
            self.result_label.style().polish(self.result_label)

    def _show_result(self, snapshot: dict) -> None:
        report, error = snapshot["report"], snapshot["error"]
        if snapshot.get("last_action") == "baseline":
            if error:
                self._set_result_banner(f"基线采集失败：{error}", passed=False)
            else:
                names = [
                    name
                    for name, item in (snapshot.get("baselines") or {}).items()
                    if isinstance(item, dict) and item.get("available")
                ]
                self._set_result_banner("空载基线已采集：" + ("、".join(names) if names else "无手部设备"), passed=True)
        elif error:
            self._set_result_banner(f"未能录制：{error}", passed=False)
        elif report and report["passed"]:
            self._set_result_banner("通过：全部检查项合格", passed=True)
        else:
            failed = [c["check"] for c in (report or {}).get("checks", []) if c["result"] == "FAIL"]
            errors = (snapshot["manifest"] or {}).get("errors", [])
            self._set_result_banner("不通过：" + "；".join(errors[:3] or failed[:3]), passed=False)

    def closeEvent(self, event) -> None:
        if not self.controller.wait(0):
            event.ignore()
            if self._close_pending:
                return
            state = self.controller.snapshot()["state"]
            if state in (STARTING, RECORDING):
                answer = QMessageBox.question(
                    self, "停止录制并退出", "录制尚未结束。要停止录制、保存数据并退出吗？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
            self._close_pending = True
            self.controller.stop()
            self.stage_label.setText("正在停止并保存，完成后关闭窗口…")
            return
        self.preview_thread.stop()
        if self._codec_probe_thread.isRunning():
            self._codec_probe_thread.wait(1500)
        if self.preview_thread.isRunning():
            event.ignore()
            QTimer.singleShot(100, self.close)
            return
        self.timer.stop()
        super().closeEvent(event)
