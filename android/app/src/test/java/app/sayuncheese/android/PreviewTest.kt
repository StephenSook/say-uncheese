package app.sayuncheese.android

import app.sayuncheese.android.api.*
import kotlinx.serialization.json.*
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
        assertNull(tile.copy(word = Words.stamp.rebuilt).previewKey())
        val rebuilt = tile.copy(word = Words.stamp.rebuilt, version = "c8")
        assertNotNull(sent.previewKey())
        assertNotNull(rebuilt.previewKey())
        assertNotEquals(sent.previewKey(), rebuilt.previewKey())
        assertNotEquals(rebuilt.previewKey(), rebuilt.copy(version = "c9").previewKey())
    }

    @Test fun onlyPlainItemsCanLoadWithoutAReleaseOrRebuild() {
        val wall = events().takeWhile { it.event !is Event.Committed }.fold(WallState(), WallState::reduce)
        assertEquals(listOf("c1", "c7", "c8"), wall.tiles.values.mapNotNull { it.previewKey()?.id })
        assertNull(Tile(Event.Queued("c2", "helper-1", "envelope-v1", true)).previewKey())
        assertNull(Tile(Event.Queued("c3", "helper-1", "unknown", false)).previewKey())
    }

    private val done = json.decodeFromString<Receipt>(fixture("receipt-done.json"))
    private val before = events().takeWhile { it.event !is Event.Rebuilt }.fold(WallState(), WallState::reduce)
    private fun row(old: String, new: String) = Json.parseToJsonElement(
        """{"old_version_id":$old,"replacement_version_id":$new}"""
    ).jsonObject

    @Test fun skippedRebuildNeedsAReplacementBeforePreview() {
        val skipped = before.reduce(Entry(before.last + 1, "", "", Event.Unknown("card.rebuilt")))
        val partial = skipped.withReceipt(done.copy(rows = emptyList()))
        val tile = partial.tiles.getValue("c2")
        assertNull(tile.previewKey())
        assertEquals(Words.wall.made, tile.word)
        assertEquals("c9", partial.withReceipt(done).tiles.getValue("c2").previewKey()?.id)
    }

    @Test fun newestRowMovesOnlyTheUnsentPreview() {
        val wall = before.withReceipt(done)
        val next = done.copy(rows = listOf(row("1", "15"), row("2", "14")),
            cards = listOf(Card("c14", "rebuilt"), Card("c15", "rebuilt")))
        val updated = wall.withReceipt(next)
        assertEquals("c9", wall.tiles.getValue("c2").version)
        assertEquals("c14", updated.tiles.getValue("c2").previewKey()?.id)
        assertEquals(wall.tiles.getValue("c1"), updated.tiles.getValue("c1"))
        assertEquals(updated, updated.withReceipt(next))
    }

    @Test fun ambiguousOrInvalidRowsCannotReleaseAnOriginal() {
        val good = row("2", "14")
        for (rows in listOf(
            listOf(good, good), listOf(good, row("2", "15")), listOf(good, row("3", "14")),
            listOf(row("2", "3")), listOf(row("2", "0")), listOf(row("2", "2")),
            listOf(row("2", "14.5")), listOf(row("2", "\"14\"")), listOf(row("\"2\"", "14")),
        )) {
            assertNull(rows.toString(), before.withReceipt(done.copy(rows = rows)).tiles.getValue("c2").previewKey())
        }
        val duplicate = done.copy(cards = done.cards + Card("c9", "rebuilt"))
        assertNull(before.withReceipt(duplicate).tiles.getValue("c2").previewKey())
        val claimed = before.withReceipt(done.copy(rows = listOf(row("3", "14"))))
        assertNull(claimed.withReceipt(done.copy(rows = listOf(good))).tiles.getValue("c2").previewKey())
    }

    @Test fun malformedRebuildIdsCannotBePreviewed() {
        for (id in listOf("c0", "c01", "c-9", "9", "bad", "c9999999999999999999999")) {
            val wall = before.reduce(Entry(before.last + 1, "", "", Event.Rebuilt(id, "c2")))
            assertNull(id, wall.tiles.getValue("c2").previewKey())
        }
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
        assertEquals(listOf(0L, 2000L, 4000L), attempts)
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
