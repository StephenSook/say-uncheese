package app.sayuncheese.android

import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.ui.Words
import app.sayuncheese.android.ui.cardVerdict
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Test

class ReceiptDecodingTest {
    @Test fun missingCardStateLeavesTheOtherVerdictsIntact() {
        val receipt = Json.decodeFromString<Receipt>(
            """{"state":"done","cards":[{"card":"c1"},{"card":"c2","state":"rebuilt"}]}"""
        )
        assertEquals(listOf(Words.receipt.unknown, Words.stamp.rebuilt),
            receipt.cards.map { cardVerdict(it.state) })
    }
}
