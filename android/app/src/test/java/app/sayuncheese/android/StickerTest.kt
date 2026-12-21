package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test
import app.sayuncheese.android.design.Tokens

class StickerTest {
    @Test fun placeKeepAndPeel() {
        assertEquals(0f, stickerFrame(StickerState.Placed, 0, false).front)
        assertEquals(1f, stickerFrame(StickerState.Placed, D.stickerOn, false).front)
        assertEquals(1f, stickerFrame(StickerState.Placed, 0, true).front)
        assertEquals(1f, stickerFrame(StickerState.Kept, 0, false).front)
        assertEquals(0f, stickerFrame(StickerState.None, 0, false).alpha)
        assertEquals(0f, stickerFrame(StickerState.Peeled, D.peelOff, false).alpha)
        val still = stickerFrame(StickerState.Peeled, Tokens.ReducedDuration.peelOff, true)
        assertTrue(still.label)
        assertEquals(0f, still.lift)
    }
}
