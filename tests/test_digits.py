"""#118: a date, a session's name and a clip's number are ASCII digits. `\\d` and `str.isdigit` take every script's
digits (fullwidth, Arabic-Indic, Devanagari) and `int` reads them, so a date written in them passed for one and went
on into a name, a folder or a number. One test per place that reads one; no files but a scratch videos/ folder."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from acroscope import ingest, share
from acroscope.ingest import drop, trash
from acroscope.match import planner
from acroscope.sources import blackbox, video
from acroscope.store import db as store_db
from acroscope.store import edits, sessions
from acroscope.store.db import Db


# 2026-10-11, in three scripts' digits, and with one part in other digits (the year, the month, the day): each
# part's pattern is held on its own
FULLWIDTH, ARABIC, DEVANAGARI = "２０２６-１０-１１", "٢٠٢٦-١٠-١١", "२०२६-१०-११"
OTHER = (FULLWIDTH, ARABIC, DEVANAGARI, "２０２６-10-11", "2026-١٠-11", "2026-10-११")
LOG = "BTFL_BLACKBOX_LOG_X_20261011_120000_B.bbl"
LOG_OTHER = "BTFL_BLACKBOX_LOG_X_２０２６１０１１_１２００００_B.bbl"
# the date alone, the time alone in other digits
LOGS_OTHER = (LOG_OTHER, "BTFL_BLACKBOX_LOG_X_２０２６１０１１_120000_B.bbl", "BTFL_BLACKBOX_LOG_X_20261011_١٢٠٠٠٠_B.bbl")


class DigitsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = Db(self.root / "t.db")
        self.addCleanup(self.db.c.close)
        self.videos = self.root / "videos"
        self.videos.mkdir()
        for p in (mock.patch.object(sessions, "_store", self.db), mock.patch.object(sessions, "SERVER_URL", ""),
                  mock.patch.object(sessions, "VIDEOS_DIR", self.videos), mock.patch.object(edits, "VIDEOS_DIR", self.videos),
                  mock.patch.object(video, "VIDEOS_DIR", self.videos), mock.patch.object(edits, "DATA_DIR", self.root),
                  mock.patch.object(edits, "CACHE_DIR", self.root / "cache"),
                  mock.patch.object(blackbox, "BLACKBOX_DIR", self.root / "blackbox")):
            p.start()
            self.addCleanup(p.stop)

    def test_a_sidecars_date(self):
        """ingest.batch_date_session: the sidecar is a paired device's. A date of other digits is no date: the
        batch is dated by its folder, as one with no date is, and its session and clip names are built from that."""
        d = self.root / "batch"
        d.mkdir()
        noon = datetime(2026, 10, 9, 12).timestamp()
        os.utime(d, (noon, noon))
        for date in OTHER:
            for sc in ({"date": date, "session": "park"}, {"imported_at": date + "T10:00:00", "session": "park"}):
                self.assertEqual(ingest.batch_date_session(d, sc), ("2026-10-09", "2026-10-09-park"), sc)
        self.assertEqual(ingest.batch_date_session(d, {"date": "2026-10-11", "session": "park"}), ("2026-10-11", "2026-10-11-park"))
        self.assertEqual(ingest.batch_date_session(d, {"imported_at": "2026-10-12T10:00:00"}), ("2026-10-12", "2026-10-12-unsorted"))

    def test_the_days_last_number(self):
        """ingest.next_numbers: the day's sequence goes on from its last <date>_NNN, and a name ending in other
        digits is not one of them."""
        S = "2026-10-11-park"
        self.db.upsert_video(S, "c000000001.mp4", name="2026-10-11_003")
        for i, n in enumerate(("００９", "٠٠٩", "००९")):
            self.db.upsert_video(S, f"c00000001{i}.mp4", name=f"2026-10-11_{n}")
        self.assertEqual(ingest.next_numbers("2026-10-11", 2), ["2026-10-11_004", "2026-10-11_005"])

    def test_the_events_a_device_is_offered(self):
        """drop.events: the names after a session's date. A session dated in other digits has no such name."""
        self.db.ensure_session("2026-10-11-park", "2026-10-11")
        for date in OTHER:
            self.db.ensure_session(f"{date}-lawn", "2026-10-12")
        self.assertEqual(drop.labels()["events"], ["park"])

    def test_a_sessions_new_date(self):
        """edits.set_date: refused as no date, before a session's name is built from it."""
        S = "2026-10-09-park"
        (self.videos / S).mkdir()
        self.db.ensure_session(S)
        for date in OTHER:
            with self.assertRaisesRegex(ValueError, "not a date"):
                edits.set_date(S, date)
        self.assertEqual([d.name for d in sessions.session_dirs()], [S])
        self.assertEqual(edits.set_date(S, "2026-10-11")["session"], "2026-10-11-park")

    def test_a_session_folder(self):
        """sessions.session_dirs: a folder under videos/ is a session's when its name begins with a date."""
        for name in ("2026-10-11-park", *(f"{date}-lawn" for date in OTHER), "notes"):
            (self.videos / name).mkdir()
        self.assertEqual([d.name for d in sessions.session_dirs()], ["2026-10-11-park"])

    def test_a_clip_by_its_number(self):
        """sessions.resolve_clip and video.resolve_video: a clip's bare number is ASCII digits. Anything else is no
        such clip, a superscript too (a digit to `isdigit`, a ValueError from `int`)."""
        S = "2026-10-07-s"
        self.db.upsert_video(S, "c0ffee0001.mp4", name="2026-10-07_003")
        (self.videos / S).mkdir()
        (self.videos / S / "2026-10-07_004.mp4").write_bytes(b"")           # a file on disk, not registered
        self.assertEqual(sessions.resolve_clip(S, "3"), "c0ffee0001.mp4")
        self.assertEqual(video.resolve_video(S, "004").name, "2026-10-07_004.mp4")
        for n in ("３", "٠٠٣", "०३", "²", "３3"):
            with self.subTest(n), self.assertRaises(FileNotFoundError):
                sessions.resolve_clip(S, n)
        for n in ("４", "٠٠٤", "०४", "²", "0４"):
            with self.subTest(n), self.assertRaises(FileNotFoundError):
                video.resolve_video(S, n)

    def test_a_shares_expiry(self):
        """share.parse_expiry: a number and a unit."""
        now = datetime(2026, 10, 22, 12, tzinfo=timezone.utc)
        self.assertEqual(share.parse_expiry("30d", now), "2026-11-21T12:00:00+00:00")
        for spec in ("３０d", "٣٠d", "३०d"):
            with self.subTest(spec), self.assertRaises(ValueError):
                share.parse_expiry(spec, now)

    def test_a_clips_place_in_time(self):
        """planner.clip_order: only a readable name <date>_NNN has a place."""
        self.assertEqual(planner.clip_order("2026-10-11_001"), "2026-10-11_001")
        for name in (*(f"{date}_001" for date in OTHER), "2026-10-11_００１", "2026-10-11_٠٠١",
                     "2026-10-11_0０1"):                       # the whole name: not 2026-10-11_0
            self.assertIsNone(planner.clip_order(name), name)

    def test_a_logs_place_in_time_and_its_craft(self):
        """planner._log_order and planner._craft: the date and time in a log's name."""
        self.assertEqual(planner._log_order(LOG), "20261011120000")
        self.assertEqual(planner._craft(LOG), "X")
        for name in LOGS_OTHER:
            with self.subTest(name):
                self.assertEqual(planner._log_order(name), name)
                self.assertEqual(planner._craft(name), name)

    def test_a_logs_date(self):
        """blackbox.bbl_date: a log's name is its sender's. A date of other digits in it is none."""
        self.assertEqual(blackbox.bbl_date(Path(LOG)), "2026-10-11")
        self.assertIsNone(blackbox.bbl_date(Path(LOG_OTHER)))
        self.assertIsNone(blackbox.bbl_date(Path("BTFL_BLACKBOX_LOG_X_٢٠٢٦١٠١١_120000_B.bbl")))

    def test_a_name_asked_back_from_the_bin(self):
        """trash._numbered: the name a clip comes back under is <date>_NNN."""
        self.assertTrue(trash._numbered("2026-10-11_007"))
        for name in ("2026-10-11_００７", "2026-10-11_٠٠٧", "2026-10-11_००७", "2026-10-11_00²"):
            self.assertFalse(trash._numbered(name), name)

    def test_a_moments_number(self):
        """The next moment id (db.next_id, and a clip's moments coming back from the bin): after the last m<N>."""
        S = "2026-10-11-park"
        self.assertEqual(store_db.last_moment(["m02", "m٩٩", "m９", "mx", "m"]), 2)
        self.assertEqual(store_db.last_moment(["m02", "m1٩", "m3x"]), 2)      # the whole id: not m1 nor m3
        self.assertEqual(store_db.last_moment([]), 0)
        self.db.tag(S, "c000000001.mp4", 1, 2, "a roll", [], mid="m02")
        self.db.tag(S, "c000000001.mp4", 3, 4, "a flip", [], mid="m٩٩")
        self.assertEqual(self.db.next_id(S), "m03")


if __name__ == "__main__":
    unittest.main()
