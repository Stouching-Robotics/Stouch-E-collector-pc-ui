"""Device configuration, not old recordings, owns the preview tile list."""
import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from collector_ui.main_window import MainWindow
from collector.core.profile import Profile


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def choose(window, profile):
    window.profile_box.addItem("test selection", profile)
    window.profile_box.setCurrentIndex(window.profile_box.count() - 1)


def umi_profile(count):
    # Only instantiate stream specs; never prepare or open any of these paths.
    devices = [{"type": "ego_yctc", "name": "ego", "options": {"device": "/dev/fake_ego"}}]
    for index in range(1, count + 1):
        devices.append({"type": "umi", "name": f"umi{index}", "options": {
            "sync_mode": "hardware", "stereo_device": f"/dev/fake_stereo{index}",
            "rgb_device": f"/dev/fake_rgb{index}", "tactile_left": f"/dev/fake_left{index}",
            "tactile_right": f"/dev/fake_right{index}", "controller_port": f"/dev/fake_serial{index}"}})
    return Profile.from_dict({"devices": devices})


def old_recording(window, monkeypatch, root):
    snapshot = window.controller.snapshot()
    snapshot.update(episode=str(root / "previous_take"),
                    counts={stream: 100 for stream in window._stream_to_card})
    monkeypatch.setattr(window.controller, "snapshot", lambda: dict(snapshot))
    window._counts_episode = snapshot["episode"]
    window.refresh()
    assert all(tile.frames == 100 for tile in window.tiles.values())
    return snapshot


@pytest.mark.parametrize("saved_profile", [False, True])
def test_shrinking_devices_cannot_be_undone_by_old_counts(app, tmp_path, monkeypatch, saved_profile):
    from dataclasses import asdict
    window = MainWindow(profiles_dir=tmp_path / "missing", root=tmp_path)
    try:
        choose(window, umi_profile(2))
        # 3 logical devices (ego + umi1 + umi2) aggregate all 11 underlying streams.
        assert window.grid.count() == len(window.tiles) == 3
        assert len(window._stream_to_card) == 11
        snapshot = old_recording(window, monkeypatch, tmp_path)
        for count, expected_cards, expected_streams in [(1, 2, 6), (0, 1, 1), (2, 3, 11), (0, 1, 1)]:
            removed = list(window.tiles.values())
            profile = umi_profile(count)
            if saved_profile:
                path = tmp_path / f"devices_{count}.json"
                path.write_text(json.dumps(asdict(profile)))
                choose(window, str(path))
            else:
                choose(window, profile)
            # Exercise repeated timer refreshes with the old take still present.
            for _ in range(3):
                window.refresh()
                app.processEvents()
            assert window.grid.count() == len(window.tiles) == expected_cards
            assert len(window._stream_to_card) == expected_streams
            assert all(tile.frames == 0 for tile in window.tiles.values())
            assert all(tile._pixmap is None for tile in window.tiles.values())
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            assert all(not isValid(tile) for tile in removed)
            assert len(snapshot["counts"]) == 11  # Recording history was not deleted.
    finally:
        window.close()


def test_late_preview_does_not_add_an_unselected_device(app, tmp_path):
    window = MainWindow(profiles_dir=tmp_path, root=tmp_path)
    try:
        choose(window, umi_profile(2))
        generation = window.hub.generation
        choose(window, umi_profile(0))
        picture = QImage(64, 48, QImage.Format_RGB888)
        picture.fill(0)
        window._show_image("umi2/rgb", picture, {"generation": generation})
        window._show_image("umi2/rgb", picture, {"generation": window.hub.generation})
        window._show_image("ego/stereo", picture, {"generation": generation})
        assert list(window.tiles) == ["ego/stereo"]
        assert window.grid.count() == 1
        assert window.tiles["ego/stereo"]._pixmap is None
    finally:
        window.close()


@pytest.mark.parametrize("selection", [None, "missing.json", "invalid.json"])
def test_empty_or_unreadable_selection_clears_old_tiles(app, tmp_path, monkeypatch, selection):
    window = MainWindow(profiles_dir=tmp_path / "absent", root=tmp_path)
    try:
        choose(window, umi_profile(2))
        old_recording(window, monkeypatch, tmp_path)
        if selection is not None:
            if selection == "invalid.json":
                (tmp_path / selection).write_text("not valid JSON")
            selection = str(tmp_path / selection)
        choose(window, selection)
        window.refresh()
        app.processEvents()
        assert window.profile is None
        assert not window.start_button.isEnabled()
        assert not window.tiles and window.grid.count() == 0
    finally:
        window.close()


def test_recording_after_switch_updates_only_selected_tiles(app, tmp_path):
    def sim(modules):
        return Profile.from_dict({"storage": {"format": "raw"}, "devices": [
            {"type": "sim_source", "name": "ego", "options": {"hz": 100}},
            *[{"type": "sim_module", "name": name, "options": {"hz": 100}} for name in modules]],
            "settings": {"quiet_s": 0.05, "drain_s": 0.05, "flush_interval_s": 0.05}})

    def pump(predicate):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return True
            time.sleep(0.005)
        return False

    window = MainWindow(profiles_dir=tmp_path / "absent", root=tmp_path / "out")
    try:
        choose(window, sim(["first", "second"]))
        window.start_recording()
        assert pump(lambda: all(tile.frames > 5 for tile in window.tiles.values()))
        window.stop_recording()
        assert pump(lambda: window.controller.snapshot()["state"] == "idle")
        choose(window, sim(["replacement"]))
        assert set(window.tiles) == {"ego/stereo", "replacement/data"}
        assert all(tile.frames == 0 for tile in window.tiles.values())
        window.start_recording()
        assert pump(lambda: all(tile.frames > 5 and tile._pixmap is not None
                                for tile in window.tiles.values()))
        assert window.grid.count() == 2
        window.stop_recording()
        assert pump(lambda: window.controller.snapshot()["state"] == "idle")
        window.refresh()
        assert set(window.tiles) == {"ego/stereo", "replacement/data"}
    finally:
        window.close()


def test_umi_substreams_aggregate_into_one_workstation_card(app, tmp_path):
    window = MainWindow(profiles_dir=tmp_path / "absent", root=tmp_path)
    try:
        choose(window, umi_profile(1))
        assert len(window.device_cards) == 2  # ego + umi1
        umi_card = window.device_cards["umi1"]
        assert umi_card.gripper_bar is not None
        pic = QImage(64, 48, QImage.Format_RGB888)
        pic.fill(0x224466)
        gen = window.hub.generation
        window._show_image("umi1/rgb", pic, {"generation": gen, "seq": 10, "trigger_id": 12, "preview_hz": 15.0})
        window._show_image("umi1/tactile_left", pic, {"generation": gen, "seq": 10, "trigger_id": None, "preview_hz": 30.0})
        window._show_image("umi1/state", pic, {
            "generation": gen, "seq": 20, "trigger_id": None, "preview_hz": 30.0,
            "device_data": {"kind": "gripper", "percent": 63, "raw_state": 1},
        })
        assert umi_card._pixmap is not None
        assert umi_card.gripper_bar.percent == 63.0
        assert "开合 63%" in umi_card.info.text()
        assert umi_card._sub_canvases["umi1/rgb"]._corner_tag == "RGB"
    finally:
        window.close()


def test_recording_failure_does_not_jump_window_or_stage_geometry(app, tmp_path):
    window = MainWindow(profiles_dir=tmp_path / "absent", root=tmp_path)
    try:
        choose(window, umi_profile(1))
        window.show()
        app.processEvents()
        before_size = window.size()
        before_stage = window.stage.geometry()

        long_err = "CaptureError: " + "/dev/v4l/by-path/pci-0000:0d:00.0-usb-0:2.3.2.2:1.0-video-index0 " * 8
        window._append_log_line(f"[ERROR] {long_err}")
        window._show_result({"report": None, "error": long_err, "manifest": None, "last_action": "record"})
        app.processEvents()

        assert window.size() == before_size
        assert window.stage.geometry() == before_stage
        assert not window.log_view.isVisible()
        assert window.log_toggle_button.property("hasError") is True
    finally:
        window.close()


def test_single_umi_internal_stereo_merges_into_umi_card_without_ego_card(app, tmp_path):
    profile = Profile.from_dict({
        "devices": [
            {
                "type": "ego_yctc",
                "name": "ego",
                "options": {"device": "/dev/fake_umi_stereo", "umi_owner": "umi1"},
            },
            {
                "type": "umi",
                "name": "umi1",
                "options": {
                    "sync_mode": "software",
                    "rgb_device": "/dev/fake_rgb1",
                    "tactile_left": "/dev/fake_tl1",
                    "tactile_right": "/dev/fake_tr1",
                    "controller_port": "/dev/fake_esp1",
                },
            },
        ]
    })
    window = MainWindow(profiles_dir=tmp_path / "absent", root=tmp_path)
    try:
        choose(window, profile)
        assert list(window.device_cards) == ["umi1"]
        assert window.device_table.rowCount() == 1
        assert window.device_table.item(0, 1).text() == "UMI 夹爪"
        assert window.device_table.item(0, 2).text() == "同步源"
        umi_card = window.device_cards["umi1"]
        assert umi_card.primary_stream == "gripper1/stereo"
        assert set(umi_card._sub_canvases) == {
            "gripper1/stereo",
            "umi1/rgb",
            "umi1/tactile_left",
            "umi1/tactile_right",
        }
        assert umi_card._sub_canvases["gripper1/stereo"]._corner_tag == "内置双目"
        assert umi_card._sub_canvases["umi1/rgb"]._corner_tag == "RGB"

        pic = QImage(64, 48, QImage.Format_RGB888)
        pic.fill(0x336699)
        gen = window.hub.generation
        window._show_image("gripper1/stereo", pic, {"generation": gen, "seq": 15, "trigger_id": 15, "preview_hz": 30.0})
        assert umi_card._sub_canvases["gripper1/stereo"]._pixmap is not None
        umi_card.set_stream_counts({"gripper1/stereo": 42, "umi1/rgb": 41})
        assert umi_card.frames == 42
        assert "已录 42 帧" in umi_card.info.text()
    finally:
        window.close()
