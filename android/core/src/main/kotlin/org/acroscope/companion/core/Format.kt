package org.acroscope.companion.core

import java.util.Locale

/** How the app says sizes, a batch's contents and the server's word on a batch. */
object Format {
    fun bytes(n: Long): String {
        var v = n.toDouble()
        for (unit in listOf("B", "kB", "MB", "GB")) {
            if (v < 999.5 || unit == "GB")
                return if (unit == "B" || v >= 9.95) String.format(Locale.ROOT, "%.0f %s", v, unit) else String.format(Locale.ROOT, "%.1f %s", v, unit)
            v /= 1000
        }
        error("unreachable")
    }

    private fun count(n: Int, one: String) = "$n $one${if (n == 1) "" else "s"}"

    fun contents(items: List<Item>): String {
        if (items.isEmpty()) return "nothing yet"
        val clips = items.count { it.kind == Kind.CLIP }
        val logs = items.count { it.kind == Kind.LOG }
        return (listOfNotNull(if (clips > 0) count(clips, "clip") else null, if (logs > 0) count(logs, "log") else null) + bytes(items.sumOf { it.size })).joinToString(", ")
    }

    /** The server's word on a batch; `filed` is the session the app shows it under, not said twice. */
    fun status(s: ServerStatus?, filed: String? = null): String = when (s?.status) {
        null -> "handed in"
        "pending" -> "handed in, waiting its turn"
        "running" -> "being ingested"
        "failed" -> "failed: ${s.error ?: "no reason given"}"
        "done" -> {
            val what = listOfNotNull(if (s.clips.isNotEmpty()) count(s.clips.size, "clip") else null, if (s.logs.isNotEmpty()) count(s.logs.size, "log") else null).joinToString(", ")
            val since = listOfNotNull(if (s.gone.isNotEmpty()) count(s.gone.size, "clip") + " deleted since" else null,
                if (s.short.isNotEmpty()) count(s.short.size, "clip") + " too short (in the server's trash)" else null).joinToString(", ")
            val here = if (what.isEmpty()) null else what + (s.session?.takeIf { it != filed }?.let { " in $it" } ?: "")
            listOfNotNull(here, since.ifEmpty { null }).joinToString("; ").let { if (it.isEmpty()) "done" else "done: $it" }
        }
        else -> s.status
    }
}
