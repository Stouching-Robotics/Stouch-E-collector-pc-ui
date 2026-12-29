"""Select real discovered devices without blocking the GUI thread."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, replace
import json
from pathlib import Path
import re
import sys
import threading

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from collector.apps.controller import describe_profile
from collector.core.profile import Profile
from collector.sdk import discover_devices, profile_from_devices
try:
    from collector.sdk import evaluate_device_compatibility
except Exception:
    def evaluate_device_compatibility(device_type, identity=None):
        ident = identity or {}
        return {"status": "ok", "firmware": str(ident.get("firmware") or ""), "supported": "", "reason": ""}
from collector.storage.config import ReferenceConfig

from .stage import display_devices_for_profile
from .sync_dialog import SoftwareSyncDialog, has_software_devices
from .theme import BADGE_PRESETS, PALETTE, StatusDot, apply_app_theme, disable_wheel_scroll

TYPE_TEXT = {
    "ego_yctc": "Ego 双目",
    "umi": "UMI 夹爪",
    "glove": "手套",
    "fingertip": "指套",
    "decxin": "腕部相机",
}
SIDE_TEXT = {"left": "左", "right": "右"}
INTERNAL_STEREO = "不使用独立 Ego（软件同步以夹爪 1 内置双目为基准）"
USB_SYSFS = Path("/sys/bus/usb/devices")


def shared_usb_controller(devices):
    """Return the shared root bus(es) of selected UMIs, without opening USB devices."""
    if not sys.platform.startswith("linux"):
        return None
    seen = {}
    for device in devices:
        if device.get("type") != "umi":
            continue
        # Linux discovery gives the outer hub path, e.g. 1-2.3. Do not use
        # its immediate parent as a controller: different hubs may share xHCI.
        path = device.get("usb_path") or device.get("components", {}).get("stereo", {}).get("usb_path")
        match = re.fullmatch(r"(?:usb(\d+)|(\d+)-\d+(?:\.\d+)*)", str(path))
        if not match:
            continue
        bus = "usb" + (match[1] or match[2])
        try:
            # USB 2 and USB 3 root hubs may be siblings on one PCI function.
            controller = (USB_SYSFS / bus).resolve(strict=True).parent
        except (OSError, RuntimeError):
            # Restricted sysfs: equal bus numbers still prove a shared root.
            controller = bus
        if controller in seen:
            return " / ".join(dict.fromkeys((seen[controller], bus)))
        seen[controller] = bus
    return None


class DiscoveryWorker(QObject):
    completed = Signal(dict, str)

    def __init__(self, scan):
        super().__init__()
        self.scan = scan

    def start(self):
        threading.Thread(target=self._run, name="device-discovery", daemon=True).start()

    def _run(self):
        result, error = {}, ""
        try:
            result = self.scan()
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        try:
            self.completed.emit(result, error)
        except RuntimeError:
            pass


class DeviceDiscoveryDialog(QDialog):
    def __init__(self, parent=None, *, current_profile=None, scan_function=None):
        super().__init__(parent)
        apply_app_theme(self)
        self.setWindowTitle("查找与组合采集设备")
        self.resize(1120, 640)
        self.current_profile = current_profile
        self.scan_function = scan_function or discover_devices
        self.worker = None
        self.report = {}
        self.selected_profile = None
        self._custom_software_sync = None

        # --- Top scan banner ---
        top_bar = QFrame()
        top_bar.setObjectName("topBar")
        top_bar.setFixedHeight(46)
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(14, 6, 14, 6)
        top_layout.setSpacing(8)
        self.scan_dot = StatusDot("idle", size=9, parent=top_bar)
        self.status = QLabel("点击“重新查找”读取本机设备。", wordWrap=True)
        self.scan_button = QPushButton("重新查找")
        top_layout.addWidget(self.scan_dot)
        top_layout.addWidget(self.status, 1)
        top_layout.addWidget(self.scan_button)

        # --- Device table ---
        table_card = QFrame()
        table_card.setObjectName("sidePanel")
        tc_layout = QVBoxLayout(table_card)
        tc_layout.setContentsMargins(10, 10, 10, 10)
        tc_layout.setSpacing(6)
        tc_layout.addWidget(QLabel("本机识别到的逻辑设备", objectName="sectionTitle"))

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["使用", "设备类型与固件", "设备身份／左右", "USB 拓扑路径", "访问地址"])
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        tc_layout.addWidget(self.table, 1)

        # --- Configuration card ---
        cfg_card = QFrame()
        cfg_card.setObjectName("sidePanel")
        cfg_vbox = QVBoxLayout(cfg_card)
        cfg_vbox.setContentsMargins(12, 10, 12, 10)
        cfg_vbox.setSpacing(8)
        cfg_vbox.addWidget(QLabel("同步与落盘参数", objectName="sectionTitle"))

        self.source_box = QComboBox()
        self.source_box.addItem(INTERNAL_STEREO, None)
        self.mode_box = QComboBox()
        self.mode_box.addItem("软件同步（默认）", "software")
        self.mode_box.addItem("硬件触发（同步线已连接）", "hardware")
        self.output_box = QComboBox()
        for label, value in [
            ("仅参考格式（默认）", "reference"),
            ("仅 SDK 原始格式", "raw"),
            ("两种格式，分目录保存", "both"),
        ]:
            self.output_box.addItem(label, value)
        disable_wheel_scroll(self.source_box, self.mode_box, self.output_box)

        self.reuse_sync = QCheckBox("沿用当前配置的时间同步标定")
        self.reuse_sync.setEnabled(bool(current_profile and current_profile.software_sync))
        self.reuse_sync.setToolTip("仅在设备和标定匹配时沿用。多双目软件同步默认启用时间拟合。")
        self.sync_config_button = QPushButton("配置软件同步…")
        self.sync_config_button.setEnabled(False)
        self.sync_config_button.clicked.connect(self.configure_software_sync)
        sync_row = QHBoxLayout()
        sync_row.setSpacing(8)
        sync_row.addWidget(self.reuse_sync)
        sync_row.addWidget(self.sync_config_button)
        sync_row.addStretch(1)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(6)
        form.addRow(QLabel("同步源", objectName="mutedLabel"), self.source_box)
        form.addRow(QLabel("夹爪采集模式", objectName="mutedLabel"), self.mode_box)
        form.addRow(QLabel("输出格式", objectName="mutedLabel"), self.output_box)
        form.addRow(QLabel("软件时间同步", objectName="mutedLabel"), sync_row)
        cfg_vbox.addLayout(form)

        self.details = QLabel("", objectName="tileInfo", wordWrap=True)
        self.bandwidth_warning = QLabel("", wordWrap=True)
        bg, fg, border = BADGE_PRESETS["warn"]
        self.bandwidth_warning.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {border}; "
            "border-radius: 4px; padding: 5px 8px; font-weight: 600;"
        )
        self.bandwidth_warning.hide()
        self.problem = QLabel("", objectName="problem", wordWrap=True)
        cfg_vbox.addWidget(self.details)
        cfg_vbox.addWidget(self.bandwidth_warning)
        cfg_vbox.addWidget(self.problem)

        # --- Footer buttons ---
        self.save_button = QPushButton("保存配置…")
        self.perm_button = QPushButton("配置 USB 权限") if sys.platform.startswith("linux") else None
        self.use_button = QPushButton("使用所选设备", objectName="primaryAction")
        self.cancel_button = QPushButton("取消")
        buttons = QHBoxLayout()
        buttons.setContentsMargins(12, 4, 12, 12)
        buttons.setSpacing(8)
        buttons.addWidget(self.save_button)
        if self.perm_button is not None:
            buttons.addWidget(self.perm_button)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.use_button)

        body = QVBoxLayout()
        body.setContentsMargins(12, 10, 12, 6)
        body.setSpacing(8)
        body.addWidget(table_card, 1)
        body.addWidget(cfg_card)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(top_bar)
        layout.addLayout(body, 1)
        layout.addLayout(buttons)

        self.scan_button.clicked.connect(self.start_scan)
        self.cancel_button.clicked.connect(self.reject)
        self.use_button.clicked.connect(self.use_selection)
        self.save_button.clicked.connect(self.save_selection)
        if self.perm_button is not None:
            self.perm_button.clicked.connect(self.configure_usb_permissions)
        self.table.itemChanged.connect(self._on_selection_changed)
        for widget in (self.source_box, self.mode_box):
            widget.currentIndexChanged.connect(self._on_selection_changed)
        self.output_box.currentIndexChanged.connect(self.validate_selection)
        self.reuse_sync.toggled.connect(self.validate_selection)
        self._perm_worker = None
        self.validate_selection()

    @Slot()
    def _on_selection_changed(self, *_args):
        self._custom_software_sync = None
        self.validate_selection()

    @property
    def scanning(self):
        # The scan is pending until the GUI consumes the queued result.
        return self.worker is not None

    @Slot()
    def configure_usb_permissions(self):
        if self.scanning or self._perm_worker is not None:
            return
        from .usb_permissions import PermissionSetupWorker

        if self.perm_button is not None:
            self.perm_button.setEnabled(False)
        self.scan_button.setEnabled(False)
        self.status.setText("正在等待管理员授权配置 USB 权限…")
        worker = PermissionSetupWorker(parent=self)
        self._perm_worker = worker
        worker.finished_with_result.connect(self._on_usb_permissions_finished, Qt.QueuedConnection)
        worker.start()

    def closeEvent(self, event):
        if self._perm_worker is not None and self._perm_worker.isRunning():
            self._perm_worker.setParent(None)
            self._perm_worker.finished.connect(self._perm_worker.deleteLater)
            self._perm_worker = None
        super().closeEvent(event)

    @Slot(bool, str)
    def _on_usb_permissions_finished(self, ok: bool, msg: str):
        worker, self._perm_worker = self._perm_worker, None
        if worker is not None:
            worker.wait(1000)
            worker.deleteLater()
        if self.perm_button is not None:
            self.perm_button.setEnabled(not self.scanning)
        self.scan_button.setEnabled(not self.scanning)
        if ok:
            QMessageBox.information(self, "USB 权限配置完成", msg)
            self.start_scan()
        else:
            QMessageBox.warning(self, "USB 权限配置", msg)

    @Slot()
    def start_scan(self):
        if self.scanning:
            return
        self.report = {}
        self.selected_profile = None
        self._custom_software_sync = None
        self.table.setRowCount(0)
        self.source_box.clear()
        self.source_box.addItem(INTERNAL_STEREO, None)
        self.scan_dot.set_status("warn")
        self.status.setText("正在查找设备并读取身份，请稍候…")
        self.problem.clear()
        self.details.clear()
        self.scan_button.setEnabled(False)
        if self.perm_button is not None:
            self.perm_button.setEnabled(False)
        self.use_button.setEnabled(False)
        self.save_button.setEnabled(False)
        self.table.setEnabled(False)
        self.source_box.setEnabled(False)
        self.worker = DiscoveryWorker(self.scan_function)
        self.worker.completed.connect(self.scan_finished, Qt.QueuedConnection)
        try:
            self.worker.start()
        except RuntimeError as exc:
            self.scan_finished({}, f"{type(exc).__name__}: {exc}")

    @Slot(dict, str)
    def scan_finished(self, report, error):
        self.worker = None
        self.scan_button.setEnabled(True)
        if self.perm_button is not None:
            self.perm_button.setEnabled(self._perm_worker is None)
        self.table.setEnabled(True)
        self.source_box.setEnabled(True)
        self.report = report
        if error:
            self.scan_dot.set_status("err")
            self.status.setText("设备查找失败")
            self.problem.setText(error)
            self.table.setRowCount(0)
            return
        devices = report.get("devices", [])
        blocked = self.table.blockSignals(True)
        source_blocked = self.source_box.blockSignals(True)
        self.table.setRowCount(0)
        self.source_box.clear()
        self.source_box.addItem(INTERNAL_STEREO, None)
        for device in devices:
            ident = device.get("identity", {})
            compat = ident.get("compatibility") or evaluate_device_compatibility(device["type"], ident)
            c_status = compat.get("status", "ok")
            c_reason = compat.get("reason", "")
            c_supported = compat.get("supported", "")
            firmware = compat.get("firmware") or ident.get("firmware") or ""
            if device["type"] == "ego_yctc":
                src_label = device["id"] + (f" ({firmware})" if firmware else "")
                if c_status == "legacy":
                    src_label += " [建议升级]"
                elif c_status == "unsupported":
                    src_label += " [不支持]"
                self.source_box.addItem(src_label, device)
            row = self.table.rowCount()
            self.table.insertRow(row)
            select = QTableWidgetItem("同步源" if device["type"] == "ego_yctc" else "")
            select.setData(Qt.UserRole, device)
            select.setFlags(
                Qt.ItemIsEnabled if device["type"] == "ego_yctc" else Qt.ItemIsEnabled | Qt.ItemIsUserCheckable
            )
            if device["type"] == "ego_yctc":
                select.setForeground(QColor("#8DBAE6"))
            else:
                select.setCheckState(Qt.Unchecked if c_status == "unsupported" else Qt.Checked)
            self.table.setItem(row, 0, select)
            side = SIDE_TEXT.get(ident.get("side"), "")
            address = device.get("options", {}).get("device", device.get("options", {}).get("port", ""))
            if device["type"] == "umi":
                address = device.get("options", {}).get("controller_port", "")
            badge = " [不支持]" if c_status == "unsupported" else (" [建议升级]" if c_status == "legacy" else "")
            type_text = TYPE_TEXT.get(device["type"], device["type"]) + (" · " + firmware if firmware else "") + badge
            tip_parts = [type_text]
            if c_reason:
                tip_parts.append(c_reason)
            if c_supported:
                tip_parts.append(f"支持版本：{c_supported}")
            row_tip = "\n".join(tip_parts)
            for column, text in enumerate(
                (type_text, device["id"] + (" · " + side if side else ""), device.get("usb_path", ""), address), 1
            ):
                cell = QTableWidgetItem(text)
                cell.setToolTip(row_tip if column == 1 else text)
                if c_status == "unsupported":
                    cell.setForeground(QColor("#E68A8A"))
                elif c_status == "legacy":
                    cell.setForeground(QColor("#E0B36C"))
                elif column in (3, 4):
                    cell.setForeground(QColor(PALETTE["text_secondary"]))
                self.table.setItem(row, column, cell)
        if self.source_box.count() == 2:
            self.source_box.setCurrentIndex(1)
        self.source_box.blockSignals(source_blocked)
        self.table.blockSignals(blocked)
        issues = report.get("issues", [])
        if issues:
            issue_summary = "；".join(issue.get("error", str(issue)) for issue in issues)
            self.scan_dot.set_status("err")
            if devices:
                self.status.setText(f"找到 {len(devices)} 个逻辑设备，但检测到 {len(issues)} 项硬件枚举异常：{issue_summary}")
            else:
                self.status.setText(f"检测到 {len(issues)} 项硬件枚举异常：{issue_summary}")
        else:
            self.scan_dot.set_status("ok" if devices else "idle")
            self.status.setText(
                f"找到 {len(devices)} 个逻辑设备。选择同步源和需要采集的模块。"
                if devices
                else "未找到采集设备。请检查 USB 数据连接，然后点击“重新查找”。"
            )
        self.validate_selection()

    def _selected_modules(self):
        selected = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.Checked:
                device = item.data(Qt.UserRole)
                if device["type"] != "ego_yctc":
                    selected.append(device)
        return selected

    def make_profile(self):
        issues = self.report.get("issues", [])
        if issues:
            raise ValueError("设备查找有问题：" + "；".join(issue.get("error", str(issue)) for issue in issues))
        devices = self._selected_modules()
        source = self.source_box.currentData()
        if not devices and source is None:
            raise ValueError("请选择同步源或需要采集的模块。")
        for dev in ([source] if source is not None else []) + devices:
            ident = dev.get("identity", {})
            compat = ident.get("compatibility") or evaluate_device_compatibility(dev["type"], ident)
            if compat.get("status") == "unsupported":
                raise ValueError(compat.get("reason") or f"{dev['id']} 固件版本不支持，禁止录制")
        if self._custom_software_sync is not None:
            sync = deepcopy(self._custom_software_sync)
        elif self.reuse_sync.isChecked() and self.current_profile:
            sync = deepcopy(self.current_profile.software_sync)
        else:
            sync = None
        has_umi = any(dev["type"] == "umi" for dev in devices)
        profile = profile_from_devices(
            devices,
            source=source,
            sync_mode=(self.mode_box.currentData() if has_umi else None),
            software_sync=sync,
        )
        if profile.software_sync is not None and not has_software_devices(profile):
            profile = replace(profile, software_sync=None)
        previous = self.current_profile
        storage = ReferenceConfig.parse(deepcopy(previous.storage) if previous else None).as_dict()
        chosen = self.output_box.currentData()
        storage.update(
            format=chosen, enabled=chosen != "raw", raw_path=None, reference_path=None, diagnostics_path=None
        )
        profile = replace(
            profile,
            storage=ReferenceConfig.parse(storage).as_dict(),
            settings=deepcopy(previous.settings) if previous else profile.settings,
        )
        info = describe_profile(profile)
        if not info["valid"]:
            raise ValueError(info["problem"])
        return profile

    def validate_selection(self, *args):
        self.selected_profile = None
        selected = self._selected_modules()
        grippers = [dev for dev in selected if dev["type"] == "umi"]
        shared = shared_usb_controller(grippers) if len(grippers) >= 2 else None
        self.bandwidth_warning.setText(
            f"USB 带宽提醒　两只夹爪共用控制器（{shared}），多路并发可能掉帧。建议分插到主板不同 USB 控制器。"
            if shared else ""
        )
        self.bandwidth_warning.setVisible(bool(shared))
        if self.scanning:
            self.use_button.setEnabled(False)
            self.save_button.setEnabled(False)
            return
        self.mode_box.setEnabled(
            any(self.table.item(row, 0).data(Qt.UserRole)["type"] == "umi" for row in range(self.table.rowCount()))
        )
        try:
            self.selected_profile = self.make_profile()
            info = describe_profile(self.selected_profile)
            modules = [entry["name"] for entry in display_devices_for_profile(self.selected_profile, info["devices"])]
            has_sw = has_software_devices(self.selected_profile)
            self.sync_config_button.setEnabled(has_sw)
            self.sync_config_button.setToolTip(
                "配置软件同步设备的 sync_ns 偏差（ms）" if has_sw else "当前均为硬件同步设备，不允许配置软件同步偏差"
            )
            self.reuse_sync.setEnabled(bool(self.current_profile and self.current_profile.software_sync) and has_sw)
            legacy_notes = []
            selected_all = ([self.source_box.currentData()] if self.source_box.currentData() is not None else []) + selected
            for dev in selected_all:
                ident = dev.get("identity", {})
                compat = ident.get("compatibility") or evaluate_device_compatibility(dev["type"], ident)
                if compat.get("status") == "legacy" and compat.get("reason"):
                    legacy_notes.append(compat["reason"])
            legacy_banner = "；".join(legacy_notes)
            if not has_sw:
                self.details.setText("将采集：" + "、".join(modules) + "（均为硬件触发同步，按触发号对齐，无需软件标定）")
                self.problem.setText(legacy_banner)
            elif len(grippers) >= 2 and self.source_box.currentData() is None:
                count = sum(len(dev["streams"]) for dev in info["devices"])
                self.details.setText(f"双夹爪软件同步，共 {count} 路。两只内置双目独立采集，按夹爪 1 的曝光时间对齐。")
                self.problem.setText(legacy_banner)
            elif grippers and self.source_box.currentData() is not None and self.mode_box.currentData() == "software":
                count = sum(len(dev["streams"]) for dev in info["devices"])
                self.details.setText(
                    f"独立 Ego ＋ {len(grippers)} 只夹爪软件同步，共 {count} 路。Ego 与夹爪内置双目独立采集，按 Ego 曝光时间对齐。"
                )
                self.problem.setText(legacy_banner)
            elif self.selected_profile.software_sync is not None:
                self.details.setText("将采集：" + "、".join(modules) + "（已配置软件时间同步，将生成 sync_ns）")
                self.problem.setText(legacy_banner)
            else:
                self.details.setText("将采集：" + "、".join(modules))
                sw_tip = "包含软件设备，尚未配置软件时间同步标定（可点击“配置软件同步…”设置 sync_ns 偏差）；未配置时保留原始时间和硬件触发编号。"
                self.problem.setText(f"{legacy_banner}\n{sw_tip}" if legacy_banner else sw_tip)
        except Exception as exc:
            self.sync_config_button.setEnabled(False)
            self.details.clear()
            self.problem.setText(str(exc))
        self.use_button.setEnabled(self.selected_profile is not None)
        self.save_button.setEnabled(self.selected_profile is not None)

    def configure_software_sync(self):
        if self.selected_profile is None or not has_software_devices(self.selected_profile):
            return
        dialog = SoftwareSyncDialog(self.selected_profile, self)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self._custom_software_sync = dialog.result_software_sync
                if self._custom_software_sync is None:
                    self.reuse_sync.setChecked(False)
                self.validate_selection()
        finally:
            dialog.deleteLater()

    def use_selection(self):
        self.validate_selection()
        if self.selected_profile is not None:
            self.accept()

    def save_selection(self):
        self.validate_selection()
        if self.selected_profile is None:
            return
        name, _ = QFileDialog.getSaveFileName(self, "保存设备配置", "discovered_devices.json", "配置文件 (*.json)")
        if name:
            try:
                Path(name).write_text(
                    json.dumps(asdict(self.selected_profile), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
                self.status.setText(f"配置已保存：{name}")
            except OSError as exc:
                self.problem.setText(f"配置保存失败：{exc}")
