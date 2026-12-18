package app.sayuncheese.android

import app.sayuncheese.android.api.Entry
import app.sayuncheese.android.api.Event
import app.sayuncheese.android.ui.VerdictAnnouncements
import app.sayuncheese.android.ui.WallState
import app.sayuncheese.android.ui.Words
import org.junit.Assert.*
import org.junit.Test

class AnnouncementTest {
    @Test fun returningToTheWallOnlyReadsNewOutcomes() {
        val reader = VerdictAnnouncements()
        val wall = listOf(
            Event.Queued("c1", "helper-1", "foil", true),
            Event.Queued("c2", "helper-1", "foil", true),
            Event.Committed(2),
            Event.Helper("helper-1", "download.cut"),
            Event.NotRebuilt("c9", "c2", "pending"),
        ).fold(WallState()) { state, event -> state.reduce(Entry(state.last + 1, "", "", event)) }
        val first = reader.prepare(wall)
        assertEquals(listOf("c1" to Words.stamp.cut, "c2" to Words.stamp.cut,
            "c2" to Words.stamp.not_rebuilt), first)
        assertEquals(first, reader.prepare(wall.copy()))
        val retry = wall.reduce(Entry(wall.last + 1, "", "", Event.Rebuilt("c9", "c2")))
        val rebuilt = listOf("c2" to Words.stamp.rebuilt)
        assertEquals(first + rebuilt, reader.prepare(retry))
        reader.published(first)
        assertEquals(rebuilt, reader.prepare(retry))
        reader.published(rebuilt)
        assertTrue(reader.prepare(retry).isEmpty())
    }
}
