package app.sayuncheese.android.api

import app.sayuncheese.android.owner.OwnerPhoto
import app.sayuncheese.android.owner.OwnerToken
import app.sayuncheese.android.ui.Words
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.serialization.json.JsonObject
import okhttp3.*
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody

class ApiError(val status: Int, val error: String, val fix: String) : IOException(fix)

class ApiClient(baseUrl: String, client: OkHttpClient = OkHttpClient()) {
    private val base = baseUrl.toHttpUrl()
    private val http = client.newBuilder().followRedirects(false)
        .readTimeout(30, TimeUnit.SECONDS).build()
    private val ownerHttp = http.newBuilder().followRedirects(false).followSslRedirects(false).build()

    private fun route(path: String) = Request.Builder().url(base.newBuilder().addPathSegments(path).build())

    private fun privateRoute(w: Workshop, action: String, id: String? = null): Request.Builder {
        val url = base.newBuilder().addPathSegments("v1/workshops").addPathSegment(w.workshopId)
            .addPathSegment(action)
        if (id != null) url.addPathSegment(id)
        return Request.Builder().url(url.build()).header("Authorization", "Bearer " + w.token)
    }

    private fun Request.Builder.postJson(body: String = "{}") =
        post(body.toRequestBody("application/json".toMediaType()))

    suspend fun create() = read<Workshop>(route("v1/workshops").postJson())
    internal suspend fun createOwner(token: OwnerToken): Workshop {
        require(base.isHttps && base.toString() == token.origin && base.encodedPath == "/" &&
            base.query == null && base.fragment == null && base.username.isEmpty() && base.password.isEmpty())
        val request = route("v1/owner/workshops").postJson().header("Authorization", "Bearer " + token.value)
        val workshop = read<Workshop>(request, owner = true)
        require(workshop.token != token.value && workshop.workshopId != token.value)
        require(workshop.workshopId.matches(Regex("[A-Za-z0-9_-]{16,64}")))
        return workshop
    }

    internal suspend fun photo(w: Workshop, photo: OwnerPhoto) =
        read<Picture>(privateRoute(w, "photo").post(photo.bytes.toRequestBody(photo.media.toMediaType())))

    suspend fun health() = read<Health>(route("health"))
    suspend fun status() = read<Status>(route("status.json"))
    suspend fun numbers() = read<Numbers>(route("numbers.json"))
    suspend fun picture(w: Workshop, png: ByteArray) =
        read<Picture>(privateRoute(w, "picture").post(png.toRequestBody("image/png".toMediaType())))
    suspend fun grant(w: Workshop) = read<JsonObject>(privateRoute(w, "grant").postJson())
    suspend fun approve(w: Workshop, request: String) = read<Approval>(
        privateRoute(w, "approve").postJson(json.encodeToString(mapOf("request" to request)))
    )
    suspend fun takeback(w: Workshop) = read<Takeback>(privateRoute(w, "takeback").postJson())
    suspend fun receipt(w: Workshop) = read<Receipt>(privateRoute(w, "receipt"))
    suspend fun card(w: Workshop, id: String) = send(privateRoute(w, "cards", id)) { it.bytes() }

    internal suspend fun events(w: Workshop, after: Long, wait: Int = 20, accept: (String) -> Boolean) {
        val request = privateRoute(w, "events")
        val url = request.build().url.newBuilder().addQueryParameter("after", after.toString())
            .addQueryParameter("wait", wait.toString()).build()
        send(request.url(url)) { body ->
            val source = body.source()
            while (true) {
                val line = source.readUtf8Line() ?: break
                if (!accept(line)) break
            }
        }
    }

    private suspend inline fun <reified T> read(request: Request.Builder, owner: Boolean = false) =
        send(request, owner) { json.decodeFromString<T>(it.string()) }

    private suspend fun <T> send(request: Request.Builder, owner: Boolean = false, read: (ResponseBody) -> T): T =
        suspendCancellableCoroutine { continuation ->
            val call = (if (owner) ownerHttp else http).newCall(request.build())
            continuation.invokeOnCancellation { call.cancel() }
            call.enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) = continuation.resumeWithException(e)

                override fun onResponse(call: Call, response: Response) {
                    continuation.resumeWith(runCatching {
                        response.use {
                            if (owner && it.code in 300..399) {
                                throw ApiError(it.code, "response", Words.app.ownerError)
                            }
                            val body = it.body ?: throw IOException()
                            if (!it.isSuccessful) {
                                val problem = runCatching { json.decodeFromString<Problem>(body.string()) }
                                    .getOrDefault(Problem("response"))
                                throw ApiError(it.code, problem.error, problem.fix)
                            }
                            read(body)
                        }
                    })
                }
            })
        }
}
