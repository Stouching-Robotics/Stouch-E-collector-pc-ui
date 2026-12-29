"""Read-only recording browser with Spotlight/Grid video stage and synchronized sensor deck.

PyAV runs off the GUI/recording threads. Reference MP4 files are played directly;
no transcode, capture or file writes.
"""
from __future__ import annotations

from array import array
from bisect import bisect_right
from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import sys
import threading
import time

from collector.platforms.clock import host_time

from PySide6.QtCore import QEvent, QThread, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .device_preview import DevicePanel, apply_baseline, render_values
from .device_replay import device_sources_in, make_worker_class
from .playback_alignment import calibration_value, hardware_frames, software_frames, stereo_time_alignment
from .theme import BadgeLabel, PALETTE, StatusDot, apply_app_theme, disable_wheel_scroll, make_divider


@dataclass(frozen=True)
class Clip:
    path: Path
    name: str
    frames: int = 0
    capture: dict | None = field(default=None, compare=False, repr=False)

    @property
    def is_source(self) -> bool:
        streams = self.capture.get("streams") if isinstance(self.capture, dict) else None
        if isinstance(streams, dict):
            row = streams.get(self.name)
            if isinstance(row, dict) and row.get("pairing") == "source":
                return True
            if any(isinstance(v, dict) and v.get("pairing") == "source" for v in streams.values()):
                return False
        return self.name in ("ego/stereo", "gripper1/stereo")

    @property
    def display_name(self) -> str:
        folder = self.path.parent
        if self.name == "ego/stereo" and folder.name == "yctc" and folder.parent.name == "gripper1":
            return "gripper1/yctc"
        return self.name


def clips_in(directory: Path) -> list[Clip]:
    """Find one reference episode, including the reference half of 'both'."""
    root = directory / "reference" if (directory / "reference").is_dir() else directory
    paths = sorted(set(root.glob("*/*/*.mp4")) | set(root.glob("*/*.mp4")) | set(root.glob("*.mp4")))
    clips = []
    capture = None
    for path in paths:
        if not path.is_file() or "baseline" in path.relative_to(root).parts:
            continue
        metadata = {}
        try:
            metadata = json.loads((path.parent / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if not isinstance(metadata, dict):
            metadata = {}
        if isinstance(metadata.get("capture"), dict):
            capture = metadata["capture"]
        video = metadata.get("video", {})
        if not isinstance(video, dict):
            video = {}
        name = video.get("source_stream") or path.relative_to(root).with_suffix("").as_posix()
        frames = video.get("frames", 0)
        clips.append(Clip(path, name, frames if type(frames) is int else 0))
    return [replace(clip, capture=capture) for clip in clips]


def recordings_in(directory: Path) -> list[Path]:
    """Accept either an episode itself or its parent. Do not recursively scan disks."""
    if not directory.is_dir():
        raise ValueError("所选录制目录不存在")
    if clips_in(directory) or device_sources_in(directory):
        return [directory]
    return sorted(
        (path for path in directory.iterdir() if path.is_dir() and (clips_in(path) or device_sources_in(path))),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
        reverse=True,
    )


class VideoReader:
    """Exact presentation-frame index, including variable-rate/fMP4 recordings."""

    def __init__(self, clip: Clip, cancelled=lambda: False):
        import av

        self.container = av.open(str(clip.path), mode="r")
        try:
            self.stream = self.container.streams.video[0]
            if sys.platform == "win32":
                self.stream.codec_context.thread_type = "AUTO"
                self.stream.codec_context.thread_count = 4
            else:
                self.stream.codec_context.thread_count = 1
            self.fps = float(self.stream.average_rate or 30)
            self.start_pts = self.stream.start_time or 0
            self.time_base = float(self.stream.time_base)
            self.duration = (
                float(self.stream.duration) * self.time_base
                if self.stream.duration
                else float(self.container.duration or 0) / av.time_base
            )
            pts, keys = array("q"), array("q")
            for packet in self.container.demux(video=0):
                if cancelled():
                    raise InterruptedError("video indexing cancelled")
                if packet.size and packet.pts is not None:
                    pts.append(packet.pts)
                    if packet.is_keyframe:
                        keys.append(packet.pts)
            self.pts = array("q", sorted(pts))
            self.keys = array("q", sorted(keys))
            self.frames = len(self.pts)
            if not self.frames:
                raise ValueError("视频没有可读的带时间戳画面")
            self.iterator = self.container.decode(video=0)
            self.current = None
            self.current_index = -1
        except Exception:
            self.container.close()
            raise

    def at_index(self, index: int, cancelled=lambda: False):
        if not 0 <= index < self.frames:
            return None
        if self.current_index == index:
            return self.current
        target = self.pts[index]
        if self.current is None or index < self.current_index or index - self.current_index > self.fps:
            position = bisect_right(self.keys, target) - 1
            key_pts = self.keys[position] if position >= 0 else self.pts[0]
            self.container.seek(key_pts, stream=self.stream, backward=True, any_frame=True)
            self.iterator = self.container.decode(video=0)
            self.current = None
            self.current_index = -1
        while not cancelled():
            try:
                frame = next(self.iterator)
            except StopIteration:
                raise ValueError(f"视频在第 {index + 1} 帧之前结束") from None
            if frame.pts == target:
                stamp = (frame.pts - self.start_pts) * float(frame.time_base)
                self.current_index = index
                self.current = (frame, stamp)
                return self.current
            if frame.pts is not None and frame.pts > target:
                raise ValueError(f"视频缺少第 {index + 1} 帧的解码画面")
        return None

    def close(self):
        self.container.close()


class PlaybackWorker(QThread):
    image_ready = Signal(str, QImage, dict)
    opened = Signal(str, dict)
    failed = Signal(str, str, int)
    _available = Signal()

    def __init__(self, clip: Clip, epoch: int, *, source=None, calibration_ms=None):
        super().__init__()
        self.clip, self.epoch = clip, epoch
        self.source, self.calibration_ms = source, dict(calibration_ms or {})
        self._condition = threading.Condition()
        self._closed = False
        self._request = None
        self._requested_epoch = epoch
        self._pending = None
        self.trigger_map = None
        self.alignment_note = ""
        self.software_map = None
        self.software_deltas = {}
        self.software_note = ""
        self._available.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def request(self, index: int, epoch: int, position=None):
        with self._condition:
            self._requested_epoch = epoch
            self._request = (index, epoch, position)
            self._condition.notify()

    def shutdown(self):
        with self._condition:
            self._closed = True
            self._pending = None
            self._condition.notify()

    @Slot()
    def _deliver(self):
        with self._condition:
            item, self._pending = self._pending, None
            valid = item is not None and not self._closed and item[1]["epoch"] == self._requested_epoch
        if valid:
            self.image_ready.emit(str(self.clip.path), *item)

    def _load_alignment(self, reader):
        def cancelled():
            return self._closed

        # Resolve free-running stereos before touching their local frames.csv.
        # An empty software map is intentional: no SEI or index fallback.
        try:
            stereo = stereo_time_alignment(self.clip, self.source, reader.frames, cancelled)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            stereo = {}, {}, f"双目同步表不可用，无法对齐（{exc}）"
        if stereo is not None:
            self.software_map, self.software_deltas, self.software_note = stereo
            return
        try:
            self.trigger_map, self.alignment_note = hardware_frames(self.clip, reader.frames, cancelled)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.alignment_note = f"硬同步编号不可用：{exc}"
        row = (self.clip.capture or {}).get("streams", {}).get(self.clip.name, {})
        if not self.trigger_map and row.get("pairing", "none") == "none":
            try:
                self.software_map, self.software_deltas, self.software_note = software_frames(
                    self.clip, self.source, reader.frames, self.calibration_ms, reader.fps, cancelled
                )
            except (OSError, ValueError, TypeError, KeyError) as exc:
                self.software_note = f"软件对齐不可用：{exc}"

    def run(self):
        reader = None
        try:
            reader = VideoReader(self.clip, lambda: self._closed)
            self._load_alignment(reader)
            self.opened.emit(
                str(self.clip.path),
                {"duration": reader.duration, "fps": reader.fps, "frames": reader.frames, "epoch": self.epoch},
            )
            last_shown = None
            cached_pts = cached_image = None
            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._closed or self._request is not None)
                    if self._closed:
                        break
                    index, epoch, position = self._request
                    self._request = None

                def cancelled():
                    with self._condition:
                        return self._closed or self._requested_epoch != epoch

                result = reader.at_index(index, cancelled)
                if result is None or cancelled():
                    continue
                frame, stamp = result
                key = (epoch, frame.pts, position)
                if key == last_shown:
                    continue
                width = min(800, frame.width)
                height = max(2, round(frame.height * width / frame.width / 2) * 2)
                if cached_image is not None and cached_pts == frame.pts:
                    image = cached_image
                else:
                    rgb = frame.reformat(width=width, height=height, format="rgb24")
                    plane = rgb.planes[0]
                    image = QImage(bytes(plane), width, height, plane.line_size, QImage.Format_RGB888).copy()
                    cached_pts, cached_image = frame.pts, image
                with self._condition:
                    if self._closed or self._requested_epoch != epoch:
                        continue
                    notify = self._pending is None
                    self._pending = (
                        image,
                        {
                            "epoch": epoch,
                            "seconds": stamp,
                            "index": index,
                            "position": position,
                            "width": frame.width,
                            "height": frame.height,
                        },
                    )
                last_shown = key
                if notify:
                    self._available.emit()
        except Exception as exc:
            if not self._closed:
                self.failed.emit(str(self.clip.path), f"{type(exc).__name__}: {exc}", self.epoch)
        finally:
            if reader is not None:
                reader.close()


class PlaybackTile(QFrame):
    """Matte instrument video viewport card for playback."""

    focus_clicked = Signal(str)

    def __init__(self, clip: Clip, key: str = ""):
        super().__init__()
        self.setObjectName("viewportCard")
        self.setProperty("focused", False)
        self.clip = clip
        self.key = key or str(clip.path)
        self.pixmap: QPixmap | None = None

        # Header
        self.header = QFrame(self)
        self.header.setObjectName("viewportHeader")
        self.header.setFixedHeight(28)
        h_layout = QHBoxLayout(self.header)
        h_layout.setContentsMargins(8, 2, 8, 2)
        h_layout.setSpacing(6)

        self.dot = StatusDot("idle", size=8, parent=self.header)
        self.title = QLabel(clip.display_name, objectName="tileTitle")
        h_layout.addWidget(self.dot)
        h_layout.addWidget(self.title)
        if clip.is_source:
            h_layout.addWidget(BadgeLabel("同步源", "source", parent=self.header))
        h_layout.addStretch(1)
        self.res_label = QLabel("", objectName="monoReadout")
        self.res_label.setMinimumWidth(76)
        self.res_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.res_label.setStyleSheet(f"color: {PALETTE['text_muted']}; font-size: 11px;")
        self.focus_btn = QToolButton(self.header)
        self.focus_btn.setObjectName("cardTool")
        self.focus_btn.setText("主视图")
        self.focus_btn.clicked.connect(lambda: self.focus_clicked.emit(self.key))
        h_layout.addWidget(self.res_label)
        h_layout.addWidget(self.focus_btn)

        # Video canvas
        self.image = QLabel("正在读取…", objectName="tileImage", alignment=Qt.AlignCenter)
        self.image.setMinimumSize(200, 120)
        self.image.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)

        # Footer
        self.footer = QFrame(self)
        self.footer.setObjectName("viewportFooter")
        self.footer.setFixedHeight(24)
        f_layout = QHBoxLayout(self.footer)
        f_layout.setContentsMargins(8, 2, 8, 2)
        self.info = QLabel(f"{clip.frames} 帧" if clip.frames else clip.path.name, objectName="tileInfo")
        self.info.setWordWrap(False)
        self.info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        f_layout.addWidget(self.info, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.header)
        layout.addWidget(self.image, 1)
        layout.addWidget(self.footer)

    def set_stage_role(self, *, is_primary: bool, total: int) -> None:
        focused = is_primary and total > 1
        if bool(self.property("focused")) != focused:
            self.setProperty("focused", focused)
            self.style().unpolish(self)
            self.style().polish(self)
        self.focus_btn.setVisible(total > 1 and not is_primary)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.focus_clicked.emit(self.key)
        super().mousePressEvent(event)

    def show_image(self, image, info):
        self.dot.set_status("ok")
        self.pixmap = QPixmap.fromImage(image)
        self._rescale()
        if info.get("alignment_kind") == "software":
            prefix = f"参考 P{info['trigger_id']} · 软件 Δ{info['delta_ms']:+.2f} ms · 文件"
        else:
            prefix = f"P{info['trigger_id']} · 文件" if info.get("trigger_id") is not None else ""
        self.res_label.setText(f"{info['width']}×{info['height']}")
        self.info.setText(
            f"{prefix}第 {info['index'] + 1} 帧 · {info['seconds']:.2f} 秒 · {info['width']}×{info['height']}"
        )

    def _rescale(self):
        if self.pixmap is not None and self.image.width() > 2 and self.image.height() > 2:
            self.image.setPixmap(
                self.pixmap.scaled(self.image.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rescale()


DeviceWorker = make_worker_class(PlaybackWorker)


class PlaybackDialog(QDialog):
    def __init__(self, root, parent=None, *, calibration_ms=None):
        super().__init__(parent)
        apply_app_theme(self)
        self.setWindowTitle("录制浏览与同步回放（只读）")
        self.resize(1320, 840)

        self.root = Path(root)
        self._episode_dir = self.root
        self._device_sources = []
        self.calibration_ms = dict(calibration_ms or {})
        self.workers = {}
        self._retired = []
        self.tiles: dict[str, PlaybackTile] = {}
        self._focused_key: str | None = None
        self._view_mode = "spotlight"  # "spotlight" | "grid"
        self._counts = {}
        self._failed_keys = set()
        self._inflight = None
        self._opening = set()
        self._hardware_maps = {}
        self._software_maps = {}
        self._software_deltas = {}
        self._alignment_notes = {}
        self._baselines = {}
        self._last_device_frames = {}
        self.trigger_start = 0
        self.epoch = 0
        self.frame_count = self.position = 0
        self.fps = 30.0
        self.playing = False

        # --- Top header bar ---
        self.top_bar = QFrame()
        self.top_bar.setObjectName("topBar")
        self.top_bar.setFixedHeight(46)
        top = QHBoxLayout(self.top_bar)
        top.setContentsMargins(12, 6, 12, 6)
        top.setSpacing(8)

        dir_tag = QLabel("目录", objectName="mutedLabel")
        self.path_label = QLabel(str(self.root), objectName="monoReadout")
        self.path_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.choose_button = QPushButton("选择录制目录…")
        self.refresh_button = QPushButton("刷新")

        self.spotlight_button = QPushButton("主从视图", objectName="segmentButton")
        self.spotlight_button.setCheckable(True)
        self.spotlight_button.setChecked(True)
        self.grid_button = QPushButton("均衡网格", objectName="segmentButton")
        self.grid_button.setCheckable(True)
        mode_group = QButtonGroup(self)
        mode_group.setExclusive(True)
        mode_group.addButton(self.spotlight_button)
        mode_group.addButton(self.grid_button)
        self.spotlight_button.clicked.connect(lambda: self._set_view_mode("spotlight"))
        self.grid_button.clicked.connect(lambda: self._set_view_mode("grid"))

        top.addWidget(dir_tag)
        top.addWidget(self.path_label, 1)
        top.addWidget(self.choose_button)
        top.addWidget(self.refresh_button)
        top.addWidget(make_divider(vertical=True))
        top.addWidget(self.spotlight_button)
        top.addWidget(self.grid_button)

        # --- Left episode list panel ---
        takes_panel = QFrame()
        takes_panel.setObjectName("sidePanel")
        takes_panel.setMinimumWidth(210)
        takes_vbox = QVBoxLayout(takes_panel)
        takes_vbox.setContentsMargins(8, 8, 8, 8)
        takes_vbox.setSpacing(6)
        takes_vbox.addWidget(QLabel("录制片段", objectName="sectionTitle"))
        self.takes = QListWidget()
        takes_vbox.addWidget(self.takes, 1)

        # --- Center video & sensor stage ---
        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)

        self.scroll = QScrollArea(widgetResizable=True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidget(self.grid_host)
        self.scroll.viewport().installEventFilter(self)
        self._columns = 0

        self.device_panel = DevicePanel(show_images=True)
        self.data_scroll = QScrollArea(widgetResizable=True)
        self.data_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.data_scroll.setFrameShape(QFrame.NoFrame)
        self.data_scroll.setWidget(self.device_panel)

        self.preview_splitter = QSplitter(Qt.Vertical)
        self.preview_splitter.addWidget(self.scroll)
        self.preview_splitter.addWidget(self.data_scroll)
        self.preview_splitter.setStretchFactor(0, 3)
        self.preview_splitter.setStretchFactor(1, 2)
        self.preview_splitter.setSizes([430, 290])

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(takes_panel)
        splitter.addWidget(self.preview_splitter)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([235, 1060])

        body_wrap = QWidget()
        body_layout = QHBoxLayout(body_wrap)
        body_layout.setContentsMargins(8, 8, 8, 4)
        body_layout.addWidget(splitter)

        # --- Bottom NLE-style playback transport deck ---
        transport = QFrame()
        transport.setObjectName("sidePanel")
        tp_vbox = QVBoxLayout(transport)
        tp_vbox.setContentsMargins(12, 8, 12, 8)
        tp_vbox.setSpacing(6)

        timeline_row = QHBoxLayout()
        timeline_row.setSpacing(10)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.clock = QLabel("帧 0 / 0", objectName="monoReadout")
        self.clock.setMinimumWidth(110)
        self.clock.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        timeline_row.addWidget(self.slider, 1)
        timeline_row.addWidget(self.clock)

        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.play_button = QPushButton("播放", objectName="primaryAction")
        self.previous_button = QPushButton("上一帧")
        self.next_button = QPushButton("下一帧")

        self.alignment = QComboBox()
        self.alignment.addItem("保存帧号", "index")
        self.alignment.addItem("同步对齐（触发号/时间）", "trigger")

        self.speed = QComboBox()
        for value in (0.5, 1, 2):
            self.speed.addItem(f"{value:g}×", value)
        self.speed.setCurrentIndex(1)
        self._speed_rate = self.speed.currentData()
        disable_wheel_scroll(self.alignment, self.speed)

        self.subtract_baseline_button = QPushButton("减去基线", objectName="toggle")
        self.subtract_baseline_button.setCheckable(True)
        self.subtract_baseline_button.setEnabled(False)
        self.calibration_button = QPushButton("软件标定…")

        lbl_align = QLabel("对齐基准", objectName="mutedLabel")
        lbl_speed = QLabel("倍速", objectName="mutedLabel")

        controls.addWidget(self.play_button)
        controls.addWidget(self.previous_button)
        controls.addWidget(self.next_button)
        controls.addWidget(make_divider(vertical=True))
        controls.addWidget(lbl_align)
        controls.addWidget(self.alignment)
        controls.addWidget(lbl_speed)
        controls.addWidget(self.speed)
        controls.addStretch(1)
        controls.addWidget(self.subtract_baseline_button)
        controls.addWidget(self.calibration_button)

        self.note = QLabel(
            "按保存帧号对齐：各路同时显示第 N 帧（从 1 开始），不足 N 帧的流显示已结束；原始数据不修改。",
            objectName="mutedLabel",
            wordWrap=True,
        )
        self.problem = QLabel("", objectName="problem", wordWrap=True)
        self.problem.setVisible(False)

        tp_vbox.addLayout(timeline_row)
        tp_vbox.addLayout(controls)
        tp_vbox.addWidget(self.note)
        tp_vbox.addWidget(self.problem)

        transport_wrap = QWidget()
        tw_layout = QVBoxLayout(transport_wrap)
        tw_layout.setContentsMargins(8, 2, 8, 8)
        tw_layout.addWidget(transport)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.top_bar)
        layout.addWidget(body_wrap, 1)
        layout.addWidget(transport_wrap)

        self.timer = QTimer(self, interval=33 if sys.platform == "win32" else 67)
        if sys.platform == "win32":
            self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.play_button.clicked.connect(self.toggle_play)
        self.previous_button.clicked.connect(lambda: self.step_frame(-1))
        self.next_button.clicked.connect(lambda: self.step_frame(1))
        self.subtract_baseline_button.toggled.connect(self._reapply_baselines)
        self.calibration_button.clicked.connect(self.edit_calibration)
        self.slider.sliderPressed.connect(self.pause)
        self.slider.valueChanged.connect(self._slider_changed)
        self.speed.currentIndexChanged.connect(self._speed_changed)
        self.alignment.currentIndexChanged.connect(self._alignment_changed)
        self.takes.currentRowChanged.connect(self._selected)
        self.choose_button.clicked.connect(self.choose_directory)
        self.refresh_button.clicked.connect(self.refresh_recordings)
        self.refresh_recordings()

    def _set_problem(self, text: str) -> None:
        self.problem.setText(text)
        self.problem.setVisible(bool(text))

    def _set_view_mode(self, mode: str) -> None:
        if mode in ("spotlight", "grid") and mode != self._view_mode:
            self._view_mode = mode
            self._relayout()

    def _focus_tile(self, key: str) -> None:
        if key in self.tiles and len(self.tiles) > 1:
            if self._focused_key != key or self._view_mode != "spotlight":
                self._focused_key = key
                self._view_mode = "spotlight"
                self.spotlight_button.setChecked(True)
                self._relayout()

    def choose_directory(self):
        selected = QFileDialog.getExistingDirectory(self, "选择录制目录或录制父目录", str(self.root))
        if selected:
            self.root = Path(selected)
            self.refresh_recordings()

    def refresh_recordings(self):
        self.pause()
        self.path_label.setText(str(self.root))
        self.path_label.setToolTip(str(self.root))
        self.takes.blockSignals(True)
        self.takes.clear()
        try:
            self.recordings = recordings_in(self.root)
            self._set_problem(
                ""
                if self.recordings
                else "此目录没有可回放的 MP4。请选择一段已结束的录制，或包含多段录制的父目录；原始 raw 模式不在此视频回放入口。"
            )
        except (OSError, ValueError) as exc:
            self.recordings = []
            self._set_problem(str(exc))
        for directory in self.recordings:
            self.takes.addItem(directory.name)
        self.takes.blockSignals(False)
        if self.recordings:
            self.takes.setCurrentRow(0)
        else:
            self._episode_dir = None
            self._load([])

    def _selected(self, row):
        if 0 <= row < len(self.recordings):
            self._set_problem("")
            self._episode_dir = self.recordings[row]
            self._load(clips_in(self.recordings[row]))

    def _stop_workers(self):
        workers = [*self.workers.values(), *self._retired]
        for worker in workers:
            worker.shutdown()
        deadline = time.monotonic() + 2
        self._retired = []
        for worker in workers:
            worker.wait(max(1, int((deadline - time.monotonic()) * 1000)))
            if worker.isRunning():
                self._retired.append(worker)
            else:
                worker.deleteLater()
        self.workers = {}

    def _configure_device_panel(self):
        capture = self._sources[0].capture if self._sources else {}
        capture_devices = {
            d["name"]: d for d in (capture or {}).get("devices", []) if isinstance(d, dict) and "name" in d
        }
        panel_devices, seen = [], set()
        for item in self._device_sources:
            if item.owner in seen:
                continue
            seen.add(item.owner)
            meta = capture_devices.get(item.owner, {})
            streams = list(dict.fromkeys([*(meta.get("streams") or []), item.name]))
            panel_devices.append({"name": item.owner, "type": meta.get("type", item.kind), "streams": streams})
        self.device_panel.configure(panel_devices)

    def _load(self, clips):
        self.pause()
        self.epoch += 1
        self._stop_workers()
        for tile in self.tiles.values():
            self.grid.removeWidget(tile)
            tile.hide()
            tile.deleteLater()
        self.tiles = {}
        self._focused_key = None

        devices = (device_sources_in(self._episode_dir, clips[0].capture if clips else None)
                   if self._episode_dir is not None else [])
        sources = [*clips, *devices]
        self._sources = sources
        self._device_sources = devices
        self._data_keys = {str(item.path) for item in devices}
        self._stream_names = {str(item.path): item.name for item in sources}
        self._configure_device_panel()
        self._counts = {str(clip.path): clip.frames or None for clip in sources}
        self._failed_keys = set()
        self._inflight = None
        self._opening = {str(clip.path) for clip in sources}
        self._hardware_maps = {}
        self._software_maps = {}
        self._software_deltas = {}
        self._alignment_notes = {}
        self._baselines = {}
        self._last_device_frames = {}
        self.trigger_start = 0
        self.frame_count = self.position = 0
        self.fps = 30.0
        self._clock_key = next(
            (str(clip.path) for clip in clips if clip.is_source), str(sources[0].path) if sources else None
        )
        self.slider.setRange(0, 0)
        self.slider.setEnabled(False)
        self.alignment.setEnabled(False)
        self.play_button.setEnabled(False)
        self.previous_button.setEnabled(False)
        self.next_button.setEnabled(False)
        self.subtract_baseline_button.blockSignals(True)
        self.subtract_baseline_button.setChecked(False)
        self.subtract_baseline_button.setEnabled(False)
        self.subtract_baseline_button.blockSignals(False)
        self.calibration_button.setEnabled(False)
        self.clock.setText("帧 0 / 0")
        self._clips = clips
        source = next((clip for clip in clips if clip.is_source), None)

        for clip in sources:
            key = str(clip.path)
            if key not in self._data_keys:
                tile = PlaybackTile(clip, key=key)
                tile.focus_clicked.connect(self._focus_tile)
                self.tiles[key] = tile
                if self._focused_key is None and clip.is_source:
                    self._focused_key = key
            worker_class = DeviceWorker if key in self._data_keys else PlaybackWorker
            worker = self.workers[key] = worker_class(
                clip, self.epoch, source=source, calibration_ms=self.calibration_ms
            )
            worker.image_ready.connect(self._show_image)
            worker.opened.connect(self._opened)
            worker.failed.connect(self._failed)
            worker.start()

        if self._focused_key is None and self.tiles:
            self._focused_key = next(iter(self.tiles))

        self._relayout()
        self.scroll.verticalScrollBar().setValue(0)
        self.data_scroll.verticalScrollBar().setValue(0)
        has_video, has_devices = bool(clips), bool(devices)
        self.scroll.setVisible(has_video or not has_devices)
        self.data_scroll.setVisible(has_devices)
        if has_video and has_devices:
            self.preview_splitter.setSizes([430, 290])
        if not sources:
            self.alignment.blockSignals(True)
            self.alignment.setCurrentIndex(0)
            self.alignment.blockSignals(False)
            self._alignment_changed()

    def _relayout(self):
        for tile in self.tiles.values():
            self.grid.removeWidget(tile)
        for idx in range(4):
            self.grid.setColumnStretch(idx, 0)
            self.grid.setRowStretch(idx, 0)

        total = len(self.tiles)
        if not total:
            self._columns = 0
            return

        if self._focused_key not in self.tiles:
            self._focused_key = next(iter(self.tiles))

        if self._view_mode == "spotlight" and total >= 2:
            primary_tile = self.tiles[self._focused_key]
            secondaries = [t for k, t in self.tiles.items() if k != self._focused_key]
            sec_cols = min(3, len(secondaries))
            self._columns = sec_cols
            primary_tile.set_stage_role(is_primary=True, total=total)
            self.grid.addWidget(primary_tile, 0, 0, 1, sec_cols)
            self.grid.setRowStretch(0, 8)
            for idx, tile in enumerate(secondaries):
                tile.set_stage_role(is_primary=False, total=total)
                r = 1 + idx // sec_cols
                c = idx % sec_cols
                self.grid.addWidget(tile, r, c)
                self.grid.setRowStretch(r, 5)
            for c in range(sec_cols):
                self.grid.setColumnStretch(c, 1)
        else:
            columns = min(3, max(1, self.scroll.viewport().width() // 290), total)
            self._columns = columns
            for index, tile in enumerate(self.tiles.values()):
                tile.set_stage_role(is_primary=False, total=total)
                self.grid.addWidget(tile, index // columns, index % columns)
                self.grid.setRowStretch(index // columns, 1)
            for index in range(columns):
                self.grid.setColumnStretch(index, 1)

    def eventFilter(self, watched, event):
        if watched is self.scroll.viewport() and event.type() == QEvent.Type.Resize:
            if self._view_mode == "grid":
                self._relayout()
        return super().eventFilter(watched, event)

    def _opened(self, key, info):
        worker = self.workers.get(key)
        if worker is None or info["epoch"] != worker.epoch:
            return
        self._counts[key] = info["frames"]
        self._opening.discard(key)
        self._alignment_notes[key] = worker.alignment_note
        if worker.trigger_map:
            self._hardware_maps[key] = worker.trigger_map
        elif worker.software_map is not None:
            self._software_maps[key] = worker.software_map
            self._software_deltas[key] = worker.software_deltas
            self._alignment_notes[key] = worker.software_note
        if info.get("baseline"):
            self._baselines[key] = info["baseline"]
        if key == self._clock_key:
            self.fps = info["fps"]
        self._finish_opening()

    def _finish_opening(self):
        if self._opening:
            return
        self.alignment.blockSignals(True)
        self.alignment.setCurrentIndex(1 if self._hardware_maps else 0)
        self.alignment.blockSignals(False)
        self.alignment.setEnabled(bool(self.workers))
        has_software_candidates = any(str(c.path) not in self._hardware_maps for c in self._sources)
        self.calibration_button.setEnabled(bool(self.workers) and has_software_candidates)
        self.calibration_button.setToolTip(
            "" if has_software_candidates else "当前均为硬件同步设备，不允许配置软件标定"
        )
        has_baseline = bool(self._baselines)
        self.subtract_baseline_button.setEnabled(has_baseline)
        if not has_baseline:
            self.subtract_baseline_button.blockSignals(True)
            self.subtract_baseline_button.setChecked(False)
            self.subtract_baseline_button.blockSignals(False)
        self.subtract_baseline_button.setToolTip(
            "在回放预览中减去空载基线（仅显示，不修改原始数据）"
            if has_baseline
            else "当前录制没有可用的空载基线（adc_baseline.json）"
        )
        self._alignment_changed()

    def _alignment_changed(self):
        if self._opening:
            return
        self.pause()
        self.epoch += 1
        self._inflight = None
        self._last_device_frames = {}
        self.position = 0
        self._configure_device_panel()
        if self.alignment.currentData() == "trigger":
            maps = list(self._hardware_maps.values())
            self.trigger_start = max((min(m) for m in maps), default=0)
            end = min((max(m) for m in maps), default=-1)
            self.frame_count = max(0, end - self.trigger_start + 1)
            if self.frame_count > 2**31 - 1:
                self.frame_count = 0
            missing = [
                name
                for key, name in self._stream_names.items()
                if key not in self._hardware_maps and key not in self._software_maps
            ]
            software = [name for key, name in self._stream_names.items() if key in self._software_maps]
            self.note.setText(
                (
                    f"基准范围 P{self.trigger_start}–P{end}。硬件同步按触发号对齐，缺帧留空。"
                    if self.frame_count
                    else "没有可用的共同硬件触发范围，不能按硬同步对齐。"
                )
                + (
                    " 软件设备按曝光或采样时间匹配：" + "、".join(software) + "。"
                    if software
                    else ""
                )
                + (" 缺少有效同步信息：" + "、".join(missing) if missing else "")
            )
        else:
            self.frame_count = max(
                (count or 0 for key, count in self._counts.items() if key not in self._failed_keys), default=0
            )
            self.note.setText("按各文件保存帧号播放，不代表硬件同步；原始数据不修改。")
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(0, self.frame_count - 1))
        self.slider.setValue(0)
        self.slider.blockSignals(False)
        self.slider.setEnabled(self.frame_count > 0)
        self.play_button.setEnabled(self.frame_count > 0)
        for key, tile in self.tiles.items():
            if key not in self._failed_keys:
                tile.pixmap = None
                tile.dot.set_status("idle")
                tile.image.clear()
                tile.image.setText("正在定位…" if self.frame_count else "无可用的对齐范围")
                tile.info.clear()
        self._update_clock()
        if self.frame_count:
            self._request_frames(0)

    def _video_index(self, key, position):
        if self.alignment.currentData() == "trigger":
            mapping = self._hardware_maps.get(key, self._software_maps.get(key, {}))
            return mapping.get(self.trigger_start + position)
        return position if self._counts[key] is None or position < self._counts[key] else None

    def _show_image(self, key, image, info):
        batch = self._inflight
        if (
            info["epoch"] == self.epoch
            and key in self.workers
            and batch is not None
            and key in batch["expected"]
            and info["index"] == batch["indices"][key]
            and info.get("position") == batch["index"]
        ):
            batch["images"][key] = (image, info)
            self._commit_batch()

    def _display_device_frame(self, key, raw_data, raw_image=None):
        baseline = self._baselines.get(key) if self.subtract_baseline_button.isChecked() else None
        if baseline is not None and isinstance(raw_data, dict) and raw_data.get("pressure") is not None:
            shown = apply_baseline(raw_data, baseline)
            return shown, render_values(shown)
        shown = {**raw_data, "baseline_subtracted": False} if isinstance(raw_data, dict) else raw_data
        return shown, (raw_image if raw_image is not None else render_values(shown))

    def _reapply_baselines(self, _checked=False):
        for key, (raw_data, info) in list(self._last_device_frames.items()):
            if key in self._stream_names:
                shown_data, shown_image = self._display_device_frame(key, raw_data, None)
                self.device_panel.update_stream(self._stream_names[key], shown_data, shown_image, info)

    def _commit_batch(self):
        batch = self._inflight
        if batch is None or not batch["expected"].issubset(batch["images"]):
            return
        for key, (image, info) in batch["images"].items():
            if self.alignment.currentData() == "trigger":
                info = {**info, "trigger_id": self.trigger_start + batch["index"]}
                if key in self._software_maps:
                    info.update(alignment_kind="software", delta_ms=self._software_deltas[key][info["trigger_id"]])
            if key in self._data_keys:
                raw_data = info["device_data"]
                self._last_device_frames[key] = (raw_data, info)
                shown_data, shown_image = self._display_device_frame(key, raw_data, image)
                self.device_panel.update_stream(self._stream_names[key], shown_data, shown_image, info)
            else:
                self.tiles[key].show_image(image, info)
                name = self._stream_names[key]
                if "/tactile_" in name and name in self.device_panel.owners:
                    self.device_panel.update_stream(name, {"kind": "tactile", "force_valid": False}, None, info)
        self.position = batch["index"]
        self.slider.blockSignals(True)
        self.slider.setValue(self.position)
        self.slider.blockSignals(False)
        self._update_clock()
        self._inflight = None
        if self.playing and self.position >= self.frame_count - 1:
            self.pause()

    def _failed(self, key, message, epoch):
        if key in self.workers and epoch == self.workers[key].epoch:
            self._failed_keys.add(key)
            self._last_device_frames.pop(key, None)
            was_opening = key in self._opening
            self._opening.discard(key)
            if key in self.tiles:
                self.tiles[key].dot.set_status("err")
                self.tiles[key].image.setText("无法读取视频")
                self.tiles[key].info.setText(message)
            else:
                self.device_panel.update_stream(self._stream_names[key], {"_reset": True, "status": message})
            self._set_problem(f"{self._stream_names[key]}：{message}")
            if was_opening:
                self._finish_opening()
            if self._inflight is not None:
                self._inflight["expected"].discard(key)
                self._inflight["images"].pop(key, None)
                self._commit_batch()

    def _request_frames(self, index):
        if self._inflight is not None:
            return
        indices = {key: self._video_index(key, index) for key in self.workers}
        expected = {key for key, value in indices.items() if key not in self._failed_keys and value is not None}
        self._inflight = {"index": index, "expected": expected, "images": {}, "indices": indices}
        for key, worker in self.workers.items():
            if key in expected:
                worker.request(indices[key], self.epoch, index)
            elif key not in self._failed_keys:
                if key in self._data_keys:
                    self._last_device_frames.pop(key, None)
                    self.device_panel.update_stream(
                        self._stream_names[key], {"_reset": True, "status": "此位置没有有效匹配的设备数据"}
                    )
                    continue
                self.tiles[key].pixmap = None
                self.tiles[key].dot.set_status("idle")
                self.tiles[key].image.clear()
                if self.alignment.currentData() == "trigger":
                    self.tiles[key].image.setText(
                        "缺少此触发帧"
                        if key in self._hardware_maps
                        else "无有效软件匹配帧"
                        if key in self._software_maps
                        else "无有效同步信息"
                    )
                    self.tiles[key].info.setText(f"P{self.trigger_start + index} · {self._alignment_notes.get(key, '')}")
                    name = self._stream_names[key]
                    if "/tactile_" in name and name in self.device_panel.owners:
                        self.device_panel.update_stream(
                            name,
                            {
                                "_reset": True,
                                "kind": "tactile",
                                "force_valid": False,
                                "status": f"P{self.trigger_start + index} 没有有效匹配画面",
                            },
                        )
                else:
                    self.tiles[key].image.setText("已结束")
                    self.tiles[key].info.setText(f"共 {self._counts[key]} 帧，当前请求第 {index + 1} 帧")
        self._commit_batch()

    def _update_clock(self):
        self.previous_button.setEnabled(self.frame_count > 0 and self.position > 0)
        self.next_button.setEnabled(self.frame_count > 0 and self.position < self.frame_count - 1)
        if self.alignment.currentData() == "trigger" and self.frame_count:
            self.clock.setText(f"P{self.trigger_start + self.position} / P{self.trigger_start + self.frame_count - 1}")
        else:
            self.clock.setText(f"帧 {self.position + 1 if self.frame_count else 0} / {self.frame_count}")

    def step_frame(self, direction):
        self.pause()
        self.slider.setValue(max(0, min(self.frame_count - 1, self.position + direction)))

    def set_calibrations(self, values):
        checked = {name: calibration_value(values, name) for name in values}
        self.calibration_ms.update(checked)
        self._load(self._clips)

    def edit_calibration(self):
        self.pause()
        dialog = QDialog(self)
        apply_app_theme(dialog)
        dialog.setWindowTitle("回放软件标定（毫秒，仅本次回放）")
        dialog.setMinimumWidth(460)
        root = QVBoxLayout(dialog)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)
        note = QLabel(
            "正值表示接收延迟：对齐时间 ＝ 接收时间 − 标定值（默认 0 ms）。已有 sync_ns 优先使用且不重复补偿；硬件同步设备不可配置。",
            objectName="mutedLabel",
            wordWrap=True,
        )
        root.addWidget(note)
        card = QFrame()
        card.setObjectName("subCard")
        form = QFormLayout(card)
        form.setContentsMargins(10, 10, 10, 10)
        form.setSpacing(8)
        controls = {}
        software_clips = [clip for clip in self._sources if str(clip.path) not in self._hardware_maps]
        if not software_clips:
            return
        for clip in self._sources:
            if isinstance(clip, Clip) and clip.name.endswith("/stereo") and not clip.is_source:
                # The recorded stereo map is authoritative, including its gaps.
                continue
            if (isinstance(clip, Clip) and clip.is_source) or str(clip.path) not in self._hardware_maps:
                control = QDoubleSpinBox(
                    minimum=-10000,
                    maximum=10000,
                    decimals=3,
                    value=calibration_value(self.calibration_ms, clip.name),
                )
                control.setSuffix(" ms")
                controls[clip.name] = control
                form.addRow(clip.display_name if isinstance(clip, Clip) else clip.name, control)
        root.addWidget(card)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        root.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.set_calibrations({name: control.value() for name, control in controls.items()})

    def _slider_changed(self, value):
        self.epoch += 1
        self._inflight = None
        self.position = min(max(0, self.frame_count - 1), value)
        self._anchor()
        self._update_clock()
        self._request_frames(self.position)

    def _anchor(self):
        self._wall_start = host_time()
        self._position_start = self.position

    def _speed_changed(self):
        if self.playing:
            self._tick()
        self._speed_rate = self.speed.currentData()
        self._anchor()

    def toggle_play(self):
        if self.playing:
            self.pause()
        elif self.frame_count > 1:
            if self.position >= self.frame_count - 1:
                self.slider.setValue(0)
            self.playing = True
            self._anchor()
            self.play_button.setText("暂停")
            self.timer.start()

    def pause(self):
        self.playing = False
        self.timer.stop()
        self.play_button.setText("播放")

    def _tick(self):
        index = min(
            max(0, self.frame_count - 1),
            self._position_start + int((host_time() - self._wall_start) * self.fps * self._speed_rate),
        )
        if index != self.position:
            self._request_frames(index)

    def done(self, result):
        self.pause()
        self.epoch += 1
        self._stop_workers()
        if self._retired:
            self._set_problem("正在等待视频读取结束，请稍后关闭。")
            return
        super().done(result)

    def closeEvent(self, event):
        self.pause()
        self.epoch += 1
        self._stop_workers()
        if self._retired:
            self._set_problem("正在等待视频读取结束，请稍后关闭。")
            event.ignore()
            return
        super().closeEvent(event)
