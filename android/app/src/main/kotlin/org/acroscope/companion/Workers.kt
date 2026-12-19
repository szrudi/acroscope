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
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.sample
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.acroscope.companion.core.Auto
import org.acroscope.companion.core.Next
import java.io.IOException
import java.util.concurrent.TimeUnit

/** What starts a collect and an upload so that they go on when the screen is left. */
interface Runner {
    /** Collect what is there: the quad's log, and the clips of the card under `tree` when there is one. */
    fun collect(tree: Uri?)
    fun upload()
    /** An upload by itself, as soon as the phone is on a network that costs nothing. */
    fun auto()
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
    override fun auto() {
        WorkManager.getInstance(context).enqueueUniqueWork(AUTO, ExistingWorkPolicy.KEEP,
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
private const val UPLOADING = "Uploading to acroscope"

/**
 * `run`, which copies or sends for minutes, with what `shown` says of it as a notification (`first` until then): in
 * the foreground from the moment the screen is there, at its start or later. That is what keeps it going with the
 * screen off: an ordinary job is stopped, and its network taken away, minutes after the phone goes to sleep.
 *
 * With the screen away it does not ask. The phone gives the foreground only to an app in front, and WorkManager
 * lists a job as in the foreground before it asks the phone: one refused stays listed, and a job so listed is no
 * longer stopped (not when the phone dozes, not when its network is no longer the one it waited for).
 */
@OptIn(kotlinx.coroutines.FlowPreview::class)
private suspend fun <T> CoroutineWorker.inForeground(id: Int, title: String, first: Work, shown: Flow<Work>, run: () -> T): T {
    val manager = applicationContext.getSystemService(NotificationManager::class.java)
    val there = applicationContext.graph.session.watched
    suspend fun ask(work: Work) {
        try {
            setForeground(ForegroundInfo(id, notification(applicationContext, title, work), ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC))
        } catch (e: IllegalStateException) {
            // refused all the same (the screen left this instant, or the phone's settings forbid it): it runs on, shown by hand
        }
    }
    val atStart = there.value
    if (atStart) ask(first)                     // before the first byte
    try {
        return withContext(Dispatchers.IO) {
            val asking = if (atStart) null else launch { there.first { it }; ask(shown.first().takeIf { it is Work.Running } ?: first) }
            val posting = launch { shown.sample(1000).collect { if (it is Work.Running) manager.notify(id, notification(applicationContext, title, it)) } }
            try { run() } finally { posting.cancel(); asking?.cancel() }
        }
    } finally {
        manager.cancel(id)                      // the ongoing one, posted by hand while the job is not in the foreground; a job stopped ends here too
    }
}

/** A job that copies or sends for minutes: in the foreground while the screen is or was there, with its progress shown. */
abstract class Job(context: Context, params: WorkerParameters, private val id: Int, private val title: String) : CoroutineWorker(context, params) {
    protected abstract val progress: MutableStateFlow<Work>
    /** What its notification follows while it runs: its progress, unless it says more. */
    protected open val shown: Flow<Work> get() = progress
    protected abstract fun run(): Work.Finished

    override suspend fun doWork(): Result {
        val done = inForeground(id, title, progress.value, shown) { run() }
        applicationContext.getSystemService(NotificationManager::class.java)
            .notify(id + 100, notification(applicationContext, title, done))        // what came of it stays to be read
        return Result.success()
    }
}

class CollectWorker(context: Context, params: WorkerParameters) : Job(context, params, 1, "Collecting") {
    override val progress get() = applicationContext.graph.session.collect
    override val shown get() = applicationContext.graph.session.collecting
    override fun run() = applicationContext.graph.session.collectNow(inputData.getString("tree")?.let(Uri::parse), { isStopped })
}

class UploadWorker(context: Context, params: WorkerParameters) : Job(context, params, UPLOAD, UPLOADING) {
    override val progress get() = applicationContext.graph.session.upload
    override fun run() = applicationContext.graph.session.let { s -> s.say(s.uploadNow { isStopped }) }
}

/**
 * The upload by itself. It runs when the phone is on an unmetered network, like the button's upload and under its
 * notification: in the foreground once the screen is there, an ordinary job until then (a run in a pocket is one
 * from start to end); a run the phone cuts short, or one that finds no server (not at home), is tried again later
 * with what went up kept; what only the pilot can put right is said in a notification and not tried again.
 */
class AutoUploadWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val g = applicationContext.graph
        if (!Auto.wanted(g.store.now)) return Result.success()                  // before the foreground: no notification for nothing
        val result = inForeground(UPLOAD, UPLOADING, Work.Running("connecting", 0, 0), g.session.upload) { g.session.uploadNow { isStopped } }
        return when (Auto.next(result)) {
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
            return if (runAttemptCount < TRIES) Result.retry() else Result.success()
        }
        return if (Auto.following(g.store.now) && runAttemptCount < TRIES) Result.retry() else Result.success()
    }

    companion object {
        const val TRIES = 24
    }
}
