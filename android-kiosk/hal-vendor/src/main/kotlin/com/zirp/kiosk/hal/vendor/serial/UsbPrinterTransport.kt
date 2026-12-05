package com.zirp.kiosk.hal.vendor.serial

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import android.hardware.usb.UsbManager
import android.os.Build
import java.io.IOException

/**
 * A USB receipt printer that is a USB *printer* (class 7), not a serial
 * adapter: most USB thermal printers. Bytes go to its bulk OUT endpoint;
 * status replies, when the printer has a bulk IN endpoint, come back on it.
 * No root and no driver: Android asks once for permission to use the device.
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
            val sent = connection.bulkTransfer(outEndpoint, bytes, offset, length, WRITE_TIMEOUT_MS)
            if (sent <= 0) throw IOException("the USB printer did not take the data (is it on, with paper?)")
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
        private const val WRITE_TIMEOUT_MS = 3000

        private fun printerInterface(device: UsbDevice): UsbInterface? =
            (0 until device.interfaceCount).map(device::getInterface).firstOrNull { it.interfaceClass == UsbConstants.USB_CLASS_PRINTER }
                ?: (0 until device.interfaceCount).map(device::getInterface).firstOrNull { i ->
                    (0 until i.endpointCount).any { e -> i.getEndpoint(e).let { it.type == UsbConstants.USB_ENDPOINT_XFER_BULK && it.direction == UsbConstants.USB_DIR_OUT } }
                }

        private fun printers(manager: UsbManager): List<UsbDevice> =
            manager.deviceList.values.filter { d -> (0 until d.interfaceCount).any { d.getInterface(it).interfaceClass == UsbConstants.USB_CLASS_PRINTER } }

        /** USB printers Android can see, for the setup screen: "vendor:product name". */
        fun list(context: Context): List<String> {
            val manager = context.getSystemService(Context.USB_SERVICE) as UsbManager
            return printers(manager).map { d -> "%04x:%04x %s".format(d.vendorId, d.productId, d.productName ?: d.deviceName) }
        }

        /**
         * The first USB printer, or the device [vendorId]/[productId] (hex ids from List USB devices)
         * even when it does not call itself a printer. Throws [IOException] while permission is pending.
         */
        fun open(context: Context, vendorId: Int? = null, productId: Int? = null): UsbPrinterTransport {
            val manager = context.getSystemService(Context.USB_SERVICE) as UsbManager
            val device = if (vendorId == null) {
                printers(manager).firstOrNull()
            } else {
                manager.deviceList.values.firstOrNull { it.vendorId == vendorId && (productId == null || it.productId == productId) }
            } ?: throw IOException("no USB printer found")
            if (!manager.hasPermission(device)) {
                val flags = if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
                val intent = PendingIntent.getBroadcast(context, 1, Intent(UsbSerialTransport.ACTION_USB_PERMISSION).setPackage(context.packageName), flags)
                manager.requestPermission(device, intent)
                throw IOException("waiting for USB permission for the printer (${device.deviceName}); allow it on screen")
            }
            val usbInterface = printerInterface(device) ?: throw IOException("${device.deviceName} has no printer interface")
            var out: UsbEndpoint? = null
            var input: UsbEndpoint? = null
            for (i in 0 until usbInterface.endpointCount) {
                val e = usbInterface.getEndpoint(i)
                if (e.type != UsbConstants.USB_ENDPOINT_XFER_BULK) continue
                if (e.direction == UsbConstants.USB_DIR_OUT && out == null) out = e
                if (e.direction == UsbConstants.USB_DIR_IN && input == null) input = e
            }
            out ?: throw IOException("${device.deviceName} has no bulk OUT endpoint")
            val connection = manager.openDevice(device) ?: throw IOException("cannot open ${device.deviceName}")
            if (!connection.claimInterface(usbInterface, true)) {
                connection.close()
                throw IOException("cannot claim the printer interface of ${device.deviceName}")
            }
            return UsbPrinterTransport(connection, usbInterface, out, input)
        }
    }
}
