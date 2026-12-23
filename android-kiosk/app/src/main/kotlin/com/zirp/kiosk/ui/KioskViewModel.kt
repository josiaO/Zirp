package com.zirp.kiosk.ui

import android.app.Application
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.SystemClock
import android.util.Log
import androidx.annotation.StringRes
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.zirp.kiosk.AutoCloseableScanner
import com.zirp.kiosk.BuildConfig
import com.zirp.kiosk.KioskRuntime
import com.zirp.kiosk.R
import com.zirp.kiosk.TAG
import com.zirp.kiosk.api.ApiException
import com.zirp.kiosk.api.HelpRequest
import com.zirp.kiosk.api.HelpTicket
import com.zirp.kiosk.api.Visit
import com.zirp.kiosk.audio.Prompt
import com.zirp.kiosk.audio.Sound
import com.zirp.kiosk.config.KioskLook
import com.zirp.kiosk.config.UsageMode
import com.zirp.kiosk.container
import com.zirp.kiosk.help.VoiceRecorder
import com.zirp.kiosk.flow.CashOutcome
import com.zirp.kiosk.flow.CashSession
import com.zirp.kiosk.flow.CashState
import com.zirp.kiosk.hal.PrintResult
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.util.Locale

/** A string resource with at most one argument, so screens are rendered in the driver's language. */
data class Text(@StringRes val id: Int, val arg: String? = null)

sealed interface Screen {
    /** [error] is the last start-up failure (shown to the attendant), null on the first try. */
    data class Starting(val attempt: Int, val error: String? = null) : Screen
    data object Idle : Screen
    data object LookingUp : Screen
    data class VisitFound(val visit: Visit) : Screen
    data class Paying(val visit: Visit, val state: CashState) : Screen
    data class Finished(val outcome: CashOutcome, val notice: Text? = null) : Screen
    /** [detail] is server text (English) shown under [body] when there is no better wording. */
    data class Message(val title: Text, val body: Text?, val detail: String? = null) : Screen
}

/** The Help overlay, on top of whatever screen the driver is on. */
sealed interface HelpState {
    data object Hidden : HelpState
    /** Open: call now, or record a message first. */
    data object Asking : HelpState
    data class Recording(val secondsLeft: Int, val level: Float) : HelpState
    data object Sending : HelpState
    /** [ticket] status: open, coming, resolved, cancelled. */
    data class Sent(val ticket: HelpTicket) : HelpState
    /** Could not reach the Zirp PC, or it cannot take help calls. */
    data class Failed(val text: Text) : HelpState
}

/**
 * Drives the screens. The cash operation itself runs in the application scope
 * (see AppContainer.scope), so leaving this screen never abandons notes.
 */
class KioskViewModel(app: Application) : AndroidViewModel(app) {
    private val container = app.container

    private val _screen = MutableStateFlow<Screen>(Screen.Starting(1))
    val screen: StateFlow<Screen> = _screen.asStateFlow()

    private val _status = MutableStateFlow("")
    val status: StateFlow<String> = _status.asStateFlow()

    /** Entry photo and plate crop of the visit on screen; either may be missing. */
    data class VisitImages(val visitId: Long, val photo: Bitmap?, val plate: Bitmap?)

    /** "en" or "sw". Each new driver starts in [defaultLanguage]. */
    private val _language = MutableStateFlow("en")
    val language: StateFlow<String> = _language.asStateFlow()
    private var defaultLanguage = "en"

    /** Site name from the server, for the header; blank until signed in. */
    private val _siteName = MutableStateFlow("")
    val siteName: StateFlow<String> = _siteName.asStateFlow()

    /** SystemClock.elapsedRealtime() at which the screen goes back to idle, or null. */
    private val _idleAt = MutableStateFlow<Long?>(null)
    val idleAt: StateFlow<Long?> = _idleAt.asStateFlow()
    private var idleDelay = 0L

    private val _images = MutableStateFlow<VisitImages?>(null)
    val images: StateFlow<VisitImages?> = _images.asStateFlow()
    private var imageJob: Job? = null

    @Volatile
    var runtime: KioskRuntime? = null
        private set

    private var startedGeneration = -1
    private var startJob: Job? = null
    private var backgroundJob: Job? = null
    private var returnToIdle: Job? = null
    private var session: CashSession? = null

    val isPaying: Boolean get() = _screen.value is Screen.Paying

    private val _help = MutableStateFlow<HelpState>(HelpState.Hidden)
    val help: StateFlow<HelpState> = _help.asStateFlow()
    private var helpJob: Job? = null
    private val recorder = VoiceRecorder(app)
    private var lastGreeting = 0L

    private val audio get() = container.audio

    /** The configuration in use (setup's, until the kiosk has started). */
    val config get() = runtime?.config ?: container.effectiveConfig()

    /** Starts the kiosk, or restarts it if setup changed since. Never interrupts a payment. */
    fun startIfNeeded() {
        if (startedGeneration == container.generation && startJob != null) return
        if (isPaying) return
        startedGeneration = container.generation
        startJob?.cancel()
        backgroundJob?.cancel()
        runtime = null
        startJob = viewModelScope.launch { startLoop() }
    }

    private suspend fun startLoop() {
        var attempt = 0
        while (true) {
            attempt++
            if (attempt == 1) _screen.value = Screen.Starting(1)
            try {
                val rt = withContext(Dispatchers.IO) { container.runtime() }
                val startup = rt.controller.startUp()
                runtime = rt
                defaultLanguage = languageOrNull(rt.config.language) ?: languageOrNull(startup.device.language) ?: "en"
                _language.value = defaultLanguage
                _siteName.value = startup.device.siteName.trim()
                val r = startup.recovery
                Log.i(TAG, "started as ${startup.device.deviceId}: $r")
                container.audio.apply(rt.config)
                baseStatus = "${startup.device.deviceId} · ${rt.config.hardwareSummary}" +
                    if (r.pending > 0 || r.uncertain > 0) " · backlog ${r.pending}, uncertain ${r.uncertain}" else ""
                showStatus(rt)
                _screen.value = Screen.Idle
                backgroundJob = viewModelScope.launch {
                    rt.scanner?.let { s -> launch { s.scans.collect { identify(it) } } }
                    // A scanner that is not reading says why on the status line, instead of silence.
                    if (rt.scanner != null) launch {
                        while (isActive) {
                            delay(2_000)
                            showStatus(rt)
                        }
                    }
                    backgroundLoop(rt)
                }
                return
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "start-up failed", e)
                withContext(Dispatchers.IO) { container.discard() }
                _screen.value = Screen.Starting(attempt + 1, e.message ?: e.javaClass.simpleName)
                delay(5_000)
            }
        }
    }

    private var baseStatus = ""

    private fun showStatus(rt: KioskRuntime) {
        val scanner = (rt.scanner as? AutoCloseableScanner)?.state?.takeIf { !it.startsWith("reading") }
        _status.value = if (scanner == null) baseStatus else "$baseStatus · scanner: $scanner"
    }

    /** Heartbeat and backlog retry every 30 s (architecture doc). */
    private suspend fun backgroundLoop(rt: KioskRuntime) {
        while (viewModelScope.isActive) {
            delay(30_000)
            if (applySiteOptions()) return
            val parts = mutableListOf<String>()
            try {
                val backlog = rt.controller.retryBacklog()
                if (backlog.pending > 0 || backlog.uncertain > 0) parts += "backlog ${backlog.pending}, uncertain ${backlog.uncertain}"
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "backlog retry failed", e)
                parts += "backlog retry failed"
            }
            var siteVersion: String? = null
            try {
                siteVersion = rt.controller.heartbeat(BuildConfig.VERSION_NAME, mapOf(
                    "site_version" to container.site.version,
                    "usage" to rt.config.usage.name, "note_reader" to rt.config.validator.name,
                    "printer_type" to rt.config.printer.name, "scanner" to rt.config.scanner.name,
                )).siteVersion
                parts += "online"
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "heartbeat failed", e)
                parts += "offline"
            }
            baseStatus = (listOf(rt.controller.device?.deviceId ?: "?", "validator ${rt.controller.validator.status.name.lowercase()}") + parts)
                .joinToString(" · ")
            showStatus(rt)
            if (siteVersion != null && siteVersion != container.site.version && collectSite(rt)) return
        }
    }

    /**
     * Voice, sounds or options changed on the PC. Only between drivers. Returns true
     * when the options changed and the kiosk is starting again with them.
     */
    private suspend fun collectSite(rt: KioskRuntime): Boolean {
        if (!betweenDrivers) return false
        val changed = try {
            withContext(Dispatchers.IO) { container.syncSite(rt.api) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.w(TAG, "voice and options from the PC not collected; trying again later", e)
            return false
        }
        Log.i(TAG, "voice and options from the PC: ${container.site.files.size} file(s), version ${container.site.version}")
        optionsWaiting = optionsWaiting || changed
        return applySiteOptions()
    }

    /** New options are in [AppContainer.site] but the kiosk still runs with the old ones. */
    private var optionsWaiting = false
    private val betweenDrivers get() = _screen.value is Screen.Idle && _help.value == HelpState.Hidden

    private fun applySiteOptions(): Boolean {
        if (!optionsWaiting || !betweenDrivers) return false     // a driver came while collecting
        optionsWaiting = false
        // Not Idle from here on, so no ticket is looked up while the hardware closes.
        _screen.value = Screen.Starting(1)
        KioskLook.apply(container.site.options.look)
        container.reload()
        startIfNeeded()
        return true
    }

    /** A QR scan or a typed plate. The server decides what it identifies. */
    fun identify(raw: String) {
        val rt = runtime ?: return
        val text = raw.trim()
        if (text.isEmpty()) return
        if (_screen.value !is Screen.Idle && _screen.value !is Screen.Message) return
        cancelReturn()
        _screen.value = Screen.LookingUp
        viewModelScope.launch {
            try {
                val visit = rt.controller.identify(text)
                _screen.value = Screen.VisitFound(visit)
                announceVisit(visit)
                if (rt.config.showPhotos) loadImages(rt, visit)
                scheduleIdle(60_000)
            } catch (e: CancellationException) {
                throw e
            } catch (e: ApiException) {
                audio.sounds.play(Sound.ERROR)
                if (e.status == 404) {
                    say(Prompt.NOT_FOUND)
                    showMessage(Screen.Message(Text(R.string.not_found_title), Text(R.string.not_found_body)))
                } else {
                    showMessage(Screen.Message(Text(R.string.lookup_failed_title), null, e.message ?: e.code))
                }
            } catch (e: Exception) {
                Log.w(TAG, "lookup failed", e)
                audio.sounds.play(Sound.ERROR)
                say(Prompt.SERVER_DOWN)
                showMessage(Screen.Message(Text(R.string.server_down_title), Text(R.string.server_down_body)))
            }
        }
    }

    fun payCash() {
        val rt = runtime ?: return
        val visit = (_screen.value as? Screen.VisitFound)?.visit ?: return
        cancelReturn()
        _screen.value = Screen.Paying(visit, CashState.Opening)
        container.scope.launch {
            var watcher: Job? = null
            val outcome = try {
                rt.controller.payCash(visit) { s ->
                    session = s
                    var previous: CashState = CashState.Opening
                    watcher = container.scope.launch {
                        s.state.collect {
                            announcePaying(previous, it)
                            previous = it
                            _screen.value = Screen.Paying(visit, it)
                        }
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.e(TAG, "payCash failed", e)
                CashOutcome.HardwareFault(session?.operationId ?: "", e.message ?: e.javaClass.simpleName, noteUncertain = false)
            } finally {
                watcher?.cancel()
                session = null
            }
            _screen.value = Screen.Finished(outcome)
            announceOutcome(outcome)
            scheduleIdle(if (outcome is CashOutcome.Completed || outcome is CashOutcome.NothingInserted) 20_000 else 120_000)
        }
    }

    /** Cancel on the cash screen; on any other screen, go back to idle. */
    fun cancel() {
        val s = session
        if (s != null) {
            s.cancel()
        } else if (!isPaying) {
            toIdle()
        }
    }

    fun toIdle() {
        if (isPaying || runtime == null) return
        if (_help.value is HelpState.Sent || _help.value is HelpState.Recording || _help.value == HelpState.Sending) return
        cancelReturn()
        imageJob?.cancel()
        _images.value = null      // the next driver must not see the previous car
        _language.value = defaultLanguage   // nor read in the previous driver's language
        _screen.value = Screen.Idle
    }

    fun reprint(operationId: String) {
        val rt = runtime ?: return
        val current = _screen.value as? Screen.Finished ?: return
        cancelReturn()
        viewModelScope.launch {
            val notice = try {
                when (val r = rt.controller.reprint(operationId)) {
                    PrintResult.Printed -> Text(R.string.receipt_printed)
                    is PrintResult.Failed -> Text(R.string.printing_failed, r.reason)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "reprint failed", e)
                Text(R.string.reprint_unreachable)
            }
            _screen.value = current.copy(notice = notice)
            scheduleIdle(60_000)
        }
    }

    /** Simulated mode only: the on-screen note buttons. */
    fun simulateInsert(denomination: Long) {
        val sim = runtime?.simulated ?: return
        viewModelScope.launch { sim.insert(denomination) }
    }

    /** Fetches the photos after the amount is already on screen; a missing or failed photo just stays blank. */
    private fun loadImages(rt: KioskRuntime, visit: Visit) {
        imageJob?.cancel()
        _images.value = VisitImages(visit.visitId, null, null)
        if (visit.imageUrl == null && visit.plateImageUrl == null) return
        imageJob = viewModelScope.launch {
            suspend fun fetch(path: String?, maxSide: Int): Bitmap? {
                path ?: return null
                return try {
                    val bytes = rt.controller.visitImage(path)
                    withContext(Dispatchers.Default) { decodeScaled(bytes, maxSide) }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    Log.w(TAG, "could not load $path", e)
                    null
                }
            }
            val photo = fetch(visit.imageUrl, 1280)
            _images.value = VisitImages(visit.visitId, photo, null)
            val plate = fetch(visit.plateImageUrl, 640)
            _images.value = VisitImages(visit.visitId, photo, plate)
        }
    }

    /** The driver's language button. */
    fun toggleLanguage() {
        _language.value = if (_language.value == "sw") "en" else "sw"
        userActivity()
        if (_screen.value is Screen.Idle) greet(force = true)
    }

    // --- voice and sounds -----------------------------------------------------

    private fun say(prompt: Prompt, vararg args: Any) = audio.voice.say(prompt, _language.value, *args)

    /** "4,000 shillings" / "shilingi 4,000": how an amount is read out. */
    private fun spoken(amount: Long): String {
        val digits = String.format(Locale.US, "%,d", amount)
        return if (_language.value == "sw") "shilingi $digits" else "$digits shillings"
    }

    /** A driver touched the start screen: say hello, at most every 30 s. */
    fun greet(force: Boolean = false) {
        if (_screen.value !is Screen.Idle || _help.value != HelpState.Hidden) return
        val now = SystemClock.elapsedRealtime()
        if (!force && now - lastGreeting < 30_000) return
        lastGreeting = now
        say(Prompt.WELCOME)
    }

    fun tap() = audio.sounds.play(Sound.TAP)

    private fun announceVisit(visit: Visit) {
        audio.sounds.play(Sound.ATTENTION)
        val cfg = config
        when {
            visit.remaining <= 0 -> say(Prompt.NOTHING_TO_PAY)
            cfg.usage == UsageMode.CHECK_ONLY || !cfg.takesCash || !visit.cashAllowed -> {
                val custom = cfg.payElsewhereText.trim()
                if (custom.isNotEmpty() && com.zirp.kiosk.audio.MediaFiles.voiceClip(getApplication(), _language.value, Prompt.FOUND_PAY_ELSEWHERE.key) == null) {
                    audio.voice.speak(audio.voice.sentence(Prompt.FOUND, _language.value, spoken(visit.remaining)).substringBefore('.') + ". " + custom, _language.value)
                } else {
                    say(Prompt.FOUND_PAY_ELSEWHERE, spoken(visit.remaining))
                }
            }
            else -> say(Prompt.FOUND, spoken(visit.remaining))
        }
    }

    private fun announcePaying(before: CashState, now: CashState) {
        val op = (now as? CashState.Accepting)?.op ?: return
        val earlier = when (before) {
            is CashState.Accepting -> before.op
            is CashState.Recording -> before.op
            else -> null
        }
        when {
            earlier == null -> say(Prompt.INSERT_NOTES, spoken(op.remaining))
            op.totalInserted > earlier.totalInserted -> {
                audio.sounds.play(Sound.NOTE)
                if (op.remaining > 0) say(Prompt.NOTE_ACCEPTED, spoken(op.totalInserted - earlier.totalInserted), spoken(op.remaining))
            }
            now.notice != null && now.notice != (before as? CashState.Accepting)?.notice -> {
                audio.sounds.play(Sound.ERROR)
                say(Prompt.NOTE_RETURNED)
            }
        }
    }

    private fun announceOutcome(outcome: CashOutcome) {
        when (outcome) {
            is CashOutcome.Completed -> {
                val sum = outcome.summary
                when {
                    sum.remaining > 0 -> { audio.sounds.play(Sound.ATTENTION); say(Prompt.PART_PAID, spoken(sum.remaining)) }
                    sum.changeDue > 0 -> { audio.sounds.play(Sound.SUCCESS); say(Prompt.CHANGE, spoken(sum.changeDue)) }
                    else -> { audio.sounds.play(Sound.SUCCESS); say(Prompt.PAID) }
                }
            }
            is CashOutcome.NothingInserted -> say(Prompt.NO_CASH_TAKEN)
            is CashOutcome.Refused -> { audio.sounds.play(Sound.ERROR); say(Prompt.CALL_ATTENDANT) }
            else -> { audio.sounds.play(Sound.ERROR); say(Prompt.CALL_ATTENDANT) }
        }
    }

    // --- help -------------------------------------------------------------------

    val helpVoiceAllowed: Boolean get() = config.helpVoice && recorder.allowed

    fun openHelp() {
        if (_help.value != HelpState.Hidden && _help.value !is HelpState.Failed) return
        cancelReturn()
        _help.value = HelpState.Asking
        say(Prompt.HELP_OFFER)
    }

    /** Close the overlay; [solved] also tells the desk it is no longer needed. */
    fun closeHelp(solved: Boolean = false) {
        val sent = (_help.value as? HelpState.Sent)?.ticket
        helpJob?.cancel()
        recorder.stop()
        audio.voice.stop()
        _help.value = HelpState.Hidden
        if (solved && sent != null && sent.status in setOf("open", "coming")) {
            runtime?.let { rt -> container.scope.launch { runCatching { rt.api.cancelHelp(sent.id) } } }
        }
        if (_screen.value !is Screen.Idle && !isPaying) scheduleIdle(30_000)
    }

    fun startHelpRecording(onLimit: () -> Unit) {
        val file = File(getApplication<Application>().cacheDir, "help-message.m4a")
        audio.voice.stop()
        if (!recorder.start(file, HELP_RECORD_SECONDS, onLimit = onLimit)) {
            _help.value = HelpState.Asking
            return
        }
        helpJob?.cancel()
        helpJob = viewModelScope.launch {
            while (recorder.recording) {
                val left = HELP_RECORD_SECONDS - (recorder.elapsedMillis / 1000).toInt()
                _help.value = HelpState.Recording(left.coerceAtLeast(0), recorder.level)
                delay(150)
            }
        }
    }

    fun stopHelpRecording(): File? = recorder.stop()

    /** Sends the call with whatever the activity could take: a photo, a voice message, both or neither. */
    fun sendHelp(photo: ByteArray?, voice: File?) {
        val rt = runtime
        if (rt == null) {
            _help.value = HelpState.Failed(Text(R.string.help_failed))
            return
        }
        helpJob?.cancel()
        _help.value = HelpState.Sending
        val screen = _screen.value
        val visit = when (screen) {
            is Screen.VisitFound -> screen.visit
            is Screen.Paying -> screen.visit
            else -> null
        }
        val request = HelpRequest(
            reason = when {
                screen is Screen.Paying -> "payment"
                screen is Screen.Finished && screen.outcome !is CashOutcome.Completed -> "payment"
                screen is Screen.Finished -> "receipt"
                screen is Screen.Message -> "ticket"
                else -> "help"
            },
            plate = visit?.plate ?: "",
            visitId = visit?.visitId,
            operationId = session?.operationId ?: (screen as? Screen.Finished)?.outcome?.let(::operationOf) ?: "",
            screen = screen.javaClass.simpleName.lowercase(Locale.US),
            language = _language.value,
            photoJpeg = photo?.let { android.util.Base64.encodeToString(it, android.util.Base64.NO_WRAP) },
            audio = voice?.takeIf { it.length() in 1..1_400_000 }?.readBytes()?.let { android.util.Base64.encodeToString(it, android.util.Base64.NO_WRAP) },
        )
        helpJob = viewModelScope.launch {
            val ticket = try {
                rt.api.requestHelp(request)
            } catch (e: CancellationException) {
                throw e
            } catch (e: ApiException) {
                Log.w(TAG, "help refused", e)
                audio.sounds.play(Sound.ERROR)
                _help.value = HelpState.Failed(Text(if (e.status == 404) R.string.help_not_supported else R.string.help_failed))
                return@launch
            } catch (e: Exception) {
                Log.w(TAG, "help not sent", e)
                audio.sounds.play(Sound.ERROR)
                _help.value = HelpState.Failed(Text(R.string.help_failed))
                return@launch
            } finally {
                voice?.delete()
            }
            _help.value = HelpState.Sent(ticket)
            audio.sounds.play(Sound.HELP)
            say(Prompt.HELP_SENT)
            followHelp(rt, ticket)
        }
    }

    /** Polls the call until it is resolved, saying when someone is coming and what they wrote. */
    private suspend fun followHelp(rt: KioskRuntime, first: HelpTicket) {
        var current = first
        val until = SystemClock.elapsedRealtime() + 15 * 60_000
        while (SystemClock.elapsedRealtime() < until) {
            delay(3000)
            val next = try {
                rt.api.helpStatus(current.id)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                continue
            }
            if (next.status != current.status || next.reply != current.reply) {
                _help.value = HelpState.Sent(next)
                if (next.status == "coming" || next.reply != current.reply) {
                    audio.sounds.play(Sound.ATTENTION)
                    if (next.reply.isNotBlank() && com.zirp.kiosk.audio.MediaFiles.voiceClip(getApplication(), _language.value, Prompt.HELP_COMING.key) == null) {
                        audio.voice.speak(next.reply, _language.value)
                    } else {
                        say(Prompt.HELP_COMING)
                    }
                }
            }
            current = next
            if (current.status == "resolved" || current.status == "cancelled") {
                delay(8000)
                if ((_help.value as? HelpState.Sent)?.ticket?.id == current.id) closeHelp()
                return
            }
        }
    }

    private fun operationOf(outcome: CashOutcome): String = when (outcome) {
        is CashOutcome.Completed -> outcome.operationId
        is CashOutcome.CreditSlip -> outcome.operationId
        is CashOutcome.RecoveryRequired -> outcome.operationId
        is CashOutcome.HardwareFault -> outcome.operationId
        else -> ""
    }

    override fun onCleared() {
        recorder.stop()
        super.onCleared()
    }

    /** A touch anywhere: a driver still reading gets the full time again. */
    fun userActivity() {
        if (returnToIdle?.isActive == true && idleDelay > 0) scheduleIdle(idleDelay)
    }

    private fun showMessage(message: Screen.Message) {
        _screen.value = message
        scheduleIdle(15_000)
    }

    private fun scheduleIdle(afterMillis: Long) {
        cancelReturn()
        idleDelay = afterMillis
        _idleAt.value = SystemClock.elapsedRealtime() + afterMillis
        returnToIdle = viewModelScope.launch {
            delay(afterMillis)
            toIdle()
        }
    }

    private fun cancelReturn() {
        returnToIdle?.cancel()
        returnToIdle = null
        _idleAt.value = null
    }

    private companion object {
        const val HELP_RECORD_SECONDS = 20
    }

    private fun languageOrNull(code: String?): String? =
        code?.trim()?.lowercase()?.substringBefore('-')?.takeIf { it == "en" || it == "sw" }
}

/** Decodes a JPEG no larger than [maxSide] pixels on its long side (the kiosk board has little memory). */
internal fun decodeScaled(bytes: ByteArray, maxSide: Int): Bitmap? {
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
    if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
    var sample = 1
    while (maxOf(bounds.outWidth, bounds.outHeight) / (sample * 2) >= maxSide) sample *= 2
    return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = sample })
}
