"""A clip's fingerprint (#135): the function against the vectors the companion app checks too, what the database
keeps of the fingerprints and says of them, and the ones worked out for the clips held from before. Then beside what
else handles a clip's bytes: a clip prepared before its commit (#112: its encode and its rebuild are other bytes), and
the Bin taking a session whole and giving it back (#23, #18). The drop's question is in tests/test_drop.py and
tests/test_drop_api.py, ingest's own noting in tests/test_ingest.py."""
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from acroscope import ingest
from acroscope.ingest import drop, fingerprints, prepare
from acroscope.store import sessions
from acroscope.store.db import Db

from tests.test_prepare import B, DEV
from tests.test_prepare_clips import _Clips, clip


VECTORS = json.loads((Path(__file__).parent / "data" / "fingerprints.json").read_text())
PIECE = 1 << 20
S = "2026-10-11-park"


def pattern(n: int, seed: int) -> bytes:
    """The bytes of a vector's file: byte i is (i * 31 + seed) % 251."""
    period = bytes((i * 31 + seed) % 251 for i in range(251))
    return (period * (n // 251 + 1))[:n]


class OfTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f = Path(self.tmp.name) / "VID00001.mov"

    def of(self, data: bytes) -> str:
        self.f.write_bytes(data)
        return fingerprints.of(self.f)

    def test_the_vectors_the_app_checks_too(self):
        """One file of vectors for both sides: Fingerprint.kt's test reads it as well, so the server and the app
        cannot come to tell a clip apart differently."""
        self.assertEqual(VECTORS["piece"], fingerprints.PIECE)
        self.assertGreaterEqual(len(VECTORS["vectors"]), 10)
        for v in VECTORS["vectors"]:
            data = pattern(v["size"], v["seed"])
            self.assertEqual(self.of(data), v["fingerprint"], v)
            # and the rule as it is written, worked out here: the size, the first piece, the last piece or what of
            # it the first did not hold
            ends = data[:PIECE] + data[max(PIECE, len(data) - PIECE):]
            self.assertEqual(hashlib.sha256(struct.pack(">q", len(data)) + ends).hexdigest(), v["fingerprint"], v)

    def test_the_two_ends_and_the_size_are_what_counts(self):
        clip = pattern(3 * PIECE + 17, 3)

        def changed(i: int) -> bytes:
            return clip[:i] + bytes([clip[i] ^ 1]) + clip[i + 1:]
        whole = self.of(clip)
        for i in (0, PIECE - 1, len(clip) - PIECE, len(clip) - 1):
            self.assertNotEqual(self.of(changed(i)), whole, i)
        for i in (PIECE, PIECE + 5, len(clip) - PIECE - 1):                 # the middle is not read
            self.assertEqual(self.of(changed(i)), whole, i)
        self.assertNotEqual(self.of(bytes(3 * PIECE)), self.of(bytes(3 * PIECE + 1)))   # the same bytes read, only the size apart

    def test_a_link_is_not_read_through(self):
        self.f.write_bytes(b"a clip")
        link = self.f.with_name("VID00002.mov")
        link.symlink_to(self.f)
        with self.assertRaises(OSError):
            fingerprints.of(link)

    def test_what_a_fingerprint_looks_like(self):
        self.assertTrue(fingerprints.ok("0123456789abcdef" * 4))
        for bad in ("0123456789abcdef" * 4 + "\n", "0123456789ABCDEF" * 4, "0" * 63, "0" * 65, "g" * 64, "", None, 7, ["0" * 64], b"0" * 64):
            self.assertFalse(fingerprints.ok(bad), repr(bad))


class _Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = Db(self.root / "t.db")

    def rows(self) -> dict:
        return {(r["batch"], r["source"]): r["fingerprint"] for r in self.db.c.execute("SELECT * FROM fingerprints")}


class NotedTest(_Store):
    """What the database says of a fingerprint: `have` once the batch that brought the clip is done with it,
    `arriving` while that batch is on its way, nothing otherwise."""
    A, B, C = "a" * 64, "b" * 64, "c" * 64

    def test_had_once_its_batch_is_done_and_noted_the_clip(self):
        db = self.db
        db.set_batch("b1")
        db.note_fingerprint("b1", "VID0001.mov", self.A)
        for status in ("pending", "running", "failed"):
            db.set_batch("b1", status=status)
            self.assertEqual(db.fingerprints([self.A, self.B]), {self.A: "arriving"}, status)
        db.add_batch_clip("b1", "VID0001.mov", "c000000001.mp4", S)          # ingest filed it: its batch is still not done
        for status in ("running", "failed"):
            db.set_batch("b1", status=status)
            self.assertEqual(db.fingerprints([self.A]), {self.A: "arriving"}, status)
        db.set_batch("b1", status="done")
        self.assertEqual(db.fingerprints([self.A, self.B]), {self.A: "have"})

    def test_a_done_batch_has_only_what_it_noted(self):
        """A fingerprint whose clip the batch never took in (left in the inbox by a run that failed on it, then gone)
        is not had because the batch is done: nothing lets a card be freed of a clip ingest never filed."""
        db = self.db
        db.set_batch("b1", status="done")
        db.note_fingerprint("b1", "VID0001.mov", self.A)
        db.note_fingerprint("b1", "VID0002.mov", self.B)
        db.add_batch_clip("b1", "VID0002.mov", "", S, trash=f"trash/2026-10-12/{S}/short/VID0002.mov", length=3.0)   # too short: taken in
        db.set_batch("b2", status="done")
        db.add_batch_clip("b2", "VID0001.mov", "c000000009.mp4", S)          # another batch's clip of that name is not this one's
        self.assertEqual(db.fingerprints([self.A, self.B]), {self.B: "have"})

    def test_one_no_batch_noted_is_had(self):
        self.db.note_fingerprint("", "2026-10-07_001.mp4", self.A)
        self.assertEqual(self.db.fingerprints([self.A]), {self.A: "have"})

    def test_two_batches_with_one_clip(self):
        db = self.db
        for b in ("b1", "b2"):
            db.set_batch(b, status="pending")
            db.note_fingerprint(b, "VID0001.mov", self.A)
        self.assertEqual(db.fingerprints([self.A]), {self.A: "arriving"})
        db.add_batch_clip("b2", "VID0001.mov", "c000000002.mp4", S)
        db.set_batch("b2", status="done")
        self.assertEqual(db.fingerprints([self.A]), {self.A: "have"})        # had, though another batch still brings it

    def test_what_became_of_the_clip_changes_nothing(self):
        """Deleted, its bin emptied, its session renamed or gone: the clip went up, and the answer stays."""
        db = self.db
        db.set_batch("b1", status="done")
        db.record_ingested("b1", "VID0001.mov", S, "c000000001.mp4", "2026-10-11_001", 10.0, "h264")
        db.record_ingested("b1", "VID0002.mov", S, "c000000002.mp4", "2026-10-11_002", 10.0, "h264")
        db.note_fingerprint("b1", "VID0001.mov", self.A)
        db.note_fingerprint("b1", "VID0002.mov", self.B)
        db.delete_clip(S, "c000000001.mp4", trash=f"trash/2026-10-12/{S}/c000000001.mp4")
        db.forget_bin([f"trash/2026-10-12/{S}/c000000001.mp4"])              # what housekeeping does once the trash's day is emptied
        db.rename_session(S, "2026-10-11-field")
        db.delete_session("2026-10-11-field")
        self.assertEqual(db.fingerprints([self.A, self.B]), {self.A: "have", self.B: "have"})

    def test_a_take_notes_over_the_one_before(self):
        db = self.db
        db.set_batch("b1", status="pending")
        db.note_fingerprint("b1", "VID0001.mov", self.A)
        db.note_fingerprint("b1", "VID0001.mov", self.B)                     # another file pushed under the name
        self.assertEqual(self.rows(), {("b1", "VID0001.mov"): self.B})
        self.assertEqual(db.fingerprints([self.A, self.B]), {self.B: "arriving"})

    def test_one_noted_stays_unless_it_is_noted_over(self):
        """For a clip a run before this one took: what was noted of it as it came is not written over, and one
        with nothing noted is noted."""
        self.db.note_fingerprint("b1", "VID0001.mov", "a" * 64)
        self.db.note_fingerprint("b1", "VID0001.mov", "b" * 64, over=False)
        self.db.note_fingerprint("b1", "VID0002.mov", "c" * 64, over=False)
        self.assertEqual(self.rows(), {("b1", "VID0001.mov"): "a" * 64, ("b1", "VID0002.mov"): "c" * 64})

    def test_a_commit_sets_what_its_batch_brings(self):
        db = self.db
        db.note_fingerprint("b2", "VID0001.mov", self.C)
        db.set_fingerprints("b1", {"VID0001.mov": self.A, "VID0002.mov": self.B})
        db.set_fingerprints("b1", {"VID0002.mov": self.B})                   # committed again, without the first clip
        self.assertEqual(self.rows(), {("b1", "VID0002.mov"): self.B, ("b2", "VID0001.mov"): self.C})

    def test_a_commit_leaves_what_is_noted_of_a_clip_the_batch_took_in(self):
        """A batch's id committed again after ingest took a clip of it (its last write failed and its device tried
        it again: pending with no folder in the inbox, so the id reads as free to that device). Ingest takes no
        clip twice, so the file now under that name stays where it is and the batch ends done: its fingerprint
        under the batch's note of the clip it did take would be `have` of a clip the server never took in."""
        db, D = self.db, "d" * 64
        db.set_batch("b1", status="pending")
        db.note_fingerprint("b1", "VID0001.mov", self.A)
        db.add_batch_clip("b1", "VID0001.mov", "c000000001.mp4", S)          # taken in and filed
        db.add_batch_clip("b1", "VID0003.mov", "", S, trash=f"trash/2026-10-12/{S}/short/VID0003.mov", length=3.0)   # taken in before fingerprints were kept
        db.set_fingerprints("b1", {"VID0001.mov": self.B, "VID0002.mov": self.C, "VID0003.mov": D})
        self.assertEqual(self.rows(), {("b1", "VID0001.mov"): self.A, ("b1", "VID0002.mov"): self.C})
        db.set_batch("b1", status="done")                                    # with nothing to take under a name it has noted
        self.assertEqual(db.fingerprints([self.A, self.B, self.C, D]), {self.A: "have"})
        db.set_fingerprints("b1", {})                                        # nor does a commit that names it no more take it out
        self.assertEqual(self.rows(), {("b1", "VID0001.mov"): self.A})

    def test_many_are_asked_at_once(self):
        db = self.db
        asked = [f"{i:064x}" for i in range(1300)]
        db.set_batch("b1", status="pending")
        for i in (0, 499, 500, 1299):
            db.note_fingerprint("b1", f"VID{i:05d}.mov", asked[i])
        self.assertEqual(db.fingerprints(asked), {asked[i]: "arriving" for i in (0, 499, 500, 1299)})
        self.assertEqual(db.fingerprints([]), {})


class BackfillTest(_Store):
    """The clips held from before the server kept fingerprints: worked out from the bytes as they came, wherever they
    still are."""
    def setUp(self):
        super().setUp()
        self.data = self.root / "data"
        for p in (mock.patch.object(fingerprints, "DATA_DIR", self.data), mock.patch.object(sessions, "_store", self.db),
                  mock.patch.object(sessions, "SERVER_URL", "")):
            p.start()
            self.addCleanup(p.stop)

    def put(self, rel: str, data: bytes) -> str:
        f = self.data / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        return fingerprints.of(f)

    def filed(self, n: int, batch: str | None = "b1") -> str:
        """A clip in the session with an original kept (not written here): where that is."""
        file, original = f"c00000000{n}.mp4", f"originals/{S}/c00000000{n}.mov"
        if batch:
            self.db.record_ingested(batch, f"VID000{n}.mov", S, file, f"2026-10-11_00{n}", 10.0, "h264", original=original)
        else:
            self.db.upsert_video(S, file, 10.0, "h264", name=f"2026-10-11_00{n}")
            self.db.set_video_fields(S, file, original=original)
        return original

    def test_every_clip_whose_bytes_are_still_here_gets_one(self):
        db = self.db
        db.set_batch("b1", status="done")
        filed = self.put(self.filed(1), b"a filed clip's original")
        short = self.put(f"trash/2026-10-12/{S}/short/VID0002.mov", b"too short to keep, as it came")
        db.add_batch_clip("b1", "VID0002.mov", "", S, trash=f"trash/2026-10-12/{S}/short/VID0002.mov", length=3.0)
        broken = self.put(f"trash/2026-10-12/{S}/broken/VID0003.mov", b"no movie")
        db.add_batch_clip("b1", "VID0003.mov", "", S, trash=f"trash/2026-10-12/{S}/broken/VID0003.mov", error="moov atom not found")
        bare = self.put(self.filed(4, batch=None), b"an original no batch noted")
        self.filed(5)                                                        # deleted since: its original went into the bin with it
        deleted = self.put(f"trash/2026-10-12/{S}/originals/c000000005.mov", b"deleted, still in the bin")
        db.delete_clip(S, "c000000005.mp4", trash=f"trash/2026-10-12/{S}/c000000005.mp4", original=f"trash/2026-10-12/{S}/originals/c000000005.mov")
        self.filed(6)                                                        # its original past its days: nothing to read
        db.record_log("b1", "x.bbl", S, "x.bbl")                             # a log has none
        (self.data / "blackbox").mkdir()
        (self.data / "blackbox" / "x.bbl").write_bytes(b"H Product:Blackbox")
        self.assertEqual(fingerprints.backfill(), 5)
        self.assertEqual(self.rows(), {("b1", "VID0001.mov"): filed, ("b1", "VID0002.mov"): short, ("b1", "VID0003.mov"): broken,
                                       ("", "c000000004.mp4"): bare, ("b1", "VID0005.mov"): deleted})
        self.assertEqual(db.fingerprints([filed, short, broken, bare, deleted]), dict.fromkeys([filed, short, broken, bare, deleted], "have"))

    def test_what_is_noted_is_not_read_again(self):
        self.db.set_batch("b1", status="done")
        self.put(self.filed(1), b"one")
        self.put(self.filed(2, batch=None), b"two")
        gone = self.filed(3)
        self.assertEqual(fingerprints.backfill(), 2)
        before = self.rows()
        read = []
        real = fingerprints.of
        with mock.patch.object(fingerprints, "of", side_effect=lambda f: read.append(str(f)) or real(f)):
            self.assertEqual(fingerprints.backfill(), 0)
        self.assertEqual(read, [str(self.data / gone)])                      # only the one still without: its file may yet be found
        self.assertEqual(self.rows(), before)

    def test_one_that_cannot_be_read_holds_no_other_back(self):
        self.db.set_batch("b1", status="done")
        first = self.filed(1)
        (self.data / first).mkdir(parents=True)                              # a folder where the original should be
        kept = self.put(self.filed(2), b"two")
        self.assertEqual(fingerprints.backfill(), 1)
        self.assertEqual(self.rows(), {("b1", "VID0002.mov"): kept})

    def test_a_clip_ingest_noted_keeps_its_own(self):
        """A fingerprint ingest took is the clip's as it came. What sits at its original since is not asked."""
        self.db.set_batch("b1", status="done")
        self.put(self.filed(1), b"what is at the original now")
        self.db.note_fingerprint("b1", "VID0001.mov", "a" * 64)
        self.assertEqual(fingerprints.backfill(), 0)
        self.assertEqual(self.rows(), {("b1", "VID0001.mov"): "a" * 64})

    def test_a_rebuild_in_the_trash_is_not_the_clip_as_it_came(self):
        """A recording that never finished and was too short to keep lies in the trash rebuilt (it plays there and can
        come back): the bytes as they came are gone, and what lies there would give a fingerprint no card has."""
        self.db.set_batch("b1", status="done")
        self.put(f"trash/2026-10-12/{S}/short/VID0002.mov", b"rebuilt from its frames")
        self.db.add_batch_clip("b1", "VID0002.mov", "", S, trash=f"trash/2026-10-12/{S}/short/VID0002.mov", length=3.0,
                               repair="not finalised: rebuilt from 90 frames at 30 fps")
        self.assertEqual((fingerprints.backfill(), self.rows()), (0, {}))


class AheadTest(_Clips):
    """A clip prepared before its batch's commit (#112) is told by the bytes as they came, like any other: its
    fingerprint is never made from its encode, nor from a recording as it was rebuilt, and what a preparation does
    with the staged file (a second name while it works, an encode kept beside the staging, given back for room)
    changes nothing of it. ffmpeg, ffprobe and the OSD reader are stood in for, as in tests/test_prepare_clips.py."""
    KINDS = {"VID0001.mov": "GOOD", "VID0002.mov": "UNFN", "VID0003.mov": "UNSH", "VID0004.mov": "SHRT", "VID0005.mov": "BRKN"}

    def rows(self, batch: str = B) -> dict:
        return {r["source"]: r["fingerprint"] for r in self.db.c.execute("SELECT source, fingerprint FROM fingerprints WHERE batch = ?", (batch,))}

    def stage(self, kinds: dict) -> dict:
        """Clips staged whole: {name: its fingerprint as it came}."""
        return {name: fingerprints.of(self.put(name, clip(kind, i))) for i, (name, kind) in enumerate(kinds.items())}

    def test_a_clip_prepared_ahead_is_told_by_the_bytes_as_they_came(self):
        """One of each: kept, a recording that never finished (rebuilt and kept; rebuilt and too short to keep), too
        short to keep, unreadable. Each prepared, then handed in and ingested."""
        came = self.stage(self.KINDS)
        asked = list(came.values())
        self.assertEqual(len(set(asked)), 5)
        for name in came:
            prepare.prepare(DEV, B, name)
        self.assertEqual(len(list((self.data / "prep").rglob("*.mp4"))), 2)                 # the two that are kept have their encodes
        self.assertEqual(drop.known(asked), {"have": [], "arriving": asked})                # prepared is not handed in
        self.hand_in(*came)
        self.assertEqual((self.rows(), drop.known(asked)), (came, {"have": [], "arriving": asked}))     # noted at the commit
        self.ingest()
        self.assertEqual((self.db.batch(B)["status"], self.aside()), ("done", []))
        self.assertEqual(sum(line.endswith(": prepared ahead") for line in self.words()), 2)            # ingest took both encodes
        self.assertEqual((self.rows(), drop.known(asked)), (came, {"have": asked, "arriving": []}))
        session = self.db.batch(B)["session"]
        by_file = {file: source for source, file in self.db.batch_clips(B).items() if file}
        kept = {by_file[v["file"]]: v for v in self.db.load(session)["videos"]}
        self.assertEqual(sorted(kept), ["VID0001.mov", "VID0002.mov"])
        for source, v in kept.items():                                      # the original is the clip as it came, a rebuilt one's too
            self.assertEqual(fingerprints.of(self.data / v["original"]), came[source], source)
        trash = {p.name: p for p in (self.data / "trash").rglob("VID*.mov")}
        self.assertEqual(sorted(trash), ["VID0003.mov", "VID0004.mov", "VID0005.mov"])
        self.assertTrue(trash["VID0003.mov"].read_bytes().startswith(b"REBUILT"))           # the rebuild lies there, not what came
        made = [*(self.data / "videos").rglob("*.mp4"), trash["VID0003.mov"]]
        self.assertEqual(len(made), 3)
        self.assertFalse({fingerprints.of(f) for f in made} & set(asked))                  # an encode, a rebuild: other bytes, never noted
        self.assertEqual({r["fingerprint"] for r in self.db.c.execute("SELECT fingerprint FROM fingerprints")}, set(asked))

    def test_a_question_and_a_commit_that_meet_a_preparation(self):
        """While a clip is compressed ahead it has a second name, the preparation's own link, and its bytes stay where
        they are read. A question reads the staged file as ever; so does the commit, which moves it from under the
        preparation; and ingest notes the file the commit moved."""
        came = self.stage({"VID0001.mov": "GOOD"})
        [mine] = came.values()
        seen = []

        def during(src):
            seen.append((os.lstat(self.staged("VID0001.mov")).st_nlink, drop.known([mine])))
            self.hand_in("VID0001.mov")
            seen.append((self.rows(), self.staged("VID0001.mov").exists(), drop.known([mine])))
        self.during = during
        prepare.prepare(DEV, B, "VID0001.mov")
        self.assertEqual(seen, [(2, {"have": [], "arriving": [mine]}), (came, False, {"have": [], "arriving": [mine]})])
        self.ingest()
        self.assertEqual(sum(line.endswith(": prepared ahead") for line in self.words()), 1)            # of the very file that was moved
        self.assertEqual((self.rows(), drop.known([mine])), (came, {"have": [mine], "arriving": []}))

    def test_a_clip_whose_encode_was_given_back_for_room(self):
        """The drop gives a prepared clip's encode back when an upload needs the room: the staged clip is not
        touched, and ingest, which then compresses it itself, notes it as it came."""
        came = self.stage({"VID0001.mov": "GOOD"})
        prepare.prepare(DEV, B, "VID0001.mov")
        with mock.patch("builtins.print"):
            self.assertGreater(drop._give_back(1, f"{B}/VID0009.mov"), 0)
        self.assertEqual(drop.known(list(came.values())), {"have": [], "arriving": list(came.values())})
        self.hand_in("VID0001.mov")
        self.ingest()
        self.assertEqual([p.name for p in self.compressed], ["source.mov", "VID0001.mov"])   # ahead, on its link; then by ingest
        self.assertEqual(self.rows(), came)
        [v] = self.db.load(self.db.batch(B)["session"])["videos"]
        self.assertEqual(fingerprints.of(self.data / v["original"]), came["VID0001.mov"])

    def test_a_retry_keeps_what_was_noted_of_the_clip_as_it_came(self):
        """A recording that never finished, rebuilt and too short to keep: on its way to the trash the rebuild takes
        the clip's place. A run that stops right there leaves the rebuild under the clip's name, and that is what the
        retry finds: it is not the clip as it came, and what was noted of that stays. A batch from the drop (noted at
        its commit) and one the laptop pushed (noted as ingest took the clip)."""
        for pushed in (False, True):
            with self.subTest(pushed=pushed):
                batch = "pushed" if pushed else B
                if pushed:
                    d = self.inbox / batch
                    d.mkdir(parents=True)
                    (d / "VID0001.mov").write_bytes(clip("UNSH", 7))
                    (d / "import.json").write_text(json.dumps({"date": "2026-10-11", "session": "park"}))
                    (d / ".done").write_text("")
                    came = fingerprints.of(d / "VID0001.mov")
                else:
                    came = fingerprints.of(self.put("VID0001.mov", clip("UNSH")))
                    self.hand_in("VID0001.mov")
                with mock.patch.object(ingest, "_bin", side_effect=RuntimeError("database is locked")), self.assertRaises(RuntimeError):
                    self.ingest(batch)
                left = self.data / "originals" / ".ingest" / batch / "taken" / "VID0001.mov"
                self.assertTrue(left.read_bytes().startswith(b"REBUILT"))                   # the rebuild, where the clip was
                self.assertNotEqual(fingerprints.of(left), came)
                self.assertEqual((self.db.batch(batch)["status"], self.rows(batch)), ("failed", {"VID0001.mov": came}))
                self.db.retry_batch(batch)
                self.ingest(batch)
                self.assertEqual((self.db.batch(batch)["status"], self.rows(batch)), ("done", {"VID0001.mov": came}))
                self.assertEqual(self.db.fingerprints([came]), {came: "have"})

    def test_a_copy_pushed_over_a_clip_a_run_left_is_the_one_noted(self):
        """The same stop, and then the laptop pushes the clip again under its name: the retry takes that copy in
        place of what the run before left, and it is the one noted."""
        d = self.inbox / "pushed"
        d.mkdir(parents=True)
        (d / "VID0001.mov").write_bytes(clip("UNSH"))
        (d / ".done").write_text("")
        first = fingerprints.of(d / "VID0001.mov")
        with mock.patch.object(ingest, "_bin", side_effect=RuntimeError("database is locked")), self.assertRaises(RuntimeError):
            self.ingest("pushed")
        self.assertEqual((self.files(self.data / "originals" / ".ingest" / "pushed" / "taken"), self.rows("pushed")), (["VID0001.mov"], {"VID0001.mov": first}))
        (d / "VID0001.mov").write_bytes(clip("GOOD", 3))
        second = fingerprints.of(d / "VID0001.mov")
        self.db.retry_batch("pushed")
        self.ingest("pushed")
        self.assertEqual((self.db.batch("pushed")["status"], self.rows("pushed")), ("done", {"VID0001.mov": second}))
        self.assertEqual(self.db.fingerprints([first, second]), {second: "have"})

    def test_a_clip_a_run_took_and_did_not_note_is_noted_by_the_retry(self):
        """A run that stops between taking a clip out of the inbox and noting it leaves the clip as it came on the
        server's side, apart from the ones that are noted (taking/, not taken/): the retry notes it then. So it
        does one that lies among the noted ones with nothing noted of it (taken before fingerprints were kept)."""
        for batch, among_the_noted in (("pushed", False), ("before", True)):
            with self.subTest(batch):
                d = self.inbox / batch
                d.mkdir(parents=True)
                (d / "VID0001.mov").write_bytes(clip("GOOD"))
                (d / ".done").write_text("")
                came = fingerprints.of(d / "VID0001.mov")
                with mock.patch.object(Db, "note_fingerprint", side_effect=RuntimeError("database is locked")), self.assertRaises(RuntimeError):
                    self.ingest(batch)
                work = self.data / "originals" / ".ingest" / batch
                self.assertEqual((self.files(work / "taking"), (work / "taken").exists(), self.rows(batch)), (["VID0001.mov"], False, {}))
                if among_the_noted:
                    (work / "taken").mkdir()
                    os.rename(work / "taking" / "VID0001.mov", work / "taken" / "VID0001.mov")
                self.db.retry_batch(batch)
                self.ingest(batch)
                self.assertEqual((self.db.batch(batch)["status"], self.rows(batch)), ("done", {"VID0001.mov": came}))
                self.assertFalse(work.exists())                              # nothing left on the server's side

    def test_a_copy_taken_and_not_noted_goes_before_the_one_noted_under_its_name(self):
        """Both on the server's side under one name: a copy a run noted and stopped on (taken/), and one pushed over
        it since, which the next run took and did not get to note (taking/). The retry files the later one, under
        its own fingerprint: never the first copy under what may be the second's."""
        d = self.inbox / "pushed"
        d.mkdir(parents=True)
        (d / ".done").write_text("")
        work = self.data / "originals" / ".ingest" / "pushed"
        first, second = clip("GOOD", 1), clip("GOOD", 2)
        for folder, data in (("taken", first), ("taking", second)):
            (work / folder).mkdir(parents=True)
            (work / folder / "VID0001.mov").write_bytes(data)
        came = {folder: fingerprints.of(work / folder / "VID0001.mov") for folder in ("taken", "taking")}
        self.db.set_batch("pushed", status="pending")
        self.db.note_fingerprint("pushed", "VID0001.mov", came["taken"])
        self.ingest("pushed")
        self.assertEqual((self.db.batch("pushed")["status"], self.rows("pushed")), ("done", {"VID0001.mov": came["taking"]}))
        original = self.data / self.db.load(self.db.batch("pushed")["session"])["videos"][0]["original"]
        self.assertEqual(fingerprints.of(original), came["taking"])
        self.assertFalse(work.exists())

    def test_a_clip_taken_and_not_noted_is_still_one_of_its_manifests(self):
        """A device's batch names its files and their sizes, and the retry counts the clip a run took and did not
        note among them: it is finished, not refused for a file that is missing."""
        came = self.stage({"VID0001.mov": "GOOD", "VID0002.mov": "GOOD"})
        self.hand_in(*came)
        with mock.patch.object(Db, "note_fingerprint", side_effect=RuntimeError("database is locked")), self.assertRaises(RuntimeError):
            self.ingest()
        self.assertEqual(self.files(self.data / "originals" / ".ingest" / B / "taking"), ["VID0001.mov"])
        self.db.retry_batch(B)
        self.ingest()
        self.assertEqual((self.db.batch(B)["status"], self.rows()), ("done", came))


class BinnedTest(unittest.TestCase):
    """What the Bin takes and gives back leaves the fingerprints alone: a session deleted whole (#23) and brought back
    (#18) has every clip it had, no row lost and none twice, and the clips held from before are read where the Bin
    keeps their bytes as they came. The CLI in a child against a scratch data dir and database, as the Bin's own
    tests run (tests/test_session_delete.py); a clip ingest put in the trash and brought back is in tests/test_ingest.py."""
    S = "2026-10-12-junk"
    CLIPS = ("c0000000001.mp4", "c0000000002.mp4", "c0000000003.mp4")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        (self.data / "videos").mkdir(parents=True)
        self.env = dict(os.environ, ACROSCOPE_DATA=str(self.data), ACROSCOPE_DB=str(self.root / "t.db"),
                        ACROSCOPE_CACHE=str(self.root / "cache"), ACROSCOPE_URL="")
        self.today = datetime.now(timezone.utc).date().isoformat()

    def ok(self, *args):
        r = subprocess.run([sys.executable, "-m", "acroscope.cli", *args], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def rows(self, db: Db) -> dict:
        return {(r["batch"], r["source"]): r["fingerprint"] for r in db.c.execute("SELECT * FROM fingerprints")}

    def session(self) -> tuple[Db, dict]:
        """A session of three clips, each with its original kept: two a done batch brought, one from before any batch
        noted its clips, its encode gone from the disk since. {the fingerprints' rows as ingest and housekeeping
        would have them: each clip's as it came}."""
        S, (C1, C2, C3) = self.S, self.CLIPS
        (self.data / "videos" / S).mkdir(parents=True)
        (self.data / "originals" / S).mkdir(parents=True)
        for c in self.CLIPS:
            (self.data / "videos" / S / c).write_bytes(b"h264: the encode of " + c.encode())
            (self.data / "originals" / S / c).with_suffix(".mov").write_bytes(b"as it came: " + c.encode())
        self.ok("refresh", S, "--no-probe")
        db = Db(self.root / "t.db")
        self.addCleanup(db.c.close)
        for c in self.CLIPS:
            db.set_video_fields(S, c, original=f"originals/{S}/{Path(c).stem}.mov", original_until="2027-01-10T00:00:00+00:00")
        db.set_batch("b1", status="done", session=S)
        db.add_batch_clip("b1", "VID0001.mov", C1, S)
        db.add_batch_clip("b1", "VID0002.mov", C2, S)
        (self.data / "videos" / S / C3).unlink()
        db.upsert_video(S, C3, missing_since="2026-10-13T08:00:00+00:00")
        came = {key: fingerprints.of(self.data / "originals" / S / f"{Path(c).stem}.mov")
                for key, c in ((("b1", "VID0001.mov"), C1), (("b1", "VID0002.mov"), C2), (("", C3), C3))}
        self.assertEqual(len(set(came.values())), 3)
        return db, came

    def test_a_session_deleted_whole_and_brought_back_has_what_it_had(self):
        db, came = self.session()
        for key, fingerprint in came.items():
            db.note_fingerprint(*key, fingerprint)
        asked = list(came.values())
        have = dict.fromkeys(asked, "have")
        self.ok("session", "delete-session", self.S)
        self.assertFalse(db.exists(self.S))
        self.assertEqual((self.rows(db), db.fingerprints(asked)), (came, have))      # in the bin: it still went up
        self.assertEqual(self.ok("housekeeping")["fingerprints_noted"], 0)           # and none is read a second time there
        [it] = [i for i in self.ok("bin", "--json") if i["kind"] == "session"]
        self.ok("bin", "restore", it["id"], "--now")
        self.assertEqual(sorted(v["file"] for v in db.load(self.S)["videos"]), sorted(self.CLIPS))
        self.assertEqual((self.rows(db), db.fingerprints(asked)), (came, have))      # back: no row lost, none twice
        self.assertEqual(self.ok("housekeeping")["fingerprints_noted"], 0)
        self.assertEqual(self.rows(db), came)

    def test_a_deleted_session_emptied_with_its_days_is_still_had(self):
        db, came = self.session()
        for key, fingerprint in came.items():
            db.note_fingerprint(*key, fingerprint)
        self.ok("session", "delete-session", self.S)
        old = self.data / "trash" / "2026-10-01"
        (self.data / "trash" / self.today).rename(old)                              # its days are over
        db.c.execute("UPDATE bin SET path = replace(path, ?, 'trash/2026-10-01/')", (f"trash/{self.today}/",))
        out = self.ok("housekeeping")
        self.assertFalse(old.exists())
        self.assertEqual((out["fingerprints_noted"], db.c.execute("SELECT COUNT(*) FROM bin").fetchone()[0]), (0, 0))
        self.assertEqual((self.rows(db), db.fingerprints(list(came.values()))), (came, dict.fromkeys(came.values(), "have")))

    def test_the_clips_held_from_before_are_read_where_a_deleted_session_took_them(self):
        """A database from before, a session deleted whole: each clip's fingerprint is made from its original in the
        Bin, the one whose encode was gone when the session went too (the Bin keeps that clip on the session's own
        row). Nothing else is read: no encode in the trash, nothing of what was prepared for a staged batch."""
        db, came = self.session()
        prepared = self.data / "prep" / DEV / B / "VID0001.mov"
        prepared.mkdir(parents=True)
        (prepared / "0a1b2c3d.mp4").write_bytes(b"h264: an encode made ahead")
        (prepared / "prep.json").write_text("{}")
        self.ok("session", "delete-session", self.S)
        self.assertEqual(self.rows(db), {})
        code = ("import json\nfrom acroscope.ingest import fingerprints\nreal, read = fingerprints.of, []\n"
                "fingerprints.of = lambda f: read.append(str(f)) or real(f)\n"
                "print(json.dumps({'noted': fingerprints.backfill(), 'read': read}))")
        r = subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        there = self.data / "trash" / self.today / self.S
        self.assertEqual(sorted(out["read"]), sorted(str(there / "originals" / f"{Path(c).stem}.mov") for c in self.CLIPS))
        self.assertEqual((out["noted"], self.rows(db)), (3, came))
        self.assertEqual(db.fingerprints(list(came.values())), dict.fromkeys(came.values(), "have"))
        self.assertEqual(sorted(p.name for p in there.glob("*.mp4")), sorted(self.CLIPS[:2]))     # the encodes lay beside them


if __name__ == "__main__":
    unittest.main()
