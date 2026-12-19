package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test


class DrawScreenTest {
    @Test fun longerStrokesTaperAtBothEnds() {
        assertEquals(3.5f, inkRadius(0f, 0f, 0f, false))
        assertEquals(0f, inkRadius(0f, 30f, 0f, true))
        assertEquals(0f, inkRadius(30f, 30f, 0f, true))
        assertTrue(inkRadius(15f, 30f, 0f, true) > inkRadius(15f, 30f, 1f, true))
    }
}
