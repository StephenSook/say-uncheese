package app.sayuncheese.android

import app.sayuncheese.android.api.*
import app.sayuncheese.android.ui.WallState
import app.sayuncheese.android.ui.Words
import kotlinx.serialization.json.Json
import org.junit.Assert.*
import org.junit.Test

class RetryWallTest {
    @Test fun newestResultUsesTheOriginalSlotAndDoesNotRepeatTheSweep() {
        fun WallState.send(event: Event) = reduce(Entry(last + 1, "", "", event))
        val first = WallState().send(Event.Queued("c1", "helper-1", "foil", true))
            .send(Event.Committed(2)).send(Event.Rebuilt("c3", "c1"))
        val failed = first.send(Event.NotRebuilt("c4", "c1", "render_failed")).tiles.getValue("c1")
        assertEquals(Words.stamp.not_rebuilt, failed.word)
        assertEquals("c1", failed.version)
        assertEquals("render failed", failed.reason)
        val next = Event.Rebuilt("c5", "c1")
        val rebuilt = first.send(next)
        assertEquals("c5", rebuilt.tiles.getValue("c1").version)
        assertEquals(rebuilt.tiles, rebuilt.send(next).tiles)
    }

    @Test fun aDoneReceiptRetiresRetryBeforeTheStreamCatchesUp() {
        val wall = WallState(committed = true)
        assertFalse(wall.withReceipt(Receipt("taking_back")).complete)
        assertTrue(wall.withReceipt(Receipt("done", takeback = "complete")).complete)
        assertTrue(wall.withReceipt(Receipt("done")).complete)
    }

    @Test fun receiptRecoversTheReplacementIdAfterASkippedEvent() {
        val before = events().takeWhile { it.event !is Event.Rebuilt }.fold(WallState(), WallState::reduce)
        val receipt = Json.decodeFromString<Receipt>(fixture("receipt-done.json"))
        val tile = before.withReceipt(receipt).tiles.getValue("c2")
        assertEquals(Words.stamp.rebuilt, tile.word)
        assertEquals("c9", tile.version)
    }

    @Test fun retryReplacesFailureWithTheReleasedVersion() {
        val failed = listOf(
            Event.Queued("c2", "helper-1", "foil", true),
            Event.Committed(2),
            Event.NotRebuilt("c9", "c2", "pending"),
            Event.ReceiptReady("incomplete"),
        ).fold(WallState()) { wall, event -> wall.reduce(Entry(wall.last + 1, "", "", event)) }
        assertEquals(Words.stamp.not_rebuilt, failed.tiles.getValue("c2").word)
        for (id in listOf("c2", "c9")) {
            val receipt = Receipt("done", takeback = "complete", cards = listOf(Card(id, "rebuilt")))
            val updated = failed.withReceipt(receipt)
            val tile = updated.tiles.values.single()
            assertEquals(Words.stamp.rebuilt, tile.word)
            assertEquals("c9", tile.version)
            assertNull(tile.reason)
            assertEquals(receipt.takeback, updated.receiptStatus)
            assertEquals(updated, updated.withReceipt(receipt))
        }
    }
}
