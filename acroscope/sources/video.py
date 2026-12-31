"""Video access: ffprobe metadata (cached), frame extraction, H.264 proxies.

Clips come from the Skyzone Cobra SD DVR, cut and compressed by cobra-compress.py in the data dir. Reading them over
the Drive mount is slow the first time (rclone fetches the file), so probe results are cached by (size, mtime).
"""
import errno
import json
import os
import subprocess
from pathlib import Path

from ..config import H264_ARGS, NAMES_ONLY, VIDEOS_DIR, cache


def resolve_video(session: str, file: str) -> Path:
    """Accept a clip name ('2026-10-07_007.mp4'), its bare number ('007'/'7') or a path (not for a client's command)."""
    p = Path(file).expanduser()
    if p.is_file() and not NAMES_ONLY:
        return p
    d = VIDEOS_DIR / session
    if (d / file).is_file():
        return d / file
    if file.isascii() and file.isdigit():
        hits = sorted(d.glob(f"*_{int(file):03d}.*"))
        hits = [h for h in hits if h.suffix.lower() in (".mp4", ".mov", ".mkv")]
        hits.sort(key=lambda h: h.suffix.lower() != ".mp4")   # the compressed .mp4 wins over an original .mov beside it
        if hits:
            return hits[0]
    raise FileNotFoundError(f"{session}/{file}: no such clip")


class Failed(subprocess.CalledProcessError):
    """ffmpeg or ffprobe refused: its own last words in the message (the batch's error, the log), not only its exit
    status."""
    def __str__(self) -> str:
        cmd = self.cmd if isinstance(self.cmd, str) else str((self.cmd or ["ffmpeg"])[0])
        said = [x.strip()[:200] for x in (self.stderr or "").strip().splitlines() if x.strip()][-3:]
        return f"{Path(cmd).name}{f' exited {self.returncode}' if self.returncode else ''}" + (f": {'; '.join(said)}" if said else "")


def server_side(said: str) -> bool:
    """ffmpeg's words name a failure of the server's (the disk, the memory, a file that is not there to be read),
    not of the file it was given."""
    return any(os.strerror(e) in said for e in (errno.ENOSPC, errno.EDQUOT, errno.EFBIG, errno.EROFS, errno.EIO, errno.ENOMEM,
                                                errno.EMFILE, errno.ENFILE, errno.EACCES, errno.EPERM,
                                                errno.ENOENT, errno.ESTALE, errno.ENOTCONN, errno.ETIMEDOUT,
                                                errno.EAGAIN))          # no thread to be had: ffmpeg's pthread_create


def no_word_on_the_file(code: int, said: str) -> bool:
    """An ffmpeg or ffprobe that ended this way said nothing of the file it was given: killed by a signal; never run,
    or killed behind a wrapper (126 to 159 are the shell's and the loader's exits: 127 is an ffprobe whose libraries
    found no memory to load into, 137 one a shell saw killed); ended above 0 without a word; or its words are of
    the server's own trouble (server_side), with whatever exit. A good file ends like this too, so none of it makes
    a file unreadable. ffmpeg's own exits are an error's number cut to a byte, and reach 255: 183 is data it cannot
    read, 234 an argument it will not take. Those from 126 to 159 are the system's as well, never a word on the data.

    The other way round it is not sure: a clip damaged in its index can make ffprobe say "Cannot allocate memory"
    (a count in it read as a size no machine has). Told apart it cannot be, and in doubt the file is not judged.

    And this is not all of the server's trouble. A read that fails after ffprobe's first is not said as one: it
    comes out in words on the data ("moov atom not found"), or as an answer with a wrong length. So whoever sets a
    file aside on ffprobe's word checks that word first (ingest._sure)."""
    return code < 0 or 126 <= code <= 159 or (code > 0 and not said.strip()) or server_side(said)


class Unreadable(Failed):
    """ffprobe cannot read the file as a video: no index (a recording never finished), no picture, not a video."""


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    """subprocess.run with its output captured, Failed with ffmpeg's own words when it exits non-zero."""
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode:
        raise Failed(r.returncode, cmd, r.stdout, r.stderr)
    return r


def probe(path: Path, cached_only: bool = False) -> dict | None:
    """{duration, codec, width, height, fps, size} for a clip, cached. With cached_only, None when not probed yet
    (ffprobe over the Drive mount can take half a minute per clip the first time; never do that in a request).
    Unreadable when ffprobe looked at it and cannot read it, or finds no picture in it; Failed when it did not get
    to look (no_word_on_the_file: killed, never started, the server's own trouble), which says nothing of the file
    and is not kept."""
    st = path.stat()
    cp = _kept(path, st)
    if cp.exists():
        try:
            return json.loads(cp.read_text())
        except ValueError:                          # cut short as it was written (a full disk): no answer, so it is asked again
            pass
    if cached_only:
        return None
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
           "format=duration:stream=codec_name,width,height,r_frame_rate", "-of", "json", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if no_word_on_the_file(r.returncode, r.stderr):
        raise Failed(r.returncode, cmd, r.stdout, r.stderr)
    if r.returncode:
        raise Unreadable(r.returncode, cmd, r.stdout, r.stderr)
    try:
        j = json.loads(r.stdout)
    except ValueError:
        j = None
    if not isinstance(j, dict):                     # an end as if all were well, and no answer: it looked at nothing
        raise Failed(0, cmd, r.stdout, f"{path}: it ended without an answer")
    if not j.get("streams") or "duration" not in (j.get("format") or {}):
        raise Unreadable(0, cmd, r.stdout, f"{path}: no video stream with a duration in it")
    s = j["streams"][0]
    num, _, den = (s.get("r_frame_rate") or "0/1").partition("/")
    try:
        duration, fps = round(float(j["format"]["duration"]), 3), round(float(num) / float(den or 1), 3)
    except (TypeError, ValueError, ZeroDivisionError):      # "N/A", a rate of 1/0: an index nothing can be made of
        raise Unreadable(0, cmd, r.stdout, f"{path}: no length or frame rate that is a number in it (ffprobe says "
                                           f"{j['format']['duration']} s, {s.get('r_frame_rate')} a second)") from None
    info = {"duration": duration, "codec": s.get("codec_name"), "width": s.get("width"), "height": s.get("height"),
            "fps": fps, "size": st.st_size}
    cp.write_text(json.dumps(info))
    return info


def _kept(path: Path, st: os.stat_result) -> Path:
    """Where probe keeps what it found of this file, as it is now: by its folder's name, its own, its size and time."""
    return cache("probe", path.parent.name, f"{path.name}.{st.st_size}.{int(st.st_mtime)}.json")


def forget(path: Path) -> None:
    """Drop what probe keeps of this file, so that the next probe asks ffprobe again."""
    _kept(path, path.stat()).unlink(missing_ok=True)


def frame(path: Path, t: float, osd: bool = False, scale: int = 1) -> Path:
    """Extract one frame at video time t as JPEG (cached). osd=True crops the OSD strip at the bottom (arm timer,
    total armed time, battery, link) and enlarges it so the digits are easy to read."""
    tag = f"{t:08.2f}" + ("-osd" if osd else "") + (f"-x{scale}" if scale != 1 else "")
    out = cache("frames", path.parent.name, f"{path.stem}_{tag}.jpg")
    if out.exists():
        return out
    vf = []
    if osd:
        vf.append("crop=iw:ih*0.22:0:ih*0.73")   # bottom strip: LQ/RSSI/vbat left, the two timers right
    if scale != 1 or osd:
        vf.append(f"scale=iw*{scale if scale != 1 else 2}:-1:flags=lanczos")
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1", "-q:v", "3"]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    subprocess.run(cmd + [str(out)], check=True)
    return out


FONT = next((f for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf") if Path(f).exists()), None)


def sheet(path: Path, times: list[float], cols: int = 3, width: int = 360, osd: bool = False) -> Path:
    """One JPEG with the frames at `times` tiled `cols` wide, each stamped with its video time. One image is one
    look for the agent, and the OSD timers come along. osd=True tiles the enlarged OSD strip instead of the frame."""
    times = [round(t, 2) for t in times]
    tag = "-".join(f"{t:g}" for t in times)
    if len(tag) > 80:
        tag = f"{times[0]:g}-{times[-1]:g}x{len(times)}"
    out = cache("frames", path.parent.name, f"{path.stem}_sheet_{tag}{'-osd' if osd else ''}-c{cols}.jpg")
    if out.exists():
        return out
    cmd = ["ffmpeg", "-v", "error", "-y"]
    for t in times:
        cmd += ["-ss", f"{t:.3f}", "-i", str(path)]
    parts = []
    for i, t in enumerate(times):
        m, sec = divmod(t, 60)
        label = f"{int(m)}:{sec:04.1f}".replace(":", "\\:")   # ':' separates filter options, so escape it in the text
        vf = f"[{i}:v]trim=end_frame=1,setpts=PTS-STARTPTS,"   # exactly one frame per input, or concat drains input 0 first
        vf += "crop=iw:ih*0.22:0:ih*0.73," if osd else ""
        vf += f"scale={width}:-2"
        if FONT:
            vf += f",drawtext=fontfile={FONT}:text='{label}':x=6:y=6:fontsize={max(14, width // 18)}:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=4"
        parts.append(vf + f"[v{i}]")
    n = len(times)
    rows = -(-n // cols)
    fc = ";".join(parts) + ";" + "".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0,tile={cols}x{rows}:padding=4:margin=4:color=black[out]"
    cmd += ["-filter_complex", fc, "-map", "[out]", "-frames:v", "1", "-q:v", "4", str(out)]
    subprocess.run(cmd, check=True)
    return out


def proxy_path(path: Path) -> Path:
    return cache("h264", path.parent.name, path.with_suffix(".mp4").name)


def playable(path: Path) -> Path:
    """The file to serve to the browser: the clip itself when it is H.264 already, else its proxy (if made)."""
    info = probe(path, cached_only=True)
    if info and info.get("codec") == "h264":
        return path
    px = proxy_path(path)
    return px if px.exists() else path


def transcode(src: Path, dst: Path, progress=None) -> Path:
    """Re-encode a clip to the player's H.264 settings (see config.H264_ARGS)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part.mp4")
    dur = probe(src)["duration"] or 1
    p = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-y",
                          "-i", str(src), *H264_ARGS, str(part)], stdout=subprocess.PIPE, text=True)
    for line in p.stdout:
        if progress and line.startswith("out_time_us=") and line[12:].strip().isdigit():
            progress(min(1.0, int(line[12:]) / 1e6 / dur))
    if p.wait():
        raise subprocess.CalledProcessError(p.returncode, "ffmpeg")
    part.replace(dst)
    return dst
