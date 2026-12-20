# QB Master Blueprint (`com.qbquiz.app`)

> **Read First:** Start any new audit, review, or Task Mode session by reading this file. Every contract below matches the live `v4.14.6` (`versionCode = 63`) codebase.

## 1. File Map (Single Source of Truth)

- `app/build.gradle.kts`: Android build config (`applicationId = "com.qbquiz.app"`, `versionCode = 63`, `versionName = "4.14.6"`, fixed keystore `app/qb-update.jks`, `QB_GOOGLE_WEB_CLIENT_ID` -> `BuildConfig.GOOGLE_WEB_CLIENT_ID`).
- `app/src/main/AndroidManifest.xml`: `INTERNET`, `POST_NOTIFICATIONS`, `RECEIVE_BOOT_COMPLETED`, `ReminderReceiver`, `BootReceiver`, and `FileProvider` (`${applicationId}.fileprovider`).
- `app/src/main/java/com/qbquiz/app/MainActivity.kt`: WebView shell, Google OAuth (`drive.appdata`), Drive backup/restore REST v3, `AndroidBridge`, `onRenderProcessGone` crash guard, hardware back forwarding, `FileProvider` PNG sharing.
- `app/src/main/java/com/qbquiz/app/ReminderReceiver.kt`: Offline daily streak notification via `AlarmManager.setAndAllowWhileIdle` (no `SCHEDULE_EXACT_ALARM`, API 33+ permission check).
- `app/src/main/java/com/qbquiz/app/BootReceiver.kt`: Re-schedules enabled daily reminder on `ACTION_BOOT_COMPLETED`.
- `app/src/main/res/xml/file_paths.xml`: Exposes `cacheDir/shared_cards/` for `FileProvider` PNG score cards.
- `app/src/main/assets/index.html`: Entire offline SPA (UI, CSS, IndexedDB `QBQuizDB_v2`, dedup, exam runner, pause/resume draft, `<canvas>` scratchpad, 91-day heatmap, notes, `QBC1:` challenge, M3 `#profile-modal`, auto-backup toggle, leaderboard client).
- `app/src/main/assets/presets.json`: Exam presets (`verified: false` with `source_url`).
- `app/src/main/assets/normalize_rules.json`: Shared LaTeX/text normalization rules (must stay 1:1 with JS & Python).
- `worker/src/index.js`: `$0` Cloudflare Worker (D1 + `caches.default`, cron `*/15 * * * *`, zero R2/`LB_BUCKET`).
- `worker/schema.sql` & `worker/wrangler.toml`: D1 leaderboard schema and Worker bindings (`DB`, `WORKER_SALT`, `GOOGLE_CLIENT_ID`).
- `scripts/qb_master_merger.py`: Offline Python merger emitting `schema_version=2`, `hash_version=2`, twist-safe dedup.
- `scripts/build_r2_manifest.py`: Generates Option A catalog `manifest.json` with SHA-256 hashes and `.webp` packs.
- `tests/run_tests.mjs` & `tests/run_python_tests.py`: 15-check CI suite (`11` Node + `4` Python + `64/64` golden dedup parity in `tests/golden_dedup_test.json`).
- `.github/workflows/build-apk.yml` & `test.yml`: GitHub Actions CI & signed APK build (`Partha-byte/Study`).

## 2. Exact Contracts (JS <-> Kotlin <-> Worker <-> Storage)

### Kotlin `AndroidBridge` (`MainActivity.kt` — all 11 `@JavascriptInterface` methods)
- `setTheme(isDark: Boolean)`
- `getCloudAuthState(): String` -> JSON `{ configured, signedIn, displayName, email, error? }`
- `getGoogleIdToken(): String`
- `signInWithGoogle()` -> emits `window.__onGoogleAuthState(st)`
- `signOutGoogle()` -> emits `window.__onGoogleAuthState(st)`
- `syncPersonalBackupToCloud(payloadJson: String)` -> emits `window.__onCloudSyncDone({ ok, sizeBytes?, error? })`
- `restorePersonalBackupFromCloud()` -> emits `window.__onCloudRestoreDone({ ok, data?, error? })`
- `getDailyReminder(): String` -> JSON `{ supported, enabled, hour, minute }`
- `setDailyReminder(enabled: Boolean, hour: Int, minute: Int)` -> emits `window.__onReminderUpdated(st)`
- `shareText(title: String, text: String)`
- `shareImage(base64Png: String, title: String, text: String)` -> writes `cacheDir/shared_cards/qb-score-card.png` + `ACTION_SEND` `image/png`

### Cloudflare Worker API (`worker/src/index.js`)
- `POST /api/score` (Auth: `Authorization: Bearer <Google ID Token>`): accepts `{ displayName, solved, correct, streak }` (`displayName` sanitized, max 24 chars, defaults to `শিক্ষার্থী`); validates integer bounds & daily deltas; returns `{ ok, ... }`.
- `GET /leaderboard.json`: cached Top 100 (`min 100 solved`) + 100-bucket histogram (`Cache-Control: public, max-age=600, s-maxage=600`).

### Storage & Backup JSON Schema (`QBQuizDB_v2`, `DB_VERSION = 3`)
- Object stores: `qbs`, `user_state`, `attempts`, `images` (Blob keys `${qbId}:${content_hash || id}:${field}`).
- `user_state` keys: `progress`, `bookmarks`, `notes`, `daily`, `history`, `examDate`, `profileName`, `customPresets`, `syllabusYear`, `migrated`.
- `_buildPersonalBackupPayload()` keys: `version`, `exportedAt`, `progress`, `bookmarks`, `notes`, `daily`, `history`, `examDate`, `profileName`, `customPresets`, `syllabusYear`.
- **Parity rule:** Both Google Drive restore and local JSON import (`inp-import-prog`) must route through `_applyPersonalBackupPayload(d)`.
- `localStorage` feature keys: `qb_exam_draft_v1`, `qb_auto_backup_v1` (default `'1'` ON), `qb_last_auto_backup_ms`.

## 3. Unbreakable Rules & $0 Constraints

- **Never change** `applicationId` (`"com.qbquiz.app"`) or regenerate/replace `app/qb-update.jks`.
- **Always bump** `versionCode` (and `versionName` + `_buildPersonalBackupPayload().version`) on every code release.
- **$0 Free Rule:** No Firebase Blaze, no Firestore, no R2/`LB_BUCKET`, no credit-card services, no FCM.
- **Security & UX:** Escape dynamic HTML (`escapeHtml()` / `_safeImgSrc()`), handle modals + `_combineBusy` lock inside `window.onAndroidBack()`, follow official Google Identity branding for `Login with Google` (`.btn-google-official`).
- **Release Gate:** Run `node tests/run_tests.mjs && python3 -B tests/run_python_tests.py` (15/15 must pass) + `node --check worker/src/index.js`.
- **ZIP Hygiene:** Root-level ZIP (no wrapper folder); exclude `node_modules/`, `.venv/`, `.git/`, `__pycache__/`, `*.pyc`, `*.apk`, large media files, `test-report.txt`, `_js_golden_out.json`, `_extracted_app.js`.
- **Audit Protocol (Read-Only First):** Never edit code before listing findings. Check syntax (`py_compile`, `node --check`), `@JavascriptInterface` / Worker / JSON key mismatches, and new-feature regressions. Report file name, line number, root cause, and repro steps, ending with `GO` or `BLOCK`.

## 4. Latest Changes (`v4.14.4` / `versionCode = 61`, Audited `GO`)

- **Auto-Backup Toggle (`#auto-backup-enabled`):** Default-ON M3 switch silently calling `syncPersonalBackupToCloud` (throttled: 5m after exam finish, 30m on background/boot); fixed `badge.classList.remove('active')` on sign-out/`!configured`.
- **QB Combine Hang Fix:** Added `tx.onabort` + `try/catch` to `dbSaveQB()`, batched `dbGetImagesBatch()` (100 Qs/batch), `_combineBusy` guard, `#combine-status` progress, `onAndroidBack()` modal lock, and `dbDeleteImagesForQB(newId)` cleanup on error.
- **M3 Profile Sheet (`#profile-modal`):** Top-right profile icon, sticky header, SVG icon set (emoji-free), official `Login with Google` button, custom leaderboard `profileName` (24-char sanitized), and `renderProfileUI()` inside `__onGoogleAuthState`.
- **v4.13.1 Core Pack:** Exam auto-save/Pause/Resume, `<canvas>` scratchpad, 91-day DST-safe heatmap, offline `AlarmManager` reminder (`00:xx`-safe), personal `notes`, `FileProvider` PNG score card, `QBC1:` challenge code (full-message extract + `s: 0`).
