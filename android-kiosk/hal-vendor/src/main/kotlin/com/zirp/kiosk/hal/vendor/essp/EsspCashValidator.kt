package com.zirp.kiosk.hal.vendor.essp

import com.zirp.kiosk.hal.CashValidator
import com.zirp.kiosk.hal.StartupReport
import com.zirp.kiosk.hal.ValidatorCapabilities
import com.zirp.kiosk.hal.ValidatorCounters
import com.zirp.kiosk.hal.ValidatorEvent
import com.zirp.kiosk.hal.ValidatorStatus
import com.zirp.kiosk.hal.vendor.serial.SerialTransport
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.cancel
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.IOException
import java.util.concurrent.Executors

/**
 * ITL note validator over SSP, encrypted (eSSP) unless [fixedKey] is null.
 *
 * Escrow: on "read" with a channel the driver switches from POLL to HOLD, so the
 * note stays in escrow until the kiosk has journaled it. [stack] resumes POLL
 * (the next POLL accepts the note); [returnNote] sends REJECT. "Credit" is the
 * money event: ITL defines it as the point the note can no longer come back.
 *
 * [channelValues] maps validator channels to TZS. Confirm it on the bench from
 * the SETUP_REQUEST reply (logged at open) before taking real money.
 */
class EsspCashValidator(
    private val transport: SerialTransport,
    private val channelValues: Map<Int, Long>,
    private val address: Int = 0,
    private val protocolVersion: Int = 6,
    /** eSSP fixed key; null = plain SSP. The vendor app always encrypts, with the ITL default key. */
    private val fixedKey: Long? = EsspCrypto.DEFAULT_FIXED_KEY,
    private val log: (String) -> Unit = {},
) : CashValidator {

    override val capabilities = ValidatorCapabilities(
        hasEscrow = true, canInhibitDenominations = true, reportsStacked = true, hasCounters = false,
    )

    private val _events = MutableSharedFlow<ValidatorEvent>(extraBufferCapacity = 64)
    override val events: Flow<ValidatorEvent> = _events.asSharedFlow()

    @Volatile
    override var status: ValidatorStatus = ValidatorStatus.UNKNOWN
        private set

    private val executor = Executors.newSingleThreadExecutor { r -> Thread(r, "essp-validator").apply { isDaemon = true } }
    private val dispatcher = executor.asCoroutineDispatcher()
    private val scope = CoroutineScope(SupervisorJob() + dispatcher)
    private val decoder = EsspFrameDecoder()
    private var seq = true
    private var session: EsspSession? = null
    @Volatile private var holding = false
    private var pollJob: Job? = null

    override suspend fun open(): StartupReport = withContext(dispatcher) {
        pollJob?.cancel()
        session = null
        exchange(Essp.Cmd.SYNC, sync = true).requireOk("sync")
        fixedKey?.let { keyExchange(it) }
        exchange(Essp.Cmd.HOST_PROTOCOL_VERSION, byteArrayOf(protocolVersion.toByte())).requireOk("host protocol version $protocolVersion")
        val setup = exchange(Essp.Cmd.SETUP_REQUEST).requireOk("setup request")
        log("SETUP_REQUEST reply (unit type, firmware, country, channels): ${Essp.hex(setup)}")
        exchange(Essp.Cmd.DISABLE).requireOk("disable")

        // A validator that lost power mid-note says where the note went in its first polls.
        val intoBox = mutableListOf<Long>()
        val toFront = mutableListOf<Long>()
        repeat(STARTUP_POLLS) {
            for (event in Essp.parsePoll(exchange(Essp.Cmd.POLL).requireOk("poll"))) {
                when (event) {
                    is PollEvent.ClearedIntoCashbox -> channelValues[event.channel]?.let(intoBox::add)
                    is PollEvent.ClearedFromFront -> channelValues[event.channel]?.let(toFront::add)
                    else -> log("startup poll: $event")
                }
            }
            delay(POLL_INTERVAL_MS)
        }
        status = ValidatorStatus.READY
        pollJob = scope.launch { pollLoop() }
        StartupReport(intoBox, toFront, "setup ${Essp.hex(setup)}")
    }

    override suspend fun enable(allowed: Set<Long>) {
        withContext(dispatcher) {
            var mask = 0
            channelValues.forEach { (channel, value) -> if (value in allowed && channel in 1..16) mask = mask or (1 shl (channel - 1)) }
            exchange(Essp.Cmd.SET_INHIBITS, byteArrayOf((mask and 0xFF).toByte(), ((mask shr 8) and 0xFF).toByte())).requireOk("set inhibits")
            exchange(Essp.Cmd.ENABLE).requireOk("enable")
            status = ValidatorStatus.ACCEPTING
        }
    }

    override suspend fun disable() {
        withContext(dispatcher) {
            exchange(Essp.Cmd.DISABLE).requireOk("disable")
            if (status == ValidatorStatus.ACCEPTING) status = ValidatorStatus.READY
        }
    }

    /** The next POLL accepts the held note. */
    override suspend fun stack() {
        holding = false
    }

    override suspend fun returnNote() {
        withContext(dispatcher) {
            holding = false
            exchange(Essp.Cmd.REJECT).requireOk("reject")
        }
    }

    override suspend fun counters(): ValidatorCounters? = null

    override fun close() {
        pollJob?.cancel()
        scope.cancel()
        executor.shutdown()
        runCatching { transport.close() }
    }

    private suspend fun pollLoop() {
        var failures = 0
        while (currentCoroutineContext().isActive) {
            delay(if (holding) HOLD_INTERVAL_MS else POLL_INTERVAL_MS)
            val command = if (holding) Essp.Cmd.HOLD else Essp.Cmd.POLL
            val reply = try {
                exchange(command).also { failures = 0 }
            } catch (e: IOException) {
                log("poll failed: ${e.message}")
                if (++failures >= MAX_FAILURES) {
                    status = ValidatorStatus.DISCONNECTED
                    _events.emit(ValidatorEvent.Disconnected)
                    return
                }
                continue
            }
            if (reply.isEmpty() || reply[0].toInt() and 0xFF != Essp.Reply.OK) {
                log("0x%02X answered ${Essp.hex(reply)}".format(command))
                continue
            }
            if (command == Essp.Cmd.POLL) Essp.parsePoll(reply).forEach { handle(it) }
        }
    }

    private suspend fun handle(event: PollEvent) {
        when (event) {
            is PollEvent.Read -> {
                if (event.channel == 0) {
                    _events.emit(ValidatorEvent.NoteDetected)
                    return
                }
                val value = channelValues[event.channel]
                if (value == null) {
                    exchange(Essp.Cmd.REJECT)
                    _events.emit(ValidatorEvent.NoteRejected("unknown channel ${event.channel}"))
                } else {
                    holding = true   // keep it in escrow until the kiosk decides
                    _events.emit(ValidatorEvent.NoteInEscrow(value))
                }
            }
            is PollEvent.Credit -> {
                holding = false
                val value = channelValues[event.channel]
                _events.emit(if (value != null) ValidatorEvent.NoteStacked(value) else ValidatorEvent.Fault("credit_unknown_channel_${event.channel}"))
            }
            is PollEvent.Fraud -> {
                holding = false
                status = ValidatorStatus.FAULT
                _events.emit(ValidatorEvent.Fault("fraud_attempt"))
            }
            is PollEvent.ClearedIntoCashbox -> _events.emit(ValidatorEvent.NoteClearedIntoCashbox(channelValues[event.channel]))
            is PollEvent.ClearedFromFront -> _events.emit(ValidatorEvent.NoteClearedFromFront(channelValues[event.channel]))
            is PollEvent.Plain -> when (event.code) {
                Essp.Event.REJECTED -> {
                    holding = false
                    _events.emit(ValidatorEvent.NoteRejected("rejected by the validator"))
                }
                Essp.Event.SAFE_JAM, Essp.Event.UNSAFE_JAM -> fault(ValidatorEvent.Jam)
                Essp.Event.STACKER_FULL -> fault(ValidatorEvent.CashboxFull)
                Essp.Event.CASHBOX_REMOVED -> fault(ValidatorEvent.CashboxRemoved)
                Essp.Event.NOTE_PATH_OPEN -> fault(ValidatorEvent.Fault("note_path_open"))
                Essp.Event.RESET -> fault(ValidatorEvent.Fault("validator_reset"))
                else -> Unit   // rejecting, stacking, stacked, disabled, initialising, cash box replaced: status only
            }
            is PollEvent.Unknown -> fault(ValidatorEvent.Fault("unknown_event_%02X".format(event.code)))
        }
    }

    private suspend fun fault(event: ValidatorEvent) {
        holding = false
        status = ValidatorStatus.FAULT
        _events.emit(event)
    }

    /** Diffie-Hellman key exchange, in the clear; every later command is encrypted. */
    private fun keyExchange(fixed: Long) {
        val keys = EsspCrypto.newHostKeys()
        exchange(Essp.Cmd.SET_GENERATOR, EsspCrypto.le64(keys.generator)).requireOk("set generator")
        exchange(Essp.Cmd.SET_MODULUS, EsspCrypto.le64(keys.modulus)).requireOk("set modulus")
        val reply = exchange(Essp.Cmd.REQUEST_KEY_EXCHANGE, EsspCrypto.le64(keys.hostIntermediate)).requireOk("key exchange")
        if (reply.size < 9) throw IOException("key exchange: short reply ${Essp.hex(reply)}")
        session = EsspSession(fixed, keys.sharedKey(EsspCrypto.fromLe64(reply, 1)))
        log("eSSP key exchange done; commands are encrypted from here")
    }

    /** One command, one reply. Same sequence bit on a resend; it flips after a good reply. Serial thread only. */
    private fun exchange(command: Int, params: ByteArray = ByteArray(0), sync: Boolean = false): ByteArray {
        if (sync) seq = true
        val plain = byteArrayOf(command.toByte()) + params
        val link = session
        // Encrypted once: a resend repeats the same bytes, as the ITL library does.
        val frame = Essp.encode(seq, address, link?.wrap(plain) ?: plain)
        var problem = "no reply"
        repeat(RETRIES) {
            transport.drain()
            transport.write(frame)
            log("TX ${Essp.hex(frame)}")
            val reply = readFrame()
            if (reply != null && reply.address == address && reply.seq == seq) {
                val data = if (reply.data.isNotEmpty() && reply.data[0].toInt() and 0xFF == EsspCrypto.STEX) {
                    link?.unwrap(reply.data)
                } else {
                    reply.data
                }
                if (data != null) {
                    seq = !seq
                    log("RX ${Essp.hex(data)}")
                    return data
                }
                problem = "encrypted reply failed its check (key or counter)"
            } else {
                problem = if (reply == null) "no reply" else "reply out of sequence"
            }
        }
        throw IOException("eSSP command 0x%02X: %s".format(command, problem))
    }

    private fun readFrame(): EsspFrame? {
        decoder.reset()
        val chunk = ByteArray(64)
        val deadline = System.nanoTime() + REPLY_TIMEOUT_MS * 1_000_000L
        while (System.nanoTime() < deadline) {
            val wait = ((deadline - System.nanoTime()) / 1_000_000L).toInt().coerceAtLeast(1)
            val n = transport.read(chunk, wait)
            for (i in 0 until n) decoder.feed(chunk[i])?.let { return it }
        }
        return null
    }

    private fun ByteArray.requireOk(what: String): ByteArray {
        val code = if (isEmpty()) -1 else this[0].toInt() and 0xFF
        if (code == Essp.Reply.OK) return this
        if (code == Essp.Reply.KEY_NOT_SET) throw IOException("$what: validator requires eSSP encryption (0xFA): set the fixed key in setup")
        throw IOException("$what refused: ${Essp.hex(this)}")
    }

    companion object {
        private const val POLL_INTERVAL_MS = 200L
        private const val HOLD_INTERVAL_MS = 500L       // the ITL library holds with 500 ms
        private const val REPLY_TIMEOUT_MS = 300
        private const val RETRIES = 3
        private const val MAX_FAILURES = 5
        private const val STARTUP_POLLS = 3

        /** Common TZS channel order; replace with what SETUP_REQUEST reports. */
        val TZS_DEFAULT_CHANNELS: Map<Int, Long> = mapOf(1 to 1000L, 2 to 2000L, 3 to 5000L, 4 to 10000L)

        fun parseChannels(text: String): Map<Int, Long> = text.split(',', ';').mapNotNull { pair ->
            val parts = pair.split('=').map { it.trim() }
            val channel = parts.getOrNull(0)?.toIntOrNull()
            val value = parts.getOrNull(1)?.toLongOrNull()
            if (parts.size == 2 && channel != null && value != null) channel to value else null
        }.toMap()
    }
}
