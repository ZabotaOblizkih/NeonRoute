package com.neonroute.mobile

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.isImeVisible
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Collections
import androidx.compose.material.icons.rounded.Download
import androidx.compose.material.icons.rounded.Groups
import androidx.compose.material.icons.rounded.Home
import androidx.compose.material.icons.rounded.Share
import androidx.compose.material.icons.rounded.Tune
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.viewmodel.compose.viewModel
import coil3.compose.AsyncImage
import com.neonroute.mobile.ui.components.SyncConflictDialog
import com.neonroute.mobile.ui.screens.CharactersScreen
import com.neonroute.mobile.ui.screens.ChatScreen
import com.neonroute.mobile.ui.screens.GalleryScreen
import com.neonroute.mobile.ui.screens.GallerySystemScreen
import com.neonroute.mobile.ui.screens.HomeScreen
import com.neonroute.mobile.ui.screens.QrConnectScreen
import com.neonroute.mobile.ui.screens.SettingsDestination
import com.neonroute.mobile.ui.screens.SettingsHostScreen
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.NeonRouteTheme
import com.neonroute.mobile.ui.theme.rememberHapticTap

private data class ImagePreviewState(
    val urls: List<String>,
    val initialIndex: Int,
)

private enum class AppTab(val label: String, val icon: ImageVector) {
    HOME("Главная", Icons.Rounded.Home),
    GALLERY("Галерея", Icons.Rounded.Collections),
    CHARACTERS("Персонажи", Icons.Rounded.Groups),
    SYSTEM("Система", Icons.Rounded.Tune),
}

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            NeonRouteTheme {
                NeonRouteRoot()
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun NeonRouteRoot(vm: AppViewModel = viewModel()) {
    val state by vm.uiState.collectAsState()
    val snackbarHostState = remember { SnackbarHostState() }
    var currentTab by remember { mutableStateOf(AppTab.HOME) }
    var isChatOpen by remember { mutableStateOf(false) }
    var activeSettingsDest by remember { mutableStateOf<SettingsDestination?>(null) }
    var editingCharacterId by remember { mutableStateOf<String?>(null) }
    var imagePreview by remember { mutableStateOf<ImagePreviewState?>(null) }
    val imeVisible = WindowInsets.isImeVisible
    val hapticTap = rememberHapticTap()

    val ctx = LocalContext.current

    LaunchedEffect(state.snackbarMessage) {
        val msg = state.snackbarMessage
        if (!msg.isNullOrBlank()) {
            snackbarHostState.showSnackbar(msg)
            vm.clearSnackbar()
        }
    }

    if (!state.isConnected) {
        QrConnectScreen(
            isVerifying = state.isVerifyingQr,
            authError = state.authError,
            syncCloudFromServer = state.cloudSettings.syncCloudFromServer,
            onToggleSyncCloud = vm::setSyncCloudFromServer,
            onQrScanned = { vm.pairWithQr(it) },
            onEnterAutonomousCloud = {
                vm.enterAutonomousCloudMode()
                currentTab = AppTab.SYSTEM
            },
        )
        return
    }

    Scaffold(
        containerColor = NeonPalette.BgDeep,
        snackbarHost = { SnackbarHost(snackbarHostState) },
        bottomBar = {
            if (!imeVisible && !isChatOpen && activeSettingsDest == null) {
                NeonBottomBar(
                    currentTab = currentTab,
                    onSelectTab = { tab ->
                        hapticTap()
                        currentTab = tab
                        when (tab) {
                            AppTab.HOME -> vm.refreshSessions(autoSelectFirst = false)
                            AppTab.GALLERY -> vm.refreshGallery()
                            AppTab.CHARACTERS -> vm.refreshCharacters()
                            AppTab.SYSTEM -> {
                                vm.refreshSystemStatus()
                                vm.refreshArtModels()
                            }
                        }
                    },
                    onCreateChat = {
                        hapticTap()
                        vm.createNewSession(mode = state.activeChatMode)
                        isChatOpen = true
                    },
                )
            }
        },
    ) { innerPadding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .consumeWindowInsets(innerPadding)
                .imePadding(),
        ) {
            val settingsDest = activeSettingsDest
            if (settingsDest != null) {
                SettingsHostScreen(
                    destination = settingsDest,
                    initialEditCharacterId = editingCharacterId,
                    state = state,
                    cachedMemorySummary = vm.sessionCache.getMemorySummary(),
                    resolveMediaUrl = vm.api::resolveMediaUrl,
                    onNavigate = { nextDest ->
                        if (nextDest != SettingsDestination.CHARACTER_EDITOR) {
                            editingCharacterId = null
                        }
                        activeSettingsDest = nextDest
                        when (nextDest) {
                            SettingsDestination.ART_MODELS -> vm.refreshArtModels()
                            SettingsDestination.MEMORY -> vm.refreshSessionCast()
                            else -> Unit
                        }
                    },
                    onClose = {
                        activeSettingsDest = null
                        editingCharacterId = null
                    },
                    onSyncNow = vm::syncNow,
                    onSaveAssistantProfile = vm::saveLocalAssistantProfile,
                    onSavePersona = vm::saveLocalPersona,
                    onDeletePersona = vm::deleteLocalPersona,
                    onSelectActivePersona = vm::selectActivePersona,
                    onSaveCharacter = vm::saveLocalCharacter,
                    onDeleteCharacter = vm::deleteLocalCharacter,
                    onRefreshSessionCast = vm::refreshSessionCast,
                    onSetRoutingMode = vm::setRoutingMode,
                    onToggleSyncFromServer = vm::setSyncCloudFromServer,
                    onSaveCloudSettings = vm::saveCloudSettings,
                    onFetchCloudModels = vm::fetchCloudLlmModels,
                    onSaveConnectionSettings = vm::updateConnectionSettings,
                    onResetQr = vm::disconnectToQr,
                    onRefreshArtModels = { vm.refreshArtModels() },
                    onSelectArtModel = { vm.selectArtModel(it) },
                )
            } else if (isChatOpen) {
                ChatScreen(
                    state = state,
                    resolveMediaUrl = vm.api::resolveMediaUrl,
                    onBack = {
                        isChatOpen = false
                        currentTab = AppTab.HOME
                        vm.refreshSessions(autoSelectFirst = false)
                    },
                    onSend = vm::sendMessage,
                    onAbort = vm::abortChat,
                    onRegenerate = vm::regenerateLast,
                    onDeleteLast = vm::deleteLastMessage,
                    onSelectSession = vm::openSession,
                    onCreateAssistantSession = { vm.createNewSession(mode = "assistant") },
                    onGenerateSceneArt = vm::generateSceneArtForMessage,
                    onGenerateArtDirect = { prompt -> vm.generateArtDirect(prompt) },
                    onSelectAspectRatio = vm::selectAspectRatio,
                    onGenerateSceneBackground = vm::generateSceneBackground,
                    onRefreshArtModels = { vm.refreshArtModels() },
                    onSelectArtModel = { vm.selectArtModel(it) },
                    onToggleRecord = vm::toggleVoiceRecording,
                    onAttachDocument = { uri -> vm.attachDocument(ctx, uri) },
                    onRemoveDocument = vm::removeAttachedDocument,
                    onPlayAudio = vm.voiceManager::playUrl,
                    onOpenImage = { clickedUrl ->
                        val chatUrls = state.messages.mapNotNull { vm.api.resolveMediaUrl(it.imageUrl) }
                            .filter { it.isNotBlank() }
                        val list = if (chatUrls.contains(clickedUrl)) chatUrls else listOf(clickedUrl)
                        val idx = list.indexOf(clickedUrl).coerceAtLeast(0)
                        imagePreview = ImagePreviewState(urls = list, initialIndex = idx)
                    },
                    onDownloadImage = vm::downloadImage,
                    onShareImage = { url -> vm.shareImage(ctx, url) },
                )
            } else {
                when (currentTab) {
                    AppTab.HOME -> HomeScreen(
                        sessions = state.sessions,
                        resolveMediaUrl = vm.api::resolveMediaUrl,
                        onRefresh = { vm.refreshSessions(autoSelectFirst = false) },
                        onOpenSettings = { activeSettingsDest = SettingsDestination.ROOT },
                        onSelectSession = { sid ->
                            vm.openSession(sid)
                            isChatOpen = true
                        },
                    )
                    AppTab.GALLERY -> GalleryScreen(
                        galleryItems = state.galleryItems,
                        resolveMediaUrl = vm.api::resolveMediaUrl,
                        onRefresh = vm::refreshGallery,
                        onOpenSettings = { activeSettingsDest = SettingsDestination.ROOT },
                        onOpenImage = { clickedUrl ->
                            val galleryUrls = state.galleryItems.mapNotNull { vm.api.resolveMediaUrl(it.url) }
                                .filter { it.isNotBlank() }
                            val list = if (galleryUrls.contains(clickedUrl)) galleryUrls else listOf(clickedUrl)
                            val idx = list.indexOf(clickedUrl).coerceAtLeast(0)
                            imagePreview = ImagePreviewState(urls = list, initialIndex = idx)
                        },
                        onDownloadImage = vm::downloadImage,
                        onShareImage = { url -> vm.shareImage(ctx, url) },
                    )
                    AppTab.CHARACTERS -> CharactersScreen(
                        characters = state.characters,
                        resolveMediaUrl = vm.api::resolveMediaUrl,
                        onRefresh = vm::refreshCharacters,
                        onOpenSettings = { activeSettingsDest = SettingsDestination.ROOT },
                        onCreateCharacter = {
                            editingCharacterId = null
                            activeSettingsDest = SettingsDestination.CHARACTER_EDITOR
                        },
                        onEditCharacter = { card ->
                            editingCharacterId = card.id
                            activeSettingsDest = SettingsDestination.CHARACTER_EDITOR
                        },
                        onStartRoleplay = { card ->
                            vm.createNewSession(mode = "roleplay", characterId = card.id, title = card.name)
                            isChatOpen = true
                        },
                    )
                    AppTab.SYSTEM -> GallerySystemScreen(
                        systemStatus = state.systemStatus,
                        connectionConfig = state.connectionConfig,
                        cloudSettings = state.cloudSettings,
                        activeChatMode = state.activeChatMode,
                        isPcOnline = state.isPcOnline,
                        isSyncingCloud = state.isSyncingCloud,
                        syncStatusText = state.syncStatusText,
                        pendingSyncCount = state.pendingSyncCount,
                        artModels = state.artModels,
                        activeArtModelId = state.activeArtModelId,
                        onRefresh = {
                            vm.refreshSystemStatus()
                            vm.refreshArtModels()
                        },
                        onOpenSettings = { activeSettingsDest = SettingsDestination.ROOT },
                        onOpenSection = { dest -> activeSettingsDest = dest },
                        onSetActiveChatMode = vm::setActiveChatMode,
                        onUnloadVram = vm::unloadVram,
                        onResetQr = vm::disconnectToQr,
                        onSyncNow = vm::syncNow,
                    )
                }
            }
        }
    }

    if (state.pendingSyncConflicts.isNotEmpty()) {
        SyncConflictDialog(
            conflicts = state.pendingSyncConflicts,
            isResolving = state.isResolvingConflicts,
            onOverwriteSelected = vm::resolveSyncConflicts,
            onKeepAsIs = vm::dismissSyncConflictsKeepServer,
        )
    }

    imagePreview?.let { preview ->
        val urls = preview.urls
        if (urls.isNotEmpty()) {
            val pagerState = rememberPagerState(
                initialPage = preview.initialIndex.coerceIn(0, urls.lastIndex),
                pageCount = { urls.size },
            )
            val currentUrl = urls.getOrElse(pagerState.currentPage) { urls.first() }
            Dialog(
                onDismissRequest = { imagePreview = null },
                properties = DialogProperties(usePlatformDefaultWidth = false),
            ) {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .background(NeonPalette.BgDeep.copy(alpha = 0.96f)),
                ) {
                    HorizontalPager(
                        state = pagerState,
                        modifier = Modifier.fillMaxSize(),
                    ) { page ->
                        AsyncImage(
                            model = urls[page],
                            contentDescription = "Просмотр изображения",
                            contentScale = ContentScale.Fit,
                            modifier = Modifier.fillMaxSize(),
                        )
                    }
                    if (urls.size > 1) {
                        Surface(
                            color = NeonPalette.SurfaceGraphite.copy(alpha = 0.85f),
                            shape = RoundedCornerShape(16.dp),
                            modifier = Modifier
                                .align(Alignment.TopStart)
                                .padding(18.dp),
                        ) {
                            Text(
                                text = "${pagerState.currentPage + 1} / ${urls.size}",
                                color = NeonPalette.TextPrimary,
                                modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                            )
                        }
                    }
                    IconButton(
                        onClick = {
                            hapticTap()
                            imagePreview = null
                        },
                        modifier = Modifier
                            .align(Alignment.TopEnd)
                            .padding(16.dp),
                    ) {
                        Icon(
                            imageVector = Icons.Rounded.Close,
                            contentDescription = "Закрыть",
                            tint = NeonPalette.TextPrimary,
                        )
                    }
                    Row(
                        modifier = Modifier
                            .align(Alignment.BottomCenter)
                            .padding(horizontal = 20.dp, vertical = 24.dp),
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Button(
                            onClick = {
                                hapticTap()
                                vm.downloadImage(currentUrl)
                            },
                            colors = ButtonDefaults.buttonColors(
                                containerColor = NeonPalette.SurfaceElevated,
                                contentColor = NeonPalette.AccentCyan,
                            ),
                        ) {
                            Icon(Icons.Rounded.Download, contentDescription = null)
                            Spacer(Modifier.width(6.dp))
                            Text("Скачать")
                        }
                        OutlinedButton(
                            onClick = {
                                hapticTap()
                                vm.shareImage(ctx, currentUrl)
                            },
                        ) {
                            Icon(Icons.Rounded.Share, contentDescription = null, tint = NeonPalette.TextPrimary)
                            Spacer(Modifier.width(6.dp))
                            Text("Поделиться", color = NeonPalette.TextPrimary)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun NeonBottomBar(
    currentTab: AppTab,
    onSelectTab: (AppTab) -> Unit,
    onCreateChat: () -> Unit,
) {
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .background(NeonPalette.SurfaceGraphite)
            .navigationBarsPadding(),
    ) {
        Surface(
            modifier = Modifier.fillMaxWidth(),
            color = NeonPalette.SurfaceGraphite,
            border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(64.dp)
                    .padding(horizontal = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceAround,
            ) {
                BottomNavItem(
                    tab = AppTab.HOME,
                    selected = currentTab == AppTab.HOME,
                    onClick = { onSelectTab(AppTab.HOME) },
                    modifier = Modifier.weight(1f),
                )
                BottomNavItem(
                    tab = AppTab.GALLERY,
                    selected = currentTab == AppTab.GALLERY,
                    onClick = { onSelectTab(AppTab.GALLERY) },
                    modifier = Modifier.weight(1f),
                )
                Spacer(modifier = Modifier.weight(1f))
                BottomNavItem(
                    tab = AppTab.CHARACTERS,
                    selected = currentTab == AppTab.CHARACTERS,
                    onClick = { onSelectTab(AppTab.CHARACTERS) },
                    modifier = Modifier.weight(1f),
                )
                BottomNavItem(
                    tab = AppTab.SYSTEM,
                    selected = currentTab == AppTab.SYSTEM,
                    onClick = { onSelectTab(AppTab.SYSTEM) },
                    modifier = Modifier.weight(1f),
                )
            }
        }

        // Центральная приподнятая объёмная кнопка "+" в киберпанк-стилистике NeonRoute
        Box(
            modifier = Modifier
                .align(Alignment.TopCenter)
                .offset(y = (-16).dp)
                .size(58.dp)
                .shadow(
                    elevation = 14.dp,
                    shape = CircleShape,
                    ambientColor = NeonPalette.AccentCyan,
                    spotColor = NeonPalette.AccentRose,
                )
                .clip(CircleShape)
                .background(
                    brush = Brush.linearGradient(
                        colors = listOf(
                            NeonPalette.AccentCyan,
                            NeonPalette.AccentRose,
                        ),
                    ),
                )
                .clickable(onClick = onCreateChat),
            contentAlignment = Alignment.Center,
        ) {
            Surface(
                shape = CircleShape,
                color = NeonPalette.SurfaceElevated.copy(alpha = 0.25f),
                border = BorderStroke(1.5.dp, NeonPalette.TextPrimary.copy(alpha = 0.55f)),
                modifier = Modifier.size(52.dp),
            ) {
                Box(contentAlignment = Alignment.Center) {
                    Icon(
                        imageVector = Icons.Rounded.Add,
                        contentDescription = "Новый чат",
                        tint = NeonPalette.BgDeep,
                        modifier = Modifier.size(30.dp),
                    )
                }
            }
        }
    }
}

@Composable
private fun BottomNavItem(
    tab: AppTab,
    selected: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val contentColor = if (selected) NeonPalette.AccentCyan else NeonPalette.TextSecondary
    Column(
        modifier = modifier
            .clickable(
                interactionSource = remember { MutableInteractionSource() },
                indication = null,
                onClick = onClick,
            )
            .padding(vertical = 6.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Icon(
            imageVector = tab.icon,
            contentDescription = tab.label,
            tint = contentColor,
            modifier = Modifier.size(22.dp),
        )
        Spacer(Modifier.height(2.dp))
        Text(
            text = tab.label,
            style = MaterialTheme.typography.labelSmall,
            color = contentColor,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}
