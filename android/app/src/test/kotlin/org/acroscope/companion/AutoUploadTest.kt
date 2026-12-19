package org.acroscope.companion

import android.app.ForegroundServiceStartNotAllowedException
import android.app.Notification
import android.content.Context
import android.content.pm.ServiceInfo
import androidx.test.core.app.ApplicationProvider
import androidx.work.ForegroundInfo
import androidx.work.ForegroundUpdater
import androidx.work.ListenableWorker.Result
import androidx.work.NetworkType
import androidx.work.WorkInfo
import androidx.work.WorkManager
import androidx.work.testing.TestListenableWorkerBuilder
import androidx.work.testing.WorkManagerTestInitHelper
import com.google.common.util.concurrent.ListenableFuture
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.acroscope.companion.core.DropException
import org.acroscope.companion.core.ServerStatus
import org.acroscope.companion.core.Stage
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import java.io.File
import java.io.IOException
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.ExecutionException
import java.util.concurrent.Executor
import java.util.concurrent.TimeUnit
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/** The unattended jobs as WorkManager runs them, with the app's parts replaced by stand-ins. */
@RunWith(RobolectricTestRunner::class)
class AutoUploadTest {
    private val context: Context = ApplicationProvider.getApplicationContext()
    private val w = World()

    @Before
    fun install() {
        (context as App).graph = w.graph
        WorkManagerTestInitHelper.initializeTestWorkManager(context)
    }

    private fun pending(): String {
        w.card(FakeFile("VID00001.mov", movie(100)))
        w.store.update { it.copy(settings = it.settings.copy(event = "park", autoUpload = true, url = "https://drop.example.org", token = "t".repeat(43), device = "field phone")) }
        w.session.collectNow(TREE) { false }
        w.runner.ran.clear()
        return w.store.now.batches.single().id
    }

    /**
     * The phone as a job that asks for the foreground meets it: it lets the job in, or refuses as it refuses a job
     * started while the app is not in front. `asked`: what was asked for, and the server's calls made before it.
     */
    private inner class Phone(private val refuses: Boolean = false) : ForegroundUpdater {
        val asked = mutableListOf<ForegroundInfo>()
        var before: List<String>? = null
        override fun setForegroundAsync(context: Context, id: UUID, foregroundInfo: ForegroundInfo): ListenableFuture<Void> {
            asked += foregroundInfo
            before = w.drop.calls.toList()
            val no = if (refuses) ForegroundServiceStartNotAllowedException("the app is not in front") else null
            return object : ListenableFuture<Void> {
                override fun addListener(listener: Runnable, executor: Executor) = executor.execute(listener)
                override fun cancel(mayInterruptIfRunning: Boolean) = false
                override fun isCancelled() = false
                override fun isDone() = true
                override fun get(): Void? = if (no != null) throw ExecutionException(no) else null
                override fun get(timeout: Long, unit: TimeUnit): Void? = get()
            }
        }
    }

    private fun auto(phone: Phone = Phone()): Result = runBlocking { TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(phone).build().doWork() }
    private fun follow(attempt: Int = 0): Result = runBlocking { TestListenableWorkerBuilder<FollowWorker>(context).setRunAttemptCount(attempt).build().doWork() }
    private fun notes() = shadowOf(context.getSystemService(android.app.NotificationManager::class.java)).allNotifications.map { shadowOf(it).contentText.toString() }

    @Test
    fun `the collect job's notification says what the erase by itself came to`() {
        w.store.update { it.copy(settings = it.settings.copy(autoErase = true)) }
        w.quads.fc = org.acroscope.companion.core.FakeFc("H Product:Blackbox flight data recorder\n".toByteArray() + ByteArray(5000) { 3 })
        w.quads.now = QuadState.Ready("OTTO")
        WorkRunner(context).collect(null)
        val end = System.currentTimeMillis() + 10_000
        while (androidx.work.WorkManager.getInstance(context).getWorkInfosForUniqueWork("collect").get().none { it.state.isFinished }) {
            check(System.currentTimeMillis() < end) { "the collect job did not finish" }
            Thread.sleep(20)
        }
        assertTrue(notes().any { "log saved" in it && "the quad's flash is erased" in it }, notes().toString())
    }

    /** Wait, in this thread, for what the jobs do in theirs. */
    private fun until(what: () -> Boolean) {
        val end = System.currentTimeMillis() + 10_000
        while (!what()) {
            check(System.currentTimeMillis() < end) { "not so after 10 s: ${notes()}" }
            Thread.sleep(20)
        }
    }

    private fun collectEnded() = WorkManager.getInstance(context).getWorkInfosForUniqueWork("collect").get().any { it.state.isFinished }

    @Test
    fun `while the collect job erases the quad by itself, its notification says to keep it plugged in`() {
        w.store.update { it.copy(settings = it.settings.copy(autoErase = true)) }
        val fc = org.acroscope.companion.core.FakeFc("H Product:Blackbox flight data recorder\n".toByteArray() + ByteArray(5000) { 3 })
        fc.eraseNeverEnds = true
        w.quads.fc = fc
        w.quads.now = QuadState.Ready("OTTO")
        WorkRunner(context).collect(null)
        try {
            until { notes().any { "keep it plugged in" in it } }               // what the screen says, with the screen gone
        val shown = shadowOf(context.getSystemService(android.app.NotificationManager::class.java)).allNotifications
        assertTrue(shown.all { shadowOf(it.contentIntent).savedIntent.component?.className == MainActivity::class.java.name })   // a tap opens the app
        } finally {
            fc.eraseNeverEnds = false
        }
        until { collectEnded() }
    }

    @Test
    fun `while the collect job frees the card by itself, its notification says to keep it in`() {
        val up = FakeFile("VID00001.mov", movie(100))
        w.card(up, writable = true)
        w.graph.collector.collect(w.cards.open(TREE), Long.MAX_VALUE)
        w.store.updateBatch(w.store.now.batches.single().id) { it.copy(stage = Stage.DONE) }
        w.card(up, FakeFile("VID00002.mov", movie(80)), writable = true)
        w.store.update { it.copy(settings = it.settings.copy(autoFree = true)) }
        up.hold = java.util.concurrent.CountDownLatch(1)
        WorkRunner(context).collect(TREE)
        try {
            until { notes().any { "keep it in" in it } }
        } finally {
            up.hold?.countDown()
        }
        until { collectEnded() }
        assertTrue(up.deleted)
    }

    @Test
    fun `the collect job, as the app enqueues it, is told which card to read`() {
        w.card(FakeFile("VID00001.mov", movie(100)))
        WorkRunner(context).collect(TREE)
        val end = System.currentTimeMillis() + 10_000
        while (androidx.work.WorkManager.getInstance(context).getWorkInfosForUniqueWork("collect").get().none { it.state.isFinished }) {
            check(System.currentTimeMillis() < end) { "the collect job did not finish" }
            Thread.sleep(20)
        }
        assertEquals(listOf("VID00001.mov"), w.store.now.batches.single().items.map { it.name })
    }

    @Test
    fun `at home the batch goes up, and a look at the server is asked for`() {
        val id = pending()
        assertEquals(Result.success(), auto())
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertEquals(listOf("follow"), w.runner.ran)
        assertEquals(emptyList(), notes())                                       // nothing to tell: it went
    }

    @Test
    fun `the upload by itself runs in the foreground from its first byte, under the notification the button's upload has`() {
        val id = pending()
        val phone = Phone()
        assertEquals(Result.success(), auto(phone))
        val asked = phone.asked.single()
        assertEquals(ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC, asked.foregroundServiceType)
        assertTrue(asked.notification.flags and Notification.FLAG_ONGOING_EVENT != 0)     // there while it runs
        assertEquals(emptyList(), phone.before)                                  // asked before anything was sent
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertEquals(emptyList(), notes())                                       // it went: nothing is left to read
        val button = Phone()
        runBlocking { TestListenableWorkerBuilder<UploadWorker>(context).setForegroundUpdater(button).build().doWork() }
        val theirs = button.asked.single()
        assertEquals(theirs.notificationId, asked.notificationId)                // one upload, one notification
        assertEquals("Uploading to acroscope", shadowOf(asked.notification).contentTitle.toString())
        assertEquals(shadowOf(theirs.notification).contentTitle.toString(), shadowOf(asked.notification).contentTitle.toString())
    }

    @Test
    fun `refused the foreground, the upload by itself runs as the ordinary job it was`() {
        val id = pending()
        val phone = Phone(refuses = true)                                        // started with the app not in front
        assertEquals(Result.success(), auto(phone))
        assertEquals(1, phone.asked.size)
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertEquals(emptyList(), notes())
    }

    @Test
    fun `a job the phone stops takes with it the progress it showed by hand`() {
        pending()
        val go = CountDownLatch(1)
        w.drop.hold = go
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(Phone(refuses = true)).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { notes().any { "VID00001.mov" in it } }                       // refused the foreground: its progress, posted by hand
            worker.stop(WorkInfo.STOP_REASON_DEVICE_STATE)                       // the phone dozes: the job is stopped, its coroutine cancelled
            run.cancel()
        } finally {
            go.countDown()
        }
        runBlocking { run.join() }
        assertEquals(emptyList(), notes())                                       // not left saying it uploads
        assertTrue("paused by the phone" in (w.session.upload.value as Work.Finished).message, w.session.upload.value.toString())
    }

    @Test
    fun `away from home it is tried again later, without a word`() {
        val id = pending()
        w.drop.fail = IOException("no route to host")
        assertEquals(Result.retry(), auto())
        assertEquals(Stage.PENDING, w.store.now.batch(id)!!.stage)
        w.refused(507, "the drop is full")
        assertEquals(Result.retry(), auto())
        assertEquals(emptyList(), notes())
        assertEquals(emptyList(), w.runner.ran)
    }

    @Test
    fun `what only the pilot can put right is said once and not tried again`() {
        pending()
        w.refused(401, "this door takes a paired device's token")
        assertEquals(Result.success(), auto())
        assertEquals(1, notes().size)
        assertTrue("pair it again" in notes().single(), notes().toString())
    }

    @Test
    fun `switched off, or with nothing waiting, a run does nothing`() {
        val id = pending()
        w.store.update { it.copy(settings = it.settings.copy(autoUpload = false)) }
        val phone = Phone()
        assertEquals(Result.success(), auto(phone))
        assertEquals(Stage.PENDING, w.store.now.batch(id)!!.stage)
        assertEquals(emptyList(), w.drop.calls)
        assertEquals(emptyList(), phone.asked)                                   // nothing to send: no notification comes and goes
    }

    @Test
    fun `the server is looked in on until it is done, and then the phone's copy goes`() {
        val id = pending()
        auto()
        w.drop.statuses[id] = ServerStatus("running")
        assertEquals(Result.retry(), follow())                                   // still busy: look again later
        assertTrue(File(w.store.dir(id), "VID00001.mov").exists())
        w.drop.fail = IOException("no route to host")
        assertEquals(Result.retry(), follow())                                   // not reachable now: later
        assertEquals(Result.success(), follow(attempt = FollowWorker.TRIES))     // but not for ever
        w.drop.fail = null
        assertEquals(Result.success(), follow(attempt = FollowWorker.TRIES))
        w.drop.statuses[id] = ServerStatus("done", "2026-12-12-park", null, listOf("2026-12-12_001"), emptyList())
        assertEquals(Result.success(), follow())
        assertEquals(Stage.DONE, w.store.now.batch(id)!!.stage)
        assertFalse(w.store.dir(id).exists())
    }

    @Test
    fun `a failed batch is not looked in on again by itself`() {
        val id = pending()
        auto()
        w.drop.statuses[id] = ServerStatus("failed", error = "boom")
        assertEquals(Result.success(), follow())
        assertEquals("failed", w.store.now.batch(id)!!.server!!.status)
    }

    @Test
    fun `the unattended upload waits for a network that costs nothing`() {
        val runner = WorkRunner(context)
        runner.auto()
        runner.follow()
        runner.upload()
        val work = WorkManager.getInstance(context)
        fun info(name: String): WorkInfo = work.getWorkInfosForUniqueWork(name).get().single()
        assertEquals(NetworkType.UNMETERED, info(WorkRunner.AUTO).constraints.requiredNetworkType)
        assertEquals(NetworkType.CONNECTED, info(WorkRunner.FOLLOW).constraints.requiredNetworkType)
        assertEquals(NetworkType.CONNECTED, info("upload").constraints.requiredNetworkType)   // the button's upload goes on any network: the pilot asked
        assertTrue(info(WorkRunner.FOLLOW).initialDelayMillis >= 60_000)
        runner.auto()                                                            // asked again while it waits: still one
        assertEquals(1, work.getWorkInfosForUniqueWork(WorkRunner.AUTO).get().size)
    }
}
