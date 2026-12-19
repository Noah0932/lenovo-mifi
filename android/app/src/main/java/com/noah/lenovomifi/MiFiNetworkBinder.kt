package com.noah.lenovomifi

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import java.net.HttpURLConnection
import java.net.Inet4Address
import java.net.Inet6Address
import java.net.NetworkInterface
import java.net.Proxy
import java.net.URL
import javax.net.SocketFactory

data class MiFiConnection(
    val mode: String, // "usb", "wifi", "disconnected"
    val activeIface: String?,
    val ipv4: String?,
    val ipv6: String?,
    val gateway: String,
    val network: Network?,
    val hostMtu: Int?,
)

class MiFiNetworkBinder(
    context: Context,
    private val stateStore: AppStateStore,
) {
    private val cm = context.applicationContext.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager

    fun detectConnection(): MiFiConnection {
        val customGw = stateStore.customGateway
        var bestInfo: MiFiConnection? = null
        var bestScore = Int.MIN_VALUE

        @Suppress("DEPRECATION")
        val networks = try {
            cm.allNetworks
        } catch (_: Exception) {
            emptyArray()
        }

        for (net in networks) {
            val caps = try {
                cm.getNetworkCapabilities(net)
            } catch (_: Exception) {
                null
            } ?: continue
            val isEth = caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
            val isWifi = caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
            if (!isEth && !isWifi) continue

            val lp = try {
                cm.getLinkProperties(net)
            } catch (_: Exception) {
                null
            } ?: continue

            val info = extractLinkInfo(net, lp, if (isEth) "usb" else "wifi", customGw)
            var score = 0
            if (isEth) score += 100
            if (customGw.isNotEmpty() && (info.gateway == customGw || sameSubnet24(info.ipv4, customGw))) {
                score += 80
            }
            if (info.gateway.startsWith("192.168.0.") || (info.ipv4?.startsWith("192.168.0.") == true)) {
                score += 50
            }
            if (isRfc1918(info.ipv4)) {
                score += 10
            }
            if (score > bestScore) {
                bestScore = score
                bestInfo = info
            }
        }

        bestInfo?.let { return it }

        return MiFiConnection(
            mode = "disconnected",
            activeIface = null,
            ipv4 = null,
            ipv6 = null,
            gateway = customGw.ifEmpty { ProtocolParsers.DEFAULT_GW },
            network = null,
            hostMtu = null,
        )
    }

    private fun sameSubnet24(ip: String?, gw: String): Boolean {
        if (ip.isNullOrEmpty()) return false
        val p1 = ip.split(".")
        val p2 = gw.split(".")
        return p1.size == 4 && p2.size == 4 && p1[0] == p2[0] && p1[1] == p2[1] && p1[2] == p2[2]
    }

    private fun isRfc1918(ip: String?): Boolean {
        if (ip.isNullOrEmpty()) return false
        return ip.startsWith("192.168.") || ip.startsWith("10.") || Regex("^172\\.(1[6-9]|2[0-9]|3[0-1])\\.").containsMatchIn(ip)
    }

    private fun extractLinkInfo(
        net: Network,
        lp: LinkProperties,
        mode: String,
        customGw: String,
    ): MiFiConnection {
        var ipv4: String? = null
        var ipv6: String? = null
        for (la in lp.linkAddresses) {
            val addr = la.address
            if (addr is Inet4Address && ipv4 == null) {
                ipv4 = addr.hostAddress
            } else if (addr is Inet6Address && !addr.isLinkLocalAddress && !addr.isLoopbackAddress && ipv6 == null) {
                ipv6 = addr.hostAddress?.substringBefore('%')
            }
        }

        var routeGw: String? = null
        for (route in lp.routes) {
            val gw = route.gateway
            if (gw is Inet4Address && !gw.isAnyLocalAddress && !gw.isLoopbackAddress) {
                routeGw = gw.hostAddress
                if (route.isDefaultRoute) break
            }
        }

        val derivedGw = if (ipv4 != null && ipv4.startsWith("192.168.")) {
            val parts = ipv4.split(".")
            if (parts.size == 4) "192.168.${parts[2]}.1" else ProtocolParsers.DEFAULT_GW
        } else {
            ProtocolParsers.DEFAULT_GW
        }

        val iface = lp.interfaceName
        val mtu = if (!iface.isNullOrEmpty()) {
            try {
                NetworkInterface.getByName(iface)?.mtu?.takeIf { it > 0 }
            } catch (_: Exception) {
                null
            }
        } else null

        return MiFiConnection(
            mode = mode,
            activeIface = iface,
            ipv4 = ipv4,
            ipv6 = ipv6,
            gateway = customGw.ifEmpty { routeGw ?: derivedGw },
            network = net,
            hostMtu = mtu,
        )
    }

    fun openHttpConnection(network: Network?, url: URL): HttpURLConnection {
        val conn = if (network != null) {
            network.openConnection(url, Proxy.NO_PROXY)
        } else {
            url.openConnection(Proxy.NO_PROXY)
        }
        return conn as HttpURLConnection
    }

    fun socketFactory(network: Network?): SocketFactory =
        network?.socketFactory ?: SocketFactory.getDefault()
}
