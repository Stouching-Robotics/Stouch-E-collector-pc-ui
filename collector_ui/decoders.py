"""Turn preview packets into QImages. Runs in the preview thread, never in the
recording path. Decoders are chosen by stream encoding."""
from __future__ import annotations

import sys
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter

from collector.core.packet import Packet
from .theme import PALETTE, thermal_color

MAX_WIDTH = 640      # display only; original recording resolution is unchanged


def has_idr(payload: bytes) -> bool:
    """True when an Annex-B buffer contains an IDR slice (NAL type 5)."""
    position = 0
    while True:
        position = payload.find(b"\x00\x00\x01", position)
        if position < 0 or position + 3 >= len(payload):
            return False
        if payload[position + 3] & 0x1F == 5:
            return True
        position += 3


def _text_image(lines: list[str], *, background: str = PALETTE["bg_canvas"]) -> QImage:
    image = QImage(480, 270, QImage.Format_RGB888)
    image.fill(QColor(background))
    painter = QPainter(image)
    painter.setPen(QColor(PALETTE["text_primary"]))
    font = QFont()
    font.setPointSize(12)
    painter.setFont(font)
    painter.drawText(image.rect(), Qt.AlignCenter, "\n".join(lines))
    painter.end()
    return image


class MjpegDecoder:
    def __init__(self, thread_count: int = 1):
        try:
            import av
        except ImportError:
            av = None
        self._av = av
        self._av_ctx: Any = None
        # Each MJPEG stream runs in its own worker thread; 1 SLICE thread per
        # stream avoids thread oversubscription while releasing the Python GIL.
        self.thread_count = max(1, min(int(thread_count), 2))
        self._consecutive_failures = 0

    def _close_ctx(self) -> None:
        ctx, self._av_ctx = self._av_ctx, None
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass

    def set_thread_count(self, thread_count: int) -> None:
        count = max(1, min(int(thread_count), 2))
        if count != self.thread_count:
            self.thread_count = count
            self._close_ctx()

    def _decode_with_av(self, payload: bytes) -> QImage | None:
        if self._av is None:
            return None
        try:
            if self._av_ctx is None:
                self._av_ctx = self._av.CodecContext.create("mjpeg", "r")
                self._av_ctx.thread_type = "SLICE"
                self._av_ctx.thread_count = self.thread_count
            frames = self._av_ctx.decode(self._av.Packet(payload))
            if not frames:
                return None
            frame = frames[-1]
            width = min(frame.width, MAX_WIDTH)
            height = max(2, round(frame.height * width / frame.width / 2) * 2)
            bgra = frame.reformat(width=width, height=height, format="bgra")
            plane = bgra.planes[0]
            return QImage(bytes(plane), width, height, plane.line_size, QImage.Format_RGB32).copy()
        except Exception:
            self._close_ctx()
            return None

    def feed(self, packets: list[Packet], broken: bool) -> QImage | None:
        payload = packets[-1].payload
        if not payload:
            return None
        # Prefer PyAV: PySide6's QImage.fromData / scaledToWidth hold the Python
        # GIL and serialize all 6 MJPEG preview workers in dual-UMI captures.
        image = self._decode_with_av(payload)
        if image is None:
            qt_img = QImage.fromData(payload, "JPEG")
            if not qt_img.isNull():
                image = (qt_img.scaledToWidth(MAX_WIDTH, Qt.FastTransformation)
                         if qt_img.width() > MAX_WIDTH else qt_img)
        if image is None:
            self._consecutive_failures += 1
            if self._consecutive_failures >= 30:
                self._consecutive_failures = 0
                raise RuntimeError("MJPEG 预览连续解码失败，已重置解码器")
            return None
        self._consecutive_failures = 0
        return image


class H264Decoder:
    """Sequential H.264 live preview decoder with automatic hardware acceleration.

    Supports universal system-FFmpeg hardware decode (``rkmpp``, ``v4l2m2m``),
    PyAV HWAccel (``cuda``, ``d3d11va``, ``qsv``, ``vaapi``, ``videotoolbox``),
    and automatic seamless fallback to PyAV CPU software decode.
    """

    def __init__(self, thread_count: int = 4, *, decode_mode: str = "auto"):
        try:
            import av
        except ImportError:
            av = None
        self._av = av
        self._context: Any = None
        self._sys_hw: Any = None
        self._hw_failed = False
        self._waiting = True
        self.thread_count = max(1, int(thread_count))
        self.decode_mode = (decode_mode or "auto").strip().lower()
        self._resolved_mode: str | None = None
        self.decoded = self.skipped = 0

    def _close_ctx(self) -> None:
        old_sw, self._context = self._context, None
        if old_sw is not None:
            try:
                old_sw.close()
            except Exception:
                pass
        old_hw, self._sys_hw = self._sys_hw, None
        if old_hw is not None:
            try:
                old_hw.close()
            except Exception:
                pass

    def set_thread_count(self, thread_count: int) -> None:
        count = max(1, int(thread_count))
        if count != self.thread_count:
            self.thread_count = count
            if self._context is not None:
                self._reset()

    def set_decode_mode(self, decode_mode: str) -> None:
        mode = (decode_mode or "auto").strip().lower()
        if mode != self.decode_mode:
            self.decode_mode = mode
            self._resolved_mode = None
            self._hw_failed = False
            self._reset()

    def _effective_mode(self) -> str:
        if self._hw_failed:
            return "software"
        if self._resolved_mode is not None:
            return self._resolved_mode
        if self.decode_mode == "auto":
            try:
                from collector.media.capabilities import list_preview_decode_paths
                self._resolved_mode = str(list_preview_decode_paths().get("recommended") or "software")
            except Exception:
                self._resolved_mode = "software"
        else:
            self._resolved_mode = self.decode_mode
        return self._resolved_mode

    def _reset(self) -> None:
        self._close_ctx()
        self._waiting = True

    def _open_pyav_context(self, mode: str) -> None:
        if mode in ("cuda", "d3d11va", "qsv", "vaapi", "videotoolbox"):
            try:
                from av.codec.hwaccel import HWAccel
                hw = HWAccel(device_type=mode, allow_software_fallback=False)
                ctx = self._av.CodecContext.create("h264", "r", hwaccel=hw)
                ctx.thread_type = "SLICE"
                ctx.thread_count = 1
                ctx.open()
                self._context = ctx
                return
            except Exception:
                self._hw_failed = True
        self._context = self._av.CodecContext.create("h264", "r")
        # Never use FRAME-level threading (AUTO) on live single-packet decode:
        # it buffers frames and can stall on resets/gaps. SLICE keeps zero frame delay.
        self._context.thread_type = "SLICE"
        self._context.thread_count = self.thread_count

    def _probe_dimensions(self, idr_payload: bytes) -> tuple[int, int] | None:
        if self._av is None:
            return None
        import io
        try:
            with self._av.open(io.BytesIO(idr_payload), format="h264") as c:
                st = c.streams.video[0]
                if st.codec_context.width and st.codec_context.height:
                    return int(st.codec_context.width), int(st.codec_context.height)
        except Exception:
            pass
        return None

    def feed(self, packets: list[Packet], broken: bool) -> QImage | None:
        if self._av is None:
            return _text_image(["H.264 预览需要安装 PyAV", "录制不受影响"])
        if broken:
            self._reset()
        # If preview fell behind and a newer IDR keyframe is already queued, drop older
        # frames before the latest IDR so live preview always snaps back to newest.
        if len(packets) > 1:
            for idx in range(len(packets) - 1, 0, -1):
                if has_idr(packets[idx].payload):
                    self.skipped += idx
                    packets = packets[idx:]
                    self._waiting = False
                    break

        mode = self._effective_mode()
        if mode in ("rkmpp", "v4l2m2m"):
            valid_payloads: list[bytes] = []
            for packet in packets:
                if self._waiting:
                    if not has_idr(packet.payload):
                        self.skipped += 1
                        continue
                    self._waiting = False
                valid_payloads.append(packet.payload)
            if not valid_payloads:
                return None
            try:
                if self._sys_hw is None:
                    dims = self._probe_dimensions(valid_payloads[0])
                    if dims is None:
                        return None
                    from collector.media.hw_pipe import SysFfmpegH264PreviewDecoder
                    self._sys_hw = SysFfmpegH264PreviewDecoder(mode, dims[0], dims[1], max_width=MAX_WIDTH, pix_fmt="bgra")
                frame = self._sys_hw.feed_and_take(valid_payloads)
                if frame is None:
                    return None
                bgra_bytes, width, height = frame
                self.decoded += 1
                return QImage(bgra_bytes, width, height, width * 4, QImage.Format_RGB32).copy()
            except Exception:
                # Hardware preview failed; fall back seamlessly to PyAV CPU decode.
                self._hw_failed = True
                self._reset()
                mode = "software"

        if self._context is None:
            self._open_pyav_context(mode)
        newest = None
        for packet in packets:
            if self._waiting:
                if not has_idr(packet.payload):
                    self.skipped += 1
                    continue
                self._waiting = False
            try:
                for frame in self._context.decode(self._av.Packet(packet.payload)):
                    newest = frame
                    self.decoded += 1
            except Exception:
                newest = None
                if mode != "software":
                    self._hw_failed = True
                    mode = "software"
                self._reset()          # corrupt data: start over at the next keyframe
                self._open_pyav_context(mode)
        if newest is None:
            return None
        width = min(newest.width, MAX_WIDTH)
        height = max(2, round(newest.height * width / newest.width / 2) * 2)
        bgra = newest.reformat(width=width, height=height, format="bgra")
        plane = bgra.planes[0]
        return QImage(bytes(plane), width, height, plane.line_size, QImage.Format_RGB32).copy()


class SimDecoder:
    """Simulated devices carry no picture: show the packet numbers instead."""

    def feed(self, packets: list[Packet], broken: bool) -> QImage | None:
        packet = packets[-1]
        trigger = "—" if packet.trigger_id is None else str(packet.trigger_id)
        return _text_image([packet.stream, f"序号 {packet.seq}", f"触发编号 {trigger}"])


class NoPreview:
    def __init__(self, encoding: str):
        self.encoding = encoding

    def feed(self, packets: list[Packet], broken: bool) -> QImage | None:
        return _text_image([f"编码 {self.encoding}", "暂无预览", f"序号 {packets[-1].seq}"])


class FingertipDecoder:
    """Pressure heat map (five fingers, 8 rows x 4 columns each, fingertip row
    on top) for the frames stream; a pulse counter for the pulses stream."""

    LOW, HIGH = 600, 1400            # ADC counts mapped to the colour range

    def __init__(self):
        self.pressure: list[int] | None = None
        self.side: str | None = None
        self.pulse: dict | None = None
        self.pressure_frames = 0
        self.imu = None

    def feed(self, packets: list[Packet], broken: bool, *, baseline: list[float] | None = None) -> QImage | None:
        from collector.devices.fingertip import protocol as P
        for packet in packets:
            kind = packet.meta.get("kind")
            if kind == "pressure":
                frame = P.parse_frame(packet.payload)
                self.pressure = P.unpack_pressure(frame.payload, version=frame.version)
                self.side = P.side_from_version(frame.version)
                self.pressure_frames += 1
            elif kind == "sync_pulse":
                self.pulse = {"index": packet.trigger_id, **packet.meta}
            elif kind == "imu":
                from .device_preview import packet_values
                self.imu = packet_values([packet])
        if self.pulse is not None and self.pressure is None:
            index = self.pulse.get("index")
            return _text_image([packets[-1].stream, "同步脉冲",
                                f"本轮第 {index if index is not None else '?'} 个",
                                f"沿时间 {self.pulse.get('edge_us')} µs"])
        if self.pressure is None:
            if self.imu is not None:
                from .device_preview import render_values
                return render_values(self.imu)
            return None
        return self._heat_map(baseline=baseline)

    def _heat_map(self, *, baseline: list[float] | None = None) -> QImage:
        from .device_preview import _render_fingertip_heatmap
        subtracted = baseline is not None and len(baseline) == len(self.pressure)
        shown = [self.pressure[i] - baseline[i] for i in range(len(self.pressure))] if subtracted else self.pressure
        imu_valid = self.imu.get("imu_valid") if isinstance(self.imu, dict) else None
        quat = self.imu.get("quaternion") if isinstance(self.imu, dict) else None
        return _render_fingertip_heatmap(
            shown, self.side, baseline_subtracted=subtracted, imu_valid=imu_valid, quaternion=quat
        )


class GloveDecoder:
    """Raw pressure grid and IMU validity; conversion stays in the preview thread."""

    def feed(self, packets: list[Packet], broken: bool, *, baseline: list[float] | None = None) -> QImage | None:
        from collector.devices.glove import protocol as P
        frame = P.parse_frame(packets[-1].payload)
        if frame.kind == P.TYPE_PRESSURE:
            values, mask = P.unpack_pressure(frame.payload)
            side = P.side_from_version(frame.version)
            return self._pressure(values, mask, side=side, baseline=baseline)
        if frame.kind == P.TYPE_IMU:
            return self._imu(frame.payload)
        lines = [packets[-1].stream, P.KIND_NAMES.get(frame.kind, f"type_{frame.kind}"),
                 f"设备时间 {frame.timestamp_us} µs"]
        if frame.kind == P.TYPE_PING_ACK:
            ack = P.parse_ping_ack(frame.payload)
            if ack is not None:
                lines.append(f"ping #{ack.seq} · t2 {ack.t2_us} · t3 {ack.t3_us}")
        if frame.kind == P.TYPE_DIAGNOSTIC:
            event = P.parse_led_event(frame.payload)
            if event is not None:
                lines.extend([f"GLD1 事件 {event.event} · RGB {event.rgb:03b}",
                              f"切换范围 {event.before_us}–{event.after_us} µs"])
        return _text_image(lines)

    def _pressure(self, values: list[int], mask: int | None, *, side: str | None = None,
                  baseline: list[float] | None = None) -> QImage:
        subtracted = baseline is not None and len(baseline) == len(values)
        shown = [values[i] - baseline[i] for i in range(len(values))] if subtracted else values
        cell, margin, top = 20, 12, 46
        image = QImage(16 * cell + 2 * margin, 16 * cell + top + margin,
                       QImage.Format_RGB888)
        image.fill(QColor(PALETTE["bg_canvas"]))
        painter = QPainter(image)
        painter.setPen(QColor(PALETTE["text_primary"]))
        if subtracted:
            painter.drawText(margin, 17, f"压力(已减基线) · min {min(shown):+.1f} · max {max(shown):+.1f} ΔADC")
            scale = 1500.0
        else:
            painter.drawText(margin, 17, f"原始压力 0–4095 · min {min(shown)} · max {max(shown)}")
            scale = 4095.0
        text = "无量程掩码" if mask is None else f"量程掩码 0x{mask:04X}（未换算）"
        painter.setPen(QColor(PALETTE["text_secondary"]))
        painter.drawText(margin, 35, text)
        for row in range(16):
            for column in range(16):
                val = shown[column * 16 + (15 - row)] if side == "right" else shown[row * 16 + column]
                level = min(1.0, max(0.0, val / scale))
                colour = thermal_color(level)
                painter.fillRect(margin + column * cell, top + row * cell,
                                 cell - 1, cell - 1, colour)
        painter.end()
        return image

    def _imu(self, payload: bytes) -> QImage:
        import struct
        from collector.devices.glove import protocol as P
        mask = P.imu_valid_mask(payload)
        if mask is None:
            return _text_image([f"IMU 长度错误：{len(payload)} 字节"])
        image = QImage(640, 354, QImage.Format_RGB888)
        image.fill(QColor(PALETTE["bg_canvas"]))
        painter = QPainter(image)
        painter.setPen(QColor(PALETTE["text_primary"]))
        painter.drawText(12, 20, f"IMU 有效 {mask.bit_count()}/16 · w,x,y,z（Q14）")
        for channel in range(P.IMU_COUNT):
            x, y = 12 + (channel % 4) * 158, 42 + (channel // 4) * 78
            valid = bool(mask & (1 << channel))
            painter.setPen(QColor("#82C99E" if valid else "#E08787"))
            painter.drawText(x, y, f"IMU {channel + 1}: {'有效' if valid else '无效'}")
            w, qx, qy, qz = [v / 16384 for v in struct.unpack_from("<4h", payload, 2 + channel * 8)]
            painter.setPen(QColor(PALETTE["text_secondary"]))
            painter.drawText(x, y + 20, f"{w:+.3f}, {qx:+.3f}")
            painter.drawText(x, y + 39, f"{qy:+.3f}, {qz:+.3f}")
        painter.end()
        return image


def make_decoder(encoding: str, *, thread_count: int = 4, decode_mode: str = "auto"):
    if encoding == 'esp32_state':
        return ControllerDecoder()
    if encoding == "stouch_g_frame":
        return GloveDecoder()
    if encoding == "stouch_c_frame":
        return FingertipDecoder()
    if encoding == "h264":
        return H264Decoder(thread_count=thread_count, decode_mode=decode_mode)
    if encoding == "mjpeg":
        return MjpegDecoder(thread_count=thread_count)
    if encoding == "simraw":
        return SimDecoder()
    return NoPreview(encoding)


class ControllerDecoder:
    def __init__(self) -> None:
        # UMI state previews drive GripperBar directly via device_data; avoid
        # off-GUI-thread QPainter.drawText() calls that are unsafe in Qt6.
        self._sentinel = QImage(1, 1, QImage.Format_RGB888)
        self._sentinel.fill(QColor(PALETTE["bg_canvas"]))

    def feed(self, packets, broken):
        return self._sentinel
