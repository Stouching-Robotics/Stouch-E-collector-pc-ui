"""GUI and preview decoders, run headless (offscreen Qt). Skipped without PySide6."""
import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QBuffer, QIODevice           # noqa: E402
from PySide6.QtGui import QColor, QImage                # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from collector_ui import decoders                 # noqa: E402
from collector_ui.main_window import MainWindow   # noqa: E402
from collector.core.inspect import inspect_episode      # noqa: E402
from collector.core.packet import Packet                # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def pump(app, predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def packet(payload, encoding, seq=0, trigger=None):
    return Packet(stream="s/x", seq=seq, host_ns=seq, payload=payload, encoding=encoding,
                  trigger_id=trigger)


def test_has_idr():
    assert decoders.has_idr(b"\x00\x00\x00\x01\x67\x01\x00\x00\x01\x65\x88")
    assert not decoders.has_idr(b"\x00\x00\x00\x01\x41\x9a\x00")
    assert not decoders.has_idr(b"\x00\x00\x01")


def test_mjpeg_decoder(app):
    source = QImage(64, 48, QImage.Format_RGB888)
    source.fill(QColor("#cc3300"))
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    source.save(buffer, "JPEG")
    image = decoders.MjpegDecoder().feed([packet(bytes(buffer.data()), "mjpeg")], False)
    assert (image.width(), image.height()) == (64, 48)
    assert decoders.MjpegDecoder().feed([packet(b"not a jpeg", "mjpeg")], False) is None


def encode_h264(frames=12, gop=4, size=(320, 240)):
    av = pytest.importorskip("av")
    encoder = av.CodecContext.create("libx264", "w")
    encoder.width, encoder.height = size
    encoder.pix_fmt = "yuv420p"
    from fractions import Fraction
    encoder.time_base = Fraction(1, 30)
    encoder.options = {"g": str(gop), "bf": "0", "tune": "zerolatency", "preset": "ultrafast",
                       "x264-params": f"keyint={gop}:min-keyint={gop}:scenecut=0:repeat-headers=1"}
    units = []
    for number in range(frames):
        frame = av.VideoFrame(size[0], size[1], "yuv420p")
        for plane in frame.planes:
            plane.update(bytes([(number * 20) % 256]) * plane.buffer_size)
        frame.pts = number
        units += [bytes(p) for p in encoder.encode(frame)]
    units += [bytes(p) for p in encoder.encode(None)]
    return units


def test_h264_decoder_decodes_and_recovers_after_a_gap(app):
    units = encode_h264()
    assert len(units) == 12 and decoders.has_idr(units[0]) and not decoders.has_idr(units[1])
    decoder = decoders.H264Decoder()
    image = decoder.feed([packet(u, "h264", i) for i, u in enumerate(units[:6])], False)
    assert image is not None and (image.width(), image.height()) == (320, 240)
    # Packets were dropped: the decoder must skip to the next keyframe (index 8).
    before = decoder.decoded
    skipped_before = decoder.skipped
    image = decoder.feed([packet(u, "h264", i) for i, u in enumerate(units[6:], 6)], True)
    assert image is not None
    assert decoder.skipped - skipped_before == 2 and decoder.decoded - before >= 3


def test_h264_decoder_waits_for_first_keyframe(app):
    units = encode_h264()
    decoder = decoders.H264Decoder()
    assert decoder.feed([packet(units[1], "h264", 1)], False) is None
    assert decoder.skipped == 1


@pytest.fixture
def profile_file(tmp_path):
    path = tmp_path / "sim.json"
    path.write_text(json.dumps({
        "storage": {"format": "raw"},
        "devices": [{"type": "sim_source", "name": "ego", "options": {"hz": 100}},
                    {"type": "sim_module", "name": "left", "options": {"hz": 100}},
                    {"type": "sim_module", "name": "right", "options": {"hz": 100}}],
        "settings": {"quiet_s": 0.1, "drain_s": 0.1, "flush_interval_s": 0.05}}))
    return path


def test_window_records_previews_and_reports(app, tmp_path, profile_file):
    window = MainWindow(profiles_dir=tmp_path / "none", root=tmp_path / "out", profile=profile_file)
    try:
        assert window.device_table.rowCount() == 3
        assert sorted(window.tiles) == ["ego/stereo", "left/data", "right/data"]
        assert window.start_button.isEnabled() and not window.stop_button.isEnabled()
        window.start_button.click()
        assert pump(app, lambda: window.state_label.text() == "录制中")
        assert not window.start_button.isEnabled() and window.stop_button.isEnabled()
        assert pump(app, lambda: all(t.frames > 30 and t._pixmap is not None
                                     for t in window.tiles.values()))
        assert "触发编号" in window.tiles["ego/stereo"].info.text()
        window.stop_button.click()
        assert pump(app, lambda: window.state_label.text() == "空闲" and window.result_label.text())
        assert window.result_label.text().startswith("通过")
        episode = window.episode_label.text()
        assert inspect_episode(episode)["passed"]
        assert "[saved]" in window.log_view.toPlainText()
        # A second take makes a new episode.
        window.start_button.click()
        assert pump(app, lambda: window.state_label.text() == "录制中")
        window.stop_button.click()
        assert pump(app, lambda: window.state_label.text() == "空闲")
        assert window.episode_label.text() != episode
    finally:
        window.close()


def test_window_refuses_invalid_combination(app, tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"devices": [
        {"type": "sim_module", "name": "a"},
        {"type": "sim_module", "name": "b", "options": {"type_name": "other"}}]}))
    window = MainWindow(profiles_dir=tmp_path / "none", root=tmp_path / "out", profile=path)
    try:
        assert "不能录制" in window.problem.text()
        assert not window.start_button.isEnabled()
    finally:
        window.close()


def test_closing_while_recording_saves_the_take(app, tmp_path, profile_file, monkeypatch):
    from threading import Event
    from collector.core.recorder import EpisodeWriter

    release = Event()
    entered = Event()
    original = EpisodeWriter.finish

    def slow_finish(self, **kwargs):
        entered.set()
        assert release.wait(4)
        return original(self, **kwargs)

    monkeypatch.setattr(EpisodeWriter, "finish", slow_finish)
    answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(QMessageBox, "question", lambda *args: next(answers))
    window = MainWindow(profiles_dir=tmp_path / "none", root=tmp_path / "out", profile=profile_file)
    window.show()
    window.start_button.click()
    try:
        assert pump(app, lambda: window.state_label.text() == "录制中")
        assert not window.close()
        assert not window._close_pending and window.controller.snapshot()["state"] == "recording"
        assert not window.close()
        assert pump(app, entered.is_set) and window.isVisible() and window.timer.isActive()
        assert not window.close()  # No duplicate confirmation while storage drains.
    finally:
        release.set()
        window.controller.stop()
        assert pump(app, lambda: window.controller.wait(0))
        assert pump(app, lambda: not window.isVisible())
    snapshot = window.controller.snapshot()
    assert snapshot["state"] == "idle" and snapshot["manifest"]["status"] == "complete"
    assert inspect_episode(snapshot["episode"])["passed"]


def test_buffer_presets_roundtrip_and_custom_limits(app, tmp_path, profile_file, monkeypatch):
    config = json.loads(profile_file.read_text())
    config["settings"]["queue_bytes"] = 237 * 2**20
    profile_file.write_text(json.dumps(config))
    destination = tmp_path / "selected.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(destination), ""))
    window = MainWindow(profiles_dir=tmp_path / "none", profile=profile_file)
    try:
        assert window.buffer_preset_box.currentData() is None
        assert window._profile_with_buffer_preset(window.profile).settings.queue_bytes == 237 * 2**20
        window.buffer_preset_box.setCurrentIndex(2)
        window.save_current_profile()
    finally:
        window.close()
    window = MainWindow(profiles_dir=tmp_path / "none", profile=destination)
    try:
        assert window.buffer_preset_box.currentIndex() == 2
        assert window.hub.queued.capacity == 180
        assert window.profile.settings.queue_bytes == 512 * 2**20
        assert window.profile.storage["queue_bytes"] == 1024 * 2**20
        assert window.profile.settings.queue_capacity == 16384
        assert window.profile.storage["queue_capacity"] == 32768
    finally:
        window.close()


@pytest.mark.parametrize("range_mask", [None, 0x8001])
def test_glove_pressure_preview_uses_raw_grid(app, range_mask):
    from collector.devices.glove import protocol as P
    values = [0, 4095] + [2048] * 254
    raw = P.make_frame(P.TYPE_PRESSURE, 7, 1234, P.pack_pressure(values, range_mask), (2, 0, 61))
    decoder = decoders.make_decoder("stouch_g_frame")
    assert isinstance(decoder, decoders.GloveDecoder)
    image = decoder.feed([packet(raw, "stouch_g_frame")], False)
    assert (image.width(), image.height()) == (344, 378)
    assert image.pixelColor(15, 50) != image.pixelColor(35, 50)
    assert values == P.unpack_pressure(P.parse_frame(raw).payload)[0]


def test_glove_imu_and_ping_previews(app):
    from collector.devices.glove import protocol as P
    body = b"\xfe\xff" + b"\x00\x40\x00\x00\x00\x00\x00\x00" * 16
    raw = P.make_frame(P.TYPE_IMU, 8, 1240, body, (1, 2, 212))
    decoder = decoders.GloveDecoder()
    image = decoder.feed([packet(raw, "stouch_g_frame")], False)
    assert (image.width(), image.height()) == (640, 354)
    raw = P.make_frame(P.TYPE_PING_ACK, 9, 1241, P.ping_ack_payload(3, 123000, 1240, 1241))
    assert not decoder.feed([packet(raw, "stouch_g_frame")], False).isNull()


def test_window_previews_ego_and_two_gloves(app, tmp_path):
    from pathlib import Path
    repo = Path(__file__).resolve().parents[1]
    sim_profile = next(
        (p for p in (
            repo / "sdk" / "profiles" / "sim_ego_gloves.json",
            repo.parent / "sdk" / "profiles" / "sim_ego_gloves.json",
        ) if p.is_file()),
        repo / "sdk" / "profiles" / "sim_ego_gloves.json",
    )
    window = MainWindow(profiles_dir=tmp_path / "none", root=tmp_path / "out",
                        profile=str(sim_profile))
    try:
        window.show()
        # 3 logical devices (ego, left glove, right glove) aggregate 7 underlying streams.
        assert len(window.tiles) == 3
        assert len(window._stream_to_card) == 7
        assert window.stage.mode == "spotlight"
        assert window.stage.focused_device == "ego"
        window.start_button.click()
        assert pump(app, lambda: window.state_label.text() == "录制中")
        assert pump(app, lambda: all(
            tile._pixmap is not None and all(tile._stream_counts.get(s, 0) >= 3 for s in tile.streams)
            for tile in window.tiles.values()
        ))
        app.processEvents()
        for tile in window.tiles.values():
            assert tile.image.geometry().bottom() <= tile.footer.geometry().top()
        # Switching between Spotlight, Solo, and Balanced Grid preserves all active viewports.
        window.stage.set_focus("left")
        assert window.stage.focused_device == "left"
        window.stage.toggle_solo("left")
        assert window.stage.exit_solo_button.isVisible()
        window.stage.clear_solo()
        assert not window.stage.exit_solo_button.isVisible()
        window.stage.set_mode("grid")
        assert window.stage.mode == "grid"
        window.stop_button.click()
        assert pump(app, lambda: window.state_label.text() == "空闲" and window.result_label.text())
        assert inspect_episode(window.episode_label.text())["passed"]
    finally:
        window.close()


def test_failed_save_stays_visible_during_shutdown(app, tmp_path, profile_file, monkeypatch):
    from collector.core.recorder import EpisodeWriter

    def fail(*args, **kwargs):
        raise OSError(5, "test disk error")

    monkeypatch.setattr(EpisodeWriter, "finish", fail)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    window = MainWindow(profiles_dir=tmp_path / "none", root=tmp_path / "out", profile=profile_file)
    window.show()
    try:
        window.start_button.click()
        assert pump(app, lambda: window.state_label.text() == "录制中")
        assert not window.close()
        assert pump(app, lambda: not window._close_pending and window.controller.wait(0))
        assert window.isVisible() and "test disk error" in window.result_label.text()
    finally:
        window.close()
