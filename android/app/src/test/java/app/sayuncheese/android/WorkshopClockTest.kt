package app.sayuncheese.android

import androidx.lifecycle.viewModelScope
import app.sayuncheese.android.api.*
import app.sayuncheese.android.ui.WorkshopModel
import app.sayuncheese.android.ui.loadPreview
import java.util.concurrent.ScheduledThreadPoolExecutor
import kotlinx.coroutines.*
import kotlinx.coroutines.test.*
import okhttp3.*
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.*
import org.junit.Test

// Run intercepted calls inline so the test clock controls the whole request.
internal fun testWorkshop(
    dispatch: (Runnable) -> Unit = { it.run() },
    reply: (Request) -> Pair<Int, String>,
): WorkshopModel {
    val inline = object : ScheduledThreadPoolExecutor(1) {
        override fun execute(command: Runnable) = dispatch(command)
    }
    val client = OkHttpClient.Builder().dispatcher(Dispatcher(inline)).addInterceptor { chain ->
        val (status, body) = reply(chain.request())
        Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1)
            .code(status).message("").body(body.toResponseBody()).build()
    }.build()
    return WorkshopModel(ApiClient("https://example.invalid", client))
}

@OptIn(ExperimentalCoroutinesApi::class)
class WorkshopClockTest {
    private fun clock(reply: (Request) -> Pair<Int, String>, check: TestScope.(WorkshopModel) -> Unit) =
        runTest {
            Dispatchers.setMain(StandardTestDispatcher(testScheduler))
            val model = testWorkshop(reply = reply)
            try {
                check(model)
            } finally {
                model.viewModelScope.cancel()
                runCurrent()
                Dispatchers.resetMain()
            }
        }

    private val log = fixture("events.ndjson").trim().lines()
    private val committed = log.take(29).joinToString("\n")

    @Test fun lostGrantReplyChecksWhetherTheRoomStarted() {
        for (state in listOf("picture", "granting")) {
            clock({ request ->
                when (request.url.pathSegments.last()) {
                    "workshops" -> 201 to fixture("create.json")
                    "picture" -> 200 to fixture("picture.json")
                    "grant" -> throw java.io.IOException()
                    "events" -> 200 to ""
                    "receipt" -> 200 to """{"state":"$state"}"""
                    else -> error("Unexpected request")
                }
            }) { model ->
                model.start(byteArrayOf())
                runCurrent()
                assertFalse(model.busy)
                if (state == "picture") {
                    assertEquals("Could not reach the workshop. Try again.", model.error)
                    assertNull(model.wall)
                } else {
                    assertNotNull(model.wall)
                    assertNull(model.error)
                }
            }
        }
    }

    @Test fun firstEventEnablesTheHoldWhileTheRetriedGrantIsPending() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        var hold = false
        var pending: Runnable? = null
        val model = testWorkshop(dispatch = {
            if (hold && pending == null) pending = it else it.run()
        }) { request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> 200 to fixture("picture.json")
                "grant" -> 500 to "{}"
                "receipt" -> 200 to """{"state":"picture"}"""
                "events" -> 200 to if (pending == null) "" else log.first()
                else -> error("Unexpected request")
            }
        }
        try {
            model.start(byteArrayOf())
            runCurrent()
            hold = true
            model.retryStart()
            advanceTimeBy(501)
            assertNotNull(pending)
            assertEquals(1L, model.wall?.last)
            assertFalse(model.busy)
            checkNotNull(pending).run()
            runCurrent()
            assertNull(model.error)
        } finally {
            model.viewModelScope.cancel()
            runCurrent()
            Dispatchers.resetMain()
        }
    }

    @Test fun firstEventClearsTheStartErrorEvenIfTheReceiptWasUnreachable() {
        var polls = 0
        clock({ request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> 200 to fixture("picture.json")
                "events" -> 200 to if (++polls == 1) "" else log.first()
                else -> throw java.io.IOException()
            }
        }) { model ->
            model.start(byteArrayOf())
            runCurrent()
            assertNotNull(model.error)
            advanceTimeBy(501)
            assertEquals(1L, model.wall?.last)
            assertNull(model.error)
        }
    }

    @Test fun failedRoomReportsUnfinishedEvenWithQueuedCards() {
        var checked = false
        visit({ request ->
            if (request.url.pathSegments.last() == "events") {
                200 to log.take(if (checked) 3 else 2).joinToString("\n")
            } else {
                checked = true
                200 to """{"state":"failed"}"""
            }
        }) { model ->
            model.checkInWhileVisible(checkNotNull(model.checkInTarget))
            assertEquals(1, model.wall?.tiles?.size)
            advanceTimeBy(45_001)
            assertEquals("Not finished", model.error)
            advanceTimeBy(5_000)
            assertEquals(2, model.wall?.tiles?.size)
            assertEquals("Not finished", model.error)
        }
    }

    @Test fun aSecondHoldChecksForALostReplyBeforePosting() {
        for (state in listOf("taking_back", "done", "granting", "ready", "failed")) {
            val calls = mutableListOf<String>()
            visit({ request ->
                val route = request.url.pathSegments.last()
                if (route == "events") return@visit 200 to log.first()
                calls.add(route)
                if (route == "takeback") throw java.io.IOException()
                200 to if (state == "done") fixture("receipt-done.json") else """{"state":"$state"}"""
            }) { model ->
                model.withdraw()
                runCurrent()
                model.withdraw()
                runCurrent()
                val expected = listOf("takeback", "receipt")
                when (state) {
                    "taking_back" -> assertEquals(expected, calls)
                    "done" -> {
                        assertEquals(expected, calls)
                        assertTrue(model.canReadReceipt)
                        assertTrue(checkNotNull(model.wall).complete)
                    }
                    else -> assertEquals(expected + "takeback", calls)
                }
            }
        }
    }

    @Test fun aLateCommitStartsRecoveryAndRepeatedTapsSendOnlyOnePost() {
        var posts = 0
        var reads = 0
        visit({ request ->
            when (request.url.pathSegments.last()) {
                "events" -> 200 to if (posts == 0) log.take(2).joinToString("\n") else committed
                "takeback" -> {
                    posts++
                    500 to "{}"
                }
                else -> {
                    reads++
                    200 to if (reads == 1) """{"state":"taking_back"}""" else """{"state":"ready"}"""
                }
            }
        }) { model ->
            model.withdraw()
            model.withdraw()
            runCurrent()
            assertEquals(1, posts)
            assertEquals(0, reads)
            assertFalse(model.busy)
            advanceTimeBy(500)
            runCurrent()
            assertTrue(checkNotNull(model.wall).committed)
            assertEquals(1, reads)
            assertNull(model.error)
            model.withdraw()
            model.retryWall()
            advanceTimeBy(2_000)
            runCurrent()
            assertEquals(1, posts)
            assertEquals(2, reads)
            assertEquals("Not finished", model.error)
            assertTrue(model.stuck)
            assertFalse(model.busy)
        }
    }

    @Test fun commitStartsChecksAndReceiptReleasesOnlyItsOwnPost() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val pending = mutableListOf<Runnable>()
        var holdNext = false
        var reads = 0
        var ready = false
        var retryReady = false
        val next = log.last().replaceFirst(Regex(""""seq":\d+"""), """"seq":${events().last().seq + 1}""")
        val model = testWorkshop(dispatch = {
            if (holdNext) {
                holdNext = false
                pending.add(it)
            } else it.run()
        }) { request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> 200 to fixture("picture.json")
                "grant" -> 200 to "{}"
                "events" -> 200 to when {
                    pending.isEmpty() -> log.first()
                    !ready -> committed
                    retryReady -> next
                    pending.size == 2 -> ""
                    else -> log.joinToString("\n").replace("complete", "incomplete")
                }
                "receipt" -> {
                    reads++
                    if (ready && reads == 3) holdNext = true
                    when {
                        reads > 3 -> 200 to fixture("receipt-done.json")
                        ready -> 200 to """{"state":"ready","takeback":"incomplete"}"""
                        else -> 200 to """{"state":"taking_back"}"""
                    }
                }
                "takeback" -> 500 to "{}"
                else -> error("Unexpected request")
            }
        }
        try {
            model.start(byteArrayOf())
            runCurrent()
            holdNext = true
            model.withdraw()
            advanceTimeBy(1_000)
            assertEquals(1, reads)
            assertTrue(model.busy)
            ready = true
            advanceTimeBy(1_000)
            assertTrue(model.canReadReceipt)
            assertFalse(model.busy)
            model.showReceipt()
            runCurrent()
            model.retry()
            runCurrent()
            assertEquals(2, pending.size)
            pending.first().run()
            runCurrent()
            assertTrue(model.busy)
            assertFalse(model.canReadReceipt)
            assertNull(model.error)
            retryReady = true
            advanceTimeBy(1_000)
            assertFalse(model.busy)
            assertEquals("done", model.receipt?.state)
            pending.last().run()
            runCurrent()
            assertNull(model.error)
        } finally {
            model.viewModelScope.cancel()
            runCurrent()
            Dispatchers.resetMain()
        }
    }

    private fun visit(reply: (Request) -> Pair<Int, String>, check: TestScope.(WorkshopModel) -> Unit) =
        clock({ request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "picture" -> 200 to fixture("picture.json")
                "grant" -> 200 to "{}"
                else -> reply(request)
            }
        }) { model ->
            model.start(byteArrayOf())
            runCurrent()
            check(model)
        }

    @Test fun aCompletedVisitIgnoresAnOldCardRetry() {
        for (status in listOf("complete", "already_taken_back")) {
            val finished = log.joinToString("\n").replace("complete", status)
                .replace("card.rebuilt", "card.not_rebuilt")
                .replace("\"replaces\":", "\"reason\":\"failed\",\"replaces\":")
            var reads = 0
            visit({ request ->
                if (request.url.pathSegments.last() == "events") 200 to finished
                else { reads++; 200 to fixture("receipt-done.json") }
            }) { model ->
                assertEquals("Not rebuilt yet", model.wall?.tiles?.get("c2")?.word)
                model.retryWall()
                runCurrent()
                assertEquals(0, reads)
                assertTrue(model.canReadReceipt)
            }
        }
    }

    @Test fun failedPostChecksUntilRetryAndFollowsTheSameRoom() {
        var reads = 0
        var posts = 0
        visit({ request ->
            when (request.url.pathSegments.last()) {
                "events" -> 200 to when {
                    request.url.queryParameter("after") == "0" -> committed
                    posts == 2 -> log.drop(29).joinToString("\n")
                    else -> ""
                }
                "takeback" -> if (++posts == 1) 500 to "{}" else 200 to fixture("takeback.json")
                else -> when (++reads) {
                    1 -> 200 to """{"state":"taking_back"}"""
                    2 -> 503 to "{}"
                    else -> 200 to """{"state":"failed"}"""
                }
            }
        }) { model ->
            model.withdraw()
            runCurrent()
            assertEquals(1, reads)
            advanceTimeBy(2_000)
            assertEquals(1, reads)
            runCurrent()
            assertEquals(2, reads)
            assertNull(model.error)
            advanceTimeBy(2_000)
            runCurrent()
            assertEquals("Not finished", model.error)
            advanceTimeBy(4_000)
            assertEquals(3, reads)
            model.retryWall()
            runCurrent()
            advanceTimeBy(1_000)
            assertEquals(2, posts)
            assertEquals("complete", model.wall?.receiptStatus)
            assertNull(model.error)
            assertTrue(model.canReadReceipt)
        }
    }

    @Test fun anExpiredCheckInStopsTheStreamAndRejectsOldActions() {
        for (status in listOf(401, 403)) {
            var calls = 0
            visit({ request ->
                calls++
                if (request.url.pathSegments.last() == "events") 200 to log.first() else status to "{}"
            }) { model ->
                model.checkInWhileVisible(checkNotNull(model.checkInTarget))
                advanceTimeBy(45_000)
                runCurrent()
                val stopped = calls
                model.withdraw()
                model.showReceipt()
                advanceTimeBy(90_000)
                assertEquals(stopped, calls)
                assertEquals("Session expired", model.error)
                assertNull(model.checkInTarget)
                assertNull(model.wall)
                model.restart()
                model.start(byteArrayOf())
                runCurrent()
                assertNull(model.error)
                assertNotNull(model.wall)
                assertNotNull(model.checkInTarget)
            }
        }
    }

    @Test fun anExpiredPreviewEndsTheVisitWithoutAnotherRead() {
        var reads = 0
        visit({ request ->
            if (request.url.pathSegments.last() == "events") 200 to log.joinToString("\n")
            else { reads++; 403 to "{}" }
        }) { model ->
            launch { loadPreview { model.card("c1") } }
            advanceTimeBy(1_000)
            assertEquals(1, reads)
            assertEquals("Session expired", model.error)
            assertNull(model.checkInTarget)
            assertFalse(model.canReadReceipt)
        }
    }

    @Test fun lostSessionEndsRecovery() {
        for (status in listOf(401, 403)) {
            var reads = 0
            visit({ request ->
                when (request.url.pathSegments.last()) {
                    "events" -> 200 to committed
                    "takeback" -> throw java.io.IOException()
                    else -> {
                        reads++
                        status to """{"error":"session","fix":"Detail"}"""
                    }
                }
            }) { model ->
                model.withdraw()
                advanceTimeBy(10_000)
                assertEquals("Session expired", model.error)
                assertNull(model.checkInTarget)
                assertEquals(1, reads)
            }
        }
    }

    @Test fun aLostRetryReplyLetsTheStreamDeliverItsBacklog() {
        val initial = log.joinToString("\n").replace("complete", "incomplete")
        val time = events().last().time
        val cursor = events().last().seq
        val late = """
            {"seq":${cursor + 1},"name":"card.rebuilt","time":"$time","data":{"replaces":"c2","card":"c20"}}
            {"seq":${cursor + 2},"name":"receipt.ready","time":"$time","data":{"status":"complete"}}
        """.trimIndent()
        var reads = 0
        var failedPoll = false
        visit({ request ->
            when (request.url.pathSegments.last()) {
                "events" -> when {
                    reads == 0 -> 200 to initial
                    reads <= 3 -> 200 to ""
                    !failedPoll -> { failedPoll = true; 503 to "{}" }
                    else -> 200 to late
                }
                "takeback" -> throw java.io.IOException()
                else -> 200 to if (++reads == 3) """{"state":"taking_back"}"""
                    else """{"state":"failed","takeback":"incomplete"}"""
            }
        }) { model ->
            model.showReceipt()
            runCurrent()
            model.retry()
            advanceTimeBy(4_000)
            assertTrue(failedPoll)
            assertNull(model.receipt)
            assertFalse(model.canReadReceipt)
            advanceTimeBy(4_000)
            assertEquals("c20", model.wall?.tiles?.get("c2")?.version)
            assertEquals("complete", model.wall?.receiptStatus)
            assertTrue(model.canReadReceipt)
            assertNull(model.error)
        }
    }

    @Test fun aLateEventKeepsTheFreshReceiptAfterASuccessfulRetry() {
        var posted = false
        var late = false
        val next = log.last().replaceFirst(Regex(""""seq":\d+"""), """"seq":${events().last().seq + 1}""")
        visit({ request ->
            when (request.url.pathSegments.last()) {
                "events" -> 200 to when {
                    !posted -> log.joinToString("\n").replace("complete", "incomplete")
                    late -> next
                    else -> ""
                }
                "takeback" -> { posted = true; 200 to fixture("takeback.json") }
                else -> 200 to if (posted) fixture("receipt-done.json")
                    else """{"state":"ready","takeback":"incomplete"}"""
            }
        }) { model ->
            model.showReceipt()
            runCurrent()
            model.retry()
            runCurrent()
            assertEquals("done", model.receipt?.state)
            late = true
            advanceTimeBy(1_000)
            assertEquals("complete", model.wall?.receiptStatus)
            assertEquals("done", model.receipt?.state)
        }
    }

    @Test fun failedRetryRestoresControlsWithoutWaitingForTheEventRead() {
        var posts = 0
        var late = false
        val cursor = events().last().seq
        val time = events().last().time
        visit({ request ->
            when (request.url.pathSegments.last()) {
                "events" -> 200 to when {
                    posts == 0 -> log.joinToString("\n").replace("complete", "incomplete")
                    late -> """{"seq":${cursor + 1},"name":"receipt.ready","time":"$time","data":{"status":"complete"}}"""
                    else -> log.last()
                }
                "takeback" -> { posts++; throw java.io.IOException() }
                else -> if (posts == 2) throw java.io.IOException()
                    else 200 to """{"state":"ready","takeback":"incomplete"}"""
            }
        }) { model ->
            model.showReceipt()
            runCurrent()
            val earlier = checkNotNull(model.receipt)
            model.retry()
            advanceTimeBy(3_000)
            assertFalse(model.busy)
            assertSame(earlier, model.receipt)
            model.retry()
            runCurrent()
            assertEquals(2, posts)
            advanceTimeBy(3_000)
            assertFalse(model.busy)
            assertSame(earlier, model.receipt)
            late = true
            advanceTimeBy(5_000)
            assertEquals("complete", model.wall?.receiptStatus)
            assertNull(model.receipt)
            assertNull(model.error)
        }
    }

    @Test fun failedRetryWithNoNewEventsKeepsTheEarlierReceipt() {
        var checks = 0
        val previous = fixture("receipt-done.json").replace("complete", "incomplete")
        visit({ request ->
            when (request.url.pathSegments.last()) {
                "events" -> 200 to if (request.url.queryParameter("after") == "0")
                    log.joinToString("\n").replace("complete", "incomplete") else ""
                "takeback" -> 500 to "{}"
                else -> 200 to if (++checks == 1) previous else """{"state":"ready"}"""
            }
        }) { model ->
            model.showReceipt()
            runCurrent()
            val earlier = checkNotNull(model.receipt)
            model.retry()
            runCurrent()
            assertEquals(3, checks)
            assertEquals("Try again", model.error)
            advanceTimeBy(1_000)
            assertFalse(model.busy)
            assertSame(earlier, model.receipt)
            assertTrue(model.canReadReceipt)
        }
    }

    @Test fun busyRetriesOnlyCreationAndUploadsTheOriginalDrawingOnce() {
        val calls = mutableListOf<String>()
        val png = byteArrayOf(1, 2, 3)
        clock({ request ->
            val route = request.url.pathSegments.last()
            calls.add(route)
            when (route) {
                "workshops" -> if (calls.size <= 2) {
                    503 to """{"error":"busy","fix":"Wait ${calls.size}"}"""
                } else 201 to fixture("create.json")
                "picture" -> {
                    val buffer = Buffer()
                    request.body!!.writeTo(buffer)
                    assertArrayEquals(png, buffer.readByteArray())
                    200 to fixture("picture.json")
                }
                "grant" -> 200 to "{}"
                else -> 200 to fixture("events.ndjson")
            }
        }) { model ->
            model.start(png)
            runCurrent()
            for (attempt in 1..2) {
                assertTrue(model.busy)
                assertEquals("Wait $attempt", model.error)
                advanceTimeBy(10_000)
                assertEquals(attempt, calls.size)
                runCurrent()
            }
            assertEquals(listOf("workshops", "workshops", "workshops", "picture", "grant", "events"), calls)
            assertNotNull(model.wall)
            assertFalse(model.busy)
            assertNull(model.error)
        }
    }

    @Test fun eachDrawingGoesToANewWorkshop() {
        val created = fixture("create.json")
        val id = json.decodeFromString<Workshop>(created).workshopId
        var opens = 0
        val uploads = mutableListOf<String>()
        clock({ request ->
            val path = request.url.pathSegments
            when (path.last()) {
                "workshops" -> 201 to created.replace(id, "room${++opens}")
                "picture" -> {
                    uploads.add(path[path.lastIndex - 1])
                    200 to fixture("picture.json")
                }
                "grant" -> 200 to "{}"
                else -> 200 to fixture("events.ndjson")
            }
        }) { model ->
            model.start(byteArrayOf(1))
            runCurrent()
            model.start(byteArrayOf(2))
            runCurrent()
            assertEquals(listOf("room1", "room2"), uploads)
        }
    }

    @Test fun scopeCancellationEndsTheWait() {
        var calls = 0
        clock({
            calls++
            503 to """{"error":"busy","fix":"Wait"}"""
        }) { model ->
            model.start(byteArrayOf())
            runCurrent()
            assertTrue(model.busy)
            model.viewModelScope.cancel()
            advanceTimeBy(30_000)
            assertEquals(1, calls)
            assertFalse(model.busy)
        }
    }

    @Test fun otherErrorsReturnToDrawingWithoutRetry() {
        for ((status, error) in listOf(503 to "other", 409 to "busy")) {
            var calls = 0
            clock({
                calls++
                status to """{"error":"$error","fix":"Try later"}"""
            }) { model ->
                model.start(byteArrayOf())
                advanceTimeBy(30_000)
                assertEquals(1, calls)
                assertEquals("Try later", model.error)
                assertFalse(model.busy)
                assertNull(model.wall)
            }
        }
    }
}
