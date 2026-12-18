package app.sayuncheese.android.ui

import android.graphics.BitmapFactory
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.unit.dp
import app.sayuncheese.android.design.Tokens.Palette as P
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

@Composable
fun WallScreen(
    state: WallState,
    busy: Boolean = false,
    error: String? = null,
    decide: (String, Boolean) -> Unit = { _, _ -> },
    load: (suspend (String) -> ByteArray)? = null,
    controls: @Composable () -> Unit = {},
) {
    Page {
        Heading(Words.wall.cards)
        if (error != null) Label(error, P.textBerry)
        if (busy || state.tiles.isEmpty()) Label(Words.loader.loading)
        controls()
        for ((helper, facts) in state.stamps) {
            Label(helper)
            for ((group, word) in facts) {
                if (word == Words.stamp.unchecked) Label(if (group == "fetch") "Fetch" else "New grant")
                Stamp(word)
            }
        }
        for (tile in state.tiles.values) key(tile.version) {
            Column(
                Modifier.fillMaxWidth().background(P.cardSnow, corners)
                    .border(3.dp, P.inkChimney, corners).padding(14.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                val template = tile.draft.template.substringBefore("-").replaceFirstChar { it.uppercase() }
                Label("$template · ${tile.draft.helper}")
                if (load != null && tile.word in listOf(Words.wall.made, Words.stamp.sent, Words.stamp.rebuilt)) {
                    Preview(tile.version, template, load)
                }
                Stamp(tile.word)
            }
        }
    }
    if (!busy) state.requests.values.firstOrNull()?.let { access ->
        key(access.request) {
            Choice(Words.approve.question(access.helper), Words.approve.allow, Words.approve.deny) {
                decide(access.request, it)
            }
        }
    }
}

@Composable
private fun Preview(id: String, template: String, load: suspend (String) -> ByteArray) {
    var image by remember(id) { mutableStateOf<ImageBitmap?>(null) }
    var failed by remember(id) { mutableStateOf(false) }
    LaunchedEffect(id) {
        try {
            val bytes = load(id)
            image = withContext(Dispatchers.Default) {
                checkNotNull(BitmapFactory.decodeByteArray(bytes, 0, bytes.size)).asImageBitmap()
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            failed = true
        }
    }
    image?.let { Image(it, "$template card", Modifier.fillMaxWidth().heightIn(max = 240.dp)) }
    if (failed) Label(Words.wall.unavailable, P.textBerry)
}
