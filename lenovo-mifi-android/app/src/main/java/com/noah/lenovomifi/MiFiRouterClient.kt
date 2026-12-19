package com.noah.lenovomifi

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.regex.Pattern
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import kotlin.math.roundToLong

class MiFiRouterClient(
    private val context: Context,
    val stateStore: AppStateStore,
    val networkBinder: MiFiNetworkBinder,
    val usbDiag: UsbDiagBridge,
    private val euicc: EuiccApduClient,
) {
    private val routerLock = Any()
    private val cacheLock = Any()
    private var authConfigCacheTs: Long = 0L
    private var authConfigCacheGw: String = ""
    private var authConfigCache: JSONObject? = null
    @Volatile
    private var lastKnownSimSlot: Int? = null
    private val backupsDir = File(context.applicationContext.filesDir, "backups")

    fun invalidateConfigCache() {
        synchronized(cacheLock) {
            authConfigCacheTs = 0L
            authConfigCache = null
        }
    }

    companion object {
        private val WEBUI_SEED_PATHS = listOf(
            "",
            "ap-x.rss",
            "xml/ui_mifi.xml",
            "properties/Messages.properties",
            "properties/Messages_cn.properties",
            "properties/Messages_en.properties",
            "js/rel/jquery.min.js?webroot=true",
            "js/jquery/jquery.i18n.properties-1.0.4.js?webroot=true",
            "js/rel/all-library.js",
            "js/rel/knockout-2.1.0.js",
            "js/rel/all-controls_mini.js",
            "js/rel/ajax_calls_mini.js",
            "js/rel/db_net_pb_ussd_wire_mini.js",
            "js/rel/internet_router_sms_mini.js",
            "js/rel/WebDavObj_mini.js",
            "css/styles_mini.css?webroot=true",
            "css/default.css?webroot=true",
            "css/common.css?webroot=true",
            "css/css.css?webroot=true",
            "css/chosen.css?webroot=true",
            "html/adminApp.html?webroot=true",
            "html/dashboard.html?webroot=true",
            "html/quick_setup.html?webroot=true",
            "html/home_network/connected_device.html?webroot=true",
            "html/home_network/mydhcp_settings.html?webroot=true",
            "html/phoneBook/MyphoneBook.html?webroot=true",
            "html/ussd/ussd.html?webroot=true",
            "html/wireless/wireless_mac_filters.html?webroot=true",
            "html/wireless/mywireless_network.html?webroot=true",
            "html/wireless/quickwireless.html?webroot=true",
            "html/internet/myinternet_connection.html?webroot=true",
            "html/internet/mytraffic_statistics.html?webroot=true",
            "html/internet/myobjApnSetting.html?webroot=true",
            "html/internet/data_usage_setting.html?webroot=true",
            "html/internet/myoperator_switch.html?webroot=true",
            "html/internet/esim_switch.html?webroot=true",
            "html/internet/esim_select.html?webroot=true",
            "html/router/user_management.html?webroot=true",
            "html/router/myuser_manage.html?webroot=true",
            "html/router/mysoftware_upgrade.html?webroot=true",
            "html/router/soft_tool.html?webroot=true",
            "html/router/reboot_router.html?webroot=true",
            "html/router/PowerOff_router.html?webroot=true",
            "html/SMS/MYSMS.html?webroot=true",
        )

        private val READONLY_SNAPSHOT_ENDPOINTS = listOf(
            "dashboard" to "jsonp_dashboard?callback=cb",
            "statistics" to "jsonp_statistics?callback=cb",
            "three_sim" to "jsonp_three_sim?callback=cb",
            "internetconn" to "jsonp_internetconn?callback=cb",
            "apn" to "jsonp_pin_apn_setting?callback=cb",
            "datausage" to "jsonp_datausagestatus?callback=cb",
            "lan" to "jsonp_lan?callback=cb",
            "devices" to "jsonp_device_management_all?callback=cb",
            "wifi" to "jsonp_uapxb_wlan_security_settings?callback=cb",
            "macfilter" to "jsonp_macfilterslist?callback=cb",
            "usbstatus1" to "jsonp_usbstatus1?callback=cb",
            "sms_page1" to "PageList?callback=cb&pageIndex=1",
        )
    }

    private fun urlEncode(s: String): String =
        URLEncoder.encode(s, "UTF-8").replace("+", "%20")

    private fun routerGetBytes(connInfo: MiFiConnection, path: String, timeoutMs: Int = 3500, retries: Int = 1): ByteArray {
        val url = URL("http://${connInfo.gateway}/${path.trimStart('/')}")
        var lastErr: Exception? = null
        for (attempt in 0..retries) {
            var http: HttpURLConnection? = null
            try {
                http = networkBinder.openHttpConnection(connInfo.network, url)
                http.requestMethod = "GET"
                http.connectTimeout = timeoutMs
                http.readTimeout = timeoutMs
                http.useCaches = false
                http.setRequestProperty("User-Agent", "lenovo-mifi-android")
                http.setRequestProperty("Connection", "close")
                val code = http.responseCode
                val stream = if (code in 200..299) http.inputStream else (http.errorStream ?: http.inputStream)
                return stream.use { it.readBytes() }
            } catch (exc: Exception) {
                lastErr = exc
                if (attempt < retries) {
                    try {
                        Thread.sleep(180)
                    } catch (_: InterruptedException) {
                    }
                }
            } finally {
                http?.disconnect()
            }
        }
        throw lastErr ?: IllegalStateException("GET failed: $url")
    }

    private fun routerGetText(connInfo: MiFiConnection, path: String, timeoutMs: Int = 3500, retries: Int = 1): String =
        String(routerGetBytes(connInfo, path, timeoutMs, retries), Charsets.UTF_8)

    private fun routerGetXmlLocked(connInfo: MiFiConnection, path: String, timeoutMs: Int = 3000): String =
        ProtocolParsers.extractJsonpPayload(routerGetText(connInfo, path, timeoutMs, retries = 1))

    private fun routerCallJsonLocked(connInfo: MiFiConnection, path: String, timeoutMs: Int = 4000): JSONObject =
        JSONObject(ProtocolParsers.extractJsonpPayload(routerGetText(connInfo, path, timeoutMs, retries = 0)))

    private fun routerLoginLocked(
        connInfo: MiFiConnection,
        user: String = "",
        password: String = "",
    ): Pair<Boolean, String> {
        val u = user.ifEmpty { stateStore.adminUser }
        val p = password.ifEmpty { stateStore.adminPassword }
        if (p.isEmpty()) {
            return false to "未配置后台密码（请点击「连接与密码」保存）"
        }
        val loginJson = ProtocolParsers.compactJson(
            JSONObject().put("username", u).put("password", p)
        )
        val raw = routerGetText(connInfo, "adminLogin?callback=cb&loginparam=${urlEncode(loginJson)}", timeoutMs = 3500, retries = 1)
        val obj = JSONObject(ProtocolParsers.extractJsonpPayload(raw))
        return if (obj.optInt("state", 0) == 1) true to "ok" else false to "后台登录密码错误"
    }

    private fun parseDevicesXml(xml: String): JSONArray {
        val arr = JSONArray()
        val p = Pattern.compile("<Item>(.*?)</Item>", Pattern.DOTALL)
        val m = p.matcher(xml)
        while (m.find()) {
            val blk = m.group(1) ?: continue
            val ip = ProtocolParsers.extractXmlTag(blk, "m__ip") ?: ""
            val mac = (ProtocolParsers.extractXmlTag(blk, "mac__address") ?: "").lowercase(Locale.US)
            val blockedRaw = (ProtocolParsers.extractXmlTag(blk, "blocked") ?: "").lowercase(Locale.US)
            val connRaw = (ProtocolParsers.extractXmlTag(blk, "connected") ?: "").lowercase(Locale.US)
            if (ip.isNotEmpty() || mac.isNotEmpty()) {
                arr.put(JSONObject().apply {
                    put("ip", ip.ifEmpty { "--" })
                    put("mac", mac.ifEmpty { "--" })
                    put("blocked", blockedRaw == "1" || blockedRaw == "true")
                    put("connected", if (connRaw.isEmpty()) true else (connRaw != "0" && connRaw != "false"))
                })
            }
        }
        return arr
    }

    private fun listBackups(): JSONArray {
        val arr = JSONArray()
        if (!backupsDir.exists()) return arr
        val files = backupsDir.listFiles { f -> f.isFile && f.name.endsWith(".zip") }
            ?.sortedByDescending { it.lastModified() }
            ?: return arr
        val fmt = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US)
        for (f in files) {
            arr.put(JSONObject().apply {
                put("name", f.name)
                put("size_bytes", f.length())
                put("created_at", fmt.format(Date(f.lastModified())))
            })
        }
        return arr
    }

    fun fetchOverview(full: Boolean = false): JSONObject {
        val conn = networkBinder.detectConnection()
        val disableCmhk = stateStore.disableCmhk
        val disableExt = stateStore.disableExternal
        val disabledSlots = stateStore.getDisabledSimSlots()
        val autoSwLocked = disableCmhk || disableExt
        val savedAutoSw = if (autoSwLocked) false else stateStore.simAutoSwitch

        val slotsArr = JSONArray()
        for ((idx, label) in ProtocolParsers.SIM_SLOT_LABELS) {
            slotsArr.put(JSONObject().apply {
                put("index", idx)
                put("label", label)
                put("disabled", idx in disabledSlots)
            })
        }

        val connJson = JSONObject().apply {
            put("mode", conn.mode)
            put("active_iface", conn.activeIface ?: JSONObject.NULL)
            put("ipv4", conn.ipv4 ?: JSONObject.NULL)
            put("ipv6", conn.ipv6 ?: JSONObject.NULL)
            put("gateway", conn.gateway)
            put("reachable", false)
        }

        val simJson = JSONObject().apply {
            put("sim_slot", JSONObject.NULL)
            put("sim_slot_label", "--")
            put("auto_switch", savedAutoSw)
            put("disable_cmhk", disableCmhk)
            put("disable_external", disableExt)
            put("disabled_slots", JSONArray(disabledSlots.sorted()))
            put("auto_switch_locked", autoSwLocked)
            put("slots", slotsArr)
        }

        val trafficJson = JSONObject()
        val mobileNetJson = JSONObject().apply {
            put("data_open", true)
            put("roaming", false)
            put("net_type", 2)
        }
        var apnJson = JSONObject()
        var wifiJson = JSONObject()
        var devicesArr = JSONArray()
        var macFilterJson = JSONObject().put("status", 0).put("macs", JSONArray())
        var lanJson = JSONObject()
        val netTuningJson = JSONObject().apply {
            put("mtu_v4", stateStore.mtuV4)
            put("mtu_v6", stateStore.mtuV6)
            put("host_mtu", conn.hostMtu ?: JSONObject.NULL)
            put("device_mtus", JSONObject())
        }
        val firewallJson = JSONObject().apply {
            put("chains", JSONObject().put("RX", 0).put("INPUT", 0).put("OUTPUT", 0).put("FORWARD", 0).put("TX", 0))
            put("total", 0)
            put("shield_enabled", stateStore.ipv6ShieldEnabled)
            put("rules", stateStore.getFirewallRules())
        }
        var authError: String? = null
        val dashJson = JSONObject()

        val result = JSONObject().apply {
            put("connection", connJson)
            put("dashboard", dashJson)
            put("traffic", trafficJson)
            put("sim", simJson)
            put("mobile_net", mobileNetJson)
            put("apn", apnJson)
            put("wifi", wifiJson)
            put("devices", devicesArr)
            put("mac_filter", macFilterJson)
            put("lan", lanJson)
            put("net_tuning", netTuningJson)
            put("firewall", firewallJson)
            put("engineering", JSONObject().put("available", false))
            put("backups", listBackups())
            put("auth_error", JSONObject.NULL)
            put("has_saved_password", stateStore.adminPassword.isNotEmpty())
            put("admin_user", stateStore.adminUser)
            put("custom_gateway", stateStore.customGateway)
        }

        synchronized(routerLock) {
            try {
                val xmlDash = routerGetXmlLocked(conn, "jsonp_dashboard?callback=cb")
                if ("<deviceinfo>" in xmlDash) {
                    connJson.put("reachable", true)
                    val rawNet = ProtocolParsers.extractXmlTag(xmlDash, "networkType")
                    val rsrpRaw = ProtocolParsers.parseIntToken(ProtocolParsers.extractXmlTag(xmlDash, "strengthDbm"))
                    val rsrp = rsrpRaw?.takeIf { it in -140..-30 }
                    val (quality, bars) = ProtocolParsers.signalRating(rsrp)
                    val batRaw = ProtocolParsers.parseIntToken(ProtocolParsers.extractXmlTag(xmlDash, "batteryPercent"))
                    val batPct = batRaw?.takeIf { it in 0..100 }
                    dashJson.apply {
                        put("network_label", ProtocolParsers.normalizeNetworkType(rawNet) ?: "--")
                        put("raw_network_type", (rawNet ?: "").trim().replace(Regex("\\s+"), " "))
                        put("rsrp_dbm", rsrp ?: JSONObject.NULL)
                        put("signal_bars", bars)
                        put("signal_quality", quality)
                        put("sinr_db", ProtocolParsers.parseIntToken(ProtocolParsers.extractXmlTag(xmlDash, "dashSinr")) ?: JSONObject.NULL)
                        put("band", ProtocolParsers.formatBand(ProtocolParsers.extractXmlTag(xmlDash, "dashBand")) ?: "--")
                        put("battery_pct", batPct ?: JSONObject.NULL)
                        put("is_charging", (ProtocolParsers.extractXmlTag(xmlDash, "isCharge") ?: "").equals("true", true))
                        put("client_count", ProtocolParsers.parseIntToken(ProtocolParsers.extractXmlTag(xmlDash, "hotcount")) ?: JSONObject.NULL)
                        put("uptime_str", ProtocolParsers.extractXmlTag(xmlDash, "functionTimes") ?: "--")
                        put("wan_ip", ProtocolParsers.extractXmlTag(xmlDash, "ipAddress") ?: "--")
                        put("ssid", ProtocolParsers.extractXmlTag(xmlDash, "wifihotname") ?: "--")
                        put("security", ProtocolParsers.extractXmlTag(xmlDash, "wifisafetype") ?: "--")
                        put("sw_version", ProtocolParsers.extractXmlTag(xmlDash, "swVersion") ?: "--")
                        put("hw_version", ProtocolParsers.extractXmlTag(xmlDash, "hwVersion") ?: "--")
                        put("dev_version", ProtocolParsers.extractXmlTag(xmlDash, "devVersion") ?: "--")
                        put("imei", ProtocolParsers.extractXmlTag(xmlDash, "imei") ?: "")
                        put("imsi", ProtocolParsers.extractXmlTag(xmlDash, "imsi") ?: "")
                        put("iccid", ProtocolParsers.extractXmlTag(xmlDash, "dashIccid") ?: "")
                        put("sn", ProtocolParsers.extractXmlTag(xmlDash, "sn") ?: "")
                        put("mac_address", ProtocolParsers.extractXmlTag(xmlDash, "macAddress") ?: "--")
                        put("has_sim", (ProtocolParsers.extractXmlTag(xmlDash, "issim") ?: "").equals("true", true))
                    }
                }
            } catch (exc: Exception) {
                result.put("error", "无法连接 ${conn.gateway}：${exc.message ?: exc.javaClass.simpleName}")
                // Still surface USB OTG permission prompt if device is attached.
                if (usbDiag.findMiFiUsbDevice() != null && !usbDiag.hasPermission()) {
                    result.put("engineering", JSONObject().apply {
                        put("available", false)
                        put("usb_attached", true)
                        put("usb_needs_permission", true)
                        put("reason", "已检测到随身 WiFi USB 工程口，请点击「授权 USB OTG」解锁硬件工程功能")
                    })
                }
                return result
            }

            try {
                val xmlStats = routerGetXmlLocked(conn, "jsonp_statistics?callback=cb")
                trafficJson.put("mifi_total", ProtocolParsers.formatTrafficStr(ProtocolParsers.extractXmlTag(xmlStats, "sumstatis")) ?: "--")
                trafficJson.put("lan_used", ProtocolParsers.formatTrafficStr(ProtocolParsers.extractXmlTag(xmlStats, "m__ip")) ?: "--")
                trafficJson.put("wifi_used", ProtocolParsers.formatTrafficStr(ProtocolParsers.extractXmlTag(xmlStats, "mac__address")) ?: "--")
                trafficJson.put("device_speed", ProtocolParsers.extractXmlTag(xmlStats, "speed") ?: "0 B/s")
            } catch (_: Exception) {
            }

            try {
                val xmlDu = routerGetXmlLocked(conn, "jsonp_datausagestatus?callback=cb")
                trafficJson.put("quota_limit_enabled", (ProtocolParsers.parseIntToken(ProtocolParsers.extractXmlTag(xmlDu, "dataLimit")) ?: 0) != 0)
                trafficJson.put("quota_used", ProtocolParsers.extractXmlTag(xmlDu, "totalUsed") ?: "0.0K")
                trafficJson.put("quota_allowance", ProtocolParsers.extractXmlTag(xmlDu, "allowanceData") ?: "0.0K")
            } catch (_: Exception) {
            }

            try {
                val xml3Sim = routerGetXmlLocked(conn, "jsonp_three_sim?callback=cb")
                val slot = ProtocolParsers.parseIntToken(ProtocolParsers.extractXmlTag(xml3Sim, "simIndex"))
                if (slot != null && slot in ProtocolParsers.SIM_SLOT_LABELS) {
                    simJson.put("sim_slot", slot)
                    simJson.put("sim_slot_label", ProtocolParsers.SIM_SLOT_LABELS[slot])
                    lastKnownSimSlot = slot
                }
                val rawAs = ProtocolParsers.extractXmlTag(xml3Sim, "autoSwitch")
                if (rawAs != null && !autoSwLocked) {
                    simJson.put("auto_switch", rawAs.equals("true", true) || rawAs == "1")
                }
            } catch (_: Exception) {
            }

            // Authenticated config getters (cached 15s unless full=true)
            val nowCfg = System.currentTimeMillis()
            val cachedSnap = synchronized(cacheLock) {
                if (!full && authConfigCache != null && authConfigCacheGw == conn.gateway && (nowCfg - authConfigCacheTs) < 15_000L) {
                    JSONObject(authConfigCache!!.toString())
                } else null
            }
            if (cachedSnap != null) {
                authError = if (cachedSnap.isNull("auth_error")) null else cachedSnap.optString("auth_error")
                cachedSnap.optJSONObject("mobile_net")?.let { mn ->
                    mn.keys().forEach { k -> mobileNetJson.put(k, mn.get(k)) }
                }
                apnJson = cachedSnap.optJSONObject("apn") ?: JSONObject()
                wifiJson = cachedSnap.optJSONObject("wifi") ?: JSONObject()
                devicesArr = cachedSnap.optJSONArray("devices") ?: JSONArray()
                macFilterJson = cachedSnap.optJSONObject("mac_filter") ?: macFilterJson
                lanJson = cachedSnap.optJSONObject("lan") ?: JSONObject()
            } else {
                try {
                    val (ok, msg) = routerLoginLocked(conn)
                    if (!ok) authError = msg
                } catch (exc: Exception) {
                    authError = exc.message ?: "鉴权异常"
                }

                try {
                    val xmlNet = routerGetXmlLocked(conn, "jsonp_internetconn?callback=cb")
                    val nt = ProtocolParsers.parseIntToken(ProtocolParsers.extractXmlTag(xmlNet, "netType"))
                    mobileNetJson.put("data_open", (ProtocolParsers.extractXmlTag(xmlNet, "isDataOpen") ?: "").equals("true", true))
                    mobileNetJson.put("roaming", (ProtocolParsers.extractXmlTag(xmlNet, "isRoaming") ?: "").equals("true", true))
                    mobileNetJson.put("net_type", if (nt == 1 || nt == 2) nt else 2)
                    mobileNetJson.put("has_sim", (ProtocolParsers.extractXmlTag(xmlNet, "issim") ?: "").equals("true", true))
                } catch (_: Exception) {
                }

                try {
                    val xmlApn = routerGetXmlLocked(conn, "jsonp_pin_apn_setting?callback=cb")
                    apnJson = JSONObject().apply {
                        put("name", ProtocolParsers.extractXmlTagRaw(xmlApn, "mApnname"))
                        put("apn", ProtocolParsers.extractXmlTagRaw(xmlApn, "mApnapn"))
                        put("user", ProtocolParsers.extractXmlTagRaw(xmlApn, "mApnuser"))
                        put("password", ProtocolParsers.extractXmlTagRaw(xmlApn, "mApnpassword"))
                        put("auth_type", ProtocolParsers.extractXmlTagRaw(xmlApn, "mApnauthtype").ifEmpty { "0" })
                        put("protocol", ProtocolParsers.extractXmlTagRaw(xmlApn, "mApnp").ifEmpty { "IPV4V6" })
                        put("mcc", ProtocolParsers.extractXmlTagRaw(xmlApn, "mApnmcc"))
                        put("mnc", ProtocolParsers.extractXmlTagRaw(xmlApn, "mApnmnc"))
                    }
                } catch (_: Exception) {
                }

                try {
                    val xmlWifi = routerGetXmlLocked(conn, "jsonp_uapxb_wlan_security_settings?callback=cb")
                    val isClose = (ProtocolParsers.extractXmlTag(xmlWifi, "isClose") ?: "").equals("true", true)
                    wifiJson = JSONObject().apply {
                        put("ssid", ProtocolParsers.unescapeWifiField(ProtocolParsers.extractXmlTagRaw(xmlWifi, "m__ip")))
                        put("password", ProtocolParsers.unescapeWifiField(ProtocolParsers.extractXmlTagRaw(xmlWifi, "mac__address")))
                        put("max_clients", ProtocolParsers.parseIntToken(ProtocolParsers.extractXmlTag(xmlWifi, "maxnum")) ?: 10)
                        put("hide_ssid", (ProtocolParsers.extractXmlTag(xmlWifi, "isHide") ?: "").equals("true", true))
                        put("wifi_enabled", !isClose)
                    }
                } catch (_: Exception) {
                }

                try {
                    devicesArr = parseDevicesXml(routerGetXmlLocked(conn, "jsonp_device_management_all?callback=cb"))
                } catch (_: Exception) {
                }

                try {
                    val xmlMac = routerGetXmlLocked(conn, "jsonp_macfilterslist?callback=cb")
                    val macStatus = ProtocolParsers.parseIntToken(ProtocolParsers.extractXmlTag(xmlMac, "macStatus")) ?: 0
                    val allMac = ProtocolParsers.extractXmlTagRaw(xmlMac, "allMac")
                    val macs = allMac.split(",").map { it.trim().lowercase(Locale.US) }.filter { it.isNotEmpty() }.take(10)
                    macFilterJson = JSONObject().put("status", if (macStatus == 2) 2 else 0).put("macs", JSONArray(macs))
                } catch (_: Exception) {
                }

                try {
                    val xmlLan = routerGetXmlLocked(conn, "jsonp_lan?callback=cb")
                    lanJson = JSONObject().apply {
                        put("gateway_ip", ProtocolParsers.extractXmlTag(xmlLan, "m__ip") ?: conn.gateway)
                        put("dhcp_start", ProtocolParsers.extractXmlTag(xmlLan, "ipstart") ?: "192.168.0.2")
                        put("dhcp_end", ProtocolParsers.extractXmlTag(xmlLan, "ipend") ?: "192.168.0.99")
                    }
                } catch (_: Exception) {
                }

                synchronized(cacheLock) {
                    authConfigCacheTs = nowCfg
                    authConfigCacheGw = conn.gateway
                    authConfigCache = JSONObject().apply {
                        put("auth_error", authError ?: JSONObject.NULL)
                        put("mobile_net", JSONObject(mobileNetJson.toString()))
                        put("apn", JSONObject(apnJson.toString()))
                        put("wifi", JSONObject(wifiJson.toString()))
                        put("devices", JSONArray(devicesArr.toString()))
                        put("mac_filter", JSONObject(macFilterJson.toString()))
                        put("lan", JSONObject(lanJson.toString()))
                    }
                }
            }
        }

        // Enforce slot-disable auto-evacuation back to slot 0.
        val curSlotObj = simJson.opt("sim_slot")
        val curSlot = if (curSlotObj is Int) curSlotObj else null
        if (connJson.optBoolean("reachable") && curSlot != null && curSlot in disabledSlots) {
            val (evacOk, _) = switchSimAndWait(conn, 0, maxWaitMs = 18000L, autoSwitch = false)
            if (evacOk) {
                simJson.put("sim_slot", 0)
                simJson.put("sim_slot_label", ProtocolParsers.SIM_SLOT_LABELS[0])
            }
        }

        // 64-bit monthly quota tracking & firmware-safe cutoff guard (> 2 GB).
        val qEnabled = stateStore.quotaEnabled
        val qVal = stateStore.quotaValue
        val qUnit = stateStore.quotaUnit
        var qBytes = stateStore.quotaBytes
        if (qBytes <= 0L) {
            val fwAllow = ProtocolParsers.parseTrafficBytes(trafficJson.optString("quota_allowance"))
            qBytes = if (fwAllow > 0L) fwAllow else (qVal * (if (qUnit == "GB") 1024.0 * 1024 * 1024 else 1024.0 * 1024)).roundToLong()
        }
        val usedBytes = maxOf(
            ProtocolParsers.parseTrafficBytes(trafficJson.optString("mifi_total")),
            ProtocolParsers.parseTrafficBytes(trafficJson.optString("quota_used")),
        )
        val qPct = if (qBytes > 0L) ((minOf(100.0, usedBytes * 100.0 / qBytes) * 100.0).toInt() / 100.0) else 0.0
        val remBytes = (qBytes - usedBytes).coerceAtLeast(0L)
        val quotaTripped = qEnabled && qBytes > ProtocolParsers.INT32_MAX_BYTES && usedBytes >= qBytes
        if (quotaTripped && mobileNetJson.optBoolean("data_open", true)) {
            try {
                synchronized(routerLock) {
                    if (routerLoginLocked(conn).first) {
                        routerGetText(conn, "postnetwork?callback=cb&postnetwork=${urlEncode("{type:2,roaming:1,isdataopen:0}")}", timeoutMs = 4000, retries = 0)
                        mobileNetJson.put("data_open", false)
                    }
                }
            } catch (_: Exception) {
            }
        }
        trafficJson.apply {
            put("quota_limit_enabled", qEnabled)
            put("quota_value", qVal)
            put("quota_unit", qUnit)
            put("quota_bytes", qBytes)
            put("used_bytes", usedBytes)
            put("quota_pct", qPct)
            put("quota_tripped", quotaTripped)
            put("quota_used_str", ProtocolParsers.formatBytesHuman(usedBytes))
            put("quota_allowance_str", ProtocolParsers.formatBytesHuman(qBytes))
            put("quota_remaining_str", ProtocolParsers.formatBytesHuman(remBytes))
        }

        // USB OTG engineering telemetry (works even over Wi-Fi if OTG cable is also connected).
        val eng = if (usbDiag.findMiFiUsbDevice() != null) {
            usbDiag.getCachedEngineering(force = false, simSlot = if (simJson.opt("sim_slot") is Int) simJson.getInt("sim_slot") else null)
        } else {
            JSONObject().apply {
                put("available", false)
                put("reason", "当前为纯 Wi-Fi 连接；用 USB-C OTG 线直连手机后自动解锁锁频、温度、USSD 与实体 eSIM 管理")
            }
        }

        // Merge per-station traffic & rate limits into devices list.
        val stMap = mutableMapOf<String, JSONObject>()
        eng.optJSONArray("stations")?.let { arr ->
            for (i in 0 until arr.length()) {
                val obj = arr.getJSONObject(i)
                val macL = obj.optString("mac").lowercase(Locale.US)
                if (macL.isNotEmpty()) stMap[macL] = obj
            }
        }
        val localIp = conn.ipv4 ?: ""
        val seenMacs = mutableSetOf<String>()
        val mergedDevices = JSONArray()
        for (i in 0 until devicesArr.length()) {
            val d = devicesArr.getJSONObject(i)
            val macL = d.optString("mac").lowercase(Locale.US)
            seenMacs.add(macL)
            val extra = stMap[macL]
            val dIp = d.optString("ip").ifEmpty { extra?.optString("ip") ?: "--" }
            val isSelf = localIp.isNotEmpty() && dIp == localIp
            mergedDevices.put(JSONObject().apply {
                put("ip", dIp)
                put("mac", d.optString("mac", "--"))
                put("blocked", d.optBoolean("blocked", false))
                put("connected", d.optBoolean("connected", true))
                put("down_bytes", extra?.optLong("down_bytes", 0L) ?: 0L)
                put("up_bytes", extra?.optLong("up_bytes", 0L) ?: 0L)
                put("up_limit", extra?.opt("up_limit") ?: JSONObject.NULL)
                put("down_limit", extra?.opt("down_limit") ?: JSONObject.NULL)
                put("is_self", isSelf)
                put("conn_type", if (isSelf && conn.mode == "usb") "USB" else "Wi-Fi")
            })
        }
        for ((macL, extra) in stMap) {
            if (macL in seenMacs) continue
            val dIp = extra.optString("ip").ifEmpty { "--" }
            val isSelf = localIp.isNotEmpty() && dIp == localIp
            mergedDevices.put(JSONObject().apply {
                put("ip", dIp); put("mac", macL); put("blocked", false); put("connected", true)
                put("down_bytes", extra.optLong("down_bytes", 0L)); put("up_bytes", extra.optLong("up_bytes", 0L))
                put("up_limit", extra.opt("up_limit") ?: JSONObject.NULL); put("down_limit", extra.opt("down_limit") ?: JSONObject.NULL)
                put("is_self", isSelf); put("conn_type", if (isSelf && conn.mode == "usb") "USB" else "Wi-Fi")
            })
        }

        // Sync live MTU & IP filter summary + reboot-persistent re-sync.
        val netMtus = eng.optJSONObject("netinfo_mtus")
        if (netMtus != null && netMtus.length() > 0) {
            netTuningJson.put("device_mtus", netMtus)
            val rndis = netMtus.optJSONObject("USB_RNDIS")
            if (rndis != null) {
                if (rndis.has("mtu_v4")) netTuningJson.put("mtu_v4", rndis.optInt("mtu_v4"))
                if (rndis.has("mtu_v6")) netTuningJson.put("mtu_v6", rndis.optInt("mtu_v6"))
            }
        }
        eng.optJSONObject("ipfilter_chains")?.let {
            firewallJson.put("chains", it)
            firewallJson.put("total", eng.optInt("ipfilter_total", 0))
        }

        if (eng.optBoolean("available") && !eng.optBoolean("busy")) {
            val savedRules = stateStore.getFirewallRules()
            if (savedRules.length() > 0 && eng.optInt("ipfilter_total", 0) == 0) {
                var restored = 0
                for (i in 0 until savedRules.length()) {
                    if (usbDiag.applyIpfilterRule("add", savedRules.getJSONObject(i)).first) restored++
                }
                if (restored > 0) {
                    firewallJson.put("total", restored)
                    usbDiag.invalidateCache()
                }
            }
            val sV4 = stateStore.mtuV4
            val sV6 = stateStore.mtuV6
            val rndisNow = netMtus?.optJSONObject("USB_RNDIS")
            if ((sV4 != 1500 || sV6 != 1500) && rndisNow != null) {
                if (rndisNow.optInt("mtu_v4", 1500) == 1500 && rndisNow.optInt("mtu_v6", 1500) == 1500) {
                    if (usbDiag.setMtu(sV4, sV6).first) {
                        netTuningJson.put("mtu_v4", sV4)
                        netTuningJson.put("mtu_v6", sV6)
                        usbDiag.invalidateCache()
                    }
                }
            }
        }

        result.put("apn", apnJson)
        result.put("wifi", wifiJson)
        result.put("devices", mergedDevices)
        result.put("mac_filter", macFilterJson)
        result.put("lan", lanJson)
        result.put("engineering", eng)
        result.put("auth_error", authError ?: JSONObject.NULL)
        return result
    }

    private fun readCurrentSimSlot(conn: MiFiConnection): Int? = synchronized(routerLock) {
        try {
            val xml = routerGetXmlLocked(conn, "jsonp_three_sim?callback=cb")
            val slot = ProtocolParsers.parseIntToken(ProtocolParsers.extractXmlTag(xml, "simIndex"))
            if (slot != null && slot in ProtocolParsers.SIM_SLOT_LABELS) slot else null
        } catch (_: Exception) {
            null
        }
    }

    private fun readDashboardCardSnapshot(conn: MiFiConnection): Pair<Boolean?, String> = synchronized(routerLock) {
        try {
            val xml = routerGetXmlLocked(conn, "jsonp_dashboard?callback=cb")
            val rawIssim = ProtocolParsers.extractXmlTag(xml, "issim")
            val issim = rawIssim?.equals("true", true)
            val iccid = (ProtocolParsers.extractXmlTag(xml, "dashIccid") ?: "").trim()
            issim to iccid
        } catch (_: Exception) {
            null to ""
        }
    }

    private fun switchSimAndWait(
        conn: MiFiConnection,
        slot: Int,
        maxWaitMs: Long = 22000L,
        autoSwitch: Boolean? = null,
        forcePost: Boolean = false,
    ): Pair<Boolean, String> {
        val asFlag = autoSwitch ?: stateStore.simAutoSwitch
        val asInt = if (asFlag) 1 else 0
        val curSlot = readCurrentSimSlot(conn)
        if (curSlot == slot && !forcePost) {
            return true to "已处于 ${ProtocolParsers.SIM_SLOT_LABELS[slot]}"
        }
        if (curSlot == slot && forcePost) {
            synchronized(routerLock) {
                val (ok, msg) = routerLoginLocked(conn)
                if (!ok) return false to msg
                val param = ProtocolParsers.compactJson(JSONObject().put("index", slot.toString()).put("autoswitch", asInt))
                try {
                    val res = routerCallJsonLocked(conn, "post3sim?callback=cb&post3sim=${urlEncode(param)}")
                    if (res.optInt("state", 0) == 1) {
                        usbDiag.alignSsysForSlot(slot)
                        return true to "已更新自动回跳设置（${if (asFlag) "开启" else "关闭"}）"
                    }
                } catch (exc: Exception) {
                    return false to "更新自动回跳失败: ${exc.message}"
                }
            }
            return false to "设备拒绝了自动回跳设置，请稍后重试"
        }

        val (_, prevIccid) = readDashboardCardSnapshot(conn)
        var switched = false
        for (i in 0 until 8) {
            if (readCurrentSimSlot(conn) == slot) {
                switched = true
                break
            }
            synchronized(routerLock) {
                val (ok, msg) = routerLoginLocked(conn)
                if (!ok) return false to msg
                val param = ProtocolParsers.compactJson(JSONObject().put("index", slot.toString()).put("autoswitch", asInt))
                try {
                    val res = routerCallJsonLocked(conn, "post3sim?callback=cb&post3sim=${urlEncode(param)}")
                    if (res.optInt("state", 0) == 1) {
                        switched = true
                    }
                } catch (_: Exception) {
                }
            }
            if (switched) break
            Thread.sleep(1500)
        }
        if (!switched) return false to "切卡指令繁忙或未生效，请稍后重试"

        val deadline = System.currentTimeMillis() + maxWaitMs
        var reached = false
        while (System.currentTimeMillis() < deadline) {
            if (readCurrentSimSlot(conn) == slot) {
                reached = true
                break
            }
            Thread.sleep(600)
        }
        if (!reached) return false to "等待卡槽切换完成超时"

        val swapDeadline = System.currentTimeMillis() + 12000L
        var emptySince: Long? = null
        while (System.currentTimeMillis() < swapDeadline) {
            val (issim, curIccid) = readDashboardCardSnapshot(conn)
            if (issim == true && curIccid.isNotEmpty() && curIccid != prevIccid) break
            if (issim == false || curIccid.isEmpty()) {
                if (emptySince == null) emptySince = System.currentTimeMillis()
                else if (System.currentTimeMillis() - emptySince >= 4000L) break
            } else {
                emptySince = null
            }
            Thread.sleep(700)
        }
        Thread.sleep(800)
        usbDiag.alignSsysForSlot(slot)
        usbDiag.invalidateCache()
        return true to "已切换至 ${ProtocolParsers.SIM_SLOT_LABELS[slot]}"
    }

    // ---- API Endpoints ----

    fun apiAuthLogin(body: JSONObject): Pair<Int, JSONObject> {
        val username = body.optString("username", "admin").trim().ifEmpty { "admin" }
        val password = body.optString("password", "").trim()
        val customGw = body.optString("gateway", "").trim()
        if (password.isEmpty()) return 400 to JSONObject().put("ok", false).put("error", "请输入后台管理密码")
        if (customGw.isNotEmpty() && !ProtocolParsers.isValidIpv4(customGw)) {
            return 400 to JSONObject().put("ok", false).put("error", "网关 IPv4 地址格式无效")
        }
        val baseConn = networkBinder.detectConnection()
        val targetConn = if (customGw.isNotEmpty()) baseConn.copy(gateway = customGw) else baseConn
        val loginRes = synchronized(routerLock) {
            try {
                routerLoginLocked(targetConn, username, password)
            } catch (_: Exception) {
                stateStore.adminUser = username
                stateStore.adminPassword = password
                stateStore.customGateway = customGw
                return 200 to JSONObject()
                    .put("ok", true)
                    .put("verified", false)
                    .put("message", "凭据已保存，连接随身 WiFi 后将自动登录")
            }
        }
        if (!loginRes.first) {
            return 401 to JSONObject().put("ok", false).put("error", loginRes.second.ifEmpty { "后台登录密码错误，请重新确认" })
        }
        stateStore.adminUser = username
        stateStore.adminPassword = password
        stateStore.customGateway = customGw
        return 200 to JSONObject().put("ok", true).put("verified", true).put("message", "后台登录验证通过，凭据已保存")
    }

    fun apiSwitchSim(body: JSONObject): Pair<Int, JSONObject> {
        val slot = body.optInt("slot", -1)
        if (slot !in ProtocolParsers.SIM_SLOT_LABELS) return 400 to err("无效的卡槽编号")
        val disabled = stateStore.getDisabledSimSlots()
        if (slot in disabled) return 403 to err("${ProtocolParsers.SIM_SLOT_LABELS[slot]} 已被禁用，请先关闭对应的禁用开关")
        var forcePost = false
        var autoSw: Boolean? = null
        if (body.has("auto_switch")) {
            autoSw = if (disabled.isNotEmpty()) false else body.optBoolean("auto_switch", false)
            val prev = stateStore.simAutoSwitch
            stateStore.simAutoSwitch = autoSw
            forcePost = (autoSw != prev)
        }
        val conn = networkBinder.detectConnection()
        val (ok, msg) = switchSimAndWait(conn, slot, maxWaitMs = 22000L, autoSwitch = autoSw, forcePost = forcePost)
        if (!ok) {
            val code = if ("密码" in msg || "鉴权" in msg || "登录" in msg) 401 else 502
            return code to err(msg)
        }
        return 200 to okMsg(msg)
    }

    fun apiSetSimPolicy(body: JSONObject): Pair<Int, JSONObject> {
        val disCmhk = if (body.has("disable_cmhk")) body.optBoolean("disable_cmhk") else stateStore.disableCmhk
        val disExt = if (body.has("disable_external")) body.optBoolean("disable_external") else stateStore.disableExternal
        val prevAs = stateStore.simAutoSwitch
        val anyDis = disCmhk || disExt
        val autoSw = if (anyDis) false else (if (body.has("auto_switch")) body.optBoolean("auto_switch") else prevAs)

        stateStore.disableCmhk = disCmhk
        stateStore.disableExternal = disExt
        stateStore.simAutoSwitch = autoSw
        invalidateConfigCache()

        val conn = networkBinder.detectConnection()
        if (conn.mode == "usb" || conn.mode == "wifi") {
            val curSlot = lastKnownSimSlot ?: readCurrentSimSlot(conn)
            if ((curSlot == 1 && disCmhk) || (curSlot == 2 && disExt)) {
                val (okEv, errEv) = switchSimAndWait(conn, 0, maxWaitMs = 20000L, autoSwitch = false, forcePost = true)
                invalidateConfigCache()
                return if (okEv) {
                    lastKnownSimSlot = 0
                    200 to JSONObject().apply {
                        put("ok", true); put("evacuated_to", 0)
                        put("disable_cmhk", disCmhk); put("disable_external", disExt); put("auto_switch", false)
                        put("message", "已禁用 ${ProtocolParsers.SIM_SLOT_LABELS[curSlot]}，并自动切回 ${ProtocolParsers.SIM_SLOT_LABELS[0]}")
                    }
                } else {
                    502 to err("策略已保存，但自动切回失败：$errEv")
                }
            }
            if (curSlot != null && curSlot in ProtocolParsers.SIM_SLOT_LABELS && autoSw != prevAs && stateStore.adminPassword.isNotEmpty()) {
                synchronized(routerLock) {
                    try {
                        if (routerLoginLocked(conn).first) {
                            val param = ProtocolParsers.compactJson(JSONObject().put("index", curSlot.toString()).put("autoswitch", if (autoSw) 1 else 0))
                            routerCallJsonLocked(conn, "post3sim?callback=cb&post3sim=${urlEncode(param)}", timeoutMs = 2000)
                        }
                    } catch (_: Exception) {
                    }
                }
            }
        }
        val msg = "${if (disCmhk) "CMHK 已禁用" else "CMHK 已允许"} · ${if (disExt) "外置卡已禁用" else "外置卡已允许"}"
        return 200 to JSONObject().apply {
            put("ok", true); put("evacuated_to", JSONObject.NULL)
            put("disable_cmhk", disCmhk); put("disable_external", disExt); put("auto_switch", autoSw)
            put("message", msg)
        }
    }

    fun apiSetNetwork(body: JSONObject): Pair<Int, JSONObject> {
        val netType = body.optInt("net_type", 2)
        if (netType != 1 && netType != 2) return 400 to err("网络制式参数无效")
        val roaming = if (body.optBoolean("roaming", false)) 1 else 0
        val dataOpen = if (body.optBoolean("data_open", false)) 1 else 0
        val conn = networkBinder.detectConnection()
        synchronized(routerLock) {
            val (ok, msg) = routerLoginLocked(conn)
            if (!ok) return 401 to err(msg)
            val rawObj = "{type:$netType,roaming:$roaming,isdataopen:$dataOpen}"
            routerGetText(conn, "postnetwork?callback=cb&postnetwork=${urlEncode(rawObj)}", timeoutMs = 4000, retries = 0)
        }
        if (dataOpen == 1 && usbDiag.isDiagReady()) {
            usbDiag.ensureDataServiceEnabled()
        }
        return 200 to okMsg("移动网络设置已应用")
    }

    fun apiSetApn(body: JSONObject): Pair<Int, JSONObject> {
        val conn = networkBinder.detectConnection()
        synchronized(routerLock) {
            val (ok, msg) = routerLoginLocked(conn)
            if (!ok) return 401 to err(msg)
            val curXml = routerGetXmlLocked(conn, "jsonp_pin_apn_setting?callback=cb")
            fun keep(tag: String) = ProtocolParsers.extractXmlTagRaw(curXml, tag)
            val proto = body.optString("protocol", keep("mApnp").ifEmpty { "IPV4V6" })
            val apnVal = body.optString("apn", keep("mApnapn")).trim()
            if (apnVal.isEmpty()) return 400 to err("APN 名称不能为空")
            val row = JSONObject().apply {
                put("mApnname", body.optString("name", keep("mApnname")).trim())
                put("mApnapn", apnVal)
                put("mApnproxy", keep("mApnproxy"))
                put("mApnport", keep("mApnport").ifEmpty { "0" })
                put("mApnuser", body.optString("user", keep("mApnuser")).trim())
                put("mApnpassword", body.optString("password", keep("mApnpassword")))
                put("mApnserver", keep("mApnserver"))
                put("mApnmmsc", keep("mApnmmsc"))
                put("mApnmmsproxy", keep("mApnmmsproxy"))
                put("mApnmmsport", keep("mApnmmsport").ifEmpty { "0" })
                put("mApnmcc", body.optString("mcc", keep("mApnmcc")).trim())
                put("Apnmnc", body.optString("mnc", keep("mApnmnc")).trim())
                put("mApnauthtype", body.optString("auth_type", keep("mApnauthtype").ifEmpty { "0" }))
                put("mApntype", keep("mApntype"))
                put("mApnrp", proto)
                put("apnroamtype", proto)
                put("Apnmvnotype", keep("Apnmvnotype"))
            }
            val res = routerCallJsonLocked(conn, "postApnList?callback=cb&apnList=${urlEncode(ProtocolParsers.compactJson(row))}")
            if (res.optInt("state", 0) != 1) return 502 to err("APN 设置未生效")
        }
        return 200 to okMsg("APN 设置已保存")
    }

    fun apiSetWifi(body: JSONObject): Pair<Int, JSONObject> {
        val ssid = body.optString("ssid", "").trim()
        val password = body.optString("password", "")
        val maxClients = body.optInt("max_clients", 32)
        val hideSsid = body.optBoolean("hide_ssid", false)
        val wifiEnabled = body.optBoolean("wifi_enabled", true)

        if (ssid.length !in 1..31) return 400 to err("Wi-Fi 名称长度需在 1–31 个字符之间")
        if (" " in ssid || ProtocolParsers.RE_BAD_WIFI_CHARS.matcher(ssid).find()) return 400 to err("Wi-Fi 名称不能包含空格或特殊符号")
        if (password.length !in 8..60) return 400 to err("Wi-Fi 密码长度需在 8–60 个字符之间")
        if (" " in password || "\"" in password || "'" in password) return 400 to err("Wi-Fi 密码不能包含空格或引号")
        if (maxClients !in 1..32) return 400 to err("最大接入数需在 1–32 之间")

        val conn = networkBinder.detectConnection()
        synchronized(routerLock) {
            val (ok, msg) = routerLoginLocked(conn)
            if (!ok) return 401 to err(msg)
            // Firmware inversion: isClose=1 keeps Wi-Fi ON, isClose=0 turns Wi-Fi OFF.
            val param = JSONObject().apply {
                put("username", ssid); put("password", password)
                put("maxcount", maxClients.toString()); put("iswifihot", "1")
                put("wifitype", 4); put("bandtype", 0)
                put("isHide", if (hideSsid) 1 else 0)
                put("isClose", if (wifiEnabled) 1 else 0)
            }
            val res = routerCallJsonLocked(conn, "changeWifi?callback=cb&wifiparam=${urlEncode(param.toString())}", timeoutMs = 6000)
            if (res.optInt("state", 0) != 1) return 502 to err("Wi-Fi 设置未生效")
        }
        return 200 to okMsg("Wi-Fi 设置已保存，无线设备将短暂重连")
    }

    fun apiSetMacFilter(body: JSONObject): Pair<Int, JSONObject> {
        val status = body.optInt("status", 0)
        if (status != 0 && status != 2) return 400 to err("仅支持停用 (0) 或黑名单拒绝 (2)")
        val rawArr = body.optJSONArray("macs") ?: JSONArray()
        val macs = mutableListOf<String>()
        val seen = mutableSetOf<String>()
        for (i in 0 until rawArr.length()) {
            val m = rawArr.optString(i, "").trim().lowercase(Locale.US)
            if (m.isEmpty()) continue
            if (!ProtocolParsers.RE_MAC.matcher(m).matches()) return 400 to err("非法的 MAC 地址: $m")
            if (seen.add(m)) {
                macs.add(m)
                if (macs.size >= 10) break
            }
        }
        val arr = JSONArray()
        for (i in 0 until 10) arr.put(JSONObject().put("id", i).put("mac", if (i < macs.size) macs[i] else ""))
        arr.put(JSONObject().put("macstatus", status))
        val conn = networkBinder.detectConnection()
        synchronized(routerLock) {
            val (ok, msg) = routerLoginLocked(conn)
            if (!ok) return 401 to err(msg)
            routerGetText(conn, "wirelessmacfilters?callback=cb&macfiltersparm=${urlEncode(arr.toString())}", timeoutMs = 4000, retries = 0)
        }
        return 200 to okMsg("MAC 过滤规则已更新")
    }

    fun apiSetDhcp(body: JSONObject): Pair<Int, JSONObject> {
        val gwIp = body.optString("gateway_ip", "").trim()
        val startIp = body.optString("dhcp_start", "").trim()
        val endIp = body.optString("dhcp_end", "").trim()
        val pg = ProtocolParsers.parseLanIp(gwIp)
        val ps = ProtocolParsers.parseLanIp(startIp)
        val pe = ProtocolParsers.parseLanIp(endIp)
        if (pg == null || ps == null || pe == null) return 400 to err("仅支持 192.168.x.y 网段（末位 1–254）")
        if (!(pg[2] == ps[2] && ps[2] == pe[2])) return 400 to err("网关与 DHCP 地址池必须处于同一网段")
        if (ps[3] > pe[3]) return 400 to err("起始地址不能大于结束地址")
        if (pg[3] in ps[3]..pe[3]) return 400 to err("网关地址不能落在 DHCP 分配范围之内")

        val conn = networkBinder.detectConnection()
        synchronized(routerLock) {
            val (ok, msg) = routerLoginLocked(conn)
            if (!ok) return 401 to err(msg)
            val param = JSONObject().put("ipaddress", gwIp).put("ipstart", startIp).put("ipend", endIp)
            val res = routerCallJsonLocked(conn, "dhcpdata?callback=cb&dhcp=${urlEncode(param.toString())}")
            if (res.optInt("state", 0) != 1) return 502 to err("DHCP 设置未生效")
        }
        return 200 to okMsg("局域网设置已保存，请重启随身 WiFi 使新网段生效")
    }

    fun apiGetSms(page: Int): Pair<Int, JSONObject> {
        val p = page.coerceAtLeast(1)
        val conn = networkBinder.detectConnection()
        val obj = synchronized(routerLock) {
            val (ok, msg) = routerLoginLocked(conn)
            if (!ok) return 401 to err(msg)
            routerCallJsonLocked(conn, "PageList?callback=cb&pageIndex=$p", timeoutMs = 5000)
        }
        val items = JSONArray()
        val data = obj.optJSONArray("data") ?: JSONArray()
        for (i in 0 until data.length()) {
            val row = data.getJSONObject(i)
            items.put(JSONObject().apply {
                put("id", row.opt("messageid"))
                put("phone", row.optString("phoneNumber", ""))
                put("content", row.optString("smsContent", ""))
                put("date", row.optString("smsDate", ""))
            })
        }
        return 200 to JSONObject().apply {
            put("ok", true)
            put("cur_page", obj.optInt("curPage", p))
            put("total_page", obj.optInt("totalPage", 1))
            put("total_records", obj.optInt("totalRecords", items.length()))
            put("items", items)
        }
    }

    fun apiSendSms(body: JSONObject): Pair<Int, JSONObject> {
        val phone = body.optString("phone", "").trim()
        val content = body.optString("content", "").trim()
        if (phone.isEmpty() || content.isEmpty()) return 400 to err("收件号码和短信内容不能为空")
        val conn = networkBinder.detectConnection()
        synchronized(routerLock) {
            val (ok, msg) = routerLoginLocked(conn)
            if (!ok) return 401 to err(msg)
            val param = JSONObject().put("pnumber", phone).put("content", content)
            val res = routerCallJsonLocked(conn, "PostMessageList?callback=cb&MessageList=${urlEncode(param.toString())}", timeoutMs = 5000)
            if (res.optInt("state", 0) != 1) return 502 to err("短信提交失败（可能该卡不支持发短信或号码无效）")
        }
        return 200 to okMsg("短信已提交发送")
    }

    fun apiDeleteSms(body: JSONObject): Pair<Int, JSONObject> {
        val ids = body.optJSONArray("ids") ?: JSONArray()
        val page = body.optInt("page", 1).coerceAtLeast(1)
        if (ids.length() == 0) return 400 to err("请选择要删除的短信")
        val arr = JSONArray()
        for (i in 0 until ids.length()) arr.put(JSONObject().put("id", ids.getInt(i)).put("curpage", page))
        val conn = networkBinder.detectConnection()
        synchronized(routerLock) {
            val (ok, msg) = routerLoginLocked(conn)
            if (!ok) return 401 to err(msg)
            val res = routerCallJsonLocked(conn, "DeleteList?callback=cb&deleList=${urlEncode(arr.toString())}", timeoutMs = 4000)
            if (res.optInt("state", 0) != 1) return 502 to err("删除短信失败")
        }
        return 200 to okMsg("已删除选中短信")
    }

    fun apiChangePassword(body: JSONObject): Pair<Int, JSONObject> {
        val oldPw = body.optString("old_password", "").trim()
        val newPw = body.optString("new_password", "").trim()
        if (oldPw.isEmpty() || newPw.isEmpty()) return 400 to err("旧密码与新密码不能为空")
        if (!ProtocolParsers.RE_ALNUM.matcher(oldPw).matches() || !ProtocolParsers.RE_ALNUM.matcher(newPw).matches()) {
            return 400 to err("密码仅支持英文字母或数字")
        }
        if (newPw.length !in 4..20) return 400 to err("新密码长度需在 4–20 位之间")
        val conn = networkBinder.detectConnection()
        synchronized(routerLock) {
            val (ok, msg) = routerLoginLocked(conn, password = oldPw)
            if (!ok) return 401 to err(msg)
            val param = JSONObject().put("olapsd", oldPw).put("newpsd", newPw)
            val res = routerCallJsonLocked(conn, "modifyUser?callback=cb&modifyparam=${urlEncode(param.toString())}")
            if (res.optInt("state", 0) != 1) return 400 to err("旧密码错误或修改被拒绝")
        }
        stateStore.adminPassword = newPw
        return 200 to okMsg("后台密码已修改，并同步更新本机凭据")
    }

    fun apiDevicePower(body: JSONObject): Pair<Int, JSONObject> {
        val action = body.optString("action", "").trim()
        if (action != "reboot" && action != "poweroff") return 400 to err("未知电源操作")
        val endpoint = if (action == "reboot") "jsonp_reset?callback=cb" else "jsonp_power_off?callback=cb"
        val conn = networkBinder.detectConnection()
        synchronized(routerLock) {
            val (ok, msg) = routerLoginLocked(conn)
            if (!ok) return 401 to err(msg)
            try {
                routerGetText(conn, endpoint, timeoutMs = 3000, retries = 0)
            } catch (_: Exception) {
            }
        }
        return 200 to okMsg(if (action == "reboot") "正在重启随身 WiFi" else "正在关机")
    }

    fun apiSetQuota(body: JSONObject): Pair<Int, JSONObject> {
        val enabled = body.optBoolean("enabled", true)
        val unit = body.optString("unit", "GB").trim().uppercase(Locale.US)
        if (unit != "GB" && unit != "MB") return 400 to err("单位仅支持 GB 或 MB")
        val amount = body.optDouble("amount", Double.NaN)
        if (amount.isNaN() || amount !in 0.1..100000.0) return 400 to err("额度需在 0.1–100000 之间")

        val bytesVal = (amount * (if (unit == "GB") 1024.0 * 1024 * 1024 else 1024.0 * 1024)).roundToLong()
        stateStore.quotaEnabled = enabled
        stateStore.quotaValue = amount
        stateStore.quotaUnit = unit
        stateStore.quotaBytes = bytesVal

        // Firmware 32-bit signed int protection (~2.00 GB max).
        val useFwLimit = enabled && bytesVal <= ProtocolParsers.INT32_MAX_BYTES
        var fwSynced = false
        var usedBytes = 0L
        val conn = networkBinder.detectConnection()
        try {
            synchronized(routerLock) {
                if (routerLoginLocked(conn).first) {
                    val param = if (useFwLimit) {
                        JSONObject().put("dataLimit", true).put("settingData", bytesVal)
                    } else {
                        JSONObject().put("dataLimit", false).put("settingData", 0)
                    }
                    val res = routerCallJsonLocked(conn, "datausage?callback=cb&datausageparam=${urlEncode(param.toString())}")
                    fwSynced = res.optInt("state", 0) == 1
                    try {
                        val xmlStats = routerGetXmlLocked(conn, "jsonp_statistics?callback=cb")
                        usedBytes = ProtocolParsers.parseTrafficBytes(ProtocolParsers.extractXmlTag(xmlStats, "sumstatis"))
                    } catch (_: Exception) {
                    }
                    if (!enabled || usedBytes < bytesVal) {
                        try {
                            routerGetText(conn, "postnetwork?callback=cb&postnetwork=${urlEncode("{type:2,roaming:1,isdataopen:1}")}", timeoutMs = 4000, retries = 0)
                        } catch (_: Exception) {
                        }
                    }
                }
            }
        } catch (_: Exception) {
        }

        if ((!enabled || usedBytes < bytesVal) && usbDiag.isDiagReady()) {
            usbDiag.ensureDataServiceEnabled()
        }

        val amountStr = if (amount % 1.0 == 0.0) amount.toLong().toString() else amount.toString()
        val note = when {
            bytesVal > ProtocolParsers.INT32_MAX_BYTES -> "（已使用本机精确 64 位配额追踪；已关闭原厂 32 位硬件断网以免误断）"
            fwSynced && useFwLimit -> "（已同步至路由器硬件上限）"
            else -> ""
        }
        return 200 to JSONObject().put("ok", true).put("fw_synced", fwSynced).put("message", "月度配额已保存：$amountStr $unit$note")
    }

    fun apiEsimStatus(force: Boolean): Pair<Int, JSONObject> {
        val conn = networkBinder.detectConnection()
        val diagReady = usbDiag.isDiagReady()
        val simSlot = when {
            !diagReady && lastKnownSimSlot != null -> lastKnownSimSlot
            conn.mode == "usb" || conn.mode == "wifi" -> readCurrentSimSlot(conn)
            else -> null
        }
        return 200 to euicc.readStatus(simSlot, force, stateStore.disableExternal)
    }

    fun apiEsimAction(body: JSONObject): Pair<Int, JSONObject> {
        val action = body.optString("action", "").trim()
        if (action !in setOf("enable", "disable", "delete", "nickname", "download")) {
            return 400 to err("未知的 eSIM 操作")
        }
        if (action == "download") {
            return 400 to err("手机端暂不支持直接向 SM-DP+ 下载新套餐（需完整 TLS/RSP 协议栈 lpac）；请在电脑端管理面板执行写入，手机端可正常查看、启用、禁用、删除与改备注")
        }
        if (!body.optBoolean("force_current_slot", false)) {
            if (stateStore.disableExternal) return 403 to err("外置插拔卡已被禁用，请先解除禁用后再操作实体 eSIM")
            val conn = networkBinder.detectConnection()
            if (readCurrentSimSlot(conn) != 2) {
                val (ok, msg) = switchSimAndWait(conn, 2, maxWaitMs = 18000L, autoSwitch = false)
                if (!ok) return 502 to err("$msg，已阻止操作以免误动内置卡")
            }
        }
        val iccid = body.optString("iccid", "").trim()
        if (!iccid.matches(Regex("^\\d{18,22}$"))) return 400 to err("ICCID 格式无效")
        val (ok, msg) = when (action) {
            "enable" -> euicc.enableProfile(iccid)
            "disable" -> euicc.disableProfile(iccid)
            "delete" -> euicc.deleteProfile(iccid)
            "nickname" -> euicc.setNickname(iccid, body.optString("nickname", "").trim())
            else -> false to "未知操作"
        }
        return (if (ok) 200 else 502) to (if (ok) okMsg(msg) else err(msg))
    }

    fun apiEngBands(body: JSONObject): Pair<Int, JSONObject> {
        val (ok, msg) = if (body.optBoolean("reset", false)) {
            usbDiag.setBandLock(null)
        } else {
            val arr = body.optJSONArray("bands") ?: return 400 to err("bands 参数必须为数组")
            usbDiag.setBandLock((0 until arr.length()).map { arr.getInt(it) })
        }
        usbDiag.invalidateCache()
        return (if (ok) 200 else 502) to (if (ok) okMsg(msg) else err(msg))
    }

    fun apiEngCelllock(body: JSONObject): Pair<Int, JSONObject> {
        val (ok, msg) = if (body.optBoolean("unlock", false)) {
            usbDiag.setCellLock(null, null)
        } else {
            if (!body.has("earfcn") || body.isNull("earfcn") || body.optString("earfcn").isEmpty()) {
                return 400 to err("请输入 EARFCN 频点")
            }
            val earfcn = body.optInt("earfcn", -1)
            val pci = if (body.has("pci") && !body.isNull("pci") && body.optString("pci").isNotEmpty()) body.optInt("pci") else null
            usbDiag.setCellLock(earfcn, pci)
        }
        usbDiag.invalidateCache()
        return (if (ok) 200 else 502) to (if (ok) okMsg(msg) else err(msg))
    }

    fun apiEngWifiAdv(body: JSONObject): Pair<Int, JSONObject> {
        val (ok, msg) = usbDiag.setWifiAdvanced(
            channel = body.optInt("channel", 0),
            apIsolation = body.optBoolean("ap_isolation", false),
            autoOffSec = body.optInt("auto_off_sec", 0),
            dns1 = body.optString("dns1", "192.168.0.1").trim(),
            dns2 = body.optString("dns2", "192.168.0.1").trim(),
            countryCode = body.optString("country_code", "CN").trim().uppercase(Locale.US),
        )
        usbDiag.invalidateCache()
        return (if (ok) 200 else 400) to (if (ok) okMsg(msg) else err(msg))
    }

    fun apiEngPowerPolicy(body: JSONObject): Pair<Int, JSONObject> {
        val (ok, msg) = usbDiag.setPowerPolicy(body.optBoolean("auto_power_on", false), body.optBoolean("sleep_enabled", false))
        usbDiag.invalidateCache()
        return (if (ok) 200 else 502) to (if (ok) okMsg(msg) else err(msg))
    }

    fun apiEngRatelimit(body: JSONObject): Pair<Int, JSONObject> {
        val mac = body.optString("mac", "").trim().lowercase(Locale.US)
        val up = body.optInt("up_limit", 0).takeIf { it > 0 }
        val dn = body.optInt("down_limit", 0).takeIf { it > 0 }
        val (ok, msg) = usbDiag.setStationRatelimit(mac, up, dn)
        usbDiag.invalidateCache()
        return (if (ok) 200 else 400) to (if (ok) okMsg(msg) else err(msg))
    }

    fun apiEngNetscan(body: JSONObject): Pair<Int, JSONObject> {
        val res = usbDiag.runNetscan(body.optInt("max_cells", 12), body.optInt("min_rssi", -120))
        return (if (res.optBoolean("ok", false)) 200 else 502) to res
    }

    fun apiEngBenchStart(body: JSONObject): Pair<Int, JSONObject> {
        val arr = body.optJSONArray("bands") ?: return 400 to err("请至少勾选一个要测速的频段")
        if (arr.length() == 0) return 400 to err("请至少勾选一个要测速的频段")
        val bands = (0 until arr.length()).map { arr.getInt(it) }
        val conn = networkBinder.detectConnection()
        val curSlot = readCurrentSimSlot(conn)
        if (curSlot != null && curSlot in ProtocolParsers.SIM_SLOT_LABELS) {
            switchSimAndWait(conn, curSlot, maxWaitMs = 6000L, autoSwitch = false, forcePost = true)
        }
        val (ok, msg) = usbDiag.startBandBenchmark(
            bands = bands,
            autoLockBest = body.optBoolean("auto_lock_best", true),
            network = conn.network,
            ssys = if (curSlot == 2) 1 else 0,
        )
        return (if (ok) 200 else 409) to (if (ok) okMsg(msg) else err(msg))
    }

    fun apiEngBenchStop(): Pair<Int, JSONObject> = 200 to usbDiag.stopBandBenchmark()

    fun apiEngBenchStatus(): Pair<Int, JSONObject> = 200 to usbDiag.getBandBenchmarkStatus()

    fun apiEngMtu(body: JSONObject): Pair<Int, JSONObject> {
        val v4 = if (body.has("mtu_v4") && !body.isNull("mtu_v4") && body.optString("mtu_v4").isNotEmpty()) body.optInt("mtu_v4") else null
        val v6 = if (body.has("mtu_v6") && !body.isNull("mtu_v6") && body.optString("mtu_v6").isNotEmpty()) body.optInt("mtu_v6") else null
        val (ok, msg) = usbDiag.setMtu(v4, v6)
        if (ok) {
            v4?.let { stateStore.mtuV4 = it }
            v6?.let { stateStore.mtuV6 = it }
        }
        usbDiag.invalidateCache()
        return (if (ok) 200 else 400) to (if (ok) okMsg(msg) else err(msg))
    }

    fun apiEngFirewall(body: JSONObject): Pair<Int, JSONObject> {
        val action = body.optString("action", "").trim()
        val rules = stateStore.getFirewallRules()
        if (action == "toggle_ipv6_shield") {
            val enabled = body.optBoolean("enabled", false)
            val op = if (enabled) "add" else "del"
            val presets = AppStateStore.ipv6ShieldRules()
            for (r in presets) {
                val (ok, msg) = usbDiag.applyIpfilterRule(op, r)
                if (!ok && enabled) return 502 to err(msg)
            }
            val next = JSONArray()
            if (enabled) presets.forEach { next.put(it) }
            for (i in 0 until rules.length()) {
                val r = rules.getJSONObject(i)
                if (!r.optBoolean("preset", false)) next.put(r)
            }
            stateStore.ipv6ShieldEnabled = enabled
            stateStore.setFirewallRules(next)
            usbDiag.invalidateCache()
            return 200 to okMsg(if (enabled) "已开启公网 IPv6 高危入站硬件拦截" else "已关闭公网 IPv6 高危入站拦截")
        }
        if (action == "add_rule") {
            val family = body.optString("family", "ipv6").lowercase(Locale.US)
            val proto = body.optInt("proto", 6)
            val pStart = body.optInt("port_start", 1)
            val pEnd = body.optInt("port_end", pStart)
            val act = body.optString("rule_action", "deny").lowercase(Locale.US)
            val chain = body.optString("chain", "RX").uppercase(Locale.US)
            val protoName = when (proto) { 6 -> "TCP"; 17 -> "UDP"; else -> "ICMP" }
            val rule = JSONObject().apply {
                put("id", "custom-${System.currentTimeMillis()}")
                put("family", family); put("proto", proto)
                put("port_start", pStart); put("port_end", pEnd)
                put("action", act); put("chain", chain); put("preset", false)
                put("label", "${family.uppercase(Locale.US)} $protoName $pStart-$pEnd")
            }
            val (ok, msg) = usbDiag.applyIpfilterRule("add", rule)
            if (!ok) return 400 to err(msg)
            rules.put(rule)
            stateStore.setFirewallRules(rules)
            usbDiag.invalidateCache()
            return 200 to okMsg("已添加硬件防火墙规则")
        }
        if (action == "delete_rule") {
            val rid = body.optString("id", "").trim()
            var target: JSONObject? = null
            val next = JSONArray()
            var hasPreset = false
            for (i in 0 until rules.length()) {
                val r = rules.getJSONObject(i)
                if (r.optString("id") == rid) target = r
                else {
                    next.put(r)
                    if (r.optBoolean("preset", false)) hasPreset = true
                }
            }
            if (target == null) return 404 to err("未找到该规则")
            val (ok, msg) = usbDiag.applyIpfilterRule("del", target)
            if (!ok) return 502 to err(msg)
            stateStore.setFirewallRules(next)
            if (target.optBoolean("preset", false) && !hasPreset) stateStore.ipv6ShieldEnabled = false
            usbDiag.invalidateCache()
            return 200 to okMsg("已删除防火墙规则")
        }
        return 400 to err("未知防火墙操作")
    }

    fun apiEngUssd(body: JSONObject): Pair<Int, JSONObject> {
        val res = usbDiag.sendUssd(body.optString("code", ""))
        return (if (res.optBoolean("ok", false)) 200 else 400) to res
    }

    fun runFirmwareBackup(): Pair<Int, JSONObject> {
        val conn = networkBinder.detectConnection()
        backupsDir.mkdirs()
        val ts = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())
        var fwTag = "Stoneoim-V1.6"
        val downloaded = JSONObject()
        val skipped = JSONArray()
        val imageRefs = linkedSetOf<String>()
        val zipEntries = linkedMapOf<String, ByteArray>()

        synchronized(routerLock) {
            val (loginOk, loginMsg) = routerLoginLocked(conn)
            if (!loginOk) return 401 to err("无法登录随身 WiFi 后台：$loginMsg")

            try {
                val dashXml = routerGetXmlLocked(conn, "jsonp_dashboard?callback=cb")
                val sw = ProtocolParsers.extractXmlTag(dashXml, "swVersion") ?: ""
                val safeSw = sw.replace(Regex("[^A-Za-z0-9._-]+"), "")
                if (safeSw.isNotEmpty()) fwTag = "Stoneoim-$safeSw"
            } catch (_: Exception) {
            }

            fun saveAsset(fetchPath: String): Boolean {
                val cleanRel = fetchPath.substringBefore('?').trimStart('/').ifEmpty { "index.html" }
                if (downloaded.has(cleanRel)) return true
                val data = try {
                    routerGetBytes(conn, fetchPath, timeoutMs = 4500, retries = 1)
                } catch (exc: Exception) {
                    skipped.put(JSONObject().put("path", fetchPath).put("reason", exc.message ?: "error"))
                    return false
                }
                if (data.isEmpty()) {
                    skipped.put(JSONObject().put("path", fetchPath).put("reason", "empty"))
                    return false
                }
                zipEntries["webui/$cleanRel"] = data
                val sha = MessageDigest.getInstance("SHA-256").digest(data).joinToString("") { "%02x".format(it) }
                downloaded.put(cleanRel, JSONObject().put("source", fetchPath).put("bytes", data.size).put("sha256", sha))
                if (cleanRel.endsWith(".html") || cleanRel.endsWith(".css") || cleanRel.endsWith(".js") || cleanRel.endsWith(".xml")) {
                    val m = ProtocolParsers.RE_IMAGE_REF.matcher(String(data, Charsets.UTF_8))
                    while (m.find()) imageRefs.add(m.group(0)!!)
                }
                return true
            }

            for (seed in WEBUI_SEED_PATHS) {
                saveAsset(seed)
                Thread.sleep(30)
            }
            for (img in imageRefs) {
                if (!saveAsset(img)) saveAsset("$img?webroot=true")
                Thread.sleep(20)
            }

            val endpointsObj = JSONObject()
            for ((key, ep) in READONLY_SNAPSHOT_ENDPOINTS) {
                try {
                    val raw = routerGetText(conn, ep, timeoutMs = 3500, retries = 1)
                    endpointsObj.put(key, JSONObject().put("endpoint", ep).put("ok", true).put("payload", ProtocolParsers.extractJsonpPayload(raw)))
                } catch (exc: Exception) {
                    endpointsObj.put(key, JSONObject().put("endpoint", ep).put("ok", false).put("error", exc.message ?: "error"))
                }
                Thread.sleep(30)
            }
            val snapBytes = JSONObject().apply {
                put("captured_at", SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).format(Date()))
                put("gateway", conn.gateway)
                put("firmware_tag", fwTag)
                put("endpoints", endpointsObj)
            }.toString(2).toByteArray(Charsets.UTF_8)
            zipEntries["config_snapshot.json"] = snapBytes

            val totalBytes = zipEntries.values.sumOf { it.size.toLong() }
            val runName = "$fwTag-$ts"
            val manifestBytes = JSONObject().apply {
                put("name", runName); put("firmware_tag", fwTag); put("gateway", conn.gateway)
                put("created_at", SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).format(Date()))
                put("file_count", downloaded.length()); put("skipped_count", skipped.length())
                put("total_bytes", totalBytes); put("files", downloaded); put("skipped", skipped)
            }.toString(2).toByteArray(Charsets.UTF_8)
            zipEntries["manifest.json"] = manifestBytes

            val zipFile = File(backupsDir, "$runName.zip")
            ZipOutputStream(FileOutputStream(zipFile)).use { zos ->
                for ((entryName, bytes) in zipEntries) {
                    zos.putNextEntry(ZipEntry("$runName/$entryName"))
                    zos.write(bytes)
                    zos.closeEntry()
                }
            }
            return 200 to JSONObject().apply {
                put("ok", true)
                put("name", zipFile.name)
                put("file_count", downloaded.length())
                put("skipped_count", skipped.length())
                put("total_bytes", totalBytes)
                put("archive_size_bytes", zipFile.length())
            }
        }
    }

    private fun okMsg(msg: String) = JSONObject().put("ok", true).put("message", msg)
    private fun err(msg: String) = JSONObject().put("ok", false).put("error", msg)
}
