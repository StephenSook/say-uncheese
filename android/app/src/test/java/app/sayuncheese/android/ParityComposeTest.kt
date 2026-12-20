package app.sayuncheese.android

import androidx.compose.runtime.*
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import app.sayuncheese.android.api.Entry
import app.sayuncheese.android.api.Event
import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.design.Tokens.Duration as D
import app.sayuncheese.android.design.WebTiming
import app.sayuncheese.android.ui.*
import kotlinx.serialization.json.Json
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class ParityComposeTest {
    @get:Rule val compose = createComposeRule()

    @Test fun receiptNumbersOnlyTheCardsOnTheWall() {
        var receipt by mutableStateOf(Json.decodeFromString<Receipt>("""{
            "state":"done", "rows":[{"replacement_version_id":9}],
            "cards":[{"card":"c4","state":"rebuilt"},{"card":"c9","state":"not_rebuilt"},
                     {"card":"c7","state":"already_sent"}]
        }"""))
        compose.setContent { ReceiptScreen(receipt, false, null, {}, {}) }
        compose.onNodeWithText("Card 1").assertExists()
        compose.onNodeWithText("Card 2").assertExists()
        compose.onNodeWithText("Card 3").assertDoesNotExist()
        compose.onNodeWithText("c4").assertDoesNotExist()
        compose.onNodeWithText(Words.stamp.rebuilt).assertExists()
        compose.onNodeWithText(Words.stamp.sent).assertExists()
        compose.onNodeWithText(Words.stamp.not_rebuilt).assertDoesNotExist()
        compose.runOnIdle { receipt = receipt.copy(rows = emptyList()) }
        compose.onNodeWithText("Card 3").assertExists()
        compose.onNodeWithText(Words.stamp.not_rebuilt).assertExists()
    }

    @Test fun tapOffersConfirmButHoldingDoesNotOfferItTwice() {
        var count = 0
        compose.setContent { HoldButton { count++ } }
        val hold = compose.onNodeWithContentDescription(Words.hold.guide)
        hold.performTouchInput { click() }
        compose.onNodeWithText(Words.hold.confirm).assertIsFocused()
        hold.performTouchInput { down(center); advanceEventTime(D.holdConfirm.toLong()); up() }
        compose.onNodeWithText(Words.hold.confirm).assertDoesNotExist()
        compose.runOnIdle { assertEquals(1, count) }
    }

    @Test fun expiryLeavesFocusOnOtherControls() {
        compose.setContent {
            androidx.compose.foundation.layout.Column {
                HoldButton { fail() }
                Action(Words.wall.cards) {}
            }
        }
        compose.onNodeWithContentDescription(Words.hold.guide).performSemanticsAction(SemanticsActions.OnClick)
        val other = compose.onNodeWithText(Words.wall.cards)
        other.performSemanticsAction(SemanticsActions.RequestFocus)
        compose.mainClock.advanceTimeBy(WebTiming.confirmWindow.toLong() + D.press)
        compose.onNodeWithText(Words.hold.confirm).assertDoesNotExist()
        other.assertIsFocused()
    }

    @Test fun reducedMotionDrainsQueueAndSentWins() {
        var still by mutableStateOf(false)
        val base = events().take(29).fold(WallState(), WallState::reduce)
        var state by mutableStateOf(base.reduce(Entry(30, "", "", Event.Rebuilt("c9", "c2"))))
        compose.mainClock.autoAdvance = false
        val requests = mutableListOf<String>()
        compose.setContent {
            CompositionLocalProvider(LocalReducedMotion provides still) {
                WallScreen(state, load = { requests.add(it); kotlinx.coroutines.awaitCancellation() })
            }
        }
        compose.onNodeWithText("Card 2").assertExists()
        compose.onNodeWithText("c2").assertDoesNotExist()
        compose.onNodeWithText("c9").assertDoesNotExist()
        compose.runOnIdle {
            assertEquals(setOf("c1", "c7", "c8"), requests.toSet())
            still = true
        }
        compose.mainClock.advanceTimeByFrame()
        compose.runOnIdle {
            assertEquals("c9", requests.last())
            state = state.reduce(Entry(31, "", "", Event.Released("c2", "test")))
        }
        compose.mainClock.autoAdvance = true
        compose.runOnIdle {
            assertEquals("c2", state.tiles.getValue("c2").version)
            assertEquals(Words.stamp.sent, state.tiles.getValue("c2").word)
            assertEquals(listOf("c9", "c2"), requests.takeLast(2))
        }
        compose.onNodeWithText("c2").assertDoesNotExist()
        compose.onNodeWithText("c9").assertDoesNotExist()
    }

    @Test fun retryAndReasonBelongToTheFailedTile() {
        val base = events().take(29).fold(WallState(), WallState::reduce)
        var state by mutableStateOf(base.reduce(Entry(30, "", "", Event.NotRebuilt("c9", "c2", "not_ready"))))
        var retries = 0
        compose.setContent { WallScreen(state, retry = { retries++ }) }
        compose.onNodeWithText("Not ready").assertExists()
        compose.onNodeWithText(Words.common.retry).performScrollTo().performClick()
        compose.runOnIdle { assertEquals(1, retries) }
        compose.runOnIdle { state = state.reduce(Entry(31, "", "", Event.ReceiptReady("complete"))) }
        compose.onNodeWithText(Words.common.retry).assertDoesNotExist()
        compose.onNodeWithText(Words.stamp.not_rebuilt).assertExists()
        compose.onNodeWithText("Not ready").assertExists()
    }

    @Test fun failedReasonLeavesOnlyTheStampAndRetry() {
        val base = events().take(29).fold(WallState(), WallState::reduce)
        val state = base.reduce(Entry(30, "", "", Event.NotRebuilt("c9", "c2", "failed")))
        compose.setContent { WallScreen(state) }
        compose.onNodeWithText(Words.stamp.not_rebuilt).assertExists()
        compose.onNodeWithText("failed", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText(Words.common.retry).assertExists()
    }

    @Test fun keyboardInkAndClear() {
        compose.setContent { DrawScreen {} }
        val canvas = compose.onNodeWithContentDescription(Words.draw.label)
        val guide = compose.onNodeWithText(Words.draw.guide, substring = true)
        guide.assertDoesNotExist()
        val spoken = SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, Words.draw.guide)
        canvas.assert(spoken)
        canvas.performSemanticsAction(SemanticsActions.RequestFocus)
        guide.assertDoesNotExist()
        canvas.performKeyInput { withKeyDown(Key.ShiftLeft) { pressKey(Key.DirectionRight) } }
        guide.assertExists()
        compose.onNodeWithText(Words.app.make).assertIsEnabled()
        compose.onNodeWithText(Words.draw.clear).performScrollTo().performClick()
        compose.onNodeWithText(Words.app.make).assertIsNotEnabled()
        canvas.performScrollTo().performTouchInput { click() }
        compose.onNodeWithText(Words.app.make).assertIsEnabled()
        guide.assertDoesNotExist()
        canvas.assert(spoken)
    }

    @Test fun reducedStickerAndDiveFinishWithoutTravel() {
        compose.setContent {
            CompositionLocalProvider(LocalReducedMotion provides true) {
                WindowDive(cover = { fail() }) {
                    androidx.compose.foundation.layout.Column {
                        Heading(Words.draw.label)
                        Sticker(StickerState.Peeled)
                    }
                }
            }
        }
        compose.onNodeWithText(Words.draw.label).assertIsFocused()
        compose.onNodeWithText(Words.common.takenBack).assertExists()
    }
}
