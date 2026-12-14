package com.neonroute.mobile.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class CloudConfigHelpersTest {
    @Test
    fun sanitizeApiKeyInput_stripsBearerQuotesAndWhitespace() {
        assertEquals(
            "sk-or-v1-abc123",
            CloudConfigHelpers.sanitizeApiKeyInput("  \"Bearer sk-or-v1-abc 123\n\"  ")
        )
        assertEquals(
            "cf_token_999",
            CloudConfigHelpers.sanitizeApiKeyInput("Authorization: Bearer cf_token_999\r\n")
        )
    }

    @Test
    fun extractCloudflareAccountId_parsesRawUrlAndRejectsPlaceholder() {
        val id = "c3ec61974ee61d0882377dcf9c0f8cef"
        assertEquals(
            id,
            CloudConfigHelpers.extractCloudflareAccountId(
                "https://dash.cloudflare.com/$id/ai/workers-ai/api-quick-start"
            )
        )
        assertEquals(id, CloudConfigHelpers.extractCloudflareAccountId(id.uppercase()))
        assertNull(
            CloudConfigHelpers.extractCloudflareAccountId(
                "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run"
            )
        )
    }

    @Test
    fun detectPresetAndCanonicalModelRef() {
        assertEquals("openrouter", CloudConfigHelpers.detectCloudPresetFromKey("Bearer sk-or-v1-xyz"))
        assertEquals("groq", CloudConfigHelpers.detectCloudPresetFromKey("gsk_abc123"))
        assertEquals("gemini", CloudConfigHelpers.detectCloudPresetFromKey("AIzaSyDummy"))
        assertNull(CloudConfigHelpers.detectCloudPresetFromKey("custom_token"))

        val ref = CloudConfigHelpers.makeCloudModelRef("Groq", "qwen/qwen3-32b")
        assertEquals("cloud::groq::qwen/qwen3-32b", ref)
        assertEquals("groq" to "qwen/qwen3-32b", CloudConfigHelpers.parseCloudModelRef(ref))
    }

    @Test
    fun resolveCloudflareDimensions_matchesDesktopSdxlBuckets() {
        assertEquals(1024 to 1024, CloudConfigHelpers.resolveCloudflareDimensions("1:1"))
        assertEquals(896 to 1152, CloudConfigHelpers.resolveCloudflareDimensions("3:4"))
        assertEquals(1152 to 896, CloudConfigHelpers.resolveCloudflareDimensions("4:3"))
        assertEquals(1344 to 768, CloudConfigHelpers.resolveCloudflareDimensions("16:9"))
        assertEquals(832 to 1216, CloudConfigHelpers.resolveCloudflareDimensions("9:16"))
    }
}
