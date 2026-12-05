package com.zirp.kiosk.hal.sim

import com.zirp.kiosk.hal.PrintResult
import com.zirp.kiosk.hal.PrinterStatus
import com.zirp.kiosk.hal.QrScanner
import com.zirp.kiosk.hal.ReceiptDoc
import com.zirp.kiosk.hal.ReceiptPrinter
import com.zirp.kiosk.hal.RfidReader
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import java.io.File
import java.util.Collections

/** Keeps every document; optionally appends it to [outFile] so a person can read what was "printed". */
class SimulatedPrinter(private val outFile: File? = null) : ReceiptPrinter {
    val printed: MutableList<ReceiptDoc> = Collections.synchronizedList(mutableListOf())
    @Volatile var paperOut = false

    override suspend fun print(doc: ReceiptDoc): PrintResult {
        if (paperOut) return PrintResult.Failed("paper out")
        printed += doc
        outFile?.let { file ->
            runCatching {
                file.parentFile?.mkdirs()
                file.appendText(doc.lines.joinToString(separator = "\n", postfix = "\n------------------------\n"))
            }
        }
        return PrintResult.Printed
    }

    override suspend fun status(): PrinterStatus = if (paperOut) PrinterStatus.PAPER_OUT else PrinterStatus.READY
}

class SimulatedScanner : QrScanner {
    private val _scans = MutableSharedFlow<String>(extraBufferCapacity = 16)
    override val scans: Flow<String> = _scans.asSharedFlow()
    suspend fun scan(text: String) = _scans.emit(text)
}

class SimulatedRfidReader : RfidReader {
    private val _cards = MutableSharedFlow<String>(extraBufferCapacity = 16)
    override val cards: Flow<String> = _cards.asSharedFlow()
    suspend fun present(cardId: String) = _cards.emit(cardId)
}
