package app.sayuncheese.android.ui

// A helper verdict appears on each of its cards. Keep the original card ID across rebuilds.
internal class VerdictAnnouncements {
    private val spoken = mutableSetOf<Pair<String, String>>()

    fun take(wall: WallState): List<String> = buildList {
        for ((subject, word) in wall.announcements) {
            for ((card, tile) in wall.tiles) {
                if (subject != card && subject != tile.draft.helper) continue
                if (spoken.add(card to word)) add("$card $word")
            }
        }
    }
}
