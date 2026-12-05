package com.zirp.kiosk.hal.vendor.essp

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import kotlin.random.Random

class EsspTest {
    private fun bytes(hex: String) = hex.split(' ').map { it.toInt(16).toByte() }.toByteArray()

    private fun decodeAll(wire: ByteArray): List<EsspFrame> {
        val decoder = EsspFrameDecoder()
        return wire.toList().mapNotNull { decoder.feed(it) }
    }

    @Test
    fun syncMatchesThePublishedExampleFrame() {
        assertEquals("7F 80 01 11 65 82", Essp.hex(Essp.encode(true, 0, byteArrayOf(Essp.Cmd.SYNC.toByte()))))
    }

    @Test
    fun pollFramesForBothSequenceBits() {
        assertEquals("7F 80 01 07 12 02", Essp.hex(Essp.encode(true, 0, byteArrayOf(Essp.Cmd.POLL.toByte()))))
        assertEquals("7F 00 01 07 11 88", Essp.hex(Essp.encode(false, 0, byteArrayOf(Essp.Cmd.POLL.toByte()))))
    }

    @Test
    fun decodesAnOkReply() {
        val frame = decodeAll(bytes("7F 80 01 F0 23 80")).single()
        assertEquals(true, frame.seq)
        assertEquals(0, frame.address)
        assertArrayEquals(bytes("F0"), frame.data)
    }

    @Test
    fun stuffedBytesAreLiteral() {
        // DATA = F0 7F 7F: each 0x7F is doubled on the wire.
        val frame = decodeAll(bytes("7F 00 03 F0 7F 7F 7F 7F C7 97")).single()
        assertArrayEquals(bytes("F0 7F 7F"), frame.data)
        assertEquals("7F 00 03 F0 7F 7F 7F 7F C7 97", Essp.hex(Essp.encode(false, 0, bytes("F0 7F 7F"))))
    }

    @Test
    fun encodeAndDecodeRoundTripAnyPayload() {
        val random = Random(7)
        repeat(500) {
            val data = ByteArray(random.nextInt(1, 40)) { random.nextInt(256).toByte() }
            val seq = random.nextBoolean()
            val frame = decodeAll(Essp.encode(seq, 0, data)).single()
            assertEquals(seq, frame.seq)
            assertArrayEquals(data, frame.data)
        }
    }

    @Test
    fun aBadCrcIsDroppedAndTheNextFrameStillDecodes() {
        val wire = bytes("7F 80 01 F0 23 81") + bytes("00 11 22") + bytes("7F 80 01 F0 23 80")
        assertEquals(1, decodeAll(wire).size)
    }

    @Test
    fun keyNotSetReplyIsRecognisable() {
        assertEquals(Essp.Reply.KEY_NOT_SET, decodeAll(bytes("7F 80 01 FA 1F 80")).single().data[0].toInt() and 0xFF)
    }

    @Test
    fun pollEventsInOrder() {
        val reply = decodeAll(bytes("7F 00 06 F0 EF 03 EE 03 EB C6 92")).single().data
        assertEquals(
            listOf(PollEvent.Read(3), PollEvent.Credit(3), PollEvent.Plain(Essp.Event.STACKED)),
            Essp.parsePoll(reply),
        )
    }

    @Test
    fun anUnknownEventStopsParsingInsteadOfGuessing() {
        val events = Essp.parsePoll(bytes("F0 DA 01 E8 03 00 00 EE 02"))
        assertEquals(listOf(PollEvent.Unknown(0xDA)), events)
    }

    @Test
    fun aTruncatedChannelEventIsUnknown() {
        assertEquals(listOf(PollEvent.Unknown(Essp.Event.CREDIT)), Essp.parsePoll(bytes("F0 EE")))
    }

    @Test
    fun channelMapParses() {
        assertEquals(mapOf(1 to 1000L, 2 to 2000L, 4 to 10000L), EsspCashValidator.parseChannels("1=1000, 2=2000; 4 = 10000, junk"))
        assertNull(EsspCashValidator.parseChannels("").get(1))
    }
}
