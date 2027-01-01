package org.acroscope.companion

import android.app.ActivityManager
import android.app.Application
import android.content.Context
import android.os.PowerManager
import org.acroscope.companion.core.ActivityLog
import org.acroscope.companion.core.Collector
import org.acroscope.companion.core.Drop
import org.acroscope.companion.core.DropClient
import org.acroscope.companion.core.Pairing
import org.acroscope.companion.core.Store
import org.acroscope.companion.core.Uploader
import java.io.File
import java.time.ZonedDateTime

/** Everything the app is made of, in one place a test can build with stand-ins. */
class Graph(
    val store: Store,
    val cards: Cards,
    val quads: Quads,
    val runner: Runner,
    drop: (Pairing) -> Drop = { DropClient(it) },
    val clock: () -> ZonedDateTime = ZonedDateTime::now,
    /** Where the activity log is kept; a test keeps it in memory. */
    logFile: File? = null,
    /** The phone lets the app run in the background whenever it has something to do (its battery use is set to
     *  "Unrestricted"): asked each time, since the pilot changes it in the phone's settings. */
    val background: () -> Boolean = { false },
    /** The phone has the service the jobs run under in the foreground now ([jobsInForeground]): what a job that asked
     *  for the foreground looks at, since WorkManager does not say what the phone answered. */
    val foreground: () -> Boolean = { true },
    /** The phone holds the app's process for something now ([heldByThePhone]): what a job looks at while it runs,
     *  since WorkManager can leave one running in an app the phone holds for nothing. */
    val held: () -> Boolean = { true },
) {
    /** What the app did, said by whichever part of it acts: the screen, and the jobs that run with it closed. */
    val log = ActivityLog(logFile, clock, { store.now.settings })
    val collector = Collector(store, clock, log = log::say)
    val uploader = Uploader(store, log::say, drop)
    val session = Session(this)
}

class App : Application() {
    /** Built once at the first use, whichever thread asks first (the screen, or a job WorkManager starts with it). */
    private val built by lazy { real() }

    /** The app's graph; a test puts its own here before the activity starts. */
    @Volatile var graph: Graph? = null
        get() = field ?: built

    private fun real(): Graph {
        // the state (with the token) and the activity log in the app's own storage, the footage where there is room
        val files = getExternalFilesDir(null) ?: filesDir
        return Graph(Store(File(filesDir, "state"), files), SafCards(this), UsbQuads(this), WorkRunner(this), logFile = File(filesDir, "state/activity.log"),
            background = { getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(packageName) },
            foreground = { jobsInForeground() }, held = ::heldByThePhone)
            .also { it.log.say("the app started: version ${BuildConfig.VERSION_NAME}") }   // a line each time the phone starts the app's process, for a job too
    }
}

val Context.graph: Graph get() = (applicationContext as App).graph!!

/** Whether the phone holds the app's process for something now: a job of its own that it runs in it, a service in
 *  the foreground, the screen. One it only keeps for later it stops within seconds, and with it what runs in it. */
internal fun heldByThePhone(): Boolean =
    ActivityManager.RunningAppProcessInfo().also(ActivityManager::getMyMemoryState).importance < ActivityManager.RunningAppProcessInfo.IMPORTANCE_CACHED

/** Whether the phone has the service the jobs run under (WorkManager's: the manifest names it) in the foreground now.
 *  Of an app's own services the phone still tells. */
@Suppress("DEPRECATION")
internal fun Context.jobsInForeground(): Boolean = getSystemService(ActivityManager::class.java).getRunningServices(Int.MAX_VALUE)
    .any { it.foreground && it.service.className == "androidx.work.impl.foreground.SystemForegroundService" }
