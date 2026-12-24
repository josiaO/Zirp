package com.zirp.kiosk.api

import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/**
 * Wire models for the Site Service kiosk routes. The shapes are defined in
 * docs/architecture/payment-api-contracts.md. Money is integer TZS. Times stay
 * ISO-8601 strings: the kiosk clock is never trusted for anything recorded.
 */
@OptIn(ExperimentalSerializationApi::class)
val KioskJson: Json = Json {
    ignoreUnknownKeys = true      // the server may add fields; old kiosks keep working
    coerceInputValues = true      // a null for a field with a default takes the default
    encodeDefaults = true
}

@Serializable
data class AuthRequest(
    @SerialName("device_id") val deviceId: String,
    val credential: String,
) {
    override fun toString() = "AuthRequest($deviceId)"      // never the credential: objects end up in logs
}

@Serializable
data class AuthResponse(val token: String) {
    override fun toString() = "AuthResponse"
}

@Serializable
data class DeviceInfo(
    @SerialName("device_id") val deviceId: String,
    val name: String = "",
    val kind: String = "",
    val attended: Boolean = true,
    @SerialName("last_note_seq") val lastNoteSeq: Long = 0,
    val denominations: List<Long> = emptyList(),
    val currency: String = "TZS",
    /** Site name for the kiosk header; blank on servers that predate it. */
    @SerialName("site_name") val siteName: String = "",
    /** The site's default driver language, "en" or "sw". */
    val language: String = "en",
)

@Serializable
data class Visit(
    @SerialName("visit_id") val visitId: Long,
    val plate: String = "",
    @SerialName("image_url") val imageUrl: String? = null,
    @SerialName("plate_image_url") val plateImageUrl: String? = null,
    @SerialName("entry_time") val entryTime: String? = null,
    @SerialName("duration_seconds") val durationSeconds: Long? = null,
    @SerialName("amount_due") val amountDue: Long = 0,
    @SerialName("amount_paid") val amountPaid: Long = 0,
    val remaining: Long = 0,
    val currency: String = "TZS",
    val status: String = "",
    @SerialName("cash_allowed") val cashAllowed: Boolean = false,
    @SerialName("open_operation_id") val openOperationId: String? = null,
)

@Serializable
data class OpenOperationRequest(
    @SerialName("operation_id") val operationId: String,
    @SerialName("visit_id") val visitId: Long,
)

@Serializable
data class Operation(
    @SerialName("operation_id") val operationId: String,
    @SerialName("intent_id") val intentId: Long = 0,
    @SerialName("visit_id") val visitId: Long = 0,
    val status: String = "",
    val remaining: Long = 0,
    val currency: String = "TZS",
    val attended: Boolean = true,
    @SerialName("allowed_denominations") val allowedDenominations: List<Long> = emptyList(),
    @SerialName("expires_at") val expiresAt: String? = null,
    val notes: Int = 0,
    @SerialName("total_inserted") val totalInserted: Long = 0,
    val credited: Long = 0,
    @SerialName("change_due") val changeDue: Long = 0,
    @SerialName("visit_status") val visitStatus: String? = null,
)

@Serializable
data class NoteRequest(
    @SerialName("device_seq") val deviceSeq: Long,
    val denomination: Long,
)

@Serializable
data class NoteResult(
    @SerialName("transaction_id") val transactionId: Long,
    val duplicate: Boolean = false,
    @SerialName("device_seq") val deviceSeq: Long = 0,
    @SerialName("note_value") val noteValue: Long = 0,
    val credited: Long = 0,
    @SerialName("change_due") val changeDue: Long = 0,
    val remaining: Long = 0,
    @SerialName("visit_status") val visitStatus: String? = null,
)

enum class CompleteReason(val wire: String) {
    SETTLED("settled"),
    DRIVER_CANCELLED("driver_cancelled"),
    TIMEOUT("timeout"),
}

@Serializable
data class CompleteRequest(val reason: String)

@Serializable
data class Receipt(
    val kind: String = "",
    val lines: List<String> = emptyList(),
    @SerialName("change_due") val changeDue: Long = 0,
    val remaining: Long = 0,
)

@Serializable
data class CompleteResult(
    @SerialName("operation_id") val operationId: String = "",
    val status: String = "",
    val remaining: Long = 0,
    @SerialName("total_inserted") val totalInserted: Long = 0,
    val credited: Long = 0,
    @SerialName("change_due") val changeDue: Long = 0,
    val receipt: Receipt? = null,
)

@Serializable
data class CashExceptionReport(
    @SerialName("operation_id") val operationId: String?,
    @SerialName("device_seq") val deviceSeq: Long?,
    @SerialName("last_known") val lastKnown: String,
    val denomination: Long?,
    val detail: String,
)

@Serializable
data class CashExceptionResult(
    @SerialName("exception_id") val exceptionId: Long,
    val status: String = "",
)

/** Flat health values for `POST /kiosk/v1/heartbeat` (the server keeps at most 30 keys). */
data class Heartbeat(
    val appVersion: String,
    val values: Map<String, String> = emptyMap(),
    val journalBacklog: Int = 0,
)

@Serializable
data class HeartbeatResult(
    val ok: Boolean = false,
    val disabled: Boolean = false,
    @SerialName("server_time") val serverTime: String? = null,
    val attended: Boolean? = null,
    /** Changes when Settings → Kiosks on the PC changes; null from older servers. */
    @SerialName("site_version") val siteVersion: String? = null,
)

/** A driver pressed Help. Photo and voice are base64; the server checks their sizes. */
@Serializable
data class HelpRequest(
    /** help, payment, ticket, note_stuck, receipt, other */
    val reason: String = "help",
    val message: String = "",
    val plate: String = "",
    @SerialName("visit_id") val visitId: Long? = null,
    @SerialName("operation_id") val operationId: String = "",
    val screen: String = "",
    val language: String = "",
    @SerialName("photo_jpeg") val photoJpeg: String? = null,
    val audio: String? = null,
)

/** The kiosk's view of its own help call. [status]: open, coming, resolved, cancelled. */
@Serializable
data class HelpTicket(
    val id: String,
    val status: String = "open",
    val reply: String = "",
    @SerialName("answered_by") val answeredBy: String = "",
)
