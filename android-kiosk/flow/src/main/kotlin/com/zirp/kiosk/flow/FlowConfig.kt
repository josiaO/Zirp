package com.zirp.kiosk.flow

import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

data class FlowConfig(
    /** Keep retrying a stacked note this long, then print a credit slip (architecture doc: 60 s). */
    val patienceMillis: Long = 60_000,
    /** How long a driver waits for "open operation" before being told the system is unreachable. */
    val openPatienceMillis: Long = 10_000,
    /** Best effort for exception reports; the backlog retry re-sends them later. */
    val exceptionPatienceMillis: Long = 5_000,
    /** No note and no tap for this long with a balance left: walk-away (architecture doc: 120 s). */
    val idleTimeoutMillis: Long = 120_000,
    val initialBackoffMillis: Long = 1_000,
    val maxBackoffMillis: Long = 10_000,
    /** Device id printed on credit slips. */
    val deviceLabel: String = "",
    /** Monotonic milliseconds, for patience. */
    val clock: () -> Long = { System.nanoTime() / 1_000_000 },
    /** Wall clock, only for the time printed on a credit slip. */
    val wallClock: () -> Long = System::currentTimeMillis,
)

/** Notices the flow shows the driver; the app matches them to translated text. */
object Notices {
    const val NOTE_RETURNED = "Note returned. Please try again."
}

object Money {
    fun tzs(amount: Long): String = "TZS " + String.format(Locale.US, "%,d", amount)
}

internal object CreditSlip {
    fun render(device: String, operationId: String, notes: List<JournalEntry>, reason: String, nowMillis: Long): List<String> {
        val time = SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US).format(Date(nowMillis))
        val lines = mutableListOf(
            "CASH CREDIT SLIP",
            "NOT PROOF OF PAYMENT",
            "",
            "Operation: K-${operationId.take(8).uppercase(Locale.US)}",
            "Kiosk: $device",
            "Time (kiosk clock): $time",
            "",
        )
        notes.forEach { note ->
            val status = when (note.state) {
                NoteState.ACKED -> "recorded"
                NoteState.UNCERTAIN -> "to check"
                else -> "recording"
            }
            lines += "  #${note.deviceSeq ?: "-"}  ${Money.tzs(note.denomination)}  $status"
        }
        lines += ""
        lines += "Cash received: ${Money.tzs(notes.sumOf { it.denomination })}"
        lines += "Reason: $reason"
        lines += ""
        lines += "Keep this slip and call the attendant."
        return lines
    }
}
