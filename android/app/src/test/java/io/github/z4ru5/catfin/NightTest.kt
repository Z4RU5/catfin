package io.github.z4ru5.catfin

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.sin

class NightTest {
    @Test fun fadeIsTheLastMinutesButNeverMostOfAShortTimer() {
        assertEquals(180.0, Night.fade(50, 3), 0.0)
        assertEquals(120.0, Night.fade(5, 3), 0.001)
        assertEquals(2.0, Night.fade(Night.CHAPTER, 10), 0.0)
    }

    @Test fun volumeFallsSteadilyAndStaysAudibleToAndroid() {
        assertEquals(1f, Night.volume(400.0, 180.0), 0f)
        var last = 1f
        for (left in 180 downTo 0 step 10) {
            val v = Night.volume(left.toDouble(), 180.0)
            assertTrue(v <= last)
            last = v
        }
        assertEquals(0.02f, last, 0f)
    }

    @Test fun theLongerAwayTheFurtherBack() {
        assertEquals(0.0, Night.stepBack(30_000, 30.0), 0.0)
        assertEquals(5.0, Night.stepBack(120_000, 30.0), 0.001)
        assertEquals(30.0, Night.stepBack(7_200_000, 60.0), 0.001)
        assertEquals(60.0, Night.stepBack(90_000_000, 60.0), 0.0)
    }

    @Test fun chapters() {
        val starts = doubleArrayOf(0.0, 100.0, 250.0)
        assertEquals(0, Night.chapterAt(starts, 0.0))
        assertEquals(0, Night.chapterAt(starts, 99.0))
        assertEquals(1, Night.chapterAt(starts, 99.9))
        assertEquals(2, Night.chapterAt(starts, 9999.0))
    }

    /** `hz` swings a second of `g` m/s² on one axis, on top of gravity, for `seconds`; how many shakes it feels. */
    private fun feel(g: Double, hz: Double, seconds: Double): Int {
        val shake = Shake()
        var n = 0
        for (i in 0 until (seconds * 50).toInt()) {
            val t = i / 50.0
            if (shake.feel((g * sin(2 * PI * hz * t)).toFloat(), 0f, 9.81f, (t * 1000).toLong())) n++
        }
        return n
    }

    @Test fun aShakeIsFelt() = assertTrue(feel(25.0, 3.5, 1.2) >= 1)

    @Test fun restWalkingAndTurningOverAreNot() {
        assertEquals(0, feel(0.0, 1.0, 10.0))
        assertEquals(0, feel(5.0, 2.0, 30.0))   // walking
        assertEquals(0, feel(14.0, 0.5, 4.0))   // turning over, one hard move each way
    }

    @Test fun gravityTurningRoundIsNotAShake() {
        val shake = Shake()
        for (i in 0..100) {  // laid face down over two seconds
            val a = PI * i / 100
            assertFalse(shake.feel((9.81 * sin(a)).toFloat(), 0f, (9.81 * kotlin.math.cos(a)).toFloat(), i * 20L))
        }
    }
}
