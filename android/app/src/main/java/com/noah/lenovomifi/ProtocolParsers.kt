package com.noah.lenovomifi

import org.json.JSONArray
import org.json.JSONObject
import org.json.JSONTokener
import java.io.ByteArrayOutputStream
import java.net.Inet4Address
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.Locale
import java.util.regex.Pattern
import kotlin.math.roundToInt
import kotlin.math.roundToLong

object ProtocolParsers {
    const val DEFAULT_GW = "192.168.0.1"
    const val USB_VENDOR_ID = 0x1782
    const val USB_PRODUCT_ID = 0x4D27
    const val FACTORY_FDD_LO = 213
    const val FACTORY_FDD_HI = 2056
    const val FACTORY_TDD = 416
    const val INT32_MAX_BYTES = 2147483647L

    val SUPPORTED_BANDS = listOf(1, 3, 5, 7, 8, 20, 28, 38, 40, 41)
    val FDD_LO_BITS = mapOf(1 to 1, 3 to 4, 5 to 16, 7 to 64, 8 to 128)
    val FDD_HI_BITS = mapOf(20 to 8, 28 to 2048)
    val TDD_BITS = mapOf(38 to 32, 40 to 128, 41 to 256)
    val ALLOWED_COUNTRY_CODES = setOf("CN", "HK", "JP", "US", "CA", "DE")

    val SIM_SLOT_LABELS = mapOf(
        0 to "内置移动 (eSIM1)",
        1 to "内置 CMHK (eSIM2)",
        2 to "外置插拔卡",
    )

    private val CARRIER_MAP = mapOf(
        "CMCC" to "移动",
        "CUCC" to "联通",
        "UNICOM" to "联通",
        "CTCC" to "电信",
        "TELECOM" to "电信",
        "CBN" to "广电",
    )

    private val BW_MAP = mapOf(
        "0" to "1.4 MHz",
        "1" to "3 MHz",
        "2" to "5 MHz",
        "3" to "10 MHz",
        "4" to "15 MHz",
        "5" to "20 MHz",
    )

    private val SAFE_EXACT_AT = setOf("AT", "ATE0", "ATE1", "ATI", "ATQ0", "ATV1")
    private val BLOCKED_AT_PREFIXES = listOf(
        "ATD",
        "AT+EUICC=",
        "AT+SIMCROSS=",
        "AT+FORMAT",
        "AT+RMFILE",
        "AT+RMTREE",
        "AT+WRFILE",
        "AT+NVOPERATE",
        "AT+AUTODLOADER",
        "AT+WRITEEFUSE",
        "AT+ETSRESET",
    )

    private val RE_JSONP_WRAP = Pattern.compile("^\\s*[A-Za-z0-9_$.]+\\s*\\((.*)\\)\\s*;?\\s*$", Pattern.DOTALL)
    private val RE_TRAFFIC_STR = Pattern.compile("^\\s*([\\d.]+)\\s*([KMGT]?B?)\\s*$", Pattern.CASE_INSENSITIVE)
    private val RE_INT_TOKEN = Pattern.compile("-?\\d+")
    val RE_MAC = Pattern.compile("^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")
    val RE_ALNUM = Pattern.compile("^[A-Za-z0-9]+$")
    val RE_BAD_WIFI_CHARS = Pattern.compile("[`~!@#\$^&*()=|{}':;,\\[\\].<>/?~！@#￥\\\\…&*（）——|{}【】‘；：”’。，、？\"']")
    val RE_IMAGE_REF = Pattern.compile("(?:images|image)/[A-Za-z0-9_./-]+\\.(?:png|jpg|jpeg|gif|svg|ico|bmp|webp)", Pattern.CASE_INSENSITIVE)
    val RE_USSD_CODE = Pattern.compile("^[0-9*#+]{1,40}$")
    val RE_CESQ = Pattern.compile("\\+CESQ:\\s*(\\d+),(\\d+),(\\d+),(\\d+),(\\d+),(\\d+)")
    val RE_CCED = Pattern.compile("\\+CCED:\\s*(\\d+),(\\d+),([0-9A-Fa-f]+),([0-9A-Fa-f]+),(\\d+),(\\d+),(\\d+),(\\d+)")
    val RE_NEIGHBOR_TUPLE = Pattern.compile("(\\d+),(\\d+),(-?\\d+),(-?\\d+),(-?\\d+),(-?\\d+),(-?\\d+),(-?\\d+),(-?\\d+),(-?\\d+),(-?\\d+),(-?\\d+),(-?\\d+)")
    val RE_SPLBAND = Pattern.compile("\\+SPLBAND:\\s*(\\d+),(\\d+),(\\d+),(\\d+),(\\d+)")
    val RE_SPFRQ = Pattern.compile("\\+SPFRQ:\\s*(\\d+),(\\d+),(\\d+),(\\d+)")
    val RE_CUSD = Pattern.compile("\\+CUSD:\\s*(\\d+)(?:,\"([^\"]*)\"(?:,(\\d+))?)?")
    val RE_CSIM = Pattern.compile("\\+CSIM:\\s*(\\d+),\"?([0-9A-Fa-f]+)\"?")
    val RE_CCHO_RESP = Pattern.compile("\\+CCHO:\\s*(\\d+)")
    val RE_STATION_TRAFFIC = Pattern.compile("Station\\d+\\s+mac\\s+\\[([0-9A-Fa-f:]{17})]:\\s*downlink:(\\d+),\\s*uplink:(\\d+)", Pattern.CASE_INSENSITIVE)
    val RE_IPFILTER_CHAIN = Pattern.compile("\\+IPFILTER:(\\d+)\\s+for\\s+chain\\s+(\\w+)", Pattern.CASE_INSENSITIVE)
    val RE_HSSCCODE = Pattern.compile("\\+HSSCCODE:\\s*([A-Z]{2})", Pattern.CASE_INSENSITIVE)
    val RE_NETINFO_IFACE = Pattern.compile("iface\\((\\d+)\\).*?desc\\(([^)]+)\\)", Pattern.CASE_INSENSITIVE)
    val RE_NETINFO_MTU = Pattern.compile("^\\s*mtu\\s*-\\s*(\\d+)", Pattern.CASE_INSENSITIVE)
    val RE_NETINFO_MTU6 = Pattern.compile("^\\s*ip6_mtu\\s*-\\s*(\\d+)", Pattern.CASE_INSENSITIVE)
    val RE_CEREG_OK = Pattern.compile("\\+CEREG:\\s*\\d+,([15])\\b")
    val RE_IPV4_SIMPLE = Pattern.compile("^\\d{1,3}(?:\\.\\d{1,3}){3}$")

    // ---- JSONP / XML / formatting ----

    fun compactJson(obj: Any): String = when (obj) {
        is JSONObject -> obj.toString()
        is JSONArray -> obj.toString()
        else -> obj.toString()
    }

    fun extractJsonpPayload(text: String): String {
        val m = RE_JSONP_WRAP.matcher(text)
        if (!m.matches()) return text.trim()
        val inner = (m.group(1) ?: "").trim()
        if (inner.startsWith("\"")) {
            return try {
                val decoded = JSONTokener(inner).nextValue()
                if (decoded is String) decoded else inner.removeSurrounding("\"")
            } catch (_: Exception) {
                inner.removeSurrounding("\"")
            }
        }
        return inner
    }

    fun extractXmlTag(xml: String, tag: String): String? {
        val p = Pattern.compile("<${Pattern.quote(tag)}>\\s*(.*?)\\s*</${Pattern.quote(tag)}>", Pattern.DOTALL)
        val m = p.matcher(xml)
        if (!m.find()) return null
        val v = (m.group(1) ?: "").trim()
        return if (v.isNotEmpty()) v else null
    }

    fun extractXmlTagRaw(xml: String, tag: String): String {
        val p = Pattern.compile("<${Pattern.quote(tag)}>(.*?)</${Pattern.quote(tag)}>", Pattern.DOTALL)
        val m = p.matcher(xml)
        return if (m.find()) (m.group(1) ?: "") else ""
    }

    fun parseIntToken(raw: String?): Int? {
        if (raw.isNullOrEmpty()) return null
        val m = RE_INT_TOKEN.matcher(raw)
        if (!m.find()) return null
        return m.group(0)?.toIntOrNull()
    }

    fun unescapeWifiField(value: String): String =
        value.replace("0x92", "<").replace("0x93", ">")

    fun normalizeNetworkType(raw: String?): String? {
        if (raw.isNullOrBlank()) return null
        val collapsed = raw.trim().replace(Regex("\\s+"), " ")
        if (collapsed.isEmpty()) return null
        val parts = collapsed.split(" ").toMutableList()
        val mapped = CARRIER_MAP[parts[0].uppercase(Locale.US)]
        if (mapped != null) parts[0] = mapped
        return parts.joinToString(" ")
    }

    fun formatBand(raw: String?): String? {
        if (raw.isNullOrBlank()) return null
        val s = raw.trim()
        if (s == "--" || s == "0") return null
        return if (s.all { it.isDigit() }) "B$s" else s.uppercase(Locale.US)
    }

    fun formatTrafficStr(raw: String?): String? {
        if (raw.isNullOrBlank()) return null
        val m = RE_TRAFFIC_STR.matcher(raw.trim())
        if (!m.matches()) return raw.trim().ifEmpty { null }
        val valNum = m.group(1)?.toDoubleOrNull() ?: return raw.trim().ifEmpty { null }
        var unit = (m.group(2) ?: "").uppercase(Locale.US)
        if (unit in setOf("K", "M", "G", "T")) unit += "B"
        else if (unit.isEmpty()) unit = "B"
        return when (unit) {
            "GB", "TB" -> String.format(Locale.US, "%.2f %s", valNum, unit)
            "MB", "KB" -> if (valNum < 100) String.format(Locale.US, "%.1f %s", valNum, unit) else String.format(Locale.US, "%.0f %s", valNum, unit)
            else -> String.format(Locale.US, "%.0f %s", valNum, unit)
        }
    }

    fun parseTrafficBytes(raw: String?): Long {
        if (raw.isNullOrBlank()) return 0L
        val m = RE_TRAFFIC_STR.matcher(raw.trim())
        if (!m.matches()) return 0L
        val v = m.group(1)?.toDoubleOrNull() ?: return 0L
        val mult = when ((m.group(2) ?: "").uppercase(Locale.US)) {
            "", "B" -> 1.0
            "K", "KB" -> 1024.0
            "M", "MB" -> 1024.0 * 1024.0
            "G", "GB" -> 1024.0 * 1024.0 * 1024.0
            "T", "TB" -> 1024.0 * 1024.0 * 1024.0 * 1024.0
            else -> 1.0
        }
        return (v * mult).roundToLong()
    }

    fun formatBytesHuman(num: Long): String = when {
        num < 1024L -> "$num B"
        num < 1024L * 1024L -> String.format(Locale.US, "%.1f KB", num / 1024.0)
        num < 1024L * 1024L * 1024L -> String.format(Locale.US, "%.1f MB", num / (1024.0 * 1024.0))
        else -> String.format(Locale.US, "%.2f GB", num / (1024.0 * 1024.0 * 1024.0))
    }

    fun signalRating(rsrpDbm: Int?): Pair<String, Int> = when {
        rsrpDbm == null -> "未就绪" to 0
        rsrpDbm >= -80 -> "极佳" to 4
        rsrpDbm >= -88 -> "良好" to 3
        rsrpDbm >= -98 -> "一般" to 2
        else -> "较弱" to 1
    }

    fun earfcnToBand(earfcn: Int): String = when (earfcn) {
        in 0..599 -> "B1"
        in 1200..1949 -> "B3"
        in 2400..2649 -> "B5"
        in 2750..3449 -> "B7"
        in 3450..3799 -> "B8"
        in 6150..6449 -> "B20"
        in 9210..9659 -> "B28"
        in 37750..38249 -> "B38"
        in 38650..39649 -> "B40"
        in 39650..41589 -> "B41"
        else -> "--"
    }

    fun isValidIpv4(addr: String): Boolean {
        if (!RE_IPV4_SIMPLE.matcher(addr).matches()) return false
        val parts = addr.split(".")
        return parts.size == 4 && parts.all { p ->
            val n = p.toIntOrNull()
            n != null && n in 0..255
        }
    }

    fun parseLanIp(ip: String): IntArray? {
        val parts = ip.trim().split(".")
        if (parts.size != 4) return null
        val nums = IntArray(4)
        for (i in 0 until 4) {
            val n = parts[i].toIntOrNull() ?: return null
            nums[i] = n
        }
        if (nums[0] != 192 || nums[1] != 168) return null
        if (nums[2] !in 0..255 || nums[3] !in 1..254) return null
        return nums
    }

    // ---- AT safety & SPRD DIAG HDLC framing ----

    fun validateSafeAt(cmd: String): String {
        val clean = cmd.trim()
        val upper = clean.uppercase(Locale.US)
        if (upper in SAFE_EXACT_AT) return clean
        if (upper == "AT+SSYS=2" || upper == "AT+SSYS=3") {
            throw IllegalArgumentException("已拦截危险卡槽指令: $clean")
        }
        if (BLOCKED_AT_PREFIXES.any { upper.startsWith(it) }) {
            throw IllegalArgumentException("已拦截危险/易假死 AT 指令: $clean")
        }
        if (!upper.startsWith("AT+") && !upper.startsWith("AT^") && !upper.startsWith("AT*")) {
            throw IllegalArgumentException("仅允许标准 AT+/AT^/AT* 前缀指令: $clean")
        }
        return clean
    }

    fun hdlcWrap(raw: ByteArray): ByteArray {
        val out = ByteArrayOutputStream(raw.size + 16)
        out.write(0x7E)
        for (b in raw) {
            val ub = b.toInt() and 0xFF
            when (ub) {
                0x7E -> {
                    out.write(0x7D)
                    out.write(0x5E)
                }
                0x7D -> {
                    out.write(0x7D)
                    out.write(0x5D)
                }
                else -> out.write(ub)
            }
        }
        out.write(0x7E)
        return out.toByteArray()
    }

    fun buildDiagAtFrame(cmd: String, seq: Int = 0): ByteArray {
        val clean = validateSafeAt(cmd)
        val cmdBytes = "$clean\r\n".toByteArray(Charsets.US_ASCII)
        val totalLen = 8 + cmdBytes.size
        val pkt = ByteBuffer.allocate(totalLen).order(ByteOrder.LITTLE_ENDIAN)
            .putInt(seq)
            .putShort(totalLen.toShort())
            .put(0x68.toByte())
            .put(0x00.toByte())
            .put(cmdBytes)
            .array()
        return hdlcWrap(pkt)
    }

    fun hdlcExtractAtText(buf: ByteArray, length: Int = buf.size): String {
        val sb = StringBuilder()
        val part = ByteArrayOutputStream()
        fun flushPart() {
            if (part.size() == 0) return
            val src = part.toByteArray()
            part.reset()
            val raw = ByteArrayOutputStream(src.size)
            var i = 0
            while (i < src.size) {
                val ub = src[i].toInt() and 0xFF
                if (ub == 0x7D && i + 1 < src.size) {
                    raw.write((src[i + 1].toInt() and 0xFF) xor 0x20)
                    i += 2
                } else {
                    raw.write(ub)
                    i += 1
                }
            }
            val decoded = raw.toByteArray()
            if (decoded.size >= 8 && (decoded[6].toInt() and 0xFF) == 0x9C) {
                sb.append(String(decoded, 8, decoded.size - 8, Charsets.UTF_8))
            }
        }
        val end = minOf(length, buf.size)
        for (idx in 0 until end) {
            val ub = buf[idx].toInt() and 0xFF
            if (ub == 0x7E) flushPart() else part.write(ub)
        }
        flushPart()
        return sb.toString()
    }

    fun hasTerminalAtResponse(text: String, waitCusd: Boolean = false): Boolean {
        if (text.isEmpty()) return false
        val upper = text.uppercase(Locale.US)
        if (waitCusd) {
            if ("ERROR" in upper) return true
            return "+CUSD:" in upper && ("\",72" in upper || "\",15" in upper || "\n" in text.substringAfter("+CUSD:", "") || "\r" in text.substringAfter("+CUSD:", ""))
        }
        return text.lineSequence().any { raw ->
            val s = raw.trim().uppercase(Locale.US)
            s == "OK" || s == "ERROR" || s.startsWith("+CME ERROR:") || s.startsWith("+CMS ERROR:")
        }
    }

    // ---- Engineering parsers ----

    fun splitSignedHyphen(s: String): List<String> {
        val tokens = mutableListOf<String>()
        val cur = StringBuilder()
        for (ch in s.trim()) {
            if (ch == '-' && cur.isNotEmpty()) {
                tokens.add(cur.toString())
                cur.setLength(0)
            } else {
                cur.append(ch)
            }
        }
        if (cur.isNotEmpty()) tokens.add(cur.toString())
        return tokens
    }

    fun parseSpengmdServing(raw: String): JSONObject {
        val out = JSONObject()
        val firstLine = raw.lineSequence()
            .map { it.trim() }
            .firstOrNull { it.isNotEmpty() && it != "OK" && !it.contains("ERROR") }
            ?: return out
        val toks = splitSignedHyphen(firstLine)
        try {
            if (toks.size >= 5) {
                val bandNum = toks[0].toInt()
                out.put("band", if (bandNum > 0) "B$bandNum" else "--")
                out.put("band_num", bandNum)
                out.put("earfcn", toks[1].toInt())
                out.put("pci", toks[2].toInt())
                out.put("rsrp_dbm", ((toks[3].toInt() / 100.0) * 10.0).roundToInt() / 10.0)
                out.put("rsrq_db", ((toks[4].toInt() / 100.0) * 10.0).roundToInt() / 10.0)
            }
            if (toks.size > 7) {
                BW_MAP[toks[7]]?.let { out.put("dl_bw_mhz", it) }
            }
        } catch (_: NumberFormatException) {
        }
        return out
    }

    fun parseSpengmdNeighbors(raw: String): JSONArray {
        val arr = JSONArray()
        val m = RE_NEIGHBOR_TUPLE.matcher(raw)
        while (m.find()) {
            val earfcn = m.group(1)?.toIntOrNull() ?: continue
            if (earfcn <= 0) continue
            val pci = m.group(2)?.toIntOrNull() ?: continue
            val rsrpRaw = m.group(3)?.toIntOrNull() ?: continue
            val rsrqRaw = m.group(8)?.toIntOrNull() ?: continue
            arr.put(JSONObject().apply {
                put("earfcn", earfcn)
                put("pci", pci)
                put("rsrp_dbm", ((rsrpRaw / 100.0) * 10.0).roundToInt() / 10.0)
                put("rsrq_db", ((rsrqRaw / 100.0) * 10.0).roundToInt() / 10.0)
            })
        }
        return arr
    }

    data class BandMasks(val tdd: Int, val fddHi: Int, val fddLo: Int, val desc: String)

    fun encodeBandBitmasks(bands: List<Int>?): BandMasks {
        if (bands == null || bands.isEmpty()) {
            return BandMasks(FACTORY_TDD, FACTORY_FDD_HI, FACTORY_FDD_LO, "全频段默认")
        }
        val clean = bands.distinct().sorted()
        val invalid = clean.filter { it !in SUPPORTED_BANDS }
        require(invalid.isEmpty()) { "不支持的频段: $invalid" }
        val fddLo = clean.sumOf { FDD_LO_BITS[it] ?: 0 }
        val fddHi = clean.sumOf { FDD_HI_BITS[it] ?: 0 }
        val tdd = clean.sumOf { TDD_BITS[it] ?: 0 }
        require(tdd != 0 || fddHi != 0 || fddLo != 0) { "至少选择一个频段" }
        return BandMasks(tdd, fddHi, fddLo, clean.joinToString(", ") { "B$it" })
    }

    fun parseSplband(raw: String): JSONObject {
        val m = RE_SPLBAND.matcher(raw)
        if (!m.find()) {
            return JSONObject().apply {
                put("raw", raw)
                put("enabled_bands", JSONArray())
                put("is_default", true)
            }
        }
        val tddHi = m.group(1)!!.toInt()
        val tdd = m.group(2)!!.toInt()
        val fddHi = m.group(3)!!.toInt()
        val fddLo = m.group(4)!!.toInt()
        val fddExt = m.group(5)!!.toInt()
        val enabled = mutableListOf<Int>()
        for ((band, bit) in FDD_LO_BITS) if ((fddLo and bit) != 0) enabled.add(band)
        for ((band, bit) in FDD_HI_BITS) if ((fddHi and bit) != 0) enabled.add(band)
        for ((band, bit) in TDD_BITS) if ((tdd and bit) != 0) enabled.add(band)
        enabled.sort()
        val isDefault = (tdd == FACTORY_TDD && fddHi == FACTORY_FDD_HI && fddLo == FACTORY_FDD_LO)
        return JSONObject().apply {
            put("raw", "$tddHi,$tdd,$fddHi,$fddLo,$fddExt")
            put("enabled_bands", JSONArray(enabled))
            put("supported_bands", JSONArray(SUPPORTED_BANDS))
            put("is_default", isDefault)
        }
    }

    fun parseSpfrq(raw: String): JSONObject {
        val m = RE_SPFRQ.matcher(raw)
        val vals = mutableListOf<Long>()
        while (m.find()) {
            m.group(1)?.toLongOrNull()?.let { vals.add(it) }
        }
        if (vals.isEmpty()) {
            return JSONObject().apply {
                put("locked", false)
                put("earfcn", JSONObject.NULL)
                put("raw", raw)
            }
        }
        val lockedVal = vals.firstOrNull { it != 4294967295L && it > 0L }
        return JSONObject().apply {
            put("locked", lockedVal != null)
            put("earfcn", lockedVal ?: JSONObject.NULL)
            put("slots", JSONArray(vals))
        }
    }

    fun extractFirstInt(raw: String): Int? {
        for (line in raw.lineSequence()) {
            val s = line.trim()
            if (s.isNotEmpty() && s != "OK" && !s.contains("ERROR")) {
                val m = RE_INT_TOKEN.matcher(s)
                if (m.find()) return m.group(0)?.toIntOrNull()
            }
        }
        return null
    }

    fun parseKvAfterColon(raw: String): String {
        for (line in raw.lineSequence()) {
            val s = line.trim()
            if (":" in s && !s.contains("ERROR")) {
                return s.substringAfter(":").trim()
            }
        }
        return ""
    }

    fun parseStaratelimit(raw: String): MutableList<JSONObject> {
        val list = mutableListOf<JSONObject>()
        var cur: JSONObject? = null
        for (line in raw.lineSequence()) {
            val s = line.trim()
            if (s.isEmpty()) continue
            val sl = s.lowercase(Locale.US)
            if (sl.startsWith("mac:")) {
                cur?.let { list.add(it) }
                cur = JSONObject().apply {
                    put("mac", s.substringAfter(":").trim().lowercase(Locale.US))
                    put("ip", "--")
                    put("up_limit", JSONObject.NULL)
                    put("down_limit", JSONObject.NULL)
                }
            } else if (cur != null && sl.startsWith("sta_ip:")) {
                cur.put("ip", s.substringAfter(":").trim().ifEmpty { "--" })
            } else if (cur != null && "is_limit:" in sl) {
                val valRaw = s.substringAfter("is_limit:").trim()
                val limitVal = if (!valRaw.lowercase(Locale.US).contains("no set")) {
                    val m = RE_INT_TOKEN.matcher(valRaw)
                    if (m.find()) m.group(0)?.toIntOrNull()?.takeIf { it > 0 } else null
                } else null
                if ("upload" in sl) cur.put("up_limit", limitVal ?: JSONObject.NULL)
                else if ("download" in sl) cur.put("down_limit", limitVal ?: JSONObject.NULL)
            }
        }
        cur?.let { list.add(it) }
        return list
    }

    fun parseStationTraffic(raw: String): Map<String, Pair<Long, Long>> {
        val map = mutableMapOf<String, Pair<Long, Long>>()
        val m = RE_STATION_TRAFFIC.matcher(raw)
        while (m.find()) {
            val mac = (m.group(1) ?: "").lowercase(Locale.US)
            val dn = m.group(2)?.toLongOrNull() ?: 0L
            val up = m.group(3)?.toLongOrNull() ?: 0L
            if (mac.isNotEmpty()) map[mac] = dn to up
        }
        return map
    }

    fun parseNetinfoMtus(raw: String): JSONObject {
        val out = JSONObject()
        var curName: String? = null
        for (line in raw.lineSequence()) {
            val s = line.trim()
            val mi = RE_NETINFO_IFACE.matcher(s)
            if (mi.find()) {
                curName = (mi.group(2) ?: "").trim().uppercase(Locale.US)
                if (!out.has(curName)) out.put(curName, JSONObject())
                continue
            }
            val name = curName ?: continue
            val mv4 = RE_NETINFO_MTU.matcher(s)
            if (mv4.find()) {
                out.optJSONObject(name)?.put("mtu_v4", mv4.group(1)!!.toInt())
                continue
            }
            val mv6 = RE_NETINFO_MTU6.matcher(s)
            if (mv6.find()) {
                out.optJSONObject(name)?.put("mtu_v6", mv6.group(1)!!.toInt())
            }
        }
        return out
    }

    fun parseIpfilterSummary(raw: String): Pair<JSONObject, Int> {
        val chains = linkedMapOf("RX" to 0, "INPUT" to 0, "OUTPUT" to 0, "FORWARD" to 0, "TX" to 0)
        val m = RE_IPFILTER_CHAIN.matcher(raw)
        while (m.find()) {
            val count = m.group(1)?.toIntOrNull() ?: 0
            val ch = (m.group(2) ?: "").uppercase(Locale.US)
            chains[ch] = count
        }
        val obj = JSONObject()
        var total = 0
        for ((k, v) in chains) {
            obj.put(k, v)
            total += v
        }
        return obj to total
    }

    fun formatIpfilterCmd(op: String, rule: JSONObject): String {
        val opClean = op.lowercase(Locale.US)
        require(opClean == "add" || opClean == "del") { "无效的防火墙操作" }
        val family = rule.optString("family", "ipv6").lowercase(Locale.US)
        require(family == "ipv4" || family == "ipv6") { "协议族仅支持 ipv4 或 ipv6" }
        val proto = rule.optInt("proto", 6)
        require(proto == 1 || proto == 6 || proto == 17) { "协议仅支持 1(ICMP)/6(TCP)/17(UDP)" }
        val pStart = rule.optInt("port_start", 1)
        val pEnd = rule.optInt("port_end", pStart)
        require(pStart in 0..65535 && pEnd in 0..65535 && pStart <= pEnd) { "端口范围无效（0–65535）" }
        val action = rule.optString("action", "deny").lowercase(Locale.US)
        require(action == "deny" || action == "permit") { "动作仅支持 deny 或 permit" }
        val chain = rule.optString("chain", "RX").uppercase(Locale.US)
        require(chain in setOf("RX", "INPUT", "OUTPUT", "FORWARD", "FORWORD", "TX")) { "链名无效" }
        return if (family == "ipv6") {
            "AT+IPFILTER=$opClean,ipv6,::,::,0,65535,$pStart,$pEnd,$proto,$action,$chain,REMOTE,,,"
        } else {
            "AT+IPFILTER=$opClean,ipv4,0.0.0.0,0.0.0.0,0,65535,$pStart,$pEnd,$proto,$action,$chain,REMOTE"
        }
    }

    fun decodeUssdText(text: String, dcsStr: String?): String {
        if (text.isEmpty()) return ""
        if (dcsStr == "72" && text.length % 4 == 0 && text.all { it.isDigit() || it in 'a'..'f' || it in 'A'..'F' }) {
            return try {
                String(hexToBytes(text), Charsets.UTF_16BE)
            } catch (_: Exception) {
                text
            }
        }
        return text
    }

    // ---- Hex, GSM TBCD & GSMA SGP.22 BER-TLV helpers ----

    fun hexToBytes(hex: String): ByteArray {
        val clean = hex.trim()
        require(clean.length % 2 == 0) { "十六进制长度无效" }
        val out = ByteArray(clean.length / 2)
        var i = 0
        while (i < clean.length) {
            out[i / 2] = clean.substring(i, i + 2).toInt(16).toByte()
            i += 2
        }
        return out
    }

    fun bytesToHex(bytes: ByteArray): String {
        val chars = "0123456789ABCDEF"
        val sb = StringBuilder(bytes.size * 2)
        for (b in bytes) {
            val v = b.toInt() and 0xFF
            sb.append(chars[v ushr 4]).append(chars[v and 0x0F])
        }
        return sb.toString()
    }

    fun encodeGsmBcdIccid(iccid: String): ByteArray {
        val clean = iccid.trim()
        require(clean.length in 1..20 && clean.all { it.isDigit() || it == 'F' || it == 'f' }) {
            "ICCID 格式无效"
        }
        val out = ByteArray(10) { 0xFF.toByte() }
        var outIdx = 0
        var i = 0
        while (i < clean.length && outIdx < 10) {
            val lo = charToBcdNibble(clean[i])
            val hi = if (i + 1 < clean.length) charToBcdNibble(clean[i + 1]) else 0x0F
            out[outIdx++] = ((hi shl 4) or lo).toByte()
            i += 2
        }
        return out
    }

    private fun charToBcdNibble(c: Char): Int = when (c) {
        in '0'..'9' -> c - '0'
        'F', 'f' -> 0x0F
        else -> throw IllegalArgumentException("Invalid BCD char: $c")
    }

    fun decodeGsmBcdIccid(bytes: ByteArray): String {
        val sb = StringBuilder(bytes.size * 2)
        for (b in bytes) {
            val v = b.toInt() and 0xFF
            val lo = v and 0x0F
            val hi = (v ushr 4) and 0x0F
            sb.append(if (lo in 0..9) ('0' + lo) else 'F')
            sb.append(if (hi in 0..9) ('0' + hi) else 'F')
        }
        return sb.toString().trimEnd('F')
    }

    data class BerTlv(val tag: Int, val value: ByteArray) {
        fun children(): List<BerTlv> = parseTlvList(value)
        fun find(targetTag: Int): BerTlv? = children().firstOrNull { it.tag == targetTag }
        fun findAll(targetTag: Int): List<BerTlv> = children().filter { it.tag == targetTag }
        fun asUtf8(): String = String(value, Charsets.UTF_8)
        fun asUnsignedInt(): Long {
            var res = 0L
            for (b in value) {
                res = (res shl 8) or (b.toLong() and 0xFFL)
            }
            return res
        }
    }

    fun encodeTlv(tag: Int, value: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        when {
            tag <= 0xFF -> out.write(tag)
            tag <= 0xFFFF -> {
                out.write((tag ushr 8) and 0xFF)
                out.write(tag and 0xFF)
            }
            else -> {
                out.write((tag ushr 16) and 0xFF)
                out.write((tag ushr 8) and 0xFF)
                out.write(tag and 0xFF)
            }
        }
        val len = value.size
        when {
            len < 0x80 -> out.write(len)
            len <= 0xFF -> {
                out.write(0x81)
                out.write(len)
            }
            len <= 0xFFFF -> {
                out.write(0x82)
                out.write((len ushr 8) and 0xFF)
                out.write(len and 0xFF)
            }
            else -> {
                out.write(0x83)
                out.write((len ushr 16) and 0xFF)
                out.write((len ushr 8) and 0xFF)
                out.write(len and 0xFF)
            }
        }
        out.write(value)
        return out.toByteArray()
    }

    fun concatBytes(vararg parts: ByteArray): ByteArray {
        val total = parts.sumOf { it.size }
        val out = ByteArray(total)
        var pos = 0
        for (p in parts) {
            System.arraycopy(p, 0, out, pos, p.size)
            pos += p.size
        }
        return out
    }

    fun parseTlvList(data: ByteArray, offset: Int = 0, endOffset: Int = data.size): List<BerTlv> {
        val out = mutableListOf<BerTlv>()
        var i = offset
        while (i < endOffset) {
            val first = data[i].toInt() and 0xFF
            if (first == 0x00 || first == 0xFF) {
                i++
                continue
            }
            var tag = first
            i++
            if ((first and 0x1F) == 0x1F) {
                while (i < endOffset) {
                    val b = data[i].toInt() and 0xFF
                    i++
                    tag = (tag shl 8) or b
                    if ((b and 0x80) == 0) break
                }
            }
            if (i >= endOffset) break
            val lenByte = data[i].toInt() and 0xFF
            i++
            val len = when {
                lenByte < 0x80 -> lenByte
                lenByte == 0x80 -> throw IllegalArgumentException("Indefinite BER length unsupported")
                else -> {
                    val count = lenByte and 0x7F
                    if (count > 4 || i + count > endOffset) break
                    var acc = 0
                    repeat(count) {
                        acc = (acc shl 8) or (data[i].toInt() and 0xFF)
                        i++
                    }
                    acc
                }
            }
            if (i + len > endOffset) break
            val valBytes = data.copyOfRange(i, i + len)
            out.add(BerTlv(tag, valBytes))
            i += len
        }
        return out
    }

    fun parseSingleTlv(data: ByteArray): BerTlv? = parseTlvList(data).firstOrNull()

    fun parseEuiccInfo2(tlvBytes: ByteArray): JSONObject {
        val out = JSONObject()
        val root = parseSingleTlv(tlvBytes) ?: return out
        root.find(0x82)?.let { out.put("euiccFirmwareVer", formatVersionBytes(it.value)) }
        root.find(0x88)?.let { out.put("globalplatformVersion", formatVersionBytes(it.value)) }
        root.find(0x86)?.let { out.put("sasAcreditationNumber", it.asUtf8()) }
        root.find(0x84)?.let { ext ->
            val v = ext.value
            // GSMA extCardResource is ASN.1 sequence of [81: installedApp, 82: freeNVM, 83: freeRAM]
            val parsedExt = parseTlvList(v)
            val freeNvm = parsedExt.firstOrNull { it.tag == 0x82 }?.asUnsignedInt()
            if (freeNvm != null) out.put("free_nvm_bytes", freeNvm)
        }
        return out
    }

    private fun formatVersionBytes(v: ByteArray): String =
        v.joinToString(".") { (it.toInt() and 0xFF).toString() }

    fun parseProfilesInfoResponse(tlvBytes: ByteArray): JSONArray {
        val out = JSONArray()
        val root = parseSingleTlv(tlvBytes) ?: return out
        val seqA0 = root.find(0xA0) ?: return out
        for (item in seqA0.findAll(0xE3)) {
            val iccidBytes = item.find(0x5A)?.value ?: continue
            val stateCode = item.find(0x9F70)?.value?.firstOrNull()?.toInt()?.and(0xFF) ?: 0
            val stateStr = if (stateCode == 1) "enabled" else "disabled"
            val name = item.find(0x92)?.asUtf8() ?: ""
            val nick = item.find(0x90)?.asUtf8() ?: ""
            val provider = item.find(0x91)?.asUtf8() ?: ""
            val clsCode = item.find(0x95)?.value?.firstOrNull()?.toInt()?.and(0xFF)
            val clsStr = when (clsCode) {
                0 -> "test"
                1 -> "provisioning"
                2 -> "operational"
                else -> ""
            }
            out.put(JSONObject().apply {
                put("iccid", decodeGsmBcdIccid(iccidBytes))
                put("state", stateStr)
                put("name", name)
                put("nickname", nick)
                put("provider", provider)
                put("class", clsStr)
            })
        }
        return out
    }

    fun parseEs10cResultCode(tlvBytes: ByteArray): Int? {
        val root = parseSingleTlv(tlvBytes) ?: return null
        val r = root.find(0x80) ?: return null
        return r.asUnsignedInt().toInt()
    }
}
