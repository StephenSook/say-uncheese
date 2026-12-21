package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test


class BoilMarksTest {
    @Test fun traceThenCycleOrFreeze() {
        assertEquals(0f, markFrame(0, false).reveal)
        assertEquals(1f, markFrame(D.drawIn, false).reveal)
        assertEquals(1, markFrame(D.marksBoil, false).index)
        assertEquals(0, markFrame(3 * D.marksBoil, false).index)
        assertEquals(MarkFrame(0, 1f), markFrame(D.marksBoil, true))
    }
}
