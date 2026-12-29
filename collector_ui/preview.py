"""Independent decoders with a bounded, newest-image-only GUI mailbox.

A slow stream cannot hold up another stream, and a busy GUI cannot accumulate
a queue of obsolete images. None of this runs on the recording path.
"""
from __future__ import annotations

from collections import deque
import math
import threading
import time

from PySide6.QtCore import QThread, Qt, Signal, Slot
from PySide6.QtGui import QImage

from collector.core.bus import PreviewHub
from .decoders import FingertipDecoder, GloveDecoder, make_decoder
from .device_preview import apply_baseline, packet_values


class PreviewThread(QThread):
    image_ready = Signal(str, QImage, dict)
    preview_error = Signal(str, str)
    _available = Signal(str)

    def __init__(self, hub: PreviewHub, parent=None, *, interval_s: float = 0.02,
                 fps: float = 15, decode_threads: int = 4, decode_mode: str = "auto"):
        super().__init__(parent)
        self.hub, self.interval_s = hub, interval_s
        self._stop = threading.Event()
        self._mailbox_lock = threading.Lock()
        self._baseline_lock = threading.Lock()
        self._subtract_baseline = False
        self._baselines: dict[str, list[float]] = {}
        self._pending: dict[str, tuple[QImage, dict]] = {}
        self._displayed: dict[str, tuple[int, deque]] = {}
        self._decode_threads = 4
        self._decode_mode = "auto"
        self.set_fps(fps)
        self.set_decode_threads(decode_threads)
        self.set_decode_mode(decode_mode)
        # The QThread object lives in its creator's (GUI) thread. Queue only a
        # stream name to Qt, never an unbounded series of full-size images.
        self._available.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def set_baseline_subtraction(self, enabled: bool, baselines: dict[str, dict] | None = None) -> None:
        with self._baseline_lock:
            self._subtract_baseline = bool(enabled)
            if baselines is not None:
                parsed: dict[str, list[float]] = {}
                for name, item in baselines.items():
                    if isinstance(item, dict) and item.get("available") and isinstance(item.get("baseline"), list):
                        parsed[name] = [float(v) for v in item["baseline"]]
                    elif isinstance(item, list):
                        parsed[name] = [float(v) for v in item]
                self._baselines = parsed

    def _baseline_for(self, stream: str) -> list[float] | None:
        device_name = stream.split("/", 1)[0]
        with self._baseline_lock:
            if not self._subtract_baseline:
                return None
            return self._baselines.get(device_name)

    def set_fps(self, fps: float) -> None:
        if not math.isfinite(fps) or not 1 <= fps <= 60:
            raise ValueError("preview fps must be between 1 and 60")
        # Leave small scheduling headroom at 30+ fps so OS timer slack does not
        # artificially cap a 30.0 Hz camera down to 26-28 fps.
        self._frame_interval = (0.94 / fps) if fps >= 30 else (1.0 / fps)

    def set_decode_threads(self, threads: int) -> None:
        count = int(threads)
        if not 1 <= count <= 16:
            raise ValueError("decode threads must be between 1 and 16")
        self._decode_threads = count

    def set_decode_mode(self, mode: str) -> None:
        self._decode_mode = (mode or "auto").strip().lower()

    def stop(self) -> None:
        self._stop.set()
        self.wait(3000)
        with self._mailbox_lock:
            self._pending.clear()

    def _publish(self, stream: str, image: QImage, info: dict) -> None:
        if self._stop.is_set() or info["generation"] != self.hub.generation:
            return
        with self._mailbox_lock:
            notify = stream not in self._pending
            self._pending[stream] = (image, info)
        if notify:
            self._available.emit(stream)

    @Slot(str)
    def _deliver(self, stream: str) -> None:
        with self._mailbox_lock:
            item = self._pending.pop(stream, None)
        if item is not None and not self._stop.is_set():
            image, info = item
            if info["generation"] == self.hub.generation:
                generation, stamps = self._displayed.get(stream, (info["generation"], deque()))
                if generation != info["generation"]:
                    stamps = deque()
                now = time.monotonic()
                stamps.append(now)
                while stamps and now - stamps[0] > 2:
                    stamps.popleft()
                self._displayed[stream] = (info["generation"], stamps)
                span = stamps[-1] - stamps[0] if len(stamps) > 1 else 0.0
                info["preview_hz"] = ((len(stamps) - 1) / span if len(stamps) > 1 and span > 0 else 0.0)
                self.image_ready.emit(stream, image, info)

    def _decode_stream(self, stream: str, generation: int, encoding: str,
                       stop: threading.Event) -> None:
        # Decoder creation, use and disposal all belong to this one worker.
        decoder = None
        stamps = deque()
        last_error = None
        last_error_at = 0.0
        try:
            while not self._stop.is_set() and not stop.is_set():
                started = time.monotonic()
                try:
                    info = self.hub.snapshot().get(stream)
                    if (info is None or info["generation"] != generation
                            or info["encoding"] != encoding):
                        return
                    packets, broken = self.hub.fetch(stream, generation=generation)
                    if not packets:
                        stop.wait(min(self.interval_s, 0.005))
                        continue
                    threads = self._decode_threads
                    mode = self._decode_mode
                    if decoder is None:
                        try:
                            decoder = make_decoder(encoding, thread_count=threads, decode_mode=mode)
                        except TypeError:
                            decoder = make_decoder(encoding)
                    if hasattr(decoder, "set_thread_count"):
                        decoder.set_thread_count(threads)
                    if hasattr(decoder, "set_decode_mode"):
                        decoder.set_decode_mode(mode)
                    baseline = self._baseline_for(stream)
                    if isinstance(decoder, (FingertipDecoder, GloveDecoder)):
                        image = decoder.feed(packets, broken, baseline=baseline)
                    else:
                        image = decoder.feed(packets, broken)
                    if image is not None:
                        now = time.monotonic()
                        stamps.append(now)
                        while stamps and now - stamps[0] > 2:
                            stamps.popleft()
                        span = stamps[-1] - stamps[0] if len(stamps) > 1 else 0.0
                        rate = (len(stamps) - 1) / span if len(stamps) > 1 and span > 0 else 0.0
                        last = packets[-1]
                        try:
                            raw_device_data = packet_values(packets)
                            device_data = (apply_baseline(raw_device_data, baseline)
                                           if baseline is not None and raw_device_data.get("pressure") is not None
                                           else raw_device_data)
                        except Exception as exc:
                            raw_device_data = None
                            device_data = {'status': f'设备值无法解析：{exc}'}
                        self._publish(stream, image, {
                            "seq": last.seq, "trigger_id": last.trigger_id,
                            "count": info["count"], "generation": generation,
                            "decode_hz": rate, "decode_ms": (now - started) * 1000,
                            "device_data": device_data, "raw_device_data": raw_device_data})
                except Exception as exc:
                    # A failed decoder must not kill this stream permanently or affect others.
                    message = f"{type(exc).__name__}: {exc}"
                    now = time.monotonic()
                    if not self._stop.is_set() and (message != last_error or now - last_error_at >= 5):
                        self.preview_error.emit(stream, message)
                        last_error, last_error_at = message, now
                    if hasattr(decoder, "_close_ctx"):
                        decoder._close_ctx()
                    decoder = None
                    stop.wait(0.25)
                    continue
                # H.264 dependencies are still decoded in order on the next pass;
                # independent frames use newest-only slots. Recording keeps all.
                if image is None:
                    stop.wait(min(self.interval_s, 0.004))
                else:
                    stop.wait(max(0, self._frame_interval - (time.monotonic() - started)))
        finally:
            if hasattr(decoder, "_close_ctx"):
                decoder._close_ctx()

    def run(self) -> None:
        workers = {}
        retired = []
        try:
            while not self._stop.is_set():
                snapshot = self.hub.snapshot()
                for stream, (key, stop, thread) in list(workers.items()):
                    info = snapshot.get(stream)
                    if info is None or key != (info["generation"], info["encoding"]) or not thread.is_alive():
                        stop.set()
                        retired.append(thread)
                        del workers[stream]
                retired = [thread for thread in retired if thread.is_alive()]
                started_new = 0
                for stream, info in snapshot.items():
                    if stream in workers:
                        continue
                    if started_new > 0 and self._stop.wait(0.05):
                        break
                    stop = threading.Event()
                    key = (info["generation"], info["encoding"])
                    thread = threading.Thread(target=self._decode_stream,
                                              args=(stream, *key, stop),
                                              name=f"preview:{stream}", daemon=True)
                    workers[stream] = (key, stop, thread)
                    thread.start()
                    started_new += 1
                self._stop.wait(self.interval_s)
        finally:
            for _, stop, _ in workers.values():
                stop.set()
            # One shared deadline, not one timeout per camera.
            deadline = time.monotonic() + 1.5
            for thread in [*(entry[2] for entry in workers.values()), *retired]:
                thread.join(max(0, deadline - time.monotonic()))
