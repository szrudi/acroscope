"""The database on its own: a temp file, no data dir. Run: .venv/bin/python -m unittest discover tests"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from acroscope.store import db
from acroscope.store.db import Db


class DbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Db(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_empty_shape(self):
        s = self.db.load("2026-10-07-x")
        self.assertEqual(s, {"session": "2026-10-07-x", "date": "2026-10-07", "note": "", "place": None, "tags": [],
                             "videos": [], "blackbox": [], "matches": [], "moments": []})
        self.assertFalse(self.db.exists("2026-10-07-x"))

    def test_settings(self):
        """The pilot's tricks layer (#45) and whatever comes next: one JSON document per key, with its stamp."""
        self.assertIsNone(self.db.setting("tricks"))
        r = self.db.set_setting("tricks", {"version": 1, "skill": "beginner"})
        self.assertEqual(r["value"], {"version": 1, "skill": "beginner"})
        self.assertEqual(self.db.setting("tricks"), r)
        r2 = self.db.set_setting("tricks", {"version": 1})
        self.assertEqual(self.db.setting("tricks")["value"], {"version": 1})
        self.assertGreaterEqual(r2["updated_at"], r["updated_at"])
        self.assertTrue(self.db.delete_setting("tricks"))
        self.assertFalse(self.db.delete_setting("tricks"))
        self.assertIsNone(self.db.setting("tricks"))

    def test_clips_matches_moments(self):
        S = "2026-10-07-s"
        self.db.upsert_video(S, "2026-10-07_001.mp4", 10.5, "h264")
        self.db.upsert_video(S, "2026-10-07_001.mp4")            # a re-scan without a probe keeps the probe
        self.db.set_match(S, "2026-10-07_001.mp4", "a.bbl", 3, 1.234, "osd")
        self.db.set_match(S, "2026-10-07_001.mp4", "a.bbl", 3, 2.254)  # same key: replaced, not duplicated; hundredths kept
        m1 = self.db.tag(S, "2026-10-07_001.mp4", 1, 4, "flip", ["flip"], metrics={"x": 1})
        m2 = self.db.tag(S, "2026-10-07_001.mp4", 0.5, 2, "earlier", [], note="first try")
        self.db.tag(S, "2026-10-07_001.mp4", 1, 5, "flip edited", ["flip", "roll"], mid=m1["id"])
        s = self.db.load(S)
        self.assertEqual(s["videos"], [{"file": "2026-10-07_001.mp4", "name": "2026-10-07_001", "duration": 10.5, "codec": "h264", "note": ""}])
        self.assertEqual(s["blackbox"], ["a.bbl"])                   # attached by the match
        self.assertEqual(s["matches"], [{"video": "2026-10-07_001.mp4", "bbl": "a.bbl", "arm": 3, "offset": 2.25, "note": ""}])
        self.assertEqual([m["id"] for m in s["moments"]], [m2["id"], m1["id"]])   # sorted by start
        self.assertEqual(s["moments"][0]["note"], "first try")
        self.assertEqual(s["moments"][1]["title"], "flip edited")
        self.assertEqual(s["moments"][1]["tags"], ["flip", "roll"])
        self.assertEqual(s["moments"][1]["metrics"], {"x": 1})
        self.assertEqual(self.db.next_id(S), "m03")
        self.assertTrue(self.db.untag(S, m2["id"]))
        self.assertFalse(self.db.untag(S, m2["id"]))
        self.assertEqual(self.db.unmatch(S, "2026-10-07_001.mp4"), 1)
        self.assertEqual(self.db.sessions()[0]["moments"], 1)

    def test_names_and_fields(self):
        S = "2026-10-07-s"
        self.db.upsert_video(S, "c0ffee0001.mp4", name="2026-10-07_003")      # an ingested clip: id on disk, readable name
        self.db.upsert_video(S, "c0ffee0001.mp4", 12.0, "h264")              # a later probe keeps the name
        self.db.set_video_fields(S, "c0ffee0001.mp4", cuts=[[0, 5.0], [9.5, 12.0]], original="originals/x.mov", original_until="2026-10-17")
        v = self.db.load(S)["videos"][0]
        self.assertEqual((v["name"], v["duration"], v["cuts"], v["original"]), ("2026-10-07_003", 12.0, [[0, 5.0], [9.5, 12.0]], "originals/x.mov"))
        self.db.upsert_video("2026-10-07-other", "2026-10-07_004.mp4")
        self.assertEqual(sorted(self.db.names_on("2026-10-07")), ["2026-10-07_003", "2026-10-07_004"])

    def test_missing_and_purge(self):
        S = "2026-10-09-s"
        old = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        self.db.upsert_video(S, "a.mp4", 1, "h264", missing_since=old)
        self.db.upsert_video(S, "b.mp4", 1, "h264", missing_since=datetime.now(timezone.utc).isoformat())
        self.db.upsert_video(S, "c.mp4", 1, "h264")
        self.db.upsert_video(S, "d.mp4", 1, "h264", missing_since=(datetime.now(timezone.utc) - timedelta(days=7, seconds=60)).isoformat())
        self.db.upsert_video(S, "e.mp4", 1, "h264", missing_since=(datetime.now(timezone.utc) - timedelta(days=7) + timedelta(hours=1)).isoformat())
        self.db.tag(S, "a.mp4", 0, 1, "kept until purged", [])
        self.assertEqual(self.db.sessions()[0]["missing"], 4)
        gone = self.db.purge(S, days=7)                                 # a and d are past 7 days, e is an hour short of it
        self.assertEqual([(r["video"], r["missing_since"], r["moments"]) for r in gone], [("a.mp4", old, 1), ("d.mp4", gone[1]["missing_since"], 0)])
        self.assertEqual([v["file"] for v in self.db.load(S)["videos"]], ["b.mp4", "c.mp4", "e.mp4"])
        self.assertEqual(self.db.purge(S, days=7), [])                # b is too recent
        self.assertEqual(len(self.db.purge(S, video="b.mp4")), 1)    # named explicitly: removed regardless
        self.db.upsert_video(S, "c.mp4", missing_since=None)          # back: mark cleared
        self.assertNotIn("missing_since", self.db.load(S)["videos"][0])

    def test_import_json_idempotent(self):
        p = Path(self.tmp.name) / "session.json"
        p.write_text(json.dumps({"session": "2026-10-07-s", "date": "2026-10-07", "note": "n",
                                 "videos": [{"file": "x.mp4", "duration": 3.0, "codec": "hevc", "note": "vn"}],
                                 "blackbox": ["z.bbl"], "matches": [{"video": "x.mp4", "bbl": "z.bbl", "arm": 1, "offset": 5.0, "note": ""}],
                                 "moments": [{"id": "m07", "video": "x.mp4", "start": 1, "end": 2, "title": "t", "tags": ["poi"], "note": ""}]}))
        self.db.import_json(p)
        self.db.import_json(p)
        s = self.db.load("2026-10-07-s")
        self.assertEqual((s["note"], s["videos"][0]["note"], s["blackbox"], len(s["matches"]), [m["id"] for m in s["moments"]]),
                         ("n", "vn", ["z.bbl"], 1, ["m07"]))
        self.assertEqual(self.db.next_id("2026-10-07-s"), "m08")


class EditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Db(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_rename_move_delete(self):
        A, B = "2026-10-11-a", "2026-10-11-b"
        self.db.upsert_video(A, "c1.mp4", name="2026-10-11_001")
        self.db.upsert_video(A, "c2.mp4", name="2026-10-11_002")
        self.db.attach(A, "x.bbl")
        self.db.set_match(A, "c1.mp4", "x.bbl", 1, 2.0)
        self.db.tag(A, "c1.mp4", 0, 1, "m", ["flip"])
        self.db.set_note(A, "note a")
        self.db.set_video_fields(A, "c1.mp4", original=f"originals/{A}/c1.mov")
        self.db.rename_session(A, "2026-10-12-renamed")
        s = self.db.load("2026-10-12-renamed")
        self.assertEqual((s["date"], s["note"], len(s["videos"]), s["blackbox"], len(s["matches"]), len(s["moments"])),
                         ("2026-10-12", "note a", 2, ["x.bbl"], 1, 1))
        self.assertEqual(s["videos"][0]["original"], "originals/2026-10-12-renamed/c1.mov")   # the folder moved with it
        self.assertFalse(self.db.exists(A))
        with self.assertRaises(ValueError):
            self.db.rename_session("2026-10-12-renamed", "2026-10-12-renamed")
        self.db.tag(B, "other.mp4", 0, 1, "already here", [])               # B has an m01 of its own
        self.db.move_clip("2026-10-12-renamed", "c1.mp4", B)
        b = self.db.load(B)
        self.assertEqual(([v["file"] for v in b["videos"]], len(b["matches"]), len(b["moments"])), (["c1.mp4"], 1, 2))
        self.assertEqual(sorted(m["id"] for m in b["moments"]), ["m01", "m02"])    # the moved moment was renumbered
        self.assertEqual([v["file"] for v in self.db.load("2026-10-12-renamed")["videos"]], ["c2.mp4"])
        self.db.delete_session(B)
        self.assertFalse(self.db.exists(B))
        for t in ("videos", "matches", "moments"):               # cascaded (load() would hide orphans: it returns the empty shape)
            self.assertEqual(self.db.c.execute(f"SELECT count(*) FROM {t} WHERE session = ?", (B,)).fetchone()[0], 0, t)


class MigrateTest(unittest.TestCase):
    def test_columns_added_later_come_with_a_reopen(self):
        """A database from before the columns added since a table shipped opens, and they take values."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Db(Path(tmp) / "t.db")
            db.upsert_video("2026-10-14-s", "c1.mp4", 10.0, "h264")
            for col in ("name", "cuts", "original", "original_until", "timescale"):
                db.c.execute(f"ALTER TABLE videos DROP COLUMN {col}")
            db.c.execute("ALTER TABLE batches DROP COLUMN result")
            db.c.execute("ALTER TABLE batches DROP COLUMN device")
            db.c.execute("ALTER TABLE batches DROP COLUMN committed_at")
            db2 = Db(Path(tmp) / "t.db")
            db2.set_video_fields("2026-10-14-s", "c1.mp4", name="2026-10-14_001", cuts=[[0, 4.0]], original="originals/x.mov",
                                 original_until="2026-10-21", timescale=2.2)
            v = db2.load("2026-10-14-s")["videos"][0]
            self.assertEqual((v["name"], v["cuts"], v["original"], v["original_until"], v["timescale"]),
                             ("2026-10-14_001", [[0, 4.0]], "originals/x.mov", "2026-10-21", 2.2))
            db2.set_batch("b1", status="done", result={"clips": [], "logs": []}, device="d1", committed_at="2026-10-14T10:00:00+00:00")
            self.assertEqual(db2.batches()[0]["result"], {"clips": [], "logs": []})
            self.assertEqual(db2.batches()[0]["device"], "d1")
            self.assertEqual(db2.batches()[0]["committed_at"], "2026-10-14T10:00:00+00:00")

    def test_a_database_from_before_the_short_clips_and_the_kept_failure_opens(self):
        """The live database has neither `batches.retried` nor `batch_clips.trash`/`length`: a reopen adds them, and a
        retry and a short clip's note then take them (the record reads `trash` on every inbox listing)."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Db(Path(tmp) / "t.db")
            db.set_batch("b1", status="failed", error="OSError: the first run")
            db.c.execute("ALTER TABLE batches DROP COLUMN retried")
            for col in ("trash", "length", "error", "repair"):
                db.c.execute(f"ALTER TABLE batch_clips DROP COLUMN {col}")
            db2 = Db(Path(tmp) / "t.db")
            self.assertTrue(db2.retry_batch("b1"))
            db2.add_batch_clip("b1", "VID0001.mov", "", "2026-10-11-s", trash="trash/2026-10-11/2026-10-11-s/short/VID0001.mov", length=4.0,
                               repair="rebuilt from 60 frames at 30 fps")
            db2.add_batch_clip("b1", "VID0002.mov", "", "2026-10-11-s", trash="trash/2026-10-11/2026-10-11-s/broken/VID0002.mov",
                               error="ffprobe exited 1: VID0002.mov: Invalid data found when processing input")
            b = db2.batches()[0]
            self.assertEqual((b["status"], b["retried"], b["result"]), ("pending", "OSError: the first run", {
                "clips": [], "logs": [], "short": ["VID0001.mov"], "broken": ["VID0002.mov"], "repaired": ["VID0001.mov"]}))
            row = db2.c.execute("SELECT trash, length FROM batch_clips").fetchone()
            self.assertEqual((row["trash"], row["length"]), ("trash/2026-10-11/2026-10-11-s/short/VID0001.mov", 4.0))
            self.assertEqual(db2.short_clips("b1"), {     # what a retry moves a noted clip into the trash with
                "VID0001.mov": {"length": 4.0, "error": None, "repair": "rebuilt from 60 frames at 30 fps"},
                "VID0002.mov": {"length": None, "error": "ffprobe exited 1: VID0002.mov: Invalid data found when processing input", "repair": None}})


class BatchRunTest(unittest.TestCase):
    """A batch's runs: the failure a retry or a run by hand answers is kept, a retry is only for a failed batch."""
    def test_each_run_keeps_the_failure_it_answers(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Db(Path(tmp) / "t.db")
            row = lambda: {k: v for k, v in db.batch("b").items() if k in ("status", "started_at", "error", "retried")}
            db.run_batch("b", "T1")                                         # put into inbox/ by hand: no row before its run
            self.assertEqual(row(), {"status": "running", "started_at": "T1", "error": None, "retried": None})
            db.set_batch("b", status="failed", error="e1")
            self.assertTrue(db.retry_batch("b"))
            self.assertEqual(row(), {"status": "pending", "started_at": "T1", "error": None, "retried": "e1"})
            self.assertFalse(db.retry_batch("b"))                          # pending already: a second press changes nothing
            self.assertEqual(row()["retried"], "e1")
            db.run_batch("b", "T2")
            self.assertEqual(row(), {"status": "running", "started_at": "T2", "error": None, "retried": "e1"})
            db.set_batch("b", status="failed", error="e2")
            db.run_batch("b", "T3")                                         # by hand, failed again: this failure is the one answered
            self.assertEqual(row(), {"status": "running", "started_at": "T3", "error": None, "retried": "e2"})
            db.set_batch("b", status="done")
            self.assertFalse(db.retry_batch("b"))                          # a stale page's button: done stays done
            self.assertFalse(db.retry_batch("nothing"))
            self.assertEqual(row()["status"], "done")

    def test_a_run_the_server_lost_is_failed_and_can_be_tried_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Db(Path(tmp) / "t.db")
            db.run_batch("lost", "T1")
            db.set_batch("lost", progress={"clip": "2026-10-11_002", "step": "compress"})
            db.set_batch("done", status="done")
            db.set_batch("waits", status="pending")
            self.assertEqual(db.fail_interrupted("Interrupted"), ["lost"])
            self.assertEqual({b["id"]: (b["status"], b["error"], b["progress"]) for b in db.batches()},
                             {"lost": ("failed", "Interrupted", None), "done": ("done", None, None), "waits": ("pending", None, None)})
            self.assertTrue(db.retry_batch("lost"))
            self.assertEqual(db.fail_interrupted("Interrupted"), [])

    def test_a_run_files_the_batch_under_the_session_it_has_and_dates_it_by_that(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Db(Path(tmp) / "t.db")
            db.run_batch("b", "T1")
            self.assertEqual(db.file_batch("b", "2026-10-11-wrong"), "2026-10-11-wrong")
            db.ensure_session("2026-10-11-wrong")                         # a clip of it came in
            db.rename_session("2026-10-11-wrong", "2026-10-12-right")
            self.assertEqual(db.file_batch("b", "2026-10-11-wrong"), "2026-10-12-right")
            self.assertEqual((db.batch("b")["session"], db.batch("b")["date"]), ("2026-10-12-right", "2026-10-12"))

    def test_a_batch_keeps_what_its_sidecar_said(self):
        """What a batch says of its session is kept with it when it is filed, with or without a place: its sidecar is
        gone once it is consumed. A later run files it again and changes none of it; a batch from before says nothing,
        and neither does one that was never filed. A list of batches does not carry it."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Db(Path(tmp) / "t.db")
            self.addCleanup(db.c.close)
            words = {"place": None, "tags": ["windy"], "note": "the gate fell over", "made": "2026-10-11", "day": {"tags": ["windy"], "note": ""}}
            for b in ("named", "placed", "before", "quiet"):
                db.run_batch(b, "T1")
            db.file_batch("named", "2026-10-11-ground", None, words)
            db.file_batch("placed", "2026-10-11-s0123456789", "park", {**words, "place": "park"})
            db.file_batch("before", "2026-10-11-s0123456789", "park")
            db.file_batch("quiet", "2026-10-11-unsorted")
            self.assertEqual([db.batch_says(b) for b in ("named", "placed", "before", "quiet", "nowhere")],
                             [words, {**words, "place": "park"}, None, None, None])
            db.file_batch("named", "2026-10-11-ground", "hall", {**words, "note": "another"})      # a retry: said once
            self.assertEqual(db.batch_says("named"), words)
            self.assertEqual({b["id"]: b.get("place") for b in db.batches()}, {"named": None, "placed": "park", "before": "park", "quiet": None})
            self.assertFalse(any("said" in b for b in db.batches()))


class BatchRecordTest(unittest.TestCase):
    """What a batch brought, read as it stands now (`Db._records`), on the shapes the ingest tests do not make."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Db(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_log_counts_for_the_batchs_own_session_and_clips_decide(self):
        """The scan gives a day's logs to every session of that day with none of its own, so a log is attached in
        several sessions: it counts for the batch's own while it is there, and the clips decide before the logs."""
        db, P, C, A = self.db, "2026-11-29-park", "2026-11-29-cinema", "2026-11-29-aaa"
        L1, L2 = "BTFL_BLACKBOX_LOG_Q_20261129_150000_X.bbl", "BTFL_BLACKBOX_LOG_Q_20261129_160000_X.bbl"
        db.set_batch("clips", status="done", session=P)
        db.record_log("clips", L1, P, L1)
        db.record_ingested("clips", "VID0001.mov", P, "c0000000001.mp4", "2026-11-29_001", 30.0, "h264")
        db.set_batch("logs", status="done", session=P)                     # a log of its own after its clips
        db.record_log("logs", L2, P, L2)
        for s in (C, A):                                                    # first by name, before park
            db.set_blackbox(s, [L1, L2])
        self.assertEqual({b["id"]: b["session"] for b in db.batches()}, {"clips": P, "logs": P})
        db.move_clip(P, "c0000000001.mp4", C)
        self.assertEqual(db.batch("clips")["session"], C)                  # its one clip is there now; its log stays in park
        db.detach(P, L2)
        db.detach(A, L2)
        self.assertEqual(db.batch("logs")["session"], C)                   # out of its own: where it is still attached

    def test_a_tie_goes_to_the_first_clip_and_logs_are_known_whatever_their_case_or_new_name(self):
        db, A, B = self.db, "2026-11-29-a", "2026-11-29-b"
        db.set_batch("t", status="done", session=A)
        db.record_ingested("t", "VID0001.mov", A, "c0000000001.mp4", "2026-11-29_001", 30.0, "h264")
        db.record_ingested("t", "VID0002.mov", A, "c0000000002.mp4", "2026-11-29_002", 30.0, "h264")
        db.record_log("t", "LOUD.BBL", B, "LOUD.BBL")                      # a card that shouts
        db.record_log("t", "BTFL_x.bbl", B, "BTFL_x-2.bbl")               # a log by that name was there: renamed on arrival
        db.move_clip(A, "c0000000001.mp4", B)
        b = db.batch("t")
        self.assertEqual((b["session"], b["result"]), (B, {"clips": ["2026-11-29_001", "2026-11-29_002"], "logs": ["BTFL_x-2.bbl", "LOUD.BBL"]}))
        db.move_clip(A, "c0000000002.mp4", "2026-11-29-c")
        db.move_clip(B, "c0000000001.mp4", "2026-11-29-c")
        db.rename_session("2026-11-29-c", "2026-11-29-d")
        self.assertEqual(db.batch("t")["session"], "2026-11-29-d")         # a rename takes them along
        db.move_clip("2026-11-29-d", "c0000000002.mp4", "2026-11-29-e")
        self.assertEqual(db.batch("t")["session"], "2026-11-29-d")         # one clip each way: the first's, though both logs are in b

    def test_a_merged_batchs_log_counts_where_the_merge_put_it(self):
        """The note still names the session the log came into; merged away, the batch's own is the merge's."""
        db, P, Z, L = self.db, "2026-11-29-park", "2026-11-29-zoo", "BTFL_BLACKBOX_LOG_Q_20261129_160000_X.bbl"
        db.set_batch("logs", status="done", session=P)
        db.record_log("logs", L, P, L)
        db.set_blackbox("2026-11-29-aaa", [L])                              # the scan gave it to another session of the day
        db.ensure_session(Z)
        db.attach(Z, L)                                                     # what a merge does: the logs into the other session,
        db.rehome_batches(P, Z)                                             # the batches along, the session gone
        db.delete_session(P)
        self.assertEqual(db.batch("logs")["session"], Z)

    def test_with_no_clip_left_a_batch_is_where_its_logs_are_one_written_before_the_notes_too(self):
        db, A, B = self.db, "2026-11-29-a", "2026-11-29-b"
        db.set_batch("old", status="done", session=A, result={"clips": ["2026-11-29_001"], "logs": ["BTFL_old.bbl"]})
        db.record_ingested("old", "VID0001.mov", A, "c0000000001.mp4", "2026-11-29_001", 30.0, "h264")
        db.set_blackbox(B, ["BTFL_old.bbl"])                                # attached in b alone, by hand
        self.assertEqual(db.batch("old")["session"], A)                    # the clip decides
        db.delete_clip(A, "c0000000001.mp4")
        b = db.batch("old")
        self.assertEqual((b["session"], b["result"]), (B, {"clips": [], "logs": ["BTFL_old.bbl"], "gone": ["VID0001.mov"]}))

    def test_with_no_clip_left_a_batch_stays_in_its_own_session_while_a_log_of_it_is_there(self):
        """Whatever its logs are called: one of two in its own session is enough, though the other session has both."""
        db, C, D = self.db, "2026-11-29-c", "2026-11-29-d"
        for first, second in (("BTFL_a.bbl", "BTFL_b.bbl"), ("BTFL_b.bbl", "BTFL_a.bbl")):
            with self.subTest(first):
                bid = f"logs-{first}"
                db.set_batch(bid, status="done", session=C)
                db.record_log(bid, first, C, first)
                db.record_log(bid, second, C, second)
                db.set_blackbox(D, ["BTFL_a.bbl", "BTFL_b.bbl"])
                db.detach(C, second)
                self.assertEqual(db.batch(bid)["session"], C)
                db.detach(C, first)
                self.assertEqual(db.batch(bid)["session"], D)               # none there now: where most of them are
                db.set_blackbox(C, [])
                db.c.execute("DELETE FROM detached")
        # out of its own session: where most of its logs are, each counted in every session it is attached to
        db.set_batch("two", status="done", session="2026-11-29-own")
        db.record_log("two", "BTFL_c.bbl", "2026-11-29-own", "BTFL_c.bbl")
        db.record_log("two", "BTFL_d.bbl", "2026-11-29-own", "BTFL_d.bbl")
        db.set_blackbox("2026-11-29-x", ["BTFL_c.bbl"])
        db.set_blackbox("2026-11-29-y", ["BTFL_c.bbl", "BTFL_d.bbl"])
        db.set_blackbox("2026-11-29-own", [])
        self.assertEqual(db.batch("two")["session"], "2026-11-29-y")


class DeviceTest(unittest.TestCase):
    """The devices that may upload through the drop (#75)."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Db(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_token_is_given_once_and_kept_as_a_hash(self):
        d = self.db.add_device("field phone")
        self.assertEqual(set(d), {"id", "name", "token", "created_at"})
        self.assertRegex(d["id"], r"^d[0-9a-f]{10}$")
        self.assertRegex(d["token"], r"^[A-Za-z0-9_-]{43}$")              # 32 random bytes: nothing to guess
        rows = self.db.devices()
        self.assertEqual(rows, [{"id": d["id"], "name": "field phone", "created_at": d["created_at"], "last_seen_at": None, "revoked_at": None}])
        on_disk = b"".join(f.read_bytes() for f in Path(self.tmp.name).iterdir())          # the file and its write-ahead log
        self.assertIn(b"field phone", on_disk)
        self.assertNotIn(d["token"].encode(), on_disk)

    def test_the_token_names_its_device_until_revoked(self):
        a, b = self.db.add_device("phone"), self.db.add_device("phone")    # the same name twice: two devices
        self.assertNotEqual(a["id"], b["id"])
        self.assertNotEqual(a["token"], b["token"])
        self.assertEqual(self.db.device_for(a["token"])["id"], a["id"])
        self.assertEqual(self.db.device_for(b["token"])["name"], "phone")
        for wrong in (a["token"] + "x", a["token"][:-1], a["id"], "", None):
            self.assertIsNone(self.db.device_for(wrong), wrong)
        self.assertTrue(self.db.revoke_device(a["id"]))
        self.assertFalse(self.db.revoke_device(a["id"]))                   # once
        self.assertFalse(self.db.revoke_device("d0000000000"))
        self.assertIsNone(self.db.device_for(a["token"]))
        self.assertEqual(self.db.device_for(b["token"])["id"], b["id"])    # the other one still uploads
        more = [self.db.add_device(f"phone {i}, in the same second") for i in range(5)]
        self.assertEqual([x["id"] for x in self.db.devices()], [x["id"] for x in (a, b, *more)])   # in the order they were paired
        by_id = {x["id"]: x for x in self.db.devices()}
        self.assertTrue(by_id[a["id"]]["revoked_at"])                      # the row stays: what was paired, and until when
        self.assertIsNone(by_id[b["id"]]["revoked_at"])

    def test_a_device_is_seen_when_its_token_is_used(self):
        d = self.db.add_device("phone")
        self.assertIsNone(self.db.devices()[0]["last_seen_at"])
        self.db.device_for("not-" + d["token"])
        self.assertIsNone(self.db.devices()[0]["last_seen_at"])            # a wrong token is nobody
        self.db.device_for(d["token"])
        seen = self.db.devices()[0]["last_seen_at"]
        self.assertAlmostEqual(datetime.fromisoformat(seen).timestamp(), datetime.now(timezone.utc).timestamp(), delta=5)

    def test_last_seen_is_kept_to_the_minute(self):
        """An upload is many requests: the stamp is written once a minute, and it is the minute the device was last here."""
        d = self.db.add_device("phone")
        seen = []
        for stamp in ("2026-10-11T10:00:05+00:00", "2026-10-11T10:00:55+00:00", "2026-10-11T10:01:00+00:00", "2026-10-12T10:01:30+00:00", "2027-01-01T00:00:00+00:00"):
            with mock.patch.object(db, "now", lambda: stamp):
                self.db.device_for(d["token"])
            seen.append(self.db.devices()[0]["last_seen_at"])
        self.assertEqual(seen, ["2026-10-11T10:00:05+00:00", "2026-10-11T10:00:05+00:00", "2026-10-11T10:01:00+00:00", "2026-10-12T10:01:30+00:00", "2027-01-01T00:00:00+00:00"])

    def test_a_device_name_is_some_text(self):
        for bad in ("", "   ", None, 7, "x" * 61, "two\nlines"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.db.add_device(bad)
        self.assertEqual(self.db.add_device("  Rudi's Pixel  ")["name"], "Rudi's Pixel")
        self.assertEqual(len(self.db.add_device("x" * 60)["name"]), 60)

    def test_a_batch_keeps_its_device(self):
        """The device that handed a batch in stays on its row through ingest's own updates; a batch put there by hand has none."""
        self.db.set_batch("20261011-100000-ab12", device="d1")
        self.db.set_batch("20261011-100000-ab12", status="running", progress={"step": "compress"})
        self.db.set_batch("20261011-110000-9", status="done")
        got = {b["id"]: (b["device"], b["status"]) for b in self.db.batches()}
        self.assertEqual(got, {"20261011-100000-ab12": ("d1", "running"), "20261011-110000-9": (None, "done")})
        self.assertEqual(self.db.batch("20261011-100000-ab12")["device"], "d1")
        self.assertEqual(self.db.batch("20261011-100000-ab12")["progress"], {"step": "compress"})
        self.assertIsNone(self.db.batch("20261011-999999-zz"))


class BatchBackfillTest(unittest.TestCase):
    def test_result_backfilled_from_clips_and_log_stamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Db(Path(tmp) / "t.db")
            S = "2026-10-10-unsorted"
            db.upsert_video(S, "cabc.mp4", name="2026-10-10_006")
            db.attach(S, "BTFL_BLACKBOX_LOG_OTTO_20261010_203503_BETAFPVG473_V2.bbl")
            db.set_batch("20261010-203503-564331", status="done", session=S)
            db.add_batch_clip("20261010-203503-564331", "VID00001.mov", "cabc.mp4", S)
            db2 = Db(Path(tmp) / "t.db")                                   # a reopen runs the migration
            self.assertEqual(db2.batches()[0]["result"], {"clips": ["2026-10-10_006"], "logs": ["BTFL_BLACKBOX_LOG_OTTO_20261010_203503_BETAFPVG473_V2.bbl"]})


if __name__ == "__main__":
    unittest.main()
