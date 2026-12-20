package app.sayuncheese.android.ui

import android.content.Intent
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.*
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.*
import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.Tokens.Palette as P

internal fun rollingValue(value: Long, index: Int, ms: Int, still: Boolean): Long {
    val elapsed = (ms - index * D.counterStagger).coerceAtLeast(0)
    return if (still || elapsed >= D.counterRoll) value
        else (value * (elapsed.toDouble() / D.counterRoll)).toLong()
}

@Composable
private fun Counters(summary: Summary) {
    val values = summary.visible
    if (values == null) {
        Box(Modifier.semantics { liveRegion = LiveRegionMode.Assertive }) {
            Label(Words.common.guide, P.textBerry)
        }
        return
    }
    val still = reducedMotion()
    val time = elapsedMillis(values, D.counterRoll + (values.size - 1) * D.counterStagger, still)
    val shape = RoundedCornerShape(6.dp, 10.dp, 5.dp, 8.dp)
    BoxWithConstraints(Modifier.fillMaxWidth().padding(horizontal = 16.dp)) {
        val columns = if (maxWidth >= 250.dp) 2 else 1
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            values.entries.chunked(columns).forEachIndexed { row, items ->
                Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    items.forEachIndexed { col, (label, value) ->
                        val index = row * columns + col
                        val color = when (index) {
                            0 -> P.blueFrost
                            1 -> P.greenPine
                            2 -> P.goldTinsel
                            else -> P.cardSnow
                        }
                        Column(Modifier.weight(1f).fillMaxHeight().background(color, shape).border(3.dp, P.inkChimney, shape)
                            .semantics(mergeDescendants = true) {}.padding(7.dp, 11.dp),
                            verticalArrangement = Arrangement.Center,
                            horizontalAlignment = Alignment.CenterHorizontally) {
                            Text(rollingValue(value, index, time.intValue, still).toString(),
                                Modifier.clearAndSetSemantics { contentDescription = value.toString() },
                                color = P.inkChimney, fontFamily = Fonts.display, fontSize = 48.sp, lineHeight = 55.sp)
                            Text(label, color = P.inkChimney, fontFamily = Fonts.body,
                                fontSize = 16.sp, lineHeight = 24.sp,
                                fontWeight = androidx.compose.ui.text.font.FontWeight.Bold,
                                textAlign = TextAlign.Center)
                        }
                    }
                }
            }
        }
    }
    summary.equation?.let { Text(it, color = P.inkChimney, fontFamily = Fonts.body, fontSize = 16.sp) }
}

@Composable
private fun Checks(wall: WallState) {
    val rows = remember(wall.stamps) { wall.checks() }
    if (rows.isEmpty()) return
    Text(Words.receipt.checks, color = P.inkChimney, fontFamily = Fonts.display, fontSize = 16.sp)
    for ((label, counts) in rows) {
        FlowRow(Modifier.fillMaxWidth().padding(horizontal = 16.dp),
            horizontalArrangement = Arrangement.spacedBy(9.dp), verticalArrangement = Arrangement.spacedBy(9.dp)) {
            Label(label)
            for ((word, count) in counts) {
                if (count == 1) Stamp(word)
                else Row(Modifier.clearAndSetSemantics {
                    contentDescription = Words.app.helpers(word, count)
                }, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Box(Modifier.weight(1f, fill = false)) { Stamp(word) }
                    Label(Words.app.times(count))
                }
            }
        }
    }
}

@Composable
fun ReceiptScreen(
    data: Receipt, busy: Boolean, error: String?, retry: () -> Unit, back: () -> Unit, wall: WallState? = null,
) {
    val summary = remember(data) { Summary(data) }
    val context = LocalContext.current
    Page {
        Box(Modifier.padding(vertical = 8.dp)) { Heading(Words.receipt.title) }
        val shape = RoundedCornerShape(16.dp, 13.dp, 4.dp, 6.dp)
        Column(Modifier.widthIn(max = 544.dp).fillMaxWidth().paperShadow(shape, 5, 6)
            .background(P.paperEggnog, shape).border(3.dp, P.inkChimney, shape).padding(3.dp),
            horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Box(Modifier.fillMaxWidth().padding(bottom = 4.dp)
                .background(P.greenPine, RoundedCornerShape(13.dp, 10.dp, 0.dp, 0.dp))
                .drawBehind { drawRect(P.inkChimney, Offset(0f, size.height - 3.dp.toPx()), Size(size.width, 3.dp.toPx())) }
                .padding(10.dp, 20.dp), Alignment.Center) {
                Text(summary.headline, color = P.inkChimney, fontFamily = Fonts.display,
                    fontSize = 35.sp, lineHeight = 40.sp, textAlign = TextAlign.Center)
            }
            if (!busy && summary.retry) Action(Words.common.retry, P.goldTinsel, retry)
            if (data.takeback == "no_helpers") Label(Words.receipt.guide)
            if (summary.headline == Words.receipt.unknown) data.takeback?.let { Label(it) }
            if (data.takeback == null) summary.guide?.let { Label(it) } else Counters(summary)
            if (wall != null) Checks(wall)
            for ((index, card) in data.wallCards().withIndex()) {
                FlowRow(Modifier.fillMaxWidth().padding(horizontal = 16.dp).drawBehind {
                    val dash = 6.dp.toPx()
                    drawLine(P.inkChimney, Offset.Zero, Offset(size.width, 0f), 2.dp.toPx(),
                        pathEffect = PathEffect.dashPathEffect(floatArrayOf(dash, dash)))
                }.padding(top = 12.dp), horizontalArrangement = Arrangement.SpaceBetween) {
                    val item = plainItem(card.template)
                    Text(item ?: "${Words.wall.card} ${index + 1}", Modifier.padding(vertical = 9.dp),
                        color = P.inkChimney, fontFamily = Fonts.body, fontSize = 16.sp)
                    Stamp(cardVerdict(card.state, item != null))
                }
            }
            Spacer(Modifier.height(8.dp))
        }
        if (error != null) Label(error, P.textBerry)
        if (busy) Label(Words.loader.loading)
        else {
            summary.share?.let { text ->
                Action(Words.app.share) {
                    val send = Intent(Intent.ACTION_SEND).apply {
                        type = "text/plain"
                        putExtra(Intent.EXTRA_TEXT, text)
                    }
                    context.startActivity(Intent.createChooser(send, Words.app.share))
                }
            }
            Action(Words.wall.cards, onClick = back)
        }
    }
}
