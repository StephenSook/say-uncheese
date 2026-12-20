package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test


class VerdictStampTest {
    @Test fun distinctMarksAndPress() {
        assertEquals("M7 8H25V24H7ZM8 21L14 15L18 19L21 16L25 20M20 12H21",
            verdicts.getValue(Words.wall.photo).icon)
        assertEquals(14, verdicts.size)
        assertEquals("M9 13H23M9 19H23", verdicts.getValue(Words.stamp.unchanged).icon)
        assertEquals("M9 13H23M9 19H23M20 9L12 23", verdicts.getValue(Words.stamp.changed).icon)
        assertEquals(verdicts.size, verdicts.values.map { it.icon }.distinct().size)
        assertEquals(1.15f, stampScale(0, false), .001f)
        assertEquals(1f, stampScale(D.press, false))
        assertEquals(1f, stampScale(0, true))
    }
}
