package com.zirp.kiosk.api

/**
 * The Site Service as the kiosk sees it. Implementations throw
 * [java.io.IOException] when the Site Service cannot be reached and
 * [ApiException] when it answers with an error.
 */
interface KioskApi {
    suspend fun device(): DeviceInfo
    suspend fun lookup(query: String): Visit
    suspend fun openOperation(operationId: String, visitId: Long): Operation
    suspend fun operation(operationId: String): Operation
    suspend fun reportNote(operationId: String, deviceSeq: Long, denomination: Long): NoteResult
    suspend fun complete(operationId: String, reason: CompleteReason): CompleteResult
    suspend fun receipt(operationId: String): Receipt
    suspend fun reportException(report: CashExceptionReport): CashExceptionResult
    suspend fun heartbeat(beat: Heartbeat): HeartbeatResult

    /** JPEG bytes of a kiosk image path from a [Visit] (image_url, plate_image_url). */
    suspend fun image(path: String): ByteArray

    /** Voice, sounds and options set on the PC. Servers before 1.0.0-rc34 answer 404. */
    suspend fun site(): SiteKiosk = throw UnsupportedOperationException("site")

    /** A driver asks for the attendant. Servers before 1.0.0-rc19 answer 404. */
    suspend fun requestHelp(request: HelpRequest): HelpTicket = throw UnsupportedOperationException("help")
    suspend fun helpStatus(id: String): HelpTicket = throw UnsupportedOperationException("help")
    suspend fun cancelHelp(id: String): HelpTicket = throw UnsupportedOperationException("help")
}

/** An answer from the Site Service that is not a success. [code] is the server's machine-readable code. */
class ApiException(val status: Int, val code: String, message: String) : Exception(message) {
    /** Worth retrying with the same request: rate limit or a server-side outage (PostgreSQL down answers 503). */
    val isTransient: Boolean get() = status == 429 || status >= 500

    /** The device is not (or no longer) allowed in: revoked credential or disabled device. */
    val isAuthFailure: Boolean get() = status == 401 || status == 403
}
