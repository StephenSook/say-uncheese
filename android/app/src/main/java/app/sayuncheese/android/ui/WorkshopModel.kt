package app.sayuncheese.android.ui

import androidx.compose.runtime.*
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.sayuncheese.android.BuildConfig
import app.sayuncheese.android.api.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.job
import kotlinx.coroutines.launch

class WorkshopModel(private val api: ApiClient = ApiClient(BuildConfig.API_BASE_URL)) : ViewModel() {
    private var reader: Job? = null
    private var opening: Job? = null
    private var session: Workshop? = null
    internal var checkInTarget by mutableStateOf<Workshop?>(null)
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
            if (e.status == 401) checkInTarget = null
            error = e.fix
        } catch (_: Exception) {
            error = Words.app.offline
        }
    }

    private fun action(run: suspend () -> Unit) {
        if (busy) return
        busy = true
        error = null
        viewModelScope.launch {
            try {
                attempt(run)
            } finally {
                busy = false
            }
        }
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

    fun start(png: ByteArray) = action {
        checkInTarget = null
        val workshop = openWorkshop()
        checkInTarget = workshop
        try {
            api.picture(workshop, png)
            api.grant(workshop)
            session = workshop
        } finally {
            if (session !== workshop) checkInTarget = null
        }
        verdicts = VerdictAnnouncements()
        wall = WallState()
        follow(workshop)
    }

    internal fun checkInWhileVisible(workshop: Workshop) = viewModelScope.launch {
        while (isActive) {
            delay(45_000)
            if (checkInTarget !== workshop || receipt != null) break
            launch {
                try {
                    api.receipt(workshop)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    // An expired workshop cannot be kept open. Ignore temporary failures.
                    if (e is ApiError && e.status == 401 && checkInTarget === workshop) checkInTarget = null
                }
            }
        }
    }

    private fun follow(workshop: Workshop) {
        streamBroken = false
        val cursor = checkNotNull(wall).last
        reader = viewModelScope.launch {
            attempt {
                EventStream(api).follow(workshop, cursor).collect { entry ->
                    wall = wall?.reduce(entry)
                    if (entry.event is Event.ReceiptReady) canReadReceipt = true
                }
            }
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

    suspend fun card(id: String) = api.card(checkNotNull(session), id)

    fun withdraw() = action {
        api.takeback(checkNotNull(session))
        canReadReceipt = true
    }

    fun showReceipt() = action { readReceipt() }

    fun retryWall() = action {
        val current = wall ?: return@action
        if (!current.committed || current.tiles.values.none { it.word == Words.stamp.not_rebuilt }) return@action
        readReceipt(retry = true)
    }

    fun retry() = action {
        if (!Summary(receipt ?: return@action).retry) return@action
        readReceipt(retry = true)
    }

    private suspend fun readReceipt(retry: Boolean = false) {
        val workshop = checkNotNull(session)
        var result = api.receipt(workshop)
        if (retry && (result.state == "ready" || result.state == "failed")) {
            reader?.cancelAndJoin()
            api.takeback(workshop)
            follow(workshop)
            result = api.receipt(workshop)
            if (streamBroken) return
        }
        wall = wall?.withReceipt(result)
        receipt = result
    }

    fun closeReceipt() {
        if (streamBroken) error = Words.wall.broken
        receipt = null
    }
}
