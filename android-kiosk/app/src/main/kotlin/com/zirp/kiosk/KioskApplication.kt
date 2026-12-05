package com.zirp.kiosk

import android.app.Application
import android.content.Context
import android.util.Log
import com.zirp.kiosk.api.HttpKioskApi
import com.zirp.kiosk.api.KioskApi
import com.zirp.kiosk.audio.KioskAudio
import com.zirp.kiosk.config.ConfigStore
import com.zirp.kiosk.config.KioskConfig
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
import com.zirp.kiosk.hal.vendor.scanner.SerialQrScanner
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
        // Text-to-speech takes a moment to start: begin now, so the first driver is greeted.
        container.audio.voice
    }
}

val Context.container: AppContainer get() = (applicationContext as KioskApplication).container

/** One controller and one set of hardware for the whole process, rebuilt when setup changes. */
class AppContainer(private val context: Context) {
    val configStore = ConfigStore(context)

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
        val config = configStore.load()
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
    /** A serial scanner, if configured; keyboard and camera scanners are read by the activity instead. */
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
                val scanner = if (config.scanner != ScannerType.SERIAL || config.scannerPort.isBlank()) null else {
                    SerialQrScanner(Hardware.openPort(context, config.scannerPort, LineSettings(config.scannerBaud), forValidator = false), log).also { opened += it }
                }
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
    private const val FTDI_VENDOR_ID = 0x0403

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
            PrinterType.SERIAL -> {
                require(address.isNotEmpty()) { "Printer port is empty: a /dev/tty path or usb:VVVV:PPPP" }
                EscPosPrinter(openPort(context, address, LineSettings(config.printerBaud), forValidator = false), log, options)
            }
            PrinterType.NETWORK -> EscPosPrinter(NetworkTransport.parse(address), log, options)
            // Opened on first print, so a printer switched on after the kiosk still works.
            PrinterType.USB -> EscPosPrinter(LazyTransport {
                val ids = address.removePrefix("usb:").split(':').filter { it.isNotBlank() }.map { it.toInt(16) }
                UsbPrinterTransport.open(context, ids.getOrNull(0), ids.getOrNull(1))
            }, log, options)
        }
    }

    /**
     * "usb" (the note reader: its FTDI chip; a scanner: any other USB serial device),
     * "usb:VVVV" or "usb:VVVV:PPPP" (hex ids), or a /dev/tty path (needs root).
     */
    fun openPort(context: Context, port: String, settings: LineSettings, forValidator: Boolean): SerialTransport {
        val spec = port.trim()
        if (!spec.startsWith("usb", ignoreCase = true)) return RootSerialPort(spec, settings, log)
        val ids = spec.split(':').drop(1).filter { it.isNotBlank() }.map { it.toInt(16) }
        return when {
            ids.isNotEmpty() -> UsbSerialTransport.open(context, settings, vendorId = ids[0], productId = ids.getOrNull(1))
            forValidator -> UsbSerialTransport.open(context, settings, vendorId = FTDI_VENDOR_ID)
            else -> UsbSerialTransport.open(context, settings, excludeVendorId = FTDI_VENDOR_ID)
        }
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
