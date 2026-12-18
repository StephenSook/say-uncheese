package app.sayuncheese.android.ui

import android.os.SystemClock
import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.*
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.key.*
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.*
import androidx.compose.ui.unit.dp
import app.sayuncheese.android.design.Tokens
import app.sayuncheese.android.design.Tokens.Palette as P

@Composable
fun HoldButton(onConfirm: () -> Unit) {
    val reduced = reducedMotion()
    val feedback = LocalHapticFeedback.current
    val confirm by rememberUpdatedState(onConfirm)
    val hold = remember(feedback) {
        Hold({ feedback.performHapticFeedback(HapticFeedbackType.LongPress) }) { confirm() }
    }
    var dialog by remember { mutableStateOf(false) }
    var started by remember { mutableStateOf<Long?>(null) }
    var progress by remember { mutableFloatStateOf(0f) }
    val duration = Tokens.Duration.holdConfirm.toLong()
    fun ask(): Boolean {
        hold.openDialog()
        dialog = true
        return true
    }

    LaunchedEffect(started, reduced) {
        val start = started
        progress = 0f
        if (start != null && !reduced) {
            while (progress < 1f) {
                withFrameMillis {
                    progress = ((SystemClock.uptimeMillis() - start).toFloat() / duration).coerceIn(0f, 1f)
                }
            }
        }
    }

    Row(
        Modifier.sizeIn(minHeight = 56.dp, minWidth = 48.dp)
            .background(P.inkChimney, corners)
            .semantics(mergeDescendants = true) {
                role = Role.Button
                contentDescription = Words.hold.label
                onClick { ask() }
            }.onKeyEvent {
                it.type == KeyEventType.KeyUp && it.key in listOf(Key.Enter, Key.Spacebar, Key.DirectionCenter) && ask()
            }.focusable()
            .pointerInput(hold) {
                awaitEachGesture {
                    val down = awaitFirstDown()
                    down.consume()
                    hold.start()
                    started = down.uptimeMillis
                    try {
                        val ended = withTimeoutOrNull(duration) {
                            val up = waitForUpOrCancellation()
                            if (up != null) {
                                up.consume()
                                hold.advance(up.uptimeMillis - down.uptimeMillis)
                            }
                            true
                        }
                        if (ended == null) hold.advance(duration)
                    } finally {
                        hold.cancel()
                        started = null
                    }
                }
            }.padding(16.dp, 12.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Canvas(Modifier.size(30.dp)) {
            val stroke = 4.dp.toPx()
            drawCircle(P.paperEggnog, size.minDimension / 2 - stroke / 2, style = Stroke(stroke))
            val fraction = if (reduced) (if (started == null) 0f else 1f) else progress
            drawArc(P.goldTinsel, -90f, 360f * fraction, false,
                Offset(stroke / 2, stroke / 2), Size(size.width - stroke, size.height - stroke),
                style = Stroke(stroke))
        }
        Label(Words.hold.label, P.paperEggnog)
    }
    if (dialog) {
        Choice(Words.hold.question, Words.hold.confirm, Words.hold.cancel) {
            dialog = false
            if (it) hold.confirm() else hold.cancel()
        }
    }
}
