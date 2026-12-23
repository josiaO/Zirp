package com.zirp.kiosk.api

import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.PrintWriter
import java.io.StringWriter

/** The app logs exceptions and shows their message: neither may carry the credential, whatever a server answers. */
class SecretsStaySecretTest {
    private val credential = "made-up-credential-0123456789"

    private fun everythingAbout(e: Throwable) = StringWriter().also { e.printStackTrace(PrintWriter(it)) }.toString()

    @Test
    fun aRefusedSignInNeverRepeatsTheCredential() {
        val answers = listOf(
            // FastAPI's own answer to a request it cannot read repeats what was sent.
            422 to """{"detail":[{"type":"string_too_long","loc":["body","credential"],"msg":"too long","input":"$credential"}]}""",
            400 to """{"detail":"bad request: $credential"}""",
            401 to """{"detail":{"code":"bad_credential","message":"no such credential $credential"}}""",
            502 to "<html>$credential</html>",
        )
        for ((status, body) in answers) {
            MockWebServer().use { server ->
                server.enqueue(MockResponse().setResponseCode(status).setBody(body))
                try {
                    runBlocking { HttpKioskApi(server.url("/").toString(), "kiosk-test", { credential }).device() }
                    fail("no error for $status")
                } catch (e: ApiException) {
                    assertFalse("$status: ${everythingAbout(e)}", everythingAbout(e).contains(credential))
                    assertTrue(e.status == status)
                }
            }
        }
    }

    @Test
    fun theReasonOfAnInvalidRequestIsStillReadable() {
        val e = HttpKioskApi.errorFor(422, """{"detail":[{"loc":["body","name"],"msg":"too short","input":"x"}]}""")
        assertTrue(e.message!!, e.message!!.contains("name: too short") && e.code == "invalid_request")
    }

    @Test
    fun whatHoldsASecretDoesNotPrintIt() {
        val shown = listOf(
            PairingStatus("approved", deviceId = "kiosk-test", credential = credential),
            PairingRequestBody("Exit kiosk", credential, "1.0"),
            AuthRequest("kiosk-test", credential),
            AuthResponse(credential),
        ).joinToString()
        assertFalse(shown, shown.contains(credential))
        assertTrue(shown, shown.contains("kiosk-test") && shown.contains("Exit kiosk"))
    }
}
