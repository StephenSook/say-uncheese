package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test


class VerdictStampTest {
    @Test fun distinctMarksAndPress() {
        assertEquals(11, verdicts.size)
        assertEquals(verdicts.size, verdicts.values.map { it.icon }.distinct().size)
        assertEquals(1.15f, stampScale(0, false), .001f)
        assertEquals(1f, stampScale(D.press, false))
        assertEquals(1f, stampScale(0, true))
    }
}
