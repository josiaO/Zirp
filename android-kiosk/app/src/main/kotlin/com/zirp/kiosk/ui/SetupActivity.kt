package com.zirp.kiosk.ui

import android.Manifest
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.view.View
import android.widget.AdapterView
import android.widget.EditText
import android.widget.SeekBar
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.widget.doAfterTextChanged
import androidx.lifecycle.lifecycleScope
import com.zirp.kiosk.AutoCloseableScanner
import com.zirp.kiosk.Hardware
import com.zirp.kiosk.R
import com.zirp.kiosk.api.ApiException
import com.zirp.kiosk.api.HttpKioskApi
import com.zirp.kiosk.api.KioskPairing
import com.zirp.kiosk.api.PairingStatus
import com.zirp.kiosk.api.PinnedTls
import com.zirp.kiosk.api.SecurePortClosed
import com.zirp.kiosk.api.ServerAddress
import com.zirp.kiosk.api.SetupCode
import com.zirp.kiosk.audio.Prompt
import com.zirp.kiosk.audio.Sound
import com.zirp.kiosk.api.SiteOptions
import com.zirp.kiosk.config.ConfigStore
import com.zirp.kiosk.config.KioskConfig
import com.zirp.kiosk.config.PrinterType
import com.zirp.kiosk.config.ScannerType
import com.zirp.kiosk.config.SetupPin
import com.zirp.kiosk.config.UsageMode
import com.zirp.kiosk.config.ValidatorType
import com.zirp.kiosk.container
import com.zirp.kiosk.databinding.ActivitySetupBinding
import com.zirp.kiosk.hal.PrintResult
import com.zirp.kiosk.hal.PrinterStatus
import com.zirp.kiosk.hal.ReceiptDoc
import com.zirp.kiosk.hal.ReceiptKind
import com.zirp.kiosk.hal.vendor.essp.EsspCashValidator
import com.zirp.kiosk.hal.vendor.essp.EsspCrypto
import com.zirp.kiosk.hal.vendor.serial.UsbAccess
import com.zirp.kiosk.hal.vendor.serial.UsbIds
import com.zirp.kiosk.hal.vendor.serial.UsbPrinterTransport
import com.zirp.kiosk.help.KioskCamera
import com.zirp.kiosk.system.KioskLock
import com.zirp.kiosk.system.KioskLock.homeScreen
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import javax.net.ssl.SSLException

/**
 * Attendant setup, behind a setup PIN (chosen on first setup; five wrong PINs
 * lock it for five minutes). Everything a site may want differently is here:
 * which note reader, printer and scanner the kiosk has, what the kiosk is for,
 * its voice, sounds and Help button, and the receipt's own text.
 *
 * Connecting is pairing by approval: scan the setup code on the PC (or type its
 * address), give a name, press Connect, and approve the kiosk in the desktop app
 * when the number on both screens matches. The device id and credential arrive by
 * themselves.
 */
class SetupActivity : AppCompatActivity() {
    private lateinit var binding: ActivitySetupBinding
    private val store by lazy { container.configStore }
    private var pairingJob: Job? = null

    // Scanning the PC's setup code: the kiosk's camera, its USB or serial scanner, or one that types.
    private val camera by lazy { KioskCamera(this, this) }
    private var codeReader: AutoCloseableScanner? = null
    private var codeJob: Job? = null
    private var scannedCode: SetupCode? = null

    // Spinner positions, in the order of the string arrays.
    private val validators = listOf(ValidatorType.NONE, ValidatorType.SIMULATED, ValidatorType.ESSP)
    private val printers = listOf(PrinterType.NONE, PrinterType.FILE, PrinterType.SERIAL, PrinterType.USB, PrinterType.NETWORK)
    private val widths = listOf(32, 42, 48)
    private val cuts = listOf("FULL", "PARTIAL", "NONE")
    private val scanners = listOf(ScannerType.KEYBOARD, ScannerType.USB, ScannerType.SERIAL, ScannerType.CAMERA, ScannerType.NONE)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivitySetupBinding.inflate(layoutInflater)
        setContentView(binding.root)
        binding.version.text = "Zirp Kiosk ${appVersion()}"
        fill(store.load())
        if (store.hasSetupPin()) askPin() else binding.result.text = "First setup: connect, choose the hardware, choose a setup PIN, then Save."

        binding.connect.setOnClickListener { connect() }
        binding.scanCode.setOnClickListener { if (binding.scanBox.visibility == View.VISIBLE) stopScan() else startScan() }
        binding.serverUrl.doAfterTextChanged { typed ->
            // A scanner in keyboard mode types the code into the address: take it once it is whole.
            val text = typed.toString().trim()
            if (SetupCode.looksLikeOne(text) && text.endsWith("}")) onScanned(text)
        }
        binding.cancelPairing.setOnClickListener { stopPairing(getString(R.string.pairing_stopped)) }
        binding.showAdvanced.setOnClickListener {
            binding.advanced.visibility = if (binding.advanced.visibility == View.VISIBLE) View.GONE else View.VISIBLE
        }
        binding.save.setOnClickListener { save() }
        binding.test.setOnClickListener { testConnection() }
        binding.testPrint.setOnClickListener { testPrint() }
        binding.listUsb.setOnClickListener { listUsb() }
        binding.useKioskHardware.setOnClickListener {
            // fill() clears the typed credential and new PIN; keep what was typed.
            val credential = binding.credential.text.toString()
            val pin = binding.newPin.text.toString()
            fill(read().withKioskHardware())
            binding.credential.setText(credential)
            binding.newPin.setText(pin)
            binding.result.text = "Note reader, printer and QR scanner set for this kiosk (USB, found automatically). " +
                "Press Save, then Hardware check to see each one answer."
        }
        binding.hardwareCheck.setOnClickListener { startActivity(Intent(this, HardwareCheckActivity::class.java)) }
        binding.testVoice.setOnClickListener { testVoice() }
        binding.voicePrompts.setOnClickListener { startActivity(Intent(this, VoiceActivity::class.java)) }
        binding.allowPermissions.setOnClickListener {
            requestPermissions(arrayOf(Manifest.permission.CAMERA, Manifest.permission.RECORD_AUDIO), PERMISSIONS)
        }
        binding.exitKiosk.setOnClickListener {
            container.lockTaskSuspended = true
            runCatching { stopLockTask() }
            Toast.makeText(this, "Kiosk lock off until the app restarts.", Toast.LENGTH_LONG).show()
            binding.root.postDelayed({ showLock() }, 500)
        }
        binding.removeLock.setOnClickListener { askRemoveLock() }
        binding.homeScreen.setOnClickListener { setHomeScreen(binding.homeScreen.isChecked) }
        onSelect(binding.validatorType) { showFields() }
        onSelect(binding.printerType) { showFields() }
        onSelect(binding.scannerType) { showFields() }
        binding.usage.setOnCheckedChangeListener { _, _ -> showFields() }
        binding.volume.setOnSeekBarChangeListener(seekLabel { binding.volumeLabel.text = getString(R.string.volume_label, it) })
        binding.speechRate.setOnSeekBarChangeListener(seekLabel { binding.speechRateLabel.text = getString(R.string.speech_rate_label, it + 50) })
    }

    override fun onResume() {
        super.onResume()
        showStatus()
        showLock()
    }

    override fun onPause() {
        stopScan()
        super.onPause()
    }

    override fun onDestroy() {
        camera.release()
        super.onDestroy()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        // After Save: leave setup once the attendant has answered.
        if (requestCode == PERMISSIONS_THEN_FINISH) return finish()
        showStatus()
        if (requestCode == PERMISSION_TO_SCAN) binding.root.post { startScan(ask = false) }
    }

    /** Hides the form until the right PIN is entered; Cancel leaves setup. */
    private fun askPin() {
        binding.root.visibility = View.INVISIBLE
        val input = EditText(this).apply {
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_VARIATION_PASSWORD
            hint = getString(R.string.enter_pin)
        }
        AlertDialog.Builder(this)
            .setTitle(R.string.enter_pin)
            .setView(input)
            .setCancelable(false)
            .setPositiveButton("OK") { _, _ ->
                when (val r = store.checkSetupPin(input.text.toString())) {
                    ConfigStore.PinCheck.Ok -> binding.root.visibility = View.VISIBLE
                    is ConfigStore.PinCheck.Wrong -> {
                        Toast.makeText(this, "Wrong PIN. ${r.attemptsLeft} tries left.", Toast.LENGTH_LONG).show()
                        askPin()
                    }
                    is ConfigStore.PinCheck.LockedOut -> {
                        Toast.makeText(this, "Setup locked for ${r.seconds} s.", Toast.LENGTH_LONG).show()
                        finish()
                    }
                }
            }
            .setNegativeButton("Cancel") { _, _ -> finish() }
            .show()
    }

    // --- form -------------------------------------------------------------------

    private fun fill(c: KioskConfig) {
        binding.serverUrl.setText(c.serverUrl)
        binding.kioskName.setText(c.kioskName)
        binding.pairingStatus.text = if (c.isComplete && store.hasCredential()) "Connected as ${c.deviceId}. Connect again only to replace this kiosk's key." else ""
        binding.deviceId.setText(c.deviceId)
        binding.credential.setText("")
        binding.credential.hint = if (store.hasCredential()) "saved" else "not set"
        binding.serverPin.setText(c.serverPin)
        renderEncryption()

        binding.usage.check(if (c.usage == UsageMode.CHECK_ONLY) binding.usageCheck.id else binding.usageCash.id)
        binding.payElsewhere.setText(c.payElsewhereText)
        binding.welcomeText.setText(c.welcomeText)
        binding.allowPlate.isChecked = c.allowPlateEntry
        binding.showPhotos.isChecked = c.showPhotos

        binding.validatorType.setSelection(validators.indexOf(c.validator).coerceAtLeast(0))
        binding.validatorPort.setText(c.validatorPort)
        binding.channels.setText(c.channels)
        binding.validatorKey.setText(c.validatorKey)

        binding.printerType.setSelection(printers.indexOf(c.printer).coerceAtLeast(0))
        binding.printerPort.setText(c.printerPort)
        binding.printerBaud.setText(c.printerBaud.toString())
        binding.paperWidth.setSelection(widths.indexOf(c.paperWidth).coerceAtLeast(0))
        binding.printerCut.setSelection(cuts.indexOf(c.printerCut).coerceAtLeast(0))
        binding.printerFeed.setText(c.printerFeed.toString())
        binding.receiptHeader.setText(c.receiptHeader)
        binding.receiptFooter.setText(c.receiptFooter)

        binding.scannerType.setSelection(scanners.indexOf(c.scanner).coerceAtLeast(0))
        binding.scannerPort.setText(c.scannerPort)
        binding.scannerBaud.setText(c.scannerBaud.toString())
        binding.cameraFacing.check(if (c.cameraFacing == "back") binding.cameraBack.id else binding.cameraFront.id)

        binding.voiceEnabled.isChecked = c.voiceEnabled
        binding.soundsEnabled.isChecked = c.soundsEnabled
        binding.volume.progress = c.volume.coerceIn(0, 100)
        binding.volumeLabel.text = getString(R.string.volume_label, binding.volume.progress)
        binding.speechRate.progress = (c.speechRate - 50).coerceIn(0, 100)
        binding.speechRateLabel.text = getString(R.string.speech_rate_label, binding.speechRate.progress + 50)

        binding.helpEnabled.isChecked = c.helpEnabled
        binding.helpPhoto.isChecked = c.helpPhoto
        binding.helpVoice.isChecked = c.helpVoice

        binding.language.check(when (c.language) {
            "en" -> binding.languageEn.id
            "sw" -> binding.languageSw.id
            else -> binding.languageSite.id
        })
        binding.newPin.setText("")
        showFields()
    }

    private fun read(): KioskConfig = KioskConfig(
        serverUrl = binding.serverUrl.text.toString().trim().let { typed -> runCatching { ServerAddress.normalize(typed) }.getOrDefault(typed) },
        kioskName = binding.kioskName.text.toString().trim(),
        deviceId = binding.deviceId.text.toString().trim(),
        serverPin = binding.serverPin.text.toString().trim(),
        usage = if (binding.usage.checkedRadioButtonId == binding.usageCheck.id) UsageMode.CHECK_ONLY else UsageMode.CASH,
        payElsewhereText = binding.payElsewhere.text.toString().trim(),
        welcomeText = binding.welcomeText.text.toString().trim(),
        allowPlateEntry = binding.allowPlate.isChecked,
        showPhotos = binding.showPhotos.isChecked,
        validator = validators[binding.validatorType.selectedItemPosition.coerceIn(0, validators.lastIndex)],
        validatorPort = binding.validatorPort.text.toString().trim().ifEmpty { "usb" },
        channels = binding.channels.text.toString().trim(),
        validatorKey = binding.validatorKey.text.toString().trim(),
        printer = printers[binding.printerType.selectedItemPosition.coerceIn(0, printers.lastIndex)],
        printerPort = binding.printerPort.text.toString().trim(),
        printerBaud = binding.printerBaud.text.toString().toIntOrNull() ?: 9600,
        paperWidth = widths[binding.paperWidth.selectedItemPosition.coerceIn(0, widths.lastIndex)],
        printerCut = cuts[binding.printerCut.selectedItemPosition.coerceIn(0, cuts.lastIndex)],
        printerFeed = (binding.printerFeed.text.toString().toIntOrNull() ?: 4).coerceIn(0, 12),
        receiptHeader = binding.receiptHeader.text.toString().trim(),
        receiptFooter = binding.receiptFooter.text.toString().trim(),
        scanner = scanners[binding.scannerType.selectedItemPosition.coerceIn(0, scanners.lastIndex)],
        scannerPort = binding.scannerPort.text.toString().trim(),
        scannerBaud = binding.scannerBaud.text.toString().toIntOrNull() ?: 9600,
        cameraFacing = if (binding.cameraFacing.checkedRadioButtonId == binding.cameraBack.id) "back" else "front",
        voiceEnabled = binding.voiceEnabled.isChecked,
        soundsEnabled = binding.soundsEnabled.isChecked,
        volume = binding.volume.progress,
        speechRate = binding.speechRate.progress + 50,
        helpEnabled = binding.helpEnabled.isChecked,
        helpPhoto = binding.helpPhoto.isChecked,
        helpVoice = binding.helpVoice.isChecked,
        language = when (binding.language.checkedRadioButtonId) {
            binding.languageEn.id -> "en"
            binding.languageSw.id -> "sw"
            else -> ""
        },
    )

    /** Shows only the fields the chosen hardware needs. */
    private fun showFields() {
        val c = read()
        val cash = c.usage == UsageMode.CASH
        binding.validatorType.isEnabled = cash
        binding.esspFields.visibility = if (cash && c.validator == ValidatorType.ESSP) View.VISIBLE else View.GONE
        binding.printerFields.visibility = if (c.printer == PrinterType.NONE || c.printer == PrinterType.FILE) View.GONE else View.VISIBLE
        // A USB printer may be a serial chip inside: then the baud matters too.
        binding.printerBaudRow.visibility = if (c.printer == PrinterType.SERIAL || c.printer == PrinterType.USB) View.VISIBLE else View.GONE
        binding.printerPortLabel.setText(when (c.printer) {
            PrinterType.USB -> R.string.printer_port_usb
            PrinterType.NETWORK -> R.string.printer_port_network
            else -> R.string.printer_port_serial
        })
        binding.scannerFields.visibility = if (c.scanner == ScannerType.SERIAL || c.scanner == ScannerType.USB) View.VISIBLE else View.GONE
        binding.scannerBaudRow.visibility = if (c.scanner == ScannerType.SERIAL) View.VISIBLE else View.GONE
        binding.scannerPortLabel.setText(if (c.scanner == ScannerType.USB) R.string.scanner_port_usb else R.string.scanner_port)
    }

    private fun showStatus() {
        val voice = container.audio.voice
        binding.voiceStatus.text = voice.describe("en") + "\n" + voice.describe("sw") +
            if (container.site.options == SiteOptions()) "" else "\nSome choices below and above are set on the Zirp PC (Settings → Kiosks) and win over this setup."
        // The voice engine starts in the background: read it again until it has.
        if (binding.voiceStatus.text.contains("starting")) {
            binding.voiceStatus.postDelayed({ if (!isFinishing) showStatus() }, 1000)
        }
        val camera = granted(Manifest.permission.CAMERA)
        val mic = granted(Manifest.permission.RECORD_AUDIO)
        val hasCamera = packageManager.hasSystemFeature(PackageManager.FEATURE_CAMERA_ANY)
        binding.permissionStatus.text = listOf(
            if (!hasCamera) "This device has no camera." else "Camera: " + if (camera) "allowed" else "not allowed yet",
            "Microphone: " + if (mic) "allowed" else "not allowed yet",
        ).joinToString(" · ")
        binding.allowPermissions.visibility = if ((camera || !hasCamera) && mic) View.GONE else View.VISIBLE
    }

    // --- kiosk lock -----------------------------------------------------------------

    private fun showLock() {
        val state = KioskLock.state(this)
        val owner = KioskLock.isOwner(this)
        binding.lockCard.visibility = if (state == KioskLock.State.LOCKED) View.GONE else View.VISIBLE
        binding.exitKiosk.visibility = if (state == KioskLock.State.LOCKED) View.VISIBLE else View.GONE
        binding.removeLock.visibility = if (owner) View.VISIBLE else View.GONE
        binding.homeScreen.visibility = if (owner) View.GONE else View.VISIBLE
        binding.homeScreen.isChecked = homeScreen
        if (owner) {
            binding.lockTitle.text = "The kiosk lock is off for now"
            binding.lockText.text = "It comes back when the app or the kiosk restarts."
        } else {
            binding.lockTitle.text = "This kiosk is not locked"
            binding.lockText.text = "It works, but a driver can leave this app and use the tablet. Never leave it alone in public like this.\n" +
                "To lock it: on the Zirp PC, Start menu → Zirp → Lock a payment kiosk (once per kiosk, with a USB cable). " +
                "Until then, switch on the line below and choose Zirp Kiosk as Home app, Always."
        }
    }

    private fun setHomeScreen(on: Boolean) {
        homeScreen = on
        if (on) runCatching { startActivity(Intent(Settings.ACTION_HOME_SETTINGS)) }.onFailure {
            Toast.makeText(this, "Press the Home button and choose Zirp Kiosk, Always.", Toast.LENGTH_LONG).show()
        }
    }

    private fun askRemoveLock() {
        AlertDialog.Builder(this)
            .setTitle("Remove the kiosk lock for good?")
            .setMessage("Do this before uninstalling the app or giving the kiosk another job. Drivers can then leave the app. " +
                "To lock it again you need the Zirp PC and a USB cable.")
            .setPositiveButton("Remove the lock") { _, _ ->
                runCatching { stopLockTask() }
                val done = runCatching { KioskLock.removeOwner(this) }.isSuccess
                Toast.makeText(this, if (done) "The kiosk lock is removed." else "Android refused. A factory reset removes it.", Toast.LENGTH_LONG).show()
                binding.root.postDelayed({ showLock() }, 500)
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun granted(permission: String) = ContextCompat.checkSelfPermission(this, permission) == PackageManager.PERMISSION_GRANTED

    // --- pairing ------------------------------------------------------------------

    /** Reads the setup code with everything this kiosk has: camera, USB or serial scanner, keyboard scanner. */
    private fun startScan(ask: Boolean = true) {
        if (ask && camera.present && !camera.allowed) {
            return requestPermissions(arrayOf(Manifest.permission.CAMERA), PERMISSION_TO_SCAN)
        }
        stopScan()
        val c = read()
        val withCamera = camera.present && camera.allowed
        if (c.scanner == ScannerType.USB || c.scanner == ScannerType.SERIAL) {
            container.reload()     // the running kiosk holds the scanner: let go (it starts again afterwards)
            codeReader = runCatching { Hardware.openScanner(this, c) }.getOrNull()
            codeReader?.let { reader -> codeJob = lifecycleScope.launch { reader.scans.collect(::onScanned) } }
        }
        binding.scanBox.visibility = View.VISIBLE
        binding.scanPreview.visibility = if (withCamera) View.VISIBLE else View.GONE
        binding.scanCode.setText(R.string.scan_code_stop)
        binding.scanHint.text = "On the Zirp PC: Users → Kiosk devices → Show setup code. " + when {
            withCamera -> "Hold the code in front of this kiosk's camera or its ticket scanner."
            codeReader != null -> "Hold the code (or a phone photo of it) in front of the ticket scanner."
            else -> "Scan it with a scanner that types, or type the address below. For this kiosk's own USB scanner, press " +
                "\"${getString(R.string.use_kiosk_hardware)}\" first."
        }
        binding.serverUrl.requestFocus()
        if (withCamera) camera.startScanner(binding.scanPreview, c.cameraFacing, ::onScanned)
    }

    private fun stopScan() {
        camera.stop()
        codeJob?.cancel()
        codeJob = null
        codeReader?.close()
        codeReader = null
        binding.scanBox.visibility = View.GONE
        binding.scanCode.setText(R.string.scan_code)
    }

    private fun onScanned(text: String) {
        val code = try {
            SetupCode.parse(text)
        } catch (e: SetupCode.Refused) {
            if (SetupCode.looksLikeOne(binding.serverUrl.text.toString())) binding.serverUrl.setText("")
            binding.pairingStatus.text = e.message
            return
        }
        stopScan()
        scannedCode = code
        binding.serverUrl.setText(code.servers.first())
        binding.serverPin.setText(code.pin)
        container.audio.sounds.play(Sound.SUCCESS, force = true)
        if (binding.kioskName.text.isNullOrBlank()) {
            binding.pairingStatus.text = "Code read. Give this kiosk a name and press Connect."
            binding.kioskName.requestFocus()
        } else {
            connect()
        }
    }

    /** Asks the Zirp PC to enrol this kiosk and waits for someone to approve it there. */
    private fun connect() {
        stopScan()
        val typed = binding.serverUrl.text.toString()
        val address = runCatching { ServerAddress.normalize(typed) }.getOrElse {
            binding.pairingStatus.text = it.message ?: "Type the Zirp PC's address, for example 192.168.1.10"
            return
        }
        val pin = binding.serverPin.text.toString().trim()
        // An address from the code: the PC's other addresses are tried too.
        val addresses = (listOf(address) + (scannedCode?.servers?.takeIf { address in it } ?: emptyList())).distinct()
        runCatching { addresses.forEach { KioskPairing(it, pin) } }.onFailure {
            binding.pairingStatus.text = "The certificate pin under Advanced is not valid. Scan the code on the Zirp PC again."
            return
        }
        binding.serverUrl.setText(address)
        val name = binding.kioskName.text.toString().trim().ifEmpty { "Cash kiosk" }
        pairingJob?.cancel()
        setPairing(waiting = true)
        binding.pairingStatus.text = "Contacting $address…"
        pairingJob = lifecycleScope.launch {
            try {
                val (pairing, start) = KioskPairing.startAny(addresses, pin, name, appVersion())
                binding.pairingCode.text = start.code
                binding.pairingCode.visibility = View.VISIBLE
                binding.pairingStatus.text = "Reached the Zirp PC. Now, on that PC: Users → Kiosk devices → select \"$name\" → Approve. " +
                    "Approve only if it shows this number:"
                val deadline = System.currentTimeMillis() + start.expiresIn * 1000L
                while (System.currentTimeMillis() < deadline) {
                    delay(2000)
                    val status = try {
                        pairing.poll(start.requestId)
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        null     // a dropped poll on Wi-Fi: keep waiting
                    }
                    when (status?.status) {
                        null, "pending" -> continue
                        "approved" -> return@launch paired(pairing, status, name)
                        "rejected" -> return@launch stopPairing("Rejected on the Zirp PC. Press Connect to ask again.")
                        else -> return@launch stopPairing("The request ended (${status.status}). Press Connect to ask again.")
                    }
                }
                stopPairing("Nobody approved it within ${start.expiresIn / 60} minutes. Press Connect to ask again.")
            } catch (e: CancellationException) {
                throw e
            } catch (e: ApiException) {
                stopPairing(
                    if (e.status == 404) "The Zirp PC answered, but its Zirp version cannot pair kiosks yet. " +
                        "Update Zirp on that PC (1.0.0-rc18 or later), or use Advanced below."
                    else "The Zirp PC refused: ${e.message}",
                )
            } catch (e: Exception) {
                stopPairing(
                    if (e is SecurePortClosed) "The Zirp PC answers, but not on its secure kiosk port ${e.port}. On the Site Server: Users → Kiosk devices → " +
                        "Allow another network… → Open the secure kiosk port. Then press Connect again."
                    else if (e is SSLException) "The PC at $address is not the one this code came from, or its certificate was renewed. " +
                        "Nothing was sent to it. Show the setup code on the Zirp PC again and scan it. (${e.message})"
                    else unreachable(addresses.joinToString(" or "), e),
                )
            }
        }
    }

    /** Approved: keep the identity at once (the credential is given only once), then the attendant finishes setup. */
    private fun paired(pairing: KioskPairing, status: PairingStatus, name: String) {
        val url = pairing.serverUrlFor(status)
        binding.serverUrl.setText(url)
        binding.deviceId.setText(status.deviceId)
        binding.serverPin.setText(pairing.pinFor(status))
        binding.kioskName.setText(status.name.ifBlank { name })
        store.save(read(), status.credential)
        renderEncryption()
        binding.credential.setText("")
        binding.credential.hint = "saved"
        setPairing(waiting = false)
        binding.pairingCode.visibility = View.GONE
        container.audio.sounds.play(Sound.SUCCESS, force = true)
        binding.pairingStatus.text = "Connected as \"${status.name.ifBlank { name }}\" (${status.deviceId}).\n" +
            (if (store.hasSetupPin()) "" else "Choose a setup PIN below, ") + "check the hardware, then press Save."
    }

    /** The saved connection, not what is being typed: that is what the kiosk uses now. */
    private fun renderEncryption() {
        binding.plainCard.visibility = if (store.load().isUnencrypted) View.VISIBLE else View.GONE
    }

    private fun stopPairing(message: String) {
        pairingJob?.cancel()
        pairingJob = null
        setPairing(waiting = false)
        binding.pairingCode.visibility = View.GONE
        binding.pairingStatus.text = message
    }

    private fun setPairing(waiting: Boolean) {
        binding.connect.isEnabled = !waiting
        binding.cancelPairing.visibility = if (waiting) View.VISIBLE else View.GONE
    }

    private fun appVersion(): String = runCatching { packageManager.getPackageInfo(packageName, 0).versionName }.getOrNull() ?: ""

    private fun unreachable(url: String, e: Exception): String =
        "Cannot reach the Zirp PC at $url (${e.message ?: e.javaClass.simpleName}).\n" +
            "Check: this kiosk and the PC are on the same network; the address is the PC's (see Users → Kiosk devices on the PC); " +
            "the Zirp Site Service is running; the PC's firewall allows port ${Regex(":(\\d+)$").find(url)?.groupValues?.get(1) ?: ServerAddress.DEFAULT_PORT} from this kiosk."

    // --- checks and save ------------------------------------------------------------

    private fun validate(c: KioskConfig, forSave: Boolean = true): String? = when {
        !c.serverUrl.startsWith("http://") && !c.serverUrl.startsWith("https://") -> "Type the Zirp PC's address, for example 192.168.1.10"
        c.deviceId.isEmpty() -> "Not connected yet: press Connect and approve this kiosk on the Zirp PC"
        binding.credential.text.isNullOrBlank() && !store.hasCredential() -> "Not connected yet: press Connect and approve this kiosk on the Zirp PC"
        c.usage == UsageMode.CASH && c.validator == ValidatorType.ESSP && EsspCashValidator.parseChannels(c.channels).isEmpty() -> "Channels must look like 1=1000,2=2000"
        c.usage == UsageMode.CASH && c.validator == ValidatorType.ESSP && runCatching { EsspCrypto.parseFixedKey(c.validatorKey) }.isFailure -> "The eSSP key must be 16 hex digits, or blank"
        c.printer == PrinterType.SERIAL && c.printerPort.isBlank() -> "Type the printer port (a /dev/tty… path or usb:VVVV:PPPP)"
        c.printer == PrinterType.NETWORK && c.printerPort.isBlank() -> "Type the printer's network address, for example 192.168.1.50"
        c.scanner == ScannerType.SERIAL && c.scannerPort.isBlank() -> "Type the scanner port (usb, or a /dev/tty… path)"
        c.printer == PrinterType.USB && runCatching { UsbIds.parse(c.printerPort) }.isFailure -> "USB printer: leave it blank, or type its id as VVVV:PPPP (List USB devices shows it)"
        c.scanner == ScannerType.USB && runCatching { UsbIds.parse(c.scannerPort) }.isFailure -> "USB scanner: leave it blank, or type its id as VVVV:PPPP (List USB devices shows it)"
        (c.printer == PrinterType.SERIAL || c.scanner == ScannerType.SERIAL) && listOf(c.printerPort, c.scannerPort).any { usbSpecBad(it) } ->
            "A usb port must look like usb, usb:VVVV or usb:VVVV:PPPP"
        c.serverPin.isNotEmpty() && runCatching { PinnedTls.normalize(c.serverPin) }.isFailure -> "Certificate pin must look like sha256/<44 base64 characters>"
        c.serverPin.isNotEmpty() && !c.serverUrl.startsWith("https://") -> "A certificate pin needs an https:// server URL"
        forSave && binding.newPin.text.isNotEmpty() && !SetupPin.isAcceptable(binding.newPin.text.toString()) -> "Setup PIN must be 6 to 12 digits"
        forSave && binding.newPin.text.isEmpty() && !store.hasSetupPin() -> "Choose a setup PIN (6 to 12 digits)"
        else -> null
    }

    private fun save() {
        val c = read()
        validate(c)?.let { problem(it); return }
        store.save(c, binding.credential.text.toString())
        if (binding.newPin.text.isNotEmpty()) store.setSetupPin(binding.newPin.text.toString())
        container.audio.apply(container.effectiveConfig())
        container.audio.sounds.reload()
        container.reload()
        val needs = mutableListOf<String>()
        if ((c.scanner == ScannerType.CAMERA || c.helpPhoto) && !granted(Manifest.permission.CAMERA)) needs += Manifest.permission.CAMERA
        if (c.helpVoice && !granted(Manifest.permission.RECORD_AUDIO)) needs += Manifest.permission.RECORD_AUDIO
        Toast.makeText(this, "Saved. The kiosk restarts.", Toast.LENGTH_SHORT).show()
        if (needs.isNotEmpty() && (c.helpEnabled || c.scanner == ScannerType.CAMERA)) {
            // Ask once here, with the attendant present, never in front of a driver.
            requestPermissions(needs.toTypedArray(), PERMISSIONS_THEN_FINISH)
        } else {
            finish()
        }
    }

    private fun problem(text: String) {
        binding.result.text = text
        binding.scroll.post { binding.scroll.smoothScrollTo(0, binding.result.top) }
    }

    /** Signs in with what is on screen (or the saved credential) and reads the device record. */
    private fun testConnection() {
        val c = read()
        validate(c, forSave = false)?.let { problem(it); return }
        val typed = binding.credential.text.toString().trim()
        val credential = typed.ifEmpty { store.credential() }
        problem("Connecting to ${c.serverUrl}…")
        lifecycleScope.launch {
            binding.result.text = try {
                val info = HttpKioskApi(c.serverUrl, c.deviceId, { credential }, HttpKioskApi.clientFor(c.serverUrl, c.serverPin)).device()
                "OK: ${info.deviceId} \"${info.name}\" (${info.kind}, attended=${info.attended})\n" +
                    "last note seq ${info.lastNoteSeq}, notes ${info.denominations.joinToString(",")} ${info.currency}"
            } catch (e: CancellationException) {
                throw e
            } catch (e: ApiException) {
                "Refused (${e.status} ${e.code}): ${e.message}"
            } catch (e: Exception) {
                unreachable(c.serverUrl, e)
            }
        }
    }

    /** Prints a sample receipt with the printer settings on screen (not yet saved). */
    private fun testPrint() {
        val c = read()
        if (c.printer == PrinterType.NONE) return problem("Choose a printer first.")
        problem("Printing a test receipt…")
        lifecycleScope.launch {
            val message = try {
                withContext(Dispatchers.IO) {
                    // The running kiosk may hold the port: let go of it (the kiosk screen starts again afterwards).
                    container.reload()
                    val printer = Hardware.openPrinter(this@SetupActivity, c)
                    try {
                        val when_ = SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US).format(Date())
                        val lines = listOf(
                            "TEST RECEIPT", "", "Kiosk: ${c.kioskName.ifBlank { c.deviceId.ifBlank { "not connected" } }}",
                            "Printed: $when_", "Paper: ${c.paperWidth} characters per line",
                            "1234567890".repeat(7).take(c.paperWidth), "", "Not a payment receipt.",
                        )
                        when (val r = printer.print(ReceiptDoc(ReceiptKind.OTHER, lines))) {
                            PrintResult.Printed -> {
                                val status = runCatching { printer.status() }.getOrDefault(PrinterStatus.UNKNOWN)
                                val sensor = if (status == PrinterStatus.UNKNOWN) {
                                    "no reply (normal for printers without status; if nothing printed, the port or baud is wrong)"
                                } else {
                                    status.name.lowercase().replace('_', ' ')
                                }
                                "Sent to the printer: ${Hardware.printerAnswer.ifBlank { "no status check for this printer" }}.\n" +
                                    "Paper sensor: $sensor.\n" +
                                    "The row of digits should fill one line exactly; if it wraps or is short, change Paper.\n" +
                                    "Nothing printed? Hardware check, Find printer, asks every port."
                            }
                            is PrintResult.Failed -> "Printing failed: ${r.reason}"
                        }
                    } finally {
                        printer.close()
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                "Printer not opened: ${e.message ?: e.javaClass.simpleName}"
            }
            problem(message)
        }
    }

    private fun listUsb() {
        val all = runCatching { UsbAccess.describe(this) }.getOrElse { listOf("error: ${it.message}") }
        val printersFound = runCatching { UsbPrinterTransport.list(this) }.getOrElse { listOf("error: ${it.message}") }
        problem(buildString {
            append("USB devices Android sees (type the VVVV:PPPP of the one you want in the port field):\n")
            append(if (all.isEmpty()) "  none: check the cables, and that the board's USB host port is used\n" else all.joinToString("\n", postfix = "\n") { "  $it" })
            append("\nLikely printer (blank port uses the first): ")
            append(if (printersFound.isEmpty()) "none found" else printersFound.joinToString("; "))
            append("\n\nHardware check shows more, and what the scanner sends.")
        })
    }

    private fun usbSpecBad(spec: String) =
        spec.trim().startsWith("usb", ignoreCase = true) && runCatching { UsbIds.parse(spec) }.isFailure

    private fun testVoice() {
        val c = read()
        val audio = container.audio
        audio.setDeviceVolume(c.volume)
        audio.voice.rate = (c.speechRate.coerceIn(50, 200)) / 100f
        audio.sounds.play(Sound.SUCCESS, force = true)
        val language = c.language.ifBlank { "en" }
        binding.root.postDelayed({ audio.voice.say(Prompt.WELCOME, language, force = true) }, 900)
        showStatus()
    }

    private fun onSelect(spinner: android.widget.Spinner, block: () -> Unit) {
        spinner.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) = block()
            override fun onNothingSelected(parent: AdapterView<*>?) = Unit
        }
    }

    private fun seekLabel(show: (Int) -> Unit) = object : SeekBar.OnSeekBarChangeListener {
        override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) = show(progress)
        override fun onStartTrackingTouch(seekBar: SeekBar?) = Unit
        override fun onStopTrackingTouch(seekBar: SeekBar?) = Unit
    }

    private companion object {
        const val PERMISSIONS = 7
        const val PERMISSIONS_THEN_FINISH = 8
        const val PERMISSION_TO_SCAN = 9
    }
}
