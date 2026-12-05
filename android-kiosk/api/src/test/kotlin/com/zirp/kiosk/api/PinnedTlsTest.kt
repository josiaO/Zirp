package com.zirp.kiosk.api

import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.io.IOException

class PinnedTlsTest {
    private val server = MockWebServer()
    private val certificate = HeldCertificate.Builder().commonName("zirp-site-service").addSubjectAlternativeName("192.0.2.10").build()
    private val pin get() = PinnedTls.pinOf(certificate.certificate)

    @Before
    fun start() {
        server.useHttps(HandshakeCertificates.Builder().heldCertificate(certificate).build().sslSocketFactory(), false)
        server.start()
    }

    @After
    fun stop() = server.shutdown()

    private fun api(pin: String) = server.url("/").toString().let { url ->
        HttpKioskApi(url, "kiosk-test", { "secret" }, HttpKioskApi.clientFor(url, pin))
    }

    @Test
    fun theEnrolledSelfSignedServerIsTrusted() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"token":"t"}"""))
        server.enqueue(MockResponse().setBody("""{"device_id":"kiosk-test","last_note_seq":3}"""))
        assertEquals(3L, api(pin).device().lastNoteSeq)
    }

    @Test
    fun anyOtherServerKeyIsRefusedBeforeTheCredentialIsSent() = runBlocking {
        val other = PinnedTls.pinOf(HeldCertificate.Builder().build().certificate)
        try {
            api(other).device()
            fail("connected to a server with the wrong key")
        } catch (e: IOException) {
            assertTrue(e.toString(), e.toString().contains("pin") || e.cause.toString().contains("pin"))
        }
        assertEquals(0, server.requestCount)
    }

    @Test
    fun pinsAreNormalisedAndChecked() {
        assertEquals(pin, PinnedTls.normalize(pin.removePrefix("sha256/")))
        try {
            PinnedTls.normalize("sha256/AAAA")
            fail("short pin accepted")
        } catch (_: IllegalArgumentException) {
        }
        try {
            HttpKioskApi.clientFor("http://192.0.2.10:8760", pin)
            fail("pin with http accepted")
        } catch (_: IllegalArgumentException) {
        }
    }
}
