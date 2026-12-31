"""A staged log decoded before its batch's commit (#112): which staged files are whole, the decode into the cache's
prep folder, ingest taking it when the very same file reaches it, and what was prepared going with what it was
prepared for. orangebox is stood in for here (a log's arms follow from its bytes); tests/test_drop_api.py runs the
real one through the CLI's children. A staged clip's preparation is in tests/test_prepare_clips.py."""
import errno
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import orangebox
import orangebox.reader

from acroscope import ingest
from acroscope.ingest import drop, prepare, trash
from acroscope.sources import blackbox
from acroscope.store import sessions
from acroscope.store.db import Db


B, LATER = "20261011-100000-ab12", "20261011-110000-cd34"
DEV, OTHER = "d0123456789", "dfedcba9876"
NAME = "BTFL_BLACKBOX_LOG_OTTO_20261011_183000_BETAFPVG473_V2.bbl"
HEAD = b"H Product:Blackbox flight data recorder by Nicholas Sherlock\n"
LOG, OTHER_LOG = HEAD + bytes(range(1, 41)), HEAD + bytes(range(101, 141))          # the same length, other flights
CLIP = b"\x00\x00\x00\x14ftypqt  " + bytes(range(256))
SIDECAR = json.dumps({"date": "2026-10-11", "session": "park"}).encode()


class _Parser:
    """A log's two arms as its bytes give them: what was decoded says which bytes were read."""
    def __init__(self, path: str, index: int):
        body = Path(path).read_bytes()[len(HEAD):]
        self.field_names = ["time", "gyroADC[0]"]
        self.headers = {"Craft name": "OTTO"}
        self.events = []
        self.rows = [[1_000_000 * index + 2_500 * i, b + index] for i, b in enumerate(body)]

    def frames(self):
        return (types.SimpleNamespace(data=r) for r in self.rows)


class _Prep(unittest.TestCase):
    """A scratch data dir, cache and database; the drop, the inbox, ingest and the decoder pointed at them."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.data, self.cache = root / "data", root / "cache"
        self.inbox, self.staging, self.blackbox = self.data / "inbox", self.data / "drop", self.data / "blackbox"
        self.db = Db(root / "t.db")
        self.children = []                                         # the CLI children ingest would have run

        def cache(*parts):
            p = self.cache.joinpath(*parts)
            p.parent.mkdir(parents=True, exist_ok=True)
            return p

        def cli(*args):
            self.children.append(args)
            if args[0] == "arms":                                  # the decode child, done here
                blackbox.index_bbl(args[1])
            return 0
        for p in (mock.patch.object(ingest, "DATA_DIR", self.data), mock.patch.object(trash, "DATA_DIR", self.data),   # nothing here leaves the scratch
                  mock.patch.object(ingest, "INBOX_DIR", self.inbox), mock.patch.object(ingest, "BLACKBOX_DIR", self.blackbox),
                  mock.patch.object(ingest, "VIDEOS_DIR", self.data / "videos"), mock.patch.object(ingest, "ORIGINALS_DIR", self.data / "originals"),
                  mock.patch.object(ingest, "_cli", cli),
                  mock.patch.object(drop, "DROP_DIR", self.staging), mock.patch.object(drop, "CACHE_DIR", self.cache),
                  mock.patch.object(drop, "DROP_MIN_FREE", 0), mock.patch.object(prepare, "PREP_MIN_FREE", 0),
                  mock.patch.object(blackbox, "BLACKBOX_DIR", self.blackbox), mock.patch.object(blackbox, "cache", cache),
                  mock.patch.object(orangebox.Parser, "load", staticmethod(_Parser)),
                  mock.patch.object(orangebox.reader, "Reader", lambda path: mock.Mock(log_count=2)),
                  mock.patch.object(sessions, "_store", self.db), mock.patch.object(sessions, "SERVER_URL", ""),
                  mock.patch.object(sessions, "VIDEOS_DIR", self.data / "videos")):                # a start of the server reads session files in
            p.start()
            self.addCleanup(p.stop)

    def put(self, name: str, data: bytes, batch: str = B, device: str = DEV) -> Path:
        """A whole file through the drop, in two pieces."""
        drop.create(device, batch, name, len(data))
        half = len(data) // 2
        drop.append(device, batch, name, 0, io.BytesIO(data[:half]), half)
        drop.append(device, batch, name, half, io.BytesIO(data[half:]), len(data) - half)
        return self.staged(name, batch, device)

    def staged(self, name: str = NAME, batch: str = B, device: str = DEV) -> Path:
        return self.staging / device / batch / "files" / name

    def prep(self, name: str = NAME, batch: str = B, device: str = DEV) -> Path:
        return self.cache / "prep" / device / batch / name

    def tree(self, root: Path) -> list[str]:
        return sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []

    def files(self, root: Path) -> list[str]:
        return [p for p in self.tree(root) if (root / p).is_file()]

    def stamp_of(self, f: Path) -> list[int]:
        st = os.lstat(f)
        return [st.st_ino, st.st_size, st.st_mtime_ns]

    def commit(self, *names: str, batch: str = B, device: str = DEV) -> None:
        self.put("import.json", SIDECAR, batch, device)
        drop.commit(device, batch, {"files": {n: self.staged(n, batch, device).stat().st_size for n in (*names, "import.json")}})

    def first_values(self, name: str = NAME) -> list[float]:
        """What the cache's first arm of a log begins with: the bytes it was decoded from."""
        return list(blackbox.load_arm(name, 1).col("gyroADC[0]")[:3])


class WholeTest(_Prep):
    def test_a_log_is_whole_when_every_declared_byte_is_here(self):
        drop.create(DEV, B, NAME, len(LOG))
        self.assertEqual(drop.whole_files(), [])                             # declared, nothing of it here
        drop.append(DEV, B, NAME, 0, io.BytesIO(LOG[:30]), 30)
        self.assertEqual(drop.whole_files(), [])                             # a part of it
        drop.append(DEV, B, NAME, 30, io.BytesIO(LOG[30:]), len(LOG) - 30)
        self.assertEqual(drop.whole_files(), [{"device": DEV, "batch": B, "name": NAME, "stamp": self.stamp_of(self.staged())}])

    def test_the_sidecar_is_never_among_them(self):
        self.put("import.json", SIDECAR)
        self.assertEqual(drop.whole_files(), [])
        self.put("dump.BBL", LOG)                                            # a log by its ending, however it is written
        self.assertEqual([f["name"] for f in drop.whole_files()], ["dump.BBL"])

    def test_a_file_a_piece_is_arriving_on_is_not_whole_yet(self):
        f = self.put(NAME, LOG)
        with mock.patch.dict(drop._busy, {f: None}):                         # its last piece is here, its request not over
            self.assertEqual(drop.whole_files(), [])
        self.assertEqual(len(drop.whole_files()), 1)

    def test_what_is_no_plain_file_is_not_whole(self):
        elsewhere = self.staged("elsewhere.bbl")
        long = HEAD + b"\x01" * (len(str(elsewhere)) - len(HEAD))           # a link is as long as what it names
        f = self.put(NAME, long)
        self.put("elsewhere.bbl", long)                                      # and what it names is as long as was declared
        self.assertEqual([x["name"] for x in drop.whole_files()], [NAME, "elsewhere.bbl"])
        f.unlink()
        self.assertEqual([x["name"] for x in drop.whole_files()], ["elsewhere.bbl"])   # declared, and not here
        f.symlink_to(elsewhere)
        self.assertEqual(os.lstat(f).st_size, len(long))                     # the declared length, and not the file
        self.assertEqual([x["name"] for x in drop.whole_files()], ["elsewhere.bbl"])
        self.assertIsNone(drop.file_stamp(f))
        self.assertIsNone(prepare.prepare(DEV, B, NAME))                     # nor is it prepared
        self.assertEqual(self.files(self.cache), [])

    def test_the_paths_are_built_from_checked_names(self):
        self.assertEqual(drop.prep(DEV, B, NAME), self.cache / "prep" / DEV / B / NAME)
        self.assertEqual(drop.staged_file(DEV, B, NAME), (self.staged(), None))
        for device, batch, name in (("..", B, NAME), (DEV, "..", NAME), (DEV, B, ".."), (DEV, B, "a/b.bbl"), ("d012345678/", B, NAME), (None, B, NAME)):
            with self.subTest(device=device, batch=batch, name=name), self.assertRaises(ValueError):
                drop.prep(device, batch, name)
            with self.subTest(staged=(device, batch, name)), self.assertRaises(ValueError):
                drop.staged_file(device, batch, name)
            with self.subTest(cleared=(device, batch, name)), self.assertRaises(ValueError):
                drop.unprepare(device, batch) if name == NAME else drop.unprepare(device, batch, name)
            with self.subTest(settled=(device, batch)), self.assertRaises(ValueError):
                drop.settle(device, batch) if name == NAME else drop.prep(device, batch, name)

    def test_the_lowest_batch_id_first_whoever_sent_it(self):
        self.put(NAME, LOG, LATER, DEV)
        self.put("b.bbl", LOG, B, OTHER)
        self.put("a.bbl", LOG, B, OTHER)
        self.assertEqual([(f["batch"], f["device"], f["name"]) for f in drop.whole_files()],
                         [(B, OTHER, "a.bbl"), (B, OTHER, "b.bbl"), (LATER, DEV, NAME)])

    def test_a_stamp_follows_the_file_through_a_rename_and_tells_another_file(self):
        f = self.put(NAME, LOG)
        was = drop.file_stamp(f)
        moved = f.with_name("moved.bbl")
        os.rename(f, moved)
        os.chmod(moved, 0o644)                                               # as ingest gives it to root: the bytes are the same
        self.assertEqual(drop.file_stamp(moved), was)
        st = os.lstat(moved)
        f.write_bytes(LOG)                                                   # the same bytes in another file
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertNotEqual(drop.file_stamp(f), was)
        moved.write_bytes(OTHER_LOG)                                         # the same file written again
        os.utime(moved, ns=(st.st_atime_ns, st.st_mtime_ns + 1))             # (a clock that is coarse would not show it by itself)
        self.assertNotEqual(drop.file_stamp(moved), was)
        os.utime(moved, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(drop.file_stamp(moved), was)                       # (what a whole staged file cannot be: written in place)
        with open(moved, "ab") as more:
            more.write(b"x")
        os.utime(moved, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertNotEqual(drop.file_stamp(moved), was)                    # longer


    def test_two_devices_under_one_batch_id(self):
        self.put("a.bbl", LOG, B, OTHER)
        self.put("b.bbl", LOG, B, DEV)
        self.assertEqual([(f["device"], f["batch"], f["name"]) for f in drop.whole_files()], [(DEV, B, "b.bbl"), (OTHER, B, "a.bbl")])   # a device's together

    def test_a_file_longer_than_it_was_declared_is_not_whole(self):
        f = self.put(NAME, LOG)
        f.write_bytes(LOG + b"more")                                         # no piece does this: something else wrote to it
        self.assertEqual(drop.whole_files(), [])
        self.assertIsNone(prepare.prepare(DEV, B, NAME))

    def test_a_look_at_what_is_whole_waits_for_a_change_to_the_staging(self):
        self.put(NAME, LOG)
        lock, staged, asked, looked, out = drop._meta, drop._all_staged, threading.Event(), threading.Event(), []

        class Meta:
            """The drop's lock, which says when it is asked for."""
            def __enter__(self):
                asked.set()
                lock.acquire()

            def __exit__(self, *exc):
                lock.release()

        def all_staged():
            looked.set()
            return staged()
        t = threading.Thread(target=lambda: out.append(drop.whole_files()), daemon=True)
        with mock.patch.object(drop, "_meta", Meta()), mock.patch.object(drop, "_all_staged", all_staged):
            with lock:
                t.start()
                self.assertTrue(asked.wait(5), "the look did not ask for the lock")   # it is at the lock now, however busy the machine
                self.assertFalse(looked.is_set(), "the staging was read without the lock")
            t.join(5)
        self.assertTrue(looked.is_set())
        self.assertEqual([f["name"] for f in out[0]], [NAME])


class PrepareTest(_Prep):
    def test_a_whole_log_is_decoded_into_the_prep_folder(self):
        f = self.put(NAME, LOG)
        self.assertEqual([x["name"] for x in prepare.waiting()], [NAME])
        said, rows = [], list(self.db.c.iterdump())
        rec = prepare.prepare(DEV, B, NAME, progress=said.append)
        self.assertEqual(rec, {"v": prepare.VERSION, "index": blackbox.INDEX_VERSION, "name": NAME, "stamp": self.stamp_of(f)})
        self.assertEqual(list(self.db.c.iterdump()), rows)                   # nothing written to the database
        self.assertEqual(self.tree(self.cache), [f"prep", f"prep/{DEV}", f"prep/{DEV}/{B}", f"prep/{DEV}/{B}/{NAME}", f"prep/{DEV}/{B}/{NAME}/arms",
                                                 f"prep/{DEV}/{B}/{NAME}/arms/arm-01.bin", f"prep/{DEV}/{B}/{NAME}/arms/arm-02.bin",
                                                 f"prep/{DEV}/{B}/{NAME}/arms/arms.json", f"prep/{DEV}/{B}/{NAME}/prep.json"])   # nothing in the cache's own arms/
        self.assertEqual(json.loads((self.prep() / "prep.json").read_text()), rec)
        idx = json.loads((self.prep() / "arms" / "arms.json").read_text())
        self.assertEqual((idx["v"], idx["file"], idx["stem"], [a["frames"] for a in idx["arms"]]), (blackbox.INDEX_VERSION, NAME, NAME[:-4], [40, 40]))
        self.assertEqual(said, [f"{NAME}: decoding arm 1/2", f"{NAME}: decoding arm 2/2"])
        self.assertEqual(prepare.waiting(), [])                              # and it is not prepared twice
        self.assertEqual(f.read_bytes(), LOG)                                # the staged file is only read

    def test_a_log_that_is_not_whole_is_not_prepared(self):
        drop.create(DEV, B, NAME, len(LOG))
        drop.append(DEV, B, NAME, 0, io.BytesIO(LOG[:30]), 30)
        self.assertIsNone(prepare.prepare(DEV, B, NAME))
        self.assertEqual(self.tree(self.cache), [])
        self.assertIsNone(prepare.prepare(DEV, B, "never-declared.bbl"))
        self.assertIsNone(prepare.prepare(DEV, LATER, NAME))                 # nor a batch that is not staged
        self.assertEqual(self.tree(self.cache), [])

    def test_a_sidecar_is_not_prepared(self):
        self.put("import.json", SIDECAR)
        self.assertIsNone(prepare.prepare(DEV, B, "import.json"))
        self.assertEqual((self.tree(self.cache), self.tree(self.data / "prep")), ([], []))

    def test_names_are_checked_before_a_path_is_built(self):
        self.put(NAME, LOG)
        for device, batch, name in (("../" + DEV, B, NAME), (DEV, "../" + B, NAME), (DEV, B, "../" + NAME), (DEV, B, "x/" + NAME), (DEV, ".", NAME)):
            with self.subTest(device=device, batch=batch, name=name), self.assertRaises(ValueError):
                prepare.prepare(device, batch, name)
        self.assertEqual(self.tree(self.cache), [])

    def test_a_log_taken_back_and_sent_again_while_it_was_decoded_leaves_nothing(self):
        first = self.stamp_of(self.put(NAME, LOG))
        real = blackbox.decode_into

        def decode(path, folder, progress=None):
            idx = real(path, folder, progress)
            drop.terminate(DEV, B, NAME)                                     # the device changed its mind meanwhile
            again = self.put(NAME, OTHER_LOG)
            os.utime(again, ns=(first[2], first[2] + 2_000_000_000))         # two seconds on: no clock is too coarse for that,
            self.assertNotEqual(self.stamp_of(again), first)                 # and a freed inode may well be handed straight back
            return idx
        with mock.patch.object(blackbox, "decode_into", decode):
            self.assertIsNone(prepare.prepare(DEV, B, NAME))
        self.assertEqual(self.tree(self.cache / "prep" / DEV / B), [])       # what was read is nobody's
        self.assertEqual([x["stamp"] for x in prepare.waiting()], [self.stamp_of(self.staged())])
        self.assertIsNotNone(prepare.prepare(DEV, B, NAME))                  # the file that is there now
        self.assertEqual(prepare.waiting(), [])

    def test_a_log_gone_while_it_was_decoded_leaves_nothing(self):
        self.put(NAME, LOG)
        self.put("other.bbl", LOG)
        real = blackbox.decode_into

        def decode(path, folder, progress=None):
            idx = real(path, folder, progress)
            drop.terminate(DEV, B, NAME)
            return idx
        with mock.patch.object(blackbox, "decode_into", decode):
            self.assertIsNone(prepare.prepare(DEV, B, NAME))
        self.assertFalse((self.cache / "prep").exists())                     # not a folder of it is left
        self.assertTrue(self.cache.is_dir())

    def test_what_was_prepared_for_another_file_under_the_name_does_not_count(self):
        f = self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        st = os.lstat(f)
        f.write_bytes(OTHER_LOG)                                             # as a file sent again is: other bytes, another time
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 1))
        self.assertEqual([x["name"] for x in prepare.waiting()], [NAME])
        rec = prepare.prepare(DEV, B, NAME)
        self.assertEqual(rec["stamp"], self.stamp_of(f))
        self.assertEqual(self.tree(self.prep()), ["arms", "arms/arm-01.bin", "arms/arm-02.bin", "arms/arms.json", "prep.json"])   # in place of the old
        self.assertEqual(prepare.waiting(), [])

    def test_a_log_the_decoder_cannot_read_is_noted_and_not_tried_again(self):
        f = self.put(NAME, LOG)

        def reader(path):
            raise RuntimeError(f"{path}: not a blackbox log")                # whatever the decoder raises
        with mock.patch.object(orangebox.reader, "Reader", reader):
            rec = prepare.prepare(DEV, B, NAME)
        self.assertEqual((rec["stamp"], rec["error"]), (self.stamp_of(f), f"RuntimeError: {NAME}: not a blackbox log"))   # by its name, not the server's folders
        self.assertEqual(self.tree(self.prep()), ["prep.json"])              # no arms: ingest decodes it, and says what it finds
        self.assertEqual(prepare.waiting(), [])
        self.put("long.bbl", LOG)
        with mock.patch.object(orangebox.reader, "Reader", mock.Mock(side_effect=ValueError("x" * 500))):
            self.assertEqual(len(prepare.prepare(DEV, B, "long.bbl")["error"]), 200)   # a line of it, not a page

        def wordy(path):
            raise ValueError("x" * 150 + f" cannot read {path} at all")
        self.put("wordy.bbl", LOG)
        with mock.patch.object(orangebox.reader, "Reader", wordy):                     # the path where the line is cut: taken out first
            self.assertEqual(prepare.prepare(DEV, B, "wordy.bbl")["error"], ("ValueError: " + "x" * 150 + " cannot read wordy.bbl at all")[:200])

    def test_a_preparation_cut_short_counts_as_none(self):
        self.put(NAME, LOG)
        real = blackbox._save
        n = []

        def save(meta, t, cols, path):
            real(meta, t, cols, path)
            n.append(path)
            if len(n) == 2:
                raise KeyboardInterrupt                                      # the child killed with its second arm written
        with mock.patch.object(blackbox, "_save", save), mock.patch.object(prepare.shutil, "rmtree"), self.assertRaises(KeyboardInterrupt):
            prepare.prepare(DEV, B, NAME)                                    # (a kill runs no cleanup: none runs here)
        left = [p.name for p in (self.cache / "prep" / DEV / B).iterdir()]
        self.assertEqual(len(left), 1)
        self.assertRegex(left[0], r"^\." + re.escape(NAME) + r"\.[a-z0-9_]{8}$")                  # its work folder, two arms in it
        self.assertEqual(self.files(self.cache / "prep" / DEV / B / left[0]), ["arms/arm-01.bin", "arms/arm-02.bin"])
        self.assertFalse(self.prep().exists())                               # what it left is not under the file's name
        self.assertEqual([x["name"] for x in prepare.waiting()], [NAME])
        self.commit(NAME)
        self.assertFalse(prepare.adopt(DEV, B, NAME, self.inbox / B / NAME))
        self.assertEqual(self.files(self.cache / "arms"), [])
        said = []
        ingest.process_batch(B, log=said.append)                             # and ingest decodes the log, as ever
        self.assertEqual(self.children, [("arms", NAME)])
        self.assertEqual([m for m in said if "ahead" in m or "prepared" in m], [])
        self.assertEqual(self.first_values(), [2.0, 3.0, 4.0])
        self.assertEqual(self.tree(self.cache / "prep"), [])                 # what the kill left went with the batch

    def test_an_empty_log_is_prepared_as_empty(self):
        drop.create(DEV, B, NAME, 0)
        rec = prepare.prepare(DEV, B, NAME)
        self.assertEqual(rec["stamp"][1], 0)
        idx = json.loads((self.prep() / "arms" / "arms.json").read_text())
        self.assertEqual((idx["arms"], idx["empty"]), ([], True))


    def test_a_log_named_in_capitals_is_prepared_and_taken(self):
        self.put("dump.BBL", LOG)
        self.assertEqual(prepare.prepare(DEV, B, "dump.BBL")["name"], "dump.BBL")
        self.commit("dump.BBL")
        said = []
        ingest.process_batch(B, log=said.append)
        self.assertEqual(self.children, [])
        self.assertIn(f"{B}: dump.BBL: decoded ahead", said)
        self.assertEqual(self.files(self.cache / "arms"), ["dump/arm-01.bin", "dump/arm-02.bin", "dump/arms.json"])

    def test_the_work_is_done_beside_where_it_ends_up(self):
        """In the batch's own prep folder, one rename away on one disk, under a name that says whose it is; and the
        record is in it before the arms are under the file's name."""
        self.put(NAME, LOG)
        seen, recorded = [], []
        decode, rename = blackbox.decode_into, os.rename

        def decoding(path, folder, progress=None):
            seen.append(folder)
            return decode(path, folder, progress)

        def renaming(src, dst):
            recorded.append((Path(src) / "prep.json").is_file())
            return rename(src, dst)
        with mock.patch.object(blackbox, "decode_into", decoding), mock.patch.object(prepare.os, "rename", renaming):
            prepare.prepare(DEV, B, NAME)
        work = seen[0].parent
        self.assertEqual((work.parent, seen[0].name), (self.cache / "prep" / DEV / B, "arms"))
        self.assertRegex(work.name, r"^\." + re.escape(NAME) + r"\.[a-z0-9_]{8}$")
        self.assertEqual(recorded, [True])
        self.assertEqual([p.name for p in (self.cache / "prep" / DEV / B).iterdir()], [NAME])     # and nothing of the work is left

    def test_a_commit_while_the_log_is_decoded_leaves_nothing(self):
        """The commit moves the file away under the decoder. What was read is not kept, and ingest decodes the log."""
        self.put(NAME, LOG)
        real = blackbox.decode_into

        def decode(path, folder, progress=None):
            self.commit(NAME)
            return real(path, folder, progress)
        with mock.patch.object(blackbox, "decode_into", decode):
            self.assertIsNone(prepare.prepare(DEV, B, NAME))
        self.assertEqual(self.tree(self.cache), [])
        said = []
        ingest.process_batch(B, log=said.append)
        self.assertEqual(self.children, [("arms", NAME)])
        self.assertNotIn(f"{B}: {NAME}: decoded ahead", said)
        self.assertEqual(self.first_values(), [2.0, 3.0, 4.0])

    def test_nothing_is_prepared_on_a_cache_disk_short_of_room(self):
        self.put(NAME, LOG)
        with mock.patch.object(prepare.shutil, "disk_usage", return_value=types.SimpleNamespace(free=1000)) as asked:
            with mock.patch.object(prepare, "PREP_MIN_FREE", 1001):
                self.assertFalse(prepare.room(NAME, 0))
                with self.assertRaises(prepare.NoRoom):                      # held back: said apart from "nothing to prepare"
                    prepare.prepare(DEV, B, NAME)
            self.assertEqual(self.tree(self.cache), [])                      # not a folder made for it
            asked.assert_called_with(Path(self.tmp.name))                    # asked of the disk the cache will be on, before it is there
            with mock.patch.object(drop, "CACHE_DIR", self.cache / "not" / "there" / "yet"), mock.patch.object(prepare, "PREP_MIN_FREE", 1000):
                self.assertTrue(prepare.room(NAME, 1 << 40))                 # the room kept free is there: just enough is enough, whatever the log's size
            asked.assert_called_with(Path(self.tmp.name))                    # however deep the folder that is not there
            with mock.patch.object(prepare, "PREP_MIN_FREE", 1000):
                self.assertIsNotNone(prepare.prepare(DEV, B, NAME))
                self.assertTrue(prepare.room(NAME, 0))
                asked.assert_called_with(self.cache)                         # and of the cache itself once it is there

    def test_a_batch_folder_that_went_under_the_run_is_made_again(self):
        """Another file of the batch taken back just then takes the batch's folder with its last (drop._prune): the
        run makes it again, once, and the file is not failed for it."""
        self.put(NAME, LOG)
        real, went = tempfile.mkdtemp, []

        def mkdtemp(prefix=None, dir=None):
            if len(went) < self.goes:
                went.append(dir)
                os.rmdir(dir)                                                # as the prune does, between the two
            return real(prefix=prefix, dir=dir)
        with mock.patch.object(prepare.tempfile, "mkdtemp", mkdtemp):
            self.goes = 1
            self.assertEqual(prepare.prepare(DEV, B, NAME)["name"], NAME)
            self.assertEqual(prepare.waiting(), [])
            drop.unprepare(DEV, B, NAME)
            self.goes = 3                                                    # again and again: something else is wrong
            with self.assertRaises(FileNotFoundError):
                prepare.prepare(DEV, B, NAME)
        self.assertEqual(len(went), 3)                                       # the one of the first run, and two
        self.assertEqual(self.files(self.cache), [])
        made, gone = Path.mkdir, []

        def mkdir(path, *a, **k):
            if path == self.prep().parent and not gone:                      # the device's folder went as this one was being made in it
                gone.append(path)
                raise FileNotFoundError(2, "No such file or directory", str(path))
            return made(path, *a, **k)
        with mock.patch.object(Path, "mkdir", mkdir):
            self.assertEqual(prepare.prepare(DEV, B, NAME)["name"], NAME)
        self.assertEqual((len(gone), prepare.waiting()), (1, []))

    def test_a_disk_that_fills_under_the_decode_says_nothing_of_the_file(self):
        """No room left in the middle of the work is the disk's failure, and said as one held back for room is:
        nothing is left, nothing is noted with the file, and it waits as before. Any other error of the decode is
        the file's, as ever."""
        self.put(NAME, LOG)

        def full(path, folder, progress=None):
            folder.mkdir(parents=True)
            (folder / "arm-01.bin").write_bytes(b"half")
            raise OSError(self.errno, os.strerror(self.errno))
        with mock.patch.object(blackbox, "decode_into", full):
            for self.errno in (errno.ENOSPC, errno.EDQUOT):
                with self.subTest(errno=self.errno):
                    with self.assertRaises(prepare.NoRoom):
                        prepare.prepare(DEV, B, NAME)
                    self.assertEqual(self.tree(self.cache), [])
                    self.assertEqual([f["name"] for f in prepare.waiting()], [NAME])
            self.errno = errno.EIO
            self.assertEqual(prepare.prepare(DEV, B, NAME)["error"], "OSError: [Errno 5] Input/output error")
        self.assertEqual(self.tree(self.prep()), ["prep.json"])
        self.assertEqual(prepare.waiting(), [])

    def test_a_disk_that_is_full_before_or_after_the_decode_says_nothing_of_the_file_either(self):
        """The work folder that cannot be made and the record that cannot be written for want of room are the
        disk's too. Another error there is raised as it is."""
        self.put(NAME, LOG)
        for self.errno, want in ((errno.ENOSPC, prepare.NoRoom), (errno.EDQUOT, prepare.NoRoom), (errno.EACCES, PermissionError)):
            def refused(*a, **k):
                raise OSError(self.errno, os.strerror(self.errno))
            with self.subTest(at="the work folder", errno=self.errno), mock.patch.object(prepare.tempfile, "mkdtemp", refused):
                with self.assertRaises(want):
                    prepare.prepare(DEV, B, NAME)
                self.assertEqual(self.files(self.cache), [])
            with self.subTest(at="the record", errno=self.errno), mock.patch.object(prepare.json, "dumps", refused):
                with self.assertRaises(want):
                    prepare.prepare(DEV, B, NAME)
                self.assertEqual(self.tree(self.cache), [])
        self.assertEqual([f["name"] for f in prepare.waiting()], [NAME])

    def test_what_was_prepared_under_another_version_waits_again(self):
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        rec = json.loads((self.prep() / "prep.json").read_text())
        for old in ({"v": prepare.VERSION + 1}, {"index": blackbox.INDEX_VERSION - 1}, {"index": None}):
            with self.subTest(old=old):
                (self.prep() / "prep.json").write_text(json.dumps(rec | old))
                self.assertEqual([f["name"] for f in prepare.waiting()], [NAME])
        (self.prep() / "prep.json").write_text(json.dumps(rec))
        self.assertEqual(prepare.waiting(), [])

    def test_what_a_killed_run_left_goes_with_its_file(self):
        """A run that was killed leaves its work folder. It counts for nothing, another run works beside it, and it
        goes when its file is taken back, though the batch has other files; with the batch's last file, whatever is
        left of the batch's goes."""
        batch = self.cache / "prep" / DEV / B
        self.put(NAME, LOG)
        self.put("other.bbl", OTHER_LOG)
        left = batch / f".{NAME}.ab_d1234"
        (left / "arms").mkdir(parents=True)
        (left / "arms" / "arm-01.bin").write_bytes(b"half")
        near = batch / f".{NAME}.abcdefgh.bbl.ab_d1234"                       # another file's, whose name begins as this one's work does
        near.mkdir()
        self.assertEqual([f["name"] for f in prepare.waiting()], [NAME, "other.bbl"])
        self.assertIsNotNone(prepare.prepare(DEV, B, NAME))
        self.assertTrue(left.is_dir())
        drop.terminate(DEV, B, NAME)
        self.assertEqual([p.name for p in batch.iterdir()], [near.name])
        drop.terminate(DEV, B, "other.bbl")
        self.assertFalse((self.cache / "prep").exists())
        odd = "dump (1.bbl"                                                  # a file's name is no pattern
        (self.cache / "prep" / DEV / LATER / f".{odd}.ab_d1234").mkdir(parents=True)
        drop.unprepare(DEV, LATER, odd)
        self.assertFalse((self.cache / "prep").exists())

    def test_a_preparation_the_server_gave_up_on_is_noted_as_failed(self):
        f = self.put(NAME, LOG)
        left = self.cache / "prep" / DEV / B / f".{NAME}.ab_d1234"
        left.mkdir(parents=True)
        prepare.failed(DEV, B, NAME, self.stamp_of(f), "the decode took over 300 s " + "x" * 300)
        rec = json.loads((self.prep() / "prep.json").read_text())
        self.assertEqual(rec, {"v": prepare.VERSION, "index": blackbox.INDEX_VERSION, "name": NAME, "stamp": self.stamp_of(f),
                               "error": ("the decode took over 300 s " + "x" * 300)[:200]})
        self.assertFalse(left.exists())                                      # what the child left of its work
        self.assertEqual(prepare.waiting(), [])                              # not tried again, by this server or the next
        self.commit(NAME)
        ingest.process_batch(B, log=lambda m: None)
        self.assertEqual(self.children, [("arms", NAME)])                    # ingest decodes it, as ever
        self.put(NAME, LOG, LATER)
        prepare.failed(DEV, LATER, NAME, [1, 2, 3], "killed")                # of a file that is not that one any more: nothing
        prepare.failed(DEV, "20261011-120000-ef56", NAME, [1, 2, 3], "killed")   # nor of one that is gone
        self.assertEqual(self.tree(self.cache / "prep"), [])
        g = self.staged(batch=LATER)
        with mock.patch.object(Path, "write_text", side_effect=OSError("the batch went just now")):
            prepare.failed(DEV, LATER, NAME, self.stamp_of(g), "killed")     # the note that cannot be left is no error
        self.assertEqual(self.tree(self.cache / "prep"), [])


class AdoptTest(_Prep):
    def test_ingest_takes_what_was_decoded_ahead(self):
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        prepared = {p.name: p.read_bytes() for p in (self.prep() / "arms").iterdir()}
        self.commit(NAME)
        self.assertEqual(len(self.tree(self.prep())), 5)                     # the commit leaves it where it is
        said = []
        r = ingest.process_batch(B, log=said.append)
        self.assertEqual(r["logs"], [NAME])
        self.assertEqual(self.children, [])                                  # no decode child: the arms were there
        self.assertEqual({p.name: p.read_bytes() for p in (self.cache / "arms" / NAME[:-4]).iterdir()}, prepared)
        self.assertEqual(blackbox.index_bbl(NAME, cached_only=True)["file"], NAME)
        self.assertEqual(self.first_values(), [2.0, 3.0, 4.0])
        self.assertEqual(self.tree(self.cache / "prep"), [])                 # and nothing of the batch is left prepared
        self.assertIn(f"{B}: {NAME}: decoded ahead", said)
        self.assertEqual(self.db.batch(B)["status"], "done")

    def test_prepared_or_not_the_cache_and_the_record_are_the_same(self):
        def run(ahead: bool):
            for d in (self.cache, self.blackbox):
                if d.exists():
                    __import__("shutil").rmtree(d)
            batch = B if ahead else LATER
            self.put(NAME, LOG, batch)
            if ahead:
                prepare.prepare(DEV, batch, NAME)
            self.commit(NAME, batch=batch)
            ingest.process_batch(batch, log=lambda m: None)
            row = self.db.batch(batch)
            return ({str(p.relative_to(self.cache)): p.read_bytes() for p in sorted(self.cache.rglob("*")) if p.is_file()},
                    (row["status"], row["session"], row["result"], row["error"]))
        with_it, without = run(True), run(False)
        self.assertEqual(self.children, [("arms", NAME)])                    # the second run decoded, the first did not
        self.assertEqual(sorted(with_it[0]), [f"arms/{NAME[:-4]}/arm-01.bin", f"arms/{NAME[:-4]}/arm-02.bin", f"arms/{NAME[:-4]}/arms.json"])
        self.assertEqual(with_it, without)

    def test_another_file_than_the_one_prepared_is_decoded_by_ingest(self):
        """The three things a stamp is: each alone tells the file ingest took from the one that was prepared."""
        def another_file(f):
            st = os.lstat(f)
            held = f.with_name("held.bbl")
            os.link(f, held)                                                 # the old file lives on under another name while the
            f.unlink()                                                       # new one is made: its inode cannot be handed back
            f.write_bytes(OTHER_LOG)
            os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
            held.unlink()

        def written_again(f):
            st = os.lstat(f)
            f.write_bytes(OTHER_LOG)
            os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 1))

        def longer(f):
            st = os.lstat(f)
            with open(f, "ab") as more:
                more.write(b"\x09")
            os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
        for i, change in enumerate((another_file, longer, written_again)):          # as a stamp lists them: which file, how long, when written
            with self.subTest(change=change.__name__):
                batch, name = f"20261011-10000{i}-ab12", f"log{i}.bbl"
                f = self.put(name, LOG, batch)
                rec = prepare.prepare(DEV, batch, name)
                change(f)
                self.assertEqual([a != b for a, b in zip(self.stamp_of(f), rec["stamp"])], [j == i for j in range(3)])   # that part, and no other
                lengths = self.staging / DEV / batch / "lengths.json"
                lengths.write_text(json.dumps({name: f.stat().st_size}))
                self.commit(name, batch=batch)
                del self.children[:]
                said = []
                ingest.process_batch(batch, log=said.append)
                self.assertEqual(self.children, [("arms", name)])            # decoded as ever, from the file that came
                self.assertEqual([m for m in said if "ahead" in m or "prepared" in m], [])   # a plain "not that file": nothing to say
                self.assertEqual(self.first_values(name)[0], float((self.blackbox / name).read_bytes()[len(HEAD)] + 1))
                self.assertEqual(self.tree(self.cache / "prep"), [])         # and what was prepared is gone all the same

    def test_a_log_filed_under_another_name_is_decoded_by_ingest(self):
        """blackbox/ holds another log by that name: the new one is filed with a counter, and the arms decoded ahead
        carry the name it came under. The other log's arms stay what they are."""
        self.blackbox.mkdir(parents=True)
        (self.blackbox / NAME).write_bytes(OTHER_LOG + b"longer")
        blackbox.index_bbl(NAME)
        theirs = {p.name: p.read_bytes() for p in (self.cache / "arms" / NAME[:-4]).iterdir()}
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        self.commit(NAME)
        ingest.process_batch(B, log=lambda m: None)
        filed = NAME[:-4] + "-2.bbl"
        self.assertEqual(self.children, [("arms", filed)])
        self.assertEqual({p.name: p.read_bytes() for p in (self.cache / "arms" / NAME[:-4]).iterdir()}, theirs)
        self.assertEqual(self.first_values(filed), [2.0, 3.0, 4.0])
        self.assertEqual(self.tree(self.cache / "prep"), [])

    def test_a_log_a_run_stopped_on_is_taken_by_the_retry_with_what_was_prepared(self):
        """A run that stops between a log's take and its name in blackbox/ leaves the log on root's side of the
        batch. The retry files it from there, and it is still the file that was prepared."""
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        self.commit(NAME)
        with mock.patch.object(ingest, "_to_blackbox", side_effect=OSError(errno.EIO, "no")), self.assertRaises(OSError):
            ingest.process_batch(B, log=lambda m: None)
        self.assertEqual(self.files(self.data / "originals"), [f".ingest/{B}/logs/{NAME}"])
        self.assertEqual(len(self.tree(self.prep())), 5)                     # a batch that failed there keeps it
        said = []
        self.assertEqual(ingest.process_batch(B, log=said.append)["logs"], [NAME])
        self.assertEqual(self.children, [])
        self.assertIn(f"{B}: {NAME}: decoded ahead", said)
        self.assertEqual(self.first_values(), [2.0, 3.0, 4.0])
        self.assertEqual(self.tree(self.cache / "prep"), [])

    def test_every_prepared_log_of_a_batch_is_taken(self):
        """Two logs in one batch, both decoded ahead: both are taken, and what was prepared goes after the last."""
        self.put("a.bbl", LOG)
        self.put("b.bbl", OTHER_LOG)
        prepare.prepare(DEV, B, "a.bbl")
        prepare.prepare(DEV, B, "b.bbl")
        self.commit("a.bbl", "b.bbl")
        said = []
        self.assertEqual(ingest.process_batch(B, log=said.append)["logs"], ["a.bbl", "b.bbl"])
        self.assertEqual(self.children, [])
        self.assertEqual([m for m in said if "ahead" in m or "prepared" in m], [f"{B}: a.bbl: decoded ahead", f"{B}: b.bbl: decoded ahead"])
        self.assertEqual((self.first_values("a.bbl"), self.first_values("b.bbl")), ([2.0, 3.0, 4.0], [102.0, 103.0, 104.0]))
        self.assertEqual(self.tree(self.cache / "prep"), [])

    def test_one_of_two_logs_sent_again_is_decoded_and_the_other_taken(self):
        self.put("b.bbl", OTHER_LOG)
        f = self.put("a.bbl", LOG)
        prepare.prepare(DEV, B, "a.bbl")
        prepare.prepare(DEV, B, "b.bbl")
        st = os.lstat(f)
        f.write_bytes(OTHER_LOG)                                             # the first of the two, as one sent again is
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 1))
        self.commit("a.bbl", "b.bbl")
        said = []
        self.assertEqual(ingest.process_batch(B, log=said.append)["logs"], ["a.bbl", "b.bbl"])
        self.assertEqual(self.children, [("arms", "a.bbl")])
        self.assertEqual([m for m in said if "ahead" in m or "prepared" in m], [f"{B}: b.bbl: decoded ahead"])   # the one after it all the same
        self.assertEqual((self.first_values("a.bbl"), self.first_values("b.bbl")), ([102.0, 103.0, 104.0], [102.0, 103.0, 104.0]))
        self.assertEqual(self.tree(self.cache / "prep"), [])

    def test_a_log_a_run_stopped_on_and_one_it_never_reached_are_both_taken(self):
        """The retry meets the log the run before stopped on first, on root's side, and then the one still in the
        inbox: what was prepared is there for both."""
        self.put("a.bbl", LOG)
        self.put("b.bbl", OTHER_LOG)
        prepare.prepare(DEV, B, "a.bbl")
        prepare.prepare(DEV, B, "b.bbl")
        self.commit("a.bbl", "b.bbl")
        with mock.patch.object(ingest, "_to_blackbox", side_effect=OSError(errno.EIO, "no")), self.assertRaises(OSError):
            ingest.process_batch(B, log=lambda m: None)
        self.assertEqual(self.files(self.data / "originals"), [f".ingest/{B}/logs/a.bbl"])
        self.assertTrue((self.inbox / B / "b.bbl").is_file())
        said = []
        self.assertEqual(ingest.process_batch(B, log=said.append)["logs"], ["a.bbl", "b.bbl"])
        self.assertEqual(self.children, [])
        self.assertEqual([m for m in said if "ahead" in m or "prepared" in m], [f"{B}: a.bbl: decoded ahead", f"{B}: b.bbl: decoded ahead"])
        self.assertEqual(self.tree(self.cache / "prep"), [])

    def test_the_same_dump_again_with_no_arms_in_the_cache_is_decoded_by_ingest(self):
        """blackbox/ holds the dump already, byte for byte, and the cache nothing of it. The log that is kept is the
        one that was there: another file than the one prepared, which only the stamp can tell here."""
        self.blackbox.mkdir(parents=True)
        (self.blackbox / NAME).write_bytes(LOG)
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        self.commit(NAME)
        said = []
        self.assertEqual(ingest.process_batch(B, log=said.append)["logs"], [NAME])
        self.assertEqual(self.children, [("arms", NAME)])
        self.assertEqual([m for m in said if "ahead" in m or "prepared" in m], [])
        self.assertEqual(sorted(p.name for p in self.blackbox.iterdir()), [NAME])
        self.assertEqual(self.tree(self.cache / "prep"), [])

    def test_the_same_dump_again_keeps_the_arms_it_has(self):
        """The log that is there already, byte for byte, is the one kept: another file than the one prepared, and
        its arms are the cache's."""
        def arms():
            return {p.name: p.stat().st_ino for p in (self.cache / "arms" / NAME[:-4]).iterdir()}
        self.blackbox.mkdir(parents=True)
        (self.blackbox / NAME).write_bytes(LOG)
        blackbox.index_bbl(NAME)
        theirs, said = arms(), []
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        self.commit(NAME)
        self.assertEqual(ingest.process_batch(B, log=said.append)["logs"], [NAME])
        self.assertEqual(self.children, [])
        self.assertEqual(arms(), theirs)                                     # the files that were there (and no child made them again)
        self.assertEqual([m for m in said if "ahead" in m or "prepared" in m], [])
        self.assertEqual(sorted(p.name for p in self.blackbox.iterdir()), [NAME])
        self.assertEqual(self.tree(self.cache / "prep"), [])

    def test_what_the_cache_holds_under_the_name_counts_as_without_preparing(self):
        """An index under the log's name is what index_bbl goes by, prepared or not (a log whose name differs in its
        ending's case only shares it, and those arms are that log's): what was prepared does not replace it."""
        old = self.cache / "arms" / NAME[:-4]
        old.mkdir(parents=True)
        (old / "arm-09.bin").write_bytes(b"of the log that is there")
        (old / "arms.json").write_text(json.dumps({"v": blackbox.INDEX_VERSION, "file": NAME[:-4] + ".BBL", "stem": NAME[:-4], "arms": []}))
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        self.commit(NAME)
        ingest.process_batch(B, log=lambda m: None)
        self.assertEqual(self.children, [])                                  # as without: the index is there, nothing is decoded
        self.assertEqual(self.tree(old), ["arm-09.bin", "arms.json"])
        self.assertEqual((old / "arm-09.bin").read_bytes(), b"of the log that is there")
        self.assertEqual(self.tree(self.cache / "prep"), [])

    def test_what_a_decode_cut_short_or_an_older_version_left_is_replaced(self):
        for i, index in enumerate((None, json.dumps({"v": blackbox.INDEX_VERSION - 1, "file": "x", "arms": []}), "{", "[]")):
            with self.subTest(index=index):
                batch, name = f"20261011-10000{i}-ab12", f"log{i}.bbl"
                old = self.cache / "arms" / name[:-4]
                old.mkdir(parents=True)
                (old / "arm-09.bin").write_bytes(b"left behind")
                if index is not None:
                    (old / "arms.json").write_text(index)
                self.put(name, LOG, batch)
                prepare.prepare(DEV, batch, name)
                self.commit(name, batch=batch)
                del self.children[:]
                ingest.process_batch(batch, log=lambda m: None)
                self.assertEqual(self.children, [])
                self.assertEqual(self.tree(old), ["arm-01.bin", "arm-02.bin", "arms.json"])
                self.assertEqual(self.first_values(name), [2.0, 3.0, 4.0])

    def test_arms_that_cannot_be_moved_are_decoded_by_ingest(self):
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        self.commit(NAME)
        real = os.rename

        def rename(src, dst):
            if Path(dst).parent == self.cache / "arms":
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real(src, dst)
        said = []
        with mock.patch.object(blackbox.os, "rename", rename):
            with self.assertRaises(OSError):                                 # not a silent "no": a cache set up so
                blackbox.adopt(self.prep() / "arms", self.inbox / B / NAME)  # that it can never take them shows
            ingest.process_batch(B, log=said.append)
        self.assertEqual(self.children, [("arms", NAME)])                    # the batch does not fail for it
        self.assertEqual(self.db.batch(B)["status"], "done")
        self.assertIn(f"{B}: what was prepared is left aside: OSError: [Errno 18] Invalid cross-device link", said)   # and its log says why
        self.assertEqual(self.first_values(), [2.0, 3.0, 4.0])
        self.assertEqual(self.tree(self.cache / "prep"), [])

    def test_a_decode_of_another_version_is_not_taken(self):
        for what, change in (("the index's", lambda: self.rewrite(self.prep() / "arms" / "arms.json", v=blackbox.INDEX_VERSION - 1)),
                             ("the record's", lambda: self.rewrite(self.prep() / "prep.json", v=prepare.VERSION + 1)),
                             ("a failed one", lambda: self.rewrite(self.prep() / "prep.json", error="ValueError: no"))):
            with self.subTest(what=what):
                f = self.put(NAME, LOG)
                prepare.prepare(DEV, B, NAME)
                change()
                self.assertFalse(prepare.adopt(DEV, B, NAME, f))
                self.assertEqual(self.files(self.cache / "arms"), [])
                drop.terminate(DEV, B, NAME)

    def rewrite(self, f: Path, **changed) -> None:
        f.write_text(json.dumps(json.loads(f.read_text()) | changed))

    def test_a_log_that_is_not_where_it_was_taken_to_is_not_adopted(self):
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        self.assertFalse(prepare.adopt(DEV, B, NAME, self.blackbox / NAME))
        self.assertEqual(self.files(self.cache / "arms"), [])

    def test_a_record_that_cannot_be_read_is_none(self):
        f = self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        for text in ("{", "[1, 2]", json.dumps({"v": prepare.VERSION, "name": NAME, "stamp": "abc"}), json.dumps({"v": prepare.VERSION, "name": NAME}), "\xff\xfe"):
            with self.subTest(text=text):
                (self.prep() / "prep.json").write_bytes(text.encode("latin-1"))
                self.assertFalse(prepare.adopt(DEV, B, NAME, f))
                self.assertEqual([x["name"] for x in prepare.waiting()], [NAME])
        self.assertEqual(self.files(self.cache / "arms"), [])

    def test_a_batch_put_there_by_hand_has_nothing_prepared(self):
        """A folder put into the inbox by hand: no device, nothing staged, and ingest as it was."""
        d = self.inbox / "20261011-120000-push"
        d.mkdir(parents=True)
        (d / NAME).write_bytes(LOG)
        (d / "import.json").write_bytes(SIDECAR)
        (d / ".done").write_text(json.dumps({"files": {NAME: len(LOG), "import.json": len(SIDECAR)}}))
        said = []
        with mock.patch.object(prepare, "adopt", wraps=prepare.adopt) as adopt, mock.patch.object(prepare, "clear", wraps=prepare.clear) as clear:
            ingest.process_batch(d.name, log=said.append)
        adopt.assert_not_called()                                            # nothing is asked of what is prepared: a batch
        clear.assert_not_called()                                            # without a device has no folder there to name
        self.assertEqual([m for m in said if "ahead" in m or "prepared" in m], [])
        self.assertEqual(self.children, [("arms", NAME)])
        self.assertEqual(self.first_values(), [2.0, 3.0, 4.0])


    def test_nothing_about_what_was_prepared_costs_a_batch_its_log(self):
        """What was prepared is a cache: whatever goes wrong with taking it or clearing it is said, and the batch goes
        on as without it. Its log is recorded before any of that: one moved and not recorded no retry would find."""
        for i, step in enumerate(("adopt", "clear")):
            with self.subTest(step=step):
                batch, name = f"20261011-10000{i}-ab12", f"log{i}.bbl"
                self.put(name, LOG, batch)
                prepare.prepare(DEV, batch, name)
                self.commit(name, batch=batch)
                said, recorded = [], []
                del self.children[:]

                def gone(*a):
                    recorded.append(name in self.db.load(self.db.batch(batch)["session"])["blackbox"])
                    raise RuntimeError("the cache is gone")
                with mock.patch.object(prepare, step, side_effect=gone):
                    r = ingest.process_batch(batch, log=said.append)
                row = self.db.batch(batch)
                self.assertEqual(recorded, [True])                           # the log's record was there before this was tried
                self.assertEqual((row["status"], row["error"], r["logs"]), ("done", None, [name]))
                self.assertEqual(self.db.load(row["session"])["blackbox"][-1], name)
                self.assertEqual(self.children, [("arms", name)] if step == "adopt" else [])
                self.assertIn(f"{batch}: what was prepared is left aside: RuntimeError: the cache is gone", said)
                self.assertEqual(self.first_values(name), [2.0, 3.0, 4.0])

    def test_a_cache_that_cannot_take_the_arms_says_so_and_leaves_them(self):
        f = self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        with mock.patch.object(blackbox, "cache", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaises(OSError):                                 # ingest's `ahead` says it in the batch's log
                prepare.adopt(DEV, B, NAME, f)
        self.assertEqual(len(self.tree(self.prep())), 5)                     # as it was

    def test_a_name_that_is_no_slot_of_the_cache_is_not_adopted(self):
        """A log called "..bbl" has the stem ".": its slot would be the arms folder itself, every log's. No name a
        device may send gets here (a leading dot is refused); the cache's side holds by itself."""
        self.blackbox.mkdir(parents=True)
        (self.blackbox / NAME).write_bytes(OTHER_LOG)
        blackbox.index_bbl(NAME)
        theirs = self.tree(self.cache / "arms")
        for name in ("..bbl", "...bbl"):
            with self.subTest(name=name):
                folder = Path(self.tmp.name) / "made" / name
                folder.mkdir(parents=True)
                (folder / "arms.json").write_text(json.dumps({"v": blackbox.INDEX_VERSION, "file": name, "arms": []}))
                self.assertFalse(blackbox.adopt(folder, self.blackbox / name))
                self.assertEqual(self.tree(self.cache / "arms"), theirs)
                self.assertTrue(folder.is_dir())

    def test_a_record_without_a_stamp_vouches_for_nothing(self):
        """What is no plain file has no stamp, and a record may say none: the two are not "the same file"."""
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        self.rewrite(self.prep() / "prep.json", stamp=None)
        (self.blackbox / NAME).mkdir(parents=True)                           # by the log's name, and no file
        self.assertFalse(prepare.adopt(DEV, B, NAME, self.blackbox / NAME))
        self.assertEqual(self.files(self.cache / "arms"), [])
        self.assertEqual(len(self.tree(self.prep())), 5)


class CleanupTest(_Prep):
    def test_a_file_taken_back_takes_what_was_prepared_for_it(self):
        self.put(NAME, LOG)
        self.put("other.bbl", OTHER_LOG)
        prepare.prepare(DEV, B, NAME)
        prepare.prepare(DEV, B, "other.bbl")
        drop.terminate(DEV, B, NAME)
        self.assertEqual([p.name for p in (self.cache / "prep" / DEV / B).iterdir()], ["other.bbl"])
        drop.terminate(DEV, B, "other.bbl")                                  # the batch's last file
        self.assertFalse((self.cache / "prep").exists())                     # the folders above it with their last,
        self.assertTrue(self.cache.is_dir())                                 # up to the cache itself

    def test_a_batch_nobody_finishes_takes_it_along(self):
        self.put(NAME, LOG)
        self.put(NAME, LOG, LATER, OTHER)
        prepare.prepare(DEV, B, NAME)
        prepare.prepare(OTHER, LATER, NAME)
        old = (self.staging / DEV / B).stat().st_mtime - 8 * 86400
        for p in (self.staging / DEV / B, *(self.staging / DEV / B).rglob("*")):
            os.utime(p, (old, old))
        self.assertEqual(drop.expire(log=lambda m: None), [f"{DEV}/{B}"])
        self.assertEqual(self.tree(self.cache / "prep"), [OTHER, f"{OTHER}/{LATER}", f"{OTHER}/{LATER}/{NAME}", f"{OTHER}/{LATER}/{NAME}/arms",
                                                          f"{OTHER}/{LATER}/{NAME}/arms/arm-01.bin", f"{OTHER}/{LATER}/{NAME}/arms/arm-02.bin",
                                                          f"{OTHER}/{LATER}/{NAME}/arms/arms.json", f"{OTHER}/{LATER}/{NAME}/prep.json"])

    def test_what_was_prepared_for_nothing_that_is_left_goes_with_the_housekeeping(self):
        self.put(NAME, LOG)                                                  # staged: kept
        self.put(NAME, LOG, LATER)
        prepare.prepare(DEV, B, NAME)
        prepare.prepare(DEV, LATER, NAME)
        self.commit(NAME, batch=LATER)                                       # in the inbox, waiting its turn: kept
        gone = self.cache / "prep" / OTHER / "20261011-090000-zz99" / NAME   # neither staged nor in the inbox
        gone.mkdir(parents=True)
        (gone / "prep.json").write_text("{}")
        self.assertEqual(drop.expire(log=lambda m: None), [])
        self.assertEqual(sorted(p.name for p in (self.cache / "prep").iterdir()), [DEV])
        self.assertEqual(sorted(p.name for p in (self.cache / "prep" / DEV).iterdir()), [B, LATER])
        self.assertEqual(len(self.tree(self.prep(batch=LATER))), 5)

    def test_expire_without_anything_prepared(self):
        self.put(NAME, LOG)
        self.assertEqual(drop.expire(log=lambda m: None), [])
        self.assertFalse((self.cache / "prep").exists())

    def test_a_revoked_device_leaves_nothing_prepared(self):
        self.db.c.execute("INSERT INTO devices (id, name, token_hash, created_at) VALUES (?, 'phone', 'x', 'T')", (DEV,))
        self.put(NAME, LOG)
        self.put(NAME, LOG, LATER, OTHER)
        prepare.prepare(DEV, B, NAME)
        prepare.prepare(OTHER, LATER, NAME)
        drop.revoke(DEV)
        self.assertEqual([p.name for p in (self.cache / "prep").iterdir()], [OTHER])

    def test_what_the_commit_leaves_out_goes_with_the_batch(self):
        self.put(NAME, LOG)
        self.put("left-out.bbl", OTHER_LOG)
        prepare.prepare(DEV, B, NAME)
        prepare.prepare(DEV, B, "left-out.bbl")
        self.commit(NAME)                                                    # the manifest names one of the two
        ingest.process_batch(B, log=lambda m: None)
        self.assertEqual(self.tree(self.cache / "prep"), [])
        self.assertEqual(sorted(p.name for p in (self.cache / "arms").iterdir()), [NAME[:-4]])

    def test_a_batch_handed_in_without_its_logs_leaves_nothing_prepared(self):
        self.put(NAME, LOG, LATER)
        prepare.prepare(DEV, LATER, NAME)
        self.put("VID00001.mov", b"a clip", LATER)
        self.commit("VID00001.mov", batch=LATER)                             # the manifest names a clip and no log
        with mock.patch.object(ingest, "_triage", return_value=None) as clip:   # the clip is none of this test's: as one too short to keep
            ingest.process_batch(LATER, log=lambda m: None)
        clip.assert_called_once()
        self.assertEqual(self.db.batch(LATER)["status"], "done")
        self.assertEqual(self.tree(self.cache / "prep"), [])

    def test_the_housekeeping_that_meets_a_commit_keeps_what_was_prepared(self):
        """The staging is looked at first and the inbox after: a commit moves a batch from the one into the other, and
        a look the other way round can find it in neither."""
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        real, met = os.path.lexists, []

        def lexists(p):
            there = real(p)
            if Path(p) == self.inbox / B and not there and not met:          # once: the commit asks the same of the inbox
                met.append(p)
                self.commit(NAME)                                            # right after the inbox was looked at
            return there
        with mock.patch.object(drop.os.path, "lexists", lexists):
            self.assertEqual(drop.expire(log=lambda m: None), [])
        self.assertEqual(len(self.tree(self.prep())), 5)
        if not met:
            self.commit(NAME)                                                # the staging was looked at first: the commit comes after
        said = []
        ingest.process_batch(B, log=said.append)
        self.assertIn(f"{B}: {NAME}: decoded ahead", said)                   # and ingest takes what the housekeeping left
        self.assertEqual(self.children, [])

    def test_the_housekeeping_goes_batch_by_batch(self):
        """What was prepared for a batch that is gone goes, though its device has another one staged."""
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        (self.cache / "prep" / DEV / LATER / NAME).mkdir(parents=True)
        drop.expire(log=lambda m: None)
        self.assertEqual([p.name for p in (self.cache / "prep" / DEV).iterdir()], [B])

    def test_the_housekeeping_stands_what_it_does_not_know(self):
        """A stray file where a device's folder would be, a folder that goes while it is looked at, a link by a
        batch's name in the inbox: nothing is raised, and nothing goes that may be someone's."""
        self.put(NAME, LOG)
        prepare.prepare(DEV, B, NAME)
        stray = self.cache / "prep" / "notes.txt"
        stray.write_text("not a device")
        going = self.cache / "prep" / OTHER / LATER / NAME
        going.mkdir(parents=True)
        kept = self.cache / "prep" / DEV / LATER / NAME
        kept.mkdir(parents=True)
        self.inbox.mkdir(parents=True, exist_ok=True)
        (self.inbox / LATER).symlink_to(self.inbox / "nowhere")              # whatever it is: the name is not free
        listed = Path.iterdir

        def iterdir(d):
            if d == self.cache / "prep" / OTHER:
                shutil.rmtree(d)                                             # its device was revoked just now
            return listed(d)
        with mock.patch.object(Path, "iterdir", iterdir):
            self.assertEqual(drop.expire(log=lambda m: None), [])
        self.assertEqual(sorted(p.name for p in (self.cache / "prep").iterdir()), [DEV, "notes.txt"])
        self.assertTrue(kept.is_dir())
        self.assertEqual(len(self.tree(self.prep())), 5)

    def test_the_housekeeping_follows_no_link(self):
        """A link under prep/ is no folder of the sweep's: what it leads to stays, whatever the link is called. Under a
        device's own folder a link by a gone batch's name goes, itself and nothing behind it."""
        gone = "20261011-090000-zz99"
        elsewhere = self.data / "elsewhere"
        for d in (elsewhere / gone / NAME, elsewhere / "2026-10-04-motor-jitter-testing"):
            d.mkdir(parents=True)
            (d / "kept.bin").write_bytes(b"someone's")
        before = self.tree(elsewhere)
        prep = self.cache / "prep"
        (prep / DEV).mkdir(parents=True)
        (prep / OTHER).symlink_to(elsewhere)                                 # by a device's name
        (prep / "elsewhere").symlink_to(elsewhere)                           # and by none
        (prep / DEV / gone).symlink_to(elsewhere / gone)                     # by a batch's name, in a device's own folder
        self.assertEqual(drop.expire(log=lambda m: None), [])
        self.assertEqual(self.tree(elsewhere), before)
        self.assertEqual(sorted(p.name for p in prep.iterdir()), [OTHER, "elsewhere"])   # the device's folder went with its last

    def test_the_housekeeping_takes_only_what_is_named_as_its_own(self):
        """prep/<device>/<batch>/, real folders, by the names a device and a batch have: anything else under prep/
        is not known to be the sweep's, and stays."""
        gone = "20261011-090000-zz99"
        prep = self.cache / "prep"
        for d in (prep / "not-a-device" / gone / NAME, prep / DEV / "not-a-batch" / NAME, prep / DEV / gone / NAME):
            d.mkdir(parents=True)
        (prep / OTHER / gone).parent.mkdir()
        (prep / OTHER / gone).write_text("a file by a gone batch's name")
        drop.expire(log=lambda m: None)
        self.assertEqual(self.tree(prep), [DEV, f"{DEV}/not-a-batch", f"{DEV}/not-a-batch/{NAME}",
                                           "not-a-device", f"not-a-device/{gone}", f"not-a-device/{gone}/{NAME}"])


class BackgroundTest(_Prep):
    """The server's turn: one staged log decoded in a child, after the batches that are complete."""
    def setUp(self):
        super().setUp()
        from acroscope.server import jobs
        self.jobs = jobs
        self.ran = []
        self.cli = jobs._cli
        for p in (mock.patch.object(jobs, "_cli", lambda *a, **k: self.ran.append((a, k)) or self.child(*a)),
                  mock.patch.object(jobs, "_prepared", set()), mock.patch.object(jobs, "_no_room", set()),
                  mock.patch.object(jobs, "_twice", set())):
            p.start()
            self.addCleanup(p.stop)
        self.child = lambda *a: 0                                            # a child that ends without having done anything

    def test_one_staged_log_a_turn_in_a_child(self):
        self.put("a.bbl", LOG)
        self.put("b.bbl", OTHER_LOG)
        self.child = lambda cmd, device, batch, name: prepare.prepare(device, batch, name) and 0
        with mock.patch("builtins.print") as said:
            self.assertTrue(self.jobs.prepare_staged())
        self.assertEqual(self.ran, [(("prepare", DEV, B, "a.bbl"), {"said": True, "timeout": self.jobs.PREPARE_TIMEOUT})])   # what the child says goes into the log
        said.assert_called_once_with(f"prepare {B}/a.bbl", flush=True)
        self.assertEqual([x["name"] for x in prepare.waiting()], ["b.bbl"])
        with mock.patch("builtins.print"):
            self.assertTrue(self.jobs.prepare_staged())
            self.assertFalse(self.jobs.prepare_staged())                     # nothing left: no child
        self.assertEqual([a[3] for a, k in self.ran], ["a.bbl", "b.bbl"])
        self.assertEqual(prepare.waiting(), [])

    def test_a_file_whose_child_left_nothing_is_not_tried_turn_after_turn(self):
        f = self.put("a.bbl", LOG)
        self.put("b.bbl", LOG)
        with mock.patch("builtins.print"):
            for _ in range(3):
                self.jobs.prepare_staged()                                   # the child dies each time (killed, out of memory)
        self.assertEqual([a[3] for a, k in self.ran], ["a.bbl", "b.bbl"])    # each once, and the one behind it gets its turn
        st = os.lstat(f)
        f.write_bytes(OTHER_LOG)                                             # sent again: another file, another try
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 1))
        with mock.patch("builtins.print"):
            self.jobs.prepare_staged()
        self.assertEqual([a[3] for a, k in self.ran], ["a.bbl", "b.bbl", "a.bbl"])

    def test_the_batches_first_and_neither_stops_the_other(self):
        order = []
        with mock.patch.object(self.jobs, "ingest_pending", lambda: order.append("ingest")), \
                mock.patch.object(self.jobs, "prepare_staged", lambda: order.append("prepare")):
            self.jobs.inbox_turn()
        self.assertEqual(order, ["ingest", "prepare"])

        def broken():
            order.append("broken")
            raise RuntimeError("the disk is gone")                           # whatever it is
        for first, second, whose in ((broken, lambda: order.append("prepare"), "ingest"), (lambda: order.append("ingest"), broken, "prepare")):
            del order[:]
            with mock.patch.object(self.jobs, "ingest_pending", first), mock.patch.object(self.jobs, "prepare_staged", second), \
                    mock.patch("builtins.print") as said:
                self.jobs.inbox_turn()                                       # the loop's thread lives on
            self.assertEqual(len(order), 2)
            said.assert_called_once_with(f"{whose}: RuntimeError: the disk is gone", flush=True)

    def test_a_batch_committed_while_a_log_was_decoded_does_not_wait_a_turn(self):
        order = []
        for ran, turn in ((True, ["ingest", "prepare", "ingest"]), (False, ["ingest", "prepare"])):
            del order[:]
            with mock.patch.object(self.jobs, "ingest_pending", lambda: order.append("ingest")), \
                    mock.patch.object(self.jobs, "prepare_staged", lambda: order.append("prepare") or ran):
                self.jobs.inbox_turn()
            self.assertEqual(order, turn)

    def test_after_a_restart_what_is_prepared_is_not_prepared_again(self):
        self.put("a.bbl", LOG)
        prepare.prepare(DEV, B, "a.bbl")
        with mock.patch("builtins.print"):
            self.assertFalse(self.jobs.prepare_staged())                     # a new server: nothing tried by it yet, and nothing to do
        self.assertEqual(self.ran, [])

    def test_a_decode_that_does_not_end_well_is_noted_and_not_tried_again(self):
        """The child is given its time and stopped after it; one that ends with an error, or is killed, is the same.
        The file's record says so: the next server does not try it either."""
        def late(*a):
            raise subprocess.TimeoutExpired(a, self.jobs.PREPARE_TIMEOUT)
        for name, child, why in (("a.bbl", late, f"the decode took over {self.jobs.PREPARE_TIMEOUT} s"), ("b.bbl", lambda *a: -9, "the decode ended with -9")):
            with self.subTest(name=name):
                f = self.put(name, LOG)
                self.child = child
                with mock.patch("builtins.print") as said:
                    self.assertTrue(self.jobs.prepare_staged())
                self.assertEqual(self.ran[-1], (("prepare", DEV, B, name), {"said": True, "timeout": self.jobs.PREPARE_TIMEOUT}))
                said.assert_called_with(f"prepare {B}/{name}: {why}", flush=True)
                rec = json.loads((self.prep(name) / "prep.json").read_text())
                self.assertEqual((rec["stamp"], rec["error"]), (self.stamp_of(f), why))
                with mock.patch.object(self.jobs, "_prepared", set()), mock.patch("builtins.print"):
                    self.assertFalse(self.jobs.prepare_staged())             # the next server
        self.assertEqual(len(self.ran), 2)
        with mock.patch.object(self.jobs, "_run", return_value=0) as run:
            self.assertEqual(self.cli("prepare", DEV, B, "a.bbl", said=True, timeout=7), 0)
            self.assertEqual(run.call_args[0][0][1:], ["-m", "acroscope.cli", "prepare", DEV, B, "a.bbl"])
            self.assertEqual(run.call_args[0][1:], (True, 7))
            self.cli("housekeeping")
            self.assertEqual(run.call_args[0][1:], (False, None))            # every other child takes the time it takes

    def test_a_child_that_cannot_be_started_is_not_tried_every_turn(self):
        self.put("a.bbl", LOG)

        def child(*a):
            raise OSError("no more processes")
        self.child = child
        with mock.patch("builtins.print"):
            with self.assertRaises(OSError):
                self.jobs.prepare_staged()
            self.assertFalse(self.jobs.prepare_staged())
        self.assertEqual(len(self.ran), 1)

    def test_a_cache_disk_short_of_room_holds_it_back_and_the_log_says_so_once(self):
        with mock.patch.object(prepare, "PREP_MIN_FREE", 1 << 62), mock.patch("builtins.print") as said:
            self.assertFalse(self.jobs.prepare_staged())
            said.assert_not_called()                                         # nothing staged: nothing held back, nothing to say
            self.put("a.bbl", LOG)
            for _ in range(3):
                self.assertFalse(self.jobs.prepare_staged())
        self.assertEqual(self.ran, [])
        said.assert_called_once_with("prepare: the cache's disk is short of room, no staged log is decoded ahead", flush=True)
        with mock.patch("builtins.print"):
            self.assertTrue(self.jobs.prepare_staged())                      # room again: the log that was held back
        self.assertEqual([a[:4] for a, k in self.ran], [("prepare", DEV, B, "a.bbl")])
        with mock.patch.object(prepare, "PREP_MIN_FREE", 1 << 62), mock.patch("builtins.print") as said:
            self.assertFalse(self.jobs.prepare_staged())
            said.assert_not_called()                                         # short again, and nothing new is waiting
            self.put("b.bbl", OTHER_LOG)
            self.assertFalse(self.jobs.prepare_staged())
            self.assertFalse(self.jobs.prepare_staged())
            self.assertEqual(said.call_count, 1)                             # said again, once
            drop.terminate(DEV, B, "b.bbl")                                  # the log that was held back is taken back
            self.assertFalse(self.jobs.prepare_staged())
            self.put("c.bbl", OTHER_LOG)
            self.assertFalse(self.jobs.prepare_staged())
            self.assertEqual(said.call_count, 2)                             # another log held back is said for itself
        self.assertEqual(len(self.ran), 1)

    def test_short_of_room_is_said_again_once_a_log_got_room_between(self):
        """Held back, room for one of two logs, short again: the second time is its own, and said."""
        self.put("a.bbl", LOG)
        self.put("b.bbl", OTHER_LOG)
        self.child = lambda cmd, device, batch, name: prepare.prepare(device, batch, name) and 0
        with mock.patch("builtins.print") as said:
            with mock.patch.object(prepare, "PREP_MIN_FREE", 1 << 62):
                self.assertFalse(self.jobs.prepare_staged())
            self.assertTrue(self.jobs.prepare_staged())                      # a.bbl
            with mock.patch.object(prepare, "PREP_MIN_FREE", 1 << 62):
                self.assertFalse(self.jobs.prepare_staged())                 # b.bbl held back
                self.assertFalse(self.jobs.prepare_staged())
        short = mock.call("prepare: the cache's disk is short of room, no staged log is decoded ahead", flush=True)
        self.assertEqual(said.call_args_list, [short, mock.call(f"prepare {B}/a.bbl", flush=True), short])

    def test_the_bounds_are_the_ones_the_docs_give(self):
        page = (Path(__file__).resolve().parent.parent / "docs" / "ingest.md").read_text()
        self.assertEqual(self.jobs.PREPARE_TIMEOUT, 300)
        self.assertEqual(self.jobs.PREPARE_CLIP_TIMEOUT, 2100)
        self.assertIn("A log's decode may take 5 minutes, a clip's preparation 35 (`server.jobs.PREPARE_TIMEOUT`,\n  `PREPARE_CLIP_TIMEOUT`)", page)
        from acroscope import config
        if not os.environ.get("ACROSCOPE_PREP_MIN_FREE"):                    # the default, where nothing sets another
            self.assertEqual(config.PREP_MIN_FREE, 1 << 30)
        self.assertIn("less than `ACROSCOPE_PREP_MIN_FREE` free (1 GB)", page)
        self.assertEqual(self.jobs.PREPARE_MAX, 64 << 20)
        self.assertIn("A log over 64 MB (`server.jobs.PREPARE_MAX`) is not decoded ahead", page)

    def test_a_log_over_the_ceiling_is_left_to_ingest(self):
        """A log too long to be decoded within the turn's time is not started on: said once, the log behind it gets
        its turn, and ingest decodes it at the commit as it decodes every log."""
        self.put("a.bbl", LOG + b"\x01")                                    # a byte over
        self.put("b.bbl", LOG)                                               # just at it
        self.child = lambda cmd, device, batch, name: prepare.prepare(device, batch, name) and 0
        with mock.patch.object(self.jobs, "PREPARE_MAX", len(LOG)), mock.patch("builtins.print") as said:
            with mock.patch.object(prepare, "PREP_MIN_FREE", 1 << 62):
                self.assertFalse(self.jobs.prepare_staged())                 # the long one waits for no room; the one behind it does
            self.assertTrue(self.jobs.prepare_staged())
            for _ in range(3):
                self.assertFalse(self.jobs.prepare_staged())
        self.assertEqual([a[3] for a, k in self.ran], ["b.bbl"])
        self.assertEqual(said.call_args_list, [mock.call(f"prepare {B}/a.bbl: {len(LOG) + 1} bytes, over the {len(LOG)} a log is decoded ahead up to: left to ingest", flush=True),
                                               mock.call("prepare: the cache's disk is short of room, no staged log is decoded ahead", flush=True),
                                               mock.call(f"prepare {B}/b.bbl", flush=True)])
        self.assertEqual(self.tree(self.prep("a.bbl")), [])                  # nothing noted with the file
        self.commit("a.bbl", "b.bbl")
        said = []
        ingest.process_batch(B, log=said.append)
        self.assertEqual(self.children, [("arms", "a.bbl")])
        self.assertEqual([m for m in said if "ahead" in m or "prepared" in m], [f"{B}: b.bbl: decoded ahead"])

    def test_the_stack_can_set_the_room_kept_free(self):
        """The container gets the variables its compose file lists and no other: a setting that is not there cannot
        be set on the stack. Unset there it arrives empty, which is the default."""
        compose = (Path(__file__).resolve().parent.parent / "compose.yaml").read_text()
        self.assertIn("      ACROSCOPE_PREP_MIN_FREE: ${ACROSCOPE_PREP_MIN_FREE:-}\n", compose)

    def test_a_child_that_ended_well_is_one_tried_whatever_room_the_server_sees_then(self):
        """The child says by its exit when it was held back for room. One that ended well did its work or found none
        to do, and the disk being short after it (its own work may be what filled it) makes the file no one to
        start again: the loop goes on to the next file."""
        self.put("a.bbl", LOG)
        short = []

        def child(*a):
            short.append(mock.patch.object(prepare, "PREP_MIN_FREE", 1 << 62))   # the disk is short once the child has run
            short[0].start()
            self.addCleanup(short[0].stop)
            return 0
        self.child = child
        with mock.patch("builtins.print"):
            self.assertTrue(self.jobs.prepare_staged())
            self.assertFalse(self.jobs.prepare_staged())
            short[0].stop()
            self.assertFalse(self.jobs.prepare_staged())                     # room again: it was tried, and is not started again
        self.assertEqual([a[:4] for a, k in self.ran], [("prepare", DEV, B, "a.bbl")])

    def test_a_child_held_back_for_room_is_tried_again_whatever_the_server_sees_then(self):
        """The child says by its exit that it was held back for room. The server may find room again by the time it
        looks: the file is one held back all the same, not one tried, and nothing is noted with it."""
        self.put("a.bbl", LOG)
        self.child = lambda *a: prepare.HELD_BACK
        with mock.patch("builtins.print") as said:
            self.assertFalse(self.jobs.prepare_staged())
            said.assert_called_once_with(f"prepare {B}/a.bbl", flush=True)   # no failure said
            self.assertEqual(self.tree(self.cache), [])                      # and none noted
            self.child = lambda cmd, device, batch, name: prepare.prepare(device, batch, name) and 0
            self.assertTrue(self.jobs.prepare_staged())
        self.assertEqual([a[:4] for a, k in self.ran], [("prepare", DEV, B, "a.bbl")] * 2)
        self.assertEqual(prepare.waiting(), [])

    def test_a_disk_that_filled_under_the_child_is_tried_again_too(self):
        """A child whose decode met a full disk is one held back, whatever room the server finds after it (what it
        had written is gone by then): the file is started again on a later turn, and prepared when the disk lets it."""
        from acroscope.cli import ingest as group
        self.put("a.bbl", LOG)
        decode = blackbox.decode_into

        def child(cmd, device, batch, name):                                 # the command itself, as the child runs it
            try:
                with mock.patch.object(group, "out"), mock.patch.object(group.sessions, "remote", lambda: False):
                    group.cmd_prepare(types.SimpleNamespace(device=device, batch=batch, name=name))
            except SystemExit as e:
                return e.code
            return 0

        def full(path, folder, progress=None):
            folder.mkdir(parents=True)
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        self.child = child
        with mock.patch.object(prepare, "PREP_MIN_FREE", 0), mock.patch("builtins.print"):
            with mock.patch.object(blackbox, "decode_into", full):
                for _ in range(3):
                    self.assertFalse(self.jobs.prepare_staged())
                self.assertEqual((len(self.ran), self.tree(self.cache)), (3, []))
            self.assertTrue(self.jobs.prepare_staged())
            self.assertFalse(self.jobs.prepare_staged())
        self.assertEqual((len(self.ran), prepare.waiting(), decode is blackbox.decode_into), (4, [], True))

    def test_the_loop_takes_that_turn(self):
        turns, sleeps = [], []

        class Stop(Exception):
            pass

        def sleep(s):
            sleeps.append(s)
            if len(sleeps) == 2:                                             # twice round, whatever was done in them
                raise Stop
        def turn():
            turns.append(1)
            if len(turns) > 5:                                               # a loop that does not sleep between its turns
                raise Stop
        with mock.patch.object(self.jobs, "first_start", lambda: None), mock.patch.object(self.jobs, "scan_all", lambda: None), \
                mock.patch.object(self.jobs, "inbox_turn", turn), mock.patch.object(self.jobs.time, "sleep", sleep), \
                mock.patch.object(self.jobs.threading, "Thread", lambda target, **k: types.SimpleNamespace(start=target)), \
                mock.patch("builtins.print"), self.assertRaises(Stop):
            self.jobs.background_scans()
        self.assertEqual(turns, [1, 1])                                      # once each time round
        self.assertEqual(sleeps, [self.jobs.INBOX_EVERY] * 2)

    def test_a_client_cannot_ask_for_it(self):
        self.assertNotIn("prepare", self.jobs.PROXIED)
        with self.assertRaises(ValueError):
            self.jobs._check_proxied(["prepare", DEV, B, NAME])


class CommandTest(_Prep):
    """`acroscope prepare`: what the server's turn runs in a child."""
    def run_it(self, name: str = NAME) -> list:
        from acroscope.cli import ingest as group
        said = []
        with mock.patch.object(group, "out", said.append):
            group.cmd_prepare(types.SimpleNamespace(device=DEV, batch=B, name=name))
        return said

    def test_it_says_what_became_of_the_file(self):
        drop.create(DEV, B, NAME, len(LOG))
        self.assertEqual(self.run_it(), [{"batch": B, "name": NAME, "prepared": False}])           # not here whole
        drop.append(DEV, B, NAME, 0, io.BytesIO(LOG), len(LOG))
        log = mock.Mock(isatty=lambda: False)                                # the server's child: its stderr is the server's log,
        with mock.patch.object(sys, "stderr", log), mock.patch("builtins.print") as said:   # wherever this test is run from
            self.assertEqual(self.run_it(), [{"batch": B, "name": NAME, "prepared": True}])
        said.assert_not_called()                                             # no line an arm
        self.put("bad.bbl", LOG)

        def reader(path):
            raise ValueError("not a blackbox log")
        with mock.patch.object(orangebox.reader, "Reader", reader), mock.patch.object(sys, "stderr", log), mock.patch("builtins.print") as said:
            self.assertEqual(self.run_it("bad.bbl"), [{"batch": B, "name": "bad.bbl", "prepared": False, "error": "ValueError: not a blackbox log"}])
        said.assert_called_once_with(f"prepare {B}/bad.bbl: ValueError: not a blackbox log", file=log)   # one line, into the server's log, as the turn words its own

    def test_by_hand_on_a_terminal_it_says_each_arm(self):
        self.put(NAME, LOG)
        terminal = mock.Mock(isatty=lambda: True)
        with mock.patch.object(sys, "stderr", terminal), mock.patch("builtins.print") as said:
            self.assertEqual(self.run_it(), [{"batch": B, "name": NAME, "prepared": True}])
        self.assertEqual(said.call_args_list, [mock.call(f"{NAME}: decoding arm {i}/2", file=terminal) for i in (1, 2)])

    def test_held_back_for_room_is_its_own_exit(self):
        self.put(NAME, LOG)
        from acroscope.cli import ingest as group
        said = []
        with mock.patch.object(prepare, "PREP_MIN_FREE", 1 << 62), mock.patch.object(group, "out", said.append), mock.patch("builtins.print") as why:
            with self.assertRaises(SystemExit) as e:
                group.cmd_prepare(types.SimpleNamespace(device=DEV, batch=B, name=NAME))
        self.assertEqual((e.exception.code, prepare.HELD_BACK), (75, 75))    # sysexits' "try again later", and no failure's
        self.assertEqual(said, [{"batch": B, "name": NAME, "prepared": False, "held": "its disk is short of room"}])
        why.assert_called_once_with(f"prepare {B}/{NAME}: held back, its disk is short of room", file=sys.stderr)   # the server's log says why it will start again
        self.assertEqual(self.tree(self.cache), [])

    def test_it_runs_where_the_data_is(self):
        self.put(NAME, LOG)
        with mock.patch.object(sessions, "SERVER_URL", "http://server.example"), self.assertRaises(SystemExit) as e:
            self.run_it()
        self.assertIn("on the server", str(e.exception))
        self.assertEqual(self.tree(self.cache), [])


if __name__ == "__main__":
    unittest.main()
