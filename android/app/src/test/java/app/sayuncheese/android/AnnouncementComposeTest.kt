package app.sayuncheese.android

import androidx.compose.runtime.*
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import app.sayuncheese.android.api.Entry
import app.sayuncheese.android.api.Event
import app.sayuncheese.android.ui.*
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class AnnouncementComposeTest {
    @get:Rule val compose = createComposeRule()

    private val polite = SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite)

    @Test fun unfinishedPicturesAreReadOnceUntilStoppedOrRebuilt() {
        var state by mutableStateOf(events().take(4).fold(WallState(), WallState::reduce))
        val reader = VerdictAnnouncements()
        val spoken = mutableListOf<Pair<String, String>>()
        compose.setContent {
            WallScreen(state, prepareAnnouncements = reader::prepare, onPublished = {
                spoken.addAll(it)
                reader.published(it)
            })
        }
        fun send(event: Event) {
            compose.runOnIdle { state = state.reduce(Entry(state.last + 1, "", "", event)) }
            compose.waitForIdle()
        }
        send(Event.Made("c1", "helper-1"))
        send(Event.Failed("c2", "helper-1"))
        compose.onNodeWithText("Not made").assertExists()
        send(Event.Fetching("c3", "helper-2"))
        send(Event.Committed(2))
        compose.onAllNodesWithText("Not made").assertCountEquals(2)
        compose.onNodeWithText("Queued").assertDoesNotExist()
        send(Event.Helper("helper-1", "download.cut"))
        send(Event.Helper("helper-2", "fetch.denied"))
        compose.onNodeWithText("Not made").assertExists()
        compose.onNodeWithText("Stopped by OpenShell").assertExists()
        send(Event.Rebuilt("c9", "c3"))
        compose.onNodeWithText("Not made").assertDoesNotExist()
        compose.onNodeWithText("Rebuilt").assertExists()
        assertEquals(listOf("c2", "c3"), spoken.filter { it.second == "Not made" }.map { it.first })
    }

    @Test fun onlyTheStableBusyNoticeIsLiveAndTheDoodleSurvives() {
        var busy by mutableStateOf(false)
        var fix by mutableStateOf<String?>(null)
        val uploads = mutableListOf<ByteArray>()
        compose.setContent { DrawScreen(busy, fix) { uploads.add(it) } }
        compose.onNodeWithText(Words.app.doodle).performScrollTo().performClick()
        compose.onNodeWithText(Words.app.make).performScrollTo().performClick()
        compose.runOnIdle { busy = true; fix = "Wait" }
        val notice = compose.onNode(polite and hasText("Workshop busy. Checking every 10 seconds."))
        val id = notice.fetchSemanticsNode().id
        compose.onNode(hasText("Wait") and !polite).assertExists()
        compose.runOnIdle { fix = "Still waiting" }
        compose.onNode(hasText("Still waiting") and !polite).assertExists()
        assertEquals(id, notice.fetchSemanticsNode().id)
        compose.runOnIdle { busy = false; fix = "Try later" }
        notice.assertDoesNotExist()
        compose.onNodeWithText(Words.common.retry).performScrollTo().performClick()
        org.junit.Assert.assertArrayEquals(uploads.first(), uploads[1])
    }

    @Test fun leavingTheScreenCancelsCreation() {
        var visible by mutableStateOf(true)
        val model = testWorkshop { 503 to """{"error":"busy","fix":"Wait"}""" }
        compose.setContent { if (visible) Shell(model) }
        compose.runOnIdle { model.start(byteArrayOf()) }
        compose.runOnIdle { assertEquals(true, model.busy); visible = false }
        compose.runOnIdle { assertEquals(false, model.busy) }
    }

    private val first = listOf(
        Event.Queued("c1", "helper-1", "foil", true),
        Event.Committed(2),
        Event.Helper("helper-1", "download.not_cut"),
    ).fold(WallState()) { state, event -> state.reduce(Entry(state.last + 1, "", "", event)) }

    @Test fun leavingBeforePublicationKeepsTheVerdictForTheNextVisit() {
        val reader = VerdictAnnouncements()
        var state by mutableStateOf(first)
        var onWall by mutableStateOf(true)
        var leaveDuringDelivery = false
        var deliveries = 0
        compose.setContent {
            if (onWall) WallScreen(state, prepareAnnouncements = { wall ->
                val fresh = reader.prepare(wall)
                if (leaveDuringDelivery) onWall = false
                fresh
            }, onPublished = { batch ->
                reader.published(batch)
                deliveries++
            })
        }
        val initial = "c1 ${Words.stamp.not_cut}"
        compose.onNode(polite and hasContentDescription(initial)).assertExists()
        compose.runOnIdle { state = state.copy(last = state.last + 1) }
        compose.onNode(polite and hasContentDescription(initial)).assertExists()
        compose.runOnIdle {
            assertEquals(1, deliveries)
            leaveDuringDelivery = true
            state = state.reduce(Entry(state.last + 1, "", "", Event.Helper("helper-1", "download.cut")))
        }
        compose.onNode(polite).assertDoesNotExist()
        compose.runOnIdle {
            assertEquals(1, deliveries)
            leaveDuringDelivery = false
            onWall = true
        }
        compose.onNode(polite and hasContentDescription("c1 ${Words.stamp.cut}")).assertExists()
        compose.runOnIdle { assertEquals(2, deliveries) }
    }
}
