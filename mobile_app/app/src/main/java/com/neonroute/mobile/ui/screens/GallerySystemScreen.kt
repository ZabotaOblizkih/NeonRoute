package com.neonroute.mobile.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.DeleteSweep
import androidx.compose.material.icons.rounded.QrCodeScanner
import androidx.compose.material.icons.rounded.Refresh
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
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import com.neonroute.mobile.data.ArtGalleryItemDto
import com.neonroute.mobile.data.SystemStatusResponse
import com.neonroute.mobile.ui.theme.NeonPalette
import kotlin.math.roundToInt

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun GallerySystemScreen(
    systemStatus: SystemStatusResponse?,
    galleryItems: List<ArtGalleryItemDto>,
    resolveMediaUrl: (String?) -> String?,
    onRefresh: () -> Unit,
    onUnloadVram: () -> Unit,
    onResetQr: () -> Unit,
    onOpenImage: (String) -> Unit,
) {
    Column(modifier = Modifier.fillMaxSize()) {
        TopAppBar(
            title = { Text("Галерея и Система", color = NeonPalette.TextPrimary) },
            actions = {
                IconButton(onClick = onRefresh) {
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
                                onClick = onUnloadVram,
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
                                onClick = onResetQr,
                                border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                            ) {
                                Icon(Icons.Rounded.QrCodeScanner, contentDescription = "Переподключить QR")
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
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = NeonPalette.SurfaceGraphite,
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                    modifier = Modifier
                        .fillMaxWidth()
                        .aspectRatio(0.75f)
                        .clickable {
                            if (!fullUrl.isNullOrBlank()) onOpenImage(fullUrl)
                        },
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
            }
        }
    }
}
