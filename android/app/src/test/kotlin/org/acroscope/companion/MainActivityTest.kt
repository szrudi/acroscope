package org.acroscope.companion

import android.content.Context
import android.content.Intent
import android.hardware.usb.UsbManager
import android.net.Uri
import androidx.test.core.app.ApplicationProvider
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.GraphicsMode
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** The activity itself, as Android starts it: with a link, turned round, and told of a plug while it is in front. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class MainActivityTest {
    private val w = World().also { (ApplicationProvider.getApplicationContext<Context>() as App).graph = it.graph }

    private fun until(what: () -> Boolean) {
        val end = System.currentTimeMillis() + 5000
        while (!what()) {
            check(System.currentTimeMillis() < end) { "not within 5 s" }
            Thread.sleep(20)
        }
    }

    @Test
    fun `a pairing link is asked about once, not again when the screen turns or after a no`() {
        val started = Robolectric.buildActivity(MainActivity::class.java, Intent(Intent.ACTION_VIEW, Uri.parse(CODE))).setup()
        assertEquals(CODE, w.session.pairRequest.value)
        w.session.pairRequest.value = null                                     // the pilot said no
        started.recreate()                                                     // the phone turned: the same intent, a new activity
        assertNull(w.session.pairRequest.value)
        started.newIntent(Intent(Intent.ACTION_VIEW, Uri.parse(CODE)))          // opened as a link again: asked again
        assertEquals(CODE, w.session.pairRequest.value)
    }

    @Test
    fun `the activity log is shared as plain text, through the phone's own list of apps`() {
        val activity = Robolectric.buildActivity(MainActivity::class.java).setup().get()
        activity.share("acroscope companion 0.3.20\n2026-12-12 09:05:07 collect started\n")
        val chooser = org.robolectric.Shadows.shadowOf(activity).nextStartedActivity
        assertEquals(Intent.ACTION_CHOOSER, chooser.action)
        val send = chooser.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)!!
        assertEquals(listOf(Intent.ACTION_SEND, "text/plain"), listOf(send.action, send.type))
        assertEquals("acroscope companion 0.3.20\n2026-12-12 09:05:07 collect started\n", send.getStringExtra(Intent.EXTRA_TEXT))
        assertNull(send.data)                                                  // text in the intent itself: no file is handed out
    }

    @Test
    fun `the question to run in the background is the phone's own, about this app, and the app may put it`() {
        val activity = Robolectric.buildActivity(MainActivity::class.java).setup().get()
        val ask = activity.backgroundQuestion()
        assertEquals(android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, ask.action)
        assertEquals("package:${activity.packageName}", ask.dataString)
        val asked = activity.packageManager.getPackageInfo(activity.packageName, android.content.pm.PackageManager.GET_PERMISSIONS).requestedPermissions!!
        assertTrue(android.Manifest.permission.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS in asked, asked.toList().toString())   // without it the phone does not ask
        val page = activity.appSettingsPage()
        assertEquals(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS, page.action)
        assertEquals("package:${activity.packageName}", page.dataString)
    }

    @Test
    fun `the app starts looking at whether the phone lets it run in the background`() {
        w.background = true
        Robolectric.buildActivity(MainActivity::class.java).setup()
        until { w.session.background.value }
    }

    @Test
    fun `opening the app lifts a refusal of the foreground that was kept`() {
        w.store.update { it.copy(foregroundRefused = true) }                   // as a job left it, the app closed since
        Robolectric.buildActivity(MainActivity::class.java).setup()
        assertFalse(w.store.now.foregroundRefused)
        assertTrue(w.session.watched.value)
    }

    @Test
    fun `a link that is not a pairing code is not asked about`() {
        Robolectric.buildActivity(MainActivity::class.java, Intent(Intent.ACTION_VIEW, Uri.parse("https://drop.example.org/pair"))).setup()
        assertNull(w.session.pairRequest.value)
    }

    @Test
    fun `a quad chosen for the app while it is in front is looked at`() {
        w.quads.now = QuadState.Ready("OTTO")                                  // something to see at the start, so the start's look can be waited for
        w.card()
        val started = Robolectric.buildActivity(MainActivity::class.java).setup()
        until { w.session.quad.value is QuadView.Ready && w.session.card.value is CardView.Open }
        w.quads.now = QuadState.NeedsPermission("OTTO") {}
        w.cards.now = CardState.NeedsAccess("COBRA", Intent(Intent.ACTION_OPEN_DOCUMENT_TREE))
        started.newIntent(Intent(UsbManager.ACTION_USB_DEVICE_ATTACHED))      // "always open with" this app: it comes as an intent
        until { w.session.quad.value is QuadView.Locked && w.session.card.value is CardView.Locked }
    }
}
