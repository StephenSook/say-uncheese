package app.sayuncheese.android.ui

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.sayuncheese.android.design.Tokens.Palette as P

internal val corners = RoundedCornerShape(14.dp, 11.dp, 15.dp, 10.dp)

internal fun Modifier.paperShadow(shape: Shape, x: Int = 4, y: Int = 4) = drawBehind {
    val outline = shape.createOutline(size, layoutDirection, this)
    translate(x.dp.toPx(), y.dp.toPx()) { drawOutline(outline, P.inkChimney) }
}

@Composable
internal fun Page(top: Int = 17, footer: @Composable () -> Unit = {}, content: @Composable ColumnScope.() -> Unit) {
    val scroll = rememberScrollState()
    Column(Modifier.fillMaxSize().background(P.paperEggnog).safeDrawingPadding(),
        horizontalAlignment = Alignment.CenterHorizontally) {
        PillBar(scroll)
        Column(
            Modifier.weight(1f).widthIn(max = 704.dp).fillMaxWidth().verticalScroll(scroll)
                .padding(start = 20.dp, end = 20.dp, top = top.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            content = content,
        )
        footer()
    }
}

@Composable
internal fun Heading(label: String, size: TextUnit = 38.sp) {
    val focus = LocalDiveFocus.current
    val modifier = if (focus == null) Modifier else Modifier.focusRequester(focus).focusable(!LocalDiving.current)
    Text(label, modifier.semantics { heading() }, P.inkChimney, fontFamily = Fonts.display,
        fontSize = size, lineHeight = size * 1.1f, textAlign = TextAlign.Center)
}

@Composable
internal fun Label(label: String, color: Color = P.inkChimney) {
    Text(label, color = color, fontFamily = Fonts.body, fontSize = 17.sp,
        fontWeight = FontWeight.Bold, lineHeight = 23.sp)
}

@Composable
internal fun Action(label: String, fill: Color = P.goldTinsel, onClick: () -> Unit) {
    SnowButton(label, fill, onClick = onClick)
}

@Composable
internal fun RequestStrip(helper: String, decide: (Boolean) -> Unit) {
    val gap = Arrangement.spacedBy(12.dp)
    Column(Modifier.fillMaxWidth().background(P.cardSnow, corners).border(3.dp, P.inkChimney, corners)
        .semantics { isTraversalGroup = true }.padding(16.dp), verticalArrangement = gap) {
        Label(Words.approve.question(helper))
        FlowRow(horizontalArrangement = gap, verticalArrangement = gap) {
            Action(Words.approve.allow, P.goldTinsel) { decide(true) }
            Action(Words.approve.deny, P.cardSnow) { decide(false) }
        }
    }
}
