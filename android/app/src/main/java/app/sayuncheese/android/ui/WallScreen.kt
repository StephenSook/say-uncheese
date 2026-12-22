package app.sayuncheese.android.ui

import android.graphics.BitmapFactory
import android.os.SystemClock
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.semantics.*
import androidx.compose.ui.unit.*
import app.sayuncheese.android.design.CardArt
import app.sayuncheese.android.design.Illustration
import app.sayuncheese.android.design.TemplateDrawing
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.ui.Words.stamp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

internal fun Tile.helperDrawing() = CardArt.helpers[draft.helper] ?: CardArt.art.getValue("helper")

internal fun Tile.sticker(still: Boolean, committed: Boolean = false) = when {
    !photo -> StickerState.None
    word == stamp.sent -> if (version == draft.card) StickerState.Kept else StickerState.None
    committed || word == stamp.rebuilt -> if (still) StickerState.None else StickerState.Peeled
    else -> StickerState.Placed
}

@Composable
fun WallScreen(
    state: WallState,
    busy: Boolean = false,
    error: String? = null,
    decide: (String, Boolean) -> Unit = { _, _ -> },
    load: (suspend (String) -> ByteArray)? = null,
    retry: () -> Unit = {},
    streamBroken: Boolean = false,
    prepareAnnouncements: (WallState) -> List<Pair<String, String>> = { emptyList() },
    onPublished: (List<Pair<String, String>>) -> Unit = {},
    drawing: ByteArray? = null,
    controls: @Composable () -> Unit = {},
) {
    var message by remember { mutableStateOf(emptyList<Pair<String, String>>()) }
    LaunchedEffect(state.announcements) {
        // Publish a change to an existing live region, including on the first visit.
        withFrameNanos { }
        val fresh = prepareAnnouncements(state)
        message = fresh
    }
    val still = reducedMotion()
    val stickerImage = remember(drawing) {
        drawing?.let { BitmapFactory.decodeByteArray(it, 0, it.size)?.asImageBitmap() }
    }
    val queue = remember(still) { SweepQueue() }
    val waits = mutableMapOf<String, Int>()
    for (tile in state.tiles.values.filter { it.word == stamp.rebuilt }.sortedBy { it.rebuiltAt }) {
        waits[tile.version] = key(tile.version) {
            remember { if (still) 0 else queue.reserve(SystemClock.uptimeMillis()).toInt() }
        }
    }
    Page(top = 13, footer = {
        Column(Modifier.widthIn(max = 704.dp).fillMaxWidth().padding(horizontal = 12.dp).drawBehind {
            // An empty bar is only its padding, rounded up to whole pixels. It needs no line.
            if (size.height < 30.dp.toPx()) return@drawBehind
            val dash = 6.dp.toPx()
            drawLine(P.inkChimney, Offset.Zero, Offset(size.width, 0f), 3.dp.toPx(),
                pathEffect = PathEffect.dashPathEffect(floatArrayOf(dash, dash)))
        }.padding(start = 8.dp, top = 12.dp, end = 8.dp, bottom = 14.dp), horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (error != null) Label(error, P.textBerry)
            controls()
        }
    }) {
        Heading(Words.wall.cards)
        if (busy || (!streamBroken && error == null && state.tiles.isEmpty() &&
                !state.committed && state.receiptStatus == null)) Label(Words.loader.loading)
        if (!busy && !streamBroken) {
            for (access in state.requests.values) key(access.request) {
                RequestStrip(access.helper) { decide(access.request, it) }
            }
        }
        BoxWithConstraints(Modifier.fillMaxWidth().semantics { contentDescription = Words.wall.cards }) {
            val tiles = state.tiles.values.toList()
            val columns = if (maxWidth >= 567.dp && tiles.size > 1) 2 else 1
            Column(verticalArrangement = Arrangement.spacedBy(22.dp)) {
                tiles.chunked(columns).forEachIndexed { i, row ->
                    Row(horizontalArrangement = Arrangement.spacedBy(22.dp)) {
                        row.forEachIndexed { j, tile ->
                            key(tile.draft.card) {
                                val wait = waits[tile.version]
                                val sweep = if (wait != null) rebuildFrame(tile.version, wait, still) else null
                                WallTile(tile, i * columns + j, state.marks(tile),
                                    sweep, tile.sticker(still, state.committed), busy || streamBroken || state.complete, load, retry,
                                    stickerImage, Modifier.weight(1f))
                            }
                        }
                        if (row.size < columns) Spacer(Modifier.weight(1f))
                    }
                }
                for ((helper, facts) in state.stamps) {
                    if (Words.wall.none_unsent in facts.values) Label("$helper ${Words.wall.none_unsent}")
                }
            }
            val batch = message
            val description = batch.joinToString(". ") { (card, word) -> "$card $word" }
            Box(Modifier.size(1.dp).semantics {
                liveRegion = LiveRegionMode.Polite
                contentDescription = description
            })
            // This effect runs after Compose applies the description to the live region.
            LaunchedEffect(batch) { if (batch.isNotEmpty()) onPublished(batch) }
        }
    }
}

@Composable
private fun WallTile(
    tile: Tile, index: Int, marks: List<String>, sweep: SweepFrame?, sticker: StickerState,
    retryDisabled: Boolean,
    load: (suspend (String) -> ByteArray)?, retry: () -> Unit, drawing: ImageBitmap?, modifier: Modifier,
) {
    val shape = RoundedCornerShape(13.dp, 8.dp, 11.dp, 7.dp)
    val face = RoundedCornerShape(6.dp)
    val item = plainItem(tile.draft.template)
    val label = item ?: "${Words.wall.card} ${index + 1}"
    val sky = when (index % 3) {
        0 -> P.blueFrost
        1 -> P.pinkCandy
        else -> P.goldTinsel
    }
    val preview = if (load != null && sweep?.swapped != false) tile.previewKey() else null
    var image by remember(preview) { mutableStateOf<ImageBitmap?>(null) }
    var failed by remember(preview) { mutableStateOf(false) }
    if (preview != null && load != null) {
        LaunchedEffect(preview) {
            image = loadPreview {
                val bytes = load(preview.id)
                withContext(Dispatchers.Default) {
                    checkNotNull(BitmapFactory.decodeByteArray(bytes, 0, bytes.size)).asImageBitmap()
                }
            }
            failed = image == null
        }
    }
    Column(modifier.semantics { isTraversalGroup = true }.paperShadow(shape, 4, 5)
        .background(P.cardSnow, shape).border(3.dp, P.inkChimney, shape)
        .padding(start = 13.dp, top = 13.dp, end = 13.dp, bottom = 20.dp),
        verticalArrangement = Arrangement.spacedBy(9.dp)) {
        Box(Modifier.fillMaxWidth().aspectRatio(1f).clip(face).background(sky)
            .border(3.dp, P.inkChimney, face).padding(3.dp).drawBehind {
                val hill = Path().apply {
                    moveTo(0f, size.height)
                    cubicTo(0f, size.height * .75f, size.width * .45f, size.height * .54f,
                        size.width, size.height * .54f)
                    lineTo(size.width, size.height)
                }
                drawPath(hill, P.cardSnow)
                drawPath(hill, P.inkChimney, style = Stroke(3.dp.toPx()))
            }, contentAlignment = Alignment.Center) {
            val picture = image
            if (picture == null) {
                TemplateDrawing(tile.draft.template)
            } else {
                val open = item ?: "${Words.receipt.card} ${index + 1}"
                OpenCard(picture, label, open)
            }
            if (sticker != StickerState.None && (picture == null || tile.word != stamp.sent)) {
                Column(Modifier.matchParentSize(), horizontalAlignment = Alignment.CenterHorizontally) {
                    Spacer(Modifier.fillMaxHeight(.24f))
                    Sticker(sticker, drawing = drawing)
                }
            }
            if (tile.draft.helper.isNotEmpty()) {
                Illustration(tile.helperDrawing(), Modifier.align(Alignment.TopStart)
                    .padding(start = 3.dp, top = 5.dp).fillMaxWidth(.16f)
                    .wrapContentWidth(Alignment.Start).widthIn(max = 56.dp).aspectRatio(1f),
                    scaleLines = true)
            }
            if (item == null && tile.word in listOf(Words.wall.queued, Words.wall.fetching, Words.wall.made)) {
                val tag = RoundedCornerShape(11.dp, 8.dp, 12.dp, 7.dp)
                Box(Modifier.align(Alignment.BottomEnd).padding(8.dp).background(P.paperEggnog, tag)
                    .border(3.dp, P.inkChimney, tag).padding(11.dp, 4.dp)) { Label(tile.word) }
            }
            if (sweep != null) RebuildSweep(sweep, Modifier.matchParentSize())
        }
        Label(label)
        if (marks.isNotEmpty()) FlowRow(horizontalArrangement = Arrangement.spacedBy(9.dp),
            verticalArrangement = Arrangement.spacedBy(9.dp)) {
            for (word in marks) key(word) { Stamp(word) }
        }
        if (tile.word == stamp.not_rebuilt) {
            tile.reason?.takeUnless { it == "failed" }?.let { reason ->
                Label(reason.replaceFirstChar { it.uppercase() })
            }
            if (!retryDisabled) Action(Words.common.retry, onClick = retry)
        }
        if (failed) Label(Words.app.unavailable, P.textBerry)
    }
}
