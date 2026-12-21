package app.sayuncheese.android

import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.*
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.viewModelScope
import app.sayuncheese.android.design.Tokens.Duration
import app.sayuncheese.android.ui.LocalReducedMotion
import app.sayuncheese.android.ui.Words
import java.io.File
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.cancel
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf

@RunWith(RobolectricTestRunner::class)
class ShellTest {
    @get:Rule val compose = createComposeRule()

    private fun retryBrokenWall(room: Pair<Int, String>, check: () -> Unit) {
        val lines = fixture("events.ndjson").trim().lines()
        // Replay only the facts needed here, without triggering card preview requests.
        fun event(name: String, seq: Int) = lines.first { it.contains(name) }
            .replaceFirst(Regex(""""seq":\d+"""), """"seq":$seq""")
        val next = if (room.second.contains("taking_back")) {
            event("takeback.committed", 2) + "\n" + event("receipt.ready", 3)
        } else event("access.requested", 2)
        val calls = mutableListOf<String>()
        var recovering = false
        val model = testWorkshop { request ->
            val route = request.url.pathSegments.last()
            val after = request.url.queryParameter("after")
            if (recovering) calls.add("${request.method} $route" + (after?.let { " $it" } ?: ""))
            when (route) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> 200 to fixture("picture.json")
                "grant" -> 200 to "{}"
                "events" -> 200 to when {
                    after == "0" -> lines.first() + "\n{"
                    !recovering -> "{"
                    after == "1" -> next
                    else -> ""
                }
                "receipt" -> if (calls.size == 1) room else 200 to fixture("receipt-done.json")
                else -> error("Unexpected request")
            }
        }
        try {
            compose.runOnIdle { model.start(byteArrayOf()) }
            compose.setContent { Shell(model) }
            shadowOf(Looper.getMainLooper()).idleFor(4, TimeUnit.SECONDS)
            compose.onNodeWithText(Words.wall.broken).assertExists()
            compose.onNodeWithContentDescription(Words.hold.guide).assertDoesNotExist()
            recovering = true
            compose.onNodeWithText(Words.common.retry).performClick()
            check()
            compose.runOnIdle {
                assertEquals("GET receipt", calls.first())
                if (room.first == 200) {
                    assertEquals("GET events 1", calls[1])
                    assertFalse(model.streamBroken)
                    assertNull(model.error)
                } else assertEquals(listOf("GET receipt"), calls)
                assertTrue(calls.none { it.contains("takeback") })
            }
        } finally {
            model.viewModelScope.cancel()
        }
    }

    @Test fun brokenWallRetryShowsTheNextApprovalAndHoldWithoutPosting() =
        retryBrokenWall(200 to fixture("receipt-ready.json")) {
            compose.onNodeWithText(Words.approve.allow).assertIsDisplayed()
            compose.onNodeWithContentDescription(Words.hold.guide).assertIsDisplayed()
            compose.onNodeWithText(Words.common.retry).assertDoesNotExist()
        }

    @Test fun brokenWallRetryFollowsARunningTakebackWithoutPosting() =
        retryBrokenWall(200 to """{"state":"taking_back"}""") {
            compose.onNodeWithContentDescription(Words.hold.guide).assertDoesNotExist()
            compose.onNodeWithText(Words.receipt.open).performClick()
            compose.onNodeWithText(Words.common.takenBack).assertExists()
            compose.onNodeWithText(Words.common.retry).assertDoesNotExist()
        }

    private fun expiredWall(status: Int) = retryBrokenWall(status to "{}") {
        compose.onNodeWithText(Words.common.restart).assertIsDisplayed()
        compose.onNodeWithText(Words.common.retry).assertDoesNotExist()
        compose.onNodeWithText(Words.receipt.open).assertDoesNotExist()
        compose.onNodeWithContentDescription(Words.hold.guide).assertDoesNotExist()
    }

    @Test fun unauthorizedWallRetryOnlyOffersStartOver() = expiredWall(401)
    @Test fun forbiddenWallRetryOnlyOffersStartOver() = expiredWall(403)

    private fun receiptFor(facts: List<String>, check: () -> Unit) {
        val time = events().first().time
        val log = buildList {
            fun event(name: String, data: String) {
                add("""{"seq":${size + 1},"name":"$name","time":"$time","data":{$data}}""")
            }
            event("takeback.committed", """"revision":2""")
            for (fact in facts) {
                if (fact == "receipt.ready") event(fact, """"status":"incomplete"""")
                else event(fact.substringBefore(' '), """"helper":"helper-${fact.last()}"""")
            }
            event("receipt.ready", """"status":"complete"""")
        }.joinToString("\n")
        val model = testWorkshop { request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> 200 to fixture("picture.json")
                "grant" -> 200 to "{}"
                "events" -> 200 to log
                "receipt" -> 200 to fixture("receipt-done.json")
                else -> error("Unexpected request")
            }
        }
        try {
            compose.runOnIdle { model.start(byteArrayOf()) }
            compose.setContent { Shell(model) }
            compose.onNodeWithText(Words.app.receipt).performClick()
            check()
        } finally {
            model.viewModelScope.cancel()
        }
    }

    @Test fun receiptCountsEachHelperOnceInCheckOrder() = receiptFor(listOf(
        "regrant.allowed 1", "regrant.could_not_check 2", "regrant.refused 3",
        "fetch.denied 1", "fetch.denied 2", "fetch.denied 3", "fetch.denied 1",
        "download.not_cut 3", "download.cut 2", "download.none_open 1",
    )) {
        val labels = listOf("Checks", "Open download", "New request", "Access again", "Card 1")
        val tops = labels.map { compose.onNodeWithText(it).getUnclippedBoundsInRoot().top }
        assertTrue(tops.zipWithNext().all { (a, b) -> a < b })
        compose.onNodeWithContentDescription("Blocked, 3 helpers").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("x3", useUnmergedTree = true).assertExists()
        compose.onNodeWithText("x1", useUnmergedTree = true).assertDoesNotExist()
        for (word in listOf("Stopped by OpenShell", "Not stopped", "Nothing open",
            "Let back in", "Not checked", "Refused")) compose.onNodeWithText(word).assertExists()
    }

    @Test fun receiptDropsOldAttemptsAndSupersededChecks() = receiptFor(listOf(
        "download.cut 1", "receipt.ready", "regrant.allowed 2", "policy.loaded 2",
        "fetch.not_denied 1", "fetch.could_not_check 2",
    )) {
        compose.onNodeWithText("New request").assertExists()
        compose.onNodeWithText("Not checked").assertExists()
        compose.onNodeWithText("Not blocked").assertExists()
        compose.onNodeWithText("Open download").assertDoesNotExist()
        compose.onNodeWithText("Access again").assertDoesNotExist()
    }

    @Test fun receiptNumbersAloneNeverCreateChecks() = receiptFor(listOf("card.none_unsent 1")) {
        compose.onNodeWithText("Card 1").assertExists()
        compose.onNodeWithText("Checks").assertDoesNotExist()
    }

    @Test fun retryStartsHelpersOnTheSameUploadInsteadOfOfferingTheHold() {
        var uploads = 0
        var grants = 0
        val model = testWorkshop { request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> { uploads++; 200 to fixture("picture.json") }
                "grant" -> if (++grants == 1) 500 to """{"error":"start","fix":"Try later"}""" else 200 to "{}"
                "events" -> 200 to ""
                "receipt" -> 200 to """{"state":"picture"}"""
                else -> error("Unexpected request")
            }
        }
        try {
            compose.runOnIdle { model.start(byteArrayOf()) }
            compose.setContent { Shell(model) }
            compose.onNodeWithText("Try later").assertIsDisplayed()
            compose.onNodeWithContentDescription(Words.hold.guide).assertDoesNotExist()
            compose.onNodeWithText(Words.loader.loading).assertDoesNotExist()
            compose.onNodeWithText(Words.common.retry).performClick()
            compose.onNodeWithContentDescription(Words.hold.guide).assertIsDisplayed()
            assertEquals(1, uploads)
            assertEquals(2, grants)
        } finally {
            model.viewModelScope.cancel()
        }
    }

    @Test fun holdIsAvailableBeforeGrantReturns() {
        var calls = 0
        var grant: Runnable? = null
        val model = testWorkshop(dispatch = {
            if (++calls == 3) grant = it else it.run()
        }) { request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> 200 to fixture("picture.json")
                "grant" -> 200 to "{}"
                else -> 200 to ""
            }
        }
        try {
            compose.runOnIdle { model.start(byteArrayOf()) }
            compose.setContent { Shell(model) }
            assertNotNull(grant)
            compose.onNodeWithContentDescription(Words.hold.guide).assertIsDisplayed()
        } finally {
            model.viewModelScope.cancel()
            grant?.run()
        }
    }

    @Test fun failedStartupLeavesTheEmptyWallReadyForTakeback() {
        var posted = false
        val time = events().first().time
        val model = testWorkshop { request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> 200 to fixture("picture.json")
                "grant" -> 200 to "{}"
                "events" -> 200 to if (!posted) "" else """
                    {"seq":1,"name":"takeback.committed","time":"$time","data":{"revision":2}}
                    {"seq":2,"name":"receipt.ready","time":"$time","data":{"status":"no_helpers"}}
                """.trimIndent()
                "takeback" -> {
                    posted = true
                    200 to """{"status":"no_helpers","revision":2}"""
                }
                else -> 200 to if (!posted) """{"state":"failed"}""" else """{
                    "state":"failed","takeback":"no_helpers","cards":[],
                    "N":0,"K":0,"F":0,"pending":0,"unverified":0}"""
            }
        }
        try {
            compose.runOnIdle { model.start(byteArrayOf()) }
            compose.setContent { Shell(model) }
            val hold = compose.onNodeWithContentDescription(Words.hold.guide)
            hold.assertIsDisplayed()
            compose.onNodeWithText(Words.loader.loading).assertIsDisplayed()
            shadowOf(Looper.getMainLooper()).idleFor(45, TimeUnit.SECONDS)
            compose.onNodeWithText("Not finished").assertIsDisplayed()
            compose.onNodeWithText(Words.loader.loading).assertDoesNotExist()
            hold.assertIsDisplayed().performTouchInput {
                down(center)
                advanceEventTime(Duration.holdConfirm.toLong())
                up()
            }
            shadowOf(Looper.getMainLooper()).idleFor(6, TimeUnit.SECONDS)
            compose.runOnIdle { assertEquals("no_helpers", model.wall?.receiptStatus) }
            compose.onNodeWithText(Words.loader.loading).assertDoesNotExist()
            compose.onNodeWithText(Words.app.receipt).performClick()
            compose.onNodeWithText("No helper started").assertExists()
            compose.onNodeWithText("Card 1").assertDoesNotExist()
        } finally {
            model.viewModelScope.cancel()
        }
    }

    @Test fun retryReplacesHoldAndALateReceiptClearsIt() {
        var posts = 0
        val lines = fixture("events.ndjson").trim().lines()
        val model = testWorkshop { request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> 200 to fixture("picture.json")
                "grant" -> 200 to "{}"
                "events" -> 200 to if (request.url.queryParameter("after") == "0")
                    lines.take(29).joinToString("\n") else lines.drop(29).joinToString("\n")
                "takeback" -> { posts++; 500 to "{}" }
                else -> 200 to """{"state":"ready"}"""
            }
        }
        try {
            compose.runOnIdle { model.start(byteArrayOf()) }
            compose.setContent { Shell(model) }
            compose.runOnIdle { model.withdraw() }
            compose.onNodeWithText("Not finished").assertExists()
            compose.onNodeWithContentDescription(Words.hold.guide).assertDoesNotExist()
            compose.onNodeWithText("Try again").performClick()
            compose.runOnIdle { assertEquals(2, posts) }
            shadowOf(Looper.getMainLooper()).idleFor(1, TimeUnit.SECONDS)
            compose.onNodeWithText("Try again").assertDoesNotExist()
            compose.onNodeWithText("Not finished").assertDoesNotExist()
            compose.onNodeWithText(Words.app.receipt).assertExists()
        } finally {
            model.viewModelScope.cancel()
        }
    }

    @Test fun holdPostsTakebackWhileTheFirstCardIsStillQueued() {
        var posts = 0
        val queued = fixture("events.ndjson").lines().take(2).joinToString("\n")
        val model = testWorkshop { request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> 200 to fixture("picture.json")
                "grant", "receipt" -> 200 to """{"state":"granting"}"""
                "events" -> 200 to if (request.url.queryParameter("after") == "0") queued else ""
                "takeback" -> {
                    assertEquals("POST", request.method)
                    posts++
                    200 to fixture("takeback.json")
                }
                else -> error("Unexpected route")
            }
        }
        try {
            compose.runOnIdle { model.start(byteArrayOf()) }
            compose.setContent { Shell(model) }
            compose.onNodeWithText(Words.wall.queued).assertExists()
            assertFalse(model.canReadReceipt)
            compose.onNodeWithContentDescription(Words.hold.guide).assertIsDisplayed().performTouchInput {
                down(center)
                advanceEventTime(Duration.holdConfirm.toLong())
                up()
            }
            compose.onNodeWithText(Words.app.receipt).assertExists()
            assertEquals(1, posts)
        } finally {
            model.viewModelScope.cancel()
        }
    }

    @Test fun checkInOnlyWhileTheWorkshopIsVisible() {
        val owner = object : LifecycleOwner {
            override val lifecycle = LifecycleRegistry(this)
        }
        var reads = 0
        val model = testWorkshop { request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> 200 to fixture("picture.json")
                "grant" -> 200 to "{}"
                "events" -> 200 to fixture("events.ndjson")
                "receipt" -> when (++reads) {
                    1 -> 503 to """{"error":"busy","fix":"Wait"}"""
                    5 -> 401 to """{"error":"Invalid session"}"""
                    else -> 200 to fixture("receipt-ready.json")
                }
                else -> 200 to ""
            }
        }
        fun advance(seconds: Long, expected: Int) {
            compose.waitForIdle()
            shadowOf(Looper.getMainLooper()).idleFor(seconds, TimeUnit.SECONDS)
            compose.runOnIdle { assertEquals(expected, reads) }
        }
        try {
            owner.lifecycle.currentState = Lifecycle.State.RESUMED
            compose.setContent {
                CompositionLocalProvider(LocalLifecycleOwner provides owner, LocalReducedMotion provides true) {
                    Shell(model)
                }
            }
            advance(90, 0)
            compose.runOnIdle {
                owner.lifecycle.currentState = Lifecycle.State.CREATED
                model.start(byteArrayOf())
            }
            advance(90, 0)
            val wall = checkNotNull(model.wall)
            compose.runOnIdle { owner.lifecycle.currentState = Lifecycle.State.RESUMED }
            advance(44, 0)
            advance(1, 1)
            assertNull(model.error)
            advance(45, 2)
            assertSame(wall, model.wall)
            assertNull(model.receipt)
            compose.runOnIdle { owner.lifecycle.currentState = Lifecycle.State.CREATED }
            advance(90, 2)
            compose.runOnIdle { owner.lifecycle.currentState = Lifecycle.State.RESUMED }
            advance(45, 3)
            compose.runOnIdle { model.showReceipt() }
            advance(90, 4)
            assertNotNull(model.receipt)
            compose.runOnIdle { model.closeReceipt() }
            advance(45, 5)
            compose.runOnIdle { owner.lifecycle.currentState = Lifecycle.State.CREATED }
            compose.runOnIdle { owner.lifecycle.currentState = Lifecycle.State.RESUMED }
            advance(90, 5)
            compose.onNodeWithText(Words.common.expired).assertIsDisplayed()
            compose.onNodeWithText(Words.common.retry).assertDoesNotExist()
            compose.onNodeWithText(Words.app.receipt).assertDoesNotExist()
            compose.onNodeWithContentDescription(Words.hold.guide).assertDoesNotExist()
            compose.onNodeWithText(Words.common.restart).performClick()
            compose.onNodeWithText(Words.app.title).assertExists()
            compose.onNodeWithText(Words.common.expired).assertDoesNotExist()
        } finally {
            model.viewModelScope.cancel()
        }
    }

    @Test
    fun showsTheTitle() {
        compose.setContent { Shell() }
        compose.onNodeWithText("Say Uncheese").assertIsDisplayed()
    }

    @Test
    fun usesTheSharedTokenColours() {
        val root = File(System.getProperty("uncheese.repoRoot")!!)
        val tokens = File(root, "design/tokens.json").readText()
        fun hex(name: String) =
            Regex("\"$name\"\\s*:\\s*\\{\"hex\"\\s*:\\s*\"#([0-9a-f]{6})\"").find(tokens)!!.groupValues[1]
        assertEquals(hex("paper-eggnog"), "%06x".format(Paper.toArgb() and 0xFFFFFF))
        assertEquals(hex("ink-chimney"), "%06x".format(Ink.toArgb() and 0xFFFFFF))
    }

    @Test
    fun buildWithoutAUrlPointsAtAReservedHost() {
        assertEquals("https://say-uncheese.invalid", BuildConfig.API_BASE_URL)
    }
}
