"""A session deleted whole (#23) and brought back from the Bin (#18): its clips and their originals, its logs and what
else its folders held go into trash/<today>/<session>/, its rows out of the database, kept by the Bin; from there it
comes back as it went. The CLI in a child against a scratch data dir and database, as the Bin's own tests run."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from acroscope.store.db import Db


class DeleteSessionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        (self.data / "videos").mkdir(parents=True)
        (self.data / "blackbox").mkdir()
        self.env = dict(os.environ, ACROSCOPE_DATA=str(self.data), ACROSCOPE_DB=str(self.root / "t.db"),
                        ACROSCOPE_CACHE=str(self.root / "cache"), ACROSCOPE_URL="")
        self.today = datetime.now(timezone.utc).date().isoformat()
        self._db = None

    def tearDown(self):
        if self._db:
            self._db.c.close()
        self.tmp.cleanup()

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "acroscope.cli", *args], env=self.env, capture_output=True, text=True)

    def child(self, code: str):
        return subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True)

    def ok(self, *args) -> dict:
        r = self.cli(*args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def bin(self) -> list[dict]:
        return self.ok("bin", "--json")

    def session(self, S: str, *clips: str) -> Db:
        """A session of clips (a byte each, not probed), registered as the scan would."""
        (self.data / "videos" / S).mkdir(parents=True)
        for c in clips:
            (self.data / "videos" / S / c).write_bytes(b"x")
        r = self.cli("refresh", S, "--no-probe")
        self.assertEqual(r.returncode, 0, r.stderr)
        self._db = self._db or Db(self.root / "t.db")
        return self._db

    def tree(self) -> dict:
        """Every file under the data dir with what it holds: what a refused edit must leave as it was."""
        return {str(p.relative_to(self.data)): p.read_bytes() for p in sorted(self.data.rglob("*")) if p.is_file()}

    def rows(self, db: Db) -> dict:
        """Every row the edits here write, table by table."""
        return {t: [tuple(r) for r in db.c.execute(f"SELECT * FROM {t} ORDER BY 1, 2")]
                for t in ("sessions", "videos", "blackbox", "detached", "matches", "moments", "shares", "bin", "batch_clips")}

    def junk(self) -> tuple[str, Db]:
        """A session with all a session can have: two clips (one with an original, cuts and a note), a clip whose file
        is gone, a log of its own, one another session has too and one taken out by hand, matches, moments, a share,
        a batch's notes, a place, tags and a note, and a file in its folder that is no clip."""
        S, O = "2026-10-12-junk", "2026-10-12-other"
        C1, C2, C3 = "c0000000001.mp4", "c0000000002.mp4", "c0000000003.mp4"
        db = self.session(S, C1, C2, C3)
        self.session(O, "c0000000009.mp4")
        for c, n in ((C1, "2026-10-12_001"), (C2, "2026-10-12_002"), (C3, "2026-10-12_003")):
            db.set_video_fields(S, c, name=n)
        db.set_video_fields(O, "c0000000009.mp4", name="2026-10-12_009")
        (self.data / "videos" / S / C2).write_bytes(b"xx")
        (self.data / "originals" / S).mkdir(parents=True)
        (self.data / "originals" / S / "VID0002-as-shot.mov").write_bytes(b"original")
        db.set_video_fields(S, C2, original=f"originals/{S}/VID0002-as-shot.mov", original_until="2027-01-10T00:00:00+00:00",
                            cuts=[[0, 4.0], [9.0, 13.0]], duration=8.0, codec="h264")
        db.set_note(S, "a wobble", video=C2)
        (self.data / "videos" / S / C3).unlink()
        db.upsert_video(S, C3, missing_since="2026-10-13T08:00:00+00:00", name="2026-10-12_003")
        (self.data / "videos" / S / "session.json").write_text("{}")
        for b in ("BTFL_a.bbl", "BTFL_b.bbl", "BTFL_c.bbl"):
            (self.data / "blackbox" / b).write_bytes(b"log " + b[5:6].encode())
        for b in ("BTFL_b.bbl", "BTFL_c.bbl", "BTFL_a.bbl"):                 # b before a: the order is the pilot's
            db.attach(S, b)
        db.detach(S, "BTFL_c.bbl")
        db.attach(O, "BTFL_b.bbl")
        db.set_match(S, C1, "BTFL_b.bbl", 1, 3.0)
        db.set_match(S, C2, "BTFL_a.bbl", 2, 0.5, "by hand")
        db.tag(S, C2, 1, 2, "a roll", ["roll"])                              # m01
        db.tag(S, C1, 5, 6, "a flip", ["flip"], note="almost")               # m02
        db.tag(S, C3, 7, 8, "a dive", ["dive"])                              # m03
        db.add_share("t" * 24, S, C2, "m01", 1, 2, "a roll", None)
        db.set_batch("b1", status="done", session=S)
        db.add_batch_clip("b1", "VID0002.mov", C2, S)
        db.add_batch_clip("b1", "LOG00001.bbl", "BTFL_a.bbl", S)
        db.describe(S, place="park", tags=["test"], note="junk day")
        db.c.execute("UPDATE sessions SET created_at = '2026-10-12T18:00:00+00:00' WHERE name = ?", (S,))
        return S, db

    def test_a_deleted_session_comes_back_as_it_went(self):
        """Its clips and their originals, its own logs and what else its folders held go to trash/<today>/<session>/
        (a log another session has stays in blackbox/), its folders and rows go, and no scan makes it again. The bin
        has one entry for it, its clips under it. From there it comes back whole: the files where they were, the
        session as it said itself (place, tags, note, when it was made), its logs in their order and the one taken
        out by hand still out, its clips with their fields, a clip whose file was gone still marked so, the matches,
        the moments under their ids, the share at its moment, the batch's record. Once."""
        S, db = self.junk()
        C1, C2, C3 = "c0000000001.mp4", "c0000000002.mp4", "c0000000003.mp4"
        before, files = self.rows(db), self.tree()
        r = self.cli("session", "delete-session", S)
        self.assertNotEqual(r.returncode, 0)                                 # it has moments and matches: not in passing
        self.assertIn("--yes", r.stderr)
        self.assertIn("3 moments and 2 matches", r.stderr)
        self.assertEqual((self.rows(db), self.tree()), (before, files))
        t = f"trash/{self.today}/{S}"
        self.assertEqual(self.ok("session", "delete-session", S, "--yes"),
                         {"session": S, "trash": t, "clips": 3, "logs": 2, "matches": 2, "moments": 3})
        self.assertEqual(self.tree(), {
            "blackbox/BTFL_b.bbl": b"log b", "blackbox/BTFL_c.bbl": b"log c", "videos/2026-10-12-other/c0000000009.mp4": b"x",
            f"{t}/{C1}": b"x", f"{t}/{C2}": b"xx", f"{t}/originals/VID0002-as-shot.mov": b"original",
            f"{t}/blackbox/BTFL_a.bbl": b"log a", f"{t}/rest/videos/session.json": b"{}"})
        self.assertFalse((self.data / "videos" / S).exists() or (self.data / "originals" / S).exists())
        self.assertEqual([s["session"] for s in self.ok("scan")], ["2026-10-12-other"])      # no folder: the scan makes no session of it
        self.assertEqual((db.exists(S), db.load("2026-10-12-other")["blackbox"]), (False, ["BTFL_b.bbl"]))
        for table in ("videos", "blackbox", "detached", "matches", "moments"):
            self.assertEqual(db.c.execute(f"SELECT COUNT(*) FROM {table} WHERE session = ?", (S,)).fetchone()[0], 0, table)
        self.assertEqual(db.c.execute("SELECT moment FROM shares").fetchone()[0], None)       # the share stays, as a deleted clip's
        self.assertEqual(db.batch("b1")["result"], {"clips": [], "logs": [], "gone": ["VID0002.mov"]})
        whole, *clips = self.bin()
        self.assertEqual({k: whole[k] for k in ("kind", "path", "name", "place", "session", "day", "left", "clips", "logs", "matches", "moments", "size")},
                         {"kind": "session", "path": t, "name": S, "place": "park", "session": S, "day": self.today, "left": 7, "clips": 3, "logs": 2,
                          "matches": 2, "moments": 3, "size": 1 + 2 + 8 + 5 + 2})
        self.assertEqual([(c["kind"], c["name"], c["of"], c["session"]) for c in clips],
                         [("deleted", "2026-10-12_001", whole["id"], S), ("deleted", "2026-10-12_002", whole["id"], S)])
        said = self.cli("bin").stdout
        self.assertRegex(said, rf"(?m)^  {whole['id']}  {S} \(1 kB\) session deleted, 3 clips and 2 logs, with 3 moments and 2 matches -> {S} \(park\)  7 days left$")
        self.assertRegex(said, rf"(?m)^      {clips[1]['id']}  2026-10-12_002 \(1 kB\) deleted, with 1 moments and 1 matches -> {S}  7 days left$")
        self.assertEqual(self.ok("bin", "restore", whole["id"], "--now"), {"session": S, "clips": 3, "logs": 2, "matches": 2, "moments": 3})
        self.assertEqual(self.tree(), files)
        after = self.rows(db)
        stamp = lambda rows: [r[:4] + r[5:] for r in rows]                   # all but updated_at
        self.assertEqual(stamp(after.pop("sessions")), stamp(before.pop("sessions")))
        moved = lambda rows: [r[:-1] for r in rows]                          # a moment's updated_at: when it came back
        self.assertEqual(moved(after.pop("moments")), moved(before.pop("moments")))
        self.assertEqual(after, before)
        s = db.load(S)
        self.assertEqual((s["place"], s["tags"], s["note"], s["blackbox"], db.detached(S)),
                         ("park", ["test"], "junk day", ["BTFL_b.bbl", "BTFL_a.bbl"], {"BTFL_c.bbl"}))
        self.assertEqual({v["file"]: v.get("missing_since") for v in s["videos"]}, {C1: None, C2: None, C3: "2026-10-13T08:00:00+00:00"})
        self.assertEqual(sorted((m["id"], m["video"], m["title"]) for m in s["moments"]), [("m01", C2, "a roll"), ("m02", C1, "a flip"), ("m03", C3, "a dive")])
        self.assertEqual(db.c.execute("SELECT session, video, moment FROM shares").fetchone()[:], (S, C2, "m01"))
        self.assertEqual(db.batch("b1")["result"], {"clips": ["2026-10-12_002"], "logs": ["BTFL_a.bbl"]})
        self.assertEqual((self.bin(), db.c.execute("SELECT COUNT(*) FROM bin").fetchone()[0]), ([], 0))
        r = self.cli("bin", "restore", whole["id"], "--now")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not in the bin", r.stderr)

    def test_a_delete_that_cannot_finish_moves_nothing(self):
        """A session that is not there, a folder the scan has not made a session of, a data dir that is not mounted,
        a session a batch is being brought into, a file by one of its names in the bin today, a database that refuses
        the delete: every file and every row stays as it was, and the refusal names no path of the server's."""
        S, db = self.junk()
        (self.data / "videos" / "2026-10-12-unseen").mkdir()
        (self.data / "videos" / "2026-10-12-unseen" / "c0000000007.mp4").write_bytes(b"unseen")
        before, files = self.rows(db), self.tree()
        r = self.cli("session", "delete-session", "2026-10-12-nowhere", "--yes")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("0 sessions match", r.stderr)
        for name in ("2026-10-12-nowhere", "2026-10-12-unseen"):
            with self.subTest(name):
                r = self.child(f"from acroscope.store import edits\nedits.delete_session({name!r})")
                self.assertIn("no such session", r.stderr)
                self.assertEqual((self.rows(db), self.tree()), (before, files))      # asking made none either
                self.assertFalse((self.data / "trash").exists())                   # refused before a file was touched
        with self.assertRaisesRegex(FileNotFoundError, "no such session"):
            db.bin_session("2026-10-12-nowhere", "trash/2026-10-12/2026-10-12-nowhere", {}, {}, [])
        self.assertEqual(self.rows(db), before)
        (self.data / "videos").rename(self.data / "videos.away")              # the data dir as it is when it is not mounted
        r = self.cli("session", "delete-session", S, "--yes")
        (self.data / "videos.away").rename(self.data / "videos")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("data dir not mounted", r.stderr)
        self.assertEqual((self.rows(db), self.tree()), (before, files))
        db.set_batch("b9", status="running", session=S)
        r = self.cli("session", "delete-session", S, "--yes")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("a batch is being brought into it", r.stderr)
        self.assertEqual((self.rows(db), self.tree()), (before, files))
        db.set_batch("b9", status="done")
        r = self.child("import sqlite3\nfrom acroscope.store import db, edits\ndef refuse(*a, **k):\n    raise sqlite3.OperationalError('database is locked')\n"
                       f"db.Db.bin_session = refuse\nedits.delete_session({S!r})")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("database is locked", r.stderr)
        self.assertEqual((self.rows(db), self.tree()), (before, files))
        self.assertFalse((self.data / "trash").exists() and any(p.is_file() for p in (self.data / "trash").rglob("*")))
        for way in ("blackbox/BTFL_a.bbl", "originals/VID0002-as-shot.mov", "c0000000002.mp4", "rest/videos/session.json"):
            with self.subTest(way):
                held = self.data / "trash" / self.today / S / way
                held.parent.mkdir(parents=True, exist_ok=True)
                held.write_bytes(b"another")
                r = self.cli("session", "delete-session", S, "--yes")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(f"the bin has a {Path(way).name} from today already", r.stderr)
                self.assertNotIn(str(self.data), r.stderr)
                held.unlink()
                self.assertEqual((self.rows(db), self.tree()), (before, files))

    def test_two_files_by_one_name_never_meet_in_the_bin(self):
        """Two of its files that would land on one name in the bin (two originals named alike, kept in two places):
        refused before either moves, where a rename would put the second over the first."""
        S = "2026-10-15-twice"
        db = self.session(S, "c0000000001.mp4", "c0000000002.mp4")
        for at, c, what in ((S, "c0000000001.mp4", b"first"), ("2026-10-15-moved", "c0000000002.mp4", b"second")):
            (self.data / "originals" / at).mkdir(parents=True)
            (self.data / "originals" / at / "VID0001.mov").write_bytes(what)
            db.set_video_fields(S, c, original=f"originals/{at}/VID0001.mov")
        before, files = self.rows(db), self.tree()
        r = self.cli("session", "delete-session", S)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("the bin has a VID0001.mov from today already", r.stderr)
        self.assertEqual((self.rows(db), self.tree()), (before, files))

    def test_the_command_names_what_it_deletes(self):
        """`delete` with no clip deletes nothing, least of all the session; `delete-session` takes no clip, with or
        without --yes; the other edits still want what they are about."""
        S, db = self.junk()
        before, files = self.rows(db), self.tree()
        for args, says in ((("delete", S), "needs what it is about"), (("delete-session", S, "001"), "takes the session alone"),
                           (("delete-session", S, "001", "--yes"), "takes the session alone"), (("rename", S), "needs what it is about")):
            with self.subTest(args):
                r = self.cli("session", *args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(says, r.stderr)
                self.assertEqual((self.rows(db), self.tree()), (before, files))

    def test_a_name_taken_again(self):
        """A session by its name made since: the deleted one comes back into it, as a merge would bring it: that
        one's note first, its place kept and its tags first, its logs first; a log either of them has is attached
        once, whichever of them took it out by hand; a clip number and a moment id it gave away meanwhile become the
        next free ones. Deleted twice in a day, the second is refused while the first is in the bin."""
        S, db = self.junk()
        self.ok("session", "delete-session", S, "--yes")
        db = self.session(S, "c0000000007.mp4")
        db.set_video_fields(S, "c0000000007.mp4", name="2026-10-12_002")     # the number the deleted clip had
        db.tag(S, "c0000000007.mp4", 1, 2, "a loop", ["loop"])               # m01, the id the roll had
        (self.data / "blackbox" / "BTFL_n.bbl").write_bytes(b"log n")
        db.attach(S, "BTFL_n.bbl")
        db.attach(S, "BTFL_b.bbl")                                           # one the deleted session has too
        db.attach(S, "BTFL_c.bbl")                                           # one it had taken out by hand
        db.attach(S, "BTFL_a.bbl")
        db.detach(S, "BTFL_a.bbl")                                           # one it has, taken out here
        db.describe(S, tags=["again", "test"], note="flown again")
        r = self.cli("session", "delete-session", S, "--yes")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("the bin has a session by this name from today already", r.stderr)
        self.assertTrue((self.data / "videos" / S / "c0000000007.mp4").is_file() and db.exists(S))
        whole = self.bin()[0]
        self.assertEqual(self.ok("bin", "restore", whole["id"], "--now")["session"], S)
        s = db.load(S)
        self.assertEqual((s["note"], s["place"], s["tags"], s["blackbox"]),
                         ("flown again\njunk day", "park", ["again", "test"], ["BTFL_n.bbl", "BTFL_b.bbl", "BTFL_c.bbl", "BTFL_a.bbl"]))
        self.assertEqual(db.detached(S), set())
        self.assertEqual({v["file"]: v["name"] for v in s["videos"]},
                         {"c0000000001.mp4": "2026-10-12_001", "c0000000002.mp4": "2026-10-12_010", "c0000000003.mp4": "2026-10-12_003",
                          "c0000000007.mp4": "2026-10-12_002"})              # after the day's last, 009 in the other session
        self.assertEqual(sorted((m["id"], m["title"]) for m in s["moments"]), [("m01", "a loop"), ("m02", "a flip"), ("m03", "a dive"), ("m04", "a roll")])
        self.assertEqual(db.c.execute("SELECT moment FROM shares").fetchone()[0], "m04")      # the share follows the roll
        self.assertEqual(len(s["matches"]), 2)
        db.describe(S, place="field")
        self.ok("session", "delete-session", S, "--yes")
        db = self.session(S)
        db.describe(S, place="hall")
        self.ok("bin", "restore", self.bin()[0]["id"], "--now")
        self.assertEqual(db.load(S)["place"], "hall")                        # the one there says where it was

    def test_into_a_session_named(self):
        """--to names the session it comes back as: one made for it, dated by its name, or one there is. A name that
        is none is refused, and nothing moves."""
        S, db = self.junk()
        self.ok("session", "delete-session", S, "--yes")
        whole = self.bin()[0]
        files = self.tree()
        for bad, says in (("../videos", "not a session name"), ("junk", "a session is named"), ("2026-13-45-b", "a session is named")):
            with self.subTest(bad):
                r = self.cli("bin", "restore", whole["id"], "--now", "--to", bad)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(says, r.stderr)
                r = self.cli("bin", "restore", whole["id"], "--to", bad)
                self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.tree(), files)
        self.assertFalse(any(it.get("asked") for it in self.bin()))
        T = "2026-10-14-back"
        self.assertEqual(self.ok("bin", "restore", whole["id"], "--now", "--to", T)["session"], T)
        s = db.load(T)
        self.assertEqual((s["date"], s["note"], s["place"], len(s["videos"]), len(s["moments"])), ("2026-10-14", "junk day", "park", 3, 3))
        self.assertEqual(next(v for v in s["videos"] if v["file"] == "c0000000002.mp4")["original"], f"originals/{T}/VID0002-as-shot.mov")
        self.assertTrue((self.data / "originals" / T / "VID0002-as-shot.mov").is_file() and (self.data / "videos" / T / "session.json").is_file())
        self.assertFalse(db.exists(S) or (self.data / "videos" / S).exists())
        self.assertEqual(db.batch("b1")["session"], T)                       # its batch is where its clip is

    def test_one_clip_out_of_a_deleted_session(self):
        """A clip of a deleted session brought back alone names a session there is; the session comes back later
        with the rest, and says so until then. A clip deleted by itself before its session went is its own entry."""
        S, db = self.junk()
        self.ok("session", "delete", S, "001")                               # by itself, first
        self.ok("session", "delete-session", S, "--yes")
        items = self.bin()
        whole = next(it for it in items if it["kind"] == "session")
        one, two = (next(it for it in items if it["name"] == n) for n in ("2026-10-12_001", "2026-10-12_002"))
        self.assertEqual((one.get("of"), two["of"], whole["clips"], whole["moments"]), (None, whole["id"], 2, 2))
        self.assertEqual([it["id"] for it in items], [one["id"], whole["id"], two["id"]])     # its clip right under it
        r = self.cli("bin", "restore", two["id"], "--now")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no such session", r.stderr)
        self.assertEqual(self.ok("bin", "restore", two["id"], "--now", "--to", "2026-10-12-other")["session"], "2026-10-12-other")
        whole = next(it for it in self.bin() if it["kind"] == "session")
        self.assertEqual((whole["clips"], whole["moments"], whole["matches"]), (1, 1, 0))      # the clip whose file was gone, and its dive
        self.assertEqual(self.ok("bin", "restore", whole["id"], "--now"), {"session": S, "clips": 1, "logs": 2, "matches": 0, "moments": 1})
        self.assertEqual([v["file"] for v in db.load(S)["videos"]], ["c0000000003.mp4"])
        self.assertEqual([v["file"] for v in db.load("2026-10-12-other")["videos"]], ["c0000000002.mp4", "c0000000009.mp4"])
        self.assertEqual(self.ok("bin", "restore", one["id"], "--now")["session"], S)         # and the one deleted by itself, into it
        self.assertEqual([(m["video"], m["bbl"]) for m in db.load(S)["matches"]], [("c0000000001.mp4", "BTFL_b.bbl")])

    def test_what_cannot_come_back_stays_in_the_bin(self):
        """A log, a clip, an original or another file of its by that name where it goes back, or a database that
        refuses: nothing is written over, every file is back in the bin, no session and no folder is left behind,
        and the entry says why in the bin's own words."""
        S, db = self.junk()
        self.ok("session", "delete-session", S, "--yes")
        whole = self.bin()[0]
        before, files = self.rows(db), self.tree()
        ways = (("blackbox/BTFL_a.bbl", "blackbox/ has a BTFL_a.bbl already"), (f"videos/{S}/c0000000002.mp4", "has a clip c0000000002.mp4 already"),
                (f"originals/{S}/VID0002-as-shot.mov", "has an original VID0002-as-shot.mov already"),
                (f"videos/{S}/session.json", "has a session.json already"))
        for way, says in ways:
            with self.subTest(way):
                held = self.data / way
                held.parent.mkdir(parents=True, exist_ok=True)
                held.write_bytes(b"someone else's")
                r = self.cli("bin", "restore", whole["id"], "--now")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(says, r.stderr)
                self.assertEqual(held.read_bytes(), b"someone else's")
                held.unlink()
                if held.parent != self.data / "blackbox":
                    held.parent.rmdir()
                self.assertEqual(self.tree(), files)
                self.assertIn(says, self.bin()[0]["error"])
                self.assertNotIn(str(self.data), self.bin()[0]["error"])
        for path in ("trash/2026-10-12/2026-10-12-nowhere", whole["path"] + "/c0000000001.mp4"):
            with self.assertRaisesRegex(FileNotFoundError, "not a session in the bin"):      # no session's row, a clip's row
                db.unbin_session(path, S, [])
        again = self.session(S, "c0000000001.mp4")                            # a session by its name again, with a clip by one of its ids
        again.set_note(S, "another clip", video="c0000000001.mp4")
        (self.data / "videos" / S / "c0000000001.mp4").unlink()
        r = self.cli("bin", "restore", whole["id"], "--now")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"{S}: has a clip c0000000001.mp4 already", r.stderr)
        self.assertEqual((self.tree(), [v["note"] for v in db.load(S)["videos"]]), (files, ["another clip"]))
        self.assertIn("has a clip c0000000001.mp4 already", self.bin()[0]["error"])
        db.delete_session(S)
        (self.data / "videos" / S).rmdir()
        r = self.child("import sqlite3\nfrom acroscope.ingest import trash\nfrom acroscope.store import db\ndef refuse(*a, **k):\n"
                       f"    raise sqlite3.OperationalError('database is locked')\ndb.Db.unbin_session = refuse\ntrash.bring_back({whole['id']!r})")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("database is locked", r.stderr)
        self.assertEqual(self.tree(), files)
        self.assertFalse((self.data / "videos" / S).exists() or (self.data / "originals" / S).exists() or db.exists(S))
        db.c.execute("UPDATE bin SET error = NULL")
        self.assertEqual(self.rows(db), before)
        self.assertEqual(self.ok("bin", "restore", whole["id"], "--now")["clips"], 3)

    def test_what_is_not_there_holds_nothing_back(self):
        """A log of its that has no file goes and comes back as the session's word alone. What the trash lost of it
        since (a log, an original, a leftover of its folder) does not hold the rest back: the session comes back
        with what is there, and says of the rest what is true."""
        S, db = self.junk()
        db.attach(S, "BTFL_d.bbl")                                         # attached, and no file by that name
        logs = db.load(S)["blackbox"]
        d = self.ok("session", "delete-session", S, "--yes")
        self.assertEqual(d["logs"], 3)
        t = self.data / d["trash"]
        self.assertEqual([p.name for p in (t / "blackbox").iterdir()], ["BTFL_a.bbl"])
        for lost in ("blackbox/BTFL_a.bbl", "originals/VID0002-as-shot.mov", "rest/videos/session.json"):
            (t / lost).unlink()
        back = self.ok("bin", "restore", self.bin()[0]["id"], "--now")
        self.assertEqual((back["clips"], back["logs"], back["matches"], back["moments"]), (3, 3, 2, 3))
        s = db.load(S)
        self.assertEqual((s["blackbox"], [v["file"] for v in s["videos"] if v.get("original")]), (logs, []))
        self.assertFalse((self.data / "blackbox" / "BTFL_a.bbl").exists() or (self.data / "originals" / S).exists()
                         or (self.data / "videos" / S / "session.json").exists())
        self.assertEqual(self.bin(), [])

    def test_a_clip_the_scan_had_not_seen(self):
        """A clip in its folder with no row yet goes with it, and comes back numbered next in its day."""
        S = "2026-10-15-new"
        db = self.session(S, "c0000000001.mp4")
        db.set_video_fields(S, "c0000000001.mp4", name="2026-10-15_001")
        (self.data / "videos" / S / "c0000000002.mp4").write_bytes(b"late")
        self.assertEqual(self.ok("session", "delete-session", S)["clips"], 2)      # nothing tagged or matched: no --yes
        whole, *clips = self.bin()
        self.assertEqual((whole["clips"], [c["of"] for c in clips]), (2, [whole["id"]] * 2))
        self.ok("bin", "restore", whole["id"], "--now")
        self.assertEqual({v["file"]: v["name"] for v in db.load(S)["videos"]}, {"c0000000001.mp4": "2026-10-15_001", "c0000000002.mp4": "2026-10-15_002"})
        self.assertEqual((self.data / "videos" / S / "c0000000002.mp4").read_bytes(), b"late")

    def test_the_servers_turn_brings_a_session_back(self):
        """Asked back, nothing moves until the server's turn, which brings it in like a clip asked back."""
        S, db = self.junk()
        self.ok("session", "delete-session", S, "--yes")
        whole = self.bin()[0]
        files = self.tree()
        self.assertEqual(self.ok("bin", "restore", whole["id"])["asked"], True)
        self.assertEqual((self.tree(), db.exists(S), bool(self.bin()[0]["asked"])), (files, False, True))
        r = self.child("from acroscope.server import jobs\njobs.ingest_pending()")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"bin: bringing back {S}", r.stdout)
        self.assertEqual((len(db.load(S)["videos"]), self.bin()), (3, []))

    def test_housekeeping_forgets_a_session_with_its_days(self):
        """A deleted session's entry goes when its days are over, with its clips' and whatever of it the trash still
        has; within its days it stays, a session that had no file at all too, and that one comes back with what it
        said of itself."""
        S, db = self.junk()
        self.ok("session", "delete-session", S, "--yes")
        E = "2026-10-16-empty"
        (self.data / "videos" / E).mkdir()
        self.ok("scan")
        db.describe(E, note="rained off")
        self.ok("session", "delete-session", E)
        self.assertFalse((self.data / "videos" / E).exists())
        old = (datetime.now(timezone.utc) - timedelta(days=8)).date().isoformat()
        (self.data / "trash" / self.today).rename(self.data / "trash" / old)
        db.c.execute("UPDATE bin SET path = replace(path, ?, ?) WHERE session = ?", (self.today, old, S))
        self.assertEqual([(it["kind"], it["name"], it["left"]) for it in self.bin() if it["kind"] == "session"],
                         [("session", E, 7), ("session", S, 0)])             # past its days, until housekeeping has run
        out = self.ok("housekeeping")
        self.assertEqual(out["trash_emptied"], [old])
        self.assertEqual(sorted(out["bin_forgotten"]), sorted([f"trash/{old}/{S}", f"trash/{old}/{S}/c0000000001.mp4", f"trash/{old}/{S}/c0000000002.mp4"]))
        self.assertEqual([r["path"] for r in db.c.execute("SELECT path FROM bin")], [f"trash/{self.today}/{E}"])
        [empty] = self.bin()
        self.assertEqual({k: empty[k] for k in ("kind", "name", "clips", "logs", "left", "size")},
                         {"kind": "session", "name": E, "clips": 0, "logs": 0, "left": 7, "size": 0})
        self.assertFalse((self.data / "videos" / E).exists())
        self.ok("bin", "restore", empty["id"], "--now")
        self.assertEqual((db.load(E)["note"], self.bin()), ("rained off", []))
        self.assertTrue((self.data / "videos" / E).is_dir())                 # its folder too: a session is one


class BinColumnTest(unittest.TestCase):
    def test_a_database_from_before_gets_the_column(self):
        """A bin table made before sessions went into it learns to hold one, and keeps the clips it has."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Db(Path(tmp) / "t.db")
            db.c.execute("INSERT INTO bin (path, session, clip) VALUES ('trash/2026-10-12/s/c1.mp4', 's', '{}')")
            db.c.execute("ALTER TABLE bin DROP COLUMN whole")
            db.c.close()
            db2 = Db(Path(tmp) / "t.db")
            self.addCleanup(db2.c.close)
            self.assertIn("whole", [r["name"] for r in db2.c.execute("PRAGMA table_info(bin)")])
            self.assertEqual(list(db2.bin_rows()), ["trash/2026-10-12/s/c1.mp4"])
            self.assertEqual(db2.bin_sessions(), {})


if __name__ == "__main__":
    unittest.main()
