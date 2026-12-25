package org.acroscope.companion.core

import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import kotlin.random.Random

/**
 * The names the server and its ingest go by, said once on this side: what counts as a clip and a log, what a file
 * and a batch may be called at the drop (`ingest/drop.py`: `name_ok`, `batch_ok`), what a place and a tag may be
 * called (`store/db.py`: `as_label`), how a batch on its way is said (`ingest.planned_label`,
 * `ingest.batch_date_session`), a session's key made of a date and an id (`db.id_keyed`) and the name of a log (the
 * Configurator's own pattern, which the aligner reads the download time from).
 */
object Names {
    private val CLIP = Regex("vid.*\\.(mov|mp4|avi)", RegexOption.IGNORE_CASE)
    private val BATCH = Regex("[0-9]{8}-[0-9]{6}-[a-z0-9]{1,16}")
    private val STAMP = DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss")
    private val LOG_STAMP = DateTimeFormatter.ofPattern("yyyyMMdd_HHmmss")
    private const val SUFFIX = "abcdefghijklmnopqrstuvwxyz0123456789"
    private val ID_KEY = Regex("[0-9]{4}-[0-9]{2}-[0-9]{2}-s[0-9a-f]{10}")
    /** The most characters a place's or a tag's name has. */
    const val LABEL_MAX = 40
    const val SIDECAR = "import.json"

    fun isClip(name: String): Boolean = CLIP.matches(name)

    fun isLog(name: String): Boolean = name.lowercase().endsWith(".bbl") && !name.startsWith(".")

    /** A file the drop takes: one plain path component of at most 200 characters, and a clip, a log or the sidecar. */
    fun accepted(name: String): Boolean =
        name.length in 1..200 && name != "." && name != ".." && name.none { it == '/' || it == '\\' || it.code < 32 || it.code == 127 } &&
            (name == SIDECAR || isClip(name) || isLog(name))

    /** The event as ingest cleans it: ASCII letters, digits, `_` and `-`, the rest a `-`; empty when nothing is left. */
    fun event(event: String): String = event.replace(Regex("[^A-Za-z0-9_-]+"), "-").trim('-')

    /** What makes two event names one: cleaned as ingest cleans them, in any case. */
    fun eventKey(event: String): String = event(event).lowercase()

    /** `<date>-<event>` with the event as ingest cleans it, `<date>-unsorted` when nothing is left of it: the
     *  session's key for a batch whose name could be no place's. */
    fun session(date: String, event: String): String {
        val clean = event(event)
        return if (clean.isEmpty()) "$date-unsorted" else "$date-$clean"
    }

    /** `text` as a place's or a tag's name, as the server takes one: one line of 1 to [LABEL_MAX] characters without a
     *  comma, the blanks around it off. Null when it could not be one. */
    fun label(text: String): String? {
        val t = text.trim()
        val ok = t.isNotEmpty() && t.codePointCount(0, t.length) <= LABEL_MAX && ',' !in text && t.none { it.code < 32 || it.code == 127 }
        return if (ok) t else null
    }

    /** What makes two places or two tags one: the name in any case. */
    fun labelKey(text: String): String = text.trim().lowercase()

    /** Where a batch of that day and place is filed, as it is said before the server chose a session for it: the day
     *  and the place. A name that could be no place's makes the key it always made. */
    fun planned(date: String, place: String): String = label(place)?.let { "$date · $it" } ?: session(date, place)

    /** A session's key made of its date and an id, which says nothing: such a session is said by its day and its
     *  place. */
    fun idKeyed(session: String): Boolean = ID_KEY.matches(session)

    /** A note with `more` added on a line of its own, unless a line of it says that already: as the server adds a
     *  batch's note to its session's. */
    fun noted(was: String, more: String): String {
        val m = more.trim()
        return if (m.isEmpty() || "\n$m\n" in "\n$was\n") was else if (was.isBlank()) m else "$was\n$m"
    }

    /** `YYYYmmdd-HHMMSS-<suffix>`: ids sort in the order the batches were made, and two in one second differ. */
    fun batchId(at: LocalDateTime, random: Random): String =
        at.format(STAMP) + "-" + (1..6).map { SUFFIX[random.nextInt(SUFFIX.length)] }.joinToString("")

    fun isBatchId(id: String): Boolean = BATCH.matches(id)

    /** `BTFL_BLACKBOX_LOG_<CRAFT>_<YYYYMMDD_HHMMSS>_<board>.bbl`; the craft upper-cased, left out when empty; both as
     *  the quad says them, so cleaned into one plain file name. */
    fun log(craft: String, board: String, at: LocalDateTime): String {
        val c = craft.trim().uppercase().replace(Regex("[^A-Z0-9_]"), "_")
        val b = board.trim().replace(Regex("[^A-Za-z0-9_-]"), "_")
        return (listOf("BTFL_BLACKBOX_LOG") + (if (c.isEmpty()) emptyList() else listOf(c)) + listOf(at.format(LOG_STAMP), b)).joinToString("_") + ".bbl"
    }
}
