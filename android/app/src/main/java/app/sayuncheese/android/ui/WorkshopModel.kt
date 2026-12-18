package app.sayuncheese.android.ui

import androidx.compose.runtime.*
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.sayuncheese.android.BuildConfig
import app.sayuncheese.android.api.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

class WorkshopModel : ViewModel() {
    private val api = ApiClient(BuildConfig.API_BASE_URL)
    private var session: Workshop? = null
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
    var canReadReceipt by mutableStateOf(false)
        private set

    private suspend fun attempt(run: suspend () -> Unit) {
        try {
            run()
        } catch (e: CancellationException) {
            throw e
        } catch (e: ApiError) {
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

    fun start(png: ByteArray) = action {
        val workshop = api.create()
        api.picture(workshop, png)
        api.grant(workshop)
        session = workshop
        verdicts = VerdictAnnouncements()
        wall = WallState()
        viewModelScope.launch {
            attempt {
                EventStream(api).follow(workshop).collect { entry ->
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
        api.takeback(checkNotNull(session))
        readReceipt()
    }

    fun retry() = action {
        if (!Summary(receipt ?: return@action).retry) return@action
        api.takeback(checkNotNull(session))
        readReceipt()
    }

    private suspend fun readReceipt() {
        val result = api.receipt(checkNotNull(session))
        wall = wall?.withReceipt(result)
        receipt = result
    }

    fun closeReceipt() {
        receipt = null
    }
}
