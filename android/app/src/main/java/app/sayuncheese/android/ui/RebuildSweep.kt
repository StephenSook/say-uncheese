package app.sayuncheese.android.ui

import androidx.compose.foundation.Canvas
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.graphics.vector.PathParser
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.design.Tokens.TimingCurve as Curve

internal class SweepQueue {
    private var next = 0L
    fun reserve(now: Long): Long {
        val start = maxOf(now, next)
        next = start + D.rebuildStagger
        return start - now
    }
}

internal data class SweepFrame(val swapped: Boolean, val rise: Float, val opacity: Float)

internal fun sweepFrame(ms: Int, still: Boolean): SweepFrame {
    val end = D.rebuildWave + D.rebuildHold
    if (still || ms >= end + D.rebuildReveal) return SweepFrame(true, 0f, 0f)
    return SweepFrame(ms >= D.rebuildWave,
        Curve.easeWipe.transform(fraction(ms, D.rebuildWave)),
        1f - Curve.easeExit.transform(fraction(ms - end, D.rebuildReveal)))
}

@Composable
internal fun rebuildFrame(id: String, wait: Int, still: Boolean): SweepFrame {
    val duration = wait + D.rebuildWave + D.rebuildHold + D.rebuildReveal
    val time = elapsedMillis(id, duration, still)
    return sweepFrame(time.intValue - wait, still)
}

@Composable
internal fun RebuildSweep(frame: SweepFrame, modifier: Modifier) {
    if (frame.opacity == 0f || frame.rise == 0f) return
    val wave = remember { PathParser().parsePathString(
        "M0 8 Q16 -3 31 6 T64 6 T95 6 Q108 0 120 5 V120 H0Z").toPath() }
    val edge = remember { PathParser().parsePathString(
        "M0 8 Q16 -3 31 6 T64 6 T95 6 Q108 0 120 5 V9 Q108 4 95 10 T64 10 T31 10 Q16 1 0 12Z").toPath() }
    Canvas(modifier) {
        clipRect {
            translate(top = size.height * (1 - 1.15f * frame.rise)) {
                scale(size.width / 120, size.height * 1.15f / 120, Offset.Zero) {
                    drawPath(wave, P.redHolly, alpha = frame.opacity)
                    drawPath(edge, P.inkChimney, alpha = .16f * frame.opacity)
                }
            }
        }
    }
}
