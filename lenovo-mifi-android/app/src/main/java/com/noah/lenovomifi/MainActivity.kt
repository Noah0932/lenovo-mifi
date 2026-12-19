package com.noah.lenovomifi

import android.annotation.SuppressLint
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.graphics.Color
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.os.Build
import android.os.Bundle
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import java.io.File

class MainActivity : ComponentActivity() {
    private lateinit var rootLayout: FrameLayout
    private lateinit var webView: WebView
    private lateinit var stateStore: AppStateStore
    private lateinit var networkBinder: MiFiNetworkBinder
    private lateinit var usbDiag: UsbDiagBridge
    private lateinit var euiccClient: EuiccApduClient
    private lateinit var routerClient: MiFiRouterClient
    private lateinit var localServer: MiFiLocalServer
    private var receiverRegistered = false
    private var localPort = 0

    private val usbReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            val action = intent?.action ?: return
            when (action) {
                usbDiag.actionUsbPermission -> {
                    val granted = intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false)
                    usbDiag.invalidateCache()
                    runOnUiThread {
                        if (::webView.isInitialized) {
                            webView.evaluateJavascript("window.__onUsbPermissionResult && window.__onUsbPermissionResult($granted);", null)
                        }
                    }
                }
                UsbManager.ACTION_USB_DEVICE_ATTACHED -> {
                    val dev = getUsbDeviceExtra(intent)
                    if (dev != null && dev.vendorId == ProtocolParsers.USB_VENDOR_ID && dev.productId == ProtocolParsers.USB_PRODUCT_ID) {
                        usbDiag.invalidateCache()
                        if (!usbDiag.hasPermission()) {
                            usbDiag.requestPermission()
                        } else {
                            runOnUiThread {
                                if (::webView.isInitialized) {
                                    webView.evaluateJavascript("window.__onUsbPermissionResult && window.__onUsbPermissionResult(true);", null)
                                }
                            }
                        }
                    }
                }
                UsbManager.ACTION_USB_DEVICE_DETACHED -> {
                    val dev = getUsbDeviceExtra(intent)
                    if (dev != null && dev.vendorId == ProtocolParsers.USB_VENDOR_ID && dev.productId == ProtocolParsers.USB_PRODUCT_ID) {
                        usbDiag.invalidateCache()
                        runOnUiThread {
                            if (::webView.isInitialized) {
                                webView.evaluateJavascript("window.__onUsbPermissionResult && window.__onUsbPermissionResult(false);", null)
                            }
                        }
                    }
                }
            }
        }
    }

    @Suppress("DEPRECATION")
    private fun getUsbDeviceExtra(intent: Intent): UsbDevice? {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            intent.getParcelableExtra(UsbManager.EXTRA_DEVICE, UsbDevice::class.java)
        } else {
            intent.getParcelableExtra(UsbManager.EXTRA_DEVICE)
        }
    }

    inner class AndroidBridge {
        @JavascriptInterface
        fun isAndroid(): Boolean = true

        @JavascriptInterface
        fun onThemeChanged(isDark: Boolean) {
            runOnUiThread {
                applySystemBarTheme(isDark)
            }
        }

        @JavascriptInterface
        fun requestUsbPermission(): Boolean {
            return usbDiag.requestPermission()
        }

        @JavascriptInterface
        fun shareBackup(fileName: String) {
            runOnUiThread {
                val safeName = File(fileName).name
                if (safeName != fileName || !safeName.endsWith(".zip")) {
                    Toast.makeText(this@MainActivity, "备份文件名无效", Toast.LENGTH_SHORT).show()
                    return@runOnUiThread
                }
                val file = File(File(filesDir, "backups"), safeName)
                if (!file.isFile) {
                    Toast.makeText(this@MainActivity, "未找到备份文件", Toast.LENGTH_SHORT).show()
                    return@runOnUiThread
                }
                try {
                    val uri = FileProvider.getUriForFile(this@MainActivity, "${packageName}.fileprovider", file)
                    val sendIntent = Intent(Intent.ACTION_SEND).apply {
                        type = "application/zip"
                        putExtra(Intent.EXTRA_STREAM, uri)
                        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    }
                    startActivity(Intent.createChooser(sendIntent, "分享随身 WiFi 备份"))
                } catch (exc: Exception) {
                    Toast.makeText(this@MainActivity, "分享失败：${exc.message}", Toast.LENGTH_SHORT).show()
                }
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        WindowCompat.setDecorFitsSystemWindows(window, false)

        stateStore = AppStateStore(this)
        networkBinder = MiFiNetworkBinder(this, stateStore)
        usbDiag = UsbDiagBridge(this, networkBinder)
        euiccClient = EuiccApduClient(usbDiag)
        routerClient = MiFiRouterClient(this, stateStore, networkBinder, usbDiag, euiccClient)
        localServer = MiFiLocalServer(this, routerClient)
        localPort = localServer.start()

        rootLayout = FrameLayout(this).apply {
            layoutParams = ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT,
            )
        }

        webView = WebView(this).apply {
            layoutParams = FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT,
            )
            overScrollMode = WebView.OVER_SCROLL_NEVER
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                allowFileAccess = false
                allowContentAccess = false
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                cacheMode = WebSettings.LOAD_NO_CACHE
                textZoom = 100
            }
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                    val uri = request?.url ?: return false
                    return !(uri.host == "127.0.0.1" && uri.port == localPort)
                }
            }
            addJavascriptInterface(AndroidBridge(), "AndroidBridge")
        }

        rootLayout.addView(webView)
        setContentView(rootLayout)

        // Apply system bar / cutout / IME insets to the root layout.
        ViewCompat.setOnApplyWindowInsetsListener(rootLayout) { v, insets ->
            val bars = insets.getInsets(
                WindowInsetsCompat.Type.systemBars()
                    or WindowInsetsCompat.Type.displayCutout()
                    or WindowInsetsCompat.Type.ime()
            )
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            WindowInsetsCompat.CONSUMED
        }

        val isNight = (resources.configuration.uiMode and android.content.res.Configuration.UI_MODE_NIGHT_MASK) ==
            android.content.res.Configuration.UI_MODE_NIGHT_YES
        applySystemBarTheme(isNight)

        val filter = IntentFilter().apply {
            addAction(usbDiag.actionUsbPermission)
            addAction(UsbManager.ACTION_USB_DEVICE_ATTACHED)
            addAction(UsbManager.ACTION_USB_DEVICE_DETACHED)
        }
        ContextCompat.registerReceiver(this, usbReceiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
        receiverRegistered = true

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                webView.evaluateJavascript("Boolean(window.__handleAndroidBack && window.__handleAndroidBack())") { result ->
                    if (result != "true") {
                        isEnabled = false
                        onBackPressedDispatcher.onBackPressed()
                        isEnabled = true
                    }
                }
            }
        })

        webView.loadUrl("http://127.0.0.1:$localPort/")

        // Prompt for USB OTG permission automatically if launched with MiFi attached.
        if (usbDiag.findMiFiUsbDevice() != null && !usbDiag.hasPermission()) {
            usbDiag.requestPermission()
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (intent.action == UsbManager.ACTION_USB_DEVICE_ATTACHED) {
            usbDiag.invalidateCache()
            if (!usbDiag.hasPermission()) {
                usbDiag.requestPermission()
            }
        }
    }

    private fun applySystemBarTheme(isDark: Boolean) {
        val bg = if (isDark) Color.parseColor("#18181B") else Color.parseColor("#F5F5F7")
        rootLayout.setBackgroundColor(bg)
        webView.setBackgroundColor(bg)
        val controller = WindowInsetsControllerCompat(window, rootLayout)
        controller.isAppearanceLightStatusBars = !isDark
        controller.isAppearanceLightNavigationBars = !isDark
    }

    override fun onDestroy() {
        if (receiverRegistered) {
            try {
                unregisterReceiver(usbReceiver)
            } catch (_: Exception) {
            }
            receiverRegistered = false
        }
        try {
            usbDiag.stopBandBenchmark()
        } catch (_: Exception) {
        }
        if (::localServer.isInitialized) {
            localServer.stop()
        }
        if (::webView.isInitialized) {
            webView.destroy()
        }
        super.onDestroy()
    }
}
