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

    def test_a_log_that_makes_the_session_makes_it_at_the_place(self):
        new = "2026-10-05-park"
        self.db.set_place("park")
        self.db.run_batch("b", dbmod.now())
        self.db.c.execute("CREATE TRIGGER stuck BEFORE UPDATE OF place ON sessions BEGIN SELECT RAISE(ABORT, 'disk trouble'); END")
        with self.assertRaises(sqlite3.Error):
            self.db.record_log("b", "x.bbl", new, "x.bbl", {"batch": "b", "place": "park"})
        self.assertEqual((self.db.exists(new), self.db.batch_clips("b"), self.db.c.in_transaction), (False, {}, False))
        self.db.c.execute("DROP TRIGGER stuck")
        self.db.record_log("b", "x.bbl", new, "x.bbl", {"batch": "b", "place": "park"})
        self.assertEqual((self.db.load(new)["place"], self.db.load(new)["blackbox"]), ("park", ["x.bbl"]))

class ArrivalTest(unittest.TestCase):
    """#127, step 4: the session a batch joins, from its date and what its sidecar says, and what the session takes
    from it."""
    D = "2026-10-04"
    ID = r"^2026-10-04-s[0-9a-f]{10}$"
    UNSORTED = {"session": "2026-10-04-unsorted", "place": None}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Db(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.tmp.cleanup()

    def made(self, key, place=None):
        self.db.ensure_session(key)
        if place:
            self.db.describe(key, place=place)
        return key

    def test_a_place_makes_a_key_of_the_date_and_an_id(self):
        a = self.db.arrival(self.D, place="park")
        self.assertRegex(a["session"], self.ID)
        self.assertEqual(a["place"], "park")
        self.assertTrue(dbmod.id_keyed(a["session"]))
        self.assertFalse(dbmod.id_keyed("2026-10-04-park") or dbmod.id_keyed("2026-10-04") or dbmod.id_keyed("2026-10-04-s12345"))
        # the same day and place is the same key before any session is there: a batch of logs, then one of clips
        self.assertEqual(self.db.arrival(self.D, place=" Park ")["session"], a["session"])
        self.assertNotEqual(self.db.arrival("2026-10-05", place="park")["session"][11:], a["session"][11:])   # the id says nothing of the place: another day's is another
        self.assertNotEqual(self.db.arrival(self.D, place="field")["session"], a["session"])
        self.assertEqual((self.db.sessions(), self.db.places()), ([], []))                # asking makes nothing

    def test_a_batch_joins_the_days_session_at_its_place(self):
        self.made("2026-10-04-morning", "park")
        self.made("2026-10-05-other", "park")
        self.assertEqual(self.db.arrival(self.D, place="park"), {"session": "2026-10-04-morning", "place": "park"})
        self.assertEqual(self.db.arrival(self.D, place="PARK"), {"session": "2026-10-04-morning", "place": "park"})   # the place as the pilot spells it
        self.assertRegex(self.db.arrival("2026-10-06", place="park")["session"], r"^2026-10-06-s[0-9a-f]{10}$")       # another day's is not it
        self.assertRegex(self.db.arrival(self.D, place="field")["session"], self.ID)                                # nor another place's
        self.db.delete_place("park")                                    # off the list, its sessions keep the word: still the day's session there
        self.assertEqual(self.db.arrival(self.D, place="PARK"), {"session": "2026-10-04-morning", "place": "PARK"})

    def test_of_two_at_one_place_the_one_the_batches_made(self):
        """The pilot split the day's session at the park in two: the next batch goes where the batches went."""
        own = self.db.arrival(self.D, place="park")["session"]
        self.made("2026-10-04-a-split", "park")
        self.assertEqual(self.db.arrival(self.D, place="park")["session"], "2026-10-04-a-split")    # the only one there
        self.made(own, "park")
        self.assertEqual(self.db.arrival(self.D, place="park")["session"], own)
        self.made("2026-10-04-b-split", "park")
        self.db.describe(own, place="field")                                                         # re-placed: the first of the rest
        self.assertEqual(self.db.arrival(self.D, place="park")["session"], "2026-10-04-a-split")

    def test_a_session_keyed_by_the_places_name_is_joined(self):
        """One made by a batch that said only a name (the laptop's script, an older app), with no place set on it."""
        self.made("2026-10-04-Sports-Hall")
        self.assertEqual(self.db.arrival(self.D, place="sports hall"), {"session": "2026-10-04-Sports-Hall", "place": "sports hall"})
        self.assertRegex(self.db.arrival("2026-10-05", place="sports hall")["session"], r"^2026-10-05-s[0-9a-f]{10}$")
        self.made("2026-10-06-sports-hall", "field")                    # one by that name the pilot placed elsewhere is not it
        self.assertRegex(self.db.arrival("2026-10-06", place="sports hall")["session"], r"^2026-10-06-s[0-9a-f]{10}$")

    def test_a_name_alone_keeps_the_key_it_made_before(self):
        self.assertEqual(self.db.arrival(self.D, name="Test Flight"), {"session": "2026-10-04-Test-Flight", "place": None})
        for nothing in (None, "", "  ", "---", 7):
            self.assertEqual(self.db.arrival(self.D, name=nothing), self.UNSORTED, nothing)
        self.assertEqual(self.db.places(), [])                                             # a name makes no place
        # the name of one of the places, as ingest cleans it and in any case: that place
        self.db.set_place("sports hall")
        self.assertEqual(self.db.arrival(self.D, name="Sports-Hall"), {"session": "2026-10-04-Sports-Hall", "place": "sports hall"})
        # and the session of that day at that place, when a batch that said its place made one
        key = self.made(self.db.arrival(self.D, place="sports hall")["session"], "sports hall")
        self.assertEqual(self.db.arrival(self.D, name="sports-hall"), {"session": key, "place": "sports hall"})
        self.assertEqual(self.db.arrival(self.D, name="Test Flight")["session"], "2026-10-04-Test-Flight")

    def test_what_is_no_name_for_a_place_is_not_one(self):
        """The sidecar is the device's: a place that could not be a chip is not taken, and nothing is raised."""
        for bad in (None, "", "  ", "a,b", "x" * 41, "two\nlines", "tab\there", 7, ["park"], {"name": "park"}, "half \ud83d"):   # the last: text no file or database can hold
            self.assertEqual(self.db.arrival(self.D, place=bad), self.UNSORTED, bad)
            self.assertEqual(self.db.arrival(self.D, place=bad, name="park"), {"session": "2026-10-04-park", "place": None}, bad)
        self.assertRegex(self.db.arrival(self.D, place="x" * 40)["session"], self.ID)

    def test_a_session_takes_what_its_batch_says(self):
        key = self.made("2026-10-04-s0123456789")
        self.db.arrive(key, place="park", tags=["race-practice", "with-friends"], note="windy")
        s = self.db.load(key)
        self.assertEqual((s["place"], s["tags"], s["note"]), ("park", ["race-practice", "with-friends"], "windy"))
        self.assertEqual([p["name"] for p in self.db.places()], ["park"])                 # a place from now on
        # the next batch: the pilot's place stays, the tags join, the note is added once
        self.db.describe(key, place="field")
        for _ in range(2):                                                                 # a retry says it again
            self.db.arrive(key, place="park", tags=["with-friends", "gear-test"], note="second pack")
        s = self.db.load(key)
        self.assertEqual((s["place"], s["tags"], s["note"]), ("field", ["race-practice", "with-friends", "gear-test"], "windy\nsecond pack"))
        self.db.arrive(key, note="windy")                                                  # said already
        self.db.arrive(key)                                                                # nothing said
        self.assertEqual(self.db.load(key)["note"], "windy\nsecond pack")

    def test_what_a_batch_says_badly_is_left_out(self):
        key = self.made("2026-10-04-s0123456789")
        self.db.arrive(key, place="a,b", tags=["ok", "a,b", 7, "", "x" * 41, None, "ok"], note=7)
        s = self.db.load(key)
        self.assertEqual((s["place"], s["tags"], s["note"]), (None, ["ok"], ""))
        self.db.arrive(key, tags="race-practice", note="n" * 5000)                         # not a list; a note without end
        s = self.db.load(key)
        self.assertEqual((s["tags"], len(s["note"])), (["ok"], dbmod.NOTE_MAX))
        self.db.arrive(key, tags=[f"t{i}" for i in range(60)])
        self.assertEqual(len(self.db.load(key)["tags"]), dbmod.TAGS_MAX)                  # a session's tags are a row of chips, not a log
        other = self.made("2026-10-04-s9876543210")
        self.db.arrive(other, place="half \ud83d", tags=["fine", "half \ud83d"], note="half \ud83d")   # half a character, as JSON may carry one
        s = self.db.load(other)
        self.assertEqual((s["place"], s["tags"], s["note"]), (None, ["fine"], ""))
        with self.assertRaises(ValueError):
            self.db.describe(other, place="half \ud83d")                                 # the pilot's own word is refused, not half kept

    def test_a_place_joins_no_session_that_only_looks_like_it(self):
        """The session named after the place, by its whole name: not the day's unsorted one, not one that shares what
        is left of a name in another script, not the one the sidecar's other name would make."""
        for other in ("unsorted", "2", "gear-test"):
            self.made(f"2026-10-04-{other}")
        for said in ({"place": "park"}, {"place": "Парк", "name": "Парк"}, {"place": "Парк 2", "name": "Парк 2"}, {"place": "park", "name": "gear test"}):
            self.assertRegex(self.db.arrival(self.D, **said)["session"], self.ID, said)
        self.assertNotEqual(self.db.arrival(self.D, place="Парк")["session"], self.db.arrival(self.D, place="Парк 2")["session"])

    def test_a_session_put_at_another_place_is_not_joined_from_the_old_one(self):
        """Rudi, on the review: a session moved from the park to the field is no rule for the next batch. One that
        says the park makes a session at the park, and the park is a place again if it was gone."""
        first = self.made(self.db.arrival(self.D, place="park")["session"], "park")
        self.db.describe(first, place="field")
        self.assertEqual(self.db.arrival(self.D, place="field")["session"], first)
        for gone in (False, True):
            if gone:
                self.db.delete_place("park")
            second = self.db.arrival(self.D, place="park")["session"]
            self.assertRegex(second, self.ID)
            self.assertNotEqual(second, first)
            self.assertEqual(self.db.arrival(self.D, place="Park")["session"], second)     # the same for every batch of it
        self.made(second)
        self.db.arrive(second, place="park")
        self.assertEqual((self.db.load(first)["place"], self.db.load(second)["place"]), ("field", "park"))
        self.assertIn("park", [p["name"] for p in self.db.places()])
        self.assertEqual(self.db.arrival(self.D, place="park")["session"], second)
        self.db.describe(second, place="home")                                             # and that one moved too
        third = self.db.arrival(self.D, place="park")["session"]
        self.assertRegex(third, self.ID)
        self.assertNotIn(third, (first, second))
        self.made("2026-10-05-park", "field")                                              # a batch that says it by name alone likewise
        self.assertRegex(self.db.arrival("2026-10-05", name="park")["session"], r"^2026-10-05-s[0-9a-f]{10}$")

    def test_the_pilots_own_note_is_never_cut(self):
        key = self.made("2026-10-04-s0123456789")
        own = "x" * (dbmod.NOTE_MAX + 500) + " THE END"
        self.db.set_note(key, own)
        self.db.arrive(key, note="windy")
        self.assertEqual(self.db.load(key)["note"], own)                                   # no room for more: the batch's is what gives way
        self.db.set_note(key, "y" * (dbmod.NOTE_MAX - 4))
        self.db.arrive(key, note="windy")
        self.assertEqual(self.db.load(key)["note"], "y" * (dbmod.NOTE_MAX - 4) + "\nwin")
        self.db.describe(key, tags=[f"t{i}" for i in range(dbmod.TAGS_MAX + 5)])
        self.db.arrive(key, tags=["a", "b", "c", "d", "e", "f", "g"])
        self.assertEqual(self.db.load(key)["tags"], [f"t{i}" for i in range(dbmod.TAGS_MAX + 5)])

    def test_a_tag_in_another_case_is_the_same_tag(self):
        key = self.made("2026-10-04-s0123456789")
        self.db.arrive(key, tags=["race", "Race"])
        self.db.arrive(key, tags=["RACE", "gear"])
        self.assertEqual(self.db.load(key)["tags"], ["race", "gear"])

    def batch(self, name, session, device="phone", **said):
        self.db.set_batch(name, device=device, session=session)
        self.db.arrive(session, batch=name, **said)
        s = self.db.load(session)
        return s["place"], s["tags"], s["note"]

    def test_a_batch_says_its_words_once(self):
        """Its words are taken with its first file: what the pilot changed since stays, whatever comes after."""
        key = self.made("2026-10-04-s0123456789")
        words = {"place": "park", "tags": ["race", "test"], "note": "windy"}
        self.assertEqual(self.batch("b1", key, **words), ("park", ["race", "test"], "windy"))
        self.db.describe(key, place=None, tags=["race"])
        self.db.set_note(key, "very windy")
        self.assertEqual(self.batch("b1", key, **words), (None, ["race"], "very windy"))
        self.assertEqual(self.batch("b2", key, **words), (None, ["race"], "very windy"))     # nor does the next batch that says the same
        self.assertEqual(self.batch("b3", key, device="other", **words), (None, ["race", "test"], "very windy\nwindy"))     # another device's tags and note are its own; the place was said here, and taken off

    def test_a_batch_no_device_handed_in_says_its_words_once_too(self):
        key = self.made("2026-10-04-s0123456789")
        self.batch("b1", key, device=None, tags=["race"], note="windy")
        self.db.describe(key, tags=[])
        self.db.set_note(key, "")
        self.assertEqual(self.batch("b1", key, device=None, tags=["race"], note="windy")[1:], ([], ""))

    def test_a_batch_whose_session_is_not_there_yet_says_it_when_it_is(self):
        self.db.set_batch("b1")
        self.db.arrive("2026-10-04-s0123456789", place="park", batch="b1")
        self.made("2026-10-04-s0123456789")
        self.assertEqual(self.batch("b1", "2026-10-04-s0123456789", place="park")[0], "park")

    def test_the_phones_latest_word_replaces_what_it_said_before(self):
        """The phone says the day's tags and note whole with every batch: what it changed since its last one is
        changed here, what it never said, or the pilot changed here, is not touched."""
        key = self.made("2026-10-04-s0123456789")
        self.db.describe(key, tags=["mine"])
        self.db.set_note(key, "from the player")
        self.batch("b1", key, tags=["race", "mine"], note="windy")
        self.assertEqual(self.batch("b2", key, tags=["race", "mine"], note="windy, new props")[1:], (["mine", "race"], "from the player\nwindy, new props"))
        self.assertEqual(self.batch("b3", key, tags=["gear"], note="windy, new props\nthen calm")[1:],
                         (["mine", "gear"], "from the player\nwindy, new props\nthen calm"))        # race was the phone's, mine is not
        self.db.set_note(key, "from the player\nwindy, NEW props\nthen calm")               # put right here
        self.assertEqual(self.batch("b4", key, tags=["gear"], note="windy, new props\nthen calm\nand rain")[2],
                         "from the player\nwindy, NEW props\nthen calm\nand rain")            # only what is new
        self.assertEqual(self.batch("b2x", key, tags=["race"], note="windy")[1:], (["mine", "gear"], "from the player\nwindy, NEW props\nthen calm\nand rain"))   # a batch from before the last word, taken late

    def test_a_note_the_phone_took_back_goes(self):
        key = self.made("2026-10-04-s0123456789")
        self.batch("b1", key, tags=["race"], note="windy")
        self.assertEqual(self.batch("b2", key)[1:], ([], ""))
        self.db.set_note(key, "a\nb")
        self.batch("b3", key, note="windy")
        self.assertEqual(self.batch("b4", key)[2], "a\nb")

    def test_what_was_put_right_in_one_batch_is_not_taken_for_the_day(self):
        """The app says a batch's own words, and the day's beside them where they differ (`day_tags`, `day_note`): the
        next batch of that day, with the day's words as they were, undoes nothing."""
        key = self.made("2026-10-04-s0123456789")
        day = {"tags": ["race"], "note": "windy"}
        self.assertEqual(self.batch("b1", key, tags=["race", "mine"], note="crash on lap 3", day=day)[1:], (["race", "mine"], "crash on lap 3"))
        self.assertEqual(self.batch("b2", key, **day)[1:], (["race", "mine"], "crash on lap 3"))
        self.assertEqual(self.batch("b3", key, tags=["race"], note="windy\nnew props")[1:], (["race", "mine"], "crash on lap 3\nnew props"))
        key = self.made("2026-10-04-s1111111111")
        self.batch("c1", key, **day)
        self.assertEqual(self.batch("c2", key, tags=[], note="calm", day=day)[1:], ([], "calm"))       # put right on the phone: the latest word
        self.assertEqual(self.batch("c3", key, **day)[1:], ([], "calm"))
        self.assertEqual(self.batch("c4", key, tags=["race", "gear"], note="windy", day={"tags": ["race"], "note": "windy"})[1:], (["gear"], "calm"))
        self.assertEqual(self.batch("c5", key, tags=["race"], note="windy", day={"tags": [], "note": "windy"})[1:], (["gear", "race"], "calm"))   # off for the day, kept in this batch: this one's own

    def test_only_what_the_device_put_there_is_its_to_take(self):
        key = self.made("2026-10-04-s0123456789")
        self.db.set_note(key, "windy")                                                      # the pilot's, and the device says the same
        self.batch("b1", key, note="windy")
        self.assertEqual(self.batch("b2", key)[2], "windy")
        key = self.made("2026-10-04-s1111111111")
        self.batch("c1", key, device="a", note="windy")
        self.batch("c2", key, device="b", note="windy")
        self.assertEqual(self.batch("c3", key, device="b")[2], "windy")
        self.assertEqual(self.batch("c4", key, device="a", note="calm")[2], "calm")

    def test_new_lines_beside_the_pilots_own_do_not_make_it_the_devices(self):
        """The pilot's line and the device's new one read together as all the device says: only the one is its."""
        key = self.made("2026-10-04-s0123456789")
        self.db.set_note(key, "windy")
        self.batch("b1", key, note="windy")
        self.assertEqual(self.batch("b2", key, note="windy\ncold")[2], "windy\ncold")
        self.assertIn("windy", self.batch("b3", key)[2].split("\n"))

    def test_what_one_batch_kept_when_the_day_dropped_it_stays(self):
        key = self.made("2026-10-04-s0123456789")
        kept, day = {"tags": ["race"], "note": "windy"}, {"tags": [], "note": ""}
        self.batch("b1", key, **kept)
        self.assertEqual(self.batch("b2", key, **kept, day=day)[1:], (["race"], "windy"))
        self.assertEqual(self.batch("b3", key)[1:], (["race"], "windy"))
        self.assertEqual(self.batch("b4", key, note="calm")[1:], (["race"], "windy\ncalm"))

    def test_a_note_cut_to_fit_is_still_the_devices(self):
        key = self.made("2026-10-04-s0123456789")
        own = "x" * (dbmod.NOTE_MAX - 6)
        self.db.set_note(key, own)
        self.assertEqual(self.batch("b1", key, note="windy day")[2], own + "\nwindy")
        self.batch("b2", key, note="windy day")
        self.assertEqual(self.batch("b3", key, note="calm")[2], own + "\ncalm")
        self.db.set_note(key, "calm\n" + "y" * (dbmod.NOTE_MAX + 50))                       # the pilot wrote on, past the cap
        self.assertEqual(self.batch("b4", key, note="sun")[2], "sun\n" + "y" * (dbmod.NOTE_MAX + 50))

    def test_new_lines_that_do_not_fit_are_left_out(self):
        key = self.made("2026-10-04-s0123456789")
        self.batch("b1", key, note="windy")
        own = "x" * (dbmod.NOTE_MAX - 5)
        self.db.set_note(key, own)
        self.assertEqual(self.batch("b2", key, note="new props\nwindy")[2], own)

    def test_a_word_of_another_day_replaces_nothing(self):
        """A batch collected the day after and dated back says that day's words, or none: it adds, it takes nothing."""
        key = self.made("2026-10-04-s0123456789")
        self.batch("b1", key, tags=["race"], note="windy", made="2026-10-04")
        self.assertEqual(self.batch("b2", key, made="2026-10-05")[1:], (["race"], "windy"))
        self.assertEqual(self.batch("b3", key, tags=["gear"], note="late", made="2026-10-05")[1:], (["race", "gear"], "windy\nlate"))

    def test_a_batch_says_its_place_before_its_session_is_there(self):
        self.db.set_batch("b1", status="running")
        key = self.db.file_batch("b1", self.db.arrival(self.D, place="park")["session"], place="park")
        b = self.db.batch("b1")
        self.assertEqual((b["session"], b.get("place")), (key, "park"))
        self.made(key)                                                                       # there, and at no place: the pilot's word
        self.assertNotIn("place", self.db.batches()[0])
        self.db.describe(key, place="field")
        self.assertEqual(self.db.batch("b1")["place"], "field")
        self.assertNotIn("said", self.db.batch("b1"))

    def test_arriving_makes_no_session(self):
        self.db.arrive("2026-10-04-s0123456789", place="park", tags=["x"], note="n")
        self.assertEqual((self.db.sessions(), self.db.places()), ([], []))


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

    def test_what_both_said_is_no_devices_to_take_back(self):
        """One of the two copies was the pilot's: a device's next word at the place takes neither."""
        for device_in, n in (("a", 0), ("b", 1)):
            a, b = f"2026-10-1{n}-a", f"2026-10-1{n}-b"
            self.session_with_clip(a, f"2026-10-1{n}_001.mp4")
            self.session_with_clip(b, f"2026-10-1{n}_002.mp4")
            db, dev, own = sessions.store(), *((a, b) if device_in == "a" else (b, a))
            says = {"made": "2026-10-10"}
            for batch in (f"b{n}1", f"b{n}2"):
                db.set_batch(batch, device="phone")
            db.file_batch(f"b{n}1", dev)
            db.arrive(dev, batch=f"b{n}1", tags=["Race", "gear"], note="windy", **says)
            db.describe(own, tags=["race"])
            db.set_note(own, "windy")
            edits.merge_sessions(a, b)
            db.file_batch(f"b{n}2", b)
            db.arrive(b, batch=f"b{n}2", **says)
            s = db.load(b)
            self.assertEqual(([t.casefold() for t in s["tags"]], s["note"]), (["race"] * 2, "windy"), device_in)    # each its own spelling; gear was the device's alone

    def test_a_note_both_have_is_there_once(self):
        """Two batches of one day said the same of two places: merged, it is not said twice."""
        a, b, c = "2026-10-14-a", "2026-10-14-b", "2026-10-14-c"
        for i, (s, note) in enumerate(((a, "windy"), (b, "windy"), (c, "windy, cold"))):
            self.session_with_clip(s, f"2026-10-14_00{i + 1}.mp4")
            sessions.store().set_note(s, note)
        self.assertEqual(edits.merge_sessions(a, b)["note"], "windy")
        self.assertEqual(edits.merge_sessions(c, b)["note"], "windy\nwindy, cold")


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
