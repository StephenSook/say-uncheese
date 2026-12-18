package app.sayuncheese.android.api

import java.io.IOException
import kotlinx.coroutines.channels.trySendBlocking
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.isActive

class EventStream(private val api: ApiClient) {
    fun follow(workshop: Workshop, after: Long = 0) = channelFlow<Entry> {
        var last = after
        var pause = 500L
        var finished = false
        while (isActive && !finished) {
            try {
                api.events(workshop, last) { line ->
                    val entry = runCatching { decodeEvent(line) }.getOrNull() ?: return@events false
                    if (entry.seq <= last) return@events true
                    if (entry.seq != last + 1 || !trySendBlocking(entry).isSuccess) return@events false
                    last = entry.seq
                    pause = 500L
                    finished = entry.event is Event.ReceiptReady
                    // A replay can contain several attempts in the same response.
                    true
                }
            } catch (error: ApiError) {
                if (error.status < 500) throw error
            } catch (_: IOException) {
                // Reconnect from the last complete line, discarding a torn tail.
            }
            if (!finished) {
                delay(pause)
                pause = minOf(pause * 2, 5000L)
            }
        }
    }
}
