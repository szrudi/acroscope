"""A clip's fingerprint (#135): the function against the vectors the companion app checks too, what the database
keeps of the fingerprints and says of them, and the ones worked out for the clips held from before. The drop's
question is in tests/test_drop.py and tests/test_drop_api.py, ingest's own noting in tests/test_ingest.py."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from acroscope.ingest import fingerprints
from acroscope.store import sessions
from acroscope.store.db import Db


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
            self.assertEqual(self.of(pattern(v["size"], v["seed"])), v["fingerprint"], v)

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

    def test_a_commit_sets_what_its_batch_brings(self):
        db = self.db
        db.note_fingerprint("b2", "VID0001.mov", self.C)
        db.set_fingerprints("b1", {"VID0001.mov": self.A, "VID0002.mov": self.B})
        db.set_fingerprints("b1", {"VID0002.mov": self.B})                   # committed again, without the first clip
        self.assertEqual(self.rows(), {("b1", "VID0002.mov"): self.B, ("b2", "VID0001.mov"): self.C})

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


if __name__ == "__main__":
    unittest.main()
