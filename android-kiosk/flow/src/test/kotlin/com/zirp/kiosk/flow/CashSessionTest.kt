package com.zirp.kiosk.flow

import com.zirp.kiosk.api.CompleteReason
import com.zirp.kiosk.hal.ReceiptKind
import com.zirp.kiosk.hal.StartupReport
import com.zirp.kiosk.hal.ValidatorEvent
import com.zirp.kiosk.hal.sim.SimulatedPrinter
import com.zirp.kiosk.hal.sim.SimulatedValidator
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CashSessionTest {
    private val api = FakeKioskApi(due = 4000)
    private val journal = InMemoryNoteJournal()
    private val validator = SimulatedValidator()
    private val printer = SimulatedPrinter()

    private fun controller(v: SimulatedValidator = validator) =
        KioskController(api, journal, v, printer, FlowConfig(deviceLabel = "kiosk-test"))

    /** Starts a payment and waits until the validator is taking notes. */
    private suspend fun TestScope.startPaying(c: KioskController = controller()): Pair<kotlinx.coroutines.Deferred<CashOutcome>, () -> CashSession> {
        c.startUp()
        var session: CashSession? = null
        val outcome = async { c.payCash(api.visit()) { session = it } }
        runCurrent()
        session!!.state.first { it is CashState.Accepting }
        return outcome to { session!! }
    }

    @Test
    fun overpaymentIsCreditedAtTheBalanceAndTheRestIsChange() = runTest {
        val (outcome, _) = startPaying()
        assertTrue(validator.insert(5000))
        val done = outcome.await() as CashOutcome.Completed
        assertEquals(4000, done.summary.credited)
        assertEquals(1000, done.summary.changeDue)
        assertEquals(ReceiptKind.PAID, printer.printed.single().kind)
        assertEquals(NoteState.ACKED, journal.rows.values.single().state)
        assertFalse(validator.enabled)
    }

    @Test
    fun cancellingWithABalanceGivesABalanceDueReceipt() = runTest {
        val (outcome, session) = startPaying()
        validator.insert(1000)
        runCurrent()
        session().cancel()
        val done = outcome.await() as CashOutcome.Completed
        assertEquals(3000, done.summary.remaining)
        assertEquals(CompleteReason.DRIVER_CANCELLED, api.completedWith)
        assertEquals(ReceiptKind.BALANCE_DUE, printer.printed.single().kind)
    }

    @Test
    fun walkingAwayCompletesWithTimeout() = runTest {
        val (outcome, _) = startPaying()
        validator.insert(2000)
        val done = outcome.await() as CashOutcome.Completed   // virtual time runs the 120 s idle timer
        assertEquals(CompleteReason.TIMEOUT, api.completedWith)
        assertEquals(2000, done.summary.remaining)
    }

    @Test
    fun aLostAnswerIsRetriedAndCreditedOnce() = runTest {
        api.loseNextNoteAnswer = true
        val (outcome, _) = startPaying()
        validator.insert(5000)
        outcome.await() as CashOutcome.Completed
        assertEquals(4000, api.paid)
        assertEquals(1, api.notes.size)
    }

    @Test
    fun anOutageLongerThanPatiencePrintsACreditSlipAndTheBacklogCreditsLater() = runTest {
        val c = controller()
        val (outcome, _) = startPaying(c)
        api.down = true
        validator.insert(5000)
        val slip = outcome.await() as CashOutcome.CreditSlip
        assertTrue(slip.printed)
        assertEquals(ReceiptKind.CREDIT_SLIP, printer.printed.single().kind)
        assertTrue(slip.lines.any { it.contains("NOT PROOF OF PAYMENT") })
        assertEquals(NoteState.REPORTED, journal.rows.values.single().state)

        api.down = false
        val backlog = c.retryBacklog()
        assertEquals(1, backlog.acked)
        assertEquals(4000, api.paid)
        assertEquals(NoteState.ACKED, journal.rows.values.single().state)
    }

    @Test
    fun aCrashAfterStackingIsReplayedExactlyOnceOnRestart() = runTest {
        api.holdNotes = CompletableDeferred()          // the report never gets an answer...
        val (outcome, _) = startPaying()
        validator.insert(5000)
        runCurrent()
        assertEquals(NoteState.REPORTED, journal.rows.values.single().state)
        outcome.cancel()                               // ...and the kiosk loses power
        runCurrent()

        api.holdNotes = null
        val restarted = controller(SimulatedValidator())
        val startup = restarted.startUp()
        assertEquals(1, startup.recovery.acked)
        assertEquals(4000, api.paid)
        assertEquals(1, api.notes.size)
        restarted.retryBacklog()                       // nothing left to send twice
        assertEquals(1, api.notes.size)
    }

    @Test
    fun startupSettlesEscrowRowsFromWhatTheValidatorSaidAtReset() = runTest {
        val intoBox = journal.recordEscrow("op-into-box", 2000)
        val toFront = journal.recordEscrow("op-to-front", 5000)
        val unknown = journal.recordEscrow("op-unknown", 10000)
        val reset = SimulatedValidator(startupReport = StartupReport(clearedIntoCashbox = listOf(2000), clearedFromFront = listOf(5000)))

        val result = controller(reset).startUp().recovery

        assertEquals(1, result.creditedFromReset)
        assertEquals(1, result.voided)
        assertEquals(1, result.uncertain)
        assertEquals(NoteState.ACKED, journal.rows.getValue(intoBox.id).state)
        assertEquals(NoteState.VOID, journal.rows.getValue(toFront.id).state)
        assertEquals(NoteState.UNCERTAIN, journal.rows.getValue(unknown.id).state)
        assertEquals("ESCROW", api.exceptions.single().lastKnown)
        assertEquals(2000, api.paid)
    }

    @Test
    fun aJamWithANoteInEscrowMarksItUncertainAndTellsSupervisors() = runTest {
        validator.jamOnStack = true
        val (outcome, _) = startPaying()
        validator.insert(10000)
        runCurrent()
        validator.inject(ValidatorEvent.Jam)
        val fault = outcome.await() as CashOutcome.HardwareFault
        assertTrue(fault.noteUncertain)
        assertEquals(NoteState.UNCERTAIN, journal.rows.values.single().state)
        assertEquals(1, api.exceptions.size)
        assertEquals(0, api.paid)                      // never credited automatically
    }

    @Test
    fun aReinstalledKioskContinuesTheServerSequence() = runTest {
        api.serverLastSeq = 41
        val (outcome, _) = startPaying()
        validator.insert(5000)
        outcome.await()
        assertEquals(42L, api.notes.keys.single())
    }

    @Test
    fun aNoteHandedBackFromEscrowUsesNoSequenceNumber() = runTest {
        validator.jamOnStack = true
        val (outcome, _) = startPaying()
        validator.insert(5000)
        runCurrent()
        validator.returnNote()                         // the validator gives it back from escrow
        runCurrent()
        validator.jamOnStack = false
        validator.insert(2000)
        runCurrent()
        validator.insert(2000)
        outcome.await() as CashOutcome.Completed
        val returned = journal.rows.values.first()
        assertEquals(NoteState.VOID, returned.state)
        assertEquals(null, returned.deviceSeq)
        assertEquals(listOf(1L, 2L), api.notes.keys.toList())   // contiguous: no false seq_gap alert
    }

    @Test
    fun unattendedModeOnlyEnablesNotesUpToTheBalance() = runTest {
        api.attended = false
        val (outcome, session) = startPaying()
        assertEquals(setOf(1000L, 2000L), validator.allowed)
        session().cancel()
        outcome.await()
    }

    @Test
    fun nothingDueIsRefusedBeforeTheValidatorIsEnabled() = runTest {
        api.paid = 4000
        val c = controller()
        c.startUp()
        val outcome = c.payCash(api.visit()) as CashOutcome.Refused
        assertEquals("nothing_due", outcome.code)
        assertFalse(validator.enabled)
    }
}
