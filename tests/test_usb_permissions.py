"""Unit tests for one-time Linux USB/serial udev permission setup."""
from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest

from collector_ui import usb_permissions as up


def test_rules_installed_checks_version_marker(tmp_path: Path):
    rules = tmp_path / "99-stouch-collector.rules"
    assert not up.rules_installed(rules)
    rules.write_text("# old rules\n", encoding="utf-8")
    assert not up.rules_installed(rules)
    rules.write_text(f"{up.UDEV_RULES_MARKER}\nSUBSYSTEM==\"tty\"\n", encoding="utf-8")
    assert up.rules_installed(rules)


def test_unprivileged_userns_detection(tmp_path: Path):
    host_map = tmp_path / "host_uid_map"
    host_map.write_text("         0          0 4294967295\n", encoding="ascii")
    assert not up._in_unprivileged_userns(host_map)

    bwrap_map = tmp_path / "bwrap_uid_map"
    bwrap_map.write_text("      1000       1000          1\n", encoding="ascii")
    assert up._in_unprivileged_userns(bwrap_map)


def test_clean_system_env_strips_bundled_runtime_vars():
    dirty = {
        "DISPLAY": ":0",
        "XAUTHORITY": "/tmp/xauth",
        "LD_LIBRARY_PATH": "/opt/offline/.runtime/linux-libs/22.04",
        "PYTHONHOME": "/opt/offline/.runtime/venv",
        "PYTHONPATH": "/opt/offline",
        "QT_PLUGIN_PATH": "/opt/offline/qt",
        "VIRTUAL_ENV": "/opt/offline/.runtime/venv",
        "PATH": "/opt/offline/.runtime/venv/bin:/usr/bin",
    }
    cleaned = up.clean_system_env(dirty)
    assert cleaned["DISPLAY"] == ":0"
    assert cleaned["XAUTHORITY"] == "/tmp/xauth"
    assert cleaned["PATH"].startswith("/usr/local/sbin:/usr/local/bin:")
    for bad in ("LD_LIBRARY_PATH", "PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "VIRTUAL_ENV"):
        assert bad not in cleaned


def test_should_prompt_skips_when_rules_present_or_dismissed_or_offscreen(tmp_path: Path, monkeypatch):
    rules = tmp_path / "99-stouch-collector.rules"
    cfg = tmp_path / "usb_permissions.json"
    monkeypatch.setattr(up.sys, "platform", "linux")
    monkeypatch.delenv("COLLECTOR_SKIP_USB_PERM_PROMPT", raising=False)
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.setattr(up, "can_elevate_with_pkexec", lambda: True)
    monkeypatch.setattr(up, "find_setup_script", lambda: tmp_path / "setup_usb_permissions.sh")
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)

    assert up.should_prompt_on_startup(rules_path=rules, config_path=cfg) is True

    # Offscreen skips
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    assert up.should_prompt_on_startup(rules_path=rules, config_path=cfg) is False
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)

    # Dismissed skips
    up._save_pref({"dismissed_marker": up.UDEV_RULES_MARKER}, cfg)
    assert up.should_prompt_on_startup(rules_path=rules, config_path=cfg) is False

    # Installed skips even without dismiss
    cfg.unlink()
    rules.write_text(up.UDEV_RULES_MARKER + "\n", encoding="utf-8")
    assert up.should_prompt_on_startup(rules_path=rules, config_path=cfg) is False


def test_run_permission_setup_invokes_pkexec_with_clean_env(tmp_path: Path, monkeypatch):
    script = tmp_path / "setup_usb_permissions.sh"
    script.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    monkeypatch.setattr(up.sys, "platform", "linux")
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(up, "_in_unprivileged_userns", lambda: False)
    monkeypatch.setattr(up, "find_pkexec", lambda: "/usr/bin/pkexec")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/some/bundled/libs")

    captured = {}

    def fake_run(cmd, env, capture_output, text, timeout):
        captured["cmd"] = cmd
        captured["env"] = env
        return mock.Mock(returncode=0, stdout="[OK]\n", stderr="")

    with mock.patch.object(up.subprocess, "run", side_effect=fake_run):
        ok, msg = up.run_permission_setup(script_path=script)

    assert ok is True
    assert "立即生效" in msg
    assert captured["cmd"][:3] == ["/usr/bin/pkexec", "/bin/bash", str(script)]
    assert "LD_LIBRARY_PATH" not in captured["env"]


def test_setup_script_syntax_and_contents():
    script = up.find_setup_script()
    assert script is not None and script.is_file()
    text = script.read_text(encoding="utf-8")
    assert up.UDEV_RULES_MARKER in text
    assert 'ENV{ID_USB_INTERFACES}=="*:0e????:*"' in text
    assert 'KERNEL=="ttyACM[0-9]*"' in text
    assert 'KERNEL=="ttyUSB[0-9]*"' in text
    assert 'ATTR{idVendor}=="1d6b"' in text
    assert 'ATTR{idVendor}=="1bcf"' in text
    assert 'ATTR{idVendor}=="0c45"' in text
