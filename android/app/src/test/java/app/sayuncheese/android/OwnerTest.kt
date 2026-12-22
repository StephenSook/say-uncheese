package app.sayuncheese.android

import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.activity.result.*
import androidx.activity.result.contract.ActivityResultContract
import androidx.activity.result.contract.ActivityResultContracts.PickVisualMedia
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.core.app.ActivityOptionsCompat
import androidx.lifecycle.viewModelScope
import app.sayuncheese.android.api.*
import app.sayuncheese.android.owner.*
import app.sayuncheese.android.ui.*
import java.io.File
import java.io.IOException
import java.util.UUID
import javax.crypto.KeyGenerator
import javax.crypto.spec.SecretKeySpec
import kotlin.coroutines.ContinuationInterceptor
import kotlinx.coroutines.*
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import okhttp3.*
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.internal.connection.RealCall
import okhttp3.internal.http.RetryAndFollowUpInterceptor
import okio.Buffer
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

private val origin = "https://example.invalid/"
private val time = events().first().time
private fun entry(seq: Int, name: String, data: String) =
    """{"seq":$seq,"name":"$name","time":"$time","data":$data}"""
private val started = entry(1, "owner.started", "{}")
private val checked = entry(2, "owner.model_check", """{"passed":false,"model":"scripted","elapsed_ms":0}""")
private val refused = entry(3, "owner.photo_refused", """{"reason":"model_check"}""")
private val accepted = entry(3, "owner.photo_accepted", """{"width":29,"height":43}""")

@OptIn(ExperimentalCoroutinesApi::class)
class OwnerTest {
    @get:Rule val folder = TemporaryFolder()
    private val key = KeyGenerator.getInstance("AES").generateKey()
    private val secret = UUID.randomUUID().toString()
    private fun store() = OwnerStore(File(folder.root, "private"), origin) { key }

    @Test fun encryptedFileSurvivesReopenButFailsClosedOnTampering() {
        val file = File(folder.root, "private")
        assertNull(store().read())
        assertFalse(store().save("bad\nheader"))
        assertTrue(store().save(secret))
        assertTrue(store().read()?.value == secret)
        assertFalse(file.readBytes().toString(Charsets.ISO_8859_1).contains(secret))
        assertNull(OwnerStore(file, "https://else.invalid/") { key }.read())
        file.appendBytes(byteArrayOf(1))
        assertNull(store().read())
        assertTrue(store().save(secret))
        store().forget()
        assertNull(store().read())
        val source = File(System.getProperty("uncheese.repoRoot")!!,
            "android/app/src/main/java/app/sayuncheese/android/owner")
        val files = source.walkTopDown().filter { it.extension == "kt" }.map { it.readText() }.toList()
        assertTrue(files.any { it.contains("AndroidKeyStore") })
        assertFalse(files.any { it.contains("SharedPreferences") || it.contains("getPreferences(") })
    }

    @Test fun consecutiveSavesUseDifferentIvs() {
        val file = File(folder.root, "private")
        val storage = store()
        fun saveAndReadIv(): ByteArray {
            assertTrue(storage.save(secret))
            assertTrue(storage.read()?.value == secret)
            return file.readBytes().copyOfRange(0, 12)
        }
        val first = saveAndReadIv()
        assertFalse(first.contentEquals(saveAndReadIv()))
    }

    @Test fun cipherFailurePreservesTheStoredTokenAndLeavesNoTempFile() {
        val file = File(folder.root, "private")
        assertTrue(store().save(secret))
        // An invalid AES key length makes Cipher.init throw.
        val broken = OwnerStore(file, origin) { SecretKeySpec(byteArrayOf(1), "AES") }
        assertFalse(broken.save("replacement"))
        assertTrue(store().read()?.value == secret)
        assertEquals(listOf(file), folder.root.listFiles()?.toList())
    }

    @Test fun forgettingDeletesTheStoredFile() {
        val file = File(folder.root, "private")
        assertTrue(store().save(secret))
        assertTrue(file.isFile)
        assertTrue(store().forget())
        assertFalse(file.exists())
        assertNull(store().read())
    }

    @Test fun ownerEventsAreKnown() {
        val telegram = entry(4, "owner.telegram", """{"state":"channel_busy"}""")
        for (line in listOf(started, checked, refused, accepted, telegram)) {
            assertTrue(decodeEvent(line).event is Event.Owner)
        }
    }

    @Test fun telegramKeepsTheReportedFields() {
        fun telegram(data: String) = decodeEvent(entry(4, "owner.telegram", data)).event
        assertEquals(Event.Telegram("channel_off", reason = "disabled"),
            telegram("""{"state":"channel_off","reason":"disabled"}"""))
        assertEquals(Event.Telegram("transport_accepted", deliveryUnconfirmed = true),
            telegram("""{"state":"transport_accepted","delivery_unconfirmed":true}"""))
        assertEquals(Event.Telegram("send_failed", error = "TimeoutError"),
            telegram("""{"state":"send_failed","error":"TimeoutError"}"""))
    }

    @Test fun telegramAfterFailedGrantKeepsRetry() =
        failedGrant(entry(4, "owner.telegram", """{"state":"channel_off","reason":"disabled"}"""))

    @Test fun unknownOwnerEventAfterFailedGrantKeepsRetry() =
        failedGrant(entry(4, "owner.future", "{}"))

    @Test fun visitorReadyAfterFailedGrantStillOpensWall() = failedGrant(null)

    private fun failedGrant(ownerEvent: String?) = runTest {
        val backlog = if (ownerEvent == null) fixture("events.ndjson").lineSequence().first()
            else listOf(started, checked.replace("false", "true"), accepted, ownerEvent).joinToString("\n")
        var grants = 0
        var polls = 0
        var receipts = 0
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val model = testWorkshop { request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "photo", "picture" -> 200 to fixture("picture.json")
                "grant" -> if (++grants == 1) 500 to "{}" else 200 to "{}"
                "receipt" -> {
                    receipts++
                    200 to """{"state":"picture"}"""
                }
                "events" -> 200 to if (++polls == 2) backlog else ""
                else -> error("Unexpected request")
            }
        }
        try {
            if (ownerEvent == null) {
                model.start(byteArrayOf(1))
            } else {
                val storage = store()
                assertTrue(storage.save(secret))
                model.startPhoto(storage) { OwnerPhoto("image/png", byteArrayOf(1)) }
            }
            model.viewModelScope.coroutineContext.job.children.single().join()
            runCurrent()
            assertEquals(1, receipts)
            assertNull(model.wall)
            val failure = checkNotNull(model.error)
            advanceTimeBy(501)
            assertEquals(2, polls)
            if (ownerEvent == null) {
                assertNull(model.error)
                assertEquals(1L, model.wall?.last)
                assertEquals(1, grants)
            } else {
                assertEquals(failure, model.error)
                assertNull(model.wall)
                model.retryStart()
                runCurrent()
                assertEquals(2, grants)
                assertNull(model.error)
                assertEquals(4L, model.wall?.last)
            }
        } finally {
            model.viewModelScope.cancel()
            runCurrent()
            Dispatchers.resetMain()
        }
    }

    @Test fun ownerEventsAdvanceTheCursorWithoutCreatingCards() {
        val log = listOf(started, checked, refused, accepted).map(::decodeEvent)
        assertEquals(listOf(Event.OwnerStarted, Event.ModelCheck(false, "scripted", 0),
            Event.PhotoRefused("model_check"), Event.PhotoAccepted(29, 43)), log.map { it.event })
        val wall = log.take(3).fold(WallState(), WallState::reduce)
        assertEquals(3L, wall.last)
        assertTrue(wall.tiles.isEmpty())
    }

    @Test fun ownerBearerOnlyOpensTheExactWorkshopPath() = runBlocking {
        val secret = UUID.randomUUID().toString()
        val calls = mutableListOf<Request>()
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            val request = chain.request()
            calls.add(request)
            val body = when (request.url.pathSegments.last()) {
                "workshops" -> fixture("create.json")
                "photo" -> fixture("picture.json")
                "health" -> fixture("health.json")
                else -> "{}"
            }
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1)
                .code(if (request.url.encodedPath.endsWith("workshops")) 201 else 200)
                .message("").body(body.toResponseBody()).build()
        }.build()
        val api = ApiClient(origin, client)
        val token = OwnerToken(origin, secret)
        assertFalse(token.toString().contains(secret))
        for (base in listOf("https://else.invalid/", "https://example.invalid:444/", "http://example.invalid/",
            origin + "other/", origin + "?redirect=1")) {
            assertTrue(runCatching { ApiClient(base, client).createOwner(token) }.isFailure)
        }
        assertTrue(calls.isEmpty())
        val w = api.createOwner(token)
        val bytes = byteArrayOf(1, 2, 3)
        api.photo(w, OwnerPhoto("image/jpeg", bytes))
        api.grant(w)
        api.create()
        api.health()
        assertEquals(listOf("/v1/owner/workshops", "/v1/workshops/${w.workshopId}/photo",
            "/v1/workshops/${w.workshopId}/grant", "/v1/workshops", "/health"), calls.map { it.url.encodedPath })
        assertTrue(calls.map { it.header("Authorization") } ==
            listOf("Bearer $secret", "Bearer ${w.token}", "Bearer ${w.token}", null, null))
        assertEquals("POST", calls.first().method)
        assertEquals("{}", Buffer().also { calls.first().body!!.writeTo(it) }.readUtf8())
        assertEquals("image/jpeg", calls[1].body!!.contentType().toString())
        assertArrayEquals(bytes, Buffer().also { calls[1].body!!.writeTo(it) }.readByteArray())
    }

    @Test fun ownerRejects307() = rejectOwnerRedirect(307)

    @Test fun ownerRejects302() = rejectOwnerRedirect(302)

    private fun rejectOwnerRedirect(code: Int) = runBlocking {
        val requests = mutableListOf<Request>()
        lateinit var policy: OkHttpClient
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            // Put OkHttp's redirect handler before the fake server so it sees the response.
            policy = (chain.call() as RealCall).client
            RetryAndFollowUpInterceptor(policy).intercept(chain)
        }.addInterceptor { chain ->
            requests.add(chain.request())
            val response = Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1).message("")
            if (requests.size == 1) {
                response.code(code).header("Location", origin + "other")
                    .body("""{"error":"private detail","fix":"$secret"}""".toResponseBody()).build()
            } else {
                response.code(201).body(fixture("create.json").toResponseBody()).build()
            }
        }.build()
        val failure = runCatching {
            ApiClient(origin, client).createOwner(OwnerToken(origin, secret))
        }.exceptionOrNull()
        assertEquals(1, requests.size)
        assertEquals("POST", requests.single().method)
        assertEquals("/v1/owner/workshops", requests.single().url.encodedPath)
        assertTrue(requests.map { it.header("Authorization") } == listOf("Bearer $secret"))
        assertTrue(failure is ApiError)
        assertEquals(code, (failure as ApiError).status)
        assertFalse(failure.error.contains("private detail"))
        assertTrue(failure.fix == Words.app.ownerError)
        assertFalse(policy.followRedirects)
        assertFalse(policy.followSslRedirects)
    }

    @Test fun neverReuseAnEchoedOwnerTokenInTheWorkshopUrl() = runBlocking {
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1)
                .code(201).message("").body("""{"token":"room","workshop_id":"$secret"}""".toResponseBody()).build()
        }.build()
        val token = OwnerToken(origin, secret)
        assertTrue(runCatching { ApiClient(origin, client).createOwner(token) }.isFailure)
    }

    private fun visit(response: Pair<Int, String>?, log: String, fallback: Boolean = false) = runBlocking {
        val calls = mutableListOf<Request>()
        val id = json.decodeFromString<Workshop>(fixture("create.json")).workshopId
        val visitor = "visitor_12345678"
        Dispatchers.setMain(coroutineContext[ContinuationInterceptor] as CoroutineDispatcher)
        val model = testWorkshop { request ->
            calls.add(request)
            when (request.url.encodedPath) {
                "/v1/owner/workshops" -> 201 to fixture("create.json")
                "/v1/workshops/$id/photo" -> response ?: throw IOException()
                "/v1/workshops/$id/picture" -> if (fallback) 404 to "{}" else 200 to fixture("picture.json")
                "/v1/workshops" -> 201 to fixture("create.json").replace(id, visitor)
                "/v1/workshops/$visitor/picture" -> 200 to fixture("picture.json")
                "/v1/workshops/$visitor/events" -> 200 to ""
                "/v1/workshops/$id/events" -> 200 to log
                "/v1/workshops/$id/grant", "/v1/workshops/$visitor/grant" -> 200 to "{}"
                else -> error("Unexpected request")
            }
        }
        try {
            val storage = store()
            assertTrue(storage.save(secret))
            var reads = 0
            model.startPhoto(storage) { reads++; OwnerPhoto("image/png", byteArrayOf(1)) }
            withTimeout(5000) { model.viewModelScope.coroutineContext.job.children.single().join() }
            if (log.contains("owner.photo_refused")) {
                assertTrue(model.photoRefused)
                assertNull(model.wall)
                assertNull(model.error)
                assertFalse(calls.any { it.url.encodedPath.endsWith("/grant") })
                model.drawInstead()
                model.start(byteArrayOf(2))
            }
            withTimeout(5000) {
                if (model.busy) model.viewModelScope.coroutineContext.job.children.single().join()
                yield()
            }
            assertNotNull(model.wall)
            assertEquals(1, calls.count { it.url.encodedPath.endsWith("/grant") })
            val room = if (fallback) visitor else id
            assertEquals(room, model.checkInTarget?.workshopId)
            assertFalse(model.photoRefused)
            assertEquals(1, reads)
            assertEquals(1, calls.count { it.url.encodedPath.endsWith("/photo") })
            assertEquals(1, calls.count { it.header("Authorization") == "Bearer $secret" })
            assertEquals(if (fallback) 2 else 1, calls.count { it.url.encodedPath.endsWith("/workshops") })
            val pictures = calls.filter { it.url.encodedPath.endsWith("/picture") }
            if (log.contains("owner.photo_refused")) {
                assertEquals("/v1/workshops/$id/picture", pictures.first().url.encodedPath)
                for (call in pictures) assertArrayEquals(byteArrayOf(2), Buffer().also { call.body!!.writeTo(it) }.readByteArray())
            } else assertTrue(pictures.isEmpty())
        } finally {
            model.viewModelScope.coroutineContext.job.cancelAndJoin()
            Dispatchers.resetMain()
        }
    }

    @Test fun gateUsesTheSameWorkshop() = visit(
        409 to """{"error":"owner_gate","fix":"private detail"}""", "$started\n$checked\n$refused")

    @Test fun routeGateCanStillMakeADrawingWhenPictureIsHidden() = visit(
        409 to """{"error":"owner_gate","fix":"private detail"}""",
        "$started\n${checked.replace("false", "true")}\n${refused.replace("model_check", "route")}", true)

    @Test fun refusalEventRecoversALostUploadReply() = visit(null, "$started\n$checked\n$refused")

    @Test fun acceptanceUsesTheNormalWall() = visit(200 to fixture("picture.json"),
        "$started\n${checked.replace("false", "true")}\n$accepted")

    @Test fun photoReaderRejectsOtherTypesAndExcessBytes() {
        val bytes = byteArrayOf(1, 2, 3)
        assertArrayEquals(bytes, readPhoto("image/png", bytes.inputStream()).bytes)
        assertTrue(runCatching { readPhoto("image/gif", bytes.inputStream()) }.isFailure)
        assertTrue(runCatching { readPhoto("image/jpeg", ByteArray(8 * 1024 * 1024 + 1).inputStream()) }.isFailure)
    }
}

@RunWith(RobolectricTestRunner::class)
class DeviceOwnerTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val folder = TemporaryFolder()
    private val key = KeyGenerator.getInstance("AES").generateKey()
    private val secret = UUID.randomUUID().toString()
    private fun store() = OwnerStore(File(folder.root, "private"), origin) { key }

    @Test fun noEntryUntilStoredAndOnlyConfirmationLaunchesAnImagePicker() {
        val model = testWorkshop { error("No call before a selection") }
        val launches = mutableListOf<Any?>()
        val registry = object : ActivityResultRegistryOwner {
            override val activityResultRegistry = object : ActivityResultRegistry() {
                override fun <I, O> onLaunch(requestCode: Int, contract: ActivityResultContract<I, O>,
                    input: I, options: ActivityOptionsCompat?) {
                    assertTrue(contract is PickVisualMedia)
                    launches.add(input)
                    dispatchResult(requestCode, null as O?)
                }
            }
        }
        val storage = store()
        compose.setContent {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides registry) {
                VisitStart(model, storage) { secret }
            }
        }
        compose.onNodeWithText(Words.app.usePhoto).assertDoesNotExist()
        compose.onNodeWithText(Words.draw.label).performTouchInput { longClick() }
        compose.onNodeWithText(Words.app.pasteToken).performClick()
        compose.waitUntil { compose.onAllNodesWithText(Words.app.usePhoto).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(secret).assertDoesNotExist()
        compose.onNodeWithText(Words.app.usePhoto).assertIsDisplayed().performClick()
        compose.onNodeWithText(Words.app.consent).assertExists()
        assertTrue(launches.isEmpty())
        compose.onNodeWithText(Words.app.cancel).performClick()
        assertTrue(launches.isEmpty())
        compose.onNodeWithText(Words.app.usePhoto).assertIsDisplayed().performClick()
        compose.onNodeWithText(Words.app.choosePhoto).performClick()
        assertEquals(PickVisualMedia.ImageOnly, (launches.single() as PickVisualMediaRequest).mediaType)
        compose.onNodeWithText(Words.app.usePhoto).assertExists()
        assertNull(model.wall)
        compose.onNodeWithText(Words.draw.label).performTouchInput { longClick() }
        compose.onNodeWithText(Words.app.forgetToken).performClick()
        compose.waitUntil { compose.onAllNodesWithText(Words.draw.label).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(Words.app.usePhoto).assertDoesNotExist()
        assertNull(storage.read())
    }

    @Test fun gateShowsOneLineAndOffersADrawing() {
        val model = testWorkshop { request ->
            when (request.url.pathSegments.last()) {
                "workshops" -> 201 to fixture("create.json")
                "photo" -> 409 to """{"error":"owner_gate","fix":"private detail"}"""
                else -> error("Unexpected request")
            }
        }
        val storage = store()
        assertTrue(storage.save(secret))
        compose.setContent { VisitStart(model, storage) { null } }
        compose.runOnIdle { model.startPhoto(storage) { OwnerPhoto("image/png", byteArrayOf(1)) } }
        compose.waitUntil(5000) {
            compose.onAllNodesWithText(Words.app.photoRefused).fetchSemanticsNodes().isNotEmpty() || !model.busy
        }
        assertTrue(model.error, model.photoRefused)
        compose.onNodeWithText("private detail").assertDoesNotExist()
        compose.onNodeWithText(Words.app.photoRefused).assertExists()
        compose.onNodeWithText(Words.app.drawInstead).performClick()
        compose.onNodeWithText(Words.draw.label).assertExists()
        compose.onNodeWithText(Words.app.usePhoto).assertDoesNotExist()
    }
}
