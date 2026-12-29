# Stouch Collector PC UI 更新日志

## [v0.3.12] - 2026-12-24

- 源码通过 Git 子模块引用 [Collector SDK v0.3.15](https://github.com/Stouching-Robotics/Stouch-E-collector-sdk/blob/v0.3.15/CHANGELOG.md)，支持独立 Ego 与单、双 UMI 夹爪的软件同步及三路 IMU 导出。
- 更新设备发现和同步设置，方便核对独立 Ego、夹爪内置双目与时间偏置。
- 支持分别探测和选择录制编码器及预览解码器。可用选项取决于系统、驱动和硬件。
- 修复双目相位接近半帧时录制结果在回放中出现的黑屏闪烁。
