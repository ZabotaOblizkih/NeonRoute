package com.neonroute.mobile.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.Send
import androidx.compose.material.icons.rounded.Memory
import androidx.compose.material.icons.rounded.Mic
import androidx.compose.material.icons.rounded.Stop
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.neonroute.mobile.ui.theme.NeonPalette

@Composable
fun ChatInputBar(
    text: String,
    onTextChange: (String) -> Unit,
    isStreaming: Boolean,
    isRecording: Boolean,
    isRoleplayMode: Boolean = false,
    asrReady: Boolean = true,
    asrStatusText: String? = null,
    onSend: () -> Unit,
    onAbort: () -> Unit,
    onToggleRecord: () -> Unit,
    onOpenArtModels: () -> Unit = {},
    modifier: Modifier = Modifier,
) {
    Surface(
        modifier = modifier.fillMaxWidth(),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 10.dp, vertical = 8.dp),
            verticalAlignment = Alignment.Bottom,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            FilledIconButton(
                onClick = onToggleRecord,
                shape = CircleShape,
                colors = IconButtonDefaults.filledIconButtonColors(
                    containerColor = when {
                        isRecording -> NeonPalette.DangerRed
                        !asrReady -> NeonPalette.BgDeep
                        else -> NeonPalette.SurfaceElevated
                    },
                    contentColor = if (asrReady || isRecording) NeonPalette.TextPrimary else NeonPalette.TextSecondary,
                ),
                modifier = Modifier.size(44.dp),
            ) {
                Icon(
                    imageVector = if (isRecording) Icons.Rounded.Stop else Icons.Rounded.Mic,
                    contentDescription = when {
                        isRecording -> "Остановить запись"
                        !asrReady -> asrStatusText ?: "Голосовой ввод недоступен"
                        else -> "Голосовой ввод"
                    },
                )
            }

            OutlinedTextField(
                value = text,
                onValueChange = onTextChange,
                placeholder = {
                    Text(
                        text = if (isRecording) "Идёт запись голоса..." else "Сообщение...",
                        color = NeonPalette.TextSecondary,
                    )
                },
                maxLines = 5,
                shape = RoundedCornerShape(14.dp),
                colors = OutlinedTextFieldDefaults.colors(
                    focusedContainerColor = NeonPalette.BgDeep,
                    unfocusedContainerColor = NeonPalette.BgDeep,
                    focusedBorderColor = NeonPalette.AccentCyan,
                    unfocusedBorderColor = NeonPalette.BorderSubtle,
                    focusedTextColor = NeonPalette.TextPrimary,
                    unfocusedTextColor = NeonPalette.TextPrimary,
                ),
                modifier = Modifier.weight(1f),
            )

            if (!isRoleplayMode) {
                IconButton(
                    onClick = onOpenArtModels,
                    modifier = Modifier.size(40.dp),
                ) {
                    Icon(
                        imageVector = Icons.Rounded.Memory,
                        contentDescription = "Модель генерации арта",
                        tint = NeonPalette.AccentCyan,
                    )
                }
            }

            Spacer(Modifier.width(2.dp))

            if (isStreaming) {
                FilledIconButton(
                    onClick = onAbort,
                    shape = CircleShape,
                    colors = IconButtonDefaults.filledIconButtonColors(
                        containerColor = NeonPalette.DangerRed,
                        contentColor = NeonPalette.TextPrimary,
                    ),
                    modifier = Modifier.size(44.dp),
                ) {
                    Icon(Icons.Rounded.Stop, contentDescription = "Стоп")
                }
            } else {
                FilledIconButton(
                    onClick = onSend,
                    enabled = text.isNotBlank(),
                    shape = CircleShape,
                    colors = IconButtonDefaults.filledIconButtonColors(
                        containerColor = NeonPalette.AccentCyan,
                        contentColor = NeonPalette.BgDeep,
                        disabledContainerColor = NeonPalette.SurfaceElevated,
                        disabledContentColor = NeonPalette.TextSecondary,
                    ),
                    modifier = Modifier.size(44.dp),
                ) {
                    Icon(Icons.AutoMirrored.Rounded.Send, contentDescription = "Отправить")
                }
            }
        }
    }
}
