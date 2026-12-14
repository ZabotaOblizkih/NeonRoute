package com.neonroute.mobile.data

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject

@Serializable
data class ServiceStatusDto(
    val port: Int = 0,
    @SerialName("is_online") val isOnline: Boolean = false,
    val name: String = "",
)

@Serializable
data class HardwareTelemetryDto(
    @SerialName("gpu_name") val gpuName: String = "NVIDIA GPU",
    @SerialName("vram_used_mb") val vramUsedMb: Float = 0f,
    @SerialName("vram_total_mb") val vramTotalMb: Float = 8192f,
    @SerialName("vram_percent") val vramPercent: Float = 0f,
    @SerialName("ram_used_mb") val ramUsedMb: Float = 0f,
    @SerialName("ram_total_mb") val ramTotalMb: Float = 16384f,
    @SerialName("ram_percent") val ramPercent: Float = 0f,
)

@Serializable
data class SystemStatusResponse(
    val services: List<ServiceStatusDto> = emptyList(),
    val telemetry: HardwareTelemetryDto = HardwareTelemetryDto(),
    @SerialName("active_mode") val activeMode: String = "assistant",
)

@Serializable
data class SetModeRequest(val mode: String)

@Serializable
data class SetModeResponse(
    val success: Boolean = false,
    @SerialName("active_mode") val activeMode: String = "assistant",
    val message: String = "",
)

@Serializable
data class UnloadVramResponse(
    val success: Boolean = false,
    val message: String = "",
)

@Serializable
data class SessionSummaryDto(
    val id: String,
    val title: String = "Диалог",
    val mode: String = "assistant",
    @SerialName("updated_at") val updatedAt: String? = null,
    @SerialName("message_count") val messageCount: Int = 0,
)

@Serializable
data class RpgMeterDto(
    val pct: Int = 50,
    val note: String = "",
    val raw: String = "",
)

@Serializable
data class RpgInlineBlockDto(
    val type: String = "check",
    val status: String = "neutral",
    val content: String = "",
)

@Serializable
data class RpgParsedPayload(
    @SerialName("clean_content") val cleanContent: String = "",
    val choices: List<String> = emptyList(),
    val stats: Map<String, String> = emptyMap(),
    val meters: Map<String, RpgMeterDto> = emptyMap(),
    @SerialName("inline_blocks") val inlineBlocks: List<RpgInlineBlockDto> = emptyList(),
)

@Serializable
data class ChatMessageDto(
    val id: String = "",
    val role: String = "user",
    val content: String = "",
    @SerialName("clean_content") val cleanContent: String? = null,
    val choices: List<String> = emptyList(),
    val stats: Map<String, String> = emptyMap(),
    val meters: Map<String, RpgMeterDto> = emptyMap(),
    @SerialName("inline_blocks") val inlineBlocks: List<RpgInlineBlockDto> = emptyList(),
    val thought: String? = null,
    val timestamp: String? = null,
    @SerialName("request_id") val requestId: String? = null,
    @SerialName("audio_url") val audioUrl: String? = null,
    @SerialName("tts_cache_key") val ttsCacheKey: String? = null,
    @SerialName("image_url") val imageUrl: String? = null,
    @SerialName("image_path") val imagePath: String? = null,
    @SerialName("generation_params") val generationParams: JsonObject? = null,
    @SerialName("pending_sync") val pendingSync: Boolean = false,
)

@Serializable
data class SessionDetailResponse(
    val id: String,
    val title: String = "Диалог",
    val mode: String = "assistant",
    val messages: List<ChatMessageDto> = emptyList(),
    @SerialName("sampling_params") val samplingParams: Map<String, JsonElement> = emptyMap(),
    @SerialName("character_data") val characterData: JsonObject? = null,
    @SerialName("scene_background_url") val sceneBackgroundUrl: String? = null,
)

@Serializable
data class CreateSessionRequest(
    val mode: String = "assistant",
    val title: String? = null,
    @SerialName("character_id") val characterId: String? = null,
)

@Serializable
data class UpdateSessionRequest(
    val title: String? = null,
    @SerialName("sampling_params") val samplingParams: Map<String, JsonElement>? = null,
)

@Serializable
data class SessionMutationResponse(
    val success: Boolean = false,
    @SerialName("session_id") val sessionId: String = "",
    val message: String = "",
)

@Serializable
data class SendMessageRequest(
    @SerialName("session_id") val sessionId: String,
    val text: String,
    val mode: String,
    @SerialName("client_source") val clientSource: String = "mobile",
    @SerialName("request_id") val requestId: String? = null,
    @SerialName("voice_mode") val voiceMode: Boolean = false,
    @SerialName("document_ids") val documentIds: List<String>? = null,
)

@Serializable
data class DocumentUploadResponse(
    @SerialName("document_id") val documentId: String,
    val filename: String,
    val extension: String = "",
    val summary: String = "",
    @SerialName("is_truncated") val isTruncated: Boolean = false,
    @SerialName("size_kb") val sizeKb: Float = 0f,
    @SerialName("page_count") val pageCount: Int? = null,
)

@Serializable
data class RegenerateRequest(
    @SerialName("session_id") val sessionId: String,
    val mode: String? = null,
    @SerialName("client_source") val clientSource: String = "mobile",
    @SerialName("request_id") val requestId: String? = null,
    @SerialName("voice_mode") val voiceMode: Boolean = false,
)

@Serializable
data class ChatAbortRequest(
    @SerialName("session_id") val sessionId: String? = null,
    @SerialName("request_id") val requestId: String? = null,
)

@Serializable
data class ChatAbortResponse(
    val success: Boolean = false,
    val aborted: Boolean = false,
    @SerialName("session_id") val sessionId: String? = null,
    @SerialName("request_id") val requestId: String? = null,
)

@Serializable
data class CharacterSummaryDto(
    val id: String,
    val name: String,
    @SerialName("avatar_url") val avatarUrl: String,
    val archetype: String = "Персонаж",
    val author: String? = null,
    val description: String? = null,
    val personality: String? = null,
    val scenario: String? = null,
    @SerialName("first_mes") val firstMes: String? = null,
    val tags: List<String> = emptyList(),
)

@Serializable
data class GenerateArtRequest(
    @SerialName("session_id") val sessionId: String,
    val prompt: String? = "",
    @SerialName("negative_prompt") val negativePrompt: String? = "",
    @SerialName("aspect_ratio") val aspectRatio: String = "portrait",
    @SerialName("model_id") val modelId: String? = null,
    @SerialName("character_id") val characterId: String? = null,
    val text: String? = null,
    @SerialName("async_mode") val asyncMode: Boolean = true,
    @SerialName("request_id") val requestId: String? = null,
    @SerialName("message_id") val messageId: String? = null,
)

@Serializable
data class GenerateArtResponse(
    val success: Boolean = false,
    @SerialName("image_url") val imageUrl: String? = null,
    @SerialName("image_path") val imagePath: String? = null,
    val error: String? = null,
    @SerialName("task_id") val taskId: String? = null,
    @SerialName("request_id") val requestId: String? = null,
    val status: String? = null,
)

@Serializable
data class ArtTaskStatusResponse(
    @SerialName("task_id") val taskId: String,
    @SerialName("request_id") val requestId: String? = null,
    @SerialName("session_id") val sessionId: String? = null,
    val status: String = "unknown",
    @SerialName("image_url") val imageUrl: String? = null,
    @SerialName("image_path") val imagePath: String? = null,
    val error: String? = null,
)

@Serializable
data class ArtProgressResponse(
    @SerialName("is_generating") val isGenerating: Boolean = false,
    val progress: Float = 0f,
    val step: Int = 0,
    @SerialName("total_steps") val totalSteps: Int = 0,
    @SerialName("eta_relative") val etaRelative: Float = 0f,
    @SerialName("stage_name") val stageName: String? = null,
)

@Serializable
data class ArtGalleryItemDto(
    val id: String,
    val filename: String,
    val url: String,
    val path: String = "",
    @SerialName("session_id") val sessionId: String? = null,
    val timestamp: String? = null,
)

@Serializable
data class ArtGalleryResponse(
    val items: List<ArtGalleryItemDto> = emptyList(),
    val total: Int = 0,
)

@Serializable
data class SceneBackgroundResponse(
    val success: Boolean = false,
    @SerialName("image_url") val imageUrl: String? = null,
    @SerialName("image_path") val imagePath: String? = null,
    val location: String? = null,
    val error: String? = null,
)

@Serializable
data class VoiceTranscribeResponse(
    val text: String = "",
    val backend: String? = null,
)

@Serializable
data class VoiceAbortRequest(
    @SerialName("session_id") val sessionId: String? = null,
    @SerialName("client_source") val clientSource: String = "mobile",
)

@Serializable
data class VoiceSubStatusDto(
    val ready: Boolean = false,
    val status: String = "",
)

@Serializable
data class VoiceStatusResponse(
    val tts: VoiceSubStatusDto = VoiceSubStatusDto(),
    val asr: VoiceSubStatusDto = VoiceSubStatusDto(),
)

@Serializable
data class LLMModelsResponse(
    val models: List<String> = emptyList(),
    @SerialName("active_model") val activeModel: String? = null,
    @SerialName("loaded_model") val loadedModel: String? = null,
    val mode: String = "assistant",
)

@Serializable
data class SetLLMModelRequest(
    @SerialName("model_id") val modelId: String,
    val mode: String? = null,
    @SerialName("load_now") val loadNow: Boolean = false,
)

@Serializable
data class SetLLMModelResponse(
    val success: Boolean = false,
    @SerialName("active_model") val activeModel: String = "",
    val mode: String = "assistant",
    val message: String = "",
)

@Serializable
data class ArtModelItemDto(
    val id: String,
    val name: String,
    @SerialName("is_default") val isDefault: Boolean = false,
    val triggers: List<String> = emptyList(),
    val description: String? = null,
    val checkpoint: String? = null,
    @SerialName("is_active") val isActive: Boolean = false,
)

@Serializable
data class ArtModelsResponse(
    val models: List<ArtModelItemDto> = emptyList(),
    @SerialName("active_model_id") val activeModelId: String = "auto",
    @SerialName("active_model") val activeModel: String? = null,
)

@Serializable
data class SelectArtModelRequest(
    @SerialName("session_id") val sessionId: String? = null,
    @SerialName("model_id") val modelId: String,
)

@Serializable
data class SelectArtModelResponse(
    val success: Boolean = false,
    @SerialName("active_model_id") val activeModelId: String = "auto",
    @SerialName("active_model") val activeModel: String? = null,
)

sealed interface SseChatEvent {
    data class Thought(val chunk: String) : SseChatEvent
    data object ThoughtEnd : SseChatEvent
    data class Token(val chunk: String) : SseChatEvent
    data class Done(val text: String) : SseChatEvent
    data class RpgParsed(val rawJson: String) : SseChatEvent
    data class Status(val rawJson: String) : SseChatEvent
    data class ArtStarted(val rawJson: String) : SseChatEvent
    data class ArtError(val rawJson: String) : SseChatEvent
    data class TtsReady(val rawJson: String) : SseChatEvent
    data class Error(val message: String) : SseChatEvent
}

@Serializable
data class SavedCloudModelDto(
    val ref: String = "",
    @SerialName("model_id") val modelId: String = "",
    @SerialName("display_name") val displayName: String = "",
    val preset: String = "",
    @SerialName("base_url") val baseUrl: String = "",
    @SerialName("context_length") val contextLength: Int = 65536,
    @SerialName("is_free") val isFree: Boolean = false,
)

@Serializable
data class CloudApiSyncDto(
    val enabled: Boolean = false,
    val preset: String = "openrouter",
    @SerialName("base_url") val baseUrl: String = "https://openrouter.ai/api/v1",
    @SerialName("model_id") val modelId: String = "",
    @SerialName("active_model") val activeModel: String = "",
    @SerialName("model_display_name") val modelDisplayName: String = "",
    @SerialName("api_keys_by_preset") val apiKeysByPreset: Map<String, String> = emptyMap(),
    @SerialName("saved_models") val savedModels: List<SavedCloudModelDto> = emptyList(),
    @SerialName("context_length") val contextLength: Int = 65536,
)

@Serializable
data class CloudImageApiSyncDto(
    val enabled: Boolean = false,
    val preset: String = "cloudflare",
    val protocol: String = "cloudflare_workers_ai",
    @SerialName("base_url") val baseUrl: String = "",
    @SerialName("account_id") val accountId: String = "",
    @SerialName("api_keys_by_preset") val apiKeysByPreset: Map<String, String> = emptyMap(),
    @SerialName("model_id") val modelId: String = "@cf/black-forest-labs/flux-1-schnell",
    @SerialName("model_display_name") val modelDisplayName: String = "",
    @SerialName("default_aspect_ratio") val defaultAspectRatio: String = "auto",
    @SerialName("saved_models") val savedModels: List<SavedCloudModelDto> = emptyList(),
)

@Serializable
data class CloudSyncResponse(
    @SerialName("cloud_api") val cloudApi: CloudApiSyncDto = CloudApiSyncDto(),
    @SerialName("cloud_image_api") val cloudImageApi: CloudImageApiSyncDto = CloudImageApiSyncDto(),
    @SerialName("memory_summary") val memorySummary: String = "",
)

@Serializable
data class SyncSessionMessageDto(
    val id: String,
    val role: String,
    val content: String = "",
    val timestamp: String? = null,
    @SerialName("request_id") val requestId: String? = null,
    val thought: String? = null,
    @SerialName("image_base64") val imageBase64: String? = null,
    @SerialName("image_filename") val imageFilename: String? = null,
    @SerialName("generation_params") val generationParams: JsonObject? = null,
)

@Serializable
data class SyncSessionRequest(
    val title: String? = null,
    val mode: String = "assistant",
    @SerialName("model_id") val modelId: String? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
    @SerialName("character_id") val characterId: String? = null,
    val messages: List<SyncSessionMessageDto> = emptyList(),
)

@Serializable
data class SyncSessionResponse(
    val success: Boolean = false,
    @SerialName("session_id") val sessionId: String = "",
    @SerialName("merged_count") val mergedCount: Int = 0,
    @SerialName("added_count") val addedCount: Int = 0,
    val message: String = "",
    val messages: List<ChatMessageDto> = emptyList(),
)

data class SessionPushEvent(
    val id: String?,
    val event: String,
    val data: String,
)
