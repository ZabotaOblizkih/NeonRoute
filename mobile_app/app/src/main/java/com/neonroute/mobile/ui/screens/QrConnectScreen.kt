package com.neonroute.mobile.ui.screens

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.CloudQueue
import androidx.compose.material.icons.rounded.Devices
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.google.mlkit.vision.barcode.BarcodeScannerOptions
import com.google.mlkit.vision.barcode.BarcodeScanning
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.common.InputImage
import com.neonroute.mobile.ui.theme.NeonPalette
import com.neonroute.mobile.ui.theme.rememberHapticTap
import java.util.concurrent.Executors

@Composable
fun QrConnectScreen(
    isVerifying: Boolean,
    authError: String?,
    syncCloudFromServer: Boolean = true,
    onToggleSyncCloud: (Boolean) -> Unit = {},
    onQrScanned: (String) -> Unit,
    onEnterAutonomousCloud: () -> Unit = {},
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val hapticTap = rememberHapticTap()
    var hasCameraPerm by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) ==
                PackageManager.PERMISSION_GRANTED
        )
    }
    var lastScanned by remember { mutableStateOf<String?>(null) }

    val launcher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        hasCameraPerm = granted
    }

    LaunchedEffect(Unit) {
        if (!hasCameraPerm) {
            launcher.launch(Manifest.permission.CAMERA)
        }
    }

    LaunchedEffect(authError) {
        if (authError != null) {
            lastScanned = null
        }
    }

    Surface(
        modifier = Modifier.fillMaxSize(),
        color = NeonPalette.BgDeep,
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 20.dp, vertical = 18.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "NeonRoute",
                    style = MaterialTheme.typography.titleLarge.copy(fontWeight = FontWeight.Bold),
                    color = NeonPalette.TextPrimary,
                )
                Spacer(Modifier.width(8.dp))
                Box(
                    modifier = Modifier
                        .size(8.dp)
                        .clip(CircleShape)
                        .background(NeonPalette.AccentCyan),
                )
            }

            Spacer(Modifier.height(14.dp))

            Surface(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(20.dp),
                color = NeonPalette.SurfaceGraphite,
                border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
            ) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 18.dp, vertical = 20.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Surface(
                        shape = RoundedCornerShape(12.dp),
                        color = NeonPalette.AccentCyanMuted.copy(alpha = 0.55f),
                        border = BorderStroke(1.dp, NeonPalette.AccentCyan.copy(alpha = 0.35f)),
                    ) {
                        Icon(
                            imageVector = Icons.Rounded.Devices,
                            contentDescription = null,
                            tint = NeonPalette.AccentCyan,
                            modifier = Modifier
                                .padding(10.dp)
                                .size(22.dp),
                        )
                    }

                    Spacer(Modifier.height(12.dp))

                    Text(
                        text = "Подключение к ПК",
                        style = MaterialTheme.typography.titleLarge,
                        color = NeonPalette.TextPrimary,
                        textAlign = TextAlign.Center,
                    )
                    Spacer(Modifier.height(4.dp))
                    Text(
                        text = "Наведите камеру на QR-код в NeonRoute на ПК",
                        style = MaterialTheme.typography.bodySmall,
                        color = NeonPalette.TextSecondary,
                        textAlign = TextAlign.Center,
                    )

                    Spacer(Modifier.height(16.dp))

                    if (hasCameraPerm) {
                        val cameraExecutor = remember { Executors.newSingleThreadExecutor() }
                        DisposableEffect(Unit) {
                            onDispose { cameraExecutor.shutdown() }
                        }

                        Box(
                            modifier = Modifier
                                .size(240.dp)
                                .clip(RoundedCornerShape(16.dp))
                                .background(NeonPalette.BgDeep),
                            contentAlignment = Alignment.Center,
                        ) {
                            AndroidView(
                                modifier = Modifier.fillMaxSize(),
                                factory = { ctx ->
                                    val previewView = PreviewView(ctx)
                                    val cameraProviderFuture = ProcessCameraProvider.getInstance(ctx)
                                    val options = BarcodeScannerOptions.Builder()
                                        .setBarcodeFormats(Barcode.FORMAT_QR_CODE)
                                        .build()
                                    val scanner = BarcodeScanning.getClient(options)

                                    cameraProviderFuture.addListener({
                                        val cameraProvider = cameraProviderFuture.get()
                                        val preview = Preview.Builder().build().also {
                                            it.surfaceProvider = previewView.surfaceProvider
                                        }
                                        val analysis = ImageAnalysis.Builder()
                                            .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                                            .build()
                                        analysis.setAnalyzer(cameraExecutor) { imageProxy ->
                                            val mediaImage = imageProxy.image
                                            if (mediaImage != null && !isVerifying) {
                                                val img = InputImage.fromMediaImage(
                                                    mediaImage,
                                                    imageProxy.imageInfo.rotationDegrees,
                                                )
                                                scanner.process(img)
                                                    .addOnSuccessListener { barcodes ->
                                                        val raw = barcodes.firstOrNull()?.rawValue
                                                        if (!raw.isNullOrBlank() && raw != lastScanned) {
                                                            lastScanned = raw
                                                            onQrScanned(raw)
                                                        }
                                                    }
                                                    .addOnCompleteListener { imageProxy.close() }
                                            } else {
                                                imageProxy.close()
                                            }
                                        }
                                        runCatching {
                                            cameraProvider.unbindAll()
                                            cameraProvider.bindToLifecycle(
                                                lifecycleOwner,
                                                CameraSelector.DEFAULT_BACK_CAMERA,
                                                preview,
                                                analysis,
                                            )
                                        }
                                    }, ContextCompat.getMainExecutor(ctx))
                                    previewView
                                },
                            )

                            QrFrameOverlay(modifier = Modifier.fillMaxSize())

                            if (isVerifying) {
                                Box(
                                    modifier = Modifier
                                        .fillMaxSize()
                                        .background(NeonPalette.BgDeep.copy(alpha = 0.65f)),
                                    contentAlignment = Alignment.Center,
                                ) {
                                    CircularProgressIndicator(color = NeonPalette.AccentCyan)
                                }
                            }
                        }
                    } else {
                        Surface(
                            modifier = Modifier
                                .fillMaxWidth()
                                .height(160.dp),
                            shape = RoundedCornerShape(14.dp),
                            color = NeonPalette.BgDeep,
                            border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                        ) {
                            Column(
                                modifier = Modifier.fillMaxSize().padding(16.dp),
                                verticalArrangement = Arrangement.Center,
                                horizontalAlignment = Alignment.CenterHorizontally,
                            ) {
                                Text(
                                    text = "Нужен доступ к камере для сканирования QR",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = NeonPalette.TextSecondary,
                                    textAlign = TextAlign.Center,
                                )
                                Spacer(Modifier.height(10.dp))
                                Button(
                                    onClick = {
                                        hapticTap()
                                        launcher.launch(Manifest.permission.CAMERA)
                                    },
                                ) {
                                    Text("Разрешить камеру")
                                }
                            }
                        }
                    }

                    Spacer(Modifier.height(16.dp))

                    Surface(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .clickable {
                                hapticTap()
                                onToggleSyncCloud(!syncCloudFromServer)
                            },
                        shape = RoundedCornerShape(12.dp),
                        color = NeonPalette.BgDeep.copy(alpha = 0.85f),
                        border = BorderStroke(1.dp, NeonPalette.BorderSubtle),
                    ) {
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(horizontal = 12.dp, vertical = 10.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = "Синхронизировать облачные ключи с ПК",
                                    style = MaterialTheme.typography.bodyMedium.copy(fontWeight = FontWeight.Medium),
                                    color = NeonPalette.TextPrimary,
                                )
                                Spacer(Modifier.height(2.dp))
                                Text(
                                    text = "Перенесёт токены Cloudflare Workers AI, OpenRouter и Groq",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = NeonPalette.TextSecondary,
                                )
                            }
                            Spacer(Modifier.width(8.dp))
                            Checkbox(
                                checked = syncCloudFromServer,
                                onCheckedChange = {
                                    hapticTap()
                                    onToggleSyncCloud(it)
                                },
                                colors = CheckboxDefaults.colors(
                                    checkedColor = NeonPalette.AccentCyan,
                                    checkmarkColor = NeonPalette.BgDeep,
                                    uncheckedColor = NeonPalette.TextSecondary,
                                ),
                            )
                        }
                    }
                }
            }

            if (!authError.isNullOrBlank()) {
                Spacer(Modifier.height(12.dp))
                Surface(
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                    color = NeonPalette.SurfaceElevated,
                    border = BorderStroke(1.dp, NeonPalette.DangerRed),
                ) {
                    Text(
                        text = authError,
                        style = MaterialTheme.typography.bodySmall,
                        color = NeonPalette.DangerRed,
                        modifier = Modifier.padding(12.dp),
                        textAlign = TextAlign.Center,
                    )
                }
            }

            Spacer(Modifier.height(18.dp))

            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                HorizontalDivider(modifier = Modifier.weight(1f), color = NeonPalette.BorderSubtle)
                Text(
                    text = "или",
                    style = MaterialTheme.typography.bodySmall,
                    color = NeonPalette.TextSecondary,
                    modifier = Modifier.padding(horizontal = 12.dp),
                )
                HorizontalDivider(modifier = Modifier.weight(1f), color = NeonPalette.BorderSubtle)
            }

            Spacer(Modifier.height(16.dp))

            OutlinedButton(
                onClick = {
                    hapticTap()
                    onEnterAutonomousCloud()
                },
                border = BorderStroke(1.25.dp, NeonPalette.AccentCyan),
                shape = RoundedCornerShape(14.dp),
                modifier = Modifier
                    .fillMaxWidth()
                    .height(50.dp),
            ) {
                Icon(
                    imageVector = Icons.Rounded.CloudQueue,
                    contentDescription = null,
                    tint = NeonPalette.AccentCyan,
                    modifier = Modifier.size(20.dp),
                )
                Spacer(Modifier.width(8.dp))
                Text(
                    text = "Войти автономно через Cloud API",
                    style = MaterialTheme.typography.bodyMedium.copy(fontWeight = FontWeight.Medium),
                    color = NeonPalette.TextPrimary,
                )
            }

            Spacer(Modifier.height(8.dp))
            Text(
                text = "Облачные LLM и генерация картинок без ПК",
                style = MaterialTheme.typography.bodySmall,
                color = NeonPalette.TextSecondary,
                textAlign = TextAlign.Center,
            )

            Spacer(Modifier.height(20.dp))
            Text(
                text = "Защищено шифрованием AES-256",
                style = MaterialTheme.typography.labelMedium,
                color = NeonPalette.TextSecondary.copy(alpha = 0.7f),
                textAlign = TextAlign.Center,
            )
        }
    }
}

@Composable
private fun QrFrameOverlay(modifier: Modifier = Modifier) {
    Canvas(modifier = modifier) {
        val pad = 16.dp.toPx()
        val cornerLen = 28.dp.toPx()
        val stroke = 3.5.dp.toPx()
        val color = NeonPalette.AccentCyan

        // Top-Left
        drawLine(color, Offset(pad, pad), Offset(pad + cornerLen, pad), strokeWidth = stroke, cap = StrokeCap.Round)
        drawLine(color, Offset(pad, pad), Offset(pad, pad + cornerLen), strokeWidth = stroke, cap = StrokeCap.Round)

        // Top-Right
        drawLine(color, Offset(size.width - pad - cornerLen, pad), Offset(size.width - pad, pad), strokeWidth = stroke, cap = StrokeCap.Round)
        drawLine(color, Offset(size.width - pad, pad), Offset(size.width - pad, pad + cornerLen), strokeWidth = stroke, cap = StrokeCap.Round)

        // Bottom-Left
        drawLine(color, Offset(pad, size.height - pad), Offset(pad + cornerLen, size.height - pad), strokeWidth = stroke, cap = StrokeCap.Round)
        drawLine(color, Offset(pad, size.height - pad - cornerLen), Offset(pad, size.height - pad), strokeWidth = stroke, cap = StrokeCap.Round)

        // Bottom-Right
        drawLine(color, Offset(size.width - pad - cornerLen, size.height - pad), Offset(size.width - pad, size.height - pad), strokeWidth = stroke, cap = StrokeCap.Round)
        drawLine(color, Offset(size.width - pad, size.height - pad - cornerLen), Offset(size.width - pad, size.height - pad), strokeWidth = stroke, cap = StrokeCap.Round)

        // Scan laser line
        drawLine(
            color = color.copy(alpha = 0.75f),
            start = Offset(pad + 6.dp.toPx(), size.height * 0.5f),
            end = Offset(size.width - pad - 6.dp.toPx(), size.height * 0.5f),
            strokeWidth = 2.dp.toPx(),
            cap = StrokeCap.Round,
        )
    }
}
