package com.neonroute.mobile.ui.screens

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Forum
import androidx.compose.material.icons.rounded.Landscape
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.neonroute.mobile.MainUiState
import com.neonroute.mobile.data.ChatMessageDto
import com.neonroute.mobile.ui.components.ChatInputBar
import com.neonroute.mobile.ui.components.MessageBubble
import com.neonroute.mobile.ui.theme.NeonPalette

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatScreen(
    state: MainUiState,
    resolveMediaUrl: (String?) -> String?,
    onSend: (String) -> Unit,
    onAbort: () -> Unit,
    onRegenerate: () -> Unit,
    onDeleteLast: () -> Unit,
    onSelectSession: (String) -> Unit,
    onCreateAssistantSession: () -> Unit,
    onGenerateSceneArt: (ChatMessageDto) -> Unit,
    onGenerateSceneBackground: () -> Unit,
    onToggleRecord: ((String) -> Unit) -> Unit,
    onPlayAudio: (String) -> Unit,
    onOpenImage: (String) -> Unit,
) {
    val session = state.activeSession
    val isRoleplay = session?.mode == "roleplay"
    var inputText by remember { mutableStateOf("") }
    var showSessionsSheet by remember { mutableStateOf(false) }

    val listState = rememberLazyListState()
    val clipboard = LocalClipboardManager.current
    val context = LocalContext.current

    val micLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            onToggleRecord { transcribed ->
                inputText = if (inputText.isBlank()) transcribed else "$inputText $transcribed"
            }
        }
    }

    LaunchedEffect(state.messages.size) {
        if (state.messages.isNotEmpty()) {
            listState.animateScrollToItem(state.messages.lastIndex)
        }
    }

    Column(modifier = Modifier.fillMaxSize()) {
        TopAppBar(
            title = {
                Column {
                    Text(
                        text = session?.title ?: "NeonRoute",
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        color = NeonPalette.TextPrimary,
                    )
                    Text(
                        text = when (session?.mode) {
                            "roleplay" -> "Ролевая игра"
                            "engineer" -> "Инженер"
                            else -> "Ассистент"
                        },
                        color = if (isRoleplay) NeonPalette.AccentRose else NeonPalette.AccentCyan,
                        style = androidx.compose.material3.MaterialTheme.typography.labelMedium,
                    )
                }
            },
            actions = {
                if (isRoleplay) {
                    OutlinedButton(
                        onClick = onGenerateSceneBackground,
                        border = BorderStroke(1.dp, NeonPalette.AccentRose),
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                        modifier = Modifier.padding(end = 4.dp),
                    ) {
                        Icon(
                            Icons.Rounded.Landscape,
                            contentDescription = "Фон сцены",
                            tint = NeonPalette.AccentRose,
                        )
                        Spacer(Modifier.width(4.dp))
                        Text("Фон сцены", color = NeonPalette.TextPrimary)
                    }
                }
                IconButton(onClick = { showSessionsSheet = true }) {
                    Icon(Icons.Rounded.Forum, contentDescription = "Сессии", tint = NeonPalette.TextPrimary)
                }
            },
            colors = TopAppBarDefaults.topAppBarColors(containerColor = NeonPalette.SurfaceGraphite),
        )

        if (!state.artStatusBanner.isNullOrBlank()) {
            Surface(
                modifier = Modifier.fillMaxWidth(),
                color = NeonPalette.SurfaceElevated,
            ) {
                Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp)) {
                    Text(
                        text = state.artStatusBanner,
                        color = NeonPalette.AccentCyan,
                        style = androidx.compose.material3.MaterialTheme.typography.labelMedium,
                    )
                    Spacer(Modifier.height(4.dp))
                    LinearProgressIndicator(
                        modifier = Modifier.fillMaxWidth(),
                        color = NeonPalette.AccentCyan,
                    )
                }
            }
        }

        Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
            LazyColumn(
                state = listState,
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(12.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                itemsIndexed(state.messages, key = { idx, m -> m.id.ifBlank { "msg_$idx" } }) { idx, msg ->
                    val isLast = idx == state.messages.lastIndex
                    MessageBubble(
                        message = msg,
                        isRoleplayMode = isRoleplay,
                        isLastMessage = isLast,
                        isThinking = isLast && state.isThinking,
                        resolveMediaUrl = resolveMediaUrl,
                        onCopy = { clipboard.setText(AnnotatedString(it)) },
                        onRegenerate = onRegenerate,
                        onDeleteLast = onDeleteLast,
                        onGenerateSceneArt = onGenerateSceneArt,
                        onPlayAudio = onPlayAudio,
                        onImageClick = onOpenImage,
                    )
                }
            }
        }

        ChatInputBar(
            text = inputText,
            onTextChange = { inputText = it },
            isStreaming = state.isStreaming,
            isRecording = state.isRecording,
            onSend = {
                val toSend = inputText
                inputText = ""
                onSend(toSend)
            },
            onAbort = onAbort,
            onToggleRecord = {
                val granted = ContextCompat.checkSelfPermission(
                    context,
                    Manifest.permission.RECORD_AUDIO,
                ) == PackageManager.PERMISSION_GRANTED
                if (granted) {
                    onToggleRecord { transcribed ->
                        inputText = if (inputText.isBlank()) transcribed else "$inputText $transcribed"
                    }
                } else {
                    micLauncher.launch(Manifest.permission.RECORD_AUDIO)
                }
            },
        )
    }

    if (showSessionsSheet) {
        ModalBottomSheet(
            onDismissRequest = { showSessionsSheet = false },
            containerColor = NeonPalette.SurfaceGraphite,
        ) {
            Column(modifier = Modifier.padding(16.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = "Диалоги",
                        style = androidx.compose.material3.MaterialTheme.typography.titleMedium,
                        color = NeonPalette.TextPrimary,
                    )
                    OutlinedButton(
                        onClick = {
                            showSessionsSheet = false
                            onCreateAssistantSession()
                        },
                    ) {
                        Icon(Icons.Rounded.Add, contentDescription = null)
                        Spacer(Modifier.width(4.dp))
                        Text("Новый (Ассистент)")
                    }
                }
                Spacer(Modifier.height(10.dp))
                LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    itemsIndexed(state.sessions, key = { _, s -> s.id }) { _, item ->
                        val selected = item.id == session?.id
                        Surface(
                            onClick = {
                                showSessionsSheet = false
                                onSelectSession(item.id)
                            },
                            shape = RoundedCornerShape(10.dp),
                            color = if (selected) NeonPalette.SurfaceElevated else NeonPalette.BgDeep,
                            border = BorderStroke(
                                1.dp,
                                if (selected) NeonPalette.AccentCyan else NeonPalette.BorderSubtle,
                            ),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Row(
                                modifier = Modifier.padding(12.dp),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = item.title,
                                        color = NeonPalette.TextPrimary,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    Text(
                                        text = "${item.mode} • ${item.messageCount} сообщ.",
                                        style = androidx.compose.material3.MaterialTheme.typography.bodySmall,
                                        color = NeonPalette.TextSecondary,
                                    )
                                }
                                FilterChip(
                                    selected = selected,
                                    onClick = {
                                        showSessionsSheet = false
                                        onSelectSession(item.id)
                                    },
                                    label = { Text(item.mode) },
                                )
                            }
                        }
                    }
                }
                Spacer(Modifier.height(16.dp))
            }
        }
    }
}
