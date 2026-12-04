package com.cardscout.glasses.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

private val Scheme =
    darkColorScheme(
        primary = Color(0xFFFFCB05),
        onPrimary = Color(0xFF1B1B1B),
        secondary = Color(0xFF40C4FF),
        background = Color(0xFF111316),
        surface = Color(0xFF1A1D21),
        surfaceVariant = Color(0xFF262A30),
        error = Color(0xFFFF5252),
    )

@Composable
fun CardScoutTheme(content: @Composable () -> Unit) = MaterialTheme(colorScheme = Scheme, content = content)
