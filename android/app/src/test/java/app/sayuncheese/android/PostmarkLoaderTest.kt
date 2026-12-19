package app.sayuncheese.android

import app.sayuncheese.android.ui.*
import app.sayuncheese.android.design.Tokens.Duration as D
import org.junit.Assert.*
import org.junit.Test


class PostmarkLoaderTest {
    @Test fun onlyDecodedItemsFinish() {
        assertEquals(0, postmarkPercent(0, 2))
        assertEquals(50, postmarkPercent(1, 2))
        assertEquals(100, postmarkPercent(2, 2))
        assertEquals(100, postmarkPercent(0, 0))
        assertEquals(D.counterRoll, postmarkDuration(false))
        assertEquals(0, postmarkDuration(true))
    }
}
