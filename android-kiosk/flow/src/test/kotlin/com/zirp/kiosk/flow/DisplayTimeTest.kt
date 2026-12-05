package com.zirp.kiosk.flow

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class DisplayTimeTest {
    @Test
    fun `shows the wall clock of the offset the server sent`() {
        assertEquals("04/12/2026 14:27", DisplayTime.clock("2026-12-04T14:27:22.451+03:00"))
        assertEquals("04/12/2026 11:27", DisplayTime.clock("2026-12-04T11:27:22+00:00"))
        assertEquals("01/01/2027 00:05", DisplayTime.clock("2027-01-01T00:05Z"))
    }

    @Test
    fun `rejects what is not a date-time`() {
        assertNull(DisplayTime.clock(null))
        assertNull(DisplayTime.clock(""))
        assertNull(DisplayTime.clock("yesterday"))
    }

    @Test
    fun `splits a stay into days, hours and minutes`() {
        assertEquals(DisplayTime.Stay(0, 0, 0), DisplayTime.stay(-30))
        assertEquals(DisplayTime.Stay(0, 0, 4), DisplayTime.stay(299))
        assertEquals(DisplayTime.Stay(0, 2, 5), DisplayTime.stay(2 * 3600 + 5 * 60 + 59))
        assertEquals(DisplayTime.Stay(1, 3, 0), DisplayTime.stay(27 * 3600))
    }
}
