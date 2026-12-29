"""A flying day with the desktop companion (#136): the one file a pilot runs, against a real `acroscope serve` child,
a made-up card folder and a stand-in flight controller. Above all what could lose footage: a clip changed or replaced
on the card after the question, a server that answers late or wrongly, a batch that failed, a card pulled out half
way, a full disk, a connection that breaks, a run that dies, a second run beside the first. The companion's parts on
their own are in tests/test_desktop.py."""
import errno
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from acroscope.store.db import Db

try:
    from tests.drop_client import COMPANION, DropClient, companion
    from tests.desktop_standins import Cutter, FakeFc, Pilot, WrongDrop, log
    from tests.test_ingest import make_clip
except ImportError:
    from drop_client import COMPANION, DropClient, companion
    from desktop_standins import Cutter, FakeFc, Pilot, WrongDrop, log
    from test_ingest import make_clip


_n = [0]
_second = []


def a_second_of_video() -> bytes:
    """A clip ffprobe can read, made once: a second long, so ingest finds it too short to keep, bins it and has it."""
    if not _second:
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "second.mov"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=1:s=64x48:r=10", "-c:v", "mjpeg", "-q:v", "10",
                            "-pix_fmt", "yuvj420p", str(f)], check=True)
            _second.append(f.read_bytes())
    return _second[0]
_clock = [datetime(2026, 10, 11, 10, 0, 0, tzinfo=timezone(timedelta(hours=2)))]
TODAY = "2026-10-11"


def tick_clock() -> datetime:
    """A clock that moves a second with every look, so no two batches of a test run share an id."""
    _clock[0] += timedelta(seconds=1)
    return _clock[0]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Laptop(unittest.TestCase):
    """A laptop for each test: the companion's folder, a card folder, and what the pilot was told."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.card = self.root / "media" / "CARD" / "DCIM"
        self.card.mkdir(parents=True)
        self.said = []

    def clip(self, name: str, n: int = 3000, card: Path | None = None, readable: bool = True) -> bytes:
        """A clip on the card that no other test has: a second of video with bytes of its own behind it (a `free`
        atom), which the server finds too short to keep, bins, and has. Not `readable`: what ffprobe makes nothing
        of, which the server sets aside as unreadable, and has too."""
        _n[0] += 1
        own = f"{self.id()} {name} {_n[0]} ".encode() + bytes((i * 7 + _n[0]) % 251 for i in range(n))
        data = a_second_of_video() + struct.pack(">I", 8 + len(own)) + b"free" + own if readable else b"\x00\x00\x00\x14ftypqt  " + own
        (card or self.card).joinpath(name).write_bytes(data)
        return data

    def companion(self, pilot=None, quad=None, home=None, **kw):
        kw.setdefault("clock", tick_clock)
        kw.setdefault("pause", lambda s: None)
        return companion.Companion(home or self.home, ask=pilot or Pilot(), say=self.said.append, quad=lambda wanted: quad, cards=lambda: [], **kw)

    def run_(self, c, **kw) -> int:
        self.said.clear()
        return c.run(**kw)

    def state(self, home=None) -> dict:
        f = (home or self.home) / "state.json"
        return json.loads(f.read_text()) if f.exists() else {"batches": []}

    def batches(self, stage=None) -> list[dict]:
        return [b for b in self.state()["batches"] if stage is None or b["stage"] == stage]

    def names(self) -> list[list[str]]:
        return [[i["name"] for i in b["items"]] for b in self.state()["batches"]]

    def held(self, batch: str) -> dict[str, bytes]:
        """What the laptop holds of a batch: {name: bytes}."""
        d = self.home / "batches" / batch
        return {f.name: f.read_bytes() for f in sorted(d.iterdir())} if d.is_dir() else {}

    def on_card(self) -> list[str]:
        return sorted(f.name for f in self.card.iterdir())

    def told(self, *words: str) -> bool:
        return any(all(w in line for w in words) for line in self.said)

    def assertTold(self, *words: str):
        self.assertTrue(self.told(*words), f"{words}: not said in {self.said}")


class WithServer(Laptop):
    """...and a server child for the class, with a device of its own for each test."""
    more = {}                             # the server's environment, beside what every class sets

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.srv = Path(cls.tmp.name)
        cls.data = cls.srv / "data"
        (cls.data / "videos").mkdir(parents=True)
        (cls.srv / "fonts").mkdir()
        cls.port = free_port()
        cls.env = dict(os.environ, ACROSCOPE_DB=str(cls.srv / "t.db"), ACROSCOPE_DATA=str(cls.data), ACROSCOPE_CACHE=str(cls.srv / "cache"),
                       ACROSCOPE_URL="", ACROSCOPE_DROP_MIN_FREE="0", ACROSCOPE_FONTS=str(cls.srv / "fonts"), **cls.more)
        cls.env.pop("ACROSCOPE_DROP_URL", None)
        cls.proc = subprocess.Popen([sys.executable, "-m", "acroscope.cli", "serve", "--host", "127.0.0.1", "--port", str(cls.port), "--no-warm"],
                                    env=cls.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.url = f"http://127.0.0.1:{cls.port}"
        for _ in range(100):
            try:
                urllib.request.urlopen(cls.url + "/api/store", timeout=1).read()
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not come up")
        cls.db = Db(cls.srv / "t.db")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(5)
        cls.tmp.cleanup()

    @classmethod
    def device(cls, name: str) -> dict:
        req = urllib.request.Request(cls.url + "/api/devices", data=json.dumps({"name": name}).encode(), method="POST")
        return json.loads(urllib.request.urlopen(req).read())

    @staticmethod
    def code(url: str, token: str) -> str:
        """The pairing code as the configuration page's devices tab makes it."""
        return f"acroscope://pair?url={quote(url, safe='')}&token={token}"

    def setUp(self):
        super().setUp()
        self.dev = self.device(f"laptop {self.id().rsplit('.', 1)[-1][:40]}")
        self.server = DropClient(self.url, self.dev["token"])

    def paired(self, pilot=None, quad=None, url=None, **kw):
        c = self.companion(pilot, quad, **kw)
        if not (self.home / "pairing.json").exists():
            c.pair(self.code(url or self.url, self.dev["token"]))
        return c

    def phone(self) -> DropClient:
        return DropClient(self.url, self.device("phone")["token"])

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "acroscope.cli", *args], env=self.env, capture_output=True, text=True)

    def ingest(self, batch: str):
        r = self.cli("ingest", batch)
        self.assertEqual(r.returncode, 0, r.stderr)

    def inbox(self, batch: str) -> dict[str, bytes]:
        d = self.data / "inbox" / batch
        return {f.name: f.read_bytes() for f in sorted(d.iterdir()) if f.name != ".done"} if d.is_dir() else {}

    def mine(self) -> dict[str, dict]:
        """This device's batches as the server has them, by id."""
        return {b["id"]: b for b in self.server.json("GET", "/drop/batches")[1]}


class FlyingDayTest(WithServer):
    def test_a_flying_day(self):
        """The log off the quad and the clips off the card go up in one batch that says its place, its tags and its
        note. Nothing leaves the card or the laptop while the server is not done; once it is, the laptop's copy goes
        by itself and the card's clips only after a yes that names them."""
        clips = {name: self.clip(name) for name in ("VID0001.mov", "VID0002.mov", "VID0003.mov")}
        (self.card / "notes.txt").write_text("not a clip")
        fc = FakeFc(log())
        flash = fc.flash
        pilot = Pilot(Place="park", Tags="race, whoop", Note="windy", to_erase="no", to_delete="yes")
        c = self.paired(pilot, fc)
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        (b,) = self.batches()
        logname = next(n for n in self.names()[0] if n.endswith(".bbl"))
        self.assertEqual(self.names(), [[logname, *clips]])
        sent = self.inbox(b["id"])
        sidecar = json.loads(sent.pop("import.json"))
        self.assertEqual(sent, {**clips, logname: flash})                    # what went up is what was on the card and the flash
        self.assertEqual(sidecar, {"date": TODAY, "place": "park", "tags": ["race", "whoop"], "note": "windy",
                                   "imported_at": b["created_at"], "host": self.dev["name"]})
        self.assertRegex(b["created_at"], r"^2026-10-11T10:\d\d:\d\d\+02:00$")
        self.assertEqual(b["stage"], "committed")
        self.assertEqual(self.held(b["id"]), {**clips, logname: flash})      # handed in is not done: the laptop keeps its copy
        self.assertEqual(self.on_card(), [*clips, "notes.txt"])              # and the card everything
        self.assertEqual(pilot.was_asked("to delete"), [])                   # on its way is never enough to free a clip
        self.assertEqual(len(pilot.was_asked("to erase")), 1)
        self.assertEqual(fc.flash, flash)                                    # no yes, no erase

        # again, with everything still plugged in: nothing is collected or sent twice
        asked = len(fc.asked)
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertEqual(self.names(), [[logname, *clips]])
        self.assertEqual(list(self.mine()), [b["id"]])
        self.assertEqual([a for a in fc.asked[asked:] if a.startswith("read")], ["read@0+4096", f"read@{len(flash) - 4096}+4096"])   # looked at, not saved again
        self.assertEqual(len(pilot.was_asked("Place")), 1)                   # nothing new: nothing to name
        self.assertEqual(self.held(b["id"]), {**clips, logname: flash})      # asked after, and not done: all of it is still here
        self.assertEqual(pilot.was_asked("to delete"), [])

        self.ingest(b["id"])
        pilot.answers["to_erase"] = "yes"
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertEqual(self.batches()[0]["stage"], "done")
        self.assertFalse((self.home / "batches" / b["id"]).exists())         # the server is done with it: the laptop's copy goes
        (question,) = pilot.was_asked("to delete")
        self.assertIn("3 clips", question)
        for name in clips:
            self.assertTold(name)                                            # the yes was to these, by name
        self.assertEqual(self.on_card(), ["notes.txt"])
        self.assertEqual(fc.flash, b"")                                      # and the flash, which still held that very log
        asked = len(pilot.asked)
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)         # nothing left to do, nothing asked
        self.assertEqual(len(pilot.asked), asked)
        self.assertEqual(len(self.mine()), 1)

    def test_what_the_server_has_or_is_getting_is_not_collected(self):
        """Another device read this card before: the clip it sent and the server took in is not collected and may be
        freed; the one still on its way from it is not collected and stays on the card; the new one goes up."""
        have, coming, new = self.clip("VID0001.mov"), self.clip("VID0002.mov"), self.clip("VID0003.mov")
        phone = self.phone()
        phone.push("20261011-090000-phone1", {"VID0001.mov": have, "import.json": b"{}"})
        self.ingest("20261011-090000-phone1")
        phone.upload("20261011-090500-phone2", "VID0002.mov", coming)        # staged whole, not handed in
        pilot = Pilot(to_delete="no")
        c = self.paired(pilot)
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertEqual(self.names(), [["VID0003.mov"]])
        self.assertTold("collected 1 clip")                                  # the other two were not even copied
        (b,) = self.batches()
        self.assertEqual(set(self.inbox(b["id"])), {"VID0003.mov", "import.json"})
        (question,) = pilot.was_asked("to delete")
        self.assertIn("1 clip", question)
        self.assertTold("VID0001.mov")
        self.assertFalse(any("VID0002.mov" in line and "delete" in line.lower() for line in self.said))
        self.assertEqual(self.on_card(), ["VID0001.mov", "VID0002.mov", "VID0003.mov"])      # the answer was no
        pilot.answers["to_delete"] = "yes"
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertEqual(self.on_card(), ["VID0002.mov", "VID0003.mov"])     # only what the server has: not the one on its way, nor the laptop's own before it is done

    def test_collected_without_a_network_and_uploaded_later(self):
        """In the field: the server does not answer, the clips are collected all the same, and a later run at home
        sends them. Asked not to talk to the server at all, it does not."""
        clips = {name: self.clip(name) for name in ("VID0001.mov", "VID0002.mov")}
        down = [True]
        way = Cutter(self.port, cut=lambda n, head: 0 if down[0] else None)
        self.addCleanup(way.close)
        down[0] = False
        c = self.paired(Pilot(Place="field"), url=way.url)
        down[0] = True
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertTold("does not answer")
        (b,) = self.batches("pending")
        self.assertEqual(self.held(b["id"]), clips)
        self.assertEqual(self.mine(), {})
        seen = len(way.heads)
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)     # again, in the field: nothing twice
        self.assertEqual(len(way.heads), seen)                                         # and not a word to the server
        self.assertEqual(self.names(), [list(clips)])
        clips["VID0003.mov"] = self.clip("VID0003.mov")                                # another pack flown
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        self.assertEqual(self.names(), [["VID0001.mov", "VID0002.mov"], ["VID0003.mov"]])
        down[0] = False
        self.assertEqual(self.run_(c), 0, self.said)                                   # at home, the card not even in
        first, second = self.batches("committed")
        self.assertLess(first["id"], second["id"])
        handed_in = [h.split(" ")[1].split("/")[3] for h in way.heads if h.startswith("POST") and h.split(" ")[1].endswith("/commit")]
        self.assertEqual(handed_in, [first["id"], second["id"]])                       # in the order they were made
        self.assertEqual({**self.inbox(first["id"]), **self.inbox(second["id"])}.keys(), {*clips, "import.json"})
        self.assertEqual(json.loads(self.inbox(first["id"])["import.json"])["place"], "field")
        self.assertEqual(self.on_card(), sorted(clips))

    def test_what_the_server_said_it_has_is_not_collected_again_in_the_field(self):
        a = self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        (b,) = self.batches()
        self.ingest(b["id"])
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)         # at home: done, the laptop's copy gone, the card not freed (no yes)
        self.assertEqual(self.on_card(), ["VID0001.mov"])
        self.clip("VID0002.mov")
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        self.assertEqual(self.names()[1:], [["VID0002.mov"]])                # the first is on the server: not copied once more
        self.assertEqual((self.card / "VID0001.mov").read_bytes(), a)

    def test_a_clip_another_device_brought_meanwhile_is_not_sent_again(self):
        """Collected in the field by both: what the server has by the time this laptop uploads is left out and its
        copy here let go, and the batch goes up with the rest."""
        x, z = self.clip("VID0001.mov"), self.clip("VID0002.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        phone = self.phone()
        phone.push("20261011-090000-phone3", {"VID0001.mov": x, "import.json": b"{}"})
        self.ingest("20261011-090000-phone3")
        self.assertEqual(self.run_(c), 0, self.said)
        self.assertEqual(set(self.inbox(b["id"])), {"VID0002.mov", "import.json"})
        self.assertEqual(self.names(), [["VID0002.mov"]])
        self.assertEqual(self.held(b["id"]), {"VID0002.mov": z})
        self.assertTold("VID0001.mov", "already")

    def test_a_batch_waits_while_another_device_is_sending_one_of_its_clips(self):
        """On its way from another device is not here: the clip is not sent again, its copy on the laptop stays, and
        the batch is handed in once the server has said what became of that clip."""
        p, q = self.clip("VID0001.mov"), self.clip("VID0002.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        phone = self.phone()
        phone.upload("20261011-090000-phone4", "VID0001.mov", p)
        self.assertEqual(self.run_(c), 1, self.said)
        self.assertTold("VID0001.mov", "another device")
        self.assertEqual(self.batches()[0]["stage"], "pending")
        self.assertEqual(self.inbox(b["id"]), {})
        self.assertEqual(self.held(b["id"]), {"VID0001.mov": p, "VID0002.mov": q})
        # the other device gave up (its staging is taken back): the clip is nobody's now, and goes up from here
        self.assertEqual(phone.request("DELETE", "/drop/batches/20261011-090000-phone4/files/VID0001.mov")[0], 204)
        self.assertEqual(self.run_(c), 0, self.said)
        self.assertEqual(self.inbox(b["id"]).keys(), {"VID0001.mov", "VID0002.mov", "import.json"})

    def test_a_batch_that_misses_a_file_is_not_sent_in_part(self):
        self.clip("VID0001.mov")
        self.clip("VID0002.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        (self.home / "batches" / b["id"] / "VID0002.mov").unlink()            # the last one put there
        self.assertEqual(self.run_(c), 1, self.said)
        self.assertTold("VID0002.mov", "not on this computer")
        self.assertEqual(self.names(), [["VID0001.mov", "VID0002.mov"]])     # still the batch it was: not one file less, without a word
        self.assertEqual(self.mine(), {})
        self.assertEqual(self.server.request("HEAD", f"/drop/batches/{b['id']}/files/VID0001.mov")[0], 404)     # nor a part of it

    def test_the_laptops_copy_goes_only_when_the_server_has_the_clips(self):
        """A batch that failed keeps its copy here and frees nothing on the card. A batch the server calls done
        without having one of its clips keeps that clip's copy."""
        a, b_ = self.clip("VID0001.mov"), self.clip("VID0002.mov")
        pilot = Pilot(to_delete="yes")
        c = self.paired(pilot)
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        (b,) = self.batches()
        self.db.set_batch(b["id"], status="failed", error="ValueError: VID0001.mov: no video stream \x1b[2J\x07")
        self.assertEqual(self.run_(c, card=self.card), 1, self.said)
        self.assertTold("failed", "no video stream")
        self.assertFalse(any("\x1b" in line or "\x07" in line for line in self.said), self.said)     # the server's words go to a terminal
        self.assertEqual(self.held(b["id"]), {"VID0001.mov": a, "VID0002.mov": b_})
        self.assertEqual(pilot.was_asked("to delete"), [])
        self.assertEqual(self.on_card(), ["VID0001.mov", "VID0002.mov"])
        self.assertTrue(self.db.retry_batch(b["id"]))
        self.ingest(b["id"])
        # done, but the server does not have the second clip (its run left it behind)
        row = dict(self.db.c.execute("SELECT * FROM batch_clips WHERE batch = ? AND source = 'VID0002.mov'", (b["id"],)).fetchone())
        self.db.c.execute("DELETE FROM batch_clips WHERE batch = ? AND source = 'VID0002.mov'", (b["id"],))
        self.assertEqual(self.run_(c, card=self.card), 1, self.said)
        self.assertEqual(self.held(b["id"]), {"VID0002.mov": b_})
        self.assertTold("VID0002.mov", "does not have")
        self.assertEqual(self.on_card(), ["VID0002.mov"])                    # the yes freed the one the server has
        self.db.c.execute(f"INSERT INTO batch_clips ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertEqual(self.held(b["id"]), {})
        self.assertFalse((self.home / "batches" / b["id"]).exists())
        self.assertEqual(self.on_card(), [])

    def test_freeing_checks_each_clip_against_the_card_again(self):
        """Between the question and the delete the card may change: a clip replaced by another recording of the same
        name, size and time, one that grew, one gone. Only the clip that is still the one the server has goes."""
        data = {name: self.clip(name) for name in ("VID0001.mov", "VID0002.mov", "VID0003.mov", "VID0004.mov")}
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.ingest(self.batches()[0]["id"])

        def meanwhile():
            f = self.card / "VID0001.mov"
            st = f.stat()
            f.write_bytes(bytes(len(data["VID0001.mov"])))                  # another recording: the same name, size and time
            os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
            with open(self.card / "VID0002.mov", "ab") as more:              # still being written to
                more.write(b"more")
            (self.card / "VID0004.mov").unlink()
            return "yes"
        pilot = Pilot(to_delete=meanwhile)
        c = self.paired(pilot)
        self.assertEqual(self.run_(c, card=self.card), 1, self.said)
        self.assertIn("4 clips", pilot.was_asked("to delete")[0])
        self.assertEqual(self.on_card(), ["VID0001.mov", "VID0002.mov"])
        self.assertEqual((self.card / "VID0001.mov").read_bytes(), bytes(len(data["VID0001.mov"])))
        self.assertTold("VID0001.mov", "not deleted")
        self.assertTold("VID0002.mov", "not deleted")
        self.assertTold("deleted 1 clip")

    def test_only_a_clear_yes_frees_the_card(self):
        self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.ingest(self.batches()[0]["id"])
        for answer in ("", "y", "no", "yes please", "ja"):
            pilot = Pilot(to_delete=answer)
            self.assertEqual(self.run_(self.paired(pilot), card=self.card), 0, self.said)
            self.assertEqual(len(pilot.was_asked("to delete")), 1, answer)
            self.assertEqual(self.on_card(), ["VID0001.mov"], answer)
        self.assertEqual(self.run_(self.paired(Pilot(to_delete=" YES ")), card=self.card), 0, self.said)
        self.assertEqual(self.on_card(), [])

    def test_what_the_pilot_said_reaches_the_session(self):
        """End to end with a clip the server keeps: the session ingest makes is at the place, with the tags and the
        note, on the day the pilot said."""
        make_clip(self.card / "VID0001.mov")
        c = self.paired(Pilot(Place="sports hall", Day="2026-10-09", Tags="indoor", Note="first cruise"))
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        (b,) = self.batches()
        self.ingest(b["id"])
        mine = self.mine()[b["id"]]
        self.assertEqual((mine["status"], mine["place"]), ("done", "sports hall"))
        s = self.db.load(mine["session"])
        self.assertEqual((s["date"], s["place"], s["tags"], s["note"]), ("2026-10-09", "sports hall", ["indoor"], "first cruise"))
        self.assertEqual(self.run_(c), 0, self.said)
        self.assertTold("2026-10-09", "sports hall", "done")

    def test_a_batch_holds_so_many_files_and_they_go_up_in_card_order(self):
        clips = {f"VID000{i}.mov": self.clip(f"VID000{i}.mov") for i in range(1, 6)}
        with mock.patch.object(companion, "BATCH_FILES", 2):
            c = self.paired()
            self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertEqual(self.names(), [["VID0001.mov", "VID0002.mov"], ["VID0003.mov", "VID0004.mov"], ["VID0005.mov"]])
        ids = [b["id"] for b in self.batches("committed")]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(ids), 3)
        self.assertEqual({k: v for b in ids for k, v in self.inbox(b).items() if k != "import.json"}, clips)

    def test_a_device_the_server_no_longer_takes(self):
        self.clip("VID0001.mov")
        c = self.paired()
        req = urllib.request.Request(f"{self.url}/api/devices/{self.dev['id']}", method="DELETE")
        urllib.request.urlopen(req).read()
        self.assertEqual(self.run_(c, card=self.card), 1, self.said)
        self.assertTold("pair")
        (b,) = self.batches("pending")                                       # collected all the same, and kept
        self.assertEqual(len(self.held(b["id"])), 1)
        self.assertFalse(any(self.dev["token"] in line for line in self.said))


    def test_a_clip_the_server_could_not_read_is_said_and_stays_on_the_card(self):
        """The server has a clip it set aside as unreadable. What is on the card may be the only copy that plays: it
        is not offered for deleting, and the pilot is told, then and at every run that finds it there."""
        self.clip("VID0001.mov")
        bad = self.clip("VID0002.mov", readable=False)
        pilot = Pilot(to_delete="yes")
        c = self.paired(pilot)
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        (b,) = self.batches()
        self.ingest(b["id"])
        self.assertEqual(self.mine()[b["id"]]["result"].get("broken"), ["VID0002.mov"])      # the case this is about
        self.assertEqual(self.run_(c, card=self.card), 1, self.said)
        self.assertTold("VID0002.mov", "could not read")
        self.assertTold("VID0001.mov", "too short to keep")
        (question,) = pilot.was_asked("to delete")
        self.assertIn("this 1 clip", question)
        self.assertEqual(self.on_card(), ["VID0002.mov"])
        self.assertEqual((self.card / "VID0002.mov").read_bytes(), bad)
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)         # said once as trouble, after that as a reminder
        self.assertEqual(len(pilot.was_asked("to delete")), 1)
        self.assertTold("VID0002.mov", "could not read")
        self.assertEqual(self.on_card(), ["VID0002.mov"])

    def test_a_committed_batch_the_server_does_not_list_keeps_its_copy(self):
        """Paired again as another device, the server tells this computer nothing of the batch: that is not done."""
        a = self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        (b,) = self.batches("committed")
        self.ingest(b["id"])
        c.pair(self.code(self.url, self.device("laptop again")["token"]))
        self.assertEqual(self.run_(c), 1, self.said)
        self.assertTold("does not know this batch")
        self.assertEqual(self.held(b["id"]), {"VID0001.mov": a})
        self.assertEqual(self.batches()[0]["stage"], "committed")

    def test_a_clip_whole_in_this_batchs_own_staging_is_not_another_devices(self):
        """A run cut between a clip's last byte and the commit: the server says the clip is on its way, and it is,
        from here. The next run hands the batch in."""
        a = self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        self.server.upload(b["id"], "VID0001.mov", a)
        print_ = companion.fingerprint(self.card / "VID0001.mov")
        self.assertEqual(self.server.known([print_])["arriving"], [print_])
        self.assertEqual(self.run_(c), 0, self.said)
        self.assertEqual(self.inbox(b["id"]).keys(), {"VID0001.mov", "import.json"})

    def test_a_batch_that_cannot_go_holds_back_the_ones_after_it(self):
        """They arrive in the order they were made: a later batch does not go up past one that misses a file."""
        self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        self.clip("VID0002.mov")
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        first, second = self.batches("pending")
        (self.home / "batches" / first["id"] / "VID0001.mov").unlink()
        self.assertEqual(self.run_(c), 1, self.said)
        self.assertEqual(self.mine(), {})
        self.assertEqual(self.server.request("HEAD", f"/drop/batches/{second['id']}/files/VID0002.mov")[0], 404)
        self.assertEqual([x["stage"] for x in self.batches()], ["pending", "pending"])

    def test_what_is_handed_in_is_not_collected_again_in_the_field(self):
        """Handed in and not done: the clips are on this computer, whatever the server could say."""
        self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        self.assertEqual(self.names(), [["VID0001.mov"]])
        self.assertTold("1 collected on this computer already")

    def test_a_batch_the_server_has_all_of_is_not_handed_in(self):
        """Every clip of a batch that waits came from another device meanwhile: nothing is sent, the batch and this
        computer's copy go, and nothing of it stays staged."""
        x, z = self.clip("VID0001.mov"), self.clip("VID0002.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        self.phone().push("20261011-090000-phone5", {"VID0001.mov": x, "VID0002.mov": z, "import.json": b"{}"})
        self.ingest("20261011-090000-phone5")
        self.assertEqual(self.run_(c), 0, self.said)
        self.assertTold("nothing was sent")
        self.assertEqual(self.batches(), [])
        self.assertFalse((self.home / "batches" / b["id"]).exists())
        self.assertEqual(self.mine(), {})
        for name in ("VID0001.mov", "VID0002.mov", "import.json"):
            self.assertEqual(self.server.request("HEAD", f"/drop/batches/{b['id']}/files/{name}")[0], 404, name)

    def test_another_file_staged_under_a_clips_name_is_taken_back(self):
        """What a run before staged under the name (the clip was recorded over and collected again) is void."""
        a = self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        self.server.upload(b["id"], "VID0001.mov", b"an older recording under the name")
        self.assertEqual(self.run_(c), 0, self.said)
        self.assertEqual(self.inbox(b["id"])["VID0001.mov"], a)

    def test_a_batch_given_up_is_taken_back_from_the_server(self):
        """Its folder deleted, a batch that was partly up is off the list, and what it left staged goes too: the
        server would call its clips on their way for a week otherwise, and they would sit on the card unsent."""
        a = self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        self.server.upload(b["id"], "VID0001.mov", a)                        # a run cut before the commit left it whole
        self.server.put(b["id"], "import.json", b"{}")
        shutil.rmtree(self.home / "batches" / b["id"])
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertEqual(self.server.request("HEAD", f"/drop/batches/{b['id']}/files/VID0001.mov")[0], 404)
        (again,) = self.batches()
        self.assertNotEqual(again["id"], b["id"])
        self.assertEqual(again["stage"], "committed")
        self.assertEqual(self.inbox(again["id"])["VID0001.mov"], a)
        self.assertEqual(self.state()["gone"], [])
        self.assertEqual(self.server.request("HEAD", f"/drop/batches/{b['id']}/files/import.json")[0], 404)

    def test_a_batch_given_up_in_the_field_is_taken_back_when_the_server_is_in_reach(self):
        a = self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        self.server.upload(b["id"], "VID0001.mov", a)
        shutil.rmtree(self.home / "batches" / b["id"])
        self.assertEqual(self.run_(c, offline=True), 0, self.said)           # off the list here; the server is not asked
        self.assertEqual(self.server.request("HEAD", f"/drop/batches/{b['id']}/files/VID0001.mov")[0], 200)
        self.assertEqual(self.run_(c), 0, self.said)
        self.assertEqual(self.server.request("HEAD", f"/drop/batches/{b['id']}/files/VID0001.mov")[0], 404)
        self.assertEqual(self.state()["gone"], [])

    def test_a_batch_given_up_after_its_commit_arrived_stays_the_servers(self):
        a = self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        self.server.push(b["id"], {"VID0001.mov": a, "import.json": b"{}"})  # the commit arrived, its answer did not
        shutil.rmtree(self.home / "batches" / b["id"])
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertIn(b["id"], self.mine())
        self.assertEqual(self.inbox(b["id"])["VID0001.mov"], a)
        self.assertEqual(self.batches(), [])                                 # on its way there: not collected again
        self.assertEqual(self.state()["gone"], [])

    def test_what_this_computer_left_half_up_before_it_was_paired_again(self):
        """The old pairing's staging is another device's to the server. The companion says how to be rid of it:
        revoke the old device, and the clip goes up from here."""
        a = self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        self.server.upload(b["id"], "VID0001.mov", a)
        c.pair(self.code(self.url, self.device("laptop again")["token"]))
        self.assertEqual(self.run_(c), 1, self.said)
        self.assertTold("another device", "devices tab")
        urllib.request.urlopen(urllib.request.Request(f"{self.url}/api/devices/{self.dev['id']}", method="DELETE")).read()
        self.assertEqual(self.run_(c), 0, self.said)
        self.assertEqual(self.batches()[0]["stage"], "committed")
        self.assertEqual(self.inbox(b["id"])["VID0001.mov"], a)

    def test_a_copy_that_cannot_be_deleted_is_said_and_goes_at_the_next_run(self):
        """A file another program holds (Windows), a run killed half way: the batch is done all the same, what is
        left is said, and the next run deletes it. The server is not blamed for it."""
        a = self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        (b,) = self.batches()
        self.ingest(b["id"])
        real = Path.unlink

        def held(path, *args, **kw):
            if path.name == "VID0001.mov" and path.parent.name == b["id"]:
                raise PermissionError(errno.EACCES, "The process cannot access the file", str(path))
            return real(path, *args, **kw)
        with mock.patch.object(Path, "unlink", held), mock.patch.object(companion.shutil, "rmtree", lambda *args, **kw: None):
            self.assertEqual(self.run_(c), 1, self.said)
        self.assertTold("could not be deleted")
        self.assertFalse(self.told("stopped answering"), self.said)
        self.assertEqual(self.held(b["id"]), {"VID0001.mov": a})
        self.assertEqual(self.batches()[0]["stage"], "done")
        self.assertEqual(self.run_(c), 0, self.said)
        self.assertFalse((self.home / "batches" / b["id"]).exists())

    def test_a_list_that_cannot_be_written_is_not_blamed_on_the_server(self):
        self.clip("VID0001.mov")
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        (b,) = self.batches()
        self.ingest(b["id"])
        before = (self.home / "state.json").read_bytes()
        real = companion.write_private

        def full(path, data):
            if path.name == "state.json":
                raise OSError(errno.ENOSPC, "No space left on device", str(path))
            return real(path, data)
        with mock.patch.object(companion, "write_private", full):
            self.assertEqual(self.run_(c), 1, self.said)
        self.assertTold("No space left")
        self.assertFalse(self.told("server"), self.said)
        self.assertEqual(len(self.held(b["id"])), 1)                         # the list could not say so: nothing went
        self.assertEqual((self.home / "state.json").read_bytes(), before)


class SmallDropTest(WithServer):
    """A server whose drop takes little: a batch is cut to what it takes, and one that cannot fit says so before a
    byte of it is staged."""
    @classmethod
    def setUpClass(cls):
        cls.one = len(a_second_of_video()) + 3400                           # a clip of these tests, and a little
        cls.more = {"ACROSCOPE_DROP_QUOTA": str(3 * cls.one)}
        super().setUpClass()

    def test_a_batch_larger_than_the_drop_takes_says_so_and_stages_nothing(self):
        """Collected before this computer knew its server: one batch of everything, more than the drop takes in all.
        It says so and holds no room there; given up, its clips are collected again in batches that fit."""
        clips = {f"VID000{i}.mov": self.clip(f"VID000{i}.mov") for i in range(1, 6)}
        self.assertEqual(self.run_(self.companion(), card=self.card), 0, self.said)          # not paired yet: it only collects
        (b,) = self.batches("pending")
        c = self.paired()
        staged = self.server.device()["staged"]                              # the whole drop's, whatever a test before left
        self.assertEqual(self.run_(c, card=self.card), 1, self.said)
        self.assertTold("larger than the server's drop takes")
        self.assertEqual(self.server.device()["staged"], staged)
        self.assertEqual(self.mine(), {})
        self.assertEqual(self.held(b["id"]), clips)
        shutil.rmtree(self.home / "batches" / b["id"])                       # the way out it names
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertEqual(self.names(), [[name] for name in clips])
        self.assertEqual([x["stage"] for x in self.batches()], ["committed"] * 5)
        self.assertEqual({k: v for x in self.batches() for k, v in self.inbox(x["id"]).items() if k != "import.json"}, clips)
        self.assertEqual(self.server.device()["staged"], staged)

    def test_no_room_right_now_holds_no_room_either(self):
        """Another device's upload fills the drop: the batch waits, and what it had declared without a byte is taken
        back, so its waiting is not what keeps the drop full."""
        clips = {f"VID000{i}.mov": self.clip(f"VID000{i}.mov") for i in (1, 2)}
        self.assertEqual(self.run_(self.companion(), card=self.card), 0, self.said)          # one batch of both
        phone = self.phone()
        staged = self.server.device()["staged"]
        phone.upload("20261011-090000-phone6", "VID0099.mov", bytes(self.one * 3 // 2 - staged))
        c = self.paired()
        self.assertEqual(self.run_(c), 1, self.said)
        self.assertTold("no room")
        self.assertLess(self.server.device()["staged"], self.one * 3 // 2 + 1000)            # the phone's, and this batch's sidecar
        self.assertEqual(self.mine(), {})
        self.assertEqual(phone.request("DELETE", "/drop/batches/20261011-090000-phone6/files/VID0099.mov")[0], 204)
        self.assertEqual(self.run_(c), 0, self.said)
        (b,) = self.batches("committed")
        self.assertEqual({k: v for k, v in self.inbox(b["id"]).items() if k != "import.json"}, clips)


class PairingTest(WithServer):
    def test_paired_once_with_the_code_from_the_player(self):
        c = self.companion()
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)         # not paired: nothing to collect, and it says how to pair
        self.clip("VID0001.mov")
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertTold("not paired")
        self.assertEqual(len(self.batches("pending")), 1)                    # the clips are collected all the same
        self.said.clear()
        self.assertEqual(c.pair(self.code(self.url, self.dev["token"])), self.dev["name"])
        self.assertEqual(json.loads((self.home / "pairing.json").read_text()), {"url": self.url, "token": self.dev["token"], "device": self.dev["name"]})
        if os.name == "posix":
            self.assertEqual((self.home / "pairing.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.run_(c), 0, self.said)
        self.assertEqual(len(self.batches("committed")), 1)
        everything = "\n".join(self.said) + (self.home / "state.json").read_text()
        self.assertNotIn(self.dev["token"], everything)

    def test_what_one_server_has_says_nothing_of_another(self):
        c = self.paired()
        state = {"version": 1, "batches": [], "said": {}, "had": ["a" * 64], "unread": ["b" * 64], "placing": None}
        (self.home / "state.json").write_text(json.dumps(state))
        c.pair(self.code(self.url, self.device("laptop again")["token"]))              # the same server: what it has, it has
        self.assertEqual((self.state()["had"], self.state()["unread"]), (["a" * 64], ["b" * 64]))
        c.pair(self.code(self.url.replace("127.0.0.1", "localhost"), self.device("laptop elsewhere")["token"]))
        self.assertEqual((self.state()["had"], self.state()["unread"]), ([], []))

    def test_a_code_the_server_does_not_take_pairs_nothing(self):
        c = self.paired()
        before = (self.home / "pairing.json").read_bytes()
        wrong = "x" * 43
        for code, why in ((self.code(self.url, wrong), "does not take"), ("hello", "code"),
                          (self.code(f"http://127.0.0.1:{free_port()}", self.dev["token"]), "does not answer")):
            with self.assertRaises(companion.Stop) as no:
                c.pair(code)
            self.assertIn(why, str(no.exception))
            self.assertNotIn(wrong, str(no.exception))
            self.assertEqual((self.home / "pairing.json").read_bytes(), before)

    def test_the_code_is_typed_unseen_and_never_shown(self):
        """`pair` as the pilot runs it: the code is asked for without an echo, and nothing printed holds the token."""
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("getpass.getpass", return_value=self.code(self.url, self.dev["token"])) as asked, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = companion.main(["pair", "--home", str(self.home)])
        self.assertEqual(rc, 0, err.getvalue())
        asked.assert_called_once()
        self.assertIn(self.dev["name"], out.getvalue())
        self.assertNotIn(self.dev["token"], out.getvalue() + err.getvalue())
        with mock.patch("getpass.getpass", return_value="nonsense " + self.dev["token"]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = companion.main(["pair", "--home", str(self.home)])
        self.assertEqual(rc, 1)
        self.assertNotIn(self.dev["token"], out.getvalue() + err.getvalue())


    def test_a_list_that_cannot_be_read_is_said_at_pairing_too(self):
        import contextlib
        import io
        self.home.mkdir()
        (self.home / "state.json").write_text("{")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("getpass.getpass", return_value=self.code(self.url, self.dev["token"])), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = companion.main(["pair", "--home", str(self.home)])
        self.assertEqual(rc, 1)
        self.assertIn("cannot be read", err.getvalue())
        self.assertFalse((self.home / "pairing.json").exists())
        self.assertNotIn(self.dev["token"], out.getvalue() + err.getvalue())


class BrokenWayTest(WithServer):
    """The connection breaks: an upload goes on from the last byte the server has, and a commit whose answer was lost
    is found handed in."""
    def test_an_upload_cut_short_goes_on_from_where_it_stopped(self):
        big = self.clip("VID0001.mov", n=3_000_000)
        cuts = []

        def cut(n, head):
            if head.startswith("PATCH") and len(cuts) < 3:
                cuts.append(n)
                return 300_000                                               # of a piece of a MiB
            return None
        way = Cutter(self.port, cut)
        self.addCleanup(way.close)
        # the wait after a break is a real one here, if a short one: the server needs a moment to let go of the piece
        # that was cut, and asked before that it says where the file ended a moment ago
        c = self.paired(url=way.url, piece=1 << 20, pause=lambda s: time.sleep(0.3))
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        (b,) = self.batches("committed")
        self.assertEqual(sha(self.inbox(b["id"])["VID0001.mov"]), sha(big))
        self.assertEqual(len(cuts), 3)
        starts = [int(h.split("Upload-Offset: ")[1].split("\r\n")[0]) for h in way.heads if h.startswith("PATCH") and "VID0001" in h]
        self.assertEqual(starts, sorted(starts))                             # never back to the start
        self.assertEqual(starts.count(0), 1)
        self.assertLess(sum(way.passed), 2 * len(big))                       # nor the whole file again

    def test_a_connection_that_stays_broken_ends_the_run_and_the_next_goes_on(self):
        big = self.clip("VID0001.mov", n=2_500_000)
        broken, cuts = [True], []

        def cut(n, head):
            # the first piece gets a part of itself through, then nothing more does
            if broken[0] and head.startswith("PATCH") and "VID0001" in head:
                cuts.append(n)
                return 200_000 if len(cuts) == 1 else 0
            return None
        way = Cutter(self.port, cut)
        self.addCleanup(way.close)
        c = self.paired(url=way.url, piece=1 << 20)
        self.assertEqual(self.run_(c, card=self.card), 1, self.said)
        self.assertTold("run it again")
        (b,) = self.batches("pending")
        self.assertEqual(self.held(b["id"]), {"VID0001.mov": big})
        self.assertEqual(self.inbox(b["id"]), {})
        here = last = -1
        for _ in range(50):                                                  # once the server has let go of the piece that was cut
            here, last = self.server.offset(f"/drop/batches/{b['id']}/files/VID0001.mov"), here
            if here == last:
                break
            time.sleep(0.1)
        self.assertGreater(here, 0)                                          # what went up stays up
        broken[0] = False
        before = len(way.heads)
        self.assertEqual(self.run_(c), 0, self.said)
        first = next(h for h in way.heads[before:] if h.startswith("PATCH") and "VID0001" in h)
        self.assertIn(f"Upload-Offset: {here}\r\n", first + "\r\n")
        self.assertEqual(sha(self.inbox(b["id"])["VID0001.mov"]), sha(big))

    def test_a_commit_whose_answer_was_lost_is_found_handed_in(self):
        a = self.clip("VID0001.mov")
        lost = []

        def cut(n, head):
            if head.startswith("POST") and "/commit" in head and not lost:
                lost.append(n)
                return "answer"
            return None
        way = Cutter(self.port, cut)
        self.addCleanup(way.close)
        c = self.paired(url=way.url)
        self.assertEqual(self.run_(c, card=self.card), 1, self.said)
        (b,) = self.batches("pending")                                       # for all this laptop knows
        self.assertEqual(self.inbox(b["id"]).keys(), {"VID0001.mov", "import.json"})   # but the server took it
        self.assertEqual(self.held(b["id"]), {"VID0001.mov": a})
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertEqual([x["stage"] for x in self.batches()], ["committed"])
        self.assertEqual(list(self.mine()), [b["id"]])                       # once
        self.assertEqual(self.names(), [["VID0001.mov"]])                    # and the clip not collected into another batch
        self.ingest(b["id"])
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertEqual(self.batches()[0]["stage"], "done")


class WrongServerTest(Laptop):
    """A server that is not to be believed, or not the drop at all: nothing it says wrongly frees a clip or lets go
    of the laptop's copy."""
    def setUp(self):
        super().setUp()
        self.drop = WrongDrop()
        self.addCleanup(self.drop.close)
        self.a, self.b = self.clip("VID0001.mov"), self.clip("VID0002.mov")
        self.fa, self.fb = companion.fingerprint(self.card / "VID0001.mov"), companion.fingerprint(self.card / "VID0002.mov")

    def paired(self, pilot=None, **kw):
        c = self.companion(pilot, **kw)
        if not (self.home / "pairing.json").exists():
            c.pair(f"acroscope://pair?url={quote(self.drop.url, safe='')}&token={'t' * 43}")
        return c

    def answer(self, obj, status=200):
        self.drop.say[("POST", "/drop/fingerprints")] = lambda body: (status, {"Content-Type": "application/json"}, obj if isinstance(obj, bytes) else json.dumps(obj).encode())

    def test_an_answer_that_is_not_the_drops_frees_nothing(self):
        cases = {
            "a login page": (b"<html>please sign in</html>", 200),
            "have is no list": ({"have": "all", "arriving": []}, 200),
            "half an answer": ({"have": [self.fa, self.fb]}, 200),
            "a list of something else": ({"have": [1, None], "arriving": []}, 200),
            "not an object": ([self.fa, self.fb], 200),
            "an error": ({"error": "the server failed; its log says why"}, 500),
        }
        for why, (obj, status) in cases.items():
            self.answer(obj, status)
            pilot = Pilot(to_delete="yes")
            self.assertEqual(self.run_(self.paired(pilot), card=self.card), 1, why)
            self.assertEqual(pilot.was_asked("to delete"), [], why)
            self.assertEqual(self.on_card(), ["VID0001.mov", "VID0002.mov"], why)
            self.assertEqual(self.drop.batches, {}, why)                     # nor is anything handed in on such a word

    def test_only_what_was_asked_about_and_only_have_counts(self):
        """Clips nobody asked about, and a clip said to be both here and on its way: neither is freed."""
        other = "0" * 64
        self.answer({"have": [other, self.fa, self.fb], "arriving": [self.fb]})
        pilot = Pilot(to_delete="yes")
        self.assertEqual(self.run_(self.paired(pilot), card=self.card), 0, self.said)
        self.assertIn("1 clip", pilot.was_asked("to delete")[0])
        self.assertEqual(self.on_card(), ["VID0002.mov"])
        self.assertEqual(self.state()["had"], [self.fa])                     # nor remembered for a collect in the field

    def test_a_server_older_than_the_companion_is_said_so(self):
        self.drop.say[("POST", "/drop/fingerprints")] = lambda body: (404, {"Content-Type": "application/json"}, b'{"error": "not found"}')
        pilot = Pilot(to_delete="yes")
        self.assertEqual(self.run_(self.paired(pilot), card=self.card), 1, self.said)
        self.assertTold("older than this companion")
        self.assertEqual(self.drop.batches, {})
        self.assertEqual(self.on_card(), ["VID0001.mov", "VID0002.mov"])
        self.assertEqual(len(self.batches("pending")), 1)                    # collected all the same, and kept

    def test_an_answer_that_comes_too_late_frees_nothing(self):
        def late(body):
            time.sleep(1.5)
            return 200, {"Content-Type": "application/json"}, json.dumps({"have": [self.fa, self.fb], "arriving": []}).encode()
        self.drop.say[("POST", "/drop/fingerprints")] = late
        pilot = Pilot(to_delete="yes")
        self.paired()                                                        # paired at leisure: only the run is short of patience
        self.run_(self.paired(pilot, timeout=0.4), card=self.card)
        self.assertEqual(pilot.was_asked("to delete"), [])
        self.assertEqual(self.on_card(), ["VID0001.mov", "VID0002.mov"])

    def test_done_is_not_believed_for_a_clip_the_server_does_not_have(self):
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        (b,) = self.batches("committed")
        self.drop.batches[b["id"]] = {"status": "done", "session": "2026-10-11-park", "result": {"clips": ["2026-10-11_001", "2026-10-11_002"], "logs": []}}
        self.assertEqual(self.run_(c, card=self.card), 1, self.said)
        self.assertEqual(self.held(b["id"]), {"VID0001.mov": self.a, "VID0002.mov": self.b})
        self.drop.have = {self.fa}
        self.assertEqual(self.run_(c, card=self.card), 1, self.said)
        self.assertEqual(self.held(b["id"]), {"VID0002.mov": self.b})

    def test_an_upload_that_does_not_move_ends(self):
        stuck = []

        def patch(body):
            stuck.append(len(body))
            return 204, {"Upload-Offset": "0"}, b""                         # taken, it says, and not a byte further
        self.drop.say[("PATCH", "*")] = patch
        self.assertEqual(self.run_(self.paired(), card=self.card), 1, self.said)
        self.assertLess(len(stuck), 10)
        self.assertEqual(self.drop.batches, {})
        self.assertEqual(len(self.batches("pending")), 1)

    def test_what_the_server_says_is_made_fit_for_a_terminal(self):
        said = "no room \x1b[2J\x07here" + "!" * 2000
        self.drop.say[("POST", "*")] = lambda body: (507, {"Content-Type": "application/json"}, json.dumps({"error": said}).encode())
        self.assertEqual(self.run_(self.paired(), card=self.card), 1, self.said)
        (line,) = [x for x in self.said if "no room" in x]
        self.assertNotIn("\x1b", line)
        self.assertNotIn("\x07", line)
        self.assertLess(len(line), 600)
        self.assertEqual(len(self.batches("pending")), 1)

    def test_an_upload_the_server_keeps_refusing_ends(self):
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        refused = []

        def patch(body):
            refused.append(len(body))
            return 409, {"Content-Type": "application/json"}, b'{"error": "the file ends elsewhere"}'
        self.drop.say[("PATCH", f"/drop/batches/{b['id']}/files/VID0001.mov")] = patch
        self.assertEqual(self.run_(c), 1, self.said)
        self.assertLess(len(refused), 20)
        self.assertEqual(self.drop.batches, {})
        self.assertEqual(len(self.batches("pending")), 1)

    def test_a_take_back_that_did_not_get_through_is_tried_again(self):
        """A batch given up left files staged. The server in trouble, or the connection cut: the batch stays noted,
        and the next run takes its files back."""
        c = self.paired()
        self.assertEqual(self.run_(c, card=self.card, offline=True), 0, self.said)
        (b,) = self.batches("pending")
        self.drop.files[(b["id"], "VID0001.mov")] = [len(self.a), self.a]
        shutil.rmtree(self.home / "batches" / b["id"])
        self.card.joinpath("VID0001.mov").unlink()                           # nothing to collect: only the taking back is looked at
        self.card.joinpath("VID0002.mov").unlink()

        def cut(body):
            raise ConnectionError("cut")
        for trouble in (lambda body: (500, {"Content-Type": "application/json"}, b'{"error": "the server failed"}'), cut):
            self.drop.say[("DELETE", "*")] = trouble
            self.run_(c)
            self.assertEqual([g["id"] for g in self.state()["gone"]], [b["id"]])
            self.assertIn((b["id"], "VID0001.mov"), self.drop.files)
        del self.drop.say[("DELETE", "*")]
        self.assertEqual(self.run_(c), 0, self.said)
        self.assertEqual(self.state()["gone"], [])
        self.assertNotIn((b["id"], "VID0001.mov"), self.drop.files)

    def test_a_server_that_does_not_answer_is_not_waited_for_long(self):
        """The first question is a small one: a network that swallows it (a portal, a dead route) costs seconds, not
        the patience an upload's piece gets."""
        c = self.paired()

        def slow(body):
            time.sleep(1.5)
            return 200, {"Content-Type": "application/json"}, json.dumps({"id": "d0000000001", "name": "laptop", "quota": 1 << 40, "staged": 0, "max_file": 4 << 30}).encode()
        self.drop.say[("GET", "/drop/device")] = slow
        with mock.patch.object(companion, "HELLO", 0.3):
            self.assertEqual(self.run_(c, card=self.card), 0, self.said)
        self.assertTold("does not answer")                                   # with a piece's patience it would have answered
        self.assertEqual(len(self.batches("pending")), 1)
        self.assertEqual(self.drop.batches, {})

    def test_pairing_does_not_wait_long_for_a_server_either(self):
        def slow(body):
            time.sleep(1.5)
            return 200, {"Content-Type": "application/json"}, json.dumps({"id": "d0000000001", "name": "laptop", "quota": 1 << 40, "staged": 0, "max_file": 4 << 30}).encode()
        self.drop.say[("GET", "/drop/device")] = slow
        with mock.patch.object(companion, "HELLO", 0.3), self.assertRaisesRegex(companion.Stop, "does not answer"):
            self.companion().pair(f"acroscope://pair?url={quote(self.drop.url, safe='')}&token={'t' * 43}")
        self.assertFalse((self.home / "pairing.json").exists())

    def test_a_page_in_front_of_the_drop_is_not_paired_with(self):
        self.drop.say[("GET", "/drop/device")] = lambda body: (302, {"Location": "https://login.example.org/"}, b"")
        with self.assertRaisesRegex(companion.Stop, "not the drop.*login page"):
            self.companion().pair(f"acroscope://pair?url={quote(self.drop.url, safe='')}&token={'t' * 43}")
        self.assertFalse((self.home / "pairing.json").exists())
        self.drop.say[("GET", "/drop/device")] = lambda body: (200, {"Content-Type": "text/html"}, b"<html>welcome</html>")
        with self.assertRaisesRegex(companion.Stop, "not the drop"):
            self.companion().pair(f"acroscope://pair?url={quote(self.drop.url, safe='')}&token={'t' * 43}")


class CollectTest(Laptop):
    """Collecting, with no server in it: what a card pulled out, a full disk, a run that dies and a second run
    leave behind."""
    def collected(self) -> dict[str, bytes]:
        """Every file the laptop's batches list, by name: each must be there, whole, once."""
        out = {}
        for b in self.state()["batches"]:
            for i in b["items"]:
                self.assertNotIn(i["name"], out, "collected twice")
                out[i["name"]] = (self.home / "batches" / b["id"] / i["name"]).read_bytes()
                self.assertEqual(len(out[i["name"]]), i["size"])
        return out

    def parts(self) -> list[str]:
        tmp = self.home / "tmp"
        return sorted(p.name for p in tmp.iterdir()) if tmp.is_dir() else []

    def opened(self, fail):
        """The companion's own `open`, with `fail(path, mode)` giving a file's replacement or None for the real one."""
        def opener(path, mode="r", *a, **k):
            return fail(Path(path), mode) or open(path, mode, *a, **k)
        return mock.patch.object(companion, "open", opener, create=True)

    def test_a_card_pulled_out_half_way(self):
        clips = {f"VID000{i}.mov": self.clip(f"VID000{i}.mov", n=2_500_000 if i == 3 else 3000) for i in range(1, 5)}
        pulled = []

        class Gone:
            def __init__(self, f):
                self.f = f

            def read(self, n=-1):
                if pulled:
                    raise OSError(errno.EIO, "Input/output error")
                return self.f.read(n)

            def __getattr__(self, name):
                return getattr(self.f, name)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

        def fail(path, mode):
            return Gone(open(path, mode)) if path.parent == self.card and "r" in mode else None
        c = self.companion(tick=lambda text: pulled.append(1) if "VID0003" in text and "copying" in text else None)
        with self.opened(fail):
            self.assertEqual(self.run_(c, card=self.card, offline=True), 1, self.said)
        self.assertTold("VID0003.mov")
        self.assertEqual(self.collected(), {k: clips[k] for k in ("VID0001.mov", "VID0002.mov")})
        self.assertEqual(self.parts(), [])
        pulled.clear()
        self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)      # the card back in
        self.assertEqual(self.collected(), clips)
        self.assertEqual(self.names(), [["VID0001.mov", "VID0002.mov"], ["VID0003.mov", "VID0004.mov"]])

    def test_a_clip_that_is_another_recording_by_the_time_it_is_copied_is_not_kept(self):
        """What was read for the question and what was copied must be the same recording. Here the card says nothing
        of the change (the same size, the same time): the copy's own fingerprint does."""
        clips = {name: self.clip(name) for name in ("VID0001.mov", "VID0002.mov")}
        f = self.card / "VID0001.mov"

        def recorded_over():
            was = f.stat()
            f.write_bytes(bytes(reversed(clips["VID0001.mov"])))
            os.utime(f, ns=(was.st_atime_ns, was.st_mtime_ns))
            return "park"
        self.assertEqual(self.run_(self.companion(Pilot(Place=recorded_over)), card=self.card, offline=True), 1, self.said)
        self.assertTold("VID0001.mov", "changed")
        self.assertEqual(self.collected(), {})
        self.assertEqual(self.parts(), [])

    def test_a_clip_the_card_changed_under_the_copy_is_not_kept(self):
        """...and here the bytes that were copied are the ones asked about, and the card says the clip was written to
        meanwhile: what is on the card now is not what the list would say."""
        self.clip("VID0001.mov")
        f = self.card / "VID0001.mov"

        def tick(text):
            if "copying VID0001" in text:
                was = f.stat()
                os.utime(f, ns=(was.st_atime_ns, was.st_mtime_ns + 2_000_000_000))
        self.assertEqual(self.run_(self.companion(tick=tick), card=self.card, offline=True), 1, self.said)
        self.assertTold("VID0001.mov", "changed")
        self.assertEqual(self.collected(), {})
        self.assertEqual(self.parts(), [])

    def test_the_same_recording_under_two_names_is_collected_once(self):
        a = self.clip("VID0001.mov")
        (self.card / "VID0002.mov").write_bytes(a)
        self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        self.assertEqual(self.names(), [["VID0001.mov"]])
        self.assertTold("VID0002.mov", "same recording")

    def test_a_batch_holds_so_many_bytes(self):
        """A batch is no larger than a drop takes with room to spare: a card's worth is several, sent in turn."""
        clips = [self.clip(f"VID000{i}.mov") for i in range(1, 6)]
        with mock.patch.object(companion, "BATCH_BYTES", 2 * max(map(len, clips)) + 10):
            self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        self.assertEqual(self.names(), [["VID0001.mov", "VID0002.mov"], ["VID0003.mov", "VID0004.mov"], ["VID0005.mov"]])

    def test_a_clip_larger_than_a_batch_may_be_is_a_batch_of_its_own(self):
        for name, n in (("VID0001.mov", 3000), ("VID0002.mov", 60_000), ("VID0003.mov", 3000)):
            self.clip(name, n=n)
        with mock.patch.object(companion, "BATCH_BYTES", 40_000):
            self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        self.assertEqual(self.names(), [["VID0001.mov"], ["VID0002.mov"], ["VID0003.mov"]])

    def test_a_list_that_cannot_be_read_stops_the_run_and_says_where_the_files_are(self):
        """Cut short or written over by something else: nothing is guessed. Moved away, a new list starts, and the
        folder that is on no list is named at every run, not passed over in silence."""
        a = self.clip("VID0001.mov")
        self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        (b,) = self.batches()
        for text in ("", '{"version": 1, "batches": 5}'):
            (self.home / "state.json").write_text(text)
            self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 1, self.said)
            self.assertTold("state.json", "cannot be read")
            self.assertTold(str(self.home / "batches"))
            self.assertEqual((self.home / "state.json").read_text(), text)
        (self.home / "state.json").unlink()
        (self.home / "batches" / "20261011-080000-empty1").mkdir()            # a folder a run made and never filled
        self.assertEqual(self.run_(self.companion(), offline=True), 0, self.said)
        self.assertTold(b["id"], "on no list")
        self.assertEqual((self.home / "batches" / b["id"] / "VID0001.mov").read_bytes(), a)
        self.assertFalse((self.home / "batches" / "20261011-080000-empty1").exists())
        self.assertFalse(self.told("empty1"))

    def test_a_disk_with_no_room_is_refused_before_a_byte_is_copied(self):
        need = len(self.clip("VID0001.mov")) + len(self.clip("VID0002.mov"))
        with mock.patch.object(companion, "free_bytes", lambda folder: need - 1 + companion.MARGIN):
            self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 1, self.said)
        self.assertTold("not enough room")
        self.assertEqual(self.collected(), {})
        self.assertEqual(self.parts(), [])
        with mock.patch.object(companion, "free_bytes", lambda folder: need + companion.MARGIN):
            self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        self.assertEqual(len(self.collected()), 2)

    def test_a_disk_that_fills_up_under_a_copy(self):
        clips = {name: self.clip(name) for name in ("VID0001.mov", "VID0002.mov", "VID0003.mov")}
        writes = []

        class Full:
            def __init__(self, f):
                self.f = f

            def write(self, data):
                raise OSError(errno.ENOSPC, "No space left on device")

            def __getattr__(self, name):
                return getattr(self.f, name)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

        def fail(path, mode):
            if path.parent == self.home / "tmp" and "w" in mode:
                writes.append(path)
                if len(writes) == 2:
                    return Full(open(path, mode))
            return None
        with self.opened(fail):
            self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 1, self.said)
        self.assertTold("VID0002.mov", "No space left")
        self.assertEqual(self.collected(), {"VID0001.mov": clips["VID0001.mov"]})
        self.assertEqual(self.parts(), [])
        self.assertEqual(self.on_card(), sorted(clips))
        self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        self.assertEqual(self.collected(), clips)

    def test_a_clip_whose_note_cannot_be_written_is_not_kept_half(self):
        """The list and the file are put right together: a clip the list could not take is not in the batch's folder,
        and is collected by the next run."""
        clips = {name: self.clip(name) for name in ("VID0001.mov", "VID0002.mov")}
        real = companion.Store._write

        def write(store, state):
            if any(i["name"] == "VID0002.mov" for b in state["batches"] for i in b["items"]):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(store, state)
        with mock.patch.object(companion.Store, "_write", write):
            self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 1, self.said)
        self.assertEqual(self.collected(), {"VID0001.mov": clips["VID0001.mov"]})
        (b,) = self.state()["batches"]
        self.assertEqual(sorted(self.held(b["id"])), ["VID0001.mov"])
        self.assertEqual(self.parts(), [])
        self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        self.assertEqual(self.collected(), clips)

    DIES = r"""
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("acroscope_companion", sys.argv[1])
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)
home, card, where, name = sys.argv[2:6]
tick = None
if where == "placing":
    real = os.replace
    def replace(a, b, *more, **kw):
        if os.path.basename(str(b)) == name:
            os._exit(9)
        return real(a, b, *more, **kw)
    os.replace = replace
elif where == "copying":
    def tick(text):
        if name in text and "copying" in text:
            os._exit(9)
elif where == "placed":
    real = m.Store._write
    seen = []
    def write(store, state):
        out = real(store, state)
        if any(i["name"] == name for b in state["batches"] for i in b["items"]):
            seen.append(1)
        return out
    m.Store._write = write
    real_replace = os.replace
    def replace(a, b, *more, **kw):
        out = real_replace(a, b, *more, **kw)
        if os.path.basename(str(b)) == name:
            os._exit(9)
        return out
    os.replace = replace
sys.exit(m.Companion(home, say=lambda line: None, tick=tick, cards=lambda: [], quad=lambda wanted: None).run(card=card, offline=True))
"""

    def test_a_run_that_dies_anywhere_loses_and_doubles_nothing(self):
        """The process gone at once, as when the laptop loses power: in the middle of a copy, right before a clip is
        put in its batch, and right after. The next run goes on."""
        for where in ("copying", "placing", "placed"):
            with self.subTest(where=where):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                self.home, self.card = Path(tmp.name) / "home", Path(tmp.name) / "DCIM"
                self.card.mkdir()
                clips = {f"VID000{i}.mov": self.clip(f"VID000{i}.mov", n=1_500_000 if i == 2 else 3000) for i in range(1, 4)}
                r = subprocess.run([sys.executable, "-c", self.DIES, str(COMPANION), str(self.home), str(self.card), where, "VID0002.mov"],
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True)
                self.assertEqual(r.returncode, 9, r.stderr)
                self.assertEqual(self.on_card(), sorted(clips))
                self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
                self.assertEqual(self.collected(), clips)
                self.assertEqual(self.parts(), [])
                self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
                self.assertEqual(self.collected(), clips)

    def test_a_clip_that_cannot_be_put_in_its_batch_is_not_on_the_list(self):
        clips = {name: self.clip(name) for name in ("VID0001.mov", "VID0002.mov")}
        real, failed = os.replace, []

        def replace(a, b, *more, **kw):
            if Path(b).name == "VID0002.mov" and not failed:
                failed.append(1)
                raise OSError(errno.EIO, "Input/output error")
            return real(a, b, *more, **kw)
        with mock.patch.object(os, "replace", replace):
            self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 1, self.said)
        self.assertEqual(self.collected(), {"VID0001.mov": clips["VID0001.mov"]})      # what the list names is there, and nothing else is named
        self.assertEqual(self.parts(), [])
        self.assertIsNone(self.state()["placing"])
        self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        self.assertEqual(self.collected(), clips)

    def test_a_file_is_synced_through_a_handle_that_writes(self):
        """Windows refuses to sync a file through a handle that only reads. Stood in for here: a clip, a log off the
        quad and a saved log all get in with such a sync refused."""
        import fcntl
        real = os.fsync

        def fsync(fd):
            if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY:
                raise OSError(errno.EBADF, "Bad file descriptor")
            return real(fd)
        self.clip("VID0001.mov")
        saved = self.root / "flight.bbl"
        saved.write_bytes(log())
        with mock.patch.object(os, "fsync", fsync):
            self.assertEqual(self.run_(self.companion(quad=FakeFc(log(seed=3))), card=self.card, logs=[saved], offline=True), 0, self.said)
        self.assertEqual(len(self.collected()), 3)

    def test_a_second_run_beside_the_first_does_nothing(self):
        self.clip("VID0001.mov")
        with companion.lock(self.home):
            r = subprocess.run([sys.executable, str(COMPANION), "--home", str(self.home), "--card", str(self.card), "--offline"],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("another run", r.stderr)
            self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 1, self.said)
            self.assertTold("another run")
            self.assertEqual(self.state()["batches"], [])
            self.assertEqual(self.parts(), [])
        r = subprocess.run([sys.executable, str(COMPANION), "--home", str(self.home), "--card", str(self.card), "--offline"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)                          # the first is done: now it runs, and asks nobody
        self.assertEqual(len(self.collected()), 1)
        self.assertIn("VID0001.mov", r.stdout)

    def test_a_folder_that_is_given_up_takes_its_batch_off_the_list(self):
        """A batch whose file is gone from the laptop is not handed in as if it were whole; with its whole folder
        gone (the pilot gave it up) the batch is forgotten, and its clips are new on the card again."""
        clips = {name: self.clip(name) for name in ("VID0001.mov", "VID0002.mov")}
        self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        (b,) = self.state()["batches"]
        (self.home / "batches" / b["id"] / "VID0001.mov").unlink()
        self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 1, self.said)
        self.assertTold("VID0001.mov", "not on this computer")
        self.assertEqual(len(self.state()["batches"]), 1)
        shutil.rmtree(self.home / "batches" / b["id"])
        self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        self.assertEqual(self.collected(), clips)
        self.assertNotIn(b["id"], [x["id"] for x in self.state()["batches"]])

    def test_a_handed_in_batch_whose_folder_is_gone_is_off_the_list_too(self):
        """The way out for a batch the server will never tell this computer about (it was paired again as another
        device): the pilot deletes the folder, and the list lets go of it."""
        self.clip("VID0001.mov")
        self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        state = self.state()
        state["batches"][0]["stage"] = "committed"
        (self.home / "state.json").write_text(json.dumps(state))
        self.assertEqual(self.run_(self.companion(), offline=True), 0, self.said)
        self.assertEqual(len(self.batches("committed")), 1)                  # its folder is there: it stays
        shutil.rmtree(self.home / "batches" / state["batches"][0]["id"])
        self.assertEqual(self.run_(self.companion(), offline=True), 0, self.said)
        self.assertTold("off the list")
        self.assertEqual(self.batches(), [])

    def test_a_clip_larger_than_the_server_takes_stays_on_the_card(self):
        self.clip("VID0001.mov", n=5000)
        small = self.clip("VID0002.mov", n=100)
        with mock.patch.object(companion, "MAX_FILE", len(small) + 1000):
            self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 1, self.said)
        self.assertTold("VID0001.mov", "larger")
        self.assertEqual(self.collected(), {"VID0002.mov": small})

    def test_the_card_is_never_the_companions_own_folder(self):
        self.assertEqual(self.run_(self.companion(), card=self.card, offline=True), 0, self.said)
        for inside in (self.home, self.home / "batches", self.root):
            inside.mkdir(parents=True, exist_ok=True)
            self.assertEqual(self.run_(self.companion(), card=inside, offline=True), 1, str(inside))
            self.assertTold("not a card")

    def test_several_cards_are_not_chosen_between(self):
        other = self.root / "media" / "OTHER" / "DCIM"
        other.mkdir(parents=True)
        self.clip("VID0001.mov")
        self.clip("VID0001.mov", card=other)
        c = companion.Companion(self.home, ask=Pilot(), say=self.said.append, quad=lambda wanted: None, cards=lambda: [self.card, other], clock=tick_clock)
        self.assertEqual(self.run_(c, offline=True), 1, self.said)
        self.assertTold("--card")
        self.assertEqual(self.state()["batches"], [])
        c = companion.Companion(self.home, ask=Pilot(), say=self.said.append, quad=lambda wanted: None, cards=lambda: [other], clock=tick_clock)
        self.assertEqual(self.run_(c, offline=True), 0, self.said)           # one card: that is the one
        self.assertEqual(self.names(), [["VID0001.mov"]])


class WordsTest(Laptop):
    """The place, the day, the tags and the note: asked once there is something to name, checked as the server
    checks them, and remembered for the day."""
    def batch(self, pilot, **kw) -> dict:
        self.clip(f"VID{_n[0]:05d}.mov")
        self.assertEqual(self.run_(self.companion(pilot, **kw), card=self.card, offline=True), 0, self.said)
        return self.state()["batches"][-1]

    def test_nothing_new_asks_nothing(self):
        pilot = Pilot()
        self.assertEqual(self.run_(self.companion(pilot), card=self.card, offline=True), 0, self.said)
        self.assertEqual(pilot.asked, [])

    def test_a_name_the_server_would_not_take_is_asked_for_again(self):
        places, days, tags = iter(["a,b", "x" * 41, "City Park"]), iter(["yesterday", "2026-13-01", "2026-10-09"]), iter(["ok, " + "y" * 41, "race,  Whoop ,race"])
        pilot = Pilot(Place=lambda: next(places), Day=lambda: next(days), Tags=lambda: next(tags), Note="  two\nlines? no: one  ")
        b = self.batch(pilot)
        self.assertEqual((b["place"], b["date"], b["tags"]), ("City Park", "2026-10-09", ["race", "Whoop"]))
        self.assertEqual(len(pilot.was_asked("Place")), 3)
        self.assertEqual(len(pilot.was_asked("Day")), 3)
        self.assertEqual(len(pilot.was_asked("Tags")), 2)

    def test_the_days_words_are_offered_again_and_the_next_day_starts_without(self):
        day = [datetime(2026, 10, 11, 9, 0, tzinfo=timezone.utc)]

        def clock():
            day[0] += timedelta(seconds=1)
            return day[0]
        first = self.batch(Pilot(Place="park", Tags="race", Note="windy"), clock=clock)
        again = self.batch(Pilot(), clock=clock)                              # Enter, four times
        self.assertEqual([(b["place"], b["tags"], b["note"], b["date"]) for b in (first, again)], [("park", ["race"], "windy", "2026-10-11")] * 2)
        cleared = self.batch(Pilot(Tags="-", Note="-"), clock=clock)
        self.assertEqual((cleared["place"], cleared["tags"], cleared["note"]), ("park", [], ""))
        self.batch(Pilot(Tags="race", Note="windy"), clock=clock)
        day[0] += timedelta(days=1)
        tomorrow = self.batch(Pilot(), clock=clock)
        self.assertEqual((tomorrow["place"], tomorrow["tags"], tomorrow["note"], tomorrow["date"]), ("park", [], "", "2026-10-12"))

    def test_the_sidecar_says_place_tags_and_note_and_never_a_session(self):
        b = {"id": "20261011-100000-abcdef", "place": "park", "date": "2026-10-11", "created_at": "2026-10-11T10:00:00+02:00", "tags": ["race"], "note": "windy"}
        self.assertEqual(json.loads(companion.sidecar(b, "laptop")),
                         {"date": "2026-10-11", "place": "park", "tags": ["race"], "note": "windy", "imported_at": "2026-10-11T10:00:00+02:00", "host": "laptop"})
        bare = json.loads(companion.sidecar({**b, "place": "", "tags": [], "note": ""}, None))
        self.assertEqual(bare, {"date": "2026-10-11", "imported_at": "2026-10-11T10:00:00+02:00"})

    def test_a_note_keeps_only_what_a_file_and_a_terminal_can_hold(self):
        """A byte the terminal could not read comes in as half a character: the note is taken without it."""
        self.clip("VID0001.mov")
        pilot = Pilot(Place="park", Note="windy \udcff day\x07, two packs")
        self.assertEqual(self.run_(self.companion(pilot), card=self.card, offline=True), 0, self.said)
        self.assertEqual(self.batches()[0]["note"], "windy day, two packs")

    def test_a_pilot_who_cannot_be_asked_gets_the_defaults(self):
        """No terminal (a pipe, a job): the place of the last time, today, and no to everything that deletes."""
        self.batch(Pilot(Place="park"))
        self.clip("VID0009.mov")
        r = subprocess.run([sys.executable, str(COMPANION), "--home", str(self.home), "--card", str(self.card), "--offline"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["batches"][-1]["place"], "park")


class QuadTest(Laptop):
    """The quad's log in a run: saved once, and the flash erased only after a yes and only while it still holds that
    very log."""
    def logs(self) -> dict[str, bytes]:
        return {i["name"]: (self.home / "batches" / b["id"] / i["name"]).read_bytes()
                for b in self.state()["batches"] for i in b["items"] if i["kind"] == "log"}

    def test_the_log_is_saved_and_the_flash_kept_without_a_yes(self):
        for answer in ("", "y", "no"):
            with self.subTest(answer=answer):
                self.home = self.root / f"home-{answer or 'enter'}"
                fc = FakeFc(log())
                fc.temps = [41, 52, 47]
                flash = fc.flash
                pilot = Pilot(Place="park", to_erase=answer)
                self.assertEqual(self.run_(self.companion(pilot, fc), offline=True), 0, self.said)
                (name,) = self.logs()
                self.assertRegex(name, r"^BTFL_BLACKBOX_LOG_OTTO_20261011_1\d{5}_BETAFPVG473_V2\.bbl$")
                self.assertEqual(self.logs()[name], flash)
                (question,) = pilot.was_asked("to erase")
                self.assertEqual(fc.flash, flash)
                self.assertNotIn(str(companion.MSP_DATAFLASH_ERASE), fc.asked)
                self.assertTrue(fc.closed)                                   # the line is let go of: the Configurator can have it

    def test_a_yes_erases_the_flash_that_still_holds_the_saved_log(self):
        fc = FakeFc(log())
        pilot = Pilot(to_erase="yes")
        self.assertEqual(self.run_(self.companion(pilot, fc), offline=True), 0, self.said)
        self.assertEqual(fc.flash, b"")
        self.assertEqual(fc.asked.count(str(companion.MSP_DATAFLASH_ERASE)), 1)
        self.assertTold("erased")
        self.assertEqual(self.run_(self.companion(pilot, fc), offline=True), 0, self.said)     # an empty flash: nothing to save or erase
        self.assertEqual(len(self.logs()), 1)
        self.assertEqual(len(pilot.was_asked("to erase")), 1)

    def test_a_log_the_list_could_not_take_is_not_offered_for_erasing(self):
        """Saved means on this computer's list, not only in a file aside (the next run empties that folder): a list
        that cannot be written keeps the flash as it is."""
        fc = FakeFc(log())
        flash = fc.flash
        pilot = Pilot(to_erase="yes")
        real = companion.Store._write

        def write(store, state):
            if any(i["kind"] == "log" for b in state["batches"] for i in b["items"]):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(store, state)
        with mock.patch.object(companion.Store, "_write", write):
            self.assertEqual(self.run_(self.companion(pilot, fc), offline=True), 1, self.said)
        self.assertEqual(pilot.was_asked("to erase"), [])
        self.assertEqual(fc.flash, flash)
        self.assertEqual(self.logs(), {})
        self.assertTold("No space left")

    def test_a_flash_that_changed_while_the_question_stood_is_not_erased(self):
        fc = FakeFc(log())
        flown = log(seed=5)

        def meanwhile():
            fc.flash = flown                                                 # another quad's, or this one flown again
            return "yes"
        self.assertEqual(self.run_(self.companion(Pilot(to_erase=meanwhile), fc), offline=True), 1, self.said)
        self.assertEqual(fc.flash, flown)
        self.assertNotIn(str(companion.MSP_DATAFLASH_ERASE), fc.asked)
        self.assertTold("not erased")

    def test_a_quad_gone_before_the_erase_is_said_and_nothing_else_stops(self):
        self.clip("VID0001.mov")
        fc = FakeFc(log())

        def meanwhile():
            fc.gone = True
            return "yes"
        self.assertEqual(self.run_(self.companion(Pilot(to_erase=meanwhile), fc), card=self.card, offline=True), 1, self.said)
        self.assertTold("not erased")
        self.assertEqual(len(self.logs()), 1)
        self.assertEqual(self.names()[0][1:], ["VID0001.mov"])               # the clips are collected all the same

    def test_a_log_saved_before_is_not_saved_again(self):
        """A run stopped before the erase, or a no: the flash still holds the log the laptop has. It is offered for
        erasing again, and no second copy of it goes to the server."""
        fc = FakeFc(log())
        self.assertEqual(self.run_(self.companion(Pilot(to_erase="no"), fc), offline=True), 0, self.said)
        pilot = Pilot(to_erase="yes")
        self.assertEqual(self.run_(self.companion(pilot, fc), offline=True), 0, self.said)
        self.assertEqual(len(self.logs()), 1)
        self.assertEqual(pilot.was_asked("Place"), [])                       # nothing new to name
        self.assertEqual(fc.flash, b"")

    def test_what_is_not_a_whole_log_is_not_kept_and_not_offered_for_erasing(self):
        fc = FakeFc(b"something else entirely" * 500)
        pilot = Pilot(to_erase="yes")
        self.assertEqual(self.run_(self.companion(pilot, fc), offline=True), 1, self.said)
        self.assertEqual(self.logs(), {})
        self.assertEqual(pilot.was_asked("to erase"), [])
        self.assertEqual(fc.flash, b"something else entirely" * 500)
        self.assertEqual(sorted(p.name for p in (self.home / "tmp").iterdir()) if (self.home / "tmp").is_dir() else [], [])
        self.assertTrue(fc.closed)

    def test_a_log_saved_with_the_configurator(self):
        """A file is a normal way in on every system: it keeps a name in the Configurator's pattern, gets one from
        its own header otherwise, and is refused when it does not start like a log."""
        named = self.root / "BTFL_BLACKBOX_LOG_OTTO_20261010_203503_BETAFPVG473_V2.bbl"
        named.write_bytes(log(seed=1))
        other = self.root / "last flight.bbl"
        other.write_bytes(log(seed=2))
        when = datetime(2026, 10, 9, 18, 30, 5).timestamp()
        os.utime(other, (when, when))
        wrong = self.root / "notes.bbl"
        wrong.write_bytes(b"not a log")
        c = self.companion(Pilot(Place="park"))
        self.assertEqual(self.run_(c, logs=[named, other, named, wrong, self.root / "nowhere.bbl"], offline=True), 1, self.said)
        self.assertEqual(self.logs(), {named.name: log(seed=1), "BTFL_BLACKBOX_LOG_OTTO_20261009_183005_BETAFPVG473_V2.bbl": log(seed=2)})
        self.assertTold("notes.bbl", "not a blackbox log")
        self.assertTold("nowhere.bbl")
        self.assertEqual(self.run_(c, logs=[named], offline=True), 0, self.said)       # given again another day: the laptop has it
        self.assertEqual(len(self.logs()), 2)

    def test_a_saved_log_that_is_gone_from_this_computer_is_saved_again(self):
        """No erase rests on a log that is nowhere: the flash is read again, and the erase is for that copy."""
        fc = FakeFc(log())
        flash = fc.flash
        self.assertEqual(self.run_(self.companion(Pilot(to_erase="no"), fc), offline=True), 0, self.said)
        (b,) = self.batches()
        (self.home / "batches" / b["id"] / b["items"][0]["name"]).unlink()
        self.run_(self.companion(Pilot(to_erase="yes"), fc), offline=True)
        self.assertFalse(self.told("still holds the log saved before"), self.said)
        self.assertEqual([f.read_bytes() for f in (self.home / "batches").rglob("*.bbl")], [flash])
        self.assertEqual(fc.flash, b"")

    def test_the_same_log_by_cable_and_as_a_file_is_one_log(self):
        fc = FakeFc(log())
        saved = self.root / "BTFL_BLACKBOX_LOG_OTTO_20261011_090000_BETAFPVG473_V2.bbl"
        saved.write_bytes(fc.flash)
        self.assertEqual(self.run_(self.companion(Pilot(Place="park", to_erase="no"), fc), logs=[saved], offline=True), 0, self.said)
        self.assertEqual(len(self.logs()), 1)
        self.assertTold(saved.name, "already")

    def test_a_log_given_as_a_file_erases_nothing(self):
        """The flash that seems to hold it was never read by this companion: it is not saved a second time, and its
        erase is the Configurator's, where the file was saved."""
        fc = FakeFc(log())
        flash = fc.flash
        saved = self.root / "BTFL_BLACKBOX_LOG_OTTO_20261011_090000_BETAFPVG473_V2.bbl"
        saved.write_bytes(flash)
        self.assertEqual(self.run_(self.companion(Pilot(Place="park")), logs=[saved], offline=True), 0, self.said)
        pilot = Pilot(to_erase="yes")
        self.assertEqual(self.run_(self.companion(pilot, fc), offline=True), 0, self.said)
        self.assertEqual(pilot.was_asked("to erase"), [])
        self.assertEqual(pilot.was_asked("Place"), [])
        self.assertEqual(fc.flash, flash)
        self.assertEqual(self.logs(), {saved.name: flash})
        self.assertTold("Betaflight Configurator")
        self.assertNotIn(str(companion.MSP_DATAFLASH_ERASE), fc.asked)

    def test_giving_up_a_batch_that_holds_the_quads_log_is_said_with_the_log(self):
        """The flash was erased on the word that the log is saved: the folder that holds it is not one to delete
        without knowing. The way to give the batch up names the log, and a log that went with its folder is said."""
        self.clip("VID0001.mov")
        fc = FakeFc(log())
        self.assertEqual(self.run_(self.companion(Pilot(Place="park", to_erase="yes"), fc), card=self.card, offline=True), 0, self.said)
        self.assertEqual(fc.flash, b"")
        (name,) = self.logs()
        (b,) = self.batches()
        (self.home / "batches" / b["id"] / "VID0001.mov").unlink()
        self.assertEqual(self.run_(self.companion(), offline=True), 1, self.said)
        self.assertTold("VID0001.mov", "not on this computer", name, "--log")
        shutil.rmtree(self.home / "batches" / b["id"])
        self.assertEqual(self.run_(self.companion(), offline=True), 1, self.said)
        self.assertTold(name, "went with")
        self.assertEqual(self.run_(self.companion(), offline=True), 0, self.said)      # said once

    def test_a_board_that_says_little_of_itself_still_gives_its_log(self):
        fc = FakeFc(log())
        fc.board = b"S474"                                                   # the short form: no target, no board name
        flash = fc.flash
        self.assertEqual(self.run_(self.companion(Pilot(Place="park", to_erase="no"), fc), offline=True), 0, self.said)
        (name,) = self.logs()
        self.assertRegex(name, r"^BTFL_BLACKBOX_LOG_OTTO_20261011_1\d{5}_UNKNOWN\.bbl$")
        self.assertEqual(self.logs()[name], flash)

    def test_two_logs_under_one_name_are_not_one_file_in_the_batch(self):
        first, second = self.root / "a" / "BTFL_BLACKBOX_LOG_OTTO_20261010_203503_BETAFPVG473_V2.bbl", self.root / "b" / "btfl_blackbox_log_otto_20261010_203503_BETAFPVG473_V2.bbl"
        for f, seed in ((first, 1), (second, 2)):
            f.parent.mkdir()
            f.write_bytes(log(seed=seed))
        self.assertEqual(self.run_(self.companion(Pilot(Place="park")), logs=[first, second], offline=True), 1, self.said)
        self.assertEqual(self.logs(), {first.name: log(seed=1)})             # the first as it was, not the second over it
        self.assertTold(second.name, "already")
        (b,) = self.batches()
        self.assertEqual([i["name"] for i in b["items"]], [first.name])


if __name__ == "__main__":
    unittest.main()
