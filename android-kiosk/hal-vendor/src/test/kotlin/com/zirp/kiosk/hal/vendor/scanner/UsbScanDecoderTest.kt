package com.zirp.kiosk.hal.vendor.scanner

import com.zirp.kiosk.hal.vendor.serial.UsbIds
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class UsbScanDecoderTest {
    private fun bytes(vararg v: Int) = ByteArray(v.size) { v[it].toByte() }

    /** One key press and its release, as a boot keyboard sends them. */
    private fun press(usage: Int, shift: Boolean = false) =
        listOf(bytes(if (shift) 0x02 else 0, 0, usage, 0, 0, 0, 0, 0), bytes(0, 0, 0, 0, 0, 0, 0, 0))

    @Test
    fun keyboardReportsSpellTheCodeAndEnterEndsIt() {
        val out = mutableListOf<String>()
        val d = UsbScanDecoder(keyboard = true) { out += it }
        // "T0-a" + Enter: T is shift+t (0x17), 0 is 0x27, '-' 0x2D, a 0x04, Enter 0x28.
        (press(0x17, shift = true) + press(0x27) + press(0x2D) + press(0x04) + press(0x28)).forEach { d.feed(it) }
        assertEquals(listOf("T0-a"), out)
    }

    @Test
    fun aHeldKeyIsTypedOnceAndRepeatedLettersNeedARelease() {
        val out = mutableListOf<String>()
        val d = UsbScanDecoder(keyboard = true) { out += it }
        d.feed(bytes(0, 0, 0x04, 0, 0, 0, 0, 0))
        d.feed(bytes(0, 0, 0x04, 0, 0, 0, 0, 0))          // still held: not typed again
        d.feed(bytes(0, 0, 0, 0, 0, 0, 0, 0))
        d.feed(bytes(0, 0, 0x04, 0, 0, 0, 0, 0))          // pressed again
        d.feed(bytes(0, 0, 0, 0, 0, 0, 0, 0))
        d.idle()                                           // no Enter: the quiet ends it
        assertEquals(listOf("aa"), out)
    }

    @Test
    fun keyboardReportWithAReportIdInFront() {
        val out = mutableListOf<String>()
        val d = UsbScanDecoder(keyboard = true) { out += it }
        d.feed(bytes(1, 0, 0, 0x1E, 0, 0, 0, 0, 0))       // '1'
        d.feed(bytes(1, 0, 0, 0, 0, 0, 0, 0, 0))
        d.feed(bytes(1, 0, 0, 0x28, 0, 0, 0, 0, 0))       // Enter
        assertEquals(listOf("1"), out)
    }

    @Test
    fun hidPosReportsCarryAnIdAndALength() {
        val out = mutableListOf<String>()
        val d = UsbScanDecoder(keyboard = false, hid = true) { out += it }
        val code = "T000TEST".toByteArray()
        val report = ByteArray(64).also { r -> r[0] = 2; r[1] = code.size.toByte(); code.copyInto(r, 2); "]Q1".toByteArray().copyInto(r, 58) }
        d.feed(report)
        d.idle()
        assertEquals(listOf("T000TEST"), out)
    }

    @Test
    fun aLongCodeOverSeveralHidPosReportsIsOneCode() {
        val out = mutableListOf<String>()
        val d = UsbScanDecoder(keyboard = false, hid = true) { out += it }
        val url = "https://pay.example/r/" + "x".repeat(60)
        url.toByteArray().toList().chunked(56).forEach { part ->
            d.feed(ByteArray(64).also { r -> r[0] = 2; r[1] = part.size.toByte(); part.toByteArray().copyInto(r, 2) })
        }
        d.idle()
        assertEquals(listOf(url), out)
    }

    @Test
    fun vguangFramesAreUnwrapped() {
        val out = mutableListOf<String>()
        val d = UsbScanDecoder(keyboard = false, hid = false) { out += it }
        val code = "tok-1".toByteArray()
        // 55 AA, command, length (little endian), data, check byte.
        d.feed(bytes(0x55, 0xAA, 0x30, code.size, 0) + code + bytes(0x5A))
        d.idle()
        assertEquals(listOf("tok-1"), out)
    }

    /** 64-byte HID reports of one VGuang answer, as libvbar receives them: 55 AA cmd 00 lenL lenH code. */
    private fun vguangReports(code: ByteArray): List<ByteArray> {
        val frame = bytes(0x55, 0xAA, 0x30, 0x00, code.size and 0xFF, code.size shr 8) + code
        return frame.toList().chunked(64).map { part -> ByteArray(64).also { part.toByteArray().copyInto(it) } }
    }

    @Test
    fun aVguangCodeLongerThanOneReportIsJoined() {
        val out = mutableListOf<String>()
        val d = UsbScanDecoder(keyboard = false, hid = true) { out += it }
        val url = "https://pay.example/r/" + "t".repeat(120)
        val reports = vguangReports(url.toByteArray())
        assertEquals(3, reports.size)
        reports.forEach { d.feed(it) }
        assertEquals(listOf(url), out)
        d.idle()
        assertEquals(listOf(url), out)
    }

    @Test
    fun aVguangCodeThatFitsOneReportStillReads() {
        val out = mutableListOf<String>()
        val d = UsbScanDecoder(keyboard = false, hid = true) { out += it }
        vguangReports("tok-12345".toByteArray()).forEach { d.feed(it) }
        d.idle()
        assertEquals(listOf("tok-12345"), out)
    }

    @Test
    fun aVguangFrameCutShortIsDroppedAndTheNextScanReads() {
        val out = mutableListOf<String>()
        val d = UsbScanDecoder(keyboard = false, hid = true) { out += it }
        val long = vguangReports(("A".repeat(100)).toByteArray())
        d.feed(long[0])
        d.idle()                                   // the rest never came
        assertEquals(emptyList<String>(), out)
        val next = "https://pay.example/r/" + "n".repeat(70)
        vguangReports(next.toByteArray()).forEach { d.feed(it) }
        assertEquals(listOf(next), out)
    }

    @Test
    fun aNewVguangFrameRestartsOneLeftOpen() {
        val out = mutableListOf<String>()
        val d = UsbScanDecoder(keyboard = false, hid = true) { out += it }
        d.feed(vguangReports(("B".repeat(100)).toByteArray())[0])
        val next = "C".repeat(90)
        vguangReports(next.toByteArray()).forEach { d.feed(it) }
        assertEquals(listOf(next), out)
    }

    @Test
    fun aPlainByteStreamSplitsOnLineEndsEvenAtTheStartOfAChunk() {
        val out = mutableListOf<String>()
        val d = UsbScanDecoder(keyboard = false, hid = false) { out += it }
        d.feed("ABC".toByteArray())
        d.feed("\r\nDEF\r\n".toByteArray())
        assertEquals(listOf("ABC", "DEF"), out)
    }

    @Test
    fun usbIdsAcceptWhatSetupShows() {
        assertEquals(UsbIds(null, null), UsbIds.parse(""))
        assertEquals(UsbIds(null, null), UsbIds.parse("usb"))
        assertEquals(UsbIds(0x0483, null), UsbIds.parse("0483"))
        assertEquals(UsbIds(0x0483, 0x5720), UsbIds.parse("usb:0483:5720"))
        assertEquals(UsbIds(0x0483, 0x5720), UsbIds.parse("0483:5720 Some Printer"))
        assertEquals(UsbIds(0x1a86, 0x7523), UsbIds.parse(" 0x1A86:0x7523 "))
        assertThrows(IllegalArgumentException::class.java) { UsbIds.parse("printer") }
        assertThrows(IllegalArgumentException::class.java) { UsbIds.parse("1:2:3") }
        // Several identical adapters: the socket picks one.
        assertEquals(UsbIds(0x067b, 0x23a3, "1-1.3"), UsbIds.parse("usb:067b:23a3@1-1.3"))
        assertEquals("067b:23a3@1-1.3", UsbIds.parse("usb:067b:23a3@1-1.3").text())
        assertThrows(IllegalArgumentException::class.java) { UsbIds.parse("usb:@1-1.3") }
        assertThrows(IllegalArgumentException::class.java) { UsbIds.parse("067b:23a3@1;reboot") }
    }
}
