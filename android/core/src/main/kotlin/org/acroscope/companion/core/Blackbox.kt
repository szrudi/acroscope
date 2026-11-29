package org.acroscope.companion.core

import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.security.MessageDigest
import java.time.ZonedDateTime

/** The quad's flash: whether it has one, whether it answers, how much of it is written. */
data class Flash(val present: Boolean, val ready: Boolean, val used: Long)

/** A log saved off a quad: the file (named as the aligner reads it), how warm the MCU got on the way, and what the
 *  log looked like on the flash ([Blackbox.holds]). */
data class SavedLog(val file: File, val peakTemp: Int?, val mark: LogMark)

/** A log as the flash held it: its size, and a SHA-256 over its first and last [Blackbox.PIECE] bytes. */
data class LogMark(val size: Long, val ends: String) {
    companion object {
        fun of(size: Long, head: ByteArray, tail: ByteArray): LogMark {
            val sha = MessageDigest.getInstance("SHA-256")
            sha.update(head)
            sha.update(tail)
            return LogMark(size, sha.digest().joinToString("") { "%02x".format(it) })
        }
    }
}

/** Where a download is: bytes saved of the bytes used, and the MCU's core temperature when the firmware tells. */
data class FlashProgress(val done: Long, val total: Long, val temp: Int?)

/**
 * The blackbox log read off a quad over USB, as the Configurator's "save flash to file" does it: only the used
 * part of the flash, into a file named `BTFL_BLACKBOX_LOG_<CRAFT>_<date>_<time>_<board>.bbl` (the aligner orders
 * logs by that time, the phone's at the download). The flash is erased only on request, and only after a download
 * that was verified: the file as long as the flash said, and starting like a log.
 */
class Blackbox(port: SerialPort, private val clock: () -> ZonedDateTime, private val pause: (Long) -> Unit = Thread::sleep, private val now: () -> Long = System::currentTimeMillis) {
    private val link = MspLink(port)
    private var verified = false

    companion object {
        const val PIECE = 4096
        private val MAGIC = "H Product:Blackbox".toByteArray()
    }

    /** The MCU's core temperature now, in °C; null when the firmware does not say. */
    fun temp(): Int? = Msp.coreTemp(link.request(Msp.STATUS))

    fun flash(): Flash {
        val s = link.request(Msp.DATAFLASH_SUMMARY)
        if (s.size < 13) throw IOException("a flash summary of ${s.size} bytes")
        val flags = s[0].toInt()
        return Flash(present = flags and 2 != 0, ready = flags and 1 != 0, used = Msp.u32(s, 9))
    }

    /**
     * Save the used part of the flash into `dir`. Null when there is nothing on it. The file is written under a
     * `.part` name and renamed once it is as long as the flash said and starts like a log; anything else leaves no
     * file and the flash as it was. `progress` hears the bytes saved and the core temperature, read once a second:
     * the board sits on USB power with no air moving over it.
     */
    fun download(dir: File, progress: (FlashProgress) -> Unit = {}, stop: () -> Boolean = { false }): SavedLog? {
        verified = false
        val flash = flash()
        if (!flash.present) throw IOException("this flight controller has no flash for logs")
        if (flash.used == 0L) return null
        val craft = String(link.request(Msp.NAME), Charsets.UTF_8)
        val board = Msp.boardName(link.request(Msp.BOARD_INFO))
        val file = File(dir, Names.log(craft, board, clock().toLocalDateTime()))
        val part = File(dir, file.name + ".part")
        dir.mkdirs()
        var temp: Int? = null
        var peak: Int? = null
        var polled = 0L
        try {
            part.outputStream().use { out ->
                var at = 0L
                while (at < flash.used) {
                    if (stop()) throw IOException("stopped")
                    if (now() - polled >= 1000) {
                        polled = now()
                        temp = this.temp()
                        temp?.let { t -> peak = maxOf(peak ?: t, t) }
                    }
                    val want = minOf(PIECE.toLong(), flash.used - at).toInt()
                    val r = link.request(Msp.DATAFLASH_READ, Msp.le32(at) + byteArrayOf(want.toByte(), (want shr 8).toByte(), 0))   // 0: not compressed
                    val n = if (r.size >= 7) Msp.u16(r, 4) else 0
                    if (r.size < 7 || Msp.u32(r, 0) != at || r[6].toInt() != 0 || n == 0 || r.size < 7 + n) throw IOException("a bad flash read at $at")
                    out.write(r, 7, n)
                    at += n
                    progress(FlashProgress(at, flash.used, temp))
                }
                out.fd.sync()
            }
            val head = part.inputStream().use { it.readNBytes(MAGIC.size) }
            if (part.length() != flash.used || !head.contentEquals(MAGIC)) throw IOException("what came off the flash is not a whole log; the flash was not erased")
            val ends = minOf(PIECE.toLong(), flash.used).toInt()
            val mark = RandomAccessFile(part, "r").use { f ->
                val first = ByteArray(ends).also(f::readFully)
                f.seek(flash.used - ends)
                LogMark.of(flash.used, first, ByteArray(ends).also(f::readFully))
            }
            if (!part.renameTo(file)) throw IOException("${file.name}: could not be put in place")
            verified = true
            return SavedLog(file, peak, mark)
        } finally {
            part.delete()
        }
    }

    /**
     * On a line opened after the one that saved a log was let go (the screen was left, and another app may have had the
     * quad): whether the flash still holds that very log, the same size and the same first and last piece. Yes allows
     * the erase on this line, as the save allowed it on its own; a flash written or erased since, or another quad's,
     * does not.
     */
    fun holds(mark: LogMark): Boolean {
        verified = false
        val flash = flash()
        if (!flash.present || !flash.ready || flash.used != mark.size) return false
        val ends = minOf(PIECE.toLong(), mark.size).toInt()
        verified = mark == LogMark.of(mark.size, range(0, ends), range(mark.size - ends, ends))
        return verified
    }

    /** `len` bytes of the flash from `from`, in as many reads as the controller needs. */
    private fun range(from: Long, len: Int): ByteArray {
        val out = java.io.ByteArrayOutputStream(len)
        var at = from
        while (at < from + len) {
            val got = piece(at, minOf(PIECE.toLong(), from + len - at).toInt()) ?: throw IOException("a bad flash read at $at")
            out.write(got)
            at += got.size
        }
        return out.toByteArray()
    }

    /** Up to `want` bytes of the flash from `at`, as the controller answers them; null for a reply that is not that. */
    private fun piece(at: Long, want: Int): ByteArray? {
        val r = link.request(Msp.DATAFLASH_READ, Msp.le32(at) + byteArrayOf(want.toByte(), (want shr 8).toByte(), 0))
        val n = if (r.size >= 7) minOf(Msp.u16(r, 4), want) else 0
        if (r.size < 7 || Msp.u32(r, 0) != at || r[6].toInt() != 0 || n == 0 || r.size < 7 + n) return null
        return r.copyOfRange(7, 7 + n)
    }

    /**
     * Erase the flash: only after a download on this connection was verified, or [holds] found the flash still holding
     * the log a verified download saved. The flight controller blocks while
     * the chip erases and answers afterwards, or not at all, or takes nothing over USB meanwhile; either way the
     * summary is asked until it says ready and empty, for up to five minutes.
     */
    fun erase() {
        check(verified) { "the flash is erased only after its log was saved and verified" }
        for (tries in 1..3) {
            try {
                link.request(Msp.DATAFLASH_ERASE, timeoutMs = 120_000)
                break
            } catch (e: MspTimeout) {
                break                                   // some chips keep the controller busy: the summary below decides
            } catch (e: SerialBusy) {
                if (tries == 3) throw e                 // never taken: nothing was erased
                pause(1000)                             // the question did not go out: asked again
            }
        }
        val deadline = now() + 300_000
        while (now() < deadline) {
            pause(1000)
            val flash = try { flash() } catch (e: MspTimeout) { continue } catch (e: SerialBusy) { continue }
            if (flash.ready && flash.used == 0L) {
                verified = false
                return
            }
        }
        throw IOException("the erase did not finish within five minutes")
    }

    /**
     * On a line opened after the erase's own was lost (the quad restarted under it, or lost power), with the summary
     * saying the flash is empty: whether all of where a log of `was` bytes lay reads as erased (0xFF), read back as
     * the download read it. An erase cut off can leave written parts anywhere, and the summary after a restart
     * comes from a search that assumes a log written from the start. Null when the flash will not be read back.
     */
    fun blank(was: Long, progress: (Long) -> Unit = {}): Boolean? {
        var at = 0L
        while (at < was) {
            val got = piece(at, minOf(PIECE.toLong(), was - at).toInt()) ?: return null
            if (got.any { it != 0xFF.toByte() }) return false
            at += got.size
            progress(at)
        }
        return true
    }
}
