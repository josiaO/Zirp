package com.zirp.kiosk.flow

/**
 * Times and stay lengths as a driver reads them. Pure Kotlin: the board runs
 * Android 7.1 (no java.time), and this must be testable on the JVM.
 */
object DisplayTime {
    private val ISO = Regex("""^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})""")

    /**
     * "2026-12-04T14:27:22.45+03:00" → "04/12/2026 14:27": the wall-clock time in
     * the offset the server sent. The server sends site-local time, so this is the
     * driver's own clock without trusting the board's timezone setting. Null when
     * [iso] is not an ISO date-time.
     */
    fun clock(iso: String?): String? {
        val m = ISO.find(iso?.trim() ?: return null) ?: return null
        val (y, mo, d, h, mi) = m.destructured
        return "$d/$mo/$y $h:$mi"
    }

    /** A stay split for display: whole days, hours and minutes. Negative counts as zero. */
    data class Stay(val days: Long, val hours: Long, val minutes: Long)

    fun stay(seconds: Long): Stay {
        val total = maxOf(0L, seconds) / 60
        return Stay(total / (24 * 60), total / 60 % 24, total % 60)
    }
}
