"""Read-only trigger -> saved-video-frame maps; never renumber captured data."""
import csv
import json
import math
from bisect import bisect_left
import statistics

from collector.core.sync import TriggerCounter
from collector.devices.decxin.pairing import FIRST_PULSE


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdecimal():
        return int(value)
    return None


def _wrist_counter(clip):
    capture = clip.capture or {}
    owner = next((d for d in capture.get("devices", []) if clip.name in d.get("streams", [])), None)
    if owner is None or owner.get("sync") != "hw" or owner.get("type") not in ("decxin", "umi"):
        return None
    name = owner["name"]
    report = capture.get("device_reports", {}).get(name, {})
    startup = report.get("startup", {})
    first_trigger = capture.get("device_checks", {}).get(name, {}).get("first_rgb_trigger", FIRST_PULSE)
    if owner["type"] == "umi":
        if clip.name != name + "/rgb":
            return None
        first_trigger = startup.get("clock_parameters", {}).get("first_rgb_trigger", first_trigger)
        startup = startup.get("children", {}).get(name + "_rgb", {}).get("startup", {})
    first = startup.get("first_buffer")
    if not first or _number(first.get("seq")) is None or _number(first.get("driver_ts_ns")) is None:
        return None
    hz = capture.get("streams", {}).get(clip.name, {}).get("nominal_hz", 30)
    return TriggerCounter(first, first_trigger, hz)


def _free_running_stereo(clip):
    """An internal GPIO counter identifies frames on this camera only."""
    if not clip.name.endswith("/stereo") or getattr(clip, "is_source", False):
        return False
    capture = clip.capture or {}
    stream = capture.get("streams", {}).get(clip.name, {})
    window = (capture.get("reference") or {}).get("window") or {}
    owner = stream.get("device", clip.name.split("/")[0])
    report = capture.get("device_reports", {}).get(owner, {})
    device = next((d for d in capture.get("devices", [])
                   if d.get("name") == owner or clip.name in d.get("streams", [])), {})
    return (
        stream.get("pairing") == "none"
        or stream.get("sync_mode") == "software"
        or device.get("sync") in ("none", "software")
        or device.get("sync_mode") == "software"
        or report.get("prepare", {}).get("sync_mode") == "software"
        or capture.get("sync_mode") == "software"
        or (window.get("streams") or {}).get(clip.name, {}).get("alignment") == "software_time"
        or (capture.get("software_sync") or {}).get("pairing_methods", {}).get(clip.name) == "nearest_estimated_timestamp"
    )


def hardware_frames(clip, frame_count, cancelled=lambda: False):
    """Use actual SEI IDs / recorded derived IDs; legacy wrists reuse SDK rules.

    Return (map, provenance). Missing/ambiguous/invalid IDs are holes, not filled
    by saved indices. JSONL is streamed, and no image or source file is written.
    """
    if _free_running_stereo(clip):
        return None, "独立双目触发号仅在本机有效"
    mapping, ambiguous = {}, set()

    def add(trigger, index):
        if trigger is None or trigger < 0 or index is None or not 0 <= index < frame_count:
            return
        if trigger in mapping or trigger in ambiguous:
            mapping.pop(trigger, None)
            ambiguous.add(trigger)
        else:
            mapping[trigger] = index

    csv_path = clip.path.parent / "frames.csv"
    json_path = clip.path.parent / "frames.jsonl"
    if csv_path.is_file():
        with csv_path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                if cancelled():
                    return None, "已取消"
                left, right = _number(row.get("left_trigger_index")), _number(row.get("right_trigger_index"))
                lf, rf = _number(row.get("left_valid_flags")), _number(row.get("right_valid_flags"))
                if left is None or left != right or (lf is not None and not lf & 0x10) or (rf is not None and not rf & 0x10):
                    continue
                add(left, _number(row.get("frame_index")))
        note = "双目 SEI 触发号"
    elif json_path.is_file():
        def rows():
            with json_path.open(encoding="utf-8") as handle:
                for line in handle:
                    if cancelled():
                        return
                    if line.strip():
                        yield json.loads(line)

        explicit = False
        for row in rows():
            a, b = _number(row.get("source_trigger_id")), _number(row.get("trigger_id"))
            explicit = explicit or a is not None or b is not None
            if a is not None and b is not None and a != b:
                continue
            add(a if a is not None else b, _number(row.get("frame_index")))
        note = "保存的硬件关联号"
        if not explicit:
            counter = _wrist_counter(clip)
            if counter is None:
                return None, "无可靠硬件同步编号"
            for row in rows():
                sequence, stamp = _number(row.get("sequence")), _number(row.get("sensor_timestamp_ns"))
                if sequence is None or stamp is None:
                    raise ValueError("腕部数据缺少驱动序号或驱动时间，不能重建触发号")
                trigger = counter.update(sequence, stamp)["trigger_id"]
                add(trigger, _number(row.get("frame_index")))
            note = "SDK 首缓冲／驱动序号／脉冲周期规则"
    else:
        return None, "缺少硬件逐帧编号表"
    if ambiguous:
        note += f"；{len(ambiguous)} 个重复触发号留空"
    return (mapping or None), note


def calibration_value(values, name):
    value = float((values or {}).get(name, 0.0))
    if not math.isfinite(value) or abs(value) > 10000:
        raise ValueError("标定值必须为有限毫秒数，范围 -10000 至 10000")
    return value


def _load_sync_rows(source):
    path = source.path.parent / "sync_rows.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("frames"), list) else None
    except (OSError, ValueError):
        return None


def stereo_time_alignment(clip, source, frame_count, cancelled=lambda: False):
    """Return None only if it is safe to try hardware matching on this clip."""
    if not clip.name.endswith("/stereo") or clip.is_source:
        return None
    table = _load_sync_rows(source) if source else None
    if not _free_running_stereo(clip):
        # Wired episodes also contain rows, explicitly marked as trigger_id.
        # For older/incomplete metadata look for the stream key, even if all
        # of its samples are null. Never fill such holes from local SEI IDs.
        report = (table or {}).get("synchronization") or {}
        if report.get("pairing_methods", {}).get(clip.name) == "trigger_id":
            return None
        if not table or not any(clip.name in (row.get("samples") or {}) for row in table["frames"]):
            return None
    if table:
        mapping, deltas, note = software_frames(
            clip, source, frame_count, cancelled=cancelled, sync_rows=table
        )
        if mapping is not None:
            return mapping, deltas, note
    return {}, {}, "独立双目缺少有效的同步表，无法按基准时间对齐"


def software_frames(clip, source, frame_count, calibration_ms=None, fps=30,
                    cancelled=lambda: False, sample_times=None, sync_times=None, *, sync_rows=None):
    """Nearest calibrated sample on the source's P axis, without file writes.

    Saved sync_ns timelines (sync_rows.json / per-row sync_ns) are used first
    without double compensation. Uncompensated receive timestamps subtract
    their per-stream delay (0 ms by default).
    """
    if source is None:
        return None, {}, "缺少 Ego 时间参考"
    window_cfg = ((clip.capture or {}).get("reference") or {}).get("window") or {}
    rec_streams = window_cfg.get("streams") or {}
    if sync_rows is None:
        sync_rows = _load_sync_rows(source)
    source_sync_by_trigger = {}
    if sync_rows is not None:
        candidates = [clip.name]
        if getattr(clip, "kind", None) == "glove" and getattr(clip, "owner", None):
            candidates.append(f"{clip.owner}/imu")
        manual_override = (not clip.name.endswith("/stereo") and bool(calibration_ms)
                           and (clip.name in calibration_ms or source.name in calibration_ms))
        mapping, deltas = {}, {}
        matched_stream = None
        for row in sync_rows["frames"]:
            if cancelled():
                return None, {}, "已取消"
            trigger = _number(row.get("trigger_id"))
            if trigger is None:
                continue
            row_sync = _number(row.get("sync_ns"))
            if row_sync is not None:
                source_sync_by_trigger[trigger] = None if trigger in source_sync_by_trigger else row_sync
            if manual_override:
                continue
            samples_map = row.get("samples")
            if not isinstance(samples_map, dict):
                continue
            if matched_stream is None:
                matched_stream = next((c for c in candidates if c in samples_map), None)
            if matched_stream is not None:
                sample = samples_map.get(matched_stream)
                if isinstance(sample, dict):
                    idx = _number(sample.get("index"))
                    if idx is not None and 0 <= idx < frame_count:
                        mapping[trigger] = idx
                        delta_ns = _number(sample.get("delta_ns"))
                        deltas[trigger] = (delta_ns / 1e6) if delta_ns is not None else 0.0
        # Legacy sync_rows.json (without index_space == "reference") recorded pre-trim
        # native packet indices. When RecordingWindow trimmed pre-window packets
        # (excluded_before > 0) or matched gripper rows, those raw indices do NOT match
        # saved reference frame indices — fall back to per-frame sync_ns matching instead.
        sync_rows_index_safe = (
            sync_rows.get("index_space") == "reference"
            or not window_cfg.get("enabled")
        )
        if not sync_rows_index_safe and matched_stream is not None and getattr(clip, "kind", None) != "gripper":
            s_win = rec_streams.get(matched_stream)
            if isinstance(s_win, dict) and s_win.get("excluded_before") == 0:
                sync_rows_index_safe = True
        if clip.name.endswith("/stereo") and matched_stream is not None:
            if not sync_rows_index_safe:
                return {}, {}, "同步表使用裁切前索引，无法安全对齐双目"
            return mapping, deltas, "按 sync_rows.json 的曝光时间对齐，保留缺帧"
        expected_pairs = min(frame_count, len(sync_rows["frames"]))
        has_fallback_table = (sample_times is not None) or (clip.path.parent / "frames.jsonl").is_file()
        if (
            sync_rows_index_safe
            and mapping
            and (not has_fallback_table or expected_pairs <= 0 or len(mapping) >= expected_pairs * 0.9)
        ):
            return mapping, deltas, "使用录制保存的 sync_ns 对齐，不重复补偿"
    rows_path = clip.path.parent / "frames.jsonl"
    source_path = source.path.parent / "frames.csv"
    if (sample_times is None and not rows_path.is_file()) or not source_path.is_file():
        return None, {}, "缺少软件同步逐帧时间表"
    rec_delays = window_cfg.get("alignment_delays_ms") or {}
    rec_source_default = None
    if window_cfg.get("enabled"):
        if window_cfg.get("source_delay_ms") is not None:
            rec_source_default = float(window_cfg["source_delay_ms"])
        elif window_cfg.get("alignment_delay_ms") is not None:
            rec_source_default = float(window_cfg["alignment_delay_ms"])

    def _source_default_delay(name):
        if calibration_ms and name in calibration_ms:
            return calibration_value(calibration_ms, name)
        if name in rec_delays:
            return float(rec_delays[name])
        owner = name.split("/")[0]
        if owner in rec_delays:
            return float(rec_delays[owner])
        if rec_source_default is not None:
            return rec_source_default
        return calibration_value(calibration_ms, name)

    def _stream_default_delay(name):
        if calibration_ms and name in calibration_ms:
            return calibration_value(calibration_ms, name)
        stream_info = rec_streams.get(name)
        if isinstance(stream_info, dict) and stream_info.get("alignment_delay_ms") is not None:
            return float(stream_info["alignment_delay_ms"])
        if name in rec_delays:
            return float(rec_delays[name])
        owner = name.split("/")[0]
        if owner in rec_delays:
            return float(rec_delays[owner])
        # H.264 followers use the saved map above. Serial/MJPEG default to 0 ms.
        return calibration_value(calibration_ms, name)

    delay = _stream_default_delay(clip.name)
    source_delay = _source_default_delay(source.name)
    recorded_anchor = window_cfg.get("source_anchor_ns") if window_cfg.get("enabled") and not (calibration_ms and source.name in calibration_ms) else None
    references = {}
    origin_device = origin_host = None
    source_calibrated_count = 0
    with source_path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if cancelled():
                return None, {}, "已取消"
            left, right = _number(row.get("left_trigger_index")), _number(row.get("right_trigger_index"))
            if left is None or left != right:
                continue
            lf, rf = _number(row.get("left_valid_flags")), _number(row.get("right_valid_flags"))
            if (lf is not None and not lf & 0x10) or (rf is not None and not rf & 0x10):
                continue
            calibrated = _number(row.get("sync_ns"))
            if calibrated is None and left in source_sync_by_trigger:
                calibrated = source_sync_by_trigger[left]
            if calibrated is not None:
                source_calibrated_count += 1
            else:
                received = _number(row.get("capture_mono_us"))
                if received is None:
                    continue
                device = _number(row.get("left_exp_start_pts_us"))
                if device is not None:
                    # Match window.py: use exposure start without adding exp_us/2
                    # so YCTC frame 0 (9.4 ms exp) -> frame 1 (1 ms exp) does not shift by ~4.2 ms.
                    device_ns = device * 1000
                    if origin_device is None:
                        origin_device = device_ns
                        origin_host = recorded_anchor if recorded_anchor is not None else (received * 1000 - round(source_delay * 1e6))
                    calibrated = origin_host + device_ns - origin_device
                else:
                    calibrated = received * 1000 - round(source_delay * 1e6)
            # Repeated source IDs are ambiguous, never silently select one.
            references[left] = None if left in references else calibrated
    samples, calibrated_count = [], 0
    if sample_times is not None:
        for index, stamp in enumerate(sample_times):
            if cancelled():
                return None, {}, "已取消"
            if index >= frame_count:
                break
            synced = (sync_times[index] if sync_times is not None and index < len(sync_times) else -1)
            if synced is not None and synced >= 0:
                calibrated_count += 1
                samples.append((synced, index))
            elif stamp is not None and stamp >= 0:
                samples.append((stamp - round(delay * 1e6), index))
    else:
        with rows_path.open(encoding="utf-8") as handle:
            for line in handle:
                if cancelled():
                    return None, {}, "已取消"
                if not line.strip():
                    continue
                row = json.loads(line)
                index = _number(row.get("frame_index"))
                if index is None or not 0 <= index < frame_count:
                    continue
                stamp = _number(row.get("sync_ns"))
                if stamp is not None:
                    calibrated_count += 1
                else:
                    received = _number(row.get("received_monotonic_ns"))
                    if received is None:
                        continue
                    stamp = received - round(delay * 1e6)
                samples.append((stamp, index))
    samples.sort()
    if not samples:
        return None, {}, "没有有效的软件同步时间"
    times = [sample[0] for sample in samples]
    intervals = [b - a for a, b in zip(times, times[1:]) if b > a]
    # Keep holes/edges empty instead of stretching a last frame over a long gap.
    nominal_period = 1e9 / max(1, fps)
    period = min(statistics.median(intervals), nominal_period) if intervals else nominal_period
    report = (clip.capture or {}).get("software_sync") or {}
    tolerance = float(report.get("pair_tolerance_ms", 20.0))
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("无效的软件匹配容差")
    limit = max(nominal_period * 0.75, period / 2, tolerance * 1e6)
    mapping, deltas = {}, {}
    for trigger, target in references.items():
        if cancelled():
            return None, {}, "已取消"
        if target is None:
            continue
        position = bisect_left(times, target)
        choices = samples[max(0, position - 1): min(len(samples), position + 1)]
        stamp, index = min(choices, key=lambda item: abs(item[0] - target))
        if abs(stamp - target) <= limit:
            mapping[trigger] = index
            deltas[trigger] = (stamp - target) / 1e6
    note = f"软件对齐：接收时间−{delay:g} ms；源标定 {source_delay:g} ms"
    note += f"；最大匹配间隔 {limit / 1e6:g} ms"
    if calibrated_count or source_calibrated_count:
        note += f"；{calibrated_count} 帧使用已有 sync_ns，不重复补偿"
    return mapping, deltas, note
