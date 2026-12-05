package com.zirp.kiosk.flow

import com.zirp.kiosk.api.CompleteReason
import com.zirp.kiosk.api.KioskApi
import com.zirp.kiosk.api.NoteResult
import com.zirp.kiosk.api.Operation
import com.zirp.kiosk.api.Receipt
import com.zirp.kiosk.api.Visit
import com.zirp.kiosk.hal.CashValidator
import com.zirp.kiosk.hal.PrintResult
import com.zirp.kiosk.hal.ReceiptDoc
import com.zirp.kiosk.hal.ReceiptKind
import com.zirp.kiosk.hal.ReceiptPrinter
import com.zirp.kiosk.hal.ValidatorEvent
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.selects.onTimeout
import kotlinx.coroutines.selects.select
import kotlinx.coroutines.withContext

/** What the screen shows about the operation. Amounts always come from the server. */
data class OperationView(
    val operationId: String,
    val visitId: Long,
    val remaining: Long,
    val totalInserted: Long,
    val credited: Long,
    val changeDue: Long,
    val allowed: Set<Long>,
    val attended: Boolean,
) {
    internal fun after(note: NoteResult) = copy(
        remaining = note.remaining,
        totalInserted = totalInserted + note.noteValue,
        credited = credited + note.credited,
        changeDue = changeDue + note.changeDue,
    )
}

internal fun Operation.toView() = OperationView(
    operationId, visitId, remaining, totalInserted, credited, changeDue, allowedDenominations.toSet(), attended,
)

data class Summary(val totalInserted: Long, val credited: Long, val changeDue: Long, val remaining: Long)

sealed interface CashState {
    data object Opening : CashState
    data class Accepting(val op: OperationView, val notice: String? = null) : CashState
    /** A stacked note is being recorded; the validator is off until the server confirms it. */
    data class Recording(val op: OperationView, val note: Long, val attempt: Int) : CashState
    data class Completing(val op: OperationView) : CashState
    data class Done(val outcome: CashOutcome) : CashState
}

sealed interface CashOutcome {
    /** The server closed the operation. [receipt] is null only if its answer never came: reprint later. */
    data class Completed(val operationId: String, val summary: Summary, val receipt: Receipt?, val printed: Boolean) : CashOutcome
    data class NothingInserted(val reason: CompleteReason) : CashOutcome
    /** The server stayed silent with cash in the box. The journal keeps retrying in the background. */
    data class CreditSlip(val operationId: String, val lines: List<String>, val printed: Boolean, val reason: String) : CashOutcome
    data class RecoveryRequired(val operationId: String, val detail: String) : CashOutcome
    data class HardwareFault(val operationId: String, val detail: String, val noteUncertain: Boolean) : CashOutcome
    data class Refused(val code: String, val message: String) : CashOutcome
}

/**
 * One cash collection for one visit (architecture doc, "Cash operation state machine").
 *
 * - A note is journaled before anything else happens to it and reported only once stacked.
 * - The validator is enabled only while no note is waiting for the server.
 * - The remaining amount is always the server's latest figure.
 * - A PAID receipt is printed only from the server's completion response.
 */
class CashSession internal constructor(
    private val visit: Visit,
    private val api: KioskApi,
    private val journal: NoteJournal,
    private val validator: CashValidator,
    private val printer: ReceiptPrinter,
    private val config: FlowConfig,
    private val reporter: NoteReporter,
    private val newOperationId: () -> String,
) {
    private val _state = MutableStateFlow<CashState>(CashState.Opening)
    val state: StateFlow<CashState> = _state.asStateFlow()
    private val commands = Channel<Unit>(Channel.CONFLATED)

    @Volatile
    var operationId: String? = null
        private set

    /** The driver pressed Cancel. A note already in escrow is handed back first. */
    fun cancel() {
        commands.trySend(Unit)
    }

    suspend fun run(): CashOutcome {
        val outcome = collect()
        _state.value = CashState.Done(outcome)
        return outcome
    }

    private suspend fun collect(): CashOutcome = coroutineScope {
        val op = when (val opened = open()) {
            is Attempt.Ok -> opened.value
            is Attempt.Refused -> return@coroutineScope CashOutcome.Refused(opened.error.code, opened.error.message ?: opened.error.code)
            is Attempt.Unreachable -> return@coroutineScope CashOutcome.Refused("unreachable", "The parking system is not answering. Please call the attendant.")
        }
        operationId = op.operationId
        if (op.remaining <= 0) return@coroutineScope finish(op, CompleteReason.SETTLED)

        // Subscribe before enabling, so no event can be missed.
        val events = Channel<ValidatorEvent>(Channel.UNLIMITED)
        val pump = launch(start = CoroutineStart.UNDISPATCHED) { validator.events.collect { events.send(it) } }
        try {
            accept(op, events)
        } finally {
            pump.cancel()
            withContext(NonCancellable) { runCatching { validator.disable() } }
        }
    }

    private suspend fun open(): Attempt<OperationView> {
        visit.openOperationId?.let { existing ->
            // The kiosk restarted, or the driver came back, while an operation was open: continue it.
            return when (val a = reporter.retrying(config.openPatienceMillis) { api.operation(existing) }) {
                is Attempt.Ok -> Attempt.Ok(a.value.toView())
                is Attempt.Refused -> a
                is Attempt.Unreachable -> a
            }
        }
        val id = newOperationId() // generated once: a retry after a lost answer reopens the same operation
        return when (val a = reporter.retrying(config.openPatienceMillis) { api.openOperation(id, visit.visitId) }) {
            is Attempt.Ok -> Attempt.Ok(a.value.toView())
            is Attempt.Refused -> a
            is Attempt.Unreachable -> a
        }
    }

    private sealed interface Input {
        data class Event(val event: ValidatorEvent) : Input
        data object Cancel : Input
        data object Idle : Input
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    private suspend fun accept(start: OperationView, events: Channel<ValidatorEvent>): CashOutcome {
        var op = start
        var held: JournalEntry? = null   // journaled in escrow, waiting for stacked or returned
        var cancelling = false
        enable(op)
        while (true) {
            val input = select<Input> {
                events.onReceive { Input.Event(it) }
                commands.onReceive { Input.Cancel }
                onTimeout(config.idleTimeoutMillis) { Input.Idle }
            }
            when (input) {
                Input.Cancel -> {
                    if (held != null) {
                        cancelling = true
                        validator.returnNote()   // hand the held note back, then finish
                        continue
                    }
                    validator.disable()
                    return finish(op, CompleteReason.DRIVER_CANCELLED)
                }
                Input.Idle -> {
                    val pending = held
                    if (pending != null) {
                        // Never walk away from a note between escrow and the cash box.
                        validator.disable()
                        markUncertain(pending, "note held in escrow but never stacked")
                        return CashOutcome.RecoveryRequired(op.operationId, "A note did not finish entering the machine.")
                    }
                    validator.disable()
                    return finish(op, CompleteReason.TIMEOUT)
                }
                is Input.Event -> when (val event = input.event) {
                    is ValidatorEvent.NoteInEscrow -> {
                        val note = event.denomination
                        when {
                            held != null -> {
                                validator.disable()
                                markUncertain(held, "second note reported in escrow")
                                return CashOutcome.RecoveryRequired(op.operationId, "The validator reported two notes at once.")
                            }
                            note !in op.allowed -> validator.returnNote()
                            // Unattended: no one can give change, so hand back a note bigger than the balance.
                            !op.attended && note > op.remaining -> validator.returnNote()
                            else -> {
                                held = journal.recordEscrow(op.operationId, note)
                                validator.stack()
                            }
                        }
                    }

                    is ValidatorEvent.NoteStacked -> {
                        val pending = held
                        held = null
                        val entry = when {
                            pending == null -> journal.recordEscrow(op.operationId, event.denomination) // no escrow on this validator
                            pending.denomination == event.denomination -> pending
                            else -> {
                                markUncertain(pending, "escrow ${pending.denomination} but stacked ${event.denomination}")
                                journal.recordEscrow(op.operationId, event.denomination)
                            }
                        }
                        val stacked = journal.markStacked(entry.id)
                        validator.disable()   // one note in flight at a time
                        val current = op
                        when (val result = reporter.report(stacked) { attempt ->
                            _state.value = CashState.Recording(current, stacked.denomination, attempt)
                        }) {
                            is ReportResult.Acked -> {
                                op = op.after(result.result)
                                when {
                                    op.remaining <= 0 -> return finish(op, CompleteReason.SETTLED)
                                    cancelling -> return finish(op, CompleteReason.DRIVER_CANCELLED)
                                    else -> enable(op)
                                }
                            }
                            is ReportResult.Rejected -> return CashOutcome.RecoveryRequired(
                                op.operationId, "The parking system did not accept a note (${result.error.code}).",
                            )
                            is ReportResult.GaveUp -> return creditSlip(op, result.reason)
                        }
                    }

                    is ValidatorEvent.NoteRejected, ValidatorEvent.NoteReturned -> {
                        held?.let { journal.markState(it.id, NoteState.VOID) }
                        held = null
                        if (cancelling) {
                            validator.disable()
                            return finish(op, CompleteReason.DRIVER_CANCELLED)
                        }
                        _state.value = CashState.Accepting(op, notice = Notices.NOTE_RETURNED)
                    }

                    ValidatorEvent.Jam, ValidatorEvent.CashboxRemoved, ValidatorEvent.CashboxFull,
                    ValidatorEvent.Disconnected, is ValidatorEvent.Fault -> {
                        runCatching { validator.disable() }
                        val pending = held
                        val detail = describe(event)
                        if (pending != null) markUncertain(pending, "validator fault while a note was in escrow: $detail")
                        return CashOutcome.HardwareFault(op.operationId, detail, noteUncertain = pending != null)
                    }

                    ValidatorEvent.NoteDetected, is ValidatorEvent.NoteClearedIntoCashbox,
                    is ValidatorEvent.NoteClearedFromFront -> Unit
                }
            }
        }
    }

    private suspend fun enable(op: OperationView) {
        // Attended: every note (the attendant gives change). Unattended: only notes up to the balance.
        val allowed = if (op.attended) op.allowed else op.allowed.filterTo(mutableSetOf()) { it <= op.remaining }
        validator.enable(allowed)
        _state.value = CashState.Accepting(op)
    }

    private suspend fun markUncertain(entry: JournalEntry, detail: String) {
        val marked = journal.markUncertain(entry.id, lastKnown = entry.state.name, detail = detail, exceptionReported = false)
        reporter.reportUncertain(marked)   // best effort; the backlog retry sends it later if this fails
    }

    private suspend fun finish(op: OperationView, reason: CompleteReason): CashOutcome {
        _state.value = CashState.Completing(op)
        val completed = when (val a = reporter.retrying { api.complete(op.operationId, reason) }) {
            is Attempt.Ok -> a.value
            // Notes already acknowledged stay credited on the server; the receipt can be reprinted.
            else -> return CashOutcome.Completed(op.operationId, Summary(op.totalInserted, op.credited, op.changeDue, op.remaining), null, false)
        }
        val summary = Summary(completed.totalInserted, completed.credited, completed.changeDue, completed.remaining)
        if (summary.totalInserted <= 0) return CashOutcome.NothingInserted(reason)
        val receipt = completed.receipt
        val printed = receipt != null && receipt.lines.isNotEmpty() &&
            printer.print(ReceiptDoc(ReceiptKind.fromServer(receipt.kind), receipt.lines)) == PrintResult.Printed
        return CashOutcome.Completed(op.operationId, summary, receipt, printed)
    }

    private suspend fun creditSlip(op: OperationView, reason: String): CashOutcome {
        val notes = journal.forOperation(op.operationId).filter { it.state != NoteState.VOID && it.state != NoteState.ESCROW }
        val lines = CreditSlip.render(config.deviceLabel, op.operationId, notes, reason, config.wallClock())
        val printed = printer.print(ReceiptDoc(ReceiptKind.CREDIT_SLIP, lines)) == PrintResult.Printed
        return CashOutcome.CreditSlip(op.operationId, lines, printed, reason)
    }

    private fun describe(event: ValidatorEvent): String = when (event) {
        ValidatorEvent.Jam -> "note jam"
        ValidatorEvent.CashboxRemoved -> "cash box removed"
        ValidatorEvent.CashboxFull -> "cash box full"
        ValidatorEvent.Disconnected -> "validator disconnected"
        is ValidatorEvent.Fault -> "validator fault ${event.code}"
        else -> event.toString()
    }
}
