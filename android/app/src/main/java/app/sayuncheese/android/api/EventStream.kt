package app.sayuncheese.android.api

import java.io.IOException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.channels.trySendBlocking
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.isActive

internal class BrokenEventStream : Exception()
private const val maxReconnects = 3

class EventStream(private val api: ApiClient) {
    internal var progress: CompletableDeferred<Unit>? = null

    fun follow(workshop: Workshop, after: Long = 0) = channelFlow<Entry> {
        var last = after
        var pause = 500L
        var failures = 0
        var finished = false
        while (isActive && !finished) {
            try {
                // An empty read only counts if it began after the room stopped.
                val waiting = progress
                var empty = true
                api.events(workshop, last) { line ->
                    empty = false
                    val entry = runCatching { decodeEvent(line) }.getOrNull() ?: throw IOException()
                    if (entry.seq <= last) return@events true
                    if (entry.seq != last + 1) throw IOException()
                    if (!trySendBlocking(entry).isSuccess) return@events false
                    failures = 0
                    last = entry.seq
                    pause = 500L
                    finished = entry.event is Event.ReceiptReady
                    // A replay can contain several attempts in the same response.
                    true
                }
                if (empty) waiting?.complete(Unit)
            } catch (error: IOException) {
                if (error is ApiError && error.status < 500) throw error
                // Empty long polls are normal. Only failed reads use the reconnect budget.
                finished = false
                if (++failures > maxReconnects) throw BrokenEventStream()
            }
            if (!finished) {
                delay(pause)
                pause = minOf(pause * 2, 5000L)
            }
        }
    }
}
