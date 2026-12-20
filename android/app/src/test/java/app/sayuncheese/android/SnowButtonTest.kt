package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test


class SnowButtonTest {
    @Test fun pressReleaseAndStillColour() {
        assertEquals(D.fillRise, snowDuration(true, false))
        assertEquals(D.fillFall, snowDuration(false, false))
        assertEquals(0, snowDuration(true, true))
        assertEquals(1f, pressScale(true, true))
        assertEquals(.96f, pressScale(true, false))
        assertEquals(1f, pressScale(false, false))
    }
}
