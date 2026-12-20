package app.sayuncheese.android

import android.graphics.Bitmap
import androidx.compose.runtime.*
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.graphics.toPixelMap
import app.sayuncheese.android.design.Tokens.Palette as P
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import app.sayuncheese.android.api.*
import app.sayuncheese.android.ui.*
import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(qualifiers = "w390dp-h844dp-320dpi")
class SnapshotTest {
    @get:Rule val compose = createComposeRule()

    private fun capture(name: String) {
        compose.waitForIdle()
        val image = compose.onRoot().captureToImage().asAndroidBitmap()
        assertTrue(image.width > 0 && image.height > image.width)
        val path = System.getenv("UNCHEESE_SNAPSHOT_DIR")?.takeIf { it.isNotBlank() } ?: return
        val dir = File(path).canonicalFile
        val root = File(checkNotNull(System.getProperty("uncheese.repoRoot"))).canonicalFile
        require(!dir.toPath().startsWith(root.toPath()))
        require(generateSequence(dir) { it.parentFile }.none { it.resolve(".git").exists() })
        check(dir.isDirectory || dir.mkdirs())
        val tmp = File.createTempFile("capture-", ".png", dir)
        try {
            tmp.outputStream().use { check(image.compress(Bitmap.CompressFormat.PNG, 100, it)) }
            Files.move(tmp.toPath(), dir.resolve("$name.png").toPath(), StandardCopyOption.REPLACE_EXISTING)
        } finally {
            tmp.delete()
        }
    }

    @Test fun keepsTheDrawingWhenTheSentPictureFails() {
        val wall = events().takeWhile { it.event !is Event.Committed }.fold(WallState(), WallState::reduce)
        val sent = wall.copy(tiles = wall.tiles.filterKeys { it == "c1" })
        val requests = mutableListOf<String>()
        compose.setContent {
            CompositionLocalProvider(LocalReducedMotion provides true) {
                WallScreen(sent, load = { requests.add(it); error("unavailable") })
            }
        }
        compose.mainClock.advanceTimeBy(4500)
        compose.runOnIdle { assertEquals(listOf("c1", "c1", "c1"), requests) }
        compose.onNodeWithContentDescription("Open card 1").assertDoesNotExist()
        val pixels = compose.onNodeWithText("Card 1").onParent().captureToImage().toPixelMap()
        // The globe has a dark green sky. The hill and the sticker do not.
        assertTrue((0 until pixels.height step 4).any { y ->
            (0 until pixels.width step 4).any { x -> pixels[x, y] == P.nightSpruce }
        })
    }

    @Test fun stickerLeavesAnUnsentCardEvenIfItsRebuildFails() {
        val made = events().takeWhile { it.event !is Event.Committed }.fold(WallState(), WallState::reduce)
        val drawing = Bitmap.createBitmap(32, 32, Bitmap.Config.ARGB_8888)
        drawing.eraseColor(android.graphics.Color.MAGENTA)
        val png = java.io.ByteArrayOutputStream().also { drawing.compress(Bitmap.CompressFormat.PNG, 100, it) }
            .toByteArray()
        var wall by mutableStateOf(made.copy(tiles = made.tiles.filterKeys { it == "c2" }))
        compose.setContent {
            CompositionLocalProvider(LocalReducedMotion provides true) { WallScreen(wall, drawing = png) }
        }
        fun hasSticker(): Boolean {
            val pixels = compose.onNodeWithText("Card 1").onParent().captureToImage().toPixelMap()
            return pixels[pixels.width / 2, pixels.width / 2] == androidx.compose.ui.graphics.Color.Magenta
        }
        assertTrue(hasSticker())
        compose.runOnIdle {
            wall = wall.reduce(Entry(wall.last + 1, "", "", Event.Committed(2)))
                .reduce(Entry(wall.last + 2, "", "", Event.NotRebuilt("c9", "c2", "failed")))
        }
        compose.onNodeWithText(Words.stamp.not_rebuilt).assertExists()
        assertFalse(hasSticker())
    }

    @Test fun wallWithRenderedCards() {
        // The local renderer made the PNGs with the snowman fixture on the sent card.
        val pictures = mapOf("c1" to "globe", "c7" to "envelope", "c8" to "tag",
            "c9" to "foil", "c10" to "foil", "c11" to "post", "c12" to "post")
        val requests = mutableListOf<String>()
        val log = events()
        var wall by mutableStateOf(log.takeWhile { it.event !is Event.Committed }
            .fold(WallState(), WallState::reduce))
        compose.setContent {
            CompositionLocalProvider(LocalReducedMotion provides true) {
                WallScreen(wall, load = { id ->
                    requests.add(id)
                    checkNotNull(javaClass.getResource("/fixtures/cards/${pictures.getValue(id)}.png")).readBytes()
                }) {
                    if (wall.committed) Action(Words.receipt.open, P.blueFrost) {} else HoldButton {}
                }
            }
        }
        fun ready(label: String) {
            compose.waitUntil(5000) {
                compose.onAllNodesWithContentDescription(label).fetchSemanticsNodes().size == 1
            }
        }
        ready("Open card 1")
        ready(Words.wall.envelope)
        ready(Words.wall.tag)
        assertEquals(listOf("c1", "c7", "c8"), requests.sorted())
        compose.onNodeWithContentDescription("c1").assertDoesNotExist()
        capture("wall-before")
        compose.runOnIdle {
            wall = log.map {
                if (it.event == Event.Rebuilt("c13", "c6"))
                    it.copy(event = Event.NotRebuilt("c13", "c6", "failed")) else it
            }.fold(WallState(), WallState::reduce)
        }
        for (index in 2..5) ready("Open card $index")
        assertEquals(pictures.keys.sorted(), requests.sorted())
        capture("wall-after")
        compose.onNodeWithText("Card 2").onParent().performScrollTo().assertIsDisplayed()
        capture("wall-rebuilt")
        compose.onNodeWithText(Words.wall.envelope).onParent().performScrollTo().assertIsDisplayed()
        capture("wall-envelope")
        compose.onNodeWithContentDescription("Open card 2").performScrollTo().performClick()
        compose.onNode(isDialog()).assertExists()
        compose.onNodeWithText("c9").assertDoesNotExist()
    }

    @Test fun screens() {
        val done = Json.decodeFromString<Receipt>(fixture("receipt-done.json"))
        var view by mutableStateOf<@Composable () -> Unit>({})
        compose.setContent { CompositionLocalProvider(LocalReducedMotion provides true) { view() } }
        fun show(name: String, block: @Composable () -> Unit) {
            compose.runOnIdle { view = block }
            capture(name)
        }
        show("intro") { PostmarkPanel(50, false, {}, {}) }
        show("draw") { DrawScreen {} }
        compose.onNodeWithText(Words.app.doodle).performClick()
        capture("draw-ready")
        val before = events().take(29).map {
            if (it.event == Event.Made("c2", "helper-1")) it.copy(event = Event.Failed("c2", "helper-1"))
            else it
        }.fold(WallState(), WallState::reduce)
        val facts = listOf(
            emptyList(),
            listOf("download.cut", "fetch.denied", "regrant.refused"),
            listOf("download.not_cut", "fetch.not_denied", "regrant.allowed"),
            listOf("download.none_open", "fetch.could_not_check"),
        )
        val outcomes = listOf<Event>(
            Event.Released("c2", "test"), Event.Rebuilt("c9", "c2"), Event.Rebuilt("c9", "c2"),
            Event.NotRebuilt("c9", "c2", "not_ready")
        )
        val covered = mutableSetOf<String>()
        for ((index, group) in facts.withIndex()) {
            val base = if (index == 0) events().take(29).fold(WallState(), WallState::reduce) else before
            var state = base.copy(tiles = base.tiles.filterKeys { it == "c2" })
            for (event in group.map { Event.Helper("helper-1", it) } + outcomes[index]) {
                state = state.reduce(Entry(state.last + 1, "", "", event))
            }
            covered.addAll(state.marks(state.tiles.getValue("c2")))
            show("wall-$index") { WallScreen(state) }
            for (word in state.marks(state.tiles.getValue("c2"))) {
                compose.onNodeWithText(word).assertIsDisplayed()
            }
        }
        val checks = events().fold(WallState(), WallState::reduce)
        val withIdle = checks.copy(stamps = checks.stamps +
            ("helper-2" to mapOf("download" to Words.stamp.none_open)))
        show("receipt-items") {
            ReceiptScreen(done.copy(cards = listOf(
                Card("c7", "unchanged", "envelope-v1"), Card("c8", "changed", "tag-v1"),
            )), false, null, {}, {}, withIdle)
        }
        for (word in listOf(Words.stamp.unchanged, Words.stamp.changed, Words.stamp.denied,
            Words.stamp.refused, Words.stamp.none_open)) {
            compose.onNodeWithText(word).performScrollTo().assertIsDisplayed()
            covered.add(word)
        }
        assertEquals(verdicts.keys - Words.stamp.sent + Words.receipt.S, covered)
        show("hold") { WallScreen(WallState()) { HoldButton {} } }
        compose.onNodeWithContentDescription(Words.hold.guide).performSemanticsAction(SemanticsActions.OnClick)
        compose.onNodeWithText(Words.hold.confirm).assertIsDisplayed()
        capture("hold-confirm")
        show("receipt-pass") { ReceiptScreen(done, false, null, {}, {}) }
        val mixed = done.copy(K = JsonPrimitive(4), F = JsonPrimitive(1), failed = JsonPrimitive(1),
            U = JsonPrimitive(2), cards = done.cards.map {
                when (it.card) {
                    "c6", "c13" -> it.copy(state = "not_rebuilt")
                    "c7" -> Card(it.card, "unchanged", "envelope-v1")
                    "c8" -> Card(it.card, "unchanged", "tag-v1")
                    else -> it
                }
            })
        show("receipt") { ReceiptScreen(mixed, false, null, {}, {}, withIdle) }
        compose.onNodeWithText(Words.stamp.not_rebuilt).performScrollTo().assertIsDisplayed()
        capture("receipt-rows")
        show("receipt-warning") { ReceiptScreen(done.copy(N = JsonPrimitive(-1)), false, null, {}, {}) }
        compose.onNodeWithText(Words.common.guide).assertIsDisplayed()
        compose.onNodeWithText(Words.app.share).assertDoesNotExist()
    }
}
