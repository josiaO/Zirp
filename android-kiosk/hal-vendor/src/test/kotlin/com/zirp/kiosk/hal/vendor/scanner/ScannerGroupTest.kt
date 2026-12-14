package com.zirp.kiosk.hal.vendor.scanner

import com.zirp.kiosk.hal.vendor.serial.SerialTransport
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ScannerGroupTest {
    /** A port that stays quiet, or sends [code] once, a moment after it opens. */
    private class Port(private val code: String?) : SerialTransport {
        private val opened = System.currentTimeMillis()
        private var sent = false
        @Volatile var closed = false

        override fun write(bytes: ByteArray) = Unit
        override fun read(buffer: ByteArray, timeoutMillis: Int): Int {
            if (code == null || sent || System.currentTimeMillis() - opened < 400) {
                Thread.sleep(timeoutMillis.toLong())
                return 0
            }
            sent = true
            val bytes = code.toByteArray()
            bytes.copyInto(buffer)
            return bytes.size
        }
        override fun drain() = Unit
        override fun setBaud(baud: Int) = true
        override fun close() { closed = true }
    }

    @Test
    fun theFirstPortACodeComesFromIsKeptAndSaved() = runBlocking {
        val quiet = Port(null)
        val scanner = Port("T000TEST\r\n")
        var found: Pair<String, Int>? = null
        val group = ScannerGroup(
            listOf("usb:067b:23a3@1-1.1" to SerialQrScanner({ quiet }, baud = 9600), "usb:067b:23a3@1-1.2" to SerialQrScanner({ scanner }, baud = 9600)),
        ) { name, baud -> found = name to baud }
        val code = withTimeout(5_000) { group.scans.first() }
        assertEquals("T000TEST", code)
        assertEquals("usb:067b:23a3@1-1.2" to 9600, found)
        Thread.sleep(300)
        assertTrue("the other port is let go", quiet.closed)
        group.close()
    }
}
