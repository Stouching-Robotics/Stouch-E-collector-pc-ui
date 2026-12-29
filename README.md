![Stouch Collector PC UI 多路预览、录制与同步回放](docs/assets/collector-pc.svg)

# Stouch Collector PC UI

在桌面端预览设备、设置同步方式、录制并回放多路传感器数据。使用 UMI 夹爪时，可以在同一条时间轴上检查双目视频、腕部 RGB、左右触觉图像及开合状态。配套的 Python SDK 与命令行工具支持自动化采集。

[下载 Windows 轻量包](https://github.com/Stouching-Robotics/Stouch-E-collector-pc-ui/releases/download/v0.3.12/Collector_PC_UI_Release_v0.3.12.zip) · [下载 Linux 轻量包](https://github.com/Stouching-Robotics/Stouch-E-collector-pc-ui/releases/download/v0.3.12/Collector_PC_UI_Release_v0.3.12.tar.gz) · [版本与校验值](https://github.com/Stouching-Robotics/Stouch-E-collector-pc-ui/releases/tag/v0.3.12) · [无设备试用](#无设备试用) · [独立 SDK](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk)

| 桌面客户端 | 配套 Python SDK | 平台 | Python |
| --- | --- | --- | --- |
| [v0.3.12](CHANGELOG.md) | [v0.3.15](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/blob/v0.3.15/CHANGELOG.md) | Windows 10 / 11 与 Linux x86_64 | 3.10+ |

## 目录导航

| 目录 | 内容 |
| --- | --- |
| [collector_ui/](collector_ui/) | 设备发现、实时预览、录制控制与同步回放 |
| [sdk/](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/tree/v0.3.15) | 通过 Git 子模块引用的采集 SDK，包含 [Python 接口](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/blob/v0.3.15/collector/sdk.py)、[示例](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/tree/v0.3.15/examples/) 和 [设备配置](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/tree/v0.3.15/profiles/) |
| [docs/](docs/) | [UMI 夹爪中文手册](docs/Stouch-Collector-PC-UI_UMI夹爪使用手册_v0.3.6_CN.pdf) · [English manual](docs/Stouch-Collector-PC-UI_UMI_Gripper_User_Manual_v0.3.6_EN.pdf) |
| [tools/](tools/) · [tests/](tests/) | 系统配置工具和自动化测试 |

## 获取软件

**安装桌面端**　选择上方 Windows 或 Linux 轻量包，解压到可写目录。轻量包包含运行所需的 SDK 文件，无需安装 Git。首次安装需要联网下载 Python 依赖。

**获取源码**　`sdk/` 是 Git 子模块，固定在 [Collector SDK v0.3.15](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/tree/v0.3.15) 的提交 `e64253b`。请确认账号对两个私有仓库均有读取权限。GitHub 的「Download ZIP」不会包含子模块内容。

```bash
git clone --recurse-submodules https://github.com/Stouching-Robotics/Stouch-E-collector-pc-ui.git
cd Stouch-E-collector-pc-ui
```

已有本地仓库时，在仓库根目录执行以下命令。若旧版 `sdk/` 中有自行修改的文件，请先备份。

```bash
git pull --ff-only
git submodule update --init --recursive
git submodule status
```

确认输出包含 `e64253b` 和 `sdk`，再从包含 `install.bat` 和 `install.sh` 的目录运行安装命令。

## 桌面端安装

安装脚本会在 `.runtime/venv` 创建独立环境，并在安装结束时运行自检。

**Windows 10 / 11 · 64 位**

请先确认 `python --version` 显示 Python 3.10 或更高版本。在 PowerShell 中依次运行以下命令，也可以按相同顺序双击两个批处理文件。

```powershell
.\install.bat
.\run_collector_ui.bat
```

**Linux · Ubuntu 桌面**

请先安装 Python 3.10 或更高版本及对应的 `venv` 模块。使用 ZIP 时，先执行 `chmod +x install.sh run_collector_ui.sh run_cli.sh` 恢复脚本执行权限。

```bash
./install.sh
./run_collector_ui.sh
```

已有离线安装包时，可直接参阅 [Windows 离线部署](offline_win/README.md) 或 [Ubuntu 离线部署](offline/README.md)。离线包内含运行环境，需单独准备。

## 首次录制

1. **连接设备。** 在客户端点击「查找设备」，勾选夹爪。每只夹爪应能识别到内置双目、腕部 RGB、左右两路触觉相机和控制器。
2. **选择同步方式。** 未接入独立 Ego 相机时，选择「不使用独立 Ego」和「软件同步」。接入独立 Ego 时，选择对应的相机作为同步源，按下表核对通道数。
3. **试录一段数据。** 选择有足够空间的「保存目录」，点击「开始录制」，缓慢开合夹爪。约 10 秒后点击「停止」，等待写盘和自动检查完成。
4. **检查回放。** 打开「浏览录制…」，选择刚保存的记录，切换至「同步对齐（触发号/时间）」。拖动到夹爪闭合的时刻，核对画面、触觉变化和开合状态。

### 软件同步配置

每只 UMI 提供 5 路数据。左右目合并为一路双目视频，独立 Ego 额外提供一路双目视频。

| 设备组合 | 单夹爪 | 双夹爪 | 对齐基准 |
| --- | ---: | ---: | --- |
| 仅 UMI | 5 路 | 10 路 | 夹爪 1 的内置双目 |
| 独立 Ego + UMI | 6 路 | 11 路 | 独立 Ego 的曝光时间 |

双夹爪使用硬件同步时，需要为两只夹爪指定同一个外部触发源。接线和配置要求见 [SDK 同步指南](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/blob/v0.3.15/README.md#同步方式)。

## 无设备试用

在未连接硬件的电脑上，也可以用模拟主相机和两路模拟腕部相机验证录制与文件校验。以下示例只需要 Python SDK，可在已激活的 Python 虚拟环境中运行。

```bash
python -m pip install -e ./sdk
collector record --profile sdk/profiles/sim_three_cameras.json --seconds 2 --output captures/demo
collector inspect captures/demo
```

录制成功时终端显示 `status=complete`，检查通过时最后一行显示 `PASS`。再次运行请更换输出目录。模拟数据用于验证采集流程，实机同步效果需通过试录确认。

## Python SDK

通过 [`Episode`](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/blob/v0.3.15/collector/sdk.py) 读取上一步的录制结果。下面的示例打印每路数据的包数，以及双目首包的触发编号。

```python
from collector.sdk import Episode

episode = Episode("captures/demo")
for stream, count in episode.manifest["counts"].items():
    print(stream, count)

first = episode.packet("ego/stereo", 0)
print("Trigger ID:", first.trigger_id)
```

[接入实机](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/blob/v0.3.15/README.md#采集真实设备) · [选择输出格式](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/blob/v0.3.15/README.md#数据格式) · [API 参考](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/blob/v0.3.15/README.md#api-参考) · [示例代码](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/tree/v0.3.15/examples/)

## 常见问题

| 现象 | 建议操作 |
| --- | --- |
| 找不到设备 | 关闭占用相机或串口的程序，重新查找。Ubuntu 下可在「查找设备」中选择「配置 USB 权限」。Windows 下请按手册核对双目相机的 WinUSB 驱动。 |
| 双夹爪出现 USB 带宽提醒 | 将两只夹爪分接到不同的 USB 控制器，再试录并检查丢帧情况。 |
| 客户端拒绝向 FAT32 磁盘录制 | 将保存目录切换到支持大文件的本地磁盘。 |
| 启动时自检失败 | Windows 运行 `.\run_collector_ui.bat --check`，Linux 运行 `./run_collector_ui.sh --check`。从第一条错误定位缺失的依赖或驱动。 |

<details>
<summary>构建与部署</summary>

在仓库根目录执行下列命令，可生成 Linux 与 Windows 轻量包。`RELEASE_NOTES.md` 包含文件大小和 SHA-256 校验值。

```bash
python build_pc_release.py --out-dir ./dist/v0.3.12
```

在 Linux x86_64 主机上构建 Ubuntu 离线包时，请准备包含 Python、依赖库、中文字体和许可文件的可迁移运行环境，并安装提供 `readelf` 的 binutils。将下方路径替换为实际目录。

```bash
python3 build_pc_release.py --offline-runtime /path/to/.runtime --out-dir ./dist/v0.3.12
```

配套板端版本为 `v0.3.13` 和 `STOUCH-H618-V0.1.1`。部署前请核对目标硬件与镜像。

</details>
