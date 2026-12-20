package app.sayuncheese.android.ui

// Keep the original card ID across rebuilds.
internal class VerdictAnnouncements {
    private val delivered = mutableSetOf<Pair<String, String>>()
    private val pending = linkedSetOf<Pair<String, String>>()

    fun prepare(wall: WallState): List<Pair<String, String>> {
        pending.addAll(wall.announcements - delivered)
        return pending.toList()
    }

    fun published(batch: List<Pair<String, String>>) {
        for (verdict in batch) if (pending.remove(verdict)) delivered.add(verdict)
    }
}
