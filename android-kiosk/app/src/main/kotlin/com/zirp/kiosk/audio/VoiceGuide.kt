package com.zirp.kiosk.audio

import android.content.Context
import android.content.res.Configuration
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.os.Bundle
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.speech.tts.Voice
import android.util.Log
import androidx.annotation.StringRes
import com.zirp.kiosk.R
import com.zirp.kiosk.TAG
import java.io.File
import java.util.Locale

/**
 * What the kiosk says. Each prompt has a sentence in English and Kiswahili
 * (strings voice_*). [VoiceGuide] plays the site's own recording of it when
 * there is one, else speaks the sentence with the device's text-to-speech.
 *
 * Sentences with an amount speak it only through text-to-speech; a recording
 * replaces the whole sentence, so record those without the amount ("Please
 * insert your notes") or leave them to the voice engine.
 */
enum class Prompt(val key: String, @StringRes val text: Int, val label: String) {
    WELCOME("welcome", R.string.voice_welcome, "Welcome (a driver touches the start screen)"),
    FOUND("found", R.string.voice_found, "Ticket found, amount to pay"),
    FOUND_PAY_ELSEWHERE("found_pay_elsewhere", R.string.voice_found_pay_elsewhere, "Ticket found, pay elsewhere (check-only kiosk)"),
    NOTHING_TO_PAY("nothing_to_pay", R.string.voice_nothing_to_pay, "Nothing to pay"),
    NOT_FOUND("not_found", R.string.voice_not_found, "Ticket not found"),
    INSERT_NOTES("insert_notes", R.string.voice_insert_notes, "Insert your notes"),
    NOTE_ACCEPTED("note_accepted", R.string.voice_note_accepted, "Note accepted, amount left"),
    NOTE_RETURNED("note_returned", R.string.voice_note_returned, "Note returned"),
    PAID("paid", R.string.voice_paid, "Paid, take your receipt"),
    CHANGE("change", R.string.voice_change, "Collect your change"),
    PART_PAID("part_paid", R.string.voice_part_paid, "Part paid"),
    NO_CASH_TAKEN("no_cash_taken", R.string.voice_no_cash_taken, "Cancelled, nothing charged"),
    CALL_ATTENDANT("call_attendant", R.string.voice_call_attendant, "Please call the attendant"),
    SERVER_DOWN("server_down", R.string.voice_server_down, "The parking system is not answering"),
    HELP_OFFER("help_offer", R.string.voice_help_offer, "Help screen opened"),
    HELP_RECORD("help_record", R.string.voice_help_record, "Speak after the tone"),
    HELP_SENT("help_sent", R.string.voice_help_sent, "Help request sent"),
    HELP_COMING("help_coming", R.string.voice_help_coming, "The attendant is coming"),
}

class VoiceGuide(private val context: Context) : TextToSpeech.OnInitListener {
    private val tts: TextToSpeech? = runCatching { TextToSpeech(context.applicationContext, this) }.getOrNull()
    @Volatile private var ttsReady = false
    private var player: MediaPlayer? = null

    @Volatile var enabled = true

    /** 0..1, on top of the device volume. */
    @Volatile var volume = 1f

    /** 1.0 = normal speed. */
    @Volatile var rate = 0.95f

    /** Voices that failed to speak on this device (broken or missing voice data); never chosen again. */
    private val badVoices = java.util.Collections.synchronizedSet(mutableSetOf<String>())
    @Volatile private var lastUtterance: String? = null
    private val utteranceVoice = java.util.concurrent.ConcurrentHashMap<String, Pair<String, Pair<String, String>>>()

    override fun onInit(status: Int) {
        ttsReady = status == TextToSpeech.SUCCESS
        if (!ttsReady) Log.w(TAG, "text-to-speech not available (status $status)")
        tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(utteranceId: String?) {}
            override fun onDone(utteranceId: String?) { utteranceId?.let { utteranceVoice.remove(it) } }
            @Deprecated("Deprecated in Java")
            override fun onError(utteranceId: String?) = failed(utteranceId)
            override fun onError(utteranceId: String?, errorCode: Int) = failed(utteranceId)
        })
    }

    /** A voice that could not speak: remember it and say the same text once more with the next voice. */
    private fun failed(utteranceId: String?) {
        val (voice, retry) = utteranceId?.let { utteranceVoice.remove(it) } ?: return
        if (utteranceId != lastUtterance) return     // replaced by a newer sentence, not a broken voice
        if (voice.isEmpty() || !badVoices.add(voice)) return
        Log.w(TAG, "text-to-speech voice $voice failed; trying another")
        speak(retry.first, retry.second, force = true)
    }

    private fun candidates(language: String) =
        if (language == "sw") listOf(Locale("sw", "TZ"), Locale("sw", "KE"), Locale("sw")) else listOf(Locale.UK, Locale.US, Locale.ENGLISH)

    /**
     * The installed voice to speak [language] with: same language, voice data on
     * the device (offline first, the kiosk is LAN-first), not known to fail.
     */
    fun ttsVoice(language: String): Voice? {
        val engine = tts ?: return null
        if (!ttsReady) return null
        val voices = runCatching { engine.voices }.getOrNull().orEmpty()
        val wanted = candidates(language)
        return voices
            .filter { it.locale.language == wanted.first().language && it.name !in badVoices }
            .filter { TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED !in it.features.orEmpty() }
            .sortedWith(compareBy<Voice>(
                { it.isNetworkConnectionRequired },
                { v -> wanted.indexOfFirst { it.country.isNotEmpty() && it.country == v.locale.country }.let { if (it < 0) 99 else it } },
                { -it.quality },
            ))
            .firstOrNull()
    }

    /** The Locale this device can speak [language] in, or null. */
    fun ttsLocale(language: String): Locale? {
        val engine = tts ?: return null
        if (!ttsReady) return null
        ttsVoice(language)?.let { return it.locale }
        if (runCatching { engine.voices }.getOrNull().isNullOrEmpty().not()) return null
        // Engines that list no voices: trust isLanguageAvailable.
        return candidates(language).firstOrNull { runCatching { engine.isLanguageAvailable(it) >= TextToSpeech.LANG_AVAILABLE }.getOrDefault(false) }
    }

    /** For setup: what each language will sound like. */
    fun describe(language: String): String {
        val name = if (language == "sw") "Kiswahili" else "English"
        val recorded = Prompt.entries.count { MediaFiles.voiceClip(context, language, it.key) != null }
        val engine = when {
            tts == null -> "no text-to-speech engine on this device"
            !ttsReady -> "text-to-speech starting…"
            ttsLocale(language) != null -> "text-to-speech voice available"
            else -> "no text-to-speech voice for $name (install one in Android settings, or record the prompts)"
        }
        return "$name: $recorded of ${Prompt.entries.size} prompts recorded; $engine"
    }

    fun sentence(prompt: Prompt, language: String, vararg args: Any): String {
        val config = Configuration(context.resources.configuration).apply { setLocale(Locale(language)) }
        val res = context.createConfigurationContext(config).resources
        return if (args.isEmpty()) res.getString(prompt.text) else res.getString(prompt.text, *args)
    }

    /** Says [prompt]; stops whatever was being said. Silent when voice is off or nothing can say it. */
    fun say(prompt: Prompt, language: String, vararg args: Any, force: Boolean = false) {
        if (!enabled && !force) return
        stop()
        val clip = MediaFiles.voiceClip(context, language, prompt.key)
        if (clip != null) {
            play(clip)
        } else {
            speak(sentence(prompt, language, *args), language)
        }
    }

    /** Free text, e.g. the attendant's reply. */
    fun speak(text: String, language: String, force: Boolean = false) {
        if ((!enabled && !force) || text.isBlank()) return
        val engine = tts ?: return
        val voice = ttsVoice(language)
        if (voice != null) {
            engine.voice = voice
        } else {
            engine.language = ttsLocale(language) ?: return     // never read Kiswahili with an English voice
        }
        engine.setSpeechRate(rate)
        val params = Bundle().apply { putFloat(TextToSpeech.Engine.KEY_PARAM_VOLUME, volume) }
        val id = "zirp-${System.nanoTime()}"
        utteranceVoice[id] = (voice?.name ?: "") to (text to language)
        lastUtterance = id
        engine.speak(text, TextToSpeech.QUEUE_FLUSH, params, id)
    }

    fun play(file: File) {
        stop()
        try {
            player = MediaPlayer().apply {
                setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                setDataSource(file.absolutePath)
                setVolume(volume, volume)
                setOnCompletionListener { it.release(); if (player === it) player = null }
                prepare()
                start()
            }
        } catch (e: Exception) {
            Log.w(TAG, "cannot play ${file.name}", e)
            player?.release()
            player = null
        }
    }

    fun stop() {
        lastUtterance = null
        runCatching { tts?.stop() }
        player?.let { runCatching { it.stop() }; it.release() }
        player = null
    }

    fun release() {
        stop()
        runCatching { tts?.shutdown() }
    }
}
