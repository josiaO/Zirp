package com.zirp.kiosk.hal

import kotlinx.coroutines.flow.Flow

/**
 * A banknote validator (architecture doc, "CashValidator"). All values are TZS.
 *
 * A note is money only once [ValidatorEvent.NoteStacked] arrives: the validator
 * has passed the point where it can give the note back.
 */
interface CashValidator : AutoCloseable {
    val capabilities: ValidatorCapabilities
    val status: ValidatorStatus

    /** Every event, in order. Subscribe before [enable]. */
    val events: Flow<ValidatorEvent>

    /** Connect and hand-shake. Never enables acceptance. Reports notes the device cleared at reset. */
    suspend fun open(): StartupReport

    /** Accept only these denominations. */
    suspend fun enable(allowed: Set<Long>)
    suspend fun disable()

    /** Accept the note held in escrow into the cash box. */
    suspend fun stack()

    /** Give the note held in escrow back to the driver. */
    suspend fun returnNote()

    suspend fun counters(): ValidatorCounters?

    override fun close() {}
}

data class ValidatorCapabilities(
    val hasEscrow: Boolean,
    val canInhibitDenominations: Boolean,
    val reportsStacked: Boolean,
    val hasCounters: Boolean,
)

enum class ValidatorStatus { UNKNOWN, READY, ACCEPTING, FAULT, DISCONNECTED }

data class ValidatorCounters(val stacked: Long, val rejected: Long)

/**
 * What the validator said about notes in transit when it powered up. eSSP
 * reports "note cleared into cash box" / "cleared from front" after a reset;
 * the kiosk uses that to settle a journal row that was left in escrow.
 */
data class StartupReport(
    val clearedIntoCashbox: List<Long> = emptyList(),
    val clearedFromFront: List<Long> = emptyList(),
    val description: String = "",
)

sealed interface ValidatorEvent {
    data object NoteDetected : ValidatorEvent
    data class NoteInEscrow(val denomination: Long) : ValidatorEvent
    data class NoteStacked(val denomination: Long) : ValidatorEvent
    data class NoteRejected(val reason: String) : ValidatorEvent
    data object NoteReturned : ValidatorEvent
    data class NoteClearedIntoCashbox(val denomination: Long?) : ValidatorEvent
    data class NoteClearedFromFront(val denomination: Long?) : ValidatorEvent
    data object Jam : ValidatorEvent
    data object CashboxRemoved : ValidatorEvent
    data object CashboxFull : ValidatorEvent
    data object Disconnected : ValidatorEvent
    data class Fault(val code: String) : ValidatorEvent
}
