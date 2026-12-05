package com.zirp.kiosk.hal.vendor.serial

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.os.Build
import com.hoho.android.usbserial.driver.UsbSerialPort
import com.hoho.android.usbserial.driver.UsbSerialProber
import java.io.IOException

/**
 * A USB serial adapter opened from user space: no root. The existing kiosk app
 * reaches its ITL validator through an FTDI USB chip, which this supports.
 *
 * Android asks once for permission to use the device; for a device-owner kiosk
 * an intent filter with a device_filter.xml makes that permanent.
 */
class UsbSerialTransport private constructor(private val port: UsbSerialPort) : SerialTransport {

    override fun write(bytes: ByteArray) = port.write(bytes, WRITE_TIMEOUT_MS)

    override fun read(buffer: ByteArray, timeoutMillis: Int): Int = port.read(buffer, timeoutMillis.coerceAtLeast(1))

    override fun drain() {
        val scratch = ByteArray(64)
        while (port.read(scratch, 1) > 0) Unit
    }

    override fun close() = port.close()

    companion object {
        private const val WRITE_TIMEOUT_MS = 500
        const val ACTION_USB_PERMISSION = "com.zirp.kiosk.USB_PERMISSION"

        /** USB serial devices Android can see, for the setup screen: "vendor:product name". */
        fun list(context: Context): List<String> {
            val manager = context.getSystemService(Context.USB_SERVICE) as UsbManager
            return UsbSerialProber.getDefaultProber().findAllDrivers(manager).map { driver ->
                val d = driver.device
                "%04x:%04x %s".format(d.vendorId, d.productId, d.productName ?: d.deviceName)
            }
        }

        /**
         * Opens the first USB serial device matching [vendorId]/[productId] (any, if null).
         * Throws [IOException] if none is present or permission has not been granted yet
         * (in that case the permission dialog is requested and the caller retries).
         */
        fun open(
            context: Context,
            settings: LineSettings,
            vendorId: Int? = null,
            productId: Int? = null,
            excludeVendorId: Int? = null,
        ): UsbSerialTransport {
            val manager = context.getSystemService(Context.USB_SERVICE) as UsbManager
            val driver = UsbSerialProber.getDefaultProber().findAllDrivers(manager).firstOrNull { d ->
                (vendorId == null || d.device.vendorId == vendorId) && (productId == null || d.device.productId == productId) &&
                    (excludeVendorId == null || d.device.vendorId != excludeVendorId)
            } ?: throw IOException("no USB serial device found")
            val device: UsbDevice = driver.device
            if (!manager.hasPermission(device)) {
                val flags = if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
                val intent = PendingIntent.getBroadcast(context, 0, Intent(ACTION_USB_PERMISSION).setPackage(context.packageName), flags)
                manager.requestPermission(device, intent)
                throw IOException("waiting for USB permission for ${device.deviceName}")
            }
            val connection = manager.openDevice(device) ?: throw IOException("cannot open ${device.deviceName}")
            val port = driver.ports.first()
            port.open(connection)
            port.setParameters(
                settings.baud,
                settings.dataBits,
                if (settings.stopBits == 2) UsbSerialPort.STOPBITS_2 else UsbSerialPort.STOPBITS_1,
                when (settings.parity) {
                    LineSettings.Parity.NONE -> UsbSerialPort.PARITY_NONE
                    LineSettings.Parity.ODD -> UsbSerialPort.PARITY_ODD
                    LineSettings.Parity.EVEN -> UsbSerialPort.PARITY_EVEN
                },
            )
            return UsbSerialTransport(port)
        }
    }
}
