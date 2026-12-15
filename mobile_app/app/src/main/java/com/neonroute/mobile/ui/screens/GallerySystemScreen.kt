package com.neonroute.mobile.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Brush
import androidx.compose.material.icons.rounded.Cloud
import androidx.compose.material.icons.rounded.DeleteSweep
import androidx.compose.material.icons.rounded.Devices
import androidx.compose.material.icons.rounded.Image
import androidx.compose.material.icons.rounded.Person
import androidx.compose.material.icons.rounded.Psychology
import androidx.compose.material.icons.rounded.QrCodeScanner
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.neonroute.mobile.data.ArtModelItemDto
import com.neonroute.mobile.data.CloudSettingsConfig
import com.neonroute.mobile.data.ConnectionConfig
import com.neonroute.mobile.data.SystemStatusResponse
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap
import kotlin.math.roundToInt

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun GallerySystemScreen(
    systemStatus: SystemStatusResponse?,
    connectionConfig: ConnectionConfig?,
    cloudSettings: CloudSettingsConfig,
    activeChatMode: String,
    isPcOnline: Boolean,
    isSyncingCloud: Boolean,
    syncStatusText: String,
    pendingSyncCount: Int,
    artModels: List<ArtModelItemDto>,
    activeArtModelId: String,
    onRefresh: () -> Unit,
    onOpenSettings: () -> Unit,
    onOpenSection: (SettingsDestination) -> Unit,
    onSetActiveChatMode: (String) -> Unit,
    onUnloadVram: () -> Unit,
    onResetQr: () -> Unit,
    onSyncNow: () -> Unit,
) {
    val hapticTap = rememberHapticTap()

    Column(modifier = Modifier.fillMaxSize()) {
        TopAppBar(
            title = { Text("Система", color = NeonPalette.TextPrimary) },
            actions = {
                IconButton(onClick = {
                    hapticTap()
                    onRefresh()
                }) {
                    Icon(Icons.Rounded.Refresh, contentDescription = "Обновить", tint = NeonPalette.TextPrimary)
                }
                IconButton(onClick = {
                    hapticTap()
                    onOpenSettings()
                }) {
                    Icon(Icons.Rounded.Settings, contentDescription = "Настройки", tint = NeonPalette.AccentCyan)
                }
            },
            colors = TopAppBarDefaults.topAppBarColors(containerColor = NeonPalette.SurfaceGraphite),
        )

        LazyVerticalGrid(
            columns = GridCells.Fixed(2),
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(12.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            // 1. Режим чата (Ассистент / РП-чат)
            item(span = { GridItemSpan(2) }) {
                Surface(
                    shape = RoundedCornerShape(16.dp),
                    color = NeonPalette.SurfaceGraphite,
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(modifier = Modifier.padding(14.dp)) {
                        Text(
                            text = "Режим чата (ПК и кнопка «+»)",
                            style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold),
                            color = NeonPalette.TextPrimary,
                        )
                        Spacer(Modifier.height(4.dp))
                        Text(
                            text = if (activeChatMode == "roleplay") {
                                "Активен РП-чат • новые сессии создаются в ролевом режиме"
                            } else {
                                "Активен Ассистент («Элария») • новые сессии создаются в режиме ассистента"
                            },
                            style = MaterialTheme.typography.bodySmall,
                            color = NeonPalette.TextSecondary,
                        )
                        Spacer(Modifier.height(10.dp))
                        Surface(
                            shape = RoundedCornerShape(22.dp),
                            color = NeonPalette.BgDeep,
                            border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(4.dp),
                                horizontalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                val modeOptions = listOf(
                                    Triple("assistant", "Ассистент", NeonPalette.AccentCyan),
                                    Triple("roleplay", "РП-чат", NeonPalette.AccentRose),
                                )
                                modeOptions.forEach { (modeId, label, accent) ->
                                    val selected = activeChatMode == modeId
                                    Box(
                                        modifier = Modifier
                                            .weight(1f)
                                            .clip(RoundedCornerShape(18.dp))
                                            .background(if (selected) accent else Color.Transparent)
                                            .clickable {
                                                hapticTap()
                                                onSetActiveChatMode(modeId)
                                            }
                                            .padding(vertical = 8.dp, horizontal = 6.dp),
                                        contentAlignment = Alignment.Center,
                                    ) {
                                        Text(
                                            text = label,
                                            style = MaterialTheme.typography.labelMedium.copy(
                                                fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium
                                            ),
                                            color = if (selected) NeonPalette.BgDeep else NeonPalette.TextSecondary,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // 2. Статус синхронизации и быстрое предложение синка
            item(span = { GridItemSpan(2) }) {
                Surface(
                    shape = RoundedCornerShape(14.dp),
                    color = NeonPalette.SurfaceGraphite,
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(
                        modifier = Modifier.padding(14.dp),
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Box(
                                modifier = Modifier
                                    .size(10.dp)
                                    .clip(CircleShape)
                                    .background(
                                        when {
                                            isPcOnline -> NeonPalette.AccentEmerald
                                            cloudSettings.hasConfiguredCloudLlm -> NeonPalette.AccentCyan
                                            else -> NeonPalette.AccentAmber
                                        }
                                    ),
                            )
                            Spacer(Modifier.width(10.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = "Статус синхронизации",
                                    style = MaterialTheme.typography.titleSmall,
                                    color = NeonPalette.TextPrimary,
                                )
                                Text(
                                    text = syncStatusText,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = NeonPalette.TextSecondary,
                                )
                            }
                        }

                        SyncOfferBannerCard(
                            isPcOnline = isPcOnline,
                            pendingSyncCount = pendingSyncCount,
                            isSyncing = isSyncingCloud,
                            onSyncNow = onSyncNow,
                        )
                    }
                }
            }

            // 3. Телеметрия ПК / VRAM
            item(span = { GridItemSpan(2) }) {
                Surface(
                    shape = RoundedCornerShape(14.dp),
                    color = NeonPalette.SurfaceGraphite,
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(modifier = Modifier.padding(14.dp)) {
                        Text(
                            text = systemStatus?.telemetry?.gpuName ?: "GPU / Телеметрия ПК",
                            style = MaterialTheme.typography.titleMedium,
                            color = NeonPalette.AccentCyan,
                        )
                        Spacer(Modifier.height(10.dp))

                        if (systemStatus != null) {
                            val tel = systemStatus.telemetry
                            Text(
                                text = "VRAM: ${tel.vramUsedMb.roundToInt()} / ${tel.vramTotalMb.roundToInt()} МБ (${tel.vramPercent.roundToInt()}%)",
                                style = MaterialTheme.typography.bodySmall,
                                color = NeonPalette.TextPrimary,
                            )
                            Spacer(Modifier.height(4.dp))
                            LinearProgressIndicator(
                                progress = { (tel.vramPercent / 100f).coerceIn(0f, 1f) },
                                color = NeonPalette.AccentCyan,
                                trackColor = NeonPalette.BgDeep,
                                modifier = Modifier.fillMaxWidth(),
                            )
                            Spacer(Modifier.height(8.dp))

                            Text(
                                text = "RAM: ${tel.ramUsedMb.roundToInt()} / ${tel.ramTotalMb.roundToInt()} МБ (${tel.ramPercent.roundToInt()}%)",
                                style = MaterialTheme.typography.bodySmall,
                                color = NeonPalette.TextPrimary,
                            )
                            Spacer(Modifier.height(4.dp))
                            LinearProgressIndicator(
                                progress = { (tel.ramPercent / 100f).coerceIn(0f, 1f) },
                                color = NeonPalette.AccentRose,
                                trackColor = NeonPalette.BgDeep,
                                modifier = Modifier.fillMaxWidth(),
                            )
                            Spacer(Modifier.height(10.dp))

                            systemStatus.services.forEach { svc ->
                                Row(
                                    modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                ) {
                                    Text(svc.name, style = MaterialTheme.typography.bodySmall, color = NeonPalette.TextSecondary)
                                    Text(
                                        text = if (svc.isOnline) "ONLINE" else "OFFLINE",
                                        style = MaterialTheme.typography.labelMedium,
                                        color = if (svc.isOnline) NeonPalette.AccentEmerald else NeonPalette.DangerRed,
                                    )
                                }
                            }
                        } else {
                            Text(
                                text = if (isPcOnline) "Загрузка телеметрии..." else "ПК не в сети — работает автономный контур",
                                style = MaterialTheme.typography.bodySmall,
                                color = NeonPalette.TextSecondary,
                            )
                        }

                        Spacer(Modifier.height(12.dp))
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Button(
                                onClick = {
                                    hapticTap()
                                    onUnloadVram()
                                },
                                enabled = isPcOnline,
                                colors = ButtonDefaults.buttonColors(
                                    containerColor = NeonPalette.SurfaceElevated,
                                    contentColor = NeonPalette.AccentCyan,
                                ),
                                modifier = Modifier.weight(1f),
                            ) {
                                Icon(Icons.Rounded.DeleteSweep, contentDescription = null)
                                Spacer(Modifier.width(6.dp))
                                Text("Выгрузить VRAM")
                            }
                            OutlinedButton(
                                onClick = {
                                    hapticTap()
                                    onResetQr()
                                },
                                border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                            ) {
                                Icon(Icons.Rounded.QrCodeScanner, contentDescription = "Переподключить QR")
                            }
                        }
                    }
                }
            }

            // 4. Быстрые переходы в вынесенные подменю настроек
            item(span = { GridItemSpan(2) }) {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        text = "ПОДМЕНЮ НАСТРОЕК",
                        style = MaterialTheme.typography.labelMedium,
                        color = NeonPalette.TextSecondary,
                        modifier = Modifier.padding(start = 4.dp, top = 2.dp),
                    )
                    SettingsMenuItem(
                        icon = Icons.Rounded.Cloud,
                        accent = NeonPalette.AccentCyan,
                        title = "Облачные модели и синхронизация",
                        subtitle = "${cloudSettings.routingMode.shortLabel} • ${cloudSettings.cloudLlmPreset}",
                        onClick = { onOpenSection(SettingsDestination.CLOUD_LLM) },
                    )
                    SettingsMenuItem(
                        icon = Icons.Rounded.Image,
                        accent = NeonPalette.AccentRose,
                        title = "Генерация картинок",
                        subtitle = cloudSettings.cloudImageModelId,
                        onClick = { onOpenSection(SettingsDestination.IMAGE_GEN) },
                    )
                    SettingsMenuItem(
                        icon = Icons.Rounded.Devices,
                        accent = NeonPalette.AccentCyan,
                        title = "Подключение к серверу ПК",
                        subtitle = connectionConfig?.activeBaseUrl?.ifBlank { "Настроить LAN / VPN / QR" } ?: "Не привязан",
                        onClick = { onOpenSection(SettingsDestination.PC_CONNECTION) },
                    )
                    SettingsMenuItem(
                        icon = Icons.Rounded.Brush,
                        accent = NeonPalette.AccentAmber,
                        title = "Модель генерации арта",
                        subtitle = artModels.firstOrNull { it.id == activeArtModelId }?.name ?: activeArtModelId,
                        onClick = { onOpenSection(SettingsDestination.ART_MODELS) },
                    )
                    SettingsMenuItem(
                        icon = Icons.Rounded.Person,
                        accent = NeonPalette.AccentCyan,
                        title = "Свои данные и РП-персона",
                        subtitle = "Имя, bio, пол и внешность игрока",
                        onClick = { onOpenSection(SettingsDestination.PROFILE) },
                    )
                    SettingsMenuItem(
                        icon = Icons.Rounded.Psychology,
                        accent = NeonPalette.AccentEmerald,
                        title = "Память модели генерации",
                        subtitle = "Факты о пользователе и слепок РП-сцены",
                        onClick = { onOpenSection(SettingsDestination.MEMORY) },
                    )
                }
            }
        }
    }
}
