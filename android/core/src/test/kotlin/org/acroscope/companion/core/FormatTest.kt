package org.acroscope.companion.core

import kotlin.test.Test
import kotlin.test.assertEquals

class FormatTest {
    @Test
    fun `sizes as a person reads them`() {
        assertEquals(listOf("0 B", "999 B", "1.0 kB", "1.5 MB", "550 MB", "999 MB", "1.0 GB", "5.3 GB", "128 GB"),
            listOf(0L, 999L, 1_000L, 1_500_000L, 550_000_000L, 999_400_000L, 999_500_000L, 5_300_000_000L, 128_000_000_000L).map(Format::bytes))
    }

    @Test
    fun `a batch in a line`() {
        val items = listOf(Item("VID00001.mov", 500_000_000, Kind.CLIP, ""), Item("VID00002.mov", 600_000_000, Kind.CLIP, "", unfinalised = true), Item("x.bbl", 14_000_000, Kind.LOG, ""))
        assertEquals("2 clips, 1 log, 1.1 GB", Format.contents(items))
        assertEquals("1 clip, 500 MB", Format.contents(items.take(1)))
        assertEquals("1 log, 14 MB", Format.contents(items.takeLast(1)))
        assertEquals("nothing yet", Format.contents(emptyList()))
    }

    @Test
    fun `what the server says about a batch`() {
        assertEquals("handed in, waiting its turn", Format.status(ServerStatus("pending")))
        assertEquals("being ingested", Format.status(ServerStatus("running")))
        assertEquals("done: 2 clips, 1 log in 2026-12-12-whoop-race", Format.status(ServerStatus("done", "2026-12-12-whoop-race", null, listOf("a", "b"), listOf("x.bbl"))))
        assertEquals("done: 2 clips, 1 log", Format.status(ServerStatus("done", "2026-12-12-whoop-race", null, listOf("a", "b"), listOf("x.bbl")), "2026-12-12-whoop-race"))   // filed where the app shows it: not said twice
        assertEquals("done: 1 clip in 2026-12-13-whoop-race", Format.status(ServerStatus("done", "2026-12-13-whoop-race", null, listOf("a")), "2026-12-12-whoop-race"))
        assertEquals("done", Format.status(ServerStatus("done")))
        // a session with a place is said by its day and its place, as the app says the batch: not twice, whatever the case
        val placed = ServerStatus("done", "2026-12-12-s0123456789", null, listOf("a"), place = "Whoop Race")
        assertEquals("done: 1 clip", Format.status(placed, "2026-12-12 · whoop race"))
        assertEquals("done: 1 clip in 2026-12-12 · Whoop Race", Format.status(placed, "2026-12-12 · park"))
        assertEquals("done: 1 clip", Format.status(placed.copy(session = "2026-12-12-whoop-race"), "2026-12-12 · whoop race"))   // the day's session by that name, joined
        assertEquals("done: 1 clip in 2026-12-13", Format.status(ServerStatus("done", "2026-12-13-s0123456789", null, listOf("a")), "2026-12-12 · park"))   // an id is no name
        // a server from before places files it under the key its name makes: that is where the app shows it too
        val old = ServerStatus("done", "2026-12-12-whoop-race", null, listOf("a"))
        assertEquals("done: 1 clip", Format.status(old, "2026-12-12 · whoop race", "2026-12-12-whoop-race"))
        assertEquals("done: 1 clip in 2026-12-12-park", Format.status(old.copy(session = "2026-12-12-park"), "2026-12-12 · whoop race", "2026-12-12-whoop-race"))
        assertEquals("done: 1 clip in 2026-12-12 · field", Format.status(old.copy(place = "field"), "2026-12-12 · whoop race", "2026-12-12-whoop-race"))   // placed elsewhere since
        // what became of it since: merged into another session, a clip deleted there, two too short to keep
        assertEquals("done: 4 clips in 2026-11-29-race-day; 1 clip deleted since, 2 clips too short to keep",
            Format.status(ServerStatus("done", "2026-11-29-race-day", null, listOf("a", "b", "c", "d"), gone = listOf("VID00008.mov"), short = listOf("VID00009.mov", "VID00010.mov")), "2026-11-29-unsorted"))
        assertEquals("done: 5 clips deleted since", Format.status(ServerStatus("done", "2026-11-29-race-day", null, gone = List(5) { "VID0000$it.mov" }), "2026-11-29-unsorted"))
        assertEquals("done: 1 log; 1 clip too short to keep", Format.status(ServerStatus("done", "2026-11-29-race-day", null, logs = listOf("x.bbl"), short = listOf("VID00001.mov")), "2026-11-29-race-day"))
        assertEquals("failed: ValueError: VID00003.mov: moov atom not found", Format.status(ServerStatus("failed", error = "ValueError: VID00003.mov: moov atom not found")))
        assertEquals("handed in", Format.status(null))                          // the server has not said yet
        assertEquals("arriving", Format.status(ServerStatus("arriving")))        // a word this version does not know is shown as it is
    }
}
