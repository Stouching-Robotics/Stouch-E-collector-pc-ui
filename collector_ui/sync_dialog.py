"""Configure per-device software sync_ns offsets; hardware-synced devices stay locked."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from collector.apps.controller import describe_profile
try:
    from collector.core.sync import DEFAULT_SOURCE_RECEIVE_DELAY_MS
except ImportError:
    DEFAULT_SOURCE_RECEIVE_DELAY_MS = 112.0

from .theme import PALETTE, apply_app_theme


def classify_sync_targets(profile) -> tuple[bool, list[dict]]:
    """Classify devices/streams into sync source, hardware (locked), or software (editable)."""
    if profile is None:
        return False, []
    info = describe_profile(profile)
    has_source = False
    rows: list[dict] = []
    for device in info["devices"]:
        name = device["name"]
        dtype = device["type"]
        dsync = device["sync"]
        streams = list(device.get("streams", []))
        if dsync == "source":
            has_source = True
            label = "夹爪 1 内置双目" if "gripper1/stereo" in streams else f"{name}（{dtype}）"
            rows.append(
                {"key": name, "label": label, "sync_kind": "source", "editable": False, "status": "同步源"}
            )
        elif dtype == "umi":
            for stream in streams:
                is_hw = dsync == "hw" and (stream.endswith("/stereo") or stream.endswith("/rgb"))
                rows.append(
                    {
                        "key": stream,
                        "label": f"{stream}（内置双目）" if stream.endswith("/stereo") else f"{stream}（{dtype}）",
                        "sync_kind": "hw" if is_hw else "sw",
                        "editable": not is_hw,
                        "status": "硬件同步" if is_hw else "软件同步",
                    }
                )
        elif dsync == "hw":
            rows.append(
                {"key": name, "label": f"{name}（{dtype}）", "sync_kind": "hw", "editable": False, "status": "硬件同步"}
            )
        else:
            rows.append(
                {"key": name, "label": f"{name}（{dtype}）", "sync_kind": "sw", "editable": True, "status": "软件同步"}
            )
    return has_source, rows


def has_software_devices(profile) -> bool:
    _, rows = classify_sync_targets(profile)
    return any(row["editable"] for row in rows)


class SoftwareSyncDialog(QDialog):
    def __init__(self, profile, parent=None, *, calibrations_dir: str | Path = "calibrations"):
        super().__init__(parent)
        apply_app_theme(self)
        self.setWindowTitle("软件时间同步配置（sync_ns 偏差）")
        self.resize(740, 500)
        self._profile = profile
        self._calibrations_dir = Path(calibrations_dir)
        self._has_source, self._rows = classify_sync_targets(profile)
        existing = deepcopy(profile.software_sync) if profile else None
        self._existing = existing
        self._calibration = deepcopy(existing.get("calibration")) if isinstance(existing, dict) else None
        self.result_software_sync = existing
        self.offset_controls: dict[str, QDoubleSpinBox] = {}

        intro_card = QFrame()
        intro_card.setObjectName("sidePanel")
        intro_vbox = QVBoxLayout(intro_card)
        intro_vbox.setContentsMargins(12, 10, 12, 10)
        intro_vbox.setSpacing(8)

        intro = QLabel(
            "仅软件同步设备（手套、软件模式相机、触觉/夹爪状态等）可配置 sync_ns 偏差；"
            "硬件同步设备（指套、硬件触发相机）严格按物理触发脉冲对齐，锁定不可修改。\n"
            "计算关系：调整后 sync_ns ＝ 基准同步时间 ＋ 偏差值（ms），默认 0 ms。",
            objectName="mutedLabel",
            wordWrap=True,
        )
        self.enable_box = QCheckBox("启用软件时间同步（录制时计算并落盘保存 sync_ns）")
        has_sw = any(row["editable"] for row in self._rows)
        independent_stereo = any(row["editable"] and row["key"].endswith("/stereo") for row in self._rows)
        self.enable_box.setEnabled(has_sw and not independent_stereo)
        self.enable_box.setChecked(has_sw)
        if independent_stereo:
            # Put the reference and its independent stereo together above the
            # fold, regardless of scan order or how many tactile channels exist.
            self._rows.sort(key=lambda row: (row["sync_kind"] != "source", not row["key"].endswith("/stereo")))
            self.resize(800, 620)
            source_is_umi = any(row["sync_kind"] == "source" and "夹爪 1" in row["label"] for row in self._rows)
            if source_is_umi:
                self.enable_box.setText("双夹爪软件同步已启用（两只双目独立拟合曝光时间）")
                intro.setText(
                    f"夹爪 1 的双目提供时间基准。两只双目默认分别扣除 {DEFAULT_SOURCE_RECEIVE_DELAY_MS:g} ms 接收延迟。"
                    "夹爪 2 双目偏差默认 0 ms，只需填写额外修正量，正值使时间戳后移。"
                )
            else:
                total_stereos = 1 + sum(1 for row in self._rows if row["editable"] and row["key"].endswith("/stereo"))
                self.enable_box.setText(f"多双目软件同步已启用（{total_stereos} 台双目独立拟合曝光时间）")
                intro.setText(
                    f"独立 Ego 提供时间基准。所有双目默认分别扣除 {DEFAULT_SOURCE_RECEIVE_DELAY_MS:g} ms 接收延迟。"
                    "各夹爪内置双目偏差默认 0 ms，只需填写额外修正量，正值使时间戳后移。"
                )
        intro_vbox.addWidget(intro)
        intro_vbox.addWidget(self.enable_box)

        self.calib_label = QLabel("", objectName="tileInfo", wordWrap=True)
        self.choose_calib_button = QPushButton("加载相机标定文件…")
        self.clear_calib_button = QPushButton("清除标定文件")
        self.source_delay_spin = QDoubleSpinBox(
            decimals=2, minimum=-10000, maximum=10000, value=DEFAULT_SOURCE_RECEIVE_DELAY_MS
        )
        self.source_delay_spin.setSuffix(" ms")
        if isinstance(existing, dict) and isinstance(existing.get("source_receive_delay_ms"), (int, float)):
            self.source_delay_spin.setValue(float(existing["source_receive_delay_ms"]))

        if self._has_source:
            source_form = QFormLayout()
            source_form.setContentsMargins(0, 4, 0, 0)
            source_form.setSpacing(6)
            calib_row = QHBoxLayout()
            calib_row.setSpacing(6)
            calib_row.addWidget(self.calib_label, 1)
            calib_row.addWidget(self.choose_calib_button)
            calib_row.addWidget(self.clear_calib_button)
            source_form.addRow(QLabel("相机标定文件", objectName="mutedLabel"), calib_row)
            source_form.addRow(QLabel("基准相机接收延迟（无标定时）", objectName="mutedLabel"), self.source_delay_spin)
            intro_vbox.addLayout(source_form)

        table_card = QFrame()
        table_card.setObjectName("sidePanel")
        tc_vbox = QVBoxLayout(table_card)
        tc_vbox.setContentsMargins(10, 10, 10, 10)
        tc_vbox.setSpacing(6)
        tc_vbox.addWidget(QLabel("各设备／通道时间偏差", objectName="sectionTitle"))

        self.table = QTableWidget(len(self._rows), 3)
        self.table.setHorizontalHeaderLabels(["设备 / 数据流", "同步方式", "sync_ns 偏差 (ms)"])
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        tc_vbox.addWidget(self.table, 1)

        saved_offsets = (existing.get("device_offsets_ms") if isinstance(existing, dict) else None) or {}
        for index, row in enumerate(self._rows):
            name_item = QTableWidgetItem(row["label"])
            sync_item = QTableWidgetItem(row["status"])
            if row["sync_kind"] == "source":
                sync_item.setForeground(QColor("#8DBAE6"))
            elif row["sync_kind"] == "hw":
                sync_item.setForeground(QColor("#85C79F"))
            else:
                sync_item.setForeground(QColor("#C6CCD6"))
            self.table.setItem(index, 0, name_item)
            self.table.setItem(index, 1, sync_item)
            if row["editable"]:
                spin = QDoubleSpinBox(
                    decimals=2, minimum=-10000, maximum=10000, value=float(saved_offsets.get(row["key"], 0.0))
                )
                spin.setSuffix(" ms")
                self.offset_controls[row["key"]] = spin
                self.table.setCellWidget(index, 2, spin)
            else:
                text = "硬件同步（已锁定）" if row["sync_kind"] == "hw" else "同步源（由上方相机标定/延迟决定）"
                locked = QTableWidgetItem(text)
                locked.setForeground(QColor(PALETTE["text_muted"]))
                locked.setFlags(Qt.ItemIsEnabled)
                self.table.setItem(index, 2, locked)

        self.error_label = QLabel("", objectName="problem", wordWrap=True)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setObjectName("primaryAction")
            ok_btn.setText("确定")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(intro_card)
        layout.addWidget(table_card, 1)
        layout.addWidget(self.error_label)
        layout.addWidget(buttons)

        self.enable_box.toggled.connect(self._refresh_controls)
        self.choose_calib_button.clicked.connect(self._choose_calibration)
        self.clear_calib_button.clicked.connect(self._clear_calibration)
        self._refresh_controls()

    def _refresh_controls(self) -> None:
        enabled = self.enable_box.isChecked() and bool(self.offset_controls)
        has_calib = isinstance(self._calibration, dict)
        if has_calib:
            crc = self._calibration.get("camera_payload_crc32", "未知")
            self.calib_label.setText(f"已加载相机标定（CRC {crc}）")
        else:
            self.calib_label.setText(f"未加载相机标定文件（使用手动接收延迟，默认 {DEFAULT_SOURCE_RECEIVE_DELAY_MS:g} ms）")
        self.choose_calib_button.setEnabled(enabled)
        self.clear_calib_button.setEnabled(enabled and has_calib)
        self.source_delay_spin.setEnabled(enabled and not has_calib)
        for spin in self.offset_controls.values():
            spin.setEnabled(enabled)

    def _choose_calibration(self) -> None:
        start_dir = str(self._calibrations_dir) if self._calibrations_dir.is_dir() else ""
        name, _ = QFileDialog.getOpenFileName(self, "选择相机时间同步标定文件", start_dir, "标定文件 (*.json)")
        if not name:
            return
        try:
            data = json.loads(Path(name).read_text(encoding="utf-8"))
            if not isinstance(data, dict) or "measurements" not in data or "capture" not in data:
                raise ValueError("缺少 measurements 或 capture 字段，不是有效的相机时间标定文件")
            self._calibration = data
            self.error_label.clear()
        except Exception as exc:
            self.error_label.setText(f"标定文件无法读取：{exc}")
        self._refresh_controls()

    def _clear_calibration(self) -> None:
        self._calibration = None
        self.error_label.clear()
        self._refresh_controls()

    def build_software_sync(self) -> dict | None:
        if not self.enable_box.isChecked() or not self.offset_controls:
            return None
        config = deepcopy(self._existing) if isinstance(self._existing, dict) else {}
        config["device_offsets_ms"] = {key: spin.value() for key, spin in self.offset_controls.items()}
        if self._has_source:
            if isinstance(self._calibration, dict):
                config["calibration"] = deepcopy(self._calibration)
                config.pop("source_receive_delay_ms", None)
            else:
                config.pop("calibration", None)
                config["source_receive_delay_ms"] = self.source_delay_spin.value()
        return config

    def _accept(self) -> None:
        self.result_software_sync = self.build_software_sync()
        self.accept()
