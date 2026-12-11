package com.neonroute.mobile.ui.components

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
import androidx.compose.material.icons.rounded.AttachFile
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Description
import androidx.compose.material.icons.rounded.Mic
import androidx.compose.material.icons.rounded.Stop
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.InputChip
import androidx.compose.material3.InputChipDefaults
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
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
    onSend: () -> Unit,
    onAbort: () -> Unit,
    onToggleRecord: () -> Unit,
    onAttachDocument: () -> Unit = {},
    onRemoveDocument: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val hapticTap = rememberHapticTap()

    Surface(
        modifier = modifier.fillMaxWidth(),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
    ) {
        Column(modifier = Modifier.fillMaxWidth()) {
            if (attachedDocuments.isNotEmpty()) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState())
                        .padding(start = 10.dp, end = 10.dp, top = 8.dp),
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

            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 10.dp, vertical = 8.dp),
                verticalAlignment = Alignment.Bottom,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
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

                IconButton(
                    onClick = {
                        hapticTap()
                        onAttachDocument()
                    },
                    enabled = !isUploadingDocument && !isStreaming,
                    modifier = Modifier.size(40.dp),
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
                        )
                    }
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
                        modifier = Modifier.size(44.dp),
                    ) {
                        Icon(Icons.Rounded.Stop, contentDescription = "Стоп")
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
                        modifier = Modifier.size(44.dp),
                    ) {
                        Icon(Icons.AutoMirrored.Rounded.Send, contentDescription = "Отправить")
                    }
                }
            }
        }
    }
}
