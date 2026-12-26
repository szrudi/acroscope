package org.acroscope.companion

import android.content.Intent
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.AssistChipDefaults
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.minimumInteractiveComponentSize
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import org.acroscope.companion.core.Batch
import kotlinx.coroutines.delay
import org.acroscope.companion.core.Format
import org.acroscope.companion.core.Heat
import org.acroscope.companion.core.Names
import org.acroscope.companion.core.Pairing
import org.acroscope.companion.core.Settings
import org.acroscope.companion.core.Stage

internal val Scheme = darkColorScheme(
    primary = Color(0xFFF5A524), onPrimary = Color(0xFF1A1200), secondary = Color(0xFF4CC2FF), error = Color(0xFFFF6B6B),
    background = Color(0xFF14161A), surface = Color(0xFF14161A), surfaceContainerHighest = Color(0xFF1C1F25), surfaceVariant = Color(0xFF1C1F25),
    onSurface = Color(0xFFE6E8EC), onSurfaceVariant = Color(0xFF9AA3B2), outline = Color(0xFF3A404B),
)

/**
 * The one screen: where you fly, what is plugged in, what waits to go up, how what went up is doing. `openCard`
 * asks the pilot for a card's folder, `pickLogs` for saved logs, `beforeJob` runs before a collect or an upload
 * starts (the notification permission), `openStorage` shows the phone's own storage screen, where a card is ejected
 * (an app may not eject one), `alarm` makes itself felt and heard once: it is called again and again while a quad on
 * USB is too warm, `share` hands a text (the activity log) to whatever app the pilot picks, `allowBackground` brings
 * up the phone's question whether the app may run in the background, and `appSettings` the phone's page for the app,
 * where that is taken back.
 */
@Composable
fun Screen(g: Graph, openCard: (Intent) -> Unit, pickLogs: () -> Unit, beforeJob: () -> Unit = {}, openStorage: () -> Unit = {}, alarm: () -> Unit = {}, share: (String) -> Unit = {},
           allowBackground: () -> Unit = {}, appSettings: () -> Unit = {}) {
    val focus = LocalFocusManager.current
    val heat by g.session.heat.collectAsStateWithLifecycle()
    val hot = Heat.hot(heat)
    val flash by g.session.flash.collectAsStateWithLifecycle()
    LaunchedEffect(hot) {
        while (hot) {
            alarm()
            delay(ALARM_EVERY_MS)
        }
    }
    val state by g.store.state.collectAsStateWithLifecycle()
    val card by g.session.card.collectAsStateWithLifecycle()
    val quad by g.session.quad.collectAsStateWithLifecycle()
    val erase by g.session.erase.collectAsStateWithLifecycle()
    val free by g.session.free.collectAsStateWithLifecycle()
    val collect by g.session.collect.collectAsStateWithLifecycle()
    val upload by g.session.upload.collectAsStateWithLifecycle()
    val note by g.session.note.collectAsStateWithLifecycle()
    val events by g.session.events.collectAsStateWithLifecycle()
    val tags by g.session.tags.collectAsStateWithLifecycle()
    val linked by g.session.pairRequest.collectAsStateWithLifecycle()
    var today by remember { mutableStateOf(g.clock().toLocalDate().toString()) }          // the tags and the note are a day's: a screen left open turns over with it
    LaunchedEffect(Unit) {
        while (true) {
            today = g.clock().toLocalDate().toString()
            delay(DAY_EVERY_MS)
        }
    }
    LifecycleResumeEffect(Unit) {
        today = g.clock().toLocalDate().toString()
        onPauseOrDispose { }
    }
    var pairing by rememberSaveable(state.settings.token) { mutableStateOf(false) }     // a new pairing closes the field, a link's too
    var settings by rememberSaveable { mutableStateOf(false) }
    var logShown by rememberSaveable { mutableStateOf(false) }
    val logged by g.log.lines.collectAsStateWithLifecycle()
    val background by g.session.background.collectAsStateWithLifecycle()
    val list = rememberLazyListState()                                                  // kept while the log is shown in the list's place
    var allSent by rememberSaveable { mutableStateOf(false) }
    var editing by remember { mutableStateOf<String?>(null) }
    val sent = state.batches.filter { it.stage != Stage.PENDING }.sortedByDescending { it.id }
    // the five newest, and older ones while the server has not finished them: a failure waits for the pilot
    val newest = sent.filterIndexed { i, b -> i < SENT_SHOWN || b.stage != Stage.DONE }

    MaterialTheme(colorScheme = Scheme) {
        Surface(Modifier.fillMaxSize()) {
            if (logShown) ActivityLogView(logged, onShare = { share(g.session.logText()) }, onBack = { logShown = false })
            // each part of the list by its name: a part shown or hidden above it takes nothing open in it away
            else LazyColumn(Modifier.fillMaxSize().safeDrawingPadding().testTag("list"), list, contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                item(key = "top") {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
                        Text("acroscope", style = MaterialTheme.typography.titleLarge, color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.Bold)
                        // the pairing field closed each time: the gear is the only way into the settings
                        IconButton({ settings = !settings; pairing = false }, Modifier.testTag("settings")) { Icon(painterResource(R.drawable.ic_settings), "Settings") }
                    }
                }
                // the settings in the screen itself, shown and hidden by the gear: a window over it and a text field quarrel
                if (settings) item(key = "settings") {
                    Section("Settings") {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
                            Column(Modifier.weight(1f)) {
                                Text(state.settings.device?.let { "paired as $it" } ?: "not paired with a server", Modifier.testTag("paired"))
                                state.settings.url?.let { Dim(it, Modifier.testTag("paired-url")) }
                            }
                            TextButton({ pairing = !pairing }, Modifier.testTag("pair")) { Text(if (state.settings.pairing != null) "Pair again" else "Pair") }
                        }
                        if (pairing) PairFields(onPair = { g.session.pair(it); pairing = false }, onClose = { pairing = false })
                        if (state.settings.pairing != null) {
                            Toggle("Upload by itself", "when the phone is on Wi-Fi that costs nothing and the server answers", state.settings.autoUpload, "auto", g.session::setAuto)
                            // the phone's own setting, shown as it is: only the pilot changes it, in the phone's question or its settings
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
                                Column(Modifier.weight(1f)) {
                                    Text("Upload in the background")
                                    Dim(if (background) "the phone lets the app run in the background: an upload by itself goes on with the app closed, under its notification"
                                        else "the phone holds back an upload by itself that starts with the app closed, or starts again there after the network broke; allowed to run in the background, it goes on",
                                        Modifier.testTag("background"))
                                }
                                if (background) TextButton(appSettings, Modifier.testTag("background-settings")) { Text("Phone settings") }
                                else TextButton(allowBackground, Modifier.testTag("background-ask")) { Text("Allow…") }
                            }
                            Toggle("Free the card by itself", "at the end of Start: the clips the server has are deleted from the card", state.settings.autoFree, "auto-free", g.session::setAutoFree)
                        }
                        Toggle("Erase the quad by itself", "at Start, right after its log is saved: the log is then only on the phone until it goes up", state.settings.autoErase, "auto-erase", g.session::setAutoErase)
                        if (state.settings.pairing == null) Dim("Once paired with a server, the app can also upload and free the card by itself", Modifier.testTag("unpaired"))
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
                            Column(Modifier.weight(1f)) {
                                Text("Activity log")
                                Dim("what the app did, to read, and to share when something went wrong")
                            }
                            // what is being typed is kept first: the list, and the note's field in it, make way for the log
                            TextButton({ focus.clearFocus(); logShown = true }, Modifier.testTag("log-open")) { Text("Show") }
                        }
                        TextButton({ settings = false }, Modifier.testTag("settings-done")) { Text("Done") }
                    }
                }
                note?.let { item(key = "note") { Notice(it, Modifier.testTag("note")) { g.session.note.value = null } } }
                item(key = "event") {
                    Section("Where are you flying?") {
                        EventPicker(state.settings.event, state.settings.recentEvents + events, state.settings.hiddenEvents, g.session::setEvent, g.session::hideEvent)
                        TagPicker(state.settings.tagsOn(today), state.settings.recentTags + tags, g.session::setTag)
                        DayNote(today, state.settings.noteOn(today), g.session::setNote)
                        Dim("today's flying is filed under ${Names.planned(today, state.settings.event)}", Modifier.testTag("session"))
                    }
                }
                item(key = "collect") {
                    Section("Collect") {
                        Text(g.session.describe(card, freeing = free is Work.Running), Modifier.testTag("card"))
                        Text(g.session.describe(quad, flash, erasing = erase is Work.Running), Modifier.testTag("quad"))
                        heat?.let { t ->
                            if (hot) Text("the quad's core is at $t °C: unplug it and let it cool", Modifier.testTag("heat"), color = MaterialTheme.colorScheme.error, fontWeight = FontWeight.Bold)
                            else Dim("the quad's core is at $t °C", Modifier.testTag("heat"))
                        }
                        Progress(collect, Modifier.testTag("collect-status"))
                        (erase as? Work.Running)?.let { e ->                 // unplugging now leaves the flash half erased: hard to miss
                            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                Text(e.what, Modifier.testTag("erase-warning"), color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.Bold)
                                LinearProgressIndicator(Modifier.fillMaxWidth())
                            }
                        } ?: Progress(erase, Modifier.testTag("erase-status"))
                        val something = ((card as? CardView.Open)?.clips ?: 0) > 0 || (quad is QuadView.Ready && flash != 0L)
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            (card as? CardView.Locked)?.let { c -> Button({ openCard(c.request) }, Modifier.testTag("allow")) { Text("Allow the card") } }
                            (quad as? QuadView.Locked)?.let { q -> Button(q.ask, Modifier.testTag("allow-quad")) { Text("Allow the quad") } }
                            Button({ focus.clearFocus(); beforeJob(); g.session.startCollect() }, Modifier.testTag("start"), enabled = something && collect !is Work.Running && free !is Work.Running && erase !is Work.Running) { Text("Start") }
                            if (card is CardView.Open || card is CardView.Unreadable)
                                OutlinedButton(openStorage, Modifier.testTag("eject"), enabled = collect !is Work.Running && free !is Work.Running) { Text("Eject the card…") }
                        }
                        (card as? CardView.Open)?.takeIf { it.done.isNotEmpty() }?.let { c ->
                            var freeing by remember(c.tree, c.done) { mutableStateOf(false) }     // asked of these clips only
                            val what = "${c.done.size} clip${if (c.done.size == 1) "" else "s"} (${Format.bytes(c.doneBytes)})"
                            Dim("on the card, $what went up to the server and can go", Modifier.testTag("free-note"))
                            when {
                                !c.writable -> c.request?.let { r ->
                                    OutlinedButton({ openCard(r) }, Modifier.testTag("allow-changes")) { Text("Allow changes to the card") }
                                }
                                freeing -> Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                    Text("Delete $what from the card? They went up to the server; the phone kept no copy.", Modifier.testTag("free-ask"))
                                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                        Button({ freeing = false; g.session.freeCard(c) }, Modifier.testTag("free-yes"), enabled = collect !is Work.Running && free !is Work.Running,
                                            colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error)) { Text("Delete") }
                                        TextButton({ freeing = false }, Modifier.testTag("free-no")) { Text("Cancel") }
                                    }
                                }
                                else -> OutlinedButton({ freeing = true }, Modifier.testTag("free"), enabled = free !is Work.Running && collect !is Work.Running) { Text("Free the card…") }
                            }
                        }
                        Progress(free, Modifier.testTag("free-status"))
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedButton({ focus.clearFocus(); pickLogs() }, Modifier.testTag("add-log")) { Text("Add a saved log") }
                            if (quad is QuadView.Saved)
                                OutlinedButton({ g.session.eraseQuad() }, Modifier.testTag("erase"), enabled = erase !is Work.Running) { Text("Erase the quad's flash") }
                        }
                        startAlso(state.settings)?.let { Dim(it, Modifier.testTag("by-itself")) }
                        Dim("${Format.bytes(g.store.free)} free on the phone")
                    }
                }
                if (state.pending.isNotEmpty()) item(key = "pending") {
                    Section("Waiting to go up") {
                        state.pending.forEach { b ->
                            PendingBatch(b, onEdit = { editing = if (editing == b.id) null else b.id }, onRemove = { g.session.remove(b.id, it) })
                            if (editing == b.id)
                                EditBatch(b, onSave = { e, d, t, n -> if (g.session.edit(b.id, e, d, t, n)) editing = null }, onDiscard = { g.session.discard(b.id); editing = null }, onClose = { editing = null })
                        }
                        Progress(upload, Modifier.testTag("upload-status"))
                        if (state.settings.autoUpload) Dim("goes up by itself on Wi-Fi that costs nothing", Modifier.testTag("by-itself-upload"))
                        Button({ focus.clearFocus(); beforeJob(); g.session.startUpload() }, Modifier.testTag("upload"), enabled = upload !is Work.Running) { Text("Upload") }
                    }
                } else if (upload is Work.Finished) item(key = "upload") { Section("Upload") { Progress(upload, Modifier.testTag("upload-status")) } }
                if (sent.isNotEmpty()) item(key = "sent") {
                    Section("With the server") {
                        (if (allSent) sent else newest).forEach { b ->
                            Column(Modifier.fillMaxWidth().testTag("sent-${b.id}")) {
                                Text(b.session, fontWeight = FontWeight.Medium)
                                Text(Format.status(b.server, b.session, Names.session(b.date, b.event)), Modifier.testTag("status-${b.id}"), color = if (b.server?.status == "failed") MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                                    style = MaterialTheme.typography.bodySmall)
                                if (b.stage == Stage.COMMITTED) Dim("${Format.contents(b.items)} kept on the phone until the server is done", Modifier.testTag("kept-${b.id}"))
                                if (b.server?.status == "failed") TextButton({ g.session.retry(b.id) }, Modifier.testTag("retry-${b.id}")) { Text("Try again on the server") }
                            }
                        }
                        if (newest.size < sent.size)
                            TextButton({ allSent = !allSent }, Modifier.testTag("sent-more")) { Text(if (allSent) "Show fewer" else "Show ${sent.size - newest.size} more…") }
                        TextButton({ g.session.askServer() }, Modifier.testTag("check")) { Text("Check now") }
                    }
                }
                // which build is on the phone, for a check after an install or a report of something odd
                item(key = "version") {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.Center) { Dim("version ${BuildConfig.VERSION_NAME}", Modifier.testTag("version")) }
                }
            }
        }
        linked?.let { code ->
            // the server pairing would take, read the one way pairing reads it; a code that would not pair says why
            val read = remember(code) { runCatching { Pairing.parse(code) } }
            AlertDialog(onDismissRequest = { g.session.pairRequest.value = null }, title = { Text("Pair with this server?") },
                text = { Text(read.fold({ it.url }, { it.message ?: "this is not a pairing code" }), Modifier.testTag("pair-host")) },
                confirmButton = { TextButton({ g.session.pair(code); g.session.pairRequest.value = null }, Modifier.testTag("pair-yes"), enabled = read.isSuccess) { Text("Pair") } },
                dismissButton = { TextButton({ g.session.pairRequest.value = null }) { Text("No") } })
        }
    }
}

/** The activity log, in the place of the screen's list: the newest line first, Share hands all of it on as text, Back
 *  (the button, or the phone's own) returns to the list as it was. */
@Composable
private fun ActivityLogView(lines: List<String>, onShare: () -> Unit, onBack: () -> Unit) {
    BackHandler(onBack = onBack)
    Column(Modifier.fillMaxSize().safeDrawingPadding().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
            Text("Activity log", style = MaterialTheme.typography.titleLarge, color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.Bold)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                TextButton(onBack, Modifier.testTag("log-back")) { Text("Back") }
                Button(onShare, Modifier.testTag("log-share")) { Text("Share") }
            }
        }
        Dim("What the app did, the newest first; the oldest lines go as it fills. Share hands it on as text. It names files, their sizes and the server's host; the device's token is never in it.", Modifier.testTag("log-about"))
        if (lines.isEmpty()) Dim("nothing yet", Modifier.testTag("log-empty"))
        LazyColumn(Modifier.fillMaxSize().testTag("log-lines"), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            items(lines.size, key = { lines.size - 1 - it }) { i -> Text(lines[lines.size - 1 - i], style = MaterialTheme.typography.bodySmall) }
        }
    }
}

const val ALARM_EVERY_MS = 2000L
/** How often an open screen looks at the day. */
const val DAY_EVERY_MS = 20_000L
/** Batches with the server shown before "show more": the newest (and older ones the server has not finished). */
const val SENT_SHOWN = 5
/** The known place names shown while the search is closed. */
const val EVENTS_SHOWN = 3
/** The known tags shown while none is being typed. */
const val TAGS_SHOWN = 4

/** The place today's flying is filed under: the one chosen, and the newest known names (this phone's first, then the
 *  server's) a tap away. The search icon opens a field that only looks: it shows every known name, narrows them as
 *  it is typed, and adds a new one with Use or the keyboard's Done; a pick closes it. A name is known once
 *  ([Names.placeKey]), but one typed another way than the known one is taken as typed. A name held down goes off the list (`hidden`, on this phone). */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun EventPicker(event: String, known: List<String>, hidden: List<String>, onChoose: (String) -> Unit, onHide: (String) -> Unit) {
    val focus = LocalFocusManager.current
    val field = remember { FocusRequester() }
    var searching by rememberSaveable { mutableStateOf(false) }
    var find by rememberSaveable { mutableStateOf("") }
    fun key(name: String) = Names.placeKey(name)
    val names = known.distinctBy { key(it) }.filter { key(it).isNotEmpty() && key(it) != key(event) && key(it) !in hidden }
    val looking = key(find)
    val same = if (looking.isEmpty()) null else (names + event).firstOrNull { Names.labelKey(it) == Names.labelKey(find) }
    val offer = looking.isNotEmpty() && same == null                          // nothing is typed while the search is closed
    val shown = if (!searching) names.take(EVENTS_SHOWN) else if (find.isNotBlank()) names.filter { looking in key(it) || Names.labelKey(find) in Names.labelKey(it) } else names
    fun close() {
        searching = false
        find = ""
        focus.clearFocus()                                                          // the keyboard goes with the focus
    }
    fun choose(name: String) {
        onChoose(name)
        close()
    }
    LaunchedEffect(searching) { if (searching) field.requestFocus() }              // opened ready to type
    Row(verticalAlignment = Alignment.CenterVertically) {
        if (event.isNotBlank()) {
            FilterChip(true, { choose("") }, { Text(event) }, Modifier.testTag("event-chosen"),
                leadingIcon = { Text("✓", Modifier.clearAndSetSemantics {}) },
                trailingIcon = { Text("✕", Modifier.clearAndSetSemantics { contentDescription = "clear" }) })
        } else {
            Dim("none chosen")
        }
        Spacer(Modifier.weight(1f))
        IconButton({ if (searching) close() else searching = true }, Modifier.testTag("event-search")) {
            Icon(painterResource(R.drawable.ic_search), if (searching) "Close the search" else "Find or add a place",
                tint = if (searching) MaterialTheme.colorScheme.primary else LocalContentColor.current)
        }
    }
    if (searching) {
        OutlinedTextField(find, { find = it }, Modifier.fillMaxWidth().focusRequester(field).testTag("event"), singleLine = true,
            placeholder = { Text("home, park, whoop race…") },
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { if (looking.isEmpty()) close() else choose(same ?: find.trim()) }))
    }
    if (shown.isNotEmpty() || offer) {
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            shown.forEach { name -> key(name) { NameChip(name, { choose(name) }, { onHide(name) }) } }   // a chip's state stays with its name
            if (offer) AssistChip({ choose(find.trim()) }, { Text("Use \"${find.trim()}\"") }, Modifier.testTag("event-use"),
                leadingIcon = { Text("+", Modifier.clearAndSetSemantics {}) })
        }
    }
}

/** What today's outing was: the tags switched on, lit, and a tap takes one off; the newest known ones (this phone's
 *  first, then the server's) a tap away; `+ tag` opens a field that narrows the known ones as it is typed and adds a
 *  new one with Use or the keyboard's Done. A tag is known once, in any case. They are the day's: tomorrow's flying
 *  starts with none. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun TagPicker(on: List<String>, known: List<String>, onSet: (String, Boolean) -> Unit) {
    val focus = LocalFocusManager.current
    val field = remember { FocusRequester() }
    var adding by rememberSaveable { mutableStateOf(false) }
    var find by rememberSaveable { mutableStateOf("") }
    val rest = known.mapNotNull(Names::label).distinctBy(Names::labelKey).filter { k -> on.none { Names.labelKey(it) == Names.labelKey(k) } }
    val looking = Names.labelKey(find)
    val typed = Names.label(find)
    val same = if (typed == null) null else (on + rest).firstOrNull { Names.labelKey(it) == looking }
    val shown = if (!adding) rest.take(TAGS_SHOWN) else if (looking.isNotEmpty()) rest.filter { looking in Names.labelKey(it) } else rest
    fun close() {
        adding = false
        find = ""
        focus.clearFocus()
    }
    fun add(tag: String) {
        onSet(tag, true)
        close()
    }
    LaunchedEffect(adding) { if (adding) field.requestFocus() }
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        on.forEach { t -> key(t) { FilterChip(true, { onSet(t, false) }, { Text(t) }, Modifier.testTag("tag-on-$t"), leadingIcon = { Text("✓", Modifier.clearAndSetSemantics {}) }) } }
        shown.forEach { t -> key(t) { FilterChip(false, { add(t) }, { Text(t) }, Modifier.testTag("tag-$t")) } }
        if (adding && typed != null && same == null)
            AssistChip({ add(typed) }, { Text("Use \"$typed\"") }, Modifier.testTag("tag-use"), leadingIcon = { Text("+", Modifier.clearAndSetSemantics {}) })
        if (!adding) AssistChip({ adding = true }, { Text("tag") }, Modifier.testTag("tag-add"), leadingIcon = { Text("+", Modifier.clearAndSetSemantics {}) })
    }
    if (adding) {
        OutlinedTextField(find, { find = it }, Modifier.fillMaxWidth().focusRequester(field).testTag("tag"), singleLine = true,
            placeholder = { Text("race-practice, gear-test…") },
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { if (typed == null) close() else add(same ?: typed) }))
    }
}

/** A note for today's session, in the screen itself. It is kept when the field is left or the keyboard's Done is
 *  pressed, not at every letter (the state is written to the disk each time): what reads it leaves the field first.
 *  What is typed is kept with the day and the note it was typed over: a screen the phone brings back another day, or
 *  over another note, starts from the note as it is, and what was typed for the day before is that day's. */
@Composable
private fun DayNote(day: String, note: String, onSave: (String, String) -> Unit) {
    val focus = LocalFocusManager.current
    var typed by rememberSaveable { mutableStateOf(arrayListOf(day, note, note)) }
    fun save(day: String, text: String) {
        onSave(day, text)
        typed = arrayListOf(day, text.trim(), text.trim())                      // kept: not to be kept again as the day turns over
    }
    val text = if (typed[0] == day && typed[1] == note) typed[2] else note
    LaunchedEffect(day) {
        if (typed[0] < day && typed[2].trim() != typed[1]) onSave(typed[0], typed[2])
        if (typed[0] != day) typed = arrayListOf(day, note, note)
    }
    OutlinedTextField(text, { typed = arrayListOf(day, note, it) }, Modifier.fillMaxWidth().onFocusChanged { if (!it.isFocused && text.trim() != note) save(day, text) }.testTag("day-note"),
        label = { Text("note for today (optional)") }, maxLines = 3,
        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done), keyboardActions = KeyboardActions(onDone = { focus.clearFocus() }))
}

/** A known place name: a tap picks it, a hold takes it off the list. Material's chips take no long press, so this is
 *  one of the app's own, drawn as an AssistChip is. */
@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun NameChip(name: String, onPick: () -> Unit, onHide: () -> Unit) {
    Surface(Modifier.minimumInteractiveComponentSize().testTag("event-$name"), shape = AssistChipDefaults.shape, color = Color.Transparent,
        border = AssistChipDefaults.assistChipBorder(enabled = true)) {
        Box(Modifier.combinedClickable(onClickLabel = "pick", onLongClickLabel = "take off the list", role = Role.Button, onLongClick = onHide, onClick = onPick)
            .defaultMinSize(minHeight = AssistChipDefaults.Height).padding(horizontal = 16.dp), contentAlignment = Alignment.Center) {
            Text(name, style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.onSurface)
        }
    }
}

@Composable
private fun Section(title: String, content: @Composable () -> Unit) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(title.uppercase(), style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            content()
        }
    }
}

/** What Start does by itself besides collecting, switched on in the settings; null when nothing. */
private fun startAlso(s: Settings): String? {
    val also = listOfNotNull("erases the quad's flash once its log is saved".takeIf { s.autoErase },
        "deletes from the card the clips the server has".takeIf { s.autoFree })
    return if (also.isEmpty()) null else "Start also ${also.joinToString(", and ")}"
}

/** Something the app does by itself, switched on or off: the whole row is the switch, so a tap on its words turns it
 *  and a screen reader names it by them. */
@Composable
private fun Toggle(title: String, line: String, on: Boolean, tag: String, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().toggleable(on, role = Role.Switch, onValueChange = onChange).testTag(tag),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
        Column(Modifier.weight(1f)) {
            Text(title)
            Dim(line)
        }
        Switch(on, null)
    }
}

@Composable
private fun Dim(text: String, modifier: Modifier = Modifier) = Text(text, modifier, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)

@Composable
private fun Notice(text: String, modifier: Modifier, onClose: () -> Unit) {
    Card(Modifier.fillMaxWidth()) {
        Row(Modifier.padding(start = 14.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(text, modifier.weight(1f))
            TextButton(onClose) { Text("OK") }
        }
    }
}

@Composable
private fun Progress(work: Work, modifier: Modifier) {
    when (work) {
        Work.Idle -> {}
        is Work.Running -> Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(work.what + if (work.total > 0) " · ${Format.bytes(work.done)} of ${Format.bytes(work.total)}" else "", modifier, style = MaterialTheme.typography.bodySmall)
            if (work.total > 0) LinearProgressIndicator({ work.done.toFloat() / work.total }, Modifier.fillMaxWidth())
        }
        is Work.Finished -> Text(work.message, modifier, color = if (work.ok) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.error)
    }
}

@Composable
private fun PendingBatch(b: Batch, onEdit: () -> Unit, onRemove: (String) -> Unit) {
    Column(Modifier.fillMaxWidth().testTag("batch-${b.id}")) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
            Column(Modifier.weight(1f)) {
                Text(b.session, fontWeight = FontWeight.Medium)
                Dim(Format.contents(b.items), Modifier.testTag("contents-${b.id}"))
                (b.tags + listOfNotNull(b.note.ifBlank { null })).takeIf { it.isNotEmpty() }?.let { Dim(it.joinToString(" · "), Modifier.testTag("said-${b.id}")) }
            }
            TextButton(onEdit, Modifier.testTag("edit-${b.id}")) { Text("Change") }
        }
        b.items.forEach { i ->
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(i.name, style = MaterialTheme.typography.bodySmall, maxLines = 1, overflow = TextOverflow.MiddleEllipsis)
                    if (i.unfinalised) Text("no index: the recording was cut off", Modifier.testTag("flag-${i.name}"), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                }
                Dim(Format.bytes(i.size))
                TextButton({ onRemove(i.name) }, Modifier.testTag("remove-${i.name}")) { Text("Remove") }
            }
        }
    }
}

/** Pairing, in the screen itself: a field for the code, not a window over it (a keyboard and a modal quarrel). */
@Composable
private fun PairFields(onPair: (String) -> Unit, onClose: () -> Unit) {
    var code by remember { mutableStateOf("") }        // not saved over a turn: a code holds the device's token
    Dim("On the server's configuration page, under devices, pair a device. Open the code's link on this phone, or paste the code here.")
    OutlinedTextField(code, { code = it }, Modifier.fillMaxWidth().testTag("pair-code"), placeholder = { Text("acroscope://pair?…") })
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Button({ onPair(code) }, Modifier.testTag("pair-ok"), enabled = code.isNotBlank()) { Text("Pair") }
        TextButton(onClose) { Text("Cancel") }
    }
}

/** A pending batch's place, date, tags and note put right, under the batch itself. Only what is changed here is changed:
 *  tags or a note that joined the batch while the fields were open stay. */
@Composable
private fun EditBatch(b: Batch, onSave: (String, String, List<String>, String) -> Unit, onDiscard: () -> Unit, onClose: () -> Unit) {
    val opened = remember(b.id) { b }
    var event by remember(b.id) { mutableStateOf(b.event) }
    var date by remember(b.id) { mutableStateOf(b.date) }
    var tags by remember(b.id) { mutableStateOf(b.tags.joinToString(", ")) }
    var note by remember(b.id) { mutableStateOf(b.note) }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedTextField(event, { event = it }, Modifier.fillMaxWidth().testTag("edit-event"), singleLine = true, label = { Text("place") })
        OutlinedTextField(date, { date = it }, Modifier.fillMaxWidth().testTag("edit-date"), singleLine = true, label = { Text("date (YYYY-MM-DD)") })
        OutlinedTextField(tags, { tags = it }, Modifier.fillMaxWidth().testTag("edit-tags"), singleLine = true, label = { Text("tags, a comma between them") })
        OutlinedTextField(note, { note = it }, Modifier.fillMaxWidth().testTag("edit-note"), maxLines = 3, label = { Text("note") })
        Dim("filed under ${Names.planned(date, event)}", Modifier.testTag("edit-session"))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button({ onSave(event, date, tags.split(',').let { if (b.tags == opened.tags) it else Names.retagged(b.tags, opened.tags, it) },
                if (b.note == opened.note) note else Names.renoted(b.note, opened.note, note)) }, Modifier.testTag("edit-save")) { Text("Save") }
            TextButton(onClose) { Text("Cancel") }
            TextButton(onDiscard, Modifier.testTag("edit-discard")) { Text("Discard the batch", color = MaterialTheme.colorScheme.error) }
        }
    }
}
