# Lenovo MiFi 随身网络

[![CI](https://github.com/Noah0932/lenovo-mifi/actions/workflows/ci.yml/badge.svg)](https://github.com/Noah0932/lenovo-mifi/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Noah0932/lenovo-mifi?label=Release)](https://github.com/Noah0932/lenovo-mifi/releases/latest)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg)](LICENSE)

面向 **联想紫光展锐（Unisoc `1782:4d27` / `UIS8310` / `Stoneoim V1.6`）4G 随身 WiFi** 的开源管理工具集。仓库根目录为**核心模块与共享 Web 管理控制台**（以及 Linux `PySide6` 桌面小组件），附加的独立 **Android 客户端**位于 [`android/`](android/) 子目录。

> 📥 **Android 客户端下载**：前往 **[Releases](https://github.com/Noah0932/lenovo-mifi/releases)** 下载最新已签名安装包 `随身网络-v1.1.0.apk`（支持 Android 8.0+，免 Root）。

---

## 界面预览

> 以下截图均使用模拟演示数据渲染，不含任何真实设备信息。

### Web 管理控制台（概览 & 锁频与基站）
![Web 管理控制台 - 概览](docs/screenshots/web-overview-dark.png)
![Web 管理控制台 - 锁频与基站](docs/screenshots/web-rf-engineering.png)

### 移动端界面 / Android 客户端（深浅色模式与实体 eSIM 管理）
![Android 与移动端界面预览](docs/screenshots/mobile-esim-showcase.png)

### Linux 桌面悬浮小组件（完整卡片 & 迷你胶囊）
![Linux 桌面悬浮小组件](docs/screenshots/desktop-widget.png)

---

## 适配硬件与三端功能矩阵

- **已验证硬件**：联想紫光展锐 4G 随身 WiFi（USB VID:PID `1782:4d27`、`UIS8310` / `Mocor RTOS`、固件 `Stoneoim V1.6`）。

| 功能 | Linux 桌面小组件 | 本地 Web 控制台 | Android 客户端 (`android/`) |
| :--- | :---: | :---: | :---: |
| 信号 (`RSRP`/`SINR`/`Band`)/电量/速率/流量实时监控 | ✅ Wi-Fi / USB | ✅ Wi-Fi / USB | ✅ Wi-Fi / OTG |
| 同网段冲突提示 & 一键断开无线网卡 | ✅ USB + Wi-Fi | — | — |
| 3 路 SIM 卡槽切换 & 独立禁用防误跳 | ✅ 托盘菜单 | ✅ Wi-Fi / USB | ✅ Wi-Fi / OTG |
| Wi-Fi 热点设置 / 终端列表 / MAC 黑名单 | — | ✅ Wi-Fi / USB | ✅ Wi-Fi / OTG |
| 移动数据 / 漫游 / 制式 / APN / DHCP 网关 | — | ✅ Wi-Fi / USB | ✅ Wi-Fi / OTG |
| 解锁原厂隐藏短信收发与删除 | — | ✅ Wi-Fi / USB | ✅ Wi-Fi / OTG |
| 本地 64 位大流量配额（防原厂 2GB 溢出误断网） | — | ✅ Wi-Fi / USB | ✅ Wi-Fi / OTG |
| CPU/主板温度、电池电压 (mV)、主小区/邻区 | ✅ USB | ✅ USB DIAG | ✅ USB OTG |
| LTE 锁频段 / 锁 `EARFCN` & `PCI` / 扫频 | — | ✅ USB DIAG | ✅ USB OTG |
| 防 35s 看门狗一键多频段自动测速寻优 | — | ✅ USB DIAG | ✅ USB OTG |
| IPv6 硬件防火墙 (`AT+IPFILTER`) / 独立 MTU / 国家码 | — | ✅ USB DIAG | ✅ USB OTG |
| 单终端流量统计 & 独立上下行限速 | — | ✅ USB DIAG | ✅ USB OTG |
| 2.4GHz 信道 / AP 隔离 / 自定义 DNS / USSD | — | ✅ USB DIAG | ✅ USB OTG |
| 外置实体 eSIM 查看 / 启停 / 改备注 / 删除 | — | ✅ USB + `lpac` | ✅ OTG (纯 Kotlin APDU) |
| 外置实体 eSIM 在线下载 (`LPA:1$...`) | — | ✅ USB + `lpac` | 仅限 PC 端 |
| 原厂 WebUI 与配置快照一键备份 | — | ✅ Wi-Fi / USB | ✅ Wi-Fi / OTG（支持分享） |

---

## 详细使用说明

### 一、Android 客户端使用说明

1. **下载安装**：在 [Releases](https://github.com/Noah0932/lenovo-mifi/releases) 下载 `随身网络-v1.1.0.apk` 并安装（Android 8.0+）。
2. **纯 Wi-Fi 模式（免插线）**：
   - 将手机连接随身 WiFi 热点，打开「随身网络」。
   - 首次进入若需修改配置或切卡，按弹窗提示输入随身 WiFi 后台密码（默认留空网关会自动识别）。
   - App 内置 `MiFiNetworkBinder` 智能网络绑定，即使同时开启手机 5G 或双 Wi-Fi，也会优先把 `192.168.0.1` 请求锁定到随身 WiFi 所在网卡，避免串网失败。
3. **USB OTG 工程模式**：
   - 用数据线通过 OTG 将随身 WiFi 连接到手机，在弹出的系统权限框中点击允许访问 USB 设备。
   - 授权后自动解锁温度/电压传感器、LTE 锁频与基站列表、自动测速寻优、IPv6 硬件防火墙、单设备限速及**外置实体 eSIM 免拔卡管理**。
   - 切换至「实体 eSIM」页并切到外置卡槽后，即可直接通过纯 Kotlin GSMA SGP.22 ES10c APDU 读取 EID 与剩余空间、启停、修改备注或删除套餐。
   - 注意：通过 `LPA:1$...` 激活码在线**下载**新 eSIM 套餐目前仅在 PC 端通过 `lpac` 提供。

### 二、Linux 桌面小组件使用说明

> `mifi_panel.py`、`diag_at.py` 及 `mifi_widget.py --cli` 仅依赖 Python 3.9+ 标准库；桌面悬浮小组件 GUI 需要 `PySide6`。

1. **安装依赖与快捷命令**：
   ```bash
   pip install -r requirements.txt
   chmod +x install.sh
   ./install.sh          # 在 ~/.local/bin 创建 lenovo-mifi-widget / lenovo-mifi-panel 并安装桌面图标
   ./install.sh --udev   # 可选：安装 udev 规则（含 uaccess），实现免 sudo 访问 USB 串口与 DIAG
   ```
2. **启动方式**：
   ```bash
   lenovo-mifi-widget              # 启动桌面悬浮小组件（自动拉起 127.0.0.1:8765 面板服务）
   lenovo-mifi-widget --mini       # 直接以迷你胶囊视图启动
   lenovo-mifi-widget --cli        # 终端实时监控模式（Ctrl+C 退出）
   lenovo-mifi-widget --panel      # 启动并在浏览器打开 Web 管理控制台
   lenovo-mifi-widget --switch-sim 2 # 命令行切换卡槽（0=移动eSIM1, 1=CMHK eSIM2, 2=外置卡）
   ```
   - 默认自动枚举无线网卡并识别随身 WiFi 热点/网关；如需显式指定热点名，可传入 `--ssid <SSID>` 或设置环境变量 `LENOVO_MIFI_SSID`。
3. **卡片交互**：
   - **拖拽任意空白处**移动窗口，自动记忆位置、置顶状态与视图模式。
   - **点击「峰值 XX dBm」**重置信号峰值，便于移动设备寻找最佳信号摆位。
   - **顶部图标**：`—` 切换迷你胶囊、`○/●` 切换置顶、`×` 收起到系统托盘；迷你胶囊双击或右键恢复完整卡片。
   - **系统托盘 / 右键菜单**：快速切换 3 路 SIM 卡槽、打开 Web 管理控制台或原厂后台；同时连接 USB 有线与同一网段 Wi-Fi 时显示「同网段冲突」，支持一键断开无线网卡。

### 三、Web 管理控制台进阶指南

运行 `lenovo-mifi-panel --open` 打开 `http://127.0.0.1:8765/`：

- **三卡槽切换与防误跳禁用**：在「概览」可独立开启**禁用内置 CMHK (eSIM2)** 或**禁用外置插拔卡**；启用后会自动切回内置移动（eSIM1）、锁定关闭无服务自动回跳，并拦截针对被禁卡槽的误切换操作。
- **1500G 本地 64 位配额**：原厂 `settingData` 为 32 位有符号整数（上限约 `2 GB`）。设置超过 `2 GB` 的流量配额时，控制台自动切为本机 64 位精确统计与管控，避免触发固件误断网。
- **锁频与一键自动测速**：插上 USB 数据线后进入「锁频与基站」，可勾选 `B1/B3/B5/B7/B8/B20/B28/B38/B40/B41` 锁频或填入 `EARFCN`/`PCI` 锁小区；点击「测速已勾选频段」时会自动追踪连续无服务次数，防 35 秒看门狗自动回滚。
- **PC 端实体 eSIM 下载（`lpac`）**：将 `lpac` 安装至 `PATH` 或 `~/.local/bin/lpac`（或设置 `LPAC_BIN=/path/to/lpac`），即可在「实体 eSIM」页粘贴 `LPA:1$...` 激活码下载写入新套餐。
- **IPv6 硬件防火墙与 MTU**：在「局域网与安全」支持一键开启 IPv6 高危入站端口拦截（1–1024、3389、5900），支持自定义 `AT+IPFILTER` 规则与 V4/V6 独立 MTU（`1280–1500`）。
- **原厂固件与配置备份**：运行 `lenovo-mifi-panel --backup` 或在「系统与备份」页点击备份，将原厂 WebUI 静态资源与只读配置快照打包保存在本地 `backups/`（权限 `700`/`600`，已加入 `.gitignore`）。

### 四、从源码构建 Android 客户端

详情见 [`android/README.md`](android/README.md)。基础构建命令（JDK 17+/推荐 21，Android SDK `compileSdk 35`）：

```bash
cd android
./gradlew testDebugUnitTest assembleRelease --no-daemon
```

未配置 `android/keystore/signing.properties` 时会自动回退到 debug 签名；如需自定义正式签名，请在 `android/keystore/signing.properties`（已被 `.gitignore` 忽略，建议 `chmod 600`）填入 `storeFile`、`storePassword`、`keyAlias`、`keyPassword`。

---

## 目录结构

```text
.
├── mifi_widget.py         # Linux 桌面悬浮小组件 (PySide6) 与终端监控
├── mifi_panel.py          # 本地 HTTP 管理控制台服务 (127.0.0.1:8765) 与备份引擎
├── diag_at.py             # USB SPRD DIAG (0x7E/0x68) AT 隧道与 lpac 桥接
├── icon.svg               # 共享应用图标
├── panel_ui/              # 桌面 Web 与 Android 共用的单一前端源码 (HTML/CSS/JS)
├── udev/                  # Linux udev 规则模板（含 uaccess 免 sudo 访问）
├── install.sh             # Linux 命令行软链接、桌面图标与 udev 安装脚本
├── requirements.txt       # Python 依赖说明（仅桌面 GUI 需要 PySide6）
├── android/               # 附加的独立 Android 客户端工程 (Kotlin + OTG + ES10c APDU)
├── docs/screenshots/      # README 演示截图（100% 模拟数据渲染）
├── .github/workflows/     # GitHub Actions CI 配置
├── CHANGELOG.md           # 版本更新日志
├── LICENSE                # GNU General Public License v3.0
└── README.md
```

---

## 安全、隐私与固件保护

- **严格本地回环与 CSRF 校验**：PC 与 Android 内嵌管理服务均仅监听 `127.0.0.1`，所有 `POST` 变更接口缺少 `X-MiFi-Panel: 1` 请求头将直接返回 `403`。
- **零硬编码敏感信息**：后台密码与自定义网关仅保存在本地（PC：`~/.config/lenovo-mifi-widget/state.json`，权限 `0600`；Android：`SharedPreferences`），绝不写入源码或安装包。
- **AT 指令安全白名单**：仅允许标准安全指令（`AT`、`ATE0`、`ATE1`、`ATI`、`ATQ0`、`ATV1` 及 `AT+`/`AT^`/`AT*` 白名单），硬拦截裸 Hayes 指令、`ATD*`、`AT+SSYS=2/3` 及刷写/擦除命令，防止触发 Mocor RTOS 异常或通道假死。
- **高风险 HTTP 接口禁调**：禁止调用 `datausageclear`、`triffic_clear`、`recovery_system` 等破坏性接口。

## 免责声明与开源许可证

- 本项目为社区个人开源工具，与联想（Lenovo）或紫光展锐（Unisoc）无官方关联。涉及锁频段、防火墙、MTU 与 eSIM 操作存在网络中断或硬件风险，请充分了解后果后自行使用。
- 本项目基于 [GNU General Public License v3.0 (GPL-3.0)](LICENSE) 开源发布。变更记录请参阅 [CHANGELOG.md](CHANGELOG.md)。

## 社区支持

- Linux.Do 中文社区
