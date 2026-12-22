package app.sayuncheese.android.ui

import android.graphics.Bitmap
import android.graphics.Paint
import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.*
import androidx.compose.ui.input.key.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.ui.Alignment
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.unit.sp
import app.sayuncheese.android.design.Studio
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.unit.dp
import app.sayuncheese.android.design.Tokens.Palette as P
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer

private const val SIDE = 512

internal fun inkRadius(distance: Float, length: Float, speed: Float, taper: Boolean): Float {
    val tip = if (taper) minOf(distance, length - distance, 12f) / 12f else 1f
    return 3.5f * (1f - .35f * speed) * tip
}

private fun Offset.bounded() = Offset(x.coerceIn(0f, SIDE.toFloat()), y.coerceIn(0f, SIDE.toFloat()))

private class Drawing {
    private val bitmap = Bitmap.createBitmap(SIDE, SIDE, Bitmap.Config.ARGB_8888)
    val image = bitmap.asImageBitmap()
    private val canvas = android.graphics.Canvas(bitmap)
    private val ink = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = P.inkChimney.toArgb()
        style = Paint.Style.STROKE
        strokeWidth = 7f
        strokeCap = Paint.Cap.ROUND
    }
    var strokes by mutableIntStateOf(0)
        private set

    private val saved = Bitmap.createBitmap(SIDE, SIDE, Bitmap.Config.ARGB_8888)
    private val points = mutableListOf<Offset>()
    var cursor by mutableStateOf(Offset(256f, 256f))
    var hint by mutableStateOf<String?>(null)

    init { clear() }

    fun clear() {
        canvas.drawColor(P.cardSnow.toArgb())
        cursor = Offset(256f, 256f)
        hint = null
        points.clear()
        strokes = 0
    }

    fun begin(at: Offset) {
        android.graphics.Canvas(saved).drawBitmap(bitmap, 0f, 0f, null)
        points.clear()
        extend(at)
    }

    fun extend(at: Offset) {
        val point = at.bounded()
        if (point == points.lastOrNull()) return
        points.add(point)
        canvas.drawBitmap(saved, 0f, 0f, null)
        if (points.size == 1) canvas.drawPoint(point.x, point.y, ink)
        else {
            val lengths = points.zipWithNext { a, b -> (b - a).getDistance() }
            val total = lengths.sum()
            var distance = 0f
            var speed = 0f
            for ((i, length) in lengths.withIndex()) {
                val a = points[i]
                val b = points[i + 1]
                speed += .35f * ((length / 7f).coerceAtMost(1f) - speed)
                val steps = kotlin.math.ceil(length / 2f).toInt().coerceAtLeast(1)
                for (j in 0 until steps) {
                    val t = (j + .5f) / steps
                    ink.strokeWidth = 2 * inkRadius(distance + t * length, total, speed, points.size > 2)
                    val start = a + (b - a) * (j.toFloat() / steps)
                    val end = a + (b - a) * ((j + 1f) / steps)
                    canvas.drawLine(start.x, start.y, end.x, end.y, ink)
                }
                distance += length
            }
            ink.strokeWidth = 7f
        }
        strokes++
    }

    fun move(delta: Offset, draw: Boolean) {
        val from = cursor
        cursor = (cursor + delta).bounded()
        if (draw) {
            begin(from)
            extend(cursor)
        }
        hint = "${Words.draw.position} ${cursor.x.toInt()}, ${cursor.y.toInt()}. ${Words.draw.guide}"
    }

    fun doodle() {
        clear()
        canvas.drawCircle(256f, 256f, 175f, ink)
        canvas.drawLine(196f, 198f, 196f, 222f, ink)
        canvas.drawLine(316f, 198f, 316f, 222f, ink)
        canvas.drawArc(168f, 214f, 344f, 346f, 15f, 150f, false, ink)
        strokes++
    }

    fun png(): ByteArray {
        val output = ByteArrayOutputStream()
        check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, output))
        // Bitmap encoders can include colour space metadata. Keep the RGBA image only.
        val bytes = output.toByteArray()
        val buffer = ByteBuffer.wrap(bytes)
        output.reset()
        output.write(bytes, 0, 8)
        buffer.position(8)
        while (buffer.hasRemaining()) {
            val start = buffer.position()
            val length = buffer.int
            val kind = String(bytes, start + 4, 4, Charsets.US_ASCII)
            if (kind == "IHDR" || kind == "IDAT" || kind == "IEND") {
                output.write(bytes, start, length + 12)
            }
            buffer.position(start + length + 12)
        }
        return output.toByteArray()
    }
}

@Composable
fun DrawScreen(
    busy: Boolean = false, error: String? = null,
    setup: (() -> Unit)? = null, usePhoto: (() -> Unit)? = null,
    submit: (ByteArray) -> Unit,
) {
    val drawing = remember { Drawing() }
    Page(top = 0) {
        Row(Modifier.widthIn(max = 512.dp).fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            // As on the web, the extra marks only appear in wide layouts.
            if (LocalConfiguration.current.screenWidthDp > 768) {
                BoilMarks(Mark.Star, reducedMotion(), Modifier.size(32.dp))
            }
            val title = if (busy || setup == null) Modifier else Modifier.pointerInput(setup) {
                detectTapGestures(onLongPress = { setup() })
            }
            Box(title.weight(1f).padding(end = 8.dp).offset(y = 4.dp).rotate(-2f),
                contentAlignment = Alignment.Center) {
                Heading(Words.draw.label, 33.sp)
            }
            Studio(Modifier.width(77.dp).height(70.dp))
        }
        if (!busy && usePhoto != null) {
            if (error != null) Label(error, P.textBerry)
            Action(Words.app.usePhoto, P.blueFrost, usePhoto)
        }
        Board {
            val shape = RoundedCornerShape(10.dp, 14.dp, 7.dp, 12.dp)
            Canvas(
                Modifier.fillMaxSize().clip(shape).border(3.dp, P.inkChimney, shape)
                    .semantics {
                        contentDescription = Words.draw.label
                        stateDescription = Words.draw.guide
                    }
                    .onKeyEvent {
                        if (busy || it.type != KeyEventType.KeyDown) return@onKeyEvent false
                        val delta = when (it.key) {
                            Key.DirectionUp -> Offset(0f, -8f)
                            Key.DirectionDown -> Offset(0f, 8f)
                            Key.DirectionLeft -> Offset(-8f, 0f)
                            Key.DirectionRight -> Offset(8f, 0f)
                            else -> return@onKeyEvent false
                        }
                        drawing.move(delta, it.isShiftPressed)
                        true
                    }.focusable()
                    .pointerInput(busy) {
                        if (busy) return@pointerInput
                        awaitEachGesture {
                            val down = awaitFirstDown()
                            down.consume()
                            val scale = SIDE.toFloat() / size.width
                            drawing.begin(down.position * scale)
                            do {
                                val point = awaitPointerEvent().changes.find { it.id == down.id } ?: break
                                point.consume()
                                drawing.extend(point.position * scale)
                            } while (point.pressed)
                        }
                    }
            ) {
                if (drawing.strokes > 0) drawImage(drawing.image, dstSize = IntSize(size.width.toInt(), size.height.toInt()))
                else drawRect(P.cardSnow)
            }
        }
        // Keep the changing server estimate outside the live region.
        val notice = if (busy && error != null) Words.draw.busy else drawing.hint
        if (notice != null) {
            Text(notice, Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                fontFamily = Fonts.body, color = P.inkChimney)
        }
        if (busy) {
            Label(error ?: Words.loader.loading)
        } else {
            if (error != null && usePhoto == null) Label(error, P.textBerry)
            val gap = Arrangement.spacedBy(16.dp, Alignment.CenterHorizontally)
            FlowRow(Modifier.padding(top = 16.dp), horizontalArrangement = gap,
                verticalArrangement = Arrangement.spacedBy(16.dp)) {
                Action(Words.draw.clear, P.cardSnow, drawing::clear)
                if (error == null) {
                    SnowButton(Words.draw.make, P.redHolly, enabled = drawing.strokes > 0) {
                        if (drawing.strokes > 0) submit(drawing.png())
                    }
                } else if (drawing.strokes > 0) {
                    Action(Words.common.retry) { submit(drawing.png()) }
                }
            }
            Box(Modifier.padding(top = 8.dp)) { Action(Words.app.doodle, onClick = drawing::doodle) }
        }
    }
}

@Composable
private fun Board(content: @Composable () -> Unit) {
    val board = RoundedCornerShape(24.dp, 14.dp, 22.dp, 16.dp)
    Box(Modifier.widthIn(max = 512.dp).fillMaxWidth().aspectRatio(1f)) {
        Box(Modifier.matchParentSize().rotate(1.5f).paperShadow(board, 7, 7)
            .background(P.blueFrost, board).border(3.dp, P.inkChimney, board))
        Box(Modifier.matchParentSize().padding(13.dp)) { content() }
        Box(Modifier.align(Alignment.TopCenter).offset(y = (-8).dp).fillMaxWidth(.315f)
            .height(30.dp).rotate(-3f).background(P.goldTinsel).border(3.dp, P.inkChimney))
    }
}
