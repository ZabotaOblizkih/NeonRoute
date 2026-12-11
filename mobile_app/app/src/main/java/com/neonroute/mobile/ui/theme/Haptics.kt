package com.neonroute.mobile.ui.theme

import android.view.HapticFeedbackConstants
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.LocalView

@Composable
fun rememberHapticTap(): () -> Unit {
    val view = LocalView.current
    val haptic = LocalHapticFeedback.current
    return remember(view, haptic) {
        {
            val handled = runCatching {
                view.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP)
            }.getOrDefault(false)
            if (!handled) {
                runCatching { haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove) }
            }
        }
    }
}

@Composable
fun rememberHapticClick(onClick: () -> Unit): () -> Unit {
    val tap = rememberHapticTap()
    return remember(tap, onClick) {
        {
            tap()
            onClick()
        }
    }
}
