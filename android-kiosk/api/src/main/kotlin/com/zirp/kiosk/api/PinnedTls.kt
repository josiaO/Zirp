package com.zirp.kiosk.api

import okhttp3.OkHttpClient
import okio.ByteString.Companion.decodeBase64
import okio.ByteString.Companion.toByteString
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.SSLContext
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

/**
 * TLS to a Site Service with a self-signed certificate: trust exactly the
 * server key whose SHA-256 pin was enrolled ("sha256/<base64 of the
 * SubjectPublicKeyInfo hash>", the same form OkHttp's CertificatePinner uses),
 * and nothing else. The host name is not checked: the pin already names the
 * one server, and LAN servers are reached by IP. Nor are the certificate's dates:
 * a board without a clock battery or internet may wake up in 1970 after a power
 * cut, and must still reach its server.
 */
object PinnedTls {
    private const val PREFIX = "sha256/"

    fun normalize(pin: String): String {
        val p = pin.trim()
        val body = if (p.startsWith(PREFIX)) p.removePrefix(PREFIX) else p
        val bytes = body.decodeBase64() ?: throw IllegalArgumentException("certificate pin is not base64: $pin")
        require(bytes.size == 32) { "certificate pin must be a SHA-256 hash (32 bytes), got ${bytes.size}" }
        return PREFIX + bytes.base64()
    }

    fun pinOf(certificate: X509Certificate): String =
        PREFIX + certificate.publicKey.encoded.toByteString().sha256().base64()

    class PinTrustManager(pin: String) : X509TrustManager {
        private val expected = normalize(pin)

        override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
            val leaf = chain?.firstOrNull() ?: throw CertificateException("server sent no certificate")
            val actual = pinOf(leaf)
            if (actual != expected) throw CertificateException("server certificate pin $actual does not match the enrolled pin")
        }

        override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) =
            throw CertificateException("client certificates are not used")

        override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
    }

    /** [base] with TLS limited to the pinned server key. */
    fun client(base: OkHttpClient, pin: String): OkHttpClient {
        val trust = PinTrustManager(pin)
        val context = SSLContext.getInstance("TLS").apply { init(null, arrayOf<TrustManager>(trust), null) }
        return base.newBuilder()
            .sslSocketFactory(context.socketFactory, trust)
            .hostnameVerifier { _, _ -> true }
            .build()
    }
}
