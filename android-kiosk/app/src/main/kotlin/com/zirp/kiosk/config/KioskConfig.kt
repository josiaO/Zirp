package com.zirp.kiosk.config

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import com.zirp.kiosk.api.SiteOptions
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Before per-device choices: one switch for everything. Read only to carry old settings over. */
enum class HardwareMode { SIMULATED, BOARD }

/** What the kiosk is for. */
enum class UsageMode {
    /** Find the visit and take notes in the note reader. */
    CASH,
    /** Find the visit and show what is due; the driver pays elsewhere (attendant, mobile money). No note reader. */
    CHECK_ONLY,
}

enum class ValidatorType { NONE, SIMULATED, ESSP }

enum class PrinterType {
    NONE,
    /** Receipts go to a file on the kiosk (testing). */
    FILE,
    /** ESC/POS over a board UART (/dev/tty…, root) or a USB serial adapter (usb:VVVV[:PPPP]). */
    SERIAL,
    /**
     * A USB printer: printer class, a printer with its own USB interface, or one behind a USB
     * serial chip (then at [KioskConfig.printerBaud]). Address: blank (find it), or VVVV[:PPPP].
     */
    USB,
    /** A network printer, raw TCP (port 9100 unless given). Address: host[:port]. */
    NETWORK,
}

enum class ScannerType {
    /** A USB or built-in scanner that types like a keyboard (HID). */
    KEYBOARD,
    /**
     * A USB scanner the app reads itself (HID-POS, the scanner's own protocol, or keyboard
     * reports): what the original kiosk app does with its VGuang head. Port: blank or VVVV:PPPP.
     */
    USB,
    /** A scanner in serial mode: usb, usb:VVVV[:PPPP] or /dev/tty…. */
    SERIAL,
    /** The kiosk's own camera reads the QR. */
    CAMERA,
    /** No scanner: drivers type the plate. */
    NONE,
}

/** Everything the kiosk needs to reach the Site Service and its hardware. The credential is kept apart. */
data class KioskConfig(
    val serverUrl: String = "",
    val deviceId: String = "",
    val usage: UsageMode = UsageMode.CASH,
    val validator: ValidatorType = ValidatorType.SIMULATED,
    /** "usb" for a USB serial adapter (FTDI), or a /dev/tty path for a board UART. */
    val validatorPort: String = "usb",
    /** channel=TZS pairs; confirm on the bench from the SETUP_REQUEST reply. */
    val channels: String = "1=1000,2=2000,3=5000,4=10000",
    /** eSSP fixed key, 16 hex digits; blank = plain SSP. The ITL default is 0123456701234567. */
    val validatorKey: String = "0123456701234567",
    val printer: PrinterType = PrinterType.FILE,
    /** Depends on [printer]: a /dev/tty path or usb:VVVV[:PPPP] (serial), VVVV[:PPPP] (USB), host[:port] (network). */
    val printerPort: String = "",
    val printerBaud: Int = 9600,
    /** Characters per line: 32 (58 mm paper), 42 or 48 (80 mm). */
    val paperWidth: Int = 32,
    /** FULL, PARTIAL or NONE. */
    val printerCut: String = "FULL",
    val printerFeed: Int = 4,
    /** The site's own lines above and below every receipt, one per line. */
    val receiptHeader: String = "",
    val receiptFooter: String = "",
    val scanner: ScannerType = ScannerType.KEYBOARD,
    /** Serial scanner: "usb", usb:VVVV[:PPPP] or a /dev/tty path. USB scanner: blank or VVVV[:PPPP]. */
    val scannerPort: String = "",
    val scannerBaud: Int = 9600,
    /** Camera used for the QR and for help photos: "front" or "back". */
    val cameraFacing: String = "front",
    /** Drivers may type a plate (not only scan). */
    val allowPlateEntry: Boolean = true,
    /** Show the entry photo so drivers check it is their car. */
    val showPhotos: Boolean = true,
    /** The Help button on every driver screen. */
    val helpEnabled: Boolean = true,
    val helpPhoto: Boolean = true,
    val helpVoice: Boolean = true,
    /** Spoken guidance: the site's recordings, else the device's text-to-speech. */
    val voiceEnabled: Boolean = true,
    val soundsEnabled: Boolean = true,
    /** 0–100, applied to sounds and voice. */
    val volume: Int = 80,
    /** Text-to-speech speed in percent (100 = normal). */
    val speechRate: Int = 95,
    /** Replaces "Scan the QR code on your ticket" when set (both languages see it). */
    val welcomeText: String = "",
    /** Check-only kiosks: where to pay, e.g. "Please pay at the attendant booth." */
    val payElsewhereText: String = "",
    /** For https: the server certificate pin, "sha256/<base64>". Blank with https = the system CAs. */
    val serverPin: String = "",
    /** Language a driver sees first: "en", "sw", or blank for the site's default (Settings → Site). */
    val language: String = "",
    /** The name it was paired under, shown in the desktop's kiosk list. */
    val kioskName: String = "",
) {
    val isComplete: Boolean get() = serverUrl.isNotBlank() && deviceId.isNotBlank()

    /** Fees, notes and this kiosk's credential cross the site's network readable for anyone on it. */
    val isUnencrypted: Boolean get() = isComplete && !serverUrl.trim().startsWith("https://", ignoreCase = true)

    /** Takes cash: the cash use, with a note reader. */
    val takesCash: Boolean get() = usage == UsageMode.CASH && validator != ValidatorType.NONE

    /** For the attendant status line and the heartbeat. */
    val hardwareSummary: String
        get() = listOf(
            if (usage == UsageMode.CHECK_ONLY) "check only" else "cash",
            "reader ${validator.name.lowercase()}",
            "printer ${printer.name.lowercase()}",
            "scanner ${scanner.name.lowercase()}",
        ).joinToString(", ")

    fun lines(text: String): List<String> = text.lines().map { it.trim() }.filter { it.isNotEmpty() }

    /** What this kiosk really does: the PC's options (Settings → Kiosks) on top of its own setup. Never saved. */
    fun withSite(o: SiteOptions): KioskConfig = copy(
        welcomeText = o.welcomeText ?: welcomeText,
        payElsewhereText = o.payElsewhereText ?: payElsewhereText,
        receiptHeader = o.receiptHeader ?: receiptHeader,
        receiptFooter = o.receiptFooter ?: receiptFooter,
        voiceEnabled = o.voiceEnabled ?: voiceEnabled,
        soundsEnabled = o.soundsEnabled ?: soundsEnabled,
        volume = o.volume ?: volume,
        speechRate = o.speechRate ?: speechRate,
        helpEnabled = o.helpEnabled ?: helpEnabled,
        showPhotos = o.showPhotos ?: showPhotos,
        allowPlateEntry = o.allowPlateEntry ?: allowPlateEntry,
    )

    /**
     * The payment kiosk's own hardware in one step, as the original kiosk app drives it:
     * the ITL note reader on its USB (FTDI) cable, the receipt printer on USB (found by its
     * make, half cut, 58 mm paper) and the VGuang QR head read directly over USB. Ports are
     * left blank so each device is found by itself. Server, texts and voice are untouched.
     */
    fun withKioskHardware(): KioskConfig = copy(
        validator = if (usage == UsageMode.CASH) ValidatorType.ESSP else validator,
        validatorPort = "usb",
        printer = PrinterType.USB,
        printerPort = "",
        paperWidth = 32,
        printerCut = "PARTIAL",
        scanner = ScannerType.USB,
        scannerPort = "",
    )
}

/**
 * Settings in SharedPreferences; the device credential encrypted with a key that
 * never leaves the Android keystore. allowBackup is off, so neither leaves the device.
 */
class ConfigStore(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences("kiosk", Context.MODE_PRIVATE)
    private val cipher = CredentialCipher()

    fun load(): KioskConfig {
        val d = KioskConfig()
        // Settings from before per-device choices: one Simulated / Board switch.
        val legacy = runCatching { HardwareMode.valueOf(prefs.getString(HARDWARE, null) ?: "") }.getOrNull()
        val printerPort = prefs.getString(PRINTER, "") ?: ""
        val scannerPort = prefs.getString(SCANNER, "") ?: ""
        return KioskConfig(
            serverUrl = prefs.getString(SERVER, "") ?: "",
            deviceId = prefs.getString(DEVICE, "") ?: "",
            usage = enumPref(USAGE, d.usage),
            validator = enumPref(VALIDATOR_TYPE, if (legacy == HardwareMode.BOARD) ValidatorType.ESSP else d.validator),
            validatorPort = prefs.getString(VALIDATOR, null) ?: d.validatorPort,
            channels = prefs.getString(CHANNELS, null) ?: d.channels,
            validatorKey = prefs.getString(VALIDATOR_KEY, null) ?: d.validatorKey,
            printer = enumPref(PRINTER_TYPE, when {
                legacy == HardwareMode.BOARD && printerPort.isNotBlank() -> PrinterType.SERIAL
                legacy == HardwareMode.BOARD -> PrinterType.NONE
                else -> d.printer
            }),
            printerPort = printerPort,
            printerBaud = prefs.getInt(PRINTER_BAUD, d.printerBaud),
            paperWidth = prefs.getInt(PAPER_WIDTH, d.paperWidth),
            printerCut = prefs.getString(PRINTER_CUT, null) ?: d.printerCut,
            printerFeed = prefs.getInt(PRINTER_FEED, d.printerFeed),
            receiptHeader = prefs.getString(RECEIPT_HEADER, "") ?: "",
            receiptFooter = prefs.getString(RECEIPT_FOOTER, "") ?: "",
            scanner = enumPref(SCANNER_TYPE, if (scannerPort.isNotBlank()) ScannerType.SERIAL else d.scanner),
            scannerPort = scannerPort,
            scannerBaud = prefs.getInt(SCANNER_BAUD, d.scannerBaud),
            cameraFacing = prefs.getString(CAMERA_FACING, null) ?: d.cameraFacing,
            allowPlateEntry = prefs.getBoolean(ALLOW_PLATE, d.allowPlateEntry),
            showPhotos = prefs.getBoolean(SHOW_PHOTOS, d.showPhotos),
            helpEnabled = prefs.getBoolean(HELP, d.helpEnabled),
            helpPhoto = prefs.getBoolean(HELP_PHOTO, d.helpPhoto),
            helpVoice = prefs.getBoolean(HELP_VOICE, d.helpVoice),
            voiceEnabled = prefs.getBoolean(VOICE, d.voiceEnabled),
            soundsEnabled = prefs.getBoolean(SOUNDS, d.soundsEnabled),
            volume = prefs.getInt(VOLUME, d.volume),
            speechRate = prefs.getInt(SPEECH_RATE, d.speechRate),
            welcomeText = prefs.getString(WELCOME, "") ?: "",
            payElsewhereText = prefs.getString(PAY_ELSEWHERE, "") ?: "",
            serverPin = prefs.getString(SERVER_PIN, "") ?: "",
            language = prefs.getString(LANGUAGE, "") ?: "",
            kioskName = prefs.getString(KIOSK_NAME, "") ?: "",
        )
    }

    private inline fun <reified E : Enum<E>> enumPref(key: String, fallback: E): E =
        prefs.getString(key, null)?.let { stored -> enumValues<E>().firstOrNull { it.name == stored } } ?: fallback

    /** [credential] null or blank keeps the saved one. */
    fun save(config: KioskConfig, credential: String?) {
        val editor = prefs.edit()
            .putString(SERVER, config.serverUrl.trim())
            .putString(DEVICE, config.deviceId.trim())
            .remove(HARDWARE)
            .putString(USAGE, config.usage.name)
            .putString(VALIDATOR_TYPE, config.validator.name)
            .putString(VALIDATOR, config.validatorPort.trim())
            .putString(CHANNELS, config.channels.trim())
            .putString(VALIDATOR_KEY, config.validatorKey.trim())
            .putString(PRINTER_TYPE, config.printer.name)
            .putString(PRINTER, config.printerPort.trim())
            .putInt(PRINTER_BAUD, config.printerBaud)
            .putInt(PAPER_WIDTH, config.paperWidth)
            .putString(PRINTER_CUT, config.printerCut)
            .putInt(PRINTER_FEED, config.printerFeed)
            .putString(RECEIPT_HEADER, config.receiptHeader.trim())
            .putString(RECEIPT_FOOTER, config.receiptFooter.trim())
            .putString(SCANNER_TYPE, config.scanner.name)
            .putString(SCANNER, config.scannerPort.trim())
            .putInt(SCANNER_BAUD, config.scannerBaud)
            .putString(CAMERA_FACING, config.cameraFacing)
            .putBoolean(ALLOW_PLATE, config.allowPlateEntry)
            .putBoolean(SHOW_PHOTOS, config.showPhotos)
            .putBoolean(HELP, config.helpEnabled)
            .putBoolean(HELP_PHOTO, config.helpPhoto)
            .putBoolean(HELP_VOICE, config.helpVoice)
            .putBoolean(VOICE, config.voiceEnabled)
            .putBoolean(SOUNDS, config.soundsEnabled)
            .putInt(VOLUME, config.volume.coerceIn(0, 100))
            .putInt(SPEECH_RATE, config.speechRate.coerceIn(50, 200))
            .putString(WELCOME, config.welcomeText.trim())
            .putString(PAY_ELSEWHERE, config.payElsewhereText.trim())
            .putString(SERVER_PIN, config.serverPin.trim())
            .putString(LANGUAGE, config.language.trim())
            .putString(KIOSK_NAME, config.kioskName.trim())
        if (!credential.isNullOrBlank()) editor.putString(CREDENTIAL, cipher.encrypt(credential.trim()))
        editor.commit()
    }

    fun credential(): String = prefs.getString(CREDENTIAL, null)?.let { runCatching { cipher.decrypt(it) }.getOrNull() } ?: ""

    fun hasCredential(): Boolean = prefs.contains(CREDENTIAL)

    /** Setup PIN: stored as a salted PBKDF2 hash. Until one is set, setup asks for a new one. */
    fun hasSetupPin(): Boolean = prefs.contains(PIN_HASH)

    fun setSetupPin(pin: String) {
        require(SetupPin.isAcceptable(pin)) { "PIN must be 6 to 12 digits" }
        prefs.edit().putString(PIN_HASH, SetupPin.hash(pin)).remove(PIN_FAILURES).remove(PIN_LOCKED_UNTIL).commit()
    }

    sealed interface PinCheck {
        data object Ok : PinCheck
        data class Wrong(val attemptsLeft: Int) : PinCheck
        data class LockedOut(val seconds: Long) : PinCheck
    }

    /** Five wrong PINs lock setup for five minutes (wall clock; survives restarts). */
    fun checkSetupPin(pin: String, now: Long = System.currentTimeMillis()): PinCheck {
        val lockedUntil = prefs.getLong(PIN_LOCKED_UNTIL, 0)
        if (now < lockedUntil) return PinCheck.LockedOut((lockedUntil - now + 999) / 1000)
        val stored = prefs.getString(PIN_HASH, null) ?: return PinCheck.Ok
        if (SetupPin.verify(pin, stored)) {
            prefs.edit().remove(PIN_FAILURES).remove(PIN_LOCKED_UNTIL).commit()
            return PinCheck.Ok
        }
        val failures = prefs.getInt(PIN_FAILURES, 0) + 1
        return if (failures >= MAX_PIN_FAILURES) {
            prefs.edit().putInt(PIN_FAILURES, 0).putLong(PIN_LOCKED_UNTIL, now + PIN_LOCKOUT_MS).commit()
            PinCheck.LockedOut(PIN_LOCKOUT_MS / 1000)
        } else {
            prefs.edit().putInt(PIN_FAILURES, failures).commit()
            PinCheck.Wrong(MAX_PIN_FAILURES - failures)
        }
    }

    private companion object {
        const val SERVER = "server_url"
        const val DEVICE = "device_id"
        const val HARDWARE = "hardware"
        const val VALIDATOR = "validator_port"
        const val CHANNELS = "channels"
        const val PRINTER = "printer_port"
        const val PRINTER_BAUD = "printer_baud"
        const val CREDENTIAL = "credential"
        const val VALIDATOR_KEY = "validator_key"
        const val SCANNER = "scanner_port"
        const val SCANNER_BAUD = "scanner_baud"
        const val SERVER_PIN = "server_pin"
        const val LANGUAGE = "language"
        const val KIOSK_NAME = "kiosk_name"
        const val USAGE = "usage"
        const val VALIDATOR_TYPE = "validator_type"
        const val PRINTER_TYPE = "printer_type"
        const val PAPER_WIDTH = "paper_width"
        const val PRINTER_CUT = "printer_cut"
        const val PRINTER_FEED = "printer_feed"
        const val RECEIPT_HEADER = "receipt_header"
        const val RECEIPT_FOOTER = "receipt_footer"
        const val SCANNER_TYPE = "scanner_type"
        const val CAMERA_FACING = "camera_facing"
        const val ALLOW_PLATE = "allow_plate_entry"
        const val SHOW_PHOTOS = "show_photos"
        const val HELP = "help_enabled"
        const val HELP_PHOTO = "help_photo"
        const val HELP_VOICE = "help_voice"
        const val VOICE = "voice_enabled"
        const val SOUNDS = "sounds_enabled"
        const val VOLUME = "volume"
        const val SPEECH_RATE = "speech_rate"
        const val WELCOME = "welcome_text"
        const val PAY_ELSEWHERE = "pay_elsewhere_text"
        const val PIN_HASH = "setup_pin_hash"
        const val PIN_FAILURES = "setup_pin_failures"
        const val PIN_LOCKED_UNTIL = "setup_pin_locked_until"
        const val MAX_PIN_FAILURES = 5
        const val PIN_LOCKOUT_MS = 5 * 60_000L
    }
}

/** AES-GCM with a keystore key (API 23+). */
class CredentialCipher(private val alias: String = "zirp-kiosk-credential") {
    fun encrypt(plain: String): String {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val sealed = cipher.doFinal(plain.toByteArray(Charsets.UTF_8))
        return b64(cipher.iv) + ":" + b64(sealed)
    }

    fun decrypt(stored: String): String {
        val (iv, sealed) = stored.split(':', limit = 2).map { Base64.decode(it, Base64.NO_WRAP) }
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, iv))
        return String(cipher.doFinal(sealed), Charsets.UTF_8)
    }

    private fun key(): SecretKey {
        val store = KeyStore.getInstance(KEYSTORE).apply { load(null) }
        (store.getKey(alias, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE)
        generator.init(
            KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return generator.generateKey()
    }

    private fun b64(bytes: ByteArray) = Base64.encodeToString(bytes, Base64.NO_WRAP)

    private companion object {
        const val KEYSTORE = "AndroidKeyStore"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
    }
}

/** PBKDF2-HMAC-SHA1 (available on API 25), 20,000 rounds, 16-byte salt. Format: rounds:salt:hash (base64). */
object SetupPin {
    private const val ROUNDS = 20_000

    fun isAcceptable(pin: String): Boolean = pin.length in 6..12 && pin.all { it in '0'..'9' }

    fun hash(pin: String, salt: ByteArray = ByteArray(16).also { java.security.SecureRandom().nextBytes(it) }, rounds: Int = ROUNDS): String =
        "$rounds:${b64(salt)}:${b64(derive(pin, salt, rounds))}"

    fun verify(pin: String, stored: String): Boolean {
        val parts = stored.split(':')
        if (parts.size != 3) return false
        val rounds = parts[0].toIntOrNull() ?: return false
        val salt = Base64.decode(parts[1], Base64.NO_WRAP)
        val expected = Base64.decode(parts[2], Base64.NO_WRAP)
        return java.security.MessageDigest.isEqual(expected, derive(pin, salt, rounds))
    }

    private fun derive(pin: String, salt: ByteArray, rounds: Int): ByteArray =
        javax.crypto.SecretKeyFactory.getInstance("PBKDF2WithHmacSHA1")
            .generateSecret(javax.crypto.spec.PBEKeySpec(pin.toCharArray(), salt, rounds, 256))
            .encoded

    private fun b64(bytes: ByteArray) = Base64.encodeToString(bytes, Base64.NO_WRAP)
}
