"""Clip resolution against the database (no files on disk): by id, readable name or number, and ambiguity."""
import errno
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from acroscope import cli, ingest
from acroscope.ingest import trash
from acroscope.match import automatch, manual
from acroscope.review import moments
from acroscope.sources import blackbox, video
from acroscope.store import edits, sessions
from acroscope.store.db import Db


class _Scratch(unittest.TestCase):
    """A database and a videos/ folder of their own, patched into the modules; no test of its own."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.saved = (sessions._store, sessions.VIDEOS_DIR, edits.VIDEOS_DIR, video.VIDEOS_DIR, edits.DATA_DIR, blackbox.BLACKBOX_DIR, edits.CACHE_DIR)
        sessions._store = Db(root / "t.db")
        edits.DATA_DIR = root
        edits.CACHE_DIR = root / "cache"
        sessions.VIDEOS_DIR = edits.VIDEOS_DIR = video.VIDEOS_DIR = root / "videos"
        sessions.VIDEOS_DIR.mkdir()
        blackbox.BLACKBOX_DIR = root / "blackbox"                     # no real logs get attached by date

    def tearDown(self):
        sessions._store, sessions.VIDEOS_DIR, edits.VIDEOS_DIR, video.VIDEOS_DIR, edits.DATA_DIR, blackbox.BLACKBOX_DIR, edits.CACHE_DIR = self.saved
        self.tmp.cleanup()

    def session_with_clip(self, name, file="2026-10-09_001.mp4"):
        (sessions.VIDEOS_DIR / name).mkdir()
        (sessions.VIDEOS_DIR / name / file).write_bytes(b"")
        sessions.refresh(name, probe_videos=False)
        moments.tag(name, file, 1, 2, "keep me", [])
        return file


class ResolveClipTest(_Scratch):
    def test_ingested_clip_by_id_name_or_number(self):
        S = "2026-10-07-s"
        sessions.store().upsert_video(S, "c0ffee0001.mp4", name="2026-10-07_003")      # the file name is the id
        for q in ("c0ffee0001.mp4", "2026-10-07_003", "003", "3"):
            self.assertEqual(sessions.resolve_clip(S, q), "c0ffee0001.mp4", q)
            self.assertEqual(sessions.clip_path(S, q), sessions.VIDEOS_DIR / S / "c0ffee0001.mp4", q)
        with self.assertRaises(FileNotFoundError):
            sessions.resolve_clip(S, "004")

    def test_ambiguous_number_is_refused(self):
        S = "2026-10-07-s"
        (sessions.VIDEOS_DIR / S).mkdir()
        for f in ("2026-10-07_007.mp4", "2026-10-08_007.mp4"):                           # one moved in from another day
            (sessions.VIDEOS_DIR / S / f).write_bytes(b"")
            sessions.store().upsert_video(S, f)
        with self.assertRaises(FileNotFoundError):
            sessions.resolve_clip(S, "007")
        self.assertEqual(sessions.resolve_clip(S, "2026-10-08_007"), "2026-10-08_007.mp4")
        with self.assertRaises(ValueError):
            sessions.resolve_clip("../../etc", "007")                                    # a name, never a path

    def test_original_mov_beside_its_mp4_is_one_clip(self):
        S = "2026-10-07-s"
        (sessions.VIDEOS_DIR / S).mkdir()
        for f in ("2026-10-07_007.mov", "2026-10-07_007.mp4"):
            (sessions.VIDEOS_DIR / S / f).write_bytes(b"")
            sessions.store().upsert_video(S, f)
        self.assertEqual(sessions.resolve_clip(S, "007"), "2026-10-07_007.mp4")


class EditGuardsTest(_Scratch):
    def test_merge_into_itself_is_refused(self):
        S = "2026-10-09-g"
        f = self.session_with_clip(S)
        (sessions.VIDEOS_DIR / S / f).unlink()                     # the file is gone (or the mount is half there)
        with self.assertRaises(ValueError):
            edits.merge_sessions(S, S)
        self.assertEqual(len(sessions.load(S)["moments"]), 1)

    def test_rename_checks_every_target_before_moving(self):
        S = "2026-10-09-h"
        self.session_with_clip(S)
        (edits.DATA_DIR / "originals" / S).mkdir(parents=True)              # so the old code moved videos/ first, then failed here
        (edits.DATA_DIR / "originals" / "2026-10-10-taken").mkdir(parents=True)
        with self.assertRaises(ValueError):
            edits.rename_session(S, "2026-10-10-taken")
        self.assertTrue((sessions.VIDEOS_DIR / S).is_dir())         # videos/ was not moved on its own
        self.assertTrue(sessions.store().exists(S))

    def test_a_link_by_the_new_name_is_taken(self):
        """The folder itself answering for the new name is no clash only where no entry is spelled that way: a link
        to it by that name is an entry."""
        S, new = "2026-10-09-j", "2026-10-09-J"
        self.session_with_clip(S)
        (sessions.VIDEOS_DIR / new).symlink_to(S)
        with self.assertRaisesRegex(ValueError, " exists$"):
            edits.rename_session(S, new)
        self.assertEqual(sorted(os.listdir(sessions.VIDEOS_DIR)), sorted([S, new]))
        self.assertTrue((sessions.VIDEOS_DIR / new).is_symlink())
        self.assertTrue(sessions.store().exists(S))

    def test_edits_refuse_an_unmounted_data_dir(self):
        S = "2026-10-09-k"
        f = self.session_with_clip(S)
        import shutil
        shutil.rmtree(sessions.VIDEOS_DIR)                          # what an unmounted bind mount looks like
        sessions.VIDEOS_DIR.mkdir()
        for call in (lambda: edits.move_clip(S, f, "2026-10-09-l"), lambda: edits.rename_session(S, "2026-10-09-l"),
                     lambda: edits.merge_sessions(S, "2026-10-09-l")):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual([v["file"] for v in sessions.load(S)["videos"]], [f])

    def test_refresh_marks_missing_and_back_but_never_on_an_empty_folder(self):
        S = "2026-10-09-m"
        d = sessions.VIDEOS_DIR / S
        d.mkdir()
        for f in ("a.mp4", "b.mp4"):
            (d / f).write_bytes(b"")
        missing = lambda: sorted(v["file"] for v in sessions.refresh(S, probe_videos=False)["videos"] if v.get("missing_since"))
        self.assertEqual(missing(), [])
        (d / "b.mp4").unlink()
        self.assertEqual(missing(), ["b.mp4"])
        (d / "b.mp4").write_bytes(b"")
        self.assertEqual(missing(), [])                                  # back: the mark is cleared
        (d / "a.mp4").unlink(); (d / "b.mp4").unlink()
        self.assertEqual(missing(), [])                                  # an empty folder marks nothing (a half-synced mount)
        import shutil
        shutil.rmtree(d)
        self.assertEqual(missing(), [])                                  # nor does a missing one

    def test_merge_target_is_a_session_name(self):
        S = "2026-10-09-n"
        (sessions.VIDEOS_DIR / S).mkdir()
        sessions.store().attach(S, "x.bbl")                          # logs only: no clip whose move would check the name
        with self.assertRaises(ValueError):
            edits.merge_sessions(S, "../../x")
        self.assertTrue(sessions.store().exists(S))
        self.assertFalse(sessions.store().exists("../../x"))

    def test_detach_a_log_that_is_gone(self):
        S = "2026-10-09-d"
        self.session_with_clip(S)
        sessions.store().attach(S, "deleted.bbl")                    # attached once, the file removed since
        self.assertEqual(manual.detach(S, "deleted.bbl"), [])

    def test_detach_drops_that_logs_matches_here_only(self):
        """A log out of a session takes its matches there with it (they would point at a log the session no longer
        has); the session's other log keeps its matches, and so does another session holding the same log."""
        S, T = "2026-10-09-d", "2026-10-09-e"
        f = self.session_with_clip(S)
        g = self.session_with_clip(T, "2026-10-09_002.mp4")
        sessions.store().set_match(S, f, "a.bbl", 1, 5.0)
        sessions.store().set_match(S, f, "b.bbl", 1, 90.0)          # the same arm number in the other log
        sessions.store().set_match(T, g, "a.bbl", 2, 7.0)
        self.assertEqual(manual.detach(S, "a.bbl"), ["b.bbl"])
        self.assertEqual([(m["bbl"], m["arm"]) for m in sessions.load(S)["matches"]], [("b.bbl", 1)])
        self.assertEqual([(m["bbl"], m["arm"]) for m in sessions.load(T)["matches"]], [("a.bbl", 2)])

    def test_a_log_taken_out_stays_out_through_a_refresh(self):
        """A log of the session's date is attached by the refresh; taken out (🗑, or ⇄ to another session) it stays
        out, though the refresh still finds the session without a log. Attached again by hand, it counts again."""
        S = "2026-10-15-x"
        self.session_with_clip(S, "2026-10-15_001.mp4")
        blackbox.BLACKBOX_DIR.mkdir()
        log = "BTFL_BLACKBOX_LOG_OTTOJR_20261015_094754_BETAFPVG473_V2.bbl"
        (blackbox.BLACKBOX_DIR / log).write_bytes(b"H Product:Blackbox flight data recorder")
        self.assertEqual(sessions.refresh(S, probe_videos=False)["blackbox"], [log])
        manual.detach(S, log)
        self.assertEqual(sessions.refresh(S, probe_videos=False)["blackbox"], [])
        manual.attach(S, log)
        sessions.store().set_blackbox(S, [])                          # emptied some other way: the date rule is back
        self.assertEqual(sessions.refresh(S, probe_videos=False)["blackbox"], [log])

    def test_move_log(self):
        """⇄: the log into another session in one go, its matches here deleted, and it does not come back here."""
        S, T = "2026-10-15-x", "2026-10-14-schammer"
        f = self.session_with_clip(S, "2026-10-15_001.mp4")
        self.session_with_clip(T, "2026-10-14_022.mp4")
        blackbox.BLACKBOX_DIR.mkdir()
        log = "BTFL_BLACKBOX_LOG_OTTOJR_20261015_094754_BETAFPVG473_V2.bbl"
        (blackbox.BLACKBOX_DIR / log).write_bytes(b"H Product:Blackbox flight data recorder")
        sessions.refresh(S, probe_videos=False)
        sessions.store().set_match(S, f, log, 1, 3.0)
        with self.assertRaises(ValueError):                           # a target that does not exist: nothing moves
            manual.move_log(S, log, "2026-10-14-typo")
        self.assertEqual(sessions.load(S)["blackbox"], [log])
        self.assertFalse(sessions.store().exists("2026-10-14-typo"))
        manual.move_log(S, log, T)
        self.assertEqual((sessions.load(S)["blackbox"], sessions.load(S)["matches"], sessions.load(T)["blackbox"]), ([], [], [log]))
        self.assertEqual(sessions.refresh(S, probe_videos=False)["blackbox"], [])

    def log_of(self, date="20261015"):
        blackbox.BLACKBOX_DIR.mkdir(exist_ok=True)
        log = f"BTFL_BLACKBOX_LOG_OTTOJR_{date}_094754_BETAFPVG473_V2.bbl"
        (blackbox.BLACKBOX_DIR / log).write_bytes(b"H Product:Blackbox flight data recorder")
        return log

    def test_marks_survive_a_rename_and_a_merge(self):
        """A log taken out stays out of a session renamed, and of the session another one is merged into (its clips
        came before the dump, so it has no log of its own for the date rule to see)."""
        A, B = "2026-10-15-a", "2026-10-15-b"
        self.session_with_clip(A, "2026-10-15_001.mp4")
        log = self.log_of()
        sessions.refresh(A, probe_videos=False)
        manual.detach(A, log)
        edits.rename_session(A, "2026-10-15-a2")
        self.assertEqual(sessions.refresh("2026-10-15-a2", probe_videos=False)["blackbox"], [])
        (sessions.VIDEOS_DIR / B).mkdir()
        (sessions.VIDEOS_DIR / B / "2026-10-15_002.mp4").write_bytes(b"")
        sessions.store().ensure_session(B)
        sessions.store().upsert_video(B, "2026-10-15_002.mp4")
        edits.merge_sessions("2026-10-15-a2", B)
        self.assertEqual(sessions.refresh(B, probe_videos=False)["blackbox"], [])

    def test_move_log_guards(self):
        """⇄ onto the session itself changes nothing; a log the session has not is refused; into a session that has
        the log already it is not doubled; a mark the target had for it goes; an unknown source says so."""
        S, T = "2026-10-15-x", "2026-10-15-t"
        f = self.session_with_clip(S, "2026-10-15_001.mp4")
        self.session_with_clip(T, "2026-10-15_002.mp4")
        log = self.log_of()
        sessions.refresh(S, probe_videos=False)
        sessions.store().set_match(S, f, log, 1, 3.0)
        manual.move_log(S, log, S)
        self.assertEqual((sessions.load(S)["blackbox"], len(sessions.load(S)["matches"])), ([log], 1))
        with self.assertRaisesRegex(ValueError, "no log"):
            manual.move_log(S, "other.bbl", T)
        with self.assertRaisesRegex(ValueError, "no such session"):
            manual.move_log("2026-10-15-nope", log, T)
        sessions.refresh(T, probe_videos=False)                       # T has the same-date log too
        manual.detach(T, log)
        manual.move_log(S, log, T)
        self.assertEqual(sessions.load(T)["blackbox"], [log])
        self.assertEqual(sessions.store().detached(T), set())
        sessions.store().attach(S, log)
        manual.move_log(S, log, T)                                  # T has it already: once
        self.assertEqual(sessions.load(T)["blackbox"], [log])

    def test_detach_from_an_unknown_session(self):
        self.assertEqual(sessions.store().detach("2026-10-15-nope", "x.bbl"), [])

    def test_merge_carries_logs_and_notes(self):
        A, B = "2026-10-09-a", "2026-10-09-b"
        self.session_with_clip(A, "2026-10-09_001.mp4")
        self.session_with_clip(B, "2026-10-09_002.mp4")
        sessions.store().attach(A, "x.bbl")
        sessions.store().set_note(A, "from a")
        s = edits.merge_sessions(A, B)
        self.assertEqual((s["blackbox"], s["note"], len(s["videos"]), len(s["moments"])), (["x.bbl"], "from a", 2, 2))
        self.assertFalse(sessions.store().exists(A))
        self.assertFalse((sessions.VIDEOS_DIR / A).exists())

    def test_a_probe_running_through_a_merge_does_not_bring_the_session_back(self):
        # #16: the player opens a session whose clips have no duration yet, which starts a background refresh that
        # probes them; the merge lands while ffprobe runs. The probe's results must not make the merged-away session
        # (or a row of the clip that left it) again. Flaky in test_player before (2 runs in 8): here the merge
        # happens inside the probe, every time
        A, B = "2026-10-09-a", "2026-10-09-b"
        self.session_with_clip(A, "2026-10-09_001.mp4")
        self.session_with_clip(B, "2026-10-09_002.mp4")

        def probe_while_merging(path):
            edits.merge_sessions(A, B)
            return {"duration": 12.5, "codec": "h264"}
        with mock.patch.object(video, "probe", probe_while_merging):
            sessions.refresh(A)
        self.assertFalse(sessions.store().exists(A))
        self.assertEqual(sessions.store().c.execute("SELECT count(*) FROM videos WHERE session = ?", (A,)).fetchone()[0], 0)
        self.assertEqual(sorted(v["file"] for v in sessions.load(B)["videos"]), ["2026-10-09_001.mp4", "2026-10-09_002.mp4"])

    def test_a_probe_running_through_a_rename_does_not_bring_the_old_name_back(self):
        # the probe ends by attaching the day's logs to a session that has none. It has seen the session there, and
        # the rename lands while the logs are listed: the old name must not get a row again, an empty session that
        # no folder stands for. Here the rename happens inside the listing, every time
        A, B = "2026-10-09-a", "2026-10-08-a"
        self.session_with_clip(A, "2026-10-09_001.mp4")
        real = blackbox.all_bbls

        def list_while_renaming():
            edits.rename_session(A, B)
            return real()
        with mock.patch.object(video, "probe", lambda path: {"duration": 12.5, "codec": "h264"}), \
                mock.patch.object(blackbox, "all_bbls", list_while_renaming):
            sessions.refresh(A)
        db = sessions.store()
        self.assertEqual((db.exists(A), db.exists(B)), (False, True))
        self.assertEqual([v["file"] for v in sessions.load(B)["videos"]], ["2026-10-09_001.mp4"])

    def test_merge_checks_every_clip_before_moving_one(self):
        # a merge that would stop at clip 2 must not have moved clip 1 already: nothing moves, and the error names
        # every clash. Clashes: the clip's file in the target folder, its original in the target's originals/,
        # and its row in the target session
        A, B = "2026-10-09-a", "2026-10-09-b"
        for f in ("2026-10-09_001.mp4", "2026-10-09_002.mp4", "2026-10-09_003.mp4"):
            self.session_with_clip(A, f) if f.endswith("1.mp4") else (sessions.VIDEOS_DIR / A / f).write_bytes(b"")
        sessions.refresh(A, probe_videos=False)
        (edits.DATA_DIR / "originals" / A).mkdir(parents=True)
        (edits.DATA_DIR / "originals" / A / "VID1.mov").write_bytes(b"a's")
        sessions.store().set_video_fields(A, "2026-10-09_001.mp4", original=f"originals/{A}/VID1.mov")
        self.session_with_clip(B, "2026-10-09_002.mp4")                         # the same file id: a clash on disk
        (edits.DATA_DIR / "originals" / B).mkdir(parents=True)
        (edits.DATA_DIR / "originals" / B / "VID1.mov").write_bytes(b"b's")  # rename() would replace it silently
        sessions.store().upsert_video(B, "2026-10-09_003.mp4")                   # a row only (file gone): a clash in the db
        before = (sorted(p.name for p in (sessions.VIDEOS_DIR / A).iterdir()), sessions.load(A), sessions.load(B))
        with self.assertRaises(ValueError) as cm:
            edits.merge_sessions(A, B)
        for clash in ("2026-10-09_002.mp4", "VID1.mov", "2026-10-09_003.mp4"):
            self.assertIn(clash, str(cm.exception))
        self.assertEqual((sorted(p.name for p in (sessions.VIDEOS_DIR / A).iterdir()), sessions.load(A), sessions.load(B)), before)
        self.assertEqual((edits.DATA_DIR / "originals" / B / "VID1.mov").read_bytes(), b"b's")
        self.assertTrue((edits.DATA_DIR / "originals" / A / "VID1.mov").exists())

    def test_move_clip_does_not_replace_an_original(self):
        A, B = "2026-10-09-a", "2026-10-09-b"
        self.session_with_clip(A, "2026-10-09_001.mp4")
        self.session_with_clip(B, "2026-10-09_002.mp4")
        for s, data in ((A, b"a's"), (B, b"b's")):
            (edits.DATA_DIR / "originals" / s).mkdir(parents=True)
            (edits.DATA_DIR / "originals" / s / "VID1.mov").write_bytes(data)
        sessions.store().set_video_fields(A, "2026-10-09_001.mp4", original=f"originals/{A}/VID1.mov")
        with self.assertRaisesRegex(ValueError, "VID1.mov"):
            edits.move_clip(A, "001", B)
        self.assertEqual((edits.DATA_DIR / "originals" / B / "VID1.mov").read_bytes(), b"b's")
        self.assertTrue((sessions.VIDEOS_DIR / A / "2026-10-09_001.mp4").exists())


class ByHandTest(_Scratch):
    """#67: what a log attached by hand and a match set by hand with --boot leave in the store. The store is this
    machine's own: SERVER_URL is pinned empty (unset, ACROSCOPE_URL means the URL file, and a client hands the name
    over as typed for its server to resolve)."""
    S = "2026-10-16-x"
    LOG = "BTFL_BLACKBOX_LOG_TEST_20261015_094754.bbl"                # of another day: the date rule attaches nothing here
    CLIP = "c0ffee0002.mp4"
    UPTIMES = {1: 100.0, 2: 130.0, 3: 150.0, 4: 260.0}               # one power cycle; where each arm starts on the FC's clock

    def setUp(self):
        super().setUp()
        p = mock.patch.object(sessions, "SERVER_URL", "")
        p.start()
        self.addCleanup(p.stop)
        blackbox.BLACKBOX_DIR.mkdir()
        (blackbox.BLACKBOX_DIR / self.LOG).write_bytes(b"H Product:Blackbox flight data recorder")
        sessions.store().upsert_video(self.S, self.CLIP, 300.0, "h264")

    def test_a_log_attached_by_a_fragment_goes_in_under_its_files_name(self):
        """A log is attached under its file's name whatever was typed for it (a fragment, such as its time): the
        matches, the date rule and the player all go by that name. A name no file answers to is refused, not stored."""
        self.assertEqual(manual.attach(self.S, "20261015_094754"), [self.LOG])
        self.assertEqual(sessions.load(self.S)["blackbox"], [self.LOG])
        with self.assertRaisesRegex(FileNotFoundError, "20261015_111111: 0 blackbox files match"):
            manual.attach(self.S, "20261015_111111")
        self.assertEqual(sessions.load(self.S)["blackbox"], [self.LOG])

    def boot(self, known: tuple, arm: int) -> dict:
        """`match --boot` on `arm`, with the `known` arms matched on the clip before it, each at its true place: the
        clip's clock runs 0.3 % fast of the FC's, video = 1.003 x uptime - 90. {arm: (offset, note)} as stored after."""
        at = lambda i: round(1.003 * self.UPTIMES[i] - 90, 2)
        index = {"file": self.LOG, "boots": [{"first": 1, "last": 4, "arms": list(self.UPTIMES)}],
                 "arms": [{"index": i, "uptime_start": u, "length": 20.0} for i, u in self.UPTIMES.items()]}
        sessions.store().unmatch(self.S, self.CLIP)
        for i in known:
            sessions.store().set_match(self.S, self.CLIP, self.LOG, i, at(i), "by hand")
        with mock.patch.object(blackbox, "index_bbl", lambda b, **k: index):
            first = manual.set_match(self.S, self.CLIP, self.LOG, arm, at(arm), "by hand", boot=True)[0]
        self.assertEqual((first["arm"], first["offset"], first["note"]), (arm, at(arm), "by hand"))       # the named arm first, as given
        return {m["arm"]: (m["offset"], m["note"]) for m in sessions.load(self.S)["matches"]}

    def test_a_boots_other_arms_follow_the_clips_clock(self):
        """`match --boot` places the boot's other arms from the FC's uptime. A clip's clock runs a few tenths of a
        percent off the FC's (#4): with three arms of the boot matched on the clip over a minute (the named one
        counts), the others go along their line, and the note says by how much the clocks differ."""
        got = self.boot(known=(1, 2), arm=4)                                       # at 100, 130 and 260 s of uptime
        self.assertEqual(got[3], (60.45, "derived from arm 4 via uptime (boot 1-4, clock +0.30 %)"))     # 1.003 x 150 - 90; second for second it is 60.78

    def test_too_little_to_tell_a_clock_by(self):
        """Two arms are a line whatever they are, and three within a minute say little of a few tenths of a percent:
        the others are placed second for second from the named arm, and no clock is claimed."""
        got = self.boot(known=(1,), arm=4)                                         # two arms, 160 s apart
        self.assertEqual(got[3], (60.78, "derived from arm 4 via uptime (boot 1-4)"))                    # 170.78 - (260 - 150)
        got = self.boot(known=(1, 2), arm=3)                                       # three arms within 50 s
        self.assertEqual(got[4], (170.45, "derived from arm 3 via uptime (boot 1-4)"))                   # 60.45 + (260 - 150)


class DateChecksTest(_Scratch):
    """#124: a date is a real day written YYYY-MM-DD, wherever one comes in."""

    def test_only_a_real_day_written_in_full_is_one(self):
        self.assertEqual(sessions.day("2028-02-29"), date(2028, 2, 29))
        for bad in ("2026-13-45", "2026-02-29", "2026-W41-1", "20261011", "2026-10-11x", "", None, 20261011):
            self.assertIsNone(sessions.day(bad), bad)

    def test_a_batch_takes_the_first_real_day_it_is_given(self):
        batch = Path(self.tmp.name) / "batch"
        batch.mkdir()
        noon = datetime(2026, 7, 4, 12).timestamp()
        os.utime(batch, (noon, noon))
        imported = "2026-10-11T18:00:00"
        for sidecar, want in (({"date": "2026-10-09", "imported_at": imported}, "2026-10-09"),
                              ({"date": "2026-13-45", "imported_at": imported}, "2026-10-11"),
                              ({"date": "yesterday", "imported_at": imported}, "2026-10-11"),
                              ({"date": "2026-13-45", "imported_at": "2026-02-30T00:00:00"}, "2026-07-04"),
                              ({"imported_at": 5}, "2026-07-04")):
            self.assertEqual(ingest.batch_date_session(batch, sidecar), (want, f"{want}-unsorted"), sidecar)

    def test_a_session_cannot_be_dated_to_no_day(self):
        self.session_with_clip("2026-10-09-park")
        with self.assertRaisesRegex(ValueError, "not a date"):
            edits.set_date("2026-10-09-park", "2026-13-45")
        self.assertTrue((sessions.VIDEOS_DIR / "2026-10-09-park").is_dir())

    def test_no_session_is_renamed_moved_to_or_merged_into_no_day(self):
        S = "2026-10-09-park"
        file = self.session_with_clip(S)
        for what, call in (("rename", lambda: edits.rename_session(S, "2026-13-45-park")),
                           ("move", lambda: edits.move_clip(S, file, "2026-02-29-park")),
                           ("merge", lambda: edits.merge_sessions(S, "2026-02-30-park")),
                           ("a real day, then no name", lambda: edits.rename_session(S, "2026-10-10-pa rk"))):
            with self.subTest(what):
                with self.assertRaisesRegex(ValueError, "a real day"):
                    call()
                self.assertEqual(sorted(p.name for p in sessions.VIDEOS_DIR.iterdir()), [S])
                self.assertEqual([v["file"] for v in sessions.load(S)["videos"]], [file])

    def test_an_iso_week_date_is_not_a_clip_number(self):
        self.assertTrue(trash._numbered("2026-10-09_007"))
        self.assertFalse(trash._numbered("2026-W41-1_007"))


class CacheCarryTest(_Scratch):
    """2026-12-02: a session renamed after its ingest, and the automatch run from the player then read every clip's
    OSD again (nine minutes for three clips): the cache files what it holds for a clip (the OSD readings, the probe,
    the frames, the H.264 proxy) under the clip's folder, which is the session's name. A rename, a clip moved and a
    merge take it along; what the cache holds under another name stays where it is."""
    KINDS = {"osd": "{f}.100.1700000000.2.v9-x.json", "probe": "{f}.100.1700000000.json", "frames": "{s}_t12.jpg", "h264": "{s}.mp4"}

    def put(self, session, f, what=b"cached"):
        for kind, name in self.KINDS.items():
            p = edits.CACHE_DIR / kind / session / name.format(f=f, s=Path(f).stem)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(what)

    def held(self, session):
        return sorted(f"{p.parent.parent.name}/{p.name}" for p in edits.CACHE_DIR.glob(f"*/{session}/*"))

    def names(self, f):
        return sorted(f"{k}/{n.format(f=f, s=Path(f).stem)}" for k, n in self.KINDS.items())

    def test_a_rename_takes_the_cache_along(self):
        A = "2026-10-09-a"
        f = self.session_with_clip(A)
        self.put(A, f)
        (edits.CACHE_DIR / "arms" / A).mkdir(parents=True)              # a log's decoded arms: filed by the log, not here
        edits.rename_session(A, "2026-10-09-b")
        self.assertEqual(self.held("2026-10-09-b"), self.names(f))
        self.assertEqual(self.held(A), [])
        self.assertTrue((edits.CACHE_DIR / "arms" / A).is_dir())

    def test_into_a_name_the_cache_knows_already_nothing_is_replaced(self):
        """A session by the new name may have been there before (renamed away since): its leftovers stay, and the
        clip's own entries join them."""
        A, B = "2026-10-09-a", "2026-10-09-b"
        f = self.session_with_clip(A)
        self.put(A, f)
        self.put(B, "c0000000099.mp4", b"left over")
        (edits.CACHE_DIR / "osd" / B / self.KINDS["osd"].format(f=f)).write_bytes(b"theirs")
        edits.rename_session(A, B)
        self.assertEqual(self.held(B), sorted(self.names(f) + self.names("c0000000099.mp4")))
        self.assertEqual((edits.CACHE_DIR / "osd" / B / self.KINDS["osd"].format(f=f)).read_bytes(), b"theirs")
        self.assertEqual((edits.CACHE_DIR / "h264" / B / "c0000000099.mp4").read_bytes(), b"left over")

    def test_a_clip_moved_takes_its_own_cache_only(self):
        A, B = "2026-10-09-a", "2026-10-09-b"
        f1 = self.session_with_clip(A, "c0000000001.mp4")
        (sessions.VIDEOS_DIR / A / "c0000000002.mp4").write_bytes(b"")
        sessions.refresh(A, probe_videos=False)
        self.put(A, f1)
        self.put(A, "c0000000002.mp4")
        self.put(A, "c00000000011.mp4")                                 # another clip whose name starts like this one's
        edits.move_clip(A, f1, B)
        self.assertEqual(self.held(B), self.names(f1))
        self.assertEqual(self.held(A), sorted(self.names("c0000000002.mp4") + self.names("c00000000011.mp4")))

    def test_a_merge_takes_the_cache_along(self):
        A, B = "2026-10-09-a", "2026-10-09-b"
        f1 = self.session_with_clip(A, "c0000000001.mp4")
        f2 = self.session_with_clip(B, "c0000000002.mp4")
        self.put(A, f1)
        self.put(B, f2)
        edits.merge_sessions(A, B)
        self.assertEqual(self.held(B), sorted(self.names(f1) + self.names(f2)))
        self.assertEqual(self.held(A), [])
        self.assertFalse((edits.CACHE_DIR / "osd" / A).exists())        # emptied: gone, as the session's folder is


@contextmanager
def folding(root):
    """A file system that does not tell upper case from lower, stood in for under `root` (the ones the suite runs on
    do tell): a name is looked up in any case and listed as it was given, and a rename to another case of the name a
    folder has is answered as done and changes nothing, the two being one file to the system. That is Linux on a
    folder that folds; `RealFoldingTest` runs the same tests on one. Only what an edit of folders asks goes through
    it: stat, the listing, mkdir, rmdir and rename."""
    root = os.path.abspath(root)
    real = {n: getattr(os, n) for n in ("stat", "lstat", "listdir", "scandir", "mkdir", "rmdir", "rename")}

    def held(path):
        """`path` as the disk holds it: each part under `root` by the entry that answers for it."""
        if not isinstance(path, (str, os.PathLike)) or not os.path.abspath(path).startswith(root + os.sep):
            return path
        at = root
        for part in os.path.relpath(os.path.abspath(path), root).split(os.sep):
            try:
                names = real["listdir"](at)
            except OSError:
                names = []
            at = os.path.join(at, part if part in names else next((n for n in names if n.casefold() == part.casefold()), part))
        return at

    def rename(src, dst, **k):
        src, dst = held(src), held(dst)
        try:
            if os.path.samestat(real["stat"](src), real["stat"](dst)):
                return
        except OSError:
            pass
        real["rename"](src, dst, **k)

    with ExitStack() as patched:
        for n, f in real.items():
            patched.enter_context(mock.patch.object(os, n, rename if n == "rename" else lambda path=".", *a, _f=f, **k: _f(held(path), *a, **k)))
        yield


class FoldedNamesTest(_Scratch):
    """#84: a session renamed to its own name in another case was refused as "exists". Where the file system does
    not tell upper case from lower, the session's own folder answers for the new name."""
    OLD, NEW = "2026-10-04-Motor-Test", "2026-10-04-motor-test"

    def setUp(self):
        super().setUp()
        root = Path(self.tmp.name)
        (root / "Probe").mkdir()
        folds = (root / "probe").exists()                               # by itself: RealFoldingTest's run
        (root / "Probe").rmdir()
        self.assertTrue(folds or not os.environ.get("ACROSCOPE_TEST_FOLDS"), "the scratch folder was to fold by itself")
        self.fs = ExitStack()
        if not folds:
            self.fs.enter_context(folding(root))

    def tearDown(self):
        self.fs.close()
        super().tearDown()

    def session(self):
        f = self.session_with_clip(self.OLD, "c0ffee0001.mp4")
        for d, name in ((edits.DATA_DIR / "originals", "c0ffee0001.mov"), (edits.CACHE_DIR / "osd", f + ".json")):
            (d / self.OLD).mkdir(parents=True)
            (d / self.OLD / name).write_bytes(b"")
        sessions.store().set_video_fields(self.OLD, f, original=f"originals/{self.OLD}/c0ffee0001.mov")
        self.assertTrue((sessions.VIDEOS_DIR / self.NEW).is_dir(), "the folder answers for its name in another case")
        return f

    def spelled(self, *folders):
        return [sorted(os.listdir(Path(self.tmp.name).joinpath(*d.split("/")))) for d in folders]

    def test_a_rename_to_another_case_of_the_name(self):
        f = self.session()
        s = edits.rename_session(self.OLD, self.NEW)
        self.assertEqual(s["session"], self.NEW)
        self.assertEqual(self.spelled("videos", "originals", "cache/osd"), [[self.NEW]] * 3)    # and no folder by a name in between
        self.assertEqual(self.spelled(f"videos/{self.NEW}", f"originals/{self.NEW}", f"cache/osd/{self.NEW}"), [[f], ["c0ffee0001.mov"], [f + ".json"]])
        self.assertEqual([(v["file"], v["original"]) for v in s["videos"]], [(f, f"originals/{self.NEW}/c0ffee0001.mov")])
        self.assertEqual([m["title"] for m in s["moments"]], ["keep me"])
        self.assertFalse(sessions.store().exists(self.OLD))

    def test_another_folder_answering_for_the_name_is_taken(self):
        """Only the session's own folder is no clash: another session's, spelled another way, still is."""
        self.session()
        other = "2026-10-04-PARK"
        self.session_with_clip(other, "c0ffee0002.mp4")
        with self.assertRaisesRegex(ValueError, " exists$"):
            edits.rename_session(self.OLD, other.lower())
        self.assertEqual(self.spelled("videos", "originals", f"videos/{other}"), [[self.OLD, other], [self.OLD], ["c0ffee0002.mp4"]])
        self.assertTrue(sessions.store().exists(self.OLD))

    def test_the_old_spelling_is_back_when_the_rows_cannot_follow(self):
        self.session()
        with mock.patch.object(Db, "rename_session", side_effect=RuntimeError("the rows stay")), self.assertRaises(RuntimeError) as e:
            edits.rename_session(self.OLD, self.NEW)
        self.assertEqual(getattr(e.exception, "__notes__", []), [])                             # nothing was left under the new name
        self.assertEqual(self.spelled("videos", "originals"), [[self.OLD]] * 2)
        self.assertEqual([m["title"] for m in sessions.load(self.OLD)["moments"]], ["keep me"])

    def test_a_folder_that_cannot_take_the_name_keeps_its_own(self):
        """The folder goes by a name of its own on its way to the new one, which is no session's: when the second
        step fails, it is not left under that."""
        self.session()
        rename, between = os.rename, []

        def refused(src, dst, **k):
            if os.path.basename(dst) == self.NEW:
                between.append(([d.name for d in sessions.session_dirs()], len(os.listdir(sessions.VIDEOS_DIR))))
                raise OSError(errno.EIO, "no")
            return rename(src, dst, **k)
        with mock.patch.object(os, "rename", refused), self.assertRaises(OSError):
            edits.rename_session(self.OLD, self.NEW)
        self.assertEqual(between, [([], 1)])                            # a scan just then finds no session by a third name
        self.assertEqual(self.spelled("videos", "originals"), [[self.OLD]] * 2)
        self.assertTrue(sessions.store().exists(self.OLD))


class RealFoldingTest(unittest.TestCase):
    """`FoldedNamesTest` once more on a folder that folds for real: a tmpfs mounted with `casefold`, in a user
    namespace of the child's own (no root). Skipped where one cannot be had."""
    MOUNT = 'mount -t tmpfs -o casefold none "$0" && mkdir "$0/t" && chattr +F "$0/t" && mkdir "$0/t/A" && test -d "$0/t/a"'

    def test_the_same_on_a_tmpfs_that_folds(self):
        if not all(shutil.which(x) for x in ("unshare", "mount", "chattr")):
            self.skipTest("no unshare, mount or chattr")
        with tempfile.TemporaryDirectory() as tmp:
            sh = ["unshare", "-Urm", "sh", "-c"]
            if subprocess.run(sh + [self.MOUNT, tmp], capture_output=True).returncode:
                self.skipTest("no tmpfs that folds in a user namespace here")
            r = subprocess.run(sh + [self.MOUNT + ' && TMPDIR="$0/t" exec "$@"', tmp, sys.executable, "-m", "unittest", "tests.test_sessions.FoldedNamesTest"],
                               capture_output=True, text=True, cwd=Path(__file__).parent.parent, env={**os.environ, "ACROSCOPE_TEST_FOLDS": "1"})
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        self.assertRegex(r.stderr, r"Ran [1-9][0-9]* tests")


class SessionsListingTest(_Scratch):
    def test_a_retimed_clip_says_so(self):
        """#30: `acroscope sessions <s>` marks a clip re-timed for a mis-stamped frame rate, with the factor."""
        S = "2026-10-14-x"
        f = self.session_with_clip(S, "2026-10-14_007.mp4")
        sessions.store().set_video_fields(S, f, timescale=2.2001, duration=259.8)
        out = io.StringIO()
        with mock.patch.object(sessions, "SERVER_URL", ""), redirect_stdout(out):
            cli.main(["sessions", S])
        line = next(l for l in out.getvalue().splitlines() if "2026-10-14_007" in l)
        self.assertIn("RE-TIMED x2.2001 (mis-stamped frame rate, no sound)", line)


class AutomatchExitTest(_Scratch):
    """automatch tells by its exit code whether it could run (review finding 10): clips named on the command line
    must all go through; a whole-session run fails only when no clip did (some clips there have no log, as 10-07's
    001/002 and 012-019). With --json the failures are in the output too."""
    S = "2026-10-09-am"

    def setUp(self):
        super().setUp()
        for n in (1, 2):
            sessions.store().upsert_video(self.S, f"2026-10-09_00{n}.mp4", 60.0, "h264")

    def automatch(self, *args, fail=()):
        def fake(session, clip, **kw):
            if clip in fail:
                raise FileNotFoundError(f"{clip}: no log covers it")
            return {"clip": clip, "matches": []}
        out, err = io.StringIO(), io.StringIO()
        # SERVER_URL pinned empty: an unset ACROSCOPE_URL means the URL file, and cli.main would proxy this to it
        with mock.patch.object(sessions, "SERVER_URL", ""), mock.patch.object(automatch, "automatch", fake), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                cli.main(["automatch", self.S, *args, "--json"])
                code = 0
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 1
        return code, json.loads(out.getvalue() or "null"), err.getvalue()

    def test_a_named_clip_that_fails_fails_the_command(self):
        code, res, err = self.automatch("2026-10-09_002.mp4", fail={"2026-10-09_002.mp4"})
        self.assertEqual(code, 1)
        self.assertIn("no log covers it", err)
        self.assertEqual(res["errors"], [{"clip": "2026-10-09_002.mp4", "error": "FileNotFoundError: 2026-10-09_002.mp4: no log covers it"}])
        code, _, _ = self.automatch("2026-10-09_001.mp4", "2026-10-09_002.mp4", fail={"2026-10-09_002.mp4"})
        self.assertEqual(code, 1)

    def test_a_session_run_fails_only_when_no_clip_went_through(self):
        code, res, _ = self.automatch(fail={"2026-10-09_002.mp4"})
        self.assertEqual(code, 0)
        self.assertEqual(([r["clip"] for r in res["results"]], [e["clip"] for e in res["errors"]]), (["2026-10-09_001.mp4"], ["2026-10-09_002.mp4"]))
        code, res, _ = self.automatch(fail={"2026-10-09_001.mp4", "2026-10-09_002.mp4"})
        self.assertEqual(code, 1)

    def test_json_without_errors_keeps_its_shape(self):
        code, res, _ = self.automatch("2026-10-09_001.mp4")
        self.assertEqual((code, res), (0, {"clip": "2026-10-09_001.mp4", "matches": []}))   # one clip: the result itself
        code, res, _ = self.automatch()
        self.assertEqual((code, [r["clip"] for r in res]), (0, ["2026-10-09_001.mp4", "2026-10-09_002.mp4"]))

    def test_unmatched_takes_only_clips_without_a_match(self):
        """--unmatched (the player's automatch button): a clip matched by hand is never touched, a missing clip and
        one not probed yet are skipped, and nothing left to match is not a failure."""
        sessions.store().set_match(self.S, "2026-10-09_001.mp4", "a.bbl", 1, 5.0)
        sessions.store().upsert_video(self.S, "2026-10-09_003.mp4", 60.0, "h264", missing_since="2026-10-10T00:00:00")
        sessions.store().upsert_video(self.S, "2026-10-09_004.mp4")
        code, res, _ = self.automatch("--unmatched")
        self.assertEqual((code, res), (0, {"clip": "2026-10-09_002.mp4", "matches": []}))
        sessions.store().set_match(self.S, "2026-10-09_002.mp4", "a.bbl", 2, 5.0)
        code, res, err = self.automatch("--unmatched")
        self.assertEqual((code, res), (0, []))
        self.assertIn("every clip has a match", err)

    def test_unmatched_by_number_and_with_a_log_gone(self):
        """A clip named by its number is the clip; a match to a log no longer in the session is no match."""
        sessions.store().set_match(self.S, "2026-10-09_001.mp4", "a.bbl", 1, 5.0)
        code, res, _ = self.automatch("001", "--unmatched")
        self.assertEqual((code, res), (0, []))
        sessions.store().set_blackbox(self.S, [])                     # a.bbl gone from the session, its match left behind
        code, res, _ = self.automatch("001", "--unmatched")
        self.assertEqual((code, res), (0, {"clip": "2026-10-09_001.mp4", "matches": []}))

    def test_unmatched_with_clips_named(self):
        """Named clips under --unmatched: an unknown name is an error like without the flag (in `errors`, exit 1), a
        missing clip is an error too, a matched one is skipped and said so."""
        sessions.store().set_match(self.S, "2026-10-09_001.mp4", "a.bbl", 1, 5.0)
        code, res, err = self.automatch("nope", "--unmatched")
        self.assertEqual(code, 1)
        self.assertEqual([e["clip"] for e in res["errors"]], ["nope"])
        sessions.store().upsert_video(self.S, "2026-10-09_002.mp4", missing_since="2026-10-10T00:00:00")
        code, res, err = self.automatch("002", "--unmatched")
        self.assertEqual(code, 1)
        self.assertIn("missing", res["errors"][0]["error"])
        self.assertNotIn("every clip has a match", err)
        code, res, err = self.automatch("001", "--unmatched")
        self.assertEqual((code, res), (0, []))
        self.assertIn("has a match, skipped", err)

    def test_unmatched_with_nothing_probed_is_still_a_failure(self):
        sessions.store().upsert_video("2026-10-09-new", "2026-10-09_001.mp4")
        S, self.S = self.S, "2026-10-09-new"
        try:
            code, _, err = self.automatch("--unmatched")
        finally:
            self.S = S
        self.assertEqual(code, 1)
        self.assertIn("no probed clips", err)


if __name__ == "__main__":
    unittest.main()
