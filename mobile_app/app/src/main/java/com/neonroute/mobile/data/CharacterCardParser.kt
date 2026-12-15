package com.neonroute.mobile.data

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.jsonObject
import java.io.ByteArrayOutputStream
import java.nio.charset.StandardCharsets
import java.time.Instant
import java.util.Base64
import java.util.UUID
import java.util.zip.Inflater

data class ParsedCharacterImport(
    val entry: CachedCharacterEntry,
    val avatarBytes: ByteArray?,
    val avatarExtension: String,
)

class CharacterImportException(message: String) : IllegalArgumentException(message)

object CharacterCardParser {
    private val json = Json {
        ignoreUnknownKeys = true
    }

    private val PNG_SIGNATURE = byteArrayOf(
        0x89.toByte(), 0x50, 0x4E, 0x47,
        0x0D, 0x0A, 0x1A, 0x0A,
    )

    private val GENERIC_STEMS = setOf(
        "exported", "character_exported", "card", "exported.json", "character",
    )

    fun parseBytes(
        bytes: ByteArray,
        filename: String? = null,
        existingIds: Set<String> = emptySet(),
        nowIso: String = Instant.now().toString(),
    ): ParsedCharacterImport {
        if (bytes.isEmpty()) {
            throw CharacterImportException("Выбранный файл пуст")
        }

        val cleanName = filename.orEmpty().trim()
        val stem = cleanName.substringAfterLast('/').substringAfterLast('\\')
            .substringBeforeLast('.', "")
            .trim()
        val ext = cleanName.substringAfterLast('.', "").lowercase()
        val isPng = bytes.size >= PNG_SIGNATURE.size &&
            PNG_SIGNATURE.indices.all { i -> bytes[i] == PNG_SIGNATURE[i] }

        val (rootObj, embeddedAvatarBytes, embeddedExt) = if (isPng) {
            val rawMeta = extractCharaMetadataFromPng(bytes)
                ?: throw CharacterImportException("В PNG-файле не найдены метаданные карточки (tEXt/iTXt «chara»)")
            val jsonStr = decodeCharaPayloadToJson(rawMeta)
            val parsedObj = parseJsonObject(jsonStr)
            Triple(parsedObj, bytes, "png")
        } else if (ext == "json" || bytes.firstOrNullNonWhitespace() == '{'.code.toByte()) {
            val text = bytes.toString(StandardCharsets.UTF_8)
                .removePrefix("\uFEFF")
                .trim()
            val parsedObj = parseJsonObject(text)
            val embedded = extractEmbeddedJsonAvatar(parsedObj)
            Triple(parsedObj, embedded?.first, embedded?.second ?: "png")
        } else {
            throw CharacterImportException("Поддерживаются только карточки .json и .png")
        }

        val entry = buildCharacterEntry(
            rawData = rootObj,
            filenameStem = stem,
            existingIds = existingIds,
            nowIso = nowIso,
        )
        return ParsedCharacterImport(
            entry = entry,
            avatarBytes = embeddedAvatarBytes,
            avatarExtension = embeddedExt,
        )
    }

    private fun ByteArray.firstOrNullNonWhitespace(): Byte? {
        for (b in this) {
            val c = b.toInt() and 0xFF
            if (c != 0x20 && c != 0x09 && c != 0x0A && c != 0x0D && c != 0xEF && c != 0xBB && c != 0xBF) {
                return b
            }
        }
        return null
    }

    private fun parseJsonObject(rawJson: String): JsonObject {
        return runCatching {
            json.parseToJsonElement(rawJson).jsonObject
        }.getOrElse { exc ->
            throw CharacterImportException("Некорректный JSON карточки: ${exc.message ?: "ошибка формата"}")
        }
    }

    private fun decodeCharaPayloadToJson(rawMeta: String): String {
        val trimmed = rawMeta.trim()
        if (trimmed.startsWith("{")) return trimmed
        val normalizedB64 = trimmed
            .replace("\r", "")
            .replace("\n", "")
            .trim()
        val decoded = runCatching {
            val bytes = Base64.getDecoder().decode(normalizedB64)
            String(bytes, StandardCharsets.UTF_8)
        }.getOrNull()?.trim()

        if (!decoded.isNullOrEmpty() && decoded.startsWith("{")) {
            return decoded
        }
        throw CharacterImportException("Повреждённые base64-метаданные «chara» в PNG")
    }

    internal fun extractCharaMetadataFromPng(bytes: ByteArray): String? {
        if (bytes.size < PNG_SIGNATURE.size + 12) return null
        if (!PNG_SIGNATURE.indices.all { i -> bytes[i] == PNG_SIGNATURE[i] }) return null

        var pos = PNG_SIGNATURE.size
        var charaValue: String? = null
        var ccv3Value: String? = null

        while (pos + 12 <= bytes.size) {
            val length = ((bytes[pos].toInt() and 0xFF) shl 24) or
                ((bytes[pos + 1].toInt() and 0xFF) shl 16) or
                ((bytes[pos + 2].toInt() and 0xFF) shl 8) or
                (bytes[pos + 3].toInt() and 0xFF)
            if (length < 0 || pos + 12L + length > bytes.size.toLong()) break

            val chunkType = String(bytes, pos + 4, 4, StandardCharsets.US_ASCII)
            val dataStart = pos + 8
            val dataEnd = dataStart + length

            when (chunkType) {
                "tEXt" -> parseTextChunk(bytes, dataStart, dataEnd)?.let { (k, v) ->
                    when {
                        k.equals("chara", ignoreCase = true) -> charaValue = v
                        k.equals("ccv3", ignoreCase = true) -> ccv3Value = v
                    }
                }
                "zTXt" -> parseZtxtChunk(bytes, dataStart, dataEnd)?.let { (k, v) ->
                    when {
                        k.equals("chara", ignoreCase = true) -> charaValue = v
                        k.equals("ccv3", ignoreCase = true) -> ccv3Value = v
                    }
                }
                "iTXt" -> parseItxtChunk(bytes, dataStart, dataEnd)?.let { (k, v) ->
                    when {
                        k.equals("chara", ignoreCase = true) -> charaValue = v
                        k.equals("ccv3", ignoreCase = true) -> ccv3Value = v
                    }
                }
                "IEND" -> break
            }

            pos = dataEnd + 4
        }

        return charaValue ?: ccv3Value
    }

    private fun parseTextChunk(bytes: ByteArray, start: Int, end: Int): Pair<String, String>? {
        val sep = indexOfZero(bytes, start, end)
        if (sep < 0 || sep + 1 >= end) return null
        val key = String(bytes, start, sep - start, StandardCharsets.ISO_8859_1)
        val value = String(bytes, sep + 1, end - (sep + 1), StandardCharsets.ISO_8859_1)
        return key to value
    }

    private fun parseZtxtChunk(bytes: ByteArray, start: Int, end: Int): Pair<String, String>? {
        val sep = indexOfZero(bytes, start, end)
        if (sep < 0 || sep + 2 > end) return null
        val key = String(bytes, start, sep - start, StandardCharsets.ISO_8859_1)
        val compressionMethod = bytes[sep + 1].toInt() and 0xFF
        if (compressionMethod != 0) return null
        val inflated = inflateBytes(bytes, sep + 2, end - (sep + 2)) ?: return null
        return key to String(inflated, StandardCharsets.ISO_8859_1)
    }

    private fun parseItxtChunk(bytes: ByteArray, start: Int, end: Int): Pair<String, String>? {
        val keyEnd = indexOfZero(bytes, start, end)
        if (keyEnd < 0 || keyEnd + 3 > end) return null
        val key = String(bytes, start, keyEnd - start, StandardCharsets.ISO_8859_1)
        val compressionFlag = bytes[keyEnd + 1].toInt() and 0xFF
        val compressionMethod = bytes[keyEnd + 2].toInt() and 0xFF

        val langEnd = indexOfZero(bytes, keyEnd + 3, end)
        if (langEnd < 0) return null
        val transKeyEnd = indexOfZero(bytes, langEnd + 1, end)
        if (transKeyEnd < 0 || transKeyEnd + 1 > end) return null

        val textStart = transKeyEnd + 1
        val rawTextBytes = if (compressionFlag == 1) {
            if (compressionMethod != 0) return null
            inflateBytes(bytes, textStart, end - textStart) ?: return null
        } else {
            bytes.copyOfRange(textStart, end)
        }
        return key to String(rawTextBytes, StandardCharsets.UTF_8)
    }

    private fun indexOfZero(bytes: ByteArray, start: Int, end: Int): Int {
        for (i in start until end) {
            if (bytes[i] == 0.toByte()) return i
        }
        return -1
    }

    private fun inflateBytes(bytes: ByteArray, offset: Int, length: Int): ByteArray? {
        if (length <= 0) return ByteArray(0)
        val inflater = Inflater()
        return try {
            inflater.setInput(bytes, offset, length)
            val out = ByteArrayOutputStream()
            val buf = ByteArray(4096)
            while (!inflater.finished()) {
                val count = inflater.inflate(buf)
                if (count == 0) {
                    if (inflater.needsInput() || inflater.needsDictionary()) break
                } else {
                    out.write(buf, 0, count)
                    if (out.size() > 16 * 1024 * 1024) break
                }
            }
            out.toByteArray()
        } catch (_: Exception) {
            null
        } finally {
            inflater.end()
        }
    }

    private fun buildCharacterEntry(
        rawData: JsonObject,
        filenameStem: String,
        existingIds: Set<String>,
        nowIso: String,
    ): CachedCharacterEntry {
        val candidates = mutableListOf(rawData)
        var target = rawData
        (target["data"] as? JsonObject)?.let {
            target = it
            candidates += it
        }
        (target["character"] as? JsonObject)?.let {
            target = it
            candidates += it
        } ?: (target["definition"] as? JsonObject)?.let {
            target = it
            candidates += it
        }
        (target["definition"] as? JsonObject)?.let { def ->
            if (def !in candidates) {
                target = def
                candidates += def
            }
        }

        fun getField(vararg keys: String): String {
            val allScopes = listOf(target) + candidates.asReversed() + listOf(rawData)
            for (key in keys) {
                for (scope in allScopes) {
                    val prim = scope[key] as? JsonPrimitive ?: continue
                    if (prim.isString) {
                        val v = prim.content.trim()
                        if (v.isNotEmpty()) return v
                    }
                }
            }
            return ""
        }

        fun getStringList(vararg keys: String): List<String> {
            val allScopes = listOf(target) + candidates.asReversed() + listOf(rawData)
            for (key in keys) {
                for (scope in allScopes) {
                    val arr = scope[key] as? JsonArray ?: continue
                    if (arr.isNotEmpty()) {
                        return arr.mapNotNull { el ->
                            (el as? JsonPrimitive)?.content?.trim()?.takeIf { it.isNotEmpty() }
                        }
                    }
                }
            }
            return emptyList()
        }

        fun getIsMale(): Boolean? {
            val allScopes = listOf(target) + candidates.asReversed() + listOf(rawData)
            for (scope in allScopes) {
                val nr = (scope["extensions"] as? JsonObject)?.get("neonroute") as? JsonObject
                (nr?.get("is_male") as? JsonPrimitive)?.booleanOrNull?.let { return it }
                (scope["is_male"] as? JsonPrimitive)?.booleanOrNull?.let { return it }
            }
            return null
        }

        val hasEntries = candidates.any { scope ->
            when (val ent = scope["entries"]) {
                is JsonObject -> ent.isNotEmpty()
                is JsonArray -> ent.isNotEmpty()
                else -> false
            }
        }
        val rawCardName = getField("name", "char_name")
        val description = getField("description_ru").ifBlank {
            getField("description", "char_persona", "persona")
        }
        val personality = getField("personality_ru").ifBlank {
            getField("personality", "char_persona", "persona")
        }
        val scenario = getField("scenario_ru").ifBlank {
            getField("scenario", "world_scenario", "situation", "context")
        }
        val altGreetings = getStringList("alternate_greetings_ru", "alternate_greetings", "alt_greetings")
        val firstMes = getField("first_mes_ru").ifBlank {
            getField("first_mes", "greeting", "first_message", "char_greeting", "initial_message")
        }.ifBlank { altGreetings.firstOrNull().orEmpty() }
        val mesExample = getField("mes_example_ru").ifBlank {
            getField("mes_example", "example_dialogue", "examples", "mes_examples")
        }

        if (hasEntries && firstMes.isBlank() && personality.isBlank() && rawCardName.isBlank()) {
            throw CharacterImportException("Файл содержит лорбук/World Info без карточки персонажа")
        }

        val resolvedName = rawCardName.ifBlank {
            if (filenameStem.isNotBlank() && filenameStem.lowercase() !in GENERIC_STEMS) {
                filenameStem.replace('_', ' ')
                    .split(Regex("\\s+"))
                    .filter { it.isNotEmpty() }
                    .joinToString(" ") { w ->
                        w.replaceFirstChar { ch -> ch.uppercaseChar() }
                    }
            } else {
                ""
            }
        }

        if (resolvedName.isBlank() && description.isBlank() && personality.isBlank() && firstMes.isBlank()) {
            throw CharacterImportException("JSON не похож на карточку персонажа")
        }

        val finalName = resolvedName.ifBlank { "Новый персонаж" }
        val explicitId = getField("id")
        val baseSlug = explicitId.ifBlank { filenameStem.ifBlank { finalName } }
            .replace(Regex("[^a-zA-Z0-9_-]"), "_")
            .trim('_')
            .take(32)
            .ifBlank { "char" }
        val uniqueId = if (explicitId.isNotBlank() && baseSlug !in existingIds && baseSlug.length >= 3 && baseSlug != "char") {
            baseSlug
        } else {
            "${baseSlug.take(22)}_${UUID.randomUUID().toString().take(6)}"
        }

        val visualDna = getField("visual_dna").ifBlank { null }
        val sceneryDna = getField("scenery_dna").ifBlank { null }
        val systemPrompt = getField("system_prompt", "post_history_instructions").ifBlank { null }
        val author = getField("creator_notes", "creatorcomment", "creator").ifBlank { null }
        val tags = getStringList("tags")

        return CachedCharacterEntry(
            id = uniqueId,
            name = finalName,
            avatarUrl = "/media/character-avatar/$uniqueId",
            localAvatarPath = null,
            archetype = "Персонаж",
            author = author,
            description = description.ifBlank { "Персонаж для ролевого диалога" },
            personality = personality.ifBlank { null },
            scenario = scenario.ifBlank { null },
            firstMes = firstMes.ifBlank { null },
            mesExample = mesExample.ifBlank { null },
            visualDna = visualDna,
            sceneryDna = sceneryDna,
            systemPrompt = systemPrompt,
            isMale = getIsMale(),
            tags = tags,
            updatedAt = nowIso,
            baseUpdatedAt = null,
            pendingSync = true,
            deleted = false,
        )
    }

    private fun extractEmbeddedJsonAvatar(rawData: JsonObject): Pair<ByteArray, String>? {
        val candidates = mutableListOf(rawData)
        (rawData["data"] as? JsonObject)?.let { candidates += it }
        for (scope in candidates.asReversed()) {
            for (key in listOf("avatar", "image")) {
                val prim = scope[key] as? JsonPrimitive ?: continue
                if (!prim.isString) continue
                val raw = prim.content.trim()
                if (raw.length <= 100) continue
                val cleanB64 = if ("," in raw && raw.startsWith("data:", ignoreCase = true)) {
                    raw.substringAfter(",")
                } else {
                    raw
                }.replace("\r", "").replace("\n", "").trim()
                val decoded = runCatching { Base64.getDecoder().decode(cleanB64) }.getOrNull() ?: continue
                if (decoded.size < 16 || decoded.size > 10 * 1024 * 1024) continue
                val ext = when {
                    decoded.size >= 3 && decoded[0] == 0xFF.toByte() && decoded[1] == 0xD8.toByte() && decoded[2] == 0xFF.toByte() -> "jpg"
                    decoded.size >= 12 &&
                        decoded[0] == 'R'.code.toByte() && decoded[1] == 'I'.code.toByte() &&
                        decoded[2] == 'F'.code.toByte() && decoded[3] == 'F'.code.toByte() &&
                        decoded[8] == 'W'.code.toByte() && decoded[9] == 'E'.code.toByte() &&
                        decoded[10] == 'B'.code.toByte() && decoded[11] == 'P'.code.toByte() -> "webp"
                    decoded.size >= 8 && PNG_SIGNATURE.indices.all { i -> decoded[i] == PNG_SIGNATURE[i] } -> "png"
                    else -> continue
                }
                return decoded to ext
            }
        }
        return null
    }
}
