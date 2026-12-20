package app.sayuncheese.android.ui

import android.graphics.BitmapFactory
import android.os.SystemClock
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.semantics.*
import androidx.compose.ui.unit.*
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.ui.Words.stamp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

internal fun Tile.sticker(still: Boolean) = when {
    !photo -> StickerState.None
    word == stamp.sent -> if (version == draft.card) StickerState.Kept else StickerState.None
    word == stamp.rebuilt -> if (still) StickerState.None else StickerState.Peeled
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
    val queue = remember(still) { SweepQueue() }
    val waits = mutableMapOf<String, Int>()
    for (tile in state.tiles.values.filter { it.word == stamp.rebuilt }.sortedBy { it.rebuiltAt }) {
        waits[tile.version] = key(tile.version) {
            remember { if (still) 0 else queue.reserve(SystemClock.uptimeMillis()).toInt() }
        }
    }
    Page(footer = {
        Column(Modifier.widthIn(max = 704.dp).fillMaxWidth().drawBehind {
            // An empty bar is only its padding, rounded up to whole pixels. It needs no line.
            if (size.height < 30.dp.toPx()) return@drawBehind
            val dash = 6.dp.toPx()
            drawLine(P.inkChimney, Offset.Zero, Offset(size.width, 0f), 3.dp.toPx(),
                pathEffect = PathEffect.dashPathEffect(floatArrayOf(dash, dash)))
        }.padding(12.dp), horizontalAlignment = Alignment.CenterHorizontally,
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
                                    sweep, still, busy || streamBroken || state.complete, load, retry, Modifier.weight(1f))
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
    tile: Tile, index: Int, marks: List<String>, sweep: SweepFrame?, still: Boolean, retryDisabled: Boolean,
    load: (suspend (String) -> ByteArray)?, retry: () -> Unit, modifier: Modifier,
) {
    val shape = RoundedCornerShape(13.dp, 8.dp, 11.dp, 7.dp)
    val face = RoundedCornerShape(6.dp)
    val item = plainItem(tile.draft.template)
    val shown = if (sweep?.swapped == false) tile.draft.card else tile.version
    val tree = remember { PathParser().parsePathString(
        "M50 0L85 40H72L93 70H77L100 100H0L23 70H7L28 40H15Z").toPath() }
    Column(modifier.semantics { isTraversalGroup = true }.drawBehind {
        drawRoundRect(P.inkChimney, Offset(4.dp.toPx(), 5.dp.toPx()), size,
            androidx.compose.ui.geometry.CornerRadius(10.dp.toPx()))
    }.background(P.cardSnow, shape).border(3.dp, P.inkChimney, shape).padding(13.dp),
        verticalArrangement = Arrangement.spacedBy(9.dp)) {
        Box(Modifier.fillMaxWidth().heightIn(min = 182.dp).clip(face)
            .background(if (index % 2 == 0) P.blueFrost else P.pinkCandy).border(3.dp, P.inkChimney, face)) {
            if (item != null) {
                PlainArt(item, Modifier.align(Alignment.Center).size(156.dp))
                return@Box
            }
            Canvas(Modifier.matchParentSize().padding(3.dp)) {
                val hill = Path().apply {
                    moveTo(0f, size.height)
                    cubicTo(0f, size.height * .75f, size.width * .45f, size.height * .54f,
                        size.width, size.height * .54f)
                    lineTo(size.width, size.height)
                }
                drawPath(hill, P.cardSnow)
                drawPath(hill, P.inkChimney, style = Stroke(3.dp.toPx()))
                translate(size.width * .31f, size.height * .30f) {
                    scale(size.width * .0026f, size.height * .0062f, Offset.Zero) {
                        drawPath(tree, P.greenPine)
                    }
                }
            }
            Column(Modifier.padding(16.dp)) {
                Text(shown, color = P.inkChimney, fontFamily = Fonts.display, fontSize = 32.sp)
                if (tile.word != Words.wall.not_made && tile.word != stamp.sent && tile.word !in marks) Label(tile.word)
            }
            Sticker(tile.sticker(still), Modifier.align(Alignment.TopEnd).padding(top = 16.dp, end = 22.dp))
            if (sweep != null) RebuildSweep(sweep, Modifier.matchParentSize())
        }
        Label(item ?: "${Words.wall.card} ${index + 1}")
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
        if (load != null && sweep?.swapped != false) {
            tile.previewKey()?.let { Preview(it, load) }
        }
    }
}

@Composable
internal fun PlainArt(item: String, modifier: Modifier) {
    val envelope = item == Words.wall.envelope
    val paper = remember(item) {
        PathParser().parsePathString(if (envelope)
            "M17 24H83Q88 24 88 29V73Q88 78 83 78H17Q12 78 12 73V29Q12 24 17 24Z"
            else "M34 12H66L80 31V88H20V31Z").toPath()
    }
    val lines = remember(item) {
        PathParser().parsePathString(if (envelope)
            "M14 27L50 56L86 27M14 75L39 48M86 75L61 48"
            else "M50 29Q58 12 74 6M34 54H66M34 68H58").toPath()
    }
    Canvas(modifier) {
        val ink = Stroke(3f, cap = StrokeCap.Round, join = StrokeJoin.Round)
        scale(size.minDimension / 100f, pivot = Offset.Zero) {
            drawPath(paper, P.cardSnow)
            drawPath(paper, P.inkChimney, style = ink)
            val center = Offset(50f, if (envelope) 55f else 29f)
            val radius = if (envelope) 9f else 6f
            if (envelope) drawPath(lines, P.inkChimney, style = ink)
            drawCircle(if (envelope) P.redHolly else P.goldTinsel, radius, center)
            drawCircle(P.inkChimney, radius, center, style = ink)
            if (!envelope) drawPath(lines, P.inkChimney, style = ink)
        }
    }
}

@Composable
private fun Preview(key: PreviewKey, load: suspend (String) -> ByteArray) {
    var image by remember(key) { mutableStateOf<ImageBitmap?>(null) }
    var failed by remember(key) { mutableStateOf(false) }
    LaunchedEffect(key) {
        image = loadPreview {
            val bytes = load(key.id)
            withContext(Dispatchers.Default) {
                checkNotNull(BitmapFactory.decodeByteArray(bytes, 0, bytes.size)).asImageBitmap()
            }
        }
        failed = image == null
    }
    image?.let { OpenCard(it, key.id) }
    if (failed) Label(Words.app.unavailable, P.textBerry)
}
