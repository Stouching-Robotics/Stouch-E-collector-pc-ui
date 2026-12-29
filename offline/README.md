# 采集系统 PC 离线版

适用于 Ubuntu 20.04、22.04、24.04 的 x86_64 图形桌面。包内含 Python、Qt、采集 SDK、依赖和中文字体。无需系统 Python、网络、软件安装或管理员权限。

1. 如需核对下载完整性，运行 `sha256sum Collector_PC_UI_*_Offline.tar.gz` 并对照发行说明（`RELEASE_NOTES.md`）中的 SHA-256。
2. 将压缩包完整解压到新目录，保留隐藏的 `.runtime`、文件执行权限和符号链接。避免覆盖旧版目录。
3. 在解压后的程序目录运行 `./run_collector_ui.sh --check`。通过后运行 `./run_collector_ui.sh`。
4. **首次在全新 Ubuntu 电脑运行时**，软件会自动提示一次「配置采集设备 USB / 串口权限」（点击确认并输入一次管理员密码即可写入标准 `udev` 规则并立即生效，以后不再提示；也可手动在终端执行一次 `sudo ./setup_usb_permissions.sh`，或在「查找设备」界面点击「配置 USB 权限」）。
5. 选择可写且空间充足的本地输出目录，正式采集前试录一段并确认检查通过。

`install.sh` 只调用本地自检。命令行入口为 `./run_cli.sh`。使用 Wayland 桌面时建议启用 XWayland。自检会加载相机库，用虚拟串口验证原生 C 进程，启动 Qt 并显示所用平台插件。没有图形会话时使用离屏检查。以上自检均不访问真实相机或手套。

设备空闲时，可运行 `./run_cli.sh devices --json` 读取真实身份和 USB 拓扑。单夹爪要求双目、RGB、左右两路触觉相机和控制器均被识别。若只找到一路触觉相机，先检查夹爪内部连接，再重新查找设备。

如自检失败，请查看第一处错误，并在程序目录运行 `sha256sum -c MANIFEST.sha256`。校验不通过或缺失运行文件时请重新解压原包。缺少图形桌面组件、串口权限或可用空间时需处理对应的系统问题。离线自检不会下载或覆盖文件。

版本和构建提交见 `RELEASE.json`。运行组件和许可信息见 `.runtime/python-packages.txt`、`.runtime/licenses` 及包内 Python 组件的 dist-info 目录。
