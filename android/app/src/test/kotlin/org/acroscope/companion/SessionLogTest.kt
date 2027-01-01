package org.acroscope.companion

import kotlinx.coroutines.joinAll
import kotlinx.coroutines.runBlocking
import org.acroscope.companion.core.FakeFc
import org.acroscope.companion.core.Pairing
import org.acroscope.companion.core.ServerStatus
import org.acroscope.companion.core.Stage
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import java.io.IOException
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/** What the activity log holds of what the pilot and the app did, with a card, a quad and a server that are stand-ins. */
@RunWith(RobolectricTestRunner::class)
class SessionLogTest {
    private val w = World()
    private val s get() = w.session

    /** The lines said so far, without their times; taken, so the next look has what came after. */
    private var read = 0
    private fun said(): List<String> = w.graph.log.lines.value.let { all -> all.drop(read).map { it.substring(20) }.also { read = all.size } }
    private fun look() = runBlocking { joinAll(s.lookAtCard(), s.lookAtQuad()) }
    private fun asked() = runBlocking { s.askServer().join() }
    private fun log(n: Int = 5000) = FakeFc("H Product:Blackbox flight data recorder\n".toByteArray() + ByteArray(n) { 3 })

    @Test
    fun `a card is said when it is seen, when it is another than it was, and when it is gone, not at every look`() {
        look()
        assertEquals(emptyList(), said())                                       // none at the start: no news
        w.locked()
        look()
        assertEquals(listOf("card COBRA: not allowed yet"), said())
        w.card(FakeFile("VID00001.mov", movie(100)), FakeFile("VID00002.mov", movie(200)), writable = true)
        look()
        look()
        assertEquals(listOf("card COBRA: 2 new clips (452 B), 0 collected before, 0 the server has (0 B), changes allowed"), said())
        w.cards.now = CardState.None
        look()
        look()
        assertEquals(listOf("the card is gone"), said())
    }

    @Test
    fun `a quad is said when it is seen, with what its flash holds, once`() {
        w.quads.now = QuadState.NeedsPermission("OTTO") {}
        look()
        assertEquals(listOf("quad OTTO: not allowed yet"), said())
        w.quads.fc = log()
        w.quads.now = QuadState.Ready("OTTO")
        look()
        s.feel()
        s.feel()
        look()                                                                  // looked at again, as it is at every plug and every return to the app
        assertEquals(listOf("quad OTTO: ready", "the quad's flash holds 5.0 kB of log"), said())
        w.quads.now = QuadState.None
        look()
        assertEquals(listOf("the quad is gone"), said())
        w.quads.now = QuadState.Ready("OTTO")
        look()
        s.feel()
        assertEquals(listOf("quad OTTO: ready", "the quad's flash holds 5.0 kB of log"), said())   // said again for the quad that came back, as full as it was
        w.quads.fc!!.flash = ByteArray(0)
        s.feel()
        assertEquals(listOf("the quad's flash is empty"), said())
    }

    @Test
    fun `a collect says what it started on, the log saved and verified, each clip, and what came of it`() {
        w.quads.fc = log()
        w.quads.now = QuadState.Ready("OTTO")
        w.card(FakeFile("VID00001.mov", movie(100)))
        look()
        said()
        s.collectNow(TREE) { false }
        val lines = said()
        val id = w.store.now.batches.single().id
        val saved = w.store.now.batches.single().items.first { it.name.endsWith(".bbl") }
        assertEquals("collect started: the quad's log and the card's clips", lines[0])
        assertEquals("log kept: ${saved.name} (5.0 kB) in batch $id", lines[1])
        assertEquals("log saved off OTTO and verified: as long as its flash said (5.0 kB), and it starts like a log", lines[2])
        assertTrue("quad OTTO: its log is saved, the erase is on offer" in lines, lines.toString())
        assertTrue("collected VID00001.mov (176 B) into batch $id" in lines, lines.toString())
        assertTrue(lines.any { it.startsWith("collect ended: log saved (5.0 kB)") && it.endsWith("; 1 clip collected") }, lines.toString())
    }

    @Test
    fun `a collect that went wrong says so`() {
        w.card(FakeFile("VID00001.mov", movie(100)))
        look()
        w.cards.files = listOf(object : org.acroscope.companion.core.CardFile by FakeFile("VID00001.mov", movie(100)) {
            override fun open() = throw IOException("card removed")
        })
        said()
        s.collectNow(TREE) { false }
        assertEquals(listOf("collect started: the card's clips", "not collected: VID00001.mov: card removed", "collect ended, not all of it well: VID00001.mov: card removed; 0 clips collected"), said())
        s.collectNow(null) { false }
        assertEquals(listOf("collect started: nothing is there", "collect ended: nothing to collect"), said())
    }

    @Test
    fun `an erase says that it began, on which saved log, and how it ended`() {
        w.quads.fc = log()
        w.quads.now = QuadState.Ready("OTTO")
        look()
        s.collectNow(null) { false }
        val saved = w.store.now.batches.single().items.single().name
        said()
        runBlocking { s.eraseQuad().join() }
        assertEquals(listOf("erasing the quad's flash, its saved log is $saved", "erase ended: the quad's flash is erased", "quad OTTO: ready"), said())
        runBlocking { s.eraseQuad().join() }                                    // nothing to stand on any more
        assertEquals(listOf("erase: nothing was erased: the quad or its saved log went first"), said())
    }

    @Test
    fun `a free says who asked for it, each clip that went, and what came of it`() {
        w.paired()
        val up = FakeFile("VID00001.mov", movie(100))
        val stuck = FakeFile("VID00002.mov", movie(200)).also { it.refuse = true }
        w.card(up, stuck, writable = true)
        s.collectNow(TREE) { false }
        val id = w.store.now.batches.single().id
        w.store.updateBatch(id) { it.copy(stage = Stage.DONE, server = ServerStatus("done")) }
        look()
        said()
        runBlocking { s.freeCard(s.card.value as CardView.Open).join() }
        assertEquals(listOf("freeing the card, on the pilot's yes: 2 clips the server has (452 B)", "deleted from the card: VID00001.mov (176 B)",
            "not deleted from the card: VID00002.mov: the card would not let it go",
            "freeing the card ended: deleted 1 clip (176 B) from the card; not deleted: VID00002.mov: the card would not let it go",
            "card COBRA: 0 new clips (0 B), 1 collected before, 1 the server has (276 B), changes allowed"), said())
    }

    @Test
    fun `what the pilot switches and changes is said, a batch by its id`() {
        w.paired()
        w.store.update { it.copy(settings = it.settings.copy(event = "the hidden meadow")) }
        w.card(FakeFile("VID00001.mov", movie(100)), FakeFile("VID00002.mov", movie(200)))
        s.collectNow(TREE) { false }
        val id = w.store.now.batches.single().id
        look()
        said()
        s.setAuto(true)
        s.setAuto(false)
        s.setAutoErase(true)
        s.setAutoFree(true)
        assertEquals(listOf("upload by itself switched on", "upload by itself switched off", "erase the quad by itself switched on", "free the card by itself switched on"), said())
        assertTrue(s.edit(id, "another meadow", "2026-12-01", listOf("secret-tag"), "a private note"))
        assertTrue(s.remove(id, "VID00001.mov"))
        s.remove(id, "VID00009.mov")                                            // not in it: nothing happened, nothing said
        assertTrue(s.discard(id))
        look()
        val lines = said()
        assertEquals(listOf("batch $id: its place, date, tags or note changed", "batch $id: VID00001.mov taken out by the pilot", "batch $id: discarded by the pilot"), lines.filter { it.startsWith("batch ") })
        s.discard(id)                                                           // gone already
        look()
        assertEquals(emptyList(), said())
        val all = w.graph.log.lines.value.joinToString("\n")
        for (never in listOf("meadow", "secret-tag", "private note")) assertFalse(never in all, "$never in:\n$all")
    }

    @Test
    fun `a pairing that failed says why, one that took says the server's host name, and neither the code`() {
        runBlocking { s.pair("acroscope://pair?url=http%3A%2F%2Fdrop.example.org&token=" + "x".repeat(43)).join() }
        assertEquals(listOf("pairing failed: the server's address must be https"), said())
        w.refused(401, "this door takes a paired device's token")
        runBlocking { s.pair(CODE).join() }
        assertEquals(listOf("pairing failed: the server does not take this code: it was revoked, or it is another server's"), said())
        w.drop.fail = IOException("Unable to resolve host \"drop.example.org\": No address associated with hostname")
        runBlocking { s.pair(CODE).join() }
        assertEquals(listOf("pairing failed: the server did not answer: Unable to resolve host \"drop.example.org\": No address associated with hostname"), said())
        w.drop.fail = null
        runBlocking { s.pair(CODE).join() }
        assertEquals(listOf("paired with drop.example.org"), said())
        val all = w.graph.log.lines.value.joinToString("\n")
        assertFalse(Pairing.parse(CODE).token in all)
        assertFalse("acroscope://" in all)
    }

    @Test
    fun `a server that cannot be asked is said once, and once more when it answers again`() {
        w.paired()
        w.card(FakeFile("VID00001.mov", movie(100)))
        s.collectNow(TREE) { false }
        s.uploadNow { false }                                                   // a batch with the server: there is something to ask about
        look()
        said()
        asked()
        assertEquals(emptyList(), said())                                       // it answers, as it did: no news
        w.drop.fail = IOException("timeout")
        asked()
        asked()
        assertEquals(listOf("the server could not be asked: timeout"), said())
        w.drop.fail = null
        asked()
        asked()
        assertEquals(listOf("the server answers again"), said())
        w.drop.fail = IOException("timeout")
        asked()
        assertEquals(listOf("the server could not be asked: timeout"), said())
        w.store.update { it.copy(batches = emptyList()) }                       // nothing left to ask it about
        w.drop.fail = null
        asked()
        assertEquals(emptyList(), said().filter { "server" in it })             // it was not asked: nothing is known of it
    }

    @Test
    fun `the screen being there and being left are said as they change`() {
        runBlocking { s.watch(false).join() }
        assertEquals(emptyList(), said())
        runBlocking { s.watch(true).cancel(); s.watch(true).cancel(); s.watch(false).join() }
        assertEquals(listOf("the screen is there", "the screen was left"), said())
    }

    @Test
    fun `that the phone lets the app run in the background is said when it changes`() {
        s.lookAtBackground()
        assertEquals(emptyList(), said())                                       // it does not, as on a new phone: no news
        w.background = true
        s.lookAtBackground()
        s.lookAtBackground()
        assertEquals(listOf("the phone lets the app run in the background (battery use: unrestricted)"), said())
        assertTrue(s.background.value)
        w.background = false
        s.lookAtBackground()
        assertEquals(listOf("the phone no longer lets the app run in the background"), said())
        assertFalse(s.background.value)
    }

    @Test
    fun `the log as text names the app's version and the phone before its lines`() {
        s.setAutoErase(true)
        val lines = s.logText().trimEnd().lines()
        assertTrue(Regex("acroscope companion ${Regex.escape(BuildConfig.VERSION_NAME)} on Android \\S+ \\(API \\d+\\), .+; times are the phone's, UTC([+-]\\d\\d:\\d\\d)?").matches(lines[0]), lines[0])
        assertEquals(w.graph.log.lines.value, lines.drop(1))
    }
}
