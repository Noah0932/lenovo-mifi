package com.noah.lenovomifi

import android.content.Context
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URLDecoder
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

class MiFiLocalServer(
    context: Context,
    private val client: MiFiRouterClient,
) {
    private val assets = context.applicationContext.assets
    private val running = AtomicBoolean(false)
    private var serverSocket: ServerSocket? = null
    private var executor: ExecutorService? = null

    val port: Int
        get() = serverSocket?.localPort ?: 0

    fun start(): Int {
        if (running.getAndSet(true)) return port
        val ss = ServerSocket(0, 64, InetAddress.getByName("127.0.0.1"))
        serverSocket = ss
        val pool = Executors.newCachedThreadPool()
        executor = pool
        Thread({
            while (running.get()) {
                val sock = try {
                    ss.accept()
                } catch (_: Exception) {
                    break
                }
                pool.execute { handleSocket(sock) }
            }
        }, "mifi-local-http").apply {
            isDaemon = true
            start()
        }
        return ss.localPort
    }

    fun stop() {
        running.set(false)
        try {
            serverSocket?.close()
        } catch (_: Exception) {
        }
        executor?.shutdownNow()
        serverSocket = null
        executor = null
    }

    private fun handleSocket(sock: Socket) {
        sock.use { s ->
            try {
                s.soTimeout = 15000
                val ins = BufferedInputStream(s.getInputStream())
                val outs = s.getOutputStream()

                val requestLine = readAsciiLine(ins) ?: return
                val parts = requestLine.split(" ")
                if (parts.size < 2) return
                val method = parts[0].uppercase(Locale.US)
                val rawTarget = parts[1]

                val headers = mutableMapOf<String, String>()
                while (true) {
                    val line = readAsciiLine(ins) ?: break
                    if (line.isEmpty()) break
                    val colon = line.indexOf(':')
                    if (colon > 0) {
                        headers[line.substring(0, colon).trim().lowercase(Locale.US)] = line.substring(colon + 1).trim()
                    }
                }

                val path = rawTarget.substringBefore('?')
                val query = rawTarget.substringAfter('?', "")

                if (method == "GET") {
                    handleGet(outs, path, query)
                } else if (method == "POST") {
                    val len = (headers["content-length"]?.toIntOrNull() ?: 0).coerceIn(0, 65536)
                    val bodyBytes = ByteArray(len)
                    var read = 0
                    while (read < len) {
                        val n = ins.read(bodyBytes, read, len - read)
                        if (n <= 0) break
                        read += n
                    }
                    handlePost(outs, path, headers, String(bodyBytes, 0, read, Charsets.UTF_8))
                } else {
                    sendJson(outs, 405, JSONObject().put("ok", false).put("error", "Method not allowed"))
                }
            } catch (_: Exception) {
            }
        }
    }

    private fun handleGet(outs: OutputStream, path: String, query: String) {
        when (path) {
            "/", "/index.html" -> sendAsset(outs, "panel_ui/index.html", "text/html; charset=utf-8")
            "/styles.css" -> sendAsset(outs, "panel_ui/styles.css", "text/css; charset=utf-8")
            "/app.js" -> sendAsset(outs, "panel_ui/app.js", "application/javascript; charset=utf-8")
            "/icon.svg" -> sendAsset(outs, "panel_ui/icon.svg", "image/svg+xml; charset=utf-8")
            "/api/health" -> sendJson(outs, 200, JSONObject().put("ok", true).put("app", "lenovo-mifi-android"))
            "/api/overview" -> {
                val full = parseQuery(query)["full"] == "1"
                try {
                    sendJson(outs, 200, client.fetchOverview(full))
                } catch (exc: Exception) {
                    sendJson(outs, 500, JSONObject().put("ok", false).put("error", exc.message ?: "error"))
                }
            }
            "/api/sms" -> {
                val qs = parseQuery(query)
                val page = qs["page"]?.toIntOrNull() ?: 1
                try {
                    val (code, payload) = client.apiGetSms(page)
                    sendJson(outs, code, payload)
                } catch (exc: Exception) {
                    sendJson(outs, 502, JSONObject().put("ok", false).put("error", "读取短信失败: ${exc.message}"))
                }
            }
            "/api/esim/status" -> {
                val qs = parseQuery(query)
                val force = qs["force"] == "1"
                try {
                    val (code, payload) = client.apiEsimStatus(force)
                    sendJson(outs, code, payload)
                } catch (exc: Exception) {
                    sendJson(outs, 502, JSONObject().put("ok", false).put("error", "读取 eSIM 状态失败: ${exc.message}"))
                }
            }
            "/api/eng/band_benchmark/status" -> {
                try {
                    val (code, payload) = client.apiEngBenchStatus()
                    sendJson(outs, code, payload)
                } catch (exc: Exception) {
                    sendJson(outs, 500, JSONObject().put("ok", false).put("error", exc.message ?: "error"))
                }
            }
            else -> sendJson(outs, 404, JSONObject().put("ok", false).put("error", "Not found"))
        }
    }

    private fun handlePost(outs: OutputStream, path: String, headers: Map<String, String>, rawBody: String) {
        if (headers["x-mifi-panel"] != "1") {
            sendJson(outs, 403, JSONObject().put("ok", false).put("error", "缺少安全校验头 X-MiFi-Panel"))
            return
        }
        val body = try {
            if (rawBody.isBlank()) JSONObject() else JSONObject(rawBody)
        } catch (_: Exception) {
            sendJson(outs, 400, JSONObject().put("ok", false).put("error", "JSON 请求体无效"))
            return
        }
        try {
            val (code, payload) = when (path) {
                "/api/auth/login" -> client.apiAuthLogin(body)
                "/api/sim/switch" -> client.apiSwitchSim(body)
                "/api/sim/policy" -> client.apiSetSimPolicy(body)
                "/api/network" -> client.apiSetNetwork(body)
                "/api/apn" -> client.apiSetApn(body)
                "/api/wifi" -> client.apiSetWifi(body)
                "/api/macfilter" -> client.apiSetMacFilter(body)
                "/api/dhcp" -> client.apiSetDhcp(body)
                "/api/sms/send" -> client.apiSendSms(body)
                "/api/sms/delete" -> client.apiDeleteSms(body)
                "/api/password" -> client.apiChangePassword(body)
                "/api/device/power" -> client.apiDevicePower(body)
                "/api/esim/action" -> client.apiEsimAction(body)
                "/api/eng/bands" -> client.apiEngBands(body)
                "/api/eng/celllock" -> client.apiEngCelllock(body)
                "/api/eng/wifi_adv" -> client.apiEngWifiAdv(body)
                "/api/eng/ussd" -> client.apiEngUssd(body)
                "/api/quota" -> client.apiSetQuota(body)
                "/api/eng/power_policy" -> client.apiEngPowerPolicy(body)
                "/api/eng/ratelimit" -> client.apiEngRatelimit(body)
                "/api/eng/netscan" -> client.apiEngNetscan(body)
                "/api/eng/band_benchmark/start" -> client.apiEngBenchStart(body)
                "/api/eng/band_benchmark/stop" -> client.apiEngBenchStop()
                "/api/eng/mtu" -> client.apiEngMtu(body)
                "/api/eng/firewall" -> client.apiEngFirewall(body)
                "/api/backup" -> client.runFirmwareBackup()
                else -> 404 to JSONObject().put("ok", false).put("error", "Unknown API endpoint")
            }
            client.invalidateConfigCache()
            sendJson(outs, code, payload)
        } catch (exc: Exception) {
            sendJson(outs, 502, JSONObject().put("ok", false).put("error", exc.message ?: exc.javaClass.simpleName))
        }
    }

    private fun sendAsset(outs: OutputStream, assetPath: String, contentType: String) {
        val bytes = try {
            assets.open(assetPath).use { it.readBytes() }
        } catch (_: Exception) {
            sendJson(outs, 404, JSONObject().put("ok", false).put("error", "Asset not found"))
            return
        }
        sendResponse(outs, 200, "OK", contentType, bytes, "no-cache")
    }

    private fun sendJson(outs: OutputStream, code: Int, data: JSONObject) {
        val reason = when (code) {
            200 -> "OK"
            400 -> "Bad Request"
            401 -> "Unauthorized"
            403 -> "Forbidden"
            404 -> "Not Found"
            405 -> "Method Not Allowed"
            409 -> "Conflict"
            500 -> "Internal Server Error"
            else -> "Bad Gateway"
        }
        sendResponse(outs, code, reason, "application/json; charset=utf-8", data.toString().toByteArray(Charsets.UTF_8), "no-store")
    }

    private fun sendResponse(
        outs: OutputStream,
        code: Int,
        reason: String,
        contentType: String,
        body: ByteArray,
        cacheControl: String,
    ) {
        val header = buildString {
            append("HTTP/1.1 $code $reason\r\n")
            append("Content-Type: $contentType\r\n")
            append("Content-Length: ${body.size}\r\n")
            append("Cache-Control: $cacheControl\r\n")
            append("X-Content-Type-Options: nosniff\r\n")
            append("Connection: close\r\n\r\n")
        }
        outs.write(header.toByteArray(Charsets.US_ASCII))
        outs.write(body)
        outs.flush()
    }

    private fun readAsciiLine(ins: BufferedInputStream): String? {
        val buf = ByteArrayOutputStream(128)
        while (true) {
            val b = ins.read()
            if (b == -1) return if (buf.size() == 0) null else buf.toString("US-ASCII")
            if (b == '\n'.code) break
            if (b != '\r'.code) buf.write(b)
            if (buf.size() > 8192) break
        }
        return buf.toString("US-ASCII")
    }

    private fun parseQuery(query: String): Map<String, String> {
        if (query.isEmpty()) return emptyMap()
        val map = mutableMapOf<String, String>()
        for (pair in query.split("&")) {
            val eq = pair.indexOf('=')
            if (eq > 0) {
                val k = URLDecoder.decode(pair.substring(0, eq), "UTF-8")
                val v = URLDecoder.decode(pair.substring(eq + 1), "UTF-8")
                map[k] = v
            }
        }
        return map
    }
}
