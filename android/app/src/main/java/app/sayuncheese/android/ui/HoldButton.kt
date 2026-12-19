package app.sayuncheese.android.ui

import android.os.SystemClock
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.focus.*
import androidx.compose.ui.geometry.*
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.key.*
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.LocalWindowInfo
import androidx.compose.ui.semantics.*
import androidx.compose.ui.unit.*
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.design.WebTiming
import kotlinx.coroutines.delay
import kotlin.math.floor

internal fun isTap(ms: Long) = ms in 0L until WebTiming.tapLimit.toLong()

internal fun ringProgress(ms: Int, still: Boolean): Float {
    val progress = fraction(ms, D.holdConfirm)
    return if (still) floor(progress * 4) / 4 else progress
}

@Composable
fun HoldButton(onConfirm: () -> Unit) {
    val still = reducedMotion()
    val feedback = LocalHapticFeedback.current
    val confirm by rememberUpdatedState(onConfirm)
    val hold = remember(feedback) {
        Hold({ feedback.performHapticFeedback(HapticFeedbackType.LongPress) }) { confirm() }
    }
    val button = remember { FocusRequester() }
    val offer = remember { FocusRequester() }
    var ownsFocus by remember { mutableStateOf(false) }
    var focused by remember { mutableStateOf(false) }
    var active by remember { mutableStateOf<Any?>(null) }
    var pending by remember { mutableStateOf<Any?>(null) }
    var start by remember { mutableLongStateOf(0L) }
    var elapsed by remember { mutableIntStateOf(0) }
    fun dismiss(restore: Boolean = true) {
        if (pending == null) return
        pending = null
        if (restore && ownsFocus) button.requestFocus()
    }
    fun reset() {
        if (active != null) hold.cancel()
        active = null
        elapsed = 0
    }
    fun ask(): Boolean {
        if (active != null) return false
        hold.openDialog()
        pending = Any()
        return true
    }
    fun begin(input: Any) {
        dismiss(false)
        hold.start()
        start = SystemClock.uptimeMillis()
        active = input
    }
    val windowFocused = LocalWindowInfo.current.isWindowFocused
    LaunchedEffect(windowFocused) { if (!windowFocused) reset() }
    LaunchedEffect(active, start) {
        val owner = active ?: return@LaunchedEffect
        val deadline = start + D.holdConfirm
        delay((deadline - SystemClock.uptimeMillis()).coerceAtLeast(0L))
        if (active == owner) {
            elapsed = D.holdConfirm
            hold.advance(D.holdConfirm.toLong())
        }
    }
    LaunchedEffect(active, start, still) {
        if (active == null) return@LaunchedEffect
        while (elapsed < D.holdConfirm) {
            if (still) delay((D.holdConfirm / 4).toLong()) else withFrameMillis { }
            elapsed = maxOf(elapsed, (SystemClock.uptimeMillis() - start).toInt())
        }
    }
    BackHandler(pending != null || active != null) { reset(); dismiss(); hold.cancel() }
    Column(Modifier.onPreviewKeyEvent {
        if (it.key != Key.Escape) false else {
            reset()
            dismiss()
            hold.cancel()
            true
        }
    }, horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Box(Modifier.focusRequester(button).onFocusChanged {
            if (focused && !it.isFocused) reset()
            focused = it.isFocused
        }.onKeyEvent { event ->
            if (event.key !in listOf(Key.Spacebar, Key.Enter, Key.DirectionCenter)) false else {
                if (event.type == KeyEventType.KeyDown && active == null && event.nativeKeyEvent.repeatCount == 0) {
                    begin(event.key)
                } else if (event.type == KeyEventType.KeyUp && active == event.key) {
                    hold.advance(SystemClock.uptimeMillis() - start)
                    reset()
                }
                true
            }
        }.focusable().semantics(mergeDescendants = true) {
            role = Role.Button
            contentDescription = Words.hold.label
            onClick { ask() }
        }.pointerInput(hold) {
            awaitEachGesture {
                val down = awaitFirstDown()
                if (active != null) return@awaitEachGesture
                down.consume()
                begin(down.id)
                try {
                    while (active == down.id) {
                        val point = awaitPointerEvent().changes.firstOrNull { it.id == down.id } ?: break
                        if (point.isConsumed || point.position.x !in 0f..size.width.toFloat() ||
                            point.position.y !in 0f..size.height.toFloat()) break
                        point.consume()
                        if (!point.pressed) {
                            val ms = point.uptimeMillis - down.uptimeMillis
                            val tap = isTap(ms) && elapsed < D.holdConfirm
                            hold.advance(ms)
                            reset()
                            if (tap) ask()
                            break
                        }
                    }
                } finally {
                    if (active == down.id) reset()
                }
            }
        }.drawBehind {
            val radius = CornerRadius(16.dp.toPx())
            drawRoundRect(P.redHolly, Offset(0f, 4.dp.toPx()), size, radius)
            if (focused) drawRoundRect(P.goldTinsel, cornerRadius = radius, style = Stroke(6.dp.toPx()))
        }.background(P.inkChimney, RoundedCornerShape(16.dp))) {
            Text(Words.hold.label, Modifier.padding(25.dp, 17.dp), P.paperEggnog,
                fontSize = 22.sp, fontFamily = Fonts.display)
            Canvas(Modifier.matchParentSize().padding(4.dp)) {
                val outline = Path().apply {
                    addRoundRect(RoundRect(Rect(Offset.Zero, size), CornerRadius(11.dp.toPx())))
                }
                val measure = PathMeasure().apply { setPath(outline, true) }
                val segment = Path()
                measure.getSegment(0f, measure.length * ringProgress(elapsed, still), segment, true)
                drawPath(segment, P.goldTinsel, style = Stroke(4.dp.toPx()))
            }
        }
        val request = pending
        if (request != null) {
            Box(Modifier.focusRequester(offer).onFocusChanged { ownsFocus = it.isFocused }
                .background(P.inkChimney, corners).clickable(role = Role.Button) {
                    if (pending === request) {
                        dismiss()
                        hold.confirm()
                    }
                }.padding(16.dp, 12.dp)) { Label(Words.hold.confirm, P.paperEggnog) }
            LaunchedEffect(request) {
                offer.requestFocus()
                delay(WebTiming.confirmWindow.toLong())
                if (pending === request) {
                    dismiss()
                    hold.cancel()
                }
            }
        }
    }
}
