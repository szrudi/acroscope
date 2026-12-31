package org.acroscope.companion

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import androidx.core.app.NotificationCompat
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.ForegroundInfo
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkInfo
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.sample
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.acroscope.companion.core.Auto
import org.acroscope.companion.core.Next
import org.acroscope.companion.core.Stops
import org.acroscope.companion.core.UploadResult
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/** What starts a collect and an upload so that they go on when the screen is left. */
interface Runner {
    /** Collect what is there: the quad's log, and the clips of the card under `tree` when there is one. */
    fun collect(tree: Uri?)
    fun upload()
    /** An upload by itself, as soon as the phone is on a network that costs nothing. `anew`: a new job in the place
     *  of the one there is, which ends with that; that one asks for it, when the phone does not hold the app for it. */
    fun auto(anew: Boolean = false)
    /** A look, in a while, at how the server is doing with what was handed in. */
    fun follow()
}

/** The jobs as WorkManager work: one collect and one upload at a time, each showing its progress as a notification. */
class WorkRunner(private val context: Context) : Runner {
    override fun collect(tree: Uri?) {
        WorkManager.getInstance(context).enqueueUniqueWork("collect", ExistingWorkPolicy.KEEP,
            OneTimeWorkRequestBuilder<CollectWorker>().setInputData(workDataOf("tree" to tree?.toString())).build())
    }

    override fun upload() {
        WorkManager.getInstance(context).enqueueUniqueWork("upload", ExistingWorkPolicy.KEEP,
            OneTimeWorkRequestBuilder<UploadWorker>().setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()).build())
    }

    // Both survive the app being closed and the phone restarting: WorkManager keeps them. KEEP: asking again while
    // one waits (for the network, or for its next try) changes nothing, so its backing off is not started over.
    // `anew` is REPLACE: the one there is ends, whatever it then answers, and the phone gets a new job to start, as
    // it starts any, and to hold the app for.
    override fun auto(anew: Boolean) {
        WorkManager.getInstance(context).enqueueUniqueWork(AUTO, if (anew) ExistingWorkPolicy.REPLACE else ExistingWorkPolicy.KEEP,
            OneTimeWorkRequestBuilder<AutoUploadWorker>()
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.UNMETERED).build())
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES).build())
    }

    override fun follow() {
        WorkManager.getInstance(context).enqueueUniqueWork(FOLLOW, ExistingWorkPolicy.KEEP,
            OneTimeWorkRequestBuilder<FollowWorker>()
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
                .setInitialDelay(2, TimeUnit.MINUTES)
                .setBackoffCriteria(BackoffPolicy.LINEAR, 5, TimeUnit.MINUTES).build())
    }

    companion object {
        const val AUTO = "auto-upload"
        const val FOLLOW = "follow"
    }
}

private const val CHANNEL = "work"

private fun notification(context: Context, title: String, work: Work): Notification {
    val manager = context.getSystemService(NotificationManager::class.java)
    manager.createNotificationChannel(NotificationChannel(CHANNEL, "Collecting and uploading", NotificationManager.IMPORTANCE_LOW))
    // a tap opens the app: what it says may ask for the screen (allow the quad, allow changes to the card)
    val open = PendingIntent.getActivity(context, 0, Intent(context, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
    val b = NotificationCompat.Builder(context, CHANNEL).setSmallIcon(R.drawable.ic_stat).setContentTitle(title).setOnlyAlertOnce(true).setContentIntent(open)
    when (work) {
        is Work.Running -> b.setContentText(work.what).setOngoing(true)
            .setProgress(1000, if (work.total > 0) (work.done * 1000 / work.total).toInt() else 0, work.total <= 0)
        is Work.Finished -> b.setContentText(work.message).setStyle(NotificationCompat.BigTextStyle().bigText(work.message))
        Work.Idle -> b.setContentText("")
    }
    return b.build()
}

private const val UPLOAD = 2
/** How often a job's progress is put into its notification: each one is work for the phone, and for a watch on it. */
private const val SHOW_MS = 3000L
/** How long a job that asked for the foreground waits to see itself in it, and how often it looks meanwhile. */
private const val GIVEN_MS = 2000L
private const val LOOK_MS = 50L
/** How often a job looks whether the phone holds the app for it, and how long after its start it first does: well
 *  inside the ten seconds the phone leaves an app it holds for nothing (Android's own number, which a phone's maker
 *  may set lower). */
private const val HELD_MS = 2000L
private const val UPLOADING = "Uploading to acroscope"

/**
 * `run`, which copies or sends for minutes, with what `shown` says of it as a notification (`first` until then): in
 * the foreground from the moment the screen is there, at its start or later. That is what keeps it going with the
 * screen off: an ordinary job is stopped, and its network taken away, minutes after the phone goes to sleep.
 *
 * With the screen away it asks only where the phone lets the app run in the background (its battery use set to
 * "Unrestricted", the pilot's choice in the settings): to such an app the phone gives the foreground from the
 * background too, so a run that starts in a pocket, or starts again there after its network broke, goes on like one
 * that started with the screen there. Otherwise it does not ask. The phone gives the foreground only to an app in
 * front, and WorkManager lists a job as in the foreground before it asks the phone: one refused stays listed, and a
 * job so listed is no longer stopped (not when the phone dozes, not when its network is no longer the one it waited
 * for). So a job refused with the screen away answers `refused` in place of running, when it has one (the upload by
 * itself, which may only send over a network that costs nothing), and none asks that way again until the screen was
 * there ([Session.refused], kept with the state: an app the phone starts anew for a later try does not ask either).
 *
 * WorkManager takes the ask and puts it to the phone afterwards, in the app's main thread, and a no it gets there it
 * keeps to itself. So a job that asked looks at the phone ([Graph.foreground]) until it is in the foreground, and
 * one that is not after [GIVEN_MS] was refused like one told so. The phone also stops a job in the foreground once
 * the app has had its day's time there, by the phone's count, and then gives the foreground to none in the
 * background until the app was in front: after such a stop none asks either. The next try finds that kept, since a
 * job runs one run at a time ([turns]). Neither refusal is kept when the screen is there by the time it would be:
 * to an app in front the phone gives the foreground again. A job not given it asks once more then, before its
 * first byte, and that answer is taken like the first.
 *
 * A job runs in the app's process, and an app the phone holds for nothing (no job of the phone's own in it, no
 * foreground, no screen) it stops within seconds, with what runs in it and without a word. WorkManager can leave a
 * job so: in an app the phone starts for a job after a swipe ended the last one, it takes the swipe for a force
 * stop, schedules its jobs again, and ends up giving back the phone's job while the work runs on. So a job looks
 * every [HELD_MS] whether the phone holds the app ([Graph.held]), says so once when it does not, and from then on
 * tells `run` so, which may stop (the upload by itself does, and starts itself anew). Not at its start: WorkManager
 * also starts a job in the app a moment before the phone's own job for it is there, and the one it gives back it
 * gives back a moment after.
 *
 * The activity log hears of the job as `what`: that it started (which try, the screen there or away), whether the
 * phone let it into the foreground, that the phone does not hold the app for it, and why the phone stopped it. This
 * is what no screen shows.
 */
private suspend fun <T> CoroutineWorker.inForeground(id: Int, title: String, what: String, first: Work, shown: Flow<Work>, refused: (() -> T)? = null, run: (lost: () -> Boolean) -> T): T {
    val turn = turns.getOrPut(what) { Mutex() }
    if (!turn.tryLock()) {
        val log = applicationContext.graph.log
        log.say("$what: try ${runAttemptCount + 1} waits for the run before it to end")
        try {
            turn.lock()
        } catch (e: CancellationException) {
            if (isStopped) log.say("$what: stopped by the phone while it waited: ${Stops.say(stopReason)}")
            throw e
        }
    }
    try {
        return inTurn(id, title, what, first, shown, refused, run)
    } finally {
        turn.unlock()
    }
}

/** One run of each job at a time: a try waits until the run before it has come to its end, and the log has that it
 *  waits, and that the phone stopped it there if it did (WorkManager counts such a try like any other). WorkManager
 *  starts the next try of a job it stopped without waiting for the stopped one (one stopped at its upload is still
 *  letting go of a piece), and when the job waited longer than its time between tries, nothing else is between the
 *  two. The next has to find what the stopped one kept as it ended ([Session.refused]), or it asks the phone for
 *  what the phone has just taken away, and loses its try to that. */
private val turns = ConcurrentHashMap<String, Mutex>()

/** [inForeground], for the run whose turn it is. */
@OptIn(kotlinx.coroutines.FlowPreview::class)
private suspend fun <T> CoroutineWorker.inTurn(id: Int, title: String, what: String, first: Work, shown: Flow<Work>, refused: (() -> T)?, run: (lost: () -> Boolean) -> T): T {
    val manager = applicationContext.getSystemService(NotificationManager::class.java)
    val graph = applicationContext.graph
    val session = graph.session
    val there = session.watched
    val log = graph.log
    suspend fun ask(work: Work): Boolean = try {
        setForeground(ForegroundInfo(id, notification(applicationContext, title, work), ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC))
        val given = withTimeoutOrNull(GIVEN_MS) { while (!graph.foreground()) delay(LOOK_MS); true } ?: false
        log.say(if (given) "$what: in the foreground" else "$what: the phone did not give it the foreground (not in it ${GIVEN_MS / 1000} s after it was asked for)")
        given
    } catch (e: CancellationException) {
        throw e                                 // the job was stopped while it asked: no answer of the phone's
    } catch (e: IllegalStateException) {
        // refused all the same (the screen left this instant, or the phone's settings forbid it): shown by hand
        log.say("$what: the phone refused it the foreground (${e.message ?: e.javaClass.simpleName})")
        false
    }
    val atStart = there.value
    val allowed = !atStart && graph.background()
    val let = allowed && !session.refused
    log.say("$what: started, try ${runAttemptCount + 1}, the screen ${if (atStart) "there" else "away"}" + when {
        let -> ", the phone lets the app run in the background"
        allowed -> ", the foreground not asked for: the phone did not give it since the screen was last there"
        else -> ""
    })
    try {
        var given = (atStart || let) && ask(first)  // before the first byte
        if (let && !given && there.value) given = ask(first)    // the screen came while it asked: once more, of an app in front now
        if (let && !given && !there.value) {
            session.refused = true
            if (refused != null) {
                log.say("$what: not run now, to be tried again as an ordinary job")
                return refused()
            }
        }
        return withContext(Dispatchers.IO) {
            val asking = if (atStart || given) null else launch { there.first { it }; ask(shown.first().takeIf { it is Work.Running } ?: first) }
            val posting = launch { shown.sample(SHOW_MS).collect { if (it is Work.Running) manager.notify(id, notification(applicationContext, title, it)) } }
            val lost = AtomicBoolean()
            val looking = launch {
                do delay(HELD_MS) while (graph.held())
                lost.set(true)
                log.say("$what: the phone does not hold the app for this job, and stops such an app within seconds")
            }
            try { run(lost::get) } finally { posting.cancel(); asking?.cancel(); looking.cancel() }
        }
    } finally {
        manager.cancel(id)                      // the ongoing one, posted by hand while the job is not in the foreground; a job stopped ends here too
        if (isStopped) {
            log.say("$what: stopped by the phone: ${Stops.say(stopReason)}")
            // the day's time in the foreground is over: the phone gives it to none in the background until the app was in front
            if (stopReason == WorkInfo.STOP_REASON_FOREGROUND_SERVICE_TIMEOUT && !there.value) session.refused = true
        }
    }
}

/** A job that copies or sends for minutes: in the foreground while the screen is or was there, with its progress shown. */
abstract class Job(context: Context, params: WorkerParameters, private val id: Int, private val title: String, private val what: String) : CoroutineWorker(context, params) {
    protected abstract val progress: MutableStateFlow<Work>
    /** What its notification follows while it runs: its progress, unless it says more. */
    protected open val shown: Flow<Work> get() = progress
    protected abstract fun run(): Work.Finished

    override suspend fun doWork(): Result {
        val done = inForeground(id, title, what, progress.value, shown) { run() }
        applicationContext.getSystemService(NotificationManager::class.java)
            .notify(id + 100, notification(applicationContext, title, done))        // what came of it stays to be read
        return Result.success()
    }
}

class CollectWorker(context: Context, params: WorkerParameters) : Job(context, params, 1, "Collecting", "collect job") {
    override val progress get() = applicationContext.graph.session.collect
    override val shown get() = applicationContext.graph.session.collecting
    override fun run() = applicationContext.graph.session.collectNow(inputData.getString("tree")?.let(Uri::parse), { isStopped })
}

class UploadWorker(context: Context, params: WorkerParameters) : Job(context, params, UPLOAD, UPLOADING, "upload job") {
    override val progress get() = applicationContext.graph.session.upload
    override fun run() = applicationContext.graph.session.let { s -> s.say(s.uploadNow { isStopped }) }
}

/**
 * The upload by itself. It runs when the phone is on an unmetered network, like the button's upload and under its
 * notification: in the foreground once the screen is there, or from its start where the phone lets the app run in
 * the background, an ordinary job otherwise (a run in a pocket is then one from start to end); a run the phone cuts
 * short, or one that finds no server (not at home), is tried again later with what went up kept; what only the pilot
 * can put right is said in a notification and not tried again. A run the phone does not hold the app for sends
 * nothing more and puts a new job in its place, which the phone starts and holds the app for: once since the app
 * started, tried again later like the others after that.
 */
class AutoUploadWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val g = applicationContext.graph
        if (!Auto.wanted(g.store.now)) return Result.success()                  // before the foreground: no notification for nothing
        var alone = false                                                       // the phone was seen not to hold the app for this run
        val result = inForeground<UploadResult?>(UPLOAD, UPLOADING, "upload by itself", Work.Running("connecting", 0, 0), g.session.upload, refused = { null }) { lost ->
            g.session.uploadNow { isStopped || lost() }.also { alone = lost() }
        } ?: return Result.retry()
        val next = Auto.next(result)
        if (alone && next == Next.LATER) {
            if (g.session.anew()) {
                g.log.say("upload by itself: started anew as a new job")
                g.runner.auto(anew = true)
            } else g.log.say("upload by itself: not started anew a second time since the app started, to be tried again later")
            return Result.retry()                                               // what stands if the new job did not take this one's place
        }
        g.log.say("upload by itself: " + when (next) { Next.LATER -> "to be tried again later"; Next.DONE -> "done"; Next.PILOT -> "left for the pilot to put right" })
        return when (next) {
            Next.LATER -> Result.retry()
            Next.DONE -> Result.success()                                       // the server's turn; uploadNow asked for the look-in
            Next.PILOT -> Result.success().also {
                applicationContext.getSystemService(NotificationManager::class.java).notify(UPLOAD + 100, notification(applicationContext, UPLOADING, g.session.say(result)))
            }
        }
    }
}

/** A look at what the server made of the batches handed in; again later while it is still busy with one, for a
 *  day at most (the app looks too whenever it is opened). When it reports a batch done, the phone's copy goes. */
class FollowWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val g = applicationContext.graph
        try {
            withContext(Dispatchers.IO) { g.uploader.refresh() }
        } catch (e: IOException) {
            g.log.say("look at the server, try ${runAttemptCount + 1} of ${TRIES + 1}: it could not be asked: ${e.message ?: e.javaClass.simpleName}")
            return if (runAttemptCount < TRIES) Result.retry() else Result.success()
        }
        return if (Auto.following(g.store.now) && runAttemptCount < TRIES) Result.retry() else Result.success()
    }

    companion object {
        const val TRIES = 24
    }
}
