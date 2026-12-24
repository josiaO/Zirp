package com.zirp.kiosk.api

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/**
 * The QR the desktop shows under Users → Kiosk devices: where the Zirp PC is, and, when the
 * site encrypts kiosk traffic, the pin of its certificate. It holds no secret: after scanning
 * it the kiosk asks to join as usual, and someone approves it on the PC.
 */
class SetupCode private constructor(
    /** Addresses of the same PC, best first (a PC can be on several networks). */
    val servers: List<String>,
    /** "sha256/<base64>" when the addresses are https, else blank. */
    val pin: String,
) {
    /** Not a Zirp setup code, or one this app must not use. [message] is for the attendant. */
    class Refused(message: String) : IllegalArgumentException(message)

    @Serializable
    private data class Payload(
        @SerialName("zirp_kiosk") val version: Int,
        val servers: List<String> = emptyList(),
        @SerialName("server_pin") val pin: String = "",
    )

    companion object {
        private const val VERSION = 1

        /** A scanner in keyboard mode types the code: true while [text] can still become one. */
        fun looksLikeOne(text: String): Boolean = text.trimStart().startsWith("{")

        fun parse(text: String): SetupCode {
            val payload = runCatching { KioskJson.decodeFromString(Payload.serializer(), text.trim()) }.getOrNull()
                ?: throw Refused("That is not the kiosk setup code. On the Zirp PC open Users → Kiosk devices → Show setup code.")
            if (payload.version != VERSION) throw Refused("This code is from a newer Zirp. Update the kiosk app first.")
            val urls = payload.servers.map { it.toHttpUrlOrNull() }
            if (urls.isEmpty() || urls.any { it == null }) throw Refused("This setup code has no usable address. Show it again on the Zirp PC.")
            val secure = urls.all { it!!.isHttps }
            // Never half: a pin with a plain address, or https nobody can check, would only look safe.
            if (secure != payload.pin.isNotEmpty() || (!secure && urls.any { it!!.isHttps })) {
                throw Refused("This setup code mixes encrypted and plain addresses. Show it again on the Zirp PC.")
            }
            val pin = if (secure) {
                runCatching { PinnedTls.normalize(payload.pin) }.getOrElse { throw Refused("The certificate pin in this code is damaged. Scan it again.") }
            } else {
                ""
            }
            return SetupCode(payload.servers.map(ServerAddress::normalize).distinct(), pin)
        }
    }
}
