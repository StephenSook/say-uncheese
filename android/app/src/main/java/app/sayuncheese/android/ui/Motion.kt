package app.sayuncheese.android.ui

import android.database.ContentObserver
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import app.sayuncheese.android.design.Tokens

val LocalReducedMotion = compositionLocalOf<Boolean?> { null }

@Composable
fun reducedMotion(): Boolean {
    LocalReducedMotion.current?.let { return it }
    val resolver = LocalContext.current.contentResolver
    val setting = Settings.Global.ANIMATOR_DURATION_SCALE
    fun read() = Settings.Global.getFloat(resolver, setting, 1f) == 0f
    var still by remember(resolver) { mutableStateOf(read()) }
    DisposableEffect(resolver) {
        val observer = object : ContentObserver(Handler(Looper.getMainLooper())) {
            override fun onChange(selfChange: Boolean) { still = read() }
        }
        resolver.registerContentObserver(Settings.Global.getUriFor(setting), false, observer)
        still = read()
        onDispose { resolver.unregisterContentObserver(observer) }
    }
    return still
}

fun introDuration(reduced: Boolean) =
    if (reduced) Tokens.ReducedDuration.introDive else Tokens.Duration.introDive

internal fun fraction(ms: Int, duration: Int) =
    if (duration == 0) 1f else (ms.toFloat() / duration).coerceIn(0f, 1f)

// Each event owns its clock. Turning motion back on must not replay finished events.
@Composable
internal fun elapsedMillis(event: Any, duration: Int, still: Boolean): IntState {
    val time = remember(event) { mutableIntStateOf(if (still) duration else 0) }
    LaunchedEffect(time, still, duration) {
        if (still) time.intValue = duration
        else if (time.intValue < duration) {
            val start = withFrameMillis { it } - time.intValue
            while (time.intValue < duration) {
                time.intValue = withFrameMillis { (it - start).toInt().coerceIn(0, duration) }
            }
        }
    }
    return time
}
