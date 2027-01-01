"""A staged clip prepared before its batch's commit (#112): looked at, compressed and its clock read while the batch
is still arriving, on a link of the preparation's own, and ingest taking that when the very same file reaches it.
ffmpeg, ffprobe and the OSD reader are stood in for here (a clip's bytes say what it is); the last class runs the
real ones through the CLI's children, the same batch with and without preparing."""
import errno
import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
import warnings
from pathlib import Path
from unittest import mock

from acroscope import ingest
from acroscope.ingest import clock, drop, encode, intake, prepare, repair
from acroscope.sources import osd, video
from acroscope.store.db import Db

from tests.test_ingest import make_clip, make_short_clip, make_unfinished
from tests.test_prepare import B, DEV, HEAD, LATER, LOG, NAME, OTHER, _Prep


def clip(kind: str, n: int = 0) -> bytes:
    """A clip whose bytes say what it is: GOOD (30 s), SHRT (5 s), FAST (20 s, its OSD clock at 2.2 x), BRKN (cannot
    be read or rebuilt), UNFN (never finished: 20 s rebuilt), UNSH (never finished: 4 s rebuilt)."""
    return b"\x00\x00\x00\x14ftypqt  " + kind.encode() + bytes([n]) * 60


LENGTH = {b"GOOD": 30.0, b"SHRT": 5.0, b"FAST": 20.0}
REBUILT = {b"UNFN": 20.0, b"UNSH": 4.0}
SAID = "not finalised (the recording stopped without its index): rebuilt from 600 frames at 30 fps; the last frame was cut off"


def kind(data: bytes) -> bytes:
    return data[12:16]


def notes(db, batch: str) -> dict:
    """What a batch noted of each clip it brought, by the name it came under: whether it was kept, where in the
    trash it went (short/ or broken/, and its name there), its length, what ffprobe said of it (without the address
    it said it from) and how it was rebuilt."""
    return {r["source"]: {"kept": bool(r["file"]), "trash": r["trash"] and "/".join(r["trash"].split("/")[-2:]), "length": r["length"],
                          "error": r["error"] and re.sub(r"0x[0-9a-f]+", "0x", r["error"]), "repair": r["repair"]}
            for r in db.c.execute("SELECT source, file, trash, length, error, repair FROM batch_clips WHERE batch = ?", (batch,))}


class _Clips(_Prep):
    """_Prep, with a clip's look, its encode and its clock stood in for."""
    def setUp(self):
        super().setUp()
        self.probed, self.compressed, self.clocked, self.rebuilt, self.fresh, self.decoded = [], [], [], [], [], []
        self.during = lambda src: None                                     # what happens while a clip is compressed
        self.stamp = "one"
        self.said = []

        def cache(*parts):
            p = self.cache.joinpath(*parts)
            p.parent.mkdir(parents=True, exist_ok=True)
            return p

        def probe(path, cached_only=False):
            data = Path(path).read_bytes()
            self.probed.append(Path(path))
            if data.startswith(b"h264:"):
                return {"duration": float(data.split(b":")[1]), "codec": "h264"}
            if data.startswith(b"REBUILT"):
                return {"duration": REBUILT[kind(data[7:])], "codec": "mjpeg"}
            if kind(data) in LENGTH:
                return {"duration": LENGTH[kind(data)], "codec": "mjpeg"}
            raise video.Unreadable(1, ["ffprobe", str(path)], "", f"{path}: Invalid data found when processing input")

        def rebuild(src, dst):
            data = Path(src).read_bytes()
            self.rebuilt.append(Path(src))
            if kind(data) not in REBUILT:
                raise repair.NotRepairable("no frame in it")
            Path(dst).parent.mkdir(parents=True, exist_ok=True)
            Path(dst).write_bytes(b"REBUILT" + data)
            return {"frames": 600, "fps": 30, "duration": REBUILT[kind(data)], "cut": True, "sound": False}

        def compress(src, dst, progress=None):
            data = Path(src).read_bytes()
            self.compressed.append(Path(src))
            self.during(Path(src))
            if progress:
                progress(0.5)
            d = probe(src)["duration"]
            self.probed.pop()
            fast = b"FAST" if b"FAST" in data[:30] else b"EVEN"
            Path(dst).write_bytes(b"h264:%.1f:%s:%s" % (d - 5, fast, hashlib.sha1(data).hexdigest().encode()))
            return {"kept": [[0.0, 4.0], [9.0, d]], "source_duration": d, "duration": d - 5, "codec": "h264", "verified": d != 20.0 or fast == b"FAST"}

        def fix_clock(path, kept, log=print, progress=None):
            self.clocked.append(Path(path))
            if progress:
                progress(1.0)
            osd._timers_cache(Path(path), 2.0).write_text(json.dumps({"layout": "x", "read of": Path(path).read_bytes().decode()}))
            length, fast, digest = Path(path).read_bytes().split(b":")[1:]
            if fast != b"FAST":
                return 1.0
            log(clock.retimed(Path(path).name, 2.2, float(length)))
            Path(path).write_bytes(b"h264:%.1f:%s:%s" % (float(length) * 2.2, fast, digest))        # re-timed: another file
            return 2.2
        for p in (mock.patch.object(video, "probe", probe), mock.patch.object(video, "cache", cache),
                  mock.patch.object(repair, "rebuild", rebuild), mock.patch.object(encode, "compress", compress),
                  mock.patch.object(clock, "fix_clock", fix_clock),
                  mock.patch.object(osd, "layouts", lambda fresh=False: self.fresh.append(fresh) or {}), mock.patch.object(osd, "_templates_stamp", lambda: self.stamp),
                  mock.patch.object(prepare, "PREP_CLIPS", True)):
            p.start()
            self.addCleanup(p.stop)

    def clip_prep(self, name: str = "VID0001.mov", batch: str = B, device: str = DEV) -> Path:
        return self.data / "prep" / device / batch / name

    def hand_in(self, *names: str, batch: str = B, device: str = DEV, date: str = "2026-10-11") -> None:
        """The batch committed with its sidecar: every file named, as the app does."""
        sidecar = json.dumps({"date": date, "session": "park"}).encode()
        self.put("import.json", sidecar, batch, device)
        drop.commit(device, batch, {"files": {n: self.staged(n, batch, device).stat().st_size for n in (*names, "import.json")}})

    def ingest(self, batch: str = B) -> dict:
        return ingest.process_batch(batch, log=self.said.append)

    def words(self, batch: str = B) -> list[str]:
        """What a batch's log says, without what differs from one run to the next: the batch's id, the day, the
        ids its clips and its session were given."""
        said = [line[len(batch) + 2:] for line in self.said if line.startswith(f"{batch}: ")]
        return [re.sub(r"\bc[0-9a-f]{10}\b", "<clip>", re.sub(r"2026-10-1\d(-s[0-9a-f]+)?", "<day>", line)) for line in said]

    def left(self) -> list[str] | None:
        """What is under the data's prep/; None when the folder itself is gone, as it is with its last (an empty
        list would not tell that from a folder left empty)."""
        return self.tree(self.data / "prep") if (self.data / "prep").exists() else None

    def aside(self) -> list[str]:
        """The lines ingest said of what was prepared going wrong: `ahead` takes every exception there for one, so
        a batch that comes out right says nothing of a `take` that raised for every clip."""
        return [line for line in self.said if "left aside" in line]

    def outcome(self, batch: str = B) -> dict:
        """What a batch became, as far as it does not depend on the ids and numbers given: its clips' rows in card
        order, what went to the trash and why, the batch's own record, the files that are there."""
        row = self.db.batch(batch)
        s = self.db.load(row["session"]) if row.get("session") and row["session"] in [x["session"] for x in self.db.sessions()] else {"videos": []}
        clips = self.db.batch_clips(batch)
        by_file = {file: source for source, file in clips.items()}
        vids = sorted(({"source": by_file.get(v["file"]), "number": v["name"][-4:], "duration": v["duration"], "codec": v["codec"], "cuts": v["cuts"],
                        "timescale": v.get("timescale"), "kept": bool(v.get("original_until")),
                        "encode": (self.data / "videos" / row["session"] / v["file"]).read_bytes(),
                        "original": hashlib.sha1((self.data / v["original"]).read_bytes()).hexdigest(),
                        "reading": sorted(p.read_text() for p in (self.cache / "osd" / row["session"]).glob(v["file"] + ".*.json"))}
                       for v in s["videos"] if v["file"] in by_file), key=lambda v: v["source"])
        trash = sorted(f"{p.parent.name}/{p.name}:{hashlib.sha1(p.read_bytes()).hexdigest()}" for p in (self.data / "trash").rglob("*") if p.is_file()
                       and f"/{row['session']}/" in str(p))
        return {"status": (row["status"], row["error"]), "result": {k: len(v) if k == "clips" else v for k, v in (row["result"] or {}).items()},
                "clips": vids, "notes": notes(self.db, batch), "trash": trash}


class WholeClipsTest(_Clips):
    def test_a_whole_clip_can_be_prepared_and_a_log_goes_first(self):
        self.put("VID0002.mov", clip("GOOD", 2))
        self.put("VID0001.mov", clip("GOOD", 1))
        self.put("import.json", b"{}")
        self.assertEqual([f["name"] for f in drop.whole_files()], ["VID0001.mov", "VID0002.mov"])        # never the sidecar
        self.put("z.bbl", LOG)                                              # seconds of work, and every clip's match waits for it
        self.assertEqual([f["name"] for f in drop.whole_files()], ["z.bbl", "VID0001.mov", "VID0002.mov"])
        self.put("VID0000.mov", clip("GOOD"), LATER)
        self.assertEqual([(f["batch"], f["name"]) for f in drop.whole_files()],
                         [(B, "z.bbl"), (B, "VID0001.mov"), (B, "VID0002.mov"), (LATER, "VID0000.mov")])   # a batch at a time, the oldest first

    def test_a_clip_still_arriving_is_not_whole(self):
        drop.create(DEV, B, "VID0001.mov", 100)
        drop.append(DEV, B, "VID0001.mov", 0, io.BytesIO(b"x" * 60), 60)
        self.assertEqual(drop.whole_files(), [])
        self.assertIsNone(prepare.prepare(DEV, B, "VID0001.mov"))
        self.assertIsNone(self.left())

    def test_where_a_clips_and_a_logs_are_kept(self):
        """Each on the disk where it ends up, one rename away: a log's arms in the cache, a clip's encode on the
        data's disk beside the staging."""
        self.assertEqual(drop.prep(DEV, B, "VID0001.mov"), self.data / "prep" / DEV / B / "VID0001.mov")
        self.assertEqual(drop.prep(DEV, B, "a.BBL"), self.cache / "prep" / DEV / B / "a.BBL")
        for bad in ("../x.mov", ".VID1.mov", "import.json/x"):
            with self.assertRaises(ValueError):
                drop.prep(DEV, B, bad)


class PrepareClipTest(_Clips):
    def test_a_whole_clip_is_compressed_and_its_clock_read_ahead(self):
        f = self.put("VID0001.mov", clip("GOOD"))
        before = (self.stamp_of(f), f.read_bytes(), os.lstat(f).st_nlink)
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        folder = self.clip_prep()
        self.assertEqual(sorted(p.name for p in folder.iterdir()), sorted(["prep.json", rec["clip"]]))
        self.assertEqual(json.loads((folder / "prep.json").read_text()), rec)
        self.assertEqual({k: rec[k] for k in ("name", "stamp", "length", "repair", "kept", "codec", "verified", "encoded", "duration", "timescale", "osd")},
                         {"name": "VID0001.mov", "stamp": self.stamp_of(f), "length": 30.0, "repair": None, "kept": [[0.0, 4.0], [9.0, 30.0]],
                          "codec": "h264", "verified": True, "encoded": 25.0, "duration": 25.0, "timescale": None, "osd": f"v{osd.OSD_VERSION}-one"})
        self.assertTrue((folder / rec["clip"]).read_bytes().startswith(b"h264:25.0:EVEN:"))
        self.assertEqual(self.fresh[:1], [True])                            # the layouts as they are stored, not as this process last saw them
        self.assertEqual(self.tree(self.cache / "prep"), [])                # a clip's is on the data's disk
        self.assertEqual(self.tree(self.data / "prep" / DEV / B), ["VID0001.mov", f"VID0001.mov/{rec['clip']}", "VID0001.mov/prep.json"])
        # the staged file is only read, and nothing of the library is touched
        self.assertEqual((self.stamp_of(f), f.read_bytes(), os.lstat(f).st_nlink), before)
        self.assertEqual((self.db.batches(), self.db.sessions(), self.tree(self.data / "videos"), self.tree(self.inbox)), ([], [], [], []))
        self.assertEqual(prepare.waiting(), [])

    def test_the_work_is_done_on_a_link_of_its_own(self):
        """The commit and ingest move the staged file; the preparation reads the same bytes under a name nothing
        else moves, on the disk where its encode ends up."""
        f = self.put("VID0001.mov", clip("GOOD"))
        seen = []

        def during(src):
            seen.append((src.parent.parent, src.parent.name, src.suffix, os.lstat(src).st_ino == os.lstat(f).st_ino, os.lstat(f).st_nlink))
        self.during = during
        prepare.prepare(DEV, B, "VID0001.mov")
        (root, work, suffix, same, links), = seen
        self.assertEqual((root, suffix, same, links), (self.data / "prep" / DEV / B, ".mov", True, 2))
        self.assertRegex(work, r"^\.VID0001\.mov\.[a-z0-9_]{8}$")
        self.assertEqual(os.lstat(f).st_nlink, 1)                           # and the link is gone with the work
        self.assertEqual([p for p in self.tree(self.data / "prep" / DEV / B) if "/." in f"/{p}"], [])

    def test_a_file_that_came_under_the_name_before_the_link_leaves_nothing(self):
        """Between the look at the staged file and the link to it, the file was taken back and another sent under
        its name: the link is of that one. No work is done on it (minutes, with every batch waiting), as what would be
        made is not of the file the record would name."""
        f = self.put("VID0001.mov", clip("GOOD"))
        self.put("VID0002.mov", clip("GOOD", 2))

        def room(name, size):                                               # asked after the file was looked at, before the link
            drop.terminate(DEV, B, "VID0001.mov")
            self.put("VID0001.mov", clip("FAST"))
            return True
        with mock.patch.object(prepare, "room", room):
            self.assertIsNone(prepare.prepare(DEV, B, "VID0001.mov"))
        self.assertEqual((self.compressed, self.probed, self.left(), os.lstat(f).st_nlink), ([], [], None, 1))

    def test_a_commit_while_a_clip_is_prepared_costs_nothing(self):
        """The batch is handed in while its last clip is being compressed: the preparation goes on with the bytes
        it holds, and ingest, which comes after it, takes what it made."""
        self.put("VID0001.mov", clip("GOOD"))
        self.during = lambda src: self.hand_in("VID0001.mov")
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual(rec["duration"], 25.0)
        self.assertEqual(os.lstat(self.inbox / B / "VID0001.mov").st_nlink, 1)
        self.during = lambda src: None
        del self.compressed[:]
        r = self.ingest()
        self.assertEqual((len(r["clips"]), self.compressed), (1, []))
        self.assertEqual(self.outcome()["status"], ("done", None))

    def test_a_clip_taken_back_while_it_was_prepared_leaves_nothing(self):
        f = self.put("VID0001.mov", clip("GOOD"))
        self.during = lambda src: drop.terminate(DEV, B, "VID0001.mov")
        self.put("VID0002.mov", clip("GOOD", 2))                            # the batch stays: only the file goes
        self.assertIsNone(prepare.prepare(DEV, B, "VID0001.mov"))
        self.assertFalse(f.exists())
        self.assertIsNone(self.left())

    def test_a_clip_sent_again_while_it_was_prepared_leaves_nothing(self):
        def again(src):
            drop.terminate(DEV, B, "VID0001.mov")
            self.put("VID0001.mov", clip("GOOD", 9))
        self.put("VID0001.mov", clip("GOOD"))
        self.put("VID0002.mov", clip("GOOD", 2))
        self.during = again
        self.assertIsNone(prepare.prepare(DEV, B, "VID0001.mov"))
        self.assertIsNone(self.left())
        self.assertEqual([f["name"] for f in prepare.waiting()], ["VID0001.mov", "VID0002.mov"])       # the new one waits its turn

    def test_a_short_clip_is_looked_at_and_not_compressed(self):
        self.put("VID0001.mov", clip("SHRT"))
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual((rec["length"], rec["repair"], self.compressed, self.clocked), (5.0, None, [], []))
        self.assertNotIn("clip", rec)
        self.assertEqual([p.name for p in self.clip_prep().iterdir()], ["prep.json"])

    def test_a_clip_that_cannot_be_read_is_noted_as_ingest_would_say_it(self):
        self.put("VID0001.mov", clip("BRKN"))
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual(rec["broken"], "ffprobe exited 1: VID0001.mov: Invalid data found when processing input (no frame in it)")   # by its name
        self.assertNotIn("error", rec)                                      # a verdict, not a preparation that failed
        self.assertEqual([p.name for p in self.clip_prep().iterdir()], ["prep.json"])
        self.assertEqual(self.compressed, [])
        self.assertEqual(prepare.waiting(), [])                             # looked at once: it does not wait again

    def test_a_rebuild_that_failed_for_the_servers_reasons_is_no_word_on_the_clip(self):
        """ffmpeg killed, or the disk full, while a recording is rebuilt says nothing of the recording. Ahead that is
        a preparation that failed, never the verdict "cannot be read"; at ingest it fails the batch for its retry,
        and nothing goes to the trash."""
        f = self.put("VID0001.mov", clip("UNFN"))

        def killed(src, dst):
            raise video.Failed(-9, ["ffmpeg"], "", "")
        with mock.patch.object(repair, "rebuild", killed):
            rec = prepare.prepare(DEV, B, "VID0001.mov")
            self.assertEqual(("broken" in rec, rec["error"][:7]), (False, "Failed:"))
            self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))
            self.hand_in("VID0001.mov")
            with self.assertRaises(video.Failed):
                self.ingest()
        self.assertEqual((self.db.batch(B)["status"], self.tree(self.data / "trash"), notes(self.db, B)), ("failed", [], {}))

    def test_an_unfinished_recording_is_rebuilt_and_its_rebuild_compressed(self):
        self.put("VID0001.mov", clip("UNFN"))
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual((rec["length"], rec["repair"], rec["duration"]), (20.0, SAID, 15.0))
        self.assertEqual(self.compressed[0].parts[-2:], ("repaired", "VID0001.mov"))                # the rebuild, named as ingest names it
        self.assertEqual(sorted(p.name for p in self.clip_prep().iterdir()), sorted(["prep.json", rec["clip"]]))   # and not kept, nor its folder

    def test_a_clock_that_runs_off_is_set_right_ahead(self):
        self.put("VID0001.mov", clip("FAST"))
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual((rec["timescale"], rec["encoded"], rec["duration"]), (2.2, 15.0, 33.0))
        self.assertTrue((self.clip_prep() / rec["clip"]).read_bytes().startswith(b"h264:33.0:FAST:"))

    def test_the_reading_of_a_clip_that_was_re_timed_is_not_filed_under_it(self):
        """A reading is of the encode before its clock was set right, and it is filed by the file's name, size and
        second: the re-timed file can have all three."""
        self.put("VID0001.mov", clip("FAST"))
        re_time = clock.fix_clock

        def same_size_and_second(path, kept, log=print, progress=None):
            st = Path(path).stat()
            k = re_time(path, kept, log, progress)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
            self.assertEqual(Path(path).stat().st_size, st.st_size)
            return k
        with mock.patch.object(clock, "fix_clock", same_size_and_second):
            rec = prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual(rec["timescale"], 2.2)
        self.assertFalse(osd._timers_cache(self.clip_prep() / rec["clip"], 2.0).exists())

    def test_a_preparation_that_fails_is_noted_and_not_tried_again(self):
        f = self.put("VID0001.mov", clip("GOOD"))
        def full(src, dst, progress=None):
            Path(dst).write_bytes(b"half an encode")
            raise video.Failed(1, "ffmpeg", stderr=f"{src}: No space left on device")
        with mock.patch.object(encode, "compress", full):
            rec = prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual(rec["error"], "Failed: ffmpeg exited 1: VID0001.mov: No space left on device")   # the file by its own name
        self.assertEqual([p.name for p in self.clip_prep().iterdir()], ["prep.json"])
        self.assertEqual((prepare.waiting(), os.lstat(f).st_nlink), ([], 1))
        self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))   # and ingest does it itself

    def test_a_disk_that_fills_under_a_clips_work_says_nothing_of_the_clip(self):
        """A full disk is the disk's failure, however it is met: by the errno of a write of the server's own, or by
        ffmpeg ending while the disk is short of the clip's room (it says a full disk by its exit and its words).
        The clip is held back: nothing is left, no second name for it, nothing noted with it."""
        f = self.put("VID0001.mov", clip("GOOD"))

        def full(src, dst, progress=None):
            Path(dst).write_bytes(b"half an encode")
            raise self.how
        with mock.patch.object(encode, "compress", full):
            for self.how in (OSError(errno.ENOSPC, "No space left on device"), OSError(errno.EDQUOT, "Disk quota exceeded")):
                with self.subTest(how=self.how), self.assertRaises(prepare.NoRoom):
                    prepare.prepare(DEV, B, "VID0001.mov")
            self.how = video.Failed(1, "ffmpeg", stderr="No space left on device")
            room = iter([True, False])                                      # room as it started, none as ffmpeg ended
            with mock.patch.object(prepare, "room", lambda name, size: next(room)), self.assertRaises(prepare.NoRoom):
                prepare.prepare(DEV, B, "VID0001.mov")
            self.assertEqual((self.left(), os.lstat(f).st_nlink), (None, 1))
            self.assertEqual([x["name"] for x in prepare.waiting()], ["VID0001.mov"])
            self.assertIn("No space left", prepare.prepare(DEV, B, "VID0001.mov")["error"])   # with room, ffmpeg's failure is the clip's

    def test_what_the_clock_found_is_said_to_whoever_listens(self):
        """Ahead there is no batch's log yet: what the clock step says of a clip goes to what hears the work (a
        terminal, when the command is run by hand), and ingest says it again from the record."""
        self.put("VID0001.mov", clip("FAST"))
        heard = []
        rec = prepare.prepare(DEV, B, "VID0001.mov", progress=heard.append)
        self.assertEqual(heard, [f"{rec['clip']}: the OSD clock runs 2.2x the clip's (a mis-stamped frame rate): re-timed to 33.0 s"])

    def test_a_record_names_its_layouts_even_when_the_clock_was_never_asked_for(self):
        """The stamp is taken where the encode asks for what hears the clock. An encode that never asks (should
        that step change) is no failed preparation: the record names the layouts as they are stored at its end."""
        self.put("VID0001.mov", clip("GOOD"))

        def encoded(use, part, log, pct=None, clocking=None):
            Path(part).write_bytes(b"h264:25.0:EVEN:x")
            return {"kept": [[0.0, 30.0]], "codec": "h264", "verified": True, "encoded": 25.0, "duration": 25.0, "timescale": None}
        with mock.patch.object(ingest, "_encoded", encoded):
            rec = prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual((rec.get("error"), rec["osd"]), (None, f"v{osd.OSD_VERSION}-one"))

    def test_the_record_names_the_layouts_the_clock_was_read_with(self):
        """A reading takes the profiles as they are stored when it starts, after the minutes of the encode, and is
        filed under those. They are the record's: not the ones of when the work began, nor the ones stored by the
        time it ended. Ingest takes the clip only while the layouts are still those."""
        f = self.put("VID0001.mov", clip("GOOD"))
        stood_in = clock.fix_clock

        def reading(path, kept, log=print, progress=None):
            k = stood_in(path, kept, log, progress)
            self.stamp = "three"                                            # a profile saved while the OSD was being read
            return k
        self.during = lambda src: setattr(self, "stamp", "two")             # and one saved while the clip was compressed
        with mock.patch.object(clock, "fix_clock", reading):
            rec = prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual(rec["osd"], f"v{osd.OSD_VERSION}-two")
        self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))   # stored now: "three"
        self.stamp = "two"
        self.assertEqual(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out")["clip"], self.data / "out" / rec["clip"])

    def test_a_reading_that_cannot_be_carried_over_costs_only_the_reading(self):
        """The reading is filed under where the encode was made and carried over to where it is kept. That saves
        automatch a reading; whatever goes wrong with it, the record and the encode are in place and stand."""
        f = self.put("VID0001.mov", clip("GOOD"))
        with mock.patch.object(osd, "carry_reading", side_effect=PermissionError(13, "Permission denied")):
            rec = prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual((rec["name"], "error" in rec, prepare.waiting()), ("VID0001.mov", False, []))
        self.assertEqual(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out")["clip"], self.data / "out" / rec["clip"])

    def test_a_preparation_cut_short_leaves_no_record(self):
        f = self.put("VID0001.mov", clip("GOOD"))

        def killed(src):
            raise KeyboardInterrupt
        self.during = killed
        with self.assertRaises(KeyboardInterrupt):
            prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual((self.left(), os.lstat(f).st_nlink), (None, 1))
        self.assertEqual([x["name"] for x in prepare.waiting()], ["VID0001.mov"])

    def test_the_reading_is_filed_where_ingest_finds_it(self):
        self.put("VID0001.mov", clip("GOOD"))
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        made = self.clip_prep() / rec["clip"]
        self.assertTrue(osd._timers_cache(made, 2.0).exists())
        self.assertEqual(json.loads(osd._timers_cache(made, 2.0).read_text())["read of"], made.read_bytes().decode())

    def test_no_clip_is_prepared_without_room_for_it(self):
        """A clip's encode and a rebuild are no larger than the clip: that much must be spare on the data's disk
        beyond what is kept free and what the declared files still to come will take."""
        data = clip("GOOD")
        self.put("VID0001.mov", data)
        drop.create(DEV, B, "VID0002.mov", 1000)                            # declared, 1000 bytes still to come
        with mock.patch.object(drop, "DROP_MIN_FREE", 5000):
            for free, want in ((5000 + 1000 + len(data) - 1, False), (5000 + 1000 + len(data), True)):
                with self.subTest(free=free), mock.patch.object(drop, "_free", lambda: free):
                    self.assertEqual(prepare.room("VID0001.mov", len(data)), want)
                    if want:
                        self.assertIsNotNone(prepare.prepare(DEV, B, "VID0001.mov"))
                    else:
                        with self.assertRaises(prepare.NoRoom) as held:     # held back: said apart from "nothing to prepare"
                            prepare.prepare(DEV, B, "VID0001.mov")
                        self.assertNotIsInstance(held.exception, prepare.NoRoomTwice)
                        self.assertIsNone(self.left())
        with mock.patch.object(drop, "_free", lambda: 0):
            self.assertTrue(prepare.room("a.bbl", 10))                      # a log's room is the cache's

    def test_a_recording_to_rebuild_needs_room_for_its_rebuild_and_for_its_encode(self):
        """The rebuild is on the disk while it is compressed, and each may be as large as the clip: twice the clip
        in all. So room is asked again once the look says "rebuilt", and a clip short of it is held back with
        nothing left, not failed."""
        data = clip("UNFN")
        self.put("VID0001.mov", data)
        rebuild = repair.rebuild

        def on_a_disk(src, dst):
            r = rebuild(src, dst)
            self.free -= len(data)                                          # the rebuild takes its room
            return r
        with mock.patch.object(repair, "rebuild", on_a_disk), mock.patch.object(drop, "_free", lambda: self.free):
            self.free = 2 * len(data) - 1
            with self.assertRaises(prepare.NoRoomTwice):                    # said apart: the turn asks twice for this clip from now on
                prepare.prepare(DEV, B, "VID0001.mov")
            self.assertEqual((self.compressed, self.left()), ([], None))
            self.free = 2 * len(data)
            self.assertEqual(prepare.prepare(DEV, B, "VID0001.mov")["repair"], SAID)
        self.put("VID0002.mov", clip("GOOD"))                               # one that needs no rebuild is asked once
        with mock.patch.object(drop, "_free", lambda: len(data)):
            self.assertIsNotNone(prepare.prepare(DEV, B, "VID0002.mov"))

    def test_clips_can_be_left_out(self):
        self.put("VID0001.mov", clip("GOOD"))
        self.put(NAME, LOG)
        with mock.patch.object(prepare, "PREP_CLIPS", False):
            self.assertEqual([f["name"] for f in prepare.waiting()], [NAME])
            self.assertIsNone(prepare.prepare(DEV, B, "VID0001.mov"))
            self.assertIsNotNone(prepare.prepare(DEV, B, NAME))
        self.assertIsNone(self.left())

    def test_what_was_made_with_other_numbers_is_made_again(self):
        self.put("VID0001.mov", clip("GOOD"))
        prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual(prepare.waiting(), [])
        for mod, name, value in ((encode, "THRESHOLD", 34), (encode, "CHANGE", 9.0), (encode, "MIN_GAP", 4.0), (encode, "PAD", 2.0), (encode, "RATE", 4),
                                 (clock, "CLOCK_TOL", 0.1), (clock, "CLOCK_EVEN", 0.05), (encode, "H264_ARGS", ["-c:v", "libx264", "-crf", "20"]),
                                 (prepare, "VERSION", prepare.VERSION + 1)):
            with self.subTest(number=name), mock.patch.object(mod, name, value):
                self.assertEqual([f["name"] for f in prepare.waiting()], ["VID0001.mov"])


class TakeTest(_Clips):
    def both(self, *clips: bytes, prepared=None) -> tuple[dict, dict]:
        """The same clips handed in twice, once prepared ahead: what each batch became."""
        names = [f"VID000{i + 1}.mov" for i in range(len(clips))]
        for batch, date, ahead in ((B, "2026-10-11", True), (LATER, "2026-10-12", False)):
            for n, data in zip(names, clips):
                self.put(n, data, batch)
            if ahead:
                for n in names if prepared is None else prepared:
                    prepare.prepare(DEV, batch, n)
                del self.compressed[:], self.probed[:], self.clocked[:], self.rebuilt[:]
                self.at_ingest = None
            self.hand_in(*names, batch=batch, date=date)
            self.ingest(batch)
            if ahead:
                self.at_ingest = (list(self.compressed), list(self.probed), list(self.clocked), list(self.rebuilt))
        self.assertEqual(self.aside(), [])                                  # nothing went wrong with what was prepared, or with none
        return self.outcome(B), self.outcome(LATER)

    def test_the_batchs_log_says_the_same_of_clips_that_were_prepared(self):
        """What the clock found of a clip is in its batch's log either way, by the clip's own file, and so is how
        a recording was rebuilt and what went into the trash. A clip prepared ahead adds its one line and takes
        none away."""
        self.both(clip("FAST"), clip("UNFN"), clip("GOOD"), clip("SHRT"), clip("BRKN"))
        ahead, plain = self.words(B), self.words(LATER)
        self.assertEqual([line for line in ahead if not line.endswith(": prepared ahead")], plain)
        self.assertEqual(len(ahead) - len(plain), 3)
        self.assertEqual([line for line in plain if "re-timed" in line],
                         ["<clip>.mp4: the OSD clock runs 2.2x the clip's (a mis-stamped frame rate): re-timed to 33.0 s"])

    def test_what_a_rebuild_says_of_its_file_reads_the_same_ahead(self):
        """A rebuild ffmpeg refuses to write says so by the file it was writing. That is the clip's own name ahead
        as at ingest: what the record says of the clip is what ingest notes of it (ingest looks itself, and takes
        no such word from the record)."""
        def refused(src, dst):
            raise repair.NotRepairable(f"ffmpeg could not write its frames: {Path(dst).name}: Invalid argument")
        with mock.patch.object(repair, "rebuild", refused):
            self.put("VID0001.mov", clip("UNFN"))
            rec = prepare.prepare(DEV, B, "VID0001.mov")
            self.hand_in("VID0001.mov")
            self.ingest()
        self.assertIn("(ffmpeg could not write its frames: VID0001.mov: Invalid argument)", rec["broken"])
        self.assertEqual(rec["broken"], notes(self.db, B)["VID0001.mov"]["error"])       # ingest's own look, in the same words

    def test_a_clip_a_killed_run_had_taken_is_still_asked_for_what_was_prepared(self):
        """An ingest that was killed after it took a clip out of the inbox leaves the clip in its work folder, and
        the retry goes on from there. It is the same file: what was prepared of it is taken then."""
        self.put("VID0001.mov", clip("GOOD"))
        self.put("VID0002.mov", clip("FAST"))
        for n in ("VID0001.mov", "VID0002.mov"):
            prepare.prepare(DEV, B, n)
        self.hand_in("VID0001.mov", "VID0002.mov")
        del self.compressed[:]

        def killed(*a):
            raise KeyboardInterrupt
        with mock.patch.object(prepare, "take", killed), self.assertRaises(KeyboardInterrupt):
            self.ingest()
        self.assertEqual((self.files(ingest.ORIGINALS_DIR / ".ingest" / B / "taken"), sorted(p.name for p in (ingest.INBOX_DIR / B).glob("VID*"))),
                         (["VID0001.mov"], ["VID0002.mov"]))                # one taken, one still as it was handed in
        self.ingest()
        self.assertEqual((self.compressed, self.outcome()["status"], self.aside()), ([], ("done", None), []))
        self.assertEqual(sum(line.endswith(": prepared ahead") for line in self.words()), 2)

    def test_a_batch_with_a_log_and_clips_all_prepared_comes_out_as_without(self):
        """The usual batch: a flash dump and the day's clips, every one of them prepared before the commit."""
        for batch, date, ahead in ((B, "2026-10-11", True), (LATER, "2026-10-12", False)):
            names = {"VID0001.mov": clip("GOOD"), "VID0002.mov": clip("FAST"), "VID0003.mov": clip("UNFN"), NAME: LOG}
            for n, data in names.items():
                self.put(n, data, batch)
                if ahead:
                    self.assertNotIn("error", prepare.prepare(DEV, batch, n))
            del self.compressed[:]
            with mock.patch.object(ingest, "_decode", lambda logs: self.decoded.extend(logs)):
                self.hand_in(*names, batch=batch, date=date)
                self.ingest(batch)
            if ahead:
                self.assertEqual((self.compressed, self.decoded), ([], [NAME]))    # the decode's child finds the arms there (its own test)
        one, two = self.outcome(B), self.outcome(LATER)
        self.assertEqual(one, two)
        self.assertEqual((one["status"], len(one["clips"]), self.aside()), (("done", None), 3, []))
        said = self.words(B)
        self.assertEqual([line for line in said if not line.endswith(" ahead")], self.words(LATER))
        self.assertEqual(sorted(line.split(": ", 1)[1] for line in said if line.endswith(" ahead")), ["decoded ahead"] + ["prepared ahead"] * 3)

    def test_ingest_takes_what_was_prepared(self):
        f = self.put("VID0001.mov", clip("GOOD"))
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        made = self.clip_prep() / rec["clip"]
        ino = os.lstat(made).st_ino
        self.hand_in("VID0001.mov")
        del self.compressed[:], self.probed[:], self.clocked[:], self.fresh[:]
        r = self.ingest()
        self.assertEqual((self.compressed, self.probed, self.clocked), ([], [], []))    # nothing of it done again
        self.assertEqual(self.fresh[:1], [True])                            # compared with the layouts as they are stored now
        v, = self.db.load("2026-10-11-park")["videos"]
        self.assertEqual((v["name"], v["duration"], v["codec"], v["cuts"], v.get("timescale")), ("2026-10-11_001", 25.0, "h264", [[0.0, 4.0], [9.0, 30.0]], None))
        self.assertEqual(os.lstat(self.data / "videos" / "2026-10-11-park" / v["file"]).st_ino, ino)   # moved, not made again
        self.assertEqual(r["clips"], [v["file"]])
        self.assertIn(f"{B}: 2026-10-11_001: prepared ahead", self.said)
        self.assertEqual((self.left(), self.tree(self.data / "originals" / ".ingest")), (None, []))   # and nothing of it is left

    def test_prepared_or_not_a_batch_comes_out_the_same(self):
        ahead, plain = self.both(clip("GOOD", 1), clip("SHRT"), clip("UNFN"), clip("BRKN"), clip("FAST"), clip("UNSH"), clip("GOOD", 7))
        self.assertEqual(ahead, plain)
        self.assertEqual(ahead["status"], ("done", None))
        self.assertEqual([(v["source"], v["number"], v["duration"], v["timescale"], v["kept"]) for v in ahead["clips"]],
                         [("VID0001.mov", "_001", 25.0, None, True), ("VID0003.mov", "_002", 15.0, None, False),
                          ("VID0005.mov", "_003", 33.0, 2.2, True),         # its own length: the encode's 15 s, re-timed
                          ("VID0007.mov", "_004", 25.0, None, True)])
        self.assertEqual({k: (v["kept"], v["trash"] and v["trash"].split("/")[0], v["length"], v["repair"]) for k, v in ahead["notes"].items()},
                         {"VID0001.mov": (True, None, None, None), "VID0002.mov": (False, "short", 5.0, None), "VID0003.mov": (True, None, None, SAID),
                          "VID0004.mov": (False, "broken", None, None), "VID0005.mov": (True, None, None, None),
                          "VID0006.mov": (False, "short", 4.0, SAID), "VID0007.mov": (True, None, None, None)})
        self.assertEqual(ahead["notes"]["VID0004.mov"]["error"], "ffprobe exited 1: VID0004.mov: Invalid data found when processing input (no frame in it)")
        self.assertEqual(ahead["result"], {"clips": 4, "logs": [], "short": ["VID0002.mov", "VID0006.mov"], "broken": ["VID0004.mov"],
                                           "repaired": ["VID0003.mov", "VID0006.mov"]})
        self.assertEqual([len(v["reading"]) for v in ahead["clips"]], [1, 1, 0, 1])          # a re-timed clip's reading is of a file that is no more
        # and of the work, the looks at the clips that go into the trash were left to ingest, each made twice: a
        # word that sets a clip aside (it cannot be read, it is too short) is never taken from what was prepared,
        # and is checked by a second look before it is acted on. The unfinished short one is rebuilt for each
        compressed, probed, clocked, rebuilt = self.at_ingest
        self.assertEqual((compressed, clocked, [p.name for p in rebuilt], [p.name for p in probed]),
                         ([], [], ["VID0004.mov"] * 2 + ["VID0006.mov"] * 2, ["VID0002.mov"] * 2 + ["VID0004.mov"] * 2 + ["VID0006.mov"] * 2))

    def test_that_a_clip_cannot_be_read_is_never_taken_from_what_was_prepared(self):
        """ffprobe ending above 0 for the server's own reasons (no memory, no file handles, while an encode runs
        beside it) reads as "cannot be read". Taken from here that word would stand for days and send a good clip to
        the trash; ingest's own look is milliseconds."""
        f = self.put("VID0001.mov", clip("GOOD"))

        def no_memory(path, cached_only=False):
            raise video.Unreadable(1, ["ffprobe", str(path)], "", f"{path}: Cannot allocate memory")
        with mock.patch.object(video, "probe", no_memory):
            self.assertIn("Cannot allocate memory", prepare.prepare(DEV, B, "VID0001.mov")["broken"])
        self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))
        self.hand_in("VID0001.mov")
        self.ingest()
        self.assertEqual((self.outcome()["status"], self.tree(self.data / "trash"), len(self.compressed)), (("done", None), [], 1))

    def test_with_the_clips_switched_off_none_that_was_prepared_before_is_taken(self):
        """The switch is for when prepared clips are in doubt, too: one prepared before it was set is left, and
        ingest compresses the clip. It goes with the batch like the rest."""
        f = self.put("VID0001.mov", clip("GOOD"))
        prepare.prepare(DEV, B, "VID0001.mov")
        with mock.patch.object(prepare, "PREP_CLIPS", False):
            self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))
            self.assertEqual(self.tree(self.data / "out"), [])
            self.hand_in("VID0001.mov")
            del self.compressed[:]
            self.ingest()
        self.assertEqual((len(self.compressed), self.outcome()["status"], self.left(), self.aside()), (1, ("done", None), None, []))
        self.assertNotIn(f"{B}: 2026-10-11_001: prepared ahead", self.said)

    def test_only_what_was_prepared_is_taken(self):
        ahead, plain = self.both(clip("GOOD", 1), clip("GOOD", 2), clip("GOOD", 3), prepared=["VID0002.mov"])
        self.assertEqual(ahead, plain)
        self.assertEqual([p.name for p in self.at_ingest[0]], ["VID0001.mov", "VID0003.mov"])
        self.assertEqual(self.db.batch_clips(B).keys(), {"VID0001.mov", "VID0002.mov", "VID0003.mov"})

    def test_the_progress_says_prepared(self):
        self.put("VID0001.mov", clip("GOOD"))
        self.put("VID0002.mov", clip("GOOD", 2))
        prepare.prepare(DEV, B, "VID0001.mov")
        self.hand_in("VID0001.mov", "VID0002.mov")
        seen, real = [], Db.set_batch

        def set_batch(db, batch, **fields):
            if fields.get("progress"):
                seen.append((fields["progress"].get("step"), fields["progress"].get("clip"), fields["progress"].get("pct")))
            return real(db, batch, **fields)
        with mock.patch.object(Db, "set_batch", set_batch):
            self.ingest()
        self.assertEqual(seen[:5], [("prepared", "2026-10-11_001", None), ("compress", "2026-10-11_002", 0), ("compress", "2026-10-11_002", 50),
                                    ("clock", "2026-10-11_002", 0), ("clock", "2026-10-11_002", 100)])

    def test_an_encode_tells_how_far_it_is_and_its_clock_is_asked_for_once_it_is_compressed(self):
        """ingest._encoded is the one way a clip is made, at ingest and ahead: the compression's progress goes to
        `pct`, and what hears the clock's reading is asked for only when the compression is done (the batch's
        progress changes its step there)."""
        f = self.data / "VID0001.mov"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(clip("GOOD"))
        order = []
        self.during = lambda src: order.append("compressing")

        def clocking():
            order.append("clock asked")
            return lambda x: order.append(("clock", x))
        made = ingest._encoded(f, self.data / "out.mp4", self.said.append, lambda x: order.append(("compress", x)), clocking)
        self.assertEqual(order, ["compressing", ("compress", 0.5), "clock asked", ("clock", 1.0)])
        self.assertEqual((made["encoded"], made["duration"], made["timescale"]), (25.0, 25.0, None))

    def test_another_file_under_the_name_is_compressed_by_ingest(self):
        f = self.put("VID0001.mov", clip("GOOD"))
        prepare.prepare(DEV, B, "VID0001.mov")
        other = clip("GOOD", 5)
        st = os.lstat(f)
        held = f.with_name("held.mov")
        os.link(f, held)                                                    # the old file lives on under another name while the
        f.unlink()                                                          # new one is made: its inode cannot be handed back
        f.write_bytes(other)                                                # as long, written when the first was: another file all the same
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
        held.unlink()
        self.hand_in("VID0001.mov")
        self.ingest()
        self.assertEqual(len(self.compressed), 2)
        v, = self.db.load("2026-10-11-park")["videos"]
        self.assertTrue((self.data / "videos" / "2026-10-11-park" / v["file"]).read_bytes().endswith(hashlib.sha1(other).hexdigest().encode()))
        self.assertIsNone(self.left())                 # what was prepared for the first went with the batch

    def test_what_was_prepared_under_other_layouts_or_numbers_is_not_taken(self):
        cases = {"layouts": lambda: setattr(self, "stamp", "two"), "threshold": lambda: mock.patch.object(encode, "THRESHOLD", 34).start(),
                 "version": lambda: mock.patch.object(prepare, "VERSION", prepare.VERSION + 1).start(),
                 "reader": lambda: mock.patch.object(osd, "OSD_VERSION", osd.OSD_VERSION + 1).start()}
        self.addCleanup(mock.patch.stopall)
        for i, (what, change) in enumerate(cases.items()):
            with self.subTest(changed=what):
                batch = f"20261011-10000{i}-ab12"
                self.put("VID0001.mov", clip("GOOD", i), batch)
                prepare.prepare(DEV, batch, "VID0001.mov")
                self.hand_in("VID0001.mov", batch=batch)
                del self.compressed[:]
                change()
                self.ingest(batch)
                self.assertEqual([p.name for p in self.compressed], ["VID0001.mov"])
                self.assertEqual(self.db.batch(batch)["status"], "done")

    def test_a_record_without_its_encode_is_not_taken(self):
        f = self.put("VID0001.mov", clip("GOOD"))
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        made = self.clip_prep() / rec["clip"]
        encode_of_another = made.read_bytes()
        made.unlink()
        self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))
        elsewhere = self.data / "videos" / "x.mp4"                         # a clip of the library's
        elsewhere.parent.mkdir(parents=True)
        elsewhere.write_bytes(encode_of_another)
        made.symlink_to(elsewhere)                                          # a link where the encode should be
        self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))
        made.unlink()
        for bad in ("", None, 7, "gone.mp4"):                               # no encode here: nothing to take, and nothing wrong
            with self.subTest(clip=bad):
                (self.clip_prep() / "prep.json").write_text(json.dumps(rec | {"clip": bad}))
                self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))
        (self.clip_prep() / "prep.json").write_text(json.dumps(rec | {"clip": "../../../../videos/x.mp4"}))
        with self.assertRaises(ValueError):                                 # a record nothing here wrote: ingest says so, and compresses
            prepare.take(DEV, B, "VID0001.mov", f, self.data / "out")
        self.assertEqual((self.tree(self.data / "out"), elsewhere.read_bytes()), ([], encode_of_another))   # and nothing was moved

    def test_an_encode_that_is_not_all_there_is_not_taken(self):
        """The record is written beside the encode and neither is synced: after a crash of the host the record can
        be whole and the encode short. The record says how long the encode was made; one of another length is not
        taken, and ingest compresses the clip itself."""
        f = self.put("VID0001.mov", clip("GOOD"))
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        made = self.clip_prep() / rec["clip"]
        whole = made.read_bytes()
        self.assertEqual(rec["size"], len(whole))
        for there in (whole[:-1], b"", whole + b"x"):
            with self.subTest(size=len(there)):
                made.write_bytes(there)
                self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))
        made.write_bytes(whole)
        (self.clip_prep() / "prep.json").write_text(json.dumps({k: v for k, v in rec.items() if k != "size"}))
        self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))   # a record that does not say vouches for none
        self.assertEqual(self.tree(self.data / "out"), [])
        (self.clip_prep() / "prep.json").write_text(json.dumps(rec))
        self.assertEqual(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out")["clip"], self.data / "out" / rec["clip"])
        self.hand_in("VID0001.mov", batch=B)                                # and through ingest: the short one is compressed again
        self.put("VID0001.mov", clip("GOOD", 1), LATER)
        rec = prepare.prepare(DEV, LATER, "VID0001.mov")
        (self.clip_prep(batch=LATER) / rec["clip"]).write_bytes(b"h264:25.0:EVEN:cut")
        self.hand_in("VID0001.mov", batch=LATER, date="2026-10-12")
        del self.compressed[:]
        self.ingest(LATER)
        self.assertEqual((len(self.compressed), self.outcome(LATER)["status"]), (1, ("done", None)))
        self.assertNotIn(b"cut", self.outcome(LATER)["clips"][0]["encode"])

    def test_a_record_whose_codec_is_no_word_is_not_taken(self):
        """Every field of the record is read as what it should be before anything is moved; the codec went into
        the clip's row as it stood, and a list there failed the batch."""
        f = self.put("VID0001.mov", clip("GOOD"))
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        for bad in (["h264"], 7, {"codec": "h264"}):
            with self.subTest(codec=bad):
                (self.clip_prep() / "prep.json").write_text(json.dumps(rec | {"codec": bad}))
                self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))
        self.assertEqual(self.tree(self.data / "out"), [])
        self.hand_in("VID0001.mov")
        del self.compressed[:]
        self.ingest()
        self.assertEqual((len(self.compressed), self.outcome()["status"], self.outcome()["clips"][0]["codec"]), (1, ("done", None), "h264"))
        (self.clip_prep() / "prep.json").parent.mkdir(parents=True)
        (self.clip_prep() / "prep.json").write_text(json.dumps(rec | {"codec": None}))     # none known is a word
        (self.clip_prep() / rec["clip"]).write_bytes(b"x" * rec["size"])
        g = self.data / "taken.mov"
        g.write_bytes(b"")
        with mock.patch.object(drop, "file_stamp", lambda p: rec["stamp"]):
            self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", g, self.data / "out")["codec"])

    def test_that_a_clip_is_too_short_is_never_taken_from_what_was_prepared(self):
        """A look whose read of the index failed can call a ten-minute clip 0.2 s long, and ffprobe ends well with it.
        Taken from here that word sent the good clip into the trash days later, with no ffprobe asked again; ingest
        looks itself, and checks what it finds before a clip is set aside."""
        f = self.put("VID0001.mov", clip("GOOD"))
        with mock.patch.object(video, "probe", lambda path, cached_only=False: {"duration": 0.2, "codec": "mjpeg"}):
            self.assertEqual(prepare.prepare(DEV, B, "VID0001.mov")["length"], 0.2)
        self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))
        self.hand_in("VID0001.mov")
        self.ingest()                                                       # and through ingest: kept, by its own look
        self.assertEqual(([v["name"] for v in self.db.load("2026-10-11-park")["videos"]], sorted(self.db.short_clips(B))), (["2026-10-11_001"], []))

    def test_a_clip_a_higher_bar_calls_short_goes_to_the_trash_with_its_encode_left_behind(self):
        """What counts as short is ingest's to say when it runs: a clip prepared as one to keep and short by then is
        binned, and one prepared as short and long enough by then is compressed."""
        self.put("VID0001.mov", clip("GOOD"))
        self.put("VID0002.mov", clip("SHRT"))
        prepare.prepare(DEV, B, "VID0001.mov")
        prepare.prepare(DEV, B, "VID0002.mov")
        self.hand_in("VID0001.mov", "VID0002.mov")
        del self.compressed[:]
        with mock.patch.object(ingest, "SHORT_CLIP", 35.0):
            self.ingest()
        self.assertEqual((sorted(self.db.short_clips(B)), self.compressed), (["VID0001.mov", "VID0002.mov"], []))
        self.assertEqual((self.left(), self.tree(self.data / "originals" / ".ingest")), (None, []))
        self.put("VID0003.mov", clip("SHRT", 3), LATER)
        prepare.prepare(DEV, LATER, "VID0003.mov")
        self.hand_in("VID0003.mov", batch=LATER, date="2026-10-12")
        with mock.patch.object(ingest, "SHORT_CLIP", 4.0):
            self.ingest(LATER)
        self.assertEqual(([p.name for p in self.compressed], len(self.db.load("2026-10-12-park")["videos"])), (["VID0003.mov"], 1))
        self.assertEqual(self.aside(), [])                                  # no encode of it here is nothing gone wrong

    def test_settle_take_or_clear_raising_fails_no_batch(self):
        for i, step in enumerate(("settle", "take", "clear")):
            with self.subTest(step=step):
                batch = f"20261011-10000{i}-ab12"
                self.put("VID0001.mov", clip("GOOD", i), batch)
                prepare.prepare(DEV, batch, "VID0001.mov")
                self.hand_in("VID0001.mov", batch=batch)
                del self.said[:], self.compressed[:]
                with mock.patch.object(prepare, step, side_effect=RuntimeError("the disk is gone")):
                    self.ingest(batch)
                row = self.db.batch(batch)
                self.assertEqual((row["status"], row["error"], row["result"]["clips"]), ("done", None, [f"2026-10-11_00{i + 1}"]))
                self.assertEqual(self.aside(), [f"{batch}: what was prepared is left aside: RuntimeError: the disk is gone"])
                self.assertEqual(len(self.compressed), 1 if step == "take" else 0)

    def test_a_retry_takes_what_the_failed_run_left_prepared(self):
        """A batch that fails keeps what was prepared for it: the clips its retry still has to do are taken then."""
        for n in (1, 2):
            self.put(f"VID000{n}.mov", clip("GOOD", n))
            prepare.prepare(DEV, B, f"VID000{n}.mov")
        self.hand_in("VID0001.mov", "VID0002.mov")
        del self.compressed[:]
        real, n = Db.record_ingested, [0]

        def record(db, *a, **k):
            n[0] += 1
            if n[0] == 1:
                raise RuntimeError("database is locked")
            return real(db, *a, **k)
        with mock.patch.object(Db, "record_ingested", record), self.assertRaises(RuntimeError):
            self.ingest()
        self.assertEqual(self.db.batch(B)["status"], "failed")
        self.assertTrue((self.inbox / B / "VID0001.mov").exists())           # back in the batch, as any clip that failed
        self.assertEqual(sorted(p.name for p in self.clip_prep("VID0002.mov").iterdir())[-1], "prep.json")
        self.db.retry_batch(B)
        self.ingest()
        self.assertEqual(self.db.batch(B)["status"], "done")
        self.assertEqual([p.name for p in self.compressed], ["VID0001.mov"])   # its encode went with the failure; the second clip's was still there
        self.assertEqual([v["name"] for v in self.db.load("2026-10-11-park")["videos"]], ["2026-10-11_001", "2026-10-11_002"])
        self.assertEqual((self.left(), self.tree(self.data / "originals" / ".ingest")), (None, []))

    def test_a_batch_put_there_by_hand_takes_nothing(self):
        """A folder put into the inbox by hand has no device: what a device prepared under that very batch id and name is not looked
        at, not taken and not cleared, and the batch's log says nothing of it."""
        self.put("VID0001.mov", clip("GOOD"))
        prepare.prepare(DEV, B, "VID0001.mov")
        before = self.tree(self.data / "prep")
        d = self.inbox / B
        d.mkdir(parents=True)
        shutil.copy2(self.staged("VID0001.mov"), d / "VID0001.mov")
        (d / ".done").write_text("")
        del self.compressed[:]
        with mock.patch.object(prepare, "take", wraps=prepare.take) as take, mock.patch.object(prepare, "settle", wraps=prepare.settle) as settle, \
                mock.patch.object(prepare, "clear", wraps=prepare.clear) as clear:
            self.ingest(B)
        self.assertEqual((take.called, settle.called, clear.called, len(self.compressed)), (False, False, False, 1))
        self.assertEqual((self.aside(), self.tree(self.data / "prep")), ([], before))

    def test_two_devices_under_one_batch_id_each_have_their_own(self):
        self.put("VID0001.mov", clip("GOOD", 1))
        self.put("VID0001.mov", clip("FAST", 2), device=OTHER)
        prepare.prepare(DEV, B, "VID0001.mov")
        prepare.prepare(OTHER, B, "VID0001.mov")
        self.hand_in("VID0001.mov", device=OTHER)
        del self.compressed[:]
        self.ingest()
        v, = self.db.load("2026-10-11-park")["videos"]
        self.assertEqual((v["timescale"], self.compressed), (2.2, []))      # the other device's clip, with what was prepared of it
        self.assertEqual(self.tree(self.data / "prep" / OTHER), [])
        self.assertEqual(len(self.tree(self.data / "prep" / DEV / B / "VID0001.mov")), 2)   # the first device's batch is still on its way


class LeftoverTest(_Clips):
    """A preparation that was killed leaves its work folder, and in it a second name for the staged file: the inbox
    takes no file with two."""
    def killed(self, name: str = "VID0001.mov", batch: str = B) -> Path:
        f = self.put(name, clip("GOOD"), batch)
        self.clip_prep(name, batch).parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=f".{name}.", dir=self.clip_prep(name, batch).parent))
        os.link(f, work / "source.mov")
        (work / "half.mp4").write_bytes(b"half an encode")
        return f

    def test_ingest_clears_what_a_killed_preparation_left_before_it_looks_at_the_batch(self):
        self.killed()
        self.hand_in("VID0001.mov")
        self.assertEqual(os.lstat(self.inbox / B / "VID0001.mov").st_nlink, 2)
        self.ingest()
        self.assertEqual(self.outcome()["status"], ("done", None))
        self.assertEqual((len(self.compressed), self.left()), (1, None))

    def test_a_server_that_starts_clears_what_the_one_before_left(self):
        from acroscope.server import jobs
        f = self.killed()
        other = self.killed("VID0009.mov", LATER)
        self.put("VID0002.mov", clip("GOOD", 2))
        prepare.prepare(DEV, B, "VID0002.mov")
        log = self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        cut = self.cache / "prep" / DEV / B / f".{NAME}.abcdefgh"
        (cut / "arms").mkdir(parents=True)
        with mock.patch("builtins.print"):
            jobs.first_start()
        self.assertEqual((os.lstat(f).st_nlink, os.lstat(other).st_nlink, cut.exists()), (1, 1, False))
        self.assertEqual(sorted(p.name for p in (self.data / "prep" / DEV / B).iterdir()), ["VID0002.mov"])   # what was finished stays
        self.assertTrue((self.cache / "prep" / DEV / B / NAME / "prep.json").exists())
        self.assertFalse((self.data / "prep" / DEV / LATER).exists())       # and an emptied folder goes
        self.assertEqual(self.db.sessions(), [])                            # nothing read in from outside the scratch

    def test_clearing_what_was_left_follows_no_link_and_takes_only_its_own(self):
        """As the daily sweep: only prep/<device>/<batch>/ by the names a device and a batch have, real folders,
        in either place. What a link leads to stays, and so does what is named otherwise."""
        elsewhere = self.data / "elsewhere"
        for d in (elsewhere / B / ".VID0001.mov.abcdefgh", elsewhere / ".a.bbl.abcdefgh"):
            d.mkdir(parents=True)
            (d / "kept.bin").write_bytes(b"someone's")
        before = self.tree(elsewhere)
        for root in (self.data / "prep", self.cache / "prep"):
            (root / DEV).mkdir(parents=True)
            (root / OTHER).symlink_to(elsewhere)                            # by a device's name
            (root / DEV / LATER).symlink_to(elsewhere)                      # by a batch's name, in a device's own folder
            for own in (root / "not-a-device" / B / ".x.abcdefgh", root / DEV / "not-a-batch" / ".x.abcdefgh", root / DEV / B / ".VID0001.mov.abcdefgh"):
                own.mkdir(parents=True)
        drop.settle()
        self.assertEqual(self.tree(elsewhere), before)
        for root in (self.data / "prep", self.cache / "prep"):
            self.assertEqual(self.tree(root), sorted([DEV, f"{DEV}/{LATER}", f"{DEV}/not-a-batch", f"{DEV}/not-a-batch/.x.abcdefgh",
                                                      OTHER, "not-a-device", f"not-a-device/{B}", f"not-a-device/{B}/.x.abcdefgh"]))
        drop.settle(DEV, LATER)                                             # a batch's own, asked for by name: the link is not gone into
        self.assertEqual(self.tree(elsewhere), before)

    def test_a_preparation_the_server_gave_up_on_leaves_no_link(self):
        f = self.killed()
        prepare.failed(DEV, B, "VID0001.mov", self.stamp_of(f), "the preparation took over 1800 s")
        self.assertEqual(os.lstat(f).st_nlink, 1)
        self.assertEqual(self.tree(self.data / "prep" / DEV / B), ["VID0001.mov", "VID0001.mov/prep.json"])
        self.assertEqual(prepare.waiting(), [])
        self.assertIsNone(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out"))


    def test_a_preparation_that_was_done_when_the_server_gave_up_on_it_stands(self):
        """The child's last step comes after the record and the encode are in place (the reading is carried over
        to where they are). Stopped at its limit there, or ended badly after it, the work is done all the same:
        it stays, where it was thrown away and noted as failed for good. What was left beside it goes."""
        f = self.put("VID0001.mov", clip("GOOD"))
        rec = prepare.prepare(DEV, B, "VID0001.mov")
        left = self.clip_prep().parent / ".VID0001.mov.abcdefgh"
        left.mkdir()
        os.link(f, left / "source.mov")
        prepare.failed(DEV, B, "VID0001.mov", self.stamp_of(f), "it took over 1800 s")
        self.assertEqual((os.lstat(f).st_nlink, left.exists()), (1, False))
        self.assertEqual(json.loads((self.clip_prep() / "prep.json").read_text()), rec)
        self.assertEqual(prepare.waiting(), [])
        self.assertEqual(prepare.take(DEV, B, "VID0001.mov", f, self.data / "out")["clip"], self.data / "out" / rec["clip"])
        g = self.put("VID0002.mov", clip("GOOD", 2))                        # not so a record of another file, or one that says it failed
        prepare.prepare(DEV, B, "VID0002.mov")
        prepare.failed(DEV, B, "VID0002.mov", [1, 2, 3], "it took over 1800 s")
        self.assertFalse(self.clip_prep("VID0002.mov").exists())            # the file is not that one any more: nothing noted, nothing kept
        prepare.failed(DEV, B, "VID0002.mov", self.stamp_of(g), "it ended with 1")
        prepare.failed(DEV, B, "VID0002.mov", self.stamp_of(g), "it took over 1800 s")
        self.assertEqual(json.loads((self.clip_prep("VID0002.mov") / "prep.json").read_text())["error"], "it took over 1800 s")


class CleanupClipsTest(_Clips):
    def prepared(self, *names: str, batch: str = B, device: str = DEV) -> None:
        for i, n in enumerate(names):
            self.put(n, LOG if n.endswith(".bbl") else clip("GOOD", i), batch, device)
            prepare.prepare(device, batch, n)

    def test_a_clip_taken_back_takes_what_was_prepared_for_it(self):
        self.prepared("VID0001.mov", "VID0002.mov", NAME)
        drop.terminate(DEV, B, "VID0001.mov")
        self.assertEqual(sorted(p.name for p in (self.data / "prep" / DEV / B).iterdir()), ["VID0002.mov"])
        self.assertTrue((self.cache / "prep" / DEV / B / NAME).is_dir())
        drop.terminate(DEV, B, NAME)
        drop.terminate(DEV, B, "VID0002.mov")                               # the last file: the batch, and both its folders
        self.assertEqual((self.left(), self.tree(self.cache / "prep"), (self.cache / "prep").exists()), (None, [], False))

    def test_a_batch_nobody_finishes_and_a_device_revoked(self):
        self.prepared("VID0001.mov", NAME)
        self.prepared("VID0001.mov", batch=LATER, device=OTHER)
        old = time.time() + 8 * 86400
        with mock.patch.object(drop, "_last", lambda d: old if d.parent.name == OTHER else 0.0):
            self.assertEqual(drop.expire(now=old, log=lambda m: None), [f"{DEV}/{B}"])
        self.assertEqual((self.tree(self.data / "prep" / DEV), self.tree(self.cache / "prep")), ([], []))
        self.assertEqual(len(self.tree(self.data / "prep" / OTHER)), 4)
        drop.forget(OTHER)
        self.assertIsNone(self.left())

    def test_the_housekeeping_keeps_what_a_batch_in_the_inbox_may_still_take(self):
        self.prepared("VID0001.mov")
        self.hand_in("VID0001.mov")
        drop.expire(log=lambda m: None)
        self.assertEqual(len(self.tree(self.clip_prep())), 2)
        shutil.rmtree(self.inbox / B)                                       # the batch removed by hand, never ingested
        drop.expire(log=lambda m: None)
        self.assertIsNone(self.left())

    def test_what_the_commit_leaves_out_goes_with_the_batch(self):
        self.prepared("VID0001.mov", "VID0002.mov")
        self.hand_in("VID0001.mov")                                         # the second clip is not in the manifest
        self.ingest()
        self.assertIsNone(self.left())


class GiveBackTest(_Clips):
    """The data's disk when it runs short: what is prepared is a head start, an upload is the day's flying. The drop
    gives prepared clips' encodes back before it says it is full."""
    def setUp(self):
        super().setUp()
        for n, batch in ((1, B), (2, B), (3, LATER)):
            self.put(f"VID000{n}.mov", clip("GOOD", n), batch)
            prepare.prepare(DEV, batch, f"VID000{n}.mov")
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        self.one, self.two, self.three = (self.encode(f"VID000{n}.mov", batch).stat().st_size for n, batch in ((1, B), (2, B), (3, LATER)))
        self.free = 1 << 40
        for p in (mock.patch.object(drop, "DROP_MIN_FREE", 10_000), mock.patch.object(drop, "_free", lambda: self.free)):
            p.start()
            self.addCleanup(p.stop)

    def encode(self, name: str, batch: str = B) -> Path:
        return next(p for p in self.clip_prep(name, batch).iterdir() if p.name != "prep.json")

    def encodes(self) -> list[str]:
        """The device's prepared clips whose encode is still there, as <batch>/<name>."""
        return sorted(f"{d.parent.name}/{d.name}" for b in (B, LATER) for d in self.clip_prep("x", b).parent.glob("VID*")
                      if not d.is_symlink() and any(p.name != "prep.json" for p in d.iterdir()))

    def records(self) -> list[str]:
        return [p for p in self.tree(self.data / "prep" / DEV) if p.endswith("/prep.json") and "/." not in p]

    def test_prepared_clips_are_given_back_before_the_drop_says_it_is_full(self):
        """As many as the new file needs and no more, the highest batch id first and in a batch its last clip. The
        room they leave is counted by their sizes: a disk may take its time to say it is free again. The server's
        log says which went, and for what."""
        self.free = 10_000 + 99                                             # the disk's word, the same all the way
        with mock.patch("builtins.print") as said:
            self.assertEqual(drop.create(DEV, B, "VID0007.mov", 99), 0)     # room for it as it is
            self.assertEqual(len(self.encodes()), 3)
            self.assertEqual(drop.create(DEV, B, "VID0008.mov", 1), 0)      # one byte short: one clip's worth is given back
            self.assertEqual(self.encodes(), [f"{B}/VID0001.mov", f"{B}/VID0002.mov"])
            self.assertEqual(drop.create(DEV, B, "VID0009.mov", self.two - 1), 0)   # 100 still to come: exactly the next one's worth short
            self.assertEqual(self.encodes(), [f"{B}/VID0001.mov"])
        self.assertEqual([c.args[0] for c in said.call_args_list],
                         [f"prepare {LATER}/VID0003.mov: its encode given back, the drop needed room for {B}/VID0008.mov",
                          f"prepare {B}/VID0002.mov: its encode given back, the drop needed room for {B}/VID0009.mov"])
        self.assertTrue((self.cache / "prep" / DEV / B / NAME / "prep.json").exists())    # a log's arms are on another disk

    def test_nothing_is_given_back_for_a_file_that_would_not_fit_anyway(self):
        self.free = 10_000
        with mock.patch("builtins.print") as said:
            with self.assertRaises(drop.Full) as e:
                drop.create(DEV, B, "VID0009.mov", self.one + self.two + self.three + 1)
            self.assertIn("no room on the server's disk", str(e.exception))
            self.assertEqual((len(self.encodes()), said.call_count), (3, 0))
            self.assertEqual(drop.create(DEV, B, "VID0009.mov", self.one + self.two + self.three), 0)
        self.assertEqual((self.encodes(), said.call_count), ([], 3))

    def test_what_is_given_back_is_the_encode_and_the_record_stays(self):
        """The record says the file was prepared. With it there no server prepares the clip again, only for it to
        be given back again; ingest finds no encode and compresses the clip. A record alone gives no room: a
        preparation that failed keeps its note (it is the one try), a short clip its look."""
        f = self.put("VID0004.mov", clip("GOOD", 4), LATER)                 # the last in the last batch: the first to be asked
        prepare.failed(DEV, LATER, "VID0004.mov", self.stamp_of(f), "it took over 2100 s")
        self.put("VID0005.mov", clip("SHRT"), LATER)
        prepare.prepare(DEV, LATER, "VID0005.mov")
        before = {p: (self.data / "prep" / DEV / p).read_text() for p in self.records()}
        self.assertEqual(len(before), 5)
        self.free = 10_000
        with mock.patch("builtins.print"):
            self.assertEqual(drop.create(DEV, B, "VID0009.mov", 1), 0)
        self.assertEqual(self.encodes(), [f"{B}/VID0001.mov", f"{B}/VID0002.mov"])
        self.assertEqual({p: (self.data / "prep" / DEV / p).read_text() for p in self.records()}, before)
        self.assertEqual(prepare.waiting(), [])                             # nothing to prepare again, for this server or a later one

    def test_only_what_went_is_counted(self):
        """An encode that cannot be removed, or that ingest took meanwhile, made no room: the next one goes."""
        stuck, unlink = self.encode("VID0003.mov", LATER), Path.unlink

        def unlinks(p, missing_ok=False):
            if p == stuck:
                raise PermissionError(13, "Permission denied")
            return unlink(p, missing_ok=missing_ok)
        self.free = 10_000
        with mock.patch.object(Path, "unlink", unlinks), mock.patch("builtins.print") as said:
            self.assertEqual(drop.create(DEV, B, "VID0009.mov", 1), 0)
        self.assertEqual(self.encodes(), [f"{B}/VID0001.mov", f"{LATER}/VID0003.mov"])
        self.assertEqual([c.args[0].split(":")[0] for c in said.call_args_list], [f"prepare {B}/VID0002.mov"])

    def test_only_a_finished_preparation_named_as_one_is_given_back(self):
        """Not a work folder (a child may be writing it), not what a link leads to, not what is named otherwise."""
        root, elsewhere = self.data / "prep", self.data / "elsewhere"
        for d in (root / DEV / B / ".VID0004.mov.abcdefgh", root / "not-a-device" / B / "VID0001.mov", root / DEV / "not-a-batch" / "VID0001.mov", elsewhere / "VID0001.mov"):
            d.mkdir(parents=True)
            (d / "kept.mp4").write_bytes(b"x" * 5000)
        (root / OTHER).mkdir()
        (root / OTHER / B).symlink_to(elsewhere)
        (root / DEV / LATER / "VID0005.mov").symlink_to(elsewhere / "VID0001.mov")
        self.free = 10_000
        with mock.patch("builtins.print"):
            with self.assertRaises(drop.Full):
                drop.create(DEV, B, "VID0009.mov", self.one + self.two + self.three + 1)
            self.assertEqual(drop.create(DEV, B, "VID0009.mov", self.one + self.two + self.three), 0)
        self.assertEqual(self.encodes(), [])
        self.assertEqual(sorted(p for p in self.tree(self.data) if p.endswith("kept.mp4")),
                         sorted([f"elsewhere/VID0001.mov/kept.mp4", f"prep/{DEV}/{B}/.VID0004.mov.abcdefgh/kept.mp4",
                                 f"prep/{DEV}/not-a-batch/VID0001.mov/kept.mp4", f"prep/not-a-device/{B}/VID0001.mov/kept.mp4"]))

    def test_a_sidecar_is_not_refused_for_what_was_prepared_and_ingest_compresses_those_clips(self):
        """The last file of a batch is its sidecar, and without it there is no commit: on a disk the prepared clips
        filled, it gets its room from them."""
        sidecar = len(json.dumps({"date": "2026-10-11", "session": "park"}))
        self.free = 10_000 + sidecar - (self.one + self.two + self.three)
        with mock.patch("builtins.print"):
            self.hand_in("VID0001.mov", "VID0002.mov", NAME)
        self.assertEqual(self.encodes(), [])
        del self.compressed[:]
        self.ingest()
        self.assertEqual((len(self.compressed), self.outcome()["status"], self.aside()), (2, ("done", None), []))
        self.assertEqual(self.tree(self.data / "prep" / DEV / B), [])       # the records went with the batch


class BackgroundClipsTest(_Clips):
    def setUp(self):
        super().setUp()
        from acroscope.server import jobs
        self.jobs = jobs
        self.ran = []
        for p in (mock.patch.object(jobs, "_cli", lambda *a, **k: self.ran.append((a, k)) or self.child(*a)),
                  mock.patch.object(jobs, "_prepared", set()), mock.patch.object(jobs, "_no_room", set()),
                  mock.patch.object(jobs, "_twice", set())):
            p.start()
            self.addCleanup(p.stop)
        self.child = lambda cmd, device, batch, name: prepare.prepare(device, batch, name) and 0

    def test_a_clip_has_longer_than_a_log(self):
        self.put("VID0001.mov", clip("GOOD"))
        self.put(NAME, LOG)
        with mock.patch("builtins.print") as said:
            self.assertTrue(self.jobs.prepare_staged())
            self.assertTrue(self.jobs.prepare_staged())
            self.assertFalse(self.jobs.prepare_staged())
        self.assertEqual(self.ran, [(("prepare", DEV, B, NAME), {"said": True, "timeout": self.jobs.PREPARE_TIMEOUT}),
                                    (("prepare", DEV, B, "VID0001.mov"), {"said": True, "timeout": self.jobs.PREPARE_CLIP_TIMEOUT})])
        self.assertGreater(self.jobs.PREPARE_CLIP_TIMEOUT, self.jobs.PREPARE_TIMEOUT)
        self.assertEqual([c.args[0] for c in said.call_args_list], [f"prepare {B}/{NAME}", f"prepare {B}/VID0001.mov"])

    def test_a_clip_that_took_too_long_is_noted_and_its_link_gone(self):
        f = self.put("VID0001.mov", clip("GOOD"))

        def hung(cmd, device, batch, name):
            work = self.clip_prep().parent / ".VID0001.mov.abcdefgh"
            work.mkdir(parents=True)
            os.link(f, work / "source.mov")
            raise subprocess.TimeoutExpired("acroscope", self.jobs.PREPARE_CLIP_TIMEOUT)
        self.child = hung
        with mock.patch("builtins.print") as said:
            self.assertTrue(self.jobs.prepare_staged())
            self.assertFalse(self.jobs.prepare_staged())
        self.assertEqual(said.call_args_list[-1].args[0], f"prepare {B}/VID0001.mov: it took over {self.jobs.PREPARE_CLIP_TIMEOUT} s")
        self.assertEqual((os.lstat(f).st_nlink, len(self.ran)), (1, 1))
        self.assertEqual(json.loads((self.clip_prep() / "prep.json").read_text())["error"], f"it took over {self.jobs.PREPARE_CLIP_TIMEOUT} s")

    def test_a_clip_its_child_held_back_is_asked_twice_its_room_from_then_on(self):
        """The turn asks room for the clip's size, and cannot know that a recording will be rebuilt first: the child
        finds that out, and holds the clip back. Started again at once it would be rebuilt again for nothing, turn
        after turn: the turn asks twice the clip for one its child held back."""
        data = clip("UNFN")
        self.put("VID0001.mov", data)
        self.child, child = lambda *a: prepare.HELD_BACK_TWICE, self.child
        with mock.patch.object(drop, "_free", lambda: self.free), mock.patch("builtins.print") as said:
            self.free = 2 * len(data) - 1
            self.assertFalse(self.jobs.prepare_staged())                    # room for the clip: started, and held back
            self.assertFalse(self.jobs.prepare_staged())                    # not room for twice: not started
            self.assertFalse(self.jobs.prepare_staged())
            self.assertEqual(len(self.ran), 1)
            self.free, self.child = 2 * len(data), child
            self.assertTrue(self.jobs.prepare_staged())
        self.assertEqual(len(self.ran), 2)
        self.assertEqual([c.args[0] for c in said.call_args_list],
                         [f"prepare {B}/VID0001.mov", "prepare: the data's disk is short of room, no staged clip is prepared ahead", f"prepare {B}/VID0001.mov"])

    def test_a_clip_held_back_for_room_alone_is_asked_for_its_own_size_again(self):
        """Only a recording to rebuild needs twice its size. A clip held back because the disk was short when its
        child asked (an upload was declared in between) is asked for its own size again, and so is one whose disk
        filled under the work: a bar twice as high would hold it back for longer, and every clip behind it."""
        data = clip("GOOD")
        self.put("VID0001.mov", data)
        self.child, child = lambda *a: prepare.HELD_BACK, self.child
        with mock.patch.object(drop, "_free", lambda: 2 * len(data) - 1), mock.patch("builtins.print"):
            self.assertFalse(self.jobs.prepare_staged())
            self.child = child
            self.assertTrue(self.jobs.prepare_staged())                     # room for it, not for twice: started again
        self.assertEqual((len(self.ran), prepare.waiting()), (2, []))

    def test_a_clip_that_was_given_back_is_not_prepared_again(self):
        """Or the drop and the turn would take it in turns: prepared, given back for a file, prepared again. Not by
        this server, whose child ended well (the disk being short after it is no word on that), and not by a
        later one: the record stayed."""
        self.put("VID0001.mov", clip("GOOD"))
        self.free = 1 << 40
        with mock.patch("builtins.print"), mock.patch.object(drop, "DROP_MIN_FREE", 10_000), mock.patch.object(drop, "_free", lambda: self.free):
            run = self.child

            def child(*a):
                code = run(*a)
                self.free = 10_000                                          # its encode is what filled the disk
                return code
            self.child = child
            self.assertTrue(self.jobs.prepare_staged())                     # done: on to the next file, without the loop's rest
            drop.create(DEV, B, "VID0002.mov", 1)
            self.assertEqual([p.name for p in self.clip_prep().iterdir()], ["prep.json"])
            self.free = 1 << 40
            self.assertFalse(self.jobs.prepare_staged())
            self.jobs._prepared.clear()                                     # a server started later
            self.assertFalse(self.jobs.prepare_staged())
        self.assertEqual(len(self.ran), 1)

    def test_each_disk_short_of_room_holds_back_its_own_and_is_said_once(self):
        self.put("VID0001.mov", clip("GOOD"))
        self.put(NAME, LOG)
        room = {"log": True, "clip": False}
        with mock.patch.object(prepare, "room", lambda name, size: room["log" if name.endswith(".bbl") else "clip"]), mock.patch("builtins.print") as said:
            self.assertTrue(self.jobs.prepare_staged())                     # the log: the cache has room
            self.assertFalse(self.jobs.prepare_staged())
            self.assertFalse(self.jobs.prepare_staged())
            self.assertEqual([c.args[0] for c in said.call_args_list],
                             [f"prepare {B}/{NAME}", "prepare: the data's disk is short of room, no staged clip is prepared ahead"])
            self.put("b.bbl", LOG)                                          # a log decoded while the clips are held back
            self.assertTrue(self.jobs.prepare_staged())
            self.assertFalse(self.jobs.prepare_staged())
            self.assertEqual([c.args[0] for c in said.call_args_list][2:], [f"prepare {B}/b.bbl"])      # is no news of the clips' disk
            room["clip"] = True
            self.assertTrue(self.jobs.prepare_staged())
            room["clip"] = False
            self.put("VID0002.mov", clip("GOOD", 2))
            self.assertFalse(self.jobs.prepare_staged())
        self.assertEqual([c.args[0] for c in said.call_args_list][3:],
                         [f"prepare {B}/VID0001.mov", "prepare: the data's disk is short of room, no staged clip is prepared ahead"])   # said again: it was not so in between
        self.assertEqual([a[3] for a, k in self.ran], [NAME, "b.bbl", "VID0001.mov"])

    def test_the_room_is_asked_for_the_file_itself(self):
        data = clip("GOOD")
        self.put("VID0001.mov", data)
        asked = []
        with mock.patch.object(prepare, "room", lambda name, size: asked.append((name, size)) or True), mock.patch("builtins.print"):
            self.assertTrue(self.jobs.prepare_staged())
        self.assertEqual(asked, [("VID0001.mov", len(data))] * 2)           # the turn before the child, and the child

    def test_a_clip_held_back_does_not_hold_a_log_back(self):
        self.put("VID0001.mov", clip("GOOD"), B)
        self.put(NAME, LOG, LATER)
        with mock.patch.object(prepare, "room", lambda name, size: name.endswith(".bbl")), mock.patch("builtins.print"):
            self.assertTrue(self.jobs.prepare_staged())
        self.assertEqual([a[2:] for a, k in self.ran], [(LATER, NAME)])

    def test_a_clip_held_back_holds_back_the_clips_behind_it(self):
        """On a disk too short for one clip nothing more is put there ahead, a smaller clip neither: what is prepared
        takes room the upload may need."""
        self.put("VID0001.mov", clip("GOOD") * 2)
        self.put("VID0002.mov", clip("GOOD", 2))
        small, asked = len(clip("GOOD")), []
        with mock.patch.object(prepare, "room", lambda name, size: asked.append(name) or size <= small), mock.patch("builtins.print") as said:
            self.assertFalse(self.jobs.prepare_staged())
        self.assertEqual((asked, self.ran, len(said.call_args_list)), (["VID0001.mov"], [], 1))

    def test_the_loop_rests_after_a_child_that_was_held_back(self):
        """A child that ends held back for room made nothing, and the turn says so to the loop, which rests before
        it looks again. A disk that stays short under a floor that lets the child start would otherwise have child
        after child with no pause between them. The clip is started again then, and nothing was noted with it."""
        self.put("VID0001.mov", clip("GOOD"))
        self.child = lambda *a: prepare.HELD_BACK
        with mock.patch("builtins.print") as said:
            self.assertFalse(self.jobs.prepare_staged())
            self.assertFalse(self.jobs.prepare_staged())
            self.assertEqual([c.args[0] for c in said.call_args_list], [f"prepare {B}/VID0001.mov"] * 2)   # started again; no failure said
            self.assertIsNone(self.left())
            self.child = lambda cmd, device, batch, name: prepare.prepare(device, batch, name) and 0
            self.assertTrue(self.jobs.prepare_staged())
        self.assertEqual((len(self.ran), prepare.waiting()), (3, []))

    def test_the_loop_does_not_rest_after_a_file_it_prepared(self):
        """One file a turn, the batches before and after each; the pause between two looks at the inbox is for when
        there was nothing to prepare."""
        turns, slept = iter([True, True, False]), []

        class Stop(Exception):
            pass

        def sleep(s):
            slept.append(s)
            raise Stop
        steps = []
        with mock.patch.object(self.jobs, "first_start"), mock.patch.object(self.jobs, "scan_all"), mock.patch.object(self.jobs, "_cli"), \
                mock.patch.object(self.jobs, "ingest_pending", lambda: steps.append("ingest")), \
                mock.patch.object(self.jobs, "prepare_staged", lambda: steps.append("prepare") or next(turns)), \
                mock.patch.object(self.jobs.time, "sleep", sleep), mock.patch("builtins.print"), \
                mock.patch.object(self.jobs.threading, "Thread", lambda target, **k: mock.Mock(start=lambda: self.assertRaises(Stop, target))):
            self.jobs.background_scans()
        self.assertEqual(steps, ["ingest", "prepare", "ingest"] * 2 + ["ingest", "prepare"])
        self.assertEqual(slept, [self.jobs.INBOX_EVERY])

    def test_the_nights_housekeeping_is_heard_in_the_servers_log(self):
        """What the housekeeping says on stderr (a step of it that failed, what it let go) goes into the server's log.
        Its output was thrown away: a night whose backup was not made said nothing anywhere."""
        ran = []

        class Stop(Exception):
            pass

        def sleep(s):
            raise Stop
        with mock.patch.object(self.jobs, "first_start"), mock.patch.object(self.jobs, "scan_all"), mock.patch.object(self.jobs, "inbox_turn", lambda: False), \
                mock.patch.object(self.jobs, "_cli", lambda *args, **how: ran.append((args, how)) or 0), \
                mock.patch.object(self.jobs.time, "sleep", sleep), mock.patch("builtins.print"), \
                mock.patch.object(self.jobs.threading, "Thread", lambda target, **k: mock.Mock(start=lambda: self.assertRaises(Stop, target))):
            self.jobs.background_scans()
        self.assertEqual(ran, [(("housekeeping",), {"said": True})])

    def past_its_time(self, ready: Path):
        """A child's time taken for up as soon as it has written `ready`, however long it took to start on a busy
        machine: the limit itself is the standard library's to keep."""
        wait = subprocess.Popen.wait

        def waits(p, timeout=None):
            if timeout is None:
                return wait(p)
            for _ in range(1200):
                if ready.exists() and ready.stat().st_size:
                    break
                time.sleep(0.05)
            raise subprocess.TimeoutExpired(p.args, timeout)
        return mock.patch.object(subprocess.Popen, "wait", waits)

    def test_a_child_past_its_time_is_stopped_with_everything_it_started(self):
        """ffmpeg is the child's child: stopping the one and leaving the other would go on compressing for nobody."""
        pidfile = Path(self.tmp.name) / "pid"
        code = f"import subprocess, time; p = subprocess.Popen(['sleep', '60']); open({str(pidfile)!r}, 'w').write(str(p.pid)); time.sleep(60)"
        with self.past_its_time(pidfile), self.assertRaises(subprocess.TimeoutExpired):
            self.jobs._run([sys.executable, "-c", code], timeout=3)
        pid = int(pidfile.read_text())

        def running() -> bool:
            try:
                return Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1][0] != "Z"    # not one only waiting to be collected
            except (FileNotFoundError, ProcessLookupError):                                  # gone, also between the open and the read
                return False
        for _ in range(50):
            if not running():
                break
            time.sleep(0.1)
        else:
            os.kill(pid, signal.SIGKILL)
            self.fail("the child's own child was left running")
        self.assertEqual(self.jobs._run([sys.executable, "-c", "raise SystemExit(3)"], timeout=30), 3)   # one that ends in time says how
        self.assertEqual(self.jobs._run([sys.executable, "-c", "raise SystemExit(4)"]), 4)

    def test_what_a_timed_child_says_reaches_the_servers_log_when_asked(self):
        """Every prepare child is one with a time limit, and why a preparation failed is what it says on stderr:
        that goes where the server's own goes when `said`, and nowhere otherwise. Its answer on stdout is nobody's,
        and it writes the database itself, never through this server."""
        for said, want in ((True, None), (False, subprocess.DEVNULL)):
            with self.subTest(said=said), mock.patch.object(subprocess, "Popen", wraps=subprocess.Popen) as started:
                self.assertEqual(self.jobs._run([sys.executable, "-c", "pass"], said=said, timeout=30), 0)
                k = started.call_args.kwargs
                self.assertEqual((k["stderr"], k["stdout"], k["env"]["ACROSCOPE_URL"], k["start_new_session"]), (want, subprocess.DEVNULL, "", True))

    def test_a_timed_child_has_a_temp_folder_of_its_own_that_goes_with_it(self):
        """The no-signal analysis keeps its numbers in a temp folder and removes it as it ends; a child stopped at
        its limit removes nothing. So such a child gets a temp folder of its own, which goes when the child has,
        however it ended."""
        seen = Path(self.tmp.name) / "seen"
        code = ("import sys, tempfile, time; d = tempfile.mkdtemp(); open(d + '/stats', 'w').write('x' * 1000); "
                f"open({str(seen)!r}, 'w').write(tempfile.gettempdir() + '|' + d); time.sleep(float(sys.argv[1]))")
        self.assertEqual(self.jobs._run([sys.executable, "-c", code, "0"], timeout=30), 0)
        own, left = map(Path, seen.read_text().split("|"))
        self.assertEqual((left.parent, own.exists()), (own, False))        # what it left was in its own, and went with it
        self.assertNotEqual(own, Path(tempfile.gettempdir()))
        self.assertRegex(own.name, r"^[A-Za-z0-9_-]+$")                     # a name of the server's: such paths go into a filter graph
        seen.unlink()
        with self.past_its_time(seen), self.assertRaises(subprocess.TimeoutExpired):
            self.jobs._run([sys.executable, "-c", code, "60"], timeout=5)
        own, left = map(Path, seen.read_text().split("|"))
        self.assertEqual((left.parent, own.exists()), (own, False))        # the one that was stopped, too

    def test_a_timed_child_runs_all_the_same_when_no_temp_folder_can_be_made_for_it(self):
        """The system's temp disk full is the child's to find out and to say (it is held back): a child never
        started would leave its file neither prepared nor noted, and not tried again by this server."""
        with mock.patch.object(self.jobs.tempfile, "mkdtemp", side_effect=OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))):
            self.assertEqual(self.jobs._run([sys.executable, "-c", "import os; raise SystemExit(5 if 'acroscope-child' not in os.environ.get('TMPDIR', '') else 6)"], timeout=30), 5)

    def test_the_clips_limit_is_past_the_analysis_own_two_tries(self):
        """The no-signal analysis stops an ffmpeg that hangs and tries once more (encode.signal_stats). A limit
        on the whole child at just the two of them ended every such clip by the kill, a breath before the analysis
        would have said what happened and tidied up."""
        self.assertGreater(self.jobs.PREPARE_CLIP_TIMEOUT, 2 * encode.ANALYSIS_TIMEOUT)


class CommandClipTest(_Clips):
    def test_it_says_what_became_of_a_clip(self):
        from acroscope.cli import ingest as cli
        self.put("VID0001.mov", clip("GOOD"))
        self.put("VID0002.mov", clip("BRKN"))
        out = []
        for name in ("VID0001.mov", "VID0002.mov", "VID0003.mov"):
            with mock.patch.object(cli, "out", out.append), mock.patch.object(cli.sessions, "remote", lambda: False):
                cli.cmd_prepare(types.SimpleNamespace(device=DEV, batch=B, name=name))
        self.assertEqual(out, [{"batch": B, "name": "VID0001.mov", "prepared": True}, {"batch": B, "name": "VID0002.mov", "prepared": True},
                               {"batch": B, "name": "VID0003.mov", "prepared": False}])


    def test_the_inbox_says_a_prepared_clip_with_no_number_that_is_not_there(self):
        """A clip that was prepared ahead has no percentage to show: the line ends with its name."""
        from acroscope.cli import ingest as cli
        rows = [{"id": B, "status": "running", "clips": 2, "logs": 0, "progress": {"step": "prepared", "clip": "2026-10-11_001", "pct": None}},
                {"id": LATER, "status": "running", "clips": 2, "logs": 0, "progress": {"step": "compress", "clip": "2026-10-11_002", "pct": 40}},
                {"id": "20261011-100002-ab12", "status": "running", "clips": 2, "logs": 0, "progress": {"step": "automatch", "clips": 2}}]
        with mock.patch.object(cli.ingest, "list_inbox", lambda: rows), mock.patch("builtins.print") as said:
            cli.cmd_inbox(types.SimpleNamespace(json=False))
        self.assertEqual([c.args[0].split(" logs")[1] for c in said.call_args_list],
                         ["  prepared 2026-10-11_001", "  compress 2026-10-11_002 40", "  automatch"])

    def test_a_clip_held_back_for_room_is_its_own_exit(self):
        from acroscope.cli import ingest as cli
        self.put("VID0001.mov", clip("GOOD"))
        out = []
        with mock.patch.object(drop, "_free", lambda: 0), mock.patch.object(cli, "out", out.append), mock.patch.object(cli.sessions, "remote", lambda: False), \
                mock.patch("builtins.print") as why, self.assertRaises(SystemExit) as e:
            cli.cmd_prepare(types.SimpleNamespace(device=DEV, batch=B, name="VID0001.mov"))
        self.assertEqual(e.exception.code, prepare.HELD_BACK)
        self.assertEqual(out, [{"batch": B, "name": "VID0001.mov", "prepared": False, "held": "its disk is short of room"}])
        why.assert_called_once_with(f"prepare {B}/VID0001.mov: held back, its disk is short of room", file=sys.stderr)
        self.assertIsNone(self.left())

    def test_a_recording_held_back_for_its_rebuilds_room_has_an_exit_of_its_own(self):
        """So the turn knows to ask twice the clip's size for it, and only for it."""
        from acroscope.cli import ingest as cli
        data = clip("UNFN")
        self.put("VID0001.mov", data)
        out, rebuild = [], repair.rebuild

        def on_a_disk(src, dst):
            r = rebuild(src, dst)
            self.free -= len(data)                                          # the rebuild takes its room
            return r
        self.free = 2 * len(data) - 1
        with mock.patch.object(repair, "rebuild", on_a_disk), mock.patch.object(drop, "_free", lambda: self.free), mock.patch.object(cli, "out", out.append), \
                mock.patch.object(cli.sessions, "remote", lambda: False), mock.patch("builtins.print") as why, self.assertRaises(SystemExit) as e:
            cli.cmd_prepare(types.SimpleNamespace(device=DEV, batch=B, name="VID0001.mov"))
        self.assertEqual((e.exception.code, prepare.HELD_BACK_TWICE, prepare.HELD_BACK), (76, 76, 75))
        held = "its disk is short of the room for its rebuild and its encode"
        self.assertEqual(out, [{"batch": B, "name": "VID0001.mov", "prepared": False, "held": held}])
        why.assert_called_once_with(f"prepare {B}/VID0001.mov: held back, {held}", file=sys.stderr)
        self.assertIsNone(self.left())

    def test_a_preparation_that_failed_says_why_where_the_server_logs_it(self):
        from acroscope.cli import ingest as cli
        self.put("VID0001.mov", clip("GOOD"))
        out, err = [], io.StringIO()
        # stderr is listened to whole, and Python says there what it collects of a database another test left open:
        # whenever its collector runs, so in here too. Not this command's words
        with mock.patch.object(cli, "out", out.append), mock.patch.object(cli.sessions, "remote", lambda: False), mock.patch.object(sys, "stderr", err), \
                mock.patch.object(encode, "compress", side_effect=OSError(5, "Input/output error")), \
                warnings.catch_warnings(action="ignore", category=ResourceWarning):
            cli.cmd_prepare(types.SimpleNamespace(device=DEV, batch=B, name="VID0001.mov"))
        why = "OSError: [Errno 5] Input/output error"
        self.assertEqual(out, [{"batch": B, "name": "VID0001.mov", "prepared": False, "error": why}])
        self.assertEqual(err.getvalue(), f"prepare {B}/VID0001.mov: {why}\n")

    def test_the_stack_can_set_the_switch(self):
        """The container gets the variables its compose file lists and no other. Unset there it arrives empty, which
        is "on"."""
        compose = (Path(__file__).resolve().parent.parent / "compose.yaml").read_text()
        self.assertIn("      ACROSCOPE_PREP_CLIPS: ${ACROSCOPE_PREP_CLIPS:-}\n", compose)

    def test_the_switch_is_read_from_the_environment(self):
        """Off is what it is for: a value that is not plainly "on" switches the clips off, so a word nobody thought of
        (`false`, `off`, `00`) does not leave them on without a word."""
        for value, want in ((None, "True"), ("0", "False"), (" 0 ", "False"), ("1", "True"), ("", "True"), ("  ", "True"), ("true", "True"), ("ON", "True"),
                            ("yes", "True"), ("false", "False"), ("off", "False"), ("no", "False"), ("00", "False"), ("False", "False"), ("2", "False"),
                            ("disabled", "False")):
            with self.subTest(value=value):
                env = {k: v for k, v in os.environ.items() if k != "ACROSCOPE_PREP_CLIPS"} | ({} if value is None else {"ACROSCOPE_PREP_CLIPS": value})
                r = subprocess.run([sys.executable, "-c", "from acroscope.config import PREP_CLIPS; print(PREP_CLIPS)"], env=env, capture_output=True, text=True)
                self.assertEqual(r.stdout.strip(), want, r.stderr)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe")
class RealClipsTest(unittest.TestCase):
    """The real encoder, ffprobe and rebuild, through the CLI's children: one batch handed in twice through the drop,
    once with every file prepared before the commit. The two come out the same but for the ids."""
    DEVICE = "d0123456789"

    @classmethod
    def setUpClass(cls):
        cls.src = tempfile.TemporaryDirectory()
        d = Path(cls.src.name)
        make_clip(d / "VID0001.mov")                                        # 13 s, 7 s of static cut out of its middle
        make_short_clip(d / "VID0002.mov", 3)                               # under 8.5 s: the trash
        make_unfinished(d / "VID0003.mov", 12)                              # never finished: rebuilt, compressed
        (d / "VID0004.mov").write_bytes(b"\x00\x00\x00\x14ftypqt  " + bytes(4000))   # no clip at all: set aside
        make_unfinished(d / "VID0005.mov", 3)                               # never finished and short: rebuilt into the trash
        (d / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "park"}))
        cls.files = sorted(p.name for p in d.iterdir())

    @classmethod
    def tearDownClass(cls):
        cls.src.cleanup()

    def run_batch(self, root: Path, ahead: bool) -> tuple[dict, str]:
        data, batch = root / "data", "20261011-100000-ab12"
        fonts = root / "fonts"
        fonts.mkdir(parents=True)                                           # no font, no layout: the clock cannot be told, with and without
        env = dict(os.environ, ACROSCOPE_DATA=str(data), ACROSCOPE_DB=str(root / "t.db"), ACROSCOPE_CACHE=str(root / "cache"), ACROSCOPE_URL="",
                   ACROSCOPE_FONTS=str(fonts), ACROSCOPE_DROP_MIN_FREE="0", ACROSCOPE_PREP_MIN_FREE="0",
                   ACROSCOPE_PREP_CLIPS="1")                                 # whatever is set where the suite runs

        def child(*args, code=None):
            r = subprocess.run([sys.executable, "-c", code] if code else [sys.executable, "-m", "acroscope.cli", *args], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r
        stage = f"""import io, json
from pathlib import Path
from acroscope.ingest import drop
src, dev, batch = Path({self.src.name!r}), {self.DEVICE!r}, {batch!r}
for name in {self.files!r}:
    data = (src / name).read_bytes()
    drop.create(dev, batch, name, len(data))
    drop.append(dev, batch, name, 0, io.BytesIO(data), len(data))
"""
        commit = f"""from pathlib import Path
from acroscope.ingest import drop
src = Path({self.src.name!r})
drop.commit({self.DEVICE!r}, {batch!r}, {{"files": {{n: (src / n).stat().st_size for n in {self.files!r}}}}})
"""
        child(code=stage)
        said = ""
        if ahead:
            for name in self.files:
                if name != "import.json":
                    r = child("prepare", self.DEVICE, batch, name)
                    self.assertTrue(json.loads(r.stdout)["prepared"], (name, r.stdout, r.stderr))
        child(code=commit)
        said = child("ingest", batch).stderr
        db = Db(root / "t.db")
        row = db.batch(batch)
        clips = db.batch_clips(batch)
        by_file = {file: source for source, file in clips.items()}
        s = db.load(row["session"])
        vids = sorted(({"source": by_file[v["file"]], "name": v["name"], "duration": v["duration"], "codec": v["codec"], "cuts": v["cuts"],
                        "timescale": v.get("timescale"), "kept": bool(v.get("original_until")),
                        "size": (data / "videos" / row["session"] / v["file"]).stat().st_size,
                        "original": hashlib.sha1((data / v["original"]).read_bytes()).hexdigest()}
                       for v in s["videos"]), key=lambda v: v["source"])
        trash = sorted(f"{p.parent.name}/{p.name}:{hashlib.sha1(p.read_bytes()).hexdigest()}" for p in (data / "trash").rglob("*") if p.is_file())
        left = sorted(str(p.relative_to(data)) for d in ("prep", "drop", "inbox", "originals/.ingest") for p in (data / d).rglob("*"))
        return {"status": (row["status"], row["error"], row["session"]), "result": row["result"], "clips": vids, "notes": notes(db, batch), "trash": trash, "left": left}, said

    def test_the_same_batch_with_and_without_preparing(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            ahead, said_ahead = self.run_batch(Path(a), True)
            plain, said_plain = self.run_batch(Path(b), False)
        self.maxDiff = None
        self.assertEqual(ahead, plain)
        self.assertEqual(ahead["status"], ("done", None, "2026-10-11-park"))
        self.assertEqual([(v["source"], v["name"], v["codec"]) for v in ahead["clips"]],
                         [("VID0001.mov", "2026-10-11_001", "h264"), ("VID0003.mov", "2026-10-11_002", "h264")])
        self.assertEqual(ahead["clips"][0]["cuts"][0], [0, 4.0])            # the static cut, as ingest cuts it
        self.assertEqual({k: (v["kept"], v["trash"] and v["trash"].split("/")[0], bool(v["repair"]), bool(v["error"])) for k, v in ahead["notes"].items()},
                         {"VID0001.mov": (True, None, False, False), "VID0002.mov": (False, "short", False, False), "VID0003.mov": (True, None, True, False),
                          "VID0004.mov": (False, "broken", False, True), "VID0005.mov": (False, "short", True, False)})
        self.assertIn("VID0004.mov", ahead["notes"]["VID0004.mov"]["error"])  # by its own name, with and without
        self.assertNotIn("/", ahead["notes"]["VID0004.mov"]["error"].replace("mov,mp4,m4a,3gp,3g2,mj2", ""))
        self.assertEqual([t.split(":")[0] for t in ahead["trash"]], ["broken/VID0004.mov", "short/VID0002.mov", "short/VID0005.mov"])
        self.assertEqual(ahead["left"], [])
        # with it, ingest compressed nothing; without, both clips
        self.assertEqual((said_ahead.count("prepared ahead"), said_plain.count("prepared ahead")), (2, 0))
        self.assertNotIn("left aside", said_ahead + said_plain)             # and nothing went wrong with what was prepared, or with none


if __name__ == "__main__":
    unittest.main()
