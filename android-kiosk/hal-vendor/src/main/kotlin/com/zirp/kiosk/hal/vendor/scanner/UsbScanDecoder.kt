package com.zirp.kiosk.hal.vendor.scanner

/**
 * Turns the USB input reports of a scanner into codes, without Android's keyboard.
 *
 * [keyboard] scanners (HID boot keyboard: a scanner in keyboard mode) send key reports:
 * modifier byte, reserved byte, up to six key usages. Other scanners send data:
 * - HID-POS reports: a report id, a length byte, then the code (padded with zeros);
 * - VGuang protocol frames: 55 AA, a header with a little-endian length, the code, a check byte;
 * - plain bytes (bulk or CDC): the code itself.
 *
 * A code ends at CR, LF or Tab, or when the scanner goes quiet ([idle]), for scanners set
 * to send no suffix.
 */
class UsbScanDecoder(
    private val keyboard: Boolean,
    /** Reports come from a HID interface (fixed-size reports with a header), not a byte stream. */
    private val hid: Boolean = true,
    private val maxLength: Int = 512,
    private val emit: (String) -> Unit,
) {
    private val text = StringBuilder()
    private var held = emptySet<Int>()

    fun feed(report: ByteArray, length: Int = report.size) {
        val n = length.coerceAtMost(report.size)
        if (n <= 0) return
        if (keyboard) return keys(report, n)
        if (frame(report, n)) return
        data(payload(report, n, hid))
    }

    /** The scanner has been quiet for a moment: whatever was read is one code. */
    fun idle() {
        pending = null          // a VGuang frame cut short is never a code
        end()
    }

    // --- VGuang frames longer than one report ---------------------------------------------
    //
    // The original kiosk app reads its VGuang head through libvbar, which joins the 64-byte
    // USB reports of one answer (55 AA cmd status lenL lenH, then the code) before reading
    // the length. A receipt QR (a pay link with its token) is longer than one report, so
    // the code is collected here across reports by the length in the frame header.

    private var pending: java.io.ByteArrayOutputStream? = null
    private var pendingLength = 0

    /** True when the report was (part of) a VGuang frame and has been used. */
    private fun frame(report: ByteArray, n: Int): Boolean {
        val b = { i: Int -> report[i].toInt() and 0xFF }
        val collecting = pending
        if (collecting != null && !(n >= 2 && b(0) == 0x55 && b(1) == 0xAA)) {
            collecting.write(report, 0, minOf(n, pendingLength - collecting.size()))
            if (collecting.size() >= pendingLength) finishFrame()
            return true
        }
        pending = null
        if (n < 6 || b(0) != 0x55 || b(1) != 0xAA) return false
        // The library's answer layout: 55 AA cmd status(0) lenL lenH data. A frame that fits in
        // this report is left to [payload], which also knows the 5-byte header.
        val length = b(4) or (b(5) shl 8)
        if (b(3) != 0 || length <= 0 || length > MAX_FRAME || 6 + length <= n) return false
        pending = java.io.ByteArrayOutputStream(length).also { it.write(report, 6, n - 6) }
        pendingLength = length
        return true
    }

    private fun finishFrame() {
        val bytes = pending?.toByteArray() ?: return
        pending = null
        data(bytes.copyOf(minOf(bytes.size, pendingLength)))
        end()
    }

    private fun end() {
        val code = text.toString().trim()
        text.setLength(0)
        if (code.isNotEmpty()) emit(code)
    }

    private fun add(c: Char) {
        if (text.length < maxLength) text.append(c)
    }

    private fun data(bytes: ByteArray) {
        for (b in bytes) {
            val c = b.toInt() and 0xFF
            when {
                c == CR || c == LF || c == TAB -> end()
                c in 0x20..0x7E -> add(c.toChar())
                else -> Unit                                  // padding, framing, non-ASCII
            }
        }
    }

    // --- keyboard reports ---------------------------------------------------------------

    private fun keys(report: ByteArray, n: Int) {
        // 8 bytes is the boot layout; 9 means a report id in front.
        val at = if (n == 9) 1 else 0
        if (n - at < 3) return
        val shift = (report[at].toInt() and 0x22) != 0
        val now = (at + 2 until minOf(n, at + 8)).map { report[it].toInt() and 0xFF }.filter { it > 3 }.toSet()
        for (usage in now) if (usage !in held) key(usage, shift)
        held = now
    }

    private fun key(usage: Int, shift: Boolean) {
        when (usage) {
            in 0x04..0x1D -> add(('a' + (usage - 0x04)).let { if (shift) it.uppercaseChar() else it })
            in 0x1E..0x26 -> add(if (shift) "!@#$%^&*("[usage - 0x1E] else '1' + (usage - 0x1E))
            0x27 -> add(if (shift) ')' else '0')
            0x28, 0x2B, 0x58 -> end()                         // Enter, Tab, keypad Enter
            0x2C -> add(' ')
            in 0x59..0x61 -> add('1' + (usage - 0x59))        // keypad 1-9
            0x62 -> add('0')
            0x63 -> add('.')
            0x54 -> add('/')
            0x55 -> add('*')
            0x56 -> add('-')
            0x57 -> add('+')
            else -> PUNCTUATION[usage]?.let { add(if (shift) it.second else it.first) }
        }
    }

    companion object {
        private const val CR = 0x0D
        private const val LF = 0x0A
        private const val TAB = 0x09
        /** libvbar reads one answer into 1024 bytes. */
        private const val MAX_FRAME = 1024

        private val PUNCTUATION = mapOf(
            0x2D to ('-' to '_'), 0x2E to ('=' to '+'), 0x2F to ('[' to '{'), 0x30 to (']' to '}'),
            0x31 to ('\\' to '|'), 0x33 to (';' to ':'), 0x34 to ('\'' to '"'), 0x35 to ('`' to '~'),
            0x36 to (',' to '<'), 0x37 to ('.' to '>'), 0x38 to ('/' to '?'),
        )

        /** The code bytes inside one data report; [hid] reports may carry a report id and length. */
        fun payload(report: ByteArray, n: Int, hid: Boolean): ByteArray {
            val b = { i: Int -> report[i].toInt() and 0xFF }
            // VGuang frame: 55 AA, then either cmd lenL lenH or cmd status lenL lenH, the data, one check byte.
            if (n >= 6 && b(0) == 0x55 && b(1) == 0xAA) {
                for (header in intArrayOf(5, 6)) {
                    val len = b(header - 2) or (b(header - 1) shl 8)
                    val end = header + len
                    if (len > 0 && end + 1 <= n && (end + 1 until n).all { b(it) == 0 }) return report.copyOfRange(header, end)
                }
            }
            // A byte stream (bulk, CDC) is the code itself; only HID reports have a header.
            if (!hid) return report.copyOf(n)
            val header = { v: Int -> v in 1..0x1F && v != CR && v != LF && v != TAB }
            // HID-POS: report id (not text), then a length that fits.
            if (n >= 3 && header(b(0)) && b(1) in 1..(n - 2)) return report.copyOfRange(2, 2 + b(1))
            // Length first, no report id.
            if (n >= 2 && header(b(0)) && b(0) <= n - 1) return report.copyOfRange(1, 1 + b(0))
            return report.copyOf(n)
        }
    }
}
