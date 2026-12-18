package app.sayuncheese.android.ui

import androidx.compose.ui.text.ExperimentalTextApi
import androidx.compose.ui.text.font.*
import app.sayuncheese.android.R

object Fonts {
    val display = FontFamily(Font(R.font.protest_riot_regular))

    @OptIn(ExperimentalTextApi::class)
    val body = FontFamily(*listOf(FontWeight.Normal, FontWeight.Bold).map {
        Font(
            R.font.shantell_sans_variable, weight = it,
            variationSettings = FontVariation.Settings(FontVariation.weight(it.weight))
        )
    }.toTypedArray())
}
