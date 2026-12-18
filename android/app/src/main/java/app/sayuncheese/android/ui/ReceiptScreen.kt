package app.sayuncheese.android.ui

import android.content.Intent
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.design.Tokens.Palette as P

@Composable
fun ReceiptScreen(data: Receipt, busy: Boolean, error: String?, retry: () -> Unit, back: () -> Unit) {
    val summary = remember(data) { Summary(data) }
    val context = LocalContext.current
    Page {
        Column(
            Modifier.fillMaxWidth().background(P.nightSpruce, corners)
                .border(3.dp, P.inkChimney, corners).padding(18.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Heading("Receipt", P.paperEggnog)
            Stamp(summary.headline)
        }
        summary.guide?.let { Label(it) }
        if (summary.counts == null && summary.guide != Words.common.guide) Label(Words.common.guide)
        summary.counts?.let { counts ->
            Column(Modifier.fillMaxWidth().background(P.cardSnow, corners)
                .border(3.dp, P.inkChimney, corners).padding(16.dp)) {
                for ((label, value) in counts) {
                    Row(Modifier.fillMaxWidth().semantics(mergeDescendants = true) {}.padding(vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Box(Modifier.weight(1f)) { Label(label) }
                        Text(value.toString(), Modifier.widthIn(max = 120.dp), P.inkChimney,
                            fontFamily = Fonts.display, fontSize = 28.sp)
                    }
                }
            }
        }
        if (error != null) Label(error, P.textBerry)
        if (busy) Label(Words.loader.loading)
        else {
            if (summary.retry) Action(Words.common.retry, P.goldTinsel, retry)
            summary.share?.let { text ->
                Action("Share") {
                    val send = Intent(Intent.ACTION_SEND).apply {
                        type = "text/plain"
                        putExtra(Intent.EXTRA_TEXT, text)
                    }
                    context.startActivity(Intent.createChooser(send, "Share"))
                }
            }
            Action(Words.wall.cards, P.blueFrost, back)
        }
    }
}
