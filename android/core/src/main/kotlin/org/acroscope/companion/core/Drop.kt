package org.acroscope.companion.core

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.net.URLEncoder
import java.util.Base64
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/** The server refused: its HTTP status and what it said. 401: this device is not paired (any more). 507: no room
 *  there right now. 409: it does not fit what the server has (a batch id already handed in, another file under
 *  the name). */
class DropException(val status: Int, message: String) : IOException(message)

/** The upload was told to stop, between two pieces or with one on its way; what went up stays up. */
class DropStopped : IOException("stopped")

/** Who the server takes this device for, and the room at the drop. */
data class Device(val id: String, val name: String, val quota: Long, val staged: Long, val maxFile: Long)

/** What the server offers for the next batch, the latest first: the names for where it was flown (the pilot's places,
 *  then what the sessions without one are called) and the sessions' tags. */
data class Labels(val places: List<String> = emptyList(), val tags: List<String> = emptyList())

/** What the server says of the clips it was asked about by their [Fingerprint]. `have`: ingest is done with the
 *  batch that brought the clip, whatever became of the clip since. `arriving`: on its way there, staged whole by any
 *  device or in a batch ingest is not done with. A clip in neither is not on the server. */
data class Known(val have: Set<String>, val arriving: Set<String>)

/** The server's upload door as the app uses it (the server's `docs/drop.md`). */
interface Drop {
    fun device(): Device
    fun labels(): Labels
    /** This device's batches as the server has them, by id. */
    fun batches(): Map<String, ServerStatus>
    /** A file of a batch, from wherever the server has it to its end. `progress` hears the bytes that are up. `stop`
     *  is asked between two pieces and while one is on its way, then from another thread too: that piece is let go. */
    fun upload(batch: String, name: String, file: File, progress: (Long) -> Unit = {}, stop: () -> Boolean = { false })
    /** A small file sent whole, in place of whatever is staged under its name. */
    fun put(batch: String, name: String, bytes: ByteArray)
    /** A file of a batch said to be coming, with its length, and nothing of it sent: the server then has the batch's
     *  whole size before its first byte, and keeps the room for it. Said again with the same length, it changes
     *  nothing; with another, what is staged under the name is another file and is taken back first. */
    fun declare(batch: String, name: String, length: Long)
    fun commit(batch: String, files: Map<String, Long>): ServerStatus
    fun retry(batch: String): ServerStatus
    /** Which of these clips, each by its [Fingerprint], the server has or is getting, whichever device sent them. */
    fun known(fingerprints: Collection<String>): Known
}

/**
 * The drop over HTTP: tus 1.0.0 for the files (create, ask the offset, send the next piece), then a commit. An
 * upload cut off anywhere goes on from the last byte the server has: every call asks the server where the file
 * ends before it sends, so nothing about an upload needs remembering on the phone.
 */
class DropClient(
    private val pairing: Pairing,
    private val http: OkHttpClient = shared,
    /** Bytes in one request. What arrived of a piece cut off is kept by the server, so this only bounds a request. */
    private val piece: Long = 32L shl 20,
    private val pause: (Long) -> Unit = Thread::sleep,
) : Drop {
    companion object {
        private val OCTETS = "application/offset+octet-stream".toMediaType()
        private val JSON = "application/json".toMediaType()
        /** The server lets a silent sender go after 60 s: a file busy for longer than this is held by something else. */
        private const val BUSY_TRIES = 45
        /** How often a piece on its way asks whether to stop. */
        private const val STOP_EVERY_MS = 50L
        /** Who asks: the thread sending the piece cannot, while it sits in a write the network no longer takes or
         *  waits for an answer that does not come. */
        private val watcher by lazy { Executors.newSingleThreadScheduledExecutor { r -> Thread(r, "drop-stop").apply { isDaemon = true } } }

        /** One HTTP client for every `DropClient`: the app makes one per call, and a client each would open a
         *  connection each, leave it idle and drop it, where one client keeps a connection and uses it again.
         *  HTTP/1.1 only: a request given up closes its connection there, which frees a write the network no longer
         *  takes. Over HTTP/2 only the request's stream is reset, and that write stays where it is. */
        val shared: OkHttpClient by lazy {
            OkHttpClient.Builder().protocols(listOf(Protocol.HTTP_1_1))
                .connectTimeout(10, TimeUnit.SECONDS).writeTimeout(60, TimeUnit.SECONDS).readTimeout(90, TimeUnit.SECONDS)
                .retryOnConnectionFailure(false).build()
        }
    }

    private class Answer(val status: Int, val headers: Map<String, String>, val body: String)

    /** One request and its answer. With `stop`, the request is given up as soon as that says so, wherever it is:
     *  [DropStopped]. Without, it ends when the server answers or a timeout says it will not. */
    private fun call(method: String, path: String, body: RequestBody? = null, headers: Map<String, String> = emptyMap(), stop: (() -> Boolean)? = null): Answer {
        val request = Request.Builder().url(pairing.url + path).method(method, body)
            .header("Authorization", "Bearer ${pairing.token}").header("Tus-Resumable", "1.0.0")
        headers.forEach { (k, v) -> request.header(k, v) }
        val call = http.newCall(request.build())
        val asking = stop?.let { watcher.scheduleWithFixedDelay({ if (it()) call.cancel() }, STOP_EVERY_MS, STOP_EVERY_MS, TimeUnit.MILLISECONDS) }
        try {
            call.execute().use { r ->
                return Answer(r.code, r.headers.names().associate { it.lowercase() to r.header(it).orEmpty() }, r.body.string())
            }
        } catch (e: IOException) {
            throw if (call.isCanceled()) DropStopped() else e
        } finally {
            asking?.cancel(false)
        }
    }

    private fun refuse(what: String, a: Answer): Nothing {
        // a success that is not the one asked for is some other page (a login, a portal, after a redirect): no answer
        if (a.status < 400) throw IOException("$what: the server answered ${a.status}, which is not the drop's answer")
        val said = try { Json.parseToJsonElement(a.body).jsonObject["error"]?.jsonPrimitive?.contentOrNull } catch (e: Exception) { null }
        throw DropException(a.status, said ?: "$what: the server answered ${a.status}")
    }

    /**
     * What an answer says, read by `block`. An answer that does not say it (a portal's or a login page's 200, a
     * field or a header missing, a number that is none) is not the drop's: an IOException like no answer at all,
     * so it is tried again later, never a crash and never the server's refusal.
     */
    private inline fun <T> read(what: String, block: () -> T): T = try {
        block()
    } catch (e: IOException) {
        throw e
    } catch (e: RuntimeException) {
        throw IOException("$what: the answer is not the drop's (${e.message ?: e.javaClass.simpleName})")
    }

    private fun json(method: String, path: String, body: JsonObject? = null): JsonObject {
        val a = call(method, path, body?.toString()?.toRequestBody(JSON) ?: if (method == "POST") ByteArray(0).toRequestBody(null) else null)
        if (a.status != 200) refuse("$method $path", a)
        return read("$method $path") { Json.parseToJsonElement(a.body).let { if (it is JsonArray) buildJsonObject { put("list", it) } else it.jsonObject } }
    }

    private fun status(what: String, o: JsonObject): ServerStatus = read(what) {
        val result = o["result"] as? JsonObject
        fun names(key: String) = (result?.get(key) as? JsonArray)?.map { it.jsonPrimitive.content } ?: emptyList()
        ServerStatus(o["status"]!!.jsonPrimitive.content, o["session"]?.jsonPrimitive?.contentOrNull, o["error"]?.jsonPrimitive?.contentOrNull,
            names("clips"), names("logs"), names("gone"), names("short"), o["place"]?.jsonPrimitive?.contentOrNull)
    }

    private fun path(batch: String) = "/drop/batches/$batch"

    private fun enc(name: String) = URLEncoder.encode(name, "UTF-8").replace("+", "%20")

    override fun device(): Device = json("GET", "/drop/device").let { read("GET /drop/device") {
        Device(it["id"]!!.jsonPrimitive.content, it["name"]!!.jsonPrimitive.content, it["quota"]!!.jsonPrimitive.long, it["staged"]!!.jsonPrimitive.long, it["max_file"]!!.jsonPrimitive.long)
    } }

    /** A server from before places says no `tags`, and its `events` are what its sessions were called. */
    override fun labels(): Labels = json("GET", "/drop/events").let { o ->
        read("GET /drop/events") {
            fun names(key: String) = o[key]?.jsonArray?.map { e -> e.jsonPrimitive.content }
            Labels(names("events")!!, names("tags") ?: emptyList())
        }
    }

    override fun batches(): Map<String, ServerStatus> = json("GET", "/drop/batches").let { o ->
        read("GET /drop/batches") { o["list"]!!.jsonArray.associate { it.jsonObject["id"]!!.jsonPrimitive.content to status("GET /drop/batches", it.jsonObject) } }
    }

    private fun create(batch: String, name: String, length: Long): String {
        val meta = "filename " + Base64.getEncoder().encodeToString(name.toByteArray())
        val a = call("POST", "${path(batch)}/files", ByteArray(0).toRequestBody(null), mapOf("Upload-Length" to length.toString(), "Upload-Metadata" to meta))
        if (a.status != 201) refuse("declaring $name", a)
        return a.headers["location"] ?: throw IOException("declaring $name: the server named no upload")
    }

    private fun offset(upload: String): Long {
        val a = call("HEAD", upload)
        if (a.status != 200) refuse("asking where $upload ends", a)
        return read("asking where $upload ends") { a.headers["upload-offset"]!!.toLong() }
    }

    private fun slice(file: File, at: Long, count: Long, sent: (Long) -> Unit, stop: () -> Boolean) = object : RequestBody() {
        override fun contentType() = OCTETS
        override fun contentLength() = count
        override fun writeTo(sink: BufferedSink) {
            RandomAccessFile(file, "r").use { f ->
                f.seek(at)
                val buf = ByteArray(64 shl 10)
                var left = count
                while (left > 0) {
                    if (stop()) throw DropStopped()                           // the rest of the piece is not sent
                    val n = f.read(buf, 0, minOf(buf.size.toLong(), left).toInt())
                    if (n < 0) throw IOException("${file.name} ends before byte ${at + count}")
                    sink.write(buf, 0, n)
                    left -= n
                    sent(at + count - left)
                }
            }
        }
    }

    override fun upload(batch: String, name: String, file: File, progress: (Long) -> Unit, stop: () -> Boolean) {
        val length = file.length()
        val upload = declared(batch, name, length)
        var at = offset(upload)
        var busy = 0
        progress(at)
        while (at < length) {
            if (stop()) throw DropStopped()
            val a = call("PATCH", upload, slice(file, at, minOf(piece, length - at), progress, stop), mapOf("Upload-Offset" to at.toString()), stop)
            when (a.status) {
                204 -> {
                    val next = read("sending $name") { a.headers["upload-offset"]!!.toLong() }
                    // a piece taken must move the end on: one that does not would be sent again and again
                    if (next <= at || next > length) throw IOException("sending $name: the server says it ends at $next after a piece from $at")
                    at = next
                    busy = 0
                }
                409 -> at = offset(upload)                                    // the server has more or less than was thought: go on from where it is
                423 -> { if (++busy > BUSY_TRIES) refuse("sending $name", a); pause(2000) }   // an earlier piece of ours is still being let go
                else -> refuse("sending $name", a)
            }
            progress(at)
        }
    }

    /** The upload a file of `length` bytes is declared under. Another file staged under the name (it was collected
     *  again, or changed) is void: taken back, and this one declared. When the conflict is something else (the
     *  batch's id is spent), declaring again says so. */
    private fun declared(batch: String, name: String, length: Long): String = try {
        create(batch, name, length)
    } catch (e: DropException) {
        if (e.status != 409) throw e
        call("DELETE", "${path(batch)}/files/${enc(name)}")
        create(batch, name, length)
    }

    override fun declare(batch: String, name: String, length: Long) {
        declared(batch, name, length)
    }

    override fun put(batch: String, name: String, bytes: ByteArray) {
        val gone = call("DELETE", "${path(batch)}/files/${enc(name)}")
        if (gone.status != 204 && gone.status != 404) refuse("replacing $name", gone)
        val upload = create(batch, name, bytes.size.toLong())
        val a = call("PATCH", upload, bytes.toRequestBody(OCTETS), mapOf("Upload-Offset" to "0"))
        if (a.status != 204) refuse("sending $name", a)
    }

    override fun commit(batch: String, files: Map<String, Long>): ServerStatus =
        status("committing $batch", json("POST", "${path(batch)}/commit", buildJsonObject { putJsonObject("files") { files.forEach { (n, s) -> put(n, s) } } }))

    override fun retry(batch: String): ServerStatus = status("retrying $batch", json("POST", "${path(batch)}/retry"))

    override fun known(fingerprints: Collection<String>): Known =
        json("POST", "/drop/fingerprints", buildJsonObject { putJsonArray("fingerprints") { fingerprints.forEach { add(it) } } }).let { o ->
            read("POST /drop/fingerprints") {
                fun list(key: String) = o[key]!!.jsonArray.map { it.jsonPrimitive.content }.toSet()
                Known(list("have"), list("arriving"))
            }
        }
}
