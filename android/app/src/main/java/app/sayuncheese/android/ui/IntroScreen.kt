package app.sayuncheese.android.ui

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.unit.dp
import app.sayuncheese.android.design.Tokens
import app.sayuncheese.android.design.Tokens.Palette as P
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
fun IntroScreen(done: () -> Unit) {
    val duration = introDuration(reducedMotion())
    val land = remember { Animatable(0f) }
    val finish by rememberUpdatedState(done)
    LaunchedEffect(duration) {
        if (duration > 0) {
            launch { land.animateTo(1f, tween(Tokens.Duration.revealOpacity, easing = Tokens.TimingCurve.easeOvershoot)) }
            delay(duration.toLong())
        }
        finish()
    }
    Box(Modifier.fillMaxSize().background(P.paperEggnog).safeDrawingPadding(), Alignment.Center) {
        Column(Modifier.graphicsLayer {
            val progress = if (duration == 0) 1f else land.value
            scaleX = 1f + (1 - progress) * .45f
            scaleY = scaleX
            rotationZ = -8f
        }.background(P.goldTinsel, CircleShape).border(4.dp, P.inkChimney, CircleShape)
            .padding(9.dp).border(2.dp, P.inkChimney, CircleShape).padding(28.dp),
            horizontalAlignment = Alignment.CenterHorizontally) {
            Label("★  ★  ★")
            Heading("Say Uncheese")
            Label("✳")
        }
        Box(Modifier.align(Alignment.BottomCenter).padding(20.dp)) {
            Action(Words.loader.skip, onClick = done)
        }
    }
}
