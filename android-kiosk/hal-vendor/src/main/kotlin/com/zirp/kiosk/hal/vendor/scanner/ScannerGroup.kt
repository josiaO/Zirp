package com.zirp.kiosk.hal.vendor.scanner

import com.zirp.kiosk.hal.QrScanner
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.merge
import java.io.Closeable

/**
 * Serial scanners on several ports at once, when setup cannot tell which port is the
 * scanner: a kiosk often has several identical USB serial cables (the scanner, card
 * reader, barrier...). The first port a real code comes from is the scanner: it is kept,
 * [onFound] is told its name and speed (to save them in setup), and the others are let go.
 * With one member it only reports the speed the scanner was found at.
 */
class ScannerGroup(
    private val members: List<Pair<String, SerialQrScanner>>,
    private val onFound: (name: String, baud: Int) -> Unit = { _, _ -> },
) : QrScanner, Closeable {
    @Volatile private var chosen: Pair<String, SerialQrScanner>? = null

    override val scans: Flow<String> = merge(*members.map { member -> member.second.scans.map { member to it } }.toTypedArray())
        .map { (member, code) ->
            if (chosen == null) {
                chosen = member
                members.filter { it !== member }.forEach { runCatching { it.second.close() } }
                runCatching { onFound(member.first, member.second.baud) }
            }
            code
        }

    val state: String
        get() = chosen?.second?.state
            ?: members.singleOrNull()?.second?.state
            ?: "listening on ${members.size} ports (${members.joinToString { it.first }}): scan a code once and the kiosk keeps the right one"

    override fun close() = members.forEach { runCatching { it.second.close() } }
}
