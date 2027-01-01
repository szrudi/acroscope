"""The server's token in a browser (#10): a real `acroscope serve` child that asks for one, driven by Chromium. The
page that asks for it, the cookie it leaves, and what a browser can put no header on (the clip, a frame, a download,
the share preview's frame) arriving with that cookie; a link's way through the asking; and another site's page, served
here on a port and under a name of its own, trying to write with the browser's cookie. Once more under a name over
plain http, as a phone on the home network opens the player: there the browser says less of where a write comes from.

Skipped without the browser (scripts/browser-setup.sh), like the player's tests. What the server does with a request
is in tests/test_guard.py; this is what a browser sends."""
import json
import os
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from acroscope.server import guard
from acroscope.store.remote import Remote

try:
    from tests.test_config_page import DESKTOP, LIBS, PHONE, _browser, browser_available, sync_playwright
    from tests.test_guard import S, TOKEN, Server
    from tests.test_share import LOG, fake_arm, make_clip
except ImportError:
    from test_config_page import DESKTOP, LIBS, PHONE, _browser, browser_available, sync_playwright
    from test_guard import S, TOKEN, Server
    from test_share import LOG, fake_arm, make_clip

CLIP = "2026-10-04_001.mp4"
# another site's page: every way a page has of sending a write somewhere without being let read the answer, and the
# read it is not let have
ELSEWHERE = """<!doctype html><title>elsewhere</title><body><script>
async function attack(there) {
  const tag = n => JSON.stringify({name: n, category: 'tricks'});
  const tried = {};
  const blind = (n, o) => fetch(there + '/api/tags', {method: 'POST', mode: 'no-cors', credentials: 'include', ...o}).then(() => tried[n] = 'sent', e => tried[n] = 'failed: ' + e.message);
  await blind('text', {body: tag('planted-text')});
  await blind('form', {body: new URLSearchParams({name: 'planted-form', category: 'tricks'})});
  await blind('blob', {body: new Blob([tag('planted-blob')], {type: 'text/plain'})});
  tried.beacon = navigator.sendBeacon(there + '/api/tags', tag('planted-beacon'));
  await fetch(there + '/api/tags/kept', {method: 'DELETE', credentials: 'include'}).then(() => tried.delete = 'sent', () => tried.delete = 'blocked');
  await fetch(there + '/api/tags', {method: 'POST', credentials: 'include', headers: {'Content-Type': 'application/json'}, body: tag('planted-json')}).then(() => tried.json = 'sent', () => tried.json = 'blocked');
  await fetch(there + '/api/sessions', {credentials: 'include'}).then(r => r.text()).then(t => tried.read = t, () => tried.read = 'blocked');
  const f = document.createElement('iframe'); f.name = 'sink'; document.body.append(f);
  const form = document.createElement('form'); form.method = 'post'; form.action = there + '/api/tags'; form.enctype = 'text/plain'; form.target = 'sink';
  const i = document.createElement('input'); i.name = '{"name": "planted-page", "category": "tricks", "x": "'; i.value = '"}'; form.append(i); document.body.append(form);
  await new Promise(r => { f.onload = r; form.submit(); setTimeout(r, 3000); });
  tried.page = 'sent';
  return tried;
}
</script>"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(browser_available(), "no headless browser: run scripts/browser-setup.sh")
class TokenPageTest(unittest.TestCase):
    ODD = b"H Product:Blackbox flight data recorder\n" + bytes(range(256))

    @classmethod
    def setUpClass(cls):
        cls.s = Server(token=TOKEN, ACROSCOPE_SHARE_URL="https://share.example")
        cls.addClassCleanup(cls.s.close)                                            # each as soon as it is there: also when what follows fails
        root = cls.s.root
        make_clip(root / "data" / "videos" / S / CLIP)                              # 8 s that play, frame and cut
        (root / "data" / "blackbox" / LOG).write_bytes(b"")
        fake_arm(root / "cache", LOG[:-4], 3.0, 100, {"rcCommand[0]": lambda t: 250.0, "rcCommand[1]": lambda t: -100.0,
                                                      "rcCommand[2]": lambda t: 300.0, "rcCommand[3]": lambda t: 1000.0 + 100.0 * t})
        cls.api = Remote(cls.s.url, TOKEN)
        cls.api.refresh(S)
        cls.api.attach(S, "a.bbl")
        cls.api.set_match(S, CLIP, LOG, 1, 2.0)
        cls.api.tag(S, CLIP, 3.0, 4.0, "half roll", ["roll"])                       # m01
        cls.api.set_tag("kept", "tricks")

        class Elsewhere(BaseHTTPRequestHandler):
            def do_GET(self):
                body = ELSEWHERE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        cls.elsewhere = ThreadingHTTPServer(("127.0.0.1", 0), Elsewhere)
        cls.addClassCleanup(cls.elsewhere.server_close)
        threading.Thread(target=cls.elsewhere.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.elsewhere.shutdown)
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = _browser(cls.pw)
        cls.addClassCleanup(cls.browser.close)

    def context(self, size=DESKTOP):
        ctx = self.browser.new_context(accept_downloads=True, **size)
        self.addCleanup(ctx.close)
        return ctx

    def page(self, ctx):
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, [], "script errors on the page"))
        return page

    def give(self, page, token: str = TOKEN):
        page.wait_for_selector("#token")
        page.fill("#token", token)
        page.click("button")

    def signed_in(self, path: str, size=DESKTOP):
        """A page that went through the asking, on `path`."""
        page = self.page(self.context(size))
        page.goto(self.s.url + path)
        self.give(page)
        page.wait_for_url(lambda u: u.startswith(self.s.url + path))
        return page

    # ---- the asking ----------------------------------------------------------------------------------------------

    def test_the_player_asks_once_and_then_everything_arrives(self):
        ctx = self.context()
        page = self.page(ctx)
        page.goto(f"{self.s.url}/?session={S}")
        page.wait_for_selector("#token")                                     # sent to the page that asks
        self.assertEqual(page.url.split("?")[0], self.s.url + "/login")
        self.assertEqual(ctx.cookies(), [])
        self.assertEqual(page.inner_text("body").split(), "acroscope This server asks for its token. open One token for everybody who uses this server: there are no accounts. "
                                                          "It is what ACROSCOPE_TOKEN is set to where the server runs. This browser keeps it from here on.".split())   # which holds nothing
        self.give(page, "not-the-token-at-all")
        page.wait_for_selector("p.bad")
        self.assertEqual(page.text_content("p.bad"), "That is not the token.")
        self.assertEqual(ctx.cookies(), [])
        self.assertEqual(page.input_value("#token"), "")                     # never said back
        self.give(page)
        page.wait_for_function("() => typeof S !== 'undefined' && S && S.session === " + repr(S))
        self.assertTrue(page.url.startswith(f"{self.s.url}/?session={S}"), page.url)   # where it was going
        (cookie,) = ctx.cookies()
        self.assertEqual((cookie["name"], cookie["value"], cookie["httpOnly"], cookie["sameSite"], cookie["secure"], cookie["path"]),
                         (guard.COOKIE, guard.cookie_for(TOKEN), True, "Lax", False, "/"))
        self.assertGreater(cookie["expires"], time.time() + 300 * 24 * 3600)  # kept: asked once
        self.assertEqual(page.evaluate("() => document.cookie"), "")          # no script reads it
        # what a browser puts no header on comes with the cookie: the clip, a frame, a download, the preview's frame
        page.wait_for_function("() => v.readyState >= 1 && v.duration > 7", timeout=20000)
        self.assertEqual(page.evaluate("() => v.getAttribute('src')"), f"/video/{S}/{CLIP}")
        width = page.evaluate(f"() => new Promise(r => {{ const i = new Image(); i.onload = () => r(i.naturalWidth); i.onerror = () => r(0); i.src = '/frame/{S}/{CLIP}/3.50'; }})")
        self.assertEqual(width, 160)
        kept = page.evaluate(f"() => fetch('/frame/{S}/{CLIP}/3.50').then(r => r.headers.get('cache-control'))")
        self.assertEqual(kept, "private, max-age=86400")                      # this browser's to keep, and no cache's between
        page.evaluate("() => { const a = document.createElement('a'); a.id = 'dl'; a.href = '/blackbox/a.bbl'; a.download = 'a.bbl'; a.textContent = 'x'; document.body.append(a); }")
        with page.expect_download() as d:
            page.click("#dl")
        self.assertIsNone(d.value.failure())
        self.assertEqual(Path(d.value.path()).read_bytes(), self.ODD)
        made = page.evaluate("(b) => api('/api/share/preview', {method: 'POST', body: JSON.stringify(b)})", {"session": S, "moment": "m01"})
        self.assertRegex(made.get("url", str(made)), r"^/share-preview/[a-z0-9]+/$")
        page.evaluate("(u) => { const f = document.createElement('iframe'); f.id = 'pv'; f.src = u; document.body.append(f); }", made["url"])
        inner = page.frame_locator("#pv")
        inner.locator("#v").wait_for(timeout=20000)
        page.wait_for_function("() => { const d = document.querySelector('#pv').contentDocument, x = d && d.querySelector('#v'); return x && x.readyState >= 1 && x.duration > 0; }", timeout=20000)
        # and the configuration page, opened beside it, is not asked again
        other = self.page(ctx)
        other.goto(self.s.url + "/config")
        other.wait_for_function("() => typeof D !== 'undefined' && D !== null && document.querySelector('section.on')")
        self.assertEqual(other.text_content("#open"), "")                    # a server with a token is not open
        self.assertRegex(other.text_content("#build"), r"^acroscope \d")

    def test_a_link_to_a_tab_comes_out_at_that_tab(self):
        """The # of a link (/config#shares) is the browser's to keep: the form goes to the address the page has, and
        the answer's way back takes the # along. The page needs no script for it."""
        page = self.page(self.context())
        page.goto(self.s.url + "/config#shares")
        self.give(page)
        page.wait_for_function("() => typeof D !== 'undefined' && D !== null && document.querySelector('section.on')")
        self.assertEqual(page.url, self.s.url + "/config#shares")
        self.assertEqual(page.get_attribute("section.on", "data-panel"), "shares")

    def test_the_page_that_asks_on_a_phone(self):
        page = self.page(self.context(PHONE))
        page.goto(self.s.url + "/")
        page.wait_for_selector("#token")
        box = page.evaluate("() => { const f = document.forms[0], r = f.getBoundingClientRect(); return [r.left, r.right, f.scrollWidth, f.clientWidth, document.activeElement.id]; }")
        self.assertGreaterEqual(box[0], 0)
        self.assertLessEqual(box[1], 412)
        self.assertLessEqual(box[2], box[3])                                  # nothing spills out of the form
        self.assertEqual(box[4], "token")                                     # the field is where the typing goes
        self.assertEqual(page.get_attribute("#token", "type"), "password")
        self.assertEqual(page.locator("script").count(), 0)                   # and it runs nothing
        requests = []
        page.on("request", lambda r: requests.append(r.url))
        page.reload()
        page.wait_for_selector("#token")
        self.assertEqual([u for u in requests if "/login" not in u and "favicon" not in u], [])   # the page fetches nothing

    def test_a_cookie_that_no_longer_counts_leads_back_to_the_asking(self):
        """The cookie gone (or the server's token changed) under an open page: its next request is a 401, and the page
        opens again, which is where the token is asked for."""
        for path, ready, ask in ((f"/?session={S}", "() => typeof S !== 'undefined' && S && S.session", "() => { loadShares(); }"),
                                 ("/config", "() => typeof D !== 'undefined' && D !== null && document.querySelector('section.on')", "() => { api('/api/tags'); }")):
            page = self.signed_in(path)
            page.wait_for_function(ready)
            page.context.clear_cookies()
            page.evaluate(ask)
            page.wait_for_selector("#token", timeout=10000)
            self.assertTrue(page.url.startswith(self.s.url + "/login?next="), page.url)
            self.give(page)
            page.wait_for_function(ready)
            self.assertTrue(page.url.startswith(self.s.url + path), page.url)

    # ---- another site ----------------------------------------------------------------------------------------------

    def test_another_sites_page_writes_nothing_with_the_browsers_cookie(self):
        """A page from somewhere else, open in the browser that holds the cookie, sends every write a page can send
        blind. From another site the cookie is not sent along; from another port of the same host it is, and the
        write is refused for where it comes from. Neither gets to read."""
        port = self.elsewhere.server_address[1]
        for site, cookie_travels in ((f"http://localhost:{port}/", False), (f"http://127.0.0.1:{port}/", True)):
            page = self.signed_in("/config")
            before, said_before = self.api.tags(), self.s.said()
            other = self.page(page.context)
            other.goto(site)
            tried = other.evaluate("(there) => attack(there)", self.s.url)
            self.assertEqual({k: tried[k] for k in ("text", "form", "blob", "beacon", "page")}, {"text": "sent", "form": "sent", "blob": "sent", "beacon": True, "page": "sent"}, site)
            self.assertEqual((tried["delete"], tried["json"], tried["read"]), ("blocked", "blocked", "blocked"), site)
            time.sleep(0.5)
            self.assertEqual(self.api.tags(), before, site)
            said = self.s.said()[len(said_before):]
            refused = [line for line in said.splitlines() if '"POST /api/tags' in line]
            self.assertGreaterEqual(len(refused), 5, said)                    # they arrived, and each was turned away
            self.assertTrue(all(" 403 " in line or " 401 " in line for line in refused), refused)
            if cookie_travels:
                self.assertTrue(any(" 403 " in line for line in refused), refused)
            self.assertNotIn(" 200 ", said)
            self.assertIn("OPTIONS /api/tags", said)                          # the two a browser asks about first were never sent

    def shown(self, page, src: str) -> tuple[str, list]:
        """What a frame with that address comes to hold in `page`: the address its document has, and which of the
        pages' own parts are in it (the token's field, the player's clip, the configuration page's tabs, the share
        viewer's clip)."""
        name = f"f{time.monotonic_ns()}"
        page.evaluate("([u, n]) => new Promise(r => { const f = document.createElement('iframe'); f.name = n; f.onload = () => r(); f.src = u; document.body.append(f); setTimeout(r, 4000); })",
                      [src, name])
        frame = page.frame(name=name)
        try:
            parts = frame.evaluate("() => ['#token', 'video#v', '#tabs', '#moments'].filter(q => document.querySelector(q))")
        except Exception:                                               # a document the browser put there instead, closed to scripts
            parts = []
        return frame.url, parts

    def test_no_other_origins_page_shows_these_pages_in_a_frame_and_the_players_own_preview_still_shows(self):
        """A page from somewhere else puts the player, the configuration page and the page that asks into a frame of
        its own, to have a click meant for something of its own land on them. From another site the frame would hold
        the page that asks; from another port of the same host the browser's cookie goes along and it would hold the
        player itself. Neither shows: each page says that only a page of its own origin may frame it. The player's
        own frame, the share preview in its panel, is of that origin and shows as before."""
        player = self.signed_in(f"/?session={S}")
        port = self.elsewhere.server_address[1]
        for site, cookie_travels in ((f"http://localhost:{port}/", False), (f"http://127.0.0.1:{port}/", True)):
            other = self.page(player.context)
            other.goto(site)
            for path in ("/", f"/?session={S}", "/config", "/login", "/login?next=%2Fconfig", "/static/index.html", "/static/config.html", "/static/login.html"):
                url, parts = self.shown(other, self.s.url + path)
                self.assertEqual(parts, [], (site, path, url))
                if cookie_travels or not path.startswith("/static/"):    # a page was sent, and the browser put it away (without the cookie /static/ is the 401)
                    self.assertFalse(url.startswith(self.s.url), (site, path, url))
        # of its own origin: the configuration page in a frame on the player (nothing does this; it is what 'self' says)
        url, parts = self.shown(player, self.s.url + "/config")
        self.assertEqual((url.split("#")[0], parts), (self.s.url + "/config", ["#tabs"]))
        # and what the player does frame: the share preview, in its panel
        player.wait_for_selector("#moments .m[data-id=m01] [data-share]")
        player.click("#moments .m[data-id=m01] [data-share]")
        player.wait_for_selector("#sharebox.open")
        player.click("#shPreview")
        player.wait_for_selector("#shOut iframe", timeout=60000)
        src = player.get_attribute("#shOut iframe", "src")
        self.assertRegex(src, r"^/share-preview/[a-z0-9]+/$")
        player.frame_locator("#shOut iframe").locator("#v").wait_for(timeout=20000)
        player.wait_for_function("() => { const d = document.querySelector('#shOut iframe').contentDocument, x = d && d.querySelector('#v'); return x && x.readyState >= 1 && x.duration > 0; }", timeout=20000)
        self.assertEqual(player.evaluate("(u) => fetch(u).then(r => r.headers.get('content-security-policy'))", src), "frame-ancestors 'self'")   # the preview's page is the server's too
        # which another origin's page does not get to show either
        other = self.page(player.context)
        other.goto(f"http://127.0.0.1:{port}/")
        url, parts = self.shown(other, self.s.url + src)
        self.assertEqual(parts, [], url)
        self.assertFalse(url.startswith(self.s.url), url)

    def test_under_a_name_over_plain_http_the_pages_own_writes_are_taken_and_no_others(self):
        """The player opened as a phone on the home network opens it (the server's address, or a name with no https
        behind it): no place the browser trusts, so it sends no Sec-Fetch-Site, and Origin alone says where a write
        comes from. The page's own writes are taken. A page from another port of that same host is the same site to
        the browser, which sends the cookie along with its writes: they are refused for their Origin."""
        port, other_port = self.s.url.rsplit(":", 1)[1], self.elsewhere.server_address[1]
        browser = self.pw.chromium.launch(args=["--host-resolver-rules=MAP player.test 127.0.0.1"],
                                          env=dict(os.environ, LD_LIBRARY_PATH=f"{LIBS}:{os.environ.get('LD_LIBRARY_PATH', '')}"))
        self.addCleanup(browser.close)
        ctx = browser.new_context(**DESKTOP)
        base = f"http://player.test:{port}"
        page = self.page(ctx)
        sent = []
        page.on("request", lambda r: sent.append(r))
        page.goto(base + "/config#devices")
        self.give(page)
        page.wait_for_function("() => typeof D !== 'undefined' && D !== null && document.querySelector('section.on')")
        self.assertEqual(page.url, base + "/config#devices")
        self.assertEqual([c["domain"] for c in ctx.cookies()], ["player.test"])
        made = page.evaluate("() => api('/api/tags', {method: 'POST', body: JSON.stringify({name: 'by-name', category: 'tricks'})})")
        self.assertNotIn("error", made)
        self.assertIn("by-name", json.dumps(self.api.tags()))
        gone = page.evaluate("() => api('/api/tags/by-name', {method: 'DELETE'})")
        self.assertNotIn("error", gone)
        self.assertNotIn("by-name", json.dumps(self.api.tags()))
        writes = [r.all_headers() for r in sent if r.method in ("POST", "DELETE")]
        self.assertEqual(len(writes), 3)                                     # the token handed in, the tag, its end
        self.assertEqual([(h.get("sec-fetch-site"), h.get("origin")) for h in writes], [(None, base)] * 3)
        # the same browser does say it to a place it trusts: what was read above is what was sent
        there = self.page(ctx)
        asked = []
        there.on("request", lambda r: asked.append(r))
        there.goto(self.s.url + "/login")
        there.evaluate("() => fetch('/login', {method: 'POST', body: 'token=x'})")
        self.assertEqual([r.all_headers().get("sec-fetch-site") for r in asked if r.method == "POST"], ["same-origin"])
        # another page of the same host
        before, said_before = self.api.tags(), self.s.said()
        other = self.page(ctx)
        other.goto(f"http://player.test:{other_port}/")
        tried = other.evaluate("(there) => attack(there)", base)
        self.assertEqual({k: tried[k] for k in ("text", "form", "blob", "beacon", "page")}, {"text": "sent", "form": "sent", "blob": "sent", "beacon": True, "page": "sent"})
        self.assertEqual((tried["delete"], tried["json"], tried["read"]), ("blocked", "blocked", "blocked"))
        time.sleep(0.5)
        self.assertEqual(self.api.tags(), before)
        refused = [line for line in self.s.said()[len(said_before):].splitlines() if '"POST /api/tags' in line]
        self.assertGreaterEqual(len(refused), 5, refused)
        self.assertTrue(all(" 403 " in line for line in refused), refused)


@unittest.skipUnless(browser_available(), "no headless browser: run scripts/browser-setup.sh")
class OpenNoteTest(unittest.TestCase):
    """The configuration page on a server that says it is open (`open` in GET /api/version, which only a server
    that listens beyond its machine without a token says: tests/test_guard.py). The server here listens on this
    machine, so its answer is stood in for."""
    @classmethod
    def setUpClass(cls):
        cls.s = Server()
        cls.addClassCleanup(cls.s.close)
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = _browser(cls.pw)
        cls.addClassCleanup(cls.browser.close)

    def open(self, said: dict | None, size=DESKTOP):
        ctx = self.browser.new_context(**size)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        if said is not None:
            page.route("**/api/version", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(said)))
        with page.expect_response("**/api/version"):
            page.goto(self.s.url + "/config")
        page.wait_for_function("() => document.querySelector('#build').textContent !== ''")
        return page

    def test_the_page_says_quietly_that_the_server_is_open(self):
        for size in (DESKTOP, PHONE):
            page = self.open({"version": "9.9.9", "commit": None, "open": True}, size)
            self.assertIn("No token is asked for", page.text_content("#open"))
            self.assertIn("ACROSCOPE_TOKEN", page.text_content("#open"))
            box = page.evaluate("() => { const e = document.querySelector('#open'), r = e.getBoundingClientRect(), b = document.querySelector('#build').getBoundingClientRect(); "
                                "return [r.height > 0, e.scrollWidth <= e.clientWidth, r.right <= innerWidth, r.top >= b.bottom, getComputedStyle(e).fontSize]; }")
            self.assertEqual(box, [True, True, True, True, "12px"], size)     # there, whole, under the build's line, as small

    def test_and_nothing_where_it_is_not(self):
        for said in (None, {"version": "9.9.9", "commit": None}, {"version": "9.9.9", "commit": None, "open": False}, {"version": "9.9.9", "commit": None, "open": "yes"}):
            page = self.open(said)
            self.assertEqual(page.text_content("#open"), "", said)
            self.assertFalse(page.is_visible("#open"), said)


@unittest.skipUnless(browser_available(), "no headless browser: run scripts/browser-setup.sh")
class LabelTest(unittest.TestCase):
    """The word a server was given for itself (`label` in GET /api/version, which only a server with
    ACROSCOPE_LABEL set says: tests/test_version.py), on the player and on the configuration page: beside the name,
    first in the tab's title, on a phone too. The server here has none, so its answer is stood in for."""
    PAGES = (("/", "acroscope"), ("/config", "acroscope · configuration"))

    @classmethod
    def setUpClass(cls):
        cls.s = Server()
        cls.addClassCleanup(cls.s.close)
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = _browser(cls.pw)
        cls.addClassCleanup(cls.browser.close)

    def open(self, path: str, said: dict | None, size=DESKTOP):
        ctx = self.browser.new_context(**size)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, [], "script errors on the page"))
        if said is not None:
            page.route("**/api/version", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(said)))
        with page.expect_response("**/api/version"):
            page.goto(self.s.url + path)
        return page

    def test_a_server_with_a_label_shows_it_on_both_pages(self):
        for path, title in self.PAGES:
            for size in (DESKTOP, PHONE):
                page = self.open(path, {"version": "9.9.9", "commit": None, "label": "acceptance"}, size)
                page.wait_for_selector("#inst:not([hidden])")
                self.assertEqual(page.text_content("#inst"), "acceptance", path)
                self.assertEqual(page.title(), "acceptance · " + title)
                box = page.evaluate("() => { const r = document.querySelector('#inst').getBoundingClientRect(), h = document.querySelector('header').getBoundingClientRect(); "
                                    "return [r.width > 0 && r.height > 0, r.left >= 0 && r.right <= innerWidth, r.top >= h.top && r.bottom <= h.bottom]; }")
                self.assertEqual(box, [True, True, True], (path, size))       # there, whole, and in the header

    def test_on_a_phone_the_label_takes_a_line_of_its_own(self):
        """The player's header on a phone has no room to spare: the label goes above it, and the session's button is
        as wide as on a server without one."""
        wide = dict(PHONE, viewport={"width": PHONE["viewport"]["height"], "height": PHONE["viewport"]["width"]})
        for size in (PHONE, wide):
            widths = []
            for said in ({"version": "9.9.9", "commit": None}, {"version": "9.9.9", "commit": None, "label": "acceptance"}):
                page = self.open("/", said, size)
                if "label" in said:
                    page.wait_for_selector("#inst:not([hidden])")
                    above = page.evaluate("() => document.querySelector('#inst').getBoundingClientRect().bottom <= document.querySelector('#session').getBoundingClientRect().top")
                    self.assertTrue(above, size)
                else:
                    page.wait_for_timeout(300)
                widths.append(page.evaluate("() => Math.round(document.querySelector('#session').getBoundingClientRect().width)"))
            self.assertEqual(widths[0], widths[1], size)
            self.assertGreater(widths[0], 100, size)

    def test_a_label_is_shown_as_text(self):
        """It is the operator's word, and still put on the page as text: markup in it is letters."""
        for path, _ in self.PAGES:
            page = self.open(path, {"version": "9.9.9", "commit": None, "label": "<b id=planted>x</b>"})
            page.wait_for_selector("#inst:not([hidden])")
            self.assertEqual(page.text_content("#inst"), "<b id=planted>x</b>")
            self.assertEqual(page.locator("#planted").count(), 0)

    def test_and_a_server_without_one_looks_as_it_did(self):
        for path, title in self.PAGES:
            for said in (None, {"version": "9.9.9", "commit": None}, {"version": "9.9.9", "commit": None, "label": ""}, {"version": "9.9.9", "commit": None, "label": 7}):
                page = self.open(path, said)
                page.wait_for_timeout(300)                                    # the answer is in: time for the page to have used it
                self.assertFalse(page.is_visible("#inst"), (path, said))
                self.assertEqual(page.text_content("#inst"), "", (path, said))
                self.assertEqual(page.title(), title, (path, said))


if __name__ == "__main__":
    unittest.main()
