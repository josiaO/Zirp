package com.zirp.kiosk.api

import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

class HttpKioskApiTest {
    private lateinit var server: MockWebServer
    private lateinit var api: HttpKioskApi

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        api = HttpKioskApi(server.url("/").toString(), "kiosk-0123456789ab", { "test-credential" })
    }

    @After
    fun tearDown() = server.shutdown()

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    @Test
    fun signsInOnceThenSendsTheBearerToken() = runTest {
        server.enqueue(json("""{"token":"t1","access_token":"t1","token_type":"bearer","username":"k","permissions":[]}"""))
        server.enqueue(json("""{"device_id":"kiosk-0123456789ab","last_note_seq":41}"""))
        server.enqueue(json("""{"device_id":"kiosk-0123456789ab","last_note_seq":42}"""))

        assertEquals(41, api.device().lastNoteSeq)
        assertEquals(42, api.device().lastNoteSeq)

        val auth = server.takeRequest()
        assertEquals("/kiosk/auth", auth.path)
        assertTrue(auth.body.readUtf8().contains("\"device_id\":\"kiosk-0123456789ab\""))
        assertEquals("Bearer t1", server.takeRequest().getHeader("Authorization"))
        assertEquals("Bearer t1", server.takeRequest().getHeader("Authorization"))
        assertEquals(3, server.requestCount)
    }

    @Test
    fun aRejectedTokenSignsInAgainOnceAndRetries() = runTest {
        server.enqueue(json("""{"token":"old"}"""))
        server.enqueue(json("""{"detail":"expired"}""", 401))
        server.enqueue(json("""{"token":"new"}"""))
        server.enqueue(json("""{"device_id":"d","last_note_seq":7}"""))

        assertEquals(7, api.device().lastNoteSeq)
        server.takeRequest()
        assertEquals("Bearer old", server.takeRequest().getHeader("Authorization"))
        assertEquals("/kiosk/auth", server.takeRequest().path)
        assertEquals("Bearer new", server.takeRequest().getHeader("Authorization"))
    }

    @Test
    fun serverErrorCodesBecomeApiExceptions() = runTest {
        server.enqueue(json("""{"token":"t"}"""))
        server.enqueue(json("""{"detail":{"code":"nothing_due","message":"Nothing to pay for this visit."}}""", 409))
        try {
            api.openOperation("6f1c2b0a9e3d4f5a8b7c6d5e4f3a2b1c", 18342)
            fail("expected ApiException")
        } catch (e: ApiException) {
            assertEquals(409, e.status)
            assertEquals("nothing_due", e.code)
            assertEquals(false, e.isTransient)
        }
    }

    @Test
    fun lookupEncodesTheRawScanAsOneQueryParameter() = runTest {
        server.enqueue(json("""{"token":"t"}"""))
        server.enqueue(json("""{"visit_id":1,"plate":"T000TEST","remaining":4000,"cash_allowed":true}"""))
        val visit = api.lookup("https://pay.example/p/tok abc&x=1")
        assertEquals(4000, visit.remaining)
        server.takeRequest()
        val path = server.takeRequest().requestUrl!!
        assertEquals("/kiosk/v1/visits/lookup", path.encodedPath)
        assertEquals("https://pay.example/p/tok abc&x=1", path.queryParameter("q"))
    }

    @Test
    fun noteReportGoesToTheOperationsNotesRoute() = runTest {
        server.enqueue(json("""{"token":"t"}"""))
        server.enqueue(json("""{"transaction_id":99120,"duplicate":false,"device_seq":412,"note_value":5000,"credited":3000,"change_due":2000,"remaining":0}"""))
        val result = api.reportNote("6f1c2b0a9e3d4f5a8b7c6d5e4f3a2b1c", 412, 5000)
        assertEquals(2000, result.changeDue)
        server.takeRequest()
        val req = server.takeRequest()
        assertEquals("/kiosk/v1/cash-operations/6f1c2b0a9e3d4f5a8b7c6d5e4f3a2b1c/notes", req.path)
        assertEquals("""{"device_seq":412,"denomination":5000}""", req.body.readUtf8())
    }

    @Test
    fun imagesComeBackAsBytesWithTheToken() = runTest {
        val jpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x00, 0x7F, 0xFF.toByte(), 0xD9.toByte())
        server.enqueue(json("""{"token":"t"}"""))
        server.enqueue(MockResponse().setHeader("Content-Type", "image/jpeg").setBody(okio.Buffer().write(jpeg)))
        val bytes = api.image("/kiosk/v1/visits/18342/photo.jpg")
        assertTrue(bytes.contentEquals(jpeg))
        server.takeRequest()
        val req = server.takeRequest()
        assertEquals("/kiosk/v1/visits/18342/photo.jpg", req.path)
        assertEquals("Bearer t", req.getHeader("Authorization"))
    }

    @Test
    fun theTokenIsNeverSentOutsideKioskRoutes() = runTest {
        for (path in listOf("/p/tok/snapshot.jpg", "https://evil.example/kiosk/v1/x", "/kiosk/v1/../../users")) {
            try {
                api.image(path)
                fail("accepted $path")
            } catch (_: IllegalArgumentException) {
            }
        }
        assertEquals(0, server.requestCount)
    }
}
