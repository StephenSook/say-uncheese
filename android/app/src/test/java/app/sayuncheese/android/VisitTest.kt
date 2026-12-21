package app.sayuncheese.android

import app.sayuncheese.android.api.*
import app.sayuncheese.android.ui.*
import org.junit.Assert.*
import org.junit.Test

class VisitTest {
    private var wall = WallState()
    private val time = events().first().time

    private fun send(name: String, data: String) {
        val line = """{"seq":${wall.last + 1},"name":"$name","time":"$time","data":{$data}}"""
        wall = wall.reduce(decodeEvent(line))
    }

    private fun fact(name: String, helper: Int) = send(name, """"helper":"helper-$helper"""")
    private fun marks(id: String) = wall.marks(wall.tiles.getValue(id))

    @Test fun onlyTheSentOriginalKeepsItsPhotoMarkAfterCommit() {
        wall = events().takeWhile { it.event !is Event.Committed }.fold(WallState(), WallState::reduce)
        assertEquals(listOf("Has your photo"), marks("c2"))
        send("takeback.committed", """"revision":2""")
        assertTrue(marks("c2").isEmpty())
        assertEquals(listOf("Has your photo", "Already sent (demo)"), marks("c1"))
    }

    @Test fun sentCardsKeepWarningsButNeverRoutineChecks() {
        wall = events().takeWhile { it.event !is Event.Helper }.fold(WallState(), WallState::reduce)
        fact("download.not_cut", 1)
        fact("fetch.not_denied", 1)
        fact("regrant.allowed", 1)
        assertEquals(listOf("Has your photo", "Not stopped", "Not blocked", "Let back in",
            "Already sent (demo)"), marks("c1"))
        fact("fetch.could_not_check", 1)
        fact("regrant.refused", 1)
        assertEquals(listOf("Has your photo", "Not stopped", "Not checked", "Already sent (demo)"), marks("c1"))
    }

    @Test fun unmadeCardsKeepDoubtfulChecksThroughBothRebuildOutcomes() {
        wall = events().take(9).fold(WallState(), WallState::reduce)
        send("takeback.committed", """"revision":2""")
        fact("download.none_open", 1)
        fact("fetch.not_denied", 1)
        fact("regrant.could_not_check", 1)
        val warnings = listOf("Not blocked", "Not checked")
        assertEquals(warnings + "Not made", marks("c2"))
        send("card.not_rebuilt", """"card":"c9","replaces":"c2","reason":"failed"""")
        assertEquals(warnings + "Not rebuilt yet", marks("c2"))
        send("card.rebuilt", """"card":"c10","replaces":"c2"""")
        assertEquals(warnings + "Rebuilt", marks("c2"))
    }

    @Test fun newestRoutineCheckYieldsToTheFinalResult() {
        wall = events().takeWhile { it.event !is Event.Helper }.fold(WallState(), WallState::reduce)
        fact("download.none_open", 1)
        assertTrue(marks("c2").isEmpty())
        fact("fetch.denied", 1)
        assertEquals(listOf("Blocked"), marks("c2"))
        fact("regrant.refused", 1)
        assertEquals(listOf("Refused"), marks("c2"))
        fact("fetch.denied", 1)
        assertEquals(listOf("Blocked"), marks("c2"))
        send("card.not_rebuilt", """"card":"c9","replaces":"c2","reason":"failed"""")
        fact("regrant.refused", 1)
        assertEquals(listOf("Not rebuilt yet"), marks("c2"))
        send("card.rebuilt", """"card":"c10","replaces":"c2"""")
        assertEquals(listOf("Rebuilt"), marks("c2"))
        assertEquals(mapOf("Nothing open" to 1), wall.checks()["Open download"])
    }

    @Test fun aNewPolicyDropsOnlyThatHelpersFactsAndPendingSpeech() {
        wall = events().take(9).fold(WallState(), WallState::reduce)
        send("card.made", """"card":"c1","helper":"helper-1"""")
        send("card.made", """"card":"c3","helper":"helper-2"""")
        send("takeback.committed", """"revision":2""")
        for (h in 1..2) {
            fact("policy.loaded", h)
            fact("download.none_open", h)
            fact("fetch.denied", h)
            fact("regrant.refused", h)
        }
        val reader = VerdictAnnouncements()
        val kept = marks("c3")
        assertEquals(listOf("Refused"), kept)
        assertTrue(reader.prepare(wall).contains("c1" to "Refused"))
        fact("policy.loaded", 1)
        assertTrue(marks("c1").isEmpty())
        assertEquals(kept, marks("c3"))
        assertFalse(reader.prepare(wall).any { it.first == "c1" })
        fact("download.not_cut", 1)
        assertEquals(listOf("Not stopped"), marks("c1"))
    }

    @Test fun lastFailureOwnsTheDownloadUntilAnotherCardIsMade() {
        wall = events().take(9).fold(WallState(), WallState::reduce)
        send("card.failed", """"card":"c1","helper":"helper-1"""")
        val failed = wall
        for ((name, word) in listOf("cut" to "Stopped by OpenShell", "not_cut" to "Not stopped")) {
            wall = failed
            send("takeback.committed", """"revision":2""")
            fact("download.$name", 1)
            send("card.rebuilt", """"card":"c9","replaces":"c1"""")
            send("card.rebuilt", """"card":"c10","replaces":"c2"""")
            assertTrue(word in marks("c1"))
            assertFalse(word in marks("c2"))
            assertEquals(listOf("c1" to word), VerdictAnnouncements().prepare(wall).filter { it.second == word })
        }
        wall = failed
        send("card.made", """"card":"c2","helper":"helper-1"""")
        send("takeback.committed", """"revision":2""")
        fact("download.cut", 1)
        assertTrue(Words.stamp.cut in marks("c1"))
        assertFalse(Words.stamp.cut in marks("c2"))
    }

    @Test fun withoutAFailureOnlyUnmadePicturesCanHaveBeenStopped() {
        wall = events().take(9).fold(WallState(), WallState::reduce)
        send("card.made", """"card":"c1","helper":"helper-1"""")
        send("takeback.committed", """"revision":2""")
        fact("download.cut", 1)
        assertFalse(Words.stamp.cut in marks("c1"))
        assertTrue(Words.stamp.cut in marks("c2"))
        send("card.rebuilt", """"card":"c9","replaces":"c1"""")
        assertFalse(Words.stamp.cut in marks("c1"))
        fact("download.not_cut", 1)
        assertTrue(Words.stamp.not_cut in marks("c1"))
    }

    // The scripted web visit approves all three drafts in order.
    @Test fun scriptedVisit() {
        send("workshop.ready", """"helpers":["helper-1","helper-2","helper-3"]""")
        val templates = listOf("globe", "foil", "foil", "post", "post", "globe", "envelope", "tag")
        val helpers = listOf(1, 1, 2, 2, 3, 3, 1, 2)
        for (i in 1..8) {
            send("card.queued", """"card":"c$i","helper":"helper-${helpers[i-1]}",
                "template":"${templates[i-1]}-v1","picture":${i <= 6}""")
        }
        for (h in 1..3) send("access.requested", """"request":"request-$h","helper":"helper-$h",
            "method":"GET","host":"picture.invalid","path":"/p/drawing","binary":"/bin/fetch"""")
        for (h in 1..3) {
            send("grant.loaded", """"request":"request-$h","helper":"helper-$h"""")
            for (i in (2*h-1)..(2*h)) {
                if (i == 4) break
                for (name in listOf("card.fetching", "card.made"))
                    send(name, """"card":"c$i","helper":"helper-$h"""")
                if (i == 1) send("card.released", """"card":"c1","recipient":"mock-recipient"""")
            }
        }
        send("card.failed", """"card":"c4","helper":"helper-2"""")
        send("takeback.committed", """"revision":2""")
        for (h in 1..3) fact("policy.loaded", h)
        for (h in 1..3) {
            fact(if (h == 2) "download.cut" else "download.none_open", h)
            fact("fetch.denied", h)
            fact("regrant.refused", h)
        }
        for (i in 2..5) send("card.rebuilt", """"card":"c${i+7}","replaces":"c$i"""")
        send("card.not_rebuilt", """"card":"c13","replaces":"c6","reason":"failed"""")
        send("receipt.ready", """"status":"complete"""")

        assertEquals("complete", wall.receiptStatus)
        assertTrue(wall.requests.isEmpty())
        assertEquals(listOf("c1", "c9", "c10", "c11", "c12", "c6", "c7", "c8"),
            wall.tiles.values.map { it.version })
        assertEquals(listOf("Has your photo", "Already sent (demo)"), marks("c1"))
        for (id in listOf("c2", "c3", "c5")) assertEquals(listOf("Rebuilt"), marks(id))
        assertEquals(listOf("Stopped by OpenShell", "Rebuilt"), marks("c4"))
        assertEquals(listOf("Not rebuilt yet"), marks("c6"))
        assertEquals(mapOf(
            "Open download" to mapOf("Stopped by OpenShell" to 1, "Nothing open" to 2),
            "New request" to mapOf("Blocked" to 3),
            "Access again" to mapOf("Refused" to 3),
        ), wall.checks())
        assertTrue(marks("c7").isEmpty() && marks("c8").isEmpty())

        val receipt = json.decodeFromString<Receipt>("""{
            "state":"done","takeback":"complete","N":5,"K":4,"F":1,"failed":1,
            "pending":0,"unverified":0,"D":0,"S":1,"U":2,"U_changed":0,"U_unknown":0,
            "rows":[{"old_version_id":2,"replacement_version_id":9},
                    {"old_version_id":3,"replacement_version_id":10},
                    {"old_version_id":4,"replacement_version_id":11},
                    {"old_version_id":5,"replacement_version_id":12},
                    {"old_version_id":6,"replacement_version_id":13}],
            "cards":[{"card":"c1","state":"already_sent"},{"card":"c2","state":"rebuilt"},
                     {"card":"c3","state":"rebuilt"},{"card":"c4","state":"failed"},
                     {"card":"c5","state":"rebuilt"},{"card":"c6","state":"not_rebuilt"},
                     {"card":"c7","template":"envelope-v1","state":"unchanged"},
                     {"card":"c8","template":"tag-v1","state":"unchanged"},
                     {"card":"c9","state":"rebuilt"},{"card":"c10","state":"rebuilt"},
                     {"card":"c11","state":"rebuilt"},{"card":"c12","state":"rebuilt"},
                     {"card":"c13","state":"not_rebuilt","reason":"failed"}]
        }""")
        assertEquals(wall, wall.withReceipt(receipt))
        assertEquals("Taken back", Summary(receipt).headline)
        assertEquals(listOf("Sent (demo)", "Rebuilt", "Rebuilt", "Rebuilt", "Rebuilt",
            "Not rebuilt yet", "Unchanged", "Unchanged"), receipt.wallCards().map { cardVerdict(it.state) })
    }
}
