package com.neonroute.mobile.data

import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CloudDirectAndSyncModelsTest {
    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

    @Test
    fun buildSystemPrompt_assistantIncludesUserNameBioMemoryAndKeepsElaria() {
        val client = CloudDirectClient()
        val prompt = client.buildSystemPrompt(
            mode = "assistant",
            memorySummary = "Работает над проектом NeonRoute",
            userName = "Алексей",
            userBio = "Разработчик Kotlin и Python",
        )

        assertTrue(prompt.contains("Элария"))
        assertTrue(prompt.contains("<UserInfo>"))
        assertTrue(prompt.contains("Имя: Алексей"))
        assertTrue(prompt.contains("О себе: Разработчик Kotlin и Python"))
        assertTrue(prompt.contains("<UserMemory>"))
        assertTrue(prompt.contains("NeonRoute"))
    }

    @Test
    fun buildSystemPrompt_roleplayIncludesActivePersonaAndCharacterCard() {
        val client = CloudDirectClient()
        val persona = CachedUserPersona(
            id = "persona_1",
            name = "Дэниэл",
            gender = "male",
            personality = "Хладнокровный следопыт",
            backstory = "Бывший капитан стражи",
            visualDna = "1man, dark hair",
            outfit = "leather coat",
        )
        val card = CharacterSummaryDto(
            id = "aria",
            name = "Ария",
            avatarUrl = "/media/character-avatar/aria",
            description = "Воительница из таверны",
            personality = "Смелая и прямолинейная",
            scenario = "Встреча у очага",
        )

        val prompt = client.buildSystemPrompt(
            mode = "roleplay",
            memorySummary = "Не должно попадать в РП",
            activePersona = persona,
            characterCard = card,
        )

        assertTrue(prompt.contains("Ария"))
        assertTrue(prompt.contains("<CharacterCard>"))
        assertTrue(prompt.contains("<PlayerCharacter>"))
        assertTrue(prompt.contains("Имя протагониста: Дэниэл"))
        assertTrue(prompt.contains("Пол: Мужской"))
        assertTrue(prompt.contains("Характер: Хладнокровный следопыт"))
        assertTrue(prompt.contains("Внешность (Visual DNA): 1man, dark hair"))
        assertFalse(prompt.contains("<UserMemory>"))
    }

    @Test
    fun offlineCacheSnapshot_roundtripsProfilePersonasAndPendingCharacters() {
        val snap = OfflineCacheSnapshot(
            activeChatMode = "roleplay",
            assistantUser = CachedAssistantUser(
                name = "Шеф",
                bio = "Локальный тест",
                pendingSync = true,
            ),
            rpPersonas = listOf(
                CachedUserPersona(
                    id = "persona_mob",
                    name = "Рейн",
                    gender = "female",
                    visualDna = "1girl, silver hair",
                    pendingSync = true,
                )
            ),
            activePersonaId = "persona_mob",
            characters = listOf(
                CachedCharacterEntry(
                    id = "char_local",
                    name = "Каэль",
                    visualDna = "1man, visor",
                    isMale = true,
                    pendingSync = true,
                )
            ),
        )

        val encoded = json.encodeToString(snap)
        val decoded = json.decodeFromString<OfflineCacheSnapshot>(encoded)

        assertEquals("roleplay", decoded.activeChatMode)
        assertEquals("Шеф", decoded.assistantUser.name)
        assertTrue(decoded.assistantUser.pendingSync)
        assertEquals("Рейн", decoded.rpPersonas.single().name)
        assertEquals("Каэль", decoded.characters.single().name)
        assertEquals(true, decoded.characters.single().toSummaryDto().isMale)
    }
}
