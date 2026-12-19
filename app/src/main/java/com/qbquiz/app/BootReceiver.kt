package com.qbquiz.app

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        if (intent?.action != Intent.ACTION_BOOT_COMPLETED) return
        val prefs = context.getSharedPreferences(ReminderReceiver.PREF_NAME, Context.MODE_PRIVATE)
        if (prefs.getBoolean(ReminderReceiver.KEY_ENABLED, false)) {
            val h = prefs.getInt(ReminderReceiver.KEY_HOUR, 20)
            val m = prefs.getInt(ReminderReceiver.KEY_MINUTE, 0)
            ReminderReceiver.scheduleNext(context, h, m, forceNextDay = false)
        }
    }
}
