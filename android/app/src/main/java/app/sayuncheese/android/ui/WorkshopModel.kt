package app.sayuncheese.android.ui

import androidx.compose.runtime.*
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.sayuncheese.android.BuildConfig
import app.sayuncheese.android.api.*
import app.sayuncheese.android.owner.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

class WorkshopModel(private val api: ApiClient = ApiClient(BuildConfig.API_BASE_URL)) : ViewModel() {
    private val stream = EventStream(api)
    private var reader: Job? = null
    private var settling: Job? = null
    private var posting: Job? = null
    private var awaitingCommit = false
    private var lastReceipt: Receipt? = null
    private var opening: Job? = null
    private var session: Workshop? = null
    private var drawingRoom: Workshop? = null
    private var ownerCursor = 0L
    internal var photoRefused by mutableStateOf(false)
        private set
    internal var checkInTarget by mutableStateOf<Workshop?>(null)
        private set
    // The wall uses the submitted drawing locally. It never fetches an unreleased card.
    internal var drawing: ByteArray? = null
        private set
    internal var verdicts = VerdictAnnouncements()
        private set
    var wall by mutableStateOf<WallState?>(null)
        private set
    var busy by mutableStateOf(false)
        private set
    var error by mutableStateOf<String?>(null)
        private set
    var receipt by mutableStateOf<Receipt?>(null)
        private set
    var streamBroken by mutableStateOf(false)
        private set
    var canReadReceipt by mutableStateOf(false)
        private set
    var stuck by mutableStateOf(false)
        private set

    private fun Exception.expired() = this is ApiError && (status == 401 || status == 403)
    private fun Receipt.acceptsRetry() = state == "ready" || state == "failed"

    private fun expire() {
        // Stop this visit, including any pending grant or retry. Keep the scope for Start over.
        viewModelScope.coroutineContext.cancelChildren()
        checkInTarget = null
        session = null
        drawingRoom = null
        photoRefused = false
        ownerCursor = 0L
        drawing = null
        wall = null
        receipt = null
        lastReceipt = null
        canReadReceipt = false
        stuck = false
        streamBroken = false
        busy = false
        error = Words.common.expired
    }

    internal fun restart() {
        if (error == Words.common.expired) error = null
    }

    private suspend fun attempt(run: suspend () -> Unit) {
        try {
            run()
        } catch (e: CancellationException) {
            throw e
        } catch (_: BrokenEventStream) {
            receipt = null
            streamBroken = true
            error = Words.wall.broken
        } catch (e: ApiError) {
            if (e.expired()) expire() else error = e.fix
        } catch (_: Exception) {
            error = Words.app.offline
        }
    }

    private fun action(run: suspend () -> Unit) {
        if (busy || error == Words.common.expired) return
        busy = true
        error = null
        viewModelScope.launch {
            try {
                attempt(run)
            } finally {
                busy = false
                if (isActive) recoverLateCommit()
            }
        }
    }

    private fun recoverLateCommit() {
        if (!awaitingCommit || busy || wall?.committed != true) return
        awaitingCommit = false
        val workshop = checkInTarget ?: return
        if (!canReadReceipt) action { settle(workshop, wall?.last, null) }
    }

    internal fun cancelOpening() {
        opening?.cancel()
    }

    private suspend fun openWorkshop(): Workshop {
        opening = currentCoroutineContext().job
        try {
            while (true) {
                try {
                    return api.create()
                } catch (e: ApiError) {
                    if (e.status != 503 || e.error != "busy") throw e
                    error = e.fix
                    delay(10_000)
                }
            }
        } finally {
            opening = null
            error = null
        }
    }

    internal fun startPhoto(store: OwnerStore, read: () -> OwnerPhoto) = action {
        if (session != null || drawingRoom != null) return@action
        val token = withContext(Dispatchers.IO) { store.read() }
        if (token == null) {
            error = Words.app.ownerError
            return@action
        }
        val photo = withContext(Dispatchers.IO) { runCatching(read).getOrNull() }
        if (photo == null) {
            error = Words.app.photoError
            return@action
        }
        val workshop = try {
            api.createOwner(token)
        } catch (_: ApiError) {
            error = Words.app.ownerError
            return@action
        }
        val accepted = try {
            api.acceptPhoto(workshop, photo)
        } catch (e: ApiError) {
            if (e.expired()) throw e
            error = if (e.status == 400) Words.app.photoError else Words.app.ownerError
            return@action
        }
        if (accepted) beginVisit(workshop, null) else refusePhoto(workshop)
    }

    private fun refusePhoto(workshop: Workshop) {
        drawingRoom = workshop
        photoRefused = true
        session = null
        checkInTarget = null
        wall = null
        error = null
    }

    internal fun drawInstead() {
        photoRefused = false
    }

    internal val drawingInstead get() = drawingRoom != null

    fun start(png: ByteArray) = action {
        checkInTarget = null
        var workshop = drawingRoom ?: openWorkshop()
        checkInTarget = workshop
        try {
            try {
                api.picture(workshop, png)
            } catch (e: ApiError) {
                // Only a failed model check admits a drawing. Other gates hide /picture.
                if (drawingRoom !== workshop || e.status != 404) throw e
                drawingRoom = null
                checkInTarget = null
                workshop = openWorkshop()
                checkInTarget = workshop
                api.picture(workshop, png)
            }
            beginVisit(workshop, png)
        } finally {
            if (session !== workshop) checkInTarget = null
        }
    }

    private suspend fun beginVisit(workshop: Workshop, png: ByteArray?) {
        reader?.cancelAndJoin()
        drawingRoom = null
        drawing = png
        session = workshop
        checkInTarget = workshop
        ownerCursor = 0L
        verdicts = VerdictAnnouncements()
        lastReceipt = null
        awaitingCommit = false
        canReadReceipt = false
        stuck = false
        wall = WallState()
        // The room accepts a withdrawal while the helpers are starting.
        viewModelScope.launch { attempt { grant(workshop) } }
        if (session === workshop) follow(workshop)
    }

    internal fun retryStart() {
        val workshop = session ?: return
        if (wall != null || error == null) return
        error = null
        if (reader?.isActive != true) follow(workshop)
        viewModelScope.launch { attempt { grant(workshop) } }
    }

    private suspend fun grant(workshop: Workshop) {
        try {
            api.grant(workshop)
        } catch (e: Exception) {
            if (e is CancellationException || e.expired()) throw e
            if (session !== workshop || (wall?.last ?: 0) > ownerCursor) return
            // The upload alone does not let us withdraw. Check for a lost grant reply.
            wall = null
            error = (e as? ApiError)?.fix ?: Words.app.offline
            val room = try {
                api.receipt(workshop)
            } catch (check: Exception) {
                if (check is CancellationException || check.expired()) throw check
                return
            }
            if (room.state == "picture" || room.state == "new") return
        }
        if (session === workshop && wall == null) {
            error = null
            wall = WallState(last = ownerCursor)
        }
    }

    internal fun checkInWhileVisible(workshop: Workshop) = viewModelScope.launch {
        while (isActive) {
            delay(45_000)
            if (checkInTarget !== workshop || receipt != null) break
            if (settling != null) continue
            launch {
                try {
                    val room = api.receipt(workshop)
                    val current = wall
                    if (session === workshop && current != null &&
                        !current.committed && !busy && !canReadReceipt && room.state == "failed") {
                        error = Words.receipt.incomplete
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    // An expired workshop cannot be kept open. Ignore temporary failures.
                    if (e.expired() && checkInTarget === workshop) expire()
                }
            }
        }
    }

    private fun follow(workshop: Workshop) {
        streamBroken = false
        val cursor = wall?.last ?: ownerCursor
        reader = viewModelScope.launch {
            attempt {
                stream.follow(workshop, cursor).collect { entry ->
                    // Admission events precede grant. They cannot confirm a lost grant reply.
                    if (entry.event is Event.Owner) {
                        if (entry.event is Event.PhotoRefused && drawing == null) {
                            refusePhoto(workshop)
                            throw CancellationException()
                        }
                        ownerCursor = entry.seq
                        wall = wall?.reduce(entry)
                        return@collect
                    }
                    if (wall == null) error = null
                    // A late retry event supersedes the receipt we gave back.
                    if (wall?.receiptStatus != null && canReadReceipt && error != null) {
                        receipt = null
                        canReadReceipt = false
                        error = null
                    }
                    wall = (wall ?: WallState(last = ownerCursor)).reduce(entry)
                    stream.progress?.complete(Unit)
                    if (entry.event is Event.Committed) {
                        val post = posting
                        if (post == null) recoverLateCommit()
                        else viewModelScope.launch {
                            if (posting === post && !canReadReceipt) {
                                attempt { settle(workshop, entry.seq, null) }
                                post.cancel()
                            }
                        }
                    }
                    if (entry.event is Event.ReceiptReady) {
                        canReadReceipt = true
                        stuck = false
                        error = null
                        settling?.cancel()
                        posting?.cancel()
                    }
                }
            }
            stream.progress?.cancel()
        }
    }

    fun decide(request: String, allow: Boolean) = action {
        if (wall?.requests?.containsKey(request) != true) return@action
        // There is no denial endpoint. Declining leaves the draft unapproved.
        if (allow && !api.approve(checkNotNull(session), request).approved) {
            error = Words.app.denied
            return@action
        }
        wall = wall?.let { it.copy(requests = it.requests - request) }
    }

    suspend fun card(id: String): ByteArray {
        val workshop = session ?: throw CancellationException()
        return try {
            api.card(workshop, id)
        } catch (e: ApiError) {
            if (!e.expired()) throw e
            if (session === workshop) expire()
            throw CancellationException()
        }
    }

    fun withdraw() = action {
        val workshop = session ?: return@action
        if (wall == null || canReadReceipt) return@action
        if (awaitingCommit) {
            val room = api.receipt(workshop)
            if (room.state == "done") {
                wall = wall?.withReceipt(room)
                canReadReceipt = true
            }
            if (canReadReceipt || wall?.committed == true ||
                (!room.acceptsRetry() && room.state != "granting")) return@action
        }
        postTakeback(workshop)
    }

    private suspend fun postTakeback(workshop: Workshop, previous: Receipt? = null): Boolean {
        awaitingCommit = false
        val cursor = wall?.last
        try {
            // The stream can finish the POST while the caller still needs to read the receipt.
            coroutineScope {
                posting = coroutineContext.job
                try {
                    api.takeback(workshop)
                } finally {
                    posting = null
                }
            }
            settling?.cancel()
            canReadReceipt = true
            return true
        } catch (e: CancellationException) {
            if (currentCoroutineContext().isActive) return canReadReceipt
            throw e
        } catch (e: Exception) {
            if (e.expired()) throw e
            if (wall?.committed != true) {
                awaitingCommit = true
                throw e
            }
            if (!canReadReceipt) {
                if (previous != null && wall?.last == cursor) {
                    error = (e as? ApiError)?.fix ?: Words.app.offline
                }
                val checks = settling
                if (checks != null) checks.join() else settle(workshop, cursor, previous)
            }
            return false
        }
    }

    // A lost response can leave the room working. Keep listening while we check it.
    private suspend fun settle(workshop: Workshop, cursor: Long?, previous: Receipt?) {
        settling = currentCoroutineContext().job
        try {
            while (!canReadReceipt && checkInTarget === workshop) {
                val room = try {
                    if (previous != null && wall?.last == cursor) {
                        withTimeoutOrNull(2_000) { api.receipt(workshop) }
                    } else api.receipt(workshop)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (e.expired()) throw e
                    null
                }
                if (room == null && previous != null && wall?.last == cursor) {
                    canReadReceipt = true
                    receipt = previous
                    return
                }
                if (room?.acceptsRetry() == true) {
                    if ((previous != null || wall?.receiptStatus != null) && wall?.last == cursor) {
                        if (reader?.isActive != true) return
                        val progress = CompletableDeferred<Unit>()
                        stream.progress = progress
                        withTimeoutOrNull(2_500) { progress.await() }
                        if (wall?.last == cursor) {
                            canReadReceipt = true
                            receipt = previous
                            return
                        }
                    }
                    stuck = true
                    error = Words.receipt.incomplete
                    return
                }
                if (room?.state == "done" && room.takeback != null) {
                    error = null
                    canReadReceipt = true
                    wall = wall?.withReceipt(room)
                    return
                }
                delay(2_000)
            }
        } finally {
            stream.progress = null
            settling = null
        }
    }

    fun showReceipt() = action { readReceipt() }

    fun recoverStream() = action {
        if (streamBroken) readReceipt()
    }

    fun retryWall() = action {
        val current = wall ?: return@action
        if (!current.committed || current.complete) return@action
        if (!stuck && current.tiles.values.none { it.word == Words.stamp.not_rebuilt }) return@action
        readReceipt(retry = true)
    }

    fun retry() = action {
        if (!Summary(receipt ?: return@action).retry) return@action
        readReceipt(retry = true)
    }

    private suspend fun readReceipt(retry: Boolean = false) {
        val workshop = checkNotNull(session)
        var result = api.receipt(workshop)
        if (streamBroken) {
            val running = result.state == "taking_back"
            val hasReceipt = result.state == "done" || result.takeback != null || wall?.receiptStatus != null
            if (running || !hasReceipt) {
                stuck = false
                canReadReceipt = false
                follow(workshop)
                // Keep the hold disabled until the running take-back reaches its receipt.
                if (running) reader?.join()
                return
            }
            streamBroken = false
            canReadReceipt = true
        } else if (retry && result.acceptsRetry()) {
            val fromStuck = stuck
            val previous = if (canReadReceipt) lastReceipt else null
            reader?.cancelAndJoin()
            receipt = null
            stuck = false
            canReadReceipt = false
            follow(workshop)
            if (!postTakeback(workshop, previous) || fromStuck) return
            result = api.receipt(workshop)
            if (streamBroken) return
        } else if (retry && stuck && result.state != "done") {
            stuck = false
            settle(workshop, wall?.last, null)
            return
        }
        stuck = false
        if (result.takeback != null) lastReceipt = result
        wall = wall?.withReceipt(result)
        receipt = result
    }

    fun closeReceipt() {
        if (streamBroken) error = Words.wall.broken
        receipt = null
    }
}
