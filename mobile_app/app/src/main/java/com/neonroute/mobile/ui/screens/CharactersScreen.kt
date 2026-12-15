package com.neonroute.mobile.ui.screens

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Edit
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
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
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import com.neonroute.mobile.data.CharacterSummaryDto
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun CharactersScreen(
    characters: List<CharacterSummaryDto>,
    resolveMediaUrl: (String?) -> String?,
    onRefresh: () -> Unit,
    onOpenSettings: () -> Unit,
    onImportCharacter: (Uri) -> Unit,
    onEditCharacter: (CharacterSummaryDto) -> Unit,
    onStartRoleplay: (CharacterSummaryDto) -> Unit,
) {
    var selectedCard by remember { mutableStateOf<CharacterSummaryDto?>(null) }
    val hapticTap = rememberHapticTap()
    val importCardLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) {
            onImportCharacter(uri)
        }
    }

    Column(modifier = Modifier.fillMaxSize()) {
        TopAppBar(
            title = { Text("Персонажи", color = NeonPalette.TextPrimary) },
            actions = {
                IconButton(onClick = {
                    hapticTap()
                    importCardLauncher.launch(
                        arrayOf(
                            "application/json",
                            "image/png",
                            "text/plain",
                            "application/octet-stream",
                        )
                    )
                }) {
                    Icon(Icons.Rounded.Add, contentDescription = "Импортировать персонажа", tint = NeonPalette.AccentRose)
                }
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

        if (characters.isEmpty()) {
            Column(
                modifier = Modifier.fillMaxSize().padding(24.dp),
                verticalArrangement = Arrangement.Center,
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text("Карточки персонажей не найдены", color = NeonPalette.TextSecondary)
            }
        } else {
            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(12.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                items(characters, key = { it.id }) { card ->
                    Surface(
                        onClick = {
                            hapticTap()
                            selectedCard = card
                        },
                        shape = RoundedCornerShape(14.dp),
                        color = NeonPalette.SurfaceGraphite,
                        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Row(
                            modifier = Modifier.padding(12.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            AsyncImage(
                                model = resolveMediaUrl(card.avatarUrl),
                                contentDescription = card.name,
                                contentScale = ContentScale.Crop,
                                modifier = Modifier
                                    .size(64.dp)
                                    .clip(CircleShape),
                            )
                            Spacer(Modifier.width(12.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = card.name,
                                    style = MaterialTheme.typography.titleMedium,
                                    color = NeonPalette.TextPrimary,
                                )
                                Text(
                                    text = card.archetype,
                                    style = MaterialTheme.typography.labelMedium,
                                    color = NeonPalette.AccentRose,
                                )
                                if (!card.description.isNullOrBlank()) {
                                    Spacer(Modifier.height(4.dp))
                                    Text(
                                        text = card.description,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = NeonPalette.TextSecondary,
                                        maxLines = 2,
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

    selectedCard?.let { card ->
        ModalBottomSheet(
            onDismissRequest = { selectedCard = null },
            containerColor = NeonPalette.SurfaceGraphite,
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 20.dp, vertical = 12.dp),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    AsyncImage(
                        model = resolveMediaUrl(card.avatarUrl),
                        contentDescription = card.name,
                        contentScale = ContentScale.Crop,
                        modifier = Modifier
                            .size(72.dp)
                            .clip(CircleShape),
                    )
                    Spacer(Modifier.width(14.dp))
                    Column {
                        Text(card.name, style = MaterialTheme.typography.titleLarge, color = NeonPalette.TextPrimary)
                        Text(card.archetype, style = MaterialTheme.typography.labelMedium, color = NeonPalette.AccentRose)
                    }
                }

                if (card.tags.isNotEmpty()) {
                    Spacer(Modifier.height(10.dp))
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        card.tags.take(8).forEach { tag ->
                            AssistChip(onClick = {}, label = { Text(tag) })
                        }
                    }
                }

                if (!card.description.isNullOrBlank()) {
                    Spacer(Modifier.height(12.dp))
                    Text("Описание", style = MaterialTheme.typography.labelMedium, color = NeonPalette.AccentCyan)
                    Text(card.description, style = MaterialTheme.typography.bodyMedium, color = NeonPalette.TextPrimary)
                }

                if (!card.scenario.isNullOrBlank()) {
                    Spacer(Modifier.height(10.dp))
                    Text("Сценарий", style = MaterialTheme.typography.labelMedium, color = NeonPalette.AccentCyan)
                    Text(card.scenario, style = MaterialTheme.typography.bodyMedium, color = NeonPalette.TextSecondary)
                }

                if (!card.firstMes.isNullOrBlank()) {
                    Spacer(Modifier.height(10.dp))
                    Text("Приветствие", style = MaterialTheme.typography.labelMedium, color = NeonPalette.AccentCyan)
                    Text(card.firstMes, style = MaterialTheme.typography.bodySmall, color = NeonPalette.TextSecondary)
                }

                Spacer(Modifier.height(18.dp))
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedButton(
                        onClick = {
                            hapticTap()
                            selectedCard = null
                            onEditCharacter(card)
                        },
                        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                    ) {
                        Icon(Icons.Rounded.Edit, contentDescription = "Редактировать", tint = NeonPalette.TextPrimary)
                    }
                    Button(
                        onClick = {
                            hapticTap()
                            selectedCard = null
                            onStartRoleplay(card)
                        },
                        colors = ButtonDefaults.buttonColors(
                            containerColor = NeonPalette.AccentRose,
                            contentColor = NeonPalette.BgDeep,
                        ),
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("Начать РП-сессию")
                    }
                }
                Spacer(Modifier.height(20.dp))
            }
        }
    }
}
