package com.neonroute.mobile.ui.screens

import androidx.compose.foundation.layout.Arrangement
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
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.neonroute.mobile.data.SessionSummaryDto
import com.neonroute.mobile.ui.components.SessionAvatar
import com.neonroute.mobile.ui.components.sessionModeColor
import com.neonroute.mobile.ui.components.sessionModeLabel
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HomeScreen(
    sessions: List<SessionSummaryDto>,
    resolveMediaUrl: (String?) -> String?,
    onRefresh: () -> Unit,
    onOpenSettings: () -> Unit,
    onSelectSession: (String) -> Unit,
) {
    val hapticTap = rememberHapticTap()

    Column(modifier = Modifier.fillMaxSize()) {
        TopAppBar(
            title = { Text("Главная", color = NeonPalette.TextPrimary) },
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

        if (sessions.isEmpty()) {
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(24.dp),
                verticalArrangement = Arrangement.Center,
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(
                    text = "Нет активных чатов",
                    style = MaterialTheme.typography.titleMedium,
                    color = NeonPalette.TextPrimary,
                )
                Spacer(Modifier.height(6.dp))
                Text(
                    text = "Нажмите «+» внизу, чтобы начать новый диалог",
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
                items(sessions, key = { it.id }) { session ->
                    Surface(
                        onClick = {
                            hapticTap()
                            onSelectSession(session.id)
                        },
                        shape = RoundedCornerShape(14.dp),
                        color = NeonPalette.SurfaceGraphite,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Column(
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            SessionAvatar(
                                sessionId = session.id,
                                title = session.title,
                                mode = session.mode,
                                resolveMediaUrl = resolveMediaUrl,
                                shape = RoundedCornerShape(topStart = 14.dp, topEnd = 14.dp),
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .aspectRatio(1.1f),
                            )
                            Column(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(horizontal = 10.dp, vertical = 9.dp),
                            ) {
                                Text(
                                    text = session.title,
                                    style = MaterialTheme.typography.titleSmall,
                                    color = NeonPalette.TextPrimary,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Spacer(Modifier.height(2.dp))
                                Text(
                                    text = sessionModeLabel(session.mode),
                                    style = MaterialTheme.typography.labelMedium,
                                    color = sessionModeColor(session.mode),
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
}
