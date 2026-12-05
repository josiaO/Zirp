package com.zirp.kiosk.hal.vendor.scanner

import org.junit.Assert.assertEquals
import org.junit.Test

class LineSplitterTest {
    @Test
    fun splitsOnCrLfAndIgnoresEmptyLinesAndControlBytes() {
        val out = mutableListOf<String>()
        val s = LineSplitter { out += it }
        "https://pay.example/r/tok-1\r\n\r\nT000TEST\n\u0002x\u0003y\r".toByteArray().forEach(s::feed)
        assertEquals(listOf("https://pay.example/r/tok-1", "T000TEST", "xy"), out)
    }
}
