package org.acroscope.companion.core

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray

@Serializable
enum class Kind { CLIP, LOG }

/** A file of a batch, as it lies in the batch's folder on the phone and goes up under that name. */
@Serializable
data class Item(
    val name: String,
    val size: Long,
    val kind: Kind,
    val collectedAt: String,
    /** A clip without its index: the DVR lost power while recording it (see [Mp4]). */
    val unfinalised: Boolean = false,
    /** A clip's time on the card and its [Fingerprint] at the collect: what says the card still holds this very
     *  recording once it went up. A clip collected before they were kept has neither and is never freed. */
    val modified: Long? = null,
    val fingerprint: String? = null,
)

/** Where a batch is: on the phone (perhaps partly uploaded), handed to the server with the phone's copy kept until
 *  the server reports it done, or done with the copy deleted. */
@Serializable
enum class Stage { PENDING, COMMITTED, DONE }

/** What the server last said about a batch it was handed (`GET /drop/batches`): once done, as it stands now, so
 *  `session` is where most of its clips are (moved or merged since) and `place` that session's place when it has
 *  one, and `gone` (deleted since) and `short` (too short to keep, in the server's trash) are clips by the names the
 *  phone sent. */
@Serializable
data class ServerStatus(
    val status: String,
    val session: String? = null,
    val error: String? = null,
    val clips: List<String> = emptyList(),
    val logs: List<String> = emptyList(),
    val gone: List<String> = emptyList(),
    val short: List<String> = emptyList(),
    val place: String? = null,
) {
    /** The session as the app says it: its day and its place when it has one, as the player says it; else its key,
     *  unless that is a date and an id, which says nothing more than the day. */
    val where: String? get() = session?.let { key -> place?.let { "${key.take(10)} · $it" } ?: if (Names.idKeyed(key)) key.take(10) else key }
}

@Serializable
data class Batch(
    val id: String,
    /** What the pilot called where they flew: the session's place. (A server from before places made it the
     *  session's name after its date, and called it the event.) */
    val event: String,
    /** The day it is filed under (YYYY-MM-DD): the day of the first collect unless changed. */
    val date: String,
    /** When it was started, local time with its offset: the sidecar's `imported_at`. */
    val createdAt: String,
    val items: List<Item> = emptyList(),
    val stage: Stage = Stage.PENDING,
    val server: ServerStatus? = null,
    /** Being handed in: nothing more is collected into it. Set before the commit is asked for and never lifted, since
     *  after a commit whose answer was lost the server may have it as it was then. */
    val closed: Boolean = false,
    /** What the outing was: the session's tags. */
    val tags: List<String> = emptyList(),
    /** Free text for the session's note. */
    val note: String = "",
    /** The day's tags and note as this batch last took them ([say]): what changes in them after that is carried over,
     *  and what the pilot put right in the batch itself stays. */
    val dayTags: List<String> = emptyList(),
    val dayNote: String = "",
) {
    val bytes: Long get() = items.sumOf { it.size }
    /** Where it is filed, as the app says it: its day and its place ([Names.planned]). */
    val session: String get() = Names.planned(date, event)

    /** The batch with the day's tags and note as they are now: only what changed in them since it last took them. */
    fun say(tags: List<String>, note: String): Batch =
        copy(tags = Names.retagged(this.tags, dayTags, tags), note = Names.renoted(this.note, dayNote, note), dayTags = tags, dayNote = note)

    /** `import.json` as ingest reads it: the date always said, since the upload may be days later; the place, the
     *  tags and the note; and `session`, the place once more, for a server from before places and for a name that
     *  could be no place's. */
    fun sidecar(host: String?): String = Json.encodeToString(buildJsonObject {
        put("date", date)
        Names.label(event)?.let { put("place", it) }
        if (event.isNotBlank()) put("session", event)
        fun clean(tags: List<String>) = tags.mapNotNull(Names::label).distinctBy(Names::labelKey)
        clean(tags).takeIf { it.isNotEmpty() }?.let { said -> putJsonArray("tags") { said.forEach { add(it) } } }
        if (note.isNotBlank()) put("note", note.trim())
        // the day's own, where this batch's were put right: what the server compares the next batch's with
        if (clean(tags) != clean(dayTags)) putJsonArray("day_tags") { clean(dayTags).forEach { add(it) } }
        if (note.trim() != dayNote) put("day_note", dayNote)
        put("imported_at", createdAt)
        if (!host.isNullOrBlank()) put("host", host)
    })
}

/** A file on a card that was collected already: the card is not wiped between collects, so it is skipped next time. */
@Serializable
data class Seen(val name: String, val size: Long, val modified: Long)

/** A clip collected, with its [Fingerprint]: kept like [Seen], whatever becomes of its batch, so another recording by
 *  its name, size and time is told from it. */
@Serializable
data class Print(val clip: Seen, val fingerprint: String)

@Serializable
data class Settings(
    val url: String? = null,
    val token: String? = null,
    /** The name this device was paired under, as the server knows it. */
    val device: String? = null,
    /** The place new collects go to. */
    val event: String = "",
    val recentEvents: List<String> = emptyList(),
    /** Place names taken off the ones offered, by their `Names.placeKey`: hidden when the server names them too, until
     *  they are picked or typed again. */
    val hiddenEvents: List<String> = emptyList(),
    val autoUpload: Boolean = false,
    /** The quad's flash erased by itself right after Start saved and verified its log. */
    val autoErase: Boolean = false,
    /** The clips the server has deleted from the card by itself, at the end of a collect that read the card. */
    val autoFree: Boolean = false,
    /** What the outing is, for the day's collects: its tags and a note, and the day they were said (`saidOn`). They
     *  are that day's: the next day's flying starts with none. */
    val tags: List<String> = emptyList(),
    val note: String = "",
    val saidOn: String = "",
    val recentTags: List<String> = emptyList(),
) {
    val pairing: Pairing? get() = if (url != null && token != null) Pairing(url, token) else null

    fun tagsOn(day: String): List<String> = if (saidOn == day) tags else emptyList()

    fun noteOn(day: String): String = if (saidOn == day) note else ""

    /** The outing's tags or its note said on `day`; what was said on another day goes with it. */
    fun say(day: String, tags: List<String> = tagsOn(day), note: String = noteOn(day)): Settings = copy(tags = tags, note = note, saidOn = day)
}

@Serializable
data class State(
    val settings: Settings = Settings(),
    val batches: List<Batch> = emptyList(),
    val seen: List<Seen> = emptyList(),
    val prints: List<Print> = emptyList(),
    /** The phone gave a job of the app's no foreground with the screen away, or stopped one for the day's time in it:
     *  with the screen away none asks for it again until the screen was there. The phone keeps its no for an app it
     *  starts anew, so the app keeps it here. */
    val foregroundRefused: Boolean = false,
) {
    fun batch(id: String): Batch? = batches.firstOrNull { it.id == id }

    /** The day's tags or its note said, and every batch of `day` and the chosen place that still waits to go up with
     *  them: said after Start, they are for what Start collected too. A batch being handed in stays as it is. Of
     *  yesterday, a word kept late is for its batches alone, and what else was said then is what they have. */
    fun say(day: String, tags: List<String>? = null, note: String? = null): State {
        val late = settings.saidOn > day
        return copy(
            settings = if (late) settings else settings.say(day, tags ?: settings.tagsOn(day), note?.trim() ?: settings.noteOn(day)),
            batches = batches.map {
                if (it.stage != Stage.PENDING || it.closed || it.event != settings.event || it.createdAt.take(10) != day) it
                else it.say(tags ?: if (late) it.dayTags else settings.tagsOn(day), note?.trim() ?: if (late) it.dayNote else settings.noteOn(day))
            })
    }

    val pending: List<Batch> get() = batches.filter { it.stage == Stage.PENDING }.sortedBy { it.id }}
