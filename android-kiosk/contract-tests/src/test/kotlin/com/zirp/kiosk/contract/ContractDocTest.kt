package com.zirp.kiosk.contract

import com.zirp.kiosk.api.CompleteResult
import com.zirp.kiosk.api.DeviceInfo
import com.zirp.kiosk.api.HeartbeatResult
import com.zirp.kiosk.api.HelpTicket
import com.zirp.kiosk.api.KioskJson
import com.zirp.kiosk.api.NoteRequest
import com.zirp.kiosk.api.NoteResult
import com.zirp.kiosk.api.OpenOperationRequest
import com.zirp.kiosk.api.Operation
import com.zirp.kiosk.api.Visit
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.json.JsonElement
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Every JSON example in docs/architecture/payment-api-contracts.md, under the
 * route it documents, must decode into the app's models (and requests must
 * encode back to the same JSON). Change the doc and the server together.
 */
class ContractDocTest {
    private val examples: Map<String, List<String>> by lazy { readExamples() }

    private fun example(route: String, index: Int): String {
        val blocks = examples.entries.firstOrNull { it.key.contains(route) }?.value
            ?: error("no section for $route in the contract doc; sections: ${examples.keys}")
        return blocks.getOrNull(index) ?: error("$route has ${blocks.size} json examples, wanted #$index")
    }

    @Test
    fun device() {
        val d = KioskJson.decodeFromString<DeviceInfo>(example("GET /kiosk/v1/device", 0))
        assertEquals(listOf(1000L, 2000L, 5000L, 10000L), d.denominations)   // Tanzanian notes; 500 is a coin
        assertEquals("TZS", d.currency)
        assertTrue(d.lastNoteSeq > 0)
    }

    @Test
    fun lookup() {
        val v = KioskJson.decodeFromString<Visit>(example("/kiosk/v1/visits/lookup", 0))
        assertTrue(v.visitId > 0)
        assertEquals(v.amountDue - v.amountPaid, v.remaining)
        assertTrue(v.cashAllowed)
    }

    @Test
    fun openOperation() {
        val section = "POST /kiosk/v1/cash-operations`"
        assertSameJson(example(section, 0), KioskJson.encodeToString(OpenOperationRequest.serializer(),
            KioskJson.decodeFromString<OpenOperationRequest>(example(section, 0))))
        val op = KioskJson.decodeFromString<Operation>(example(section, 1))
        assertEquals("PENDING", op.status)
        assertEquals(listOf(1000L, 2000L, 5000L, 10000L), op.allowedDenominations)
    }

    @Test
    fun note() {
        val section = "/notes"
        val request = example(section, 0)
        assertSameJson(request, KioskJson.encodeToString(NoteRequest.serializer(), KioskJson.decodeFromString<NoteRequest>(request)))
        val result = KioskJson.decodeFromString<NoteResult>(example(section, 1))
        assertEquals(result.noteValue, result.credited + result.changeDue)
    }

    @Test
    fun complete() {
        val c = KioskJson.decodeFromString<CompleteResult>(example("/complete", 1))
        val receipt = requireNotNull(c.receipt) { "complete example has no receipt" }
        assertEquals("PAID", receipt.kind)
        assertEquals(c.totalInserted, c.credited + c.changeDue)
        assertTrue(receipt.lines.isNotEmpty())
    }

    @Test
    fun heartbeatResult() {
        // The doc shows this one inline with "..." for the time; this is its shape.
        val r = KioskJson.decodeFromString<HeartbeatResult>(
            """{"ok": true, "disabled": false, "server_time": "2026-12-01T09:00:00+00:00", "attended": true, "update": null}""",
        )
        assertTrue(r.ok)
    }

    @Test
    fun helpCall() {
        val t = KioskJson.decodeFromString<HelpTicket>(example("POST /kiosk/v1/help`", 1))
        assertEquals("open", t.status)
        assertTrue(t.id.isNotBlank())
    }

    private fun assertSameJson(expected: String, actual: String) =
        assertEquals(KioskJson.parseToJsonElement(expected), KioskJson.parseToJsonElement(actual) as JsonElement)

    private fun readExamples(): Map<String, List<String>> {
        val path = System.getProperty("contractDoc") ?: "../../docs/architecture/payment-api-contracts.md"
        val text = File(path).readText()
        val out = linkedMapOf<String, MutableList<String>>()
        var heading = ""
        var block: StringBuilder? = null
        for (line in text.lines()) {
            when {
                block != null && line.trim() == "```" -> {
                    out.getOrPut(heading) { mutableListOf() } += block.toString()
                    block = null
                }
                block != null -> block.append(line).append('\n')
                line.trim() == "```json" -> block = StringBuilder()
                line.startsWith("### ") -> heading = line.removePrefix("### ").trim()
            }
        }
        return out
    }
}
