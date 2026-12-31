"""tests/match_replay.py, the matcher's replay, on a made-up tape: what automatch reads (sessions, arm indexes, OSD
readings) recorded from a server that only pretends, then replayed through the real automatch. No video, no log,
no server."""
import contextlib
import copy
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from acroscope.match import pairing
from acroscope.sources import blackbox, osd
from acroscope.store import sessions

try:
    from tests import match_replay as mr
except ImportError:                      # run from inside tests/
    import match_replay as mr

REPO = Path(__file__).resolve().parent.parent
A, B = "2026-10-04-motor-jitter-testing", "2026-10-05-motor-jitter-again"
LOG = "BTFL_BLACKBOX_LOG_QUAD_20261005_180000_FC.bbl"
LAYOUT = "two-timers"                    # no such profile: the replay needs neither the profiles nor a font


def rows(runs: list[tuple], duration: float, fps: float = 2.0) -> list[dict]:
    """What the reader gives for a clip with an arm timer and a total: `runs` = [(video start, seconds, total before)]."""
    out = []
    for k in range(int(duration * fps) + 1):
        t, top, bottom = k / fps, None, None
        for start, length, total in runs:
            if start <= t <= start + length:
                top, bottom = int(t - start), total + int(t - start)
        out.append({"t": t, "top": top, "bottom": bottom, "conf": 1.0})
    return out


def arms(*cycles: list[tuple]) -> list[dict]:
    """A log's arms as its index lists them: each power cycle a list of (uptime start, seconds)."""
    out = []
    for cycle in cycles:
        for up, length in cycle:
            out.append({"index": len(out) + 1, "frames": 100, "length": length, "uptime_start": up, "uptime_end": up + length,
                        "vbat_start": 4.2, "vbat_end": 3.9, "motors_spun": True, "truncated": False, "complete": True})
    return out


def clip(file: str, name: str, duration: float = 120.0, **more) -> dict:
    return {"file": file, "name": name, "duration": duration, "codec": "h264", "note": "", **more}


# one clip of three arms: the video runs 2 s behind the quad's uptime, a run reads 0.3 s short of its arm
ARMS = arms([(12.0, 20.8), (42.0, 30.8), (82.0, 12.8)])
RUNS = [(10.0, 20, 0), (40.0, 30, 20), (80.0, 12, 50)]


class Made(unittest.TestCase):
    """A tape in a scratch folder."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tape = mr.Tape(Path(self.tmp.name) / "tape")
        self.tape.put_layouts({LAYOUT: {"cumulative": False}})
        self.tape.put_meta({"osd_version": osd.OSD_VERSION})

    def session(self, name=A, clips=(("c1.mp4", "2026-10-04_001", RUNS),), logs=(LOG,), matches=()):
        self.tape.put_session({"session": name, "date": name[:10], "videos": [clip(f, n) for f, n, _ in clips],
                               "blackbox": list(logs), "matches": [dict(m) for m in matches]})
        for f, _, runs in clips:
            if runs is not None:
                self.tape.put_reading(name, f, 120.0, {"layout": LAYOUT, "rows": rows(runs, 120.0)})

    def log(self, name=LOG, the_arms=ARMS, v=blackbox.INDEX_VERSION):
        self.tape.put_log({"v": v, "file": name, "stem": name[:-4], "date": None, "arms": the_arms, "boots": []})

    def got(self, result, session=A, file="c1.mp4"):
        return {m["arm"]: m["offset"] for m in result["sessions"][session]["clips"][file]["matches"]}


class ReplayTest(Made):
    def test_a_session_is_matched_by_the_real_automatch(self):
        self.session()
        self.log()
        got = self.got(mr.replay(self.tape))
        self.assertEqual(sorted(got), [1, 2, 3])
        for arm, at in zip((1, 2, 3), (10.25, 40.25, 80.25)):
            self.assertAlmostEqual(got[arm], at, delta=0.6)

    def test_the_real_store_is_as_it_was_afterwards(self):
        self.session()
        self.log()
        before = (sessions._store, blackbox.index_bbl, osd.read_timers, osd.read_stats, osd._layout, sessions.clip_path)
        mr.replay(self.tape)
        self.assertEqual(before, (sessions._store, blackbox.index_bbl, osd.read_timers, osd.read_stats, osd._layout, sessions.clip_path))

    def test_it_refuses_a_store_that_is_not_its_own(self):
        self.session()
        self.log()
        ran = []
        with mock.patch.object(sessions, "store", lambda: object()), mock.patch.object(pairing, "flown_arms", lambda idx: ran.append(1) or []):
            with self.assertRaises(RuntimeError):
                mr.replay(self.tape)
        self.assertEqual(ran, [])

    def test_inside_the_replay_there_is_no_server(self):
        """A machine whose CLI is a server's client replays like any other: the matcher sees a local store."""
        self.session()
        self.log()
        seen, real = [], pairing.flown_arms
        with mock.patch.object(sessions, "SERVER_URL", "http://127.0.0.1:9"), \
                mock.patch.object(pairing, "flown_arms", lambda idx: (seen.append(sessions.remote()), real(idx))[1]):
            got = self.got(mr.replay(self.tape))
            self.assertTrue(sessions.remote())
        self.assertEqual(sorted(got), [1, 2, 3])
        self.assertTrue(seen)
        self.assertFalse(any(seen))

    def test_it_starts_without_the_stored_matches(self):
        """The tape's matches are what to compare with, not where the replay begins: one that automatch wrote at
        the wrong place and one set by hand at an odd one both come out where the readings put them."""
        self.session(matches=[{"video": "c1.mp4", "bbl": LOG, "arm": 2, "offset": 99.0, "note": "osd automatch: timer run 30.5 s vs log 30.8 s"},
                              {"video": "c1.mp4", "bbl": LOG, "arm": 3, "offset": 77.0, "note": "by hand"}])
        self.log()
        got = self.got(mr.replay(self.tape))
        self.assertAlmostEqual(got[2], 40.25, delta=0.6)
        self.assertAlmostEqual(got[3], 80.25, delta=0.6)

    def test_keep_hand_begins_with_the_matches_set_by_hand(self):
        self.session(matches=[{"video": "c1.mp4", "bbl": LOG, "arm": 2, "offset": 99.0, "note": "osd automatch: timer run 30.5 s vs log 30.8 s"},
                              {"video": "c1.mp4", "bbl": LOG, "arm": 3, "offset": 77.0, "note": "by hand"}])
        self.log()
        got = self.got(mr.replay(self.tape, keep_hand=True))
        self.assertEqual(got[3], 77.0)                           # a match that is there is kept, as automatch keeps it
        self.assertAlmostEqual(got[2], 40.25, delta=0.6)         # automatch's own is made again

    def test_a_match_to_a_log_that_was_taken_out_attaches_nothing(self):
        """The scratch session holds the logs the stored one holds, whatever its matches name."""
        out = "BTFL_BLACKBOX_LOG_QUAD_20261001_090000_FC.bbl"
        self.session(matches=[{"video": "c1.mp4", "bbl": out, "arm": 1, "offset": 5.0, "note": "by hand"}])
        self.log()
        r = mr.replay(self.tape, keep_hand=True)
        self.assertEqual(r["missing_logs"], [])
        self.assertEqual(sorted(m["arm"] for m in r["sessions"][A]["clips"]["c1.mp4"]["matches"] if m["bbl"] == LOG), [1, 2, 3])

    def test_the_stats_reader_is_never_asked(self):
        """A log that ended with the flash full sends automatch to the STATS screens: on the tape there are none."""
        self.session()
        self.log(the_arms=ARMS[:2] + [{**ARMS[2], "truncated": True}])
        asked = []
        with mock.patch.object(osd, "read_stats", lambda *a: asked.append(a) or []):
            got = self.got(mr.replay(self.tape))
        self.assertEqual(asked, [])
        self.assertEqual(sorted(got), [1, 2, 3])

    def test_the_boots_are_the_checkouts_not_the_tapes(self):
        """An index on the tape carries the boots of the code that decoded it; the replay hands the matcher the
        ones `blackbox.boots` of this checkout makes of the arms, so a change to it shows."""
        self.session()
        self.log()                                               # its "boots" on the tape: []
        seen, real = [], pairing.flown_arms
        with mock.patch.object(pairing, "flown_arms", lambda idx: (seen.append(idx["boots"]), real(idx))[1]):
            mr.replay(self.tape)
        self.assertTrue(seen)
        for b in seen:
            self.assertEqual(b, blackbox.boots(ARMS))

    def test_a_clip_without_a_reading_is_an_error_of_its_own(self):
        self.session(clips=(("c1.mp4", "2026-10-04_001", RUNS), ("c2.mp4", "2026-10-04_002", None)))
        self.log()
        r = mr.replay(self.tape)
        self.assertEqual(sorted(self.got(r)), [1, 2, 3])
        c2 = r["sessions"][A]["clips"]["c2.mp4"]
        self.assertEqual(c2["matches"], [])
        self.assertIn("no reading on the tape", c2["error"])

    def test_a_log_that_is_not_on_the_tape_is_named(self):
        """An attached log automatch cannot open fails the clip, on the server too: the replay says which it was."""
        gone = "BTFL_BLACKBOX_LOG_QUAD_20261004_090000_FC.bbl"
        self.session(logs=(gone, LOG))
        self.log()
        r = mr.replay(self.tape)
        self.assertEqual(r["missing_logs"], [gone])
        self.assertIn(gone, r["sessions"][A]["clips"]["c1.mp4"]["error"])
        self.session()
        self.assertEqual(mr.replay(self.tape)["missing_logs"], [])

    def test_a_tape_of_another_reader_or_decoder_says_so(self):
        self.session()
        self.log()
        self.assertEqual(mr.replay(self.tape)["stale"], [])
        self.tape.put_meta({"osd_version": osd.OSD_VERSION - 1})
        stale = mr.replay(self.tape)["stale"]
        self.assertEqual(len(stale), 1)
        self.assertIn(f"reader version {osd.OSD_VERSION - 1}", stale[0])
        self.tape.put_meta({"osd_version": osd.OSD_VERSION})
        self.log(v=blackbox.INDEX_VERSION - 1)
        stale = mr.replay(self.tape)["stale"]
        self.assertEqual(len(stale), 1)
        self.assertIn("1 logs were indexed by another decoder version", stale[0])

    def test_a_tape_made_by_hand_claims_no_version(self):
        self.session()
        self.log()
        (self.tape.root / "tape.json").unlink()
        self.assertEqual(mr.replay(self.tape)["stale"], [])

    def test_a_name_that_is_a_path_builds_none(self):
        for bad in ("../x", "a/b", "..", "", "a\\b"):
            with self.assertRaises(ValueError):
                self.tape.put_reading(bad, "c1.mp4", 1.0, {})
            with self.assertRaises(ValueError):
                self.tape.put_reading(A, bad, 1.0, {})
            with self.assertRaises(ValueError):
                self.tape.put_log({"file": bad})
            with self.assertRaises(ValueError):
                self.tape.put_session({"session": bad})
        self.assertEqual(sorted(p.name for p in self.tape.root.parent.iterdir()), ["tape"])

    def test_a_layout_the_tape_does_not_know_is_the_clips_error(self):
        self.session()
        self.log()
        self.tape.put_layouts({})
        c1 = mr.replay(self.tape)["sessions"][A]["clips"]["c1.mp4"]
        self.assertEqual(c1["matches"], [])
        self.assertIn(LAYOUT, c1["error"])

    def test_sessions_that_ended_with_a_full_flash_are_named(self):
        """The STATS screens are not on the tape, so the rule that reads the flash filling up does not run."""
        self.session()
        self.log(the_arms=ARMS[:2] + [{**ARMS[2], "truncated": True}])
        self.assertEqual(mr.replay(self.tape)["without_stats"], [A])
        self.log()
        self.assertEqual(mr.replay(self.tape)["without_stats"], [])


class TwoSessionsTest(Made):
    """One log over two days. The later day's two runs fit the first day's arms 1 and 2 a little better than their
    own, 4 and 5: only the first day's matches, made before, leave it the right ones."""

    def setUp(self):
        super().setUp()
        self.log(the_arms=arms([(12.0, 20.8), (42.0, 30.8), (82.0, 12.8)], [(12.0, 21.3), (42.0, 31.3)]))
        self.first = [{"video": "a1.mp4", "bbl": LOG, "arm": n, "offset": at, "note": "by hand"} for n, at in ((1, 10.0), (2, 40.0), (3, 80.0))]
        self.session(A, clips=(("a1.mp4", "2026-10-04_001", RUNS),), matches=self.first)
        self.session(B, clips=(("b1.mp4", "2026-10-05_001", RUNS[:2]),))

    def test_sessions_go_in_the_order_of_their_days(self):
        r = mr.replay(self.tape)
        self.assertEqual(sorted(self.got(r, A, "a1.mp4")), [1, 2, 3])
        self.assertEqual(sorted(self.got(r, B, "b1.mp4")), [4, 5])

    def test_one_session_alone_is_replayed_among_the_others_as_stored(self):
        r = mr.replay(self.tape, only=[B])
        self.assertEqual(list(r["sessions"]), [B])
        self.assertEqual(sorted(self.got(r, B, "b1.mp4")), [4, 5])


class StoredAndDiffTest(Made):
    NOTES = {1: "osd automatch: timer run 20.5 s vs log 20.8 s, total before 0 vs 0.0 (39 readings)",
             2: "derived from the boot's fit (video = 0.99700 x uptime + -2.00, 3 arms read), the arm's timer was not read",
             3: "derived from arm 1 via uptime (boot 1-3)", 4: ""}

    def stored(self):
        self.session(matches=[{"video": "c1.mp4", "bbl": LOG, "arm": n, "offset": 10.0 * n, "note": note} for n, note in self.NOTES.items()])
        return mr.stored(self.tape)

    def test_the_stored_result_lists_the_clips_automatch_goes_through(self):
        self.tape.put_session({"session": A, "date": A[:10], "blackbox": [LOG], "matches": [],
                               "videos": [clip("c1.mp4", "2026-10-04_001"), clip("c2.mp4", "2026-10-04_002", duration=None)]})
        self.assertEqual(mr.stored(self.tape)["sessions"][A]["clips"], {"c1.mp4": {"name": "2026-10-04_001", "matches": []}})

    def test_the_stored_matches_say_which_were_set_by_hand(self):
        ms = self.stored()["sessions"][A]["clips"]["c1.mp4"]["matches"]
        self.assertEqual({m["arm"]: m["hand"] for m in ms}, {1: False, 2: False, 3: True, 4: True})
        self.assertEqual({m["arm"]: m["offset"] for m in ms}, {1: 10.0, 2: 20.0, 3: 30.0, 4: 40.0})

    def result(self, **clips):
        return {"sessions": {A: {"clips": {f: {"name": f[:-4], "matches": [{"bbl": LOG, "arm": a, "offset": o} for a, o in ms]}
                                           for f, ms in clips.items()}}}}

    def test_a_diff_names_what_came_went_and_moved(self):
        was = self.result(**{"c1.mp4": [(1, 10.0), (2, 40.0), (3, 80.0)], "c2.mp4": [(4, 5.0)], "c3.mp4": [(5, 7.0)]})
        now = self.result(**{"c1.mp4": [(1, 10.2), (2, 45.0), (6, 90.0)], "c2.mp4": [(4, 5.0)], "c4.mp4": [(7, 1.0)]})
        d = mr.diff(was, now, tol=0.3)
        self.assertEqual((d["clips"], d["same"]), (4, 1))
        by = {c["clip"]: c for c in d["changed"]}
        self.assertEqual(sorted(by), ["c1.mp4", "c3.mp4", "c4.mp4"])
        self.assertEqual(by["c1.mp4"]["moved"], [{"bbl": LOG, "arm": 2, "was": 40.0, "now": 45.0}])
        self.assertEqual(by["c1.mp4"]["lost"], [{"bbl": LOG, "arm": 3, "was": 80.0}])
        self.assertEqual(by["c1.mp4"]["gained"], [{"bbl": LOG, "arm": 6, "now": 90.0}])
        self.assertEqual(by["c3.mp4"]["lost"], [{"bbl": LOG, "arm": 5, "was": 7.0}])
        self.assertEqual(by["c4.mp4"]["gained"], [{"bbl": LOG, "arm": 7, "now": 1.0}])
        self.assertEqual(d["matches"], {"same": 2, "moved": 1, "gained": 2, "lost": 2})

    def test_the_tolerance_is_the_callers(self):
        was, now = self.result(**{"c1.mp4": [(1, 10.0)]}), self.result(**{"c1.mp4": [(1, 10.2)]})
        self.assertEqual(mr.diff(was, now, tol=0.3)["changed"], [])
        self.assertEqual(len(mr.diff(was, now, tol=0.1)["changed"]), 1)

    def test_a_diff_counts_the_hand_set_matches_found_again(self):
        was = self.stored()                                       # arms 3 and 4 by hand, at 30 and 40
        now = self.result(**{"c1.mp4": [(1, 10.0), (3, 30.1), (4, 55.0)]})
        self.assertEqual(mr.diff(was, now, tol=0.3)["hand"], {"set": 2, "found": 1})

    def test_the_report_is_one_line_a_clip(self):
        was = self.result(**{"c1.mp4": [(1, 10.0), (2, 40.0), (3, 80.0)]})
        now = self.result(**{"c1.mp4": [(1, 10.0), (2, 45.0), (6, 90.0)]})
        lines = mr.report(mr.diff(was, now, tol=0.3))
        self.assertIn("1 clips: 0 the same, 1 differ", lines[0])
        line = next(l for l in lines if "c1" in l)
        self.assertIn(A, line)
        for part in ("arm 2: 40.00 -> 45.00", "+ arm 6 @ 90.00", "- arm 3 @ 80.00"):
            self.assertIn(part, line)
        self.assertNotIn("(by hand)", line)

    def test_a_lost_match_that_was_set_by_hand_says_so(self):
        was = self.stored()                                       # arms 1 and 2 are automatch's, 3 and 4 set by hand
        now = self.result(**{"c1.mp4": [(3, 30.0)]})
        line = next(l for l in mr.report(mr.diff(was, now)) if "c1" in l)
        self.assertIn("- arm 4 @ 40.00 (by hand)", line)
        self.assertEqual(line.count("(by hand)"), 1)
        self.assertIn("- arm 1 @ 10.00 ", line)


class Server:
    """A store that answers what record may ask, and fails the test for anything else."""

    def __init__(self):
        self.calls, self.failing, self.profiles = [], set(), None
        self.data = {A: {"session": A, "date": A[:10], "note": "a note that is nobody's business", "place": "a field",
                         "videos": [clip("c1.mp4", "2026-10-04_001", note="private", cuts=[[0.0, 120.0]]),
                                    clip("c2.mp4", "2026-10-04_002", duration=60.0),
                                    clip("gone.mp4", "2026-10-04_003", missing_since="2026-10-06T10:00:00+00:00"),
                                    clip("new.mp4", "2026-10-04_004", duration=None)],
                         "blackbox": [LOG], "moments": [{"id": "m01", "video": "c1.mp4", "title": "a private title"}],
                         "matches": [{"video": "c1.mp4", "bbl": LOG, "arm": 1, "offset": 10.0, "note": "by hand"}]}}
        self.index = {"v": blackbox.INDEX_VERSION, "file": LOG, "stem": LOG[:-4], "date": None, "arms": ARMS, "boots": []}

    def __getattr__(self, name):
        raise AssertionError(f"record used the store's {name}")

    def sessions(self):
        return [{"session": s} for s in sorted(self.data)]

    def load(self, session):
        return copy.deepcopy(self.data[session])

    def setting(self, key):
        assert key == "osd", key
        return self.profiles

    def cli(self, args):
        self.calls.append(list(args))
        if args[0] == "arms" and args[1] == LOG:
            return {"code": 0, "stdout": json.dumps(self.index), "stderr": ""}
        if args[0] == "osd" and (args[1], args[2]) not in self.failing:
            return {"code": 0, "stdout": json.dumps({"layout": LAYOUT, "rows": rows(RUNS, 120.0)}), "stderr": ""}
        return {"code": 1, "stdout": "", "stderr": "acroscope: it cannot be read\n"}


class RecordTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tape = mr.Tape(Path(self.tmp.name) / "tape")
        self.server = Server()
        p = mock.patch.object(osd, "layouts", lambda fresh=False: {LAYOUT: {"cumulative": False, "tpl": {}}, "another": {"cumulative": True}})
        p.start()
        self.addCleanup(p.stop)

    def record(self, **k):
        return mr.record(self.server, self.tape, log=lambda m: None, **k)

    def test_it_records_what_automatch_reads(self):
        said = self.record()
        s = self.tape.session(A)
        self.assertEqual([v["file"] for v in s["videos"]], ["c1.mp4", "c2.mp4", "gone.mp4", "new.mp4"])
        self.assertEqual(s["videos"][0]["cuts"], [[0.0, 120.0]])
        self.assertEqual(s["blackbox"], [LOG])
        self.assertEqual(s["matches"], self.server.data[A]["matches"])
        self.assertEqual(self.tape.log(LOG)["arms"], ARMS)
        self.assertEqual(self.tape.reading(A, "c1.mp4")["layout"], LAYOUT)
        self.assertEqual(len(self.tape.reading(A, "c2.mp4")["rows"]), 241)
        self.assertEqual(self.tape.layouts(), {LAYOUT: {"cumulative": False}})       # the one a reading names, and no template
        self.assertEqual((said["sessions"], said["logs"], said["readings"], said["failed"]), (1, 1, 2, []))

    def test_only_what_the_matcher_reads_is_kept(self):
        self.record()
        text = "".join(p.read_text() for p in self.tape.root.rglob("*.json"))
        for private in ("nobody's business", "a field", "private", "a private title"):
            self.assertNotIn(private, text)

    def test_it_only_asks_for_readings(self):
        self.record()
        self.assertEqual(sorted(c[0] for c in self.server.calls), ["arms", "osd", "osd"])
        self.assertTrue(all(c[-1] == "--json" for c in self.server.calls))
        self.assertEqual(sorted(c[2] for c in self.server.calls if c[0] == "osd"), ["c1.mp4", "c2.mp4"])   # never a clip that is gone or not probed
        with self.assertRaises(ValueError):
            mr._ask(self.server, "unmatch", A, "c1.mp4")
        self.assertEqual(len(self.server.calls), 3)

    def test_a_second_time_asks_only_for_what_is_new(self):
        self.record()
        self.server.calls.clear()
        self.server.data[A]["matches"].append({"video": "c1.mp4", "bbl": LOG, "arm": 2, "offset": 40.0, "note": "by hand"})
        self.server.data[A]["videos"][3]["duration"] = 30.0                          # the fourth clip is probed now
        said = self.record()
        self.assertEqual(self.server.calls, [["osd", A, "new.mp4", "--json"]])
        self.assertEqual(len(self.tape.session(A)["matches"]), 2)                    # a session is taken again every time
        self.assertEqual(said["readings"], 1)

    def test_a_clip_that_changed_is_read_again(self):
        self.record()
        self.server.calls.clear()
        self.server.data[A]["videos"][1]["duration"] = 58.5                          # compressed again
        self.record()
        self.assertEqual(self.server.calls, [["osd", A, "c2.mp4", "--json"]])

    def test_a_clip_that_left_the_session_leaves_the_tape(self):
        self.record()
        del self.server.data[A]["videos"][1]                                         # c2 moved to another session
        self.record()
        self.assertEqual(self.tape.readings(A), ["c1.mp4"])

    def test_the_tape_says_when_and_by_which_reader(self):
        self.record()
        meta = self.tape.meta()
        self.assertEqual(meta["osd_version"], osd.OSD_VERSION)
        self.assertRegex(meta["recorded"], r"^20[0-9]{2}-[0-9]{2}-[0-9]{2}T")
        self.assertEqual(mr.replay(self.tape)["stale"], [])

    def test_fresh_takes_everything_again(self):
        self.record()
        self.server.calls.clear()
        self.record(fresh=True)
        self.assertEqual(sorted(c[0] for c in self.server.calls), ["arms", "osd", "osd"])

    def test_a_clip_that_cannot_be_read_is_named_and_tried_again(self):
        self.server.failing.add((A, "c2.mp4"))
        said = self.record()
        self.assertEqual(said["failed"], [f"{A} c2.mp4: acroscope: it cannot be read"])
        self.assertIsNotNone(self.tape.reading(A, "c1.mp4"))
        self.assertIsNone(self.tape.reading(A, "c2.mp4"))
        self.server.failing.clear()
        self.server.calls.clear()
        self.record()
        self.assertEqual(self.server.calls, [["osd", A, "c2.mp4", "--json"]])

    def test_a_changed_clip_that_cannot_be_read_again_has_no_reading(self):
        """The reading of the clip as it was is not a reading of the clip as it is."""
        self.record()
        self.server.data[A]["videos"][1]["duration"] = 58.5
        self.server.failing.add((A, "c2.mp4"))
        said = self.record()
        self.assertEqual(len(said["failed"]), 1)
        self.assertIsNone(self.tape.reading(A, "c2.mp4"))
        self.assertIsNotNone(self.tape.reading(A, "c1.mp4"))

    def test_a_layout_that_does_not_derive_here_is_named(self):
        with mock.patch.object(osd, "layouts", lambda fresh=False: {"another": {"cumulative": True}}):
            said = self.record()
        self.assertEqual(self.tape.layouts(), {})
        self.assertEqual(len(said["failed"]), 1)
        self.assertIn(f"layout {LAYOUT}", said["failed"][0])

    def test_the_newest_session_is_taken_first(self):
        self.server.data[B] = {**copy.deepcopy(self.server.data[A]), "session": B}
        self.record()
        self.assertEqual([c[1] for c in self.server.calls if c[0] == "osd"], [B, B, A, A])

    def test_a_log_of_two_sessions_is_asked_for_once(self):
        self.server.data[B] = {**copy.deepcopy(self.server.data[A]), "session": B}
        self.record(fresh=True)
        self.assertEqual([c for c in self.server.calls if c[0] == "arms"], [["arms", LOG, "--json"]])

    def test_a_recording_cut_short_still_replays(self):
        """Stopped in the middle, the tape knows the layouts of the readings it has and which reader took them."""
        real, n = self.server.cli, []

        def cli(args):
            if args[0] == "osd":
                n.append(1)
                if len(n) == 2:
                    raise KeyboardInterrupt
            return real(args)
        self.server.cli = cli
        with self.assertRaises(KeyboardInterrupt):
            self.record()
        self.assertEqual(self.tape.readings(A), ["c1.mp4"])
        self.assertEqual(self.tape.layouts(), {LAYOUT: {"cumulative": False}})
        self.assertEqual(self.tape.meta()["osd_version"], osd.OSD_VERSION)
        r = mr.replay(self.tape)
        self.assertEqual(sorted(m["arm"] for m in r["sessions"][A]["clips"]["c1.mp4"]["matches"]), [1, 2, 3])

    def test_since_takes_the_sessions_from_that_day_on(self):
        self.server.data[B] = {**copy.deepcopy(self.server.data[A]), "session": B}
        with mock.patch.object(sessions, "SERVER_URL", "http://127.0.0.1:9"), mock.patch.object(sessions, "store", lambda: self.server), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            mr.main(["record", "--tape", str(self.tape.root), "--since", "2026-10-05"])
            self.assertEqual([s["session"] for s in self.tape.sessions()], [B])
            self.assertIn("1 sessions, 1 logs and 2 readings taken", out.getvalue())
            with self.assertRaises(SystemExit):
                mr.main(["record", "--tape", str(self.tape.root), "--since", "2027-01-01"])

    def test_a_session_that_is_gone_leaves_the_tape(self):
        self.record()
        self.server.data[B] = {**self.server.data.pop(A), "session": B}              # renamed on the server
        self.server.calls.clear()
        self.record()
        self.assertEqual([s["session"] for s in self.tape.sessions()], [B])
        self.assertIsNone(self.tape.reading(A, "c1.mp4"))
        self.assertIsNotNone(self.tape.reading(B, "c1.mp4"))

    def test_a_server_without_sessions_takes_nothing_off_the_tape(self):
        self.record()
        self.server.data.clear()
        with self.assertRaises(ValueError):
            self.record()
        self.assertEqual([s["session"] for s in self.tape.sessions()], [A])
        self.assertIsNotNone(self.tape.reading(A, "c1.mp4"))

    def test_named_sessions_alone_are_recorded_and_nothing_leaves(self):
        self.record()
        self.server.data[B] = {**copy.deepcopy(self.server.data[A]), "session": B}
        self.server.data.pop(A)
        self.record(only=[B])
        self.assertEqual([s["session"] for s in self.tape.sessions()], [A, B])

    def test_a_session_the_server_does_not_have_is_refused(self):
        self.record()
        asked = len(self.server.calls)
        with self.assertRaises(ValueError) as e:
            self.record(only=[A, B])
        self.assertIn(B, str(e.exception))
        self.assertEqual(len(self.server.calls), asked)
        self.assertEqual([s["session"] for s in self.tape.sessions()], [A])

    def test_the_pilots_profiles_are_the_ones_derived(self):
        self.server.profiles = {"value": {"version": 1, "profiles": {}}, "updated_at": "2026-10-04T10:00:00+00:00"}
        seen, was = [], object()                     # whatever this process had there: a CLI run sets its own
        with mock.patch.object(osd, "PROFILE_SOURCE", was), \
                mock.patch.object(osd, "layouts", lambda fresh=False: (seen.append(osd.PROFILE_SOURCE()), {LAYOUT: {"cumulative": True}})[1]):
            self.record()
            self.assertIs(osd.PROFILE_SOURCE, was)
        self.assertEqual(seen, [(self.server.profiles["value"], self.server.profiles["updated_at"])])
        self.assertEqual(self.tape.layouts(), {LAYOUT: {"cumulative": True}})

    def test_a_recorded_tape_replays(self):
        self.record()
        r = mr.replay(self.tape)
        self.assertEqual(sorted(m["arm"] for m in r["sessions"][A]["clips"]["c1.mp4"]["matches"]), [1, 2, 3])


def in_git() -> bool:
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True).returncode == 0
    except OSError:
        return False


class CommandTest(Made):
    def run_main(self, *args) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mr.main([str(a) for a in args])
        return out.getvalue()

    def test_run_writes_the_result_and_says_how_it_compares(self):
        self.session(matches=[{"video": "c1.mp4", "bbl": LOG, "arm": 1, "offset": 10.2, "note": "by hand"},
                              {"video": "c1.mp4", "bbl": LOG, "arm": 2, "offset": 55.0, "note": "osd automatch: timer run 30.5 s vs log 30.8 s"}])
        self.log()
        out = Path(self.tmp.name) / "result.json"
        said = self.run_main("run", "--tape", self.tape.root, "--out", out)
        self.assertEqual(sorted(m["arm"] for m in json.loads(out.read_text())["sessions"][A]["clips"]["c1.mp4"]["matches"]), [1, 2, 3])
        self.assertIn("against the stored matches", said)
        self.assertIn("1 clips: 0 the same, 1 differ", said)
        self.assertIn("arm 2: 55.00 -> 40.", said)
        self.assertIn("+ arm 3 @ 80.", said)
        self.assertIn("set by hand: 1, found again: 1", said)

    def test_diff_compares_two_results(self):
        self.session()
        self.log()
        a, b = Path(self.tmp.name) / "a.json", Path(self.tmp.name) / "b.json"
        self.run_main("run", "--tape", self.tape.root, "--out", a)
        r = json.loads(a.read_text())
        r["sessions"][A]["clips"]["c1.mp4"]["matches"].pop()
        b.write_text(json.dumps(r))
        said = self.run_main("diff", a, b)
        self.assertIn("1 clips: 0 the same, 1 differ", said)
        self.assertIn("- arm 3 @ 80.", said)

    def test_against_a_result_file_compares_with_it_and_both_with_the_stored(self):
        self.session(matches=[{"video": "c1.mp4", "bbl": LOG, "arm": 1, "offset": 10.2, "note": "by hand"}])
        self.log()
        a = Path(self.tmp.name) / "a.json"
        self.run_main("run", "--tape", self.tape.root, "--out", a)
        r = json.loads(a.read_text())
        r["code"] = "the other"
        r["sessions"][A]["clips"]["c1.mp4"]["matches"] = [m for m in r["sessions"][A]["clips"]["c1.mp4"]["matches"] if m["arm"] != 1]
        a.write_text(json.dumps(r))
        said = self.run_main("run", "--tape", self.tape.root, "--against", a).splitlines()
        at = said.index("against the other:")
        self.assertIn("1 clips: 0 the same, 1 differ", said[at + 1])
        self.assertIn("+ arm 1 @ 10.", said[at + 2])
        at = said.index("against the stored matches:")
        self.assertIn("the other: 1 clips: 0 the same, 1 differ", said[at + 1])
        self.assertIn("set by hand: 1, found again: 0", said[at + 1])
        self.assertIn("set by hand: 1, found again: 1", said[at + 2])

    def test_a_named_session_is_compared_alone(self):
        self.log()
        self.session(A)
        self.session(B, clips=(("b1.mp4", "2026-10-05_001", None),))
        said = self.run_main("run", "--tape", self.tape.root, "--session", A)
        self.assertIn("1 clips: ", said)
        self.assertNotIn(B, said)

    def test_run_names_what_the_replay_could_not_do(self):
        self.session(clips=(("c1.mp4", "2026-10-04_001", RUNS), ("c2.mp4", "2026-10-04_002", None)))
        self.log(the_arms=ARMS[:2] + [{**ARMS[2], "truncated": True}], v=blackbox.INDEX_VERSION - 1)
        said = self.run_main("run", "--tape", self.tape.root)
        self.assertIn("stale: 1 logs were indexed by another decoder version", said)
        self.assertIn("1 clips not matched for an error (the first: 2026-10-04_002: FileNotFoundError: c2.mp4: no reading on the tape)", said)
        self.assertIn(f"the flash-full rule did not run (no STATS screens on the tape) in: {A}", said)

    def test_run_wants_a_tape(self):
        with self.assertRaises(SystemExit) as e:
            self.run_main("run", "--tape", Path(self.tmp.name) / "none")
        self.assertIn("no tape here", str(e.exception))

    def test_record_wants_a_server(self):
        used = []
        with mock.patch.object(sessions, "SERVER_URL", ""), mock.patch.object(sessions, "store", lambda: used.append(1)):
            with self.assertRaises(SystemExit) as e:
                self.run_main("record", "--tape", self.tape.root)
        self.assertIn("record reads a server", str(e.exception))
        self.assertEqual(used, [])

    def test_an_option_is_no_commit(self):
        """What is handed to git as a commit never begins like one of its options: nothing is run for it."""
        with mock.patch.object(mr.subprocess, "run", side_effect=AssertionError("ran a command")) as ran:
            for ref in ("--list", "--output=x", "-o"):
                with self.assertRaises(ValueError):
                    mr.replay_at(ref, self.tape)
        self.assertEqual(ran.call_count, 0)

    @unittest.skipUnless(in_git(), "needs the git checkout")
    def test_a_commit_that_is_none_is_refused(self):
        with self.assertRaises(ValueError) as e:
            mr.replay_at("no-such-commit-anywhere", self.tape)
        self.assertIn("no-such-commit-anywhere", str(e.exception))

    @unittest.skipUnless(in_git(), "needs the git checkout")
    def test_against_replays_the_package_of_another_commit(self):
        """The other commit's `acroscope/`, exported and run in a child: its result names where its package was,
        which is not this checkout."""
        self.session()
        self.log()
        r = mr.replay_at("HEAD", self.tape)
        self.assertEqual(sorted(m["arm"] for m in r["sessions"][A]["clips"]["c1.mp4"]["matches"]), [1, 2, 3])
        self.assertEqual(r["code"], "HEAD")
        self.assertNotEqual(Path(r["package"]).resolve(), (REPO / "acroscope").resolve())
        self.assertFalse(Path(r["package"]).exists())             # the export is gone with the run


if __name__ == "__main__":
    unittest.main()
