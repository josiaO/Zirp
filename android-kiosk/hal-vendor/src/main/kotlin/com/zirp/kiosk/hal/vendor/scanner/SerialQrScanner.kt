package com.zirp.kiosk.hal.vendor.scanner

import com.zirp.kiosk.hal.QrScanner
import com.zirp.kiosk.hal.vendor.serial.SerialTransport
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import java.io.Closeable

/**
 * A scanner in serial mode (USB CDC/FTDI/CH34x, or a board UART): it sends each
 * code followed by CR and/or LF, or nothing (then a quiet moment ends the code).
 * Reads on its own daemon thread, opening the port with [open] when it can and again
 * after a failure: a missing scanner never stops the kiosk taking cash.
 *
 * Given the [baud] setup names, it also finds the right speed by itself: a scan that
 * arrives as noise is dropped and the next common speed is tried (see [BaudHunt]).
 */
class SerialQrScanner(
    private val open: () -> SerialTransport,
    private val log: (String) -> Unit = {},
    /** Every chunk as it arrives, for the hardware check. */
    private val raw: ((ByteArray, Int) -> Unit)? = null,
    /** The speed setup names; 0 when the transport has none to change. */
    baud: Int = 0,
) : QrScanner, Closeable {
    constructor(transport: SerialTransport, log: (String) -> Unit = {}) : this({ transport }, log)

    private val _scans = MutableSharedFlow<String>(extraBufferCapacity = 8)
    override val scans: Flow<String> = _scans.asSharedFlow()

    private val splitter = LineSplitter { _scans.tryEmit(it) }

    @Volatile var state: String = "starting"
        private set

    private val configured = baud
    private val hunt = BaudHunt(baud)

    @Volatile private var running = true
    @Volatile private var transport: SerialTransport? = null
    private val thread = Thread({ readLoop() }, "qr-scanner").apply {
        isDaemon = true
        start()
    }

    private fun setState(text: String) {
        if (text != state) log("serial scanner: $text")
        state = text
    }

    /** The speed listened at now: after a clean scan, the scanner's real speed. */
    val baud: Int get() = hunt.baud

    private fun listening() = if (configured > 0) "reading at ${hunt.baud} baud${if (hunt.settled) "" else ": scan a code"}" else "reading"

    private fun readLoop() {
        val buffer = ByteArray(256)
        var lastData = 0L
        while (running) {
            val t = transport ?: try {
                open().also {
                    transport = it
                    if (configured > 0 && hunt.baud != configured) runCatching { it.setBaud(hunt.baud) }
                    setState(listening())
                }
            } catch (e: Exception) {
                setState("not open: ${e.message ?: e.javaClass.simpleName}")
                pause(2000)
                continue
            }
            val n = try {
                t.read(buffer, 100)
            } catch (e: Exception) {
                if (running) setState("read failed: ${e.message}; opening again")
                runCatching { t.close() }
                transport = null
                pause(1000)
                continue
            }
            val now = System.currentTimeMillis()
            if (n > 0) {
                lastData = now
                raw?.invoke(buffer, n)
                hunt.add(buffer, n)
            } else if (lastData != 0L && now - lastData >= UsbQrScanner.IDLE_MS) {
                lastData = 0L
                val before = hunt.baud
                val bytes = hunt.end()
                if (bytes != null) {
                    bytes.forEach(splitter::feed)
                    splitter.end()
                    setState(listening())
                } else if (hunt.baud != before && runCatching { t.setBaud(hunt.baud) }.getOrDefault(false)) {
                    setState("the scan came as noise at $before baud; now listening at ${hunt.baud}: scan again")
                } else {
                    setState("the scan came as noise: check the scanner's serial speed and cable")
                }
            }
        }
        runCatching { transport?.close() }
    }

    private fun pause(ms: Long) {
        try { Thread.sleep(ms) } catch (_: InterruptedException) { }
    }

    override fun close() {
        running = false
        thread.interrupt()
    }
}

/** Splits a byte stream into trimmed lines at CR or LF; [end] closes a line when the scanner goes quiet. */
class LineSplitter(private val maxLength: Int = 512, private val emit: (String) -> Unit) {
    private val line = StringBuilder()

    fun feed(byte: Byte) {
        val c = byte.toInt() and 0xFF
        if (c == '\r'.code || c == '\n'.code) {
            val text = line.toString().trim()
            line.setLength(0)
            if (text.isNotEmpty()) emit(text)
        } else if (c >= 0x20 && line.length < maxLength) {
            line.append(c.toChar())
        }
    }

    /** The scanner went quiet: what came so far is one code (scanners set to send no suffix). */
    fun end() = feed(0x0A)
}
