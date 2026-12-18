package com.qbquiz.app

import android.annotation.SuppressLint
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.view.View
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.annotation.RequiresApi
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsControllerCompat

class MainActivity : AppCompatActivity() {

    private var webView: WebView? = null
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var rendererLostInBackground = false

    companion object {
        private const val PREF_GUARD = "qb_render_guard"
        private const val KEY_CRASH_TIMES = "crash_times"
        private const val CRASH_WINDOW_MS = 60_000L
        private const val MAX_AUTO_RECREATES = 2
        private const val EXTRA_SAFE_MODE = "safe_mode"
    }

    override fun attachBaseContext(newBase: Context) {
        val config = Configuration(newBase.resources.configuration)
        config.fontScale = 1.0f
        val dm = newBase.resources.displayMetrics
        val shortPx = minOf(dm.widthPixels, dm.heightPixels)
        if (shortPx > 0) {
            config.densityDpi = (shortPx * 160f / 390f).toInt().coerceIn(160, 640)
        }
        super.attachBaseContext(newBase.createConfigurationContext(config))
    }

    private val fileChooserLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val data = result.data
        val results: Array<Uri>? = if (result.resultCode == RESULT_OK && data != null) {
            if (data.clipData != null) {
                Array(data.clipData!!.itemCount) { i -> data.clipData!!.getItemAt(i).uri }
            } else if (data.data != null) {
                arrayOf(data.data!!)
            } else null
        } else null
        filePathCallback?.onReceiveValue(results)
        filePathCallback = null
    }

    inner class AndroidBridge {
        @JavascriptInterface
        fun setTheme(isDark: Boolean) {
            runOnUiThread { applySystemBars(isDark) }
        }
    }

    private fun applySystemBars(isDark: Boolean) {
        val bgColor = Color.parseColor(if (isDark) "#0B1220" else "#FFFFFF")
        window.statusBarColor = bgColor
        window.navigationBarColor = bgColor
        val controller = WindowInsetsControllerCompat(window, window.decorView)
        controller.isAppearanceLightStatusBars = !isDark
        controller.isAppearanceLightNavigationBars = !isDark
    }

    private fun recordRenderCrashAndCheckGuard(): Int {
        val prefs = getSharedPreferences(PREF_GUARD, Context.MODE_PRIVATE)
        val now = System.currentTimeMillis()
        val raw = prefs.getString(KEY_CRASH_TIMES, "") ?: ""
        val recent = raw.split(",")
            .mapNotNull { it.toLongOrNull() }
            .filter { now - it <= CRASH_WINDOW_MS }
            .toMutableList()
        recent.add(now)
        prefs.edit().putString(KEY_CRASH_TIMES, recent.joinToString(",")).apply()
        return recent.size
    }

    private fun clearRenderCrashGuard() {
        getSharedPreferences(PREF_GUARD, Context.MODE_PRIVATE)
            .edit().remove(KEY_CRASH_TIMES).apply()
    }

    private fun showRenderCrashDialog() {
        if (isFinishing || isDestroyed) return
        AlertDialog.Builder(this)
            .setTitle("অ্যাপ লোড হতে সমস্যা হচ্ছে")
            .setMessage("মেমরি বা রেন্ডারিং সমস্যার কারণে পেজটি বারবার বন্ধ হচ্ছে। সেফ মোডে খুলে ভারী ডিডুপ ছাড়াই ব্যাংক ম্যানেজ বা এক্সপোর্ট করতে পারেন।")
            .setCancelable(false)
            .setPositiveButton("পুনরায় চেষ্টা") { _, _ ->
                clearRenderCrashGuard()
                intent.removeExtra(EXTRA_SAFE_MODE)
                recreate()
            }
            .setNegativeButton("সেফ মোড") { _, _ ->
                clearRenderCrashGuard()
                intent.putExtra(EXTRA_SAFE_MODE, true)
                recreate()
            }
            .show()
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WindowCompat.setDecorFitsSystemWindows(window, true)
        applySystemBars(false)

        val wv = WebView(this)
        webView = wv
        wv.overScrollMode = View.OVER_SCROLL_NEVER
        wv.isVerticalScrollBarEnabled = false
        wv.isHorizontalScrollBarEnabled = false
        setContentView(wv)

        wv.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = true
            allowContentAccess = true
            textZoom = 100
            useWideViewPort = true
            loadWithOverviewMode = true
            @Suppress("DEPRECATION")
            allowFileAccessFromFileURLs = true
        }

        wv.addJavascriptInterface(AndroidBridge(), "AndroidBridge")
        wv.webViewClient = object : WebViewClient() {
            @RequiresApi(Build.VERSION_CODES.O)
            override fun onRenderProcessGone(
                view: WebView?,
                detail: RenderProcessGoneDetail?
            ): Boolean {
                val didCrash = detail?.didCrash() ?: false
                Log.e("QBWebView", "Render process gone. didCrash=$didCrash")
                (view?.parent as? ViewGroup)?.removeView(view)
                view?.destroy()
                if (this@MainActivity.webView === view) this@MainActivity.webView = null
                if (isFinishing || isDestroyed) return true

                if (!didCrash && !lifecycle.currentState.isAtLeast(androidx.lifecycle.Lifecycle.State.STARTED)) {
                    // OS memory reclaim while stopped: defer recreate until user returns without burning crash-loop guard
                    rendererLostInBackground = true
                    return true
                }
                val count = recordRenderCrashAndCheckGuard()
                if (count > MAX_AUTO_RECREATES) {
                    showRenderCrashDialog()
                } else {
                    recreate()
                }
                return true
            }
        }
        wv.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?
            ): Boolean {
                this@MainActivity.filePathCallback?.onReceiveValue(null)
                this@MainActivity.filePathCallback = filePathCallback
                val intent = Intent(Intent.ACTION_GET_CONTENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                    type = "*/*"
                }
                fileChooserLauncher.launch(Intent.createChooser(intent, "JSON ফাইল সিলেক্ট করুন"))
                return true
            }
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                val activeWv = webView ?: run { finish(); return }
                activeWv.evaluateJavascript("window.onAndroidBack ? window.onAndroidBack() : false") { res ->
                    val currentWv = webView
                    if (res != "true") {
                        if (currentWv != null && currentWv.canGoBack()) currentWv.goBack() else finish()
                    }
                }
            }
        })

        val isSafeMode = intent.getBooleanExtra(EXTRA_SAFE_MODE, false)
        val startUrl = if (isSafeMode) {
            "file:///android_asset/index.html?safe=1"
        } else {
            "file:///android_asset/index.html"
        }
        wv.loadUrl(startUrl)
    }

    override fun onStart() {
        super.onStart()
        if (rendererLostInBackground) {
            rendererLostInBackground = false
            recreate()
        }
    }
}
