package com.zirp.kiosk.help

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.media.MediaRecorder
import android.os.Build
import android.util.Log
import androidx.core.content.ContextCompat
import com.zirp.kiosk.TAG
import java.io.File

/**
 * Records from the microphone into an AAC (.m4a) file: a driver's message to
 * the attendant, or a site's own voice prompt in setup.
 */
class VoiceRecorder(private val context: Context) {
    private var recorder: MediaRecorder? = null
    private var target: File? = null
    private var startedAt = 0L

    val allowed: Boolean
        get() = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    val recording: Boolean get() = recorder != null

    val elapsedMillis: Long get() = if (recorder == null) 0 else System.currentTimeMillis() - startedAt

    /** 0..1, for a level meter. */
    val level: Float
        get() = runCatching { (recorder?.maxAmplitude ?: 0) / 32767f }.getOrDefault(0f).coerceIn(0f, 1f)

    /** Starts recording into [file] (replaced). [maxSeconds] stops it by itself and calls [onLimit]. */
    fun start(file: File, maxSeconds: Int, voiceQuality: Boolean = false, onLimit: () -> Unit = {}): Boolean {
        if (!allowed) return false
        stop()
        file.parentFile?.mkdirs()
        file.delete()
        val r = if (Build.VERSION.SDK_INT >= 31) MediaRecorder(context) else @Suppress("DEPRECATION") MediaRecorder()
        return try {
            r.setAudioSource(MediaRecorder.AudioSource.MIC)
            r.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            r.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            r.setAudioChannels(1)
            r.setAudioSamplingRate(if (voiceQuality) 44100 else 16000)
            r.setAudioEncodingBitRate(if (voiceQuality) 96000 else 32000)
            r.setMaxDuration(maxSeconds * 1000)
            r.setOnInfoListener { _, what, _ -> if (what == MediaRecorder.MEDIA_RECORDER_INFO_MAX_DURATION_REACHED) onLimit() }
            r.setOutputFile(file.absolutePath)
            r.prepare()
            r.start()
            recorder = r
            target = file
            startedAt = System.currentTimeMillis()
            true
        } catch (e: Exception) {
            Log.w(TAG, "cannot record", e)
            runCatching { r.release() }
            file.delete()
            false
        }
    }

    /** The recording, or null when nothing usable was recorded (under half a second). */
    fun stop(): File? {
        val r = recorder ?: return null
        val file = target
        val long = System.currentTimeMillis() - startedAt >= 500
        recorder = null
        target = null
        val ok = runCatching { r.stop() }.isSuccess
        runCatching { r.release() }
        if (!ok || !long || file == null || !file.isFile || file.length() == 0L) {
            file?.delete()
            return null
        }
        return file
    }
}
