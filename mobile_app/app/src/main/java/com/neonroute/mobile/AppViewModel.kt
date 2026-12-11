package com.neonroute.mobile

import android.app.Application
import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.neonroute.mobile.data.ApiHttpException
import com.neonroute.mobile.data.ArtGalleryItemDto
import com.neonroute.mobile.data.ArtModelItemDto
import com.neonroute.mobile.data.ArtProgressResponse
import com.neonroute.mobile.data.ImageActions
import com.neonroute.mobile.data.CharacterSummaryDto
import com.neonroute.mobile.data.ChatMessageDto
import com.neonroute.mobile.data.ConnectionConfig
import com.neonroute.mobile.data.ConnectionMode
import com.neonroute.mobile.data.ConnectionStore
import com.neonroute.mobile.data.DocumentUploadResponse
import com.neonroute.mobile.data.GenerateArtRequest
import com.neonroute.mobile.data.NeonRouteApi
import com.neonroute.mobile.data.RegenerateRequest
import com.neonroute.mobile.data.RpgParsedPayload
import com.neonroute.mobile.data.SendMessageRequest
import com.neonroute.mobile.data.SessionDetailResponse
import com.neonroute.mobile.data.SessionSummaryDto
import com.neonroute.mobile.data.SseChatEvent
import com.neonroute.mobile.data.SystemStatusResponse
import com.neonroute.mobile.data.UnauthorizedException
import com.neonroute.mobile.data.VoiceAudioManager
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.util.UUID

data class MainUiState(
    val isConnected: Boolean = false,
    val connectionConfig: ConnectionConfig? = null,
    val authError: String? = null,
    val isVerifyingQr: Boolean = false,
    val sessions: List<SessionSummaryDto> = emptyList(),
    val activeSession: SessionDetailResponse? = null,
    val messages: List<ChatMessageDto> = emptyList(),
    val isStreaming: Boolean = false,
    val isThinking: Boolean = false,
    val activeRequestId: String? = null,
    val artStatusBanner: String? = null,
    val artProgress: ArtProgressResponse? = null,
    val sceneBackgroundUrl: String? = null,
    val isRecording: Boolean = false,
    val asrReady: Boolean = true,
    val asrStatusText: String? = null,
    val llmModels: List<String> = emptyList(),
    val activeLlmModel: String? = null,
    val loadedLlmModel: String? = null,
    val isSwitchingLlmModel: Boolean = false,
    val artModels: List<ArtModelItemDto> = emptyList(),
    val activeArtModelId: String = "auto",
    val isSwitchingArtModel: Boolean = false,
    val characters: List<CharacterSummaryDto> = emptyList(),
    val galleryItems: List<ArtGalleryItemDto> = emptyList(),
    val systemStatus: SystemStatusResponse? = null,
    val attachedDocuments: List<DocumentUploadResponse> = emptyList(),
    val isUploadingDocument: Boolean = false,
    val snackbarMessage: String? = null,
)

class AppViewModel(application: Application) : AndroidViewModel(application) {
    val connectionStore = ConnectionStore(application)
    val voiceManager = VoiceAudioManager(application)

    private val _uiState = MutableStateFlow(
        MainUiState(
            isConnected = connectionStore.config.value != null,
            connectionConfig = connectionStore.config.value,
        )
    )
    val uiState: StateFlow<MainUiState> = _uiState.asStateFlow()

    val api: NeonRouteApi = NeonRouteApi(
        connectionStore = connectionStore,
        onUnauthorized = { handleUnauthorized() },
    )

    val imageLoader = api.createImageLoader(application)

    private var streamJob: Job? = null
    private var eventsJob: Job? = null
    private var artProgressJob: Job? = null
    private var lastEventId: String? = null

    init {
        viewModelScope.launch {
            connectionStore.config.collect { cfg ->
                _uiState.update { it.copy(connectionConfig = cfg) }
            }
        }
        if (connectionStore.config.value != null) {
            bootstrapConnectedSession()
        }
    }

    private fun handleUnauthorized() {
        streamJob?.cancel()
        eventsJob?.cancel()
        artProgressJob?.cancel()
        connectionStore.clear()
        _uiState.update {
            MainUiState(
                isConnected = false,
                authError = "Сессия авторизации недействительна (401). Отсканируйте QR-код повторно.",
            )
        }
    }

    fun pairWithQr(rawQr: String) {
        if (_uiState.value.isVerifyingQr) return
        val parsed = ConnectionStore.parseQrUri(rawQr)
        if (parsed == null) {
            _uiState.update { it.copy(authError = "Неверный QR-код. Ожидается http(s)://адрес:порт?token=...") }
            return
        }
        viewModelScope.launch {
            _uiState.update { it.copy(isVerifyingQr = true, authError = null) }
            try {
                val status = api.checkSystemStatusWithConfig(parsed)
                connectionStore.save(parsed)
                _uiState.update {
                    it.copy(
                        isConnected = true,
                        isVerifyingQr = false,
                        authError = null,
                        systemStatus = status,
                    )
                }
                bootstrapConnectedSession()
            } catch (e: UnauthorizedException) {
                connectionStore.clear()
                _uiState.update {
                    it.copy(
                        isConnected = false,
                        isVerifyingQr = false,
                        authError = e.message ?: "Ошибка авторизации (401)",
                    )
                }
            } catch (e: Exception) {
                _uiState.update {
                    it.copy(
                        isVerifyingQr = false,
                        authError = "Не удалось подключиться к ${parsed.baseUrl}: ${e.message}",
                    )
                }
            }
        }
    }

    fun disconnectToQr() {
        streamJob?.cancel()
        eventsJob?.cancel()
        artProgressJob?.cancel()
        voiceManager.stopPlayback()
        connectionStore.clear()
        _uiState.value = MainUiState(isConnected = false)
    }

    fun clearSnackbar() {
        _uiState.update { it.copy(snackbarMessage = null) }
    }

    private fun bootstrapConnectedSession() {
        viewModelScope.launch {
            api.resolveAndVerifyActiveUrl()
            refreshSystemStatus()
            refreshVoiceStatus()
            refreshLlmModels()
            refreshArtModels()
            refreshSessions(autoSelectFirst = false)
            refreshCharacters()
            refreshGallery()
        }
    }

    fun updateConnectionSettings(mode: ConnectionMode, localUrl: String, vpnUrl: String) {
        connectionStore.updateModeAndUrls(mode, localUrl, vpnUrl)
        viewModelScope.launch {
            val resolved = api.resolveAndVerifyActiveUrl()
            if (resolved != null) {
                refreshSystemStatus()
                _uiState.value.activeSession?.id?.let { sid ->
                    runCatching { api.getSession(sid) }.getOrNull()?.let { detail ->
                        _uiState.update { it.copy(activeSession = detail, messages = detail.messages) }
                    }
                    subscribeToSessionEvents(sid)
                }
                _uiState.update { it.copy(snackbarMessage = "Подключено (${mode.label}): $resolved") }
            } else {
                _uiState.update { it.copy(snackbarMessage = "Сервер недоступен в режиме «${mode.label}»") }
            }
        }
    }

    private suspend fun tryFailoverAndSync(sessionId: String?): Boolean {
        if (connectionStore.config.value?.mode != ConnectionMode.AUTO) return false
        val newUrl = api.resolveAndVerifyActiveUrl() ?: return false
        runCatching { api.getSystemStatus() }.getOrNull()?.let { st ->
            _uiState.update { it.copy(systemStatus = st) }
        }
        if (!sessionId.isNullOrBlank()) {
            runCatching { api.getSession(sessionId) }.getOrNull()?.let { detail ->
                if (_uiState.value.activeSession?.id == sessionId) {
                    _uiState.update { it.copy(activeSession = detail, messages = detail.messages) }
                }
            }
        }
        _uiState.update { it.copy(snackbarMessage = "Сеть переключена на $newUrl") }
        return true
    }

    fun refreshSessions(autoSelectFirst: Boolean = false) {
        viewModelScope.launch {
            try {
                val list = api.listSessions()
                _uiState.update { it.copy(sessions = list) }
                if (autoSelectFirst && _uiState.value.activeSession == null) {
                    val firstId = list.firstOrNull()?.id
                    if (firstId != null) {
                        openSession(firstId)
                    } else {
                        createNewSession(mode = "assistant")
                    }
                }
            } catch (_: UnauthorizedException) {
            } catch (e: Exception) {
                _uiState.update { it.copy(snackbarMessage = "Ошибка загрузки сессий: ${e.message}") }
            }
        }
    }

    fun openSession(sessionId: String) {
        viewModelScope.launch {
            try {
                val detail = api.getSession(sessionId)
                stopArtProgressPolling()
                val bgUrl = if (detail.mode == "roleplay") detail.sceneBackgroundUrl else null
                _uiState.update {
                    it.copy(
                        activeSession = detail,
                        messages = detail.messages,
                        sceneBackgroundUrl = bgUrl,
                        artStatusBanner = null,
                        artProgress = null,
                        attachedDocuments = emptyList(),
                    )
                }
                refreshArtModels(detail.id)
                if (detail.mode != "roleplay") {
                    refreshLlmModels(detail.mode)
                }
                subscribeToSessionEvents(sessionId)
            } catch (_: UnauthorizedException) {
            } catch (e: Exception) {
                _uiState.update { it.copy(snackbarMessage = "Ошибка открытия сессии: ${e.message}") }
            }
        }
    }

    fun createNewSession(mode: String = "assistant", characterId: String? = null, title: String? = null) {
        viewModelScope.launch {
            try {
                val created = api.createSession(mode = mode, title = title, characterId = characterId)
                if (created.success && created.sessionId.isNotBlank()) {
                    refreshSessions(autoSelectFirst = false)
                    openSession(created.sessionId)
                }
            } catch (_: UnauthorizedException) {
            } catch (e: Exception) {
                _uiState.update { it.copy(snackbarMessage = "Ошибка создания сессии: ${e.message}") }
            }
        }
    }

    private fun subscribeToSessionEvents(sessionId: String) {
        eventsJob?.cancel()
        lastEventId = null
        eventsJob = viewModelScope.launch {
            while (true) {
                try {
                    api.subscribeSessionEvents(sessionId, lastEventId).collect { ev ->
                        if (!ev.id.isNullOrBlank()) {
                            lastEventId = ev.id
                        }
                        when (ev.event) {
                            "chat_completed" -> {
                                val refreshed = runCatching { api.getSession(sessionId) }.getOrNull()
                                if (refreshed != null && _uiState.value.activeSession?.id == sessionId) {
                                    _uiState.update {
                                        it.copy(activeSession = refreshed, messages = refreshed.messages)
                                    }
                                }
                            }
                            "art_completed" -> {
                                stopArtProgressPolling()
                                val payloadObj = runCatching {
                                    api.json.parseToJsonElement(ev.data).jsonObject
                                }.getOrNull()
                                val msgId = payloadObj?.get("message_id")?.jsonPrimitive?.content?.takeIf { it.isNotBlank() }
                                val imgUrl = payloadObj?.get("image_url")?.jsonPrimitive?.content?.takeIf { it.isNotBlank() }
                                if (msgId != null && imgUrl != null && _uiState.value.activeSession?.id == sessionId) {
                                    _uiState.update { state ->
                                        state.copy(
                                            messages = state.messages.map { m ->
                                                if (m.id == msgId) m.copy(imageUrl = imgUrl) else m
                                            }
                                        )
                                    }
                                } else {
                                    val refreshed = runCatching { api.getSession(sessionId) }.getOrNull()
                                    if (refreshed != null && _uiState.value.activeSession?.id == sessionId) {
                                        _uiState.update {
                                            it.copy(activeSession = refreshed, messages = refreshed.messages)
                                        }
                                    }
                                }
                                refreshGallery()
                            }
                            "scene_background_updated" -> {
                                stopArtProgressPolling()
                                val bgUrl = runCatching {
                                    api.json.parseToJsonElement(ev.data).jsonObject["image_url"]?.jsonPrimitive?.content
                                }.getOrNull()?.takeIf { it.isNotBlank() }
                                if (bgUrl != null && _uiState.value.activeSession?.id == sessionId) {
                                    _uiState.update { state ->
                                        val isRp = state.activeSession?.mode == "roleplay"
                                        state.copy(
                                            sceneBackgroundUrl = if (isRp) bgUrl else null,
                                            activeSession = state.activeSession?.copy(sceneBackgroundUrl = bgUrl),
                                        )
                                    }
                                }
                                refreshGallery()
                            }
                            "art_failed", "chat_failed" -> {
                                if (ev.event == "art_failed") {
                                    stopArtProgressPolling()
                                }
                                val err = runCatching {
                                    api.json.parseToJsonElement(ev.data).jsonObject["error"]?.jsonPrimitive?.content
                                }.getOrNull() ?: "Ошибка фоновой задачи"
                                _uiState.update { it.copy(snackbarMessage = err) }
                            }
                            "art_interrupted" -> {
                                stopArtProgressPolling()
                            }
                            "tts_ready" -> {
                                val audioUrl = runCatching {
                                    api.json.parseToJsonElement(ev.data).jsonObject["audio_url"]?.jsonPrimitive?.content
                                }.getOrNull()
                                val full = api.resolveMediaUrl(audioUrl)
                                if (!full.isNullOrBlank()) {
                                    voiceManager.playUrl(full)
                                }
                            }
                        }
                    }
                } catch (_: UnauthorizedException) {
                    break
                } catch (_: Exception) {
                    tryFailoverAndSync(sessionId)
                    delay(2000)
                }
            }
        }
    }

    private fun resolveDisplayName(context: Context, uri: Uri): String {
        context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (idx >= 0) {
                    val name = c.getString(idx)?.trim()
                    if (!name.isNullOrBlank()) return name
                }
            }
        }
        return uri.lastPathSegment?.substringAfterLast('/')?.takeIf { it.isNotBlank() } ?: "document.txt"
    }

    fun attachDocument(context: Context, uri: Uri) {
        val sid = _uiState.value.activeSession?.id
        viewModelScope.launch {
            _uiState.update { it.copy(isUploadingDocument = true) }
            try {
                val (filename, bytes) = withContext(Dispatchers.IO) {
                    val name = resolveDisplayName(context, uri)
                    val data = context.contentResolver.openInputStream(uri)?.use { it.readBytes() }
                        ?: throw IllegalStateException("Не удалось прочитать файл")
                    name to data
                }
                val uploaded = api.uploadDocument(filename = filename, bytes = bytes, sessionId = sid)
                _uiState.update {
                    it.copy(
                        attachedDocuments = it.attachedDocuments + uploaded,
                        isUploadingDocument = false,
                        snackbarMessage = "Прикреплён: ${uploaded.filename} (${uploaded.summary})",
                    )
                }
            } catch (e: UnauthorizedException) {
                _uiState.update { it.copy(isUploadingDocument = false) }
            } catch (e: Exception) {
                _uiState.update {
                    it.copy(
                        isUploadingDocument = false,
                        snackbarMessage = e.message ?: "Ошибка прикрепления документа",
                    )
                }
            }
        }
    }

    fun removeAttachedDocument(documentId: String) {
        _uiState.update { state ->
            state.copy(attachedDocuments = state.attachedDocuments.filterNot { it.documentId == documentId })
        }
    }

    fun sendMessage(text: String) {
        val sess = _uiState.value.activeSession ?: return
        val clean = text.trim()
        val attachedDocs = _uiState.value.attachedDocuments
        if ((clean.isEmpty() && attachedDocs.isEmpty()) || _uiState.value.isStreaming) return

        val reqId = UUID.randomUUID().toString()
        val displayUserText = buildString {
            if (clean.isNotEmpty()) append(clean)
            if (attachedDocs.isNotEmpty()) {
                if (isNotEmpty()) append("\n\n")
                append(attachedDocs.joinToString("\n") { "📎 ${it.filename} (${it.summary})" })
            }
        }
        val userMsg = ChatMessageDto(id = UUID.randomUUID().toString(), role = "user", content = displayUserText)
        val placeholderId = UUID.randomUUID().toString()
        val assistantPlaceholder = ChatMessageDto(
            id = placeholderId,
            role = "assistant",
            content = "",
            thought = "",
            requestId = reqId,
        )

        _uiState.update {
            it.copy(
                messages = it.messages + userMsg + assistantPlaceholder,
                isStreaming = true,
                isThinking = false,
                activeRequestId = reqId,
                attachedDocuments = emptyList(),
            )
        }

        val req = SendMessageRequest(
            sessionId = sess.id,
            text = clean,
            mode = sess.mode,
            clientSource = "mobile",
            requestId = reqId,
            voiceMode = false,
            documentIds = attachedDocs.map { it.documentId }.takeIf { it.isNotEmpty() },
        )
        collectChatStream(sess.id, placeholderId, api.streamChat(req))
    }

    fun regenerateLast() {
        val sess = _uiState.value.activeSession ?: return
        if (_uiState.value.isStreaming) return
        val reqId = UUID.randomUUID().toString()
        val trimmed = if (_uiState.value.messages.lastOrNull()?.role == "assistant") {
            _uiState.value.messages.dropLast(1)
        } else {
            _uiState.value.messages
        }
        val placeholderId = UUID.randomUUID().toString()
        _uiState.update {
            it.copy(
                messages = trimmed + ChatMessageDto(id = placeholderId, role = "assistant", content = "", requestId = reqId),
                isStreaming = true,
                isThinking = false,
                activeRequestId = reqId,
            )
        }
        val req = RegenerateRequest(
            sessionId = sess.id,
            mode = sess.mode,
            clientSource = "mobile",
            requestId = reqId,
            voiceMode = false,
        )
        collectChatStream(sess.id, placeholderId, api.regenerateChat(req))
    }

    private fun collectChatStream(
        sessionId: String,
        placeholderId: String,
        flow: kotlinx.coroutines.flow.Flow<SseChatEvent>,
    ) {
        streamJob?.cancel()
        streamJob = viewModelScope.launch {
            try {
                flow.collect { ev ->
                    when (ev) {
                        is SseChatEvent.Thought -> {
                            _uiState.update { state ->
                                state.copy(
                                    isThinking = true,
                                    messages = state.messages.map { m ->
                                        if (m.id == placeholderId) {
                                            m.copy(thought = (m.thought.orEmpty()) + ev.chunk)
                                        } else m
                                    },
                                )
                            }
                        }
                        SseChatEvent.ThoughtEnd -> {
                            _uiState.update { it.copy(isThinking = false) }
                        }
                        is SseChatEvent.Token -> {
                            _uiState.update { state ->
                                state.copy(
                                    messages = state.messages.map { m ->
                                        if (m.id == placeholderId) {
                                            m.copy(content = m.content + ev.chunk)
                                        } else m
                                    },
                                )
                            }
                        }
                        is SseChatEvent.Done -> {
                            _uiState.update { state ->
                                state.copy(
                                    isStreaming = false,
                                    isThinking = false,
                                    activeRequestId = null,
                                    messages = state.messages.map { m ->
                                        if (m.id == placeholderId && ev.text.isNotEmpty()) {
                                            m.copy(content = ev.text)
                                        } else m
                                    },
                                )
                            }
                            refreshSessions(autoSelectFirst = false)
                        }
                        is SseChatEvent.RpgParsed -> {
                            val parsed = runCatching {
                                api.json.decodeFromString<RpgParsedPayload>(ev.rawJson)
                            }.getOrNull()
                            if (parsed != null) {
                                _uiState.update { state ->
                                    state.copy(
                                        messages = state.messages.map { m ->
                                            if (m.id == placeholderId) {
                                                m.copy(
                                                    cleanContent = parsed.cleanContent,
                                                    choices = parsed.choices,
                                                    stats = parsed.stats,
                                                    meters = parsed.meters,
                                                    inlineBlocks = parsed.inlineBlocks,
                                                )
                                            } else m
                                        }
                                    )
                                }
                            }
                        }
                        is SseChatEvent.ArtStarted -> {
                            startArtProgressPolling("Генерация иллюстрации в SD Forge...")
                        }
                        is SseChatEvent.ArtError -> {
                            stopArtProgressPolling()
                            val msg = runCatching {
                                api.json.parseToJsonElement(ev.rawJson).jsonObject["error"]?.jsonPrimitive?.content
                            }.getOrNull() ?: "SD Forge недоступен"
                            _uiState.update { it.copy(snackbarMessage = msg) }
                        }
                        is SseChatEvent.TtsReady -> {
                            val audioUrl = runCatching {
                                api.json.parseToJsonElement(ev.rawJson).jsonObject["audio_url"]?.jsonPrimitive?.content
                            }.getOrNull()
                            api.resolveMediaUrl(audioUrl)?.let { voiceManager.playUrl(it) }
                        }
                        is SseChatEvent.Error -> {
                            _uiState.update {
                                it.copy(
                                    isStreaming = false,
                                    isThinking = false,
                                    activeRequestId = null,
                                    snackbarMessage = ev.message,
                                )
                            }
                        }
                        is SseChatEvent.Status -> Unit
                    }
                }
            } catch (_: UnauthorizedException) {
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                val recovered = tryFailoverAndSync(sessionId)
                _uiState.update {
                    it.copy(
                        isStreaming = false,
                        isThinking = false,
                        activeRequestId = null,
                        snackbarMessage = if (recovered) {
                            "Соединение восстановлено; состояние сессии синхронизировано"
                        } else {
                            "Связь прервана: задача завершится на сервере (${e.message})"
                        },
                    )
                }
                if (recovered) {
                    subscribeToSessionEvents(sessionId)
                }
            }
        }
    }

    fun abortChat() {
        val sid = _uiState.value.activeSession?.id
        val rid = _uiState.value.activeRequestId
        viewModelScope.launch {
            try {
                api.abortChat(sid, rid)
            } catch (_: Exception) {
            } finally {
                streamJob?.cancel()
                _uiState.update {
                    it.copy(isStreaming = false, isThinking = false, activeRequestId = null)
                }
            }
        }
    }

    fun deleteLastMessage() {
        val sid = _uiState.value.activeSession?.id ?: return
        viewModelScope.launch {
            try {
                api.deleteLastMessage(sid)
                openSession(sid)
            } catch (e: Exception) {
                _uiState.update { it.copy(snackbarMessage = "Не удалось удалить: ${e.message}") }
            }
        }
    }

    private fun startArtProgressPolling(initialBanner: String) {
        _uiState.update { it.copy(artStatusBanner = initialBanner) }
        artProgressJob?.cancel()
        artProgressJob = viewModelScope.launch {
            while (_uiState.value.artStatusBanner != null) {
                val snap = runCatching { api.getArtProgress() }.getOrNull()
                if (snap != null) {
                    _uiState.update { state ->
                        if (state.artStatusBanner == null) state
                        else state.copy(
                            artProgress = snap,
                            artStatusBanner = snap.stageName?.takeIf { it.isNotBlank() } ?: state.artStatusBanner,
                        )
                    }
                }
                delay(700)
            }
        }
    }

    private fun stopArtProgressPolling() {
        artProgressJob?.cancel()
        artProgressJob = null
        _uiState.update { it.copy(artStatusBanner = null, artProgress = null) }
    }

    fun generateSceneArtForMessage(message: ChatMessageDto) {
        val sess = _uiState.value.activeSession ?: return
        viewModelScope.launch {
            startArtProgressPolling("Постановка арта сцены в очередь...")
            try {
                val resp = api.generateArt(
                    GenerateArtRequest(
                        sessionId = sess.id,
                        text = message.content,
                        asyncMode = true,
                        requestId = UUID.randomUUID().toString(),
                        messageId = message.id.takeIf { it.isNotBlank() },
                    )
                )
                if (!resp.success) {
                    stopArtProgressPolling()
                    _uiState.update {
                        it.copy(snackbarMessage = resp.error ?: "Ошибка запуска арта")
                    }
                } else {
                    _uiState.update { it.copy(artStatusBanner = "Рендер сцены в SD Forge...") }
                }
            } catch (e: Exception) {
                stopArtProgressPolling()
                _uiState.update { it.copy(snackbarMessage = "Ошибка арта: ${e.message}") }
            }
        }
    }

    fun generateSceneBackground() {
        val sess = _uiState.value.activeSession ?: return
        viewModelScope.launch {
            startArtProgressPolling("Генерация фона сцены...")
            try {
                val resp = api.generateSceneBackground(sess.id)
                stopArtProgressPolling()
                if (resp.success && !resp.imageUrl.isNullOrBlank()) {
                    _uiState.update { state ->
                        state.copy(
                            sceneBackgroundUrl = resp.imageUrl,
                            activeSession = state.activeSession?.copy(sceneBackgroundUrl = resp.imageUrl),
                            snackbarMessage = "Фон сцены обновлён",
                        )
                    }
                    refreshGallery()
                } else {
                    _uiState.update {
                        it.copy(snackbarMessage = resp.error ?: "Ошибка генерации фона")
                    }
                }
            } catch (e: Exception) {
                stopArtProgressPolling()
                _uiState.update { it.copy(snackbarMessage = "Ошибка фона: ${e.message}") }
            }
        }
    }

    fun refreshVoiceStatus() {
        viewModelScope.launch {
            try {
                val status = api.getVoiceStatus()
                _uiState.update {
                    it.copy(
                        asrReady = status.asr.ready,
                        asrStatusText = status.asr.status.takeIf { s -> s.isNotBlank() },
                    )
                }
            } catch (_: Exception) {
            }
        }
    }

    fun refreshArtModels(sessionId: String? = null) {
        val sid = sessionId ?: _uiState.value.activeSession?.id
        viewModelScope.launch {
            try {
                val res = api.getArtModels(sid)
                _uiState.update {
                    it.copy(
                        artModels = res.models,
                        activeArtModelId = res.activeModelId.ifBlank { "auto" },
                    )
                }
            } catch (_: Exception) {
            }
        }
    }

    fun selectArtModel(modelId: String) {
        val sid = _uiState.value.activeSession?.id
        viewModelScope.launch {
            _uiState.update { it.copy(isSwitchingArtModel = true) }
            try {
                val res = api.setActiveArtModel(modelId = modelId, sessionId = sid)
                val activeId = res.activeModelId.ifBlank { modelId }
                val selectedName = _uiState.value.artModels.firstOrNull { it.id == activeId }?.name ?: activeId
                _uiState.update { state ->
                    state.copy(
                        activeArtModelId = activeId,
                        artModels = state.artModels.map { it.copy(isActive = it.id == activeId) },
                        isSwitchingArtModel = false,
                        snackbarMessage = "Арт-модель: $selectedName",
                    )
                }
            } catch (e: Exception) {
                _uiState.update {
                    it.copy(
                        isSwitchingArtModel = false,
                        snackbarMessage = e.message ?: "Не удалось выбрать арт-модель",
                    )
                }
            }
        }
    }

    fun refreshLlmModels(mode: String? = null) {
        val targetMode = mode ?: _uiState.value.activeSession?.mode ?: "assistant"
        viewModelScope.launch {
            try {
                val res = api.getLlmModels(targetMode)
                _uiState.update {
                    it.copy(
                        llmModels = res.models,
                        activeLlmModel = res.activeModel,
                        loadedLlmModel = res.loadedModel,
                    )
                }
            } catch (_: Exception) {
            }
        }
    }

    fun selectLlmModel(modelId: String, loadNow: Boolean = true) {
        val targetMode = _uiState.value.activeSession?.mode ?: "assistant"
        viewModelScope.launch {
            _uiState.update { it.copy(isSwitchingLlmModel = true) }
            try {
                val res = api.setLlmModel(modelId = modelId, mode = targetMode, loadNow = loadNow)
                _uiState.update {
                    it.copy(
                        activeLlmModel = res.activeModel,
                        isSwitchingLlmModel = false,
                        snackbarMessage = res.message.ifBlank { "Модель переключена: ${res.activeModel}" },
                    )
                }
                refreshLlmModels(targetMode)
            } catch (e: Exception) {
                _uiState.update {
                    it.copy(
                        isSwitchingLlmModel = false,
                        snackbarMessage = e.message ?: "Не удалось переключить модель",
                    )
                }
            }
        }
    }

    fun toggleVoiceRecording(onTranscribed: (String) -> Unit) {
        if (!_uiState.value.isRecording) {
            if (!_uiState.value.asrReady) {
                _uiState.update {
                    it.copy(
                        snackbarMessage = it.asrStatusText ?: "Голосовой ввод недоступен на сервере",
                    )
                }
                return
            }
            val started = voiceManager.startRecording()
            if (started) {
                _uiState.update { it.copy(isRecording = true) }
            } else {
                _uiState.update { it.copy(snackbarMessage = "Не удалось открыть микрофон") }
            }
        } else {
            _uiState.update { it.copy(isRecording = false) }
            viewModelScope.launch {
                try {
                    val wav = voiceManager.stopRecordingWav()
                    val res = api.transcribeVoice(wav)
                    if (res.text.isNotBlank()) {
                        onTranscribed(res.text)
                    }
                } catch (e: ApiHttpException) {
                    if (e.statusCode == 503) {
                        _uiState.update {
                            it.copy(
                                asrReady = false,
                                asrStatusText = e.message,
                                snackbarMessage = e.message ?: "Распознавание речи недоступно (503)",
                            )
                        }
                    } else {
                        _uiState.update {
                            it.copy(snackbarMessage = e.message ?: "Ошибка распознавания речи")
                        }
                    }
                } catch (e: Exception) {
                    _uiState.update { it.copy(snackbarMessage = "Ошибка распознавания речи: ${e.message}") }
                }
            }
        }
    }

    fun refreshCharacters() {
        viewModelScope.launch {
            try {
                val list = api.listCharacters()
                _uiState.update { it.copy(characters = list) }
            } catch (_: Exception) {
            }
        }
    }

    fun refreshGallery() {
        viewModelScope.launch {
            try {
                val res = api.getArtGallery()
                _uiState.update { it.copy(galleryItems = res.items) }
            } catch (_: Exception) {
            }
        }
    }

    fun refreshSystemStatus() {
        viewModelScope.launch {
            try {
                val status = api.getSystemStatus()
                _uiState.update { it.copy(systemStatus = status) }
            } catch (_: Exception) {
            }
        }
    }

    fun unloadVram() {
        viewModelScope.launch {
            try {
                val res = api.unloadVram()
                _uiState.update { it.copy(snackbarMessage = res.message.ifBlank { "VRAM очищена" }) }
                refreshSystemStatus()
            } catch (e: Exception) {
                _uiState.update { it.copy(snackbarMessage = "Ошибка выгрузки VRAM: ${e.message}") }
            }
        }
    }

    fun downloadImage(url: String) {
        viewModelScope.launch {
            try {
                val name = ImageActions.downloadToGallery(getApplication(), api.httpClient, url)
                _uiState.update { it.copy(snackbarMessage = "Сохранено в Галерею: $name") }
            } catch (e: Exception) {
                _uiState.update { it.copy(snackbarMessage = "Ошибка сохранения: ${e.message}") }
            }
        }
    }

    fun shareImage(context: android.content.Context, url: String) {
        viewModelScope.launch {
            try {
                ImageActions.shareImage(context, api.httpClient, url)
            } catch (e: Exception) {
                _uiState.update { it.copy(snackbarMessage = "Не удалось поделиться: ${e.message}") }
            }
        }
    }

    override fun onCleared() {
        super.onCleared()
        voiceManager.release()
    }
}
