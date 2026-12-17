package io.github.z4ru5.catfin

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.os.VibrationEffect
import android.os.Vibrator
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDate
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/** A book as the page handed it over (books.js, open()). Times in seconds. */
class Book(val json: JSONObject) {
    val id: String = json.getString("id")
    val title: String = json.optString("title")
    val author: String = json.optString("author")
    val duration = json.getDouble("duration")
    val file: String = json.getString("file")
    val cover: String? = json.optString("cover").takeIf { it.isNotEmpty() }
    private val list: JSONArray = json.getJSONArray("chapters")
    val starts = DoubleArray(list.length()) { list.getJSONObject(it).getDouble("start") }
    fun end(i: Int) = list.getJSONObject(i).getDouble("end")
    fun name(i: Int): String = list.getJSONObject(i).optString("name")
}

/** A running sleep timer: so many minutes, with `left` seconds to go, or to the `end` of a chapter. */
class Sleep(val minutes: Int, val from: Double, var left: Double, var end: Double?)

/** The timer's last run: where it was set, when, and where it stopped the book (null: it hasn't). The page asks from it. */
class Dozed(val id: String, val from: Double, val at: Long, val minutes: Int, val stop: Double?) {
    fun json() = JSONObject().put("id", id).put("from", from).put("at", at).put("len", len(minutes)).apply { if (stop != null) put("stop", stop) }

    companion object {
        fun len(minutes: Int): Any = if (minutes == Night.CHAPTER) "chapter" else minutes
        fun minutes(len: Any?): Int = (len as? Number)?.toInt() ?: len?.toString()?.toIntOrNull() ?: Night.CHAPTER
        fun of(j: JSONObject?) = j?.let { Dozed(it.getString("id"), it.getDouble("from"), it.getLong("at"), minutes(it.opt("len")), if (it.has("stop")) it.getDouble("stop") else null) }
    }
}

/**
 * The audiobook player. It lives as long as the app's process and does by itself everything that must go on with the
 * screen off: playing, the sleep timer with its fade, feeling a shake, saving the place. The page (books.js) draws
 * what `state()` says and calls in through Bridge. The same rules as the page's own player in a browser; all of it on
 * the main thread.
 */
@SuppressLint("UnsafeOptInUsageError")
@androidx.annotation.OptIn(UnstableApi::class)
object BookPlayer : Player.Listener, SensorEventListener {
    private const val BOOK_END = 90.0

    private lateinit var app: Context
    private val prefs by lazy { app.getSharedPreferences("books", Context.MODE_PRIVATE) }
    private val main = Handler(Looper.getMainLooper())
    private val sensors by lazy { app.getSystemService(SensorManager::class.java) }
    private val lastCallLock by lazy { app.getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "catfin:shake").apply { setReferenceCounted(false) } }

    lateinit var exo: ExoPlayer
        private set
    var book: Book? = null
        private set
    var chapter = 0
        private set
    var set = JSONObject()
        private set
    private var base: Double? = null     // the server's time of the place we know; null: not known (offline)
    private var watched = false
    private var sleep: Sleep? = null
    private var dozed: Dozed? = null
    private var pausedAt = 0L
    private var savedAt = 0L
    private var savedPos = -1.0
    private var heard = 0.0
    private var beat = 0L
    private var callUntil = 0L
    private var feeling = false
    private val shake = Shake()
    private var failingSince = 0L
    private val notes = ArrayList<JSONObject>()  // things to tell the page once: "again", "over", "moved", "offline", "broken"

    /** Set by the open page; null while nobody looks. */
    var watcher: ((JSONObject) -> Unit)? = null
        set(w) {
            field = w
            if (w != null && ::exo.isInitialized) beatOn()
        }

    fun init(context: Context) {
        app = context.applicationContext
        set = JSONObject(prefs.getString("set", "{}")!!)
        dozed = prefs.getString("dozed", null)?.let { runCatching { Dozed.of(JSONObject(it)) }.getOrNull() }
        exo = ExoPlayer.Builder(app)
            .setAudioAttributes(AudioAttributes.Builder().setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_SPEECH).build(), true)
            .setHandleAudioBecomingNoisy(true)
            .setWakeMode(C.WAKE_MODE_NETWORK)
            // a long stretch ahead: a gap in the network is not heard, and the radio may sleep in between
            .setLoadControl(DefaultLoadControl.Builder().setBufferDurationsMs(300_000, 900_000, 1_500, 3_000).setTargetBufferBytes(64 * 1024 * 1024).build())
            .build()
        exo.trackSelectionParameters = exo.trackSelectionParameters.buildUpon()
            .setTrackTypeDisabled(C.TRACK_TYPE_VIDEO, true).setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true).build()  // (a book's cover and chapter names)
        exo.addListener(this)
    }

    private fun minutesOf(key: String, or: Int) = set.optInt(key, or)
    private val speed get() = set.optDouble("speed", 1.0)
    private val awake get() = minutesOf("againMin", 10) * 60_000L    // play pressed this soon after the timer stopped: still awake, the same timer again
    private val lastCall get() = minutesOf("shakeMin", 3) * 60_000L  // so long after it stopped a shake still brings the book back (10 at most: then Android puts the app to sleep)
    fun step(key: String, or: Int) = set.optInt(key, or).toDouble()

    // ---------- opening, playing
    val position: Double get() = if (book == null) 0.0 else max(0L, exo.currentPosition) / 1000.0

    fun open(j: JSONObject) {
        if (book != null) {
            exo.pause()
            save()
        }
        val b = Book(j)
        book = b
        base = if (j.isNull("base")) null else j.getDouble("base")
        watched = j.optBoolean("watched")
        pausedAt = j.optLong("paused_at")
        heard = 0.0
        sleep = null
        failingSince = 0
        val pos = j.optDouble("position", 0.0)
        savedPos = pos
        chapter = Night.chapterAt(b.starts, pos)
        prefs.edit().putString("book", j.toString()).apply()
        exo.volume = 1f
        exo.setMediaItem(item(b), (pos * 1000).toLong())
        exo.setPlaybackSpeed(speed.toFloat())
        exo.prepare()
        feel()
        push()
    }

    /** The last book, at the last place this phone knows: for a headphone button when the app was closed. */
    fun reopen(): Boolean {
        if (book != null) return true
        val j = prefs.getString("book", null) ?: return false
        return runCatching {
            open(JSONObject(j).put("position", prefs.getFloat("pos", 0f).toDouble()).put("paused_at", prefs.getLong("pausedAt", 0)))
        }.isSuccess
    }

    fun item(b: Book): MediaItem {
        val art = b.json.optString("cover_file").takeIf { it.isNotEmpty() }?.let { Uri.fromFile(Downloads.file(app, b.file, it)) } ?: b.cover?.let { Uri.parse(Web.base(app) + it) }
        val local = Downloads.file(app, b.file, Downloads.MAIN)
        return MediaItem.Builder()
            .setMediaId(b.id)
            .setUri(if (b.json.optBoolean("offline") && local.exists()) Uri.fromFile(local) else Uri.parse(Web.base(app) + "/media/" + b.file))
            .setMediaMetadata(MediaMetadata.Builder().setTitle(b.name(chapter)).setArtist(b.title).setAlbumTitle(b.title).setAlbumArtist(b.author)
                .setArtworkUri(art).setMediaType(MediaMetadata.MEDIA_TYPE_AUDIO_BOOK_CHAPTER).build())
            .build()
    }

    fun start() {
        val b = book ?: return
        app.startService(Intent(app, BookService::class.java))
        val now = System.currentTimeMillis()
        val away = now - pausedAt
        val d = dozed
        if (!exo.playWhenReady && set.optBoolean("soft", true) && pausedAt > 0 && position > 30) {
            val step = Night.stepBack(away, step("softSec", 30))
            if (step > 0) go(position - step)
        }
        if (sleep != null && away > awake && !exo.playWhenReady) sleep = null  // (paused by hand long ago: that evening is over)
        if (set.optBoolean("again", true) && d != null && d.stop != null && d.id == b.id && now - d.at < awake && sleep == null) {
            go(max(d.from, position - Night.fade(d.minutes, minutesOf("fade", 3)) * speed / 3))  // (the end of the fade was too quiet to follow)
            setSleep(d.minutes)
            note("again")
        } else if (sleep != null && dozed == null) doze(Dozed(b.id, sleep!!.from, now, sleep!!.minutes, null))
        stir()
        if (exo.playbackState == Player.STATE_ENDED || position > b.duration - 1) go(0.0)
        if (exo.playbackState == Player.STATE_IDLE) exo.prepare()
        exo.play()
        beat = SystemClock.elapsedRealtime()
        beatOn()
        feel()
        push()
    }

    fun pause() {
        if (!exo.playWhenReady) return
        exo.pause()
        if (sleep != null) doze(null)
        paused()
    }

    private fun paused() {
        pausedAt = System.currentTimeMillis()
        save()
        feel()
        push()
    }

    /** `keep` false: it is being marked as finished or not, and its place must not come after that. */
    fun close(keep: Boolean) {
        val b = book ?: return
        exo.pause()
        if (keep) save() else {
            Saver.forget(b.id)
            places().let { it.remove(b.id); prefs.edit().putString("places", it.toString()).apply() }
        }
        exo.stop()
        exo.clearMediaItems()
        book = null
        sleep = null
        prefs.edit().remove("book").apply()
        feel()
        push()
        app.stopService(Intent(app, BookService::class.java))
    }

    private fun go(t: Double) {
        val b = book ?: return
        exo.seekTo((t.coerceIn(0.0, max(0.0, b.duration - 0.5)) * 1000).toLong())
        turnPage()
    }

    fun seek(t: Double) {
        go(t)
        save()
        push()
    }

    fun skip(d: Double) {
        stir()
        seek(position + d)
    }

    fun settings(j: JSONObject) {
        set = j
        prefs.edit().putString("set", j.toString()).apply()
        if (book != null) exo.setPlaybackSpeed(speed.toFloat())
        feel()
        push()
    }

    /** Another device went on from here: its place and its time. */
    fun adopt(t: Double, time: Double) {
        base = time
        val from = position
        if (t > 30 && abs(t - from) > 10) {
            go(t)
            savedPos = t
            note("moved", from)
        }
        push()
    }

    // ---------- the sleep timer
    fun setSleep(minutes: Int?) {
        val b = book ?: return
        exo.volume = 1f
        val t = position
        sleep = when (minutes) {
            null -> null
            Night.CHAPTER -> Sleep(minutes, t, 0.0, b.end(Night.chapterAt(b.starts, t)))
            else -> Sleep(minutes, t, minutes * 60.0, null)
        }
        doze(sleep?.let { Dozed(b.id, t, System.currentTimeMillis(), it.minutes, null) })
        callUntil = 0
        feel()
        push()
    }

    fun moreSleep(seconds: Double) {
        sleep?.let { if (it.end == null) it.left += seconds }
        exo.volume = 1f
        push()
    }

    fun doze(d: Dozed?) {
        dozed = d
        prefs.edit().apply { if (d == null) remove("dozed") else putString("dozed", d.json().toString()) }.apply()
    }

    /** Still awake: a button pressed while it fades (the lock screen's and the headphones' too) starts the timer over. */
    fun stir() {
        val s = sleep ?: return
        if (s.end == null && s.left < Night.fade(s.minutes, minutesOf("fade", 3))) {
            setSleep(s.minutes)
            note("over")
        }
    }

    private fun sleepLeft(s: Sleep) = s.end?.let { max(0.0, (it - position) / speed) } ?: s.left

    private fun sleepTick(dt: Double) {
        val s = sleep ?: return
        val b = book ?: return
        val t = position
        val end = s.end
        if (end == null) s.left -= dt
        else if (t > end + 2 || t < s.from - 2) s.end = b.end(Night.chapterAt(b.starts, t))  // (jumped: the chapter you are in now)
        val left = sleepLeft(s)
        if (left > 0.15) {
            exo.volume = Night.volume(left, Night.fade(s.minutes, minutesOf("fade", 3)))
            return
        }
        sleep = null
        exo.pause()
        doze(Dozed(b.id, s.from, System.currentTimeMillis(), s.minutes, position))
        exo.volume = 1f
        if (set.optBoolean("shake", true)) {
            val call = lastCall
            callUntil = SystemClock.elapsedRealtime() + call
            lastCallLock.acquire(call)
            main.postDelayed({ feel() }, call + 100)
        }
        paused()
    }

    // ---------- a shake starts the timer over, or brings the book back just after it stopped
    private fun feel() {
        val on = set.optBoolean("shake", true) && book != null &&
            ((sleep != null && exo.playWhenReady) || (sleep == null && !exo.playWhenReady && SystemClock.elapsedRealtime() < callUntil))
        if (on == feeling) return
        feeling = on
        if (on) {
            shake.reset()
            sensors.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)?.let { sensors.registerListener(this, it, 20_000, main) }
        } else {
            sensors.unregisterListener(this)
            if (lastCallLock.isHeld) lastCallLock.release()
        }
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit
    override fun onSensorChanged(e: SensorEvent) {
        if (shake.feel(e.values[0], e.values[1], e.values[2], e.timestamp / 1_000_000)) shaken()
    }

    fun shaken() {
        val s = sleep
        val d = dozed
        if (s != null) setSleep(s.minutes)
        else if (d != null && d.id == book?.id) {
            go(max(d.from, position - Night.fade(d.minutes, minutesOf("fade", 3)) * speed / 3))
            setSleep(d.minutes)
            pausedAt = System.currentTimeMillis()  // (no step back on top of that one)
            start()
        } else return
        app.getSystemService(Vibrator::class.java)
            .vibrate(VibrationEffect.createOneShot(90, VibrationEffect.DEFAULT_AMPLITUDE), android.media.AudioAttributes.Builder().setUsage(android.media.AudioAttributes.USAGE_MEDIA).build())  // (as a tap's buzz it would hang on the phone's touch setting)
        note("over")
        push()
    }

    // ---------- the clock: while it plays
    private val tick = Runnable { tick() }
    private fun beatOn() {
        main.removeCallbacks(tick)
        tick.run()
    }

    private fun tick() {
        val t = SystemClock.elapsedRealtime()
        val dt = min(10.0, (t - beat) / 1000.0)
        beat = t
        val seen = watcher != null
        if (exo.isPlaying) {
            failingSince = 0
            heard += dt
            sleepTick(dt)
            if (System.currentTimeMillis() - savedAt > (if (seen) 15_000 else 60_000)) save()
            turnPage()
        }
        if (seen) push()
        if (!exo.playWhenReady) return
        val close = sleep?.let { sleepLeft(it) < 6 } ?: false
        main.postDelayed(tick, if (seen || close) 250 else 1000)
    }

    /** The chapter is what the lock screen shows as the track: told when another one begins. */
    private fun turnPage() {
        val b = book ?: return
        val i = Night.chapterAt(b.starts, position)
        if (i == chapter) return
        chapter = i
        if (exo.mediaItemCount > 0) exo.replaceMediaItem(0, exo.getMediaItemAt(0).let { it.buildUpon().setMediaMetadata(it.mediaMetadata.buildUpon().setTitle(b.name(i)).build()).build() })
    }

    override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
        // (another app took the sound for good, or the headphones came out: as if paused by hand)
        if (!playWhenReady && reason != Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST && book != null) {
            if (sleep != null) doze(null)
            paused()
        }
    }

    override fun onPlaybackStateChanged(state: Int) {
        if (state == Player.STATE_ENDED && book != null) {
            sleep = null
            doze(null)
            exo.pause()
            paused()
        }
        push()
    }

    // the network went: try again by itself for a while, longer apart each time; a broken file is said at once
    override fun onPlayerError(e: PlaybackException) {
        val network = e.errorCode in 2000..2999 && e.errorCode != PlaybackException.ERROR_CODE_IO_FILE_NOT_FOUND
        val now = SystemClock.elapsedRealtime()
        if (failingSince == 0L) failingSince = now
        if (network && exo.playWhenReady && now - failingSince < 900_000) {
            main.postDelayed({ if (exo.playWhenReady && exo.playbackState == Player.STATE_IDLE) exo.prepare() }, min(30_000L, 2_000 + (now - failingSince) / 2))
        } else {
            note(if (network) "offline" else "broken")
            exo.pause()
            paused()
        }
        push()
    }

    /** The network is back. */
    fun online() {
        if (book != null && exo.playWhenReady && exo.playbackState == Player.STATE_IDLE) exo.prepare()
    }

    // ---------- the place, and the time listened
    private fun save() {
        val b = book ?: return
        val pos = position
        val part = heard.roundToInt()
        prefs.edit().putFloat("pos", pos.toFloat()).putLong("pausedAt", System.currentTimeMillis())
            .putString("places", places().put(b.id, JSONArray(listOf(pos, b.duration))).toString()).apply()
        if (abs(pos - savedPos) < 0.5 && part == 0) return
        savedPos = pos
        savedAt = System.currentTimeMillis()
        heard -= part
        Saver.add(JSONObject().put("item", b.id).put("position", pos).put("duration", b.duration).put("device", Web.device(app))
            .put("base", base ?: JSONObject.NULL).put("heard", part).put("day", LocalDate.now().toString()))
    }

    /** Where each book is that was played here: the page, which may not have been open, catches up from it. */
    fun places() = JSONObject(prefs.getString("places", "{}")!!)

    /** What the server answered to a save of `id`. */
    fun saved(id: String, r: JSONObject) {
        if (book?.id != id) return
        watched = r.optBoolean("watched")
        val time = r.optDouble("updated_at", 0.0)
        if (r.optBoolean("stale")) return adopt(r.getDouble("position"), time)
        if (time > (base ?: 0.0)) base = time
        push()
    }

    // ---------- what the page sees
    private fun note(kind: String, pos: Double? = null) {
        if (watcher != null) notes.add(JSONObject().put("kind", kind).apply { if (pos != null) put("pos", pos) })
    }

    fun push() {
        watcher?.invoke(state())
    }

    fun state(): JSONObject {
        val b = book
        val s = sleep
        val j = JSONObject().put("id", b?.id ?: JSONObject.NULL).put("pos", position).put("paused", !exo.playWhenReady).put("speed", speed)
            .put("waiting", exo.playWhenReady && !exo.isPlaying).put("ended", exo.playbackState == Player.STATE_ENDED).put("volume", exo.volume.toDouble())
            .put("duration", b?.duration ?: 0.0).put("base", base ?: JSONObject.NULL).put("watched", watched).put("pausedAt", pausedAt)
            .put("started", b != null && position > 30 && position < b.duration - BOOK_END)
            .put("dozed", dozed?.json() ?: JSONObject.NULL).put("feeling", feeling)
            .put("sleep", if (s == null) JSONObject.NULL else JSONObject().put("from", s.from).put("len", Dozed.len(s.minutes)).put("left", sleepLeft(s)).apply { s.end?.let { put("end", it) } })
        if (notes.isNotEmpty()) {
            j.put("notes", JSONArray(notes))
            notes.clear()
        }
        return j
    }
}
