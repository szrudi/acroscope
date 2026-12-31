"""The server's API through the remote client: a real `acroscope serve` child on a free port with a scratch
database and an empty data dir, driven exactly as the CLI on another machine drives it."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from acroscope.sources import blackbox
from acroscope.store.remote import Remote, RemoteError


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fake_arm(cache: Path, stem: str, length: float, rate: float, cols: dict):
    """A decoded arm in the server's cache, as if index_bbl had run on <stem>.bbl: `cols` maps a field to a function
    of the arm time."""
    import array
    n = int(length * rate)
    t = array.array("d", (i / rate for i in range(n)))
    meta = {"bbl": stem, "file": stem + ".bbl", "index": 1, "frames": n, "length": t[-1], "rate": rate, "fields": ["time", *cols]}
    (cache / "arms" / stem).mkdir(parents=True, exist_ok=True)
    blackbox._save(meta, t, {k: array.array("f", (f(x) for x in t)) for k, f in cols.items()}, cache / "arms" / stem / "arm-01.bin")
    (cache / "arms" / stem / "arms.json").write_text(json.dumps({"v": blackbox.INDEX_VERSION, "file": stem + ".bbl", "stem": stem, "date": None,
                                                                 "arms": [{k: v for k, v in meta.items() if k != "fields"}], "boots": []}))


LOG_BYTES = b"H Product:Blackbox flight data recorder by Nicholas Sherlock\n" + bytes(range(256)) * 4


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / "data" / "videos" / "2026-10-07-s").mkdir(parents=True)
        (root / "data" / "videos" / "2026-10-07-s" / "2026-10-07_001.mp4").write_bytes(b"")   # a clip that is not probeable
        (root / "data" / "videos" / "2026-10-05-tags").mkdir()                    # test_tags_api's own session
        (root / "data" / "videos" / "2026-10-05-tags" / "2026-10-05_001.mp4").write_bytes(b"")
        (root / "data" / "videos" / "2026-10-06-places").mkdir()                  # test_places_api's own
        (root / "data" / "videos" / "2026-10-06-places" / "2026-10-06_001.mp4").write_bytes(b"")
        (root / "data" / "blackbox").mkdir()
        (root / "data" / "blackbox" / "x.bbl").write_bytes(b"")          # a log the server has (empty: no arms)
        (root / "data" / "blackbox" / "dump #2.bbl").write_bytes(LOG_BYTES)   # one to download (an odd name on purpose)
        (root / "data" / "blackbox" / "x.csv").write_bytes(b"time,gyro")     # what blackbox_decode leaves next to a log
        (root / "data" / "blackbox" / "db.bbl").symlink_to(root / "t.db")    # a link out of blackbox/
        (root / "elsewhere-logs").mkdir()
        (root / "elsewhere-logs" / "x.bbl").write_bytes(b"secret")
        (root / "data" / "blackbox" / "sub").symlink_to(root / "elsewhere-logs")   # a linked folder in blackbox/
        (root / "data" / "blackbox" / "LOUD.BBL").write_bytes(b"upper case")    # a card that shouts
        cls.port = free_port()
        cls.env = env = dict(os.environ, ACROSCOPE_DB=str(root / "t.db"), ACROSCOPE_DATA=str(root / "data"),
                             ACROSCOPE_CACHE=str(root / "cache"), ACROSCOPE_URL="")
        cls.proc = subprocess.Popen([sys.executable, "-m", "acroscope.cli", "serve", "--host", "127.0.0.1", "--port", str(cls.port), "--no-warm"],
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.url = f"http://127.0.0.1:{cls.port}"
        for _ in range(100):
            try:
                urllib.request.urlopen(cls.url + "/api/store", timeout=1).read()
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not come up")
        cls.r = Remote(cls.url)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(5)
        cls.tmp.cleanup()

    def test_cli_runs_as_a_job(self):
        # a long proxied command must not hit the client's read timeout (#9): the server answers with a job, the
        # client polls it
        j = self.r._call("POST", "/api/cli", {"args": ["sessions", "--json"], "async": True})
        self.assertIn("job", j)
        for _ in range(100):
            r = self.r._call("GET", "/api/cli/" + j["job"])
            if r["done"]:
                break
            time.sleep(0.1)
        self.assertEqual(r["code"], 0, r["stderr"])
        with self.assertRaises(RemoteError):                       # fetched once, then gone
            self.r._call("GET", "/api/cli/" + j["job"])
        self.assertEqual(self.r.cli(["sessions", "--json"])["code"], 0)
        with self.assertRaises(RemoteError):
            self.r._call("POST", "/api/cli", {"args": ["serve"], "async": True})

    def test_session_roundtrip(self):
        r = self.r
        s = r.refresh("2026-10-07-s", probe_videos=False)
        self.assertEqual([v["file"] for v in s["videos"]], ["2026-10-07_001.mp4"])
        m = r.tag("2026-10-07-s", "2026-10-07_001.mp4", 1, 2, "t", ["flip"], "n", {"k": 1})
        self.assertEqual(m["id"], "m01")
        self.assertEqual(r.set_match("2026-10-07-s", "2026-10-07_001.mp4", "x.bbl", 2, 3.5, "note"),   # the match, as Db gives it
                         {"video": "2026-10-07_001.mp4", "bbl": "x.bbl", "arm": 2, "offset": 3.5, "note": "note"})
        r.set_note("2026-10-07-s", "session note")
        r.set_note("2026-10-07-s", "clip note", "2026-10-07_001.mp4")
        d = r.load("2026-10-07-s")
        self.assertEqual((d["note"], d["videos"][0]["note"], d["blackbox"], d["matches"][0]["arm"], d["moments"][0]["metrics"]),
                         ("session note", "clip note", ["x.bbl"], 2, {"k": 1}))
        self.assertEqual(r.unmatch("2026-10-07-s", "2026-10-07_001.mp4", 2), 1)
        self.assertTrue(r.untag("2026-10-07-s", "m01"))
        self.assertEqual(next(s for s in r.sessions() if s["session"] == "2026-10-07-s")["moments"], 0)
        self.assertEqual(r.purge("2026-10-07-s", days=0), [])          # nothing is missing
        self.assertFalse(r.untag("2026-10-07-s", "m99"))
        with self.assertRaises(RemoteError):
            r.set_match("2026-10-07-s", "nope.mp4", "x.bbl", "not-an-int", 0)

    def test_session_editing(self):
        r = self.r
        root = Path(self.tmp.name)
        (root / "data" / "videos" / "2026-10-08-e").mkdir()
        (root / "data" / "videos" / "2026-10-08-e" / "2026-10-08_001.mp4").write_bytes(b"")
        r.refresh("2026-10-08-e", probe_videos=False)
        r.tag("2026-10-08-e", "2026-10-08_001.mp4", 1, 2, "t", ["poi"])
        s = r.rename_session("2026-10-08-e", "2026-10-09-renamed")
        self.assertEqual((s["session"], s["date"], len(s["moments"])), ("2026-10-09-renamed", "2026-10-09", 1))
        self.assertTrue((root / "data" / "videos" / "2026-10-09-renamed" / "2026-10-08_001.mp4").exists())
        s = r.move_clip("2026-10-09-renamed", "001", "2026-10-09-other")
        self.assertEqual(([v["file"] for v in s["videos"]], len(s["moments"])), (["2026-10-08_001.mp4"], 1))
        self.assertTrue((root / "data" / "videos" / "2026-10-09-other" / "2026-10-08_001.mp4").exists())
        s = r.merge_sessions("2026-10-09-other", "2026-10-09-renamed")
        self.assertEqual(len(s["videos"]), 1)
        self.assertFalse(r.exists("2026-10-09-other"))
        with self.assertRaises(RemoteError):
            r.rename_session("2026-10-09-renamed", "not a session name")

    def test_cli_as_client(self):
        """The CLI on another machine: no data dir of its own, everything through the server."""
        root = Path(self.tmp.name)
        env = dict(os.environ, ACROSCOPE_URL=self.url, ACROSCOPE_DATA=str(root / "nowhere"),
                   ACROSCOPE_CACHE=str(root / "client-cache"), ACROSCOPE_DB=str(root / "unused.db"))

        def cli(*args):
            return subprocess.run([sys.executable, "-m", "acroscope.cli", *args], env=env, capture_output=True, text=True)
        self.r.refresh("2026-10-07-s", probe_videos=False)
        r = cli("attach", "2026-10-07-s", "x.bbl")                             # the server resolves the log, not the client
        self.assertEqual(r.returncode, 0, r.stderr)
        r = cli("match", "2026-10-07-s", "001", "x.bbl", "1", "0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)[0]["arm"], 1)
        r = cli("sessions", "2026-10-07-s")                                    # runs on the server: the arms are in its cache
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("x.bbl", r.stdout)
        self.assertNotIn("file not found", r.stdout)
        self.assertEqual(self.r.unmatch("2026-10-07-s", "2026-10-07_001.mp4", 1), 1)

    def test_what_needs_the_clips_runs_on_the_server(self):
        """A client has no clips: automatch runs where they are and the client says what the server said; a frame and
        a sheet are cut there and fetched, and the path a client prints is the copy in its own cache."""
        root = Path(self.tmp.name)
        env = dict(os.environ, ACROSCOPE_URL=self.url, ACROSCOPE_DATA=str(root / "nowhere"),
                   ACROSCOPE_CACHE=str(root / "client-cache-2"), ACROSCOPE_DB=str(root / "unused.db"))
        cli = lambda *args: subprocess.run([sys.executable, "-m", "acroscope.cli", *args], env=env, capture_output=True, text=True)
        S = "2026-09-29-client"
        (root / "data" / "videos" / S).mkdir()
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=2:s=160x120:r=30", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", str(root / "data" / "videos" / S / "2026-09-29_001.mp4")], check=True)
        self.r.refresh(S, probe_videos=False)
        said = self.r.cli(["automatch", S, "001"])                            # the server's own words, whichever OSD fonts it has
        r = cli("automatch", S, "001")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (said["code"], said["stdout"], said["stderr"]))
        self.assertIn("2026-09-29_001.mp4: ", r.stdout + r.stderr)
        self.assertNotIn("nowhere", r.stdout + r.stderr)                       # the clip was never looked for here
        for what, times in (("frame", ("0.5",)), ("sheet", ("0.5", "1.0"))):
            r = cli(what, S, "001", *times)
            self.assertEqual(r.returncode, 0, r.stderr)
            [path] = r.stdout.split()
            self.assertEqual(Path(path).parents[2], root / "client-cache-2", what)             # <cache>/frames/<session>/<file>
            self.assertEqual(Path(path).read_bytes()[:3], b"\xff\xd8\xff", what)              # a JPEG, here

    def test_undecoded_log_is_not_decoded_in_the_request(self):
        """A match on a log that is not in the cache yet: events and series answer empty and the decode runs in a
        child, as CLAUDE.md demands (the decoder holds the GIL for ~30 s per file)."""
        root = Path(self.tmp.name)
        S = "2026-10-06-cold"
        (root / "data" / "videos" / S).mkdir()
        for n in range(1, 5):
            (root / "data" / "videos" / S / f"2026-10-06_00{n}.mp4").write_bytes(b"")
        for b in ("z1.bbl", "z2.bbl", "z3.bbl", "z4.bbl"):
            (root / "data" / "blackbox" / b).write_bytes(b"")
        self.r.refresh(S, probe_videos=False)
        for n in range(1, 5):
            self.r.set_match(S, f"2026-10-06_00{n}.mp4", f"z{n}.bbl", 1, 0)
        get = lambda what, clip, extra="": json.loads(urllib.request.urlopen(f"{self.url}/api/session/{S}/{what}?video={clip}{extra}").read())
        self.assertEqual(get("events", "2026-10-06_001.mp4"), [])
        self.assertEqual(get("series", "2026-10-06_002.mp4"), [])
        with self.assertRaises(urllib.error.HTTPError) as cm:                   # metrics: 503 until the log is decoded
            get("metrics", "2026-10-06_003.mp4", "&from=0&to=1")
        self.assertEqual(cm.exception.code, 503)
        (root / "data" / "blackbox" / "z4.bbl").unlink()                           # a log that is gone: nothing, not a 404
        self.assertEqual(get("events", "2026-10-06_004.mp4"), [])
        with self.assertRaises(urllib.error.HTTPError) as cm:                   # metrics: a 404, not "try again" forever
            get("metrics", "2026-10-06_004.mp4", "&from=0&to=1")
        self.assertEqual(cm.exception.code, 404)
        self.assertIn("z4.bbl", json.loads(cm.exception.read())["error"])
        for _ in range(50):                                                        # the child decode of z1 lands in the cache
            if (root / "cache" / "arms" / "z1" / "arms.json").exists():
                break
            time.sleep(0.1)
        self.assertTrue((root / "cache" / "arms" / "z1" / "arms.json").exists())

    def test_sticks(self):
        """The virtual sticks over a clip: every arm's sticks each 20 ms in the picture's terms, Mode 2, every axis +
        = stick right or up (left stick: yaw, throttle 0..100; right stick: roll, pitch). rcCommand[2] is + for the
        left stick LEFT (metrics.CONVENTIONS), so yaw comes out negated."""
        root = Path(self.tmp.name)
        S = "2026-10-08-sticks"
        (root / "data" / "videos" / S).mkdir()
        (root / "data" / "videos" / S / "2026-10-08_001.mp4").write_bytes(b"")
        (root / "data" / "videos" / S / "2026-10-08_002.mp4").write_bytes(b"")
        (root / "data" / "blackbox" / "sticks.bbl").write_bytes(b"")
        step = lambda a, b: lambda t: a if t < 1 else b                     # one value for the first second, one after
        fake_arm(root / "cache", "sticks", 2.0, 200, {"rcCommand[0]": step(250, -500), "rcCommand[1]": step(-100, 500),
                                                      "rcCommand[2]": step(500, -250), "rcCommand[3]": step(1250, 2000)})
        self.r.refresh(S, probe_videos=False)
        self.r.set_match(S, "2026-10-08_001.mp4", "sticks.bbl", 1, 3.0)
        get = lambda clip, more="": json.loads(urllib.request.urlopen(f"{self.url}/api/session/{S}/sticks?video={clip}{more}").read())
        [s] = get("2026-10-08_001.mp4")
        self.assertEqual((s["offset"], s["arm"], s["bbl"], s["step"]), (3.0, 1, "sticks.bbl", 0.02))
        self.assertEqual(s["length"], 1.995)                                   # the player draws within offset .. offset + length
        self.assertEqual(len(s["roll"]), 100)                                  # 0 .. 1.995 s every 20 ms
        at = lambda i: {k: s[k][i] for k in ("throttle", "yaw", "pitch", "roll")}
        self.assertEqual(at(0), {"throttle": 25, "yaw": -100, "pitch": -20, "roll": 50})
        self.assertEqual(at(75), {"throttle": 100, "yaw": 50, "pitch": 100, "roll": -100})
        self.assertEqual(get("2026-10-08_002.mp4"), [])                       # no match, no sticks
        [fine] = get("2026-10-08_001.mp4", "&step=0")                         # no step at all: the finest there is, 10 ms
        self.assertEqual((fine["step"], len(fine["roll"])), (0.01, 200))

    def test_series(self):
        """The lanes under a clip, a row per step for each matched arm: the throttle in % of the stick's 1000..2000,
        the tilt in degrees, the battery in volts (the log counts hundredths) and the fastest axis in deg/s. A tenth
        of a second a row, or the step asked for."""
        root = Path(self.tmp.name)
        S = "2026-10-08-series"
        (root / "data" / "videos" / S).mkdir()
        (root / "data" / "videos" / S / "2026-10-08_001.mp4").write_bytes(b"")
        (root / "data" / "blackbox" / "series.bbl").write_bytes(b"")
        step = lambda a, b: lambda t: a if t < 1 else b                     # one value for the first second, one after
        cols = {f"{f}[{i}]": (lambda t: 0.0) for f in ("accSmooth", "gyroADC", "imuQuaternion") for i in range(3)}
        cols |= {"rcCommand[3]": step(1250, 2000), "vbatLatest": step(1580, 1490), "gyroADC[0]": step(-300, 20), "gyroADC[2]": step(40, 120)}
        fake_arm(root / "cache", "series", 2.0, 200, cols)
        self.r.refresh(S, probe_videos=False)
        self.r.set_match(S, "2026-10-08_001.mp4", "series.bbl", 1, 3.0)
        get = lambda more="": json.loads(urllib.request.urlopen(f"{self.url}/api/session/{S}/series?video=001{more}").read())
        [s] = get()
        self.assertEqual((s["offset"], s["arm"], s["bbl"], s["step"], s["length"]), (3.0, 1, "series.bbl", 0.1, 1.995))
        self.assertEqual(s["fields"], ["throttle", "tilt", "vbat", "gyro_max"])
        self.assertEqual(len(s["rows"]), 20)                                   # 0 .. 1.995 s every 100 ms
        self.assertEqual((s["rows"][0], s["rows"][-1]), ([25, 0, 15.8, 300], [100, 0, 14.9, 120]))
        [s] = get("&step=0.5")
        self.assertEqual((s["step"], s["rows"]), (0.5, [[25, 0, 15.8, 300]] * 2 + [[100, 0, 14.9, 120]] * 2))

    def test_suggestions_on_their_clips(self):
        """The suggestions of a session's arms. The API gives a clip its own (and the session all of them), each
        placed on its clip: video time = arm time + the match's offset. The CLI, run on the server, places a matched
        arm's the same way and lists the arms no clip is matched to as well, at their arm time, unless told
        --matched-only."""
        root = Path(self.tmp.name)
        S = "2026-09-28-suggestions"
        (root / "data" / "videos" / S).mkdir()
        logs = [f"BTFL_BLACKBOX_LOG_TEST_20260928_10000{n}" for n in (1, 2, 3)]
        for n, (log, at) in enumerate(zip(logs, (2.0, 1.0, 3.0)), 1):         # a roll in each log, half a second long, at `at`
            if n < 3:
                (root / "data" / "videos" / S / f"2026-09-28_00{n}.mp4").write_bytes(b"")
            (root / "data" / "blackbox" / f"{log}.bbl").write_bytes(b"")
            roll = lambda v, at=at: lambda t: v if at <= t < at + 0.5 else 0.0
            cols = {f"{f}[{i}]": (lambda t: 0.0) for f in ("accSmooth", "gyroADC", "gyroUnfilt", "rcCommand", "imuQuaternion") for i in range(3)}
            cols |= {"accSmooth[2]": lambda t: 2048.0, "gyroADC[0]": roll(500.0), "gyroUnfilt[0]": roll(500.0), "rcCommand[0]": roll(375.0),
                     "rcCommand[3]": lambda t: 1500.0, "vbatLatest": lambda t: 380.0}
            fake_arm(root / "cache", log, 5.0, 400, cols)
        self.r.refresh(S, probe_videos=False)
        self.r.set_match(S, "2026-09-28_001.mp4", logs[0] + ".bbl", 1, 10.0)
        self.r.set_match(S, "2026-09-28_002.mp4", logs[1] + ".bbl", 1, 4.0)
        self.r.attach(S, logs[2] + ".bbl")                                    # a log of the day no clip shows
        placed = lambda rows: sorted((e.get("video"), e.get("start"), e.get("end"), e["arm_from"], e["arm_to"]) for e in rows)
        get = lambda more="": json.loads(urllib.request.urlopen(f"{self.url}/api/session/{S}/events{more}").read())
        one, two = ("2026-09-28_001.mp4", 12.0, 12.5, 2.0, 2.5), ("2026-09-28_002.mp4", 5.0, 5.5, 1.0, 1.5)
        self.assertEqual(placed(get("?video=001")), [one])
        self.assertEqual(placed(get("?video=002")), [two])
        self.assertEqual(placed(get()), [one, two])
        cli = lambda *args: self.r.cli(["events", S, "--shipped", *args])
        out = cli("--json")
        self.assertEqual(out["code"], 0, out["stderr"])
        rows = json.loads(out["stdout"])
        self.assertEqual(placed([e for e in rows if "video" in e]), [one, two])
        self.assertEqual([(e["bbl"], e["arm"], e["arm_from"], e["arm_to"]) for e in rows if "video" not in e], [("260928_100003", 1, 3.0, 3.5)])
        self.assertEqual(len(json.loads(cli("--json", "--matched-only")["stdout"])), 2)
        said = cli()["stdout"].splitlines()
        self.assertEqual([line.split("|")[0].split()[:2] for line in said if "(no clip)" not in line], [["001", "0:12.0-0:12.5"], ["002", "0:05.0-0:05.5"]])
        self.assertEqual([line.split("|")[0].split()[:5] for line in said if "(no clip)" in line], [["arm", "1", "3.00-", "3.50", "(no"]])

    def test_a_clip_by_its_name_or_number(self):
        """#27: the clip-data calls take a clip as the CLI does, by file, readable name or number; `video=2026-10-14_010`
        gave [] where the file id gave the clip's suggestions. A clip that is not there is an error, not []."""
        root = Path(self.tmp.name)
        S = "2026-10-08-names"
        (root / "data" / "videos" / S).mkdir()
        (root / "data" / "videos" / S / "2026-10-08_001.mp4").write_bytes(b"")
        (root / "data" / "blackbox" / "names.bbl").write_bytes(b"")
        # what the detectors, the series, the sticks and the metrics read
        cols = {f"{f}[{i}]": (lambda t: 0.0) for f in ("accSmooth", "gyroADC", "gyroUnfilt") for i in range(3)}
        cols |= {f"rcCommand[{i}]": (lambda t: 0.0) for i in range(3)} | {"rcCommand[3]": lambda t: 1500.0, "vbatLatest": lambda t: 4.0}
        cols |= {f"imuQuaternion[{i}]": (lambda t: 0.0) for i in range(3)}
        fake_arm(root / "cache", "names", 2.0, 200, cols)
        self.r.refresh(S, probe_videos=False)
        self.r.set_match(S, "2026-10-08_001.mp4", "names.bbl", 1, 3.0)
        get = lambda what, clip: json.loads(urllib.request.urlopen(f"{self.url}/api/session/{S}/{what}?video={clip}").read())
        for what in ("events", "series", "sticks"):
            by_file = get(what, "2026-10-08_001.mp4")
            if what != "events":
                self.assertTrue(by_file, what)                                        # the arm is there
            self.assertEqual(get(what, "001"), by_file, what)
            self.assertEqual(get(what, "2026-10-08_001"), by_file, what)
        m = lambda clip: json.loads(urllib.request.urlopen(f"{self.url}/api/session/{S}/metrics?video={clip}&from=3.5&to=4.5").read())
        self.assertEqual(m("001"), m("2026-10-08_001.mp4"))
        for what in ("events", "series", "sticks"):
            with self.assertRaises(urllib.error.HTTPError, msg=what) as cm:
                urllib.request.urlopen(f"{self.url}/api/session/{S}/{what}?video=999")
            self.assertEqual(cm.exception.code, 404, what)

    def test_moment_times_are_checked(self):
        self.r.refresh("2026-10-07-s", probe_videos=False)
        for start, end in ((1e400, 2), (float("nan"), 2), (5, 1)):
            with self.assertRaises(RemoteError, msg=(start, end)):
                self.r.tag("2026-10-07-s", "2026-10-07_001.mp4", start, end, "bad", [])
        d = json.loads(urllib.request.urlopen(self.url + "/api/session/2026-10-07-s/data").read())
        self.assertEqual([m for m in d["moments"] if m["title"] == "bad"], [])
        req = urllib.request.Request(self.url + "/api/session/2026-10-07-s/moment", method="POST",
                                     data=b'{"video": "2026-10-07_001.mp4", "start": 5, "end": 1, "title": "bad"}')
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 400)                                    # a client error, not a 500

    def test_head_sends_no_body(self):
        # a raw socket: http.client's buffered reader would swallow a stray body and hide the bug
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as c:
            c.sendall(b"HEAD /api/store HTTP/1.1\r\nHost: localhost\r\n\r\n")
            head = b""
            while b"\r\n\r\n" not in head:
                head += c.recv(4096)
            self.assertTrue(head.startswith(b"HTTP/1.1 200"), head[:40])
            self.assertEqual(head.split(b"\r\n\r\n", 1)[1], b"")
            c.settimeout(0.5)
            with self.assertRaises(TimeoutError):                            # nothing more arrives: no body
                c.recv(4096)

    def test_merge_a_cut_short_import(self):
        # #16: an import cut short came in as <date>-unsorted (two clips and the log), the restart under the right
        # name (one clip). Renaming onto the existing name refuses; merging takes clips, log, matches, moments, note.
        r = self.r
        root = Path(self.tmp.name)
        for sess, clips in (("2026-10-11-unsorted", ["2026-10-11_001.mp4", "2026-10-11_002.mp4"]), ("2026-10-11-bea", ["2026-10-11_005.mp4"])):
            (root / "data" / "videos" / sess).mkdir()
            for c in clips:
                (root / "data" / "videos" / sess / c).write_bytes(b"")
            r.refresh(sess, probe_videos=False)
        (root / "data" / "blackbox" / "BTFL_x.bbl").write_bytes(b"")
        r.attach("2026-10-11-unsorted", "BTFL_x.bbl")
        r.set_match("2026-10-11-unsorted", "2026-10-11_001.mp4", "BTFL_x.bbl", 1, 2.5)
        r.tag("2026-10-11-unsorted", "2026-10-11_002.mp4", 1, 2, "t", ["poi"])
        r.set_note("2026-10-11-unsorted", "cut short")
        with self.assertRaisesRegex(RemoteError, "exists"):
            r.rename_session("2026-10-11-unsorted", "2026-10-11-bea")
        s = r.merge_sessions("2026-10-11-unsorted", "2026-10-11-bea")
        self.assertEqual(sorted(v["file"] for v in s["videos"]), ["2026-10-11_001.mp4", "2026-10-11_002.mp4", "2026-10-11_005.mp4"])
        self.assertEqual(s["blackbox"], ["BTFL_x.bbl"])
        self.assertEqual([(m["video"], m["arm"]) for m in s["matches"]], [("2026-10-11_001.mp4", 1)])
        self.assertEqual(len(s["moments"]), 1)
        self.assertIn("cut short", s["note"])
        self.assertFalse(r.exists("2026-10-11-unsorted"))
        self.assertFalse((root / "data" / "videos" / "2026-10-11-unsorted").exists())

    def test_delete_a_clip(self):
        # a no-signal clip goes: the file (and its original) into trash/<today>/<session>/, its rows out; a refresh
        # does not bring it back
        r = self.r
        root = Path(self.tmp.name)
        S = "2026-10-12-del"
        (root / "data" / "videos" / S).mkdir()
        for c in ("2026-10-12_001.mp4", "2026-10-12_002.mp4"):
            (root / "data" / "videos" / S / c).write_bytes(b"x")
        r.refresh(S, probe_videos=False)
        r.set_match(S, "2026-10-12_002.mp4", "x.bbl", 1, 0.5)
        r.tag(S, "2026-10-12_002.mp4", 1, 2, "static", [])
        d = r.delete_clip(S, "002")
        self.assertEqual((d["video"], d["matches"], d["moments"]), ("2026-10-12_002.mp4", 1, 1))
        self.assertFalse((root / "data" / "videos" / S / "2026-10-12_002.mp4").exists())
        self.assertTrue((root / "data" / d["trash"]).is_file())
        self.assertRegex(d["trash"], rf"^trash/\d{{4}}-\d{{2}}-\d{{2}}/{S}/2026-10-12_002.mp4$")
        s = r.refresh(S, probe_videos=False)
        self.assertEqual([v["file"] for v in s["videos"]], ["2026-10-12_001.mp4"])
        self.assertEqual((s["matches"], s["moments"]), ([], []))
        with self.assertRaises(RemoteError):
            r.delete_clip(S, "002")                                  # gone already

    def test_delete_a_session(self):
        """A session goes whole through the API (#23): its folder, its own log and its rows away, one entry in the bin
        with its clips under it. A session is not played. Asked back, nothing moves until the server's turn, which
        brings it back with its log, its match and its moment. A session that is not there is a 404, a name that is
        none a 400. The CLI on another machine deletes the same way, and wants --yes when moments or matches go."""
        root, r = Path(self.tmp.name), self.r
        S, LOG = "2026-10-22-junk", "junk_20261022_120000.bbl"
        (root / "data" / "videos" / S).mkdir()
        for c in ("2026-10-22_001.mp4", "2026-10-22_002.mp4"):
            (root / "data" / "videos" / S / c).write_bytes(b"x")
        (root / "data" / "blackbox" / LOG).write_bytes(b"a log")
        r.refresh(S, probe_videos=False)
        r.attach(S, LOG)
        r.set_match(S, "2026-10-22_002.mp4", LOG, 1, 0.5)
        r.tag(S, "2026-10-22_002.mp4", 1, 2, "static", [])
        cli = lambda *a: subprocess.run([sys.executable, "-m", "acroscope.cli", *a], env=dict(self.env, ACROSCOPE_URL=self.url),
                                        capture_output=True, text=True)
        delete = lambda name: urllib.request.urlopen(urllib.request.Request(f"{self.url}/api/session/{name}", method="DELETE"))
        for name, code in (("2026-10-22-nowhere", 404), ("..%2Fvideos", 404), (f"x%2F{S}", 400), (f"x%5C{S}", 400)):
            with self.subTest(name):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    delete(name)
                self.assertEqual(e.exception.code, code)
        got = cli("session", "delete-session", S)
        self.assertNotEqual(got.returncode, 0)
        self.assertIn("its 1 moment and 1 match go with it", got.stderr)
        self.assertTrue((root / "data" / "videos" / S / "2026-10-22_002.mp4").is_file())
        d = r.delete_session(S)
        self.assertEqual({k: d[k] for k in ("session", "clips", "logs", "matches", "moments")}, {"session": S, "clips": 2, "logs": 1, "matches": 1, "moments": 1})
        self.assertRegex(d["trash"], rf"^trash/\d{{4}}-\d{{2}}-\d{{2}}/{S}$")
        self.assertFalse((root / "data" / "videos" / S).exists() or (root / "data" / "blackbox" / LOG).exists())
        self.assertNotIn(S, [s["session"] for s in r.sessions()])
        with self.assertRaises(RemoteError):
            r.delete_session(S)                                      # gone already
        listed = lambda: json.loads(urllib.request.urlopen(self.url + "/api/bin").read())
        whole = next(it for it in listed() if it["kind"] == "session" and it["name"] == S)
        self.assertEqual((whole["clips"], whole["logs"], whole["moments"], whole["matches"], whole["session"]), (2, 1, 1, 1, S))
        self.assertEqual([it["name"] for it in listed() if it.get("of") == whole["id"]], ["2026-10-22_001", "2026-10-22_002"])
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"{self.url}/api/bin/{whole['id']}/play")
        self.assertEqual((e.exception.code, json.loads(e.exception.read())["error"]), (409, f"{S} is a session: its clips are played, each by itself"))
        post = lambda body: urllib.request.urlopen(urllib.request.Request(f"{self.url}/api/bin/{whole['id']}/restore", data=json.dumps(body).encode(), method="POST"))
        with post({}) as f:
            self.assertEqual(json.loads(f.read())["asked"], True)
        self.assertFalse((root / "data" / "videos" / S).exists())    # asked: the turn moves it, not the request
        turn = lambda: subprocess.run([sys.executable, "-c", "from acroscope.server import jobs\njobs.ingest_pending()"],
                                      env=self.env, capture_output=True, text=True, check=True)
        turn()
        s = r.load(S)
        self.assertEqual(([v["file"] for v in s["videos"]], s["blackbox"], [(m["video"], m["bbl"]) for m in s["matches"]], [m["title"] for m in s["moments"]]),
                         (["2026-10-22_001.mp4", "2026-10-22_002.mp4"], [LOG], [("2026-10-22_002.mp4", LOG)], ["static"]))
        self.assertEqual((root / "data" / "blackbox" / LOG).read_bytes(), b"a log")
        self.assertFalse([it for it in listed() if it["name"] == S or it.get("of") == whole["id"]])
        got = cli("session", "delete-session", S, "--yes")           # a client's CLI: through the server
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual((json.loads(got.stdout)["session"], S in [s["session"] for s in r.sessions()]), (S, False))
        got = cli("bin")
        self.assertRegex(got.stdout, rf"(?m)^  {whole['id']}  {S} \(1 kB\) session deleted, 2 clips and 1 log, with 1 moments and 1 matches")

    def test_the_bin(self):
        """The clips in trash/ by id, each played (one too short to keep, MJPEG as the DVR wrote it, as an H.264 copy,
        made again once another clip lands at its place; a deleted one as it is) and asked back, both kinds: nothing
        moves until the server's turn brings it in, a deleted clip into a session named when its own is gone. A body
        or a `to` that is no session name is a 400, an id the bin has not a 404, never a path; what goes wrong is said
        in the bin's own words. The CLI asks the same way through the server, and cannot make the server do it now."""
        from datetime import datetime, timezone
        from acroscope.store.db import Db
        root, r, today = Path(self.tmp.name), self.r, datetime.now(timezone.utc).date().isoformat()
        S, G = "2026-10-21-bin", "2026-10-21-ground"
        (root / "data" / "videos" / S).mkdir()
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=2:s=160x120:r=30", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", str(root / "data" / "videos" / S / "2026-10-21_001.mp4")], check=True)
        (root / "data" / "videos" / S / "2026-10-21_002.mp4").write_bytes(b"x")
        r.refresh(S, probe_videos=False)
        clip = (root / "data" / "videos" / S / "2026-10-21_001.mp4").read_bytes()
        for c in ("001", "002"):
            r.delete_clip(S, c)
        short = root / "data" / "trash" / today / G / "short" / "VID0001.mov"
        short.parent.mkdir(parents=True)
        mjpeg = lambda d, f: subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=d={d}:s=160x120:r=30", "-c:v", "mjpeg",
                                             "-q:v", "5", "-pix_fmt", "yuvj420p", str(f)], check=True)
        mjpeg(2, short)
        db = Db(root / "t.db")
        db.set_batch("20261021-ground", status="done", session=G)
        db.add_batch_clip("20261021-ground", "VID0001.mov", "", G, trash=str(short.relative_to(root / "data")), length=2.0)
        listed = lambda: {it["name"]: it for it in json.loads(urllib.request.urlopen(self.url + "/api/bin").read())}
        items = listed()
        self.assertEqual({n: (it["kind"], it["session"]) for n, it in items.items() if n.startswith("2026-10-21") or n == "VID0001.mov"},
                         {"2026-10-21_001": ("deleted", S), "2026-10-21_002": ("deleted", S), "VID0001.mov": ("short", G)})
        self.assertEqual((items["2026-10-21_001"]["size"], items["VID0001.mov"]["size"]), (len(clip), short.stat().st_size))
        play = lambda it: urllib.request.urlopen(self.url + f"/api/bin/{it['id']}/play")
        with play(items["2026-10-21_001"]) as f:
            self.assertEqual((f.headers["Content-Type"], f.read()), ("video/mp4", clip))
        probe = lambda body: (root / "px.mp4").write_bytes(body) and subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name:format=duration", "-of", "csv=p=0", str(root / "px.mp4")],
            capture_output=True, text=True).stdout.split()
        with play(items["VID0001.mov"]) as f:
            body = f.read()
        self.assertEqual(body[4:8], b"ftyp")
        codec, length = probe(body)
        self.assertEqual((codec, round(float(length))), ("h264", 2))
        req = urllib.request.Request(self.url + f"/api/bin/{items['VID0001.mov']['id']}/play", headers={"Range": "bytes=0-9"})
        with urllib.request.urlopen(req) as f:
            self.assertEqual((f.status, f.read()), (206, body[:10]))
        mjpeg(1, short)                                                        # another clip at the same place: its own copy
        with play(items["VID0001.mov"]) as f:
            self.assertEqual(round(float(probe(f.read())[1])), 1)
        post = lambda it, body=None: urllib.request.urlopen(urllib.request.Request(
            self.url + f"/api/bin/{it}/restore", data=json.dumps({} if body is None else body).encode(), method="POST"))
        turn = lambda: subprocess.run([sys.executable, "-c", "from acroscope.server import jobs\njobs.ingest_pending()"],
                                      env=self.env, capture_output=True, text=True, check=True)
        with post(items["2026-10-21_001"]["id"]) as f:
            self.assertEqual((json.loads(f.read())["asked"], listed()["2026-10-21_001"]["asked"] is not None), (True, True))
        self.assertFalse((root / "data" / "videos" / S / "2026-10-21_001.mp4").exists())    # asked: the turn moves it, not the request
        turn()
        self.assertEqual((root / "data" / "videos" / S / "2026-10-21_001.mp4").read_bytes(), clip)
        self.assertIn("2026-10-21_001.mp4", [v["file"] for v in r.load(S)["videos"]])
        self.assertNotIn("2026-10-21_001", listed())
        db.delete_session(S)                                                   # gone the way no merge or rename follows
        shutil.rmtree(root / "data" / "videos" / S)
        with self.assertRaises(urllib.error.HTTPError) as e:
            post(items["2026-10-21_002"]["id"])
        self.assertEqual((e.exception.code, json.loads(e.exception.read())["session"]), (409, True))
        (root / "data" / "videos" / "2026-10-21-other").mkdir()
        with post(items["2026-10-21_002"]["id"], {"to": "2026-10-21-other"}) as f:
            self.assertEqual(json.loads(f.read())["session"], "2026-10-21-other")
        for bad in ([1], "x", {"to": 5}, {"to": ["2026-10-21-other"]}, {"to": "../videos"}, {"to": "2026-10-21-other\n"}):
            with self.subTest(bad):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    post(items["VID0001.mov"]["id"], bad)
                self.assertEqual(e.exception.code, 400)
        self.assertNotIn("asked", listed()["VID0001.mov"])
        cli = lambda *a: subprocess.run([sys.executable, "-m", "acroscope.cli", *a], env=dict(self.env, ACROSCOPE_URL=self.url),
                                        capture_output=True, text=True)
        got = cli("bin", "--json")                                             # a client's CLI: through the server
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("VID0001.mov", [it["name"] for it in json.loads(got.stdout)])
        got = cli("bin", "restore", items["VID0001.mov"]["id"], "--now")
        self.assertNotEqual(got.returncode, 0)
        self.assertIn("--now", got.stderr)
        self.assertNotIn("asked", listed()["VID0001.mov"])
        got = cli("bin", "restore", items["VID0001.mov"]["id"])
        self.assertEqual((got.returncode, json.loads(got.stdout)["asked"]), (0, True), got.stderr)
        self.assertTrue(short.is_file() and listed()["VID0001.mov"]["asked"])
        turn()
        self.assertNotIn("VID0001.mov", listed())
        self.assertEqual(len(r.load(G)["videos"]), 1)
        self.assertNotIn("2026-10-21_002", listed())
        broken = root / "data" / "trash" / today / G / "short" / "VID0002.mov"
        broken.write_bytes(b"not a clip")
        with self.assertRaises(urllib.error.HTTPError) as e:
            play(listed()["VID0002.mov"])
        said = json.loads(e.exception.read())["error"]
        self.assertEqual((e.exception.code, said), (500, "the preview could not be made (the server's log has more)"))
        unreadable = root / "data" / "trash" / today / G / "broken" / "VID0003.mov"           # #76: set aside, nothing to play
        unreadable.parent.mkdir(parents=True)
        unreadable.write_bytes(b"not a clip")
        db.add_batch_clip("20261021-ground", "VID0003.mov", "", G, trash=str(unreadable.relative_to(root / "data")),
                          error="ffprobe exited 1: VID0003.mov: Invalid data found when processing input")
        for ask in (lambda it: play(it), lambda it: post(it["id"])):
            with self.assertRaises(urllib.error.HTTPError) as e:
                ask(listed()["VID0003.mov"])
            self.assertIn(e.exception.code, (400, 409))                         # refused, not the server failing
            self.assertIn("cannot be read", json.loads(e.exception.read())["error"])
        self.assertTrue(unreadable.is_file())
        for path in ("/api/bin/0123456789/play", "/api/bin/..%2F..%2Ft.db/play"):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(self.url + path)
            self.assertEqual(e.exception.code, 404, path)
        with self.assertRaises(urllib.error.HTTPError) as e:
            post("0123456789")
        self.assertEqual(e.exception.code, 404)

    def test_no_session_from_nothing(self):
        # a session that is neither in the database nor on disk is not created by a refresh or a page asking for it:
        # a probe still running for a session merged or renamed away meanwhile brought it back empty (#16)
        r = self.r
        with self.assertRaises(RemoteError):
            r.refresh("2026-10-20-nothing", probe_videos=False)
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(self.url + "/api/session/2026-10-20-nothing")
        self.assertEqual(e.exception.code, 404)
        self.assertNotIn("2026-10-20-nothing", [s["session"] for s in r.sessions()])
        # a folder not registered yet is registered, as before
        (Path(self.tmp.name) / "data" / "videos" / "2026-10-20-new").mkdir()
        urllib.request.urlopen(self.url + "/api/session/2026-10-20-new").read()
        self.assertTrue(r.exists("2026-10-20-new"))

    def test_cli_proxy(self):
        r = self.r
        out = r.cli(["tags"])
        self.assertEqual(out["code"], 0, out["stderr"])
        self.assertIn("tricks", out["stdout"])
        with self.assertRaises(RemoteError):
            r.cli(["serve"])                                   # not for clients
        # the file endpoint hands out cache files only, and a proxied command gets names, never paths
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("not for the client")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(self.url + "/api/file?path=" + str(outside))
        self.assertEqual(cm.exception.code, 403)
        with self.assertRaises(RemoteError):
            r.cli(["frame", "2026-10-07-s", str(outside), "0"])
        # nor a bare file name that happens to sit in the server's working directory (the image's /app: Dockerfile)
        here = Path.cwd() / "cli-probe.bbl"
        here.write_bytes(b"H Product:Blackbox flight data recorder\n")
        self.addCleanup(here.unlink)
        out = r.cli(["arms", here.name])
        self.assertNotEqual(out["code"], 0)
        self.assertIn("0 blackbox files match", out["stderr"])
        out = r.cli(["frame", "2026-10-07-s", "README.md", "0"])
        self.assertIn("no such clip", out["stderr"])

    def test_unknown_session_is_404_and_edits_take_names_only(self):
        before = [s["session"] for s in self.r.sessions()]
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(self.url + "/api/session/not-a-session")
        self.assertEqual(cm.exception.code, 404)
        self.assertEqual([s["session"] for s in self.r.sessions()], before)          # a GET registers nothing
        outside = Path(self.tmp.name) / "outside_dir"
        outside.mkdir()
        with self.assertRaises(RemoteError):
            self.r.rename_session("../../outside_dir", "2026-01-01-pwn")
        self.assertTrue(outside.is_dir())                                           # nothing moved
        with self.assertRaises(RemoteError):
            self.r.refresh("../../outside_dir", probe_videos=False)

    def test_file_routes_stay_inside_their_dirs(self):
        # an encoded slash in a path segment must not walk out of videos/ or static/ (the database sits two up)
        for path in ("/video/..%2F../t.db", "/frame/..%2F../t.db/0", "/static/..%2F..%2Fpyproject.toml", "/blackbox/..%2F..%2Ft.db"):
            with self.assertRaises(urllib.error.HTTPError, msg=path) as cm:
                urllib.request.urlopen(self.url + path)
            self.assertEqual(cm.exception.code, 404, path)
        self.assertTrue((Path(self.tmp.name) / "t.db").exists())
        elsewhere = Path(self.tmp.name) / "elsewhere"                        # a session folder that is a symlink still serves
        elsewhere.mkdir()
        (elsewhere / "2026-10-04_001.mp4").write_bytes(b"")
        (Path(self.tmp.name) / "data" / "videos" / "2026-10-04-link").symlink_to(elsewhere)
        self.assertEqual(urllib.request.urlopen(self.url + "/video/2026-10-04-link/2026-10-04_001.mp4").status, 200)

    def test_a_log_downloads_as_itself(self):
        """The player's ⤓ on a log: the .bbl as it is, saved under its own name (for Blackbox Explorer)."""
        r = urllib.request.urlopen(self.url + "/blackbox/" + urllib.parse.quote("dump #2.bbl"))
        self.assertEqual((r.status, r.headers["Content-Type"], r.headers["Content-Length"], r.headers["Content-Disposition"]),
                         (200, "application/octet-stream", str(len(LOG_BYTES)), "attachment; filename*=UTF-8''dump%20%232.bbl"))
        self.assertEqual(r.read(), LOG_BYTES)

    def test_fetch_log_brings_a_log_to_the_client(self):
        """#21: `acroscope fetch-log <bbl>` saves the .bbl as it is on the client, through the same GET /blackbox/<file>
        the player's ⤓ uses: by its file name, or by a fragment unique among the logs the sessions know. Not a
        proxied command: it runs here, so it needs no deploy. Anything but a log in blackbox/ is refused."""
        import io
        from contextlib import redirect_stdout
        from unittest import mock
        from acroscope import cli
        from acroscope.store import sessions
        self.r.refresh("2026-10-07-s", probe_videos=False)
        self.r.attach("2026-10-07-s", "dump #2.bbl")
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "got.bbl"
            self.assertEqual(self.r.fetch_log("dump #2.bbl", dest), dest)
            self.assertEqual(dest.read_bytes(), LOG_BYTES)
            with self.assertRaises(RemoteError):
                self.r.fetch_log("x.csv", Path(tmp) / "no.csv")
            self.assertFalse((Path(tmp) / "no.csv").exists())
            out = io.StringIO()
            with mock.patch.object(sessions, "SERVER_URL", self.url), mock.patch.object(sessions, "_store", None), redirect_stdout(out):
                cli.main(["fetch-log", "dump #", "--to", tmp])                       # a fragment, resolved through the sessions
                cli.main(["fetch-log", "dump #2.bbl", "--to", tmp])                  # the exact name, no lookup
            got = Path(tmp) / "dump #2.bbl"
            self.assertEqual(out.getvalue().splitlines(), [str(got)] * 2)
            self.assertEqual(got.read_bytes(), LOG_BYTES)
            with mock.patch.object(sessions, "SERVER_URL", self.url), mock.patch.object(sessions, "_store", None), \
                    redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
                cli.main(["fetch-log", "nothing-like-it", "--to", tmp])
        self.r.detach("2026-10-07-s", "dump #2.bbl")

    def test_fetch_log_without_a_server(self):
        """Local store: the log is already here. Without --to its path is printed; with --to it is copied there."""
        import io
        from contextlib import redirect_stdout
        from unittest import mock
        from acroscope import cli
        from acroscope.store import sessions
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "logs").mkdir()
            (Path(tmp) / "logs" / "L_20261007.bbl").write_bytes(LOG_BYTES)
            out = io.StringIO()
            with mock.patch.object(sessions, "SERVER_URL", ""), mock.patch.object(sessions, "_store", None), \
                    mock.patch.object(blackbox, "BLACKBOX_DIR", Path(tmp) / "logs"), redirect_stdout(out):
                cli.main(["fetch-log", "20261007"])
                cli.main(["fetch-log", "20261007", "--to", str(Path(tmp) / "out")])
            self.assertEqual(out.getvalue().splitlines(), [str(Path(tmp) / "logs" / "L_20261007.bbl"), str(Path(tmp) / "out" / "L_20261007.bbl")])
            self.assertEqual((Path(tmp) / "out" / "L_20261007.bbl").read_bytes(), LOG_BYTES)
        # only logs, only in blackbox/ itself, never through a link: a missing one, a CSV beside them, a symlink
        # to the database, a subfolder
        self.assertEqual(urllib.request.urlopen(self.url + "/blackbox/LOUD.BBL").read(), b"upper case")
        for path in ("nope.bbl", "x.csv", "db.bbl", "sub%2Fx.bbl", "x.bbl/more"):
            with self.assertRaises(urllib.error.HTTPError, msg=path) as cm:
                urllib.request.urlopen(self.url + "/blackbox/" + path)
            self.assertEqual(cm.exception.code, 404, path)

    def session(self, name):
        d = Path(self.tmp.name) / "data" / "videos" / name
        d.mkdir()
        (d / f"{name[:10]}_001.mp4").write_bytes(b"")
        self.r.refresh(name, probe_videos=False)

    def test_move_a_log(self):
        """⇄ in one request: into an existing session only, out of this one with its matches."""
        for s in ("2026-10-08-a", "2026-10-08-b"):
            self.session(s)
        self.r.attach("2026-10-08-a", "x.bbl")
        self.r.set_match("2026-10-08-a", "001", "x.bbl", 1, 2.0)
        with self.assertRaises(RemoteError):
            self.r.move_log("2026-10-08-a", "x.bbl", "2026-10-08-typo")
        with self.assertRaises(RemoteError):                          # nor a session made by attaching to a typo
            self.r.attach("2026-10-08-typo", "x.bbl")
        self.assertFalse(self.r.exists("2026-10-08-typo"))
        self.assertEqual(self.r.move_log("2026-10-08-a", "x.bbl", "2026-10-08-b"), ["x.bbl"])
        a = self.r.load("2026-10-08-a")
        self.assertEqual((a["blackbox"], a["matches"]), ([], []))

    def test_overview_names_a_log_whose_file_is_gone(self):
        self.session("2026-10-06-gone")
        (Path(self.tmp.name) / "data" / "blackbox" / "gone.bbl").write_bytes(b"")
        self.r.attach("2026-10-06-gone", "gone.bbl")
        (Path(self.tmp.name) / "data" / "blackbox" / "gone.bbl").unlink()
        o = self.r._call("GET", "/api/session/2026-10-06-gone")
        self.assertEqual(o["blackbox_gone"], ["gone.bbl"])

    def test_free_text_may_hold_a_slash(self):
        """#32: the server refuses a '/' in what names a file (session, clip, log: a path would point ffmpeg or the
        decoder anywhere on the host), not in free text: a moment's title, --note, --tags ("725 deg/s")."""
        self.session("2026-10-06-slash")
        r = self.r._call("POST", "/api/cli", {"args": ["tag", "2026-10-06-slash", "001", "1", "2", "roll at 725 deg/s",
                                                      "--note", "pitch 2/3 of the way", "--tags", "roll,a/b"]})
        self.assertEqual(r["code"], 0, r["stderr"])
        titles = {m["title"]: (m["note"], m["tags"]) for m in self.r.load("2026-10-06-slash")["moments"]}
        self.assertEqual(titles["roll at 725 deg/s"], ("pitch 2/3 of the way", ["roll", "a/b"]))
        for args in (["sessions", "../2026-10-07-s"], ["tag", "../../x", "001", "1", "2", "t"], ["frame", "2026-10-07-s", "../../t.db", "1"],
                     ["arms", "/etc/passwd"], ["match", "2026-10-07-s", "001", "a/b.bbl", "1", "2"]):
            with self.assertRaises(RemoteError, msg=args) as cm:
                self.r._call("POST", "/api/cli", {"args": args})
            self.assertIn("paths are not accepted", str(cm.exception), args)
        for args in (["tag", "2026-10-07-s"], ["serve"], []):                            # not a command a client may run
            with self.assertRaises(RemoteError, msg=args):
                self.r._call("POST", "/api/cli", {"args": args})

    def test_places_api(self):
        """#127: a session's place and tags, and the places, over the API (and through the CLI's client)."""
        r, S = self.r, "2026-10-06-places"
        r.refresh(S, probe_videos=False)
        said = {"session": S, "date": "2026-10-06", "place": "park", "tags": ["race-practice"], "note": ""}
        self.assertEqual(r.describe(S, place="park", tags=["race-practice"]), said)
        self.assertEqual(r.describe(S, tags=["gear-test"]), {**said, "tags": ["gear-test"]})             # what is not named stays
        moved = r.describe(S, note="moved", date="2026-10-08")                                       # the note and the date in the same go
        self.assertEqual((moved["session"], moved["note"], moved["place"]), ("2026-10-08-places", "moved", "park"))
        with self.assertRaises(RemoteError) as e:
            r.describe("2026-10-08-places", place="wood", note="x", date="2026-02-30")
        self.assertIn("not a date", str(e.exception))
        self.assertEqual((r.load("2026-10-08-places")["note"], len(r.places())), ("moved", 1))
        self.assertEqual(r.describe("2026-10-08-places", date="2026-10-06", note="")["session"], S)
        d = r.load(S)
        self.assertEqual((d["place"], d["tags"]), ("park", ["gear-test"]))
        self.assertEqual(r._call("GET", r._s(S))["place"], "park")                    # the session as the player loads it
        row = next(s for s in r.sessions() if s["session"] == S)
        self.assertEqual((row["place"], row["tags"], row["flights"], row["air"], row["crafts"], row["moment_tags"], row["duration"]),
                         ("park", ["gear-test"], 0, None, [], {}, 0))
        self.assertEqual([(p["name"], p["sessions"]) for p in r.places()], [("park", 1)])
        self.assertEqual(r.set_place("park", "#010203")["color"], "#010203")
        self.assertEqual(r.rename_place("park", "city park")["name"], "city park")
        self.assertEqual(r.load(S)["place"], "city park")
        self.assertIsNone(r.describe(S, place=None)["place"])
        self.assertEqual(r.load(S)["tags"], ["gear-test"])
        self.assertTrue(r.delete_place("city park"))
        self.assertFalse(r.delete_place("city park"))
        self.assertEqual(r.places(), [])
        for bad in ({"place": "a\nb"}, {"place": 7}, {"tags": "gear-test"}, {"tags": [3]}):
            with self.assertRaises(RemoteError, msg=bad) as e:
                r._call("POST", r._s(S) + "/describe", bad)
            self.assertIn("ValueError", str(e.exception))                             # a 400, said as one
        with self.assertRaises(RemoteError):
            r.set_place("park", "red")
        with self.assertRaises(RemoteError) as e:
            r.describe("2026-10-20-nowhere", place="park")
        self.assertIn("no such session", str(e.exception))
        self.assertNotIn("2026-10-20-nowhere", [s["session"] for s in r.sessions()])
        self.assertEqual(r.places(), [])                                               # a refused write named no place
        self.assertEqual(r.load(S)["place"], None)

    def test_a_body_that_is_not_one_is_refused_as_such(self):
        """A value the server does not take is a 400 that says so, never a 500, and changes nothing."""
        r, S = self.r, "2026-10-06-places"
        r.refresh(S, probe_videos=False)
        self.addCleanup(lambda: r.delete_place("shape"))
        r.set_place("shape", "#010203")
        for path, body in [("/api/places", b) for b in ([], 5, {"name": None, "rename": "x"}, {"name": "shape", "color": 5}, {"name": "shape", "rename": None},
                                                       {"name": "shape", "rename": "x", "color": "#040506"}, {"name": 5}, {})] + \
                          [(r._s(S) + "/describe", b) for b in (5, ["place"], [], "place")]:
            req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), method="POST")
            with self.assertRaises(urllib.error.HTTPError, msg=(path, body)) as e:
                urllib.request.urlopen(req)
            self.assertEqual(e.exception.code, 400, (path, body))
            self.assertTrue(json.loads(e.exception.read())["error"])
        self.assertEqual([(p["name"], p["color"]) for p in r.places()], [("shape", "#010203")])

    def test_the_session_list_through_the_server(self):
        """The list where there is no data is the server's as it comes, its counts from the cache included."""
        from unittest import mock
        from acroscope.store import sessions
        self.r.refresh("2026-10-06-places", probe_videos=False)
        with mock.patch.object(sessions, "SERVER_URL", self.url), mock.patch.object(sessions, "_store", None):
            rows = sessions.listing()
        self.assertEqual(rows, self.r.sessions())
        self.assertIn("air", rows[0])

    def test_a_moments_tags_are_words(self):
        r, S = self.r, "2026-10-06-places"
        r.refresh(S, probe_videos=False)
        for bad in ([["x"]], [7], "roll"):
            with self.assertRaises(RemoteError, msg=bad) as e:
                r.tag(S, "2026-10-06_001.mp4", 1, 2, "", bad)
            self.assertIn("ValueError", str(e.exception))
        self.assertEqual(r.load(S)["moments"], [])
        self.assertIn(S, [s["session"] for s in r.sessions()])

    def test_tags_api(self):
        r = self.r
        t = r.tags()
        self.assertIn("tricks", [c["name"] for c in t["categories"]])
        r.set_category("cruise", "#00ff00")
        r.set_tag("hover", "cruise", "#010101")
        t = r.tags()
        self.assertIn({"name": "hover", "category": "cruise", "color": "#010101", "pos": max(x["pos"] for x in t["tags"])}, t["tags"])
        self.assertTrue(r.delete_tag("hover"))
        self.assertTrue(r.delete_category("cruise"))
        with self.assertRaises(RemoteError):
            r.set_tag("x", "no-such-category")
        r.refresh("2026-10-05-tags", probe_videos=False)
        r.tag("2026-10-05-tags", "2026-10-05_001.mp4", 1, 2, "t", ["flip", "custom"])
        self.assertEqual(r.tag_usage("2026-10-05-tags"), {"flip": 1, "custom": 1})

    def test_tricks_api(self):
        """#45: the tricks in force, and the pilot's layer in the database: read, replaced whole (checked first),
        cleared; the suggestions follow the layer on the next look."""
        r = self.r
        root = Path(self.tmp.name)
        S = "2026-10-09-tricks"
        (root / "data" / "videos" / S).mkdir()
        (root / "data" / "videos" / S / "2026-10-09_001.mp4").write_bytes(b"")
        (root / "data" / "blackbox" / "roll.bbl").write_bytes(b"")
        # a 250 deg right roll at 2.0-2.5 s with the stick behind it: a roll attempt by default, a roll to a beginner
        cols = {f"{f}[{i}]": (lambda t: 0.0) for f in ("accSmooth", "gyroADC", "gyroUnfilt") for i in range(3)}
        cols |= {"accSmooth[2]": lambda t: 2048.0, "gyroADC[0]": lambda t: 500.0 if 2.0 <= t < 2.5 else 0.0, "gyroUnfilt[0]": lambda t: 500.0 if 2.0 <= t < 2.5 else 0.0}
        cols |= {f"rcCommand[{i}]": (lambda t: 0.0) for i in range(3)} | {"rcCommand[0]": lambda t: 375.0 if 2.0 <= t < 2.5 else 0.0, "rcCommand[3]": lambda t: 1500.0, "vbatLatest": lambda t: 380.0}
        cols |= {f"imuQuaternion[{i}]": (lambda t: 0.0) for i in range(3)}
        fake_arm(root / "cache", "roll", 5.0, 400, cols)
        r.refresh(S, probe_videos=False)
        r.set_match(S, "2026-10-09_001.mp4", "roll.bbl", 1, 10.0)
        events = lambda: [e["title"] for e in json.loads(urllib.request.urlopen(f"{self.url}/api/session/{S}/events?video=001").read())]
        self.assertEqual(events(), ["right roll attempt, 249 deg"])
        d = r.tricks()
        self.assertEqual(d["params"]["flip_min_deg"], {"value": 270, "default": 270, "source": d["sources"][0]})
        self.assertFalse(d["database"])
        self.assertIn("roll", [t["id"] for t in d["tricks"]])
        self.assertIsNone(r.setting("tricks"))
        empty = json.loads(urllib.request.urlopen(self.url + "/api/tricks/layer").read())
        self.assertEqual((empty["layer"], empty["updated_at"], len(empty["etag"])), ({}, None, 12))
        # a bad layer is refused with the place named, and nothing changes
        with self.assertRaises(RemoteError) as cm:
            r.set_setting("tricks", {"version": 1, "params": {"flip_min_dg": 240}})
        self.assertIn("flip_min_dg", str(cm.exception))
        self.assertIsNone(r.setting("tricks"))
        with self.assertRaises(RemoteError):
            r.set_setting("tricks", [1, 2])
        # the pilot's layer lands and the suggestions follow it, no restart
        row = r.set_setting("tricks", {"version": 1, "skill": "beginner"})
        self.assertEqual(row["value"], {"version": 1, "skill": "beginner"})
        self.assertEqual(r.setting("tricks")["value"], {"version": 1, "skill": "beginner"})
        self.assertEqual(events(), ["right roll"])
        d = r.tricks()
        self.assertEqual((d["skill"], d["database"], d["params"]["flip_min_deg"]["value"], d["params"]["flip_min_deg"]["source"]), ("beginner", True, 240, "preset beginner"))
        d = r.tricks(craft="OttO")
        self.assertEqual(d["craft"], "OttO")
        self.assertTrue(r.delete_setting("tricks"))
        self.assertFalse(r.delete_setting("tricks"))
        self.assertEqual(events(), ["right roll attempt, 249 deg"])
        with self.assertRaises(RemoteError):
            r.setting("other")
        # the file is for sharing: the layer out as a tricks file, one in as the layer
        import tomllib
        r.set_setting("tricks", {"version": 1, "params": {"flip_min_deg": 240}})
        resp = urllib.request.urlopen(self.url + "/api/tricks/export")
        self.assertEqual(resp.headers["Content-Type"], "text/plain; charset=utf-8")
        self.assertIn('filename="acroscope-tricks.toml"', resp.headers["Content-Disposition"])
        text = resp.read().decode()
        self.assertTrue(text.startswith("# acroscope tricks, exported"))
        self.assertEqual(tomllib.loads(text), {"version": 1, "params": {"flip_min_deg": 240}})
        post = lambda body: json.loads(urllib.request.urlopen(urllib.request.Request(self.url + "/api/tricks/import", data=json.dumps(body).encode(), method="POST",
                                                                                      headers={"Content-Type": "application/json"})).read())
        self.assertEqual(post({"text": 'skill = "beginner"\n', "mode": "merge"})["layer"], {"version": 1, "params": {"flip_min_deg": 240}, "skill": "beginner"})
        self.assertEqual(post({"text": 'version = 1\nskill = "advanced"\n'})["layer"], {"version": 1, "skill": "advanced"})
        self.assertEqual(r.setting("tricks")["value"], {"version": 1, "skill": "advanced"})
        for bad in ({"text": "[params]\nflip_min_dg = 1\n"}, {"text": "not = [toml"}, {"text": 3}, {"text": "version = 1", "mode": "append"}):
            with self.assertRaises(urllib.error.HTTPError, msg=bad) as cm:
                post(bad)
            self.assertEqual(cm.exception.code, 400)
        self.assertEqual(r.setting("tricks")["value"], {"version": 1, "skill": "advanced"})
        r.delete_setting("tricks")
        # the review of #49: no files through the proxy; a write says what it started from; a layer a later release
        # broke leaves the shipped tricks in force and the suggestions answering
        for args in (["tricks", "export", "pyproject.toml"], ["tricks", "import", "compose.yaml"]):
            with self.assertRaises(RemoteError, msg=args):
                r.cli(args)
        layer = lambda: json.loads(urllib.request.urlopen(self.url + "/api/tricks/layer").read())
        etag0 = layer()["etag"]
        put = lambda body, etag=None: urllib.request.urlopen(urllib.request.Request(self.url + "/api/tricks/layer" + (f"?etag={etag}" if etag else ""),
                                                                                    data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"}))
        first = json.loads(put({"version": 1, "skill": "beginner"}, etag0).read())
        with self.assertRaises(urllib.error.HTTPError) as cm:
            put({"version": 1, "params": {"flip_min_deg": 250}}, etag0)                      # from the layer before the first write
        self.assertEqual(cm.exception.code, 409)
        self.assertEqual(layer()["layer"], {"version": 1, "skill": "beginner"})                # the first write stands
        put({"version": 1, "params": {"flip_min_deg": 250}}, first["etag"])
        self.assertEqual(layer()["layer"], {"version": 1, "params": {"flip_min_deg": 250}})
        import sqlite3
        db = sqlite3.connect(root / "t.db")
        db.execute("UPDATE settings SET value = ? WHERE key = 'tricks'", (json.dumps({"version": 1, "params": {"roll_hold_share": 0.85}}),))
        db.commit(); db.close()
        d = r.tricks()
        self.assertIn("roll_hold_share", d["layer_error"])
        self.assertFalse(d["database"])
        self.assertEqual(events(), ["right roll attempt, 249 deg"])                             # the shipped tricks, no 500
        self.assertEqual(layer()["layer"], {"version": 1, "params": {"roll_hold_share": 0.85}})   # still there to repair
        r.delete_setting("tricks")
        self.assertIsNone(r.tricks()["layer_error"])


if __name__ == "__main__":
    unittest.main()


class JobTest(unittest.TestCase):
    """The same command started again while it runs (a reload of the player, then 🎯 again) is the same job: two
    `automatch --write` children on one session would race each other's matches."""
    def test_a_running_job_is_not_started_twice(self):
        import threading
        from unittest import mock
        from acroscope.server import jobs
        go, calls = threading.Event(), []

        def run(args, timeout=0):
            calls.append(args)
            go.wait(5)
            return {"stdout": "", "stderr": "", "code": 0}
        with mock.patch.object(jobs, "run_cli", run):
            args = ["automatch", "2026-10-15-x", "--unmatched", "--write"]
            a, b = jobs.start_job(args), jobs.start_job(list(args))
            c = jobs.start_job(["automatch", "2026-10-15-y", "--unmatched", "--write"])
            self.assertEqual(a, b)
            self.assertNotEqual(a, c)
            go.set()
            for _ in range(200):                                      # both children done
                if all(jobs._jobs[j]["done"] for j in (a, c)):
                    break
                time.sleep(0.01)
        self.assertEqual(len(calls), 2)

    def test_what_the_ingest_child_says_goes_into_the_servers_log(self):
        """Ingest's child writes each clip as it goes and a failure whole on stderr, into the server's log (a retry
        once wiped the only other copy of a failure); the other children stay quiet there."""
        from unittest import mock
        from acroscope.server import jobs
        heard = []
        with mock.patch.object(jobs.subprocess, "run", lambda cmd, **k: heard.append((cmd[3:], k["stderr"])) or subprocess.CompletedProcess(cmd, 0)), \
             mock.patch.object(jobs.ingest, "pending", lambda: ["20261011-120000-b"]), mock.patch.object(jobs.trash, "asked", lambda: []):
            jobs.ingest_pending()
            jobs._cli("automatch", "2026-10-11-x")
        self.assertEqual(heard, [(["ingest", "20261011-120000-b"], None), (["automatch", "2026-10-11-x"], subprocess.DEVNULL)])

    def test_a_run_the_last_server_left_running_is_failed_at_start(self):
        """A redeploy during an ingest takes its child along: the batch said "running" for good, with no error and
        so no retry. At the next start it is failed, saying why, and either retry takes it."""
        from unittest import mock
        from acroscope.server import jobs
        from acroscope.store.db import Db
        with tempfile.TemporaryDirectory() as tmp:
            db = Db(Path(tmp) / "t.db")
            db.ensure_session("2026-10-11-x")                               # not a first start: nothing to import
            db.run_batch("lost", "T1")
            db.set_batch("kept", status="done")
            # a start also clears what preparations left (drop.settle): of this test's folders, never the process's own
            with mock.patch.object(jobs.sessions, "store", lambda: db), mock.patch.object(jobs.sessions, "remote", lambda: False), \
                    mock.patch.object(jobs.drop, "DROP_DIR", Path(tmp) / "drop"), mock.patch.object(jobs.drop, "CACHE_DIR", Path(tmp) / "cache"):
                left = Path(tmp) / "prep" / "d0123456789" / "20261011-100000-ab12" / ".VID0001.mov.abcdefgh"
                left.mkdir(parents=True)
                jobs.first_start()
            self.assertFalse((Path(tmp) / "prep").exists())
            self.assertEqual({b["id"]: (b["status"], b["error"]) for b in db.batches()},
                             {"lost": ("failed", "Interrupted: the server stopped during the run"), "kept": ("done", None)})
            self.assertTrue(db.retry_batch("lost"))
