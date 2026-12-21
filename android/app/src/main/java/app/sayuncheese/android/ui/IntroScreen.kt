package app.sayuncheese.android.ui

import androidx.compose.runtime.Composable

@Composable
fun IntroScreen(onSkip: () -> Unit, done: () -> Unit) {
    PostmarkLoader(onReady = done, onSkip = onSkip)
}
