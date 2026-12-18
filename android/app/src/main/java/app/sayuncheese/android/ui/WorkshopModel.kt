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
    var wall by mutableStateOf<WallState?>(null)
        private set
    var busy by mutableStateOf(false)
        private set
    var error by mutableStateOf<String?>(null)
        private set

    private suspend fun attempt(run: suspend () -> Unit) {
        try {
            run()
        } catch (e: CancellationException) {
            throw e
        } catch (e: ApiError) {
            error = e.fix
        } catch (_: Exception) {
            error = "Could not reach the workshop. Try again."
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
        wall = WallState()
        viewModelScope.launch {
            attempt {
                EventStream(api).follow(workshop).collect { entry ->
                    wall = wall?.reduce(entry)
                }
            }
        }
    }

    fun decide(request: String, allow: Boolean) = action {
        if (wall?.requests?.containsKey(request) != true) return@action
        // There is no denial endpoint. Declining leaves the draft unapproved.
        if (allow && !api.approve(checkNotNull(session), request).approved) {
            error = "The workshop did not approve this request."
            return@action
        }
        wall = wall?.let { it.copy(requests = it.requests - request) }
    }

    suspend fun card(id: String) = api.card(checkNotNull(session), id)
}
