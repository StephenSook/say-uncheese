package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.CardArt
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test
import app.sayuncheese.android.api.Entry
import app.sayuncheese.android.api.Event

class WallScreenTest {
    @Test fun tileUsesItsHelpersDrawing() {
        for ((id, art) in listOf("helper-1" to "helper", "helper-2" to "penguin",
            "helper-3" to "reindeer", "unknown" to "helper")) {
            val tile = Tile(Event.Queued("c1", id, "foil-v1", true))
            assertEquals(CardArt.art.getValue(art), tile.helperDrawing())
        }
    }

    @Test fun photoHistoryFailureAndRelease() {
        val wall = events().take(29).fold(WallState(), WallState::reduce)
        val photo = wall.tiles.getValue("c2")
        assertEquals(StickerState.Placed, photo.sticker(false))
        val failed = wall.reduce(Entry(30, "", "", Event.NotRebuilt("c9", "c2", "not_ready")))
        val tile = failed.tiles.getValue("c2")
        assertEquals("not ready", tile.reason)
        assertEquals("c2", tile.version)
        assertEquals(Words.stamp.not_rebuilt, failed.marks(tile).last())
        val rebuilt = failed.reduce(Entry(31, "", "", Event.Rebuilt("c9", "c2")))
        val replacement = rebuilt.tiles.getValue("c2")
        assertNull(replacement.reason)
        assertEquals(StickerState.Peeled, replacement.sticker(false))
        assertEquals(StickerState.None, replacement.sticker(true))
        val released = rebuilt.reduce(Entry(32, "", "", Event.Released("c2", "test")))
        assertEquals(StickerState.Kept, released.tiles.getValue("c2").sticker(false))
        // Every picture in this older fixture was made before the withdrawal.
        assertEquals(0, events().fold(WallState(), WallState::reduce).announcements.count {
            it.second == Words.stamp.cut
        })
    }
}
