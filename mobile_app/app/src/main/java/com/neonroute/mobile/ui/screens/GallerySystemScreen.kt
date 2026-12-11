package com.neonroute.mobile.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Check
import androidx.compose.material.icons.rounded.DeleteSweep
import androidx.compose.material.icons.rounded.Download
import androidx.compose.material.icons.rounded.QrCodeScanner
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Share
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import com.neonroute.mobile.data.ArtGalleryItemDto
import com.neonroute.mobile.data.ArtModelItemDto
import com.neonroute.mobile.data.ConnectionConfig
import com.neonroute.mobile.data.ConnectionMode
import com.neonroute.mobile.data.SystemStatusResponse
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap
import kotlin.math.roundToInt

@OptIn(ExperimentalMaterial3Api::class, ExperimentalFoundationApi::class)
@Composable
fun GallerySystemScreen(
    systemStatus: SystemStatusResponse?,
    connectionConfig: ConnectionConfig?,
    artModels: List<ArtModelItemDto>,
    activeArtModelId: String,
    isSwitchingArtModel: Boolean,
    galleryItems: List<ArtGalleryItemDto>,
    resolveMediaUrl: (String?) -> String?,
    onRefresh: () -> Unit,
    onRefreshArtModels: () -> Unit,
    onSelectArtModel: (String) -> Unit,
    onUnloadVram: () -> Unit,
    onSaveConnectionSettings: (ConnectionMode, String, String) -> Unit,
    onResetQr: () -> Unit,
    onOpenImage: (String) -> Unit,
    onDownloadImage: (String) -> Unit,
    onShareImage: (String) -> Unit,
) {
    val hapticTap = rememberHapticTap()
    Column(modifier = Modifier.fillMaxSize()) {
        TopAppBar(
            title = { Text("Галерея и Система", color = NeonPalette.TextPrimary) },
            actions = {
                IconButton(onClick = {
                    hapticTap()
                    onRefresh()
                }) {
                    Icon(Icons.Rounded.Refresh, contentDescription = "Обновить", tint = NeonPalette.TextPrimary)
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
            item(span = { GridItemSpan(2) }) {
                Surface(
                    shape = RoundedCornerShape(14.dp),
                    color = NeonPalette.SurfaceGraphite,
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(modifier = Modifier.padding(14.dp)) {
                        Text(
                            text = systemStatus?.telemetry?.gpuName ?: "GPU / Телеметрия",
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

            item(span = { GridItemSpan(2) }) {
                var selectedMode by remember(connectionConfig?.mode) {
                    mutableStateOf(connectionConfig?.mode ?: ConnectionMode.AUTO)
                }
                var localInput by remember(connectionConfig?.localUrl) {
                    mutableStateOf(connectionConfig?.localUrl.orEmpty())
                }
                var vpnInput by remember(connectionConfig?.vpnUrl) {
                    mutableStateOf(connectionConfig?.vpnUrl.orEmpty())
                }

                Surface(
                    shape = RoundedCornerShape(14.dp),
                    color = NeonPalette.SurfaceGraphite,
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(modifier = Modifier.padding(14.dp)) {
                        Text(
                            text = "Подключение к серверу",
                            style = MaterialTheme.typography.titleMedium,
                            color = NeonPalette.TextPrimary,
                        )
                        if (!connectionConfig?.activeBaseUrl.isNullOrBlank()) {
                            Text(
                                text = "Активный адрес: ${connectionConfig?.activeBaseUrl}",
                                style = MaterialTheme.typography.bodySmall,
                                color = NeonPalette.AccentCyan,
                            )
                        }
                        Spacer(Modifier.height(8.dp))
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            ConnectionMode.entries.forEach { mode ->
                                FilterChip(
                                    selected = selectedMode == mode,
                                    onClick = {
                                        hapticTap()
                                        selectedMode = mode
                                    },
                                    label = { Text(mode.label) },
                                )
                            }
                        }
                        Spacer(Modifier.height(8.dp))
                        OutlinedTextField(
                            value = localInput,
                            onValueChange = { localInput = it },
                            label = { Text("Локальный URL (LAN)") },
                            singleLine = true,
                            colors = OutlinedTextFieldDefaults.colors(
                                focusedBorderColor = NeonPalette.AccentCyan,
                                unfocusedBorderColor = NeonPalette.BorderSubtle,
                                focusedTextColor = NeonPalette.TextPrimary,
                                unfocusedTextColor = NeonPalette.TextPrimary,
                            ),
                            modifier = Modifier.fillMaxWidth(),
                        )
                        Spacer(Modifier.height(8.dp))
                        OutlinedTextField(
                            value = vpnInput,
                            onValueChange = { vpnInput = it },
                            label = { Text("VPN URL (Tailscale)") },
                            singleLine = true,
                            colors = OutlinedTextFieldDefaults.colors(
                                focusedBorderColor = NeonPalette.AccentRose,
                                unfocusedBorderColor = NeonPalette.BorderSubtle,
                                focusedTextColor = NeonPalette.TextPrimary,
                                unfocusedTextColor = NeonPalette.TextPrimary,
                            ),
                            modifier = Modifier.fillMaxWidth(),
                        )
                        Spacer(Modifier.height(10.dp))
                        Button(
                            onClick = {
                                hapticTap()
                                onSaveConnectionSettings(selectedMode, localInput, vpnInput)
                            },
                            colors = ButtonDefaults.buttonColors(
                                containerColor = NeonPalette.AccentCyan,
                                contentColor = NeonPalette.BgDeep,
                            ),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text("Применить подключение")
                        }
                    }
                }
            }

            item(span = { GridItemSpan(2) }) {
                Surface(
                    shape = RoundedCornerShape(14.dp),
                    color = NeonPalette.SurfaceGraphite,
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(modifier = Modifier.padding(14.dp)) {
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
                                Icon(Icons.Rounded.Refresh, contentDescription = "Обновить модели", tint = NeonPalette.AccentCyan)
                            }
                        }
                        if (isSwitchingArtModel) {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                modifier = Modifier.padding(vertical = 4.dp),
                            ) {
                                CircularProgressIndicator(
                                    strokeWidth = 2.dp,
                                    color = NeonPalette.AccentCyan,
                                    modifier = Modifier.size(16.dp),
                                )
                                Text("Сохранение выбора...", style = MaterialTheme.typography.bodySmall, color = NeonPalette.TextSecondary)
                            }
                        }
                        Spacer(Modifier.height(6.dp))
                        if (artModels.isEmpty()) {
                            Text(
                                text = "Список арт-моделей пуст",
                                style = MaterialTheme.typography.bodySmall,
                                color = NeonPalette.TextSecondary,
                            )
                        } else {
                            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                artModels.forEach { item ->
                                    val isActive = item.isActive || item.id == activeArtModelId
                                    Surface(
                                        onClick = {
                                            hapticTap()
                                            onSelectArtModel(item.id)
                                        },
                                        shape = RoundedCornerShape(10.dp),
                                        color = if (isActive) NeonPalette.SurfaceElevated else NeonPalette.BgDeep,
                                        border = BorderStroke(
                                            1.dp,
                                            if (isActive) NeonPalette.AccentCyan else NeonPalette.BorderSubtle,
                                        ),
                                        modifier = Modifier.fillMaxWidth(),
                                    ) {
                                        Row(
                                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                                            horizontalArrangement = Arrangement.SpaceBetween,
                                            verticalAlignment = Alignment.CenterVertically,
                                        ) {
                                            Column(modifier = Modifier.weight(1f)) {
                                                Text(
                                                    text = item.name,
                                                    style = MaterialTheme.typography.bodyMedium,
                                                    color = if (isActive) NeonPalette.AccentCyan else NeonPalette.TextPrimary,
                                                )
                                                val desc = item.description?.takeIf { it.isNotBlank() }
                                                if (desc != null) {
                                                    Text(
                                                        text = desc,
                                                        style = MaterialTheme.typography.bodySmall,
                                                        color = NeonPalette.TextSecondary,
                                                    )
                                                }
                                            }
                                            if (isActive) {
                                                Icon(
                                                    imageVector = Icons.Rounded.Check,
                                                    contentDescription = null,
                                                    tint = NeonPalette.AccentCyan,
                                                    modifier = Modifier.size(18.dp),
                                                )
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            item(span = { GridItemSpan(2) }) {
                Text(
                    text = "Галерея артов (${galleryItems.size})",
                    style = MaterialTheme.typography.titleMedium,
                    color = NeonPalette.TextPrimary,
                    modifier = Modifier.padding(top = 6.dp),
                )
            }

            items(galleryItems, key = { it.id + it.filename }) { item ->
                val fullUrl = resolveMediaUrl(item.url)
                var imgMenuExpanded by remember { mutableStateOf(false) }
                Box {
                    Surface(
                        shape = RoundedCornerShape(12.dp),
                        color = NeonPalette.SurfaceGraphite,
                        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                        modifier = Modifier
                            .fillMaxWidth()
                            .aspectRatio(0.75f)
                            .combinedClickable(
                                onClick = {
                                    hapticTap()
                                    if (!fullUrl.isNullOrBlank()) onOpenImage(fullUrl)
                                },
                                onLongClick = {
                                    hapticTap()
                                    if (!fullUrl.isNullOrBlank()) imgMenuExpanded = true
                                },
                            ),
                    ) {
                        AsyncImage(
                            model = fullUrl,
                            contentDescription = item.filename,
                            contentScale = ContentScale.Crop,
                            modifier = Modifier
                                .fillMaxSize()
                                .clip(RoundedCornerShape(12.dp)),
                        )
                    }
                    if (!fullUrl.isNullOrBlank()) {
                        DropdownMenu(
                            expanded = imgMenuExpanded,
                            onDismissRequest = { imgMenuExpanded = false },
                        ) {
                            DropdownMenuItem(
                                text = { Text("Скачать") },
                                leadingIcon = { Icon(Icons.Rounded.Download, contentDescription = null) },
                                onClick = {
                                    imgMenuExpanded = false
                                    onDownloadImage(fullUrl)
                                },
                            )
                            DropdownMenuItem(
                                text = { Text("Поделиться") },
                                leadingIcon = { Icon(Icons.Rounded.Share, contentDescription = null) },
                                onClick = {
                                    imgMenuExpanded = false
                                    onShareImage(fullUrl)
                                },
                            )
                        }
                    }
                }
            }
        }
    }
}
