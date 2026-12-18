package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test
import app.sayuncheese.android.api.Receipt
import kotlinx.serialization.json.JsonPrimitive

class ReceiptScreenTest {
    @Test fun beforeTakebackShowTheWorkshopState() {
        val ready = Summary(Receipt("ready"))
        assertEquals("ready", ready.guide)
        assertEquals(Words.receipt.incomplete, ready.headline)
        assertTrue(ready.retry)
    }

    @Test fun countUpAndEquation() {
        val data = Receipt("done", K = JsonPrimitive(6), F = JsonPrimitive(3), N = JsonPrimitive(12),
            pending = JsonPrimitive(1), unverified = JsonPrimitive(2))
        assertEquals("6 + 3 + 1 + 2 = 12", Summary(data).equation)
        assertNull(Summary(data.copy(N = JsonPrimitive(9), pending = null,
            unverified = null)).equation)
        assertNull(Summary(data.copy(K = JsonPrimitive(0))).equation)
        assertEquals(0L, rollingValue(12, 1, D.counterStagger, false))
        assertEquals(6L, rollingValue(12, 1, D.counterStagger + D.counterRoll / 2, false))
        assertEquals(12L, rollingValue(12, 1, 0, true))
    }
}
