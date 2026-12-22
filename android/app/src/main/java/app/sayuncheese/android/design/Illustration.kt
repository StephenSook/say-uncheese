package app.sayuncheese.android.design

import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.graphics.Matrix
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.unit.dp
import androidx.compose.foundation.layout.*

@Composable
internal fun TemplateDrawing(template: String) {
    val name = template.removeSuffix("-v1")
    val plain = template == "envelope-v1" || template == "tag-v1"
    if (plain) {
        Illustration(CardArt.art.getValue(name), Modifier.fillMaxSize(.72f))
    } else {
        val layers = CardArt.cards[name] ?: CardArt.cards.getValue("globe")
        Illustration(layers, Modifier.fillMaxHeight(.9f).aspectRatio(CardArt.WIDTH / CardArt.HEIGHT), card = true)
    }
}

internal val wordmark = CardArt.art.getValue("wordmark")

/** The helper's character; an unknown helper id draws the snowman. */
internal fun helperArt(helper: String?) = CardArt.helpers[helper] ?: CardArt.art.getValue("helper")

@Composable
internal fun Illustration(
    layers: List<CardLayer>, modifier: Modifier, card: Boolean = false, scaleLines: Boolean = false,
) {
    Box(modifier.drawWithCache {
        // The caller sets the aspect ratio, including the wide, shallow table.
        val sx = size.width / CardArt.WIDTH
        val sy = size.height / if (card) CardArt.HEIGHT else CardArt.WIDTH
        val matrix = Matrix().apply { scale(sx, sy) }
        val paths = layers.map { PathParser().parsePathString(it.path).toPath().apply { transform(matrix) } }
        onDrawBehind {
            layers.forEachIndexed { i, layer ->
                layer.fill?.let { drawPath(paths[i], it) }
                layer.line?.let {
                    val width = if (card || scaleLines) layer.width * sx else layer.width.dp.toPx()
                    drawPath(paths[i], it, style = Stroke(width, cap = StrokeCap.Round, join = StrokeJoin.Round))
                }
            }
        }
    })
}

@Composable
internal fun Studio(modifier: Modifier, window: Boolean = false) {
    Box(modifier, contentAlignment = Alignment.BottomCenter) {
        Illustration(CardArt.art.getValue("helper"), Modifier.fillMaxWidth(if (window) .6f else .88f)
            .offset(y = if (window) (-30).dp else (-5).dp).aspectRatio(1f))
        Illustration(CardArt.art.getValue("table"), Modifier.fillMaxWidth(if (window) .82f else 1f)
            .fillMaxHeight(if (window) .17f else .13f))
    }
}
