package app.sayuncheese.android.ui

import app.sayuncheese.android.design.Tokens

class Hold(private val haptic: () -> Unit, private val withdraw: () -> Unit) {
    private enum class Phase { Idle, Pressed, Dialog }
    private var phase = Phase.Idle

    fun start() { phase = Phase.Pressed }
    fun openDialog() { phase = Phase.Dialog }
    fun cancel() { phase = Phase.Idle }

    fun advance(elapsedMs: Long) {
        if (phase == Phase.Pressed && elapsedMs >= Tokens.Duration.holdConfirm) finish()
    }

    fun confirm() {
        if (phase == Phase.Dialog) finish()
    }

    private fun finish() {
        cancel()
        haptic()
        withdraw()
    }
}
