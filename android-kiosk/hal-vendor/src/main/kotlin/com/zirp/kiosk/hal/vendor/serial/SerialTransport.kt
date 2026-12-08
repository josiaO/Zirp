package com.zirp.kiosk.hal.vendor.serial

import java.io.Closeable

/** A byte pipe to one device. Calls block; drivers run them on their own thread. */
interface SerialTransport : Closeable {
    fun write(bytes: ByteArray)

    /** Up to [buffer].size bytes; 0 when nothing arrived within [timeoutMillis]. */
    fun read(buffer: ByteArray, timeoutMillis: Int): Int

    /** Drop whatever is waiting, before sending a new command. */
    fun drain()

    /** Changes the line speed of an open port. False when this transport has no baud (USB printer class, network). */
    fun setBaud(baud: Int): Boolean = false
}

data class LineSettings(val baud: Int, val dataBits: Int = 8, val stopBits: Int = 1, val parity: Parity = Parity.NONE) {
    enum class Parity { NONE, ODD, EVEN }

    companion object {
        /** ITL validators: what the ITL library in the existing app configures. */
        val ESSP = LineSettings(baud = 9600, dataBits = 8, stopBits = 2)

        /** The speeds printers and scanners ship with, most common first. */
        val COMMON_BAUDS = listOf(9600, 115200, 19200, 38400, 57600, 4800)
    }
}
