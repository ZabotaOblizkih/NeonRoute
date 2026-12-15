package com.neonroute.mobile.data

import android.util.Base64
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.sse.EventSource
import okhttp3.sse.EventSourceListener
import okhttp3.sse.EventSources
import java.io.File
import java.io.IOException
import java.util.UUID
import java.util.concurrent.TimeUnit

class CloudDirectException(val statusCode: Int, message: String) : IOException(message)

class CloudDirectClient {
    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

    private val httpClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(180, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .build()

    private val sseFactory = EventSources.createFactory(
        httpClient.newBuilder()
            .readTimeout(0, TimeUnit.MILLISECONDS)
            .build()
    )

    suspend fun fetchModels(
        preset: String,
        baseUrl: String,
        apiKey: String,
    ): List<String> = withContext(Dispatchers.IO) {
        val cleanUrl = baseUrl.trim().trimEnd('/')
        val cleanKey = CloudConfigHelpers.sanitizeApiKeyInput(apiKey)
        val meta = CloudConfigHelpers.providerMeta(preset)
        if (!cleanUrl.startsWith("http://") && !cleanUrl.startsWith("https://")) {
            throw CloudDirectException(400, "Укажите корректный Base URL провайдера")
        }
        if (meta.requiresKey && cleanKey.isEmpty()) {
            throw CloudDirectException(400, "Введите API-ключ для загрузки моделей")
        }

        val req = Request.Builder()
            .url("$cleanUrl/models")
            .header("Accept", "application/json")
            .apply {
                if (cleanKey.isNotEmpty()) {
                    header("Authorization", "Bearer $cleanKey")
                }
            }
            .get()
            .build()

        httpClient.newCall(req).execute().use { resp ->
            val bodyStr = resp.body?.string().orEmpty()
            if (resp.code in 401..403) {
                throw CloudDirectException(
                    resp.code,
                    "Ошибка авторизации облачного API (HTTP ${resp.code}): проверьте ключ."
                )
            }
            if (resp.code == 429) {
                throw CloudDirectException(429, "Превышен лимит запросов (HTTP 429). Повторите позже.")
            }
            if (!resp.isSuccessful) {
                throw CloudDirectException(resp.code, "Ошибка загрузки моделей (HTTP ${resp.code})")
            }

            val root = runCatching { json.parseToJsonElement(bodyStr).jsonObject }.getOrNull()
                ?: return@use emptyList()
            val arr = root["data"] as? JsonArray ?: return@use emptyList()
            val models = arr.mapNotNull { el ->
                val rawId = el.jsonObject["id"]?.jsonPrimitive?.content?.trim().orEmpty()
                val mid = if (rawId.startsWith("models/")) rawId.removePrefix("models/") else rawId
                mid.takeIf { it.isNotEmpty() && isLikelyChatModel(it) }
            }.distinct()

            if (preset.equals("openrouter", ignoreCase = true)) {
                val freeModels = models.filter { it.endsWith(":free", ignoreCase = true) }
                if (freeModels.isNotEmpty()) return@use freeModels + models.filterNot { it.endsWith(":free", ignoreCase = true) }
            }
            models
        }
    }

    fun streamChat(
        history: List<ChatMessageDto>,
        mode: String,
        memorySummary: String,
        preset: String,
        baseUrl: String,
        apiKey: String,
        modelId: String,
        userName: String = "Пользователь",
        userBio: String = "",
        activePersona: CachedUserPersona? = null,
        characterCard: CharacterSummaryDto? = null,
    ): Flow<SseChatEvent> = callbackFlow {
        val cleanUrl = baseUrl.trim().trimEnd('/')
        val cleanKey = CloudConfigHelpers.sanitizeApiKeyInput(apiKey)
        val cleanModel = modelId.trim()
        val meta = CloudConfigHelpers.providerMeta(preset)

        if (cleanUrl.isEmpty() || cleanModel.isEmpty() || (meta.requiresKey && cleanKey.isEmpty())) {
            trySend(SseChatEvent.Error("Облачная LLM не настроена: укажите провайдера, ключ и модель в «Системе»."))
            close()
            return@callbackFlow
        }

        val systemPrompt = buildSystemPrompt(
            mode = mode,
            memorySummary = memorySummary,
            userName = userName,
            userBio = userBio,
            activePersona = activePersona,
            characterCard = characterCard,
        )
        val msgsJson = buildJsonArray {
            add(
                buildJsonObject {
                    put("role", JsonPrimitive("system"))
                    put("content", JsonPrimitive(systemPrompt))
                }
            )
            history.takeLast(32).forEach { m ->
                val content = m.content.trim()
                if (content.isNotEmpty() && (m.role == "user" || m.role == "assistant")) {
                    add(
                        buildJsonObject {
                            put("role", JsonPrimitive(m.role))
                            put("content", JsonPrimitive(content))
                        }
                    )
                }
            }
        }

        val payload = buildJsonObject {
            put("model", JsonPrimitive(cleanModel))
            put("messages", msgsJson)
            put("stream", JsonPrimitive(true))
            put("temperature", JsonPrimitive(if (mode == "roleplay") 0.82 else 0.65))
        }.toString()

        val reqBuilder = Request.Builder()
            .url("$cleanUrl/chat/completions")
            .header("Accept", "text/event-stream")
            .header("Content-Type", "application/json")
            .post(payload.toRequestBody(JSON_MEDIA))
        if (cleanKey.isNotEmpty()) {
            reqBuilder.header("Authorization", "Bearer $cleanKey")
        }
        if (preset.equals("openrouter", ignoreCase = true)) {
            reqBuilder.header("HTTP-Referer", "https://neonroute.local")
            reqBuilder.header("X-Title", "NeonRoute Mobile")
        }

        val normalBuf = StringBuilder()
        var inThinkTag = false
        var closedByDone = false

        fun processNormalChunk(rawPiece: String) {
            if (rawPiece.isEmpty()) return
            var rem = rawPiece
            while (rem.isNotEmpty()) {
                if (inThinkTag) {
                    val endIdx = rem.indexOf("</think>", ignoreCase = true)
                    if (endIdx >= 0) {
                        val tPart = rem.substring(0, endIdx)
                        if (tPart.isNotEmpty()) trySend(SseChatEvent.Thought(tPart))
                        inThinkTag = false
                        trySend(SseChatEvent.ThoughtEnd)
                        rem = rem.substring(endIdx + 8)
                    } else {
                        trySend(SseChatEvent.Thought(rem))
                        rem = ""
                    }
                } else {
                    val startIdx = rem.indexOf("<think>", ignoreCase = true)
                    if (startIdx >= 0) {
                        val nPart = rem.substring(0, startIdx)
                        if (nPart.isNotEmpty()) {
                            normalBuf.append(nPart)
                            trySend(SseChatEvent.Token(nPart))
                        }
                        inThinkTag = true
                        rem = rem.substring(startIdx + 7)
                    } else {
                        normalBuf.append(rem)
                        trySend(SseChatEvent.Token(rem))
                        rem = ""
                    }
                }
            }
        }

        val listener = object : EventSourceListener() {
            override fun onEvent(eventSource: EventSource, id: String?, type: String?, data: String) {
                val trimmed = data.trim()
                if (trimmed.isEmpty()) return
                if (trimmed == "[DONE]") {
                    if (!closedByDone) {
                        closedByDone = true
                        if (inThinkTag) {
                            inThinkTag = false
                            trySend(SseChatEvent.ThoughtEnd)
                        }
                        trySend(SseChatEvent.Done(normalBuf.toString()))
                    }
                    close()
                    return
                }
                val root = runCatching { json.parseToJsonElement(trimmed).jsonObject }.getOrNull() ?: return
                val errObj = root["error"] as? JsonObject
                if (errObj != null) {
                    val errMsg = errObj["message"]?.jsonPrimitive?.content ?: "Ошибка облачного API"
                    trySend(SseChatEvent.Error(errMsg))
                    close()
                    return
                }
                val choices = root["choices"] as? JsonArray ?: return
                val first = choices.firstOrNull()?.jsonObject ?: return
                val delta = first["delta"] as? JsonObject ?: first["message"] as? JsonObject ?: return

                val reasoning = delta["reasoning_content"]?.jsonPrimitive?.content
                    ?: delta["reasoning"]?.jsonPrimitive?.content
                if (!reasoning.isNullOrEmpty()) {
                    trySend(SseChatEvent.Thought(reasoning))
                }

                val content = delta["content"]?.jsonPrimitive?.content
                if (!content.isNullOrEmpty()) {
                    processNormalChunk(content)
                }
            }

            override fun onClosed(eventSource: EventSource) {
                if (!closedByDone) {
                    closedByDone = true
                    if (inThinkTag) trySend(SseChatEvent.ThoughtEnd)
                    trySend(SseChatEvent.Done(normalBuf.toString()))
                }
                close()
            }

            override fun onFailure(eventSource: EventSource, t: Throwable?, response: Response?) {
                val code = response?.code ?: 0
                val bodyPreview = runCatching { response?.body?.string().orEmpty().take(240) }.getOrDefault("")
                val msg = when (code) {
                    401, 403 -> "Ошибка авторизации облачного API (HTTP $code): проверьте API-ключ."
                    429 -> "Лимит запросов облачного API (HTTP 429). Попробуйте позже."
                    in 400..599 -> {
                        val detail = extractErrorMessage(bodyPreview)
                        "Ошибка облачного API [HTTP $code]: $detail"
                    }
                    else -> t?.message ?: "Не удалось подключиться к облачному API"
                }
                trySend(SseChatEvent.Error(msg))
                close()
            }
        }

        val es = sseFactory.newEventSource(reqBuilder.build(), listener)
        awaitClose { es.cancel() }
    }

    /**
     * Генерация изображения напрямую через Cloudflare Workers AI с маршрутизацией как в ForgeClient:
     * - @cf/black-forest-labs/flux-1-schnell -> JSON {"prompt": ...} без width/height (1024x1024)
     * - @cf/black-forest-labs/flux-2-klein-4b / 9b / dev -> multipart/form-data (prompt, width, height, steps)
     * - @cf/leonardo/lucid-origin / phoenix-1.0 и др. -> JSON (prompt, width, height) с фоллбэком на 400/422
     */
    suspend fun generateCloudflareImage(
        accountIdOrUrl: String,
        apiKey: String,
        modelId: String,
        prompt: String,
        aspectRatio: String,
        outputDir: File,
    ): File = withContext(Dispatchers.IO) {
        val accountId = CloudConfigHelpers.extractCloudflareAccountId(accountIdOrUrl)
            ?: throw CloudDirectException(400, "Не указан Cloudflare Account ID (32-символьный hex).")
        val cleanKey = CloudConfigHelpers.sanitizeApiKeyInput(apiKey)
        if (cleanKey.isEmpty()) {
            throw CloudDirectException(400, "Не указан Cloudflare Workers AI Token.")
        }
        val cleanPrompt = cleanImagePrompt(prompt)
        if (cleanPrompt.isEmpty()) {
            throw CloudDirectException(400, "Промпт для генерации изображения пуст.")
        }

        val cleanModel = modelId.trim().ifBlank { "@cf/leonardo/lucid-origin" }.trimStart('/')
        val lowModel = cleanModel.lowercase()
        val endpoint = "https://api.cloudflare.com/client/v4/accounts/$accountId/ai/run/$cleanModel"
        val (width, height) = CloudConfigHelpers.resolveCloudflareDimensions(aspectRatio)

        val isFlux1Schnell = lowModel.contains("flux-1-schnell")
        val isFlux2 = lowModel.contains("flux-2-")
        val isLeonardo = lowModel.startsWith("@cf/leonardo/") ||
            lowModel.contains("lucid-origin") ||
            lowModel.contains("phoenix-1.0")

        fun buildRequest(): Request {
            val builder = Request.Builder()
                .url(endpoint)
                .header("Authorization", "Bearer $cleanKey")
            return when {
                isFlux1Schnell -> {
                    val jsonBody = buildJsonObject {
                        put("prompt", JsonPrimitive(cleanPrompt))
                    }.toString()
                    builder.post(jsonBody.toRequestBody(JSON_MEDIA)).build()
                }
                isFlux2 -> {
                    val steps = if (lowModel.contains("flux-2-dev")) "20" else "4"
                    val mpBody = MultipartBody.Builder()
                        .setType(MultipartBody.FORM)
                        .addFormDataPart("prompt", cleanPrompt)
                        .addFormDataPart("width", width.toString())
                        .addFormDataPart("height", height.toString())
                        .addFormDataPart("steps", steps)
                        .build()
                    builder.post(mpBody).build()
                }
                else -> {
                    val jsonBody = buildJsonObject {
                        put("prompt", JsonPrimitive(cleanPrompt))
                        put("width", JsonPrimitive(width))
                        put("height", JsonPrimitive(height))
                    }.toString()
                    builder.post(jsonBody.toRequestBody(JSON_MEDIA)).build()
                }
            }
        }

        var response = httpClient.newCall(buildRequest()).execute()
        if (!isFlux1Schnell && !isFlux2 && !isLeonardo && (response.code == 400 || response.code == 422)) {
            response.close()
            val fallbackBody = buildJsonObject {
                put("prompt", JsonPrimitive(cleanPrompt))
            }.toString()
            val fallbackReq = Request.Builder()
                .url(endpoint)
                .header("Authorization", "Bearer $cleanKey")
                .post(fallbackBody.toRequestBody(JSON_MEDIA))
                .build()
            response = httpClient.newCall(fallbackReq).execute()
        }

        val imageBytes = response.use { resp ->
            val rawBytes = resp.body?.bytes() ?: ByteArray(0)
            if (resp.code in 401..403) {
                throw CloudDirectException(
                    resp.code,
                    "Ошибка авторизации Cloudflare Workers AI (HTTP ${resp.code}): проверьте Token и Account ID."
                )
            }
            if (resp.code == 429) {
                throw CloudDirectException(429, "Превышена квота Cloudflare Workers AI (HTTP 429).")
            }
            if (!resp.isSuccessful) {
                val errTxt = rawBytes.decodeToString()
                throw CloudDirectException(resp.code, "Ошибка Cloudflare [HTTP ${resp.code}]: ${extractErrorMessage(errTxt)}")
            }

            val ctype = resp.header("Content-Type").orEmpty().lowercase()
            if (ctype.contains("json") || rawBytes.firstOrNull() == '{'.code.toByte()) {
                val jsonText = rawBytes.decodeToString()
                val root = runCatching { json.parseToJsonElement(jsonText).jsonObject }.getOrNull()
                    ?: throw CloudDirectException(500, "Некорректный JSON-ответ от Cloudflare")
                val success = root["success"]?.jsonPrimitive?.content
                if (success == "false") {
                    throw CloudDirectException(500, "Cloudflare вернул ошибку: ${extractErrorMessage(jsonText)}")
                }
                val resObj = root["result"] as? JsonObject
                val b64 = resObj?.get("image")?.jsonPrimitive?.content
                    ?: (resObj?.get("images") as? JsonArray)?.firstOrNull()?.jsonPrimitive?.content
                    ?: root["image"]?.jsonPrimitive?.content
                    ?: throw CloudDirectException(500, "Cloudflare не вернул изображение в ответе")
                val pureB64 = if (b64.startsWith("data:") && b64.contains(";base64,")) {
                    b64.substringAfter(";base64,").trim()
                } else {
                    b64.trim()
                }
                Base64.decode(pureB64, Base64.DEFAULT)
            } else {
                rawBytes
            }
        }

        if (imageBytes.size < 100) {
            throw CloudDirectException(500, "Cloudflare вернул пустое изображение")
        }

        if (!outputDir.exists()) outputDir.mkdirs()
        val outFile = File(outputDir, "cf_${System.currentTimeMillis()}_${UUID.randomUUID().toString().take(6)}.png")
        outFile.writeBytes(imageBytes)
        outFile
    }

    internal fun buildSystemPrompt(
        mode: String,
        memorySummary: String,
        userName: String = "Пользователь",
        userBio: String = "",
        activePersona: CachedUserPersona? = null,
        characterCard: CharacterSummaryDto? = null,
    ): String {
        val normMode = mode.lowercase()
        val cleanUserName = userName.trim().ifBlank { "Пользователь" }
        val cleanUserBio = userBio.trim()

        if (normMode == "roleplay") {
            val parts = mutableListOf<String>()
            val charName = characterCard?.name?.trim().orEmpty()
            if (characterCard != null && charName.isNotEmpty()) {
                parts += "Ты отыгрываешь роль персонажа $charName. Полностью перевоплотись в этого персонажа и отвечай в характере сцены на языке пользователя."
                val cardLines = buildList {
                    characterCard.description?.trim()?.takeIf { it.isNotEmpty() }?.let { add("Описание: $it") }
                    characterCard.personality?.trim()?.takeIf { it.isNotEmpty() }?.let { add("Характер: $it") }
                    characterCard.scenario?.trim()?.takeIf { it.isNotEmpty() }?.let { add("Сценарий: $it") }
                    characterCard.systemPrompt?.trim()?.takeIf { it.isNotEmpty() }?.let { add("Инструкции: $it") }
                }
                if (cardLines.isNotEmpty()) {
                    parts += "<CharacterCard>\n${cardLines.joinToString("\n")}\n</CharacterCard>"
                }
            } else {
                parts += "Ты ведёшь интерактивную текстовую ролевую игру на языке пользователя. " +
                    "Отвечай атмосферно, последовательно и сохраняй характер сцены."
            }

            val pName = activePersona?.name?.trim().orEmpty().ifBlank { "Игрок" }
            val pGender = if (activePersona?.gender.equals("female", ignoreCase = true)) "Женский" else "Мужской"
            val playerLines = buildList {
                add("Имя протагониста: $pName")
                add("Пол: $pGender")
                activePersona?.personality?.trim()?.takeIf { it.isNotEmpty() }?.let { add("Характер: $it") }
                activePersona?.backstory?.trim()?.takeIf { it.isNotEmpty() }?.let { add("Предыстория: $it") }
                activePersona?.bio?.trim()?.takeIf { it.isNotEmpty() && activePersona.backstory.isBlank() }?.let {
                    add("О персонаже игрока: $it")
                }
                activePersona?.outfit?.trim()?.takeIf { it.isNotEmpty() }?.let { add("Одежда: $it") }
                activePersona?.visualDna?.trim()?.takeIf { it.isNotEmpty() }?.let { add("Внешность (Visual DNA): $it") }
            }
            parts += "<PlayerCharacter>\n${playerLines.joinToString("\n")}\nОбращайся к игроку по имени — $pName.\n</PlayerCharacter>"
            return parts.joinToString("\n\n")
        }

        val base = when (normMode) {
            "engineer", "engineering" ->
                "Ты Элария (NeonRoute Engineer) — опытный инженер-разработчик. Отвечай точно, кратко и по делу."
            else ->
                "Ты Элария — умный, живой и внимательный персональный ассистент в NeonRoute. " +
                    "Отвечай на русском языке (если пользователь не пишет на другом), ясно и по делу."
        }
        val sections = mutableListOf(base)
        val userInfoLines = buildList {
            add("Имя: $cleanUserName")
            if (cleanUserBio.isNotEmpty()) add("О себе: $cleanUserBio")
        }
        sections += "<UserInfo>\n${userInfoLines.joinToString("\n")}\n</UserInfo>"

        val cleanMem = memorySummary.trim()
        if (cleanMem.isNotEmpty()) {
            sections += "<UserMemory>\n$cleanMem\n</UserMemory>"
        }
        return sections.joinToString("\n\n")
    }

    private fun cleanImagePrompt(rawPrompt: String): String {
        var txt = rawPrompt.trim()
        txt = txt.replace(Regex("<lora:[^>]+>", RegexOption.IGNORE_CASE), "")
        txt = txt.replace(Regex("--(?:ar|neg|negative|model|style|size|w|h)\\s+\\S+", RegexOption.IGNORE_CASE), "")
        txt = txt.replace(Regex("--hands\\b|--self\\b", RegexOption.IGNORE_CASE), "")
        txt = txt.replace(Regex("\\s*,\\s*(?:,\\s*)+"), ", ")
        return txt.trim(' ', ',')
    }

    private fun isLikelyChatModel(modelId: String): Boolean {
        val low = modelId.trim().lowercase()
        if (low.isEmpty() || low == "aqa") return false
        val markers = listOf(
            "-tts", "-image", "nano-banana", "imagen", "embedding", "whisper",
            "moderation", "dall-e", "lyria", "transcribe", "-live", "realtime",
            "sora", "veo", "audio-preview", "native-audio", "prompt-guard", "llama-guard"
        )
        return markers.none { low.contains(it) }
    }

    private fun extractErrorMessage(body: String): String {
        val parsed = runCatching {
            val obj = json.parseToJsonElement(body).jsonObject
            (obj["error"] as? JsonObject)?.get("message")?.jsonPrimitive?.content
                ?: (obj["errors"] as? JsonArray)?.firstOrNull()?.jsonObject?.get("message")?.jsonPrimitive?.content
                ?: obj["message"]?.jsonPrimitive?.content
                ?: obj["detail"]?.jsonPrimitive?.content
        }.getOrNull()?.trim()
        return if (!parsed.isNullOrBlank()) parsed else body.trim().take(240).ifBlank { "Неизвестная ошибка" }
    }

    companion object {
        private val JSON_MEDIA = "application/json; charset=utf-8".toMediaType()
    }
}
