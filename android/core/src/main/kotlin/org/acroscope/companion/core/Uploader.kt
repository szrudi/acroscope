package org.acroscope.companion.core

import java.io.File
import java.io.IOException
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

/** Where an upload run is: the file in hand, and the bytes that are up of everything pending. */
data class UploadProgress(val batch: String, val name: String, val done: Long, val total: Long)

sealed interface UploadResult {
    /** Everything pending went up; `batches` were committed in this run. */
    data class Done(val batches: Int) : UploadResult
    data object NotPaired : UploadResult
    data object Stopped : UploadResult
    /** The server could not be reached, or the connection broke: try again later, what went up stays. */
    data class Unreachable(val message: String) : UploadResult
    /** The server said no: 401 not paired any more, 507 no room, 409 the batch id is taken. */
    data class Refused(val status: Int, val message: String) : UploadResult
    /** A batch on the phone is not what was collected (a file gone or changed): it is not handed in. Seen as the
     *  batch's turn begins, this run told the server nothing of it; seen later, what went up before stays staged. */
    data class Broken(val message: String) : UploadResult
}

/**
 * Handing the pending batches to the server and following them there. Batches go up oldest first and a failure
 * stops the run, so they arrive in the order they were made (ingest numbers a day's clips in that order). Nothing
 * about an upload is remembered here: a run sends everything pending again, and the client asks the server where
 * each file ends before it sends a byte. Before a batch's first byte the server hears what the batch is called (its
 * sidecar) and what it holds (every file declared with its length): a server that lists what is arriving shows the
 * batch with its whole size, and a drop with no room for it says so then, not an hour into the upload. The sidecar goes again last and
 * whole, so a place, a date, a tag or the note changed meanwhile is what the server gets. The phone's copy of a batch is deleted
 * when the server reports the batch done, not when the upload ends.
 *
 * Collecting goes on while a run sends: a file that joins a batch before it is closed goes up with it, one that
 * comes later starts another batch, which the same run sends after it. A batch is closed only once every file it
 * holds is up, and its manifest is what it holds then.
 *
 * What a run does goes to `log` (the app's [ActivityLog]): what waits, each file by name and size, what the server
 * made of a batch, how the run ended. A batch is said by its id, never by where it was flown.
 */
class Uploader(private val store: Store, private val log: (String) -> Unit = {}, private val drop: (Pairing) -> Drop) {
    /** One run at a time: the button, the job by itself and a run asked for twice would send the same files. */
    private val running = ReentrantLock()

    private class Broken(message: String) : Exception(message)

    fun run(progress: (UploadProgress) -> Unit = {}, stop: () -> Boolean = { false }): UploadResult = running.withLock {
        send(progress, stop).also { result ->
            log("upload run ended: " + when (result) {
                is UploadResult.Done -> if (result.batches == 0) "nothing to send" else "everything is up, ${count(result.batches, "batch", "es")} handed in"
                UploadResult.NotPaired -> "not paired with a server"
                UploadResult.Stopped -> "stopped, what went up stays"
                is UploadResult.Unreachable -> "the server could not be reached: ${result.message}"
                is UploadResult.Refused -> "the server refused (${result.status}): ${result.message}"
                is UploadResult.Broken -> "a batch is not what was collected, nothing of it was handed in"
            })
        }
    }

    private fun count(n: Int, one: String, more: String = "s") = "$n $one${if (n == 1) "" else more}"

    private fun send(progress: (UploadProgress) -> Unit, stop: () -> Boolean): UploadResult {
        val pairing = store.now.settings.pairing ?: return UploadResult.NotPaired
        store.update { s -> s.copy(batches = s.batches.filterNot { it.stage == Stage.PENDING && it.items.isEmpty() }) }
        store.now.pending.let { p -> log(if (p.isEmpty()) "upload run: nothing waits" else "upload run: ${p.size} batch${if (p.size == 1) " waits" else "es wait"}, ${Format.bytes(p.sumOf { it.bytes })}") }
        for (b in store.now.pending) for (i in b.items) broken(b, i)?.let { return UploadResult.Broken(it) }
        val sent = mutableMapOf<String, MutableSet<Item>>()
        var before = 0L
        // the bytes sent so far and the bytes still to send: a file collected meanwhile makes the total grow
        fun total() = before + store.now.pending.sumOf { b -> b.items.filterNot { it in sent[b.id].orEmpty() }.sumOf { it.size } }

        /** One batch handed in: what it is called and what it holds, its files until none is left unsent, then
         *  closed, its sidecar as it is then, the commit. False when it is gone meanwhile (discarded on the phone). */
        fun handIn(server: Drop, id: String): Boolean {
            val mine = sent.getOrPut(id) { mutableSetOf() }
            var named = false
            var rounds = 0
            while (true) {
                // what is left to send, and the close when nothing is, decided in one change of the state: a file
                // placed by a collect comes before it (and is sent) or after it (and starts another batch)
                var b: Batch? = null
                var left: List<Item> = emptyList()
                store.update { s ->
                    b = s.batch(id)?.takeIf { it.stage == Stage.PENDING }
                    left = b?.items.orEmpty().filterNot { it in mine }
                    if (b == null || left.isNotEmpty()) s else s.copy(batches = s.batches.map { if (it.id == id) it.copy(closed = true) else it })
                }
                val batch = b ?: return false
                if (left.isEmpty()) break
                val inOrder = left.sortedWith(compareBy({ it.kind != Kind.LOG }, { it.name }))      // the logs first: small, and ingest wants them first
                fun held(i: Item) = store.now.batch(id)?.items?.contains(i) == true                  // not taken out meanwhile
                if (stop()) throw DropStopped()                                                      // told before a batch begins: the server hears nothing of it
                for (i in inOrder) if (held(i)) broken(batch, i)?.let { throw Broken(it) }            // nor of one that is not what was collected
                inOrder.filter { held(it) }.takeIf { it.isNotEmpty() }?.let { going ->
                    log("batch $id: ${count(going.size, if (rounds++ == 0) "file" else "more file")} to send, ${Format.bytes(going.sumOf { it.size })}")
                }
                if (!named && inOrder.any { held(it) }) {                                             // once a run, and for a batch that still holds something; the one that counts goes last
                    server.put(id, Names.SIDECAR, batch.sidecar(store.now.settings.device).toByteArray())
                    named = true
                }
                // every file not yet sent, with its length, before the first of them goes: one that joined the batch
                // later is declared in the round that sends it. A request or three each, so a run told to stop stops
                // between two files; asked first, so nothing comes between the look at the batch and the declare
                for (i in inOrder) {
                    if (stop()) throw DropStopped()
                    if (held(i)) server.declare(id, i.name, i.size)
                }
                for (i in inOrder) {
                    if (!held(i)) continue
                    broken(batch, i)?.let { throw Broken(it) }
                    val base = before
                    val all = total()
                    log("sending ${i.name} (${Format.bytes(i.size)})")
                    var asked = false                                                                // the first word is where the server has the file
                    server.upload(id, i.name, File(store.dir(id), i.name), {
                        if (!asked && it > 0 && it < i.size) log("${i.name} goes on from ${Format.bytes(it)}")
                        asked = true
                        progress(UploadProgress(id, i.name, base + it, all))
                    }, stop)
                    before += i.size
                    mine += i
                }
            }
            val now = store.now.batch(id) ?: return false
            val sidecar = now.sidecar(store.now.settings.device).toByteArray()
            server.put(id, Names.SIDECAR, sidecar)
            val status = server.commit(id, now.items.associate { it.name to it.size } + (Names.SIDECAR to sidecar.size.toLong()))
            store.updateBatch(id) { it.copy(stage = Stage.COMMITTED, server = status) }
            log("batch $id handed in: the server has it as ${status.status}")
            return true
        }

        var committed = 0
        try {
            val server = drop(pairing)
            val tried = mutableSetOf<String>()
            while (true) {
                val b = store.now.pending.firstOrNull { it.id !in tried } ?: break                  // live: a batch started during the run goes up in it
                tried += b.id
                try {
                    if (handIn(server, b.id)) committed++
                } catch (e: DropException) {
                    // a batch id the server has as handed in: when it is this phone's (a commit whose answer was
                    // lost), the batch is with the server and what is behind it goes on
                    if (e.status != 409) throw e
                    val status = server.batches()[b.id] ?: throw e
                    store.updateBatch(b.id) { it.copy(stage = Stage.COMMITTED, server = status) }
                    log("batch ${b.id} was handed in before, its answer lost: the server has it as ${status.status}")
                    committed++
                }
            }
            follow(server)
        } catch (e: Broken) {
            return UploadResult.Broken(e.message!!)
        } catch (e: DropStopped) {
            return UploadResult.Stopped
        } catch (e: DropException) {
            return UploadResult.Refused(e.status, e.message ?: "refused")
        } catch (e: IOException) {
            return UploadResult.Unreachable(e.message ?: e.javaClass.simpleName)
        }
        return UploadResult.Done(committed)
    }

    /** Why a file of a batch cannot go up as it is: gone from the phone, or not the size it was collected with. */
    private fun broken(b: Batch, i: Item): String? {
        val now = File(store.dir(b.id), i.name).length()
        if (now == i.size) return null
        log("batch ${b.id}: ${i.name} is not on the phone as it was collected (${Format.bytes(i.size)} then, ${Format.bytes(now)} now)")
        return "${i.name} of ${b.session} is not on the phone as it was collected"
    }

    /** Ask the server how the committed batches are doing; a batch it reports done loses its copy on the phone. A
     *  batch done before hears what became of it since (moved, merged, a clip deleted): the same one request. False
     *  when there was nothing to ask about, and the server was not asked. */
    fun refresh(): Boolean {
        val pairing = store.now.settings.pairing ?: return false
        return follow(drop(pairing))
    }

    private fun follow(server: Drop): Boolean {
        val asked = store.now.batches.filter { it.stage == Stage.COMMITTED || it.stage == Stage.DONE }
        if (asked.isEmpty()) return false
        val said = server.batches()
        for (b in asked) {
            val status = said[b.id] ?: continue                                  // not this server's: leave it, files and all
            val done = status.status == "done"
            if (b.stage == Stage.DONE) {                                         // done stays done; what it says of it now
                if (done && status != b.server) {
                    store.updateBatch(b.id) { it.copy(server = status) }
                    log("the server says of batch ${b.id}: ${word(status)}")
                }
                continue
            }
            if (done) store.dir(b.id).deleteRecursively()
            store.updateBatch(b.id) { it.copy(stage = if (done) Stage.DONE else Stage.COMMITTED, server = status) }
            if (done || status != b.server) log("the server says of batch ${b.id}: ${word(status)}" + if (done) "; the phone's copy of it is deleted" else "")
        }
        return true
    }

    /** The server's word on a batch, for the log: how many it made of it, not where it filed them. */
    private fun word(s: ServerStatus): String = when (s.status) {
        "failed" -> "failed: ${s.error ?: "no reason given"}"
        "done" -> listOfNotNull(
            listOfNotNull(count(s.clips.size, "clip").takeIf { s.clips.isNotEmpty() }, count(s.logs.size, "log").takeIf { s.logs.isNotEmpty() }).joinToString(", ").ifEmpty { null },
            "${s.gone.size} deleted since".takeIf { s.gone.isNotEmpty() }, "${s.short.size} too short to keep".takeIf { s.short.isNotEmpty() },
        ).joinToString("; ").let { if (it.isEmpty()) "done" else "done ($it)" }
        else -> s.status
    }

    fun retry(batch: String) {
        val pairing = store.now.settings.pairing ?: return
        val status = drop(pairing).retry(batch)
        store.updateBatch(batch) { it.copy(server = status) }
        log("asked the server to try batch $batch again: it has it as ${status.status}")
    }

    /** What the next batch's place and tags may be called: the names used on this phone first, then the server's,
     *  each once. When the server cannot be asked (out in the field), the remembered ones. */
    fun labels(): Labels {
        val mine = Labels(store.now.settings.recentEvents, store.now.settings.recentTags)
        val pairing = store.now.settings.pairing ?: return mine
        return try {
            drop(pairing).labels().let { Labels((mine.places + it.places).distinct(), (mine.tags + it.tags).distinctBy(Names::labelKey)) }
        } catch (e: IOException) { mine }
    }

    /** Take a pairing if the server accepts it: returns the name the device is known by there. */
    fun pair(pairing: Pairing): String {
        val device = drop(pairing).device()
        store.update { it.copy(settings = it.settings.copy(url = pairing.url, token = pairing.token, device = device.name)) }
        log("paired with ${runCatching { java.net.URI(pairing.url).host }.getOrNull() ?: "a server"}")
        return device.name
    }
}
