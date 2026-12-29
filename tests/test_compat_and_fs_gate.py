"""Tests for PC-UI v0.3.1 firmware compatibility display/blocking, FAT32 gate, and version title."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from collector import __version__ as SDK_VERSION
from collector.apps.controller import IDLE
from collector.core.profile import Profile
from collector_ui import __version__ as UI_VERSION
from collector_ui import main_window as mw
from collector_ui.discovery import DeviceDiscoveryDialog
from collector_ui.main_window import (
    FAT32_BLOCK_MESSAGE,
    MainWindow,
    _app_window_title,
    check_output_dir_filesystem,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def pump(app, predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    return False


def test_app_window_title_includes_ui_and_sdk_versions(app, tmp_path):
    expected = f"采集系统 v{UI_VERSION} (SDK v{SDK_VERSION})"
    assert _app_window_title() == expected
    window = MainWindow(profiles_dir=tmp_path / "none", root=tmp_path / "out")
    try:
        assert window.windowTitle() == expected
    finally:
        window.close()


def test_check_output_dir_filesystem_blocks_fat32_and_allows_exfat_ext4(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    mounts = tmp_path / "mounts"
    mounts.write_text(
        "/dev/nvme0n1p2 / ext4 rw,relatime 0 0\n"
        "/dev/sdb1 /media/fat32_disk vfat rw,nosuid 0 0\n"
        "/dev/sdc1 /media/msdos_disk msdos rw 0 0\n"
        "/dev/sdd1 /media/exfat_disk exfat rw 0 0\n",
        encoding="utf-8",
    )
    assert check_output_dir_filesystem("/media/fat32_disk/captures", mounts_path=mounts) == FAT32_BLOCK_MESSAGE
    assert check_output_dir_filesystem("/media/msdos_disk/sub", mounts_path=mounts) == FAT32_BLOCK_MESSAGE
    assert check_output_dir_filesystem("/media/exfat_disk/captures", mounts_path=mounts) is None
    assert check_output_dir_filesystem("/home/user/captures", mounts_path=mounts) is None


def test_main_window_blocks_recording_on_fat32_root(app, tmp_path, monkeypatch):
    monkeypatch.setattr(mw, "check_output_dir_filesystem", lambda _root: FAT32_BLOCK_MESSAGE)
    window = MainWindow(profiles_dir=tmp_path / "none", root=tmp_path / "out")
    try:
        profile = Profile.from_dict({
            "storage": {"format": "raw"},
            "devices": [{"type": "sim_source", "name": "ego", "options": {"hz": 30}}],
        })
        window.profile_box.addItem("sim", profile)
        window.profile_box.setCurrentIndex(window.profile_box.count() - 1)
        assert window.profile is not None

        window.start_recording()
        assert window.controller.snapshot()["state"] == IDLE
        assert window.result_label.text() == FAT32_BLOCK_MESSAGE
        assert FAT32_BLOCK_MESSAGE in window.log_view.toPlainText()
    finally:
        window.close()


def test_discovery_dialog_glove_and_ego_compat_badges_and_blocking(app):
    report = {
        "devices": [
            {
                "id": "yctc:EGO7",
                "type": "ego_yctc",
                "identity": {"serial": "EGO7", "firmware": "V7", "protocol_generation": "v7"},
                "usb_path": "1-1",
                "options": {"device": "/dev/fake_ego"},
            },
            {
                "id": "glove:OK",
                "type": "glove",
                "identity": {"side": "left", "firmware": "1.2.201"},
                "usb_path": "1-2",
                "options": {"port": "/dev/fake_glove_ok", "side": "left"},
            },
            {
                "id": "glove:BAD141",
                "type": "glove",
                "identity": {"side": "right", "firmware": "1.4.12"},
                "usb_path": "1-3",
                "options": {"port": "/dev/fake_glove_bad", "side": "right"},
            },
        ],
        "issues": [],
        "endpoints": [],
    }
    dialog = DeviceDiscoveryDialog(scan_function=lambda: report)
    try:
        dialog.start_scan()
        assert pump(app, lambda: dialog.table.rowCount() == 3)

        assert dialog.source_box.itemText(1) == "yctc:EGO7 (V7)"
        assert dialog.table.item(0, 1).text() == "Ego 双目 · V7"
        assert dialog.table.item(1, 0).checkState() == Qt.Checked  # glove 1.2.201 ok
        assert dialog.table.item(2, 0).checkState() == Qt.Unchecked  # glove 1.4.12 unsupported
        assert "[不支持]" in dialog.table.item(2, 1).text()

        assert dialog.use_button.isEnabled()
        assert "建议升级" not in dialog.problem.text()

        # Manually checking unsupported glove 1.4.12 must block use_button.
        dialog.table.item(2, 0).setCheckState(Qt.Checked)
        assert not dialog.use_button.isEnabled()
        assert "1.4.1" in dialog.problem.text() or "不支持" in dialog.problem.text()

        # Unchecking unsupported glove restores valid selection.
        dialog.table.item(2, 0).setCheckState(Qt.Unchecked)
        assert dialog.use_button.isEnabled()
    finally:
        dialog.close()


def test_discovery_dialog_fingertip_compat_badges_and_blocking(app):
    report = {
        "devices": [
            {
                "id": "yctc:EGO8",
                "type": "ego_yctc",
                "identity": {"serial": "EGO8", "firmware": "V8", "protocol_generation": "v8"},
                "usb_path": "1-1",
                "options": {"device": "/dev/fake_ego8"},
            },
            {
                "id": "ft:LEGACY15",
                "type": "fingertip",
                "identity": {"side": "left", "firmware": "0.0.152"},
                "usb_path": "1-2",
                "options": {"port": "/dev/fake_ft_15", "side": "left"},
            },
            {
                "id": "ft:OLD11",
                "type": "fingertip",
                "identity": {"side": "right", "firmware": "0.0.114"},
                "usb_path": "1-3",
                "options": {"port": "/dev/fake_ft_11", "side": "right"},
            },
        ],
        "issues": [],
        "endpoints": [],
    }
    dialog = DeviceDiscoveryDialog(scan_function=lambda: report)
    try:
        dialog.start_scan()
        assert pump(app, lambda: dialog.table.rowCount() == 3)

        assert "[建议升级]" not in dialog.source_box.itemText(1)
        assert "[不支持]" not in dialog.source_box.itemText(1)
        assert dialog.table.item(1, 0).checkState() == Qt.Checked  # fingertip 0.0.152 legacy
        assert "[建议升级]" in dialog.table.item(1, 1).text()
        assert dialog.table.item(2, 0).checkState() == Qt.Unchecked  # fingertip 0.0.114 unsupported
        assert "[不支持]" in dialog.table.item(2, 1).text()

        assert dialog.use_button.isEnabled()
        assert "建议升级" in dialog.problem.text() or "升级" in dialog.problem.text()

        dialog.table.item(2, 0).setCheckState(Qt.Checked)
        assert not dialog.use_button.isEnabled()
        assert "0.0.114" in dialog.problem.text() or "过旧" in dialog.problem.text()
    finally:
        dialog.close()


def test_filesystem_gate_uses_profile_destination(app, tmp_path, monkeypatch):
    destination = tmp_path / "custom-raw"
    monkeypatch.setattr(mw, "check_output_dir_filesystem",
                        lambda path: FAT32_BLOCK_MESSAGE if Path(path) == destination else None)
    window = MainWindow(profiles_dir=tmp_path / "none", root=tmp_path / "out")
    try:
        profile = Profile.from_dict({
            "storage": {"format": "raw", "raw_path": str(destination)},
            "devices": [{"type": "sim_source", "name": "ego", "options": {"hz": 30}}],
        })
        window.profile_box.addItem("sim", profile)
        window.profile_box.setCurrentIndex(0)
        window.start_recording()
        assert window.controller.snapshot()["state"] == IDLE
        assert window.result_label.text() == FAT32_BLOCK_MESSAGE
        assert not destination.exists()
    finally:
        window.close()
