package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test
import app.sayuncheese.android.design.WebTiming

class HoldButtonTest {
    @Test fun accessibilityProgressAndTapBoundary() {
        assertTrue(isTap(WebTiming.tapLimit - 1L))
        assertFalse(isTap(WebTiming.tapLimit.toLong()))
        assertEquals(.25f, ringProgress(D.holdConfirm / 3, true))
        assertEquals(1f / 3, ringProgress(D.holdConfirm / 3, false), .001f)
        assertEquals(1f, ringProgress(D.holdConfirm, true))
    }
}
