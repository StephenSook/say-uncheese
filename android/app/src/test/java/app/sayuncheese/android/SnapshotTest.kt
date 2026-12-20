package app.sayuncheese.android

import android.graphics.Bitmap
import androidx.compose.runtime.*
import androidx.compose.ui.graphics.asAndroidBitmap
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
@Config(qualifiers = "w412dp-h915dp-420dpi")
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

    @Test fun screens() {
        val done = Json.decodeFromString<Receipt>(fixture("receipt-done.json"))
        var view by mutableStateOf<@Composable () -> Unit>({ PostmarkPanel(50, false, {}, {}) })
        compose.setContent { CompositionLocalProvider(LocalReducedMotion provides true) { view() } }
        fun show(name: String, block: @Composable () -> Unit) {
            compose.runOnIdle { view = block }
            capture(name)
        }
        capture("intro")
        show("draw") { DrawScreen {} }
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
        show("receipt-warning") { ReceiptScreen(done.copy(N = JsonPrimitive(-1)), false, null, {}, {}) }
        compose.onNodeWithText(Words.common.guide).assertIsDisplayed()
        compose.onNodeWithText(Words.app.share).assertDoesNotExist()
    }
}
