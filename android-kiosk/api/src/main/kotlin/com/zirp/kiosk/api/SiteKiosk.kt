package com.zirp.kiosk.api

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import java.io.File
import java.io.IOException
import java.security.MessageDigest

/** What Settings → Kiosks on the PC sets for every kiosk. null = this kiosk's own setup decides. */
@Serializable
data class SiteOptions(
    /** "cyber" or "light". */
    val look: String? = null,
    @SerialName("welcome_text") val welcomeText: String? = null,
    @SerialName("pay_elsewhere_text") val payElsewhereText: String? = null,
    @SerialName("receipt_header") val receiptHeader: String? = null,
    @SerialName("receipt_footer") val receiptFooter: String? = null,
    @SerialName("voice_enabled") val voiceEnabled: Boolean? = null,
    @SerialName("sounds_enabled") val soundsEnabled: Boolean? = null,
    val volume: Int? = null,
    @SerialName("speech_rate") val speechRate: Int? = null,
    @SerialName("help_enabled") val helpEnabled: Boolean? = null,
    @SerialName("show_photos") val showPhotos: Boolean? = null,
    @SerialName("allow_plate_entry") val allowPlateEntry: Boolean? = null,
)

/** A recording or a sound: [name] is `en/paid.mp3`, `sw/paid.mp3` or `sounds/tap.wav`. */
@Serializable
data class SiteFile(val name: String, val sha256: String, val size: Long = 0, val url: String)

@Serializable
data class SiteKiosk(val version: String = "", val options: SiteOptions = SiteOptions(), val files: List<SiteFile> = emptyList())

/**
 * This kiosk's copy of [SiteKiosk]: the files in [dir] and `site.json`, so voice
 * and options work from the first second and with the PC switched off.
 */
class SiteStore(private val dir: File) {
    private val index = File(dir, "site.json")

    fun load(): SiteKiosk =
        runCatching { KioskJson.decodeFromString(SiteKiosk.serializer(), index.readText()) }.getOrDefault(SiteKiosk())

    /**
     * Collects what changed. The version is written last, so a sync cut short starts
     * again at the next heartbeat; a file is only replaced by a complete, checked one.
     */
    suspend fun sync(api: KioskApi): SiteKiosk {
        val site = api.site()
        for (file in site.files) {
            if (!NAME.matches(file.name)) throw IOException("not a kiosk file name: ${file.name}")
            val target = File(dir, file.name)
            if (target.isFile && sha256(target.readBytes()) == file.sha256) continue
            val bytes = api.image(file.url)
            if (sha256(bytes) != file.sha256) throw IOException("${file.name} did not arrive complete")
            replace(target, bytes)
        }
        val wanted = site.files.map { it.name }.toSet()
        for (folder in FOLDERS) {
            File(dir, folder).listFiles().orEmpty().filter { "$folder/${it.name}" !in wanted }.forEach { it.delete() }
        }
        replace(index, KioskJson.encodeToString(SiteKiosk.serializer(), site).toByteArray())
        return site
    }

    private fun replace(target: File, bytes: ByteArray) {
        target.parentFile?.mkdirs()
        val part = File(target.parentFile, "${target.name}.part")
        part.writeBytes(bytes)
        if (!part.renameTo(target)) {
            target.delete()                     // Windows (tests) does not rename over a file
            if (!part.renameTo(target)) throw IOException("cannot write ${target.name}")
        }
    }

    private fun sha256(bytes: ByteArray) =
        MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    private companion object {
        val FOLDERS = listOf("en", "sw", "sounds")
        val NAME = Regex("(en|sw|sounds)/[a-z_]+\\.(mp3|m4a|aac|ogg|wav|3gp|amr)")
    }
}
