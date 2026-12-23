package com.zirp.kiosk.audio

import android.content.Context
import java.io.File

/**
 * Where a site's own recordings live on the kiosk:
 *
 *     Android/data/com.zirp.kiosk/files/voice/en/<prompt>.mp3   (and sw/)
 *     Android/data/com.zirp.kiosk/files/sounds/<sound>.wav
 *
 * Setup records into these folders, imports from a USB stick into them, and
 * `adb push` can fill them too. Files uploaded on the PC (Settings → Kiosks) are kept
 * apart, in files/site/, and used when this kiosk has none of its own. Any of mp3, m4a, aac, ogg, wav, 3gp or amr plays.
 */
object MediaFiles {
    val EXTENSIONS = listOf("mp3", "m4a", "aac", "ogg", "wav", "3gp", "amr")

    fun base(context: Context): File = context.getExternalFilesDir(null) ?: context.filesDir

    fun voiceDir(context: Context, language: String): File = File(base(context), "voice/$language")

    fun soundsDir(context: Context): File = File(base(context), "sounds")

    fun find(dir: File, name: String): File? =
        EXTENSIONS.asSequence().map { File(dir, "$name.$it") }.firstOrNull { it.isFile && it.length() > 0 }

    fun voiceClip(context: Context, language: String, key: String): File? = ownVoice(context, language, key) ?: find(File(siteDir(context), language), key)

    fun soundFile(context: Context, name: String): File? = ownSound(context, name) ?: find(File(siteDir(context), "sounds"), name)

    /** Recorded or imported on this kiosk. */
    fun ownVoice(context: Context, language: String, key: String): File? = find(voiceDir(context, language), key)

    fun ownSound(context: Context, name: String): File? = find(soundsDir(context), name)

    /** What the PC sent (SiteStore). */
    fun siteDir(context: Context): File = File(base(context), "site")

    /** Removes every recording of [name] in [dir], whatever its format. */
    fun delete(dir: File, name: String) {
        EXTENSIONS.forEach { File(dir, "$name.$it").delete() }
    }
}
