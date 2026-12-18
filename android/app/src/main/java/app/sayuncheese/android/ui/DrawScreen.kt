package app.sayuncheese.android.ui

import android.graphics.Bitmap
import android.graphics.Paint
import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import app.sayuncheese.android.design.Tokens.Palette as P
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer

private const val SIDE = 512

private class Drawing {
    private val bitmap = Bitmap.createBitmap(SIDE, SIDE, Bitmap.Config.ARGB_8888)
    val image = bitmap.asImageBitmap()
    private val canvas = android.graphics.Canvas(bitmap)
    private val ink = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = P.inkChimney.toArgb()
        style = Paint.Style.STROKE
        strokeWidth = 12f
        strokeCap = Paint.Cap.ROUND
    }
    var strokes by mutableIntStateOf(0)
        private set

    init { clear() }

    fun clear() {
        canvas.drawColor(P.cardSnow.toArgb())
        strokes = 0
    }

    fun line(from: Offset, to: Offset) {
        if (from == to) canvas.drawPoint(to.x, to.y, ink)
        else canvas.drawLine(from.x, from.y, to.x, to.y, ink)
        strokes++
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
fun DrawScreen(busy: Boolean = false, error: String? = null, submit: (ByteArray) -> Unit) {
    val drawing = remember { Drawing() }
    Page {
        Label("Say Uncheese")
        Heading(Words.draw.label)
        Canvas(
            Modifier.fillMaxWidth().aspectRatio(1f).border(3.dp, P.inkChimney)
                .semantics { contentDescription = Words.draw.label }
                .pointerInput(busy) {
                    if (busy) return@pointerInput
                    awaitEachGesture {
                        val down = awaitFirstDown()
                        down.consume()
                        val scale = SIDE.toFloat() / size.width
                        var last = down.position * scale
                        drawing.line(last, last)
                        do {
                            val point = awaitPointerEvent().changes.find { it.id == down.id } ?: break
                            point.consume()
                            val next = point.position * scale
                            drawing.line(last, next)
                            last = next
                        } while (point.pressed)
                    }
                }
        ) {
            if (drawing.strokes > 0) drawImage(drawing.image, dstSize = IntSize(size.width.toInt(), size.height.toInt()))
            else drawRect(P.cardSnow)
        }
        if (busy) Label(Words.loader.loading)
        else {
            if (error != null) Label(error, P.textBerry)
            if (drawing.strokes > 0) {
                Action(if (error == null) "Make cards" else Words.common.retry, P.goldTinsel) {
                    submit(drawing.png())
                }
            }
            Action("Use a doodle", P.blueFrost, drawing::doodle)
            Action(Words.draw.clear, onClick = drawing::clear)
        }
    }
}
