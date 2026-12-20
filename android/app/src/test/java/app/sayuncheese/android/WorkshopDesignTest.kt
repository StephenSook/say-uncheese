package app.sayuncheese.android

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.unit.dp
import app.sayuncheese.android.api.*
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.ui.*
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(qualifiers = "w390dp-h844dp-320dpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class WorkshopDesignTest {
    @get:Rule val compose = createComposeRule()

    @Test fun oneHeadingNamesEachScreen() {
        val receipt = json.decodeFromString<Receipt>(fixture("receipt-done.json"))
        var view by mutableStateOf<@Composable () -> Unit>({ PostmarkPanel(50, false, {}, {}) })
        compose.setContent { CompositionLocalProvider(LocalReducedMotion provides true) { view() } }
        fun checkHeading(title: String) {
            val heading = SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading)
            compose.onAllNodes(heading).assertCountEquals(1)[0].assertTextEquals(title)
            compose.onNodeWithText(Words.app.title).assertIsDisplayed()
        }
        checkHeading(Words.app.title)
        compose.runOnIdle { view = { DrawScreen {} } }
        checkHeading(Words.draw.label)
        compose.runOnIdle { view = { WallScreen(WallState()) } }
        checkHeading(Words.wall.cards)
        compose.runOnIdle { view = { ReceiptScreen(receipt, false, null, {}, {}) } }
        checkHeading(Words.receipt.title)
        compose.onNodeWithText(Words.common.takenBack).assertIsDisplayed()
    }

    @Test fun scrollingContentDoesNotCoverThePillShadow() {
        compose.setContent {
            CompositionLocalProvider(LocalReducedMotion provides true) {
                Page {
                    Box(Modifier.fillMaxWidth().height(1200.dp).background(P.blueFrost))
                    Label(Words.wall.cards)
                }
            }
        }
        val scroll = compose.onNode(hasScrollAction())
        compose.onNodeWithText(Words.wall.cards).performScrollTo()
        val top = scroll.fetchSemanticsNode().boundsInRoot.top.toInt()
        val pixels = compose.onRoot().captureToImage().toPixelMap()
        assertEquals(P.blueFrost, pixels[pixels.width / 2, top + 12])
        assertEquals(P.inkChimney, pixels[pixels.width / 2, top + 2])
    }

    @Test fun holdShowsTheSameGuideItSpeaksOnRedPaper() {
        var show by mutableStateOf(false)
        compose.setContent { if (show) HoldButton {} }
        compose.runOnIdle { show = true }
        val button = compose.onNodeWithContentDescription("Hold to take it back")
            .assertTextEquals("Hold to take it back").assertHeightIsAtLeast(48.dp)
        val pixels = button.captureToImage().toPixelMap()
        assertEquals(P.redHolly, pixels[pixels.width / 2, pixels.height / 8])
    }

    @Test fun makeStaysInPlaceAndNeedsInk() {
        compose.setContent { CompositionLocalProvider(LocalReducedMotion provides true) { DrawScreen {} } }
        val make = compose.onNodeWithText(Words.draw.make)
        val box = make.assertIsNotEnabled().getUnclippedBoundsInRoot()
        val clear = compose.onNodeWithText(Words.draw.clear)
        assertEquals(box.top, clear.getUnclippedBoundsInRoot().top)
        compose.onNodeWithText(Words.app.doodle).performClick()
        assertEquals(box, make.assertIsEnabled().getUnclippedBoundsInRoot())
        val pixels = make.captureToImage().toPixelMap()
        assertEquals(P.redHolly, pixels[pixels.width / 2, pixels.height / 8])
        clear.performClick()
        make.assertIsNotEnabled()
    }
}
