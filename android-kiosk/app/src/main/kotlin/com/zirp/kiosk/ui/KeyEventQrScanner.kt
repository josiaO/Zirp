package com.zirp.kiosk.ui

import android.view.KeyCharacterMap
import android.view.KeyEvent
import com.zirp.kiosk.hal.QrScanner
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.asSharedFlow

/**
 * A USB HID scanner "types" the code and presses Enter. Feed it every key event;
 * it emits one string per Enter or Tab, or, for a scanner set to send no suffix,
 * when the fast typing stops ([flushIfIdle], called a moment after the last key).
 * Keys from the on-screen keyboard are left alone while the plate field is in use.
 * A scanner that does not type at all is read by the USB or serial scanner instead.
 */
class KeyEventQrScanner(private val now: () -> Long = System::currentTimeMillis) : QrScanner {
    private val _scans = MutableSharedFlow<String>(extraBufferCapacity = 8)
    override val scans: Flow<String> = _scans.asSharedFlow()

    private val buffer = StringBuilder()
    private var lastKeyAt = 0L

    /**
     * Returns true when the event was consumed. [acceptVirtual]: also take keys from virtual
     * devices (some boards pass their scanner through as injected keys); false while the
     * driver is typing in the plate field, so the on-screen keyboard still works there.
     */
    fun onKeyEvent(event: KeyEvent, acceptVirtual: Boolean = false): Boolean {
        val virtual = event.deviceId == KeyCharacterMap.VIRTUAL_KEYBOARD || event.device?.isVirtual == true
        if (virtual && !acceptVirtual) return false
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

    /**
     * Call [IDLE_MILLIS] after a consumed key: if no key came since and enough was typed fast,
     * that was a scan without a suffix. A person does not type 4 characters in that rhythm.
     */
    fun flushIfIdle() {
        if (now() - lastKeyAt < IDLE_MILLIS || buffer.length < MIN_UNTERMINATED) return
        val code = buffer.toString().trim()
        buffer.setLength(0)
        if (code.isNotEmpty()) _scans.tryEmit(code)
    }

    companion object {
        const val GAP_MILLIS = 300L
        const val IDLE_MILLIS = 200L
        const val MAX_LENGTH = 512
        const val MIN_UNTERMINATED = 4
    }
}
