package com.zirp.kiosk.ui

import android.app.Activity
import android.content.Intent

/**
 * The board's Home screen, when setup chose it (KioskLock.homeScreen). It only brings the kiosk
 * screen to the front. MainActivity must not be the Home app itself, not even through an alias:
 * Android then opens a second one, and two of them would share one note reader.
 */
class HomeScreen : Activity() {
    override fun onResume() {
        super.onResume()
        startActivity(Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        @Suppress("DEPRECATION")
        overridePendingTransition(0, 0)
    }
}
