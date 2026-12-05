package com.zirp.kiosk.hal

import kotlinx.coroutines.flow.Flow

/** One decoded string per scan. The raw text goes to the server, which finds the visit. */
interface QrScanner {
    val scans: Flow<String>
}

/** Fallback identity only; a card read is sent as a lookup query. Never a payment record. */
interface RfidReader {
    val cards: Flow<String>
}
