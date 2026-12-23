package com.zirp.kiosk.contract

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

/** Security choices that live in the app's own files, where no unit test would notice a change. */
class AppSourceTest {
    private val root = File(System.getProperty("kiosk.root"))
    private val sources = root.walkTopDown().onEnter { it.name !in setOf("build", "test") }.filter { it.extension == "kt" }.toList()
    private val manifest: Element = DocumentBuilderFactory.newInstance().newDocumentBuilder()
        .parse(root.resolve("app/src/main/AndroidManifest.xml")).documentElement

    private fun all(tag: String): List<Element> = manifest.getElementsByTagName(tag).let { n -> (0 until n.length).map { n.item(it) as Element } }

    @Test
    fun otherAppsReachOnlyWhatAndroidNeeds() {
        val open = listOf("activity", "receiver", "service", "provider").flatMap(::all)
            .filter { it.getAttribute("android:exported") == "true" }.associateBy { it.getAttribute("android:name") }
        assertEquals(setOf(".ui.MainActivity", ".ui.HomeScreen", ".system.KioskAdminReceiver"), open.keys)
        assertEquals("android.permission.BIND_DEVICE_ADMIN", open.getValue(".system.KioskAdminReceiver").getAttribute("android:permission"))
        assertEquals("false", all("application").single().getAttribute("android:allowBackup"))
    }

    @Test
    fun theStartReceiverIgnoresEverythingButTheStart() {
        val code = sources.single { it.name == "BootReceiver.kt" }.readText()
        val body = code.substringAfter("override fun onReceive").substringAfter("{").trimStart()
        assertTrue(body, body.startsWith("if (intent.action != Intent.ACTION_BOOT_COMPLETED) return"))
    }

    /** Whatever is logged ends up in logcat, on a board anyone with a cable can read. */
    @Test
    fun nothingSecretIsLogged() {
        assertTrue(sources.size > 30)
        val logging = Regex("""\b(Log\.[a-z]+|log|println)\s*\(""")
        val secret = Regex("""credential|secret|password|token|\bpin\b|newPin|serverPin|validatorKey|Bearer|config\b(?!\.\w)""", RegexOption.IGNORE_CASE)
        val found = sources.flatMap { file ->
            file.readLines().filter { logging.containsMatchIn(it) && secret.containsMatchIn(it.substringAfter("(")) }.map { "${file.name}: ${it.trim()}" }
        }
        assertEquals(emptyList<String>(), found)
        for (file in sources) assertFalse(file.name, file.readText().contains("HttpLoggingInterceptor"))
    }

    /** The one place that skips the host name check is the client that checks the pin. */
    @Test
    fun theHostNameCheckIsSkippedOnlyWithAPin() {
        assertEquals(listOf("PinnedTls.kt"), sources.filter { it.readText().contains(".hostnameVerifier") }.map { it.name })
        assertEquals(setOf("HttpKioskApi.kt"), sources.filter { it.readText().contains("PinnedTls.client(") }.map { it.name }.toSet())
    }
}
