package com.zirp.kiosk.hal.vendor.essp

import com.zirp.kiosk.hal.ValidatorEvent
import com.zirp.kiosk.hal.ValidatorStatus
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.spec.SecretKeySpec

class EsspCryptoTest {
    @Test
    fun aesKeyIsFixedThenVariableBothLittleEndian() {
        val key = EsspCrypto.aesKey(0x0123456701234567L, 0x1122334455667788L)
        assertEquals(
            "67 45 23 01 67 45 23 01 88 77 66 55 44 33 22 11",
            Essp.hex(key),
        )
    }

    @Test
    fun bothSidesDeriveTheSameKey() {
        repeat(20) {
            val host = EsspCrypto.newHostKeys(SecureRandom())
            assertTrue(host.generator > host.modulus)
            val slaveRandom = 987_654_321L
            val slaveInter = EsspCrypto.modPow(host.generator, slaveRandom, host.modulus)
            assertEquals(EsspCrypto.modPow(host.hostIntermediate, slaveRandom, host.modulus), host.sharedKey(slaveInter))
        }
    }

    @Test
    fun wrappedPacketHasTheItlLayout() {
        val session = EsspSession(EsspCrypto.DEFAULT_FIXED_KEY, 42L)
        val wire = session.wrap(byteArrayOf(Essp.Cmd.POLL.toByte()))
        assertEquals(0x7E, wire[0].toInt() and 0xFF)
        assertEquals(16, wire.size - 1)                       // 1 + 7 bytes rounded up to one block
        val plain = Cipher.getInstance("AES/ECB/NoPadding").apply {
            init(Cipher.DECRYPT_MODE, SecretKeySpec(EsspCrypto.aesKey(EsspCrypto.DEFAULT_FIXED_KEY, 42L), "AES"))
        }.doFinal(wire.copyOfRange(1, wire.size))
        assertEquals(1, plain[0].toInt())                      // eLENGTH
        assertArrayEquals(byteArrayOf(0, 0, 0, 0), plain.copyOfRange(1, 5))   // eCOUNT 0
        assertEquals(Essp.Cmd.POLL, plain[5].toInt())
        val crc = Essp.crc16(plain, 0, 14)
        assertEquals(crc and 0xFF, plain[14].toInt() and 0xFF)
        assertEquals(crc shr 8, plain[15].toInt() and 0xFF)
        assertEquals(1L, session.count)
    }

    @Test
    fun longCommandsSpanSeveralBlocks() {
        val session = EsspSession(EsspCrypto.DEFAULT_FIXED_KEY, 7L)
        val data = ByteArray(20) { it.toByte() }
        val wire = session.wrap(data)
        assertEquals(32, wire.size - 1)
    }

    @Test
    fun unwrapRejectsAWrongCounterOrKey() {
        val sender = EsspSession(EsspCrypto.DEFAULT_FIXED_KEY, 5L)
        val reply = sender.wrap(byteArrayOf(0xF0.toByte()))      // carries counter 0
        val receiver = EsspSession(EsspCrypto.DEFAULT_FIXED_KEY, 5L)
        assertArrayEquals(byteArrayOf(0xF0.toByte()), receiver.unwrap(reply))   // receiver count is 0
        receiver.wrap(byteArrayOf(0x07))                          // now expects 1
        assertNull(receiver.unwrap(reply))
        assertNull(EsspSession(EsspCrypto.DEFAULT_FIXED_KEY, 6L).unwrap(reply))
    }

    @Test
    fun parsesTheFixedKey() {
        assertEquals(EsspCrypto.DEFAULT_FIXED_KEY, EsspCrypto.parseFixedKey("0123456701234567"))
        assertEquals(EsspCrypto.DEFAULT_FIXED_KEY, EsspCrypto.parseFixedKey("0x0123456701234567"))
        assertNull(EsspCrypto.parseFixedKey(" "))
        try {
            EsspCrypto.parseFixedKey("12345")
            fail("short key accepted")
        } catch (_: IllegalArgumentException) {
        }
    }

    @Test
    fun driverNegotiatesAKeyAndReadsAnEncryptedCredit() = runBlocking {
        val unit = FakeEsspValidator()
        val driver = EsspCashValidator(unit, EsspCashValidator.TZS_DEFAULT_CHANNELS)
        try {
            withTimeout(10_000) { driver.open() }
            assertEquals(ValidatorStatus.READY, driver.status)
            assertEquals(
                listOf(Essp.Cmd.SYNC, Essp.Cmd.SET_GENERATOR, Essp.Cmd.SET_MODULUS, Essp.Cmd.REQUEST_KEY_EXCHANGE, Essp.Cmd.HOST_PROTOCOL_VERSION),
                unit.commandsSeen.take(5),
            )
            assertTrue("commands after the exchange must be encrypted", unit.encryptedCommands >= 3)

            withTimeout(5_000) { driver.enable(setOf(1000L, 2000L)) }
            assertEquals(0b0011, unit.inhibitMask)

            val escrow = async(start = CoroutineStart.UNDISPATCHED) { driver.events.first { it is ValidatorEvent.NoteInEscrow } }
            unit.pendingPolls.add(byteArrayOf(0xEF.toByte(), 3))   // a 5,000 note read into escrow
            assertEquals(ValidatorEvent.NoteInEscrow(5000), withTimeout(5_000) { escrow.await() })
            val stacked = async(start = CoroutineStart.UNDISPATCHED) { driver.events.first { it is ValidatorEvent.NoteStacked } }
            driver.stack()
            unit.pendingPolls.add(byteArrayOf(0xEE.toByte(), 3))   // credit: in the box
            assertEquals(ValidatorEvent.NoteStacked(5000), withTimeout(5_000) { stacked.await() })
        } finally {
            driver.close()
        }
    }

    @Test
    fun plainDriverAgainstAnEncryptedUnitExplainsTheFix() = runBlocking {
        val driver = EsspCashValidator(FakeEsspValidator(), EsspCashValidator.TZS_DEFAULT_CHANNELS, fixedKey = null)
        try {
            withTimeout(10_000) { driver.open() }
            fail("plain SSP must not pass an encrypted unit")
        } catch (e: java.io.IOException) {
            assertTrue(e.message!!, e.message!!.contains("0xFA"))
        } finally {
            driver.close()
        }
    }
}
