package com.neonroute.mobile.ui.components

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.Send
import androidx.compose.material.icons.rounded.AspectRatio
import androidx.compose.material.icons.rounded.AttachFile
import androidx.compose.material.icons.rounded.AutoAwesome
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Description
import androidx.compose.material.icons.rounded.Mic
import androidx.compose.material.icons.rounded.Stop
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.InputChip
import androidx.compose.material3.InputChipDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextField
import androidx.compose.material3.TextFieldDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.neonroute.mobile.data.CloudConfigHelpers
import com.neonroute.mobile.data.DocumentUploadResponse
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap

@Composable
fun ChatInputBar(
    text: String,
    onTextChange: (String) -> Unit,
    isStreaming: Boolean,
    isRecording: Boolean,
    asrReady: Boolean = true,
    asrStatusText: String? = null,
    attachedDocuments: List<DocumentUploadResponse> = emptyList(),
    isUploadingDocument: Boolean = false,
    selectedAspectRatio: String = "auto",
    isFlux1SchnellActive: Boolean = false,
    onSelectAspectRatio: (String) -> Unit = {},
    onGenerateArtDirect: (String) -> Unit = {},
    onSend: () -> Unit,
    onAbort: () -> Unit,
    onToggleRecord: () -> Unit,
    onAttachDocument: () -> Unit = {},
    onRemoveDocument: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val hapticTap = rememberHapticTap()
    var showAspectBar by remember { mutableStateOf(false) }

    Column(
        modifier = modifier
            .fillMaxWidth()
            .padding(horizontal = 10.dp, vertical = 8.dp),
    ) {
        AnimatedVisibility(visible = showAspectBar) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(bottom = 6.dp),
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    CloudConfigHelpers.ASPECT_RATIO_OPTIONS.forEach { opt ->
                        val effectiveSelected = if (isFlux1SchnellActive) {
                            opt.id == "1:1"
                        } else {
                            selectedAspectRatio == opt.id
                        }
                        val enabled = !isFlux1SchnellActive || opt.id == "1:1"
                        FilterChip(
                            selected = effectiveSelected,
                            enabled = enabled,
                            onClick = {
                                hapticTap()
                                onSelectAspectRatio(opt.id)
                            },
                            label = { Text(opt.label, style = MaterialTheme.typography.labelMedium) },
                            colors = FilterChipDefaults.filterChipColors(
                                selectedContainerColor = NeonPalette.AccentCyanMuted,
                                selectedLabelColor = NeonPalette.AccentCyan,
                                containerColor = NeonPalette.SurfaceGraphite,
                                labelColor = NeonPalette.TextSecondary,
                            ),
                        )
                    }
                }
                if (isFlux1SchnellActive) {
                    Text(
                        text = "FLUX.1 Schnell поддерживает только 1:1 (1024x1024). Выберите Lucid Origin / FLUX.2 для пропорций.",
                        style = MaterialTheme.typography.bodySmall,
                        color = NeonPalette.AccentAmber,
                        modifier = Modifier.padding(top = 2.dp, start = 4.dp),
                    )
                }
            }
        }

        if (attachedDocuments.isNotEmpty()) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState())
                    .padding(bottom = 6.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                attachedDocuments.forEach { doc ->
                    InputChip(
                        selected = true,
                        onClick = {
                            hapticTap()
                            onRemoveDocument(doc.documentId)
                        },
                        label = {
                            Text(
                                text = doc.filename,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        },
                        leadingIcon = {
                            Icon(
                                Icons.Rounded.Description,
                                contentDescription = null,
                                modifier = Modifier.size(16.dp),
                            )
                        },
                        trailingIcon = {
                            Icon(
                                Icons.Rounded.Close,
                                contentDescription = "Убрать",
                                modifier = Modifier.size(16.dp),
                            )
                        },
                        colors = InputChipDefaults.inputChipColors(
                            selectedContainerColor = NeonPalette.SurfaceElevated,
                            selectedLabelColor = NeonPalette.TextPrimary,
                            selectedLeadingIconColor = NeonPalette.AccentCyan,
                            selectedTrailingIconColor = NeonPalette.TextSecondary,
                        ),
                    )
                }
            }
        }

        Surface(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(26.dp),
            color = NeonPalette.SurfaceGraphite,
            border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 6.dp, vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                FilledIconButton(
                    onClick = {
                        hapticTap()
                        onToggleRecord()
                    },
                    shape = CircleShape,
                    colors = IconButtonDefaults.filledIconButtonColors(
                        containerColor = when {
                            isRecording -> NeonPalette.DangerRed
                            !asrReady -> NeonPalette.BgDeep
                            else -> NeonPalette.SurfaceElevated
                        },
                        contentColor = if (asrReady || isRecording) NeonPalette.TextPrimary else NeonPalette.TextSecondary,
                    ),
                    modifier = Modifier.size(38.dp),
                ) {
                    Icon(
                        imageVector = if (isRecording) Icons.Rounded.Stop else Icons.Rounded.Mic,
                        contentDescription = when {
                            isRecording -> "Остановить запись"
                            !asrReady -> asrStatusText ?: "Голосовой ввод недоступен"
                            else -> "Голосовой ввод"
                        },
                        modifier = Modifier.size(20.dp),
                    )
                }

                TextField(
                    value = text,
                    onValueChange = onTextChange,
                    placeholder = {
                        Text(
                            text = if (isRecording) "Идёт запись голоса..." else "Сообщение...",
                            color = NeonPalette.TextSecondary,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    },
                    maxLines = 5,
                    colors = TextFieldDefaults.colors(
                        focusedContainerColor = Color.Transparent,
                        unfocusedContainerColor = Color.Transparent,
                        disabledContainerColor = Color.Transparent,
                        focusedIndicatorColor = Color.Transparent,
                        unfocusedIndicatorColor = Color.Transparent,
                        disabledIndicatorColor = Color.Transparent,
                        focusedTextColor = NeonPalette.TextPrimary,
                        unfocusedTextColor = NeonPalette.TextPrimary,
                        cursorColor = NeonPalette.AccentCyan,
                    ),
                    modifier = Modifier.weight(1f),
                )

                IconButton(
                    onClick = {
                        hapticTap()
                        showAspectBar = !showAspectBar
                    },
                    modifier = Modifier.size(34.dp),
                ) {
                    Icon(
                        imageVector = Icons.Rounded.AspectRatio,
                        contentDescription = "Соотношение сторон арта",
                        tint = if (showAspectBar || (selectedAspectRatio != "auto" && !isFlux1SchnellActive)) {
                            NeonPalette.AccentCyan
                        } else {
                            NeonPalette.TextSecondary
                        },
                        modifier = Modifier.size(19.dp),
                    )
                }

                IconButton(
                    onClick = {
                        hapticTap()
                        onGenerateArtDirect(text)
                    },
                    enabled = !isStreaming,
                    modifier = Modifier.size(34.dp),
                ) {
                    Icon(
                        imageVector = Icons.Rounded.AutoAwesome,
                        contentDescription = "Сгенерировать арт",
                        tint = NeonPalette.AccentRose,
                        modifier = Modifier.size(19.dp),
                    )
                }

                IconButton(
                    onClick = {
                        hapticTap()
                        onAttachDocument()
                    },
                    enabled = !isUploadingDocument && !isStreaming,
                    modifier = Modifier.size(34.dp),
                ) {
                    if (isUploadingDocument) {
                        CircularProgressIndicator(
                            strokeWidth = 2.dp,
                            color = NeonPalette.AccentCyan,
                            modifier = Modifier.size(18.dp),
                        )
                    } else {
                        Icon(
                            imageVector = Icons.Rounded.AttachFile,
                            contentDescription = "Прикрепить документ",
                            tint = NeonPalette.TextSecondary,
                            modifier = Modifier.size(19.dp),
                        )
                    }
                }

                Spacer(Modifier.width(2.dp))

                if (isStreaming) {
                    FilledIconButton(
                        onClick = {
                            hapticTap()
                            onAbort()
                        },
                        shape = CircleShape,
                        colors = IconButtonDefaults.filledIconButtonColors(
                            containerColor = NeonPalette.DangerRed,
                            contentColor = NeonPalette.TextPrimary,
                        ),
                        modifier = Modifier.size(38.dp),
                    ) {
                        Icon(
                            imageVector = Icons.Rounded.Stop,
                            contentDescription = "Стоп",
                            modifier = Modifier.size(20.dp),
                        )
                    }
                } else {
                    val canSend = text.isNotBlank() || attachedDocuments.isNotEmpty()
                    FilledIconButton(
                        onClick = {
                            hapticTap()
                            onSend()
                        },
                        enabled = canSend,
                        shape = CircleShape,
                        colors = IconButtonDefaults.filledIconButtonColors(
                            containerColor = NeonPalette.AccentCyan,
                            contentColor = NeonPalette.BgDeep,
                            disabledContainerColor = NeonPalette.SurfaceElevated,
                            disabledContentColor = NeonPalette.TextSecondary,
                        ),
                        modifier = Modifier.size(38.dp),
                    ) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Rounded.Send,
                            contentDescription = "Отправить",
                            modifier = Modifier.size(18.dp),
                        )
                    }
                }
            }
        }
    }
}
