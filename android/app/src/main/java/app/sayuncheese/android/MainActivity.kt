package app.sayuncheese.android

import android.os.Bundle
import androidx.activity.compose.BackHandler
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.viewModels
import androidx.compose.runtime.*
import androidx.compose.foundation.layout.*
import androidx.compose.ui.Modifier
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.LifecycleStartEffect
import app.sayuncheese.android.design.Tokens
import app.sayuncheese.android.ui.*

class MainActivity : ComponentActivity() {
    private val workshop by viewModels<WorkshopModel>()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            CompositionLocalProvider(LocalReducedMotion provides reducedMotion()) { Shell(workshop) }
        }
    }
}

internal val Paper = Tokens.Palette.paperEggnog
internal val Ink = Tokens.Palette.inkChimney

@Composable
fun Shell(model: WorkshopModel = remember { WorkshopModel() }) {
    var intro by rememberSaveable { mutableStateOf(true) }
    var dive by remember { mutableStateOf(false) }
    val wall = model.wall
    val receipt = model.receipt
    val workshop = model.checkInTarget
    if (workshop != null && receipt == null) {
        LifecycleResumeEffect(model, workshop) {
            val checks = model.checkInWhileVisible(workshop)
            onPauseOrDispose { checks.cancel() }
        }
    }
    if (wall == null) {
        LifecycleStartEffect(model) {
            onStopOrDispose { model.cancelOpening() }
        }
    }
    when {
        model.error == Words.common.expired -> Page {
            Heading(Words.common.expired)
            Action(Words.common.restart) {
                intro = true
                dive = false
                model.restart()
            }
        }
        wall == null && workshop != null && !model.busy -> Page {
            Heading(Words.wall.cards)
            val error = model.error
            if (error == null) Label(Words.loader.loading)
            else {
                Label(error, Tokens.Palette.textBerry)
                Action(Words.common.retry, onClick = model::retryStart)
            }
        }
        intro && wall == null -> IntroScreen(onSkip = { intro = false }) {
            dive = true
            intro = false
        }
        wall == null && dive -> WindowDive(cover = {
            WorkshopWindow(Modifier.fillMaxSize())
        }) { DrawScreen(model.busy, model.error, model::start) }
        wall == null -> DrawScreen(model.busy, model.error, model::start)
        receipt != null -> {
            BackHandler { if (!model.busy) model.closeReceipt() }
            ReceiptScreen(receipt, model.busy, model.error, model::retry, model::closeReceipt, wall)
        }
        else -> WallScreen(wall, model.busy, model.error, model::decide, model::card, model::retryWall,
            streamBroken = model.streamBroken, prepareAnnouncements = model.verdicts::prepare,
            onPublished = model.verdicts::published, drawing = model.drawing) {
            if (!model.busy) {
                when {
                    model.streamBroken -> Action(Words.common.retry, onClick = model::recoverStream)
                    model.stuck -> Action(Words.common.retry, onClick = model::retryWall)
                    model.canReadReceipt -> Action(Words.receipt.open, Tokens.Palette.blueFrost, model::showReceipt)
                    wall.committed -> Label(Words.loader.loading)
                    else -> HoldButton(model::withdraw)
                }
            }
        }
    }
}
