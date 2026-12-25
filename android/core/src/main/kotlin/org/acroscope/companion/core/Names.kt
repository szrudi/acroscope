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
     *  comma, without half a character, and without a . or .. between slashes; the blanks around it off. Null when it
     *  could not be one. */
    fun label(text: String): String? {
        val t = text.trim()
        val ok = t.isNotEmpty() && t.codePointCount(0, t.length) <= LABEL_MAX && ',' !in text &&
            t.codePoints().noneMatch { Character.getType(it).toByte() in NO_LABEL } && t.split("/").none { it == "." || it == ".." }
        return if (ok) t else null
    }

    private val NO_LABEL = setOf(Character.CONTROL, Character.SURROGATE, Character.LINE_SEPARATOR, Character.PARAGRAPH_SEPARATOR)

    /** What makes two places or two tags one: the name in any case. */
    fun labelKey(text: String): String = text.trim().lowercase()

    /** Where a batch of that day and place is filed, as it is said before the server chose a session for it: the day
     *  and the place. A name that could be no place's makes the key it always made. */
    fun planned(date: String, place: String): String = label(place)?.let { "$date · $it" } ?: session(date, place)

    /** A session's key made of its date and an id, which says nothing: such a session is said by its day and its
     *  place. */
    fun idKeyed(session: String): Boolean = ID_KEY.matches(session)

    /** What makes two of the place picker's names one: the name as ingest cleans it, in any case, which is how a
     *  session from before places was called after one. That would leave little or nothing of a name with other
     *  letters than ASCII's, so such a name goes by itself, in any case. Empty when there is no name in it. */
    fun placeKey(name: String): String = if (name.any { it.code > 127 }) labelKey(name) else eventKey(name)

    /** `mine` with a word that changed brought up to date: the tags of `was` that `now` no longer has go, the ones it
     *  has anew join, and the rest stays as it is, whatever was put right in `mine` since. A tag is one in any case. */
    fun retagged(mine: List<String>, was: List<String>, now: List<String>): List<String> {
        fun List<String>.has(tag: String) = any { labelKey(it) == labelKey(tag) }
        return (mine.filter { !was.has(it) || now.has(it) } + now.filter { !was.has(it) }).distinctBy(::labelKey)
    }

    /** The same for a note, as the server does to its session's (`store/db.py`: `renote`): where the old word still
     *  stands on lines of its own the new one takes its place; where it was rewritten, only the lines that are new
     *  join. */
    fun renoted(mine: String, was: String, now: String): String {
        val before = was.trim()
        val after = now.trim()
        if (after == before) return mine
        if (before.isNotEmpty() && "\n$before\n" in "\n$mine\n")
            return "\n$mine\n".replaceFirst("\n$before\n", if (after.isEmpty()) "\n" else "\n$after\n").removePrefix("\n").removeSuffix("\n")
        val have = if (before.isEmpty()) emptySet() else (before.lines() + mine.lines()).toSet()
        val more = if (before.isEmpty()) after else after.lines().filter { it !in have }.joinToString("\n")
        return if (more.isEmpty() || "\n$more\n" in "\n$mine\n") mine else if (mine.isBlank()) more else "$mine\n$more"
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
