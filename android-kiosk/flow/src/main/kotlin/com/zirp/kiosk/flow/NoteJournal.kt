package com.zirp.kiosk.flow

/**
 * The kiosk's durable record of every note (architecture doc, "The local cash
 * journal"). Every method returns only after the write is on disk.
 *
 * Sequence numbers: a note gets its device sequence number when it is stacked
 * (or when it is declared uncertain), never in escrow. A note handed back from
 * escrow therefore uses no number, and the server never sees a false gap.
 */
interface NoteJournal {
    /** Highest device sequence number ever assigned here. */
    suspend fun lastSeq(): Long

    /** After a reinstall, continue the server's count. Never lowers the counter. */
    suspend fun raiseSeqFloor(seq: Long)

    /** A validated note is held in escrow (no sequence number yet). */
    suspend fun recordEscrow(operationId: String, denomination: Long): JournalEntry

    /** The note is in the cash box: assign the next sequence number (if it has none) and mark STACKED, atomically. */
    suspend fun markStacked(id: Long): JournalEntry

    /** REPORTED (request sent) or VOID (handed back). */
    suspend fun markState(id: Long, state: NoteState): JournalEntry

    suspend fun markAcked(id: Long, serverTxnId: Long): JournalEntry

    /** A note the kiosk cannot vouch for. Assigns a sequence number if it has none. */
    suspend fun markUncertain(id: Long, lastKnown: String, detail: String, exceptionReported: Boolean): JournalEntry

    suspend fun markExceptionReported(id: Long)

    suspend fun inEscrow(): List<JournalEntry>

    /** STACKED or REPORTED: in the cash box, not yet confirmed by the server. Oldest first. */
    suspend fun unconfirmed(): List<JournalEntry>

    /** UNCERTAIN rows the supervisors have not been told about yet. */
    suspend fun uncertainUnreported(): List<JournalEntry>

    suspend fun forOperation(operationId: String): List<JournalEntry>

    /** unconfirmed + uncertain-unreported, for the heartbeat. */
    suspend fun backlog(): Int
}

enum class NoteState { ESCROW, STACKED, REPORTED, ACKED, UNCERTAIN, VOID }

data class JournalEntry(
    val id: Long,
    val operationId: String,
    val denomination: Long,
    val state: NoteState,
    val deviceSeq: Long? = null,
    val serverTxnId: Long? = null,
    val lastKnown: String? = null,
    val detail: String? = null,
    val exceptionReported: Boolean = false,
    /** Diagnostic only: the kiosk clock is never trusted. */
    val createdAtDevice: Long = 0,
)
