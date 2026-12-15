package com.neonroute.mobile

import android.app.Application
import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import android.util.Base64
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.neonroute.mobile.data.ApiHttpException
import com.neonroute.mobile.data.ArtGalleryItemDto
import com.neonroute.mobile.data.ArtModelItemDto
import com.neonroute.mobile.data.ArtProgressResponse
import com.neonroute.mobile.data.AssistantUserSyncItemDto
import com.neonroute.mobile.data.CachedAssistantUser
import com.neonroute.mobile.data.CachedCharacterEntry
import com.neonroute.mobile.data.CachedUserPersona
import com.neonroute.mobile.data.CharacterCardParser
import com.neonroute.mobile.data.CharacterImportException
import com.neonroute.mobile.data.CharacterSummaryDto
import com.neonroute.mobile.data.CharacterSyncItemDto
import com.neonroute.mobile.data.CharacterSyncRequestDto
import com.neonroute.mobile.data.ChatMessageDto
import com.neonroute.mobile.data.CloudConfigHelpers
import com.neonroute.mobile.data.CloudDirectClient
import com.neonroute.mobile.data.CloudSettingsConfig
import com.neonroute.mobile.data.ConnectionConfig
import com.neonroute.mobile.data.ConnectionMode
import com.neonroute.mobile.data.ConnectionStore
import com.neonroute.mobile.data.DocumentUploadResponse
import com.neonroute.mobile.data.GenerateArtRequest
import com.neonroute.mobile.data.ImageActions
import com.neonroute.mobile.data.LocalSessionCache
import com.neonroute.mobile.data.NeonRouteApi
import com.neonroute.mobile.data.ProfileSyncRequestDto
import com.neonroute.mobile.data.RegenerateRequest
import com.neonroute.mobile.data.RoutingMode
import com.neonroute.mobile.data.RpProfileSyncSettingsDto
import com.neonroute.mobile.data.RpgParsedPayload
import com.neonroute.mobile.data.SendMessageRequest
import com.neonroute.mobile.data.SessionCastResponseDto
import com.neonroute.mobile.data.SessionDetailResponse
import com.neonroute.mobile.data.SessionSummaryDto
import com.neonroute.mobile.data.SseChatEvent
import com.neonroute.mobile.data.SyncConflictItemDto
import com.neonroute.mobile.data.SyncSessionMessageDto
import com.neonroute.mobile.data.SyncSessionRequest
import com.neonroute.mobile.data.SystemStatusResponse
import com.neonroute.mobile.data.UnauthorizedException
import com.neonroute.mobile.data.UserKnowledgeSummaryDto
import com.neonroute.mobile.data.UserPersonaSyncItemDto
import com.neonroute.mobile.data.VoiceAudioManager
import com.neonroute.mobile.ui.components.syncConflictKey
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
import java.io.File
import java.io.IOException
import java.time.Instant
import java.util.UUID

data class MainUiState(
    val isConnected: Boolean = false,
    val connectionConfig: ConnectionConfig? = null,
    val cloudSettings: CloudSettingsConfig = CloudSettingsConfig(),
    val isPcOnline: Boolean = false,
    val isSyncingCloud: Boolean = false,
    val syncStatusText: String = "Ожидание подключения",
    val pendingSyncCount: Int = 0,
    val isFetchingCloudModels: Boolean = false,
    val selectedAspectRatio: String = "auto",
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
    val activeChatMode: String = "assistant",
    val assistantUser: CachedAssistantUser = CachedAssistantUser(),
    val rpPersonas: List<CachedUserPersona> = listOf(CachedUserPersona()),
    val activePersonaId: String = "persona_default",
    val userKnowledge: UserKnowledgeSummaryDto = UserKnowledgeSummaryDto(),
    val activeSessionCast: SessionCastResponseDto? = null,
    val pendingSyncConflicts: List<SyncConflictItemDto> = emptyList(),
    val isResolvingConflicts: Boolean = false,
    val galleryItems: List<ArtGalleryItemDto> = emptyList(),
    val systemStatus: SystemStatusResponse? = null,
    val attachedDocuments: List<DocumentUploadResponse> = emptyList(),
    val isUploadingDocument: Boolean = false,
    val snackbarMessage: String? = null,
)

class AppViewModel(application: Application) : AndroidViewModel(application) {
    val connectionStore: ConnectionStore =
        (application as? NeonRouteApplication)?.connectionStore ?: ConnectionStore(application)
    val sessionCache = LocalSessionCache(application)
    val voiceManager = VoiceAudioManager(application)
    val cloudClient = CloudDirectClient()

    private val initialCloud = connectionStore.cloudSettings.value
    private val initialConfig = connectionStore.config.value
    private val initialCachedSnapshot = sessionCache.getSnapshot()

    private val _uiState = MutableStateFlow(
        MainUiState(
            isConnected = initialConfig != null || initialCloud.autonomousEntered,
            connectionConfig = initialConfig,
            cloudSettings = initialCloud,
            selectedAspectRatio = initialCloud.cloudImageAspectRatio.ifBlank { "auto" },
            sessions = initialCachedSnapshot.sessions,
            characters = initialCachedSnapshot.characters.filterNot { it.deleted }.map { it.toSummaryDto() },
            activeChatMode = sessionCache.getActiveChatMode(),
            assistantUser = initialCachedSnapshot.assistantUser,
            rpPersonas = initialCachedSnapshot.rpPersonas.filterNot { it.deleted },
            activePersonaId = initialCachedSnapshot.activePersonaId,
            userKnowledge = initialCachedSnapshot.userKnowledge,
            pendingSyncCount = computePendingSyncCount(),
            syncStatusText = when {
                initialCloud.routingMode == RoutingMode.DIRECT_CLOUD -> "Автономный облачный режим"
                initialConfig != null -> "Проверка связи с ПК..."
                initialCloud.autonomousEntered -> "Автономный облачный режим"
                else -> "Не подключено"
            },
        )
    )
    val uiState: StateFlow<MainUiState> = _uiState.asStateFlow()

    val api: NeonRouteApi = NeonRouteApi(
        connectionStore = connectionStore,
        onUnauthorized = { handlePcUnauthorized() },
    )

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
        viewModelScope.launch {
            connectionStore.cloudSettings.collect { cloud ->
                _uiState.update { state ->
                    state.copy(
                        cloudSettings = cloud,
                        selectedAspectRatio = state.selectedAspectRatio.ifBlank { cloud.cloudImageAspectRatio },
                    )
                }
            }
        }
        if (_uiState.value.isConnected) {
            bootstrapSessionRuntime()
        }
    }

    private fun handlePcUnauthorized() {
        eventsJob?.cancel()
        artProgressJob?.cancel()
        connectionStore.clearPcConnectionOnly()
        val cloud = connectionStore.cloudSettings.value
        val canStayOffline = cloud.autonomousEntered ||
            cloud.hasConfiguredCloudLlm ||
            cloud.routingMode == RoutingMode.DIRECT_CLOUD
        _uiState.update { state ->
            if (canStayOffline) {
                state.copy(
                    isPcOnline = false,
                    syncStatusText = "Токен ПК отклонён (401) • Работаем автономно",
                    snackbarMessage = "Сессия ПК недействительна (401). Локальный кэш и облачные ключи сохранены.",
                )
            } else {
                streamJob?.cancel()
                state.copy(
                    isConnected = false,
                    isPcOnline = false,
                    authError = "Сессия авторизации недействительна (401). Отсканируйте QR-код повторно или войдите через Cloud API.",
                )
            }
        }
    }

    private fun shouldUsePcServer(): Boolean {
        val state = _uiState.value
        if (state.cloudSettings.routingMode == RoutingMode.DIRECT_CLOUD) return false
        if (state.connectionConfig == null) return false
        return state.isPcOnline
    }

    private fun canUseDirectCloudFallback(): Boolean {
        val routing = _uiState.value.cloudSettings.routingMode
        return routing != RoutingMode.SERVER_ONLY
    }

    fun setSyncCloudFromServer(enabled: Boolean) {
        connectionStore.setSyncCloudFromServer(enabled)
    }

    fun enterAutonomousCloudMode() {
        connectionStore.enterAutonomousCloudMode()
        val snap = sessionCache.getSnapshot()
        _uiState.update {
            it.copy(
                isConnected = true,
                isPcOnline = false,
                authError = null,
                sessions = snap.sessions,
                pendingSyncCount = sessionCache.getPendingSyncEntries().size,
                syncStatusText = "Автономный облачный режим (без ПК)",
            )
        }
    }

    fun setRoutingMode(mode: RoutingMode) {
        val next = connectionStore.cloudSettings.value.copy(routingMode = mode)
        connectionStore.saveCloudSettings(next)
        viewModelScope.launch {
            if (mode == RoutingMode.DIRECT_CLOUD) {
                eventsJob?.cancel()
                _uiState.update {
                    it.copy(
                        isPcOnline = false,
                        syncStatusText = "Только Облако (ПК отключён)",
                    )
                }
            } else {
                bootstrapSessionRuntime()
            }
        }
    }

    fun saveCloudSettings(next: CloudSettingsConfig) {
        connectionStore.saveCloudSettings(next)
        _uiState.update {
            it.copy(
                selectedAspectRatio = next.cloudImageAspectRatio.ifBlank { it.selectedAspectRatio },
                snackbarMessage = "Настройки облачных моделей сохранены",
            )
        }
    }

    fun selectAspectRatio(ar: String) {
        val clean = ar.trim().lowercase().ifBlank { "auto" }
        _uiState.update { it.copy(selectedAspectRatio = clean) }
        val cur = connectionStore.cloudSettings.value
        if (cur.cloudImageAspectRatio != clean) {
            connectionStore.saveCloudSettings(cur.copy(cloudImageAspectRatio = clean))
        }
    }

    fun fetchCloudLlmModels() {
        val cloud = connectionStore.cloudSettings.value
        viewModelScope.launch {
            _uiState.update { it.copy(isFetchingCloudModels = true) }
            try {
                val models = cloudClient.fetchModels(
                    preset = cloud.cloudLlmPreset,
                    baseUrl = cloud.cloudLlmBaseUrl,
                    apiKey = cloud.activeLlmApiKey,
                )
                val nextModelId = cloud.cloudLlmModelId.ifBlank { models.firstOrNull().orEmpty() }
                connectionStore.saveCloudSettings(
                    cloud.copy(
                        cloudLlmModelId = nextModelId,
                        cloudLlmCachedModels = models,
                    )
                )
                _uiState.update {
                    it.copy(
                        isFetchingCloudModels = false,
                        snackbarMessage = "Загружено облачных моделей: ${models.size}",
                    )
                }
            } catch (e: Exception) {
                _uiState.update {
                    it.copy(
                        isFetchingCloudModels = false,
                        snackbarMessage = e.message ?: "Ошибка загрузки списка моделей",
                    )
                }
            }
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
                        isPcOnline = true,
                        isVerifyingQr = false,
                        authError = null,
                        systemStatus = status,
                        syncStatusText = "Подключено к ПК: ${extractHostLabel(parsed.baseUrl)}",
                    )
                }
                bootstrapSessionRuntime()
            } catch (e: UnauthorizedException) {
                connectionStore.clearPcConnectionOnly()
                _uiState.update {
                    it.copy(
                        isConnected = false,
                        isPcOnline = false,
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
        _uiState.update {
            it.copy(
                isConnected = false,
                isPcOnline = false,
                authError = null,
            )
        }
    }

    fun clearSnackbar() {
        _uiState.update { it.copy(snackbarMessage = null) }
    }

    private fun bootstrapSessionRuntime() {
        viewModelScope.launch {
            val cached = sessionCache.getSnapshot()
            _uiState.update {
                it.copy(
                    sessions = if (it.sessions.isEmpty()) cached.sessions else it.sessions,
                    pendingSyncCount = sessionCache.getPendingSyncEntries().size,
                )
            }

            val cloud = connectionStore.cloudSettings.value
            if (cloud.routingMode == RoutingMode.DIRECT_CLOUD || connectionStore.config.value == null) {
                _uiState.update {
                    it.copy(
                        isPcOnline = false,
                        syncStatusText = if (cloud.routingMode == RoutingMode.DIRECT_CLOUD) {
                            "Только Облако • Ожидают синка: ${sessionCache.getPendingSyncEntries().size}"
                        } else {
                            "Автономный облачный режим"
                        },
                    )
                }
                return@launch
            }

            val resolvedUrl = api.resolveAndVerifyActiveUrl()
            if (resolvedUrl == null) {
                _uiState.update {
                    it.copy(
                        isPcOnline = false,
                        syncStatusText = if (cloud.routingMode == RoutingMode.AUTO_HYBRID) {
                            "ПК недоступен • Автономный облачный режим"
                        } else {
                            "ПК недоступен (режим «Только ПК»)"
                        },
                    )
                }
                return@launch
            }

            _uiState.update {
                it.copy(
                    isPcOnline = true,
                    syncStatusText = "Подключено к ПК: ${extractHostLabel(resolvedUrl)}",
                )
            }

            syncPendingSessionsAndCloudInternal(resolvedUrl)
            refreshSystemStatus()
            refreshVoiceStatus()
            refreshLlmModels()
            refreshArtModels()
            refreshSessions(autoSelectFirst = false)
            refreshCharacters()
            refreshGallery()
        }
    }

    fun syncNow() {
        viewModelScope.launch {
            val cfg = connectionStore.config.value
            if (cfg == null) {
                _uiState.update { it.copy(snackbarMessage = "ПК не привязан. Сначала отсканируйте QR-код.") }
                return@launch
            }
            _uiState.update { it.copy(isSyncingCloud = true) }
            val resolvedUrl = api.resolveAndVerifyActiveUrl()
            if (resolvedUrl == null) {
                _uiState.update {
                    it.copy(
                        isPcOnline = false,
                        isSyncingCloud = false,
                        syncStatusText = "ПК недоступен",
                        snackbarMessage = "Сервер ПК не отвечает",
                    )
                }
                return@launch
            }
            _uiState.update { it.copy(isPcOnline = true) }
            syncPendingSessionsAndCloudInternal(resolvedUrl)
            refreshSessions(autoSelectFirst = false)
            _uiState.update {
                it.copy(
                    isSyncingCloud = false,
                    snackbarMessage = "Синхронизация с ПК выполнена",
                )
            }
        }
    }

    private fun computePendingSyncCount(): Int {
        val snap = sessionCache.getSnapshot()
        val sessCount = sessionCache.getPendingSyncEntries().size + snap.deletedSessionIds.size
        val profileCount = (if (snap.assistantUser.pendingSync) 1 else 0) +
            (if (snap.activePersonaPendingSync) 1 else 0) +
            snap.rpPersonas.count { it.pendingSync }
        val charCount = snap.characters.count { it.pendingSync }
        return sessCount + profileCount + charCount
    }

    private fun refreshCachedProfileAndCharactersState() {
        val snap = sessionCache.getSnapshot()
        _uiState.update {
            it.copy(
                activeChatMode = sessionCache.getActiveChatMode(),
                assistantUser = snap.assistantUser,
                rpPersonas = snap.rpPersonas.filterNot { p -> p.deleted },
                activePersonaId = snap.activePersonaId,
                userKnowledge = snap.userKnowledge,
                characters = snap.characters.filterNot { c -> c.deleted }.map { c -> c.toSummaryDto() },
                pendingSyncCount = computePendingSyncCount(),
            )
        }
    }

    fun setActiveChatMode(mode: String) {
        val norm = if (mode.equals("roleplay", ignoreCase = true)) "roleplay" else "assistant"
        sessionCache.setActiveChatMode(norm)
        _uiState.update { it.copy(activeChatMode = norm) }
        if (shouldUsePcServer()) {
            viewModelScope.launch {
                runCatching { api.setMode(norm) }.onSuccess { res ->
                    val label = if (res.activeMode == "roleplay") "РП-чат" else "Ассистент"
                    _uiState.update { it.copy(snackbarMessage = "Режим ПК и APK: $label") }
                }
            }
        }
    }

    fun saveLocalAssistantProfile(name: String, bio: String, localAvatarPath: String? = null) {
        sessionCache.saveLocalAssistantUser(name = name, bio = bio, localAvatarPath = localAvatarPath)
        refreshCachedProfileAndCharactersState()
        if (shouldUsePcServer()) {
            viewModelScope.launch {
                val resolved = connectionStore.config.value?.activeBaseUrl.orEmpty()
                if (resolved.isNotEmpty()) syncPendingSessionsAndCloudInternal(resolved)
            }
        }
    }

    fun saveLocalPersona(persona: CachedUserPersona, setAsActive: Boolean = false) {
        sessionCache.saveLocalPersona(persona, markPendingSync = true)
        if (setAsActive) {
            sessionCache.setActivePersona(persona.id)
        }
        refreshCachedProfileAndCharactersState()
        if (shouldUsePcServer()) {
            viewModelScope.launch {
                val resolved = connectionStore.config.value?.activeBaseUrl.orEmpty()
                if (resolved.isNotEmpty()) syncPendingSessionsAndCloudInternal(resolved)
            }
        }
    }

    fun deleteLocalPersona(personaId: String) {
        sessionCache.deleteLocalPersona(personaId)
        refreshCachedProfileAndCharactersState()
        if (shouldUsePcServer()) {
            viewModelScope.launch {
                val resolved = connectionStore.config.value?.activeBaseUrl.orEmpty()
                if (resolved.isNotEmpty()) syncPendingSessionsAndCloudInternal(resolved)
            }
        }
    }

    fun selectActivePersona(personaId: String) {
        sessionCache.setActivePersona(personaId)
        refreshCachedProfileAndCharactersState()
        if (shouldUsePcServer()) {
            viewModelScope.launch {
                val resolved = connectionStore.config.value?.activeBaseUrl.orEmpty()
                if (resolved.isNotEmpty()) syncPendingSessionsAndCloudInternal(resolved)
            }
        }
    }

    fun saveLocalCharacter(entry: CachedCharacterEntry) {
        sessionCache.saveLocalCharacter(entry, markPendingSync = true)
        refreshCachedProfileAndCharactersState()
        if (shouldUsePcServer()) {
            viewModelScope.launch {
                val resolved = connectionStore.config.value?.activeBaseUrl.orEmpty()
                if (resolved.isNotEmpty()) syncPendingSessionsAndCloudInternal(resolved)
            }
        }
    }

    fun deleteLocalCharacter(characterId: String) {
        sessionCache.deleteLocalCharacter(characterId)
        refreshCachedProfileAndCharactersState()
        if (shouldUsePcServer()) {
            viewModelScope.launch {
                val resolved = connectionStore.config.value?.activeBaseUrl.orEmpty()
                if (resolved.isNotEmpty()) syncPendingSessionsAndCloudInternal(resolved)
            }
        }
    }

    fun deleteSession(sessionId: String) {
        val cleanId = sessionId.trim()
        if (cleanId.isEmpty()) return

        val wasActive = _uiState.value.activeSession?.id == cleanId
        if (wasActive) {
            streamJob?.cancel()
            eventsJob?.cancel()
            artProgressJob?.cancel()
            voiceManager.stopPlayback()
        }

        sessionCache.removeSession(cleanId, queueServerDelete = true)
        _uiState.update { st ->
            st.copy(
                sessions = sessionCache.getSnapshot().sessions,
                activeSession = if (wasActive) null else st.activeSession,
                messages = if (wasActive) emptyList() else st.messages,
                activeSessionCast = if (wasActive) null else st.activeSessionCast,
                sceneBackgroundUrl = if (wasActive) null else st.sceneBackgroundUrl,
                artStatusBanner = if (wasActive) null else st.artStatusBanner,
                artProgress = if (wasActive) null else st.artProgress,
                attachedDocuments = if (wasActive) emptyList() else st.attachedDocuments,
                isStreaming = if (wasActive) false else st.isStreaming,
                isThinking = if (wasActive) false else st.isThinking,
                activeRequestId = if (wasActive) null else st.activeRequestId,
                pendingSyncCount = computePendingSyncCount(),
                snackbarMessage = if (!shouldUsePcServer()) {
                    "Чат удалён локально (будет удалён на ПК при подключении)"
                } else null,
            )
        }

        if (!shouldUsePcServer()) return

        viewModelScope.launch {
            try {
                api.deleteSession(cleanId)
                sessionCache.markSessionDeletedOnServer(cleanId)
                _uiState.update {
                    it.copy(
                        pendingSyncCount = computePendingSyncCount(),
                        snackbarMessage = "Чат удалён",
                    )
                }
            } catch (e: ApiHttpException) {
                if (e.statusCode == 404) {
                    sessionCache.markSessionDeletedOnServer(cleanId)
                    _uiState.update {
                        it.copy(
                            pendingSyncCount = computePendingSyncCount(),
                            snackbarMessage = "Чат удалён",
                        )
                    }
                } else {
                    _uiState.update {
                        it.copy(
                            snackbarMessage = "Чат удалён локально (ошибка ПК HTTP ${e.statusCode}, повторим при синке)",
                        )
                    }
                }
            } catch (_: UnauthorizedException) {
            } catch (_: Exception) {
                _uiState.update {
                    it.copy(
                        isPcOnline = false,
                        snackbarMessage = "Чат удалён локально (синхронизируется при подключении к ПК)",
                    )
                }
            }
        }
    }

    fun importCharacterCard(context: Context, uri: Uri) {
        viewModelScope.launch {
            try {
                val (parsedEntry, avatarPath) = withContext(Dispatchers.IO) {
                    val displayName = resolveDisplayName(context, uri)
                    val maxBytes = 25 * 1024 * 1024
                    val bytes = context.contentResolver.openInputStream(uri)?.use { input ->
                        val raw = input.readBytes()
                        if (raw.size > maxBytes) {
                            throw CharacterImportException("Файл слишком большой (макс. 25 МБ)")
                        }
                        raw
                    } ?: throw CharacterImportException("Не удалось открыть выбранный файл")

                    val existingIds = sessionCache.getCharacters(includeDeleted = true).map { it.id }.toSet()
                    val parsed = CharacterCardParser.parseBytes(
                        bytes = bytes,
                        filename = displayName,
                        existingIds = existingIds,
                    )
                    val savedAvatarPath = parsed.avatarBytes?.let { avBytes ->
                        val dir = File(context.filesDir, "local_avatars").apply { mkdirs() }
                        val dest = File(dir, "import_${parsed.entry.id}.${parsed.avatarExtension}")
                        dest.writeBytes(avBytes)
                        dest.absolutePath
                    }
                    parsed.entry to savedAvatarPath
                }

                val finalEntry = parsedEntry.copy(
                    localAvatarPath = avatarPath,
                    pendingSync = true,
                )
                saveLocalCharacter(finalEntry)
                _uiState.update {
                    it.copy(snackbarMessage = "Персонаж «${finalEntry.name}» импортирован")
                }
            } catch (e: CharacterImportException) {
                _uiState.update {
                    it.copy(snackbarMessage = e.message ?: "Ошибка разбора карточки персонажа")
                }
            } catch (e: Exception) {
                _uiState.update {
                    it.copy(snackbarMessage = "Ошибка импорта карточки: ${e.message ?: "неизвестная ошибка"}")
                }
            }
        }
    }

    private suspend fun syncPendingSessionsAndCloudInternal(resolvedUrl: String) {
        _uiState.update { it.copy(isSyncingCloud = true) }
        val hostLabel = extractHostLabel(resolvedUrl)

        val pendingDeletes = sessionCache.getPendingDeletedSessionIds()
        for (delSid in pendingDeletes) {
            try {
                api.deleteSession(delSid)
                sessionCache.markSessionDeletedOnServer(delSid)
            } catch (e: ApiHttpException) {
                if (e.statusCode == 404) {
                    sessionCache.markSessionDeletedOnServer(delSid)
                }
            } catch (_: Exception) {
            }
        }

        val pendingEntries = sessionCache.getPendingSyncEntries()
        var syncedOkCount = 0
        for (entry in pendingEntries) {
            runCatching {
                val payloadMsgs = withContext(Dispatchers.IO) {
                    entry.messages.map { m ->
                        val b64 = encodeLocalImageIfNeeded(m.imageUrl)
                        SyncSessionMessageDto(
                            id = m.id.ifBlank { UUID.randomUUID().toString() },
                            role = m.role,
                            content = m.content,
                            timestamp = m.timestamp,
                            requestId = m.requestId,
                            thought = m.thought,
                            imageBase64 = b64?.first,
                            imageFilename = b64?.second,
                            generationParams = m.generationParams,
                        )
                    }
                }
                val resp = api.syncSession(
                    sessionId = entry.id,
                    payload = SyncSessionRequest(
                        title = entry.title,
                        mode = entry.mode,
                        modelId = entry.modelId.takeIf { it.isNotBlank() },
                        updatedAt = entry.updatedAt.takeIf { it.isNotBlank() },
                        characterId = entry.characterId,
                        messages = payloadMsgs,
                    ),
                )
                if (resp.success) {
                    sessionCache.markSessionSynced(entry.id, resp.messages)
                    if (_uiState.value.activeSession?.id == entry.id) {
                        _uiState.update { st ->
                            st.copy(
                                messages = resp.messages,
                                activeSession = st.activeSession?.copy(messages = resp.messages),
                            )
                        }
                    }
                    syncedOkCount++
                }
            }
        }

        var memorySynced = false
        if (connectionStore.cloudSettings.value.syncCloudFromServer) {
            runCatching {
                val cloudSync = api.getCloudSync()
                connectionStore.applyServerCloudSync(cloudSync)
                sessionCache.saveMemorySummary(cloudSync.memorySummary)
                memorySynced = true
            }
        }

        val collectedConflicts = mutableListOf<SyncConflictItemDto>()
        var profileSynced = false
        var charsSynced = false

        runCatching {
            val profileConflicts = syncProfileWithServerInternal(forceSelectedKeys = null)
            collectedConflicts += profileConflicts
            profileSynced = true
        }

        runCatching {
            val charConflicts = syncCharactersWithServerInternal(forceSelectedKeys = null)
            collectedConflicts += charConflicts
            charsSynced = true
        }

        refreshCachedProfileAndCharactersState()
        val leftPending = computePendingSyncCount()
        val statusParts = mutableListOf("Подключено к ПК: $hostLabel")
        if (memorySynced || profileSynced) statusParts.add("Профиль/память обновлены")
        if (charsSynced) statusParts.add("Персонажи синхр.")
        if (syncedOkCount > 0) statusParts.add("Чатов: $syncedOkCount")
        if (leftPending > 0) statusParts.add("В очереди: $leftPending")

        _uiState.update {
            it.copy(
                isSyncingCloud = false,
                pendingSyncCount = leftPending,
                pendingSyncConflicts = collectedConflicts,
                syncStatusText = statusParts.joinToString(" • "),
            )
        }
    }

    private suspend fun syncProfileWithServerInternal(
        forceSelectedKeys: Set<String>?,
    ): List<SyncConflictItemDto> {
        val snap = sessionCache.getSnapshot()
        val hasLocalPending = snap.assistantUser.pendingSync ||
            snap.activePersonaPendingSync ||
            snap.rpPersonas.any { it.pendingSync }

        if (!hasLocalPending && forceSelectedKeys == null) {
            val serverProfile = api.getProfile()
            sessionCache.applyServerProfile(serverProfile, preservePendingLocal = true)
            return emptyList()
        }

        val asstForceFields = mutableListOf<String>()
        if (forceSelectedKeys != null) {
            if ("assistant_user::assistant_user::name" in forceSelectedKeys) asstForceFields += "name"
            if ("assistant_user::assistant_user::bio" in forceSelectedKeys) asstForceFields += "bio"
        }

        val asstItem = if (snap.assistantUser.pendingSync) {
            val avB64 = withContext(Dispatchers.IO) { encodeLocalFilePath(snap.assistantUser.avatarPath) }
            AssistantUserSyncItemDto(
                name = snap.assistantUser.name,
                bio = snap.assistantUser.bio,
                avatarBase64 = avB64?.first,
                avatarFilename = avB64?.second,
                updatedAt = snap.assistantUser.updatedAt.ifBlank { null },
                baseUpdatedAt = snap.assistantUser.baseUpdatedAt,
                forceFields = asstForceFields,
            )
        } else null

        val pendingPersonas = snap.rpPersonas.filter { it.pendingSync }
        val personaItems = withContext(Dispatchers.IO) {
            pendingPersonas.map { p ->
                val forceWhole = forceSelectedKeys != null && forceSelectedKeys.any {
                    it.startsWith("rp_persona::${p.id}::")
                }
                val forceFields = if (forceSelectedKeys != null) {
                    forceSelectedKeys
                        .filter { it.startsWith("rp_persona::${p.id}::") }
                        .map { it.substringAfterLast("::") }
                } else emptyList()
                val avB64 = if (!p.deleted) encodeLocalFilePath(p.avatarPath) else null
                UserPersonaSyncItemDto(
                    id = p.id,
                    name = p.name,
                    gender = p.gender,
                    bio = p.bio,
                    personality = p.personality,
                    backstory = p.backstory,
                    inventory = p.inventory,
                    visualDna = p.visualDna,
                    outfit = p.outfit,
                    avatarBase64 = avB64?.first,
                    avatarFilename = avB64?.second,
                    updatedAt = p.updatedAt.ifBlank { null },
                    baseUpdatedAt = p.baseUpdatedAt,
                    deleted = p.deleted,
                    forceOverwrite = forceWhole,
                    forceFields = forceFields,
                )
            }
        }

        val rpSync = if (personaItems.isNotEmpty() || snap.activePersonaPendingSync) {
            RpProfileSyncSettingsDto(
                activePersonaId = snap.activePersonaId,
                activePersonaUpdatedAt = snap.activePersonaUpdatedAt.ifBlank { null },
                activePersonaBaseUpdatedAt = snap.activePersonaBaseUpdatedAt,
                personas = personaItems,
            )
        } else null

        val resp = api.syncProfile(
            ProfileSyncRequestDto(
                assistantUser = asstItem,
                rpSettings = rpSync,
                resolution = "manual",
            )
        )

        val conflictEntityIds = resp.conflicts.map { it.entityId }.toSet()
        val clearAsst = snap.assistantUser.pendingSync && "assistant_user" !in conflictEntityIds
        val clearedPersonaIds = pendingPersonas
            .map { it.id }
            .filterNot { it in conflictEntityIds }
            .toSet()

        sessionCache.clearPendingFlagsForEntities(
            clearAssistantUser = clearAsst,
            personaIds = clearedPersonaIds,
        )
        sessionCache.applyServerProfile(
            resp.profile,
            preservePendingLocal = resp.conflicts.isNotEmpty(),
        )
        return resp.conflicts
    }

    private suspend fun syncCharactersWithServerInternal(
        forceSelectedKeys: Set<String>?,
    ): List<SyncConflictItemDto> {
        val pendingChars = sessionCache.getPendingCharacters()
        if (pendingChars.isEmpty() && forceSelectedKeys == null) {
            val serverChars = api.listCharacters()
            sessionCache.applyServerCharacters(serverChars, preservePendingLocal = true)
            return emptyList()
        }

        val syncItems = withContext(Dispatchers.IO) {
            pendingChars.map { c ->
                val forceChar = forceSelectedKeys != null && forceSelectedKeys.any {
                    it.startsWith("character::${c.id}::")
                }
                val avB64 = if (!c.deleted) encodeLocalFilePath(c.localAvatarPath) else null
                CharacterSyncItemDto(
                    id = c.id,
                    name = c.name,
                    author = c.author,
                    description = c.description,
                    personality = c.personality,
                    scenario = c.scenario,
                    firstMes = c.firstMes,
                    mesExample = c.mesExample,
                    visualDna = c.visualDna,
                    sceneryDna = c.sceneryDna,
                    systemPrompt = c.systemPrompt,
                    isMale = c.isMale,
                    tags = c.tags,
                    avatarBase64 = avB64?.first,
                    avatarFilename = avB64?.second,
                    updatedAt = c.updatedAt.ifBlank { null },
                    baseUpdatedAt = c.baseUpdatedAt,
                    deleted = c.deleted,
                    forceOverwrite = forceChar,
                )
            }
        }

        val resp = api.syncCharacters(
            CharacterSyncRequestDto(characters = syncItems, resolution = "manual")
        )
        val conflictIds = resp.conflicts.map { it.entityId }.toSet()
        val clearedCharIds = pendingChars.map { it.id }.filterNot { it in conflictIds }.toSet()
        sessionCache.clearPendingFlagsForEntities(characterIds = clearedCharIds)
        sessionCache.applyServerCharacters(
            serverCharacters = resp.characters,
            deletedIds = resp.deletedIds,
            preservePendingLocal = resp.conflicts.isNotEmpty(),
        )
        return resp.conflicts
    }

    fun resolveSyncConflicts(selectedKeys: Set<String>) {
        val currentConflicts = _uiState.value.pendingSyncConflicts
        if (currentConflicts.isEmpty()) return
        viewModelScope.launch {
            _uiState.update { it.copy(isResolvingConflicts = true) }
            try {
                val hasProfileConflicts = currentConflicts.any {
                    it.entityType == "assistant_user" || it.entityType == "rp_persona" || it.entityType == "user_knowledge"
                }
                val hasCharConflicts = currentConflicts.any { it.entityType == "character" }
                val remaining = mutableListOf<SyncConflictItemDto>()

                if (hasProfileConflicts) {
                    val unselectedProfileIds = currentConflicts
                        .filter { it.entityType == "rp_persona" && syncConflictKey(it) !in selectedKeys }
                        .map { it.entityId }
                        .toSet()
                    val unselectedAsst = currentConflicts
                        .any { it.entityType == "assistant_user" && syncConflictKey(it) !in selectedKeys } &&
                        currentConflicts.none { it.entityType == "assistant_user" && syncConflictKey(it) in selectedKeys }
                    if (unselectedAsst || unselectedProfileIds.isNotEmpty()) {
                        sessionCache.clearPendingFlagsForEntities(
                            clearAssistantUser = unselectedAsst,
                            personaIds = unselectedProfileIds,
                        )
                    }
                    remaining += syncProfileWithServerInternal(forceSelectedKeys = selectedKeys)
                    if (remaining.none { it.entityType == "assistant_user" || it.entityType == "rp_persona" }) {
                        sessionCache.clearPendingFlagsForEntities(
                            clearAssistantUser = true,
                            personaIds = currentConflicts.filter { it.entityType == "rp_persona" }.map { it.entityId }.toSet(),
                        )
                        sessionCache.applyServerProfile(api.getProfile(), preservePendingLocal = false)
                    }
                }

                if (hasCharConflicts) {
                    val unselectedCharIds = currentConflicts
                        .filter { it.entityType == "character" && syncConflictKey(it) !in selectedKeys }
                        .map { it.entityId }
                        .toSet()
                    if (unselectedCharIds.isNotEmpty()) {
                        sessionCache.clearPendingFlagsForEntities(characterIds = unselectedCharIds)
                    }
                    remaining += syncCharactersWithServerInternal(forceSelectedKeys = selectedKeys)
                    if (remaining.none { it.entityType == "character" }) {
                        sessionCache.clearPendingFlagsForEntities(
                            characterIds = currentConflicts.filter { it.entityType == "character" }.map { it.entityId }.toSet(),
                        )
                        sessionCache.applyServerCharacters(api.listCharacters(), preservePendingLocal = false)
                    }
                }

                refreshCachedProfileAndCharactersState()
                _uiState.update {
                    it.copy(
                        isResolvingConflicts = false,
                        pendingSyncConflicts = remaining,
                        snackbarMessage = if (remaining.isEmpty()) "Конфликты синхронизации разрешены" else "Остались неразрешённые конфликты",
                    )
                }
            } catch (e: Exception) {
                _uiState.update {
                    it.copy(
                        isResolvingConflicts = false,
                        snackbarMessage = "Ошибка разрешения конфликтов: ${e.message}",
                    )
                }
            }
        }
    }

    fun dismissSyncConflictsKeepServer() {
        val currentConflicts = _uiState.value.pendingSyncConflicts
        if (currentConflicts.isEmpty()) return
        viewModelScope.launch {
            _uiState.update { it.copy(isResolvingConflicts = true) }
            runCatching {
                val clearAsst = currentConflicts.any { it.entityType == "assistant_user" }
                val personaIds = currentConflicts.filter { it.entityType == "rp_persona" }.map { it.entityId }.toSet()
                val charIds = currentConflicts.filter { it.entityType == "character" }.map { it.entityId }.toSet()
                sessionCache.clearPendingFlagsForEntities(
                    clearAssistantUser = clearAsst,
                    personaIds = personaIds,
                    characterIds = charIds,
                )
                if (shouldUsePcServer()) {
                    sessionCache.applyServerProfile(api.getProfile(), preservePendingLocal = false)
                    sessionCache.applyServerCharacters(api.listCharacters(), preservePendingLocal = false)
                }
            }
            refreshCachedProfileAndCharactersState()
            _uiState.update {
                it.copy(
                    isResolvingConflicts = false,
                    pendingSyncConflicts = emptyList(),
                    snackbarMessage = "Оставлена версия ПК",
                )
            }
        }
    }

    private fun encodeLocalFilePath(rawPath: String?): Pair<String, String>? {
        val clean = rawPath?.trim().orEmpty()
        if (clean.isEmpty()) return null
        val path = if (clean.startsWith("file://")) Uri.parse(clean).path.orEmpty() else clean
        val f = File(path)
        if (!f.isFile || f.length() <= 0L) return null
        return Base64.encodeToString(f.readBytes(), Base64.NO_WRAP) to f.name
    }

    private fun encodeLocalImageIfNeeded(imageUrl: String?): Pair<String, String>? {
        val raw = imageUrl?.trim().orEmpty()
        if (raw.isEmpty()) return null
        val path = when {
            raw.startsWith("file://") -> Uri.parse(raw).path.orEmpty()
            raw.startsWith("/data/") || raw.startsWith("/storage/") -> raw
            else -> return null
        }
        val file = File(path)
        if (!file.isFile || file.length() <= 0L) return null
        val b64 = Base64.encodeToString(file.readBytes(), Base64.NO_WRAP)
        return b64 to file.name
    }

    private fun extractHostLabel(url: String): String {
        return runCatching { Uri.parse(url).host.orEmpty().ifBlank { url } }.getOrDefault(url)
    }

    fun updateConnectionSettings(mode: ConnectionMode, localUrl: String, vpnUrl: String) {
        connectionStore.updateModeAndUrls(mode, localUrl, vpnUrl)
        viewModelScope.launch {
            val resolved = api.resolveAndVerifyActiveUrl()
            if (resolved != null) {
                _uiState.update {
                    it.copy(
                        isPcOnline = true,
                        syncStatusText = "Подключено к ПК: ${extractHostLabel(resolved)}",
                    )
                }
                syncPendingSessionsAndCloudInternal(resolved)
                refreshSystemStatus()
                _uiState.value.activeSession?.id?.let { sid ->
                    runCatching { api.getSession(sid) }.getOrNull()?.let { detail ->
                        sessionCache.saveSessionDetail(detail, markPendingSync = false)
                        _uiState.update { it.copy(activeSession = detail, messages = detail.messages) }
                    }
                    subscribeToSessionEvents(sid)
                }
                _uiState.update { it.copy(snackbarMessage = "Подключено (${mode.label}): $resolved") }
            } else {
                _uiState.update {
                    it.copy(
                        isPcOnline = false,
                        syncStatusText = "ПК недоступен (${mode.label})",
                        snackbarMessage = "Сервер недоступен в режиме «${mode.label}»",
                    )
                }
            }
        }
    }

    private suspend fun tryFailoverAndSync(sessionId: String?): Boolean {
        if (_uiState.value.cloudSettings.routingMode == RoutingMode.DIRECT_CLOUD) return false
        if (connectionStore.config.value?.mode != ConnectionMode.AUTO) return false
        val newUrl = api.resolveAndVerifyActiveUrl() ?: return false
        _uiState.update {
            it.copy(
                isPcOnline = true,
                syncStatusText = "Подключено к ПК: ${extractHostLabel(newUrl)}",
            )
        }
        runCatching { api.getSystemStatus() }.getOrNull()?.let { st ->
            _uiState.update { it.copy(systemStatus = st) }
        }
        if (!sessionId.isNullOrBlank()) {
            runCatching { api.getSession(sessionId) }.getOrNull()?.let { detail ->
                sessionCache.saveSessionDetail(detail, markPendingSync = false)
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
            if (!shouldUsePcServer()) {
                val cached = sessionCache.getSnapshot().sessions
                _uiState.update { it.copy(sessions = cached) }
                return@launch
            }
            try {
                val list = api.listSessions()
                val merged = sessionCache.mergeServerSessionSummaries(list)
                _uiState.update { it.copy(sessions = merged) }
                if (autoSelectFirst && _uiState.value.activeSession == null) {
                    val firstId = merged.firstOrNull()?.id
                    if (firstId != null) {
                        openSession(firstId)
                    } else {
                        createNewSession(mode = "assistant")
                    }
                }
            } catch (_: UnauthorizedException) {
            } catch (e: Exception) {
                val cached = sessionCache.getSnapshot().sessions
                _uiState.update {
                    it.copy(
                        sessions = cached,
                        isPcOnline = false,
                        snackbarMessage = "ПК недоступен; показан локальный кэш (${e.message})",
                    )
                }
            }
        }
    }

    fun openSession(sessionId: String) {
        viewModelScope.launch {
            stopArtProgressPolling()
            val cached = sessionCache.getCachedSessionDetail(sessionId)
            if (cached != null) {
                val cachedCast = if (cached.mode == "roleplay") sessionCache.getSessionCast(sessionId) else null
                _uiState.update {
                    it.copy(
                        activeSession = cached,
                        messages = cached.messages,
                        sceneBackgroundUrl = if (cached.mode == "roleplay") cached.sceneBackgroundUrl else null,
                        activeSessionCast = cachedCast,
                        artStatusBanner = null,
                        artProgress = null,
                        attachedDocuments = emptyList(),
                    )
                }
            }
            if (!shouldUsePcServer()) {
                if (cached == null) {
                    _uiState.update { it.copy(snackbarMessage = "Чат не найден в локальном кэше") }
                }
                return@launch
            }
            try {
                val isPendingLocal = sessionCache.getPendingSyncEntries().any { it.id == sessionId }
                if (isPendingLocal) {
                    val resolved = connectionStore.config.value?.activeBaseUrl.orEmpty()
                    if (resolved.isNotEmpty()) syncPendingSessionsAndCloudInternal(resolved)
                }
                val detail = api.getSession(sessionId)
                sessionCache.saveSessionDetail(detail, markPendingSync = false)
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
                } else {
                    refreshSessionCast(detail.id)
                }
                subscribeToSessionEvents(sessionId)
            } catch (_: UnauthorizedException) {
            } catch (e: Exception) {
                if (cached == null) {
                    _uiState.update { it.copy(snackbarMessage = "Ошибка открытия сессии: ${e.message}") }
                } else {
                    _uiState.update { it.copy(isPcOnline = false) }
                }
            }
        }
    }

    fun createNewSession(mode: String = "assistant", characterId: String? = null, title: String? = null) {
        viewModelScope.launch {
            if (shouldUsePcServer()) {
                try {
                    val created = api.createSession(mode = mode, title = title, characterId = characterId)
                    if (created.success && created.sessionId.isNotBlank()) {
                        refreshSessions(autoSelectFirst = false)
                        openSession(created.sessionId)
                        return@launch
                    }
                } catch (_: UnauthorizedException) {
                    if (!canUseDirectCloudFallback()) return@launch
                } catch (_: Exception) {
                    if (!canUseDirectCloudFallback()) {
                        _uiState.update { it.copy(snackbarMessage = "Ошибка создания сессии: сервер недоступен") }
                        return@launch
                    }
                    _uiState.update { it.copy(isPcOnline = false) }
                }
            } else if (!canUseDirectCloudFallback()) {
                _uiState.update { it.copy(snackbarMessage = "ПК недоступен в режиме «Только ПК»") }
                return@launch
            }

            val offlineId = UUID.randomUUID().toString()
            val effTitle = title?.trim()?.takeIf { it.isNotEmpty() } ?: "Новый диалог"
            val cloudRef = connectionStore.cloudSettings.value.cloudLlmActiveRef
            val detail = SessionDetailResponse(
                id = offlineId,
                title = effTitle,
                mode = mode,
                messages = emptyList(),
            )
            sessionCache.saveSessionDetail(
                detail = detail,
                markPendingSync = true,
                modelId = cloudRef,
                characterId = characterId,
            )
            _uiState.update {
                it.copy(
                    activeSession = detail,
                    messages = emptyList(),
                    sessions = sessionCache.getSnapshot().sessions,
                    pendingSyncCount = sessionCache.getPendingSyncEntries().size,
                    sceneBackgroundUrl = null,
                    artStatusBanner = null,
                    artProgress = null,
                    attachedDocuments = emptyList(),
                )
            }
        }
    }

    private fun subscribeToSessionEvents(sessionId: String) {
        eventsJob?.cancel()
        lastEventId = null
        if (!shouldUsePcServer()) return
        eventsJob = viewModelScope.launch {
            while (shouldUsePcServer()) {
                try {
                    api.subscribeSessionEvents(sessionId, lastEventId).collect { ev ->
                        if (!ev.id.isNullOrBlank()) {
                            lastEventId = ev.id
                        }
                        when (ev.event) {
                            "chat_completed" -> {
                                val refreshed = runCatching { api.getSession(sessionId) }.getOrNull()
                                if (refreshed != null && _uiState.value.activeSession?.id == sessionId) {
                                    sessionCache.saveSessionDetail(refreshed, markPendingSync = false)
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
                                        val nextMsgs = state.messages.map { m ->
                                            if (m.id == msgId) m.copy(imageUrl = imgUrl) else m
                                        }
                                        state.activeSession?.let { sess ->
                                            sessionCache.saveSessionDetail(sess.copy(messages = nextMsgs), markPendingSync = false)
                                        }
                                        state.copy(messages = nextMsgs)
                                    }
                                } else {
                                    val refreshed = runCatching { api.getSession(sessionId) }.getOrNull()
                                    if (refreshed != null && _uiState.value.activeSession?.id == sessionId) {
                                        sessionCache.saveSessionDetail(refreshed, markPendingSync = false)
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
                                        val nextSess = state.activeSession?.copy(sceneBackgroundUrl = bgUrl)
                                        if (nextSess != null) sessionCache.saveSessionDetail(nextSess, markPendingSync = false)
                                        state.copy(
                                            sceneBackgroundUrl = if (isRp) bgUrl else null,
                                            activeSession = nextSess,
                                        )
                                    }
                                }
                                refreshGallery()
                            }
                            "art_failed", "chat_failed" -> {
                                if (ev.event == "art_failed") stopArtProgressPolling()
                                val err = runCatching {
                                    api.json.parseToJsonElement(ev.data).jsonObject["error"]?.jsonPrimitive?.content
                                }.getOrNull() ?: "Ошибка фоновой задачи"
                                _uiState.update { it.copy(snackbarMessage = err) }
                            }
                            "art_interrupted" -> stopArtProgressPolling()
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
                    if (!tryFailoverAndSync(sessionId)) {
                        _uiState.update { it.copy(isPcOnline = false) }
                        break
                    }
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
        if (!shouldUsePcServer()) {
            _uiState.update { it.copy(snackbarMessage = "Прикрепление документов доступно при подключении к ПК") }
            return
        }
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
            } catch (_: UnauthorizedException) {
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

        // Прямая арт-команда !арт / !art в автономном режиме через Cloudflare
        val isDirectArtCmd = clean.lowercase().let {
            it.startsWith("!art ") || it.startsWith("!арт ") || it.startsWith("!img ")
        }
        if (isDirectArtCmd && !shouldUsePcServer()) {
            val artPrompt = clean.replaceFirst(Regex("^(?:!art|!арт|!img)\\s*", RegexOption.IGNORE_CASE), "").trim()
            generateArtDirect(artPrompt, userDisplayText = clean)
            return
        }

        val reqId = UUID.randomUUID().toString()
        val nowIso = Instant.now().toString()
        val displayUserText = buildString {
            if (clean.isNotEmpty()) append(clean)
            if (attachedDocs.isNotEmpty()) {
                if (isNotEmpty()) append("\n\n")
                append(attachedDocs.joinToString("\n") { "📎 ${it.filename} (${it.summary})" })
            }
        }
        val useServer = shouldUsePcServer()
        val userMsg = ChatMessageDto(
            id = UUID.randomUUID().toString(),
            role = "user",
            content = displayUserText,
            timestamp = nowIso,
            requestId = reqId,
            pendingSync = !useServer,
        )
        val placeholderId = UUID.randomUUID().toString()
        val assistantPlaceholder = ChatMessageDto(
            id = placeholderId,
            role = "assistant",
            content = "",
            thought = "",
            timestamp = Instant.now().toString(),
            requestId = reqId,
            pendingSync = !useServer,
        )

        val nextTitle = if (sess.title == "Новый диалог" && clean.isNotBlank()) {
            clean.take(42)
        } else {
            sess.title
        }
        val updatedSession = sess.copy(title = nextTitle, messages = _uiState.value.messages + userMsg + assistantPlaceholder)

        _uiState.update {
            it.copy(
                activeSession = updatedSession,
                messages = updatedSession.messages,
                isStreaming = true,
                isThinking = false,
                activeRequestId = reqId,
                attachedDocuments = emptyList(),
            )
        }

        if (useServer) {
            val req = SendMessageRequest(
                sessionId = sess.id,
                text = clean,
                mode = sess.mode,
                clientSource = "mobile",
                requestId = reqId,
                voiceMode = false,
                documentIds = attachedDocs.map { it.documentId }.takeIf { it.isNotEmpty() },
            )
            collectChatStream(sess.id, placeholderId, api.streamChat(req), isCloudDirect = false, historyBeforeReply = updatedSession.messages.dropLast(1))
        } else {
            launchDirectCloudStream(sess.id, sess.mode, placeholderId, updatedSession.messages.dropLast(1))
        }
    }

    private fun launchDirectCloudStream(
        sessionId: String,
        mode: String,
        placeholderId: String,
        historyIncludingUser: List<ChatMessageDto>,
    ) {
        if (!canUseDirectCloudFallback()) {
            _uiState.update {
                it.copy(
                    isStreaming = false,
                    isThinking = false,
                    activeRequestId = null,
                    snackbarMessage = "ПК недоступен, а режим «Только ПК» запрещает прямое облако.",
                )
            }
            return
        }
        val cloud = connectionStore.cloudSettings.value
        val snap = sessionCache.getSnapshot()
        val activePersona = sessionCache.getActivePersona()
        val cachedSess = snap.sessionDetails[sessionId]
        val charId = cachedSess?.characterId
        val activeChar = if (mode.equals("roleplay", ignoreCase = true) && !charId.isNullOrBlank()) {
            snap.characters.firstOrNull { !it.deleted && it.id == charId }?.toSummaryDto()
        } else null
        val flow = cloudClient.streamChat(
            history = historyIncludingUser,
            mode = mode,
            memorySummary = sessionCache.getMemorySummary(),
            preset = cloud.cloudLlmPreset,
            baseUrl = cloud.cloudLlmBaseUrl,
            apiKey = cloud.activeLlmApiKey,
            modelId = cloud.cloudLlmModelId,
            userName = snap.assistantUser.name,
            userBio = snap.assistantUser.bio,
            activePersona = activePersona,
            characterCard = activeChar,
        )
        collectChatStream(sessionId, placeholderId, flow, isCloudDirect = true, historyBeforeReply = historyIncludingUser)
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
        val useServer = shouldUsePcServer()
        val placeholderId = UUID.randomUUID().toString()
        val placeholder = ChatMessageDto(
            id = placeholderId,
            role = "assistant",
            content = "",
            timestamp = Instant.now().toString(),
            requestId = reqId,
            pendingSync = !useServer,
        )
        _uiState.update {
            it.copy(
                messages = trimmed + placeholder,
                isStreaming = true,
                isThinking = false,
                activeRequestId = reqId,
            )
        }
        if (useServer) {
            val req = RegenerateRequest(
                sessionId = sess.id,
                mode = sess.mode,
                clientSource = "mobile",
                requestId = reqId,
                voiceMode = false,
            )
            collectChatStream(sess.id, placeholderId, api.regenerateChat(req), isCloudDirect = false, historyBeforeReply = trimmed)
        } else {
            launchDirectCloudStream(sess.id, sess.mode, placeholderId, trimmed)
        }
    }

    private fun collectChatStream(
        sessionId: String,
        placeholderId: String,
        flow: kotlinx.coroutines.flow.Flow<SseChatEvent>,
        isCloudDirect: Boolean,
        historyBeforeReply: List<ChatMessageDto>,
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
                                        if (m.id == placeholderId) m.copy(thought = (m.thought.orEmpty()) + ev.chunk)
                                        else m
                                    },
                                )
                            }
                        }
                        SseChatEvent.ThoughtEnd -> _uiState.update { it.copy(isThinking = false) }
                        is SseChatEvent.Token -> {
                            _uiState.update { state ->
                                state.copy(
                                    messages = state.messages.map { m ->
                                        if (m.id == placeholderId) m.copy(content = m.content + ev.chunk)
                                        else m
                                    },
                                )
                            }
                        }
                        is SseChatEvent.Done -> {
                            _uiState.update { state ->
                                val finalMessages = state.messages.map { m ->
                                    if (m.id == placeholderId) {
                                        m.copy(
                                            content = ev.text.ifEmpty { m.content },
                                            timestamp = Instant.now().toString(),
                                            pendingSync = isCloudDirect,
                                        )
                                    } else {
                                        if (isCloudDirect && historyBeforeReply.any { it.id == m.id && it.pendingSync }) {
                                            m.copy(pendingSync = true)
                                        } else m
                                    }
                                }
                                val sess = state.activeSession?.copy(messages = finalMessages)
                                if (sess != null) {
                                    sessionCache.saveSessionDetail(
                                        detail = sess,
                                        markPendingSync = isCloudDirect,
                                        modelId = if (isCloudDirect) connectionStore.cloudSettings.value.cloudLlmActiveRef else "",
                                    )
                                }
                                state.copy(
                                    isStreaming = false,
                                    isThinking = false,
                                    activeRequestId = null,
                                    activeSession = sess ?: state.activeSession,
                                    messages = finalMessages,
                                    sessions = sessionCache.getSnapshot().sessions,
                                    pendingSyncCount = sessionCache.getPendingSyncEntries().size,
                                )
                            }
                            if (!isCloudDirect) {
                                refreshSessions(autoSelectFirst = false)
                            }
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
                        is SseChatEvent.ArtStarted -> startArtProgressPolling("Генерация иллюстрации в SD Forge...")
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
                // Изоляция 401 от ПК: локальный кэш и облако сохраняются
                _uiState.update {
                    it.copy(isStreaming = false, isThinking = false, activeRequestId = null)
                }
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                if (!isCloudDirect) {
                    val recovered = tryFailoverAndSync(sessionId)
                    if (!recovered && canUseDirectCloudFallback() && connectionStore.cloudSettings.value.hasConfiguredCloudLlm) {
                        _uiState.update {
                            it.copy(
                                isPcOnline = false,
                                syncStatusText = "ПК недоступен • Переключено на Облако",
                                snackbarMessage = "ПК недоступен, продолжаем через Cloud API",
                            )
                        }
                        val sessMode = _uiState.value.activeSession?.mode ?: "assistant"
                        launchDirectCloudStream(sessionId, sessMode, placeholderId, historyBeforeReply)
                        return@launch
                    }
                    _uiState.update {
                        it.copy(
                            isStreaming = false,
                            isThinking = false,
                            activeRequestId = null,
                            isPcOnline = recovered,
                            snackbarMessage = if (recovered) {
                                "Соединение восстановлено; состояние сессии синхронизировано"
                            } else {
                                "Связь прервана (${e.message})"
                            },
                        )
                    }
                    if (recovered) {
                        subscribeToSessionEvents(sessionId)
                    }
                } else {
                    _uiState.update {
                        it.copy(
                            isStreaming = false,
                            isThinking = false,
                            activeRequestId = null,
                            snackbarMessage = "Ошибка Cloud API: ${e.message}",
                        )
                    }
                }
            }
        }
    }

    fun abortChat() {
        val sid = _uiState.value.activeSession?.id
        val rid = _uiState.value.activeRequestId
        viewModelScope.launch {
            if (shouldUsePcServer()) {
                runCatching { api.abortChat(sid, rid) }
            }
            streamJob?.cancel()
            _uiState.update {
                it.copy(isStreaming = false, isThinking = false, activeRequestId = null)
            }
        }
    }

    fun deleteLastMessage() {
        val sess = _uiState.value.activeSession ?: return
        viewModelScope.launch {
            if (shouldUsePcServer()) {
                try {
                    api.deleteLastMessage(sess.id)
                    openSession(sess.id)
                    return@launch
                } catch (e: Exception) {
                    _uiState.update { it.copy(snackbarMessage = "Не удалось удалить: ${e.message}") }
                    return@launch
                }
            }
            val nextMsgs = if (_uiState.value.messages.isNotEmpty()) _uiState.value.messages.dropLast(1) else emptyList()
            val nextSess = sess.copy(messages = nextMsgs)
            sessionCache.saveSessionDetail(nextSess, markPendingSync = true)
            _uiState.update {
                it.copy(
                    activeSession = nextSess,
                    messages = nextMsgs,
                    sessions = sessionCache.getSnapshot().sessions,
                )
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
        val ar = _uiState.value.selectedAspectRatio.ifBlank { "portrait" }
        if (!shouldUsePcServer()) {
            generateOfflineCloudflareArt(
                session = sess,
                prompt = message.content,
                targetMessageId = message.id.takeIf { it.isNotBlank() },
                aspectRatio = ar,
            )
            return
        }
        viewModelScope.launch {
            startArtProgressPolling("Постановка арта сцены в очередь...")
            try {
                val resp = api.generateArt(
                    GenerateArtRequest(
                        sessionId = sess.id,
                        text = message.content,
                        aspectRatio = if (ar == "auto") "portrait" else ar,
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
                    _uiState.update { it.copy(artStatusBanner = "Рендер сцены...") }
                }
            } catch (e: Exception) {
                stopArtProgressPolling()
                if (canUseDirectCloudFallback() && connectionStore.cloudSettings.value.hasConfiguredCloudImage) {
                    _uiState.update { it.copy(isPcOnline = false) }
                    generateOfflineCloudflareArt(
                        session = sess,
                        prompt = message.content,
                        targetMessageId = message.id.takeIf { it.isNotBlank() },
                        aspectRatio = ar,
                    )
                } else {
                    _uiState.update { it.copy(snackbarMessage = "Ошибка арта: ${e.message}") }
                }
            }
        }
    }

    fun generateArtDirect(prompt: String, userDisplayText: String? = null) {
        val sess = _uiState.value.activeSession ?: return
        val cleanPrompt = prompt.trim().ifBlank {
            _uiState.value.messages.lastOrNull { it.content.isNotBlank() }?.content
                ?: "cyberpunk neon portrait, cinematic lighting"
        }
        val ar = _uiState.value.selectedAspectRatio.ifBlank { "auto" }

        if (shouldUsePcServer()) {
            viewModelScope.launch {
                startArtProgressPolling("Генерация арта на ПК...")
                try {
                    val resp = api.generateArt(
                        GenerateArtRequest(
                            sessionId = sess.id,
                            prompt = cleanPrompt,
                            aspectRatio = if (ar == "auto") "portrait" else ar,
                            asyncMode = true,
                            requestId = UUID.randomUUID().toString(),
                        )
                    )
                    if (!resp.success) {
                        stopArtProgressPolling()
                        _uiState.update { it.copy(snackbarMessage = resp.error ?: "Ошибка генерации") }
                    }
                } catch (e: Exception) {
                    stopArtProgressPolling()
                    _uiState.update { it.copy(snackbarMessage = "Ошибка арта: ${e.message}") }
                }
            }
            return
        }

        val addedUser = if (!userDisplayText.isNullOrBlank()) {
            ChatMessageDto(
                id = UUID.randomUUID().toString(),
                role = "user",
                content = userDisplayText,
                timestamp = Instant.now().toString(),
                pendingSync = true,
            )
        } else null

        if (addedUser != null) {
            val nextSess = sess.copy(messages = _uiState.value.messages + addedUser)
            sessionCache.saveSessionDetail(nextSess, markPendingSync = true)
            _uiState.update { it.copy(activeSession = nextSess, messages = nextSess.messages) }
        }

        generateOfflineCloudflareArt(
            session = _uiState.value.activeSession ?: sess,
            prompt = cleanPrompt,
            targetMessageId = null,
            aspectRatio = ar,
        )
    }

    private fun generateOfflineCloudflareArt(
        session: SessionDetailResponse,
        prompt: String,
        targetMessageId: String?,
        aspectRatio: String,
    ) {
        if (!canUseDirectCloudFallback()) {
            _uiState.update { it.copy(snackbarMessage = "Генерация арта недоступна: ПК оффлайн в режиме «Только ПК».") }
            return
        }
        val cloud = connectionStore.cloudSettings.value
        if (!cloud.hasConfiguredCloudImage) {
            _uiState.update {
                it.copy(snackbarMessage = "Настройте Cloudflare Account ID и Workers AI Token в разделе «Система».")
            }
            return
        }
        viewModelScope.launch {
            _uiState.update { it.copy(artStatusBanner = "☁️ Cloudflare: ${cloud.cloudImageModelId}...") }
            try {
                val outDir = File(getApplication<Application>().filesDir, "offline_images")
                val file = cloudClient.generateCloudflareImage(
                    accountIdOrUrl = cloud.cloudImageAccountId,
                    apiKey = cloud.activeCloudflareToken,
                    modelId = cloud.cloudImageModelId,
                    prompt = prompt,
                    aspectRatio = aspectRatio,
                    outputDir = outDir,
                )
                val fileUri = "file://${file.absolutePath}"
                _uiState.update { state ->
                    val baseMessages = state.messages
                    val nextMessages = if (targetMessageId != null && baseMessages.any { it.id == targetMessageId }) {
                        baseMessages.map { m ->
                            if (m.id == targetMessageId) {
                                m.copy(imageUrl = fileUri, imagePath = file.absolutePath, pendingSync = true)
                            } else m
                        }
                    } else {
                        baseMessages + ChatMessageDto(
                            id = UUID.randomUUID().toString(),
                            role = "assistant",
                            content = "☁️ Сгенерировано в Cloudflare (${cloud.cloudImageModelId})",
                            timestamp = Instant.now().toString(),
                            imageUrl = fileUri,
                            imagePath = file.absolutePath,
                            pendingSync = true,
                        )
                    }
                    val nextSess = (state.activeSession ?: session).copy(messages = nextMessages)
                    sessionCache.saveSessionDetail(nextSess, markPendingSync = true)
                    state.copy(
                        artStatusBanner = null,
                        artProgress = null,
                        activeSession = nextSess,
                        messages = nextMessages,
                        sessions = sessionCache.getSnapshot().sessions,
                        pendingSyncCount = sessionCache.getPendingSyncEntries().size,
                    )
                }
            } catch (e: Exception) {
                _uiState.update {
                    it.copy(
                        artStatusBanner = null,
                        artProgress = null,
                        snackbarMessage = e.message ?: "Ошибка Cloudflare Workers AI",
                    )
                }
            }
        }
    }

    fun generateSceneBackground() {
        val sess = _uiState.value.activeSession ?: return
        if (!shouldUsePcServer()) {
            _uiState.update { it.copy(snackbarMessage = "Генерация фона сцены доступна при подключении к ПК") }
            return
        }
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
        if (!shouldUsePcServer()) return
        viewModelScope.launch {
            runCatching {
                val status = api.getVoiceStatus()
                _uiState.update {
                    it.copy(
                        asrReady = status.asr.ready,
                        asrStatusText = status.asr.status.takeIf { s -> s.isNotBlank() },
                    )
                }
            }
        }
    }

    fun refreshArtModels(sessionId: String? = null) {
        if (!shouldUsePcServer()) return
        val sid = sessionId ?: _uiState.value.activeSession?.id
        viewModelScope.launch {
            runCatching {
                val res = api.getArtModels(sid)
                _uiState.update {
                    it.copy(
                        artModels = res.models,
                        activeArtModelId = res.activeModelId.ifBlank { "auto" },
                    )
                }
            }
        }
    }

    fun selectArtModel(modelId: String) {
        if (!shouldUsePcServer()) {
            val next = connectionStore.cloudSettings.value.copy(cloudImageModelId = modelId)
            connectionStore.saveCloudSettings(next)
            _uiState.update { it.copy(snackbarMessage = "Облачная модель: $modelId") }
            return
        }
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
        if (!shouldUsePcServer()) return
        val targetMode = mode ?: _uiState.value.activeSession?.mode ?: "assistant"
        viewModelScope.launch {
            runCatching {
                val res = api.getLlmModels(targetMode)
                _uiState.update {
                    it.copy(
                        llmModels = res.models,
                        activeLlmModel = res.activeModel,
                        loadedLlmModel = res.loadedModel,
                    )
                }
            }
        }
    }

    fun selectLlmModel(modelId: String, loadNow: Boolean = true) {
        if (!shouldUsePcServer()) return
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
        if (!shouldUsePcServer()) {
            _uiState.update { it.copy(snackbarMessage = "Голосовой ввод работает при подключении к ПК") }
            return
        }
        if (!_uiState.value.isRecording) {
            if (!_uiState.value.asrReady) {
                _uiState.update {
                    it.copy(snackbarMessage = it.asrStatusText ?: "Голосовой ввод недоступен на сервере")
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

    fun refreshSessionCast(sessionId: String? = _uiState.value.activeSession?.id) {
        val sid = sessionId?.takeIf { it.isNotBlank() } ?: return
        if (!shouldUsePcServer()) {
            _uiState.update { it.copy(activeSessionCast = sessionCache.getSessionCast(sid)) }
            return
        }
        viewModelScope.launch {
            runCatching {
                val cast = api.getSessionCast(sid)
                sessionCache.saveSessionCast(sid, cast)
                if (_uiState.value.activeSession?.id == sid) {
                    _uiState.update { it.copy(activeSessionCast = cast) }
                }
            }
        }
    }

    fun refreshCharacters() {
        if (!shouldUsePcServer()) {
            _uiState.update { it.copy(characters = sessionCache.getCharacterSummaries()) }
            return
        }
        viewModelScope.launch {
            runCatching {
                val list = api.listCharacters()
                sessionCache.applyServerCharacters(list, preservePendingLocal = true)
                _uiState.update { it.copy(characters = sessionCache.getCharacterSummaries()) }
            }
        }
    }

    fun refreshGallery() {
        if (!shouldUsePcServer()) return
        viewModelScope.launch {
            runCatching {
                val res = api.getArtGallery()
                _uiState.update { it.copy(galleryItems = res.items) }
            }
        }
    }

    fun refreshSystemStatus() {
        if (!shouldUsePcServer()) return
        viewModelScope.launch {
            runCatching {
                val status = api.getSystemStatus()
                _uiState.update { it.copy(systemStatus = status) }
            }
        }
    }

    fun unloadVram() {
        if (!shouldUsePcServer()) return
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

    fun shareImage(context: Context, url: String) {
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
