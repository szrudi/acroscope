"""What a session says of itself (#127): a place, tags, and what the list shows beside them. The database on a temp
file, then the store's functions and the CLI on a scratch data dir."""
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from acroscope import cli, config, server
from acroscope.sources import blackbox
from acroscope.store import db as dbmod, edits, sessions
from acroscope.store.db import Db

try:
    from tests.test_sessions import _Scratch
except ImportError:
    from test_sessions import _Scratch

S = "2026-10-04-motor-jitter-testing"


class PlacesDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Db(Path(self.tmp.name) / "t.db")
        self.db.ensure_session(S)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_session_starts_with_neither(self):
        s = self.db.load(S)
        self.assertEqual((s["place"], s["tags"]), (None, []))
        row = self.db.sessions()[0]
        self.assertEqual((row["place"], row["tags"]), (None, []))
        self.assertEqual(self.db.places(), [])

    def test_a_place_and_tags(self):
        self.assertEqual(self.db.describe(S, place="park", tags=["race-practice", "gear-test"]),
                         {"place": "park", "tags": ["race-practice", "gear-test"]})
        s = self.db.load(S)
        self.assertEqual((s["place"], s["tags"]), ("park", ["race-practice", "gear-test"]))
        row = self.db.sessions()[0]
        self.assertEqual((row["place"], row["tags"]), ("park", ["race-practice", "gear-test"]))

    def test_what_is_not_named_stays(self):
        self.db.describe(S, place="park", tags=["race-practice"])
        self.db.describe(S, tags=["gear-test"])
        self.assertEqual(self.db.load(S)["place"], "park")
        self.db.describe(S, place="home")
        self.assertEqual(self.db.load(S)["tags"], ["gear-test"])

    def test_a_place_is_defined_by_being_used(self):
        self.db.describe(S, place="park")
        self.db.ensure_session("2026-10-05-x")
        self.db.describe("2026-10-05-x", place="home")
        self.db.ensure_session("2026-10-06-x")
        self.db.describe("2026-10-06-x", place="park")
        ps = self.db.places()
        self.assertEqual([(p["name"], p["sessions"]) for p in ps], [("park", 2), ("home", 1)])
        self.assertEqual([p["color"] for p in ps], list(dbmod.PLACE_COLORS[:2]))      # each its own colour, in the palette's order

    def test_a_place_in_another_case_is_the_same_place(self):
        self.db.describe(S, place="park")
        self.assertEqual(self.db.describe(S, place="Park ")["place"], "park")
        self.assertEqual(len(self.db.places()), 1)

    def test_a_place_cleared(self):
        self.db.describe(S, place="park")
        for nothing in ("", None, "  "):
            self.db.describe(S, place="park")
            self.assertIsNone(self.db.describe(S, place=nothing)["place"])
        self.assertEqual([(p["name"], p["sessions"]) for p in self.db.places()], [("park", 0)])   # the list keeps it

    def test_names_are_one_short_line(self):
        for bad in ("a\nb", "x" * 41, "a\tb", 7, ["park"]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.db.describe(S, place=bad)
        for bad in ("race-practice", [7], ["a\nb"], ["a,b"], ["x" * 41], [""]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.db.describe(S, tags=bad)
        self.assertEqual(self.db.load(S)["place"], None)
        self.assertEqual(self.db.describe(S, tags=[" gear-test ", "gear-test", "race-practice"])["tags"], ["gear-test", "race-practice"])
        self.assertEqual(self.db.describe(S, place="  " + "x" * 40 + " ")["place"], "x" * 40)      # counted as it is stored

    def test_a_name_a_file_cannot_hold_is_refused(self):
        """JSON may carry half a character, which no database holds, and a line can end in more ways than a newline."""
        for bad in ("\ud800", "a\u2028b", "a\u2029b", "a\x85b", "a\x7fb"):
            with self.assertRaises(ValueError, msg=repr(bad)) as e:
                self.db.describe(S, place="wood", tags=["fine", bad])
            self.assertIn("one line", str(e.exception))
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.db.describe(S, place=bad)
        self.assertEqual((self.db.load(S)["place"], self.db.load(S)["tags"], self.db.places()), (None, [], []))
        self.assertEqual(self.db.describe(S, tags=["café ✈"])["tags"], ["café ✈"])

    def test_a_name_that_is_no_step_in_a_path(self):
        """A place is removed by its name in a path, where a . or .. segment is nowhere."""
        for bad in (".", "..", "a/../b", "./a", " .. "):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.db.set_place(bad)
        for fine in ("a/b", "St. Mary", "...", "a..b"):
            self.assertEqual(self.db.set_place(fine)["name"], fine)

    def test_a_write_that_fails_halfway_leaves_nothing(self):
        self.db.c.execute("CREATE TRIGGER full BEFORE UPDATE OF tags ON sessions BEGIN SELECT RAISE(ABORT, 'disk full'); END")
        with self.assertRaises(sqlite3.Error):
            self.db.describe(S, place="wood", tags=["fine"])
        self.assertEqual((self.db.load(S)["place"], self.db.places()), (None, []))

    def test_a_session_that_is_not_there_is_not_made(self):
        with self.assertRaises(FileNotFoundError):
            self.db.describe("2026-10-09-nothing", place="park")
        self.assertFalse(self.db.exists("2026-10-09-nothing"))
        self.assertEqual(self.db.places(), [])

    def test_a_place_recoloured(self):
        self.db.describe(S, place="park")
        self.assertEqual(self.db.set_place("park", "#010203")["color"], "#010203")
        self.assertEqual(self.db.set_place("park")["color"], "#010203")                # no colour named: kept
        self.assertEqual(self.db.set_place("hall", "#0a0b0c"), {"name": "hall", "color": "#0a0b0c", "pos": 1})
        for bad in ("red", "#12345", "#1234567", "javascript:x"):
            with self.assertRaises(ValueError):
                self.db.set_place("park", bad)

    def test_a_new_place_comes_after_the_last(self):
        """After one was dropped too: no spot is given twice. The ninth has the palette's first colour again. A place
        is dropped by its name in any case."""
        for n in "abc":
            self.db.set_place(n)
        self.assertTrue(self.db.delete_place("A"))
        self.assertEqual(self.db.set_place("d")["pos"], 3)
        for n in "efgh":
            self.db.set_place(n)
        self.assertEqual(self.db.set_place("i")["color"], dbmod.PLACE_COLORS[0])

    def test_a_place_renamed_takes_its_sessions(self):
        self.db.describe(S, place="park")
        self.db.set_place("home")
        self.assertEqual(self.db.rename_place("park", "city park")["name"], "city park")
        self.assertEqual(self.db.load(S)["place"], "city park")
        self.assertEqual([p["name"] for p in self.db.places()], ["city park", "home"])   # its spot and its colour kept
        self.assertEqual(self.db.places()[0]["color"], dbmod.PLACE_COLORS[0])
        with self.assertRaises(ValueError):
            self.db.rename_place("city park", "Home")                                # another place's name, in any case
        with self.assertRaises(ValueError):
            self.db.rename_place("nowhere", "x")
        self.assertEqual(self.db.rename_place("city park", "City Park")["name"], "City Park")   # its own, in another case
        self.assertEqual(self.db.load(S)["place"], "City Park")

    def test_a_place_deleted_leaves_its_sessions_their_word(self):
        self.db.describe(S, place="park")
        self.assertTrue(self.db.delete_place("park"))
        self.assertFalse(self.db.delete_place("park"))
        self.assertEqual(self.db.places(), [])
        self.assertEqual(self.db.load(S)["place"], "park")

    def test_a_place_named_again_takes_back_its_sessions(self):
        """A place off the list left its sessions the word. Named again, in any case, it is theirs again: they are
        counted and a rename takes them along. A place renamed to that word takes them too."""
        self.db.describe(S, place="park")
        self.db.delete_place("park")
        self.db.ensure_session("2026-10-05-x")
        self.db.describe("2026-10-05-x", place="Park")
        self.assertEqual([(p["name"], p["sessions"]) for p in self.db.places()], [("Park", 2)])
        self.assertEqual(self.db.load(S)["place"], "Park")
        self.db.rename_place("Park", "city")
        self.assertEqual([self.db.load(s)["place"] for s in (S, "2026-10-05-x")], ["city", "city"])
        self.db.delete_place("city")
        self.db.set_place("hall")
        self.db.rename_place("hall", "City")
        self.assertEqual((self.db.load(S)["place"], self.db.places()[0]["sessions"]), ("City", 2))

    def test_a_place_off_the_list_stays_off(self):
        """Saying the word a session has already changes nothing, so it defines nothing either."""
        self.db.describe(S, place="park")
        self.db.delete_place("park")
        self.assertEqual(self.db.describe(S, place="park", tags=["windy"]), {"place": "park", "tags": ["windy"]})
        self.assertEqual(self.db.places(), [])

    def test_a_rename_keeps_them(self):
        self.db.describe(S, place="park", tags=["gear-test"])
        self.db.rename_session(S, "2026-10-04-x")
        s = self.db.load("2026-10-04-x")
        self.assertEqual((s["place"], s["tags"]), ("park", ["gear-test"]))

    def test_the_list_counts_what_was_flown(self):
        self.db.upsert_video(S, "a.mp4", 60.0, "h264")
        self.db.upsert_video(S, "b.mp4", 30.5, "h264")
        self.db.upsert_video(S, "c.mp4")                                       # not probed yet
        self.db.set_blackbox(S, ["x.bbl", "y.bbl"])
        self.db.set_match(S, "a.mp4", "x.bbl", 1, 0.0)
        self.db.set_match(S, "a.mp4", "x.bbl", 2, 40.0)
        self.db.set_match(S, "b.mp4", "x.bbl", 2, -20.0)                       # arm 2 runs over two clips: one flight
        self.db.set_match(S, "b.mp4", "y.bbl", 2, 5.0)                         # another log's arm 2: another flight
        self.db.tag(S, "a.mp4", 1, 2, "", ["roll", "crash"])
        self.db.tag(S, "a.mp4", 3, 4, "", ["roll"])
        self.db.ensure_session("2026-10-05-x")
        rows = {r["session"]: r for r in self.db.sessions()}
        self.assertEqual((rows[S]["duration"], rows[S]["flights"], rows[S]["moment_tags"]), (90.5, 3, {"roll": 2, "crash": 1}))
        self.assertEqual((rows["2026-10-05-x"]["duration"], rows["2026-10-05-x"]["flights"], rows["2026-10-05-x"]["moment_tags"]), (0, 0, {}))
        self.assertEqual(self.db.flown(), {S: [("x.bbl", 1), ("x.bbl", 2), ("y.bbl", 2)]})

    def test_the_list_stands_whatever_a_moments_tags_hold(self):
        """A moment counts once for a tag it says twice, and one stored with something else than words as its tags
        (from before that was refused) does not take the list with it."""
        self.db.upsert_video(S, "a.mp4", 60.0, "h264")
        self.db.tag(S, "a.mp4", 1, 2, "", ["roll", "roll"])
        self.db.tag(S, "a.mp4", 3, 4, "", [["x"], 7, "roll"])
        self.assertEqual(self.db.sessions()[0]["moment_tags"], {"roll": 2})
        self.assertEqual(self.db.tag_usage(), {"roll": 2})

    def test_a_batchs_name_sets_the_place_when_it_is_one(self):
        self.db.set_place("city park")
        self.assertEqual(self.db.place_from_name(S, "City-Park"), "city park")       # as ingest cleaned the name, in any case
        self.assertEqual(self.db.load(S)["place"], "city park")
        self.db.set_place("home")
        self.assertEqual(self.db.place_from_name(S, "home"), "city park")            # the one it has stays
        self.db.ensure_session("2026-10-05-x")
        for name in ("gear-test", "", None):
            self.assertIsNone(self.db.place_from_name("2026-10-05-x", name))        # no place by that name: none made
        self.assertEqual([p["name"] for p in self.db.places()], ["city park", "home"])
        self.db.set_place("★")                                                       # nothing of it is left in a key
        self.assertIsNone(self.db.place_from_name("2026-10-05-x", "!!"))

    def test_a_log_that_makes_the_session_makes_it_at_the_place(self):
        new = "2026-10-05-park"
        self.db.set_place("park")
        self.db.run_batch("b", dbmod.now())
        self.db.c.execute("CREATE TRIGGER stuck BEFORE UPDATE OF place ON sessions BEGIN SELECT RAISE(ABORT, 'disk trouble'); END")
        with self.assertRaises(sqlite3.Error):
            self.db.record_log("b", "x.bbl", new, "x.bbl", "park")
        self.assertEqual((self.db.exists(new), self.db.batch_clips("b"), self.db.c.in_transaction), (False, {}, False))
        self.db.c.execute("DROP TRIGGER stuck")
        self.db.record_log("b", "x.bbl", new, "x.bbl", "park")
        self.assertEqual((self.db.load(new)["place"], self.db.load(new)["blackbox"]), ("park", ["x.bbl"]))


class OldDatabaseTest(unittest.TestCase):
    def test_a_database_from_before_gains_the_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            c = sqlite3.connect(path)
            c.execute("CREATE TABLE sessions (name TEXT PRIMARY KEY, date TEXT, note TEXT NOT NULL DEFAULT '', created_at TEXT, updated_at TEXT)")
            c.execute("INSERT INTO sessions (name, date, note) VALUES (?, '2026-10-04', 'kept')", (S,))
            c.commit(); c.close()
            db = Db(path)
            s = db.load(S)
            self.assertEqual((s["note"], s["place"], s["tags"]), ("kept", None, []))
            self.assertEqual(db.describe(S, place="park", tags=["gear-test"]), {"place": "park", "tags": ["gear-test"]})


class ListingTest(_Scratch):
    """The list as the server gives it: the database's rows plus what the cache knows of the arms flown."""
    def setUp(self):
        super().setUp()
        self.cache = mock.patch.object(config, "CACHE_DIR", Path(self.tmp.name) / "cache")
        self.cache.start()
        blackbox.BLACKBOX_DIR.mkdir()

    def tearDown(self):
        self.cache.stop()
        super().tearDown()

    def index(self, stem, arms):
        (blackbox.BLACKBOX_DIR / f"{stem}.bbl").write_bytes(b"x")
        d = config.CACHE_DIR / "arms" / stem
        d.mkdir(parents=True, exist_ok=True)
        (d / "arms.json").write_text(json.dumps({"v": blackbox.INDEX_VERSION, "file": f"{stem}.bbl", "stem": stem, "date": None, "boots": [],
                                                 "arms": [{"index": i, "length": n, "headers": {"Craft name": craft}} for i, n, craft in arms]}))

    def test_air_time_and_crafts_come_from_the_arms_a_clip_covers(self):
        f = self.session_with_clip(S, "2026-10-04_001.mp4")
        self.index("x", [(1, 100.0, "WHOOP65"), (2, 50.5, "WHOOP65"), (3, 999.0, "OTHER")])
        self.index("y", [(1, 20.0, "WHOOP75")])
        db = sessions.store()
        db.set_blackbox(S, ["x.bbl", "y.bbl", "z.bbl"])
        db.set_match(S, f, "x.bbl", 1, 0.0)
        db.set_match(S, f, "x.bbl", 2, 110.0)
        db.set_match(S, f, "y.bbl", 1, 170.0)
        db.set_match(S, f, "z.bbl", 4, 200.0)                                   # a log that was never decoded
        row = next(r for r in sessions.listing() if r["session"] == S)
        self.assertEqual((row["flights"], row["air"], row["crafts"]), (4, 170.5, ["WHOOP65", "WHOOP75"]))

    def test_a_session_with_no_decoded_arm_has_no_air_time(self):
        f = self.session_with_clip(S, "2026-10-04_001.mp4")
        sessions.store().set_match(S, f, "z.bbl", 1, 0.0)
        self.session_with_clip("2026-10-05-x", "2026-10-05_001.mp4")
        rows = {r["session"]: r for r in sessions.listing()}
        self.assertEqual((rows[S]["flights"], rows[S]["air"], rows[S]["crafts"]), (1, None, []))
        self.assertEqual((rows["2026-10-05-x"]["flights"], rows["2026-10-05-x"]["air"], rows["2026-10-05-x"]["crafts"]), (0, None, []))
        self.assertFalse(config.CACHE_DIR.exists())                             # and asking made no folder for it

    def test_an_arm_without_a_length_adds_none(self):
        f = self.session_with_clip(S, "2026-10-04_001.mp4")
        self.index("x", [(1, None, "WHOOP65"), (2, 50.5, None)])
        sessions.store().set_match(S, f, "x.bbl", 1, 0.0)
        sessions.store().set_match(S, f, "x.bbl", 2, 10.0)
        self.assertEqual((sessions.listing()[0]["air"], sessions.listing()[0]["crafts"]), (50.5, ["WHOOP65"]))

    def test_an_index_decoded_again_is_read_again(self):
        f = self.session_with_clip(S, "2026-10-04_001.mp4")
        sessions.store().set_match(S, f, "x.bbl", 1, 0.0)
        self.index("x", [(1, 100.0, "WHOOP65")])
        self.assertEqual(sessions.listing()[0]["air"], 100.0)
        self.index("x", [(1, 120.5, "WHOOP65")])
        os.utime(config.CACHE_DIR / "arms" / "x" / "arms.json", ns=(1, 1))      # as long as the first and its time told apart on any disk
        self.assertEqual(sessions.listing()[0]["air"], 120.5)

    def test_an_index_by_an_older_decoder_says_nothing(self):
        f = self.session_with_clip(S, "2026-10-04_001.mp4")
        sessions.store().set_match(S, f, "x.bbl", 1, 0.0)
        self.index("x", [(1, 100.0, "WHOOP65")])
        p = config.CACHE_DIR / "arms" / "x" / "arms.json"
        p.write_text(json.dumps(dict(json.loads(p.read_text()), v=blackbox.INDEX_VERSION - 1)))
        row = sessions.listing()[0]
        self.assertEqual((row["air"], row["crafts"]), (None, []))

    def test_nothing_is_decoded_for_the_list(self):
        f = self.session_with_clip(S, "2026-10-04_001.mp4")
        (blackbox.BLACKBOX_DIR / "x.bbl").write_bytes(b"H Product:Blackbox flight data recorder by Nicholas Sherlock\n")
        sessions.store().set_match(S, f, "x.bbl", 1, 0.0)
        with mock.patch.object(blackbox, "_decode", side_effect=AssertionError("decoded for a list")):
            self.assertIsNone(sessions.listing()[0]["air"])


class ResolveTest(_Scratch):
    def setUp(self):
        super().setUp()
        db = sessions.store()
        for name, place, tags in (("2026-10-14-a", "park", ["race-practice"]), ("2026-10-14-b", "home", []), ("2026-10-15-a", "park", [])):
            db.ensure_session(name)
            db.describe(name, place=place, tags=tags)

    def test_a_key_or_its_fragment_as_before(self):
        self.assertEqual(sessions.resolve_session("2026-10-14-a"), "2026-10-14-a")
        self.assertEqual(sessions.resolve_session("10-15"), "2026-10-15-a")
        with self.assertRaises(FileNotFoundError):
            sessions.resolve_session("10-14")                                  # two that day

    def test_a_day_and_its_place_or_tag(self):
        self.assertEqual(sessions.resolve_session("10-14 home"), "2026-10-14-b")
        self.assertEqual(sessions.resolve_session("10-14 Park"), "2026-10-14-a")
        self.assertEqual(sessions.resolve_session("race-practice"), "2026-10-14-a")
        self.assertEqual(sessions.resolve_session("10-14  race"), "2026-10-14-a")
        with self.assertRaises(FileNotFoundError) as e:
            sessions.resolve_session("park")                                   # two at the park
        self.assertIn("2 sessions match", str(e.exception))
        with self.assertRaises(FileNotFoundError):
            sessions.resolve_session("10-15 home")                             # every word has to fit one session

    def test_a_place_with_capitals_and_a_folder_not_in_the_database(self):
        sessions.store().describe("2026-10-14-b", place="City Hall", tags=["Gear Test"])
        (sessions.VIDEOS_DIR / "2026-10-17-new").mkdir()
        self.assertEqual(sessions.resolve_session("10-14 hall"), "2026-10-14-b")
        self.assertEqual(sessions.resolve_session("GEAR"), "2026-10-14-b")
        self.assertEqual(sessions.resolve_session("NEW"), "2026-10-17-new")

    def test_a_fragment_only_one_key_has_is_that_session(self):
        """What resolved before still does: two sessions are at the park, one key says park."""
        db = sessions.store()
        db.ensure_session("2026-10-16-park-run")
        db.describe("2026-10-16-park-run", place="home")
        self.assertEqual(sessions.resolve_session("park"), "2026-10-16-park-run")


class DescribeTest(_Scratch):
    """The picker's form in one go: place, tags, note and date, all of what was asked or nothing."""
    A, B = "2026-10-14-a", "2026-10-15-a"

    def setUp(self):
        super().setUp()
        self.session_with_clip(self.A, "2026-10-14_001.mp4")
        self.session_with_clip(self.B, "2026-10-15_001.mp4")
        sessions.store().describe(self.A, place="park", tags=["windy"])
        sessions.store().set_note(self.A, "as it was")

    def says(self, s):
        d = sessions.load(s)
        return d["place"], d["tags"], d["note"]

    def test_all_of_it(self):
        got = edits.describe(self.A, place="home", tags=["gear-test"], note="new", date="2026-10-20")
        self.assertEqual(got, {"session": "2026-10-20-a", "date": "2026-10-20", "place": "home", "tags": ["gear-test"], "note": "new"})
        self.assertEqual(self.says("2026-10-20-a"), ("home", ["gear-test"], "new"))
        self.assertFalse(sessions.store().exists(self.A))
        self.assertTrue((sessions.VIDEOS_DIR / "2026-10-20-a" / "2026-10-14_001.mp4").exists())

    def test_what_is_not_named_stays(self):
        self.assertEqual(edits.describe(self.A, note="new")["session"], self.A)
        self.assertEqual(self.says(self.A), ("park", ["windy"], "new"))
        self.assertEqual(edits.describe(self.A, date="2026-10-14")["session"], self.A)      # the day it has: nothing to move
        self.assertEqual(edits.describe(self.A, note="")["note"], "")

    def test_a_write_that_fails_leaves_folders_and_rows_together(self):
        """The new date's folders move, then a write fails: the rename's own (and so would one that took the rename
        back), or the rest's. The folders are back with the rows, all as it was, and the error is the write's."""
        db = sessions.store()
        (edits.DATA_DIR / "originals" / self.A).mkdir(parents=True)
        self.session_with_clip("oldname", "2026-10-13_001.mp4")                       # a key from before keys had a date
        for trigger, how in (("BEFORE INSERT ON sessions", "ABORT"), ("BEFORE UPDATE OF note ON sessions", "ABORT"), ("BEFORE UPDATE OF note ON sessions", "ROLLBACK")):
            db.c.execute(f"CREATE TRIGGER full {trigger} BEGIN SELECT RAISE({how}, 'disk full'); END")
            for s in (self.A, "oldname"):
                was = self.says(s)
                with self.assertRaisesRegex(sqlite3.Error, "disk full", msg=(trigger, s)):
                    edits.describe(s, place="wood", note="new", date="2026-10-20")
                self.assertEqual(self.says(s), was, (trigger, s))
                self.assertTrue(any((sessions.VIDEOS_DIR / s).iterdir()), (trigger, s))
            self.assertEqual([p.name for p in sessions.VIDEOS_DIR.iterdir() if p.name.startswith("2026-10-20")], [], trigger)
            self.assertTrue((edits.DATA_DIR / "originals" / self.A).is_dir(), trigger)
            self.assertEqual([r["session"] for r in db.sessions() if r["session"].startswith("2026-10-20")], [], trigger)
            db.c.execute("DROP TRIGGER full")

    def test_folders_that_cannot_move_or_go_back(self):
        """What a failed rename puts back is what it moved, each folder on its own, and the error is the first one."""
        own, new, move = edits.DATA_DIR / "originals", "2026-10-20-a", edits._move_dir
        (own / self.A).mkdir(parents=True)
        def second_fails(old, to):
            if old == own / self.A:
                raise OSError("no room")
            move(old, to)
        with mock.patch.object(edits, "_move_dir", second_fails), self.assertRaisesRegex(OSError, "no room"):
            edits.describe(self.A, date="2026-10-20")
        self.assertTrue((sessions.VIDEOS_DIR / self.A).is_dir() and (own / self.A).is_dir())
        (own / self.A).rmdir()                                             # none to move, and another process makes one by the new name
        def another_comes(old, to):
            if old.name != self.A:
                return move(old, to)
            (own / new).mkdir(parents=True, exist_ok=True)
            raise OSError("no room")
        with mock.patch.object(edits, "_move_dir", another_comes), self.assertRaises(OSError):
            edits.describe(self.A, date="2026-10-20")
        self.assertEqual(((own / new).is_dir(), (own / self.A).is_dir()), (True, False))
        (own / new).rename(own / self.A)
        def stuck_there(old, to):
            if old == sessions.VIDEOS_DIR / new:                               # the first one to go back
                raise OSError(5, "stuck")
            move(old, to)
        db = sessions.store()
        db.c.execute("CREATE TRIGGER full BEFORE INSERT ON sessions BEGIN SELECT RAISE(ABORT, 'disk full'); END")
        with mock.patch.object(edits, "_move_dir", stuck_there), self.assertRaisesRegex(sqlite3.Error, "disk full") as e:
            edits.describe(self.A, date="2026-10-20")
        self.assertEqual(((sessions.VIDEOS_DIR / new).is_dir(), (own / self.A).is_dir(), (own / new).exists()), (True, True, False))
        self.assertIn("stuck", " ".join(e.exception.__notes__))

    def test_a_folder_that_stays_behind_is_told(self):
        """A failed move that could not be taken back whole: the answer and the server's log name the folder left, by
        the sessions' names and not by its path."""
        def fails(*a, **k):
            (sessions.VIDEOS_DIR / self.A).mkdir()                         # somebody made it again meanwhile
            raise kind("disk full")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        left = "videos/2026-10-20-a is still there, while the database has it as 2026-10-14-a: 2026-10-14-a is there too"
        for kind, code in ((RuntimeError, 500), (ValueError, 400), (FileNotFoundError, 404)):
            log = io.StringIO()
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/api/session/{self.A}/describe", json.dumps({"date": "2026-10-20"}).encode(), method="POST")
            with mock.patch.object(dbmod.Db, "rename_session", fails), redirect_stderr(log), self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req)
            error = json.loads(e.exception.read())["error"]
            e.exception.close()
            self.assertEqual((e.exception.code, error.split("disk full")[1]), (code, "; " + left))
            self.assertIn(left, log.getvalue())
            self.assertIn("disk full", log.getvalue())                     # and what it came from
            self.assertNotIn(str(edits.DATA_DIR), error + log.getvalue())
            (sessions.VIDEOS_DIR / self.A).rmdir()
            (sessions.VIDEOS_DIR / "2026-10-20-a").rename(sessions.VIDEOS_DIR / self.A)

    def test_one_refused_and_nothing_is_stored(self):
        good = {"place": "wood", "tags": ["calm"], "note": "new", "date": "2026-10-20"}
        for field, bad in (("date", "2026-10-15"), ("date", "2026-02-30"), ("date", ""), ("date", None), ("date", 5), ("note", None), ("note", 7),
                           ("note", "\ud800"), ("tags", ["ok", "a,b"]), ("place", "a\nb")):
            with self.assertRaises(ValueError, msg=(field, bad)):
                edits.describe(self.A, **{**good, field: bad})
            self.assertEqual(self.says(self.A), ("park", ["windy"], "as it was"), (field, bad))
            self.assertEqual([p["name"] for p in sessions.store().places()], ["park"], (field, bad))
            self.assertTrue((sessions.VIDEOS_DIR / self.A).is_dir(), (field, bad))
        with self.assertRaises(FileNotFoundError):
            edits.describe("2026-10-30-nowhere", **good)
        self.assertFalse(sessions.store().exists("2026-10-30-nowhere") or sessions.store().exists("2026-10-20-nowhere"))


class MergeTest(_Scratch):
    def test_the_one_merged_into_keeps_its_place_and_gains_the_tags(self):
        a, b = "2026-10-14-a", "2026-10-14-b"
        self.session_with_clip(a, "2026-10-14_001.mp4")
        self.session_with_clip(b, "2026-10-14_002.mp4")
        db = sessions.store()
        db.describe(a, place="park", tags=["gear-test", "race-practice"])
        db.describe(b, place="home", tags=["race-practice", "with-friends"])
        s = edits.merge_sessions(a, b)
        self.assertEqual((s["place"], s["tags"]), ("home", ["race-practice", "with-friends", "gear-test"]))

    def test_one_without_a_place_takes_the_merged_ones(self):
        a, b = "2026-10-14-a", "2026-10-14-b"
        self.session_with_clip(a, "2026-10-14_001.mp4")
        self.session_with_clip(b, "2026-10-14_002.mp4")
        sessions.store().describe(a, place="park")
        self.assertEqual(edits.merge_sessions(a, b)["place"], "park")


    def test_a_merge_brings_no_place_back_to_the_list(self):
        a, b, c = "2026-10-14-a", "2026-10-14-b", "2026-10-14-c"
        for n, name in enumerate((a, b, c), 1):
            self.session_with_clip(name, f"2026-10-14_00{n}.mp4")
        db = sessions.store()
        db.describe(a, place="park", tags=["windy"])
        db.delete_place("park")
        self.assertEqual(edits.merge_sessions(a, b)["place"], "park")         # the word goes along, to one without a place
        self.assertEqual(db.places(), [])
        s = edits.merge_sessions(c, b)
        self.assertEqual((s["place"], s["tags"], db.places()), ("park", ["windy"], []))


class CliTest(_Scratch):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sessions, "SERVER_URL", ""), redirect_stdout(out), redirect_stderr(err):
            try:
                cli.main(list(args))
            except SystemExit as e:
                return out.getvalue(), err.getvalue(), e.code
        return out.getvalue(), err.getvalue(), 0

    def test_describe_sets_and_says(self):
        self.session_with_clip(S, "2026-10-04_001.mp4")
        out, _, code = self.run_cli("describe", "10-04", "--place", "park", "--tags", "race-practice, gear-test")
        self.assertEqual((code, json.loads(out)), (0, {"session": S, "place": "park", "tags": ["race-practice", "gear-test"], "note": ""}))
        out, _, _ = self.run_cli("describe", "10-04")                           # nothing named: what it says now
        self.assertEqual(json.loads(out)["place"], "park")
        out, _, _ = self.run_cli("describe", "10-04", "--place", "", "--tags", "")
        self.assertEqual((json.loads(out)["place"], json.loads(out)["tags"]), (None, []))
        _, err, code = self.run_cli("describe", "10-04", "--place", "x" * 41)
        self.assertEqual(code, 1)
        self.assertIn("place", err)

    def test_the_list_says_the_place_and_the_tags(self):
        self.session_with_clip(S, "2026-10-04_001.mp4")
        sessions.store().describe(S, place="park", tags=["race-practice", "gear-test"])
        out, _, _ = self.run_cli("sessions")
        line = next(l for l in out.splitlines() if l.startswith(S))
        self.assertIn("park", line)
        self.assertIn("race-practice, gear-test", line)
        with mock.patch.object(sessions, "listing", lambda: [{**r, "duration": 60.0, "air": 125.0} for r in sessions.store().sessions()]):
            line = next(l for l in self.run_cli("sessions")[0].splitlines() if l.startswith(S))
        self.assertIn("2:05.0", line)                                              # the time in the air, not the clips' own
        out, _, _ = self.run_cli("sessions", "10-04")
        self.assertIn("park · race-practice, gear-test", out.splitlines()[0])

    def test_places(self):
        self.session_with_clip(S, "2026-10-04_001.mp4")
        sessions.store().describe(S, place="park")
        out, _, _ = self.run_cli("place", "hall", "--color", "#0a0b0c")
        self.assertEqual(json.loads(out), {"name": "hall", "color": "#0a0b0c", "pos": 1})
        out, _, _ = self.run_cli("places")
        self.assertEqual([l.split()[0] for l in out.splitlines()], ["park", "hall"])
        self.assertIn("1 session", out.splitlines()[0])
        out, _, _ = self.run_cli("place", "park", "--rename", "city park")
        self.assertEqual(json.loads(out)["name"], "city park")
        self.assertEqual(sessions.load(S)["place"], "city park")
        out, _, _ = self.run_cli("place", "hall", "--rm")
        self.assertEqual(json.loads(out), {"removed": True})
        out, _, _ = self.run_cli("places", "--json")
        self.assertEqual([(p["name"], p["sessions"]) for p in json.loads(out)], [("city park", 1)])

    def test_place_does_one_thing(self):
        """A colour, a new name or a removal: two asked at once, or a name left empty (a shell variable not set), is
        refused, never one of them done and the other dropped."""
        self.session_with_clip(S, "2026-10-04_001.mp4")
        sessions.store().describe(S, place="park")
        before = sessions.store().places()
        for args in (("--rename", "city", "--color", "#010203"), ("--rm", "--rename", "city"), ("--rm", "--color", "#010203"), ("--rename=",)):
            _, err, code = self.run_cli("place", "park", *args)
            self.assertTrue(code and err, args)
            self.assertEqual(sessions.store().places(), before, args)


if __name__ == "__main__":
    unittest.main()
