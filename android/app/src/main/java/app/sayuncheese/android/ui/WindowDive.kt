package app.sayuncheese.android.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.*
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.*
import androidx.compose.ui.input.key.*
import androidx.compose.ui.layout.boundsInWindow
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.unit.*
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.design.Tokens.TimingCurve as Curve
import app.sayuncheese.android.design.WebTiming
import kotlinx.coroutines.delay
import kotlin.math.roundToInt

internal data class DiveFrame(val scale: Float, val enter: Float)

internal fun diveFrame(ms: Int, zoom: Float, still: Boolean): DiveFrame {
    if (still) return DiveFrame(1f, 1f)
    val progress = Curve.easeDive.transform(fraction(ms, D.introDive))
    val enter = Curve.easeSnap.transform(fraction(ms - D.introPageEntrance, D.revealOpacity))
    return DiveFrame(1 + (zoom - 1) * progress, enter)
}

@Composable
internal fun WindowDive(
    target: Rect? = null,
    cover: @Composable () -> Unit,
    content: @Composable () -> Unit,
) {
    val still = reducedMotion()
    var finished by remember { mutableStateOf(still || target?.isEmpty == true) }
    val focus = remember { FocusRequester() }
    val skip = remember { FocusRequester() }
    val background = if (target == null && !finished && !still) P.blueFrost else P.paperEggnog
    BoxWithConstraints(Modifier.fillMaxSize().background(background)) {
        val w = constraints.maxWidth.toFloat()
        val h = constraints.maxHeight.toFloat()
        val side = minOf(w * .65f, h * .54f, with(LocalDensity.current) { 416.dp.toPx() })
        val box = target ?: Rect((w - side) / 2, (h - side) / 2, (w + side) / 2, (h + side) / 2)
        val playing = !finished && !still && !box.isEmpty
        val zoom = if (playing) 1.06f * maxOf(w / box.width, h / box.height) else 1f
        val clock = elapsedMillis(Unit, D.introDive, !playing)
        val frame = diveFrame(clock.intValue, zoom, !playing)
        Box(Modifier.fillMaxSize().graphicsLayer {
            alpha = frame.enter
            translationY = (1 - frame.enter) * 16.dp.toPx()
        }.then(if (playing) Modifier.clearAndSetSemantics {} else Modifier)) {
            CompositionLocalProvider(LocalDiveFocus provides focus, LocalDiving provides playing) {
                content()
            }
        }
        if (playing) {
            BackHandler { finished = true }
            LaunchedEffect(Unit) {
                skip.requestFocus()
                delay((D.introDive + WebTiming.introSafety).toLong())
                finished = true
            }
            LaunchedEffect(clock.intValue >= D.introDive) {
                if (clock.intValue >= D.introDive) finished = true
            }
            val progress = Curve.easeDive.transform(fraction(clock.intValue, D.introDive))
            val density = LocalDensity.current
            Box(Modifier.fillMaxSize().focusRequester(skip).onPreviewKeyEvent {
                if (it.key == Key.Escape) { finished = true; true } else false
            }.clickable(onClickLabel = Words.loader.skip) { finished = true }) {
                Box(Modifier.absoluteOffset { IntOffset(box.left.roundToInt(), box.top.roundToInt()) }
                    .size(with(density) { box.width.toDp() }, with(density) { box.height.toDp() })
                    .graphicsLayer {
                        scaleX = frame.scale
                        scaleY = frame.scale
                        translationX = (w / 2 - box.center.x) * progress
                        translationY = (h / 2 - box.center.y) * progress
                        alpha = 1f - frame.enter
                    }, Alignment.Center) { cover() }
            }
        } else {
            LaunchedEffect(Unit) {
                finished = true
                focus.requestFocus()
            }
        }
    }
}

internal val LocalDiveFocus = compositionLocalOf<FocusRequester?> { null }
internal val LocalDiving = compositionLocalOf { false }

@Composable
internal fun OpenCard(image: ImageBitmap, label: String, openLabel: String) {
    var bounds by remember { mutableStateOf(Rect.Zero) }
    var open by remember(image) { mutableStateOf(false) }
    val ratio = image.width.toFloat() / image.height
    val fit = if (ratio > 1f) Modifier.fillMaxWidth(.9f) else Modifier.fillMaxHeight(.9f)
    val shape = RoundedCornerShape(5.dp)
    Image(image, openLabel, fit.aspectRatio(ratio).clip(shape).border(3.dp, P.inkChimney, shape)
        .onGloballyPositioned { bounds = it.boundsInWindow() }.clickable { open = true })
    if (open) Dialog({ open = false }, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        WindowDive(bounds, cover = { Image(image, null, Modifier.fillMaxSize()) }) {
            Column(Modifier.fillMaxSize().safeDrawingPadding().padding(16.dp),
                horizontalAlignment = Alignment.CenterHorizontally) {
                PillBar(rememberScrollState())
                Heading(label)
                Image(image, label, Modifier.fillMaxWidth().weight(1f))
                Action(Words.wall.cards) { open = false }
            }
        }
    }
}
