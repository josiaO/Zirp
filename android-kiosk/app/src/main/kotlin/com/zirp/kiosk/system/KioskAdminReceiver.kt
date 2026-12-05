package com.zirp.kiosk.system

import android.app.admin.DeviceAdminReceiver
import android.content.ComponentName
import android.content.Context

/** Made device owner once over adb; lets the kiosk pin itself with lock task. */
class KioskAdminReceiver : DeviceAdminReceiver() {
    companion object {
        fun component(context: Context) = ComponentName(context, KioskAdminReceiver::class.java)
    }
}
