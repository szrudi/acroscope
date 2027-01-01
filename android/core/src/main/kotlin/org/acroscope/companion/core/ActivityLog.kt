package org.acroscope.companion.core

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import java.io.File
import java.io.FileOutputStream
import java.net.URI
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter

/**
 * What the app did, a line at a time with the phone's time: for the pilot to read, and to hand on as text when
 * something went wrong in the field. Whatever part of the app acts says it here, the jobs that run with the app
 * closed too. It is kept in one file and bounded: past `limit` characters the oldest lines go.
 *
 * A line may name files and their sizes, a batch by its id, the server by its host name, and what the server
 * answered. It never holds the device's token or a pairing code, nor more of an address than a host name ([Scrub],
 * which every line goes through), and nothing of what is in a file: nobody hands it any. A log that cannot be
 * written is kept while the app runs and says nothing of it: no collect fails over its diary.
 */
class ActivityLog(
    private val file: File?,
    private val clock: () -> ZonedDateTime = ZonedDateTime::now,
    private val settings: () -> Settings = { Settings() },
    private val limit: Int = LIMIT,
) {
    companion object {
        /** The log's bound in characters: what Share hands on in one piece, some thousand lines. */
        const val LIMIT = 100_000
        /** A line's bound, without its time. */
        const val LINE = 400
        private val STAMP = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss")
        private val BREAKS = Regex("\\s*[\\r\\n]+\\s*")
        private val CONTROL = Regex("\\p{Cntrl}")
    }

    /** The file is written whole at the next line, not added to: it was read longer than the bound, it ends in a
     *  line cut off, or the last write failed. */
    private var whole = false
    private val flow = MutableStateFlow(load())

    /** The lines, the oldest first. */
    val lines: StateFlow<List<String>> get() = flow

    /** The newest lines that fit. Past the bound a quarter of the room is cleared, so the file is not written whole
     *  at every line from then on. */
    private fun fit(lines: List<String>): List<String> {
        if (lines.sumOf { it.length + 1 } <= limit) return lines
        var room = limit * 3 / 4
        return lines.asReversed().takeWhile { room -= it.length + 1; room >= 0 }.asReversed()
    }

    private fun load(): List<String> = try {
        if (file == null || !file.isFile) emptyList() else {
            val text = file.readText()
            val read = text.lines().filter { it.isNotEmpty() }
            fit(read).also { whole = it.size != read.size || (text.isNotEmpty() && !text.endsWith("\n")) }
        }
    } catch (e: Exception) {
        emptyList()
    }

    /** One line: what happened, in words. Line breaks in it become "; ". */
    @Synchronized
    fun say(what: String) {
        val text = Scrub.line(what, settings()).trim().replace(BREAKS, "; ").replace(CONTROL, " ")
        if (text.isEmpty()) return
        val line = clock().format(STAMP) + " " + if (text.length > LINE) text.take(LINE - 1) + "…" else text
        val all = flow.value + line
        val kept = fit(all)
        whole = try {
            write(kept, line, whole || kept.size != all.size)
            false
        } catch (e: Exception) {
            true
        }
        flow.value = kept
    }

    private fun write(kept: List<String>, line: String, all: Boolean) {
        val file = file ?: return
        file.parentFile?.mkdirs()
        if (!all) return FileOutputStream(file, true).use { it.write((line + "\n").toByteArray()) }
        val tmp = File(file.path + ".new")
        try {
            tmp.writeText(kept.joinToString("") { it + "\n" })
            Files.move(tmp.toPath(), file.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
        } finally {
            tmp.delete()
        }
    }

    /** The log as text to hand on: `about` (which app this is, on what) first, then the lines. */
    fun text(about: String): String = (listOf(about) + flow.value.ifEmpty { listOf("(nothing yet)") }).joinToString("") { it + "\n" }
}

/**
 * What a line of the log may not say, taken out of it: the device's token and a pairing code (which holds it), and
 * of an address everything but a host's name, so no scheme, port or path, and no IP address beside a name or in
 * place of one. A server paired by its address (one at home, without a name) is called by that address. An error's
 * words come from the phone and from the libraries, which put addresses in them freely; the log is made to be
 * handed on.
 */
object Scrub {
    private const val V4 = "(?:\\d{1,3}\\.){3}\\d{1,3}(?!\\.?\\w)"
    /** Hex groups and colons, with a `::` in them or at least six groups: a time of day is neither. */
    private const val V6 = "(?=[0-9A-Fa-f:]*::|(?:[0-9A-Fa-f]{1,4}:){5})[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?:%[\\w.]+)?(?![\\w:])"
    private val CODE = Regex("acroscope://pair\\?\\S*")
    private val TOKEN = Regex("(token=|Bearer\\s+)[A-Za-z0-9_~.+/%=-]+")
    private val URL = Regex("\\bhttps?://(?:[^\\s/@]*@)?(\\[[0-9A-Fa-f:.%]+]|[^\\s/:?#\"')\\]]+)(?::\\d+)?(?:[/?#][^\\s\"')]*)?")
    private val PORT = Regex("\\s*\\(port \\d+\\)")
    /** An address after a name, as a socket's address is printed: `name/203.0.113.7:443`. */
    private val BEHIND = Regex("(?<=[A-Za-z0-9.-])/(?:<unresolved>|$V4|\\[?$V6]?)(?::\\d+)?")
    private val ADDRESS = Regex("/?(?:(?<![\\w.])($V4)|\\[?(?<![\\w:.])($V6)]?)(?::\\d+\\b)?")
    private val NAMED = Regex("\\b((?:[A-Za-z0-9-]+\\.)+[A-Za-z][A-Za-z0-9-]*|localhost):\\d{1,5}\\b")

    fun line(text: String, settings: Settings): String {
        val host = settings.url?.let { runCatching { URI(it).host }.getOrNull() }?.trim('[', ']')
        var out = CODE.replace(text, "acroscope://pair?…")
        settings.token?.takeIf { it.length >= 8 }?.let { out = out.replace(it, "…") }
        out = TOKEN.replace(out) { it.groupValues[1] + "…" }
        out = URL.replace(out) { it.groupValues[1] }
        out = PORT.replace(out, "")
        out = BEHIND.replace(out, "")
        out = ADDRESS.replace(out) { m ->
            val address = m.groupValues[1].ifEmpty { m.groupValues[2] }
            if (address.equals(host, ignoreCase = true)) address else "…"
        }
        return NAMED.replace(out) { it.groupValues[1] }
    }
}

/** Why the phone stopped a job, in words and with the phone's own number for it (WorkManager's `stopReason`, which
 *  is Android's for a job, and three of WorkManager's own below zero). */
object Stops {
    fun say(reason: Int): String = when (reason) {
        1 -> "the app asked for it again or took it back"
        2 -> "another job of the app went first"
        3 -> "it ran out of the time a job gets"
        4 -> "the phone's state: Doze, battery saver or memory"
        5 -> "the battery is low"
        6 -> "the phone came off the charger"
        7 -> "the network it waited for is gone"
        8 -> "the phone is in use again"
        9 -> "the phone's storage is low"
        10 -> "the app's share of background time is used up"
        11 -> "the app may not run in the background"
        12 -> "the phone put the app on standby"
        13 -> "the pilot stopped it"
        14 -> "the phone was busy with its own work"
        15 -> "the phone changed its guess of when the app is opened next"
        16 -> "it ran out of time and was given up"
        -128 -> "the day's time for jobs in the foreground is used up, by the phone's count"
        -256 -> "not stopped"
        -512 -> "no reason given"
        else -> return "reason $reason"
    } + " ($reason)"
}
