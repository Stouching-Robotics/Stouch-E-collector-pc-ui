"""Aggregated physical-device viewports and Spotlight / Balanced-Grid stage workspace.

Replaces per-stream miniature tiles with one cohesive instrument card per logical
device, placing the primary camera on a large main stage and secondary devices
in a clean dock strip.
"""
from __future__ import annotations

import json
from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .device_preview import apply_baseline, render_values
from .theme import (
    BadgeLabel,
    GripperBar,
    PALETTE,
    StatusDot,
    apply_app_theme,
    mono_font,
    ui_font,
)

DEVICE_KIND_LABELS = {
    "ego_yctc": "Ego 双目",
    "decxin": "腕部相机",
    "glove": "数据手套",
    "sim_glove": "模拟手套",
    "fingertip": "触觉指套",
    "sim_fingertip": "模拟指套",
    "umi": "UMI 夹爪",
    "sim_source": "模拟同步源",
    "sim_module": "模拟模块",
}

SYNC_BADGE_MAP = {
    "source": ("同步源", "source"),
    "hw": ("硬同步", "hw"),
    "sw": ("软件同步", "sw"),
    "none": ("无同步", "neutral"),
}


def display_devices_for_profile(profile, rows: list[dict]) -> list[dict]:
    """Fold a single-UMI internal stereo source (umi_owner) back into its UMI card.

    In single-gripper mode without an external Ego, ``profile_from_devices`` places
    the gripper's built-in stereo camera as an ``ego_yctc`` source entry named
    ``ego`` with ``options['umi_owner'] == 'umi1'`` (stream ``gripper1/stereo``).
    For UI presentation, merge that built-in stereo back into the UMI card so
    users see one unified ``UMI 夹爪`` card instead of a spurious ``Ego 双目``.
    """
    owners_by_source: dict[str, str] = {}
    for entry in getattr(profile, "devices", ()) or ():
        if getattr(entry, "type", None) == "ego_yctc":
            owner = (getattr(entry, "options", None) or {}).get("umi_owner")
            if isinstance(owner, str) and owner:
                owners_by_source[entry.name] = owner

    row_by_name = {row["name"]: row for row in rows if isinstance(row, dict) and "name" in row}
    umi_rows = [row for row in rows if row.get("type") == "umi"]
    folded_sources: dict[str, tuple[str, dict]] = {}

    for row in rows:
        if row.get("type") != "ego_yctc":
            continue
        owner = owners_by_source.get(row.get("name", ""))
        if not owner and row.get("streams") == ["gripper1/stereo"] and len(umi_rows) == 1:
            owner = umi_rows[0]["name"]
        if owner and owner in row_by_name and row_by_name[owner].get("type") == "umi":
            folded_sources[row["name"]] = (owner, row)

    if not folded_sources:
        return [dict(row) for row in rows]

    source_for_owner = {owner: src_row for owner, src_row in folded_sources.values()}
    result: list[dict] = []
    for row in rows:
        name = row.get("name")
        if name in folded_sources:
            continue
        merged = dict(row)
        if name in source_for_owner:
            src_streams = list(source_for_owner[name].get("streams") or [])
            own_streams = list(row.get("streams") or [])
            merged["streams"] = [*src_streams, *[s for s in own_streams if s not in src_streams]]
            merged["sync"] = "source"
        result.append(merged)
    return result


def primary_stream_for_device(device: dict) -> str:
    """Choose the canonical primary stream key representing a logical device."""
    streams = list(device.get("streams") or [])
    if not streams:
        return device["name"]
    dtype = device.get("type", "")
    if dtype in ("glove", "sim_glove"):
        for suffix in ("/pressure", "/data"):
            for s in streams:
                if s.endswith(suffix):
                    return s
    elif dtype in ("fingertip", "sim_fingertip"):
        for suffix in ("/frames", "/data"):
            for s in streams:
                if s.endswith(suffix):
                    return s
    elif dtype == "umi":
        for suffix in ("/stereo", "/rgb"):
            for s in streams:
                if s.endswith(suffix):
                    return s
    return streams[0]


def friendly_device_title(name: str, dtype: str, side: str | None = None) -> str:
    inferred_side = side
    low_name = name.lower()
    if not inferred_side:
        if "left" in low_name or low_name.endswith("_l"):
            inferred_side = "left"
        elif "right" in low_name or low_name.endswith("_r"):
            inferred_side = "right"
    side_prefix = "左" if inferred_side == "left" else ("右" if inferred_side == "right" else "")

    if dtype in ("glove", "sim_glove"):
        base = f"{side_prefix}手套" if side_prefix else DEVICE_KIND_LABELS[dtype]
    elif dtype in ("fingertip", "sim_fingertip"):
        base = f"{side_prefix}指套" if side_prefix else DEVICE_KIND_LABELS[dtype]
    elif dtype == "decxin":
        base = f"{side_prefix}腕部相机" if side_prefix else "腕部相机"
    elif dtype == "umi":
        base = f"{side_prefix} UMI 夹爪".strip() if side_prefix else "UMI 夹爪"
    else:
        base = DEVICE_KIND_LABELS.get(dtype, dtype or "设备")
    return f"{base} · {name}" if name and name.lower() != base.lower() else (base or name)


class AspectCanvas(QLabel):
    """Dark matte media canvas that scales images cleanly without layout size feedback."""

    double_clicked = Signal()
    clicked = Signal()

    def __init__(
        self,
        placeholder: str = "等待数据",
        *,
        corner_tag: str = "",
        stereo_guide: bool = False,
        min_size: tuple[int, int] = (180, 110),
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("tileImage")
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(*min_size)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self._placeholder = placeholder
        self._corner_tag = corner_tag
        self._stereo_guide = stereo_guide
        self._pixmap: QPixmap | None = None
        self._scaled: QPixmap | None = None

    def set_image(self, image: QImage) -> None:
        self._pixmap = QPixmap.fromImage(image)
        self._rescale()
        self.update()

    def clear_image(self, placeholder: str | None = None) -> None:
        if placeholder is not None:
            self._placeholder = placeholder
        self._pixmap = None
        self._scaled = None
        self.update()

    def _rescale(self) -> None:
        if self._pixmap is not None and self.width() > 2 and self.height() > 2:
            self._scaled = self._pixmap.scaled(
                self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
        else:
            self._scaled = None

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._rescale()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(PALETTE["bg_canvas"]))

        if self._scaled is not None and not self._scaled.isNull():
            x = (self.width() - self._scaled.width()) // 2
            y = (self.height() - self._scaled.height()) // 2
            painter.drawPixmap(x, y, self._scaled)

            if self._stereo_guide and self._scaled.width() >= 200:
                mid_x = x + self._scaled.width() / 2.0
                pen = QPen(QColor(255, 255, 255, 48), 1, Qt.DashLine)
                painter.setPen(pen)
                painter.drawLine(QPointF(mid_x, y + 4), QPointF(mid_x, y + self._scaled.height() - 4))
                painter.setFont(mono_font(8, bold=True))
                painter.setPen(QColor(255, 255, 255, 110))
                painter.drawText(x + 8, y + self._scaled.height() - 8, "L")
                painter.drawText(int(mid_x) + 8, y + self._scaled.height() - 8, "R")
        else:
            painter.setFont(ui_font(9))
            painter.setPen(QColor(PALETTE["text_muted"]))
            painter.drawText(self.rect().adjusted(8, 8, -8, -8), Qt.AlignCenter, self._placeholder)

        if self._corner_tag:
            painter.setFont(ui_font(8, bold=True))
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(self._corner_tag) + 12
            th = fm.height() + 4
            tag_rect = QRectF(6, 6, tw, th)
            painter.setPen(QPen(QColor(70, 76, 86, 180), 1))
            painter.setBrush(QColor(24, 27, 31, 210))
            painter.drawRoundedRect(tag_rect, 3.0, 3.0)
            painter.setPen(QColor("#C8CDD5"))
            painter.drawText(tag_rect, Qt.AlignCenter, self._corner_tag)

        painter.end()


class DeviceViewport(QFrame):
    """Unified viewport card representing one logical hardware device (1..N streams)."""

    focus_requested = Signal(str)
    solo_requested = Signal(str)

    def __init__(
        self,
        device: dict,
        *,
        software_sync_enabled: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("viewportCard")
        self.setProperty("focused", False)
        self.device_name: str = device["name"]
        self.device_type: str = device.get("type", "")
        self.streams: list[str] = list(device.get("streams") or [])
        self.primary_stream: str = primary_stream_for_device(device)
        self.stream: str = self.primary_stream

        raw_sync = device.get("sync", "none")
        if raw_sync == "none" and software_sync_enabled:
            raw_sync = "sw"
        self.sync_kind = raw_sync

        self.frames: int = 0
        self._stream_counts: dict[str, int] = {}
        self.preview_text: str = ""
        self._merged_data: dict = {}
        self._raw_stream_values: dict[str, dict] = {}
        self._last_raw_pressure: dict | None = None
        self._last_pressure_info: dict | None = None
        self._is_primary_stage = False
        self._is_solo = False

        # --- Header bar ---
        self.header = QFrame(self)
        self.header.setObjectName("viewportHeader")
        self.header.setFixedHeight(30)
        h_layout = QHBoxLayout(self.header)
        h_layout.setContentsMargins(8, 2, 8, 2)
        h_layout.setSpacing(6)

        self.status_dot = StatusDot("idle", size=8, parent=self.header)
        self.title = QLabel(friendly_device_title(self.device_name, self.device_type), objectName="tileTitle")
        self.title.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)

        badge_text, badge_style = SYNC_BADGE_MAP.get(self.sync_kind, ("无同步", "neutral"))
        self.sync_badge = BadgeLabel(badge_text, badge_style, parent=self.header)

        self.aux_badge = BadgeLabel("", "ok", parent=self.header)
        self.aux_badge.setVisible(False)

        self.rate_label = QLabel("", objectName="monoReadout")
        self.rate_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px;")

        self.details_button = QToolButton(self.header)
        self.details_button.setObjectName("cardTool")
        self.details_button.setText("数值")
        self.details_button.setToolTip("查看该设备各通道原始数据")
        self.details_button.setVisible(self.device_type not in ("ego_yctc", "decxin", "sim_source", "sim_module"))
        self.details_button.clicked.connect(self.show_details)

        self.focus_button = QToolButton(self.header)
        self.focus_button.setObjectName("cardTool")
        self.focus_button.setText("主视图")
        self.focus_button.setToolTip("切换到主舞台或独享放大显示")
        self.focus_button.clicked.connect(self._on_focus_button)

        h_layout.addWidget(self.status_dot)
        h_layout.addWidget(self.title)
        h_layout.addWidget(self.sync_badge)
        h_layout.addWidget(self.aux_badge)
        h_layout.addStretch(1)
        h_layout.addWidget(self.rate_label)
        h_layout.addWidget(self.details_button)
        h_layout.addWidget(self.focus_button)

        # --- Center viewport body ---
        self._sub_canvases: dict[str, AspectCanvas] = {}
        self.gripper_bar: GripperBar | None = None

        if self.device_type == "umi":
            self.image = self._build_umi_body()
        else:
            is_stereo = self.device_type == "ego_yctc" or self.primary_stream.endswith("/stereo")
            canvas = AspectCanvas("等待数据", stereo_guide=is_stereo, min_size=(180, 110), parent=self)
            canvas.clicked.connect(lambda: self.focus_requested.emit(self.device_name))
            canvas.double_clicked.connect(lambda: self.solo_requested.emit(self.device_name))
            self._sub_canvases[self.primary_stream] = canvas
            self.image = canvas

        # --- Footer telemetry bar ---
        self.footer = QFrame(self)
        self.footer.setObjectName("viewportFooter")
        self.footer.setFixedHeight(24)
        f_layout = QHBoxLayout(self.footer)
        f_layout.setContentsMargins(8, 2, 8, 2)
        self.info = QLabel("已录 0 帧", objectName="tileInfo")
        self.info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        f_layout.addWidget(self.info, 1)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.header)
        root.addWidget(self.image, 1)
        root.addWidget(self.footer)

    def _build_umi_body(self) -> QWidget:
        """Build an integrated multi-camera + gripper gauge body for a UMI device."""
        host = QWidget(self)
        host.setMinimumSize(220, 135)
        host.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        vbox = QVBoxLayout(host)
        vbox.setContentsMargins(4, 4, 4, 2)
        vbox.setSpacing(4)

        stereo_s = next((s for s in self.streams if s.endswith("/stereo")), None)
        rgb_s = next((s for s in self.streams if s.endswith("/rgb")), None)
        tac_l = next((s for s in self.streams if s.endswith("/tactile_left")), None)
        tac_r = next((s for s in self.streams if s.endswith("/tactile_right")), None)

        top_row = QHBoxLayout()
        top_row.setSpacing(4)
        for s_name, tag, guide in (
            (stereo_s, "内置双目", True),
            (rgb_s, "RGB", False),
        ):
            if s_name:
                canvas = AspectCanvas("等待画面", corner_tag=tag, stereo_guide=guide, min_size=(100, 64), parent=host)
                canvas.clicked.connect(lambda: self.focus_requested.emit(self.device_name))
                canvas.double_clicked.connect(lambda: self.solo_requested.emit(self.device_name))
                self._sub_canvases[s_name] = canvas
                top_row.addWidget(canvas, 1)
        if top_row.count():
            vbox.addLayout(top_row, 3)

        tac_row = QHBoxLayout()
        tac_row.setSpacing(4)
        for s_name, tag in ((tac_l, "左触觉"), (tac_r, "右触觉")):
            if s_name:
                canvas = AspectCanvas("等待触觉", corner_tag=tag, min_size=(90, 54), parent=host)
                canvas.clicked.connect(lambda: self.focus_requested.emit(self.device_name))
                canvas.double_clicked.connect(lambda: self.solo_requested.emit(self.device_name))
                self._sub_canvases[s_name] = canvas
                tac_row.addWidget(canvas, 1)
        if tac_row.count():
            vbox.addLayout(tac_row, 2)

        if not self._sub_canvases:
            fallback = AspectCanvas("等待数据", min_size=(160, 100), parent=host)
            fallback.clicked.connect(lambda: self.focus_requested.emit(self.device_name))
            fallback.double_clicked.connect(lambda: self.solo_requested.emit(self.device_name))
            self._sub_canvases[self.primary_stream] = fallback
            vbox.addWidget(fallback, 1)

        if any(s.endswith("/state") for s in self.streams):
            self.gripper_bar = GripperBar(host)
            vbox.addWidget(self.gripper_bar)

        return host

    @property
    def _pixmap(self) -> QPixmap | None:
        primary = self._sub_canvases.get(self.primary_stream)
        if primary is not None and primary._pixmap is not None:
            return primary._pixmap
        for canvas in self._sub_canvases.values():
            if canvas._pixmap is not None:
                return canvas._pixmap
        return None

    def set_sync_mode(self, software_sync_enabled: bool, raw_sync: str) -> None:
        effective = "sw" if (raw_sync == "none" and software_sync_enabled) else raw_sync
        self.sync_kind = effective
        badge_text, badge_style = SYNC_BADGE_MAP.get(effective, ("无同步", "neutral"))
        self.sync_badge.setText(badge_text)
        self.sync_badge.set_kind(badge_style)

    def set_stage_role(self, *, is_primary: bool, is_solo: bool, total_cards: int) -> None:
        self._is_primary_stage = is_primary
        self._is_solo = is_solo
        focused = is_primary and total_cards > 1
        if bool(self.property("focused")) != focused:
            self.setProperty("focused", focused)
            self.style().unpolish(self)
            self.style().polish(self)
        if total_cards <= 1:
            self.focus_button.setVisible(False)
        else:
            self.focus_button.setVisible(True)
            if is_solo:
                self.focus_button.setText("还原")
                self.focus_button.setToolTip("退出独享全屏视图")
            elif is_primary:
                self.focus_button.setText("独享")
                self.focus_button.setToolTip("独享铺满整个预览区")
            else:
                self.focus_button.setText("主视图")
                self.focus_button.setToolTip("将该设备切换到上方主舞台")

    def _on_focus_button(self) -> None:
        if self._is_solo or self._is_primary_stage:
            self.solo_requested.emit(self.device_name)
        else:
            self.focus_requested.emit(self.device_name)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and not self._is_primary_stage:
            self.focus_requested.emit(self.device_name)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.solo_requested.emit(self.device_name)
        super().mouseDoubleClickEvent(event)

    def show_stream_image(self, stream: str, image: QImage, info: dict) -> None:
        self.status_dot.set_status("ok")
        dev_data = info.get("device_data")
        if isinstance(dev_data, dict) and dev_data:
            self._raw_stream_values.setdefault(stream, {}).update(dev_data)
            self._merged_data.update(dev_data)
            if dev_data.get("side"):
                self.title.setText(friendly_device_title(self.device_name, self.device_type, dev_data.get("side")))

        raw_pressure = info.get("raw_device_data")
        if isinstance(raw_pressure, dict) and raw_pressure.get("pressure") is not None:
            self._last_raw_pressure = raw_pressure
            self._last_pressure_info = info

        if self.device_type == "umi":
            if stream.endswith("/state") and isinstance(dev_data, dict):
                if self.gripper_bar is not None:
                    self.gripper_bar.set_state(dev_data.get("percent"), dev_data.get("raw_state"))
            elif stream in self._sub_canvases:
                self._sub_canvases[stream].set_image(image)
            if stream == self.primary_stream or not self.preview_text:
                self._update_rate_telemetry(info)
        elif self.device_type in ("glove", "sim_glove"):
            self._update_glove_composite(image, info)
            if stream == self.primary_stream or not self.preview_text:
                self._update_rate_telemetry(info)
        elif self.device_type in ("fingertip", "sim_fingertip"):
            self._update_fingertip_composite(stream, image, info)
            if stream == self.primary_stream or not self.preview_text:
                self._update_rate_telemetry(info)
        else:
            canvas = self._sub_canvases.get(stream) or self._sub_canvases.get(self.primary_stream)
            if canvas is not None:
                canvas.set_image(image)
            self._update_rate_telemetry(info)

        self._refresh_info()

    def _update_glove_composite(self, fallback_image: QImage, info: dict) -> None:
        canvas = self._sub_canvases.get(self.primary_stream)
        if canvas is None:
            return
        if self._merged_data.get("baseline_subtracted"):
            self.aux_badge.setText("已减基线")
            self.aux_badge.set_kind("ok")
            self.aux_badge.setVisible(True)
        elif self._merged_data.get("ping_seq") is not None:
            self.aux_badge.setText(f"Ping #{self._merged_data['ping_seq']}")
            self.aux_badge.set_kind("neutral")
            self.aux_badge.setVisible(True)
        else:
            self.aux_badge.setVisible(False)

        if self._merged_data.get("pressure") is not None:
            composite = render_values({**self._merged_data, "kind": "glove"})
            canvas.set_image(composite)
        elif canvas._pixmap is None or not self._merged_data.get("pressure"):
            canvas.set_image(fallback_image)

    def _update_fingertip_composite(self, stream: str, fallback_image: QImage, info: dict) -> None:
        canvas = self._sub_canvases.get(self.primary_stream)
        if canvas is None:
            return
        pulse_id = self._merged_data.get("pulse_trigger")
        if stream.endswith("/pulses") and info.get("trigger_id") is not None:
            pulse_id = info["trigger_id"]
            self._merged_data["pulse_trigger"] = pulse_id

        tags = []
        if self._merged_data.get("baseline_subtracted"):
            tags.append("已减基线")
        if pulse_id is not None:
            tags.append(f"脉冲 #{pulse_id}")
        if tags:
            self.aux_badge.setText(" · ".join(tags))
            self.aux_badge.set_kind("ok" if self._merged_data.get("baseline_subtracted") else "hw")
            self.aux_badge.setVisible(True)
        else:
            self.aux_badge.setVisible(False)

        if self._merged_data.get("pressure") is not None:
            composite = render_values({**self._merged_data, "kind": "fingertip"})
            canvas.set_image(composite)
        elif not stream.endswith("/pulses") or canvas._pixmap is None:
            canvas.set_image(fallback_image)

    def reapply_baseline(self, baseline_vec: list[float] | None, enabled: bool) -> None:
        if self._last_raw_pressure is None:
            return
        if enabled and baseline_vec:
            shown = apply_baseline(self._last_raw_pressure, baseline_vec)
        else:
            shown = {**self._last_raw_pressure, "baseline_subtracted": False}
        self._merged_data.update(shown)
        self._raw_stream_values.setdefault(self.primary_stream, {}).update(shown)
        kind = "glove" if self.device_type in ("glove", "sim_glove") else "fingertip"
        image = render_values({**self._merged_data, "kind": kind})
        canvas = self._sub_canvases.get(self.primary_stream)
        if canvas is not None:
            canvas.set_image(image)
        if kind == "glove":
            self._update_glove_composite(image, self._last_pressure_info or {})
        else:
            self._update_fingertip_composite(self.primary_stream, image, self._last_pressure_info or {})
        self._refresh_info()

    def _update_rate_telemetry(self, info: dict) -> None:
        hz = info.get("preview_hz", 0.0)
        trig = info.get("trigger_id")
        trig_str = "—" if trig is None else str(trig)
        self.preview_text = f"预览 {hz:.0f} 帧/秒 · 序号 {info.get('seq')} · 触发编号 {trig_str}"
        badge_parts = []
        if hz > 0:
            badge_parts.append(f"{hz:.0f} FPS")
        if trig is not None:
            badge_parts.append(f"P{trig}")
        self.rate_label.setText(" · ".join(badge_parts))

    def set_stream_counts(self, counts: dict[str, int]) -> None:
        for s in self.streams:
            if s in counts:
                self._stream_counts[s] = counts[s]
        if self.primary_stream in self._stream_counts:
            self.frames = self._stream_counts[self.primary_stream]
        elif self._stream_counts:
            self.frames = max(self._stream_counts.values())
        else:
            self.frames = 0
        self._refresh_info()

    def set_count(self, frames: int) -> None:
        self.frames = frames
        self._refresh_info()

    def _refresh_info(self) -> None:
        parts = [f"已录 {self.frames} 帧"]
        if self.preview_text:
            parts.append(self.preview_text)
        if self.device_type in ("glove", "sim_glove") and "imu_valid" in self._merged_data:
            valid = self._merged_data["imu_valid"]
            parts.append(f"IMU {sum(bool(v) for v in valid)}/{len(valid)}")
        elif self.device_type == "umi" and self.gripper_bar is not None and self.gripper_bar.percent is not None:
            parts.append(f"开合 {self.gripper_bar.percent:.0f}%")
        self.info.setText(" · ".join(parts))

    def reset(self) -> None:
        self.status_dot.set_status("idle")
        self.preview_text = ""
        self.rate_label.setText("")
        self.aux_badge.setVisible(False)
        self._merged_data.clear()
        self._raw_stream_values.clear()
        self._last_raw_pressure = None
        self._last_pressure_info = None
        self._stream_counts.clear()
        for canvas in self._sub_canvases.values():
            canvas.clear_image()
        if self.gripper_bar is not None:
            self.gripper_bar.clear_state()
        self.set_count(0)

    def show_details(self) -> None:
        dialog = QDialog(self)
        apply_app_theme(dialog)
        dialog.setWindowTitle(f"{self.title.text()} · 原始通道数据")
        dialog.resize(740, 540)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(readOnly=True)
        payload = self._raw_stream_values or {self.primary_stream: self._merged_data}
        text.setPlainText(json.dumps(payload, ensure_ascii=False, indent=2))
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()


class StageWorkspace(QWidget):
    """Manages Spotlight (Hero Stage + Dock Strip) and Balanced Large-Grid modes."""

    focus_changed = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._mode = "spotlight"  # "spotlight" | "grid"
        self._cards: dict[str, DeviceViewport] = {}
        self._order: list[str] = []
        self._focused: str | None = None
        self._solo: str | None = None

        # --- Stage control bar ---
        self.toolbar = QFrame(self)
        self.toolbar.setObjectName("stageHeader")
        self.toolbar.setFixedHeight(34)
        tb = QHBoxLayout(self.toolbar)
        tb.setContentsMargins(10, 4, 10, 4)
        tb.setSpacing(8)

        self.summary_label = QLabel("等待加载设备配置", objectName="tileTitle")
        self.hint_label = QLabel("单击从设备切换主视图 · 双击画面独享放大", objectName="mutedLabel")
        self.hint_label.setStyleSheet(f"color: {PALETTE['text_muted']}; font-size: 11px;")

        self.exit_solo_button = QPushButton("退出独享", objectName="segmentButton")
        self.exit_solo_button.setVisible(False)
        self.exit_solo_button.clicked.connect(self.clear_solo)

        self.spotlight_button = QPushButton("主从视图", objectName="segmentButton")
        self.spotlight_button.setCheckable(True)
        self.spotlight_button.setChecked(True)
        self.grid_button = QPushButton("均衡网格", objectName="segmentButton")
        self.grid_button.setCheckable(True)

        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_group.addButton(self.spotlight_button)
        self._mode_group.addButton(self.grid_button)
        self.spotlight_button.clicked.connect(lambda: self.set_mode("spotlight"))
        self.grid_button.clicked.connect(lambda: self.set_mode("grid"))

        tb.addWidget(self.summary_label)
        tb.addWidget(self.hint_label)
        tb.addStretch(1)
        tb.addWidget(self.exit_solo_button)
        tb.addWidget(self.spotlight_button)
        tb.addWidget(self.grid_button)

        # --- Stage stack (Empty / Spotlight / Grid) ---
        self.stack = QStackedWidget(self)

        # Page 0: Empty state
        self.empty_page = QFrame()
        self.empty_page.setObjectName("sidePanel")
        empty_layout = QVBoxLayout(self.empty_page)
        empty_title = QLabel("未选择有效采集设备组合", alignment=Qt.AlignCenter)
        empty_title.setStyleSheet(f"font-size: 14px; font-weight: 600; color: {PALETTE['text_secondary']};")
        empty_sub = QLabel("请在顶部选择预设配置文件，或点击「查找设备」扫描本机接入的相机、手套、指套与夹爪。", alignment=Qt.AlignCenter)
        empty_sub.setStyleSheet(f"color: {PALETTE['text_muted']};")
        empty_layout.addStretch(1)
        empty_layout.addWidget(empty_title)
        empty_layout.addWidget(empty_sub)
        empty_layout.addStretch(1)

        # Page 1: Spotlight mode (Primary Hero Stage + Secondary Dock Strip)
        self.spotlight_splitter = QSplitter(Qt.Vertical)
        self.primary_host = QWidget()
        self.primary_layout = QVBoxLayout(self.primary_host)
        self.primary_layout.setContentsMargins(0, 0, 0, 0)
        self.primary_layout.setSpacing(0)

        self.dock_host = QWidget()
        self.dock_grid = QGridLayout(self.dock_host)
        self.dock_grid.setContentsMargins(0, 0, 0, 0)
        self.dock_grid.setSpacing(8)

        self.spotlight_splitter.addWidget(self.primary_host)
        self.spotlight_splitter.addWidget(self.dock_host)
        self.spotlight_splitter.setStretchFactor(0, 13)
        self.spotlight_splitter.setStretchFactor(1, 8)
        self.spotlight_splitter.setSizes([460, 270])

        # Page 2: Balanced large-grid mode
        self.grid_page = QWidget()
        self.grid_layout = QGridLayout(self.grid_page)
        self.grid_layout.setContentsMargins(0, 0, 0, 0)
        self.grid_layout.setSpacing(8)

        self.stack.addWidget(self.empty_page)
        self.stack.addWidget(self.spotlight_splitter)
        self.stack.addWidget(self.grid_page)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        root.addWidget(self.toolbar)
        root.addWidget(self.stack, 1)

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def focused_device(self) -> str | None:
        return self._focused

    def card_count(self) -> int:
        return len(self._cards)

    def clear(self) -> None:
        self._detach_all()
        for card in self._cards.values():
            card.hide()
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()
        self._order.clear()
        self._focused = None
        self._solo = None
        self._rebuild_layout()

    def set_devices(self, devices: list[dict], *, software_sync_enabled: bool = False) -> dict[str, DeviceViewport]:
        self.clear()
        for dev in devices:
            card = DeviceViewport(dev, software_sync_enabled=software_sync_enabled)
            card.focus_requested.connect(self.set_focus)
            card.solo_requested.connect(self.toggle_solo)
            self._cards[dev["name"]] = card
            self._order.append(dev["name"])

        if self._order:
            default_focus = next(
                (d["name"] for d in devices if d.get("sync") == "source"),
                self._order[0],
            )
            self._focused = default_focus
        self._rebuild_layout()
        return dict(self._cards)

    def set_mode(self, mode: str) -> None:
        if mode not in ("spotlight", "grid"):
            return
        self._solo = None
        self._mode = mode
        self.spotlight_button.setChecked(mode == "spotlight")
        self.grid_button.setChecked(mode == "grid")
        self._rebuild_layout()

    def set_focus(self, device_name: str) -> None:
        if device_name not in self._cards:
            return
        changed = device_name != self._focused or self._mode != "spotlight"
        self._focused = device_name
        if self._solo is not None and self._solo != device_name:
            self._solo = device_name
        if self._mode != "spotlight":
            self._mode = "spotlight"
            self.spotlight_button.setChecked(True)
        if changed:
            self._rebuild_layout()
            self.focus_changed.emit(device_name)

    def toggle_solo(self, device_name: str) -> None:
        if device_name not in self._cards or len(self._cards) <= 1:
            return
        if self._solo == device_name:
            self._solo = None
        else:
            self._focused = device_name
            self._solo = device_name
        self._rebuild_layout()

    def clear_solo(self) -> None:
        if self._solo is not None:
            self._solo = None
            self._rebuild_layout()

    def _detach_all(self) -> None:
        while self.primary_layout.count():
            self.primary_layout.takeAt(0)
        while self.dock_grid.count():
            self.dock_grid.takeAt(0)
        while self.grid_layout.count():
            self.grid_layout.takeAt(0)
        for col in range(4):
            self.dock_grid.setColumnStretch(col, 0)
            self.grid_layout.setColumnStretch(col, 0)
        for row in range(4):
            self.dock_grid.setRowStretch(row, 0)
            self.grid_layout.setRowStretch(row, 0)

    def _rebuild_layout(self) -> None:
        self._detach_all()
        total = len(self._cards)
        self.exit_solo_button.setVisible(self._solo is not None and total > 1)
        self.hint_label.setVisible(total > 1)

        if total == 0:
            self.summary_label.setText("等待加载设备配置")
            self.stack.setCurrentWidget(self.empty_page)
            return

        if self._focused not in self._cards:
            self._focused = self._order[0]

        if self._solo and self._solo in self._cards:
            solo_card = self._cards[self._solo]
            for name, card in self._cards.items():
                is_active = name == self._solo
                card.setVisible(is_active)
                card.set_stage_role(is_primary=is_active, is_solo=is_active, total_cards=total)
            self.primary_layout.addWidget(solo_card)
            self.dock_host.setVisible(False)
            self.stack.setCurrentWidget(self.spotlight_splitter)
            self.summary_label.setText(f"独享视图 · {solo_card.title.text()}")
            return

        if self._mode == "spotlight":
            primary_name = self._focused
            primary_card = self._cards[primary_name]
            secondaries = [self._cards[n] for n in self._order if n != primary_name]

            for name, card in self._cards.items():
                card.setVisible(True)
                card.set_stage_role(is_primary=(name == primary_name), is_solo=False, total_cards=total)

            self.primary_layout.addWidget(primary_card)
            if secondaries:
                self.dock_host.setVisible(True)
                cols = len(secondaries) if len(secondaries) <= 4 else 3
                for idx, card in enumerate(secondaries):
                    r, c = divmod(idx, cols)
                    self.dock_grid.addWidget(card, r, c)
                for c in range(cols):
                    self.dock_grid.setColumnStretch(c, 1)
                rows = (len(secondaries) + cols - 1) // cols
                for r in range(rows):
                    self.dock_grid.setRowStretch(r, 1)
                if sum(self.spotlight_splitter.sizes()) > 0 and self.spotlight_splitter.sizes()[1] == 0:
                    self.spotlight_splitter.setSizes([460, 270])
            else:
                self.dock_host.setVisible(False)

            self.stack.setCurrentWidget(self.spotlight_splitter)
            self.summary_label.setText(
                f"实时视图 ({total} 台设备) · 主舞台：{primary_card.title.text()}"
                if total > 1
                else f"实时视图 · {primary_card.title.text()}"
            )
        else:
            ordered_cards = [self._cards[n] for n in self._order]
            for card in ordered_cards:
                card.setVisible(True)
                card.set_stage_role(is_primary=False, is_solo=False, total_cards=total)

            if total == 1:
                self.grid_layout.addWidget(ordered_cards[0], 0, 0)
                self.grid_layout.setColumnStretch(0, 1)
                self.grid_layout.setRowStretch(0, 1)
            elif total == 2:
                for idx, card in enumerate(ordered_cards):
                    self.grid_layout.addWidget(card, 0, idx)
                    self.grid_layout.setColumnStretch(idx, 1)
                self.grid_layout.setRowStretch(0, 1)
            elif total == 3:
                # Hero 1 + 2 balanced layout: primary spans full top row, two peers split bottom row
                self.grid_layout.addWidget(ordered_cards[0], 0, 0, 1, 2)
                self.grid_layout.addWidget(ordered_cards[1], 1, 0)
                self.grid_layout.addWidget(ordered_cards[2], 1, 1)
                self.grid_layout.setColumnStretch(0, 1)
                self.grid_layout.setColumnStretch(1, 1)
                self.grid_layout.setRowStretch(0, 6)
                self.grid_layout.setRowStretch(1, 5)
            else:
                cols = 2 if total <= 4 else 3
                for idx, card in enumerate(ordered_cards):
                    r, c = divmod(idx, cols)
                    self.grid_layout.addWidget(card, r, c)
                for c in range(cols):
                    self.grid_layout.setColumnStretch(c, 1)
                rows = (total + cols - 1) // cols
                for r in range(rows):
                    self.grid_layout.setRowStretch(r, 1)

            self.stack.setCurrentWidget(self.grid_page)
            self.summary_label.setText(f"均衡网格 ({total} 台设备)")
