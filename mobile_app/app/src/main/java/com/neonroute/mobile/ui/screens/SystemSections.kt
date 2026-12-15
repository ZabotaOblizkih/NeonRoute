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
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.OpenInNew
import androidx.compose.material.icons.rounded.ArrowDropDown
import androidx.compose.material.icons.rounded.Check
import androidx.compose.material.icons.rounded.QrCodeScanner
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Sync
import androidx.compose.material.icons.rounded.Visibility
import androidx.compose.material.icons.rounded.VisibilityOff
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.neonroute.mobile.data.ArtModelItemDto
import com.neonroute.mobile.data.CloudConfigHelpers
import com.neonroute.mobile.data.CloudSettingsConfig
import com.neonroute.mobile.data.ConnectionConfig
import com.neonroute.mobile.data.ConnectionMode
import com.neonroute.mobile.data.RoutingMode
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap

@Composable
fun CloudLlmSyncSection(
    connectionConfig: ConnectionConfig?,
    cloudSettings: CloudSettingsConfig,
    isSyncingCloud: Boolean,
    isFetchingCloudModels: Boolean,
    onSetRoutingMode: (RoutingMode) -> Unit,
    onToggleSyncFromServer: (Boolean) -> Unit,
    onSyncNow: () -> Unit,
    onSaveCloudSettings: (CloudSettingsConfig) -> Unit,
    onFetchCloudModels: () -> Unit,
) {
    val hapticTap = rememberHapticTap()
    val uriHandler = LocalUriHandler.current

    var selectedPreset by remember(cloudSettings.cloudLlmPreset) {
        mutableStateOf(cloudSettings.cloudLlmPreset)
    }
    var llmUrlInput by remember(cloudSettings.cloudLlmBaseUrl) {
        mutableStateOf(cloudSettings.cloudLlmBaseUrl)
    }
    var llmKeyInput by remember(selectedPreset, cloudSettings.cloudLlmApiKeysByPreset) {
        mutableStateOf(cloudSettings.cloudLlmApiKeysByPreset[selectedPreset].orEmpty())
    }
    var llmModelInput by remember(cloudSettings.cloudLlmModelId) {
        mutableStateOf(cloudSettings.cloudLlmModelId)
    }
    var showLlmKey by remember { mutableStateOf(false) }
    var providerMenuExpanded by remember { mutableStateOf(false) }
    var llmModelsMenuExpanded by remember { mutableStateOf(false) }

    val currentProviderMeta = CloudConfigHelpers.providerMeta(selectedPreset)

    fun persistLlmEdits(
        overridePreset: String = selectedPreset,
        overrideUrl: String = llmUrlInput,
        overrideKey: String = llmKeyInput,
        overrideModel: String = llmModelInput,
    ) {
        val cleanLlmKey = CloudConfigHelpers.sanitizeApiKeyInput(overrideKey)
        val nextLlmKeys = cloudSettings.cloudLlmApiKeysByPreset.toMutableMap().apply {
            if (cleanLlmKey.isNotEmpty()) put(overridePreset.lowercase(), cleanLlmKey)
            else remove(overridePreset.lowercase())
        }
        onSaveCloudSettings(
            cloudSettings.copy(
                cloudLlmEnabled = true,
                cloudLlmPreset = overridePreset,
                cloudLlmBaseUrl = overrideUrl.trim().trimEnd('/'),
                cloudLlmModelId = overrideModel.trim(),
                cloudLlmActiveRef = CloudConfigHelpers.makeCloudModelRef(overridePreset, overrideModel.trim()),
                cloudLlmApiKeysByPreset = nextLlmKeys,
            )
        )
    }

    Surface(
        shape = RoundedCornerShape(16.dp),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp)) {
            Text(
                text = "Облачные модели и синхронизация",
                style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold),
                color = NeonPalette.TextPrimary,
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
                    RoutingMode.entries.forEach { mode ->
                        val selected = cloudSettings.routingMode == mode
                        Box(
                            modifier = Modifier
                                .weight(1f)
                                .clip(RoundedCornerShape(18.dp))
                                .background(if (selected) NeonPalette.AccentCyan else Color.Transparent)
                                .clickable {
                                    hapticTap()
                                    onSetRoutingMode(mode)
                                }
                                .padding(vertical = 8.dp, horizontal = 4.dp),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                text = mode.shortLabel,
                                style = MaterialTheme.typography.labelMedium.copy(
                                    fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium
                                ),
                                color = if (selected) NeonPalette.BgDeep else NeonPalette.TextSecondary,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                textAlign = TextAlign.Center,
                            )
                        }
                    }
                }
            }

            Spacer(Modifier.height(12.dp))

            Text(
                text = "Источник ключей",
                style = MaterialTheme.typography.labelMedium,
                color = NeonPalette.TextSecondary,
            )
            Spacer(Modifier.height(6.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                FilterChip(
                    selected = cloudSettings.syncCloudFromServer,
                    onClick = {
                        hapticTap()
                        onToggleSyncFromServer(true)
                    },
                    label = {
                        Text(
                            "Синхронизировать с ПК",
                            style = MaterialTheme.typography.bodySmall,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    },
                    leadingIcon = if (cloudSettings.syncCloudFromServer) {
                        {
                            Icon(
                                Icons.Rounded.Check,
                                contentDescription = null,
                                modifier = Modifier.size(15.dp),
                            )
                        }
                    } else null,
                    colors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = NeonPalette.SurfaceElevated,
                        selectedLabelColor = NeonPalette.TextPrimary,
                        selectedLeadingIconColor = NeonPalette.AccentCyan,
                    ),
                    modifier = Modifier.weight(1f),
                )
                FilterChip(
                    selected = !cloudSettings.syncCloudFromServer,
                    onClick = {
                        hapticTap()
                        onToggleSyncFromServer(false)
                    },
                    label = { Text("Вручную", style = MaterialTheme.typography.bodySmall) },
                    colors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = NeonPalette.SurfaceElevated,
                        selectedLabelColor = NeonPalette.TextPrimary,
                    ),
                )
            }
            Spacer(Modifier.height(6.dp))
            Button(
                onClick = {
                    hapticTap()
                    onSyncNow()
                },
                enabled = !isSyncingCloud && connectionConfig != null,
                colors = ButtonDefaults.buttonColors(
                    containerColor = NeonPalette.AccentCyan,
                    contentColor = NeonPalette.BgDeep,
                ),
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                if (isSyncingCloud) {
                    CircularProgressIndicator(
                        strokeWidth = 2.dp,
                        color = NeonPalette.BgDeep,
                        modifier = Modifier.size(16.dp),
                    )
                } else {
                    Icon(Icons.Rounded.Sync, contentDescription = null, modifier = Modifier.size(18.dp))
                }
                Spacer(Modifier.width(6.dp))
                Text("Синхронизировать", fontWeight = FontWeight.SemiBold)
            }

            Spacer(Modifier.height(14.dp))

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "ТЕКСТОВЫЕ LLM",
                    style = MaterialTheme.typography.labelMedium,
                    color = NeonPalette.TextSecondary,
                )
                if (currentProviderMeta.keyUrl.isNotEmpty()) {
                    TextButton(
                        onClick = {
                            hapticTap()
                            runCatching { uriHandler.openUri(currentProviderMeta.keyUrl) }
                        },
                        contentPadding = PaddingValues(horizontal = 6.dp, vertical = 2.dp),
                    ) {
                        Text("Получить ключ", color = NeonPalette.AccentCyan, style = MaterialTheme.typography.labelMedium)
                        Spacer(Modifier.width(3.dp))
                        Icon(
                            Icons.AutoMirrored.Rounded.OpenInNew,
                            contentDescription = null,
                            tint = NeonPalette.AccentCyan,
                            modifier = Modifier.size(14.dp),
                        )
                    }
                }
            }

            Box(modifier = Modifier.fillMaxWidth()) {
                OutlinedTextField(
                    value = currentProviderMeta.label,
                    onValueChange = {},
                    readOnly = true,
                    label = { Text("Провайдер") },
                    trailingIcon = {
                        IconButton(onClick = { providerMenuExpanded = true }) {
                            Icon(Icons.Rounded.ArrowDropDown, contentDescription = "Выбрать провайдера", tint = NeonPalette.TextSecondary)
                        }
                    },
                    colors = systemTextFieldColors(NeonPalette.AccentCyan),
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { providerMenuExpanded = true },
                )
                DropdownMenu(
                    expanded = providerMenuExpanded,
                    onDismissRequest = { providerMenuExpanded = false },
                ) {
                    CloudConfigHelpers.CLOUD_LLM_PROVIDERS.forEach { p ->
                        DropdownMenuItem(
                            text = {
                                Column {
                                    Text(p.label)
                                    Text(p.freeTierNote, style = MaterialTheme.typography.bodySmall, color = NeonPalette.TextSecondary)
                                }
                            },
                            onClick = {
                                providerMenuExpanded = false
                                selectedPreset = p.id
                                if (p.baseUrl.isNotEmpty()) llmUrlInput = p.baseUrl
                                llmKeyInput = cloudSettings.cloudLlmApiKeysByPreset[p.id].orEmpty()
                                persistLlmEdits(
                                    overridePreset = p.id,
                                    overrideUrl = if (p.baseUrl.isNotEmpty()) p.baseUrl else llmUrlInput,
                                    overrideKey = llmKeyInput,
                                )
                            },
                        )
                    }
                }
            }

            Spacer(Modifier.height(8.dp))

            if (selectedPreset == "custom") {
                OutlinedTextField(
                    value = llmUrlInput,
                    onValueChange = { llmUrlInput = it },
                    label = { Text("Base URL (OpenAI /v1)") },
                    singleLine = true,
                    colors = systemTextFieldColors(NeonPalette.AccentCyan),
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(8.dp))
            }

            OutlinedTextField(
                value = llmKeyInput,
                onValueChange = { raw ->
                    val cleaned = CloudConfigHelpers.sanitizeApiKeyInput(raw)
                    llmKeyInput = cleaned
                    val detected = CloudConfigHelpers.detectCloudPresetFromKey(cleaned)
                    if (detected != null && detected != selectedPreset) {
                        val meta = CloudConfigHelpers.providerMeta(detected)
                        selectedPreset = detected
                        if (meta.baseUrl.isNotEmpty()) llmUrlInput = meta.baseUrl
                    }
                },
                label = { Text("API Key (автоочистка Bearer)") },
                singleLine = true,
                visualTransformation = if (showLlmKey) VisualTransformation.None else PasswordVisualTransformation(),
                trailingIcon = {
                    IconButton(onClick = { showLlmKey = !showLlmKey }) {
                        Icon(
                            imageVector = if (showLlmKey) Icons.Rounded.VisibilityOff else Icons.Rounded.Visibility,
                            contentDescription = "Показать ключ",
                            tint = NeonPalette.TextSecondary,
                        )
                    }
                },
                colors = systemTextFieldColors(NeonPalette.AccentCyan),
                modifier = Modifier.fillMaxWidth(),
            )

            Spacer(Modifier.height(8.dp))

            Box(modifier = Modifier.fillMaxWidth()) {
                OutlinedTextField(
                    value = llmModelInput,
                    onValueChange = { llmModelInput = it },
                    label = { Text("Модель LLM") },
                    singleLine = true,
                    trailingIcon = {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            if (cloudSettings.hasConfiguredCloudLlm) {
                                Surface(
                                    shape = RoundedCornerShape(10.dp),
                                    color = NeonPalette.AccentCyanMuted,
                                    modifier = Modifier.padding(end = 4.dp),
                                ) {
                                    Text(
                                        text = "Доступно",
                                        style = MaterialTheme.typography.labelSmall,
                                        color = NeonPalette.AccentCyan,
                                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                    )
                                }
                            }
                            IconButton(onClick = { llmModelsMenuExpanded = true }) {
                                Icon(Icons.Rounded.ArrowDropDown, contentDescription = "Список моделей", tint = NeonPalette.TextSecondary)
                            }
                        }
                    },
                    colors = systemTextFieldColors(NeonPalette.AccentCyan),
                    modifier = Modifier.fillMaxWidth(),
                )
                DropdownMenu(
                    expanded = llmModelsMenuExpanded,
                    onDismissRequest = { llmModelsMenuExpanded = false },
                ) {
                    val candidates = (cloudSettings.cloudLlmCachedModels + listOfNotNull(llmModelInput.takeIf { it.isNotBlank() })).distinct()
                    if (candidates.isEmpty()) {
                        DropdownMenuItem(
                            text = { Text("Нажмите «Загрузить модели» или введите ID вручную") },
                            onClick = { llmModelsMenuExpanded = false },
                        )
                    } else {
                        candidates.forEach { mid ->
                            DropdownMenuItem(
                                text = { Text(mid, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                                onClick = {
                                    llmModelInput = mid
                                    llmModelsMenuExpanded = false
                                    persistLlmEdits(overrideModel = mid)
                                },
                            )
                        }
                    }
                }
            }

            Spacer(Modifier.height(8.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedButton(
                    onClick = {
                        hapticTap()
                        persistLlmEdits()
                        onFetchCloudModels()
                    },
                    enabled = !isFetchingCloudModels,
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                    modifier = Modifier.weight(1f),
                ) {
                    if (isFetchingCloudModels) {
                        CircularProgressIndicator(strokeWidth = 2.dp, modifier = Modifier.size(14.dp), color = NeonPalette.AccentCyan)
                        Spacer(Modifier.width(6.dp))
                    }
                    Text("Загрузить модели", style = MaterialTheme.typography.bodySmall, color = NeonPalette.TextPrimary)
                }
                Button(
                    onClick = {
                        hapticTap()
                        persistLlmEdits()
                    },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = NeonPalette.AccentCyan,
                        contentColor = NeonPalette.BgDeep,
                    ),
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.weight(1f),
                ) {
                    Text("Сохранить LLM", fontWeight = FontWeight.SemiBold, style = MaterialTheme.typography.bodySmall)
                }
            }
        }
    }
}

@Composable
fun ImageGenSettingsSection(
    cloudSettings: CloudSettingsConfig,
    onSaveCloudSettings: (CloudSettingsConfig) -> Unit,
) {
    val hapticTap = rememberHapticTap()
    val uriHandler = LocalUriHandler.current

    var cfAccountInput by remember(cloudSettings.cloudImageAccountId) {
        mutableStateOf(cloudSettings.cloudImageAccountId)
    }
    var cfTokenInput by remember(cloudSettings.cloudImageApiKeysByPreset) {
        mutableStateOf(cloudSettings.cloudImageApiKeysByPreset["cloudflare"].orEmpty())
    }
    var showCfToken by remember { mutableStateOf(false) }
    var cfModelInput by remember(cloudSettings.cloudImageModelId) {
        mutableStateOf(cloudSettings.cloudImageModelId)
    }
    var cfModelMenuExpanded by remember { mutableStateOf(false) }
    var cfArInput by remember(cloudSettings.cloudImageAspectRatio) {
        mutableStateOf(cloudSettings.cloudImageAspectRatio)
    }

    val currentCfMeta = CloudConfigHelpers.cloudflareModelMeta(cfModelInput)
    val isSchnell = CloudConfigHelpers.isFlux1Schnell(cfModelInput)

    fun persistImageEdits(
        overrideCfAccount: String = cfAccountInput,
        overrideCfToken: String = cfTokenInput,
        overrideCfModel: String = cfModelInput,
        overrideCfAr: String = cfArInput,
    ) {
        val cleanCfToken = CloudConfigHelpers.sanitizeApiKeyInput(overrideCfToken)
        val nextImgKeys = cloudSettings.cloudImageApiKeysByPreset.toMutableMap().apply {
            if (cleanCfToken.isNotEmpty()) put("cloudflare", cleanCfToken)
            else remove("cloudflare")
        }
        val extractedCfId = CloudConfigHelpers.extractCloudflareAccountId(overrideCfAccount)
            ?: overrideCfAccount.trim()

        onSaveCloudSettings(
            cloudSettings.copy(
                cloudImageEnabled = cleanCfToken.isNotEmpty() && extractedCfId.isNotEmpty(),
                cloudImagePreset = "cloudflare",
                cloudImageAccountId = extractedCfId,
                cloudImageModelId = overrideCfModel.trim(),
                cloudImageAspectRatio = overrideCfAr,
                cloudImageApiKeysByPreset = nextImgKeys,
            )
        )
    }

    Surface(
        shape = RoundedCornerShape(16.dp),
        color = NeonPalette.SurfaceGraphite,
        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp)) {
            Text(
                text = "Генерация картинок (Cloudflare Workers AI)",
                style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold),
                color = NeonPalette.TextPrimary,
            )
            Spacer(Modifier.height(8.dp))

            OutlinedButton(
                onClick = {
                    hapticTap()
                    runCatching { uriHandler.openUri(CloudConfigHelpers.CLOUDFLARE_PORTAL_URL) }
                },
                border = BorderStroke(1.dp, NeonPalette.AccentCyan),
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Icon(Icons.AutoMirrored.Rounded.OpenInNew, contentDescription = null, tint = NeonPalette.AccentCyan, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(6.dp))
                Text("Открыть кабинет Cloudflare", color = NeonPalette.AccentCyan)
            }

            Spacer(Modifier.height(8.dp))

            OutlinedTextField(
                value = cfAccountInput,
                onValueChange = { raw ->
                    val extracted = CloudConfigHelpers.extractCloudflareAccountId(raw)
                    cfAccountInput = extracted ?: raw
                },
                label = { Text("Account ID или ссылка из браузера") },
                placeholder = { Text("32-символьный hex или dash.cloudflare.com/...") },
                singleLine = true,
                colors = systemTextFieldColors(NeonPalette.AccentCyan),
                modifier = Modifier.fillMaxWidth(),
            )

            Spacer(Modifier.height(8.dp))

            OutlinedTextField(
                value = cfTokenInput,
                onValueChange = { raw ->
                    cfTokenInput = CloudConfigHelpers.sanitizeApiKeyInput(raw)
                },
                label = { Text("Workers AI Token") },
                singleLine = true,
                visualTransformation = if (showCfToken) VisualTransformation.None else PasswordVisualTransformation(),
                trailingIcon = {
                    IconButton(onClick = { showCfToken = !showCfToken }) {
                        Icon(
                            imageVector = if (showCfToken) Icons.Rounded.VisibilityOff else Icons.Rounded.Visibility,
                            contentDescription = "Показать токен",
                            tint = NeonPalette.TextSecondary,
                        )
                    }
                },
                colors = systemTextFieldColors(NeonPalette.AccentCyan),
                modifier = Modifier.fillMaxWidth(),
            )

            Spacer(Modifier.height(8.dp))

            Box(modifier = Modifier.fillMaxWidth()) {
                OutlinedTextField(
                    value = cfModelInput,
                    onValueChange = {},
                    readOnly = true,
                    label = { Text("Модель Cloudflare") },
                    trailingIcon = {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            if (currentCfMeta != null) {
                                Surface(
                                    shape = RoundedCornerShape(10.dp),
                                    color = NeonPalette.AccentCyanMuted,
                                    modifier = Modifier.padding(end = 4.dp),
                                ) {
                                    Text(
                                        text = currentCfMeta.badge,
                                        style = MaterialTheme.typography.labelSmall,
                                        color = NeonPalette.AccentCyan,
                                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                    )
                                }
                            }
                            IconButton(onClick = { cfModelMenuExpanded = true }) {
                                Icon(Icons.Rounded.ArrowDropDown, contentDescription = "Выбрать модель Cloudflare", tint = NeonPalette.TextSecondary)
                            }
                        }
                    },
                    colors = systemTextFieldColors(NeonPalette.AccentCyan),
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { cfModelMenuExpanded = true },
                )
                DropdownMenu(
                    expanded = cfModelMenuExpanded,
                    onDismissRequest = { cfModelMenuExpanded = false },
                ) {
                    CloudConfigHelpers.CLOUDFLARE_VERIFIED_IMAGE_MODELS.forEach { m ->
                        DropdownMenuItem(
                            text = {
                                Column {
                                    Text("${m.displayName} (${m.badge})")
                                    Text(m.tierNote, style = MaterialTheme.typography.bodySmall, color = NeonPalette.TextSecondary)
                                }
                            },
                            onClick = {
                                cfModelInput = m.modelId
                                cfModelMenuExpanded = false
                                if (CloudConfigHelpers.isFlux1Schnell(m.modelId)) {
                                    cfArInput = "1:1"
                                }
                                persistImageEdits(overrideCfModel = m.modelId, overrideCfAr = cfArInput)
                            },
                        )
                    }
                }
            }

            Spacer(Modifier.height(8.dp))
            Text(
                text = if (isSchnell) {
                    "Соотношение сторон (FLUX.1 Schnell: только 1:1)"
                } else {
                    "Соотношение сторон по умолчанию"
                },
                style = MaterialTheme.typography.labelMedium,
                color = if (isSchnell) NeonPalette.AccentAmber else NeonPalette.TextSecondary,
            )
            Spacer(Modifier.height(4.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                CloudConfigHelpers.ASPECT_RATIO_OPTIONS.take(4).forEach { opt ->
                    val selected = if (isSchnell) opt.id == "1:1" else cfArInput == opt.id
                    FilterChip(
                        selected = selected,
                        enabled = !isSchnell || opt.id == "1:1",
                        onClick = {
                            hapticTap()
                            cfArInput = opt.id
                            persistImageEdits(overrideCfAr = opt.id)
                        },
                        label = { Text(opt.label, style = MaterialTheme.typography.bodySmall) },
                    )
                }
            }

            Spacer(Modifier.height(10.dp))
            Button(
                onClick = {
                    hapticTap()
                    persistImageEdits()
                },
                colors = ButtonDefaults.buttonColors(
                    containerColor = NeonPalette.AccentCyan,
                    contentColor = NeonPalette.BgDeep,
                ),
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Сохранить настройки картинок", fontWeight = FontWeight.SemiBold)
            }
        }
    }
}

@Composable
fun PcConnectionSection(
    connectionConfig: ConnectionConfig?,
    onSaveConnectionSettings: (ConnectionMode, String, String) -> Unit,
    onResetQr: () -> Unit,
) {
    val hapticTap = rememberHapticTap()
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
                text = "Подключение к серверу ПК",
                style = MaterialTheme.typography.titleMedium,
                color = NeonPalette.TextPrimary,
            )
            if (!connectionConfig?.activeBaseUrl.isNullOrBlank()) {
                Spacer(Modifier.height(4.dp))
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
                colors = systemTextFieldColors(NeonPalette.AccentCyan),
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(8.dp))
            OutlinedTextField(
                value = vpnInput,
                onValueChange = { vpnInput = it },
                label = { Text("VPN URL (Tailscale)") },
                singleLine = true,
                colors = systemTextFieldColors(NeonPalette.AccentRose),
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(10.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Button(
                    onClick = {
                        hapticTap()
                        onSaveConnectionSettings(selectedMode, localInput, vpnInput)
                    },
                    enabled = connectionConfig != null,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = NeonPalette.AccentCyan,
                        contentColor = NeonPalette.BgDeep,
                    ),
                    modifier = Modifier.weight(1f),
                ) {
                    Text("Применить подключение")
                }
                OutlinedButton(
                    onClick = {
                        hapticTap()
                        onResetQr()
                    },
                    border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                ) {
                    Icon(Icons.Rounded.QrCodeScanner, contentDescription = "Переподключить QR", tint = NeonPalette.TextPrimary)
                }
            }
        }
    }
}

@Composable
fun ServerArtModelSection(
    isPcOnline: Boolean,
    artModels: List<ArtModelItemDto>,
    activeArtModelId: String,
    isSwitchingArtModel: Boolean,
    onRefreshArtModels: () -> Unit,
    onSelectArtModel: (String) -> Unit,
) {
    val hapticTap = rememberHapticTap()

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
                    text = "Модель генерации арта (ПК)",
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
                    text = if (isPcOnline) "Список арт-моделей пуст" else "Серверные модели доступны при подключении к ПК",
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

@Composable
fun systemTextFieldColors(focusColor: Color) = OutlinedTextFieldDefaults.colors(
    focusedBorderColor = focusColor,
    unfocusedBorderColor = NeonPalette.BorderSubtle,
    focusedTextColor = NeonPalette.TextPrimary,
    unfocusedTextColor = NeonPalette.TextPrimary,
    focusedLabelColor = focusColor,
    unfocusedLabelColor = NeonPalette.TextSecondary,
)
