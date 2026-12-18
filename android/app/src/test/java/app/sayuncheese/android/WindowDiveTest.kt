package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test


class WindowDiveTest {
    @Test fun zoomThenEnterOrSkip() {
        assertEquals(1f, diveFrame(0, 5f, false).scale)
        assertEquals(0f, diveFrame(D.introPageEntrance, 5f, false).enter)
        assertEquals(1f, diveFrame(D.introPageEntrance + D.revealOpacity, 5f, false).enter)
        assertEquals(DiveFrame(5f, 1f), diveFrame(D.introDive, 5f, false))
        assertEquals(DiveFrame(1f, 1f), diveFrame(0, 5f, true))
    }
}
