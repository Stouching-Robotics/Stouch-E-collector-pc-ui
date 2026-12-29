"""Real MP4 decode/seek and read-only browser, without any capture devices."""
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
av = pytest.importorskip("av")
from PySide6.QtWidgets import QApplication

from collector_ui import main_window
from collector_ui.main_window import MainWindow
from collector_ui.playback import PlaybackDialog, VideoReader, clips_in, recordings_in
from collector_ui.playback_alignment import hardware_frames


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def pump(app, predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    return False


def video(path, name="ego/stereo", stamp=10_000_000_000, frames=24,
          irregular=False, fragmented=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    options = {"movflags": "frag_keyframe+empty_moov+default_base_moof"} if fragmented else {}
    with av.open(str(path), "w", options=options) as container:
        stream = container.add_stream("libx264", rate=12)
        codec = stream.codec_context
        codec.width, codec.height, codec.pix_fmt = 96, 64, "yuv420p"
        codec.thread_count = 1
        codec.options = {"preset": "ultrafast", "tune": "zerolatency", "g": "6", "bf": "0"}
        for index in range(frames):
            frame = av.VideoFrame(96, 64, "yuv420p")
            frame.planes[0].update(bytes([30 + (index % 28) * 8]) * frame.planes[0].buffer_size)
            for plane in frame.planes[1:]:
                plane.update(bytes([128]) * plane.buffer_size)
            frame.pts = index * 2 + index // 3 if irregular else index
            frame.time_base = Fraction(1, 12)
            for packet in stream.encode(frame):
                if fragmented:
                    original = packet
                    packet = av.Packet(bytes(original))
                    packet.stream, packet.pts, packet.dts = stream, original.pts, original.dts
                    packet.time_base = original.time_base
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    (path.parent / "meta.json").write_text(json.dumps({
        "video": {"source_stream": name, "frames": frames},
        "timing": {"first_host_monotonic_ns": stamp}}))
    return path


def take(root, channels=1):
    video(root / "ego/yctc/stereo.mp4")
    if channels > 1:
        video(root / "gripper1/rgb/gripper1_decxin.mp4", "umi1/rgb")
    return root


def hashes(root):
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


def test_browser_accepts_parent_single_take_and_both_output(tmp_path):
    first = take(tmp_path / "episode_001")
    second = take(tmp_path / "episode_002/reference", channels=2).parent
    (tmp_path / "raw_only/streams/ego/stereo").mkdir(parents=True)
    assert recordings_in(tmp_path) == [second, first]
    assert recordings_in(first) == [first]
    assert len(clips_in(second)) == 2
    assert {clip.name for clip in clips_in(second)} == {"ego/stereo", "umi1/rgb"}
    assert recordings_in(tmp_path / "raw_only") == []
    with pytest.raises(ValueError, match="不存在"):
        recordings_in(tmp_path / "absent")


def test_gripper_reference_clip_uses_folder_label_and_preserves_sync_stream(tmp_path):
    from collector_ui.device_replay import device_sources_in

    stereo = tmp_path / 'gripper1/yctc'
    stereo.mkdir(parents=True)
    (stereo / 'gripper1_stereo.mp4').touch()
    (stereo.parent / 'grip.jsonl').touch()
    (stereo / 'meta.json').write_text(json.dumps({
        'video': {'source_stream': 'ego/stereo', 'frames': 5},
        'capture': {
            'devices': [{'name': 'umi1'}, {'name': 'ego', 'umi_owner': 'umi1'}],
            'reference': {'device_directories': {'umi1': 'gripper1', 'ego': 'gripper1'}},
        },
    }))

    clip, = clips_in(tmp_path)
    assert clip.name == 'ego/stereo'
    assert clip.display_name == 'gripper1/yctc'
    assert clip.is_source is True
    assert clip.capture['reference']['device_directories']['umi1'] == 'gripper1'
    gripper, = device_sources_in(tmp_path)
    assert gripper.name == 'umi1/state'


def test_gripper1_stereo_source_stream_is_detected_as_reference_source(tmp_path):
    stereo = tmp_path / 'gripper1/yctc'
    rgb = tmp_path / 'gripper1/rgb'
    stereo.mkdir(parents=True)
    rgb.mkdir(parents=True)
    (stereo / 'gripper1_stereo.mp4').touch()
    (rgb / 'rgb.mp4').touch()
    capture = {
        'devices': [{'name': 'umi2'}, {'name': 'ego', 'umi_owner': 'umi2'}],
        'streams': {
            'gripper1/stereo': {'pairing': 'source'},
            'umi2/rgb': {'pairing': 'hw'},
        },
        'reference': {'device_directories': {'umi2': 'gripper1', 'ego': 'gripper1'}},
    }
    (stereo / 'meta.json').write_text(json.dumps({
        'video': {'source_stream': 'gripper1/stereo', 'frames': 8},
        'capture': capture,
    }))
    (rgb / 'meta.json').write_text(json.dumps({
        'video': {'source_stream': 'umi2/rgb', 'frames': 8},
    }))

    clips = {clip.name: clip for clip in clips_in(tmp_path)}
    assert clips['gripper1/stereo'].is_source is True
    assert clips['gripper1/stereo'].display_name == 'gripper1/stereo'
    assert clips['umi2/rgb'].is_source is False


@pytest.mark.parametrize("fragmented", [False, True])
@pytest.mark.parametrize("irregular", [False, True])
def test_video_reader_decodes_exact_indices_both_directions_without_writing(tmp_path, fragmented, irregular):
    path = video(tmp_path / "ego/yctc/stereo.mp4", fragmented=fragmented, irregular=irregular)
    before = hashes(tmp_path)
    reader = VideoReader(clips_in(tmp_path)[0])
    try:
        assert reader.frames == 24
        for target in [0, 13, 2, 23, 0]:
            frame, actual = reader.at_index(target)
            expected = (target * 2 + target // 3 if irregular else target) / 12
            assert actual == pytest.approx(expected, abs=1e-5)
            assert frame.width == 96 and frame.height == 64
        assert reader.at_index(24) is None
        assert reader.at_index(-1) is None
        assert reader.container.name == str(path)
    finally:
        reader.close()
    assert hashes(tmp_path) == before


def test_dialog_can_play_pause_seek_and_switch_to_fewer_videos(app, tmp_path):
    take(tmp_path / "episode_001")
    take(tmp_path / "episode_002", channels=2)
    before = hashes(tmp_path)
    dialog = PlaybackDialog(tmp_path)
    dialog.show()
    try:
        assert dialog.takes.count() == 2
        assert pump(app, lambda: len(dialog.tiles) == 2 and all(t.pixmap is not None for t in dialog.tiles.values()))
        assert dialog.frame_count == 24
        dialog.slider.setValue(12)
        assert pump(app, lambda: all(t.info.text().startswith("第 13 帧") for t in dialog.tiles.values()))
        dialog.play_button.click()
        assert dialog.playing
        assert pump(app, lambda: dialog.position > 14)
        dialog.play_button.click()
        assert not dialog.playing
        dialog.slider.setValue(3)
        assert pump(app, lambda: all(t.info.text().startswith("第 4 帧") for t in dialog.tiles.values()))
        dialog.takes.setCurrentRow(1)
        assert pump(app, lambda: len(dialog.tiles) == 1 and all(t.pixmap is not None for t in dialog.tiles.values()))
        assert dialog.grid.count() == 1 and dialog.position == 0
        dialog.slider.setValue(dialog.slider.maximum())
        dialog.play_button.click()
        assert dialog.position < dialog.frame_count - 1 and dialog.playing
    finally:
        workers = list(dialog.workers.values())
        dialog.close()
        assert all(not worker.isRunning() for worker in workers)
    assert hashes(tmp_path) == before


def test_rapid_seeks_only_deliver_the_latest_epoch(app, tmp_path):
    take(tmp_path)
    dialog = PlaybackDialog(tmp_path)
    try:
        assert pump(app, lambda: dialog.frame_count > 0)
        for target in [18, 1, 22, 3, 12]:
            dialog.slider.setValue(target)
        assert pump(app, lambda: all(t.info.text().startswith("第 13 帧") for t in dialog.tiles.values()))
        assert dialog.position == 12
    finally:
        dialog.close()


def test_one_bad_file_does_not_prevent_other_videos_from_playing(app, tmp_path):
    take(tmp_path)
    broken = tmp_path / "gripper1/rgb/broken.mp4"
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"broken video")
    dialog = PlaybackDialog(tmp_path)
    try:
        assert pump(app, lambda: any(t.pixmap is not None for t in dialog.tiles.values()) and bool(dialog.problem.text()))
        assert dialog.tiles[str(broken)].image.text() == "无法读取视频"
        assert dialog.play_button.isEnabled()
    finally:
        dialog.close()


def test_streams_align_by_saved_frame_not_timestamp_and_short_streams_end(app, tmp_path):
    video(tmp_path / "ego/yctc/stereo.mp4")
    video(tmp_path / "gripper1/rgb/rgb.mp4", "umi1/rgb", stamp=999_000_000_000,
          frames=10, irregular=True)
    dialog = PlaybackDialog(tmp_path)
    try:
        assert pump(app, lambda: len(dialog.tiles) == 2 and all(t.pixmap is not None for t in dialog.tiles.values()))
        dialog.slider.setValue(3)
        assert pump(app, lambda: all(t.info.text().startswith("第 4 帧") for t in dialog.tiles.values()))
        stamps = [tile.info.text() for tile in dialog.tiles.values()]
        assert any("0.25 秒" in text for text in stamps)
        assert any("0.58 秒" in text for text in stamps)
        dialog.slider.setValue(12)
        assert pump(app, lambda: dialog.position == 12 and any(t.info.text().startswith("第 13 帧") for t in dialog.tiles.values()))
        short = next(tile for tile in dialog.tiles.values() if tile.title.text() == "umi1/rgb")
        assert short.image.text() == "已结束" and short.pixmap is None
        dialog.slider.setValue(1)
        assert pump(app, lambda: all(t.info.text().startswith("第 2 帧") for t in dialog.tiles.values()))
    finally:
        dialog.close()


def test_empty_folder_has_a_clear_message_and_no_play_button(app, tmp_path):
    dialog = PlaybackDialog(tmp_path)
    try:
        assert "没有可回放" in dialog.problem.text()
        assert not dialog.play_button.isEnabled()
        assert not dialog.tiles
    finally:
        dialog.close()


def test_main_window_separates_config_and_recording_browser(app, tmp_path, monkeypatch):
    opened = []

    class Dialog:
        def __init__(self, directory, parent):
            opened.append(directory)
        def exec(self):
            opened.append("exec")
        def deleteLater(self):
            pass

    monkeypatch.setattr(main_window, "PlaybackDialog", Dialog)
    monkeypatch.setattr(main_window.QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    window = MainWindow(profiles_dir=tmp_path, root=tmp_path)
    try:
        assert window.browse_button.text() == "加载配置…"
        assert window.playback_button.text() == "浏览录制…"
        window.playback_button.click()
        assert opened == [str(tmp_path), "exec"]
        snapshot = window.controller.snapshot()
        snapshot["state"] = "recording"
        monkeypatch.setattr(window.controller, "snapshot", lambda: snapshot)
        window.refresh()
        assert not window.playback_button.isEnabled()
        window.browse_recordings()
        assert opened == [str(tmp_path), "exec"]
    finally:
        window.close()


def trigger_csv(path, triggers):
    import csv
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["frame_index", "left_trigger_index", "right_trigger_index",
                         "left_valid_flags", "right_valid_flags"])
        for index, trigger in enumerate(triggers):
            writer.writerow([index, trigger, trigger, 31, 31])


def test_hardware_playback_uses_trigger_identity_and_leaves_missing_frames_blank(app, tmp_path):
    video(tmp_path / "ego/yctc/stereo.mp4")
    trigger_csv(tmp_path / "ego/yctc/frames.csv", range(1, 25))
    video(tmp_path / "gripper1/rgb/rgb.mp4", "umi1/rgb", frames=12)
    path = tmp_path / "gripper1/rgb/frames.jsonl"
    path.write_text("".join(json.dumps({"frame_index": i, "source_trigger_id": p}) + "\n"
                            for i, p in enumerate([2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14])))
    video(tmp_path / "gripper1/tactile_left/left.mp4", "umi1/tactile_left", frames=8)
    before = hashes(tmp_path)
    dialog = PlaybackDialog(tmp_path)
    try:
        def done(trigger):
            return dialog._inflight is None and dialog.alignment.currentData() == "trigger" and dialog.trigger_start + dialog.position == trigger
        assert pump(app, lambda: done(2))
        assert dialog.frame_count == 13  # Common extent P2..P14, not file indices.
        ego = next(t for t in dialog.tiles.values() if t.title.text() == "ego/stereo")
        rgb = next(t for t in dialog.tiles.values() if t.title.text() == "umi1/rgb")
        tactile = next(t for t in dialog.tiles.values() if t.title.text() == "umi1/tactile_left")
        assert ego.info.text().startswith("P2 · 文件第 2 帧")
        assert rgb.info.text().startswith("P2 · 文件第 1 帧")
        assert tactile.image.text() == "无有效同步信息"
        dialog.slider.setValue(2)  # P4 is absent in RGB, not replaced with P5.
        assert pump(app, lambda: done(4))
        assert rgb.image.text() == "缺少此触发帧" and rgb.pixmap is None
        assert ego.info.text().startswith("P4 · 文件第 4 帧")
        dialog.slider.setValue(3)
        assert pump(app, lambda: done(5))
        assert ego.info.text().startswith("P5 · 文件第 5 帧")
        assert rgb.info.text().startswith("P5 · 文件第 3 帧")
        dialog.alignment.setCurrentIndex(0)
        assert pump(app, lambda: dialog._inflight is None and all(t.info.text().startswith("第 1 帧") for t in dialog.tiles.values()))
        dialog.alignment.setCurrentIndex(1)
        assert pump(app, lambda: done(2))
    finally:
        dialog.close()
    assert hashes(tmp_path) == before



@pytest.mark.parametrize("metadata", [False, True])
def test_independent_stereo_uses_time_rows_despite_identical_local_counters(app, tmp_path, monkeypatch, metadata):
    from collector_ui import playback

    # Both cameras start counting at P1. Camera 2 starts 50 frames later.
    source = video(tmp_path / "gripper1/yctc/gripper1_stereo.mp4", "gripper1/stereo", frames=62)
    second = video(tmp_path / "gripper2/yctc/gripper2_stereo.mp4", "umi2/stereo", frames=12)
    trigger_csv(source.parent / "frames.csv", range(1, 63))
    trigger_csv(second.parent / "frames.csv", range(1, 13))
    if metadata:
        meta = source.parent / "meta.json"
        info = json.loads(meta.read_text())
        info["capture"] = {
            "streams": {"gripper1/stereo": {"pairing": "source"},
                        "umi2/stereo": {"pairing": "none", "device": "umi2"}},
            "device_reports": {"umi2": {"prepare": {"sync_mode": "software"}}},
        }
        meta.write_text(json.dumps(info))
    rows = [{"trigger_id": p, "camera_index": p-1, "sync_ns": 1_000_000_000 + p * 33_333_333,
             "samples": {"umi2/stereo": {"index": p-51, "delta_ns": -2_500_000}
                         if p >= 51 and p != 55 else None}} for p in range(1, 63)]
    (source.parent / "sync_rows.json").write_text(json.dumps({
        "format": "collector-reference-sync/1", "index_space": "reference", "frames": rows}))
    calls = []

    def track_hardware(clip, *args):
        calls.append(clip.name)
        return hardware_frames(clip, *args)

    monkeypatch.setattr(playback, "hardware_frames", track_hardware)
    before = hashes(tmp_path)
    dialog = PlaybackDialog(tmp_path, calibration_ms={"umi2/stereo": 0, "gripper1/stereo": 112})
    try:
        def done(position):
            return not dialog._opening and dialog._inflight is None and dialog.position == position
        assert pump(app, lambda: done(0))
        assert calls == ["gripper1/stereo"]
        assert dialog.alignment.currentData() == "trigger" and dialog.frame_count == 62
        assert set(dialog._hardware_maps) == {str(source)}
        assert dialog._software_maps[str(second)][51] == 0
        assert dialog._software_deltas[str(second)][51] == -2.5
        tile = dialog.tiles[str(second)]
        assert tile.pixmap is None and dialog._video_index(str(second), 0) is None
        for position, expected in ((50, 0), (54, None), (55, 5), (61, 11), (49, None)):
            dialog.slider.setValue(position)
            assert pump(app, lambda: done(position))
            assert dialog._video_index(str(second), position) == expected
            if expected is None:
                assert tile.pixmap is None and tile.image.text() == "无有效软件匹配帧"
            else:
                assert tile.pixmap is not None and f"文件第 {expected+1} 帧" in tile.info.text()
    finally:
        dialog.close()
    assert before == hashes(tmp_path)


@pytest.mark.parametrize("table", [None, "bad json", '{"frames":[{"trigger_id":1,"samples":{"umi2/stereo":null}}]}'])
def test_missing_or_unusable_time_rows_never_fall_back_to_free_running_sei(tmp_path, table):
    from collector_ui.playback import Clip
    from collector_ui.playback_alignment import stereo_time_alignment

    source = Clip(tmp_path / "source.mp4", "gripper1/stereo")
    second = Clip(tmp_path / "stereo.mp4", "umi2/stereo", 3,
                  {"devices": [{"name": "umi2", "sync": "none", "streams": ["umi2/stereo"]}]})
    trigger_csv(tmp_path / "frames.csv", range(1, 4))
    if table is not None:
        (tmp_path / "sync_rows.json").write_text(table)
    assert hardware_frames(second, 3)[0] is None
    assert stereo_time_alignment(second, source, 3)[0] == {}


def test_wired_stereo_preserves_trigger_alignment_and_legacy_gaps(tmp_path):
    from collector_ui.playback import Clip
    from collector_ui.playback_alignment import stereo_time_alignment

    source = Clip(tmp_path / "source.mp4", "ego/stereo")
    second = Clip(tmp_path / "stereo.mp4", "umi2/stereo", 3,
                  {"streams": {"umi2/stereo": {"pairing": "trigger_id"}}})
    trigger_csv(tmp_path / "frames.csv", [4, 5, 7])
    assert stereo_time_alignment(second, source, 3) is None
    (tmp_path / "sync_rows.json").write_text(json.dumps({
        "synchronization": {"pairing_methods": {"umi2/stereo": "trigger_id"}},
        "frames": [{"trigger_id": 4, "samples": {"umi2/stereo": {"index": 0}}}]}))
    assert stereo_time_alignment(second, source, 3) is None
    assert hardware_frames(second, 3)[0] == {4: 0, 5: 1, 7: 2}


def test_legacy_wrist_uses_recorded_startup_and_driver_periods(tmp_path):
    from collector_ui.playback import Clip
    path = tmp_path / "wrist/rgb.mp4"
    path.parent.mkdir(parents=True)
    capture = {"devices": [{"name": "wrist1", "type": "decxin", "sync": "hw", "streams": ["wrist1/image"]}],
               "streams": {"wrist1/image": {"nominal_hz": 30}},
               "device_reports": {"wrist1": {"startup": {"first_buffer": {"seq": 40, "driver_ts_ns": 1_000_000_000}}}},
               "device_checks": {"wrist1": {"first_rgb_trigger": 10}}}
    rows = [{"frame_index": i, "sequence": 40 + i,
             "sensor_timestamp_ns": 1_000_000_000 + round(periods * 1e9 / 30)}
            for i, periods in enumerate([0, 1, 3, 4])]
    (path.parent / "frames.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    mapping, reason = hardware_frames(Clip(path, "wrist1/image", 4, capture), 4)
    assert mapping == {10: 0, 11: 1, 13: 2, 14: 3}
    assert "SDK" in reason
    # Without an actual shared-hardware declaration, never guess a P2 offset.
    assert hardware_frames(Clip(path, "wrist1/image", 4), 4)[0] is None


def test_invalid_and_duplicate_stereo_trigger_ids_are_not_guessed(tmp_path):
    from collector_ui.playback import Clip
    path = tmp_path / "stereo.mp4"
    trigger_csv(tmp_path / "frames.csv", [5, 6, 6, 8])
    mapping, reason = hardware_frames(Clip(path, "ego/stereo"), 4)
    assert mapping == {5: 0, 8: 3} and "重复" in reason
    (tmp_path / "frames.csv").write_text(
        "frame_index,left_trigger_index,right_trigger_index,left_valid_flags,right_valid_flags\n"
        "0,5,6,31,31\n1,7,7,0,31\n2,8,8,31,31\n")
    assert hardware_frames(Clip(path, "ego/stereo"), 4)[0] == {8: 2}


def test_non_overlapping_hardware_ranges_are_not_silently_index_aligned(app, tmp_path):
    take(tmp_path, channels=2)
    trigger_csv(tmp_path / "ego/yctc/frames.csv", range(1, 25))
    (tmp_path / "gripper1/rgb/frames.jsonl").write_text(
        "".join(json.dumps({"frame_index": i, "source_trigger_id": i + 100}) + "\n" for i in range(24)))
    dialog = PlaybackDialog(tmp_path)
    try:
        assert pump(app, lambda: not dialog._opening)
        assert dialog.alignment.currentData() == "trigger"
        assert dialog.frame_count == 0 and not dialog.play_button.isEnabled()
        assert "没有可用的共同硬件触发范围" in dialog.note.text()
    finally:
        dialog.close()


def timed_source(path, count=24, period_ns=40_000_000, calibrated=False):
    import csv
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["frame_index", "left_trigger_index", "right_trigger_index",
                         "left_valid_flags", "right_valid_flags", "capture_mono_us",
                         "left_exp_start_pts_us", "left_exp_time_us", "sync_ns"])
        for index in range(count):
            writer.writerow([index, index + 1, index + 1, 31, 31,
                             (1_000_000_000 + index * period_ns + (12_000_000 if index % 2 else 0)) // 1000,
                             1_000_000 + index * period_ns // 1000, 1000,
                             900_000_000 + index * period_ns if calibrated else ""])


def software_rows(path, count=12, period_ns=60_000_000, calibrated=False):
    path.write_text("".join(json.dumps({"frame_index": i,
        "received_monotonic_ns": 999_000_000_000 if calibrated else 1_000_000_000 + i * period_ns,
        "sync_ns": 900_000_000 + i * period_ns if calibrated else None}) + "\n" for i in range(count)))


def test_software_alignment_defaults_to_0ms_and_accepts_per_stream_calibration(tmp_path):
    from collector_ui.playback import Clip
    from collector_ui.playback_alignment import software_frames
    source = Clip(tmp_path / "source.mp4", "ego/stereo")
    soft_path = tmp_path / "tactile/left.mp4"
    soft_path.parent.mkdir()
    soft = Clip(soft_path, "umi1/tactile_left")
    timed_source(tmp_path / "frames.csv", count=4, period_ns=100_000_000)
    software_rows(soft_path.parent / "frames.jsonl", count=10, period_ns=50_000_000)
    mapping, deltas, note = software_frames(soft, source, 10, fps=20)
    assert mapping == {1: 0, 2: 2, 3: 4, 4: 6}  # Not perturbed by receipt jitter in later Ego rows.
    assert set(deltas.values()) == {0}
    assert "0 ms" in note
    mapping, _, _ = software_frames(soft, source, 10, {soft.name: 100}, fps=20)
    assert mapping == {1: 2, 2: 4, 3: 6, 4: 8}
    mapping, _, _ = software_frames(soft, source, 10, {soft.name: 100, source.name: 100}, fps=20)
    assert mapping == {1: 0, 2: 2, 3: 4, 4: 6}


def test_window_alignment_delay_applies_only_to_source_not_software_streams(tmp_path):
    from collector_ui.playback import Clip
    from collector_ui.playback_alignment import software_frames
    capture = {
        "reference": {
            "window": {
                "enabled": True,
                "source_delay_ms": 100.0,
                "alignment_delay_ms": 100.0,
                "alignment_delays_ms": {},
                "streams": {
                    "gripper1/rgb": {"alignment": "software_time", "alignment_delay_ms": 0.0},
                },
            }
        }
    }
    source = Clip(tmp_path / "source.mp4", "ego/stereo", capture=capture)
    soft_path = tmp_path / "rgb/video.mp4"
    soft_path.parent.mkdir()
    soft = Clip(soft_path, "gripper1/rgb", capture=capture)
    # Source arrives 100 ms later than RGB (period 50 ms -> RGB frame 0 is at 0.9s, source received at 1.0s).
    timed_source(tmp_path / "frames.csv", count=4, period_ns=50_000_000)
    (soft_path.parent / "frames.jsonl").write_text(
        "".join(
            json.dumps({"frame_index": i, "received_monotonic_ns": 900_000_000 + i * 50_000_000}) + "\n"
            for i in range(6)
        )
    )
    mapping, deltas, note = software_frames(soft, source, 6, fps=20)
    assert mapping == {1: 0, 2: 1, 3: 2, 4: 3}
    assert all(abs(d) < 1e-6 for d in deltas.values())
    assert "接收时间−0 ms；源标定 100 ms" in note


def test_legacy_sync_rows_with_excluded_before_falls_back_to_saved_sync_ns(tmp_path):
    from collector_ui.playback import Clip
    from collector_ui.playback_alignment import software_frames
    capture = {
        "reference": {
            "window": {
                "enabled": True,
                "source_delay_ms": 112.0,
                "alignment_delay_ms": 112.0,
                "streams": {
                    "gripper1/rgb": {"alignment": "software_time", "alignment_delay_ms": 0.0, "excluded_before": 20, "saved": 25},
                },
            }
        }
    }
    source = Clip(tmp_path / "source.mp4", "ego/stereo", capture=capture)
    soft_path = tmp_path / "rgb/video.mp4"
    soft_path.parent.mkdir()
    soft = Clip(soft_path, "gripper1/rgb", capture=capture)
    timed_source(tmp_path / "frames.csv", count=4, period_ns=50_000_000, calibrated=True)
    # Legacy sync_rows.json (no index_space="reference") recorded pre-trim native indices 20..23!
    (tmp_path / "sync_rows.json").write_text(json.dumps({
        "format": "collector-reference-sync/1",
        "frames": [
            {"trigger_id": i + 1, "sync_ns": 900_000_000 + i * 50_000_000,
             "samples": {"gripper1/rgb": {"index": 20 + i, "delta_ns": 0}}}
            for i in range(4)
        ],
    }))
    # Saved frames.jsonl has 25 trimmed frames where frame_index 0..3 match sync_ns 900ms..1050ms.
    (soft_path.parent / "frames.jsonl").write_text(
        "".join(
            json.dumps({"frame_index": i, "received_monotonic_ns": 999_000_000_000,
                        "sync_ns": 900_000_000 + i * 50_000_000}) + "\n"
            for i in range(25)
        )
    )
    mapping, deltas, _ = software_frames(soft, source, 25, fps=20)
    assert mapping == {1: 0, 2: 1, 3: 2, 4: 3}
    assert all(abs(d) < 1e-6 for d in deltas.values())


def test_calibrated_sync_ns_is_never_compensated_twice(tmp_path):
    from collector_ui.playback import Clip
    from collector_ui.playback_alignment import software_frames
    source = Clip(tmp_path / "source.mp4", "ego/stereo")
    soft_path = tmp_path / "software/video.mp4"
    soft_path.parent.mkdir()
    soft = Clip(soft_path, "software/image")
    timed_source(tmp_path / "frames.csv", count=4, period_ns=100_000_000, calibrated=True)
    software_rows(soft_path.parent / "frames.jsonl", count=8, period_ns=50_000_000, calibrated=True)
    mapping, _, note = software_frames(soft, source, 8, {soft.name: 500, source.name: 700}, fps=20)
    assert mapping == {1: 0, 2: 2, 3: 4, 4: 6}
    assert "不重复补偿" in note


def test_software_alignment_does_not_stretch_frames_across_a_gap(tmp_path):
    from collector_ui.playback import Clip
    from collector_ui.playback_alignment import software_frames
    timed_source(tmp_path / "frames.csv", count=6, period_ns=100_000_000)
    soft_path = tmp_path / "soft/video.mp4"
    soft_path.parent.mkdir()
    software_rows(soft_path.parent / "frames.jsonl", count=2, period_ns=1_000_000_000)
    mapping, _, _ = software_frames(Clip(soft_path, "soft/image"), Clip(tmp_path / "source.mp4", "ego/stereo"), 2, fps=30)
    assert mapping == {1: 0}


def test_frame_step_in_trigger_mode_updates_calibrated_software_even_when_frame_is_reused(app, tmp_path):
    take(tmp_path)
    timed_source(tmp_path / "ego/yctc/frames.csv")
    video(tmp_path / "gripper1/tactile_left/left.mp4", "umi1/tactile_left", frames=12)
    software_rows(tmp_path / "gripper1/tactile_left/frames.jsonl")
    before = hashes(tmp_path)
    dialog = PlaybackDialog(tmp_path)
    try:
        def done(position):
            return not dialog._opening and dialog._inflight is None and dialog.position == position
        assert pump(app, lambda: done(0))
        tactile = next(t for t in dialog.tiles.values() if t.title.text() == "umi1/tactile_left")
        assert tactile.info.text().startswith("参考 P1 · 软件") and "文件第 1 帧" in tactile.info.text()
        assert not dialog.previous_button.isEnabled()
        dialog.next_button.click()
        assert pump(app, lambda: done(1))
        assert "参考 P2" in tactile.info.text() and "文件第 2 帧" in tactile.info.text()
        dialog.next_button.click()
        assert pump(app, lambda: done(2))  # Same software sample for P2/P3 must not deadlock a batch.
        assert "参考 P3" in tactile.info.text() and "文件第 2 帧" in tactile.info.text()
        dialog.play_button.click()
        dialog.previous_button.click()
        assert not dialog.playing
        assert pump(app, lambda: done(1))
        dialog.set_calibrations({"umi1/tactile_left": 60})
        assert pump(app, lambda: done(0))
        tactile = next(t for t in dialog.tiles.values() if t.title.text() == "umi1/tactile_left")
        assert "文件第 2 帧" in tactile.info.text()
        dialog.slider.setValue(dialog.slider.maximum())
        assert pump(app, lambda: done(23))
        assert not dialog.next_button.isEnabled()
        assert tactile.image.text() == "无有效软件匹配帧"
    finally:
        dialog.close()
    assert hashes(tmp_path) == before


@pytest.mark.parametrize("value", [float("inf"), float("nan"), 10001])
def test_invalid_playback_calibration_is_rejected(value):
    from collector_ui.playback_alignment import calibration_value
    with pytest.raises(ValueError):
        calibration_value({"stream": value}, "stream")


def test_device_calibration_stale_baseline_and_empty_switch(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QDoubleSpinBox, QFileDialog
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    folder = tmp_path / "take"
    hand = folder / "hand_1"
    hand.mkdir(parents=True)
    empty = tmp_path / "empty"
    empty.mkdir()
    pq.write_table(pa.table({"frame_index": [0], "observation.tactile.left_glove_raw": [[700] * 256]}),
                   hand / "data.parquet")
    (hand / "adc_baseline.json").write_text(json.dumps({"available": True, "baseline": [50] * 256}))
    video(folder / "ego/yctc/video.mp4", frames=4)
    dialog = PlaybackDialog(folder)
    try:
        assert pump(app, lambda: not dialog._opening and dialog._inflight is None)
        assert dialog.frame_count == 4 and dialog._last_device_frames
        fields = []

        def edit(modal):
            fields.extend(modal.findChildren(QDoubleSpinBox))
            return QDialog.DialogCode.Rejected

        monkeypatch.setattr(QDialog, "exec", edit)
        dialog.edit_calibration()
        assert len(fields) == 2
        dialog.slider.setValue(2)
        assert pump(app, lambda: dialog.position == 2 and dialog._inflight is None)
        assert not dialog._last_device_frames
        dialog.subtract_baseline_button.click()
        values = dialog.device_panel.cards["hand_1"].values["hand_1/data"]
        assert not values.get("pressure") and "没有有效匹配" in values["status"]
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(empty))
        dialog.choose_directory()
        assert dialog.frame_count == 0 and not dialog._sources
        assert not dialog.workers and not dialog.tiles and not dialog.play_button.isEnabled()
    finally:
        dialog.close()
