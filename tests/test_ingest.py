"""Ingest end to end on a synthetic batch: a clip with a 7 s no-signal stretch (static) in the middle, twice, with a
sidecar and a manifest, run through the CLI in a child process against a scratch data dir and database."""
import json
from datetime import datetime, timedelta, timezone
import inspect
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from acroscope import ingest
from acroscope.ingest import clock, encode, fingerprints, intake, repair
from acroscope.sources import blackbox, osd, video
from acroscope.store import upkeep
from acroscope.store.db import Db

try:
    from tests import osd_synthetic as syn
except ImportError:
    import osd_synthetic as syn


MIDDLE = {
    "static": "nullsrc=s=160x120:r=30:d=7,geq=lum='random(1)*255':cb=128:cr=128,format=yuv420p",   # snow, as the Cobra records no signal
    "dusk": "color=c=0x141c40:d=7:s=160x120:r=30",       # a dark, flat, still picture: footage at dusk, a grey sky (2026-10-14)
}


def make_clip(path: Path, middle: str = "static") -> None:
    """3 s of colour bars, 7 s of `middle`, 3 s of bars; MJPEG in a .mov like the Cobra's, with audio. 13 s to the
    sample: the silence has its own end (ffmpeg's -shortest ends a sound with no end somewhere past the picture)."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=d=3:s=160x120:r=30[a];{MIDDLE[middle]}[b];testsrc=d=3:s=160x120:r=30[c];[a][b][c]concat=n=3:v=1:a=0",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=13", "-c:v", "mjpeg", "-q:v", "5", "-pix_fmt", "yuvj420p",
                    "-c:a", "pcm_s16le", str(path)], check=True)


def make_short_clip(path: Path, seconds: float) -> None:
    """`seconds` of colour bars in a .mov like the Cobra's: what the DVR records when it starts and stops on the ground."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=d={seconds}:s=160x120:r=30",
                    "-c:v", "mjpeg", "-q:v", "5", "-pix_fmt", "yuvj420p", str(path)], check=True)


def make_unfinished(path: Path, seconds: float, fps: int = 30, size=(160, 120), settings: dict | None = None,
                    box: bool = True, audio: bytes = bytes(1280), drop: int = 0, cut: bool = True) -> bytes:
    """What the DVR leaves when the goggles lose power while it records (#76): ftyp, free (its settings: width,
    height, frame rate, two unknown, the audio's rate, bits, channels, samples per chunk), wide, an mdat that runs to
    the end of the file and no moov; a JPEG per frame with 20 ms chunks of audio (`audio`, silence unless given)
    between them as the audio keeps up, and the last frame cut off (unless not `cut`); with `drop`, every drop-th frame left out (the DVR
    dropped it) while the audio goes on. `settings` overrides what the free box says. Returns the file's bytes."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=d={seconds}:s={size[0]}x{size[1]}:r={fps}",
                        "-c:v", "mjpeg", "-q:v", "5", "-pix_fmt", "yuvj420p", f"{tmp}/%05d.jpg"], check=True)
        frames = [p.read_bytes() for p in sorted(Path(tmp).glob("*.jpg"))]
    s = {"width": size[0], "height": size[1], "fps": fps, **(settings or {})}
    nums = [s["width"], s["height"], s["fps"], 200, 2, s.get("rate", 32000), s.get("bits", 16), 1, s.get("samples", 640)]
    free = struct.pack(">I4s", 142, b"free") + struct.pack(f">{len(nums)}I", *nums).ljust(134, b"\0")
    body, chunks = bytearray(), 0
    for i, f in enumerate(frames):
        if not drop or (i + 1) % drop:
            body += f
        while chunks * 0.02 < (i + 1) / fps:              # the audio written as it falls behind the frames
            body += audio
            chunks += 1
    if cut:
        body += frames[-1][:len(frames[-1]) // 2]         # the frame being written when the power went
    data = (struct.pack(">I4s4sI4s", 20, b"ftyp", b"qt  ", 0x20050300, b"qt  ") + (free if box else b"")
            + struct.pack(">I4s", 8, b"wide") + struct.pack(">I4s", 0, b"mdat") + bytes(body))
    path.write_bytes(data)
    return data


def make_breakup_clip(path: Path) -> None:
    """A signal that breaks up all through a flight: 2 s of bars and 6 s of static, seven times, then 2 s of bars.
    compress keeps 4 s (the bars, 1 s of padding each side) every 8 s of the original. 58 s to the sample."""
    parts = []
    for i in range(7):
        parts += [f"testsrc=d=2:s=160x120:r=30[b{i}]", f"{MIDDLE['static'].replace('d=7', 'd=6')}[s{i}]"]
    labels = "".join(f"[b{i}][s{i}]" for i in range(7))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    ";".join(parts) + f";testsrc=d=2:s=160x120:r=30[e];{labels}[e]concat=n=15:v=1:a=0",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=58", "-c:v", "mjpeg", "-q:v", "5", "-pix_fmt", "yuvj420p",
                    "-c:a", "pcm_s16le", str(path)], check=True)


def osd_rows(kept, rate, start=1.0):
    """read_timers rows for one arm from `start` to the end with the OSD clock at `rate` x the original's, every
    0.5 s of the original, at the compressed clip's time (`kept`: the stretches compress kept)."""
    rows = []
    for i in range(int(kept[-1][1] * 2)):
        o = i / 2
        if any(s <= o <= e for s, e in kept):
            v = round(max(0.0, (o - start) * rate), 2)
            rows.append({"t": round(clock._to_clip(o, kept), 2), "top": v, "bottom": int(v)})
    return rows


# a child's OSD reader stood in for: a clock 2.2x the clip's over whatever stretches the encode kept
OSD_AT_2_2 = inspect.getsource(osd_rows) + """
kept = {}
_compress = encode.compress
def compress(src, dst, *a, **k):
    res = _compress(src, dst, *a, **k)
    kept["v"] = res["kept"]
    return res
encode.compress = compress
osd.read_timers = lambda path, fps=2.0, layout=None, progress=None: {"layout": "x", "rows": osd_rows(kept["v"], 2.2)}
ingest._cli = lambda *a: None
"""



# the batch's whole automatch run (after the early ones) fails: it says so on stderr and exits 1; with HALF set it
# matches the first clip before it fails
FAIL_WHOLE_RUN = """
import sys
early_runs = ingest._cli
def _cli(*a):
    if a[0] == "automatch" and len(a) > 4:
        note(*a)
        if os.environ.get("HALF"):
            st = sessions.store()
            st.add_match_if_attached(a[1], a[2], st.load(a[1])["blackbox"][0], 1, 3.0)
        print("acroscope: the plan broke", file=sys.stderr)
        return 1
    return early_runs(*a)
ingest._cli = _cli"""


# an encoder that fails on the clips named in FAIL_ENCODE: a clip that can be read but not compressed fails its batch
FAIL_ENCODE = """_compress_ok = encode.compress
def _compress_or_fail(src, dst, *a, **k):
    if src.name in os.environ.get("FAIL_ENCODE", "").split(","):
        raise video.Failed(1, "ffmpeg", stderr="Error while decoding stream #0:0: Invalid data found when processing input")
    return _compress_ok(src, dst, *a, **k)
encode.compress = _compress_or_fail"""


FONT = syn.mcm_text(syn.font_chars())     # a made-up MAX7456 font, standing in for every font the shipped profiles name


class _Scratch(unittest.TestCase):
    """A scratch data dir and database; the CLI runs in a child against them."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        (self.data / "videos").mkdir(parents=True)
        # a child's clock step reads the OSD with the shipped profiles, which derive from the fonts they name: those
        # fonts here, made up, and a proxy nobody listens on, so nothing is fetched and the real fonts are not needed
        # (a machine that never had them, offline, ran no reading at all: #68)
        fonts = self.root / "fonts"
        fonts.mkdir()
        for name in {p["font"]["name"] for p in osd.shipped().values()}:
            (fonts / f"{name}.mcm").write_text(FONT)
        self.env = dict(os.environ, ACROSCOPE_DATA=str(self.data), ACROSCOPE_DB=str(self.root / "t.db"),
                        ACROSCOPE_CACHE=str(self.root / "cache"), ACROSCOPE_URL="", ACROSCOPE_FONTS=str(fonts),
                        https_proxy="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9")

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "acroscope.cli", *args], env=self.env, capture_output=True, text=True)

    def standin(self, tool: str = "ffprobe") -> None:
        """An ffprobe of the tests' own, first on the children's PATH. For a file whose path ends in what STANDIN_FOR
        says (in self.env) it says STANDIN_SAYS after the file's path, as ffprobe says what it found, prints
        STANDIN_OUT and ends with STANDIN_EXIT (KILL: by a signal); for every other file, and with none named, it
        is the real one. With STANDIN_ONCE (a file's path) only until that file is there: a failure that passes."""
        bin_ = self.root / "standin"
        bin_.mkdir(exist_ok=True)
        (bin_ / tool).write_text(f"""#!/bin/sh
for last; do :; done
case "$last" in *"${{STANDIN_FOR:-//}}")
    if [ -n "$STANDIN_ONCE" ]; then
        [ -e "$STANDIN_ONCE" ] && exec {shutil.which(tool)} "$@"
        : > "$STANDIN_ONCE"
    fi
    [ -n "$STANDIN_SAYS" ] && echo "$last: $STANDIN_SAYS" >&2
    printf %s "$STANDIN_OUT"
    [ "$STANDIN_EXIT" = KILL ] && kill -9 $$
    exit "${{STANDIN_EXIT:-0}}"
esac
exec {shutil.which(tool)} "$@"
""")
        (bin_ / tool).chmod(0o755)
        self.env["PATH"] = f"{bin_}:{self.env['PATH']}"


def clip_lengths(path: Path) -> dict:
    """What ffprobe counts in a clip: its length in seconds, the picture's frames and the sound's samples (PCM)."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,nb_frames", "-of", "json",
                          str(path)], capture_output=True, text=True, check=True).stdout
    j = json.loads(out)
    return {"seconds": float(j["format"]["duration"]), **{x["codec_type"]: int(x["nb_frames"]) for x in j["streams"]}}


class ClipMakersTest(unittest.TestCase):
    """#66: the clips these tests cut and time are as long as they say, to the frame and to the sample, however busy
    the machine is: the sound ends with the picture, and a test that measures a cut or a duration measures ingest."""
    def test_a_made_clip_ends_with_its_picture(self):
        with tempfile.TemporaryDirectory() as tmp:
            for make, seconds in ((make_clip, 13), (make_breakup_clip, 58)):
                with self.subTest(make=make.__name__):
                    clip = Path(tmp) / f"{make.__name__}.mov"
                    make(clip)
                    self.assertEqual(clip_lengths(clip), {"seconds": float(seconds), "video": seconds * 30, "audio": seconds * 48000})


class CutTest(unittest.TestCase):
    """The cut takes the sound with the picture. Ubuntu's ffmpeg 8.0.1 has an `aselect` that keeps every sample, which
    left a cut clip as long as before, so CI runs this class on that ffmpeg too (.github/workflows/tests.yml)."""
    def test_the_sound_is_cut_with_the_picture(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "tone.mov"                 # 13 s, silent but for a tone from 5 s to 8 s
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=13:s=160x120:r=30", "-f", "lavfi", "-i",
                            "aevalsrc='if(between(t,5,8),sin(2*PI*440*t),0)':s=48000:d=13", "-c:v", "mjpeg", "-c:a",
                            "pcm_s16le", str(src)], check=True)
            for segs, kept, tone in (([(0.0, 4.0), (9.0, 13.0)], 8.0, False), ([(0.0, 2.0), (6.0, 7.0), (11.0, 13.0)], 5.0, True),
                                     ([(9.0, 13.0)], 4.0, False)):
                with self.subTest(segs=segs):
                    dst = Path(tmp) / f"cut{len(segs)}.mp4"
                    encode.encode(src, dst, segs)
                    for kind in ("v:0", "a:0"):
                        self.assertAlmostEqual(float(subprocess.run(
                            ["ffprobe", "-v", "error", "-select_streams", kind, "-show_entries", "stream=duration", "-of",
                             "csv=p=0", str(dst)], capture_output=True, text=True, check=True).stdout), kept, delta=0.1, msg=kind)
                    said = subprocess.run(["ffmpeg", "-i", str(dst), "-vn", "-af", "volumedetect", "-f", "null", "-"],
                                          capture_output=True, text=True, check=True).stderr
                    loudest = float(said.split("max_volume:")[1].split()[0])
                    self.assertEqual(loudest > -20, tone, f"loudest {loudest} dB: the sound is not from the kept stretches")

    def test_a_clip_without_sound_is_cut(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "mute.mov", Path(tmp) / "cut.mp4"
            make_short_clip(src, 13)
            encode.encode(src, dst, [(0.0, 4.0), (9.0, 13.0)])
            self.assertAlmostEqual(video.probe(dst)["duration"], 8.0, delta=0.1)


class InboxOrderTest(_Scratch):
    def test_batches_in_the_order_they_came(self):
        """By batch id (a device's begins with the batch's time), whatever their state: a finished batch whose folder is gone does not
        go after one still arriving (the player shows the list newest first, so new batches went to the bottom and
        jumped to the top when done)."""
        inbox = self.data / "inbox"
        for b, done in (("20261015-094754-1", False), ("20261016-120000-2", True)):
            (inbox / b).mkdir(parents=True)
            if done:
                (inbox / b / ".done").write_text("{}")
        db = Db(self.root / "t.db")
        db.set_batch("20261014-201551-3", status="done", result={"clips": [], "logs": []})   # its folder long gone
        db.set_batch("20261016-130000-4", status="done", result={"clips": [], "logs": []})
        r = self.cli("inbox", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([b["id"] for b in json.loads(r.stdout)],
                         ["20261014-201551-3", "20261015-094754-1", "20261016-120000-2", "20261016-130000-4"])


class IngestTest(_Scratch):
    def test_trash_emptied_after_its_days(self):
        # a deleted clip waits in trash/<date>/<session>/ for TRASH_DAYS, then housekeeping removes the day's folder
        t = self.data / "trash"
        for day in ("2026-10-01", "2026-10-05", "2026-10-11"):
            (t / day / "2026-10-11-x").mkdir(parents=True)
            (t / day / "2026-10-11-x" / "c1.mp4").write_bytes(b"x")
        (t / "not-a-date").mkdir()
        gone = upkeep.cleanup_trash(root=t, today="2026-10-11", days=7, log=lambda m: None)
        self.assertEqual(gone, ["2026-10-01"])
        self.assertEqual(sorted(p.name for p in t.iterdir()), ["2026-10-05", "2026-10-11", "not-a-date"])

    def test_a_trash_day_goes_the_day_after_its_last(self):
        """A deleted clip waits TRASH_DAYS: seven days on, its day's folder is still there, and the day after it goes."""
        t = self.data / "trash"
        for day in ("2026-10-03", "2026-10-04"):
            (t / day / "2026-10-01-x").mkdir(parents=True)
            (t / day / "2026-10-01-x" / "c1.mp4").write_bytes(b"x")
        self.assertEqual(upkeep.TRASH_DAYS, 7)
        gone = upkeep.cleanup_trash(root=t, today="2026-10-11", log=lambda m: None)
        self.assertEqual(gone, ["2026-10-03"])
        self.assertEqual(sorted(p.name for p in t.iterdir()), ["2026-10-04"])

    def test_housekeeping_keeps_a_week_of_backups(self):
        """The nightly copy of the database in state/: today's, and with it the seven newest are kept."""
        state = self.data / "state"
        state.mkdir()
        old = [f"acroscope-2026-09-{d:02}.db" for d in range(1, 10)]                # nine nights before
        for name in old:
            (state / name).write_bytes(b"an older copy")
        r = self.cli("housekeeping")
        self.assertEqual(r.returncode, 0, r.stderr)
        today = f"acroscope-{datetime.now(timezone.utc):%Y-%m-%d}.db"
        self.assertEqual(Path(json.loads(r.stdout)["backup"]).name, today)
        self.assertEqual(sorted(p.name for p in state.iterdir()), [*old[3:], today])

    def test_housekeeping_goes_on_past_a_step_that_fails(self):
        """The night's run is a row of steps, and one that failed took every step after it down with it: the note of
        the fingerprints is the first, the backup of the database nearly the last. Each step that fails is said, in
        the result and on stderr, and the rest still run; the run ends 1, so whoever started it hears."""
        S = "2026-10-11-x"
        db = Db(self.root / "t.db")
        # a note of a clip in the trash that the fingerprints' step cannot read (no path has a NUL in it)
        db.set_batch("old", status="done")
        db.add_batch_clip("old", "VID0009.mov", "", S, trash="trash/2026-10-11/x\0y/short/VID0009.mov", length=2.0)
        # an original past its date that will not go: a folder where the file should be, which no unlink takes
        db.upsert_video(S, "c1.mp4", 12.0, "h264", name="2026-10-11_001")
        db.set_video_fields(S, "c1.mp4", original=f"originals/{S}/c1.mov", original_until="2000-01-01T00:00:00+00:00")
        db.note_fingerprint("", "c1.mp4", "a" * 64)
        (self.data / "originals" / S / "c1.mov").mkdir(parents=True)
        week_old = self.data / "trash" / "2026-01-01" / S
        week_old.mkdir(parents=True)
        (week_old / "c0.mp4").write_bytes(b"x")
        r = self.cli("housekeeping")
        self.assertEqual(r.returncode, 1, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(sorted(out["failed"]), ["fingerprints_noted", "originals_removed"])
        self.assertIn("null", out["failed"]["fingerprints_noted"])
        self.assertRegex(out["failed"]["originals_removed"], "^(IsADirectory|Permission)Error: ")     # Linux's word, and the BSDs'
        for step in out["failed"]:                                           # no result of a step that had none
            self.assertNotIn(step, out)
            self.assertIn(f"housekeeping: {step}: {out['failed'][step]}", r.stderr)
        self.assertEqual(out["trash_emptied"], ["2026-01-01"])               # the steps after them ran
        self.assertFalse(week_old.exists())
        self.assertEqual([p.name for p in (self.data / "state").iterdir()], [Path(out["backup"]).name])
        self.assertEqual(out["staged_dropped"], [])
        # a night with nothing wrong says no such thing, and ends well
        shutil.rmtree(self.data / "originals" / S)
        db.c.execute("DELETE FROM batch_clips WHERE batch = 'old'")
        r = self.cli("housekeeping")
        self.assertEqual((r.returncode, "failed" in json.loads(r.stdout)), (0, False), r.stderr)

    def test_only_a_folder_named_by_a_real_day_is_a_trash_day(self):
        """#124's follow-up: fromisoformat also reads an ISO week date and a date without dashes as a day, so these
        two (2026-09-28 and 2026-10-01, both past their week) were emptied as if housekeeping had put them there."""
        t = self.data / "trash"
        for name in ("2026-W40-1", "20261001", "2026-10-01"):
            (t / name / "2026-10-01-x").mkdir(parents=True)
            (t / name / "2026-10-01-x" / "c1.mp4").write_bytes(b"x")
        gone = upkeep.cleanup_trash(root=t, today="2026-10-11", days=7, log=lambda m: None)
        self.assertEqual(gone, ["2026-10-01"])
        self.assertEqual(sorted(p.name for p in t.iterdir()), ["2026-W40-1", "20261001"])

    def test_an_unreadable_clip_waits_as_long_as_an_original(self):
        """A clip set aside as unreadable may be the only copy left (the phone frees the card once its batch is done):
        it waits BROKEN_DAYS, as long as an original; the deleted and short clips of its day go after their week."""
        t = self.data / "trash"
        for day in ("2026-07-12", "2026-07-13", "2026-10-01"):
            for sub in ("", "short", "broken"):
                (t / day / "2026-10-01-x" / sub).mkdir(parents=True, exist_ok=True)
                (t / day / "2026-10-01-x" / sub / "VID0001.mov").write_bytes(b"x")
        log = []
        gone = upkeep.cleanup_trash(root=t, today="2026-10-11", log=log.append)
        self.assertEqual(gone, ["2026-07-12", "2026-07-13", "2026-10-01"])
        self.assertEqual(sorted(str(p.relative_to(t)) for p in t.rglob("*") if p.is_file()),
                         ["2026-07-13/2026-10-01-x/broken/VID0001.mov", "2026-10-01/2026-10-01-x/broken/VID0001.mov"])
        self.assertEqual(upkeep.cleanup_trash(root=t, today="2026-10-11", log=log.append), [])     # nothing more to empty
        self.assertEqual(upkeep.BROKEN_DAYS, ingest.ORIGINAL_DAYS)

    def test_keep_segments(self):
        sig, noise = [60] * 20, [15] * 20
        self.assertEqual(encode.keep_segments(noise + sig + noise, 30), [(9.0, 21.0)])      # static at both ends trimmed, padded
        self.assertEqual(encode.keep_segments(sig + [15, 15] + sig, 21), [(0, 21)])          # a 1 s breakup mid-flight is kept
        self.assertEqual(encode.keep_segments(sig + noise + sig, 30), [(0, 11.0), (19.0, 30)])  # a 10 s gap is cut
        self.assertEqual(encode.keep_segments(sig + [15] * 10 + sig, 30), [(0, 11.0), (14.0, 26.0)])  # exactly 5 s: cut
        self.assertEqual(encode.keep_segments(noise, 10), [])
        # flat but still is a picture (dusk, a grey sky: the 2026-10-14 schammer clips 018 and 022 lost 3.5 s of
        # flight each): only flat AND changing like noise is static
        still, snow = [1.0] * 20, [18.0] * 20
        self.assertEqual(encode.keep_segments(sig + noise + sig, 30, changes=still + still + still), [(0, 30)])
        self.assertEqual(encode.keep_segments(sig + noise + sig, 30, changes=still + snow + still), [(0, 11.0), (19.0, 30)])

    def test_clock_fit(self):
        """The OSD arm clock against clip time, from read_timers rows. 2026-10-14 007: the DVR wrote ~27 fps stamped
        60, and the OSD ran 2.20x the clip. Misreads, a disarmed (frozen) timer and a second arm whose rows disagree
        must not bend the fit; too little to go on is None."""
        def rows(rate, n=60, start=10.0):
            out = [{"t": t / 2, "top": 0.0, "bottom": 0} for t in range(0, int(start * 2))]          # disarmed: 0/0
            for i in range(n):
                t = start + i / 2
                v = round((t - start) * rate + 0.4, 2)
                out.append({"t": t, "top": v, "bottom": int(v)})
            if n > 25:
                out[int(start * 2) + 20]["top"] = 3.0                                              # misreads
                out[int(start * 2) + 21]["bottom"] = 99
            last = out[-1]["top"]
            out += [{"t": start + n / 2 + i / 2, "top": last, "bottom": int(last)} for i in range(30)]   # frozen after disarm
            out += [{"t": start + n / 2 + 15 + i / 2, "top": last + i, "bottom": i} for i in range(20)]  # next arm: total != arm
            return out
        self.assertAlmostEqual(clock.clock_fit(rows(2.2)), 2.2, delta=0.02)
        self.assertAlmostEqual(clock.clock_fit(rows(1.0)), 1.0, delta=0.02)
        self.assertIsNone(clock.clock_fit(rows(2.2, n=12)))                                  # 6 s of readings: too few
        self.assertIsNone(clock.clock_fit(rows(2.2, n=30)))                                  # 29 readings over 14.5 s: too short
        self.assertAlmostEqual(clock.clock_fit(rows(2.2, n=34)), 2.2, delta=0.02)            # over 16.5 s: long enough
        self.assertIsNone(clock.clock_fit([]))

    @staticmethod
    def arm_rows(rate=1.0, start=10.0, length=120.0, skip=None, cut=None):
        """read_timers rows for one arm at `rate` x the clip's clock, every 0.5 s of the original; `skip` (at, s): a DVR
        stall where the OSD jumps s ahead; `cut` [a, b]: original time cut from the compressed clip (1 s padding
        kept, as compress leaves it), rows in compressed time. Returns (rows, kept)."""
        kept = [[0.0, cut[0]], [cut[1], start + length + 10]] if cut else [[0.0, start + length + 10]]
        rows = []
        for i in range(int((start + length + 10) * 2)):
            o = i / 2                                                               # original's time
            if cut and cut[0] < o < cut[1]:
                continue
            v = round(max(0.0, (o - start) * rate + (skip[1] if skip and o >= skip[0] else 0)), 2) if start <= o <= start + length else 0.0
            rows.append({"t": round(clock._to_clip(o, kept), 2), "top": v, "bottom": int(v)})
        return rows, kept

    def test_a_cut_inside_an_arm_is_not_a_fast_clock(self):
        """Review on #30 (blocker): fitted against the compressed clip's time, a no-signal run cut from inside an arm
        (5 s or more) reads as a fast clock: 7 s gave 1.062, 10 s 1.098, so a clip on time was re-timed. Fitted in the
        original's time (each reading back through the kept stretches), it is 1.0."""
        for gap in (7, 10):
            rows, kept = self.arm_rows(cut=[60.0, 60.0 + gap])
            self.assertAlmostEqual(clock.clock_fit(rows, kept), 1.0, delta=0.01, msg=gap)
        rows, kept = self.arm_rows(rate=2.2, cut=[60.0, 67.0])
        self.assertAlmostEqual(clock.clock_fit(rows, kept), 2.2, delta=0.02)

    def test_an_uneven_clock_is_no_rate(self):
        """Review on #30 (major): a clip only gets re-timed when the frames were dropped evenly (007: 2.200 / 2.183 /
        2.207 over thirds). One DVR stall skipping 5 s fitted 1.060; that third runs faster than the rest, so it is
        None. A stall right at a third's edge leaves every third at 1.0 against the whole fit's 1.058: None too. A
        stall near the end is trimmed away and the clip is on time. Stray misreads (real clips: about a fifth) are
        trimmed and the fit stands."""
        rows, _ = self.arm_rows(skip=(70.0, 5.0))
        self.assertIsNone(clock.clock_fit(rows))
        for at in (50.0, 90.0):                                                       # at a third's edge of the arm (10-130 s)
            rows, _ = self.arm_rows(skip=(at, 5.0))
            self.assertIsNone(clock.clock_fit(rows), at)
        rows, _ = self.arm_rows(skip=(125.0, 5.0))
        self.assertAlmostEqual(clock.clock_fit(rows), 1.0, delta=0.01)
        rows, _ = self.arm_rows(rate=2.2)
        self.assertAlmostEqual(clock.clock_fit(rows), 2.2, delta=0.02)
        rows, _ = self.arm_rows()                                                    # the middle unreadable: a third without readings
        self.assertIsNone(clock.clock_fit([r for r in rows if not 45 <= r["t"] <= 95]))
        rows, _ = self.arm_rows()
        for i, r in enumerate(rows):                                                 # one reading in six read wrong, agreeing
            if r["top"] > 2 and i % 6 == 0:
                r["top"] = r["bottom"] = r["top"] + 40
        self.assertAlmostEqual(clock.clock_fit(rows), 1.0, delta=0.01)

    def test_a_noisy_reading_is_no_rate(self):
        """A fit worse than 1 s rms is no rate. Readings off by +-1.1 s two by two all stay inside the 1.5 s trim
        and fit 1.0 at 1.04 s rms: None. (From about +-1.13 s the low ones fall to the trim and the rest fit
        closely: the rms check only bites in that band.)"""
        rows, _ = self.arm_rows()
        for i, r in enumerate(rows):
            if r["top"] > 3:
                r["top"] = round(r["top"] + (1.1 if i % 4 < 2 else -1.1), 2)
                r["bottom"] = int(r["top"])
        self.assertIsNone(clock.clock_fit(rows))

    def test_readings_of_a_second_or_less_do_not_count(self):
        """A timer at 0 read as 0 and 1 in turn (two minutes on the ground before the arm) would put a flat line
        of 1s through the fit, longer than the arm: those readings never count, and the arm's clock stands."""
        rows, _ = self.arm_rows(start=120.0)
        for i, r in enumerate(rows):
            if r["t"] < 119:
                r["top"], r["bottom"] = float(i % 2), i % 2
        self.assertAlmostEqual(clock.clock_fit(rows), 1.0, delta=0.01)

    def test_fix_clock_retimes_a_misstamped_clip(self):
        """A clip whose OSD clock runs k times its own is stretched by k (timestamps scaled, no re-encode; the audio,
        stamped as wrongly, goes), a clip stamped too slow shrunk; within 5 % either way, a clip is left alone."""
        from unittest import mock
        for k, want in ((2.2, 2.2), (1.1, 1.1), (0.5, 0.5), (1.02, 1.0), (0.97, 1.0)):
            with self.subTest(k=k):
                src = self.root / f"c{k}.mp4"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=4:s=160x120:r=60", "-f", "lavfi",
                                "-i", "anullsrc=r=32000:cl=mono:d=4", "-c:v", "libx264", "-c:a", "aac", str(src)], check=True)
                rt = {"layout": "x", "rows": [{"t": t / 2, "top": round(t / 2 * k + 1.3, 2), "bottom": int(t / 2 * k + 1.3)} for t in range(8)]}
                with mock.patch.object(clock, "clock_fit", return_value=k), mock.patch.object(ingest.osd, "read_timers", return_value=rt):
                    got = clock.fix_clock(src, [[0.0, 4.0]], log=lambda m: None)
                self.assertEqual(got, want)
                info = ingest.video.probe(src)
                self.assertAlmostEqual(info["duration"], 4.0 * want, delta=0.1)
                types = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(src)],
                                       capture_output=True, text=True).stdout.split()
                self.assertEqual(types, ["video"] if want != 1.0 else ["video", "audio"])
        with mock.patch.object(ingest.osd, "read_timers", side_effect=RuntimeError("no layout")):      # cannot tell: None
            self.assertIsNone(clock.fix_clock(src, [[0.0, 4.0]], log=lambda m: None))
        with mock.patch.object(clock, "clock_fit", return_value=None), mock.patch.object(ingest.osd, "read_timers", return_value=rt):
            self.assertIsNone(clock.fix_clock(src, [[0.0, 4.0]], log=lambda m: None))
        heard = []                                                             # the reading says how far it is

        def read(path, fps=2.0, layout=None, progress=None):
            progress(0.5)
            progress(1.0)
            return rt
        with mock.patch.object(clock, "clock_fit", return_value=1.0), mock.patch.object(ingest.osd, "read_timers", read):
            clock.fix_clock(src, [[0.0, 4.0]], log=lambda m: None, progress=heard.append)
        self.assertEqual(heard, [0.5, 1.0])

    def test_a_failed_retime_leaves_nothing(self):
        """A retime that fails leaves no .retime.part (one a crash left before is gone too)."""
        bad = self.root / "not-a-video.mp4"
        bad.write_bytes(b"no video here")
        (self.root / "not-a-video.mp4.retime.part").write_bytes(b"from a crash")
        with self.assertRaises(subprocess.CalledProcessError):
            clock.retime(bad, 2.2)
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.name.startswith("not-a-video")), ["not-a-video.mp4"])

    def test_times_move_through_cuts_and_clocks(self):
        # old clip time -> its original (through the old cuts, at the old clock) -> the new clip (new cuts, new clock)
        old, new = [[0.0, 4.0], [9.0, 13.0]], [[0.0, 13.0]]
        self.assertEqual(clock.move_time(5.0, old, 1.0, new, 1.0), 10.0)
        self.assertEqual(clock.move_time(5.0, [[0.0, 13.0]], 1.0, new, 2.2), 11.0)             # re-timed: 2.2x later
        self.assertEqual(clock.move_time(11.0, new, 2.2, new, 1.0), 5.0)

    def test_flat_footage_is_kept_and_static_cut(self):
        for middle, kept in (("dusk", [[0.0, 13.0]]), ("static", [[0.0, 4.0], [9.0, 13.0]])):
            with self.subTest(middle=middle):
                src, dst = self.root / f"{middle}.mov", self.root / f"{middle}.mp4"
                make_clip(src, middle)
                res = encode.compress(src, dst)
                self.assertEqual(res["kept"], kept, res)
                self.assertEqual(res["source_duration"], 13.0, res)

    def test_a_batchs_name_is_the_place_of_the_session_it_makes(self):
        """#127: the place comes with the session, whichever file makes it: a batch of logs alone too. A batch that
        joins a session leaves its place as the pilot has it, taken off included."""
        def drop(name, log):
            b = self.data / "inbox" / name
            b.mkdir(parents=True)
            (b / log).write_bytes(b"H Product:Blackbox flight data recorder by Nicholas Sherlock\n" + name.encode())
            (b / "import.json").write_text(json.dumps({"date": "2026-10-13", "session": "Log Field"}))
            (b / ".done").write_text("")
            r = self.cli("ingest", name)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)["session"]
        self.assertEqual(self.cli("place", "log field").returncode, 0)
        s = drop("logs1", "one.bbl")
        db = Db(self.root / "t.db")
        self.assertEqual((s, db.load(s)["place"], db.load(s)["blackbox"]), ("2026-10-13-Log-Field", "log field", ["one.bbl"]))
        db.describe(s, place=None)
        self.assertEqual(drop("logs2", "two.bbl"), s)
        self.assertEqual((db.load(s)["place"], len(db.load(s)["blackbox"])), (None, 2))

    def test_a_place_that_cannot_be_set_records_no_clip(self):
        """#127: the clip's record and its session's place are one write. The place refused after the clip was recorded
        sent the clip back to the inbox, where the retry passed it by as done: a row without a file."""
        b = self.data / "inbox" / "stuck"
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-12", "session": "stuck field"}))
        (b / ".done").write_text("")
        self.assertEqual(self.cli("place", "stuck field").returncode, 0)
        db, s = Db(self.root / "t.db"), "2026-10-12-stuck-field"
        db.c.execute("CREATE TRIGGER stuck BEFORE UPDATE OF place ON sessions BEGIN SELECT RAISE(ABORT, 'disk trouble'); END")
        self.addCleanup(lambda: db.c.execute("DROP TRIGGER IF EXISTS stuck"))
        self.assertNotEqual(self.cli("ingest", "stuck").returncode, 0)
        self.assertEqual((db.exists(s), db.batch_clips("stuck"), (b / "VID0001.mov").exists()), (False, {}, True))
        db.c.execute("DROP TRIGGER stuck")
        r = self.cli("ingest", "stuck")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = db.load(s)
        self.assertEqual((got["place"], len(got["videos"])), ("stuck field", 1))
        self.assertTrue((self.data / "videos" / s / got["videos"][0]["file"]).exists())

    def test_batch(self):
        b = self.data / "inbox" / "b1"
        b.mkdir(parents=True)
        make_clip(b / "VID0002.mov")
        shutil.copy(b / "VID0002.mov", b / "VID0001.mov")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "Test Flight", "imported_at": "2026-10-11T10:00:00+02:00"}))
        (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
        r = self.cli("inbox")
        self.assertIn("pending", r.stdout)
        self.assertEqual(self.cli("place", "test flight").returncode, 0)           # a place the pilot has: the batch's name is it
        r = self.cli("ingest", "b1")
        self.assertEqual(r.returncode, 0, r.stderr)
        res = json.loads(r.stdout)
        self.assertEqual(res["session"], "2026-10-11-Test-Flight")
        self.assertEqual(len(res["clips"]), 2)
        db = Db(self.root / "t.db")
        s = db.load("2026-10-11-Test-Flight")
        self.assertEqual(s["place"], "test flight")                                # #127: until a batch says its place itself
        self.assertEqual([v["name"] for v in s["videos"]], ["2026-10-11_001", "2026-10-11_002"])   # card order, numbered
        v = s["videos"][0]
        self.assertTrue(v["file"].startswith("c") and v["file"].endswith(".mp4"))
        self.assertEqual(v["codec"], "h264")
        self.assertEqual(v["cuts"], [[0, 4.0], [9.0, 13.0]])                       # the 7 s of grey cut, 1 s of padding kept
        self.assertAlmostEqual(v["duration"], 8.0, delta=0.1)
        self.assertTrue(v["original"].startswith("originals/2026-10-11-Test-Flight/") and v["original_until"])
        self.assertTrue((self.data / v["original"]).exists())
        self.assertTrue((self.data / "videos" / "2026-10-11-Test-Flight" / v["file"]).exists())
        self.assertFalse(b.exists())                                                              # consumed
        self.assertEqual(db.batches()[0]["status"], "done")
        self.assertEqual(db.batches()[0]["result"], {"clips": ["2026-10-11_001", "2026-10-11_002"], "logs": []})
        r = self.cli("inbox", "--json")
        self.assertEqual(json.loads(r.stdout)[0]["clips"], 2)                                     # the dir is gone; the result tells
        r = self.cli("frame", res["session"], "001", "0.5")                                       # by number, like the README says
        self.assertEqual(r.returncode, 0, r.stderr)
        # numbering continues across the day: a second batch, unnamed, lands in <date>-unsorted as 003
        b2 = self.data / "inbox" / "b2"
        b2.mkdir()
        shutil.copy(self.data / v["original"], b2 / "VID0003.mov")
        (b2 / "import.json").write_text(json.dumps({"date": "2026-10-11"}))
        (b2 / ".done").write_text("")
        r = self.cli("ingest", "b2")
        self.assertEqual(r.returncode, 0, r.stderr)
        res = json.loads(r.stdout)
        self.assertEqual(res["session"], "2026-10-11-unsorted")
        self.assertEqual([x["name"] for x in db.load(res["session"])["videos"]], ["2026-10-11_003"])
        self.assertEqual(db.batch_clips("b1"), {"VID0001.mov": s["videos"][0]["file"], "VID0002.mov": s["videos"][1]["file"]})
        # an original is kept 90 days (Rudi, 2026-10-18: clips still get recut as the cutting changes)
        until = datetime.fromisoformat(v["original_until"])
        self.assertAlmostEqual((until - datetime.now(timezone.utc)).total_seconds() / 86400, 90, delta=0.1)
        # retention: past the date, the original goes
        db.set_video_fields(s["session"], v["file"], original_until="2000-01-01T00:00:00+00:00")
        r = self.cli("housekeeping")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.data / v["original"]).exists())
        self.assertTrue(list((self.data / "state").glob("acroscope-*.db")))

    def test_a_folder_put_into_the_inbox_by_hand(self):
        """The way in that needs no device (docs/ingest.md, "By hand"): a folder under a name of its maker's choosing,
        its files, and `.done` last. Without the marker it is listed as arriving and the server's turn takes nothing
        out of it; with it the turn files the batch by its sidecar, as no device's and with no commit. A folder put
        there again under that name is taken for the batch that is done, and waits."""
        LOG = "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl"
        b = self.data / "inbox" / "a day at the field"
        turn = lambda: subprocess.run([sys.executable, "-c", "from acroscope.server import jobs\njobs.ingest_pending()"],
                                      env=self.env, capture_output=True, text=True)
        listed = lambda: [(x["id"], x["status"]) for x in json.loads(self.cli("inbox", "--json").stdout)]

        def put():
            b.mkdir(parents=True)
            (b / LOG).write_bytes(b"H Product:Blackbox flight data recorder\n")
            (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "place": "the field", "tags": ["cruising"]}))
        put()
        self.assertEqual(listed(), [("a day at the field", "arriving")])
        r = turn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((listed(), sorted(f.name for f in b.iterdir())), ([("a day at the field", "arriving")], [LOG, "import.json"]))
        (b / ".done").write_text("")                                         # the marker, last: empty will do
        self.assertEqual(listed(), [("a day at the field", "pending")])
        r = turn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ingest a day at the field", r.stdout)
        db = Db(self.root / "t.db")
        row = db.batch("a day at the field")
        self.assertEqual((row["status"], row["device"], row["committed_at"], b.exists()), ("done", None, None, False))
        s = db.load(row["session"])
        self.assertEqual((s["session"][:10], s["place"], s["tags"], s["blackbox"]), ("2026-10-11", "the field", ["cruising"], [LOG]))
        put()                                                                # the same name again, whole
        (b / ".done").write_text("")
        r = turn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("ingest a day", r.stdout)
        self.assertEqual((listed(), sorted(f.name for f in b.iterdir())), ([("a day at the field", "done")], [".done", LOG, "import.json"]))

    def test_what_counts_in_a_folder_put_there_by_hand(self):
        """docs/ingest.md, "By hand", of what is in the folder: a clip and a log are known by their names, in capitals
        or small letters, and a file under any other name is left where it is (one that begins with a dot goes with
        the marker): the batch is done without it and its folder stays. A manifest that says another size than is
        there, more or less, fails the batch. With no sidecar the day is the folder's own, not its name's. A batch that
        failed is not tried again by itself, put right or not: the retry does that. And what waits under a done
        batch's name is a new batch under a new one."""
        b, again = self.data / "inbox" / "20261231-153000", self.data / "inbox" / "20261231-160000"
        turn = lambda: subprocess.run([sys.executable, "-c", "from acroscope.server import jobs\njobs.ingest_pending()"],
                                      env=self.env, capture_output=True, text=True)
        listed = lambda: [(x["id"], x["status"], x["clips"], x["logs"]) for x in json.loads(self.cli("inbox", "--json").stdout)]
        files = lambda d: sorted(f.name for f in d.iterdir())
        clips = ("VID0001.mov", "vid0002.MP4", "Vid0003.avi")
        others = ["GH010001.MP4", "VID0004.txt", "notes.txt"]                 # another camera's name, another ending, no clip at all
        b.mkdir(parents=True)
        for name in (*clips, *others):
            (b / name).write_bytes(b"what is in it is not asked yet")
        (b / "FLIGHT.BBL").write_bytes(b"H Product:Blackbox flight data recorder\n")
        (b / ".DS_Store").write_bytes(b"what a file manager leaves")
        self.assertEqual(listed(), [("20261231-153000", "arriving", 3, 1)])
        for name in clips:                                                   # what becomes of a clip is the other tests': the log goes on alone
            (b / name).unlink()
        (b / ".done").write_text(json.dumps({"files": {"FLIGHT.BBL": 4096}}))   # a copy cut short: the manifest says more than is there
        day = datetime(2026, 10, 11, 12).timestamp()                         # the folder's own day, as the server's clock reads it
        os.utime(b, (day, day))
        r = turn()
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual((listed(), db.batch("20261231-153000")["error"]),
                         ([("20261231-153000", "failed", 0, 1)], "ValueError: FLIGHT.BBL: 40 bytes, the manifest says 4096"))
        with self.assertRaisesRegex(ValueError, "^FLIGHT.BBL: 40 bytes, the manifest says 39$"):      # and one that says less
            intake.check_sizes(b, {"files": {"FLIGHT.BBL": 39}})
        (b / ".done").write_text("")                                         # put right
        os.utime(b, (day, day))
        r = turn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("ingest 2026", r.stdout)                            # not by itself
        self.assertEqual((listed(), files(b)), ([("20261231-153000", "failed", 0, 1)], [".DS_Store", ".done", "FLIGHT.BBL", *others]))
        self.assertTrue(db.retry_batch("20261231-153000"))                   # what the inbox tab's retry asks for
        r = turn()
        self.assertEqual(r.returncode, 0, r.stderr)
        row = db.batch("20261231-153000")
        self.assertEqual((row["status"], row["session"], db.load(row["session"])["blackbox"]), ("done", "2026-10-11-unsorted", ["FLIGHT.BBL"]))
        self.assertEqual(([x[:2] for x in listed()], files(b)), ([("20261231-153000", "done")], others))    # left behind, the batch done all the same
        (b / "second.bbl").write_bytes(b"H Product:Blackbox flight data recorder\nH another\n")
        (b / ".done").write_text("")
        r = turn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((r.stdout, files(b)), ("", [".done", *others, "second.bbl"]))      # under the done batch's name: it waits
        b.rename(again)
        os.utime(again, (day + 86400, day + 86400))
        r = turn()
        self.assertEqual(r.returncode, 0, r.stderr)
        row = db.batch("20261231-160000")
        self.assertEqual((row["status"], row["session"], db.load(row["session"])["blackbox"], files(again)),
                         ("done", "2026-10-12-unsorted", ["second.bbl"], others))

    # ---- fingerprints (#135) -----------------------------------------------------------------------------------------

    def prints(self, db) -> dict:
        return {(r["batch"], r["source"]): r["fingerprint"] for r in db.c.execute("SELECT * FROM fingerprints")}

    def test_every_clip_a_batch_brings_has_its_fingerprint_noted(self):
        """From the bytes as they came, as ingest takes the clip in, whatever becomes of it: filed, too short to
        keep, set aside as unreadable. Of a batch put there by hand too: no commit noted them."""
        b = self.data / "inbox" / "prints"
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov")
        make_short_clip(b / "VID0002.mov", 3)
        (b / "VID0003.mov").write_bytes(b"no movie at all " * 64)
        (b / "x.bbl").write_bytes(b"H Product:Blackbox flight data recorder by Nicholas Sherlock\n" + bytes(300))
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "prints"}))
        (b / ".done").write_text("")
        want = {("prints", f"VID000{i}.mov"): fingerprints.of(b / f"VID000{i}.mov") for i in (1, 2, 3)}
        r = self.run_patched("prints", "ingest._cli = lambda *a: 0")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual(db.batch("prints")["result"], {"clips": ["2026-10-11_001"], "logs": ["x.bbl"], "short": ["VID0002.mov"], "broken": ["VID0003.mov"]})
        self.assertEqual(self.prints(db), want)                              # the clips, not the log
        self.assertEqual(db.fingerprints(list(want.values())), dict.fromkeys(want.values(), "have"))
        original = self.data / db.load("2026-10-11-prints")["videos"][0]["original"]
        self.assertEqual(fingerprints.of(original), want[("prints", "VID0001.mov")])           # the original is the clip as it came

    def test_a_clip_ingest_failed_on_is_arriving_and_the_copy_pushed_over_it_is_the_one_had(self):
        b = self.data / "inbox" / "b5"
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov")
        (b / ".done").write_text("")
        first = fingerprints.of(b / "VID0001.mov")
        self.env["FAIL_ENCODE"] = "VID0001.mov"
        r = self.run_patched("b5", FAIL_ENCODE)
        self.assertNotEqual(r.returncode, 0)
        del self.env["FAIL_ENCODE"]
        db = Db(self.root / "t.db")
        self.assertEqual((db.batch("b5")["status"], db.batch_clips("b5")), ("failed", {}))
        self.assertEqual(db.fingerprints([first]), {first: "arriving"})      # taken and not filed: on the server, not through ingest
        make_clip(b / "VID0001.mov", middle="dusk")                          # another copy is put over it
        second = fingerprints.of(b / "VID0001.mov")
        self.assertNotEqual(first, second)
        db.retry_batch("b5")
        r = self.run_patched("b5", "ingest._cli = lambda *a: 0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.prints(db), {("b5", "VID0001.mov"): second})
        self.assertEqual(db.fingerprints([first, second]), {second: "have"})

    def test_a_done_batch_has_only_the_clips_it_took_in(self):
        """A clip a run failed on and that was taken out of the batch before the retry: the batch is done without
        it, and what was noted of it when the run took it is not `have`. Nothing lets a card be freed of a clip
        ingest never took in."""
        b = self.data / "inbox" / "b6"
        b.mkdir(parents=True)
        make_short_clip(b / "VID0001.mov", 3)
        make_clip(b / "VID0002.mov")
        (b / ".done").write_text("")
        short, failed = fingerprints.of(b / "VID0001.mov"), fingerprints.of(b / "VID0002.mov")
        self.env["FAIL_ENCODE"] = "VID0002.mov"
        r = self.run_patched("b6", FAIL_ENCODE)
        self.assertNotEqual(r.returncode, 0)
        del self.env["FAIL_ENCODE"]
        db = Db(self.root / "t.db")
        self.assertEqual(db.fingerprints([short, failed]), {short: "arriving", failed: "arriving"})
        (b / "VID0002.mov").unlink()                                         # back in the batch after the failure, and taken out by hand
        db.retry_batch("b6")
        r = self.run_patched("b6", "ingest._cli = lambda *a: 0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((db.batch("b6")["status"], db.batch_clips("b6")), ("done", {"VID0001.mov": ""}))
        self.assertEqual(db.fingerprints([short, failed]), {short: "have"})

    def test_a_copy_pushed_over_is_the_one_noted_though_the_run_that_took_it_stopped_before_its_note(self):
        """A run takes the copy put over a clip and stops before it has noted it: killed there, or the note
        fails. The clip waits in taking/, not among the ones a run noted, so the retry notes it over what is noted
        of the copy before. Else the batch, done, would have the first copy, whose bytes are gone, and not the
        clip it filed."""
        stops = {"b7": "ingest.fingerprints.of = lambda f: os._exit(9)",
                 "b8": "def locked(*a, **k):\n    raise sqlite3.OperationalError('database is locked')\ndb.Db.note_fingerprint = locked"}
        for batch, stop in stops.items():
            with self.subTest(batch):
                b = self.data / "inbox" / batch
                b.mkdir(parents=True)
                make_clip(b / "VID0001.mov")
                (b / ".done").write_text("")
                first = fingerprints.of(b / "VID0001.mov")
                self.env["FAIL_ENCODE"] = "VID0001.mov"
                self.assertNotEqual(self.run_patched(batch, FAIL_ENCODE).returncode, 0)
                del self.env["FAIL_ENCODE"]
                make_clip(b / "VID0001.mov", middle="dusk")                  # another copy is put over it
                second = fingerprints.of(b / "VID0001.mov")
                db = Db(self.root / "t.db")
                db.retry_batch(batch)
                self.assertNotEqual(self.run_patched(batch, stop).returncode, 0)
                waiting = self.data / "originals" / ".ingest" / batch / "taking" / "VID0001.mov"
                self.assertEqual(fingerprints.of(waiting), second)           # taken, not noted, and told from one that is
                self.assertEqual(self.prints(db)[(batch, "VID0001.mov")], first)
                db.fail_interrupted("the server stopped")                    # what a start does of a run it finds running
                db.retry_batch(batch)
                r = self.run_patched(batch, "ingest._cli = lambda *a: 0")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.prints(db)[(batch, "VID0001.mov")], second)
                self.assertEqual(db.fingerprints([first, second]), {second: "have"})
                self.assertFalse((self.data / "originals" / ".ingest" / batch).exists())      # nothing left on root's side

    def test_housekeeping_reads_a_trash_day_on_its_last_night_before_it_goes(self):
        """The fingerprints first, the trash's old days after: a clip held from before in a day housekeeping
        empties this very run is still read."""
        old = self.data / "trash" / "2000-01-01" / "2026-10-11-old" / "short" / "VID0001.mov"
        old.parent.mkdir(parents=True)
        make_short_clip(old, 3)
        came = fingerprints.of(old)
        db = Db(self.root / "t.db")
        db.set_batch("old", status="done")
        db.add_batch_clip("old", "VID0001.mov", "", "2026-10-11-old", trash=str(old.relative_to(self.data)), length=3.0)
        r = self.cli("housekeeping")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["fingerprints_noted"], out["trash_emptied"]), (1, ["2000-01-01"]))
        self.assertFalse(old.exists())
        self.assertEqual(db.fingerprints([came]), {came: "have"})

    def test_housekeeping_notes_the_fingerprints_of_the_clips_held_from_before(self):
        """A clip ingested before the server kept fingerprints gets its own from the bytes as it came, wherever ingest
        and the pilot left them: its original (before the same run lets one past its days go), the trash's copy of
        one too short to keep or unreadable, the original a deleted clip took into the bin."""
        b = self.data / "inbox" / "old"
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov")
        make_short_clip(b / "VID0002.mov", 3)
        (b / "VID0003.mov").write_bytes(b"no movie at all " * 64)
        make_clip(b / "VID0004.mov", middle="dusk")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "old"}))
        (b / ".done").write_text("")
        came = {("old", f"VID000{i}.mov"): fingerprints.of(b / f"VID000{i}.mov") for i in (1, 2, 3, 4)}
        self.assertEqual(len(set(came.values())), 4)
        r = self.run_patched("old", "ingest._cli = lambda *a: 0")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual(self.prints(db), came)
        first, deleted = db.load("2026-10-11-old")["videos"]
        r = self.cli("session", "delete", "2026-10-11-old", deleted["file"])
        self.assertEqual(r.returncode, 0, r.stderr)
        db.c.execute("DELETE FROM fingerprints")                             # as a database from before has it
        db.set_video_fields("2026-10-11-old", first["file"], original_until="2000-01-01T00:00:00+00:00")
        r = self.cli("housekeeping")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["fingerprints_noted"], out["originals_removed"]), (4, [first["original"]]))
        self.assertFalse((self.data / first["original"]).exists())
        self.assertEqual(self.prints(db), came)
        self.assertEqual(db.fingerprints(list(came.values())), dict.fromkeys(came.values(), "have"))
        self.assertEqual(json.loads(self.cli("housekeeping").stdout)["fingerprints_noted"], 0)

    def test_failed_clip_waits_in_the_inbox(self):
        """A clip that cannot be compressed stays in the batch for the retry; nothing is moved or half-recorded. The
        error carries what ffmpeg said."""
        b = self.data / "inbox" / "b3"
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov")
        make_clip(b / "VID0002.mov")
        (b / ".done").write_text("")
        self.env["FAIL_ENCODE"] = "VID0001.mov"
        r = self.run_patched("b3", FAIL_ENCODE)
        self.assertNotEqual(r.returncode, 0)
        del self.env["FAIL_ENCODE"]
        db = Db(self.root / "t.db")
        self.assertEqual(db.batches()[0]["status"], "failed")
        self.assertIn("Invalid data found when processing input", db.batches()[0]["error"])
        self.assertTrue((b / "VID0001.mov").exists() and (b / "VID0002.mov").exists())
        self.assertEqual(list((self.data / "originals").glob("*/*")), [])
        self.assertEqual(db.c.execute("SELECT name FROM sessions").fetchall(), [])       # nothing kept: no session, no folder
        self.assertEqual(list((self.data / "videos").iterdir()), [])
        self.assertEqual(list((self.data / "videos").glob("*/*")), [])
        self.assertEqual(db.batch_clips("b3"), {})
        make_clip(b / "VID0001.mov")                                 # a good copy is put there
        said = db.batch("b3")["error"]
        db.retry_batch("b3")                                         # what POST /api/inbox/b3/retry does
        self.assertEqual([b["id"] for b in json.loads(self.cli("inbox", "--json").stdout) if b["status"] == "pending"], ["b3"])
        self.assertEqual((db.batch("b3")["error"], db.batch("b3")["retried"]), (None, said))   # the failure it answers, kept
        r = self.cli("ingest")                                       # no batch named: the pending ones
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(json.loads(r.stdout)["clips"]), 2)
        self.assertEqual(sorted(db.batch_clips("b3")), ["VID0001.mov", "VID0002.mov"])
        self.assertFalse(b.exists())
        self.assertEqual(db.batch("b3")["retried"], said)             # still there once the batch is done

    def test_recut_from_the_original(self):
        """A clip cut by the old detector (dusk taken for static, 2026-10-14 schammer 018 and 022) is compressed again
        from its kept original. Moments and a match inside one old stretch move with the footage (old clip time ->
        original -> new clip time); a match whose arm spans an old cut held on one side of it only: it is left as it
        is and reported. Cached frames of the clip go."""
        S, db, v = self.cut_by_the_old_detector("dusk")
        db.set_match(S, v["file"], "BTFL_d.bbl", 2, 3.0)                  # 3-6: across the old cut at 4.0
        db.add_share("s" * 24, S, v["file"], "m02", 4.5, 6.5, "shared", None)                  # a share's window moves with the footage too (#59 review)
        db.add_share("r" * 24, S, v["file"], "m01", 2.0, 3.0, "revoked", None)
        db.revoke_share("r" * 24)
        stale = self.root / "cache" / "frames" / S / (Path(v["file"]).stem + "_5.00.jpg")
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b"old")
        r = self.cli("recut", S, "001")
        self.assertEqual(r.returncode, 0, r.stderr)
        res = json.loads(r.stdout)
        self.assertEqual(res["cuts"], [[0.0, 13.0]])                          # nothing cut now
        s = db.load(S)
        self.assertAlmostEqual(s["videos"][0]["duration"], 13.0, delta=0.1)
        self.assertEqual(json.loads(json.dumps(s["videos"][0]["cuts"])), res["cuts"])
        ms = {m["title"]: (m["start"], m["end"]) for m in s["moments"]}
        self.assertEqual(ms, {"before the cut": (2.0, 3.0), "after the cut": (10.0, 11.0)})
        off = {m["arm"]: m["offset"] for m in s["matches"]}
        self.assertEqual(off, {1: 9.5, 2: 3.0})
        self.assertEqual([(c["bbl"], c["arm"]) for c in res["check"]], [("BTFL_d.bbl", 2)])
        self.assertEqual((db.share("s" * 24)["start"], db.share("s" * 24)["end"]), (9.5, 11.5))
        self.assertEqual((db.share("r" * 24)["start"], db.share("r" * 24)["end"]), (2.0, 3.0))     # not up: left as it was
        self.assertEqual(res["shares"], [{"token": "s" * 24, "from": [4.5, 6.5], "to": [9.5, 11.5]}])
        self.assertFalse(stale.exists())
        self.assertTrue((self.data / v["original"]).exists())               # the original stays until its date

    def cut_by_the_old_detector(self, name: str):
        """A dusk clip ingested, then stored as the old detector cut it ([0, 4] and [9, 13] kept, 8 s), with a moment
        on each side of the old cut and arm 1 of BTFL_d (2 s long) matched at 4.5, inside the second stretch."""
        b = self.data / "inbox" / name
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov", "dusk")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-14", "session": name}))
        (b / ".done").write_text("")
        r = self.cli("ingest", name)
        self.assertEqual(r.returncode, 0, r.stderr)
        S = f"2026-10-14-{name}"
        db = Db(self.root / "t.db")
        v = db.load(S)["videos"][0]
        db.set_video_fields(S, v["file"], cuts=[[0.0, 4.0], [9.0, 13.0]], duration=8.0)
        db.tag(S, v["file"], 2.0, 3.0, "before the cut", [])
        db.tag(S, v["file"], 5.0, 6.0, "after the cut", [])
        (self.data / "blackbox").mkdir(exist_ok=True)
        (self.data / "blackbox" / "BTFL_d.bbl").write_bytes(b"x")
        idx = self.root / "cache" / "arms" / "BTFL_d" / "arms.json"
        idx.parent.mkdir(parents=True)
        idx.write_text(json.dumps({"v": blackbox.INDEX_VERSION, "file": "BTFL_d.bbl", "stem": "BTFL_d", "date": None, "boots": [],
                                   "arms": [{"index": 1, "length": 2.0, "frames": 10}, {"index": 2, "length": 3.0, "frames": 10}]}))
        db.set_match(S, v["file"], "BTFL_d.bbl", 1, 4.5)
        return S, db, v

    def run_recut(self, session: str, patch: str = "") -> dict:
        """recut of the session's clip 001 in a child with `patch` applied first; its result."""
        code = (f"from acroscope import ingest\nfrom acroscope.ingest import clock, encode, recut\nfrom acroscope.sources import osd\nimport json\n{patch}\n"
                f"print(json.dumps(recut.recut({session!r}, '001', log=lambda m: None)))")
        r = subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_recut_across_a_clock_change(self):
        """#51 (2026-10-14 007 went this way): a clip stored on time is recut and its new encode runs 2.2x. Moments
        move through the cuts and the clock (old clip -> original -> new clip x 2.2); the match, measured on the old
        clock, stays where it was and is listed under check. Recut back to on time, the moments return, and the clip
        is stored as on time (no timescale), not as re-timed x1."""
        S, db, v = self.cut_by_the_old_detector("reclock")
        res = self.run_recut(S, "def fix(path, kept, log=print):\n    clock.retime(path, 2.2)\n    return 2.2\nclock.fix_clock = fix")
        self.assertEqual(res["timescale"], 2.2)
        s = db.load(S)
        self.assertEqual(s["videos"][0]["timescale"], 2.2)
        self.assertAlmostEqual(s["videos"][0]["duration"], 13.0 * 2.2, delta=0.1)
        self.assertEqual({m["title"]: (m["start"], m["end"]) for m in s["moments"]},
                         {"before the cut": (4.4, 6.6), "after the cut": (22.0, 24.2)})
        self.assertEqual([(m["arm"], m["offset"]) for m in s["matches"]], [(1, 4.5)])
        self.assertEqual([c["arm"] for c in res["check"]], [1])
        self.assertIn("clock changed (1.0 -> 2.2)", res["check"][0]["why"])

        res = self.run_recut(S, "clock.fix_clock = lambda path, kept, log=print: 1.0")
        self.assertEqual(res["timescale"], 1.0)
        s = db.load(S)
        self.assertIsNone(s["videos"][0].get("timescale"))
        self.assertAlmostEqual(s["videos"][0]["duration"], 13.0, delta=0.1)
        self.assertEqual({m["title"]: (m["start"], m["end"]) for m in s["moments"]},
                         {"before the cut": (2.0, 3.0), "after the cut": (10.0, 11.0)})
        self.assertEqual([(m["arm"], m["offset"]) for m in s["matches"]], [(1, 4.5)])
        self.assertIn("clock changed (2.2 -> 1.0)", res["check"][0]["why"])

    def test_cuts_inside_an_arm_do_not_bend_the_clock(self):
        """#51: the kept stretches reach the clock fit from the batch and from recut. A mis-stamped clip (the OSD at
        2.2x) whose signal breaks up all through an arm (4 s cut every 8 s): in the compressed clip's own time the
        OSD runs about 4.4x, evenly; in the original's it is 2.2x, and the clip is re-timed by that, at the import
        and at a recut. (An on-time clip with the same cuts fits no rate in the clip's own time, not a fast one.)"""
        b = self.data / "inbox" / "breakup"
        b.mkdir(parents=True)
        make_breakup_clip(b / "VID0001.mov")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-14", "session": "breakup"}))
        (b / ".done").write_text("")
        r = self.run_patched("breakup", OSD_AT_2_2)
        self.assertEqual(r.returncode, 0, r.stderr)
        S = "2026-10-14-breakup"
        db = Db(self.root / "t.db")
        v = db.load(S)["videos"][0]
        self.assertGreaterEqual(len(v["cuts"]), 7, v["cuts"])
        rows = osd_rows(v["cuts"], 2.2)
        self.assertGreater(clock.clock_fit(rows), 4.0)                   # what a fit without the stretches would re-time by
        self.assertEqual(v["timescale"], 2.2)
        self.assertAlmostEqual(v["duration"], 30.0 * 2.2, delta=0.5)

        # the recut reads the clock again, through the same kept stretches: the OSD at 2.0x this time, so a recut that
        # read it is told apart from one that could not and kept the stored 2.2 (the stand-in missed: #65's sweep)
        res = self.run_recut(S, OSD_AT_2_2.replace('osd_rows(kept["v"], 2.2)', 'osd_rows(kept["v"], 2.0)'))
        self.assertAlmostEqual(res["timescale"], 2.0, delta=0.05)
        v = db.load(S)["videos"][0]
        self.assertAlmostEqual(v["timescale"], 2.0, delta=0.05)
        self.assertAlmostEqual(v["duration"], 30.0 * 2.0, delta=0.5)

    def test_recut_keeps_the_clock_it_cannot_read(self):
        """Review on #30: a re-timed clip (timescale 2.2) recut where the OSD cannot be read keeps its clock: the new
        encode is re-timed by the stored factor, and moments and matches stay put, instead of the clip playing 2.2x
        fast again with every match listed under check."""
        b = self.data / "inbox" / "slow"
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov", "dusk")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-14", "session": "slow"}))
        (b / ".done").write_text("")
        self.assertEqual(self.cli("ingest", "slow").returncode, 0)
        S = "2026-10-14-slow"
        db = Db(self.root / "t.db")
        v = db.load(S)["videos"][0]
        p = self.data / "videos" / S / v["file"]
        clock.retime(p, 2.2)                                                           # as ingest left a mis-stamped clip
        db.set_video_fields(S, v["file"], timescale=2.2, duration=ingest.video.probe(p)["duration"])
        db.tag(S, v["file"], 11.0, 13.2, "at 5-6 s of the original", [])
        res = self.run_recut(S, "clock.fix_clock = lambda path, kept, log=print: None")
        self.assertEqual(res["timescale"], 2.2)
        s = db.load(S)
        self.assertEqual(s["videos"][0]["timescale"], 2.2)
        self.assertAlmostEqual(s["videos"][0]["duration"], 13.0 * 2.2, delta=0.1)
        self.assertEqual([(m["start"], m["end"]) for m in s["moments"]], [(11.0, 13.2)])

    def test_the_clock_reading_goes_with_the_clip(self):
        """The OSD reading ingest takes on the encode for the clock goes with the clip into videos/, so automatch
        (here not run) does not read the OSD again."""
        batch = "carry"
        self.two_clip_batch(batch)
        (self.data / "inbox" / batch / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "carry"}))
        self.env["ACROSCOPE_DB"] = str(self.root / "tcarry.db")
        r = self.run_patched(batch, "ingest._cli = lambda *a: None")              # no decode, no automatch child
        self.assertEqual(r.returncode, 0, r.stderr)
        vids = Db(self.root / "tcarry.db").load("2026-10-11-carry")["videos"]
        self.assertEqual(len(vids), 2)
        for x in vids:
            self.assertTrue(list((self.root / "cache" / "osd" / "2026-10-11-carry").glob(x["file"] + ".*.json")), x["file"])

    def test_the_clock_step_counts_for_itself(self):
        """Reading the OSD for the clock takes minutes on a real clip, and the batch's progress stood at the compress
        step's 100 % all that time. The step has its own count: from 0, by how far the reading is, each value written
        once."""
        batch = "steps"
        self.two_clip_batch(batch)
        (self.data / "inbox" / batch / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "steps"}))
        self.env["ACROSCOPE_DB"] = str(self.root / "ts.db")
        r = self.run_patched(batch, """import atexit, json
seen, real = [], db.Db.set_batch
def set_batch(self, batch, **fields):
    if fields.get("progress"):
        seen.append(dict(fields["progress"]))
    return real(self, batch, **fields)
db.Db.set_batch = set_batch
def fix(path, kept, log=print, progress=None):        # the reader, saying how far it is: a quarter, half, half again, the end
    for x in (0.0, 0.25, 0.5, 0.5, 1.0):
        progress(x)
    return 1.0
clock.fix_clock = fix
ingest._cli = lambda *a: None
atexit.register(lambda: open(os.environ["ACROSCOPE_DATA"] + "/progress.json", "w").write(json.dumps(seen)))""")
        self.assertEqual(r.returncode, 0, r.stderr)
        seen = json.loads((self.data / "progress.json").read_text())
        for i, clip in enumerate(("2026-10-11_001", "2026-10-11_002")):
            steps = [(p["step"], p["pct"]) for p in seen if p.get("clip") == clip]
            self.assertEqual(steps[-1][0], "clock", steps)
            self.assertEqual([pct for step, pct in steps if step == "clock"], [0, 25, 50, 100], steps)
            self.assertEqual(steps[0], ("compress", 0))
            self.assertTrue(all(p["done"] == i and p["total"] == 2 for p in seen if p.get("clip") == clip))

    def test_a_failed_progress_write_does_not_decide_the_clock(self):
        """Review on #83: the clock step's progress is written from inside the OSD reading, and fix_clock takes any
        exception there for an OSD it cannot read. A progress write that fails (a database locked past its timeout)
        is skipped: the clip is still re-timed."""
        batch = "lockedprogress"
        self.two_clip_batch(batch)
        (self.data / "inbox" / batch / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "locked progress"}))
        self.env["ACROSCOPE_DB"] = str(self.root / "tl.db")
        r = self.run_patched(batch, """real = db.Db.set_batch
def set_batch(self, batch, **fields):
    if (fields.get("progress") or {}).get("step") == "clock" and fields["progress"]["pct"] == 50:
        raise sqlite3.OperationalError("database is locked")
    return real(self, batch, **fields)
db.Db.set_batch = set_batch
def read_timers(path, fps=2.0, layout=None, progress=None):
    for x in (0.0, 0.5, 1.0):
        progress(x)
    return {"layout": "x", "rows": []}
osd.read_timers = read_timers
clock.clock_fit = lambda rows, kept=None: 2.0
ingest._cli = lambda *a: None""")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "tl.db")
        vids = db.load(db.batches()[0]["session"])["videos"]
        self.assertEqual([v.get("timescale") for v in vids], [2.0, 2.0])

    def test_a_crash_in_the_clock_step_is_redone_by_the_retry(self):
        """Review on #30: the clock step ran after the clip was recorded, so a crash in it (the OSD read is the slow
        part) left the clip done for the retry and never re-timed. It runs on the encode before the clip is recorded,
        and what it found is recorded with it."""
        batch = "clockcrash"
        self.two_clip_batch(batch)
        (self.data / "inbox" / batch / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "clock crash"}))
        self.env["ACROSCOPE_DB"] = str(self.root / "tc.db")
        r = self.run_patched(batch, """n = [0]
def fix(path, kept, log=print, progress=None):
    n[0] += 1
    if n[0] == 2:
        os._exit(9)
    return 1.0
clock.fix_clock = fix""")
        self.assertEqual(r.returncode, 9, r.stderr)
        r = self.run_patched(batch, """def fix(path, kept, log=print, progress=None):
    clock.retime(path, 2.0)
    return 2.0
clock.fix_clock = fix""")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assert_consistent(self.root / "tc.db", batch, 2)
        db = Db(self.root / "tc.db")
        vids = sorted(db.load(db.batches()[0]["session"])["videos"], key=lambda v: v["name"])
        self.assertEqual([v.get("timescale") for v in vids], [None, 2.0])          # 001 done before the crash, 002 by the retry
        self.assertGreater(vids[1]["duration"], vids[0]["duration"] * 1.8)

    def test_a_batch_that_says_its_place(self):
        """#127: a sidecar that says where it was flown (the companion app's) makes a session keyed by its date and
        an id, with the place, the tags and the note on it. The next batch of that day and place joins it, whichever
        comes first and whatever each brings: one of logs alone makes the session with its place too, and one that
        says only the place's name (an older app) finds it."""
        quiet = "ingest._cli = lambda *a: 0"                             # no decode, no automatch: not what this is about
        def batch(name, sidecar, clip=None, log=None):
            b = self.data / "inbox" / name
            b.mkdir(parents=True)
            if clip:
                shutil.copy(clip, b / clip.name) if clip.exists() else make_clip(b / clip.name)
            if log:
                (b / log).write_bytes(b"x")
            (b / "import.json").write_text(json.dumps(sidecar))
            (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
            r = self.run_patched(name, quiet)
            self.assertEqual(r.returncode, 0, r.stderr)
            return b
        db = Db(self.root / "t.db")
        day = {"date": "2026-10-11", "imported_at": "2026-10-11T10:00:00+02:00"}
        batch("b0", {**day, "place": "City Park", "session": "City Park", "tags": ["race-practice"], "note": "windy"}, log="BTFL_first.bbl")
        (key,) = [s["session"] for s in db.sessions()]
        self.assertRegex(key, r"^2026-10-11-s[0-9a-f]{10}$")
        s = db.load(key)
        self.assertEqual((s["place"], s["tags"], s["note"], s["blackbox"]), ("City Park", ["race-practice"], "windy", ["BTFL_first.bbl"]))
        self.assertEqual([p["name"] for p in db.places()], ["City Park"])
        src = self.root / "VID0001.mov"
        make_clip(src)
        batch("b1", {**day, "place": "city park", "session": "city park", "tags": ["with-friends", "race-practice"], "note": "second pack"}, clip=src)
        self.assertEqual([s["session"] for s in db.sessions()], [key])                          # the same session, however the place was typed
        s = db.load(key)
        self.assertEqual((s["place"], s["tags"], s["note"]), ("City Park", ["race-practice", "with-friends"], "windy\nsecond pack"))
        (v,) = s["videos"]
        self.assertEqual(v["name"], "2026-10-11_001")
        self.assertTrue((self.data / "videos" / key / v["file"]).exists() and (self.data / "originals" / key).is_dir())
        self.assertEqual([b["session"] for b in db.batches()], [key, key])
        batch("b2", {**day, "session": "city-park"}, log="BTFL_late.bbl")                       # only a name, and it is the place's
        self.assertEqual([s["session"] for s in db.sessions()], [key])
        self.assertEqual(db.load(key)["blackbox"], ["BTFL_first.bbl", "BTFL_late.bbl"])
        batch("b3", {**day, "session": "gear test"}, log="BTFL_other.bbl")                      # a name that is no place: the key it always made
        self.assertEqual([s["session"] for s in db.sessions()], ["2026-10-11-gear-test", key])
        self.assertEqual((db.load("2026-10-11-gear-test")["place"], [p["name"] for p in db.places()]), (None, ["City Park"]))
        said = self.cli("inbox").stdout.splitlines()                                             # the inbox: the key, and the place it says nothing of
        self.assertEqual([l.split("-> ")[1] for l in said if "-> " in l], [f"{key} (City Park)"] * 3 + ["2026-10-11-gear-test"])
        r = self.cli("sessions", "2026-10-11 city park", "--json")                              # found by its day and its place
        self.assertEqual((r.returncode, json.loads(r.stdout)["session"]), (0, key), r.stderr)

    def test_a_run_stopped_between_a_log_and_its_words(self):
        """#127: the log is recorded, and then the run dies: the retry finds nothing left to file, and the session
        has its place, tags and note all the same. What the pilot changed before a retry stays."""
        b = self.data / "inbox" / "b0"
        b.mkdir(parents=True)
        (b / "BTFL_first.bbl").write_bytes(b"x")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "place": "park", "tags": ["race"], "note": "windy"}))
        (b / ".done").write_text("")
        quiet = "ingest._cli = lambda *a: 0"
        r = self.run_patched("b0", quiet + "\nfrom acroscope.store.db import Db\ndef dies(*a, **k): raise OSError('database is locked')\nDb._arrive = dies")
        self.assertNotEqual(r.returncode, 0)
        db = Db(self.root / "t.db")
        db.retry_batch("b0")
        r = self.run_patched("b0", quiet)
        self.assertEqual(r.returncode, 0, r.stderr)
        (s,) = db.sessions()
        s = db.load(s["session"])
        self.assertEqual((s["place"], s["tags"], s["note"], s["blackbox"]), ("park", ["race"], "windy", ["BTFL_first.bbl"]))

    def test_a_session_renamed_while_its_batch_is_taken(self):
        """#127: minutes pass between two clips, and the pilot renames the session: the next clip goes where the first
        went, and no session is made again under the old key."""
        b = self.two_clip_batch("b0")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "place": "park", "tags": ["race"], "imported_at": "half \ud83d"}))
        (b / ".done").write_text("")
        r = self.run_patched("b0", """ingest._cli = lambda *a: 0
from acroscope.store import edits, sessions
real, n = encode.compress, [0]
def compress(src, dst, pct=None):
    n[0] += 1
    if n[0] == 2:
        (s,) = sessions.store().sessions()
        edits.rename_session(s["session"], "2026-10-11-renamed")
    return real(src, dst, pct)
encode.compress = compress""")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual([s["session"] for s in db.sessions()], ["2026-10-11-renamed"])
        s = db.load("2026-10-11-renamed")
        self.assertEqual((s["place"], s["tags"], len(s["videos"])), ("park", ["race"], 2))
        for v in s["videos"]:
            self.assertTrue((self.data / "videos" / "2026-10-11-renamed" / v["file"]).exists() and (self.data / v["original"]).exists(), v)
        self.assertEqual([p.name for p in (self.data / "videos").iterdir()], ["2026-10-11-renamed"])

    def test_a_session_renamed_between_a_clips_record_and_its_files(self):
        b = self.two_clip_batch("b0")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "place": "park"}))
        (b / ".done").write_text("")
        r = self.run_patched("b0", """ingest._cli = lambda *a: 0
from acroscope.store import edits
from acroscope.store.db import Db
real, n = Db.record_ingested, [0]
def record(self, *a, **k):
    real(self, *a, **k)
    n[0] += 1
    if n[0] == 2:
        (s,) = self.sessions()
        edits.rename_session(s["session"], "2026-10-11-renamed")
Db.record_ingested = record""")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual([s["session"] for s in db.sessions()], ["2026-10-11-renamed"])
        self.assertEqual([p.name for p in (self.data / "videos").iterdir()], ["2026-10-11-renamed"])
        for v in db.load("2026-10-11-renamed")["videos"]:
            self.assertTrue((self.data / "videos" / "2026-10-11-renamed" / v["file"]).exists() and (self.data / v["original"]).exists(), v)

    def two_clip_batch(self, name: str) -> Path:
        b = self.data / "inbox" / name
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov")
        shutil.copy(b / "VID0001.mov", b / "VID0002.mov")
        (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
        return b

    def run_patched(self, batch: str, patch: str):
        """process_batch in a child with `patch` applied first (a crash is os._exit: no except or finally runs)."""
        code = f"from acroscope import ingest\nfrom acroscope.ingest import clock, encode, recut\nfrom acroscope.sources import osd, video\nfrom acroscope.store import db\nimport os, sqlite3\n{patch}\ningest.process_batch({batch!r})"
        return subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True)

    def test_a_crash_anywhere_is_finished_by_the_retry(self):
        """The process dies (a redeploy, the OOM killer) at each step of the second clip; the retry completes the
        batch with nothing lost, nothing twice and nothing stray."""
        crashes = {
            "mid-encode": """real = encode.compress
n = [0]
def compress(src, dst, pct=None):
    n[0] += 1
    if n[0] == 2:
        dst.parent.mkdir(parents=True, exist_ok=True); dst.write_bytes(b"half an mp4"); os._exit(9)
    return real(src, dst, pct)
encode.compress = compress""",
            "after the batch note": """real = db.Db.add_batch_clip
n = [0]
def add(self, *a, **k):
    real(self, *a, **k); n[0] += 1
    if n[0] == 2:
        os._exit(9)
db.Db.add_batch_clip = add""",
            "while putting files in place": """real = ingest.shutil.move
n = [0]
def move(src, dst, *a):
    if str(dst).endswith(".mp4"):
        n[0] += 1
        if n[0] == 2:
            os._exit(9)
    return real(src, dst, *a)
ingest.shutil.move = move""",
        }
        for i, (where, patch) in enumerate(crashes.items()):
            with self.subTest(where):
                batch = f"crash{i}"
                self.two_clip_batch(batch)
                (self.data / "inbox" / batch / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": f"crash {i}"}))
                self.env["ACROSCOPE_DB"] = str(self.root / f"t{i}.db")
                shutil.rmtree(self.data / "originals", ignore_errors=True)
                r = self.run_patched(batch, patch)
                self.assertEqual(r.returncode, 9, r.stderr)
                r = self.cli("ingest", batch)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assert_consistent(self.root / f"t{i}.db", batch, 2)

    def assert_consistent(self, path: Path, batch: str, clips: int):
        """Every clip recorded once, numbered from 001, with its file and its original in place; nothing stray under
        videos/ or originals/ (a partial encode the scan would take for a clip, an original nothing points at)."""
        db = Db(path)
        session = db.batches()[0]["session"]
        vids = db.load(session)["videos"]
        self.assertEqual(sorted(v["name"][-3:] for v in vids), [f"{i:03d}" for i in range(1, clips + 1)], vids)
        self.assertEqual(sorted(p.name for p in (self.data / "videos" / session).iterdir()), sorted(v["file"] for v in vids))
        originals = sorted(str(p.relative_to(self.data)) for p in (self.data / "originals").rglob("*") if p.is_file())
        self.assertEqual(originals, sorted(v["original"] for v in vids))
        self.assertEqual(len(db.batch_clips(batch)), clips)
        self.assertFalse((self.data / "inbox" / batch).exists())

    def test_a_late_database_error_leaves_no_row(self):
        """The database refuses the batch note after the clip row was written ("database is locked"): the clip is
        not half-registered (the scan would show it as missing, the retry would number it 002) and waits in the batch."""
        b = self.two_clip_batch("late")
        patch = """def add(self, *a, **k):
    raise sqlite3.OperationalError("database is locked")
db.Db.add_batch_clip = add"""
        r = self.run_patched("late", patch)
        self.assertIn("database is locked", r.stderr)
        db = Db(self.root / "t.db")
        session = db.batches()[0]["session"]
        self.assertEqual(db.load(session)["videos"], [])
        self.assertEqual(list((self.data / "videos" / session).glob("*")), [])   # nothing kept: not even its folder
        self.assertTrue((b / "VID0001.mov").exists())
        r = self.cli("ingest", "late")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assert_consistent(self.root / "t.db", "late", 2)

    def test_a_batch_whose_last_write_failed_is_finished_by_the_retry(self):
        """The database refuses the batch's last write, the one that says done ("database is locked"). Its folder
        had left the inbox by then: failed, tried again and pending, with no folder for a run to take up, the batch
        stayed pending and its clips on their way for good. Done is said while the folder and its marker are still
        there: a write that fails leaves both, and the retry finds a batch with nothing left to take and says it."""
        b = self.two_clip_batch("last")
        mine = fingerprints.of(b / "VID0001.mov")
        r = self.run_patched("last", """real = db.Db.set_batch
def set_batch(self, batch, **fields):
    if fields.get("status") == "done":
        raise sqlite3.OperationalError("database is locked")
    return real(self, batch, **fields)
db.Db.set_batch = set_batch
ingest._cli = lambda *a: 0""")
        self.assertIn("database is locked", r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual((db.batch("last")["status"], db.batch("last")["error"]), ("failed", "OperationalError: database is locked"))
        self.assertEqual(sorted(p.name for p in b.iterdir()), [".done"])     # its clips are in; what a run looks for is still there
        self.assertEqual(db.fingerprints([mine]), {mine: "arriving"})
        self.assertTrue(db.retry_batch("last"))                              # the player's retry, a device's
        r = self.cli("ingest")                                               # and the server's turn takes it up: every pending batch
        self.assertEqual((r.returncode, json.loads(r.stdout or "{}").get("batch")), (0, "last"), r.stdout + r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual((db.batch("last")["status"], db.batch("last")["error"]), ("done", None))
        self.assertEqual(db.fingerprints([mine]), {mine: "have"})
        self.assert_consistent(self.root / "t.db", "last", 2)

    def test_a_done_batch_stays_done_whatever_becomes_of_its_folder(self):
        """Once done is said, what is left of the batch in the inbox is only cleared away: a folder that cannot be
        cleared is said in the log and changes nothing, and a run that stops right after it said done leaves a done
        batch that no run takes up again."""
        for i, (case, patch) in enumerate({
                "the folder cannot be cleared": """real = ingest.intake.batch_entries
def entries(d):
    if not any(f.name.lower().endswith(".mov") for f in d.iterdir()):
        raise OSError(30, "Read-only file system", str(d))
    return real(d)
ingest.intake.batch_entries = entries
ingest._cli = lambda *a: 0""",
                "the run stops as soon as it has said done": """real = db.Db.set_batch
def set_batch(self, batch, **fields):
    real(self, batch, **fields)
    if fields.get("status") == "done":
        os._exit(9)
db.Db.set_batch = set_batch
ingest._cli = lambda *a: 0"""}.items()):
            with self.subTest(case):
                batch = f"left{i}"
                shutil.rmtree(self.data / "inbox", ignore_errors=True)       # the case before left its folder, as it should
                b = self.two_clip_batch(batch)
                (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": f"left {i}"}))
                self.env["ACROSCOPE_DB"] = str(self.root / f"l{i}.db")
                shutil.rmtree(self.data / "originals", ignore_errors=True)
                r = self.run_patched(batch, patch)
                self.assertEqual(r.returncode, 9 if i else 0, r.stderr)
                db = Db(self.root / f"l{i}.db")
                self.assertEqual((db.batch(batch)["status"], db.batch(batch)["error"]), ("done", None))
                self.assertEqual(len(db.load(f"2026-10-11-left-{i}")["videos"]), 2)
                self.assertEqual(sorted(p.name for p in b.iterdir()), [".done", "import.json"])
                if not i:
                    self.assertIn(f"{batch}: done; its folder in the inbox could not be cleared (OSError: [Errno 30] Read-only file system", r.stdout)
                self.assertEqual(self.cli("ingest").stdout.strip(), "nothing to ingest")

    def test_retry_with_a_manifest(self):
        """The first clip went in, the second was bad; a good second clip is put there with a new manifest. The
        clip already taken out of the batch must not fail the size check of the retry."""
        b = self.data / "inbox" / "man"
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov")
        make_clip(b / "VID0002.mov")
        sizes = {f.name: f.stat().st_size for f in b.iterdir()}
        (b / ".done").write_text(json.dumps({"files": sizes}))
        self.env["FAIL_ENCODE"] = "VID0002.mov"
        self.assertNotEqual(self.run_patched("man", FAIL_ENCODE).returncode, 0)
        del self.env["FAIL_ENCODE"]
        self.assertFalse((b / "VID0001.mov").exists())                   # in
        make_clip(b / "VID0002.mov")                                     # a good copy is put there, and a new manifest
        (b / ".done").write_text(json.dumps({"files": dict(sizes, **{"VID0002.mov": (b / "VID0002.mov").stat().st_size})}))
        failed = Db(self.root / "t.db").batch("man")["error"]
        r = self.cli("ingest", "man")                                     # run again by hand: no retry asked for
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assert_consistent(self.root / "t.db", "man", 2)
        db = Db(self.root / "t.db")
        self.assertEqual(len(db.batch("man")["result"]["clips"]), 2)       # the first run's clip and the second's
        self.assertEqual(db.batch("man")["retried"], failed)
        self.assertIn("tried again after: " + failed, self.cli("inbox").stdout)

    def test_a_retry_with_nothing_left_to_do_keeps_what_the_batch_brought(self):
        """The run brings every clip in and dies before it can say it is done; the retry finds nothing to do. The
        batch's record is still every clip it brought, not the none the retry brought (it said 0 clips)."""
        b = self.two_clip_batch("late2")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "late"}))
        r = self.run_patched("late2", "ingest._cli = lambda *a: 0\ndef tidy(work):\n    os._exit(9)\ningest._tidy = tidy")
        self.assertEqual(r.returncode, 9, r.stderr)
        r = self.cli("ingest", "late2")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual(db.batch("late2")["result"], {"clips": ["2026-10-11_001", "2026-10-11_002"], "logs": []})
        stored = json.loads(db.c.execute("SELECT result FROM batches WHERE id = 'late2'").fetchone()[0])
        self.assertEqual(stored["clips"], ["2026-10-11_001", "2026-10-11_002"])     # what the run writes down, too
        self.assertEqual(json.loads(self.cli("inbox", "--json").stdout)[0]["clips"], 2)

    def test_the_record_follows_its_clips(self):
        """Filed under the wrong name, merged into the right one, then a clip deleted: the batch says where its
        clips and its log are now and which went, whoever asks (the inbox, the CLI, the device that sent it)."""
        b = self.two_clip_batch("wrong")
        (b / "BTFL_wrong.bbl").write_bytes(b"x")
        side = json.dumps({"date": "2026-10-11", "session": "wrong"})
        (b / "import.json").write_text(side)
        (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
        r = self.run_patched("wrong", "ingest._cli = lambda *a: 0")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual(db.batch("wrong")["session"], "2026-10-11-wrong")
        r = self.cli("session", "merge", "2026-10-11-wrong", "2026-10-11-right")
        self.assertEqual(r.returncode, 0, r.stderr)
        b = db.batch("wrong")
        self.assertEqual((b["session"], b["result"]),
                         ("2026-10-11-right", {"clips": ["2026-10-11_001", "2026-10-11_002"], "logs": ["BTFL_wrong.bbl"]}))
        r = self.cli("session", "delete", "2026-10-11-right", "002")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(db.batch("wrong")["result"],
                         {"clips": ["2026-10-11_001"], "logs": ["BTFL_wrong.bbl"], "gone": ["VID0002.mov"]})
        row = next(x for x in json.loads(self.cli("inbox", "--json").stdout) if x["id"] == "wrong")
        self.assertEqual((row["session"], row["clips"], row["logs"]), ("2026-10-11-right", 1, 1))
        self.assertIn("1 deleted", self.cli("inbox").stdout)
        r = self.cli("session", "delete", "2026-10-11-right", "001")
        self.assertEqual(r.returncode, 0, r.stderr)
        db.ensure_session("2026-10-11-other", "2026-10-11")
        db.move_log("2026-10-11-right", "BTFL_wrong.bbl", "2026-10-11-other")
        self.assertEqual(db.batch("wrong")["session"], "2026-10-11-other")    # the log is all it has left there
        r = self.cli("detach", "2026-10-11-other", "BTFL_wrong.bbl")
        self.assertEqual(r.returncode, 0, r.stderr)
        b = db.batch("wrong")                                             # nothing left: where the merge put it
        self.assertEqual((b["session"], b["result"]), ("2026-10-11-right", {"clips": [], "logs": [], "gone": ["VID0001.mov", "VID0002.mov"]}))
        self.assertEqual([x["id"] for x in db.batches()], ["wrong"])        # every batch, in its order, as before

    def test_a_batch_is_where_most_of_it_is_and_keeps_what_was_written_before_the_notes(self):
        """A batch whose clips went two ways is filed where most of them are; a batch from before its run noted its
        logs keeps the ones the run wrote down while they are still attached, and one with no notes at all (from
        before them) keeps the result its run wrote."""
        db = Db(self.root / "t.db")
        db.set_batch("old", status="done", session="2026-10-10-x", result={"clips": ["2026-10-10_001"], "logs": ["BTFL_x.bbl"]})
        self.assertEqual(db.batch("old")["result"], {"clips": ["2026-10-10_001"], "logs": ["BTFL_x.bbl"]})
        db.set_batch("split", status="done", session="2026-10-11-a", result={"clips": [], "logs": ["BTFL_old.bbl"]})
        for i in (1, 2, 3):
            db.record_ingested("split", f"VID000{i}.mov", "2026-10-11-a", f"c000000000{i}.mp4", f"2026-10-11_00{i}", 10.0, "h264")
        db.attach("2026-10-11-a", "BTFL_old.bbl")
        db.move_clip("2026-10-11-a", "c0000000001.mp4", "2026-10-11-b")
        b = db.batch("split")
        self.assertEqual((b["session"], b["result"]), ("2026-10-11-a", {"clips": ["2026-10-11_001", "2026-10-11_002", "2026-10-11_003"], "logs": ["BTFL_old.bbl"]}))
        db.detach("2026-10-11-a", "BTFL_old.bbl")
        db.move_clip("2026-10-11-a", "c0000000002.mp4", "2026-10-11-b")
        b = db.batch("split")
        self.assertEqual((b["session"], b["result"]["logs"]), ("2026-10-11-b", []))
        self.assertEqual({x["id"]: x["result"] for x in db.batches()}["old"], {"clips": ["2026-10-10_001"], "logs": ["BTFL_x.bbl"]})

    def test_a_clip_under_eight_and_a_half_seconds_goes_to_the_trash(self):
        """A few seconds the DVR recorded on the ground (Rudi deleted such clips by hand after each upload): not
        compressed, not numbered, its file into trash/<today>/<session>/short/ for the trash's days, and the
        batch says which went there. The clips around it are numbered as if it had not been there."""
        b = self.data / "inbox" / "short"
        b.mkdir(parents=True)
        make_short_clip(b / "VID0001.mov", 4)
        make_clip(b / "VID0002.mov")
        make_short_clip(b / "VID0003.mov", 8)
        make_short_clip(b / "VID0004.mov", 8.5)                              # not under: kept
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "short"}))
        sizes = {f.name: f.stat().st_size for f in b.iterdir()}
        content = {f.name: f.read_bytes() for f in b.iterdir() if f.suffix == ".mov"}
        (b / ".done").write_text(json.dumps({"files": sizes}))
        days = {datetime.now(timezone.utc).date().isoformat()}
        r = self.run_patched("short", "ingest._cli = lambda *a: 0")
        self.assertEqual(r.returncode, 0, r.stderr)
        days.add(datetime.now(timezone.utc).date().isoformat())               # the run may cross midnight
        S = "2026-10-11-short"
        db = Db(self.root / "t.db")
        self.assertEqual([v["name"] for v in db.load(S)["videos"]], ["2026-10-11_001", "2026-10-11_002"])
        binned = next((self.data / "trash").glob(f"*/{S}/short"))
        today = binned.parent.parent.name
        self.assertIn(today, days)
        self.assertEqual({p.name: p.read_bytes() for p in binned.iterdir()}, {n: content[n] for n in ("VID0001.mov", "VID0003.mov")})
        self.assertEqual(len(list((self.data / "originals" / S).iterdir())), 2)
        record = {"clips": ["2026-10-11_001", "2026-10-11_002"], "logs": [], "short": ["VID0001.mov", "VID0003.mov"]}
        self.assertEqual(db.batch("short")["result"], record)
        self.assertEqual(json.loads(db.c.execute("SELECT result FROM batches WHERE id = 'short'").fetchone()["result"]), record)   # stored as read
        self.assertFalse(b.exists())
        notes = db.c.execute("SELECT source, file, trash, length FROM batch_clips WHERE batch = 'short' AND file = '' ORDER BY source").fetchall()
        self.assertEqual([(n["source"], n["trash"]) for n in notes],
                         [(n, f"trash/{today}/{S}/short/{n}") for n in ("VID0001.mov", "VID0003.mov")])
        self.assertEqual([round(n["length"]) for n in notes], [4, 8])
        self.assertIn("2 too short", self.cli("inbox").stdout)
        # the same name from another card the same day does not overwrite the first
        b2 = self.data / "inbox" / "short2"
        b2.mkdir()
        make_short_clip(b2 / "VID0001.mov", 3)
        (b2 / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "short"}))
        (b2 / ".done").write_text("")
        r = self.run_patched("short2", "ingest._cli = lambda *a: 0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(p.name for p in binned.iterdir()), ["VID0001-2.mov", "VID0001.mov", "VID0003.mov"])
        self.assertEqual(db.batch("short2")["result"], {"clips": [], "logs": [], "short": ["VID0001.mov"]})

    def short_batch(self, name: str, session: str) -> tuple[Path, bytes]:
        """A batch of a 3 s clip and a good one, with the drop's manifest: the short clip's bytes for later."""
        b = self.data / "inbox" / name
        b.mkdir(parents=True)
        make_short_clip(b / "VID0001.mov", 3)
        make_clip(b / "VID0002.mov")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": session}))
        (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
        return b, (b / "VID0001.mov").read_bytes()

    def test_a_crash_around_a_short_clip_is_finished_by_the_retry(self):
        """The note of a short clip comes before its move into the trash, as a clip's row comes before its files. A
        refused note leaves the clip staged for the retry (moved first, the manifest found it nowhere and the batch
        failed for good); a run that dies after the note is finished by the retry from the note, without probing the
        clip again."""
        between = """real = os.rename
def rename(src, dst):
    if "/trash/" in str(dst):
        os._exit(9)
    return real(src, dst)
os.rename = rename"""
        crashes = {
            "between the note and the move": (between, None),
            "between the note and the move, then no probe": (between, """from acroscope.sources import video
real = video.probe
def probe(path, *a, **k):
    if path.name == "VID0001.mov":
        raise RuntimeError("ffprobe cannot read it this time")
    return real(path, *a, **k)
video.probe = probe"""),
            "the note refused": ("""real = db.Db.add_batch_clip
def add(self, *a, **k):
    if k.get("trash"):
        raise sqlite3.OperationalError("database is locked")
    return real(self, *a, **k)
db.Db.add_batch_clip = add""", None),
        }
        for i, (where, (patch, retry)) in enumerate(crashes.items()):
            with self.subTest(where):
                batch, S = f"shortcrash{i}", f"2026-10-11-short-crash-{i}"
                b, short = self.short_batch(batch, f"short crash {i}")
                self.env["ACROSCOPE_DB"] = str(self.root / f"sc{i}.db")
                r = self.run_patched(batch, patch + "\ningest._cli = lambda *a: 0")
                self.assertNotEqual(r.returncode, 0)
                r = self.run_patched(batch, retry + "\ningest._cli = lambda *a: 0") if retry else self.cli("ingest", batch)
                self.assertEqual(r.returncode, 0, r.stderr)
                rec = Db(self.root / f"sc{i}.db").batch(batch)
                self.assertEqual((rec["status"], rec["session"], rec["result"]), ("done", S, {"clips": ["2026-10-11_001"], "logs": [], "short": ["VID0001.mov"]}))
                self.assertEqual([p.read_bytes() == short for p in (self.data / "trash").glob(f"*/{S}/short/*")], [True])
                self.assertFalse(b.exists())
                self.assertFalse((self.data / "originals" / ".ingest" / batch).exists())

    def test_a_batch_of_short_clips_makes_no_session(self):
        """Nothing kept, nothing made: no session in the player, no folders, only the clip in the trash."""
        b = self.data / "inbox" / "allshort"
        b.mkdir(parents=True)
        make_short_clip(b / "VID0001.mov", 3)
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "ground"}))
        (b / ".done").write_text("")
        r = self.cli("ingest", "allshort")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((json.loads(r.stdout)["clips"], json.loads(r.stdout)["short"]), ([], ["VID0001.mov"]))
        S = "2026-10-11-ground"
        db = Db(self.root / "t.db")
        self.assertEqual(db.c.execute("SELECT name FROM sessions").fetchall(), [])
        self.assertFalse((self.data / "videos" / S).exists() or (self.data / "originals" / S).exists())
        self.assertEqual((db.batch("allshort")["status"], db.batch("allshort")["session"]), ("done", S))
        self.assertEqual(len(list((self.data / "trash").glob(f"*/{S}/short/VID0001.mov"))), 1)

    def test_a_retry_after_a_merge_files_the_rest_where_the_batch_is(self):
        """Filed under the wrong name, the first run failing half way; the pilot merges what came into the right
        session, then retries: the rest goes there too, and the wrong name does not come back. Also when the run
        died with a clip recorded and its files not yet in place: the merge points its original at the right
        session, and the retry puts it there."""
        fails = {
            "a clip failed to encode": """real = encode.compress
n = [0]
def compress(src, dst, pct=None):
    n[0] += 1
    if n[0] == 2:
        raise RuntimeError("no room left")
    return real(src, dst, pct)
encode.compress = compress""",
            "a clip recorded, not in place": """real = ingest._place
n = [0]
def place(*a):
    n[0] += 1
    if n[0] == 1:
        os._exit(9)
    return real(*a)
ingest._place = place""",
        }
        for i, (where, patch) in enumerate(fails.items()):
            with self.subTest(where):
                batch, wrong, right = f"half{i}", f"2026-10-11-wrong-{i}", f"2026-10-11-right-{i}"
                b = self.two_clip_batch(batch)
                (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": f"wrong {i}"}))
                self.env["ACROSCOPE_DB"] = str(self.root / f"m{i}.db")
                r = self.run_patched(batch, patch + "\ningest._cli = lambda *a: 0")
                self.assertNotEqual(r.returncode, 0)
                r = self.cli("session", "merge", wrong, right)
                self.assertEqual(r.returncode, 0, r.stderr)
                r = self.cli("ingest", batch)
                self.assertEqual(r.returncode, 0, r.stderr)
                db = Db(self.root / f"m{i}.db")
                vids = db.load(right)["videos"]
                self.assertEqual([v["name"] for v in vids], ["2026-10-11_001", "2026-10-11_002"])
                self.assertTrue(all((self.data / "videos" / right / v["file"]).exists() for v in vids))
                self.assertEqual(sorted(str(p.relative_to(self.data)) for p in (self.data / "originals" / right).iterdir()), sorted(v["original"] for v in vids))
                self.assertEqual([r["name"] for r in db.c.execute("SELECT name FROM sessions")], [right])
                self.assertFalse((self.data / "videos" / wrong).exists() or (self.data / "originals" / wrong).exists())
                self.assertEqual(db.batch(batch)["session"], right)

    def test_a_retry_after_a_new_date_names_the_rest_by_it(self):
        """The first run failed half way and the pilot set the session's right date: the rest goes into the re-dated
        session, numbered in its day."""
        b = self.two_clip_batch("redate")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "x"}))
        patch = """real = encode.compress
n = [0]
def compress(src, dst, pct=None):
    n[0] += 1
    if n[0] == 2:
        raise RuntimeError("no room left")
    return real(src, dst, pct)
encode.compress = compress
ingest._cli = lambda *a: 0"""
        self.assertNotEqual(self.run_patched("redate", patch).returncode, 0)
        r = self.cli("session", "date", "2026-10-11-x", "2026-10-12")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.cli("ingest", "redate")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual([v["name"] for v in db.load("2026-10-12-x")["videos"]], ["2026-10-11_001", "2026-10-12_001"])   # a new date renumbers nothing
        self.assertEqual((db.batch("redate")["session"], db.batch("redate")["date"]), ("2026-10-12-x", "2026-10-12"))

    def test_a_log_after_its_clips_automatches_them(self):
        """2026-10-14 schammer: the clips came in one batch, the log in the next. Automatch ran on the first batch's
        clips with no log yet, and the second batch had no clips of its own, so nothing was matched. A batch that
        brings a log automatches every clip of its session that has no match yet (a clip already matched keeps
        its matches and is left alone)."""
        calls = self.root / "calls"
        self.env["CALLS"] = str(calls)
        patch = """import json
def _cli(*a):
    with open(os.environ["CALLS"], "a") as f:
        f.write(json.dumps(a) + "\\n")
    return 0
ingest._cli = _cli"""
        side = json.dumps({"date": "2026-10-14", "session": "late"})
        b = self.two_clip_batch("clips")
        (b / "import.json").write_text(side)
        r = self.run_patched("clips", patch)
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        S = "2026-10-14-late"
        c1, c2 = [v["file"] for v in db.load(S)["videos"]]
        ran = lambda: [json.loads(x) for x in calls.read_text().splitlines()]
        self.assertFalse(calls.exists())                                # no log in the session: nothing to match them to
        db.set_match(S, c1, "BTFL_other.bbl", 1, 2.0)                  # matched by hand meanwhile: not touched again
        b = self.data / "inbox" / "log"
        b.mkdir()
        (b / "BTFL_late.bbl").write_bytes(b"x")
        (b / "import.json").write_text(side)
        (b / ".done").write_text(json.dumps({"files": {"BTFL_late.bbl": 1, "import.json": len(side)}}))
        r = self.run_patched("log", patch)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(ran(), [["arms", "BTFL_late.bbl"], ["automatch", S, c2, "--write"]])
        self.assertEqual(db.batches()[-1]["result"], {"clips": [], "logs": ["BTFL_late.bbl"]})

    # the decode and automatch children stood in for: every call noted, and automatch writing what it would (arm k
    # to the session's k-th clip, at the run's number as offset, an existing match kept as the real one keeps it);
    # a `HAND` run number has the pilot fix the first clip's match by hand during that run
    LOG_FIRST = """import json
import threading
from acroscope.store import sessions
matching = threading.Event()
def note(*a):
    with open(os.environ["CALLS"], "a") as f:
        f.write(json.dumps(a) + "\\n")
runs = [0]
def _cli(*a):
    if a[0] == "arms":
        matching.wait(4)                        # a decode still running when an automatch that did not wait for it starts
    note(*a)
    if a[0] == "automatch":
        matching.set()
        runs[0] += 1
        st, S = sessions.store(), a[1]
        s = st.load(S)
        order = [v["file"] for v in sorted(s["videos"], key=lambda v: v["name"])]
        if runs[0] == int(os.environ.get("HAND", 0)):
            st.set_match(S, order[0], s["blackbox"][0], 1, 99.0)
        for c in a[2:-1]:
            st.add_match_if_attached(S, c, s["blackbox"][0], order.index(c) + 1, float(runs[0]))
    return 0
ingest._cli = _cli
real = encode.compress
def compress(src, dst, pct=None):
    s = ingest.sessions.store().load(json.load(open(os.environ["CALLS"] + ".session"))["s"])
    note("compress", src.name, s["blackbox"])
    return real(src, dst, pct)
encode.compress = compress"""

    def log_batch(self, name: str, session: str, clips: int, bad: tuple = ()) -> tuple[Path, str]:
        """A batch of `clips` clips (the numbers in `bad` not videos) and a log, with a sidecar and a manifest."""
        b = self.data / "inbox" / name
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov")
        for i in range(2, clips + 1):
            shutil.copy(b / "VID0001.mov", b / f"VID{i:04d}.mov")
        for i in bad:
            (b / f"VID{i:04d}.mov").write_text("not a video")
        (b / "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl").write_bytes(b"H Product:Blackbox flight data recorder\n")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": session}))
        (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
        calls = self.root / f"calls-{name}"
        self.env["CALLS"] = str(calls)
        Path(str(calls) + ".session").write_text(json.dumps({"s": f"2026-10-11-{session}"}))
        return b, f"2026-10-11-{session}"

    def calls(self) -> list:
        p = Path(self.env["CALLS"])
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_a_decode_that_takes_too_long_is_stopped(self):
        """A log of very many tiny segments is cheap to make and decodes for minutes, with more of them for days;
        the batch waited for that child, and every batch behind it. Each log's decode has a limit
        (ingest.DECODE_LIMIT): past it the child is stopped and the batch's log says so, the log is kept and
        attached, with an index that has no arms and says `stopped`, automatch runs without starting that decode
        again, and the batch ends done."""
        LOG = f"BTFL_BLACKBOX_LOG_X_20261011_120000_{os.getpid()}.bbl"                    # this run's own: the process list is the machine's
        b, S = self.log_batch("slowlog", "slow", 1)
        (b / "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl").unlink()
        (b / LOG).write_bytes(b"H\n\n" * 10000)                         # the first line 10,000 times: as many segments, half a minute of decoding
        (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
        r = self.run_patched("slowlog", "ingest.DECODE_LIMIT = 2")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        batch = {x["id"]: x for x in db.batches()}["slowlog"]
        self.assertEqual((batch["status"], batch["result"]["logs"], db.load(S)["blackbox"]), ("done", [LOG], [LOG]))
        self.assertEqual((self.data / "blackbox" / LOG).stat().st_size, 30000)
        idx = json.loads((self.root / "cache" / "arms" / Path(LOG).stem / "arms.json").read_text())
        self.assertEqual((idx["arms"], idx["stopped"]), ([], 2))
        said = [x for x in r.stdout.splitlines() if x.startswith(f"slowlog: {LOG}: ")]
        self.assertEqual(len(said), 1, r.stdout)
        for words in ("longer than 2 s", "stopped", "kept", "no arms", f"acroscope arms {LOG} --force"):
            self.assertIn(words, said[0])
        self.assertIn("slowlog: automatch 2026-10-11_001: 0 of 1 matched", r.stdout)       # it ran, and to its end
        self.assertNotIn("failed", r.stdout)
        ps = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
        self.assertNotIn(f"arms {LOG}", ps)                                                # the child is gone, not left to run
        from unittest import mock
        lines = []                                                                         # the real limit is said in minutes
        with mock.patch.object(ingest.blackbox, "stopped", lambda b: {"a (1).bbl": 900}.get(b)):
            ingest._say_stopped("b1", ["a (1).bbl", "b.bbl"], lines.append)
        self.assertEqual(lines, ["b1: a (1).bbl: its decode took longer than 15 min and was stopped. The log is kept, with no arms: "
                                 "nothing is matched to it. `acroscope arms 'a (1).bbl' --force` decodes it by hand."])   # a command to paste, whatever the name

    def test_the_log_first_and_a_match_after_each_clip(self):
        """2026-11-23: seven clips and a log, and nothing of the log to see until the last clip was compressed. The
        log goes in before the first clip and its decode starts beside the encode; each clip is automatched once it
        is in place, so its arms show while the next one compresses; the session is then planned whole as before
        (#26), and that pass replaces what the early ones wrote, except on a clip the pilot changed by hand meanwhile."""
        LOG = "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl"
        b, S = self.log_batch("first", "early", 3)
        self.env["HAND"] = "2"                                          # while the second clip's early match runs
        r = self.run_patched("first", self.LOG_FIRST)
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        c1, c2, c3 = [v["file"] for v in sorted(db.load(S)["videos"], key=lambda v: v["name"])]
        ran = self.calls()
        self.assertEqual([x for x in ran if x[0] == "compress"],
                         [["compress", f"VID000{i}.mov", [LOG]] for i in (1, 2, 3)])   # the log attached before the first clip
        self.assertIn(["arms", LOG], ran)
        self.assertLess(ran.index(["arms", LOG]), [x[0] for x in ran].index("automatch"))   # decoded before anything is matched
        self.assertEqual([x for x in ran if x[0] != "compress" and x[0] != "arms"],
                         [["automatch", S, c1, "--write"], ["automatch", S, c2, "--write"], ["automatch", S, c3, "--write"],
                          ["automatch", S, c1, c2, c3, "--write"]])
        # the early match of 002 ran before 003 was compressed: its arms were there to see meanwhile
        self.assertLess(ran.index(["automatch", S, c2, "--write"]), ran.index(["compress", "VID0003.mov", [LOG]]))
        got = {(m["video"], m["arm"]): m["offset"] for m in db.load(S)["matches"]}
        self.assertEqual(got, {(c1, 1): 99.0, (c2, 2): 4.0, (c3, 3): 4.0})   # the whole plan's (run 4), 001 as set by hand
        self.assertEqual(db.batches()[-1]["result"], {"clips": ["2026-10-11_001", "2026-10-11_002", "2026-10-11_003"], "logs": [LOG]})
        self.assertFalse(b.exists())
        # each run in the log, with what it matched (the fake writes one arm a clip; 001's was set by hand already)
        self.assertIn("first: automatch 2026-10-11_002: 1 of 1 matched\n", r.stdout)
        self.assertIn("first: automatch 2026-10-11_001, 2026-10-11_002, 2026-10-11_003: 3 of 3 matched\n", r.stdout)

    def test_a_failed_automatch_is_said_and_keeps_the_early_matches(self):
        """2026-12-02: three clips after their log, the batch done with no clip matched, and nothing anywhere said
        why: ingest threw away what its automatch children said and how they ended. Each run is logged with what it
        matched and how it ended. When the batch's whole run fails, the matches the early runs made (taken out for
        that run to replace) are put back, and the batch says the run failed: its exit, the child's own words being
        in the log."""
        b, S = self.log_batch("amfail", "amfail", 2)
        r = self.run_patched("amfail", self.LOG_FIRST + FAIL_WHOLE_RUN)
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        c1, c2 = [v["file"] for v in sorted(db.load(S)["videos"], key=lambda v: v["name"])]
        self.assertEqual(self.calls()[-1], ["automatch", S, c1, c2, "--write"])
        rec = db.batch("amfail")
        self.assertEqual((rec["status"], rec["error"]), ("done", None))
        self.assertEqual(rec["result"]["automatch"], "exit 1")
        got = {(m["video"], m["arm"]): m["offset"] for m in db.load(S)["matches"]}
        self.assertEqual(got, {(c1, 1): 1.0, (c2, 2): 2.0})               # the early runs' (runs 1 and 2), back
        self.assertIn("amfail: automatch 2026-10-11_001, 2026-10-11_002: 0 of 2 matched, failed (exit 1)\n", r.stdout)
        self.assertIn("amfail: the early matches put back: 2026-10-11_001, 2026-10-11_002\n", r.stdout)
        self.assertIn("acroscope: the plan broke", r.stderr)
        self.assertIn("automatch", self.cli("inbox", "--json").stdout)

    def test_a_clip_the_whole_run_matched_keeps_that_match(self):
        """The whole run fails on one clip and matches the other: only the one left with nothing gets its early
        match back."""
        b, S = self.log_batch("amhalf", "amhalf", 2)
        self.env["HALF"] = "1"
        r = self.run_patched("amhalf", self.LOG_FIRST + FAIL_WHOLE_RUN)
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        c1, c2 = [v["file"] for v in sorted(db.load(S)["videos"], key=lambda v: v["name"])]
        got = {(m["video"], m["arm"]): m["offset"] for m in db.load(S)["matches"]}
        self.assertEqual(got, {(c1, 1): 3.0, (c2, 2): 2.0})               # 001 the whole run's, 002 its early run's
        self.assertIn("amhalf: automatch 2026-10-11_001, 2026-10-11_002: 1 of 2 matched, failed (exit 1)\n", r.stdout)
        self.assertIn("amhalf: the early matches put back: 2026-10-11_002\n", r.stdout)

    def test_what_a_child_says_reaches_the_log(self):
        """ingest's children (the decode, automatch) said nothing anywhere: their stderr went to /dev/null. It goes
        where ingest's own lines go (the server's log), and their exit comes back."""
        code = "import sys\nfrom acroscope import ingest\nsys.exit(ingest._cli('automatch', '2026-01-01-none', 'x.mp4', '--write'))"
        r = subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("2026-01-01-none", r.stderr)

    def test_a_bad_clip_does_not_hold_back_the_log(self):
        """2026-11-22: the batch stopped at a clip it could not take, and its log, which came after the clips, stayed
        in the batch with it: no arms, no matches for the clips that went in. Taken first, the log is in, decoded and
        has matched the clips before the bad one; the retry (a good copy put over the bad one) passes the size
        check without the log, which is no longer in the batch, and does not attach it twice. (A clip that cannot be
        read at all is set aside since: the bad one here is one the encoder fails on.)"""
        LOG = "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl"
        b, S = self.log_batch("bad", "bad", 2)
        self.env["FAIL_ENCODE"] = "VID0002.mov"
        r = self.run_patched("bad", self.LOG_FIRST + "\n" + FAIL_ENCODE)
        del self.env["FAIL_ENCODE"]
        self.assertNotEqual(r.returncode, 0)
        db = Db(self.root / "t.db")
        self.assertEqual(db.batches()[-1]["status"], "failed")
        self.assertEqual(db.load(S)["blackbox"], [LOG])
        self.assertTrue((self.data / "blackbox" / LOG).exists())
        self.assertFalse((b / LOG).exists())
        c1 = db.load(S)["videos"][0]["file"]
        self.assertIn(["automatch", S, c1, "--write"], self.calls())
        self.assertEqual([(m["video"], m["arm"]) for m in db.load(S)["matches"]], [(c1, 1)])
        self.assertTrue((b / "VID0002.mov").exists())                    # waits for the retry
        Path(self.env["CALLS"]).unlink()
        make_clip(b / "VID0002.mov")                                     # a good copy is put there, and a new manifest
        man = json.loads((b / ".done").read_text())
        man["files"]["VID0002.mov"] = (b / "VID0002.mov").stat().st_size
        (b / ".done").write_text(json.dumps(man))
        r = self.run_patched("bad", self.LOG_FIRST)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(db.load(S)["blackbox"], [LOG])
        self.assertEqual(sorted(p.name for p in (self.data / "blackbox").iterdir()), [LOG])
        c2 = [v["file"] for v in sorted(db.load(S)["videos"], key=lambda v: v["name"])][1]
        self.assertEqual(self.calls()[-1], ["automatch", S, c2, "--write"])
        self.assertEqual(db.batches()[-1]["status"], "done")
        self.assertEqual(db.batches()[-1]["result"], {"clips": ["2026-10-11_001", "2026-10-11_002"], "logs": [LOG]})   # both runs'
        self.assertFalse(b.exists())

    # ---- #118: a run that stops on a log ----

    # the decode child stood in for: every call noted
    CALLS_NOTED = """import json
def _cli(*a):
    with open(os.environ["CALLS"], "a") as f:
        f.write(json.dumps(a) + "\\n")
    return 0
ingest._cli = _cli
"""

    # a run stops at a log's record: the database refuses it and the run fails, or the server dies there
    STOPS_AT_THE_RECORD = {
        "the database refuses the record": """def record_log(self, *a, **k):
    raise sqlite3.OperationalError("database is locked")
db.Db.record_log = record_log""",
        "the server dies before the record": """def record_log(self, *a, **k):
    os._exit(9)
db.Db.record_log = record_log""",
        "the server dies after the record": """recorded = db.Db.record_log
def record_log(self, *a, **k):
    recorded(self, *a, **k)
    os._exit(9)
db.Db.record_log = record_log""",
    }

    def lone_log(self, batch: str, session: str, log: str, data: bytes = b"H Product:Blackbox flight data recorder\n",
                 manifest: bool = True) -> Path:
        """A batch of one log, with a sidecar and, with `manifest`, a manifest (a marker may be empty)."""
        b = self.data / "inbox" / batch
        b.mkdir(parents=True, exist_ok=True)
        (b / log).write_bytes(data)
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": session}))
        sizes = {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}
        (b / ".done").write_text(json.dumps({"files": sizes}) if manifest else "")
        self.env["CALLS"] = str(self.root / f"calls-{batch}")
        return b

    def logs_held(self) -> list[str]:
        """Every log under the data dir, wherever a run left it."""
        return sorted(str(p.relative_to(self.data)) for p in self.data.rglob("*.bbl"))

    def test_a_log_the_run_stopped_on_is_finished_by_the_retry(self):
        """#118: a log was moved into blackbox/ and recorded after. A run that stopped between the two left a log in
        blackbox/ that no row named and the batch no longer held: the retry failed its size check on a manifest that
        names it, or (no manifest) never saw it, so the dump was not attached to its session nor decoded for it.
        Wherever the run stops, the retry finishes it: the log in blackbox/ once, attached, decoded, the batch's."""
        data = b"H Product:Blackbox flight data recorder\n"
        cases = [(where, patch, manifest) for where, patch in self.STOPS_AT_THE_RECORD.items() for manifest in (True, False)]
        for i, (where, patch, manifest) in enumerate(cases):
            with self.subTest(where, manifest=manifest):
                batch, S, LOG = f"stop{i}", f"2026-10-11-stop{i}", f"BTFL_BLACKBOX_LOG_X_20261011_12000{i}_B.bbl"
                b = self.lone_log(batch, f"stop{i}", LOG, data, manifest)
                r = self.run_patched(batch, self.CALLS_NOTED + patch)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(r.returncode == 9, "dies" in where, r.stderr)
                self.assertEqual(self.calls(), [])                         # stopped before any decode
                r = self.run_patched(batch, self.CALLS_NOTED)
                self.assertEqual(r.returncode, 0, r.stderr)
                db = Db(self.root / "t.db")
                self.assertEqual(db.load(S)["blackbox"], [LOG])
                self.assertEqual([p for p in self.logs_held() if LOG[:-4] in p], [f"blackbox/{LOG}"])   # once, and nowhere else
                self.assertEqual((self.data / "blackbox" / LOG).read_bytes(), data)
                self.assertEqual(self.calls(), [["arms", LOG]])           # decoded for its session
                rec = db.batch(batch)
                self.assertEqual((rec["status"], rec["session"], rec["result"]), ("done", S, {"clips": [], "logs": [LOG]}))
                self.assertFalse(b.exists())
                self.assertFalse((self.data / "originals" / ".ingest" / batch).exists())   # nothing left on root's side

    def test_a_clip_is_matched_to_the_log_the_run_stopped_on(self):
        """The batch a device sends: a clip, a log and a manifest naming both. The run dies on the log; the retry
        has the log attached before the clip is compressed and the clip automatched against it."""
        LOG = "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl"
        b, S = self.log_batch("stopclip", "stopclip", 1)
        r = self.run_patched("stopclip", self.LOG_FIRST + "\n" + self.STOPS_AT_THE_RECORD["the server dies before the record"])
        self.assertEqual(r.returncode, 9, r.stderr)
        self.assertEqual(self.calls(), [])
        r = self.run_patched("stopclip", self.LOG_FIRST)
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        c1 = db.load(S)["videos"][0]["file"]
        ran = self.calls()
        self.assertIn(["compress", "VID0001.mov", [LOG]], ran)
        self.assertIn(["arms", LOG], ran)
        self.assertEqual(ran[-1], ["automatch", S, c1, "--write"])
        self.assertEqual([(m["video"], m["bbl"], m["arm"]) for m in db.load(S)["matches"]], [(c1, LOG, 1)])
        self.assertEqual(self.logs_held(), [f"blackbox/{LOG}"])
        self.assertEqual(db.batch("stopclip")["result"], {"clips": ["2026-10-11_001"], "logs": [LOG]})
        self.assertFalse(b.exists())
        self.assertFalse((self.data / "originals" / ".ingest" / "stopclip").exists())

    def test_a_log_pushed_again_after_the_run_stopped_on_it(self):
        """The run dies on a log, and the batch's log is put there again before the retry. The retry finishes
        the one the run took, then meets the new one as it meets any log: the same dump again is the one file
        kept, another dump under that name is kept beside it. No read of a log is dropped for another."""
        first = b"H the first read\n"
        for i, second in enumerate((first, b"H the second read, whole\n")):
            with self.subTest(same=second == first):
                batch, LOG = f"again{i}", f"BTFL_BLACKBOX_LOG_X_20261011_12000{i}_B.bbl"
                b = self.lone_log(batch, batch, LOG, first)
                r = self.run_patched(batch, self.CALLS_NOTED + self.STOPS_AT_THE_RECORD["the server dies before the record"])
                self.assertEqual(r.returncode, 9, r.stderr)
                self.assertFalse((b / LOG).exists())                         # taken
                self.lone_log(batch, batch, LOG, second)
                r = self.run_patched(batch, self.CALLS_NOTED)
                self.assertEqual(r.returncode, 0, r.stderr)
                db = Db(self.root / "t.db")
                want = {LOG: first} if second == first else {LOG: first, LOG[:-4] + "-2.bbl": second}
                self.assertEqual({p: (self.data / p).read_bytes() for p in self.logs_held() if LOG[:-4] in p},
                                 {f"blackbox/{n}": data for n, data in want.items()})
                self.assertEqual(db.load(f"2026-10-11-{batch}")["blackbox"], list(want))
                self.assertEqual(sorted(db.batch_clips(batch).values()), sorted(want))   # each read the batch's, in its record
                self.assertEqual(set(db.batch_clips(batch)), {LOG} if second == first else {LOG, f"{LOG}/{LOG[:-4]}-2.bbl"})
                self.assertEqual(sorted(db.batch(batch)["result"]["logs"]), sorted(want))
                self.assertEqual(self.calls(), [["arms", n] for n in want])   # each decoded, once
                self.assertFalse((self.data / "originals" / ".ingest" / batch).exists())

    def test_a_log_swapped_for_a_link_is_never_recorded(self):
        """A batch is read as anyone's: a log swapped for a link between the look at the batch and the take is
        refused as it was, and with the record now before the move into blackbox/, before any row names it: no
        link in blackbox/, no log attached, nothing kept on root's side."""
        LOG = "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl"
        b = self.lone_log("swap", "swap", LOG, manifest=False)
        r = self.run_patched("swap", self.CALLS_NOTED + """took = ingest.intake._take
def take(src, dst):
    if src.name.endswith(".bbl"):
        src.unlink()
        os.symlink("/etc/hostname", src)
    return took(src, dst)
ingest.intake._take = take""")
        self.assertIn("swapped for a link", r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual(db.batch("swap")["status"], "failed")
        self.assertEqual(db.batch_clips("swap"), {})
        self.assertFalse(db.exists("2026-10-11-swap") and db.load("2026-10-11-swap")["blackbox"])
        left = sorted(str(p.relative_to(self.data)) for p in self.data.rglob("*") if p.is_symlink() or p.name.endswith(".bbl"))
        self.assertEqual(left, [])
        self.assertEqual(self.calls(), [])

    def test_the_same_dump_again_is_one_file(self):
        """A log that is in blackbox/ already, byte for byte (the dump came with another batch), is not kept
        twice: the batch is given the one there, and that file stays as it is. Another dump under that name is kept
        beside it, one of the very same size too, and is the batch's under the name it has there: in its row,
        attached, decoded. That one again is still one file."""
        LOG, data = "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl", b"H Product:Blackbox flight data recorder\n"
        second, third = LOG[:-4] + "-2.bbl", LOG[:-4] + "-3.bbl"
        longer, same_size = data + b"more\n", data[:-2] + b"!\n"
        first_file = None
        for batch, sent, kept in (("one", data, LOG), ("two", data, LOG), ("three", longer, second),
                                  ("four", same_size, third), ("five", longer, second)):
            with self.subTest(batch):
                self.lone_log(batch, batch, LOG, sent)
                r = self.run_patched(batch, self.CALLS_NOTED)
                self.assertEqual(r.returncode, 0, r.stderr)
                db = Db(self.root / "t.db")
                self.assertEqual(db.load(f"2026-10-11-{batch}")["blackbox"], [kept])
                self.assertEqual(db.batch_clips(batch), {LOG: kept})        # the batch's row: what it sent, what that is here
                self.assertEqual(db.batch(batch)["result"], {"clips": [], "logs": [kept]})
                self.assertEqual((self.data / "blackbox" / kept).read_bytes(), sent)
                self.assertEqual(self.calls(), [["arms", kept]])            # decoded under the name it has here
                self.assertFalse((self.data / "originals" / ".ingest" / batch).exists())
                st = (self.data / "blackbox" / LOG).stat()
                first_file = first_file or (st.st_ino, st.st_nlink)
                self.assertEqual((st.st_ino, st.st_nlink), first_file)      # the first batch's file, under this one name
        self.assertEqual(self.logs_held(), [f"blackbox/{second}", f"blackbox/{third}", f"blackbox/{LOG}"])

    LOG = "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl"
    LOG2, LOG3 = LOG[:-4] + "-2.bbl", LOG[:-4] + "-3.bbl"

    def a_dies_b_runs_a_is_retried(self, mine: bytes, theirs: bytes) -> dict:
        """Batch a's run dies right after its log's record; batch b brings another dump under the same name and is
        ingested whole; then a is retried. What each session has attached then: {batch: {log: its bytes}}. The
        calls noted are the retry's."""
        self.lone_log("a", "a", self.LOG, mine)
        r = self.run_patched("a", self.CALLS_NOTED + self.STOPS_AT_THE_RECORD["the server dies after the record"])
        self.assertEqual(r.returncode, 9, r.stderr)
        self.lone_log("b", "b", self.LOG, theirs)
        r = self.run_patched("b", self.CALLS_NOTED)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.env["CALLS"] = str(self.root / "calls-a-retry")
        r = self.run_patched("a", self.CALLS_NOTED)
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        return {b: {f: (self.data / "blackbox" / f).read_bytes() for f in db.load(f"2026-10-11-{b}")["blackbox"]} for b in ("a", "b")}

    def test_the_name_a_run_recorded_is_no_other_batchs_by_the_retry(self):
        """A run records its log under a counter name (another dump has the plain one) and dies. Before the retry
        another batch brings a third dump under that name. The first batch's log is the one its run recorded, and
        only that: its session never has the other batch's log, nor is that one decoded for it."""
        older, mine, theirs = b"H an older dump under that name\n", b"H batch a\n", b"H batch b, longer\n"
        (self.data / "blackbox").mkdir(parents=True)
        (self.data / "blackbox" / self.LOG).write_bytes(older)
        got = self.a_dies_b_runs_a_is_retried(mine, theirs)
        self.assertEqual(got, {"a": {self.LOG2: mine}, "b": {self.LOG3: theirs}})
        self.assertEqual(self.calls(), [["arms", self.LOG2]])
        db = Db(self.root / "t.db")
        self.assertEqual((db.batch_clips("a"), db.batch_clips("b")), ({self.LOG: self.LOG2}, {self.LOG: self.LOG3}))
        self.assertEqual({p: (self.data / p).read_bytes() for p in self.logs_held()},
                         {f"blackbox/{self.LOG}": older, f"blackbox/{self.LOG2}": mine, f"blackbox/{self.LOG3}": theirs})

    def test_another_dump_of_the_same_name_and_size_costs_no_batch_its_log(self):
        """A run records its log and dies; another dump of the same name and the same size arrives with another
        batch before the retry. Neither is taken for the other: each batch keeps its own bytes."""
        mine, theirs = b"H batch a 12\n", b"H batch b 12\n"
        got = self.a_dies_b_runs_a_is_retried(mine, theirs)
        self.assertEqual(got, {"a": {self.LOG: mine}, "b": {self.LOG2: theirs}})
        self.assertEqual(self.calls(), [["arms", self.LOG]])
        self.assertEqual({p: (self.data / p).read_bytes() for p in self.logs_held()},
                         {f"blackbox/{self.LOG}": mine, f"blackbox/{self.LOG2}": theirs})

    def test_a_log_keeps_the_name_its_run_gave_it(self):
        """A run puts its log beside another dump of that name and dies before the record. That other dump goes (a
        log deleted by hand) before the retry. The log is found where the run put it, by being that very file: it
        is not given the name that came free as a second one."""
        (self.data / "blackbox").mkdir(parents=True)
        (self.data / "blackbox" / self.LOG).write_bytes(b"H an older dump under that name\n")
        self.lone_log("kept", "kept", self.LOG, b"H the batch's\n")
        r = self.run_patched("kept", self.CALLS_NOTED + self.STOPS_AT_THE_RECORD["the server dies before the record"])
        self.assertEqual(r.returncode, 9, r.stderr)
        (self.data / "blackbox" / self.LOG).unlink()
        r = self.run_patched("kept", self.CALLS_NOTED)
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual(db.load("2026-10-11-kept")["blackbox"], [self.LOG2])
        self.assertEqual(self.logs_held(), [f"blackbox/{self.LOG2}"])
        self.assertEqual((self.data / "blackbox" / self.LOG2).stat().st_nlink, 1)

    def test_a_refused_log_leaves_the_ones_before_it_in(self):
        """Two logs, the second swapped for a link as it is taken: the batch fails on it, and the first is in as
        it would be had the second not been there: in blackbox/, attached, the batch's. None waits on root's side."""
        other = self.LOG.replace("120000", "130000")
        b = self.lone_log("pair", "pair", self.LOG, b"H the first\n", manifest=False)
        (b / other).write_bytes(b"H the second\n")
        r = self.run_patched("pair", self.CALLS_NOTED + f"""took = ingest.intake._take
def take(src, dst):
    if src.name == {other!r}:
        src.unlink()
        os.symlink("/etc/hostname", src)
    return took(src, dst)
ingest.intake._take = take""")
        self.assertIn("swapped for a link", r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual(db.batch("pair")["status"], "failed")
        self.assertEqual(db.load("2026-10-11-pair")["blackbox"], [self.LOG])
        self.assertEqual(db.batch_clips("pair"), {self.LOG: self.LOG})
        self.assertEqual(self.logs_held(), [f"blackbox/{self.LOG}"])
        self.assertEqual([p for p in self.data.rglob("*") if p.is_symlink()], [])

    # another ingest beside this one (the CLI run by hand next to the worker) puts a log of its own under the very
    # name this batch's log is on its way to, as any ingest puts one: only where no file is
    LANDS = """theirs = os.path.join(os.environ["ACROSCOPE_DATA"], "blackbox", %r)
def land():
    try:
        with open(theirs, "xb") as f:
            f.write(b"H another ingest's\\n")
    except FileExistsError:
        return
    open(os.environ["CALLS"] + ".landed", "w").close()
"""
    LANDS_AT = {
        "while the record waits for the database": """recorded = db.Db.record_log
def record_log(self, *a, **k):
    land()
    return recorded(self, *a, **k)
db.Db.record_log = record_log""",
        "as the log is put there": """link, once = os.link, []
def linking(src, dst, **k):
    if not once:
        once.append(dst)
        land()
    return link(src, dst, **k)
os.link = linking""",
    }

    def test_a_file_landing_under_the_logs_name_is_not_replaced(self):
        """Neither log replaces the other, whenever the other one lands: both are in blackbox/ with their bytes,
        and the batch's is under the name its row says."""
        for i, (when, patch) in enumerate(self.LANDS_AT.items()):
            with self.subTest(when):
                batch, LOG = f"lands{i}", f"BTFL_BLACKBOX_LOG_X_20261011_12000{i}_B.bbl"
                self.lone_log(batch, batch, LOG, b"H the batch's\n")
                (self.data / "blackbox").mkdir(parents=True, exist_ok=True)
                r = self.run_patched(batch, self.CALLS_NOTED + self.LANDS % LOG + patch)
                self.assertEqual(r.returncode, 0, r.stderr)
                landed = Path(self.env["CALLS"] + ".landed").exists()
                self.assertEqual(landed, "put there" in when)             # the record's wait is no gap any more
                kept = LOG[:-4] + "-2.bbl" if landed else LOG
                db = Db(self.root / "t.db")
                self.assertEqual(db.batch_clips(batch), {LOG: kept})
                self.assertEqual(db.load(f"2026-10-11-{batch}")["blackbox"], [kept])
                self.assertEqual(self.calls(), [["arms", kept]])
                want = {f"blackbox/{kept}": b"H the batch's\n", **({f"blackbox/{LOG}": b"H another ingest's\n"} if landed else {})}
                self.assertEqual({p: (self.data / p).read_bytes() for p in self.logs_held() if LOG[:-4] in p}, want)

    def test_a_held_log_under_a_name_that_is_not_roots_is_refused(self):
        """What waits on root's side of a batch is looked at as what comes out of the inbox is. A log there may have
        a second name, the one a run gave it in blackbox/; one with a name anywhere else, or a link in its place
        (a run killed inside the take, before its look), fails the batch and gets no name in blackbox/."""
        made = {
            "a second name that is not in blackbox/": lambda held, aside: (held.write_bytes(b"H held\n"), os.link(held, aside)),
            "a link": lambda held, aside: (aside.write_bytes(b"H elsewhere\n"), os.symlink(aside, held)),
        }
        for i, (what, make) in enumerate(made.items()):
            with self.subTest(what):
                batch, LOG = f"held{i}", f"BTFL_BLACKBOX_LOG_X_20261011_12000{i}_B.bbl"
                b = self.data / "inbox" / batch
                b.mkdir(parents=True)
                (b / ".done").write_text("")
                held = self.data / "originals" / ".ingest" / batch / "logs" / LOG
                held.parent.mkdir(parents=True)
                (self.data / "aside").mkdir(exist_ok=True)
                make(held, self.data / "aside" / f"{i}.bbl")
                self.env["CALLS"] = str(self.root / f"calls-{batch}")
                r = self.run_patched(batch, self.CALLS_NOTED)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("has 2 links" if "second name" in what else "not a regular file", r.stderr)
                db = Db(self.root / "t.db")
                self.assertEqual((db.batch(batch)["status"], db.batch_clips(batch)), ("failed", {}))
                self.assertFalse((self.data / "blackbox" / LOG).exists() or os.path.lexists(self.data / "blackbox" / LOG))
                self.assertEqual(self.calls(), [])
        with self.subTest("its name in blackbox/, and a third name elsewhere"):
            batch, LOG = "held2", "BTFL_BLACKBOX_LOG_X_20261011_120002_B.bbl"
            self.lone_log(batch, batch, LOG)
            r = self.run_patched(batch, self.CALLS_NOTED + self.STOPS_AT_THE_RECORD["the server dies before the record"])
            self.assertEqual(r.returncode, 9, r.stderr)
            held = self.data / "originals" / ".ingest" / batch / "logs" / LOG
            self.assertTrue(os.path.samefile(held, self.data / "blackbox" / LOG))   # the run gave it its name there
            (self.data / "aside").mkdir(exist_ok=True)
            os.link(held, self.data / "aside" / "2.bbl")
            r = self.run_patched(batch, self.CALLS_NOTED)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("has 3 links", r.stderr)
            db = Db(self.root / "t.db")
            self.assertEqual((db.batch(batch)["status"], db.batch_clips(batch)), ("failed", {}))
            self.assertFalse(db.exists(f"2026-10-11-{batch}") and db.load(f"2026-10-11-{batch}")["blackbox"])
            self.assertEqual(self.calls(), [])

    def test_two_names_for_one_dump_are_both_the_batchs(self):
        """Two of a batch's logs, under two names, can be one file in blackbox/: X.bbl and X-2.bbl the same dump, while
        another dump holds X.bbl there. X-2.bbl comes in first ('-' sorts before '.') and is linked as X-2.bbl; X.bbl
        finds X.bbl taken, and X-2.bbl the same dump. X.bbl is noted as the batch's, and not attached again: the
        retry's size check asks for every name the manifest has, and the pilot may have taken the log out since.
        A read of X.bbl that is noted under its name already keeps that note."""
        OTHER, P, R = b"H another batch's dump\n", b"H this batch's dump\n", b"H a read of its own\n"
        cases = {"the run stops at the decode": (P, "ingest._decode = lambda logs: os._exit(9)"),
                 "the run stops after a record, and the log is taken out": (P, self.STOPS_AT_THE_RECORD["the server dies after the record"]),
                 "X.bbl another dump, then pushed again as X-2.bbl's": (R, "ingest._decode = lambda logs: os._exit(9)")}
        for i, (case, (second, stop)) in enumerate(cases.items()):
            with self.subTest(case):
                batch, S, X = f"two{i}", f"2026-10-11-two{i}", f"BTFL_BLACKBOX_LOG_X_20261011_12000{i}_B.bbl"
                X2, X3 = X[:-4] + "-2.bbl", X[:-4] + "-3.bbl"
                (self.data / "blackbox").mkdir(parents=True, exist_ok=True)
                (self.data / "blackbox" / X).write_bytes(OTHER)
                b = self.lone_log(batch, batch, X, second)
                (b / X2).write_bytes(P)
                (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
                r = self.run_patched(batch, self.CALLS_NOTED + stop)
                self.assertEqual(r.returncode, 9, r.stderr)
                db = Db(self.root / "t.db")
                want = {X2: X2, X: X2 if second == P else X3}
                if "taken out" in case:
                    self.assertEqual(db.batch_clips(batch), {X2: X2})              # stopped after X-2.bbl's record
                    db.detach(S, X2)
                else:
                    self.assertEqual(db.batch_clips(batch), want)
                if second == R:
                    self.lone_log(batch, batch, X, P)                              # X.bbl again, X-2.bbl's dump this time
                r = self.run_patched(batch, self.CALLS_NOTED)
                self.assertEqual(r.returncode, 0, r.stderr)
                db = Db(self.root / "t.db")
                self.assertEqual(db.batch(batch)["status"], "done")
                self.assertEqual(db.batch_clips(batch), want)
                self.assertEqual(db.load(S)["blackbox"], [] if "taken out" in case else sorted(set(want.values())))
                self.assertEqual(db.batch(batch)["result"]["logs"], [] if "taken out" in case else sorted(set(want.values())))
                self.assertEqual(self.calls(), [["arms", f] for f in sorted(set(want.values()))])   # each file decoded once
                held = {p: (self.data / p).read_bytes() for p in self.logs_held() if X[:-4] in p}
                self.assertEqual(held, {f"blackbox/{X}": OTHER, f"blackbox/{X2}": P, **({f"blackbox/{X3}": R} if second == R else {})})

    def test_a_retry_leaves_a_detached_log_detached(self):
        """The run stops after a log's record, and the pilot takes the log out of the session before the retry. The
        retry finishes what is left (root's second name for it) and does not record the log again: a record
        attaches, and that would put back what the pilot took out."""
        LOG, S = "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl", "2026-10-11-detach"
        b = self.lone_log("detach", "detach", LOG)
        r = self.run_patched("detach", self.CALLS_NOTED + self.STOPS_AT_THE_RECORD["the server dies after the record"])
        self.assertEqual(r.returncode, 9, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual(db.load(S)["blackbox"], [LOG])
        db.detach(S, LOG)
        r = self.run_patched("detach", self.CALLS_NOTED)
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual(db.load(S)["blackbox"], [])
        self.assertEqual(db.detached(S), {LOG})
        self.assertEqual(db.batch_clips("detach"), {LOG: LOG})
        self.assertEqual(db.batch("detach")["status"], "done")
        self.assertEqual(self.logs_held(), [f"blackbox/{LOG}"])                 # the log kept, root's second name gone
        self.assertFalse(b.exists())
        self.assertFalse((self.data / "originals" / ".ingest" / "detach").exists())


    # ---- #76: a clip that cannot be read ----

    def test_ffmpegs_own_words(self):
        """What ffprobe or ffmpeg said is in the error, not only its exit status ("returned non-zero exit status 1"
        named no cause on 2026-11-18). A file ffprobe cannot read is Unreadable, still a CalledProcessError for the
        scan and the share, which take it for a clip not there yet."""
        junk = self.root / "junk.mov"
        junk.write_text("not a video")
        with self.assertRaises(video.Unreadable) as e:
            video.probe(junk)
        self.assertIn("Invalid data found when processing input", str(e.exception))
        self.assertIsInstance(e.exception, subprocess.CalledProcessError)
        with self.assertRaises(subprocess.CalledProcessError) as e:
            encode.signal_stats(junk)
        self.assertIn("Invalid data found when processing input", str(e.exception))
        with self.assertRaises(subprocess.CalledProcessError) as e:
            encode.encode(junk, self.root / "out.mp4", [(0.0, 1.0)])
        self.assertIn("Invalid data found when processing input", str(e.exception))
        audio = self.root / "audio.mov"                                  # a file with no picture: no clip either
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono", "-t", "1", str(audio)], check=True)
        with self.assertRaises(video.Unreadable) as e:
            video.probe(audio)
        self.assertIn("no video", str(e.exception))

    def test_an_unreadable_clip_is_set_aside(self):
        """A file nothing can read (not a video, nor an unfinished recording the repair knows) goes into
        trash/<today>/<session>/broken/ under the name it came in with, noted with what ffprobe said (by the clip's
        own name, never the server's folders); the rest of the batch comes in and is numbered as if it had not been
        there, the log is attached and matched, the batch is done. Run again, the batch passes it by."""
        LOG = "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl"
        b, S = self.log_batch("junk", "junk", 2, bad=(1,))
        r = self.run_patched("junk", self.LOG_FIRST)
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        rec = db.batch("junk")
        self.assertEqual((rec["status"], rec["error"]), ("done", None))
        self.assertEqual(rec["result"], {"clips": ["2026-10-11_001"], "logs": [LOG], "broken": ["VID0001.mov"]})
        today = datetime.now(timezone.utc).date().isoformat()
        self.assertEqual((self.data / "trash" / today / S / "broken" / "VID0001.mov").read_bytes(), b"not a video")
        note = db.c.execute("SELECT file, trash, length, error FROM batch_clips WHERE batch = 'junk' AND source = 'VID0001.mov'").fetchone()
        self.assertEqual((note["file"], note["trash"], note["length"]), ("", f"trash/{today}/{S}/broken/VID0001.mov", None))
        self.assertIn("VID0001.mov: Invalid data found when processing input", note["error"])
        self.assertNotIn("/", note["error"])
        c1 = db.load(S)["videos"][0]["file"]
        self.assertEqual([v["name"] for v in db.load(S)["videos"]], ["2026-10-11_001"])
        self.assertIn(["automatch", S, c1, "--write"], self.calls())
        self.assertFalse(b.exists())
        self.assertFalse((self.data / "originals" / ".ingest" / "junk").exists())
        self.assertIn("1 unreadable", self.cli("inbox").stdout)
        self.assertRegex(r.stdout, r"VID0001\.mov: cannot be read \(.*Invalid data found.*\): into trash/")   # the log says which and why

    def test_a_crash_around_an_unreadable_clip_is_finished_by_the_retry(self):
        """Noted before it moves, as a short clip is: a run that dies between the note and the move leaves it staged,
        and the retry moves it into broken/ from the note, the batch done."""
        b = self.data / "inbox" / "junkcrash"
        b.mkdir(parents=True)
        (b / "VID0001.mov").write_bytes(b"\x00" * 1000)
        make_clip(b / "VID0002.mov")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "junk crash"}))
        (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
        r = self.run_patched("junkcrash", """real = os.rename
def rename(src, dst):
    if "/trash/" in str(dst):
        os._exit(9)
    return real(src, dst)
os.rename = rename
ingest._cli = lambda *a: 0""")
        self.assertNotEqual(r.returncode, 0)
        r = self.cli("ingest", "junkcrash")
        self.assertEqual(r.returncode, 0, r.stderr)
        S = "2026-10-11-junk-crash"
        rec = Db(self.root / "t.db").batch("junkcrash")
        self.assertEqual((rec["status"], rec["result"]), ("done", {"clips": ["2026-10-11_001"], "logs": [], "broken": ["VID0001.mov"]}))
        self.assertEqual([p.read_bytes() for p in (self.data / "trash").glob(f"*/{S}/broken/*")], [b"\x00" * 1000])
        self.assertFalse(b.exists())

    def test_an_unfinished_recording_is_rebuilt(self):
        """2026-11-18: the goggles lost power while recording, and the clip had its frames but no index. The complete
        frames are rebuilt into a clip at the DVR's frame rate (the cut-off last one left out), compressed and
        numbered like any other; its original is the file as it came off the card, byte for byte, so a recut
        (which rebuilds it again) or a better repair later starts from what the DVR wrote. The batch says it was
        repaired, the log how."""
        b = self.data / "inbox" / "cut"
        b.mkdir(parents=True)
        broken = make_unfinished(b / "VID0001.mov", 12)
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "cut"}))
        (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
        with self.assertRaises(video.Unreadable):
            video.probe(b / "VID0001.mov")                               # what ffprobe makes of it
        r = self.cli("ingest", "cut")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("rebuilt from 360 frames at 30 fps; the last frame was cut off", r.stderr)
        S = "2026-10-11-cut"
        db = Db(self.root / "t.db")
        [v] = db.load(S)["videos"]
        self.assertEqual(v["name"], "2026-10-11_001")
        self.assertAlmostEqual(v["duration"], 12.0, delta=0.2)
        self.assertEqual((self.data / v["original"]).read_bytes(), broken)
        self.assertEqual(db.batch("cut")["result"], {"clips": ["2026-10-11_001"], "logs": [], "repaired": ["VID0001.mov"]})
        self.assertIn("1 repaired", self.cli("inbox").stdout)
        self.assertFalse(b.exists())
        self.assertFalse((self.data / "originals" / ".ingest" / "cut").exists())
        r = self.cli("recut", S, "001")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertAlmostEqual(json.loads(r.stdout)["duration"], 12.0, delta=0.2)
        self.assertEqual((self.data / v["original"]).read_bytes(), broken)
        self.assertEqual(list((self.data / "originals" / ".ingest").glob("*rebuilt*")), [])     # recut's rebuild gone with it

    def test_an_unfinished_recording_with_no_rate_to_trust_is_set_aside(self):
        """The frame rate is the DVR's settings' only when their picture size is the frames' own and the audio's
        clock agrees with it; otherwise it is not guessed: the clip is set aside, saying why."""
        cases = {
            "no settings": ({"box": False}, "no frame rate: the file carries no settings"),
            "another picture size": ({"settings": {"width": 720, "height": 480}}, "the settings are for 720x480, the frames are 160x120"),
            "a rate the audio does not keep": ({"settings": {"fps": 60}}, "the settings' 60 fps gives"),
        }
        for i, (case, (kw, why)) in enumerate(cases.items()):
            with self.subTest(case):
                b = self.data / "inbox" / f"norate{i}"
                b.mkdir(parents=True)
                make_unfinished(b / "VID0001.mov", 3, **kw)
                (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": f"norate {i}"}))
                (b / ".done").write_text("")
                r = self.cli("ingest", f"norate{i}")
                self.assertEqual(r.returncode, 0, r.stderr)
                db = Db(self.root / "t.db")
                self.assertEqual(db.batch(f"norate{i}")["result"], {"clips": [], "logs": [], "broken": ["VID0001.mov"]})
                error = db.c.execute("SELECT error FROM batch_clips WHERE batch = ?", (f"norate{i}",)).fetchone()["error"]
                self.assertIn("moov atom not found", error)
                self.assertIn(why, error)

    def test_a_passing_failure_is_no_unreadable_clip(self):
        """ffprobe killed, or the rebuild's write failing, says nothing about the clip: the batch fails and waits for
        its retry, the clip back in the batch, nothing set aside; the retry brings it in. A rebuilt clip whose encode
        fails leaves no rebuilt file behind."""
        b = self.data / "inbox" / "pass"
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov")
        make_unfinished(b / "VID0002.mov", 10)
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "pass"}))
        (b / ".done").write_text("")
        r = self.run_patched("pass", """real = video.probe
def probe(p, *a, **k):
    if p.name == "VID0001.mov":
        raise video.Failed(-9, ["ffprobe"], "", "")
    return real(p, *a, **k)
video.probe = probe""")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(Db(self.root / "t.db").batch("pass")["status"], "failed")
        self.assertEqual(list((self.data / "trash").glob("*/*/*/*")) if (self.data / "trash").exists() else [], [])
        self.env["FAIL_ENCODE"] = "VID0002.mov"
        r = self.run_patched("pass", FAIL_ENCODE)
        del self.env["FAIL_ENCODE"]
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(list((self.data / "originals" / ".ingest" / "pass").glob("repaired/*")), [])
        self.assertEqual(list((self.data / "trash").glob("*/*/*/*")) if (self.data / "trash").exists() else [], [])
        r = self.cli("ingest", "pass")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(Db(self.root / "t.db").batch("pass")["result"],
                         {"clips": ["2026-10-11_001", "2026-10-11_002"], "logs": [], "repaired": ["VID0002.mov"]})

    def test_a_clip_ffprobe_could_not_look_at_stays_in_its_batch(self):
        """ffprobe ends above 0 for the server's own reasons too (no memory, a disk that gives an error, an ffprobe
        that never started), and a good clip was set aside as unreadable for it: its batch done, the server said to
        have the clip, the trash letting it go 90 days on. Such an end says nothing of the clip. The batch fails and
        says so by the clip's name, nothing is set aside, the clip waits on the server's side of the batch and is
        on its way, not had; the try that finds ffprobe well brings it in."""
        b = self.data / "inbox" / "look"
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "look"}))
        (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
        clip, mine = (b / "VID0001.mov").read_bytes(), fingerprints.of(b / "VID0001.mov")
        taken = self.data / "originals" / ".ingest" / "look" / "taken" / "VID0001.mov"
        self.standin()
        ends = {"no memory": ("1", "Cannot allocate memory", "{}"),
                "a disk that gives an error": ("1", "Input/output error", "{}"),
                "an error said, and an end as if all were well": ("0", "Input/output error", '{"streams": [], "format": {}}'),
                "never started": ("127", "", ""),
                "killed behind a wrapper": ("137", "", ""),
                "an end above 0 without a word": ("1", "", "{}"),
                "killed": ("KILL", "", ""),
                "an end that looks well with nothing said at all": ("0", "", "")}
        for case, (code, says, out) in ends.items():
            with self.subTest(case):
                self.env.update(STANDIN_FOR="VID0001.mov", STANDIN_EXIT=code, STANDIN_SAYS=says, STANDIN_OUT=out)
                r = self.cli("ingest", "look")
                self.assertNotEqual(r.returncode, 0)
                db = Db(self.root / "t.db")
                rec = db.batch("look")
                self.assertEqual((rec["status"], rec["result"]), ("failed", None))
                # in the pilot's words, by the clip's own name: what happened, whose trouble it is, what comes next
                self.assertIn("VID0001.mov: the server could not look at it, which says nothing of the clip: it is kept, and the "
                              "next try looks again (a clip that every try ends on like this may be damaged after all)", rec["error"])
                self.assertTrue(rec["error"].startswith("Failed: ffprobe") and rec["error"].endswith(f"; VID0001.mov: {says}" if says else ""), rec["error"])
                # what a device is told of it is the start of it, cut: what it means for the clip is said whole
                from acroscope.ingest import drop
                self.assertIn("VID0001.mov: " + ingest.NOT_LOOKED_AT, drop._public({"error": rec["error"] + " and more of ffprobe's own words" * 20})["error"])
                self.assertNotIn(str(self.root), rec["error"])
                self.assertEqual(sorted((self.data / "trash").rglob("*")) if (self.data / "trash").exists() else [], [])
                self.assertEqual(taken.read_bytes(), clip)
                self.assertEqual((db.batch_clips("look"), db.fingerprints([mine])), ({}, {mine: "arriving"}))
        self.env["STANDIN_FOR"] = ""
        r = self.cli("ingest", "look")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual((db.batch("look")["status"], db.batch("look")["result"]), ("done", {"clips": ["2026-10-11_001"], "logs": []}))
        [v] = db.load("2026-10-11-look")["videos"]
        self.assertEqual((self.data / v["original"]).read_bytes(), clip)
        self.assertEqual(db.fingerprints([mine]), {mine: "have"})
        self.assertFalse((self.data / "trash").exists())

    def test_a_clip_ffprobe_cannot_read_is_still_set_aside_and_an_unfinished_one_rebuilt(self):
        """What ffprobe says of the clip itself stands, through the same stand-in: a file that is no video goes into
        broken/, a recording that never finished is rebuilt, the good clip beside them comes in, the batch is done."""
        b = self.data / "inbox" / "kinds"
        b.mkdir(parents=True)
        (b / "VID0001.mov").write_text("not a video")
        make_unfinished(b / "VID0002.mov", 10)
        make_clip(b / "VID0003.mov")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "kinds"}))
        (b / ".done").write_text("")
        self.standin()
        # ffprobe's own words for a file with no index, by the stand-in: the end a damaged clip gets
        self.env.update(STANDIN_FOR="VID0001.mov", STANDIN_EXIT="1", STANDIN_SAYS="Invalid data found when processing input", STANDIN_OUT="{}")
        r = self.cli("ingest", "kinds")
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = Db(self.root / "t.db").batch("kinds")
        self.assertEqual((rec["status"], rec["result"]), ("done", {"clips": ["2026-10-11_001", "2026-10-11_002"], "logs": [],
                                                                    "broken": ["VID0001.mov"], "repaired": ["VID0002.mov"]}))

    def test_a_word_that_sets_a_clip_aside_is_checked_before_it_is_acted_on(self):
        """ffprobe names the server's trouble only when its first read fails. A read that fails after that comes out
        as a word on the data ("moov atom not found") or as an answer with a wrong length, and a good clip went into
        broken/ or short/ on it, its batch done and the clip said to be held. Such a word is checked first: the
        server reads the file whole, and looks a second time. A failure that passed says another thing then, and a
        disk that does not give the bytes says so to the server's own read. Either fails the batch, the clip kept."""
        short = json.dumps({"streams": [{"codec_name": "mjpeg", "width": 320, "height": 240, "r_frame_rate": "90000/1"}], "format": {"duration": "0.200000"}})
        bad_disk = """real = open
class Bad:
    def __init__(self, f): self.f = f
    def __enter__(self): return self
    def __exit__(self, *a): self.f.close()
    def read(self, n=-1): raise OSError(5, "Input/output error")
ingest.open = lambda p, *a, **k: Bad(real(p, *a, **k)) if str(p).endswith("/taken/VID0001.mov") else real(p, *a, **k)"""
        self.standin()
        for i, (case, (code, says, out, once, patch, why, trash)) in enumerate({
                "unreadable, said once": ("1", "Invalid data found when processing input", "{}", True, "", "two looks at it said two things: cannot be read, then kept (LONG s)", "broken"),
                "too short, said once": ("0", "", short, True, "", "two looks at it said two things: too short (0.2 s), then kept (LONG s)", "short"),
                "unreadable every time, on a disk that does not give the bytes": ("1", "Invalid data found when processing input", "{}", False, bad_disk,
                                                                                    "Input/output error, as the server read the file whole", "broken"),
                "too short every time, on such a disk": ("0", "", short, False, bad_disk, "Input/output error, as the server read the file whole", "short")}.items()):
            with self.subTest(case):
                batch = f"sure{i}"
                b = self.data / "inbox" / batch
                b.mkdir(parents=True)
                make_clip(b / "VID0001.mov")
                (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": batch}))
                (b / ".done").write_text("")
                clip, mine = (b / "VID0001.mov").read_bytes(), fingerprints.of(b / "VID0001.mov")
                self.env.update(ACROSCOPE_DB=str(self.root / f"s{i}.db"), STANDIN_FOR="/taken/VID0001.mov", STANDIN_EXIT=code, STANDIN_SAYS=says, STANDIN_OUT=out,
                                STANDIN_ONCE=str(self.root / f"once{i}") if once else "")
                r = self.run_patched(batch, patch)
                db = Db(self.root / f"s{i}.db")
                rec = db.batch(batch)
                self.assertEqual((r.returncode != 0, rec["status"], rec["result"]), (True, "failed", None), r.stdout + r.stderr)
                import re
                self.assertRegex(rec["error"], re.escape(f"VID0001.mov: {ingest.NOT_LOOKED_AT}; VID0001.mov: {why}").replace("LONG", r"13\.\d+"))
                self.assertNotIn(str(self.root), rec["error"])
                self.assertFalse((self.data / "trash").exists())                 # not into {trash}/, where it went
                self.assertEqual((self.data / "originals" / ".ingest" / batch / "taken" / "VID0001.mov").read_bytes(), clip)
                self.assertEqual((db.batch_clips(batch), db.fingerprints([mine])), ({}, {mine: "arriving"}))
                self.env["STANDIN_FOR"] = ""                                     # the disk is well again
                r = self.cli("ingest", batch)
                self.assertEqual(r.returncode, 0, r.stderr)
                rec = Db(self.root / f"s{i}.db").batch(batch)                    # and nothing of the wrong word was kept for this try
                self.assertEqual((rec["status"], rec["result"]), ("done", {"clips": ["2026-10-11_001"], "logs": []}))
                shutil.rmtree(self.data / "originals")
                shutil.rmtree(self.data / "videos")

    def test_a_clip_no_try_can_look_at_holds_back_what_comes_after_it(self):
        """The price of not judging in doubt: a clip damaged so that ffprobe speaks of the server's memory (a count
        in its index read as a size no machine has) ends every try this way. The clips before it are in, it and the
        ones after it wait, the batch stays failed and says which clip, and nothing is called held that is not."""
        b = self.data / "inbox" / "held"
        b.mkdir(parents=True)
        for n in (1, 2, 3):
            make_clip(b / f"VID000{n}.mov")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "held"}))
        (b / ".done").write_text(json.dumps({"files": {f.name: f.stat().st_size for f in b.iterdir() if not f.name.startswith(".")}}))
        mine = fingerprints.of(b / "VID0001.mov")                            # the three are one recording, copied
        self.standin()
        self.env.update(STANDIN_FOR="VID0002.mov", STANDIN_EXIT="1", STANDIN_SAYS="Cannot allocate memory", STANDIN_OUT="{}")
        for _ in range(2):
            self.assertNotEqual(self.cli("ingest", "held").returncode, 0)
            db = Db(self.root / "t.db")
            rec = db.batch("held")
            self.assertEqual((rec["status"], rec["result"]), ("failed", {"clips": ["2026-10-11_001"], "logs": []}))
            self.assertEqual(rec["error"], f"Failed: ffprobe exited 1: VID0002.mov: {ingest.NOT_LOOKED_AT}; VID0002.mov: Cannot allocate memory")
            self.assertEqual(sorted(p.name for p in b.iterdir()), [".done", "VID0003.mov", "import.json"])
            self.assertEqual(sorted(db.batch_clips("held")), ["VID0001.mov"])
            self.assertEqual(db.fingerprints([mine]), {mine: "arriving"})    # the first is in, its batch not done: not had yet
        self.assertFalse((self.data / "trash").exists())

    def test_an_unfinished_recording_ffprobe_could_not_check_rebuilt_is_no_broken_clip(self):
        """A recording that never finished is rebuilt, and the rebuilt file read back by ffprobe. When that look fails
        for the server's reasons the recording was set aside ("ffprobe cannot read it rebuilt"), the only copy of a
        flight among what nobody looks at. It fails the batch like the first look does, and the retry rebuilds it."""
        b = self.data / "inbox" / "again"
        b.mkdir(parents=True)
        make_unfinished(b / "VID0001.mov", 10)
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "again"}))
        (b / ".done").write_text("")
        self.standin()
        self.env.update(STANDIN_FOR="/repaired/VID0001.mov", STANDIN_EXIT="1", STANDIN_SAYS="Cannot allocate memory", STANDIN_OUT="{}")
        r = self.cli("ingest", "again")
        self.assertNotEqual(r.returncode, 0)
        rec = Db(self.root / "t.db").batch("again")
        self.assertEqual((rec["status"], rec["result"]), ("failed", None))
        self.assertEqual(rec["error"], f"Failed: ffprobe exited 1: VID0001.mov: {ingest.NOT_LOOKED_AT}; VID0001.mov: Cannot allocate memory")
        self.assertFalse((self.data / "trash").exists())
        self.env["STANDIN_FOR"] = ""
        r = self.cli("ingest", "again")
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = Db(self.root / "t.db").batch("again")
        self.assertEqual((rec["status"], rec["result"]), ("done", {"clips": ["2026-10-11_001"], "logs": [], "repaired": ["VID0001.mov"]}))

    def test_a_long_named_unreadable_clip_is_noted_without_the_servers_folders(self):
        """ffprobe's lines are cut to a length before they are noted: the clip's path is replaced by its name before
        that, so a long name leaves none of the server's folders in the note."""
        name = "VID" + "x" * 190 + ".mov"
        b = self.data / "inbox" / "long"
        b.mkdir(parents=True)
        (b / name).write_text("not a video")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "long"}))
        (b / ".done").write_text("")
        r = self.cli("ingest", "long")
        self.assertEqual(r.returncode, 0, r.stderr)
        error = Db(self.root / "t.db").c.execute("SELECT error FROM batch_clips WHERE batch = 'long'").fetchone()["error"]
        self.assertIn(name, error)
        self.assertNotIn("/", error)

    def test_a_short_unfinished_recording_goes_with_the_short_ones(self):
        """2026-11-30: half a second of static, unfinished. Rebuilt, it is too short to keep: the rebuilt clip goes
        into short/ (it plays there, and the Bin can bring it back), the bytes the DVR left go."""
        b = self.data / "inbox" / "blip"
        b.mkdir(parents=True)
        make_unfinished(b / "VID0001.mov", 1)
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "blip"}))
        (b / ".done").write_text("")
        r = self.cli("ingest", "blip")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual(db.batch("blip")["result"], {"clips": [], "logs": [], "short": ["VID0001.mov"], "repaired": ["VID0001.mov"]})
        [binned] = (self.data / "trash").glob("*/2026-10-11-blip/short/VID0001.mov")
        self.assertAlmostEqual(video.probe(binned)["duration"], 1.0, delta=0.1)
        self.assertEqual(list((self.data / "trash").glob("*/*/broken")), [])
        self.assertFalse((self.data / "originals" / ".ingest" / "blip").exists())

class RepairTest(unittest.TestCase):
    """The rebuild on its own (#76): what it takes for an unfinished recording, what it refuses, and how fast."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)                                 # after a test's own cleanups (a folder made writable again)
        self.root = Path(self.tmp.name)

    def refused(self, data: bytes, why: str):
        src = self.root / "in.mov"
        src.write_bytes(data)
        with self.assertRaises(repair.NotRepairable) as e:
            repair.rebuild(src, self.root / "out.mov")
        self.assertIn(why, str(e.exception))
        self.assertNotIn(str(self.root), str(e.exception))                # by the clip's name, never the server's folders
        self.assertFalse((self.root / "out.mov").exists())

    def test_what_is_no_unfinished_recording_is_refused(self):
        """Each shape the rebuild does not know, refused saying which."""
        good = make_unfinished(self.root / "good.mov", 2)
        ftyp = struct.pack(">I4s4sI4s", 20, b"ftyp", b"qt  ", 0x20050300, b"qt  ")
        at = good.index(b"mdat") + 4
        one = make_unfinished(self.root / "one.mov", 1 / 30)                         # a frame, and a half one
        cases = {
            "empty": (b"", "the file is empty"),
            "no ftyp first": (good[20:], "no ftyp first"),
            "its index there": (ftyp + struct.pack(">I4s", 8, b"moov") + good[20:], "it has its index (moov)"),
            "an mdat that ends": (good[:at - 8] + struct.pack(">I4s", 16, b"mdat") + good[at:], "its mdat ends inside the file"),
            "no frame near the mdat's start": (good[:at] + bytes(70 * 1024) + good[at:], "no JPEG frame at the start of the mdat"),
            "one frame": (one, "1 complete frame in it"),
            "no picture size": (make_unfinished(self.root / "z.mov", 2, settings={"width": 0, "height": 0})
                                .replace(b"\xff\xc0\x00\x11\x08\x00\x78\x00\xa0", b"\xff\xc0\x00\x11\x08\x00\x00\x00\x00"), "0 wide or high"),
            "a picture ffmpeg will not write": (make_unfinished(self.root / "w.mov", 2, settings={"width": 65535, "height": 65535})
                                                .replace(b"\xff\xc0\x00\x11\x08\x00\x78\x00\xa0", b"\xff\xc0\x00\x11\x08\xff\xff\xff\xff"),
                                                "ffmpeg could not write its frames"),
        }
        self.assertIn(b"\xff\xc0\x00\x11\x08\x00\x78\x00\xa0", good)                   # the frames' 160x120, as ffmpeg writes it
        for fps in (0, 241):
            cases[f"{fps} fps"] = (make_unfinished(self.root / f"r{fps}.mov", 2, settings={"fps": fps}), f"no frame rate: the settings say {fps}")
        for case, (data, why) in cases.items():
            with self.subTest(case):
                self.refused(data, why)

    def test_the_rate_is_trusted_only_when_the_audio_keeps_it(self):
        """No audio clock to check the settings' rate against (no chunk size in them, or gaps that are no whole
        chunks): nothing is guessed. A 30 fps recording whose settings say 60 is never rebuilt at 60."""
        stray = lambda d: d.replace(b"\xff\xd9\x00\x00", b"\xff\xd9\x07\x00\x00", 1)  # a byte more after the first frame
        for case, (settings, edit, audio) in {
                "no chunk size (bits 0)": ({"fps": 60, "bits": 0}, None, bytes(1280)),
                "no sample rate": ({"fps": 60, "rate": 0}, None, bytes(1280)),
                "a gap of no whole chunks": ({"fps": 60}, stray, bytes(1280)),
                "a gap of no whole chunks, the rate right": ({}, stray, bytes(1280)),
                "a chunk so long any rate passes": ({"fps": 60, "rate": 1, "samples": 10 ** 6}, None, b"")}.items():
            with self.subTest(case):
                data = make_unfinished(self.root / "in.mov", 4, settings=settings, audio=audio)
                self.refused(edit(data) if edit else data, "audio")

    def test_a_recording_that_dropped_frames_is_rebuilt(self):
        """A DVR that dropped a frame or two falls behind the audio's clock by a little: still the settings' rate.
        Behind by more than SLIP of its time (as much as the aligner allows a clock), or ahead of the audio at all, is
        no rate to trust: dropped frames beyond that, or settings a frame a second off (24 for 25, 25 for 24)."""
        src, dst = self.root / "in.mov", self.root / "out.mov"
        make_unfinished(src, 12, drop=200)
        r = repair.rebuild(src, dst)
        self.assertEqual((r["frames"], r["fps"]), (359, 30))
        self.assertAlmostEqual(r["duration"], 359 / 30, delta=0.04)
        make_unfinished(src, 30, settings={"rate": 31800})                # the audio's clock 0.6 % slow: the video behind
        self.assertEqual(repair.rebuild(src, dst)["frames"], 900)
        for case, (seconds, fps, kw) in {"the audio's clock 0.6 % fast: the video ahead": (30, 30, {"settings": {"rate": 32200}}),
                                         "4 % of the frames dropped": (12, 30, {"drop": 25}),
                                         "25 fps said for 24": (10, 24, {"settings": {"fps": 25}}),
                                         "24 fps said for 25": (10, 25, {"settings": {"fps": 24}})}.items():
            with self.subTest(case):
                make_unfinished(src, seconds, fps=fps, **kw)
                with self.assertRaises(repair.NotRepairable) as e:
                    repair.rebuild(src, dst)
                self.assertIn("the audio between the frames", str(e.exception))

    def test_a_false_frame_start_in_the_sound_is_passed_by(self):
        """Real sound between the frames can hold bytes that look like a frame's start; one is no frame unless it
        has the frames' picture size before its scan. Every frame comes through whole and decodes, and the
        rebuild says the sound was left out."""
        other = b"\xff\xd8\xff\xc0\x00\x0b\x08\x00\x10\x00\x10\x01\x01\x11\x00\xff\xda\x00\x08"   # a 16x16 picture's start
        sound = b"\x11" * 100 + b"\xff\xd8\xff\xda\x00\x08" + b"\x22" * 200 + other + b"\x33" * (1280 - 306 - len(other))
        src, dst = self.root / "in.mov", self.root / "out.mov"
        make_unfinished(src, 4, audio=sound)
        r = repair.rebuild(src, dst)
        self.assertEqual((r["frames"], r["fps"], r["cut"], r["sound"]), (120, 30, True, True))
        self.assertEqual(repair.said(r), "not finalised (the recording stopped without its index): rebuilt from 120 frames "
                                         "at 30 fps; the last frame was cut off; its sound left out")
        packets = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries", "stream=nb_read_packets",
                                  "-of", "csv=p=0", str(dst)], capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(packets, "120")
        decode = subprocess.run(["ffmpeg", "-v", "error", "-i", str(dst), "-f", "null", "-"], capture_output=True, text=True)
        self.assertEqual(decode.stderr, "")
        make_unfinished(src, 1)                                          # silence: nothing left out
        silent = repair.rebuild(src, dst)
        self.assertEqual((silent["sound"], repair.said(silent).endswith("cut off")), (False, True))

    def test_sound_full_of_false_starts_comes_through_whole(self):
        """A quiet room's sound has 'FF D8 FF' about 80 times a second; a recording of minutes has thousands. None
        refuses the recording or loses a frame, near its end neither (one whose markers run past the end is no
        frame, and the frames after it are still found)."""
        rng = __import__("random").Random(2)
        noise = bytes(rng.randrange(1, 255) for _ in range(1280 - 24))
        sound = noise[:300] + b"\xff\xd8\xff\x00" + noise[300:600] + b"\xff\xd8\xff\xdd\xff\x14" + noise[600:900] \
            + b"\xff\xd8\xff\xe0\x00\x10" + noise[900:] + b"\xff\xd8\xff\xfe\x00\x02\x00\x01"
        self.assertEqual(len(sound), 1280)
        src, dst = self.root / "in.mov", self.root / "out.mov"
        make_unfinished(src, 20, audio=sound)
        r = repair.rebuild(src, dst)
        self.assertEqual((r["frames"], r["fps"], r["cut"], r["sound"]), (600, 30, True, True))
        make_unfinished(src, 4, audio=sound, cut=False)                  # the last frame whole, sound after it
        r = repair.rebuild(src, dst)
        self.assertEqual((r["frames"], r["cut"]), (120, False))
        offset = struct.pack("<640h", *(round(rng.gauss(-40, 8)) for _ in range(640)))   # a mic a little off zero
        self.assertGreater(offset.count(b"\xff\xd8\xff"), 20)
        make_unfinished(src, 10, audio=offset)
        r = repair.rebuild(src, dst)
        self.assertEqual((r["frames"], r["cut"]), (300, True))

    def test_a_crafted_file_is_refused_in_time(self):
        """A batch is read as anyone's: a file of frame starts that never end, or of headers that walk on and on,
        is refused in a second or two, never minutes (one scan stalls the batches, the scan and housekeeping)."""
        head = struct.pack(">I4s4sI4s", 20, b"ftyp", b"qt  ", 0x20050300, b"qt  ") + struct.pack(">I4s", 8, b"wide") + struct.pack(">I4s", 0, b"mdat")
        sof = b"\xff\xc0\x00\x0b\x08\x00\x10\x00\x10\x01\x01\x11\x00"            # a 16x16 picture
        none = "starts of a frame that are none"
        for case, (body, why) in {"scans with no picture": (b"\xff\xd8\xff\xda\x00\x02" * 200_000, none),
                                  "frames that never end": ((b"\xff\xd8" + sof + b"\xff\xda\x00\x02") * 60_000, "0 complete frames"),
                                  "headers that walk on and on": (b"\xff\xd8" + b"\xff\xe0\x00\x04\xff\xd8" * 200_000 + bytes(8), none),
                                  "fill without end": ((b"\xff\xd8" + b"\xff" * 998) * 1200, "0 complete frames"),
                                  "frames too small to be any": ((b"\xff\xd8" + sof + b"\xff\xda\x00\x02\xff\xd9") * 200_000, none)}.items():
            with self.subTest(case):
                t = time.monotonic()
                src = self.root / "in.mov"
                src.write_bytes(head + body)
                with self.assertRaises(repair.NotRepairable) as e:
                    repair.rebuild(src, self.root / "out.mov")
                self.assertIn(why, str(e.exception))
                self.assertLess(time.monotonic() - t, 3)

    def test_only_the_settings_are_read(self):
        """The settings box is read for the nine numbers it holds, however big it is (a crafted one of hundreds of
        megabytes read whole took gigabytes)."""
        data = make_unfinished(self.root / "in.mov", 2)
        big = struct.pack(">I4s", 142 + 8 * 2 ** 20, b"free") + data[28:162] + bytes(8 * 2 ** 20)
        src = self.root / "big.mov"
        src.write_bytes(data[:20] + big + data[162:])
        import mmap
        with open(src, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            self.assertEqual(repair._boxes(m, len(m))[1], (160, 120, 30, 200, 2, 32000, 16, 1, 640))
        self.assertEqual(repair.rebuild(src, self.root / "out.mov")["frames"], 60)

    @unittest.skipIf(os.geteuid() == 0, "root writes into a folder it may not")
    def test_a_failed_write_is_no_broken_clip(self):
        """ffmpeg could not write the rebuilt file (a full disk, a folder it may not write): the batch fails and its
        retry rebuilds it, never set aside as unreadable for that. A rebuilt file ffprobe then cannot read is the
        clip's fault: not repairable, and nothing of it left."""
        src = self.root / "in.mov"
        make_unfinished(src, 2)
        ro = self.root / "ro"
        ro.mkdir()
        ro.chmod(0o500)
        self.addCleanup(ro.chmod, 0o700)
        with self.assertRaises(video.Failed) as e:
            repair.rebuild(src, ro / "out.mov")
        self.assertNotIsInstance(e.exception, repair.NotRepairable)
        dst = self.root / "out.mov"
        real = video.probe
        def probe(p, *a, **k):
            if p == dst:
                raise video.Unreadable(1, ["ffprobe"], "", f"{p}: moov atom not found")
            return real(p, *a, **k)
        video.probe = probe
        self.addCleanup(setattr, video, "probe", real)
        with self.assertRaises(repair.NotRepairable) as e:
            repair.rebuild(src, dst)
        self.assertNotIn(str(self.root), str(e.exception))
        self.assertFalse(dst.exists())

    def test_ffmpeg_killed_is_no_broken_clip(self):
        """ffmpeg killed while it writes (the OOM killer, a stop) says nothing: the server's, the batch's retry."""
        bin_ = self.root / "bin"
        bin_.mkdir()
        (bin_ / "ffmpeg").write_text("#!/bin/sh\nkill -9 $$\n")
        (bin_ / "ffmpeg").chmod(0o755)
        src = self.root / "in.mov"
        make_unfinished(src, 2)
        path = os.environ["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", path)
        os.environ["PATH"] = f"{bin_}:{path}"
        with self.assertRaises(video.Failed) as e:
            repair.rebuild(src, self.root / "out.mov")
        self.assertNotIsInstance(e.exception, repair.NotRepairable)
        self.assertEqual(e.exception.returncode, -9)

    def test_what_ffprobe_says(self):
        """ffprobe killed (by a signal: the OOM killer) says nothing of the file: a failure, not an unreadable file.
        One that finds a picture but no duration in it reads none, and says so without calling it an exit."""
        clip = self.root / "c.mov"
        clip.write_bytes(b"x")
        real = video.subprocess.run
        self.addCleanup(setattr, video.subprocess, "run", real)
        video.subprocess.run = lambda cmd, **k: subprocess.CompletedProcess(cmd, -9, "", "")
        with self.assertRaises(video.Failed) as e:
            video.probe(clip)
        self.assertNotIsInstance(e.exception, video.Unreadable)
        video.subprocess.run = lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, json.dumps(
            {"streams": [{"codec_name": "mjpeg", "width": 1, "height": 1, "r_frame_rate": "30/1"}], "format": {}}), "")
        with self.assertRaises(video.Unreadable) as e:
            video.probe(clip)
        self.assertIn("no video stream with a duration in it", str(e.exception))
        self.assertNotIn("exited 0", str(e.exception))
        self.assertTrue(video.server_side("[out#0/mov] Error writing trailer: No space left on device"))
        self.assertFalse(video.server_side("[mov @ 0x1] dimensions not set; Could not write header"))


    def test_an_end_that_says_nothing_of_the_file(self):
        """ffprobe's end is a word on the file only when it looked at it. Killed, never started (the shell's and the
        loader's exits, 126 to 159), an end above 0 without a word, words that name the server's own trouble (its
        memory, its disk, its file handles, a mount that went), or an end as if all were well with no answer in it:
        each is a failure, never an unreadable file. Its own words on what is in the file make it unreadable, with
        whatever exit of its own: ffmpeg's are an error's number cut to a byte."""
        clip = self.root / "c.mov"
        clip.write_bytes(b"x")
        real, kept = video.subprocess.run, video.cache
        self.addCleanup(setattr, video.subprocess, "run", real)
        self.addCleanup(setattr, video, "cache", kept)
        video.cache = lambda *parts: self.root.joinpath("cache", *parts)     # what a look keeps, where the test sees it

        def ends(code: int, out: str = "{}", said: str = ""):
            video.subprocess.run = lambda cmd, **k: subprocess.CompletedProcess(cmd, code, out, said)
        nothing = {"streams": [], "format": {}}
        for case, end in {
                "no memory": (1, "{}", f"{clip}: Cannot allocate memory"),
                "a disk error": (1, "{}", f"{clip}: Input/output error"),
                "no file handle left": (1, "{}", f"{clip}: Too many open files"),
                "not allowed to read it": (1, "{}", f"{clip}: Permission denied"),
                "the file is not there": (1, "{}", f"{clip}: No such file or directory"),
                "a mount that went": (1, "{}", f"{clip}: Stale file handle"),
                "a mount that does not answer": (1, "{}", f"{clip}: Connection timed out"),
                "a mount cut off": (1, "{}", f"{clip}: Transport endpoint is not connected"),
                "no thread to be had": (245, "", "[out#0/mov @ 0x1] pthread_create() failed: Resource temporarily unavailable"),
                "not a word": (1, "{}", ""),
                "only an empty line": (1, "{}", " \n"),
                "not to be run": (126, "", ""),
                "never started": (127, "", "ffprobe: error while loading shared libraries: libavdevice.so.61: failed to map segment from shared object"),
                "killed behind a wrapper": (137, "", ""),
                "the last of the shell's exits": (159, "{}", f"{clip}: Invalid data found when processing input"),
                "killed": (-9, "", ""),
                "no answer": (0, "", ""),
                "half an answer": (0, '{"streams": [', ""),
                "an answer that is no object": (0, "[]", ""),
                "the server's trouble said, and an end as if all were well": (0, json.dumps(nothing), f"{clip}: Input/output error"),
                "the same, with a picture found": (0, json.dumps({"streams": [{"codec_name": "mjpeg", "width": 1, "height": 1, "r_frame_rate": "30/1"}],
                                                                  "format": {"duration": "2.0"}}), f"{clip}: Input/output error")}.items():
            with self.subTest(case):
                ends(*end)
                with self.assertRaises(video.Failed) as e:
                    video.probe(clip)
                self.assertNotIsInstance(e.exception, video.Unreadable)
                self.assertIsInstance(e.exception, subprocess.CalledProcessError)   # what the scan takes for a clip not there yet
                self.assertFalse((self.root / "cache").exists())              # and nothing is kept of such a look
        for case, end in {
                "no index": (1, "{}", f"[mov,mp4,m4a,3gp,3g2,mj2 @ 0x1] moov atom not found\n{clip}: Invalid data found when processing input"),
                "ends too soon": (1, "{}", f"{clip}: End of file"),
                "an index nothing can be made of": (0, json.dumps(nothing), ""),
                "a frame rate of 1/0": (0, json.dumps({"streams": [{"codec_name": "mjpeg", "r_frame_rate": "1/0"}], "format": {"duration": "2.0"}}), ""),
                "a length that is no number": (0, json.dumps({"streams": [{"codec_name": "mjpeg", "r_frame_rate": "30/1"}], "format": {"duration": "N/A"}}), ""),
                "the last exit below the shell's": (125, "{}", f"{clip}: Invalid data found when processing input"),
                "the first above them": (160, "{}", f"{clip}: Invalid data found when processing input"),
                "ffmpeg's own exit for data it cannot read": (183, "{}", f"{clip}: Invalid data found when processing input")}.items():
            with self.subTest(case):
                ends(*end)
                with self.assertRaises(video.Unreadable):
                    video.probe(clip)
        ends(0, "", "")
        self.assertEqual(str(self.failed(lambda: video.probe(clip))), f"ffprobe: {clip}: it ended without an answer")
        ends(0, json.dumps({"streams": [{"codec_name": "mjpeg", "r_frame_rate": "1/0"}], "format": {"duration": "2.0"}}))
        self.assertEqual(str(self.failed(lambda: video.probe(clip))), f"ffprobe: {clip}: no length or frame rate that is a number in it (ffprobe says 2.0 s, 1/0 a second)")

    def test_what_is_kept_of_a_look_can_be_dropped_and_is_not_believed_when_it_is_cut_short(self):
        """probe keeps its answer by the file's name, size and time. One written onto a full disk is half an answer:
        it failed every batch that met it, in words nobody could read. It is asked again. And forget drops what is
        kept, for the look that has to be ffprobe's own (the check before a clip is set aside, a file made anew)."""
        clip = self.root / "c.mov"
        make_short_clip(clip, 2)
        kept, asked = video.cache, []
        self.addCleanup(setattr, video, "cache", kept)
        real = video.subprocess.run
        self.addCleanup(setattr, video.subprocess, "run", real)
        video.cache = lambda *parts: self.root.joinpath("cache", *parts)
        video.subprocess.run = lambda cmd, **k: asked.append(1) or real(cmd, **k)
        (self.root / "cache" / "probe" / self.root.name).mkdir(parents=True)
        first = video.probe(clip)
        self.assertEqual((first["duration"], video.probe(clip), len(asked)), (2.0, first, 1))     # kept: asked once
        [entry] = (self.root / "cache").rglob("*.json")
        entry.write_text(entry.read_text()[:20])
        self.assertEqual((video.probe(clip), len(asked)), (first, 2))
        self.assertEqual(json.loads(entry.read_text()), first)                # and kept whole again
        entry.write_text(json.dumps(dict(first, duration=0.2)))              # an answer that was wrong
        self.assertEqual(video.probe(clip)["duration"], 0.2)
        video.forget(clip)
        self.assertEqual((video.probe(clip), len(asked)), (first, 3))
        video.forget(clip)
        video.forget(clip)                                                    # nothing kept is nothing to drop

    def test_a_file_rebuilt_anew_is_looked_at_anew(self):
        """The rebuilt file is read back by ffprobe each time it is made: what was kept of a file made before it,
        under its name, with its size and in the same second, is not of this one (the second look that checks a
        clip before it is set aside rebuilds it again)."""
        src = self.root / "in.mov"
        make_unfinished(src, 2)
        kept, real, asked = video._kept, video.subprocess.run, []
        self.addCleanup(setattr, video, "_kept", kept)
        self.addCleanup(setattr, video.subprocess, "run", real)
        video._kept = lambda path, st: self.root / f"kept.{path.name}.{st.st_size}.json"      # as if all were made in one second
        video.subprocess.run = lambda cmd, **k: asked.append(cmd[-1]) or real(cmd, **k)
        for _ in range(3):
            repair.rebuild(src, self.root / "out.mov")
        self.assertEqual(asked, [str(self.root / "out.mov")] * 3)

    def failed(self, do) -> video.Failed:
        with self.assertRaises(video.Failed) as e:
            do()
        return e.exception

    def test_an_ffmpeg_that_never_wrote_is_no_broken_clip(self):
        """The rebuild's ffmpeg never started, was killed behind a wrapper, or ended above 0 without a word: nothing
        said of the clip's frames, so the batch's retry rebuilds it. What it says of the frames it was given is the
        clip's."""
        bin_ = self.root / "bin"
        bin_.mkdir()
        src = self.root / "in.mov"
        make_unfinished(src, 2)
        path = os.environ["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", path)
        os.environ["PATH"] = f"{bin_}:{path}"
        for case, script in {"never started": "exit 127", "killed behind a wrapper": "exit 137", "not a word": "exit 1",
                             "no thread to be had": "echo '[out#0/mov @ 0x1] pthread_create() failed: Resource temporarily unavailable' >&2; exit 245"}.items():
            with self.subTest(case):
                (bin_ / "ffmpeg").write_text(f"#!/bin/sh\ncat > /dev/null\n{script}\n")
                (bin_ / "ffmpeg").chmod(0o755)
                e = self.failed(lambda: repair.rebuild(src, self.root / "out.mov"))
                self.assertNotIsInstance(e, repair.NotRepairable)
        (bin_ / "ffmpeg").write_text("#!/bin/sh\ncat > /dev/null\necho 'pipe:0: Invalid data found when processing input' >&2\nexit 1\n")
        with self.assertRaises(repair.NotRepairable) as e:
            repair.rebuild(src, self.root / "out.mov")
        self.assertIn("Invalid data found when processing input", str(e.exception))


class HostileInboxTest(_Scratch):
    def test_symlink_and_manifest_paths_fail_the_batch(self):
        b = self.data / "inbox" / "evil"
        b.mkdir(parents=True)
        make_clip(b / "VID0001.mov")
        os.symlink("/etc/hostname", b / "VID0002.mov")                 # a link posing as a clip
        (b / ".done").write_text("")
        r = self.cli("ingest", "evil")
        self.assertIn("not a regular file", r.stderr)
        self.assertTrue((b / "VID0001.mov").exists())                   # nothing was taken
        os.unlink(b / "VID0002.mov")
        (b / ".done").write_text(json.dumps({"files": {"../../videos/x": 1}}))
        r = self.cli("ingest", "evil")
        self.assertIn("not a plain file name", r.stderr)
        (b / "sub").mkdir()                                             # a directory in a batch
        (b / ".done").write_text("")
        r = self.cli("ingest", "evil")
        self.assertIn("not a regular file", r.stderr)
        db = Db(self.root / "t.db")
        self.assertEqual(db.batches()[0]["status"], "failed")
        with self.assertRaises(ValueError):
            intake.plain_name("a/b")

    def test_a_folders_own_names_are_no_file_names(self):
        """`.` and `..` have no slash in them and are their own basename: named in a manifest they would be the batch
        folder and the inbox. A name that only starts with a dot is a file's (.done is one)."""
        for name in (".", ".."):
            with self.assertRaisesRegex(ValueError, "not a plain file name", msg=name):
                intake.plain_name(name)
        self.assertEqual(intake.plain_name(".done"), ".done")

    def test_a_file_swapped_after_the_look_is_not_taken(self):
        """Whoever put the batch there has its folder until the move: a file that was a plain one when the batch was looked
        at can be a link, or have a second name, by the time it is taken. Neither is kept, and what a link points
        at is left as it was."""
        b = self.data / "inbox" / "swap"
        b.mkdir(parents=True)
        target = self.root / "roots-own"
        target.write_text("not the batch's")
        target.chmod(0o600)
        swaps = {"a link": lambda clip: (clip.unlink(), clip.symlink_to(target)),
                 "a second name": lambda clip: os.link(clip, b.parent / "kept-by-its-maker")}
        for what, swap in swaps.items():
            with self.subTest(what):
                clip, dst = b / "VID0001.mov", self.root / "taken" / what / "VID0001.mov"
                clip.write_bytes(b"a clip")
                self.assertEqual(intake.batch_entries(b), [clip])               # the look: one plain file
                swap(clip)
                with self.assertRaisesRegex(ValueError, "VID0001.mov: was swapped for a link or hard-linked"):
                    intake._take(clip, dst)
                self.assertFalse(os.path.lexists(dst))
                self.assertEqual((target.read_text(), target.stat().st_mode & 0o777), ("not the batch's", 0o600))


class BinTest(_Scratch):
    """The Bin: what is in trash/, why, the days it has left, and bringing a clip back."""

    def setUp(self):
        super().setUp()
        self.today = datetime.now(timezone.utc).date().isoformat()

    def bin(self) -> list[dict]:
        r = self.cli("bin", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def back(self, item: str, *more: str) -> dict:
        """Brought back here and now, as the server's turn does it."""
        r = self.cli("bin", "restore", item, "--now", *more)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def ask(self, item: str, *more: str) -> dict:
        """Asked back, as a client does: the server's turn brings it in."""
        r = self.cli("bin", "restore", item, *more)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def session(self, S: str, *clips: str) -> Db:
        """A session of clips (a byte each, not probed), registered as the scan would."""
        (self.data / "videos" / S).mkdir(parents=True)
        for c in clips:
            (self.data / "videos" / S / c).write_bytes(b"x")
        r = self.cli("refresh", S, "--no-probe")
        self.assertEqual(r.returncode, 0, r.stderr)
        return Db(self.root / "t.db")

    def test_a_deleted_clip_comes_back_as_it_went(self):
        """Its file and its original back in place; its name, fields, matches, moments and their shares as they were
        (a moment id the session gave away meanwhile is not taken from the moment that has it, and one still free is
        kept); its batch counts it again. A row by its file name in the way with anything of its own: refused, and its
        files stay in the bin, as for a row there before it, however bare; the bare row a scan makes of the file on its way
        back is no row in the way."""
        S, C1, C2 = "2026-10-12-del", "c0000000001.mp4", "c0000000002.mp4"
        db = self.session(S, C1, C2)
        for c, n in ((C1, "2026-10-12_001"), (C2, "2026-10-12_002")):
            db.set_video_fields(S, c, name=n)
        (self.data / "originals" / S).mkdir(parents=True)
        (self.data / "originals" / S / "VID0002-as-shot.mov").write_bytes(b"original")     # not named by the clip's id
        db.set_video_fields(S, C2, original=f"originals/{S}/VID0002-as-shot.mov",
                            original_until="2027-01-10T00:00:00+00:00", cuts=[[0, 4.0], [9.0, 13.0]], duration=8.0, codec="h264")
        db.set_note(S, "a wobble", video=C2)
        db.attach(S, "BTFL_a.bbl")
        db.set_match(S, C2, "BTFL_a.bbl", 2, 0.5)
        db.tag(S, C2, 1, 2, "a roll", ["roll"])                             # m01
        db.tag(S, C2, 5, 6, "a flip", ["flip"], note="almost")               # m02
        db.add_share("t" * 24, S, C2, "m01", 1, 2, "a roll", None)
        db.set_batch("b1", status="done", session=S)
        db.add_batch_clip("b1", "VID0002.mov", C2, S)
        r = self.cli("session", "delete", S, "002")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(db.batch("b1")["result"]["gone"], ["VID0002.mov"])
        [it] = self.bin()
        self.assertEqual({k: it[k] for k in ("kind", "name", "session", "day", "left", "matches", "moments")},
                         {"kind": "deleted", "name": "2026-10-12_002", "session": S, "day": self.today, "left": 7, "matches": 1, "moments": 2})
        self.assertEqual(it["path"], f"trash/{self.today}/{S}/{C2}")
        db.tag(S, C1, 3, 4, "a loop", ["loop"])                              # m01 is free again: this one takes it
        db.upsert_video(S, C2, name="2026-10-12_009")                        # a row by its name, with a name of its own
        r = self.cli("bin", "restore", it["id"], "--now")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"has a clip {C2} already", r.stderr)
        self.assertEqual(((self.data / it["path"]).read_bytes(), (self.data / "trash" / self.today / S / "originals" / "VID0002-as-shot.mov").read_bytes()),
                         (b"x", b"original"))
        self.assertFalse((self.data / "videos" / S / C2).exists() or (self.data / "originals" / S / "VID0002-as-shot.mov").exists())
        with self.assertRaises(ValueError):
            db.unbin_clip(it["path"], S, "2026-10-12_002", None, None)
        self.assertFalse(db.c.in_transaction)                                # refused, and the database free for the next write
        db.delete_clip(S, C2)
        db.upsert_video(S, C2, duration=8.0)                                 # one there before, with only a name by its file
        r = self.cli("bin", "restore", it["id"], "--now")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"has a clip {C2} already", r.stderr)                 # refused before anything moves
        self.assertTrue((self.data / it["path"]).is_file())
        db.delete_clip(S, C2)
        r = self.child("import json\nfrom acroscope.ingest import trash\nfrom acroscope.store import db\nreal = db.Db.unbin_clip\n"
                       "def unbin(self, path, session, *a):\n    self.upsert_video(session, path.rsplit('/', 1)[1])\n    return real(self, path, session, *a)\n"
                       f"db.Db.unbin_clip = unbin\nprint(json.dumps(trash.bring_back({it['id']!r})))")   # a scan between the move and the record
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual((got["session"], got["name"], got["matches"], got["moments"]), (S, "2026-10-12_002", 1, 2))
        self.assertEqual((self.data / "videos" / S / C2).read_bytes(), b"x")
        self.assertEqual((self.data / "originals" / S / "VID0002-as-shot.mov").read_bytes(), b"original")
        v = next(v for v in db.load(S)["videos"] if v["file"] == C2)
        self.assertEqual({k: v[k] for k in ("name", "original", "original_until", "cuts", "duration", "codec", "note")},
                         {"name": "2026-10-12_002", "original": f"originals/{S}/VID0002-as-shot.mov", "original_until": "2027-01-10T00:00:00+00:00",
                          "cuts": [[0, 4.0], [9.0, 13.0]], "duration": 8.0, "codec": "h264", "note": "a wobble"})
        s = db.load(S)
        self.assertEqual([(m["video"], m["bbl"], m["arm"], m["offset"]) for m in s["matches"]], [(C2, "BTFL_a.bbl", 2, 0.5)])
        self.assertEqual(sorted((m["id"], m["video"], m["title"]) for m in s["moments"]), [("m01", C1, "a loop"), ("m02", C2, "a flip"), ("m03", C2, "a roll")])
        flip = next(m for m in s["moments"] if m["id"] == "m02")
        self.assertEqual((flip["start"], flip["end"], flip["tags"], flip["note"]), (5, 6, ["flip"], "almost"))
        self.assertEqual(db.c.execute("SELECT session, video, moment FROM shares").fetchone()[:], (S, C2, "m03"))   # its share follows the roll
        self.assertEqual(db.batch("b1")["result"], {"clips": ["2026-10-12_002"], "logs": []})
        self.assertEqual(self.bin(), [])
        self.assertEqual(db.c.execute("SELECT COUNT(*) FROM bin").fetchone()[0], 0)
        r = self.cli("bin", "restore", it["id"], "--now")                    # once
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not in the bin", r.stderr)

    def test_bringing_back_never_writes_over_a_file(self):
        """A file by the clip's name, or its original's, where it goes back: refused, nothing moved."""
        S = "2026-10-12-over"
        db = self.session(S, "2026-10-12_001.mp4")
        (self.data / "originals" / S).mkdir(parents=True)
        (self.data / "originals" / S / "2026-10-12_001.mov").write_bytes(b"original")
        db.set_video_fields(S, "2026-10-12_001.mp4", original=f"originals/{S}/2026-10-12_001.mov")
        self.assertEqual(self.cli("session", "delete", S, "001").returncode, 0)
        [it] = self.bin()
        for where in (self.data / "videos" / S / "2026-10-12_001.mp4", self.data / "originals" / S / "2026-10-12_001.mov"):
            with self.subTest(where.parent.parent.name):
                where.write_bytes(b"someone else's")
                r = self.cli("bin", "restore", it["id"], "--now")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("already", r.stderr)
                self.assertEqual(where.read_bytes(), b"someone else's")
                self.assertEqual((self.data / it["path"]).read_bytes(), b"x")
                self.assertTrue((self.data / "trash" / self.today / S / "originals" / "2026-10-12_001.mov").is_file())
                where.unlink()
        self.assertEqual(self.back(it["id"])["name"], "2026-10-12_001")

    def test_a_delete_that_cannot_finish_moves_nothing(self):
        """The database refuses the delete (locked, say), or the bin has a file by its original's name today: the clip
        and its original stay where they were, with their row."""
        S = "2026-10-12-keep"
        db = self.session(S, "2026-10-12_001.mp4")
        (self.data / "originals" / S).mkdir(parents=True)
        (self.data / "originals" / S / "2026-10-12_001.mov").write_bytes(b"original")
        db.set_video_fields(S, "2026-10-12_001.mp4", original=f"originals/{S}/2026-10-12_001.mov")
        r = self.child("import sqlite3\nfrom acroscope.store import db, edits\ndef refuse(*a, **k):\n    raise sqlite3.OperationalError('database is locked')\n"
                       f"db.Db.delete_clip = refuse\nedits.delete_clip({S!r}, '001')")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("database is locked", r.stderr)
        t = self.data / "trash" / self.today / S
        for _ in range(2):
            self.assertEqual((self.data / "videos" / S / "2026-10-12_001.mp4").read_bytes(), b"x")
            self.assertEqual((self.data / "originals" / S / "2026-10-12_001.mov").read_bytes(), b"original")
            self.assertFalse((t / "2026-10-12_001.mp4").exists())
            self.assertEqual([v["file"] for v in db.load(S)["videos"]], ["2026-10-12_001.mp4"])
            (t / "originals").mkdir(parents=True, exist_ok=True)
            (t / "originals" / "2026-10-12_001.mov").write_bytes(b"another")   # the second time round: in the way
            r = self.cli("session", "delete", S, "001")
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn(str(self.data), r.stderr)                      # said in its own words, no server path
        self.assertEqual((t / "originals" / "2026-10-12_001.mov").read_bytes(), b"another")

    def test_a_deleted_clip_comes_back_where_its_session_went(self):
        """A rename or a merge since takes the clip's way back along; a session gone otherwise is named by hand, and
        a match on a log that session does not have stays out."""
        db = self.session("2026-10-12-a", "2026-10-12_001.mp4", "2026-10-12_009.mp4")
        db = self.session("2026-10-12-b", "2026-10-12_002.mp4")
        db = self.session("2026-10-12-c", "2026-10-12_003.mp4", "2026-10-12_008.mp4")
        db = self.session("2026-10-12-e", "2026-10-12_005.mp4")
        db.set_match("2026-10-12-c", "2026-10-12_003.mp4", "BTFL_c.bbl", 1, 0.0)
        db.set_batch("ba", status="done", session="2026-10-12-a")
        db.add_batch_clip("ba", "VID0001.mov", "2026-10-12_001.mp4", "2026-10-12-a")
        for S, c in (("2026-10-12-a", "001"), ("2026-10-12-c", "003")):
            r = self.cli("session", "delete", S, c)
            self.assertEqual(r.returncode, 0, r.stderr)
        for args in (("merge", "2026-10-12-a", "2026-10-12-b"), ("rename", "2026-10-12-c", "2026-10-12-d")):
            r = self.cli("session", *args)
            self.assertEqual(r.returncode, 0, r.stderr)
        items = {it["name"]: it for it in self.bin()}
        self.assertEqual((items["2026-10-12_001"]["session"], items["2026-10-12_003"]["session"]), ("2026-10-12-b", "2026-10-12-d"))
        for bad, says in (("../videos", "not a session name"), ("junk", "a session is named"), ("2026-10-12-b\n", "a session is named"),
                          ("２０２６-１０-１２-b", "a session is named"), ("2026-13-45-b", "a session is named")):
            with self.subTest(bad):
                r = self.cli("bin", "restore", items["2026-10-12_001"]["id"], "--to", bad)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(says, r.stderr)
        self.assertTrue((self.data / items["2026-10-12_001"]["path"]).is_file())
        self.assertFalse(any(it.get("asked") for it in self.bin()))
        self.assertEqual(self.back(items["2026-10-12_001"]["id"])["session"], "2026-10-12-b")
        self.assertIn("2026-10-12_001.mp4", [v["file"] for v in db.load("2026-10-12-b")["videos"]])
        self.assertEqual(db.batch("ba")["result"]["clips"], ["2026-10-12_001"])          # its batch counts it where it is
        self.assertTrue((self.data / "videos" / "2026-10-12-b" / "2026-10-12_001.mp4").is_file())
        # d goes the way no merge or rename follows: 003's way back is named by hand
        db.delete_session("2026-10-12-d")
        shutil.rmtree(self.data / "videos" / "2026-10-12-d")
        r = self.cli("bin", "restore", items["2026-10-12_003"]["id"])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("2026-10-12-d: no such session", r.stderr)
        got = self.back(items["2026-10-12_003"]["id"], "--to", "2026-10-12-e")
        self.assertEqual((got["session"], got["matches"]), ("2026-10-12-e", 0))   # e has no BTFL_c.bbl
        self.assertTrue((self.data / "videos" / "2026-10-12-e" / "2026-10-12_003.mp4").is_file())
        self.assertEqual(db.load("2026-10-12-e")["matches"], [])
        db.attach("2026-10-12-f", "BTFL_f.bbl")                               # a session of a log alone: no folder yet
        self.assertEqual(self.cli("session", "delete", "2026-10-12-b", "009").returncode, 0)
        nine = next(it for it in self.bin() if it["name"] == "2026-10-12_009")
        r = self.child("import sqlite3\nfrom acroscope.ingest import trash\nfrom acroscope.store import db\n"
                       "def refuse(*a, **k):\n    raise sqlite3.OperationalError('database is locked')\n"
                       f"db.Db.unbin_clip = refuse\ntrash.bring_back({nine['id']!r}, '2026-10-12-f')")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue((self.data / nine["path"]).is_file())
        self.assertFalse((self.data / "videos" / "2026-10-12-f").exists())   # the folder made for it goes with it
        self.assertEqual(self.back(nine["id"], "--to", "2026-10-12-f")["session"], "2026-10-12-f")
        self.assertTrue((self.data / "videos" / "2026-10-12-f" / "2026-10-12_009.mp4").is_file())

    def test_a_clip_deleted_before_the_bin_comes_back_with_the_next_number(self):
        """No row kept: the file and its original come back, the clip numbered next in its day. So does a kept one
        whose number the day gave away meanwhile."""
        S = "2026-10-12-old"
        db = self.session(S, "2026-10-12_001.mp4", "2026-10-12_002.mp4")
        t = self.data / "trash" / self.today / S
        (t / "originals").mkdir(parents=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=2:s=160x120:r=30", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", str(t / "c0123456789.mp4")], check=True)
        (t / "originals" / "c0123456789.mov").write_bytes(b"old original")
        r = self.cli("session", "delete", S, "002")
        self.assertEqual(r.returncode, 0, r.stderr)
        (self.data / "videos" / S / "c9876543210.mp4").write_bytes(b"y")    # a later batch numbers its clip 002
        db.upsert_video(S, "c9876543210.mp4", name="2026-10-12_002")
        items = {it["file"]: it for it in self.bin()}
        self.assertEqual((items["c0123456789.mp4"]["name"], items["c0123456789.mp4"]["moments"]), ("c0123456789", 0))
        self.ask(items["c0123456789.mp4"]["id"])
        r = self.cli("session", "rename", S, "2026-10-12-older")                # after the asking, before the turn: it follows
        self.assertEqual(r.returncode, 0, r.stderr)
        S = "2026-10-12-older"
        got = self.back(items["c0123456789.mp4"]["id"])
        self.assertEqual((got["session"], got["name"]), (S, "2026-10-12_003"))
        v = next(v for v in db.load(S)["videos"] if v["file"] == "c0123456789.mp4")
        self.assertEqual(v["original"], f"originals/{S}/c0123456789.mov")
        self.assertEqual((self.data / v["original"]).read_bytes(), b"old original")
        self.assertIsNone(v.get("original_until"))                            # how long it was kept is not known: kept
        self.assertAlmostEqual(v["duration"], 2, delta=0.2)                    # probed, as the scan would
        self.assertEqual(self.back(items["2026-10-12_002.mp4"]["id"])["name"], "2026-10-12_004")

    def test_the_bin_says_why_and_for_how_long(self):
        """A deleted clip, one too short to keep (with its batch, its length and where it comes back to), the days
        each has left ("1 day left", "last day") and its size; a folder that is not a day, a link (to a file or a folder), and the deleted clips' originals,
        are no items, nor a file whose name is no text. A clip put under short/ by hand is listed, and no batch takes it
        back: its row says so."""
        b = self.data / "inbox" / "ground"
        b.mkdir(parents=True)
        make_short_clip(b / "VID0001.mov", 3)
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "ground"}))
        (b / ".done").write_text("")
        r = self.cli("ingest", "ground")
        self.assertEqual(r.returncode, 0, r.stderr)
        old = (datetime.now(timezone.utc) - timedelta(days=3)).date().isoformat()
        (self.data / "trash" / old / "2026-10-08-x" / "originals").mkdir(parents=True)
        (self.data / "trash" / old / "2026-10-08-x" / "2026-10-08_004.mp4").write_bytes(b"x")
        (self.data / "trash" / old / "2026-10-08-x" / "originals" / "2026-10-08_004.mov").write_bytes(b"x")
        (self.data / "trash" / "notes" / "2026-10-08-x").mkdir(parents=True)
        (self.data / "trash" / "notes" / "2026-10-08-x" / "a.mp4").write_bytes(b"x")
        (self.data / "trash" / old / "2026-10-08-x" / "why.txt").write_text("not a clip")
        (self.data / "trash" / old / "2026-10-08-x" / "link.mp4").symlink_to(self.data / "trash" / old / "2026-10-08-x" / "2026-10-08_004.mp4")
        late = (datetime.now(timezone.utc) - timedelta(days=9)).date().isoformat()   # housekeeping has not run yet
        (self.data / "trash" / late / "2026-10-02-y").mkdir(parents=True)
        (self.data / "trash" / late / "2026-10-02-y" / "2026-10-02_001.mp4").write_bytes(b"x")
        six = (datetime.now(timezone.utc) - timedelta(days=6)).date().isoformat()     # its one day left
        (self.data / "trash" / six / "2026-10-05-w").mkdir(parents=True)
        (self.data / "trash" / six / "2026-10-05-w" / "2026-10-05_002.mp4").write_bytes(b"\0" * 2_500_000)
        (self.data / "trash" / old / "2026-10-08-x" / "short").mkdir()
        (self.data / "trash" / old / "2026-10-08-x" / "short" / "stray.mov").write_bytes(b"x")     # no batch put it there
        (self.root / "elsewhere" / "2026-10-07-z").mkdir(parents=True)
        (self.root / "elsewhere" / "2026-10-07-z" / "2026-10-07_001.mp4").write_bytes(b"x")
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
        (self.data / "trash" / yesterday).symlink_to(self.root / "elsewhere")                   # a day that is a link
        (self.data / "trash" / old / "2026-10-07-z").symlink_to(self.root / "elsewhere" / "2026-10-07-z")   # a session that is one
        with open(os.fsencode(self.data / "trash" / old / "2026-10-08-x") + b"/\xff.mp4", "wb") as f:      # a name that is no text
            f.write(b"x")
        items = self.bin()
        self.assertEqual([(it["kind"], it["name"], it["session"], it["left"]) for it in items],
                         [("short", "VID0001.mov", "2026-10-11-ground", 7), ("short", "stray.mov", "2026-10-08-x", 4),
                          ("deleted", "2026-10-08_004", "2026-10-08-x", 4), ("deleted", "2026-10-05_002", "2026-10-05-w", 1),
                          ("deleted", "2026-10-02_001", "2026-10-02-y", 0)])
        self.assertEqual((items[0]["batch"], round(items[0]["length"])), ("ground", 3))
        self.assertEqual((items[1]["batch"], items[1]["length"]), (None, None))
        self.assertEqual(len({it["id"] for it in items}), 5)
        self.assertEqual([it["size"] for it in items], [(self.data / items[0]["path"]).stat().st_size, 1, 1, 2_500_000, 1])
        said = self.cli("bin").stdout
        self.assertRegex(said, r"VID0001\.mov \(\d+ kB\) too short.*3\.0 s.*7 days left")
        self.assertRegex(said, r"stray\.mov \(1 kB\) too short \(\? s\)")
        self.assertRegex(said, r"2026-10-05_002 \(2\.5 MB\) deleted.* 1 day left\n")
        self.assertRegex(said, r"2026-10-02_001 \(1 kB\) deleted.* last day\n")
        self.ask(items[1]["id"])
        r = self.cli("bin", "restore", items[1]["id"], "--now")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no batch noted it", r.stderr)
        self.assertIn("no batch noted it", self.bin()[1]["error"])
        self.assertTrue((self.data / items[1]["path"]).is_file())

    def test_an_unreadable_clip_is_listed_and_stays(self):
        """A clip set aside as unreadable is in the Bin with why (ffprobe's words), its batch and its days; nothing
        brings it back (there is nothing to compress), nor plays it."""
        b = self.data / "inbox" / "junk"
        b.mkdir(parents=True)
        (b / "VID0001.mov").write_text("not a video")
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "junk"}))
        (b / ".done").write_text("")
        r = self.cli("ingest", "junk")
        self.assertEqual(r.returncode, 0, r.stderr)
        [it] = self.bin()
        self.assertEqual((it["kind"], it["name"], it["batch"], it["session"], it["left"]), ("broken", "VID0001.mov", "junk", "2026-10-11-junk", 90))
        self.assertIn("Invalid data found when processing input", it["why"])
        self.assertRegex(self.cli("bin").stdout, r"VID0001\.mov \(\d+ kB\) unreadable \(.*Invalid data.*\), batch junk .*90 days")
        r = self.cli("bin", "restore", it["id"])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cannot be read", r.stderr)
        self.assertTrue((self.data / it["path"]).is_file())
        from acroscope.ingest import trash
        with self.assertRaises(trash.PreviewFailed) as e:
            trash.preview(it)
        self.assertIn("cannot be read", str(e.exception))                # said before ffmpeg is asked
        r = self.child(f"from acroscope.ingest import trash\ntrash.bring_back({it['id']!r})")    # nor the server's turn
        self.assertIn("cannot be read", r.stderr)
        self.assertTrue((self.data / it["path"]).is_file())

    def test_a_rebuilt_short_clip_comes_back_rebuilt(self):
        """A recording that never finished, too short to keep, waits in short/ rebuilt; brought back, it is the
        batch's clip, and the batch still says it was repaired."""
        b = self.data / "inbox" / "blip"
        b.mkdir(parents=True)
        make_unfinished(b / "VID0001.mov", 1)
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "blip"}))
        (b / ".done").write_text("")
        self.assertEqual(self.cli("ingest", "blip").returncode, 0)
        [it] = self.bin()
        self.assertEqual((it["kind"], it["left"]), ("short", 7))
        self.back(it["id"])
        db = Db(self.root / "t.db")
        self.assertEqual(db.batch("blip")["result"], {"clips": ["2026-10-11_001"], "logs": [], "repaired": ["VID0001.mov"]})

    def test_a_short_clip_comes_back_compressed_and_numbered(self):
        """Like any clip of its batch, then: compressed, numbered next in its day, the original kept, its batch's
        clip from then on; its session is made if the batch made none."""
        b = self.data / "inbox" / "ground"
        b.mkdir(parents=True)
        make_short_clip(b / "VID0001.mov", 3)
        raw = (b / "VID0001.mov").read_bytes()
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "ground"}))
        (b / ".done").write_text("")
        r = self.cli("ingest", "ground")
        self.assertEqual(r.returncode, 0, r.stderr)
        S = "2026-10-11-ground"
        db = Db(self.root / "t.db")
        self.assertFalse(db.exists(S))
        [it] = self.bin()
        r = self.child("import json\nfrom acroscope import ingest\nfrom acroscope.ingest import trash\ncalls = []\n"
                       "ingest._cli = lambda *a: calls.append(a) or 0\n"
                       f"print(json.dumps([trash.bring_back({it['id']!r}), calls]))")
        self.assertEqual(r.returncode, 0, r.stderr)
        got, calls = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(calls, [])                                          # no log in its session: nothing to automatch
        self.assertEqual((got["session"], got["name"], got["batch"]), (S, "2026-10-11_001", "ground"))
        [v] = db.load(S)["videos"]
        self.assertEqual((v["file"], v["name"], v["codec"]), (got["video"], "2026-10-11_001", "h264"))
        self.assertAlmostEqual(v["duration"], 3, delta=0.5)
        self.assertTrue((self.data / "videos" / S / v["file"]).is_file())
        self.assertEqual((self.data / v["original"]).read_bytes(), raw)
        self.assertTrue(v["original"].startswith(f"originals/{S}/") and v["original_until"])
        record = {"clips": ["2026-10-11_001"], "logs": []}
        self.assertEqual(db.batch("ground")["result"], record)
        self.assertEqual(json.loads(db.c.execute("SELECT result FROM batches WHERE id = 'ground'").fetchone()["result"]), record)
        self.assertEqual(self.bin(), [])
        self.assertEqual(list((self.data / "trash").rglob("*.mov")), [])
        self.assertFalse((self.data / "originals" / ".bin").exists() and any((self.data / "originals" / ".bin").iterdir()))
        db.ask_back(it["path"])                                              # a late press on a page that had not caught up
        b = self.data / "inbox" / "ground2"
        b.mkdir()
        make_short_clip(b / "VID0001.mov", 2)                                # the DVR's numbering again, the same day
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "ground"}))
        (b / ".done").write_text("")
        self.assertEqual(self.cli("ingest", "ground2").returncode, 0)
        [new] = self.bin()
        self.assertEqual((new["path"], new.get("asked")), (it["path"], None))     # the same place, asked back by nobody

    def ground(self, *lengths: float) -> list[bytes]:
        """An ingested batch of clips too short to keep (session 2026-10-11-ground, never made): their bytes."""
        b = self.data / "inbox" / "ground"
        b.mkdir(parents=True)
        for i, n in enumerate(lengths, 1):
            make_short_clip(b / f"VID000{i}.mov", n)
        raw = [(b / f"VID000{i}.mov").read_bytes() for i in range(1, len(lengths) + 1)]
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "ground"}))
        (b / ".done").write_text("")
        r = self.cli("ingest", "ground")
        self.assertEqual(r.returncode, 0, r.stderr)
        return raw

    def child(self, code: str):
        return subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True)

    def test_a_short_clip_is_numbered_after_its_day(self):
        """After the clips of its day, and automatched like any clip of a session with a log."""
        IngestTest.short_batch(self, "mixed", "mixed")
        r = self.cli("ingest", "mixed")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        db.attach("2026-10-11-mixed", "BTFL_x.bbl")
        [it] = self.bin()
        r = self.child("import json\nfrom acroscope import ingest\nfrom acroscope.ingest import trash\ncalls = []\n"
                       "ingest._cli = lambda *a: calls.append(a) or 0\n"
                       f"print(json.dumps([trash.bring_back({it['id']!r}), calls]))")
        self.assertEqual(r.returncode, 0, r.stderr)
        got, calls = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(got["name"], "2026-10-11_002")
        self.assertEqual(calls, [["automatch", "2026-10-11-mixed", got["video"], "--write"]])
        self.assertEqual(db.batch("mixed")["result"]["clips"], ["2026-10-11_001", "2026-10-11_002"])

    def test_a_short_clip_goes_back_where_its_batch_went(self):
        """Its batch's session merged into another since: the bin says the other, and it comes back there, or where that
        one is renamed to while the clip is compressed."""
        IngestTest.short_batch(self, "moved", "moved")
        self.assertEqual(self.cli("ingest", "moved").returncode, 0)
        (self.data / "videos" / "2026-10-11-big").mkdir()
        (self.data / "videos" / "2026-10-11-big" / "2026-10-11_009.mp4").write_bytes(b"x")
        self.assertEqual(self.cli("refresh", "2026-10-11-big", "--no-probe").returncode, 0)
        r = self.cli("session", "merge", "2026-10-11-moved", "2026-10-11-big")
        self.assertEqual(r.returncode, 0, r.stderr)
        [it] = self.bin()
        self.assertEqual((it["session"], it["path"].split("/")[2]), ("2026-10-11-big", "2026-10-11-moved"))
        r = self.child("import json\nfrom acroscope.ingest import trash, encode\nfrom acroscope.store import edits\nreal = encode.compress\n"
                       "def compress(*a, **k):\n    out = real(*a, **k)\n    edits.rename_session('2026-10-11-big', '2026-10-11-bigger')\n    return out\n"
                       f"encode.compress = compress\nprint(json.dumps(trash.bring_back({it['id']!r})))")   # renamed while it is compressed
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["session"], "2026-10-11-bigger")
        self.assertFalse(Db(self.root / "t.db").exists("2026-10-11-big"))
        self.assertEqual(len(Db(self.root / "t.db").load("2026-10-11-bigger")["videos"]), 3)

    def test_a_short_clip_brought_back_says_what_its_batch_said(self):
        """A batch of only short clips makes no session, so what its sidecar said of it had nowhere to go (#18). The
        first clip brought back makes the session, and says it: the place, the tags, the note. The next clip of the
        batch says nothing more, so what the pilot changed since stays. A session that is there when a clip comes back
        keeps what it has."""
        from acroscope.store.db import session_key

        def batch(name, clips, **said):
            b = self.data / "inbox" / name
            b.mkdir(parents=True)
            for c in clips:
                make_short_clip(b / c, 3)
            (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "imported_at": "2026-10-11T18:00:00+00:00", **said}))
            (b / ".done").write_text("")
            r = self.cli("ingest", name)
            self.assertEqual(r.returncode, 0, r.stderr)
        batch("words", ("VID0001.mov", "VID0002.mov"), place="park", tags=["race-practice", "windy"], note="the gate fell over")
        db = Db(self.root / "t.db")
        self.addCleanup(db.c.close)
        self.assertEqual(db.c.execute("SELECT name FROM sessions").fetchall(), [])
        one, two = sorted(self.bin(), key=lambda it: it["name"])
        S = session_key("2026-10-11", "park")
        self.assertEqual(self.back(one["id"])["session"], S)
        s = db.load(S)
        self.assertEqual((s["place"], s["tags"], s["note"]), ("park", ["race-practice", "windy"], "the gate fell over"))
        db.describe(S, tags=["windy"], note="")                              # the pilot's word since
        self.back(two["id"])
        s = db.load(S)
        self.assertEqual((s["place"], s["tags"], s["note"], len(s["videos"])), ("park", ["windy"], "", 2))
        batch("later", ("VID0003.mov", "VID0004.mov"), place="hall", tags=["indoor"], note="lights off")
        H = session_key("2026-10-11", "hall")
        (self.data / "videos" / H).mkdir()                                   # there before a clip of the batch is back
        self.assertEqual(self.cli("refresh", H, "--no-probe").returncode, 0)
        db.describe(H, tags=["mine"], note="my own")
        it = next(it for it in self.bin() if it["name"] == "VID0003.mov")
        self.assertEqual(self.back(it["id"])["session"], H)
        s = db.load(H)
        self.assertEqual((s["place"], s["tags"], s["note"], len(s["videos"])), (None, ["mine"], "my own", 1))
        named = next(it for it in self.bin() if it["name"] == "VID0004.mov")   # into a session the pilot names: made, and said too
        self.assertEqual(self.back(named["id"], "--to", "2026-10-11-elsewhere")["session"], "2026-10-11-elsewhere")
        s = db.load("2026-10-11-elsewhere")
        self.assertEqual((s["place"], s["tags"], s["note"]), ("hall", ["indoor"], "lights off"))

    def test_a_short_clip_brought_back_is_still_the_clip_that_came(self):
        """A clip too short to keep has its fingerprint from when its batch took it (#135), and brought back from the
        Bin it is that batch's clip: the same row, no second one, and housekeeping reads nothing again. A rebuilt one
        too, whose original is the rebuild from then on: what is noted of it is the recording as it came."""
        b = self.data / "inbox" / "blips"
        b.mkdir(parents=True)
        make_short_clip(b / "VID0001.mov", 3)
        make_unfinished(b / "VID0002.mov", 1)
        (b / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "blips"}))
        (b / ".done").write_text("")
        came = {("blips", n): fingerprints.of(b / n) for n in ("VID0001.mov", "VID0002.mov")}
        r = self.cli("ingest", "blips")
        self.assertEqual(r.returncode, 0, r.stderr)
        db = Db(self.root / "t.db")
        self.addCleanup(db.c.close)
        prints = lambda: {(r["batch"], r["source"]): r["fingerprint"] for r in db.c.execute("SELECT * FROM fingerprints")}
        have = dict.fromkeys(came.values(), "have")
        self.assertEqual((prints(), db.fingerprints(list(came.values()))), (came, have))
        items = self.bin()
        self.assertEqual(sorted(it["kind"] for it in items), ["short", "short"])
        for it in items:
            self.back(it["id"])
        videos = db.load("2026-10-11-blips")["videos"]
        self.assertEqual((len(videos), self.bin()), (2, []))
        self.assertEqual((prints(), db.fingerprints(list(came.values()))), (came, have))
        self.assertEqual(json.loads(self.cli("housekeeping").stdout)["fingerprints_noted"], 0)
        self.assertEqual(prints(), came)
        by_file = {file: source for source, file in db.batch_clips("blips").items()}
        originals = {by_file[v["file"]]: fingerprints.of(self.data / v["original"]) for v in videos}
        self.assertEqual(originals["VID0001.mov"], came[("blips", "VID0001.mov")])           # as it came
        self.assertNotEqual(originals["VID0002.mov"], came[("blips", "VID0002.mov")])        # the rebuild: what came went with it

    def test_a_short_clip_that_fails_to_come_back_stays_in_the_bin(self):
        """The encode fails, the move of the encode into videos/, or the record once its files are in place: the clip
        is where it was, byte for byte, nothing is made (no session, no folder, no file, no original), and the bin says
        why in its own words (no server path); asking again clears it, and it comes back where it is told. A folder
        that was there before stays; an undo that fails leaves the next ones to run."""
        [raw] = self.ground(3)
        [it] = self.bin()
        db = Db(self.root / "t.db")
        fails = {
            "the encode": ("from acroscope.ingest import encode\ndef compress(*a, **k):\n    raise RuntimeError('no room on the disk')\n"
                           "encode.compress = compress", "RuntimeError: no room on the disk"),
            "the move": ("import shutil\ndef move(a, b):\n    raise OSError(28, 'No space left on device', str(b))\nshutil.move = move",
                         "OSError: No space left on device"),
            "the record": ("import sqlite3\nfrom acroscope.store import db\ndef record(*a, **k):\n    raise sqlite3.OperationalError('database is locked')\n"
                           "db.Db.add_batch_clip = record", "OperationalError: database is locked"),
        }
        for what, (patch, error) in fails.items():
            with self.subTest(what):
                db.ask_back(it["path"])
                r = self.child(f"from acroscope.ingest import trash\n{patch}\ntrash.bring_back({it['id']!r})")
                self.assertNotEqual(r.returncode, 0)
                [again] = self.bin()
                self.assertEqual((again["id"], again["error"]), (it["id"], error))
                self.assertEqual((self.data / it["path"]).read_bytes(), raw)
                self.assertFalse(db.exists("2026-10-11-ground"))
                self.assertEqual([p for p in (self.data / "originals").rglob("*") if p.is_file()], [])
                self.assertEqual(list((self.data / "videos").iterdir()), [])         # no folder for the scan to make a session of
        (self.data / "videos" / "2026-10-11-kept").mkdir()                   # there before: a failure leaves it
        r = self.child(f"from acroscope.ingest import trash\n{fails['the record'][0]}\ntrash.bring_back({it['id']!r}, '2026-10-11-kept')")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(list((self.data / "videos").iterdir()), [self.data / "videos" / "2026-10-11-kept"])
        r = self.child(f"from acroscope.ingest import trash\nfrom acroscope.ingest import encode\nimport subprocess\n"
                       f"def compress(src, dst):\n    raise subprocess.CalledProcessError(1, ['ffmpeg', '-i', str(src), str(dst)])\n"
                       f"encode.compress = compress\ntrash.bring_back({it['id']!r})")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.bin()[0]["error"], "ffmpeg failed on it (the server's log has more)")
        self.assertIn(str(self.data), r.stderr)                              # the detail is in the log
        for raised, said in (("subprocess.TimeoutExpired(['ffmpeg', '-i', str(src), str(dst)], 900)", "ffmpeg took too long on it (the server's log has more)"),
                             ("RuntimeError(f'cannot write {dst}')", "RuntimeError: cannot write originals/.bin/")):
            with self.subTest(said):
                r = self.child(f"import subprocess\nfrom acroscope.ingest import trash, encode\ndef compress(src, dst):\n    raise {raised}\n"
                               f"encode.compress = compress\ntrash.bring_back({it['id']!r})")
                self.assertNotEqual(r.returncode, 0)
                self.assertTrue(self.bin()[0]["error"].startswith(said), self.bin()[0]["error"])
                self.assertNotIn(str(self.root), self.bin()[0]["error"])
        db.ask_back(it["path"])
        r = self.child(f"from acroscope.ingest import trash, encode\nfrom acroscope.store import sessions\ndef compress(src, dst):\n"
                       f"    sessions.store().ask_back({it['path']!r})\n    raise RuntimeError('the disk said no')\n"
                       f"encode.compress = compress\ntrash.bring_back({it['id']!r})")      # asked again while it ran, then it failed
        self.assertNotEqual(r.returncode, 0)
        [again] = self.bin()
        self.assertEqual((again.get("error"), bool(again.get("asked"))), (None, True))   # the asking stands: the next turn tries it
        r = self.child("import pathlib, sqlite3\nfrom acroscope.ingest import trash\nfrom acroscope.store import db\n"
                       "def record(*a, **k):\n    raise sqlite3.OperationalError('database is locked')\ndb.Db.add_batch_clip = record\n"
                       "real = pathlib.Path.unlink\ndef unlink(self, *a, **k):\n    if self.parent.parent.name == 'videos':\n"
                       "        raise PermissionError(13, 'Permission denied')\n    return real(self, *a, **k)\npathlib.Path.unlink = unlink\n"
                       f"trash.bring_back({it['id']!r})")                   # the record fails, and so does taking its encode away
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("bin: could not undo a step: PermissionError", r.stderr)
        self.assertEqual((self.data / it["path"]).read_bytes(), raw)          # the clip back in the bin all the same
        self.assertEqual([p for p in (self.data / "originals").rglob("*") if p.is_file()], [])
        shutil.rmtree(self.data / "videos" / "2026-10-11-ground")             # the encode that could not be taken away
        db.ask_back(it["path"])
        self.assertNotIn("error", self.bin()[0])
        self.assertEqual(self.back(it["id"], "--to", "2026-10-11-picked")["session"], "2026-10-11-picked")
        self.assertEqual([v["name"] for v in db.load("2026-10-11-picked")["videos"]], ["2026-10-11_001"])

    def test_ingests_turn_brings_back_what_was_asked(self):
        """The server's background brings in what was asked back, a deleted clip and one too short to keep alike, in
        a child, before the batches (asked again without a session, the one asked for first stands); a child that
        fails keeps its own reason, one that stops without one says so, and neither is tried again by itself, unless
        it was asked again while it ran. A bin that cannot be read holds no batch back."""
        self.ground(3, 2, 2, 2)
        db = self.session("2026-10-11-del", "c0000000001.mp4")
        db.tag("2026-10-11-del", "c0000000001.mp4", 1, 2, "a roll", ["roll"])
        self.assertEqual(self.cli("session", "delete", "2026-10-11-del", "c0000000001").returncode, 0)
        one, two, three, four, gone = sorted(self.bin(), key=lambda it: it["name"])      # VID000N.mov before c0000000001
        self.assertEqual(self.ask(one["id"], "--to", "2026-10-11-elsewhere")["asked"], True)
        self.ask(one["id"])                                                  # again, naming no session
        self.assertEqual((self.ask(gone["id"])["asked"], (self.data / gone["path"]).is_file()), (True, True))   # asked: nothing moves yet
        self.assertEqual(next(it for it in self.bin() if it["id"] == one["id"])["session"], "2026-10-11-elsewhere")
        r = self.child("from acroscope.server import jobs\njobs.ingest_pending()")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([v["name"] for v in db.load("2026-10-11-elsewhere")["videos"]], ["2026-10-11_001"])
        self.assertEqual([m["title"] for m in db.load("2026-10-11-del")["moments"]], ["a roll"])
        self.assertEqual(sorted(it["name"] for it in self.bin()), ["VID0002.mov", "VID0003.mov", "VID0004.mov"])      # not asked: they stay
        self.assertEqual(db.c.execute("SELECT COUNT(*) FROM bin").fetchone()[0], 0)
        for it in (two, three, four):
            db.ask_back(it["path"])
        code = ("from acroscope.server import jobs\nfrom acroscope.store import sessions\n"
                f"said = {{{two['id']!r}: lambda: sessions.store().bin_failed({two['path']!r}, 'RuntimeError: what the child said'),\n"
                f"        {four['id']!r}: lambda: sessions.store().ask_back({four['path']!r})}}\n"     # asked again while it ran
                "jobs._cli = lambda *a, **k: (said.pop(a[2], lambda: None)(), 9)[1]\n"
                "jobs.bring_back_asked()\njobs.bring_back_asked()")
        r = self.child(code)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(l.split()[-1] for l in r.stdout.splitlines() if "bringing back" in l),
                         ["VID0002.mov", "VID0003.mov", "VID0004.mov", "VID0004.mov"])    # once each, and again the one asked again
        errors = {it["name"]: it.get("error") for it in self.bin()}
        self.assertEqual(errors, {"VID0002.mov": "RuntimeError: what the child said", "VID0003.mov": "the run stopped before it was done",
                                  "VID0004.mov": "the run stopped before it was done"})
        later = self.data / "inbox" / "later"
        later.mkdir()
        make_short_clip(later / "VID0009.mov", 2)
        (later / ".done").write_text("")
        r = self.child("from acroscope.server import jobs\ndef asked():\n    raise PermissionError('trash/ cannot be read')\n"
                       "jobs.trash.asked = asked\njobs.ingest_pending()")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("bin: PermissionError: trash/ cannot be read", r.stdout)
        self.assertEqual(db.batch("later")["status"], "done")

    def test_housekeeping_forgets_what_the_trash_let_go(self):
        """The rows and previews of the clips housekeeping emptied go; those of the clips still in the bin stay (and
        such a clip still comes back whole), as does a preview being made; a run's work folder left behind goes."""
        S = "2026-10-12-hk"
        db = self.session(S, "2026-10-12_001.mp4", "2026-10-12_002.mp4")
        db.tag(S, "2026-10-12_002.mp4", 1, 2, "a roll", ["roll"])
        self.assertEqual(self.cli("session", "delete", S, "001").returncode, 0)
        old = (datetime.now(timezone.utc) - timedelta(days=8)).date().isoformat()
        (self.data / "trash" / self.today).rename(self.data / "trash" / old)
        db.c.execute("UPDATE bin SET path = replace(path, ?, ?)", (self.today, old))
        [went] = self.bin()
        self.assertEqual(self.cli("session", "delete", S, "002").returncode, 0)
        [stays] = [it for it in self.bin() if it["id"] != went["id"]]
        px = self.root / "cache" / "bin"
        px.mkdir(parents=True)
        for name in (f"{went['id']}-1-1.mp4", f"{stays['id']}-1-1.mp4", f"{stays['id']}-1-2.mp4.part.mp4"):
            (px / name).write_bytes(b"x")
        r = self.child(f"from acroscope.ingest import trash\nprint(trash._preview_name(trash.find({stays['id']!r})))")
        self.assertEqual(r.returncode, 0, r.stderr)
        current = r.stdout.strip()
        (px / current).write_bytes(b"x")                                    # the copy of what is there now
        work = self.data / "originals" / ".bin"
        for name, age in (("c0000000aaa", 2 * 86400), ("c0000000bbb", 60)):
            (work / name).mkdir(parents=True)
            os.utime(work / name, (time.time() - age, time.time() - age))
        r = self.cli("housekeeping")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["trash_emptied"], [old])
        self.assertEqual(list(db.bin_rows()), [stays["path"]])
        self.assertEqual(sorted(p.name for p in px.iterdir()), sorted([current, f"{stays['id']}-1-2.mp4.part.mp4"]))
        self.assertEqual([p.name for p in work.iterdir()], ["c0000000bbb"])
        self.assertEqual(self.back(stays["id"])["moments"], 1)


if __name__ == "__main__":
    unittest.main()
