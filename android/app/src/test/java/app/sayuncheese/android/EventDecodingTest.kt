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

    @Test fun unreadableEnvelopeCannotSupplyACursor() {
        for (seq in listOf("0", "-1", "null", "1.5", "1e2", "\"1\"", "false")) {
            val line = """{"seq":$seq,"name":"card.made","time":"bad"}"""
            assertThrows(line, IllegalArgumentException::class.java) { decodeEvent(line) }
        }
    }

    @Test fun nameAndTimeMustBeStrings() {
        for (line in listOf(
            """{"seq":1,"name":"card.made"}""",
            """{"seq":1,"time":"bad"}""",
            """{"seq":1,"time":false,"name":"card.made"}""",
            """{"seq":1,"time":"bad","name":7}""",
            """{"seq":1,"time":null,"name":"card.made"}""",
            """{"seq":1,"time":"bad","name":null}""",
            """{"seq":1""",
        )) assertThrows(line, IllegalArgumentException::class.java) { decodeEvent(line) }
    }

    @Test fun readableEnvelopeAdvancesPastBadTimeOrPayload() {
        val time = events().first().time
        val lines = listOf(
            """{"seq":1,"time":"bad","name":"download.cut","data":{"helper":"helper-1"}}""",
            """{"seq":2,"time":"$time","name":"download.cut","data":{}}""",
            """{"seq":3,"time":"$time","name":"card.made","data":[]}""",
            """{"seq":4,"time":"$time","name":"card.made"}""",
        )
        val entries = lines.map(::decodeEvent)
        assertTrue(entries.all { it.event is Event.Unknown })
        assertEquals(4L, entries.fold(WallState(), WallState::reduce).last)
    }
}
