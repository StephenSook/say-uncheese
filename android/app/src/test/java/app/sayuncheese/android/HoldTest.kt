package app.sayuncheese.android

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.ui.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

class HoldTest {
    private var haptics = 0
    private var confirmations = 0
    private val hold = Hold({ haptics++ }) { confirmations++ }
    private val done = Json.decodeFromString<Receipt>(fixture("receipt-done.json"))

    @Test fun receiptAddsSentFactsWithoutInventingNewTiles() {
        val wall = events().fold(WallState(), WallState::reduce)
        val result = wall.withReceipt(done)
        assertEquals(wall.tiles.keys, result.tiles.keys)
        assertEquals("Envelope", result.tiles.getValue("c7").word)
        assertEquals("Sent (demo)", result.tiles.getValue("c1").word)
        assertEquals("c9", result.tiles.getValue("c2").version)
        val conflict = done.copy(cards = listOf(app.sayuncheese.android.api.Card("c1", "rebuilt")))
        assertEquals("Sent (demo)", result.withReceipt(conflict).tiles.getValue("c1").word)
    }

    @Test fun earlyReleaseCancels() {
        hold.start()
        hold.advance(599)
        hold.cancel()
        hold.advance(600)
        assertEquals(0, confirmations)
        assertEquals(0, haptics)
    }

    @Test fun oneHapticAndOneConfirmationAtThreshold() {
        hold.start()
        hold.advance(599)
        assertEquals(0, haptics)
        hold.advance(600)
        assertEquals(1, confirmations)
        hold.advance(700)
        hold.confirm()
        assertEquals(1, confirmations)
        assertEquals(1, haptics)
    }

    @Test fun accessibleConfirmationIsExplicit() {
        hold.openDialog()
        hold.cancel()
        hold.confirm()
        assertEquals(0, confirmations)
        hold.openDialog()
        hold.confirm()
        hold.confirm()
        assertEquals(1, confirmations)
        assertEquals(1, haptics)
    }

    @Test fun headlineFollowsReceipt() {
        for ((status, headline) in mapOf(
            "complete" to "Taken back", "already_taken_back" to "Taken back",
            "no_helpers" to "Taken back", "incomplete" to "Not finished",
            "superseded" to "Replaced", "new" to "Unknown", null to "Unknown"
        )) {
            val result = Summary(done.copy(takeback = status))
            assertEquals(headline, result.headline)
            assertEquals(status == "incomplete", result.retry)
            assertEquals(if (status == "no_helpers") "No helper started" else null, result.guide)
        }
    }

    @Test fun zeroControlsStayAndShareUsesOnlyVisibleNumbers() {
        val result = Summary(done)
        assertEquals("already sent (demo)", Words.receipt.already_sent)
        assertEquals(listOf("Cards affected", "Rebuilt clean", "Not rebuilt", "Already sent (demo)",
            "Other items unchanged", "Released after take-back (demo)"), result.counts!!.keys.toList())
        val shared = checkNotNull(result.share)
        assertTrue(shared.contains("Other items unchanged 0"))
        assertTrue(shared.contains("Released after take-back (demo) 0"))
        assertFalse(shared.contains(done.senderName!!))
        val extra = Summary(done.copy(K = JsonPrimitive(3), pending = JsonPrimitive(1),
            unverified = JsonPrimitive(1), U_changed = JsonPrimitive(1), U_unknown = JsonPrimitive(1)))
        assertTrue(extra.counts!!.keys.containsAll(listOf("Pending", "Unverified",
            "Other items changed", "Other items unchecked")))
    }

    @Test fun rejectsPartialOrInvalidCountsIncludingOverflow() {
        for (bad in listOf(
            done.copy(N = JsonPrimitive(4)), done.copy(K = JsonPrimitive("5")),
            done.copy(F = JsonPrimitive(-1)), done.copy(U = JsonPrimitive(false)),
            done.copy(S = JsonPrimitive(1.5)), done.copy(D = JsonNull),
            done.copy(pending = null), done.copy(unverified = JsonObject(emptyMap())),
            done.copy(failed = JsonPrimitive(-1)),
            done.copy(U_unknown = JsonPrimitive(-1)), done.copy(U_changed = JsonPrimitive("0")),
            done.copy(K = JsonPrimitive(Long.MAX_VALUE), F = JsonPrimitive(Long.MAX_VALUE),
                pending = JsonPrimitive(7))
        )) {
            val result = Summary(bad)
            assertEquals("Counts do not add up", result.guide)
            assertNull(result.counts)
            assertNull(result.share)
        }
    }

    @Test fun stillExplainsNoHelpersWhenNumbersAreMissing() {
        val result = Summary(Receipt(state = "done", takeback = "no_helpers"))
        assertEquals("No helper started", result.guide)
        assertNull(result.counts)
        assertNull(result.share)
    }
}

@RunWith(RobolectricTestRunner::class)
class HoldComposeTest {
    @get:Rule val compose = createComposeRule()

    @Test fun receiptDoesNotShareMismatchedCounts() {
        val done = Json.decodeFromString<Receipt>(fixture("receipt-done.json"))
        compose.setContent { ReceiptScreen(done.copy(N = JsonPrimitive(7)), false, null, {}, {}) }
        compose.onNodeWithText("Counts do not add up").assertExists()
        compose.onNodeWithText("Cards affected").assertDoesNotExist()
        compose.onNodeWithText("Share").assertDoesNotExist()
    }

    @Test fun talkBackCanCancelAndConfirm() {
        var count = 0
        compose.setContent { HoldButton { count++ } }
        val hold = compose.onNodeWithContentDescription("Hold to take it back")
        // TalkBack activates the button through its accessibility click action, not a touch.
        hold.performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.OnClick)
        compose.onNodeWithText("Confirm").assertIsFocused()
        compose.mainClock.advanceTimeBy(app.sayuncheese.android.design.WebTiming.confirmWindow.toLong() + 100)
        compose.onNodeWithText("Confirm").assertDoesNotExist()
        hold.assertIsFocused()
        compose.runOnIdle { assertEquals(0, count) }
        hold.performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.OnClick)
        compose.onNodeWithText("Confirm").performClick()
        compose.runOnIdle { assertEquals(1, count) }
    }
}
