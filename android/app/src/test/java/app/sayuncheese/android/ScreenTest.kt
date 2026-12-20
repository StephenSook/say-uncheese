package app.sayuncheese.android

import android.graphics.BitmapFactory
import androidx.compose.runtime.*
import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import app.sayuncheese.android.api.Entry
import app.sayuncheese.android.api.Event
import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.api.json
import app.sayuncheese.android.design.Tokens.Palette as P
import app.sayuncheese.android.ui.*
import java.nio.ByteBuffer
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

private fun wall(entries: List<Entry> = events()) = entries.fold(WallState(), WallState::reduce)

class ScreenTest {
    @Test fun followsFixture() {
        val state = wall()
        assertEquals(8, state.tiles.size)
        assertEquals("Sent (demo)", state.tiles.getValue("c1").word)
        assertEquals(5, state.tiles.values.count { it.word == "Rebuilt" })
        assertEquals("c9", state.tiles.getValue("c2").version)
        for ((id, name) in listOf("c7" to "Envelope", "c8" to "Tag")) {
            val item = state.tiles.getValue(id)
            assertEquals(name, item.word)
            assertFalse(item.photo)
            assertTrue(state.marks(item).isEmpty())
            assertFalse(VerdictAnnouncements().prepare(state).any { it.first == id })
        }
        assertEquals(listOf("Stopped by OpenShell", "Blocked", "Refused"),
            state.stamps.getValue("helper-1").values.toList())
        assertTrue(state.requests.isEmpty())
        assertEquals(3, wall(events().take(12)).requests.size)
        assertEquals(state, events().fold(state, WallState::reduce))
        assertEquals("complete", state.receiptStatus)
    }

    @Test fun replacesOnlyKnownUnsentCards() {
        val start = wall(events().take(29))
        val failed = Event.NotRebuilt("c9", "c2", "pending")
        val changed = start.next(failed)
        assertEquals("Not rebuilt yet", changed.tiles.getValue("c2").word)
        assertEquals("Rebuilt", changed.next(Event.Rebuilt("c9", "c2")).tiles.getValue("c2").word)
        assertEquals(start.tiles, start.next(failed.copy(replaces = "c99")).tiles)
        assertEquals(start.tiles, start.next(Event.Rebuilt("c9", "c99")).tiles)
        assertEquals(start.tiles, start.next(Event.Unknown("card.deleted")).tiles)
        assertEquals(start.tiles, start.next(Event.Fetching("c2", "helper-1")).tiles)
    }

    @Test fun sentWinsOnEitherSideOfCommit() {
        val before = wall(events().take(15))
        val sent = Event.Released("c1", "mock-recipient")
        val commit = Event.Committed(2)
        val rebuild = Event.Rebuilt("c9", "c1")
        for (state in listOf(before.next(sent).next(commit), before.next(commit).next(sent),
            before.next(commit).next(rebuild).next(sent))) {
            val tile = state.next(rebuild).next(Event.NotRebuilt("c10", "c1", "late")).tiles.getValue("c1")
            assertEquals("Sent (demo)", tile.word)
            assertEquals("c1", tile.version)
        }
    }

    @Test fun helperFactsNeedCommitAndStaleFactsCannotOverwrite() {
        val before = wall(events().take(12))
        val fact = Event.Helper("helper-1", "download.cut")
        assertTrue(before.next(fact).stamps.isEmpty())
        val after = before.next(Event.Committed(2)).next(fact)
        val stale = events().first().copy(event = fact.copy(fact = "download.not_cut"))
        assertEquals(after, after.reduce(stale))
        assertEquals(after.stamps, after.next(fact).stamps)
        assertEquals("Not stopped", after.next(fact.copy(fact = "download.not_cut"))
            .stamps.getValue("helper-1")["download"])
    }

    @Test fun introSkipsMotion() {
        assertTrue(introDuration(false) in 1..1200)
        assertEquals(0, introDuration(true))
    }

    private fun WallState.next(event: Event) = reduce(Entry(last + 1, "", "", event))
}

@RunWith(RobolectricTestRunner::class)
class ScreenComposeTest {
    @get:Rule val compose = createComposeRule()

    @Config(qualifiers = "w320dp-h640dp")
    @Test fun holdStaysAtTheBottomWhileTheLastItemScrollsAboveIt() {
        val state = wall(events().take(9))
        compose.setContent { WallScreen(state) { HoldButton {} } }
        val hold = compose.onNodeWithContentDescription(Words.hold.label)
        val start = hold.assertIsDisplayed().getUnclippedBoundsInRoot()
        val last = compose.onNodeWithText("Tag").onParent()
        last.performScrollTo().assertIsDisplayed()
        assertEquals(start, hold.assertIsDisplayed().getUnclippedBoundsInRoot())
        assertTrue(last.getUnclippedBoundsInRoot().bottom <= start.top)
        assertTrue(start.bottom > compose.onRoot().getUnclippedBoundsInRoot().bottom * .8f)
    }

    @Test fun wallAndReceiptNameTheSameItems() {
        val state = wall(events().take(9))
        var showReceipt by mutableStateOf(false)
        val data = json.decodeFromString<Receipt>(
            """{"state":"done","cards":[{"card":"c1","state":"already_sent"},
                {"card":"c7","state":"unchanged","template":"envelope-v1"},
                {"card":"c8","state":"unchanged","template":"tag-v1"}]}""")
        compose.setContent {
            if (showReceipt) ReceiptScreen(data, false, null, {}, {}) else WallScreen(state)
        }
        compose.onAllNodesWithText("Queued").assertCountEquals(6)
        compose.onNodeWithText("Card 6").assertExists()
        for (receipt in listOf(false, true)) {
            compose.runOnIdle { showReceipt = receipt }
            for (name in listOf("Card 1", "Envelope", "Tag")) compose.onNodeWithText(name).assertExists()
        }
    }

    @Config(qualifiers = "w320dp-h640dp")
    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun eachRequestFitsAndAnswersItsOwnHelperAtLargeText() {
        val state = wall(events().take(12))
        val answers = mutableListOf<Pair<String, Boolean>>()
        compose.setContent {
            val large = Density(LocalDensity.current.density, fontScale = 2f)
            CompositionLocalProvider(LocalDensity provides large, LocalReducedMotion provides true) {
                WallScreen(state, decide = { id, yes -> answers.add(id to yes) })
            }
        }
        val allow = compose.onAllNodesWithText(Words.approve.allow).assertCountEquals(3)
        val deny = compose.onAllNodesWithText(Words.approve.deny).assertCountEquals(3)
        val questions = state.requests.values.map { compose.onNodeWithText("${it.helper} wants to fetch your picture") }
        val strips = questions.map { it.onParent().getUnclippedBoundsInRoot() }
        for ((first, next) in strips.zipWithNext()) assertTrue(next.top - first.bottom >= 10.dp)
        for ((i, question) in questions.withIndex()) {
            val ask = question.getUnclippedBoundsInRoot()
            val yes = allow[i].getUnclippedBoundsInRoot()
            val no = deny[i].getUnclippedBoundsInRoot()
            assertTrue(ask.bottom <= yes.top)
            assertTrue(no.top - yes.bottom >= 10.dp || no.left - yes.right >= 10.dp)
            assertTextFits(question)
            for ((button, color) in listOf(allow[i] to P.goldTinsel, deny[i] to P.cardSnow)) {
                assertTextFits(button)
                val pixels = button.assertHeightIsAtLeast(44.dp).captureToImage().toPixelMap()
                assertEquals(color, pixels[pixels.width / 2, pixels.height / 8])
            }
        }
        deny[1].performScrollTo().performClick()
        allow[0].performScrollTo().performClick()
        val ids = state.requests.keys.toList()
        assertEquals(listOf(ids[1] to false, ids[0] to true), answers)
    }

    @Config(qualifiers = "w320dp-h640dp")
    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun demoStampFitsWithLargeText() {
        val state = wall()
        compose.setContent {
            val large = Density(LocalDensity.current.density, fontScale = 2f)
            CompositionLocalProvider(LocalDensity provides large, LocalReducedMotion provides true) {
                WallScreen(state)
            }
        }
        assertTextFits(compose.onNodeWithText("Already sent (demo)"))
        assertTextFits(compose.onNodeWithText("Has your photo"))
    }

    private fun assertTextFits(node: SemanticsNodeInteraction) {
        val layouts = mutableListOf<TextLayoutResult>()
        node.performScrollTo().assertIsDisplayed()
            .performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(layouts) }
        val layout = layouts.single()
        // Compose can measure the paragraph at the available width. Check the laid out text.
        assertEquals(layout.layoutInput.text.length, layout.getLineEnd(layout.lineCount - 1))
        for (line in 0 until layout.lineCount) {
            assertFalse(layout.isLineEllipsized(line))
            assertTrue(layout.getLineLeft(line) >= 0 && layout.getLineRight(line) <= layout.size.width)
            assertTrue(layout.getLineBottom(line) <= layout.size.height)
        }
    }

    @Test fun showsTheActualWall() {
        val state = wall()
        compose.setContent { WallScreen(state) }
        compose.onNodeWithText("Already sent (demo)").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Sent (demo)").assertDoesNotExist()
        compose.onAllNodesWithText("Rebuilt")[0].performScrollTo().assertIsDisplayed()
    }

    @Test fun loadsBothFonts() {
        val resources = org.robolectric.RuntimeEnvironment.getApplication().resources
        assertNotNull(resources.getFont(R.font.protest_riot_regular))
        assertNotNull(resources.getFont(R.font.shantell_sans_variable))
    }

    @Test fun doodleExportsOnlyImageChunks() {
        var png = byteArrayOf()
        compose.setContent { DrawScreen { png = it } }
        compose.onNodeWithText("Use a doodle").performScrollTo().performClick()
        compose.onNodeWithText("Make cards").performScrollTo().performClick()
        compose.waitForIdle()
        assertNotNull(BitmapFactory.decodeByteArray(png, 0, png.size))
        val buffer = ByteBuffer.wrap(png)
        buffer.position(8)
        val chunks = mutableSetOf<String>()
        while (buffer.hasRemaining()) {
            val length = buffer.int
            val kind = ByteArray(4)
            buffer.get(kind)
            chunks.add(String(kind, Charsets.US_ASCII))
            buffer.position(buffer.position() + length + 4)
        }
        assertEquals(setOf("IHDR", "IDAT", "IEND"), chunks)
    }
}
