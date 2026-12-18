package app.sayuncheese.android.ui

import android.provider.Settings
import androidx.compose.runtime.Composable
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.ui.platform.LocalContext
import app.sayuncheese.android.design.Tokens

val LocalReducedMotion = compositionLocalOf<Boolean?> { null }

@Composable
fun reducedMotion(): Boolean = LocalReducedMotion.current ?: (
    Settings.Global.getFloat(
        LocalContext.current.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f
    ) == 0f
)

fun introDuration(reduced: Boolean) =
    if (reduced) Tokens.ReducedDuration.introDive else Tokens.Duration.introDive
