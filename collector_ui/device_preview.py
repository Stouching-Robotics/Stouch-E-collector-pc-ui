"""Read-only device values and precision tactile/sensor visualizers shared by live and recorded views."""
from __future__ import annotations

import json
import math
import struct

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .theme import (
    GripperBar,
    PALETTE,
    apply_app_theme,
    draw_thermal_legend,
    mono_font,
    thermal_color,
    ui_font,
)

FINGERTIP_LOW = 600
FINGERTIP_HIGH = 1400
FINGERTIP_DELTA_SPAN = 800.0
GLOVE_DELTA_SPAN = 1500.0


def apply_baseline(data, baseline):
    """Return a display-only copy of device data with pressure baseline subtracted."""
    if not isinstance(data, dict):
        return data
    pressure = data.get("pressure")
    if not baseline or not isinstance(pressure, (list, tuple)) or len(pressure) != len(baseline):
        return {**data, "baseline_subtracted": False}
    adjusted = [
        round(float(v) - float(b), 1) if isinstance(v, (int, float)) and math.isfinite(v) else v
        for v, b in zip(pressure, baseline)
    ]
    return {**data, "pressure": adjusted, "baseline_subtracted": True}


def packet_values(packets):
    result = {}
    for packet in packets:
        result.update(sequence=packet.seq, device_timestamp=packet.device_ts)
        if packet.encoding == "esp32_state":
            fields = dict(packet.meta)
            if not fields:
                for part in packet.payload.decode(errors="replace").split():
                    if "=" in part:
                        key, value = part.split("=", 1)
                        try:
                            fields[key] = int(value)
                        except ValueError:
                            pass
            result.update(
                kind="gripper",
                percent=fields.get("PCT"),
                raw_state=fields.get("ST"),
                controller_fields=fields,
                gripped_valid=False,
            )
        elif packet.encoding in ("stouch_g_frame", "stouch_c_frame"):
            from collector.devices.fingertip import protocol as F
            from collector.devices.glove import protocol as G

            kind_meta = packet.meta.get("kind")
            if kind_meta == "sync_pulse":
                result.update(
                    kind="fingertip",
                    pulse_trigger=packet.trigger_id,
                    pulse_edge_us=packet.meta.get("edge_us"),
                    pulse_period_us=packet.meta.get("period_us"),
                )
                continue

            frame = F.parse_frame(packet.payload)
            glove = packet.encoding == "stouch_g_frame"
            result.update(kind="glove" if glove else "fingertip", device_timestamp=frame.timestamp_us)
            side = G.side_from_version(frame.version) if glove else F.side_from_version(frame.version)
            if side:
                result["side"] = side
            if frame.kind == F.TYPE_PRESSURE:
                if glove:
                    vals, mask = G.unpack_pressure(frame.payload)
                    result["pressure"] = vals
                    result["range_mask"] = mask
                else:
                    result["pressure"] = F.unpack_pressure(frame.payload, version=frame.version)
                result["pressure_valid"] = True
            elif frame.kind == F.TYPE_IMU:
                if glove:
                    mask = G.imu_valid_mask(frame.payload)
                    result.update(
                        imu_valid=[bool(mask & (1 << i)) for i in range(16)] if mask is not None else [],
                        quaternion=[v / 16384 for v in struct.unpack("<64h", frame.payload[2:])],
                    )
                else:
                    mask, *quat = struct.unpack("<Hhhhh", frame.payload)
                    result.update(imu_valid=[bool(mask & 1)], quaternion=[v / 16384 for v in quat])
            elif glove and frame.kind == G.TYPE_PING_ACK:
                ack = G.parse_ping_ack(frame.payload)
                if ack is not None:
                    result["ping_seq"] = ack.seq
            elif not glove and frame.kind == F.TYPE_SYNC_PULSE:
                pulse = F.parse_pulse(frame.payload)
                if pulse is not None:
                    result["pulse_trigger"] = packet.trigger_id if packet.trigger_id is not None else pulse.count
                    result["pulse_edge_us"] = pulse.edge_us
        elif packet.encoding == "mjpeg" and "/tactile_" in packet.stream:
            force = {key: packet.meta.get(key) for key in ("fx", "fy", "fz")}
            valid = packet.meta.get("force_valid") is True and all(
                isinstance(value, (int, float)) and math.isfinite(value) for value in force.values()
            )
            result.update(kind="tactile", force_valid=valid)
            if result["force_valid"]:
                result["force"] = force
        elif packet.encoding == "h264":
            result.update(
                kind="ego",
                trigger_id=packet.trigger_id,
                left_exposure_us=packet.meta.get("left_exposure_us"),
                right_exposure_us=packet.meta.get("right_exposure_us"),
            )
    return result


def summary(data):
    lines = []
    if "percent" in data:
        lines.append(f"夹爪开合：{data['percent'] if data['percent'] is not None else '不可用'} %")
    if "raw_state" in data:
        lines.append(f"原始 ST：{data['raw_state']}（不作为已验证抓握结果）")
    pressure = data.get("pressure")
    if pressure is not None:
        values = [v for v in pressure if isinstance(v, (int, float)) and math.isfinite(v)]
        if values:
            if data.get("baseline_subtracted"):
                lines.append(f"压力（已减基线）：{len(pressure)} 点，范围 {min(values):+.1f}–{max(values):+.1f} ΔADC")
            else:
                lines.append(f"原始压力：{len(pressure)} 点，范围 {min(values):g}–{max(values):g} ADC")
        else:
            lines.append("压力：无效／不可用")
    if "imu_valid" in data:
        valid = data["imu_valid"]
        lines.append(f"IMU 有效：{sum(bool(v) for v in valid)}/{len(valid)}")
    if data.get("quaternion"):
        q_order = data.get("quaternion_order", "WXYZ").lower()
        q_label = ",".join(q_order)
        lines.append(f"四元数 {q_label}：" + ", ".join(f"{v:+.3f}" for v in data["quaternion"][:4]))
    if data.get("kind") == "tactile":
        lines.append("触觉力：" + str(data.get("force")) if data.get("force_valid") else "触觉：原始图像；Fx/Fy/Fz 未解算")
    if data.get("trigger_id") is not None:
        lines.append(f"触发号：P{data['trigger_id']}")
    if data.get("pulse_trigger") is not None:
        lines.append(f"同步脉冲：#{data['pulse_trigger']}")
    if data.get("left_exposure_us") is not None:
        lines.append(f"左／右曝光：{data['left_exposure_us']} / {data.get('right_exposure_us')} µs")
    if data.get("device_timestamp") is not None:
        lines.append(f"设备原始时间：{data['device_timestamp']} µs")
    if data.get("status"):
        lines.append(data["status"])
    return "\n".join(lines) or "等待设备数据"


def _render_fingertip_heatmap(pressure, side=None, *, baseline_subtracted=False, imu_valid=None, quaternion=None):
    """Render 5 anatomical finger tactile pads (8x4 taxels each) with thermal legend."""
    cell = 20
    pad_pad = 6
    pad_w = 4 * cell + 2 * pad_pad
    pad_h = 8 * cell + 2 * pad_pad + 6
    gap = 12
    margin_x = 16
    top = 48
    stagger = (16, 5, 0, 7, 18) if side != "right" else (18, 7, 0, 5, 16)
    max_stagger = max(stagger)
    legend_space = 72
    footer_h = 28

    width = margin_x * 2 + 5 * pad_w + 4 * gap + legend_space
    height = top + pad_h + max_stagger + footer_h + 10

    image = QImage(width, height, QImage.Format_RGB888)
    image.fill(QColor(PALETTE["bg_canvas"]))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing, True)

    valid_vals = [v for v in pressure if isinstance(v, (int, float)) and math.isfinite(v)]
    low = 0.0 if baseline_subtracted else float(FINGERTIP_LOW)
    span = FINGERTIP_DELTA_SPAN if baseline_subtracted else float(FINGERTIP_HIGH - FINGERTIP_LOW)

    # Top instrument header
    painter.setFont(ui_font(9, bold=True))
    painter.setPen(QColor(PALETTE["text_secondary"]))
    hand_label = "右手五指阵列" if side == "right" else ("左手五指阵列" if side == "left" else "五指触觉阵列")
    mode_label = "ΔADC (已减基线)" if baseline_subtracted else "原始 ADC"
    painter.drawText(margin_x, 20, f"{hand_label} · 5×32 点 · {mode_label}")

    if valid_vals:
        painter.setFont(mono_font(8))
        painter.setPen(QColor(PALETTE["text_primary"]))
        peak_str = f"峰值 {max(valid_vals):+.0f}" if baseline_subtracted else f"范围 {min(valid_vals):.0f}–{max(valid_vals):.0f}"
        if imu_valid:
            imu_ok = "正常" if any(bool(x) for x in imu_valid) else "离线"
            peak_str += f"  |  IMU {imu_ok}"
        painter.drawText(QRect(margin_x, 6, width - margin_x * 2 - legend_space, 20),
                         Qt.AlignRight | Qt.AlignVCenter, peak_str)

    order = (4, 3, 2, 1, 0) if side == "right" else (0, 1, 2, 3, 4)
    names = ("小指", "无名指", "中指", "食指", "拇指") if side == "right" else ("拇指", "食指", "中指", "无名指", "小指")

    for position, finger in enumerate(order):
        px = margin_x + position * (pad_w + gap)
        py = top + stagger[position]
        # Finger pad housing with rounded fingertip contour
        housing = QRectF(px, py, pad_w, pad_h)
        painter.setPen(QPen(QColor("#2F353E"), 1.0))
        painter.setBrush(QColor("#1A1D22"))
        painter.drawRoundedRect(housing, 12.0, 12.0)

        # Finger title above housing
        painter.setFont(ui_font(9, bold=True))
        painter.setPen(QColor("#C8CDD6"))
        painter.drawText(QRect(px, py - 18, pad_w, 16), Qt.AlignCenter, names[position])

        finger_vals = []
        gx0 = px + pad_pad
        gy0 = py + pad_pad + 4
        for row in range(8):
            for col in range(4):
                value = pressure[finger * 32 + row * 4 + col]
                cell_rect = QRectF(gx0 + col * cell + 1, gy0 + row * cell + 1, cell - 2, cell - 2)
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor("#22262C"))
                    painter.drawRoundedRect(cell_rect, 2.5, 2.5)
                    continue
                finger_vals.append(float(value))
                level = min(1.0, max(0.0, (float(value) - low) / span))
                painter.setPen(Qt.NoPen)
                painter.setBrush(thermal_color(level))
                painter.drawRoundedRect(cell_rect, 2.5, 2.5)

        # Per-finger peak readout beneath pad
        painter.setFont(mono_font(8))
        painter.setPen(QColor(PALETTE["text_secondary"]))
        f_peak = (f"{max(finger_vals):+.0f}" if baseline_subtracted else f"{max(finger_vals):.0f}") if finger_vals else "—"
        painter.drawText(QRect(px, int(py + pad_h + 3), pad_w, 16), Qt.AlignCenter, f_peak)

    # Right vertical legend bar
    bar_x = width - legend_space + 10
    bar_rect = QRect(bar_x, top + 6, 10, pad_h - 12)
    low_label = "0" if baseline_subtracted else str(FINGERTIP_LOW)
    high_label = f"+{int(FINGERTIP_DELTA_SPAN)}" if baseline_subtracted else str(FINGERTIP_HIGH)
    draw_thermal_legend(painter, bar_rect, low_label, high_label)

    painter.end()
    return image


def _glove_display_value(pressure, row, column, side):
    if side == "right":
        return pressure[column * 16 + (15 - row)]
    return pressure[row * 16 + column]


def _render_glove_preview(
    pressure,
    imu_valid,
    quaternion,
    *,
    side=None,
    baseline_subtracted=False,
    ping_seq=None,
    quaternion_order="WXYZ",
):
    """Render 16x16 tactile matrix + thermal legend + compact 16-channel IMU status panel."""
    cell = 17
    margin = 14
    top = 34
    grid_px = 16 * cell
    legend_w = 58
    has_imu = bool(imu_valid) and len(imu_valid) >= 16
    imu_panel_w = 276 if has_imu else 0
    gap = 12 if has_imu else 0

    width = margin + grid_px + 10 + legend_w + gap + imu_panel_w + margin
    height = top + grid_px + margin + 4

    image = QImage(width, height, QImage.Format_RGB888)
    image.fill(QColor(PALETTE["bg_canvas"]))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing, True)

    valid_vals = [v for v in pressure if isinstance(v, (int, float)) and math.isfinite(v)]
    side_text = "右手" if side == "right" else ("左手" if side == "left" else "手套")
    if baseline_subtracted:
        stats = f"min {min(valid_vals):+.0f} · max {max(valid_vals):+.0f} ΔADC" if valid_vals else "无有效值"
        header = f"{side_text} 16×16 压力 (已减基线) · {stats}"
        scale = GLOVE_DELTA_SPAN
        low_lbl, high_lbl = "0", f"+{int(GLOVE_DELTA_SPAN)}"
    else:
        stats = f"min {min(valid_vals):g} · max {max(valid_vals):g} ADC" if valid_vals else "无有效值"
        header = f"{side_text} 16×16 压力 · {stats}"
        scale = 4095.0
        low_lbl, high_lbl = "0", "4095"

    painter.setFont(ui_font(9, bold=True))
    painter.setPen(QColor(PALETTE["text_secondary"]))
    painter.drawText(margin, 21, header)

    # Frame around 16x16 matrix
    frame_rect = QRectF(margin - 3, top - 3, grid_px + 6, grid_px + 6)
    painter.setPen(QPen(QColor("#2D323A"), 1.0))
    painter.setBrush(QColor("#1A1D21"))
    painter.drawRoundedRect(frame_rect, 4.0, 4.0)

    for row in range(16):
        for column in range(16):
            value = _glove_display_value(pressure, row, column, side)
            rect = QRectF(margin + column * cell + 0.5, top + row * cell + 0.5, cell - 1.5, cell - 1.5)
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor("#22262C"))
                painter.drawRoundedRect(rect, 2.0, 2.0)
                continue
            level = min(1.0, max(0.0, float(value) / scale))
            painter.setPen(Qt.NoPen)
            painter.setBrush(thermal_color(level))
            painter.drawRoundedRect(rect, 2.0, 2.0)

    bar_rect = QRect(margin + grid_px + 10, top + 4, 9, grid_px - 8)
    draw_thermal_legend(painter, bar_rect, low_lbl, high_lbl)

    if has_imu:
        x0 = margin + grid_px + 10 + legend_w + gap
        valid_count = sum(bool(v) for v in imu_valid[:16])
        q_tag = quaternion_order.lower()
        ping_note = f" · Ping #{ping_seq}" if ping_seq is not None else ""
        painter.setFont(ui_font(9, bold=True))
        painter.setPen(QColor(PALETTE["text_secondary"]))
        painter.drawText(x0, 21, f"16 路姿态 IMU ({valid_count}/16 在线 · {q_tag}){ping_note}")

        bw = imu_panel_w // 4
        bh = grid_px // 4
        quat_list = quaternion if isinstance(quaternion, (list, tuple)) and len(quaternion) >= 64 else None
        for ch in range(16):
            cx = x0 + (ch % 4) * bw
            cy = top + (ch // 4) * bh
            ok = bool(imu_valid[ch])
            card_r = QRectF(cx, cy, bw - 4, bh - 4)
            painter.setPen(QPen(QColor("#2E3D34" if ok else "#442C2E"), 1.0))
            painter.setBrush(QColor("#1D2521" if ok else "#281E20"))
            painter.drawRoundedRect(card_r, 3.0, 3.0)

            # Top status accent bar
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#4CA371" if ok else "#B84A4A"))
            painter.drawRoundedRect(QRectF(cx + 4, cy + 4, 6, 6), 3.0, 3.0)

            painter.setFont(mono_font(8, bold=True))
            painter.setPen(QColor("#C8D6CE" if ok else "#D49B9B"))
            painter.drawText(int(cx + 14), int(cy + 11), f"#{ch + 1:02d}")

            if quat_list is not None:
                q = quat_list[ch * 4 : ch * 4 + 4]
                if all(isinstance(v, (int, float)) and math.isfinite(v) for v in q):
                    painter.setFont(mono_font(7))
                    painter.setPen(QColor("#9AA3AE" if ok else "#8C6F72"))
                    painter.drawText(int(cx + 4), int(cy + 27), f"{q[0]:+.2f} {q[1]:+.2f}")
                    painter.drawText(int(cx + 4), int(cy + 41), f"{q[2]:+.2f} {q[3]:+.2f}")
    painter.end()
    return image


def render_values(data):
    pressure = data.get("pressure")
    subtracted = bool(data.get("baseline_subtracted"))
    if pressure:
        if data.get("kind") == "fingertip" and len(pressure) == 160:
            return _render_fingertip_heatmap(
                pressure,
                data.get("side"),
                baseline_subtracted=subtracted,
                imu_valid=data.get("imu_valid"),
                quaternion=data.get("quaternion"),
            )
        if data.get("kind") == "glove" and len(pressure) == 256:
            return _render_glove_preview(
                pressure,
                data.get("imu_valid"),
                data.get("quaternion"),
                side=data.get("side"),
                baseline_subtracted=subtracted,
                ping_seq=data.get("ping_seq"),
                quaternion_order=data.get("quaternion_order", "WXYZ"),
            )
        image = QImage(480, 320, QImage.Format_RGB888)
        image.fill(QColor(PALETTE["bg_canvas"]))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing, True)
        columns = 16 if len(pressure) == 256 else 20
        cell = 18
        scale = GLOVE_DELTA_SPAN if subtracted else 4095.0
        for i, value in enumerate(pressure):
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                continue
            level = min(1.0, max(0.0, float(value) / scale))
            painter.fillRect(
                12 + (i % columns) * cell,
                12 + (i // columns) * cell,
                cell - 2,
                cell - 2,
                thermal_color(level),
            )
        painter.end()
        return image

    image = QImage(480, 180, QImage.Format_RGB888)
    image.fill(QColor(PALETTE["bg_canvas"]))
    painter = QPainter(image)
    painter.setFont(ui_font(10))
    painter.setPen(QColor(PALETTE["text_primary"]))
    painter.drawText(image.rect().adjusted(16, 14, -16, -14), Qt.AlignLeft | Qt.AlignVCenter, summary(data))
    painter.end()
    return image


class _ResponsivePicture(QLabel):
    """Pixmap label that scales cleanly to its card without forcing overflow."""

    def __init__(self, height=200):
        super().__init__(alignment=Qt.AlignCenter)
        self._pixmap = None
        self._min_height = height
        self.setStyleSheet(f"background: {PALETTE['bg_canvas']}; border: 1px solid {PALETTE['border_subtle']}; border-radius: 3px;")
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)

    def sizeHint(self):
        return QSize(360, self._min_height)

    def minimumSizeHint(self):
        return QSize(180, self._min_height)

    def set_image(self, image):
        self._pixmap = QPixmap.fromImage(image)
        self._rescale()

    def clear_image(self):
        self._pixmap = None
        self.clear()

    def _rescale(self):
        if self._pixmap is not None and self.width() > 0 and self.height() > 0:
            self.setPixmap(self._pixmap.scaled(self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rescale()


class DeviceCard(QGroupBox):
    """Structured matte instrument card for recorded/live sensor playback."""

    def __init__(self, name, *, show_images=True):
        super().__init__(name)
        self.show_images = show_images
        self.values = {}
        self.labels = {}
        self.pictures = {}
        self.gripper_bars = {}
        self.layout = QVBoxLayout(self)
        self.layout.setSizeConstraint(QVBoxLayout.SetMinimumSize)
        self.layout.setContentsMargins(10, 14, 10, 8)
        self.layout.setSpacing(6)
        self._content = QVBoxLayout()
        self._content.setSpacing(6)
        self.layout.addLayout(self._content, 1)

        self.details = QPushButton("原始数值…")
        self.details.setObjectName("cardTool")
        self.details.clicked.connect(self.show_details)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(self.details)
        self.layout.addLayout(footer)

    def update_value(self, stream, data, image=None, info=None):
        relayout = stream not in self.labels
        current = self.values.setdefault(stream, {})
        if data.get("_reset"):
            current.clear()
            if stream in self.pictures:
                self.pictures[stream].clear_image()
            if stream in self.gripper_bars:
                self.gripper_bars[stream].clear_state()
        current.update(data)
        if stream not in self.labels:
            label = QLabel(wordWrap=True)
            label.setObjectName("tileInfo")
            label.setMinimumWidth(0)
            label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
            self.labels[stream] = label
            self._content.addWidget(label)
            label.show()

        title = stream + "\n" + summary(current)
        if info and info.get("trigger_id") is not None:
            row_note = f" · 文件第 {info['index'] + 1} 行" if info.get("index") is not None else ""
            if info.get("alignment_kind") == "software":
                delta = info.get("delta_ms")
                delta_note = f" Δ{delta:+.1f} ms" if isinstance(delta, (int, float)) else ""
                title += f"\n参考 P{info['trigger_id']} · 软件匹配{delta_note}{row_note}"
            else:
                title += f"\n硬件同步 P{info['trigger_id']}{row_note}"
        self.labels[stream].setText(title)

        if current.get("kind") == "gripper" or "percent" in current:
            if stream not in self.gripper_bars:
                relayout = True
                bar = GripperBar()
                self.gripper_bars[stream] = bar
                self._content.addWidget(bar)
                bar.show()
            self.gripper_bars[stream].set_state(current.get("percent"), current.get("raw_state"))

        if (
            self.show_images
            and image is not None
            and data.get("kind") in ("glove", "fingertip")
            and ("pressure" in data or "quaternion" in data)
        ):
            if stream not in self.pictures:
                relayout = True
                pic = _ResponsivePicture(height=210)
                self.pictures[stream] = pic
                self._content.addWidget(pic, 1)
                pic.show()
            self.pictures[stream].set_image(image)

        if relayout:
            streams = sorted(
                self.labels,
                key=lambda name: (
                    name.endswith("/aux"),
                    not name.endswith(("/pressure", "/frames", "/data")),
                    name,
                ),
            )
            for name in streams:
                if name in self.pictures:
                    self._content.removeWidget(self.pictures[name])
                if name in self.gripper_bars:
                    self._content.removeWidget(self.gripper_bars[name])
                self._content.removeWidget(self.labels[name])
            for name in streams:
                if name in self.pictures:
                    self._content.addWidget(self.pictures[name], 1)
                    self.pictures[name].show()
                if name in self.gripper_bars:
                    self._content.addWidget(self.gripper_bars[name])
                    self.gripper_bars[name].show()
                self._content.addWidget(self.labels[name])
                self.labels[name].show()
            self.updateGeometry()

    def show_details(self):
        dialog = QDialog(self)
        apply_app_theme(dialog)
        dialog.setWindowTitle(self.title() + " · 原始设备值")
        dialog.resize(740, 560)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(readOnly=True)
        text.setPlainText(json.dumps(self.values, ensure_ascii=False, indent=2))
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()


class DevicePanel(QWidget):
    def __init__(self, *, show_images=True):
        super().__init__()
        self.show_images = show_images
        self._card_min_width = 360 if show_images else 280
        self._columns = 0
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(6, 4, 6, 6)
        self.layout.setSpacing(6)
        self.cards = {}
        self.owners = {}
        self.message = QLabel("设备原始数据预览（压力 ADC 为原始采样值，未标定字段不作为物理力值测量结果）", wordWrap=True)
        self.message.setObjectName("mutedLabel")
        self.layout.addWidget(self.message)
        self.grid = QGridLayout()
        self.grid.setSpacing(8)
        self.layout.addLayout(self.grid, 1)

    def clear(self):
        for card in self.cards.values():
            self.grid.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards = {}
        self.owners = {}
        self._columns = 0

    def configure(self, devices):
        self.clear()
        for device in devices:
            name = device["name"]
            title = f"{name} · {device.get('type', '')}" if device.get("type") else name
            self.cards[name] = DeviceCard(title, show_images=self.show_images)
            for stream in device.get("streams", []):
                self.owners[stream] = name
        self._relayout(force=True)

    def update_stream(self, stream, data, image=None, info=None):
        owner = self.owners.get(stream, stream.split("/")[0])
        if owner not in self.cards:
            self.cards[owner] = DeviceCard(owner, show_images=self.show_images)
            self._relayout(force=True)
        self.cards[owner].update_value(stream, data, image, info)

    def _relayout(self, *, force=False):
        count = len(self.cards)
        if not count:
            self._columns = 0
            return
        fits = max(1, self.width() // self._card_min_width)
        wanted = 1 if count <= 1 else 2 if count <= 4 else 3
        columns = max(1, min(wanted, fits, count))
        if not force and columns == self._columns:
            return
        self._columns = columns
        for card in self.cards.values():
            self.grid.removeWidget(card)
        for index, card in enumerate(self.cards.values()):
            self.grid.addWidget(card, index // columns, index % columns)
        for col in range(3):
            self.grid.setColumnStretch(col, 1 if col < columns else 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout(force=False)
