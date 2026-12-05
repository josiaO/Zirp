package com.zirp.kiosk.hal.vendor.printer

import com.zirp.kiosk.hal.ReceiptDoc
import com.zirp.kiosk.hal.ReceiptKind
import com.zirp.kiosk.hal.vendor.serial.NetworkTransport
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class EscPosPrinterTest {
    private fun text(bytes: ByteArray) = String(bytes, Charsets.US_ASCII)

    @Test
    fun wrapsLongLinesAtSpaces() {
        assertEquals(listOf("short"), EscPosPrinter.wrap("short", 32))
        assertEquals(listOf("Please keep this receipt until", "you leave the parking"),
            EscPosPrinter.wrap("Please keep this receipt until you leave the parking", 32))
        assertEquals(listOf("A".repeat(32), "AAAA"), EscPosPrinter.wrap("A".repeat(36), 32))
    }

    @Test
    fun headerFooterCutAndFeedFollowTheOptions() {
        val doc = ReceiptDoc(ReceiptKind.PAID, listOf("PAID", "Total  TZS 4,000"))
        val full = EscPosPrinter.render(doc, PrinterOptions(header = listOf("Welcome"), footer = listOf("Asante – karibu tena")))
        val shown = text(full)
        assertTrue(shown.indexOf("Welcome") < shown.indexOf("PAID"))
        assertTrue(shown.contains("Asante - karibu tena"))
        assertArrayEquals(byteArrayOf(0x1D, 0x56, 0x42, 0), full.copyOfRange(full.size - 4, full.size))

        val partial = EscPosPrinter.render(doc, PrinterOptions(cut = PrinterOptions.Cut.PARTIAL, feedLines = 6))
        assertArrayEquals(byteArrayOf(0x1B, 0x64, 6, 0x1D, 0x56, 0x42, 1), partial.copyOfRange(partial.size - 7, partial.size))
        val none = EscPosPrinter.render(doc, PrinterOptions(cut = PrinterOptions.Cut.NONE, feedLines = 3))
        assertArrayEquals(byteArrayOf(0x1B, 0x64, 3), none.copyOfRange(none.size - 3, none.size))
    }

    @Test
    fun accentsAndTypographyPrintAsAscii() {
        assertEquals("Cafe . 'ok' ...", text(EscPosPrinter.ascii("Café · ‘ok’ …")))
    }

    @Test
    fun networkPrinterAddresses() {
        NetworkTransport.parse("192.0.2.50")
        NetworkTransport.parse("192.0.2.50:9101")
        assertTrue(runCatching { NetworkTransport.parse(" ") }.isFailure)
    }
}
