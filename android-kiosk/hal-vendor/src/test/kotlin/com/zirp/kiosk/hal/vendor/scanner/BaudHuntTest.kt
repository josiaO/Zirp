package com.zirp.kiosk.hal.vendor.scanner

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class BaudHuntTest {
    private fun bytes(vararg v: Int) = ByteArray(v.size) { v[it].toByte() }

    @Test
    fun aCleanScanPassesAndFixesTheSpeed() {
        val hunt = BaudHunt(9600)
        val code = "T000TEST\r\n".toByteArray()
        hunt.add(code, code.size)
        assertArrayEquals(code, hunt.end())
        assertTrue(hunt.settled)
        assertEquals(9600, hunt.baud)
    }

    @Test
    fun noiseIsDroppedAndTheNextSpeedTried() {
        val hunt = BaudHunt(9600)
        val noise = bytes(0xF0, 0x80, 0x00, 0xFE, 0x78, 0x86, 0x00, 0xE0)
        hunt.add(noise, noise.size)
        assertNull(hunt.end())
        assertEquals(115200, hunt.baud)
        assertFalse(hunt.settled)
        val code = "abc123".toByteArray()
        hunt.add(code, code.size)
        assertArrayEquals(code, hunt.end())
        assertEquals(115200, hunt.baud)
    }

    @Test
    fun aVguangFrameIsNotNoise() {
        val frame = bytes(0x55, 0xAA, 0x30, 5, 0) + "tok-1".toByteArray() + bytes(0x5A)
        assertFalse(BaudHunt.noisy(frame))
    }

    @Test
    fun theSpeedsGoRoundWithoutRepeatingTheConfiguredOne() {
        val hunt = BaudHunt(19200)
        val seen = mutableListOf(hunt.baud)
        repeat(6) {
            hunt.add(bytes(0xFF, 0x00, 0xFF), 3)
            hunt.end()
            seen += hunt.baud
        }
        assertEquals(listOf(19200, 9600, 115200, 38400, 57600, 4800, 19200), seen)
    }
}
