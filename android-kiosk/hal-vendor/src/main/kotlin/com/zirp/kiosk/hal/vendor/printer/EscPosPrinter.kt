package com.zirp.kiosk.hal.vendor.printer

import com.zirp.kiosk.hal.PrintResult
import com.zirp.kiosk.hal.PrinterStatus
import com.zirp.kiosk.hal.ReceiptDoc
import com.zirp.kiosk.hal.ReceiptKind
import com.zirp.kiosk.hal.ReceiptPrinter
import com.zirp.kiosk.hal.vendor.serial.LineSettings
import com.zirp.kiosk.hal.vendor.serial.SerialTransport
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream

/** How a site's printer wants its paper: set in kiosk setup, never by the server. */
data class PrinterOptions(
    /** Characters per line: 32 for 58 mm paper, 42 or 48 for 80 mm. Longer lines wrap. */
    val width: Int = 32,
    val cut: Cut = Cut.FULL,
    /** Blank lines after the last line, so the cut does not go through the text. */
    val feedLines: Int = 4,
    /** Extra lines the site wants on every receipt (centred): a welcome above, a thank-you or phone number below. */
    val header: List<String> = emptyList(),
    val footer: List<String> = emptyList(),
    /** Send DLE EOT 4 to read the paper sensor; some printers lock up on it. */
    val askStatus: Boolean = true,
) {
    enum class Cut { FULL, PARTIAL, NONE }
}

/**
 * A thermal receipt printer that speaks ESC/POS (most kiosk printers do),
 * over any [SerialTransport]: a board UART, a USB serial adapter, a USB printer
 * or the network. The server renders the receipt lines; the site's own header
 * and footer go around them.
 */
class EscPosPrinter(
    private val transport: SerialTransport,
    private val log: (String) -> Unit = {},
    private val options: PrinterOptions = PrinterOptions(),
) : ReceiptPrinter {

    override suspend fun print(doc: ReceiptDoc): PrintResult = withContext(Dispatchers.IO) {
        try {
            transport.write(render(doc, options))
            PrintResult.Printed
        } catch (e: Exception) {
            log("print failed: ${e.message}")
            PrintResult.Failed(e.message ?: "print failed")
        }
    }

    /**
     * DLE EOT 4 (paper sensors). Only a real status byte counts: noise from a wrong baud
     * or another device on the port reads UNKNOWN, never PAPER_OUT.
     */
    override suspend fun status(): PrinterStatus = withContext(Dispatchers.IO) {
        if (!options.askStatus) return@withContext PrinterStatus.UNKNOWN
        try {
            val bits = askStatus(transport, 4) ?: return@withContext PrinterStatus.UNKNOWN
            when {
                bits and 0x60 != 0 -> PrinterStatus.PAPER_OUT
                bits and 0x0C != 0 -> PrinterStatus.PAPER_LOW
                else -> PrinterStatus.READY
            }
        } catch (e: Exception) {
            PrinterStatus.OFFLINE
        }
    }

    override fun close() = transport.close()

    companion object {
        /**
         * An ESC/POS real-time status byte (DLE EOT 1 to 4): bits 1 and 4 always set, bits 0 and 7
         * always clear. Anything else is not the printer answering.
         */
        fun isStatusByte(b: Int): Boolean = (b and 0x93) == 0x12

        /** Sends DLE EOT [n] and returns the printer's status byte, or null when nothing that looks like one comes back. */
        fun askStatus(transport: SerialTransport, n: Int, waitMillis: Long = 400): Int? {
            transport.drain()
            transport.write(byteArrayOf(0x10, 0x04, n.toByte()))
            val buffer = ByteArray(64)
            var found: Int? = null
            val deadline = System.currentTimeMillis() + waitMillis
            while (System.currentTimeMillis() < deadline) {
                val got = transport.read(buffer, 50)
                for (i in 0 until got) (buffer[i].toInt() and 0xFF).takeIf(::isStatusByte)?.let { found = it }
                if (got == 0 && found != null) break
            }
            return found
        }

        /**
         * Finds the speed a serial printer listens at: asks for its status at [configured] first,
         * then at the other common speeds. Leaves the port at the speed that answered and returns
         * it, or puts it back to [configured] and returns null when nothing answered (a printer
         * without status replies, or the wrong port).
         */
        fun findBaud(transport: SerialTransport, configured: Int, log: (String) -> Unit = {}): Int? {
            if (askStatus(transport, 1) != null) return configured
            for (baud in LineSettings.COMMON_BAUDS - configured) {
                if (!runCatching { transport.setBaud(baud) }.getOrDefault(false)) return null      // no baud to change (USB printer class)
                Thread.sleep(30)
                if (askStatus(transport, 1) != null) {
                    log("printer answers at $baud baud (setup says $configured): using $baud")
                    return baud
                }
            }
            runCatching { transport.setBaud(configured) }
            log("printer did not answer a status request at any common baud")
            return null
        }

        private val CENTER = byteArrayOf(0x1B, 0x61, 1)
        private val LEFT = byteArrayOf(0x1B, 0x61, 0)
        private val BOLD_ON = byteArrayOf(0x1B, 0x45, 1)
        private val BOLD_OFF = byteArrayOf(0x1B, 0x45, 0)

        /** The bytes for one document; public so setup can show what a test print sends. */
        fun render(doc: ReceiptDoc, options: PrinterOptions): ByteArray {
            val out = ByteArrayOutputStream()
            out.write(byteArrayOf(0x1B, 0x40))                         // ESC @: reset
            if (options.header.isNotEmpty()) {
                out.write(CENTER)
                options.header.forEach { line -> wrap(line, options.width).forEach { out.write(ascii(it)); out.write(0x0A) } }
                out.write(0x0A)
                out.write(LEFT)
            }
            doc.lines.forEachIndexed { index, line ->
                val emphasise = index == 0 || (doc.kind == ReceiptKind.CREDIT_SLIP && index == 1)
                if (emphasise) out.write(BOLD_ON)
                wrap(line, options.width).forEach { out.write(ascii(it)); out.write(0x0A) }
                if (emphasise) out.write(BOLD_OFF)
            }
            if (options.footer.isNotEmpty()) {
                out.write(0x0A)
                out.write(CENTER)
                options.footer.forEach { line -> wrap(line, options.width).forEach { out.write(ascii(it)); out.write(0x0A) } }
                out.write(LEFT)
            }
            out.write(byteArrayOf(0x1B, 0x64, options.feedLines.coerceIn(0, 12).toByte()))   // ESC d n: feed
            when (options.cut) {
                PrinterOptions.Cut.FULL -> out.write(byteArrayOf(0x1D, 0x56, 0x42, 0))            // GS V B 0
                PrinterOptions.Cut.PARTIAL -> out.write(byteArrayOf(0x1D, 0x56, 0x42, 1))         // GS V B 1
                PrinterOptions.Cut.NONE -> Unit
            }
            return out.toByteArray()
        }

        /** Splits a line longer than [width], at a space when there is one. Blank lines stay. */
        fun wrap(line: String, width: Int): List<String> {
            val w = width.coerceAtLeast(16)
            if (line.length <= w) return listOf(line)
            val parts = mutableListOf<String>()
            var rest = line
            while (rest.length > w) {
                val cut = rest.lastIndexOf(' ', w).takeIf { it > w / 2 } ?: w
                parts += rest.substring(0, cut).trimEnd()
                rest = rest.substring(cut).trimStart()
            }
            if (rest.isNotEmpty()) parts += rest
            return parts
        }

        /** Printers differ in code pages; plain ASCII prints the same everywhere. Common typography is spelled out. */
        fun ascii(line: String): ByteArray {
            val text = buildString {
                for (c in java.text.Normalizer.normalize(line, java.text.Normalizer.Form.NFD)) {
                    when {
                        c.code in 0x20..0x7E -> append(c)
                        c.code in 0x0300..0x036F -> Unit                       // accents: é -> e
                        c == '–' || c == '—' || c == '−' -> append('-')
                        c == '·' || c == '•' -> append('.')
                        c == '‘' || c == '’' -> append('\'')
                        c == '“' || c == '”' -> append('"')
                        c == '…' -> append("...")
                        c == '\t' || c == ' ' -> append(' ')
                        else -> append('?')
                    }
                }
            }
            return text.toByteArray(Charsets.US_ASCII)
        }
    }
}
