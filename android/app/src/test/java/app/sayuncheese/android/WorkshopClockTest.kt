package app.sayuncheese.android

import androidx.lifecycle.viewModelScope
import app.sayuncheese.android.api.*
import app.sayuncheese.android.ui.WorkshopModel
import java.util.concurrent.ScheduledThreadPoolExecutor
import kotlinx.coroutines.*
import kotlinx.coroutines.test.*
import okhttp3.*
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.*
import org.junit.Test

// Run intercepted calls inline so the test clock controls the whole request.
internal fun testWorkshop(reply: (Request) -> Pair<Int, String>): WorkshopModel {
    val inline = object : ScheduledThreadPoolExecutor(1) {
        override fun execute(command: Runnable) = command.run()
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
            val model = testWorkshop(reply)
            try {
                check(model)
            } finally {
                model.viewModelScope.cancel()
                runCurrent()
                Dispatchers.resetMain()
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
