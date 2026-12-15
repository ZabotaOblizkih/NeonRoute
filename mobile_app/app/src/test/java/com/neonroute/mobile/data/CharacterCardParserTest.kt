package com.neonroute.mobile.data

import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.charset.StandardCharsets
import java.util.Base64
import java.util.zip.CRC32

class CharacterCardParserTest {
    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

    @Test
    fun parseBytes_jsonV2Card_extractsFieldsAndMarksPendingSync() {
        val rawJson = """
            {
              "spec": "chara_card_v2",
              "spec_version": "2.0",
              "data": {
                "name": "Лира Нова",
                "description": "Навигатор космического рейдера",
                "personality": "Саркастичная, но верная",
                "scenario": "Аварийная посадка на орбитальной станции",
                "first_mes": "*Она поправляет визор.* Ну и куда нас занесло на этот раз?",
                "visual_dna": "1girl, neon visor, silver hair",
                "scenery_dna": "sci-fi station, dark corridor",
                "creator_notes": "ZabotaOblizkih",
                "tags": ["sci-fi", "neon"],
                "extensions": {
                  "neonroute": {
                    "is_male": false
                  }
                }
              }
            }
        """.trimIndent()

        val result = CharacterCardParser.parseBytes(
            bytes = rawJson.toByteArray(StandardCharsets.UTF_8),
            filename = "lyra_nova.json",
            nowIso = "2026-12-15T06:50:00Z",
        )

        assertEquals("Лира Нова", result.entry.name)
        assertEquals("Навигатор космического рейдера", result.entry.description)
        assertEquals("Саркастичная, но верная", result.entry.personality)
        assertEquals("Аварийная посадка на орбитальной станции", result.entry.scenario)
        assertEquals("1girl, neon visor, silver hair", result.entry.visualDna)
        assertEquals("sci-fi station, dark corridor", result.entry.sceneryDna)
        assertEquals("ZabotaOblizkih", result.entry.author)
        assertEquals(false, result.entry.isMale)
        assertEquals(listOf("sci-fi", "neon"), result.entry.tags)
        assertTrue(result.entry.pendingSync)
        assertEquals("2026-12-15T06:50:00Z", result.entry.updatedAt)
        assertEquals(null, result.avatarBytes)
    }

    @Test
    fun parseBytes_pngWithCharaTextChunk_extractsCardAndPreservesPngAvatar() {
        val cardJson = """
            {
              "spec": "chara_card_v2",
              "data": {
                "name": "Каэл",
                "description": "Кибер-следопыт",
                "first_mes": "След ещё тёплый.",
                "tags": ["cyberpunk"]
              }
            }
        """.trimIndent()
        val encodedMeta = Base64.getEncoder().encodeToString(cardJson.toByteArray(StandardCharsets.UTF_8))
        val pngBytes = buildMinimalPngWithChunk(
            chunkType = "tEXt",
            chunkData = "chara\u0000$encodedMeta".toByteArray(StandardCharsets.ISO_8859_1),
        )

        val result = CharacterCardParser.parseBytes(
            bytes = pngBytes,
            filename = "kael_card.png",
        )

        assertEquals("Каэл", result.entry.name)
        assertEquals("Кибер-следопыт", result.entry.description)
        assertEquals("След ещё тёплый.", result.entry.firstMes)
        assertTrue(result.entry.pendingSync)
        assertEquals("png", result.avatarExtension)
        assertNotNull(result.avatarBytes)
        assertArrayEquals(pngBytes, result.avatarBytes)
    }

    @Test
    fun parseBytes_pngWithItxtChunk_extractsUtf8Card() {
        val cardJson = """{"name":"Рейна","description":"Медик отряда","first_mes":"Держись!"}"""
        val encodedMeta = Base64.getEncoder().encodeToString(cardJson.toByteArray(StandardCharsets.UTF_8))
        val itxtPayload = ByteArrayOutputStream().apply {
            write("chara".toByteArray(StandardCharsets.ISO_8859_1))
            write(0)
            write(0) // compression flag
            write(0) // compression method
            write(0) // language tag terminator
            write(0) // translated keyword terminator
            write(encodedMeta.toByteArray(StandardCharsets.UTF_8))
        }.toByteArray()
        val pngBytes = buildMinimalPngWithChunk("iTXt", itxtPayload)

        val result = CharacterCardParser.parseBytes(bytes = pngBytes, filename = "reyna.png")

        assertEquals("Рейна", result.entry.name)
        assertEquals("Медик отряда", result.entry.description)
        assertEquals("png", result.avatarExtension)
    }

    @Test(expected = CharacterImportException::class)
    fun parseBytes_pngWithoutCharaChunk_throwsCharacterImportException() {
        val pngWithoutMeta = buildMinimalPngWithChunk(
            chunkType = "tEXt",
            chunkData = "Comment\u0000plain image".toByteArray(StandardCharsets.ISO_8859_1),
        )
        CharacterCardParser.parseBytes(pngWithoutMeta, "plain.png")
    }

    @Test
    fun offlineCacheSnapshot_persistsDeletedSessionIds() {
        val snap = OfflineCacheSnapshot(
            deletedSessionIds = listOf("sess_1", "sess_2"),
        )
        val raw = json.encodeToString(snap)
        val decoded = json.decodeFromString<OfflineCacheSnapshot>(raw)
        assertEquals(listOf("sess_1", "sess_2"), decoded.deletedSessionIds)
    }

    private fun buildMinimalPngWithChunk(chunkType: String, chunkData: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A))
        val ihdr = ByteBuffer.allocate(13)
            .putInt(1)
            .putInt(1)
            .put(8)
            .put(2)
            .put(0)
            .put(0)
            .put(0)
            .array()
        writeChunk(out, "IHDR", ihdr)
        writeChunk(out, chunkType, chunkData)
        writeChunk(out, "IEND", ByteArray(0))
        return out.toByteArray()
    }

    private fun writeChunk(out: ByteArrayOutputStream, type: String, data: ByteArray) {
        val lenBytes = ByteBuffer.allocate(4).putInt(data.size).array()
        val typeBytes = type.toByteArray(StandardCharsets.US_ASCII)
        val crc = CRC32().apply {
            update(typeBytes)
            update(data)
        }.value.toInt()
        val crcBytes = ByteBuffer.allocate(4).putInt(crc).array()
        out.write(lenBytes)
        out.write(typeBytes)
        out.write(data)
        out.write(crcBytes)
    }
}
