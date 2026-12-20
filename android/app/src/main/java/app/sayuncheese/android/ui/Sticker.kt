package app.sayuncheese.android.ui

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.*
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.design.Tokens.ReducedDuration
import app.sayuncheese.android.design.Tokens.TimingCurve as Curve

internal enum class StickerState { None, Placed, Peeled, Kept }
internal data class StickerFrame(
    val front: Float = 1f, val fold: Float = 1f, val lift: Float = 0f,
    val flight: Float = 0f, val alpha: Float = 1f, val label: Boolean = false,
)

internal fun stickerFrame(state: StickerState, ms: Int, still: Boolean): StickerFrame {
    if (state == StickerState.None) return StickerFrame(alpha = 0f)
    if (state == StickerState.Placed && !still) {
        val t = fraction(ms, D.stickerOn)
        val fold = if (t < .65f) .65f * Curve.easeSnap.transform(t / .65f)
            else .65f + .35f * Curve.easeSnap.transform((t - .65f) / .35f)
        return StickerFrame(Curve.easeSnap.transform(t), fold)
    }
    if (state != StickerState.Peeled) return StickerFrame()
    if (still) {
        val fade = fraction(ms, ReducedDuration.peelOff)
        return StickerFrame(alpha = 1 - fade, label = fade == 1f)
    }
    val t = fraction(ms, D.peelOff)
    val flight = Curve.easeDive.transform(((t - .32f) / .68f).coerceAtLeast(0f))
    val lift = if (t < .32f) Curve.easeDive.transform(t / .32f) else 1 - flight
    return StickerFrame(lift = lift, flight = flight, alpha = 1 - Curve.easeDive.transform(t))
}

@Composable
internal fun Sticker(state: StickerState, modifier: Modifier = Modifier, drawing: ImageBitmap? = null) {
    if (state == StickerState.None) return
    val still = reducedMotion()
    val duration = when (state) {
        StickerState.Placed -> D.stickerOn
        StickerState.Peeled -> if (still) ReducedDuration.peelOff else D.peelOff
        else -> 0
    }
    val time = elapsedMillis(state, duration, still && state == StickerState.Placed)
    val frame = stickerFrame(state, time.intValue, still)
    if (frame.label) {
        Box(modifier.graphicsLayer { rotationZ = -4f }.background(P.paperEggnog)
            .border(3.dp, P.inkChimney).padding(8.dp, 4.dp)) { Label(Words.common.takenBack) }
        return
    }
    if (frame.alpha <= 0f) return
    Canvas(modifier.fillMaxWidth(.38f).aspectRatio(.8f).graphicsLayer {
        alpha = frame.alpha
        cameraDistance = 384.dp.toPx()
        rotationX = 32 * frame.lift
        rotationZ = -4 - 6 * frame.lift + 36 * frame.flight
        scaleX = 1 + .12f * frame.lift
        scaleY = scaleX
        translationX = size.width * .6f * frame.flight
        translationY = -size.height * 1.3f * frame.flight
    }) {
        val w = size.width
        val h = size.height
        val edge = Path().apply {
            moveTo(0f, 0f)
            lineTo(w, 0f)
            listOf(1f, .9f, .77f, .65f, .54f, .4f, .28f, .16f, 0f).forEachIndexed { i, x ->
                lineTo(x * w, if (i % 2 == 0) h else h * .99f)
            }
            close()
        }
        val rim = Stroke(3.dp.toPx())
        clipRect(bottom = h * frame.front + 4.dp.toPx(), right = w + 4.dp.toPx()) {
            translate(3.dp.toPx(), 4.dp.toPx()) { drawPath(edge, P.inkChimney) }
            drawPath(edge, P.cardSnow)
            drawPath(edge, P.inkChimney, style = rim)
            val origin = Offset(.07f * w, .07f * h)
            val photo = Size(.86f * w, .73f * h)
            if (drawing == null) {
                drawRect(P.blueFrost, origin, photo)
                drawCircle(P.pinkCandy, .2f * w, Offset(.5f * w, .36f * h))
            } else {
                drawImage(drawing, dstOffset = IntOffset(origin.x.toInt(), origin.y.toInt()),
                    dstSize = IntSize(photo.width.toInt(), photo.height.toInt()))
            }
            drawRect(P.inkChimney, origin, photo, style = rim)
        }
        if (frame.fold < 1f) {
            val y = h * frame.fold
            val curl = (1 - frame.fold) * w * .18f
            val flap = Path().apply {
                moveTo(0f, y)
                lineTo(w, y)
                lineTo(w + curl, 2 * y - h)
                lineTo(curl, 2 * y - h)
                close()
            }
            drawPath(flap, Brush.linearGradient(listOf(P.cardSnow, P.paperEggnog, P.goldTinsel),
                Offset(0f, 2 * y - h), Offset(.2f * w, y)))
            drawPath(flap, P.inkChimney, style = rim)
        }
    }
}
