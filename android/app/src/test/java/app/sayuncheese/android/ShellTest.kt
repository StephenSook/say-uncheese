package app.sayuncheese.android

import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.assertIsDisplayed
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class ShellTest {
    @get:Rule val compose = createComposeRule()

    @Test
    fun showsTheTitle() {
        compose.setContent { Shell() }
        compose.onNodeWithText("Say Uncheese").assertIsDisplayed()
    }

    @Test
    fun usesTheSharedTokenColours() {
        val root = File(System.getProperty("uncheese.repoRoot")!!)
        val tokens = File(root, "design/tokens.json").readText()
        fun hex(name: String) =
            Regex("\"$name\"\\s*:\\s*\\{\"hex\"\\s*:\\s*\"#([0-9a-f]{6})\"").find(tokens)!!.groupValues[1]
        assertEquals(hex("paper-eggnog"), "%06x".format(Paper.toArgb() and 0xFFFFFF))
        assertEquals(hex("ink-chimney"), "%06x".format(Ink.toArgb() and 0xFFFFFF))
    }

    @Test
    fun buildWithoutAUrlPointsAtAReservedHost() {
        assertEquals("https://say-uncheese.invalid", BuildConfig.API_BASE_URL)
    }
}
