package com.neonroute.mobile.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.VolumeUp
import androidx.compose.material.icons.rounded.AutoAwesome
import androidx.compose.material.icons.rounded.Check
import androidx.compose.material.icons.rounded.ContentCopy
import androidx.compose.material.icons.rounded.DeleteOutline
import androidx.compose.material.icons.rounded.Download
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Share
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil3.compose.AsyncImage
import com.mikepenz.markdown.m3.Markdown
import com.mikepenz.markdown.m3.markdownColor
import com.mikepenz.markdown.m3.markdownTypography
import com.neonroute.mobile.data.ChatMessageDto
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap
import kotlinx.coroutines.delay

private sealed interface ContentSegment {
    data class Plain(val text: String) : ContentSegment
    data class Code(val lang: String, val code: String) : ContentSegment
    data class Table(val headers: List<String>, val rows: List<List<String>>) : ContentSegment
}

private val TABLE_SEP_REGEX = Regex(
    "^\\|?\\s*:?-{1,}:?\\s*(?:\\|\\s*:?-{1,}:?\\s*)+\\|?$|^\\|\\s*:?-{1,}:?\\s*\\|?$"
)

private fun isTableRowLine(line: String): Boolean {
    val trimmed = line.trim()
    val clean = trimmed.replace("\\|", "")
    return trimmed.isNotEmpty() && clean.contains("|")
}

private fun splitRowCells(line: String): List<String> {
    var s = line.trim()
    if (s.startsWith("|")) s = s.substring(1)
    if (s.endsWith("|") && !s.endsWith("\\|")) s = s.dropLast(1)
    val token = "\u0000PIPE\u0000"
    return s.replace("\\|", token).split("|").map { it.replace(token, "|").trim() }
}

private fun splitPlainAndTables(raw: String): List<ContentSegment> {
    if (!raw.contains("|")) return listOf(ContentSegment.Plain(raw))
    val lines = raw.replace("\r\n", "\n").split("\n")
    val out = mutableListOf<ContentSegment>()
    val plainBuf = mutableListOf<String>()
    var i = 0
    while (i < lines.size) {
        val line = lines[i]
        val next = lines.getOrNull(i + 1)
        if (isTableRowLine(line) &&
            !TABLE_SEP_REGEX.matches(line.trim()) &&
            next != null &&
            TABLE_SEP_REGEX.matches(next.trim())
        ) {
            if (plainBuf.isNotEmpty()) {
                val p = plainBuf.joinToString("\n").trim()
                if (p.isNotEmpty()) out.add(ContentSegment.Plain(p))
                plainBuf.clear()
            }
            val headers = splitRowCells(line)
            val cols = headers.size.coerceAtLeast(1)
            val rows = mutableListOf<List<String>>()
            i += 2
            while (i < lines.size && isTableRowLine(lines[i]) && !TABLE_SEP_REGEX.matches(lines[i].trim())) {
                val cells = splitRowCells(lines[i]).toMutableList()
                while (cells.size < cols) cells.add("")
                rows.add(cells.take(cols))
                i++
            }
            out.add(ContentSegment.Table(headers = headers, rows = rows))
        } else {
            plainBuf.add(line)
            i++
        }
    }
    if (plainBuf.isNotEmpty()) {
        val p = plainBuf.joinToString("\n").trim()
        if (p.isNotEmpty()) out.add(ContentSegment.Plain(p))
    }
    return if (out.isEmpty()) listOf(ContentSegment.Plain(raw)) else out
}

private fun splitMarkdownCodeBlocks(raw: String): List<ContentSegment> {
    val normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    if (!normalized.contains("```")) return splitPlainAndTables(normalized)
    val result = mutableListOf<ContentSegment>()
    val regex = Regex("```([^\\n`]*)\\n([\\s\\S]*?)(?:```|$)")
    var lastIdx = 0
    for (match in regex.findAll(normalized)) {
        if (match.range.first > lastIdx) {
            val plain = normalized.substring(lastIdx, match.range.first).trim()
            if (plain.isNotEmpty()) result.addAll(splitPlainAndTables(plain))
        }
        result.add(
            ContentSegment.Code(
                lang = match.groupValues[1].trim().ifBlank { "code" },
                code = match.groupValues[2].trimEnd('\n'),
            )
        )
        lastIdx = match.range.last + 1
    }
    if (lastIdx < normalized.length) {
        val tail = normalized.substring(lastIdx).trim()
        if (tail.isNotEmpty()) result.addAll(splitPlainAndTables(tail))
    }
    return if (result.isEmpty()) splitPlainAndTables(normalized) else result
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
    onSelectChoice: (String) -> Unit = {},
    onPlayAudio: (String) -> Unit,
    onImageClick: (String) -> Unit,
    onDownloadImage: (String) -> Unit = {},
    onShareImage: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val isUser = message.role == "user"
    var menuExpanded by remember { mutableStateOf(false) }
    var imageMenuExpanded by remember { mutableStateOf(false) }
    val hapticTap = rememberHapticTap()
    val displayText = remember(message.content, message.cleanContent, isRoleplayMode) {
        if (isRoleplayMode && !message.cleanContent.isNullOrBlank()) {
            message.cleanContent
        } else {
            message.content
        }
    }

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
                        onClick = {
                            if (!isUser) {
                                hapticTap()
                                menuExpanded = true
                            }
                        },
                        onLongClick = {
                            hapticTap()
                            menuExpanded = true
                        },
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

                    val segments = remember(displayText) { splitMarkdownCodeBlocks(displayText) }
                    segments.forEachIndexed { idx, seg ->
                        when (seg) {
                            is ContentSegment.Plain -> {
                                Markdown(
                                    content = seg.text,
                                    colors = markdownColor(
                                        text = NeonPalette.TextPrimary,
                                        codeText = NeonPalette.AccentCyan,
                                        codeBackground = NeonPalette.SurfaceCode,
                                        inlineCodeText = NeonPalette.AccentCyan,
                                        inlineCodeBackground = NeonPalette.SurfaceCode,
                                        dividerColor = NeonPalette.BorderSubtle,
                                        linkText = NeonPalette.AccentCyan,
                                    ),
                                    typography = markdownTypography(
                                        text = MaterialTheme.typography.bodyLarge,
                                        paragraph = MaterialTheme.typography.bodyLarge,
                                        code = MaterialTheme.typography.bodySmall.copy(
                                            fontFamily = FontFamily.Monospace,
                                            fontSize = 13.sp,
                                            lineHeight = 19.sp,
                                        ),
                                    ),
                                    modifier = Modifier.fillMaxWidth(),
                                )
                            }
                            is ContentSegment.Code -> {
                                var copied by remember(seg.code) { mutableStateOf(false) }
                                LaunchedEffect(copied) {
                                    if (copied) {
                                        delay(1400)
                                        copied = false
                                    }
                                }
                                Surface(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(vertical = 4.dp),
                                    shape = RoundedCornerShape(10.dp),
                                    color = NeonPalette.SurfaceCode,
                                    border = BorderStroke(1.dp, NeonPalette.AccentCyan.copy(alpha = 0.18f)),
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
                                                color = NeonPalette.TextSecondary,
                                            )
                                            IconButton(
                                                onClick = {
                                                    hapticTap()
                                                    onCopy(seg.code)
                                                    copied = true
                                                },
                                                modifier = Modifier.size(28.dp),
                                            ) {
                                                Icon(
                                                    imageVector = if (copied) Icons.Rounded.Check else Icons.Rounded.ContentCopy,
                                                    contentDescription = "Копировать код",
                                                    tint = if (copied) NeonPalette.AccentEmerald else NeonPalette.TextSecondary,
                                                    modifier = Modifier.size(16.dp),
                                                )
                                            }
                                        }
                                        Spacer(Modifier.height(4.dp))
                                        Box(modifier = Modifier.horizontalScroll(rememberScrollState())) {
                                            Text(
                                                text = seg.code,
                                                fontFamily = FontFamily.Monospace,
                                                style = MaterialTheme.typography.bodySmall.copy(
                                                    fontFamily = FontFamily.Monospace,
                                                    fontSize = 13.sp,
                                                    lineHeight = 19.sp,
                                                ),
                                                softWrap = false,
                                                color = NeonPalette.TextPrimary,
                                            )
                                        }
                                    }
                                }
                            }
                            is ContentSegment.Table -> {
                                Surface(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(vertical = 4.dp),
                                    shape = RoundedCornerShape(8.dp),
                                    color = NeonPalette.TableBg,
                                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                                ) {
                                    Box(modifier = Modifier.horizontalScroll(rememberScrollState())) {
                                        Column(modifier = Modifier.width(IntrinsicSize.Max)) {
                                            Row(
                                                modifier = Modifier
                                                    .fillMaxWidth()
                                                    .background(NeonPalette.TableHeaderBg),
                                            ) {
                                                seg.headers.forEach { header ->
                                                    Text(
                                                        text = header,
                                                        style = MaterialTheme.typography.labelMedium.copy(fontWeight = FontWeight.SemiBold),
                                                        color = NeonPalette.AccentCyan,
                                                        modifier = Modifier
                                                            .widthIn(min = 96.dp, max = 220.dp)
                                                            .border(0.5.dp, NeonPalette.BorderSubtle)
                                                            .padding(horizontal = 10.dp, vertical = 7.dp),
                                                    )
                                                }
                                            }
                                            seg.rows.forEachIndexed { rIdx, row ->
                                                val rowBg = if (rIdx % 2 == 0) NeonPalette.TableBg else NeonPalette.TableRowAltBg
                                                Row(
                                                    modifier = Modifier
                                                        .fillMaxWidth()
                                                        .background(rowBg),
                                                ) {
                                                    row.forEach { cell ->
                                                        Text(
                                                            text = cell,
                                                            style = MaterialTheme.typography.bodySmall,
                                                            color = NeonPalette.TextPrimary,
                                                            modifier = Modifier
                                                                .widthIn(min = 96.dp, max = 220.dp)
                                                                .border(0.5.dp, NeonPalette.BorderSubtle)
                                                                .padding(horizontal = 10.dp, vertical = 6.dp),
                                                        )
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        if (idx < segments.lastIndex) Spacer(Modifier.height(6.dp))
                    }

                    if (!isUser && isRoleplayMode && message.inlineBlocks.isNotEmpty()) {
                        Spacer(Modifier.height(8.dp))
                        message.inlineBlocks.forEach { blk ->
                            val accent = when (blk.type) {
                                "check" -> when (blk.status) {
                                    "success" -> NeonPalette.AccentEmerald
                                    "fail" -> NeonPalette.DangerRed
                                    else -> NeonPalette.AccentAmber
                                }
                                "terminal" -> NeonPalette.AccentEmerald
                                else -> NeonPalette.AccentCyan
                            }
                            val header = when (blk.type) {
                                "check" -> when (blk.status) {
                                    "success" -> "ПРОВЕРКА: УСПЕХ"
                                    "fail" -> "ПРОВЕРКА: ПРОВАЛ"
                                    else -> "ПРОВЕРКА"
                                }
                                "terminal" -> "ТЕРМИНАЛ СВЯЗИ"
                                else -> "ВХОДЯЩЕЕ СООБЩЕНИЕ"
                            }
                            Surface(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(vertical = 3.dp),
                                shape = RoundedCornerShape(8.dp),
                                color = NeonPalette.SurfaceCode,
                                border = BorderStroke(1.dp, accent.copy(alpha = 0.7f)),
                            ) {
                                Column(modifier = Modifier.padding(10.dp)) {
                                    Text(
                                        text = header,
                                        style = MaterialTheme.typography.labelMedium,
                                        color = accent,
                                    )
                                    Spacer(Modifier.height(4.dp))
                                    Text(
                                        text = blk.content,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = NeonPalette.TextPrimary,
                                    )
                                }
                            }
                        }
                    }

                    if (!isUser && isRoleplayMode && (message.stats.isNotEmpty() || message.meters.isNotEmpty())) {
                        Spacer(Modifier.height(8.dp))
                        Surface(
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(10.dp),
                            color = NeonPalette.BgDeep.copy(alpha = 0.85f),
                            border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                        ) {
                            Column(
                                modifier = Modifier.padding(10.dp),
                                verticalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                message.stats.forEach { (k, v) ->
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        horizontalArrangement = Arrangement.SpaceBetween,
                                    ) {
                                        Text(
                                            text = k,
                                            style = MaterialTheme.typography.labelMedium,
                                            color = NeonPalette.AccentCyan,
                                        )
                                        Spacer(Modifier.width(8.dp))
                                        Text(
                                            text = v,
                                            style = MaterialTheme.typography.bodySmall,
                                            color = NeonPalette.TextPrimary,
                                        )
                                    }
                                }
                                message.meters.forEach { (k, m) ->
                                    Column {
                                        Row(
                                            modifier = Modifier.fillMaxWidth(),
                                            horizontalArrangement = Arrangement.SpaceBetween,
                                        ) {
                                            Text(
                                                text = k,
                                                style = MaterialTheme.typography.labelMedium,
                                                color = NeonPalette.AccentRose,
                                            )
                                            Text(
                                                text = if (m.note.isNotBlank()) "${m.pct}% (${m.note})" else "${m.pct}%",
                                                style = MaterialTheme.typography.bodySmall,
                                                color = NeonPalette.TextSecondary,
                                            )
                                        }
                                        Spacer(Modifier.height(3.dp))
                                        LinearProgressIndicator(
                                            progress = { (m.pct / 100f).coerceIn(0f, 1f) },
                                            color = NeonPalette.AccentRose,
                                            trackColor = NeonPalette.SurfaceElevated,
                                            modifier = Modifier.fillMaxWidth(),
                                        )
                                    }
                                }
                            }
                        }
                    }

                    if (!isUser && isRoleplayMode && message.choices.isNotEmpty() && !isStreaming) {
                        Spacer(Modifier.height(8.dp))
                        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            message.choices.forEach { choice ->
                                OutlinedButton(
                                    onClick = {
                                        hapticTap()
                                        onSelectChoice(choice)
                                    },
                                    border = BorderStroke(1.dp, NeonPalette.AccentRose.copy(alpha = 0.65f)),
                                    shape = RoundedCornerShape(10.dp),
                                    modifier = Modifier.fillMaxWidth(),
                                ) {
                                    Text(
                                        text = choice,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = NeonPalette.TextPrimary,
                                    )
                                }
                            }
                        }
                    }

                    val fullImageUrl = resolveMediaUrl(message.imageUrl)
                    if (!fullImageUrl.isNullOrBlank()) {
                        Spacer(Modifier.height(8.dp))
                        Box {
                            AsyncImage(
                                model = fullImageUrl,
                                contentDescription = "Иллюстрация сцены",
                                contentScale = ContentScale.Crop,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .heightIn(min = 160.dp, max = 320.dp)
                                    .clip(RoundedCornerShape(10.dp))
                                    .combinedClickable(
                                        onClick = {
                                            hapticTap()
                                            onImageClick(fullImageUrl)
                                        },
                                        onLongClick = {
                                            hapticTap()
                                            imageMenuExpanded = true
                                        },
                                    ),
                            )
                            DropdownMenu(
                                expanded = imageMenuExpanded,
                                onDismissRequest = { imageMenuExpanded = false },
                            ) {
                                DropdownMenuItem(
                                    text = { Text("Скачать") },
                                    leadingIcon = { Icon(Icons.Rounded.Download, contentDescription = null) },
                                    onClick = {
                                        imageMenuExpanded = false
                                        onDownloadImage(fullImageUrl)
                                    },
                                )
                                DropdownMenuItem(
                                    text = { Text("Поделиться") },
                                    leadingIcon = { Icon(Icons.Rounded.Share, contentDescription = null) },
                                    onClick = {
                                        imageMenuExpanded = false
                                        onShareImage(fullImageUrl)
                                    },
                                )
                            }
                        }
                    }

                    val fullAudioUrl = resolveMediaUrl(message.audioUrl)
                    if (!isUser && (!fullAudioUrl.isNullOrBlank() || isRoleplayMode)) {
                        Spacer(Modifier.height(4.dp))
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            if (!fullAudioUrl.isNullOrBlank()) {
                                TextButton(onClick = {
                                    hapticTap()
                                    onPlayAudio(fullAudioUrl)
                                }) {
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
                                TextButton(onClick = {
                                    hapticTap()
                                    onGenerateSceneArt(message)
                                }) {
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
