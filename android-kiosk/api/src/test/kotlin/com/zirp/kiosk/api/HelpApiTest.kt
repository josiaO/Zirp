package com.zirp.kiosk.api

import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class HelpApiTest {
    @Test
    fun sendsTheCallThenPollsAndCancelsIt() = runTest {
        val server = MockWebServer()
        server.start()
        try {
            fun json(body: String) = MockResponse().setHeader("Content-Type", "application/json").setBody(body)
            server.enqueue(json("""{"token":"t"}"""))
            server.enqueue(json("""{"id":"h1","status":"open","reply":"","answered_by":""}"""))
            server.enqueue(json("""{"id":"h1","status":"coming","reply":"On my way","answered_by":"Desk"}"""))
            server.enqueue(json("""{"id":"h1","status":"cancelled"}"""))
            val api = HttpKioskApi(server.url("/").toString(), "kiosk-1", { "secret" })

            val ticket = api.requestHelp(HelpRequest(reason = "note_stuck", plate = "T000TEST", visitId = 7, photoJpeg = "/9j/"))
            assertEquals("h1", ticket.id)
            assertEquals("On my way", api.helpStatus("h1").reply)
            assertEquals("cancelled", api.cancelHelp("h1").status)

            server.takeRequest()   // sign-in
            val sent = server.takeRequest()
            assertEquals("/kiosk/v1/help", sent.path)
            val body = sent.body.readUtf8()
            assertTrue(body, body.contains("\"visit_id\":7") && body.contains("\"photo_jpeg\":\"/9j/\"") && body.contains("note_stuck"))
            assertEquals("/kiosk/v1/help/h1", server.takeRequest().path)
            assertEquals("/kiosk/v1/help/h1/cancel", server.takeRequest().path)
        } finally {
            server.shutdown()
        }
    }
}
