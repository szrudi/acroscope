"""Who the server answers (#10): the token (`ACROSCOPE_TOKEN`) asked of every request, the write another site's page
sends, the name a server on its own machine is not asked under, and what `serve` says at its start.

Real `acroscope serve` children on scratch data dirs for the server with a token and for the one that listens on its
own machine alone; the handler in this process for the one that listens beyond it (a test opens no port to the
network). The routes are read off the handler's source, so one added later is asked for here without being named."""
import ast
import inspect
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from acroscope import cli, server
from acroscope.server import guard
from acroscope.store import sessions
from acroscope.store.db import Db
from acroscope.store.remote import Remote, RemoteError


TOKEN = "the-tests-own-token-71c0e5"
S = "2026-10-04-motor-jitter-testing"
METHODS = ("GET", "HEAD", "POST", "DELETE", "PATCH", "OPTIONS")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """An `acroscope serve` child on a scratch data dir with one session, one clip (no picture), one log and one file
    in the cache. Everything it says is kept, for the tests that read it."""
    def __init__(self, token: str | None = None, host: str | None = "127.0.0.1", **env):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "data" / "videos" / S).mkdir(parents=True)
        (self.root / "data" / "videos" / S / "2026-10-04_001.mp4").write_bytes(b"not a picture, but a file")
        (self.root / "data" / "blackbox").mkdir()
        (self.root / "data" / "blackbox" / "a.bbl").write_bytes(b"H Product:Blackbox flight data recorder\n" + bytes(range(256)))
        (self.root / "cache").mkdir()
        (self.root / "cache" / "made.txt").write_text("a file a command made")
        (self.root / "fonts").mkdir()
        self.port = free_port()
        self.env = dict(os.environ, ACROSCOPE_DB=str(self.root / "t.db"), ACROSCOPE_DATA=str(self.root / "data"), ACROSCOPE_CACHE=str(self.root / "cache"),
                        ACROSCOPE_URL="", ACROSCOPE_FONTS=str(self.root / "fonts"), **env)
        self.env.pop("ACROSCOPE_TOKEN", None)
        if token is not None:
            self.env["ACROSCOPE_TOKEN"] = token
        self.out = open(self.root / "said.txt", "w+")
        self.proc = subprocess.Popen([sys.executable, "-m", "acroscope.cli", "serve", "--port", str(self.port), "--no-warm", *(["--host", host] if host else [])],
                                     env=self.env, stdout=self.out, stderr=subprocess.STDOUT)
        self.url = f"http://127.0.0.1:{self.port}"
        for _ in range(200):
            if self.proc.poll() is not None:
                break
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
                return
            except OSError:
                threading.Event().wait(0.05)
        said = self.said()
        self.close()
        raise RuntimeError(f"server did not come up: {said}")

    def said(self) -> str:
        self.out.flush()
        return (self.root / "said.txt").read_text()

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(5)
        self.out.close()
        self.tmp.cleanup()

    def ask(self, method: str, path: str, headers: dict | None = None, body: bytes | None = None) -> tuple[int, dict, bytes]:
        return ask(self.port, method, path, headers, body)


def ask(port: int, method: str, path: str, headers: dict | None = None, body: bytes | None = None) -> tuple[int, dict, bytes]:
    """One request on a connection of its own: (status, headers by lower-case name, body). A `Host` among the headers
    is the one sent."""
    c = __import__("http.client").client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        c.close()


def raw(port: int, request: bytes) -> bytes:
    """Bytes as they are, for what no client library sends; the whole answer, to the connection's end."""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(request)
        s.shutdown(socket.SHUT_WR)
        out = b""
        while chunk := s.recv(65536):
            out += chunk
        return out


def bearer(token: str = TOKEN) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ---- the routes, read off the source ------------------------------------------------------------------------------

def _strs(node) -> list[str] | None:
    """The strings of a list or tuple of string constants, or of one constant."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple)) and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
        return [e.value for e in node.elts]
    return None


def routes() -> dict[str, set[str]]:
    """Paths to ask for, per method, for every route the handler has: read off what its source compares `parts` with
    (`parts == [...]`, `parts[:2] == [...]`, `parts[3] == "..."`, a name `parts[3]` was given). A head that goes on
    (`parts[:2] == ["api", "session"]`) is asked for at every length to five segments and with every word the function
    looks for at a later place. `_get`, `_post` and `_delete` hold their own methods' routes; what any other method of
    the handler compares is asked for with every method."""
    tree = ast.parse(Path(server.__file__).read_text())
    handler = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Handler")
    own = {"_get": ("GET", "HEAD"), "_post": ("POST",), "_delete": ("DELETE",)}
    found = {m: set() for m in METHODS}
    for fn in (n for n in handler.body if isinstance(n, ast.FunctionDef)):
        alias = {}                                             # name, what = parts[2], parts[3]
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Tuple) and isinstance(n.value, ast.Tuple):
                for t, v in zip(n.targets[0].elts, n.value.elts):
                    if isinstance(t, ast.Name) and isinstance(v, ast.Subscript) and getattr(v.value, "id", None) == "parts" \
                            and isinstance(v.slice, ast.Constant):
                        alias[t.id] = v.slice.value

        def place(node):
            """('all',), ('to', n) for parts[:n], ('at', i) for parts[i] or a name given it; None for anything else."""
            if isinstance(node, ast.Name):
                return ("all",) if node.id == "parts" else ("at", alias[node.id]) if node.id in alias else None
            if isinstance(node, ast.Subscript) and getattr(node.value, "id", None) == "parts":
                if isinstance(node.slice, ast.Slice) and node.slice.lower is None and isinstance(node.slice.upper, ast.Constant):
                    return ("to", node.slice.upper.value)
                if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int):
                    return ("at", node.slice.value)
            return None

        exact, heads, words = set(), set(), set()
        for n in ast.walk(fn):
            if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not) and getattr(n.operand, "id", None) == "parts":
                exact.add(())
            if not isinstance(n, ast.Compare):
                continue
            where = place(n.left)
            for op, right in zip(n.ops, n.comparators):
                if where is None:
                    continue
                several = isinstance(op, (ast.In, ast.NotIn)) and isinstance(right, (ast.List, ast.Tuple))
                for one in right.elts if several else [right]:
                    lits = _strs(one)
                    if lits is None:
                        continue
                    if where == ("all",) and isinstance(one, (ast.List, ast.Tuple)):
                        exact.add(tuple(lits))
                    elif where[0] == "to" and isinstance(one, (ast.List, ast.Tuple)):
                        heads.add(tuple(lits))
                    elif where[0] == "at":
                        words |= {(where[1], w) for w in lits}
        heads |= {(w,) for i, w in words if i == 0}
        paths = set()
        for e in exact:
            paths |= {e, e + ("x",)}
        for h in heads:
            paths |= {h + ("x",) * k for k in range(6 - len(h))}
            for i, w in words:
                if i >= len(h):
                    p = h + ("x",) * (i - len(h)) + (w,)
                    paths |= {p, p + ("x",)}
        for m in own.get(fn.name, METHODS):
            found[m] |= {"/" + "/".join(urllib.parse.quote(seg, safe="") for seg in p) for p in paths}
    return found


def let_in(method: str, path: str) -> str | None:
    """The short list: what a request without the token gets something other than the token's 401 for, and why."""
    if path == "/drop" or path.startswith("/drop/"):
        return "the drop asks for a paired device's token itself"
    if path == "/login" and method in ("GET", "HEAD", "POST"):
        return "the page that asks for the token"
    if path in ("/", "/config") and method in ("GET", "HEAD"):
        return "sent to the page that asks for the token"
    return None


class RoutesReadTest(unittest.TestCase):
    def test_the_reading_finds_the_routes(self):
        """The reading itself: routes of every kind are among what it finds (a handler written another way would
        leave the tests below asking for nothing)."""
        found = routes()
        self.assertLessEqual({"/", "/config", "/api/sessions", "/video/x/x", "/frame/x/x/x", "/blackbox/x", "/static/x", "/static/x/x", "/share-preview/x/x",
                              "/api/file", "/api/cli/x", "/api/bin/x/play", "/api/session/x", "/api/session/x/data", "/api/session/x/metrics", "/api/tricks/export",
                              "/api/version", "/api/store", "/api/devices", "/api/shares"}, found["GET"])
        self.assertEqual(found["GET"], found["HEAD"])
        self.assertLessEqual({"/api/cli", "/api/scan", "/api/import", "/api/devices", "/api/session/x/moment", "/api/session/x/purge", "/api/session/x/merge",
                              "/api/session/x/refresh", "/api/share", "/api/share/preview", "/api/bin/x/restore", "/api/inbox/x/retry", "/api/tricks/layer",
                              "/api/osd/doc", "/api/tags", "/api/places"}, found["POST"])
        self.assertLessEqual({"/api/session/x", "/api/session/x/clip", "/api/session/x/match", "/api/session/x/moment/x", "/api/share/x", "/api/share/preview/x",
                              "/api/devices/x", "/api/tags/x", "/api/tricks/layer"}, found["DELETE"])
        for m in METHODS:
            self.assertLessEqual({"/login", "/drop", "/drop/x"}, found[m], m)     # what the door itself looks for, under every method
        self.assertGreater(sum(map(len, found.values())), 400)

    def test_every_method_comes_in_through_the_one_door(self):
        """Every `do_*` the handler has is the door, and the routes are behind it: a method added with a function of
        its own would be a way past the checks."""
        doors = {n: getattr(server.Handler, n) for n in dir(server.Handler) if n.startswith("do_")}
        self.assertEqual(sorted(doors), sorted("do_" + m for m in METHODS))
        for name, f in doors.items():
            self.assertIs(f, server.Handler._door, name)
        src = inspect.getsource(server.Handler._door)
        self.assertLess(src.index("self._drop()"), src.index("self._get"))
        self.assertLess(src.index("self._kept_out()"), src.index("self._get"))
        # and the door itself answers nothing by its address: routes() reads what is compared with `parts`, so a
        # route decided another way in front of the routes would be one no test here asks for
        self.assertNotRegex(src, r"self\.path|parts|urlparse|_json|_file")
        kept = inspect.getsource(server.Handler._kept_out)
        self.assertEqual(kept.count("self.path"), 2, "the address is read into `parts` once, and sent along to /login once")
        self.assertEqual(len(re.findall(r"\bparts\b", kept)), 3, "`parts` is made once and compared twice: with /login, and with the two pages")


# ---- a server with a token ----------------------------------------------------------------------------------------

class TokenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Server(token=TOKEN)
        cls.addClassCleanup(cls.s.close)                                 # also when what follows here fails
        cls.api = Remote(cls.s.url, TOKEN)
        cls.api.refresh(S, probe_videos=False)
        cls.api.attach(S, "a.bbl")
        cls.api.set_tag("kept", "tricks")

    def held(self) -> tuple:
        """What the server holds, as far as a stray write here could change it."""
        return (self.api.sessions(), self.api.load(S), self.api.tags(), self.api.devices(), self.api.places(), self.api.setting("tricks"),
                sorted(p.name for p in (self.s.root / "data" / "videos" / S).iterdir()))

    def login(self) -> dict:
        """The cookie the page that asks hands out for the token, as a header to send."""
        status, h, _ = self.s.ask("POST", "/login", {"Content-Type": "application/x-www-form-urlencoded"}, f"token={TOKEN}".encode())
        self.assertEqual(status, 303)
        return {"Cookie": h["set-cookie"].split(";")[0]}

    def test_every_route_asks_for_the_token(self):
        """Without the token every route the handler has, under every method, is a 401 that says nothing but that,
        and nothing happens; but for the short list."""
        before, asked = self.held(), 0
        for method, paths in routes().items():
            for path in sorted(paths):
                if let_in(method, path):
                    continue
                status, h, body = self.s.ask(method, path, body=b'{"name": "x", "category": "tricks"}' if method in ("POST", "PATCH") else None)
                self.assertEqual((status, h.get("www-authenticate"), h.get("connection")), (401, "Bearer", "close"), (method, path))
                self.assertEqual(h.get("set-cookie"), None, (method, path))
                if method == "HEAD":
                    self.assertEqual(body, b"", path)
                else:
                    self.assertEqual(list(json.loads(body)), ["error"], (method, path))
                    self.assertIn("ACROSCOPE_TOKEN", json.loads(body)["error"])
                asked += 1
        self.assertGreater(asked, 400)
        self.assertEqual(self.held(), before)

    def test_the_token_opens_every_route(self):
        """With it, as the CLI sends it or as the browser keeps it, no read is refused: each route answers for itself
        (a 404 for a session named x is the route's own)."""
        cookie = self.login()
        opened = 0
        for path in sorted(routes()["GET"]):
            if let_in("GET", path) and path not in ("/", "/config"):
                continue
            for how in (bearer(), cookie):
                status, h, body = self.s.ask("GET", path, how)
                self.assertNotIn(status, (401, 302, 303), (path, how))
                self.assertEqual(h.get("www-authenticate"), None, path)
                if status == 403:                                      # a route's own no: /api/file for what is no cache file
                    self.assertEqual((path, json.loads(body)), ("/api/file", {"error": "not a cache file"}))
            opened += status == 200
        self.assertGreater(opened, 15)
        for how in (bearer(), cookie):                                  # and what was put there is what comes
            self.assertEqual(json.loads(self.s.ask("GET", "/api/sessions", how)[2])[0]["session"], S)
            self.assertEqual(self.s.ask("GET", f"/video/{S}/2026-10-04_001.mp4", how)[2], b"not a picture, but a file")
            self.assertEqual(self.s.ask("GET", "/blackbox/a.bbl", how)[2][:9], b"H Product")
            self.assertEqual(self.s.ask("GET", "/api/file?path=" + urllib.parse.quote(str(self.s.root / "cache" / "made.txt")), how)[2], b"a file a command made")
            self.assertEqual(self.s.ask("GET", "/static/brand/icon.svg", how)[0], 200)
            # kept by the browser that asked, and by no cache between that would hand it to the next one who asks
            self.assertEqual(self.s.ask("GET", f"/video/{S}/2026-10-04_001.mp4", how)[1]["cache-control"], "private, max-age=3600")
            self.assertEqual(self.s.ask("GET", "/api/file?path=" + urllib.parse.quote(str(self.s.root / "cache" / "made.txt")), how)[1]["cache-control"], "private, max-age=86400")
            self.assertIn(b"<title>acroscope", self.s.ask("GET", "/", how)[2])
            self.assertIn(b"configuration", self.s.ask("GET", "/config", how)[2])

    def test_a_page_is_shown_in_a_frame_by_the_servers_own_pages_alone(self):
        """Every page the server sends says who may show it in a frame: a page of the same origin (the player frames
        the share preview), and nobody else's. Another site's page, or one on another port of the host, the browser's
        cookie going along there, would otherwise show the player under something of its own and have its clicks.
        By what is sent, not by a list of addresses: the player is also /static/index.html."""
        own = "frame-ancestors 'self'"
        cookie = self.login()
        pages = set()
        for path in sorted(routes()["GET"]) + ["/static/index.html", "/static/config.html", "/static/login.html", "/static/share.html"]:
            for method in ("GET", "HEAD"):
                status, h, _ = self.s.ask(method, path, cookie)
                if (h.get("content-type") or "").startswith("text/html"):
                    self.assertEqual(h.get("content-security-policy"), own, (method, path, status))
                    pages.add(path)
        self.assertLessEqual({"/", "/config", "/static/index.html", "/static/config.html", "/static/login.html"}, pages)
        # the page that asks, as it is given to whoever has no token, and after a wrong one (with the token it leads on)
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        for method, path, hdrs, body, status in (("GET", "/login", {}, None, 200), ("HEAD", "/login?next=%2Fconfig", {}, None, 200), ("POST", "/login", form, b"token=wrong", 401)):
            got, h, _ = self.s.ask(method, path, hdrs, body)
            self.assertEqual((got, h.get("content-security-policy")), (status, own), (method, path))

    def test_the_short_list(self):
        """What a request without the token gets instead of the 401: the page that asks for it, the way there from
        the two pages, and the drop, which asks for a device's token itself. None of them holds anything."""
        status, h, body = self.s.ask("GET", "/login")
        self.assertEqual((status, h["content-type"], h["cache-control"]), (200, "text/html; charset=utf-8", "no-store"))
        self.assertIn(b'name="token"', body)
        self.assertNotIn(S.encode(), body)
        self.assertEqual(self.s.ask("HEAD", "/login")[::2], (200, b""))
        for path, there in (("/", "/login?next=%2F"), ("/config", "/login?next=%2Fconfig"), (f"/?session={S}&clip=1", f"/login?next=%2F%3Fsession%3D{S}%26clip%3D1")):
            for method in ("GET", "HEAD"):
                status, h, body = self.s.ask(method, path)
                self.assertEqual((status, h.get("location"), body), (302, there, b""), (method, path))
        for method, path, body in (("GET", "/drop/device", None), ("GET", "/drop", None), ("POST", "/drop/batches/b/commit", b"{}"), ("PATCH", "/drop/batches/b/files/x", b"x"),
                                   ("OPTIONS", "/drop/x", None), ("DELETE", "/drop/batches/b/files/x", None), ("POST", "/drop/fingerprints", b'{"fingerprints": []}')):
            status, h, out = self.s.ask(method, path, body=body)
            self.assertEqual((status, h.get("www-authenticate"), h.get("tus-resumable")), (401, "Bearer", "1.0.0"), (method, path))
            self.assertIn("paired device", json.loads(out)["error"])
        # the server's own token is no device's, and a device's is not the server's
        self.assertEqual(self.s.ask("GET", "/drop/device", bearer())[0], 401)
        self.assertEqual(self.s.ask("POST", "/drop/fingerprints", {**bearer(), "Content-Type": "application/json"}, b'{"fingerprints": []}')[0], 401)
        dev = self.api.add_device("a phone")
        self.addCleanup(self.api.revoke_device, dev["id"])
        self.assertEqual(self.s.ask("GET", "/drop/device", bearer(dev["token"]))[0], 200)
        self.assertEqual(self.s.ask("GET", "/api/sessions", bearer(dev["token"]))[0], 401)

    def test_what_is_no_token(self):
        """The token whole, in the header or as the cookie the page gave: nothing shorter, longer or elsewhere."""
        cookie = self.login()["Cookie"]
        name, _, value = cookie.partition("=")
        self.assertEqual(name, guard.COOKIE)
        self.assertNotIn(TOKEN, cookie)                                   # what the browser keeps is not the token
        wrong = [{}, bearer(TOKEN[:-1]), bearer(TOKEN + "x"), bearer(TOKEN.upper()), bearer(""), bearer(" "), bearer(value), {"Authorization": TOKEN},
                 {"Authorization": "Bearer"}, {"Authorization": f"Basic {TOKEN}"}, {"Authorization": f"Token {TOKEN}"}, {"X-Token": TOKEN}, {"Token": TOKEN},
                 {"Proxy-Authorization": f"Bearer {TOKEN}"}, {"X-Forwarded-Authorization": f"Bearer {TOKEN}"},
                 {"Cookie": f"{name}={TOKEN}"}, {"Cookie": f"{name}={value[:-1]}"}, {"Cookie": f"{name}={value}x"}, {"Cookie": f"{name}="}, {"Cookie": name},
                 {"Cookie": f"x{name}={value}"}, {"Cookie": f"token={value}"}, {"Cookie": f"{name}x={value}"}, {"Cookie": value}, {"Cookie": f'{name}="{value}'}]
        for hdrs in wrong:
            self.assertEqual(self.s.ask("GET", "/api/sessions", hdrs)[0], 401, hdrs)
        for path in (f"/api/sessions?token={TOKEN}", f"/api/sessions?{name}={value}", f"/api/sessions?access_token={TOKEN}", f"/api/sessions#{TOKEN}"):
            self.assertEqual(self.s.ask("GET", path)[0], 401, path)       # never in an address
        self.assertEqual(self.s.ask("POST", "/api/tags", body=json.dumps({"name": "x", "category": "tricks", "token": TOKEN}).encode())[0], 401)
        right = [bearer(), {"Authorization": f"bearer {TOKEN}"}, {"Authorization": f"BEARER   {TOKEN} "}, {"Cookie": cookie}, {"Cookie": f"other=1; {cookie}; more=2"},
                 {"Cookie": f"{name}=stale; {cookie}"}, {"Authorization": "Bearer nothing", "Cookie": cookie}, {"Authorization": f"Bearer {TOKEN}", "Cookie": f"{name}=stale"}]
        for hdrs in right:
            self.assertEqual(self.s.ask("GET", "/api/sessions", hdrs)[0], 200, hdrs)
        # said twice: one that is right is enough, two that are wrong are not
        for first, second, status in (("wrong", TOKEN, b"200"), (TOKEN, "wrong", b"200"), ("wrong", "wrong-again", b"401")):
            answer = raw(self.s.port, f"GET /api/sessions HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {first}\r\nAuthorization: Bearer {second}\r\n\r\n".encode())
            self.assertEqual(answer[9:12], status, (first, second))

    def test_ways_round(self):
        """What somebody without the token tries: a path spelled another way, the open routes as a way in, a method
        the server has not, a request no browser would send. Each ends at the token's 401, at a 404 that holds
        nothing, or at the page that asks."""
        before = self.held()
        odd = ["//api/sessions", "/api/sessions/", "/api//sessions", "/%61pi/sessions", "/API/sessions", "/api/sessions;x", "/api/sessions%00", "/api/sessions%20",
               "/api/sessions?x=/login", "/api/sessions?/drop/", "/api/sessions#/login", "/api/sessions%3Fnext",
               "/login/../api/sessions", "/login/%2e%2e/api/sessions", "/login%2f..%2fapi%2fsessions", "/login/api/sessions", "/login;/../api/sessions",
               "/login%2fapi%2fsessions", "/login%3Fx/api/sessions", "/LOGIN", "/Login/", "/login.html", "/loginx", "/static/login.html", "/static/../login",
               "/drop/../api/sessions", "/drop/%2e%2e/api/sessions", "/drop%2f..%2fapi%2fsessions", "/dropx/api/sessions", "/drop;x/../api/sessions",
               "/drop/..;/api/sessions", "/Drop/api/sessions", "/%64rop/../api/sessions", "/./api/sessions", "/../api/sessions", "/.", "/..", "/%2e",
               "/static/../api/sessions", "/static/..%2f..%2ft.db", "/static/%2e%2e/index.html", "/api/file?path=/etc/passwd", f"/video/{S}/../../../t.db",
               "/api/sessions/..", "/config/", "/config/x", "/index.html", "/static/index.html", "/static/config.html", "/favicon.ico",
               "http://127.0.0.1/api/sessions", "http://localhost/login/../api/sessions", "//login/api/sessions", "/\\api\\sessions", "/login\\..\\api\\sessions"]
        for path in odd:
            for method in ("GET", "POST", "DELETE", "HEAD"):
                status, h, body = self.s.ask(method, path, body=b'{"name": "x", "category": "tricks"}' if method == "POST" else None)
                where = (method, path, status)
                if status == 404:
                    self.assertEqual(body, b"" if method == "HEAD" else b'{"error": "not found"}', where)
                elif status == 302:
                    self.assertTrue(method in ("GET", "HEAD") and h["location"].startswith("/login?next="), where)
                elif status == 200:                                    # the page that asks, and nothing else
                    self.assertTrue(method in ("GET", "HEAD") and re.fullmatch(r"/login/?", path, re.I) and path.lower().startswith("/login"), where)
                    self.assertNotIn(S.encode(), body)
                else:
                    self.assertEqual(status, 401, where)
                    self.assertNotIn(S.encode(), body)
        for method in ("PUT", "TRACE", "CONNECT", "get", "PROPFIND", "LOGIN"):   # a method the server has not is one for nobody
            self.assertEqual(self.s.ask(method, "/api/sessions", bearer())[0], 501, method)
            self.assertEqual(self.s.ask(method, "/api/sessions")[0], 501, method)
        # a file asked for in pieces, or only asked about, is asked for all the same
        status, h, body = self.s.ask("GET", f"/video/{S}/2026-10-04_001.mp4", {"Range": "bytes=0-3"})
        self.assertEqual((status, h.get("content-range")), (401, None))
        self.assertNotIn(b"not a", body)
        self.assertEqual(self.s.ask("HEAD", f"/video/{S}/2026-10-04_001.mp4")[::2], (401, b""))
        self.assertEqual(self.s.ask("GET", f"/video/{S}/2026-10-04_001.mp4", {**bearer(), "Range": "bytes=0-3"})[::2], (206, b"not "))
        # requests as no browser and no library sends them: no Host, an old protocol, a header twice, a body nobody reads
        for request in (b"GET /api/sessions HTTP/1.0\r\n\r\n", b"GET /api/sessions HTTP/1.1\r\n\r\n", b"GET /api/sessions\r\n\r\n",
                        b"GET /api/sessions HTTP/1.1\r\nHost: x\r\nHost: y\r\n\r\n", b"GET /api/sessions HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer\r\n\t" + TOKEN.encode() + b"x\r\n\r\n",
                        b"GET /login HTTP/1.1\r\nHost: x\r\nContent-Length: 44\r\n\r\nGET /api/sessions HTTP/1.1\r\nHost: x\r\n\r\n",
                        b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: 7\r\n\r\ntoken=xGET /api/sessions HTTP/1.1\r\nHost: x\r\n\r\n",
                        b"POST /api/tags HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\nGET /api/sessions HTTP/1.1\r\nHost: x\r\n\r\n"):
            answer = raw(self.s.port, request)
            self.assertNotIn(S.encode(), answer, request)
            self.assertNotIn(b" 200 OK\r\nContent-Type: application/json", answer, request)
        # a request with no version (HTTP/0.9) has no headers, and its answer is a body alone: it is answered like the
        # rest, whatever the Python (a newer one hands the handler a dict for such a request's headers)
        for path in ("/api/sessions", "/api/tags", f"/video/{S}/2026-10-04_001.mp4"):
            self.assertIn("token", json.loads(raw(self.s.port, f"GET {path}\r\n\r\n".encode()))["error"], path)
        self.assertIn(b'name="token"', raw(self.s.port, b"GET /login\r\n\r\n"))
        self.assertEqual(self.held(), before)

    def test_what_a_request_leaves_behind_is_nobodys_next_request(self):
        """A reverse proxy sends several people's requests down one connection. A GET may be sent with a body, no
        route reads one, and what is answered without the token (the page that asks, the way there) kept its
        connection: the body left behind would be the start of the next request on it, finished by whatever the
        proxy sends next, which is somebody else's request with their token. A GET with a body is refused, and
        the connection ends with the answer."""
        before = self.held()
        left = b"DELETE /api/tags/kept HTTP/1.1\r\nX-Rest-Of-It: "         # waits for somebody's request to finish it
        somebody = f"GET /api/tags HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\n\r\n".encode()
        for method, path in (("GET", "/login"), ("HEAD", "/login"), ("GET", "/login?next=%2Fconfig"), ("GET", "/"), ("HEAD", "/config"), ("GET", "/api/sessions"),
                             ("GET", "/static/brand/icon.svg"), ("HEAD", "/nothing/there")):
            for mine in (b"", f"Authorization: Bearer {TOKEN}\r\n".encode()):
                answer = raw(self.s.port, f"{method} {path} HTTP/1.1\r\nHost: x\r\n".encode() + mine + b"Content-Length: " + str(len(left)).encode() + b"\r\n\r\n" + left + somebody)
                where = (method, path, bool(mine))
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1, where)        # one answer: what was left behind was no request
                self.assertEqual(answer[9:12], b"400", where)
                self.assertIn(b"Connection: close", answer, where)
                self.assertEqual(self.held(), before, where)
        # a header line that cannot be read hides every header after it from the server, the body's length among
        # them, while a proxy in front may have read it: such a request is not taken either
        said = b"Content-Length: " + str(len(left)).encode() + b"\r\n"
        for lines in (b"a line that is no header\r\n" + said, b"X-A : b\r\n" + said, "X-\u00e9: b\r\n".encode() + said, b"X-A: b\rc\r\n" + said,
                      said.replace(b"Content-Length:", b"Content-Length :")):
            for mine in (b"", f"Authorization: Bearer {TOKEN}\r\n".encode()):
                for start in (b"GET /login", b"POST /api/tags", b"DELETE /api/tags/kept"):
                    answer = raw(self.s.port, start + b" HTTP/1.1\r\nHost: x\r\n" + mine + lines + b"\r\n" + left + somebody)
                    where = (lines[:24], bool(mine), start)
                    self.assertEqual(answer.count(b"HTTP/1.1 "), 1, where)
                    self.assertEqual(answer[9:12], b"400", where)
                    self.assertEqual(self.held(), before, where)
        # with the token, a body that the route did not read is read and thrown away before the next request is: what
        # follows on the connection is answered as what it is
        for method, path in (("POST", "/api/nothing"), ("DELETE", "/api/tags/none"), ("POST", "/api/session/nowhere/refresh")):
            answer = raw(self.s.port, f"{method} {path} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\nContent-Length: {len(left)}\r\n\r\n".encode() + left + somebody)
            self.assertEqual(answer.count(b"HTTP/1.1 "), 2, (method, path))
            self.assertIn(b'"kept"', answer.split(b"HTTP/1.1 ")[2], (method, path))   # somebody's own request, answered as itself
            self.assertEqual(self.held(), before, (method, path))
        # and a body the route did read is not read a second time: two writes down one connection, as a browser sends
        # them, are two writes
        one, two = (json.dumps({"name": n, "category": "tricks"}).encode() for n in ("one-of-two", "two-of-two"))
        write = lambda body: f"POST /api/tags HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
        answer = raw(self.s.port, write(one) + write(two) + somebody)
        self.assertEqual([answer.count(b"HTTP/1.1 200"), answer.count(b"HTTP/1.1 ")], [3, 3])
        self.assertIn(b'"two-of-two"', answer.split(b"HTTP/1.1 ")[3])
        for name in ("one-of-two", "two-of-two"):
            self.api.delete_tag(name)
        self.assertEqual(self.held(), before)
        # a length of nothing is no body, and the connection goes on: two requests, two answers
        answer = raw(self.s.port, b"GET /login HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n" + somebody)
        self.assertEqual([answer[9:12], answer.count(b"HTTP/1.1 ")], [b"200", 2])
        self.assertIn(b'"kept"', answer)
        # and every other answer without the token ends its connection, whatever came with the request
        for request in (b"POST /api/tags HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n", b"DELETE /login HTTP/1.1\r\nHost: x\r\n\r\n",
                        b"POST /login HTTP/1.1\r\nHost: x\r\n\r\n", b"PUT /login HTTP/1.1\r\nHost: x\r\n\r\n", b"OPTIONS /api/tags HTTP/1.1\r\nHost: x\r\n\r\n",
                        b"POST /login HTTP/1.1\r\nHost: x\r\nOrigin: http://evil.example\r\nContent-Length: 0\r\n\r\n"):
            answer = raw(self.s.port, request + left + somebody)
            self.assertEqual(answer.count(b"HTTP/1.1 "), 1, request)
            self.assertEqual(self.held(), before, request)
        # the page's own form is read to its end: what follows it is the next request, whole
        form = b"token=wrong"
        answer = raw(self.s.port, b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: " + str(len(form)).encode() + b"\r\n\r\n" + form + somebody)
        self.assertEqual([answer[9:12], answer.count(b"HTTP/1.1 ")], [b"401", 2])
        self.assertEqual(self.held(), before)

    def test_the_page_that_asks(self):
        """The token typed into the page is kept as a cookie: one a script cannot read, sent with nothing another
        site asks for, marked for https where the page was reached by it. A wrong one gets the page again; where the
        page leads back to is one of the two pages and nowhere else."""
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        status, h, body = self.s.ask("POST", "/login?next=%2Fconfig", form, f"token={urllib.parse.quote(TOKEN)}".encode())
        self.assertEqual((status, h["location"], body), (303, "/config", b""))
        name, _, value = h["set-cookie"].split(";")[0].partition("=")
        self.assertEqual(sorted(a.strip() for a in h["set-cookie"].split(";")[1:]), ["HttpOnly", "Max-Age=31536000", "Path=/", "SameSite=Lax"])
        self.assertEqual((name, value), (guard.COOKIE, guard.cookie_for(TOKEN)))
        self.assertRegex(value, r"^[0-9a-f]{64}$")
        self.assertEqual(self.s.ask("GET", "/api/tags", {"Cookie": f"{name}={value}"})[0], 200)
        for proto, marked in (("https", True), ("HTTPS", True), ("https, http", True), ("http", False), ("http, https", False), ("", False)):   # the first is the browser's
            kept = self.s.ask("POST", "/login", {**form, "X-Forwarded-Proto": proto}, f"token={TOKEN}".encode())[1]["set-cookie"]
            self.assertEqual("Secure" in [a.strip() for a in kept.split(";")], marked, proto)
        for pasted in (TOKEN + " ", " " + TOKEN, TOKEN + "\n", TOKEN + "\r\n"):           # as a paste brings it
            status, h, _ = self.s.ask("POST", "/login", form, b"token=" + urllib.parse.quote(pasted).encode())
            self.assertEqual((status, h["set-cookie"].split(";")[0]), (303, f"{name}={value}"), repr(pasted))
        for sent in (b"token=wrong", b"token=", b"", b"token=" + TOKEN.encode()[:-1], b"token=" + TOKEN.encode() + b"x", b"x=" + TOKEN.encode(), TOKEN.encode(),
                     json.dumps({"token": TOKEN}).encode(), b"token=" + b"x" * 100_000, b"token=%ff%fe", b"token=wrong&token=" + TOKEN.encode()):
            status, h, body = self.s.ask("POST", "/login", form, sent)
            self.assertEqual((status, h.get("set-cookie"), h.get("location")), (401, None, None), sent[:40])
            self.assertIn(b'name="token"', body)
            self.assertIn(b"not the token", body)
            self.assertNotIn(TOKEN.encode(), body)                        # what was typed is never said back
        self.assertNotIn(b"not the token", self.s.ask("GET", "/login")[2])
        # a body longer than any token is not read at all, whatever is in it, and the connection ends
        status, h, body = self.s.ask("POST", "/login", form, b"token=" + TOKEN.encode() + b"&pad=" + b"x" * 5000)
        self.assertEqual((status, h.get("set-cookie"), h.get("connection")), (401, None, "close"))
        status, h, body = self.s.ask("POST", "/login", form, b"pad=" + b"x" * 3000 + b"&token=" + TOKEN.encode())    # one that is not too long is
        self.assertEqual((status, h.get("connection")), (303, None))
        for nxt, there in (("/", "/"), ("/config", "/config"), (f"/?session={S}&m=m01", f"/?session={S}&m=m01"), ("", "/"), ("//evil.example", "/"),
                           ("https://evil.example/", "/"), ("/\\evil.example", "/"), ("///evil.example/config", "/"), ("/api/sessions", "/"), ("/login", "/"),
                           ("config", "/"), ("/config/../api/cli", "/"), ("/config\r\nSet-Cookie: x=y", "/"), ("javascript:alert(1)", "/"), ("/config?x=\r\nX: y", "/")):
            status, h, _ = self.s.ask("POST", "/login?next=" + urllib.parse.quote(nxt, safe=""), form, f"token={TOKEN}".encode())
            self.assertEqual((status, h["location"]), (303, there), nxt)
            self.assertEqual([k for k in h if k in ("x", "set-cookie")], ["set-cookie"], nxt)
        # whoever has the cookie is not asked again
        cookie = {"Cookie": f"{name}={value}"}
        self.assertEqual((lambda r: (r[0], r[1]["location"]))(self.s.ask("GET", "/login?next=%2Fconfig", cookie)), (302, "/config"))
        self.assertEqual((lambda r: (r[0], r[1]["location"]))(self.s.ask("GET", "/login?next=%2F%2Fevil.example", cookie)), (302, "/"))
        # another site's page cannot hand a token in for the browser (nor try some)
        status, h, body = self.s.ask("POST", "/login", {**form, "Origin": "http://evil.example"}, f"token={TOKEN}".encode())
        self.assertEqual((status, h.get("set-cookie")), (403, None))
        for method in ("DELETE", "PATCH", "OPTIONS"):
            self.assertEqual(self.s.ask(method, "/login")[0], 401, method)
            self.assertEqual(self.s.ask(method, "/login", bearer())[0], 404 if method == "DELETE" else 501, method)

    def test_a_write_from_another_sites_page_is_refused_with_the_token_too(self):
        cookie = self.login()
        before = self.held()
        body = json.dumps({"name": "planted", "category": "tricks"}).encode()
        for how in (cookie, bearer()):
            for foreign in ({"Origin": "http://evil.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
                status, _, out = self.s.ask("POST", "/api/tags", {**how, **foreign, "Host": f"127.0.0.1:{self.s.port}"}, body)
                self.assertEqual(status, 403, (how, foreign))
                self.assertIn("another site", json.loads(out)["error"])
        self.assertEqual(self.held(), before)
        status, _, out = self.s.ask("POST", "/api/tags", {**cookie, "Origin": self.s.url, "Host": f"127.0.0.1:{self.s.port}"}, body)
        self.assertEqual((status, json.loads(out)["name"]), (200, "planted"))
        self.api.delete_tag("planted")

    def test_a_name_is_as_good_as_an_address_with_the_token(self):
        """A server with a token is asked for under any name (a reverse proxy's): the token is what a page from
        somewhere else does not have."""
        for host in ("player.example.org", "nas.lan:8070", "localhost", f"127.0.0.1:{self.s.port}", ""):
            self.assertEqual(self.s.ask("GET", "/api/tags", {**bearer(), "Host": host})[0], 200, host)
            self.assertEqual(self.s.ask("GET", "/api/tags", {"Host": host})[0], 401, host)

    def test_zz_nothing_said_holds_the_token(self):
        """After all of the above and a round of its own, the server's output names neither the token nor the cookie:
        not at the start, not for a request it refused, not for a login that worked or failed."""
        cookie = self.login()["Cookie"]
        self.s.ask("GET", "/api/nothing-there", bearer())
        self.s.ask("GET", "/api/nothing-there", {"Cookie": cookie})
        self.s.ask("GET", f"/api/sessions?token={TOKEN}x")
        self.s.ask("POST", "/login", {"Content-Type": "application/x-www-form-urlencoded"}, f"token={TOKEN}x".encode())
        self.s.ask("POST", "/api/session/nowhere/moment", bearer(), b"{}")
        for pad in range(250, 300, 7):                                   # a long line is cut short in the log: not in the middle of the token
            self.s.ask("GET", "/api/sessions?" + "x" * pad + TOKEN + "&" + "y" * pad + urllib.parse.quote(TOKEN[::-1] + "/" + TOKEN, safe=""))
        spelled = "".join(f"%{ord(c):02X}" for c in TOKEN)                # nor spelled out in an address's own way
        self.s.ask("GET", "/api/sessions?t=" + spelled)
        # the door's own way to the page that asks spells an address once more: /?t=%74... becomes next=%2F%3Ft%3D%2574...
        there = self.s.ask("GET", "/?t=" + spelled)[1]["location"]
        self.assertIn("%2574", there)
        self.assertEqual(self.s.ask("POST", there, {"Content-Type": "application/x-www-form-urlencoded"}, b"token=wrong")[0], 401)
        self.s.ask("GET", "/api/sessions?t=" + urllib.parse.quote(urllib.parse.quote(there, safe=""), safe=""))
        # an address that cannot be read at all is a 400, and no error of the server's with the address in it
        answer = raw(self.s.port, f"GET http://[{TOKEN}]/api/sessions HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        self.assertEqual(answer[9:12], b"400")
        self.assertEqual(raw(self.s.port, f"POST http://[{TOKEN}]/drop/batches HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n".encode())[9:12], b"400")
        self.s.ask("GET", "/api/sessions?c=" + cookie.partition("=")[2])     # nor what the browser keeps for it
        self.s.ask("GET", "/api/sessions?" + cookie)
        said = self.s.said()
        self.assertIn("x" * 250, said)
        self.assertIn("/api/sessions?t=", said)
        for part in (TOKEN[:8], TOKEN[-8:], spelled[:12], urllib.parse.quote(spelled[:12], safe=""), urllib.parse.quote(urllib.parse.quote(spelled[:12], safe=""), safe="")):
            self.assertNotIn(part, said)
        self.assertNotIn("Traceback", said)
        self.assertIn("404", said)                                      # it does log what it refuses
        self.assertIn(" 401 ", said)
        self.assertNotIn(TOKEN, said)
        self.assertNotIn(cookie.partition("=")[2], said)
        self.assertNotIn("WARNING", said)                                # and a server with a token has nothing to warn of
        self.assertIn("a token asked of every request", next(line for line in said.splitlines() if line.startswith("acroscope player on")))


# ---- a server on its own machine, no token: the default -----------------------------------------------------------

class OwnMachineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Server(host=None)                                        # no --host: where `serve` listens by itself
        cls.addClassCleanup(cls.s.close)
        cls.api = Remote(cls.s.url)
        cls.api.refresh(S, probe_videos=False)

    def test_serve_listens_on_its_own_machine_alone(self):
        self.assertEqual(cli.parser().parse_args(["serve"]).host, "127.0.0.1")
        self.assertEqual(inspect.signature(server.serve).parameters["host"].default, "127.0.0.1")
        said = self.s.said()
        self.assertIn(f"http://127.0.0.1:{self.s.port}/", said)
        self.assertNotIn("WARNING", said)                                # nobody else reaches it: nothing to warn of
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:  # this machine's address on a network, when it has one
            try:
                probe.connect(("192.0.2.1", 9))
                mine = probe.getsockname()[0]
            except OSError:
                mine = None
        if mine and not mine.startswith("127."):
            with self.assertRaises(OSError):
                socket.create_connection((mine, self.s.port), timeout=2).close()

    def test_it_answers_by_address_and_as_localhost_and_under_no_other_name(self):
        """A page from anywhere whose name is made to point at this machine (DNS rebinding) is, to the browser, the
        server's own page: its requests come with that name as their Host, which is how they are told. An address
        or localhost is nobody else's name."""
        port = self.s.port
        for host in (f"127.0.0.1:{port}", "127.0.0.1", f"localhost:{port}", "localhost", "LOCALHOST.", f"[::1]:{port}", "[::1]", "127.8.9.1", f"192.168.1.20:{port}"):
            self.assertEqual(self.s.ask("GET", "/api/sessions", {"Host": host})[0], 200, host)
            self.assertEqual(self.s.ask("GET", "/", {"Host": host})[0], 200, host)
        before = self.api.tags()
        for host in (f"evil.example:{port}", "evil.example", f"localhost.evil.example:{port}", "127.0.0.1.evil.example", f"a.127.0.0.1.nip.io:{port}", "localhost:x.example",
                     "notlocalhost", f"app.localhost:{port}", "localhost:80:80", "player.example.org", "nas.lan", "", " ", ":", f":{port}", "localhost@evil.example", "evil.example#localhost", "0x7f.1.example"):
            for method, path, body in (("GET", "/api/sessions", None), ("HEAD", "/api/sessions", None), ("GET", "/", None), ("GET", "/config", None),
                                       ("GET", f"/video/{S}/2026-10-04_001.mp4", None), ("GET", "/login", None),
                                       ("POST", "/api/tags", b'{"name": "planted", "category": "tricks"}'), ("DELETE", f"/api/session/{S}", None)):
                status, h, out = self.s.ask(method, path, {"Host": host}, body)
                self.assertEqual((status, h.get("connection")), (403, "close"), (host, method, path))
                self.assertNotIn(S.encode(), out)
                if method != "HEAD":
                    self.assertIn("ACROSCOPE_TOKEN", json.loads(out)["error"])   # how a name is served
        for request in (b"GET /api/sessions HTTP/1.0\r\n\r\n", b"GET /api/sessions HTTP/1.1\r\n\r\n",                 # no Host at all
                        f"GET /api/sessions HTTP/1.1\r\nHost: localhost:{port}\r\nHost: evil.example\r\n\r\n".encode(),     # two: both are looked at
                        f"GET /api/sessions HTTP/1.1\r\nHost: evil.example\r\nHost: localhost:{port}\r\n\r\n".encode(),
                        f"GET http://localhost:{port}/api/sessions HTTP/1.1\r\nHost: evil.example\r\n\r\n".encode(),
                        f"GET /api/sessions HTTP/1.1\r\nHost: evil.example\r\nX-Forwarded-Host: localhost:{port}\r\n\r\n".encode()):
            answer = raw(port, request)
            self.assertEqual(answer[9:12], b"403", request)
            self.assertNotIn(S.encode(), answer)
        self.assertIn("ACROSCOPE_TOKEN", json.loads(raw(port, b"GET /api/sessions\r\n\r\n"))["error"])    # no version: no headers, so no Host either
        for path in ("/", "/config", "/static/index.html"):               # who may show a page in a frame is said without a token too
            status, h, _ = ask(port, "GET", path)
            self.assertEqual((status, h.get("content-security-policy")), (200, "frame-ancestors 'self'"), path)
        self.assertEqual(self.api.tags(), before)
        self.assertEqual([s["session"] for s in self.api.sessions()], [S])
        # the drop is its own door, as it was: it asks for a device's token under any name
        self.assertEqual(self.s.ask("GET", "/drop/device", {"Host": "drop.example.org"})[0], 401)

    def test_a_write_from_another_sites_page_is_refused(self):
        """A page open in a browser that reaches the server can send it a write blind (a form, a fetch nobody
        answers). The browser says where a write comes from: in `Sec-Fetch-Site` where it gives that, else in
        `Origin`, which then has to name the host the request was sent to. Reads are not looked at."""
        port, host = self.s.port, f"127.0.0.1:{self.s.port}"
        tag = lambda name: json.dumps({"name": name, "category": "tricks"}).encode()
        before = self.api.tags()
        foreign = [{"Origin": "http://evil.example"}, {"Origin": f"http://evil.example:{port}"}, {"Origin": "null"}, {"Origin": ""}, {"Origin": "http://127.0.0.1"},
                   {"Origin": f"http://127.0.0.1:{port + 1}"}, {"Origin": f"http://localhost:{port}"}, {"Origin": f"http://{host}.evil.example"},
                   {"Origin": f"http://evil.example/{host}"}, {"Origin": f"http://{host}@evil.example"}, {"Origin": f"http://evil.example#{host}"},
                   {"Origin": "evil.example"}, {"Origin": host}, {"Origin": f"//{host}"},
                   {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "cross-site", "Origin": f"http://{host}"},
                   {"Sec-Fetch-Site": "anything-else"}, {"Sec-Fetch-Site": ""},
                   {"Origin": "http://evil.example", "X-Forwarded-Host": "player.example.org"}, {"Origin": "http://evil.example", "Referer": f"http://{host}/"}]
        for hdrs in foreign:
            for method, path, body in (("POST", "/api/tags", tag("planted")), ("DELETE", "/api/tags/kept-here", None), ("POST", "/api/scan", None),
                                       ("POST", "/api/cli", b'{"args": ["sessions"]}'), ("DELETE", f"/api/session/{S}", None), ("PATCH", "/api/x", None),
                                       ("POST", "/login", b"token=x")):
                status, h, out = self.s.ask(method, path, {"Host": host, **hdrs}, body)
                self.assertEqual((status, h.get("connection")), (403, "close"), (hdrs, method, path))
                self.assertIn("another site", json.loads(out)["error"])
        self.assertEqual(self.api.tags(), before)
        self.assertEqual([s["session"] for s in self.api.sessions()], [S])
        # said twice, one of them the server's own: refused
        for lines in (f"Origin: http://{host}\r\nOrigin: http://evil.example", f"Origin: http://evil.example\r\nOrigin: http://{host}",
                      "Sec-Fetch-Site: same-origin\r\nSec-Fetch-Site: cross-site", "Sec-Fetch-Site: cross-site\r\nSec-Fetch-Site: same-origin"):
            answer = raw(port, f"POST /api/tags HTTP/1.1\r\nHost: {host}\r\n{lines}\r\nContent-Length: {len(tag('planted'))}\r\n\r\n".encode() + tag("planted"))
            self.assertEqual(answer[9:12], b"403", lines)
        self.assertEqual(self.api.tags(), before)
        # the server's own page, a client that is no browser, and the page behind a proxy that sends a Host of its own
        own = [{}, {"Origin": f"http://{host}"}, {"Origin": f"HTTP://{host.upper()}"}, {"Origin": f"https://{host}"}, {"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"},
               {"Sec-Fetch-Site": "same-origin", "Origin": "https://player.example.org"}, {"Origin": "https://player.example.org", "X-Forwarded-Host": "player.example.org"},
               {"Origin": "https://player.example.org", "X-Forwarded-Host": "edge.example.org, Player.Example.Org"}, {"Content-Type": "text/plain"}]
        for i, hdrs in enumerate(own):
            status, _, out = self.s.ask("POST", "/api/tags", {"Host": host, **hdrs}, tag(f"own-{i}"))
            self.assertEqual((status, json.loads(out).get("name")), (200, f"own-{i}"), hdrs)
            self.assertEqual(self.s.ask("DELETE", f"/api/tags/own-{i}", {"Host": host, **hdrs})[0], 200, hdrs)
        self.assertEqual(self.api.tags(), before)
        # a read is answered wherever it is asked from: another site's page cannot see the answer
        for hdrs in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.s.ask("GET", "/api/tags", {"Host": host, **hdrs})[0], 200, hdrs)
            self.assertEqual(self.s.ask("HEAD", "/api/tags", {"Host": host, **hdrs})[0], 200, hdrs)
        # and no answer invites another site in
        for method in ("GET", "POST", "OPTIONS"):
            h = self.s.ask(method, "/api/tags", {"Host": host, "Origin": "http://evil.example", "Access-Control-Request-Method": "POST"}, b"{}" if method == "POST" else None)[1]
            self.assertEqual([k for k in h if k.startswith("access-control")], [], method)

    def test_a_refused_write_is_answered_though_its_body_was_not_wanted(self):
        """The answer to a refused write arrives (a body left unread resets the connection under it), and what came
        after it on the connection is not taken for a request."""
        body = b'{"name": "planted", "category": "tricks"}'
        planted = b"GET /api/sessions HTTP/1.1\r\nHost: localhost\r\n\r\n"
        answer = raw(self.s.port, b"POST /api/tags HTTP/1.1\r\nHost: localhost\r\nOrigin: http://evil.example\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body + planted)
        self.assertEqual(answer[9:12], b"403")
        self.assertEqual(answer.count(b"HTTP/1.1 "), 1)
        self.assertNotIn(S.encode(), answer)
        # a body still on its way when the write is refused: an answer given over it would be lost with the connection
        # (what arrives for a connection already ended resets it), so what is on its way is read first
        big = b"x" * 1_000_000
        head = b"POST /api/tags HTTP/1.1\r\nHost: localhost\r\nOrigin: http://evil.example\r\nContent-Length: "
        with socket.create_connection(("127.0.0.1", self.s.port), timeout=10) as c:
            c.sendall(head + str(len(big)).encode() + b"\r\n\r\n" + big[:1000])
            time.sleep(0.4)
            c.sendall(big[1000:])
            c.shutdown(socket.SHUT_WR)
            answer = b"".join(iter(lambda: c.recv(65536), b""))
        self.assertEqual(answer[9:12], b"403")
        self.assertIn(b"another site", answer)
        # one that never comes is not waited for long: the answer is there within seconds, and the connection ends
        with socket.create_connection(("127.0.0.1", self.s.port), timeout=10) as c:
            began = time.monotonic()
            c.sendall(head + b"3000000000\r\n\r\n" + big[:1000])
            answer = b"".join(iter(lambda: c.recv(65536), b""))
            took = time.monotonic() - began
        self.assertEqual(answer[9:12], b"403")
        self.assertLess(took, 6)

    def test_a_body_whose_end_cannot_be_told_is_not_taken(self):
        """Chunked, a length that is no number, two lengths: a proxy in front may see such a request end elsewhere
        than this server does, and what is left over would be the next request on the connection. Refused before
        anything else, on every route, and the connection ends."""
        port, tag = self.s.port, b'{"name": "planted", "category": "tricks"}'
        left_over = b"POST /api/tags HTTP/1.1\r\nHost: localhost\r\nContent-Length: " + str(len(tag)).encode() + b"\r\n\r\n" + tag
        before = self.api.tags()
        for head in (b"Transfer-Encoding: chunked\r\n", b"Content-Length: 5\r\nTransfer-Encoding: chunked\r\n", b"Transfer-Encoding: identity\r\n", b"Transfer-Encoding:\r\n",
                     b"Content-Length: 0\r\nContent-Length: 5\r\n", b"Content-Length: 5\r\nContent-Length: 5\r\n", b"Content-Length: 5, 5\r\n", b"Content-Length: abc\r\n",
                     b"Content-Length: -1\r\n", b"Content-Length: +5\r\n", b"Content-Length: 1e3\r\n", b"Content-Length: 0x5\r\n", b"Content-Length: \xc2\xb2\r\n",
                     b"Content-Length: 5 5\r\n", b"Content-Length:\r\n", b"Content-Length: " + b"9" * 30 + b"\r\n"):
            for method, path in ((b"POST", b"/api/tags"), (b"POST", b"/login"), (b"GET", b"/api/sessions"), (b"DELETE", b"/api/tags/kept"), (b"PATCH", b"/api/x")):
                answer = raw(port, method + b" " + path + b" HTTP/1.1\r\nHost: localhost\r\n" + head + b"\r\n0\r\n\r\n" + left_over)
                self.assertEqual(answer[9:12], b"400", (head, method, path))
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1, (head, method, path))       # and what was left over is nobody's request
                self.assertIn(b"Connection: close", answer)
                self.assertIn(b"Content-Length", answer.split(b"\r\n\r\n", 1)[1])
        self.assertEqual(self.api.tags(), before)
        for head in (b"", b"Content-Length: 0\r\n", b"Content-Length:  0 \r\n"):                # none, or one that is a number
            self.assertEqual(raw(port, b"GET /api/tags HTTP/1.1\r\nHost: localhost\r\n" + head + b"Connection: close\r\n\r\n")[9:12], b"200", head)

    def test_no_token_asked_and_none_said_to_be_open(self):
        self.assertEqual(self.s.ask("GET", "/api/sessions")[0], 200)
        self.assertEqual(self.s.ask("GET", "/")[0], 200)
        self.assertEqual((lambda r: (r[0], r[1].get("location")))(self.s.ask("GET", "/login?next=%2Fconfig")), (302, "/config"))   # nothing to ask for
        self.assertEqual(self.s.ask("POST", "/login", {"Content-Type": "application/x-www-form-urlencoded"}, b"token=x")[0], 303)
        self.assertEqual(sorted(json.loads(self.s.ask("GET", "/api/version")[2])), ["commit", "version"])
        self.assertEqual(self.s.ask("GET", "/api/sessions", bearer("a-token-nobody-asked-for"))[0], 200)   # a CLI's token for another server is not minded


# ---- a server that listens beyond its machine, no token: as it was, and said -----------------------------------------

class OpenTest(unittest.TestCase):
    """The handler in this process, told that it listens beyond this machine (`serve` reads that off the address it
    bound): no port is opened to the network for a test."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Db(Path(tmp.name) / "t.db")
        for p in (mock.patch.object(sessions, "_store", db), mock.patch.object(sessions, "SERVER_URL", ""), mock.patch.object(server, "TOKEN", ""),
                  mock.patch.object(server.Handler, "log_message", lambda *a: None)):
            p.start()
            self.addCleanup(p.stop)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.srv.daemon_threads = True
        self.srv.local = False
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.port = self.srv.server_address[1]

    def test_it_answers_under_any_name_as_it_did(self):
        """Behind a reverse proxy with a name of its own, by a name of the home network, by address from a phone:
        the server cannot know its names, so it asks for none. That it is open is what it says."""
        for host in ("player.example.org", "nas.lan:8070", "192.168.1.20:8070", "localhost", "upstream:8070", ""):
            self.assertEqual(ask(self.port, "GET", "/api/tags", {"Host": host})[0], 200, host)
            status, _, out = ask(self.port, "POST", "/api/tags", {"Host": host, "Content-Type": "application/json"}, json.dumps({"name": f"t-{host}", "category": "tricks"}).encode())
            self.assertEqual(status, 200, host)
        said = json.loads(ask(self.port, "GET", "/api/version")[2])
        self.assertIs(said["open"], True)
        self.assertEqual(sorted(said), ["commit", "open", "version"])
        self.assertIs(json.loads(raw(self.port, b"GET /api/version\r\n\r\n"))["open"], True)     # and a request with no version, as it was

    def test_a_write_from_another_sites_page_is_refused_there_too(self):
        tag = json.dumps({"name": "planted", "category": "tricks"}).encode()
        for hdrs in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "https://player.example.org", "Host": "upstream:8070"}):
            self.assertEqual(ask(self.port, "POST", "/api/tags", {"Host": "player.example.org", **hdrs}, tag)[0], 403, hdrs)
        for hdrs in ({"Origin": "https://player.example.org"}, {"Sec-Fetch-Site": "same-origin", "Origin": "https://player.example.org", "Host": "upstream:8070"},
                     {"Origin": "http://192.168.1.20:8070", "Host": "192.168.1.20:8070"}, {}):
            self.assertEqual(ask(self.port, "POST", "/api/tags", {"Host": "player.example.org", **hdrs}, tag)[0], 200, hdrs)

    def test_with_a_token_it_is_not_said_to_be_open(self):
        with mock.patch.object(server, "TOKEN", TOKEN):
            self.assertEqual(ask(self.port, "GET", "/api/version")[0], 401)
            self.assertEqual(sorted(json.loads(ask(self.port, "GET", "/api/version", bearer())[2])), ["commit", "version"])

    def test_one_that_does_not_say_where_it_listens_is_not_said_to_be_open(self):
        """A handler on a server `serve` did not start (the tests' own) has no word on where it listens: nothing is
        asked of a Host and nothing is said to be open."""
        del self.srv.local
        self.assertEqual(sorted(json.loads(ask(self.port, "GET", "/api/version")[2])), ["commit", "version"])
        self.assertEqual(ask(self.port, "GET", "/api/tags", {"Host": "player.example.org"})[0], 200)


# ---- what serve does at its start ------------------------------------------------------------------------------------

class StartTest(unittest.TestCase):
    def start(self, host: str, token: str, bound: str | None = None) -> tuple[str, str, mock.Mock]:
        """`serve` up to the point where it would answer: (what it printed, what it warned of, the server it made)."""
        srv = mock.Mock()
        srv.server_address = (bound or host, 8070)
        srv.serve_forever.side_effect = KeyboardInterrupt
        with mock.patch.object(server, "ThreadingHTTPServer", return_value=srv), mock.patch.object(server, "TOKEN", token), \
                mock.patch.object(server.sessions, "remote", lambda: False), mock.patch.object(server.sessions, "store", lambda: "a store"), \
                mock.patch.object(server.jobs, "first_start"), mock.patch.object(server.tricks, "LAYER_SOURCE", None), \
                mock.patch("sys.stdout", io.StringIO()) as out, mock.patch("sys.stderr", io.StringIO()) as err:
            server.serve(host, 8070, warm=False)
        return out.getvalue(), err.getvalue(), srv

    def test_it_warns_where_others_reach_it_without_a_token(self):
        for host in ("0.0.0.0", "192.168.1.20", "::"):
            out, err, srv = self.start(host, "")
            self.assertIs(srv.local, False, host)
            self.assertIn("WARNING", err, host)
            self.assertIn("ACROSCOPE_TOKEN", err)
            self.assertIn("deletes", err)
            self.assertNotIn("other machines reach", err)              # it cannot see where a container's port is published
            self.assertIn("127.0.0.1, as compose.example.yaml", err)
            self.assertGreaterEqual(len(err.strip().splitlines()), 3)     # loud: lines of its own, not a word on the first
            self.assertNotIn("WARNING", out)

    def test_it_does_not_where_it_listens_on_its_own_machine_or_asks_for_a_token(self):
        for host, bound, token, local in (("127.0.0.1", None, "", True), ("localhost", "127.0.0.1", "", True), ("::1", None, "", True), ("127.0.0.1", None, TOKEN, True),
                                          ("0.0.0.0", None, TOKEN, False), ("192.168.1.20", None, TOKEN, False)):
            out, err, srv = self.start(host, token, bound)
            self.assertEqual(err, "", (host, token))
            self.assertIs(srv.local, local, host)
            self.assertNotIn(TOKEN, out)
            self.assertEqual("token" in out, bool(token), out)

    def test_it_does_not_start_with_a_token_too_easy_to_guess_or_to_send(self):
        for token in ("tiny", "x" * 15, "has a space in it, long enough", "tab\there-and-long-enough", "ünïcödé-and-long-enough", "line\nbreak-and-long-enough"):
            with mock.patch.object(server, "ThreadingHTTPServer") as made, mock.patch.object(server, "TOKEN", token), \
                    mock.patch.object(server.sessions, "remote", lambda: False), self.assertRaises(SystemExit) as no:
                server.serve("127.0.0.1", 8070, warm=False)
            self.assertIn("ACROSCOPE_TOKEN", str(no.exception.code))
            self.assertNotIn(token, str(no.exception.code))
            made.assert_not_called()
        self.assertIsNone(guard.unfit("x" * 16))
        self.assertIsNone(guard.unfit("0123456789abcdef0123456789abcdef"))
        self.assertIsNone(guard.unfit("pAss-phr4se/with+signs=and~more!"))


class GuardTest(unittest.TestCase):
    def test_the_token_is_compared_in_constant_time(self):
        """Every comparison with the token, of the header and of the cookie, goes through hmac.compare_digest, and
        on bytes: a token that is no ASCII, sent by whoever, is a wrong one and no error. What is compared is a
        digest of each side, so that a guess of another length takes as long as one of the right length."""
        import email.message
        seen = []
        real = guard.hmac.compare_digest
        with mock.patch.object(guard.hmac, "compare_digest", side_effect=lambda a, b: (seen.append((a, b)), real(a, b))[1]):
            for name, value, ok in (("Authorization", f"Bearer {TOKEN}", True), ("Authorization", "Bearer wrong", False), ("Authorization", "Bearer wr\u00f6ng", False),
                                    ("Cookie", f"{guard.COOKIE}={guard.cookie_for(TOKEN)}", True), ("Cookie", f"{guard.COOKIE}=wrong", False),
                                    ("Cookie", f"{guard.COOKIE}=wr\u00f6ng", False)):
                h = email.message.Message()
                h[name] = value
                before = len(seen)
                self.assertIs(guard.carries(h, TOKEN), ok, value)
                self.assertGreater(len(seen), before, value)
            self.assertIs(guard.typed(TOKEN, TOKEN), True)
            self.assertIs(guard.typed("wr\u00f6ng\udcff", TOKEN), False)
            self.assertIs(guard.typed(TOKEN[:-1], TOKEN), False)
            self.assertIs(guard.typed(TOKEN + "x", TOKEN), False)
            self.assertIs(guard.typed("", TOKEN), False)
            self.assertTrue(all(isinstance(a, bytes) and isinstance(b, bytes) for a, b in seen))
            self.assertEqual({(len(a), len(b)) for a, b in seen}, {(32, 32)})
            self.assertNotIn(TOKEN.encode(), [b for _, b in seen])
        odd = email.message.Message()                                    # a value the parser gave up on is no token, and no error
        odd["Authorization"] = f"Bearer {TOKEN}\udcff"
        odd["Cookie"] = f"{guard.COOKIE}={guard.cookie_for(TOKEN)}\udcff"
        self.assertIs(guard.carries(odd, TOKEN), False)
        odd["Origin"] = "http://x\udcff"
        self.assertIs(guard.foreign(odd), True)
        self.assertNotEqual(guard.cookie_for(TOKEN), guard.cookie_for(TOKEN + "x"))
        src = inspect.getsource(guard)
        self.assertNotRegex(src, r"==\s*token|token\s*==|!=\s*token|token\s*!=")


# ---- the CLI on another machine --------------------------------------------------------------------------------------

class ClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Server(token=TOKEN)
        cls.addClassCleanup(cls.s.close)
        Remote(cls.s.url, TOKEN).refresh(S, probe_videos=False)

    def cli(self, *args, home: Path | None = None, **env) -> subprocess.CompletedProcess:
        e = {k: v for k, v in os.environ.items() if k != "ACROSCOPE_TOKEN"}
        e.update(ACROSCOPE_URL=self.s.url, ACROSCOPE_CACHE=str(self.s.root / "client-cache"), HOME=str(home or self.s.root / "nobody"), **env)
        return subprocess.run([sys.executable, "-m", "acroscope.cli", *args], env=e, capture_output=True, text=True, timeout=120)

    def test_the_client_sends_the_token_with_every_request(self):
        r = Remote(self.s.url, TOKEN)
        self.assertEqual([s["session"] for s in r.sessions()], [S])
        r.set_note(S, "a note through the token")                          # a write
        self.assertEqual(r.load(S)["note"], "a note through the token")
        out = self.s.root / "fetched"
        self.assertEqual(Path(r.fetch(str(self.s.root / "cache" / "made.txt"), out)).read_text(), "a file a command made")   # a file a command made
        self.assertEqual(Path(r.fetch_log("a.bbl", out)).read_bytes()[:9], b"H Product")                                    # and a log as it is
        self.assertEqual(r.cli(["sessions"])["code"], 0)                   # a command run on the server, as a job that is polled
        for none in (Remote(self.s.url), Remote(self.s.url, ""), Remote(self.s.url, "wrong-wrong-wrong-wrong")):
            for call in (lambda: none.sessions(), lambda: none.set_note(S, "x"), lambda: none.fetch_log("a.bbl", self.s.root / "no"), lambda: none.cli(["sessions"]),
                         lambda: none.fetch(str(self.s.root / "cache" / "made.txt"), self.s.root / "no")):
                with self.assertRaises(RemoteError) as no:
                    call()
                self.assertIn("ACROSCOPE_TOKEN", str(no.exception))        # what to do about it, in one line
                self.assertIn("~/.config/acroscope/token", str(no.exception))
        self.assertFalse((self.s.root / "no").exists())
        self.assertEqual(r.load(S)["note"], "a note through the token")
        self.assertNotIn(TOKEN, repr(r))

    def test_the_cli_takes_it_from_the_environment_or_its_file_beside_the_url(self):
        home = self.s.root / "home"
        (home / ".config" / "acroscope").mkdir(parents=True)
        (home / ".config" / "acroscope" / "token").write_text(TOKEN + "\n")
        ok = self.cli("places", ACROSCOPE_TOKEN=TOKEN)
        self.assertEqual((ok.returncode, ok.stderr), (0, ""))
        self.assertEqual(self.cli("places", home=home).returncode, 0)                                    # the file
        self.assertEqual(self.cli("sessions", home=home).returncode, 0)                                  # a command that runs on the server
        self.assertEqual(self.cli("places", home=home, ACROSCOPE_TOKEN=f"  {TOKEN}\n").returncode, 0)    # as a line of a file would be
        for env in ({}, {"ACROSCOPE_TOKEN": "not-the-servers-token"}):
            r = self.cli("places", **env)
            self.assertEqual((r.returncode, r.stdout), (1, ""), env)
            self.assertRegex(r.stderr, r"^acroscope: GET /api/places: .*ACROSCOPE_TOKEN.*\n$")            # one line, no traceback
        self.assertEqual(self.cli("places", home=home, ACROSCOPE_TOKEN="not-the-servers-token").returncode, 1)   # the environment's, when both say one
        self.assertEqual(self.cli("places", home=home, ACROSCOPE_TOKEN="").returncode, 1)                 # set but empty: none, the file not read
        for args in (("--version",), ("places",)):
            r = self.cli(*args, home=home)
            self.assertNotIn(TOKEN, r.stdout + r.stderr, args)

    def test_what_is_no_token_on_the_clients_side_is_said_in_one_line_and_never_shown(self):
        """A token file with a second line, a line break in the variable, quotes a word processor made, a file in
        another encoding or one that cannot be read: one line that says where to look, and never what was found
        there. (A header refuses such a value with an error that quotes it.)"""
        home = self.s.root / "home3"
        (home / ".config" / "acroscope").mkdir(parents=True)
        f = home / ".config" / "acroscope" / "token"
        odd = [(TOKEN + "\n# my server\n").encode(), (TOKEN + " " + TOKEN).encode(), f"\u201c{TOKEN}\u201d".encode(), TOKEN.encode("utf-16"), (TOKEN + "\r\nX-More: 1").encode(),
               b"\xff\xfe" + TOKEN.encode()]
        for held in odd:
            f.write_bytes(held)
            # the API, and for the first of them a command on the server and a file fetched too
            for args in (("places",), ("sessions",), ("fetch-log", "a", "--to", str(self.s.root / "fl")))[:3 if held is odd[0] else 1]:
                r = self.cli(*args, home=home)
                self.assertEqual((r.returncode, r.stdout), (1, ""), (held[:30], args))
                self.assertRegex(r.stderr, r"^acroscope: [^\n]*is no token[^\n]*~/\.config/acroscope/token[^\n]*\n$", (held[:30], args))
                self.assertNotIn(TOKEN, r.stderr)
        self.assertEqual(self.cli("--version", home=home).returncode, 0)                    # what needs no server is not held up
        for said in (TOKEN + "\nX-More: 1", f"{TOKEN} {TOKEN}"):
            r = self.cli("places", ACROSCOPE_TOKEN=said)
            self.assertEqual((r.returncode, r.stdout), (1, ""), said[-12:])
            self.assertRegex(r.stderr, r"^acroscope: [^\n]*is no token[^\n]*ACROSCOPE_TOKEN[^\n]*\n$")
            self.assertNotIn(TOKEN, r.stderr)
        if os.geteuid():                                                 # root reads what nobody may
            f.write_text(TOKEN)
            f.chmod(0)
            self.addCleanup(f.chmod, 0o600)
            r = self.cli("places", home=home)
            self.assertEqual((r.returncode, r.stdout), (1, ""))
            self.assertRegex(r.stderr, r"^acroscope: [^\n]*is no token[^\n]*~/\.config/acroscope/token[^\n]*\n$")   # not the server's 401 for a request sent without one
        with self.assertRaises(RemoteError) as no:
            Remote(self.s.url, TOKEN + "\n")
        self.assertNotIn(TOKEN, str(no.exception))

    def test_a_server_reads_no_file_for_its_token(self):
        """The file is the CLI's, for the server it is a client of. A server started on the same machine asks for the
        token its own environment says, or for none."""
        home = self.s.root / "home2"
        (home / ".config" / "acroscope").mkdir(parents=True)
        (home / ".config" / "acroscope" / "token").write_text(TOKEN)
        code = "from acroscope import config; print(repr(config.TOKEN), repr(config.SERVER_TOKEN))"
        run = lambda **env: subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                                           env={**{k: v for k, v in os.environ.items() if k not in ("ACROSCOPE_TOKEN", "ACROSCOPE_URL")}, "HOME": str(home), **env}).stdout.strip()
        self.assertEqual(run(ACROSCOPE_URL=""), "'' ''")                                    # a server, or a CLI on its own database
        self.assertEqual(run(ACROSCOPE_URL="http://127.0.0.1:1"), f"'' {TOKEN!r}")          # a client
        self.assertEqual(run(ACROSCOPE_URL="", ACROSCOPE_TOKEN="from-the-environment"), "'from-the-environment' ''")
        self.assertEqual(run(ACROSCOPE_URL="http://127.0.0.1:1", ACROSCOPE_TOKEN="from-the-environment"), "'from-the-environment' 'from-the-environment'")
        self.assertEqual(run(ACROSCOPE_URL="http://127.0.0.1:1", ACROSCOPE_TOKEN=""), "'' ''")

    def test_the_token_goes_to_the_server_it_is_for_and_no_further(self):
        """A server that sends the client on elsewhere (a proxy's login page on another host) does not get the token
        carried there."""
        seen = {}

        class Elsewhere(BaseHTTPRequestHandler):
            def do_GET(self):
                seen[self.server.name] = self.headers.get("Authorization")
                if self.server.name == "first":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{second.server_address[1]}/api/places")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"[]")

            def log_message(self, *a):
                pass

        first, second = ThreadingHTTPServer(("127.0.0.1", 0), Elsewhere), ThreadingHTTPServer(("127.0.0.1", 0), Elsewhere)
        first.name, second.name = "first", "second"
        for srv in (first, second):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
        r = Remote(f"http://127.0.0.1:{first.server_address[1]}", TOKEN)
        self.assertEqual(r.places(), [])
        self.assertEqual(seen, {"first": f"Bearer {TOKEN}", "second": None})
        seen.clear()
        r.fetch("/x", self.s.root / "elsewhere")
        self.assertEqual(seen, {"first": f"Bearer {TOKEN}", "second": None})


if __name__ == "__main__":
    unittest.main()
