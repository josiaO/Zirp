package com.zirp.kiosk.hal.vendor.essp

import java.math.BigInteger
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.spec.SecretKeySpec

/**
 * eSSP encryption as the ITL library in the kiosk's existing app does it:
 *
 * - Key exchange, sent in the clear right after SYNC: SET_GENERATOR (0x4A) and
 *   SET_MODULUS (0x4B) with two 31-bit primes (generator the larger), then
 *   REQUEST_KEY_EXCHANGE (0x4C) with generator^hostRandom mod modulus. The reply
 *   is OK + the validator's intermediate key; the shared key is
 *   slaveInter^hostRandom mod modulus. All values are 8 bytes, little-endian.
 * - AES-128 key: bytes 0..7 the fixed key, bytes 8..15 the shared key, both little-endian.
 * - Packet: data = 0x7E + AES-ECB(eLEN | eCOUNT(4, LE) | DATA | random padding | CRC16-L | CRC16-H),
 *   padded so the plain block is a multiple of 16. CRC as SSP, over eLEN..padding.
 * - The host counter starts at 0 at key exchange and rises by one per encrypted
 *   command; a reply must carry the counter as it stands after that rise.
 */
object EsspCrypto {
    const val STEX = 0x7E

    /** The ITL default fixed key; the vendor app passes 0x0123456701234567. */
    const val DEFAULT_FIXED_KEY = 0x0123456701234567L

    class HostKeys(val generator: Long, val modulus: Long, val hostRandom: Long) {
        val hostIntermediate: Long = modPow(generator, hostRandom, modulus)
        fun sharedKey(slaveIntermediate: Long): Long = modPow(slaveIntermediate, hostRandom, modulus)
    }

    fun newHostKeys(random: SecureRandom = SecureRandom()): HostKeys {
        var generator = BigInteger.probablePrime(31, random).toLong()
        var modulus = BigInteger.probablePrime(31, random).toLong()
        while (modulus == generator) modulus = BigInteger.probablePrime(31, random).toLong()
        if (generator < modulus) generator = modulus.also { modulus = generator }
        val hostRandom = (random.nextLong() and Long.MAX_VALUE) % Int.MAX_VALUE
        return HostKeys(generator, modulus, hostRandom)
    }

    fun modPow(x: Long, y: Long, n: Long): Long = BigInteger.valueOf(x).modPow(BigInteger.valueOf(y), BigInteger.valueOf(n)).toLong()

    fun le64(value: Long): ByteArray = ByteArray(8) { i -> (value ushr (8 * i)).toByte() }

    fun fromLe64(bytes: ByteArray, offset: Int): Long {
        var v = 0L
        for (i in 0 until 8) v = v or ((bytes[offset + i].toLong() and 0xFF) shl (8 * i))
        return v
    }

    fun aesKey(fixedKey: Long, variableKey: Long): ByteArray = le64(fixedKey) + le64(variableKey)

    /** Parses "0123456701234567" (hex, as the ITL tools print it) into the fixed key; blank = null. */
    fun parseFixedKey(text: String): Long? {
        val t = text.trim().removePrefix("0x").removePrefix("0X")
        if (t.isEmpty()) return null
        require(t.length == 16 && t.all { it.isDigit() || it.lowercaseChar() in 'a'..'f' }) { "fixed key must be 16 hex digits" }
        return java.lang.Long.parseUnsignedLong(t, 16)
    }
}

/** One encrypted link after a key exchange. Not thread-safe: the driver's serial thread only. */
class EsspSession(
    fixedKey: Long,
    variableKey: Long,
    private val random: SecureRandom = SecureRandom(),
) {
    private val key = SecretKeySpec(EsspCrypto.aesKey(fixedKey, variableKey), "AES")

    /** Host packet counter (unsigned 32-bit). */
    var count: Long = 0
        private set

    /** Wraps one command (command byte + parameters) into the encrypted data field. Advances the counter. */
    fun wrap(data: ByteArray): ByteArray {
        val plain = seal(data, count)
        count = (count + 1) and 0xFFFFFFFFL
        val cipher = Cipher.getInstance("AES/ECB/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key) }
        return byteArrayOf(EsspCrypto.STEX.toByte()) + cipher.doFinal(plain)
    }

    /**
     * Unwraps a reply data field that starts with 0x7E. Returns the plain reply
     * (starting with the status byte), or null if the CRC or the counter is wrong.
     */
    fun unwrap(data: ByteArray): ByteArray? {
        if (data.isEmpty() || data[0].toInt() and 0xFF != EsspCrypto.STEX) return null
        val body = data.copyOfRange(1, data.size)
        if (body.isEmpty() || body.size % 16 != 0) return null
        val cipher = Cipher.getInstance("AES/ECB/NoPadding").apply { init(Cipher.DECRYPT_MODE, key) }
        return open(cipher.doFinal(body), expectedCount = count)
    }

    internal fun seal(data: ByteArray, counter: Long): ByteArray {
        require(data.isNotEmpty() && data.size <= 255 - 7) { "eSSP command too long to encrypt" }
        val unpadded = data.size + 7
        val padding = (16 - unpadded % 16) % 16
        val plain = ByteArray(unpadded + padding)
        plain[0] = data.size.toByte()
        for (i in 0 until 4) plain[1 + i] = (counter ushr (8 * i)).toByte()
        data.copyInto(plain, 5)
        if (padding > 0) {
            val pad = ByteArray(padding).also(random::nextBytes)
            pad.copyInto(plain, 5 + data.size)
        }
        val crc = Essp.crc16(plain, 0, plain.size - 2)
        plain[plain.size - 2] = (crc and 0xFF).toByte()
        plain[plain.size - 1] = (crc shr 8).toByte()
        return plain
    }

    companion object {
        /** Checks CRC and counter of a decrypted block and returns its data, or null. */
        internal fun open(plain: ByteArray, expectedCount: Long?): ByteArray? {
            if (plain.size < 16) return null
            val crc = Essp.crc16(plain, 0, plain.size - 2)
            if (plain[plain.size - 2].toInt() and 0xFF != crc and 0xFF || plain[plain.size - 1].toInt() and 0xFF != crc shr 8) return null
            val length = plain[0].toInt() and 0xFF
            if (5 + length > plain.size - 2) return null
            var counter = 0L
            for (i in 0 until 4) counter = counter or ((plain[1 + i].toLong() and 0xFF) shl (8 * i))
            if (expectedCount != null && counter != expectedCount) return null
            return plain.copyOfRange(5, 5 + length)
        }
    }
}
