"""The player end to end in a headless browser: a real `acroscope serve` child on a scratch data dir and database,
driven by Chromium through Playwright, at a desktop size and at a phone's (Rudi's: 412 x 927 CSS px), upright and on
its side.

Needs `scripts/browser-setup.sh` once (Playwright in the venv, the browser and its libraries under ~/.cache, no
root); skipped where the browser is not there, so the suite still runs anywhere. What a browser cannot stand in for:
the installed app's own viewport on the phone, and how a gesture feels."""
import datetime
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
try:
    from tests.test_share import LOG as SHARE_LOG, fake_arm, make_clip
    from tests.test_config_page import save_arm
    from tests.synthetic import axis, combine, make_arm, pulse
except ImportError:
    from test_share import LOG as SHARE_LOG, fake_arm, make_clip
    from test_config_page import save_arm
    from synthetic import axis, combine, make_arm, pulse

LIBS = Path(os.environ.get("ACROSCOPE_BROWSER_LIBS", "~/.cache/acroscope-browser")).expanduser() / "usr" / "lib" / "x86_64-linux-gnu"
PHONE = {"viewport": {"width": 412, "height": 927}, "is_mobile": True, "has_touch": True}
LANDSCAPE = {"viewport": {"width": 927, "height": 412}, "is_mobile": True, "has_touch": True}      # the same phone on its side
DESKTOP = {"viewport": {"width": 1440, "height": 900}}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _browser(p):
    env = dict(os.environ, LD_LIBRARY_PATH=f"{LIBS}:{os.environ.get('LD_LIBRARY_PATH', '')}")
    return p.chromium.launch(env=env)


def browser_available() -> bool:
    if sync_playwright is None:
        return False
    try:
        with sync_playwright() as p:
            _browser(p).close()
        return True
    except Exception:  # noqa: BLE001  (no browser downloaded, a library missing)
        return False


@unittest.skipUnless(browser_available(), "no headless browser: run scripts/browser-setup.sh")
class PlayerTest(unittest.TestCase):
    LOG_A, LOG_B = "BTFL_BLACKBOX_LOG_OTTOJR_20261014_185010_BETAFPVG473_V2.bbl", "BTFL_BLACKBOX_LOG_OTTOJR_20261015_094754_BETAFPVG473_V2.bbl"
    LOG_ODD = "dump #2.bbl"                                           # a name the link must encode
    ODD_BYTES = b"H Product:Blackbox flight data recorder\n" + bytes(range(256))
    SESSIONS = {"2026-10-11-unsorted": ["2026-10-11_001.mp4", "2026-10-11_002.mp4"], "2026-10-11-bea": ["2026-10-11_005.mp4"],
                "2026-10-12-del": ["2026-10-12_001.mp4", "2026-10-12_002.mp4"], "2026-10-13-phone": ["2026-10-13_001.mp4"],
                "2026-10-09-attick-is-the-limit": ["2026-10-09_001.mp4"],
                "2026-10-14-logs": ["2026-10-14_001.mp4", "2026-10-14_002.mp4"], "2026-10-14-other": ["2026-10-14_005.mp4"],
                "2026-10-14-typo-src": ["2026-10-14_007.mp4"], "2026-10-14-dl": ["2026-10-14_008.mp4"],
                "2026-10-14-gone": ["2026-10-14_009.mp4"], "2026-10-14-job": ["2026-10-14_010.mp4"],
                "2026-10-14-am": ["2026-10-14_001.mp4", "2026-10-14_002.mp4"],
                "2026-10-14-run-a": ["2026-10-14_011.mp4"], "2026-10-14-run-b": ["2026-10-14_012.mp4"],
                "2026-10-14-nologs": ["2026-10-14_013.mp4"],
                "2026-10-16-swipe": ["2026-10-16_001.mp4", "2026-10-16_002.mp4", "2026-10-16_003.mp4"],
                "2026-10-16-all": ["2026-10-16_001.mp4", "2026-10-16_002.mp4"],
                "2026-10-16-step": ["2026-10-16_001.mp4", "2026-10-16_002.mp4", "2026-10-16_003.mp4"],
                "2026-10-16-zero": ["2026-10-16_001.mp4", "2026-10-16_002.mp4"],
                "2026-10-16-quick": ["2026-10-16_001.mp4", "2026-10-16_002.mp4", "2026-10-16_003.mp4"],
                "2026-10-16-two": ["2026-10-16_001.mp4", "2026-10-16_002.mp4"],
                "2026-10-04-share": [],                                          # a real clip, made below: sharing renders it
                "2026-10-08-long": [],                                           # another, long enough for a moment of 10 s
                "2026-10-04-sugg": ["2026-10-04_002.mp4"],                      # a scripted arm with two attempts: suggestions
                # the picker's own months (#127), which nothing else here touches
                "2026-09-05-laps": ["2026-09-05_001.mp4", "2026-09-05_002.mp4"], "2026-09-05-evening": ["2026-09-05_003.mp4"],
                "2026-09-12-hall": ["2026-09-12_001.mp4"], "2026-09-20": ["2026-09-20_001.mp4"], "2026-09-21": ["2026-09-21_001.mp4"],
                "2026-09-27-edit": ["2026-09-27_001.mp4"], "2026-09-28-redate": ["2026-09-28_001.mp4"],
                "2026-08-30-older": ["2026-08-30_001.mp4"], "2025-11-02-past": ["2025-11-02_001.mp4"],
                # keyed by a date and an id, as a batch that names its place makes them
                "2026-08-16-s0123456789": ["2026-08-16_001.mp4", "2026-08-16_002.mp4"], "2026-08-17-sabcdef0123": ["2026-08-17_001.mp4"]}
    PLACED = {"2026-09-05-laps": ("park", ["race-practice"]), "2026-09-12-hall": ("sports hall", ["race-practice", "with-friends"]),
              "2026-09-20": ("park", []), "2026-08-30-older": ("park", ["gear-test"]),
              "2026-08-16-s0123456789": ("garden", [])}                                    # the rest say nothing of themselves yet
    SHARE = "2026-10-04-share"
    LONG = "2026-10-08-long"
    SUGG = "2026-10-04-sugg"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.data = cls.root / "data"
        for s, clips in cls.SESSIONS.items():
            (cls.data / "videos" / s).mkdir(parents=True)
            for c in clips:
                (cls.data / "videos" / s / c).write_bytes(b"")      # not playable, which the player says; enough here
        (cls.data / "blackbox").mkdir()
        for b in (cls.LOG_A, cls.LOG_B):
            (cls.data / "blackbox" / b).write_bytes(b"")              # decodes to nothing; the logs tab lists it all the same
        (cls.data / "blackbox" / cls.LOG_ODD).write_bytes(cls.ODD_BYTES)
        make_clip(cls.data / "videos" / cls.SHARE / "2026-10-04_001.mp4")       # 8 s that ffmpeg can cut and frame
        make_clip(cls.data / "videos" / cls.LONG / "2026-10-08_001.mp4", 16)
        (cls.data / "blackbox" / SHARE_LOG).write_bytes(b"")
        fake_arm(cls.root / "cache", SHARE_LOG[:-4], 3.0, 100, {"rcCommand[0]": lambda t: 250.0, "rcCommand[1]": lambda t: -100.0,
                                                               "rcCommand[2]": lambda t: 300.0, "rcCommand[3]": lambda t: 1000.0 + 100.0 * t})
        (cls.data / "blackbox" / "sugg.bbl").write_bytes(b"")
        save_arm(make_arm(10, gyro=combine(axis(0, pulse(2.0, 2.5, 500)), axis(0, pulse(6.0, 6.5, 500))), craft="OttO"), cls.root / "cache", "sugg")   # two 250 deg rolls: two attempts
        cls.port = free_port()
        env = dict(os.environ, ACROSCOPE_DB=str(cls.root / "t.db"), ACROSCOPE_DATA=str(cls.data),
                   ACROSCOPE_CACHE=str(cls.root / "cache"), ACROSCOPE_URL="",
                   ACROSCOPE_SHARES=str(cls.root / "shares"), ACROSCOPE_SHARE_URL="https://share.example")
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
        from acroscope.store.remote import Remote
        cls.api = Remote(cls.url)
        for s in cls.SESSIONS:
            cls.api.refresh(s, probe_videos=s in (cls.SHARE, cls.LONG))
        cls.api.set_match(cls.SHARE, "2026-10-04_001.mp4", SHARE_LOG, 1, 2.0)      # arm 1 covers video 2.0-4.99
        cls.api.tag(cls.SHARE, "2026-10-04_001.mp4", 3.0, 4.0, "half roll", ["roll"])    # m01
        cls.api.tag(cls.SHARE, "2026-10-04_001.mp4", 6.0, 7.0, "late", ["roll"])         # m02: no arm there
        cls.api.tag(cls.LONG, "2026-10-08_001.mp4", 2.25, 12.75, "laps", [])             # m01: longer than 10 s, m02: shorter
        cls.api.tag(cls.LONG, "2026-10-08_001.mp4", 1.0, 9.0, "a lap", [])
        cls.api.set_match(cls.SUGG, "2026-10-04_002.mp4", "sugg.bbl", 1, 10.0)
        for s, (place, tags) in cls.PLACED.items():
            cls.api.describe(s, place=place, tags=tags)
        (cls.data / "blackbox" / "laps.bbl").write_bytes(b"")                     # one flight of 2 minutes on a craft with a name
        fake_arm(cls.root / "cache", "laps", 125.0, 10, {f"rcCommand[{i}]": (lambda t: 1200.0) for i in range(4)})
        idx = cls.root / "cache" / "arms" / "laps" / "arms.json"
        idx.write_text(json.dumps({**(doc := json.loads(idx.read_text())), "arms": [{**doc["arms"][0], "headers": {"Craft name": "Tiny"}}]}))
        cls.api.set_match("2026-09-05-laps", "2026-09-05_001.mp4", "laps.bbl", 1, 1.0)
        for t, tags in ((3.0, ["roll"]), (9.0, ["roll", "crash"])):
            cls.api.tag("2026-09-05-laps", "2026-09-05_001.mp4", t, t + 1, "one", tags)
        cls.pw = sync_playwright().start()
        cls.browser = _browser(cls.pw)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.proc.terminate()
        cls.proc.wait(5)
        cls.tmp.cleanup()

    def open(self, session, size=DESKTOP, now=None):
        """The player on `session`; `now` stops the page's clock there, for what depends on today."""
        ctx = self.browser.new_context(**size)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        if now:
            page.clock.set_fixed_time(now)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, [], "script errors on the page"))
        page.goto(f"{self.url}/?session={session}")
        page.wait_for_function("() => typeof S !== 'undefined' && S && S.session === " + repr(session))
        return page

    # ---- the desktop header -------------------------------------------------------------------------------------

    def keys_in_header(self, page):
        return page.evaluate("""() => {
          const h = document.querySelector('header').getBoundingClientRect(), k = document.querySelector('header .keys');
          const r = k.getBoundingClientRect(), st = document.getElementById('status').getBoundingClientRect();
          const prev = document.querySelector('header .hbtns').getBoundingClientRect();
          return {shown: r.width > 0, inside: r.right <= Math.min(h.right, innerWidth) + 0.5, header: h.width, inner: innerWidth, clear: r.left >= prev.right, status: st.width};
        }""")

    def test_key_hints_show_where_they_fit(self):
        """The key hints sit in the header whenever they fit: Rudi's screen (2069 px at 150 %, about 1380 CSS px)
        has plenty of space, and a fixed 1400 px breakpoint hid them there; he wants them down to 1100. A status
        message comes first: while there is one it keeps 160 px and the hints step aside. Where they show, nothing
        spills off the window or overlaps, at any width."""
        page = self.open("2026-10-09-attick-is-the-limit", {"viewport": {"width": 1050, "height": 900}})
        status = lambda text: page.evaluate("t => { $('#status').textContent = t }", text)
        page.wait_for_timeout(100)
        self.assertEqual(self.keys_in_header(page)["shown"], not page.evaluate("() => $('#status').textContent.trim()"))
        status("")                                                    # these clips never probe: "probing clips…" stays
        page.wait_for_timeout(100)
        self.assertTrue(self.keys_in_header(page)["shown"])          # a long session label at 1050: they fit
        for msg in ("", "decoding blackbox in the background, arms appear when done…"):
            status(msg)
            for width in range(900, 1501, 50):
                with self.subTest(width=width, msg=msg):
                    page.set_viewport_size({"width": width, "height": 900})
                    page.wait_for_timeout(50)
                    k = self.keys_in_header(page)
                    self.assertLessEqual(k["header"], k["inner"], k)                  # the header never outgrows the window
                    if k["shown"]:
                        self.assertTrue(k["inside"] and k["clear"], k)             # nothing overlaps, nothing spills
                        if msg:
                            self.assertGreaterEqual(k["status"], 160, k)           # the message keeps its room
                    if width >= (1050 if not msg else 1100):
                        self.assertTrue(k["shown"], k)
                    if width <= 1000 or (msg and width <= 1050):                  # the phone's layout has none; a message keeps its room
                        self.assertFalse(k["shown"], k)
        page.set_viewport_size({"width": 1050, "height": 900})
        status("decoding blackbox in the background, arms appear when done…")         # a message at 1050: they step aside
        page.wait_for_timeout(100)
        self.assertFalse(self.keys_in_header(page)["shown"])
        status("")                                                                    # and come back when it clears
        page.wait_for_timeout(100)
        self.assertTrue(self.keys_in_header(page)["shown"])
        # the session list's label growing after the first look (it is empty when the page starts)
        page.evaluate("() => { $('#session .lbl').textContent += ' · and a much longer label than any session has'.repeat(3) }")
        page.wait_for_timeout(100)
        k = self.keys_in_header(page)
        self.assertTrue(not k["shown"] or k["inside"], k)
        self.assertLessEqual(k["header"], k["inner"], k)                             # the label is cut short, the header stays the window's
        cut = page.evaluate("() => { const l = $('#session .lbl').getBoundingClientRect(), b = $('#session').getBoundingClientRect(); return [l.right, b.right, b.width]; }")
        self.assertTrue(cut[0] <= cut[1] and cut[2] <= 440.5, cut)                      # inside its button, which stops growing at 440 px

    def test_no_key_hints_on_a_phone(self):
        page = self.open("2026-10-13-phone", PHONE)
        self.assertFalse(self.keys_in_header(page)["shown"])

    # ---- the phone layout --------------------------------------------------------------------------------------

    def test_phone_tab_bar_at_the_bottom(self):
        """The tab bar sits on the bottom edge whatever the pane holds, with the header shown or hidden (it was
        left mid-screen by a short pane with the header hidden)."""
        page = self.open("2026-10-13-phone", PHONE)
        for tab in ("clips", "inbox", "moments"):
            for rows in (1, 40):
                for hide in (False, True):
                    with self.subTest(tab=tab, rows=rows, hide=hide):
                        r = page.evaluate("""([tab, rows, hide]) => {
                          showMTab(tab);
                          const el = tab === 'moments' ? document.querySelector('#paneMoments .list') : document.getElementById(tab);
                          el.innerHTML = Array.from({length: rows}, (_, i) => `<div class="clip">row ${i}</div>`).join('');
                          document.body.classList.toggle('hide-head', hide);
                          const t = document.getElementById('mtabs').getBoundingClientRect();
                          return {inner: innerHeight, top: t.top, bottom: t.bottom, height: t.height};
                        }""", [tab, rows, hide])
                        self.assertGreater(r["height"], 20)
                        self.assertAlmostEqual(r["bottom"], r["inner"], delta=1)

    # ---- the phone on its side (#134) ---------------------------------------------------------------------------

    # every box as the page has it; `spill` is each part's own content against its own width
    LAND = """() => { const r = q => { const b = (typeof q === 'string' ? document.querySelector(q) : q).getBoundingClientRect();
        return {left: b.left, right: b.right, top: b.top, bottom: b.bottom, width: b.width, height: b.height}; };
      const pane = {clips: '#clips', logs: '#logs', inbox: '#inbox', moments: '#moments', sugg: '#sugg'}[document.body.dataset.tab];
      return {inner: [innerWidth, innerHeight], video: r('#v'), strip: r('#strip'), read: r('.rorow'), status: r('#status'), head: r('header'), session: r('#session'),
              config: r('#toConfig'), title: r('header h1'), chips: r('#tagbar'), tabs: r('#mtabs'), tab: [...document.querySelectorAll('#mtabs span')].map(r), pane: r(pane),
              rail: r('.mctl'), buttons: [...document.querySelectorAll('.mctl button')].map(b => ({act: b.dataset.act, ...r(b)})),
              canvas: [strip.height, Math.round(strip.clientHeight * devicePixelRatio)],
              spill: ['header', '#session', '#mtabs', pane, '.mctl', '.rorow'].map(q => { const e = document.querySelector(q); return [q, e.scrollWidth, e.clientWidth]; })}; }"""

    def test_on_its_side_the_picture_has_the_height(self):
        """A phone on its side (927 x 412). The picture takes the height (it had 140 px of the 412, less than upright),
        the strip and the readout sit under it at its width, and the status line is written at the readout's end. The
        session's button, the tabs and the open tab's list are a column at the left edge (a list had 0 to 7 px), the
        seven buttons a rail at the right one, a thumb's worth each. Nothing spills, whichever tab is open."""
        page = self.open(self.SHARE, LANDSCAPE)
        page.wait_for_function("() => v.readyState >= 1")
        page.evaluate("() => { v.currentTime = 2.5; readout(); }")
        page.evaluate("() => { $('#status').textContent = 'decoding blackbox in the background, arms appear when done…' }")
        for tab in ("moments", "clips", "sugg", "logs", "inbox"):
            page.tap(f"#mtabs [data-mtab={tab}]")                      # a tap where the tab is drawn: nothing lies over it
            b = page.evaluate(self.LAND)
            with self.subTest(tab=tab):
                self.assertEqual(b["inner"], [927, 412])
                self.assertEqual(page.evaluate("() => document.body.dataset.tab"), tab)
                v, col = b["video"], b["head"]
                self.assertGreaterEqual(v["height"], 300, b)                                   # the picture: the height is what a 16:9 one lacks here
                self.assertGreaterEqual(v["width"], 520, b)
                self.assertGreaterEqual(v["top"], 0, b)
                self.assertAlmostEqual(col["left"], 0, delta=1, msg=b)                         # the column, at the left edge
                self.assertGreaterEqual(col["width"], 280, b)
                self.assertLessEqual(col["right"], v["left"], b)
                for part in ("session", "config"):                                             # the session's button and the way to /config, in it
                    self.assertGreater(b[part]["width"], 30, (part, b))
                    self.assertTrue(b[part]["left"] >= col["left"] and b[part]["right"] <= col["right"] and b[part]["bottom"] <= col["bottom"], (part, b))
                self.assertGreaterEqual(b["session"]["height"], 30, b)
                self.assertEqual(b["title"]["width"], 0, b)                                    # the name has no room here
                self.assertGreaterEqual(b["tabs"]["top"], col["bottom"] - 1, b)                # the tabs under it
                self.assertTrue(b["tabs"]["left"] >= col["left"] - 0.5 and b["tabs"]["right"] <= col["right"] + 0.5, b)
                self.assertGreaterEqual(b["tabs"]["height"], 34, b)
                self.assertTrue(all(t["left"] >= b["tabs"]["left"] - 0.5 and t["right"] <= b["tabs"]["right"] + 0.5 and t["width"] > 20 for t in b["tab"]), b)
                chips = b["chips"]                                                             # the tags that filter, over the two lists they filter
                self.assertEqual(chips["height"] > 30, tab in ("moments", "sugg"), b)
                self.assertTrue(chips["height"] == 0 or (chips["top"] >= b["tabs"]["bottom"] - 1 and chips["bottom"] <= b["pane"]["top"] + 1 and chips["left"] >= col["left"] and chips["right"] <= col["right"] + 0.5), b)
                self.assertGreaterEqual(b["pane"]["top"], b["tabs"]["bottom"] - 1, b)          # and the list to the bottom
                self.assertTrue(b["pane"]["left"] >= col["left"] - 0.5 and b["pane"]["right"] <= col["right"] + 0.5, b)
                self.assertGreaterEqual(b["pane"]["width"], 280, b)
                self.assertGreaterEqual(b["pane"]["height"], 240, b)
                self.assertTrue(400 <= b["pane"]["bottom"] <= 412.5, b)                         # to the bottom edge: no band left under it
                for part in ("strip", "read"):                                                 # under the picture, at its width
                    self.assertAlmostEqual(b[part]["left"], v["left"], delta=1, msg=(part, b))
                    self.assertAlmostEqual(b[part]["right"], v["right"], delta=1, msg=(part, b))
                self.assertGreaterEqual(b["strip"]["top"], v["bottom"], b)
                self.assertGreaterEqual(b["strip"]["height"], 40, b)
                self.assertEqual(b["canvas"][0], b["canvas"][1], b)                            # drawn at the height it is shown at
                self.assertGreaterEqual(b["read"]["top"], b["strip"]["bottom"], b)
                self.assertGreaterEqual(b["read"]["height"], 16, b)
                self.assertTrue(400 <= b["read"]["bottom"] <= 412.5, b)
                st = b["status"]                                                               # the status line: at the readout's end, one line
                self.assertTrue(st["left"] >= v["left"] and st["right"] <= v["right"] + 0.5, b)
                self.assertTrue(st["top"] >= b["strip"]["bottom"] and st["bottom"] <= 412.5 and 10 <= st["height"] <= 22, b)
                self.assertGreater(st["width"], 100, b)
                rail = b["rail"]                                                               # the rail, at the right edge
                self.assertGreaterEqual(rail["left"], v["right"], b)
                self.assertLessEqual(rail["right"], 927.5, b)
                self.assertEqual([x["act"] for x in sorted(b["buttons"], key=lambda x: x["top"])], ["sticks", "loop", "in", "out", "tag", "prev", "next"])
                for x in b["buttons"]:
                    self.assertTrue(x["width"] >= 44 and x["height"] >= 44 and x["top"] >= 0 and x["bottom"] <= 412.5, x)
                for q, sw, cw in b["spill"]:
                    self.assertLessEqual(sw, cw, (q, b))
        page.evaluate("() => { $('#status').textContent = ''; $('#readout').innerHTML = ''; }")   # nothing to say: nothing over the readout's end,
        quiet = page.evaluate(self.LAND)
        self.assertEqual(quiet["status"]["width"], 0)
        self.assertEqual((quiet["read"]["height"], quiet["strip"]["top"], quiet["video"]["height"]), (b["read"]["height"], b["strip"]["top"], b["video"]["height"]), quiet)   # and a readout with nothing to read keeps its line: the picture does not jump

    def test_only_a_phone_on_its_side_is_laid_out_so(self):
        """The layout is for a screen that is wide, short and the phone's kind: a short desktop window keeps its three
        columns, and a phone-sized window that is upright, or wide but tall enough for the upright layout (a small
        tablet), keeps the tab bar along its bottom edge."""
        where = "() => { const t = document.getElementById('mtabs').getBoundingClientRect(); return {top: t.top, bottom: t.bottom, width: t.width, inner: [innerWidth, innerHeight], aside: document.querySelector('aside').getBoundingClientRect().width}; }"
        for size, kind in (((927, 412), "side"), ((1440, 480), "desktop"), ((900, 700), "upright"), ((412, 500), "upright"), ((927, 520), "side"), ((927, 521), "upright")):
            with self.subTest(size=size):
                page = self.open(self.SHARE, {"viewport": {"width": size[0], "height": size[1]}})
                t = page.evaluate(where)
                if kind == "side":
                    self.assertLess(t["bottom"], 120, t)                                   # the tabs at the top of the column
                    self.assertLess(t["width"], 0.5 * size[0], t)
                elif kind == "upright":
                    self.assertAlmostEqual(t["bottom"], size[1], delta=1, msg=t)           # along the bottom edge, the screen's width
                    self.assertAlmostEqual(t["width"], size[0], delta=1, msg=t)
                else:
                    self.assertEqual(t["width"], 0, t)                                     # the desktop has no tab bar, and its clips at the left
                    self.assertAlmostEqual(t["aside"], 260, delta=1, msg=t)
                    page.keyboard.press("t")                                               # nor is it on its side to the script: a moment's form opens on its title
                    page.wait_for_selector("#editor.open")
                    self.assertEqual(page.evaluate("() => document.activeElement.id"), "edTitle")

    def test_turning_the_phone_keeps_the_place(self):
        """Turning the phone lays the same page out anew: the clip stays where it was, the open tab and a moment being
        typed stay open, and the strip is drawn again at its new size; turning back brings the upright layout back."""
        page = self.open(self.SHARE, PHONE)
        page.tap("#mtabs [data-mtab=clips]")
        page.evaluate("() => { window.__same = 1; v.pause(); v.currentTime = 2.5; tagNow(); $('#edTitle').value = 'half way'; }")
        state = "() => ({t: v.currentTime, tab: document.body.dataset.tab, same: window.__same, editor: $('#editor').classList.contains('open'), title: $('#edTitle').value, " \
                "tabs: document.getElementById('mtabs').getBoundingClientRect().bottom, canvas: [strip.width, strip.height, Math.round(strip.clientWidth * devicePixelRatio), Math.round(strip.clientHeight * devicePixelRatio)]})"
        for size, side in (((927, 412), True), ((412, 927), False), ((927, 412), True)):
            page.set_viewport_size({"width": size[0], "height": size[1]})
            page.wait_for_function("w => innerWidth === w", arg=size[0])
            page.wait_for_timeout(100)
            st = page.evaluate(state)
            with self.subTest(size=size):
                self.assertEqual((st["t"], st["tab"], st["same"], st["editor"], st["title"]), (2.5, "clips", 1, True, "half way"), st)
                self.assertEqual(st["canvas"][:2], st["canvas"][2:], st)
                if side:
                    self.assertLess(st["tabs"], 120, st)
                else:
                    self.assertAlmostEqual(st["tabs"], 927, delta=1, msg=st)

    def test_on_its_side_a_moments_buttons_come_with_the_moment(self):
        """In the column a moment's four buttons show with the moment that is on, a row across its card under the
        words, and on no other row (a row of them under every thumbnail took a third of the list). Upright and on
        the desktop every row keeps its own."""
        rows = """() => [...document.querySelectorAll('#moments .m')].map(m => { const box = q => m.querySelector(q).getBoundingClientRect(), a = box('.act'), r = m.getBoundingClientRect();
            const bs = [...m.querySelectorAll('.act button')].map(b => b.getBoundingClientRect());
            return {id: m.dataset.id, on: m.classList.contains('on'), act: a.height, lines: new Set(bs.map(b => Math.round(b.top))).size, least: Math.min(...bs.map(b => Math.min(b.width, b.height))),
                    under: a.top - Math.max(box('.t').bottom, box('img').bottom), margins: [a.left - r.left, r.right - a.right], inside: a.bottom <= r.bottom + 0.5 && r.right <= innerWidth}; })"""
        page = self.open(self.SHARE, LANDSCAPE)
        page.wait_for_selector("#moments .m .act button", state="attached")
        self.assertEqual([(r["id"], r["on"], r["act"]) for r in page.evaluate(rows)], [("m01", False, 0), ("m02", False, 0)])
        page.tap("#moments .m[data-id=m02] .ttl")
        page.wait_for_selector("#moments .m[data-id=m02].on")
        by = {r["id"]: r for r in page.evaluate(rows)}
        self.assertEqual((by["m01"]["on"], by["m01"]["act"]), (False, 0), by)
        on = by["m02"]
        self.assertEqual(on["lines"], 1, on)                                                # one row of four
        self.assertGreaterEqual(on["least"], 34, on)                                        # a thumb's worth each
        self.assertGreaterEqual(on["under"], 0, on)                                         # under the thumbnail and the words
        self.assertTrue(on["inside"] and all(0 <= m <= 16 for m in on["margins"]), on)      # across the card, inside it
        page.tap("#moments .m.on [data-edit]")                                              # and they are pressed where they are drawn
        page.wait_for_selector("#editor.open")
        self.assertEqual(page.input_value("#edTitle"), "late")
        for size in (PHONE, DESKTOP):
            with self.subTest(size=size["viewport"]["width"]):
                page = self.open(self.SHARE, size)
                page.wait_for_selector("#moments .m .act button", state="attached")
                self.assertTrue(all(r["act"] > 20 and not r["on"] for r in page.evaluate(rows)), page.evaluate(rows))

    # a form that has the column: its box against the column's and the picture's, what it holds against itself
    FORM = """q => { const r = e => { const b = e.getBoundingClientRect(); return {left: b.left, right: b.right, top: b.top, bottom: b.bottom, width: b.width, height: b.height}; };
      const f = document.querySelector(q), hit = e => { const b = e.getBoundingClientRect(); return e.contains(document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2)); };
      return {form: r(f), video: r(v), strip: r(strip), w: [f.scrollWidth, f.clientWidth], h: [f.scrollHeight, f.clientHeight], focus: document.activeElement.tagName,
              buttons: [...f.querySelectorAll('button')].filter(b => b.offsetParent).map(b => ({text: b.textContent, hit: hit(b), ...r(b)})),
              fields: [...f.querySelectorAll('input:not([type=checkbox]), textarea, select')].filter(e => e.offsetParent).map(e => ({id: e.id, ...r(e)})), seen: hit(v) && hit(strip)}; }"""

    def in_the_column(self, b):
        f = b["form"]
        self.assertTrue(abs(f["left"]) <= 1 and f["top"] <= 1 and f["bottom"] >= 400 and f["bottom"] <= 412.5 and f["width"] >= 280, b)   # the column, top to bottom
        self.assertLessEqual(f["right"], b["video"]["left"], b)                             # beside the picture, not over it
        self.assertTrue(b["seen"] and b["strip"]["right"] > b["strip"]["left"] + 400, b)    # the picture and the strip stay in sight
        self.assertLessEqual(b["w"][0], b["w"][1], b)                                       # nothing spills sideways
        for part in b["fields"] + b["buttons"]:
            self.assertTrue(part["left"] >= f["left"] and part["right"] <= f["right"] + 0.5, (part, b))

    def test_on_its_side_a_form_takes_the_column(self):
        """A moment's form and the share panel take the column's place (as a sheet over the bottom they covered the
        picture, the strip and the buttons, 243 px of the 412): the picture and the strip stay in sight for in, out
        and now, and save and cancel stay at the bottom of the column however many tags there are. The form does not
        call the keyboard up, which would cover the tags; a tap on the title does. Upright it opens on the title."""
        page = self.open(self.SHARE, LANDSCAPE)
        page.wait_for_function("() => v.readyState >= 1")
        page.evaluate("() => { v.currentTime = 2.5; }")
        page.tap(".mctl [data-act=tag]")
        page.wait_for_selector("#editor.open")
        b = page.evaluate(self.FORM, "#editor")
        self.in_the_column(b)
        self.assertNotIn(b["focus"], ("INPUT", "TEXTAREA"), b)                              # no keyboard until a field is tapped
        self.assertEqual([x["text"] for x in b["buttons"]], ["now", "now", "save", "cancel"])
        self.assertTrue(all(x["hit"] and x["height"] >= 30 for x in b["buttons"]), b)
        self.assertTrue(all(x["width"] >= 60 for x in b["fields"]), b)
        page.evaluate("() => { v.currentTime = 4.25; }")
        page.tap("#editor .row:first-child button >> nth=1")                                # out: now, read off the picture beside it
        self.assertEqual(page.input_value("#edOut"), page.evaluate("() => fmt(4.25)"))
        page.evaluate("""() => { $('#edTags').insertAdjacentHTML('afterbegin', Array.from({length: 60}, (_, i) => `<span class="chip">tag-${i}</span>`).join('')) }""")
        b = page.evaluate(self.FORM, "#editor")                                             # more tags than the column is tall: the form scrolls,
        self.in_the_column(b)
        self.assertGreater(b["h"][0], b["h"][1], b)
        for x in b["buttons"][-2:]:                                                         # save and cancel stay where they were
            self.assertTrue(x["hit"] and 360 <= x["top"] and x["bottom"] <= 412.5, (x, b))
        page.tap("#edTitle")
        self.assertEqual(page.evaluate("() => document.activeElement.id"), "edTitle")
        page.tap("#editor button:text-is('cancel')")
        page.wait_for_function("() => !$('#editor').classList.contains('open')")
        page.tap("#moments .m[data-id=m01] .ttl")                                           # the share panel, from the moment's own buttons
        page.tap("#moments .m.on [data-share]")
        page.wait_for_selector("#sharebox.open")
        page.wait_for_selector("#shThumbs img")
        b = page.evaluate(self.FORM, "#sharebox")
        self.in_the_column(b)
        publish = next(x for x in b["buttons"] if x["text"] == "publish")
        self.assertTrue(publish["hit"] and publish["bottom"] <= 412.5 and publish["top"] >= 300, b)   # at the bottom of the column, whatever is above
        upright = self.open(self.SHARE, PHONE)
        upright.tap(".mctl [data-act=tag]")
        upright.wait_for_selector("#editor.open")
        self.assertEqual(upright.evaluate("() => document.activeElement.id"), "edTitle")

    def test_on_its_side_a_question_is_asked_over_the_picture(self):
        """A question (a clip's new session, a name) is asked at the top of the picture, beside the column: along the
        bottom edge the keyboard it calls up would cover it."""
        page = self.open(self.SHARE, LANDSCAPE)
        page.evaluate("() => { window.__said = ask('move 001 to which session?', '2026-10-04-share'); }")
        page.wait_for_selector("#askbox.open")
        b = page.evaluate(self.FORM, "#askbox")
        f, v = b["form"], b["video"]
        self.assertTrue(f["top"] <= v["top"] + 1 and f["bottom"] <= 0.4 * 412, b)           # the top of the screen
        self.assertTrue(f["left"] >= v["left"] - 1 and f["right"] <= v["right"] + 1 and f["width"] >= 400, b)   # over the picture, not the column
        self.assertLessEqual(b["w"][0], b["w"][1], b)
        self.assertEqual(b["focus"], "INPUT", b)                                            # a question is for typing
        self.assertTrue(all(x["hit"] and x["left"] >= f["left"] and x["right"] <= f["right"] for x in b["buttons"]) and len(b["buttons"]) == 2, b)
        self.assertGreaterEqual(b["fields"][0]["width"], 160, b)
        page.tap("#askCancel")
        self.assertIsNone(page.evaluate("() => window.__said"))
        self.assertFalse(page.is_visible("#askbox"))

    # the side's one rule the other way round: all a change of sides would write
    OTHER_SIDE = """@media (orientation: landscape) and (max-height: 520px) { body.phone {
      --cols:var(--rail) minmax(0, 1fr) var(--col);
      --areas:"rail video head" "rail video tabs" "rail video chips" "rail video list" "rail strip list" "rail read list";
      --pad:0 var(--ir) var(--ib) calc(var(--gap) + var(--il)); --edge:0 0 0 1px; --status:calc(var(--col) + var(--gap) + var(--ir) + 4px);
      --pk-cols:minmax(0, 1fr) var(--col); --pk-areas:"yh month" "year month" "ym month" "list month" } }"""

    def test_which_edge_has_the_lists_is_one_rule(self):
        """Which edge the lists are on is said in one rule (the tracks, the areas' names, three values). With that rule
        the other way round, here as a style of the test's own, the column is at the right edge and the rail at the
        left, and a form, a question, the status line and the picker's month go with them: a `left` or a `right`
        written anywhere else in the layout would leave its part behind."""
        page = self.open(self.SHARE, LANDSCAPE)
        page.add_style_tag(content=self.OTHER_SIDE)
        page.wait_for_function("() => v.readyState >= 1")
        page.evaluate("() => { v.currentTime = 2.5; readout(); $('#status').textContent = 'decoding blackbox in the background, arms appear when done…'; }")
        b = page.evaluate(self.LAND)
        v, col, rail = b["video"], b["head"], b["rail"]
        self.assertTrue(col["width"] >= 280 and abs(col["right"] - 927) <= 1, b)             # the column at the right edge,
        self.assertTrue(0 <= rail["left"] <= 8 and rail["right"] <= v["left"] and v["right"] <= col["left"], b)   # the rail at the left, the picture between
        self.assertTrue(v["height"] >= 300 and v["width"] >= 520, b)
        for part in ("session", "tabs", "chips", "pane"):
            self.assertTrue(b[part]["left"] >= col["left"] - 0.5 and b[part]["right"] <= col["right"] + 0.5 and b[part]["width"] > 100, (part, b))
        for part in ("strip", "read"):
            self.assertAlmostEqual(b[part]["left"], v["left"], delta=1, msg=(part, b))
            self.assertAlmostEqual(b[part]["right"], v["right"], delta=1, msg=(part, b))
        st = b["status"]                                                                     # the status line: still the readout's end
        self.assertTrue(st["left"] >= v["left"] and v["right"] - 12 <= st["right"] <= v["right"] + 0.5 and st["width"] > 100, b)
        self.assertTrue(all(x["width"] >= 44 and x["left"] >= rail["left"] and x["right"] <= rail["right"] for x in b["buttons"]), b)
        for q, sw, cw in b["spill"]:
            self.assertLessEqual(sw, cw, (q, b))
        self.assertEqual(page.evaluate("() => { const e = getComputedStyle(document.body, '::after'); return [e.borderLeftWidth, e.borderRightWidth]; }"), ["1px", "0px"])   # the column's line: towards the picture
        page.tap(".mctl [data-act=tag]")                                                     # a moment's form: where the column is
        page.wait_for_selector("#editor.open")
        f = page.evaluate(self.FORM, "#editor")
        self.assertTrue(abs(f["form"]["left"] - col["left"]) <= 1 and abs(f["form"]["right"] - 927) <= 1 and f["form"]["top"] <= 1 and f["form"]["bottom"] >= 400 and f["seen"], f)
        self.assertTrue(all(x["hit"] for x in f["buttons"]) and len(f["buttons"]) == 4, f)
        page.tap("#editor button:text-is('cancel')")
        page.evaluate("() => { window.__said = ask('move 001 to which session?', '2026-10-04-share'); }")   # a question: over the picture
        page.wait_for_selector("#askbox.open")
        q = page.evaluate(self.FORM, "#askbox")["form"]
        self.assertTrue(q["left"] >= v["left"] - 1 and q["right"] <= v["right"] + 1 and q["width"] >= 400 and q["top"] <= v["top"] + 1, q)
        page.tap("#askCancel")
        page.tap("#session")                                                                 # the picker: the month under the session's button
        page.wait_for_selector(".pk-row.sel")
        k = page.evaluate(self.PICKER)
        self.assertTrue(k["button"], k)
        for part in ("nav", "dow", "grid", "chips"):
            self.assertTrue(k[part]["left"] >= col["left"] and k[part]["right"] <= col["right"] and k[part]["top"] >= col["bottom"] and k[part]["bottom"] <= 412.5, (part, k))
        for part in ("yh", "year", "ym", "list"):                                            # the year and the list at the left of it
            self.assertTrue(k[part]["left"] >= 0 and k[part]["right"] <= col["left"] and k[part]["width"] >= 500, (part, k))
        self.assertTrue(all(d["left"] >= k["grid"]["left"] - 0.5 and d["right"] <= k["grid"]["right"] + 0.5 and d["bottom"] <= k["grid"]["bottom"] + 0.5 for d in k["cells"]), k)
        for sel, sw, cw in k["widths"]:
            self.assertLessEqual(sw, cw, (sel, k))

    def test_on_its_side_the_gestures(self):
        """On its side the header is in the column and never hides, so a drag up over the strip hides nothing, and a
        header hidden before the phone turned does not switch the pull off. The pull to refresh is as long as upright
        (22 % of the screen's longer side, 204 px: of the 412 px height it would be 91, and 90 fired by accident). A
        swipe on the picture still turns to the next clip."""
        page = self.open("2026-10-16-swipe", LANDSCAPE)
        drag = """([q, dy]) => { const el = document.querySelector(q), r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
          const t = yy => new Touch({identifier: 1, target: el, clientX: x, clientY: yy});
          const fire = (type, yy) => el.dispatchEvent(new TouchEvent(type, {bubbles: true, touches: type === 'touchend' ? [] : [t(yy)], changedTouches: [t(yy)]}));
          fire('touchstart', y);
          for (let d = 10; d <= Math.abs(dy); d += 10) fire('touchmove', y + Math.sign(dy) * d);
          window.__release = () => fire('touchend', y + dy);     // a separate call: the release may reload the page
          return document.getElementById('ptr').textContent; }"""
        page.evaluate(drag, ["#strip", -80])
        page.evaluate("() => window.__release()")
        self.assertFalse(page.evaluate("() => document.body.classList.contains('hide-head')"))
        self.assertGreater(page.evaluate("() => document.querySelector('header').getBoundingClientRect().height"), 30)
        clip = page.evaluate("() => clip")
        page.evaluate(self.SWIPE, [-150, 0, None, 1])                                        # to the left on the picture: the next clip
        page.wait_for_function("c => clip !== c", arg=clip)
        self.assertEqual(page.evaluate("() => clipNum(clip)"), "002")
        page.evaluate("() => { document.body.classList.add('hide-head'); window.__before = 1; }")   # hidden upright, before the turn: it shows here
        self.assertGreater(page.evaluate("() => document.querySelector('header').getBoundingClientRect().height"), 30)
        self.assertEqual(page.evaluate(drag, ["header", 180]), "↓ pull to refresh")
        page.evaluate("() => { setTimeout(window.__release, 100); }")
        page.wait_for_timeout(400)
        self.assertEqual(page.evaluate("() => window.__before"), 1)                          # no reload
        self.assertEqual(page.evaluate(drag, ["header", 220]), "↻ release to refresh")
        with page.expect_navigation():
            page.evaluate("() => { setTimeout(window.__release, 100); }")
        page.wait_for_load_state("load")
        page.wait_for_function("() => typeof S !== 'undefined' && S && S.session")
        self.assertIsNone(page.evaluate("() => window.__before"))
        upright = self.open("2026-10-16-swipe", PHONE)                                       # upright the drag still hides the header, and a hidden header has no pull
        upright.evaluate(drag, ["#strip", -80])
        upright.evaluate("() => window.__release()")
        self.assertTrue(upright.evaluate("() => document.body.classList.contains('hide-head')"))
        self.assertEqual(upright.evaluate("() => document.querySelector('header').getBoundingClientRect().height"), 0)
        upright.evaluate(drag, ["header", 260])
        self.assertFalse(upright.evaluate("() => document.getElementById('ptr').classList.contains('on')"))

    def test_the_inbox_says_what_became_of_a_batch_since(self):
        """A batch's clips deleted since, the ones too short to keep and the failure a retry answered: the inbox tab
        says them, the clips by the names they came in under."""
        from acroscope.store.db import Db
        db, b = Db(self.root / "t.db"), "20261013-120000-inbx"
        db.set_batch(b, status="failed", error="OSError: what the first run said")
        db.retry_batch(b)
        db.add_batch_clip(b, "VID0001.mov", "c0000000009.mp4", "2026-10-13-phone")
        db.add_batch_clip(b, "VID0002.mov", "", "2026-10-13-phone", trash="trash/2026-10-13/2026-10-13-phone/short/VID0002.mov", length=3.0)
        db.set_batch(b, status="done", session="2026-10-13-phone", result={"clips": ["2026-10-13_009"], "logs": []})
        gone, short = "20261013-130000-gone", "20261013-140000-shrt"          # one of each on its own
        db.set_batch(gone, status="done", session="2026-10-13-phone")
        for i in (1, 2):
            db.add_batch_clip(gone, f"VID000{i}.mov", f"c000000001{i}.mp4", "2026-10-13-phone")
        db.set_batch(short, status="done", session="2026-10-13-phone")
        db.add_batch_clip(short, "VID0007.mov", "", "2026-10-13-phone", trash="trash/2026-10-13/2026-10-13-phone/short/VID0007.mov", length=2.0)
        page = self.open("2026-10-13-phone")
        rows = page.evaluate("""async () => { await renderInbox();
          return Object.fromEntries([...document.querySelectorAll('#inbox .batch')].map(e => [e.querySelector('.id').textContent, e.innerText])); }""")
        row = rows[b]
        self.assertRegex(row, r"(?<!\d)0 clips")                             # not 10
        self.assertIn("1 deleted since: VID0001.mov", row)
        self.assertIn("1 too short to keep: VID0002.mov", row)
        self.assertIn("tried again after: OSError: what the first run said", row)
        self.assertNotIn("retry", row)                                    # done: nothing to try again
        self.assertIn("2 deleted since: VID0001.mov, VID0002.mov", rows[gone])
        self.assertNotIn("too short", rows[gone])
        self.assertIn("1 too short to keep: VID0007.mov", rows[short])
        self.assertNotIn("deleted", rows[short])
        self.assertNotIn("tried again", rows[short])

    def test_the_inbox_says_what_was_set_aside_and_what_was_rebuilt(self):
        """#76: a clip that could not be read (set aside in the Bin) and one rebuilt from a recording that never
        finished: the inbox tab names each, by the name it came in under."""
        from acroscope.store.db import Db
        db, b = Db(self.root / "t.db"), "20261013-150000-brkn"
        db.set_batch(b, status="done", session="2026-10-13-phone")
        db.add_batch_clip(b, "VID0003.mov", "", "2026-10-13-phone", trash="trash/2026-10-13/2026-10-13-phone/broken/VID0003.mov",
                          error="ffprobe exited 1: VID0003.mov: Invalid data found when processing input")
        db.add_batch_clip(b, "VID0004.mov", "c0000000019.mp4", "2026-10-13-phone", repair="rebuilt from 360 frames at 60 fps")
        page = self.open("2026-10-13-phone")
        row = page.evaluate("""async () => { await renderInbox();
          return [...document.querySelectorAll('#inbox .batch')].find(e => e.querySelector('.id').textContent === '20261013-150000-brkn').innerText; }""")
        self.assertIn("1 unreadable, in the bin: VID0003.mov", row)
        self.assertIn("1 rebuilt (its recording never finished): VID0004.mov", row)
        self.assertNotIn("too short", row)

    def test_the_inbox_says_when_automatch_failed(self):
        """2026-12-02: a batch done with no clip matched, and nothing said why. The batch whose automatch run
        failed says so, with its exit (the server's log has the rest); one whose run went through says nothing."""
        from acroscope.store.db import Db
        db, b, ok = Db(self.root / "t.db"), "20261013-160000-amfl", "20261013-160500-amok"
        db.set_batch(b, status="done", session="2026-10-13-phone", result={"clips": [], "logs": [], "automatch": "exit 1"})
        db.add_batch_clip(b, "VID0005.mov", "c0000000019.mp4", "2026-10-13-phone")     # its notes: the result is rebuilt
        db.set_batch(ok, status="done", session="2026-10-13-phone", result={"clips": [], "logs": []})
        db.add_batch_clip(ok, "VID0006.mov", "c0000000019.mp4", "2026-10-13-phone")
        page = self.open("2026-10-13-phone")
        rows = page.evaluate("""async () => { await renderInbox();
          return Object.fromEntries([...document.querySelectorAll('#inbox .batch')].map(e => [e.querySelector('.id').textContent, e.innerText])); }""")
        self.assertIn("automatch failed (exit 1)", rows[b])
        self.assertNotIn("automatch", rows[ok])

    def test_an_empty_inbox_says_how_a_batch_gets_in(self):
        """No batch at all: the tab says the two ways one gets in, from a paired device and as a folder put into
        inbox/ with its .done marker, and nothing counts as open. On the desktop and on the phone, where the line
        wraps inside the tab."""
        for size in (DESKTOP, PHONE):
            with self.subTest(size=size["viewport"]["width"]):
                page = self.open("2026-10-13-phone", size)
                page.route("**/api/inbox", lambda r: r.fulfill(status=200, body="[]", content_type="application/json"))
                said = page.evaluate("""async () => {
                  if (phoneQuery.matches) showMTab('inbox'); else document.querySelector('.tab[data-tab=inbox]').click();
                  await renderInbox();
                  const e = document.querySelector('#inbox .empty'), r = e.getBoundingClientRect();
                  return {text: e.innerText, rows: document.querySelectorAll('#inbox .batch').length, open: $('#inboxCount').textContent,
                          hit: e.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)),
                          top: r.top, bottom: r.bottom, high: innerHeight, fits: e.scrollWidth <= e.clientWidth, right: r.right, inner: innerWidth}; }""")
                self.assertEqual(said["text"], "inbox empty: a paired device hands batches in, or a folder is put into inbox/<batch>/ with a .done marker")
                self.assertEqual((said["rows"], said["open"]), (0, ""))
                # on the screen, and then inside its tab: a line in a pane that is not shown has no size, and fits anything.
                # Its middle is the line itself: not moved off to a side, not under something else
                self.assertTrue(0 <= said["top"] < said["bottom"] <= said["high"] and said["hit"], said)
                self.assertTrue(said["fits"] and said["right"] <= said["inner"] + 0.5, said)

    def stage(self, device: str, batch: str, files: dict, quiet: float = 0, sidecar: dict | None = None, lengths: str | None = None) -> None:
        """A batch as the drop stages one, {name: (bytes here, bytes declared)}: sparse files of those sizes and the
        list of what was declared, last touched `quiet` seconds ago."""
        d = self.data / "drop" / device / batch
        shutil.rmtree(d, ignore_errors=True)
        (d / "files").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.data / "drop", True)
        declared = {name: n for name, (_, n) in files.items()}
        for name, (here, _) in files.items():
            with open(d / "files" / name, "wb") as f:
                f.truncate(here)
        if sidecar is not None:
            (d / "files" / "import.json").write_text(json.dumps(sidecar))
            declared["import.json"] = (d / "files" / "import.json").stat().st_size
        (d / "lengths.json").write_text(lengths if lengths is not None else json.dumps(declared))
        at = time.time() - quiet
        for f in (d, *d.rglob("*")):
            os.utime(f, (at, at))

    def inbox_rows(self, page) -> dict:
        """The inbox tab's rows as they are drawn, the tab shown (a pane not shown has no layout to measure)."""
        return page.evaluate("""async () => {
          if (phoneQuery.matches) showMTab('inbox'); else document.querySelector('.tab[data-tab=inbox]').click();
          await renderInbox();
          return Object.fromEntries([...document.querySelectorAll('#inbox .batch')].map(e => [e.querySelector('.id').textContent + ' ' + (e.dataset.device || ''), {
            text: e.innerText, fits: e.scrollWidth <= e.clientWidth, right: e.getBoundingClientRect().right, inner: innerWidth,
            bar: e.querySelector('.pg i') ? e.querySelector('.pg i').style.width : null, state: e.querySelector('.st').textContent}]));
        }""")

    def test_the_inbox_shows_a_batch_that_is_still_uploading(self):
        """#112: a batch a device is sending through the drop is in the inbox tab before its commit: whose it is,
        the session its sidecar plans, how many files are whole, the bytes here of the bytes declared with a bar, and
        the file arriving. It counts as open. On the desktop and on the phone, where nothing spills out of the row."""
        from acroscope.store.db import Db
        db = Db(self.root / "t.db")
        dev = db.add_device("Rudi's Pixel")["id"]
        b = "20261219-101500-ab12"
        for size in (DESKTOP, PHONE):
            with self.subTest(size=size["viewport"]["width"]):
                page = self.open("2026-10-13-phone", size)
                before = page.evaluate("async () => { await renderInbox(); return $('#inboxCount').textContent; }")
                self.stage(dev, b, {"x.bbl": (2_000_000, 2_000_000), "VID00059.mov": (400_000_000, 400_000_000), "VID00060.mov": (398_000_000, 398_000_000),
                                    "VID00061.mov": (400_000_000, 1_000_000_000), "VID00062.mov": (0, 1_600_000_000)},
                           sidecar={"date": "2026-12-19", "session": "park"})
                row = self.inbox_rows(page)[f"{b} {dev}"]
                lines = [" ".join(x.split()) for x in row["text"].splitlines() if x.strip()]
                self.assertEqual(lines, ["20261219-101500-ab12 uploading from Rudi's Pixel → 2026-12-19-park (planned)",
                                         "3 of 5 files · 1.2 of 3.4 GB · VID00061.mov 40 %"])
                self.assertEqual((row["state"], row["bar"]), ("uploading", "35%"))
                self.assertTrue(row["fits"] and row["right"] <= row["inner"] + 0.5, row)
                count = lambda text: int(text.strip("()") or 0)
                self.assertEqual(count(page.evaluate("() => $('#inboxCount').textContent")), count(before) + 1)      # open, like a batch arriving
                shutil.rmtree(self.data / "drop")
                self.assertNotIn(f"{b} {dev}", self.inbox_rows(page))
                self.assertEqual(page.evaluate("() => $('#inboxCount').textContent"), before)

    def test_the_inbox_says_when_an_upload_has_stopped(self):
        """With no file arriving, the row says for how long nothing came, and from a day on when the batch is dropped.
        Two devices under one id are two rows; a device no row knows is shown by its id; a batch whose list of
        lengths cannot be read is a row of nothing, not a broken one."""
        from acroscope.store.db import Db
        db = Db(self.root / "t.db")
        one, two = db.add_device("field phone")["id"], db.add_device("spare phone")["id"]
        b = "20261219-090000-st0p"
        self.stage(one, b, {"VID00001.mov": (300_000, 1_000_000)}, quiet=3 * 3600 + 120)
        self.stage(two, b, {"VID00001.mov": (700_000, 1_000_000), "VID00002.mov": (0, 12_400_000)}, quiet=2 * 86400 + 3600)
        self.stage("d00000000aa", "20261219-091000-n0ne", {"VID00001.mov": (5_000, 5_000)}, quiet=20)       # under a minute still at the second size's look
        self.stage("d00000000aa", "20261219-092000-l0st", {"VID00001.mov": (5_000, 5_000)}, quiet=9 * 86400, lengths='{"VID00001.mov": 5')
        for size in (DESKTOP, PHONE):
            with self.subTest(size=size["viewport"]["width"]):
                rows = self.inbox_rows(self.open("2026-10-13-phone", size))
                text = lambda key: [" ".join(x.split()) for x in rows[key]["text"].splitlines() if x.strip()]
                self.assertEqual(text(f"{b} {one}"), ["20261219-090000-st0p uploading from field phone", "0 of 1 files · 0.3 of 1.0 MB", "nothing for 3 h"])
                self.assertEqual(text(f"{b} {two}"), ["20261219-090000-st0p uploading from spare phone", "0 of 2 files · 0.7 of 13.4 MB",
                                                      "nothing for 2 days, dropped in 5 days"])
                self.assertEqual(text("20261219-091000-n0ne d00000000aa"), ["20261219-091000-n0ne uploading from d00000000aa", "1 of 1 files · 5.0 of 5.0 kB"])
                self.assertEqual(text("20261219-092000-l0st d00000000aa"), ["20261219-092000-l0st uploading from d00000000aa", "0 of 0 files · 0.0 of 0.0 kB",
                                                                            "nothing for 9 days, dropped by the next housekeeping"])
                self.assertEqual(rows["20261219-092000-l0st d00000000aa"]["bar"], "0%")
                for key, row in rows.items():
                    self.assertTrue(row["fits"] and row["right"] <= row["inner"] + 0.5, (key, row))

    def test_a_file_a_piece_is_on_is_not_waited_for(self):
        """A sender that has said nothing for a minute still holds its file until the server lets it go: the row
        names the file, and does not say nothing came."""
        page = self.open("2026-10-13-phone")
        row = {"id": "20261219-101500-ab12", "status": "uploading", "device": "d0123456789", "device_name": "field phone", "files": 1, "complete": 0,
               "clips": 1, "logs": 0, "bytes": 300, "declared": 1000, "current": {"name": "VID00001.mov", "bytes": 300, "declared": 1000}, "planned": None,
               "last": "2026-12-19T10:20:00+00:00", "expires": "2026-12-26T10:20:00+00:00", "quiet": 7200}
        text = lambda r: page.evaluate("r => { const d = document.createElement('div'); d.innerHTML = uploadingRow(r); return d.textContent; }", r)
        self.assertIn("VID00001.mov 30 %", text(row))
        self.assertNotIn("nothing for", text(row))
        self.assertIn("nothing for 2 h", text(dict(row, current=None)))

    def test_an_uploading_row_at_its_edges(self):
        """The row says what `acroscope inbox` says of the batch (tests/test_cli.py), and is held at the same edges:
        from when nothing is said to have come, the unit it is said in, when the batch is dropped, the unit of the
        bytes. A percentage is the whole ones that are here, never rounded up to one that is not."""
        page = self.open("2026-10-13-phone")
        row = {"id": "20261219-101500-ab12", "status": "uploading", "device": "d0123456789", "device_name": "field phone", "files": 5, "complete": 3,
               "clips": 4, "logs": 1, "bytes": 1_200_000_000, "declared": 3_400_000_000, "current": None, "planned": None,
               "last": "2026-12-19T10:20:00+00:00", "expires": "2026-12-26T10:20:00+00:00", "quiet": 4}
        look = lambda rows: page.evaluate("""rows => rows.map(r => { const d = document.createElement('div'); d.innerHTML = uploadingRow(r);
            return {text: d.textContent, bar: d.querySelector('.pg i').style.width, made: d.querySelectorAll('img, b b').length}; })""", rows)
        waits = {59: "", 60: "nothing for 1 min", 3599: "nothing for 59 min", 3600: "nothing for 1 h", 86399: "nothing for 23 h",
                 86400: "nothing for 1 day, dropped in 6 days", 2 * 86400 + 7200: "nothing for 2 days, dropped in 5 days",
                 6 * 86400 + 3600: "nothing for 6 days, dropped in 23 h", 7 * 86400 - 60: "nothing for 6 days, dropped in 1 min",
                 7 * 86400: "nothing for 7 days, dropped by the next housekeeping", 9 * 86400: "nothing for 9 days, dropped by the next housekeeping"}
        for (quiet, said), got in zip(waits.items(), look([dict(row, quiet=q) for q in waits])):
            self.assertEqual(got["text"].split(" GB", 1)[1], said, quiet)
        sizes = {(400, 6_252): "0.4 of 6.3 kB", (300_000, 999_999): "300.0 of 1000.0 kB", (300_000, 1_000_000): "0.3 of 1.0 MB",
                 (12_000_000, 999_999_999): "12.0 of 1000.0 MB", (400_000_000, 1_000_000_000): "0.4 of 1.0 GB"}
        for (size, said), got in zip(sizes.items(), look([dict(row, bytes=size[0], declared=size[1]) for size in sizes])):
            self.assertIn(f"3 of 5 files · {said}", got["text"], size)
        nearly, part = look([dict(row, bytes=996, declared=1000, current={"name": "VID00009.mov", "bytes": 399, "declared": 1000}),
                             dict(row, bytes=3_399_999_999, current={"name": "VID00009.mov", "bytes": 999_999, "declared": 1_000_000})])
        self.assertEqual((nearly["bar"], part["bar"]), ("99%", "99%"))        # not whole until it is
        self.assertIn("VID00009.mov 39 %", nearly["text"])
        self.assertIn("VID00009.mov 99 %", part["text"])
        named = look([dict(row, planned="<img src=x><b>park</b>")])[0]         # ingest's naming never lets this through; the row would not either
        self.assertIn("→ <img src=x><b>park</b> (planned)", named["text"])
        self.assertEqual(named["made"], 0)

    def test_an_uploading_row_is_text_whatever_the_device_sends(self):
        """A device names itself when it is paired and names its files: both are shown as the text they are, and a
        name as long as a name may be wraps inside the row."""
        from acroscope.store.db import Db
        dev = Db(self.root / "t.db").add_device('<img src=x onerror="window.pwned=1">')["id"]
        b, long = "20261219-100000-xss1", "VID" + "0" * 190 + ".mov"
        self.stage(dev, b, {'VID<img src=x onerror="window.pwned=2">.mov': (10, 1000)})
        self.stage(dev, "20261219-100500-l0ng", {long: (10, 1000)})
        for size in (DESKTOP, PHONE):
            with self.subTest(size=size["viewport"]["width"]):
                page = self.open("2026-10-13-phone", size)
                rows = self.inbox_rows(page)
                self.assertIn('from <img src=x onerror="window.pwned=1">', rows[f"{b} {dev}"]["text"])
                self.assertIn('VID<img src=x onerror="window.pwned=2">.mov 1 %', rows[f"{b} {dev}"]["text"])
                page.wait_for_timeout(100)
                self.assertIsNone(page.evaluate("() => window.pwned ?? null"))
                self.assertEqual(page.evaluate("() => document.querySelectorAll('#inbox img').length"), 0)
                row = rows[f"20261219-100500-l0ng {dev}"]
                self.assertIn(long, row["text"].replace("\n", ""))
                self.assertTrue(row["fits"] and row["right"] <= row["inner"] + 0.5, row)

    def test_no_empty_row_between_the_controls_and_the_pane(self):
        """The readout under the controls is empty until the video reports a time: it takes no room then (it left
        ~32 px of nothing between the buttons and the list); once it reads, it is there."""
        page = self.open("2026-10-13-phone", PHONE)
        gap = page.evaluate("""() => { showMTab('clips'); document.getElementById('readout').innerHTML = '';
          return document.querySelector('aside').getBoundingClientRect().top - document.querySelector('.mctl').getBoundingClientRect().bottom; }""")
        self.assertLessEqual(gap, 8)
        h = page.evaluate("() => { readout(); return document.getElementById('readout').getBoundingClientRect().height; }")
        self.assertGreater(h, 10)

    def test_pull_to_refresh_needs_a_long_pull(self):
        """With the header showing, a pull down on it of 22 % of the screen height (204 px on Rudi's phone) reloads
        the page; a shorter one does not."""
        page = self.open("2026-10-13-phone", PHONE)
        pull = """dy => {
          const el = document.querySelector('header'), x = 200, y = 60;
          const t = yy => new Touch({identifier: 1, target: el, clientX: x, clientY: yy});
          const fire = (type, yy) => el.dispatchEvent(new TouchEvent(type, {bubbles: true, touches: type === 'touchend' ? [] : [t(yy)], changedTouches: [t(yy)]}));
          fire('touchstart', y);
          for (let d = 10; d <= dy; d += 10) fire('touchmove', y + d);
          window.__release = () => fire('touchend', y + dy);     // a separate call: the release may reload the page
          return document.getElementById('ptr').textContent;
        }"""
        release = "() => { setTimeout(window.__release, 100); }"
        page.evaluate("window.__before = 1")
        self.assertEqual(page.evaluate(pull, 180), "↓ pull to refresh")
        page.evaluate(release)
        page.wait_for_timeout(400)
        self.assertEqual(page.evaluate("window.__before"), 1)                  # no reload
        self.assertEqual(page.evaluate(pull, 220), "↻ release to refresh")
        with page.expect_navigation():
            page.evaluate(release)
        page.wait_for_load_state("load")
        page.wait_for_function("() => typeof S !== 'undefined' && S && S.session")      # the reloaded player is up
        self.assertIsNone(page.evaluate("window.__before"))
        self.assertIn("session=2026-10-13-phone", page.url)                    # comes back to the same session

    # ---- the phone: swipe between clips, the hints, all clips' moments, tag pauses ---------------------------------

    # [dx, dy, start this many px above the video's bottom (None: at 40 % of its height), fingers]
    SWIPE = """([dx, dy, fromBottom, fingers]) => {
      const v = document.getElementById('v'), r = v.getBoundingClientRect();
      const x = r.left + r.width / 2 - dx / 2, y = fromBottom != null ? r.bottom - fromBottom : r.top + r.height * 0.4;
      const t = (xx, yy, id = 1) => new Touch({identifier: id, target: v, clientX: xx, clientY: yy});
      const fire = (type, xx, yy) => v.dispatchEvent(new TouchEvent(type, {bubbles: true, touches: type === 'touchend' ? [] : [t(xx, yy)], changedTouches: [t(xx, yy)]}));
      if ((fingers || 1) > 1) v.dispatchEvent(new TouchEvent('touchstart', {bubbles: true, touches: [t(x, y), t(x + 40, y, 2)], changedTouches: [t(x, y), t(x + 40, y, 2)]}));
      else fire('touchstart', x, y);
      for (let k = 1; k <= 5; k++) fire('touchmove', x + dx * k / 5, y + dy * k / 5);
      fire('touchend', x + dx, y + dy);
    }"""

    def test_swipe_on_the_video_changes_clip(self):
        """On the phone a sideways swipe on the video goes to the next clip (to the left) or the previous one (to the
        right), like turning a page; not past the ends, not on a mostly vertical drag, not from the video's own
        controls at its bottom (the seek bar)."""
        page = self.open("2026-10-16-swipe", PHONE)
        page.evaluate("() => loadClip('2026-10-16_001.mp4')")
        on = lambda: page.evaluate("() => clip")
        page.evaluate(self.SWIPE, [-150, 10, None])
        page.wait_for_function("() => clip === '2026-10-16_002.mp4'")
        page.evaluate(self.SWIPE, [-150, 10, None])
        page.wait_for_function("() => clip === '2026-10-16_003.mp4'")
        page.evaluate(self.SWIPE, [-150, 10, None])                     # the last one: stays
        page.wait_for_timeout(200)
        self.assertEqual(on(), "2026-10-16_003.mp4")
        page.evaluate(self.SWIPE, [150, -10, None])
        page.wait_for_function("() => clip === '2026-10-16_002.mp4'")
        page.evaluate(self.SWIPE, [-60, 120, None])                     # mostly down: the header's gesture
        page.evaluate(self.SWIPE, [-30, 0, None])                       # too short: a tap that slid
        page.evaluate(self.SWIPE, [-150, 0, 20])                       # on the seek bar
        page.wait_for_timeout(200)
        self.assertEqual(on(), "2026-10-16_002.mp4")
        dpage = self.open("2026-10-16-swipe")                            # the desktop has keys and the list: no swipe
        dpage.evaluate("() => loadClip('2026-10-16_001.mp4')")
        dpage.evaluate(self.SWIPE, [-150, 10, None])
        dpage.wait_for_timeout(200)
        self.assertEqual(dpage.evaluate("() => clip"), "2026-10-16_001.mp4")

    def test_swipe_hints_in_the_padding(self):
        """A faint arrow each side of the video where a swipe leads somewhere, inside the padding that is already
        there: the video keeps its size and place."""
        page = self.open("2026-10-16-swipe", PHONE)
        box = "() => { const r = document.getElementById('v').getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }"
        page.evaluate("() => loadClip('2026-10-16_001.mp4')")
        before = page.evaluate(box)
        hints = """() => [...document.querySelectorAll('.swipe-hint')].filter(h => getComputedStyle(h).display !== 'none')
          .map(h => { const r = h.getBoundingClientRect(); return {side: h.dataset.side, left: r.left, right: r.right, top: r.top, bottom: r.bottom}; })"""
        h = page.evaluate(hints)
        self.assertEqual([x["side"] for x in h], ["next"])               # first clip: only onwards
        page.evaluate("() => loadClip('2026-10-16_002.mp4')")
        h = page.evaluate(hints)
        self.assertEqual(sorted(x["side"] for x in h), ["next", "prev"])
        v = page.evaluate(box)
        self.assertEqual(v, before)
        for x in h:                                                     # in the gutter beside the video, on screen
            if x["side"] == "prev":
                self.assertGreaterEqual(x["left"], 0); self.assertLessEqual(x["right"], v[0] + 0.5)
            else:
                self.assertGreaterEqual(x["left"], v[0] + v[2] - 0.5); self.assertLessEqual(x["right"], 412)
            self.assertTrue(v[1] <= x["top"] and x["bottom"] <= v[1] + v[3])
        page.evaluate("() => loadClip('2026-10-16_003.mp4')")
        self.assertEqual([x["side"] for x in page.evaluate(hints)], ["prev"])
        self.assertEqual(page.evaluate(box), before)
        dpage = self.open("2026-10-16-swipe")                            # not on the desktop
        self.assertEqual(dpage.evaluate(hints), [])

    def test_all_clips_moments_on_the_phone(self):
        """The 'all clips' switch is in the phone's moments tab too; on, the list and ◀◀ ▶▶ go across clips; it
        stays on through a reload."""
        S = "2026-10-16-all"
        self.api.tag(S, "2026-10-16_001.mp4", 1, 2, "one", [])
        self.api.tag(S, "2026-10-16_002.mp4", 3, 4, "two", [])
        page = self.open(S, PHONE)
        page.click("#mtabs [data-mtab=moments]")
        page.evaluate("() => loadClip('2026-10-16_001.mp4')")
        self.assertTrue(page.is_visible("#allClips"))
        self.assertEqual(page.locator("#moments .m").count(), 1)
        page.click("#allClips")
        self.assertEqual(page.locator("#moments .m").count(), 2)
        page.click(".mctl [data-act=next]")
        page.click(".mctl [data-act=next]")
        page.wait_for_function("() => clip === '2026-10-16_002.mp4'")
        page.reload()
        page.wait_for_function("() => typeof S !== 'undefined' && S && S.session")
        self.assertTrue(page.eval_on_selector("#allClips", "c => c.checked"))

    def test_tag_pauses_the_video(self):
        """tag opens the editor at the spot and pauses there, to fill it in at that frame; the t key too."""
        page = self.open("2026-10-16-swipe", PHONE)
        page.evaluate("() => { window.__paused = 0; v.pause = () => { window.__paused++; }; }")
        page.click(".mctl [data-act=tag]")
        self.assertEqual(page.evaluate("window.__paused"), 1)
        self.assertTrue(page.is_visible("#editor"))
        dpage = self.open("2026-10-16-swipe")
        dpage.evaluate("() => { window.__paused = 0; v.pause = () => { window.__paused++; }; }")
        dpage.keyboard.press("t")
        self.assertEqual(dpage.evaluate("window.__paused"), 1)

    # review on #34 ------------------------------------------------------------------------------------------------

    def swipe_page(self):
        page = self.open("2026-10-16-swipe", PHONE)
        page.evaluate("() => loadClip('2026-10-16_002.mp4')")
        return page

    def swiped(self, page, *args, to=None):
        """Swipe from 002 and say where it went (and back to 002 for the next one)."""
        page.evaluate("() => loadClip('2026-10-16_002.mp4')")
        page.evaluate(self.SWIPE, list(args) + [None] * (4 - len(args)))
        page.wait_for_timeout(150)
        return page.evaluate("() => clip")

    def test_swipe_boundaries(self):
        """60 px across swipes and 59 does not; up or down, under half the travel swipes and more does not; from
        57 px above the video's bottom it swipes, from 55 (the seek bar) it does not; two fingers never."""
        page = self.swipe_page()
        self.assertEqual(self.swiped(page, -60, 0), "2026-10-16_003.mp4")
        self.assertEqual(self.swiped(page, -59, 0), "2026-10-16_002.mp4")
        self.assertEqual(self.swiped(page, -150, 70), "2026-10-16_003.mp4")
        self.assertEqual(self.swiped(page, -150, -70), "2026-10-16_003.mp4")
        self.assertEqual(self.swiped(page, -150, -80), "2026-10-16_002.mp4")
        self.assertEqual(self.swiped(page, -150, 80), "2026-10-16_002.mp4")
        self.assertEqual(self.swiped(page, -150, 0, 57), "2026-10-16_003.mp4")
        self.assertEqual(self.swiped(page, -150, 0, 55), "2026-10-16_002.mp4")
        self.assertEqual(self.swiped(page, -150, 0, None, 2), "2026-10-16_002.mp4")

    def test_swipe_says_where_it_went(self):
        """The status names the clip a swipe went to, or that there is none further; two quick swipes leave the
        status as it was before them, not on the first one's text."""
        page = self.swipe_page()
        page.evaluate("() => { document.getElementById('status').textContent = 'before'; }")
        page.evaluate(self.SWIPE, [-150, 0, None, 1])
        self.assertEqual(page.text_content("#status"), "clip 003")
        page.evaluate(self.SWIPE, [-150, 0, None, 1])
        self.assertEqual(page.text_content("#status"), "last clip")
        page.wait_for_timeout(1700)
        self.assertEqual(page.text_content("#status"), "before")
        page.evaluate("() => loadClip('2026-10-16_001.mp4')")
        page.evaluate(self.SWIPE, [150, 0, None, 1])
        self.assertEqual(page.text_content("#status"), "first clip")

    def test_an_arcing_swipe_leaves_the_header(self):
        """A sideways swipe that drifts up is a swipe, not the header's drag: the header (and its status) stays."""
        page = self.swipe_page()
        page.evaluate(self.SWIPE, [-150, -45, None, 1])
        page.wait_for_function("() => clip === '2026-10-16_003.mp4'")
        self.assertFalse(page.evaluate("() => document.body.classList.contains('hide-head')"))
        page.evaluate(self.SWIPE, [0, -120, None, 1])                      # a drag up still hides it
        self.assertTrue(page.evaluate("() => document.body.classList.contains('hide-head')"))

    def test_no_swipe_while_editing(self):
        """With the editor (or a question) open a swipe does nothing: the moment being typed is not lost."""
        page = self.swipe_page()
        page.click(".mctl [data-act=tag]")
        page.fill("#edTitle", "half typed")
        page.evaluate(self.SWIPE, [-150, 0, None, 1])
        page.wait_for_timeout(150)
        self.assertEqual(page.evaluate("() => clip"), "2026-10-16_002.mp4")
        self.assertEqual(page.input_value("#edTitle"), "half typed")
        page.click("#editor button:has-text('cancel')")
        page.evaluate("() => { ask('a question', ''); }")
        page.evaluate(self.SWIPE, [-150, 0, None, 1])
        page.wait_for_timeout(150)
        self.assertEqual(page.evaluate("() => clip"), "2026-10-16_002.mp4")

    def test_sideways_drags_on_the_video_are_the_pages(self):
        """touch-action keeps vertical scrolling and zoom for the browser and takes sideways drags (no back gesture)."""
        page = self.swipe_page()
        self.assertEqual(page.eval_on_selector(".vwrap", "w => getComputedStyle(w).touchAction"), "pan-y pinch-zoom")

    def test_swipe_measures_the_video_not_its_wrapper(self):
        """In fullscreen the wrapper collapses (the video is in the top layer): the seek-bar zone is the video's."""
        page = self.swipe_page()
        page.evaluate("() => { const w = document.querySelector('.vwrap'); w.style.height = '0px'; w.style.overflow = 'visible'; }")
        page.evaluate(self.SWIPE, [-150, 0, None, 1])
        page.wait_for_function("() => clip === '2026-10-16_003.mp4'")

    def test_hints_follow_the_clip_list(self):
        """The hints follow the list, not only a clip load: a list that shrinks to one clip shows none."""
        page = self.open("2026-10-16-swipe", PHONE)
        page.evaluate("() => loadClip('2026-10-16_001.mp4')")
        self.assertTrue(page.evaluate("() => document.querySelector('.vwrap').classList.contains('has-next')"))
        page.evaluate("() => { S.videos = S.videos.slice(0, 1); renderClips(); }")
        self.assertFalse(page.evaluate("() => document.querySelector('.vwrap').classList.contains('has-next')"))
        dpage = self.open("2026-10-16-swipe")                            # the desktop: none, at either end
        dpage.evaluate("() => loadClip('2026-10-16_002.mp4')")
        self.assertEqual(dpage.evaluate("() => [...document.querySelectorAll('.swipe-hint')].filter(h => getComputedStyle(h).display !== 'none').length"), 0)

    def step_session(self):
        """Three clips with a moment each (m1-m3, at 10, 11 and 12 s), made once."""
        S = "2026-10-16-step"
        if not self.api.load(S)["moments"]:
            for i, c in enumerate(self.SESSIONS[S]):
                self.api.tag(S, c, 10 + i, 12 + i, f"m{i + 1}", [])
        return S

    def test_step_after_a_swipe_goes_on_from_here(self):
        """All clips on, a swipe to a clip, then ▶▶: that clip's next moment, not the session's first; ◀◀: the one
        before here. Across clips the order is the clips list's, not the files' names (ids since 10-10)."""
        S = self.step_session()
        page = self.open(S, PHONE)
        page.click("#mtabs [data-mtab=moments]")
        if not page.eval_on_selector("#allClips", "c => c.checked"):
            page.click("#allClips")
        page.evaluate("() => loadClip('2026-10-16_001.mp4')")
        page.evaluate(self.SWIPE, [-150, 0, None, 1])
        page.wait_for_function("() => clip === '2026-10-16_002.mp4'")
        page.click(".mctl [data-act=next]")
        page.wait_for_function("() => cur && S.moments.find(m => m.id === cur).title === 'm2'")
        page.evaluate("() => loadClip('2026-10-16_003.mp4')")
        page.click(".mctl [data-act=prev]")
        page.wait_for_function("() => cur && S.moments.find(m => m.id === cur).title === 'm2'")
        page.evaluate("() => { S.videos.reverse(); renderMoments(); }")   # the list's order rules, not the names
        self.assertEqual(page.evaluate("() => momentsShown().map(m => m.title)"), ["m3", "m2", "m1"])

    def test_a_late_clip_load_does_not_pull_back(self):
        """▶▶ into the next clip, a swipe on before that clip has loaded: the late load does not bring it back."""
        S = self.step_session()
        page = self.open(S, PHONE)
        page.evaluate("() => { document.getElementById('allClips').checked = true; renderMoments(); loadClip('2026-10-16_001.mp4'); }")
        page.evaluate("""() => { const f = window.fetch;   // 002's series answers 1.5 s late
          window.fetch = (u, o) => String(u).includes('series?video=2026-10-16_002') ? new Promise(r => setTimeout(() => r(f(u, o)), 1500)) : f(u, o); }""")
        page.evaluate("() => { playMoment(S.moments.find(m => m.video === '2026-10-16_002.mp4').id); }")
        page.wait_for_function("() => clip === '2026-10-16_002.mp4'")
        page.evaluate(self.SWIPE, [-150, 0, None, 1])
        page.wait_for_function("() => clip === '2026-10-16_003.mp4'")
        page.wait_for_timeout(300)
        page.evaluate("() => { window.__series = series; }")             # 003's, loaded
        page.wait_for_timeout(2200)
        self.assertEqual(page.evaluate("() => clip"), "2026-10-16_003.mp4")
        self.assertTrue(page.evaluate("() => series === window.__series"))   # 002's late answer did not replace it

    # review round 2 on #34 ----------------------------------------------------------------------------------------

    # a touch on the video at 40 % of its height, through these offsets from the start, then released at the last
    GESTURE = """(pts) => {
      const v = document.getElementById('v'), r = v.getBoundingClientRect(), x = r.left + r.width * 0.7, y = r.top + r.height * 0.4;
      const t = (xx, yy) => new Touch({identifier: 1, target: v, clientX: xx, clientY: yy});
      const fire = (type, [dx, dy]) => v.dispatchEvent(new TouchEvent(type, {bubbles: true, touches: type === 'touchend' ? [] : [t(x + dx, y + dy)], changedTouches: [t(x + dx, y + dy)]}));
      fire('touchstart', [0, 0]);
      for (const p of pts) fire('touchmove', p);
      fire('touchend', pts[pts.length - 1]);
    }"""

    def all_clips_on(self, page):
        page.evaluate("() => { const c = document.getElementById('allClips'); if (!c.checked) c.click(); }")

    def title(self, page):
        return page.evaluate("() => cur && S.moments.find(m => m.id === cur).title")

    def test_step_from_here_counts_a_moment_at_the_spot(self):
        """From here (no moment playing): a moment starting right here is the next one, not one behind; from mid-clip
        ▶▶ goes to the next moment after the time, also in the next clip, and ◀◀ to the one before it."""
        S = "2026-10-16-zero"
        if not self.api.load(S)["moments"]:
            self.api.tag(S, "2026-10-16_001.mp4", 0, 2, "z0", [])
            self.api.tag(S, "2026-10-16_001.mp4", 5, 7, "z5", [])
            self.api.tag(S, "2026-10-16_002.mp4", 2, 4, "z2", [])
        page = self.open(S, PHONE)
        self.all_clips_on(page)
        at = lambda t: page.evaluate(f"() => loadClip('2026-10-16_001.mp4').then(() => {{ v.currentTime = {t}; }})")
        at(0); page.click(".mctl [data-act=next]"); self.assertEqual(self.title(page), "z0")
        at(3); page.click(".mctl [data-act=next]"); self.assertEqual(self.title(page), "z5")
        at(3); page.click(".mctl [data-act=prev]"); self.assertEqual(self.title(page), "z0")
        at(7); page.click(".mctl [data-act=prev]"); self.assertEqual(self.title(page), "z5")
        at(7); page.click(".mctl [data-act=next]")
        page.wait_for_function("() => clip === '2026-10-16_002.mp4'")
        self.assertEqual(self.title(page), "z2")

    def test_quick_steps_across_clips(self):
        """▶▶ ▶▶ fast across a clip boundary (the next clip still loading): two moments on, not one."""
        S = "2026-10-16-quick"
        if not self.api.load(S)["moments"]:
            for i, c in enumerate(self.SESSIONS[S]):
                self.api.tag(S, c, 10 + i, 12 + i, f"q{i + 1}", [])
        page = self.open(S, PHONE)
        self.all_clips_on(page)
        page.evaluate("() => playMoment(S.moments.find(m => m.title === 'q1').id)")
        page.wait_for_function("() => clip === '2026-10-16_001.mp4' && cur")
        page.evaluate("""() => { const f = window.fetch;   // 002's series answers 1 s late
          window.fetch = (u, o) => String(u).includes('series?video=2026-10-16_002') ? new Promise(r => setTimeout(() => r(f(u, o)), 1000)) : f(u, o); }""")
        page.click(".mctl [data-act=next]")
        page.click(".mctl [data-act=next]")
        page.wait_for_timeout(1500)
        self.assertEqual((page.evaluate("() => clip"), self.title(page)), ("2026-10-16_003.mp4", "q3"))

    def test_quick_steps_into_a_clip_with_two_moments(self):
        """▶▶ ▶▶ fast into a clip holding both next moments: the second press plays the later one at once, and the
        first press's load, finishing after, does not play its moment over it."""
        S = "2026-10-16-two"
        if not self.api.load(S)["moments"]:
            self.api.tag(S, "2026-10-16_001.mp4", 10, 12, "w1", [])
            self.api.tag(S, "2026-10-16_002.mp4", 5, 7, "w2", [])
            self.api.tag(S, "2026-10-16_002.mp4", 20, 22, "w3", [])
        page = self.open(S, PHONE)
        self.all_clips_on(page)
        page.evaluate("() => playMoment(S.moments.find(m => m.title === 'w1').id)")
        page.wait_for_function("() => clip === '2026-10-16_001.mp4' && cur")
        page.evaluate("""() => { const f = window.fetch;   // 002's series answers 1 s late
          window.fetch = (u, o) => String(u).includes('series?video=2026-10-16_002') ? new Promise(r => setTimeout(() => r(f(u, o)), 1000)) : f(u, o); }""")
        page.click(".mctl [data-act=next]")
        page.click(".mctl [data-act=next]")
        page.wait_for_timeout(1500)
        self.assertEqual(self.title(page), "w3")
        self.assertGreaterEqual(page.evaluate("() => v.currentTime"), 20)

    def test_a_steep_start_is_still_a_swipe(self):
        """A thumb arc that starts more up than sideways and ends as a swipe changes clip and leaves the header;
        on the video the header's drag goes by the whole drag, decided at the end."""
        page = self.swipe_page()
        page.evaluate(self.GESTURE, [[-10, -20], [-15, -35], [-60, -45], [-150, -50]])
        page.wait_for_function("() => clip === '2026-10-16_003.mp4'")
        self.assertFalse(page.evaluate("() => document.body.classList.contains('hide-head')"))
        page.evaluate(self.GESTURE, [[-5, -40], [-10, -90]])              # up, a little sideways: the header goes
        self.assertTrue(page.evaluate("() => document.body.classList.contains('hide-head')"))
        page.evaluate(self.GESTURE, [[5, 40], [10, 90]])                  # and comes back
        self.assertFalse(page.evaluate("() => document.body.classList.contains('hide-head')"))

    def test_a_diagonal_drag_on_the_video_does_neither(self):
        """Between the two: too steep for a swipe, too flat for the header (|dy| over half |dx|, not over |dx|)."""
        page = self.swipe_page()
        page.evaluate(self.GESTURE, [[-40, -25], [-80, -50]])
        page.wait_for_timeout(150)
        self.assertEqual(page.evaluate("() => clip"), "2026-10-16_002.mp4")
        self.assertFalse(page.evaluate("() => document.body.classList.contains('hide-head')"))

    def test_late_suggestions_stay_with_their_clip(self):
        """A clip's suggestions answering after a swipe on do not land on the next clip."""
        page = self.swipe_page()
        page.wait_for_timeout(300)
        page.evaluate("""() => { const f = window.fetch;   // 002's suggestions answer 1.5 s late
          window.fetch = (u, o) => String(u).includes('events?video=2026-10-16_002') ? new Promise(r => setTimeout(() => r(f(u, o)), 1500)) : f(u, o);
          loadClip('2026-10-16_002.mp4'); }""")
        page.wait_for_timeout(200)
        page.evaluate(self.SWIPE, [-150, 0, None, 1])
        page.wait_for_function("() => clip === '2026-10-16_003.mp4'")
        page.wait_for_timeout(300)
        page.evaluate("() => { window.__sugg = sugg; }")
        page.wait_for_timeout(1800)
        self.assertTrue(page.evaluate("() => sugg === window.__sugg"))

    def test_an_arm_click_does_not_seek_a_clip_chosen_since(self):
        """The logs tab's arm row loads its clip and seeks there; a swipe on before that clip loaded is not
        seeked to the arm's time."""
        page = self.open("2026-10-16-swipe", PHONE)
        page.click("#mtabs [data-mtab=logs]")
        page.evaluate("""() => { loadClip('2026-10-16_001.mp4');
          S.blackbox = ['L.bbl']; S.boots = {}; S.arms_pending = [];
          S.arms = [{bbl: 'L.bbl', index: 1, length: 10, motors_spun: true, complete: true, videos: [{video: '2026-10-16_002.mp4', offset: 30}]}];
          renderLogs();
          const f = window.fetch;   // 002's series answers 1 s late: the click's loadClip waits
          window.fetch = (u, o) => String(u).includes('series?video=2026-10-16_002') ? new Promise(r => setTimeout(() => r(f(u, o)), 1000)) : f(u, o); }""")
        page.click("#logs .arm.has")
        page.wait_for_function("() => clip === '2026-10-16_002.mp4'")
        page.evaluate(self.SWIPE, [-150, 0, None, 1])
        page.wait_for_function("() => clip === '2026-10-16_003.mp4'")
        page.wait_for_timeout(1500)
        self.assertLess(page.evaluate("() => v.currentTime"), 1)

    def test_an_unreadable_segment_is_not_an_arm(self):
        """A log segment without frames (2026-10-16's stub, segment 27 of 61) is not counted as an arm (it was: "61
        arms · 60 with a clip" over 60 rows with a clip); the log's line names it, with the decoder's error on hover."""
        page = self.open("2026-10-16-swipe", PHONE)
        page.click("#mtabs [data-mtab=logs]")
        page.evaluate("""() => { S.blackbox = ['L.bbl']; S.boots = {}; S.arms_pending = [];
          const arm = (i, v) => ({bbl: 'L.bbl', index: i, length: 10, frames: 500, motors_spun: true, complete: true, videos: v ? [{video: v, offset: 3}] : []});
          S.arms = [arm(1, '2026-10-16_001.mp4'), {bbl: 'L.bbl', index: 2, length: 0, frames: 0, error: 'ValueError: read length must be non-negative or -1', videos: []}, arm(3, '2026-10-16_002.mp4')];
          renderLogs(); }""")
        cov = page.text_content("#logs .log .cov")
        self.assertIn("2 arms · 2 with a clip", cov)
        self.assertIn("1 unreadable segment (2)", cov)
        self.assertNotIn("without", cov)
        self.assertEqual(page.locator("#logs .arm").count(), 2)              # rows are arms; the segment is in the line
        self.assertIn("read length", page.get_attribute("#logs .log .cov .seg", "title"))

    def test_a_retimed_clip_says_so(self):
        """#30: a clip re-timed for a mis-stamped frame rate says so in the clips list, with the factor and that its
        sound went; the others say nothing."""
        page = self.open("2026-10-16-swipe", PHONE)
        page.click("#mtabs [data-mtab=clips]")
        page.evaluate("() => { S.videos[1].timescale = 2.2001; renderClips(); }")
        texts = page.locator("#clips .clip").all_inner_texts()
        self.assertIn("re-timed ×2.20", texts[1])
        self.assertIn("no sound", texts[1])
        self.assertNotIn("re-timed", texts[0] + texts[2])

    def test_the_loop_goes_along_with_a_jump(self):
        """Rudi, 2026-12-31: with the loop on, a jump to another moment was thrown back to the looped one's start. The
        loop goes to the moment jumped to, in another clip too; a jump to a spot outside it (the strip, a suggestion)
        ends it, one inside it does not. The button says which."""
        page = self.open("2026-10-16-swipe")
        page.evaluate("""() => {
          let at = 0; Object.defineProperty(v, 'currentTime', {configurable: true, get: () => at, set: t => { at = t; }});   // the clips here do not play
          Object.defineProperty(v, 'duration', {configurable: true, get: () => 100}); v.play = () => Promise.resolve();
          window.tick = t => { if (t !== undefined) at = t; v.dispatchEvent(new Event('timeupdate')); return at; };
          const other = S.videos.find(x => x.file !== clip).file, m = (id, video, start, end) => ({id, video, start, end, title: id, note: '', tags: ['roll']});
          S.moments = [m('a', clip, 10, 14), m('b', clip, 30, 34), m('c', other, 50, 54)]; filter = new Set(); window.__here = clip; renderMoments();
          window.state = () => [loopM, document.getElementById('loopBtn').classList.contains('on')]; }""")
        page.evaluate("() => { playMoment('a'); toggleLoop(); }")
        self.assertEqual(page.evaluate("() => [tick(14.1), state()]"), [10, ["a", True]])          # it loops
        self.assertEqual(page.evaluate("() => { playMoment('b'); return [tick(), state()]; }"), [30, ["b", True]])
        self.assertEqual(page.evaluate("() => tick(34.2)"), 30)                                    # and the new one loops
        strip = "(t) => { strip.onclick({offsetX: t / 100 * strip.clientWidth}); return [Math.round(tick()), state()]; }"
        self.assertEqual(page.evaluate(strip, 32), [32, ["b", True]])                              # inside it
        self.assertEqual(page.evaluate(strip, 70), [70, [None, False]])                            # outside: it ends
        page.evaluate("""() => { playMoment('a'); toggleLoop(); sugg = [{tag: 'flip', title: 'flip', start: 60, end: 61, why: 'test', numbers: {}}];
          suggErr = ''; renderSugg(); document.querySelector('#sugg .m').onclick({target: {dataset: {}}}); }""")
        self.assertEqual(page.evaluate("() => [tick(), state()]"), [59.5, [None, False]])
        page.evaluate("() => { playMoment('a'); toggleLoop(); playMoment('c'); }")                  # in another clip
        page.wait_for_function("() => clip !== window.__here && v.currentTime === 50")
        self.assertEqual(page.evaluate("() => [tick(54.3), state()]"), [50, ["c", True]])
        page.evaluate("() => loadClip(window.__here)")                                              # a clip chosen by itself
        self.assertEqual(page.evaluate("() => state()"), [None, False])
        self.assertEqual(page.evaluate("() => { playMoment('a'); playMoment('b'); return [tick(40), state()]; }"), [40, [None, False]])   # off stays off

    def test_a_moment_hides_the_suggestion_it_is_and_not_its_neighbour(self):
        """Rudi, 2026-12-31: two orbits 0.3 s apart, and saving the second hid the first as well. A moment hides the
        suggestions it covers, or, when it covers none, the nearest one within a second (a moment marked by hand, a
        little off)."""
        page = self.open(self.SUGG)
        left = page.evaluate("""(cases) => cases.map(([ms, es]) => {
          S.moments = ms.map(([start, end, tag], i) => ({id: 'x' + i, video: clip, title: 'x', note: '', tags: [tag], start, end}));
          sugg = es.map(([start, end, tag]) => ({tag, title: tag, start, end, why: 'test', numbers: {}}));
          suggErr = ''; renderSugg(); return window._open.map(e => e.start); })""", [
            [[[25.5, 32.9, "orbit"]], [[19.61, 25.23, "orbit"], [25.53, 32.86, "orbit"]]],      # the real pair
            [[[25.5, 32.9, "orbit"]], [[19.61, 25.53, "orbit"], [25.53, 32.86, "orbit"]]],      # end to start: a rounded edge is no cover
            [[[19.6, 25.2, "orbit"]], [[19.61, 25.23, "orbit"], [25.53, 32.86, "orbit"]]],      # the first one saved
            [[[10, 20, "roll"]], [[11, 11.5, "roll"], [14, 14.5, "roll"], [20.4, 21, "roll"]]],   # one moment over two rolls, a third after it
            [[[12, 13, "roll"]], [[10, 20, "roll"]]],                                             # trimmed to a part of it
            [[[12, 12.5, "roll"]], [[10.6, 11.4, "roll"], [12.8, 13.2, "roll"]]],                 # by hand, a little off: the nearest
            [[[12, 12.5, "roll"]], [[13.6, 14, "roll"]]],                                         # more than a second off
            [[[12, 12.5, "flip"]], [[12, 12.5, "roll"]]],                                         # another tag
            [[[32.7, 34.2, "powerloop"]], [[32.91, 33.73, "flip"]]],                              # Rudi, 2027-01-01: one turn, called a loop by him and a flip by the detector
            [[[32.7, 34.2, "flip"]], [[32.91, 33.73, "powerloop"]]],                              # the other way round
            [[[32.7, 34.2, "powerloop"]], [[34.5, 35.1, "flip"]]],                                # a flip right after the loop is another trick
            [[[10, 30, "poi"]], [[12, 20, "orbit"]]],                                             # an orbit in a longer moment of something else
        ])
        self.assertEqual(left, [[19.61], [19.61], [25.53], [20.4], [], [10.6], [13.6], [12], [], [], [34.5], [12]])

    def test_suggestions_keep_their_clicks_after_the_moments_render(self):
        """Rudi: accept on a suggestion worked at first, then after playing and clicking around did nothing, and a
        suggestion no longer jumped. renderMoments put its click handler on every `.m` in the page, the suggestion rows
        included (same class), so each later render of the moments list took them over: a click "played" a moment
        that is not there. Its handler stays on its own list now."""
        S = "2026-10-16-all"
        if not any(m["title"] == "one" for m in self.api.load(S)["moments"]):
            self.api.tag(S, "2026-10-16_001.mp4", 1, 2, "one", [])
        page = self.open(S, PHONE)
        page.wait_for_function("() => window._open !== undefined")              # the page's own clip load has rendered
        page.evaluate("""() => { sugg = [{tag: 'roll', title: 'right roll', start: 20, end: 22, why: 'test', numbers: {}}, {tag: 'flip', title: 'flip', start: 40, end: 41, why: 'test', numbers: {}}];
          suggErr = ''; renderSugg(); renderMoments(); }""")                     # the moments list renders after the suggestions
        page.click("#mtabs [data-mtab=sugg]")
        page.locator("#sugg [data-acc]").nth(1).click()
        self.assertTrue(page.evaluate("() => !!ed && ed.start === 40 && document.getElementById('editor').classList.contains('open')"))
        page.click("#editor button:has-text('cancel')")
        page.evaluate("() => { renderMoments(); v.pause = () => {}; window.__seek = null; Object.defineProperty(v, 'currentTime', {set(t) { window.__seek = t; }, get() { return 0; }, configurable: true}); v.play = () => Promise.resolve(); }")
        page.locator("#sugg .m .ttl").first.click()
        self.assertEqual(page.evaluate("() => window.__seek"), 19.5)                # a suggestion still jumps (half a second before it)

    def test_flash_restores_what_is_there_now(self):
        """A status written between two flashes (the reload clearing "decoding…") is what comes back, not the text
        before the first flash; and a flash after the last one ran out starts afresh."""
        page = self.open("2026-10-16-swipe", PHONE)
        st = "document.getElementById('status').textContent"
        page.evaluate(f"() => {{ {st} = 'decoding'; flash('a'); {st} = ''; flash('b'); }}")
        page.wait_for_timeout(1700)
        self.assertEqual(page.evaluate(f"() => {st}"), "")
        page.evaluate(f"() => {{ {st} = 'x'; flash('c'); }}")
        page.wait_for_timeout(1700)
        page.evaluate(f"() => {{ {st} = 'y'; flash('d'); }}")
        page.wait_for_timeout(1700)
        self.assertEqual(page.evaluate(f"() => {st}"), "y")

    def test_a_late_refresh_does_not_land_on_the_next_clip(self):
        """refreshSession's series and suggestions are for the clip it started on: a swipe meanwhile keeps the new
        clip's (the last refresh after decoding, with 001's series late)."""
        page = self.swipe_page()
        page.evaluate("() => loadClip('2026-10-16_001.mp4')")
        page.wait_for_timeout(300)
        page.evaluate("""() => { const f = window.fetch;
          window.fetch = async (u, o) => {
            const s = String(u);
            if (s.endsWith('/api/session/2026-10-16-swipe')) {      // nothing pending: the refresh goes on to the series
              const j = await (await f(u, o)).json(); j.probe_pending = false; j.arms_pending = [];
              return new Response(JSON.stringify(j));
            }
            if (s.includes('series?video=2026-10-16_001') || s.includes('events?video=2026-10-16_001'))
              return new Promise(r => setTimeout(() => r(f(u, o)), 1500));
            return f(u, o);
          }; refreshSession(); }""")
        page.wait_for_timeout(200)
        page.evaluate(self.SWIPE, [-150, 0, None, 1])
        page.wait_for_function("() => clip === '2026-10-16_002.mp4'")
        page.wait_for_timeout(300)
        page.evaluate("() => { window.__series = series; window.__sugg = sugg; }")
        page.wait_for_timeout(2500)
        self.assertTrue(page.evaluate("() => series === window.__series && sugg === window.__sugg"))

    def test_pull_to_refresh_only_from_the_header(self):
        """Rudi: pull to refresh from the header only; a long pull inside a pane does nothing."""
        page = self.open("2026-10-16-all", PHONE)
        page.click("#mtabs [data-mtab=moments]")
        shown = page.evaluate("""() => {
          const el = document.getElementById('moments'), r = el.getBoundingClientRect(), x = 200, y = r.top + 10;
          const t = yy => new Touch({identifier: 1, target: el, clientX: x, clientY: yy});
          const fire = (type, yy) => el.dispatchEvent(new TouchEvent(type, {bubbles: true, touches: type === 'touchend' ? [] : [t(yy)], changedTouches: [t(yy)]}));
          fire('touchstart', y);
          for (let d = 10; d <= 260; d += 10) fire('touchmove', y + d);
          const on = document.getElementById('ptr').classList.contains('on');
          fire('touchcancel', y + 260);
          return on;
        }""")
        self.assertFalse(shown)

    def test_all_clips_off_is_remembered_too(self):
        S = "2026-10-16-all"
        page = self.open(S, PHONE)
        page.click("#mtabs [data-mtab=moments]")
        if not page.eval_on_selector("#allClips", "c => c.checked"):
            page.click("#allClips")
        page.click("#allClips")                                           # off
        page.reload()
        page.wait_for_function("() => typeof S !== 'undefined' && S && S.session")
        self.assertFalse(page.eval_on_selector("#allClips", "c => c.checked"))

    def test_the_moments_heading_does_not_fold_on_the_phone(self):
        page = self.open("2026-10-16-all", PHONE)
        page.click("#mtabs [data-mtab=moments]")
        page.click("#paneMoments h2", position={"x": 20, "y": 8})
        self.assertFalse(page.eval_on_selector("#paneMoments", "p => p.classList.contains('closed')"))

    # ---- the readout under the timeline ------------------------------------------------------------------------------

    READOUT = """() => {
      series = [{offset: 0, arm: 14, step: 0.1, length: 300, rows: Array(3000).fill([100, 179, 3.62, -1234])}];
      loopM = 'm1'; readout();
      const r = document.getElementById('readout'), spans = [...r.children];
      const box = r.getBoundingClientRect();
      return {tops: new Set(spans.map(s => Math.round(s.getBoundingClientRect().top))).size, height: box.height,
              right: box.right, text: r.innerText, page: document.documentElement.scrollWidth};
    }"""

    def test_the_readout_holds_still(self):
        """Rudi: each value in a box as wide as its largest, so the labels don't shift as the numbers grow and shrink
        (9 to -1234 deg/s, 1 to 3 digits of tilt). On the phone the widest of them all still fits the line."""
        for size in (PHONE, DESKTOP):
            page = self.open("2026-10-16-swipe", size)
            at = """(row) => { series = [{offset: 0, arm: 14, step: 0.1, length: 300, rows: Array(3000).fill(row)}]; readout();
              const r = document.getElementById('readout');
              return {lefts: [...r.querySelectorAll('span')].map(s => Math.round(s.getBoundingClientRect().left)), over: r.scrollWidth - r.clientWidth}; }"""
            small, big = page.evaluate(at, [5, 3, 4.2, 9]), page.evaluate(at, [100, 179, 3.62, -1234])
            self.assertEqual(small["lefts"], big["lefts"], size)
            self.assertLessEqual(big["over"], 0, size)                          # the widest values: nothing cut off

    def test_a_label_sits_against_its_own_value(self):
        """Rudi (phone screenshot): with the values right-aligned in their boxes, a short value sat at the far end of
        its box and its label read as the previous value's ("30.1s thr", "0% tilt"). Each label is followed directly
        by its value: the gap between a label and its value is a space's width, whatever the value."""
        page = self.open("2026-10-16-swipe", PHONE)
        gaps = page.evaluate("""() => { series = [{offset: 0, arm: 14, step: 0.1, length: 300, rows: Array(3000).fill([0, 5, 4.2, 9])}]; readout();
          const r = document.getElementById('readout'), out = [];
          for (const b of r.querySelectorAll('b.n')) {
            const range = document.createRange(); range.selectNodeContents(b); const text = range.getBoundingClientRect();
            const prev = b.previousSibling;                                 // the label text, or another value
            if (prev && prev.nodeType === 3 && prev.textContent.trim()) {
              const lr = document.createRange(); lr.selectNodeContents(prev); out.push([prev.textContent.trim(), Math.round(text.left - lr.getBoundingClientRect().right)]);
            }
          }
          return [out, r.textContent]; }""")                               # in one go: the test clip's error may overwrite it
        gaps, text = gaps
        self.assertTrue(gaps, gaps)
        for label, gap in gaps:
            self.assertLessEqual(gap, 6, (label, gaps))
        self.assertIn("gyro", text)

    def test_the_readout_stays_one_line_on_the_phone(self):
        """Rudi: under the timeline on the phone the readout broke into two lines with some values and back to one,
        jumping. On the phone it is one line whatever the values (the widest: a 4-digit gyro, a 3-digit tilt, looping),
        clipped at the end if it ever has to be, and the page never gets wider than the screen."""
        page = self.open("2026-10-16-swipe", PHONE)
        r = page.evaluate(self.READOUT)
        self.assertEqual(r["tops"], 1, r)
        self.assertLessEqual(r["height"], 20, r)
        self.assertLessEqual(r["page"], 412, r)
        for want in ("arm", "14", "thr", "tilt", "3.62V", "gyro", "-1234°/s"):  # the short labels, every value in view
            self.assertIn(want, r["text"])
        d = self.open("2026-10-16-swipe").evaluate(self.READOUT)             # the desktop keeps its words
        self.assertIn("throttle", d["text"])
        # a message in that row (the clip cannot play, its file is missing) is read, not glanced at: it still wraps
        page.evaluate("() => v.dispatchEvent(new Event('error'))")           # the test clip's own error may have come and gone
        self.assertIn("cannot play this clip", page.text_content("#readout"))
        m = page.evaluate("() => { const r = document.getElementById('readout'); return [r.scrollWidth, r.clientWidth, r.getBoundingClientRect().height]; }")
        self.assertLessEqual(m[0], m[1] + 1, m)                               # nothing cut off
        self.assertGreater(m[2], 20, m)                                       # on more than one line

    # ---- virtual sticks ------------------------------------------------------------------------------------------

    def test_virtual_sticks(self):
        """The sticks over the picture, Mode 2, from what /sticks gives (every axis + = right or up): full throttle
        and full left yaw put the left stick in its top left corner, full right roll and centred pitch the right one
        on its right edge, both inside the picture's lower part. Nothing between arms; `s` hides them and the
        choice survives a reload. (These clips do not play: the video's size and time are stood in for.)"""
        page = self.open("2026-10-13-phone")
        draw = """t => {
          Object.defineProperty(v, 'videoWidth', {get: () => 1280, configurable: true});
          Object.defineProperty(v, 'videoHeight', {get: () => 720, configurable: true});
          Object.defineProperty(v, 'currentTime', {get: () => t, set: () => {}, configurable: true});
          v.style.height = '450px';                                  // an element without a clip is 150 px high
          const n = 200, arr = x => Array(n).fill(x);
          sticks = [{offset: 3, arm: 1, length: 3.98, step: 0.02, throttle: arr(100), yaw: arr(-100), pitch: arr(0), roll: arr(100)}];
          const r = drawSticks(), px = (x, y) => [...document.getElementById('sticks').getContext('2d').getImageData(x, y, 1, 1).data];
          return {drawn: r, pixels: r.map(b => px(Math.round(b.dot[0]), Math.round(b.dot[1]))), w: sk.width, h: sk.height};
        }"""
        r = page.evaluate(draw, 5.0)
        (left, right), (w, h) = r["drawn"], (r["w"], r["h"])
        self.assertAlmostEqual(left["dot"][0], left["box"][0])                          # yaw full left
        self.assertAlmostEqual(left["dot"][1], left["box"][1])                          # throttle full: the top
        self.assertAlmostEqual(right["dot"][0], right["box"][0] + right["box"][2])      # roll full right
        self.assertAlmostEqual(right["dot"][1], right["box"][1] + right["box"][2] / 2)  # pitch centred
        self.assertLess(left["box"][0] + left["box"][2], right["box"][0])               # side by side, apart
        for b in (left, right):
            self.assertGreater(b["box"][1], h / 2)                                     # the lower half
            self.assertLess(b["box"][1] + b["box"][2], h)
        self.assertTrue(all(p[3] == 255 and p[0] > 200 for p in r["pixels"]), r["pixels"])   # the dots are drawn
        self.assertEqual(page.evaluate(draw, 1.0)["drawn"], [])                         # before the arm: nothing
        page.keyboard.press("s")
        r = page.evaluate(draw, 5.0)
        self.assertEqual(r["drawn"], [])
        page.reload()
        page.wait_for_function("() => typeof S !== 'undefined' && S && S.session")
        self.assertEqual(page.evaluate(draw, 5.0)["drawn"], [])                         # still off after a reload
        page.keyboard.press("s")
        self.assertEqual(len(page.evaluate(draw, 5.0)["drawn"]), 2)

    # ---- editing sessions ----------------------------------------------------------------------------------------

    # ---- sharing a moment (#57) ----------------------------------------------------------------------------------

    def shares(self, session=None):
        q = f"?session={session}" if session else "?all=1"
        return json.loads(urllib.request.urlopen(f"{self.url}/api/shares{q}").read())["shares"]

    def take_down(self, session):
        """A cleanup: the shares of `session` that are still up, so a test that failed halfway leaves the next one none."""
        for r in self.shares(session):
            urllib.request.urlopen(urllib.request.Request(f"{self.url}/api/share/{r['token']}", method="DELETE")).read()

    def test_share_a_moment(self):
        """The ⤴ on a moment opens the panel filled in (the moment plus 2 s each side, its title, the sticks on
        since a match covers it), frames across the window to pick the preview image, a preview of the bundle in a
        frame, then publish: the moment carries the mark, the panel the link, the server the bundle with the
        chosen poster and the preview taken as it was. Take down: the link row goes, the mark too."""
        page = self.open(self.SHARE)
        page.click("#moments .m[data-id=m01] [data-share]")
        page.wait_for_selector("#sharebox.open")
        self.assertEqual([page.input_value("#shFrom"), page.input_value("#shTo"), page.input_value("#shText")], ["0:01.0", "0:06.0", "half roll"])
        self.assertTrue(page.is_checked("#shSticks") and page.is_enabled("#shSticks"))
        self.assertFalse(page.is_checked("#shAudio"))
        self.assertEqual(page.input_value("#shExpires"), "30d")
        self.assertEqual(page.eval_on_selector_all("#shThumbs img", "els => els.map(e => e.dataset.t)"), ["1", "2.25", "3.5", "4.75", "6"])
        self.assertEqual(page.eval_on_selector_all("#shThumbs .chip.on", "els => els.map(e => e.textContent)"), ["none"])
        page.click('#shThumbs img[data-t="3.5"]')
        self.assertEqual(page.eval_on_selector_all("#shThumbs img.on", "els => els.map(e => e.dataset.t)"), ["3.5"])
        page.evaluate("() => { Object.defineProperty(v, 'currentTime', {get: () => 4.1, set: () => {}, configurable: true}); }")
        page.click("#shThisFrame")                                                         # the playhead's frame joins the strip, picked
        self.assertEqual(page.eval_on_selector_all("#shThumbs img", "els => els.map(e => e.dataset.t)"), ["1", "2.25", "3.5", "4.1", "4.75", "6"])
        self.assertEqual(page.eval_on_selector_all("#shThumbs img.on", "els => els.map(e => e.dataset.t)"), ["4.1"])
        page.click("#shPreview")
        page.wait_for_selector("#shOut iframe", timeout=60000)
        src = page.get_attribute("#shOut iframe", "src")
        self.assertRegex(src, r"^/share-preview/[a-z0-9]+/$")
        pid = src.split("/")[2]
        self.assertTrue((self.root / "cache" / "share-preview" / pid / "poster.jpg").exists())
        frame = page.frame_locator("#shOut iframe")
        frame.locator("#v").wait_for(timeout=20000)                                        # the viewer itself, from the server's cache
        self.assertEqual(self.shares(self.SHARE), [])                                      # nothing published yet
        page.click("#shPublish")
        page.wait_for_selector("#shState [data-down]", timeout=60000)
        rows = self.shares(self.SHARE)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["moment"], rows[0]["start"], rows[0]["end"], rows[0]["text"], rows[0]["state"]), ("m01", 1.0, 6.0, "half roll", "active"))
        tok = rows[0]["token"]
        self.assertEqual(sorted(p.name for p in (self.root / "shares" / tok).iterdir()), ["clip.mp4", "index.html", "poster.jpg"])
        self.assertFalse((self.root / "cache" / "share-preview" / pid).exists())            # taken as it was, not cut again
        self.assertEqual(page.get_attribute("#shState a.btn", "href"), f"https://share.example/{tok}/")
        self.assertIn("up until " + page.evaluate("x => new Date(x).toLocaleDateString()", rows[0]["expires_at"]), page.inner_text("#shState"))   # the reader's day (#59 review)
        self.assertIsNotNone(page.query_selector("#moments .m[data-id=m01] .shared"))
        self.assertIsNone(page.query_selector("#moments .m[data-id=m02] .shared"))
        self.assertEqual(page.evaluate("() => $('#shOut').innerHTML"), "")                 # the preview frame is gone with the publish
        # with a share up the panel edits it (Rudi, 2026-10-22): `update` keeps the link, `new link` makes another
        self.assertEqual((page.text_content("#shPublish"), page.input_value("#shExpires")), ("update", ""))
        self.assertTrue(page.is_visible("#shNew"))
        page.fill("#shText", "half roll, edited")
        page.click("#shPublish")
        page.wait_for_function("() => $('#status').textContent === 'updated'", timeout=60000)
        rows = self.shares(self.SHARE)
        self.assertEqual([(r["token"], r["text"], r["poster"]) for r in rows], [(tok, "half roll, edited", 4.1)])
        self.assertIn(">half roll, edited<", (self.root / "shares" / tok / "index.html").read_text())
        page.click("#moments .m[data-id=m01] [data-share]")                                 # opened again: prefilled from the share
        page.wait_for_function("() => $('#shText').value === 'half roll, edited'")
        self.assertEqual(page.eval_on_selector_all("#shThumbs img.on", "els => els.map(e => e.dataset.t)"), ["4.1"])
        self.assertTrue(page.is_checked("#shSticks"))
        self.assertFalse(page.is_checked("#shAudio"))
        page.click("#shNew")
        page.wait_for_function("() => document.querySelectorAll('#shState [data-down]').length === 2", timeout=60000)
        self.assertEqual(len(self.shares(self.SHARE)), 2)
        for _ in range(2):
            page.once("dialog", lambda d: d.accept())
            n = page.evaluate("() => document.querySelectorAll('#shState [data-down]').length")
            page.click("#shState [data-down]")
            page.wait_for_function("(n) => document.querySelectorAll('#shState [data-down]').length < n", arg=n, timeout=20000)
        self.assertEqual(self.shares(self.SHARE), [])
        self.assertFalse((self.root / "shares" / tok).exists())
        self.assertIsNone(page.query_selector("#moments .m[data-id=m01] .shared"))
        self.assertEqual((page.text_content("#shPublish"), page.input_value("#shExpires")), ("publish", "30d"))   # nothing up: a new one again

    def test_moment_buttons_under_the_thumbnail(self):
        """Four buttons beside the title squeezed it into a four-line column (Rudi's screenshot, 2026-10-22), and
        two by two under the thumbnail read badly on the desktop: on both layouts the thumbnail takes about a
        third of the card with the four buttons in one row under it, and the title has the rest; the phone's row
        is no taller than the two-by-two made it."""
        rect = """() => { const m = document.querySelector('#moments .m'), r = s => m.querySelector(s).getBoundingClientRect();
          const bs = [...m.querySelectorAll('.act button')].map(b => b.getBoundingClientRect());
          return {row: m.getBoundingClientRect().width, height: m.getBoundingClientRect().height, img: r('img'), act: r('.act'), ttl: r('.ttl'),
                  buttons: bs.length, rows: new Set(bs.map(b => Math.round(b.top))).size, bw: Math.min(...bs.map(b => b.width))}; }"""
        for size, min_button in ((PHONE, 28), (DESKTOP, 24)):
            page = self.open(self.SHARE, size)
            if size is PHONE:
                page.click("#mtabs [data-mtab=moments]")
            page.wait_for_selector("#moments .m .act button")
            r = page.evaluate(rect)
            with self.subTest(size=size["viewport"]["width"]):
                self.assertEqual((r["buttons"], r["rows"]), (4, 1))                          # one row of four
                self.assertGreaterEqual(r["act"]["top"], r["img"]["bottom"] - 1)             # under the thumbnail
                self.assertLessEqual(r["act"]["right"], r["ttl"]["left"])                    # in the thumbnail's column
                self.assertGreater(r["ttl"]["left"], r["img"]["right"])                       # the words beside, not under
                self.assertGreaterEqual(r["img"]["width"], 100)                              # a thumbnail worth looking at
                self.assertLessEqual(r["img"]["width"], 0.45 * r["row"])                     # about a third: the words keep most of the card
                self.assertGreaterEqual(r["ttl"]["width"], 0.55 * r["row"])
                self.assertGreaterEqual(r["bw"], min_button)
                self.assertLessEqual(r["height"], 130)

    def test_suggestion_rows_line_up(self):
        """A suggestion has no thumbnail: its diamond had the thumbnail's column (a gap on the left) and the accept
        button sat in the stretching column, so its distance to the title changed with the title's length (Rudi's
        screenshot, 2026-10-22). Now: a narrow diamond column, the words left, the button at the right edge, the
        same on every row and at both sizes."""
        rect = """() => [...document.querySelectorAll('#sugg .m')].map(m => { const R = m.getBoundingClientRect(), r = s => m.querySelector(s).getBoundingClientRect();
          return {left: R.left, right: R.right, dia: r('.dia'), ttl: r('.ttl'), t: r('.t'), act: r('.act'), why: r('.why')}; })"""
        for size in (DESKTOP, PHONE):
            page = self.open(self.SUGG, size)
            if size is PHONE:
                page.click("#mtabs [data-mtab=sugg]")
            page.wait_for_function("() => document.querySelectorAll('#sugg .m').length >= 2", timeout=20000)
            rows = page.evaluate(rect)
            with self.subTest(size=size["viewport"]["width"]):
                for r in rows:
                    self.assertLessEqual(r["ttl"]["left"] - r["left"], 40)                      # no thumbnail-sized gap before the words
                    self.assertLess(r["dia"]["right"], r["ttl"]["left"])                        # the diamond before the title
                    self.assertAlmostEqual(r["t"]["left"], r["ttl"]["left"], delta=1)           # the time under the title, same edge
                    self.assertGreater(r["act"]["left"], r["ttl"]["right"] - 1)                 # the button after the words
                    self.assertLessEqual(r["right"] - r["act"]["right"], 20)                    # pinned at the right edge
                    self.assertGreaterEqual(r["why"]["top"], r["act"]["bottom"] - 1)            # the why under it all
                    self.assertAlmostEqual(r["why"]["left"], r["ttl"]["left"], delta=1)
                self.assertEqual(len({round(r["act"]["left"]) for r in rows}), 1)               # the button in the same place on every row

    WINDOW = "() => [$('#shFrom').value, $('#shTo').value, [...document.querySelectorAll('#sharebox [data-pad].on')].map(e => e.dataset.pad).join()]"

    def test_share_window_in_one_tap(self):
        """A long moment opens as it was marked, a short one with 2 s each side, and a tap on the other choice sets that
        one; the choice the window has is lit, and none when a typed time makes it neither's. A share that is up opens
        with its own."""
        page = self.open(self.LONG)
        page.click("#moments .m[data-id=m02] [data-share]")
        page.wait_for_selector("#sharebox.open")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:00.0", "0:11.0", "2"])              # inside the clip
        self.assertEqual(page.eval_on_selector_all("#sharebox [data-pad]", "els => els.map(e => [e.dataset.pad, e.textContent])"),
                         [["0", "as marked"], ["2", "±2 s"]])                                 # each says what it does
        page.click("#moments .m[data-id=m01] [data-share]")
        page.wait_for_function("() => $('#shId').textContent === 'm01'")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:02.25", "0:12.75", "0"])            # to the hundredth it was marked at
        page.click("#shThumbs img >> nth=1")
        self.assertIsNotNone(page.evaluate("() => SH.poster"))
        page.click("#sharebox [data-pad='2']")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:00.25", "0:14.75", "2"])
        self.assertEqual(page.eval_on_selector_all("#shThumbs img", "els => [els[0].dataset.t, els[4].dataset.t]"), ["0.25", "14.75"])   # the frames follow
        self.assertIsNone(page.evaluate("() => SH.poster"))                                   # and the picked one is let go, as when a time is typed
        page.fill("#shFrom", "0:04.0")
        page.press("#shFrom", "Tab")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:04.0", "0:14.75", ""])
        page.click("#shPublish")
        page.wait_for_selector("#shState [data-down]", timeout=60000)
        self.assertEqual([(r["start"], r["end"]) for r in self.shares(self.LONG)], [(4.0, 14.75)])
        page.click("#moments .m[data-id=m01] [data-share]")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:04.0", "0:14.75", ""])              # its own window, not the default
        page.click("#sharebox [data-pad='0']")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:02.25", "0:12.75", "0"])
        page.click("#shPublish")
        page.wait_for_function("() => $('#status').textContent === 'updated'", timeout=60000)
        self.assertEqual([(r["start"], r["end"]) for r in self.shares(self.LONG)], [(2.25, 12.75)])
        page.once("dialog", lambda d: d.accept())
        page.click("#shState [data-down]")
        page.wait_for_function("() => !document.querySelector('#shState [data-down]')", timeout=20000)

    def test_share_window_follows_its_moment_when_edited(self):
        """A moment edited while its share panel is open: the window stays what it was and is no longer lit as the
        moment's, and a tap gives the moment as it is now; a picked preview image stays, the window being the same.
        Another moment's edit changes nothing in the panel."""
        a, b = (self.api.tag(self.LONG, "2026-10-08_001.mp4", start, end, title, [])["id"]
                for start, end, title in ((3.0, 14.0, "edited"), (5.0, 6.0, "another")))
        for mid in (a, b):
            self.addCleanup(self.api.untag, self.LONG, mid)
        page = self.open(self.LONG)

        def edit(mid, start, end):
            page.click(f"#moments .m[data-id={mid}] [data-edit]")
            page.fill("#edIn", start)
            page.fill("#edOut", end)
            page.click("#editor button.primary")
            page.wait_for_function("() => !$('#editor').classList.contains('open')")
        edit(b, "0:05.0", "0:06.5")                                                          # no panel open: a save has none to tell (a script error fails the test)
        page.click(f"#moments .m[data-id={a}] [data-share]")
        page.wait_for_selector("#sharebox.open")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:03.0", "0:14.0", "0"])
        edit(b, "0:05.0", "0:07.0")
        page.click("#sharebox [data-pad='2']")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:01.0", "0:16.0", "2"])              # its own moment's, inside the clip
        page.click("#sharebox [data-pad='0']")
        page.click("#shThumbs img >> nth=1")
        picked = page.evaluate("() => SH.poster")
        self.assertIsNotNone(picked)
        edit(a, "0:04.5", "0:15.5")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:03.0", "0:14.0", ""])               # what it was, which is not the moment any more
        self.assertEqual(page.evaluate("() => SH.poster"), picked)
        page.click("#sharebox [data-pad='0']")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:04.5", "0:15.5", "0"])
        page.click("#sharebox [data-pad='2']")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:02.5", "0:16.0", "2"])

    def test_share_window_lit_by_the_time_not_its_text(self):
        """The choice the window has is lit however its time was written. `now` is a time of its own: neither is
        lit, and a picked preview image is let go."""
        mid = self.api.tag(self.LONG, "2026-10-08_001.mp4", 3.5, 14.0, "typed", [])["id"]
        self.addCleanup(self.api.untag, self.LONG, mid)
        page = self.open(self.LONG)
        page.click(f"#moments .m[data-id={mid}] [data-share]")
        page.wait_for_selector("#sharebox.open")
        page.click("#sharebox [data-pad='2']")
        page.fill("#shFrom", "1.5")
        page.press("#shFrom", "Tab")
        self.assertEqual(page.evaluate(self.WINDOW), ["1.5", "0:16.0", "2"])
        page.click("#shThumbs img >> nth=1")
        self.assertIsNotNone(page.evaluate("() => SH.poster"))
        page.evaluate("() => { Object.defineProperty(v, 'currentTime', {get: () => 4.1, set: () => {}, configurable: true}); }")
        page.click("#sharebox button[onclick=\"shNow('from')\"]")
        self.assertEqual(page.evaluate(self.WINDOW), ["0:04.1", "0:16.0", ""])
        self.assertIsNone(page.evaluate("() => SH.poster"))

    def test_share_window_tap_that_changes_nothing_keeps_the_image(self):
        """A tap on the choice the window already has changes nothing, so a picked preview image stays; also when
        the same time was written another way. A tap that changes the window lets go of it."""
        mid = self.api.tag(self.LONG, "2026-10-08_001.mp4", 3.5, 14.0, "kept", [])["id"]
        self.addCleanup(self.api.untag, self.LONG, mid)
        page = self.open(self.LONG)
        page.click(f"#moments .m[data-id={mid}] [data-share]")
        page.wait_for_selector("#sharebox.open")
        state = "() => [$('#shFrom').value, $('#shTo').value, SH.poster, [...document.querySelectorAll('#shThumbs img.on')].map(e => +e.dataset.t)]"
        page.click("#shThumbs img >> nth=1")
        picked = page.evaluate("() => SH.poster")
        self.assertIsNotNone(picked)
        page.click("#sharebox [data-pad='0']")                                                # the one that is lit
        self.assertEqual(page.evaluate(state), ["0:03.5", "0:14.0", picked, [picked]])
        page.fill("#shFrom", "3.5")                                                           # typing lets go of the image, as it did
        page.press("#shFrom", "Tab")
        self.assertIsNone(page.evaluate("() => SH.poster"))
        page.click("#shThumbs img >> nth=1")
        page.click("#sharebox [data-pad='0']")                                                # lit, by the time: the text is put right, the image stays
        self.assertEqual(page.evaluate(state), ["0:03.5", "0:14.0", picked, [picked]])
        page.click("#sharebox [data-pad='2']")                                                # another window: its frames are others
        self.assertEqual(page.evaluate(state), ["0:01.5", "0:16.0", None, []])

    def test_share_panel_goes_with_its_moment(self):
        """A moment deleted while its share panel is open takes the panel with it: the next moment can get the same
        id, and the panel would publish that one under the old title. Deleting another moment leaves the panel alone."""
        mine, other = (self.api.tag(self.LONG, "2026-10-08_001.mp4", start, end, title, [])["id"]
                       for start, end, title in ((3.0, 14.0, "goes"), (5.0, 6.0, "another")))
        for mid in (mine, other):
            self.addCleanup(self.api.untag, self.LONG, mid)
        page = self.open(self.LONG)
        page.click(f"#moments .m[data-id={mine}] [data-share]")
        page.wait_for_selector("#sharebox.open")

        def delete(mid):
            page.once("dialog", lambda d: d.accept())
            page.click(f"#moments .m[data-id={mid}] [data-del]")
            page.wait_for_function("id => !S.moments.some(m => m.id === id)", arg=mid)
        delete(other)
        self.assertEqual(page.evaluate("() => [SH && SH.moment, $('#sharebox').classList.contains('open')]"), [mine, True])
        delete(mine)
        self.assertEqual(page.evaluate("() => [SH, $('#sharebox').classList.contains('open')]"), [None, False])
        page.evaluate("() => { openEditor({video: clip, start: 7, end: 8, title: '', tags: []}); $('#edTitle').value = 'the next one'; }")
        page.click("#editor button.primary")
        page.wait_for_function("() => !$('#editor').classList.contains('open')")
        self.assertEqual(page.evaluate("() => S.moments.find(m => m.title === 'the next one').id"), mine)   # the id, taken again
        self.assertEqual(page.evaluate("() => [SH, $('#sharebox').classList.contains('open')]"), [None, False])

    def test_share_panel_stays_shut_for_a_moment_deleted_while_its_clip_loads(self):
        """⤴ on a moment of another clip loads that clip first, and the panel opens after it. A moment deleted in
        that wait gets no panel: it would be one for a moment that is gone, there for the next to take its id."""
        S = "2026-10-16-two"
        stays = self.api.tag(S, "2026-10-16_001.mp4", 1.0, 2.0, "stays", [])["id"]             # the session keeps a moment: it is this one's id that is looked for
        mid = self.api.tag(S, "2026-10-16_002.mp4", 3.0, 4.0, "gone meanwhile", [])["id"]
        for m in (mid, stays):
            self.addCleanup(self.api.untag, S, m)
        page = self.open(S)
        page.evaluate("() => loadClip('2026-10-16_001.mp4')")
        held = []
        page.route("**/series?**", lambda route: held.append(route))
        page.evaluate("id => { window._opening = openShare(id).then(() => 'ended'); }", mid)
        for _ in range(100):
            if held:
                break
            page.wait_for_timeout(50)
        self.assertEqual(len(held), 1)                                                       # the other clip is on its way, the panel waits for it
        page.once("dialog", lambda d: d.accept())
        page.evaluate("id => delMoment(id)", mid)
        held[0].continue_()
        page.unroute("**/series?**")
        self.assertEqual(page.evaluate("() => window._opening"), "ended")
        self.assertEqual(page.evaluate("() => [clip, SH, $('#sharebox').classList.contains('open')]"), ["2026-10-16_002.mp4", None, False])

    def test_share_window_rule_is_the_servers(self):
        """The page holds a copy of share.default_pad: the same answer for every length, around the threshold too."""
        from acroscope import share
        page = self.open(self.LONG)
        spans = [(a / 100, (a + n) / 100) for a in range(0, 3000, 70) for n in (0, 100, 998, 999, 1000, 1001, 4000)]
        self.assertEqual(page.evaluate("s => s.map(([start, end]) => shPad({start, end}))", spans), [share.default_pad(*s) for s in spans])

    def test_share_window_choices_under_a_thumb(self):
        """Both choices are in reach at the phone's size, upright and on its side, and nothing spills."""
        for size in (PHONE, LANDSCAPE, DESKTOP):
            with self.subTest(size=size["viewport"]):
                page = self.open(self.LONG, size)
                page.click("#moments .m[data-id=m01] .ttl")                                   # on its side a moment's buttons come with it
                page.click("#moments .m[data-id=m01] [data-share]")
                page.wait_for_selector("#sharebox.open")
                b = page.evaluate("""() => { const f = $('#sharebox'), F = f.getBoundingClientRect();
                  return {w: [f.scrollWidth, f.clientWidth], chips: [...f.querySelectorAll('[data-pad]')].map(e => { const r = e.getBoundingClientRect();
                    return {height: r.height, inside: r.left >= F.left && r.right <= F.right, hit: e.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2))}; })}; }""")
                self.assertEqual(len(b["chips"]), 2, b)
                self.assertLessEqual(b["w"][0], b["w"][1], b)
                self.assertTrue(all(c["inside"] and c["hit"] and (size is DESKTOP or c["height"] >= 28) for c in b["chips"]), b)
                (page.click if size is DESKTOP else page.tap)("#sharebox [data-pad='2']")
                self.assertEqual(page.evaluate(self.WINDOW), ["0:00.25", "0:14.75", "2"])

    def test_share_panel_from_a_link_and_back(self):
        """The shares tab links a moment as the player's own links do, plus &share=1: the moment plays and its
        share panel opens. The panel links back to the tab."""
        ctx = self.browser.new_context(**DESKTOP)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.goto(f"{self.url}/?session={self.SHARE}&clip=2026-10-04_001&m=m01&share=1")
        page.wait_for_selector("#sharebox.open")
        self.assertEqual((page.text_content("#shId"), page.text_content("#shTitle"), page.evaluate("() => cur")), ("m01", "half roll", "m01"))
        self.assertEqual(page.get_attribute("#shAllLink", "href"), "/config#shares")
        page.goto(f"{self.url}/?session={self.SHARE}&clip=2026-10-04_001&m=m01")          # without it: the moment alone
        page.wait_for_function("() => cur === 'm01'")
        self.assertIsNone(page.query_selector("#sharebox.open"))

    def test_share_requests_one_at_a_time_and_what_comes_back_late(self):
        """#59 review: a second publish while the first ran put up a second share; an answer that was not JSON (a
        proxy's 502) left "publishing…" for good; an answer for a panel closed meanwhile threw and orphaned its
        preview. Now: the buttons wait, an error is said and the buttons come back, and a late preview for a
        closed panel is dropped."""
        self.addCleanup(self.take_down, self.SHARE)                                           # also when this fails halfway; after the page is closed
        page = self.open(self.SHARE)
        page.click("#moments .m[data-id=m01] [data-share]")
        page.wait_for_selector("#sharebox.open")
        page.evaluate("() => { shPublish(); shPublish(); }")                                 # two clicks in a row
        self.assertTrue(page.is_disabled("#shPublish") and page.is_disabled("#shPreview") and page.is_disabled("#shNew"))
        page.wait_for_selector("#shState [data-down]", timeout=60000)
        page.wait_for_function("() => !$('#shPublish').disabled")
        self.assertEqual(len(self.shares(self.SHARE)), 1)                                     # one share, not two
        # a proxy's 502 on the way to the server
        page.route("**/api/share/preview", lambda r: r.fulfill(status=502, body="bad gateway", content_type="text/html"))
        page.click("#shPreview")
        page.wait_for_function("() => $('#shMsg').textContent.startsWith('no answer from the server')", timeout=10000)
        self.assertFalse(page.is_disabled("#shPreview"))
        page.unroute("**/api/share/preview")
        # a preview that comes back after the panel closed: dropped, not orphaned
        held = []
        page.route("**/api/share/preview", lambda r: held.append(r))
        page.click("#shPreview")
        page.wait_for_function("() => $('#shPreview').disabled")
        page.keyboard.press("Escape")
        self.assertIsNone(page.query_selector("#sharebox.open"))
        self.assertEqual(len(held), 1)
        late = held[0].fetch()                                                               # the server's answer in hand: the preview is rendered
        made = self.root / "cache" / "share-preview" / late.json()["preview"]
        self.assertTrue(made.is_dir())
        held[0].fulfill(response=late)                                                       # only now the page hears of it
        for _ in range(100):                                                                 # this preview, dropped by the page
            if not made.exists():
                break
            time.sleep(0.1)
        self.assertFalse(made.exists())
        self.assertFalse(page.is_disabled("#shPreview"))
        page.unroute("**/api/share/preview")
        page.click("#moments .m[data-id=m01] [data-share]")
        page.wait_for_selector("#sharebox.open")
        page.once("dialog", lambda d: d.accept())
        page.click("#shState [data-down]")
        page.wait_for_function("() => !document.querySelector('#shState [data-down]')", timeout=20000)

    def test_share_panel_follows_the_moments_clip(self):
        """#59 review: `now` and `this frame` read the playhead of the clip that is loaded; with "all clips" on, ⤴ on
        another clip's moment opened the panel over the wrong clip. The panel loads the moment's clip first, and a
        clip change (n/p, a swipe) closes it."""
        S = "2026-10-16-two"
        self.api.tag(S, "2026-10-16_001.mp4", 1, 2, "first", [])
        m2 = self.api.tag(S, "2026-10-16_002.mp4", 3, 4, "second", [])
        page = self.open(S)
        page.evaluate("() => loadClip('2026-10-16_001.mp4')")
        page.check("#allClips")
        page.click(f"#moments .m[data-id={m2['id']}] [data-share]")
        page.wait_for_selector("#sharebox.open")
        self.assertEqual(page.evaluate("() => [clip, SH.video, SH.moment]"), ["2026-10-16_002.mp4", "2026-10-16_002.mp4", m2["id"]])
        self.assertEqual(page.evaluate(self.WINDOW), ["0:01.0", "0:06.0", "2"])              # a clip nobody measured: no end to stop the 2 s at
        page.evaluate("() => loadClip('2026-10-16_001.mp4')")
        page.wait_for_function("() => !document.querySelector('#sharebox.open')")
        self.assertIsNone(page.evaluate("() => SH"))
        page.uncheck("#allClips")

    def test_share_without_a_match_and_a_refused_window(self):
        page = self.open(self.SHARE)
        page.click("#moments .m[data-id=m02] [data-share]")
        page.wait_for_selector("#sharebox.open")
        self.assertFalse(page.is_checked("#shSticks"))
        self.assertTrue(page.is_disabled("#shSticks"))
        self.assertIn("no blackbox match", page.text_content("#shSticksNote"))
        self.assertEqual([page.input_value("#shFrom"), page.input_value("#shTo")], ["0:04.0", "0:08.0"])   # the 2 s after it stop at the clip's end
        page.fill("#shTo", "0:03.0")                                                       # before the start: refused by the server, said in the panel
        page.click("#shPublish")
        page.wait_for_function("() => $('#shMsg').textContent.length > 0 && !$('#shMsg').classList.contains('busy')", timeout=20000)
        self.assertIn("before the start", page.text_content("#shMsg"))
        self.assertEqual(self.shares(self.SHARE), [])
        page.fill("#shTo", "0:08.0")
        page.click("#shPublish")
        page.wait_for_selector("#shState [data-down]", timeout=60000)
        rows = self.shares(self.SHARE)
        self.assertEqual((rows[0]["moment"], rows[0]["start"], rows[0]["end"]), ("m02", 4.0, 8.0))
        self.assertIn("const STICKS = null;", (self.root / "shares" / rows[0]["token"] / "index.html").read_text())
        page.once("dialog", lambda d: d.accept())
        page.click("#shState [data-down]")
        page.wait_for_function("() => !document.querySelector('#shState [data-down]')", timeout=20000)

    def test_share_panel_on_the_phone(self):
        """A sheet over the bottom of the screen, its buttons reachable; a preview nobody published goes with the close."""
        page = self.open(self.SHARE, PHONE)
        page.click("#moments .m[data-id=m01] [data-share]")
        page.wait_for_selector("#sharebox.open")
        box = page.locator("#sharebox").bounding_box()
        self.assertLessEqual(box["y"] + box["height"], 927 + 0.5)
        self.assertGreaterEqual(box["y"], 0)
        self.assertTrue(page.locator("#shPublish").is_visible())
        page.click("#shPreview")
        page.wait_for_selector("#shOut iframe", timeout=60000)
        pid = page.get_attribute("#shOut iframe", "src").split("/")[2]
        self.assertTrue((self.root / "cache" / "share-preview" / pid).exists())
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('#sharebox.open')")
        for _ in range(50):
            if not (self.root / "cache" / "share-preview" / pid).exists():
                break
            time.sleep(0.1)
        self.assertFalse((self.root / "cache" / "share-preview" / pid).exists())

    def test_rename_onto_an_existing_session_merges(self):
        """#16: a rename (the session's ✎ in the picker, then "rename or merge…") onto the name of another session
        asks, then merges into it and opens it."""
        page = self.open("2026-10-11-unsorted")
        asked = []
        page.once("dialog", lambda d: (asked.append(d.message), d.accept()))
        page.click("#session")
        page.click(".pk-row[data-s='2026-10-11-unsorted'] .pk-edit")
        page.click("#pkRename")
        self.assertTrue(page.is_hidden("#picker"))                                    # the question has the screen
        page.fill("#askInput", "2026-10-11-bea")
        page.click("#askOk")
        page.wait_for_function("() => S.session === '2026-10-11-bea'")
        self.assertIn("Merge 2026-10-11-unsorted into it?", asked[0])
        self.assertIn("2 clips", asked[0])
        self.assertEqual(sorted(v["file"] for v in self.api.load("2026-10-11-bea")["videos"]),
                         ["2026-10-11_001.mp4", "2026-10-11_002.mp4", "2026-10-11_005.mp4"])
        self.assertNotIn("2026-10-11-unsorted", [s["session"] for s in self.api.sessions()])
        self.assertEqual(page.get_attribute("#session", "data-session"), "2026-10-11-bea")

    # ---- the session picker (#127) --------------------------------------------------------------------------------

    NOW = datetime.datetime(2026, 10, 20, 12)                          # the picker's today: a session of another year says its year

    def pick(self, session, size=DESKTOP, now=NOW):
        page = self.open(session, size, now)
        page.click("#session")
        page.wait_for_selector("#picker:not([hidden])")
        return page

    def rows(self, page):
        """The picker's list as it reads."""
        return page.evaluate("""() => [...document.querySelectorAll('#pkList .pk-row')].map(r => ({
          s: r.dataset.s, place: r.querySelector('.pk-place').textContent, tags: [...r.querySelectorAll('.pk-tag')].map(t => t.textContent),
          facts: r.querySelector('.pk-facts').textContent, moments: r.querySelector('.pk-mom')?.textContent || '',
          sel: r.classList.contains('sel'), open: r.classList.contains('open')}))""")

    def color(self, place=None, page=None):
        """A place's colour as a browser reports one; without a place, the grey of a session that has none."""
        if place is None:
            return page.evaluate("() => { const i = document.createElement('i'); i.style.background = 'var(--dim)'; document.body.append(i); "
                                 "const c = getComputedStyle(i).backgroundColor; i.remove(); return c; }")
        c = next(p["color"] for p in self.api.places() if p["name"] == place).lstrip("#")
        return "rgb(%d, %d, %d)" % tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))

    def test_the_header_says_the_session(self):
        """Where the dropdown was: a button that says the open session's day, its place and its tags, with a dot in
        the place's colour. A session with no place yet goes by what its key says after the date, one with nothing
        there by its day. The phone has room for the day and a short place: the weekday, another year and the tags are
        left out there, and a longer place is cut short, never the header widened."""
        shown = """() => [...$('#session .lbl').childNodes].filter(n => n.nodeType === 3 || getComputedStyle(n).display !== 'none').map(n => n.textContent).join('')"""
        dot = "() => getComputedStyle($('#session .pdot')).backgroundColor"
        later = datetime.datetime(2027, 1, 2, 12)
        for session, now, wide, narrow, place in (
                ("2026-09-05-laps", self.NOW, "Sat 5 Sep · park · race-practice", "5 Sep · park", "park"),
                ("2026-09-12-hall", self.NOW, "Sat 12 Sep · sports hall · race-practice, with-friends", "12 Sep · sports hall", "sports hall"),
                ("2026-09-05-evening", self.NOW, "Sat 5 Sep · evening", "5 Sep · evening", None),
                ("2026-09-21", self.NOW, "Mon 21 Sep", "21 Sep", None),
                ("2026-08-16-s0123456789", self.NOW, "Sun 16 Aug · garden", "16 Aug · garden", "garden"),
                ("2026-08-17-sabcdef0123", self.NOW, "Mon 17 Aug", "17 Aug", None),                          # an id is no name
                ("2025-11-02-past", self.NOW, "Sun 2 Nov 2025 · past", "2 Nov · past", None),                # another year than today's
                ("2026-09-05-laps", later, "Sat 5 Sep 2026 · park · race-practice", "5 Sep · park", "park")):    # as this one is come January
            with self.subTest(session=session, now=now.year):
                page = self.open(session, now=now)
                self.assertEqual(page.evaluate(shown), wide)
                self.assertEqual(page.evaluate(dot), self.color(place, page))
                self.assertEqual(page.get_attribute("#session", "data-session"), session)
                self.assertIn(session, page.get_attribute("#session", "title"))          # the key is a hover away
                page = self.open(session, PHONE, now)
                self.assertEqual(page.evaluate(shown), narrow)
                page.evaluate("() => { $('#status').textContent = 'decoding blackbox in the background, arms appear when done…' }")
                box = page.evaluate("""() => { const l = $('#session .lbl'), r = q => document.querySelector(q).getBoundingClientRect();
                    return {text: [l.scrollWidth, l.clientWidth], head: r('header').height, btn: r('#session').toJSON(), status: r('#status').width, gear: r('#toConfig').right,
                            lbl: l.getBoundingClientRect().right}; }""")
                if place == "park" or session == "2026-09-21":
                    self.assertLessEqual(box["text"][0], box["text"][1], box)             # nothing of it cut off
                self.assertLessEqual(box["lbl"], box["btn"]["right"], box)                # a longer one ends inside its button
                self.assertLessEqual(box["btn"]["right"], box["gear"], box)
                self.assertLessEqual(box["head"], 50, box)                                # one row still
                self.assertLessEqual(box["gear"], 412, box)
                self.assertGreaterEqual(box["status"], 45, box)                           # a flash ("clip 002") still has its place

    def test_the_picker_opens_on_the_sessions_month(self):
        """The button opens the picker under the header: the open session's month as a calendar, Monday first, a
        dot a session in its place's colour; beside it (under it on the phone) that month's sessions, newest first,
        each with its place or what its key says, its tags and what was counted. Nothing spills at either size."""
        for size, name in ((DESKTOP, "desktop"), (PHONE, "phone")):
            with self.subTest(size=name):
                page = self.pick("2026-09-12-hall", size)
                self.assertEqual(page.inner_text("#pkMonth"), "September 2026")
                self.assertEqual(page.get_attribute("#session", "aria-expanded"), "true")
                days = page.evaluate("""() => [...document.querySelectorAll('#pkGrid .pk-day')].map(d => ({n: d.textContent.trim(), out: d.classList.contains('out'),
                    sel: d.classList.contains('sel'), btn: d.tagName === 'BUTTON', dots: [...d.querySelectorAll('.dots i')].map(i => getComputedStyle(i).backgroundColor)}))""")
                self.assertEqual(len(days), 42)                                           # six weeks whatever the month
                self.assertEqual([d["n"] for d in days if not d["out"]], [str(n) for n in range(1, 31)])
                self.assertEqual([d["out"] for d in days[:2]], [True, False])             # 1 September 2026 is a Tuesday
                by = {d["n"]: d for d in days if not d["out"]}
                self.assertEqual(by["5"]["dots"], [self.color(None, page), self.color("park")])      # two sessions that day, one without a place
                self.assertEqual(by["12"]["dots"], [self.color("sports hall")])
                self.assertEqual([n for n, d in by.items() if d["sel"]], ["12"])
                self.assertEqual([n for n, d in by.items() if d["btn"]], ["5", "12", "20", "21", "27", "28"])   # a day without a session is no button
                rows = {r["s"]: r for r in self.rows(page)}
                month = sorted((s["session"] for s in self.api.sessions() if s["session"].startswith("2026-09")), reverse=True)
                self.assertEqual(list(rows), month)
                self.assertEqual(page.inner_text("#pkFacts"), f"{len(month)} sessions · 2 min flown")
                hall, laps = rows["2026-09-12-hall"], rows["2026-09-05-laps"]
                self.assertEqual((hall["place"], hall["tags"], hall["facts"], hall["sel"], hall["open"]),
                                 ("sports hall", ["race-practice", "with-friends"], "1 clip", True, True))
                self.assertEqual((laps["place"], laps["tags"], laps["facts"], laps["moments"], laps["sel"], laps["open"]),
                                 ("park", ["race-practice"], "2 clips · 1 flight · 2 min · Tiny", "2 roll · 1 crash", False, False))
                self.assertEqual((rows["2026-09-05-evening"]["place"], rows["2026-09-21"]["place"]), ("evening", "no place"))
                box = page.evaluate("""() => { const r = q => document.querySelector(q).getBoundingClientRect().toJSON(), w = q => { const e = document.querySelector(q); return [e.scrollWidth, e.clientWidth]; };
                    return {picker: r('#picker'), cal: r('.pk-cal'), list: r('#pkList'), head: r('header'), day: r('button.pk-day'), nav: r('#pkPrev'), edit: r('.pk-edit'), chip: r('.pk-chip'),
                            chips: r('#pkChips'), widths: ['.pk-cal', '#pkList', '#pkGrid', '#pkYear', '.pk-nav'].map(w),
                            rows: [...document.querySelectorAll('.pk-row, .pk-edit')].map(x => x.getBoundingClientRect().right), inner: [innerWidth, innerHeight]}; }""")
                self.assertAlmostEqual(box["picker"]["top"], box["head"]["bottom"], delta=1, msg=box)
                self.assertLessEqual(box["picker"]["right"], box["inner"][0], box)
                self.assertLessEqual(box["picker"]["bottom"], box["inner"][1], box)
                for sw, cw in box["widths"]:
                    self.assertLessEqual(sw, cw, box)                                     # nothing spills sideways
                self.assertTrue(all(x <= box["list"]["right"] for x in box["rows"]), box)
                if size is PHONE:
                    self.assertEqual((box["picker"]["left"], box["picker"]["width"]), (0, 412), box)
                    self.assertAlmostEqual(box["picker"]["bottom"], 927, delta=1, msg=box)   # the whole screen under the header
                    self.assertLessEqual(box["cal"]["bottom"], box["list"]["top"] + 1, box)  # the calendar, then the list
                    self.assertGreaterEqual(box["list"]["height"], 380, box)                # room for five sessions
                    for k in ("day", "nav", "edit", "chip"):                                # a thumb's worth each
                        self.assertGreaterEqual(min(box[k]["width"], box[k]["height"]), 40, (k, box))
                    self.assertLessEqual(box["chips"]["height"], 50, box)                   # the chips in one row that scrolls
                else:
                    self.assertGreaterEqual(box["list"]["left"], box["cal"]["right"] - 1, box)   # the list beside the calendar
                    self.assertGreaterEqual(box["list"]["width"], 500, box)

    def test_a_day_marks_its_session_and_a_row_opens_it(self):
        """A day on the calendar moves the mark to its session and shows the row, a second press goes to the day's
        next one; nothing is opened by that. A row opens its session and closes the picker."""
        page = self.pick("2026-09-12-hall")
        sel = lambda: [r["s"] for r in self.rows(page) if r["sel"]]
        day = lambda d: page.click(f"#pkGrid button.pk-day[data-d='{d}']")
        day("2026-09-20")
        self.assertEqual(sel(), ["2026-09-20"])
        self.assertEqual(page.evaluate("() => [...document.querySelectorAll('.pk-day.sel')].map(d => d.dataset.d)"), ["2026-09-20"])
        self.assertEqual(page.evaluate("() => [S.session, PK.open]"), ["2026-09-12-hall", True])
        self.assertEqual([r["s"] for r in self.rows(page) if r["open"]], ["2026-09-12-hall"])      # the one on screen is still said
        for want in ("2026-09-05-evening", "2026-09-05-laps", "2026-09-05-evening"):                 # the day's first, its next, and round
            day("2026-09-05")
            self.assertEqual(sel(), [want])
        page.click(".pk-row[data-s='2026-09-05-laps'] .pk-open")
        page.wait_for_function("() => S.session === '2026-09-05-laps'")
        self.assertTrue(page.is_hidden("#picker") and page.is_hidden("#pkShade"))
        self.assertEqual(page.get_attribute("#session", "aria-expanded"), "false")
        self.assertEqual(page.inner_text("#session .lbl"), "Sat 5 Sep · park · race-practice")
        page.wait_for_function("() => new URL(location).searchParams.get('session') === '2026-09-05-laps'")   # a reload comes back here
        self.assertEqual(page.evaluate("() => localStorage.getItem('acro.session')"), "2026-09-05-laps")
        # a month with more sessions than the list shows at once: the day's row is brought into view
        page = self.pick("2026-10-16-swipe")
        day("2026-10-04")
        box = page.evaluate("() => { const r = document.querySelector('.pk-row.sel').getBoundingClientRect(), l = $('#pkList').getBoundingClientRect(); return [r.top, r.bottom, l.top, l.bottom, $('#pkList').scrollTop]; }")
        self.assertTrue(box[0] >= box[2] - 1 and box[1] <= box[3] + 1 and box[4] > 0, box)
        dots = page.evaluate("() => Object.fromEntries([...document.querySelectorAll('#pkGrid button.pk-day')].map(d => [d.dataset.d, d.querySelectorAll('.dots i').length]))")
        self.assertEqual((dots["2026-10-04"], dots["2026-10-16"]), (2, 3))               # six sessions on the 16th: three dots say "several"

    def test_a_key_of_a_date_and_an_id_is_not_shown_for_a_name(self):
        """#127: the session a batch that named its place made has a key of its date and an id. The id is nowhere
        shown as if it were a name: the picker says the place, or that there is none; the inbox says the day and
        the place; the questions that take a session offer those words and take them for the key."""
        placed, bare = "2026-08-16-s0123456789", "2026-08-17-sabcdef0123"
        page = self.pick(placed)
        rows = {r["s"]: r for r in self.rows(page)}
        self.assertEqual((rows[placed]["place"], rows[bare]["place"]), ("garden", "no place"))
        page.keyboard.press("Escape")
        from acroscope.store.db import Db
        db = Db(self.root / "t.db")
        made = {"20260816-120000-idky": placed, "20260817-120000-idkb": bare, "20260905-120000-oldk": "2026-09-05-laps",
                "20260818-120000-late": "2026-08-18-s5555555555"}                        # the last one's session came after the page's list
        for b, s in made.items():
            db.set_batch(b, status="done", session=s, result={"clips": [], "logs": []})
        db.ensure_session("2026-08-18-s5555555555")
        db.describe("2026-08-18-s5555555555", place="garden")
        self.addCleanup(lambda: db.c.execute("DELETE FROM sessions WHERE name = '2026-08-18-s5555555555'"))
        said = page.evaluate("""async () => { await renderInbox();
          return Object.fromEntries([...document.querySelectorAll('#inbox .batch')].map(e => [e.querySelector('.id').textContent, e.querySelector('b')?.textContent])); }""")
        self.assertEqual({b: said[b] for b in made}, {"20260816-120000-idky": "2026-08-16 · garden", "20260817-120000-idkb": "2026-08-17 · no place",
                                                      "20260905-120000-oldk": "2026-09-05-laps", "20260818-120000-late": "2026-08-18 · garden"})
        # the questions: the others by what they say, and those words taken for the key
        page.click(".clip .mv")
        page.wait_for_function("() => $('#askbox').classList.contains('open')")
        self.assertEqual(page.input_value("#askInput"), "2026-08-16 · garden")            # this session, as it is said
        page.keyboard.press("Escape")
        page.evaluate("() => { window.ALL = SESSIONS; SESSIONS = SESSIONS.filter(x => x.session <= '2026-08-17-z'); }")     # as if these were the latest
        page.click(".clip .mv")
        self.assertIn("(existing: 2026-08-17 · no place, ", page.inner_text("#askLabel"))   # the others too: no id
        self.assertNotRegex(page.inner_text("#askLabel"), r"-s[0-9a-f]{10}")
        self.assertEqual(page.evaluate("() => [sessionFrom('2026-08-17 · No place'), sessionFrom(' 2026-08-16 ·  GARDEN '), sessionFrom('2026-08-17'), sessionFrom('2026-09-05-Laps'), sessionFrom('2026-09-30-new')]"),
                         [bare, placed, "2026-08-17", "2026-09-05-Laps", "2026-09-30-new"])     # a plain day, and a name in another case, are what was typed
        # two of one day and place are told apart, and each leads back to its own
        self.assertEqual(page.evaluate("""() => { const all = SESSIONS; SESSIONS = all.concat([{session: '2026-08-16-s9999999999', place: 'garden'}]);
          const r = ['2026-08-16-s0123456789', '2026-08-16-s9999999999'].map(k => [sessionSays(k), sessionFrom(sessionSays(k))]); SESSIONS = all; return r; }"""),
                         [["2026-08-16 · garden", placed], ["2026-08-16 · garden (2)", "2026-08-16-s9999999999"]])
        # whatever the places are called: every session has words of its own, and they lead back to it
        self.assertEqual(page.evaluate("""() => { const all = SESSIONS, places = ['park', 'park', 'park (2)', 'Park', 'a b', 'a  b', 'no place', null];
          SESSIONS = places.map((place, i) => ({session: `2026-07-01-s000000000${i}`, place}));
          const wrong = SESSIONS.filter(x => sessionFrom(sessionSays(x.session)) !== x.session).map(x => x.place), one = new Set(SESSIONS.map(x => norm(sessionSays(x.session)))).size;
          SESSIONS = all; return [wrong, one, sessionSays('2026-07-01-s0000000009')]; }"""), [[], 8, "2026-07-01"])
        page.evaluate("() => { SESSIONS = ALL; }")
        page.fill("#askInput", "2026-08-17 · no place")
        page.click("#askOk")
        page.wait_for_function("() => S.videos.length === 1 && !$('#askbox').classList.contains('open')")     # the clip left this session
        self.assertEqual(len(self.api.load(bare)["videos"]), 2)
        self.assertNotIn("2026-08-17", [s["session"] for s in self.api.sessions()])        # no session by the words typed
        self.api.move_clip(bare, "2026-08-16_001.mp4", placed)

    def test_the_questions_say_an_id_keyed_session_in_words(self):
        """Moving a log, taking one out, renaming and merging: each says the day and the place, and takes them."""
        a, b, c = "2026-07-11-s0000000001", "2026-07-11-s0000000002", "2026-07-12-s0000000003"
        for s, place in ((a, "garden"), (b, "park"), (c, "")):
            (self.data / "videos" / s).mkdir(parents=True)
            self.api.refresh(s, probe_videos=False)
            if place:
                self.api.describe(s, place=place)
        self.api.attach(a, self.LOG_A)
        self.api.attach(a, self.LOG_B)
        page = self.open_logs(a)
        asked = []
        page.on("dialog", lambda d: (asked.append(d.message), d.accept()))
        page.click(f"[data-lmv='{self.LOG_A}']")
        self.assertEqual(page.input_value("#askInput"), "2026-07-11 · garden")
        page.fill("#askInput", "2026-07-11 · park")
        page.click("#askOk")
        page.wait_for_function("() => /moved to 2026-07-11 · park$/.test($('#status').textContent)")
        self.assertEqual(self.api.load(b)["blackbox"], [self.LOG_A])
        page.click(f"[data-lrm='{self.LOG_B}']")
        page.wait_for_function("() => /taken out of 2026-07-11 · garden$/.test($('#status').textContent)")
        self.assertIn("out of 2026-07-11 · garden?", asked[-1])

        def rename(page, to):
            page.evaluate("() => { renameSession(); }")
            page.wait_for_function("() => $('#askbox').classList.contains('open')")
            was = page.input_value("#askInput")
            page.fill("#askInput", to)
            page.click("#askOk")
            return was
        self.assertEqual(rename(page, "2026-07-11 · park"), "2026-07-11 · garden")
        page.wait_for_function(f"() => S.session === '{b}'")
        self.assertIn("2026-07-11 · park exists. Merge 2026-07-11 · garden into it?", asked[-1])
        self.assertNotRegex(" ".join(asked), r"-s[0-9a-f]{10}")
        page = self.open(c)
        self.assertEqual(rename(page, "2026-07-12"), "2026-07-12 · no place")                 # to its plain day
        page.wait_for_function("() => S.session === '2026-07-12'")
        rename(page, "2026-07-12-mill")
        page.wait_for_function("() => S.session === '2026-07-12-mill'")
        rename(page, "2026-07-12-Mill")                                                       # only its case
        page.wait_for_function("() => S.session === '2026-07-12-Mill'")

    def test_the_picker_asks_again_when_it_opens(self):
        """The list is the server's as of the press that opens the picker, not as of the page's load: what an ingest
        or another tab changed since is there. A form already being filled in is not redrawn by that answer."""
        s = "2026-09-27-edit"
        self.addCleanup(lambda: self.api.describe(s, tags=[]))
        page = self.open(s)
        self.api.describe(s, tags=["late"])
        page.click("#session")
        page.wait_for_function("() => [...document.querySelectorAll(`.pk-row[data-s='2026-09-27-edit'] .pk-tag`)].some(t => t.textContent === 'late')")
        page.keyboard.press("Escape")
        self.api.describe(s, tags=["later"])
        page.evaluate("() => { pkOpen(); PK.edit = PK.sel; pkRender(); $('#pkPlace').value = 'typed'; }")     # the form is open before the answer is here
        page.wait_for_function("() => SESSIONS.find(x => x.session === '2026-09-27-edit').tags.includes('later')")
        self.assertEqual(page.evaluate("() => [$('#pkPlace').value, $('#pkTags').value]"), ["typed", "late"])

    def test_chips_filter_over_all_months(self):
        """A place's chip (and a tag's) says how many sessions have it and narrows the list to them, whatever their
        month, under a heading a month; the calendar keeps its month and dims the dots that do not fit."""
        page = self.pick("2026-09-12-hall")
        chips = lambda: page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#pkChips .pk-chip')].map(c =>
            [(c.dataset.place !== undefined ? 'place:' : 'tag:') + (c.dataset.place ?? c.dataset.tag), [+c.querySelector('.n').textContent, c.getAttribute('aria-pressed')]]))""")
        keys = lambda: [r["s"] for r in self.rows(page)]
        month = keys()
        c = chips()
        self.assertEqual((c["place:park"], c["place:sports hall"], c["tag:race-practice"]), ([3, "false"], [1, "false"], [2, "false"]))
        self.assertEqual(page.evaluate("() => getComputedStyle(document.querySelector('#pkChips [data-place=park] .pdot')).backgroundColor"), self.color("park"))
        page.click("#pkChips [data-place='park']")
        self.assertEqual(chips()["place:park"], [3, "true"])
        self.assertEqual(keys(), ["2026-09-20", "2026-09-05-laps", "2026-08-30-older"])
        self.assertEqual(page.evaluate("() => [...document.querySelectorAll('#pkList .pk-h')].map(h => h.textContent)"),
                         ["September 2026 · 2 sessions", "August 2026 · 1 session"])
        self.assertEqual(page.inner_text("#pkMonth"), "September 2026")
        dots = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#pkGrid button.pk-day')].map(d =>
            [d.dataset.d.slice(8), [...d.querySelectorAll('.dots i')].map(i => getComputedStyle(i).opacity)]))""")
        self.assertEqual((dots["05"], dots["12"], dots["20"]), (["0.25", "1"], ["0.25"], ["1"]))
        page.click("#pkGrid button.pk-day[data-d='2026-09-05']")                       # a day under a filter: the session that fits
        self.assertEqual([r["s"] for r in self.rows(page) if r["sel"]], ["2026-09-05-laps"])
        page.click("#pkChips [data-tag='race-practice']")                                # both: at the park and race practice
        self.assertEqual(keys(), ["2026-09-05-laps"])
        page.click("#pkChips [data-place='park']")                                       # the place off again: the tag alone
        self.assertEqual(keys(), ["2026-09-12-hall", "2026-09-05-laps"])
        page.click("#pkChips [data-place='sports hall']")
        page.click("#pkChips [data-tag='race-practice']")
        page.click("#pkChips [data-tag='gear-test']")                                    # nothing in the hall was a gear test
        self.assertEqual((keys(), page.inner_text("#pkList")), ([], "no session fits"))
        page.click("#pkChips [data-tag='gear-test']")
        page.click("#pkChips [data-place='sports hall']")
        self.assertEqual(keys(), month)                                                   # no chip on: the month again
        self.assertEqual(set(v[1] for v in chips().values()), {"false"})

    def test_the_months_turn_and_the_year_jumps(self):
        """‹ and › (and the arrow keys) turn the month, over a year's end too. The strip above is the year, a square
        a day in its place's colour: a square turns to its month and marks its session, a month's letter turns to it."""
        page = self.pick("2026-09-12-hall")
        month = lambda: page.inner_text("#pkMonth")
        page.click("#pkPrev")
        self.assertEqual(month(), "August 2026")
        self.assertIn("2026-08-30-older", [r["s"] for r in self.rows(page)])
        page.click("#pkPrev")
        self.assertEqual((month(), page.inner_text("#pkFacts"), page.inner_text("#pkList")), ("July 2026", "no sessions", "no session in this month"))
        page.click("#pkNext")
        page.keyboard.press("ArrowRight")
        self.assertEqual(month(), "September 2026")
        page.keyboard.press("ArrowLeft")
        self.assertEqual(month(), "August 2026")
        for _ in range(5):
            page.click("#pkNext")
        self.assertEqual((month(), page.evaluate("() => $('#pkYearHead').textContent")), ("January 2027", "2027no sessions"))
        self.assertEqual(page.evaluate("() => document.querySelectorAll('#pkYear i.has').length"), 0)
        page.click("#pkPrev")
        self.assertEqual(month(), "December 2026")
        all_ = self.api.sessions()
        year = page.evaluate("""() => { const d = [...document.querySelectorAll('#pkYear i[data-d]')], y = $('#pkYear'), m = $('#pkYearMonths');
            return {n: d.length, lead: document.querySelectorAll('#pkYear i.x').length, has: d.filter(i => i.classList.contains('has')).map(i => i.dataset.d),
                    cur: d.filter(i => i.classList.contains('cur')).map(i => i.dataset.d.slice(5, 7)), hall: getComputedStyle(y.querySelector('[data-d="2026-09-12"]')).backgroundColor,
                    side: getComputedStyle(y.querySelector('[data-d="2026-09-12"]')).width, w: [y.scrollWidth, y.clientWidth, m.scrollWidth, m.clientWidth],
                    letters: [...m.children].map(s => s.textContent).join(''), lit: m.querySelector('.cur').dataset.m}; }""")
        self.assertEqual((year["n"], year["lead"]), (365, 3))                            # 1 January 2026 is a Thursday
        self.assertEqual(year["has"], sorted({s["date"] for s in all_ if s["date"].startswith("2026")}))
        self.assertEqual((set(year["cur"]), len(year["cur"]), year["lit"]), ({"12"}, 31, "11"))    # the month on the calendar, lit
        self.assertEqual(year["hall"], self.color("sports hall"))
        self.assertGreaterEqual(float(year["side"][:-2]), 4, year)                       # a square one can see
        self.assertTrue(year["w"][0] <= year["w"][1] and year["w"][2] <= year["w"][3], year)
        self.assertEqual(year["letters"], "JFMAMJJASOND")
        days = len({s["date"] for s in all_ if s["date"].startswith("2026")})
        self.assertEqual(page.inner_text("#pkYearHead span"), f"{sum(s['date'].startswith('2026') for s in all_)} sessions on {days} days")
        page.click("#pkYear i[data-d='2026-08-30']")
        self.assertEqual((month(), [r["s"] for r in self.rows(page) if r["sel"]]), ("August 2026", ["2026-08-30-older"]))
        page.click("#pkYear i[data-d='2026-03-10']")                                     # a day nothing was flown: its month all the same
        self.assertEqual(month(), "March 2026")
        page.click("#pkYearMonths span[data-m='9']")
        self.assertEqual(month(), "October 2026")
        # today is the pilot's day, not Greenwich's: half past midnight in Amsterdam is still the day before there
        night = {**DESKTOP, "timezone_id": "Europe/Amsterdam"}
        page = self.pick("2026-10-13-phone", night, datetime.datetime(2026, 10, 20, 22, 30, tzinfo=datetime.timezone.utc))
        self.assertEqual(page.evaluate("() => [...document.querySelectorAll('.pk-day.today')].map(d => d.textContent.trim())"), ["21"])

    def test_a_press_between_the_years_squares_lands_on_a_day(self):
        """The year's squares leave no dead ground between them: a press on the gap beside a square or under it is a
        press on a day, at the desktop's size and at the phone's. The hand shows where a press does something: over a
        day, not over the blank squares before the year's first."""
        for size in (DESKTOP, PHONE):
            with self.subTest(width=size["viewport"]["width"]):
                page = self.pick("2026-09-12-hall", size)
                got = page.evaluate("""() => {
                    const sq = d => document.querySelector(`#pkYear i[data-d="${d}"]`), box = d => sq(d).getBoundingClientRect();
                    const at = (x, y) => { const e = document.elementFromPoint(x, y); return e.dataset.d || e.id || e.tagName; };
                    const a = box('2026-01-01'), z = box('2026-12-31'), mon = box('2026-03-09'), sun = box('2026-03-15'), l = box('2026-03-10'), r = box('2026-03-17');
                    const row = [], col = [];
                    for (let x = a.left + .25; x < z.right; x += .5) row.push(at(x, (a.top + a.bottom) / 2));          // along the Thursdays: a day in every week of 2026
                    for (let y = mon.top + .25; y < sun.bottom; y += .5) col.push(at((mon.left + mon.right) / 2, y));  // down one week, Monday to Sunday
                    return {row: [...new Set(row)], col: [...new Set(col)], gap: [r.left - l.right, (l.right + r.left) / 2, (l.top + l.bottom) / 2],
                            hand: [getComputedStyle(sq('2026-03-10')).cursor, getComputedStyle(document.querySelector('#pkYear i.x')).cursor]}; }""")
                thursdays = [(datetime.date(2026, 1, 1) + datetime.timedelta(weeks=w)).isoformat() for w in range(53)]
                self.assertEqual(got["row"], thursdays)                                  # every point of the row is a day's, in order
                self.assertEqual(got["col"], [f"2026-03-{d:02d}" for d in range(9, 16)])
                self.assertGreater(got["gap"][0], 0.5, got)                              # there is a gap to press on
                page.mouse.click(got["gap"][1], got["gap"][2])                           # between 10 and 17 March
                self.assertEqual(page.inner_text("#pkMonth"), "March 2026")
                self.assertEqual(got["hand"][0], "pointer")
                self.assertNotEqual(got["hand"][1], "pointer")

    def test_the_picker_closes_and_holds_the_players_keys(self):
        """Escape, the button again and a press beside the picker close it, and nothing was opened. While it is
        open the player's keys wait."""
        page = self.pick("2026-09-12-hall")
        sticks = lambda: page.evaluate("() => $('#sticksBtn').classList.contains('on')")
        was = sticks()
        page.keyboard.press("s")
        self.assertEqual(sticks(), was)
        page.keyboard.press("Escape")
        self.assertTrue(page.is_hidden("#picker") and page.is_hidden("#pkShade"))
        page.keyboard.press("s")
        self.assertEqual(sticks(), not was)                                               # and act again once it is closed
        page.click("#session")
        self.assertTrue(page.is_visible("#picker"))
        page.click("#session")
        self.assertTrue(page.is_hidden("#picker"))
        page.click("#session")
        page.mouse.click(1300, 700)                                                       # beside the picker
        self.assertTrue(page.is_hidden("#picker") and page.is_hidden("#pkShade"))
        self.assertEqual(page.evaluate("() => S.session"), "2026-09-12-hall")

    def test_edit_a_session_in_the_picker(self):
        """A row's ✎ turns it into a form: the place (the pilot's places to choose from, a new one by typing it), the
        tags (typed, or the known ones pressed), the note and the date. Save stores them and the list, the chips and
        the header follow; what the server refuses is said and nothing is stored; cancel leaves all as it was."""
        s = "2026-09-27-edit"
        def tidy():
            self.api.describe(s, place=None, tags=[])
            self.api.set_note(s, "")
            if any(p["name"] == "field" for p in self.api.places()):
                self.api.delete_place("field")
        self.addCleanup(tidy)
        page = self.pick(s)
        edit = lambda: page.click(f".pk-row[data-s='{s}'] .pk-edit")
        row = lambda: next(r for r in self.rows(page) if r["s"] == s)
        edit()
        self.assertEqual(page.evaluate("() => [$('#pkPlace').value, $('#pkTags').value, $('#pkNote').value, $('#pkDate').value, document.activeElement.id]"),
                         ["", "", "", "2026-09-27", "pkPlace"])
        self.assertEqual(page.evaluate("() => [...document.querySelectorAll('#pkPlaces option')].map(o => o.value)"), [p["name"] for p in self.api.places()])
        self.assertEqual(page.evaluate("() => document.querySelectorAll('.pk-ed').length + document.querySelectorAll(`.pk-row[data-s='2026-09-27-edit']`).length"), 1)
        page.fill("#pkPlace", "field, north")                                             # a comma: the server's rule, said here
        page.click("#pkSave")
        page.wait_for_function("() => $('#pkErr').textContent")
        self.assertIn("without a comma", page.inner_text("#pkErr"))
        self.assertNotIn("Error:", page.inner_text("#pkErr"))
        self.assertIsNone(self.api.load(s)["place"])
        self.assertEqual(page.input_value("#pkPlace"), "field, north")                    # what was typed is still there to mend
        page.fill("#pkPlace", "field")
        page.fill("#pkTags", "windy")
        known = ".pk-ed .known [data-t='with-friends']"
        page.click(known)
        self.assertEqual((page.input_value("#pkTags"), page.evaluate(f"() => document.querySelector(\"{known}\").classList.contains('on')")), ("windy, with-friends", True))
        page.click(known)
        self.assertEqual((page.input_value("#pkTags"), page.evaluate(f"() => document.querySelector(\"{known}\").classList.contains('on')")), ("windy", False))
        page.click(known)
        page.fill("#pkNote", "first pack was the good one")
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        got = self.api.load(s)
        self.assertEqual((got["place"], got["tags"], got["note"]), ("field", ["windy", "with-friends"], "first pack was the good one"))
        self.assertIn("field", [p["name"] for p in self.api.places()])                    # a place from now on
        self.assertEqual((row()["place"], row()["tags"], row()["sel"]), ("field", ["windy", "with-friends"], True))
        self.assertEqual(page.inner_text("#session .lbl"), "Sun 27 Sep · field · windy, with-friends")
        self.assertEqual(page.evaluate("() => getComputedStyle($('#session .pdot')).backgroundColor"), self.color("field"))
        self.assertEqual(page.evaluate("() => [$('#snote').textContent, S.place, S.note]"), ["first pack was the good one", "field", "first pack was the good one"])
        self.assertEqual(page.evaluate("() => document.querySelector('#pkChips [data-place=field] .n').textContent"), "1")
        edit()                                                                            # cancel: nothing of it is kept
        self.assertEqual(page.evaluate("() => [$('#pkPlace').value, $('#pkTags').value, $('#pkNote').value]"), ["field", "windy, with-friends", "first pack was the good one"])
        page.fill("#pkPlace", "park")
        page.click("#pkCancel")
        self.assertEqual((self.api.load(s)["place"], row()["place"]), ("field", "field"))
        edit()                                                                            # emptied: it says nothing of itself again
        page.fill("#pkPlace", "")
        page.fill("#pkTags", "")
        page.press("#pkTags", "Enter")                                                    # enter in a field saves
        page.wait_for_function("() => !PK.edit")
        got = self.api.load(s)
        self.assertEqual((got["place"], got["tags"], got["note"], row()["place"]), (None, [], "first pack was the good one", "edit"))
        # another session than the one on screen: stored, and the header stays with its own
        page.click(".pk-row[data-s='2026-09-12-hall'] .pk-open")
        page.wait_for_function("() => S.session === '2026-09-12-hall'")
        page.click("#session")
        edit()
        page.fill("#pkTags", "windy")
        posts = []
        page.on("request", lambda r: r.method == "POST" and r.url.endswith("/describe") and posts.append(r.url))
        page.evaluate("() => { pkSave(); pkSave(); }")                                    # a second press while the first is on its way
        page.wait_for_function("() => !PK.edit")
        self.assertEqual(len(posts), 1, posts)
        self.assertEqual(self.api.load(s)["tags"], ["windy"])
        self.assertEqual(page.evaluate("() => [S.session, S.tags, PK.open]"), ["2026-09-12-hall", ["race-practice", "with-friends"], True])
        self.assertEqual(page.inner_text("#session .lbl"), "Sat 12 Sep · sports hall · race-practice, with-friends")

    def test_a_new_date_moves_the_session(self):
        """The date in the form is the session's day: another one renames it (its key begins with its date), the
        picker turns to that month, and the session on screen is the same one under its new key."""
        old, new = "2026-09-28-redate", "2026-08-29-redate"
        self.addCleanup(lambda: new in [s["session"] for s in self.api.sessions()] and self.api.rename_session(new, old))
        page = self.pick(old)
        page.click(f".pk-row[data-s='{old}'] .pk-edit")
        page.fill("#pkDate", "2026-08-29")
        page.click("#pkSave")
        page.wait_for_function(f"() => S.session === '{new}' && !PK.edit")
        self.assertEqual(page.inner_text("#pkMonth"), "August 2026")
        self.assertEqual([r["s"] for r in self.rows(page) if r["sel"]], [new])
        names = [s["session"] for s in self.api.sessions()]
        self.assertTrue(new in names and old not in names, names)
        self.assertTrue((self.data / "videos" / new / "2026-09-28_001.mp4").exists())
        self.assertEqual(page.inner_text("#session .lbl"), "Sat 29 Aug · redate")
        self.assertEqual(page.get_attribute("#session", "data-session"), new)

    def test_rename_from_the_picker_is_about_that_session(self):
        """"rename or merge…" on a row that is not the session on screen opens that session first: the question and
        what it changes are about the one whose ✎ was pressed."""
        page = self.pick("2026-09-12-hall")
        page.click(".pk-row[data-s='2026-09-21'] .pk-edit")
        page.click("#pkRename")
        page.wait_for_function("() => $('#askbox').classList.contains('open')")
        self.assertEqual(page.evaluate("() => [S.session, $('#askInput').value, PK.open]"), ["2026-09-21", "2026-09-21", False])
        page.keyboard.press("Escape")
        self.assertIn("2026-09-21", [s["session"] for s in self.api.sessions()])

    def test_delete_a_session_in_the_picker(self):
        """The form's "delete…" (#23) asks, naming what goes with the session. Cancelled, nothing happens. Confirmed,
        the session leaves the picker's list and waits in the bin: its folder is gone and the bin has its entry; the
        picker stays open and the session on screen stays. What the server refuses is said in the form, and the
        session stays. An answer that never comes is said too, unless the list shows the session went all the same.
        Deleting the session on screen opens another; when it was the last one, the page starts over as it does
        with none."""
        from acroscope.store.db import Db
        J, K, L, M, LOG = "2026-07-04-junk", "2026-07-05-kept", "2026-07-06-last", "2026-07-07-lost", "junk_20260704_120000.bbl"
        db = Db(self.root / "t.db")

        def tidy():
            db.forget_bin([r["path"] for r in db.c.execute("SELECT path FROM bin WHERE session IN (?, ?, ?, ?)", (J, K, L, M))])
            db.c.execute("DELETE FROM batches WHERE id = 'b-running'")
            for s in (J, K, L, M):
                db.delete_session(s)
                shutil.rmtree(self.data / "videos" / s, ignore_errors=True)
                for t in (self.data / "trash").glob(f"*/{s}"):
                    shutil.rmtree(t)
            (self.data / "blackbox" / LOG).unlink(missing_ok=True)
            db.c.close()
        self.addCleanup(tidy)
        for s, clips in ((J, ["2026-07-04_001.mp4", "2026-07-04_002.mp4"]), (K, ["2026-07-05_001.mp4"]), (L, ["2026-07-06_001.mp4"]), (M, ["2026-07-07_001.mp4"])):
            (self.data / "videos" / s).mkdir()
            for c in clips:
                (self.data / "videos" / s / c).write_bytes(b"")
            self.api.refresh(s, probe_videos=False)
        (self.data / "blackbox" / LOG).write_bytes(b"a log")
        self.api.attach(J, LOG)
        self.api.set_match(J, "2026-07-04_002.mp4", LOG, 1, 0.5)
        self.api.tag(J, "2026-07-04_002.mp4", 1, 2, "static", [])
        names = lambda: [s["session"] for s in self.api.sessions()]
        page = self.pick(K)
        page.click(f".pk-row[data-s='{J}'] .pk-edit")
        ends = page.evaluate("() => ['#pkDelete', '.pk-ed .row', '#pkRename'].map(q => document.querySelector(q).getBoundingClientRect().right)")
        self.assertTrue(abs(ends[0] - ends[1]) < 1 and ends[0] - ends[2] > 150, ends)      # apart from save, at the row's far end
        said = []
        page.once("dialog", lambda d: (said.append(d.message), d.dismiss()))
        page.click("#pkDelete")
        page.wait_for_timeout(300)
        self.assertEqual(said, ["Delete Sat 4 Jul · junk?\n\nWhat goes with it: 2 clips, 1 log, 1 moment and 1 match.\n\n"
                                "It waits in the bin for 7 days (⚙, bin), and comes back from there whole."])
        self.assertIn(J, names())
        page.once("dialog", lambda d: d.accept())
        page.click("#pkDelete")
        page.wait_for_function(f"() => !document.querySelector(\".pk-row[data-s='{J}'], .pk-ed[data-s='{J}']\")")
        self.assertEqual(page.evaluate("() => [PK.open, PK.edit, S.session]"), [True, None, K])
        self.assertEqual(page.text_content("#status"), "Sat 4 Jul · junk deleted: it waits in the bin for 7 days")
        self.assertNotIn(J, names())
        self.assertFalse((self.data / "videos" / J).exists() or (self.data / "blackbox" / LOG).exists())
        held = json.loads(urllib.request.urlopen(self.url + "/api/bin").read())
        self.assertEqual([(it["kind"], it["clips"], it["logs"]) for it in held if it["name"] == J], [("session", 2, 1)])
        done = []
        def lost(route):                                                    # no answer comes, with the delete done or not
            if route.request.method == "DELETE" and done:
                self.api.delete_session(M)
            route.abort() if route.request.method == "DELETE" else route.continue_()
        page.route(f"**/api/session/{M}", lost)
        page.click(f".pk-row[data-s='{M}'] .pk-edit")
        page.once("dialog", lambda d: d.accept())
        page.click("#pkDelete")
        page.wait_for_function("() => $('#pkErr') && $('#pkErr').textContent.startsWith('no answer from acroscope')")
        self.assertEqual((M in names(), page.evaluate("() => [PK.edit, document.querySelector('.pk-ed').inert]")), (True, [M, False]))
        done.append(True)
        page.once("dialog", lambda d: d.accept())
        page.click("#pkDelete")
        page.wait_for_function(f"() => !document.querySelector(\".pk-row[data-s='{M}'], .pk-ed[data-s='{M}']\")")
        self.assertEqual((M in names(), page.text_content("#status")), (False, "Tue 7 Jul · lost deleted: it waits in the bin for 7 days"))
        page.unroute(f"**/api/session/{M}")
        db.set_batch("b-running", status="running", session=K)              # a batch on its way into it: the server refuses
        page.click(f".pk-row[data-s='{K}'] .pk-edit")
        page.once("dialog", lambda d: d.accept())
        page.click("#pkDelete")
        page.wait_for_function("() => $('#pkErr') && $('#pkErr').textContent.includes('a batch is being brought into it')")
        self.assertEqual((K in names(), page.evaluate("() => [PK.open, PK.edit, S.session]")), (True, [True, K, K]))
        db.set_batch("b-running", status="done")
        page.once("dialog", lambda d: d.accept())
        page.click("#pkDelete")
        page.wait_for_function(f"() => S.session !== {K!r}")
        self.assertEqual(page.evaluate("() => [PK.open, $('#session').dataset.session === S.session]"), [False, True])
        self.assertIn(page.evaluate("() => S.session"), names())
        self.assertNotIn(K, names())
        self.assertNotIn("session=", page.url.replace(f"session={page.evaluate('() => S.session')}", ""))
        last = self.pick(L)
        last.click(f".pk-row[data-s='{L}'] .pk-edit")
        last.route("**/api/sessions", lambda route: route.fulfill(json=[]))    # as if it were the only one
        last.once("dialog", lambda d: d.accept())
        last.click("#pkDelete")
        last.wait_for_function("() => !S && $('#status').textContent.startsWith('no sessions yet')")
        self.assertEqual((L in names(), last.locator(".clip").count(), last.url), (False, 0, self.url + "/"))

    PICKER = """() => { const r = q => { const b = (typeof q === 'string' ? document.querySelector(q) : q).getBoundingClientRect(); return {left: b.left, right: b.right, top: b.top, bottom: b.bottom, width: b.width, height: b.height}; };
      const s = document.getElementById('session'), sb = s.getBoundingClientRect(), list = document.getElementById('pkList'), cells = [...document.querySelectorAll('#pkGrid .pk-day')].filter(d => d.offsetParent);
      return {picker: r('#picker'), head: r('header'), yh: r('#pkYearHead'), year: r('#pkYear'), ym: r('#pkYearMonths'), nav: r('.pk-nav'), prev: r('#pkPrev'), next: r('#pkNext'), dow: r('.pk-dow'),
              grid: r('#pkGrid'), days: [...document.querySelectorAll('#pkGrid button.pk-day')].map(r), cells: cells.map(r), weeks: new Set(cells.map(d => Math.round(d.getBoundingClientRect().top))).size,
              chips: r('#pkChips'), chip: r('.pk-chip'), list: r(list), rows: [...document.querySelectorAll('.pk-row')].map(r), sel: r('.pk-row.sel'), edit: r('.pk-edit'),
              button: s.contains(document.elementFromPoint(sb.left + sb.width / 2, sb.top + sb.height / 2)), scrolled: [document.getElementById('picker').scrollTop, list.scrollTop],
              widths: ['#pkList', '#pkGrid', '#pkYear', '.pk-nav', '.pk-dow'].map(q => { const e = document.querySelector(q); return [q, e.scrollWidth, e.clientWidth]; })}; }"""

    def test_on_its_side_the_picker_has_the_screen(self):
        """On its side the picker has the whole screen (under the header its calendar alone was taller than the panel:
        the year off the top, 16 px of list). The month is in the column under the session's button, which stays
        where it is and closes the picker; the year runs across the top beside it, the month's sessions are listed
        under the year, and the places and tags are one row at the column's foot. Five weeks or six, a day is a
        thumb's worth; the open session's row is in sight without the picker itself having scrolled."""
        for s, weeks in (("2026-09-12-hall", 5), ("2026-08-30-older", 6)):
            with self.subTest(session=s):
                page = self.pick(s, LANDSCAPE)
                b = page.evaluate(self.PICKER)
                col = b["head"]
                self.assertTrue(abs(b["picker"]["left"]) <= 1 and abs(b["picker"]["top"]) <= 1 and abs(b["picker"]["right"] - 927) <= 1 and abs(b["picker"]["bottom"] - 412) <= 1, b)
                self.assertTrue(b["button"], b)                                                  # the session's button over it, to close it
                self.assertEqual(b["weeks"], weeks, b)
                for part in ("nav", "dow", "grid", "chips"):                                     # the month: in the column, under the button
                    self.assertTrue(b[part]["left"] >= col["left"] and b[part]["right"] <= col["right"] and b[part]["top"] >= col["bottom"] and b[part]["bottom"] <= 412.5, (part, b))
                self.assertTrue(b["nav"]["bottom"] <= b["dow"]["top"] and b["dow"]["bottom"] <= b["grid"]["top"] + 0.5 and b["grid"]["bottom"] <= b["chips"]["top"], b)
                self.assertLessEqual(b["chips"]["height"], 50, b)                                # one row that scrolls
                for d in b["cells"]:                                                             # every day inside the month, the last week's too,
                    self.assertTrue(d["top"] >= b["grid"]["top"] - 0.5 and d["bottom"] <= b["grid"]["bottom"] + 0.5, (d, b))
                for d in b["days"]:                                                              # and one with a session a thumb's worth
                    self.assertGreaterEqual(min(d["width"], d["height"]), 34, (d, b))
                for k in ("prev", "next"):
                    self.assertGreaterEqual(min(b[k]["width"], b[k]["height"]), 36, (k, b))
                self.assertGreaterEqual(b["chip"]["height"], 36, b)
                for part in ("yh", "year", "ym", "list"):                                        # the year and the list: beside the column
                    self.assertTrue(b[part]["left"] >= col["right"] and b[part]["right"] <= 927.5 and b[part]["top"] >= 0, (part, b))
                self.assertGreaterEqual(b["year"]["width"], 500, b)
                self.assertTrue(b["yh"]["bottom"] <= b["year"]["top"] + 0.5 and b["year"]["bottom"] <= b["ym"]["top"] + 1 and b["ym"]["bottom"] <= b["list"]["top"] + 1, b)
                self.assertTrue(b["list"]["height"] >= 230 and b["list"]["width"] >= 500 and 400 <= b["list"]["bottom"] <= 412.5, b)
                self.assertTrue(all(r["left"] >= b["list"]["left"] and r["right"] <= b["list"]["right"] for r in b["rows"]), b)
                self.assertTrue(b["sel"]["top"] >= b["list"]["top"] - 0.5 and b["sel"]["bottom"] <= b["list"]["bottom"] + 0.5, b)   # the open session's row, in sight
                self.assertEqual(b["scrolled"][0], 0, b)                                         # by the list's own scroll
                self.assertGreaterEqual(min(b["edit"]["width"], b["edit"]["height"]), 40, b)
                for q, sw, cw in b["widths"]:
                    self.assertLessEqual(sw, cw, (q, b))
        short = self.pick("2026-08-30-older", {"viewport": {"width": 640, "height": 320}, "is_mobile": True, "has_touch": True})
        b = short.evaluate(self.PICKER)                                                          # a shorter phone: six weeks share what there is, over the chips
        self.assertEqual(b["weeks"], 6, b)
        self.assertTrue(all(d["bottom"] <= b["grid"]["bottom"] + 0.5 for d in b["cells"]) and b["grid"]["bottom"] <= b["chips"]["top"] and b["chips"]["bottom"] <= 320.5, b)
        self.assertEqual(b["scrolled"][0], 0, b)
        page = self.pick("2026-09-12-hall", LANDSCAPE)
        page.tap("#pkGrid button.pk-day >> nth=0")                                               # a day is pressed where it is drawn: the 5th's session under the mark
        self.assertTrue(page.evaluate("() => document.querySelector('.pk-row.sel').dataset.s.startsWith('2026-09-05')"))
        page.tap("#session")                                                                     # and the button closes it
        self.assertFalse(page.is_visible("#picker"))
        self.assertEqual(page.get_attribute("#session", "aria-expanded"), "false")

    def test_the_picker_follows_the_phone_as_it_turns(self):
        """An open picker is laid out anew when the phone turns: under the header upright, over the whole screen on
        its side, whichever way it was opened; on its side the status line is not written over it."""
        page = self.pick("2026-09-12-hall", PHONE)
        page.evaluate("() => { $('#status').textContent = 'decoding blackbox in the background, arms appear when done…' }")
        where = "() => ({top: document.getElementById('picker').getBoundingClientRect().top, head: document.querySelector('header').getBoundingClientRect().bottom, month: $('#pkMonth').textContent, " \
                "status: getComputedStyle(document.getElementById('status')).display, hidden: document.getElementById('picker').hidden})"
        for size, side in (((927, 412), True), ((412, 927), False), ((927, 412), True)):
            page.set_viewport_size({"width": size[0], "height": size[1]})
            page.wait_for_function("w => innerWidth === w", arg=size[0])
            page.wait_for_timeout(100)
            w = page.evaluate(where)
            with self.subTest(size=size):
                self.assertEqual((w["month"], w["hidden"]), ("September 2026", False), w)
                if side:
                    self.assertEqual((w["top"], w["status"]), (0, "none"), w)
                else:
                    self.assertAlmostEqual(w["top"], w["head"], delta=1.5, msg=w)
                    self.assertNotEqual(w["status"], "none", w)

    def test_on_its_side_the_form_is_the_upper_half(self):
        """A session's form on its side: alone beside the column (the year, the list and the month go, as upright), the
        date beside its heading and the note beside the place and the tags, so that it ends above the middle of the
        screen's lower half, where a keyboard comes up. Its fields and buttons fit; cancel brings the picker back."""
        s = "2026-09-27-edit"
        page = self.pick(s, LANDSCAPE)
        page.tap(f".pk-row[data-s='{s}'] .pk-edit")
        box = page.evaluate("""() => { const r = e => e.getBoundingClientRect().toJSON(), ed = document.querySelector('.pk-ed');
            return {month: document.getElementById('pkGrid').getBoundingClientRect().height, year: document.getElementById('pkYear').getBoundingClientRect().height, ed: r(ed), head: r(document.querySelector('header')),
                    parts: [...ed.querySelectorAll('input, textarea, button')].map(e => ({id: e.id, ...r(e)})), w: [ed.scrollWidth, ed.clientWidth], focus: document.activeElement.id}; }""")
        ed = box["ed"]
        self.assertEqual((box["month"], box["year"]), (0, 0), box)
        self.assertTrue(ed["left"] >= box["head"]["right"] and ed["right"] <= 927.5 and 0 <= ed["top"] <= 12, box)
        self.assertLessEqual(ed["bottom"], 412 * 0.62, box)
        self.assertLessEqual(box["w"][0], box["w"][1], box)
        for part in box["parts"]:
            self.assertTrue(part["left"] >= ed["left"] and part["right"] <= ed["right"] and part["top"] >= ed["top"] and part["bottom"] <= ed["bottom"], part)
        width = {p["id"]: p["width"] for p in box["parts"]}
        for field in ("pkPlace", "pkTags", "pkNote", "pkDate"):
            self.assertGreaterEqual(width[field], 180, field)
        self.assertAlmostEqual(width["pkPlace"], width["pkNote"], delta=12, msg=box)         # two halves alike
        self.assertAlmostEqual(width["pkDate"], width["pkNote"], delta=1, msg=box)
        for button in ("pkSave", "pkCancel", "pkRename"):
            self.assertGreaterEqual(next(p for p in box["parts"] if p["id"] == button)["height"], 40, button)
        self.assertEqual(box["focus"], "pkPlace", box)                                       # as upright: the place is what is typed first
        page.tap("#pkCancel")
        self.assertTrue(page.is_visible("#pkGrid") and page.is_visible("#pkYear") and page.is_visible(f".pk-row[data-s='{s}']"))

    def test_the_form_on_the_phone(self):
        """On the phone the form has the picker to itself, right under the header wherever its row was in the list:
        the keyboard takes the lower half of the screen. Its fields and buttons fit the width; cancel brings the
        calendar and the list back."""
        s = "2026-09-27-edit"
        page = self.pick(s, PHONE)
        page.tap(f".pk-row[data-s='{s}'] .pk-edit")
        box = page.evaluate("""() => { const r = e => e.getBoundingClientRect().toJSON(), ed = document.querySelector('.pk-ed');
            return {cal: getComputedStyle(document.querySelector('.pk-cal')).display, ed: r(ed), head: r(document.querySelector('header')),
                    parts: [...ed.querySelectorAll('input, textarea, button')].map(e => ({id: e.id, ...r(e)})), w: [ed.scrollWidth, ed.clientWidth]}; }""")
        self.assertEqual(box["cal"], "none", box)
        self.assertLessEqual(box["ed"]["top"], box["head"]["bottom"] + 12, box)
        self.assertLessEqual(box["ed"]["bottom"], 927 * 0.55, box)                       # above where a keyboard comes up
        self.assertLessEqual(box["w"][0], box["w"][1], box)
        for part in box["parts"]:
            self.assertTrue(part["left"] >= box["ed"]["left"] and part["right"] <= box["ed"]["right"], part)
        for field in ("pkPlace", "pkTags", "pkNote", "pkDate"):
            self.assertGreaterEqual(next(p for p in box["parts"] if p["id"] == field)["width"], 250, field)
        for button in ("pkSave", "pkCancel", "pkRename", "pkDelete"):
            self.assertGreaterEqual(next(p for p in box["parts"] if p["id"] == button)["height"], 40, button)
        save, delete = (next(p for p in box["parts"] if p["id"] == b) for b in ("pkSave", "pkDelete"))
        self.assertTrue(delete["top"] >= save["bottom"] and delete["right"] > box["ed"]["right"] - 20, (save, delete))   # not under the thumb that saves
        page.tap("#pkCancel")
        self.assertTrue(page.is_visible(".pk-cal") and page.is_visible(f".pk-row[data-s='{s}']"))

    def tidy_after(self, s):
        """`s` says nothing of itself again after the test, and the places the test made are gone."""
        places = {p["name"] for p in self.api.places()}
        def tidy():
            self.api.describe(s, place=None, tags=[], note="")
            for p in self.api.places():
                if p["name"] not in places:
                    self.api.delete_place(p["name"])
        self.addCleanup(tidy)

    def edit(self, page, s):
        page.click(f".pk-row[data-s='{s}'] .pk-edit")

    def said(self, s):
        d = self.api.load(s)
        return d["place"], d["tags"], d["note"]

    def test_the_form_refused_stores_nothing(self):
        """A date another session has: said in the form, and none of the rest is stored. Cancelled, the row and the
        store are as they were."""
        s = "2026-09-20"                                                                  # at the park; 2026-09-21 is there
        page = self.pick(s)
        self.edit(page, s)
        for field, text in (("#pkPlace", "wood"), ("#pkTags", "calm"), ("#pkNote", "new"), ("#pkDate", "2026-09-21")):
            page.fill(field, text)
        page.click("#pkSave")
        page.wait_for_function("() => $('#pkErr').textContent")
        self.assertEqual(page.inner_text("#pkErr"), "2026-09-21 exists")
        self.assertEqual(self.said(s), ("park", [], ""))
        self.assertNotIn("wood", [p["name"] for p in self.api.places()])
        self.assertEqual(page.evaluate("() => [$('#pkPlace').value, $('#pkNote').value]"), ["wood", "new"])      # what was typed is there to mend
        page.click("#pkCancel")
        self.assertEqual([(r["place"], r["tags"]) for r in self.rows(page) if r["s"] == s], [("park", [])])

    def test_the_form_sends_what_was_changed(self):
        """Only the fields the pilot changed are sent: what another tab stored in the others since the form was drawn
        stays, and a form saved as it was sends nothing."""
        s = "2026-09-27-edit"
        self.tidy_after(s)
        self.api.describe(s, note="first line\nsecond")
        page = self.pick(s)
        page.wait_for_function("() => SESSIONS.find(x => x.session === '2026-09-27-edit').note")
        posts = []
        page.on("request", lambda r: r.method == "POST" and posts.append(r.post_data_json))
        self.edit(page, s)
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertEqual(posts, [])
        self.edit(page, s)
        self.api.describe(s, tags=["elsewhere"], note="from elsewhere")
        page.evaluate("() => loadList()")                                                 # and the list knows, while the form says what it said
        page.fill("#pkPlace", "park")
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertEqual(posts, [{"place": "park"}])
        self.assertEqual(self.said(s), ("park", ["elsewhere"], "from elsewhere"))
        self.assertEqual([(r["place"], r["tags"]) for r in self.rows(page) if r["s"] == s], [("park", ["elsewhere"])])

    def test_a_late_list_does_not_undo_a_save(self):
        """The list asked for when the picker opened, answered after an edit was saved: it is older than the edit,
        and neither the rows nor the next form say what it says."""
        s = "2026-09-27-edit"
        self.tidy_after(s)
        page = self.open(s, now=self.NOW)
        page.evaluate("""() => { const f = window.fetch; let first = true; window.fetch = (...a) => { const r = f(...a);
            if (!first || !String(a[0]).endsWith('/api/sessions')) return r;
            first = false; return r.then(x => new Promise(z => { window.letGo = () => z(x); })); }; }""")
        page.click("#session")
        page.wait_for_function("() => window.letGo")                                      # read by the server, not here yet
        self.edit(page, s)
        page.fill("#pkPlace", "park")
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        row = lambda: next(r["place"] for r in self.rows(page) if r["s"] == s)
        self.assertEqual(row(), "park")
        page.evaluate("async () => { letGo(); await new Promise(z => setTimeout(z, 200)); }")
        self.assertEqual((row(), page.evaluate("() => SESSIONS.find(x => x.session === '2026-09-27-edit').place")), ("park", "park"))

    def test_a_filter_goes_with_the_last_session_that_fits(self):
        """The tag filtered on taken off the only session that had it: its chip is gone, so the filter is too."""
        s = "2026-09-27-edit"
        self.tidy_after(s)
        self.api.describe(s, place="wood", tags=["once"])
        for chip, field in (("[data-tag=once]", "#pkTags"), ("[data-place=wood]", "#pkPlace")):
            page = self.pick("2026-09-12-hall")
            page.click(f"#pkChips {chip}")
            self.edit(page, s)
            page.fill(field, "")
            page.click("#pkSave")
            page.wait_for_function("() => !PK.edit")
            self.assertEqual(page.locator(f"#pkChips {chip}").count(), 0)
            self.assertIn("2026-09-12-hall", [r["s"] for r in self.rows(page)], chip)      # the month again

    def test_a_save_that_fails_says_so(self):
        """No answer, or one that is not acroscope's (a login page, a proxy's error): said in the form, which can be
        saved again."""
        s = "2026-09-27-edit"
        self.tidy_after(s)
        page = self.pick(s)
        self.edit(page, s)
        page.fill("#pkPlace", "park")
        for answer in (lambda r: r.fulfill(status=502, content_type="text/html", body="<html>bad gateway</html>"), lambda r: r.abort()):
            page.route("**/describe", answer)
            page.click("#pkSave")
            page.wait_for_function("() => $('#pkErr').textContent")
            self.assertIn("may not be saved", page.inner_text("#pkErr"))
            page.unroute("**/describe")
            page.evaluate("() => { $('#pkErr').textContent = ''; }")
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertEqual(self.said(s)[0], "park")

    def test_a_save_on_its_way_keeps_to_its_own_form(self):
        """While a save is on its way its form takes nothing else. The picker closed meanwhile, what was refused is
        said all the same, and a form opened since on another session is left alone, by a refusal and by a success."""
        s, other = "2026-09-27-edit", "2026-09-28-redate"
        self.tidy_after(s)
        for place, refused in (("a, b", True), ("park", False)):
            with self.subTest(refused=refused):
                page = self.pick(s)
                said = []
                page.on("dialog", lambda d: (said.append(d.message), d.accept()))
                self.edit(page, s)
                page.fill("#pkPlace", place)
                page.evaluate("""() => { const f = window.fetch; window.fetch = (...a) => { const r = f(...a);
                    return String(a[0]).endsWith('/describe') ? r.then(x => new Promise(z => { window.letGo = () => z(x); })) : r; }; }""")
                page.click("#pkSave")
                page.wait_for_function("() => window.letGo")
                self.assertTrue(page.evaluate("() => document.querySelector('.pk-ed').inert"))
                page.keyboard.press("Escape")
                self.assertTrue(page.is_hidden("#picker"))
                page.click("#session")
                self.edit(page, other)
                page.fill("#pkNote", "being typed")
                page.evaluate("async () => { letGo(); await new Promise(z => setTimeout(z, 400)); }")
                self.assertEqual(page.evaluate("() => [PK.edit, $('#pkNote').value, $('#pkErr').textContent]"), [other, "being typed", ""])
                self.assertEqual(len(said), 1 if refused else 0, said)
                if refused:
                    self.assertIn("without a comma", said[0])
                    self.assertIn(s, said[0])
                self.assertEqual(self.said(s)[0], None if refused else "park")
                self.assertEqual(self.said(other), (None, [], ""))

    def test_a_list_that_fails_keeps_the_last_one(self):
        """The sessions the page has are not gone because the server could not list them just now: they stay, and
        the picker says the list is not fresh. The next answer takes that away."""
        page = self.pick("2026-09-12-hall")
        month = [r["s"] for r in self.rows(page)]
        self.assertTrue(month)
        page.keyboard.press("Escape")
        for bad in (lambda r: r.fulfill(status=500, content_type="application/json", body='{"error": "disk trouble"}'), lambda r: r.abort()):
            page.route("**/api/sessions", bad)
            page.click("#session")
            page.wait_for_selector("#pkList .pk-stale")
            self.assertEqual([r["s"] for r in self.rows(page)], month)
            self.assertNotEqual(page.inner_text("#pkFacts"), "no sessions")
            page.keyboard.press("Escape")
            page.unroute("**/api/sessions")
            page.evaluate("() => loadList()")                                             # a good one between: the next complaint is the next one's
            self.assertIsNone(page.evaluate("() => PK.stale"))
        page.route("**/api/places", lambda r: r.abort())                                  # the places alone: the list is a fresh one
        page.click("#session")
        page.evaluate("() => loadList()")
        self.assertEqual((page.evaluate("() => PK.stale"), page.evaluate("() => PLACES.length > 1")), (None, True))
        self.assertEqual([r["s"] for r in self.rows(page)], month)

    def test_an_open_form_keeps_what_was_typed(self):
        """While a session is edited the calendar, the chips and the other rows wait, as they do on the phone, where
        the form hides them: no press and no arrow key takes the form away with what is typed in it. Cancel gives
        them back."""
        s = "2026-09-27-edit"
        page = self.pick(s)
        self.edit(page, s)
        page.fill("#pkNote", "being typed")
        page.evaluate("() => document.activeElement.blur()")
        for key in ("ArrowLeft", "ArrowRight", "ArrowRight"):
            page.keyboard.press(key)
        for q in ("#pkPrev", "#pkNext", "#pkGrid button.pk-day[data-d='2026-09-12']", "#pkYear i[data-d='2026-03-10']", "#pkYearMonths span[data-m='2']",
                  "#pkChips .pk-chip", ".pk-row[data-s='2026-09-28-redate'] .pk-open", ".pk-row[data-s='2026-09-28-redate'] .pk-edit"):
            box = page.locator(q).first.bounding_box()
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            self.assertEqual(page.evaluate("() => [PK.open, PK.edit, $('#pkNote')?.value, $('#pkMonth').textContent, S.session]"),
                             [True, s, "being typed", "September 2026", s], q)
        page.click("#pkCancel")
        page.click("#pkNext")
        self.assertEqual(page.inner_text("#pkMonth"), "October 2026")
        page.keyboard.press("ArrowLeft")
        page.click(".pk-row[data-s='2026-09-28-redate'] .pk-edit")
        self.assertEqual(page.evaluate("() => PK.edit"), "2026-09-28-redate")

    def test_a_session_that_has_gone_leaves_the_page_alive(self):
        """Another tab renamed the session since the list was read. Its row says so and the one on screen stays,
        with the picker working; so does a reload of the session on screen (the poll while its logs decode). A page
        that could open no session at all still has the picker."""
        s = "2026-09-12-hall"
        gone = lambda r: r.fulfill(status=404, content_type="application/json", body='{"error": "no such session"}')
        page = self.pick(s)
        page.route("**/api/session/2026-09-21", gone)
        page.click(".pk-row[data-s='2026-09-21'] .pk-open")
        page.wait_for_function("() => $('#status').textContent.includes('no such session')")
        self.assertIn("2026-09-21", page.inner_text("#status"))
        self.assertEqual(page.evaluate("() => [S.session, $('#session').dataset.session, localStorage.getItem('acro.session')]"), [s, s, s])
        page.route(f"**/api/session/{s}", gone)
        page.evaluate("() => refreshSession()")
        self.assertEqual(page.evaluate("() => [S.session, S.videos.length]"), [s, 1])
        page.click("#session")
        self.assertTrue(page.is_visible("#picker"))
        page.click(".pk-row[data-s='2026-09-20'] .pk-open")
        page.wait_for_function("() => S.session === '2026-09-20'")
        ctx = self.browser.new_context(**DESKTOP)                                         # the first one a page asks for: nothing on screen
        self.addCleanup(ctx.close)
        page, errors = ctx.new_page(), []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.clock.set_fixed_time(self.NOW)
        page.route("**/api/session/*", gone)
        page.goto(f"{self.url}/?session={s}&m=m01")
        page.wait_for_function("() => $('#status').textContent.includes('no such session')")
        page.unroute("**/api/session/*")
        page.click("#session")
        self.assertEqual(page.inner_text("#pkMonth"), "October 2026")                     # today's month
        page.click(".pk-row[data-s='2026-10-16-two'] .pk-open")
        page.wait_for_function("() => S && S.session === '2026-10-16-two'")
        self.assertEqual(errors, [])

    def test_the_picker_by_keyboard(self):
        """The focus goes into the picker as it opens and back to the button as it closes; it stays on what was
        pressed when a press redraws it, and after a form it is on the row's ✎. The known tags are buttons."""
        s = "2026-09-27-edit"
        self.tidy_after(s)
        page = self.pick("2026-09-12-hall")
        at = lambda: page.evaluate("() => { const e = document.activeElement; return e.id || [e.classList[0], e.dataset.d || e.dataset.place || e.dataset.tag || '', e.closest('[data-s]')?.dataset.s || ''].join('|'); }")
        self.assertEqual(at(), "picker")
        page.keyboard.press("Tab")
        self.assertTrue(page.evaluate("() => $('#picker').contains(document.activeElement) && document.activeElement.id !== 'picker'"))
        for q, want in (("#pkGrid button.pk-day[data-d='2026-09-05']", "pk-day|2026-09-05|"), ("#pkChips [data-place='park']", "pk-chip|park|"), ("#pkChips [data-tag='race-practice']", "pk-chip|race-practice|")):
            page.focus(q)
            page.keyboard.press("Enter")
            self.assertEqual(at(), want)
        page.keyboard.press("Enter")
        page.focus("#pkChips [data-place='park']")
        page.keyboard.press("Enter")
        page.focus("#pkGrid button.pk-day[data-d='2026-09-05']")
        page.keyboard.press("ArrowLeft")                                                  # its day is not in August: still in the picker
        self.assertEqual((page.inner_text("#pkMonth"), at()), ("August 2026", "picker"))
        page.keyboard.press("ArrowRight")
        for button in ("#pkCancel", "#pkSave"):
            page.focus(f".pk-row[data-s='{s}'] .pk-edit")
            page.keyboard.press("Enter")
            self.assertEqual(at(), "pkPlace")
            page.focus(".pk-ed .known [data-t='with-friends']")
            page.keyboard.press("Enter")
            self.assertEqual((page.input_value("#pkTags"), page.get_attribute(".pk-ed .known [data-t='with-friends']", "aria-pressed")), ("with-friends", "true"))
            page.focus(button)
            page.keyboard.press("Enter")
            page.wait_for_function("() => !PK.edit && !PK.saving")
            self.assertEqual(at(), f"small||{s}", button)
        self.assertEqual(self.said(s)[1], ["with-friends"])
        page.keyboard.press("Escape")
        self.assertEqual((page.is_hidden("#picker"), at()), (True, "session"))

    def test_odd_names_in_the_picker(self):
        """A place and a tag are whatever the pilot types: markup is text, a word every object has counts like any
        other, and forty of the widest letters stay inside the picker at both sizes."""
        s = "2026-09-27-edit"
        self.tidy_after(s)
        self.api.describe(s, place="a/b <i>?&", tags=["constructor", "__proto__", "<b>x</b>"], note="<u>one</u>\ntwo")
        page = self.pick(s)
        row = next(r for r in self.rows(page) if r["s"] == s)
        self.assertEqual((row["place"], row["tags"]), ("a/b <i>?&", ["constructor", "__proto__", "<b>x</b>"]))
        self.assertEqual(page.inner_text(f".pk-row[data-s='{s}'] .pk-note"), "<u>one</u>")    # the note's first line
        chips = page.evaluate("() => Object.fromEntries([...document.querySelectorAll('.pk-chip')].map(c => [c.dataset.place || c.dataset.tag, c.querySelector('.n').textContent]).filter(c => c[0] !== '__proto__'))")
        self.assertEqual((chips["a/b <i>?&"], chips["constructor"], chips["<b>x</b>"]), ("1", "1", "1"))
        self.assertEqual(page.inner_text("#pkChips [data-tag='__proto__'] .n"), "1")
        self.assertIn("a/b <i>?&", page.inner_text("#session .lbl"))
        self.edit(page, s)
        self.assertEqual(page.input_value("#pkPlace"), "a/b <i>?&")
        self.api.describe(s, place="W" * 40, tags=["W" * 40, "M" * 40])
        for size in (DESKTOP, PHONE):
            page = self.pick(s, size)
            page.wait_for_function("() => SESSIONS.find(x => x.session === '2026-09-27-edit').tags.length === 2")
            w = page.evaluate("""() => { const inside = (q, box) => { const b = document.querySelector(box).getBoundingClientRect(); return [...document.querySelectorAll(q)].every(e => e.getBoundingClientRect().width <= b.width); };
                return {list: [$('#pkList').scrollWidth, $('#pkList').clientWidth], cal: [document.querySelector('.pk-cal').scrollWidth, document.querySelector('.pk-cal').clientWidth],
                        tags: inside('.pk-tag', '.pk-l1'), chips: inside('.pk-chip', '#pkChips')}; }""")
            self.assertLessEqual(w["list"][0], w["list"][1], w)
            self.assertLessEqual(w["cal"][0], w["cal"][1], w)
            self.assertTrue(w["tags"] and w["chips"], w)

    def test_the_pickers_chips_in_order(self):
        """The places in the pilot's order, then the ones off the list; the tags by how many sessions have them. A
        place off the list keeps its chip and its word, in grey. The picker opens without the filter it closed with."""
        s = "2026-09-27-edit"
        self.tidy_after(s)
        self.api.describe(s, place="attic", tags=["zz", "with-friends"])
        self.api.delete_place("attic")
        page = self.pick(s)
        page.wait_for_selector("#pkChips [data-place='attic']")
        page.wait_for_function("() => !PLACES.some(p => p.name === 'attic')")
        self.assertEqual(page.evaluate("() => [...document.querySelectorAll('#pkChips [data-place]')].map(c => c.dataset.place)"), ["park", "sports hall", "garden", "attic"])
        self.assertEqual(page.evaluate("() => [...document.querySelectorAll('#pkChips [data-tag]')].map(c => c.dataset.tag)"), ["race-practice", "with-friends", "gear-test", "zz"])
        self.assertEqual(page.evaluate("() => getComputedStyle(document.querySelector('#pkChips [data-place=attic] .pdot')).backgroundColor"), self.color(None, page))
        page.click("#pkChips [data-place='park']")
        squares = lambda: page.evaluate("() => ['2026-09-05', '2026-09-12'].map(d => document.querySelector(`#pkYear i[data-d='${d}']`).classList.contains('off'))")
        self.assertEqual(squares(), [False, True])                                       # the year dims what does not fit, like the month
        page.keyboard.press("Escape")
        page.click("#session")
        self.assertEqual((page.locator("#pkChips .on").count(), squares()), (0, [False, False]))

    def test_enter_saves_from_each_field_of_the_picker(self):
        s = "2026-09-27-edit"
        self.tidy_after(s)
        page = self.pick(s)
        for n, field in enumerate(("#pkPlace", "#pkDate", "#pkTags")):
            self.edit(page, s)
            page.fill("#pkTags", f"t{n}")
            page.press(field, "Enter")
            page.wait_for_function("() => !PK.edit && !PK.saving")
            self.assertEqual(self.said(s)[1], [f"t{n}"], field)

    def test_the_pickers_times_and_a_leap_year(self):
        page = self.pick("2026-09-12-hall")
        self.assertEqual(page.evaluate("() => [0, 59, 59.6, 125, 3569, 3600, 7500].map(mins)"), ["0 s", "59 s", "1 min", "2 min", "59 min", "1 h 00", "2 h 05"])
        self.assertEqual(page.evaluate("() => { PK.y = 2028; PK.m = 11; pkRender(); const d = [...document.querySelectorAll('#pkYear i[data-d]')]; return [d.length, d.at(-1).dataset.d]; }"),
                         [366, "2028-12-31"])

    def test_a_save_shows_when_the_list_fails_after_it(self):
        """Stored, and then no list came: the row says what was saved, not what the last list said."""
        s = "2026-09-27-edit"
        self.tidy_after(s)
        page = self.pick(s)
        page.wait_for_function("() => !PK.stale")
        self.edit(page, s)
        page.fill("#pkPlace", "park")
        page.route("**/api/sessions", lambda r: r.fulfill(status=500, content_type="application/json", body='{"error": "disk trouble"}'))
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertEqual(next(r["place"] for r in self.rows(page) if r["s"] == s), "park")
        self.assertEqual(page.evaluate("() => S.place"), "park")

    def test_a_save_whose_answer_is_lost(self):
        """The server stored it and the answer never came: the list read after it holds what was sent, so it is a save
        like any other, the session on screen under its new key in another month too."""
        old, moved = "2026-09-28-redate", "2026-08-30-redate"
        self.addCleanup(lambda: moved in [s["session"] for s in self.api.sessions()] and (self.api.describe(moved, note=""), self.api.rename_session(moved, old)))
        page = self.pick(old)
        page.route("**/describe", lambda r: (r.fetch(), r.abort()))
        self.edit(page, old)
        page.fill("#pkNote", "windy")
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertEqual(self.said(old)[2], "windy")
        self.edit(page, old)
        page.fill("#pkDate", "2026-08-30")
        page.click("#pkSave")
        page.wait_for_function("k => !PK.edit && S.session === k", arg=moved)
        self.assertIn(moved, [r["s"] for r in self.rows(page)])

    def test_a_save_nobody_can_vouch_for(self):
        """No answer and no list after it: the form says it may not be saved, and what it tried is sent again, changed
        back or not. The session gone from the list, moved by another, is not called saved."""
        old, moved, away = "2026-09-28-redate", "2026-09-29-redate", "2026-09-28-elsewhere"
        def tidy():
            for s in (moved, away):
                if s in [x["session"] for x in self.api.sessions()]:
                    self.api.rename_session(s, old)
            self.api.describe(old, note="")
        self.addCleanup(tidy)
        page = self.pick("2026-09-12-hall")
        says = lambda: (page.wait_for_function("() => !PK.saving && $('#pkErr').textContent"), page.inner_text("#pkErr"))[1]
        self.edit(page, old)
        page.fill("#pkNote", "stored")
        page.fill("#pkDate", "2026-09-29")
        page.route("**/describe", lambda r: (r.fetch(), r.abort()))
        page.route("**/api/sessions", lambda r: r.abort())
        page.click("#pkSave")
        self.assertIn("may not be saved", says())
        page.fill("#pkNote", "")                                         # all as the old list still has it: that vouches for nothing
        page.fill("#pkDate", "2026-09-28")
        page.click("#pkSave")
        page.wait_for_function("() => !PK.saving")
        self.assertEqual(page.evaluate("() => PK.edit"), old)
        page.fill("#pkDate", "2026-09-29")
        page.unroute("**/api/sessions")
        page.unroute("**/describe")
        page.fill("#pkNote", "")                                         # as the form was drawn, not as it is stored
        page.click("#pkSave")
        self.assertIn("its key is 2026-09-29-redate now", says())        # its key is another one: the form is on that now
        self.assertEqual(page.evaluate("() => PK.edit"), moved)
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertEqual(self.said(moved)[2], "")
        self.api.rename_session(moved, old)
        page.evaluate("async () => { await loadList(); pkRender(); }")
        self.edit(page, old)
        page.fill("#pkNote", "never sent")
        page.route("**/describe", lambda r: r.abort())
        self.api.rename_session(old, away)
        page.click("#pkSave")
        self.assertIn("may not be saved", says())
        page.click("#pkCancel")
        sent = []
        page.on("request", lambda r: r.url.endswith("/describe") and sent.append(r.post_data_json))
        self.edit(page, "2026-09-27-edit")                               # what was tried is that form's, not the next one's
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertEqual(sent, [])

    def test_a_form_opened_again_while_its_save_is_on_its_way(self):
        """Closed with the save on its way and opened again on the same session: the save's success leaves the new
        form open with what is typed in it. Until then its own save says to wait; after that it is stored, under the
        key the first save gave the session."""
        old, moved = "2026-09-28-redate", "2026-09-29-redate"
        self.addCleanup(lambda: moved in [s["session"] for s in self.api.sessions()] and (self.api.describe(moved, note=""), self.api.rename_session(moved, old)))
        page = self.pick("2026-09-12-hall")
        self.edit(page, old)
        page.fill("#pkDate", "2026-09-29")
        page.evaluate("""() => { const f = window.fetch; let first = true; window.fetch = (...a) => { const r = f(...a);
            if (!first || !String(a[0]).endsWith('/describe')) return r;
            first = false; return r.then(x => new Promise(z => { window.letGo = () => z(x); })); }; }""")
        page.click("#pkSave")
        page.wait_for_function("() => window.letGo")
        page.route("**/api/sessions", lambda r: r.fulfill(status=500, content_type="application/json", body='{"error": "not now"}'))   # the list still has the old key
        page.keyboard.press("Escape")
        page.click("#session")
        self.edit(page, old)
        page.fill("#pkNote", "typed since")
        page.click("#pkSave")
        self.assertIn("on its way", page.inner_text("#pkErr"))
        page.unroute("**/api/sessions")
        page.evaluate("() => letGo()")
        page.wait_for_function("() => !PK.saving")
        self.assertEqual(page.evaluate("() => [PK.edit, $('#pkNote').value, $('#pkDate').value, $('#pkErr').textContent]"), [moved, "typed since", "2026-09-29", ""])
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertEqual(self.said(moved)[2], "typed since")
        self.assertIn(moved, [r["s"] for r in self.rows(page)])

    def test_the_decoding_poll_outlives_an_error(self):
        """While logs decode the page asks again and again. An error or no answer on the way does not end that; the
        session gone does."""
        page = self.open("2026-09-12-hall")
        asks = """async () => { S.arms_pending = ['x.bbl']; clearTimeout(window._poll); window._poll = null; await refreshSession(); const on = window._poll !== null; clearTimeout(window._poll); return on; }"""
        for answer, goes_on in ((lambda r: r.fulfill(status=500, content_type="application/json", body='{"error": "database is locked"}'), True), (lambda r: r.abort(), True),
                                (lambda r: r.fulfill(status=404, content_type="application/json", body='{"error": "2026-09-12-hall: no such session"}'), False)):
            page.route("**/api/session/2026-09-12-hall", answer)
            self.assertEqual(page.evaluate(asks), goes_on)
            page.unroute("**/api/session/2026-09-12-hall")
        self.assertEqual(page.evaluate("() => S.session"), "2026-09-12-hall")

    def test_a_lost_save_is_not_taken_for_a_stored_one(self):
        """No answer, and the list has the session as it was: another case or order is another tag and another note,
        which the server keeps as typed. A tag typed twice is one, as the server stores it."""
        s = "2026-09-27-edit"
        self.tidy_after(s)
        self.api.describe(s, tags=["Windy", "cold"], note="Lost it")
        page = self.pick("2026-09-12-hall")
        page.route("**/describe", lambda r: r.abort())
        for field, text in (("#pkTags", "windy, cold"), ("#pkTags", "cold, Windy"), ("#pkNote", "lost it")):
            self.edit(page, s)
            page.fill(field, text)
            page.click("#pkSave")
            page.wait_for_function("() => !PK.saving")
            self.assertEqual(page.evaluate("() => PK.edit"), s, text)
            self.assertIn("may not be saved", page.inner_text("#pkErr"))
            page.click("#pkCancel")
        self.api.describe(s, place="attic")
        self.api.delete_place("attic")                                    # the word stays, and is spelled as typed: another case is another word
        page.evaluate("async () => { await loadList(); pkRender(); }")
        self.edit(page, s)
        page.fill("#pkPlace", "ATTIC")
        page.click("#pkSave")
        page.wait_for_function("() => !PK.saving")
        self.assertEqual(page.evaluate("() => PK.edit"), s)
        page.click("#pkCancel")
        page.unroute("**/describe")
        page.route("**/describe", lambda r: (r.fetch(), r.abort()))
        self.edit(page, s)
        page.fill("#pkPlace", "PARK")                                     # on the list: stored as the list spells it
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertEqual(self.said(s)[0], "park")
        self.edit(page, s)
        page.fill("#pkPlace", "")                                         # taken off: no list has that
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertIsNone(self.said(s)[0])
        self.edit(page, s)
        page.fill("#pkTags", "Windy, Windy")
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertEqual(page.evaluate("() => ['2026-10-14-a', '2026-10-14', '2026-10-14_x', 'old'].map(n => pkMoved(n, '2026-10-20'))"),
                         ["2026-10-20-a", "2026-10-20", "2026-10-20-2026-10-14_x", "2026-10-20-old"])          # as edits.set_date

    def test_a_form_opened_again_over_a_lost_save(self):
        """The first save's answer and the list after it are lost with its form closed. The form opened since takes
        over what the first one tried, so its own save does not put the old words back."""
        s = "2026-09-27-edit"
        self.tidy_after(s)
        page = self.pick("2026-09-12-hall")
        self.edit(page, s)
        page.fill("#pkNote", "the first one")
        page.evaluate("""() => { const f = window.fetch; let first = true; window.fetch = (...a) => { const r = f(...a);
            if (!first || !String(a[0]).endsWith('/describe')) return r;
            first = false; return r.then(() => new Promise((_, no) => { window.letGo = () => no(new TypeError('gone')); })); }; }""")
        page.click("#pkSave")
        page.wait_for_function("() => window.letGo")
        page.route("**/api/sessions", lambda r: r.abort())
        page.keyboard.press("Escape")
        page.click("#session")
        self.edit(page, s)
        page.fill("#pkPlace", "park")
        page.once("dialog", lambda d: d.accept())
        page.evaluate("() => letGo()")
        page.wait_for_function("() => !PK.saving")
        self.assertEqual(page.evaluate("() => [$('#pkNote').value, $('#pkPlace').value]"), ["the first one", "park"])
        page.unroute("**/api/sessions")
        page.click("#pkSave")
        page.wait_for_function("() => !PK.edit")
        self.assertEqual((self.said(s)[0], self.said(s)[2]), ("park", "the first one"))

    def test_the_form_is_free_again_when_the_moved_session_does_not_load(self):
        old, moved = "2026-09-28-redate", "2026-09-29-redate"
        def back():
            if moved in [s["session"] for s in self.api.sessions()]:
                self.api.describe(moved, note="", date="2026-09-28")
        self.addCleanup(back)
        def moves_only(route):
            self.api.describe(old, date="2026-09-29")
            route.abort()
        for lost in (f"**/api/session/{moved}", f"**/api/session/{moved}/series*"):           # the session, or only its clip's sticks
            back()
            page = self.pick(old)
            self.edit(page, old)
            page.fill("#pkDate", "2026-09-29")
            page.fill("#pkNote", "typed")
            page.route("**/describe", moves_only)
            page.route(lost, lambda r: r.abort())
            page.click("#pkSave")
            page.wait_for_function("() => !PK.saving && $('#pkErr').textContent")
            self.assertEqual(page.evaluate("() => [document.querySelector('.pk-ed').inert, PK.edit, $('#pkNote').value]"), [False, moved, "typed"], lost)
            self.assertIn(f"{moved}: ", page.evaluate("() => $('#status').textContent"), lost)          # not "loading…" for good

    def test_a_moved_session_that_does_not_load(self):
        """The save went well and the session on screen does not load under its new key: the header says so."""
        old, moved = "2026-09-28-redate", "2026-09-29-redate"
        self.addCleanup(lambda: moved in [s["session"] for s in self.api.sessions()] and self.api.rename_session(moved, old))
        page = self.pick(old)
        self.edit(page, old)
        page.fill("#pkDate", "2026-09-29")
        page.route(f"**/api/session/{moved}", lambda r: r.abort())
        page.click("#pkSave")
        page.wait_for_function("() => !PK.saving")
        self.assertIn(f"{moved}: no answer from acroscope", page.inner_text("#status"))
        self.assertIn(moved, [r["s"] for r in self.rows(page)])

    def test_delete_a_clip(self):
        """🗑 asks; cancelled nothing happens, confirmed the clip leaves the list and its file goes to trash/."""
        page = self.open("2026-10-12-del")
        page.once("dialog", lambda d: d.dismiss())
        page.click("[data-rm='2026-10-12_002.mp4']")
        page.wait_for_timeout(300)
        self.assertEqual(len(self.api.load("2026-10-12-del")["videos"]), 2)
        page.once("dialog", lambda d: d.accept())
        page.click("[data-rm='2026-10-12_002.mp4']")
        page.wait_for_function("() => S.videos.length === 1")
        self.assertEqual(page.locator(".clip").count(), 1)
        self.assertEqual([p.name for p in (self.data / "trash").rglob("*.mp4")], ["2026-10-12_002.mp4"])


    # ---- the logs tab: automatch, move, remove -------------------------------------------------------------------

    def logs_session(self, name):
        """A session holding both logs, 001 matched by hand to log A's arm 1."""
        self.api.attach(name, self.LOG_A)
        self.api.attach(name, self.LOG_B)
        self.api.set_match(name, "2026-10-14_001.mp4", self.LOG_A, 1, 5.0)

    def open_logs(self, session, size=DESKTOP):
        page = self.open(session, size)
        if size is PHONE:
            page.click("#mtabs [data-mtab=logs]")
        else:
            page.click("aside .tab[data-tab=logs]")
        return page

    def test_log_automatch_runs_on_the_clips_without_a_match(self):
        """The automatch button on top of the logs runs `automatch <session> --unmatched --write` on the server as a
        job, once however often it is pressed, waits for it, says what it found and reloads the session (the new
        matches, their suggestions)."""
        self.logs_session("2026-10-14-am")
        page = self.open_logs("2026-10-14-am")
        posted = []

        def done(r):                                                  # the job wrote a match meanwhile
            self.api.set_match("2026-10-14-am", "2026-10-14_002.mp4", self.LOG_B, 1, 3.0)
            r.fulfill(json={"done": True, "code": 0, "stderr": "",
                            "stdout": "2026-10-14_002.mp4: 40/50 frames readable, 1 arm runs, 1 matched (written)\n"})
        page.route("**/api/cli", lambda r: (posted.append(r.request.post_data_json), r.fulfill(json={"job": "j1"})))
        page.route("**/api/cli/j1", done)
        page.evaluate("() => { document.getElementById('logsAutomatch').click(); automatchSession(); }")
        page.wait_for_function("() => /1 matched over 1 clip/.test(document.getElementById('status').textContent)")
        self.assertEqual(posted, [{"args": ["automatch", "2026-10-14-am", "--unmatched", "--write"], "async": True}])
        self.assertTrue(page.evaluate("() => S.matches.some(m => m.video === '2026-10-14_002.mp4')"))

    def test_while_automatch_runs(self):
        """While the job runs: 🎯 is disabled and ⇄/🗑 say to wait (nothing is posted), in that session only; the
        other session's buttons work, and the job's end there neither shows A's result nor leaves 🎯 disabled."""
        A, B = "2026-10-14-run-a", "2026-10-14-run-b"
        self.api.attach(A, self.LOG_A)
        self.api.attach(B, self.LOG_A)
        page = self.open_logs(A)
        state, moves, said = {"done": False}, [], []
        page.route("**/api/cli", lambda r: r.fulfill(json={"job": "j3"}))
        page.route("**/api/cli/j3", lambda r: r.fulfill(json={"done": True, "code": 0, "stderr": "", "stdout": "x: 1 matched (written)\n"}
                                                          if state["done"] else {"done": False, "seconds": 3}))
        page.route("**/move-log", lambda r: (moves.append(1), r.continue_()))
        page.on("dialog", lambda d: (said.append(d.message), d.dismiss()))
        page.click("#logsAutomatch")
        self.assertTrue(page.eval_on_selector("#logsAutomatch", "b => b.disabled"))   # at once, not at the next poll
        self.assertEqual(page.eval_on_selector("#logsAutomatch", "b => getComputedStyle(b).opacity"), "0.45")
        page.click(f"[data-lmv='{self.LOG_A}']")
        page.click(f"[data-lrm='{self.LOG_A}']")
        self.assertEqual([m[:20] for m in said], ["automatch is running"] * 2)
        self.assertFalse(page.is_visible("#askbox"))
        self.assertEqual(moves, [])
        page.evaluate(f"() => loadSession({B!r})")
        page.wait_for_function(f"() => S.session === {B!r} && !document.getElementById('logsAutomatch').disabled")
        page.click(f"[data-lrm='{self.LOG_A}']")                       # B's: asks (dismissed), no wait
        self.assertTrue(said[-1].startswith("Take "))
        state["done"] = True
        page.wait_for_timeout(3500)                                   # A's job ends while B is open
        self.assertNotIn("matched", page.text_content("#status"))
        self.assertFalse(page.eval_on_selector("#logsAutomatch", "b => b.disabled"))

    def test_no_automatch_without_a_log(self):
        page = self.open_logs("2026-10-14-nologs")
        self.assertEqual(page.locator("#logsAutomatch").count(), 0)
        self.assertIn("no blackbox file", page.text_content("#logs"))

    def test_log_automatch_says_what_it_left_ambiguous(self):
        """#41: clips the session plan finds ambiguous, with only lengths to go by, get nothing written; 🎯 says how
        many it left for a hand match, also when that is every clip."""
        self.api.attach("2026-10-14-job", self.LOG_A)
        page = self.open_logs("2026-10-14-job")
        amb = "x.mp4: ambiguous in the session plan and only lengths to go by: nothing written, left for a hand match\n"
        answers = iter([{"stdout": "a.mp4: 9/9 frames readable, 1 arm runs, 1 matched (written)\n", "stderr": amb * 2},
                        {"stdout": "", "stderr": amb * 2}])
        page.route("**/api/cli", lambda r: r.fulfill(json={"job": "j9"}))
        page.route("**/api/cli/j9", lambda r: r.fulfill(json={"done": True, "code": 0, **next(answers)}))
        page.click("#logsAutomatch")
        page.wait_for_function("() => /left for a hand match/.test(document.getElementById('status').textContent)")
        self.assertEqual(page.text_content("#status"), "automatch: 1 matched over 1 clip · 2 ambiguous, left for a hand match")
        page.wait_for_function("() => !document.getElementById('logsAutomatch').disabled")
        page.click("#logsAutomatch")
        page.wait_for_function("() => /^automatch: 2 ambiguous/.test(document.getElementById('status').textContent)")
        self.assertEqual(page.text_content("#status"), "automatch: 2 ambiguous, left for a hand match")

    def test_log_automatch_job_gone(self):
        """A job the server does not know (restarted meanwhile): said, and no more polling."""
        self.api.attach("2026-10-14-job", self.LOG_A)
        page = self.open_logs("2026-10-14-job")
        polls = []
        page.route("**/api/cli", lambda r: r.fulfill(json={"job": "j2"}))
        page.route("**/api/cli/j2", lambda r: (polls.append(1), r.fulfill(status=404, json={"error": "no job j2 (finished and fetched, or the server restarted)"})))
        page.click("#logsAutomatch")
        page.wait_for_function("() => /no job j2/.test(document.getElementById('status').textContent)")
        page.wait_for_timeout(3500)
        self.assertEqual(len(polls), 1)
        self.assertFalse(page.eval_on_selector("#logsAutomatch", "b => b.disabled"))

    def test_suggestions_say_why_they_are_missing(self):
        """A match whose log will not decode: the pane says the server's error, not "no blackbox match"."""
        self.logs_session("2026-10-14-logs")
        page = self.open("2026-10-14-logs")
        page.wait_for_function("() => /could not load the suggestions/.test(document.getElementById('sugg').textContent)")

    def test_log_remove_and_move(self):
        """🗑 on a log asks and takes it out of the session with its matches here (the file stays in blackbox/);
        ⇄ moves it to another session, its matches here dropped the same way."""
        self.logs_session("2026-10-14-logs")
        page = self.open_logs("2026-10-14-logs")
        asked = []
        page.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
        page.click(f"[data-lrm='{self.LOG_A}']")
        page.wait_for_timeout(300)
        self.assertIn("1 match to clips here is deleted", asked[0])
        self.assertEqual(len(self.api.load("2026-10-14-logs")["blackbox"]), 2)
        page.once("dialog", lambda d: d.accept())
        page.click(f"[data-lrm='{self.LOG_A}']")
        page.wait_for_function("() => S.blackbox.length === 1 && /taken out of/.test(document.getElementById('status').textContent)")
        s = self.api.load("2026-10-14-logs")
        self.assertEqual((s["blackbox"], s["matches"]), ([self.LOG_B], []))
        page.click(f"[data-lmv='{self.LOG_B}']")
        page.fill("#askInput", "2026-10-14-other")
        page.click("#askOk")
        page.wait_for_function("() => S.blackbox.length === 0 && /moved to 2026-10-14-other/.test(document.getElementById('status').textContent)")
        self.assertEqual(self.api.load("2026-10-14-other")["blackbox"], [self.LOG_B])

    def test_log_download(self):
        """⤓ saves the .bbl from the server under its own name (one with a '#' too, which the link must encode)."""
        self.api.attach("2026-10-14-dl", self.LOG_ODD)
        page = self.open_logs("2026-10-14-dl")
        with page.expect_download() as d:
            page.click(f"[data-ldl='{self.LOG_ODD}']")
        self.assertEqual(d.value.suggested_filename, self.LOG_ODD)   # from the link's download attribute: also a 404's
        self.assertIsNone(d.value.failure())
        self.assertEqual(Path(d.value.path()).read_bytes(), self.ODD_BYTES)

    def test_a_log_whose_file_is_gone(self):
        """No ⤓ for a log the server no longer has; the head says so."""
        (self.data / "blackbox" / "gone.bbl").write_bytes(b"")
        self.api.attach("2026-10-14-gone", "gone.bbl")
        (self.data / "blackbox" / "gone.bbl").unlink()
        page = self.open_logs("2026-10-14-gone")
        self.assertEqual(page.locator("[data-ldl='gone.bbl']").count(), 0)
        self.assertIn("file gone", page.locator("#logs .log").first.inner_text())

    def test_log_move_refuses_a_session_that_does_not_exist(self):
        self.api.attach("2026-10-14-typo-src", self.LOG_A)
        page = self.open_logs("2026-10-14-typo-src")
        said = []
        page.on("dialog", lambda d: (said.append(d.message), d.accept()))
        page.click(f"[data-lmv='{self.LOG_A}']")
        page.fill("#askInput", "2026-10-14-typo")
        page.click("#askOk")
        page.wait_for_timeout(300)
        self.assertIn("no such session", said[0])
        self.assertIn(self.LOG_A, self.api.load("2026-10-14-typo-src")["blackbox"])
        self.assertNotIn("2026-10-14-typo", [s["session"] for s in self.api.sessions()])

    def test_log_buttons_on_the_phone(self):
        """On the phone the buttons are there without a hover and big enough to hit, inside the screen."""
        self.api.attach("2026-10-13-phone", self.LOG_A)
        page = self.open_logs("2026-10-13-phone", PHONE)
        for k in ("logsAutomatch", "lmv", "lrm", "ldl"):
            sel = "#" + k if k == "logsAutomatch" else f"[data-{k}='{self.LOG_A}']"
            b = page.locator(sel).bounding_box()
            self.assertIsNotNone(b, k)
            self.assertGreaterEqual(b["height"], 28, k)
            self.assertLessEqual(b["x"] + b["width"], 412, k)
            self.assertEqual(page.eval_on_selector(sel, "e => getComputedStyle(e).opacity"), "1", k)


if __name__ == "__main__":
    unittest.main()
