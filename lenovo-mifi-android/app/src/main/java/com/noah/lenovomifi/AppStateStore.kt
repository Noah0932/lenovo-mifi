package com.noah.lenovomifi

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

class AppStateStore(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences("lenovo_mifi_state", Context.MODE_PRIVATE)
    private val lock = Any()

    var adminUser: String
        get() = synchronized(lock) { prefs.getString("admin_user", "admin") ?: "admin" }
        set(value) = synchronized(lock) { prefs.edit().putString("admin_user", value).apply() }

    var adminPassword: String
        get() = synchronized(lock) { prefs.getString("admin_password", "") ?: "" }
        set(value) = synchronized(lock) { prefs.edit().putString("admin_password", value).apply() }

    var customGateway: String
        get() = synchronized(lock) {
            val raw = (prefs.getString("custom_gateway", "") ?: "").trim()
            if (raw.isNotEmpty() && ProtocolParsers.isValidIpv4(raw)) raw else ""
        }
        set(value) = synchronized(lock) { prefs.edit().putString("custom_gateway", value.trim()).apply() }

    var simAutoSwitch: Boolean
        get() = synchronized(lock) { prefs.getBoolean("sim_auto_switch", false) }
        set(value) = synchronized(lock) { prefs.edit().putBoolean("sim_auto_switch", value).apply() }

    var disableCmhk: Boolean
        get() = synchronized(lock) { prefs.getBoolean("disable_cmhk", false) }
        set(value) = synchronized(lock) { prefs.edit().putBoolean("disable_cmhk", value).apply() }

    var disableExternal: Boolean
        get() = synchronized(lock) { prefs.getBoolean("disable_external", false) }
        set(value) = synchronized(lock) { prefs.edit().putBoolean("disable_external", value).apply() }

    var quotaEnabled: Boolean
        get() = synchronized(lock) { prefs.getBoolean("quota_enabled", true) }
        set(value) = synchronized(lock) { prefs.edit().putBoolean("quota_enabled", value).apply() }

    var quotaValue: Double
        get() = synchronized(lock) { java.lang.Double.longBitsToDouble(prefs.getLong("quota_value_bits", java.lang.Double.doubleToRawLongBits(1500.0))) }
        set(value) = synchronized(lock) { prefs.edit().putLong("quota_value_bits", java.lang.Double.doubleToRawLongBits(value)).apply() }

    var quotaUnit: String
        get() = synchronized(lock) {
            val u = (prefs.getString("quota_unit", "GB") ?: "GB").uppercase()
            if (u == "MB") "MB" else "GB"
        }
        set(value) = synchronized(lock) { prefs.edit().putString("quota_unit", value.uppercase()).apply() }

    var quotaBytes: Long
        get() = synchronized(lock) { prefs.getLong("quota_bytes", 1500L * 1024L * 1024L * 1024L) }
        set(value) = synchronized(lock) { prefs.edit().putLong("quota_bytes", value).apply() }

    var mtuV4: Int
        get() = synchronized(lock) { prefs.getInt("mtu_v4", 1500) }
        set(value) = synchronized(lock) { prefs.edit().putInt("mtu_v4", value).apply() }

    var mtuV6: Int
        get() = synchronized(lock) { prefs.getInt("mtu_v6", 1500) }
        set(value) = synchronized(lock) { prefs.edit().putInt("mtu_v6", value).apply() }

    var ipv6ShieldEnabled: Boolean
        get() = synchronized(lock) { prefs.getBoolean("ipv6_shield_enabled", false) }
        set(value) = synchronized(lock) { prefs.edit().putBoolean("ipv6_shield_enabled", value).apply() }

    fun getDisabledSimSlots(): Set<Int> = synchronized(lock) {
        val set = mutableSetOf<Int>()
        if (prefs.getBoolean("disable_cmhk", false)) set.add(1)
        if (prefs.getBoolean("disable_external", false)) set.add(2)
        set
    }

    fun getFirewallRules(): JSONArray = synchronized(lock) {
        val raw = prefs.getString("firewall_rules", "[]") ?: "[]"
        try {
            JSONArray(raw)
        } catch (_: Exception) {
            JSONArray()
        }
    }

    fun setFirewallRules(rules: JSONArray) = synchronized(lock) {
        prefs.edit().putString("firewall_rules", rules.toString()).apply()
    }

    companion object {
        fun ipv6ShieldRules(): List<JSONObject> = listOf(
            JSONObject().apply {
                put("id", "shield-tcp-1-1024"); put("family", "ipv6"); put("proto", 6)
                put("port_start", 1); put("port_end", 1024); put("action", "deny")
                put("chain", "RX"); put("preset", true); put("label", "TCP 1–1024")
            },
            JSONObject().apply {
                put("id", "shield-udp-1-1024"); put("family", "ipv6"); put("proto", 17)
                put("port_start", 1); put("port_end", 1024); put("action", "deny")
                put("chain", "RX"); put("preset", true); put("label", "UDP 1–1024")
            },
            JSONObject().apply {
                put("id", "shield-tcp-3389"); put("family", "ipv6"); put("proto", 6)
                put("port_start", 3389); put("port_end", 3389); put("action", "deny")
                put("chain", "RX"); put("preset", true); put("label", "RDP 3389")
            },
            JSONObject().apply {
                put("id", "shield-tcp-5900"); put("family", "ipv6"); put("proto", 6)
                put("port_start", 5900); put("port_end", 5900); put("action", "deny")
                put("chain", "RX"); put("preset", true); put("label", "VNC 5900")
            },
        )
    }
}
