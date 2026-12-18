package app.sayuncheese.android.ui

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CutCornerShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.ui.Words.stamp

internal val corners = RoundedCornerShape(14.dp, 11.dp, 15.dp, 10.dp)

@Composable
internal fun Page(content: @Composable ColumnScope.() -> Unit) {
    Box(Modifier.fillMaxSize().background(P.paperEggnog).safeDrawingPadding(), Alignment.TopCenter) {
        Column(
            Modifier.widthIn(max = 560.dp).fillMaxWidth().verticalScroll(rememberScrollState())
                .padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            content = content,
        )
    }
}

@Composable
internal fun Heading(label: String, color: Color = P.inkChimney) {
    Text(label, Modifier.semantics { heading() }, color, fontFamily = Fonts.display,
        fontSize = 36.sp, lineHeight = 41.sp)
}

@Composable
internal fun Label(label: String, color: Color = P.inkChimney) {
    Text(label, color = color, fontFamily = Fonts.body, fontSize = 17.sp,
        fontWeight = FontWeight.Bold, lineHeight = 23.sp)
}

@Composable
internal fun Action(label: String, fill: Color = P.inkChimney, onClick: () -> Unit) {
    Box(
        Modifier.sizeIn(minHeight = 48.dp, minWidth = 48.dp)
            .background(fill, corners).border(3.dp, P.inkChimney, corners)
            .clickable(role = Role.Button, onClick = onClick)
            .semantics { contentDescription = label }.padding(16.dp, 12.dp),
        contentAlignment = Alignment.Center,
    ) { Label(label, if (fill == P.inkChimney) P.paperEggnog else P.inkChimney) }
}

@Composable
internal fun Choice(question: String, yes: String, no: String, decide: (Boolean) -> Unit) {
    Dialog(onDismissRequest = { decide(false) }) {
        Column(
            Modifier.background(P.cardSnow, corners).border(3.dp, P.inkChimney, corners)
                .verticalScroll(rememberScrollState()).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Label(question)
            Action(yes, P.goldTinsel) { decide(true) }
            Action(no) { decide(false) }
        }
    }
}

@Composable
internal fun Stamp(word: String) {
    val (icon, fill, shape) = when (word) {
        stamp.sent -> Triple("➜", P.blueFrost, CutCornerShape(0.dp, 12.dp, 0.dp, 12.dp))
        stamp.rebuilt, stamp.cut, stamp.denied, stamp.refused, Words.common.takenBack ->
            Triple("✓", P.greenPine, RoundedCornerShape(18.dp))
        stamp.not_rebuilt, stamp.not_cut, stamp.not_denied, stamp.allowed, Words.receipt.incomplete ->
            Triple("!", P.redHolly, CutCornerShape(8.dp))
        else -> Triple("•", P.goldTinsel, RoundedCornerShape(5.dp))
    }
    Row(Modifier.background(fill, shape).border(2.dp, P.inkChimney, shape)
        .padding(horizontal = 12.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Text(icon, Modifier.clearAndSetSemantics {}.padding(end = 6.dp), P.inkChimney,
            fontSize = 19.sp, fontWeight = FontWeight.Bold)
        Label(word)
    }
}
