package app.sayuncheese.android.ui

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.unit.*
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.Tokens.TimingCurve.easeSnap
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.ui.Words.stamp

internal data class Verdict(val shape: String, val icon: String, val color: Color)

private const val circle = "M16 2a14 14 0 1 0 0 28a14 14 0 1 0 0-28Z"
private const val square = "M3 3L29 2L30 29L2 30Z"
private const val ticket = "M2 5H30V12Q23 16 30 20V27H2V20Q9 16 2 12Z"
private const val burst = "M16 1L20 6L27 5L26 12L31 16L26 20L27 27L20 26L16 31L12 26L5 27L6 20L1 16L6 12L5 5L12 6Z"

internal val verdicts = mapOf(
    Words.wall.photo to Verdict(square, "M7 8H25V24H7ZM8 21L14 15L18 19L21 16L25 20M20 12H21", P.goldTinsel),
    stamp.cut to Verdict(square, "M9 9L23 23M9 23L23 9", P.greenPine),
    stamp.denied to Verdict(circle, "M8 16H24", P.greenPine),
    stamp.refused to Verdict(ticket, "M22 20V14H11M15 10L11 14L15 18", P.greenPine),
    stamp.not_cut to Verdict(burst, "M16 10V17M16 22V21", P.pinkCandy),
    stamp.not_denied to Verdict(square, "M8 16H24M18 10L24 16L18 22", P.pinkCandy),
    stamp.allowed to Verdict(circle, "M10 15V24H22V15ZM13 15V11A4 4 0 0 1 21 11", P.pinkCandy),
    stamp.unchecked to Verdict(circle, "M12 12A4 4 0 1 1 18 15L16 17V18M16 23V22", P.goldTinsel),
    stamp.none_open to Verdict(square, "M8 16H13L15 19H18L20 16H24M8 16V23H24V16L21 9H11Z", P.blueFrost),
    stamp.sent to Verdict(ticket, "M9 11H23V21H9ZM9 11L16 17L23 11", P.blueFrost),
    stamp.rebuilt to Verdict(burst, "M9 16L14 21L23 11", P.greenPine),
    stamp.not_rebuilt to Verdict(square, "M12 10V22M20 10V22", P.goldTinsel),
    stamp.unchanged to Verdict(circle, "M9 13H23M9 19H23", P.blueFrost),
    stamp.changed to Verdict(burst, "M9 13H23M9 19H23M20 9L12 23", P.pinkCandy),
)

internal fun stampScale(ms: Int, still: Boolean) =
    if (still) 1f else 1f + .15f * (1f - easeSnap.transform(fraction(ms, D.press)))

@Composable
internal fun Stamp(word: String) {
    val mark = verdicts[if (word == Words.receipt.S) stamp.sent else word] ?: return Label(word)
    val outline = remember(mark) { PathParser().parsePathString(mark.shape).toPath() }
    val icon = remember(mark) { PathParser().parsePathString(mark.icon).toPath() }
    val shape = if (mark.shape == circle) RoundedCornerShape(32.dp)
        else RoundedCornerShape(9.dp, 6.dp, 10.dp, 6.dp)
    val still = reducedMotion()
    val elapsed = elapsedMillis(word, D.press, still)
    Row(Modifier.graphicsLayer {
        rotationZ = -2f
        scaleX = stampScale(elapsed.intValue, still)
        scaleY = scaleX
    }.background(mark.color, shape).border(3.dp, P.inkChimney, shape)
        .padding(7.dp, 6.dp, 12.dp, 6.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Canvas(Modifier.size(30.dp)) {
            scale(size.width / 32f, pivot = Offset.Zero) {
                drawPath(outline, P.paperEggnog)
                drawPath(outline, P.inkChimney, style = Stroke(2.5f, join = StrokeJoin.Round))
                drawPath(icon, P.inkChimney, style = Stroke(3f, cap = StrokeCap.Round, join = StrokeJoin.Round))
            }
        }
        Text(word, color = P.inkChimney, fontFamily = Fonts.display, fontSize = 17.sp, lineHeight = 19.sp)
    }
}
