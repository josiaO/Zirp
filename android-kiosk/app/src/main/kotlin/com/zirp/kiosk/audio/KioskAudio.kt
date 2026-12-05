package com.zirp.kiosk.audio

import android.content.Context
import android.media.AudioManager
import android.util.Log
import com.zirp.kiosk.TAG
import com.zirp.kiosk.config.KioskConfig

/** Sounds and voice for the whole app, set from the kiosk's configuration. */
class KioskAudio(private val context: Context) {
    val sounds by lazy { Sounds(context) }
    val voice by lazy { VoiceGuide(context) }

    /**
     * Applies setup: on/off, speed, and the device's media volume. A locked
     * kiosk has no volume keys a site can reach, so setup's volume sets it.
     */
    fun apply(config: KioskConfig) {
        sounds.enabled = config.soundsEnabled
        voice.enabled = config.voiceEnabled
        voice.rate = config.speechRate.coerceIn(50, 200) / 100f
        sounds.volume = 1f
        voice.volume = 1f
        setDeviceVolume(config.volume)
    }

    fun setDeviceVolume(percent: Int) {
        try {
            val audio = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
            val max = audio.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
            audio.setStreamVolume(AudioManager.STREAM_MUSIC, (max * percent.coerceIn(0, 100) + 50) / 100, 0)
        } catch (e: Exception) {
            Log.w(TAG, "cannot set the volume", e)    // do-not-disturb policy on some boards
        }
    }
}
