package com.neonroute.mobile.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.AutoAwesome
import androidx.compose.material.icons.rounded.Code
import androidx.compose.material.icons.rounded.TheaterComedy
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import com.neonroute.mobile.ui.theme.NeonPalette

fun sessionModeLabel(mode: String?): String = when (mode?.lowercase()) {
    "roleplay" -> "Ролевая игра"
    "engineer" -> "Инженер"
    else -> "Ассистент"
}

fun sessionModeColor(mode: String?): Color = when (mode?.lowercase()) {
    "roleplay" -> NeonPalette.AccentRose
    "engineer" -> NeonPalette.AccentAmber
    else -> NeonPalette.AccentCyan
}

/**
 * Единый компонент аватара сессии поверх серверного SSOT-эндпоинта `/media/avatar/{sessionId}`
 * с Compose-фоллбэком (инициалы или иконка режима) при ошибке загрузки или SVG-ответе.
 */
@Composable
fun SessionAvatar(
    sessionId: String?,
    title: String,
    mode: String?,
    resolveMediaUrl: (String?) -> String?,
    modifier: Modifier = Modifier,
    shape: Shape = CircleShape,
) {
    val avatarUrl = remember(sessionId, resolveMediaUrl) {
        sessionId?.takeIf { it.isNotBlank() }?.let { resolveMediaUrl("/media/avatar/$it") }
    }
    var loadFailed by remember(avatarUrl) { mutableStateOf(false) }
    val accent = sessionModeColor(mode)

    Box(
        modifier = modifier
            .clip(shape)
            .background(
                Brush.radialGradient(
                    colors = listOf(
                        accent.copy(alpha = 0.28f),
                        NeonPalette.SurfaceElevated,
                    ),
                ),
            ),
        contentAlignment = Alignment.Center,
    ) {
        if (!avatarUrl.isNullOrBlank() && !loadFailed) {
            AsyncImage(
                model = avatarUrl,
                contentDescription = title,
                contentScale = ContentScale.Crop,
                onError = { loadFailed = true },
                modifier = Modifier.fillMaxSize(),
            )
        } else {
            val initials = remember(title) {
                title.trim()
                    .split(Regex("\\s+"))
                    .filter { it.isNotEmpty() }
                    .take(2)
                    .joinToString("") { it.first().uppercaseChar().toString() }
            }
            if (initials.isNotEmpty()) {
                Text(
                    text = initials,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    color = accent,
                )
            } else {
                Icon(
                    imageVector = when (mode?.lowercase()) {
                        "roleplay" -> Icons.Rounded.TheaterComedy
                        "engineer" -> Icons.Rounded.Code
                        else -> Icons.Rounded.AutoAwesome
                    },
                    contentDescription = title,
                    tint = accent,
                    modifier = Modifier.size(22.dp),
                )
            }
        }
    }
}
