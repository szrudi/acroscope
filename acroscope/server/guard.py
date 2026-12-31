"""Who the server answers (#10): what the checks in front of every route are made of. The handler asks (its
`_kept_out`); this module reads the headers.

    the token       `ACROSCOPE_TOKEN`, one for everybody. A request carries it as `Authorization: Bearer <token>` (the
                    CLI) or as the cookie the page at /login hands out for it (the browser, which can put no header on
                    a video, a picture, a download or a frame). The cookie holds a digest made with the token, never
                    the token: it is as good as the token here, and nowhere else.
    a foreign write a page open in a browser that reaches the server can send it a write without seeing the answer.
                    The browser says where a write comes from, and a page cannot make it say otherwise.
    a name          a server that listens on its own machine alone and asks for no token is asked for by address or as
                    localhost. A page from anywhere whose name is made to point at this machine (DNS rebinding) comes
                    under that name.

Nothing here prints, logs or answers with a token, and every comparison with one takes the same time whatever was
sent."""
import hashlib
import hmac
import ipaddress
import re
from urllib.parse import urlsplit


COOKIE = "acroscope_token"
COOKIE_AGE = 365 * 24 * 3600     # seconds a browser keeps it: the token is typed once
MIN_TOKEN = 16                   # characters: nothing slows down whoever tries tokens, so one has to be long


def unfit(token: str) -> str | None:
    """Why `serve` does not start with this token, or None: one short enough to be tried out, or one a header cannot
    carry (the CLI sends it in one)."""
    if len(token) < MIN_TOKEN:
        return f"is shorter than {MIN_TOKEN} characters: make one with `openssl rand -hex 32`"
    if not re.fullmatch(r"[!-~]+", token):
        return "has a space or a character that is not plain ASCII in it: make one with `openssl rand -hex 32`"
    return None


def _text(value) -> str:
    """A header's value as text. The server's own parser gives text; anything else reads as nothing a check lets
    pass."""
    return value if isinstance(value, str) else "\ufffd"


def _same(given: str, known: str) -> bool:
    """A digest of each side is what is compared: how long that takes says nothing of the known one, not its
    length either."""
    digest = lambda text: hashlib.sha256(text.encode(errors="replace")).digest()
    return hmac.compare_digest(digest(given), digest(known))


def cookie_for(token: str) -> str:
    """What the browser keeps for a token: a digest only the token makes."""
    return hmac.new(token.encode(), b"acroscope: the cookie of a browser that gave the token", hashlib.sha256).hexdigest()


def typed(given: str, token: str) -> bool:
    """The token as somebody typed it into the page."""
    return _same(given, token)


def carries(headers, token: str) -> bool:
    """The request has the token: in an `Authorization: Bearer`, or as the cookie. Said more than once (a proxy that
    adds its own, a stale cookie beside the one in force), one that is right is enough."""
    for line in headers.get_all("Authorization") or []:
        scheme, _, given = _text(line).strip().partition(" ")
        if scheme.lower() == "bearer" and _same(given.strip(), token):
            return True
    want = cookie_for(token)
    for line in headers.get_all("Cookie") or []:
        for pair in _text(line).split(";"):
            name, _, value = pair.strip().partition("=")
            if name == COOKIE and _same(value, want):
                return True
    return False


def foreign(headers) -> bool:
    """A request that a page of another site sent, by what the browser says of it. `Sec-Fetch-Site` where the browser
    gives it (to https and to localhost): only the server's own page (same-origin) and the browser itself (none)
    pass. Else `Origin`, which every browser puts on a write: it has to name the host the request was sent to, as the
    `Host` says it or, behind a proxy that sends a Host of its own, `X-Forwarded-Host`. Neither header: no browser
    (the CLI, the companion app), and nothing a page could have sent.

    A page cannot set either header, nor `X-Forwarded-Host` on a request to another site (a request with a header
    of its own making is asked about first, and this server allows none)."""
    sites = headers.get_all("Sec-Fetch-Site")
    if sites:
        return any(_text(s).strip().lower() not in ("same-origin", "none") for s in sites)
    origins = headers.get_all("Origin")
    if not origins:
        return False
    asked = {_text(h).strip().lower() for h in headers.get_all("Host") or []}
    asked |= {name.strip().lower() for line in headers.get_all("X-Forwarded-Host") or [] for name in _text(line).split(",")}
    asked.discard("")
    for origin in origins:
        try:
            u = urlsplit(_text(origin).strip())
        except ValueError:
            return True
        if u.scheme.lower() not in ("http", "https") or not u.netloc or u.netloc.lower() not in asked:
            return True
    return False


def own_name(name: str) -> bool:
    """A host that is no name anybody else can point here: an IP address, or localhost."""
    if name == "localhost":
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True
