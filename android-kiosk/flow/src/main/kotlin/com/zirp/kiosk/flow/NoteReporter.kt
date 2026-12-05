package com.zirp.kiosk.flow

import com.zirp.kiosk.api.ApiException
import com.zirp.kiosk.api.CashExceptionReport
import com.zirp.kiosk.api.KioskApi
import com.zirp.kiosk.api.NoteResult
import kotlinx.coroutines.delay
import java.io.IOException

sealed interface Attempt<out T> {
    data class Ok<T>(val value: T) : Attempt<T>
    /** The server answered with an error that a retry will not change. */
    data class Refused(val error: ApiException) : Attempt<Nothing>
    data class Unreachable(val reason: String) : Attempt<Nothing>
}

sealed interface ReportResult {
    data class Acked(val result: NoteResult) : ReportResult
    /** The server refused the note; it is now UNCERTAIN for a supervisor. */
    data class Rejected(val error: ApiException) : ReportResult
    /** No confirmation within patience (or the device lost its access); the note stays unconfirmed and is retried later. */
    data class GaveUp(val reason: String) : ReportResult
}

/**
 * Reports journal rows to the Site Service. Used by a live cash session and
 * by recovery, so a note is reported the same way whichever path finds it.
 * Every report carries the same device sequence number, so a repeat can only
 * return the original ledger row.
 */
class NoteReporter(
    private val api: KioskApi,
    private val journal: NoteJournal,
    private val config: FlowConfig,
) {
    suspend fun <T> retrying(
        patienceMillis: Long = config.patienceMillis,
        onAttempt: (Int) -> Unit = {},
        block: suspend () -> T,
    ): Attempt<T> {
        val started = config.clock()
        var waited = 0L
        var backoff = config.initialBackoffMillis
        var attempt = 0
        while (true) {
            attempt++
            onAttempt(attempt)
            try {
                return Attempt.Ok(block())
            } catch (e: ApiException) {
                if (!e.isTransient) return Attempt.Refused(e)
            } catch (e: IOException) {
                // LAN, Site Service or PostgreSQL down: same request again
            }
            val elapsed = maxOf(waited, config.clock() - started)
            if (elapsed >= patienceMillis) {
                return Attempt.Unreachable("no answer from the parking system for ${elapsed / 1000} s")
            }
            delay(backoff)
            waited += backoff
            backoff = (backoff * 2).coerceAtMost(config.maxBackoffMillis)
        }
    }

    suspend fun report(entry: JournalEntry, onAttempt: (Int) -> Unit = {}): ReportResult {
        val seq = requireNotNull(entry.deviceSeq) { "only stacked notes are reported" }
        if (entry.state == NoteState.STACKED) journal.markState(entry.id, NoteState.REPORTED)
        return when (val attempt = retrying(onAttempt = onAttempt) { api.reportNote(entry.operationId, seq, entry.denomination) }) {
            is Attempt.Ok -> {
                journal.markAcked(entry.id, attempt.value.transactionId)
                ReportResult.Acked(attempt.value)
            }
            is Attempt.Unreachable -> ReportResult.GaveUp(attempt.reason)
            is Attempt.Refused -> {
                val error = attempt.error
                if (error.isAuthFailure) return ReportResult.GaveUp("this kiosk is not authorised (${error.code})")
                // 409 seq_conflict: the server has already recorded an exception itself.
                val marked = journal.markUncertain(
                    entry.id, lastKnown = "STACKED", detail = "server refused note: ${error.code}",
                    exceptionReported = error.status == 409,
                )
                if (!marked.exceptionReported) reportUncertain(marked)
                ReportResult.Rejected(error)
            }
        }
    }

    /** Tell supervisors about a note the kiosk cannot vouch for. Safe to repeat: the server dedupes on operation + seq. */
    suspend fun reportUncertain(entry: JournalEntry): Boolean {
        val report = CashExceptionReport(
            operationId = entry.operationId,
            deviceSeq = entry.deviceSeq,
            lastKnown = (entry.lastKnown ?: "UNKNOWN").take(20),
            denomination = entry.denomination,
            detail = (entry.detail ?: "note state uncertain").take(400),
        )
        val attempt = retrying(patienceMillis = config.exceptionPatienceMillis) { api.reportException(report) }
        if (attempt is Attempt.Ok) {
            journal.markExceptionReported(entry.id)
            return true
        }
        return false
    }
}
