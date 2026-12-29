# 采集系统 PC Windows 离线版

适用于 **Windows 10 / 11（64 位 x86_64）**。包内已内置独立 Python 3.12、PySide6/Qt、PyAV/FFmpeg、NumPy、PyArrow、PySerial、PyYAML、comtypes 与采集 SDK，**无需安装 Python、无需联网、解压即用**。

## 使用步骤

1. 将压缩包完整解压到全新目录（保留隐藏目录 `.runtime`，避免覆盖旧版目录）。
2. 首次运行可先双击 `install.bat`（或在终端运行 `run_collector_ui.bat --check`）执行离线自检。
3. 双击 `run_collector_ui.bat` 启动桌面采集界面。
4. 命令行入口：`run_cli.bat devices --json` 查看设备与 USB 拓扑。

## 常见问题

- 若提示缺少 Visual C++ 运行库（一般系统已自带，包内亦附带 `vcruntime140.dll`），可安装微软最新 VC++ 2015–2022 Redistributable (x64)。
- 若首次接入 YCTC 双目相机需要 WinUSB 驱动，请按随附使用手册通过 Zadig 配置。
- 版本与提交信息见 `RELEASE.json`，包内依赖清单见 `.runtime\python-packages.txt`。
