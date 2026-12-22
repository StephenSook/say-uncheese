package app.sayuncheese.android.api

import app.sayuncheese.android.ui.Words
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.*
import java.time.OffsetDateTime

@Serializable class Workshop(@SerialName("workshop_id") val workshopId: String, val token: String)
@Serializable data class Health(val ok: Boolean)
@Serializable data class Status(@SerialName("workshops_open") val workshopsOpen: Int)
@Serializable data class Numbers(
    @SerialName("cards_made") val cardsMade: Int,
    @SerialName("takebacks_completed") val takebacksCompleted: Int,
    @SerialName("workshops_open") val workshopsOpen: Int,
)
@Serializable data class Picture(@SerialName("asset_id") val assetId: String)
@Serializable data class Approval(val approved: Boolean)
@Serializable data class Takeback(val revision: Long? = null, val status: String)
@Serializable data class Problem(val error: String, val fix: String = Words.common.retry)
@Serializable data class Card(val card: String, val state: String = "", val template: String? = null)

// Preserve invalid counters so the receipt can reject the whole equation.
@Serializable data class Receipt(
    val state: String,
    @SerialName("sender_name") val senderName: String? = null,
    val takeback: String? = null,
    val N: JsonElement? = null,
    val K: JsonElement? = null,
    val F: JsonElement? = null,
    val pending: JsonElement? = null,
    val unverified: JsonElement? = null,
    val S: JsonElement? = null,
    val U: JsonElement? = null,
    val U_changed: JsonElement? = null,
    val U_unknown: JsonElement? = null,
    val D: JsonElement? = null,
    val failed: JsonElement? = null,
    val cards: List<Card> = emptyList(),
    val rows: List<JsonObject> = emptyList(),
    val S_rows: List<JsonObject> = emptyList(),
    val U_candidates: List<JsonElement> = emptyList(),
    val U_rows: List<JsonObject> = emptyList(),
) {
    private fun id(field: JsonElement?): String? {
        if (field !is JsonPrimitive || field.isString) return null
        val number = field.content.toLongOrNull() ?: return null
        return if (number > 0) "c$number" else null
    }

    internal fun wallCards(): List<Card> {
        val byVersion = rows.associateBy { id(it["replacement_version_id"]) }
        val versions = replacements()
        val results = cards.groupBy { it.card }
        return cards.filter { it.card.isNotBlank() && it.card !in byVersion }.map { card ->
            if (card.state != "failed") return@map card
            val version = versions[card.card] ?: return@map card
            val matches = results[version]
            if (matches != null) return@map card.copy(state = matches.singleOrNull()?.state ?: "unknown")
            val status = (byVersion[version]?.get("status") as? JsonPrimitive)?.content
            card.copy(state = when (status) {
                "passed" -> "rebuilt"
                "failed" -> "not_rebuilt"
                "pending", "unverified" -> status
                else -> "unknown"
            })
        }
    }

    internal fun replacements(): Map<String, String> {
        val pairs = rows.map { id(it["old_version_id"]) to id(it["replacement_version_id"]) }
        val uses = pairs.flatMap { listOfNotNull(it.first, it.second) }.groupingBy { it }.eachCount()
        return buildMap {
            for ((old, new) in pairs) {
                if (old == null || new == null || uses[old] != 1 || uses[new] != 1) continue
                if (validReplacement(old, new)) put(old, new)
            }
        }
    }
}

internal fun validReplacement(original: String, version: String): Boolean {
    fun number(id: String): Long? {
        val n = id.removePrefix("c").toLongOrNull() ?: return null
        return n.takeIf { it > 0 && id == "c$it" }
    }
    val old = number(original) ?: return false
    val new = number(version) ?: return false
    return new > old
}

data class Entry(val seq: Long, val name: String, val time: String, val event: Event) {
    // Every owner event, known or not, belongs to the owner branch.
    val isOwner: Boolean get() = name.startsWith("owner.")
}

sealed interface Event {
    sealed interface Owner : Event
    data object OwnerStarted : Owner
    @Serializable data class ModelCheck(
        val passed: Boolean, val model: String, @SerialName("elapsed_ms") val elapsedMs: Long,
    ) : Owner
    @Serializable data class PhotoRefused(val reason: String) : Owner
    @Serializable data class PhotoAccepted(val width: Int, val height: Int) : Owner
    @Serializable data class Telegram(
        val state: String,
        @SerialName("delivery_unconfirmed") val deliveryUnconfirmed: Boolean? = null,
        val reason: String? = null,
        val error: String? = null,
    ) : Owner
    @Serializable data class Ready(val helpers: List<String>) : Event
    @Serializable data class Access(
        val request: String, val helper: String, val method: String,
        val host: String, val path: String, val binary: String,
    ) : Event
    @Serializable data class Grant(val request: String, val helper: String) : Event
    @Serializable data class Queued(
        val card: String, val helper: String, val template: String, val picture: Boolean,
    ) : Event
    @Serializable data class Fetching(val card: String, val helper: String) : Event
    @Serializable data class Made(val card: String, val helper: String) : Event
    @Serializable data class Failed(val card: String, val helper: String) : Event
    @Serializable data class Released(val card: String, val recipient: String) : Event
    @Serializable data class Committed(val revision: Long) : Event
    @Serializable data class Helper(val helper: String, val fact: String) : Event
    @Serializable data class Rebuilt(val card: String, val replaces: String) : Event
    @Serializable data class NotRebuilt(val card: String, val replaces: String, val reason: String) : Event
    @Serializable data class ReceiptReady(val status: String) : Event
    @Serializable data class Unknown(val name: String) : Event
}

internal val json = Json { ignoreUnknownKeys = true }

fun decodeEvent(line: String): Entry {
    val row = json.parseToJsonElement(line).jsonObject
    val number = row["seq"] as? JsonPrimitive
    val seq = requireNotNull(number?.takeUnless { it.isString }?.content?.toLongOrNull())
    require(seq > 0)
    fun text(key: String): String {
        val value = row[key]
        require(value is JsonPrimitive && value.isString)
        return value.content
    }
    val name = text("name")
    val time = text("time")
    // Once we have a cursor, a bad payload must not make the next read replay this line.
    val event = runCatching {
        OffsetDateTime.parse(time)
        decodePayload(name, row.getValue("data").jsonObject)
    }.getOrElse { Event.Unknown(name) }
    return Entry(seq, name, time, event)
}

private fun decodePayload(name: String, data: JsonObject): Event {
    return when (name) {
        "owner.started" -> Event.OwnerStarted
        "owner.model_check" -> json.decodeFromJsonElement<Event.ModelCheck>(data)
        "owner.photo_refused" -> json.decodeFromJsonElement<Event.PhotoRefused>(data)
        "owner.photo_accepted" -> json.decodeFromJsonElement<Event.PhotoAccepted>(data)
        "owner.telegram" -> json.decodeFromJsonElement<Event.Telegram>(data)
        "workshop.ready" -> json.decodeFromJsonElement<Event.Ready>(data)
        "access.requested" -> json.decodeFromJsonElement<Event.Access>(data)
        "grant.loaded" -> json.decodeFromJsonElement<Event.Grant>(data)
        "card.queued" -> json.decodeFromJsonElement<Event.Queued>(data)
        "card.fetching" -> json.decodeFromJsonElement<Event.Fetching>(data)
        "card.made" -> json.decodeFromJsonElement<Event.Made>(data)
        "card.failed" -> json.decodeFromJsonElement<Event.Failed>(data)
        "card.released" -> json.decodeFromJsonElement<Event.Released>(data)
        "takeback.committed" -> json.decodeFromJsonElement<Event.Committed>(data)
        "policy.loaded", "download.cut", "download.none_open", "download.not_cut",
        "fetch.not_denied", "fetch.could_not_check", "fetch.denied", "regrant.allowed",
        "regrant.could_not_check", "regrant.refused", "card.none_unsent" ->
            Event.Helper(json.decodeFromJsonElement(data.getValue("helper")), name)
        "card.rebuilt" -> json.decodeFromJsonElement<Event.Rebuilt>(data)
        "card.not_rebuilt" -> json.decodeFromJsonElement<Event.NotRebuilt>(data)
        "receipt.ready" -> json.decodeFromJsonElement<Event.ReceiptReady>(data)
        else -> Event.Unknown(name)
    }
}
