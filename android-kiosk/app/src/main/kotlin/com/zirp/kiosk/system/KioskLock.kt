package com.zirp.kiosk.system

import android.app.ActivityManager
import android.app.admin.DevicePolicyManager
import android.content.ComponentName
import android.content.Context
import android.content.pm.PackageManager
import com.zirp.kiosk.container

/**
 * How well this screen keeps drivers inside the app.
 *
 * The real lock needs the app to be the board's "device owner" (docs/kiosk-install.md, "Lock the
 * kiosk"). Without it the app still works: it hides the system bars, may be the board's Home
 * screen ([homeScreen]), and says on the start screen and in setup that the lock is off.
 */
object KioskLock {
    enum class State {
        LOCKED,
        /** Taken off in setup, until the app restarts. */
        PAUSED,
        OFF,
    }

    private fun policy(context: Context) = context.getSystemService(DevicePolicyManager::class.java)

    fun isOwner(context: Context): Boolean = policy(context).isDeviceOwnerApp(context.packageName)

    fun state(context: Context): State {
        val mode = context.getSystemService(ActivityManager::class.java).lockTaskModeState
        return when {
            // Screen pinning ("pinned") does not count: a driver can end it with two buttons.
            mode == ActivityManager.LOCK_TASK_MODE_LOCKED -> State.LOCKED
            isOwner(context) && context.container.lockTaskSuspended -> State.PAUSED
            else -> State.OFF
        }
    }

    /** Gives the board back: the app is an ordinary app again and can be uninstalled. */
    @Suppress("DEPRECATION")   // the only way short of a factory reset
    fun removeOwner(context: Context) = policy(context).clearDeviceOwnerApp(context.packageName)

    private fun homeComponent(context: Context) = ComponentName(context, "com.zirp.kiosk.ui.HomeScreen")

    /** Off until an attendant asks for it: Android then offers the app as Home screen, and Home comes back here. */
    var Context.homeScreen: Boolean
        get() = packageManager.getComponentEnabledSetting(homeComponent(this)) == PackageManager.COMPONENT_ENABLED_STATE_ENABLED
        set(on) = packageManager.setComponentEnabledSetting(
            homeComponent(this),
            if (on) PackageManager.COMPONENT_ENABLED_STATE_ENABLED else PackageManager.COMPONENT_ENABLED_STATE_DISABLED,
            PackageManager.DONT_KILL_APP,
        )
}
