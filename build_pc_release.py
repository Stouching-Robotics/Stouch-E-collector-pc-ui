#!/usr/bin/env python3
"""Reproducible release builder for Collector PC UI (Linux & Windows).

Produces self-contained PC application release bundles (collector-ui + headless
collector-sdk without RV1126B board BSP bloat, plus one-click install/run scripts):
  - Standard build:
      1. <out_dir>/<release_name>.tar.gz  (Linux lightweight package)
      2. <out_dir>/<release_name>.zip     (Windows package)
  - Offline build (--offline-runtime):
      1. <out_dir>/<release_name>.tar.gz  (Ubuntu x86_64 all-in-one offline package)
  - Plus <out_dir>/RELEASE_NOTES.md containing package descriptions, changelog,
    and SHA-256 checksums (no loose .sha256 files cluttering the download folder).
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile

from collector_ui import __version__

SCRIPT_DIR = Path(__file__).resolve().parent

SKIP_DIRS = {
    '__pycache__', '.pytest_cache', '.mypy_cache', '.git', '.venv', '.runtime',
    'dist', 'build', 'tests', 'captures', 'tmp',
}
SKIP_SUFFIXES = {'.pyc', '.pyo', '.egg-info'}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _git_head(repo_dir: Path) -> str:
    try:
        return subprocess.check_output(
            ['git', '-C', str(repo_dir), 'rev-parse', 'HEAD'],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return ''


def _git_tag(repo_dir: Path) -> str:
    try:
        return subprocess.check_output(
            ['git', '-C', str(repo_dir), 'describe', '--tags', '--exact-match'],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return ''


def _read_sdk_version(sdk_dir: Path) -> str:
    init_py = sdk_dir / 'collector' / '__init__.py'
    if init_py.is_file():
        match = re.search(
            r"""(?m)^__version__\s*=\s*['"]([^'"]+)['"]""",
            init_py.read_text(encoding='utf-8'),
        )
        if match:
            ver = match.group(1).strip()
            return ver if ver.startswith('v') else f'v{ver}'
    return _git_tag(sdk_dir) or ''


def _read_pinned_sdk_version() -> str:
    pyproject = SCRIPT_DIR / 'pyproject.toml'
    if pyproject.is_file():
        match = re.search(
            r"""collector-sdk\s*==\s*([0-9]+(?:\.[0-9]+)+)""",
            pyproject.read_text(encoding='utf-8'),
        )
        if match:
            return f"v{match.group(1).strip()}"
    return ''


def _resolve_sdk(sdk_dir: Path | None) -> Path:
    if sdk_dir is not None:
        resolved = sdk_dir.resolve()
        if not (resolved / 'collector').is_dir():
            raise FileNotFoundError(f'Invalid --sdk-dir (missing collector/): {resolved}')
        return resolved
    candidate = SCRIPT_DIR / 'sdk'
    if (candidate / 'collector').is_dir():
        return candidate
    raise FileNotFoundError('Could not locate collector-sdk. Run git submodule update --init --recursive or pass --sdk-dir.')


def _copy_pc_sdk(
    src_root: Path,
    dst_root: Path,
    *,
    linux_only: bool = False,
    windows_only: bool = False,
    target_arch: str = 'x86_64',
) -> None:
    """Copy PC-relevant collector-sdk files (exclude RV1126B/H618 board BSP & tests)."""
    dst_root.mkdir(parents=True, exist_ok=True)
    for fn in ('pyproject.toml', 'README.md', 'CHANGELOG.md'):
        p = src_root / fn
        if p.is_file():
            shutil.copy2(p, dst_root / fn)

    def _should_skip(rel_parts: tuple[str, ...], name: str, is_dir: bool) -> bool:
        if name in SKIP_DIRS:
            return True
        if is_dir:
            if rel_parts == ('vendor',) and name in ('rockchip', 'allwinner'):
                return True
            if rel_parts[0] == 'vendor':
                if target_arch == 'aarch64':
                    if rel_parts == ('vendor',) and name == 'sonix':
                        return True
                    if name in ('x86_64', 'linux-x86_64', 'windows-x86_64', 'rv1126b-aarch64', 'h618-aarch64'):
                        return True
                else:
                    if name in ('aarch64', 'arm64', 'rv1126b-aarch64', 'h618-aarch64'):
                        return True
                    if linux_only and name == 'windows-x86_64':
                        return True
                    if windows_only and (
                        (rel_parts == ('vendor',) and name in ('libuvc', 'serial_reader'))
                        or name in ('linux-x86_64', 'x86_64')
                    ):
                        return True
            return False
        if Path(name).suffix.lower() in SKIP_SUFFIXES:
            return True
        if target_arch == 'aarch64' and rel_parts == ('vendor', 'libuvc') and name == 'libuvc.so':
            # Legacy top-level vendor/libuvc/libuvc.so is x86_64; aarch64 loads vendor/libuvc/lib/aarch64/libuvc.so.
            return True
        if windows_only and Path(name).suffix.lower() == '.so':
            return True
        return False

    for top in ('collector', 'vendor', 'profiles', 'calibrations', 'examples', 'tools', 'docs'):
        base = src_root / top
        if not base.is_dir():
            continue
        for root, dirs, files in os.walk(base):
            rel_root = Path(root).relative_to(src_root)
            dirs[:] = sorted(d for d in dirs if not _should_skip(rel_root.parts, d, True))
            out_dir = dst_root / rel_root
            out_dir.mkdir(parents=True, exist_ok=True)
            for fn in sorted(files):
                if _should_skip(rel_root.parts, fn, False):
                    continue
                shutil.copy2(Path(root) / fn, out_dir / fn)


def _write_bundle_readme(dst: Path, release_name: str, version: str) -> None:
    dst.write_text(
        f"""# {release_name}

统一采集系统 PC 端程序发布包（含桌面 PySide6 界面 `collector_ui` 与无头核心库 `collector-sdk`）。

## Linux（Ubuntu 20.04+ / Python 3.10+，需要 venv）

```bash
tar -xzf {release_name}.tar.gz
cd {release_name}
./install.sh          # 自动创建隔离环境 .runtime/venv 并安装依赖与自检
./run_collector_ui.sh # 启动桌面采集界面
```

## Windows（Python 3.10+）

1. 解压 `{release_name}.zip`；
2. 双击或在终端执行 `install.bat` 安装隔离运行环境；
3. 双击 `run_collector_ui.bat` 启动桌面采集界面。

## 命令行与校验

- 环境自检：`./run_collector_ui.sh --check`（Windows：`run_collector_ui.bat --check`）
- 可用 `./run_cli.sh devices --json` 查看设备和 USB 拓扑，Windows 使用 `run_cli.bat devices --json`。
- 文件完整性校验：`sha256sum -c MANIFEST.sha256`

版本：`{version}`
""",
        encoding='utf-8',
    )


UBUNTU_RELEASES = ('20.04', '22.04', '24.04')
FALLBACK_LIBS = ('libusb-1.0.so.0', 'libxkbcommon.so.0', 'libxcb-cursor.so.0')


def _render_aarch64_environment_sh() -> str:
    return """# Sourced by the Linux aarch64 portable launchers, before starting any Python.
runtime_dir="$ui_dir/.runtime"
if [[ "$(uname -s)" != Linux || "$(uname -m)" != aarch64 ]]; then
  echo '本离线包需要 Linux ARM64 (aarch64)，例如 RK3588 Ubuntu/Debian 桌面系统。' >&2
  exit 1
fi
source "$ui_dir/tools/linux_runtime.sh"
libc="$(getconf GNU_LIBC_VERSION 2>/dev/null || true)"
if [[ ! "$libc" =~ ^glibc[[:space:]]+([0-9]+)\\.([0-9]+) ]] ||
   (( BASH_REMATCH[1] < 2 || (BASH_REMATCH[1] == 2 && BASH_REMATCH[2] < 31) )); then
  echo "当前系统 ${libc:-未检测到 glibc}。ARM64 离线包内置 PySide6 6.8.0.2 需要 glibc 2.31 或更高版本（Ubuntu 20.04+ / Debian 11+）。" >&2
  exit 1
fi
os_version=""
if [[ -r /etc/os-release ]]; then
  os_version="$(. /etc/os-release && printf '%s' "${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}")" || os_version=""
fi
case "$os_version" in
  focal) libs=20.04 ;;
  jammy) libs=22.04 ;;
  noble) libs=24.04 ;;
  *) libs=""; echo '未识别 Ubuntu 版本（如 Debian/Armbian），优先使用系统动态库并按需补充缺失依赖。' >&2 ;;
esac
export COLLECTOR_UI_PYTHON="$runtime_dir/venv/bin/python"
export COLLECTOR_SDK_DIR="$ui_dir/sdk"
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONSAFEPATH=1
unset PYTHONHOME PYTHONPATH PYTHONUSERBASE QT_PLUGIN_PATH QT_QPA_PLATFORM_PLUGIN_PATH VIRTUAL_ENV
if [[ -n "$libs" ]]; then
  export LD_LIBRARY_PATH="$runtime_dir/linux-libs/$libs"
fi
# Prefer the installed USB and keyboard/cursor libraries. Only add a directory
# for a missing SONAME, never shadow other libraries from the host.
for file in "$runtime_dir"/linux-libs/fallback/*/*; do
  name="${file##*/}"
  if [[ -f "$file" && ! -e "/lib/aarch64-linux-gnu/$name" && ! -e "/usr/lib/aarch64-linux-gnu/$name" ]]; then
    export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:+${LD_LIBRARY_PATH}:}${file%/*}"
  fi
done
export PATH="$runtime_dir/venv/bin:$PATH"
if [[ ! -x "$COLLECTOR_UI_PYTHON" || ! -d "$COLLECTOR_SDK_DIR/collector" ]]; then
  echo '离线运行文件不完整或没有执行权限，请在 ARM64 Linux 本地磁盘完整解压后再运行。' >&2
  exit 1
fi
"""


def _detect_runtime_python_version(runtime: Path, *, target_arch: str) -> str:
    python = runtime / 'venv/bin/python'
    if target_arch == 'x86_64' or os.uname().machine == target_arch:
        return subprocess.check_output(
            [str(python), '-I', '-B', '--version'], text=True,
        ).strip().split()[-1]
    sources = runtime / 'licenses/sources.txt'
    if sources.is_file():
        m = re.search(r'cpython-([0-9]+\.[0-9]+\.[0-9]+)', sources.read_text(encoding='utf-8'))
        if m:
            return m.group(1)
    for d in sorted((runtime / 'venv/lib').glob('python3.*')):
        if d.is_dir():
            return d.name.removeprefix('python')
    return '3.11'


def _prepare_offline(stage: Path, src_runtime: Path, *, target_arch: str = 'x86_64') -> str:
    """Copy a relocatable Python runtime without modifying the input package."""
    runtime = stage / '.runtime'
    shutil.copytree(
        src_runtime, runtime, symlinks=True,
        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyo'),
    )
    runtime_resolved = runtime.resolve()
    for link in runtime.rglob('*'):
        if link.is_symlink() and (link.readlink().is_absolute() or not link.exists()
                                  or not link.resolve().is_relative_to(runtime_resolved)):
            raise ValueError(f'Non-portable runtime link: {link}')
    template = SCRIPT_DIR / 'offline'
    for name in ('run_collector_ui.sh', 'install.sh', 'run_cli.sh', 'README.md'):
        shutil.copy2(template / name, stage / name)
    (runtime / 'environment.sh').unlink(missing_ok=True)
    if target_arch == 'aarch64':
        (runtime / 'environment.sh').write_text(_render_aarch64_environment_sh(), encoding='utf-8')
        readme_text = (stage / 'README.md').read_text(encoding='utf-8')
        readme_text = readme_text.replace(
            '适用于 Ubuntu 20.04、22.04、24.04 的 x86_64 图形桌面。',
            '适用于 RK3588 等 ARM64（aarch64）Linux 图形桌面（Ubuntu 20.04 / 22.04 / 24.04 及 Debian 11+，内置 PySide6 6.8.0.2）。',
        )
        (stage / 'README.md').write_text(readme_text, encoding='utf-8')
    else:
        shutil.copy2(template / 'environment.sh', runtime / 'environment.sh')

    # Some Jammy/Noble builds require newer glibc. Prefer the host's copy,
    # and keep one Focal-compatible fallback per SONAME for minimal desktops.
    libs = runtime / 'linux-libs'
    for name in FALLBACK_LIBS:
        target = libs / 'fallback' / name / name
        source = libs / '20.04' / name
        if source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        if not target.is_file():
            raise FileNotFoundError(f'Missing portable library: {name}')
        for version in UBUNTU_RELEASES:
            (libs / version / name).unlink(missing_ok=True)

    return _detect_runtime_python_version(runtime, target_arch=target_arch)


def _check_offline(stage: Path, *, target_arch: str = 'x86_64') -> None:
    # Reuse the exact ABI checks shipped with the selected SDK, including executables.
    tools = runpy.run_path(str(stage / 'sdk/tools/check_elf.py'))
    vendor = stage / 'sdk/vendor'
    if target_arch == 'aarch64':
        reader = vendor / 'serial_reader/bin/aarch64/collector-serial-reader'
        primary = vendor / 'libuvc/lib/aarch64/libuvc.so'
        nori = vendor / 'nori/lib/aarch64/libNori_Xvision_Std.so'
        if not os.access(reader, os.X_OK):
            raise PermissionError(f'Missing or non-executable serial reader: {reader}')
        required = {reader, primary, nori}
        ceiling = (2, 31)
    else:
        reader = vendor / 'serial_reader/bin/x86_64/collector-serial-reader'
        primary = vendor / 'libuvc/lib/x86_64/libuvc.so'
        legacy = vendor / 'libuvc/libuvc.so'
        if not os.access(reader, os.X_OK):
            raise PermissionError(f'Missing or non-executable serial reader: {reader}')
        if _sha256(primary) != _sha256(legacy):
            raise ValueError('The two x86_64 libuvc.so files differ')
        required = {reader, primary, legacy}
        ceiling = (2, 28)
    count = 0
    for path, arch in tools['scan'](stage):
        if arch != target_arch:
            raise ValueError(f'Unexpected ELF architecture {arch} (expected {target_arch}): {path}')
        tools['check'](path, arch, ceiling=ceiling)
        required.discard(path)
        count += 1
    if required:
        raise ValueError(f'Missing required {target_arch} ELF files: {sorted(required)}')
    print(f'[CHECK] {count} {target_arch} ELF files passed the SDK ABI checks (GLIBC <= {ceiling[0]}.{ceiling[1]})')


def _prepare_windows_offline(stage: Path, src_runtime: Path) -> str:
    """Copy a relocatable Windows x86_64 Python runtime + site-packages."""
    runtime = stage / '.runtime'
    shutil.copytree(
        src_runtime, runtime, symlinks=False,
        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyo'),
    )
    template = SCRIPT_DIR / 'offline_win'
    for name in ('run_collector_ui.bat', 'install.bat', 'run_cli.bat', 'README.md'):
        src = template / name
        dst = stage / name
        if name.endswith('.bat'):
            text = src.read_text(encoding='utf-8').replace('\r\n', '\n').replace('\n', '\r\n')
            dst.write_bytes(text.encode('utf-8'))
        else:
            shutil.copy2(src, dst)
    py_root = runtime / 'python'
    site = py_root / 'Lib' / 'site-packages'
    required = [
        py_root / 'python.exe',
        py_root / 'python312.dll',
        site / 'PySide6' / 'QtCore.pyd',
        site / 'PySide6' / 'plugins' / 'platforms' / 'qwindows.dll',
        site / 'shiboken6' / 'Shiboken.pyd',
        site / 'av' / '_core.pyd',
        site / 'numpy' / '__init__.py',
        site / 'pyarrow' / '__init__.py',
        site / 'serial' / '__init__.py',
        site / 'yaml' / '__init__.py',
        site / 'comtypes' / '__init__.py',
        site / 'usb' / 'core.py',
        site / 'libusb_package' / '__init__.py',
        site / 'libusb_package' / 'libusb-1.0.dll',
        site / 'importlib_resources' / '__init__.py',
        stage / 'sdk' / 'vendor' / 'sonix' / 'windows-x86_64' / 'SonixCamera.dll',
        stage / 'sdk' / 'vendor' / 'nori' / 'lib' / 'windows-x86_64' / 'Nori_Xvision_API_x64.dll',
    ]
    missing = [str(p.relative_to(stage)) for p in required if not p.is_file()]
    if missing:
        raise FileNotFoundError(f'Missing required Windows offline runtime files: {missing}')
    print(f'[CHECK] Verified {len(required)} required Windows offline runtime & vendor files')
    return '3.12'


def build(
    out_dir: Path,
    release_name: str,
    *,
    version: str,
    sdk_dir: Path | None = None,
    offline_runtime: Path | None = None,
    windows_offline_runtime: Path | None = None,
    target_arch: str = 'x86_64',
    write_sha256_files: bool = False,
) -> dict[str, Path]:
    if offline_runtime and windows_offline_runtime:
        raise ValueError('Specify at most one of offline_runtime or windows_offline_runtime')
    if target_arch not in ('x86_64', 'aarch64'):
        raise ValueError(f'Unsupported target_arch: {target_arch}')
    if windows_offline_runtime and target_arch != 'x86_64':
        raise ValueError('Windows offline runtime only supports x86_64')
    if not release_name or Path(release_name).name != release_name or release_name in {'.', '..'}:
        raise ValueError('Release name must be a single directory name')
    out_dir.mkdir(parents=True, exist_ok=True)
    resolved_sdk = _resolve_sdk(sdk_dir)
    pinned_sdk = _read_pinned_sdk_version()
    actual_sdk = _read_sdk_version(resolved_sdk)
    if pinned_sdk and actual_sdk and pinned_sdk != actual_sdk:
        raise ValueError(
            f'SDK version mismatch: pyproject.toml pins collector-sdk=={pinned_sdk.lstrip("v")}, '
            f'but resolved SDK ({resolved_sdk}) is {actual_sdk}. '
            'Update the bundled SDK or pass --sdk-dir pointing to the matching SDK.'
        )

    with tempfile.TemporaryDirectory(prefix='collector_pc_pkg_') as tmp:
        stage = Path(tmp) / release_name
        stage.mkdir(parents=True, exist_ok=True)

        # 1. Copy PC UI package & tools
        shutil.copytree(
            SCRIPT_DIR / 'collector_ui',
            stage / 'collector_ui',
            ignore=lambda _d, names: [n for n in names if n in SKIP_DIRS or Path(n).suffix in SKIP_SUFFIXES],
        )
        if (SCRIPT_DIR / 'tools').is_dir() and not windows_offline_runtime:
            shutil.copytree(
                SCRIPT_DIR / 'tools',
                stage / 'tools',
                ignore=lambda _d, names: [n for n in names if n in SKIP_DIRS or Path(n).suffix in SKIP_SUFFIXES],
            )
            perm_src = SCRIPT_DIR / 'tools' / 'setup_usb_permissions.sh'
            if perm_src.is_file():
                perm_dst = stage / 'setup_usb_permissions.sh'
                shutil.copy2(perm_src, perm_dst)
                os.chmod(perm_dst, 0o755)
                os.chmod(stage / 'tools' / 'setup_usb_permissions.sh', 0o755)
        for fn in (
            'pyproject.toml', 'constraints-linux.txt',
            'install.sh', 'install.bat',
            'run_collector_ui.sh', 'run_collector_ui.bat',
            'run_cli.sh', 'run_cli.bat',
        ):
            if offline_runtime and fn.endswith('.bat'):
                continue
            if windows_offline_runtime and (fn.endswith('.sh') or fn == 'constraints-linux.txt'):
                continue
            src = SCRIPT_DIR / fn
            if src.is_file():
                dst = stage / fn
                shutil.copy2(src, dst)
                if fn.endswith('.sh'):
                    os.chmod(dst, 0o755)

        # 2. Bundle PC-relevant collector-sdk into stage/sdk
        _copy_pc_sdk(
            resolved_sdk,
            stage / 'sdk',
            linux_only=bool(offline_runtime) or target_arch == 'aarch64',
            windows_only=bool(windows_offline_runtime),
            target_arch=target_arch,
        )

        # 3. Bundle README, RELEASE.json, MANIFEST.sha256
        sdk_module = (resolved_sdk / 'collector/__init__.py').read_text(encoding='utf-8')
        match = re.search(r"""(?m)^__version__\s*=\s*['"]([^'"]+)['"]""", sdk_module)
        meta = {
            'name': 'Collector PC UI Release Bundle',
            'release': release_name,
            'version': version,
            'platforms': ['linux-aarch64'] if target_arch == 'aarch64' else ['linux-x86_64', 'windows-x86_64'],
            'built_at': datetime.now().isoformat(timespec='seconds'),
            'ui_commit': _git_head(SCRIPT_DIR),
            'sdk_commit': _git_head(resolved_sdk) if (resolved_sdk / '.git').exists() else '',
            'sdk_tag': _git_tag(resolved_sdk) if (resolved_sdk / '.git').exists() else '',
            'sdk_version': f'v{match[1]}' if match else '',
        }
        if offline_runtime:
            python = _prepare_offline(stage, offline_runtime, target_arch=target_arch)
            _check_offline(stage, target_arch=target_arch)
            meta.update(platforms=[f'linux-{target_arch}'], distribution='offline', python=python,
                        ubuntu=list(UBUNTU_RELEASES))
        elif windows_offline_runtime:
            python = _prepare_windows_offline(stage, windows_offline_runtime)
            meta.update(platforms=['windows-x86_64'], distribution='offline', python=python)
        else:
            _write_bundle_readme(stage / 'README.md', release_name, version)
        (stage / 'RELEASE.json').write_text(json.dumps(meta, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')

        manifest_lines = []
        for root, dirs, files in os.walk(stage):
            dirs.sort()
            for fn in sorted(files):
                p = Path(root) / fn
                rel = p.relative_to(stage).as_posix()
                if rel == 'MANIFEST.sha256':
                    continue
                manifest_lines.append(f'{_sha256(p)}  {rel}')
        (stage / 'MANIFEST.sha256').write_text('\n'.join(manifest_lines) + '\n', encoding='utf-8', newline='\n')

        # 4. Create Linux .tar.gz (skip for Windows offline build)
        tar_path = out_dir / f'{release_name}.tar.gz'
        tar_sha = out_dir / f'{release_name}.tar.gz.sha256'
        if not windows_offline_runtime:
            with tarfile.open(tar_path, 'w:gz', compresslevel=6) as tf:
                def linux_mode(entry: tarfile.TarInfo) -> tarfile.TarInfo:
                    # Windows checkouts do not retain the Git executable bit.
                    if entry.isfile() and (entry.name.endswith('.sh') or
                                           entry.name.endswith('/collector-serial-reader')):
                        entry.mode = 0o755
                    return entry

                tf.add(stage, arcname=release_name, filter=linux_mode)
            if write_sha256_files:
                tar_sha.write_text(f'{_sha256(tar_path)}  {tar_path.name}\n', encoding='utf-8')
            else:
                tar_sha.unlink(missing_ok=True)

        if offline_runtime:
            out: dict[str, Path] = {'tar_gz': tar_path}
            if write_sha256_files:
                out['tar_sha'] = tar_sha
            return out

        # 5. Create Windows .zip
        zip_path = out_dir / f'{release_name}.zip'
        with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for root, dirs, files in os.walk(stage):
                dirs.sort()
                for fn in sorted(files):
                    p = Path(root) / fn
                    arc = (Path(release_name) / p.relative_to(stage)).as_posix()
                    zf.write(p, arcname=arc)
        zip_sha = out_dir / f'{release_name}.zip.sha256'
        if write_sha256_files:
            zip_sha.write_text(f'{_sha256(zip_path)}  {zip_path.name}\n', encoding='utf-8')
        else:
            zip_sha.unlink(missing_ok=True)

        if windows_offline_runtime:
            out = {'zip': zip_path}
            if write_sha256_files:
                out['zip_sha'] = zip_sha
            return out

        out = {
            'tar_gz': tar_path,
            'zip': zip_path,
        }
        if write_sha256_files:
            out['tar_sha'] = tar_sha
            out['zip_sha'] = zip_sha
        return out


def _extract_changelog_section(changelog_path: Path, tag_name: str) -> str:
    if not changelog_path.is_file():
        return ''
    text = changelog_path.read_text(encoding='utf-8')
    target = tag_name.strip()
    alt = target.lstrip('v')
    lines = text.splitlines()
    collecting = False
    buf: list[str] = []
    for line in lines:
        if line.startswith('## '):
            if collecting:
                break
            if f'[{target}]' in line or f'[{alt}]' in line:
                collecting = True
            continue
        if collecting:
            buf.append(line)
    return '\n'.join(buf).strip()


def _format_size(path: Path) -> str:
    size = path.stat().st_size
    if size >= 1024 * 1024:
        return f'{size / (1024 * 1024):.2f} MiB'
    return f'{size / 1024:.1f} KiB'


def _describe_artifact(kind: str, path: Path) -> tuple[str, str, str]:
    if kind == 'offline_tar_gz':
        return (
            'Ubuntu 离线安装包（推荐）',
            'Ubuntu 20.04 / 22.04 / 24.04（x86_64）',
            '自带 Python / Qt / PyAV / FFmpeg 完整运行环境，**无需联网、无需配环境，解压即用**（发给 Ubuntu 客户/产线选这个）',
        )
    if kind == 'offline_aarch64_tar_gz':
        return (
            'Linux ARM64 离线安装包（RK3588）',
            'Ubuntu 20.04 / 22.04 / 24.04 & Debian 11+（aarch64）',
            '自带 ARM64 Python 3.11 / PySide6 6.8.0.2 / PyAV / NumPy / PyArrow 完整运行环境，**无需联网、解压即用**（发给 RK3588 等 ARM64 开发板选这个）',
        )
    if kind == 'windows_offline_zip':
        return (
            'Windows 离线安装包（推荐）',
            'Windows 10 / 11（64 位 x86_64）',
            '自带 Python 3.12 / Qt / PyAV / NumPy / PyArrow 完整运行环境，**无需安装 Python、无需联网，解压双击 `run_collector_ui.bat` 即用**（发给 Windows 客户/产线选这个）',
        )
    if kind == 'linux_tar_gz':
        return (
            'Linux 轻量包',
            'Ubuntu 20.04+（需已有 Python 3.10+ 或联网）',
            '仅含界面源码与 SDK，不含运行环境，体积小；适合开发机更新或联网执行 `./install.sh`',
        )
    return (
        'Windows 轻量包',
        'Windows 10 / 11（需已有 Python 3.10+ 且联网）',
        '仅含界面源码与 SDK，体积小；解压后运行 `install.bat` 联网安装依赖，再运行 `run_collector_ui.bat` 启动',
    )


def render_release_notes(
    *,
    version: str,
    sdk_version: str,
    artifacts: list[tuple[str, Path]],
    changelog_path: Path | None = None,
) -> str:
    notes = _extract_changelog_section(changelog_path or (SCRIPT_DIR / 'CHANGELOG.md'), version)
    sdk_info = f'随包提供 `Stouch-Collector-SDK {sdk_version}`。\n\n' if sdk_version else ''

    pkg_rows = []
    sha_rows = []
    kinds_present = set()
    for kind, path in artifacts:
        if not path.is_file():
            continue
        kinds_present.add(kind)
        title, platform, usage = _describe_artifact(kind, path)
        size_str = _format_size(path)
        pkg_rows.append(f'| `{path.name}` | **{title}** | {size_str} | {platform} | {usage} |')
        sha_rows.append(f'| `{path.name}` | {size_str} | `{_sha256(path)}` |')

    pkg_table = (
        '### 发行包说明（按场景选用）\n\n'
        '| 文件名 | 类型 | 大小 | 适用系统 | 说明 |\n'
        '| :--- | :--- | :--- | :--- | :--- |\n'
        + '\n'.join(pkg_rows)
        + '\n\n'
        if pkg_rows
        else ''
    )

    quick_lines = []
    if 'offline_tar_gz' in kinds_present:
        quick_lines.append('- **Ubuntu 离线安装包**：解压后直接运行 `./run_collector_ui.sh --check` 自检，通过后运行 `./run_collector_ui.sh` 启动。')
    if 'offline_aarch64_tar_gz' in kinds_present:
        quick_lines.append('- **Linux ARM64 离线安装包（RK3588）**：拷到开发板本地磁盘解压后，运行 `./run_collector_ui.sh --check` 自检，通过后运行 `./run_collector_ui.sh` 启动。')
    if 'windows_offline_zip' in kinds_present:
        quick_lines.append('- **Windows 离线安装包**：解压后双击 `run_collector_ui.bat` 直接启动（可先双击 `install.bat` 跑离线自检）。')
    if 'linux_tar_gz' in kinds_present:
        quick_lines.append('- **Linux 轻量包**：解压后执行 `./install.sh` 安装依赖，再运行 `./run_collector_ui.sh` 启动。')
    if 'windows_zip' in kinds_present:
        quick_lines.append('- **Windows 轻量包**：解压后双击 `install.bat` 联网安装依赖，再双击 `run_collector_ui.bat` 启动。')
    quick_block = ('### 快速使用\n\n' + '\n'.join(quick_lines) + '\n\n') if quick_lines else ''

    notes_block = f'### 更新内容\n\n{notes}\n\n' if notes else ''
    sha_block = (
        '### 文件完整性校验（SHA-256）\n\n'
        '为保持发行下载目录整洁，本版本不再单独附带 `.sha256` 文件；如需核对下载完整性，请对照下表或解压后执行 `sha256sum -c MANIFEST.sha256`：\n\n'
        '| 文件名 | 大小 | SHA-256 |\n'
        '| :--- | :--- | :--- |\n'
        + '\n'.join(sha_rows)
        + '\n'
        if sha_rows
        else ''
    )

    return (
        f'## Collector PC UI {version}\n\n'
        f'{sdk_info}'
        f'{pkg_table}'
        f'{notes_block}'
        f'{quick_block}'
        f'{sha_block}'
    )


def _collect_release_artifacts(
    out_dir: Path,
    version: str,
    outputs: dict[str, Path],
    *,
    is_offline: bool,
    is_windows_offline: bool = False,
    target_arch: str = 'x86_64',
    offline_bundle: Path | None = None,
    windows_offline_bundle: Path | None = None,
) -> list[tuple[str, Path]]:
    found: dict[str, Path] = {}
    default_offline = out_dir / f'Collector_PC_UI_{version}_Linux_x86_64_Offline.tar.gz'
    default_offline_arm64 = out_dir / f'Collector_PC_UI_{version}_Linux_aarch64_Offline.tar.gz'
    default_win_offline = out_dir / f'Collector_PC_UI_{version}_Windows_x86_64_Offline.zip'
    default_linux = out_dir / f'Collector_PC_UI_Release_{version}.tar.gz'
    default_win = out_dir / f'Collector_PC_UI_Release_{version}.zip'
    if offline_bundle and offline_bundle.is_file():
        found['offline_tar_gz'] = offline_bundle
    elif default_offline.is_file():
        found['offline_tar_gz'] = default_offline
    if default_offline_arm64.is_file():
        found['offline_aarch64_tar_gz'] = default_offline_arm64
    if windows_offline_bundle and windows_offline_bundle.is_file():
        found['windows_offline_zip'] = windows_offline_bundle
    elif default_win_offline.is_file():
        found['windows_offline_zip'] = default_win_offline
    if default_linux.is_file():
        found['linux_tar_gz'] = default_linux
    if default_win.is_file():
        found['windows_zip'] = default_win
    if is_offline and 'tar_gz' in outputs:
        found['offline_aarch64_tar_gz' if target_arch == 'aarch64' else 'offline_tar_gz'] = outputs['tar_gz']
    elif is_windows_offline and 'zip' in outputs:
        found['windows_offline_zip'] = outputs['zip']
    else:
        if 'tar_gz' in outputs:
            found['linux_tar_gz'] = outputs['tar_gz']
        if 'zip' in outputs:
            found['windows_zip'] = outputs['zip']
    order = ('offline_tar_gz', 'offline_aarch64_tar_gz', 'windows_offline_zip', 'linux_tar_gz', 'windows_zip')
    return [(k, found[k]) for k in order if k in found]


def main() -> int:
    parser = argparse.ArgumentParser(description='Build Collector PC UI application release bundle')
    parser.add_argument('--out-dir', type=Path, default=SCRIPT_DIR / 'dist')
    parser.add_argument('--version', default=f'v{__version__}')
    parser.add_argument('--name', default=None, help='Release archive base name')
    parser.add_argument('--sdk-dir', type=Path, default=None, help='Override collector-sdk path')
    parser.add_argument('--arch', choices=('x86_64', 'aarch64'), default='x86_64',
                        help='Target Linux architecture (default: x86_64)')
    parser.add_argument('--offline-runtime', type=Path,
                        help='Bundle a relocatable Linux .runtime directory (tar.gz only)')
    parser.add_argument('--windows-offline-runtime', type=Path,
                        help='Bundle a relocatable Windows x86_64 .runtime directory (zip only)')
    parser.add_argument('--offline-bundle', type=Path, default=None,
                        help='Include an existing Linux x86_64 offline .tar.gz in RELEASE_NOTES.md')
    parser.add_argument('--windows-offline-bundle', type=Path, default=None,
                        help='Include an existing Windows x86_64 offline .zip in RELEASE_NOTES.md')
    parser.add_argument('--write-sha256-files', action='store_true',
                        help='Also write separate .sha256 sidecar files next to archives (off by default)')
    args = parser.parse_args()

    if args.offline_runtime and args.windows_offline_runtime:
        parser.error('Specify at most one of --offline-runtime or --windows-offline-runtime')
    if args.name:
        release_name = args.name
    elif args.offline_runtime:
        release_name = f'Collector_PC_UI_{args.version}_Linux_{args.arch}_Offline'
    elif args.windows_offline_runtime:
        release_name = f'Collector_PC_UI_{args.version}_Windows_x86_64_Offline'
    else:
        release_name = f'Collector_PC_UI_Release_{args.version}'
    outputs = build(
        args.out_dir,
        release_name,
        version=args.version,
        sdk_dir=args.sdk_dir,
        offline_runtime=args.offline_runtime,
        windows_offline_runtime=args.windows_offline_runtime,
        target_arch=args.arch,
        write_sha256_files=args.write_sha256_files,
    )
    for key, path in outputs.items():
        print(f'[BUILT] {key:8s}: {path} ({path.stat().st_size / (1024 * 1024):.2f} MiB)')

    resolved_sdk = _resolve_sdk(args.sdk_dir)
    sdk_version = _read_sdk_version(resolved_sdk)
    artifacts = _collect_release_artifacts(
        args.out_dir,
        args.version,
        outputs,
        is_offline=bool(args.offline_runtime),
        is_windows_offline=bool(args.windows_offline_runtime),
        target_arch=args.arch,
        offline_bundle=args.offline_bundle,
        windows_offline_bundle=args.windows_offline_bundle,
    )
    desc = render_release_notes(
        version=args.version,
        sdk_version=sdk_version,
        artifacts=artifacts,
    )
    notes_path = args.out_dir / 'RELEASE_NOTES.md'
    notes_path.write_text(desc, encoding='utf-8')
    print(f'[NOTES] release : {notes_path}')

    return 0


if __name__ == '__main__':
    raise SystemExit(main())
