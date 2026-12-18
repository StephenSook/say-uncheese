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
        assertEquals(listOf("c1 ${Words.stamp.cut}", "c2 ${Words.stamp.cut}",
            "c2 ${Words.stamp.not_rebuilt}"), reader.take(wall))
        assertTrue(reader.take(wall.copy()).isEmpty())
        val retry = wall.reduce(Entry(wall.last + 1, "", "", Event.Rebuilt("c9", "c2")))
        assertEquals(listOf("c2 ${Words.stamp.rebuilt}"), reader.take(retry))
        assertTrue(reader.take(retry).isEmpty())
    }
}
