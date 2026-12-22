package app.sayuncheese.android.owner

import app.sayuncheese.android.api.*
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream

private const val limit = 8 * 1024 * 1024

internal class OwnerPhoto(val media: String, val bytes: ByteArray) {
    init {
        require(media == "image/jpeg" || media == "image/png")
        require(bytes.size in 1..limit)
    }
}

internal fun readPhoto(media: String, input: InputStream): OwnerPhoto {
    require(media == "image/jpeg" || media == "image/png")
    val buffer = ByteArray(DEFAULT_BUFFER_SIZE)
    val output = ByteArrayOutputStream()
    while (output.size() <= limit) {
        val count = input.read(buffer, 0, minOf(buffer.size, limit + 1 - output.size()))
        if (count < 0) return OwnerPhoto(media, output.toByteArray())
        require(count > 0)
        output.write(buffer, 0, count)
    }
    throw IOException()
}

// A lost response must not make us upload the photo a second time.
internal suspend fun ApiClient.acceptPhoto(workshop: Workshop, photo: OwnerPhoto): Boolean {
    try {
        photo(workshop, photo)
        return true
    } catch (error: ApiError) {
        if (error.status == 409 && error.error == "owner_gate") return false
        throw error
    } catch (lost: IOException) {
        var accepted: Boolean? = null
        events(workshop, 0, wait = 0) { line ->
            when (decodeEvent(line).event) {
                is Event.PhotoAccepted -> accepted = true
                is Event.PhotoRefused -> accepted = false
                else -> Unit
            }
            accepted == null
        }
        return accepted ?: throw lost
    }
}
