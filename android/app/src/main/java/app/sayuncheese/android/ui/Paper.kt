package app.sayuncheese.android.ui

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.sayuncheese.android.design.Tokens.Palette as P

internal val corners = RoundedCornerShape(14.dp, 11.dp, 15.dp, 10.dp)

@Composable
internal fun Page(footer: @Composable () -> Unit = {}, content: @Composable ColumnScope.() -> Unit) {
    val scroll = rememberScrollState()
    Column(Modifier.fillMaxSize().background(P.paperEggnog).safeDrawingPadding(),
        horizontalAlignment = Alignment.CenterHorizontally) {
        PillBar(scroll)
        Column(
            Modifier.weight(1f).widthIn(max = 704.dp).fillMaxWidth().verticalScroll(scroll).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            content = content,
        )
        footer()
    }
}

@Composable
internal fun Heading(label: String, color: Color = P.inkChimney) {
    val focus = LocalDiveFocus.current
    val modifier = if (focus == null) Modifier else Modifier.focusRequester(focus).focusable(!LocalDiving.current)
    Text(label, modifier.semantics { heading() }, color, fontFamily = Fonts.display,
        fontSize = 36.sp, lineHeight = 41.sp)
}

@Composable
internal fun Label(label: String, color: Color = P.inkChimney) {
    Text(label, color = color, fontFamily = Fonts.body, fontSize = 17.sp,
        fontWeight = FontWeight.Bold, lineHeight = 23.sp)
}

@Composable
internal fun Action(label: String, fill: Color = P.inkChimney, onClick: () -> Unit) {
    SnowButton(label, icicles = fill == P.goldTinsel, onClick = onClick)
}

@Composable
internal fun RequestStrip(helper: String, decide: (Boolean) -> Unit) {
    val gap = Arrangement.spacedBy(12.dp)
    Column(Modifier.fillMaxWidth().background(P.cardSnow, corners).border(3.dp, P.inkChimney, corners)
        .semantics { isTraversalGroup = true }.padding(16.dp), verticalArrangement = gap) {
        Label(Words.approve.question(helper))
        FlowRow(horizontalArrangement = gap, verticalArrangement = gap) {
            RequestButton(Words.approve.allow, P.goldTinsel) { decide(true) }
            RequestButton(Words.approve.deny, P.cardSnow) { decide(false) }
        }
    }
}

@Composable
private fun RequestButton(label: String, fill: Color, onClick: () -> Unit) {
    Box(Modifier.clip(corners).background(fill).border(3.dp, P.inkChimney, corners)
        .clickable(role = Role.Button, onClick = onClick).heightIn(min = 48.dp).padding(16.dp, 10.dp),
        contentAlignment = Alignment.Center) {
        Label(label)
    }
}
