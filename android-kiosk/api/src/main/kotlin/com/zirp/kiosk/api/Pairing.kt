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
import java.io.IOException
import java.security.SecureRandom
import javax.net.ssl.SSLException

/**
 * Pairing by approval: the kiosk asks the Site Service to be enrolled, someone
 * approves it in the desktop app (Users → Kiosk devices) after checking the
 * 4-digit number on both screens, and the kiosk collects its device id and
 * credential. The address is typed, or scanned from the PC ([SetupCode]). A scanned
 * code brings the server's certificate [pin]: the first message is already encrypted
 * and goes to that server only. For a typed address [startAny] asks the server for
 * its pin first, so that no secret crosses the network in plain text either.
 */
class KioskPairing(serverAddress: String, pin: String = "") {
    val baseUrl: String = ServerAddress.normalize(serverAddress)
    /** Only an https address has a certificate to check. */
    private val pin: String = if (baseUrl.startsWith("https://")) pin.trim() else ""
    private val client: OkHttpClient = HttpKioskApi.clientFor(baseUrl, this.pin)
    private val base: HttpUrl = baseUrl.toHttpUrl()

    /** Only this kiosk knows it; the server keeps a hash and answers polls only with it. */
    val secret: String = newSecret()

    suspend fun start(name: String, appVersion: String): PairingStart {
        val body = KioskJson.encodeToString(PairingRequestBody.serializer(), PairingRequestBody(name, secret, appVersion))
        val request = Request.Builder().url(url("kiosk/v1/pairing")).post(body.toRequestBody(JSON)).build()
        return KioskJson.decodeFromString(PairingStart.serializer(), call(request, secret))
    }

    suspend fun poll(requestId: String): PairingStatus {
        val request = Request.Builder().url(url("kiosk/v1/pairing", requestId)).header("X-Pairing-Secret", secret).get().build()
        return KioskJson.decodeFromString(PairingStatus.serializer(), call(request, secret))
    }

    /** The server's encrypted port for kiosks, asked over the plain one; null when the site switched it off or is older. */
    private suspend fun encryption(): PairingTls? = try {
        KioskJson.decodeFromString(ServerInfo.serializer(), call(Request.Builder().url(url("kiosk/v1/pairing/server")).get().build())).tls
    } catch (e: ApiException) {
        if (e.status == 404) null else throw e
    }

    /** Where the kiosk talks after pairing: the same address, or https on the TLS port when the server has kiosk TLS on. */
    fun serverUrlFor(status: PairingStatus): String {
        val tls = status.tls ?: return baseUrl
        return base.newBuilder().scheme("https").port(tls.port).build().toString().trimEnd('/')
    }

    /** The certificate pin to keep after pairing: the server's own word, else the one it was reached with. */
    fun pinFor(status: PairingStatus): String = status.tls?.pin ?: pin

    private fun url(path: String, vararg ids: String): HttpUrl {
        val builder = base.newBuilder()
        path.split('/').filter { it.isNotEmpty() }.forEach { builder.addPathSegment(it) }
        ids.forEach { builder.addPathSegment(it) }
        return builder.build()
    }

    private suspend fun call(request: Request, sent: String = ""): String = withContext(Dispatchers.IO) {
        client.newCall(request).execute().use { response ->
            val body = response.body?.string() ?: ""
            if (!response.isSuccessful) throw HttpKioskApi.errorFor(response.code, body, sent)
            body
        }
    }

    companion object {
        private val JSON = "application/json; charset=utf-8".toMediaType()

        /**
         * Asks the first of [addresses] that answers. They are the same PC on different networks,
         * and the kiosk is usually on only one of them. When none does, the most telling reason
         * is thrown: an answer, then a wrong certificate, then no connection.
         */
        suspend fun startAny(addresses: List<String>, pin: String, name: String, appVersion: String): Pair<KioskPairing, PairingStart> {
            require(addresses.isNotEmpty()) { "no address" }
            var reason: Exception? = null
            for (address in addresses) {
                var pairing = KioskPairing(address, pin)
                try {
                    if (pairing.baseUrl.startsWith("http://")) pairing.encryption()?.let { tls ->
                        pairing = KioskPairing(pairing.base.newBuilder().scheme("https").port(tls.port).build().toString(), tls.pin)
                    }
                    val start = try {
                        pairing.start(name, appVersion)
                    } catch (e: IOException) {
                        if (e is SSLException || pairing.baseUrl == ServerAddress.normalize(address)) throw e
                        throw SecurePortClosed(pairing.base.port, e)
                    }
                    return pairing to start
                } catch (e: ApiException) {
                    if (reason !is ApiException) reason = e
                } catch (e: IOException) {
                    if (reason == null || (e is SSLException && reason !is ApiException)) reason = e
                }
            }
            throw reason!!
        }

        private fun newSecret(): String {
            // Hex, not java.util.Base64: that class only exists from Android 8, and kiosk boards run 7.1.
            val bytes = ByteArray(32).also { SecureRandom().nextBytes(it) }
            return bytes.joinToString("") { "%02x".format(it.toInt() and 0xff) }
        }
    }
}

/** The server answers on its plain port and has kiosk encryption on, but its secure port cannot be reached. */
class SecurePortClosed(val port: Int, cause: IOException) : IOException("the secure kiosk port $port does not answer", cause)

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
internal data class ServerInfo(val tls: PairingTls? = null)

@Serializable
internal data class PairingRequestBody(
    val name: String,
    val secret: String,
    @SerialName("app_version") val appVersion: String,
) {
    override fun toString() = "PairingRequestBody($name, $appVersion)"      // never the secret
}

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
) {
    override fun toString() = "PairingStatus($status, $deviceId, $name)"    // never the credential
}
