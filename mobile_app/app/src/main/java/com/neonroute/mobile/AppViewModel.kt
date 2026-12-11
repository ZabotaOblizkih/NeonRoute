package com.neonroute.mobile

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.neonroute.mobile.data.ArtGalleryItemDto
import com.neonroute.mobile.data.CharacterSummaryDto
import com.neonroute.mobile.data.ChatMessageDto
import com.neonroute.mobile.data.ConnectionConfig
import com.neonroute.mobile.data.ConnectionStore
import com.neonroute.mobile.data.GenerateArtRequest
import com.neonroute.mobile.data.NeonRouteApi
import com.neonroute.mobile.data.RegenerateRequest
import com.neonroute.mobile.data.SendMessageRequest
import com.neonroute.mobile.data.SessionDetailResponse
import com.neonroute.mobile.data.SessionSummaryDto
import com.neonroute.mobile.data.SseChatEvent
import com.neonroute.mobile.data.SystemStatusResponse
import com.neonroute.mobile.data.UnauthorizedException
import com.neonroute.mobile.data.VoiceAudioManager
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.util.UUID

data class MainUiState(
    val isConnected: Boolean = false,
    val authError: String? = null,
    val isVerifyingQr: Boolean = false,
    val sessions: List<SessionSummaryDto> = emptyList(),
    val activeSession: SessionDetailResponse? = null,
    val messages: List<ChatMessageDto> = emptyList(),
    val isStreaming: Boolean = false,
    val isThinking: Boolean = false,
    val activeRequestId: String? = null,
    val artStatusBanner: String? = null,
    val isRecording: Boolean = false,
    val characters: List<CharacterSummaryDto> = emptyList(),
    val galleryItems: List<ArtGalleryItemDto> = emptyList(),
    val systemStatus: SystemStatusResponse? = null,
    val snackbarMessage: String? = null,
)

class AppViewModel(application: Application) : AndroidViewModel(application) {
    val connectionStore = ConnectionStore(application)
    val voiceManager = VoiceAudioManager(application)

    private val _uiState = MutableStateFlow(
        MainUiState(isConnected = connectionStore.config.value != null)
    )
    val uiState: StateFlow<MainUiState> = _uiState.asStateFlow()

    val api: NeonRouteApi = NeonRouteApi(
        connectionStore = connectionStore,
        onUnauthorized = { handleUnauthorized() },
    )

    val imageLoader = api.createImageLoader(application)

    private var streamJob: Job? = null
    private var eventsJob: Job? = null
    private var lastEventId: String? = null

    init {
        if (connectionStore.config.value != null) {
            bootstrapConnectedSession()
        }
    }

    private fun handleUnauthorized() {
        streamJob?.cancel()
        eventsJob?.cancel()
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
        voiceManager.stopPlayback()
        connectionStore.clear()
        _uiState.value = MainUiState(isConnected = false)
    }

    fun clearSnackbar() {
        _uiState.update { it.copy(snackbarMessage = null) }
    }

    private fun bootstrapConnectedSession() {
        viewModelScope.launch {
            refreshSystemStatus()
            refreshSessions(autoSelectFirst = true)
            refreshCharacters()
            refreshGallery()
        }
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
                _uiState.update {
                    it.copy(
                        activeSession = detail,
                        messages = detail.messages,
                        artStatusBanner = null,
                    )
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
                            "chat_completed", "art_completed" -> {
                                if (ev.event == "art_completed") {
                                    _uiState.update { it.copy(artStatusBanner = null) }
                                }
                                val refreshed = runCatching { api.getSession(sessionId) }.getOrNull()
                                if (refreshed != null && _uiState.value.activeSession?.id == sessionId) {
                                    _uiState.update {
                                        it.copy(activeSession = refreshed, messages = refreshed.messages)
                                    }
                                }
                                if (ev.event == "art_completed") {
                                    refreshGallery()
                                }
                            }
                            "art_failed", "chat_failed" -> {
                                val err = runCatching {
                                    api.json.parseToJsonElement(ev.data).jsonObject["error"]?.jsonPrimitive?.content
                                }.getOrNull() ?: "Ошибка фоновой задачи"
                                _uiState.update {
                                    it.copy(artStatusBanner = null, snackbarMessage = err)
                                }
                            }
                            "art_interrupted" -> {
                                _uiState.update { it.copy(artStatusBanner = null) }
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
                    delay(2000)
                }
            }
        }
    }

    fun sendMessage(text: String) {
        val sess = _uiState.value.activeSession ?: return
        val clean = text.trim()
        if (clean.isEmpty() || _uiState.value.isStreaming) return

        val reqId = UUID.randomUUID().toString()
        val userMsg = ChatMessageDto(id = UUID.randomUUID().toString(), role = "user", content = clean)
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
            )
        }

        val req = SendMessageRequest(
            sessionId = sess.id,
            text = clean,
            mode = sess.mode,
            clientSource = "mobile",
            requestId = reqId,
            voiceMode = false,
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
                        is SseChatEvent.ArtStarted -> {
                            _uiState.update { it.copy(artStatusBanner = "Генерация иллюстрации в SD Forge...") }
                        }
                        is SseChatEvent.ArtError -> {
                            val msg = runCatching {
                                api.json.parseToJsonElement(ev.rawJson).jsonObject["error"]?.jsonPrimitive?.content
                            }.getOrNull() ?: "SD Forge недоступен"
                            _uiState.update { it.copy(artStatusBanner = null, snackbarMessage = msg) }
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
            } catch (e: Exception) {
                _uiState.update {
                    it.copy(
                        isStreaming = false,
                        isThinking = false,
                        activeRequestId = null,
                        snackbarMessage = "Связь прервана: задача завершится на сервере (${e.message})",
                    )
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

    fun generateSceneArtForMessage(message: ChatMessageDto) {
        val sess = _uiState.value.activeSession ?: return
        viewModelScope.launch {
            _uiState.update { it.copy(artStatusBanner = "Постановка арта сцены в очередь...") }
            try {
                val resp = api.generateArt(
                    GenerateArtRequest(
                        sessionId = sess.id,
                        text = message.content,
                        asyncMode = true,
                        requestId = UUID.randomUUID().toString(),
                    )
                )
                if (!resp.success) {
                    _uiState.update {
                        it.copy(artStatusBanner = null, snackbarMessage = resp.error ?: "Ошибка запуска арта")
                    }
                } else {
                    _uiState.update { it.copy(artStatusBanner = "Рендер сцены в SD Forge...") }
                }
            } catch (e: Exception) {
                _uiState.update { it.copy(artStatusBanner = null, snackbarMessage = "Ошибка арта: ${e.message}") }
            }
        }
    }

    fun generateSceneBackground() {
        val sess = _uiState.value.activeSession ?: return
        viewModelScope.launch {
            _uiState.update { it.copy(artStatusBanner = "Генерация фона сцены...") }
            try {
                val resp = api.generateSceneBackground(sess.id)
                _uiState.update {
                    it.copy(
                        artStatusBanner = null,
                        snackbarMessage = if (resp.success) "Фон сцены обновлён" else (resp.error ?: "Ошибка фона"),
                    )
                }
                if (resp.success) refreshGallery()
            } catch (e: Exception) {
                _uiState.update { it.copy(artStatusBanner = null, snackbarMessage = "Ошибка фона: ${e.message}") }
            }
        }
    }

    fun toggleVoiceRecording(onTranscribed: (String) -> Unit) {
        if (!_uiState.value.isRecording) {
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

    override fun onCleared() {
        super.onCleared()
        voiceManager.release()
    }
}
