package com.neonroute.mobile.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

object NeonPalette {
    val BgDeep = Color(0xFF0B0F17)
    val SurfaceGraphite = Color(0xFF121826)
    val SurfaceElevated = Color(0xFF182032)
    val SurfaceCode = Color(0xFF080B11)
    val TableBg = Color(0xFF0A0E17)
    val TableRowAltBg = Color(0xFF0D131F)
    val TableHeaderBg = Color(0xFF0F172A)
    val BorderSubtle = Color(0xFF26324A)

    val TextPrimary = Color(0xFFF1F5F9)
    val TextSecondary = Color(0xFF94A3B8)

    val AccentCyan = Color(0xFF22D3EE)
    val AccentCyanMuted = Color(0xFF164E63)
    val AccentRose = Color(0xFFF472B6)
    val AccentAmber = Color(0xFFFBBF24)
    val AccentEmerald = Color(0xFF34D399)
    val DangerRed = Color(0xFFEF4444)
}

private val NeonDarkScheme = darkColorScheme(
    primary = NeonPalette.AccentCyan,
    onPrimary = NeonPalette.BgDeep,
    primaryContainer = NeonPalette.AccentCyanMuted,
    onPrimaryContainer = NeonPalette.TextPrimary,
    secondary = NeonPalette.AccentRose,
    onSecondary = NeonPalette.BgDeep,
    background = NeonPalette.BgDeep,
    onBackground = NeonPalette.TextPrimary,
    surface = NeonPalette.SurfaceGraphite,
    onSurface = NeonPalette.TextPrimary,
    surfaceVariant = NeonPalette.SurfaceElevated,
    onSurfaceVariant = NeonPalette.TextSecondary,
    outline = NeonPalette.BorderSubtle,
    error = NeonPalette.DangerRed,
)

private val NeonTypography = Typography(
    titleLarge = TextStyle(fontWeight = FontWeight.SemiBold, fontSize = 20.sp, lineHeight = 26.sp),
    titleMedium = TextStyle(fontWeight = FontWeight.SemiBold, fontSize = 16.sp, lineHeight = 22.sp),
    bodyLarge = TextStyle(fontWeight = FontWeight.Normal, fontSize = 15.sp, lineHeight = 22.sp),
    bodyMedium = TextStyle(fontWeight = FontWeight.Normal, fontSize = 14.sp, lineHeight = 20.sp),
    bodySmall = TextStyle(fontWeight = FontWeight.Normal, fontSize = 12.sp, lineHeight = 16.sp),
    labelMedium = TextStyle(
        fontFamily = FontFamily.SansSerif,
        fontWeight = FontWeight.Medium,
        fontSize = 12.sp,
    ),
)

@Composable
fun NeonRouteTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = NeonDarkScheme,
        typography = NeonTypography,
        content = content,
    )
}
