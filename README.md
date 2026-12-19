# Lenovo MiFi 随身网络

面向 **联想紫光展锐（Unisoc `1782:4d27` / `UIS8310` / `Stoneoim V1.6`）4G 随身 WiFi** 的跨端管理套件，集成了 **Linux 桌面悬浮小组件**、**本地 Web 管理控制台** 与 **独立 Android 客户端（支持 Wi-Fi 与 USB OTG `SPRD DIAG` 直连）**。

## 核心功能

### 1. Linux 桌面小组件 (`PySide6`)
- Apple 极简暗色圆角卡片与迷你胶囊双视图，60 秒三次贝塞尔信号曲线。
- 支持 USB 有线（优先读取串口实时 `RSRP` / `RSRQ` / `PCI`）与纯 Wi-Fi 自动探测（可配合 `--ssid` 或 `LENOVO_MIFI_SSID` 指定热点）。
- 实时展示信号强度、峰值、SINR、频段、电量与充电状态、速率/流量、延迟及 IPv6；支持同网段冲突提示与一键断开无线网卡。
- 系统托盘与右键菜单一键切换 3 路 SIM 卡槽或打开管理面板。

### 2. 本地 Web 管理控制台 (`127.0.0.1:8765`)
- 完整接管原厂后台功能：概览、3 路 SIM 卡槽切换、独立卡槽禁用策略、Wi-Fi 热点设置、终端列表与 MAC 黑名单、移动数据/漫游/制式/APN、DHCP 网关、密码修改、重启/关机。
- 解锁原厂隐藏功能：**短信收发与删除**、**单设备流量统计与限速**、**本地 64 位大流量配额控制**。
- 通过 USB `SPRD DIAG` (`if03`, `0x7E/0x68`) 工程隧道支持：
  - 4G 主服务小区/邻区监控、频段与 `EARFCN`/`PCI` 锁定、防 35 秒看门狗自动多频段测速寻优、`AT^NETSCAN` 扫频。
  - IPv6 硬件端口防火墙（`AT+IPFILTER`）、V4/V6 独立 MTU（`AT+MTU`）、Wi-Fi 国家码、通电自启与深度休眠策略。
  - CPU/主板温度与电池电压（mV）传感器、2.4GHz 信道/AP 隔离/自定义 DNS、原生 USSD 控制台。
  - 外置可写实体 eSIM 管理（基于 `lpac`，支持 EID/剩余空间查看、启停/删除/改备注及 `LPA:1$...` 下载新配置）。
- 一键抓取原厂 WebUI 与配置快照至 `backups/`（本地保留，已被 `.gitignore` 忽略）。

### 3. 独立 Android 客户端 (`Android 8.0+`)
- 内嵌本地 `127.0.0.1` HTTP 服务并复用同一套前端界面，同时支持纯 Wi-Fi 与 USB OTG 直连。
- 内置 `MiFiNetworkBinder` 智能网络绑定（`TRANSPORT_ETHERNET` / 自定义网关 / `192.168.0.x` 优先），避免蜂窝 5G 或双 Wi-Fi 劫持路由器请求。
- 原生 Kotlin 实现 USB OTG `SPRD DIAG` 驱动与 **GSMA SGP.22 ES10c APDU** 客户端，无需 root 即可在外置实体 eSIM 上查看、启停、修改备注及删除配置（`LPA:1$...` 在线下载目前仅在 PC 端通过 `lpac` 提供）。

## 仓库结构

```text
.
├── lenovo-mifi-web/       # PC 桌面小组件、本地 HTTP 服务、USB DIAG 隧道、udev 规则与共享前端 (panel_ui/)
├── lenovo-mifi-android/   # 独立 Android 工程 (Kotlin + 内嵌 HTTP 服务 + USB OTG + 纯 Kotlin ES10c APDU)
├── LICENSE                # GNU General Public License v3.0
└── README.md
```

> **单一前端来源**：`lenovo-mifi-web/panel_ui/` 与 `lenovo-mifi-web/icon.svg` 为桌面端与 Android 端的唯一前端源码。构建 Android 时，Gradle 的 `syncPanelAssets` 任务会自动将其同步到 `app/src/main/assets/panel_ui/`。

## 快速开始

### Linux 桌面小组件与 Web 面板

> `mifi_panel.py`、`diag_at.py` 及 `mifi_widget.py --cli` 仅依赖 Python 3.9+ 标准库；桌面悬浮小组件 GUI 需要 `PySide6`。

```bash
cd lenovo-mifi-web
pip install -r requirements.txt
chmod +x install.sh
./install.sh          # 创建 ~/.local/bin 软链接与桌面图标
./install.sh --udev   # 可选：安装 udev 规则以实现零 sudo USB 串口与 DIAG 访问
```

常用命令：

```bash
lenovo-mifi-widget              # 启动桌面悬浮小组件
lenovo-mifi-widget --cli        # 终端实时监控模式
lenovo-mifi-panel --open        # 启动并在浏览器打开 Web 管理面板 (127.0.0.1:8765)
lenovo-mifi-panel --self-test   # 运行本地 API 与 CSRF 安全校验自检
python3 diag_at.py --self-test  # USB DIAG 工程隧道与 lpac 桥接自检
```

- **可选 `lpac` 配置**：PC 端实体 eSIM 管理会依次从环境变量 `LPAC_BIN`、`PATH`、`~/.local/bin/lpac` 查找可执行文件。
- **自定义热点名**：默认通过网关/子网自动识别随身 WiFi，也可通过 `lenovo-mifi-widget --ssid <SSID>` 或环境变量 `LENOVO_MIFI_SSID` 显式指定。

### 构建 Android APK

环境要求：JDK 17+（推荐 JDK 21）与 Android SDK（`compileSdk 35`）。

```bash
cd lenovo-mifi-android
./gradlew testDebugUnitTest assembleRelease --no-daemon
```

如需使用自己的密钥签署 Release APK，可创建 `lenovo-mifi-android/keystore/signing.properties`（已被 `.gitignore` 忽略，建议 `chmod 600`）：

```properties
storeFile=keystore/your-release.p12
storePassword=your-store-password
keyAlias=your-key-alias
keyPassword=your-key-password
```

未提供该文件时，Gradle 会自动回退到 debug 签名以便直接编译调试。

## 安全、隐私与固件保护

- **严格本地回环与 CSRF 校验**：PC 与 Android 内嵌管理服务均仅监听 `127.0.0.1`，所有 `POST` 变更接口缺少 `X-MiFi-Panel: 1` 请求头将直接返回 `403`。
- **零硬编码敏感信息**：后台密码与自定义网关仅存储在用户本地（PC：`~/.config/lenovo-mifi-widget/state.json`，权限 `0600`；Android：`SharedPreferences`），绝不写入源码或安装包。
- **AT 指令安全白名单**：仅放行标准安全查询与控制指令（`AT` / `ATE0` / `ATE1` / `ATI` / `ATQ0` / `ATV1` 及 `AT+` / `AT^` / `AT*` 白名单子集），硬拦截裸 Hayes 指令、`ATD*`、`AT+SSYS=2/3` 及所有刷写/擦除命令，避免触发基带或 Mocor RTOS 异常。
- **高风险 HTTP 接口禁调**：禁止调用 `datausageclear`、`triffic_clear`、`recovery_system` 等破坏性接口。
- **32 位流量溢出保护**：针对原厂 `settingData` 的 32 位有符号整数上限（约 `2 GB`），大于 `2 GB` 的流量配额改为本机 64 位精确统计与管控，避免触发固件误断网。
- **35 秒无服务看门狗保护**：多频段测速寻优时实时追踪连续无服务次数，必要时临时恢复原始频段并在结束时保证回滚。

## 免责声明

本项目为社区个人开发工具，与联想（Lenovo）或紫光展锐（Unisoc）无官方关联。涉及锁频段、防火墙、MTU 与 eSIM 操作存在硬件/网络中断风险，请充分了解后果后自行使用。

## 开源许可证

本项目基于 [GNU General Public License v3.0 (GPL-3.0)](LICENSE) 开源发布。
