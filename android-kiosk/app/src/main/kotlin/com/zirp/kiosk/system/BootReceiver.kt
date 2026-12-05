package com.zirp.kiosk.system

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import com.zirp.kiosk.ui.MainActivity

/** The kiosk comes up on its own after a power cut; start-up recovery runs before the first screen. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED) return
        context.startActivity(Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }
}
