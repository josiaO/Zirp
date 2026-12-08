package com.zirp.kiosk.hal.vendor.serial

import android.content.Context
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import java.io.IOException

/**
 * A USB receipt printer, opened from user space (no root, no driver). Two kinds:
 *
 * - a USB *printer* (class 7), or a printer with its own vendor interface: bytes
 *   go to its bulk OUT endpoint, status replies come back on bulk IN when it has one;
 * - a printer behind a USB serial chip (CH34x, CP21xx, PL2303, CDC; many kiosk
 *   printers): opened as a serial port at the baud from setup, or it prints nothing.
 *
 * Android asks once for permission to use the device.
 */
class UsbPrinterTransport private constructor(
    private val connection: UsbDeviceConnection,
    private val usbInterface: UsbInterface,
    private val outEndpoint: UsbEndpoint,
    private val inEndpoint: UsbEndpoint?,
) : SerialTransport {

    override fun write(bytes: ByteArray) {
        var offset = 0
        while (offset < bytes.size) {
            val length = minOf(CHUNK, bytes.size - offset)
            // API 25 has no offset overload that is safe everywhere: send a copy of the chunk.
            val chunk = if (offset == 0 && length == bytes.size) bytes else bytes.copyOfRange(offset, offset + length)
            val sent = connection.bulkTransfer(outEndpoint, chunk, chunk.size, WRITE_TIMEOUT_MS)
            if (sent <= 0) throw IOException("the USB printer did not take the data (is it on, with paper and the cover closed?)")
            offset += sent
        }
    }

    override fun read(buffer: ByteArray, timeoutMillis: Int): Int {
        val endpoint = inEndpoint ?: return 0
        return connection.bulkTransfer(endpoint, buffer, buffer.size, timeoutMillis.coerceAtLeast(1)).coerceAtLeast(0)
    }

    override fun drain() {
        val endpoint = inEndpoint ?: return
        val scratch = ByteArray(64)
        while (connection.bulkTransfer(endpoint, scratch, scratch.size, 5) > 0) Unit
    }

    override fun close() {
        runCatching { connection.releaseInterface(usbInterface) }
        runCatching { connection.close() }
    }

    companion object {
        private const val CHUNK = 4096
        private const val WRITE_TIMEOUT_MS = 5000
        private val NAME_HINTS = listOf("print", "pos", "thermal", "receipt", "caysn", "kiosk")

        /** USB devices that could be the printer, best first. For setup's list. */
        fun list(context: Context): List<String> = candidates(context).map { UsbAccess.short(it) }

        /**
         * Which device to print to: the one [ids] names, or else the first USB printer;
         * when there is none, a device whose name says printer, then a USB serial device
         * that is not the note reader's FTDI chip.
         */
        fun find(context: Context, ids: UsbIds, avoid: UsbIds? = null): UsbDevice {
            val devices = UsbAccess.manager(context).deviceList.values
            if (!ids.auto) {
                return devices.firstOrNull(ids::matches)
                    ?: throw IOException("no USB device ${ids.text()} is plugged in (List USB devices shows what is)")
            }
            return candidates(context).firstOrNull { avoid == null || avoid.auto || !avoid.matches(it) }
                ?: throw IOException("no USB printer found. Is it on and plugged in? List USB devices shows what Android sees")
        }

        /** Every device that could be the printer, best guess first, without [avoid]. */
        fun candidates(context: Context, avoid: UsbIds?): List<UsbDevice> =
            candidates(context).filter { avoid == null || avoid.auto || !avoid.matches(it) }

        private fun candidates(context: Context): List<UsbDevice> {
            val all = UsbAccess.manager(context).deviceList.values.filter { it.vendorId != UsbAccess.FTDI_VENDOR_ID }
            val named = { d: UsbDevice -> NAME_HINTS.any { UsbAccess.name(d).lowercase().contains(it) } }
            val hid = { d: UsbDevice -> UsbAccess.hasInterfaceClass(d, UsbConstants.USB_CLASS_HID) }
            return (all.filter(UsbAccess::isKioskPrinter) + all.filter(UsbAccess::isPrinter) +
                all.filter { named(it) && !hid(it) } +
                all.filter { UsbAccess.isSerial(it) && !hid(it) } +
                all.filter { !hid(it) && bulkOutInterface(it) != null && UsbAccess.hasInterfaceClass(it, UsbConstants.USB_CLASS_VENDOR_SPEC) })
                .distinct()
        }

        /**
         * Opens the printer [ids] names (or finds one). A printer behind a USB serial chip is
         * opened at [serial] settings. Throws [IOException] while Android's permission dialog is up.
         */
        fun open(context: Context, ids: UsbIds, serial: LineSettings, log: (String) -> Unit = {}, avoid: UsbIds? = null): SerialTransport =
            open(context, find(context, ids, avoid), serial, log)

        /** Opens [device] as the printer: as a serial port when it is a USB serial chip, else its bulk interface. */
        fun open(context: Context, device: UsbDevice, serial: LineSettings, log: (String) -> Unit = {}): SerialTransport {
            if (!UsbAccess.ensure(context, device)) {
                throw IOException("waiting for permission to use the printer ${UsbAccess.short(device)}: press OK on the screen (tick \"Use by default\" if offered)")
            }
            if (!UsbAccess.isPrinter(device) && UsbAccess.isSerial(device)) {
                log("printer ${UsbAccess.short(device)}: USB serial at ${serial.baud} baud")
                return UsbSerialTransport.open(context, device, serial)
            }
            val usbInterface = printerInterface(device) ?: throw IOException("${UsbAccess.short(device)} has no interface a printer could use")
            var out: UsbEndpoint? = null
            var input: UsbEndpoint? = null
            for (i in 0 until usbInterface.endpointCount) {
                val e = usbInterface.getEndpoint(i)
                if (e.type != UsbConstants.USB_ENDPOINT_XFER_BULK) continue
                if (e.direction == UsbConstants.USB_DIR_OUT && out == null) out = e
                if (e.direction == UsbConstants.USB_DIR_IN && input == null) input = e
            }
            out ?: throw IOException("${UsbAccess.short(device)} has no bulk OUT endpoint")
            val connection = UsbAccess.manager(context).openDevice(device) ?: throw IOException("cannot open ${UsbAccess.short(device)}")
            if (!connection.claimInterface(usbInterface, true)) {
                connection.close()
                throw IOException("cannot claim the printer interface of ${UsbAccess.short(device)} (is another app using it?)")
            }
            log("printer ${UsbAccess.short(device)}: USB bulk, interface ${usbInterface.id}")
            return UsbPrinterTransport(connection, usbInterface, out, input)
        }

        private fun printerInterface(device: UsbDevice): UsbInterface? =
            (0 until device.interfaceCount).map(device::getInterface).firstOrNull { it.interfaceClass == UsbConstants.USB_CLASS_PRINTER }
                ?: bulkOutInterface(device)

        private fun bulkOutInterface(device: UsbDevice): UsbInterface? =
            (0 until device.interfaceCount).map(device::getInterface).firstOrNull { i ->
                i.interfaceClass != UsbConstants.USB_CLASS_HID &&
                    (0 until i.endpointCount).any { e -> i.getEndpoint(e).let { it.type == UsbConstants.USB_ENDPOINT_XFER_BULK && it.direction == UsbConstants.USB_DIR_OUT } }
            }

        private fun UsbIds.text() = listOfNotNull(vendorId, productId).joinToString(":") { "%04x".format(it) }
    }
}
