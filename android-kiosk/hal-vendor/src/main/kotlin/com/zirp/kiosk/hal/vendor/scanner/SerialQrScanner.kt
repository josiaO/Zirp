package com.zirp.kiosk.hal.vendor.scanner

import com.zirp.kiosk.hal.QrScanner
import com.zirp.kiosk.hal.vendor.serial.SerialTransport
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import java.io.Closeable

/**
 * A scanner in serial mode (USB CDC/FTDI/CH34x, or a board UART): it sends each
 * code followed by CR and/or LF. Reads on its own daemon thread.
 */
class SerialQrScanner(
    private val transport: SerialTransport,
    private val log: (String) -> Unit = {},
) : QrScanner, Closeable {
    private val _scans = MutableSharedFlow<String>(extraBufferCapacity = 8)
    override val scans: Flow<String> = _scans.asSharedFlow()

    private val splitter = LineSplitter { _scans.tryEmit(it) }

    @Volatile private var running = true
    private val thread = Thread({ readLoop() }, "qr-scanner").apply {
        isDaemon = true
        start()
    }

    private fun readLoop() {
        val buffer = ByteArray(256)
        while (running) {
            val n = try {
                transport.read(buffer, 200)
            } catch (e: Exception) {
                if (running) log("scanner read failed: ${e.message}")
                Thread.sleep(1000)
                continue
            }
            for (i in 0 until n) splitter.feed(buffer[i])
        }
    }

    override fun close() {
        running = false
        runCatching { transport.close() }
        thread.interrupt()
    }
}

/** Splits a byte stream into trimmed lines; an idle gap does not end a line, CR or LF does. */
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
}
