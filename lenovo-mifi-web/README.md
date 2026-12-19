# 随身网络 (`lenovo-mifi-widget` / `lenovo-mifi-panel`)

专为 **联想紫光展锐（Unisoc `1782:4d27` / `UIS8310`）4G 随身 WiFi** 设计的 Apple 极简暗色桌面小组件（`PySide6`）与本地 Web 管理控制台。

## 特性

- **极简视觉**：单层深色圆角卡片（`#161618`）、零多余边框与图标表情、`Inter` 排版、柔和三次贝塞尔 60 秒信号曲线。
- **无线免插线遥测**：纯 Wi-Fi 连接到随身 WiFi 时，自动枚举无线网卡并识别目标热点/网关（免登录、绕过系统代理读取 `jsonp_dashboard` 与 `jsonp_statistics`），获取真实 4G `dBm`、频段（如 `B3`）、`SINR`、电量与充电状态、在线设备数及设备累计流量；也可通过 `--ssid` 或环境变量 `LENOVO_MIFI_SSID` 指定热点名称。
- **零 `sudo` 有线热插拔**：通过 `udev/99-lenovo-unisoc-mifi.rules` 自动绑定厂商串口（`0xff`）并创建 `/dev/lenovo-mifi-telemetry` 与 `/dev/lenovo-mifi-diag`（启用 `uaccess`），不影响 `rndis_host` 网卡；USB 模式下优先使用串口实时 `RSRP` / `RSRQ` / `PCI`。
- **核心信息**：实时 4G 信号（dBm）、峰值最佳、`SINR`、`Band`、电量百分比、实时速率与累计流量、公网延迟及 IPv6 状态；悬停顶部标题或底部指标可查看运行时间、基站 IP、在线设备数、固件版本、完整 IP、接口名、网关延迟与丢包详情。
- **冲突提示**：同时连接 USB 有线与同一网段 Wi-Fi 时显示「同网段冲突」，支持一键断开当前无线网卡。
- **重构版极简管理面板**：内置本地 `http://127.0.0.1:8765/` Apple 暗色风格 Web 管理台（仅监听本机回环并启用 `X-MiFi-Panel: 1` CSRF 校验），接管概览、3 路 SIM 卡槽切换、Wi-Fi 热点与终端黑名单、移动数据/漫游/制式/APN、DHCP 网关、密码修改、重启/关机及**短信收发**（`PageList` / `PostMessageList` / `DeleteList`）。
- **展锐 `SPRD DIAG` 工程隧道解锁（USB 模式）**：通过 `/dev/lenovo-mifi-diag`（`if03`、`0x7E/0x68` 二进制帧，由 `diag_at.py` 封装并加跨进程文件锁）打通底层工程 AT 指令：
  - **实体 eSIM 免拔卡管理**（需安装 `lpac`，自动从 `LPAC_BIN`、`PATH` 或 `~/.local/bin/lpac` 查找）：可查看 EID/剩余空间、启停/删除/改备注及输入 `LPA:1$...` 下载新配置。
  - **4G 锁频段 & 一键自动测速寻优 & 扫频**：实时读取主服务小区与邻区，支持频段/`EARFCN`/`PCI` 锁定、防 35 秒看门狗的多频段测速寻优及 `AT^NETSCAN` 扫频。
  - **SIM 自动回跳开关 & 独立卡槽禁用 & 无人值守电源策略**：可单独禁用内置 CMHK (`eSIM2`) 与外置插拔卡，并支持通电自动开机（`AT+AUTOPOWERON`）与空闲深度休眠（`AT+SLEEP`）。
  - **大流量配额 & 单终端流量/限速**：本机 64 位精确配额进度条（规避原厂 32 位 `2 GB` 溢出截断），支持单设备上下行流量（`AT+STATIONTRAFFIC`）与独立限速（`AT+STARATELIMIT`）。
  - **公网 IPv6 硬件防火墙 & MTU & 国家码**：通过 `AT+IPFILTER` 一键拦截高危入站端口，支持自定义规则、V4/V6 独立 MTU（`AT+MTU`）及 Wi-Fi 国家码（`AT+HSSCCODE`）。
  - **温度与电压传感器**：CPU 温度、主板温度与电池电压（mV）。
  - **Wi-Fi 硬件调优 & 原生 USSD**：2.4GHz 信道、AP 隔离、空闲关热点、DHCP 自定义 DNS 及 `AT+CUSD`。
- **原厂前端固件与配置备份**：一键抓取原厂 WebUI 静态资源与只读配置快照至 `backups/`（目录权限 `700`，快照与压缩包权限 `600`，已在 `.gitignore` 中忽略）。

## 安装

```bash
# 安装桌面小组件依赖（仅运行 Web 面板或 --cli 无需 PySide6）
pip install -r requirements.txt

# 安装命令行软链接（~/.local/bin/lenovo-mifi-widget 与 lenovo-mifi-panel）与桌面快捷方式
chmod +x install.sh
./install.sh

# 可选：安装 udev 规则以实现零 sudo 串口与 SPRD DIAG 访问
./install.sh --udev
```

> 使用实体 eSIM 管理时，请将 `lpac` 安装至 `PATH` 或 `~/.local/bin/lpac`，或通过环境变量 `LPAC_BIN=/path/to/lpac` 指定路径。

## 命令

```bash
lenovo-mifi-widget            # 桌面悬浮小组件
lenovo-mifi-widget --mini     # 迷你胶囊视图
lenovo-mifi-widget --cli      # 极简终端模式（Ctrl+C 退出）
lenovo-mifi-widget --self-test    # 自检并导出预览图至临时目录
lenovo-mifi-widget --switch-sim 2 # 切换卡槽（0=移动eSIM1, 1=漫游eSIM2, 2=外置插拔卡）
lenovo-mifi-widget --panel        # 启动并在浏览器打开管理面板（127.0.0.1:8765）
lenovo-mifi-panel --backup        # 备份原厂 WebUI 前端资源与只读配置快照
lenovo-mifi-panel --open          # 独立启动并打开管理面板
lenovo-mifi-panel --self-test     # 管理面板本地 API 与安全校验自检
python3 diag_at.py --self-test    # 工程隧道与 lpac 桥接自检
```

> 后台登录凭据与自定义配置仅保存在本地 `~/.config/lenovo-mifi-widget/state.json`（权限 `600`），不会写入源码。
