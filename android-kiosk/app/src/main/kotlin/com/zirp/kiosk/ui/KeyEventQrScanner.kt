package com.zirp.kiosk.ui

import android.view.KeyCharacterMap
import android.view.KeyEvent
import com.zirp.kiosk.hal.QrScanner
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.asSharedFlow

/**
 * A USB HID scanner "types" the code and presses Enter. Feed it every hardware
 * key event; it emits one string per Enter. Keys from the on-screen keyboard are
 * left alone so the plate field still works. A scanner that shows up as a USB
 * serial device instead needs a SerialTransport-based reader (bench check).
 */
class KeyEventQrScanner(private val now: () -> Long = System::currentTimeMillis) : QrScanner {
    private val _scans = MutableSharedFlow<String>(extraBufferCapacity = 8)
    override val scans: Flow<String> = _scans.asSharedFlow()

    private val buffer = StringBuilder()
    private var lastKeyAt = 0L

    /** Returns true when the event was consumed. */
    fun onKeyEvent(event: KeyEvent): Boolean {
        if (event.deviceId == KeyCharacterMap.VIRTUAL_KEYBOARD || event.device?.isVirtual == true) return false
        if (event.action != KeyEvent.ACTION_DOWN) return event.keyCode != KeyEvent.KEYCODE_BACK
        val t = now()
        if (t - lastKeyAt > GAP_MILLIS) buffer.setLength(0)   // a person typing, or a fresh scan
        lastKeyAt = t
        when (event.keyCode) {
            KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_NUMPAD_ENTER, KeyEvent.KEYCODE_TAB -> {
                val code = buffer.toString().trim()
                buffer.setLength(0)
                if (code.isNotEmpty()) _scans.tryEmit(code)
                return true
            }
            KeyEvent.KEYCODE_BACK -> return false
        }
        val ch = event.unicodeChar
        if (ch != 0 && !Character.isISOControl(ch) && buffer.length < MAX_LENGTH) buffer.appendCodePoint(ch)
        return true
    }

    private companion object {
        const val GAP_MILLIS = 300L
        const val MAX_LENGTH = 512
    }
}
