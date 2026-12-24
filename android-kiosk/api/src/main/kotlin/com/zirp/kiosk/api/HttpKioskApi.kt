package com.zirp.kiosk.api

import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.KSerializer
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import okhttp3.Call
import okhttp3.Callback
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ConnectionPool
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import java.io.IOException
import java.net.Proxy
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/**
 * [KioskApi] over HTTP. Signs in with the device credential on first use and
 * again once when a call answers 401 (token expired after 24 h, or the server
 * restarted). The credential is read through [credential] so it stays in
 * encrypted storage until needed.
 */
class HttpKioskApi(
    baseUrl: String,
    private val deviceId: String,
    private val credential: () -> String,
    private val client: OkHttpClient = defaultClient(),
) : KioskApi {

    private val base: HttpUrl = baseUrl.trim().toHttpUrl()
    @Volatile private var token: String? = null
    private val signInLock = Mutex()

    override suspend fun device(): DeviceInfo =
        get(url("kiosk/v1/device"), DeviceInfo.serializer())

    override suspend fun lookup(query: String): Visit =
        get(url("kiosk/v1/visits/lookup").newBuilder().addQueryParameter("q", query).build(), Visit.serializer())

    override suspend fun openOperation(operationId: String, visitId: Long): Operation =
        post(url("kiosk/v1/cash-operations"), encode(OpenOperationRequest.serializer(), OpenOperationRequest(operationId, visitId)), Operation.serializer())

    override suspend fun operation(operationId: String): Operation =
        get(url("kiosk/v1/cash-operations", operationId), Operation.serializer())

    override suspend fun reportNote(operationId: String, deviceSeq: Long, denomination: Long): NoteResult =
        post(url("kiosk/v1/cash-operations", operationId, "notes"), encode(NoteRequest.serializer(), NoteRequest(deviceSeq, denomination)), NoteResult.serializer())

    override suspend fun complete(operationId: String, reason: CompleteReason): CompleteResult =
        post(url("kiosk/v1/cash-operations", operationId, "complete"), encode(CompleteRequest.serializer(), CompleteRequest(reason.wire)), CompleteResult.serializer())

    override suspend fun receipt(operationId: String): Receipt =
        post(url("kiosk/v1/cash-operations", operationId, "receipt"), "{}", Receipt.serializer())

    override suspend fun reportException(report: CashExceptionReport): CashExceptionResult =
        post(url("kiosk/v1/cash-exceptions"), encode(CashExceptionReport.serializer(), report), CashExceptionResult.serializer())

    override suspend fun heartbeat(beat: Heartbeat): HeartbeatResult =
        post(url("kiosk/v1/heartbeat"), beat.toJson().toString(), HeartbeatResult.serializer())

    override suspend fun site(): SiteKiosk =
        get(url("kiosk/v1/site"), SiteKiosk.serializer())

    override suspend fun requestHelp(request: HelpRequest): HelpTicket =
        post(url("kiosk/v1/help"), encode(HelpRequest.serializer(), request), HelpTicket.serializer())

    override suspend fun helpStatus(id: String): HelpTicket =
        get(url("kiosk/v1/help", id), HelpTicket.serializer())

    override suspend fun cancelHelp(id: String): HelpTicket =
        post(url("kiosk/v1/help", id, "cancel"), "{}", HelpTicket.serializer())

    override suspend fun image(path: String): ByteArray {
        // Only this server's kiosk routes: the token must never go anywhere else.
        val clean = path.trim().trimStart('/')
        require(clean.startsWith("kiosk/v1/") && !clean.contains("..") && !clean.contains("://")) { "not a kiosk image path: $path" }
        val target = url(clean.substringBefore('?'))
        return authorizedRaw { Request.Builder().url(target).get() }.bytes
    }

    // -- plumbing -------------------------------------------------------------

    private fun url(path: String, vararg ids: String): HttpUrl {
        val builder = base.newBuilder()
        path.split('/').filter { it.isNotEmpty() }.forEach { builder.addPathSegment(it) }
        ids.forEach { builder.addPathSegment(it) }   // one encoded segment each, whatever they contain
        return builder.build()
    }

    private fun <T> encode(serializer: KSerializer<T>, value: T): String = KioskJson.encodeToString(serializer, value)

    private suspend fun <T> get(url: HttpUrl, serializer: KSerializer<T>): T =
        authorized(serializer) { Request.Builder().url(url).get() }

    private suspend fun <T> post(url: HttpUrl, json: String, serializer: KSerializer<T>): T =
        authorized(serializer) { Request.Builder().url(url).post(json.toRequestBody(JSON_MEDIA)) }

    private suspend fun <T> authorized(serializer: KSerializer<T>, build: () -> Request.Builder): T {
        val response = authorizedRaw(build)
        return KioskJson.decodeFromString(serializer, response.body.ifBlank { "{}" })
    }

    /** Sends with the bearer token, signing in again once on 401. Throws [ApiException] for non-2xx. */
    private suspend fun authorizedRaw(build: () -> Request.Builder): RawResponse {
        var current = token ?: signIn(stale = null)
        var response = send(build().header("Authorization", "Bearer $current").build())
        if (response.code == 401) {
            current = signIn(stale = current)
            response = send(build().header("Authorization", "Bearer $current").build())
        }
        if (response.code !in 200..299) throw errorFor(response.code, response.body)
        return response
    }

    private suspend fun signIn(stale: String?): String = signInLock.withLock {
        token?.let { if (it != stale) return it }      // another call already signed in again
        val secret = credential()
        val body = encode(AuthRequest.serializer(), AuthRequest(deviceId, secret))
        val response = send(Request.Builder().url(url("kiosk/auth")).post(body.toRequestBody(JSON_MEDIA)).build())
        if (response.code != 200) throw errorFor(response.code, response.body, secret)
        val fresh = KioskJson.decodeFromString(AuthResponse.serializer(), response.body).token
        token = fresh
        fresh
    }

    private class RawResponse(val code: Int, val bytes: ByteArray) {
        val body: String get() = String(bytes, Charsets.UTF_8)
    }

    /** Cancelling the coroutine cancels the HTTP call. */
    private suspend fun send(request: Request): RawResponse = suspendCancellableCoroutine { cont ->
        val call = client.newCall(request)
        cont.invokeOnCancellation { call.cancel() }
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                if (cont.isActive) cont.resumeWithException(e)
            }

            override fun onResponse(call: Call, response: Response) {
                val raw = try {
                    response.use { RawResponse(it.code, it.body?.bytes() ?: ByteArray(0)) }
                } catch (e: IOException) {
                    if (cont.isActive) cont.resumeWithException(e)
                    return
                }
                if (cont.isActive) cont.resume(raw)
            }
        })
    }

    companion object {
        private val JSON_MEDIA = "application/json; charset=utf-8".toMediaType()

        /**
         * The client for one Site Service: pinned TLS when a pin is enrolled, else the defaults
         * (https then needs a certificate Android itself trusts, for exactly that host name).
         */
        fun clientFor(baseUrl: String, pin: String): OkHttpClient {
            if (pin.isBlank()) return defaultClient()
            require(baseUrl.trim().startsWith("https://", ignoreCase = true)) { "a certificate pin needs an https:// server URL" }
            return PinnedTls.client(defaultClient(), pin)
        }

        /**
         * Short timeouts: the flow owns retries and decides when to stop and print
         * a credit slip. OkHttp must never repeat a request on its own. It talks to
         * the Site Service itself: no proxy and no redirect gets to see a request.
         */
        fun defaultClient(): OkHttpClient = OkHttpClient.Builder()
            .proxy(Proxy.NO_PROXY)
            .followRedirects(false)
            .followSslRedirects(false)
            .addNetworkInterceptor(LanOnly())
            .connectTimeout(5, TimeUnit.SECONDS)
            .readTimeout(10, TimeUnit.SECONDS)
            .writeTimeout(10, TimeUnit.SECONDS)
            .callTimeout(15, TimeUnit.SECONDS)
            .retryOnConnectionFailure(false)
            // uvicorn drops idle keep-alive connections after 5 s; reusing one fails with
            // "unexpected end of stream". Never keep a pooled connection that long.
            .connectionPool(ConnectionPool(2, 3, TimeUnit.SECONDS))
            .build()

        /**
         * Reads `{"detail": {"code": ..., "message": ...}}`, FastAPI's plain `detail`, or anything else.
         * [secret] is what was sent: a server may repeat it, and errors are shown and logged.
         */
        internal fun errorFor(status: Int, answer: String, secret: String = ""): ApiException {
            val body = if (secret.isEmpty()) answer else answer.replace(secret, "(hidden)")
            var code = "http_$status"
            var message = body.take(200).ifBlank { "HTTP $status" }
            runCatching {
                when (val detail = KioskJson.parseToJsonElement(body).jsonObject["detail"]) {
                    is JsonObject -> {
                        detail["code"]?.jsonPrimitive?.contentOrNull?.let { code = it }
                        detail["message"]?.jsonPrimitive?.contentOrNull?.let { message = it }
                    }
                    is JsonArray -> {
                        code = "invalid_request"
                        // Which field and why, never "input": that is what this kiosk sent.
                        message = detail.filterIsInstance<JsonObject>().joinToString("; ") { problem ->
                            val field = (problem["loc"] as? JsonArray)?.lastOrNull()?.jsonPrimitive?.contentOrNull ?: "request"
                            "$field: ${problem["msg"]?.jsonPrimitive?.contentOrNull ?: "not valid"}"
                        }.take(200)
                    }
                    is JsonPrimitive -> message = detail.content
                    null -> Unit
                }
            }
            return ApiException(status, code, message)
        }
    }
}

internal fun Heartbeat.toJson(): JsonObject = buildJsonObject {
    put("app_version", appVersion)
    put("journal_backlog", journalBacklog)
    values.forEach { (key, value) -> put(key, value) }
}
