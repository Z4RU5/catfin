package io.github.z4ru5.catfin

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.ActivityInfo
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.ViewTreeObserver
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.ServiceWorkerClient
import android.webkit.ServiceWorkerController
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.core.content.FileProvider
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/** Catfin's pages, from your server, in a window of their own; what a page can't do itself it asks for through Bridge. */
class MainActivity : Activity() {
    private lateinit var root: FrameLayout
    private var web: WebView? = null
    private var note: View? = null
    private var seen = false
    private var casting = false
    private var opened = false  // there is something to see: until then Android's start screen (the logo) stays

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        root = FrameLayout(this).apply { setBackgroundColor(getColor(R.color.ground)) }
        setContentView(root)
        root.viewTreeObserver.addOnPreDrawListener(object : ViewTreeObserver.OnPreDrawListener {
            override fun onPreDraw(): Boolean {
                if (opened) root.viewTreeObserver.removeOnPreDrawListener(this)
                return opened
            }
        })
        root.postDelayed({ opened() }, 4000)  // (never stuck on it)
        requestedOrientation = upright
        if (Web.base(this).isEmpty()) ask("Where is your Catfin?", "Its address, as you open it in a browser.") else show(page(intent))
    }

    private fun opened() {
        opened = true
        root.invalidate()
    }

    private fun page(i: Intent?) = when (i?.getStringExtra("go")) {
        "listen" -> BookPlayer.book?.let { "#/listen/" + it.id } ?: "#/books"
        "downloads" -> "#/downloads"
        else -> ""
    }

    override fun onNewIntent(i: Intent) {
        super.onNewIntent(i)
        val to = page(i)
        if (to.isNotEmpty()) web?.evaluateJavascript("if (location.hash !== ${JSONObject.quote(to)}) location.hash = ${JSONObject.quote(to)}", null)
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun show(hash: String = "") {
        val home = Uri.parse(Web.base(this))
        root.removeAllViews()
        note = null
        casting = false  // (the new page says so again)
        web?.destroy()
        if (BuildConfig.DEBUG) WebView.setWebContentsDebuggingEnabled(true)
        val w = WebView(this)
        web = w
        w.setBackgroundColor(getColor(R.color.ground))
        w.overScrollMode = View.OVER_SCROLL_NEVER
        w.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            allowFileAccess = false
            allowContentAccess = false
            textZoom = 100
            userAgentString = "$userAgentString CatfinApp/${BuildConfig.VERSION_CODE}"
        }
        w.addJavascriptInterface(Bridge(), "CatfinApp")  // (only Catfin's own pages are ever opened here: see shouldOverrideUrlLoading, and its CSP)
        w.webChromeClient = object : WebChromeClient() {}
        w.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(view: WebView, req: WebResourceRequest) = Downloads.answer(req)
            override fun shouldOverrideUrlLoading(view: WebView, req: WebResourceRequest): Boolean {
                val u = req.url
                if (u.scheme == home.scheme && u.authority == home.authority) return false
                if (u.scheme == "https" || u.scheme == "http") runCatching { startActivity(Intent(Intent.ACTION_VIEW, u)) }
                return true
            }
            override fun onPageCommitVisible(view: WebView, url: String) = opened()
            override fun onReceivedError(view: WebView, req: WebResourceRequest, e: WebResourceError) {
                if (req.isForMainFrame) ask("Can’t reach Catfin", "Is the phone online, and Tailscale on?")
            }
            override fun onReceivedHttpError(view: WebView, req: WebResourceRequest, r: WebResourceResponse) {
                if (req.isForMainFrame) ask("Catfin said no", if (r.statusCode == 403) "It answers only to its owner, over Tailscale. Is this phone signed in with the right account?" else "Error ${r.statusCode}. Try again in a moment.")
            }
            override fun onRenderProcessGone(view: WebView, d: RenderProcessGoneDetail): Boolean {
                web = null  // (Android took its memory back: a fresh one, at the same page)
                val at = Uri.parse(view.url ?: "").fragment
                view.destroy()
                show(if (at != null) "#$at" else "")
                return true
            }
        }
        ServiceWorkerController.getInstance().setServiceWorkerClient(object : ServiceWorkerClient() {
            override fun shouldInterceptRequest(req: WebResourceRequest) = Downloads.answer(req)
        })
        root.addView(w, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        w.loadUrl("$home/$hash")
        if (seen) look(true)
    }

    // ---------- when there is no page to show: what is wrong, try again, another address
    private fun ask(title: String, text: String) {
        opened()
        note?.let { root.removeView(it) }
        val dp = resources.displayMetrics.density
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_VERTICAL
            setBackgroundColor(getColor(R.color.ground))
            setPadding((28 * dp).toInt(), 0, (28 * dp).toInt(), 0)
            isClickable = true
        }
        fun line(s: String, size: Float, color: Int, top: Int) = box.addView(TextView(this).apply {
            this.text = s
            textSize = size
            setTextColor(color)
            if (size > 20) typeface = android.graphics.Typeface.create("sans-serif", android.graphics.Typeface.BOLD)
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = (top * dp).toInt() })
        line(title, 24f, Color.WHITE, 0)
        line(text, 15f, 0xFF9A9AA2.toInt(), 8)
        val field = EditText(this).apply {
            setText(Web.base(this@MainActivity))
            hint = "https://"
            textSize = 16f
            isSingleLine = true
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_URI
        }
        box.addView(field, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = (22 * dp).toInt() })
        box.addView(Button(this).apply {
            this.text = if (Web.base(this@MainActivity).isEmpty()) "Open" else "Try again"
            isAllCaps = false
            setTextColor(Color.BLACK)
            backgroundTintList = android.content.res.ColorStateList.valueOf(Color.WHITE)
            setOnClickListener {
                val address = Web.tidy(field.text.toString())
                if (address == null) Toast.makeText(this@MainActivity, "That doesn’t look like an address", Toast.LENGTH_LONG).show()
                else {
                    Web.setBase(this@MainActivity, address)
                    show()
                }
            }
        }, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { topMargin = (14 * dp).toInt() })
        note = box
        root.addView(box, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
    }

    // ---------- seen or not: the page is told things only while someone can look
    private fun look(on: Boolean) {
        val w = web
        BookPlayer.watcher = if (on && w != null) { s -> w.evaluateJavascript("window.Native && Native.take($s)", null) } else null
        Downloads.watcher = if (on && w != null) { s -> w.evaluateJavascript("window.Native && Native.took($s)", null) } else null
    }

    override fun onStart() {
        super.onStart()
        seen = true
        if (note != null && Web.base(this).isNotEmpty()) show()  // (back from turning Tailscale on, say)
        web?.onResume()
        look(true)
    }

    override fun onStop() {
        super.onStop()
        seen = false
        look(false)
        web?.evaluateJavascript("window.Native && Native.left()", null)  // (a video stops when you leave; a book goes on)
        web?.onPause()
    }

    override fun onDestroy() {
        look(false)
        web?.destroy()
        web = null
        super.onDestroy()
    }

    @Deprecated("the plain way, and all that is needed here")
    override fun onBackPressed() {
        val w = web
        if (w != null && note == null && w.canGoBack()) w.goBack() else moveTaskToBack(true)
    }

    // While a TV plays, the volume buttons are the TV's, as with any cast app; a book playing on the phone keeps them.
    override fun dispatchKeyEvent(e: KeyEvent): Boolean {
        val by = when (e.keyCode) { KeyEvent.KEYCODE_VOLUME_UP -> 1; KeyEvent.KEYCODE_VOLUME_DOWN -> -1; else -> 0 }
        val w = web
        if (by == 0 || !casting || w == null || note != null || (BookPlayer.book != null && BookPlayer.exo.isPlaying)) return super.dispatchKeyEvent(e)
        if (e.action == KeyEvent.ACTION_DOWN) w.evaluateJavascript("window.Native && Native.key($by)", null)
        return true
    }

    // ---------- what the page may ask for
    private fun <T> onMain(or: T, what: () -> T): T {  // (the page waits for the answer; calls come in on WebView's own thread)
        var out = or
        val done = CountDownLatch(1)
        runOnUiThread {
            try {
                out = what()
            } finally {
                done.countDown()
            }
        }
        done.await(3, TimeUnit.SECONDS)
        return out
    }

    private fun books(what: () -> Unit): String = onMain("null") {
        what()
        BookPlayer.state().toString()
    }

    @Suppress("unused")
    inner class Bridge {
        @JavascriptInterface fun version() = BuildConfig.VERSION_CODE
        @JavascriptInterface fun device() = Web.device(this@MainActivity)

        // the book player: every call answers with the state after it
        @JavascriptInterface fun state() = books {}
        @JavascriptInterface fun open(book: String) = books { BookPlayer.open(JSONObject(book)) }
        @JavascriptInterface fun play() = books { BookPlayer.start() }
        @JavascriptInterface fun pause() = books { BookPlayer.pause() }
        @JavascriptInterface fun close(save: Boolean) = books { BookPlayer.close(save) }
        @JavascriptInterface fun seek(t: Double) = books { BookPlayer.seek(t) }
        @JavascriptInterface fun skip(d: Double) = books { BookPlayer.skip(d) }
        @JavascriptInterface fun sleep(len: String) = books { BookPlayer.setSleep(if (len.isEmpty()) null else Dozed.minutes(len)) }
        @JavascriptInterface fun moreSleep(seconds: Double) = books { BookPlayer.moreSleep(seconds) }
        @JavascriptInterface fun doze(d: String) = books { BookPlayer.doze(if (d.isEmpty()) null else Dozed.of(JSONObject(d))) }
        @JavascriptInterface fun adopt(t: Double, time: Double) = books { BookPlayer.adopt(t, time) }
        @JavascriptInterface fun book() = onMain("null") { BookPlayer.book?.json?.toString() ?: "null" }
        @JavascriptInterface fun places() = BookPlayer.places().toString()
        @JavascriptInterface fun settings(s: String) = books { BookPlayer.settings(JSONObject(s)) }

        // downloads
        @JavascriptInterface fun download(job: String) = onMain(Unit) {
            if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != android.content.pm.PackageManager.PERMISSION_GRANTED) requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
            Downloads.start(JSONObject(job))
        }
        @JavascriptInterface fun drop(fid: String) = Downloads.remove(fid)
        @JavascriptInterface fun downloads() = Downloads.all().toString()
        @JavascriptInterface fun room() = filesDir.usableSpace.toDouble()

        // the screen, for a video: which way round (with the bars gone), and kept on
        @JavascriptInterface fun turn(to: String) = runOnUiThread { this@MainActivity.turn(to) }
        @JavascriptInterface fun tint(color: String) = runOnUiThread {
            runCatching { Color.parseColor(color) }.onSuccess {
                window.statusBarColor = it
                window.navigationBarColor = it
                root.setBackgroundColor(it)
            }
        }
        @JavascriptInterface fun awake(on: Boolean) = runOnUiThread {
            if (on) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }

        @JavascriptInterface fun casting(on: Boolean) = runOnUiThread { casting = on }

        @JavascriptInterface fun update() = thread { this@MainActivity.update() }.let { }
    }

    // a phone stays upright outside videos, also lying flat or held over your head in bed; a tablet turns as it likes
    private val upright get() = if (resources.configuration.smallestScreenWidthDp < 600) ActivityInfo.SCREEN_ORIENTATION_PORTRAIT else ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED

    private fun turn(to: String) {
        requestedOrientation = when (to) {
            "landscape" -> ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
            "portrait" -> ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
            else -> upright
        }
        window.insetsController?.apply {
            systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            if (to.isEmpty()) show(WindowInsets.Type.systemBars()) else hide(WindowInsets.Type.systemBars())
        }
        window.setDecorFitsSystemWindows(to.isEmpty())
    }

    /** The newest version, from your own server; Android then asks whether to install it. */
    private fun update() {
        val f = File(cacheDir, "update/catfin.apk").apply { parentFile!!.mkdirs() }
        try {
            val c = Web.open(this, "/app/catfin.apk")
            if (c.responseCode != 200) throw Web.Refused(c.responseCode)
            c.inputStream.use { s -> f.outputStream().use { s.copyTo(it) } }
        } catch (_: IOException) {
            return runOnUiThread { Toast.makeText(this, "Couldn’t fetch the update", Toast.LENGTH_LONG).show() }
        }
        val uri = FileProvider.getUriForFile(this, "$packageName.files", f)
        runOnUiThread { startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)) }
    }
}
