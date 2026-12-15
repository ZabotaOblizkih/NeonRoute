package com.neonroute.mobile.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.WarningAmber
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.neonroute.mobile.data.SyncConflictItemDto
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap

fun syncConflictKey(item: SyncConflictItemDto): String =
    "${item.entityType}::${item.entityId}::${item.field}"

@Composable
fun SyncConflictDialog(
    conflicts: List<SyncConflictItemDto>,
    isResolving: Boolean,
    onOverwriteSelected: (Set<String>) -> Unit,
    onKeepAsIs: () -> Unit,
) {
    if (conflicts.isEmpty()) return
    val hapticTap = rememberHapticTap()
    val selectionMap = remember(conflicts) {
        mutableStateMapOf<String, Boolean>().apply {
            conflicts.forEach { put(syncConflictKey(it), false) }
        }
    }

    Dialog(
        onDismissRequest = { if (!isResolving) onKeepAsIs() },
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Surface(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 24.dp),
            shape = RoundedCornerShape(18.dp),
            color = NeonPalette.SurfaceGraphite,
            border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(16.dp),
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Surface(
                        shape = RoundedCornerShape(10.dp),
                        color = NeonPalette.AccentAmber.copy(alpha = 0.16f),
                        border = BorderStroke(1.dp, NeonPalette.AccentAmber.copy(alpha = 0.45f)),
                    ) {
                        Icon(
                            imageVector = Icons.Rounded.WarningAmber,
                            contentDescription = null,
                            tint = NeonPalette.AccentAmber,
                            modifier = Modifier
                                .padding(8.dp)
                                .size(20.dp),
                        )
                    }
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = "Конфликт синхронизации",
                            style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold),
                            color = NeonPalette.TextPrimary,
                        )
                        Text(
                            text = "Отметьте пункты, которые нужно перезаписать на ПК данными с телефона, или оставьте как есть.",
                            style = MaterialTheme.typography.bodySmall,
                            color = NeonPalette.TextSecondary,
                        )
                    }
                }

                Spacer(Modifier.height(12.dp))

                LazyColumn(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(max = 360.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    items(conflicts, key = { syncConflictKey(it) }) { item ->
                        val key = syncConflictKey(item)
                        val checked = selectionMap[key] == true
                        val scopeLabel = when (item.entityType) {
                            "assistant_user" -> "Профиль (Ассистент)"
                            "rp_persona" -> "РП-персона"
                            "character" -> "РП-персонаж"
                            "user_knowledge" -> "Память"
                            else -> item.entityType
                        }

                        Surface(
                            shape = RoundedCornerShape(14.dp),
                            color = NeonPalette.BgDeep,
                            border = BorderStroke(
                                1.dp,
                                if (checked) NeonPalette.AccentCyan else NeonPalette.BorderSubtle,
                            ),
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(14.dp))
                                .clickable(enabled = !isResolving) {
                                    hapticTap()
                                    selectionMap[key] = !checked
                                },
                        ) {
                            Column(modifier = Modifier.padding(12.dp)) {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    modifier = Modifier.fillMaxWidth(),
                                ) {
                                    Checkbox(
                                        checked = checked,
                                        enabled = !isResolving,
                                        onCheckedChange = {
                                            hapticTap()
                                            selectionMap[key] = it
                                        },
                                        colors = CheckboxDefaults.colors(
                                            checkedColor = NeonPalette.AccentCyan,
                                            checkmarkColor = NeonPalette.BgDeep,
                                            uncheckedColor = NeonPalette.TextSecondary,
                                        ),
                                    )
                                    Spacer(Modifier.width(4.dp))
                                    Column(modifier = Modifier.weight(1f)) {
                                        Text(
                                            text = item.itemName.ifBlank { item.field },
                                            style = MaterialTheme.typography.bodyMedium.copy(fontWeight = FontWeight.SemiBold),
                                            color = NeonPalette.TextPrimary,
                                            maxLines = 2,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                        Text(
                                            text = scopeLabel,
                                            style = MaterialTheme.typography.labelSmall,
                                            color = NeonPalette.AccentRose,
                                        )
                                    }
                                }

                                Spacer(Modifier.height(6.dp))

                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .clip(RoundedCornerShape(8.dp))
                                        .background(NeonPalette.SurfaceElevated.copy(alpha = 0.65f))
                                        .padding(horizontal = 10.dp, vertical = 6.dp),
                                ) {
                                    Column {
                                        Text(
                                            text = "Было (на ПК):",
                                            style = MaterialTheme.typography.labelSmall,
                                            color = NeonPalette.TextSecondary,
                                        )
                                        Text(
                                            text = item.oldValue.ifBlank { "—" },
                                            style = MaterialTheme.typography.bodySmall,
                                            color = NeonPalette.TextPrimary,
                                            maxLines = 4,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                    }
                                }

                                Spacer(Modifier.height(6.dp))

                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .clip(RoundedCornerShape(8.dp))
                                        .background(NeonPalette.AccentCyanMuted.copy(alpha = 0.35f))
                                        .padding(horizontal = 10.dp, vertical = 6.dp),
                                ) {
                                    Column {
                                        Text(
                                            text = "Будет перезаписано (с телефона):",
                                            style = MaterialTheme.typography.labelSmall,
                                            color = NeonPalette.AccentCyan,
                                        )
                                        Text(
                                            text = item.newValue.ifBlank { "—" },
                                            style = MaterialTheme.typography.bodySmall,
                                            color = NeonPalette.TextPrimary,
                                            maxLines = 4,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                    }
                                }
                            }
                        }
                    }
                }

                Spacer(Modifier.height(14.dp))

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedButton(
                        onClick = {
                            hapticTap()
                            onKeepAsIs()
                        },
                        enabled = !isResolving,
                        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("Оставить как есть", color = NeonPalette.TextPrimary)
                    }
                    val selectedKeys = selectionMap.filterValues { it }.keys.toSet()
                    Button(
                        onClick = {
                            hapticTap()
                            onOverwriteSelected(selectedKeys)
                        },
                        enabled = !isResolving && selectedKeys.isNotEmpty(),
                        colors = ButtonDefaults.buttonColors(
                            containerColor = NeonPalette.AccentCyan,
                            contentColor = NeonPalette.BgDeep,
                        ),
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.weight(1f),
                    ) {
                        if (isResolving) {
                            CircularProgressIndicator(
                                strokeWidth = 2.dp,
                                color = NeonPalette.BgDeep,
                                modifier = Modifier.size(16.dp),
                            )
                            Spacer(Modifier.width(6.dp))
                        }
                        Text(
                            text = if (selectedKeys.isNotEmpty()) {
                                "Перезаписать (${selectedKeys.size})"
                            } else {
                                "Перезаписать"
                            },
                            fontWeight = FontWeight.SemiBold,
                        )
                    }
                }
            }
        }
    }
}
