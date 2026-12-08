package com.zirp.kiosk.hal.vendor.serial

import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException

/**
 * A board UART (`/dev/ttyS*`). Android does not let an app open these, so this
 * does what the existing kiosk app does: `su` + `chmod`. Needs a rooted board.
 * Prefer [UsbSerialTransport] for anything on USB.
 *
 * Line settings use `stty` through `su`; if the board has no stty the port
 * keeps its current settings (Phase 0 checks this).
 */
class RootSerialPort(private val path: String, private val settings: LineSettings, private val log: (String) -> Unit = {}) : SerialTransport {
    private val input: FileInputStream
    private val output: FileOutputStream

    init {
        require(PATH.matches(path)) { "not a serial device path: $path" }
        require(settings.baud in BAUDS) { "unsupported baud rate: ${settings.baud}" }
        val device = File(path)
        if (!device.canRead() || !device.canWrite()) {
            if (!Root.run("chmod 666 $path", log)) throw IOException("cannot open $path: no root, or su refused")
        }
        if (!stty(settings.baud)) log("stty failed: $path keeps its current line settings")
        input = FileInputStream(device)
        output = FileOutputStream(device)
    }

    override fun write(bytes: ByteArray) {
        output.write(bytes)
        output.flush()
    }

    override fun read(buffer: ByteArray, timeoutMillis: Int): Int {
        val deadline = System.nanoTime() + timeoutMillis * 1_000_000L
        while (true) {
            val available = input.available()
            if (available > 0) return input.read(buffer, 0, minOf(available, buffer.size)).coerceAtLeast(0)
            if (System.nanoTime() >= deadline) return 0
            Thread.sleep(2)
        }
    }

    override fun drain() {
        while (input.available() > 0) input.skip(input.available().toLong())
    }

    override fun setBaud(baud: Int): Boolean = baud in BAUDS && stty(baud)

    private fun stty(baud: Int): Boolean {
        val parity = when (settings.parity) {
            LineSettings.Parity.NONE -> "-parenb"
            LineSettings.Parity.ODD -> "parenb parodd"
            LineSettings.Parity.EVEN -> "parenb -parodd"
        }
        val stop = if (settings.stopBits == 2) "cstopb" else "-cstopb"
        return Root.run("stty -F $path $baud raw -echo cs${settings.dataBits} $stop $parity", log)
    }

    override fun close() {
        runCatching { input.close() }
        runCatching { output.close() }
    }

    companion object {
        private val PATH = Regex("^/dev/tty[A-Za-z0-9]{1,16}$")   // goes into a root shell: keep it strict
        val BAUDS = setOf(2400, 4800, 9600, 19200, 38400, 57600, 115200)
    }
}

internal object Root {
    /** Runs one command as root. Process.waitFor(timeout) is API 26+, so poll for exit (API 25 board). */
    fun run(command: String, log: (String) -> Unit): Boolean {
        val process = try {
            ProcessBuilder("su", "-c", command).redirectErrorStream(true).start()
        } catch (e: IOException) {
            log("su unavailable: ${e.message}")
            return false
        }
        val deadline = System.currentTimeMillis() + 5_000
        while (true) {
            try {
                val code = process.exitValue()
                val output = process.inputStream.bufferedReader().readText().trim()
                if (output.isNotEmpty()) log("su $command: $output")
                return code == 0
            } catch (e: IllegalThreadStateException) {
                if (System.currentTimeMillis() > deadline) {
                    process.destroy()
                    log("su timed out: $command")
                    return false
                }
                Thread.sleep(50)
            }
        }
    }
}
