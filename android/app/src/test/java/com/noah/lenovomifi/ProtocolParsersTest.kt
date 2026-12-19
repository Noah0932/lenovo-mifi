package com.noah.lenovomifi

import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class ProtocolParsersTest {

    @Test
    fun testHdlcWrapAndExtractRoundTripWithEscapedBytes() {
        val text = "OK\r\n+BAND: 3\r\n"
        val payload = text.toByteArray(Charsets.UTF_8)
        // Include 0x7E and 0x7D inside sequence field to verify escaping.
        val pkt = ByteBuffer.allocate(8 + payload.size).order(ByteOrder.LITTLE_ENDIAN)
            .putInt(0x7E7D0102)
            .putShort((8 + payload.size).toShort())
            .put(0x9C.toByte())
            .put(0x00.toByte())
            .put(payload)
            .array()
        val wrapped = ProtocolParsers.hdlcWrap(pkt)
        assertEquals(0x7E.toByte(), wrapped.first())
        assertEquals(0x7E.toByte(), wrapped.last())
        assertEquals(text, ProtocolParsers.hdlcExtractAtText(wrapped))
    }

    @Test
    fun testValidateSafeAtAllowAndBlockList() {
        assertEquals("AT", ProtocolParsers.validateSafeAt("  AT  "))
        assertEquals("AT+SPLBAND=0", ProtocolParsers.validateSafeAt("AT+SPLBAND=0"))
        assertEquals("AT^NETSCAN=12,-120,2", ProtocolParsers.validateSafeAt("AT^NETSCAN=12,-120,2"))

        val blocked = listOf(
            "ATDMZ?",
            "ATD*99#",
            "AT+SSYS=2",
            "AT+SSYS=3",
            "AT+FORMAT",
            "AT+NVOPERATE=1",
            "AT+RMFILE=\"x\"",
        )
        for (cmd in blocked) {
            var threw = false
            try {
                ProtocolParsers.validateSafeAt(cmd)
            } catch (_: IllegalArgumentException) {
                threw = true
            }
            assertTrue("Expected $cmd to be blocked", threw)
        }
    }

    @Test
    fun testExtractJsonpPayloadJsonAndQuotedXml() {
        assertEquals("{\"state\":1}", ProtocolParsers.extractJsonpPayload("cb({\"state\":1});"))
        val xmlResp = "cb(\"<deviceinfo><strengthDbm>-80</strengthDbm></deviceinfo>\")"
        val extracted = ProtocolParsers.extractJsonpPayload(xmlResp)
        assertEquals("-80", ProtocolParsers.extractXmlTag(extracted, "strengthDbm"))
    }

    @Test
    fun testSplbandEncodeAndParseFactoryMasks() {
        val masks = ProtocolParsers.encodeBandBitmasks(ProtocolParsers.SUPPORTED_BANDS)
        assertEquals(416, masks.tdd)
        assertEquals(2056, masks.fddHi)
        assertEquals(213, masks.fddLo)

        val parsed = ProtocolParsers.parseSplband("+SPLBAND: 0,416,2056,213,0")
        assertTrue(parsed.getBoolean("is_default"))
        val bands = parsed.getJSONArray("enabled_bands")
        assertEquals(10, bands.length())
        assertEquals(1, bands.getInt(0))
        assertEquals(41, bands.getInt(9))
    }

    @Test
    fun testGsmBcdIccidRoundTrip() {
        // Synthetic dummy 19-digit ICCID (not real user data)
        val dummyIccid = "8901234567890123456"
        val bcd = ProtocolParsers.encodeGsmBcdIccid(dummyIccid)
        assertEquals(10, bcd.size)
        assertArrayEquals(
            ProtocolParsers.hexToBytes("981032547698103254F6"),
            bcd,
        )
        assertEquals(dummyIccid, ProtocolParsers.decodeGsmBcdIccid(bcd))
    }

    @Test
    fun testBerTlvParseEidInfo2AndProfiles() {
        val eidTlv = ProtocolParsers.encodeTlv(
            0xBF3E,
            ProtocolParsers.encodeTlv(0x5A, ProtocolParsers.hexToBytes("89049032000000000000000000000001")),
        )
        assertEquals(
            "89049032000000000000000000000001",
            ProtocolParsers.bytesToHex(ProtocolParsers.parseSingleTlv(eidTlv)!!.find(0x5A)!!.value),
        )

        val extRes = ProtocolParsers.encodeTlv(
            0x84,
            ProtocolParsers.concatBytes(
                ProtocolParsers.encodeTlv(0x81, byteArrayOf(0x01)),
                ProtocolParsers.encodeTlv(0x82, ProtocolParsers.hexToBytes("010203")),
            ),
        )
        val info2Tlv = ProtocolParsers.encodeTlv(0xBF22, extRes)
        val info2 = ProtocolParsers.parseEuiccInfo2(info2Tlv)
        assertEquals(0x010203L, info2.getLong("free_nvm_bytes"))

        val profile = ProtocolParsers.encodeTlv(
            0xE3,
            ProtocolParsers.concatBytes(
                ProtocolParsers.encodeTlv(0x5A, ProtocolParsers.encodeGsmBcdIccid("8901234567890123456")),
                ProtocolParsers.encodeTlv(0x9F70, byteArrayOf(0x01)),
                ProtocolParsers.encodeTlv(0x90, "TestCard".toByteArray(Charsets.UTF_8)),
                ProtocolParsers.encodeTlv(0x91, "DemoCarrier".toByteArray(Charsets.UTF_8)),
            ),
        )
        val listTlv = ProtocolParsers.encodeTlv(0xBF2D, ProtocolParsers.encodeTlv(0xA0, profile))
        val profs = ProtocolParsers.parseProfilesInfoResponse(listTlv)
        assertEquals(1, profs.length())
        assertEquals("enabled", profs.getJSONObject(0).getString("state"))
        assertEquals("TestCard", profs.getJSONObject(0).getString("nickname"))
        assertEquals("8901234567890123456", profs.getJSONObject(0).getString("iccid"))
    }

    @Test
    fun testFormatIpfilterCmdIpv6AndIpv4() {
        val v6 = JSONObject()
            .put("family", "ipv6").put("proto", 6)
            .put("port_start", 1).put("port_end", 1024)
            .put("action", "deny").put("chain", "RX")
        assertEquals(
            "AT+IPFILTER=add,ipv6,::,::,0,65535,1,1024,6,deny,RX,REMOTE,,,",
            ProtocolParsers.formatIpfilterCmd("add", v6),
        )
        val v4 = JSONObject()
            .put("family", "ipv4").put("proto", 17)
            .put("port_start", 53).put("port_end", 53)
            .put("action", "permit").put("chain", "INPUT")
        assertEquals(
            "AT+IPFILTER=del,ipv4,0.0.0.0,0.0.0.0,0,65535,53,53,17,permit,INPUT,REMOTE",
            ProtocolParsers.formatIpfilterCmd("del", v4),
        )
    }

    @Test
    fun testQuota32BitOverflowGuardHelper() {
        val quota1500Gb = 1500L * 1024L * 1024L * 1024L
        assertTrue(quota1500Gb > ProtocolParsers.INT32_MAX_BYTES)
        assertFalse(1024L * 1024L * 1024L > ProtocolParsers.INT32_MAX_BYTES)
    }
}
