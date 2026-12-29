"""Preview isolation, bounded GUI delivery and new-take decoder lifetime."""
import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from collector_ui import preview
from collector_ui.main_window import MainWindow
from collector.core.bus import PreviewHub
from collector.core.packet import Packet


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def pump(app, predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    return False


def packet(stream="fast/image", seq=0, encoding="fast"):
    return Packet(stream, seq, seq, b"test", encoding)


def image():
    result = QImage(64, 48, QImage.Format_RGB888)
    result.fill(0)
    return result


def test_slow_stream_does_not_block_other_preview(app, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    class Decoder:
        def __init__(self, encoding):
            self.encoding = encoding

        def feed(self, packets, broken):
            if self.encoding == "slow":
                entered.set()
                release.wait(2)
            return image()

    monkeypatch.setattr(preview, "make_decoder", Decoder)
    hub = PreviewHub()
    worker = preview.PreviewThread(hub, fps=30)
    shown = []
    worker.image_ready.connect(lambda stream, img, info: shown.append(stream))
    hub.put(packet("slow/image", encoding="slow"))
    worker.start()
    try:
        assert entered.wait(1)
        for seq in range(12):
            hub.put(packet(seq=seq))
            pump(app, lambda: shown.count("fast/image") >= seq + 1, timeout=0.08)
        assert shown.count("fast/image") >= 6
        assert "slow/image" not in shown
    finally:
        release.set()
        worker.stop()
    assert not worker.isRunning()


def test_factory_failure_is_reported_without_stopping_other_streams(app, monkeypatch):
    class Decoder:
        def feed(self, packets, broken):
            return image()

    def factory(encoding):
        if encoding == "bad":
            raise RuntimeError("decoder failed")
        return Decoder()

    monkeypatch.setattr(preview, "make_decoder", factory)
    hub = PreviewHub()
    worker = preview.PreviewThread(hub)
    errors, shown = [], []
    worker.preview_error.connect(lambda stream, message: errors.append((stream, message)))
    worker.image_ready.connect(lambda stream, img, info: shown.append(stream))
    hub.put(packet("bad/image", encoding="bad"))
    hub.put(packet())
    worker.start()
    try:
        assert pump(app, lambda: errors and shown)
        assert shown == ["fast/image"]
        assert errors == [("bad/image", "RuntimeError: decoder failed")]
    finally:
        worker.stop()


def test_mailbox_coalesces_images_and_rejects_old_take(app):
    hub = PreviewHub()
    worker = preview.PreviewThread(hub)
    shown = []
    worker.image_ready.connect(lambda stream, img, info: shown.append(info["seq"]))
    for seq in range(100):
        worker._publish("fast/image", image(), {"seq": seq, "generation": hub.generation})
    assert len(worker._pending) == 1
    app.processEvents()
    assert shown == [99]
    worker._publish("fast/image", image(), {"seq": 100, "generation": hub.generation})
    hub.reset()
    app.processEvents()
    assert shown == [99]
    worker.stop()


def test_new_take_does_not_reuse_decoder_or_deliver_old_image(app, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    instances = []

    class Decoder:
        def __init__(self, encoding):
            self.index = len(instances)
            instances.append(self)

        def feed(self, packets, broken):
            if self.index == 0:
                entered.set()
                release.wait(2)
            return image()

    monkeypatch.setattr(preview, "make_decoder", Decoder)
    hub = PreviewHub()
    worker = preview.PreviewThread(hub)
    shown = []
    worker.image_ready.connect(lambda stream, img, info: shown.append(info))
    hub.put(packet(seq=99))
    worker.start()
    try:
        assert entered.wait(1)
        old_generation = hub.generation
        hub.reset()
        hub.put(packet(seq=0))
        assert hub.fetch("fast/image", generation=old_generation) == ([], False)
        assert pump(app, lambda: shown)
        release.set()
        assert len(instances) == 2
        assert all(info["generation"] == hub.generation and info["seq"] == 0 for info in shown)
    finally:
        release.set()
        worker.stop()
    app.processEvents()
    assert len(shown) == 1


def test_hub_reset_discards_both_queue_types():
    hub = PreviewHub(capacity=2)
    hub.put(packet())
    hub.put(packet("ego/stereo", encoding="h264"))
    generation = hub.generation
    hub.reset()
    assert hub.generation == generation + 1
    assert hub.snapshot() == {}
    assert hub.fetch("ego/stereo") == ([], False)
    assert hub.fetch("fast/image") == ([], False)
    assert hub.queued.capacity == 2


def test_ui_preview_fps_does_not_modify_profile(app, tmp_path):
    window = MainWindow(profiles_dir=tmp_path, root=tmp_path)
    try:
        assert window.preview_fps_box.currentData() == 15
        window.preview_fps_box.setCurrentIndex(0)
        assert window.preview_thread._frame_interval == 0.2
        window._show_image("stale/image", image(), {"generation": window.hub.generation - 1})
        assert "stale/image" not in window.tiles
        assert window.profile is None
    finally:
        window.close()


@pytest.mark.parametrize("fps", [0, -1, 61, float("nan"), float("inf")])
def test_invalid_preview_fps(app, fps):
    with pytest.raises(ValueError):
        preview.PreviewThread(PreviewHub(), fps=fps)
