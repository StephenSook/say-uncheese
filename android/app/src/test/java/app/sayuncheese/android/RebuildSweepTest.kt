package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test


class RebuildSweepTest {
    @Test fun drainInEventOrderAndSwapUnderCover() {
        val queue = SweepQueue()
        assertEquals(0L, queue.reserve(0))
        assertEquals(D.rebuildStagger.toLong(), queue.reserve(0))
        assertEquals(0L, queue.reserve(D.rebuildWave.toLong()))
        assertFalse(sweepFrame(D.rebuildWave - 1, false).swapped)
        assertTrue(sweepFrame(D.rebuildWave, false).swapped)
        assertEquals(1f, sweepFrame(D.rebuildWave + D.rebuildHold, false).opacity)
        assertEquals(0f, sweepFrame(D.rebuildWave + D.rebuildHold + D.rebuildReveal, false).opacity)
        assertEquals(SweepFrame(true, 0f, 0f), sweepFrame(0, true))
    }
}
