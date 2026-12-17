package io.github.z4ru5.catfin

import android.app.Application
import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.os.Handler
import android.os.Looper
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

class CatfinApplication : Application() {
    override fun onCreate() {
        super.onCreate()
        BookPlayer.init(this)
        Saver.init(this)
        Downloads.init(this)
    }
}

/** The server: its address (from the build, or typed in once), and asking it things. */
object Web {
    private fun prefs(c: Context) = c.getSharedPreferences("web", Context.MODE_PRIVATE)

    fun base(c: Context): String = prefs(c).getString("server", null) ?: BuildConfig.SERVER
    fun setBase(c: Context, address: String) = prefs(c).edit().putString("server", address).apply()

    /** "catfin.example.net:8446/" as someone types it -> "https://catfin.example.net:8446"; null when it can't be one. */
    fun tidy(typed: String): String? {
        val t = typed.trim().trimEnd('/')
        val full = if ("://" in t) t else "https://$t"
        val url = runCatching { URL(full) }.getOrNull() ?: return null
        if (url.host.isNullOrEmpty() || !(url.protocol == "https" || url.protocol == "http" && url.host == "localhost")) return null
        return url.protocol + "://" + url.host + (if (url.port > 0) ":" + url.port else "")
    }

    /** This phone as the server knows it: one name for good, so its own saves never count as another device's. */
    fun device(c: Context): String = prefs(c).run {
        getString("device", null) ?: ("Phone#a" + (1..6).map { "abcdefghijklmnopqrstuvwxyz0123456789".random() }.joinToString("")).also { edit().putString("device", it).apply() }
    }

    fun open(c: Context, path: String): HttpURLConnection = (URL(base(c) + path).openConnection() as HttpURLConnection).apply {
        connectTimeout = 10_000
        readTimeout = 30_000
        useCaches = false
        setRequestProperty("Accept-Encoding", "identity")
    }

    class Refused(val code: Int) : IOException("HTTP $code")

    /** A write, with what the server wants to see on one (server/security.py, own_fetch): this app is its own page. */
    fun post(c: Context, path: String, body: JSONObject): JSONObject = open(c, path).run {
        try {
            requestMethod = "POST"
            doOutput = true
            setRequestProperty("Content-Type", "application/json")
            setRequestProperty("X-Catfin", "1")
            setRequestProperty("Origin", base(c))
            setRequestProperty("Sec-Fetch-Site", "same-origin")
            outputStream.use { it.write(body.toString().toByteArray()) }
            if (responseCode != 200) throw Refused(responseCode)
            JSONObject(inputStream.use { it.readBytes().decodeToString() })
        } finally {
            disconnect()
        }
    }
}

/**
 * The places to save. Each is written down first, one per book (the time listened adds up), and leaves the list only
 * when the server has it: so a night without a network is not lost, nor is the app being closed.
 */
object Saver {
    private lateinit var app: Context
    private val prefs by lazy { app.getSharedPreferences("saves", Context.MODE_PRIVATE) }
    private val worker = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())

    fun init(context: Context) {
        app = context
        context.getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                main.postDelayed({
                    flush()
                    BookPlayer.online()
                }, 1500)  // (the VPN needs a moment)
            }
        })
        flush()
    }

    @Synchronized private fun put(body: JSONObject) {
        val id = body.getString("item")
        prefs.getString(id, null)?.let { body.put("heard", body.optInt("heard") + JSONObject(it).optInt("heard")) }
        prefs.edit().putString(id, body.put("at", System.nanoTime()).toString()).commit()
    }

    /** Sent: off the list; a newer one that came in meanwhile stays, without the time that has just been counted. */
    @Synchronized private fun done(id: String, sent: JSONObject) {
        val now = JSONObject(prefs.getString(id, null) ?: return)
        if (now.getLong("at") == sent.getLong("at")) prefs.edit().remove(id).commit()
        else prefs.edit().putString(id, now.put("heard", now.optInt("heard") - sent.optInt("heard")).toString()).commit()
    }

    fun add(body: JSONObject) = worker.execute {
        put(body)
        send()
    }

    fun flush() = worker.execute { send() }

    fun forget(id: String) = synchronized(this) { prefs.edit().remove(id).commit() }

    private fun send() {
        for (id in prefs.all.keys.toList()) {
            val body = JSONObject(prefs.getString(id, null) ?: continue)
            try {
                val r = Web.post(app, "/api/progress", JSONObject(body.toString()).apply { remove("at") })
                done(id, body)
                main.post { BookPlayer.saved(id, r) }
            } catch (e: Web.Refused) {
                if (e.code == 400 || e.code == 404) done(id, body) else return  // (a book that is gone; anything else: later)
            } catch (_: IOException) {
                return
            }
        }
    }
}
