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
data class OfflineCacheSnapshot(
    val sessions: List<SessionSummaryDto> = emptyList(),
    @SerialName("session_details") val sessionDetails: Map<String, CachedSessionEntry> = emptyMap(),
    @SerialName("memory_summary") val memorySummary: String = "",
    @SerialName("last_cloud_sync_at") val lastCloudSyncAt: String = "",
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
            val pendingLocalOnly = snapshot.sessionDetails.values
                .filter { it.pendingSync }
                .associateBy { it.id }

            val mergedById = linkedMapOf<String, SessionSummaryDto>()
            for (item in serverList) {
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

    fun removeSession(sessionId: String) {
        synchronized(lock) {
            val nextDetails = snapshot.sessionDetails.toMutableMap().apply { remove(sessionId) }
            val nextSessions = snapshot.sessions.filterNot { it.id == sessionId }
            snapshot = snapshot.copy(sessions = nextSessions, sessionDetails = nextDetails)
            persistLocked()
        }
    }
}
