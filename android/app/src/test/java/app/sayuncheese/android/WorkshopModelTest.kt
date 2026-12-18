package app.sayuncheese.android

import androidx.lifecycle.viewModelScope
import app.sayuncheese.android.api.*
import app.sayuncheese.android.ui.WallState
import app.sayuncheese.android.ui.Words
import app.sayuncheese.android.ui.WorkshopModel
import kotlin.coroutines.ContinuationInterceptor
import kotlinx.coroutines.*
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import okhttp3.*
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class WorkshopModelTest {
    private fun workshop(reply: (Request) -> String, check: suspend WorkshopModel.() -> Unit) = runBlocking {
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            val request = chain.request()
            val body = when (request.url.pathSegments.last()) {
                "workshops" -> fixture("create.json")
                "picture" -> fixture("picture.json")
                "grant" -> "{}"
                else -> reply(request)
            }
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1)
                .code(200).message("OK").body(body.toResponseBody()).build()
        }.build()
        Dispatchers.setMain(coroutineContext[ContinuationInterceptor] as CoroutineDispatcher)
        val model = WorkshopModel(ApiClient("https://example.invalid", client))
        try {
            model.start(byteArrayOf())
            model.settle()
            model.check()
        } finally {
            model.viewModelScope.cancel()
            Dispatchers.resetMain()
        }
    }

    private suspend fun WorkshopModel.settle() = withTimeout(5000) {
        // Starting a workshop launches a separate event reader.
        repeat(2) { viewModelScope.coroutineContext.job.children.toList().joinAll() }
    }

    private val failedEvents = fixture("events.ndjson")
        .replace("download.cut", "download.not_cut")
        .replace("card.rebuilt", "card.not_rebuilt")
        .replace("\"replaces\":", "\"reason\":\"pending\",\"replaces\":")
        .replace("complete", "incomplete")

    private val cursor = events().last().seq
    private val retryEvents = fixture("events.ndjson").trim().lines()
        .dropWhile { !it.contains("policy.loaded") }
        .filterNot { it.contains("fetch.denied") || it.contains("regrant.refused") }
        .mapIndexed { index, line ->
            line.replaceFirst(Regex(""""seq":\d+"""), """"seq":${cursor + index + 1}""")
                .replace("helper-1", "helper-2")
        }.joinToString("\n")

    private fun checkLatest(model: WorkshopModel) {
        val state = checkNotNull(model.wall)
        assertEquals("complete", state.receiptStatus)
        assertNull(state.stamps["helper-1"])
        assertEquals(Words.stamp.cut, state.stamps.getValue("helper-2")["download"])
        assertEquals("c9", state.tiles.getValue("c2").version)
        assertEquals(Words.stamp.sent, state.tiles.getValue("c1").word)
    }

    @Test fun replayDrainsEveryAttemptInTheResponse() {
        workshop({ failedEvents.trimEnd() + "\n" + retryEvents }) { checkLatest(this) }
    }

    @Test fun onlyTheFirstHelperFactClearsAllPriorFacts() {
        val before = failedEvents.trim().lines().map(::decodeEvent).fold(WallState(), WallState::reduce)
        assertEquals(Words.stamp.not_cut, before.stamps.getValue("helper-1")["download"])
        val next = before.reduce(Entry(before.last + 1, "", "", Event.Committed(2)))
        assertEquals(before.stamps, next.stamps)
        for (fact in listOf("policy.loaded", "download.cut", "fetch.denied", "regrant.refused", "card.none_unsent")) {
            val fresh = next.reduce(Entry(next.last + 1, "", "", Event.Helper("helper-2", fact)))
            assertNull(fact, fresh.stamps["helper-1"])
            assertNull(fresh.receiptStatus)
            assertEquals(before.tiles, fresh.tiles)
        }
    }

    private fun verifyRetry(state: String, fromWall: Boolean) {
        val paths = java.util.Collections.synchronizedList(mutableListOf<String>())
        val id = json.decodeFromString<Workshop>(fixture("create.json")).workshopId
        val root = "/v1/workshops/$id"
        var posted = false
        var initialRead = !fromWall
        workshop({ request ->
            paths.add("${request.method} ${request.url.encodedPath}" +
                (request.url.queryParameter("after")?.let { "?after=$it" } ?: ""))
            when (request.url.pathSegments.last()) {
                "events" -> if (posted) retryEvents else failedEvents
                "takeback" -> {
                    posted = true
                    fixture("takeback.json")
                }
                else -> when {
                    initialRead -> {
                        initialRead = false
                        """{"state":"ready","takeback":"incomplete"}"""
                    }
                    posted || state == "done" -> fixture("receipt-done.json")
                    else -> """{"state":"$state","takeback":"incomplete"}"""
                }
            }
        }) {
            assertEquals(cursor, wall?.last)
            assertEquals(Words.stamp.not_cut, wall?.stamps?.get("helper-1")?.get("download"))
            if (!fromWall) {
                showReceipt()
                settle()
            }
            paths.clear()
            if (fromWall) retryWall() else retry()
            settle()
            assertNull(error)
            val read = "GET $root/receipt"
            if (state == "ready" || state == "failed") {
                assertEquals(listOf(read, "POST $root/takeback"), paths.take(2))
                assertEquals(listOf(read, "GET $root/events?after=$cursor").sorted(), paths.drop(2).sorted())
                checkLatest(this)
                assertEquals("done", receipt?.state)
            } else {
                assertEquals(listOf(read), paths)
                assertEquals(state, receipt?.state)
            }
        }
    }

    @Test fun brokenStreamStopsAfterThreeReconnectsAndRetryReadsOnlyTheReceipt() {
        val calls = mutableListOf<String>()
        val first = fixture("events.ndjson").lineSequence().first()
        workshop({ request ->
            val route = request.url.pathSegments.last()
            calls.add("${request.method} $route" + (request.url.queryParameter("after")?.let { " $it" } ?: ""))
            when {
                route == "receipt" -> fixture("receipt-done.json")
                calls.size == 1 -> first + "\n{"
                else -> "{"
            }
        }) {
            assertEquals(listOf("GET events 0", "GET events 1", "GET events 1", "GET events 1"), calls)
            assertEquals(1L, wall?.last)
            assertTrue(streamBroken)
            assertEquals(Words.wall.broken, error)
            calls.clear()
            showReceipt()
            settle()
            assertEquals(listOf("GET receipt"), calls)
            assertEquals("done", receipt?.state)
            assertEquals("complete", receipt?.takeback)
            assertEquals(1L, wall?.last)
        }
    }

    @Test fun aBrokenRetryStreamOffersReceiptRecoveryEvenWithAReceiptOpen() {
        var posted = false
        workshop({ request ->
            when (request.url.pathSegments.last()) {
                "events" -> if (posted) "{" else failedEvents
                "takeback" -> {
                    posted = true
                    fixture("takeback.json")
                }
                else -> """{"state":"ready","takeback":"incomplete"}"""
            }
        }) {
            showReceipt()
            settle()
            retry()
            settle()
            assertTrue(streamBroken)
            assertNull(receipt)
            assertEquals(Words.wall.broken, error)
        }
    }

    @Test fun wallRetryChecksTheLatestReceipt() {
        for (state in listOf("done", "ready", "failed", "taking_back")) verifyRetry(state, true)
    }

    @Test fun receiptRetryChecksTheLatestReceipt() {
        for (state in listOf("done", "ready", "failed", "taking_back")) verifyRetry(state, false)
    }
}
