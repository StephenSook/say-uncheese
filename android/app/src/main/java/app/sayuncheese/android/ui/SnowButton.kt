package app.sayuncheese.android.ui

import androidx.compose.animation.core.*
import androidx.compose.foundation.*
import androidx.compose.foundation.interaction.*
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.*
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.input.pointer.*
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.design.Tokens.TimingCurve as Curve
import app.sayuncheese.android.design.WebTiming
import kotlinx.coroutines.delay
import kotlin.random.Random

internal fun snowDuration(fill: Boolean, still: Boolean) =
    if (still) 0 else if (fill) D.fillRise else D.fillFall

internal fun pressScale(pressed: Boolean, still: Boolean) = if (pressed && !still) .96f else 1f

@Composable
internal fun SnowButton(label: String, icicles: Boolean, onClick: () -> Unit) {
    val still = reducedMotion()
    val interactions = remember { MutableInteractionSource() }
    val hovered by interactions.collectIsHoveredAsState()
    val pressed by interactions.collectIsPressedAsState()
    val focused by interactions.collectIsFocusedAsState()
    var touch by remember { mutableStateOf<Offset?>(null) }
    val fill = touch != null || hovered
    var ink by remember { mutableStateOf(false) }
    LaunchedEffect(fill, still) {
        if (!still) delay(D.fillLabelDelay.toLong())
        ink = fill
    }
    val down = pressed || touch != null
    val scale by animateFloatAsState(pressScale(down, still),
        tween(if (still) 0 else D.press, easing = if (down) Curve.easeSnap else Curve.easeOvershoot))
    val amount by animateFloatAsState(if (fill) 1f else 0f,
        tween(snowDuration(fill, still), easing = if (fill) Curve.easeSnap else Curve.easeExit))
    val drift = remember { PathParser().parsePathString(
        "M0 8 Q14 0 31 6 T65 5 T95 6 Q110 9 120 2 V120 H0Z").toPath() }
    Box(Modifier.graphicsLayer {
        scaleX = if (still) 1f else scale
        scaleY = scaleX
    }.sizeIn(minHeight = 48.dp, minWidth = 48.dp).drawBehind {
        if (focused) {
            val radius = CornerRadius(14.dp.toPx())
            drawRoundRect(P.inkChimney, cornerRadius = radius, style = Stroke(12.dp.toPx()))
            drawRoundRect(P.goldTinsel, cornerRadius = radius, style = Stroke(6.dp.toPx()))
        }
    }.pointerInput(Unit) {
        awaitPointerEventScope {
            try {
                while (true) {
                    val point = awaitPointerEvent(PointerEventPass.Final).changes.firstOrNull() ?: break
                    if (point.type == PointerType.Touch && point.pressed && !point.previousPressed) {
                        touch = point.position
                    } else if (!point.pressed || point.isConsumed || !Rect(Offset.Zero, Size(size.width.toFloat(), size.height.toFloat())).contains(point.position)) {
                        touch = null
                    }
                }
            } finally { touch = null }
        }
    }.clickable(interactionSource = interactions, indication = null, role = Role.Button, onClick = onClick),
        contentAlignment = Alignment.Center) {
        Canvas(Modifier.matchParentSize().clip(corners).background(P.inkChimney)) {
            val origin = touch
            val progress = if (still) (if (fill) 1f else 0f) else amount
            if (origin != null && !still) {
                scale(progress, pivot = origin) { drawRect(P.goldTinsel) }
            } else if (progress > 0f) {
                translate(top = size.height * (1 - 1.14f * progress)) {
                    scale(size.width / 120, size.height * 1.14f / 120, Offset.Zero) {
                        drawPath(drift, P.goldTinsel)
                    }
                }
            }
        }
        if (icicles) {
            val count = remember { Random.nextInt(3, 6) }
            repeat(count) { i -> Icicle(.16f + i * .66f / (count - 1), still, Modifier.matchParentSize()) }
        }
        Box(Modifier.border(3.dp, P.inkChimney, corners).padding(19.dp, 13.dp)) {
            val dark = if (still) fill else ink
            Label(label, if (dark) P.inkChimney else P.paperEggnog)
        }
    }
}

@Composable
private fun Icicle(left: Float, still: Boolean, modifier: Modifier) {
    val height = remember { (9 + Random.nextFloat() * 7).dp }
    val position = remember(left) { left + Random.nextFloat() * .04f }
    val drop = remember { Animatable(0f) }
    LaunchedEffect(still) {
        drop.snapTo(0f)
        if (!still) while (true) {
            delay(Random.nextInt(WebTiming.icicleRestMin, WebTiming.icicleRestMax).toLong())
            val duration = Random.nextInt(WebTiming.icicleGrowMin, WebTiming.icicleGrowMax)
            drop.animateTo(1f, tween(duration, easing = Curve.easeExit))
            drop.animateTo(2f, tween(D.fillFall, easing = Curve.easeExit))
            drop.snapTo(0f)
        }
    }
    Canvas(modifier) {
        val x = size.width * position
        val y = size.height
        val w = 10.dp.toPx()
        val h = height.toPx()
        val path = Path().apply {
            moveTo(x, y)
            cubicTo(x, y + h * 1.4f, x + w, y + h * 1.4f, x + w, y)
            close()
        }
        drawPath(path, P.blueFrost)
        drawPath(path, P.inkChimney, style = Stroke(2.dp.toPx()))
        val t = if (still) 0f else drop.value
        if (t > 0f) {
            val center = Offset(x + w / 2, y + h + (t - 1).coerceAtLeast(0f) * 29.dp.toPx())
            val radius = 3.5.dp.toPx() * minOf(t, 1f)
            val alpha = minOf(t, 2f - t)
            drawCircle(P.blueFrost, radius, center, alpha)
            drawCircle(P.inkChimney, radius, center, alpha, Stroke(1.dp.toPx()))
        }
    }
}
