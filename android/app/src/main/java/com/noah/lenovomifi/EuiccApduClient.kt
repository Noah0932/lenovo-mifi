package com.noah.lenovomifi

import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.util.Locale
import java.util.regex.Pattern

/**
 * Pure Kotlin GSMA SGP.22 ES10c local APDU client over UsbDiagBridge.
 * Supports GetEid (BF3E), GetEuiccInfo2 (BF22), GetProfilesInfo (BF2D),
 * EnableProfile (BF31), DisableProfile (BF32), DeleteProfile (BF33), SetNickname (BF29).
 */
class EuiccApduClient(private val diag: UsbDiagBridge) {
    companion object {
        private const val ISDR_AID = "A0000005591010FFFFFFFF8900000100"
        private val RE_CGLA = Pattern.compile("\\+CGLA:\\s*(\\d+),\"?([0-9A-Fa-f]+)\"?")
    }

    private class ApduChannel(private val s: UsbDiagBridge.DiagSession) {
        private var cchoSessionId: Int? = null
        private var csimChannel: Int? = null

        fun open(): Boolean {
            val resp = s.sendAt("AT+CCHO=\"$ISDR_AID\"", timeoutMs = 5000)
            val m = ProtocolParsers.RE_CCHO_RESP.matcher(resp)
            if (m.find() && "ERROR" !in resp.uppercase(Locale.US)) {
                cchoSessionId = m.group(1)?.toIntOrNull()
                if (cchoSessionId != null) return true
            }

            // Fallback: AT+CSIM MANAGE CHANNEL + SELECT ISD-R
            val openRes = csimTx("0070000001", 3000) ?: return false
            if (openRes.second != "9000" || openRes.first.length != 2) return false
            val ch = openRes.first.toIntOrNull(16) ?: return false
            if (ch !in 1..3) return false

            val aidLenHex = String.format(Locale.US, "%02X", ISDR_AID.length / 2)
            var selected = false
            for (p2 in listOf("00", "04")) {
                var sel = csimTx(String.format(Locale.US, "%02XA404%s%s%s", ch, p2, aidLenHex, ISDR_AID), 5000) ?: break
                var sw = sel.second
                var guard = 0
                while (sw.startsWith("61") && guard++ < 16) {
                    val gr = csimTx(String.format(Locale.US, "%02XC00000%s", ch, sw.substring(2, 4)), 5000)
                    if (gr == null) {
                        sw = ""
                        break
                    }
                    sw = gr.second
                }
                if (sw == "9000") {
                    selected = true
                    break
                }
                if (sw != "6A86") break
            }
            if (selected) {
                csimChannel = ch
                return true
            }
            csimTx(String.format(Locale.US, "007080%02X00", ch), 3000)
            return false
        }

        fun close() {
            cchoSessionId?.let { sid ->
                try {
                    s.sendAt("AT+CCHC=$sid", timeoutMs = 3000)
                } catch (_: Exception) {
                }
                cchoSessionId = null
            }
            csimChannel?.let { ch ->
                try {
                    csimTx(String.format(Locale.US, "007080%02X00", ch), 3000)
                } catch (_: Exception) {
                }
                csimChannel = null
            }
        }

        private fun csimTx(apduHex: String, timeoutMs: Int): Pair<String, String>? {
            val u = apduHex.uppercase(Locale.US)
            val raw = s.sendAt("AT+CSIM=${u.length},\"$u\"", timeoutMs = timeoutMs)
            val m = ProtocolParsers.RE_CSIM.matcher(raw)
            if (!m.find()) return null
            val hx = (m.group(2) ?: "").uppercase(Locale.US)
            if (hx.length < 4) return "" to hx
            return hx.substring(0, hx.length - 4) to hx.substring(hx.length - 4)
        }

        private fun transmitSingle(apdu: ByteArray): Pair<ByteArray, String> {
            val sid = cchoSessionId
            if (sid != null) {
                val hex = ProtocolParsers.bytesToHex(apdu)
                val raw = s.sendAt("AT+CGLA=$sid,${hex.length},\"$hex\"", timeoutMs = 18000)
                val m = RE_CGLA.matcher(raw)
                if (!m.find()) throw IllegalStateException("AT+CGLA 响应异常: $raw")
                val respHex = (m.group(2) ?: "").uppercase(Locale.US)
                if (respHex.length < 4) throw IllegalStateException("AT+CGLA 长度不足")
                val data = ProtocolParsers.hexToBytes(respHex.substring(0, respHex.length - 4))
                val sw = respHex.substring(respHex.length - 4)
                return data to sw
            }
            val ch = csimChannel ?: throw IllegalStateException("未打开 eUICC 逻辑通道")
            val rw = apdu.copyOf()
            rw[0] = ((rw[0].toInt() and 0xFC) or (ch and 0x03)).toByte()
            var tx = csimTx(ProtocolParsers.bytesToHex(rw), 18000) ?: throw IllegalStateException("AT+CSIM 无响应")
            if (tx.second.startsWith("6C") && rw.size == 5) {
                rw[4] = tx.second.substring(2, 4).toInt(16).toByte()
                tx = csimTx(ProtocolParsers.bytesToHex(rw), 18000) ?: throw IllegalStateException("AT+CSIM 6C 重试失败")
            }
            val data = if (tx.first.isNotEmpty()) ProtocolParsers.hexToBytes(tx.first) else ByteArray(0)
            return data to tx.second
        }

        fun es10xCommand(reqTlv: ByteArray): ByteArray {
            val maxChunk = 240
            val out = ByteArrayOutputStream()
            var offset = 0
            var seq = 0
            while (offset < reqTlv.size) {
                val chunkLen = minOf(maxChunk, reqTlv.size - offset)
                val isLast = (offset + chunkLen >= reqTlv.size)
                val p1 = if (isLast) 0x91 else 0x11
                val apdu = ByteArray(5 + chunkLen)
                apdu[0] = 0x80.toByte()
                apdu[1] = 0xE2.toByte()
                apdu[2] = p1.toByte()
                apdu[3] = (seq and 0xFF).toByte()
                apdu[4] = (chunkLen and 0xFF).toByte()
                System.arraycopy(reqTlv, offset, apdu, 5, chunkLen)
                offset += chunkLen
                seq++

                var (data, sw) = transmitSingle(apdu)
                if (data.isNotEmpty()) out.write(data)
                var guard = 0
                while (sw.startsWith("61") && guard++ < 64) {
                    val le = sw.substring(2, 4).toInt(16)
                    val getResp = byteArrayOf(0x80.toByte(), 0xC0.toByte(), 0x00, 0x00, le.toByte())
                    val next = transmitSingle(getResp)
                    if (next.first.isNotEmpty()) out.write(next.first)
                    sw = next.second
                }
                if (!sw.startsWith("90")) {
                    throw IllegalStateException("eUICC APDU 返回状态字 SW=$sw")
                }
            }
            return out.toByteArray()
        }
    }

    private fun waitCardReady(s: UsbDiagBridge.DiagSession, ssys: Int) {
        s.selectSsys(ssys)
        val deadline = System.currentTimeMillis() + 4500L
        while (System.currentTimeMillis() < deadline) {
            val cpin = s.sendAt("AT+CPIN?", timeoutMs = 1000)
            if ("+CME ERROR: 14" in cpin || ("+CME ERROR: 10" in cpin && (deadline - System.currentTimeMillis()) > 2500L)) {
                Thread.sleep(500)
                continue
            }
            break
        }
    }

    fun readStatus(simSlot: Int?, force: Boolean, externalDisabled: Boolean): JSONObject {
        val base = JSONObject().apply {
            put("ok", true)
            put("usb_diag", diag.isDiagReady())
            put("sim_slot", simSlot ?: JSONObject.NULL)
            put("sim_slot_label", ProtocolParsers.SIM_SLOT_LABELS[simSlot] ?: "--")
            put("needs_external_slot", simSlot != 2)
            put("external_disabled", externalDisabled)
            put("is_euicc", false)
            put("chip", JSONObject.NULL)
            put("profiles", JSONArray())
        }

        val dev = diag.findMiFiUsbDevice()
        if (dev == null) {
            base.put("message", "未检测到 USB OTG 工程口（请用 USB-C OTG 线直连手机与随身 WiFi）")
            return base
        }
        if (!diag.hasPermission()) {
            base.put("usb_needs_permission", true)
            base.put("message", "已检测到随身 WiFi USB 工程口，请点击「授权 USB OTG」读取实体 eSIM")
            return base
        }
        if (externalDisabled && simSlot != 2 && !force) {
            base.put("message", "外置插拔卡已被禁用；如需管理实体 eSIM，请先在「概览 → SIM 卡通道」关闭「禁用外置插拔卡」")
            return base
        }
        if (simSlot != 2 && !force) {
            base.put("message", "当前未处于「外置插拔卡」通道，避免误操作内置贴片卡")
            return base
        }

        val targetSsys = if (force && (simSlot == 0 || simSlot == 1)) 0 else 1
        val res = diag.withSession(blocking = true) { s ->
            waitCardReady(s, targetSsys)
            val ch = ApduChannel(s)
            if (!ch.open()) {
                val cpin = s.sendAt("AT+CPIN?", timeoutMs = 1000)
                val hint = if ("+CPIN: READY" in cpin) {
                    "已识别到外置 SIM 卡，但无法打开 eUICC 管理通道 (ISD-R)，该卡可能为普通 SIM 卡或未开放 AT 管理权限"
                } else {
                    "外置卡槽暂未检测到就绪的实体 eSIM（请确认卡片已插紧；若刚切卡可隔 2 秒再点刷新）"
                }
                return@withSession JSONObject().put("ok", false).put("error", hint)
            }
            try {
                // BF3E 03 5C 01 5A -> GetEid
                val eidResp = ch.es10xCommand(ProtocolParsers.hexToBytes("BF3E035C015A"))
                val eidHex = ProtocolParsers.parseSingleTlv(eidResp)?.find(0x5A)?.value?.let {
                    ProtocolParsers.bytesToHex(it)
                } ?: ""

                // BF22 00 -> GetEuiccInfo2 (best-effort)
                val info2 = try {
                    ProtocolParsers.parseEuiccInfo2(ch.es10xCommand(ProtocolParsers.hexToBytes("BF2200")))
                } catch (_: Exception) {
                    JSONObject()
                }

                // BF2D 00 -> GetProfilesInfo
                val profs = try {
                    ProtocolParsers.parseProfilesInfoResponse(ch.es10xCommand(ProtocolParsers.hexToBytes("BF2D00")))
                } catch (exc: Exception) {
                    JSONObject().put("error", exc.message ?: "读取套餐失败")
                }

                JSONObject().apply {
                    put("ok", true)
                    put("driver", "usb-otg-apdu")
                    put("chip", JSONObject().apply {
                        put("eid", eidHex)
                        put("free_nvm_bytes", info2.opt("free_nvm_bytes") ?: JSONObject.NULL)
                        put("fw_ver", info2.optString("euiccFirmwareVer", ""))
                        put("sas_ver", info2.optString("sasAcreditationNumber", ""))
                        put("global_platform", info2.optString("globalplatformVersion", ""))
                    })
                    if (profs is JSONArray) {
                        put("profiles", profs)
                    } else {
                        put("profiles", JSONArray())
                        put("profile_error", (profs as JSONObject).optString("error"))
                    }
                }
            } finally {
                ch.close()
            }
        }

        return when (res) {
            is DiagOk -> {
                val obj = res.value
                if (!obj.optBoolean("ok", false)) {
                    base.put("message", obj.optString("error", "未检测到可管理 eUICC"))
                } else {
                    base.put("is_euicc", true)
                    base.put("driver", obj.optString("driver", "usb-otg-apdu"))
                    base.put("chip", obj.optJSONObject("chip"))
                    base.put("profiles", obj.optJSONArray("profiles") ?: JSONArray())
                    if (obj.has("profile_error")) base.put("profile_error", obj.optString("profile_error"))
                }
                base
            }
            is UsbDiagBridge.SessionResult.Busy -> base.put("message", "DIAG 通道正忙，请稍后重试")
            is UsbDiagBridge.SessionResult.Error -> base.put("message", "eUICC 读取失败：${res.message}")
            else -> base.put("message", "未检测到已授权的 USB OTG 工程口")
        }
    }

    private fun runProfileCommand(reqTlv: ByteArray, okMsg: String): Pair<Boolean, String> {
        val res = diag.withSession(blocking = true) { s ->
            waitCardReady(s, 1)
            val ch = ApduChannel(s)
            if (!ch.open()) return@withSession false to "无法打开 eUICC ISD-R 通道"
            try {
                val resp = ch.es10xCommand(reqTlv)
                val code = ProtocolParsers.parseEs10cResultCode(resp)
                if (code == 0 || code == null) true to okMsg
                else false to "卡片返回错误码: $code"
            } finally {
                ch.close()
            }
        }
        return when (res) {
            is UsbDiagBridge.SessionResult.Ok -> res.value
            UsbDiagBridge.SessionResult.NotAttached -> false to "未检测到 USB OTG 工程口"
            UsbDiagBridge.SessionResult.NeedsPermission -> false to "尚未授予 USB OTG 权限"
            UsbDiagBridge.SessionResult.Busy -> false to "DIAG 通道正忙"
            is UsbDiagBridge.SessionResult.Error -> false to (res.message)
        }
    }

    fun enableProfile(iccid: String): Pair<Boolean, String> {
        val bcd = ProtocolParsers.encodeGsmBcdIccid(iccid)
        val inner = ProtocolParsers.concatBytes(
            ProtocolParsers.encodeTlv(0xA0, ProtocolParsers.encodeTlv(0x5A, bcd)),
            ProtocolParsers.encodeTlv(0x81, byteArrayOf(0x00)),
        )
        return runProfileCommand(ProtocolParsers.encodeTlv(0xBF31, inner), "已启用该 eSIM 套餐（若未自动驻网请重启设备）")
    }

    fun disableProfile(iccid: String): Pair<Boolean, String> {
        val bcd = ProtocolParsers.encodeGsmBcdIccid(iccid)
        val inner = ProtocolParsers.concatBytes(
            ProtocolParsers.encodeTlv(0xA0, ProtocolParsers.encodeTlv(0x5A, bcd)),
            ProtocolParsers.encodeTlv(0x81, byteArrayOf(0x00)),
        )
        return runProfileCommand(ProtocolParsers.encodeTlv(0xBF32, inner), "已禁用该 eSIM 套餐")
    }

    fun deleteProfile(iccid: String): Pair<Boolean, String> {
        val bcd = ProtocolParsers.encodeGsmBcdIccid(iccid)
        val inner = ProtocolParsers.encodeTlv(0x5A, bcd)
        return runProfileCommand(ProtocolParsers.encodeTlv(0xBF33, inner), "已永久删除该 eSIM 套餐")
    }

    fun setNickname(iccid: String, nickname: String): Pair<Boolean, String> {
        val bcd = ProtocolParsers.encodeGsmBcdIccid(iccid)
        val nickBytes = nickname.take(64).toByteArray(Charsets.UTF_8)
        val inner = ProtocolParsers.concatBytes(
            ProtocolParsers.encodeTlv(0x5A, bcd),
            ProtocolParsers.encodeTlv(0x90, nickBytes),
        )
        return runProfileCommand(ProtocolParsers.encodeTlv(0xBF29, inner), "备注已更新")
    }
}

private typealias DiagOk<T> = UsbDiagBridge.SessionResult.Ok<T>
