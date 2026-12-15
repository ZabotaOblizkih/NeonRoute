package com.neonroute.mobile.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.sse.EventSource
import okhttp3.sse.EventSourceListener
import okhttp3.sse.EventSources
import java.io.IOException
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class UnauthorizedException(message: String = "Unauthorized (401)") : IOException(message)

class ApiHttpException(val statusCode: Int, message: String) : IOException(message)

class NeonRouteApi(
    private val connectionStore: ConnectionStore,
    private val onUnauthorized: () -> Unit,
) {
    val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

    private val authInterceptor = buildAuthInterceptor(connectionStore, onUnauthorized)

    val httpClient: OkHttpClient = OkHttpClient.Builder()
        .addInterceptor(authInterceptor)
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(180, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .build()

    private val sseFactory = EventSources.createFactory(
        httpClient.newBuilder()
            .readTimeout(0, TimeUnit.MILLISECONDS)
            .build()
    )

    fun resolveMediaUrl(relativeOrAbsolute: String?): String? {
        val raw = relativeOrAbsolute?.trim().orEmpty()
        if (raw.isEmpty()) return null
        if (raw.startsWith("file://") || raw.startsWith("content://") || raw.startsWith("/data/") || raw.startsWith("/storage/")) {
            return raw
        }
        val cfg = connectionStore.config.value ?: return raw
        val full = if (raw.startsWith("http://") || raw.startsWith("https://")) {
            raw
        } else {
            val slash = if (raw.startsWith("/")) "" else "/"
            "${cfg.baseUrl}$slash$raw"
        }
        if (cfg.token.isEmpty() || full.contains("token=")) return full
        val sep = if (full.contains("?")) "&" else "?"
        val encoded = URLEncoder.encode(cfg.token, "UTF-8")
        return "$full${sep}token=$encoded"
    }

    private fun requireBaseUrl(): String {
        return connectionStore.config.value?.baseUrl
            ?: throw IOException("Сервер не подключён")
    }

    private fun extractErrorMessage(code: Int, bodyStr: String): String {
        val detail = runCatching {
            json.parseToJsonElement(bodyStr).jsonObject["detail"]?.jsonPrimitive?.content
        }.getOrNull()?.trim()
        if (!detail.isNullOrEmpty()) return detail
        val trimmed = bodyStr.trim()
        return if (trimmed.isNotEmpty()) "HTTP $code: ${trimmed.take(300)}" else "HTTP $code"
    }

    private suspend inline fun <reified T> executeJson(request: Request): T = withContext(Dispatchers.IO) {
        httpClient.newCall(request).execute().use { resp ->
            if (resp.code == 401) throw UnauthorizedException()
            val bodyStr = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                throw ApiHttpException(resp.code, extractErrorMessage(resp.code, bodyStr))
            }
            json.decodeFromString<T>(bodyStr)
        }
    }

    suspend fun checkSystemStatusWithConfig(cfg: ConnectionConfig): SystemStatusResponse =
        withContext(Dispatchers.IO) {
            val req = Request.Builder()
                .url("${cfg.baseUrl}/api/system/status")
                .apply {
                    if (cfg.token.isNotEmpty()) {
                        header("Authorization", "Bearer ${cfg.token}")
                    }
                }
                .get()
                .build()
            val plainClient = OkHttpClient.Builder()
                .connectTimeout(8, TimeUnit.SECONDS)
                .readTimeout(10, TimeUnit.SECONDS)
                .build()
            plainClient.newCall(req).execute().use { resp ->
                if (resp.code == 401) throw UnauthorizedException("Неверный или просроченный токен (401)")
                val bodyStr = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    throw IOException("HTTP ${resp.code}: ${bodyStr.take(200)}")
                }
                json.decodeFromString<SystemStatusResponse>(bodyStr)
            }
        }

    suspend fun probeUrl(baseUrl: String, timeoutMs: Long = 1800L): Boolean = withContext(Dispatchers.IO) {
        val clean = baseUrl.trim().trimEnd('/')
        if (clean.isEmpty()) return@withContext false
        val probeClient = httpClient.newBuilder()
            .connectTimeout(timeoutMs, TimeUnit.MILLISECONDS)
            .readTimeout(timeoutMs, TimeUnit.MILLISECONDS)
            .build()
        val req = Request.Builder().url("$clean/api/system/health").get().build()
        try {
            probeClient.newCall(req).execute().use { resp ->
                resp.isSuccessful
            }
        } catch (_: Exception) {
            false
        }
    }

    suspend fun resolveAndVerifyActiveUrl(): String? {
        val cfg = connectionStore.config.value ?: return null
        return when (cfg.mode) {
            ConnectionMode.MANUAL_LOCAL -> {
                val target = cfg.localUrl.ifBlank { cfg.activeBaseUrl }
                if (target.isBlank()) return null
                connectionStore.updateActiveBaseUrl(target)
                if (probeUrl(target)) target else null
            }
            ConnectionMode.MANUAL_VPN -> {
                val target = cfg.vpnUrl.ifBlank { cfg.activeBaseUrl }
                if (target.isBlank()) return null
                connectionStore.updateActiveBaseUrl(target)
                if (probeUrl(target)) target else null
            }
            ConnectionMode.AUTO -> {
                val candidates = listOf(cfg.localUrl, cfg.vpnUrl, cfg.activeBaseUrl)
                    .map { it.trim().trimEnd('/') }
                    .filter { it.isNotEmpty() }
                    .distinct()
                for (cand in candidates) {
                    if (probeUrl(cand)) {
                        connectionStore.updateActiveBaseUrl(cand)
                        return cand
                    }
                }
                null
            }
        }
    }

    suspend fun getSystemStatus(): SystemStatusResponse {
        val req = Request.Builder().url("${requireBaseUrl()}/api/system/status").get().build()
        return executeJson(req)
    }

    suspend fun getCloudSync(): CloudSyncResponse {
        val req = Request.Builder().url("${requireBaseUrl()}/api/system/cloud-sync").get().build()
        return executeJson(req)
    }

    suspend fun syncSession(sessionId: String, payload: SyncSessionRequest): SyncSessionResponse {
        val body = json.encodeToString(payload).toRequestBody(JSON_MEDIA)
        val req = Request.Builder()
            .url("${requireBaseUrl()}/api/sessions/$sessionId/sync")
            .post(body)
            .build()
        return executeJson(req)
    }

    suspend fun setMode(mode: String): SetModeResponse {
        val body = json.encodeToString(SetModeRequest(mode)).toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/system/mode").post(body).build()
        return executeJson(req)
    }

    suspend fun unloadVram(): UnloadVramResponse {
        val body = "{}".toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/system/unload-vram").post(body).build()
        return executeJson(req)
    }

    suspend fun listSessions(): List<SessionSummaryDto> {
        val req = Request.Builder().url("${requireBaseUrl()}/api/sessions").get().build()
        return executeJson(req)
    }

    suspend fun getSession(sessionId: String): SessionDetailResponse {
        val req = Request.Builder().url("${requireBaseUrl()}/api/sessions/$sessionId").get().build()
        return executeJson(req)
    }

    suspend fun createSession(
        mode: String = "assistant",
        title: String? = null,
        characterId: String? = null,
    ): SessionMutationResponse {
        val body = json.encodeToString(CreateSessionRequest(mode, title, characterId))
            .toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/sessions").post(body).build()
        return executeJson(req)
    }

    suspend fun deleteSession(sessionId: String): SessionMutationResponse {
        val req = Request.Builder().url("${requireBaseUrl()}/api/sessions/$sessionId").delete().build()
        return executeJson(req)
    }

    suspend fun deleteLastMessage(sessionId: String) = withContext(Dispatchers.IO) {
        val req = Request.Builder()
            .url("${requireBaseUrl()}/api/sessions/$sessionId/messages/last")
            .delete()
            .build()
        httpClient.newCall(req).execute().use { resp ->
            if (resp.code == 401) throw UnauthorizedException()
            if (!resp.isSuccessful) throw IOException("HTTP ${resp.code}")
        }
    }

    suspend fun listCharacters(): List<CharacterSummaryDto> {
        val req = Request.Builder().url("${requireBaseUrl()}/api/characters").get().build()
        return executeJson(req)
    }

    suspend fun getCharacter(characterId: String): CharacterSummaryDto {
        val encoded = URLEncoder.encode(characterId.trim(), "UTF-8")
        val req = Request.Builder().url("${requireBaseUrl()}/api/characters/$encoded").get().build()
        return executeJson(req)
    }

    suspend fun createCharacter(payload: CharacterCreateRequestDto): CharacterMutationResponseDto {
        val body = json.encodeToString(payload).toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/characters").post(body).build()
        return executeJson(req)
    }

    suspend fun updateCharacter(
        characterId: String,
        payload: CharacterUpdateRequestDto,
    ): CharacterMutationResponseDto {
        val encoded = URLEncoder.encode(characterId.trim(), "UTF-8")
        val body = json.encodeToString(payload).toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/characters/$encoded").put(body).build()
        return executeJson(req)
    }

    suspend fun deleteCharacter(
        characterId: String,
        baseUpdatedAt: String? = null,
        forceOverwrite: Boolean = false,
    ): CharacterMutationResponseDto {
        val encoded = URLEncoder.encode(characterId.trim(), "UTF-8")
        val params = mutableListOf<String>()
        if (!baseUpdatedAt.isNullOrBlank()) {
            params.add("base_updated_at=${URLEncoder.encode(baseUpdatedAt, "UTF-8")}")
        }
        if (forceOverwrite) {
            params.add("force_overwrite=true")
        }
        val query = if (params.isNotEmpty()) "?${params.joinToString("&")}" else ""
        val req = Request.Builder().url("${requireBaseUrl()}/api/characters/$encoded$query").delete().build()
        return executeJson(req)
    }

    suspend fun syncCharacters(payload: CharacterSyncRequestDto): CharacterSyncResponseDto {
        val body = json.encodeToString(payload).toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/characters/sync").post(body).build()
        return executeJson(req)
    }

    suspend fun getProfile(): ProfileResponseDto {
        val req = Request.Builder().url("${requireBaseUrl()}/api/profile").get().build()
        return executeJson(req)
    }

    suspend fun updateProfile(payload: ProfileSyncRequestDto): ProfileSyncResponseDto {
        val body = json.encodeToString(payload).toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/profile").put(body).build()
        return executeJson(req)
    }

    suspend fun syncProfile(payload: ProfileSyncRequestDto): ProfileSyncResponseDto {
        val body = json.encodeToString(payload).toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/profile/sync").post(body).build()
        return executeJson(req)
    }

    suspend fun getSessionCast(sessionId: String): SessionCastResponseDto {
        val encoded = URLEncoder.encode(sessionId.trim(), "UTF-8")
        val req = Request.Builder().url("${requireBaseUrl()}/api/sessions/$encoded/cast").get().build()
        return executeJson(req)
    }

    fun userAvatarUrl(target: String): String? = resolveMediaUrl("/media/user-avatar/${target.trim()}")

    fun characterAvatarUrl(characterId: String): String? =
        resolveMediaUrl("/media/character-avatar/${characterId.trim()}")

    suspend fun abortChat(sessionId: String?, requestId: String?): ChatAbortResponse {
        val body = json.encodeToString(ChatAbortRequest(sessionId, requestId))
            .toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/chat/abort").post(body).build()
        return executeJson(req)
    }

    suspend fun generateArt(requestPayload: GenerateArtRequest): GenerateArtResponse {
        val body = json.encodeToString(requestPayload).toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/art/generate").post(body).build()
        return executeJson(req)
    }

    suspend fun getArtTaskStatus(taskId: String): ArtTaskStatusResponse {
        val req = Request.Builder().url("${requireBaseUrl()}/api/art/status/$taskId").get().build()
        return executeJson(req)
    }

    suspend fun getArtProgress(): ArtProgressResponse {
        val req = Request.Builder().url("${requireBaseUrl()}/api/art/progress").get().build()
        return executeJson(req)
    }

    suspend fun getLlmModels(mode: String? = null): LLMModelsResponse {
        val q = if (!mode.isNullOrBlank()) "?mode=${URLEncoder.encode(mode, "UTF-8")}" else ""
        val req = Request.Builder().url("${requireBaseUrl()}/api/system/llm-models$q").get().build()
        return executeJson(req)
    }

    suspend fun setLlmModel(
        modelId: String,
        mode: String? = null,
        loadNow: Boolean = false,
    ): SetLLMModelResponse {
        val body = json.encodeToString(SetLLMModelRequest(modelId = modelId, mode = mode, loadNow = loadNow))
            .toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/system/llm-model").post(body).build()
        return executeJson(req)
    }

    suspend fun getArtModels(sessionId: String? = null): ArtModelsResponse {
        val q = if (!sessionId.isNullOrBlank()) "?session_id=${URLEncoder.encode(sessionId, "UTF-8")}" else ""
        val req = Request.Builder().url("${requireBaseUrl()}/api/art/models$q").get().build()
        return executeJson(req)
    }

    suspend fun setActiveArtModel(modelId: String, sessionId: String? = null): SelectArtModelResponse {
        val body = json.encodeToString(SelectArtModelRequest(sessionId = sessionId, modelId = modelId))
            .toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/art/active-model").post(body).build()
        return executeJson(req)
    }

    suspend fun getVoiceStatus(): VoiceStatusResponse {
        val req = Request.Builder().url("${requireBaseUrl()}/api/voice/status").get().build()
        return executeJson(req)
    }

    suspend fun generateSceneBackground(sessionId: String, prompt: String = ""): SceneBackgroundResponse {
        val payload = GenerateArtRequest(
            sessionId = sessionId,
            prompt = prompt,
            asyncMode = true,
        )
        val body = json.encodeToString(payload).toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/art/scene-background").post(body).build()
        return executeJson(req)
    }

    suspend fun getArtGallery(sessionId: String? = null): ArtGalleryResponse {
        val q = if (!sessionId.isNullOrBlank()) "?session_id=${URLEncoder.encode(sessionId, "UTF-8")}" else ""
        val req = Request.Builder().url("${requireBaseUrl()}/api/art/gallery$q").get().build()
        return executeJson(req)
    }

    suspend fun transcribeVoice(wavBytes: ByteArray, sampleRate: Int = 16000): VoiceTranscribeResponse {
        val body = wavBytes.toRequestBody("audio/wav".toMediaType())
        val req = Request.Builder()
            .url("${requireBaseUrl()}/api/voice/transcribe?sample_rate=$sampleRate&filename=voice.wav")
            .post(body)
            .build()
        return executeJson(req)
    }

    suspend fun uploadDocument(
        filename: String,
        bytes: ByteArray,
        sessionId: String? = null,
    ): DocumentUploadResponse {
        val encodedName = URLEncoder.encode(filename, "UTF-8")
        val sidPart = if (!sessionId.isNullOrBlank()) {
            "&session_id=${URLEncoder.encode(sessionId, "UTF-8")}"
        } else {
            ""
        }
        val body = bytes.toRequestBody("application/octet-stream".toMediaType())
        val req = Request.Builder()
            .url("${requireBaseUrl()}/api/chat/document?filename=$encodedName$sidPart")
            .post(body)
            .build()
        return executeJson(req)
    }

    suspend fun abortVoice(sessionId: String?) = withContext(Dispatchers.IO) {
        val body = json.encodeToString(VoiceAbortRequest(sessionId = sessionId)).toRequestBody(JSON_MEDIA)
        val req = Request.Builder().url("${requireBaseUrl()}/api/voice/abort").post(body).build()
        httpClient.newCall(req).execute().use { resp ->
            if (resp.code == 401) throw UnauthorizedException()
        }
    }

    fun streamChat(payload: SendMessageRequest): Flow<SseChatEvent> {
        val body = json.encodeToString(payload).toRequestBody(JSON_MEDIA)
        val req = Request.Builder()
            .url("${requireBaseUrl()}/api/chat/stream")
            .header("Accept", "text/event-stream")
            .post(body)
            .build()
        return openChatSse(req)
    }

    fun regenerateChat(payload: RegenerateRequest): Flow<SseChatEvent> {
        val body = json.encodeToString(payload).toRequestBody(JSON_MEDIA)
        val req = Request.Builder()
            .url("${requireBaseUrl()}/api/chat/regenerate")
            .header("Accept", "text/event-stream")
            .post(body)
            .build()
        return openChatSse(req)
    }

    private fun openChatSse(request: Request): Flow<SseChatEvent> = callbackFlow {
        val listener = object : EventSourceListener() {
            override fun onEvent(eventSource: EventSource, id: String?, type: String?, data: String) {
                val mapped = when (type) {
                    "thought" -> SseChatEvent.Thought(data)
                    "thought_end" -> SseChatEvent.ThoughtEnd
                    "token" -> SseChatEvent.Token(data)
                    "done" -> SseChatEvent.Done(data)
                    "rpg_parsed" -> SseChatEvent.RpgParsed(data)
                    "status" -> SseChatEvent.Status(data)
                    "art_started" -> SseChatEvent.ArtStarted(data)
                    "art_error" -> SseChatEvent.ArtError(data)
                    "tts_ready" -> SseChatEvent.TtsReady(data)
                    "error" -> SseChatEvent.Error(data)
                    else -> null
                }
                if (mapped != null) {
                    trySend(mapped)
                }
                if (type == "error") {
                    close()
                }
            }

            override fun onClosed(eventSource: EventSource) {
                close()
            }

            override fun onFailure(eventSource: EventSource, t: Throwable?, response: Response?) {
                if (response?.code == 401) {
                    onUnauthorized()
                    close(UnauthorizedException())
                } else {
                    close(t ?: IOException("SSE connection failed (${response?.code})"))
                }
            }
        }
        val es = sseFactory.newEventSource(request, listener)
        awaitClose { es.cancel() }
    }

    fun subscribeSessionEvents(sessionId: String, lastEventId: String? = null): Flow<SessionPushEvent> =
        callbackFlow {
            val reqBuilder = Request.Builder()
                .url("${requireBaseUrl()}/api/sessions/$sessionId/events")
                .header("Accept", "text/event-stream")
                .get()
            if (!lastEventId.isNullOrBlank()) {
                reqBuilder.header("Last-Event-ID", lastEventId)
            }
            val listener = object : EventSourceListener() {
                override fun onEvent(eventSource: EventSource, id: String?, type: String?, data: String) {
                    val evName = type ?: "message"
                    if (evName != "ping") {
                        trySend(SessionPushEvent(id = id, event = evName, data = data))
                    }
                }

                override fun onClosed(eventSource: EventSource) {
                    close()
                }

                override fun onFailure(eventSource: EventSource, t: Throwable?, response: Response?) {
                    if (response?.code == 401) {
                        onUnauthorized()
                        close(UnauthorizedException())
                    } else {
                        close(t ?: IOException("Session events disconnected"))
                    }
                }
            }
            val es = sseFactory.newEventSource(reqBuilder.build(), listener)
            awaitClose { es.cancel() }
        }

    companion object {
        private val JSON_MEDIA = "application/json; charset=utf-8".toMediaType()

        fun buildAuthInterceptor(
            connectionStore: ConnectionStore,
            onUnauthorized: (() -> Unit)? = null,
        ): Interceptor = Interceptor { chain ->
            val cfg = connectionStore.config.value
            val reqBuilder = chain.request().newBuilder()
            if (cfg != null && cfg.token.isNotEmpty()) {
                reqBuilder.header("Authorization", "Bearer ${cfg.token}")
            }
            val response = chain.proceed(reqBuilder.build())
            if (response.code == 401) {
                onUnauthorized?.invoke()
            }
            response
        }
    }
}
