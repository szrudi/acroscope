"""An unfinished DVR recording rebuilt (#76): the goggles lost power while recording, so the file has its frames but
never got its index.

What such a file holds (the Cobra's DVR): `ftyp`, `free` (the DVR's settings as 32-bit big-endian numbers: width,
height, frame rate, two unknown, the audio's sample rate, bits, channels and samples per chunk, more unknown),
`wide`, then an `mdat` whose size is 0 ("runs to the end of the file") and no `moov`. The `mdat` is a JPEG per frame
with chunks of audio between them; the last frame may be cut off mid-write.

The rebuild copies the complete frames, in order and unchanged, into a new MOV at the settings' frame rate (ffmpeg,
no re-encoding) and leaves the audio out: the DVR's audio has been silence so far, and how real sound sits between
the frames is not known yet. The frame rate is taken from the settings only when the picture size they give is the
frames' own, and only when the audio's clock agrees with it (the gaps between the frames are whole chunks, as
many as the frames' time takes); otherwise nothing is guessed and the file is not rebuilt.

The frames are found with mmap and bytes.find (C, seconds for 400 MB) in the process that runs the batch, never in
a request thread. The file is the push user's: the scan's work and memory are bounded (HEAD markers a frame, a
frame at least MIN_FRAME bytes, false starts in proportion to the file, only the settings' first numbers read), so
no file holds the batches up for long.

A failure to write the rebuilt file that is the server's (a full disk, an ffmpeg killed or never started:
video.no_word_on_the_file) is video.Failed, so the batch fails and its retry rebuilds it; any other is the clip's.
"""
import mmap
import struct
import subprocess
import tempfile
from pathlib import Path

from ..sources import video


SOI, EOI = b"\xff\xd8\xff", b"\xff\xd9"
LEAD = 64 * 1024           # the first frame must start this close to the start of the mdat
HEAD = 64                  # a frame's markers before its scan, at most (the Cobra writes six)
MIN_FRAME = 512            # bytes a frame has at least (the Cobra's markers and tables alone are 664)
FALSE_STEPS = 64_000       # markers walked for starts of a frame that are none (sound between the frames has them:
FALSE_PER = 16             # 80 a second of a quiet room, thousands with a mic's small offset, a step or three each), at
                           # most, and one more for every FALSE_PER bytes of the file, before it is refused
SLIP = 0.01                # the share of its time the video may fall behind the audio's clock (frames the DVR dropped),
                           # never ahead: no more than the aligner allows a clock (pairing.MAX_CLOCK)
SOF = {0xC0, 0xC1, 0xC2, 0xC3}


class NotRepairable(Exception):
    """Not an unfinished recording this knows how to rebuild, or one whose frame rate cannot be told."""


def rebuild(src: Path, dst: Path) -> dict:
    """src's complete frames into dst (a MOV), or NotRepairable saying why not.
    {frames, fps, duration, cut (the last frame was cut off), sound (the gaps between frames were not all silence)}"""
    with open(src, "rb") as f:
        if not (n := f.seek(0, 2)):
            raise NotRepairable("the file is empty")
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            start, settings = _boxes(m, n)
            frames, size, cut = _frames(m, start, n)
            if len(frames) < 2:
                raise NotRepairable(f"{len(frames)} complete frame{'' if len(frames) == 1 else 's'} in it")
            fps, chunk = _rate(settings, size)
            gaps = [frames[i + 1][0] - frames[i][1] for i in range(len(frames) - 1)]
            if any(g % chunk for g in gaps):
                raise NotRepairable(f"the gaps between the frames are no whole audio chunks: no clock to check the settings' {fps} fps against")
            audio = sum(gaps) // chunk * settings[8] / settings[5]              # seconds of audio up to the last frame's start
            video_s = (len(frames) - 1) / fps
            slack = 2 / fps + settings[8] / settings[5]                         # where the audio stands against a frame
            if not -slack <= audio - video_s <= SLIP * audio + slack:
                raise NotRepairable(f"the settings' {fps} fps gives {video_s:.1f} s, the audio between the frames {audio:.1f} s")
            sound = any(m[a:b].count(0) != b - a for (_, a), (b, _) in zip(frames, frames[1:]))
            _write(m, frames, fps, dst)
    try:
        video.forget(dst)                      # a file made just now: what was found of one before it under its name is not of it
        duration = video.probe(dst)["duration"]
    except video.Unreadable:
        dst.unlink(missing_ok=True)
        raise NotRepairable("ffprobe cannot read it rebuilt") from None
    if abs(duration - len(frames) / fps) > 2 / fps:
        dst.unlink(missing_ok=True)
        raise NotRepairable(f"rebuilt, it is {duration} s against {len(frames) / fps:.2f} s of frames")
    return {"frames": len(frames), "fps": fps, "duration": duration, "cut": cut, "sound": sound}


def said(r: dict) -> str:
    """The rebuild in a line, for the batch's note and the log."""
    return (f"not finalised (the recording stopped without its index): rebuilt from {r['frames']} frames at {r['fps']:g} fps"
            + ("; the last frame was cut off" if r["cut"] else "") + ("; its sound left out" if r["sound"] else ""))


def _boxes(m, n: int) -> tuple[int, tuple | None]:
    """Where the mdat's data starts, and the settings (`free`) as numbers when there are at least nine. Anything but
    ftyp first, an mdat running to (or past) the end and no moov before it is not this case."""
    at, settings = 0, None
    while at + 8 <= n:
        size, kind = struct.unpack(">I4s", m[at:at + 8])
        head = 8
        if size == 1:
            if at + 16 > n:
                break
            size, head = struct.unpack(">Q", m[at + 8:at + 16])[0], 16
        if at == 0 and kind != b"ftyp":
            raise NotRepairable("not a QuickTime file (no ftyp first)")
        if kind == b"moov":
            raise NotRepairable("it has its index (moov): not an unfinished recording")
        if kind == b"mdat":
            if size and at + size <= n:
                raise NotRepairable("its mdat ends inside the file: not an unfinished recording")
            return at + head, settings
        if size < head or at + size > n:
            break
        if kind == b"free" and size - head >= 36:
            settings = struct.unpack(">9I", m[at + head:at + head + 36])     # the nine it knows, never the whole box
        at += size
    raise NotRepairable("no mdat that runs to the end: not an unfinished recording")


def _frames(m, start: int, n: int) -> tuple[list[tuple[int, int]], tuple[int, int] | None, bool]:
    """[(start, end)] of every complete JPEG frame after `start`, the first one's (width, height), and whether one
    was cut off at the end. A frame is its markers walked by their lengths up to the scan, with a picture of the
    first frame's size before it, then the scan up to EOI (byte stuffing keeps EOI out of it), MIN_FRAME bytes at
    least: so bytes between the frames that look like a frame's start are none, and walking more of their markers
    than FALSE_STEPS and one for every FALSE_PER bytes refuses the file. A scan with no EOI after it ends the frames
    (none after it can have one); a frame cut off in its markers, its picture already said, is cut off unless a frame
    comes after it. A frame with a JPEG inside its markers (an EXIF thumbnail) is none: the Cobra writes no such."""
    first = m.find(SOI, start, start + LEAD)
    if first < 0:
        raise NotRepairable("no JPEG frame at the start of the mdat")
    frames, size, cut, at, false, most = [], None, False, first, 0, FALSE_STEPS + n // FALSE_PER
    while (a := m.find(SOI, at)) >= 0:
        end, dims, steps = _frame(m, a, n, size)
        if dims == "end":
            cut = True
            break
        if end is None or end - a < MIN_FRAME:
            cut = cut or dims == "cut"
            false += steps
            if false > most:
                raise NotRepairable(f"more starts of a frame that are none in it than its size allows ({false} markers walked)")
            at = a + 2
            continue
        size = size or dims
        frames.append((a, end))
        cut, at = False, end
    return frames, size, cut


def _frame(m, a: int, n: int, size: tuple[int, int] | None):
    """(end, (width, height), markers walked) of the JPEG frame at a; (None, "cut", ...) when its markers, a picture
    of `size` among them, run off the end of the file; (None, "end", ...) when its scan does (no EOI after it); (None,
    None, ...) when it is no frame: no picture (of `size`, when given) before its scan, another frame's start on the
    way to it (a length in the sound that jumped into a frame), more than HEAD markers, or markers that run off the
    end with no picture of the frames' size."""
    i, dims = a + 2, None
    for step in range(1, HEAD + 1):
        if i + 4 > n:
            return None, ("cut" if dims and dims == (size or dims) else None), step
        if m[i] != 0xFF:
            return None, None, step
        mark = m[i + 1]
        if mark == 0xFF:                                   # fill
            i += 1
            continue
        if 0xD0 <= mark <= 0xD7 or mark == 0x01:
            i += 2
            continue
        length = (m[i + 2] << 8) | m[i + 3]
        if length < 2:
            return None, None, step
        if mark in SOF:
            if i + 9 > n:
                return None, None, step
            dims = ((m[i + 7] << 8) | m[i + 8], (m[i + 5] << 8) | m[i + 6])
        if mark == 0xDA:
            if dims is None or dims != (size or dims) or m.find(SOI, a + 2, i) >= 0:
                return None, None, step            # no picture, or one a length jumped into: another frame's
            e = m.find(EOI, i + 2 + length)
            return (None, "end", step) if e < 0 else (e + 2, dims, step)
        i += 2 + length
    return None, None, HEAD


def _rate(settings: tuple | None, size: tuple[int, int]) -> tuple[int, int]:
    """The frame rate from the settings, and the audio chunk's size in bytes, the clock it is checked against.
    Taken only when the settings' picture size is the frames' own and they say how the audio is written."""
    if not settings:
        raise NotRepairable("no frame rate: the file carries no settings")
    if 0 in size:
        raise NotRepairable("no frame rate: the frames say their picture is 0 wide or high")
    if tuple(settings[:2]) != size:
        raise NotRepairable(f"no frame rate: the settings are for {settings[0]}x{settings[1]}, the frames are {size[0]}x{size[1]}")
    fps = settings[2]
    if not 1 <= fps <= 240:
        raise NotRepairable(f"no frame rate: the settings say {fps}")
    rate, bits, channels, samples = settings[5:9]
    if not (rate and bits in (8, 16, 24, 32) and 1 <= channels <= 8 and samples and samples / rate <= 0.5):
        raise NotRepairable(f"the settings give no audio chunk: no clock to check their {fps} fps against")
    return fps, samples * bits // 8 * channels


def _write(m, frames: list[tuple[int, int]], fps: int, dst: Path) -> None:
    """The frames as they are into a MOV at fps, through ffmpeg's stdin (no copy of them on disk)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "mjpeg", "-framerate", str(fps),
           "-i", "pipe:0", "-c", "copy", "-an", str(dst)]
    with tempfile.TemporaryFile("w+") as err:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=err)
        try:
            for a, b in frames:
                p.stdin.write(m[a:b])
        except BrokenPipeError:
            pass                                       # ffmpeg stopped reading: its exit says why
        finally:
            try:
                p.stdin.close()
            except BrokenPipeError:
                pass
            p.wait()
        if p.returncode:
            err.seek(0)
            dst.unlink(missing_ok=True)
            said = err.read()
            if video.no_word_on_the_file(p.returncode, said):            # killed (the OOM killer), never started, or the
                raise video.Failed(p.returncode, cmd, stderr=said)     # system's (a full disk): the batch's retry rebuilds it
            raise NotRepairable(f"ffmpeg could not write its frames: {str(video.Failed(p.returncode, cmd, stderr=said.replace(str(dst), dst.name)))}")
