package com.zirp.kiosk.api

import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.IOException
import java.net.InetAddress
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLException

/** What may travel without encryption, and that https is never weaker than it looks. */
class PlainTextTest {
    private fun ip(text: String) = InetAddress.getByName(text)

    @Test
    fun onlyPrivateAddressesMayBeReachedWithoutEncryption() {
        for (a in listOf("10.1.2.3", "172.16.0.1", "172.31.255.1", "192.168.1.10", "127.0.0.1", "169.254.3.4", "fd12::1", "fe80::1", "::1")) {
            assertTrue(a, LanOnly.isPrivate(ip(a)))
        }
        for (a in listOf("192.0.2.10", "172.32.0.1", "172.15.0.1", "11.0.0.1", "192.169.0.1", "0.0.0.0", "2001:db8::1")) {
            assertFalse(a, LanOnly.isPrivate(ip(a)))
        }
    }

    /** The name resolves to a public address: refused after the connection, before a byte of the request. */
    @Test
    fun aPlainRequestToAPublicAddressSendsNothing() {
        MockWebServer().use { server ->
            server.enqueue(MockResponse().setBody("{}"))
            val client = HttpKioskApi.defaultClient().newBuilder()
                .apply { networkInterceptors().clear() }
                .addNetworkInterceptor(LanOnly { false })
                .build()
            val api = HttpKioskApi(server.url("/").toString(), "kiosk-test", { "the-credential" }, client)
            try {
                runBlocking { api.device() }
                fail("sent the credential in plain text")
            } catch (e: IOException) {
                assertTrue(e.message!!, e.message!!.contains("not encrypted"))
            }
            assertEquals(0, server.requestCount)
        }
        assertTrue(HttpKioskApi.defaultClient().networkInterceptors.any { it is LanOnly })
        assertTrue(HttpKioskApi.clientFor("https://192.0.2.10:8761", PIN).networkInterceptors.any { it is LanOnly })
    }

    /** A redirect could carry the credential from https to http, or to another computer. */
    @Test
    fun redirectsAreNotFollowed() = MockWebServer().use { server ->
        server.enqueue(MockResponse().setResponseCode(307).setHeader("Location", server.url("/elsewhere")))
        try {
            runBlocking { HttpKioskApi(server.url("/").toString(), "kiosk-test", { "secret" }).device() }
            fail("followed")
        } catch (e: ApiException) {
            assertEquals(307, e.status)
        }
        assertEquals(1, server.requestCount)
    }

    @Test
    fun httpsWithoutAPinNeverReachesTheClientThatSkipsTheHostName() {
        for (blank in listOf("", "  ")) {
            val client = HttpKioskApi.clientFor("https://192.0.2.10:8761", blank)
            assertSame(OkHttpClient().hostnameVerifier, client.hostnameVerifier)
            try {
                PinnedTls.client(OkHttpClient(), blank)
                fail("a pinned client without a pin")
            } catch (_: IllegalArgumentException) {
            }
        }
        // And in practice: a self-signed server is refused, by the API and by pairing.
        val certificate = HeldCertificate.Builder().commonName("someone").addSubjectAlternativeName("localhost").build()
        MockWebServer().use { server ->
            server.useHttps(HandshakeCertificates.Builder().heldCertificate(certificate).build().sslSocketFactory(), false)
            server.start()
            val url = server.url("/").toString()
            for (attempt in listOf<suspend () -> Unit>(
                { HttpKioskApi(url, "kiosk-test", { "secret" }, HttpKioskApi.clientFor(url, "")).device() },
                { HttpKioskApi(url, "kiosk-test", { "secret" }).device() },
                { KioskPairing(url, "").start("Exit kiosk", "1.0") },
            )) {
                try {
                    runBlocking { attempt() }
                    fail("trusted an unknown certificate")
                } catch (_: SSLException) {
                }
            }
            assertEquals(0, server.requestCount)
        }
    }

    /** A kiosk board without a clock battery wakes up in 1970 or 2015, with no internet to correct it. */
    @Test
    fun aWrongClockOnTheKioskDoesNotMatterToThePin() {
        val now = System.currentTimeMillis()
        val year = TimeUnit.DAYS.toMillis(365)
        for ((from, until) in listOf(now + year to now + 2 * year, now - 2 * year to now - year)) {
            val certificate = HeldCertificate.Builder().validityInterval(from, until).build()
            MockWebServer().use { server ->
                server.useHttps(HandshakeCertificates.Builder().heldCertificate(certificate).build().sslSocketFactory(), false)
                server.enqueue(MockResponse().setBody("""{"token":"t"}"""))
                server.enqueue(MockResponse().setBody("""{"device_id":"kiosk-test"}"""))
                val url = server.url("/").toString()
                val api = HttpKioskApi(url, "kiosk-test", { "secret" }, HttpKioskApi.clientFor(url, PinnedTls.pinOf(certificate.certificate)))
                assertEquals("kiosk-test", runBlocking { api.device() }.deviceId)
            }
        }
    }

    private companion object {
        const val PIN = "sha256/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    }
}
