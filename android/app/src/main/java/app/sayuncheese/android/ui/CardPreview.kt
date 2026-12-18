package app.sayuncheese.android.ui

import app.sayuncheese.android.api.validReplacement
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay

internal data class PreviewKey(val id: String, val verdict: String)

internal fun Tile.previewKey() = when (word) {
    Words.stamp.sent -> PreviewKey(version, word)
    Words.stamp.rebuilt -> if (validReplacement(draft.card, version)) PreviewKey(version, word) else null
    else -> null
}

private const val retryPauseMs = 250L

internal suspend fun <T : Any> loadPreview(load: suspend () -> T): T? {
    repeat(3) { attempt ->
        if (attempt > 0) delay(retryPauseMs)
        try {
            return load()
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            // The release can reach the wall before its image is available.
        }
    }
    return null
}
