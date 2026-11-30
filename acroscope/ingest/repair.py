"""An unfinished DVR recording rebuilt (#76): the goggles lost power while recording, so the file has its frames but
never got its index.

What such a file holds (the Cobra's DVR): `ftyp`, `free` (the DVR's settings as 32-bit big-endian numbers: width,
height, frame rate, two unknown, the audio's sample rate, bits, channels and samples per chunk, more unknown),
`wide`, then an `mdat` whose size is 0 ("runs to the end of the file") and no `moov`. The `mdat` is a JPEG per frame
with chunks of audio between them; the last frame may be cut off mid-write.

The rebuild copies the complete frames, in order and unchanged, into a new MOV at the settings' frame rate (ffmpeg,
no re-encoding) and leaves the audio out: the DVR's audio has been silence so far, and how real sound sits between
the frames is not known yet. The frame rate is taken from the settings only when the picture size they give is the
frames' own, and only when the audio's clock agrees with it (when the gaps between the frames are whole chunks);
otherwise nothing is guessed and the file is not rebuilt.

The frames are found with mmap and bytes.find (C, seconds for 400 MB) in the process that runs the batch, never in
a request thread.
"""
import mmap
import struct
import subprocess
import tempfile
from pathlib import Path

from ..sources import video


SOI, EOI = b"\xff\xd8\xff", b"\xff\xd9"
LEAD = 64 * 1024           # the first frame must start this close to the start of the mdat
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
            if chunk and all(g % chunk == 0 for g in gaps):
                audio = sum(gaps) // chunk * settings[8] / settings[5]          # seconds of audio up to the last frame's start
                video_s = (len(frames) - 1) / fps
                if abs(audio - video_s) > 2 / fps + settings[8] / settings[5]:
                    raise NotRepairable(f"the settings' {fps} fps gives {video_s:.1f} s, the audio between the frames {audio:.1f} s")
            sound = any(m[a:b].count(0) != b - a for (_, a), (b, _) in zip(frames, frames[1:]))
            _write(m, frames, fps, dst)
    duration = video.probe(dst)["duration"]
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
            settings = struct.unpack(f">{(size - head) // 4}I", m[at + head:at + head + (size - head) // 4 * 4])
        at += size
    raise NotRepairable("no mdat that runs to the end: not an unfinished recording")


def _frames(m, start: int, n: int) -> tuple[list[tuple[int, int]], tuple[int, int] | None, bool]:
    """[(start, end)] of every complete JPEG frame after `start`, the first one's (width, height), and whether one
    was cut off at the end. A frame is its markers walked by their lengths up to the scan, then the scan up to EOI
    (byte stuffing keeps EOI out of it): so a run of bytes between frames that looks like a frame's start is none."""
    first = m.find(SOI, start, start + LEAD)
    if first < 0:
        raise NotRepairable("no JPEG frame at the start of the mdat")
    frames, size, cut, at = [], None, False, first
    while (a := m.find(SOI, at)) >= 0:
        end, dims = _frame(m, a, n)
        if end is None:
            cut = dims == "cut"
            at = a + 2
            continue
        if size is None:
            size = dims
        frames.append((a, end))
        cut, at = False, end
    return frames, size, cut


def _frame(m, a: int, n: int):
    """(end, (width, height)) of the JPEG frame at a, or (None, "cut") when it runs off the end of the file, or (None,
    None) when it is no frame."""
    i, dims = a + 2, None
    while i + 4 <= n:
        if m[i] != 0xFF:
            return None, None
        mark = m[i + 1]
        if mark == 0xFF:                                   # fill
            i += 1
            continue
        if 0xD0 <= mark <= 0xD7 or mark == 0x01:
            i += 2
            continue
        length = (m[i + 2] << 8) | m[i + 3]
        if length < 2:
            return None, None
        if mark in SOF and i + 9 <= n:
            dims = ((m[i + 7] << 8) | m[i + 8], (m[i + 5] << 8) | m[i + 6])
        if mark == 0xDA:
            e = m.find(EOI, i + 2 + length)
            return (None, "cut") if e < 0 else (e + 2, dims)
        i += 2 + length
    return None, "cut"


def _rate(settings: tuple | None, size: tuple[int, int] | None) -> tuple[int, int | None]:
    """The frame rate from the settings, and the audio chunk's size in bytes (None when the settings give none).
    Trusted only when the settings' picture size is the frames' own."""
    if not settings:
        raise NotRepairable("no frame rate: the file carries no settings")
    if size is None or tuple(settings[:2]) != size:
        raise NotRepairable(f"no frame rate: the settings are for {settings[0]}x{settings[1]}, the frames are {size[0]}x{size[1]}" if size else "no frame rate: the frames give no picture size")
    fps = settings[2]
    if not 1 <= fps <= 240:
        raise NotRepairable(f"no frame rate: the settings say {fps}")
    rate, bits, channels, samples = settings[5:9]
    chunk = samples * bits // 8 * channels if rate and bits in (8, 16, 24, 32) and 1 <= channels <= 8 and samples else None
    return fps, chunk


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
            p.stdin.close()
        except BrokenPipeError:
            pass
        if p.wait():
            err.seek(0)
            dst.unlink(missing_ok=True)
            raise NotRepairable(f"ffmpeg could not write the frames: {err.read().strip()[-300:]}")
