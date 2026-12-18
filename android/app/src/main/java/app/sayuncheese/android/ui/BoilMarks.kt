package app.sayuncheese.android.ui

import androidx.compose.foundation.Canvas
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.layout.boundsInWindow
import androidx.compose.ui.layout.onGloballyPositioned
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.design.Tokens.TimingCurve as Curve
import kotlinx.coroutines.delay

internal enum class Mark(val lines: List<List<Offset>>) {
    Snowflake(listOf(
        listOf(Offset(32f, 3f), Offset(32f, 61f)),
        listOf(Offset(6f, 17f), Offset(58f, 47f)),
        listOf(Offset(6f, 47f), Offset(58f, 17f)),
        listOf(Offset(23f, 9f), Offset(32f, 20f), Offset(41f, 9f)),
        listOf(Offset(23f, 55f), Offset(32f, 44f), Offset(41f, 55f)),
        listOf(Offset(6f, 28f), Offset(20f, 25f), Offset(16f, 12f)),
        listOf(Offset(48f, 52f), Offset(44f, 39f), Offset(58f, 36f)),
        listOf(Offset(6f, 36f), Offset(20f, 39f), Offset(16f, 52f)),
        listOf(Offset(48f, 12f), Offset(44f, 25f), Offset(58f, 28f)),
    )),
    Star(listOf(
        listOf(Offset(31f, 3f), Offset(34f, 23f)),
        listOf(Offset(39f, 26f), Offset(54f, 9f)),
        listOf(Offset(44f, 32f), Offset(61f, 35f)),
        listOf(Offset(39f, 39f), Offset(49f, 56f)),
        listOf(Offset(31f, 43f), Offset(28f, 61f)),
        listOf(Offset(24f, 39f), Offset(8f, 51f)),
        listOf(Offset(3f, 29f), Offset(21f, 31f)),
        listOf(Offset(13f, 7f), Offset(26f, 24f)),
    )),
    Swash(listOf(
        listOf(Offset(2f, 40f), Offset(10f, 34f), Offset(29f, 29f), Offset(48f, 28f), Offset(62f, 31f), Offset(36f, 34f), Offset(17f, 41f)),
    )),
    Arrow(listOf(
        listOf(Offset(4f, 48f), Offset(9f, 31f), Offset(21f, 20f), Offset(38f, 18f), Offset(57f, 32f)),
        listOf(Offset(48f, 12f), Offset(60f, 34f), Offset(36f, 38f)),
    )),
}

internal data class MarkFrame(val index: Int, val reveal: Float)

internal fun markFrame(ms: Int, still: Boolean) = if (still) MarkFrame(0, 1f)
    else MarkFrame(ms / D.marksBoil % 3, Curve.easeSnap.transform(fraction(ms, D.drawIn)))

private fun variants(mark: Mark, seed: Int): List<List<Path>> {
    var state = seed
    fun jitter(): Float {
        state = state * 1664525 + 1013904223
        return state.toUInt().toFloat() / 2147483648f - 1f
    }
    return List(3) {
        mark.lines.map { line ->
            Path().apply {
                line.forEachIndexed { i, point ->
                    val x = point.x + jitter()
                    val y = point.y + jitter()
                    if (i == 0) moveTo(x, y) else lineTo(x, y)
                }
            }
        }
    }
}

@Composable
internal fun BoilMarks(mark: Mark, still: Boolean, modifier: Modifier, seed: Int = 1) {
    val paths = remember(mark, seed) { variants(mark, seed) }
    var visible by remember { mutableStateOf(false) }
    var step by remember { mutableIntStateOf(0) }
    val trace = elapsedMillis(visible, if (visible) D.drawIn else 0, still)
    LaunchedEffect(visible, still) {
        if (!still && visible) {
            while (true) {
                delay(D.marksBoil.toLong())
                step = (step + 1) % paths.size
            }
        }
    }
    Canvas(modifier.onGloballyPositioned { visible = !it.boundsInWindow().isEmpty }) {
        val frame = markFrame(step * D.marksBoil + trace.intValue, still)
        val ink = Stroke(width = 4f, cap = StrokeCap.Round, join = StrokeJoin.Round)
        scale(size.minDimension / 64, pivot = Offset.Zero) {
            for (path in paths[frame.index]) {
                if (frame.reveal == 1f) drawPath(path, P.inkChimney, style = ink)
                else {
                    val measure = PathMeasure().apply { setPath(path, false) }
                    val partial = Path()
                    measure.getSegment(0f, measure.length * frame.reveal, partial, true)
                    drawPath(partial, P.inkChimney, style = ink)
                }
            }
        }
    }
}
