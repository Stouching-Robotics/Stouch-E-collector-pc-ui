"""Keep board ELF, stale runtimes and invalid checksums out of the PC archive."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

import build_pc_release as release


@pytest.mark.parametrize("linux_only", [True, False])
def test_pc_sdk_excludes_board_libraries(tmp_path, linux_only):
    source = tmp_path / "source"
    selected = [
        "vendor/libuvc/lib/x86_64/libuvc.so",
        "vendor/serial_reader/bin/x86_64/collector-serial-reader",
        "collector/platforms/board/__init__.py",
    ]
    windows = "vendor/sonix/windows-x86_64/camera.dll"
    unwanted = [
        "vendor/rockchip/file",
        "vendor/allwinner/bsp/lib.so",
        "vendor/other/bsp/h618-aarch64/library",
        "vendor/other/arm64/file",
        "vendor/serial_reader/bin/aarch64/collector-serial-reader",
    ]
    for name in [*selected, windows, *unwanted]:
        p = source / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"file")
    target = tmp_path / "package"
    release._copy_pc_sdk(source, target, linux_only=linux_only)
    for name in selected:
        assert (target / name).is_file()
    assert (target / windows).is_file() == (not linux_only)
    for name in unwanted:
        assert not (target / name).exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux launchers")
@pytest.mark.parametrize("os_release", [None, 'VERSION_CODENAME="unknown"'])
def test_unknown_desktop_keeps_host_library_and_xdg_paths(tmp_path, os_release):
    platform = tmp_path / "os-release"
    if os_release:
        platform.write_text(os_release)
    root = release.SCRIPT_DIR
    script = (root / "offline/environment.sh").read_text().replace("/etc/os-release", '"$TEST_RELEASE"')
    (tmp_path / "environment.sh").write_text(script)
    (tmp_path / "tools").symlink_to(root / "tools")
    (tmp_path / "sdk/collector").mkdir(parents=True)
    (tmp_path / ".runtime/venv/bin").mkdir(parents=True)
    (tmp_path / ".runtime/venv/bin/python").symlink_to(sys.executable)
    command = ('ui_dir="$PWD"; source environment.sh; '
               'test "$XDG_DATA_HOME" = "/user" && test "$LD_LIBRARY_PATH" = "/host"')
    subprocess.run(["bash", "-euc", command], cwd=tmp_path, check=True,
                   env={**os.environ, "TEST_RELEASE": str(platform),
                        "XDG_DATA_HOME": "/user", "LD_LIBRARY_PATH": "/host"})


def test_offline_rejects_mismatched_duplicate(tmp_path):
    sdk = tmp_path / "sdk"
    (sdk / "tools").mkdir(parents=True)
    (sdk / "tools/check_elf.py").write_text("")
    reader = sdk / "vendor/serial_reader/bin/x86_64/collector-serial-reader"
    reader.parent.mkdir(parents=True)
    reader.write_bytes(b"example")
    reader.chmod(0o755)
    primary = sdk / "vendor/libuvc/lib/x86_64/libuvc.so"
    primary.parent.mkdir(parents=True)
    primary.write_bytes(b"new")
    (sdk / "vendor/libuvc/libuvc.so").write_bytes(b"stale")
    with pytest.raises(ValueError, match="libuvc.so files differ"):
        release._check_offline(tmp_path)


def test_release_notes_explain_packages_and_embed_sha256(tmp_path):
    offline = tmp_path / "Collector_PC_UI_v0.3.8_Linux_x86_64_Offline.tar.gz"
    win_offline = tmp_path / "Collector_PC_UI_v0.3.8_Windows_x86_64_Offline.zip"
    linux = tmp_path / "Collector_PC_UI_Release_v0.3.8.tar.gz"
    win = tmp_path / "Collector_PC_UI_Release_v0.3.8.zip"
    for p, content in ((offline, b"offline"), (win_offline, b"winoff"), (linux, b"linux"), (win, b"win")):
        p.write_bytes(content)
    notes = release.render_release_notes(
        version="v0.3.8",
        sdk_version="v0.3.10",
        artifacts=[
            ("offline_tar_gz", offline),
            ("windows_offline_zip", win_offline),
            ("linux_tar_gz", linux),
            ("windows_zip", win),
        ],
    )
    assert "Ubuntu 离线安装包（推荐）" in notes
    assert "Windows 离线安装包（推荐）" in notes
    assert "Linux 轻量包" in notes
    assert "Windows 轻量包" in notes
    assert "Stouch-Collector-SDK v0.3.10" in notes
    assert "http://" not in notes and "https://" not in notes
    assert release._sha256(offline) in notes
    assert release._sha256(win_offline) in notes
    assert release._sha256(linux) in notes
    assert release._sha256(win) in notes
