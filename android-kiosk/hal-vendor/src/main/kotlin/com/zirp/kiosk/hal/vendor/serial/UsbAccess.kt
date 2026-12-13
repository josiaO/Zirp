package com.zirp.kiosk.hal.vendor.serial

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.os.Build
import com.hoho.android.usbserial.driver.UsbSerialProber
import java.io.File
import java.util.concurrent.ConcurrentHashMap

/**
 * What every USB driver here shares: asking Android for permission (once, not on
 * every retry), naming devices, and reading the "VVVV:PPPP" ids setup accepts.
 */
object UsbAccess {
    const val FTDI_VENDOR_ID = 0x0403
    private val asked = ConcurrentHashMap<String, Long>()
    private const val ASK_AGAIN_MS = 20_000L

    fun manager(context: Context) = context.getSystemService(Context.USB_SERVICE) as UsbManager

    /**
     * True when the app may open [device]. Otherwise shows Android's "Allow access" dialog
     * (not again for 20 s, so a retry loop does not stack dialogs) and returns false.
     */
    fun ensure(context: Context, device: UsbDevice): Boolean {
        val manager = manager(context)
        if (manager.hasPermission(device)) return true
        val now = System.currentTimeMillis()
        val last = asked[device.deviceName]
        if (last == null || now - last > ASK_AGAIN_MS) {
            asked[device.deviceName] = now
            val flags = if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
            val intent = PendingIntent.getBroadcast(
                context, device.deviceId, Intent(UsbSerialTransport.ACTION_USB_PERMISSION).setPackage(context.packageName), flags,
            )
            manager.requestPermission(device, intent)
        }
        return false
    }

    fun ids(device: UsbDevice) = "%04x:%04x".format(device.vendorId, device.productId)

    /**
     * Where [device] is plugged in: the USB socket path the kernel gives it ("1-1.3"), which
     * stays the same across restarts while the cable stays in that socket. Tells identical
     * adapters apart (a kiosk often has several of the same USB serial cable). When the board
     * hides it, the bus and device number ("b1d5"), which hold until the device is replugged.
     */
    fun location(device: UsbDevice): String {
        val (bus, dev) = busAndDevice(device) ?: return device.deviceName
        val sysfs = runCatching {
            File("/sys/bus/usb/devices").listFiles()?.firstOrNull { d ->
                !d.name.contains(':') &&
                    File(d, "busnum").readTextOrNull()?.trim()?.toIntOrNull() == bus &&
                    File(d, "devnum").readTextOrNull()?.trim()?.toIntOrNull() == dev
            }?.name
        }.getOrNull()
        return sysfs ?: "b${bus}d$dev"
    }

    /** "usb:VVVV:PPPP@socket": names this one device, even among identical ones. */
    fun spec(device: UsbDevice) = "usb:${ids(device)}@${location(device)}"

    /** What setup should hold for [device]: "usb:VVVV:PPPP", with the @socket only when the board has others like it. */
    fun setting(context: Context, device: UsbDevice): String {
        val alike = manager(context).deviceList.values.count { it.vendorId == device.vendorId && it.productId == device.productId }
        return if (alike > 1) spec(device) else "usb:${ids(device)}"
    }

    private fun busAndDevice(device: UsbDevice): Pair<Int, Int>? {
        val parts = device.deviceName.split('/').filter { it.isNotEmpty() }
        val bus = parts.getOrNull(parts.size - 2)?.toIntOrNull() ?: return null
        val dev = parts.lastOrNull()?.toIntOrNull() ?: return null
        return bus to dev
    }

    private fun File.readTextOrNull() = runCatching { readText() }.getOrNull()

    fun name(device: UsbDevice): String =
        listOfNotNull(device.manufacturerName?.trim(), device.productName?.trim()).filter { it.isNotEmpty() }.distinct()
            .joinToString(" ").ifEmpty { device.deviceName }

    fun short(device: UsbDevice) = "${ids(device)} ${name(device)}"

    fun hasInterfaceClass(device: UsbDevice, usbClass: Int) =
        device.deviceClass == usbClass || (0 until device.interfaceCount).any { device.getInterface(it).interfaceClass == usbClass }

    /**
     * The kiosk printers' USB vendors: the original kiosk app opens the first device from
     * one of these as its printer (Caysn / AutoReplyPrint: 0x4B43, and 0x0FE6), whatever
     * its USB class says.
     */
    val KIOSK_PRINTER_VENDORS = setOf(0x0FE6, 0x4B43)

    fun isKioskPrinter(device: UsbDevice) = device.vendorId in KIOSK_PRINTER_VENDORS

    fun isPrinter(device: UsbDevice) = isKioskPrinter(device) || hasInterfaceClass(device, UsbConstants.USB_CLASS_PRINTER)

    /** A USB serial chip or CDC device the serial library can drive (FTDI, CH34x, CP21xx, PL2303, CDC ACM). */
    fun isSerial(device: UsbDevice) =
        runCatching { UsbSerialProber.getDefaultProber().probeDevice(device) != null }.getOrDefault(false)

    /**
     * Every USB device, with its interfaces and endpoints, for setup and the hardware check.
     * Enough to tell a printer from a scanner from the note reader without a computer.
     */
    fun describe(context: Context): List<String> {
        val manager = manager(context)
        return manager.deviceList.values.sortedBy { it.deviceName }.map { d ->
            buildString {
                append(short(d)).append("  [").append(spec(d)).append(']')
                append("\n    ").append(role(d))
                append(if (manager.hasPermission(d)) " · access allowed" else " · access not yet allowed")
                for (i in 0 until d.interfaceCount) {
                    val itf = d.getInterface(i)
                    append("\n    interface ").append(i).append(": ").append(className(itf.interfaceClass))
                    append(" (class ").append(itf.interfaceClass).append(", sub ").append(itf.interfaceSubclass)
                    append(", protocol ").append(itf.interfaceProtocol).append(')')
                    for (e in 0 until itf.endpointCount) {
                        val ep = itf.getEndpoint(e)
                        val dir = if (ep.direction == UsbConstants.USB_DIR_IN) "IN" else "OUT"
                        val type = when (ep.type) {
                            UsbConstants.USB_ENDPOINT_XFER_BULK -> "bulk"
                            UsbConstants.USB_ENDPOINT_XFER_INT -> "interrupt"
                            UsbConstants.USB_ENDPOINT_XFER_ISOC -> "isochronous"
                            else -> "control"
                        }
                        append(" · ").append(dir).append(' ').append(type).append(' ').append(ep.maxPacketSize)
                    }
                }
            }
        }
    }

    /** A plain guess at what the device is, from its classes. */
    fun role(d: UsbDevice): String {
        val hid = (0 until d.interfaceCount).map(d::getInterface).filter { it.interfaceClass == UsbConstants.USB_CLASS_HID }
        return when {
            d.vendorId == FTDI_VENDOR_ID -> "FTDI serial: usually the note reader"
            isKioskPrinter(d) -> "receipt printer (the make the original kiosk app uses)"
            isPrinter(d) -> "USB printer"
            isSerial(d) -> "USB serial device (serial printer, scanner in serial mode, …)"
            hid.any { it.interfaceProtocol == 1 } -> "keyboard (a scanner in keyboard mode types like this)"
            hid.any { it.interfaceProtocol == 2 } -> "mouse or touch screen"
            hid.isNotEmpty() -> "HID device (a scanner in HID-POS mode looks like this)"
            hasInterfaceClass(d, UsbConstants.USB_CLASS_HUB) -> "USB hub"
            hasInterfaceClass(d, UsbConstants.USB_CLASS_VENDOR_SPEC) -> "vendor-specific device (scanner or printer with its own protocol)"
            else -> "other"
        }
    }

    private fun className(c: Int) = when (c) {
        UsbConstants.USB_CLASS_AUDIO -> "audio"
        UsbConstants.USB_CLASS_COMM -> "communications (CDC)"
        UsbConstants.USB_CLASS_HID -> "HID"
        UsbConstants.USB_CLASS_PRINTER -> "printer"
        UsbConstants.USB_CLASS_MASS_STORAGE -> "storage"
        UsbConstants.USB_CLASS_HUB -> "hub"
        UsbConstants.USB_CLASS_CDC_DATA -> "CDC data"
        UsbConstants.USB_CLASS_VIDEO -> "video"
        UsbConstants.USB_CLASS_VENDOR_SPEC -> "vendor-specific"
        else -> "class $c"
    }
}

/** A USB device chosen in setup: both null means "find it". [socket] picks one of several identical devices. */
data class UsbIds(val vendorId: Int?, val productId: Int?, val socket: String? = null) {
    val auto get() = vendorId == null

    fun matches(device: UsbDevice) =
        (vendorId == null || device.vendorId == vendorId) && (productId == null || device.productId == productId) &&
            (socket == null || UsbAccess.location(device) == socket)

    /** As setup shows it: VVVV:PPPP[@socket]. */
    fun text() = listOfNotNull(vendorId, productId).joinToString(":") { "%04x".format(it) } + (socket?.let { "@$it" } ?: "")

    companion object {
        private val HEX = Regex("^(0x)?[0-9a-fA-F]{1,4}$")
        private val SOCKET = Regex("^[A-Za-z0-9./_-]{1,64}$")

        /**
         * Reads what setup accepts: blank or "usb" (find it), "VVVV", "VVVV:PPPP", "usb:VVVV:PPPP",
         * or a whole line copied from the USB list ("0483:5720 Some Printer"), each with an optional
         * "@socket" naming which of several identical devices ("usb:067b:2303@1-1.3").
         */
        fun parse(text: String): UsbIds {
            val token = text.trim().split(Regex("\\s+")).firstOrNull().orEmpty()
            val first = token.substringBefore('@')
            val socket = token.substringAfter('@', "").takeIf { it.isNotEmpty() }
            require(socket == null || SOCKET.matches(socket)) { "\"$text\": the part after @ is not a USB socket" }
            val parts = first.split(':').filter { it.isNotBlank() }.let { if (it.firstOrNull().equals("usb", ignoreCase = true)) it.drop(1) else it }
            if (parts.isEmpty()) {
                require(socket == null) { "\"$text\": give the VVVV:PPPP before @" }
                return UsbIds(null, null)
            }
            require(parts.size <= 2 && parts.all { HEX.matches(it) }) {
                "\"$text\" is not a USB id: use VVVV:PPPP (hex, as List USB devices shows), or leave it blank"
            }
            val ids = parts.map { it.removePrefix("0x").removePrefix("0X").toInt(16) }
            return UsbIds(ids[0], ids.getOrNull(1), socket)
        }
    }
}
