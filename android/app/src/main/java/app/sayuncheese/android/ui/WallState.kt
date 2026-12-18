package app.sayuncheese.android.ui

import app.sayuncheese.android.api.Entry
import app.sayuncheese.android.api.Event
import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.ui.Words.stamp
import app.sayuncheese.android.ui.Words.wall

data class Tile(
    val draft: Event.Queued,
    val version: String = draft.card,
    val word: String = wall.queued,
)

data class WallState(
    val last: Long = 0,
    val tiles: Map<String, Tile> = emptyMap(),
    val requests: Map<String, Event.Access> = emptyMap(),
    val stamps: Map<String, Map<String, String>> = emptyMap(),
    val committed: Boolean = false,
    val receiptStatus: String? = null,
) {
    fun reduce(entry: Entry): WallState {
        if (entry.seq != last + 1 || receiptStatus != null) return this
        return applyEvent(entry.event).copy(last = entry.seq)
    }

    fun withReceipt(receipt: Receipt): WallState {
        val sent = receipt.cards.filter { it.state == "already_sent" }.map { it.card }.toSet()
        return copy(tiles = tiles.mapValues { (id, tile) ->
            when {
                tile.word == stamp.sent -> tile
                id in sent -> tile.copy(version = id, word = stamp.sent)
                tile.version in sent -> tile.copy(word = stamp.sent)
                else -> tile
            }
        })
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
        is Event.Released -> {
            val original = tiles[event.card] ?: tiles.values.find { it.version == event.card }
            if (original == null) this else update(original.copy(version = event.card, word = stamp.sent))
        }
        is Event.Committed -> copy(committed = true, requests = emptyMap())
        is Event.Helper -> record(event)
        is Event.Rebuilt -> replace(event.replaces, event.card, stamp.rebuilt)
        is Event.NotRebuilt -> replace(event.replaces, event.card, stamp.not_rebuilt)
        is Event.ReceiptReady -> copy(receiptStatus = event.status, requests = emptyMap())
        is Event.Ready, is Event.Unknown -> this
    }

    private fun update(tile: Tile) = copy(tiles = tiles + (tile.draft.card to tile))

    private fun progress(card: String, helper: String, word: String): WallState {
        val tile = tiles[card] ?: return this
        if (tile.draft.helper != helper || tile.word !in listOf(wall.queued, wall.fetching)) return this
        return update(tile.copy(word = word))
    }

    private fun replace(original: String, version: String, word: String): WallState {
        val tile = tiles[original] ?: return this
        if (!committed || tile.word == stamp.sent || tile.word == stamp.rebuilt) return this
        if (version in tiles || tiles.values.any { it.version == version && it != tile }) return this
        return update(tile.copy(version = version, word = word))
    }

    private fun record(event: Event.Helper): WallState {
        if (!committed) return this
        val word = when (event.fact) {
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
        val facts = stamps[event.helper].orEmpty() + (event.fact.substringBefore('.') to word)
        return copy(stamps = stamps + (event.helper to facts))
    }
}
