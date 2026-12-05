package com.zirp.kiosk.journal

import android.content.Context
import androidx.room.ColumnInfo
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Index
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.Transaction
import androidx.sqlite.db.SupportSQLiteDatabase

@Entity(
    tableName = "cash_notes",
    indices = [Index(value = ["device_seq"], unique = true), Index("state"), Index("operation_id")],
)
data class NoteRow(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    @ColumnInfo(name = "operation_id") val operationId: String,
    val denomination: Long,
    val state: String,
    @ColumnInfo(name = "device_seq") val deviceSeq: Long? = null,
    @ColumnInfo(name = "server_txn_id") val serverTxnId: Long? = null,
    @ColumnInfo(name = "last_known") val lastKnown: String? = null,
    val detail: String? = null,
    @ColumnInfo(name = "exception_reported") val exceptionReported: Boolean = false,
    @ColumnInfo(name = "created_at_device") val createdAtDevice: Long,
)

@Entity(tableName = "journal_meta")
data class MetaRow(@PrimaryKey val key: String, val value: Long)

@Dao
abstract class NoteDao {
    @Insert abstract suspend fun insert(row: NoteRow): Long
    @Query("SELECT * FROM cash_notes WHERE id = :id") abstract suspend fun get(id: Long): NoteRow?
    @Query("SELECT value FROM journal_meta WHERE `key` = 'last_seq'") abstract suspend fun lastSeqOrNull(): Long?
    @Insert(onConflict = OnConflictStrategy.REPLACE) abstract suspend fun putMeta(row: MetaRow)
    @Query("UPDATE cash_notes SET state = :state WHERE id = :id") abstract suspend fun setState(id: Long, state: String)
    @Query("UPDATE cash_notes SET device_seq = :seq WHERE id = :id") abstract suspend fun setSeq(id: Long, seq: Long)
    @Query("UPDATE cash_notes SET state = 'ACKED', server_txn_id = :txn WHERE id = :id") abstract suspend fun setAcked(id: Long, txn: Long)

    @Query("UPDATE cash_notes SET state = 'UNCERTAIN', last_known = :lastKnown, detail = :detail, exception_reported = :reported WHERE id = :id")
    abstract suspend fun setUncertain(id: Long, lastKnown: String, detail: String, reported: Boolean)

    @Query("UPDATE cash_notes SET exception_reported = 1 WHERE id = :id") abstract suspend fun setExceptionReported(id: Long)
    @Query("SELECT * FROM cash_notes WHERE state = 'ESCROW' ORDER BY id") abstract suspend fun inEscrow(): List<NoteRow>
    @Query("SELECT * FROM cash_notes WHERE state IN ('STACKED', 'REPORTED') ORDER BY device_seq") abstract suspend fun unconfirmed(): List<NoteRow>
    @Query("SELECT * FROM cash_notes WHERE state = 'UNCERTAIN' AND exception_reported = 0 ORDER BY id") abstract suspend fun uncertainUnreported(): List<NoteRow>
    @Query("SELECT * FROM cash_notes WHERE operation_id = :operationId ORDER BY id") abstract suspend fun forOperation(operationId: String): List<NoteRow>

    @Query("SELECT COUNT(*) FROM cash_notes WHERE state IN ('STACKED', 'REPORTED') OR (state = 'UNCERTAIN' AND exception_reported = 0)")
    abstract suspend fun backlog(): Int

    /** Give the row the next device sequence number unless it already has one. One transaction. */
    @Transaction
    open suspend fun assignSeq(id: Long) {
        val row = checkNotNull(get(id)) { "journal row $id is missing" }
        if (row.deviceSeq != null) return
        val next = (lastSeqOrNull() ?: 0L) + 1
        putMeta(MetaRow(LAST_SEQ, next))
        setSeq(id, next)
    }

    @Transaction
    open suspend fun stack(id: Long): NoteRow {
        assignSeq(id)
        setState(id, "STACKED")
        return checkNotNull(get(id))
    }

    @Transaction
    open suspend fun uncertain(id: Long, lastKnown: String, detail: String, reported: Boolean): NoteRow {
        assignSeq(id)
        setUncertain(id, lastKnown, detail, reported)
        return checkNotNull(get(id))
    }

    @Transaction
    open suspend fun raiseFloor(seq: Long) {
        if (seq > (lastSeqOrNull() ?: 0L)) putMeta(MetaRow(LAST_SEQ, seq))
    }

    companion object {
        const val LAST_SEQ = "last_seq"
    }
}

@Database(entities = [NoteRow::class, MetaRow::class], version = 1, exportSchema = true)
abstract class JournalDatabase : RoomDatabase() {
    abstract fun notes(): NoteDao

    companion object {
        fun open(context: Context, name: String = "cash-journal.db"): JournalDatabase =
            Room.databaseBuilder(context.applicationContext, JournalDatabase::class.java, name)
                .setJournalMode(JournalMode.WRITE_AHEAD_LOGGING)
                .addCallback(object : Callback() {
                    override fun onOpen(db: SupportSQLiteDatabase) {
                        // Every committed journal write must survive a power cut (architecture doc).
                        // A cursor runs the statement only when it is read, hence moveToFirst().
                        db.query("PRAGMA synchronous = FULL").use { it.moveToFirst() }
                    }
                })
                .build()
    }
}
