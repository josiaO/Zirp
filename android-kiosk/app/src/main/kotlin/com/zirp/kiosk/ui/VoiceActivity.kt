package com.zirp.kiosk.ui

import android.Manifest
import android.content.Intent
import android.graphics.Typeface
import android.net.Uri
import android.os.Bundle
import android.provider.DocumentsContract
import android.util.TypedValue
import android.view.View
import android.widget.Button
import android.widget.LinearLayout
import android.widget.RadioButton
import android.widget.RadioGroup
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.zirp.kiosk.R
import com.zirp.kiosk.audio.MediaFiles
import com.zirp.kiosk.audio.Prompt
import com.zirp.kiosk.audio.Sound
import com.zirp.kiosk.container
import com.zirp.kiosk.help.VoiceRecorder
import java.io.File

/**
 * The site's own voice: record each sentence on the kiosk, or import files
 * from a USB stick, in English and Kiswahili. Alert sounds can be replaced the
 * same way. Opened from setup (behind the setup PIN).
 *
 * Import takes a folder with any of:
 *     en/<prompt>.mp3   sw/<prompt>.mp3   sounds/<sound>.wav
 *     en_<prompt>.mp3   sw_<prompt>.mp3   <sound>.wav            (all in one folder)
 * where <prompt> and <sound> are the names shown on this screen.
 */
class VoiceActivity : AppCompatActivity() {
    private val audio by lazy { container.audio }
    private val recorder by lazy { VoiceRecorder(this) }
    private var language = "en"
    private var recordingKey: String? = null
    private lateinit var list: LinearLayout
    private lateinit var status: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(24), dp(24), dp(24))
            setBackgroundColor(ContextCompat.getColor(context, R.color.surface))
        }
        root.addView(text(getString(R.string.voice_activity_title), 28f, bold = true))
        root.addView(text(
            "Each sentence the kiosk says can be your own recording. Recorded sentences are played as they are; " +
                "sentences you leave unrecorded are spoken by the device's voice, with the amounts. " +
                "Press Record, speak, press Stop. Or import files from a USB stick or the kiosk's storage.\n\n" +
                "File names: en/<name>.mp3, sw/<name>.mp3 and sounds/<name>.wav (mp3, m4a, ogg, wav). " +
                "On the kiosk they are kept in ${MediaFiles.base(this).absolutePath}.",
            15f,
        ))
        status = text("", 15f).also { it.setTextColor(ContextCompat.getColor(this, R.color.accent_dark)) }
        root.addView(status)

        val languages = RadioGroup(this).apply { orientation = RadioGroup.HORIZONTAL }
        val en = RadioButton(this).apply { id = View.generateViewId(); text = "English" }
        val sw = RadioButton(this).apply { id = View.generateViewId(); text = "Kiswahili" }
        languages.addView(en)
        languages.addView(sw)
        languages.check(en.id)
        languages.setOnCheckedChangeListener { _, checked ->
            stopRecording()
            language = if (checked == sw.id) "sw" else "en"
            render()
        }
        root.addView(languages)

        val actions = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        actions.addView(button("Import from a folder…", weight = 1f) {
            startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT_TREE), IMPORT)
        })
        actions.addView(button("Remove this language's recordings", weight = 1f) {
            Prompt.entries.forEach { MediaFiles.delete(MediaFiles.voiceDir(this, language), it.key) }
            render()
        })
        root.addView(actions)

        list = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        root.addView(list)
        setContentView(ScrollView(this).apply { addView(root) })
        if (!recorder.allowed) requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), MIC)
        render()
    }

    override fun onPause() {
        stopRecording()
        audio.voice.stop()
        super.onPause()
    }

    private fun render() {
        list.removeAllViews()
        list.addView(text(if (language == "sw") "Voice prompts · Kiswahili" else "Voice prompts · English", 20f, bold = true, top = 16))
        for (prompt in Prompt.entries) {
            val clip = MediaFiles.ownVoice(this, language, prompt.key)
            val fromPc = clip == null && MediaFiles.voiceClip(this, language, prompt.key) != null
            val card = card()
            card.addView(text(prompt.label, 17f, bold = true))
            card.addView(text("“" + audio.voice.sentence(prompt, language, "…", "…") + "”", 15f))
            card.addView(text(
                "Name: ${prompt.key} · " + (clip?.let { "your recording (${it.extension})" } ?: if (fromPc) "recording from the Zirp PC" else "device voice"),
                13f,
            ).also { it.setTextColor(ContextCompat.getColor(this, R.color.muted)) })
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            row.addView(button("Play", weight = 1f) {
                stopRecording()
                audio.voice.say(prompt, language, "4,000", "1,000", force = true)
            })
            val recording = recordingKey == prompt.key
            row.addView(button(if (recording) "Stop" else "Record", weight = 1f) {
                if (recording) stopRecording() else startRecording(prompt)
            })
            row.addView(button("Remove my recording", weight = 1f) {
                stopRecording()
                MediaFiles.delete(MediaFiles.voiceDir(this, language), prompt.key)
                render()
            }.also { it.isEnabled = clip != null })
            card.addView(row)
            list.addView(card)
        }

        list.addView(text("Alert sounds", 20f, bold = true, top = 24))
        for (sound in Sound.entries) {
            val custom = MediaFiles.ownSound(this, sound.key)
            val fromPc = custom == null && MediaFiles.soundFile(this, sound.key) != null
            val card = card()
            card.addView(text(sound.label, 17f, bold = true))
            card.addView(text("Name: ${sound.key} · " + (custom?.let { "your sound (${it.extension})" } ?: if (fromPc) "sound from the Zirp PC" else "built in"), 13f)
                .also { it.setTextColor(ContextCompat.getColor(this, R.color.muted)) })
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            row.addView(button("Play", weight = 1f) { audio.sounds.play(sound, force = true) })
            row.addView(button("Remove my sound", weight = 1f) {
                MediaFiles.delete(MediaFiles.soundsDir(this), sound.key)
                audio.sounds.reload()
                render()
            }.also { it.isEnabled = custom != null })
            card.addView(row)
            list.addView(card)
        }
    }

    private fun startRecording(prompt: Prompt) {
        stopRecording()
        audio.voice.stop()
        if (!recorder.allowed) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), MIC)
            return
        }
        val dir = MediaFiles.voiceDir(this, language)
        val target = File(dir, "${prompt.key}.recording.m4a")
        if (recorder.start(target, 30, voiceQuality = true) { runOnUiThread { stopRecording() } }) {
            recordingKey = prompt.key
            status.text = "Recording \"${prompt.label}\"… speak now, then press Stop (30 s at most)."
        } else {
            status.text = "Could not start recording. Is the microphone allowed and free?"
        }
        render()
    }

    private fun stopRecording() {
        val key = recordingKey ?: return
        recordingKey = null
        val file = recorder.stop()
        val dir = MediaFiles.voiceDir(this, language)
        if (file != null) {
            MediaFiles.delete(dir, key)
            file.renameTo(File(dir, "$key.m4a"))
            status.text = "Saved your recording of \"$key\". Press Play to hear it."
        } else {
            status.text = "Nothing recorded (too short)."
        }
        render()
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
        val tree = data?.data
        if (requestCode != IMPORT || resultCode != RESULT_OK || tree == null) return
        val count = runCatching { importTree(tree) }.getOrElse {
            status.text = "Import failed: ${it.message}"
            return
        }
        audio.sounds.reload()
        status.text = if (count == 0) "No matching files found. Names must be like en/paid.mp3, sw/paid.mp3 or sounds/tap.wav." else "Imported $count file(s)."
        render()
    }

    /** Copies the files whose names match a prompt or a sound. Returns how many. */
    private fun importTree(tree: Uri): Int {
        val prompts = Prompt.entries.map { it.key }.toSet()
        val sounds = Sound.entries.map { it.key }.toSet()
        var copied = 0

        fun copy(docUri: Uri, target: File, name: String) {
            target.parentFile?.mkdirs()
            MediaFiles.delete(target.parentFile!!, name)
            contentResolver.openInputStream(docUri)?.use { input -> target.outputStream().use { input.copyTo(it) } }
            copied++
        }

        fun walk(documentId: String, folder: String, depth: Int) {
            val children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, documentId)
            val columns = arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME, DocumentsContract.Document.COLUMN_MIME_TYPE)
            contentResolver.query(children, columns, null, null, null)?.use { c ->
                while (c.moveToNext()) {
                    val id = c.getString(0)
                    val name = c.getString(1) ?: continue
                    val mime = c.getString(2) ?: ""
                    if (mime == DocumentsContract.Document.MIME_TYPE_DIR) {
                        if (depth < 2) walk(id, name.lowercase(), depth + 1)
                        continue
                    }
                    val extension = name.substringAfterLast('.', "").lowercase()
                    if (extension !in MediaFiles.EXTENSIONS) continue
                    val base = name.substringBeforeLast('.').lowercase()
                    val uri = DocumentsContract.buildDocumentUriUsingTree(tree, id)
                    when {
                        folder in setOf("en", "sw") && base in prompts -> copy(uri, File(MediaFiles.voiceDir(this, folder), "$base.$extension"), base)
                        folder == "sounds" && base in sounds -> copy(uri, File(MediaFiles.soundsDir(this), "$base.$extension"), base)
                        base.length > 3 && base.substring(0, 3) in setOf("en_", "sw_") && base.substring(3) in prompts ->
                            copy(uri, File(MediaFiles.voiceDir(this, base.substring(0, 2)), "${base.substring(3)}.$extension"), base.substring(3))
                        base in sounds -> copy(uri, File(MediaFiles.soundsDir(this), "$base.$extension"), base)
                    }
                }
            }
        }

        walk(DocumentsContract.getTreeDocumentId(tree), "", 0)
        return copied
    }

    // --- small view helpers ----------------------------------------------------------

    private fun dp(value: Int) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value.toFloat(), resources.displayMetrics).toInt()

    private fun text(value: String, size: Float, bold: Boolean = false, top: Int = 4) = TextView(this).apply {
        text = value
        setTextSize(TypedValue.COMPLEX_UNIT_SP, size)
        setTextColor(ContextCompat.getColor(context, R.color.ink))
        if (bold) setTypeface(typeface, Typeface.BOLD)
        setPadding(0, dp(top), 0, dp(4))
    }

    private fun button(label: String, weight: Float = 0f, onClick: () -> Unit) = Button(this).apply {
        text = label
        isAllCaps = false
        setOnClickListener { onClick() }
        if (weight > 0f) layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, weight)
    }

    private fun card() = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setBackgroundResource(R.drawable.sheet)
        setPadding(dp(16), dp(12), dp(16), dp(12))
        layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = dp(10) }
    }

    private companion object {
        const val IMPORT = 21
        const val MIC = 22
    }
}
