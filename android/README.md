# Android 客户端 (`android/`)

面向 **联想紫光展锐（Unisoc `1782:4d27` / `UIS8310`）4G 随身 WiFi** 的独立 Android 伴生应用（包名 `com.noah.lenovomifi`，`minSdk 26` / `targetSdk 35`，免 Root）。

> 直接使用请前往仓库 **[Releases](https://github.com/Noah0932/lenovo-mifi/releases)** 下载已签名的 `随身网络-v1.1.0.apk`。

## 架构特点

- **共享单一前端**：Gradle 的 `syncPanelAssets` 任务会在 `preBuild` 阶段自动将根目录 `../panel_ui/` 与 `../icon.svg` 同步到 `app/src/main/assets/panel_ui/`，请勿直接编辑 `assets/panel_ui/`。
- **内嵌本地 HTTP 服务 (`MiFiLocalServer.kt`)**：仅监听 `127.0.0.1`，复用与 PC 端完全一致的 `/api/*` 接口及 `X-MiFi-Panel: 1` CSRF 校验。
- **智能多网卡绑定 (`MiFiNetworkBinder.kt`)**：按优先级（以太网/RNDIS > 自定义网关 > `192.168.0.x` > 其他 RFC1918 Wi-Fi）显式绑定 `network.openConnection`，避免 5G 蜂窝或双 Wi-Fi 劫持路由器请求。
- **USB OTG `SPRD DIAG` 驱动 (`UsbDiagBridge.kt`)**：通过 `UsbManager` 显式授权（兼容 Android 14+），无需 Root 即可直连工程口解锁锁频、测速寻优、防火墙、MTU 与温度传感器。
- **纯 Kotlin eSIM 管理 (`EuiccApduClient.kt`)**：实现 GSMA SGP.22 ES10c APDU，支持读取外置实体 eSIM 芯片 EID/剩余空间以及启停、改备注、删除配置（`LPA:1$...` 在线下载目前仅在 PC 端通过 `lpac` 提供）。

## 本地测试与构建

环境要求：JDK 17+（推荐 JDK 21）、Android SDK（`compileSdk 35`）。

```bash
cd android
./gradlew testDebugUnitTest assembleRelease --no-daemon
```

产物位于 `android/app/build/outputs/apk/release/app-release.apk`。

## 自定义 Release 签名（可选）

未提供签名配置时，Gradle 会自动回退到 debug 签名。如需签署自己的 Release APK，可创建 `android/keystore/signing.properties`（已被 `.gitignore` 忽略，建议 `chmod 600`）：

```properties
storeFile=keystore/your-release.p12
storePassword=your-store-password
keyAlias=your-key-alias
keyPassword=your-key-password
```
