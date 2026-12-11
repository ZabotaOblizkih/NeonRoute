package com.neonroute.mobile

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.isImeVisible
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.ChatBubbleOutline
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Collections
import androidx.compose.material.icons.rounded.Download
import androidx.compose.material.icons.rounded.Groups
import androidx.compose.material.icons.rounded.Share
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.viewmodel.compose.viewModel
import coil3.compose.AsyncImage
import coil3.compose.LocalPlatformContext
import coil3.SingletonImageLoader
import com.neonroute.mobile.ui.screens.CharactersScreen
import com.neonroute.mobile.ui.screens.ChatScreen
import com.neonroute.mobile.ui.screens.GallerySystemScreen
import com.neonroute.mobile.ui.screens.QrConnectScreen
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.NeonRouteTheme
import com.neonroute.mobile.ui.theme.rememberHapticTap

private data class ImagePreviewState(
    val urls: List<String>,
    val initialIndex: Int,
)

private enum class AppTab(val label: String) {
    CHAT("Чат"),
    CHARACTERS("Персонажи"),
    GALLERY_SYSTEM("Система"),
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
    var currentTab by remember { mutableStateOf(AppTab.CHAT) }
    var imagePreview by remember { mutableStateOf<ImagePreviewState?>(null) }
    val imeVisible = WindowInsets.isImeVisible
    val hapticTap = rememberHapticTap()

    val ctx = LocalContext.current
    LaunchedEffect(vm.imageLoader) {
        SingletonImageLoader.setSafe { vm.imageLoader }
    }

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
            onQrScanned = { vm.pairWithQr(it) },
        )
        return
    }

    Scaffold(
        containerColor = NeonPalette.BgDeep,
        snackbarHost = { SnackbarHost(snackbarHostState) },
        bottomBar = {
            if (!imeVisible) {
                NavigationBar(containerColor = NeonPalette.SurfaceGraphite) {
                    NavigationBarItem(
                        selected = currentTab == AppTab.CHAT,
                        onClick = {
                            hapticTap()
                            currentTab = AppTab.CHAT
                        },
                        icon = { Icon(Icons.Rounded.ChatBubbleOutline, contentDescription = null) },
                        label = { Text(AppTab.CHAT.label) },
                    )
                    NavigationBarItem(
                        selected = currentTab == AppTab.CHARACTERS,
                        onClick = {
                            hapticTap()
                            currentTab = AppTab.CHARACTERS
                            vm.refreshCharacters()
                        },
                        icon = { Icon(Icons.Rounded.Groups, contentDescription = null) },
                        label = { Text(AppTab.CHARACTERS.label) },
                    )
                    NavigationBarItem(
                        selected = currentTab == AppTab.GALLERY_SYSTEM,
                        onClick = {
                            hapticTap()
                            currentTab = AppTab.GALLERY_SYSTEM
                            vm.refreshSystemStatus()
                            vm.refreshGallery()
                            vm.refreshArtModels()
                        },
                        icon = { Icon(Icons.Rounded.Collections, contentDescription = null) },
                        label = { Text(AppTab.GALLERY_SYSTEM.label) },
                    )
                }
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
            when (currentTab) {
                AppTab.CHAT -> ChatScreen(
                    state = state,
                    resolveMediaUrl = vm.api::resolveMediaUrl,
                    onSend = vm::sendMessage,
                    onAbort = vm::abortChat,
                    onRegenerate = vm::regenerateLast,
                    onDeleteLast = vm::deleteLastMessage,
                    onSelectSession = vm::openSession,
                    onCreateAssistantSession = { vm.createNewSession(mode = "assistant") },
                    onGenerateSceneArt = vm::generateSceneArtForMessage,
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
                AppTab.CHARACTERS -> CharactersScreen(
                    characters = state.characters,
                    resolveMediaUrl = vm.api::resolveMediaUrl,
                    onRefresh = vm::refreshCharacters,
                    onStartRoleplay = { card ->
                        vm.createNewSession(mode = "roleplay", characterId = card.id, title = card.name)
                        currentTab = AppTab.CHAT
                    },
                )
                AppTab.GALLERY_SYSTEM -> GallerySystemScreen(
                    systemStatus = state.systemStatus,
                    connectionConfig = state.connectionConfig,
                    artModels = state.artModels,
                    activeArtModelId = state.activeArtModelId,
                    isSwitchingArtModel = state.isSwitchingArtModel,
                    galleryItems = state.galleryItems,
                    resolveMediaUrl = vm.api::resolveMediaUrl,
                    onRefresh = {
                        vm.refreshSystemStatus()
                        vm.refreshGallery()
                        vm.refreshArtModels()
                    },
                    onRefreshArtModels = { vm.refreshArtModels() },
                    onSelectArtModel = { vm.selectArtModel(it) },
                    onUnloadVram = vm::unloadVram,
                    onSaveConnectionSettings = vm::updateConnectionSettings,
                    onResetQr = vm::disconnectToQr,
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
            }
        }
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
