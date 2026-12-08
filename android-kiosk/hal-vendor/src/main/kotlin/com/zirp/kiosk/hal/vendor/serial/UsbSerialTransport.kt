package com.zirp.kiosk.hal.vendor.serial

import android.content.Context
import android.hardware.usb.UsbDevice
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
class UsbSerialTransport private constructor(
    private val port: UsbSerialPort,
    @Volatile private var baud: Int,
    private val settings: LineSettings,
) : SerialTransport {

    /**
     * A whole receipt at 9600 baud takes over a second on the wire (10 bits a byte), so long
     * writes get that time plus a margin. Short ones (the note reader's packets) keep 500 ms.
     */
    override fun write(bytes: ByteArray) {
        val wireMillis = bytes.size * 10_000L / baud.coerceAtLeast(1200)
        port.write(bytes, if (wireMillis < 100) WRITE_TIMEOUT_MS else (wireMillis + 2000).toInt())
    }

    override fun read(buffer: ByteArray, timeoutMillis: Int): Int = port.read(buffer, timeoutMillis.coerceAtLeast(1))

    override fun drain() {
        val scratch = ByteArray(64)
        while (port.read(scratch, 1) > 0) Unit
    }

    override fun setBaud(baud: Int): Boolean {
        port.setParameters(baud, settings.dataBits, stopBits(settings), parity(settings))
        this.baud = baud
        return true
    }

    override fun close() = port.close()

    companion object {
        private const val WRITE_TIMEOUT_MS = 500
        const val ACTION_USB_PERMISSION = "com.zirp.kiosk.USB_PERMISSION"

        /** USB serial devices Android can see, for the setup screen: "vendor:product name". */
        fun list(context: Context): List<String> {
            return UsbSerialProber.getDefaultProber().findAllDrivers(UsbAccess.manager(context)).map { UsbAccess.short(it.device) }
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
            val driver = UsbSerialProber.getDefaultProber().findAllDrivers(UsbAccess.manager(context)).firstOrNull { d ->
                (vendorId == null || d.device.vendorId == vendorId) && (productId == null || d.device.productId == productId) &&
                    (excludeVendorId == null || d.device.vendorId != excludeVendorId)
            } ?: throw IOException("no USB serial device found")
            return open(context, driver.device, settings)
        }

        /** Opens [device] as a serial port. Throws [IOException] while permission is pending or if it is not a serial device. */
        fun open(context: Context, device: UsbDevice, settings: LineSettings): UsbSerialTransport {
            val driver = UsbSerialProber.getDefaultProber().probeDevice(device)
                ?: throw IOException("${UsbAccess.short(device)} is not a USB serial device")
            if (!UsbAccess.ensure(context, device)) throw IOException("waiting for USB permission for ${UsbAccess.short(device)}: press OK on the screen")
            val connection = UsbAccess.manager(context).openDevice(device) ?: throw IOException("cannot open ${UsbAccess.short(device)}")
            val port = driver.ports.first()
            try {
                port.open(connection)
                port.setParameters(settings.baud, settings.dataBits, stopBits(settings), parity(settings))
                // CDC devices (and some printers) only send or take data with DTR/RTS up. Not the
                // note reader's FTDI chip: it works as it is, and its lines are left alone.
                if (device.vendorId != UsbAccess.FTDI_VENDOR_ID) runCatching { port.dtr = true; port.rts = true }
            } catch (e: Exception) {
                runCatching { port.close() }
                runCatching { connection.close() }
                throw e as? IOException ?: IOException(e.message ?: "cannot open ${UsbAccess.short(device)}", e)
            }
            return UsbSerialTransport(port, settings.baud, settings)
        }

        private fun stopBits(s: LineSettings) = if (s.stopBits == 2) UsbSerialPort.STOPBITS_2 else UsbSerialPort.STOPBITS_1

        private fun parity(s: LineSettings) = when (s.parity) {
            LineSettings.Parity.NONE -> UsbSerialPort.PARITY_NONE
            LineSettings.Parity.ODD -> UsbSerialPort.PARITY_ODD
            LineSettings.Parity.EVEN -> UsbSerialPort.PARITY_EVEN
        }
    }
}
