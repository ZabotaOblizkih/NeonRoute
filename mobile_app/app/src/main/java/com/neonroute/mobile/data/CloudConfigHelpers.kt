package com.neonroute.mobile.data

enum class RoutingMode(val label: String, val shortLabel: String) {
    AUTO_HYBRID("Авто (ПК → Облако)", "Авто (ПК → Облако)"),
    SERVER_ONLY("Только ПК", "Только ПК"),
    DIRECT_CLOUD("Только Облако", "Только Облако"),
}

data class CloudProviderMeta(
    val id: String,
    val label: String,
    val baseUrl: String,
    val keyUrl: String,
    val freeTierNote: String,
    val requiresKey: Boolean = true,
)

data class CloudflareImageModelMeta(
    val modelId: String,
    val displayName: String,
    val badge: String,
    val supportsAspectRatio: Boolean,
    val tierNote: String,
)

data class AspectRatioOption(
    val id: String,
    val label: String,
)

object CloudConfigHelpers {
    const val CLOUD_MODEL_REF_PREFIX = "cloud::"
    const val CLOUDFLARE_PORTAL_URL =
        "https://dash.cloudflare.com/?to=/:account/ai/workers-ai/api-quick-start"
    const val CLOUDFLARE_RUN_URL_TEMPLATE =
        "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run"

    val CLOUD_LLM_PROVIDERS: List<CloudProviderMeta> = listOf(
        CloudProviderMeta(
            id = "openrouter",
            label = "OpenRouter",
            baseUrl = "https://openrouter.ai/api/v1",
            keyUrl = "https://openrouter.ai/settings/keys",
            freeTierNote = "Бесплатные :free модели без карты",
        ),
        CloudProviderMeta(
            id = "groq",
            label = "Groq",
            baseUrl = "https://api.groq.com/openai/v1",
            keyUrl = "https://console.groq.com/keys",
            freeTierNote = "Бесплатный тир без карты (быстрый инференс)",
        ),
        CloudProviderMeta(
            id = "gemini",
            label = "Google Gemini AI Studio",
            baseUrl = "https://generativelanguage.googleapis.com/v1beta/openai",
            keyUrl = "https://aistudio.google.com/api-keys",
            freeTierNote = "Бесплатный лимит в AI Studio без карты",
        ),
        CloudProviderMeta(
            id = "cerebras",
            label = "Cerebras",
            baseUrl = "https://api.cerebras.ai/v1",
            keyUrl = "https://cloud.cerebras.ai",
            freeTierNote = "Бесплатный тир без карты",
        ),
        CloudProviderMeta(
            id = "mistral",
            label = "Mistral AI",
            baseUrl = "https://api.mistral.ai/v1",
            keyUrl = "https://console.mistral.ai/api-keys",
            freeTierNote = "Бесплатный Experiment-план",
        ),
        CloudProviderMeta(
            id = "huggingface",
            label = "Hugging Face Inference",
            baseUrl = "https://router.huggingface.co/v1",
            keyUrl = "https://huggingface.co/settings/tokens",
            freeTierNote = "Стартовые кредиты HF Inference",
        ),
        CloudProviderMeta(
            id = "deepseek",
            label = "DeepSeek",
            baseUrl = "https://api.deepseek.com/v1",
            keyUrl = "https://platform.deepseek.com/api_keys",
            freeTierNote = "Платное API",
        ),
        CloudProviderMeta(
            id = "openai",
            label = "OpenAI",
            baseUrl = "https://api.openai.com/v1",
            keyUrl = "https://platform.openai.com/api-keys",
            freeTierNote = "Платное API",
        ),
        CloudProviderMeta(
            id = "custom",
            label = "Custom (OpenAI-compatible)",
            baseUrl = "",
            keyUrl = "",
            freeTierNote = "Произвольный OpenAI-compatible сервер или прокси",
            requiresKey = false,
        ),
    )

    val CLOUDFLARE_VERIFIED_IMAGE_MODELS: List<CloudflareImageModelMeta> = listOf(
        CloudflareImageModelMeta(
            modelId = "@cf/leonardo/lucid-origin",
            displayName = "Leonardo Lucid Origin",
            badge = "Рекомендуется",
            supportsAspectRatio = true,
            tierNote = "Поддерживает пропорции --ar и negative_prompt",
        ),
        CloudflareImageModelMeta(
            modelId = "@cf/black-forest-labs/flux-1-schnell",
            displayName = "FLUX.1 Schnell (только 1:1)",
            badge = "Экономная • 1:1",
            supportsAspectRatio = false,
            tierNote = "Самая экономичная (~170 кадров/день), но только 1:1 (1024x1024)",
        ),
        CloudflareImageModelMeta(
            modelId = "@cf/black-forest-labs/flux-2-klein-4b",
            displayName = "FLUX.2 Klein 4B",
            badge = "FLUX.2 • --ar",
            supportsAspectRatio = true,
            tierNote = "Экономный FLUX.2 с поддержкой пропорций (multipart/form-data)",
        ),
        CloudflareImageModelMeta(
            modelId = "@cf/leonardo/phoenix-1.0",
            displayName = "Leonardo Phoenix 1.0",
            badge = "Leonardo • --ar",
            supportsAspectRatio = true,
            tierNote = "Детализированная модель Leonardo с пропорциями",
        ),
        CloudflareImageModelMeta(
            modelId = "@cf/black-forest-labs/flux-2-klein-9b",
            displayName = "FLUX.2 Klein 9B",
            badge = "FLUX.2 • --ar",
            supportsAspectRatio = true,
            tierNote = "Улучшенный FLUX.2 Klein 9B с поддержкой пропорций",
        ),
        CloudflareImageModelMeta(
            modelId = "@cf/black-forest-labs/flux-2-dev",
            displayName = "FLUX.2 Dev",
            badge = "Флагман • --ar",
            supportsAspectRatio = true,
            tierNote = "Флагманская модель FLUX.2 Dev (высокий расход Neurons)",
        ),
    )

    val ASPECT_RATIO_OPTIONS: List<AspectRatioOption> = listOf(
        AspectRatioOption("auto", "Авто"),
        AspectRatioOption("1:1", "1:1"),
        AspectRatioOption("3:4", "3:4"),
        AspectRatioOption("4:3", "4:3"),
        AspectRatioOption("16:9", "16:9"),
        AspectRatioOption("9:16", "9:16"),
    )

    private val BEARER_PREFIX_REGEX = Regex("^(?:authorization\\s*:\\s*)?bearer\\s+", RegexOption.IGNORE_CASE)
    private val WHITESPACE_REGEX = Regex("[\\s\\r\\n]+")
    private val CLOUDFLARE_ID_REGEX = Regex("(?<![0-9a-fA-F])([0-9a-fA-F]{32})(?![0-9a-fA-F])")

    fun providerMeta(presetId: String?): CloudProviderMeta {
        val clean = presetId?.trim()?.lowercase().orEmpty()
        return CLOUD_LLM_PROVIDERS.firstOrNull { it.id == clean } ?: CLOUD_LLM_PROVIDERS.first()
    }

    fun cloudflareModelMeta(modelId: String?): CloudflareImageModelMeta? {
        val clean = modelId?.trim()?.lowercase().orEmpty()
        return CLOUDFLARE_VERIFIED_IMAGE_MODELS.firstOrNull { it.modelId.lowercase() == clean }
    }

    fun isFlux1Schnell(modelId: String?): Boolean {
        return modelId?.trim()?.lowercase()?.contains("flux-1-schnell") == true
    }

    /**
     * 1-в-1 аналог utils.config_manager.sanitize_api_key_input:
     * удаляет кавычки, префикс 'Bearer ' / 'Authorization: Bearer ', пробелы и переносы.
     */
    fun sanitizeApiKeyInput(rawKey: String?): String {
        var valStr = rawKey?.trim().orEmpty()
        if (valStr.length >= 2 && valStr.first() == valStr.last() && (valStr.first() == '"' || valStr.first() == '\'')) {
            valStr = valStr.substring(1, valStr.length - 1).trim()
        }
        valStr = BEARER_PREFIX_REGEX.replaceFirst(valStr, "").trim()
        valStr = WHITESPACE_REGEX.replace(valStr, "")
        return valStr
    }

    /**
     * 1-в-1 аналог utils.config_manager.extract_cloudflare_account_id:
     * извлекает 32-символьный hex Account ID из голого ID, ссылки dash.cloudflare.com или API URL.
     */
    fun extractCloudflareAccountId(rawValue: String?): String? {
        val valStr = rawValue?.trim().orEmpty()
        if (valStr.isEmpty()) return null
        val low = valStr.lowercase()
        if (low.contains("<account_id>") || low.contains("{account_id}")) return null
        val match = CLOUDFLARE_ID_REGEX.find(valStr) ?: return null
        return match.groupValues[1].lowercase()
    }

    fun buildCloudflareRunBaseUrl(accountIdOrUrl: String?): String {
        val accId = extractCloudflareAccountId(accountIdOrUrl) ?: return ""
        return "https://api.cloudflare.com/client/v4/accounts/$accId/ai/run"
    }

    fun detectCloudPresetFromKey(rawKey: String?): String? {
        val clean = sanitizeApiKeyInput(rawKey)
        return when {
            clean.startsWith("sk-or-v1-") -> "openrouter"
            clean.startsWith("gsk_") -> "groq"
            clean.startsWith("AIza") -> "gemini"
            else -> null
        }
    }

    fun makeCloudModelRef(preset: String, modelId: String): String {
        val cleanId = modelId.trim()
        if (cleanId.isEmpty()) return ""
        if (cleanId.lowercase().startsWith(CLOUD_MODEL_REF_PREFIX)) {
            val parsed = parseCloudModelRef(cleanId)
            if (parsed != null) {
                return "$CLOUD_MODEL_REF_PREFIX${parsed.first.ifBlank { "custom" }}::${parsed.second}"
            }
        }
        val cleanPreset = preset.trim().lowercase().ifBlank { "custom" }
        return "$CLOUD_MODEL_REF_PREFIX$cleanPreset::$cleanId"
    }

    fun parseCloudModelRef(modelRef: String?): Pair<String, String>? {
        val raw = modelRef?.trim().orEmpty()
        if (!raw.lowercase().startsWith(CLOUD_MODEL_REF_PREFIX)) return null
        val rest = raw.substring(CLOUD_MODEL_REF_PREFIX.length).trim()
        if (rest.isEmpty()) return null
        val sepIdx = rest.indexOf("::")
        return if (sepIdx >= 0) {
            val p = rest.substring(0, sepIdx).trim().lowercase().ifBlank { "custom" }
            val m = rest.substring(sepIdx + 2).trim()
            if (m.isEmpty()) null else p to m
        } else {
            "" to rest
        }
    }

    fun resolveCloudflareDimensions(aspectRatio: String?): Pair<Int, Int> {
        return when (aspectRatio?.trim()?.lowercase()) {
            "1:1", "square", "closeup" -> 1024 to 1024
            "3:4", "portrait", "2:3", "vertical" -> 896 to 1152
            "4:3", "3:2", "landscape", "horizontal", "pair" -> 1152 to 896
            "16:9", "cinematic" -> 1344 to 768
            "9:16", "fullbody" -> 832 to 1216
            "21:9", "ultrawide" -> 1536 to 640
            else -> 896 to 1152
        }
    }
}
