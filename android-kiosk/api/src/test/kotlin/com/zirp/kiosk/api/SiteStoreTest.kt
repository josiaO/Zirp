package com.zirp.kiosk.api

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException
import java.lang.reflect.Proxy
import java.security.MessageDigest

class SiteStoreTest {
    @get:Rule val temp = TemporaryFolder()

    private val served = mutableMapOf<String, ByteArray>()
    private val asked = mutableListOf<String>()
    private var site = SiteKiosk()

    private val nothing = Proxy.newProxyInstance(javaClass.classLoader, arrayOf(KioskApi::class.java)) { _, m, _ -> error("unexpected ${m.name}") } as KioskApi
    private val api = object : KioskApi by nothing {
        override suspend fun site() = this@SiteStoreTest.site
        override suspend fun image(path: String): ByteArray { asked += path; return served.getValue(path) }
    }

    private fun file(name: String, bytes: ByteArray, sentBytes: ByteArray = bytes): SiteFile {
        val url = "/kiosk/v1/site/media/${name.substringBeforeLast('.')}"
        served[url] = sentBytes
        return SiteFile(name, MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }, bytes.size.toLong(), url)
    }

    @Test
    fun collectsOnceAndRemovesWhatIsGone() = runTest {
        val store = SiteStore(temp.root)
        site = SiteKiosk("v1", SiteOptions(volume = 40), listOf(file("sw/paid.mp3", byteArrayOf(1, 2)), file("sounds/tap.wav", byteArrayOf(3))))
        store.sync(api)
        assertEquals(2, File(temp.root, "sw/paid.mp3").length())
        assertEquals(site, SiteStore(temp.root).load())          // still there after a restart

        site = site.copy(version = "v2", files = listOf(file("sw/paid.ogg", byteArrayOf(9)), site.files[1]))
        asked.clear()
        store.sync(api)
        assertEquals(listOf("/kiosk/v1/site/media/sw/paid"), asked) // the unchanged sound is not fetched again
        assertFalse(File(temp.root, "sw/paid.mp3").exists())
        assertTrue(File(temp.root, "sw/paid.ogg").exists())
    }

    @Test
    fun aDamagedFileKeepsTheOldOneAndTriesAgain() = runTest {
        val store = SiteStore(temp.root)
        site = SiteKiosk("v1", files = listOf(file("en/paid.mp3", byteArrayOf(1))))
        store.sync(api)
        site = SiteKiosk("v2", files = listOf(file("en/paid.mp3", byteArrayOf(5, 6), sentBytes = byteArrayOf(5))))
        assertTrue(runCatching { store.sync(api) }.exceptionOrNull() is IOException)
        assertEquals("v1", store.load().version)
        assertEquals(1, File(temp.root, "en/paid.mp3").length())
    }

    @Test
    fun neverWritesOutsideItsFolder() = runTest {
        site = SiteKiosk("v1", files = listOf(file("en/../../evil.mp3", byteArrayOf(1))))
        assertTrue(runCatching { SiteStore(temp.root).sync(api) }.isFailure)
        assertTrue(asked.isEmpty())
    }
}
