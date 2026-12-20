package app.sayuncheese.android.ui

import androidx.compose.animation.core.*
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.zIndex
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.*
import androidx.compose.material3.Text
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.sp
import app.sayuncheese.android.design.Illustration
import app.sayuncheese.android.design.wordmark
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.design.Tokens.TimingCurve as Curve
import app.sayuncheese.android.design.WebTiming

internal fun isPill(y: Float) = y > WebTiming.pillScroll
internal fun pillDuration(still: Boolean) = if (still) 0 else D.headerPill

@Composable
internal fun PillBar(scroll: ScrollState, asHeading: Boolean = false) {
    val density = LocalDensity.current.density
    val pill by remember(scroll, density) { derivedStateOf { isPill(scroll.value / density) } }
    val still = reducedMotion()
    val target = if (pill) 1f else 0f
    val motion by animateFloatAsState(target, tween(pillDuration(still), easing = Curve.easeSnap))
    val progress = if (still) target else motion
    val radius = 48.dp * progress
    val shape = RoundedCornerShape(radius)
    Row(Modifier.zIndex(1f).widthIn(max = 704.dp).fillMaxWidth(1f - .08f * progress)
        .padding(top = 7.dp, start = 20.dp, end = 20.dp).drawBehind {
        val shift = 3.dp.toPx() * progress
        drawRoundRect(P.inkChimney, Offset(shift, shift), size,
            CornerRadius(minOf(radius.toPx(), size.height / 2)), alpha = progress)
    }.background(P.paperEggnog, shape).border(3.dp, lerp(P.paperEggnog, P.inkChimney, progress), shape)
        .padding(horizontal = 25.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(9.dp)) {
        HeaderDashes()
        Illustration(wordmark, Modifier.size(42.dp).rotate(-8f))
        Text(Words.app.title, if (asHeading) Modifier.semantics { heading() } else Modifier,
            color = P.inkChimney, fontSize = 26.sp, lineHeight = 28.sp,
            fontFamily = Fonts.display, textAlign = TextAlign.Center)
        HeaderDashes()
    }
}

@Composable
private fun RowScope.HeaderDashes() {
    Canvas(Modifier.weight(1f).height(3.dp)) {
        if (size.width == 0f) return@Canvas
        drawLine(P.inkChimney, Offset(0f, center.y), Offset(size.width, center.y), size.height,
            pathEffect = PathEffect.dashPathEffect(floatArrayOf(6.dp.toPx(), 2.dp.toPx())))
    }
}
