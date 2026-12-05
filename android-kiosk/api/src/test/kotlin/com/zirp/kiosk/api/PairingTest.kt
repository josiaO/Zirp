package com.zirp.kiosk.api

import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class PairingTest {
    @Test
    fun anAddressAsAnAttendantTypesIt() {
        assertEquals("http://192.0.2.10:8760", ServerAddress.normalize(" 192.0.2.10 "))
        assertEquals("http://192.0.2.10:9000", ServerAddress.normalize("192.0.2.10:9000"))
        assertEquals("http://192.0.2.10:8760", ServerAddress.normalize("http://192.0.2.10:8760/"))
        assertEquals("http://zirp-pc:8760", ServerAddress.normalize("zirp-pc"))
        assertEquals("http://192.0.2.10", ServerAddress.normalize("http://192.0.2.10:80"))
        assertEquals("https://192.0.2.10:8761", ServerAddress.normalize("https://192.0.2.10:8761"))
        for (bad in listOf("", "   ", "http://")) {
            try {
                ServerAddress.normalize(bad)
                fail("accepted '$bad'")
            } catch (_: IllegalArgumentException) {
            }
        }
    }

    @Test
    fun asksThenCollectsWithItsSecret() = runTest {
        val server = MockWebServer()
        server.start()
        try {
            fun json(body: String, code: Int = 200) = MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)
            server.enqueue(json("""{"request_id":"r1","code":"4821","expires_in":900}"""))
            server.enqueue(json("""{"status":"pending","code":"4821"}"""))
            server.enqueue(json("""{"status":"approved","device_id":"kiosk-1","credential":"c","name":"Exit","tls":{"port":8761,"pin":"sha256/x"}}"""))
            val pairing = KioskPairing("${server.hostName}:${server.port}")

            val start = pairing.start("Exit", "1.0")
            assertEquals("4821", start.code)
            assertEquals("pending", pairing.poll(start.requestId).status)
            val done = pairing.poll(start.requestId)
            assertEquals("kiosk-1", done.deviceId)
            assertEquals("https://${server.hostName}:8761", pairing.serverUrlFor(done))

            val ask = server.takeRequest()
            assertEquals("/kiosk/v1/pairing", ask.path)
            assertTrue(ask.body.readUtf8().contains(pairing.secret))
            val poll = server.takeRequest()
            assertEquals("/kiosk/v1/pairing/r1", poll.path)
            assertEquals(pairing.secret, poll.getHeader("X-Pairing-Secret"))
            assertTrue(pairing.secret.length >= 32)

            server.enqueue(json("""{"detail":{"code":"too_many_requests","message":"busy"}}""", 429))
            try {
                pairing.start("Exit", "1.0")
                fail("expected a refusal")
            } catch (e: ApiException) {
                assertEquals("too_many_requests", e.code)
            }
        } finally {
            server.shutdown()
        }
    }
}
