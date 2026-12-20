package app.sayuncheese.android.ui

import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.ui.Words.receipt
import kotlinx.serialization.json.*

class Summary(data: Receipt) {
    val equation = checkLine(data)
    private val fields = linkedMapOf(
        receipt.N to data.N, receipt.K to data.K, receipt.F to data.F,
        receipt.pending to data.pending, receipt.unverified to data.unverified,
        receipt.S to data.S, receipt.U to data.U, receipt.U_changed to data.U_changed,
        receipt.U_unknown to data.U_unknown, receipt.D to data.D,
    )

    private fun count(field: JsonElement?): Long? {
        if (field !is JsonPrimitive || field.isString) return null
        return field.longOrNull?.takeIf { it in 0..((1L shl 53) - 1) }
    }

    private fun checkLine(data: Receipt): String? {
        val n = count(data.N) ?: return null
        val terms = mutableListOf(count(data.K) ?: return null, count(data.F) ?: return null)
        for (field in listOf(data.pending, data.unverified)) {
            val value = count(field) ?: return null
            if (value > 0) terms.add(value)
        }
        if (terms.sum() != n) return null
        return terms.joinToString(" ${receipt.plus} ") + " ${receipt.equals} $n"
    }

    val visible = if (equation == null) null else buildMap<String, Long> {
        val hideZero = setOf(receipt.pending, receipt.unverified, receipt.U_changed, receipt.U_unknown)
        for ((label, field) in fields) {
            val value = count(field) ?: continue
            if (value != 0L || label !in hideZero) put(label, value)
        }
    }
    val counts = visible?.takeIf {
        fields.values.all { count(it) != null } && data.failed == data.F
    }
    private val settled = count(data.pending) == 0L && count(data.unverified) == 0L
    val headline = if (equation == null) receipt.incomplete else when (data.takeback) {
        "complete", "already_taken_back", "no_helpers" ->
            if (settled) Words.common.takenBack else receipt.incomplete
        "incomplete" -> receipt.incomplete
        "superseded" -> receipt.superseded
        else -> receipt.unknown
    }
    val retry = headline == receipt.incomplete
    val guide = when {
        data.takeback == "no_helpers" -> receipt.guide
        data.takeback == null && counts == null -> data.state
        counts == null -> Words.common.guide
        else -> null
    }
    val share = counts?.entries?.joinToString("\n", prefix = "$headline\n") { (label, count) ->
        "$label $count"
    }
}

internal fun cardVerdict(state: String, plain: Boolean = false) = when (state) {
    "released", "sent", "already_sent", "already sent" -> Words.stamp.sent
    "rebuilt" -> Words.stamp.rebuilt
    "not_rebuilt", "not_rebuilt_yet", "not rebuilt" -> Words.stamp.not_rebuilt
    "failed" -> Words.wall.not_made
    "pending" -> receipt.pending
    "unverified" -> receipt.unverified
    "unchanged" -> Words.stamp.unchanged
    "changed" -> Words.stamp.changed
    "unknown" -> if (plain) Words.stamp.unchecked else receipt.unknown
    else -> receipt.unknown
}
