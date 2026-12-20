package app.sayuncheese.android.ui

// Keep the original card ID across rebuilds.
internal class VerdictAnnouncements {
    private val delivered = mutableSetOf<Pair<String, String>>()
    private val pending = linkedSetOf<Pair<String, String>>()

    fun prepare(wall: WallState): List<Pair<String, String>> {
        val current = wall.announcements
        // Keep an unpublished rebuild result, but discard superseded helper facts.
        pending.removeAll { it !in current && it.second != Words.stamp.not_rebuilt }
        pending.addAll(current - delivered)
        return pending.toList()
    }

    fun published(batch: List<Pair<String, String>>) {
        for (verdict in batch) if (pending.remove(verdict)) delivered.add(verdict)
    }
}
