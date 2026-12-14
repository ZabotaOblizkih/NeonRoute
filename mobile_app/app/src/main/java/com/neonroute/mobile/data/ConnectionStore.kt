package com.neonroute.mobile.data

import android.content.Context
import android.content.SharedPreferences
import android.net.Uri
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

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

data class CloudSettingsConfig(
    val routingMode: RoutingMode = RoutingMode.AUTO_HYBRID,
    val syncCloudFromServer: Boolean = true,
    val autonomousEntered: Boolean = false,
    val cloudLlmEnabled: Boolean = false,
    val cloudLlmPreset: String = "openrouter",
    val cloudLlmBaseUrl: String = "https://openrouter.ai/api/v1",
    val cloudLlmModelId: String = "",
    val cloudLlmActiveRef: String = "",
    val cloudLlmCachedModels: List<String> = emptyList(),
    val cloudLlmApiKeysByPreset: Map<String, String> = emptyMap(),
    val cloudImageEnabled: Boolean = false,
    val cloudImagePreset: String = "cloudflare",
    val cloudImageAccountId: String = "",
    val cloudImageModelId: String = "@cf/leonardo/lucid-origin",
    val cloudImageAspectRatio: String = "auto",
    val cloudImageApiKeysByPreset: Map<String, String> = emptyMap(),
) {
    val activeLlmApiKey: String
        get() = cloudLlmApiKeysByPreset[cloudLlmPreset.lowercase()].orEmpty()

    val activeCloudflareToken: String
        get() = cloudImageApiKeysByPreset[cloudImagePreset.lowercase()].orEmpty()

    val hasConfiguredCloudLlm: Boolean
        get() = activeLlmApiKey.isNotBlank() &&
            cloudLlmModelId.isNotBlank() &&
            cloudLlmBaseUrl.isNotBlank()

    val hasConfiguredCloudImage: Boolean
        get() = cloudImagePreset == "cloudflare" &&
            cloudImageAccountId.isNotBlank() &&
            activeCloudflareToken.isNotBlank() &&
            cloudImageModelId.isNotBlank()
}

class ConnectionStore(context: Context) {
    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

    private val legacyPrefs: SharedPreferences =
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    private val securePrefs: SharedPreferences = createEncryptedPrefs(context) ?: legacyPrefs

    init {
        migrateLegacySecrets()
    }

    private val _config = MutableStateFlow(loadFromPrefs())
    val config: StateFlow<ConnectionConfig?> = _config.asStateFlow()

    private val _cloudSettings = MutableStateFlow(loadCloudSettings())
    val cloudSettings: StateFlow<CloudSettingsConfig> = _cloudSettings.asStateFlow()

    private fun createEncryptedPrefs(context: Context): SharedPreferences? {
        return runCatching {
            val masterKey = MasterKey.Builder(context)
                .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
                .build()
            EncryptedSharedPreferences.create(
                context,
                SECURE_PREFS_NAME,
                masterKey,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
            )
        }.getOrNull()
    }

    private fun migrateLegacySecrets() {
        if (securePrefs === legacyPrefs) return
        val migratedFlag = securePrefs.getBoolean(KEY_MIGRATED_LEGACY, false)
        val legacyToken = legacyPrefs.getString(KEY_TOKEN, null)?.trim().orEmpty()
        if (!migratedFlag || legacyToken.isNotEmpty()) {
            val secEdit = securePrefs.edit()
            if (legacyToken.isNotEmpty() && securePrefs.getString(KEY_TOKEN, "").isNullOrBlank()) {
                secEdit.putString(KEY_TOKEN, legacyToken)
            }
            secEdit.putBoolean(KEY_MIGRATED_LEGACY, true).apply()
            if (legacyToken.isNotEmpty()) {
                legacyPrefs.edit().remove(KEY_TOKEN).apply()
            }
        }
    }

    private fun loadFromPrefs(): ConnectionConfig? {
        val active = legacyPrefs.getString(KEY_BASE_URL, null)?.trim()?.trimEnd('/').orEmpty()
        val rawLocal = legacyPrefs.getString(KEY_LOCAL_URL, null)?.trim()?.trimEnd('/').orEmpty()
        val rawVpn = legacyPrefs.getString(KEY_VPN_URL, null)?.trim()?.trimEnd('/').orEmpty()
        if (active.isEmpty() && rawLocal.isEmpty() && rawVpn.isEmpty()) return null

        val token = securePrefs.getString(KEY_TOKEN, "").orEmpty().trim()
        val modeName = legacyPrefs.getString(KEY_MODE, ConnectionMode.AUTO.name).orEmpty()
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

    private fun readEncryptedMap(key: String): Map<String, String> {
        val raw = securePrefs.getString(key, null).orEmpty()
        if (raw.isBlank()) return emptyMap()
        return runCatching { json.decodeFromString<Map<String, String>>(raw) }
            .getOrDefault(emptyMap())
    }

    private fun readStringList(key: String): List<String> {
        val raw = legacyPrefs.getString(key, null).orEmpty()
        if (raw.isBlank()) return emptyList()
        return runCatching { json.decodeFromString<List<String>>(raw) }
            .getOrDefault(emptyList())
    }

    private fun loadCloudSettings(): CloudSettingsConfig {
        val routingName = legacyPrefs.getString(KEY_ROUTING_MODE, RoutingMode.AUTO_HYBRID.name).orEmpty()
        val routing = RoutingMode.entries.firstOrNull { it.name == routingName } ?: RoutingMode.AUTO_HYBRID
        val syncFlag = legacyPrefs.getBoolean(KEY_SYNC_CLOUD_FROM_SERVER, true)
        val autonomousEntered = legacyPrefs.getBoolean(KEY_AUTONOMOUS_ENTERED, false)

        val llmPreset = legacyPrefs.getString(KEY_CLOUD_LLM_PRESET, "openrouter")
            ?.trim()?.lowercase()?.ifBlank { "openrouter" } ?: "openrouter"
        val defaultLlmUrl = CloudConfigHelpers.providerMeta(llmPreset).baseUrl
        val llmUrl = legacyPrefs.getString(KEY_CLOUD_LLM_BASE_URL, defaultLlmUrl)
            ?.trim()?.trimEnd('/') ?: defaultLlmUrl
        val llmModelId = legacyPrefs.getString(KEY_CLOUD_LLM_MODEL_ID, "").orEmpty().trim()
        val llmActiveRef = legacyPrefs.getString(KEY_CLOUD_LLM_ACTIVE_REF, "").orEmpty().trim()
            .ifBlank { CloudConfigHelpers.makeCloudModelRef(llmPreset, llmModelId) }
        val llmCached = readStringList(KEY_CLOUD_LLM_CACHED_MODELS)
        val llmKeys = readEncryptedMap(KEY_CLOUD_LLM_KEYS_MAP)

        val imgPreset = legacyPrefs.getString(KEY_CLOUD_IMG_PRESET, "cloudflare")
            ?.trim()?.lowercase()?.ifBlank { "cloudflare" } ?: "cloudflare"
        val imgModelId = legacyPrefs.getString(KEY_CLOUD_IMG_MODEL_ID, "@cf/leonardo/lucid-origin")
            ?.trim()?.ifBlank { "@cf/leonardo/lucid-origin" } ?: "@cf/leonardo/lucid-origin"
        val imgAr = legacyPrefs.getString(KEY_CLOUD_IMG_AR, "auto")
            ?.trim()?.lowercase()?.ifBlank { "auto" } ?: "auto"
        val cfAccId = securePrefs.getString(KEY_CLOUDFLARE_ACCOUNT_ID, "").orEmpty().trim()
        val imgKeys = readEncryptedMap(KEY_CLOUD_IMG_KEYS_MAP)

        return CloudSettingsConfig(
            routingMode = routing,
            syncCloudFromServer = syncFlag,
            autonomousEntered = autonomousEntered,
            cloudLlmEnabled = legacyPrefs.getBoolean(KEY_CLOUD_LLM_ENABLED, false),
            cloudLlmPreset = llmPreset,
            cloudLlmBaseUrl = llmUrl,
            cloudLlmModelId = llmModelId,
            cloudLlmActiveRef = llmActiveRef,
            cloudLlmCachedModels = llmCached,
            cloudLlmApiKeysByPreset = llmKeys,
            cloudImageEnabled = legacyPrefs.getBoolean(KEY_CLOUD_IMG_ENABLED, false),
            cloudImagePreset = imgPreset,
            cloudImageAccountId = cfAccId,
            cloudImageModelId = imgModelId,
            cloudImageAspectRatio = imgAr,
            cloudImageApiKeysByPreset = imgKeys,
        )
    }

    fun saveCloudSettings(next: CloudSettingsConfig) {
        val cleanLlmPreset = next.cloudLlmPreset.trim().lowercase().ifBlank { "openrouter" }
        val cleanLlmUrl = next.cloudLlmBaseUrl.trim().trimEnd('/')
            .ifBlank { CloudConfigHelpers.providerMeta(cleanLlmPreset).baseUrl }
        val cleanLlmModel = next.cloudLlmModelId.trim()
        val cleanLlmRef = CloudConfigHelpers.makeCloudModelRef(cleanLlmPreset, cleanLlmModel)
        val cleanLlmKeys = next.cloudLlmApiKeysByPreset
            .mapKeys { it.key.trim().lowercase() }
            .mapValues { CloudConfigHelpers.sanitizeApiKeyInput(it.value) }
            .filterValues { it.isNotEmpty() }

        val cleanImgPreset = next.cloudImagePreset.trim().lowercase().ifBlank { "cloudflare" }
        val cleanCfAccount = CloudConfigHelpers.extractCloudflareAccountId(next.cloudImageAccountId)
            ?: next.cloudImageAccountId.trim().lowercase()
        val cleanImgModel = next.cloudImageModelId.trim().ifBlank { "@cf/leonardo/lucid-origin" }
        val cleanImgAr = next.cloudImageAspectRatio.trim().lowercase().ifBlank { "auto" }
        val cleanImgKeys = next.cloudImageApiKeysByPreset
            .mapKeys { it.key.trim().lowercase() }
            .mapValues { CloudConfigHelpers.sanitizeApiKeyInput(it.value) }
            .filterValues { it.isNotEmpty() }

        val normalized = next.copy(
            cloudLlmPreset = cleanLlmPreset,
            cloudLlmBaseUrl = cleanLlmUrl,
            cloudLlmModelId = cleanLlmModel,
            cloudLlmActiveRef = cleanLlmRef,
            cloudLlmApiKeysByPreset = cleanLlmKeys,
            cloudImagePreset = cleanImgPreset,
            cloudImageAccountId = cleanCfAccount,
            cloudImageModelId = cleanImgModel,
            cloudImageAspectRatio = cleanImgAr,
            cloudImageApiKeysByPreset = cleanImgKeys,
        )

        securePrefs.edit()
            .putString(KEY_CLOUD_LLM_KEYS_MAP, json.encodeToString(normalized.cloudLlmApiKeysByPreset))
            .putString(KEY_CLOUD_IMG_KEYS_MAP, json.encodeToString(normalized.cloudImageApiKeysByPreset))
            .putString(KEY_CLOUDFLARE_ACCOUNT_ID, normalized.cloudImageAccountId)
            .apply()

        legacyPrefs.edit()
            .putString(KEY_ROUTING_MODE, normalized.routingMode.name)
            .putBoolean(KEY_SYNC_CLOUD_FROM_SERVER, normalized.syncCloudFromServer)
            .putBoolean(KEY_AUTONOMOUS_ENTERED, normalized.autonomousEntered)
            .putBoolean(KEY_CLOUD_LLM_ENABLED, normalized.cloudLlmEnabled)
            .putString(KEY_CLOUD_LLM_PRESET, normalized.cloudLlmPreset)
            .putString(KEY_CLOUD_LLM_BASE_URL, normalized.cloudLlmBaseUrl)
            .putString(KEY_CLOUD_LLM_MODEL_ID, normalized.cloudLlmModelId)
            .putString(KEY_CLOUD_LLM_ACTIVE_REF, normalized.cloudLlmActiveRef)
            .putString(KEY_CLOUD_LLM_CACHED_MODELS, json.encodeToString(normalized.cloudLlmCachedModels))
            .putBoolean(KEY_CLOUD_IMG_ENABLED, normalized.cloudImageEnabled)
            .putString(KEY_CLOUD_IMG_PRESET, normalized.cloudImagePreset)
            .putString(KEY_CLOUD_IMG_MODEL_ID, normalized.cloudImageModelId)
            .putString(KEY_CLOUD_IMG_AR, normalized.cloudImageAspectRatio)
            .apply()

        _cloudSettings.value = normalized
    }

    fun setSyncCloudFromServer(enabled: Boolean) {
        saveCloudSettings(_cloudSettings.value.copy(syncCloudFromServer = enabled))
    }

    fun enterAutonomousCloudMode() {
        val cur = _cloudSettings.value
        val nextRouting = if (_config.value == null) RoutingMode.DIRECT_CLOUD else cur.routingMode
        saveCloudSettings(
            cur.copy(
                autonomousEntered = true,
                routingMode = nextRouting,
                cloudLlmEnabled = true,
            )
        )
    }

    fun applyServerCloudSync(sync: CloudSyncResponse) {
        val cur = _cloudSettings.value
        val llm = sync.cloudApi
        val img = sync.cloudImageApi

        val mergedLlmKeys = cur.cloudLlmApiKeysByPreset.toMutableMap().apply {
            llm.apiKeysByPreset.forEach { (k, v) ->
                val clean = CloudConfigHelpers.sanitizeApiKeyInput(v)
                if (clean.isNotEmpty()) put(k.trim().lowercase(), clean)
            }
        }
        val mergedImgKeys = cur.cloudImageApiKeysByPreset.toMutableMap().apply {
            img.apiKeysByPreset.forEach { (k, v) ->
                val clean = CloudConfigHelpers.sanitizeApiKeyInput(v)
                if (clean.isNotEmpty()) put(k.trim().lowercase(), clean)
            }
        }

        val llmPreset = llm.preset.trim().lowercase().ifBlank { cur.cloudLlmPreset }
        val llmModel = llm.modelId.trim().ifBlank { cur.cloudLlmModelId }
        val syncedModelIds = llm.savedModels.mapNotNull { it.modelId.trim().takeIf { m -> m.isNotEmpty() } }
        val mergedModels = (listOfNotNull(llmModel.takeIf { it.isNotEmpty() }) + syncedModelIds + cur.cloudLlmCachedModels)
            .distinct()
            .take(80)

        val cfAcc = CloudConfigHelpers.extractCloudflareAccountId(img.accountId)
            ?: CloudConfigHelpers.extractCloudflareAccountId(img.baseUrl)
            ?: cur.cloudImageAccountId

        val imgModel = if (img.preset.equals("cloudflare", ignoreCase = true) && img.modelId.isNotBlank()) {
            img.modelId.trim()
        } else {
            cur.cloudImageModelId
        }

        saveCloudSettings(
            cur.copy(
                cloudLlmEnabled = llm.enabled || cur.cloudLlmEnabled,
                cloudLlmPreset = llmPreset,
                cloudLlmBaseUrl = llm.baseUrl.trim().trimEnd('/')
                    .ifBlank { CloudConfigHelpers.providerMeta(llmPreset).baseUrl },
                cloudLlmModelId = llmModel,
                cloudLlmActiveRef = llm.activeModel.trim()
                    .ifBlank { CloudConfigHelpers.makeCloudModelRef(llmPreset, llmModel) },
                cloudLlmCachedModels = mergedModels,
                cloudLlmApiKeysByPreset = mergedLlmKeys,
                cloudImageEnabled = img.enabled || cur.cloudImageEnabled,
                cloudImagePreset = img.preset.trim().lowercase().ifBlank { "cloudflare" },
                cloudImageAccountId = cfAcc,
                cloudImageModelId = imgModel,
                cloudImageAspectRatio = img.defaultAspectRatio.trim().lowercase().ifBlank { cur.cloudImageAspectRatio },
                cloudImageApiKeysByPreset = mergedImgKeys,
            )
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
        securePrefs.edit()
            .putString(KEY_TOKEN, normalized.token)
            .apply()
        legacyPrefs.edit()
            .putString(KEY_BASE_URL, normalized.activeBaseUrl)
            .remove(KEY_TOKEN)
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

    fun clearPcConnectionOnly() {
        securePrefs.edit().remove(KEY_TOKEN).apply()
        legacyPrefs.edit()
            .remove(KEY_BASE_URL)
            .remove(KEY_TOKEN)
            .remove(KEY_MODE)
            .remove(KEY_LOCAL_URL)
            .remove(KEY_VPN_URL)
            .apply()
        _config.value = null
    }

    fun clear() {
        clearPcConnectionOnly()
        saveCloudSettings(_cloudSettings.value.copy(autonomousEntered = false))
    }

    companion object {
        private const val PREFS_NAME = "neonroute_connection"
        private const val SECURE_PREFS_NAME = "neonroute_secure_prefs"
        private const val KEY_MIGRATED_LEGACY = "migrated_legacy_v1"

        private const val KEY_BASE_URL = "base_url"
        private const val KEY_TOKEN = "auth_token"
        private const val KEY_MODE = "connection_mode"
        private const val KEY_LOCAL_URL = "local_url"
        private const val KEY_VPN_URL = "vpn_url"

        private const val KEY_ROUTING_MODE = "routing_mode"
        private const val KEY_SYNC_CLOUD_FROM_SERVER = "sync_cloud_from_server"
        private const val KEY_AUTONOMOUS_ENTERED = "autonomous_entered"
        private const val KEY_CLOUD_LLM_ENABLED = "cloud_llm_enabled"
        private const val KEY_CLOUD_LLM_PRESET = "cloud_llm_preset"
        private const val KEY_CLOUD_LLM_BASE_URL = "cloud_llm_base_url"
        private const val KEY_CLOUD_LLM_MODEL_ID = "cloud_llm_model_id"
        private const val KEY_CLOUD_LLM_ACTIVE_REF = "cloud_llm_active_ref"
        private const val KEY_CLOUD_LLM_CACHED_MODELS = "cloud_llm_cached_models"
        private const val KEY_CLOUD_LLM_KEYS_MAP = "cloud_llm_keys_by_preset"
        private const val KEY_CLOUD_IMG_ENABLED = "cloud_img_enabled"
        private const val KEY_CLOUD_IMG_PRESET = "cloud_img_preset"
        private const val KEY_CLOUD_IMG_MODEL_ID = "cloud_img_model_id"
        private const val KEY_CLOUD_IMG_AR = "cloud_img_ar"
        private const val KEY_CLOUD_IMG_KEYS_MAP = "cloud_img_keys_by_preset"
        private const val KEY_CLOUDFLARE_ACCOUNT_ID = "cloudflare_account_id"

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
