package org.acroscope.companion

import android.content.Intent
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.assertIsNotFocused
import androidx.compose.ui.test.performImeAction
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.longClick
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onChildren
import org.acroscope.companion.core.Format
import org.acroscope.companion.core.Kind
import org.acroscope.companion.core.ServerStatus
import org.acroscope.companion.core.Stage
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.GraphicsMode
import java.io.File
import java.time.LocalDate
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** The screen driven as a pilot drives it, with a card and a server that are stand-ins and the jobs run inline. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ScreenTest {
    @get:Rule
    val rule = createComposeRule()
    private val w = World()
    private val asked = mutableListOf<Intent>()
    private var logsPicked = 0
    private var beforeJob = 0
    private var storageOpened = 0
    private var alarms = 0
    /** The phone asked to let the app run in the background, and its page for the app opened. */
    private var backgroundAsked = 0
    private var appSettingsOpened = 0
    /** What Share handed on, and the phone's own back as the screen hears it. */
    private val shared = mutableListOf<String>()
    private var back: androidx.activity.OnBackPressedDispatcher? = null
    private val today = LocalDate.now().toString()

    /** The screen with what the first looks found already on it: a tap sent while it still fills in can miss its mark. */
    private fun show() {
        rule.setContent {
            back = androidx.activity.compose.LocalOnBackPressedDispatcherOwner.current?.onBackPressedDispatcher
            Screen(w.graph, openCard = { asked += it }, pickLogs = { logsPicked++ }, beforeJob = { beforeJob++ }, openStorage = { storageOpened++ }, alarm = { alarms++ }, share = { shared += it },
                allowBackground = { backgroundAsked++ }, appSettings = { appSettingsOpened++ })
        }
        kotlinx.coroutines.runBlocking { kotlinx.coroutines.joinAll(w.session.lookAtCard(), w.session.lookAtQuad(), w.session.askServer()) }
        rule.waitForIdle()
    }

    private fun tag(t: String) = rule.onNodeWithTag(t, useUnmergedTree = true)
    private fun seen(t: String) = rule.onAllNodesWithTag(t, useUnmergedTree = true).fetchSemanticsNodes().isNotEmpty()
    private fun wait(what: () -> Boolean) = rule.waitUntil(5000) { what() }
    /** Scroll the screen's list to one of its parts. */
    private fun bring(t: String) {
        rule.onNodeWithTag("list").performScrollToNode(hasTestTag(t))
    }

    /** Tap a part of the list, brought onto the screen first: a tap on what is scrolled out lands on nothing. */
    private fun click(t: String) {
        bring(t)
        tag(t).performClick()
    }
    /** Open the settings: the gear, at the top of the screen. */
    private fun settings() {
        click("settings")
        wait { seen("settings-done") }
    }

    private fun text(t: String): String {
        if (!seen(t)) bring(t)
        return tag(t).fetchSemanticsNode().config.first { it.key.name == "Text" }.value.toString()
    }

    /** The colour a line is drawn in. */
    private fun colour(t: String): androidx.compose.ui.graphics.Color {
        if (!seen(t)) bring(t)
        val drawn = mutableListOf<androidx.compose.ui.text.TextLayoutResult>()
        tag(t).fetchSemanticsNode().config[androidx.compose.ui.semantics.SemanticsActions.GetTextLayoutResult].action!!.invoke(drawn)
        return drawn.single().layoutInput.style.color
    }

    /** What a text field holds. */
    private fun typed(t: String) = tag(t).fetchSemanticsNode().config[androidx.compose.ui.semantics.SemanticsProperties.EditableText].text

    /** Open the search for the event, type a name, and take it with the keyboard's Done. */
    private fun event(name: String) {
        click("event-search")
        tag("event").performTextInput(name)
        tag("event").performImeAction()
    }

    @Test
    fun `the event chosen stands apart from the search that finds a known one or adds a new one`() {
        w.paired()
        w.store.update { it.copy(settings = it.settings.copy(recentEvents = listOf("park"))) }
        show()
        assertTrue("$today-unsorted" in text("session"))                        // no name yet: ingest would file it as unsorted
        assertFalse(seen("event-chosen"))
        assertFalse(seen("event"))                                              // the search is closed until asked for
        click("event-search")
        tag("event").assertIsFocused()                                          // and opens ready to type
        tag("event").performTextInput("whoop race ")                            // with the space a keyboard leaves
        assertEquals("", w.store.now.settings.event)                            // typing only looks
        rule.onNodeWithTag("event-use").assertTextContains("Use \"whoop race\"", substring = true)
        click("event-use")
        assertEquals("whoop race", w.store.now.settings.event)
        rule.onNodeWithTag("event-chosen").assertTextContains("whoop race", substring = true)
        assertFalse(seen("event"))                                              // the search closes once one is chosen
        assertTrue("$today · whoop race" in text("session"), text("session"))
        wait { seen("event-home") }                                             // the server's sessions, once it answered
        click("event-park")                                                     // and the ones used on this phone, a tap away
        assertEquals("park", w.store.now.settings.event)
        rule.onNodeWithTag("event-chosen").assertTextContains("park", substring = true)
        assertFalse(seen("event-park"))                                         // the one chosen is not offered again
        click("event-search")
        tag("event").performTextInput("Park")
        assertFalse(seen("event-use"))                                          // nor as a new one
        click("event-search")                                                   // closed again: nothing taken
        assertFalse(seen("event"))
        assertEquals("park", w.store.now.settings.event)
        click("event-chosen")                                                   // its cross: none chosen
        assertEquals("", w.store.now.settings.event)
        assertFalse(seen("event-chosen"))
        assertTrue("$today-unsorted" in text("session"))
        assertTrue(seen("event-park"))
    }

    @Test
    fun `typing narrows the known names, the same name is offered once, and done takes what was typed`() {
        w.paired()
        w.drop.recent = listOf("park-north", "home")                            // the server's: park north as ingest cleaned it
        w.store.update { it.copy(settings = it.settings.copy(recentEvents = listOf("park", "park north", "whoop-race", "Gym", "?!"))) }
        show()
        click("event-search")
        wait { seen("event-home") }                                             // the search open: every known name
        assertFalse(seen("event-park-north"))                                   // the same session as this phone's "park north"
        tag("event").performTextInput("PARK")
        assertTrue(seen("event-park") && seen("event-park north"))
        assertFalse(seen("event-Gym") || seen("event-whoop-race") || seen("event-home"))
        assertFalse(seen("event-use"))                                          // a known name already: not offered as new
        tag("event").performImeAction()
        assertEquals("park", w.store.now.settings.event)                        // the known one, as it is known
        assertFalse(seen("event"))
        click("event-search")
        assertTrue(seen("event-Gym"))
        assertFalse(seen("event-?!"))                                           // nothing left of it once cleaned: no name to offer
        tag("event").performTextInput("whoop r ")                               // a name as ingest cleans it
        assertTrue(seen("event-whoop-race"))
        assertFalse(seen("event-Gym"))
        tag("event").performImeAction()                                         // Done takes what was typed, like Use
        assertEquals("whoop r", w.store.now.settings.event)
        click("event-search")
        tag("event").performTextInput("gy")
        click("event-Gym")                                                      // a tap on a name takes it, and the search closes
        assertEquals("Gym", w.store.now.settings.event)
        assertFalse(seen("event"))
    }

    @Test
    fun `closed, the newest three names show, and the search shows them all`() {
        val names = (1..12).map { "spot$it" }
        w.paired()
        w.drop.recent = listOf("home", "spot3")                                 // the server's after the phone's own, spot3 once
        w.store.update { it.copy(settings = it.settings.copy(recentEvents = names)) }
        show()
        assertTrue(names.take(3).all { seen("event-$it") })
        assertFalse(seen("event-spot4") || seen("event-home"))
        click("event-search")
        assertTrue((names + "home").all { seen("event-$it") })
        tag("event").performTextInput("spot1")                                  // while typing, every name that matches
        assertTrue(listOf("spot1", "spot10", "spot11", "spot12").all { seen("event-$it") })
        assertFalse(seen("event-spot2"))
        click("event-search")                                                   // closed: the newest three again
        assertFalse(seen("event") || seen("event-spot4"))
        assertTrue(seen("event-spot2"))
        click("event-search")
        assertEquals("", typed("event"))                                        // what was typed went with it
        tag("event").performImeAction()                                         // Done with nothing typed closes it too
        assertFalse(seen("event"))
        assertEquals("", w.store.now.settings.event)
    }

    @Test
    fun `a name held down goes off the list on this phone, and comes back when it is typed again`() {
        w.paired()
        w.drop.recent = listOf("homerun")
        w.store.update { it.copy(settings = it.settings.copy(recentEvents = listOf("home", "park"))) }
        show()
        wait { seen("event-homerun") }
        bring("event-home")
        tag("event-home").performTouchInput { longClick() }
        wait { !seen("event-home") }
        assertTrue("home: off the list; type it to bring it back" in text("note"), text("note"))
        assertEquals(listOf("park"), w.store.now.settings.recentEvents)
        assertEquals("", w.store.now.settings.event)                            // a hold picks nothing
        tag("event-homerun").performTouchInput { longClick() }                  // the server's: hidden on this phone
        wait { !seen("event-homerun") }
        kotlinx.coroutines.runBlocking { w.session.askServer().join() }
        rule.waitForIdle()
        assertFalse(seen("event-homerun"))                                      // the server asked again: still not offered
        click("event-search")
        assertFalse(seen("event-homerun"))
        tag("event").performTextInput("homerun")
        rule.onNodeWithTag("event-use").assertTextContains("Use \"homerun\"", substring = true)
        tag("event").performImeAction()
        assertEquals("homerun", w.store.now.settings.event)
        click("event-chosen")                                                   // typed again: back on the list
        assertTrue(seen("event-homerun"))
        assertTrue(seen("event-park"))
    }

    @Test
    fun `the search opens ready to type, done closes it, and starting a job lets go of it`() {
        w.card(FakeFile("VID00001.mov", movie(100)))
        show()
        click("event-search")
        tag("event").assertIsFocused()
        tag("event").performTextInput("park")
        tag("event").performImeAction()                                         // the keyboard's tick
        assertFalse(seen("event"))                                              // and with the search goes the keyboard
        assertEquals("park", w.store.now.settings.event)
        click("event-search")
        tag("event").assertIsFocused()
        wait { seen("start") && "1 new clip" in text("card") }
        click("start")
        tag("event").assertIsNotFocused()
    }

    @Test
    fun `the day's tags are switched on from the known ones or typed`() {
        w.paired()
        w.drop.tags = listOf("race-practice", "Gear-Test")
        w.store.update { it.copy(settings = it.settings.copy(recentTags = listOf("gear-test", "with friends"))) }
        show()
        wait { seen("tag-race-practice") }                                      // the server's, once it answered
        assertTrue(seen("tag-gear-test") && seen("tag-with friends"))           // this phone's first
        assertFalse(seen("tag-Gear-Test"))                                      // a tag is known once, in any case
        click("tag-gear-test")
        assertEquals(listOf("gear-test") to today, w.store.now.settings.let { it.tags to it.saidOn })
        assertTrue(seen("tag-on-gear-test"))
        assertFalse(seen("tag-gear-test"))                                      // lit: not offered again
        assertFalse(seen("tag"))                                                // nothing is typed until asked for
        click("tag-add")
        tag("tag").assertIsFocused()
        tag("tag").performTextInput("RACE")
        assertTrue(seen("tag-race-practice"))                                   // narrowed as it is typed
        assertFalse(seen("tag-with friends"))
        rule.onNodeWithTag("tag-use").assertTextContains("Use \"RACE\"", substring = true)
        tag("tag").performTextReplacement(" Gear-test ")
        assertFalse(seen("tag-use"))                                            // switched on already: no new one by that name
        tag("tag").performImeAction()
        assertEquals(listOf("gear-test"), w.store.now.settings.tags)            // nor by Done
        click("tag-add")
        tag("tag").performTextReplacement("night flight ")
        click("tag-use")
        assertEquals(listOf("gear-test", "night flight"), w.store.now.settings.tags)
        assertFalse(seen("tag"))                                                // the field closes once one is taken
        click("tag-add")
        tag("tag").performTextInput("Race-Practice")
        tag("tag").performImeAction()                                           // Done takes the known one by that name, as it is spelled
        assertEquals(listOf("gear-test", "night flight", "race-practice"), w.store.now.settings.tags)
        click("tag-on-night flight")                                            // a tap on a lit one takes it off
        assertEquals(listOf("gear-test", "race-practice"), w.store.now.settings.tags)
        click("tag-add")
        tag("tag").performTextInput("a,b")                                      // no name for a tag
        assertFalse(seen("tag-use"))
        tag("tag").performImeAction()
        assertFalse(seen("tag"))
        assertEquals(listOf("gear-test", "race-practice"), w.store.now.settings.tags)
    }

    @Test
    fun `closed, four known tags show`() {
        w.store.update { it.copy(settings = it.settings.copy(recentTags = (1..9).map { n -> "t$n" })) }
        show()
        assertTrue(seen("tag-t4"))
        assertFalse(seen("tag-t5"))
        click("tag-add")
        assertTrue(seen("tag-t9"))
    }

    @Test
    fun `a screen the phone brings back the next day starts without yesterday's note`() {
        val now = w.clock
        w.clock = now.minusDays(1)
        w.store.update { it.copy(settings = it.settings.say(w.clock.toLocalDate().toString(), listOf("race"), "windy")) }
        val tester = StateRestorationTester(rule)
        tester.setContent { Screen(w.graph, openCard = { }, pickLogs = { }) }
        assertEquals("windy", typed("day-note"))
        bring("day-note")
        tag("day-note").performTextReplacement("windy, new")                    // typed and not yet kept
        tester.emulateSavedInstanceStateRestore()                               // the same day: it is not lost
        rule.waitForIdle()
        assertEquals("windy, new" to "windy, new", typed("day-note") to w.store.now.settings.note)
        w.clock = now
        tester.emulateSavedInstanceStateRestore()
        rule.waitForIdle()
        assertEquals("", typed("day-note"))
        assertFalse(seen("tag-on-race"))
        assertEquals("", w.store.now.settings.noteOn(today))
    }

    @Test
    fun `a screen left open turns over with the day`() {
        val now = w.clock
        w.clock = now.minusDays(1)
        w.store.update { it.copy(settings = it.settings.say(w.clock.toLocalDate().toString(), listOf("race"), "windy").copy(recentTags = listOf("gear"))) }
        show()
        assertTrue(seen("tag-on-race"))
        w.clock = now
        click("tag-gear")                                                       // a moment before the screen knows: yesterday's do not come along
        assertEquals(listOf("gear") to today, w.store.now.settings.let { it.tags to it.saidOn })
        rule.mainClock.advanceTimeBy(DAY_EVERY_MS + 100)
        assertTrue(seen("tag-on-gear"))
        assertFalse(seen("tag-on-race"))
        assertEquals("", typed("day-note"))
    }

    @Test
    fun `a note typed as the day turns over is the day's it was typed on`() {
        val now = w.clock
        w.clock = now.minusDays(1)
        val yesterday = w.clock.toLocalDate().toString()
        w.store.update { it.copy(settings = it.settings.copy(event = "park")) }
        w.card(FakeFile("VID00001.mov", movie(100)))
        show()
        wait { seen("start") && "1 new clip" in text("card") }
        click("start")
        bring("day-note")
        tag("day-note").performTextInput("windy")
        w.clock = now
        tag("day-note").performImeAction()                                      // left a moment before the screen knows of the new day
        assertEquals("windy" to yesterday, w.store.now.settings.let { it.note to it.saidOn })
        assertEquals("windy", w.store.now.batches.single().note)
        tag("day-note").performTextInput("very ")
        rule.mainClock.advanceTimeBy(DAY_EVERY_MS + 100)                        // and once in the middle of typing
        rule.waitForIdle()
        assertEquals("", typed("day-note"))
        assertTrue("very" in w.store.now.batches.single().note, w.store.now.batches.single().note)
        assertEquals("", w.store.now.settings.noteOn(today))
    }

    @Test
    fun `a note that was kept is not kept again as the day turns over`() {
        val now = w.clock
        w.clock = now.minusDays(1)
        w.store.update { it.copy(settings = it.settings.copy(event = "hall")) }
        w.card(FakeFile("VID00001.mov", movie(100)))
        show()
        wait { seen("start") && "1 new clip" in text("card") }
        click("start")
        w.store.update { it.copy(settings = it.settings.copy(event = "park")) }
        bring("day-note")
        tag("day-note").performTextInput("windy ")
        tag("day-note").performImeAction()
        assertEquals("windy", w.store.now.settings.note)
        w.store.update { it.copy(settings = it.settings.copy(event = "hall")) }
        w.clock = now
        rule.mainClock.advanceTimeBy(DAY_EVERY_MS + 100)
        rule.waitForIdle()
        assertEquals("", typed("day-note"))
        assertEquals("", w.store.now.batches.single().note)                     // hall's: windy was said of the park
    }

    @Test
    fun `a place in another script, or one spelled like an old session, can be chosen`() {
        w.paired()
        w.drop.recent = listOf("whoop-race", "Парк 2")
        show()
        event("Парк")
        assertEquals("Парк", w.store.now.settings.event)
        assertTrue(seen("event-Парк 2"))
        event("whoop race")                                                     // the session was called whoop-race: the place is as typed
        assertEquals("whoop race", w.store.now.settings.event)
        assertFalse(seen("event-whoop-race"))                                   // and that one is not offered beside it
    }

    @Test
    fun `adding a saved log keeps the note being typed`() {
        show()
        bring("day-note")
        tag("day-note").performTextInput("windy")
        click("add-log")
        assertEquals("windy" to 1, w.store.now.settings.note to logsPicked)
    }

    @Test
    fun `yesterday's tags and note are not today's`() {
        val yesterday = LocalDate.now().minusDays(1).toString()
        w.store.update { it.copy(settings = it.settings.say(yesterday, listOf("race-practice"), "windy").copy(event = "park", recentTags = listOf("race-practice"))) }
        w.card(FakeFile("VID00001.mov", movie(100)))
        show()
        assertFalse(seen("tag-on-race-practice"))
        assertTrue(seen("tag-race-practice"))                                   // known, a tap away
        assertEquals("", typed("day-note"))
        rule.onNodeWithTag("event-chosen").assertTextContains("park", substring = true)    // the place stays
        wait { seen("start") && "1 new clip" in text("card") }
        click("start")
        assertEquals(Triple("park", emptyList<String>(), ""), w.store.now.batches.single().let { Triple(it.event, it.tags, it.note) })
    }

    @Test
    fun `a note for today is kept when its field is left, and start leaves it`() {
        w.store.update { it.copy(settings = it.settings.copy(event = "park")) }
        w.card(FakeFile("VID00001.mov", movie(100)))
        show()
        bring("day-note")
        tag("day-note").performTextInput("windy, new props")
        assertEquals("", w.store.now.settings.note)                             // not at every letter
        tag("day-note").performImeAction()                                      // the keyboard's Done leaves the field
        tag("day-note").assertIsNotFocused()
        assertEquals("windy, new props" to today, w.store.now.settings.let { it.note to it.saidOn })
        tag("day-note").performTextReplacement(" calm ")
        assertEquals("windy, new props", w.store.now.settings.note)
        wait { seen("start") && "1 new clip" in text("card") }
        click("start")                                                          // a press elsewhere: what was typed is not lost
        val b = w.store.now.batches.single()
        assertEquals("calm", b.note)
        assertEquals("calm", typed("day-note"))
        assertTrue("calm" in text("said-${b.id}"), text("said-${b.id}"))
    }

    @Test
    fun `the end of the screen names the version of the app on the phone`() {
        show()
        assertTrue(Regex("""\d+\.\d+\.\d+(-debug)?""").matches(BuildConfig.VERSION_NAME), BuildConfig.VERSION_NAME)
        assertEquals("version ${BuildConfig.VERSION_NAME}", text("version").removeSurrounding("[", "]"))
    }

    @Test
    fun `a card is allowed once, then says what it holds, and start collects it`() {
        w.locked()
        show()
        wait { seen("allow") }
        assertTrue("allow the app to read it" in text("card"))
        click("allow")
        assertEquals(1, asked.size)                                             // the system's folder picker, opened at the card
        w.cards.files = listOf(FakeFile("VID00001.mov", movie(100)), FakeFile("VID00002.mov", movie(200)), FakeFile("notes.txt", ByteArray(3)))
        w.session.allow(TREE)                                                   // the folder the pilot chose there
        assertEquals(listOf(TREE), w.cards.granted)                             // kept: the card is not asked about again
        wait { seen("start") && "2 new clips" in text("card") }
        assertFalse("eject it" in text("card"), text("card"))                   // there is something to collect first
        assertTrue("notes.txt" in text("card"), text("card"))                   // what would be left on the card is said
        event("park")
        tag("start").assertIsEnabled()
        click("start")
        assertEquals(listOf("collect"), w.runner.ran)
        assertEquals(1, beforeJob)
        wait { seen("collect-status") && "2 clips collected" in text("collect-status") }
        val batch = w.store.now.batches.single()
        assertEquals("park" to listOf("VID00001.mov", "VID00002.mov"), batch.event to batch.items.map { it.name })
        assertTrue(File(w.store.dir(batch.id), "VID00002.mov").length() == movie(200).size.toLong())
        wait { "nothing new" in text("card") && "2 collected before" in text("card") }
        assertTrue("the app has nothing open on it: eject it, then pull it" in text("card"), text("card"))
        click("eject")
        assertEquals(1, storageOpened)                                          // the phone's own storage screen: an app may not eject a card
        tag("start").assertIsNotEnabled()
        bring("batch-${batch.id}")
        assertTrue(seen("remove-VID00001.mov") && seen("remove-VID00002.mov"))
        assertEquals(listOf("park"), w.store.now.settings.recentEvents)
    }

    @Test
    fun `without a card there is nothing to start, and a saved log can still be added`() {
        show()
        assertTrue("no card plugged in" in text("card"))
        assertFalse(seen("eject"))
        tag("start").assertIsNotEnabled()
        click("add-log")
        assertEquals(1, logsPicked)
        val log = "H Product:Blackbox flight data recorder by Nicholas Sherlock\nH Craft name:OttO\n".toByteArray() + ByteArray(50)
        w.session.addLogs(listOf(Picked("BTFL_BLACKBOX_LOG_OTTO_20261212_084500_BETAFPVG473_V2.bbl", null) { log.inputStream() }, Picked("holiday.jpg", null) { ByteArray(4).inputStream() }))
        wait { seen("note") }
        assertTrue("BTFL_BLACKBOX_LOG_OTTO_20261212_084500_BETAFPVG473_V2.bbl added" in text("note") && "holiday.jpg: not a blackbox log" in text("note"), text("note"))
        assertEquals(listOf(Kind.LOG), w.store.now.batches.single().items.map { it.kind })
    }

    @Test
    fun `a clip cut off by a power loss is collected and flagged`() {
        w.card(FakeFile("VID00001.mov", movie(100, finished = false)))
        show()
        wait { seen("start") && "1 new clip," in text("card") }
        click("start")
        wait { seen("collect-status") && "without an index" in text("collect-status") }
        bring("flag-VID00001.mov")
        assertTrue(seen("flag-VID00001.mov"))
    }

    @Test
    fun `a collect that ended early says so as a failure, and the line stays when the screen is left`() {
        w.card(FakeFile("VID00001.mov", movie(100)), object : org.acroscope.companion.core.CardFile {
            override val name = "VID00002.mov"
            override val size = 500L
            override val modified = 1000L
            override fun open(): java.io.InputStream = throw java.io.IOException("card removed")
        })
        show()
        wait { "2 new clips" in text("card") }
        click("start")
        wait { seen("collect-status") && "card removed" in text("collect-status") }
        assertEquals(false, (w.session.collect.value as Work.Finished).ok)
        w.session.left()
        rule.waitForIdle()
        assertTrue(seen("collect-status"))                                      // what went wrong stays until the next try
    }

    @Test
    fun `a card that cannot be read says so`() {
        w.cards.now = CardState.Ready("COBRA", TREE)
        w.cards.files = listOf(object : org.acroscope.companion.core.CardFile {
            override val name get() = throw IllegalStateException("the card does not answer")
            override val size = 0L
            override val modified = 0L
            override fun open() = throw UnsupportedOperationException()
        })
        show()
        wait { "could not be read" in text("card") }
        assertTrue("the card does not answer" in text("card"))
        tag("start").assertIsNotEnabled()
    }

    // ---- the quad on USB

    private val flightLog = "H Product:Blackbox flight data recorder by Nicholas Sherlock\nH Craft name:OttO\n".toByteArray() + ByteArray(9000) { 3 }

    @Test
    fun `a quad on usb has its log saved by start, and the erase is offered after`() {
        w.clock = java.time.ZonedDateTime.parse("2026-12-12T08:45:00+01:00")
        val fc = org.acroscope.companion.core.FakeFc(flightLog)
        w.quads.fc = fc
        w.quads.now = QuadState.Ready("OTTO")
        show()
        wait { "its log will be saved" in text("quad") }
        assertFalse(seen("erase"))                                              // nothing saved yet: nothing to erase
        event("whoop race")
        click("start")                                                          // no card: the quad alone is something to collect
        wait { "log saved" in text("collect-status") }
        val item = w.store.now.batches.single().items.single()
        assertEquals("BTFL_BLACKBOX_LOG_OTTO_20261212_084500_BETAFPVG473_V2.bbl" to Kind.LOG, item.name to item.kind)
        assertEquals(flightLog.toList(), File(w.store.dir(w.store.now.batches.single().id), item.name).readBytes().toList())
        assertTrue(w.store.scratch.list().isNullOrEmpty())                       // the copy it came through is gone
        assertTrue("its log is saved, its flash can be erased" in text("quad"), text("quad"))
        assertFalse(fc.closed)                                                  // the line stays open: only it may erase
        assertFalse(org.acroscope.companion.core.Msp.DATAFLASH_ERASE.toString() in fc.asked)   // and saving erased nothing
        click("start")                                                          // again: the log is not taken a second time
        assertEquals(1, w.quads.opened)
        click("erase")
        wait { seen("erase-status") && "flash is erased" in text("erase-status") }
        assertEquals(0, fc.flash.size)
        assertTrue(fc.closed)
        wait { !seen("erase") && "OTTO: its flash is empty, there is no log to save" in text("quad") }
        tag("start").assertIsNotEnabled()                                       // and nothing is left for Start
        w.session.lookAtQuad()                                                  // the same quad, looked at again
        rule.waitForIdle()
        assertTrue("its flash is empty" in text("quad"))
        assertTrue("flash is erased" in text("erase-status"))                   // still plugged in: the line stands
        assertTrue("log saved" in text("collect-status"))
        w.quads.now = QuadState.None
        w.session.lookAtQuad()
        wait { "no quad plugged in" in text("quad") && !seen("erase-status") && !seen("collect-status") }   // unplugged: what was said about it goes with it
    }

    /** A quad whose log was saved through the screen: its erase is on offer. */
    private fun saved(): org.acroscope.companion.core.FakeFc {
        val fc = org.acroscope.companion.core.FakeFc(flightLog)
        w.quads.fc = fc
        w.quads.now = QuadState.Ready("OTTO", "/dev/bus/usb/001/002", serial = "3A0047001851")
        show()
        wait { "its log will be saved" in text("quad") }
        click("start")
        wait { seen("erase") }
        return fc
    }

    private val erased get() = org.acroscope.companion.core.Msp.DATAFLASH_ERASE.toString()

    /** Two clips on the card: the first went up in a batch the server reported done, the second waits to go up. */
    private fun upAndWaiting(writable: Boolean): Pair<FakeFile, FakeFile> {
        val up = FakeFile("VID00001.mov", movie(100))
        val waiting = FakeFile("VID00002.mov", movie(120))
        w.card(up, writable = writable)
        w.graph.collector.collect(w.cards.open(TREE), Long.MAX_VALUE)
        w.store.updateBatch(w.store.now.batches.single().id) { it.copy(stage = org.acroscope.companion.core.Stage.DONE) }
        w.card(up, waiting, writable = writable)
        w.graph.collector.collect(w.cards.open(TREE), Long.MAX_VALUE)
        return up to waiting
    }

    @Test
    fun `clips that went up can be deleted from the card once changes to it are allowed`() {
        val (up, _) = upAndWaiting(writable = false)
        show()
        assertTrue("1 clip (${Format.bytes(up.size)}) went up to the server" in text("free-note"), text("free-note"))
        assertFalse(seen("free"))
        val request = (w.cards.now as CardState.Ready).request
        click("allow-changes")
        kotlin.test.assertSame(request, asked.single())                          // the card's folder asked for again, with changes
        w.session.allow(TREE)
        wait { seen("free") && !seen("allow-changes") }
    }

    @Test
    fun `free the card asks first, and deletes only what went up`() {
        val (up, waiting) = upAndWaiting(writable = true)
        show()
        click("free")
        assertTrue("Delete 1 clip (${Format.bytes(up.size)})" in text("free-ask"), text("free-ask"))
        click("free-no")
        wait { seen("free") && !seen("free-ask") }
        assertFalse(up.deleted)                                                  // no without a yes
        click("free")
        click("free-yes")
        wait { seen("free-status") && "deleted 1 clip" in text("free-status") }
        assertTrue(up.deleted)
        assertFalse(waiting.deleted)                                             // still to go up: it stays
        wait { !seen("free-note") && !seen("free") }                             // nothing left that went up
    }

    /** A quad back on a new line after it dropped off USB, its flash as given; `chip`: what the chip still holds. */
    private fun back(flash: ByteArray = ByteArray(0), chip: ByteArray = flash) =
        org.acroscope.companion.core.FakeFc(flash).also { it.chip = chip }

    /** The erase started on a quad that then drops off USB: the app waits for it. */
    private fun gone(): org.acroscope.companion.core.FakeFc {
        val fc = saved()
        fc.goneAfterErase = true                                                // it drops off USB as the chip erases
        click("erase")
        wait { seen("erase-warning") && "restarted" in text("erase-warning") }  // the app waits for it to come back
        return fc
    }

    @Test
    fun `while the erase waits for its quad, nothing else takes a quad`() {
        w.session.returnMs = 3000
        gone()
        w.quads.now = QuadState.Ready("OTTO", "/dev/bus/usb/001/003", serial = "2F0031000B51")   // another one by the name: not the erase's
        w.quads.fc = back(flightLog)
        kotlinx.coroutines.runBlocking { w.session.lookAtQuad().join() }
        wait { "erasing its flash" in text("quad") }
        tag("start").assertIsNotEnabled()
        val ran = w.runner.ran.size
        w.session.startCollect()
        assertEquals(ran, w.runner.ran.size)
        assertEquals("nothing to collect", w.session.collectNow(null) { false }.message)   // its log is not saved meanwhile
        val opened = w.quads.opened
        w.session.feel()
        assertEquals(opened, w.quads.opened)                                     // nor its temperature read
    }

    @Test
    fun `a quad that restarts under the erase and comes back empty is erased`() {
        gone()
        w.quads.fc = back()                                                      // back, on a new line, its flash empty
        wait { seen("erase-status") && "flash is erased" in text("erase-status") }
        assertTrue("dropped" in text("erase-status"), text("erase-status"))
    }

    @Test
    fun `a quad that restarts under the erase and comes back with its log is not erased`() {
        gone()
        w.quads.fc = back(flightLog)                                             // back, the log still on it
        wait { seen("erase-status") && "came back with its log still on it" in text("erase-status") }
        assertFalse("plugged in?" in text("erase-status"))
    }

    @Test
    fun `a quad that comes back still erasing is waited for`() {
        w.session.returnMs = 1500
        gone()
        val fc = back().also { it.ready = false }                                // its chip goes on erasing through the restart
        w.quads.fc = fc
        wait { "still busy" in text("erase-warning") }
        Thread.sleep(2000)                                                       // longer than it had to come back
        assertTrue(seen("erase-warning"))
        fc.ready = true
        wait { seen("erase-status") && "flash is erased" in text("erase-status") }
    }

    @Test
    fun `a quad that says it is empty with its old log still on the chip is not erased`() {
        gone()
        w.quads.fc = back(ByteArray(0), chip = flightLog)                        // erased in pieces, cut off by the restart
        wait { seen("erase-status") && "still on the chip" in text("erase-status") }
    }

    @Test
    fun `another quad by the same name is not taken for the one erased`() {
        w.session.returnMs = 1500
        gone()
        w.quads.now = QuadState.Ready("OTTO", "/dev/bus/usb/001/003", serial = "2F0031000B51")   // the other one, the same board
        w.quads.fc = back()
        rule.waitUntil(8000) { seen("erase-status") }
        assertFalse((w.session.erase.value as Work.Finished).ok, text("erase-status"))
        assertTrue("did not come back" in text("erase-status") && "Betaflight app" in text("erase-status"), text("erase-status"))
    }

    @Test
    fun `a quad that does not say its serial number after one that did is not taken for it`() {
        w.session.returnMs = 1500
        gone()
        w.quads.now = QuadState.Ready("OTTO", "/dev/bus/usb/001/003")
        w.quads.fc = back()
        rule.waitUntil(8000) { seen("erase-status") }
        assertFalse((w.session.erase.value as Work.Finished).ok, text("erase-status"))
    }

    @Test
    fun `a quad back that the app may not talk to yet is asked about, and then looked at`() {
        gone()
        w.quads.now = QuadState.NeedsPermission("OTTO") {}
        wait { "allow the app" in text("erase-warning") }
        w.quads.now = QuadState.Ready("OTTO", "/dev/bus/usb/001/003", serial = "3A0047001851")
        w.quads.fc = back()
        wait { seen("erase-status") && "flash is erased" in text("erase-status") }
    }

    @Test
    fun `a quad back whose flash cannot be read back is not called erased`() {
        w.session.returnMs = 1500
        w.session.eraseMs = 3000
        gone()
        w.quads.fc = back().also { fc -> fc.spoil = { c, r -> if (c == org.acroscope.companion.core.Msp.DATAFLASH_READ) org.acroscope.companion.core.Msp.frame(c, org.acroscope.companion.core.Msp.le32(0) + byteArrayOf(0, 0, 0), '>') else r } }
        wait { "could not be read back" in text("erase-warning") }
        rule.waitUntil(8000) { seen("erase-status") }
        assertTrue("could not be read back" in text("erase-status") && "Betaflight app" in text("erase-status"), text("erase-status"))
    }

    @Test
    fun `a quad that does not come back leaves its flash not known`() {
        w.session.returnMs = 1500
        gone()
        w.quads.now = QuadState.None
        rule.waitUntil(8000) { seen("erase-status") }
        assertTrue("did not come back" in text("erase-status") && "Betaflight app" in text("erase-status"), text("erase-status"))
    }

    @Test
    fun `a clip the card will not let go is named, and the others still go`() {
        val stuck = FakeFile("VID00001.mov", movie(100)).also { it.refuse = true }
        val up = FakeFile("VID00002.mov", movie(110))
        w.card(stuck, up, writable = true)
        w.graph.collector.collect(w.cards.open(TREE), Long.MAX_VALUE)
        w.store.updateBatch(w.store.now.batches.single().id) { it.copy(stage = Stage.DONE) }
        show()
        click("free")
        click("free-yes")
        wait { seen("free-status") && "not deleted" in text("free-status") }
        assertTrue("deleted 1 clip" in text("free-status") && "VID00001.mov: the card would not let it go" in text("free-status"), text("free-status"))
        assertTrue(up.deleted)
        assertFalse(stuck.deleted)
        wait { "1 clip" in text("free-note") }                                   // the one left is still offered
    }

    @Test
    fun `nothing is deleted without changes allowed, during a collect or another free, or with nothing asked`() {
        val (up, waiting) = upAndWaiting(writable = false)
        fun free(view: CardView.Open) = kotlinx.coroutines.runBlocking { w.session.freeCard(view).join() }
        fun look() = kotlinx.coroutines.runBlocking { w.session.lookAtCard().join() }
        look()
        free(w.session.card.value as CardView.Open)
        assertEquals(Work.Idle, w.session.free.value)
        w.card(up, waiting, writable = true)
        look()
        val open = w.session.card.value as CardView.Open
        w.session.collect.value = Work.Running("reading the card", 0, 0)
        free(open)
        assertEquals(Work.Idle, w.session.free.value)
        w.session.collect.value = Work.Idle
        val other = Work.Running("deleting", 0, 0)
        w.session.free.value = other
        free(open)
        assertEquals(other, w.session.free.value)
        w.session.free.value = Work.Idle
        free(open.copy(done = emptyList()))
        assertEquals(Work.Idle, w.session.free.value)
        assertFalse(up.deleted)
        free(open)                                                               // and with all of it in order, it goes
        assertTrue(up.deleted)
    }

    @Test
    fun `the question goes with the card, and so does what the free said`() {
        val (up, waiting) = upAndWaiting(writable = true)
        val fresh = FakeFile("VID00003.mov", movie(130))
        show()
        click("free")
        assertTrue(seen("free-ask"))
        w.cards.now = CardState.None
        kotlinx.coroutines.runBlocking { w.session.lookAtCard().join() }
        wait { !seen("free-note") }
        w.card(up, waiting, fresh, writable = true)                              // a card back in: nothing asked of it yet
        kotlinx.coroutines.runBlocking { w.session.lookAtCard().join() }
        wait { seen("free") }
        assertFalse(seen("free-ask"))
        click("free")
        click("free-yes")
        wait { seen("free-status") && "deleted 1 clip" in text("free-status") }
        w.cards.now = CardState.None
        kotlinx.coroutines.runBlocking { w.session.lookAtCard().join() }
        wait { !seen("free-status") }
    }

    @Test
    fun `what a free said goes when the screen is left, or a collect starts`() {
        val (up, waiting) = upAndWaiting(writable = true)
        show()
        w.session.free.value = Work.Finished("deleted 1 clip (176 B) from the card", true)
        wait { seen("free-status") }
        w.session.left()
        wait { !seen("free-status") }
        w.session.free.value = Work.Finished("deleted 1 clip (176 B) from the card", true)
        w.card(up, waiting, FakeFile("VID00003.mov", movie(130)), writable = true)
        kotlinx.coroutines.runBlocking { w.session.lookAtCard().join() }
        wait { seen("free-status") }
        click("start")
        wait { !seen("free-status") }
    }

    @Test
    fun `the question goes when what it names changes, and waits out a collect`() {
        val (up, waiting) = upAndWaiting(writable = true)
        show()
        click("free")
        assertTrue("Delete 1 clip" in text("free-ask"), text("free-ask"))
        w.session.collect.value = Work.Running("reading the card", 0, 0)
        wait { "reading the card" in text("collect-status") }
        tag("free-yes").assertIsNotEnabled()                                    // not now: it would do nothing
        w.session.collect.value = Work.Idle
        wait { seen("free-yes") }
        tag("free-yes").assertIsEnabled()
        w.store.updateBatch(w.store.now.batches.last().id) { it.copy(stage = Stage.DONE) }   // the second clip went up too
        kotlinx.coroutines.runBlocking { w.session.lookAtCard().join() }
        wait { "2 clips" in text("free-note") }
        assertFalse(seen("free-ask"))                                            // asked about one: not taken for a yes to two
        assertFalse(up.deleted || waiting.deleted)
    }

    @Test
    fun `while clips are deleted the card is not to be ejected, and nothing else starts on it`() {
        val (up, waiting) = upAndWaiting(writable = true)
        w.card(up, waiting, FakeFile("VID00003.mov", movie(130)), writable = true)
        show()
        tag("start").assertIsEnabled()
        w.session.free.value = Work.Running("deleting 1 clip the server has from the card: keep it in", 0, 0)
        wait { "the app is deleting from it: keep it in" in text("card") }
        assertFalse("nothing open on it" in text("card"))
        tag("eject").assertIsNotEnabled()
        tag("start").assertIsNotEnabled()
        tag("free").assertIsNotEnabled()
        w.session.startCollect()
        assertFalse("collect" in w.runner.ran)
        w.session.free.value = Work.Idle
        w.session.collect.value = Work.Running("reading the card", 0, 0)
        wait { "reading the card" in text("collect-status") }
        tag("free").assertIsNotEnabled()
    }

    @Test
    fun `a batch the server reports done offers its clips on the card at once`() {
        w.paired()
        val up = FakeFile("VID00001.mov", movie(100))
        w.card(up, writable = true)
        w.graph.collector.collect(w.cards.open(TREE), Long.MAX_VALUE)
        val id = w.store.now.batches.single().id
        w.store.updateBatch(id) { it.copy(stage = Stage.COMMITTED) }
        w.drop.statuses[id] = ServerStatus("pending")
        show()
        assertFalse(seen("free-note"))
        w.drop.statuses[id] = ServerStatus("done", "2026-12-12-park", null, listOf("2026-12-12_001"), emptyList())
        kotlinx.coroutines.runBlocking { w.session.askServer().join() }
        wait { seen("free-note") }
    }

    @Test
    fun `while the flash is erased the screen says to keep the quad plugged in, and the quad's line says it is erasing`() {
        val fc = saved()
        fc.eraseNeverEnds = true
        click("erase")
        wait { seen("erase-warning") }
        assertTrue("keep it plugged in" in text("erase-warning"), text("erase-warning"))
        assertTrue("OTTO: erasing its flash" in text("quad"), text("quad"))
        assertFalse("can be erased" in text("quad"))
        fc.eraseNeverEnds = false
        wait { seen("erase-status") && "flash is erased" in text("erase-status") }
        assertFalse(seen("erase-warning"))                                      // done: the warning goes
    }

    @Test
    fun `the erase is withdrawn when the saved log is taken off the phone`() {
        val fc = saved()
        val batch = w.store.now.batches.single()
        w.session.remove(batch.id, batch.items.single().name)                   // the batch's only file: the batch goes with it
        wait { !seen("erase") && "its log" in text("quad") && "will be saved" in text("quad") }
        assertTrue(fc.closed)                                                   // the line that could erase is let go
        assertFalse(erased in fc.asked)
    }

    @Test
    fun `an erase asked for after the saved log went another way erases nothing`() {
        val fc = saved()
        w.store.update { it.copy(batches = emptyList()) }                        // gone without the screen hearing of it
        click("erase")
        wait { !seen("erase") && "will be saved" in text("quad") }
        assertFalse(erased in fc.asked)
        assertEquals(flightLog.size, fc.flash.size)
        wait { seen("erase-status") }
        assertEquals("nothing was erased: the saved log was taken off the phone", text("erase-status").removeSurrounding("[", "]"))   // and why
        assertFalse((w.session.erase.value as Work.Finished).ok)
    }

    @Test
    fun `an erase asked for as the quad was seen gone erases nothing, and says so`() {
        val fc = saved()
        w.quads.now = QuadState.None
        kotlinx.coroutines.runBlocking { w.session.lookAtQuad().join() }       // unplugged, told by the phone
        kotlinx.coroutines.runBlocking { w.session.eraseQuad().join() }         // a tap that crossed it
        assertEquals(Work.Finished("nothing was erased: the quad or its saved log went first", false), w.session.erase.value)
        assertFalse(erased in fc.asked)
    }

    @Test
    fun `a quad pulled as its log was being kept is erased by itself only on a new line, which finds it gone`() {
        byItself(erase = true)
        val fc = quad(41)
        fc.spoil = { command, reply ->                                          // pulled while its log still came in
            if (command == org.acroscope.companion.core.Msp.DATAFLASH_READ) w.quads.now = QuadState.None
            reply
        }
        show()
        wait { "its log will be saved" in text("quad") }
        val said = w.session.collectNow(null) { false }
        assertFalse(erased in fc.asked)                                         // not on the line the save had, to a quad not there
        assertEquals(1, w.store.now.batches.single().items.size)                // the log is kept all the same
        assertEquals("nothing was erased: the quad is not there to talk to", said.message.lines().last())
        assertFalse(said.ok)
        assertTrue(fc.closed)
        wait { "no quad plugged in" in text("quad") && !seen("erase") }
    }

    @Test
    fun `a quad pulled as its log was being kept has no erase offered while the clips copy`() {
        val fc = quad(41)
        fc.spoil = { command, reply ->                                          // pulled while its log still came in
            if (command == org.acroscope.companion.core.Msp.DATAFLASH_READ) w.quads.now = QuadState.None
            reply
        }
        val release = java.util.concurrent.CountDownLatch(1)
        val copying = java.util.concurrent.CountDownLatch(1)
        val data = movie(100)
        w.card(object : org.acroscope.companion.core.CardFile {                // a clip that comes off the card when let
            override val name = "VID00001.mov"
            override val size = data.size.toLong()
            override val modified = 1000L
            override fun open(): java.io.InputStream = java.io.ByteArrayInputStream(data).also { copying.countDown(); release.await() }
        })
        show()
        wait { "its log will be saved" in text("quad") }
        val collecting = kotlin.concurrent.thread { w.session.collectNow(TREE) { false } }
        try {
            assertTrue(copying.await(10, java.util.concurrent.TimeUnit.SECONDS))   // the log is in, the clips under way
            rule.waitForIdle()
            assertFalse(seen("erase"))                                          // nothing offered for a quad that is gone
        } finally {
            release.countDown()
            collecting.join()
        }
    }

    @Test
    fun `a quad swapped while the app was away is another quad, though it has the same name`() {
        val first = saved()
        val second = org.acroscope.companion.core.FakeFc(flightLog + ByteArray(100) { 5 })
        w.quads.fc = second
        w.quads.now = QuadState.Ready("OTTO", "/dev/bus/usb/001/003")           // unplugged and another plugged in, with the screen off
        w.session.lookAtQuad()
        wait { !seen("erase") && "will be saved" in text("quad") }
        assertTrue(first.closed)
        tag("start").assertIsEnabled()                                          // the new one's log is there to save
        click("start")
        wait { seen("erase") }
        assertEquals(2, w.store.now.batches.single().items.size)
        assertFalse(erased in first.asked || erased in second.asked)
    }

    @Test
    fun `a quad swapped while the app was away, at the same place on the phone, is told by its serial number`() {
        val first = savedAndLeft()
        val second = org.acroscope.companion.core.FakeFc(flightLog + ByteArray(100) { 5 })
        w.quads.fc = second
        w.quads.now = QuadState.Ready("OTTO", "/dev/bus/usb/001/002", serial = "2F0031000B51")   // the phone gives a replug the same place
        w.session.lookAtQuad()
        wait { !seen("erase") && "will be saved" in text("quad") }
        click("start")                                                          // its log is saved, not skipped as the first's
        wait { seen("erase") }
        assertEquals(2, w.store.now.batches.single().items.size)
        assertFalse(erased in first.asked || erased in second.asked)
    }

    @Test
    fun `a card collected while a saved log waits for its erase does not save the log again`() {
        saved()
        w.card(FakeFile("VID00001.mov", movie(100)))
        w.session.lookAtCard()
        wait { "1 new clip" in text("card") }
        click("start")
        wait { "1 clip collected" in text("collect-status") }
        assertEquals(1, w.quads.opened)
        assertEquals(listOf(Kind.LOG, Kind.CLIP), w.store.now.batches.single().items.map { it.kind })
        assertTrue(seen("erase"))
    }

    private fun quad(vararg temps: Int): org.acroscope.companion.core.FakeFc {
        val fc = org.acroscope.companion.core.FakeFc(flightLog)
        fc.temps = temps.toMutableList()
        w.quads.fc = fc
        w.quads.now = QuadState.Ready("OTTO")
        return fc
    }

    @Test
    fun `a quad on usb says how warm it is, and a hot one is an alarm until it has cooled`() {
        val fc = quad(41)
        show()
        wait { "its log will be saved" in text("quad") }
        assertFalse(seen("heat"))                                               // nothing read yet
        w.session.feel()
        wait { seen("heat") && "41 °C" in text("heat") }
        fc.temps = mutableListOf(64)
        w.session.feel()
        wait { "64 °C" in text("heat") }
        assertFalse("unplug" in text("heat"))
        rule.mainClock.advanceTimeBy(3 * ALARM_EVERY_MS)
        assertEquals(0, alarms)                                                 // warm is not hot
        fc.temps = mutableListOf(65)
        w.session.feel()
        wait { "65 °C: unplug it and let it cool" in text("heat") }
        wait { alarms >= 1 }
        val first = alarms
        rule.mainClock.advanceTimeBy(ALARM_EVERY_MS + 100)
        wait { alarms > first }                                                 // again and again while it stays hot
        fc.temps = mutableListOf(50)
        w.session.feel()
        wait { "50 °C" in text("heat") && "unplug" !in text("heat") }
        val rung = alarms
        rule.mainClock.advanceTimeBy(3 * ALARM_EVERY_MS)
        assertEquals(rung, alarms)                                              // cooled: quiet
        w.quads.now = QuadState.None
        w.session.feel()                                                        // unplugged, noticed by the next reading
        wait { !seen("heat") }
        assertTrue(fc.closed)
    }

    @Test
    fun `a save takes the quad's line from the temperature, and an unplugged quad has none`() {
        val fc = quad(41)
        show()
        w.session.feel()
        wait { seen("heat") }
        click("start")
        wait { seen("erase") }
        assertTrue(fc.closed)                                                   // the reading's line was let go before the save opened its own
        assertEquals(2, w.quads.opened)
        w.quads.now = QuadState.None
        w.session.lookAtQuad()                                                  // unplugged, told by the phone
        wait { "no quad plugged in" in text("quad") && !seen("heat") }
    }

    @Test
    fun `the temperature has a line to the quad of its own, kept between readings and let go with the screen`() {
        val fc = quad(41)
        show()
        w.session.feel()
        w.session.feel()
        wait { seen("heat") }
        assertEquals(1, w.quads.opened)                                         // one line, not one a reading
        assertFalse(fc.closed)
        w.quads.now = QuadState.None
        w.session.lookAtQuad()                                                  // unplugged, told by the phone: its line is closed with it
        wait { !seen("heat") }
        assertTrue(fc.closed)
        fc.closed = false
        w.quads.now = QuadState.Ready("OTTO")                                   // plugged in again
        w.session.feel()
        wait { seen("heat") }
        assertEquals(2, w.quads.opened)
        assertFalse(fc.closed)
        kotlinx.coroutines.runBlocking { w.session.watch(false).join() }        // the screen is left: another app may have the quad
        assertTrue(fc.closed)
        kotlinx.coroutines.runBlocking { w.session.watch(true) }                // back: read again, by itself
        wait { w.quads.opened == 3 }
        kotlinx.coroutines.runBlocking { w.session.watch(false).join() }
        w.quads.fc = null                                                       // held by another app, or gone under the question
        w.session.feel()
        wait { !seen("heat") }
    }

    @Test
    fun `a save says the temperature itself, and leaving the screen lets the quad go with the erase still on offer`() {
        val fc = quad(44)
        show()
        wait { "its log will be saved" in text("quad") }
        click("start")
        wait { seen("erase") }
        wait { "44 °C" in text("heat") }                                        // read by the save, on its own line
        assertEquals(1, w.quads.opened)
        fc.temps = mutableListOf(46)
        w.session.feel()
        wait { "46 °C" in text("heat") }
        assertEquals(1, w.quads.opened)                                         // asked on the line the saved log keeps open
        kotlinx.coroutines.runBlocking { w.session.watch(false).join() }
        assertTrue(fc.closed)                                                   // left: the Betaflight app may have the quad now
        assertTrue(seen("erase"))                                               // and the erase is still on offer
        kotlinx.coroutines.runBlocking { w.session.watch(true) }                // back
        wait { w.quads.opened == 2 && w.quads.lines == 1 }                      // the temperature on a line of its own again
        val reads = fc.asked.count { it.startsWith("read") }
        click("erase")                                                          // that line makes way for the erase's
        wait { seen("erase-status") && "flash is erased" in text("erase-status") }
        kotlinx.coroutines.runBlocking { w.session.watch(false).join() }
        assertEquals(listOf("read@0+4096", "read@${flightLog.size - 4096}+4096"), fc.asked.filter { it.startsWith("read") }.drop(reads))   // on a new line, where the flash still held the log
        assertEquals(0, fc.flash.size)
        assertEquals(0, w.quads.lines)
    }

    /** A saved log's erase on offer, the screen left since: the quad's line was let go. */
    private fun savedAndLeft(): org.acroscope.companion.core.FakeFc {
        val fc = saved()
        kotlinx.coroutines.runBlocking { w.session.watch(false).join() }
        assertTrue(fc.closed)
        fc.closed = false
        return fc
    }

    @Test
    fun `an erase after the screen was left erases nothing when the quad's flash was written since`() {
        val fc = savedAndLeft()
        fc.flash = flightLog + ByteArray(500) { 7 }                             // flown again meanwhile: more log on it
        click("erase")
        wait { seen("erase-status") && "nothing was erased: the quad's flash no longer holds the log that was saved" in text("erase-status") }
        assertFalse(erased in fc.asked)
        assertTrue(fc.closed)                                                   // the line opened to look is let go
        wait { !seen("erase") && "OTTO: its log will be saved" in text("quad") }   // and the new log is there to save
        tag("start").assertIsEnabled()
    }

    @Test
    fun `an erase after the screen was left goes only to the quad by its serial number`() {
        val first = savedAndLeft()
        val other = org.acroscope.companion.core.FakeFc(flightLog)              // even with the same log on it
        w.quads.fc = other
        w.quads.now = QuadState.Ready("OTTO", "/dev/bus/usb/001/002", serial = "2F0031000B51")   // a replug gets the same place on the phone
        click("erase")
        wait { seen("erase-status") && "nothing was erased: this is not the quad whose log was saved" in text("erase-status") }
        assertEquals(1, w.quads.opened)                                         // not even opened
        assertFalse(erased in first.asked || erased in other.asked)
        wait { !seen("erase") }
    }

    @Test
    fun `an erase after the screen was left needs the quad there to talk to`() {
        savedAndLeft()
        w.quads.now = QuadState.None                                            // pulled, and the phone has not said so yet
        click("erase")
        wait { seen("erase-status") && "nothing was erased: the quad is not there to talk to" in text("erase-status") }
        assertFalse(erased in w.quads.fc!!.asked)
    }

    @Test
    fun `a save that ends after the screen was left lets the quad go at once`() {
        val fc = quad(41)
        w.quads.now = QuadState.Ready("OTTO", "/dev/bus/usb/001/002", serial = "3A0047001851")
        show()
        wait { "its log will be saved" in text("quad") }
        kotlinx.coroutines.runBlocking { w.session.watch(false).join() }        // left as the collect's job starts
        w.session.collectNow(null) { false }
        assertTrue(fc.closed)
        wait { seen("erase") }
        fc.closed = false
        click("erase")
        wait { seen("erase-status") && "flash is erased" in text("erase-status") }
        assertEquals(2, w.quads.opened)
        assertEquals(0, fc.flash.size)
    }

    @Test
    fun `the quad's line says what is on its flash, and an empty one is nothing to start`() {
        val fc = quad(41)
        show()
        wait { "OTTO: its log will be saved" in text("quad") }                  // not asked yet
        w.session.feel()
        wait { "OTTO: its log (${Format.bytes(flightLog.size.toLong())}) will be saved" in text("quad") }
        tag("start").assertIsEnabled()
        fc.flash = ByteArray(0)
        w.session.feel()
        wait { "OTTO: its flash is empty, there is no log to save" in text("quad") }
        tag("start").assertIsNotEnabled()
        w.session.startCollect()                                                // asked for all the same: nothing runs
        assertEquals(emptyList(), w.runner.ran)
        w.card(FakeFile("VID00001.mov", movie(100)))                            // a card beside it is still something to collect
        w.session.lookAtCard()
        wait { "1 new clip" in text("card") }
        tag("start").assertIsEnabled()
        event("park")
        click("start")
        wait { seen("collect-status") && "1 clip collected" in text("collect-status") }
        assertEquals(listOf(Kind.CLIP), w.store.now.batches.single().items.map { it.kind })
        w.quads.now = QuadState.None
        w.session.lookAtQuad()
        wait { "no quad plugged in" in text("quad") }
        w.quads.now = QuadState.Ready("OTTO")                                   // plugged in again, or another quad
        w.session.lookAtQuad()
        wait { "OTTO: its log will be saved" in text("quad") }                  // what the last one said is forgotten
        tag("start").assertIsEnabled()
    }

    @Test
    fun `what was read of the flash is forgotten when the quad stops answering`() {
        val fc = quad(41)
        fc.flash = ByteArray(0)
        show()
        w.session.feel()
        wait { "its flash is empty" in text("quad") }
        w.quads.now = QuadState.None                                            // pulled, and the phone has not said so yet
        w.session.feel()
        wait { "OTTO: its log will be saved" in text("quad") }
        w.quads.now = QuadState.Ready("OTTO")
        w.session.feel()
        wait { "its flash is empty" in text("quad") }
        kotlinx.coroutines.runBlocking { w.session.watch(false).join() }
        w.quads.fc = null                                                       // held by another app
        w.session.feel()
        wait { "OTTO: its log will be saved" in text("quad") }
        tag("start").assertIsEnabled()                                          // Start is where the pilot hears why
    }

    @Test
    fun `a board without a flash is not called empty`() {
        val fc = quad(41)
        fc.flash = ByteArray(0)
        fc.present = false
        show()
        w.session.feel()
        wait { seen("heat") }
        assertTrue("OTTO: its log will be saved" in text("quad"), text("quad"))
        click("start")
        wait { seen("collect-status") && "this flight controller has no flash for logs" in text("collect-status") }
    }

    @Test
    fun `an erase that fails leaves the flash unknown, not empty`() {
        val fc = quad(41)
        show()
        wait { "its log will be saved" in text("quad") }
        click("start")
        wait { seen("erase") }
        fc.spoil = { command, reply -> if (command == org.acroscope.companion.core.Msp.DATAFLASH_SUMMARY) org.acroscope.companion.core.Msp.frame(command, ByteArray(3), '>') else reply }
        click("erase")
        wait { seen("erase-status") && "the flash was not erased" in text("erase-status") }
        wait { "OTTO: its log will be saved" in text("quad") }
        tag("start").assertIsEnabled()
    }

    @Test
    fun `a quad plugged in while the screen is there is asked at once`() {
        show()
        w.session.watch(true)
        Thread.sleep(300)                                                       // the first reading has found no quad; the next is WATCH_MS away
        quad(41)
        w.session.lookAtQuad()                                                  // plugged in, told by the phone
        rule.waitUntil(1500) { seen("heat") && "its log (" in text("quad") }
        kotlinx.coroutines.runBlocking { w.session.watch(false).join() }
    }

    @Test
    fun `a new collect makes the last erase old news`() {
        val fc = org.acroscope.companion.core.FakeFc(flightLog)
        w.quads.fc = fc
        w.quads.now = QuadState.Ready("OTTO")
        show()
        wait { "its log will be saved" in text("quad") }
        click("start")
        wait { seen("erase") }
        click("erase")
        wait { seen("erase-status") && "flash is erased" in text("erase-status") }
        w.quads.fc = org.acroscope.companion.core.FakeFc(flightLog)             // flown again, plugged in again, unseen by the app in between
        w.session.feel()                                                        // back on the screen, the quad is asked again
        wait { "its log (" in text("quad") }
        click("start")
        wait { seen("erase") }                                                  // a log is saved and the flash is not erased: nothing says it is
        assertFalse(seen("erase-status"))
    }

    @Test
    fun `a finished line goes when what it spoke of has moved on`() {
        w.card(FakeFile("VID00001.mov", movie(100)))
        w.paired()
        show()
        event("park")
        wait { seen("start") && "1 new clip" in text("card") }
        click("start")
        wait { seen("collect-status") && "1 clip collected" in text("collect-status") }
        click("upload")
        assertTrue("uploaded" in text("upload-status"), text("upload-status"))
        assertTrue("1 clip collected" in text("collect-status"))                // nothing moved: both lines stand
        w.card(FakeFile("VID00001.mov", movie(100)), FakeFile("VID00002.mov", movie(200)))
        w.session.lookAtCard()                                                  // the same card, looked at again
        wait { "1 new clip" in text("card") }
        assertTrue(seen("collect-status"))
        click("start")                                                          // a new collect: the last upload is old news
        bring("upload")
        assertFalse(seen("upload-status"))                                      // not "uploaded" under a batch that has not gone up
        assertTrue("1 clip collected" in text("collect-status"))
        w.cards.now = CardState.None
        w.session.lookAtCard()                                                  // the card is pulled: the line about it goes
        wait { "no card plugged in" in text("card") && !seen("collect-status") }
    }

    @Test
    fun `leaving the screen takes the lines the pilot has seen, and keeps what went wrong`() {
        collected()
        show()
        wait { seen("collect-status") && "2 clips collected" in text("collect-status") }
        w.session.upload.value = Work.Finished("uploaded: the server takes it from here", true)
        wait { seen("upload-status") || run { bring("upload"); seen("upload-status") } }
        w.session.left()
        wait { !seen("collect-status") && !seen("upload-status") }
        click("upload")                                                         // not paired: this one fails
        assertTrue("pair the app with the server first" in text("upload-status"))
        w.session.left()
        rule.waitForIdle()
        assertTrue("pair the app with the server first" in text("upload-status"))   // until the next try
    }

    @Test
    fun `a quad the app may not talk to yet is asked about`() {
        var asked = 0
        w.quads.now = QuadState.NeedsPermission("OTTO") { asked++ }
        show()
        wait { seen("allow-quad") }
        assertTrue("allow the app to talk to it" in text("quad"))
        tag("start").assertIsNotEnabled()
        click("allow-quad")
        assertEquals(1, asked)
    }

    @Test
    fun `a log that does not come off whole leaves the flash alone, and the card is still collected`() {
        val fc = org.acroscope.companion.core.FakeFc(flightLog)
        fc.spoil = { command, reply -> if (command == org.acroscope.companion.core.Msp.DATAFLASH_READ) org.acroscope.companion.core.Msp.frame(command, ByteArray(3), '>') else reply }
        w.quads.fc = fc
        w.quads.now = QuadState.Ready("OTTO")
        w.card(FakeFile("VID00001.mov", movie(100)))
        show()
        wait { "1 new clip" in text("card") && "its log will be saved" in text("quad") }
        click("start")
        wait { seen("collect-status") && "1 clip collected" in text("collect-status") }
        assertTrue("the log was not saved (a bad flash read at 0); the quad's flash is as it was" in text("collect-status"), text("collect-status"))
        assertEquals(listOf(Kind.CLIP), w.store.now.batches.single().items.map { it.kind })
        assertTrue(fc.closed)
        assertFalse(seen("erase"))                                              // nothing verified: no erase on offer
        assertEquals(flightLog.size, fc.flash.size)
        assertTrue(w.store.scratch.list().isNullOrEmpty())
        w.session.left()
        rule.waitForIdle()
        assertTrue("the log was not saved" in text("collect-status"))           // what went wrong is still there after a look elsewhere
        w.quads.now = QuadState.None
        w.session.lookAtQuad()
        wait { !seen("collect-status") }                                        // and goes with the quad it was about
    }

    @Test
    fun `an empty flash and an unplugged quad are said plainly`() {
        val fc = org.acroscope.companion.core.FakeFc(ByteArray(0))
        w.quads.fc = fc
        w.quads.now = QuadState.Ready("OTTO")
        show()
        wait { "its log will be saved" in text("quad") }
        click("start")
        wait { "OTTO's flash is empty" in text("collect-status") }
        assertTrue(fc.closed)
        assertEquals(emptyList(), w.store.now.batches)
        wait { "OTTO: its flash is empty, there is no log to save" in text("quad") }   // told by the save that found nothing
        tag("start").assertIsNotEnabled()
        w.quads.now = QuadState.None
        w.session.lookAtQuad()
        wait { "no quad plugged in" in text("quad") }
        tag("start").assertIsNotEnabled()
    }

    private fun collected(): String {
        w.card(FakeFile("VID00001.mov", movie(100)), FakeFile("VID00002.mov", movie(200)))
        w.store.update { it.copy(settings = it.settings.copy(event = "park")) }
        w.session.collectNow(TREE) { false }
        return w.store.now.batches.single().id
    }

    @Test
    fun `before it goes up a batch can lose a file, change its event and date, or be discarded`() {
        val id = collected()
        show()
        bring("batch-$id")
        click("remove-VID00001.mov")
        assertEquals(listOf("VID00002.mov"), w.store.now.batch(id)!!.items.map { it.name })
        assertFalse(File(w.store.dir(id), "VID00001.mov").exists())
        click("edit-$id")
        tag("edit-date").performTextClearance()
        tag("edit-date").performTextInput("12/11/2026")
        click("edit-save")
        assertEquals(today, w.store.now.batch(id)!!.date)                       // not a day: nothing changed, and the fields stay to be put right
        assertTrue(seen("edit-date"))
        assertTrue("the date is a day like" in w.session.note.value!!)
        tag("edit-date").performTextClearance()
        tag("edit-date").performTextInput("2026-12-11")
        tag("edit-event").performTextClearance()
        tag("edit-event").performTextInput("whoop race")
        assertTrue("2026-12-11 · whoop race" in text("edit-session"))
        click("edit-save")
        assertEquals("whoop race" to "2026-12-11", w.store.now.batch(id)!!.let { it.event to it.date })
        assertFalse(seen("edit-date"))
        click("edit-$id")
        click("edit-discard")
        assertNull(w.store.now.batch(id))
        assertFalse(seen("batch-$id"))
        assertFalse(seen("upload"))                                             // nothing waits: nothing to upload
    }

    @Test
    fun `a pending batch's tags and note are put right with its place`() {
        val id = collected()
        w.store.updateBatch(id) { it.copy(tags = listOf("race-practice"), note = "windy") }
        show()
        bring("batch-$id")
        assertTrue("race-practice · windy" in text("said-$id"), text("said-$id"))
        click("edit-$id")
        assertEquals("race-practice" to "windy", typed("edit-tags") to typed("edit-note"))
        tag("edit-tags").performTextReplacement("race-practice, " + "x".repeat(41))
        click("edit-save")
        assertTrue("a tag is one line" in w.session.note.value!!, w.session.note.value)
        assertTrue(seen("edit-tags"))                                           // refused: the fields stay to be put right
        assertEquals(listOf("race-practice"), w.store.now.batch(id)!!.tags)
        tag("edit-tags").performTextReplacement(" With Friends ,, gear-test, with friends")
        tag("edit-note").performTextReplacement("calm, new props")
        click("edit-save")
        assertEquals(listOf("With Friends", "gear-test") to "calm, new props", w.store.now.batch(id)!!.let { it.tags to it.note })   // each once, a comma between them
        assertFalse(seen("edit-tags"))
        assertTrue("With Friends · gear-test · calm, new props" in text("said-$id"), text("said-$id"))
        click("edit-$id")
        tag("edit-tags").performTextReplacement("")
        tag("edit-note").performTextReplacement("")
        click("edit-save")
        assertEquals(emptyList<String>() to "", w.store.now.batch(id)!!.let { it.tags to it.note })
        assertFalse(seen("said-$id"))                                           // nothing said of it: no line
    }

    @Test
    fun `what joined a batch while its fields were open stays when they are saved`() {
        val id = collected()
        w.store.updateBatch(id) { it.copy(tags = listOf("race"), note = "windy") }
        show()
        bring("batch-$id")
        click("edit-$id")
        bring("edit-save")
        tag("edit-tags").performTextReplacement("friends")
        w.store.updateBatch(id) { it.copy(tags = listOf("race", "gear"), note = "windy\nnew props") }
        rule.waitForIdle()
        assertEquals("friends" to "windy", typed("edit-tags") to typed("edit-note"))
        tag("edit-save").performClick()
        assertEquals(listOf("gear", "friends") to "windy\nnew props", w.store.now.batch(id)!!.let { it.tags to it.note })
    }

    @Test
    fun `upload hands the batches over, and their copies go when the server is done`() {
        val id = collected()
        w.paired()
        show()
        bring("upload")
        click("upload")
        assertEquals(listOf("upload", "follow"), w.runner.ran)                  // handed in by a press: looked in on afterwards all the same
        // what the batch is called and what it holds first, then the files, the sidecar again, the commit
        assertEquals(listOf("put $id import.json", "declare $id VID00001.mov", "declare $id VID00002.mov", "upload $id VID00001.mov", "upload $id VID00002.mov",
            "put $id import.json", "commit $id"), w.drop.calls.filter { !it.startsWith("batches") && it != "events" })
        wait { seen("sent-$id") }
        assertTrue("uploaded" in text("upload-status"), text("upload-status"))
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertTrue("waiting its turn" in text("status-$id"))
        assertTrue("kept on the phone until the server is done" in text("kept-$id"), text("kept-$id"))
        assertTrue(File(w.store.dir(id), "VID00001.mov").exists())
        w.drop.statuses[id] = ServerStatus("failed", error = "ValueError: VID00002.mov: no video stream")
        bring("check")
        click("check")
        wait { seen("retry-$id") }
        assertTrue("no video stream" in text("status-$id"), text("status-$id"))
        click("retry-$id")
        wait { "retry $id" in w.drop.calls && w.store.now.batch(id)!!.server?.status == "pending" }   // asked, and the answer is in the store
        w.drop.statuses[id] = ServerStatus("done", "$today-park", null, listOf("${today}_001", "${today}_002"), emptyList())
        click("check")
        wait { w.store.now.batch(id)!!.stage == Stage.DONE }
        assertFalse(w.store.dir(id).exists())                                   // the server has it: the phone's copy is gone
        wait { "done: 2 clips" in text("status-$id") }
        assertFalse(seen("kept-$id"))                                           // its copy is gone: nothing is kept
        assertFalse("park" in text("status-$id"), text("status-$id"))           // the session is the line above it
        assertFalse(seen("retry-$id"))
        rule.onNodeWithText("$today · park", useUnmergedTree = true).assertExists()        // its day and its place
        // a session keyed by its date and an id is said by its place: the line above it again, whatever its case
        val done = w.store.now.batch(id)!!.server!!
        w.drop.statuses[id] = done.copy(session = "$today-s0123456789", place = "Park")
        click("check")
        wait { w.store.now.batch(id)!!.server?.place == "Park" }
        assertEquals("done: 2 clips", text("status-$id").removeSurrounding("[", "]"))
        w.drop.statuses[id] = done.copy(session = "$today-s0123456789", place = "field")                // placed elsewhere since: said
        click("check")
        wait { "done: 2 clips in $today · field" in text("status-$id") }
    }

    @Test
    fun `uploading by itself is a switch, there once the app is paired`() {
        val id = collected()
        show()
        bring("upload")
        assertFalse(seen("by-itself-upload"))                                   // off: nothing said
        settings()
        assertFalse(seen("auto"))                                               // not paired: nothing to switch on
        w.paired()
        wait { seen("auto") }
        assertEquals(emptyList(), w.runner.ran)
        click("auto")
        assertTrue(w.store.now.settings.autoUpload)
        assertEquals(listOf("auto"), w.runner.ran)                              // a batch waits: an unattended run is asked for at once
        click("settings-done")
        wait { !seen("auto") }
        assertTrue("goes up by itself" in text("by-itself-upload"))            // what waits says it, the switch out of the way
        settings()
        click("auto")
        assertFalse(w.store.now.settings.autoUpload)
        assertEquals(listOf("auto"), w.runner.ran)                              // off: nothing more is asked for
        w.runner.ran.clear()
        w.store.update { it.copy(settings = it.settings.copy(autoUpload = true)) }
        w.card(FakeFile("VID00003.mov", movie(50)))
        w.session.collectNow(TREE) { false }                                    // switched on, and something new was collected
        assertEquals(listOf("auto"), w.runner.ran)
        w.runner.ran.clear()
        w.session.uploadNow { false }                                           // handed in: now it is the server's turn, to be looked in on
        assertEquals(listOf("follow"), w.runner.ran)
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
    }

    @Test
    fun `an upload that cannot go says why in the pilot's words`() {
        val id = collected()
        show()
        bring("upload")
        click("upload")
        assertTrue("pair the app with the server first (Settings, the gear at the top)" in text("upload-status"), text("upload-status"))   // where that is
        w.paired()
        for ((failure, said) in listOf(java.io.IOException("no route to host") to "the server could not be reached (no route to host); Upload goes on from where it stopped",
            org.acroscope.companion.core.DropException(401, "this door takes a paired device's token") to "pair it again (Settings, the gear at the top)",
            org.acroscope.companion.core.DropException(507, "the drop is full: 1 of 2 bytes") to "no room right now: the drop is full")) {
            w.drop.fail = failure
            click("upload")
            assertTrue(said in text("upload-status"), text("upload-status"))
            assertEquals(Scheme.error, colour("upload-status"))                 // the pilot's to put right, or to press Upload again
            assertEquals(Stage.PENDING, w.store.now.batch(id)!!.stage)
        }
        w.drop.fail = null
        w.session.uploadNow { true }                                            // stopped under way: said as it was, in red (WorkManager runs a stopped job again; the line does not say so)
        wait { "[stopped; Upload goes on from where it stopped]" in text("upload-status") }
        assertEquals(Scheme.error, colour("upload-status"))
        w.store.update { it.copy(settings = it.settings.copy(autoUpload = true)) }
        w.drop.fail = java.io.IOException("Software caused connection abort")
        click("upload")                                                         // with uploading by itself on, the next step is the app's
        assertTrue("[paused: the server could not be reached (Software caused connection abort); it goes on by itself]" in text("upload-status"), text("upload-status"))
        w.drop.fail = null
        click("upload")
        wait { seen("sent-$id") }
    }

    @Test
    fun `with uploading by itself on, a run cut short is a pause in the screen's own colour, and what the pilot must do stays red`() {
        val id = collected()
        w.paired()
        w.store.update { it.copy(settings = it.settings.copy(autoUpload = true)) }
        show()
        bring("upload")
        w.drop.fail = java.io.IOException("Software caused connection abort")   // the phone dozed and took the network away
        w.session.uploadNow { false }                                           // as the job by itself runs it
        wait { seen("upload-status") }
        assertTrue("[paused: the server could not be reached (Software caused connection abort); it goes on by itself]" in text("upload-status"), text("upload-status"))
        assertEquals(Scheme.onSurface, colour("upload-status"))
        w.drop.fail = null
        w.session.uploadNow { true }                                            // the phone stopped the job
        wait { "paused by the phone" in text("upload-status") }
        assertTrue("[paused by the phone; it goes on by itself]" in text("upload-status"), text("upload-status"))
        assertEquals(Scheme.onSurface, colour("upload-status"))
        assertFalse("Wi-Fi" in text("upload-status"))                           // it may never have left it; when it goes on is the line under this one
        assertTrue("goes up by itself on Wi-Fi that costs nothing" in text("by-itself-upload"))
        w.session.left()                                                        // nothing went wrong: seen, it goes with the screen
        wait { !seen("upload-status") }
        w.refused(401, "this door takes a paired device's token")
        w.session.uploadNow { false }
        wait { seen("upload-status") }
        assertTrue("pair it again" in text("upload-status"), text("upload-status"))
        assertEquals(Scheme.error, colour("upload-status"))                     // only the pilot can put this right
        w.refused(507, "the drop is full: 1 of 2 bytes")
        w.session.uploadNow { false }
        wait { "no room right now" in text("upload-status") }
        assertEquals(Scheme.error, colour("upload-status"))                     // tried again by itself, and still worth a look
        assertEquals(Stage.PENDING, w.store.now.batch(id)!!.stage)
    }

    @Test
    fun `the app is paired with a pasted code, and told why a code does not do`() {
        show()
        assertFalse(seen("pair"))                                               // in the settings
        settings()
        assertTrue("not paired with a server" in text("paired"), text("paired"))
        click("pair")
        tag("pair-code").performTextInput("https://drop.example.org/config#devices")
        click("pair-ok")
        wait { seen("note") }
        assertTrue("not a pairing code" in text("note"))
        assertNull(w.store.now.settings.pairing)
        click("pair")
        tag("pair-code").performTextInput(CODE)
        click("pair-ok")
        wait { w.store.now.settings.device == "field phone" }
        assertEquals("https://drop.example.org" to "sII2Bs1adMHfku5e1T3FYIh9W1U7m8OASln7pIJCU08", w.pairings.first().let { it.url to it.token })
        wait { "paired as field phone" in text("paired") }
        assertEquals("https://drop.example.org", text("paired-url").removeSurrounding("[", "]"))
        assertFalse(seen("pair-code"))                                          // the field goes on the press
        assertFalse(seen("unpaired"))
        assertTrue(seen("auto"))                                                // and what pairing allows is there to switch
        assertTrue("paired as field phone" in text("note"))
        rule.onNodeWithTag("pair").assertTextContains("Pair again")
        click("pair")
        wait { seen("pair-code") }
        click("settings-done")                                                  // closed with the settings
        settings()
        assertFalse(seen("pair-code"))
        click("pair")
        wait { seen("pair-code") }
        click("settings")                                                       // and with the gear
        wait { !seen("settings-done") }
        settings()
        assertFalse(seen("pair-code"))
    }

    @Test
    fun `a code opened as a link is asked about before it pairs, and a revoked one is refused`() {
        show()
        settings()
        click("pair")                                                           // the field open as the link comes in
        wait { seen("pair-code") }
        w.session.pairRequest.value = CODE
        wait { seen("pair-host") }
        assertTrue("https://drop.example.org" in text("pair-host"))
        assertNull(w.store.now.settings.pairing)                                // nothing yet: the pilot has not said yes
        w.refused(401, "this door takes a paired device's token")
        tag("pair-yes").performClick()
        wait { seen("note") }
        assertTrue("does not take this code" in text("note"), text("note"))
        assertNull(w.store.now.settings.pairing)
        assertFalse(seen("pair-host"))
        assertTrue(seen("pair-code"))                                           // not paired: the field stays for another code
        w.drop.fail = null
        w.session.pairRequest.value = CODE
        wait { seen("pair-yes") }
        tag("pair-yes").performClick()
        wait { w.store.now.settings.device == "field phone" }
        wait { !seen("pair-code") }                                             // paired: the field goes
    }

    @Test
    fun `a link's code is shown as it would pair, and one that would not pair cannot be said yes to`() {
        show()
        val token = "sII2Bs1adMHfku5e1T3FYIh9W1U7m8OASln7pIJCU08"
        w.session.pairRequest.value = "acroscope://pair?url=https%3A%2F%2Fdrop.example.org%2F&token=$token"
        wait { seen("pair-host") }
        assertEquals("https://drop.example.org", text("pair-host").removeSurrounding("[", "]"))   // what pairing would take, said the same way
        tag("pair-yes").assertIsEnabled()
        for ((code, why) in listOf("acroscope://pair?url=https%3A%2F%2Fdrop.example.org&token=$token&url=https%3A%2F%2Fother.example.org" to "twice", "acroscope://pair?url=%&token=$token" to "damaged")) {
            w.session.pairRequest.value = code
            wait { why in text("pair-host") }
            tag("pair-yes").assertIsNotEnabled()
        }
        assertEquals(emptyList(), w.pairings)
    }

    @Test
    fun `sizes are said as the rest of the app says them`() {
        collected()
        show()
        bring("upload")
        val id = w.store.now.batches.single().id
        assertEquals("2 clips, ${Format.bytes((movie(100).size + movie(200).size).toLong())}", text("contents-$id").removeSurrounding("[", "]"))   // as the screen says it
    }

    /** What the app does by itself, switched on as given and everything else as it was. */
    private fun byItself(erase: Boolean = false, free: Boolean = false) =
        w.store.update { it.copy(settings = it.settings.copy(autoErase = erase, autoFree = free)) }

    @Test
    fun `with erase by itself on, start saves the log, then erases the flash on the same line before it copies the clips`() {
        byItself(erase = true)
        val fc = org.acroscope.companion.core.FakeFc(flightLog)
        w.quads.fc = fc
        w.quads.now = QuadState.Ready("OTTO", "/dev/bus/usb/001/002", serial = "3A0047001851")
        w.card(FakeFile("VID00001.mov", movie(100)))
        show()
        wait { "its log will be saved" in text("quad") }
        click("start")
        wait { seen("collect-status") && "collected" in text("collect-status") }
        val lines = text("collect-status").removeSurrounding("[", "]").lines()
        assertEquals(3, lines.size, lines.toString())
        assertTrue(lines[0].startsWith("log saved"), lines[0])
        assertEquals(listOf("the quad's flash is erased", "1 clip collected"), lines.drop(1))   // said once, where the notification says it too
        assertTrue((w.session.collect.value as Work.Finished).ok)               // and as what went well
        assertEquals(0, fc.flash.size)
        assertEquals(1, w.quads.opened)                                         // the save's own line, let go after
        assertTrue(fc.closed)
        assertEquals(1, w.store.now.batches.single().items.count { it.kind == Kind.LOG })   // the log stays on the phone
        wait { "OTTO: its flash is empty" in text("quad") }
        assertFalse(seen("erase"))
        assertFalse(seen("erase-status"))
    }

    @Test
    fun `while the flash is erased by itself the screen says to keep the quad plugged in, and the erase button is off`() {
        byItself(erase = true)
        val fc = quad(41)
        fc.eraseNeverEnds = true
        show()
        wait { "its log will be saved" in text("quad") }
        val collecting = kotlin.concurrent.thread { w.session.collectNow(null) { false } }
        try {
            wait { seen("erase-warning") }
            assertTrue("keep it plugged in" in text("erase-warning"), text("erase-warning"))
            assertEquals("log saved, erasing the quad's flash", text("collect-status").removeSurrounding("[", "]"))
            bring("erase")
            tag("erase").assertIsNotEnabled()
        } finally {
            fc.eraseNeverEnds = false
            collecting.join()
        }
        wait { !seen("erase-warning") && "the quad's flash is erased" in text("collect-status") }
    }

    @Test
    fun `an erase asked for while the erase by itself runs is not a second one`() {
        byItself(erase = true)
        val fc = quad(41)
        fc.eraseNeverEnds = true
        show()
        wait { "its log will be saved" in text("quad") }
        val collecting = kotlin.concurrent.thread { w.session.collectNow(null) { false } }
        try {
            wait { seen("erase-warning") }
            val tap = w.session.eraseQuad()                                     // the pilot's tap, as the save ended
            wait { tap.isCompleted }                                            // turned away at once: one erase at a time
            assertTrue(w.session.erase.value is Work.Running)                   // and the erase under way still says so
            assertTrue(seen("erase-warning"))
        } finally {
            fc.eraseNeverEnds = false
            collecting.join()
        }
        assertEquals(1, fc.asked.count { it == erased })
        assertEquals(1, w.quads.opened)                                         // no line opened to look at the flash again
        val said = w.session.collect.value as Work.Finished
        assertEquals("the quad's flash is erased", said.message.lines().last())
        assertTrue(said.ok)
        assertEquals(Work.Idle, w.session.erase.value)
    }

    @Test
    fun `an erase by itself after the screen was left goes out on a new line, to a flash that still holds the log`() {
        byItself(erase = true)
        val fc = quad(41)
        w.quads.now = QuadState.Ready("OTTO", "/dev/bus/usb/001/002", serial = "3A0047001851")
        show()
        wait { "its log will be saved" in text("quad") }
        kotlinx.coroutines.runBlocking { w.session.watch(false).join() }        // the screen switched off as the job starts
        val said = w.session.collectNow(null) { false }
        assertTrue(said.ok, said.message)
        assertEquals("the quad's flash is erased", said.message.lines().last())
        assertEquals(2, w.quads.opened)                                         // the save's line let go, a new one for the erase
        assertEquals(listOf("read@0+4096", "read@${flightLog.size - 4096}+4096"), fc.asked.filter { it.startsWith("read") }.takeLast(2))   // the flash still held the log
        assertTrue(fc.asked.indexOf(erased) > fc.asked.lastIndexOf("read@0+4096"), fc.asked.toString())
        assertEquals(0, fc.flash.size)
        assertEquals(0, w.quads.lines)
    }

    @Test
    fun `an erase by itself that cannot start says why, as a failure`() {
        byItself(erase = true)
        val fc = quad(41)
        show()
        wait { "its log will be saved" in text("quad") }
        val said = w.session.collectNow(null) {                                 // the saved log taken off the phone before the erase began
            if (w.store.now.batches.isNotEmpty()) w.store.update { it.copy(batches = emptyList()) }
            false
        }
        assertFalse(erased in fc.asked)
        assertFalse(said.ok)
        assertEquals("nothing was erased: the saved log was taken off the phone", said.message.lines().last())
    }

    @Test
    fun `while the clips copy after an erase by itself, the quad's line says its flash is empty`() {
        byItself(erase = true)
        quad(41)
        val release = java.util.concurrent.CountDownLatch(1)
        val data = movie(100)
        w.card(object : org.acroscope.companion.core.CardFile {                // a clip that comes off the card when let
            override val name = "VID00001.mov"
            override val size = data.size.toLong()
            override val modified = 1000L
            override fun open(): java.io.InputStream = java.io.ByteArrayInputStream(data).also { release.await() }
        })
        show()
        wait { "its log will be saved" in text("quad") }
        val collecting = kotlin.concurrent.thread { w.session.collectNow(TREE) { false } }
        try {
            wait { "OTTO: its flash is empty" in text("quad") }
            assertFalse(seen("erase"))                                          // no erase offered for a flash erased
        } finally {
            release.countDown()
            collecting.join()
        }
    }

    @Test
    fun `an erase by itself that fails says so in the collect's line, and the log stays saved`() {
        byItself(erase = true)
        val fc = quad(41)
        fc.spoil = { command, reply -> if (command == org.acroscope.companion.core.Msp.DATAFLASH_SUMMARY && erased in fc.asked) org.acroscope.companion.core.Msp.frame(command, ByteArray(3), '>') else reply }
        show()
        wait { "its log will be saved" in text("quad") }
        click("start")
        wait { seen("collect-status") && "the flash was not erased" in text("collect-status") }
        assertTrue(text("collect-status").removeSurrounding("[", "]").startsWith("log saved"), text("collect-status"))
        assertFalse((w.session.collect.value as Work.Finished).ok)              // shown as what went wrong
        assertEquals(1, w.store.now.batches.single().items.size)
        wait { "OTTO: its log will be saved" in text("quad") }                  // not known to be empty
    }

    @Test
    fun `a collect stopped as its log came in leaves the erase to the pilot`() {
        byItself(erase = true)
        val fc = quad(41)
        show()
        wait { "its log will be saved" in text("quad") }
        w.session.collectNow(null) { w.store.now.batches.isNotEmpty() }        // the job told to stop once the log is in
        assertFalse(erased in fc.asked)
        wait { seen("erase") }                                                  // still on offer
    }


    /** The log's lines as the screen shows them, from the top. */
    private fun logLines(): List<String> = rule.onNodeWithTag("log-lines").onChildren().fetchSemanticsNodes()
        .map { n -> n.config[androidx.compose.ui.semantics.SemanticsProperties.Text].joinToString("") { it.text } }

    private fun openLog() {
        if (!seen("log-open")) settings()
        click("log-open")
        wait { seen("log-lines") }
    }

    @Test
    fun `the activity log is behind the gear, in the list's place, the newest line first, and back returns to the screen as it was`() {
        w.card(FakeFile("VID00001.mov", movie(100)))
        show()
        assertFalse(seen("log-open"))                                           // nothing of it on the screen itself
        settings()
        click("log-open")
        wait { seen("log-lines") }
        assertFalse(seen("list"))
        assertFalse(seen("log-empty"))
        assertTrue(logLines().single().endsWith("card COBRA: 1 new clip (176 B), 0 collected before, 0 the server has (0 B), read only"), logLines().toString())
        tag("log-back").performClick()
        wait { seen("list") }
        assertFalse(seen("log-lines"))
        assertTrue(seen("settings-done"))                                       // the settings still open, as they were left
        click("start")
        wait { w.session.collect.value is Work.Finished }
        openLog()
        val lines = logLines()
        assertTrue(lines.first().endsWith("card COBRA: 0 new clips (0 B), 1 collected before, 0 the server has (0 B), read only"), lines.toString())   // the newest on top
        val at = listOf("collect ended: 1 clip collected", "collected VID00001.mov (176 B) into batch ", "collect started: the card's clips", "card COBRA: 1 new clip").map { what -> lines.indexOfFirst { what in it } }
        assertEquals(at.sorted(), at, lines.toString())
        assertTrue(at.none { it < 0 }, lines.toString())
        assertTrue(lines.all { Regex("\\d{4}-\\d\\d-\\d\\d \\d\\d:\\d\\d:\\d\\d .+").matches(it) }, lines.toString())       // each with its time
    }

    @Test
    fun `a line said while the log is shown comes onto it, on top`() {
        show()
        openLog()
        assertTrue(seen("log-empty"))                                           // nothing done yet: said so
        assertEquals(emptyList(), logLines())
        w.session.setAutoErase(true)
        wait { !seen("log-empty") }
        assertTrue(logLines().single().endsWith("erase the quad by itself switched on"))
        w.session.setAutoErase(false)
        wait { logLines().size == 2 }
        assertTrue(logLines().first().endsWith("erase the quad by itself switched off"))
    }

    @Test
    fun `share hands on the whole log as text, with what the app is first, the server by its host name, and never the token or where it was flown`() {
        kotlinx.coroutines.runBlocking { w.session.pair(CODE).join() }
        w.store.update { it.copy(settings = it.settings.copy(event = "the hidden meadow")) }
        w.card(FakeFile("VID00001.mov", movie(100)))
        show()
        click("start")
        wait { w.session.collect.value is Work.Finished }
        w.drop.fail = java.io.IOException("Failed to connect to drop.example.org/203.0.113.7:443")
        click("upload")
        wait { w.session.upload.value is Work.Finished }
        openLog()
        assertEquals(emptyList(), shared)
        tag("log-share").performClick()
        val text = shared.single()
        val lines = text.trimEnd().lines()
        assertTrue(lines.first().startsWith("acroscope companion ${BuildConfig.VERSION_NAME} on Android "), lines.first())
        assertEquals(w.graph.log.lines.value, lines.drop(1))                    // then every line, the oldest first, as the log has them
        assertTrue(lines.any { it.endsWith("paired with drop.example.org") }, text)
        assertTrue(lines.any { "collected VID00001.mov (176 B) into batch ${w.store.now.batches.single().id}" in it }, text)
        assertTrue(lines.any { it.endsWith("upload run ended: the server could not be reached: Failed to connect to drop.example.org") }, text)
        for (never in listOf(org.acroscope.companion.core.Pairing.parse(CODE).token, "acroscope://pair?url", "https://", "203.0.113.7", ":443", "the hidden meadow"))
            assertFalse(never in text, "$never in:\n$text")
    }

    @Test
    fun `the phone's own back leaves the log and not the app`() {
        show()
        openLog()
        rule.runOnUiThread { back!!.onBackPressed() }
        wait { seen("list") }
        assertFalse(seen("log-lines"))
        assertTrue(seen("settings-done"))
    }

    @Test
    fun `a note being typed is kept when the log is opened over it`() {
        w.paired()
        show()
        click("day-note")
        tag("day-note").performTextInput("gusty, new props")
        assertEquals("", w.store.now.settings.noteOn(today))                    // not at every letter
        openLog()
        assertEquals("gusty, new props", w.store.now.settings.noteOn(today))
        tag("log-back").performClick()
        wait { seen("list") }
        assertEquals("gusty, new props", typed("day-note"))
    }

    @Test
    fun `once paired, the settings offer to let the app run in the background, and say when the phone does`() {
        show()
        settings()
        assertFalse(seen("background"))                                         // unpaired nothing goes up
        w.paired()
        wait { seen("background") }
        assertTrue("holds back an upload by itself" in text("background"), text("background"))
        click("background-ask")
        assertEquals(1 to 0, backgroundAsked to appSettingsOpened)              // the phone's own question; the answer is the pilot's
        assertTrue(seen("background-ask"))                                      // nothing changed until the phone says so
        w.background = true
        w.session.lookAtBackground()                                            // as when the question closes
        wait { seen("background-settings") }
        assertFalse(seen("background-ask"))
        assertTrue("the phone lets the app run in the background" in text("background"), text("background"))
        click("background-settings")                                            // where it is taken back
        assertEquals(1 to 1, backgroundAsked to appSettingsOpened)
        w.background = false
        w.session.lookAtBackground()
        wait { seen("background-ask") }
    }

    @Test
    fun `the settings hold what the app does by itself, freeing the card once paired and erasing the quad always`() {
        show()
        assertFalse(seen("auto-erase"))                                         // out of the way until asked for
        bring("start")
        assertFalse(seen("by-itself"))                                          // nothing by itself: nothing said
        settings()
        click("settings")                                                       // the gear closes them too
        wait { !seen("settings-done") }
        settings()
        assertFalse(seen("auto-free"))                                          // unpaired nothing goes up, so nothing on a card is done
        assertTrue("Once paired with a server" in text("unpaired"), text("unpaired"))
        click("auto-erase")
        wait { w.store.now.settings.autoErase }
        click("settings-done")
        wait { !seen("auto-erase") }
        assertEquals("Start also erases the quad's flash once its log is saved", text("by-itself").removeSurrounding("[", "]"))
        w.paired()
        settings()
        click("auto-free")
        wait { w.store.now.settings.autoFree }
        click("auto-erase")
        wait { !w.store.now.settings.autoErase }
        assertFalse(w.store.now.settings.autoUpload)                            // each switch its own
        click("settings-done")
        wait { !seen("auto-free") }
        assertEquals("Start also deletes from the card the clips the server has", text("by-itself").removeSurrounding("[", "]"))
        settings()
        click("auto-erase")
        click("auto-free")
        wait { w.store.now.settings.autoErase && !w.store.now.settings.autoFree }
        click("auto-free")
        click("settings-done")
        wait { !seen("auto-free") }
        assertEquals("Start also erases the quad's flash once its log is saved, and deletes from the card the clips the server has", text("by-itself").removeSurrounding("[", "]"))
    }

    /** The clips of [upAndWaiting] and a third, new one: something for Start to collect. */
    private fun upWaitingAndNew(writable: Boolean): Triple<FakeFile, FakeFile, FakeFile> {
        val (up, waiting) = upAndWaiting(writable)
        val new = FakeFile("VID00003.mov", movie(80))
        w.card(up, waiting, new, writable = writable)
        return Triple(up, waiting, new)
    }

    @Test
    fun `with free by itself on, start deletes from the card the clips the server has once it collected the new ones`() {
        val (up, waiting, _) = upWaitingAndNew(writable = true)
        w.paired()
        byItself(free = true)
        show()
        assertFalse(up.deleted)                                                 // a look at the card deletes nothing
        assertEquals(0, up.tries)
        click("start")
        wait { seen("collect-status") && "from the card" in text("collect-status") }
        assertEquals(listOf("1 clip collected", "deleted 1 clip (${Format.bytes(up.size)}) from the card"), text("collect-status").removeSurrounding("[", "]").lines())
        assertTrue(up.deleted)
        assertFalse(waiting.deleted)                                            // still to go up: it stays
        assertEquals(1, w.store.now.pending.single().items.count { it.name == "VID00003.mov" })
        assertTrue((w.session.collect.value as Work.Finished).ok)
        assertFalse(seen("free-status"))                                        // said once, in the collect's line
        wait { !seen("free-note") }
    }

    @Test
    fun `free by itself needs changes to the card allowed, and says so`() {
        val (up, _, _) = upWaitingAndNew(writable = false)
        w.paired()
        byItself(free = true)
        show()
        click("start")
        wait { seen("collect-status") && "collected" in text("collect-status") }
        assertEquals(listOf("1 clip collected", "the card was not freed: changes to it were not allowed (Allow changes to the card, then Free the card…)"),
            text("collect-status").removeSurrounding("[", "]").lines())         // the switch's promise not kept: said, as a failure
        assertFalse((w.session.collect.value as Work.Finished).ok)
        assertEquals(0, up.tries)
        assertTrue(seen("allow-changes"))
    }

    @Test
    fun `free by itself with nothing on the card the server has says nothing of it`() {
        w.card(FakeFile("VID00001.mov", movie(100)))                            // and changes to it not allowed: nothing to free all the same
        w.paired()
        byItself(free = true)
        val said = w.session.collectNow(TREE) { false }
        assertEquals("1 clip collected", said.message)
        assertTrue(said.ok)
    }

    @Test
    fun `a start with nothing new on the card neither reads it nor frees it`() {
        val (up, _) = upAndWaiting(writable = true)                             // one clip done, one waiting to go up, nothing new
        w.paired()
        byItself(free = true)
        quad(41)
        show()
        wait { "its log will be saved" in text("quad") && "nothing new" in text("card") }
        click("start")                                                          // for the quad's log
        wait { seen("collect-status") && "log saved" in text("collect-status") }
        assertEquals(1, text("collect-status").removeSurrounding("[", "]").lines().size, text("collect-status"))   // and nothing about the card
        assertEquals(0, up.tries)
        val said = w.session.collectNow(TREE) { false }                         // a card read that found nothing new
        assertEquals("0 clips collected", said.message)
        assertEquals(0, up.tries)
    }

    @Test
    fun `the card is freed by itself only when it is the card the collect read`() {
        val (up, waiting) = upAndWaiting(writable = true)
        val other = android.net.Uri.parse("content://com.android.externalstorage.documents/tree/5678-EF01%3A")
        val data = movie(80)
        w.card(up, waiting, object : org.acroscope.companion.core.CardFile {    // a new clip, and as it comes off the card is swapped
            override val name = "VID00003.mov"
            override val size = data.size.toLong()
            override val modified = 1000L
            override fun open(): java.io.InputStream {
                w.cards.now = CardState.Ready("OTHER", other, writable = true)
                return java.io.ByteArrayInputStream(data)
            }
        }, writable = true)
        w.paired()
        byItself(free = true)
        val said = w.session.collectNow(TREE) { false }
        assertEquals(0, up.tries)
        assertEquals(listOf("1 clip collected", "the card was not freed: the card it collected could not be read again"), said.message.lines())
        assertFalse(said.ok)
    }

    @Test
    fun `the same card allowed again under its own folder is still the card the collect read`() {
        val (up, waiting) = upAndWaiting(writable = false)
        val dcim = android.net.Uri.parse("content://com.android.externalstorage.documents/tree/1234-ABCD%3ADCIM")
        val data = movie(80)
        w.card(up, waiting, object : org.acroscope.companion.core.CardFile {    // a new clip; as it comes off, changes are allowed on DCIM
            override val name = "VID00003.mov"
            override val size = data.size.toLong()
            override val modified = 1000L
            override fun open(): java.io.InputStream {
                w.cards.now = CardState.Ready("COBRA", dcim, writable = true)
                return java.io.ByteArrayInputStream(data)
            }
        })
        w.paired()
        byItself(free = true)
        val said = w.session.collectNow(TREE) { false }
        assertTrue(up.deleted, said.message)
        assertTrue(said.ok, said.message)
    }

    @Test
    fun `the card is looked at again before it is freed by itself, for what the server finished meanwhile`() {
        val (up, _, _) = upWaitingAndNew(writable = true)
        val first = w.store.now.batches.single { b -> b.items.any { it.name == "VID00001.mov" } }.id
        w.store.updateBatch(first) { it.copy(stage = Stage.COMMITTED) }        // still with the server when the card was looked at
        w.paired()
        byItself(free = true)
        show()
        bring("add-log")
        assertFalse(seen("free-note"))
        w.store.updateBatch(first) { it.copy(stage = Stage.DONE) }             // done since, with no look at the card
        click("start")
        wait { seen("collect-status") && "from the card" in text("collect-status") }
        assertTrue(up.deleted)
    }

    @Test
    fun `a collect stopped once its clips are in frees nothing`() {
        val (up, _, _) = upWaitingAndNew(writable = true)
        w.paired()
        byItself(free = true)
        val said = w.session.collectNow(TREE) { w.store.now.pending.any { b -> b.items.any { it.name == "VID00003.mov" } } }
        assertEquals("1 clip collected", said.message)
        assertEquals(0, up.tries)
    }

    @Test
    fun `nothing is deleted by itself with the switch off, or after a collect that did not take all that was new`() {
        val (up, _, _) = upWaitingAndNew(writable = true)
        w.paired()
        show()
        click("start")                                                          // off
        wait { seen("collect-status") && "collected" in text("collect-status") }
        assertFalse(up.deleted)
        byItself(free = true)
        w.card(up, object : org.acroscope.companion.core.CardFile {             // on, with a new clip that will not come off
            override val name = "VID00004.mov"
            override val size = 100L
            override val modified = 1000L
            override fun open(): java.io.InputStream = throw java.io.IOException("the card stopped answering")
        }, writable = true)
        val said = w.session.collectNow(TREE) { false }
        assertTrue("the card stopped answering" in said.message, said.message)
        assertFalse(up.deleted)
        assertEquals(0, up.tries)
    }

    @Test
    fun `a clip the card will not let go by itself is named, as a failure`() {
        val (up, _, _) = upWaitingAndNew(writable = true)
        up.refuse = true
        w.paired()
        byItself(free = true)
        show()
        click("start")
        wait { seen("collect-status") && "not deleted" in text("collect-status") }
        assertTrue("VID00001.mov: the card would not let it go" in text("collect-status"), text("collect-status"))
        assertFalse((w.session.collect.value as Work.Finished).ok)
    }

    @Test
    fun `with the server shows the newest five batches, and the rest when asked`() {
        val ids = (1..7).map { n -> org.acroscope.companion.core.Names.batchId(java.time.LocalDateTime.of(2026, 12, n, 10, 0), kotlin.random.Random(n)) }
        w.store.update { s -> s.copy(batches = ids.map { org.acroscope.companion.core.Batch(it, "park", "2026-12-01", "2026-12-01T10:00:00+01:00", stage = Stage.DONE, server = ServerStatus("done")) }) }
        show()
        bring("check")
        assertEquals(ids.drop(2).reversed(), ids.reversed().filter { seen("sent-$it") })   // the newest five, newest first
        rule.onNodeWithTag("sent-more").assertTextContains("Show 2 more", substring = true)
        click("sent-more")
        wait { seen("sent-${ids[0]}") }
        assertTrue(seen("sent-${ids[1]}"))
        rule.onNodeWithTag("sent-more").assertTextContains("Show fewer")
        click("sent-more")                                                      // and fewer again
        wait { !seen("sent-${ids[0]}") }
    }

    @Test
    fun `with the server a batch it failed or is still on stays in sight, however old`() {
        val ids = (1..8).map { n -> org.acroscope.companion.core.Names.batchId(java.time.LocalDateTime.of(2026, 12, n, 10, 0), kotlin.random.Random(n)) }
        fun batch(id: String, stage: Stage, server: ServerStatus) = org.acroscope.companion.core.Batch(id, "park", "2026-12-01", "2026-12-01T10:00:00+01:00", stage = stage, server = server)
        w.store.update { s -> s.copy(batches = listOf(batch(ids[0], Stage.COMMITTED, ServerStatus("failed", error = "ValueError: no video stream")),
            batch(ids[1], Stage.COMMITTED, ServerStatus("pending"))) + ids.drop(2).map { batch(it, Stage.DONE, ServerStatus("done")) }) }
        show()
        bring("check")
        assertEquals(ids - ids[2], ids.filter { seen("sent-$it") })              // the newest five, and the two the server has not finished
        assertTrue(seen("retry-${ids[0]}"))                                     // what only the pilot can set right, in sight
        rule.onNodeWithTag("sent-more").assertTextContains("Show 1 more", substring = true)   // one done batch behind it
    }

    @Test
    fun `with five batches or fewer there is nothing more to show`() {
        val ids = (1..5).map { n -> org.acroscope.companion.core.Names.batchId(java.time.LocalDateTime.of(2026, 12, n, 10, 0), kotlin.random.Random(n)) }
        w.store.update { s -> s.copy(batches = ids.map { org.acroscope.companion.core.Batch(it, "park", "2026-12-01", "2026-12-01T10:00:00+01:00", stage = Stage.DONE, server = ServerStatus("done")) }) }
        show()
        bring("check")
        assertTrue(ids.all { seen("sent-$it") })
        assertFalse(seen("sent-more"))
    }

    @Test
    fun `while start frees the card by itself, it says so and the card's line says to keep it in`() {
        val (up, _, _) = upWaitingAndNew(writable = true)
        up.hold = java.util.concurrent.CountDownLatch(1)
        w.paired()
        byItself(free = true)
        show()
        val collecting = kotlin.concurrent.thread { w.session.collectNow(TREE) { false } }
        try {
            wait { up.tries == 1 }                                              // its delete under way, and held there
            wait { "keep it in" in text("card") }
            assertEquals("clips collected, freeing the card", text("collect-status").removeSurrounding("[", "]"))
        } finally {
            up.hold?.countDown()
            collecting.join()
        }
        wait { "deleted 1 clip" in text("collect-status") }
    }

    @Test
    fun `opening the settings keeps what is open further down the screen`() {
        val (up, _) = upAndWaiting(writable = true)
        show()
        click("free")
        wait { seen("free-ask") }
        val id = w.store.now.pending.single().id
        click("edit-$id")
        tag("edit-event").performTextClearance()
        tag("edit-event").performTextInput("whoop race")
        settings()
        bring("free-ask")                                                       // the question still asked
        assertTrue("whoop race" in text("edit-session"), text("edit-session"))  // and what was typed still there
        assertFalse(up.deleted)
    }

    @Test
    fun `a switch in the settings is its whole row, named by what it does`() {
        show()
        settings()
        bring("auto-erase")
        rule.onNodeWithTag("auto-erase").assertTextContains("Erase the quad by itself")   // what a screen reader says of it
            .assert(androidx.compose.ui.test.SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.Role, androidx.compose.ui.semantics.Role.Switch))
        rule.onNodeWithText("Erase the quad by itself").performClick()        // its words turn it too
        wait { w.store.now.settings.autoErase }
    }

    @Test
    fun `the settings, an open pairing field and the batches shown stay as they were when the phone turns`() {
        val ids = (1..7).map { n -> org.acroscope.companion.core.Names.batchId(java.time.LocalDateTime.of(2026, 12, n, 10, 0), kotlin.random.Random(n)) }
        w.store.update { s -> s.copy(batches = ids.map { org.acroscope.companion.core.Batch(it, "park", "2026-12-01", "2026-12-01T10:00:00+01:00", stage = Stage.DONE, server = ServerStatus("done")) }) }
        val turn = androidx.compose.ui.test.junit4.StateRestorationTester(rule)
        turn.setContent { Screen(w.graph, openCard = {}, pickLogs = {}) }
        rule.waitForIdle()
        click("sent-more")
        wait { seen("sent-${ids[0]}") }
        settings()
        click("pair")
        tag("pair-code").performTextInput("acroscope://pair?url=")
        turn.emulateSavedInstanceStateRestore()                                 // the activity made again, as on a turn
        wait { seen("settings-done") && seen("pair-code") }
        assertEquals("", tag("pair-code").fetchSemanticsNode().config[androidx.compose.ui.semantics.SemanticsProperties.EditableText].text)   // a code holds the device's token: not kept there
        bring("sent-${ids[0]}")
    }

    @Test
    fun `the search for the event, and what is typed in it, stay when the phone turns`() {
        w.store.update { it.copy(settings = it.settings.copy(recentEvents = (1..12).map { "spot$it" })) }
        val turn = androidx.compose.ui.test.junit4.StateRestorationTester(rule)
        turn.setContent { Screen(w.graph, openCard = {}, pickLogs = {}) }
        rule.waitForIdle()
        click("event-search")
        tag("event").performTextInput("spot1")
        turn.emulateSavedInstanceStateRestore()
        wait { seen("event") }
        assertEquals("spot1", typed("event"))
        tag("event").performTextClearance()
        assertTrue(seen("event-spot9"))                                         // still the search: every name
    }
}
