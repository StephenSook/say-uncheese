package app.sayuncheese.android

import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.ui.Summary
import app.sayuncheese.android.ui.Words
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.*
import org.junit.Test

class CompletionTest {
    private val statuses = listOf("complete", "already_taken_back", "no_helpers")
    private val done = Receipt("done", N = JsonPrimitive(1), K = JsonPrimitive(1), F = JsonPrimitive(0))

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
