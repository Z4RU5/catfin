package io.github.z4ru5.catfin

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.ExistingWorkPolicy
import androidx.work.ForegroundInfo
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.TimeUnit

/**
 * What is downloaded to the phone: the app's own files, under files/offline/<file id>/ ("main" and, next to it, the
 * subtitles and the cover by name). The page keeps the list with titles and places (offline.js); here are the files
 * and how far each has come. They go on with the app closed, and from where they were after a lost network.
 */
object Downloads {
    const val MAIN = "main"
    private const val CHANNEL = "downloads"
    private val ID = Regex("[0-9a-f]{16}")
    private val NAME = Regex("[A-Za-z0-9_-][A-Za-z0-9._-]{0,80}")
    private lateinit var app: Context
    private val prefs by lazy { app.getSharedPreferences("downloads", Context.MODE_PRIVATE) }
    private val main = Handler(Looper.getMainLooper())

    /** Set by the open page, which is first told how everything stands by now. */
    var watcher: ((JSONObject) -> Unit)? = null
        set(w) {
            field = w
            if (w != null) prefs.all.keys.forEach { fid -> job(fid)?.let { w(slim(it)) } }
        }

    fun init(context: Context) {
        app = context
        context.getSystemService(NotificationManager::class.java)
            .createNotificationChannel(NotificationChannel(CHANNEL, "Downloads", NotificationManager.IMPORTANCE_LOW))
    }

    private fun folder(c: Context, fid: String) = File(c.filesDir, "offline/$fid")
    fun file(c: Context, fid: String, name: String) = File(folder(c, fid), name)

    /** {fid, title, size, files: [{url, name}]}: from the page */
    fun start(job: JSONObject) {
        val fid = job.getString("fid")
        require(ID.matches(fid))
        prefs.edit().putString(fid, job.put("state", "downloading").put("done", 0).toString()).apply()
        WorkManager.getInstance(app).enqueueUniqueWork("dl-$fid", ExistingWorkPolicy.REPLACE, OneTimeWorkRequestBuilder<DownloadWorker>()
            .setInputData(workDataOf("fid" to fid))
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setBackoffCriteria(BackoffPolicy.LINEAR, 10, TimeUnit.SECONDS).build())
    }

    fun remove(fid: String) {
        if (!ID.matches(fid)) return
        WorkManager.getInstance(app).cancelUniqueWork("dl-$fid")
        prefs.edit().remove(fid).apply()
        folder(app, fid).deleteRecursively()
    }

    fun job(fid: String): JSONObject? = prefs.getString(fid, null)?.let { JSONObject(it) }

    fun tell(fid: String, patch: JSONObject.() -> Unit) {
        val j = (job(fid) ?: return).apply(patch)  // (removed meanwhile: nothing to tell)
        prefs.edit().putString(fid, j.toString()).apply()
        main.post { watcher?.invoke(slim(j)) }
    }

    private fun slim(j: JSONObject) = JSONObject().put("fid", j.getString("fid")).put("state", j.getString("state")).put("done", j.optLong("done")).put("total", j.optLong("size")).put("why", j.optString("why"))

    fun all(): JSONObject = JSONObject().apply { prefs.all.keys.forEach { fid -> job(fid)?.let { put(fid, slim(it)) } } }

    /** The page asks for /offline/<file id>[/<name>]: from the phone's own files, with the range the player wants. */
    fun answer(req: WebResourceRequest): WebResourceResponse? {
        val path = req.url.path ?: return null
        if (!path.startsWith("/offline/")) return null
        val parts = path.removePrefix("/offline/").split("/")
        val fid = parts[0]
        val name = parts.getOrElse(1) { MAIN }
        val f = file(app, fid, name)
        if (parts.size > 2 || !ID.matches(fid) || !NAME.matches(name) || !f.isFile) return WebResourceResponse("text/plain", "utf-8", 404, "Not Found", emptyMap(), "not downloaded".byteInputStream())
        val type = if (name == MAIN) job(fid)?.optString("mime")?.ifEmpty { null } ?: "video/mp4" else if (name.endsWith(".vtt")) "text/vtt" else if (name.endsWith(".jpg")) "image/jpeg" else "application/octet-stream"
        val size = f.length()
        val m = Regex("bytes=(\\d*)-(\\d*)").matchEntire((req.requestHeaders["Range"] ?: req.requestHeaders["range"] ?: "").trim())
        val (a, z) = m?.destructured ?: return respond(type, 200, "OK", mapOf("Content-Length" to "$size"), FileInputStream(f))
        var first = a.toLongOrNull() ?: 0
        var last = z.toLongOrNull() ?: (size - 1)
        if (a.isEmpty() && z.isNotEmpty()) {
            first = maxOf(0, size - z.toLong())
            last = size - 1
        }
        last = minOf(last, size - 1)
        if (first > last) return WebResourceResponse(type, null, 416, "Range Not Satisfiable", mapOf("Content-Range" to "bytes */$size"), "".byteInputStream())
        return respond(type, 206, "Partial Content", mapOf("Content-Range" to "bytes $first-$last/$size", "Content-Length" to "${last - first + 1}"), Part(f, first, last - first + 1))
    }

    private fun respond(type: String, code: Int, word: String, headers: Map<String, String>, body: InputStream) =
        WebResourceResponse(type, if (type == "text/vtt") "utf-8" else null, code, word, headers + mapOf("Accept-Ranges" to "bytes", "Cache-Control" to "no-store"), body)

    /**
     * A stretch of a file. WebView, given an answer to a range request, skips to the range's start by itself, as if it
     * had been handed the whole file. This one stands there already, so that skipping is nodded through; and it doesn't
     * say how much there is (available() counts in 32 bits, films are bigger), the headers do.
     */
    private class Part(f: File, first: Long, private var left: Long) : InputStream() {
        private val s = FileInputStream(f).apply { channel.position(first) }
        private var owed = first
        override fun available() = 0
        override fun skip(n: Long): Long {
            if (owed > 0) return minOf(n, owed).also { owed -= it }
            return s.skip(minOf(n, left)).also { left -= it }
        }
        override fun read(): Int = if (left <= 0) -1 else s.read().also { if (it >= 0) left-- }
        override fun read(b: ByteArray, off: Int, len: Int): Int {
            owed = 0
            if (left <= 0) return -1
            return s.read(b, off, minOf(len.toLong(), left).toInt()).also { if (it > 0) left -= it }
        }
        override fun close() = s.close()
    }

    fun notification(c: Context, j: JSONObject, done: Long): Notification {
        val size = j.optLong("size")
        return Notification.Builder(c, CHANNEL).setSmallIcon(R.drawable.ic_notify).setContentTitle(j.optString("title")).setContentText("Downloading")
            .setProgress(1000, if (size > 0) (1000 * done / size).toInt().coerceIn(0, 1000) else 0, size <= 0).setOngoing(true).setOnlyAlertOnce(true)
            .setContentIntent(PendingIntent.getActivity(c, 1, Intent(c, MainActivity::class.java).putExtra("go", "downloads"), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
            .build()
    }
}

class DownloadWorker(context: Context, params: WorkerParameters) : Worker(context, params) {
    private val fid = params.inputData.getString("fid")!!
    private val note = fid.hashCode()

    override fun doWork(): Result = synchronized(ONE) {  // one after the other: the first is there soonest
        val job = Downloads.job(fid) ?: return Result.success()
        if (isStopped) return Result.retry()
        show(job, job.optLong("done"))
        try {
            val files = job.getJSONArray("files")
            for (i in 0 until files.length()) fetch(job, files.getJSONObject(i).getString("url"), files.getJSONObject(i).getString("name"))
            Downloads.tell(fid) { put("state", "done").put("done", optLong("size")) }
            Result.success()
        } catch (e: Web.Refused) {
            fail("error ${e.code}")
        } catch (_: IOException) {  // (the network, or stopped by Android: on from here the next time)
            if (applicationContext.filesDir.usableSpace < 50_000_000) fail("the phone is full") else Result.retry()
        }
    }

    private fun fail(why: String): Result {
        Downloads.tell(fid) { put("state", "failed").put("why", why) }
        return Result.failure()
    }

    private fun show(job: JSONObject, done: Long) {
        // (begun again in the background, Android may refuse the notification: then it runs without one)
        runCatching { setForegroundAsync(ForegroundInfo(note, Downloads.notification(applicationContext, job, done), ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)).get() }
    }

    private fun fetch(job: JSONObject, url: String, name: String) {
        val out = Downloads.file(applicationContext, fid, name)
        if (out.exists()) return
        out.parentFile!!.mkdirs()
        val part = File(out.path + ".part")
        val main = name == Downloads.MAIN
        val c = Web.open(applicationContext, url)
        try {
            val have = part.length()
            if (have > 0) c.setRequestProperty("Range", "bytes=$have-")
            val code = c.responseCode
            if (code == 416) {  // (the file changed, or this was all of it)
                part.delete()
                throw IOException("again from the start")
            }
            if (code != 200 && code != 206) {
                if (!main) return  // (a book without its cover is still a book)
                throw Web.Refused(code)
            }
            val from = if (code == 206) have else 0L
            val total = from + c.contentLengthLong
            if (main && total != job.optLong("size")) {
                part.delete()
                throw Web.Refused(409)  // (not the file the page asked for any more)
            }
            var done = from
            var told = 0L
            java.io.FileOutputStream(part, from > 0).use { f ->
                c.inputStream.use { s ->
                    val buf = ByteArray(256 * 1024)
                    while (true) {
                        if (isStopped) throw IOException("stopped")
                        val n = s.read(buf)
                        if (n < 0) break
                        f.write(buf, 0, n)
                        done += n
                        if (main && SystemClock.elapsedRealtime() - told > 1000) {
                            told = SystemClock.elapsedRealtime()
                            Downloads.tell(fid) { put("done", done) }
                            show(job, done)
                        }
                    }
                }
            }
            if (done != total) throw IOException("cut short")
            if (!part.renameTo(out)) throw IOException("can't rename")
        } finally {
            c.disconnect()
        }
    }

    private companion object {
        val ONE = Any()
    }
}
