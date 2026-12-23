package com.zirp.kiosk.ui

import android.app.admin.DevicePolicyManager
import android.content.Context
import android.content.Intent
import android.content.res.Configuration
import android.os.Bundle
import android.os.SystemClock
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.view.inputmethod.EditorInfo
import androidx.activity.OnBackPressedCallback
import androidx.activity.viewModels
import androidx.annotation.StringRes
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import com.zirp.kiosk.R
import com.zirp.kiosk.config.ScannerType
import com.zirp.kiosk.config.UsageMode
import com.zirp.kiosk.container
import com.zirp.kiosk.help.KioskCamera
import com.zirp.kiosk.databinding.ActivityMainBinding
import com.zirp.kiosk.flow.CashOutcome
import com.zirp.kiosk.flow.CashState
import com.zirp.kiosk.flow.DisplayTime
import com.zirp.kiosk.flow.Money
import com.zirp.kiosk.flow.Notices
import com.zirp.kiosk.system.KioskAdminReceiver
import com.zirp.kiosk.system.KioskLock
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.util.Locale

class MainActivity : AppCompatActivity() {
    private lateinit var binding: ActivityMainBinding
    private val vm: KioskViewModel by viewModels()
    private val scanner = KeyEventQrScanner()
    private val flushScan = Runnable { scanner.flushIfIdle() }
    private val camera by lazy { KioskCamera(this, this) }
    /** "scan", "photo" or "" : what the camera is bound for now. */
    private var cameraMode = ""
    private var helpBusy = false

    /** Resources in the driver's language; switching never recreates the activity, so it is safe mid-payment. */
    private var localized: Context = this

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        // Attendant only: setup asks for the setup PIN.
        binding.header.setOnLongClickListener {
            if (!vm.isPaying) startActivity(Intent(this, SetupActivity::class.java))
            true
        }
        binding.languageButton.setOnClickListener { vm.tap(); vm.toggleLanguage() }
        binding.helpButton.setOnClickListener { vm.tap(); vm.openHelp() }
        binding.helpClose.setOnClickListener { vm.tap(); vm.closeHelp() }
        // A fresh install has nothing to start: go straight to setup (Connect).
        if (savedInstanceState == null && !container.configStore.load().isComplete) {
            startActivity(Intent(this, SetupActivity::class.java))
        }
        // Back never leaves the kiosk: on the cash screen it cancels, elsewhere it goes back to the start.
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() = vm.cancel()
        })
        binding.findButton.setOnClickListener { vm.tap(); submitPlate() }
        binding.plateInput.setOnEditorActionListener { _, actionId, event ->
            // The on-screen keyboard's search key, or Enter on a physical keyboard.
            val enter = event != null && event.keyCode == android.view.KeyEvent.KEYCODE_ENTER
            if (enter && event?.action != android.view.KeyEvent.ACTION_DOWN) return@setOnEditorActionListener true
            (actionId == EditorInfo.IME_ACTION_SEARCH || actionId == EditorInfo.IME_ACTION_DONE || enter).also { if (it) submitPlate() }
        }
        mapOf(binding.sim1000 to 1000L, binding.sim2000 to 2000L, binding.sim5000 to 5000L, binding.sim10000 to 10000L)
            .forEach { (button, value) -> button.setOnClickListener { vm.simulateInsert(value) } }

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                launch { vm.language.collect(::applyLanguage) }
                launch { vm.siteName.collect { renderHeader() } }
                launch { vm.screen.collect(::render) }
                launch { vm.help.collect(::renderHelp) }
                launch { vm.status.collect { binding.status.text = it } }
                launch { vm.images.collect { renderPhotos(vm.screen.value) } }
                launch { scanner.scans.collect { vm.identify(it) } }
                launch {
                    while (true) {
                        renderCountdown()
                        delay(500)
                    }
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        vm.startIfNeeded()
        applyLockTask()
        // Asked again a moment later: Android starts the lock in its own time.
        renderLock()
        binding.root.removeCallbacks(lockCheck)
        binding.root.postDelayed(lockCheck, 2000)
        updateCamera()
    }

    private val lockCheck = Runnable { renderLock() }

    private fun renderLock() {
        val text = when (KioskLock.state(this)) {
            KioskLock.State.LOCKED -> null
            KioskLock.State.PAUSED -> R.string.lock_paused
            KioskLock.State.OFF -> R.string.lock_off
        }
        binding.lockWarning.visibility = if (text == null) View.GONE else View.VISIBLE
        text?.let { binding.lockWarning.text = s(it) }
    }

    /** No Home, Back or status bar in a driver's way; a swipe shows them for a moment. */
    @Suppress("DEPRECATION")   // the replacement needs Android 11; kiosk boards run 7.1
    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or
            View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_FULLSCREEN or
            View.SYSTEM_UI_FLAG_LAYOUT_STABLE
    }

    override fun onStop() {
        super.onStop()
        // Setup may use the camera meanwhile: give it back, and bind it again on return.
        camera.stop()
        cameraMode = ""
    }

    /** A HID barcode scanner types into the activity; route its keys away from any text field. */
    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        // Also with a USB or serial scanner set: a head left in keyboard mode still reads.
        if (vm.screen.value is Screen.Idle && vm.config.scanner in KEY_SCANNERS &&
            scanner.onKeyEvent(event, acceptVirtual = !binding.plateInput.hasFocus())
        ) {
            // A scanner set to send no Enter: the code ends when the fast typing stops.
            binding.root.removeCallbacks(flushScan)
            binding.root.postDelayed(flushScan, KeyEventQrScanner.IDLE_MILLIS + 20)
            return true
        }
        return super.dispatchKeyEvent(event)
    }

    /** Any touch means a driver is still there: give them the full time again. */
    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        if (ev.actionMasked == MotionEvent.ACTION_DOWN) {
            vm.userActivity()
            vm.greet()
        }
        return super.dispatchTouchEvent(ev)
    }

    private fun submitPlate() {
        val plate = binding.plateInput.text.toString()
        binding.plateInput.text.clear()
        // Close the on-screen keyboard: it would cover the visit and the pay button.
        (getSystemService(Context.INPUT_METHOD_SERVICE) as android.view.inputmethod.InputMethodManager)
            .hideSoftInputFromWindow(binding.plateInput.windowToken, 0)
        binding.plateInput.clearFocus()
        vm.identify(plate)
    }

    /** Pin the app if it is device owner (adb shell dpm set-device-owner …); otherwise just run full screen. */
    private fun applyLockTask() {
        val dpm = getSystemService(Context.DEVICE_POLICY_SERVICE) as DevicePolicyManager
        if (!dpm.isDeviceOwnerApp(packageName)) return
        if (container.lockTaskSuspended) {
            runCatching { stopLockTask() }
            return
        }
        val admin = KioskAdminReceiver.component(this)
        dpm.setLockTaskPackages(admin, arrayOf(packageName))
        // Device owner: grant the camera and microphone the Help button and the camera scanner use, without a dialog.
        for (permission in listOf(android.Manifest.permission.CAMERA, android.Manifest.permission.RECORD_AUDIO)) {
            runCatching { dpm.setPermissionGrantState(admin, packageName, permission, DevicePolicyManager.PERMISSION_GRANT_STATE_GRANTED) }
        }
        runCatching { startLockTask() }
    }

    // --- language -----------------------------------------------------------

    private fun s(@StringRes id: Int, vararg args: Any): String = localized.getString(id, *args)

    private fun s(text: Text): String = if (text.arg == null) s(text.id) else s(text.id, text.arg)

    private fun applyLanguage(language: String) {
        val config = Configuration(resources.configuration).apply { setLocale(Locale(language)) }
        localized = createConfigurationContext(config)
        renderLock()
        binding.languageButton.text = s(R.string.other_language)
        binding.languageButton.contentDescription = s(R.string.other_language_description)
        binding.scanPrompt.text = s(R.string.scan_prompt)
        binding.scanHint.text = s(R.string.scan_hint)
        binding.orTypePlate.text = s(R.string.or_type_plate)
        binding.plateInput.hint = s(R.string.plate_hint)
        binding.findButton.text = s(R.string.find)
        binding.checkCar.text = s(R.string.check_your_car)
        binding.carPhoto.contentDescription = s(R.string.car_photo)
        binding.platePhoto.contentDescription = s(R.string.plate_photo)
        binding.helpButton.text = s(R.string.help)
        binding.helpButton.contentDescription = s(R.string.help_description)
        binding.helpClose.text = s(R.string.help_close)
        binding.helpPhotoNote.text = s(R.string.help_photo_note)
        renderHeader()
        render(vm.screen.value)
        renderHelp(vm.help.value)
    }

    private fun renderHeader() {
        binding.header.text = vm.siteName.value.ifBlank { s(R.string.header) }
    }

    private fun renderCountdown() {
        val at = vm.idleAt.value
        val left = if (at == null) 0L else (at - SystemClock.elapsedRealtime() + 999) / 1000
        // Only near the end: a ticking clock while a driver reads is pressure, not help.
        if (left in 1..20) {
            binding.countdown.text = s(R.string.back_to_start_in, left.toInt())
            binding.countdown.visibility = View.VISIBLE
        } else {
            binding.countdown.visibility = View.GONE
        }
    }

    // --- screens ------------------------------------------------------------

    /** Photo row on the visit and payment screens, for the visit shown; hidden everywhere else. */
    private fun renderPhotos(screen: Screen) {
        val visit = when (screen) {
            is Screen.VisitFound -> screen.visit
            is Screen.Paying -> screen.visit
            else -> null
        }
        val images = vm.images.value?.takeIf { visit != null && it.visitId == visit.visitId }
        if (visit == null || !vm.config.showPhotos || (visit.imageUrl == null && visit.plateImageUrl == null)) {
            binding.photos.visibility = View.GONE
            binding.carPhoto.setImageDrawable(null)
            binding.platePhoto.setImageDrawable(null)
            return
        }
        binding.photos.visibility = View.VISIBLE
        binding.carPhoto.setImageBitmap(images?.photo)
        binding.platePhoto.setImageBitmap(images?.plate)
        binding.platePhoto.visibility = if (visit.plateImageUrl != null) View.VISIBLE else View.GONE
        binding.plateText.text = visit.plate
        // The "is this your car?" prompt only before paying; during payment it is settled.
        binding.checkCar.visibility = if (screen is Screen.VisitFound) View.VISIBLE else View.GONE
    }

    /** The start screen follows setup: scanner type, plate typing, the site's own welcome. */
    private fun renderIdle() {
        val cfg = vm.config
        val cameraScan = cfg.scanner == ScannerType.CAMERA
        val canScan = cfg.scanner != ScannerType.NONE
        binding.scanIcon.visibility = if (canScan && !cameraScan) View.VISIBLE else View.GONE
        binding.scanCameraBox.visibility = if (cameraScan) View.VISIBLE else View.GONE
        binding.scanPrompt.visibility = if (canScan) View.VISIBLE else View.GONE
        binding.scanHint.visibility = if (canScan) View.VISIBLE else View.GONE
        binding.scanPrompt.text = cfg.welcomeText.ifBlank { s(R.string.scan_prompt) }
        binding.scanHint.text = when {
            cameraScan && !camera.allowed -> s(R.string.camera_not_allowed)
            cameraScan -> s(R.string.camera_scan_hint)
            else -> s(R.string.scan_hint)
        }
        val typing = cfg.allowPlateEntry || !canScan
        binding.plateRow.visibility = if (typing) View.VISIBLE else View.GONE
        binding.orTypePlate.visibility = if (typing) View.VISIBLE else View.GONE
        binding.orTypePlate.text = if (canScan) s(R.string.or_type_plate) else s(R.string.type_plate_only)
        binding.helpButton.visibility = if (cfg.helpEnabled) View.VISIBLE else View.GONE
    }

    /** Binds the camera for what the screen needs now: the QR on the start screen, or the help photo. */
    private fun updateCamera() {
        val cfg = vm.config
        val help = vm.help.value
        val want = when {
            help is HelpState.Asking || help is HelpState.Recording || help is HelpState.Failed -> if (cfg.helpPhoto) "photo" else ""
            help == HelpState.Hidden && vm.screen.value is Screen.Idle && cfg.scanner == ScannerType.CAMERA && vm.runtime != null -> "scan"
            help == HelpState.Sending && cameraMode == "photo" -> "photo"     // the photo is being taken
            else -> ""
        }
        if (want == cameraMode) return
        cameraMode = want
        when (want) {
            "scan" -> camera.startScanner(binding.scanPreview, cfg.cameraFacing) { code -> vm.identify(code) }
            "photo" -> camera.startPhoto(binding.helpPreview, cfg.cameraFacing)
            else -> camera.stop()
        }
    }

    // --- help -----------------------------------------------------------------

    private fun renderHelp(state: HelpState) {
        val cfg = vm.config
        binding.helpOverlay.visibility = if (state == HelpState.Hidden) View.GONE else View.VISIBLE
        val showCamera = cfg.helpPhoto && camera.present && camera.allowed &&
            (state is HelpState.Asking || state is HelpState.Recording || state is HelpState.Failed || state == HelpState.Sending)
        binding.helpCameraBox.visibility = if (showCamera) View.VISIBLE else View.GONE
        binding.helpPhotoNote.visibility = binding.helpCameraBox.visibility
        binding.helpLevel.visibility = if (state is HelpState.Recording) View.VISIBLE else View.GONE
        binding.helpReply.visibility = View.GONE
        binding.helpClose.visibility = View.VISIBLE
        val record = if (vm.helpVoiceAllowed) s(R.string.help_record) to { startRecording() } else null
        when (state) {
            HelpState.Hidden -> Unit
            HelpState.Asking -> helpView(s(R.string.help_title), s(R.string.help_body),
                primary = s(R.string.help_call) to { sendHelp(null) }, secondary = record)
            is HelpState.Recording -> {
                binding.helpLevel.progress = (state.level * 100).toInt()
                helpView(s(R.string.help_record), s(R.string.help_recording, state.secondsLeft),
                    primary = s(R.string.help_send) to { finishRecording() }, secondary = null)
            }
            HelpState.Sending -> {
                binding.helpClose.visibility = View.INVISIBLE
                helpView(s(R.string.help_title), s(R.string.help_sending), null, null)
            }
            is HelpState.Sent -> {
                val t = state.ticket
                val body = when (t.status) {
                    "coming" -> if (t.answeredBy.isNotBlank()) s(R.string.help_coming, t.answeredBy) else s(R.string.help_waiting)
                    "resolved", "cancelled" -> s(R.string.help_resolved)
                    else -> s(R.string.help_waiting)
                }
                if (t.reply.isNotBlank()) {
                    binding.helpReply.text = t.reply
                    binding.helpReply.visibility = View.VISIBLE
                }
                val title = if (t.status == "coming") s(R.string.help_coming_someone) else s(R.string.help_sent)
                helpView(title, body, primary = null,
                    secondary = if (t.status == "open" || t.status == "coming") s(R.string.help_solved) to { vm.closeHelp(solved = true) } else null)
            }
            is HelpState.Failed -> helpView(s(R.string.help_title), s(state.text),
                primary = s(R.string.help_call) to { sendHelp(null) }, secondary = record)
        }
        updateCamera()
    }

    private fun helpView(title: String, body: String, primary: Pair<String, () -> Unit>?, secondary: Pair<String, () -> Unit>?) {
        binding.helpTitle.text = title
        binding.helpBody.text = body
        bindButton(binding.helpPrimary, primary, gone = true)
        bindButton(binding.helpSecondary, secondary)
    }

    private fun startRecording() {
        vm.startHelpRecording(onLimit = { runOnUiThread { finishRecording() } })
    }

    private fun finishRecording() {
        if (vm.help.value !is HelpState.Recording) return
        sendHelp(vm.stopHelpRecording())
    }

    /** Takes the photo (if allowed) and sends the call; one at a time. */
    private fun sendHelp(voice: java.io.File?) {
        if (helpBusy) return
        helpBusy = true
        lifecycleScope.launch {
            try {
                val photo = if (vm.config.helpPhoto && cameraMode == "photo") camera.takeJpeg() else null
                vm.sendHelp(photo, voice)
            } finally {
                helpBusy = false
            }
        }
    }

    override fun onDestroy() {
        camera.release()
        super.onDestroy()
    }

    private fun render(screen: Screen) {
        renderPhotos(screen)
        renderIdle()
        binding.startLogo.visibility = if (screen is Screen.Starting) View.VISIBLE else View.GONE
        val idle = screen is Screen.Idle
        binding.panelIdle.visibility = if (idle) View.VISIBLE else View.GONE
        binding.panelMain.visibility = if (idle) View.GONE else View.VISIBLE
        val paying = screen as? Screen.Paying
        binding.simPanel.visibility =
            if (vm.runtime?.simulated != null && paying?.state is CashState.Accepting) View.VISIBLE else View.GONE

        when (screen) {
            Screen.Idle -> Unit
            is Screen.Starting -> show(
                if (screen.attempt <= 1) s(R.string.starting) else s(R.string.starting_attempt, screen.attempt),
                null,
                screen.error?.let { s(R.string.cannot_start, it) } ?: "",
            )
            Screen.LookingUp -> show(s(R.string.looking_up), null, "")
            is Screen.Message -> show(
                s(screen.title), null,
                listOfNotNull(screen.body?.let(::s), screen.detail).joinToString("\n\n"),
                primary = s(R.string.done) to vm::toIdle,
            )
            is Screen.VisitFound -> renderVisit(screen)
            is Screen.Paying -> renderPaying(screen.state)
            is Screen.Finished -> renderOutcome(screen)
        }
        updateCamera()
    }

    /** Label/value rows lined up in the monospace details box, whatever the language's label lengths. */
    private fun rows(vararg pairs: Pair<String, String>?): String {
        val shown = pairs.filterNotNull()
        val width = (shown.maxOfOrNull { it.first.length } ?: 0) + 2
        return shown.joinToString("\n") { (label, value) -> "$label:".padEnd(width) + value }
    }

    private fun stay(seconds: Long): String {
        val st = DisplayTime.stay(seconds)
        return when {
            st.days > 0 -> s(R.string.stay_days, st.days, st.hours)
            st.hours > 0 -> s(R.string.stay_hours, st.hours, st.minutes)
            else -> s(R.string.stay_minutes, st.minutes)
        }
    }

    private fun renderVisit(screen: Screen.VisitFound) {
        val v = screen.visit
        val details = rows(
            DisplayTime.clock(v.entryTime)?.let { s(R.string.label_entered) to it },
            v.durationSeconds?.let { s(R.string.label_parked) to stay(it) },
            s(R.string.label_charge) to Money.tzs(v.amountDue),
            if (v.amountPaid > 0) s(R.string.label_paid) to Money.tzs(v.amountPaid) else null,
        ) + if (!v.cashAllowed && v.remaining > 0 && vm.config.takesCash) "\n\n" + s(R.string.cash_not_available) else ""
        val title = v.plate.ifBlank { s(R.string.your_ticket) }
        if (v.remaining <= 0) {
            show(title, s(R.string.nothing_to_pay), details, primary = s(R.string.done) to vm::toIdle)
        } else if (!vm.config.takesCash) {
            // Check-only kiosk (or no note reader): show what is due and where to pay.
            val where = vm.config.payElsewhereText.ifBlank { s(R.string.pay_elsewhere) }
            show(title, s(R.string.to_pay, Money.tzs(v.remaining)), "$where\n\n$details", primary = s(R.string.done) to vm::toIdle)
        } else {
            show(
                title, s(R.string.to_pay, Money.tzs(v.remaining)), details,
                primary = if (v.cashAllowed) s(R.string.pay_cash) to vm::payCash else null,
                secondary = s(R.string.cancel) to vm::toIdle,
            )
        }
    }

    private fun renderPaying(state: CashState) {
        when (state) {
            CashState.Opening -> show(s(R.string.getting_ready), null, s(R.string.please_wait))
            is CashState.Accepting -> {
                val op = state.op
                val notice = state.notice?.let { if (it == Notices.NOTE_RETURNED) s(R.string.note_returned) else it }
                val details = rows(
                    s(R.string.label_accepted_notes) to op.allowed.sorted().joinToString(", ") { String.format(Locale.US, "%,d", it) },
                    if (op.totalInserted > 0) s(R.string.label_inserted) to Money.tzs(op.totalInserted) else null,
                ) + (if (op.changeDue > 0) "\n\n" + s(R.string.change_due_attendant, Money.tzs(op.changeDue)) else "") +
                    (notice?.let { "\n\n$it" } ?: "")
                show(s(R.string.insert_notes), s(R.string.left_to_pay, Money.tzs(op.remaining)), details,
                    secondary = s(R.string.cancel) to vm::cancel)
            }
            is CashState.Recording -> show(
                s(R.string.recording_note), Money.tzs(state.note),
                if (state.attempt > 1) s(R.string.still_trying, state.attempt) else s(R.string.please_wait),
            )
            is CashState.Completing -> show(s(R.string.finishing), null, s(R.string.printing))
            is CashState.Done -> show(s(R.string.finishing), null, "")
        }
    }

    private fun renderOutcome(screen: Screen.Finished) {
        val done = s(R.string.done) to vm::toIdle
        val notice = screen.notice?.let { "\n\n" + s(it) } ?: ""
        val reference = { id: String -> s(R.string.reference, id) }
        when (val o = screen.outcome) {
            is CashOutcome.Completed -> {
                val sum = o.summary
                val paidUp = sum.remaining <= 0
                val title = if (paidUp) s(R.string.paid_thanks) else s(R.string.part_paid)
                val amount = when {
                    sum.changeDue > 0 -> s(R.string.change_amount, Money.tzs(sum.changeDue))
                    sum.remaining > 0 -> s(R.string.still_due, Money.tzs(sum.remaining))
                    else -> null
                }
                val details = buildString {
                    if (sum.changeDue > 0) append(s(R.string.collect_change)).append("\n")
                    if (paidUp) append(s(R.string.drive_to_exit)).append("\n")
                    if (isNotEmpty()) append("\n")
                    if (!o.printed) append(s(R.string.receipt_not_printed)).append("\n\n")
                    append(o.receipt?.lines?.joinToString("\n") ?: s(R.string.receipt_ask_reprint, o.operationId))
                    append(notice)
                }
                show(title, amount, details, primary = done,
                    secondary = if (!o.printed) s(R.string.reprint) to { vm.reprint(o.operationId) } else null)
            }
            is CashOutcome.NothingInserted -> show(s(R.string.no_cash_taken), null, s(R.string.nothing_charged) + notice, primary = done)
            is CashOutcome.CreditSlip -> show(
                s(R.string.keep_slip), null,
                (if (o.printed) "" else s(R.string.slip_not_printed) + "\n\n") +
                    o.lines.joinToString("\n") + "\n\n" + o.reason + notice,
                primary = done,
            )
            is CashOutcome.RecoveryRequired -> show(
                s(R.string.call_attendant), null,
                s(R.string.needs_check) + "\n\n" + o.detail + "\n\n" + reference(o.operationId) + notice,
                primary = done,
            )
            is CashOutcome.HardwareFault -> show(
                s(R.string.call_attendant), null,
                s(R.string.reader_problem, o.detail) +
                    (if (o.noteUncertain) "\n" + s(R.string.last_note_checked) else "") +
                    (if (o.operationId.isNotEmpty()) "\n\n" + reference(o.operationId) else "") + notice,
                primary = done,
            )
            is CashOutcome.Refused -> show(s(R.string.cannot_take_cash), null, refusal(o) + notice, primary = done)
        }
    }

    /** Known refusals in the driver's language; anything else as the server worded it. */
    private fun refusal(o: CashOutcome.Refused): String = when (o.code) {
        "unreachable" -> s(R.string.refused_unreachable)
        "nothing_due" -> s(R.string.refused_nothing_due)
        "operation_open" -> s(R.string.refused_operation_open)
        else -> o.message
    }

    private fun show(
        title: String,
        amount: String?,
        details: String,
        primary: Pair<String, () -> Unit>? = null,
        secondary: Pair<String, () -> Unit>? = null,
    ) {
        binding.title.text = title
        binding.amount.text = amount ?: ""
        binding.amount.visibility = if (amount == null) View.GONE else View.VISIBLE
        binding.details.text = details
        bindButton(binding.primaryButton, primary)
        bindButton(binding.secondaryButton, secondary)
    }

    private fun bindButton(button: android.widget.Button, action: Pair<String, () -> Unit>?, gone: Boolean = false) {
        if (action == null) {
            button.visibility = if (gone) View.GONE else View.INVISIBLE
            button.setOnClickListener(null)
        } else {
            button.visibility = View.VISIBLE
            button.text = action.first
            button.setOnClickListener { vm.tap(); action.second() }
        }
    }
}

/** Scanner types whose head may type like a keyboard: their keys are read as a scan. */
private val KEY_SCANNERS = setOf(ScannerType.KEYBOARD, ScannerType.USB, ScannerType.SERIAL)
