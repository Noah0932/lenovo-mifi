package com.noah.lenovomifi

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import android.hardware.usb.UsbManager
import android.net.Network
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.net.URL
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.locks.ReentrantLock
import javax.net.ssl.HttpsURLConnection

class UsbDiagBridge(
    private val context: Context,
    private val networkBinder: MiFiNetworkBinder,
) {
    private val appContext = context.applicationContext
    private val usbManager = appContext.getSystemService(Context.USB_SERVICE) as UsbManager
    private val diagLock = ReentrantLock()
    private val seqCounter = AtomicInteger(1)
    private val stationTrafficEnabled = AtomicBoolean(false)

    private val cacheLock = Any()
    private var cacheTsMs: Long = 0L
    private var cacheData: JSONObject = JSONObject().put("available", false)

    // Band benchmark state
    private val benchLock = Any()
    private val benchAbort = AtomicBoolean(false)
    private var benchRunning = false
    private var benchCurrentBand: Int? = null
    private var benchPhase = "idle"
    private var benchCompleted = 0
    private var benchTotal = 0
    private var benchResults = JSONArray()
    private var benchAppliedBand: Int? = null
    private var benchSummary = ""
    private var benchError: String? = null
    private var benchStartedAt: String? = null
    private var benchFinishedAt: String? = null

    val actionUsbPermission: String = "${appContext.packageName}.USB_PERMISSION"

    fun findMiFiUsbDevice(): UsbDevice? {
        return try {
            usbManager.deviceList.values.firstOrNull {
                it.vendorId == ProtocolParsers.USB_VENDOR_ID && it.productId == ProtocolParsers.USB_PRODUCT_ID
            }
        } catch (_: Exception) {
            null
        }
    }

    fun hasPermission(): Boolean {
        val dev = findMiFiUsbDevice() ?: return false
        return try {
            usbManager.hasPermission(dev)
        } catch (_: Exception) {
            false
        }
    }

    fun isDiagReady(): Boolean {
        val dev = findMiFiUsbDevice() ?: return false
        return try {
            usbManager.hasPermission(dev) && findDiagInterface(dev) != null
        } catch (_: Exception) {
            false
        }
    }

    fun requestPermission(): Boolean {
        val dev = findMiFiUsbDevice() ?: return false
        if (usbManager.hasPermission(dev)) return true
        val intent = Intent(actionUsbPermission).setPackage(appContext.packageName)
        val flags = PendingIntent.FLAG_MUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        val pi = PendingIntent.getBroadcast(appContext, 0, intent, flags)
        usbManager.requestPermission(dev, pi)
        return true
    }

    fun invalidateCache() {
        synchronized(cacheLock) {
            cacheTsMs = 0L
        }
    }

    private fun findDiagInterface(dev: UsbDevice): Pair<UsbInterface, Pair<UsbEndpoint, UsbEndpoint>>? {
        val ordered = mutableListOf<UsbInterface>()
        for (i in 0 until dev.interfaceCount) {
            val intf = dev.getInterface(i)
            if (intf.id == 3) ordered.add(0, intf)
            else if (intf.interfaceClass == UsbConstants.USB_CLASS_VENDOR_SPEC) ordered.add(intf)
        }
        for (intf in ordered) {
            var epIn: UsbEndpoint? = null
            var epOut: UsbEndpoint? = null
            for (e in 0 until intf.endpointCount) {
                val ep = intf.getEndpoint(e)
                if (ep.type == UsbConstants.USB_ENDPOINT_XFER_BULK) {
                    if (ep.direction == UsbConstants.USB_DIR_IN && epIn == null) epIn = ep
                    if (ep.direction == UsbConstants.USB_DIR_OUT && epOut == null) epOut = ep
                }
            }
            if (epIn != null && epOut != null) {
                return intf to (epIn to epOut)
            }
        }
        return null
    }

    inner class DiagSession(
        private val conn: UsbDeviceConnection,
        private val epIn: UsbEndpoint,
        private val epOut: UsbEndpoint,
    ) {
        private val rxChunk = ByteArray(maxOf(4096, epIn.maxPacketSize * 8))

        fun sendAt(cmd: String, timeoutMs: Int = 1500, waitCusd: Boolean = false): String {
            val frame = ProtocolParsers.buildDiagAtFrame(cmd, seqCounter.getAndIncrement())

            // Drain stale RX frames briefly.
            var drainCount = 0
            while (drainCount < 6) {
                val n = conn.bulkTransfer(epIn, rxChunk, rxChunk.size, 20)
                if (n <= 0) break
                drainCount++
            }

            // Write outgoing HDLC frame in chunks if needed.
            var offset = 0
            while (offset < frame.size) {
                val count = minOf(frame.size - offset, 16384)
                val slice = if (offset == 0 && count == frame.size) frame else frame.copyOfRange(offset, offset + count)
                val sent = conn.bulkTransfer(epOut, slice, slice.size, 1200)
                if (sent <= 0) throw IllegalStateException("USB DIAG 写入失败")
                offset += sent
            }

            val acc = ByteArrayOutputStream(2048)
            var lastText = ""
            val deadline = System.currentTimeMillis() + timeoutMs.toLong()
            while (System.currentTimeMillis() < deadline) {
                val remaining = (deadline - System.currentTimeMillis()).toInt().coerceIn(30, 180)
                val n = conn.bulkTransfer(epIn, rxChunk, rxChunk.size, remaining)
                if (n > 0) {
                    acc.write(rxChunk, 0, n)
                    val text = ProtocolParsers.hdlcExtractAtText(acc.toByteArray())
                    if (text.isNotEmpty()) {
                        lastText = text
                        if (ProtocolParsers.hasTerminalAtResponse(lastText, waitCusd)) {
                            // One short trailing drain for split response frames.
                            val trail = conn.bulkTransfer(epIn, rxChunk, rxChunk.size, 30)
                            if (trail > 0) {
                                acc.write(rxChunk, 0, trail)
                                lastText = ProtocolParsers.hdlcExtractAtText(acc.toByteArray())
                            }
                            break
                        }
                    }
                } else if (ProtocolParsers.hasTerminalAtResponse(lastText, waitCusd)) {
                    break
                }
            }
            return lastText.trim()
        }

        fun selectSsys(targetSsys: Int?): Int {
            if (targetSsys == 0 || targetSsys == 1) {
                sendAt("AT+SSYS=$targetSsys", timeoutMs = 1000)
                return targetSsys
            }
            val cur = sendAt("AT+SSYS?", timeoutMs = 800)
            return if ("+SSYS: 1" in cur) 1 else 0
        }

        fun bounceRadio() {
            sendAt("AT+CFUN=0", timeoutMs = 3000)
            Thread.sleep(800)
            sendAt("AT+CFUN=1", timeoutMs = 4000)
        }
    }

    sealed class SessionResult<out T> {
        data class Ok<T>(val value: T) : SessionResult<T>()
        object NotAttached : SessionResult<Nothing>()
        object NeedsPermission : SessionResult<Nothing>()
        object Busy : SessionResult<Nothing>()
        data class Error(val message: String) : SessionResult<Nothing>()
    }

    fun <T> withSession(blocking: Boolean = true, block: (DiagSession) -> T): SessionResult<T> {
        val dev = findMiFiUsbDevice() ?: return SessionResult.NotAttached
        if (!usbManager.hasPermission(dev)) return SessionResult.NeedsPermission
        val (intf, eps) = findDiagInterface(dev) ?: return SessionResult.Error("未找到 USB DIAG 工程接口 (if03)")

        val acquired = if (blocking) {
            diagLock.lock()
            true
        } else {
            diagLock.tryLock(0, TimeUnit.MILLISECONDS)
        }
        if (!acquired) return SessionResult.Busy

        var connection: UsbDeviceConnection? = null
        var claimed = false
        try {
            connection = usbManager.openDevice(dev)
                ?: return SessionResult.Error("无法打开 USB 设备（请重新插拔 OTG 线）")
            claimed = connection.claimInterface(intf, true)
            if (!claimed) {
                return SessionResult.Error("无法占用 USB DIAG 接口（可能被系统占用）")
            }
            return SessionResult.Ok(block(DiagSession(connection, eps.first, eps.second)))
        } catch (exc: Exception) {
            return SessionResult.Error(exc.message ?: exc.javaClass.simpleName)
        } finally {
            if (claimed) {
                try {
                    connection?.releaseInterface(intf)
                } catch (_: Exception) {
                }
            }
            try {
                connection?.close()
            } catch (_: Exception) {
            }
            diagLock.unlock()
        }
    }

    fun alignSsysForSlot(simSlot: Int?) {
        if (simSlot !in 0..2) return
        val expected = if (simSlot == 2) 1 else 0
        withSession(blocking = true) { s ->
            val cur = s.sendAt("AT+SSYS?", timeoutMs = 800)
            val curIdx = if ("+SSYS: 1" in cur) 1 else 0
            if (curIdx != expected) {
                s.sendAt("AT+SSYS=$expected", timeoutMs = 1000)
            }
        }
    }

    fun ensureDataServiceEnabled(): Pair<Boolean, String> {
        val r = withSession(blocking = true) { s ->
            val ds = s.sendAt("AT+DATASRV?", timeoutMs = 1000)
            var changed = false
            if (":0" in ds || "DISABLE" in ds.uppercase(Locale.US)) {
                val resDs = s.sendAt("AT+DATASRV=1", timeoutMs = 1500)
                if ("ERROR" in resDs.uppercase(Locale.US)) return@withSession false to "AT+DATASRV=1 失败: $resDs"
                changed = true
            }
            val cpin = s.sendAt("AT+CPIN?", timeoutMs = 1000)
            if ("+CPIN: READY" in cpin) {
                val cgatt = s.sendAt("AT+CGATT?", timeoutMs = 1000)
                if ("+CGATT: 0" in cgatt) {
                    s.sendAt("AT+CGATT=1", timeoutMs = 2500)
                    changed = true
                }
            }
            true to (if (changed) "已恢复基带数据服务" else "基带数据服务已就绪")
        }
        return when (r) {
            is SessionResult.Ok -> r.value
            SessionResult.NotAttached -> false to "未检测到 USB OTG 工程口"
            SessionResult.NeedsPermission -> false to "尚未授予 USB OTG 权限"
            SessionResult.Busy -> false to "DIAG 通道正忙"
            is SessionResult.Error -> false to "恢复数据服务异常: ${r.message}"
        }
    }

    fun getCachedEngineering(force: Boolean = false, simSlot: Int? = null): JSONObject {
        val now = System.currentTimeMillis()
        synchronized(cacheLock) {
            if (!force && (now - cacheTsMs < 2000L) && cacheData.length() > 0 && !cacheData.optBoolean("busy", false)) {
                return JSONObject(cacheData.toString())
            }
        }
        val data = getFullEngineering(blocking = false, simSlot = simSlot)
        synchronized(cacheLock) {
            if (data.optBoolean("busy", false) && cacheData.optBoolean("available", false) && !cacheData.optBoolean("busy", false)) {
                return JSONObject(cacheData.toString())
            }
            cacheTsMs = now
            cacheData = data
            return JSONObject(data.toString())
        }
    }

    fun getFullEngineering(blocking: Boolean = false, simSlot: Int? = null): JSONObject {
        val res = withSession(blocking = blocking) { s ->
            val cur = s.sendAt("AT+SSYS?", timeoutMs = 800)
            val curIdx = if ("+SSYS: 1" in cur) 1 else 0
            val activeSsys = if (simSlot in 0..2) {
                val expected = if (simSlot == 2) 1 else 0
                if (curIdx != expected) s.sendAt("AT+SSYS=$expected", timeoutMs = 1000)
                expected
            } else curIdx

            val cgmr = s.sendAt("AT+CGMR", timeoutMs = 1000)
            val platMap = mutableMapOf<String, String>()
            for (line in cgmr.lineSequence()) {
                val t = line.trim()
                if (":" in t && t != "OK") {
                    val k = t.substringBefore(":").trim().replace(Regex("\\s+"), " ").lowercase(Locale.US)
                    val v = t.substringAfter(":").trim()
                    if (k in setOf("platform version", "software version", "hw version", "base version", "buildtime")) {
                        platMap[k] = v
                    }
                }
            }

            val cpuT = ProtocolParsers.extractFirstInt(s.sendAt("AT+CPUTEMP?", timeoutMs = 700))
            val brdT = ProtocolParsers.extractFirstInt(s.sendAt("AT+BOARDTEMP?", timeoutMs = 700))
            val rfTRaw = ProtocolParsers.extractFirstInt(s.sendAt("AT+RFTEMP?", timeoutMs = 600))
            val rfT = rfTRaw?.takeIf { it in 5..90 }
            val batMv = ProtocolParsers.extractFirstInt(s.sendAt("AT+BATVOL?", timeoutMs = 700))

            var serving = ProtocolParsers.parseSpengmdServing(s.sendAt("AT+SPENGMD=$activeSsys,6,0", timeoutMs = 900))
            if (serving.length() == 0 && activeSsys != 0) {
                serving = ProtocolParsers.parseSpengmdServing(s.sendAt("AT+SPENGMD=0,6,0", timeoutMs = 900))
            }
            val ccedRaw = s.sendAt("AT+CCED=0,1", timeoutMs = 800)
            val mc = ProtocolParsers.RE_CCED.matcher(ccedRaw)
            if (mc.find()) {
                serving.put("plmn", "${mc.group(1)}-${mc.group(2)}")
                serving.put("tac", mc.group(3))
                serving.put("cell_id", mc.group(4))
                if (!serving.has("earfcn")) serving.put("earfcn", mc.group(6)!!.toInt())
            }
            var neighbors = ProtocolParsers.parseSpengmdNeighbors(s.sendAt("AT+SPENGMD=$activeSsys,6,6", timeoutMs = 900))
            if (neighbors.length() == 0 && activeSsys != 0) {
                neighbors = ProtocolParsers.parseSpengmdNeighbors(s.sendAt("AT+SPENGMD=0,6,6", timeoutMs = 900))
            }

            val bandLock = ProtocolParsers.parseSplband(s.sendAt("AT+SPLBAND=0", timeoutMs = 800))
            val cellLock = ProtocolParsers.parseSpfrq(s.sendAt("AT+SPFRQ?", timeoutMs = 800))

            val chnl = ProtocolParsers.extractFirstInt(s.sendAt("AT+HSSCHNL?", timeoutMs = 700)) ?: 0
            val apIso = "sta_iso=1" in s.sendAt("AT+HSISO?", timeoutMs = 700)
            val autoOff = ProtocolParsers.extractFirstInt(s.sendAt("AT+HSAUTOOFF?", timeoutMs = 700)) ?: 0
            val dns1 = ProtocolParsers.parseKvAfterColon(s.sendAt("AT+HSSDNS1?", timeoutMs = 700)).ifEmpty { "192.168.0.1" }
            val dns2 = ProtocolParsers.parseKvAfterColon(s.sendAt("AT+HSSDNS2?", timeoutMs = 700)).ifEmpty { "192.168.0.1" }
            val ccRaw = s.sendAt("AT+HSSCCODE?", timeoutMs = 700)
            val mcCc = ProtocolParsers.RE_HSSCCODE.matcher(ccRaw)
            val countryCode = if (mcCc.find()) mcCc.group(1)!!.uppercase(Locale.US) else "CN"

            val apRaw = s.sendAt("AT+AUTOPOWERON?", timeoutMs = 700).uppercase(Locale.US)
            val autoPowerOn = ":ON" in apRaw || "AUTOPOWERON:1" in apRaw || "AUTOPOWERON: 1" in apRaw
            val slpRaw = s.sendAt("AT+SLEEP?", timeoutMs = 700).uppercase(Locale.US)
            val sleepEnabled = "[1]" in slpRaw || ("ENABLE" in slpRaw && "[0]" !in slpRaw)

            if (!stationTrafficEnabled.get()) {
                val enResp = s.sendAt("AT+STATIONTRAFFIC=enable", timeoutMs = 800)
                if ("ok" in enResp.lowercase(Locale.US)) stationTrafficEnabled.set(true)
            }
            val trafficMap = ProtocolParsers.parseStationTraffic(s.sendAt("AT+STATIONTRAFFIC=traffic", timeoutMs = 900))
            val stationList = ProtocolParsers.parseStaratelimit(s.sendAt("AT+STARATELIMIT?", timeoutMs = 1000))
            val seenMacs = mutableSetOf<String>()
            val stationsArr = JSONArray()
            for (st in stationList) {
                val mac = st.optString("mac")
                val tr = trafficMap[mac] ?: (0L to 0L)
                st.put("down_bytes", tr.first)
                st.put("up_bytes", tr.second)
                seenMacs.add(mac)
                stationsArr.put(st)
            }
            for ((mac, tr) in trafficMap) {
                if (mac !in seenMacs) {
                    stationsArr.put(JSONObject().apply {
                        put("mac", mac); put("ip", "--")
                        put("down_bytes", tr.first); put("up_bytes", tr.second)
                        put("up_limit", JSONObject.NULL); put("down_limit", JSONObject.NULL)
                    })
                }
            }

            val (ipfChains, ipfTotal) = ProtocolParsers.parseIpfilterSummary(s.sendAt("AT+IPFILTER?", timeoutMs = 900))
            val netinfoMtus = ProtocolParsers.parseNetinfoMtus(s.sendAt("AT+NETINFO=net info", timeoutMs = 1000))

            JSONObject().apply {
                put("available", true)
                put("port", "usb-otg-if03")
                put("platform", JSONObject().apply {
                    put("soc", platMap["hw version"] ?: "UIS8310 / UMS9117")
                    put("os", "Mocor RTOS (Thin Modem)")
                    put("sw", platMap["software version"] ?: "--")
                    put("base", platMap["base version"] ?: "--")
                    put("buildtime", platMap["buildtime"] ?: "--")
                    put("raw_platform", platMap["platform version"] ?: "--")
                })
                put("cpu_temp_c", cpuT ?: JSONObject.NULL)
                put("board_temp_c", brdT ?: JSONObject.NULL)
                put("rf_temp_c", rfT ?: JSONObject.NULL)
                put("battery_mv", batMv ?: JSONObject.NULL)
                put("serving_cell", serving)
                put("neighbors", neighbors)
                put("band_lock", bandLock)
                put("cell_lock", cellLock)
                put("power_policy", JSONObject().apply {
                    put("auto_power_on", autoPowerOn)
                    put("sleep_enabled", sleepEnabled)
                })
                put("stations", stationsArr)
                put("ipfilter_chains", ipfChains)
                put("ipfilter_total", ipfTotal)
                put("netinfo_mtus", netinfoMtus)
                put("wifi_adv", JSONObject().apply {
                    put("channel", chnl)
                    put("ap_isolation", apIso)
                    put("auto_off_sec", autoOff)
                    put("dns1", dns1)
                    put("dns2", dns2)
                    put("country_code", countryCode)
                })
            }
        }

        return when (res) {
            is SessionResult.Ok -> res.value
            SessionResult.NotAttached -> JSONObject().apply {
                put("available", false)
                put("reason", "当前未连接 USB OTG 工程口；用 USB-C OTG 线直连手机可解锁锁频、温度、USSD 与实体 eSIM 管理")
            }
            SessionResult.NeedsPermission -> JSONObject().apply {
                put("available", false)
                put("usb_attached", true)
                put("usb_needs_permission", true)
                put("reason", "已检测到随身 WiFi USB 工程口，请点击「授权 USB OTG」解锁硬件工程功能")
            }
            SessionResult.Busy -> JSONObject().apply {
                put("available", true)
                put("busy", true)
                put("reason", "DIAG 通道正忙（正在执行 eSIM / 测速操作）")
            }
            is SessionResult.Error -> JSONObject().apply {
                put("available", false)
                put("reason", "DIAG 通信异常: ${res.message}")
            }
        }
    }

    fun setBandLock(bands: List<Int>?): Pair<Boolean, String> {
        val masks = try {
            ProtocolParsers.encodeBandBitmasks(bands)
        } catch (exc: Exception) {
            return false to (exc.message ?: "频段参数无效")
        }
        return when (val r = withSession(blocking = true) { s ->
            val resp = s.sendAt("AT+SPLBAND=1,0,${masks.tdd},${masks.fddHi},${masks.fddLo},0", timeoutMs = 2500)
            if ("ERROR" in resp.uppercase(Locale.US)) return@withSession false to "锁频指令失败: $resp"
            s.bounceRadio()
            true to "已应用频段设置：${masks.desc}（基带已重连）"
        }) {
            is SessionResult.Ok -> r.value
            SessionResult.NotAttached -> false to "未检测到 USB OTG 工程口"
            SessionResult.NeedsPermission -> false to "尚未授予 USB OTG 权限"
            SessionResult.Busy -> false to "DIAG 通道正忙"
            is SessionResult.Error -> false to "锁频异常: ${r.message}"
        }
    }

    fun setCellLock(earfcn: Int?, pci: Int? = null): Pair<Boolean, String> {
        return when (val r = withSession(blocking = true) { s ->
            if (earfcn == null) {
                val resp = s.sendAt("AT+SPFRQ=1,4,0,0", timeoutMs = 2000)
                if ("ERROR" in resp.uppercase(Locale.US)) return@withSession false to "解除锁小区失败: $resp"
                s.bounceRadio()
                return@withSession true to "已解除频点/小区锁定，基带已重新搜索"
            }
            if (earfcn !in 1..16777215) return@withSession false to "EARFCN 数值无效"
            val cmd: String
            val desc: String
            if (pci != null) {
                if (pci !in 0..503) return@withSession false to "PCI 需在 0–503 之间"
                cmd = "AT+SPFRQ=0,4,$earfcn,$pci"
                desc = "EARFCN $earfcn / PCI $pci"
            } else {
                cmd = "AT+SPFRQ=0,4,$earfcn"
                desc = "EARFCN $earfcn"
            }
            val resp = s.sendAt(cmd, timeoutMs = 2000)
            if ("ERROR" in resp.uppercase(Locale.US)) return@withSession false to "锁小区失败: $resp"
            s.bounceRadio()
            true to "已锁定 $desc（基带已重连）"
        }) {
            is SessionResult.Ok -> r.value
            SessionResult.NotAttached -> false to "未检测到 USB OTG 工程口"
            SessionResult.NeedsPermission -> false to "尚未授予 USB OTG 权限"
            SessionResult.Busy -> false to "DIAG 通道正忙"
            is SessionResult.Error -> false to "锁小区异常: ${r.message}"
        }
    }

    fun setWifiAdvanced(
        channel: Int,
        apIsolation: Boolean,
        autoOffSec: Int,
        dns1: String,
        dns2: String,
        countryCode: String,
    ): Pair<Boolean, String> {
        if (channel !in 0..14) return false to "信道范围需在 0（自动）–14 之间"
        if (autoOffSec !in 0..86400) return false to "自动关热点时间需在 0–86400 秒之间"
        if (!ProtocolParsers.isValidIpv4(dns1) || !ProtocolParsers.isValidIpv4(dns2)) return false to "DNS 地址格式无效"
        val cc = countryCode.trim().uppercase(Locale.US)
        if (cc !in ProtocolParsers.ALLOWED_COUNTRY_CODES) return false to "不支持的国家码: $cc"

        return when (val r = withSession(blocking = true) { s ->
            val cmds = listOf(
                "AT+HSSCHNL=$channel",
                "AT+HSISO=${if (apIsolation) 1 else 0}",
                "AT+HSAUTOOFF=$autoOffSec",
                "AT+HSSDNS1=\"$dns1\"",
                "AT+HSSDNS2=\"$dns2\"",
                "AT+HSSCCODE=$cc",
            )
            for (c in cmds) {
                val resp = s.sendAt(c, timeoutMs = 1500)
                if ("ERROR" in resp.uppercase(Locale.US)) return@withSession false to "指令 $c 返回错误: $resp"
            }
            true to "Wi-Fi 硬件调优参数已下发（国家码 $cc）"
        }) {
            is SessionResult.Ok -> r.value
            SessionResult.NotAttached -> false to "未检测到 USB OTG 工程口"
            SessionResult.NeedsPermission -> false to "尚未授予 USB OTG 权限"
            SessionResult.Busy -> false to "DIAG 通道正忙"
            is SessionResult.Error -> false to "设置失败: ${r.message}"
        }
    }

    fun setPowerPolicy(autoPowerOn: Boolean, sleepEnabled: Boolean): Pair<Boolean, String> {
        return when (val r = withSession(blocking = true) { s ->
            val r1 = s.sendAt("AT+AUTOPOWERON=${if (autoPowerOn) 1 else 0}", timeoutMs = 1500)
            val r2 = s.sendAt("AT+SLEEP=${if (sleepEnabled) 1 else 0}", timeoutMs = 1500)
            if ("ERROR" in r1.uppercase(Locale.US) || "ERROR" in r2.uppercase(Locale.US)) {
                false to "策略下发返回异常: $r1 / $r2"
            } else {
                true to "电源与休眠策略已保存"
            }
        }) {
            is SessionResult.Ok -> r.value
            SessionResult.NotAttached -> false to "未检测到 USB OTG 工程口"
            SessionResult.NeedsPermission -> false to "尚未授予 USB OTG 权限"
            SessionResult.Busy -> false to "DIAG 通道正忙"
            is SessionResult.Error -> false to "设置失败: ${r.message}"
        }
    }

    fun setStationRatelimit(mac: String, upLimit: Int?, downLimit: Int?): Pair<Boolean, String> {
        val macL = mac.trim().lowercase(Locale.US)
        if (!ProtocolParsers.RE_MAC.matcher(macL).matches()) return false to "MAC 地址格式无效"
        val upTok = if (upLimit == null || upLimit <= 0) "ff" else upLimit.toString()
        val dnTok = if (downLimit == null || downLimit <= 0) "ff" else downLimit.toString()
        return when (val r = withSession(blocking = true) { s ->
            val rUp = s.sendAt("AT+STARATELIMIT=$macL,up,$upTok", timeoutMs = 1800)
            val rDn = s.sendAt("AT+STARATELIMIT=$macL,down,$dnTok", timeoutMs = 1800)
            if ("ERROR" in rUp.uppercase(Locale.US) || "FAIL" in rUp.uppercase(Locale.US)) {
                return@withSession false to "上行限速设置失败: $rUp"
            }
            if ("ERROR" in rDn.uppercase(Locale.US) || "FAIL" in rDn.uppercase(Locale.US)) {
                return@withSession false to "下行限速设置失败: $rDn"
            }
            true to "已更新 $macL 限速策略"
        }) {
            is SessionResult.Ok -> r.value
            SessionResult.NotAttached -> false to "未检测到 USB OTG 工程口"
            SessionResult.NeedsPermission -> false to "尚未授予 USB OTG 权限"
            SessionResult.Busy -> false to "DIAG 通道正忙"
            is SessionResult.Error -> false to "限速设置异常: ${r.message}"
        }
    }

    fun setMtu(mtuV4: Int?, mtuV6: Int?): Pair<Boolean, String> {
        val cmds = mutableListOf<String>()
        if (mtuV4 != null) {
            if (mtuV4 !in 1280..1500) return false to "IPv4 MTU 范围需在 1280–1500 之间"
            cmds.add("AT+MTU=V4,1,$mtuV4")
        }
        if (mtuV6 != null) {
            if (mtuV6 !in 1280..1500) return false to "IPv6 MTU 范围需在 1280–1500 之间"
            cmds.add("AT+MTU=V6,1,$mtuV6")
        }
        if (cmds.isEmpty()) return false to "未指定 MTU 参数"
        return when (val r = withSession(blocking = true) { s ->
            for (c in cmds) {
                val resp = s.sendAt(c, timeoutMs = 1800)
                if ("FAIL" in resp.uppercase(Locale.US) || "ERROR" in resp.uppercase(Locale.US)) {
                    return@withSession false to "$c 执行失败: $resp"
                }
            }
            true to "MTU 调优参数已应用到 USB/WAN 通道"
        }) {
            is SessionResult.Ok -> r.value
            SessionResult.NotAttached -> false to "未检测到 USB OTG 工程口"
            SessionResult.NeedsPermission -> false to "尚未授予 USB OTG 权限"
            SessionResult.Busy -> false to "DIAG 通道正忙"
            is SessionResult.Error -> false to "MTU 设置异常: ${r.message}"
        }
    }

    fun applyIpfilterRule(op: String, rule: JSONObject): Pair<Boolean, String> {
        val cmd = try {
            ProtocolParsers.formatIpfilterCmd(op, rule)
        } catch (exc: Exception) {
            return false to (exc.message ?: "防火墙规则无效")
        }
        return when (val r = withSession(blocking = true) { s ->
            val resp = s.sendAt(cmd, timeoutMs = 2000)
            if ("+IPFILTER:0" in resp) return@withSession true to "防火墙规则已生效"
            val low = resp.lowercase(Locale.US)
            if ("abort" in low || "error" in low || "return (" in low) {
                if (op == "del" && "return (4)" in low) return@withSession true to "规则已不存在"
                return@withSession false to "硬件防火墙返回错误: $resp"
            }
            true to "防火墙规则已提交"
        }) {
            is SessionResult.Ok -> r.value
            SessionResult.NotAttached -> false to "未检测到 USB OTG 工程口"
            SessionResult.NeedsPermission -> false to "尚未授予 USB OTG 权限"
            SessionResult.Busy -> false to "DIAG 通道正忙"
            is SessionResult.Error -> false to "防火墙操作异常: ${r.message}"
        }
    }

    fun runNetscan(maxCells: Int = 12, minRssi: Int = -120): JSONObject {
        val mc = maxCells.coerceIn(1, 20)
        val mr = minRssi.coerceIn(-125, -47)
        val r = withSession(blocking = true) { s ->
            val activeSsys = s.selectSsys(null)
            val cells = JSONArray()
            var source = "spengmd"
            val rawScan = s.sendAt("AT^NETSCAN=$mc,$mr,2", timeoutMs = 14000)
            val upper = rawScan.uppercase(Locale.US)
            if ("+NETSCAN:" in upper || "^NETSCAN:" in upper) {
                source = "netscan"
                for (line in rawScan.lineSequence()) {
                    val t = line.trim()
                    if ("NETSCAN:" !in t.uppercase(Locale.US)) continue
                    val payload = t.substringAfter(":").trim()
                    val nums = payload.split(",").mapNotNull { it.trim().trim('"').toIntOrNull() }
                    if (nums.size >= 3) {
                        val earfcn = nums.firstOrNull { it in 100..50000 } ?: 0
                        val rsrp = nums.firstOrNull { it in -145..-30 }
                        val pci = nums.firstOrNull { it in 0..503 && it != earfcn }
                        cells.put(JSONObject().apply {
                            put("role", "扫频")
                            put("band", ProtocolParsers.earfcnToBand(earfcn))
                            put("earfcn", earfcn)
                            put("pci", pci ?: JSONObject.NULL)
                            put("rsrp_dbm", rsrp ?: JSONObject.NULL)
                            put("rsrq_db", JSONObject.NULL)
                            put("extra", payload.take(48))
                        })
                    }
                }
            }

            var srv = ProtocolParsers.parseSpengmdServing(s.sendAt("AT+SPENGMD=$activeSsys,6,0", timeoutMs = 1000))
            if (srv.length() == 0 && activeSsys != 0) {
                srv = ProtocolParsers.parseSpengmdServing(s.sendAt("AT+SPENGMD=0,6,0", timeoutMs = 1000))
            }
            val merged = JSONArray()
            if (srv.has("earfcn")) {
                merged.put(JSONObject().apply {
                    put("role", "主小区")
                    put("band", srv.optString("band").ifEmpty { ProtocolParsers.earfcnToBand(srv.optInt("earfcn")) })
                    put("earfcn", srv.optInt("earfcn"))
                    put("pci", srv.opt("pci") ?: JSONObject.NULL)
                    put("rsrp_dbm", srv.opt("rsrp_dbm") ?: JSONObject.NULL)
                    put("rsrq_db", srv.opt("rsrq_db") ?: JSONObject.NULL)
                    put("extra", srv.optString("dl_bw_mhz", "--"))
                })
            }
            for (i in 0 until cells.length()) merged.put(cells.getJSONObject(i))
            val nbs = ProtocolParsers.parseSpengmdNeighbors(s.sendAt("AT+SPENGMD=$activeSsys,6,6", timeoutMs = 1000))
            for (i in 0 until nbs.length()) {
                val nb = nbs.getJSONObject(i)
                merged.put(JSONObject().apply {
                    put("role", "邻区")
                    put("band", ProtocolParsers.earfcnToBand(nb.optInt("earfcn")))
                    put("earfcn", nb.optInt("earfcn"))
                    put("pci", nb.opt("pci") ?: JSONObject.NULL)
                    put("rsrp_dbm", nb.opt("rsrp_dbm") ?: JSONObject.NULL)
                    put("rsrq_db", nb.opt("rsrq_db") ?: JSONObject.NULL)
                    put("extra", "--")
                })
            }
            JSONObject().apply {
                put("ok", true)
                put("source", source)
                put("cells", merged)
                put("note", if (source == "netscan") "已完成底层 NETSCAN 扫频" else "当前固件禁用了主动 NETSCAN 扫频，已返回主服务小区与基带邻区实时扫描结果")
            }
        }
        return when (r) {
            is SessionResult.Ok -> r.value
            SessionResult.NotAttached -> JSONObject().put("ok", false).put("error", "未检测到 USB OTG 工程口")
            SessionResult.NeedsPermission -> JSONObject().put("ok", false).put("error", "尚未授予 USB OTG 权限")
            SessionResult.Busy -> JSONObject().put("ok", false).put("error", "DIAG 通道正忙")
            is SessionResult.Error -> JSONObject().put("ok", false).put("error", "扫频异常: ${r.message}")
        }
    }

    fun sendUssd(code: String): JSONObject {
        val clean = code.trim()
        if (!ProtocolParsers.RE_USSD_CODE.matcher(clean).matches()) {
            return JSONObject().put("ok", false).put("error", "USSD 代码仅支持数字、*、# 和 +")
        }
        return when (val r = withSession(blocking = true) { s ->
            s.selectSsys(null)
            val raw = s.sendAt("AT+CUSD=1,\"$clean\",15", timeoutMs = 6500, waitCusd = true)
            val m = ProtocolParsers.RE_CUSD.matcher(raw)
            if (m.find()) {
                val decoded = ProtocolParsers.decodeUssdText(m.group(2) ?: "", m.group(3))
                JSONObject().apply {
                    put("ok", true)
                    put("response", decoded.ifEmpty { raw })
                    put("status", m.group(1)?.toIntOrNull() ?: 0)
                }
            } else if ("ERROR" in raw.uppercase(Locale.US)) {
                JSONObject().put("ok", false).put("error", "运营商或当前卡不支持 USSD：$raw")
            } else {
                JSONObject().put("ok", true).put("response", raw.ifEmpty { "已发送，暂未收到网络返回" })
            }
        }) {
            is SessionResult.Ok -> r.value
            SessionResult.NotAttached -> JSONObject().put("ok", false).put("error", "未检测到 USB OTG 工程口")
            SessionResult.NeedsPermission -> JSONObject().put("ok", false).put("error", "尚未授予 USB OTG 权限")
            SessionResult.Busy -> JSONObject().put("ok", false).put("error", "DIAG 通道正忙")
            is SessionResult.Error -> JSONObject().put("ok", false).put("error", r.message)
        }
    }

    // ---- Watchdog-safe LTE Band Benchmark ----

    fun getBandBenchmarkStatus(): JSONObject = synchronized(benchLock) {
        JSONObject().apply {
            put("ok", true)
            put("running", benchRunning)
            put("current_band", benchCurrentBand ?: JSONObject.NULL)
            put("phase", benchPhase)
            put("completed", benchCompleted)
            put("total", benchTotal)
            put("results", JSONArray(benchResults.toString()))
            put("applied_band", benchAppliedBand ?: JSONObject.NULL)
            put("summary", benchSummary)
            put("error", benchError ?: JSONObject.NULL)
            put("started_at", benchStartedAt ?: JSONObject.NULL)
            put("finished_at", benchFinishedAt ?: JSONObject.NULL)
        }
    }

    fun stopBandBenchmark(): JSONObject {
        benchAbort.set(true)
        return JSONObject().put("ok", true).put("message", "已发送停止信号，测速将在当前频段结束后安全恢复原频段")
    }

    fun startBandBenchmark(
        bands: List<Int>,
        autoLockBest: Boolean,
        network: Network?,
        ssys: Int,
    ): Pair<Boolean, String> {
        val clean = bands.filter { it in ProtocolParsers.SUPPORTED_BANDS }.distinct().sorted()
        if (clean.isEmpty()) return false to "请至少勾选一个支持的 LTE 频段"
        if (!isDiagReady()) return false to "未检测到已授权的 USB OTG 工程口"
        val nowStr = SimpleDateFormat("HH:mm:ss", Locale.US).format(Date())
        synchronized(benchLock) {
            if (benchRunning) return false to "频段测速任务正在运行中"
            benchAbort.set(false)
            benchRunning = true
            benchCurrentBand = clean.first()
            benchPhase = "准备测速 ${clean.size} 个频段…"
            benchCompleted = 0
            benchTotal = clean.size
            benchResults = JSONArray()
            benchAppliedBand = null
            benchSummary = ""
            benchError = null
            benchStartedAt = nowStr
            benchFinishedAt = null
        }

        Thread({
            runBenchmarkWorker(clean, autoLockBest, network, if (ssys == 1) 1 else 0)
        }, "mifi-band-bench").apply { isDaemon = true }.start()
        return true to "已开始测速 ${clean.size} 个频段（约需 ${clean.size * 12} 秒）"
    }

    private fun benchWaitReg(timeoutMs: Long, ssys: Int): Pair<Boolean, JSONObject> {
        val deadline = System.currentTimeMillis() + timeoutMs
        var lastSrv = JSONObject()
        while (System.currentTimeMillis() < deadline && !benchAbort.get()) {
            val res = withSession(blocking = true) { s ->
                val cereg = s.sendAt("AT+CEREG?", timeoutMs = 900)
                var srv = ProtocolParsers.parseSpengmdServing(s.sendAt("AT+SPENGMD=$ssys,6,0", timeoutMs = 900))
                if (srv.length() == 0 && ssys != 0) {
                    srv = ProtocolParsers.parseSpengmdServing(s.sendAt("AT+SPENGMD=0,6,0", timeoutMs = 900))
                }
                cereg to srv
            }
            if (res is SessionResult.Ok) {
                val (cereg, srv) = res.value
                if (srv.length() > 0) lastSrv = srv
                if (ProtocolParsers.RE_CEREG_OK.matcher(cereg).find() && srv.optInt("band_num", 0) > 0 && srv.optInt("earfcn", 0) > 0) {
                    return true to srv
                }
            }
            Thread.sleep(800)
        }
        return false to lastSrv
    }

    private fun benchWaitWan(network: Network?, timeoutMs: Long = 5000L): Boolean {
        val deadline = System.currentTimeMillis() + timeoutMs
        val url = URL("https://mensura.cdn-apple.com/api/v1/gm/small")
        while (System.currentTimeMillis() < deadline && !benchAbort.get()) {
            var conn: HttpsURLConnection? = null
            try {
                conn = networkBinder.openHttpConnection(network, url) as HttpsURLConnection
                conn.connectTimeout = 1800
                conn.readTimeout = 1800
                conn.setRequestProperty("User-Agent", "Mozilla/5.0")
                conn.setRequestProperty("Connection", "close")
                val code = conn.responseCode
                conn.inputStream.use { it.readBytes() }
                if (code == 200) return true
            } catch (_: Exception) {
            } finally {
                conn?.disconnect()
            }
            Thread.sleep(400)
        }
        return false
    }

    private fun benchTcpPing(network: Network?): Pair<Double?, Double?> {
        val factory = networkBinder.socketFactory(network)
        val targets = listOf("223.5.5.5" to 80, "119.29.29.29" to 80)
        val rtts = mutableListOf<Long>()
        var fails = 0
        for (i in 0 until 4) {
            if (benchAbort.get()) break
            val (host, port) = targets[i % targets.size]
            var sock: Socket? = null
            try {
                val t0 = System.nanoTime()
                sock = factory.createSocket()
                sock.connect(InetSocketAddress(host, port), 1000)
                val dtMs = (System.nanoTime() - t0) / 1_000_000L
                rtts.add(dtMs)
            } catch (_: Exception) {
                fails++
            } finally {
                try {
                    sock?.close()
                } catch (_: Exception) {
                }
            }
            Thread.sleep(150)
        }
        val total = rtts.size + fails
        val avgRtt = if (rtts.isNotEmpty()) ((rtts.average() * 10.0).toInt() / 10.0) else null
        val lossPct = if (total > 0) ((fails * 1000.0 / total).toInt() / 10.0) else null
        return avgRtt to lossPct
    }

    private fun benchDownloadMbps(network: Network?): Double {
        val warmupMs = 400L
        val windowMs = 2600L
        val tStart = System.currentTimeMillis() + warmupMs
        val tEnd = tStart + windowMs
        val totalBytes = AtomicLong(0L)
        val url = URL("https://mensura.cdn-apple.com/api/v1/gm/large")

        val threads = (0 until 3).map {
            Thread({
                val buf = ByteArray(65536)
                while (System.currentTimeMillis() < tEnd && !benchAbort.get()) {
                    var conn: HttpsURLConnection? = null
                    try {
                        conn = networkBinder.openHttpConnection(network, url) as HttpsURLConnection
                        conn.connectTimeout = 3000
                        conn.readTimeout = 3000
                        conn.setRequestProperty("User-Agent", "Mozilla/5.0")
                        conn.setRequestProperty("Connection", "close")
                        if (conn.responseCode != 200) continue
                        conn.inputStream.use { ins ->
                            while (System.currentTimeMillis() < tEnd && !benchAbort.get()) {
                                val n = ins.read(buf)
                                if (n <= 0) break
                                if (System.currentTimeMillis() >= tStart) {
                                    totalBytes.addAndGet(n.toLong())
                                }
                            }
                        }
                    } catch (_: Exception) {
                        Thread.sleep(50)
                    } finally {
                        conn?.disconnect()
                    }
                }
            }, "mifi-bench-dl").apply {
                isDaemon = true
                start()
            }
        }
        for (t in threads) {
            val wait = (tEnd + 1200L - System.currentTimeMillis()).coerceAtLeast(200L)
            t.join(wait)
        }
        val mbps = totalBytes.get() * 8.0 / (windowMs / 1000.0) / 1e6
        return (mbps * 100.0).toInt() / 100.0
    }

    private fun runBenchmarkWorker(bands: List<Int>, autoLockBest: Boolean, network: Network?, ssys: Int) {
        var origBands: List<Int>? = null
        var bestBand: Int? = null
        var bestDl = -1.0
        var noSvcStreak = 0
        val results = JSONArray()

        try {
            val eng0 = getFullEngineering(blocking = true, simSlot = if (ssys == 1) 2 else 0)
            val bl0 = eng0.optJSONObject("band_lock")
            if (bl0 != null && !bl0.optBoolean("is_default", true)) {
                val arr = bl0.optJSONArray("enabled_bands")
                if (arr != null && arr.length() > 0) {
                    origBands = (0 until arr.length()).map { arr.getInt(it) }
                }
            }

            bands.forEachIndexed { idx, b ->
                if (benchAbort.get()) return@forEachIndexed
                synchronized(benchLock) {
                    benchCurrentBand = b
                    benchPhase = "正在测试 B$b（${idx + 1}/${bands.size}）"
                }

                // Reset firmware ~35s no-service SIM failover watchdog.
                if (noSvcStreak >= 2) {
                    synchronized(benchLock) { benchPhase = "短暂恢复默认频段以重置无服务看门狗…" }
                    setBandLock(origBands)
                    benchWaitReg(8000L, ssys)
                    noSvcStreak = 0
                }

                val (ok, _) = setBandLock(listOf(b))
                val (regOk, srv) = if (ok) benchWaitReg(9000L, ssys) else (false to JSONObject())
                val row = if (!regOk) {
                    noSvcStreak++
                    JSONObject().apply {
                        put("band", b); put("band_label", "B$b"); put("status", "无服务")
                        put("dl_bw_mhz", "--"); put("earfcn", JSONObject.NULL); put("pci", JSONObject.NULL)
                        put("rsrp_dbm", JSONObject.NULL); put("rsrq_db", JSONObject.NULL)
                        put("ping_ms", JSONObject.NULL); put("loss_pct", JSONObject.NULL)
                        put("dl_mbps", 0.0)
                    }
                } else {
                    noSvcStreak = 0
                    benchWaitWan(network, 5000L)
                    val (pingMs, lossPct) = benchTcpPing(network)
                    val dlMbps = if (!benchAbort.get()) benchDownloadMbps(network) else 0.0
                    if (dlMbps > bestDl) {
                        bestDl = dlMbps
                        bestBand = b
                    }
                    JSONObject().apply {
                        put("band", b); put("band_label", "B$b"); put("status", "正常")
                        put("dl_bw_mhz", srv.optString("dl_bw_mhz", "--"))
                        put("earfcn", srv.opt("earfcn") ?: JSONObject.NULL)
                        put("pci", srv.opt("pci") ?: JSONObject.NULL)
                        put("rsrp_dbm", srv.opt("rsrp_dbm") ?: JSONObject.NULL)
                        put("rsrq_db", srv.opt("rsrq_db") ?: JSONObject.NULL)
                        put("ping_ms", pingMs ?: JSONObject.NULL)
                        put("loss_pct", lossPct ?: JSONObject.NULL)
                        put("dl_mbps", dlMbps)
                    }
                }
                results.put(row)
                synchronized(benchLock) {
                    benchCompleted = idx + 1
                    benchResults = JSONArray(results.toString())
                }
            }
        } catch (exc: Exception) {
            synchronized(benchLock) { benchError = exc.message ?: exc.javaClass.simpleName }
        } finally {
            val aborted = benchAbort.get()
            val target = if (autoLockBest && bestBand != null && !aborted) listOf(bestBand!!) else origBands
            val desc = when {
                autoLockBest && bestBand != null && !aborted -> String.format(Locale.US, "已自动锁定最快频段 B%d（%.2f Mbps）", bestBand, bestDl)
                aborted -> "已取消测速并恢复原频段设置"
                else -> "已恢复原频段设置"
            }
            synchronized(benchLock) { benchPhase = "正在恢复频段并确认驻网…" }
            setBandLock(target)
            benchWaitReg(10000L, ssys)
            invalidateCache()
            val endStr = SimpleDateFormat("HH:mm:ss", Locale.US).format(Date())
            synchronized(benchLock) {
                benchRunning = false
                benchCurrentBand = null
                benchPhase = "done"
                benchAppliedBand = if (autoLockBest && !aborted) bestBand else null
                benchSummary = desc
                benchFinishedAt = endStr
            }
        }
    }
}
