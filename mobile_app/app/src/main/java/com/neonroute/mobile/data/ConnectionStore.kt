package com.neonroute.mobile.data

import android.content.Context
import android.net.Uri
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

data class ConnectionConfig(
    val baseUrl: String,
    val token: String = "",
)

class ConnectionStore(context: Context) {
    private val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    private val _config = MutableStateFlow(loadFromPrefs())
    val config: StateFlow<ConnectionConfig?> = _config.asStateFlow()

    private fun loadFromPrefs(): ConnectionConfig? {
        val url = prefs.getString(KEY_BASE_URL, null)?.trim().orEmpty()
        if (url.isEmpty()) return null
        val token = prefs.getString(KEY_TOKEN, "").orEmpty().trim()
        return ConnectionConfig(baseUrl = url.trimEnd('/'), token = token)
    }

    fun save(config: ConnectionConfig) {
        val cleanUrl = config.baseUrl.trim().trimEnd('/')
        val cleanToken = config.token.trim()
        prefs.edit()
            .putString(KEY_BASE_URL, cleanUrl)
            .putString(KEY_TOKEN, cleanToken)
            .apply()
        _config.value = ConnectionConfig(baseUrl = cleanUrl, token = cleanToken)
    }

    fun clear() {
        prefs.edit().remove(KEY_BASE_URL).remove(KEY_TOKEN).apply()
        _config.value = null
    }

    companion object {
        private const val PREFS_NAME = "neonroute_connection"
        private const val KEY_BASE_URL = "base_url"
        private const val KEY_TOKEN = "auth_token"

        fun parseQrUri(rawValue: String): ConnectionConfig? {
            val trimmed = rawValue.trim()
            if (!trimmed.startsWith("http://") && !trimmed.startsWith("https://")) {
                return null
            }
            return try {
                val uri = Uri.parse(trimmed)
                val scheme = uri.scheme ?: return null
                val host = uri.host ?: return null
                val portPart = if (uri.port != -1) ":${uri.port}" else ""
                val pathPart = uri.encodedPath?.trimEnd('/').orEmpty()
                val baseUrl = "$scheme://$host$portPart$pathPart".trimEnd('/')
                val token = uri.getQueryParameter("token")?.trim().orEmpty()
                ConnectionConfig(baseUrl = baseUrl, token = token)
            } catch (_: Exception) {
                null
            }
        }
    }
}
