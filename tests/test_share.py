"""Sharing one trick (#57): a moment rendered as a static bundle on a secret link.

The store's rows, the window and the stick samples, the bundle (a cut of the clip without sound or metadata and
one HTML file that names nothing and fetches nothing), the push and revoke hooks, expiry through housekeeping, and
the command through a server as the CLI on another machine runs it. The clip is made with ffmpeg, the arm is a
fake in the cache (sticks only)."""
import array
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from acroscope import share
from acroscope.sources import blackbox
from acroscope.store.db import Db

SESSION = "2026-10-04-motor-jitter-testing"
REPO = "https://github.com/szrudi/acroscope"               # the footer's one link out
CLIP = "2026-10-04_001.mp4"
LOG = "BTFL_BLACKBOX_LOG_TEST_20261004_120000.bbl"
PY = sys.executable


def make_clip(path: Path, seconds: float = 8.0) -> None:
    """A test pattern with a sound track and metadata that must not reach a share."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=d={seconds}:s=160x120:r=30",
                    "-f", "lavfi", "-i", f"sine=f=440:d={seconds}", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "32k", "-shortest",
                    "-metadata", "title=SECRET-TITLE", "-metadata", "comment=SECRET-COMMENT", "-movflags", "+faststart", str(path)], check=True)


def fake_arm(cache: Path, stem: str, length: float, rate: float, cols: dict, index: int = 1) -> None:
    """A decoded arm in the cache as index_bbl would leave it: `cols` maps a field to a function of the arm time.
    A second arm (index 2) joins the first in the log's index."""
    n = int(length * rate)
    t = array.array("d", (i / rate for i in range(n)))
    meta = {"bbl": stem, "file": stem + ".bbl", "index": index, "frames": n, "length": t[-1], "rate": rate, "fields": ["time", *cols]}
    (cache / "arms" / stem).mkdir(parents=True, exist_ok=True)
    blackbox._save(meta, t, {k: array.array("f", (f(x) for x in t)) for k, f in cols.items()}, cache / "arms" / stem / f"arm-{index:02d}.bin")
    idx_path = cache / "arms" / stem / "arms.json"
    idx = json.loads(idx_path.read_text()) if idx_path.exists() else {"v": blackbox.INDEX_VERSION, "file": stem + ".bbl", "stem": stem, "date": "2026-10-04", "arms": [], "boots": []}
    idx["arms"] = [a for a in idx["arms"] if a["index"] != index] + [{k: v for k, v in meta.items() if k != "fields"}]
    idx_path.write_text(json.dumps(idx))


def build(root: Path) -> dict:
    """A data dir with one 8 s clip, one (empty) log whose arm 1 is a fake of 3 s in the cache: roll 50 %, pitch
    -20 %, yaw stick 60 % LEFT (rcCommand[2] +), throttle rising 10 %/s. The environment for a CLI against it."""
    data, cache = root / "data", root / "cache"
    (data / "videos" / SESSION).mkdir(parents=True)
    (data / "blackbox").mkdir()
    (data / "blackbox" / LOG).write_bytes(b"")
    make_clip(data / "videos" / SESSION / CLIP)
    fake_arm(cache, LOG[:-4], 3.0, 100, {"rcCommand[0]": lambda t: 250.0, "rcCommand[1]": lambda t: -100.0,
                                          "rcCommand[2]": lambda t: 300.0, "rcCommand[3]": lambda t: 1000.0 + 100.0 * t})
    return dict(os.environ, ACROSCOPE_DATA=str(data), ACROSCOPE_DB=str(root / "t.db"), ACROSCOPE_CACHE=str(cache),
                ACROSCOPE_URL="", ACROSCOPE_SHARES=str(root / "shares"), ACROSCOPE_SHARE_URL="https://share.example",
                ACROSCOPE_SHARE_PUSH="", ACROSCOPE_SHARE_REVOKE="")


def cli(env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([PY, "-m", "acroscope.cli", *args], env=env, capture_output=True, text=True)


def ffprobe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:format_tags:stream=codec_type,codec_name",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


class PureTest(unittest.TestCase):
    def test_token(self):
        toks = {share.new_token() for _ in range(50)}
        self.assertEqual(len(toks), 50)
        for t in toks:
            self.assertRegex(t, r"^[a-z0-9]{24}$")                       # lower case: a case-blind file system keeps them apart
            self.assertTrue(share.token_ok(t))
        for bad in ("", "../x", "ABCDEFGHIJKLMNOPQRSTUVWX", "a" * 15, "a" * 65, "abc/def", "abcdefghijklmnopqrstuvw.", "-abcdefghijklmnopqrstuvwx"):
            self.assertFalse(share.token_ok(bad), bad)

    def test_expiry(self):
        now = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(share.parse_expiry("30d", now), "2026-11-21T12:00:00+00:00")
        self.assertEqual(share.parse_expiry("12h", now), "2026-10-23T00:00:00+00:00")
        self.assertEqual(share.parse_expiry("2w", now), "2026-11-05T12:00:00+00:00")
        self.assertEqual(share.parse_expiry("90m", now), "2026-10-22T13:30:00+00:00")
        self.assertIsNone(share.parse_expiry("never", now))
        for bad in ("", "soon", "30", "-3d", "3 d", "1y", "0.5d"):
            with self.assertRaises(ValueError, msg=bad):
                share.parse_expiry(bad, now)

    def test_expiry_past_the_calendar_is_a_bad_spec(self):
        """#124: it raised OverflowError, which the API answers with a 500."""
        now = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)
        for bad in ("500000w", "99999999999999999999d"):                  # past the last date, past a timedelta
            with self.assertRaisesRegex(ValueError, "a number and a unit", msg=bad):
                share.parse_expiry(bad, now)

    def test_window(self):
        """The moment plus the padding, clamped to the clip; a share is one trick, not a clip."""
        self.assertEqual(share.window(4.0, 5.0, 2.0, 60.0), (2.0, 7.0))
        self.assertEqual(share.window(1.0, 5.0, 2.0, 6.0), (0.0, 6.0))          # clamped at both ends
        self.assertEqual(share.window(4.0, 4.0, 0.0, 60.0), (3.75, 4.25))        # a point: half a second around it
        self.assertEqual(share.window(0.0, 0.0, 0.0, 60.0), (0.0, 0.5))           # a point at an edge: the half second grows inwards (#58 review)
        self.assertEqual(share.window(60.0, 60.0, 0.0, 60.0), (59.5, 60.0))
        for start, end, pad, dur in ((float("nan"), float("nan"), 0.0, 60.0), (float("-inf"), float("inf"), 0.0, 60.0),
                                     (1.0, 2.0, float("nan"), 60.0), (1.0, 2.0, 0.0, float("inf"))):
            with self.assertRaises(ValueError, msg=(start, end, pad, dur)):        # not the whole clip by a NaN slipping past the clamps
                share.window(start, end, pad, dur)
        for start, end, pad, dur in ((4.0, 5.0, share.PAD_MAX + 0.1, 60.0), (4.0, 5.0, -1.0, 60.0),
                                     (4.0, 4.0 + share.MAX_SECONDS, 2.0, 600.0), (70.0, 80.0, 2.0, 60.0)):
            with self.assertRaises(ValueError, msg=(start, end, pad, dur)):
                share.window(start, end, pad, dur)

    def test_the_default_padding(self):
        """A short moment gets 2 s each side; one of 10 s or longer is shared as it was marked."""
        for start, end, pad in ((3.0, 4.0, 2.0), (5.0, 5.0, 2.0), (1.0, 10.99, 2.0), (1.0, 11.0, 0.0), (1.0, 40.0, 0.0),
                                (6.4, 16.4, 0.0)):                    # ten seconds, which a float makes 9.999999999999998
            self.assertEqual(share.default_pad(start, end), pad, (start, end))

    def test_stick_samples(self):
        """The four channels over the window, every step, in the picture's terms (Mode 2, + = right or up, yaw
        negated as the player's API does); null where the arm does not cover the video."""
        n = 300
        t = array.array("d", (i / 100 for i in range(n)))
        cols = {"rcCommand[0]": array.array("f", [250.0] * n), "rcCommand[1]": array.array("f", [-100.0] * n),
                "rcCommand[2]": array.array("f", [300.0] * n), "rcCommand[3]": array.array("f", (1000.0 + 100.0 * x for x in t))}
        arm = blackbox.Arm({"bbl": "x", "file": "x.bbl", "index": 1, "frames": n, "length": t[-1], "rate": 100.0, "fields": ["time", *cols]}, t, cols)
        s = share.stick_samples(arm, offset=2.0, w0=2.0, w1=5.0, step=0.02)
        self.assertEqual(s["step"], 0.02)
        self.assertEqual(len(s["throttle"]), 151)
        self.assertEqual((s["roll"][0], s["pitch"][0], s["yaw"][0], s["throttle"][0]), (50, -20, -60, 0))
        self.assertEqual(s["throttle"][50], 10)                                   # one second in: 10 %
        self.assertEqual(s["throttle"][149], 30)                                  # 2.98 s: the last frame at or before
        self.assertEqual([s[k][150] for k in ("roll", "pitch", "yaw", "throttle")], [None] * 4)   # 3.0 s: past the arm
        s = share.stick_samples(arm, offset=4.0, w0=2.0, w1=5.0, step=0.5)       # the arm starts 2 s into the window
        self.assertEqual(s["throttle"], [None, None, None, None, 0, 5, 10])

    def test_page_escapes_and_names_nothing(self):
        html = share.page('<b>hi</b> & "you" </script>', {"step": 0.02, "throttle": [1], "yaw": [2], "pitch": [3], "roll": [None]})
        self.assertIn("&lt;b&gt;hi&lt;/b&gt; &amp; &quot;you&quot; &lt;/script&gt;", html)
        self.assertNotIn("<b>hi", html)
        self.assertIn('<meta name="robots" content="noindex', html)
        self.assertIn('"roll": [null]', html)
        self.assertEqual({r for r in re.findall(r'(?:src|href)=["\']([^"\']+)', html) if not r.startswith("data:")}, {"clip.mp4", REPO})   # nothing else is fetched (the favicon is inline); one link out
        self.assertEqual(re.findall(r"https?://[^\"'<\s]+", html), [REPO])                            # the only address in the page
        self.assertIn('<link rel="icon" href="data:image/svg+xml;base64,', html)
        self.assertIn("<header>", html)
        self.assertIn("<title>&lt;b&gt;hi&lt;/b&gt; &amp; &quot;you&quot; &lt;/script&gt;</title>", html)
        html = share.page("", None)
        self.assertIn("<title>acroscope</title>", html)
        self.assertIn("const STICKS = null;", html)

    def test_hook_runs_without_a_shell(self):
        """The push/revoke command: split like a shell would, {dir} and {token} filled in per argument, no shell
        (a token is [a-z0-9] and a dir is ours, but a shell would be one more thing to get right)."""
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.txt"
            share.run_hook(f'{PY} -c "import sys; open(sys.argv[1], \'w\').write(sys.argv[2] + chr(10) + sys.argv[3])" {out} {{dir}} "x {{token}} y"',
                           "abc123", Path("/some where/abc123"))
            self.assertEqual(out.read_text(), "/some where/abc123\nx abc123 y")
            with self.assertRaises(share.ShareError) as cm:
                share.run_hook(f'{PY} -c "import sys; sys.stderr.write(\'boom\'); sys.exit(3)"', "abc123", Path(tmp))
            self.assertIn("boom", str(cm.exception))
            self.assertIn("3", str(cm.exception))


class DbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Db(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_rows_and_states(self):
        past = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0).isoformat()
        future = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0).isoformat()
        a = self.db.add_share("a" * 24, SESSION, CLIP, "m01", 3.0, 6.0, "half roll", future)
        self.assertEqual(a["state"], "active")
        self.db.add_share("b" * 24, SESSION, CLIP, "m01", 3.0, 6.0, "old", past)
        self.db.add_share("c" * 24, SESSION, CLIP, None, 1.0, 2.0, "forever", None)
        self.assertEqual([r["token"] for r in self.db.shares()], ["a" * 24, "c" * 24])            # active only
        self.assertEqual({r["token"]: r["state"] for r in self.db.shares(all=True)}, {"a" * 24: "active", "b" * 24: "expired", "c" * 24: "active"})
        self.assertTrue(self.db.revoke_share("c" * 24))
        self.assertFalse(self.db.revoke_share("c" * 24))                                          # once
        self.assertFalse(self.db.revoke_share("nope"))
        self.assertEqual(self.db.share("c" * 24)["state"], "revoked")
        self.assertIsNotNone(self.db.share("c" * 24)["revoked_at"])
        self.assertEqual([r["token"] for r in self.db.shares()], ["a" * 24])
        self.assertIsNone(self.db.share("zzz"))
        with self.assertRaises(Exception):
            self.db.add_share("a" * 24, SESSION, CLIP, "m01", 3.0, 6.0, "again", future)          # a token is used once

    def test_update_and_the_settings_remembered(self):
        """The row keeps what the bundle was made with (sticks, sound, the poster time) and `update_share` changes
        the window, the text, the expiry and those; a database from before the columns gets them."""
        import sqlite3
        other = Path(self.tmp.name) / "old.db"
        c = sqlite3.connect(other)
        c.executescript("""CREATE TABLE shares (token TEXT PRIMARY KEY, session TEXT NOT NULL, video TEXT NOT NULL, moment TEXT,
                           start REAL NOT NULL, end REAL NOT NULL, text TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, expires_at TEXT, revoked_at TEXT);
                           INSERT INTO shares VALUES ('o' || substr('oooooooooooooooooooooooo', 1, 23), 's', 'v.mp4', 'm01', 1, 2, 'old', '2026-10-01T00:00:00+00:00', NULL, NULL)""")
        c.commit(); c.close()
        old = Db(other)
        row = old.share("o" * 24)
        self.assertEqual((row["sticks"], row["audio"], row["poster"]), (None, None, None))                 # from before: unknown
        self.db.add_share("a" * 24, SESSION, CLIP, "m01", 3.0, 6.0, "half roll", None, sticks=True, audio=False, poster=4.5)
        r = self.db.share("a" * 24)
        self.assertEqual((r["sticks"], r["audio"], r["poster"]), (True, False, 4.5))
        r = self.db.update_share("a" * 24, start=2.0, end=5.0, text="edited", expires_at="2099-12-01T00:00:00+00:00", sticks=False, audio=True, poster=None)
        self.assertEqual((r["start"], r["end"], r["text"], r["expires_at"], r["sticks"], r["audio"], r["poster"], r["state"]),
                         (2.0, 5.0, "edited", "2099-12-01T00:00:00+00:00", False, True, None, "active"))
        self.assertEqual(self.db.update_share("a" * 24, text="again")["text"], "again")                  # the rest kept
        self.assertEqual(self.db.share("a" * 24)["start"], 2.0)
        self.assertIsNone(self.db.update_share("nope", text="x"))

    def test_rows_follow_a_rename_and_a_move(self):
        self.db.upsert_video(SESSION, CLIP)
        self.db.add_share("a" * 24, SESSION, CLIP, "m01", 3.0, 6.0, "x", None)
        self.db.rename_session(SESSION, "2026-10-04-renamed")
        self.assertEqual(self.db.share("a" * 24)["session"], "2026-10-04-renamed")
        self.db.move_clip("2026-10-04-renamed", CLIP, "2026-10-04-other")
        self.assertEqual((self.db.share("a" * 24)["session"], self.db.share("a" * 24)["video"]), ("2026-10-04-other", CLIP))

    def test_a_share_follows_its_moment_through_a_renumbering_and_loses_it_when_it_goes(self):
        """#58 review: a move renumbers a moment whose id the target session uses, and the share must point at the
        moment it was made from, not at the target's other m01; a moment that is deleted (untag, purge, a clip
        deleted) leaves the share without one, since the next moment may get that id again."""
        A, B = SESSION, "2026-10-04-other"
        self.db.upsert_video(A, CLIP)
        self.db.upsert_video(B, "2026-10-04_009.mp4")
        self.db.tag(B, "2026-10-04_009.mp4", 1, 2, "theirs", [])                              # B's m01
        m = self.db.tag(A, CLIP, 3, 4, "ours", [])                                             # A's m01
        other = self.db.tag(A, CLIP, 5, 6, "also ours", [])                                    # A's m02
        self.db.add_share("a" * 24, A, CLIP, m["id"], 2.0, 5.0, "x", None)
        self.db.add_share("b" * 24, A, CLIP, other["id"], 4.0, 7.0, "y", None)
        self.db.add_share("c" * 24, A, CLIP, None, 0.0, 1.0, "no moment", None)
        self.db.move_clip(A, CLIP, B)
        moved = {x["title"]: x["id"] for x in self.db.load(B)["moments"]}
        self.assertEqual(moved["theirs"], "m01")
        self.assertNotEqual(moved["ours"], "m01")                                               # renumbered
        self.assertEqual((self.db.share("a" * 24)["session"], self.db.share("a" * 24)["moment"]), (B, moved["ours"]))
        self.assertEqual((self.db.share("b" * 24)["session"], self.db.share("b" * 24)["moment"]), (B, moved["also ours"]))
        self.assertEqual((self.db.share("c" * 24)["session"], self.db.share("c" * 24)["moment"]), (B, None))
        self.db.untag(B, moved["ours"])
        self.assertIsNone(self.db.share("a" * 24)["moment"])
        self.assertEqual(self.db.share("b" * 24)["moment"], moved["also ours"])
        self.db.delete_clip(B, CLIP)
        self.assertIsNone(self.db.share("b" * 24)["moment"])
        self.assertEqual(self.db.share("b" * 24)["state"], "active")                            # the share itself stays: the record
        self.db.upsert_video(A, "2026-10-04_002.mp4", missing_since="2026-10-01T00:00:00+00:00")
        p = self.db.tag(A, "2026-10-04_002.mp4", 1, 2, "gone soon", [])
        self.db.add_share("d" * 24, A, "2026-10-04_002.mp4", p["id"], 0.0, 3.0, "z", None)
        self.db.purge(A, days=0)
        self.assertIsNone(self.db.share("d" * 24)["moment"])


class ShareTest(unittest.TestCase):
    """The command against a local store: the bundle, what it leaves out, the hooks, expiry."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.env = build(cls.root)
        r = cli(cls.env, "refresh", SESSION)
        assert r.returncode == 0, r.stderr
        assert cli(cls.env, "match", SESSION, "001", LOG, "1", "2").returncode == 0      # arm 1 covers video 2.0-4.99
        assert cli(cls.env, "tag", SESSION, "001", "3", "4", "half roll", "--tags", "roll").returncode == 0     # m01
        assert cli(cls.env, "tag", SESSION, "001", "6", "7", "late", "--tags", "roll").returncode == 0          # m02: no arm there
        assert cli(cls.env, "tag", SESSION, "001", "0", "8", "whole", "--tags", "poi").returncode == 0          # m03

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def names(self) -> set:
        """What is in the shares dir (nothing, before the first share)."""
        d = self.root / "shares"
        return {p.name for p in d.iterdir()} if d.is_dir() else set()

    def share(self, *args, env=None, ok=True):
        r = cli(env or self.env, "share", SESSION, *args)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertNotIn("Traceback", r.stderr)
        return r.stderr

    def test_bundle(self):
        s = self.share("m01", "--pad", "1")
        self.assertRegex(s["token"], r"^[a-z0-9]{24}$")
        self.assertEqual(s["url"], f"https://share.example/{s['token']}/")
        self.assertEqual((s["start"], s["end"], s["text"], s["sticks"]), (2.0, 5.0, "half roll", True))
        self.assertEqual(s["expires_at"][:10], (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%d"))   # 30 days by default
        d = self.root / "shares" / s["token"]
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["clip.mp4", "index.html"])
        self.assertEqual(list((self.root / "shares").glob(".staging/*")), [])             # nothing half-rendered left
        # the clip: the window, one video stream, no sound, nothing from the source's metadata
        p = ffprobe(d / "clip.mp4")
        self.assertAlmostEqual(float(p["format"]["duration"]), 3.0, delta=0.15)
        self.assertEqual([(st["codec_type"], st["codec_name"]) for st in p["streams"]], [("video", "h264")])
        self.assertNotIn("title", p["format"].get("tags", {}))
        self.assertNotIn("comment", p["format"].get("tags", {}))
        self.assertNotIn(b"SECRET", (d / "clip.mp4").read_bytes())
        # the page: the sticks of the window inline, null past the arm, the text, and nothing that names the source
        html = (d / "index.html").read_text()
        m = re.search(r"const STICKS = (.*?);\n", html)
        sticks = json.loads(m.group(1))
        self.assertEqual(sticks["step"], 0.02)
        self.assertEqual(len(sticks["throttle"]), 151)
        self.assertEqual((sticks["roll"][0], sticks["pitch"][0], sticks["yaw"][0], sticks["throttle"][0]), (50, -20, -60, 0))
        self.assertEqual(sticks["throttle"][100], 20)
        self.assertIsNone(sticks["throttle"][150])
        self.assertIn(">half roll<", html)
        for secret in (SESSION, CLIP, LOG, LOG[:-4], "m01", "2026-10-04", "2026", str(self.root)):
            self.assertNotIn(secret, html, secret)
        self.assertEqual({r for r in re.findall(r'(?:src|href)=["\']([^"\']+)', html) if not r.startswith("data:")}, {"clip.mp4", REPO})
        self.assertEqual(re.findall(r"https?://[^\"'<\s]+", html), [REPO])
        self.assertIn('name="robots" content="noindex', html)
        # the root of the shares dir answers with a page of its own that lists nothing
        root_html = (self.root / "shares" / "index.html").read_text()
        self.assertNotIn(s["token"], root_html)
        # listed, as the CLI on another machine would see it
        r = cli(self.env, "shares", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = [x for x in json.loads(r.stdout) if x["token"] == s["token"]]
        self.assertEqual((rows[0]["state"], rows[0]["url"], rows[0]["moment"], rows[0]["session"]), ("active", s["url"], "m01", SESSION))
        r = cli(self.env, "shares")
        self.assertIn(s["token"], r.stdout)
        self.assertIn("half roll", r.stdout)
        self.assertIn(" 001 ", r.stdout)                                                    # the clip by its readable name's number

    def test_text_and_expiry_options(self):
        s = self.share("m01", "--text", '<b>hi</b> & a 1/2 roll', "--expires", "never")
        self.assertIsNone(s["expires_at"])
        html = (self.root / "shares" / s["token"] / "index.html").read_text()
        self.assertIn("&lt;b&gt;hi&lt;/b&gt; &amp; a 1/2 roll", html)
        self.assertNotIn("<b>hi", html)
        err = self.share("m01", "--expires", "soon", ok=False)
        self.assertIn("soon", err)
        err = self.share("m01", "--pad", "11", ok=False)
        self.assertIn("pad", err)

    def test_needs_a_match_unless_told_otherwise(self):
        err = self.share("m02", ok=False)
        self.assertIn("--no-sticks", err)
        self.assertEqual([p.name for p in (self.root / "shares").glob("*") if p.is_dir() and p.name.startswith(".")], [])
        s = self.share("m02", "--no-sticks", "--pad", "0.5")
        self.assertEqual((s["sticks"], s["start"], s["end"]), (False, 5.5, 7.5))
        self.assertIn("const STICKS = null;", (self.root / "shares" / s["token"] / "index.html").read_text())
        err = self.share("m09", ok=False)                                                 # no such moment
        self.assertIn("m09", err)

    def test_window_is_clamped_to_the_clip(self):
        s = self.share("m03", "--pad", "3", "--no-sticks")                                # the whole clip: no arm covers its start
        self.assertEqual((s["start"], s["end"]), (0.0, 8.0))
        self.assertAlmostEqual(float(ffprobe(self.root / "shares" / s["token"] / "clip.mp4")["format"]["duration"]), 8.0, delta=0.15)

    def test_a_long_moment_is_shared_as_marked(self):
        """The default window of a moment of 10 s is the moment, of a shorter one the moment and 2 s each side; what
        is said wins over it, a padding of 0 included."""
        long = "2026-10-04-long"
        (self.root / "data" / "videos" / long).mkdir()
        make_clip(self.root / "data" / "videos" / long / CLIP, 16)
        self.assertEqual(cli(self.env, "refresh", long).returncode, 0)
        ids = [json.loads(cli(self.env, "tag", long, "001", a, b, "laps").stdout)["id"] for a, b in (("3", "13"), ("3", "12.5"))]

        def window(mid, *args):
            r = cli(self.env, "share", long, mid, "--no-sticks", *args)
            self.assertEqual(r.returncode, 0, r.stderr)
            s = json.loads(r.stdout)
            return s["start"], s["end"], s["token"]
        for mid, args, want in ((ids[0], (), (3.0, 13.0)), (ids[0], ("--pad", "2"), (1.0, 15.0)), (ids[0], ("--from", "4", "--to", "6"), (4.0, 6.0)),
                                (ids[1], (), (1.0, 14.5)), (ids[1], ("--pad", "0"), (3.0, 12.5))):
            with self.subTest(moment=mid, args=args):
                self.assertEqual(window(mid, *args)[:2], want)
        tok = window(ids[0], "--from", "4", "--to", "6")[2]
        self.assertEqual(window(ids[0], "--update", tok, "--text", "x"), (3.0, 13.0, tok))   # an edit that says no window gets the default one

    def test_audio_poster_and_an_explicit_window(self):
        """--audio keeps the clip's sound (an AAC track), --poster <t> adds the frame at that video time as the
        page's poster and preview image, --from/--to set the window themselves (no padding)."""
        s = self.share("m01", "--audio", "--poster", "3.5", "--from", "2.5", "--to", "4.5")
        self.assertEqual((s["start"], s["end"], s["audio"], s["poster"]), (2.5, 4.5, True, 3.5))
        d = self.root / "shares" / s["token"]
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["clip.mp4", "index.html", "poster.jpg"])
        p = ffprobe(d / "clip.mp4")
        self.assertEqual(sorted((st["codec_type"], st["codec_name"]) for st in p["streams"]), [("audio", "aac"), ("video", "h264")])
        self.assertAlmostEqual(float(p["format"]["duration"]), 2.0, delta=0.15)
        self.assertEqual((d / "poster.jpg").read_bytes()[:2], b"\xff\xd8")
        html = (d / "index.html").read_text()
        self.assertIn('<video id="v" src="clip.mp4" poster="poster.jpg"', html)
        self.assertIn(f'<meta property="og:image" content="https://share.example/{s["token"]}/poster.jpg">', html)
        self.assertIn("const AUDIO = true;", html)
        self.assertEqual({r for r in re.findall(r'(?:src|href|content|poster)=["\']([^"\']+)', html) if not r.startswith("data:")} - {"noindex, nofollow, noarchive", "no-referrer", "#14161a", "width=device-width, initial-scale=1, viewport-fit=cover", "half roll", "summary_large_image"},
                         {"clip.mp4", "poster.jpg", f"https://share.example/{s['token']}/poster.jpg", REPO})
        err = self.share("m01", "--poster", "7", ok=False)                                # outside the window
        self.assertIn("poster", err)
        s = self.share("m01")                                                             # the defaults: no sound, no poster
        html = (self.root / "shares" / s["token"] / "index.html").read_text()
        self.assertIn("const AUDIO = false;", html)
        self.assertNotIn("poster", html)
        self.assertNotIn("og:", html)

    def test_update_from_the_cli(self):
        s = self.share("m01", "--text", "first")
        u = self.share("m01", "--update", s["token"], "--text", "second", "--pad", "1")
        self.assertEqual((u["token"], u["text"], u["start"], u["end"], u["expires_at"]), (s["token"], "second", 2.0, 5.0, s["expires_at"]))
        self.assertIn(">second<", (self.root / "shares" / s["token"] / "index.html").read_text())
        err = self.share("m01", "--update", "z" * 24, ok=False)
        self.assertIn("no such share", err)
        self.assertIn("not a share", self.share("m01", "--update", "../" + "z" * 21, ok=False))
        cli(self.env, "unshare", s["token"])

    def test_an_update_stays_with_the_shares_own_moment(self):
        """`--update` edits the share it names, and that share is of one moment: its session, its clip and its id as
        the row has them. Another moment under the token, or the same id in another session, is refused, both of
        them said, before anything is cut or written. A session under its new name is still the share's own."""
        other, new = "2026-10-04-update-elsewhere", "2026-10-04-update-renamed"       # its clip under the same file name, its moment under the same id
        (self.root / "data" / "videos" / other).mkdir()
        make_clip(self.root / "data" / "videos" / other / CLIP, 8)
        self.assertEqual(cli(self.env, "refresh", other).returncode, 0)
        self.assertEqual(json.loads(cli(self.env, "tag", other, "001", "3", "4", "elsewhere").stdout)["id"], "m01")
        tok = self.share("m01", "--text", "first")["token"]
        self.addCleanup(cli, self.env, "unshare", tok)
        d = self.root / "shares" / tok
        state = lambda: ({x.name: (x.stat().st_mtime_ns, hashlib.sha256(x.read_bytes()).hexdigest()) for x in d.iterdir()},   # a digest: a diff of two clips takes minutes
                         next(r for r in json.loads(cli(self.env, "shares", "--json").stdout) if r["token"] == tok))
        was = state()
        for session, moment, said in ((SESSION, "m02", f"m02 in {SESSION}"), (other, "m01", f"m01 in {other}")):
            with self.subTest(session=session, moment=moment):
                r = cli(self.env, "share", session, moment, "--no-sticks", "--text", "not this one", "--update", tok)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertNotIn("Traceback", r.stderr)
                self.assertIn(f"a share of m01 in {SESSION}", r.stderr)
                self.assertIn(said, r.stderr)
                self.assertEqual(state(), was)
                self.assertEqual(list((self.root / "shares").glob(".staging/*")), [])
        theirs = json.loads(cli(self.env, "share", other, "m01", "--no-sticks").stdout)["token"]
        self.addCleanup(cli, self.env, "unshare", theirs)
        self.assertEqual(cli(self.env, "session", "rename", other, new).returncode, 0)
        r = cli(self.env, "share", new, "m01", "--no-sticks", "--update", theirs, "--text", "after the rename")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([json.loads(r.stdout)[k] for k in ("token", "session", "moment", "text")], [theirs, new, "m01", "after the rename"])
        # the moment put on another clip under its id: the share is of the clip it was cut from, and the refusal names the clips
        make_clip(self.root / "data" / "videos" / new / "2026-10-04_002.mp4", 8)
        self.assertEqual(cli(self.env, "refresh", new).returncode, 0)
        self.assertEqual(cli(self.env, "tag", new, "002", "3", "4", "elsewhere", "--id", "m01").returncode, 0)
        r = cli(self.env, "share", new, "m01", "--no-sticks", "--update", theirs)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"a share of m01 on {CLIP} in {new}, not of m01 on 2026-10-04_002.mp4 in {new}", r.stderr)

    def test_revoke(self):
        s = self.share("m01")
        d = self.root / "shares" / s["token"]
        r = cli(self.env, "unshare", s["token"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["state"], "revoked")
        self.assertFalse(d.exists())
        self.assertEqual(json.loads(cli(self.env, "unshare", s["token"]).stdout)["state"], "revoked")   # again: still revoked, no error
        r = cli(self.env, "shares", "--json")
        self.assertNotIn(s["token"], [x["token"] for x in json.loads(r.stdout)])
        r = cli(self.env, "shares", "--all", "--json")
        self.assertEqual([x["state"] for x in json.loads(r.stdout) if x["token"] == s["token"]], ["revoked"])
        for bad in ("../x", "x" * 24 + "/", "A" * 24):                                   # never a path, never touched
            r = cli(self.env, "unshare", bad)
            self.assertEqual(r.returncode, 1)
            self.assertNotIn("Traceback", r.stderr)
            self.assertIn("token", r.stderr)
        r = cli(self.env, "unshare", "z" * 24)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such share", r.stderr)

    def test_push_and_revoke_hooks(self):
        """ACROSCOPE_SHARE_PUSH copies the bundle elsewhere (a host, a bucket) after it is rendered; a push that
        fails leaves no share. ACROSCOPE_SHARE_REVOKE takes the copy down; while it fails the share stays, so a
        link is never thought dead while the copy is up."""
        target = self.root / "target"
        target.mkdir()
        copy = f'{PY} -c "import shutil, sys; shutil.copytree(sys.argv[1], sys.argv[2])" {{dir}} {target}/{{token}}'
        env = dict(self.env, ACROSCOPE_SHARE_PUSH=copy, ACROSCOPE_SHARE_REVOKE=f'{PY} -c "import shutil, sys; shutil.rmtree(sys.argv[1])" {target}/{{token}}')
        s = self.share("m01", env=env)
        self.assertTrue((target / s["token"] / "clip.mp4").exists())
        self.assertTrue((target / s["token"] / "index.html").exists())
        r = cli(env, "unshare", s["token"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((target / s["token"]).exists())
        self.assertFalse((self.root / "shares" / s["token"]).exists())
        # a push that fails: nothing published, nothing kept, the error on one line
        before = self.names()
        env_bad = dict(env, ACROSCOPE_SHARE_PUSH=f'{PY} -c "import sys; sys.stderr.write(\'no route\'); sys.exit(2)"')   # a revoke command stays set: a push alone is refused (#58 review)
        err = self.share("m01", env=env_bad, ok=False)
        self.assertIn("no route", err)
        self.assertEqual(self.names(), before)
        rows = json.loads(cli(self.env, "shares", "--all", "--json").stdout)
        self.assertFalse(any(r["text"] == "half roll" and r["state"] == "active" and not (self.root / "shares" / r["token"]).exists() for r in rows))
        # a revoke that fails: the share stays active, the bundle stays
        s = self.share("m01", env=env)
        env_bad = dict(env, ACROSCOPE_SHARE_REVOKE=f'{PY} -c "import sys; sys.stderr.write(\'still there\'); sys.exit(2)"')
        r = cli(env_bad, "unshare", s["token"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("still there", r.stderr)
        self.assertTrue((self.root / "shares" / s["token"]).exists())
        self.assertTrue((target / s["token"]).exists())
        self.assertIn(s["token"], [x["token"] for x in json.loads(cli(self.env, "shares", "--json").stdout)])   # still active
        self.assertEqual(cli(env, "unshare", s["token"]).returncode, 0)

    def test_a_push_without_a_revoke_is_refused(self):
        """#58 review: with ACROSCOPE_SHARE_PUSH set and no ACROSCOPE_SHARE_REVOKE, a share could be pushed but
        never taken down, and the row would call it dead while the copy is up. Neither publishing nor a takedown
        goes through in that state."""
        env = dict(self.env, ACROSCOPE_SHARE_PUSH=f'{PY} -c "pass"')
        before = self.names()
        err = self.share("m01", env=env, ok=False)
        self.assertIn("ACROSCOPE_SHARE_REVOKE", err)
        self.assertEqual(self.names(), before)
        s = self.share("m01")
        r = cli(env, "unshare", s["token"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("ACROSCOPE_SHARE_REVOKE", r.stderr)
        self.assertEqual(json.loads(cli(self.env, "shares", "--json").stdout)[-1]["state"], "active")   # still up, truthfully
        cli(self.env, "unshare", s["token"])

    def test_the_revoke_hook_runs_whether_or_not_the_folder_is_here(self):
        """#58 review: the local folder is not the marker that a copy is up somewhere (a moved shares dir, a
        restore, a hand cleanup): the revoke hook runs for a share not yet taken down, once; a second unshare and
        the daily housekeeping do nothing more. A push that fails partway (or a row that cannot be written after a
        good push) leaves no copy behind either: the revoke hook runs best-effort before the local cleanup."""
        pushes, revokes = self.root / "pushed.txt", self.root / "revoked.txt"
        env = dict(self.env, ACROSCOPE_SHARE_PUSH=f'{PY} -c "import sys; open(sys.argv[1], \'a\').write(sys.argv[2] + chr(10))" {pushes} {{token}}',
                   ACROSCOPE_SHARE_REVOKE=f'{PY} -c "import sys; open(sys.argv[1], \'a\').write(sys.argv[2] + chr(10))" {revokes} {{token}}')
        s = self.share("m01", env=env)
        shutil.rmtree(self.root / "shares" / s["token"])                                   # the folder gone by other means
        r = cli(env, "unshare", s["token"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(revokes.read_text().split(), [s["token"]])                       # the copy taken down all the same
        self.assertEqual(json.loads(r.stdout)["state"], "revoked")
        self.assertTrue(json.loads(r.stdout)["down_at"])
        cli(env, "unshare", s["token"])
        cli(env, "housekeeping")
        self.assertEqual(revokes.read_text().split(), [s["token"]])                       # once
        # an expired share whose folder is gone: housekeeping takes the copy down, once
        db = Db(self.root / "t.db")
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0).isoformat()
        db.add_share("f" * 24, SESSION, CLIP, "m01", 2.0, 5.0, "old", past)
        for _ in range(2):
            r = cli(env, "housekeeping")
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(revokes.read_text().split(), [s["token"], "f" * 24])
        self.assertTrue(db.share("f" * 24)["down_at"])
        # a push that fails partway: the revoke hook runs for it, nothing is left anywhere
        env_bad = dict(env, ACROSCOPE_SHARE_PUSH=f'{PY} -c "import sys; open(sys.argv[1], \'a\').write(sys.argv[2] + chr(10)); sys.exit(2)" {pushes} {{token}}')
        before = self.names()
        err = self.share("m01", env=env_bad, ok=False)
        self.assertIn("exited 2", err)
        pushed = pushes.read_text().split()
        self.assertEqual(revokes.read_text().split()[-1], pushed[-1])                     # the half-pushed copy revoked
        self.assertEqual(self.names(), before)

    def test_housekeeping_goes_on_past_a_bundle_it_cannot_remove(self):
        """#58 review: an OSError from one takedown (permissions, a busy NAS) must not abort the rest of
        housekeeping; the takedown is tried again next time."""
        db = Db(self.root / "t.db")
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0).isoformat()
        stuck, free = self.root / "shares" / ("g" * 24), self.root / "shares" / ("h" * 24)
        for d in (stuck, free):
            d.mkdir(parents=True)
            (d / "index.html").write_text("x")
            db.add_share(d.name, SESSION, CLIP, "m01", 2.0, 5.0, "old", past)
        stuck.chmod(0o500)                                                                 # its files cannot be unlinked
        self.addCleanup(lambda: stuck.exists() and stuck.chmod(0o700))
        try:
            r = cli(self.env, "housekeeping")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("h" * 24, json.loads(r.stdout)["shares_taken_down"])
            self.assertNotIn("g" * 24, json.loads(r.stdout)["shares_taken_down"])
            self.assertIn("g" * 24, r.stderr)                                              # said, not raised
            self.assertFalse(free.exists())
            self.assertTrue(stuck.exists())
            self.assertIsNone(db.share("g" * 24)["down_at"])                               # not taken down: next time
        finally:
            stuck.chmod(0o700)
        r = cli(self.env, "housekeeping")
        self.assertIn("g" * 24, json.loads(r.stdout)["shares_taken_down"])

    def test_expired_bundles_go_with_housekeeping(self):
        db = Db(self.root / "t.db")
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0).isoformat()
        tok = "e" * 24
        db.add_share(tok, SESSION, CLIP, "m01", 2.0, 5.0, "old", past)
        (self.root / "shares" / tok).mkdir(parents=True)
        (self.root / "shares" / tok / "index.html").write_text("x")
        keep = self.share("m01")                                                          # an active one stays
        r = cli(self.env, "housekeeping")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(tok, json.loads(r.stdout)["shares_taken_down"])
        self.assertFalse((self.root / "shares" / tok).exists())
        self.assertTrue((self.root / "shares" / keep["token"] / "clip.mp4").exists())
        self.assertEqual(db.share(tok)["state"], "expired")                                # the row stays as the record
        r = cli(self.env, "housekeeping")                                                 # nothing to do the next day
        self.assertNotIn(tok, json.loads(r.stdout)["shares_taken_down"])

    def test_a_newer_viewer_reaches_the_shares_that_are_up(self):
        """A bundle is static, so a deploy with a better viewer left the shares that were up with the old page
        (Rudi, 2026-10-22: the keys did nothing on a share made before them). Housekeeping, which also runs at
        every server start, re-renders the page of every active share whose page is older than the template:
        the same clip, poster, sticks and sound, the link unchanged; a revoked one is left alone, and the push
        hook runs again for the copy elsewhere."""
        pushes = self.root / "pushes.txt"
        env = dict(self.env, ACROSCOPE_SHARE_PUSH=f'{PY} -c "import sys; open(sys.argv[1], \'a\').write(sys.argv[2] + chr(10))" {pushes} {{token}}',
                   ACROSCOPE_SHARE_REVOKE=f'{PY} -c "pass"')                                   # a push alone is refused (#58 review)
        a = self.share("m01", "--poster", "3.5", "--audio", env=env)                         # sticks, a poster, sound
        b = self.share("m02", "--no-sticks", "--pad", "0.5", env=env)                         # none of those
        c = self.share("m01", env=env)
        assert cli(env, "unshare", c["token"]).returncode == 0
        self.assertEqual(pushes.read_text().split(), [a["token"], b["token"], c["token"]])
        pages = {t: self.root / "shares" / t / "index.html" for t in (a["token"], b["token"])}
        old = time.time() - 7 * 86400
        for pg in pages.values():
            pg.write_text(pg.read_text().replace(">acroscope</a></footer>", ">old viewer</a></footer>"))
            os.utime(pg, (old, old))                                                          # made before the template changed
        clips = {t: (self.root / "shares" / t / "clip.mp4").stat() for t in pages}
        # an expired share whose takedown fails (its revoke hook) keeps its bundle: not a page to refresh, nor to push
        db = Db(self.root / "t.db")
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0).isoformat()
        db.add_share("x" * 24, SESSION, CLIP, "m01", 2.0, 5.0, "stuck", past)
        (self.root / "shares" / ("x" * 24)).mkdir()
        (self.root / "shares" / ("x" * 24) / "index.html").write_text("<footer>old viewer</footer>")
        os.utime(self.root / "shares" / ("x" * 24) / "index.html", (old, old))
        env = dict(env, ACROSCOPE_SHARE_REVOKE=f'{PY} -c "import sys; sys.exit(2)"')
        r = cli(env, "housekeeping")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(json.loads(r.stdout)["shares_refreshed"]), sorted(pages))
        self.assertEqual((self.root / "shares" / ("x" * 24) / "index.html").read_text(), "<footer>old viewer</footer>")
        for t, pg in pages.items():
            html = pg.read_text()
            self.assertNotIn("old viewer", html)
            self.assertIn(">acroscope</a></footer>", html)
            self.assertEqual((self.root / "shares" / t / "clip.mp4").stat().st_mtime, clips[t].st_mtime)   # the clip untouched
        html_a, html_b = pages[a["token"]].read_text(), pages[b["token"]].read_text()
        self.assertIn('"throttle": [', html_a)
        self.assertIn("const AUDIO = true;", html_a)
        self.assertIn(f'content="https://share.example/{a["token"]}/poster.jpg"', html_a)
        self.assertIn(">half roll<", html_a)
        self.assertIn("const STICKS = null;", html_b)
        self.assertIn("const AUDIO = false;", html_b)
        self.assertNotIn("og:image", html_b)
        self.assertEqual(pushes.read_text().split()[3:], sorted([a["token"], b["token"]], key=lambda t: pushes.read_text().split()[3:].index(t)))   # pushed again, the revoked one not
        self.assertEqual(len(pushes.read_text().split()), 5)
        r = cli(env, "housekeeping")                                                          # nothing to do the next time
        self.assertEqual(json.loads(r.stdout)["shares_refreshed"], [])
        env = dict(env, ACROSCOPE_SHARE_REVOKE=f'{PY} -c "pass"')
        for t in list(pages) + ["x" * 24]:
            cli(env, "unshare", t)
        cli(env, "housekeeping")

    def test_a_refresh_keeps_the_moments_arm(self):
        """#59 review (major): the refresh resolved the share without its moment, so the arm was picked at the padded
        window's start: a moment less than a second into its arm never refreshed (the window started before the
        arm), and two arms close together gave the earlier arm's sticks to a live page. Here arm 2 starts at video
        5.0 and the moment at 5.2; the window starts in arm 1."""
        fake_arm(self.root / "cache", LOG[:-4], 3.0, 100, {"rcCommand[0]": lambda t: 100.0, "rcCommand[1]": lambda t: 0.0,
                                                            "rcCommand[2]": lambda t: 0.0, "rcCommand[3]": lambda t: 1500.0}, index=2)   # roll 20 %, throttle 50
        assert cli(self.env, "match", SESSION, "001", LOG, "2", "5").returncode == 0           # arm 2 covers video 5.0-7.99
        r = cli(self.env, "tag", SESSION, "001", "5.2", "5.8", "early in arm 2", "--tags", "roll")
        mid = json.loads(r.stdout)["id"]
        try:
            s = self.share(mid)                                                               # pad 2: the window 3.2-7.8 starts in arm 1
            pg = self.root / "shares" / s["token"] / "index.html"
            roll = lambda: json.loads(re.search(r"const STICKS = (.*?);\n", pg.read_text()).group(1))["roll"]
            self.assertEqual(roll()[100], 20)                                                 # 2.0 s into the bundle = video 5.2: arm 2's sticks
            old = time.time() - 7 * 86400
            os.utime(pg, (old, old))
            r = cli(self.env, "housekeeping")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(s["token"], json.loads(r.stdout)["shares_refreshed"])
            self.assertEqual(roll()[100], 20)                                                 # still arm 2, not arm 1 (whose sticks end at video 4.99)
        finally:
            cli(self.env, "unmatch", SESSION, "001", "2")
            cli(self.env, "untag", SESSION, mid)

    def test_a_clip_that_cannot_be_cut_leaves_nothing(self):
        """An empty file (ffprobe fails), and a clip cut short just after its header (ffprobe reads 8 s from the
        header, ffmpeg gets no frame out of the stub of data): one line each, no bundle, nothing half-rendered, no row."""
        clips = self.root / "data" / "videos" / SESSION
        (clips / "2026-10-04_002.mp4").write_bytes(b"")
        whole = (clips / CLIP).read_bytes()
        (clips / "2026-10-04_003.mp4").write_bytes(whole[:whole.index(b"mdat") + 4 + 600])     # faststart: the header is at the front, the frames after
        assert cli(self.env, "refresh", SESSION, "--no-probe").returncode == 0
        for n, title in (("002", "empty"), ("003", "cut short")):
            assert cli(self.env, "tag", SESSION, n, "1", "2", title).returncode == 0
        moments = json.loads(cli(self.env, "moments", SESSION, "--json").stdout)
        for n, title in (("002", "empty"), ("003", "cut short")):
            mid = [m for m in moments if m["title"] == title][0]["id"]
            before = self.names()
            err = self.share(mid, "--no-sticks", ok=False)
            self.assertIn(n, err)
            self.assertEqual(self.names(), before)
            self.assertEqual(list((self.root / "shares").glob(".staging/*")), [])
            self.assertFalse(any(r["moment"] == mid for r in json.loads(cli(self.env, "shares", "--all", "--json").stdout)))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ThroughServerTest(unittest.TestCase):
    """The command as the CLI on another machine runs it: proxied to the server, which has the clip, the arm and
    the shares dir; the share text may hold a '/'."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        env = build(cls.root)
        cls.port = free_port()
        cls.proc = subprocess.Popen([PY, "-m", "acroscope.cli", "serve", "--host", "127.0.0.1", "--port", str(cls.port), "--no-warm"],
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
        cls.client = dict(os.environ, ACROSCOPE_URL=cls.url, ACROSCOPE_DATA=str(cls.root / "nowhere"),
                          ACROSCOPE_CACHE=str(cls.root / "client-cache"), ACROSCOPE_DB=str(cls.root / "unused.db"))
        for k in ("ACROSCOPE_SHARES", "ACROSCOPE_SHARE_URL", "ACROSCOPE_SHARE_PUSH", "ACROSCOPE_SHARE_REVOKE"):
            cls.client.pop(k, None)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(5)
        cls.tmp.cleanup()

    def test_share_through_the_server(self):
        from acroscope.store.remote import Remote
        c = self.client
        Remote(self.url).refresh(SESSION)                                                 # the server walks its folder
        self.assertEqual(cli(c, "match", SESSION, "001", LOG, "1", "2").returncode, 0)
        r = cli(c, "tag", SESSION, "001", "3", "4", "half roll", "--tags", "roll")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = cli(c, "share", SESSION, "m01", "--text", "a 1/2 roll, nearly", "--pad", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        s = json.loads(r.stdout)
        self.assertEqual(s["url"], f"https://share.example/{s['token']}/")               # the server's base URL, not the client's
        d = self.root / "shares" / s["token"]
        self.assertTrue((d / "clip.mp4").exists())
        self.assertIn("a 1/2 roll, nearly", (d / "index.html").read_text())
        self.assertFalse((self.root / "client-cache").exists() and any((self.root / "client-cache").rglob("clip.mp4")))   # nothing comes back
        r = cli(c, "shares", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([x["token"] for x in json.loads(r.stdout)], [s["token"]])
        r = cli(c, "unshare", s["token"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(d.exists())
        r = cli(c, "share", SESSION, "m01", "--text", "../../etc/passwd")                # free text, not a path: accepted as text
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("../../etc/passwd", (self.root / "shares" / json.loads(r.stdout)["token"] / "index.html").read_text())


if __name__ == "__main__":
    unittest.main()
