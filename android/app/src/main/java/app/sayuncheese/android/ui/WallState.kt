package app.sayuncheese.android.ui

import app.sayuncheese.android.api.Entry
import app.sayuncheese.android.api.Event
import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.api.validReplacement
import app.sayuncheese.android.ui.Words.stamp
import app.sayuncheese.android.ui.Words.wall

internal fun plainItem(template: String?) = when (template) {
    "envelope-v1" -> wall.envelope
    "tag-v1" -> wall.tag
    else -> null
}

data class Tile(
    val draft: Event.Queued,
    val version: String = draft.card,
    val word: String = plainItem(draft.template) ?: wall.queued,
    val photo: Boolean = false,
    val reason: String? = null,
    val rebuiltAt: Long = 0,
    val pendingVersion: String? = null,
)

private fun String?.isComplete() = this == "complete" || this == "already_taken_back"

data class WallState(
    val last: Long = 0,
    val tiles: Map<String, Tile> = emptyMap(),
    val requests: Map<String, Event.Access> = emptyMap(),
    val stamps: Map<String, Map<String, String>> = emptyMap(),
    val committed: Boolean = false,
    val receiptStatus: String? = null,
    val stopped: Map<String, String> = emptyMap(),
    val complete: Boolean = receiptStatus.isComplete(),
) {
    fun reduce(entry: Entry): WallState {
        if (entry.seq != last + 1) return this
        // A commit or a card update can precede the first helper fact of a retry.
        val base = if (receiptStatus != null && entry.event is Event.Helper) {
            copy(stamps = emptyMap(), receiptStatus = null)
        } else this
        val next = base.applyEvent(entry.event)
        return next.copy(last = entry.seq)
    }

    internal fun checks() = buildMap<String, Map<String, Int>> {
        fun row(label: String, matches: (String) -> Boolean) {
            val words = stamps.values.mapNotNull { facts -> facts.entries.find { matches(it.key) }?.value }
            if (words.isNotEmpty()) put(label, words.groupingBy { it }.eachCount())
        }
        row(Words.app.open_download) { it == "download" }
        row(Words.app.new_request) { it == "fetch" }
        row(Words.app.access_again) { it == "regrant" }
    }

    internal fun marks(tile: Tile): List<String> = buildList {
        if (!tile.draft.picture) return@buildList
        if (tile.photo && (!committed || (tile.word == stamp.sent && tile.version == tile.draft.card))) {
            add(wall.photo)
        }
        if (tile.word == stamp.sent) {
            add(Words.receipt.S)
            return@buildList
        }
        val helper = tile.draft.helper
        val open = stopped[helper] ?: tile.draft.card
        var routine: String? = null
        for ((kind, word) in stamps[helper].orEmpty()) {
            if (kind == "download" && open != tile.draft.card) continue
            // A made card keeps its photo history even after a rebuild.
            if (word == stamp.cut && tile.photo) continue
            when (word) {
                stamp.denied, stamp.refused -> routine = word
                stamp.none_open, wall.none_unsent -> continue
                else -> if (word !in this) add(word)
            }
        }
        if (tile.word == wall.not_made && stamp.cut !in this && stamp.not_cut !in this) {
            clear()
            add(wall.not_made)
        }
        if (tile.word == stamp.rebuilt || tile.word == stamp.not_rebuilt) add(tile.word)
        else routine?.let { add(it) }
    }

    val announcements get() = buildSet {
        for ((card, tile) in tiles) for (word in marks(tile)) add(card to word)
    }

    fun withReceipt(receipt: Receipt): WallState {
        val cards = receipt.cards.groupBy { it.card }
        val states = cards.mapValues { it.value.singleOrNull()?.state }
        val replacements = receipt.replacements()
        val updated = tiles.mapValues { (id, tile) ->
            val version = replacements[id] ?: tile.pendingVersion ?: tile.version
            when {
                !tile.draft.picture || tile.word == stamp.sent || cards[id].orEmpty().size > 1 -> tile
                states[id] == "already_sent" ->
                    tile.copy(version = id, word = stamp.sent, reason = null, pendingVersion = null)
                !available(tile, version) || cards[version].orEmpty().size > 1 -> tile
                states[version] == "already_sent" ->
                    tile.copy(version = version, word = stamp.sent, reason = null, pendingVersion = null)
                tile.word == stamp.rebuilt && version == tile.version -> tile
                states[version] == "rebuilt" || (states[version] == null && states[id] == "rebuilt") ->
                    tile.copy(version = version, word = stamp.rebuilt, reason = null,
                        pendingVersion = null, rebuiltAt = last)
                else -> tile
            }
        }
        // An early receipt must not stop the stream before receipt.ready.
        val status = receiptStatus?.let { receipt.takeback ?: it }
        return copy(tiles = updated, receiptStatus = status,
            complete = complete || receipt.state == "done" || receipt.takeback.isComplete())
    }

    private fun applyEvent(event: Event): WallState = when (event) {
        is Event.Access -> if (committed) this else
            copy(requests = requests + (event.request to event))
        is Event.Grant -> if (requests[event.request]?.helper != event.helper) this else
            copy(requests = requests - event.request)
        is Event.Queued -> if (event.card in tiles || committed) this else
            copy(tiles = tiles + (event.card to Tile(event)))
        is Event.Fetching -> progress(event.card, event.helper, wall.fetching)
        is Event.Made -> progress(event.card, event.helper, wall.made)
        is Event.Failed -> {
            val tile = tiles[event.card]
            if (committed || tile == null || !tile.draft.picture ||
                tile.draft.helper != event.helper || tile.word == stamp.sent) this
            else update(tile.copy(word = wall.not_made, photo = false)).copy(
                stopped = stopped + (event.helper to event.card),
                requests = requests.filterValues { it.helper != event.helper },
            )
        }
        is Event.Released -> {
            val original = tiles[event.card] ?: tiles.values.find { it.version == event.card }
            if (original == null || !original.draft.picture || original.word == stamp.sent) this
            else update(original.copy(version = event.card, word = stamp.sent, reason = null))
        }
        is Event.Committed -> copy(committed = true, requests = emptyMap(), tiles = tiles.mapValues { (_, tile) ->
            if (tile.draft.picture && (tile.word == wall.queued || tile.word == wall.fetching))
                tile.copy(word = wall.not_made)
            else tile
        })
        is Event.Helper -> record(event)
        is Event.Rebuilt -> replace(event.replaces, event.card, stamp.rebuilt)
        is Event.NotRebuilt -> replace(event.replaces, event.card, stamp.not_rebuilt, event.reason)
        is Event.ReceiptReady -> copy(receiptStatus = event.status, requests = emptyMap(),
            complete = complete || event.status.isComplete())
        is Event.Ready, is Event.Unknown -> this
    }

    private fun update(tile: Tile) = copy(tiles = tiles + (tile.draft.card to tile))

    private fun progress(card: String, helper: String, word: String): WallState {
        val tile = tiles[card] ?: return this
        if (tile.draft.helper != helper || tile.word !in listOf(wall.queued, wall.fetching)) return this
        val next = update(tile.copy(word = word,
            photo = tile.draft.picture && word == wall.made && !committed))
        return if (word == wall.made && !committed) next.copy(stopped = stopped - helper) else next
    }

    private fun available(tile: Tile, version: String) =
        validReplacement(tile.draft.card, version) && version !in tiles && tiles.values.none {
            it != tile && (it.version == version || it.pendingVersion == version)
        }

    private fun replace(original: String, version: String, word: String, reason: String? = null): WallState {
        val tile = tiles[original] ?: return this
        if (!committed || !tile.draft.picture || tile.word == stamp.sent) return this
        if (word == stamp.rebuilt && tile.version == version) return this
        if (!available(tile, version)) return this
        if (word == stamp.not_rebuilt) return update(tile.copy(version = original, word = word, rebuiltAt = 0,
            reason = reason?.replace('_', ' '), pendingVersion = version))
        return update(tile.copy(version = version, word = word, rebuiltAt = last + 1,
            reason = null, pendingVersion = null))
    }

    private fun record(event: Event.Helper): WallState {
        if (!committed) return this
        val word = when (event.fact) {
            "policy.loaded" -> return copy(stamps = stamps - event.helper)
            "download.cut" -> stamp.cut
            "download.none_open" -> stamp.none_open
            "download.not_cut" -> stamp.not_cut
            "fetch.not_denied" -> stamp.not_denied
            "fetch.could_not_check", "regrant.could_not_check" -> stamp.unchecked
            "fetch.denied" -> stamp.denied
            "regrant.allowed" -> stamp.allowed
            "regrant.refused" -> stamp.refused
            "card.none_unsent" -> wall.none_unsent
            else -> return this
        }
        // Reinsert a repeated check so iteration follows the latest event order.
        val kind = event.fact.substringBefore('.')
        val facts = stamps[event.helper].orEmpty() - kind + (kind to word)
        return copy(stamps = stamps + (event.helper to facts))
    }
}
