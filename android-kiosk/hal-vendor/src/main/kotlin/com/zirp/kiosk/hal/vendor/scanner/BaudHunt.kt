package com.zirp.kiosk.hal.vendor.scanner

import com.zirp.kiosk.hal.vendor.serial.LineSettings
import java.io.ByteArrayOutputStream

/**
 * Collects one scan's bytes from a serial scanner and tells a real code from noise.
 * A scanner read at the wrong speed still sends bytes, but they come out as mostly
 * non-text; then the burst is dropped (no false "not found") and the next common speed
 * is tried, so the second or third scan reads. The first clean scan fixes the speed.
 */
class BaudHunt(configured: Int) {
    private val order = (listOf(configured) + LineSettings.COMMON_BAUDS).filter { it > 0 }.distinct()
    private var index = 0
    private val burst = ByteArrayOutputStream()

    /** The speed being listened at now. */
    val baud: Int get() = order[index]

    /** True once a clean scan came through: the speed is right and stays. */
    var settled = false
        private set

    fun add(bytes: ByteArray, n: Int) = burst.write(bytes, 0, n)

    /**
     * The scanner went quiet: returns the scan's bytes, or null when they were noise.
     * After noise, [baud] has moved on to the next speed to try.
     */
    fun end(): ByteArray? {
        val bytes = burst.toByteArray()
        burst.reset()
        if (bytes.isEmpty()) return null
        if (!noisy(bytes)) {
            if (bytes.size >= MIN_CLEAN) settled = true
            return bytes
        }
        if (!settled && order.size > 1) index = (index + 1) % order.size
        return null
    }

    companion object {
        private const val MIN_CLEAN = 3

        /** More than a quarter non-text bytes, and not a VGuang frame (55 AA, which has a binary header). */
        fun noisy(bytes: ByteArray): Boolean {
            if (bytes.size >= 2 && bytes[0] == 0x55.toByte() && bytes[1] == 0xAA.toByte()) return false
            val bad = bytes.count { b ->
                val c = b.toInt() and 0xFF
                !(c in 0x20..0x7E || c == 0x0D || c == 0x0A || c == 0x09)
            }
            return bytes.size >= 2 && bad * 4 > bytes.size
        }
    }
}
