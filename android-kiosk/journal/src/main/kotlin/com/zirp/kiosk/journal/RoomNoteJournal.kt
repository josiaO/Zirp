package com.zirp.kiosk.journal

import com.zirp.kiosk.flow.JournalEntry
import com.zirp.kiosk.flow.NoteJournal
import com.zirp.kiosk.flow.NoteState

/** The production [NoteJournal]: SQLite in WAL mode with synchronous=FULL. */
class RoomNoteJournal(database: JournalDatabase) : NoteJournal {
    private val dao = database.notes()

    override suspend fun lastSeq(): Long = dao.lastSeqOrNull() ?: 0L
    override suspend fun raiseSeqFloor(seq: Long) = dao.raiseFloor(seq)

    override suspend fun recordEscrow(operationId: String, denomination: Long): JournalEntry {
        val id = dao.insert(
            NoteRow(operationId = operationId, denomination = denomination, state = NoteState.ESCROW.name, createdAtDevice = System.currentTimeMillis()),
        )
        return load(id)
    }

    override suspend fun markStacked(id: Long): JournalEntry = dao.stack(id).toEntry()

    override suspend fun markState(id: Long, state: NoteState): JournalEntry {
        dao.setState(id, state.name)
        return load(id)
    }

    override suspend fun markAcked(id: Long, serverTxnId: Long): JournalEntry {
        dao.setAcked(id, serverTxnId)
        return load(id)
    }

    override suspend fun markUncertain(id: Long, lastKnown: String, detail: String, exceptionReported: Boolean): JournalEntry =
        dao.uncertain(id, lastKnown, detail, exceptionReported).toEntry()

    override suspend fun markExceptionReported(id: Long) = dao.setExceptionReported(id)
    override suspend fun inEscrow() = dao.inEscrow().map { it.toEntry() }
    override suspend fun unconfirmed() = dao.unconfirmed().map { it.toEntry() }
    override suspend fun uncertainUnreported() = dao.uncertainUnreported().map { it.toEntry() }
    override suspend fun forOperation(operationId: String) = dao.forOperation(operationId).map { it.toEntry() }
    override suspend fun backlog(): Int = dao.backlog()

    private suspend fun load(id: Long): JournalEntry = checkNotNull(dao.get(id)) { "journal row $id is missing" }.toEntry()

    private fun NoteRow.toEntry() = JournalEntry(
        id = id, operationId = operationId, denomination = denomination, state = NoteState.valueOf(state),
        deviceSeq = deviceSeq, serverTxnId = serverTxnId, lastKnown = lastKnown, detail = detail,
        exceptionReported = exceptionReported, createdAtDevice = createdAtDevice,
    )
}
