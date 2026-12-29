package org.acroscope.companion.core

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.junit.AfterClass
import org.junit.Assume
import org.junit.BeforeClass
import java.io.File
import java.net.ServerSocket
import java.nio.file.Files
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/**
 * The client against the server it is for: a real `acroscope serve` child on a scratch data dir, a device paired
 * through its API, and what the client sent looked at on the server's disk. Needs the repo's Python
 * (`ACROSCOPE_PYTHON`, else `.venv/bin/python` at the repo's root); skipped where there is none. The test that takes
 * a batch through ingest needs ffprobe on the PATH too, as the server does wherever it runs: where there is none it
 * fails, in ingest's own words.
 */
class DropContractTest {
    companion object {
        private var server: Process? = null
        private lateinit var python: File
        private lateinit var env: Map<String, String>
        private lateinit var root: File
        private lateinit var url: String
        private lateinit var device: Pair<String, String>          // id, token
        private val http = OkHttpClient()
        private var n = 0
        const val QUOTA = 2_000_000L

        @BeforeClass
        @JvmStatic
        fun start() {
            val repo = File("../..").canonicalFile
            val named = System.getenv("ACROSCOPE_PYTHON")
            python = when {
                named == null -> File(repo, ".venv/bin/python")
                '/' in named -> File(named)
                else -> System.getenv("PATH").orEmpty().split(File.pathSeparator).map { File(it, named) }.firstOrNull { it.canExecute() } ?: File(named)
            }
            check(named == null || python.canExecute()) { "ACROSCOPE_PYTHON=$named is not a Python that can be run" }   // asked for: not skipped quietly
            Assume.assumeTrue("no Python to run the server with (set ACROSCOPE_PYTHON)", python.canExecute())
            root = Files.createTempDirectory("drop").toFile()
            File(root, "data/videos/2026-10-11-park").mkdirs()
            File(root, "data/videos/2026-10-11-park/2026-10-11_001.mp4").writeBytes(ByteArray(0))
            val port = ServerSocket(0).use { it.localPort }
            url = "http://127.0.0.1:$port"
            val pb = ProcessBuilder(python.path, "-m", "acroscope.cli", "serve", "--host", "127.0.0.1", "--port", port.toString(), "--no-warm")
                .redirectErrorStream(true).redirectOutput(File(root, "server.log"))
            env = mapOf("PYTHONPATH" to repo.path, "ACROSCOPE_URL" to "", "ACROSCOPE_DB" to File(root, "t.db").path,
                "ACROSCOPE_DATA" to File(root, "data").path, "ACROSCOPE_CACHE" to File(root, "cache").path,
                "ACROSCOPE_DROP_QUOTA" to QUOTA.toString(), "ACROSCOPE_DROP_MIN_FREE" to "0")
            pb.environment().putAll(env)
            server = pb.start()
            val up = (1..100).any {
                try { http.newCall(Request.Builder().url("$url/api/store").build()).execute().use { it.code == 200 } } catch (e: Exception) { Thread.sleep(100); false }
            }
            check(up) { "the server did not come up: " + File(root, "server.log").readText().takeLast(2000) }
            http.newCall(Request.Builder().url("$url/api/scan").post(ByteArray(0).toRequestBody(null)).build()).execute().close()   // the session folder into the database
            device = pair("contract phone")
        }

        @AfterClass
        @JvmStatic
        fun stop() {
            server?.destroy()
            server?.waitFor()
        }

        fun pair(name: String): Pair<String, String> =
            http.newCall(Request.Builder().url("$url/api/devices").post("""{"name": "$name"}""".toRequestBody(null)).build()).execute().use {
                val o = Json.parseToJsonElement(it.body.string()).jsonObject
                o["id"]!!.jsonPrimitive.content to o["token"]!!.jsonPrimitive.content
            }

        fun batch(): String = "20261212-0905%02d-ct%04d".format(n / 100, n++)

        /** The server's ingest of a batch, here and now, in a child of its own as the server runs it: what it said. */
        fun ingest(batch: String): String {
            val out = File(root, "ingest-$batch.log")
            val pb = ProcessBuilder(python.path, "-m", "acroscope.cli", "ingest", batch).redirectErrorStream(true).redirectOutput(out)
            pb.environment().putAll(env)
            val exit = pb.start().waitFor()
            return "exit $exit: " + out.readText().takeLast(2000)
        }
    }

    private val client get() = DropClient(Pairing(url, device.second), piece = 1000)
    private fun staged(batch: String, name: String) = File(root, "data/drop/${device.first}/$batch/files/$name")
    private fun bytes(n: Int, seed: Int = 1) = ByteArray(n) { ((it * 31 + seed) % 251).toByte() }
    private fun file(n: Int, seed: Int = 1) = File.createTempFile("clip", ".mov", root).apply { writeBytes(bytes(n, seed)) }

    @Test
    fun `the server says who this device is`() {
        assertEquals(Device(device.first, "contract phone", QUOTA, client.device().staged, 4L shl 30), client.device())
    }

    @Test
    fun `a file goes up in pieces and is the same on the server`() {
        val b = batch()
        val f = file(10_500)
        val progress = mutableListOf<Long>()
        client.upload(b, "VID00001.mov", f, progress = { progress += it })
        assertEquals(f.readBytes().toList(), staged(b, "VID00001.mov").readBytes().toList())
        assertEquals(0L, progress.first())
        assertEquals(10_500L, progress.last())
        assertEquals(progress.sorted(), progress)
        assertTrue((1000L..10_000L step 1000).all { it in progress }, progress.toString())     // a piece at a time
        client.upload(b, "VID00001.mov", f, progress = { progress += it })                     // again: nothing left to send
        assertEquals(10_500L, staged(b, "VID00001.mov").length())
    }

    @Test
    fun `an upload that stopped goes on from where the server has it`() {
        val b = batch()
        val f = file(8_000)
        // told once the server has three pieces: `stop` is asked more often than once a piece
        assertFailsWith<DropStopped> { client.upload(b, "VID00001.mov", f, stop = { staged(b, "VID00001.mov").length() >= 3000 }) }
        assertEquals(3000L, staged(b, "VID00001.mov").length())                               // three pieces went up before the stop
        val progress = mutableListOf<Long>()
        client.upload(b, "VID00001.mov", f, progress = { progress += it })
        assertEquals(3000L, progress.first())                                                 // asked the server, did not start over
        assertEquals(f.readBytes().toList(), staged(b, "VID00001.mov").readBytes().toList())
    }

    @Test
    fun `a run stopped in the middle of a piece ends stopped, and the next goes on from what the server has of it`() {
        val store = Store(Files.createTempDirectory("mid").toFile())
        store.update { it.copy(settings = it.settings.copy(url = url, token = device.second, device = "contract phone")) }
        val b = batch()
        val size = 600_000
        File(store.dir(b).apply { mkdirs() }, "VID00001.mov").writeBytes(bytes(size))
        store.update { it.copy(batches = it.batches + Batch(b, "park", "2026-12-12", "2026-12-12T09:05:07+01:00", listOf(Item("VID00001.mov", size.toLong(), Kind.CLIP, "2026-12-12T09:06:00+01:00")))) }
        val whole = DropClient(Pairing(url, device.second), piece = 1L shl 20, pause = { Thread.sleep(20) })   // the file is one piece
        val told = java.util.concurrent.atomic.AtomicBoolean()
        val first = Uploader(store) { whole }.run(progress = { if (it.done >= 200_000) told.set(true) }, stop = { told.get() })
        assertEquals(UploadResult.Stopped, first)
        assertEquals(Stage.PENDING to false, store.now.batch(b)!!.let { it.stage to it.closed })
        val end = System.currentTimeMillis() + 10_000                                         // what was on its way arrives
        while (staged(b, "VID00001.mov").length() < 100_000) {
            check(System.currentTimeMillis() < end) { "the server kept ${staged(b, "VID00001.mov").length()} bytes of the piece that was cut off" }
            Thread.sleep(20)
        }
        val seen = mutableListOf<Long>()
        assertEquals(UploadResult.Done(1), Uploader(store) { whole }.run(progress = { seen += it.done }))
        assertTrue(seen.first() in 100_000 until size, "the next run began at ${seen.first()}")   // not all of the piece went, and none of it again
        assertEquals(bytes(size).toList(), File(root, "data/inbox/$b/VID00001.mov").readBytes().toList())
    }

    @Test
    fun `another file under a name that is staged takes its place`() {
        val b = batch()
        client.upload(b, "VID00001.mov", file(3_000, seed = 1))
        val other = file(3_500, seed = 2)
        client.upload(b, "VID00001.mov", other)
        assertEquals(other.readBytes().toList(), staged(b, "VID00001.mov").readBytes().toList())
    }

    @Test
    fun `a file declared ahead holds its room, and goes up later from its first byte`() {
        val b = batch()
        val f = file(3_000)
        val before = client.device().staged
        client.declare(b, "VID00001.mov", f.length())
        assertEquals(0L, staged(b, "VID00001.mov").length())                                  // said to be coming, nothing of it here
        assertEquals(before + 3_000, client.device().staged)                                  // its room is kept from now on
        client.declare(b, "VID00001.mov", f.length())                                         // said again: the same file
        assertEquals(before + 3_000, client.device().staged)
        val progress = mutableListOf<Long>()
        client.upload(b, "VID00001.mov", f, progress = { progress += it })
        assertEquals(0L, progress.first())
        assertEquals(f.readBytes().toList(), staged(b, "VID00001.mov").readBytes().toList())
        client.declare(b, "VID00001.mov", f.length())                                         // and once it is up: nothing of it is lost
        assertEquals(f.readBytes().toList(), staged(b, "VID00001.mov").readBytes().toList())
    }

    @Test
    fun `a file declared with another length takes the place of the one declared`() {
        val b = batch()
        client.upload(b, "VID00001.mov", file(3_000, seed = 1))
        val before = client.device().staged
        client.declare(b, "VID00001.mov", 3_500)                                              // collected again, another file
        assertEquals(0L, staged(b, "VID00001.mov").length())
        assertEquals(before + 500, client.device().staged)
        val other = file(3_500, seed = 2)
        client.upload(b, "VID00001.mov", other)
        assertEquals(other.readBytes().toList(), staged(b, "VID00001.mov").readBytes().toList())
    }

    @Test
    fun `a file declared and never sent is left out by the commit`() {
        val b = batch()
        val clip = file(1_200)
        client.declare(b, "VID00001.mov", clip.length())
        client.declare(b, "VID00002.mov", 9_000)                                              // taken out of the batch on the phone meanwhile
        client.upload(b, "VID00001.mov", clip)
        assertEquals(ServerStatus("pending"), client.commit(b, mapOf("VID00001.mov" to clip.length())))
        assertEquals(listOf(".done", "VID00001.mov"), File(root, "data/inbox/$b").list()!!.sorted())
        assertFalse(File(root, "data/drop/${device.first}/$b").exists())                      // nothing of it is left staged
    }

    @Test
    fun `a run says what a batch is called and what it holds before it sends a byte of it`() {
        val store = Store(Files.createTempDirectory("ahead").toFile())
        store.update { it.copy(settings = it.settings.copy(url = url, token = device.second, device = "contract phone")) }
        val b = batch()
        val log = "BTFL_BLACKBOX_LOG_OTTO_20261212_084500_BETAFPVG473_V2.bbl"
        val sizes = mapOf(log to 700, "VID00001.mov" to 2_500, "VID00002.mov" to 1_500)
        val dir = store.dir(b).apply { mkdirs() }
        sizes.forEach { (name, n) -> File(dir, name).writeBytes(bytes(n, seed = n)) }
        store.update { s ->
            s.copy(batches = s.batches + Batch(b, "park", "2026-12-12", "2026-12-12T09:05:07+01:00",
                sizes.map { (name, n) -> Item(name, n.toLong(), if (Names.isLog(name)) Kind.LOG else Kind.CLIP, "2026-12-12T09:06:00+01:00") }))
        }
        val real = client
        var first: Triple<Map<String, Long>, Map<String, Long>, String>? = null               // at the first file: declared, here, the sidecar
        val watching = object : Drop by real {
            override fun upload(batch: String, name: String, file: File, progress: (Long) -> Unit, stop: () -> Boolean) {
                if (first == null) {
                    val declared = Json.parseToJsonElement(File(root, "data/drop/${device.first}/$b/lengths.json").readText()).jsonObject
                        .mapValues { it.value.jsonPrimitive.content.toLong() }
                    first = Triple(declared, sizes.keys.associateWith { staged(b, it).length() }, staged(b, "import.json").readText())
                    store.update { s -> s.copy(batches = s.batches.map { if (it.id == b) it.copy(event = "whoop race") else it }) }   // renamed while it goes up
                }
                real.upload(batch, name, file, progress, stop)
            }
        }
        assertEquals(UploadResult.Done(1), Uploader(store) { watching }.run())
        val (declared, here, sidecar) = first!!
        assertEquals(sizes.mapValues { it.value.toLong() }, declared - "import.json")          // every file, with its length
        assertEquals(sizes.keys.associateWith { 0L }, here)                                   // and not a byte of any
        assertEquals("park", Json.parseToJsonElement(sidecar).jsonObject["session"]!!.jsonPrimitive.content)
        assertEquals(sidecar.toByteArray().size.toLong(), declared["import.json"])
        val inbox = File(root, "data/inbox/$b")
        assertEquals((sizes.keys + "import.json" + ".done").sorted(), inbox.list()!!.sorted())
        sizes.forEach { (name, n) -> assertEquals(bytes(n, seed = n).toList(), File(inbox, name).readBytes().toList(), name) }
        assertEquals("whoop race", Json.parseToJsonElement(File(inbox, "import.json").readText()).jsonObject["session"]!!.jsonPrimitive.content)   // the last one counts
    }

    @Test
    fun `the sidecar is sent whole each time`() {
        val b = batch()
        client.put(b, "import.json", """{"date": "2026-12-12"}""".toByteArray())
        client.put(b, "import.json", """{"date": "2026-12-13"}""".toByteArray())               // the same length, another day
        assertEquals("""{"date": "2026-12-13"}""", staged(b, "import.json").readText())
    }

    @Test
    fun `a committed batch is in the inbox whole, and the device hears how it is doing`() {
        val b = batch()
        val clip = file(4_200)
        val log = File.createTempFile("log", ".bbl", root).apply { writeText("H Product:Blackbox flight data recorder by Nicholas Sherlock\n" + "x".repeat(700)) }
        val sidecar = Batch(b, "whoop race", "2026-12-12", "2026-12-12T09:05:07+01:00", tags = listOf("race-practice"), note = "windy").sidecar("contract phone").toByteArray()
        client.upload(b, "VID00001.mov", clip)
        client.upload(b, "BTFL_BLACKBOX_LOG_OTTO_20261212_084500_BETAFPVG473_V2.bbl", log)
        client.put(b, "import.json", sidecar)
        val manifest = mapOf("VID00001.mov" to clip.length(), "BTFL_BLACKBOX_LOG_OTTO_20261212_084500_BETAFPVG473_V2.bbl" to log.length(), "import.json" to sidecar.size.toLong())
        assertFalse(File(root, "data/inbox/$b").exists())
        val status = client.commit(b, manifest)
        assertEquals(ServerStatus("pending"), status)
        val inbox = File(root, "data/inbox/$b")
        assertEquals((manifest.keys + ".done").sorted(), inbox.list()!!.sorted())
        assertEquals(clip.readBytes().toList(), File(inbox, "VID00001.mov").readBytes().toList())
        val said = Json.parseToJsonElement(File(inbox, "import.json").readText()).jsonObject
        assertEquals(listOf("whoop race", "whoop race", "windy"), listOf("place", "session", "note").map { said[it]!!.jsonPrimitive.content })
        assertEquals(listOf("race-practice"), said["tags"]!!.jsonArray.map { it.jsonPrimitive.content })
        val done = Json.parseToJsonElement(File(inbox, ".done").readText()).jsonObject["files"]!!.jsonObject
        assertEquals(manifest, done.mapValues { it.value.jsonPrimitive.content.toLong() })
        assertEquals(status, client.commit(b, manifest))                                       // a lost answer asked for again
        assertEquals(ServerStatus("pending"), client.batches()[b])
        val conflict = assertFailsWith<DropException> { client.retry(b) }                      // nothing failed: nothing to try again
        assertEquals(409, conflict.status)
        val spent = assertFailsWith<DropException> { client.upload(b, "VID00002.mov", clip) }  // and the id is used
        assertEquals(409, spent.status)
        assertTrue("already handed in" in spent.message!!, spent.message)
    }

    @Test
    fun `a batch whose commit answer was lost is found handed in by the next run`() {
        val store = Store(Files.createTempDirectory("lost").toFile())
        store.update { it.copy(settings = it.settings.copy(url = url, token = device.second, device = "contract phone")) }
        val b = batch()
        val dir = store.dir(b).apply { mkdirs() }
        File(dir, "VID00001.mov").writeBytes(bytes(2_500))
        store.update { it.copy(batches = it.batches + Batch(b, "park", "2026-12-12", "2026-12-12T09:05:07+01:00", listOf(Item("VID00001.mov", 2_500, Kind.CLIP, "2026-12-12T09:06:00+01:00")))) }
        val real = client
        val lossy = object : Drop by real {
            override fun commit(batch: String, files: Map<String, Long>): ServerStatus { real.commit(batch, files); throw java.io.IOException("connection reset") }
        }
        assertEquals(UploadResult.Unreachable("connection reset"), Uploader(store) { lossy }.run())
        assertTrue(File(root, "data/inbox/$b").exists())                                       // the server has it
        assertEquals(Stage.PENDING, store.now.batch(b)!!.stage)                                // the phone does not know
        val again = Uploader(store) { real }.run()
        assertEquals(Stage.COMMITTED, store.now.batch(b)!!.stage, again.toString())
    }

    @Test
    fun `the server says which clips it has and which are on their way, whichever device sent them`() {
        val b = batch()
        val clip = file(4_321, seed = 9)                                                      // no other test sends these bytes
        val mine = Fingerprint.of(clip.length()) { clip.inputStream() }
        val never = "0".repeat(64)
        val laptop = DropClient(Pairing(url, pair("contract laptop").second))
        assertEquals(Known(emptySet(), emptySet()), laptop.known(listOf(mine, never)))
        client.upload(b, "VID00001.mov", clip)
        assertEquals(Known(emptySet(), setOf(mine)), laptop.known(listOf(never, mine)))       // staged whole, by another device
        client.commit(b, mapOf("VID00001.mov" to clip.length()))
        assertEquals(Known(emptySet(), setOf(mine)), laptop.known(listOf(never, mine)))       // handed in, ingest not done with it
        val said = ingest(b)                                 // no movie in it: set aside as unreadable, and the batch is done
        assertEquals(Known(setOf(mine), emptySet()), laptop.known(listOf(never, mine)), said)
        assertEquals(Known(setOf(mine), emptySet()), client.known(listOf(mine)), said)
    }

    @Test
    fun `the places and the tags to offer come from the server's sessions`() {
        assertEquals(Labels(listOf("park")), client.labels())                                  // no place yet: what the session is called
        fun post(path: String, body: String) = http.newCall(Request.Builder().url("$url$path").post(body.toRequestBody(null)).build()).execute().use { assertEquals(200, it.code, it.body.string()) }
        post("/api/places", """{"name": "sports hall"}""")
        post("/api/session/2026-10-11-park/describe", """{"place": "City Park", "tags": ["race-practice"]}""")
        try {
            assertEquals(Labels(listOf("City Park", "sports hall"), listOf("race-practice")), client.labels())   // its place now, and not its name too
        } finally {
            post("/api/session/2026-10-11-park/describe", """{"place": null, "tags": []}""")
            listOf("City%20Park", "sports%20hall").forEach { http.newCall(Request.Builder().url("$url/api/places/$it").delete().build()).execute().close() }
        }
        assertEquals(Labels(listOf("park")), client.labels())
    }

    @Test
    fun `what the server refuses is said with its status and its words`() {
        val gone = pair("revoked phone")
        http.newCall(Request.Builder().url("$url/api/devices/${gone.first}").delete().build()).execute().close()
        for (token in listOf(gone.second, "x".repeat(43))) {
            val e = assertFailsWith<DropException> { DropClient(Pairing(url, token)).device() }
            assertEquals(401, e.status)
            assertTrue("token" in e.message!!, e.message)
        }
        val big = assertFailsWith<DropException> { client.upload(batch(), "VID00001.mov", file((QUOTA + 1).toInt())) }
        assertEquals(507, big.status)
        assertTrue("full" in big.message!!, big.message)
        assertEquals(400, assertFailsWith<DropException> { client.upload(batch(), "notes.txt", file(10)) }.status)
        assertEquals(400, assertFailsWith<DropException> { client.upload("b1", "VID00001.mov", file(10)) }.status)
        assertEquals(404, assertFailsWith<DropException> { client.commit(batch(), mapOf("VID00001.mov" to 10L)) }.status)
        assertEquals(404, assertFailsWith<DropException> { client.retry(batch()) }.status)
    }

    @Test
    fun `a name with a space or a hash goes up under that name`() {
        val b = batch()
        val f = file(1_200)
        client.upload(b, "dump #2 (old).bbl", f)
        assertEquals(1_200L, staged(b, "dump #2 (old).bbl").length())
        client.put(b, "dump #2 (old).bbl", "H Product:Blackbox".toByteArray())
        assertEquals("H Product:Blackbox", staged(b, "dump #2 (old).bbl").readText())
    }
}
