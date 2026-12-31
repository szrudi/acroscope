package org.acroscope.companion.core

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.io.ByteArrayInputStream
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.nio.file.Files
import java.time.ZonedDateTime
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread
import kotlin.random.Random
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

class UploaderTest {
    private val root: File = Files.createTempDirectory("up").toFile()
    private val store = Store(root)

    /** The server as the uploader sees it: what was sent, in order, and failures to order. As strict as the server
     *  where it matters: a manifest naming a file that was not sent is refused, and a batch id handed in takes no
     *  more files (409) while its commit, asked again, gives the same answer. */
    private class FakeDrop : Drop {
        val calls = mutableListOf<String>()
        val staged = mutableMapOf<String, MutableMap<String, ByteArray>>()
        /** What was said to be coming, with its length. */
        val declared = mutableMapOf<String, Map<String, Long>>()
        val committed = mutableMapOf<String, Map<String, Long>>()
        val statuses = mutableMapOf<String, ServerStatus>()
        /** Batch ids the server has as handed in, by this phone or another. */
        val handedIn = mutableSetOf<String>()
        var failAt: ((String) -> IOException?) = { null }
        var recent = listOf("park", "home")
        var tags = listOf("race-practice", "Gear-Test")
        /** The commit is taken, and its answer never reaches the phone. */
        var loseAnswer = false
        var onUpload: (String) -> Unit = {}
        var onPut: (String) -> Unit = {}

        private fun call(what: String) { calls += what; failAt(what)?.let { throw it } }
        private fun open(batch: String) { if (batch in handedIn) throw DropException(409, "$batch: a batch by that id was already handed in") }
        override fun device(): Device { call("device"); return Device("d0123456789", "field phone", 1L shl 30, 0, 4L shl 30) }
        override fun labels(): Labels { call("events"); return Labels(recent, tags) }
        override fun batches(): Map<String, ServerStatus> { call("batches"); return statuses.toMap() }
        override fun upload(batch: String, name: String, file: File, progress: (Long) -> Unit, stop: () -> Boolean) {
            call("upload $batch $name")
            open(batch)
            onUpload(name)
            if (stop()) throw DropStopped()
            staged.getOrPut(batch) { mutableMapOf() }[name] = file.readBytes()
            progress(file.length())
        }
        override fun put(batch: String, name: String, bytes: ByteArray) {
            call("put $batch $name")
            open(batch)
            onPut(batch)
            staged.getOrPut(batch) { mutableMapOf() }[name] = bytes
        }
        override fun declare(batch: String, name: String, length: Long) {
            call("declare $batch $name")
            open(batch)
            declared[batch] = declared[batch].orEmpty() + (name to length)
        }
        override fun commit(batch: String, files: Map<String, Long>): ServerStatus {
            call("commit $batch")
            if (batch in handedIn) return statuses[batch] ?: throw DropException(409, "$batch: a batch by that id was already handed in")
            files.forEach { (n, size) -> if (staged[batch]?.get(n)?.size?.toLong() != size) throw DropException(400, "$n: not uploaded") }
            committed[batch] = files
            handedIn += batch
            val status = ServerStatus("pending").also { statuses[batch] = it }
            if (loseAnswer) throw IOException("connection reset")
            return status
        }
        override fun retry(batch: String): ServerStatus { call("retry $batch"); return ServerStatus("pending").also { statuses[batch] = it } }
        override fun known(fingerprints: Collection<String>): Known { call("known"); return Known(emptySet(), emptySet()) }
    }

    private val drop = FakeDrop()
    private val uploader = Uploader(store) { drop }
    private val a = "20261212-090507-aaaaaa"
    private val b = "20261212-150000-bbbbbb"
    private val c = "20261212-160000-cccccc"
    private val collector = Collector(store, { ZonedDateTime.parse("2026-12-12T16:30:00+01:00") }, Random(3))

    private fun event(name: String) = store.update { it.copy(settings = it.settings.copy(event = name)) }

    /** A clip on a card; `copying` runs while it is copied, as another job would. */
    private fun clip(name: String, size: Int, copying: () -> Unit = {}) = object : CardFile {
        override val name = name
        override val size = size.toLong()
        override val modified = 1000L
        override fun open(): InputStream { copying(); return ByteArrayInputStream(ByteArray(size)) }
    }

    private fun card(vararg files: CardFile) = object : Card {
        override val label = "COBRA"
        override fun files(): List<CardFile> = files.toList()
    }

    private fun log(): InputStream = ByteArrayInputStream("H Product:Blackbox flight data recorder\nH Board information:BEFH G473\nH Craft name:otto\n".toByteArray())

    private fun paired() = store.update { it.copy(settings = it.settings.copy(url = "https://x.example.org", token = "t".repeat(43), device = "field phone")) }

    private fun batch(id: String, event: String, vararg files: Pair<String, Int>) {
        val dir = store.dir(id).apply { mkdirs() }
        val items = files.map { (name, n) -> File(dir, name).writeBytes(ByteArray(n) { 7 }); Item(name, n.toLong(), if (Names.isLog(name)) Kind.LOG else Kind.CLIP, "2026-12-12T09:06:00+01:00") }
        store.update { it.copy(batches = it.batches + Batch(id, event, "2026-12-12", "2026-12-12T09:05:07+01:00", items)) }
    }

    @Test
    fun `every pending batch goes up oldest first, what it is called and holds, its files, the sidecar again, the commit`() {
        paired()
        batch(b, "park", "VID00003.mov" to 30)
        batch(a, "whoop race", "VID00002.mov" to 20, "x.bbl" to 5, "VID00001.mov" to 10)
        val progress = mutableListOf<UploadProgress>()
        assertEquals(UploadResult.Done(2), uploader.run(progress = { progress += it }))
        assertEquals(listOf("put $a import.json", "declare $a x.bbl", "declare $a VID00001.mov", "declare $a VID00002.mov",
            "upload $a x.bbl", "upload $a VID00001.mov", "upload $a VID00002.mov", "put $a import.json", "commit $a",
            "put $b import.json", "declare $b VID00003.mov", "upload $b VID00003.mov", "put $b import.json", "commit $b", "batches"), drop.calls)
        assertEquals(mapOf("x.bbl" to 5L, "VID00001.mov" to 10L, "VID00002.mov" to 20L), drop.declared[a])
        val sidecar = drop.staged[a]!!["import.json"]!!
        assertEquals(mapOf("VID00001.mov" to 10L, "VID00002.mov" to 20L, "x.bbl" to 5L, "import.json" to sidecar.size.toLong()), drop.committed[a])
        val o = Json.parseToJsonElement(String(sidecar)).jsonObject
        assertEquals(listOf("2026-12-12", "whoop race", "field phone"), listOf("date", "session", "host").map { o[it]!!.jsonPrimitive.content })
        assertEquals(listOf(Stage.COMMITTED, Stage.COMMITTED), listOf(a, b).map { store.now.batch(it)!!.stage })
        assertEquals(ServerStatus("pending"), store.now.batch(a)!!.server)
        assertTrue(File(store.dir(a), "VID00001.mov").exists())                 // the phone's copy stays until the server reports the batch done
        // progress: the bytes of everything pending, never past the total, ending on it
        assertTrue(progress.all { it.total == 65L && it.done <= it.total }, progress.toString())
        assertEquals(65L, progress.last().done)
        assertEquals(progress.map { it.done }.sorted(), progress.map { it.done })
    }

    @Test
    fun `a failure stops there, and what is behind it waits, so batches arrive in order`() {
        paired()
        batch(a, "whoop race", "VID00001.mov" to 10, "VID00002.mov" to 20)
        batch(b, "park", "VID00003.mov" to 30)
        drop.failAt = { if (it == "upload $a VID00002.mov") IOException("connection reset") else null }
        assertEquals(UploadResult.Unreachable("connection reset"), uploader.run())
        assertEquals(listOf("upload $a VID00001.mov", "upload $a VID00002.mov"), drop.calls.filter { it.startsWith("upload") })
        assertEquals("upload $a VID00002.mov", drop.calls.last())
        assertEquals(listOf(Stage.PENDING, Stage.PENDING), listOf(a, b).map { store.now.batch(it)!!.stage })
        drop.failAt = { null }
        drop.calls.clear()
        assertEquals(UploadResult.Done(2), uploader.run())                       // the next run sends it all again: the client asks the server what it has
        assertEquals(listOf("put $a import.json", "declare $a VID00001.mov", "declare $a VID00002.mov", "upload $a VID00001.mov", "upload $a VID00002.mov",
            "put $a import.json", "commit $a"), drop.calls.take(7))
    }

    @Test
    fun `what the server says no to is told apart`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        drop.failAt = { if (it.startsWith("upload")) DropException(507, "the drop is full") else null }
        assertEquals(UploadResult.Refused(507, "the drop is full"), uploader.run())
        drop.failAt = { if (it.startsWith("upload")) DropException(401, "this door takes a paired device's token") else null }
        assertEquals(UploadResult.Refused(401, "this door takes a paired device's token"), uploader.run())
        drop.failAt = { if (it.startsWith("upload")) DropStopped() else null }
        assertEquals(UploadResult.Stopped, uploader.run())
        assertEquals(Stage.PENDING, store.now.batch(a)!!.stage)
    }

    @Test
    fun `without a pairing nothing is tried`() {
        batch(a, "park", "VID00001.mov" to 10)
        assertEquals(UploadResult.NotPaired, uploader.run())
        assertEquals(emptyList(), drop.calls)
    }

    /** An uploader that says what it does, and what it said. */
    private val said = mutableListOf<String>()
    private fun telling(server: Drop = drop) = Uploader(store, { said += it }) { server }

    @Test
    fun `a run says what waits, each file it sends by name and size, what the server made of the batch, and how it ended`() {
        paired()
        batch(a, "whoop race", "VID00002.mov" to 2000, "x.bbl" to 5, "VID00001.mov" to 1000)
        batch(b, "park", "VID00003.mov" to 30)
        assertEquals(UploadResult.Done(2), telling().run())
        assertEquals(listOf("upload run: 2 batches wait, 3.0 kB",
            "batch $a: 3 files to send, 3.0 kB", "sending x.bbl (5 B)", "sending VID00001.mov (1.0 kB)", "sending VID00002.mov (2.0 kB)", "batch $a handed in: the server has it as pending",
            "batch $b: 1 file to send, 30 B", "sending VID00003.mov (30 B)", "batch $b handed in: the server has it as pending",
            "upload run ended: everything is up, 2 batches handed in"), said)
        assertTrue(said.none { "whoop race" in it || "park" in it }, said.toString())      // a batch by its id: where it was flown is not the log's to tell
    }

    @Test
    fun `a run says how it ended when it did not go through, with what the server answered`() {
        batch(a, "park", "VID00001.mov" to 10)
        telling().run()
        assertEquals(listOf("upload run ended: not paired with a server"), said)
        paired()
        fun ending(fail: IOException): String {
            said.clear()
            drop.failAt = { if (it.startsWith("upload")) fail else null }
            telling().run()
            assertEquals("sending VID00001.mov (10 B)", said[said.size - 2])           // the file it was at
            return said.last()
        }
        assertEquals("upload run ended: the server refused (507): the drop is full", ending(DropException(507, "the drop is full")))
        assertEquals("upload run ended: the server refused (401): this door takes a paired device's token", ending(DropException(401, "this door takes a paired device's token")))
        assertEquals("upload run ended: the server could not be reached: connection reset", ending(IOException("connection reset")))
        assertEquals("upload run ended: stopped, what went up stays", ending(DropStopped()))
        drop.failAt = { null }
        said.clear()
        File(store.dir(a), "VID00001.mov").delete()
        assertTrue(telling().run() is UploadResult.Broken)
        assertEquals(listOf("upload run: 1 batch waits, 10 B", "batch $a: VID00001.mov is not on the phone as it was collected (10 B then, 0 B now)", "upload run ended: a batch is not what was collected, nothing of it was handed in"), said)
        said.clear()
        store.update { it.copy(batches = emptyList()) }
        assertEquals(UploadResult.Done(0), telling().run())
        assertEquals(listOf("upload run: nothing waits", "upload run ended: nothing to send"), said)
    }

    @Test
    fun `a file the server has part of is said to go on from there`() {
        paired()
        batch(a, "park", "VID00001.mov" to 3000, "VID00002.mov" to 500, "VID00003.mov" to 700)
        val partly = object : Drop by drop {
            override fun upload(batch: String, name: String, file: File, progress: (Long) -> Unit, stop: () -> Boolean) {
                progress(when (name) { "VID00001.mov" -> 1200L; "VID00002.mov" -> 500L; else -> 0L })   // where the server has it
                progress(file.length())
                drop.upload(batch, name, file, {}, stop)
            }
        }
        telling(partly).run()
        assertEquals(listOf("sending VID00001.mov (3.0 kB)", "VID00001.mov goes on from 1.2 kB", "sending VID00002.mov (500 B)", "sending VID00003.mov (700 B)"),
            said.filter { "VID0000" in it })
    }

    @Test
    fun `a batch whose commit answer was lost is said to be found handed in`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        drop.loseAnswer = true
        telling().run()
        assertEquals("upload run ended: the server could not be reached: connection reset", said.last())
        drop.loseAnswer = false
        said.clear()
        assertEquals(UploadResult.Done(1), telling().run())
        assertEquals("batch $a was handed in before, its answer lost: the server has it as pending", said[said.size - 2])
    }

    @Test
    fun `what the server says of a batch handed in is said when it changes, and that the phone's copy went`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10, "x.bbl" to 5)
        batch(b, "park", "VID00002.mov" to 10)
        telling().run()
        said.clear()
        telling().refresh()
        assertEquals(emptyList(), said)                                          // still pending: nothing new to say
        drop.statuses[a] = ServerStatus("running")
        drop.statuses[b] = ServerStatus("failed", error = "VID00002.mov: no video stream")
        telling().refresh()
        assertEquals(listOf("the server says of batch $a: running", "the server says of batch $b: failed: VID00002.mov: no video stream"), said)
        said.clear()
        telling().refresh()
        assertEquals(emptyList(), said)
        drop.statuses[a] = ServerStatus("done", session = "2026-12-12-park", clips = listOf("2026-12-12_001"), logs = listOf("x.bbl"), place = "park")
        telling().refresh()
        assertEquals(listOf("the server says of batch $a: done (1 clip, 1 log); the phone's copy of it is deleted"), said)
        said.clear()
        drop.statuses[a] = drop.statuses[a]!!.copy(gone = listOf("VID00001.mov"))
        telling().refresh()
        assertEquals(listOf("the server says of batch $a: done (1 clip, 1 log; 1 deleted since)"), said)
        said.clear()
        telling().retry(b)
        assertEquals(listOf("asked the server to try batch $b again: it has it as pending"), said)
    }

    @Test
    fun `a pairing is said by the server's host name, never by its code`() {
        val code = "acroscope://pair?url=https%3A%2F%2Fdrop.example.org%3A8443%2Fx&token=" + "t".repeat(43)
        telling().pair(Pairing.parse(code))
        assertEquals(listOf("paired with drop.example.org"), said)
    }

    @Test
    fun `nothing pending only asks how the committed ones are doing`() {
        paired()
        assertEquals(UploadResult.Done(0), uploader.run())
        assertEquals(emptyList(), drop.calls)                                    // nothing committed either: nothing to ask
        batch(a, "park", "VID00001.mov" to 10)
        uploader.run()
        drop.calls.clear()
        assertEquals(UploadResult.Done(0), uploader.run())
        assertEquals(listOf("batches"), drop.calls)
    }

    @Test
    fun `a batch with nothing in it is dropped, not sent`() {
        paired()
        batch(a, "park")
        assertEquals(UploadResult.Done(0), uploader.run())
        assertNull(store.now.batch(a))
        assertEquals(emptyList(), drop.calls)
    }

    @Test
    fun `a file gone from the phone fails the batch before anything is sent`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10, "VID00002.mov" to 20)
        File(store.dir(a), "VID00002.mov").delete()
        val r = uploader.run()
        assertTrue(r is UploadResult.Broken && "VID00002.mov" in r.message, r.toString())
        assertEquals(emptyList(), drop.calls)
        File(store.dir(a), "VID00002.mov").writeBytes(ByteArray(19))            // or not the size it was collected with
        assertTrue(uploader.run() is UploadResult.Broken)
        assertEquals(emptyList(), drop.calls)
    }

    @Test
    fun `the phone's copy goes when the server reports the batch done, not before`() {
        paired()
        batch(a, "whoop race", "VID00001.mov" to 10, "x.bbl" to 5)
        uploader.run()
        for (status in listOf("pending", "running")) {
            drop.statuses[a] = ServerStatus(status)
            uploader.refresh()
            assertEquals(Stage.COMMITTED to status, store.now.batch(a)!!.stage to store.now.batch(a)!!.server!!.status)
            assertTrue(File(store.dir(a), "VID00001.mov").exists(), status)
        }
        drop.statuses[a] = ServerStatus("failed", error = "ValueError: VID00001.mov: moov atom not found")
        uploader.refresh()
        assertEquals("ValueError: VID00001.mov: moov atom not found", store.now.batch(a)!!.server!!.error)
        assertTrue(File(store.dir(a), "VID00001.mov").exists())                  // a failed batch keeps its files: they may be needed again
        drop.statuses[a] = ServerStatus("done", "2026-12-12-whoop-race", null, listOf("2026-12-12_001"), listOf("x.bbl"))
        uploader.refresh()
        val done = store.now.batch(a)!!
        assertEquals(Stage.DONE to listOf("2026-12-12_001"), done.stage to done.server!!.clips)
        assertFalse(store.dir(a).exists())
        assertEquals(2, done.items.size)                                         // what it held is still told
        drop.calls.clear()
        uploader.refresh()
        assertEquals(listOf("batches"), drop.calls)                              // done: what became of it since, nothing else
        assertEquals(Stage.DONE, store.now.batch(a)!!.stage)
    }

    @Test
    fun `a batch done before hears what became of it since`() {
        paired()
        batch(a, "", "VID00001.mov" to 10, "VID00002.mov" to 10, "VID00003.mov" to 10)
        uploader.run()
        drop.statuses[a] = ServerStatus("done", "2026-11-29-unsorted", null, listOf("2026-11-29_001", "2026-11-29_002", "2026-11-29_003"))
        uploader.refresh()
        assertFalse(store.dir(a).exists())
        // merged into the right session on the server, one clip deleted there
        val now = ServerStatus("done", "2026-11-29-racegow", null, listOf("2026-11-29_001", "2026-11-29_003"), gone = listOf("VID00002.mov"))
        drop.statuses[a] = now
        uploader.refresh()
        assertEquals(Stage.DONE to now, store.now.batch(a)!!.stage to store.now.batch(a)!!.server)
        assertEquals(3, store.now.batch(a)!!.items.size)                         // what it held is still told
        for (other in listOf("pending", "running", "failed")) {                  // a server that says something else of it (run again by hand): done stays done
            drop.statuses[a] = ServerStatus(other, error = if (other == "failed") "OSError: no room" else null)
            uploader.refresh()
            assertEquals(Stage.DONE to now, store.now.batch(a)!!.stage to store.now.batch(a)!!.server, other)
        }
        drop.statuses.remove(a)                                                   // nor does one that has forgotten it change it
        uploader.refresh()
        assertEquals(now, store.now.batch(a)!!.server)
    }

    @Test
    fun `a committed batch the server does not know is left alone`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        uploader.run()
        drop.statuses.clear()                                                    // another server, or its database gone
        uploader.refresh()
        assertEquals(Stage.COMMITTED, store.now.batch(a)!!.stage)
        assertTrue(File(store.dir(a), "VID00001.mov").exists())
    }

    @Test
    fun `a failed batch is tried again on the server`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        uploader.run()
        store.updateBatch(a) { it.copy(server = ServerStatus("failed", error = "boom")) }
        uploader.retry(a)
        assertEquals("retry $a", drop.calls.last())
        assertEquals(ServerStatus("pending"), store.now.batch(a)!!.server)
    }

    @Test
    fun `the names of the places and the tags, the server's and the ones used here`() {
        paired()
        store.update { it.copy(settings = it.settings.copy(recentEvents = listOf("whoop race", "home"), recentTags = listOf("gear-test"))) }
        assertEquals(Labels(listOf("whoop race", "home", "park"), listOf("gear-test", "race-practice")), uploader.labels())   // used here first, each once, a tag in any case
        drop.failAt = { IOException("no route") }
        assertEquals(Labels(listOf("whoop race", "home"), listOf("gear-test")), uploader.labels())    // out in the field: what is remembered
        store.update { it.copy(settings = Settings(recentEvents = listOf("x"))) }
        assertEquals(Labels(listOf("x")), uploader.labels())                     // not paired: nothing asked
    }

    @Test
    fun `a clip collected while its batch goes up is put in a batch when it is whole, and not lost with the first`() {
        paired()
        event("park")
        batch(a, "park", "x.bbl" to 5)
        val out = collector.collect(card(clip("VID00001.mov", 10) { uploader.run() }), free = Long.MAX_VALUE)   // the whole upload runs while the clip is copied
        assertNull(out.error)
        assertEquals(setOf("x.bbl", Names.SIDECAR), drop.committed[a]!!.keys)
        drop.statuses[a] = ServerStatus("done")
        uploader.refresh()                                                       // the first batch's copy goes
        val holder = store.now.batches.single { bt -> bt.items.any { it.name == "VID00001.mov" } }
        assertNotEquals(a, holder.id)
        assertEquals(Stage.PENDING to false, holder.stage to holder.closed)
        assertTrue(File(store.dir(holder.id), "VID00001.mov").exists())
        assertEquals(UploadResult.Done(1), uploader.run())
        assertEquals(setOf("VID00001.mov", Names.SIDECAR), drop.committed[holder.id]!!.keys)
    }

    @Test
    fun `a file that joins a batch while it goes up is sent with it`() {
        paired()
        event("park")
        batch(a, "park", "VID00001.mov" to 10)
        drop.onUpload = { name -> if (name == "VID00001.mov") collector.addLog("dump.bbl", null, ::log) }
        assertEquals(UploadResult.Done(1), uploader.run())
        val added = store.now.batch(a)!!.items.single { it.kind == Kind.LOG }.name
        assertEquals(setOf("VID00001.mov", added, Names.SIDECAR), drop.committed[a]!!.keys)
        assertEquals(1, store.now.batches.size)
        // declared when it joined, before its own bytes; what the batch is called was said once ahead, and once last
        assertEquals(listOf("put $a import.json", "declare $a VID00001.mov", "upload $a VID00001.mov", "declare $a $added", "upload $a $added",
            "put $a import.json", "commit $a"), drop.calls.filter { it != "batches" })
    }

    @Test
    fun `a file that comes after its batch was closed starts another, which goes up in the same run`() {
        paired()
        event("park")
        batch(a, "park", "VID00001.mov" to 10)
        var puts = 0
        drop.onPut = { id -> if (id == a && ++puts == 2) collector.addLog("dump.bbl", null, ::log) }   // at its last sidecar: between its last file and its commit
        assertEquals(UploadResult.Done(2), uploader.run())
        assertEquals(setOf("VID00001.mov", Names.SIDECAR), drop.committed[a]!!.keys)
        assertTrue(store.now.batch(a)!!.closed)
        val later = store.now.batches.single { it.id != a }
        assertEquals(listOf(Kind.LOG), later.items.map { it.kind })
        assertEquals(Stage.COMMITTED, later.stage)
        assertEquals(setOf(later.items.single().name, Names.SIDECAR), drop.committed[later.id]!!.keys)
    }

    @Test
    fun `a batch whose commit answer was lost is found handed in, and what is behind it goes on`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        drop.loseAnswer = true
        assertEquals(UploadResult.Unreachable("connection reset"), uploader.run())
        assertTrue(a in drop.handedIn)                                           // the server has it
        assertEquals(Stage.PENDING to true, store.now.batch(a)!!.let { it.stage to it.closed })   // the phone does not know
        drop.loseAnswer = false
        batch(b, "home", "VID00002.mov" to 20)
        assertEquals(UploadResult.Done(2), uploader.run())
        assertEquals(Stage.COMMITTED to ServerStatus("pending"), store.now.batch(a)!!.let { it.stage to it.server })
        assertEquals(Stage.COMMITTED, store.now.batch(b)!!.stage)
        assertEquals(setOf("VID00002.mov", Names.SIDECAR), drop.committed[b]!!.keys)
    }

    @Test
    fun `a batch id the server has from someone else is still a refusal`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        drop.handedIn += a                                                       // spent, and not this phone's: the server does not list it
        val r = uploader.run()
        assertTrue(r is UploadResult.Refused && r.status == 409, r.toString())
        assertEquals(Stage.PENDING, store.now.batch(a)!!.stage)
    }

    @Test
    fun `one run at a time, a second waits for the first and then finds nothing left to send`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        val inside = CountDownLatch(1)
        val go = CountDownLatch(1)
        drop.onUpload = { inside.countDown(); go.await(5, TimeUnit.SECONDS) }
        val first = thread { uploader.run() }
        assertTrue(inside.await(5, TimeUnit.SECONDS))
        var second: UploadResult? = null
        val other = thread { second = uploader.run() }
        other.join(300)
        assertEquals(1, synchronized(drop.calls) { drop.calls.count { it.startsWith("upload") } })
        go.countDown()
        first.join(5000)
        other.join(5000)
        assertEquals(UploadResult.Done(0), second)
        assertEquals(1, drop.calls.count { it.startsWith("upload") })
        assertEquals(1, drop.calls.count { it.startsWith("commit") })
    }

    @Test
    fun `a file taken out of a batch while it goes up is not sent, and not named`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10, "VID00002.mov" to 20)
        drop.onUpload = { name -> if (name == "VID00001.mov") Batches(store).remove(a, "VID00002.mov") }
        assertEquals(UploadResult.Done(1), uploader.run())
        assertEquals(setOf("VID00001.mov", Names.SIDECAR), drop.committed[a]!!.keys)
    }

    @Test
    fun `a file changed on the phone while its batch goes up stops the batch before it is sent`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10, "VID00002.mov" to 20)
        drop.onUpload = { name -> if (name == "VID00001.mov") File(store.dir(a), "VID00002.mov").writeBytes(ByteArray(3)) }
        val r = uploader.run()
        assertTrue(r is UploadResult.Broken && "VID00002.mov" in r.message, r.toString())
        assertFalse(drop.calls.any { it == "upload $a VID00002.mov" || it.startsWith("commit") }, drop.calls.toString())
    }

    @Test
    fun `a run told to stop stops, and its batch waits`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        assertEquals(UploadResult.Stopped, uploader.run(stop = { true }))
        assertEquals(Stage.PENDING to false, store.now.batch(a)!!.let { it.stage to it.closed })
        assertNull(drop.committed[a])
        assertEquals(emptyList<String>(), drop.calls)                                    // told before it began: the server heard nothing of the batch
    }

    @Test
    fun `a run told to stop while a batch's files are declared says no more of them`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10, "VID00002.mov" to 20, "VID00003.mov" to 30)
        // asked before the batch begins and before each file is declared: told once the first one is
        val r = uploader.run(stop = { drop.calls.any { it.startsWith("declare") } })
        assertEquals(UploadResult.Stopped, r)
        assertEquals(listOf("put $a ${Names.SIDECAR}", "declare $a VID00001.mov"), drop.calls)
        assertEquals(Stage.PENDING to false, store.now.batch(a)!!.let { it.stage to it.closed })
        assertEquals(UploadResult.Done(1), uploader.run())                       // the next run takes it up where it was
        assertEquals(setOf("VID00001.mov", "VID00002.mov", "VID00003.mov", Names.SIDECAR), drop.committed[a]!!.keys)
    }

    @Test
    fun `a batch whose last file is taken out as its turn begins is not named to the server`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        var asked = 0
        val r = uploader.run(stop = { if (asked++ == 0) Batches(store).remove(a, "VID00001.mov"); false })
        assertEquals(UploadResult.Done(0), r)
        assertNull(store.now.batch(a))
        assertEquals(emptyList<String>(), drop.calls)                            // no name for nothing, which would sit in the drop for a week
    }

    @Test
    fun `a stop that comes when a batch's last file is up does not keep it from being handed in`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        val r = uploader.run(stop = { drop.staged[a]?.containsKey("VID00001.mov") == true })   // told once the file is with the server
        assertEquals(UploadResult.Done(1), r)
        assertEquals(Stage.COMMITTED to true, store.now.batch(a)!!.let { it.stage to it.closed })
    }

    @Test
    fun `a file that joins a batch and is not what was collected is not told to the server`() {
        paired()
        event("park")
        batch(a, "park", "VID00001.mov" to 10)
        drop.onUpload = { name ->
            if (name == "VID00001.mov") {
                collector.addLog("dump.bbl", null, ::log)
                val joined = store.now.batch(a)!!.items.single { it.kind == Kind.LOG }.name
                File(store.dir(a), joined).writeBytes(ByteArray(3))             // and something writes over it
            }
        }
        val r = uploader.run()
        val joined = store.now.batch(a)!!.items.single { it.kind == Kind.LOG }.name
        assertTrue(r is UploadResult.Broken && joined in r.message, r.toString())
        assertFalse(drop.calls.any { joined in it }, drop.calls.toString())     // looked at before it is declared, in the round it joined too
        assertNull(drop.committed[a])
    }

    @Test
    fun `a batch closed by a run that did not get its commit through is named ahead again`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        drop.loseAnswer = true
        uploader.run()
        drop.handedIn.clear()                                                    // the commit never reached the server
        drop.loseAnswer = false
        drop.calls.clear()
        assertTrue(store.now.batch(a)!!.closed)
        assertEquals(UploadResult.Done(1), uploader.run())
        assertEquals(listOf("put $a ${Names.SIDECAR}", "declare $a VID00001.mov", "upload $a VID00001.mov", "put $a ${Names.SIDECAR}", "commit $a"),
            drop.calls.filter { it != "batches" })
    }

    @Test
    fun `the server hears what a batch is called and what it holds before its first byte`() {
        paired()
        batch(a, "whoop race", "VID00002.mov" to 20, "x.bbl" to 5, "VID00001.mov" to 10)
        var called: String? = null
        var holds: Map<String, Long>? = null
        drop.onUpload = {
            if (holds == null) {                                                 // the first file's bytes are about to go
                called = drop.staged[a]?.get(Names.SIDECAR)?.let { String(it) }
                holds = drop.declared[a].orEmpty().toMap()
            }
        }
        assertEquals(UploadResult.Done(1), uploader.run())
        val ahead = Json.parseToJsonElement(called!!).jsonObject
        assertEquals(listOf("2026-12-12", "whoop race", "field phone"), listOf("date", "session", "host").map { ahead[it]!!.jsonPrimitive.content })
        assertEquals(mapOf("x.bbl" to 5L, "VID00001.mov" to 10L, "VID00002.mov" to 20L), holds)
    }

    @Test
    fun `an event changed while the batch goes up is the one the server gets`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        val said = mutableListOf<String>()
        drop.onPut = { said += store.now.batch(a)!!.event }
        drop.onUpload = { Batches(store).edit(a, "whoop race", "2026-12-13") }
        assertEquals(UploadResult.Done(1), uploader.run())
        assertEquals(listOf("park", "whoop race"), said)                         // said ahead as it was then, and last as it is
        val o = Json.parseToJsonElement(String(drop.staged[a]!![Names.SIDECAR]!!)).jsonObject
        assertEquals(listOf("2026-12-13", "whoop race"), listOf("date", "session").map { o[it]!!.jsonPrimitive.content })
        assertEquals(drop.staged[a]!![Names.SIDECAR]!!.size.toLong(), drop.committed[a]!![Names.SIDECAR])
    }

    @Test
    fun `a drop with no room for the batch says so before a byte is sent`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10, "VID00002.mov" to 20)
        drop.failAt = { if (it == "declare $a VID00002.mov") DropException(507, "the drop is full") else null }
        assertEquals(UploadResult.Refused(507, "the drop is full"), uploader.run())
        assertFalse(drop.calls.any { it.startsWith("upload") }, drop.calls.toString())
        assertEquals(Stage.PENDING to false, store.now.batch(a)!!.let { it.stage to it.closed })
    }

    @Test
    fun `a file taken out before it is declared is neither declared nor missed`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10, "VID00002.mov" to 20)
        var first = true
        drop.onPut = { if (first) { first = false; Batches(store).remove(a, "VID00002.mov") } }      // while the server hears what the batch is called
        assertEquals(UploadResult.Done(1), uploader.run())
        assertFalse("declare $a VID00002.mov" in drop.calls, drop.calls.toString())
        assertEquals(setOf("VID00001.mov", Names.SIDECAR), drop.committed[a]!!.keys)
    }

    @Test
    fun `a file taken out as its batch's turn begins is not missed`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10, "VID00002.mov" to 20)
        var asked = 0
        // the run asks whether to stop between deciding what is left and looking at the files: the pilot's change lands there
        val r = uploader.run(stop = { if (asked++ == 0) Batches(store).remove(a, "VID00002.mov"); false })
        assertEquals(UploadResult.Done(1), r)
        assertFalse(drop.calls.any { "VID00002.mov" in it }, drop.calls.toString())
        assertEquals("put $a ${Names.SIDECAR}", drop.calls.first())               // named ahead all the same: it still holds a file
        assertEquals(setOf("VID00001.mov", Names.SIDECAR), drop.committed[a]!!.keys)
    }

    @Test
    fun `a batch that holds nothing as its turn begins and gains a file is named before that file is declared`() {
        paired()
        event("park")
        batch(a, "park", "VID00001.mov" to 10)
        var asked = 0
        val r = uploader.run(stop = {
            if (asked++ == 0) { collector.addLog("dump.bbl", null, ::log); Batches(store).remove(a, "VID00001.mov") }   // a log joins, the clip is taken out
            false
        })
        assertEquals(UploadResult.Done(1), r)
        val log = store.now.batch(a)!!.items.single().name
        assertEquals(listOf("put $a ${Names.SIDECAR}", "declare $a $log", "upload $a $log", "put $a ${Names.SIDECAR}", "commit $a"), drop.calls.filter { it != "batches" })
    }

    @Test
    fun `a batch that is no longer what was collected when its turn comes is not told to the server at all`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        batch(b, "home", "VID00002.mov" to 20, "VID00003.mov" to 30)
        drop.onUpload = { name -> if (name == "VID00001.mov") File(store.dir(b), "VID00003.mov").writeBytes(ByteArray(3)) }   // while the batch before it goes up
        val r = uploader.run()
        assertTrue(r is UploadResult.Broken && "VID00003.mov" in r.message, r.toString())
        assertEquals(Stage.COMMITTED, store.now.batch(a)!!.stage)
        assertFalse(drop.calls.any { b in it }, drop.calls.toString())           // not its name, not a file of it
    }

    @Test
    fun `a file gone from any pending batch, not only the oldest, stops the run before anything is sent`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        batch(b, "home", "VID00002.mov" to 20)
        File(store.dir(b), "VID00002.mov").delete()
        assertTrue(uploader.run() is UploadResult.Broken)
        assertEquals(emptyList(), drop.calls)
    }

    @Test
    fun `a batch the server does not know does not keep the others from hearing they are done`() {
        paired()
        batch(a, "park", "VID00001.mov" to 10)
        batch(b, "park", "VID00002.mov" to 10)
        batch(c, "park", "VID00003.mov" to 10)
        uploader.run()
        drop.statuses.remove(b)
        drop.statuses[a] = ServerStatus("done")
        drop.statuses[c] = ServerStatus("done")
        uploader.refresh()
        assertEquals(listOf(Stage.DONE, Stage.COMMITTED, Stage.DONE), listOf(a, b, c).map { store.now.batch(it)!!.stage })
    }

    @Test
    fun `pairing asks the server who this is and remembers it`() {
        val p = Pairing("https://x.example.org", "t".repeat(43))
        assertEquals("field phone", uploader.pair(p))
        assertEquals(Settings(url = p.url, token = p.token, device = "field phone"), store.now.settings)
        drop.failAt = { DropException(401, "this door takes a paired device's token") }
        val before = store.now
        val e = kotlin.runCatching { uploader.pair(Pairing("https://y.example.org", "u".repeat(43))) }.exceptionOrNull()
        assertTrue(e is DropException && e.status == 401)
        assertEquals(before, store.now)                                          // a code that does not work replaces nothing
    }
}
