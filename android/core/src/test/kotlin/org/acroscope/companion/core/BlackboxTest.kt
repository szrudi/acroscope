package org.acroscope.companion.core

import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.time.ZonedDateTime
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class BlackboxTest {
    private val dir: File = Files.createTempDirectory("bbl").toFile()
    private val log = "H Product:Blackbox flight data recorder by Nicholas Sherlock\nH Data version:2\n".toByteArray() + ByteArray(10_000) { (it % 250).toByte() }
    private val fc = FakeFc(log)
    private var time = 1_700_000_000_000L
    private val paused = mutableListOf<Long>()
    private val box = Blackbox(fc, { ZonedDateTime.parse("2026-12-12T08:45:00+01:00") }, pause = { paused += it; time += it }, now = { time.also { time += 600 } })   // every look at the clock is 0.6 s on

    @Test
    fun `the used part of the flash is saved under the name the aligner reads`() {
        val progress = mutableListOf<FlashProgress>()
        fc.temps = mutableListOf(44, 41, 43)
        val saved = box.download(dir, { progress += it })!!
        assertEquals("BTFL_BLACKBOX_LOG_OTTO_20261212_084500_BETAFPVG473_V2.bbl", saved.file.name)
        assertEquals(log.toList(), saved.file.readBytes().toList())
        assertEquals(listOf(saved.file.name), dir.list()!!.toList())             // no .part beside it
        // read a piece at a time, each where the last one ended, the last one only as long as what is left
        assertEquals(listOf("read@0+4096", "read@4096+4096", "read@8192+${log.size - 8192}"), fc.asked.filter { it.startsWith("read") })
        assertEquals(listOf(4096L, 8192L, log.size.toLong()), progress.map { it.done })
        assertTrue(progress.all { it.total == log.size.toLong() })
        // the temperature is asked about once a second, not with every piece, and the warmest is kept
        assertEquals(2, fc.asked.count { it == Msp.STATUS.toString() })
        assertEquals(listOf(44, 44, 41), progress.map { it.temp })
        assertEquals(44, saved.peakTemp)                                          // the warmest it was, not the last reading
        assertFalse(Msp.DATAFLASH_ERASE.toString() in fc.asked)                   // saving erases nothing
    }

    @Test
    fun `a quad without a name, and a firmware that tells no temperature`() {
        fc.craft = ""
        fc.spoil = { command, reply -> if (command == Msp.STATUS) Msp.frame(Msp.STATUS, ByteArray(11), '>') else reply }
        val saved = box.download(dir)!!
        assertEquals("BTFL_BLACKBOX_LOG_20261212_084500_BETAFPVG473_V2.bbl", saved.file.name)
        assertNull(saved.peakTemp)
    }

    @Test
    fun `an empty flash is nothing to save, and a board without one says so`() {
        fc.flash = ByteArray(0)
        assertNull(box.download(dir))
        assertTrue(dir.list().isNullOrEmpty())
        fc.present = false
        val e = assertFailsWith<IOException> { box.download(dir) }
        assertTrue("no flash" in e.message!!, e.message)
        assertEquals(Flash(present = false, ready = true, used = 0), box.flash())
    }

    @Test
    fun `a read that is not what was asked for ends the download and leaves no file`() {
        val spoils = listOf<(ByteArray) -> ByteArray>(
            { r -> Msp.frame(Msp.DATAFLASH_READ, Msp.le32(4096) + r.copyOfRange(12, r.size - 1), '>') },                    // from another address
            { r -> Msp.frame(Msp.DATAFLASH_READ, r.copyOfRange(8, 14) + byteArrayOf(1) + r.copyOfRange(15, r.size - 1), '>') },   // compressed
            { r -> Msp.frame(Msp.DATAFLASH_READ, r.copyOfRange(8, 12) + byteArrayOf(0, 0, 0), '>') },                         // nothing
            { r -> Msp.frame(Msp.DATAFLASH_READ, r.copyOfRange(8, r.size - 200), '>') },                                      // shorter than it says
            { _ -> Msp.frame(Msp.DATAFLASH_READ, ByteArray(3), '>') },
        )
        for ((i, spoil) in spoils.withIndex()) {
            var first = true
            fc.spoil = { command, reply -> if (command == Msp.DATAFLASH_READ && first) { first = false; spoil(reply) } else reply }
            val e = assertFailsWith<IOException>("spoil $i") { box.download(dir) }
            assertTrue("bad flash read at 0" in e.message!!, e.message)
            assertTrue(dir.list().isNullOrEmpty(), "spoil $i left ${dir.list()?.toList()}")
            assertFailsWith<IllegalStateException> { box.erase() }               // and the flash is not to be erased after that
        }
        assertFalse(Msp.DATAFLASH_ERASE.toString() in fc.asked)
    }

    @Test
    fun `what does not start like a log is not saved, and the flash stays`() {
        fc.flash = ByteArray(5000) { 7 }
        val e = assertFailsWith<IOException> { box.download(dir) }
        assertTrue("not a whole log" in e.message!! && "not erased" in e.message!!, e.message)
        assertTrue(dir.list().isNullOrEmpty())
        assertFailsWith<IllegalStateException> { box.erase() }
        assertEquals(5000, fc.flash.size)
    }

    @Test
    fun `stopping and a line gone quiet leave no file either`() {
        var pieces = 0
        assertEquals("stopped", assertFailsWith<IOException> { box.download(dir, stop = { pieces++ >= 2 }) }.message)
        assertTrue(dir.list().isNullOrEmpty())
        fc.spoil = { command, reply -> if (command == Msp.DATAFLASH_READ && Msp.u32(reply, 8) == 4096L) null else reply }   // unplugged after the first piece
        assertFailsWith<MspTimeout> { box.download(dir) }
        assertTrue(dir.list().isNullOrEmpty())
        assertFailsWith<IllegalStateException> { box.erase() }
    }

    @Test
    fun `the flash is erased only after a verified download, and once`() {
        val e = assertFailsWith<IllegalStateException> { box.erase() }
        assertTrue("saved and verified" in e.message!!, e.message)
        assertFalse(Msp.DATAFLASH_ERASE.toString() in fc.asked)
        box.download(dir)
        fc.busyPolls = 3
        box.erase()
        assertEquals(0, fc.flash.size)
        assertEquals(1, fc.asked.count { it == Msp.DATAFLASH_ERASE.toString() })
        assertEquals(List(4) { 1000L }, paused)                                   // asked again each second until it said ready and empty
        assertFailsWith<IllegalStateException> { box.erase() }                   // nothing saved since: nothing to erase
        assertNull(box.download(dir))                                            // and the flash is empty now
    }

    @Test
    fun `a controller that answers less than was asked is read on from where it stopped`() {
        fc.most = 1000
        assertEquals(log.toList(), box.download(dir)!!.file.readBytes().toList())
        assertEquals((0 until log.size step 1000).map { "read@$it" }, fc.asked.filter { it.startsWith("read") }.map { it.substringBefore('+') })
    }

    @Test
    fun `what came off longer than the flash said is not a whole log, and the flash is not to be erased`() {
        fc.says = log.size - 50L
        fc.more = 100                                                           // the last read answers past what was asked
        val e = assertFailsWith<IOException> { box.download(dir) }
        assertTrue("not a whole log" in e.message!!, e.message)
        assertTrue(dir.list().isNullOrEmpty())
        assertFailsWith<IllegalStateException> { box.erase() }
    }

    @Test
    fun `a save that failed takes back what an earlier one allowed`() {
        box.download(dir)!!.file.delete()
        fc.spoil = { command, reply -> if (command == Msp.DATAFLASH_READ) Msp.frame(command, ByteArray(3), '>') else reply }
        assertFailsWith<IOException> { box.download(dir) }
        assertFailsWith<IllegalStateException> { box.erase() }                   // the last word on this flash was "not saved"
        assertEquals(log.size, fc.flash.size)
    }

    /** Another connection to the same controller, as the app opens one after the screen was left. */
    private fun line() = Blackbox(fc, { ZonedDateTime.parse("2026-12-12T08:45:00+01:00") }, pause = { paused += it; time += it }, now = { time.also { time += 600 } })

    @Test
    fun `a new line may erase a flash that still holds the saved log, known by its size and its first and last piece`() {
        val mark = box.download(dir)!!.mark
        val again = line()
        assertFailsWith<IllegalStateException> { again.erase() }                // nothing is known on it yet
        fc.asked.clear()
        fc.more = 100                                                           // a reply carrying more than was asked is cut to that
        assertTrue(again.holds(mark))
        assertEquals(listOf(Msp.DATAFLASH_SUMMARY.toString(), "read@0+4096", "read@${log.size - 4096}+4096"), fc.asked)
        again.erase()
        assertEquals(0, fc.flash.size)
        assertFalse(line().holds(mark))                                          // erased: it holds the log no more
    }

    @Test
    fun `a flash written or erased since, or another quad's, is not the saved log and is not erased`() {
        val mark = box.download(dir)!!.mark
        fun differs(flash: ByteArray, why: String) {
            fc.flash = flash
            val again = line()
            assertFalse(again.holds(mark), why)
            assertFailsWith<IllegalStateException>(why) { again.erase() }
        }
        differs(log + ByteArray(300) { 7 }, "flown again: more log on it")
        differs(ByteArray(0), "erased in the Betaflight app")
        differs(log.copyOf().also { it[it.size - 1] = 9 }, "the same size, another end")
        differs(log.copyOf().also { it[100] = 9 }, "the same size, another start")
        fc.flash = log
        fc.ready = false
        assertFalse(line().holds(mark), "a flash still busy says nothing for sure")
        fc.ready = true
        fc.present = false
        assertFalse(line().holds(mark), "no flash at all")
        fc.present = true
        assertFalse(box.holds(LogMark(log.size + 1L, mark.ends)))              // a no takes back what the save allowed on its own line
        assertFailsWith<IllegalStateException> { box.erase() }
        box.download(dir)
        assertFalse(box.holds(LogMark(log.size.toLong(), "another")))         // also one found by reading
        assertFailsWith<IllegalStateException> { box.erase() }
        assertEquals(log.size, fc.flash.size)
    }

    @Test
    fun `a log shorter than a piece is compared whole, read on through short replies`() {
        fc.flash = log.copyOf(1500)
        val mark = box.download(dir)!!.mark
        fc.most = 400
        fc.asked.clear()
        assertTrue(line().holds(mark))
        assertEquals(listOf(0, 400, 800, 1200, 0, 400, 800, 1200).map { "read@$it" }, fc.asked.filter { it.startsWith("read") }.map { it.substringBefore('+') })
    }

    @Test
    fun `a flash that cannot be read back is not taken for the saved log`() {
        val mark = box.download(dir)!!.mark
        fc.spoil = { c, r -> if (c == Msp.DATAFLASH_READ) Msp.frame(c, Msp.le32(4096) + byteArrayOf(4, 0, 0, -1, -1, -1, -1), '>') else r }   // about another address
        val again = line()
        assertFailsWith<IOException> { again.holds(mark) }
        assertFailsWith<IllegalStateException> { again.erase() }
    }

    @Test
    fun `the erase is over when the flash says both ready and empty`() {
        box.download(dir)
        fc.halfDone = mutableListOf(true to 5000L, false to 0L)                  // answering again but not empty yet; empty but still busy
        box.erase()
        assertEquals(3, paused.size)
        assertEquals(0, fc.flash.size)
    }

    @Test
    fun `a controller that goes quiet while the chip erases is waited for`() {
        box.download(dir)
        fc.eraseAnswers = false                                                  // no answer to the erase itself
        fc.silentPolls = 2                                                       // nor to the first two questions after it
        fc.busyPolls = 1
        box.erase()
        assertEquals(0, fc.flash.size)
        assertEquals(4, paused.size)
        assertEquals(1, fc.asked.count { it == Msp.DATAFLASH_ERASE.toString() })   // asked once: no answer is not "not taken"
    }

    @Test
    fun `a controller that takes nothing over USB while the chip erases is waited for`() {
        box.download(dir)
        fc.busyWrites = 3                                                        // its USB stalls: the questions after the erase do not go out
        box.erase()
        assertEquals(0, fc.flash.size)
        assertEquals(4, paused.size)
    }

    @Test
    fun `a controller that is gone under the erase is not taken for erased`() {
        box.download(dir)
        fc.goneAfterErase = true
        assertFailsWith<SerialGone> { box.erase() }
        assertEquals(1, paused.size)                                             // at once, not after five minutes of asking
    }

    @Test
    fun `an erase the controller did not take is asked for again`() {
        box.download(dir)
        fc.busyBefore = 1                                                        // the erase's own question did not go out
        box.erase()
        assertEquals(0, fc.flash.size)
        assertEquals(1, fc.asked.count { it == Msp.DATAFLASH_ERASE.toString() })   // taken the second time
    }

    @Test
    fun `an erase the controller never takes fails at once`() {
        box.download(dir)
        fc.busyBefore = 3
        assertFailsWith<SerialBusy> { box.erase() }
        assertEquals(log.size, fc.flash.size)
        assertEquals(2, paused.size)                                             // between the tries, and no five minutes after them
    }

    private fun backOn(chip: ByteArray) = Blackbox(FakeFc().also { it.chip = chip }, { ZonedDateTime.parse("2026-12-12T08:45:00+01:00") })

    @Test
    fun `a flash that reads as erased all through where the log was is blank`() {
        val other = FakeFc().also { it.chip = ByteArray(0); it.most = 1000 }      // a new line, after the erase's own was lost; short replies
        val seen = mutableListOf<Long>()
        assertEquals(true, Blackbox(other, { ZonedDateTime.parse("2026-12-12T08:45:00+01:00") }).blank(10_000) { seen += it })
        assertEquals(10_000L, seen.last())
        assertEquals((0 until 10_000 step 1000).map { "read@$it+${minOf(4096, 10_000 - it)}" }, other.asked)   // every byte of it, no further
    }

    @Test
    fun `a flash that says it is empty with any of the old log still on the chip is not blank`() {
        val size = 3 * 4096 + 17
        for (at in listOf(0, 4096 + 5, size / 2, size - 1)) {                        // erased in no order and cut off: any part left
            val chip = ByteArray(size) { 0xFF.toByte() }.also { it[at] = 0x41 }
            assertEquals(false, backOn(chip).blank(size.toLong()), "left at $at")
        }
        assertEquals(true, backOn(ByteArray(size + 10) { if (it < size) 0xFF.toByte() else 0x41 }).blank(size.toLong()))   // past the log: not its
    }

    @Test
    fun `a flash that cannot be read back is not known to be blank`() {
        val other = FakeFc().also { it.chip = ByteArray(0); it.spoil = { c, r -> if (c == Msp.DATAFLASH_READ) Msp.frame(c, Msp.le32(0) + byteArrayOf(0, 0, 0), '>') else r } }   // a read that brings nothing
        assertEquals(null, Blackbox(other, { ZonedDateTime.parse("2026-12-12T08:45:00+01:00") }).blank(log.size.toLong()))
        val elsewhere = FakeFc().also { it.chip = ByteArray(0); it.spoil = { c, r -> if (c == Msp.DATAFLASH_READ) Msp.frame(c, Msp.le32(4096) + byteArrayOf(4, 0, 0, -1, -1, -1, -1), '>') else r } }
        assertEquals(null, Blackbox(elsewhere, { ZonedDateTime.parse("2026-12-12T08:45:00+01:00") }).blank(log.size.toLong()))   // a reply about another address
    }

    @Test
    fun `an erase that never ends is given up on after five minutes`() {
        box.download(dir)
        fc.eraseNeverEnds = true
        val start = time
        val e = assertFailsWith<IOException> { box.erase() }
        assertTrue("five minutes" in e.message!!, e.message)
        assertTrue(time - start in 300_000..310_000, (time - start).toString())
        assertEquals(log.size, fc.flash.size)
    }

    @Test
    fun `a read that carries more than it says is cut to what it says`() {
        fc.spoil = { command, reply -> if (command == Msp.DATAFLASH_READ) Msp.frame(command, reply.copyOfRange(8, reply.size - 1) + ByteArray(9) { 0x7f }, '>') else reply }
        assertEquals(log.toList(), box.download(dir)!!.file.readBytes().toList())
    }

    @Test
    fun `noise on the line does not spoil a download`() {
        fc.noise = "\r\n# garbage \$X".toByteArray()
        assertEquals(log.toList(), box.download(dir)!!.file.readBytes().toList())
    }
}
