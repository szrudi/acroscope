"""The player and the API: a stdlib HTTP server for one HTML page, JSON endpoints over the database, and the clips
as static files with Range support (seeking needs it). The server owns the database; the CLI on another machine
uses these endpoints (remote.Remote). Writes go through the same functions as the CLI.

Every request comes in through one door (Handler._door): the drop's own routes first, which ask for a device's
token; then who the server answers at all (guard: the token, another site's write, the name it is asked under);
then the routes.

The data dir is only walked in the background (jobs: a scan at start, every SCAN_EVERY seconds, and on request):
a page open never waits on the Drive mount."""
import ipaddress
import json
import math
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse, urlsplit

from . import drop, guard, jobs
from .. import COMMIT, __version__, ingest, share, tricks
from ..analyse import events, lanes, metrics
from ..ingest import trash
from ..match import manual
from ..review import moments
from ..sources import blackbox, osdprofile, video
from ..store import db, edits, sessions
from ..config import BLACKBOX_DIR, CACHE_DIR, DROP_URL, LABEL, SHARE_PUSH, SHARE_URL, TOKEN, VIDEOS_DIR


STATIC = Path(__file__).parent.parent / "static"
mimetypes.add_type("application/manifest+json", ".webmanifest")
_lock = threading.Lock()
# a share request's keys and their types (#57): what POST /api/share and /api/share/preview accept, nothing else
SHARE_BODY = {"moment": str, "video": str, "text": str, "expires": str, "preview": str, "sticks": bool, "audio": bool,
              "start": float, "end": float, "pad": float, "poster": float}


DRAIN = 4 << 20                  # bytes of a turned-away request's body read and thrown away, so the answer arrives
DRAIN_WAIT = 2                   # seconds that may take
LOGIN_MAX = 4096                 # bytes the page that asks for the token may send back
# Sent with every page: only a page of the same origin may show it in a frame (the player frames the share preview).
# Under another origin's page, a click meant for that page would land on the player.
OWN_FRAMES = "frame-ancestors 'self'"
OSD_PROBE_TIMEOUT = 180          # seconds an OSD tab look (a frame read, a grid fit, the fonts ranked) may take in its child


def osd_probe(body: dict) -> dict:
    """The configuration page's OSD look at one frame (#10): read it with a profile, fit the grid on it, or rank the
    fonts. Pure Python for seconds, so in a child (osdprofile.main), never in this thread; the clip is resolved
    here, by name, like everything a client names."""
    if not isinstance(body, dict) or not isinstance(body.get("profile"), dict) or not isinstance(body.get("session"), str) \
            or not isinstance(body.get("video", ""), (str, int)):
        raise ValueError("a look takes {profile, session, video, t, op: probe|fit|fonts}")
    op = body.get("op", "probe")
    if op not in ("probe", "fit", "fonts"):
        raise ValueError(f"op {op!r}: probe, fit or fonts")
    t = body.get("t", 0)
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) or t < 0:
        raise ValueError("t: a time in the clip, in seconds")
    name = body["session"]
    path = _under(VIDEOS_DIR, name, sessions.resolve_clip(name, str(body.get("video", ""))))
    if not path.is_file():
        raise FileNotFoundError(f"{name}/{path.name}: no such clip")
    req = {"op": op, "profile": body["profile"], "path": str(path), "times": [float(t)]}
    try:
        r = subprocess.run([sys.executable, "-m", "acroscope.sources.osdprofile"], input=json.dumps(req), capture_output=True, text=True,
                           timeout=OSD_PROBE_TIMEOUT, env=dict(os.environ, ACROSCOPE_URL=""))
    except subprocess.TimeoutExpired:
        raise ValueError(f"the OSD look ({op}) took longer than {OSD_PROBE_TIMEOUT} s: try one frame with fewer fonts, or upload the .mcm") from None
    try:
        out = json.loads(r.stdout)
    except ValueError:
        print(f"osd look ({op}) failed: {r.stderr.strip()[-2000:]}", file=sys.stderr, flush=True)   # the server's log, not the client
        raise ValueError(f"the OSD look ({op}) failed; the server's log says why") from None
    if out.get("error"):
        raise ValueError(out["error"])
    return out


def osd_derive(body: dict) -> dict:
    """A profile from what the page has: a dump's text, or the settings kept from one, with a font by name or the
    .mcm of the pilot's own; or a profile as it is (a stored one, its font in it) with another grid. {profile,
    layout (no templates), glyphs}."""
    if not isinstance(body, dict):
        raise ValueError("derive takes {dump | settings | profile, font | mcm, grid}")
    for k in ("dump", "mcm", "font", "name", "note", "version"):
        if body.get(k) is not None and not isinstance(body[k], str):
            raise ValueError(f"{k}: text")
    for k in ("settings", "profile", "grid"):
        if body.get(k) is not None and not isinstance(body[k], dict):
            raise ValueError(f"{k}: an object")
    if body.get("profile") is not None:
        osdprofile.check_types(body["profile"])
    grid = body.get("grid") if isinstance(body.get("grid"), dict) else None
    if isinstance(body.get("profile"), dict) and not body.get("font") and not body.get("mcm"):
        prof = {**body["profile"], "grid": {**(body["profile"].get("grid") or {}), **(grid or {})}}
    elif isinstance(body.get("dump"), str) and body["dump"].strip():
        prof = osdprofile.make(body["dump"], font=body.get("font"), mcm=body.get("mcm"), grid=grid)
    elif isinstance(body.get("settings"), dict) or isinstance(body.get("profile"), dict):
        old = body.get("profile") or {}
        settings = body.get("settings") or old.get("settings") or {}
        text = "\n".join(f"set {k} = {v}" for k, v in settings.items())
        prof = osdprofile.make(text, font=body.get("font"), mcm=body.get("mcm"), grid={**(old.get("grid") or {}), **(grid or {})},
                               note=old.get("note") or "")
        prof["version"] = body.get("version") or old.get("version")
    else:
        raise ValueError("paste the dump (`diff all` from the Betaflight CLI)")
    if isinstance(body.get("note"), str) and body["note"]:
        prof["note"] = body["note"]
    lay = osdprofile.derive(prof, body.get("name") or "profile")
    return {"profile": prof, "layout": osdprofile._public(lay), "glyphs": osdprofile.glyphs(prof)}


def _under(root: Path, *parts: str) -> Path:
    """root/parts, refused when it would leave root (a '..' or an encoded slash inside a path segment). Lexical,
    so a session folder that is a symlink to somewhere else still serves."""
    p = root.joinpath(*parts)
    if not Path(os.path.normpath(p)).is_relative_to(Path(os.path.normpath(root))):
        raise FileNotFoundError(f"{'/'.join(parts)}: not under {root.name}")
    return p


def drop_host(url: str) -> tuple[str, int | None] | None:
    """The drop's own host, from `ACROSCOPE_DROP_URL` (http or https, the scheme may be left out): (name, None) for a
    host name, which is the drop's on any port; (address, port) for an IP address, which is the drop's on that port
    only (the server is reached by address too, on a port of its own). None when no host can be read from it."""
    if "://" in url:
        if url.partition("://")[0].lower() not in ("http", "https"):
            return None
    elif not url.startswith("//") and not re.fullmatch(r"[^/:@\s]+(:[0-9]+)?(/.*)?", url):
        return None
    try:
        u = urlsplit(url if "//" in url else "//" + url)
        name, port = (u.hostname or "").rstrip("."), u.port
    except ValueError:                     # a port that is no number, brackets that close nothing
        return None
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return (name, None) if re.fullmatch(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*", name) else None
    return name, port or {"http": 80, "https": 443}.get(u.scheme.lower(), 80)


def _asked(host: str) -> tuple[str, str]:
    """(name, port) of a Host, read as a proxy reads one to pick its site: a port split off where there is one (after
    a name with no colon, or after brackets), then brackets taken off whatever they are round, the case and a final
    dot left out."""
    host = host.strip().lower()
    m = re.fullmatch(r"(\[[^\]]*\]|[^:]*):([^:\]]*)", host)
    name, port = m.groups() if m else (host, "")
    return name.strip("[]").rstrip("."), port


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle(self):
        """A client that went away is no error: one that resets a connection it kept open and no longer wants (a phone
        does, to an idle one), or leaves in the middle of an answer. There is nobody to answer and nothing to log."""
        try:
            super().handle()
        except ConnectionError:
            pass

    def log_request(self, code="-", size="-"):  # quieter: what went well is not logged
        if str(getattr(code, "value", code)) not in ("200", "201", "204", "206", "304"):     # 201, 204: the drop's, one per piece
            super().log_request(code, size)

    def log_message(self, fmt, *args):
        # Not the token: a client that put it into an address (where it does not count) would have it written down
        # here, as it is or spelled in %XX. Taken out before the line is cut, so that no part of it is left at the
        # cut. And by its start: a request line is up to 64 kB of anybody's making, and every refusal is logged
        if TOKEN:
            args = [self._without_the_token(a) if isinstance(a, str) else a for a in args]
        args = [a[:300] + "..." if isinstance(a, str) and len(a) > 300 else a for a in args]
        super().log_message(fmt, *args)

    @staticmethod
    def _without_the_token(line: str) -> str:
        """The line, or the line read plain (an address spells itself in %XX, and the way to /login spells it once
        more) where that is what shows the token."""
        held = (TOKEN, guard.cookie_for(TOKEN))
        plain = line
        for _ in range(4):
            if any(secret in plain for secret in held):
                for secret in held:
                    plain = plain.replace(secret, "[the token]")
                return plain
            plain = unquote(plain)
        return line

    # ---- helpers
    def _json(self, obj, code=200, close=False, headers: dict | None = None):
        """`close`: the connection ends with this answer (the request's body was not read)."""
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if close:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":           # a HEAD with a body corrupts the next request on a keep-alive connection
            self.wfile.write(body)

    def _failed(self, e: BaseException, said: str, code: int):
        """An edit that failed: `said`, and what it noted (a folder it could not put back), which the log keeps too."""
        notes = getattr(e, "__notes__", [])
        for line in [said, *notes] if notes else []:                     # a line each: a long one is cut short
            self.log_error("%s", line)
        return self._json({"error": "; ".join([said, *notes])}, code)

    def _text(self, text: str, filename: str | None = None, code=200):
        """A text body made here (a tricks file exported), as a download when `filename` is given."""
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _file(self, path: Path, ctype=None, cache="no-store", download=False):
        if not path.is_file():
            return self._json({"error": f"{path.name}: not found"}, 404)
        size = path.stat().st_size
        ctype = ctype or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng or "")
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:  # suffix range
                start = max(0, size - int(m.group(2)))
            if start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            end = min(end, size - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        length = end - start + 1
        self.send_header("Content-Type", ctype)
        if ctype.startswith("text/html"):          # by what is sent, not by its address: the player is also /static/index.html
            self.send_header("Content-Security-Policy", OWN_FRAMES)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", cache)
        if download:                         # saved under its own name, not shown (RFC 5987: any name, no header injection)
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(path.name, safe='')}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                left -= len(chunk)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        self._body_read = True
        return json.loads(self.rfile.read(n) or b"{}")

    # ---- routes
    def _drop(self) -> bool:
        """A request under /drop/ (the door a paired device uploads through, #75) goes to its own routes, which ask
        for the device's token; True when the request was answered here.

        A path with a . or .. segment is nowhere, on every route: a proxy that lets /drop/ past its login matches the
        path decoded and with its dots resolved, and sends it on as written, so /api/sessions/../../drop/x would pass
        as the drop's and be routed here as the API's. The dots are looked for as the proxy sees them: in everything
        sent before the query, decoded as a whole. An encoded slash hides none (/api/sessions/x%2F..%2F..%2F..%2Fdrop),
        and neither does a ; or a # that a URL parser cuts off as a parameter or a fragment
        (/api/sessions;%2F..%2F..%2Fdrop).

        Where the drop has a host of its own, a request under that host's name gets the drop and nothing else: that
        host is then no way to the API even where the proxy and this server read a path differently. It holds as
        long as the proxy hands the name on, as the Host or beside it (X-Forwarded-Host)."""
        if any(seg in (".", "..") for seg in unquote(self.path.partition("?")[0]).split("/")):
            self._json({"error": "not found"}, 404, close=True)
            return True
        parts = [unquote(p) for p in urlparse(self.path).path.strip("/").split("/") if p]
        if parts[:1] == ["drop"]:
            drop.handle(self, parts[1:])
            return True
        if self._at_the_drops_host():
            self._json({"error": "not found"}, 404, close=True)
            return True
        return False

    def _at_the_drops_host(self) -> bool:
        """The request names the drop's own host (`ACROSCOPE_DROP_URL`): in its Host, in the name a proxy says it was
        asked under, or in a request target in absolute form. A host name by the name alone: a port says nothing about
        the site a proxy picked. An address with its port: the server is reached by address on its own. An address
        that names no host (serve does not start with one) leaves nothing but the drop."""
        if not DROP_URL:
            return False
        own = drop_host(DROP_URL)
        if own is None:
            return True
        asked = [self.headers.get("Host") or ""] + [name for line in self.headers.get_all("X-Forwarded-Host") or [] for name in line.split(",")]
        if self.path.lower().startswith(("http://", "https://")):
            asked.append(urlsplit(self.path).netloc.rpartition("@")[2])
        name, port = own
        for a, p in map(_asked, asked):
            if a == name and (port is None or p == str(port) or (p == "" and port in (80, 443))):
                return True
        return False

    # ---- the door
    def _door(self):
        """Every request, whatever its method: one whose address cannot be read is turned away, the drop's go to
        its own door (a device's token), then who is answered at all, then the routes. A method gets no way in of
        its own."""
        if not hasattr(self.headers, "get_all"):
            self.headers = self.MessageClass()       # a request with no version (HTTP/0.9) has no headers: a newer Python hands over a dict
        if self._misspelt() or self._drop() or self._kept_out():
            return
        self._body_read = False
        route = {"GET": self._get, "HEAD": self._get, "POST": self._post, "DELETE": self._delete}.get(self.command)
        if route is None:
            return self.send_error(501, f"Unsupported method ({self.command!r})")       # as for any method the server has not
        route()
        # a body the route did not read is read here and thrown away, or the connection ends: what a request
        # sent along is never the start of the next request on its connection
        if not self._body_read and not self.close_connection and not self._drain():
            self.close_connection = True

    do_GET = do_HEAD = do_POST = do_DELETE = do_PATCH = do_OPTIONS = _door      # PATCH and OPTIONS: only the drop has them

    def _misspelt(self) -> bool:
        """An address that cannot be read at all (brackets round what is no address) is a 400 here, before anything
        reads it: an error of the server's own would quote it."""
        try:
            urlparse(self.path)
        except ValueError:
            return self._refuse(400, "an address that cannot be read")
        return False

    def _kept_out(self) -> bool:
        """Who the server answers (#10), asked of every request that is not the drop's before any route sees it; True
        when the request was answered here. In this order:

        A body whose end cannot be told is not taken: chunked, a length that is no number, two lengths, or a header
        line that cannot be read (the parser drops it and every header after it, the length among them). A proxy
        in front may read such a request's end elsewhere than this server does, and what is left over would be taken
        for the next request on the connection, somebody else's, token and all. Nor a body on a GET or a HEAD: no
        route reads one, and the page that asks for the token is a GET that anybody is answered.

        Under a name, only with a token: a server that listens on its own machine alone and asks for none is asked
        for by address or as localhost. A page from anywhere whose name is made to point at this machine is, to the
        browser, the server's own page, and its requests come under that name. A server that listens beyond its
        machine cannot know its names (a reverse proxy's, the home network's); it asks for none, and is open.

        No write from another site's page, token or not: without a token there is nothing else to stop one, and
        with one the page that asks for it takes a write too.

        The token, where the server has one: in the header or as the cookie, on every route. The page that asks for
        it is what holds nothing; the player and the configuration page lead there."""
        lengths = self.headers.get_all("Content-Length") or []
        if self.headers.defects:
            return self._refuse(400, "a header line that cannot be read: the request is not taken")
        if self.headers.get("Transfer-Encoding") is not None or len(lengths) > 1 or not all(re.fullmatch(r"[0-9]{1,19}", n.strip(" \t")) for n in lengths):
            return self._refuse(400, "a request says how long its body is, once and as a number of bytes (Content-Length): a chunked body is not taken")
        if self.command in ("GET", "HEAD") and any(int(n) for n in lengths):
            return self._refuse(400, f"a {self.command} is sent without a body")
        local = getattr(self.server, "local", None)                    # None: not started by serve(), which says
        if not TOKEN and local and not all(self._own(h) for h in self.headers.get_all("Host") or [""]):
            return self._refuse(403, "this server listens on its own machine alone and asks for no token: it answers by address or as localhost, "
                                     "not under another name. To have it serve under a name (a reverse proxy's), set ACROSCOPE_TOKEN")
        write = self.command not in ("GET", "HEAD")
        if write and guard.foreign(self.headers):
            return self._refuse(403, "a write from another site's page is not taken (the browser says where one comes from: Sec-Fetch-Site, Origin). "
                                     "Behind a reverse proxy, have it pass the Host on with its port, or the name and port it was asked under as X-Forwarded-Host")
        u = urlparse(self.path)
        parts = [unquote(p) for p in u.path.strip("/").split("/") if p]
        if parts == ["login"] and self.command in ("GET", "HEAD", "POST"):
            return self._login(u.query)
        if not TOKEN or guard.carries(self.headers, TOKEN):
            return False
        if not write and parts in ([], ["config"]):
            return self._to(302, "/login?next=" + quote(self.path, safe=""))
        return self._refuse(401, "this server asks for its token. The CLI sends ACROSCOPE_TOKEN, or the one line of ~/.config/acroscope/token; "
                                 "a browser is asked for it when the player is opened", {"WWW-Authenticate": "Bearer"})

    @staticmethod
    def _own(host: str) -> bool:
        name, port = _asked(host)
        return (port == "" or port.isdigit()) and guard.own_name(name)

    def _drain(self) -> bool:
        """What a request sent along, read and thrown away: before an answer that does not want it (an answer written
        over an unread body can be lost with the connection, and whoever is turned away is to read why), or after a
        route that did not read it. Within bounds, DRAIN bytes and DRAIN_WAIT seconds; True when nothing of it is
        left on the connection."""
        length = (self.headers.get("Content-Length") or "").strip(" \t")
        said = int(length) if re.fullmatch(r"[0-9]{1,19}", length) else 0
        left, until = min(said, DRAIN), time.monotonic() + DRAIN_WAIT
        try:
            while left and (wait := until - time.monotonic()) > 0:
                self.connection.settimeout(wait)
                got = self.rfile.read1(min(1 << 16, left))
                if not got:
                    break
                left -= len(got)
        except OSError:
            pass
        finally:
            try:
                self.connection.settimeout(None)
            except OSError:
                pass
        return left == 0 and said <= DRAIN

    def _refuse(self, code: int, said: str, headers: dict | None = None) -> bool:
        """Turned away before any route. The connection ends with the answer: nothing left of the request is taken
        for the next one."""
        self._drain()
        self._json({"error": said}, code, close=True, headers=headers)
        return True

    def _to(self, code: int, where: str, cookie: str | None = None) -> bool:
        """Sent on to another page of this server."""
        self.send_response(code)
        self.send_header("Location", where)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        return True

    @staticmethod
    def _back(query: str) -> str:
        """Where the page that asks for the token leads back to: the player or the configuration page, with what was
        asked of it. Never anywhere else, whatever `next` says."""
        asked = parse_qs(query).get("next", ["/"])[0]
        try:
            u = urlsplit(asked)
        except ValueError:
            return "/"
        if u.scheme or u.netloc or u.path not in ("/", "/config") or re.search(r"[\x00-\x20\\\x7f]", asked):
            return "/"
        return u.path + ("?" + quote(u.query, safe="=&%+") if u.query else "")

    def _login(self, query: str) -> bool:
        """/login, the page that asks for the token: a form, and what it sends. The right token is answered with a
        cookie that stands for it (guard.cookie_for) and the way back; a wrong one with the page again. The token
        comes in a body, never in an address: an address is kept in histories and written into logs."""
        back = self._back(query)
        if self.command != "POST":
            if not TOKEN or guard.carries(self.headers, TOKEN):       # nothing to ask for
                return self._to(302, back)
            return self._ask()
        length = (self.headers.get("Content-Length") or "").strip(" \t")        # a number, or none: _kept_out saw to it
        if not length or int(length) > LOGIN_MAX:
            self._drain()
            return self._ask(wrong=True, close=True)
        given = parse_qs(self.rfile.read(int(length)).decode("ascii", "replace"), keep_blank_values=True).get("token", [])
        if not TOKEN:
            return self._to(303, back)
        if len(given) != 1 or not guard.typed(given[0].strip(), TOKEN):      # as a paste brings it: no token has a space in it
            return self._ask(wrong=True)
        https = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower() == "https"   # the first proxy's: the browser's side
        return self._to(303, back, f"{guard.COOKIE}={guard.cookie_for(TOKEN)}; Path=/; Max-Age={guard.COOKIE_AGE}; HttpOnly; SameSite=Lax" + ("; Secure" if https else ""))

    def _ask(self, wrong: bool = False, close: bool = False) -> bool:
        """The page itself; `wrong` after a token that was not it (never said back)."""
        page = (STATIC / "login.html").read_text().replace("<!-- said -->", '<p class="bad">That is not the token.</p>' if wrong else "")
        body = page.encode()
        self.send_response(401 if wrong else 200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Security-Policy", OWN_FRAMES)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if close:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        return True

    # ---- the routes
    def _get(self):
        u = urlparse(self.path)
        parts = [unquote(p) for p in u.path.strip("/").split("/") if p]
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if not parts:
                return self._file(STATIC / "index.html", "text/html; charset=utf-8")
            if parts == ["config"]:                                 # the configuration page (#45)
                return self._file(STATIC / "config.html", "text/html; charset=utf-8")
            if parts[0] == "static" and 2 <= len(parts) <= 3:          # static/<file> or static/brand/<file>
                return self._file(_under(STATIC, *parts[1:]), cache="max-age=3600")
            if parts[0] == "video" and len(parts) == 3:
                return self._file(video.playable(_under(VIDEOS_DIR, parts[1], parts[2])), "video/mp4", "private, max-age=3600")
            if parts[0] == "blackbox" and len(parts) == 2:              # a log as it is, for Blackbox Explorer
                p = _under(BLACKBOX_DIR, parts[1])
                # only a log, only in blackbox/ itself, never through a link (_under is lexical)
                if not parts[1].lower().endswith(".bbl") or "/" in parts[1] or p.is_symlink():
                    return self._json({"error": f"{parts[1]}: not a log"}, 404)
                return self._file(p, "application/octet-stream", download=True)
            if parts[0] == "frame" and len(parts) == 4:
                return self._file(video.frame(_under(VIDEOS_DIR, parts[1], parts[2]), float(parts[3])), "image/jpeg", "private, max-age=86400")
            if parts[0] == "share-preview":                             # a bundle rendered for the player's look (#57): cache only, by id
                name = parts[2] if len(parts) == 3 else "index.html"       # /share-preview/<id>/ is the page, its files beside it
                if len(parts) not in (2, 3) or not share.preview_ok(parts[1]) or name not in ("index.html", "clip.mp4", "poster.jpg"):
                    return self._json({"error": "not a preview"}, 404)
                return self._file(share.PREVIEW_DIR / parts[1] / name, "text/html; charset=utf-8" if name == "index.html" else None)
            if parts == ["api", "shares"]:
                return self._json({"shares": share.list_shares(all=q.get("all") in ("1", "true"), session=q.get("session") or None),
                                   "public": bool(SHARE_URL), "base": SHARE_URL or None, "push": bool(SHARE_PUSH)})
            if parts[:2] == ["api", "sessions"]:
                return self._json(sessions.listing())                  # the database and the cache: never the Drive mount
            if parts == ["api", "places"]:
                return self._json(sessions.store().places())
            if parts == ["api", "inbox"]:
                return self._json(ingest.list_inbox())
            if parts == ["api", "bin"]:                                 # the clips in trash/: why, for how long
                return self._json(trash.items())
            if parts[:2] == ["api", "bin"] and len(parts) == 4 and parts[3] == "play":   # by id, never a path
                try:
                    return self._file(trash.preview(trash.find(parts[2])), "video/mp4")
                except trash.PreviewFailed as e:
                    return self._json({"error": str(e)}, e.status)
            if parts == ["api", "devices"]:                             # what may upload through the drop; never a token
                return self._json({"devices": sessions.store().devices(), "url": DROP_URL or None})
            if parts[:2] == ["api", "cli"] and len(parts) == 3:
                j = jobs.job(parts[2])
                return self._json(j if j else {"error": f"no job {parts[2]} (finished and fetched, or the server restarted)"}, 200 if j else 404)
            if parts == ["api", "file"]:                      # a file the CLI made here (a frame, a sheet): cache only
                p = Path(q.get("path", "")).resolve()
                if not p.is_relative_to(CACHE_DIR.resolve()):
                    return self._json({"error": "not a cache file"}, 403)
                return self._file(p, cache="private, max-age=86400")
            if parts == ["api", "version"]:                   # which build this server is; the commit when the build knew it
                # `open`, only when it is: nobody is asked for a token and other machines reach the server
                open_ = not TOKEN and getattr(self.server, "local", None) is False
                # `label`, only when the server was given one (ACROSCOPE_LABEL): which of a host's servers this is
                return self._json({"version": __version__, "commit": COMMIT or None, **({"open": True} if open_ else {}),
                                   **({"label": LABEL} if LABEL else {})})
            if parts[:2] == ["api", "store"]:
                return self._json({"store": repr(sessions.store()), "data": str(VIDEOS_DIR.parent)})
            if parts == ["api", "tags"]:
                return self._json(sessions.store().tags())
            if parts == ["api", "tricks"]:
                return self._json(tricks.describe(tricks.library(), q.get("craft") or None))
            if parts == ["api", "tricks", "layer"]:
                row = sessions.store().setting(tricks.LAYER_KEY)
                return self._json({"layer": row["value"] if row else {}, "updated_at": row["updated_at"] if row else None,
                                   "etag": db.etag_of(row["value"] if row else None)})
            if parts == ["api", "osd"]:                               # the derived OSD profiles (#10), as the reader sees them
                row = sessions.store().setting(osdprofile.PROFILES_KEY)
                return self._json({**osdprofile.describe(row["value"] if row else None), "updated_at": row["updated_at"] if row else None})
            if parts == ["api", "osd", "doc"]:
                row = sessions.store().setting(osdprofile.PROFILES_KEY)
                return self._json({"doc": row["value"] if row else {}, "updated_at": row["updated_at"] if row else None,
                                   "etag": db.etag_of(row["value"] if row else None)})
            if parts == ["api", "tricks", "export"]:                   # the layer as a tricks file: what is shared
                row = sessions.store().setting(tricks.LAYER_KEY)
                return self._text(tricks.export_toml(row["value"] if row else None), "acroscope-tricks.toml")
            if parts == ["api", "tag-usage"]:
                return self._json(sessions.store().tag_usage(q.get("session")))
            if parts[:2] == ["api", "session"] and len(parts) >= 3:
                name = parts[2]
                if len(parts) == 3:
                    if not sessions.store().exists(name):
                        if name not in {d.name for d in sessions.session_dirs()}:   # a GET registers nothing
                            return self._json({"error": f"{name}: no such session"}, 404)
                        sessions.refresh(name, probe_videos=False)
                    o = sessions.overview(name, cached_only=True)
                    o["blackbox_gone"] = [b for b in o["blackbox"] if not (BLACKBOX_DIR / b).is_file()]   # the player offers no download
                    for b in o["arms_pending"]:
                        jobs.decode_async(b)
                    for v in o["videos"]:
                        p = VIDEOS_DIR / name / v["file"]
                        v["playable"] = video.playable(p).name if p.exists() else None
                        if v["playable"] != v["file"]:
                            v["codec"] = "h264"          # the proxy
                        elif v.get("codec") is None and p.exists():
                            info = video.probe(p, cached_only=True)
                            v["codec"] = info["codec"] if info else None
                    if any(v.get("duration") is None or v.get("codec") is None for v in o["videos"]):
                        o["probe_pending"] = True
                        jobs.probe_async(name)
                    return self._json(o)
                if parts[3] == "data":
                    return self._json(sessions.load(name))
                if parts[3] in ("events", "series", "sticks", "metrics") and q.get("video"):
                    # a clip as the CLI takes one: its file, readable name or number (#27: a name gave []); one that
                    # is not there is a 404, not an empty answer
                    q["video"] = sessions.resolve_clip(name, q["video"])
                if parts[3] == "events":
                    s = sessions.load(name)
                    rows = []
                    for m in s["matches"]:
                        if (q.get("video") and m["video"] != q["video"]) or not jobs.indexed(m["bbl"]):
                            continue
                        for e in events.arm_events(m["bbl"], m["arm"], tricks.fingerprint()):
                            rows.append(events.on_clip(e, m))
                    return self._json(rows)
                if parts[3] == "series":
                    s = sessions.load(name)
                    out = []
                    for m in s["matches"]:
                        if m["video"] == q.get("video") and jobs.indexed(m["bbl"]):
                            out.append({"offset": m["offset"], "arm": m["arm"], "bbl": m["bbl"], **lanes.series(m["bbl"], m["arm"], float(q.get("step", 0.1)))})
                    return self._json(out)
                if parts[3] == "sticks":
                    s = sessions.load(name)
                    step = max(0.01, float(q.get("step", 0.02)))
                    return self._json([{"offset": m["offset"], "arm": m["arm"], "bbl": m["bbl"], **lanes.sticks(m["bbl"], m["arm"], step)}
                                       for m in s["matches"] if m["video"] == q.get("video") and jobs.indexed(m["bbl"])])
                if parts[3] == "metrics":
                    s = sessions.load(name)
                    t0, t1 = float(q["from"]), float(q["to"])
                    # before match_for measures the arms; a gone log measures as no length and load_arm 404s below
                    if any(jobs.log_state(m["bbl"]) == "decoding" for m in s["matches"] if m["video"] == q.get("video")):
                        return self._json({"error": "log not decoded yet, try again shortly"}, 503)
                    m = sessions.match_for(s, q["video"], t0)
                    if not m:
                        return self._json({"error": "no match"}, 404)
                    a = blackbox.load_arm(m["bbl"], m["arm"])
                    return self._json({"summary": metrics.summary(a, t0 - m["offset"], t1 - m["offset"]),
                                       "segments": metrics.rotation_segments(a, t0 - m["offset"], t1 - m["offset"])})
            return self._json({"error": "not found"}, 404)
        except FileNotFoundError as e:
            return self._json({"error": str(e)}, 404)
        except Exception as e:  # noqa: BLE001
            return self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    def _post(self):
        u = urlparse(self.path)
        parts = [unquote(p) for p in u.path.strip("/").split("/") if p]
        q = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}   # an empty etag= is a stale page, not none
        try:
            if parts == ["api", "scan"]:
                return self._json(sessions.scan())
            if parts == ["api", "cli"]:
                b = self._body()
                args = [str(x) for x in b.get("args", [])]
                if b.get("async"):
                    return self._json({"job": jobs.start_job(args)})
                return self._json(jobs.run_cli(args))
            if parts == ["api", "import"]:
                return self._json(sessions.import_json(self._body().get("session")))
            if parts[:2] == ["api", "bin"] and len(parts) == 4 and parts[3] == "restore":   # asked: the server's turn brings it in
                b = self._body()
                if not isinstance(b, dict) or not isinstance(b.get("to"), (str, type(None))):
                    return self._json({"error": "a clip is asked back with {to}: the session it comes back into, by name, or none"}, 400)
                try:
                    return self._json(trash.ask_back(parts[2], b.get("to") or None))
                except trash.NoSession as e:                           # the page asks where it goes, and sends that
                    return self._json({"error": str(e), "session": True}, 409)
            if parts[:2] == ["api", "inbox"] and len(parts) == 4 and parts[3] == "retry":
                if not sessions.store().retry_batch(parts[2]):          # a stale page's button: done meanwhile, or tried already
                    return self._json({"error": "only a failed batch is tried again"}, 409)
                return self._json({"ok": True})
            if parts == ["api", "devices"]:                             # pair a device: its token is in this answer only
                b = self._body()
                if not isinstance(b, dict):
                    return self._json({"error": "a device has a name: {name}"}, 400)
                return self._json(sessions.store().add_device(b.get("name")))
            if parts == ["api", "tags"]:
                b = self._body()
                return self._json(sessions.store().set_tag(b["name"], b["category"], b.get("color")))
            if parts == ["api", "places"]:
                b = self._body()
                if not isinstance(b, dict) or ("rename" in b and "color" in b):
                    return self._json({"error": "a place is {name, color} or {name, rename}"}, 400)
                with _lock:
                    if "rename" in b:
                        return self._json(sessions.store().rename_place(b["name"], b["rename"]))
                    return self._json(sessions.store().set_place(b["name"], b.get("color")))
            if parts == ["api", "tricks", "layer"]:
                b = self._body()                                  # the pilot's layer, whole: checked as the loader checks a file
                if not isinstance(b, dict):
                    return self._json({"error": "the layer is a table"}, 400)
                tricks.check_layer(b)                             # a LibraryError is a ValueError: 400 with the place named
                if "etag" in q:                                   # what the writer started from: another writer's change in between is a 409
                    # (an empty one too: a page that never loaded the layer does not know what it would overwrite)
                    cur = sessions.store().setting(tricks.LAYER_KEY)
                    if db.etag_of(cur["value"] if cur else None) != q["etag"]:
                        return self._json({"error": "the layer changed since you loaded it (someone else saved); it was loaded again, redo your change"}, 409)
                row = sessions.store().set_setting(tricks.LAYER_KEY, b)
                return self._json({"layer": row["value"], "updated_at": row["updated_at"], "etag": db.etag_of(row["value"])})
            if parts == ["api", "osd", "doc"]:                         # the OSD profiles, whole: every one must derive
                b = self._body()
                cur = sessions.store().setting(osdprofile.PROFILES_KEY)
                osdprofile.check_profiles(b, cur["value"] if cur else None)   # what is kept as it was is not checked again
                if q.get("etag") is not None:
                    if db.etag_of(cur["value"] if cur else None) != q["etag"]:
                        return self._json({"error": "the OSD profiles changed since you loaded them (someone else saved); they were loaded again, redo your change"}, 409)
                row = sessions.store().set_setting(osdprofile.PROFILES_KEY, b)
                return self._json({"doc": row["value"], "updated_at": row["updated_at"], "etag": db.etag_of(row["value"])})
            if parts == ["api", "osd", "derive"]:
                return self._json(osd_derive(self._body()))
            if parts == ["api", "osd", "probe"]:
                return self._json(osd_probe(self._body()))
            if parts == ["api", "tricks", "import"]:                   # a tricks file's text as the layer, whole or merged over it
                b = self._body()
                if not isinstance(b, dict) or not isinstance(b.get("text"), str):
                    return self._json({"error": "import takes {text: the tricks file, mode: replace|merge}"}, 400)
                current = sessions.store().setting(tricks.LAYER_KEY)
                table = tricks.import_table(b["text"], current["value"] if current else None, b.get("mode", "replace"))
                row = sessions.store().set_setting(tricks.LAYER_KEY, table)
                return self._json({"layer": row["value"], "updated_at": row["updated_at"], "etag": db.etag_of(row["value"])})
            if parts == ["api", "tag-categories"]:
                b = self._body()
                return self._json(sessions.store().set_category(b["name"], b.get("color")))
            if parts[:2] == ["api", "share"] and len(parts) <= 3 and (len(parts) == 2 or parts[2] == "preview" or share.token_ok(parts[2])):
                # a share from the player (#57): a preview, the share itself, or an edit of one that is up (its token)
                b = self._body()
                if not isinstance(b, dict) or not b.get("session"):
                    return self._json({"error": "a share names a session and a moment (or a clip with start and end)"}, 400)
                # every key typed before any work (#59 review: "false" was true to bool(), NaN passed float(), a number as text was a 500)
                what = {}
                for k, kind in SHARE_BODY.items():
                    v = b.get(k)
                    if v is None:
                        continue
                    if (kind is bool and not isinstance(v, bool)) or (kind is str and not isinstance(v, str)) \
                            or (kind is float and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v))):
                        return self._json({"error": f"{k}: {'true or false' if kind is bool else 'text' if kind is str else 'a number'} expected"}, 400)
                    what[k] = float(v) if kind is float else v
                if not isinstance(b.get("session"), str):
                    return self._json({"error": "session: text expected"}, 400)
                what["session"] = b["session"]
                token = parts[2] if len(parts) == 3 and parts[2] != "preview" else None
                if token is not None:
                    share.editing(token, **what)                          # an edit of another moment's: refused before a log is decoded for it
                if what.get("sticks", True):                              # the log decoding: not in this request (30 s with the GIL held)
                    s = sessions.load(what["session"])
                    vid = next((m["video"] for m in s["moments"] if m["id"] == what.get("moment")), what.get("video"))
                    if vid:
                        vid = sessions.resolve_clip(what["session"], vid)   # as resolve takes it: a number or a name too (#59 review)
                    if any(jobs.log_state(m["bbl"]) == "decoding" for m in s["matches"] if m["video"] == vid):
                        return self._json({"error": "log not decoded yet, try again shortly"}, 503)
                if parts[-1] == "preview":
                    what.pop("expires", None); what.pop("preview", None)
                    return self._json(share.preview(**what))
                return self._json(share.publish(expires=what.pop("expires", None) or None, preview_id=what.pop("preview", None), token=token, **what))
            if parts[:2] != ["api", "session"] or len(parts) != 4:
                return self._json({"error": "not found"}, 404)
            name, what, b = parts[2], parts[3], self._body()
            if not isinstance(b, dict):
                return self._json({"error": f"{what}: an object of fields expected"}, 400)
            with _lock:
                if what == "moment":
                    return self._json(moments.tag(name, b["video"], float(b["start"]), float(b["end"]), b.get("title", ""),
                                                   [t for t in tags if t] if isinstance(tags := b.get("tags", []), list) else tags, b.get("note", ""), b.get("metrics"), b.get("id")))
                if what == "note":
                    moments.set_note(name, b.get("note", ""), b.get("video"))
                    return self._json({"ok": True})
                if what == "describe":
                    return self._json(edits.describe(name, **{k: b[k] for k in ("place", "tags", "note", "date") if k in b}))
                if what == "match":                     # resolves the clip and the log like the CLI does
                    return self._json(manual.set_match(name, b["video"], b["bbl"], int(b["arm"]), float(b["offset"]), b.get("note", ""))[0])
                if what == "blackbox":
                    if b.get("add") and not sessions.store().exists(name):     # attaching makes no session
                        raise FileNotFoundError(f"{name}: no such session")
                    for f in b.get("add", []):
                        manual.attach(name, f)
                    for f in b.get("remove", []):
                        manual.detach(name, f)
                    return self._json(sessions.load(name)["blackbox"])
                if what == "purge":
                    return self._json(edits.purge(name, b.get("video"), float(b.get("days") or 0)))
                if what == "rename":
                    return self._json(edits.rename_session(name, b["name"]))
                if what == "date":
                    return self._json(edits.set_date(name, b["date"]))
                if what == "move-log":
                    return self._json(manual.move_log(name, b["bbl"], b["to"]))
                if what == "move":
                    return self._json(edits.move_clip(name, b["video"], b["to"]))
                if what == "merge":
                    return self._json(edits.merge_sessions(name, b["into"]))
            if what == "refresh":                      # walks the mount: outside the lock, it can take a while
                return self._json(sessions.refresh(name, probe_videos=b.get("probe", True)))
            return self._json({"error": "not found"}, 404)
        except FileNotFoundError as e:
            return self._failed(e, str(e), 404)
        except (ValueError, KeyError) as e:
            return self._failed(e, f"{type(e).__name__}: {e}", 400)
        except Exception as e:  # noqa: BLE001
            return self._failed(e, f"{type(e).__name__}: {e}", 500)

    def _delete(self):
        u = urlparse(self.path)
        parts = [unquote(p) for p in u.path.strip("/").split("/") if p]
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if parts[:2] == ["api", "session"] and len(parts) == 5 and parts[3] == "moment":
                with _lock:
                    ok = moments.untag(parts[2], parts[4])
                return self._json({"removed": ok})
            if parts[:2] == ["api", "session"] and len(parts) == 4 and parts[3] == "clip":
                with _lock:
                    return self._json(edits.delete_clip(parts[2], q["video"]))
            if parts[:2] == ["api", "session"] and len(parts) == 3:    # the session whole, into the bin
                with _lock:
                    return self._json(edits.delete_session(parts[2]))
            if parts[:2] == ["api", "session"] and len(parts) == 4 and parts[3] == "match":
                with _lock:
                    n = manual.unmatch(parts[2], q["video"], int(q["arm"]) if q.get("arm") else None)
                return self._json({"removed": n})
            if parts[:2] == ["api", "tags"] and len(parts) == 3:
                return self._json({"removed": sessions.store().delete_tag(parts[2])})
            if parts[:2] == ["api", "places"] and len(parts) == 3:
                with _lock:
                    return self._json({"removed": sessions.store().delete_place(parts[2])})
            if parts[:2] == ["api", "devices"] and len(parts) == 3:    # revoked: its token stops, what it had staged goes
                return self._json({"revoked": ingest.drop.revoke(parts[2])})
            if parts == ["api", "tricks", "layer"]:
                return self._json({"removed": sessions.store().delete_setting(tricks.LAYER_KEY)})
            if parts == ["api", "osd", "doc"]:
                return self._json({"removed": sessions.store().delete_setting(osdprofile.PROFILES_KEY)})
            if parts[:3] == ["api", "share", "preview"] and len(parts) == 4:
                return self._json({"removed": share.drop_preview(parts[3])})
            if parts[:2] == ["api", "share"] and len(parts) == 3:              # a share taken down (#57)
                return self._json(share.revoke(parts[2]))
            if parts[:2] == ["api", "tag-categories"] and len(parts) == 3:
                return self._json({"removed": sessions.store().delete_category(parts[2])})
            return self._json({"error": "not found"}, 404)
        except FileNotFoundError as e:
            return self._json({"error": str(e)}, 404)
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            return self._json({"error": f"{type(e).__name__}: {e}"}, 500)


def layer_from_store():
    """The pilot's tricks layer from the database, for tricks.LAYER_SOURCE."""
    row = sessions.store().setting(tricks.LAYER_KEY)
    return (row["value"], row["updated_at"]) if row else (None, None)


def _on_this_machine(address: str) -> bool:
    """The address a server listens on is one no other machine reaches."""
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def serve(host="127.0.0.1", port=8070, warm: bool = True):
    """The player and the API on `host`: this machine alone unless said otherwise. A server that listens beyond it
    without a token starts, and says what that means: at home behind a network of one's own that is a choice."""
    if DROP_URL and drop_host(DROP_URL) is None:
        sys.exit(f"acroscope serve: ACROSCOPE_DROP_URL={DROP_URL!r} names no host (http(s)://<host>[:port], the drop's own)")
    if sessions.remote():
        sys.exit("acroscope serve: unset ACROSCOPE_URL, the server owns the database itself")
    if TOKEN and (why := guard.unfit(TOKEN)):
        sys.exit(f"acroscope serve: ACROSCOPE_TOKEN {why}")           # never the token itself
    tricks.LAYER_SOURCE = layer_from_store           # the OSD's profiles are read by the CLI children (cli.main), never here
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    srv.local = _on_this_machine(srv.server_address[0])
    asks = ", a token asked of every request" if TOKEN else ""
    print(f"acroscope player on http://{host}:{port}/  (data {VIDEOS_DIR.parent}, {sessions.store()}{asks})", flush=True)
    if not TOKEN and not srv.local:
        print(f"""
acroscope serve: WARNING: no token is asked for, and other machines reach this server ({host}:{port}).
  Whoever reaches that port reads, changes and deletes everything acroscope holds here.
  So does a web page from anywhere, open in a browser that reaches it.
  Set ACROSCOPE_TOKEN to have every request asked for it (make one: openssl rand -hex 32),
  or leave --host out to listen on this machine alone. The rules: docs/access.md.
""", file=sys.stderr, flush=True)
    if warm:
        jobs.background_scans()
    else:
        jobs.first_start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
