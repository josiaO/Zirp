package com.zirp.kiosk.hal

/**
 * Prints lines the server rendered. A PAID receipt only ever comes from a
 * server response; credit slips and balance slips say they are not proof of payment.
 */
interface ReceiptPrinter : AutoCloseable {
    suspend fun print(doc: ReceiptDoc): PrintResult
    suspend fun status(): PrinterStatus
    override fun close() {}
}

enum class ReceiptKind {
    PAID, BALANCE_DUE, NO_CHARGE, CREDIT_SLIP, OTHER;

    companion object {
        fun fromServer(kind: String): ReceiptKind = entries.firstOrNull { it.name == kind.uppercase() } ?: OTHER
    }
}

data class ReceiptDoc(val kind: ReceiptKind, val lines: List<String>)

sealed interface PrintResult {
    data object Printed : PrintResult
    data class Failed(val reason: String) : PrintResult
}

enum class PrinterStatus { READY, PAPER_LOW, PAPER_OUT, COVER_OPEN, OFFLINE, UNKNOWN }
