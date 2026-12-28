package org.acroscope.companion

import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.DocumentsContract
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.acroscope.companion.core.Auto
import org.acroscope.companion.core.Batches
import org.acroscope.companion.core.Blackbox
import org.acroscope.companion.core.SerialGone
import org.acroscope.companion.core.SerialPort
import org.acroscope.companion.core.DropException
import org.acroscope.companion.core.Format
import org.acroscope.companion.core.Item
import org.acroscope.companion.core.LogMark
import org.acroscope.companion.core.Names
import org.acroscope.companion.core.Pairing
import org.acroscope.companion.core.Seen
import org.acroscope.companion.core.UploadResult
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

/** The card as the screen shows it: what the phone knows of it and what a collect would take. */
sealed interface CardView {
    data object None : CardView
    data class Locked(val label: String, val request: Intent) : CardView
    /** `done`: the clips on it the server reported done, which may be deleted from it (with changes allowed, `writable`). */
    data class Open(val label: String, val tree: Uri, val clips: Int, val bytes: Long, val collected: Int, val others: List<String>,
                    val done: List<Seen> = emptyList(), val writable: Boolean = false, val request: Intent? = null) : CardView {
        val doneBytes: Long get() = done.sumOf { it.size }
    }
    data class Unreadable(val label: String, val why: String) : CardView
}

/** The quad as the screen shows it. */
sealed interface QuadView {
    data object None : QuadView
    data class Locked(val name: String, val ask: () -> Unit) : QuadView
    data class Ready(val name: String) : QuadView
    /** Its log was saved and verified; erasing its flash is on offer while it stays plugged in. */
    data class Saved(val name: String, val log: String) : QuadView
}

/** A job the screen follows: a collect, an upload or an erase. */
sealed interface Work {
    data object Idle : Work
    data class Running(val what: String, val done: Long, val total: Long) : Work
    /** `ok` false: something went wrong, drawn as that and kept on the screen until the next try. */
    data class Finished(val message: String, val ok: Boolean) : Work
}

/** A file the pilot picked: its name, when it was last changed (if the picker says), and its bytes. */
class Picked(val name: String, val modified: Long?, val open: () -> InputStream)

/**
 * What the screen shows beyond the stored state, and what it can ask for. The slow things (reading the card,
 * talking to the server) run off the main thread here; the collect and the upload themselves are `collectNow` and
 * `uploadNow`, which a background job calls (see [Runner]) so they outlive the screen. What happens here is said to
 * the activity log ([Graph.log]): a card or a quad seen, a collect, an erase, a free, what the pilot switched.
 */
class Session(private val g: Graph) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val batches = Batches(g.store)
    private fun log(line: String) = g.log.say(line)
    /** The card, the quad, its flash and the server's answer as the log last had them: each is said when it is other
     *  than it was, not at every look. */
    private var cardSaid: String? = null
    private var quadSaid: String? = null
    @Volatile private var flashSaid: Long? = null
    @Volatile private var serverSaid: String? = null

    /** The activity log as text to hand on: which app this is and on what phone, then its lines. */
    fun logText(): String = g.log.text("acroscope companion ${BuildConfig.VERSION_NAME} on Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT}), " +
        "${Build.MANUFACTURER} ${Build.MODEL}; times are the phone's, UTC${g.clock().offset.id.let { if (it == "Z") "" else it }}")

    val card = MutableStateFlow<CardView>(CardView.None)
    val quad = MutableStateFlow<QuadView>(QuadView.None)
    val erase = MutableStateFlow<Work>(Work.Idle)
    /** Deleting from the card the clips the server has. */
    val free = MutableStateFlow<Work>(Work.Idle)
    /**
     * A quad whose log was just saved and verified: which device it is (a quad swapped meanwhile is another), the log
     * it saved (the erase is on offer only while that log is still on the phone or with the server), and what that log
     * looked like on its flash. `line`: the connection that saved it, kept open while the screen is there and let go
     * when it is left, since only one app can talk to a flight controller. The erase then goes out on a new line, and
     * only to a quad by its USB serial number (or none, as then) whose flash still holds that very log ([Blackbox.holds]).
     */
    private class Held(@Volatile var line: Pair<SerialPort, Blackbox>?, val device: String, val log: Item, val serial: String?, val mark: LogMark) {
        fun rest() {
            line?.let { runCatching { it.first.close() } }
            line = null
        }
    }
    @Volatile private var held: Held? = null
    /** The quad's view is worked out and shown in one step: one worked out before a save ended must not cover it. */
    private val seeing = Any()
    /** The card's view likewise: one read before a free deleted must not land after the view read once it did. */
    private val looking = Any()
    /** The quad's core temperature as last read, in °C: while it is plugged in and the screen is there to show it. */
    val heat = MutableStateFlow<Int?>(null)
    /** How much log is on the quad's flash as last read, in bytes: 0 is an empty flash, null is not known (not asked
     *  yet, no answer, or a board without a flash). */
    val flash = MutableStateFlow<Long?>(null)
    /** One talker on the quad's line at a time: a save, an erase, or a reading of the temperature and the flash. */
    private val wire = ReentrantLock()
    /** The line the temperature is read on while no saved log holds one open. Let go when the screen is left: only
     *  one app can talk to a flight controller. */
    @Volatile private var watch: Pair<SerialPort, Blackbox>? = null
    /** The screen is there: someone can see it, and the phone lets a job of the app's into the foreground. */
    val watched = MutableStateFlow(false)
    /** The phone lets the app run in the background ([Graph.background]), as last looked at: what the settings show. */
    val background = MutableStateFlow(false)
    /** The phone gave a job no foreground with the screen away, though it lets the app run in the background, or it
     *  stopped one because the app has had its day's time in the foreground, after which it gives none there. It is
     *  not asked again until the screen was there, which is also what gives that time back. It is kept with the
     *  state (`State.foregroundRefused`): a later try can find the app gone and be started in a new one, which the
     *  phone refuses like the last, and which would lose that try to asking. */
    var refused: Boolean
        get() = g.store.now.foregroundRefused
        set(no) { g.store.update { it.copy(foregroundRefused = no) } }
    /** The upload by itself has put a new job in its place since the app started ([Runner.auto]), as one the phone
     *  did not hold the app for. Once: a phone that holds the new one no better would send it round. */
    private val anew = AtomicBoolean()
    /** Whether the upload by itself may start itself anew: the first time it asks since the app started. */
    fun anew(): Boolean = anew.compareAndSet(false, true)
    /** The screen was left and has not come back: nothing keeps the quad's line from another app. */
    @Volatile private var away = false
    private var watching: Job? = null
    val collect = MutableStateFlow<Work>(Work.Idle)
    /** What the collect's job shows in its notification: the collect's line, or, while an erase or a free runs, theirs,
     *  which say what to keep plugged in (the screen shows them apart; the notification is all a pilot away from it sees). */
    val collecting: Flow<Work> = combine(collect, erase, free) { c, e, f -> listOf(e, f).firstOrNull { it is Work.Running } ?: c }
    val upload = MutableStateFlow<Work>(Work.Idle)
    /** The last thing worth telling the pilot that belongs to no job: a pairing, a log taken in, an edit refused. */
    val note = MutableStateFlow<String?>(null)
    /** The places and the tags offered for the next batch: this phone's and the server's. */
    val events = MutableStateFlow<List<String>>(emptyList())
    val tags = MutableStateFlow<List<String>>(emptyList())
    /** A pairing code that came in as a link and waits for the pilot's yes. */
    val pairRequest = MutableStateFlow<String?>(null)

    /**
     * A finished job's line says what just happened, and goes when what it speaks of has moved on: the card or the
     * quad it was about is another one or gone, a new collect makes the last erase and the last upload old news, and
     * a line the pilot has seen is not there again when they come back to the screen. What went wrong stays until
     * the next try: `failures` false keeps those lines.
     */
    private fun settle(vararg lines: MutableStateFlow<Work>, failures: Boolean = true) = lines.forEach {
        val done = it.value as? Work.Finished ?: return@forEach
        if (failures || done.ok) it.value = Work.Idle
    }

    /** The screen was left. */
    fun left() = settle(collect, erase, upload, free, failures = false)

    private fun plugged(view: CardView): String? = when (view) {
        CardView.None -> null
        is CardView.Locked -> view.label
        is CardView.Open -> view.label
        is CardView.Unreadable -> view.label
    }

    private fun plugged(view: QuadView): String? = when (view) {
        QuadView.None -> null
        is QuadView.Locked -> view.name
        is QuadView.Ready -> view.name
        is QuadView.Saved -> view.name
    }

    fun lookAtCard() = scope.launch { showCard(plug = true) }

    /** Read the card and show it, and say what was shown; `plug`: a look from outside, where another card (or none)
     *  takes the last lines. */
    private fun showCard(plug: Boolean): CardView = synchronized(looking) {
        val now = see()
        if (plug && plugged(now) != plugged(card.value)) settle(collect, free)
        card.value = now
        val line = when (now) {
            CardView.None -> "the card is gone"
            is CardView.Locked -> "card ${now.label}: not allowed yet"
            is CardView.Unreadable -> "card ${now.label}: could not be read (${now.why})"
            is CardView.Open -> "card ${now.label}: ${now.clips} new clip${if (now.clips == 1) "" else "s"} (${Format.bytes(now.bytes)}), ${now.collected} collected before, " +
                "${now.done.size} the server has (${Format.bytes(now.doneBytes)}), ${if (now.writable) "changes allowed" else "read only"}"
        }
        if (line != cardSaid && (cardSaid != null || now !is CardView.None)) log(line)       // no card at the start is no news
        cardSaid = line
        now
    }

    /** The volume a card's folder is on: the same card allowed again under another of its folders (its DCIM, with
     *  changes) is still that card. */
    private fun volume(tree: Uri): String =
        runCatching { DocumentsContract.getTreeDocumentId(tree).substringBefore(':') }.getOrDefault(tree.toString())

    private fun see(): CardView = when (val s = g.cards.state()) {
        CardState.None -> CardView.None
        is CardState.NeedsAccess -> CardView.Locked(s.label, s.request)
        is CardState.Ready -> try {
            val plan = g.collector.plan(g.cards.open(s.tree))
            CardView.Open(s.label, s.tree, plan.clips.size, plan.bytes, plan.collected, plan.others,
                plan.done.map { Seen(it.name, it.size, it.modified) }, s.writable, s.request)
        } catch (e: Exception) {
            CardView.Unreadable(s.label, e.message ?: e.javaClass.simpleName)
        }
    }

    fun lookAtQuad() = scope.launch {
        val (before, now) = synchronized(seeing) { quad.value to showQuad() }
        if (plugged(now) != plugged(before)) settle(collect, erase)
        if (now is QuadView.Ready) feel(looping = true)     // just plugged in or allowed: ask it now, not at the next reading
    }

    /** Work out what the quad's line says and show it, in one step (see [seeing]). */
    private fun showQuad(): QuadView = synchronized(seeing) {
        seeQuad().also { now ->
            quad.value = now
            val line = when (now) {
                QuadView.None -> "the quad is gone"
                is QuadView.Locked -> "quad ${now.name}: not allowed yet"
                is QuadView.Ready -> "quad ${now.name}: ready"
                is QuadView.Saved -> "quad ${now.name}: its log is saved, the erase is on offer"
            }
            if (line != quadSaid && (quadSaid != null || now !is QuadView.None)) log(line)
            quadSaid = line
        }
    }

    private fun seeQuad(): QuadView = when (val s = g.quads.state()) {
        QuadState.None -> QuadView.None.also { letGo() }
        is QuadState.NeedsPermission -> QuadView.Locked(s.name, s.ask)
        is QuadState.Ready -> {
            val h = held
            when {
                h == null -> QuadView.Ready(s.name)
                erase.value is Work.Running -> QuadView.Saved(s.name, h.log.name)   // never the line from under an erase
                // another quad (by its serial number too: the phone may give a replug the same place), or its log is gone
                h.device != s.id || h.serial != s.serial || !kept(h) -> QuadView.Ready(s.name).also { letGo() }
                else -> QuadView.Saved(s.name, h.log.name)
            }
        }
    }

    /** The saved log is still on the phone, or with the server: what the erase stands on. */
    private fun kept(h: Held): Boolean = g.store.now.batches.any { h.log in it.items }

    private fun letGo() {
        held?.rest()
        held = null
        unwatch()
        forget()
    }

    /** What was read off the quad is about a quad that is gone, or one that did not answer. */
    private fun forget() {
        heat.value = null
        flash.value = null
        flashSaid = null
    }

    private fun unwatch() {
        watch?.let { runCatching { it.first.close() } }
        watch = null
    }

    /** The screen is there (`on`) or left: the quad's temperature and what is on its flash are read every few seconds
     *  while someone can see them. */
    fun watch(on: Boolean): Job {
        if (watched.value != on) log(if (on) "the screen is there" else "the screen was left")
        if (on) refused = false
        watched.value = on
        away = !on
        watching?.cancel()
        return scope.launch {
            if (on) while (isActive) {
                feel(looping = true)
                delay(WATCH_MS)
            } else wire.withLock {
                unwatch()
                held?.rest()                                // the erase stays on offer, on a line opened when asked
            }
        }.also { watching = it }
    }

    /** Whether the phone lets the app run in the background, read again: when the screen comes, and when the phone's
     *  question about it closes. */
    fun lookAtBackground() {
        val now = g.background()
        if (now != background.value) log(if (now) "the phone lets the app run in the background (battery use: unrestricted)" else "the phone no longer lets the app run in the background")
        background.value = now
    }

    /** One reading of the quad's temperature and of how much log its flash holds, unless a save or an erase has its
     *  line: those say it themselves. */
    fun feel(looping: Boolean = false) {
        if (erase.value is Work.Running) return                 // the erase has the quad, its line lost or not
        if (!wire.tryLock()) return
        try {
            if (looping && !watched.value) return             // the screen was left while this reading waited its turn
            if (g.quads.state() !is QuadState.Ready) {
                unwatch()
                forget()
                return
            }
            val box = held?.line?.second ?: (watch ?: g.quads.open().let { it to Blackbox(it, g.clock) }.also { watch = it }).second
            heat.value = box.temp()
            flash.value = box.flash().takeIf { it.present }?.used
            flash.value?.takeIf { it != flashSaid }?.let { used ->
                flashSaid = used
                log(if (used == 0L) "the quad's flash is empty" else "the quad's flash holds ${Format.bytes(used)} of log")
            }
        } catch (e: Exception) {            // unplugged under the question, or held by another app: nothing to show
            unwatch()
            forget()
        } finally {
            wire.unlock()
        }
    }

    /** How long a quad that dropped off USB under the erase has to come back, and how long it then has to say its
     *  flash is erased (the erase's own five minutes, counted from the drop). */
    @Volatile var returnMs = 30_000L
    @Volatile var eraseMs = 300_000L

    /**
     * A quad can restart under the erase (some boards drop off USB when the chip is done, or while it erases), or lose
     * its USB power: the erase's own line is then gone. Wait for that quad to come back (its name, and its USB serial
     * number when the saving line had one), then ask its flash on a new line until the erase's time is up. Erased
     * takes the summary saying ready and empty and all of where the log lay reading as erased ([Blackbox.blank]).
     * Anything short of that is said as it is, and what is not known is to be erased in the Betaflight app: the
     * quad's line, which reads the summary only, cannot tell.
     */
    private suspend fun whenBack(h: Held, name: String?): Work.Finished {
        val elsewhere = "erase its flash in the Betaflight app before flying"
        if (name == null) return Work.Finished("the quad dropped off USB during the erase: $elsewhere", false)
        erase.value = Work.Running("the quad dropped off USB during the erase (it may have restarted): keep it plugged in, waiting for it to come back", 0, 0)
        val until = System.currentTimeMillis() + returnMs
        val deadline = System.currentTimeMillis() + eraseMs
        var last: String? = null                            // what the quad back last said, when it said nothing better
        while (System.currentTimeMillis() < if (last != null) maxOf(deadline, until) else until) {
            delay(1000)
            when (val s = g.quads.state()) {
                is QuadState.NeedsPermission -> if (s.name == name && last == null)
                    erase.value = Work.Running("a quad by its name is back: allow the app to talk to it, then it looks at the flash", 0, 0)
                is QuadState.Ready -> {
                    if (s.name != name || (h.serial != null && s.serial != h.serial)) continue   // another quad, or one that will not say
                    val (f, blank) = wire.withLock {
                        runCatching {
                            g.quads.open().use { port ->
                                val box = Blackbox(port, g.clock)
                                val f = box.flash()
                                f to if (f.present && f.ready && f.used == 0L) box.blank(h.log.size) { n ->
                                    erase.value = Work.Running("the quad is back: checking that its flash is erased where the log was", n, h.log.size)
                                } else null
                            }
                        }.getOrNull()
                    } ?: continue
                    last = when {
                        !f.present -> "it said it has no flash"
                        !f.ready -> "its flash was still busy"
                        f.used != 0L -> return Work.Finished("the quad came back with its log still on it (${Format.bytes(f.used)}): the flash was not erased", false)
                        blank == true -> return Work.Finished("the quad's flash is erased (its USB line dropped on the way)", true)
                        blank == false -> return Work.Finished("the quad came back saying its flash is empty, but part of its old log is still on the chip: $elsewhere", false)
                        else -> "its flash could not be read back"
                    }
                    erase.value = Work.Running("the quad is back, but $last: keep it plugged in", 0, 0)
                }
                QuadState.None -> {}
            }
        }
        return Work.Finished(
            if (last != null) "the quad came back, but $last until the erase's time was up: $elsewhere"
            else "the quad dropped off USB during the erase and did not come back within ${returnMs / 1000} s: $elsewhere", false)
    }

    fun allow(tree: Uri) {
        g.cards.grant(tree)
        lookAtCard()
    }

    /** Delete from the card the clips the server reported done that `asked`, the card as the question showed it, named;
     *  the pilot pressed for it and said yes. */
    fun freeCard(asked: CardView.Open) = scope.launch { free.value = freeing(asked, collecting = false) ?: return@launch }

    /**
     * The free, on the pilot's yes (`c` as the question showed it) or by itself at the end of the collect that read the
     * card (`collecting`: the collect under way is that one). What came of it, with the card shown again first, or
     * null when nothing went out; the free's line says it is under way until the caller puts what came of it where
     * it belongs.
     */
    private fun freeing(c: CardView.Open, collecting: Boolean): Work.Finished? {
        synchronized(seeing) {
            if (free.value is Work.Running || (!collecting && collect.value is Work.Running) || !c.writable || c.done.isEmpty()) return null
            free.value = Work.Running("deleting ${c.done.size} clip${if (c.done.size == 1) "" else "s"} the server has from the card: keep it in", 0, 0)
        }
        log("freeing the card${if (collecting) " by itself" else ", on the pilot's yes"}: ${c.done.size} clip${if (c.done.size == 1) "" else "s"} the server has (${Format.bytes(c.doneBytes)})")
        val done = try {
            val out = g.collector.free(g.cards.open(c.tree), c.done)
            val said = "deleted ${out.count} clip${if (out.count == 1) "" else "s"} (${Format.bytes(out.bytes)}) from the card"
            if (out.failed.isEmpty()) Work.Finished(said, true)
            else Work.Finished("$said; not deleted: ${out.failed.joinToString("; ")}", false)
        } catch (e: Exception) {
            Work.Finished("nothing was deleted: ${e.message ?: e.javaClass.simpleName}", false)
        }
        log("freeing the card ended: ${done.message}")
        showCard(plug = false)
        return done
    }

    /** One of the day's tags on or off, for what is collected and for what waits to go up ([State.say]). Each once. */
    fun setTag(tag: String, on: Boolean) {
        val day = g.clock().toLocalDate().toString()
        g.store.update { s ->
            val others = s.settings.tagsOn(day)
            s.say(day, tags = if (!on) others.filter { Names.labelKey(it) != Names.labelKey(tag) } else if (others.any { Names.labelKey(it) == Names.labelKey(tag) }) others else others + tag)
        }
    }

    /** The note of `day`, the one its field was showing, likewise. */
    fun setNote(day: String, note: String) {
        g.store.update { it.say(day, note = note) }
    }

    /** The place new collects go to; a name taken off the list comes back when it is picked or typed again. */
    fun setEvent(name: String) {
        g.store.update { it.copy(settings = it.settings.copy(event = name, hiddenEvents = it.settings.hiddenEvents - Names.placeKey(name))) }
    }

    /** A name off the ones offered for the event, on this phone: off its own list, and hidden when the server names
     *  it, until it is picked or typed again. */
    fun hideEvent(name: String) {
        val key = Names.placeKey(name)
        g.store.update { s ->
            s.copy(settings = s.settings.copy(recentEvents = s.settings.recentEvents.filter { Names.placeKey(it) != key },
                hiddenEvents = (s.settings.hiddenEvents + key).distinct()))
        }
        note.value = "$name: off the list; type it to bring it back"
    }

    /** One press collects whatever is there: the quad's log, the card's clips, or both. */
    fun startCollect() {
        val open = (card.value as? CardView.Open)?.takeIf { it.clips > 0 }
        val log = quad.value is QuadView.Ready && flash.value != 0L && erase.value !is Work.Running   // an erase has the quad
        synchronized(seeing) {
            if ((open == null && !log) || collect.value is Work.Running || free.value is Work.Running) return
            settle(erase, upload, free)
            collect.value = Work.Running(if (log) "asking the quad" else "reading the card", 0, open?.bytes ?: 0)
        }
        g.runner.collect(open?.tree)
    }

    /** The collect itself, on the caller's thread: the log first, then the clips, as the laptop's import does. */
    fun collectNow(tree: Uri?, stop: () -> Boolean): Work.Finished {
        val said = mutableListOf<String>()
        var ok = true
        val quad = g.quads.state() is QuadState.Ready && held == null && erase.value !is Work.Running
        log("collect started: " + (listOfNotNull("the quad's log".takeIf { quad }, "the card's clips".takeIf { tree != null }).joinToString(" and ").ifEmpty { "nothing is there" }))
        if (quad) {
            try {
                said += wire.withLock {
                    unwatch()                       // the save opens the line itself, and keeps it for the erase while the screen is there
                    saveLog(stop)
                }
            } catch (e: Exception) {
                ok = false
                said += "the log was not saved (${e.message ?: e.javaClass.simpleName}); the quad's flash is as it was"
            }
            // erased by itself: right after its own save, before the clips, so the quad can come off USB (where it
            // only warms) while they copy; what came of it is said here, which the job's notification shows too
            if (held != null && g.store.now.settings.autoErase && !stop()) {
                collect.value = Work.Running("log saved, erasing the quad's flash", 0, 0)
                runBlocking { erasing() }?.let { done ->      // null: the pilot's own erase is under way, and says itself
                    erase.value = Work.Idle
                    showQuad()
                    said += done.message
                    if (!done.ok) ok = false
                }
            }
        }
        if (tree != null) {
            val out = try {
                g.collector.collect(g.cards.open(tree), g.store.free, { p -> collect.value = Work.Running("${p.name} (${p.index} of ${p.count})", p.done, p.total) }, stop)
            } catch (e: Exception) {
                org.acroscope.companion.core.Outcome(emptyList(), e.message ?: e.javaClass.simpleName)
            }
            val flagged = out.items.count { it.unfinalised }
            val got = "${out.items.size} clip${if (out.items.size == 1) "" else "s"} collected" +
                if (flagged > 0) ", $flagged without an index (the recording was cut off: the server cannot read it as it is)" else ""
            if (out.error != null) ok = false
            said += if (out.error == null) got else "${out.error}; $got"
            // freed by itself: after a collect that copied new clips, all that was new on the card, of the clips the
            // server has on that same card as it is now (a look before may be older than what the server finished since)
            if (out.error == null && out.items.isNotEmpty() && g.store.now.settings.autoFree && !stop()) {
                val now = (showCard(plug = false) as? CardView.Open)?.takeIf { volume(it.tree) == volume(tree) }
                when {
                    now == null -> {
                        said += "the card was not freed: the card it collected could not be read again"
                        ok = false
                    }
                    now.done.isEmpty() -> {}                // nothing on it the server has: nothing to free, nothing to say
                    !now.writable -> {
                        said += "the card was not freed: changes to it were not allowed (Allow changes to the card, then Free the card…)"
                        ok = false
                    }
                    else -> {
                        collect.value = Work.Running("clips collected, freeing the card", 0, 0)
                        freeing(now, collecting = true)?.let { done ->
                            free.value = Work.Idle
                            said += done.message
                            if (!done.ok) ok = false
                        }
                    }
                }
            }
        }
        val done = Work.Finished(said.joinToString("\n").ifEmpty { "nothing to collect" }, ok)
        log("collect ended${if (ok) "" else ", not all of it well"}: ${done.message}")
        collect.value = done
        showCard(plug = false)
        showQuad()
        kick()
        return done
    }

    /** Uploading by itself, switched on or off; on, it starts as soon as the phone is on a network that costs nothing. */
    fun setAuto(on: Boolean) {
        g.store.update { it.copy(settings = it.settings.copy(autoUpload = on)) }
        log("upload by itself switched ${if (on) "on" else "off"}")
        kick()
    }

    /** Erasing the quad's flash by itself, switched on or off: from the next save on. */
    fun setAutoErase(on: Boolean) {
        g.store.update { it.copy(settings = it.settings.copy(autoErase = on)) }
        log("erase the quad by itself switched ${if (on) "on" else "off"}")
    }

    /** Freeing the card by itself at the end of Start, switched on or off. */
    fun setAutoFree(on: Boolean) {
        g.store.update { it.copy(settings = it.settings.copy(autoFree = on)) }
        log("free the card by itself switched ${if (on) "on" else "off"}")
    }

    /** Ask for an unattended upload when one is wanted, and for a later look at what the server is still busy with. */
    fun kick() {
        if (Auto.wanted(g.store.now)) g.runner.auto()
        if (Auto.following(g.store.now)) g.runner.follow()
    }

    /** The quad's log into the pending batch. Erasing the flash is offered afterwards: the line stays open for it
     *  while the screen is there (see [Held]). */
    private fun saveLog(stop: () -> Boolean): String {
        val plugged = g.quads.state() as? QuadState.Ready
        val name = plugged?.name ?: "the quad"
        val port = g.quads.open()
        try {
            val box = Blackbox(port, g.clock)
            val saved = box.download(g.store.scratch, { p ->
                collect.value = Work.Running("the log off $name", p.done, p.total)
                heat.value = p.temp
            }, stop)
            if (saved == null) {
                port.close()
                flash.value = 0L
                return "$name's flash is empty"
            }
            val item = try { g.collector.addLog(saved.file.name, null) { saved.file.inputStream() } } finally { saved.file.delete() }
            log("log saved off $name and verified: as long as its flash said (${Format.bytes(item.size)}), and it starts like a log")
            synchronized(seeing) {
                // still plugged in: one pulled as its log was being kept has a dead line, so an erase opens a new one,
                // which finds it gone (or back, and checks its flash); its view is the unplug's
                val there = (g.quads.state() as? QuadState.Ready)?.let { it.id == plugged?.id && it.serial == plugged?.serial } == true
                held = Held(port to box, plugged?.id ?: name, item, plugged?.serial, saved.mark)
                    .also { if (away || !there) it.rest() }     // or the screen was left before the save began
                if (there) quad.value = QuadView.Saved(name, item.name)
            }
            return "log saved (${Format.bytes(item.size)})" + (saved.peakTemp?.let { ", the core got to $it °C" } ?: "")
        } catch (e: Exception) {
            runCatching { port.close() }
            throw e
        }
    }

    /** The erase did not go out: the quad on the new line is not the one, or not as it was. */
    private class NotErased(message: String) : Exception(message)

    /** A new line for the erase, the saving one having been let go: to the quad that saved the log, by its USB serial
     *  number (or none, as then), and only while its flash still holds that log. */
    private fun reopen(h: Held): Blackbox {
        val s = g.quads.state() as? QuadState.Ready ?: throw IOException("the quad is not there to talk to")
        if (s.serial != h.serial) throw IOException("this is not the quad whose log was saved")
        unwatch()
        val port = g.quads.open()
        try {
            val box = Blackbox(port, g.clock)
            if (!box.holds(h.mark)) throw IOException("the quad's flash no longer holds the log that was saved")
            h.line = port to box
            return box
        } catch (e: Exception) {
            runCatching { port.close() }
            throw e
        }
    }

    /** Erase the flash of the quad whose log was just saved, on the pilot's press; the quad must stay plugged in until
     *  it is done. */
    fun eraseQuad() = scope.launch {
        erase.value = erasing() ?: return@launch
        showQuad()
    }

    /**
     * The erase, on the press or by itself after a save: what came of it, with the quad let go, or null when another
     * erase is under way. The erase's line says it is under way until the caller puts what came of it where it belongs.
     */
    private suspend fun erasing(): Work.Finished? {
        val h = synchronized(seeing) {                      // two taps, or a tap and the erase by itself: one erase
            if (erase.value is Work.Running) return null
            val h = held
            if (h == null || !kept(h)) {                    // what it would stand on went first: no erase, and none offered
                showQuad()
                return Work.Finished("nothing was erased: " + if (h == null) "the quad or its saved log went first" else "the saved log was taken off the phone", false)
                    .also { log("erase: ${it.message}") }
            }
            erase.value = Work.Running("erasing the quad's flash: keep it plugged in until this says it is done", 0, 0)
            h
        }
        log("erasing the quad's flash, its saved log is ${h.log.name}")
        val name = (quad.value as? QuadView.Saved)?.name
        val done = try {
            wire.withLock {                                 // one hold of the line: leaving the screen cannot take it in between
                val box = h.line?.second ?: runCatching { reopen(h) }.getOrElse { throw NotErased(it.message ?: it.javaClass.simpleName) }
                box.erase()
            }
            Work.Finished("the quad's flash is erased", true)
        } catch (e: NotErased) {
            Work.Finished("nothing was erased: ${e.message}", false)
        } catch (e: Exception) {
            letGo()
            if (e is SerialGone) whenBack(h, name)
            else Work.Finished("the flash was not erased: ${e.message ?: e.javaClass.simpleName}", false)
        }
        letGo()
        if (done.ok) flash.value = 0L           // the erase ends on a flash that says it is empty
        log("erase ended: ${done.message}")
        return done
    }

    fun startUpload() {
        if (upload.value is Work.Running) return
        upload.value = Work.Running("connecting", 0, g.store.now.pending.sumOf { it.bytes })
        g.runner.upload()
    }

    /** The upload itself, on the caller's thread; what came of it is on the screen and returned for the job to act on. */
    fun uploadNow(stop: () -> Boolean): UploadResult {
        val result = g.uploader.run({ p -> upload.value = Work.Running(p.name, p.done, p.total) }, stop)
        batches.prune()
        upload.value = say(result)
        if (Auto.following(g.store.now)) g.runner.follow()     // what was handed in is the server's now: look in on it, also with the app closed
        return result
    }

    /**
     * What came of an upload, in the pilot's words. A run cut short with the upload by itself on is a pause, not a
     * failure: the app goes on with it, so nothing is the pilot's to do and it is not said as what went wrong is.
     * When it goes on is the line under it (on Wi-Fi that costs nothing), not said here: the phone may never have
     * left the Wi-Fi.
     */
    fun say(result: UploadResult): Work.Finished {
        val auto = g.store.now.settings.autoUpload
        val done = when (result) {
            is UploadResult.Done -> Work.Finished(if (result.batches == 0) "nothing to upload" else "uploaded: the server takes it from here", true)
            UploadResult.NotPaired -> Work.Finished("pair the app with the server first $WHERE_PAIRING", false)
            UploadResult.Stopped -> if (auto) Work.Finished("paused by the phone; it goes on by itself", true)
                else Work.Finished("stopped; Upload goes on from where it stopped", false)
            is UploadResult.Unreachable -> if (auto) Work.Finished("paused: the server could not be reached (${result.message}); it goes on by itself", true)
                else Work.Finished("the server could not be reached (${result.message}); Upload goes on from where it stopped", false)
            is UploadResult.Broken -> Work.Finished(result.message, false)
            is UploadResult.Refused -> Work.Finished(when (result.status) {
                401 -> "the server does not know this device any more: pair it again $WHERE_PAIRING"
                507 -> "the server has no room right now: ${result.message}"
                else -> "the server refused: ${result.message}"
            }, false)
        }
        return done
    }

    fun addLogs(picked: List<Picked>) = scope.launch {
        val said = picked.map { p ->
            try { "${g.collector.addLog(p.name, p.modified, p.open).name} added" }
            catch (e: Exception) { (e.message ?: "${p.name}: could not be read").also { log("a saved log was not added: $it") } }
        }
        note.value = said.joinToString("\n")
        kick()
    }

    fun pair(code: String) = scope.launch {
        val refused = try {
            note.value = "paired as ${g.uploader.pair(Pairing.parse(code))}"
            null
        } catch (e: IllegalArgumentException) {
            e.message ?: "this is not a pairing code"
        } catch (e: DropException) {
            if (e.status == 401) "the server does not take this code: it was revoked, or it is another server's" else "the server refused: ${e.message}"
        } catch (e: IOException) {
            "the server did not answer: ${e.message}"
        }
        if (refused != null) {
            note.value = refused
            log("pairing failed: $refused")                 // one that took is said by the uploader, which knows the server's name
        }
        askServer()
    }

    /** How the handed-in batches are doing, and what a place and a tag may be called. Quiet when the server cannot be
     *  asked. */
    fun askServer() = scope.launch {
        // said when it changes, not at every look: that it could not be asked, and that it answers again
        val answer = try { if (g.uploader.refresh()) "the server answers again" else null } catch (e: IOException) { "the server could not be asked: ${e.message}" }
        if (answer != null && answer != serverSaid) {
            if (serverSaid != null || !answer.endsWith("again")) log(answer)
            serverSaid = answer
        }
        g.uploader.labels().let { events.value = it.places; tags.value = it.tags }
        lookAtCard().join()                                 // a batch reported done may have freed clips on the card
    }

    fun retry(batch: String) = scope.launch {
        try { g.uploader.retry(batch) } catch (e: IOException) { note.value = "could not ask the server to try again: ${e.message}".also { log("batch $batch: $it") } }
    }

    fun edit(batch: String, event: String, date: String, tags: List<String>? = null, note: String? = null): Boolean =
        change("batch $batch: its place, date, tags or note changed") { batches.edit(batch, event, date, tags, note) }

    fun remove(batch: String, name: String): Boolean =
        change("batch $batch: $name taken out by the pilot".takeIf { g.store.now.batch(batch)?.items?.any { it.name == name } == true }) { batches.remove(batch, name) }

    fun discard(batch: String): Boolean = change("batch $batch: discarded by the pilot".takeIf { g.store.now.batch(batch) != null }) { batches.discard(batch) }

    /** A pilot's change to a waiting batch, said to the log as `done` once it took (null: there was nothing to change). */
    private fun change(done: String?, what: () -> Unit): Boolean = try {
        what()
        done?.let(::log)
        lookAtCard()
        lookAtQuad()                                        // a saved log taken out takes its erase with it
        true
    } catch (e: RuntimeException) {
        note.value = e.message
        false
    }

    companion object {
        const val WATCH_MS = 3000L
        const val WHERE_PAIRING = "(Settings, the gear at the top)"
    }

    /** `flash` is how much log the quad's flash holds, when that was read. */
    fun describe(view: QuadView, flash: Long? = null, erasing: Boolean = false): String = when (view) {
        QuadView.None -> "no quad plugged in"
        is QuadView.Locked -> "${view.name}: allow the app to talk to it"
        is QuadView.Ready -> if (erasing) "${view.name}: erasing its flash" else when (flash) {
            null -> "${view.name}: its log will be saved"
            0L -> "${view.name}: its flash is empty, there is no log to save"
            else -> "${view.name}: its log (${Format.bytes(flash)}) will be saved"
        }
        is QuadView.Saved -> if (erasing) "${view.name}: erasing its flash" else "${view.name}: its log is saved, its flash can be erased"
    }

    /** The card's line; `freeing` while clips are deleted from it. */
    fun describe(view: CardView, freeing: Boolean = false): String = when (view) {
        CardView.None -> "no card plugged in"
        is CardView.Locked -> "${view.label}: allow the app to read it"
        is CardView.Unreadable -> "${view.label}: could not be read (${view.why})"
        is CardView.Open -> (if (view.clips == 0) "${view.label}: nothing new" else "${view.label}: ${view.clips} new clip${if (view.clips == 1) "" else "s"}, ${Format.bytes(view.bytes)}") +
            (if (view.collected > 0) ", ${view.collected} collected before" else "") +
            (if (view.others.isNotEmpty()) "\nalso on the card, not collected: ${view.others.take(5).joinToString(", ")}${if (view.others.size > 5) " and ${view.others.size - 5} more" else ""}" else "") +
            (if (freeing) "\nthe app is deleting from it: keep it in" else if (view.clips == 0) "\nthe app has nothing open on it: eject it, then pull it" else "")
    }
}
