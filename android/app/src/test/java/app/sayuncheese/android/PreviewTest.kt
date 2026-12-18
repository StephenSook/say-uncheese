package app.sayuncheese.android

import app.sayuncheese.android.api.Event
import app.sayuncheese.android.ui.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.test.runTest
import org.junit.Assert.*
import org.junit.Test

class PreviewTest {
    @Test fun onlyReleasedVersionsHavePreviewKeys() {
        val tile = Tile(Event.Queued("c1", "helper-1", "foil", true))
        for (word in listOf(Words.wall.queued, Words.wall.fetching, Words.wall.made, Words.stamp.not_rebuilt)) {
            assertNull(tile.copy(word = word).previewKey())
        }
        val sent = tile.copy(word = Words.stamp.sent)
        val rebuilt = tile.copy(word = Words.stamp.rebuilt)
        assertNotNull(sent.previewKey())
        assertNotNull(rebuilt.previewKey())
        assertNotEquals(sent.previewKey(), rebuilt.previewKey())
        assertNotEquals(rebuilt.previewKey(), rebuilt.copy(version = "c9").previewKey())
    }

    @OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
    @Test fun failedLoadsPauseAndStopAfterTwoRetries() = runTest {
        val attempts = mutableListOf<Long>()
        val result = loadPreview<String> {
            attempts.add(testScheduler.currentTime)
            error("unavailable")
        }
        assertNull(result)
        assertEquals(3, attempts.size)
        assertTrue(attempts.zipWithNext().all { (first, next) -> next > first })
    }

    @Test fun successfulRetryStopsAndCancellationPropagates() = runTest {
        var calls = 0
        val image = loadPreview {
            if (++calls == 1) error("not ready")
            "image"
        }
        assertEquals("image", image)
        assertEquals(2, calls)
        try {
            loadPreview<String> { throw CancellationException() }
            fail("Expected cancellation")
        } catch (_: CancellationException) {
            // Leaving the wall cancels the request.
        }
    }
}
