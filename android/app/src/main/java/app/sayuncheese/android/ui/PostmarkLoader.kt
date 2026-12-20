package app.sayuncheese.android.ui

import androidx.compose.animation.core.*
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import app.sayuncheese.android.design.Studio
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.*
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.unit.*
import app.sayuncheese.android.R
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.design.Tokens.TimingCurve as Curve
import app.sayuncheese.android.design.WebTiming
import kotlinx.coroutines.*

internal fun postmarkPercent(usable: Int, total: Int) = if (usable == total) 100 else usable * 100 / total
internal fun postmarkDuration(still: Boolean) = if (still) 0 else D.counterRoll

@Composable
internal fun PostmarkLoader(onReady: () -> Unit, onSkip: () -> Unit) {
    val resources = LocalContext.current.resources
    val items = remember { listOf(R.font.protest_riot_regular, R.font.shantell_sans_variable) }
    val decoded = remember { mutableStateListOf<Int>() }
    var attempt by remember { mutableIntStateOf(0) }
    var stalled by remember { mutableStateOf(false) }
    var ended by remember { mutableStateOf(false) }
    val ready by rememberUpdatedState(onReady)
    val percent = postmarkPercent(decoded.size, items.size)
    LaunchedEffect(attempt, ended) {
        if (ended) return@LaunchedEffect
        val timeout = launch {
            delay(WebTiming.loaderStall.toLong())
            stalled = true
        }
        items.filterNot { it in decoded }.map { item ->
            launch {
                try {
                    withContext(Dispatchers.IO) { checkNotNull(resources.getFont(item)) }
                    decoded.add(item)
                } catch (cancel: CancellationException) {
                    throw cancel
                } catch (_: Exception) {
                    stalled = true
                }
            }
        }.joinAll()
        if (decoded.size == items.size && !ended) {
            timeout.cancel()
            ended = true
            ready()
        }
    }
    PostmarkPanel(percent, stalled, {
        stalled = false
        attempt++
    }) {
        if (!ended) {
            ended = true
            onSkip()
        }
    }
}

@Composable
internal fun PostmarkPanel(percent: Int, stalled: Boolean, retry: () -> Unit, skip: () -> Unit) {
    val still = reducedMotion()
    val target = .62f + .38f * percent / 100
    val opacity by animateFloatAsState(target, tween(postmarkDuration(still), easing = Curve.easeSnap))
    BoxWithConstraints(Modifier.fillMaxSize().background(P.blueFrost).safeDrawingPadding()) {
        WorkshopWindow(Modifier.align(Alignment.Center).size(minOf(maxWidth * .65f, maxHeight * .54f, 416.dp)))
        val font = (minOf(maxWidth, maxHeight) * .13f).coerceIn(48.dp, 128.dp)
        Box(Modifier.align(Alignment.TopEnd).padding(top = maxOf(72.dp, maxHeight * .07f), end = maxWidth * .06f)
            .size(font * 1.9f + 16.dp).graphicsLayer {
                rotationZ = 9f
                alpha = if (still) target else opacity
            }.drawBehind {
                drawCircle(P.pinkCandy)
                val line = Stroke(3.dp.toPx())
                for (inset in listOf(1.5.dp, 6.5.dp)) {
                    drawCircle(P.inkChimney, size.minDimension / 2 - inset.toPx(), style = line)
                }
                for (y in listOf(.14f, .77f)) {
                    drawOval(P.inkChimney, Offset(size.width * .27f, size.height * y),
                        Size(size.width * .46f, size.height * .09f), style = line)
                }
            }.clearAndSetSemantics {
                contentDescription = Words.loader.loading
                progressBarRangeInfo = ProgressBarRangeInfo(percent.toFloat(), 0f..100f)
            }, Alignment.Center) {
            Text(percent.toString(), color = P.inkChimney, fontSize = font.value.sp, fontFamily = Fonts.display)
        }
        Box(Modifier.fillMaxWidth().background(P.paperEggnog)) { PillBar(rememberScrollState(), asHeading = true) }
        FlowRow(Modifier.align(Alignment.BottomStart).fillMaxWidth().padding(20.dp),
            horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }.padding(vertical = 12.dp)) {
                Label(when {
                    percent == 100 -> Words.loader.ready
                    stalled -> Words.loader.guide
                    else -> Words.loader.loading
                })
            }
            if (stalled) Action(Words.common.retry, onClick = retry)
            Action(Words.loader.skip, onClick = skip)
        }
    }
}

@Composable
internal fun WorkshopWindow(modifier: Modifier) {
    val arch = RoundedCornerShape(50, 50, 9, 9)
    Studio(modifier.paperShadow(arch, 7, 8).background(P.paperEggnog, arch)
        .border(3.dp, P.inkChimney, arch), window = true)
}
