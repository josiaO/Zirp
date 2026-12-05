package com.zirp.kiosk.flow

import com.zirp.kiosk.api.ApiException
import com.zirp.kiosk.api.CashExceptionReport
import com.zirp.kiosk.api.CashExceptionResult
import com.zirp.kiosk.api.CompleteReason
import com.zirp.kiosk.api.CompleteResult
import com.zirp.kiosk.api.DeviceInfo
import com.zirp.kiosk.api.Heartbeat
import com.zirp.kiosk.api.HeartbeatResult
import com.zirp.kiosk.api.KioskApi
import com.zirp.kiosk.api.NoteResult
import com.zirp.kiosk.api.Operation
import com.zirp.kiosk.api.Receipt
import com.zirp.kiosk.api.Visit
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.IOException

/** Behaves like app/services/kiosk_cash.py for one visit: per-seq idempotency, change split, receipts. */
class FakeKioskApi(var due: Long = 4000, var attended: Boolean = true, var serverLastSeq: Long = 0) : KioskApi {
    var down = false
    var loseNextNoteAnswer = false
    var holdNotes: CompletableDeferred<Unit>? = null
    val notes = linkedMapOf<Long, NoteResult>()
    val exceptions = mutableListOf<CashExceptionReport>()
    var paid = 0L
    var operationId: String? = null
    var completedWith: CompleteReason? = null

    private fun guard() { if (down) throw IOException("Site Service unreachable") }
    private val remaining get() = maxOf(0, due - paid)

    fun visit() = Visit(visitId = 1, plate = "T000TEST", amountDue = due, amountPaid = paid, remaining = remaining, cashAllowed = remaining > 0)

    private fun view(id: String) = Operation(
        operationId = id, visitId = 1, status = "PENDING", remaining = remaining, attended = attended,
        allowedDenominations = listOf(1000, 2000, 5000, 10000),
        totalInserted = notes.values.sumOf { it.noteValue }, credited = notes.values.sumOf { it.credited },
        changeDue = notes.values.sumOf { it.changeDue },
    )

    override suspend fun device(): DeviceInfo { guard(); return DeviceInfo("kiosk-test", lastNoteSeq = serverLastSeq) }
    override suspend fun lookup(query: String): Visit { guard(); return visit() }

    override suspend fun openOperation(operationId: String, visitId: Long): Operation {
        guard()
        if (remaining <= 0) throw ApiException(409, "nothing_due", "Nothing to pay for this visit.")
        this.operationId = this.operationId ?: operationId
        return view(this.operationId!!)
    }

    override suspend fun operation(operationId: String): Operation { guard(); return view(operationId) }

    private val noteLock = Mutex()

    override suspend fun reportNote(operationId: String, deviceSeq: Long, denomination: Long): NoteResult {
        guard()
        holdNotes?.await()
        val result = noteLock.withLock {
            notes[deviceSeq]?.let { prior ->
                if (prior.noteValue != denomination) throw ApiException(409, "seq_conflict", "seq reused")
                return@withLock prior.copy(duplicate = true, remaining = remaining)
            }
            val credited = minOf(denomination, remaining)
            paid += credited
            NoteResult(1000 + deviceSeq, false, deviceSeq, denomination, credited, denomination - credited, remaining)
                .also { notes[deviceSeq] = it; serverLastSeq = maxOf(serverLastSeq, deviceSeq) }
        }
        if (loseNextNoteAnswer && !result.duplicate) {
            loseNextNoteAnswer = false
            throw IOException("answer lost after commit")
        }
        return result
    }

    override suspend fun complete(operationId: String, reason: CompleteReason): CompleteResult {
        guard()
        completedWith = reason
        val inserted = notes.values.sumOf { it.noteValue }
        val change = notes.values.sumOf { it.changeDue }
        val kind = if (remaining == 0L) "PAID" else "BALANCE_DUE"
        return CompleteResult(
            operationId, if (inserted > 0) "SUCCEEDED" else "EXPIRED", remaining, inserted,
            notes.values.sumOf { it.credited }, change,
            Receipt(kind, listOf("PARKING PAYMENT", "Vehicle: T000TEST", if (kind == "PAID") "PAID - you may exit" else "BALANCE DUE"), change, remaining),
        )
    }

    override suspend fun receipt(operationId: String) = Receipt("PAID", listOf("reprint"))

    override suspend fun reportException(report: CashExceptionReport): CashExceptionResult {
        guard()
        if (exceptions.none { it.operationId == report.operationId && it.deviceSeq == report.deviceSeq }) exceptions += report
        report.deviceSeq?.let { serverLastSeq = maxOf(serverLastSeq, it) }
        return CashExceptionResult(exceptions.size.toLong(), "RECOVERY_REQUIRED")
    }

    override suspend fun image(path: String): ByteArray = ByteArray(0)

    override suspend fun heartbeat(beat: Heartbeat) = HeartbeatResult(ok = true)
}

class InMemoryNoteJournal : NoteJournal {
    private val lock = Mutex()
    private var counter = 0L
    private var nextId = 1L
    val rows = linkedMapOf<Long, JournalEntry>()

    override suspend fun lastSeq() = lock.withLock { counter }
    override suspend fun raiseSeqFloor(seq: Long) = lock.withLock { counter = maxOf(counter, seq) }

    override suspend fun recordEscrow(operationId: String, denomination: Long) = lock.withLock {
        JournalEntry(nextId++, operationId, denomination, NoteState.ESCROW).also { rows[it.id] = it }
    }

    private fun withSeq(id: Long, transform: (JournalEntry) -> JournalEntry): JournalEntry {
        val row = rows.getValue(id)
        val seq = row.deviceSeq ?: (++counter)
        return transform(row.copy(deviceSeq = seq)).also { rows[id] = it }
    }

    override suspend fun markStacked(id: Long) = lock.withLock { withSeq(id) { it.copy(state = NoteState.STACKED) } }
    override suspend fun markState(id: Long, state: NoteState) = lock.withLock { rows.getValue(id).copy(state = state).also { rows[id] = it } }
    override suspend fun markAcked(id: Long, serverTxnId: Long) = lock.withLock {
        rows.getValue(id).copy(state = NoteState.ACKED, serverTxnId = serverTxnId).also { rows[id] = it }
    }
    override suspend fun markUncertain(id: Long, lastKnown: String, detail: String, exceptionReported: Boolean) = lock.withLock {
        withSeq(id) { it.copy(state = NoteState.UNCERTAIN, lastKnown = lastKnown, detail = detail, exceptionReported = exceptionReported) }
    }
    override suspend fun markExceptionReported(id: Long) = lock.withLock { rows[id] = rows.getValue(id).copy(exceptionReported = true) }
    override suspend fun inEscrow() = lock.withLock { rows.values.filter { it.state == NoteState.ESCROW } }
    override suspend fun unconfirmed() = lock.withLock {
        rows.values.filter { it.state == NoteState.STACKED || it.state == NoteState.REPORTED }.sortedBy { it.deviceSeq }
    }
    override suspend fun uncertainUnreported() = lock.withLock { rows.values.filter { it.state == NoteState.UNCERTAIN && !it.exceptionReported } }
    override suspend fun forOperation(operationId: String) = lock.withLock { rows.values.filter { it.operationId == operationId } }
    override suspend fun backlog() = unconfirmed().size + uncertainUnreported().size
}
