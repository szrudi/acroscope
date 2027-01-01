package org.acroscope.companion

import android.content.Intent
import android.net.Uri
import org.acroscope.companion.core.Card
import org.acroscope.companion.core.CardFile
import org.acroscope.companion.core.Device
import org.acroscope.companion.core.Drop
import org.acroscope.companion.core.Labels
import org.acroscope.companion.core.DropException
import org.acroscope.companion.core.DropStopped
import org.acroscope.companion.core.Known
import org.acroscope.companion.core.Pairing
import org.acroscope.companion.core.ServerStatus
import org.acroscope.companion.core.Store
import java.io.ByteArrayInputStream
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.nio.ByteBuffer
import java.nio.file.Files
import java.time.ZonedDateTime

val TREE: Uri = Uri.parse("content://com.android.externalstorage.documents/tree/1234-ABCD%3A")
const val CODE = "acroscope://pair?url=https%3A%2F%2Fdrop.example.org&token=sII2Bs1adMHfku5e1T3FYIh9W1U7m8OASln7pIJCU08"

/** A movie as the DVR writes one, with its index or cut off before it. */
fun movie(payload: Int, finished: Boolean = true): ByteArray {
    fun atom(type: String, n: Int) = ByteBuffer.allocate(8 + n).putInt(8 + n).put(type.toByteArray()).array()
    return atom("ftyp", 12) + atom("mdat", payload) + if (finished) atom("moov", 40) else ByteArray(0)
}

class FakeFile(override val name: String, private val data: ByteArray, override val modified: Long = 1000) : CardFile {
    override val size: Long get() = data.size.toLong()
    override fun open(): InputStream = ByteArrayInputStream(data)
    var deleted = false
    var refuse = false
    /** Deletes asked for, the refused ones too. */
    var tries = 0
    /** A delete waits for this to open: the card busy deleting, for a test to look at meanwhile. */
    var hold: java.util.concurrent.CountDownLatch? = null
    override fun delete() {
        tries++
        hold?.await()
        if (refuse) throw IOException("the card would not let it go")
        deleted = true
    }
}

class FakeCards(var now: CardState = CardState.None, var files: List<CardFile> = emptyList()) : Cards {
    val granted = mutableListOf<Uri>()
    override fun state(): CardState = now
    override fun grant(tree: Uri) { granted += tree; now = CardState.Ready("COBRA", tree, writable = true, request = Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)) }
    override fun open(tree: Uri): Card = object : Card {
        override val label = "COBRA"
        override fun files(): List<CardFile> = files.filterNot { it is FakeFile && it.deleted }.map { f ->
            object : CardFile by f {                        // as the system does: no changes without a grant for them
                override fun delete() = if ((now as? CardState.Ready)?.writable == true) f.delete() else throw IOException("not allowed to change the card")
            }
        }
    }
}

class FakeQuads(var now: QuadState = QuadState.None, var fc: org.acroscope.companion.core.FakeFc? = null) : Quads {
    var opened = 0
    /** Lines open now: a second one is refused, as Android refuses an interface another connection has claimed. */
    var lines = 0
    override fun state(): QuadState = now
    override fun open(): org.acroscope.companion.core.SerialPort {
        opened++
        val fc = fc ?: throw IOException("no flight controller is plugged in")
        if (lines > 0) throw IOException("another app holds the flight controller: close the Betaflight app and try again")
        lines++
        return object : org.acroscope.companion.core.SerialPort by fc {
            private var shut = false
            override fun close() {
                fc.close()
                if (!shut) lines--
                shut = true
            }
        }
    }
}

/** The jobs run where they are asked for: on the caller's thread, to their end. */
class InlineRunner : Runner {
    lateinit var graph: Graph
    val ran = mutableListOf<String>()
    override fun collect(tree: Uri?) { ran += "collect"; graph.session.collectNow(tree) { false } }
    override fun upload() { ran += "upload"; graph.session.uploadNow { false } }
    override fun auto(anew: Boolean) { ran += if (anew) "auto anew" else "auto" }
    override fun follow() { ran += "follow" }
}

class FakeDrop : Drop {
    /** What was asked of the server, in order. A job adds to it in its thread while a test reads it in its own. */
    val calls: MutableList<String> = java.util.concurrent.CopyOnWriteArrayList()
    val statuses = mutableMapOf<String, ServerStatus>()
    var fail: IOException? = null
    var recent = listOf("home")
    var tags = listOf<String>()
    /** An upload says it has begun and waits for this to open: a run under way, for a test to look at meanwhile. */
    var hold: java.util.concurrent.CountDownLatch? = null
    /** Every call waits for this to open before it is answered: a server slow to say its first word. */
    var slow: java.util.concurrent.CountDownLatch? = null
    private fun call(what: String) { calls += what; slow?.await(); fail?.let { throw it } }
    override fun device(): Device { call("device"); return Device("d0123456789", "field phone", 1L shl 30, 0, 4L shl 30) }
    override fun labels(): Labels { call("events"); return Labels(recent, tags) }
    override fun batches(): Map<String, ServerStatus> { call("batches"); return statuses.toMap() }
    override fun upload(batch: String, name: String, file: File, progress: (Long) -> Unit, stop: () -> Boolean) {
        call("upload $batch $name")
        if (stop()) throw DropStopped()
        hold?.let { progress(0); it.await(); if (stop()) throw DropStopped() }
        progress(file.length())
    }
    override fun put(batch: String, name: String, bytes: ByteArray) = call("put $batch $name")
    // the answer is in place before the call is on record: a test that waits for the call may then change the answer
    override fun commit(batch: String, files: Map<String, Long>): ServerStatus = ServerStatus("pending").also { statuses[batch] = it; call("commit $batch") }
    override fun retry(batch: String): ServerStatus = ServerStatus("pending").also { statuses[batch] = it; call("retry $batch") }
    override fun declare(batch: String, name: String, length: Long) = call("declare $batch $name")
    override fun known(fingerprints: Collection<String>): Known { call("known"); return Known(emptySet(), emptySet()) }
}

/** The app with a scratch store, a card and a server that are stand-ins, and jobs that run inline. On another one's
 *  `root` it is the app started anew: what that one stored, and nothing else of it. */
class World(val drop: FakeDrop = FakeDrop(), val cards: FakeCards = FakeCards(), val quads: FakeQuads = FakeQuads(), var clock: ZonedDateTime = ZonedDateTime.now(),
            val root: File = Files.createTempDirectory("world").toFile()) {
    val runner = InlineRunner()
    val pairings = mutableListOf<Pairing>()
    /** The phone lets the app run in the background (its battery use is "Unrestricted"), as its settings say now. */
    @Volatile var background = false
    /** The phone has the jobs' service in the foreground, whenever it is looked at: a job that asked is in it. */
    @Volatile var foreground = true
    /** The phone holds the app's process for something, whenever a job looks: it runs a job of its own in it. */
    @Volatile var held = true
    /** How often a job looked whether it does. */
    val looks = java.util.concurrent.atomic.AtomicInteger()
    val graph = Graph(Store(File(root, "state"), File(root, "files")), cards, quads, runner, drop = { pairings += it; drop }, clock = { clock }, background = { background }, foreground = { foreground },
        held = { looks.incrementAndGet(); held }).also { runner.graph = it }
    val store get() = graph.store
    val session get() = graph.session

    fun paired() = store.update { it.copy(settings = it.settings.copy(url = "https://drop.example.org", token = "t".repeat(43), device = "field phone")) }
    fun card(vararg files: CardFile, writable: Boolean = false) { cards.files = files.toList(); cards.now = CardState.Ready("COBRA", TREE, writable, Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)) }
    fun locked() { cards.now = CardState.NeedsAccess("COBRA", Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)) }
    fun refused(status: Int, message: String) { drop.fail = DropException(status, message) }
}
