package app.sayuncheese.android.ui

import androidx.compose.runtime.Composable

@Composable
fun IntroScreen(done: () -> Unit) {
    PostmarkLoader(onReady = done, onSkip = done)
}
