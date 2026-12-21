package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test
import app.sayuncheese.android.design.WebTiming

class PillBarTest {
    @Test fun pastThresholdOnly() {
        assertFalse(isPill(WebTiming.pillScroll.toFloat()))
        assertTrue(isPill(WebTiming.pillScroll + 1f))
        assertEquals(D.headerPill, pillDuration(false))
        assertEquals(0, pillDuration(true))
    }
}
