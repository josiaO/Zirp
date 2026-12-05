package com.zirp.kiosk.hal.sim

import com.zirp.kiosk.hal.CashValidator
import com.zirp.kiosk.hal.StartupReport
import com.zirp.kiosk.hal.ValidatorCapabilities
import com.zirp.kiosk.hal.ValidatorCounters
import com.zirp.kiosk.hal.ValidatorEvent
import com.zirp.kiosk.hal.ValidatorStatus
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * A validator in memory: [insert] plays the driver, [inject] plays a fault.
 * Used by the flow tests and by the app's "simulated hardware" mode.
 */
class SimulatedValidator(
    override val capabilities: ValidatorCapabilities = ValidatorCapabilities(
        hasEscrow = true, canInhibitDenominations = true, reportsStacked = true, hasCounters = false,
    ),
    var startupReport: StartupReport = StartupReport(),
) : CashValidator {
    private val lock = Mutex()
    private val _events = MutableSharedFlow<ValidatorEvent>(extraBufferCapacity = 64)
    override val events: Flow<ValidatorEvent> = _events.asSharedFlow()

    override var status: ValidatorStatus = ValidatorStatus.UNKNOWN
        private set
    var enabled = false
        private set
    var allowed: Set<Long> = emptySet()
        private set
    var escrow: Long? = null
        private set

    /** Notes that reached the cash box. */
    val cashBox: MutableList<Long> = mutableListOf()

    /** When true, [stack] leaves the note where it is: a jam mid-stack. Inject a fault next. */
    var jamOnStack = false

    override suspend fun open(): StartupReport {
        status = ValidatorStatus.READY
        return startupReport
    }

    override suspend fun enable(allowed: Set<Long>) = lock.withLock {
        this.allowed = allowed
        enabled = true
        status = ValidatorStatus.ACCEPTING
    }

    override suspend fun disable() = lock.withLock {
        enabled = false
        if (status == ValidatorStatus.ACCEPTING) status = ValidatorStatus.READY
    }

    override suspend fun stack() {
        val note = lock.withLock {
            val held = escrow ?: return
            if (jamOnStack) return
            escrow = null
            cashBox += held
            held
        }
        _events.emit(ValidatorEvent.NoteStacked(note))
    }

    override suspend fun returnNote() {
        val hadNote = lock.withLock { (escrow != null).also { escrow = null } }
        if (hadNote) _events.emit(ValidatorEvent.NoteReturned)
    }

    override suspend fun counters(): ValidatorCounters? = null

    /** The driver feeds a note. Returns false when the validator would not take it. */
    suspend fun insert(denomination: Long): Boolean {
        val event = lock.withLock {
            when {
                !enabled || escrow != null -> return false
                denomination !in allowed -> ValidatorEvent.NoteRejected("TZS $denomination is not accepted now")
                capabilities.hasEscrow -> {
                    escrow = denomination
                    ValidatorEvent.NoteInEscrow(denomination)
                }
                else -> {
                    cashBox += denomination
                    ValidatorEvent.NoteStacked(denomination)
                }
            }
        }
        _events.emit(event)
        return event !is ValidatorEvent.NoteRejected
    }

    suspend fun inject(event: ValidatorEvent) {
        if (event is ValidatorEvent.Jam || event is ValidatorEvent.Fault || event is ValidatorEvent.CashboxRemoved) {
            status = ValidatorStatus.FAULT
        }
        _events.emit(event)
    }
}
