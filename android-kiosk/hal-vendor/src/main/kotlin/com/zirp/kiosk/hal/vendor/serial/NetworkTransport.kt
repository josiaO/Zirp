package com.zirp.kiosk.hal.vendor.serial

import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketTimeoutException

/**
 * A network receipt printer: raw TCP, usually port 9100 ("JetDirect"). Most
 * Ethernet and Wi-Fi thermal printers take ESC/POS this way. Connects on first
 * use and again after an error, so a printer that was switched off comes back.
 */
class NetworkTransport(private val host: String, private val port: Int = DEFAULT_PORT) : SerialTransport {
    private var socket: Socket? = null
    private var output: OutputStream? = null
    private var input: InputStream? = null

    @Synchronized
    private fun connected(): Socket {
        socket?.let { if (it.isConnected && !it.isClosed) return it }
        val fresh = Socket()
        try {
            fresh.connect(InetSocketAddress(host, port), CONNECT_TIMEOUT_MS)
            fresh.tcpNoDelay = true
        } catch (e: IOException) {
            runCatching { fresh.close() }
            throw IOException("cannot reach the printer at $host:$port (${e.message})", e)
        }
        socket = fresh
        output = fresh.getOutputStream()
        input = fresh.getInputStream()
        return fresh
    }

    @Synchronized
    override fun write(bytes: ByteArray) {
        try {
            connected()
            output!!.write(bytes)
            output!!.flush()
        } catch (e: IOException) {
            reset()
            throw e
        }
    }

    @Synchronized
    override fun read(buffer: ByteArray, timeoutMillis: Int): Int {
        return try {
            connected().soTimeout = timeoutMillis.coerceAtLeast(1)
            input!!.read(buffer).coerceAtLeast(0)
        } catch (e: SocketTimeoutException) {
            0
        } catch (e: IOException) {
            reset()
            0
        }
    }

    @Synchronized
    override fun drain() {
        val stream = input ?: return
        runCatching { while (stream.available() > 0) stream.read() }
    }

    @Synchronized
    override fun close() = reset()

    private fun reset() {
        runCatching { socket?.close() }
        socket = null
        output = null
        input = null
    }

    companion object {
        const val DEFAULT_PORT = 9100
        private const val CONNECT_TIMEOUT_MS = 3000

        /** "192.168.1.50" or "192.168.1.50:9100" or "printer.local:9101". */
        fun parse(address: String): NetworkTransport {
            val text = address.trim()
            require(text.isNotEmpty()) { "Type the printer's address, for example 192.168.1.50" }
            val colon = text.lastIndexOf(':')
            return if (colon > 0 && text.substring(colon + 1).all(Char::isDigit) && !text.substring(0, colon).contains(':')) {
                NetworkTransport(text.substring(0, colon), text.substring(colon + 1).toInt())
            } else {
                NetworkTransport(text)
            }
        }
    }
}
