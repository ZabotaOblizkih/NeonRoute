package com.neonroute.mobile.ui.screens

import android.content.Context
import android.net.Uri
import android.os.Build
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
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
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.KeyboardArrowLeft
import androidx.compose.material.icons.automirrored.rounded.KeyboardArrowRight
import androidx.compose.material.icons.automirrored.rounded.OpenInNew
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Brush
import androidx.compose.material.icons.rounded.Cloud
import androidx.compose.material.icons.rounded.Delete
import androidx.compose.material.icons.rounded.Devices
import androidx.compose.material.icons.rounded.Image
import androidx.compose.material.icons.rounded.Info
import androidx.compose.material.icons.rounded.Person
import androidx.compose.material.icons.rounded.PhotoCamera
import androidx.compose.material.icons.rounded.Psychology
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Star
import androidx.compose.material.icons.rounded.Sync
import androidx.compose.material.icons.rounded.TheaterComedy
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import com.neonroute.mobile.BuildConfig
import com.neonroute.mobile.MainUiState
import com.neonroute.mobile.data.CachedCharacterEntry
import com.neonroute.mobile.data.CachedUserPersona
import com.neonroute.mobile.data.CloudSettingsConfig
import com.neonroute.mobile.data.ConnectionMode
import com.neonroute.mobile.data.RoutingMode
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap
import java.io.File
import java.util.UUID

enum class SettingsDestination(val title: String) {
    ROOT("Настройки"),
    PROFILE("Свои данные и РП-персона"),
    CHARACTER_EDITOR("РП-персонажи"),
    MEMORY("Память модели генерации"),
    CLOUD_LLM("Облачные модели и синхронизация"),
    IMAGE_GEN("Генерация картинок"),
    PC_CONNECTION("Подключение к серверу ПК"),
    ART_MODELS("Модель генерации арта"),
    ABOUT("О проекте"),
}

private const val FOURPDA_URL = "https://4pda.to/forum/index.php?showtopic=1129680&view=findpost&p=146037107"
private const val GITHUB_URL = "https://github.com/ZabotaOblizkih/NeonRoute"

private fun copyPickedAvatarToLocalFile(context: Context, uri: Uri, prefix: String): String? {
    return runCatching {
        val dir = File(context.filesDir, "local_avatars").apply { mkdirs() }
        val mime = context.contentResolver.getType(uri).orEmpty().lowercase()
        val ext = when {
            mime.contains("jpeg") || mime.contains("jpg") -> "jpg"
            mime.contains("webp") -> "webp"
            else -> "png"
        }
        val dest = File(dir, "${prefix}_${System.currentTimeMillis()}.$ext")
        context.contentResolver.openInputStream(uri)?.use { input ->
            dest.outputStream().use { output -> input.copyTo(output) }
        } ?: return null
        dest.absolutePath
    }.getOrNull()
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsHostScreen(
    destination: SettingsDestination,
    initialEditCharacterId: String?,
    state: MainUiState,
    cachedMemorySummary: String,
    resolveMediaUrl: (String?) -> String?,
    onNavigate: (SettingsDestination) -> Unit,
    onClose: () -> Unit,
    onSyncNow: () -> Unit,
    onSaveAssistantProfile: (name: String, bio: String, localAvatarPath: String?) -> Unit,
    onSavePersona: (CachedUserPersona, setAsActive: Boolean) -> Unit,
    onDeletePersona: (String) -> Unit,
    onSelectActivePersona: (String) -> Unit,
    onSaveCharacter: (CachedCharacterEntry) -> Unit,
    onDeleteCharacter: (String) -> Unit,
    onRefreshSessionCast: (String?) -> Unit,
    onSetRoutingMode: (RoutingMode) -> Unit,
    onToggleSyncFromServer: (Boolean) -> Unit,
    onSaveCloudSettings: (CloudSettingsConfig) -> Unit,
    onFetchCloudModels: () -> Unit,
    onSaveConnectionSettings: (ConnectionMode, String, String) -> Unit,
    onResetQr: () -> Unit,
    onRefreshArtModels: () -> Unit,
    onSelectArtModel: (String) -> Unit,
) {
    val hapticTap = rememberHapticTap()
    val handleBack = {
        if (destination == SettingsDestination.ROOT) {
            onClose()
        } else {
            onNavigate(SettingsDestination.ROOT)
        }
    }

    BackHandler(onBack = handleBack)

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(NeonPalette.BgDeep),
    ) {
        TopAppBar(
            title = {
                Text(
                    text = destination.title,
                    color = NeonPalette.TextPrimary,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            },
            navigationIcon = {
                IconButton(onClick = {
                    hapticTap()
                    handleBack()
                }) {
                    Icon(
                        imageVector = Icons.AutoMirrored.Rounded.KeyboardArrowLeft,
                        contentDescription = "Назад",
                        tint = NeonPalette.TextPrimary,
                    )
                }
            },
            colors = TopAppBarDefaults.topAppBarColors(containerColor = NeonPalette.SurfaceGraphite),
        )

        Column(
            modifier = Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            when (destination) {
                SettingsDestination.ROOT -> SettingsRootMenu(
                    state = state,
                    onNavigate = onNavigate,
                    onSyncNow = onSyncNow,
                )
                SettingsDestination.PROFILE -> ProfileSettingsSubScreen(
                    state = state,
                    resolveMediaUrl = resolveMediaUrl,
                    onSaveAssistantProfile = onSaveAssistantProfile,
                    onSavePersona = onSavePersona,
                    onDeletePersona = onDeletePersona,
                    onSelectActivePersona = onSelectActivePersona,
                    onSyncNow = onSyncNow,
                )
                SettingsDestination.CHARACTER_EDITOR -> CharacterEditorSubScreen(
                    state = state,
                    initialCharacterId = initialEditCharacterId,
                    resolveMediaUrl = resolveMediaUrl,
                    onSaveCharacter = onSaveCharacter,
                    onDeleteCharacter = onDeleteCharacter,
                    onSyncNow = onSyncNow,
                )
                SettingsDestination.MEMORY -> MemoryInspectorSubScreen(
                    state = state,
                    cachedMemorySummary = cachedMemorySummary,
                    onRefreshSessionCast = onRefreshSessionCast,
                    onSyncNow = onSyncNow,
                )
                SettingsDestination.CLOUD_LLM -> CloudLlmSyncSection(
                    connectionConfig = state.connectionConfig,
                    cloudSettings = state.cloudSettings,
                    isSyncingCloud = state.isSyncingCloud,
                    isFetchingCloudModels = state.isFetchingCloudModels,
                    onSetRoutingMode = onSetRoutingMode,
                    onToggleSyncFromServer = onToggleSyncFromServer,
                    onSyncNow = onSyncNow,
                    onSaveCloudSettings = onSaveCloudSettings,
                    onFetchCloudModels = onFetchCloudModels,
                )
                SettingsDestination.IMAGE_GEN -> ImageGenSettingsSection(
                    cloudSettings = state.cloudSettings,
                    onSaveCloudSettings = onSaveCloudSettings,
                )
                SettingsDestination.PC_CONNECTION -> PcConnectionSection(
                    connectionConfig = state.connectionConfig,
                    onSaveConnectionSettings = onSaveConnectionSettings,
                    onResetQr = {
                        onClose()
                        onResetQr()
                    },
                )
                SettingsDestination.ART_MODELS -> ServerArtModelSection(
                    isPcOnline = state.isPcOnline,
                    artModels = state.artModels,
                    activeArtModelId = state.activeArtModelId,
                    isSwitchingArtModel = state.isSwitchingArtModel,
                    onRefreshArtModels = onRefreshArtModels,
                    onSelectArtModel = onSelectArtModel,
                )
                SettingsDestination.ABOUT -> AboutSubScreen(state = state)
            }
            Spacer(Modifier.height(16.dp))
        }
    }
}

@Composable
fun SyncOfferBannerCard(
    isPcOnline: Boolean,
    pendingSyncCount: Int,
    isSyncing: Boolean,
    onSyncNow: () -> Unit,
    subtitleOverride: String? = null,
) {
    val hapticTap = rememberHapticTap()
    if (!isPcOnline && pendingSyncCount <= 0) return

    Surface(
        shape = RoundedCornerShape(14.dp),
        color = NeonPalette.SurfaceElevated,
        border = BorderStroke(
            1.dp,
            if (pendingSyncCount > 0 && isPcOnline) NeonPalette.AccentAmber else NeonPalette.BorderSubtle,
        ),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 14.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = when {
                        isPcOnline && pendingSyncCount > 0 -> "Доступна синхронизация ($pendingSyncCount)"
                        isPcOnline -> "Сервер ПК в сети"
                        else -> "Ожидают синхронизации: $pendingSyncCount"
                    },
                    style = MaterialTheme.typography.titleSmall,
                    color = if (isPcOnline && pendingSyncCount > 0) NeonPalette.AccentAmber else NeonPalette.TextPrimary,
                )
                Text(
                    text = subtitleOverride ?: when {
                        isPcOnline && pendingSyncCount > 0 -> "Локальные данные готовы к переносу на ПК"
                        isPcOnline -> "Обновить профиль, персонажей и память с ПК"
                        else -> "Изменения сохранены локально и перенесутся при подключении"
                    },
                    style = MaterialTheme.typography.bodySmall,
                    color = NeonPalette.TextSecondary,
                )
            }
            if (isPcOnline) {
                Button(
                    onClick = {
                        hapticTap()
                        onSyncNow()
                    },
                    enabled = !isSyncing,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = NeonPalette.AccentCyan,
                        contentColor = NeonPalette.BgDeep,
                    ),
                    shape = RoundedCornerShape(10.dp),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
                ) {
                    if (isSyncing) {
                        CircularProgressIndicator(
                            strokeWidth = 2.dp,
                            color = NeonPalette.BgDeep,
                            modifier = Modifier.size(15.dp),
                        )
                    } else {
                        Icon(Icons.Rounded.Sync, contentDescription = null, modifier = Modifier.size(16.dp))
                    }
                    Spacer(Modifier.width(5.dp))
                    Text("Синхр.", style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold)
                }
            }
        }
    }
}

@Composable
private fun SettingsRootMenu(
    state: MainUiState,
    onNavigate: (SettingsDestination) -> Unit,
    onSyncNow: () -> Unit,
) {
    SyncOfferBannerCard(
        isPcOnline = state.isPcOnline,
        pendingSyncCount = state.pendingSyncCount,
        isSyncing = state.isSyncingCloud,
        onSyncNow = onSyncNow,
    )

    SettingsSectionHeader("Профиль, персонажи и память")
    SettingsMenuItem(
        icon = Icons.Rounded.Person,
        accent = NeonPalette.AccentCyan,
        title = "Свои данные и РП-персона",
        subtitle = "${state.assistantUser.name} • РП: ${state.rpPersonas.firstOrNull { it.id == state.activePersonaId }?.name ?: "Игрок"}",
        onClick = { onNavigate(SettingsDestination.PROFILE) },
    )
    SettingsMenuItem(
        icon = Icons.Rounded.TheaterComedy,
        accent = NeonPalette.AccentRose,
        title = "Создание и редакция РП-персонажа",
        subtitle = "Карточек в кэше: ${state.characters.size} (доступно оффлайн)",
        onClick = { onNavigate(SettingsDestination.CHARACTER_EDITOR) },
    )
    SettingsMenuItem(
        icon = Icons.Rounded.Psychology,
        accent = NeonPalette.AccentEmerald,
        title = "Память модели генерации",
        subtitle = "Что модель знает о вас и текущей РП-сцене",
        onClick = { onNavigate(SettingsDestination.MEMORY) },
    )

    SettingsSectionHeader("Модели и подключения")
    SettingsMenuItem(
        icon = Icons.Rounded.Cloud,
        accent = NeonPalette.AccentCyan,
        title = "Облачные модели и синхронизация",
        subtitle = "${state.cloudSettings.routingMode.shortLabel} • ${state.cloudSettings.cloudLlmPreset}",
        onClick = { onNavigate(SettingsDestination.CLOUD_LLM) },
    )
    SettingsMenuItem(
        icon = Icons.Rounded.Image,
        accent = NeonPalette.AccentRose,
        title = "Генерация картинок",
        subtitle = state.cloudSettings.cloudImageModelId,
        onClick = { onNavigate(SettingsDestination.IMAGE_GEN) },
    )
    SettingsMenuItem(
        icon = Icons.Rounded.Devices,
        accent = NeonPalette.AccentCyan,
        title = "Подключение к серверу ПК",
        subtitle = state.connectionConfig?.activeBaseUrl?.ifBlank { "Не привязан" } ?: "Не привязан",
        onClick = { onNavigate(SettingsDestination.PC_CONNECTION) },
    )
    SettingsMenuItem(
        icon = Icons.Rounded.Brush,
        accent = NeonPalette.AccentAmber,
        title = "Модель генерации арта",
        subtitle = state.artModels.firstOrNull { it.id == state.activeArtModelId }?.name ?: state.activeArtModelId,
        onClick = { onNavigate(SettingsDestination.ART_MODELS) },
    )

    SettingsSectionHeader("Приложение")
    SettingsMenuItem(
        icon = Icons.Rounded.Info,
        accent = NeonPalette.TextSecondary,
        title = "О проекте",
        subtitle = "NeonRoute v${BuildConfig.VERSION_NAME} • 4PDA & GitHub",
        onClick = { onNavigate(SettingsDestination.ABOUT) },
    )
}

@Composable
private fun SettingsSectionHeader(text: String) {
    Text(
        text = text.uppercase(),
        style = MaterialTheme.typography.labelMedium,
        color = NeonPalette.TextSecondary,
        modifier = Modifier.padding(start = 4.dp, top = 6.dp, bottom = 2.dp),
    )
}

@Composable
fun SettingsMenuItem(
    icon: ImageVector,
    accent: Color,
    title: String,
    subtitle: String,
    onClick: () -> Unit,
) {
    val hapticTap = rememberHapticTap()
    Surface(
        onClick = {
            hapticTap()
            onClick()
        },
        shape = RoundedCornerShape(14.dp),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 14.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Surface(
                shape = RoundedCornerShape(10.dp),
                color = accent.copy(alpha = 0.14f),
                border = BorderStroke(1.dp, accent.copy(alpha = 0.35f)),
            ) {
                Icon(
                    imageVector = icon,
                    contentDescription = null,
                    tint = accent,
                    modifier = Modifier
                        .padding(8.dp)
                        .size(20.dp),
                )
            }
            Spacer(Modifier.width(12.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = title,
                    style = MaterialTheme.typography.bodyLarge.copy(fontWeight = FontWeight.Medium),
                    color = NeonPalette.TextPrimary,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                if (subtitle.isNotBlank()) {
                    Text(
                        text = subtitle,
                        style = MaterialTheme.typography.bodySmall,
                        color = NeonPalette.TextSecondary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            Icon(
                imageVector = Icons.AutoMirrored.Rounded.KeyboardArrowRight,
                contentDescription = null,
                tint = NeonPalette.TextSecondary,
            )
        }
    }
}

@Composable
private fun ProfileSettingsSubScreen(
    state: MainUiState,
    resolveMediaUrl: (String?) -> String?,
    onSaveAssistantProfile: (name: String, bio: String, localAvatarPath: String?) -> Unit,
    onSavePersona: (CachedUserPersona, setAsActive: Boolean) -> Unit,
    onDeletePersona: (String) -> Unit,
    onSelectActivePersona: (String) -> Unit,
    onSyncNow: () -> Unit,
) {
    val hapticTap = rememberHapticTap()
    val context = LocalContext.current

    SyncOfferBannerCard(
        isPcOnline = state.isPcOnline,
        pendingSyncCount = state.pendingSyncCount,
        isSyncing = state.isSyncingCloud,
        onSyncNow = onSyncNow,
    )

    // 1. Свои данные в режиме Ассистент («Элария»)
    var asstName by remember(state.assistantUser.name) { mutableStateOf(state.assistantUser.name) }
    var asstBio by remember(state.assistantUser.bio) { mutableStateOf(state.assistantUser.bio) }
    var asstLocalAvatar by remember(state.assistantUser.avatarPath) { mutableStateOf(state.assistantUser.avatarPath) }

    val asstAvatarPicker = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.GetContent()
    ) { uri ->
        if (uri != null) {
            copyPickedAvatarToLocalFile(context, uri, "asst")?.let { asstLocalAvatar = it }
        }
    }

    Surface(
        shape = RoundedCornerShape(16.dp),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                text = "Ваши данные (Ассистент «Элария»)",
                style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold),
                color = NeonPalette.TextPrimary,
            )
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                val avatarModel = asstLocalAvatar?.let { "file://$it" } ?: resolveMediaUrl(state.assistantUser.avatarUrl)
                Surface(
                    shape = CircleShape,
                    color = NeonPalette.SurfaceElevated,
                    border = BorderStroke(1.dp, NeonPalette.AccentCyan.copy(alpha = 0.5f)),
                    modifier = Modifier.size(56.dp),
                ) {
                    if (!avatarModel.isNullOrBlank()) {
                        AsyncImage(
                            model = avatarModel,
                            contentDescription = "Аватар пользователя",
                            contentScale = ContentScale.Crop,
                            modifier = Modifier.fillMaxSize(),
                        )
                    } else {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(Icons.Rounded.Person, contentDescription = null, tint = NeonPalette.AccentCyan)
                        }
                    }
                }
                OutlinedButton(
                    onClick = {
                        hapticTap()
                        asstAvatarPicker.launch("image/*")
                    },
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                ) {
                    Icon(Icons.Rounded.PhotoCamera, contentDescription = null, tint = NeonPalette.AccentCyan, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("Выбрать аватар", color = NeonPalette.TextPrimary)
                }
            }

            OutlinedTextField(
                value = asstName,
                onValueChange = { asstName = it },
                label = { Text("Ваше имя / обращение") },
                singleLine = true,
                colors = systemTextFieldColors(NeonPalette.AccentCyan),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = asstBio,
                onValueChange = { asstBio = it },
                label = { Text("О себе (<UserInfo>)") },
                minLines = 3,
                maxLines = 5,
                colors = systemTextFieldColors(NeonPalette.AccentCyan),
                modifier = Modifier.fillMaxWidth(),
            )
            Button(
                onClick = {
                    hapticTap()
                    onSaveAssistantProfile(asstName, asstBio, asstLocalAvatar)
                },
                colors = ButtonDefaults.buttonColors(
                    containerColor = NeonPalette.AccentCyan,
                    contentColor = NeonPalette.BgDeep,
                ),
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Сохранить свои данные", fontWeight = FontWeight.SemiBold)
            }
        }
    }

    // 2. РП-персоны игрока
    val personas = state.rpPersonas
    var editingPersonaId by remember(state.activePersonaId, personas.size) {
        mutableStateOf(
            personas.firstOrNull { it.id == state.activePersonaId }?.id
                ?: personas.firstOrNull()?.id
                ?: "persona_default"
        )
    }
    val selectedPersona = personas.firstOrNull { it.id == editingPersonaId } ?: CachedUserPersona(id = editingPersonaId)

    var pName by remember(selectedPersona.id, selectedPersona.updatedAt) { mutableStateOf(selectedPersona.name) }
    var pGender by remember(selectedPersona.id, selectedPersona.updatedAt) { mutableStateOf(selectedPersona.gender) }
    var pPersonality by remember(selectedPersona.id, selectedPersona.updatedAt) { mutableStateOf(selectedPersona.personality) }
    var pBackstory by remember(selectedPersona.id, selectedPersona.updatedAt) { mutableStateOf(selectedPersona.backstory.ifBlank { selectedPersona.bio }) }
    var pInventory by remember(selectedPersona.id, selectedPersona.updatedAt) { mutableStateOf(selectedPersona.inventory) }
    var pVisualDna by remember(selectedPersona.id, selectedPersona.updatedAt) { mutableStateOf(selectedPersona.visualDna) }
    var pOutfit by remember(selectedPersona.id, selectedPersona.updatedAt) { mutableStateOf(selectedPersona.outfit) }
    var pLocalAvatar by remember(selectedPersona.id, selectedPersona.updatedAt) { mutableStateOf(selectedPersona.avatarPath) }

    val personaAvatarPicker = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.GetContent()
    ) { uri ->
        if (uri != null) {
            copyPickedAvatarToLocalFile(context, uri, "rp_${selectedPersona.id}")?.let { pLocalAvatar = it }
        }
    }

    Surface(
        shape = RoundedCornerShape(16.dp),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "РП-персона игрока",
                    style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold),
                    color = NeonPalette.TextPrimary,
                )
                OutlinedButton(
                    onClick = {
                        hapticTap()
                        val newId = "persona_${UUID.randomUUID().toString().take(8)}"
                        val fresh = CachedUserPersona(
                            id = newId,
                            name = "Герой ${personas.size + 1}",
                            gender = "male",
                        )
                        onSavePersona(fresh, true)
                        editingPersonaId = newId
                    },
                    border = BorderStroke(1.dp, NeonPalette.AccentRose),
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                ) {
                    Icon(Icons.Rounded.Add, contentDescription = null, tint = NeonPalette.AccentRose, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("Новая", color = NeonPalette.AccentRose, style = MaterialTheme.typography.labelMedium)
                }
            }

            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                personas.forEach { p ->
                    val isEditing = p.id == editingPersonaId
                    val isPrimary = p.id == state.activePersonaId
                    FilterChip(
                        selected = isEditing,
                        onClick = {
                            hapticTap()
                            editingPersonaId = p.id
                        },
                        label = {
                            Text(
                                text = if (isPrimary) "★ ${p.name}" else p.name,
                                maxLines = 1,
                            )
                        },
                        colors = FilterChipDefaults.filterChipColors(
                            selectedContainerColor = NeonPalette.AccentRose.copy(alpha = 0.22f),
                            selectedLabelColor = NeonPalette.AccentRose,
                        ),
                    )
                }
            }

            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                val pAvModel = pLocalAvatar?.let { "file://$it" } ?: resolveMediaUrl(selectedPersona.avatarUrl)
                Surface(
                    shape = CircleShape,
                    color = NeonPalette.SurfaceElevated,
                    border = BorderStroke(1.dp, NeonPalette.AccentRose.copy(alpha = 0.5f)),
                    modifier = Modifier.size(52.dp),
                ) {
                    if (!pAvModel.isNullOrBlank()) {
                        AsyncImage(
                            model = pAvModel,
                            contentDescription = "Аватар персоны",
                            contentScale = ContentScale.Crop,
                            modifier = Modifier.fillMaxSize(),
                        )
                    } else {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(Icons.Rounded.Person, contentDescription = null, tint = NeonPalette.AccentRose)
                        }
                    }
                }
                OutlinedButton(
                    onClick = {
                        hapticTap()
                        personaAvatarPicker.launch("image/*")
                    },
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                ) {
                    Icon(Icons.Rounded.PhotoCamera, contentDescription = null, tint = NeonPalette.AccentRose, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("Аватар героя", color = NeonPalette.TextPrimary)
                }
            }

            OutlinedTextField(
                value = pName,
                onValueChange = { pName = it },
                label = { Text("Имя героя ({{user}})") },
                singleLine = true,
                colors = systemTextFieldColors(NeonPalette.AccentRose),
                modifier = Modifier.fillMaxWidth(),
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                listOf("male" to "♂ Мужской", "female" to "♀ Женский").forEach { (gId, label) ->
                    FilterChip(
                        selected = pGender.equals(gId, ignoreCase = true),
                        onClick = {
                            hapticTap()
                            pGender = gId
                        },
                        label = { Text(label) },
                        colors = FilterChipDefaults.filterChipColors(
                            selectedContainerColor = NeonPalette.AccentRose.copy(alpha = 0.22f),
                            selectedLabelColor = NeonPalette.AccentRose,
                        ),
                    )
                }
            }

            OutlinedTextField(
                value = pPersonality,
                onValueChange = { pPersonality = it },
                label = { Text("Характер и повадки") },
                minLines = 2,
                maxLines = 4,
                colors = systemTextFieldColors(NeonPalette.AccentRose),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = pBackstory,
                onValueChange = { pBackstory = it },
                label = { Text("Предыстория и описание") },
                minLines = 2,
                maxLines = 4,
                colors = systemTextFieldColors(NeonPalette.AccentRose),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = pInventory,
                onValueChange = { pInventory = it },
                label = { Text("Стартовый инвентарь") },
                singleLine = true,
                colors = systemTextFieldColors(NeonPalette.AccentRose),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = pVisualDna,
                onValueChange = { pVisualDna = it },
                label = { Text("Внешность (Visual DNA, EN теги)") },
                minLines = 2,
                maxLines = 3,
                colors = systemTextFieldColors(NeonPalette.AccentCyan),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = pOutfit,
                onValueChange = { pOutfit = it },
                label = { Text("Стартовая одежда (SD Outfit)") },
                singleLine = true,
                colors = systemTextFieldColors(NeonPalette.AccentCyan),
                modifier = Modifier.fillMaxWidth(),
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Button(
                    onClick = {
                        hapticTap()
                        val combinedBio = listOf(pPersonality.trim(), pBackstory.trim())
                            .filter { it.isNotEmpty() }
                            .joinToString("\n")
                        onSavePersona(
                            selectedPersona.copy(
                                name = pName.trim().ifBlank { "Игрок" },
                                gender = pGender,
                                personality = pPersonality.trim(),
                                backstory = pBackstory.trim(),
                                bio = combinedBio,
                                inventory = pInventory.trim(),
                                visualDna = pVisualDna.trim(),
                                outfit = pOutfit.trim(),
                                avatarPath = pLocalAvatar,
                            ),
                            selectedPersona.id == state.activePersonaId,
                        )
                    },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = NeonPalette.AccentRose,
                        contentColor = NeonPalette.BgDeep,
                    ),
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.weight(1f),
                ) {
                    Text("Сохранить персону", fontWeight = FontWeight.SemiBold)
                }

                if (selectedPersona.id != state.activePersonaId) {
                    OutlinedButton(
                        onClick = {
                            hapticTap()
                            onSelectActivePersona(selectedPersona.id)
                        },
                        border = BorderStroke(1.dp, NeonPalette.AccentCyan),
                    ) {
                        Icon(Icons.Rounded.Star, contentDescription = "Сделать основной", tint = NeonPalette.AccentCyan)
                    }
                }
                if (personas.size > 1) {
                    OutlinedButton(
                        onClick = {
                            hapticTap()
                            onDeletePersona(selectedPersona.id)
                        },
                        border = BorderStroke(1.dp, NeonPalette.DangerRed.copy(alpha = 0.6f)),
                    ) {
                        Icon(Icons.Rounded.Delete, contentDescription = "Удалить", tint = NeonPalette.DangerRed)
                    }
                }
            }
        }
    }
}

@Composable
private fun CharacterEditorSubScreen(
    state: MainUiState,
    initialCharacterId: String?,
    resolveMediaUrl: (String?) -> String?,
    onSaveCharacter: (CachedCharacterEntry) -> Unit,
    onDeleteCharacter: (String) -> Unit,
    onSyncNow: () -> Unit,
) {
    val hapticTap = rememberHapticTap()
    val context = LocalContext.current

    SyncOfferBannerCard(
        isPcOnline = state.isPcOnline,
        pendingSyncCount = state.pendingSyncCount,
        isSyncing = state.isSyncingCloud,
        onSyncNow = onSyncNow,
    )

    var selectedId by remember(initialCharacterId) {
        mutableStateOf(initialCharacterId ?: "new_${UUID.randomUUID().toString().take(8)}")
    }
    val existing = state.characters.firstOrNull { it.id == selectedId }

    var name by remember(selectedId, existing?.updatedAt) { mutableStateOf(existing?.name.orEmpty()) }
    var isMale by remember(selectedId, existing?.updatedAt) { mutableStateOf(existing?.isMale == true) }
    var tagsText by remember(selectedId, existing?.updatedAt) { mutableStateOf(existing?.tags?.joinToString(", ").orEmpty()) }
    var description by remember(selectedId, existing?.updatedAt) { mutableStateOf(existing?.description.orEmpty()) }
    var personality by remember(selectedId, existing?.updatedAt) { mutableStateOf(existing?.personality.orEmpty()) }
    var scenario by remember(selectedId, existing?.updatedAt) { mutableStateOf(existing?.scenario.orEmpty()) }
    var firstMes by remember(selectedId, existing?.updatedAt) { mutableStateOf(existing?.firstMes.orEmpty()) }
    var visualDna by remember(selectedId, existing?.updatedAt) { mutableStateOf(existing?.visualDna.orEmpty()) }
    var sceneryDna by remember(selectedId, existing?.updatedAt) { mutableStateOf(existing?.sceneryDna.orEmpty()) }
    var localAvatarPath by remember(selectedId, existing?.avatarUrl) {
        val rawAv = existing?.avatarUrl.orEmpty()
        mutableStateOf(if (rawAv.startsWith("file://")) rawAv.removePrefix("file://") else null)
    }

    val avatarPicker = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.GetContent()
    ) { uri ->
        if (uri != null) {
            copyPickedAvatarToLocalFile(context, uri, "char_$selectedId")?.let { localAvatarPath = it }
        }
    }

    Surface(
        shape = RoundedCornerShape(16.dp),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = if (existing == null) "Новый РП-персонаж" else "Редактирование: ${existing.name}",
                    style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold),
                    color = NeonPalette.TextPrimary,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                OutlinedButton(
                    onClick = {
                        hapticTap()
                        selectedId = "char_${UUID.randomUUID().toString().take(8)}"
                    },
                    border = BorderStroke(1.dp, NeonPalette.AccentCyan),
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                ) {
                    Icon(Icons.Rounded.Add, contentDescription = null, tint = NeonPalette.AccentCyan, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("Новый", color = NeonPalette.AccentCyan, style = MaterialTheme.typography.labelMedium)
                }
            }

            if (state.characters.isNotEmpty()) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    state.characters.forEach { ch ->
                        FilterChip(
                            selected = ch.id == selectedId,
                            onClick = {
                                hapticTap()
                                selectedId = ch.id
                            },
                            label = { Text(ch.name, maxLines = 1) },
                            colors = FilterChipDefaults.filterChipColors(
                                selectedContainerColor = NeonPalette.AccentRose.copy(alpha = 0.22f),
                                selectedLabelColor = NeonPalette.AccentRose,
                            ),
                        )
                    }
                }
            }

            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                val avModel = localAvatarPath?.let { "file://$it" } ?: existing?.avatarUrl?.let { resolveMediaUrl(it) }
                Surface(
                    shape = CircleShape,
                    color = NeonPalette.SurfaceElevated,
                    border = BorderStroke(1.dp, NeonPalette.AccentRose.copy(alpha = 0.5f)),
                    modifier = Modifier.size(56.dp),
                ) {
                    if (!avModel.isNullOrBlank()) {
                        AsyncImage(
                            model = avModel,
                            contentDescription = "Аватар персонажа",
                            contentScale = ContentScale.Crop,
                            modifier = Modifier.fillMaxSize(),
                        )
                    } else {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(Icons.Rounded.TheaterComedy, contentDescription = null, tint = NeonPalette.AccentRose)
                        }
                    }
                }
                OutlinedButton(
                    onClick = {
                        hapticTap()
                        avatarPicker.launch("image/*")
                    },
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                ) {
                    Icon(Icons.Rounded.PhotoCamera, contentDescription = null, tint = NeonPalette.AccentRose, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("Аватар персонажа", color = NeonPalette.TextPrimary)
                }
            }

            OutlinedTextField(
                value = name,
                onValueChange = { name = it },
                label = { Text("Имя персонажа *") },
                singleLine = true,
                colors = systemTextFieldColors(NeonPalette.AccentRose),
                modifier = Modifier.fillMaxWidth(),
            )

            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(
                    selected = !isMale,
                    onClick = {
                        hapticTap()
                        isMale = false
                    },
                    label = { Text("♀ Женский") },
                    colors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = NeonPalette.AccentRose.copy(alpha = 0.22f),
                        selectedLabelColor = NeonPalette.AccentRose,
                    ),
                )
                FilterChip(
                    selected = isMale,
                    onClick = {
                        hapticTap()
                        isMale = true
                    },
                    label = { Text("♂ Мужской") },
                    colors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = NeonPalette.AccentCyanMuted,
                        selectedLabelColor = NeonPalette.AccentCyan,
                    ),
                )
            }

            OutlinedTextField(
                value = tagsText,
                onValueChange = { tagsText = it },
                label = { Text("Теги (через запятую)") },
                singleLine = true,
                colors = systemTextFieldColors(NeonPalette.AccentRose),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = description,
                onValueChange = { description = it },
                label = { Text("Описание и внешность") },
                minLines = 3,
                maxLines = 5,
                colors = systemTextFieldColors(NeonPalette.AccentRose),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = personality,
                onValueChange = { personality = it },
                label = { Text("Характер") },
                minLines = 2,
                maxLines = 4,
                colors = systemTextFieldColors(NeonPalette.AccentRose),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = scenario,
                onValueChange = { scenario = it },
                label = { Text("Сценарий / завязка") },
                minLines = 2,
                maxLines = 4,
                colors = systemTextFieldColors(NeonPalette.AccentRose),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = firstMes,
                onValueChange = { firstMes = it },
                label = { Text("Приветствие (первое сообщение)") },
                minLines = 2,
                maxLines = 4,
                colors = systemTextFieldColors(NeonPalette.AccentRose),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = visualDna,
                onValueChange = { visualDna = it },
                label = { Text("Visual DNA (теги внешности для артов)") },
                minLines = 2,
                maxLines = 3,
                colors = systemTextFieldColors(NeonPalette.AccentCyan),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = sceneryDna,
                onValueChange = { sceneryDna = it },
                label = { Text("Scenery DNA (теги окружения/фона)") },
                singleLine = true,
                colors = systemTextFieldColors(NeonPalette.AccentCyan),
                modifier = Modifier.fillMaxWidth(),
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Button(
                    onClick = {
                        hapticTap()
                        val cleanName = name.trim().ifBlank { "Новый персонаж" }
                        val parsedTags = tagsText.split(",").map { it.trim() }.filter { it.isNotEmpty() }
                        val effectiveId = existing?.id ?: selectedId.replace("new_", "char_")
                        onSaveCharacter(
                            CachedCharacterEntry(
                                id = effectiveId,
                                name = cleanName,
                                avatarUrl = existing?.avatarUrl ?: "/media/character-avatar/$effectiveId",
                                localAvatarPath = localAvatarPath,
                                archetype = existing?.archetype ?: "Персонаж",
                                author = existing?.author,
                                description = description.trim(),
                                personality = personality.trim().ifBlank { null },
                                scenario = scenario.trim().ifBlank { null },
                                firstMes = firstMes.trim().ifBlank { null },
                                mesExample = existing?.mesExample,
                                visualDna = visualDna.trim().ifBlank { null },
                                sceneryDna = sceneryDna.trim().ifBlank { null },
                                systemPrompt = existing?.systemPrompt,
                                isMale = isMale,
                                tags = parsedTags,
                                baseUpdatedAt = existing?.updatedAt,
                            )
                        )
                        selectedId = effectiveId
                    },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = NeonPalette.AccentRose,
                        contentColor = NeonPalette.BgDeep,
                    ),
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.weight(1f),
                ) {
                    Text("Сохранить персонажа", fontWeight = FontWeight.SemiBold)
                }

                if (existing != null) {
                    OutlinedButton(
                        onClick = {
                            hapticTap()
                            onDeleteCharacter(existing.id)
                            selectedId = "char_${UUID.randomUUID().toString().take(8)}"
                        },
                        border = BorderStroke(1.dp, NeonPalette.DangerRed.copy(alpha = 0.6f)),
                    ) {
                        Icon(Icons.Rounded.Delete, contentDescription = "Удалить персонажа", tint = NeonPalette.DangerRed)
                    }
                }
            }
        }
    }
}

@Composable
private fun MemoryInspectorSubScreen(
    state: MainUiState,
    cachedMemorySummary: String,
    onRefreshSessionCast: (String?) -> Unit,
    onSyncNow: () -> Unit,
) {
    val hapticTap = rememberHapticTap()
    val rpSessions = state.sessions.filter { it.mode == "roleplay" }
    var inspectedSessionId by remember(state.activeSession?.id, rpSessions.size) {
        mutableStateOf(
            state.activeSession?.takeIf { it.mode == "roleplay" }?.id
                ?: state.activeSessionCast?.sessionId?.takeIf { it.isNotBlank() }
                ?: rpSessions.firstOrNull()?.id
        )
    }

    LaunchedEffect(inspectedSessionId) {
        if (!inspectedSessionId.isNullOrBlank()) {
            onRefreshSessionCast(inspectedSessionId)
        }
    }

    SyncOfferBannerCard(
        isPcOnline = state.isPcOnline,
        pendingSyncCount = state.pendingSyncCount,
        isSyncing = state.isSyncingCloud,
        onSyncNow = onSyncNow,
        subtitleOverride = if (state.isPcOnline) {
            "Нажмите для синхронизации памяти, профиля и персонажей с ПК"
        } else {
            "ПК не в сети — показан последний сохранённый снимок"
        },
    )

    // 1. Память о пользователе
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                text = "Что модель помнит о вас",
                style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold),
                color = NeonPalette.AccentCyan,
            )

            val know = state.userKnowledge
            val summaryText = know.editableSummary.ifBlank { cachedMemorySummary }
            if (summaryText.isNotBlank()) {
                MemoryFieldBox(label = "Сводка памяти (MemoryDB)", value = summaryText)
            } else {
                Text(
                    text = "Сводка памяти пока пуста — пообщайтесь с Ассистентом или синхронизируйтесь с ПК.",
                    style = MaterialTheme.typography.bodySmall,
                    color = NeonPalette.TextSecondary,
                )
            }

            if (know.dossierSections.isNotEmpty()) {
                know.dossierSections.forEach { (key, value) ->
                    if (value.isNotBlank()) {
                        MemoryFieldBox(label = key, value = value)
                    }
                }
            }

            if (know.facts.isNotEmpty()) {
                Text(
                    text = "Запомненные факты (${know.facts.size}):",
                    style = MaterialTheme.typography.labelMedium,
                    color = NeonPalette.TextSecondary,
                )
                know.facts.takeLast(12).forEach { item ->
                    Text(
                        text = "• ${item.fact}",
                        style = MaterialTheme.typography.bodySmall,
                        color = NeonPalette.TextPrimary,
                    )
                }
            }
        }
    }

    // 2. Память модели генерации о текущей РП-сцене
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "Память модели генерации о сцене",
                    style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold),
                    color = NeonPalette.AccentRose,
                    modifier = Modifier.weight(1f),
                )
                IconButton(onClick = {
                    hapticTap()
                    onRefreshSessionCast(inspectedSessionId)
                }) {
                    Icon(Icons.Rounded.Refresh, contentDescription = "Обновить слепок сцены", tint = NeonPalette.AccentRose)
                }
            }

            if (rpSessions.isNotEmpty()) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    rpSessions.take(8).forEach { sess ->
                        FilterChip(
                            selected = sess.id == inspectedSessionId,
                            onClick = {
                                hapticTap()
                                inspectedSessionId = sess.id
                            },
                            label = { Text(sess.title, maxLines = 1) },
                            colors = FilterChipDefaults.filterChipColors(
                                selectedContainerColor = NeonPalette.AccentRose.copy(alpha = 0.22f),
                                selectedLabelColor = NeonPalette.AccentRose,
                            ),
                        )
                    }
                }
            }

            val cast = state.activeSessionCast
            if (cast == null) {
                Text(
                    text = "Откройте или выберите РП-сессию, чтобы увидеть активную сцену, Visual DNA и состояние персонажей.",
                    style = MaterialTheme.typography.bodySmall,
                    color = NeonPalette.TextSecondary,
                )
            } else {
                if (cast.companion.isNotBlank()) {
                    MemoryFieldBox("Активный спутник", "${cast.companion} (${cast.relationshipState.ifBlank { "—" }})")
                }
                if (cast.location.isNotBlank()) {
                    MemoryFieldBox("Локация и цель", "${cast.location} • ${cast.quest}")
                }
                if (cast.visualDna.isNotBlank()) {
                    MemoryFieldBox("Visual DNA спутника (для артов)", cast.visualDna)
                }
                if (cast.currentOutfit.isNotBlank()) {
                    MemoryFieldBox("Текущая одежда в сцене", cast.currentOutfit)
                }
                if (cast.locationDna.isNotBlank() || cast.sceneAmbience.isNotBlank()) {
                    MemoryFieldBox(
                        "Окружение / Location DNA",
                        listOf(cast.locationDna, cast.sceneAmbience).filter { it.isNotBlank() }.joinToString("\n"),
                    )
                }
                if (cast.playerState.name.isNotBlank()) {
                    val pInfo = buildList {
                        add("${cast.playerState.name} (${cast.playerState.gender.ifBlank { "—" }})")
                        if (cast.playerState.visualDna.isNotBlank()) add("DNA: ${cast.playerState.visualDna}")
                        if (cast.playerState.outfit.isNotBlank()) add("Одежда: ${cast.playerState.outfit}")
                    }.joinToString("\n")
                    MemoryFieldBox("Профиль игрока в сцене", pInfo)
                }
                if (cast.mutations.isNotEmpty()) {
                    MemoryFieldBox("Следы / мутации сцены", cast.mutations.joinToString(", "))
                }
                if (cast.worldState.isNotEmpty()) {
                    MemoryFieldBox("Состояние мира", cast.worldState.joinToString("\n• ", prefix = "• "))
                }
                if (cast.entities.isNotEmpty()) {
                    val entSummary = cast.entities.joinToString("\n") { e ->
                        val dnaPart = if (e.visualDna.isNotBlank()) " [${e.visualDna}]" else ""
                        "• ${e.name} (${e.role}, ${e.vitalStatus})$dnaPart"
                    }
                    MemoryFieldBox("Участники сцены", entSummary)
                }
            }
        }
    }
}

@Composable
private fun MemoryFieldBox(label: String, value: String) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(NeonPalette.BgDeep)
            .padding(horizontal = 10.dp, vertical = 8.dp),
    ) {
        Text(label, style = MaterialTheme.typography.labelSmall, color = NeonPalette.TextSecondary)
        Spacer(Modifier.height(2.dp))
        Text(value, style = MaterialTheme.typography.bodySmall, color = NeonPalette.TextPrimary)
    }
}

@Composable
private fun AboutSubScreen(state: MainUiState) {
    val hapticTap = rememberHapticTap()
    val uriHandler = LocalUriHandler.current

    Surface(
        shape = RoundedCornerShape(16.dp),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text(
                text = "NeonRoute Mobile v${BuildConfig.VERSION_NAME}",
                style = MaterialTheme.typography.titleLarge.copy(fontWeight = FontWeight.Bold),
                color = NeonPalette.AccentCyan,
            )
            Text(
                text = "Мобильный клиент мультимодального ИИ-оркестратора • Ассистент «Элария», РП-чат и генерация артов",
                style = MaterialTheme.typography.bodySmall,
                color = NeonPalette.TextSecondary,
            )

            AboutBadgeCard(
                title = "РАЗРАБОТЧИК И ПАРТНЁР",
                body = "Разработчик: ZabotaOblizkih\nПартнёр разработки: Google Antigravity",
            )
            AboutBadgeCard(
                title = "АРХИТЕКТУРА И ДВИЖКИ",
                body = "• Режимы: Ассистент «Элария» и Ролевой чат (Tavern/Chub)\n" +
                    "• Гибридный контур: ПК-шлюз (llama-server + SD Forge + Silero/GigaAM) или автономный Cloud API\n" +
                    "• Двусторонняя синхронизация сессий, профиля, РП-персон и персонажей",
            )
            AboutBadgeCard(
                title = "ТЕХНОЛОГИЧЕСКИЙ СТЕК",
                body = "Kotlin • Jetpack Compose Material 3 • OkHttp SSE • Coil 3 • EncryptedSharedPreferences • " +
                    "Android ${Build.VERSION.RELEASE} (SDK ${Build.VERSION.SDK_INT}) • " +
                    if (state.isPcOnline) "ПК онлайн" else "Автономный режим",
                monospace = true,
            )
        }
    }

    Surface(
        shape = RoundedCornerShape(16.dp),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                text = "СООБЩЕСТВО И ИСХОДНЫЙ КОД",
                style = MaterialTheme.typography.labelMedium,
                color = NeonPalette.TextSecondary,
            )
            OutlinedButton(
                onClick = {
                    hapticTap()
                    runCatching { uriHandler.openUri(FOURPDA_URL) }
                },
                border = BorderStroke(1.dp, NeonPalette.AccentCyan),
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Icon(Icons.AutoMirrored.Rounded.OpenInNew, contentDescription = null, tint = NeonPalette.AccentCyan, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(6.dp))
                Text("Тема проекта на 4PDA", color = NeonPalette.AccentCyan)
            }
            OutlinedButton(
                onClick = {
                    hapticTap()
                    runCatching { uriHandler.openUri(GITHUB_URL) }
                },
                border = BorderStroke(1.dp, NeonPalette.AccentRose),
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Icon(Icons.AutoMirrored.Rounded.OpenInNew, contentDescription = null, tint = NeonPalette.AccentRose, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(6.dp))
                Text("GitHub: ZabotaOblizkih/NeonRoute", color = NeonPalette.AccentRose)
            }
        }
    }
}

@Composable
private fun AboutBadgeCard(
    title: String,
    body: String,
    monospace: Boolean = false,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(NeonPalette.BgDeep)
            .padding(10.dp),
    ) {
        Text(
            text = title,
            style = MaterialTheme.typography.labelSmall,
            color = NeonPalette.TextSecondary,
        )
        Spacer(Modifier.height(4.dp))
        Text(
            text = body,
            style = if (monospace) {
                MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace)
            } else {
                MaterialTheme.typography.bodySmall
            },
            color = NeonPalette.TextPrimary,
        )
    }
}
