package com.zirp.kiosk.api

import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class PairingTest {
    private fun https(certificate: HeldCertificate) = MockWebServer().apply {
        useHttps(HandshakeCertificates.Builder().heldCertificate(certificate).build().sslSocketFactory(), false)
        start()
    }

    private val answer = MockResponse().setHeader("Content-Type", "application/json").setBody("""{"request_id":"r1","code":"4821"}""")

    /** An address on this machine where nothing listens. */
    private fun silent(): String = java.net.ServerSocket(0).use { "http://127.0.0.1:${it.localPort}" }

    @Test
    fun triesEveryAddressOfThePc() = runTest {
        val server = MockWebServer().apply { start(); enqueue(answer) }
        server.use {
            val (pairing, start) = KioskPairing.startAny(listOf(silent(), "http://127.0.0.1:${server.port}"), "", "Exit", "1.0")
            assertEquals("4821", start.code)
            assertEquals("http://127.0.0.1:${server.port}", pairing.baseUrl)
        }
        // An answer says more than an address that is silent.
        MockWebServer().use { old ->
            old.start(); old.enqueue(MockResponse().setResponseCode(404))
            try {
                KioskPairing.startAny(listOf(silent(), "http://127.0.0.1:${old.port}", silent()), "", "Exit", "1.0")
                fail("expected a refusal")
            } catch (e: ApiException) {
                assertEquals(404, e.status)
            }
        }
    }

    @Test
    fun aScannedPinIsCheckedBeforeAnythingIsSent() = runTest {
        val real = HeldCertificate.Builder().build()
        val pin = PinnedTls.pinOf(real.certificate)
        https(real).use { server ->
            server.enqueue(answer)
            val (pairing, _) = KioskPairing.startAny(listOf("https://127.0.0.1:${server.port}"), pin, "Exit", "1.0")
            // The pin stays when the server does not repeat it.
            assertEquals(pin, pairing.pinFor(PairingStatus(status = "approved")))
            assertEquals("https://127.0.0.1:${server.port}", pairing.serverUrlFor(PairingStatus(status = "approved")))
        }
        https(HeldCertificate.Builder().build()).use { impostor ->
            impostor.enqueue(answer)
            try {
                KioskPairing.startAny(listOf("https://127.0.0.1:${impostor.port}", silent()), pin, "Exit", "1.0")
                fail("paired with another server")
            } catch (_: javax.net.ssl.SSLException) {
            }
            assertEquals(0, impostor.requestCount)
        }
        // A pin left over from before means nothing for a plain address.
        assertEquals("", KioskPairing("192.0.2.10", pin).pinFor(PairingStatus(status = "approved")))
    }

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
