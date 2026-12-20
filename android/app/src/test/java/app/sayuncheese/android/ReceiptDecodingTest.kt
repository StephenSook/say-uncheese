package app.sayuncheese.android

import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.ui.Words
import app.sayuncheese.android.ui.cardVerdict
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Test

class ReceiptDecodingTest {
    @Test fun missingReplacementUsesTheRowButAnExplicitCardWins() {
        val receipt = Json.decodeFromString<Receipt>("""{
            "state":"done",
            "rows":[{"old_version_id":1,"replacement_version_id":6,"status":"passed"},
                    {"old_version_id":2,"replacement_version_id":7,"status":"failed"},
                    {"old_version_id":3,"replacement_version_id":8,"status":"pending"},
                    {"old_version_id":4,"replacement_version_id":9,"status":"unverified"},
                    {"old_version_id":5,"replacement_version_id":10,"status":"passed"}],
            "cards":[{"card":"c1","state":"failed"},{"card":"c2","state":"failed"},
                     {"card":"c3","state":"failed"},{"card":"c4","state":"failed"},
                     {"card":"c5","state":"failed"},{"card":"c10","state":"not_rebuilt"}]
        }""")
        assertEquals(listOf("Rebuilt", "Not rebuilt yet", "Pending", "Unverified", "Not rebuilt yet"),
            receipt.wallCards().map { cardVerdict(it.state) })
    }

    @Test fun stoppedCardsUseTheirOwnReplacementAndPlainItemsUseTheirComparison() {
        val receipt = Json.decodeFromString<Receipt>("""{
            "state":"done",
            "rows":[{"old_version_id":2,"replacement_version_id":10},
                    {"old_version_id":1,"replacement_version_id":9}],
            "cards":[{"card":"c1","state":"failed"},{"card":"c2","state":"failed"},
                     {"card":"c3","state":"failed"},
                     {"card":"c7","template":"envelope-v1","state":"unchanged"},
                     {"card":"c8","template":"tag-v1","state":"changed"},
                     {"card":"c9","state":"rebuilt"},{"card":"c10","state":"not_rebuilt"}]
        }""")
        assertEquals(listOf("Rebuilt", "Not rebuilt yet", "Not made", "Unchanged", "Changed"),
            receipt.wallCards().map { cardVerdict(it.state) })
    }

    @Test fun missingCardStateLeavesTheOtherVerdictsIntact() {
        val receipt = Json.decodeFromString<Receipt>(
            """{"state":"done","cards":[{"card":"c1"},{"card":"c2","state":"rebuilt"}]}"""
        )
        assertEquals(listOf(Words.receipt.unknown, Words.stamp.rebuilt),
            receipt.cards.map { cardVerdict(it.state) })
    }
}
