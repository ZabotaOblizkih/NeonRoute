package com.neonroute.mobile.data

import android.content.Context
import android.net.Uri
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

enum class ConnectionMode(val label: String) {
    AUTO("Авто"),
    MANUAL_LOCAL("Локальный"),
    MANUAL_VPN("VPN"),
}

data class ConnectionConfig(
    val activeBaseUrl: String,
    val token: String = "",
    val mode: ConnectionMode = ConnectionMode.AUTO,
    val localUrl: String = "",
    val vpnUrl: String = "",
) {
    val baseUrl: String get() = activeBaseUrl
}

class ConnectionStore(context: Context) {
    private val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    private val _config = MutableStateFlow(loadFromPrefs())
    val config: StateFlow<ConnectionConfig?> = _config.asStateFlow()

    private fun loadFromPrefs(): ConnectionConfig? {
        val active = prefs.getString(KEY_BASE_URL, null)?.trim()?.trimEnd('/').orEmpty()
        val rawLocal = prefs.getString(KEY_LOCAL_URL, null)?.trim()?.trimEnd('/').orEmpty()
        val rawVpn = prefs.getString(KEY_VPN_URL, null)?.trim()?.trimEnd('/').orEmpty()
        if (active.isEmpty() && rawLocal.isEmpty() && rawVpn.isEmpty()) return null

        val token = prefs.getString(KEY_TOKEN, "").orEmpty().trim()
        val modeName = prefs.getString(KEY_MODE, ConnectionMode.AUTO.name).orEmpty()
        val mode = ConnectionMode.entries.firstOrNull { it.name == modeName } ?: ConnectionMode.AUTO

        val inferredLocal = if (rawLocal.isEmpty() && rawVpn.isEmpty() && !isVpnHost(active)) active else rawLocal
        val inferredVpn = if (rawLocal.isEmpty() && rawVpn.isEmpty() && isVpnHost(active)) active else rawVpn
        val effectiveActive = active.ifEmpty { inferredLocal.ifEmpty { inferredVpn } }

        return ConnectionConfig(
            activeBaseUrl = effectiveActive,
            token = token,
            mode = mode,
            localUrl = inferredLocal,
            vpnUrl = inferredVpn,
        )
    }

    fun save(config: ConnectionConfig) {
        val cleanActive = config.activeBaseUrl.trim().trimEnd('/')
        val cleanToken = config.token.trim()
        val cleanLocal = config.localUrl.trim().trimEnd('/')
        val cleanVpn = config.vpnUrl.trim().trimEnd('/')
        val normalized = ConnectionConfig(
            activeBaseUrl = cleanActive.ifEmpty { cleanLocal.ifEmpty { cleanVpn } },
            token = cleanToken,
            mode = config.mode,
            localUrl = cleanLocal,
            vpnUrl = cleanVpn,
        )
        prefs.edit()
            .putString(KEY_BASE_URL, normalized.activeBaseUrl)
            .putString(KEY_TOKEN, normalized.token)
            .putString(KEY_MODE, normalized.mode.name)
            .putString(KEY_LOCAL_URL, normalized.localUrl)
            .putString(KEY_VPN_URL, normalized.vpnUrl)
            .apply()
        _config.value = normalized
    }

    fun updateActiveBaseUrl(url: String) {
        val cur = _config.value ?: return
        val clean = url.trim().trimEnd('/')
        if (clean.isEmpty() || clean == cur.activeBaseUrl) return
        save(cur.copy(activeBaseUrl = clean))
    }

    fun updateModeAndUrls(mode: ConnectionMode, localUrl: String, vpnUrl: String) {
        val cur = _config.value ?: return
        val cleanLocal = localUrl.trim().trimEnd('/')
        val cleanVpn = vpnUrl.trim().trimEnd('/')
        val nextActive = when (mode) {
            ConnectionMode.MANUAL_LOCAL -> cleanLocal.ifEmpty { cur.activeBaseUrl }
            ConnectionMode.MANUAL_VPN -> cleanVpn.ifEmpty { cur.activeBaseUrl }
            ConnectionMode.AUTO -> cleanLocal.ifEmpty { cleanVpn.ifEmpty { cur.activeBaseUrl } }
        }
        save(
            cur.copy(
                mode = mode,
                localUrl = cleanLocal,
                vpnUrl = cleanVpn,
                activeBaseUrl = nextActive,
            )
        )
    }

    fun clear() {
        prefs.edit()
            .remove(KEY_BASE_URL)
            .remove(KEY_TOKEN)
            .remove(KEY_MODE)
            .remove(KEY_LOCAL_URL)
            .remove(KEY_VPN_URL)
            .apply()
        _config.value = null
    }

    companion object {
        private const val PREFS_NAME = "neonroute_connection"
        private const val KEY_BASE_URL = "base_url"
        private const val KEY_TOKEN = "auth_token"
        private const val KEY_MODE = "connection_mode"
        private const val KEY_LOCAL_URL = "local_url"
        private const val KEY_VPN_URL = "vpn_url"

        private fun isVpnHost(url: String): Boolean {
            return try {
                val host = Uri.parse(url).host.orEmpty()
                host.startsWith("100.")
            } catch (_: Exception) {
                false
            }
        }

        private fun normalizeHttpUrl(raw: String?): String? {
            val trimmed = raw?.trim().orEmpty()
            if (!trimmed.startsWith("http://") && !trimmed.startsWith("https://")) {
                return null
            }
            return try {
                val uri = Uri.parse(trimmed)
                val scheme = uri.scheme ?: return null
                val host = uri.host ?: return null
                val portPart = if (uri.port != -1) ":${uri.port}" else ""
                val pathPart = uri.encodedPath?.trimEnd('/').orEmpty()
                "$scheme://$host$portPart$pathPart".trimEnd('/')
            } catch (_: Exception) {
                null
            }
        }

        fun parseQrUri(rawValue: String): ConnectionConfig? {
            val baseUrl = normalizeHttpUrl(rawValue) ?: return null
            return try {
                val uri = Uri.parse(rawValue.trim())
                val token = uri.getQueryParameter("token")?.trim().orEmpty()
                val altRaw = uri.getQueryParameter("alt") ?: uri.getQueryParameter("vpn_url")
                val altUrl = normalizeHttpUrl(altRaw).orEmpty()

                val localUrl: String
                val vpnUrl: String
                if (altUrl.isNotEmpty()) {
                    localUrl = baseUrl
                    vpnUrl = altUrl
                } else if (isVpnHost(baseUrl)) {
                    localUrl = ""
                    vpnUrl = baseUrl
                } else {
                    localUrl = baseUrl
                    vpnUrl = ""
                }

                ConnectionConfig(
                    activeBaseUrl = baseUrl,
                    token = token,
                    mode = ConnectionMode.AUTO,
                    localUrl = localUrl,
                    vpnUrl = vpnUrl,
                )
            } catch (_: Exception) {
                null
            }
        }
    }
}
