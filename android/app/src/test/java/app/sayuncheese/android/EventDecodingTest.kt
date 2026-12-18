package app.sayuncheese.android

import app.sayuncheese.android.api.*
import app.sayuncheese.android.ui.WallState
import app.sayuncheese.android.ui.Words
import org.junit.Assert.*
import org.junit.Test

class EventDecodingTest {
    @Test fun badPayloadsDoNotBlockLaterCardsOrTheReceipt() {
        val lines = fixture("events.ndjson").trim().lines()
        val stream = lines.map { line ->
            decodeEvent(line.replace(",\"recipient\":\"mock-recipient\"", "")
                .replace(",\"replaces\":\"c2\"", ""))
        }
        val unknown = stream.filter { it.event is Event.Unknown }
        assertEquals(listOf("card.released", "card.rebuilt"), unknown.map { it.name })
        val wall = stream.fold(WallState(), WallState::reduce)
        assertEquals(lines.size.toLong(), wall.last)
        assertEquals(Words.wall.made, wall.tiles.getValue("c1").word)
        assertEquals(Words.wall.made, wall.tiles.getValue("c2").word)
        assertEquals(Words.stamp.rebuilt, wall.tiles.getValue("c3").word)
        assertEquals("complete", wall.receiptStatus)
    }

    @Test fun onlyAnIntegerSequenceIsRequiredToAdvance() {
        for (line in listOf(
            """{"seq":4}""",
            """{"seq":4,"name":"card.made","data":[],"time":false}""",
            """{"seq":4,"time":"${events().first().time}","name":"download.cut","data":{}}""",
        )) {
            val entry = decodeEvent(line)
            assertEquals(4L, entry.seq)
            assertTrue(entry.event is Event.Unknown)
        }
        for (seq in listOf("null", "1.5", "\"1\"")) {
            assertThrows(IllegalArgumentException::class.java) { decodeEvent("""{"seq":$seq}""") }
        }
    }
}
