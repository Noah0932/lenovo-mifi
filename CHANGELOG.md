# 更新日志 (Changelog)

本项目遵循语义化版本规范，重要变更记录如下。

## [v1.1.0] - 2026-12-20

### 新增
- **独立开源仓库结构**：将核心 Python 模块与共享 Web 控制台（`mifi_widget.py`、`mifi_panel.py`、`diag_at.py`、`panel_ui/`、`udev/`）置于仓库根目录，Android 伴生工程独立为 `android/` 子目录。
- **GitHub Actions CI**：新增 `core-web`（语法校验、AT 安全护栏与离线 API 自检）与 `android`（单元测试、`assembleRelease` 及 APK 工件上传）双任务流水线。
- **零个人硬编码自动发现**：支持动态枚举 Linux 无线网卡并自动探测随身 WiFi 网关/子网，支持 `LENOVO_MIFI_SSID` 与 `--ssid`；`lpac` 改为按 `LPAC_BIN` → `PATH` → `~/.local/bin/lpac` 自动查找。
- **安装脚本与规则模板**：新增 `install.sh`（支持 `--udev`）与 `requirements.txt`，以及启用 `uaccess` 免 `sudo` 串口权限的 `udev/99-lenovo-unisoc-mifi.rules`。
- **Android 独立客户端 (`android/`, v1.1.0)**：支持 Android 8.0+ Wi-Fi 智能网络绑定（`MiFiNetworkBinder`）、USB OTG `SPRD DIAG` 驱动及纯 Kotlin GSMA SGP.22 ES10c APDU 外置实体 eSIM 管理。
- **演示截图与完整使用说明**：在 `docs/screenshots/` 中提供全模拟数据渲染的高清截图，并在 `README.md` 补充三端功能矩阵与详细上手指引。

### 修复与安全改进
- 优化 `mifi_panel.py --self-test`，兼容无硬件 CI 环境并内置 `validate_safe_at` 拦截校验。
- 移除源码中硬编码的个人路径、热点名称、网卡名称及示例 MAC 地址；前端资源缓存参数更新至 `?v=13`。
- 补充 `GPL-3.0` 开源许可证与完善的 `.gitignore` 规则。

## [v1.0.0] - 2026-12-20

### 新增
- 首次发布面向 **联想紫光展锐（Unisoc `1782:4d27` / `UIS8310` / `Stoneoim V1.6`）** 的 Linux `PySide6` 桌面悬浮小组件与本地 `127.0.0.1:8765` Web 管理控制台。
- 打通 USB `SPRD DIAG` (`if03`, `0x7E/0x68`) 工程隧道：支持 LTE 频段/`EARFCN`/`PCI` 锁定、防 35 秒看门狗自动测速寻优、IPv6 硬件防火墙（`AT+IPFILTER`）、V4/V6 独立 MTU、CPU/主板温度与电压读取、单终端流量统计与限速、以及基于 `lpac` 的外置实体 eSIM 管理。
- 实现 3 路 SIM 卡槽切换与独立禁用保护、64 位大流量配额（规避原厂 32 位 `2 GB` 溢出截断）、原厂隐藏短信收发解锁及原厂 WebUI 一键备份。
