package com.zirp.kiosk.hal.vendor.essp

/**
 * ITL Smiley Secure Protocol framing and codes, as used by the ITL library in
 * the kiosk's existing app (constants checked against it): 9600 baud 8N2,
 * frame = STX 0x7F | SEQ/ADDR | LEN | DATA | CRC-L | CRC-H, CRC-16 poly 0x8005
 * seed 0xFFFF over SEQ..DATA, every 0x7F after the STX sent twice.
 *
 * Encryption (eSSP) is in EsspCrypto. A 0xFA reply (key not set) means the
 * validator wants encryption and the driver was set to plain SSP.
 */
object Essp {
    const val STX = 0x7F

    object Cmd {
        const val RESET = 0x01
        const val SET_INHIBITS = 0x02
        const val SETUP_REQUEST = 0x05
        const val HOST_PROTOCOL_VERSION = 0x06
        const val POLL = 0x07
        const val REJECT = 0x08
        const val DISABLE = 0x09
        const val ENABLE = 0x0A
        // 0x0B is "start programming" (firmware download). Never send it.
        const val GET_SERIAL_NUMBER = 0x0C
        const val SYNC = 0x11
        const val HOLD = 0x18
        const val GET_FIRMWARE_VERSION = 0x20
        const val GET_DATASET_VERSION = 0x21
        const val SET_GENERATOR = 0x4A
        const val SET_MODULUS = 0x4B
        const val REQUEST_KEY_EXCHANGE = 0x4C
    }

    object Reply {
        const val OK = 0xF0
        const val UNKNOWN_COMMAND = 0xF2
        const val WRONG_PARAMETERS = 0xF3
        const val PARAMETER_OUT_OF_RANGE = 0xF4
        const val CANNOT_PROCESS = 0xF5
        const val SOFTWARE_ERROR = 0xF6
        const val FAIL = 0xF8
        const val KEY_NOT_SET = 0xFA
    }

    object Event {
        const val RESET = 0xF1
        const val READ = 0xEF                   // + channel (0 = still reading)
        const val CREDIT = 0xEE                 // + channel: past the point of return, money
        const val REJECTING = 0xED
        const val REJECTED = 0xEC
        const val STACKING = 0xCC
        const val STACKED = 0xEB
        const val SAFE_JAM = 0xEA
        const val UNSAFE_JAM = 0xE9
        const val DISABLED = 0xE8
        const val STACKER_FULL = 0xE7
        const val FRAUD = 0xE6                  // + channel
        const val BARCODE_VALIDATED = 0xE5
        const val CASHBOX_REPLACED = 0xE4
        const val CASHBOX_REMOVED = 0xE3
        const val CLEARED_INTO_CASHBOX = 0xE2   // + channel: a note in transit at reset went into the box
        const val CLEARED_FROM_FRONT = 0xE1     // + channel: ...or back to the customer
        const val NOTE_PATH_OPEN = 0xE0
        const val INITIALISING = 0xB6
        const val CHANNEL_DISABLE = 0xB5
    }

    private val CHANNEL_EVENTS = setOf(Event.READ, Event.CREDIT, Event.FRAUD, Event.CLEARED_INTO_CASHBOX, Event.CLEARED_FROM_FRONT)
    private val PLAIN_EVENTS = setOf(
        Event.RESET, Event.REJECTING, Event.REJECTED, Event.STACKING, Event.STACKED, Event.SAFE_JAM, Event.UNSAFE_JAM,
        Event.DISABLED, Event.STACKER_FULL, Event.BARCODE_VALIDATED, Event.CASHBOX_REPLACED, Event.CASHBOX_REMOVED,
        Event.NOTE_PATH_OPEN, Event.INITIALISING, Event.CHANNEL_DISABLE,
    )

    fun crc16(bytes: ByteArray, from: Int = 0, length: Int = bytes.size - from): Int {
        var crc = 0xFFFF
        for (i in from until from + length) {
            crc = crc xor ((bytes[i].toInt() and 0xFF) shl 8)
            repeat(8) {
                crc = if (crc and 0x8000 != 0) ((crc shl 1) xor 0x8005) and 0xFFFF else (crc shl 1) and 0xFFFF
            }
        }
        return crc
    }

    /** One command frame, stuffed, ready for the wire. [data] starts with the command byte. */
    fun encode(seq: Boolean, address: Int, data: ByteArray): ByteArray {
        require(data.size in 1..255) { "eSSP data must be 1..255 bytes" }
        val body = ByteArray(data.size + 2)
        body[0] = ((if (seq) 0x80 else 0) or (address and 0x7F)).toByte()
        body[1] = data.size.toByte()
        data.copyInto(body, 2)
        val crc = crc16(body)
        val raw = body + byteArrayOf((crc and 0xFF).toByte(), (crc shr 8).toByte())
        val out = ArrayList<Byte>(raw.size + 4)
        out += STX.toByte()
        for (b in raw) {
            out += b
            if (b.toInt() and 0xFF == STX) out += b
        }
        return out.toByteArray()
    }

    /** Events in a POLL reply (which starts with 0xF0). Stops at a code whose length is unknown. */
    fun parsePoll(reply: ByteArray): List<PollEvent> {
        val events = mutableListOf<PollEvent>()
        var i = 1
        while (i < reply.size) {
            val code = reply[i++].toInt() and 0xFF
            when (code) {
                in CHANNEL_EVENTS -> {
                    if (i >= reply.size) {
                        events += PollEvent.Unknown(code)
                        break
                    }
                    val channel = reply[i++].toInt() and 0xFF
                    events += when (code) {
                        Event.READ -> PollEvent.Read(channel)
                        Event.CREDIT -> PollEvent.Credit(channel)
                        Event.FRAUD -> PollEvent.Fraud(channel)
                        Event.CLEARED_INTO_CASHBOX -> PollEvent.ClearedIntoCashbox(channel)
                        else -> PollEvent.ClearedFromFront(channel)
                    }
                }
                in PLAIN_EVENTS -> events += PollEvent.Plain(code)
                else -> {
                    // Payout events carry value + currency blocks. Guessing their length could
                    // hide a credit, so stop here and let the driver report a fault.
                    events += PollEvent.Unknown(code)
                    break
                }
            }
        }
        return events
    }

    fun hex(bytes: ByteArray): String = bytes.joinToString(" ") { String.format("%02X", it.toInt() and 0xFF) }
}

sealed interface PollEvent {
    data class Read(val channel: Int) : PollEvent
    data class Credit(val channel: Int) : PollEvent
    data class Fraud(val channel: Int) : PollEvent
    data class ClearedIntoCashbox(val channel: Int) : PollEvent
    data class ClearedFromFront(val channel: Int) : PollEvent
    data class Plain(val code: Int) : PollEvent
    data class Unknown(val code: Int) : PollEvent
}

class EsspFrame(val seq: Boolean, val address: Int, val data: ByteArray)

/**
 * Rebuilds frames from the byte stream, byte by byte, the way the ITL library
 * does: 0x7F 0x7F is a literal 0x7F, 0x7F followed by anything else starts a
 * new frame. Frames with a bad CRC are dropped.
 */
class EsspFrameDecoder {
    private val buffer = ByteArray(260)
    private var index = 0
    private var length = 0
    private var stuffed = false

    fun reset() {
        index = 0
        length = 0
        stuffed = false
    }

    fun feed(byte: Byte): EsspFrame? {
        val b = byte.toInt() and 0xFF
        if (index == 0) {
            if (b == Essp.STX) {
                buffer[0] = byte
                index = 1
            }
            return null
        }
        if (stuffed) {
            stuffed = false
            if (b != Essp.STX) {             // a lone STX: a new frame began
                buffer[0] = Essp.STX.toByte()
                index = 1
                length = 0
                append(byte)
            } else {
                append(byte)
            }
        } else if (b == Essp.STX) {
            stuffed = true
            return null
        } else {
            append(byte)
        }
        if (index > 3 && index == length) {   // a 255-byte frame fills the buffer exactly: check before overflow
            val frame = check()
            reset()
            return frame
        }
        if (index >= buffer.size) reset()
        return null
    }

    private fun append(byte: Byte) {
        buffer[index++] = byte
        if (index == 3) length = (buffer[2].toInt() and 0xFF) + 5
    }

    private fun check(): EsspFrame? {
        val crc = Essp.crc16(buffer, 1, length - 3)
        val low = buffer[length - 2].toInt() and 0xFF
        val high = buffer[length - 1].toInt() and 0xFF
        if (low != (crc and 0xFF) || high != (crc shr 8)) return null
        val seqAddress = buffer[1].toInt() and 0xFF
        return EsspFrame(seqAddress and 0x80 != 0, seqAddress and 0x7F, buffer.copyOfRange(3, length - 2))
    }
}
