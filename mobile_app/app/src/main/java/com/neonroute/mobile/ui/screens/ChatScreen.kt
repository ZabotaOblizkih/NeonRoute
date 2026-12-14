package com.neonroute.mobile.ui.screens

import android.Manifest
import android.content.pm.PackageManager
import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.isImeVisible
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.KeyboardArrowLeft
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Check
import androidx.compose.material.icons.rounded.Landscape
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.NavigationDrawerItem
import androidx.compose.material3.NavigationDrawerItemDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import coil3.compose.AsyncImage
import com.neonroute.mobile.MainUiState
import com.neonroute.mobile.data.ArtModelItemDto
import com.neonroute.mobile.data.ChatMessageDto
import com.neonroute.mobile.data.CloudConfigHelpers
import com.neonroute.mobile.data.RoutingMode
import com.neonroute.mobile.ui.components.ChatInputBar
import com.neonroute.mobile.ui.components.MessageBubble
import com.neonroute.mobile.ui.components.SessionAvatar
import com.neonroute.mobile.ui.components.sessionModeColor
import com.neonroute.mobile.ui.components.sessionModeLabel
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun ChatScreen(
    state: MainUiState,
    resolveMediaUrl: (String?) -> String?,
    onBack: () -> Unit,
    onSend: (String) -> Unit,
    onAbort: () -> Unit,
    onRegenerate: () -> Unit,
    onDeleteLast: () -> Unit,
    onSelectSession: (String) -> Unit,
    onCreateAssistantSession: () -> Unit,
    onGenerateSceneArt: (ChatMessageDto) -> Unit,
    onGenerateArtDirect: (String) -> Unit = {},
    onSelectAspectRatio: (String) -> Unit = {},
    onGenerateSceneBackground: () -> Unit,
    onRefreshArtModels: () -> Unit,
    onSelectArtModel: (String) -> Unit,
    onToggleRecord: ((String) -> Unit) -> Unit,
    onAttachDocument: (Uri) -> Unit,
    onRemoveDocument: (String) -> Unit,
    onPlayAudio: (String) -> Unit,
    onOpenImage: (String) -> Unit,
    onDownloadImage: (String) -> Unit,
    onShareImage: (String) -> Unit,
) {
    val session = state.activeSession
    val isRoleplay = session?.mode == "roleplay"
    var inputText by remember { mutableStateOf("") }
    var showSessionsSheet by remember { mutableStateOf(false) }

    val listState = rememberLazyListState()
    val clipboard = LocalClipboardManager.current
    val context = LocalContext.current
    val imeVisible = WindowInsets.isImeVisible
    val drawerState = rememberDrawerState(initialValue = DrawerValue.Closed)
    val scope = rememberCoroutineScope()
    val isCloudActive = !state.isPcOnline || state.cloudSettings.routingMode == RoutingMode.DIRECT_CLOUD
    val isFlux1Schnell = isCloudActive && CloudConfigHelpers.isFlux1Schnell(state.cloudSettings.cloudImageModelId)
    val drawerArtModels: List<ArtModelItemDto> = if (!isCloudActive && state.artModels.isNotEmpty()) {
        state.artModels
    } else {
        CloudConfigHelpers.CLOUDFLARE_VERIFIED_IMAGE_MODELS.map { m ->
            ArtModelItemDto(
                id = m.modelId,
                name = m.displayName,
                description = m.tierNote,
                isActive = state.cloudSettings.cloudImageModelId == m.modelId,
            )
        }
    }

    val hapticTap = rememberHapticTap()
    val docPicker = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) onAttachDocument(uri)
    }

    val micLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            onToggleRecord { transcribed ->
                inputText = if (inputText.isBlank()) transcribed else "$inputText $transcribed"
            }
        }
    }

    LaunchedEffect(state.messages.size, imeVisible) {
        if (state.messages.isNotEmpty()) {
            listState.animateScrollToItem(state.messages.lastIndex)
        }
    }

    BackHandler(onBack = onBack)

    val chatContent: @Composable () -> Unit = {
        Column(modifier = Modifier.fillMaxSize()) {
            Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
                val bgUrl = if (isRoleplay) resolveMediaUrl(state.sceneBackgroundUrl) else null
                if (!bgUrl.isNullOrBlank()) {
                    AsyncImage(
                        model = bgUrl,
                        contentDescription = "Фон сцены",
                        contentScale = ContentScale.Crop,
                        modifier = Modifier.fillMaxSize(),
                    )
                    Box(
                        modifier = Modifier
                            .fillMaxSize()
                            .background(NeonPalette.BgDeep.copy(alpha = 0.72f)),
                    )
                }

                LazyColumn(
                    state = listState,
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(start = 12.dp, end = 12.dp, top = 66.dp, bottom = 12.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    itemsIndexed(state.messages, key = { idx, m -> m.id.ifBlank { "msg_$idx" } }) { idx, msg ->
                        val isLast = idx == state.messages.lastIndex
                        MessageBubble(
                            message = msg,
                            isRoleplayMode = isRoleplay,
                            isLastMessage = isLast,
                            isStreaming = isLast && state.isStreaming,
                            isThinking = isLast && state.isThinking,
                            resolveMediaUrl = resolveMediaUrl,
                            onCopy = { clipboard.setText(AnnotatedString(it)) },
                            onRegenerate = onRegenerate,
                            onDeleteLast = onDeleteLast,
                            onGenerateSceneArt = onGenerateSceneArt,
                            onSelectChoice = onSend,
                            onPlayAudio = onPlayAudio,
                            onImageClick = onOpenImage,
                            onDownloadImage = onDownloadImage,
                            onShareImage = onShareImage,
                        )
                    }
                }

                Column(
                    modifier = Modifier
                        .align(Alignment.TopCenter)
                        .fillMaxWidth(),
                ) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 6.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        IconButton(
                            onClick = {
                                hapticTap()
                                onBack()
                            },
                            modifier = Modifier.size(38.dp),
                        ) {
                            Icon(
                                imageVector = Icons.AutoMirrored.Rounded.KeyboardArrowLeft,
                                contentDescription = "Назад",
                                tint = NeonPalette.TextPrimary,
                                modifier = Modifier.size(28.dp),
                            )
                        }

                        Spacer(Modifier.width(2.dp))

                        Surface(
                            shape = RoundedCornerShape(22.dp),
                            color = NeonPalette.SurfaceGraphite.copy(alpha = 0.84f),
                            border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                            modifier = Modifier.weight(1f, fill = false),
                        ) {
                            Row(
                                modifier = Modifier.padding(start = 6.dp, end = 12.dp, top = 5.dp, bottom = 5.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                SessionAvatar(
                                    sessionId = session?.id,
                                    title = session?.title ?: "NeonRoute",
                                    mode = session?.mode,
                                    resolveMediaUrl = resolveMediaUrl,
                                    shape = CircleShape,
                                    modifier = Modifier.size(32.dp),
                                )
                                Spacer(Modifier.width(8.dp))
                                Column {
                                    Text(
                                        text = session?.title ?: "NeonRoute",
                                        style = MaterialTheme.typography.titleSmall,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        color = NeonPalette.TextPrimary,
                                    )
                                    Text(
                                        text = if (isCloudActive) {
                                            "${sessionModeLabel(session?.mode)} • ☁️ Cloud"
                                        } else {
                                            sessionModeLabel(session?.mode)
                                        },
                                        color = sessionModeColor(session?.mode),
                                        style = MaterialTheme.typography.labelSmall,
                                        maxLines = 1,
                                    )
                                }
                            }
                        }

                        Spacer(Modifier.weight(1f))

                        if (isRoleplay) {
                            OutlinedButton(
                                onClick = {
                                    hapticTap()
                                    onGenerateSceneBackground()
                                },
                                border = BorderStroke(1.dp, NeonPalette.AccentRose),
                                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                                modifier = Modifier.padding(end = 4.dp),
                            ) {
                                Icon(
                                    Icons.Rounded.Landscape,
                                    contentDescription = "Фон сцены",
                                    tint = NeonPalette.AccentRose,
                                    modifier = Modifier.size(18.dp),
                                )
                                Spacer(Modifier.width(4.dp))
                                Text("Фон", color = NeonPalette.TextPrimary)
                            }
                        }
                    }

                    if (!state.artStatusBanner.isNullOrBlank()) {
                        val prog = state.artProgress
                        Surface(
                            modifier = Modifier.fillMaxWidth(),
                            color = NeonPalette.SurfaceElevated.copy(alpha = 0.92f),
                        ) {
                            Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp)) {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Text(
                                        text = prog?.stageName?.takeIf { it.isNotBlank() } ?: state.artStatusBanner,
                                        color = NeonPalette.AccentCyan,
                                        style = MaterialTheme.typography.labelMedium,
                                        modifier = Modifier.weight(1f),
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    if (prog != null && prog.totalSteps > 0) {
                                        Spacer(Modifier.width(8.dp))
                                        Text(
                                            text = "${(prog.progress * 100f).roundToInt()}% (${prog.step}/${prog.totalSteps})",
                                            color = NeonPalette.TextSecondary,
                                            style = MaterialTheme.typography.bodySmall,
                                        )
                                    }
                                }
                                Spacer(Modifier.height(4.dp))
                                if (prog != null && prog.progress > 0f) {
                                    LinearProgressIndicator(
                                        progress = { prog.progress.coerceIn(0f, 1f) },
                                        modifier = Modifier.fillMaxWidth(),
                                        color = NeonPalette.AccentCyan,
                                        trackColor = NeonPalette.BgDeep,
                                    )
                                } else {
                                    LinearProgressIndicator(
                                        modifier = Modifier.fillMaxWidth(),
                                        color = NeonPalette.AccentCyan,
                                        trackColor = NeonPalette.BgDeep,
                                    )
                                }
                            }
                        }
                    }
                }
            }

            ChatInputBar(
                text = inputText,
                onTextChange = { inputText = it },
                isStreaming = state.isStreaming,
                isRecording = state.isRecording,
                asrReady = state.asrReady,
                asrStatusText = state.asrStatusText,
                attachedDocuments = state.attachedDocuments,
                isUploadingDocument = state.isUploadingDocument,
                selectedAspectRatio = state.selectedAspectRatio,
                isFlux1SchnellActive = isFlux1Schnell,
                onSelectAspectRatio = onSelectAspectRatio,
                onGenerateArtDirect = { prompt ->
                    if (prompt.isNotBlank()) inputText = ""
                    onGenerateArtDirect(prompt)
                },
                onSend = {
                    val toSend = inputText
                    inputText = ""
                    onSend(toSend)
                },
                onAbort = onAbort,
                onAttachDocument = { docPicker.launch(arrayOf("*/*")) },
                onRemoveDocument = onRemoveDocument,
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
    }

    CompositionLocalProvider(LocalLayoutDirection provides LayoutDirection.Rtl) {
        ModalNavigationDrawer(
            drawerState = drawerState,
            gesturesEnabled = true,
            drawerContent = {
                CompositionLocalProvider(LocalLayoutDirection provides LayoutDirection.Ltr) {
                    ModalDrawerSheet(
                        drawerContainerColor = NeonPalette.SurfaceGraphite,
                        modifier = Modifier.width(300.dp),
                    ) {
                        Column(modifier = Modifier.padding(16.dp)) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    text = "Модель генерации арта",
                                    style = MaterialTheme.typography.titleMedium,
                                    color = NeonPalette.TextPrimary,
                                )
                                IconButton(onClick = {
                                    hapticTap()
                                    onRefreshArtModels()
                                }) {
                                    Icon(Icons.Rounded.Refresh, contentDescription = "Обновить", tint = NeonPalette.AccentCyan)
                                }
                            }
                            if (state.isSwitchingArtModel) {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                    modifier = Modifier.padding(vertical = 6.dp),
                                ) {
                                    CircularProgressIndicator(
                                        strokeWidth = 2.dp,
                                        color = NeonPalette.AccentCyan,
                                        modifier = Modifier.size(16.dp),
                                    )
                                    Text("Сохранение выбора...", style = MaterialTheme.typography.bodySmall, color = NeonPalette.TextSecondary)
                                }
                            }
                            Spacer(Modifier.height(8.dp))
                            if (drawerArtModels.isEmpty()) {
                                Text(
                                    text = "Список арт-моделей пуст (проверьте /api/art/models).",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = NeonPalette.TextSecondary,
                                )
                            } else {
                                drawerArtModels.forEach { item ->
                                    val isActive = if (isCloudActive) {
                                        item.id == state.cloudSettings.cloudImageModelId
                                    } else {
                                        item.isActive || item.id == state.activeArtModelId
                                    }
                                    NavigationDrawerItem(
                                        label = {
                                            Column {
                                                Text(item.name, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                                val desc = item.description?.takeIf { it.isNotBlank() }
                                                if (desc != null) {
                                                    Text(
                                                        desc,
                                                        style = MaterialTheme.typography.bodySmall,
                                                        color = NeonPalette.TextSecondary,
                                                        maxLines = 2,
                                                        overflow = TextOverflow.Ellipsis,
                                                    )
                                                }
                                            }
                                        },
                                        selected = isActive,
                                        icon = {
                                            if (isActive) Icon(Icons.Rounded.Check, contentDescription = null)
                                        },
                                        colors = NavigationDrawerItemDefaults.colors(
                                            selectedContainerColor = NeonPalette.SurfaceElevated,
                                            selectedTextColor = NeonPalette.AccentCyan,
                                            selectedIconColor = NeonPalette.AccentCyan,
                                            unselectedTextColor = NeonPalette.TextPrimary,
                                        ),
                                        onClick = {
                                            hapticTap()
                                            onSelectArtModel(item.id)
                                            scope.launch { drawerState.close() }
                                        },
                                    )
                                }
                            }
                        }
                    }
                }
            },
        ) {
            CompositionLocalProvider(LocalLayoutDirection provides LayoutDirection.Ltr) {
                chatContent()
            }
        }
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
                            hapticTap()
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
                                hapticTap()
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
                                SessionAvatar(
                                    sessionId = item.id,
                                    title = item.title,
                                    mode = item.mode,
                                    resolveMediaUrl = resolveMediaUrl,
                                    shape = CircleShape,
                                    modifier = Modifier.size(38.dp),
                                )
                                Spacer(Modifier.width(10.dp))
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = item.title,
                                        color = NeonPalette.TextPrimary,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    Text(
                                        text = "${sessionModeLabel(item.mode)} • ${item.messageCount} сообщ.",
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
