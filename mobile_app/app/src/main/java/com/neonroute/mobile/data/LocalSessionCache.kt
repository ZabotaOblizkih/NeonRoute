package com.neonroute.mobile.data

import android.content.Context
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.io.File
import java.time.Instant

@Serializable
data class CachedSessionEntry(
    val id: String,
    val title: String = "Диалог",
    val mode: String = "assistant",
    @SerialName("model_id") val modelId: String = "",
    @SerialName("updated_at") val updatedAt: String = "",
    @SerialName("pending_sync") val pendingSync: Boolean = false,
    @SerialName("character_id") val characterId: String? = null,
    @SerialName("scene_background_url") val sceneBackgroundUrl: String? = null,
    val messages: List<ChatMessageDto> = emptyList(),
)

@Serializable
data class CachedAssistantUser(
    val name: String = "Пользователь",
    val bio: String = "",
    @SerialName("avatar_path") val avatarPath: String? = null,
    @SerialName("avatar_url") val avatarUrl: String? = null,
    @SerialName("updated_at") val updatedAt: String = "",
    @SerialName("base_updated_at") val baseUpdatedAt: String? = null,
    @SerialName("pending_sync") val pendingSync: Boolean = false,
)

@Serializable
data class CachedUserPersona(
    val id: String = "persona_default",
    val name: String = "Игрок",
    val gender: String = "male",
    val bio: String = "",
    val personality: String = "",
    val backstory: String = "",
    val inventory: String = "",
    @SerialName("visual_dna") val visualDna: String = "",
    val outfit: String = "",
    @SerialName("avatar_path") val avatarPath: String? = null,
    @SerialName("avatar_url") val avatarUrl: String? = null,
    @SerialName("updated_at") val updatedAt: String = "",
    @SerialName("base_updated_at") val baseUpdatedAt: String? = null,
    @SerialName("pending_sync") val pendingSync: Boolean = false,
    val deleted: Boolean = false,
) {
    fun toUserPersonaDto(): UserPersonaDto = UserPersonaDto(
        id = id,
        name = name,
        gender = gender,
        avatarUrl = avatarPath?.takeIf { it.isNotBlank() }?.let { "file://$it" } ?: avatarUrl,
        bio = bio,
        personality = personality,
        backstory = backstory,
        inventory = inventory,
        visualDna = visualDna,
        outfit = outfit,
        updatedAt = updatedAt.ifBlank { null },
        deleted = deleted,
    )
}

@Serializable
data class CachedCharacterEntry(
    val id: String,
    val name: String,
    @SerialName("avatar_url") val avatarUrl: String = "",
    @SerialName("local_avatar_path") val localAvatarPath: String? = null,
    val archetype: String = "Персонаж",
    val author: String? = null,
    val description: String? = null,
    val personality: String? = null,
    val scenario: String? = null,
    @SerialName("first_mes") val firstMes: String? = null,
    @SerialName("mes_example") val mesExample: String? = null,
    @SerialName("visual_dna") val visualDna: String? = null,
    @SerialName("scenery_dna") val sceneryDna: String? = null,
    @SerialName("system_prompt") val systemPrompt: String? = null,
    @SerialName("is_male") val isMale: Boolean? = null,
    val tags: List<String> = emptyList(),
    @SerialName("updated_at") val updatedAt: String = "",
    @SerialName("base_updated_at") val baseUpdatedAt: String? = null,
    @SerialName("pending_sync") val pendingSync: Boolean = false,
    val deleted: Boolean = false,
) {
    fun toSummaryDto(): CharacterSummaryDto = CharacterSummaryDto(
        id = id,
        name = name,
        avatarUrl = localAvatarPath?.takeIf { it.isNotBlank() }?.let { "file://$it" } ?: avatarUrl,
        archetype = archetype,
        author = author,
        description = description,
        personality = personality,
        scenario = scenario,
        firstMes = firstMes,
        mesExample = mesExample,
        visualDna = visualDna,
        sceneryDna = sceneryDna,
        systemPrompt = systemPrompt,
        isMale = isMale,
        tags = tags,
        updatedAt = updatedAt.ifBlank { null },
    )
}

@Serializable
data class OfflineCacheSnapshot(
    val sessions: List<SessionSummaryDto> = emptyList(),
    @SerialName("session_details") val sessionDetails: Map<String, CachedSessionEntry> = emptyMap(),
    @SerialName("memory_summary") val memorySummary: String = "",
    @SerialName("last_cloud_sync_at") val lastCloudSyncAt: String = "",
    @SerialName("active_chat_mode") val activeChatMode: String = "assistant",
    @SerialName("assistant_user") val assistantUser: CachedAssistantUser = CachedAssistantUser(),
    @SerialName("rp_personas") val rpPersonas: List<CachedUserPersona> = listOf(CachedUserPersona()),
    @SerialName("active_persona_id") val activePersonaId: String = "persona_default",
    @SerialName("active_persona_updated_at") val activePersonaUpdatedAt: String = "",
    @SerialName("active_persona_base_updated_at") val activePersonaBaseUpdatedAt: String? = null,
    @SerialName("active_persona_pending_sync") val activePersonaPendingSync: Boolean = false,
    @SerialName("user_knowledge") val userKnowledge: UserKnowledgeSummaryDto = UserKnowledgeSummaryDto(),
    val characters: List<CachedCharacterEntry> = emptyList(),
    @SerialName("session_casts") val sessionCasts: Map<String, SessionCastResponseDto> = emptyMap(),
    @SerialName("deleted_session_ids") val deletedSessionIds: List<String> = emptyList(),
)

class LocalSessionCache(context: Context) {
    private val cacheFile = File(context.filesDir, "neonroute_offline_cache.json")
    private val lock = Any()
    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

    private var snapshot: OfflineCacheSnapshot = loadFromDisk()

    private fun loadFromDisk(): OfflineCacheSnapshot {
        if (!cacheFile.exists()) return OfflineCacheSnapshot()
        return runCatching {
            val text = cacheFile.readText(Charsets.UTF_8)
            if (text.isBlank()) OfflineCacheSnapshot()
            else json.decodeFromString<OfflineCacheSnapshot>(text)
        }.getOrDefault(OfflineCacheSnapshot())
    }

    private fun persistLocked() {
        val parent = cacheFile.parentFile ?: return
        if (!parent.exists()) parent.mkdirs()
        val tmp = File(parent, "${cacheFile.name}.tmp")
        val payload = json.encodeToString(snapshot)
        tmp.writeText(payload, Charsets.UTF_8)
        if (!tmp.renameTo(cacheFile)) {
            cacheFile.writeText(payload, Charsets.UTF_8)
            tmp.delete()
        }
    }

    fun getSnapshot(): OfflineCacheSnapshot = synchronized(lock) { snapshot }

    fun getMemorySummary(): String = synchronized(lock) { snapshot.memorySummary }

    fun saveMemorySummary(summary: String, syncedAt: String = Instant.now().toString()) {
        synchronized(lock) {
            snapshot = snapshot.copy(
                memorySummary = summary.trim(),
                lastCloudSyncAt = syncedAt,
            )
            persistLocked()
        }
    }

    fun mergeServerSessionSummaries(serverList: List<SessionSummaryDto>): List<SessionSummaryDto> {
        synchronized(lock) {
            val deletedPending = snapshot.deletedSessionIds.toSet()
            val pendingLocalOnly = snapshot.sessionDetails.values
                .filter { it.pendingSync && it.id !in deletedPending }
                .associateBy { it.id }

            val mergedById = linkedMapOf<String, SessionSummaryDto>()
            for (item in serverList) {
                if (item.id in deletedPending) continue
                val localEntry = pendingLocalOnly[item.id]
                if (localEntry != null) {
                    mergedById[item.id] = item.copy(
                        title = localEntry.title.ifBlank { item.title },
                        updatedAt = localEntry.updatedAt.ifBlank { item.updatedAt },
                        messageCount = maxOf(item.messageCount, localEntry.messages.size),
                    )
                } else {
                    mergedById[item.id] = item
                }
            }
            for ((sid, entry) in pendingLocalOnly) {
                if (!mergedById.containsKey(sid)) {
                    mergedById[sid] = SessionSummaryDto(
                        id = entry.id,
                        title = entry.title,
                        mode = entry.mode,
                        updatedAt = entry.updatedAt,
                        messageCount = entry.messages.size,
                    )
                }
            }

            val sorted = mergedById.values.sortedByDescending { it.updatedAt.orEmpty() }
            snapshot = snapshot.copy(sessions = sorted)
            persistLocked()
            return sorted
        }
    }

    fun saveSessionDetail(
        detail: SessionDetailResponse,
        markPendingSync: Boolean = false,
        modelId: String = "",
        characterId: String? = null,
        updatedAt: String = Instant.now().toString(),
    ) {
        synchronized(lock) {
            val prevEntry = snapshot.sessionDetails[detail.id]
            val effPending = markPendingSync || (prevEntry?.pendingSync == true)
            val entry = CachedSessionEntry(
                id = detail.id,
                title = detail.title,
                mode = detail.mode,
                modelId = modelId.ifBlank { prevEntry?.modelId.orEmpty() },
                updatedAt = updatedAt,
                pendingSync = effPending,
                characterId = characterId ?: prevEntry?.characterId,
                sceneBackgroundUrl = detail.sceneBackgroundUrl ?: prevEntry?.sceneBackgroundUrl,
                messages = detail.messages,
            )

            val nextDetails = snapshot.sessionDetails.toMutableMap().apply {
                put(detail.id, entry)
            }
            val summary = SessionSummaryDto(
                id = detail.id,
                title = detail.title,
                mode = detail.mode,
                updatedAt = updatedAt,
                messageCount = detail.messages.size,
            )
            val nextSessions = (listOf(summary) + snapshot.sessions.filterNot { it.id == detail.id })
                .sortedByDescending { it.updatedAt.orEmpty() }

            snapshot = snapshot.copy(
                sessions = nextSessions,
                sessionDetails = nextDetails,
            )
            persistLocked()
        }
    }

    fun getCachedSessionDetail(sessionId: String): SessionDetailResponse? {
        synchronized(lock) {
            val entry = snapshot.sessionDetails[sessionId] ?: return null
            return SessionDetailResponse(
                id = entry.id,
                title = entry.title,
                mode = entry.mode,
                messages = entry.messages,
                sceneBackgroundUrl = entry.sceneBackgroundUrl,
            )
        }
    }

    fun getPendingSyncEntries(): List<CachedSessionEntry> {
        synchronized(lock) {
            return snapshot.sessionDetails.values.filter { entry ->
                entry.pendingSync || entry.messages.any { it.pendingSync }
            }
        }
    }

    fun markSessionSynced(sessionId: String, serverMessages: List<ChatMessageDto>) {
        synchronized(lock) {
            val existing = snapshot.sessionDetails[sessionId] ?: return
            val cleanedMsgs = serverMessages.map { it.copy(pendingSync = false) }
            val updated = existing.copy(
                pendingSync = false,
                messages = cleanedMsgs,
                updatedAt = Instant.now().toString(),
            )
            val nextDetails = snapshot.sessionDetails.toMutableMap().apply {
                put(sessionId, updated)
            }
            val nextSessions = snapshot.sessions.map { s ->
                if (s.id == sessionId) s.copy(messageCount = cleanedMsgs.size) else s
            }
            snapshot = snapshot.copy(
                sessions = nextSessions,
                sessionDetails = nextDetails,
            )
            persistLocked()
        }
    }

    fun removeSession(sessionId: String, queueServerDelete: Boolean = true) {
        synchronized(lock) {
            val nextDetails = snapshot.sessionDetails.toMutableMap().apply { remove(sessionId) }
            val nextSessions = snapshot.sessions.filterNot { it.id == sessionId }
            val nextCasts = snapshot.sessionCasts.toMutableMap().apply { remove(sessionId) }
            val nextDeleted = if (queueServerDelete && sessionId !in snapshot.deletedSessionIds) {
                snapshot.deletedSessionIds + sessionId
            } else {
                snapshot.deletedSessionIds
            }
            snapshot = snapshot.copy(
                sessions = nextSessions,
                sessionDetails = nextDetails,
                sessionCasts = nextCasts,
                deletedSessionIds = nextDeleted,
            )
            persistLocked()
        }
    }

    fun getPendingDeletedSessionIds(): List<String> = synchronized(lock) {
        snapshot.deletedSessionIds
    }

    fun markSessionDeletedOnServer(sessionId: String) {
        synchronized(lock) {
            if (sessionId !in snapshot.deletedSessionIds) return
            snapshot = snapshot.copy(
                deletedSessionIds = snapshot.deletedSessionIds.filterNot { it == sessionId },
            )
            persistLocked()
        }
    }

    fun getActiveChatMode(): String = synchronized(lock) {
        snapshot.activeChatMode.takeIf { it == "roleplay" } ?: "assistant"
    }

    fun setActiveChatMode(mode: String) {
        val norm = if (mode.equals("roleplay", ignoreCase = true)) "roleplay" else "assistant"
        synchronized(lock) {
            if (snapshot.activeChatMode != norm) {
                snapshot = snapshot.copy(activeChatMode = norm)
                persistLocked()
            }
        }
    }

    fun getActivePersona(): CachedUserPersona? = synchronized(lock) {
        val activeList = snapshot.rpPersonas.filterNot { it.deleted }
        activeList.firstOrNull { it.id == snapshot.activePersonaId } ?: activeList.firstOrNull()
    }

    fun saveLocalAssistantUser(
        name: String,
        bio: String,
        localAvatarPath: String? = null,
        nowIso: String = Instant.now().toString(),
    ) {
        synchronized(lock) {
            val prev = snapshot.assistantUser
            val effBase = if (prev.pendingSync) prev.baseUpdatedAt else prev.updatedAt.takeIf { it.isNotBlank() }
            snapshot = snapshot.copy(
                assistantUser = prev.copy(
                    name = name.trim().ifBlank { "Пользователь" },
                    bio = bio.trim(),
                    avatarPath = localAvatarPath ?: prev.avatarPath,
                    updatedAt = nowIso,
                    baseUpdatedAt = effBase,
                    pendingSync = true,
                )
            )
            persistLocked()
        }
    }

    fun saveLocalPersona(
        persona: CachedUserPersona,
        markPendingSync: Boolean = true,
        nowIso: String = Instant.now().toString(),
    ) {
        synchronized(lock) {
            val prev = snapshot.rpPersonas.firstOrNull { it.id == persona.id }
            val effBase = when {
                !markPendingSync -> persona.baseUpdatedAt
                prev == null -> null
                prev.pendingSync -> prev.baseUpdatedAt
                else -> prev.updatedAt.takeIf { it.isNotBlank() }
            }
            val updated = persona.copy(
                updatedAt = if (markPendingSync) nowIso else persona.updatedAt,
                baseUpdatedAt = effBase,
                pendingSync = markPendingSync,
                deleted = false,
            )
            val nextList = snapshot.rpPersonas.filterNot { it.id == persona.id } + updated
            snapshot = snapshot.copy(rpPersonas = nextList)
            persistLocked()
        }
    }

    fun deleteLocalPersona(personaId: String, nowIso: String = Instant.now().toString()) {
        synchronized(lock) {
            val prev = snapshot.rpPersonas.firstOrNull { it.id == personaId } ?: return
            val effBase = if (prev.pendingSync) prev.baseUpdatedAt else prev.updatedAt.takeIf { it.isNotBlank() }
            val nextList = if (prev.baseUpdatedAt == null && prev.updatedAt.isBlank()) {
                snapshot.rpPersonas.filterNot { it.id == personaId }
            } else {
                snapshot.rpPersonas.map { p ->
                    if (p.id == personaId) {
                        p.copy(deleted = true, pendingSync = true, updatedAt = nowIso, baseUpdatedAt = effBase)
                    } else p
                }
            }
            val activeRemaining = nextList.filterNot { it.deleted }
            val nextActiveId = if (snapshot.activePersonaId == personaId) {
                activeRemaining.firstOrNull()?.id ?: "persona_default"
            } else snapshot.activePersonaId
            snapshot = snapshot.copy(rpPersonas = nextList, activePersonaId = nextActiveId)
            persistLocked()
        }
    }

    fun setActivePersona(personaId: String, nowIso: String = Instant.now().toString()) {
        synchronized(lock) {
            if (snapshot.activePersonaId == personaId) return
            val effBase = if (snapshot.activePersonaPendingSync) {
                snapshot.activePersonaBaseUpdatedAt
            } else {
                snapshot.activePersonaUpdatedAt.takeIf { it.isNotBlank() }
            }
            snapshot = snapshot.copy(
                activePersonaId = personaId,
                activePersonaUpdatedAt = nowIso,
                activePersonaBaseUpdatedAt = effBase,
                activePersonaPendingSync = true,
            )
            persistLocked()
        }
    }

    fun applyServerProfile(
        profile: ProfileResponseDto,
        preservePendingLocal: Boolean = true,
    ) {
        synchronized(lock) {
            val prevAsst = snapshot.assistantUser
            val nextAsst = if (preservePendingLocal && prevAsst.pendingSync) {
                prevAsst
            } else {
                CachedAssistantUser(
                    name = profile.assistantUser.name.ifBlank { "Пользователь" },
                    bio = profile.assistantUser.bio,
                    avatarPath = null,
                    avatarUrl = profile.assistantUser.avatarUrl,
                    updatedAt = profile.assistantUser.updatedAt.orEmpty(),
                    baseUpdatedAt = profile.assistantUser.updatedAt,
                    pendingSync = false,
                )
            }

            val deletedByServer = profile.rpSettings.deletedPersonaIds.toSet()
            val prevMap = snapshot.rpPersonas.associateBy { it.id }
            val mergedPersonas = linkedMapOf<String, CachedUserPersona>()

            for (srvP in profile.rpSettings.personas) {
                val localP = prevMap[srvP.id]
                if (preservePendingLocal && localP != null && localP.pendingSync) {
                    mergedPersonas[srvP.id] = localP
                } else {
                    mergedPersonas[srvP.id] = CachedUserPersona(
                        id = srvP.id,
                        name = srvP.name,
                        gender = srvP.gender,
                        bio = srvP.bio,
                        personality = srvP.personality,
                        backstory = srvP.backstory,
                        inventory = srvP.inventory,
                        visualDna = srvP.visualDna,
                        outfit = srvP.outfit,
                        avatarPath = null,
                        avatarUrl = srvP.avatarUrl,
                        updatedAt = srvP.updatedAt.orEmpty(),
                        baseUpdatedAt = srvP.updatedAt,
                        pendingSync = false,
                        deleted = false,
                    )
                }
            }
            if (preservePendingLocal) {
                for ((pid, localP) in prevMap) {
                    if (localP.pendingSync && !mergedPersonas.containsKey(pid)) {
                        if (!(localP.deleted && pid in deletedByServer)) {
                            mergedPersonas[pid] = localP
                        }
                    }
                }
            }

            val keepLocalActive = preservePendingLocal && snapshot.activePersonaPendingSync
            val nextActiveId = if (keepLocalActive) snapshot.activePersonaId else profile.rpSettings.activePersonaId
            val nextActiveTs = if (keepLocalActive) snapshot.activePersonaUpdatedAt else profile.rpSettings.activePersonaUpdatedAt.orEmpty()
            val nextActiveBase = if (keepLocalActive) snapshot.activePersonaBaseUpdatedAt else profile.rpSettings.activePersonaUpdatedAt

            val editableKnow = profile.userKnowledge.editableSummary.trim()
            val nextMemSummary = if (editableKnow.isNotBlank()) editableKnow else snapshot.memorySummary

            snapshot = snapshot.copy(
                assistantUser = nextAsst,
                rpPersonas = mergedPersonas.values.toList(),
                activePersonaId = nextActiveId,
                activePersonaUpdatedAt = nextActiveTs,
                activePersonaBaseUpdatedAt = nextActiveBase,
                activePersonaPendingSync = keepLocalActive,
                userKnowledge = profile.userKnowledge,
                memorySummary = nextMemSummary,
            )
            persistLocked()
        }
    }

    fun getCharacters(includeDeleted: Boolean = false): List<CachedCharacterEntry> = synchronized(lock) {
        if (includeDeleted) snapshot.characters else snapshot.characters.filterNot { it.deleted }
    }

    fun getCharacterSummaries(): List<CharacterSummaryDto> = synchronized(lock) {
        snapshot.characters.filterNot { it.deleted }.map { it.toSummaryDto() }
    }

    fun getPendingCharacters(): List<CachedCharacterEntry> = synchronized(lock) {
        snapshot.characters.filter { it.pendingSync }
    }

    fun saveLocalCharacter(
        entry: CachedCharacterEntry,
        markPendingSync: Boolean = true,
        nowIso: String = Instant.now().toString(),
    ) {
        synchronized(lock) {
            val prev = snapshot.characters.firstOrNull { it.id == entry.id }
            val effBase = when {
                !markPendingSync -> entry.baseUpdatedAt
                prev == null -> null
                prev.pendingSync -> prev.baseUpdatedAt
                else -> prev.updatedAt.takeIf { it.isNotBlank() }
            }
            val updated = entry.copy(
                updatedAt = if (markPendingSync) nowIso else entry.updatedAt,
                baseUpdatedAt = effBase,
                pendingSync = markPendingSync,
                deleted = false,
            )
            val next = snapshot.characters.filterNot { it.id == entry.id } + updated
            snapshot = snapshot.copy(characters = next.sortedBy { it.name.lowercase() })
            persistLocked()
        }
    }

    fun deleteLocalCharacter(characterId: String, nowIso: String = Instant.now().toString()) {
        synchronized(lock) {
            val prev = snapshot.characters.firstOrNull { it.id == characterId } ?: return
            val effBase = if (prev.pendingSync) prev.baseUpdatedAt else prev.updatedAt.takeIf { it.isNotBlank() }
            val next = if (prev.baseUpdatedAt == null && prev.updatedAt.isBlank()) {
                snapshot.characters.filterNot { it.id == characterId }
            } else {
                snapshot.characters.map { c ->
                    if (c.id == characterId) {
                        c.copy(deleted = true, pendingSync = true, updatedAt = nowIso, baseUpdatedAt = effBase)
                    } else c
                }
            }
            snapshot = snapshot.copy(characters = next)
            persistLocked()
        }
    }

    fun applyServerCharacters(
        serverCharacters: List<CharacterSummaryDto>,
        deletedIds: List<String> = emptyList(),
        preservePendingLocal: Boolean = true,
    ) {
        synchronized(lock) {
            val deletedSet = deletedIds.toSet()
            val prevMap = snapshot.characters.associateBy { it.id }
            val merged = linkedMapOf<String, CachedCharacterEntry>()

            for (srv in serverCharacters) {
                val local = prevMap[srv.id]
                if (preservePendingLocal && local != null && local.pendingSync) {
                    merged[srv.id] = local
                } else {
                    merged[srv.id] = CachedCharacterEntry(
                        id = srv.id,
                        name = srv.name,
                        avatarUrl = srv.avatarUrl,
                        localAvatarPath = null,
                        archetype = srv.archetype,
                        author = srv.author,
                        description = srv.description,
                        personality = srv.personality,
                        scenario = srv.scenario,
                        firstMes = srv.firstMes,
                        mesExample = srv.mesExample,
                        visualDna = srv.visualDna,
                        sceneryDna = srv.sceneryDna,
                        systemPrompt = srv.systemPrompt,
                        isMale = srv.isMale,
                        tags = srv.tags,
                        updatedAt = srv.updatedAt.orEmpty(),
                        baseUpdatedAt = srv.updatedAt,
                        pendingSync = false,
                        deleted = false,
                    )
                }
            }
            if (preservePendingLocal) {
                for ((cid, local) in prevMap) {
                    if (local.pendingSync && !merged.containsKey(cid)) {
                        if (!(local.deleted && cid in deletedSet)) {
                            merged[cid] = local
                        }
                    }
                }
            }
            snapshot = snapshot.copy(characters = merged.values.sortedBy { it.name.lowercase() })
            persistLocked()
        }
    }

    fun clearPendingFlagsForEntities(
        clearAssistantUser: Boolean = false,
        personaIds: Set<String> = emptySet(),
        characterIds: Set<String> = emptySet(),
    ) {
        synchronized(lock) {
            var next = snapshot
            if (clearAssistantUser) {
                next = next.copy(assistantUser = next.assistantUser.copy(pendingSync = false))
            }
            if (personaIds.isNotEmpty()) {
                next = next.copy(
                    rpPersonas = next.rpPersonas.mapNotNull { p ->
                        if (p.id in personaIds) {
                            if (p.deleted) null else p.copy(pendingSync = false)
                        } else p
                    }
                )
            }
            if (characterIds.isNotEmpty()) {
                next = next.copy(
                    characters = next.characters.mapNotNull { c ->
                        if (c.id in characterIds) {
                            if (c.deleted) null else c.copy(pendingSync = false)
                        } else c
                    }
                )
            }
            snapshot = next
            persistLocked()
        }
    }

    fun hasPendingProfileOrCharacterChanges(): Boolean = synchronized(lock) {
        snapshot.assistantUser.pendingSync ||
            snapshot.activePersonaPendingSync ||
            snapshot.rpPersonas.any { it.pendingSync } ||
            snapshot.characters.any { it.pendingSync } ||
            snapshot.deletedSessionIds.isNotEmpty()
    }

    fun saveSessionCast(sessionId: String, cast: SessionCastResponseDto) {
        synchronized(lock) {
            val next = snapshot.sessionCasts.toMutableMap().apply { put(sessionId, cast) }
            snapshot = snapshot.copy(sessionCasts = next)
            persistLocked()
        }
    }

    fun getSessionCast(sessionId: String): SessionCastResponseDto? = synchronized(lock) {
        snapshot.sessionCasts[sessionId]
    }
}
