package com.zirp.kiosk.audio

import android.content.Context
import android.media.AudioAttributes
import android.media.SoundPool
import android.util.Log
import com.zirp.kiosk.R
import com.zirp.kiosk.TAG

/** Short alert sounds. Each can be replaced by a file in sounds/ (see [MediaFiles]). */
enum class Sound(val key: String, val raw: Int, val label: String) {
    TAP("tap", R.raw.tap, "Button press"),
    ATTENTION("attention", R.raw.attention, "Ticket found"),
    NOTE("note", R.raw.note, "Note accepted"),
    SUCCESS("success", R.raw.success, "Paid"),
    ERROR("error", R.raw.error, "Problem"),
    HELP("help", R.raw.help, "Help sent"),
}

class Sounds(private val context: Context) {
    private val pool: SoundPool = SoundPool.Builder()
        .setMaxStreams(3)
        .setAudioAttributes(
            AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_ASSISTANCE_SONIFICATION)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build(),
        )
        .build()
    private val ids = mutableMapOf<Sound, Int>()

    @Volatile var enabled = true

    /** 0..1, on top of the device volume. */
    @Volatile var volume = 1f

    init {
        reload()
    }

    /** Loads the built-in sounds, or the site's replacements. Call after an import. */
    @Synchronized
    fun reload() {
        ids.values.forEach { runCatching { pool.unload(it) } }
        ids.clear()
        for (sound in Sound.entries) {
            val custom = MediaFiles.soundFile(context, sound.key)
            ids[sound] = try {
                if (custom != null) pool.load(custom.absolutePath, 1) else pool.load(context, sound.raw, 1)
            } catch (e: Exception) {
                Log.w(TAG, "sound ${sound.key} not loaded", e)
                pool.load(context, sound.raw, 1)
            }
        }
    }

    fun play(sound: Sound, force: Boolean = false) {
        if (!enabled && !force) return
        val id = ids[sound] ?: return
        pool.play(id, volume, volume, 1, 0, 1f)
    }

    fun release() = pool.release()
}
