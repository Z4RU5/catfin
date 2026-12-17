package io.github.z4ru5.catfin

import kotlin.math.min
import kotlin.math.pow
import kotlin.math.sqrt

/** The sleep timer's sums, without anything of Android in them (tested in NightTest). */
object Night {
    const val CHAPTER = 0  // a timer of this many minutes: to the end of the chapter

    /** Seconds it gets quieter over: the last minutes, at most 40% of a short timer; a chapter is heard to its end. */
    fun fade(minutes: Int, fadeMinutes: Int): Double =
        if (minutes == CHAPTER) 2.0 else min(fadeMinutes * 60.0, minutes * 60 * 0.4)

    fun volume(left: Double, fade: Double): Float =
        (left / fade).coerceIn(0.0, 1.0).pow(1.5).coerceAtLeast(0.02).toFloat()

    fun chapterAt(starts: DoubleArray, t: Double): Int {
        var i = 0
        while (i + 1 < starts.size && starts[i + 1] <= t + 0.25) i++
        return i
    }

    /** How far play steps back after a pause: `most` seconds after a day, half after an hour, a sixth after a minute. */
    fun stepBack(awayMs: Long, most: Double): Double = when {
        awayMs > 86_400_000 -> most
        awayMs > 3_600_000 -> most / 2
        awayMs > 60_000 -> most / 6
        else -> 0.0
    }
}

/**
 * A shake: four hard swings, each against the one before, within a good second. Turning over in bed is one or two, and
 * picking the phone up is slower than that. Fed with the plain accelerometer; gravity is taken out here.
 */
class Shake(private val hard: Double = 11.0, private val swings: Int = 4, private val withinMs: Long = 1300) {
    private val rest = DoubleArray(3)
    private var started = false
    private val way = DoubleArray(3)
    private val times = ArrayDeque<Long>()

    fun reset() {
        started = false
        times.clear()
    }

    fun feel(x: Float, y: Float, z: Float, ms: Long): Boolean {
        val v = doubleArrayOf(x.toDouble(), y.toDouble(), z.toDouble())
        if (!started) {
            v.copyInto(rest)
            started = true
            return false
        }
        val a = DoubleArray(3)
        for (i in 0..2) {
            rest[i] = rest[i] * 0.95 + v[i] * 0.05
            a[i] = v[i] - rest[i]
        }
        if (sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2]) < hard) return false
        while (times.isNotEmpty() && ms - times.first() > withinMs) times.removeFirst()
        if (times.isNotEmpty() && a[0] * way[0] + a[1] * way[1] + a[2] * way[2] >= 0) return false
        a.copyInto(way)
        times.addLast(ms)
        if (times.size < swings) return false
        times.clear()
        return true
    }
}
