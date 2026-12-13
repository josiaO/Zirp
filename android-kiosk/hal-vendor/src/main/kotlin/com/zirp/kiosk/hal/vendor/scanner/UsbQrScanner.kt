package com.zirp.kiosk.hal.vendor.scanner

import android.content.Context
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import android.view.InputDevice
import com.zirp.kiosk.hal.QrScanner
import com.hoho.android.usbserial.driver.UsbSerialProber
import com.zirp.kiosk.hal.vendor.serial.LineSettings
import com.zirp.kiosk.hal.vendor.serial.SerialTransport
import com.zirp.kiosk.hal.vendor.serial.UsbAccess
import com.zirp.kiosk.hal.vendor.serial.UsbIds
import com.zirp.kiosk.hal.vendor.serial.UsbSerialTransport
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import java.io.Closeable

/**
 * A USB scanner read directly, the way the original kiosk app reads its VGuang head
 * (libusb): the app claims the scanner's interface and reads its reports itself.
 * Works whatever the scanner's USB mode: keyboard, HID-POS, or its own bulk protocol,
 * and does not depend on screen focus or Android's keyboard layout.
 *
 * A scanner behind a USB serial chip (CH34x, CP21xx, PL2303, CDC: the usual case for a
 * scanner on an RS-232 / RJ45 cable) sends nothing until its chip is set up, so it is
 * opened as a serial port at [baud], and the right speed is found from the first scans.
 *
 * Opens the device when it appears and again after it is unplugged; never throws, so
 * a missing scanner does not stop the kiosk taking cash. [state] says what it is doing.
 */
class UsbQrScanner(
    private val context: Context,
    private val ids: UsbIds,
    /** The printer's ids, so "find it" never takes the printer. */
    private val avoid: UsbIds? = null,
    private val log: (String) -> Unit = {},
    /** Every report as it arrives, for the hardware check. */
    private val raw: ((ByteArray, Int) -> Unit)? = null,
    /** The serial speed for a scanner behind a USB serial chip (setup's scanner baud). */
    private val baud: Int = 9600,
    /** The device name of the printer when it is found, not named: never taken as the scanner. */
    private val avoidDevice: () -> String? = { null },
    /** Leave USB serial chips alone (the hardware check reads those as serial ports itself). */
    private val skipSerial: Boolean = false,
) : QrScanner, Closeable {
    private val _scans = MutableSharedFlow<String>(extraBufferCapacity = 8)
    override val scans: Flow<String> = _scans.asSharedFlow()

    @Volatile var state: String = "starting"
        private set

    private val hunt = BaudHunt(baud)

    @Volatile private var running = true
    @Volatile private var open: Opened? = null

    /** The device being read, once one is open. */
    val device: UsbDevice? get() = open?.device

    private val thread = Thread({ loop() }, "usb-qr-scanner").apply {
        isDaemon = true
        start()
    }

    private class Opened(
        val device: UsbDevice,
        val decoder: UsbScanDecoder,
        val connection: UsbDeviceConnection? = null,
        val usbInterface: UsbInterface? = null,
        val endpoint: UsbEndpoint? = null,
        /** Set for a scanner behind a USB serial chip, read through its driver instead. */
        val serial: SerialTransport? = null,
    ) {
        fun read(buffer: ByteArray): Int =
            serial?.read(buffer, 100) ?: connection!!.bulkTransfer(endpoint!!, buffer, buffer.size, 100)
    }


    private fun setState(text: String) {
        if (text != state) log("USB scanner: $text")
        state = text
    }

    private fun loop() {
        var lastData = 0L
        var lastCheck = 0L
        while (running) {
            val o = open ?: run {
                tryOpen()
                if (open == null) sleep(2000)
                null
            } ?: continue
            val buffer = ByteArray(maxOf(64, o.endpoint?.maxPacketSize ?: 0))
            val n = try {
                o.read(buffer)
            } catch (e: Exception) {
                closeDevice()
                setState("read failed (${e.message}); opening again")
                sleep(1000)
                continue
            }
            val now = System.currentTimeMillis()
            if (n > 0) {
                lastData = now
                raw?.invoke(buffer, n)
                if (o.serial != null) hunt.add(buffer, n) else o.decoder.feed(buffer, n)
                continue
            }
            if (lastData != 0L && now - lastData >= IDLE_MS) {
                lastData = 0L
                if (o.serial != null) serialBurstEnded(o) else o.decoder.idle()
            }
            // A read that fails at once, again and again, means the cable came out.
            if (now - lastCheck > 2000) {
                lastCheck = now
                if (UsbAccess.manager(context).deviceList.values.none { it.deviceName == o.device.deviceName }) {
                    closeDevice()
                    setState("unplugged; waiting for it to come back")
                }
            }
        }
        closeDevice()
    }

    /** One scan from a serial-chip scanner: decode it, or after noise try the next speed. */
    private fun serialBurstEnded(o: Opened) {
        val before = hunt.baud
        val bytes = hunt.end()
        when {
            bytes != null -> {
                o.decoder.feed(bytes)
                o.decoder.idle()
                setState(serialState(o.device))
            }
            hunt.baud != before && runCatching { o.serial!!.setBaud(hunt.baud) }.getOrDefault(false) ->
                setState("the scan came as noise at $before baud; now listening at ${hunt.baud}: scan again")
            else -> setState("the scan came as noise: check the scanner's cable")
        }
    }

    private fun serialState(device: UsbDevice) =
        "reading ${UsbAccess.short(device)} as a serial port at ${hunt.baud} baud${if (hunt.settled) "" else ": scan a code"}"

    private fun tryOpen() {
        val device = find() ?: return setState(
            if (ids.auto) "no USB scanner found (List USB devices shows what Android sees)" else "the scanner ${text(ids)} is not plugged in",
        )
        if (!UsbAccess.ensure(context, device)) return setState("waiting for permission to use ${UsbAccess.short(device)}: press OK on the screen")
        if (serialChip(device)) {
            val serial = try {
                UsbSerialTransport.open(context, device, LineSettings(hunt.baud))
            } catch (e: Exception) {
                return setState("cannot open ${UsbAccess.short(device)} as a serial port: ${e.message}")
            }
            open = Opened(device, UsbScanDecoder(keyboard = false, hid = false) { code -> _scans.tryEmit(code) }, serial = serial)
            return setState(serialState(device))
        }
        val (usbInterface, endpoint) = inputOf(device) ?: return setState("${UsbAccess.short(device)} has no input endpoint to read")
        val connection = UsbAccess.manager(context).openDevice(device) ?: return setState("cannot open ${UsbAccess.short(device)}")
        // force: take it from Android's keyboard driver when the scanner is in keyboard mode.
        if (!connection.claimInterface(usbInterface, true)) {
            connection.close()
            return setState("cannot claim ${UsbAccess.short(device)} (is another app using it?)")
        }
        val hid = usbInterface.interfaceClass == UsbConstants.USB_CLASS_HID
        val keyboard = hid && usbInterface.interfaceProtocol == 1
        if (hid) setIdle(connection, usbInterface)
        val decoder = UsbScanDecoder(keyboard = keyboard, hid = hid) { code -> _scans.tryEmit(code) }
        open = Opened(device, decoder, connection, usbInterface, endpoint)
        val kind = when {
            keyboard -> "keyboard reports"
            hid -> "HID reports"
            else -> "data"
        }
        setState("reading ${UsbAccess.short(device)} (interface ${usbInterface.id}, $kind)")
    }

    /** HID SET_IDLE 0: report only on change. Some scanners repeat the last report forever without it. */
    private fun setIdle(connection: UsbDeviceConnection, usbInterface: UsbInterface) {
        runCatching { connection.controlTransfer(0x21, 0x0A, 0, usbInterface.id, null, 0, 200) }
    }

    private fun find(): UsbDevice? {
        val devices = UsbAccess.manager(context).deviceList.values
        if (!ids.auto) return devices.firstOrNull(ids::matches)
        val pointers = pointerDevices()
        val printer = runCatching(avoidDevice).getOrNull()
        return devices
            .filter { it.deviceName != printer && !(skipSerial && serialChip(it)) }
            .filter { it.vendorId != UsbAccess.FTDI_VENDOR_ID && !UsbAccess.isPrinter(it) && (avoid == null || avoid.auto || !avoid.matches(it)) }
            // Never the touch screen: claiming it would take touch away until the board restarts.
            .filter { (it.vendorId to it.productId) !in pointers }
            .filter { inputOf(it) != null }
            .maxByOrNull { score(it) }
            ?.takeIf { score(it) > 0 }
    }

    /**
     * Devices Android uses for pointing (touch screen, mouse, stylus, touch pad), by vendor and product id.
     * Not one of these is ever taken as the scanner, whatever its classes say.
     */
    private fun pointerDevices(): Set<Pair<Int, Int>> = InputDevice.getDeviceIds().toList().mapNotNull { id ->
        val d = InputDevice.getDevice(id) ?: return@mapNotNull null
        val pointing = POINTER_SOURCES.any { (d.sources and it) == it }
        if (pointing && d.vendorId != 0) d.vendorId to d.productId else null
    }.toSet()

    /** Higher is more likely the scanner. Mice, touch screens and hubs score 0 and are never taken. */
    private fun score(d: UsbDevice): Int {
        val (itf, _) = inputOf(d) ?: return 0
        val named = SCANNER_NAMES.any { UsbAccess.name(d).lowercase().contains(it) }
        val base = when {
            itf.interfaceClass == UsbConstants.USB_CLASS_HID && itf.interfaceProtocol == 2 -> return 0      // mouse
            itf.interfaceClass == UsbConstants.USB_CLASS_HID && itf.interfaceProtocol == 0 -> 40            // HID-POS
            itf.interfaceClass == UsbConstants.USB_CLASS_VENDOR_SPEC -> 30
            itf.interfaceClass == UsbConstants.USB_CLASS_CDC_DATA -> 25
            itf.interfaceClass == UsbConstants.USB_CLASS_HID && itf.interfaceProtocol == 1 -> 20            // keyboard mode
            else -> return 0
        }
        return base + if (named) 100 else 0
    }

    /** The interface and IN endpoint to read: interrupt (HID) or bulk (vendor, CDC data). */
    private fun inputOf(device: UsbDevice): Pair<UsbInterface, UsbEndpoint>? {
        for (i in 0 until device.interfaceCount) {
            val itf = device.getInterface(i)
            if (itf.interfaceClass !in READABLE) continue
            if (itf.interfaceClass == UsbConstants.USB_CLASS_HID && itf.interfaceProtocol == 2) continue
            for (e in 0 until itf.endpointCount) {
                val ep = itf.getEndpoint(e)
                if (ep.direction == UsbConstants.USB_DIR_IN &&
                    (ep.type == UsbConstants.USB_ENDPOINT_XFER_INT || ep.type == UsbConstants.USB_ENDPOINT_XFER_BULK)
                ) return itf to ep
            }
        }
        return null
    }

    private fun closeDevice() {
        val o = open ?: return
        open = null
        o.serial?.let { runCatching { it.close() } }
        o.connection?.let { c ->
            runCatching { c.releaseInterface(o.usbInterface) }
            runCatching { c.close() }
        }
    }

    /** A USB serial chip (or CDC serial) with no HID side: it must be driven as a serial port to send anything. */
    private fun serialChip(device: UsbDevice): Boolean {
        val hid = (0 until device.interfaceCount).any { device.getInterface(it).interfaceClass == UsbConstants.USB_CLASS_HID }
        return !hid && UsbSerialProber.getDefaultProber().probeDevice(device) != null
    }

    private fun sleep(ms: Long) {
        try { Thread.sleep(ms) } catch (_: InterruptedException) { }
    }

    override fun close() {
        running = false
        thread.interrupt()
    }

    private fun text(ids: UsbIds) = listOfNotNull(ids.vendorId, ids.productId).joinToString(":") { "%04x".format(it) }

    companion object {
        /** No report for this long: the scan is over, for scanners set to send no Enter. */
        const val IDLE_MS = 150L
        private val SCANNER_NAMES = listOf("scan", "barcode", "qr", "vguang", "vbar", "honeywell", "zebra", "newland", "datalogic", "symbol")
        private val POINTER_SOURCES = listOf(
            InputDevice.SOURCE_TOUCHSCREEN, InputDevice.SOURCE_MOUSE, InputDevice.SOURCE_STYLUS,
            InputDevice.SOURCE_TOUCHPAD, InputDevice.SOURCE_TRACKBALL,
        )
        private val READABLE = setOf(UsbConstants.USB_CLASS_HID, UsbConstants.USB_CLASS_VENDOR_SPEC, UsbConstants.USB_CLASS_CDC_DATA)
    }
}
