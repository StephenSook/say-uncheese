package app.sayuncheese.android.ui

// A helper verdict appears on each of its cards. Keep the original card ID across rebuilds.
internal class VerdictAnnouncements {
    private val delivered = mutableSetOf<Pair<String, String>>()
    private val pending = linkedSetOf<Pair<String, String>>()

    fun prepare(wall: WallState): List<Pair<String, String>> {
        for ((subject, word) in wall.announcements) {
            for ((card, tile) in wall.tiles) {
                if (!tile.draft.picture) continue
                if (subject != card && subject != tile.draft.helper) continue
                val verdict = card to word
                if (verdict !in delivered) pending.add(verdict)
            }
        }
        return pending.toList()
    }

    fun published(batch: List<Pair<String, String>>) {
        for (verdict in batch) if (pending.remove(verdict)) delivered.add(verdict)
    }
}
