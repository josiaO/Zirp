package com.zirp.kiosk

import android.app.Application
import android.content.Context
import android.util.Log
import com.zirp.kiosk.api.HttpKioskApi
import com.zirp.kiosk.api.KioskApi
import com.zirp.kiosk.api.SiteKiosk
import com.zirp.kiosk.api.SiteStore
import com.zirp.kiosk.audio.KioskAudio
import com.zirp.kiosk.audio.MediaFiles
import com.zirp.kiosk.config.ConfigStore
import com.zirp.kiosk.config.KioskConfig
import com.zirp.kiosk.config.KioskLook
import com.zirp.kiosk.config.PrinterType
import com.zirp.kiosk.config.ScannerType
import com.zirp.kiosk.config.UsageMode
import com.zirp.kiosk.config.ValidatorType
import com.zirp.kiosk.flow.KioskController
import com.zirp.kiosk.hal.CashValidator
import com.zirp.kiosk.hal.PrintResult
import com.zirp.kiosk.hal.PrinterStatus
import com.zirp.kiosk.hal.QrScanner
import com.zirp.kiosk.hal.ReceiptDoc
import com.zirp.kiosk.hal.ReceiptPrinter
import com.zirp.kiosk.hal.StartupReport
import com.zirp.kiosk.hal.ValidatorCapabilities
import com.zirp.kiosk.hal.ValidatorCounters
import com.zirp.kiosk.hal.ValidatorEvent
import com.zirp.kiosk.hal.ValidatorStatus
import com.zirp.kiosk.hal.sim.SimulatedPrinter
import com.zirp.kiosk.hal.sim.SimulatedValidator
import com.zirp.kiosk.hal.vendor.essp.EsspCashValidator
import com.zirp.kiosk.hal.vendor.essp.EsspCrypto
import com.zirp.kiosk.hal.vendor.printer.EscPosPrinter
import com.zirp.kiosk.hal.vendor.printer.PrinterOptions
import com.zirp.kiosk.hal.vendor.scanner.ScannerGroup
import com.zirp.kiosk.hal.vendor.scanner.SerialQrScanner
import com.zirp.kiosk.hal.vendor.scanner.UsbQrScanner
import com.zirp.kiosk.hal.vendor.serial.UsbAccess
import com.zirp.kiosk.hal.vendor.serial.UsbIds
import com.zirp.kiosk.hal.vendor.serial.LineSettings
import com.zirp.kiosk.hal.vendor.serial.NetworkTransport
import com.zirp.kiosk.hal.vendor.serial.RootSerialPort
import com.zirp.kiosk.hal.vendor.serial.SerialTransport
import com.zirp.kiosk.hal.vendor.serial.UsbPrinterTransport
import com.zirp.kiosk.hal.vendor.serial.UsbSerialTransport
import com.zirp.kiosk.journal.JournalDatabase
import com.zirp.kiosk.journal.RoomNoteJournal
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emptyFlow
import java.io.File

const val TAG = "ZirpKiosk"

class KioskApplication : Application() {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this)
        KioskLook.apply(container.site.options.look)
        // Text-to-speech takes a moment to start: begin now, so the first driver is greeted.
        container.audio.voice
    }
}

val Context.container: AppContainer get() = (applicationContext as KioskApplication).container

/** One controller and one set of hardware for the whole process, rebuilt when setup changes. */
class AppContainer(private val context: Context) {
    val configStore = ConfigStore(context)

    private val siteStore = SiteStore(MediaFiles.siteDir(context))

    /** Voice files and options from the PC, as last collected. */
    @Volatile
    var site: SiteKiosk = siteStore.load()
        private set

    /** Setup's settings with the PC's options on top: what the kiosk runs with. */
    fun effectiveConfig(): KioskConfig = configStore.load().withSite(site.options)

    /** Collects what changed on the PC. Returns true when the options did. Call off the main thread. */
    suspend fun syncSite(api: KioskApi): Boolean {
        val before = site.options
        site = siteStore.sync(api)
        audio.sounds.reload()
        return site.options != before
    }

    /** Alert sounds and the voice guide, for every screen. */
    val audio = KioskAudio(context)

    /** Outlives screens: a cash operation must never be cancelled because an activity went away. */
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private val journal by lazy { RoomNoteJournal(JournalDatabase.open(context)) }

    /** Bumped by setup; the kiosk screen restarts when it sees a new value. */
    @Volatile
    var generation: Int = 0
        private set

    /** Set from setup to leave lock task until the next restart. */
    @Volatile
    var lockTaskSuspended = false

    private var runtime: KioskRuntime? = null

    /** Builds the runtime on first use. Opening hardware can block: call off the main thread. */
    @Synchronized
    fun runtime(): KioskRuntime {
        runtime?.let { return it }
        val config = effectiveConfig()
        check(config.isComplete) { "Not configured. Long-press the header to open setup." }
        check(configStore.hasCredential()) { "No device credential. Long-press the header to open setup." }
        return KioskRuntime.build(context, config, configStore::credential, journal).also { runtime = it }
    }

    /** Setup changed: close the hardware and make the kiosk screen start again. */
    @Synchronized
    fun reload() {
        discard()
        generation++
    }

    /** Start-up failed: close the hardware so the next attempt opens it fresh. */
    @Synchronized
    fun discard() {
        runtime?.close()
        runtime = null
    }
}

class KioskRuntime(
    val config: KioskConfig,
    val controller: KioskController,
    /** The Site Service, for calls outside the cash flow (help). */
    val api: KioskApi,
    /** Non-null with the simulated note reader: the screen shows buttons that play the driver. */
    val simulated: SimulatedValidator?,
    /** A serial or USB scanner, if configured; keyboard and camera scanners are read by the activity instead. */
    val scanner: QrScanner?,
    private val closeables: List<AutoCloseable>,
) : AutoCloseable {
    override fun close() {
        closeables.forEach { runCatching { it.close() } }
    }

    companion object {
        private val log: (String) -> Unit = { Log.i(TAG, it) }

        fun build(context: Context, config: KioskConfig, credential: () -> String, journal: RoomNoteJournal): KioskRuntime {
            val api = HttpKioskApi(config.serverUrl, config.deviceId, credential, HttpKioskApi.clientFor(config.serverUrl, config.serverPin))
            val opened = mutableListOf<AutoCloseable>()
            try {
                val scanner = Hardware.openScanner(context, config)?.also { opened += it }
                var simulated: SimulatedValidator? = null
                val validator: CashValidator = when {
                    config.usage == UsageMode.CHECK_ONLY || config.validator == ValidatorType.NONE -> NoNoteReader
                    config.validator == ValidatorType.SIMULATED -> SimulatedValidator().also { simulated = it; opened += it }
                    else -> {
                        val channels = EsspCashValidator.parseChannels(config.channels)
                        require(channels.isNotEmpty()) { "Note reader channels are empty or malformed: ${config.channels}" }
                        val fixedKey = EsspCrypto.parseFixedKey(config.validatorKey)
                        val port = Hardware.openPort(context, config.validatorPort, LineSettings.ESSP, forValidator = true)
                        EsspCashValidator(port, channels, fixedKey = fixedKey, log = log).also { opened += it }
                    }
                }
                val printer = Hardware.openPrinter(context, config).also { opened += it }
                return KioskRuntime(config, KioskController(api, journal, validator, printer), api, simulated, scanner, opened)
            } catch (e: Exception) {
                opened.forEach { runCatching { it.close() } }
                throw e
            }
        }
    }
}

/** Opens the devices setup names. Also used by setup's Test print. */
object Hardware {
    private val log: (String) -> Unit = { Log.i(TAG, it) }

    fun printerOptions(config: KioskConfig) = PrinterOptions(
        width = config.paperWidth.coerceIn(16, 64),
        cut = runCatching { PrinterOptions.Cut.valueOf(config.printerCut) }.getOrDefault(PrinterOptions.Cut.FULL),
        feedLines = config.printerFeed.coerceIn(0, 12),
        header = config.lines(config.receiptHeader),
        footer = config.lines(config.receiptFooter),
        // A network printer that does not answer status would hold the socket for nothing.
        askStatus = config.printer != PrinterType.NETWORK,
    )

    fun openPrinter(context: Context, config: KioskConfig): ReceiptPrinter {
        val options = printerOptions(config)
        val address = config.printerPort.trim()
        return when (config.printer) {
            PrinterType.NONE -> NoPrinter
            PrinterType.FILE -> SimulatedPrinter(File(context.filesDir, "printed-receipts.txt"))
            // Both open on first print (a printer switched on after the kiosk still works) and find
            // the speed the printer really listens at, whatever setup says.
            PrinterType.SERIAL -> {
                require(address.isNotEmpty()) { "Printer port is empty: a /dev/tty path or usb:VVVV:PPPP" }
                EscPosPrinter(LazyTransport { withBaud(openPort(context, address, LineSettings(config.printerBaud), forValidator = false), config) }, log, options)
            }
            PrinterType.NETWORK -> EscPosPrinter(NetworkTransport.parse(address), log, options)
            PrinterType.USB -> {
                val ids = UsbIds.parse(address)
                EscPosPrinter(LazyTransport { openUsbPrinter(context, config, ids) }, log, options)
            }
        }
    }

    /**
     * A named USB printer, or, with the port blank, the first USB device that answers a printer
     * status request (so a scanner's serial chip is never taken for the printer). When none
     * answers, the best guess as before: printers that never reply still print.
     */
    private fun openUsbPrinter(context: Context, config: KioskConfig, ids: UsbIds): SerialTransport {
        val settings = LineSettings(config.printerBaud)
        if (!ids.auto) return withBaud(UsbPrinterTransport.open(context, ids, settings, log, avoid = scannerIds(config)), config)
        val devices = UsbPrinterTransport.candidates(context, avoid = scannerIds(config))
        if (devices.isEmpty()) throw java.io.IOException("no USB printer found. Is it on and plugged in? List USB devices shows what Android sees")
        var fallback: SerialTransport? = null
        var fallbackName = ""
        var failure: Exception? = null
        for (device in devices) {
            val t = try {
                UsbPrinterTransport.open(context, device, settings, log)
            } catch (e: Exception) {
                failure = failure ?: e
                continue
            }
            val baud = runCatching { EscPosPrinter.findBaud(t, config.printerBaud, log) }.getOrNull()
            if (baud != null) {
                fallback?.close()
                printerAnswer = answer(baud, config) + " (${UsbAccess.short(device)})"
                return t
            }
            if (fallback == null) { fallback = t; fallbackName = UsbAccess.short(device) } else t.close()
        }
        fallback ?: throw (failure ?: java.io.IOException("no USB printer could be opened"))
        printerAnswer = "no USB device answered like a printer; printing to $fallbackName, the best guess. " +
            "If nothing prints, type the printer's VVVV:PPPP from List USB devices"
        return fallback
    }

    private fun answer(found: Int?, config: KioskConfig) = when (found) {
        null -> "the printer did not answer a status request (a printer without status replies, or not the printer's port)"
        config.printerBaud -> "the printer answered at $found baud"
        else -> "the printer answered at $found baud, not ${config.printerBaud}: set Baud to $found in setup"
    }

    /** What the last printer opened answered: shown by setup's Test print. */
    @Volatile var printerAnswer: String = ""
        private set

    /** Finds the printer's real speed on a port that has one (the found speed is used until the port closes). */
    private fun withBaud(transport: SerialTransport, config: KioskConfig): SerialTransport {
        val found = runCatching { EscPosPrinter.findBaud(transport, config.printerBaud, log) }.getOrNull()
        printerAnswer = answer(found, config)
        return transport
    }

    /**
     * The serial or USB scanner setup names, or null when the screen reads it (keyboard,
     * camera) or there is none. Never throws: the scanner opens when it can, so a missing
     * scanner does not stop the kiosk taking cash.
     */
    fun openScanner(context: Context, config: KioskConfig, raw: ((ByteArray, Int) -> Unit)? = null): AutoCloseableScanner? = when (config.scanner) {
        ScannerType.SERIAL -> if (config.scannerPort.isBlank()) null else serialScanner(context, config, raw)
        ScannerType.USB -> UsbQrScanner(
            context, UsbIds.parse(config.scannerPort), avoid = printerIds(config), log = log, raw = raw, baud = config.scannerBaud,
            avoidDevice = { usbPrinterDevice(context, config) },
        ).let(::AutoCloseableScanner)
        else -> null
    }

    /**
     * A serial scanner. When the port names a USB serial chip the board has several of
     * (same ids, no @socket), it listens on each and keeps the one a code comes from; the
     * port and speed that worked are saved in setup, so the next start goes straight to it.
     */
    private fun serialScanner(context: Context, config: KioskConfig, raw: ((ByteArray, Int) -> Unit)?): AutoCloseableScanner {
        val spec = config.scannerPort.trim()
        val settings = LineSettings(config.scannerBaud)
        val ids = if (spec.startsWith("usb", ignoreCase = true)) UsbIds.parse(spec) else null
        val alike = if (ids == null || ids.socket != null) emptyList() else usbSerialDevices(context).filter { d ->
            if (ids.auto) d.vendorId != UsbAccess.FTDI_VENDOR_ID && !UsbAccess.isPrinter(d) else ids.matches(d)
        }
        val members = if (alike.size > 1) {
            alike.map { d -> UsbAccess.spec(d) to SerialQrScanner({ UsbSerialTransport.open(context, d, settings) }, log, raw, baud = config.scannerBaud) }
        } else {
            listOf(spec to SerialQrScanner({ openPort(context, spec, settings, forValidator = false) }, log, raw, baud = config.scannerBaud))
        }
        return AutoCloseableScanner(ScannerGroup(members) { port, baud -> rememberScanner(context, port, baud) })
    }

    private fun usbSerialDevices(context: Context) =
        UsbAccess.manager(context).deviceList.values.filter(UsbAccess::isSerial).sortedBy { it.deviceName }

    /** Saves the scanner's port and speed in setup once a scan proved them (nothing else changes). */
    fun rememberScanner(context: Context, port: String, baud: Int) {
        val store = ConfigStore(context)
        val c = store.load()
        if (c.scanner != ScannerType.SERIAL || (c.scannerPort.trim() == port && c.scannerBaud == baud)) return
        store.save(c.copy(scannerPort = port, scannerBaud = baud), null)
        log("scanner found on $port at $baud baud: saved in setup")
    }

    /** The device a USB printer set to "find it" would use, so the scanner never takes it. */
    private fun usbPrinterDevice(context: Context, config: KioskConfig): String? =
        if (config.printer != PrinterType.USB) null
        else runCatching { UsbPrinterTransport.find(context, UsbIds.parse(config.printerPort)).deviceName }.getOrNull()

    private fun printerIds(config: KioskConfig) =
        if (config.printer == PrinterType.USB) runCatching { UsbIds.parse(config.printerPort) }.getOrNull()?.takeIf { !it.auto } else null

    private fun scannerIds(config: KioskConfig) =
        if (config.scanner == ScannerType.USB) runCatching { UsbIds.parse(config.scannerPort) }.getOrNull()?.takeIf { !it.auto } else null

    /**
     * "usb" (the note reader: its FTDI chip; a scanner: any other USB serial device),
     * "usb:VVVV" or "usb:VVVV:PPPP" (hex ids), or a /dev/tty path (needs root).
     */
    fun openPort(context: Context, port: String, settings: LineSettings, forValidator: Boolean): SerialTransport {
        val spec = port.trim()
        if (!spec.startsWith("usb", ignoreCase = true)) return RootSerialPort(spec, settings, log)
        val ids = UsbIds.parse(spec)
        return when {
            !ids.auto -> UsbSerialTransport.open(
                context,
                usbSerialDevices(context).firstOrNull(ids::matches) ?: throw java.io.IOException("no USB serial device ${ids.text()} is plugged in"),
                settings,
            )
            forValidator -> UsbSerialTransport.open(context, settings, vendorId = UsbAccess.FTDI_VENDOR_ID)
            else -> UsbSerialTransport.open(context, settings, excludeVendorId = UsbAccess.FTDI_VENDOR_ID)
        }
    }
}

/** A scanner the runtime owns and closes; [state] says what it is doing, for setup and the hardware check. */
class AutoCloseableScanner(private val inner: QrScanner) : QrScanner by inner, AutoCloseable {
    val state: String get() = when (inner) {
        is UsbQrScanner -> inner.state
        is SerialQrScanner -> inner.state
        is ScannerGroup -> inner.state
        else -> "running"
    }

    override fun close() {
        (inner as? java.io.Closeable)?.close()
    }
}

/** Opens its transport on first use and again after a failure. */
private class LazyTransport(private val open: () -> SerialTransport) : SerialTransport {
    private var inner: SerialTransport? = null

    @Synchronized
    private fun get(): SerialTransport = inner ?: open().also { inner = it }

    @Synchronized
    override fun write(bytes: ByteArray) {
        try {
            get().write(bytes)
        } catch (e: Exception) {
            runCatching { inner?.close() }
            inner = null
            throw e
        }
    }

    override fun read(buffer: ByteArray, timeoutMillis: Int): Int = runCatching { get().read(buffer, timeoutMillis) }.getOrDefault(0)
    override fun drain() { runCatching { get().drain() } }
    override fun setBaud(baud: Int): Boolean = runCatching { get().setBaud(baud) }.getOrDefault(false)

    @Synchronized
    override fun close() {
        runCatching { inner?.close() }
        inner = null
    }
}

/** No printer: every print fails, so the flow tells the driver to see the attendant. */
private object NoPrinter : ReceiptPrinter {
    override suspend fun print(doc: ReceiptDoc): PrintResult = PrintResult.Failed("no printer configured")
    override suspend fun status(): PrinterStatus = PrinterStatus.OFFLINE
}

/** A kiosk without a note reader (check only): starts like any other, never takes cash. */
private object NoNoteReader : CashValidator {
    override val capabilities = ValidatorCapabilities(hasEscrow = false, canInhibitDenominations = false, reportsStacked = false, hasCounters = false)
    override val status: ValidatorStatus get() = ValidatorStatus.UNKNOWN
    override val events: Flow<ValidatorEvent> = emptyFlow()
    override suspend fun open(): StartupReport = StartupReport(description = "no note reader")
    override suspend fun enable(allowed: Set<Long>) = throw IllegalStateException("this kiosk has no note reader")
    override suspend fun disable() = Unit
    override suspend fun stack() = Unit
    override suspend fun returnNote() = Unit
    override suspend fun counters(): ValidatorCounters? = null
}
