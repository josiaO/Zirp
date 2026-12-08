package com.zirp.kiosk.ui

import android.app.ActivityManager
import android.app.admin.DevicePolicyManager
import android.graphics.Typeface
import android.os.Bundle
import android.util.Log
import android.util.TypedValue
import android.view.InputDevice
import android.view.KeyEvent
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.zirp.kiosk.AutoCloseableScanner
import com.zirp.kiosk.Hardware
import com.zirp.kiosk.R
import com.zirp.kiosk.TAG
import com.zirp.kiosk.config.ScannerType
import com.zirp.kiosk.container
import com.zirp.kiosk.hal.vendor.printer.EscPosPrinter
import com.zirp.kiosk.hal.vendor.scanner.SerialQrScanner
import com.zirp.kiosk.hal.vendor.scanner.UsbQrScanner
import com.zirp.kiosk.hal.vendor.serial.LineSettings
import com.zirp.kiosk.hal.vendor.serial.RootSerialPort
import com.zirp.kiosk.hal.vendor.serial.SerialTransport
import com.zirp.kiosk.hal.vendor.serial.UsbAccess
import com.zirp.kiosk.hal.vendor.serial.UsbIds
import com.zirp.kiosk.hal.vendor.serial.UsbPrinterTransport
import com.zirp.kiosk.hal.vendor.serial.UsbSerialTransport
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * What the board really has, without a computer: every USB device with its interfaces,
 * Android's input devices, the board's serial ports, root and kiosk-lock state, and a
 * live test that shows exactly what a scanner sends (keys, or raw USB / serial bytes
 * in hex) and the code the kiosk would read from it.
 *
 * The report is also saved to the app's files folder, to pull from a computer:
 *     adb pull /sdcard/Android/data/com.zirp.kiosk/files/hardware-check.txt
 */
class HardwareCheckActivity : AppCompatActivity() {
    private lateinit var report: TextView
    private lateinit var live: TextView
    private lateinit var state: TextView
    private lateinit var keysButton: Button
    private lateinit var directButton: Button
    private lateinit var findScannerButton: Button
    private lateinit var findPrinterButton: Button
    /** Find scanner: one listener per port, by port name. */
    private var finders: List<Pair<String, AutoCloseableScanner>> = emptyList()
    private var findJobs: List<Job> = emptyList()
    private var printerSearch: Job? = null
    private val lines = ArrayDeque<String>()
    private var listeningKeys = false
    private var reader: AutoCloseableScanner? = null
    private var readerJob: Job? = null
    private val time = SimpleDateFormat("HH:mm:ss.SSS", Locale.US)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(24), dp(24), dp(24))
            setBackgroundColor(ContextCompat.getColor(context, R.color.surface))
        }
        root.addView(text("Hardware check", 28f, bold = true))
        root.addView(text(
            "1. Refresh lists what Android sees. A device that is not in the USB list is not reaching the board: " +
                "check its cable and that it goes to a USB host port.\n" +
                "2. Keyboard test: scan a QR. If lines appear, choose \"keyboard mode\" in setup.\n" +
                "3. Direct test: reads the scanner over USB (or the serial port set in setup) itself. If you see bytes " +
                "and a CODE line, choose \"USB scanner read directly\" (or serial).\n" +
                "No lines in either test: the scanner is not sending (no power, wrong cable, or turned off).\n" +
                "4. Find scanner listens on every port at once (board serial ports, USB serial chips, USB scanners), " +
                "trying the common speeds: scan a QR two or three times and it says which port and speed to set.\n" +
                "5. Find printer asks every port for a printer status at every common speed and prints a line on the one that answers.",
            15f,
        ))
        val buttons = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        buttons.addView(button("Refresh") { refresh() })
        keysButton = button("Keyboard test") { toggleKeys() }.also(buttons::addView)
        directButton = button("Direct test") { toggleDirect() }.also(buttons::addView)
        buttons.addView(button("Clear") { lines.clear(); live.text = "" })
        root.addView(buttons)
        val finds = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        findScannerButton = button("Find scanner") { toggleFindScanner() }.also(finds::addView)
        findPrinterButton = button("Find printer") { findPrinter() }.also(finds::addView)
        root.addView(finds)
        state = text("", 15f, bold = true).also { it.setTextColor(ContextCompat.getColor(this, R.color.accent_dark)) }
        root.addView(state)
        root.addView(text("Live", 20f, bold = true, top = 12))
        live = mono().also(root::addView)
        root.addView(text("Report", 20f, bold = true, top = 16))
        report = mono().also(root::addView)
        setContentView(ScrollView(this).apply { addView(root) })
        refresh()
    }

    override fun onPause() {
        stopDirect()
        stopFind()
        printerSearch?.cancel()
        listeningKeys = false
        keysButton.text = "Keyboard test"
        save()
        super.onPause()
    }

    // --- report ---------------------------------------------------------------------

    private fun refresh() {
        report.text = buildString {
            append("App ").append(packageManager.getPackageInfo(packageName, 0).versionName)
            append(" · Android ").append(android.os.Build.VERSION.RELEASE).append(" (API ").append(android.os.Build.VERSION.SDK_INT).append(")")
            append(" · ").append(android.os.Build.MANUFACTURER).append(' ').append(android.os.Build.MODEL).append("\n")
            val config = container.configStore.load()
            append("Setup: printer ").append(config.printer.name.lowercase()).append(" '").append(config.printerPort).append("'")
            append(" baud ").append(config.printerBaud)
            append(" · scanner ").append(config.scanner.name.lowercase()).append(" '").append(config.scannerPort).append("'\n\n")

            append("USB devices\n")
            val usb = runCatching { UsbAccess.describe(this@HardwareCheckActivity) }.getOrElse { listOf("error: ${it.message}") }
            append(if (usb.isEmpty()) "  none\n" else usb.joinToString("\n", postfix = "\n") { "  $it" })

            append("\nInput devices (keyboards, touch screens, scanners in keyboard mode)\n")
            for (id in InputDevice.getDeviceIds()) {
                val d = InputDevice.getDevice(id) ?: continue
                append("  ").append(d.name)
                if (d.vendorId != 0) append("  %04x:%04x".format(d.vendorId, d.productId))
                append("  ").append(sources(d.sources))
                if (d.isVirtual) append(" (virtual)")
                append("\n")
            }

            append("\nSerial ports on the board\n")
            val ports = boardPorts()
            if (ports.isEmpty()) append("  none visible\n")
            ports.forEach { f ->
                append("  ").append(f.path).append(if (f.canRead() && f.canWrite()) "  readable by the app" else "  needs root").append("\n")
            }
            val su = listOf("/system/xbin/su", "/system/bin/su", "/sbin/su", "/su/bin/su").filter { File(it).exists() }
            append("  root (su): ").append(if (su.isEmpty()) "not found: board ports cannot be used, use USB" else su.joinToString()).append("\n")

            val dpm = getSystemService(DevicePolicyManager::class.java)
            val lock = getSystemService(ActivityManager::class.java).lockTaskModeState
            append("\nKiosk lock: ").append(if (dpm.isDeviceOwnerApp(packageName)) "device owner" else "not device owner")
            append(", lock task ").append(if (lock == ActivityManager.LOCK_TASK_MODE_NONE) "off" else "on")
            append("\n  (USB permission dialogs need the lock off: Exit kiosk mode in setup first, then allow, then tick \"Use by default\")\n")
        }
        save()
    }

    private fun sources(s: Int): String = listOfNotNull(
        "keyboard".takeIf { s and InputDevice.SOURCE_KEYBOARD == InputDevice.SOURCE_KEYBOARD },
        "touch screen".takeIf { s and InputDevice.SOURCE_TOUCHSCREEN == InputDevice.SOURCE_TOUCHSCREEN },
        "mouse".takeIf { s and InputDevice.SOURCE_MOUSE == InputDevice.SOURCE_MOUSE },
        "buttons".takeIf { s and InputDevice.SOURCE_DPAD == InputDevice.SOURCE_DPAD },
    ).joinToString(", ").ifEmpty { "source 0x%x".format(s) }

    private fun save() {
        runCatching {
            val dir = getExternalFilesDir(null) ?: filesDir
            File(dir, "hardware-check.txt").writeText(report.text.toString() + "\n\nLive\n" + live.text)
        }
    }

    // --- live tests -----------------------------------------------------------------

    private fun toggleKeys() {
        listeningKeys = !listeningKeys
        keysButton.text = if (listeningKeys) "Stop keyboard test" else "Keyboard test"
        state.text = if (listeningKeys) "Keyboard test: scan a QR code now." else ""
        if (listeningKeys) add("keyboard test started")
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (!listeningKeys || event.keyCode == KeyEvent.KEYCODE_BACK) return super.dispatchKeyEvent(event)
        if (event.action == KeyEvent.ACTION_DOWN) {
            val ch = event.unicodeChar
            val shown = when {
                event.keyCode == KeyEvent.KEYCODE_ENTER || event.keyCode == KeyEvent.KEYCODE_NUMPAD_ENTER -> "Enter"
                event.keyCode == KeyEvent.KEYCODE_TAB -> "Tab"
                ch != 0 && !Character.isISOControl(ch) -> "'" + String(Character.toChars(ch)) + "'"
                else -> KeyEvent.keyCodeToString(event.keyCode)
            }
            add("key $shown from ${event.device?.name ?: "device ${event.deviceId}"}${if (event.device?.isVirtual == true) " (virtual)" else ""}")
        }
        return true
    }

    private fun boardPorts(): List<File> = File("/dev").listFiles { f -> SERIAL.matches(f.name) }?.sortedBy { it.name }.orEmpty()

    // --- find scanner: listen everywhere --------------------------------------------------

    private fun toggleFindScanner() {
        if (finders.isNotEmpty()) return stopFind()
        stopDirect()
        container.reload()
        val config = container.configStore.load()
        val baud = config.scannerBaud
        val skip = config.validatorPort.trim()
        val list = mutableListOf<Pair<String, AutoCloseableScanner>>()
        for (f in boardPorts()) {
            val path = f.path
            if (path == skip) continue
            list += path to AutoCloseableScanner(SerialQrScanner({ RootSerialPort(path, LineSettings(baud)) }, {}, { b, n -> raw(b, n, path) }, baud))
        }
        val serialChips = runCatching { UsbAccess.manager(this).deviceList.values.filter(UsbAccess::isSerial) }.getOrDefault(emptyList())
        for (device in serialChips) {
            if (device.vendorId == UsbAccess.FTDI_VENDOR_ID) continue        // the note reader
            val name = "USB serial ${UsbAccess.short(device)}"
            list += name to AutoCloseableScanner(SerialQrScanner({ UsbSerialTransport.open(this, device, LineSettings(baud)) }, {}, { b, n -> raw(b, n, name) }, baud))
        }
        list += "USB scanner" to AutoCloseableScanner(UsbQrScanner(this, UsbIds(null, null), log = {}, raw = { b, n -> raw(b, n, "USB scanner") }, skipSerial = true))
        finders = list
        findJobs = list.map { (name, scanner) -> lifecycleScope.launch { scanner.scans.collect { add("CODE from $name: $it  <- set the scanner to this port") } } }
        findScannerButton.text = "Stop finding"
        add("find scanner: listening on ${list.joinToString { it.first }}. Scan a QR code, two or three times.")
        tickState()
    }

    private fun stopFind() {
        findJobs.forEach { it.cancel() }
        findJobs = emptyList()
        finders.forEach { runCatching { it.second.close() } }
        finders = emptyList()
        if (::findScannerButton.isInitialized) findScannerButton.text = "Find scanner"
        if (::state.isInitialized && !listeningKeys && reader == null) state.text = ""
    }

    // --- find printer: ask everywhere -----------------------------------------------------

    private fun findPrinter() {
        if (printerSearch?.isActive == true) return
        stopDirect()
        stopFind()
        container.reload()
        val config = container.configStore.load()
        val skip = config.validatorPort.trim()
        add("find printer: asking every port at ${LineSettings.COMMON_BAUDS.joinToString()} baud (the note reader's port is skipped)")
        findPrinterButton.isEnabled = false
        printerSearch = lifecycleScope.launch(Dispatchers.IO) {
            val found = mutableListOf<String>()
            for (f in boardPorts()) {
                if (f.path == skip) continue
                askPrinter(f.path, "Printer: serial, port ${f.path}", printAnyway = false, config.printerBaud) {
                    RootSerialPort(f.path, LineSettings(config.printerBaud))
                }?.let(found::add)
            }
            for (device in runCatching { UsbPrinterTransport.candidates(this@HardwareCheckActivity, null) }.getOrDefault(emptyList())) {
                val ids = "%04x:%04x".format(device.vendorId, device.productId)
                askPrinter("USB ${UsbAccess.short(device)}", "Printer: USB, port $ids", printAnyway = UsbAccess.isPrinter(device), config.printerBaud) {
                    UsbPrinterTransport.open(this@HardwareCheckActivity, device, LineSettings(config.printerBaud))
                }?.let(found::add)
            }
            runOnUiThread {
                add(if (found.isEmpty()) "find printer: no port answered. Check the printer's power and cable; a printer without status replies " +
                    "can still print: try Test print on each port." else "find printer: done. In setup: " + found.joinToString(" or "))
                findPrinterButton.isEnabled = true
            }
        }
    }

    /** Asks one port for a printer status; on an answer (or a USB printer that never answers) prints a line there. */
    private fun askPrinter(name: String, setting: String, printAnyway: Boolean, configured: Int, open: () -> SerialTransport): String? {
        val t = try {
            open()
        } catch (e: Exception) {
            runOnUiThread { add("$name: cannot open (${e.message})") }
            return null
        }
        try {
            val baud = runCatching { EscPosPrinter.findBaud(t, configured) }.getOrNull()
            if (baud == null && !printAnyway) {
                runOnUiThread { add("$name: no printer answer") }
                return null
            }
            val result = if (baud != null) "$setting, baud $baud" else "$setting (it does not answer status; check the paper came out)"
            runOnUiThread { add("$name: ${if (baud != null) "PRINTER answers at $baud baud" else "a USB printer"}: printing a line on it") }
            t.write(byteArrayOf(0x1B, 0x40) + "Zirp hardware check\n$result\n\n\n\n\n".toByteArray(Charsets.US_ASCII) + byteArrayOf(0x1D, 0x56, 0x42, 0))
            return result
        } catch (e: Exception) {
            runOnUiThread { add("$name: ${e.message}") }
            return null
        } finally {
            runCatching { t.close() }
        }
    }

    // --- direct test ----------------------------------------------------------------------

    private fun toggleDirect() {
        if (reader != null) return stopDirect()
        stopFind()
        val config = container.configStore.load()
        // The running kiosk holds its devices: let go (the kiosk screen starts again afterwards).
        container.reload()
        val test = if (config.scanner == ScannerType.SERIAL) config else config.copy(scanner = ScannerType.USB, scannerPort = if (config.scanner == ScannerType.USB) config.scannerPort else "")
        val opened = runCatching { Hardware.openScanner(this, test) { bytes, n -> raw(bytes, n) } }.getOrElse {
            add("cannot start: ${it.message}")
            return
        } ?: return add("no scanner to read")
        reader = opened
        directButton.text = "Stop direct test"
        add("direct test started (${if (test.scanner == ScannerType.SERIAL) "serial ${test.scannerPort}" else "USB ${test.scannerPort.ifBlank { "find it" }}"})")
        readerJob = lifecycleScope.launch { opened.scans.collect { add("CODE: $it") } }
        tickState()
    }

    private fun tickState() {
        val r = reader
        state.text = when {
            r != null -> "Reader: ${r.state}"
            finders.isNotEmpty() -> finders.joinToString("\n") { (name, s) -> "$name: ${s.state}" }
            else -> return
        }
        state.postDelayed({ tickState() }, 1000)
    }

    private fun stopDirect() {
        readerJob?.cancel()
        readerJob = null
        reader?.close()
        reader = null
        if (::directButton.isInitialized) directButton.text = "Direct test"
        if (::state.isInitialized && !listeningKeys && finders.isEmpty()) state.text = ""
    }

    private fun raw(bytes: ByteArray, n: Int, from: String? = null) {
        val hex = (0 until n).joinToString(" ") { "%02x".format(bytes[it]) }
        val ascii = (0 until n).map { (bytes[it].toInt() and 0xFF).let { c -> if (c in 0x20..0x7E) c.toChar() else '.' } }.joinToString("")
        runOnUiThread { add("${from?.let { "$it " } ?: ""}bytes[$n] $hex  |$ascii|") }
    }

    private fun add(line: String) {
        val entry = "${time.format(Date())}  $line"
        Log.i(TAG, "hardware check: $line")
        lines.addLast(entry)
        while (lines.size > 200) lines.removeFirst()
        live.text = lines.joinToString("\n")
    }

    // --- small view helpers -----------------------------------------------------------

    private fun dp(value: Int) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value.toFloat(), resources.displayMetrics).toInt()

    private fun text(value: String, size: Float, bold: Boolean = false, top: Int = 4) = TextView(this).apply {
        text = value
        setTextSize(TypedValue.COMPLEX_UNIT_SP, size)
        setTextColor(ContextCompat.getColor(context, R.color.ink))
        if (bold) setTypeface(typeface, Typeface.BOLD)
        setPadding(0, dp(top), 0, dp(4))
    }

    private fun mono() = TextView(this).apply {
        typeface = Typeface.MONOSPACE
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
        setTextColor(ContextCompat.getColor(context, R.color.ink))
        setTextIsSelectable(true)
        setBackgroundResource(R.drawable.sheet)
        setPadding(dp(12), dp(10), dp(12), dp(10))
    }

    private fun button(label: String, onClick: () -> Unit) = Button(this).apply {
        text = label
        isAllCaps = false
        setOnClickListener { onClick() }
        layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
    }

    private companion object {
        val SERIAL = Regex("^tty(S|USB|ACM|HS|MT|AMA|GS)[0-9]+$")
    }
}
