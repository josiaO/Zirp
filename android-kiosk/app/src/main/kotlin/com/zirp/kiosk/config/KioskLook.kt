package com.zirp.kiosk.config

import androidx.appcompat.app.AppCompatDelegate

/**
 * How the kiosk looks. The Cyber look lives in the `-night` resources and the
 * light one in the plain ones; the PC chooses (Settings → Kiosks), not the
 * device's own dark mode. Open screens redraw themselves when it changes.
 */
object KioskLook {
    fun apply(look: String?) {
        val mode = if (look == "light") AppCompatDelegate.MODE_NIGHT_NO else AppCompatDelegate.MODE_NIGHT_YES
        if (AppCompatDelegate.getDefaultNightMode() != mode) AppCompatDelegate.setDefaultNightMode(mode)
    }
}
