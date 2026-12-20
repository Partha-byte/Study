package com.qbquiz.app

import android.annotation.SuppressLint
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import java.io.File
import androidx.core.content.FileProvider
import android.util.Base64
import android.content.ClipData
import androidx.core.content.ContextCompat
import android.content.pm.PackageManager
import android.Manifest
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
import com.google.android.gms.auth.GoogleAuthUtil
import com.google.android.gms.auth.UserRecoverableAuthException
import com.google.android.gms.auth.api.signin.GoogleSignIn
import com.google.android.gms.auth.api.signin.GoogleSignInAccount
import com.google.android.gms.auth.api.signin.GoogleSignInClient
import com.google.android.gms.auth.api.signin.GoogleSignInOptions
import com.google.android.gms.common.api.ApiException
import com.google.android.gms.common.api.Scope
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import com.google.android.gms.tasks.Tasks
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

class MainActivity : AppCompatActivity() {

    private var webView: WebView? = null
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var rendererLostInBackground = false
    private var googleSignInClient: GoogleSignInClient? = null
    private val driveSyncInFlight = AtomicBoolean(false)
    private var pendingReminderTime: Pair<Int, Int>? = null
    private val notifPermLauncher = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        val t = pendingReminderTime
        pendingReminderTime = null
        if (granted && t != null) {
            ReminderReceiver.saveAndApply(this, true, t.first, t.second)
            emitJs("__onReminderUpdated", JSONObject().put("enabled", true).put("hour", t.first).put("minute", t.second).put("supported", true).toString())
        } else {
            emitJs("__onReminderUpdated", JSONObject().put("enabled", false).put("hour", t?.first ?: 20).put("minute", t?.second ?: 0).put("supported", true).put("error", "নোটিফিকেশন অনুমতি দেওয়া হয়নি").toString())
        }
    }

    private class DriveAuthExpiredException(message: String) : RuntimeException(message)

    companion object {
        private const val PREF_GUARD = "qb_render_guard"
        private const val KEY_CRASH_TIMES = "crash_times"
        private const val CRASH_WINDOW_MS = 60_000L
        private const val MAX_AUTO_RECREATES = 2
        private const val EXTRA_SAFE_MODE = "safe_mode"
        private const val DRIVE_APPDATA_SCOPE = "https://www.googleapis.com/auth/drive.appdata"
        private const val DRIVE_BACKUP_NAME = "qb_master_backup.json"
        private const val CONNECT_TIMEOUT_MS = 15_000
        private const val READ_TIMEOUT_MS = 25_000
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

    private fun ensureGoogleSignInClient(): GoogleSignInClient {
        if (googleSignInClient == null) {
            val gsoBuilder = GoogleSignInOptions.Builder(GoogleSignInOptions.DEFAULT_SIGN_IN)
                .requestEmail()
                .requestScopes(Scope(DRIVE_APPDATA_SCOPE))
            if (BuildConfig.GOOGLE_WEB_CLIENT_ID.isNotBlank()) {
                gsoBuilder.requestIdToken(BuildConfig.GOOGLE_WEB_CLIENT_ID)
            }
            val gso = gsoBuilder.build()
            googleSignInClient = GoogleSignIn.getClient(this, gso)
        }
        return googleSignInClient!!
    }

    private fun getSignedInDriveAccount(): GoogleSignInAccount? {
        val acct = GoogleSignIn.getLastSignedInAccount(this) ?: return null
        return if (GoogleSignIn.hasPermissions(acct, Scope(DRIVE_APPDATA_SCOPE))) acct else null
    }

    private fun buildAuthStateJson(error: String? = null): String {
        val obj = JSONObject()
        val acct = getSignedInDriveAccount()
        obj.put("configured", true)
        obj.put("provider", "google_drive_appdata")
        obj.put("signedIn", acct != null)
        obj.put("uid", acct?.id ?: "")
        obj.put("email", acct?.email ?: "")
        obj.put("displayName", acct?.displayName ?: "")
        obj.put("hasIdToken", !acct?.idToken.isNullOrBlank())
        if (!error.isNullOrBlank()) obj.put("error", error)
        return obj.toString()
    }

    private fun emitJs(fnName: String, jsonPayload: String) {
        val quoted = JSONObject.quote(jsonPayload)
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        runOnUiThread {
            val wv = webView ?: return@runOnUiThread
            wv.evaluateJavascript("if(window.$fnName){window.$fnName(JSON.parse($quoted));}", null)
        }
    }

    private fun <T> withDriveTokenRetry(acct: GoogleSignInAccount, block: (String) -> T): T {
        val token = getDriveAccessToken(acct)
        return try {
            block(token)
        } catch (e: DriveAuthExpiredException) {
            GoogleAuthUtil.clearToken(this, token)
            val freshToken = getDriveAccessToken(acct)
            block(freshToken)
        }
    }

    private fun getDriveAccessToken(acct: GoogleSignInAccount): String {
        val androidAcct = acct.account ?: throw IllegalStateException("Google অ্যাকাউন্ট তথ্য পাওয়া যায়নি")
        return GoogleAuthUtil.getToken(this, androidAcct, "oauth2:$DRIVE_APPDATA_SCOPE")
    }

    private fun readHttpText(conn: HttpURLConnection): String {
        val stream = if (conn.responseCode in 200..299) conn.inputStream else conn.errorStream
        if (stream == null) return ""
        BufferedReader(InputStreamReader(stream, Charsets.UTF_8)).use { br ->
            return br.readText()
        }
    }

    private fun findDriveBackupFileId(accessToken: String): String? {
        val q = URLEncoder.encode("name='$DRIVE_BACKUP_NAME' and trashed=false", "UTF-8")
        val url = URL("https://www.googleapis.com/drive/v3/files?spaces=appDataFolder&fields=files(id,name,modifiedTime)&q=$q&pageSize=1")
        val conn = (url.openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = CONNECT_TIMEOUT_MS
            readTimeout = READ_TIMEOUT_MS
            setRequestProperty("Authorization", "Bearer $accessToken")
        }
        try {
            val body = readHttpText(conn)
            if (conn.responseCode == 401) throw DriveAuthExpiredException("OAuth টোকেন মেয়াদোত্তীর্ণ (HTTP 401)")
            if (conn.responseCode !in 200..299) {
                throw IllegalStateException("Drive লিস্ট ত্রুটি (HTTP ${conn.responseCode})")
            }
            val files = JSONObject(body).optJSONArray("files") ?: return null
            if (files.length() == 0) return null
            return files.getJSONObject(0).optString("id").takeIf { it.isNotBlank() }
        } finally {
            conn.disconnect()
        }
    }

    private fun uploadBackupToAppData(accessToken: String, payloadJson: String): Int {
        val payloadBytes = payloadJson.toByteArray(Charsets.UTF_8)
        val existingId = findDriveBackupFileId(accessToken)
        if (existingId != null) {
            val url = URL("https://www.googleapis.com/upload/drive/v3/files/$existingId?uploadType=media")
            val conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "PATCH"
                doOutput = true
                connectTimeout = CONNECT_TIMEOUT_MS
                readTimeout = READ_TIMEOUT_MS
                setRequestProperty("Authorization", "Bearer $accessToken")
                setRequestProperty("Content-Type", "application/json; charset=UTF-8")
            }
            try {
                conn.outputStream.use { it.write(payloadBytes) }
                if (conn.responseCode == 401) throw DriveAuthExpiredException("OAuth টোকেন মেয়াদোত্তীর্ণ (HTTP 401)")
                if (conn.responseCode !in 200..299) {
                    throw IllegalStateException("Drive আপডেট ত্রুটি (HTTP ${conn.responseCode})")
                }
                return payloadBytes.size
            } finally {
                conn.disconnect()
            }
        } else {
            val boundary = "qb_master_boundary_${System.currentTimeMillis()}"
            val metaJson = JSONObject()
                .put("name", DRIVE_BACKUP_NAME)
                .put("parents", JSONArray().put("appDataFolder"))
                .put("mimeType", "application/json")
                .toString()
            val head = (
                "--$boundary\r\n" +
                "Content-Type: application/json; charset=UTF-8\r\n\r\n" +
                metaJson + "\r\n" +
                "--$boundary\r\n" +
                "Content-Type: application/json; charset=UTF-8\r\n\r\n"
            ).toByteArray(Charsets.UTF_8)
            val tail = "\r\n--$boundary--\r\n".toByteArray(Charsets.UTF_8)
            val url = URL("https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id")
            val conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                doOutput = true
                connectTimeout = CONNECT_TIMEOUT_MS
                readTimeout = READ_TIMEOUT_MS
                setRequestProperty("Authorization", "Bearer $accessToken")
                setRequestProperty("Content-Type", "multipart/related; boundary=$boundary")
            }
            try {
                conn.outputStream.use { os ->
                    os.write(head)
                    os.write(payloadBytes)
                    os.write(tail)
                }
                if (conn.responseCode == 401) throw DriveAuthExpiredException("OAuth টোকেন মেয়াদোত্তীর্ণ (HTTP 401)")
                if (conn.responseCode !in 200..299) {
                    throw IllegalStateException("Drive আপলোড ত্রুটি (HTTP ${conn.responseCode})")
                }
                return payloadBytes.size
            } finally {
                conn.disconnect()
            }
        }
    }

    private fun downloadBackupFromAppData(accessToken: String): String {
        val fileId = findDriveBackupFileId(accessToken)
            ?: throw IllegalStateException("Google Drive-এ কোনো ব্যাকআপ পাওয়া যায়নি")
        val url = URL("https://www.googleapis.com/drive/v3/files/$fileId?alt=media")
        val conn = (url.openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = CONNECT_TIMEOUT_MS
            readTimeout = READ_TIMEOUT_MS
            setRequestProperty("Authorization", "Bearer $accessToken")
        }
        try {
            val body = readHttpText(conn)
            if (conn.responseCode == 401) throw DriveAuthExpiredException("OAuth টোকেন মেয়াদোত্তীর্ণ (HTTP 401)")
            if (conn.responseCode !in 200..299) {
                throw IllegalStateException("Drive ডাউনলোড ত্রুটি (HTTP ${conn.responseCode})")
            }
            return body
        } finally {
            conn.disconnect()
        }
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

    private val googleSignInLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        try {
            val task = GoogleSignIn.getSignedInAccountFromIntent(result.data)
            val account = task.getResult(ApiException::class.java)
            if (!GoogleSignIn.hasPermissions(account, Scope(DRIVE_APPDATA_SCOPE))) {
                emitJs("__onGoogleAuthState", buildAuthStateJson("Google Drive ব্যাকআপ পারমিশন দেওয়া হয়নি"))
                return@registerForActivityResult
            }
            emitJs("__onGoogleAuthState", buildAuthStateJson())
        } catch (e: ApiException) {
            val msg = when (e.statusCode) {
                12501 -> "সাইন-ইন বাতিল করা হয়েছে"
                10 -> "OAuth কনফিগারেশন বাকি (Cloud Console-এ SHA-1 যোগ করুন)"
                else -> "Google Sign-In ত্রুটি (কোড ${e.statusCode})"
            }
            emitJs("__onGoogleAuthState", buildAuthStateJson(msg))
        } catch (t: Throwable) {
            emitJs("__onGoogleAuthState", buildAuthStateJson(t.message ?: "সাইন-ইন ত্রুটি"))
        }
    }

    private val authConsentLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) {
        emitJs("__onGoogleAuthState", buildAuthStateJson())
    }

    inner class AndroidBridge {
        @JavascriptInterface
        fun setTheme(isDark: Boolean) {
            runOnUiThread { applySystemBars(isDark) }
        }

        @JavascriptInterface
        fun getCloudAuthState(): String {
            return buildAuthStateJson()
        }

        @JavascriptInterface
        fun getGoogleIdToken(): String {
            val cached = getSignedInDriveAccount()?.idToken ?: ""
            return try {
                if (BuildConfig.GOOGLE_WEB_CLIENT_ID.isNotBlank()) {
                    val fresh = Tasks.await(ensureGoogleSignInClient().silentSignIn(), 10, TimeUnit.SECONDS)
                    fresh?.idToken ?: cached
                } else {
                    cached
                }
            } catch (_: Throwable) {
                cached
            }
        }

        @JavascriptInterface
        fun signInWithGoogle() {
            runOnUiThread {
                val client = ensureGoogleSignInClient()
                googleSignInLauncher.launch(client.signInIntent)
            }
        }

        @JavascriptInterface
        fun signOutGoogle() {
            runOnUiThread {
                ensureGoogleSignInClient().signOut().addOnCompleteListener {
                    emitJs("__onGoogleAuthState", buildAuthStateJson())
                }
            }
        }

        @JavascriptInterface
        fun syncPersonalBackupToCloud(payloadJson: String) {
            val acct = getSignedInDriveAccount()
            if (acct == null) {
                emitJs("__onCloudSyncDone", JSONObject().put("ok", false).put("error", "আগে Google দিয়ে সাইন ইন করুন").toString())
                return
            }
            if (!driveSyncInFlight.compareAndSet(false, true)) {
                emitJs("__onCloudSyncDone", JSONObject().put("ok", false).put("error", "একটি ব্যাকআপ/রিস্টোর ইতিমধ্যে চলছে").toString())
                return
            }
            Thread {
                try {
                    val bytes = withDriveTokenRetry(acct) { token ->
                        uploadBackupToAppData(token, payloadJson)
                    }
                    emitJs(
                        "__onCloudSyncDone",
                        JSONObject().put("ok", true).put("sizeBytes", bytes).put("syncedAt", System.currentTimeMillis()).toString()
                    )
                } catch (e: UserRecoverableAuthException) {
                    runOnUiThread { e.intent?.let { authConsentLauncher.launch(it) } }
                    emitJs("__onCloudSyncDone", JSONObject().put("ok", false).put("error", "অনুমোদন দিয়ে আবার চেষ্টা করুন").toString())
                } catch (t: Throwable) {
                    emitJs("__onCloudSyncDone", JSONObject().put("ok", false).put("error", t.message ?: "Drive-এ ব্যাকআপ ব্যর্থ হয়েছে").toString())
                } finally {
                    driveSyncInFlight.set(false)
                }
            }.start()
        }

        @JavascriptInterface
        fun restorePersonalBackupFromCloud() {
            val acct = getSignedInDriveAccount()
            if (acct == null) {
                emitJs("__onCloudRestoreDone", JSONObject().put("ok", false).put("error", "আগে Google দিয়ে সাইন ইন করুন").toString())
                return
            }
            if (!driveSyncInFlight.compareAndSet(false, true)) {
                emitJs("__onCloudRestoreDone", JSONObject().put("ok", false).put("error", "একটি ব্যাকআপ/রিস্টোর ইতিমধ্যে চলছে").toString())
                return
            }
            Thread {
                try {
                    val data = withDriveTokenRetry(acct) { token ->
                        downloadBackupFromAppData(token)
                    }
                    emitJs(
                        "__onCloudRestoreDone",
                        JSONObject()
                            .put("ok", true)
                            .put("data", data)
                            .put("sizeBytes", data.toByteArray(Charsets.UTF_8).size)
                            .toString()
                    )
                } catch (e: UserRecoverableAuthException) {
                    runOnUiThread { e.intent?.let { authConsentLauncher.launch(it) } }
                    emitJs("__onCloudRestoreDone", JSONObject().put("ok", false).put("error", "অনুমোদন দিয়ে আবার চেষ্টা করুন").toString())
                } catch (t: Throwable) {
                    emitJs("__onCloudRestoreDone", JSONObject().put("ok", false).put("error", t.message ?: "Drive থেকে রিস্টোর ব্যর্থ হয়েছে").toString())
                } finally {
                    driveSyncInFlight.set(false)
                }
            }.start()
        }

        @JavascriptInterface
        fun getDailyReminder(): String {
            val prefs = getSharedPreferences(ReminderReceiver.PREF_NAME, Context.MODE_PRIVATE)
            return JSONObject()
                .put("supported", true)
                .put("enabled", prefs.getBoolean(ReminderReceiver.KEY_ENABLED, false))
                .put("hour", prefs.getInt(ReminderReceiver.KEY_HOUR, 20))
                .put("minute", prefs.getInt(ReminderReceiver.KEY_MINUTE, 0))
                .toString()
        }

        @JavascriptInterface
        fun setDailyReminder(enabled: Boolean, hour: Int, minute: Int) {
            runOnUiThread {
                val safeH = hour.coerceIn(0, 23)
                val safeM = minute.coerceIn(0, 59)
                if (!enabled) {
                    ReminderReceiver.saveAndApply(this@MainActivity, false, safeH, safeM)
                    emitJs("__onReminderUpdated", JSONObject().put("enabled", false).put("hour", safeH).put("minute", safeM).put("supported", true).toString())
                    return@runOnUiThread
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                    ContextCompat.checkSelfPermission(this@MainActivity, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
                ) {
                    pendingReminderTime = Pair(safeH, safeM)
                    notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
                } else {
                    ReminderReceiver.saveAndApply(this@MainActivity, true, safeH, safeM)
                    emitJs("__onReminderUpdated", JSONObject().put("enabled", true).put("hour", safeH).put("minute", safeM).put("supported", true).toString())
                }
            }
        }

        @JavascriptInterface
        fun shareText(title: String, text: String) {
            runOnUiThread {
                try {
                    val sendIntent = Intent(Intent.ACTION_SEND).apply {
                        type = "text/plain"
                        putExtra(Intent.EXTRA_SUBJECT, title)
                        putExtra(Intent.EXTRA_TEXT, text)
                    }
                    startActivity(Intent.createChooser(sendIntent, title))
                } catch (t: Throwable) {
                    Log.w("QBQuiz", "shareText failed", t)
                }
            }
        }

        @JavascriptInterface
        fun shareImage(base64Png: String, title: String, text: String) {
            Thread {
                try {
                    val cleanB64 = base64Png.substringAfter("base64,", base64Png)
                    val bytes = Base64.decode(cleanB64, Base64.DEFAULT)
                    val dir = File(cacheDir, "shared_cards").apply { mkdirs() }
                    val file = File(dir, "qb-score-card.png")
                    file.writeBytes(bytes)
                    val uri = FileProvider.getUriForFile(
                        this@MainActivity,
                        "${packageName}.fileprovider",
                        file
                    )
                    runOnUiThread {
                        try {
                            val sendIntent = Intent(Intent.ACTION_SEND).apply {
                                type = "image/png"
                                putExtra(Intent.EXTRA_STREAM, uri)
                                putExtra(Intent.EXTRA_SUBJECT, title)
                                putExtra(Intent.EXTRA_TEXT, text)
                                clipData = ClipData.newUri(contentResolver, title, uri)
                                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                            }
                            startActivity(Intent.createChooser(sendIntent, title))
                        } catch (t: Throwable) {
                            Log.w("QBQuiz", "shareImage chooser failed", t)
                            shareText(title, text)
                        }
                    }
                } catch (t: Throwable) {
                    Log.w("QBQuiz", "shareImage failed", t)
                    shareText(title, text)
                }
            }.start()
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
