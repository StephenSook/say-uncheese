package app.sayuncheese.android

import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.ui.Summary
import app.sayuncheese.android.ui.Words
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test

class CompletionTest {
    private val statuses = listOf("complete", "already_taken_back", "no_helpers")
    private val source = Json.parseToJsonElement(fixture("receipt-done.json")).jsonObject
    private val done = Json.decodeFromJsonElement<Receipt>(source).copy(N = JsonPrimitive(1), K = JsonPrimitive(1))

    @Test fun balancedTakebackTotalsDecideTheHeadlineButSharingNeedsTheFullLedger() {
        val totals = Receipt("done", takeback = "complete", N = JsonPrimitive(1), K = JsonPrimitive(1),
            F = JsonPrimitive(0), pending = JsonPrimitive(0), unverified = JsonPrimitive(0))
        assertEquals(Words.common.takenBack, Summary(totals).headline)
        assertNull(Summary(totals).share)
    }

    @Test fun everyTakebackTotalMustBePresentAndNonNull() {
        for (field in listOf("N", "K", "F", "pending", "unverified")) {
            for (fields in listOf(source - field, source + (field to JsonNull))) {
                val data = Json.decodeFromJsonElement<Receipt>(JsonObject(fields))
                for (status in statuses + listOf("superseded", null)) {
                    val summary = Summary(data.copy(takeback = status))
                    assertEquals(field, Words.receipt.incomplete, summary.headline)
                    assertNull(field, summary.share)
                    assertTrue(field, summary.retry)
                }
            }
        }
    }

    @Test fun brokenEquationOverridesCompletion() {
        for (status in statuses) {
            val good = Summary(done.copy(takeback = status))
            assertEquals(Words.common.takenBack, good.headline)
            assertFalse(good.retry)
            val bad = Summary(done.copy(takeback = status, N = JsonPrimitive(2)))
            assertNull(bad.equation)
            assertEquals(Words.receipt.incomplete, bad.headline)
            assertTrue(bad.retry)
        }
    }

    @Test fun outstandingWorkOverridesCompletionEvenWhenCountsBalance() {
        for (status in statuses) {
            val more = done.copy(takeback = status, N = JsonPrimitive(2))
            for (data in listOf(more.copy(pending = JsonPrimitive(1)), more.copy(unverified = JsonPrimitive(1)))) {
                val summary = Summary(data)
                assertNotNull(summary.equation)
                assertEquals(Words.receipt.incomplete, summary.headline)
                assertTrue(summary.retry)
            }
        }
    }
}
