package app.sayuncheese.android

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.viewModels
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import app.sayuncheese.android.design.Tokens
import app.sayuncheese.android.ui.*

class MainActivity : ComponentActivity() {
    private val workshop by viewModels<WorkshopModel>()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { Shell(workshop) }
    }
}

internal val Paper = Tokens.Palette.paperEggnog
internal val Ink = Tokens.Palette.inkChimney

@Composable
fun Shell(model: WorkshopModel = remember { WorkshopModel() }) {
    var intro by rememberSaveable { mutableStateOf(true) }
    val wall = model.wall
    when {
        intro -> IntroScreen { intro = false }
        wall == null -> DrawScreen(model.busy, model.error, model::start)
        else -> WallScreen(wall, model.busy, model.error, model::decide, model::card)
    }
}
