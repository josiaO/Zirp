package com.zirp.kiosk.api

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class SetupCodeTest {
    private val pin = "sha256/" + "A".repeat(43) + "="

    private fun refused(text: String): String = try {
        SetupCode.parse(text)
        fail("accepted $text")
        ""
    } catch (e: SetupCode.Refused) {
        e.message!!
    }

    @Test
    fun readsWhatTheDesktopShows() {
        // The exact text of tests/test_kiosk_tls.py::test_setup_code_says_where_the_pc_is_and_nothing_secret.
        val plain = SetupCode.parse("""{"zirp_kiosk":1,"servers":["http://192.0.2.10:8760","http://198.51.100.4:8760"]}""")
        assertEquals(listOf("http://192.0.2.10:8760", "http://198.51.100.4:8760"), plain.servers)
        assertEquals("", plain.pin)

        val secure = SetupCode.parse(""" {"zirp_kiosk":1,"servers":["https://192.0.2.10:8761"],"server_pin":"$pin"} """)
        assertEquals(listOf("https://192.0.2.10:8761"), secure.servers)
        assertEquals(pin, secure.pin)
    }

    @Test
    fun aTicketOrADamagedCodeIsRefusedInWords() {
        for (other in listOf("", "tok-devkiosk0001", "https://example.com/p/abc", "{", "[]", """{"servers":["http://192.0.2.10:8760"]}""")) {
            assertTrue(other, refused(other).contains("not the kiosk setup code"))
        }
        assertTrue(refused("""{"zirp_kiosk":2,"servers":["http://192.0.2.10:8760"]}""").contains("newer Zirp"))
        assertTrue(refused("""{"zirp_kiosk":1,"servers":[]}""").contains("no usable address"))
        assertTrue(refused("""{"zirp_kiosk":1,"servers":["ftp://192.0.2.10"]}""").contains("no usable address"))
        assertTrue(refused("""{"zirp_kiosk":1,"servers":["https://192.0.2.10:8761"],"server_pin":"sha256/x"}""").contains("damaged"))
    }

    @Test
    fun encryptionIsNeverHalfThere() {
        for (half in listOf(
            """{"zirp_kiosk":1,"servers":["https://192.0.2.10:8761"]}""",
            """{"zirp_kiosk":1,"servers":["http://192.0.2.10:8760"],"server_pin":"$pin"}""",
            """{"zirp_kiosk":1,"servers":["https://192.0.2.10:8761","http://192.0.2.10:8760"],"server_pin":"$pin"}""",
            """{"zirp_kiosk":1,"servers":["https://192.0.2.10:8761","http://192.0.2.10:8760"]}""",
        )) assertTrue(half, refused(half).contains("mixes encrypted and plain"))
    }

    @Test
    fun knowsACodeBeingTypedByAScanner() {
        assertTrue(SetupCode.looksLikeOne("{\"zirp"))
        assertFalse(SetupCode.looksLikeOne("192.0.2.10"))
    }
}
