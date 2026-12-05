package com.zirp.kiosk.api

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.security.SecureRandom

/**
 * Pairing by approval: the kiosk asks the Site Service to be enrolled, someone
 * approves it in the desktop app (Users → Kiosk devices) after checking the
 * 4-digit number on both screens, and the kiosk collects its device id and
 * credential. Nothing to scan, paste or type apart from the server address.
 */
class KioskPairing(serverAddress: String, private val client: OkHttpClient = HttpKioskApi.defaultClient()) {
    val baseUrl: String = ServerAddress.normalize(serverAddress)
    private val base: HttpUrl = baseUrl.toHttpUrl()

    /** Only this kiosk knows it; the server keeps a hash and answers polls only with it. */
    val secret: String = newSecret()

    suspend fun start(name: String, appVersion: String): PairingStart {
        val body = KioskJson.encodeToString(PairingRequestBody.serializer(), PairingRequestBody(name, secret, appVersion))
        val request = Request.Builder().url(url("kiosk/v1/pairing")).post(body.toRequestBody(JSON)).build()
        return KioskJson.decodeFromString(PairingStart.serializer(), call(request))
    }

    suspend fun poll(requestId: String): PairingStatus {
        val request = Request.Builder().url(url("kiosk/v1/pairing", requestId)).header("X-Pairing-Secret", secret).get().build()
        return KioskJson.decodeFromString(PairingStatus.serializer(), call(request))
    }

    /** Where the kiosk talks after pairing: the same address, or https on the TLS port when the server has kiosk TLS on. */
    fun serverUrlFor(status: PairingStatus): String {
        val tls = status.tls ?: return baseUrl
        return base.newBuilder().scheme("https").port(tls.port).build().toString().trimEnd('/')
    }

    private fun url(path: String, vararg ids: String): HttpUrl {
        val builder = base.newBuilder()
        path.split('/').filter { it.isNotEmpty() }.forEach { builder.addPathSegment(it) }
        ids.forEach { builder.addPathSegment(it) }
        return builder.build()
    }

    private suspend fun call(request: Request): String = withContext(Dispatchers.IO) {
        client.newCall(request).execute().use { response ->
            val body = response.body?.string() ?: ""
            if (!response.isSuccessful) throw HttpKioskApi.errorFor(response.code, body)
            body
        }
    }

    private companion object {
        val JSON = "application/json; charset=utf-8".toMediaType()

        fun newSecret(): String {
            // Hex, not java.util.Base64: that class only exists from Android 8, and kiosk boards run 7.1.
            val bytes = ByteArray(32).also { SecureRandom().nextBytes(it) }
            return bytes.joinToString("") { "%02x".format(it.toInt() and 0xff) }
        }
    }
}

/** What an attendant types: "192.168.1.10", "192.168.1.10:9000", "zirp-pc" or a full URL. */
object ServerAddress {
    const val DEFAULT_PORT = 8760

    fun normalize(input: String): String {
        val trimmed = input.trim()
        val text = trimmed.trimEnd('/')
        require(text.isNotEmpty() && !trimmed.endsWith("://")) { "Type the Zirp PC's address, for example 192.168.1.10" }
        val withScheme = if (text.contains("://")) text else "http://$text"
        val url = runCatching { withScheme.toHttpUrl() }.getOrElse { throw IllegalArgumentException("Not an address: $input") }
        val explicitPort = Regex("^[a-zA-Z]+://[^/]*:\\d+").containsMatchIn(withScheme)
        val port = if (explicitPort) url.port else if (url.scheme == "https") url.port else DEFAULT_PORT
        return url.newBuilder().port(port).encodedPath("/").build().toString().trimEnd('/')
    }
}

@Serializable
internal data class PairingRequestBody(
    val name: String,
    val secret: String,
    @SerialName("app_version") val appVersion: String,
)

@Serializable
data class PairingStart(
    @SerialName("request_id") val requestId: String,
    val code: String,
    @SerialName("expires_in") val expiresIn: Int = 900,
)

@Serializable
data class PairingTls(val port: Int, val pin: String)

@Serializable
data class PairingStatus(
    /** pending, approved, rejected, expired, collected */
    val status: String,
    val code: String = "",
    @SerialName("device_id") val deviceId: String = "",
    val credential: String = "",
    val name: String = "",
    val tls: PairingTls? = null,
)
