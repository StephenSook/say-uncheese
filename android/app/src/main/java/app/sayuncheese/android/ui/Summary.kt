package app.sayuncheese.android.ui

import app.sayuncheese.android.api.Receipt
import app.sayuncheese.android.ui.Words.receipt
import java.math.BigInteger
import kotlinx.serialization.json.JsonPrimitive

class Summary(data: Receipt) {
    val headline = when (data.takeback) {
        "complete", "already_taken_back", "no_helpers" -> Words.common.takenBack
        "incomplete" -> receipt.incomplete
        "superseded" -> receipt.superseded
        else -> receipt.unknown
    }
    val retry = data.takeback == "incomplete"
    val counts = validated(data)
    val guide = when {
        data.takeback == "no_helpers" -> receipt.guide
        counts == null -> Words.common.guide
        else -> null
    }
    val share = counts?.entries?.joinToString("\n", prefix = "$headline\n") { (label, count) ->
        "$label $count"
    }

    private fun validated(data: Receipt): Map<String, BigInteger>? {
        val fields = linkedMapOf(
            receipt.N to data.N, receipt.K to data.K, receipt.F to data.F,
            receipt.pending to data.pending, receipt.unverified to data.unverified,
            receipt.S to data.S, receipt.U to data.U, receipt.U_changed to data.U_changed,
            receipt.U_unknown to data.U_unknown, receipt.D to data.D,
        )
        val counts = fields.mapValues { (_, field) ->
            if (field !is JsonPrimitive || field.isString) return null
            field.content.toBigIntegerOrNull()?.takeIf { it.signum() >= 0 } ?: return null
        }
        // The ledger also returns F under the name failed.
        if (data.failed != null && data.failed != data.F) return null
        val sum = counts.getValue(receipt.K) + counts.getValue(receipt.F) +
            counts.getValue(receipt.pending) + counts.getValue(receipt.unverified)
        if (sum != counts[receipt.N]) return null
        val optional = setOf(receipt.pending, receipt.unverified, receipt.U_changed, receipt.U_unknown)
        return counts.filter { (name, value) -> name !in optional || value.signum() > 0 }
    }
}
