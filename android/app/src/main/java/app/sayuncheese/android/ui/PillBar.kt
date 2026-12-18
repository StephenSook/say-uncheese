package app.sayuncheese.android.ui

import androidx.compose.animation.core.*
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.*
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.design.Tokens.TimingCurve as Curve
import app.sayuncheese.android.design.WebTiming

internal fun isPill(y: Float) = y > WebTiming.pillScroll
internal fun pillDuration(still: Boolean) = if (still) 0 else D.headerPill

@Composable
internal fun PillBar(scroll: ScrollState) {
    val density = LocalDensity.current.density
    val pill by remember(scroll, density) { derivedStateOf { isPill(scroll.value / density) } }
    val still = reducedMotion()
    val target = if (pill) 1f else 0f
    val motion by animateFloatAsState(target, tween(pillDuration(still), easing = Curve.easeSnap))
    val progress = if (still) target else motion
    val radius = 48.dp * progress
    val shape = RoundedCornerShape(radius)
    Box(Modifier.fillMaxWidth(1f - .08f * progress).drawBehind {
        val shift = 3.dp.toPx() * progress
        drawRoundRect(P.inkChimney, Offset(shift, shift), size,
            CornerRadius(minOf(radius.toPx(), size.height / 2)), alpha = progress)
    }.background(P.paperEggnog, shape).border(3.dp, lerp(P.paperEggnog, P.inkChimney, progress), shape)
        .padding(12.dp), Alignment.Center) { Label(Words.app.title) }
}
