package org.acroscope.companion.core

import java.io.File
import java.nio.file.Files
import java.time.ZonedDateTime
import java.util.concurrent.CountDownLatch
import kotlin.concurrent.thread
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class ActivityLogTest {
    private val root: File = Files.createTempDirectory("log").toFile()
    private val file = File(root, "state/activity.log")
    private var now = ZonedDateTime.parse("2026-12-12T09:05:07+01:00")
    private val token = "s3cr3t-T0ken_" + "k".repeat(30)
    private var settings = Settings(url = "https://drop.example.org", token = token, device = "field phone")
    private fun log(limit: Int = ActivityLog.LIMIT, at: File? = file) = ActivityLog(at, { now }, { settings }, limit)

    /** The one line said, without its time. */
    private fun said(what: String): String = log(at = null).also { it.say(what) }.lines.value.single().substring(20)

    @Test
    fun `a line says when and what, the newest last`() {
        val log = log()
        assertEquals(emptyList(), log.lines.value)
        log.say("card COBRA: 3 new clips, 1.2 GB")
        now = now.plusSeconds(65)
        log.say("collected VID00001.mov (412 MB)")
        assertEquals(listOf("2026-12-12 09:05:07 card COBRA: 3 new clips, 1.2 GB", "2026-12-12 09:06:12 collected VID00001.mov (412 MB)"), log.lines.value)
    }

    @Test
    fun `what was said is there again when the app is started again, and goes on after it`() {
        log().also { it.say("collect started"); it.say("collect ended: 3 clips collected") }
        val again = log()
        assertEquals(listOf("collect started", "collect ended: 3 clips collected"), again.lines.value.map { it.substring(20) })
        again.say("upload run: 1 batch waits")
        assertEquals(3, log().lines.value.size)
        assertEquals(3, file.readLines().size)                                  // a line of the file each
    }

    @Test
    fun `it is bounded, the oldest lines go, in the file too`() {
        val log = log(limit = 2000)
        repeat(200) { log.say("line $it " + "x".repeat(30)) }
        val kept = log.lines.value
        assertTrue(kept.sumOf { it.length + 1 } <= 2000, "${kept.sumOf { it.length + 1 }}")
        val numbers = kept.map { it.substringAfter("line ").substringBefore(' ').toInt() }
        assertEquals((numbers.first()..199).toList(), numbers)                  // the newest, none missing among them
        assertTrue(kept.size >= 20, "${kept.size}")                             // and not all but one: most of the room is used
        assertTrue(file.length() <= 2000, "${file.length()}")
        assertEquals(kept, file.readLines())
        assertEquals(kept, log(limit = 2000).lines.value)
    }

    @Test
    fun `a file longer than the bound is cut when it is read, and on the disk at the next line`() {
        file.parentFile.mkdirs()
        file.writeText((0 until 100).joinToString("") { "2026-12-12 09:05:07 old line $it\n" })
        val log = log(limit = 1000)
        assertTrue(log.lines.value.sumOf { it.length + 1 } <= 1000)
        assertTrue(log.lines.value.last().endsWith("old line 99"))
        log.say("a new one")
        assertTrue(file.length() <= 1000, "${file.length()}")
        assertTrue(file.readLines().last().endsWith("a new one"))
    }

    @Test
    fun `a line is one line, and not endless`() {
        assertEquals("log saved (5.2 MB); 3 clips collected; the card was freed", said("log saved (5.2 MB)\n3 clips collected\r\n   the card was freed\n"))
        val long = said("x".repeat(5000))
        assertEquals(ActivityLog.LINE, long.length)
        assertTrue(long.endsWith("…"))
        val log = log()
        log.say("one\ntwo")
        assertEquals(1, file.readLines().size)
    }

    @Test
    fun `saying nothing says nothing`() {
        val log = log()
        log.say("")
        log.say("  \n ")
        assertEquals(emptyList(), log.lines.value)
    }

    @Test
    fun `the token is never in it, nor a pairing code`() {
        val code = "acroscope://pair?url=https%3A%2F%2Fdrop.example.org&token=$token"
        val log = log()
        log.say("pairing with $code failed")
        log.say("the server said: no device has the token $token.")
        log.say("GET /drop/batches?token=$token&x=1 was refused")
        log.say("Authorization: Bearer $token")
        // a token that is not the paired one (a code for another server, one since replaced) goes by where it stands
        val other = "A1b2C3d4-".repeat(5)
        log.say("acroscope://pair?token=$other&url=https%3A%2F%2Fother.example.org")
        log.say("the link said token=$other, and then Bearer $other")
        val all = log.lines.value.joinToString("\n")
        for (secret in listOf(token, other, "url=https", "%3A%2F%2F")) {
            assertFalse(secret in all, "$secret in:\n$all")
            assertFalse(secret in file.readText(), "$secret in the file")
        }
        assertEquals("pairing with acroscope://pair?… failed", log.lines.value[0].substring(20))
        assertEquals("the server said: no device has the token ….", log.lines.value[1].substring(20))
        assertEquals("GET /drop/batches?token=…&x=1 was refused", log.lines.value[2].substring(20))
    }

    @Test
    fun `of the server's address only its host name`() {
        // as the JDK and Android say a connection that failed
        assertEquals("the server could not be reached (Failed to connect to drop.example.org)", said("the server could not be reached (Failed to connect to drop.example.org/203.0.113.7:443)"))
        assertEquals("failed to connect to drop.example.org from … after 15000ms: isConnected failed: ECONNREFUSED (Connection refused)",
            said("failed to connect to drop.example.org/2001:db8::7 (port 443) from /10.0.0.6 (port 41234) after 15000ms: isConnected failed: ECONNREFUSED (Connection refused)"))
        assertEquals("failed to connect to drop.example.org from …", said("failed to connect to drop.example.org/2001:db8:0:0:0:0:0:7 (port 443) from /fe80::1c2d:3eff:fe4f:5a6b%wlan0 (port 41234)"))
        assertEquals("unexpected end of stream on drop.example.org", said("unexpected end of stream on https://drop.example.org:8443/drop/files/abc?offset=12#x"))
        assertEquals("connect timed out: drop.example.org", said("connect timed out: drop.example.org:443"))
        assertEquals("drop.example.org: not resolved yet", said("drop.example.org/<unresolved>:443: not resolved yet"))
        assertEquals("no route to … (EHOSTUNREACH)", said("no route to /203.0.113.7:443 (EHOSTUNREACH)"))
        assertEquals("no route to … (EHOSTUNREACH)", said("no route to [2001:db8::7]:443 (EHOSTUNREACH)"))
        // a host by its name alone is what may be said
        val named = "Unable to resolve host \"drop.example.org\": No address associated with hostname"
        assertEquals(named, said(named))
        // another server's address is no more this log's to tell
        assertEquals("the proxy sent us to login.example.net", said("the proxy sent us to http://login.example.net/auth?next=%2Fdrop"))
    }

    @Test
    fun `times, sizes, versions and file names are not taken for addresses`() {
        for (plain in listOf("up at 14:03:07, 1.2 GB of VID00012.mov", "version 0.3.20-debug on Android 17 (API 37)", "collected BTFL_BLACKBOX_LOG_OTTO_20261225_140307_STM32F411.bbl (5.2 MB)",
            "batch 20261225-140230-k3x9aq: 4 files, 1.2 GB", "the look at the server: done: 3 clips, 1 log; the phone's copy is deleted", "try 2, the screen away: 10 of 12 files up", "ratio 16:9, 1:23.4 into the clip"))
            assertEquals(plain, said(plain))
    }

    @Test
    fun `a server paired by its address at home is named by that address, and no other`() {
        settings = Settings(url = "http://192.168.1.5:8070", token = token)
        assertEquals("failed to connect to 192.168.1.5 from … after 15000ms", said("failed to connect to /192.168.1.5 (port 8070) from /192.168.1.77 (port 40000) after 15000ms"))
        assertEquals("unexpected end of stream on 192.168.1.5", said("unexpected end of stream on http://192.168.1.5:8070/drop/files"))
    }

    @Test
    fun `a log that cannot be written is kept while the app runs, and nothing fails over it`() {
        val inTheWay = File(root, "plain").also { it.writeText("a file where the folder should be") }
        val log = log(at = File(inTheWay, "activity.log"))
        log.say("collect started")
        log.say("collect ended")
        assertEquals(2, log.lines.value.size)
        val unreadable = File(root, "dir.log").also { it.mkdirs() }             // a folder by the log's name
        assertEquals(emptyList(), log(at = unreadable).lines.value)
        log(at = unreadable).say("still nothing fails")
    }

    @Test
    fun `a line the app died in the middle of does not swallow the next one`() {
        file.parentFile.mkdirs()
        file.writeText("2026-12-12 09:05:07 collect started\n2026-12-12 09:05:09 collected VID0")
        val log = log()
        log.say("the screen is there")
        assertEquals(listOf("collect started", "collected VID0", "the screen is there"), file.readLines().map { it.substring(20) })
        assertEquals(file.readLines(), log.lines.value)
    }

    @Test
    fun `said from many threads at once, every line is there whole`() {
        val log = log()
        val go = CountDownLatch(1)
        val threads = (0 until 8).map { t -> thread { go.await(); repeat(50) { log.say("thread $t line $it") } } }
        go.countDown()
        threads.forEach { it.join() }
        val want = (0 until 8).flatMap { t -> (0 until 50).map { "thread $t line $it" } }.toSet()
        assertEquals(want, log.lines.value.map { it.substring(20) }.toSet())
        assertEquals(400, log.lines.value.size)
        assertEquals(want, file.readLines().map { it.substring(20) }.toSet())
        for (t in 0 until 8) assertEquals((0 until 50).toList(), log.lines.value.map { it.substring(20) }.filter { it.startsWith("thread $t ") }.map { it.substringAfterLast(' ').toInt() })
    }

    @Test
    fun `what is handed on is what the app is, then the lines as they are`() {
        val log = log()
        log.say("collect started")
        log.say("collect ended: 3 clips collected")
        assertEquals("acroscope companion 0.3.20\n2026-12-12 09:05:07 collect started\n2026-12-12 09:05:07 collect ended: 3 clips collected\n", log.text("acroscope companion 0.3.20"))
        assertEquals("acroscope companion 0.3.20\n(nothing yet)\n", log(at = null).text("acroscope companion 0.3.20"))
    }

    @Test
    fun `why the phone stopped a job is said in words, with its number`() {
        assertEquals("the phone's state: Doze, battery saver or memory (4)", Stops.say(4))
        assertEquals("the network it waited for is gone (7)", Stops.say(7))
        assertEquals("it ran out of the time a job gets (3)", Stops.say(3))
        assertEquals("the app's share of background time is used up (10)", Stops.say(10))
        assertEquals("the app may not run in the background (11)", Stops.say(11))
        assertEquals("the pilot stopped it (13)", Stops.say(13))
        assertEquals("the app asked for it again or took it back (1)", Stops.say(1))
        assertEquals("the day's time for jobs in the foreground is used up, by the phone's count (-128)", Stops.say(-128))   // its count, which can be wrong
        assertEquals("no reason given (-512)", Stops.say(-512))
        assertEquals("reason 99", Stops.say(99))
    }
}
