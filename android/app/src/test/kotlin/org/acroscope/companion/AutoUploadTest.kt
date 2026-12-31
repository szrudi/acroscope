package org.acroscope.companion

import android.app.ForegroundServiceStartNotAllowedException
import android.app.Notification
import android.content.Context
import android.content.pm.ServiceInfo
import androidx.test.core.app.ApplicationProvider
import androidx.work.CoroutineWorker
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
import kotlinx.coroutines.withTimeout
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
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** The unattended jobs as WorkManager runs them, with the app's parts replaced by stand-ins. */
@RunWith(RobolectricTestRunner::class)
class AutoUploadTest {
    private val context: Context = ApplicationProvider.getApplicationContext()
    private var w = World()

    @Before
    fun install() {
        (context as App).graph = w.graph
        WorkManagerTestInitHelper.initializeTestWorkManager(context)
    }

    /** The app as the phone starts it anew for a job: what the last one stored and nothing else of it, the screen away. */
    private fun anew() {
        w = World(w.drop, w.cards, w.quads, w.clock, w.root).also { it.background = w.background }
        (context as App).graph = w.graph
    }

    private fun pending(): String {
        w.card(FakeFile("VID00001.mov", movie(100)))
        w.store.update { it.copy(settings = it.settings.copy(event = "park", autoUpload = true, url = "https://drop.example.org", token = "t".repeat(43), device = "field phone")) }
        w.session.collectNow(TREE) { false }
        w.runner.ran.clear()
        return w.store.now.batches.single().id
    }

    /** One more clip collected, into a batch of its own, to go up. */
    private fun pending2() {
        w.card(FakeFile("VID00001.mov", movie(100)), FakeFile("VID00002.mov", movie(200)))
        w.session.collectNow(TREE) { false }
        w.runner.ran.clear()
    }

    /**
     * The phone as a job that asks for the foreground meets it: it lets the job in, or refuses as it refuses an app
     * that is not in front. `asked`: what was asked for, and the server's calls made before it. With `inAfter`, the
     * job is in the foreground that many ms after the ask and not before, as on a phone, which is asked in another
     * thread once WorkManager took the ask; `atAnswer`: the server's calls made by then.
     */
    private inner class Phone(private val refuses: Boolean = false, private val inAfter: Long? = null) : ForegroundUpdater {
        val asked = java.util.concurrent.CopyOnWriteArrayList<ForegroundInfo>()
        var before: List<String>? = null
        @Volatile var atAnswer: List<String>? = null
        override fun setForegroundAsync(context: Context, id: UUID, foregroundInfo: ForegroundInfo): ListenableFuture<Void> {
            asked += foregroundInfo
            before = w.drop.calls.toList()
            if (inAfter != null) {
                w.foreground = false
                kotlin.concurrent.thread { Thread.sleep(inAfter); atAnswer = w.drop.calls.toList(); w.foreground = true }
            }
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

    /** [phone], and what the pilot does as each ask of a job's reaches it (the first is 1). */
    private fun pilot(phone: Phone, does: (ask: Int) -> Unit) =
        ForegroundUpdater { context, id, info -> does(phone.asked.size + 1); phone.setForegroundAsync(context, id, info) }

    /** A job to its end, in this thread. One left waiting for what never comes is a failure here after 20 s, not a run
     *  that hangs (one blocked inside a call is not ended by this). */
    private fun <T> ended(job: suspend () -> T): T = runBlocking { withTimeout(20_000) { job() } }
    /** A run of the upload by itself, the first try as WorkManager counts them unless said otherwise. */
    private fun auto(phone: Phone = Phone(), attempt: Int = 0): Result =
        ended { TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(phone).setRunAttemptCount(attempt).build().doWork() }
    private fun follow(attempt: Int = 0): Result = runBlocking { TestListenableWorkerBuilder<FollowWorker>(context).setRunAttemptCount(attempt).build().doWork() }
    private fun notes() = shadowOf(context.getSystemService(android.app.NotificationManager::class.java)).allNotifications.map { shadowOf(it).contentText.toString() }
    /** The notification under a number: 2 is an upload's progress while it runs, 102 what came of it, left to be read. */
    private fun note(id: Int): Notification? = shadowOf(context.getSystemService(android.app.NotificationManager::class.java)).getNotification(id)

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
    fun `with the screen there, the upload by itself runs in the foreground from its first byte, under the notification the button's upload has`() {
        val id = pending()
        w.session.watched.value = true
        val phone = Phone()
        assertEquals(Result.success(), auto(phone))
        val asked = phone.asked.single()
        assertEquals(ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC, asked.foregroundServiceType)
        assertTrue(asked.notification.flags and Notification.FLAG_ONGOING_EVENT != 0)     // there while it runs
        assertEquals(emptyList(), phone.before)                                  // asked before anything was sent
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertEquals(emptyList(), notes())                                       // it went: nothing is left to read
        w.session.upload.value = Work.Running("connecting", 0, 100)              // as a press of Upload leaves it
        val button = Phone()
        ended { TestListenableWorkerBuilder<UploadWorker>(context).setForegroundUpdater(button).build().doWork() }
        val theirs = button.asked.single()
        assertEquals(theirs.notificationId, asked.notificationId)                // one upload, one notification
        assertEquals("Uploading to acroscope", shadowOf(asked.notification).contentTitle.toString())
        assertEquals(shadowOf(theirs.notification).contentTitle.toString(), shadowOf(asked.notification).contentTitle.toString())
        assertTrue(theirs.notification.flags and Notification.FLAG_ONGOING_EVENT != 0)    // the button's begins as progress too,
        assertEquals("connecting", shadowOf(theirs.notification).contentText.toString())  // with the line the press left
        assertNull(note(asked.notificationId))                                   // the progress went with the run,
        assertEquals("nothing to upload", shadowOf(note(asked.notificationId + 100)!!).contentText.toString())   // what came of it stays, under a number of its own
    }

    // WorkManager lists a job as in the foreground before it asks the phone, and no longer stops one listed: a job
    // that asks where the phone refuses (the app not in front) would be one neither Doze nor a lost Wi-Fi ends.
    @Test
    fun `started with the screen away, the upload by itself asks for no foreground`() {
        val id = pending()
        val phone = Phone()                                                      // would let it in: it is not asked
        assertEquals(Result.success(), auto(phone))
        assertEquals(emptyList<ForegroundInfo>(), phone.asked.toList())
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertEquals(emptyList(), notes())
    }

    // An app the phone lets run in the background (battery use "Unrestricted") is given the foreground with the screen
    // away too: a run that starts in a pocket, or starts again there after its network broke, then goes on as one
    // that started with the screen there does.
    @Test
    fun `let run in the background, a run that starts with the screen away is in the foreground from its first byte`() {
        val id = pending()
        w.background = true
        val phone = Phone()
        assertEquals(Result.success(), auto(phone, attempt = 1))
        val asked = phone.asked.single()
        assertEquals(ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC, asked.foregroundServiceType)
        assertEquals(emptyList(), phone.before)                                  // before any word with the server
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertEquals(listOf("upload by itself: started, try 2, the screen away, the phone lets the app run in the background", "upload by itself: in the foreground"),
            logged().filter { it.startsWith("upload by itself: ") }.take(2))
    }

    // Refused all the same, the job is one WorkManager lists as in the foreground and no longer stops: sending on, it
    // would send on over a network that costs.
    @Test
    fun `refused the foreground in the background, a run sends nothing and is tried again, then as the ordinary job the phone can stop`() {
        val id = pending()
        w.background = true
        val no = Phone(refuses = true)
        assertEquals(Result.retry(), auto(no))
        assertEquals(1, no.asked.size)
        assertEquals(emptyList(), w.drop.calls.toList())                         // not a word with the server
        assertEquals(Stage.PENDING, w.store.now.batch(id)!!.stage)
        assertEquals(listOf("upload by itself: started, try 1, the screen away, the phone lets the app run in the background",
            "upload by itself: the phone refused it the foreground (the app is not in front)",
            "upload by itself: not run now, to be tried again as an ordinary job"), logged().takeLast(3))
        val phone = Phone()                                                      // would let it in: it is not asked again
        assertEquals(Result.success(), auto(phone))
        assertEquals(emptyList<ForegroundInfo>(), phone.asked.toList())
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertTrue("upload by itself: started, try 1, the screen away, $UNASKED" in logged(), logged().toString())
    }

    // WorkManager asks the phone in two steps and keeps the phone's no to the second to itself (the day's time for
    // jobs in the foreground used up, by the phone's count): it takes the ask, and the job is in no foreground. So
    // the job looks at the phone, and what it finds missing is a refusal like one it is told of.
    @Test
    fun `not in the foreground though WorkManager took the ask, a run in the background sends nothing and is tried again as the ordinary job`() {
        val id = pending()
        w.background = true
        w.foreground = false
        val quiet = Phone()
        assertEquals(Result.retry(), auto(quiet))
        assertEquals(1, quiet.asked.size)
        assertEquals(emptyList(), w.drop.calls.toList())                         // not a word with the server
        assertEquals(Stage.PENDING, w.store.now.batch(id)!!.stage)
        assertEquals(listOf("upload by itself: started, try 1, the screen away, the phone lets the app run in the background",
            "upload by itself: $MISSING",
            "upload by itself: not run now, to be tried again as an ordinary job"), logged().takeLast(3))
        assertEquals(emptyList(), notes())
        val phone = Phone()                                                      // not asked again
        assertEquals(Result.success(), auto(phone, attempt = 1))
        assertEquals(emptyList<ForegroundInfo>(), phone.asked.toList())
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertTrue("upload by itself: started, try 2, the screen away, $UNASKED" in logged(), logged().toString())
    }

    @Test
    fun `the phone puts a job in the foreground a moment after the ask, and the job waits for that before its first byte`() {
        val id = pending()
        w.background = true
        val phone = Phone(inAfter = 400)
        assertEquals(Result.success(), auto(phone))
        assertEquals(emptyList(), phone.atAnswer)                                // nothing sent while the answer was out
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertTrue("upload by itself: in the foreground" in logged(), logged().toString())
        assertTrue(logged().none { "did not give" in it || "refused" in it }, logged().toString())
    }

    @Test
    fun `with the screen there, a foreground the phone did not give is said, and the run goes up all the same`() {
        val id = pending()
        w.session.watched.value = true
        w.foreground = false
        assertEquals(Result.success(), auto(Phone()))
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)             // a pilot is at it
        assertTrue("upload by itself: $MISSING" in logged(), logged().toString())
        assertTrue(logged().none { it.endsWith("in the foreground") }, logged().toString())
    }

    // The phone stops a job in the foreground once the app has had its day's time there, by the phone's count, and
    // then lets none into it from the background until the app was in front.
    @Test
    fun `stopped for the day's time in the foreground, the next run in the background asks for none and says so, until the screen was there`() {
        val id = pending()
        w.background = true
        val go = CountDownLatch(1)
        w.drop.hold = go
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(Phone()).setRunAttemptCount(0).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { w.drop.calls.any { it.startsWith("upload") } }               // under way, in the foreground
            worker.stop(WorkInfo.STOP_REASON_FOREGROUND_SERVICE_TIMEOUT)
            run.cancel()
        } finally {
            go.countDown()
        }
        ended { run.join() }
        assertEquals("upload by itself: stopped by the phone: the day's time for jobs in the foreground is used up, by the phone's count (-128)", logged().last())
        w.drop.hold = null
        val next = Phone()
        assertEquals(Result.success(), auto(next, attempt = 1))
        assertEquals(emptyList<ForegroundInfo>(), next.asked.toList())
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertTrue("upload by itself: started, try 2, the screen away, $UNASKED" in logged(), logged().toString())
        ended { w.session.watch(true).cancel(); w.session.watch(false).join() }  // the pilot opened the app, and left it
        pending2()
        val again = Phone()
        assertEquals(Result.success(), auto(again))
        assertEquals(1, again.asked.size)
    }

    // WorkManager starts the next try the moment it has told a job to stop, and does not wait for that job to come to
    // its end: a job stopped at its upload is still letting go of a piece then. On the usual day (collected at the
    // field, home later) the time before the next try is long over, and that try starts at once.
    @Test
    fun `stopped for the day's time in the foreground, a next try that starts before the stopped one has come to its end asks for none either`() {
        val id = pending()
        w.background = true
        val go = CountDownLatch(1)
        w.drop.hold = go
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(Phone()).setRunAttemptCount(0).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        val next = Phone()                                                       // would let it in: it is not asked
        val second = try {
            until { w.drop.calls.any { it.startsWith("upload") } }               // under way, in the foreground
            worker.stop(WorkInfo.STOP_REASON_FOREGROUND_SERVICE_TIMEOUT)         // as WorkManager stops one: told, then cancelled
            run.cancel()
            assertTrue(logged().none { "stopped by the phone" in it }, logged().toString())   // the stopped one is still at its upload
            CoroutineScope(Dispatchers.Default).async {
                TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(next).setRunAttemptCount(1).build().doWork()
            }.also {
                val end = System.currentTimeMillis() + 1500                      // time to ask, were it to
                while (next.asked.isEmpty() && System.currentTimeMillis() < end) Thread.sleep(20)
            }
        } finally {
            go.countDown()
        }
        assertEquals(Result.success(), ended { second.await() })
        ended { run.join() }
        assertEquals(emptyList<ForegroundInfo>(), next.asked.toList())
        val said = logged()
        val stopped = said.indexOfFirst { it.startsWith("upload by itself: stopped by the phone: ") && it.endsWith("(-128)") }
        val started = said.indexOf("upload by itself: started, try 2, the screen away, $UNASKED")
        assertTrue(stopped in 0 until started, said.toString())                  // one after the other in the log too
        assertTrue("upload by itself: try 2 waits for the run before it to end" in said.take(stopped), said.toString())
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)             // and it goes up, as the ordinary job
        assertTrue(w.store.now.foregroundRefused)
    }

    @Test
    fun `stopped for another reason, the next run in the background asks for the foreground again`() {
        pending()
        w.background = true
        val go = CountDownLatch(1)
        w.drop.hold = go
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(Phone()).setRunAttemptCount(0).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { w.drop.calls.any { it.startsWith("upload") } }
            worker.stop(WorkInfo.STOP_REASON_CONSTRAINT_CONNECTIVITY)            // the Wi-Fi went
            run.cancel()
        } finally {
            go.countDown()
        }
        ended { run.join() }
        w.drop.hold = null
        val next = Phone()
        assertEquals(Result.success(), auto(next, attempt = 1))
        assertEquals(1, next.asked.size)
    }

    // The phone can let a job in and stop it within the same moment (its count of the day's time was full): the stop
    // then comes while the job still waits to see itself in the foreground.
    @Test
    fun `stopped while it waits for the phone's answer, a job says why and sends nothing`() {
        pending()
        w.background = true
        w.foreground = false
        val phone = Phone()
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(phone).setRunAttemptCount(0).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        until { phone.asked.size == 1 }
        worker.stop(WorkInfo.STOP_REASON_FOREGROUND_SERVICE_TIMEOUT)
        run.cancel()
        ended { run.join() }
        assertEquals(listOf("upload by itself: started, try 1, the screen away, the phone lets the app run in the background",
            "upload by itself: stopped by the phone: the day's time for jobs in the foreground is used up, by the phone's count (-128)"), logged().takeLast(2))
        assertEquals(emptyList(), w.drop.calls.toList())
        w.foreground = true
        val next = Phone()
        assertEquals(Result.success(), auto(next, attempt = 1))
        assertEquals(emptyList<ForegroundInfo>(), next.asked.toList())           // the phone gives it to none now
    }

    @Test
    fun `whether a job is in the foreground is asked of the phone, about the service the jobs run under`() {
        val phone = shadowOf(context.getSystemService(android.app.ActivityManager::class.java))
        fun service(name: String, foreground: Boolean) = android.app.ActivityManager.RunningServiceInfo().also {
            it.service = android.content.ComponentName(context.packageName, name)
            it.foreground = foreground
        }
        phone.setServices(emptyList())
        assertFalse(context.jobsInForeground())
        phone.setServices(listOf(service("androidx.work.impl.foreground.SystemForegroundService", false), service("org.example.Player", true)))
        assertFalse(context.jobsInForeground())                                  // started, and not in the foreground: the phone's no
        phone.setServices(listOf(service("androidx.work.impl.foreground.SystemForegroundService", true)))
        assertTrue(context.jobsInForeground())
    }

    @Test
    fun `once the screen was there again, a run in the background asks the phone again`() {
        pending()
        w.background = true
        assertEquals(Result.retry(), auto(Phone(refuses = true)))
        ended { w.session.watch(true).cancel(); w.session.watch(false).join() }  // the pilot opened the app, and left it
        val phone = Phone()
        assertEquals(Result.success(), auto(phone))
        assertEquals(1, phone.asked.size)
    }

    // A later try can find the app gone (swiped out, or put away by the phone) and be started in a new one. That one
    // knows what the phone refused the last: it would ask, wait for an answer that does not come, and lose the try.
    @Test
    fun `not given the foreground, the next try asks for none in an app the phone started anew either`() {
        val id = pending()
        w.background = true
        w.foreground = false
        assertEquals(Result.retry(), auto(Phone()))
        anew()
        val phone = Phone()                                                      // would let it in: it is not asked
        assertEquals(Result.success(), auto(phone, attempt = 1))
        assertEquals(emptyList<ForegroundInfo>(), phone.asked.toList())
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertTrue("upload by itself: started, try 2, the screen away, $UNASKED" in logged(), logged().toString())
    }

    @Test
    fun `stopped for the day's time in the foreground, the next try asks for none in an app the phone started anew either`() {
        val id = pending()
        w.background = true
        val go = CountDownLatch(1)
        w.drop.hold = go
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(Phone()).setRunAttemptCount(0).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { w.drop.calls.any { it.startsWith("upload") } }               // under way, in the foreground
            worker.stop(WorkInfo.STOP_REASON_FOREGROUND_SERVICE_TIMEOUT)
            run.cancel()
        } finally {
            go.countDown()
        }
        ended { run.join() }
        w.drop.hold = null
        anew()
        val next = Phone()
        assertEquals(Result.success(), auto(next, attempt = 1))
        assertEquals(emptyList<ForegroundInfo>(), next.asked.toList())
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertTrue("upload by itself: started, try 2, the screen away, $UNASKED" in logged(), logged().toString())
    }

    @Test
    fun `the screen there gives the ask back to an app started anew, and to the one started after it`() {
        pending()
        w.background = true
        assertEquals(Result.retry(), auto(Phone(refuses = true)))
        anew()
        ended { w.session.watch(true).cancel(); w.session.watch(false).join() }  // the pilot opened the app, and left it
        anew()                                                                   // and swiped it out
        val phone = Phone()
        assertEquals(Result.success(), auto(phone, attempt = 1))
        assertEquals(1, phone.asked.size)
    }

    // A job runs in the app's process, and the phone stops an app it holds for nothing within seconds, with what runs
    // in it. WorkManager can leave a job running in such an app: started in one that a swipe ended, it takes that for
    // a force stop, schedules its jobs again, and gives back the phone's job for this one while the work goes on.

    /** A run of the job `W` that the server holds up until `seen` is so (`slow`: at its first word, and not at the
     *  first file): its end. */
    private inline fun <reified W : CoroutineWorker> heldUp(slow: Boolean = false, phone: Phone = Phone(), attempt: Int = 0, crossinline seen: () -> Boolean): Result {
        val go = CountDownLatch(1)
        if (slow) w.drop.slow = go else w.drop.hold = go
        val worker = TestListenableWorkerBuilder<W>(context).setForegroundUpdater(phone).setRunAttemptCount(attempt).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { seen() }
        } finally {
            go.countDown()
            runBlocking { kotlinx.coroutines.withTimeoutOrNull(10_000) { run.join() } }   // also when the wait gave up: no run left over for the next test
        }
        return ended { run.await() }
    }

    /** A run of the upload by itself in an app the phone does not hold, still sending when the job sees that: its end. */
    private fun notHeld(phone: Phone = Phone(), attempt: Int = 0): Result {
        w.held = false
        val said = logged().count { it.endsWith(NOT_HELD) }
        return heldUp<AutoUploadWorker>(phone = phone, attempt = attempt) { logged().count { it.endsWith(NOT_HELD) } > said }
    }

    @Test
    fun `not held by the phone, the upload by itself sends nothing more and starts itself anew as a new job`() {
        val id = pending()
        val before = logged().size
        assertEquals(Result.retry(), notHeld())                                  // what stands if the new job did not take this one's place
        assertEquals(listOf("auto anew"), w.runner.ran)
        assertEquals(Stage.PENDING, w.store.now.batch(id)!!.stage)               // the file it was at is not sent on, the batch not handed in
        assertTrue(w.drop.calls.none { it.startsWith("commit") }, w.drop.calls.toString())
        assertEquals(listOf("upload by itself: $NOT_HELD", "upload run ended: stopped, what went up stays", "upload by itself: started anew as a new job"), logged().drop(before).takeLast(3))
        assertEquals(emptyList(), notes())                                       // its progress, shown by hand, went with it
        assertTrue("it goes on by itself" in (w.session.upload.value as Work.Finished).message, w.session.upload.value.toString())
    }

    @Test
    fun `not held a second time since the app started, it is tried again later, and started anew again only in an app the phone started anew`() {
        pending()
        notHeld()
        w.runner.ran.clear()
        assertEquals(Result.retry(), notHeld())
        assertEquals(emptyList(), w.runner.ran)                                  // not round and round: WorkManager's wait comes first
        assertEquals("upload by itself: not started anew a second time since the app started, to be tried again later", logged().last())
        anew()
        assertEquals(Result.retry(), notHeld())
        assertEquals(listOf("auto anew"), w.runner.ran)
    }

    // A try that waits for its turn is one WorkManager counts: the log has it, and what became of it.
    @Test
    fun `a try that starts while the run before it is still under way says that it waits, and stopped by the phone there, that too`() {
        val id = pending()
        val go = CountDownLatch(1)
        w.drop.hold = go
        val first = CoroutineScope(Dispatchers.Default).async { TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(Phone()).setRunAttemptCount(0).build().doWork() }
        val phone = Phone()
        try {
            until { w.drop.calls.any { it.startsWith("upload") } }               // the first is at its upload
            val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(phone).setRunAttemptCount(1).build()
            val second = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
            until { "upload by itself: try 2 waits for the run before it to end" in logged() }
            worker.stop(WorkInfo.STOP_REASON_CONSTRAINT_CONNECTIVITY)            // as WorkManager stops one: told, then cancelled
            second.cancel()
            ended { second.join() }
        } finally {
            go.countDown()
        }
        assertEquals(Result.success(), ended { first.await() })
        val said = logged()
        assertTrue(said.any { it.startsWith("upload by itself: stopped by the phone while it waited: ") && it.endsWith("(7)") }, said.toString())
        assertTrue(said.none { "started, try 2" in it }, said.toString())        // it never had its turn
        assertEquals(emptyList<ForegroundInfo>(), phone.asked.toList())
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
    }

    // Each job waits for a run of its own kind only: the button's job starts, and says so, beside a run of the upload
    // by itself. What it sends still waits for that run at the uploader, as ever.
    @Test
    fun `the button's upload starts while a run of the upload by itself is still under way`() {
        val id = pending()
        val go = CountDownLatch(1)
        w.drop.hold = go
        val itself = CoroutineScope(Dispatchers.Default).async { TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(Phone()).build().doWork() }
        val button = try {
            until { w.drop.calls.any { it.startsWith("upload") } }               // the upload by itself is at its upload
            CoroutineScope(Dispatchers.Default).async { TestListenableWorkerBuilder<UploadWorker>(context).setForegroundUpdater(Phone()).build().doWork() }
                .also { until { logged().any { it.startsWith("upload job: started") } } }   // and the button's job has started beside it
        } finally {
            go.countDown()
        }
        assertEquals(Result.success(), ended { itself.await() })
        assertEquals(Result.success(), ended { button.await() })
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
    }

    @Test
    fun `not given the foreground in the background, with the screen there by then, a run goes on and asks again, and nothing is kept`() {
        val id = pending()
        w.background = true
        w.foreground = false                                                     // asked in a pocket, the phone gives it none
        val phone = Phone()
        // the pilot opens the app as the job's ask goes to the phone; to the app in front the phone gives it
        val opened = pilot(phone) { ask -> if (ask == 1) w.session.watched.value = true else w.foreground = true }
        assertEquals(Result.success(), ended { TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(opened).build().doWork() })
        assertEquals(2, phone.asked.size)
        assertEquals(emptyList(), phone.before)                                  // asked again before its first word with the server
        assertEquals(listOf("upload by itself: $MISSING", "upload by itself: in the foreground"), logged().filter { "the foreground" in it && "started" !in it })
        assertFalse(w.store.now.foregroundRefused)
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
    }

    // The pilot only passed by: there as the phone's first answer was read, gone by the second, which is no again.
    // The run must not go on in a pocket, taken by WorkManager for one in the foreground and in none.
    @Test
    fun `not given the foreground in the background nor at a second ask, the screen there for a moment between, a run sends nothing and is tried again`() {
        val id = pending()
        w.background = true
        w.foreground = false
        val phone = Phone()
        val passing = pilot(phone) { ask -> w.session.watched.value = ask == 1 }
        assertEquals(Result.retry(), ended { TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(passing).build().doWork() })
        assertEquals(2, phone.asked.size)
        assertEquals(emptyList(), w.drop.calls.toList())                         // not a word with the server
        assertEquals(Stage.PENDING, w.store.now.batch(id)!!.stage)
        assertTrue(w.store.now.foregroundRefused)
        assertEquals("upload by itself: not run now, to be tried again as an ordinary job", logged().last())
    }

    @Test
    fun `stopped for the day's time in the foreground, with the screen there by the time the stopped run has come to its end, nothing is kept`() {
        pending()
        w.background = true
        val go = CountDownLatch(1)
        w.drop.hold = go
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(Phone()).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { w.drop.calls.any { it.startsWith("upload") } }               // under way, in the foreground
            worker.stop(WorkInfo.STOP_REASON_FOREGROUND_SERVICE_TIMEOUT)
            run.cancel()
            w.session.watched.value = true                                       // the pilot opens the app while the stopped run lets go of its piece
        } finally {
            go.countDown()
        }
        ended { run.join() }
        assertTrue(logged().any { it.startsWith("upload by itself: stopped by the phone: ") && it.endsWith("(-128)") }, logged().toString())
        assertFalse(w.store.now.foregroundRefused)
    }

    // The whole of what an app swiped away meets on a later try, in one: the phone starts the app anew for it, the
    // refusal is the one the last app kept, WorkManager gives back the phone's job and the work runs on unheld. Then
    // the job put in its place runs in that same app, held now.
    @Test
    fun `in an app started anew with the refusal kept and not held, a try asks for nothing and starts itself anew, and the new job goes up without asking`() {
        val id = pending()
        w.background = true
        w.foreground = false
        assertEquals(Result.retry(), auto(Phone()))                              // the phone gave it no foreground: kept
        anew()                                                                   // swiped away, and started by the phone for the next try
        val first = Phone()                                                      // would let it in: it is not asked
        assertEquals(Result.retry(), notHeld(first, attempt = 2))
        assertEquals(emptyList<ForegroundInfo>(), first.asked.toList())
        assertEquals(listOf("upload by itself: started, try 3, the screen away, $UNASKED", "upload by itself: $NOT_HELD", "upload run ended: stopped, what went up stays",
            "upload by itself: started anew as a new job"), logged().filter { it.startsWith("upload by itself: ") || it.startsWith("upload run ended") })
        assertEquals(listOf("auto anew"), w.runner.ran)
        assertEquals(Stage.PENDING, w.store.now.batch(id)!!.stage)
        assertTrue(w.store.now.foregroundRefused)                                // the stop did not lift it
        w.held = true                                                            // the new job is one the phone holds the app for
        w.runner.ran.clear()
        val second = Phone()
        assertEquals(Result.success(), auto(second))
        assertEquals(emptyList<ForegroundInfo>(), second.asked.toList())         // nor is the new job
        assertEquals(listOf("upload by itself: started, try 1, the screen away, $UNASKED", "upload run ended: everything is up, 1 batch handed in", "upload by itself: done"),
            logged().filter { it.startsWith("upload by itself: ") || it.startsWith("upload run ended") }.takeLast(3))
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertEquals(listOf("follow"), w.runner.ran)                             // no third job: this one was held
    }

    @Test
    fun `held at its first look and no longer at a later one, the upload by itself still sees it and starts itself anew`() {
        val id = pending()
        assertEquals(Result.retry(), heldUp<AutoUploadWorker> {
            if (w.looks.get() > 0) w.held = false                                // given back after the job has looked once
            logged().any { it.endsWith(NOT_HELD) }
        })
        assertTrue(w.looks.get() >= 2, w.looks.get().toString())                 // seen at a later look, not at the first
        assertEquals(listOf("auto anew"), w.runner.ran)
        assertEquals(Stage.PENDING, w.store.now.batch(id)!!.stage)
    }

    @Test
    fun `in the foreground from its start in the background, a run does not ask again when the screen comes`() {
        val id = pending()
        w.background = true
        val go = CountDownLatch(1)
        w.drop.hold = go
        val phone = Phone()
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(phone).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { w.drop.calls.any { it.startsWith("upload") } }               // under way, in the foreground
            w.session.watched.value = true                                       // the pilot opens the app
            Thread.sleep(300)                                                    // time for a second ask from beside the run
        } finally {
            go.countDown()
        }
        assertEquals(Result.success(), ended { run.await() })
        assertEquals(1, phone.asked.size)
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
    }

    // WorkManager may start a job in the app a moment before the phone's own job for it is there, and the one it gives
    // back it gives back a moment after the start: what the phone says at a job's start is not yet so.
    @Test
    fun `held only a moment after its start, a run goes up as ever`() {
        val id = pending()
        w.held = false
        var began = 0L
        assertEquals(Result.success(), heldUp<AutoUploadWorker> {
            if (began == 0L && w.drop.calls.any { it.startsWith("upload") }) began = System.currentTimeMillis()
            if (began != 0L && System.currentTimeMillis() - began > 300) w.held = true   // the phone's own job for it is there a moment after the run began
            w.held && w.looks.get() > 0                                          // held up until the job has looked
        })
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertTrue(logged().none { it.endsWith(NOT_HELD) }, logged().toString())
        assertFalse("auto anew" in w.runner.ran, w.runner.ran.toString())
    }

    @Test
    fun `not held, what only the pilot can put right is still said, and left for the pilot`() {
        pending()
        w.held = false
        w.refused(401, "this door takes a paired device's token")
        assertEquals(Result.success(), heldUp<AutoUploadWorker>(slow = true) { logged().any { it.endsWith(NOT_HELD) } })   // the server's no comes after the job has looked
        assertEquals(emptyList(), w.runner.ran)                                  // no new job for what a new try cannot mend
        assertEquals("upload by itself: left for the pilot to put right", logged().last())
        assertNotNull(note(102))
    }

    @Test
    fun `the button's upload, not held, says so to the log and still goes up`() {
        val id = pending()
        w.held = false
        assertEquals(Result.success(), heldUp<UploadWorker> { "upload job: $NOT_HELD" in logged() })
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertFalse("auto anew" in w.runner.ran, w.runner.ran.toString())
    }

    @Test
    fun `started anew, the upload by itself is a new job in the place of the one there was`() {
        val runner = WorkRunner(context)
        val work = WorkManager.getInstance(context)
        fun job(): WorkInfo = work.getWorkInfosForUniqueWork(WorkRunner.AUTO).get().single()
        runner.auto()
        val first = job().id
        runner.auto()                                                            // asked again: the one that waits is kept
        assertEquals(first, job().id)
        runner.auto(anew = true)
        val new = job()                                                          // one still, and another
        assertTrue(new.id != first)
        assertEquals(WorkInfo.State.ENQUEUED, new.state)
        assertEquals(NetworkType.UNMETERED, new.constraints.requiredNetworkType)
    }

    @Test
    fun `whether the phone holds the app is asked of the phone, which holds one it runs a job in and not one it only keeps for later`() {
        val phone = shadowOf(context.getSystemService(android.app.ActivityManager::class.java))
        fun app(importance: Int) = phone.setProcesses(listOf(android.app.ActivityManager.RunningAppProcessInfo().also {
            it.pid = android.os.Process.myPid()
            it.importance = importance
        }))
        app(android.app.ActivityManager.RunningAppProcessInfo.IMPORTANCE_CACHED)
        assertFalse(heldByThePhone())
        app(android.app.ActivityManager.RunningAppProcessInfo.IMPORTANCE_PERCEPTIBLE)   // while the phone runs a job of the app's
        assertTrue(heldByThePhone())
        app(android.app.ActivityManager.RunningAppProcessInfo.IMPORTANCE_SERVICE)
        assertTrue(heldByThePhone())
        app(android.app.ActivityManager.RunningAppProcessInfo.IMPORTANCE_FOREGROUND_SERVICE)
        assertTrue(heldByThePhone())
        app(android.app.ActivityManager.RunningAppProcessInfo.IMPORTANCE_TOP_SLEEPING)  // the app open, the phone asleep
        assertTrue(heldByThePhone())
        app(android.app.ActivityManager.RunningAppProcessInfo.IMPORTANCE_CANT_SAVE_STATE)   // the last below "kept for later"
        assertTrue(heldByThePhone())
        app(android.app.ActivityManager.RunningAppProcessInfo.IMPORTANCE_GONE)
        assertFalse(heldByThePhone())
    }

    // What a job asks of the phone is handed to it by the app itself, in one line: without it every other test here is
    // green, and a job in an app the phone holds for nothing runs on until the phone stops the app.
    @Test
    fun `the app as the phone starts it hands the jobs its own looks at the phone`() {
        (context as App).graph = null                                            // no stand-in: the app's own, built at the first use
        val g = context.graph!!
        val phone = shadowOf(context.getSystemService(android.app.ActivityManager::class.java))
        fun app(importance: Int) = phone.setProcesses(listOf(android.app.ActivityManager.RunningAppProcessInfo().also {
            it.pid = android.os.Process.myPid()
            it.importance = importance
        }))
        val jobs = android.app.ActivityManager.RunningServiceInfo().also {
            it.service = android.content.ComponentName(context.packageName, "androidx.work.impl.foreground.SystemForegroundService")
            it.foreground = true
        }
        app(android.app.ActivityManager.RunningAppProcessInfo.IMPORTANCE_CACHED)
        phone.setServices(listOf(jobs))
        assertFalse(g.held())                                                    // each look is its own: kept for later,
        assertTrue(g.foreground())                                               // whatever is said of the jobs' service
        app(android.app.ActivityManager.RunningAppProcessInfo.IMPORTANCE_PERCEPTIBLE)
        phone.setServices(emptyList())
        assertTrue(g.held())
        assertFalse(g.foreground())
        assertFalse(g.background())
        shadowOf(context.getSystemService(android.os.PowerManager::class.java)).setIgnoringBatteryOptimizations(context.packageName, true)
        assertTrue(g.background())                                               // asked each time: the pilot changes it in the phone's settings
        assertTrue(g.runner is WorkRunner)
    }

    @Test
    fun `refused with the screen there, a run still goes up, also where the phone lets the app run in the background`() {
        val id = pending()
        w.background = true
        w.session.watched.value = true
        assertEquals(Result.success(), auto(Phone(refuses = true)))              // the screen left that instant: a pilot is at it
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        w.session.watched.value = false
        val phone = Phone()
        pending2()
        assertEquals(Result.success(), auto(phone))
        assertEquals(1, phone.asked.size)                                        // and the next run in a pocket asks as it would have
    }

    @Test
    fun `the button's upload, refused the foreground in the background, still goes up`() {
        val id = pending()
        w.background = true
        val phone = Phone(refuses = true)
        assertEquals(Result.success(), ended { TestListenableWorkerBuilder<UploadWorker>(context).setForegroundUpdater(phone).build().doWork() })
        assertEquals(1, phone.asked.size)
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)             // the pilot pressed it: it is not put off
        pending2()
        val next = Phone()                                                       // would let it in: the refusal is kept for the upload by itself too
        assertEquals(Result.success(), auto(next))
        assertEquals(emptyList<ForegroundInfo>(), next.asked.toList())
    }

    @Test
    fun `a run that began with the screen away goes to the foreground when the screen comes`() {
        val id = pending()
        val go = CountDownLatch(1)
        w.drop.hold = go
        val phone = Phone()
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(phone).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { notes().any { "VID00001.mov" in it } }                       // under way, its progress posted by hand
            assertEquals(emptyList<ForegroundInfo>(), phone.asked.toList())
            w.session.watch(true)                                                // the pilot opens the app
            until { phone.asked.size == 1 }
            ended { w.session.watch(false).join() }                              // leaves it,
            Thread.sleep(100)
            w.session.watch(true)                                                // and comes back: it is in the foreground already
            Thread.sleep(300)
        } finally {
            go.countDown()
            ended { w.session.watch(false).join() }
        }
        assertEquals(Result.success(), ended { run.await() })
        val asked = phone.asked.single()                                         // once, not at every look
        assertEquals(ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC, asked.foregroundServiceType)
        assertEquals(2, asked.notificationId)                                    // the one its progress is already under
        assertTrue("VID00001.mov" in shadowOf(asked.notification).contentText.toString())   // where it is, not "connecting" again
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        assertEquals(emptyList(), notes())
    }

    @Test
    fun `with the screen there from its start, a run asks once`() {
        val id = pending()
        w.session.watched.value = true
        val go = CountDownLatch(1)
        w.drop.hold = go
        val phone = Phone()
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(phone).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { w.drop.calls.any { it.startsWith("upload") } }               // under way
            Thread.sleep(300)                                                    // time for a second ask from beside the run
            assertEquals(1, phone.asked.size)
        } finally {
            go.countDown()
        }
        assertEquals(Result.success(), ended { run.await() })
        assertEquals(1, phone.asked.size)
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
    }

    @Test
    fun `refused the foreground all the same, the upload by itself still goes up`() {
        val id = pending()
        w.session.watched.value = true
        val phone = Phone(refuses = true)                                        // the screen left that instant, or the phone's settings forbid it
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
        val phone = Phone()
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(phone).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { notes().any { "VID00001.mov" in it } }                       // the screen is away: an ordinary job, its progress posted by hand
            worker.stop(WorkInfo.STOP_REASON_DEVICE_STATE)                       // the phone dozes: the job is stopped, its coroutine cancelled
            run.cancel()
        } finally {
            go.countDown()
        }
        ended { run.join() }
        assertEquals(emptyList<ForegroundInfo>(), phone.asked.toList())
        assertEquals(emptyList(), notes())                                       // not left saying it uploads
        assertTrue("paused by the phone" in (w.session.upload.value as Work.Finished).message, w.session.upload.value.toString())
    }

    /** The activity log's lines, without their times. */
    private fun logged() = w.graph.log.lines.value.map { it.substring(20) }

    private companion object {
        /** A job's line when the phone has it in no foreground though WorkManager took the ask. */
        const val MISSING = "the phone did not give it the foreground (not in it 2 s after it was asked for)"
        /** A job's line when the phone holds the app for nothing while the job runs in it. */
        const val NOT_HELD = "the phone does not hold the app for this job, and stops such an app within seconds"
        /** What a job's first line ends with when it asks for no foreground because the phone gave none. */
        const val UNASKED = "the foreground not asked for: the phone did not give it since the screen was last there"
    }

    @Test
    fun `the upload by itself says to the log that it started, on which try and with the screen where, that it is in the foreground, and how it ended`() {
        val id = pending()
        w.session.watched.value = true
        val before = logged().size
        assertEquals(Result.success(), auto(attempt = 2))
        val lines = logged().drop(before)
        assertEquals(listOf("upload by itself: started, try 3, the screen there", "upload by itself: in the foreground", "upload run: 1 batch waits, 176 B"), lines.take(3))
        assertEquals(listOf("batch $id handed in: the server has it as pending", "upload run ended: everything is up, 1 batch handed in", "upload by itself: done"), lines.takeLast(3))
    }

    @Test
    fun `a run in a pocket says so, and that it is to be tried again when the server is away`() {
        pending()
        w.drop.fail = IOException("Unable to resolve host \"drop.example.org\": No address associated with hostname")
        val before = logged().size
        assertEquals(Result.retry(), auto())
        val lines = logged().drop(before)
        assertEquals("upload by itself: started, try 1, the screen away", lines.first())
        assertTrue(lines.none { "foreground" in it }, lines.toString())
        assertEquals(listOf("upload run ended: the server could not be reached: Unable to resolve host \"drop.example.org\": No address associated with hostname", "upload by itself: to be tried again later"), lines.takeLast(2))
    }

    @Test
    fun `refused the foreground, the job says so to the log, with the phone's words`() {
        pending()
        w.session.watched.value = true
        assertEquals(Result.success(), auto(Phone(refuses = true)))
        assertTrue("upload by itself: the phone refused it the foreground (the app is not in front)" in logged(), logged().toString())
        assertTrue(logged().none { it.endsWith("in the foreground") }, logged().toString())
    }

    @Test
    fun `what only the pilot can put right is said to the log as left for the pilot`() {
        pending()
        w.refused(401, "this door takes a paired device's token")
        assertEquals(Result.success(), auto())
        assertEquals(listOf("upload run ended: the server refused (401): this door takes a paired device's token", "upload by itself: left for the pilot to put right"), logged().takeLast(2))
    }

    @Test
    fun `a job the phone stops says to the log why`() {
        pending()
        val go = CountDownLatch(1)
        w.drop.hold = go
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(Phone()).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { notes().any { "VID00001.mov" in it } }
            worker.stop(WorkInfo.STOP_REASON_DEVICE_STATE)
            run.cancel()
        } finally {
            go.countDown()
        }
        ended { run.join() }
        assertEquals(listOf("upload run ended: stopped, what went up stays", "upload by itself: stopped by the phone: the phone's state: Doze, battery saver or memory (4)"), logged().takeLast(2))
    }

    @Test
    fun `the collect and the upload of a press say their start to the log too`() {
        pending()
        WorkRunner(context).collect(null)
        until { collectEnded() }
        assertTrue("collect job: started, try 1, the screen away" in logged(), logged().toString())
        ended { TestListenableWorkerBuilder<UploadWorker>(context).setForegroundUpdater(Phone()).setRunAttemptCount(0).build().doWork() }
        assertTrue("upload job: started, try 1, the screen away" in logged(), logged().toString())
    }

    @Test
    fun `a look at the server that finds none says which try it was`() {
        val id = pending()
        auto()
        w.drop.fail = IOException("timeout")
        assertEquals(Result.retry(), follow(attempt = 3))
        assertEquals("look at the server, try 4 of 25: it could not be asked: timeout", logged().last())
        w.drop.fail = null
        w.drop.statuses[id] = ServerStatus("done", clips = listOf("2026-12-12_001"))
        follow()
        assertEquals("the server says of batch $id: done (1 clip); the phone's copy of it is deleted", logged().last())
    }

    @Test
    fun `while a run has nothing to show yet, the last run's line is not put up as its progress`() {
        pending()
        w.session.upload.value = Work.Finished("paused by the phone; it goes on by itself", true)   // how the last run ended
        val go = CountDownLatch(1)
        w.drop.slow = go                                                         // the server takes its time over the first word
        val phone = Phone()
        val worker = TestListenableWorkerBuilder<AutoUploadWorker>(context).setForegroundUpdater(phone).build()
        val run = CoroutineScope(Dispatchers.Default).async { worker.doWork() }
        try {
            until { w.drop.calls.isNotEmpty() }
            Thread.sleep(3300)                                                   // past the three seconds its notification is brought up to date in
            assertEquals(emptyList(), notes())
            w.session.watched.value = true                                       // the screen comes before the run has a line of its own
            until { phone.asked.size == 1 }
            val asked = phone.asked.single().notification
            assertEquals("connecting", shadowOf(asked).contentText.toString())   // not the last run's line here either
            assertTrue(asked.flags and Notification.FLAG_ONGOING_EVENT != 0)
        } finally {
            go.countDown()
        }
        assertEquals(Result.success(), ended { run.await() })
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
        assertNotNull(note(102))                                                 // beside the progress's number: the next run's progress does not take it away
    }

    @Test
    fun `switched off, or with nothing waiting, a run does nothing`() {
        val id = pending()
        w.session.watched.value = true                                           // where a run with something to send asks for the foreground
        w.store.update { it.copy(settings = it.settings.copy(autoUpload = false)) }
        val phone = Phone()
        assertEquals(Result.success(), auto(phone))
        assertEquals(Stage.PENDING, w.store.now.batch(id)!!.stage)
        assertEquals(emptyList(), w.drop.calls)
        assertEquals(emptyList<ForegroundInfo>(), phone.asked.toList())          // nothing to send: no notification comes and goes
        w.store.update { it.copy(settings = it.settings.copy(autoUpload = true)) }
        assertEquals(Result.success(), auto())                                   // switched on: it goes up
        assertEquals(Stage.COMMITTED, w.store.now.batch(id)!!.stage)
        val calls = w.drop.calls.toList()
        assertEquals(Result.success(), auto(phone))                              // and with nothing waiting, the same nothing
        assertEquals(calls, w.drop.calls)
        assertEquals(emptyList<ForegroundInfo>(), phone.asked.toList())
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
