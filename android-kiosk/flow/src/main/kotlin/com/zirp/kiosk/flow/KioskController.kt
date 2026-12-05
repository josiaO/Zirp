package com.zirp.kiosk.flow

import com.zirp.kiosk.api.DeviceInfo
import com.zirp.kiosk.api.Heartbeat
import com.zirp.kiosk.api.HeartbeatResult
import com.zirp.kiosk.api.KioskApi
import com.zirp.kiosk.api.Visit
import com.zirp.kiosk.hal.CashValidator
import com.zirp.kiosk.hal.PrintResult
import com.zirp.kiosk.hal.ReceiptDoc
import com.zirp.kiosk.hal.ReceiptKind
import com.zirp.kiosk.hal.ReceiptPrinter
import com.zirp.kiosk.hal.StartupReport
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.util.UUID

/** Settles every note the journal knows about. Runs at start-up and in the background. */
class Recovery(private val journal: NoteJournal, private val reporter: NoteReporter) {
    data class Result(val voided: Int, val creditedFromReset: Int, val acked: Int, val uncertain: Int, val pending: Int)
    data class Backlog(val acked: Int, val uncertain: Int, val pending: Int)

    private val lock = Mutex()

    /**
     * Before the first screen (architecture doc, "Recovery"): rows left in
     * escrow are settled from what the validator said at reset, then every
     * stacked-but-unconfirmed row is reported again.
     */
    suspend fun onStartup(evidence: StartupReport): Result = lock.withLock {
        val intoBox = evidence.clearedIntoCashbox.toMutableList()
        val toFront = evidence.clearedFromFront.toMutableList()
        var voided = 0
        var fromReset = 0
        var uncertain = 0
        for (entry in journal.inEscrow()) {
            when {
                intoBox.remove(entry.denomination) -> {
                    journal.markStacked(entry.id)    // the validator put it in the box: credit it below
                    fromReset++
                }
                toFront.remove(entry.denomination) -> {
                    journal.markState(entry.id, NoteState.VOID)
                    voided++
                }
                else -> {
                    val marked = journal.markUncertain(
                        entry.id, lastKnown = "ESCROW",
                        detail = "kiosk restarted with a note in escrow; the validator did not say where it went",
                        exceptionReported = false,
                    )
                    reporter.reportUncertain(marked)
                    uncertain++
                }
            }
        }
        val backlog = retry(exclude = null)
        Result(voided, fromReset, backlog.acked, uncertain + backlog.uncertain, backlog.pending)
    }

    suspend fun retryBacklog(exclude: String?): Backlog = lock.withLock { retry(exclude) }

    private suspend fun retry(exclude: String?): Backlog {
        var acked = 0
        var uncertain = 0
        var pending = 0
        val rows = journal.unconfirmed().filter { it.operationId != exclude }
        for ((index, entry) in rows.withIndex()) {
            when (reporter.report(entry)) {
                is ReportResult.Acked -> acked++
                is ReportResult.Rejected -> uncertain++
                is ReportResult.GaveUp -> {
                    pending += rows.size - index   // the server is not answering: leave the rest for next time
                    break
                }
            }
        }
        for (entry in journal.uncertainUnreported()) {
            if (entry.operationId != exclude) reporter.reportUncertain(entry)
        }
        return Backlog(acked, uncertain, pending)
    }
}

data class Startup(val device: DeviceInfo, val recovery: Recovery.Result)

/** The kiosk's use cases: start-up, identify a visit, take cash, heartbeat. */
class KioskController(
    private val api: KioskApi,
    private val journal: NoteJournal,
    val validator: CashValidator,
    private val printer: ReceiptPrinter,
    private val config: FlowConfig = FlowConfig(),
    private val newOperationId: () -> String = { UUID.randomUUID().toString().replace("-", "") },
) {
    private val reporter = NoteReporter(api, journal, config)
    private val recovery = Recovery(journal, reporter)

    @Volatile
    var device: DeviceInfo? = null
        private set

    @Volatile
    private var active: CashSession? = null

    /** Sign in, continue the server's note counter, settle the journal. Call before showing any screen. */
    suspend fun startUp(): Startup {
        val info = api.device()
        device = info
        journal.raiseSeqFloor(info.lastNoteSeq)
        val evidence = validator.open()
        return Startup(info, recovery.onStartup(evidence))
    }

    /** A QR scan, a typed plate, or an RFID read: the server decides what it identifies. */
    suspend fun identify(raw: String): Visit = api.lookup(raw.trim())

    /** The entry photo or plate crop named by a [Visit], as JPEG bytes. */
    suspend fun visitImage(path: String): ByteArray = api.image(path)

    /** Runs one cash collection. [onSession] receives the session first, to show its state and to cancel it. */
    suspend fun payCash(visit: Visit, onSession: (CashSession) -> Unit = {}): CashOutcome {
        val session = CashSession(
            visit, api, journal, validator, printer,
            config.copy(deviceLabel = device?.deviceId ?: config.deviceLabel), reporter, newOperationId,
        )
        active = session
        onSession(session)
        try {
            return session.run()
        } finally {
            active = null
        }
    }

    /** Re-send unconfirmed notes and unreported exceptions, leaving the live operation alone. */
    suspend fun retryBacklog(): Recovery.Backlog = recovery.retryBacklog(exclude = active?.operationId)

    suspend fun reprint(operationId: String): PrintResult {
        val receipt = api.receipt(operationId)
        return printer.print(ReceiptDoc(ReceiptKind.fromServer(receipt.kind), receipt.lines))
    }

    suspend fun heartbeat(appVersion: String, extra: Map<String, String> = emptyMap()): HeartbeatResult {
        val printerStatus = try {
            printer.status().name
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            "ERROR"
        }
        val values = mapOf("validator" to validator.status.name, "printer" to printerStatus) + extra
        return api.heartbeat(Heartbeat(appVersion, values, journal.backlog()))
    }
}
