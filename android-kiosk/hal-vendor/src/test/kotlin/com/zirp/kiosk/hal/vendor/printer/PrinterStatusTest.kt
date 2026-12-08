package com.zirp.kiosk.hal.vendor.printer

import com.zirp.kiosk.hal.PrinterStatus
import com.zirp.kiosk.hal.vendor.serial.SerialTransport
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PrinterStatusTest {
    /** A port with a printer listening at [printerBaud] that answers DLE EOT with [reply]; at other speeds it hears noise. */
    private class FakePort(
        private val printerBaud: Int?,
        private val reply: Int = 0x12,
        private val noise: Int? = null,
        private val canChangeBaud: Boolean = true,
        var baud: Int = 9600,
    ) : SerialTransport {
        private val pending = ArrayDeque<Byte>()
        val written = mutableListOf<ByteArray>()

        override fun write(bytes: ByteArray) {
            written += bytes
            if (bytes.size == 3 && bytes[0] == 0x10.toByte() && bytes[1] == 0x04.toByte()) {
                when {
                    baud == printerBaud -> pending.addLast(reply.toByte())
                    noise != null -> pending.addLast(noise.toByte())
                }
            }
        }

        override fun read(buffer: ByteArray, timeoutMillis: Int): Int {
            var n = 0
            while (pending.isNotEmpty() && n < buffer.size) buffer[n++] = pending.removeFirst()
            return n
        }

        override fun drain() = pending.clear()
        override fun setBaud(baud: Int): Boolean {
            if (!canChangeBaud) return false
            this.baud = baud
            return true
        }
        override fun close() = Unit
    }

    @Test
    fun onlyRealStatusBytesCount() {
        assertTrue(EscPosPrinter.isStatusByte(0x12))       // ready
        assertTrue(EscPosPrinter.isStatusByte(0x72))       // paper out
        assertTrue(EscPosPrinter.isStatusByte(0x1E))       // paper low
        assertFalse(EscPosPrinter.isStatusByte(0x00))
        assertFalse(EscPosPrinter.isStatusByte(0xFF))
        assertFalse(EscPosPrinter.isStatusByte(0x60))      // noise that used to read as paper out
        assertFalse(EscPosPrinter.isStatusByte(0xE0))
    }

    @Test
    fun noiseIsUnknownNotPaperOut() = runBlocking {
        val printer = EscPosPrinter(FakePort(printerBaud = null, noise = 0xE0))
        assertEquals(PrinterStatus.UNKNOWN, printer.status())
    }

    @Test
    fun paperSensorBitsAreRead() = runBlocking {
        assertEquals(PrinterStatus.READY, EscPosPrinter(FakePort(9600, reply = 0x12)).status())
        assertEquals(PrinterStatus.PAPER_LOW, EscPosPrinter(FakePort(9600, reply = 0x1E)).status())
        assertEquals(PrinterStatus.PAPER_OUT, EscPosPrinter(FakePort(9600, reply = 0x72)).status())
    }

    @Test
    fun findsThePrintersSpeed() {
        val port = FakePort(printerBaud = 115200, noise = 0xF8)
        assertEquals(115200, EscPosPrinter.findBaud(port, configured = 9600))
        assertEquals(115200, port.baud)
    }

    @Test
    fun keepsTheConfiguredSpeedWhenNothingAnswers() {
        val port = FakePort(printerBaud = null)
        assertNull(EscPosPrinter.findBaud(port, configured = 19200))
        assertEquals(19200, port.baud)
    }

    @Test
    fun aPortWithoutBaudIsAskedOnce() {
        val port = FakePort(printerBaud = null, canChangeBaud = false)
        assertNull(EscPosPrinter.findBaud(port, configured = 9600))
        assertEquals(1, port.written.size)
    }
}
