package app.sayuncheese.android

import java.io.File
import org.junit.Assert.*
import org.junit.Test

private fun checkTiming(component: String, keys: String) {
    val root = File(System.getProperty("uncheese.repoRoot")!!)
    val ui = root.resolve("android/app/src/main/java/app/sayuncheese/android/ui")
    val path = ui.resolve("$component.kt")
    val source = if (path.isFile) path.readText() else ""
    val literal = Regex("""(?:delay|tween|withTimeoutOrNull)\s*\(\s*\d|(?:durationMillis|delayMillis)\s*=\s*\d""")
    // Check each use. A second reference elsewhere must not hide a typed duration.
    val expected = keys.split(" ").associate {
        it.substringBefore(':') to (it.substringAfter(':', "1").toInt())
    }
    fun valid(code: String) = !literal.containsMatchIn(code) && expected.all { (name, count) ->
        Regex(Regex.escape(name)).findAll(code).count() >= count
    }
    assertTrue(component, valid(source))
    for (key in expected.keys) {
        assertFalse(key, valid(source.replaceFirst(key, "123")))
    }
    assertFalse(valid(source + " delay(123)"))
}

class VerdictStampTimingTest {
    @Test fun timings() = checkTiming("VerdictStamp", "D.press:2 easeSnap:2")
}

class StickerTimingTest {
    @Test fun timings() = checkTiming("Sticker", "D.stickerOn:2 D.peelOff:2 ReducedDuration.peelOff:2 easeSnap:3 easeDive:3")
}

class RebuildSweepTimingTest {
    @Test fun timings() = checkTiming("RebuildSweep", "D.rebuildWave:4 D.rebuildHold:2 D.rebuildReveal:3 D.rebuildStagger easeWipe easeExit")
}

class WallScreenTimingTest {
    @Test fun timings() = checkTiming("WallScreen", "rebuildFrame reducedMotion Sticker( Stamp(")
}

class ReceiptScreenTimingTest {
    @Test fun timings() = checkTiming("ReceiptScreen", "D.counterRoll:3 D.counterStagger:2")
}

class HoldButtonTimingTest {
    @Test fun timings() = checkTiming("HoldButton", "D.holdConfirm:7 WebTiming.tapLimit WebTiming.confirmWindow")
}

class BoilMarksTimingTest {
    @Test fun timings() = checkTiming("BoilMarks", "D.drawIn:2 D.marksBoil:3 easeSnap")
}

class DrawScreenTimingTest {
    @Test fun timings() = checkTiming("DrawScreen", "BoilMarks reducedMotion")
}

class PostmarkLoaderTimingTest {
    @Test fun timings() = checkTiming("PostmarkLoader", "WebTiming.loaderStall D.counterRoll easeSnap")
}

class WindowDiveTimingTest {
    @Test fun timings() = checkTiming("WindowDive", "D.introDive:6 D.introPageEntrance D.revealOpacity WebTiming.introSafety easeDive:2 easeSnap")
}

class SnowButtonTimingTest {
    @Test fun timings() = checkTiming("SnowButton", "D.press D.fillRise D.fillFall:2 D.fillLabelDelay WebTiming.icicleGrowMin WebTiming.icicleRestMin WebTiming.icicleRestMax WebTiming.icicleGrowMax easeSnap:2 easeExit:3 easeOvershoot")
}

class PillBarTimingTest {
    @Test fun timings() = checkTiming("PillBar", "D.headerPill WebTiming.pillScroll easeSnap")
}
