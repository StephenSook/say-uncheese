package app.sayuncheese.android

import app.sayuncheese.android.api.*
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.*
import org.junit.Test

internal fun fixture(file: String) =
    checkNotNull(ApiClientTest::class.java.getResource("/fixtures/$file")).readText()

internal fun events() = fixture("events.ndjson").trim().lines().map(::decodeEvent)

class ApiClientTest {
    @Test fun decodeFixtures() {
        val workshop = Json.decodeFromString<Workshop>(fixture("create.json"))
        assertTrue(workshop.workshopId.isNotBlank() && workshop.token.isNotBlank())
        assertFalse(workshop.toString().contains(workshop.token))
        assertTrue(Json.decodeFromString<Health>(fixture("health.json")).ok)
        assertTrue(Json.decodeFromString<Approval>(fixture("approve.json")).approved)
        assertTrue(Json.decodeFromString<Picture>(fixture("picture.json")).assetId.isNotBlank())
        assertEquals(1, Json.decodeFromString<Status>(fixture("status.json")).workshopsOpen)
        assertEquals(Numbers(6, 1, 1), Json.decodeFromString<Numbers>(fixture("numbers.json")))
        assertEquals(Takeback(2, "complete"), Json.decodeFromString<Takeback>(fixture("takeback.json")))
        assertEquals("ready", Json.decodeFromString<Receipt>(fixture("receipt-ready.json")).state)
        val receipt = Json.decodeFromString<Receipt>(fixture("receipt-done.json"))
        assertEquals("already_sent", receipt.cards.first().state)
        assertEquals(5, receipt.rows.size)
        assertEquals("wrong_state", Json.decodeFromString<Problem>(fixture("error-409.json")).error)
        val expected = fixture("events.ndjson").trim().lines().map {
            Json.parseToJsonElement(it).jsonObject.getValue("name").jsonPrimitive.content
        }
        assertEquals(expected, events().map { it.name })
        assertTrue(events().none { it.event is Event.Unknown })
        val other = fixture("events.ndjson").lineSequence().first().replace("workshop.ready", "later")
        assertEquals(Event.Unknown("later"), decodeEvent(other).event)
    }

    @Test fun resumeAfterDropAndGap() = runBlocking {
        val lines = fixture("events.ndjson").trim().lines()
        for (extra in listOf("", lines[11], "{")) {
            val cursors = mutableListOf<String?>()
            val client = OkHttpClient.Builder().addInterceptor { chain ->
                cursors.add(chain.request().url.queryParameter("after"))
                val response = when (cursors.size) {
                    1 -> lines.take(10) + extra
                    2 -> lines.drop(9) + lines.first()
                    else -> error("Read past the receipt")
                }
                Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1)
                    .code(200).message("OK").body(response.joinToString("\n").toResponseBody()).build()
            }.build()
            val api = ApiClient("https://example.invalid", client)
            val workshop = Json.decodeFromString<Workshop>(fixture("create.json"))
            val received = withTimeout(5000) { EventStream(api).follow(workshop).toList() }
            assertEquals(listOf("0", "10"), cursors)
            assertEquals(events(), received)
        }
    }

    @Test fun conflictFields() = runBlocking {
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1)
                .code(409).message("Conflict").body(fixture("error-409.json").toResponseBody()).build()
        }.build()
        try {
            ApiClient("https://example.invalid", client).create()
            fail("Expected a conflict")
        } catch (e: ApiError) {
            assertEquals(409, e.status)
            assertEquals("wrong_state", e.error)
            assertEquals("Complete the previous workshop step first.", e.fix)
        }
    }
}

class WorkshopHttpTest {
    @Test fun routesAndConflict() = runBlocking {
        MockWebServer().use { server ->
            fun reply(file: String, code: Int = 200) =
                server.enqueue(MockResponse().setResponseCode(code).setBody(fixture(file)))
            val api = ApiClient(server.url("/").toString())
            reply("create.json", 201)
            val w = api.create()
            reply("health.json")
            api.health()
            reply("status.json")
            api.status()
            reply("numbers.json")
            api.numbers()
            for (path in listOf("/v1/workshops", "/health", "/status.json", "/numbers.json")) {
                val request = server.takeRequest()
                assertEquals(path, request.path)
                assertNull(request.getHeader("Authorization"))
            }
            fun privateRequest(path: String) = server.takeRequest().also {
                assertTrue(it.getHeader("Authorization") == "Bearer " + w.token)
                assertEquals("/v1/workshops/" + w.workshopId + "/" + path, it.path)
            }
            reply("picture.json")
            val bytes = byteArrayOf(1, 2, 3)
            api.picture(w, bytes)
            val upload = privateRequest("picture")
            assertEquals("image/png", upload.getHeader("Content-Type"))
            assertTrue(bytes.contentEquals(upload.body.readByteArray()))
            server.enqueue(MockResponse().setBody("{}"))
            api.grant(w)
            privateRequest("grant")
            reply("approve.json")
            api.approve(w, "draft")
            assertEquals("""{"request":"draft"}""", privateRequest("approve").body.readUtf8())
            reply("takeback.json")
            api.takeback(w)
            privateRequest("takeback")
            reply("receipt-done.json")
            api.receipt(w)
            privateRequest("receipt")
            server.enqueue(MockResponse().setBody("card"))
            api.card(w, "c1")
            privateRequest("cards/c1")
            val lines = fixture("events.ndjson").trim().lines()
            server.enqueue(MockResponse().setBody(lines.take(10).joinToString("\n") + "\n")
                .setHeader("Content-Length", fixture("events.ndjson").length)
                .setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.DISCONNECT_AT_END))
            server.enqueue(MockResponse().setBody(lines.drop(9).joinToString("\n")))
            assertEquals(events(), withTimeout(5000) { EventStream(api).follow(w).toList() })
            privateRequest("events?after=0&wait=20")
            privateRequest("events?after=10&wait=20")
            reply("error-409.json", 409)
            try {
                api.takeback(w)
                fail("Expected a conflict")
            } catch (e: ApiError) {
                assertEquals(409, e.status)
                assertEquals("wrong_state", e.error)
                assertEquals("Complete the previous workshop step first.", e.fix)
            }
        }
    }
}
