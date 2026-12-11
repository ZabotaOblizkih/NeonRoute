package com.neonroute.mobile.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.VolumeUp
import androidx.compose.material.icons.rounded.AutoAwesome
import androidx.compose.material.icons.rounded.ContentCopy
import androidx.compose.material.icons.rounded.DeleteOutline
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import com.neonroute.mobile.data.ChatMessageDto
import com.neonroute.mobile.ui.theme.NeonPalette

private sealed interface ContentSegment {
    data class Plain(val text: String) : ContentSegment
    data class Code(val lang: String, val code: String) : ContentSegment
}

private fun splitMarkdownCodeBlocks(raw: String): List<ContentSegment> {
    if (!raw.contains("```")) return listOf(ContentSegment.Plain(raw))
    val result = mutableListOf<ContentSegment>()
    val regex = Regex("```([a-zA-Z0-9_+-]*)\\n([\\s\\S]*?)```")
    var lastIdx = 0
    for (match in regex.findAll(raw)) {
        if (match.range.first > lastIdx) {
            val plain = raw.substring(lastIdx, match.range.first).trim()
            if (plain.isNotEmpty()) result.add(ContentSegment.Plain(plain))
        }
        result.add(
            ContentSegment.Code(
                lang = match.groupValues[1].ifBlank { "code" },
                code = match.groupValues[2].trimEnd(),
            )
        )
        lastIdx = match.range.last + 1
    }
    if (lastIdx < raw.length) {
        val tail = raw.substring(lastIdx).trim()
        if (tail.isNotEmpty()) result.add(ContentSegment.Plain(tail))
    }
    return if (result.isEmpty()) listOf(ContentSegment.Plain(raw)) else result
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun MessageBubble(
    message: ChatMessageDto,
    isRoleplayMode: Boolean,
    isLastMessage: Boolean,
    isStreaming: Boolean = false,
    isThinking: Boolean = false,
    resolveMediaUrl: (String?) -> String?,
    onCopy: (String) -> Unit,
    onRegenerate: () -> Unit,
    onDeleteLast: () -> Unit,
    onGenerateSceneArt: (ChatMessageDto) -> Unit,
    onPlayAudio: (String) -> Unit,
    onImageClick: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val isUser = message.role == "user"
    var menuExpanded by remember { mutableStateOf(false) }

    val bubbleBg = if (isUser) NeonPalette.SurfaceElevated else NeonPalette.SurfaceGraphite
    val bubbleBorder = if (isUser) NeonPalette.AccentCyanMuted else NeonPalette.BorderSubtle
    val alignment = if (isUser) Alignment.End else Alignment.Start

    Column(
        modifier = modifier.fillMaxWidth(),
        horizontalAlignment = alignment,
    ) {
        Box {
            Surface(
                modifier = Modifier
                    .fillMaxWidth(0.92f)
                    .combinedClickable(
                        onClick = { if (!isUser) menuExpanded = true },
                        onLongClick = { menuExpanded = true },
                    ),
                shape = RoundedCornerShape(
                    topStart = 14.dp,
                    topEnd = 14.dp,
                    bottomStart = if (isUser) 14.dp else 4.dp,
                    bottomEnd = if (isUser) 4.dp else 14.dp,
                ),
                color = bubbleBg,
                border = BorderStroke(1.dp, bubbleBorder),
            ) {
                Column(modifier = Modifier.padding(12.dp)) {
                    if (!isUser && (!message.thought.isNullOrBlank() || isThinking)) {
                        ThoughtSpoiler(
                            thoughtText = message.thought.orEmpty(),
                            isThinking = isThinking,
                        )
                        Spacer(Modifier.height(8.dp))
                    }

                    if (!isUser && isLastMessage && isStreaming && message.content.isEmpty() && message.thought.isNullOrBlank()) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            modifier = Modifier.padding(vertical = 4.dp),
                        ) {
                            CircularProgressIndicator(
                                strokeWidth = 2.dp,
                                color = NeonPalette.AccentCyan,
                                modifier = Modifier.size(14.dp),
                            )
                            Text(
                                text = "Подготовка контекста / генерация...",
                                style = MaterialTheme.typography.bodySmall,
                                color = NeonPalette.TextSecondary,
                            )
                        }
                    }

                    val segments = remember(message.content) { splitMarkdownCodeBlocks(message.content) }
                    segments.forEachIndexed { idx, seg ->
                        when (seg) {
                            is ContentSegment.Plain -> {
                                Text(
                                    text = seg.text,
                                    style = MaterialTheme.typography.bodyLarge,
                                    color = NeonPalette.TextPrimary,
                                )
                            }
                            is ContentSegment.Code -> {
                                Surface(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(vertical = 4.dp),
                                    shape = RoundedCornerShape(8.dp),
                                    color = NeonPalette.SurfaceCode,
                                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                                ) {
                                    Column(modifier = Modifier.padding(10.dp)) {
                                        Row(
                                            modifier = Modifier.fillMaxWidth(),
                                            horizontalArrangement = Arrangement.SpaceBetween,
                                            verticalAlignment = Alignment.CenterVertically,
                                        ) {
                                            Text(
                                                text = seg.lang,
                                                style = MaterialTheme.typography.labelMedium,
                                                color = NeonPalette.AccentCyan,
                                            )
                                            TextButton(onClick = { onCopy(seg.code) }) {
                                                Text("Копировать", style = MaterialTheme.typography.labelMedium)
                                            }
                                        }
                                        Text(
                                            text = seg.code,
                                            fontFamily = FontFamily.Monospace,
                                            style = MaterialTheme.typography.bodySmall,
                                            color = NeonPalette.TextPrimary,
                                        )
                                    }
                                }
                            }
                        }
                        if (idx < segments.lastIndex) Spacer(Modifier.height(6.dp))
                    }

                    val fullImageUrl = resolveMediaUrl(message.imageUrl)
                    if (!fullImageUrl.isNullOrBlank()) {
                        Spacer(Modifier.height(8.dp))
                        AsyncImage(
                            model = fullImageUrl,
                            contentDescription = "Иллюстрация сцены",
                            contentScale = ContentScale.Crop,
                            modifier = Modifier
                                .fillMaxWidth()
                                .heightIn(min = 160.dp, max = 320.dp)
                                .clip(RoundedCornerShape(10.dp))
                                .combinedClickable(
                                    onClick = { onImageClick(fullImageUrl) },
                                    onLongClick = { menuExpanded = true },
                                ),
                        )
                    }

                    val fullAudioUrl = resolveMediaUrl(message.audioUrl)
                    if (!isUser && (!fullAudioUrl.isNullOrBlank() || isRoleplayMode)) {
                        Spacer(Modifier.height(4.dp))
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            if (!fullAudioUrl.isNullOrBlank()) {
                                TextButton(onClick = { onPlayAudio(fullAudioUrl) }) {
                                    Icon(
                                        imageVector = Icons.AutoMirrored.Rounded.VolumeUp,
                                        contentDescription = null,
                                        tint = NeonPalette.AccentCyan,
                                        modifier = Modifier.size(16.dp),
                                    )
                                    Spacer(Modifier.width(4.dp))
                                    Text("Озвучить", color = NeonPalette.AccentCyan)
                                }
                            }
                            if (isRoleplayMode && !isStreaming) {
                                TextButton(onClick = { onGenerateSceneArt(message) }) {
                                    Icon(
                                        imageVector = Icons.Rounded.AutoAwesome,
                                        contentDescription = null,
                                        tint = NeonPalette.AccentRose,
                                        modifier = Modifier.size(16.dp),
                                    )
                                    Spacer(Modifier.width(4.dp))
                                    Text("Арт сцены", color = NeonPalette.AccentRose)
                                }
                            }
                        }
                    }
                }
            }

            DropdownMenu(
                expanded = menuExpanded,
                onDismissRequest = { menuExpanded = false },
            ) {
                DropdownMenuItem(
                    text = { Text("Копировать текст") },
                    leadingIcon = { Icon(Icons.Rounded.ContentCopy, contentDescription = null) },
                    onClick = {
                        menuExpanded = false
                        onCopy(message.content)
                    },
                )
                if (!isUser && isRoleplayMode) {
                    DropdownMenuItem(
                        text = { Text("Арт сцены") },
                        leadingIcon = {
                            Icon(
                                Icons.Rounded.AutoAwesome,
                                contentDescription = null,
                                tint = NeonPalette.AccentRose,
                            )
                        },
                        onClick = {
                            menuExpanded = false
                            onGenerateSceneArt(message)
                        },
                    )
                }
                if (!isUser && isLastMessage) {
                    DropdownMenuItem(
                        text = { Text("Перегенерировать") },
                        leadingIcon = { Icon(Icons.Rounded.Refresh, contentDescription = null) },
                        onClick = {
                            menuExpanded = false
                            onRegenerate()
                        },
                    )
                }
                if (isLastMessage) {
                    DropdownMenuItem(
                        text = { Text("Удалить последнее") },
                        leadingIcon = { Icon(Icons.Rounded.DeleteOutline, contentDescription = null) },
                        onClick = {
                            menuExpanded = false
                            onDeleteLast()
                        },
                    )
                }
            }
        }
    }
}
