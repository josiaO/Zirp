package com.zirp.kiosk.hal.vendor.essp

import com.zirp.kiosk.hal.vendor.serial.SerialTransport
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import javax.crypto.Cipher
import javax.crypto.spec.SecretKeySpec

/**
 * The validator's side of SSP/eSSP, for tests: answers the key exchange,
 * insists on encryption afterwards (like a unit in encrypted mode), checks
 * every packet's CRC and counter, and replies the way ITL slaves do.
 */
class FakeEsspValidator(
    private val fixedKey: Long = EsspCrypto.DEFAULT_FIXED_KEY,
    private val requireEncryption: Boolean = true,
) : SerialTransport {
    private val toHost = LinkedBlockingQueue<Byte>()
    private val decoder = EsspFrameDecoder()

    private var generator = 0L
    private var modulus = 0L
    private var key: SecretKeySpec? = null
    private var count = 0L
    private var lastSeq: Boolean? = null
    private var lastReply: ByteArray? = null

    /** Events the next POLL reports (after 0xF0), e.g. [0xEF, 3] then [0xEE, 3]. */
    val pendingPolls = LinkedBlockingQueue<ByteArray>()
    val commandsSeen = mutableListOf<Int>()
    var encryptedCommands = 0
        private set
    var inhibitMask = -1
        private set

    override fun write(bytes: ByteArray) {
        for (b in bytes) decoder.feed(b)?.let(::handle)
    }

    override fun read(buffer: ByteArray, timeoutMillis: Int): Int {
        val first = toHost.poll(timeoutMillis.toLong(), TimeUnit.MILLISECONDS) ?: return 0
        buffer[0] = first
        var n = 1
        while (n < buffer.size) buffer[n++] = toHost.poll() ?: return n - 1
        return n
    }

    override fun drain() = toHost.clear()
    override fun close() = Unit

    private fun handle(frame: EsspFrame) {
        if (frame.seq == lastSeq && lastReply != null && frame.data[0].toInt() != Essp.Cmd.SYNC) {   // a resend: repeat the last answer
            send(frame.seq, lastReply!!)
            return
        }
        var data = frame.data
        val encrypted = data[0].toInt() and 0xFF == EsspCrypto.STEX
        if (encrypted) {
            val k = key ?: return reply(frame.seq, byteArrayOf(0xFA.toByte()))
            val plain = Cipher.getInstance("AES/ECB/NoPadding").apply { init(Cipher.DECRYPT_MODE, k) }
                .doFinal(data.copyOfRange(1, data.size))
            data = EsspSession.open(plain, expectedCount = count) ?: return   // bad CRC or counter: stay silent
            count = (count + 1) and 0xFFFFFFFFL
            encryptedCommands++
        }
        val command = data[0].toInt() and 0xFF
        commandsSeen += command
        val clearAllowed = command in setOf(Essp.Cmd.SYNC, Essp.Cmd.SET_GENERATOR, Essp.Cmd.SET_MODULUS, Essp.Cmd.REQUEST_KEY_EXCHANGE)
        if (requireEncryption && !encrypted && !clearAllowed) return reply(frame.seq, byteArrayOf(0xFA.toByte()))
        val ok = 0xF0.toByte()
        val answer: ByteArray = when (command) {
            Essp.Cmd.SYNC -> {
                key = null
                byteArrayOf(ok)
            }
            Essp.Cmd.SET_GENERATOR -> { generator = EsspCrypto.fromLe64(data, 1); byteArrayOf(ok) }
            Essp.Cmd.SET_MODULUS -> { modulus = EsspCrypto.fromLe64(data, 1); byteArrayOf(ok) }
            Essp.Cmd.REQUEST_KEY_EXCHANGE -> {
                val hostInter = EsspCrypto.fromLe64(data, 1)
                val slaveRandom = 123_456_789L
                val slaveInter = EsspCrypto.modPow(generator, slaveRandom, modulus)
                key = SecretKeySpec(EsspCrypto.aesKey(fixedKey, EsspCrypto.modPow(hostInter, slaveRandom, modulus)), "AES")
                count = 0
                byteArrayOf(ok) + EsspCrypto.le64(slaveInter)
            }
            Essp.Cmd.SETUP_REQUEST -> byteArrayOf(ok, 0x00, 0x30, 0x31, 0x30, 0x30, 'T'.code.toByte(), 'Z'.code.toByte(), 'S'.code.toByte())
            Essp.Cmd.SET_INHIBITS -> { inhibitMask = (data[1].toInt() and 0xFF) or ((data[2].toInt() and 0xFF) shl 8); byteArrayOf(ok) }
            Essp.Cmd.POLL -> byteArrayOf(ok) + (pendingPolls.poll() ?: ByteArray(0))
            else -> byteArrayOf(ok)
        }
        if (encrypted) {
            // The slave's reply carries the counter after it counted the command.
            val sealed = EsspSession(fixedKey, 0).seal(answer, count)
            val c = Cipher.getInstance("AES/ECB/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key) }
            reply(frame.seq, byteArrayOf(EsspCrypto.STEX.toByte()) + c.doFinal(sealed))
        } else {
            reply(frame.seq, answer)
        }
    }

    private fun reply(seq: Boolean, data: ByteArray) {
        lastSeq = seq
        lastReply = data
        send(seq, data)
    }

    private fun send(seq: Boolean, data: ByteArray) {
        // Replies go out with the slave address and the host's sequence bit.
        Essp.encode(seq, 0, data).forEach(toHost::add)
    }
}
