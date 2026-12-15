package com.neonroute.mobile.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Download
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material.icons.rounded.Share
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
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
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap

@OptIn(ExperimentalMaterial3Api::class, ExperimentalFoundationApi::class)
@Composable
fun GalleryScreen(
    galleryItems: List<ArtGalleryItemDto>,
    resolveMediaUrl: (String?) -> String?,
    onRefresh: () -> Unit,
    onOpenSettings: () -> Unit,
    onOpenImage: (String) -> Unit,
    onDownloadImage: (String) -> Unit,
    onShareImage: (String) -> Unit,
) {
    val hapticTap = rememberHapticTap()

    Column(modifier = Modifier.fillMaxSize()) {
        TopAppBar(
            title = { Text("Галерея (${galleryItems.size})", color = NeonPalette.TextPrimary) },
            actions = {
                IconButton(
                    onClick = {
                        hapticTap()
                        onRefresh()
                    },
                ) {
                    Icon(
                        imageVector = Icons.Rounded.Refresh,
                        contentDescription = "Обновить",
                        tint = NeonPalette.TextPrimary,
                    )
                }
                IconButton(
                    onClick = {
                        hapticTap()
                        onOpenSettings()
                    },
                ) {
                    Icon(
                        imageVector = Icons.Rounded.Settings,
                        contentDescription = "Настройки",
                        tint = NeonPalette.AccentCyan,
                    )
                }
            },
            colors = TopAppBarDefaults.topAppBarColors(containerColor = NeonPalette.SurfaceGraphite),
        )

        if (galleryItems.isEmpty()) {
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(24.dp),
                verticalArrangement = Arrangement.Center,
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(
                    text = "Галерея пока пуста",
                    style = MaterialTheme.typography.titleMedium,
                    color = NeonPalette.TextPrimary,
                )
                Spacer(Modifier.height(6.dp))
                Text(
                    text = "Сгенерированные изображения появятся здесь",
                    style = MaterialTheme.typography.bodySmall,
                    color = NeonPalette.TextSecondary,
                )
            }
        } else {
            LazyVerticalGrid(
                columns = GridCells.Fixed(2),
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(12.dp),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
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
}
