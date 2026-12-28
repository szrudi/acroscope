#!/usr/bin/env python3
"""acroscope's desktop companion: a flying day from the goggles' card and the quad to your acroscope server.

One file, Python 3.11 or newer, nothing to install. Run it with the card in a reader and, on Linux and macOS, the
quad on its cable:

    python3 acroscope_companion.py pair      once: paste the pairing code from the player (config page, devices tab)
    python3 acroscope_companion.py           a flying day: the log, the clips, the upload

What a run does, in this order:

  1. asks the server how the batches handed in before are doing; the copy this computer kept of one goes when the
     server is done with it and says it has its clips
  2. asks where you flew, the day, tags and a note, when there is something new to name
  3. saves the quad's blackbox log (or takes one saved with the Betaflight Configurator: --log FILE), checks it, and
     offers to erase the flash
  4. copies the clips that are new on the card: not the ones the server has or is getting, not the ones copied before
  5. uploads what waits, each file from the last byte the server has, and hands the batch in
  6. offers to delete from the card the clips the server has

It deletes three things, and nothing else:

  - this computer's copy of a clip or a log, once the server reports its batch done (a clip only when the server
    says it has that very clip);
  - a clip on the card, only when the server says it has it, only after you typed yes to a question that names the
    clips, and only if the clip on the card is still that recording when its turn comes;
  - the quad's flash, only after you typed yes, and only while it still holds the very log that was saved and checked.

Without a network (in the field) it collects, and uploads on a later run. A run that is stopped anywhere, or two
runs started at once, lose nothing and send nothing twice: run it again.

The docs are in the acroscope repository, docs/desktop.md. The protocol it speaks is the drop's (docs/drop.md),
the same the Android companion app speaks; `DropClient` below is also what the server's tests use.
"""
import argparse
import base64
import contextlib
import copy
import errno
import glob as globbing
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import stat
import struct
import sys
import time
import unicodedata
from collections import namedtuple
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

VERSION = "0.1.0"

PIECE = 1 << 20            # bytes of each end of a clip that its fingerprint reads
SEND = 32 << 20            # bytes in one upload request; what arrived of one cut off is kept by the server
MAX_FILE = 4 << 30         # the largest file the drop takes: the largest a FAT32 card holds
BATCH_FILES = 200          # files in one batch (the drop takes 500): a card full of clips goes up as several
BATCH_BYTES = 8 << 30      # bytes in one batch, and never more than half of what the server's drop takes
HELLO = 20.0               # seconds the run's first question to the server may take
MARGIN = 256 << 20         # room this computer keeps after a collect
TRIES = 5                  # times in a row an upload request may fail before the run gives up
SIDECAR = "import.json"
LOG_MAGIC = b"H Product:Blackbox"


# ---- names: the server's rules (acroscope/ingest/intake.py, ingest/drop.py, store/db.py), as the Android app has them ---

_CLIP = re.compile(r"vid.*\.(mov|mp4|avi)", re.I)
_CONFIGURATOR = re.compile(r"BTFL_BLACKBOX_LOG_(.*_)?[0-9]{8}_[0-9]{6}_.*\.bbl", re.I)
_SUFFIX = "abcdefghijklmnopqrstuvwxyz0123456789"
LABEL_MAX = 40


def _plain(name) -> bool:
    """A file name the drop takes: one path component, not hidden, no option, at most 200 bytes."""
    if not isinstance(name, str) or not name or name[0] in ".-" or "/" in name or "\\" in name:
        return False
    try:
        return len(name.encode()) <= 200 and not any(ord(c) < 32 or ord(c) == 127 for c in name)
    except UnicodeEncodeError:
        return False


def plain(text, most: int = 300) -> str:
    """What a server said, fit for a terminal: its printable characters, and not too many of them."""
    return "".join(c for c in text if c.isprintable())[:most] if isinstance(text, str) else ""


def is_clip(name) -> bool:
    """A DVR's clip, as ingest takes one: VID*.mov, .mp4 or .avi, in any case."""
    return _plain(name) and _CLIP.fullmatch(name) is not None


def is_log(name) -> bool:
    return _plain(name) and name.lower().endswith(".bbl")


def label(text) -> str | None:
    """`text` as a place's or a tag's name: one line of 1 to 40 characters without a comma. None when it is none."""
    t = text.strip() if isinstance(text, str) else ""
    if not t or len(t) > LABEL_MAX or "," in t or any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in t) \
            or any(s in (".", "..") for s in t.split("/")):
        return None
    return t


def batch_id(at: datetime, rng=random) -> str:
    """`YYYYmmdd-HHMMSS-<suffix>`: ids sort in the order the batches were made, and two in one second differ."""
    return at.strftime("%Y%m%d-%H%M%S") + "-" + "".join(rng.choice(_SUFFIX) for _ in range(6))


def log_name(craft: str, board: str, at: datetime) -> str:
    """`BTFL_BLACKBOX_LOG_<CRAFT>_<YYYYMMDD_HHMMSS>_<board>.bbl`, the Configurator's name for a saved flash: the
    server reads the download's time from it. The craft is left out when the quad has no name."""
    c = re.sub(r"[^A-Z0-9_]", "_", craft.strip().upper())
    b = re.sub(r"[^A-Za-z0-9_-]", "_", board.strip())
    return "_".join(["BTFL_BLACKBOX_LOG"] + ([c] if c else []) + [at.strftime("%Y%m%d_%H%M%S"), b]) + ".bbl"


def sidecar(batch: dict, host: str | None = None) -> str:
    """`import.json` as ingest reads it: the day flown, the place, the tags and the note, when the batch was made
    and which device made it."""
    out = {"date": batch["date"]}
    if label(batch.get("place")):
        out["place"] = label(batch["place"])
    tags = [t for t in map(label, batch.get("tags") or []) if t]
    if tags:
        out["tags"] = tags
    if (batch.get("note") or "").strip():
        out["note"] = batch["note"].strip()
    out["imported_at"] = batch["created_at"]
    if host:
        out["host"] = host
    return json.dumps(out, ensure_ascii=False)


def size(n: int) -> str:
    for unit, step in (("GB", 1 << 30), ("MB", 1 << 20), ("kB", 1 << 10)):
        if n >= step:
            return f"{n / step:.1f} {unit}" if n < 100 * step else f"{n // step} {unit}"
    return f"{n} bytes"


def count(n: int, what: str) -> str:
    return f"{n} {what}" if n == 1 else f"{n} {what}{'es' if what.endswith('ch') else 's'}"


def why(e: BaseException) -> str:
    """An error in a few words: the system's own, without the path it names (the line says which file)."""
    return (e.strerror if isinstance(e, OSError) and e.strerror else str(e)) or type(e).__name__


# ---- a clip's fingerprint -----------------------------------------------------------------------------------------

def fingerprint(path) -> str:
    """What tells one recording from every other, on a card and on the server alike: SHA-256 over the clip's size
    (eight bytes, big-endian), its first MiB and its last MiB. The server works the same out from the bytes it
    received (acroscope/ingest/fingerprints.py), the Android app on the card. A link is not read through."""
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise OSError(errno.EINVAL, "not a plain file", str(path))
    with open(path, "rb") as f:
        n = os.fstat(f.fileno()).st_size
        sha = hashlib.sha256(struct.pack(">q", n))
        head = f.read(PIECE)
        sha.update(head)
        f.seek(max(len(head), n - PIECE))
        sha.update(f.read(PIECE))
    return sha.hexdigest()


# ---- the drop's client ----------------------------------------------------------------------------------------------

class DropError(RuntimeError):
    """The server said no, or what answered is not the drop. `status` is the HTTP status of a refusal (401: this
    device is not paired any more; 409: it does not fit what the server has; 507: no room there right now), 0 for an
    answer that is not the drop's at all."""
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class DropClient:
    """A device's side of the drop (docs/drop.md): tus 1.0.0 for the files (create, ask the offset, send the next
    piece) and the drop's own requests for the rest, every one with the device's token. Nothing about an upload is
    remembered here: each call asks the server where a file ends before it sends."""
    def __init__(self, url: str, token: str | None, timeout: float = 90.0, pause=time.sleep):
        self.url, self.token, self.timeout, self.pause = urlparse(url), token, timeout, pause
        self.base = self.url.path.rstrip("/")

    def request(self, method: str, path: str, body=None, headers: dict | None = None, tus: bool = True) -> tuple[int, dict, bytes]:
        """One request on its own connection: (status, headers by lower-case name, body)."""
        h = {"Tus-Resumable": "1.0.0"} if tus else {}
        if self.token is not None:
            h["Authorization"] = f"Bearer {self.token}"
        h.update(headers or {})
        if self.url.scheme == "https":
            import ssl
            c = http.client.HTTPSConnection(self.url.hostname, self.url.port, timeout=self.timeout, context=ssl.create_default_context())
        else:
            c = http.client.HTTPConnection(self.url.hostname, self.url.port, timeout=self.timeout)
        try:
            c.request(method, self.base + path, body=body, headers=h)
            r = c.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            c.close()

    def json(self, method: str, path: str, body=None) -> tuple[int, object]:
        data = json.dumps(body).encode() if body is not None else None
        status, _, out = self.request(method, path, data, {"Content-Type": "application/json"} if data else None)
        return status, json.loads(out) if out else None

    @staticmethod
    def _refuse(what: str, status: int, body: bytes = b""):
        # a success that is not the one asked for is some other page (a login, a portal, after a redirect)
        if status < 400:
            raise DropError(0, f"{what}: the server answered {status}, which is not the drop's answer (is a login page in front of it?)")
        try:
            said = json.loads(body).get("error")
        except (ValueError, AttributeError):
            said = None
        raise DropError(status, plain(said) or f"{what}: the server answered {status}")

    def _ask(self, what: str, method: str, path: str, body=None):
        """A question of the drop's own: its answer as JSON, or a DropError."""
        data = json.dumps(body).encode() if body is not None else None
        status, _, out = self.request(method, path, data, {"Content-Type": "application/json"} if data else None)
        if status != 200:
            self._refuse(what, status, out)
        try:
            return json.loads(out)
        except ValueError:
            raise DropError(0, f"{what}: the answer is not the drop's (is a login page in front of it?)") from None

    @staticmethod
    def _offset(what: str, headers: dict) -> int:
        try:
            return int(headers["upload-offset"])
        except (KeyError, ValueError):
            raise DropError(0, f"{what}: the answer is not the drop's (it does not say where the file ends)") from None

    def device(self) -> dict:
        """Who the server takes this device for: {id, name, quota, staged, max_file}."""
        out = self._ask("asking who this device is", "GET", "/drop/device")
        if not isinstance(out, dict) or not isinstance(out.get("name"), str):
            raise DropError(0, "asking who this device is: the answer is not the drop's")
        return out

    def batches(self) -> dict[str, dict]:
        """The batches this device handed in, as the server has them now, by id."""
        out = self._ask("asking after the batches", "GET", "/drop/batches")
        if not isinstance(out, list) or not all(isinstance(b, dict) and isinstance(b.get("id"), str) and isinstance(b.get("status"), str) for b in out):
            raise DropError(0, "asking after the batches: the answer is not the drop's")
        return {b["id"]: b for b in out}

    def create(self, batch: str, name: str, length: int) -> str:
        meta = "filename " + base64.b64encode(name.encode()).decode()
        status, h, body = self.request("POST", f"/drop/batches/{batch}/files", headers={"Upload-Length": str(length), "Upload-Metadata": meta})
        if status != 201:
            self._refuse(f"declaring {name}", status, body)
        if "location" not in h:
            raise DropError(0, f"declaring {name}: the answer is not the drop's (it names no upload)")
        return h["location"]

    def declare(self, batch: str, name: str, length: int) -> str:
        """The upload a file of `length` bytes is declared under. Another file staged under the name (it changed, or
        was collected again) is void: taken back, and this one declared. A conflict that is something else (the
        batch's id is spent) is raised by declaring again."""
        try:
            return self.create(batch, name, length)
        except DropError as e:
            if e.status != 409:
                raise
            self.delete(batch, name)
            return self.create(batch, name, length)

    def delete(self, batch: str, name: str) -> int:
        """Take a staged file back; 404 when it was not there."""
        status, _, body = self.request("DELETE", upload_url(batch, name))
        if status not in (204, 404):
            self._refuse(f"taking back {name}", status, body)
        return status

    def offset(self, upload: str) -> int:
        status, h, _ = self.request("HEAD", upload)
        if status != 200:
            self._refuse(f"asking where {upload} ends", status)
        return self._offset(f"asking where {upload} ends", h)

    def patch(self, upload: str, at: int, data: bytes) -> int:
        status, h, body = self.request("PATCH", upload, data, {"Upload-Offset": str(at), "Content-Type": "application/offset+octet-stream"})
        if status != 204:
            self._refuse(f"sending {upload} from {at}", status, body)
        return self._offset(f"sending {upload}", h)

    def put(self, batch: str, name: str, data: bytes) -> None:
        """A small file sent whole, in place of whatever is staged under its name."""
        self.delete(batch, name)
        self.patch(self.create(batch, name, len(data)), 0, data)

    def upload(self, batch: str, name: str, data: bytes, piece: int = 1 << 20) -> str:
        """A file held in memory, from wherever the server has it to its end, in pieces."""
        upload = self.create(batch, name, len(data))
        at = self.offset(upload)
        while at < len(data):
            at = self.patch(upload, at, data[at:at + piece])
        return upload

    def send(self, batch: str, name: str, path, progress=None, piece: int = SEND, tries: int = TRIES) -> None:
        """A file on the disk, from wherever the server has it to its end. A connection that breaks is taken up again
        from the last byte the server has; after `tries` requests in a row that brought the file no further, the
        error is raised. `progress` hears the bytes that are up."""
        length = os.path.getsize(path)
        upload = self.declare(batch, name, length)
        at, failed, busy, last = None, 0, 0, None
        while True:
            try:
                if at is None:
                    at = self.offset(upload)
                    if last is not None and at > last:
                        failed = 0                              # the piece that broke left bytes there: it is getting on
                    last = at
                    if progress:
                        progress(at)
                if at >= length:
                    return
                n = min(piece, length - at)
                status, h, body = self.request("PATCH", upload, _slice(path, at, n, progress),
                                               {"Upload-Offset": str(at), "Content-Type": "application/offset+octet-stream", "Content-Length": str(n)})
            except (OSError, http.client.HTTPException):
                failed += 1
                if failed > tries:
                    raise
                self.pause(min(2 ** failed, 30))
                at = None
                continue
            if status == 204:
                after = self._offset(f"sending {name}", h)
                if after <= at or after > length:               # a piece taken must move the end on, or it is sent for ever
                    raise DropError(0, f"sending {name}: the server says it ends at {after} after a piece from {at}")
                at, last, failed, busy = after, after, 0, 0
            elif status == 409:                                 # the server has more or less than was thought: ask again
                failed += 1
                if failed > tries:
                    self._refuse(f"sending {name}", status, body)
                at = None
            elif status == 423:                                 # an earlier piece of ours is still being let go
                busy += 1
                if busy > 45:
                    self._refuse(f"sending {name}", status, body)
                self.pause(2)
            else:
                self._refuse(f"sending {name}", status, body)

    def commit(self, batch: str, files: dict) -> dict:
        out = self._ask(f"handing in {batch}", "POST", f"/drop/batches/{batch}/commit", {"files": files})
        if not isinstance(out, dict):
            raise DropError(0, f"handing in {batch}: the answer is not the drop's")
        return out

    def known(self, fingerprints: list[str]) -> dict:
        """Of these clips, by fingerprint: the ones the server has, and the ones on their way to it."""
        return self._ask("asking which clips the server has", "POST", "/drop/fingerprints", {"fingerprints": fingerprints})

    def push(self, batch: str, files: dict[str, bytes], piece: int = 1 << 20) -> dict:
        """A whole batch held in memory: every file, then the commit with the manifest."""
        for name, data in files.items():
            self.upload(batch, name, data, piece)
        return self.commit(batch, {name: len(data) for name, data in files.items()})


def _slice(path, at: int, n: int, progress=None):
    """`n` bytes of a file from `at`, in blocks, as a request's body."""
    with open(path, "rb") as f:
        f.seek(at)
        left = n
        while left:
            block = f.read(min(1 << 18, left))
            if not block:
                raise OSError(errno.EIO, f"the file ends before byte {at + n}", str(path))
            left -= len(block)
            yield block
            if progress:
                progress(at + n - left)


def upload_url(batch: str, name: str) -> str:
    return f"/drop/batches/{batch}/files/{quote(name, safe='')}"


# ---- pairing -------------------------------------------------------------------------------------------------------

_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")
_OCTET = r"(\.[0-9]{1,3})"
# this computer or a home network, by address: a name that starts like one is a name, wherever it points
_PRIVATE = re.compile(rf"localhost|127{_OCTET}{{3}}|10{_OCTET}{{3}}|192\.168{_OCTET}{{2}}|172\.(1[6-9]|2[0-9]|3[01]){_OCTET}{{2}}")


def parse_pairing(code) -> tuple[str, str]:
    """(the server's address, this device's token) from the code the configuration page's devices tab hands out,
    `acroscope://pair?url=<address>&token=<token>`. A ValueError says what is wrong with a code, never its token."""
    text = code.strip() if isinstance(code, str) else ""
    if not text.startswith("acroscope://pair?"):
        raise ValueError("this is not a pairing code (one starts with acroscope://pair?)")
    pairs = [p.split("=", 1) for p in text.split("?", 1)[1].split("&") if "=" in p]
    said = {}
    for key, value in pairs:
        if key in said:                 # one value per key: what the pilot is shown and what is paired with could differ
            raise ValueError(f"the code names its {key if key in ('url', 'token') else 'parts'} twice")
        if re.search(r"%(?![0-9A-Fa-f]{2})", value):
            raise ValueError(f"the code is damaged (its {key if key in ('url', 'token') else 'text'} has a % that escapes nothing)")
        said[key] = unquote(value.replace("+", " "))
    token, url = said.get("token", ""), said.get("url", "").rstrip("/")
    if not _TOKEN.fullmatch(token):
        raise ValueError("the code has no valid token")
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        parsed.port
    except ValueError:
        host = None
    if not host or parsed.scheme not in ("http", "https") or not re.fullmatch(r"[!-~]+", url):
        raise ValueError("the code has no server address")
    # a token must not cross the internet in the clear; a server at home or on this computer has no certificate
    if parsed.scheme != "https" and not _PRIVATE.fullmatch(host):
        raise ValueError("the server's address must be https (plain http is for a server on this computer or the home network)")
    return url, token


# ---- what differs per system: where things are kept, the lock, the cards, the quad's port --------------------------
# Linux is what this was written and tested on. The macOS and Windows parts are small on purpose, and are tested
# with stand-ins only.

def default_home(system: str | None = None, env=None, home: Path | None = None) -> Path:
    """The folder the companion keeps its pairing, its list and the batches' files in."""
    system, env = system or sys.platform, os.environ if env is None else env
    home = Path.home() if home is None else home
    if env.get("ACROSCOPE_COMPANION_HOME"):
        return Path(env["ACROSCOPE_COMPANION_HOME"])
    if system == "win32":
        base = Path(env["LOCALAPPDATA"]) if env.get("LOCALAPPDATA") else home / "AppData" / "Local"
    elif system == "darwin":
        base = home / "Library" / "Application Support"
    else:
        base = Path(env["XDG_DATA_HOME"]) if env.get("XDG_DATA_HOME") else home / ".local" / "share"
    return base / "acroscope-companion"


def private_dir(folder: Path) -> None:
    """A folder of the companion's own, for this user alone where the system has such modes (on Windows the user's
    own profile folder is what keeps others out)."""
    if folder.is_dir():                 # one that was there (--home on a folder of the pilot's) stays as it is
        return
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(folder, 0o700)


def write_private(path: Path, data: bytes) -> None:
    """A file written whole or not at all, readable by this user alone: to a new file, synced, then renamed over."""
    tmp = path.with_name(path.name + ".new")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class Busy(Exception):
    """Another run holds this computer's list."""


@contextlib.contextmanager
def lock(home):
    """One run at a time on this computer's list. The system lets go of the lock when its process ends, however
    that happens, so a run that died holds nothing."""
    home = Path(home)
    private_dir(home)
    f = open(home / "lock", "ab+")
    try:
        try:
            if sys.platform == "win32":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Busy(f"another run of the companion is at work here ({home}): let it finish, then run this again.") from None
        yield
    finally:
        f.close()


def free_bytes(folder) -> int:
    folder = Path(folder)
    while not folder.exists() and folder.parent != folder:
        folder = folder.parent
    return shutil.disk_usage(folder).free


def settle() -> None:
    """What was changed on a card, written out to it."""
    if hasattr(os, "sync"):
        os.sync()


def card_roots(system: str | None = None, env=None) -> list[Path]:
    """The folders a plugged-in card is mounted under. None on Windows: there a card is a drive (`_windows_cards`)."""
    system, env = system or sys.platform, os.environ if env is None else env
    if system == "win32":
        return []
    if system == "darwin":
        return [Path("/Volumes")]
    user = env.get("USER") or env.get("LOGNAME") or ""
    return ([Path("/media") / user, Path("/run/media") / user] if user else []) + [Path("/media")]


def _windows_cards() -> list[Path]:
    """The drives Windows says can be taken out (a card in a reader, a goggles' own USB storage)."""
    import ctypes
    import string
    kernel = ctypes.windll.kernel32
    drives = kernel.GetLogicalDrives()
    return [Path(f"{letter}:\\") for i, letter in enumerate(string.ascii_uppercase)
            if drives >> i & 1 and kernel.GetDriveTypeW(f"{letter}:\\") == 2]          # 2: DRIVE_REMOVABLE


def _dcim(folder: Path) -> Path | None:
    """A folder's own DCIM folder, in any case; a link by that name is none."""
    try:
        with os.scandir(folder) as entries:
            for e in sorted(entries, key=lambda e: e.name):
                if e.name.lower() == "dcim" and e.is_dir(follow_symlinks=False):
                    return Path(e.path)
    except OSError:
        pass
    return None


def find_cards(roots: list[Path] | None = None, mounted=None) -> list[Path]:
    """The DCIM folders of the goggles' cards that are in: a mounted volume (a drive that can be taken out, on
    Windows) whose DCIM folder holds at least one clip. A folder that only looks like one is none: the pilot points
    at such a folder with --card."""
    if roots is None and sys.platform == "win32":
        volumes = _windows_cards()
    else:
        volumes = []
        for root in card_roots() if roots is None else roots:
            try:
                volumes += sorted(p for p in Path(root).iterdir() if p.is_dir() and not p.is_symlink() and (mounted or os.path.ismount)(p))
            except OSError:
                pass
    found = []
    for volume in volumes:
        dcim = _dcim(volume)
        try:
            if dcim and dcim not in found and Card(dcim).files()[0]:
                found.append(dcim)
        except OSError:
            pass
    return found


def quad_ports(system: str | None = None, glob=None) -> list[str]:
    """The serial ports that are a Betaflight flight controller on its cable. Linux names them; on macOS every USB
    modem is one of this kind. Windows: none (see `open_quad`)."""
    system, glob = system or sys.platform, glob or globbing.glob
    if system.startswith("linux"):
        return sorted(glob("/dev/serial/by-id/*Betaflight*"))
    if system == "darwin":
        return sorted(glob("/dev/cu.usbmodem*"))
    return []


class SerialLine:
    """A serial line to a flight controller: bytes out, and bytes in with a patience."""
    def __init__(self, fd: int):
        self.fd = fd

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            view = view[os.write(self.fd, view):]

    def read(self, timeout: float) -> bytes:
        """What has come, waiting at most `timeout` seconds; nothing when nothing did."""
        import select
        if not select.select([self.fd], [], [], timeout)[0]:
            return b""
        got = os.read(self.fd, 65536)
        if not got:
            raise OSError(errno.EIO, "the flight controller is gone from its port")
        return got

    def close(self) -> None:
        import fcntl
        import termios
        with contextlib.suppress(OSError):
            fcntl.ioctl(self.fd, termios.TIOCNXCL)
        with contextlib.suppress(OSError):
            os.close(self.fd)


def open_quad(port: str) -> SerialLine:
    """The line to a flight controller on `port`. Python's own library has a serial port on Linux and macOS only."""
    if sys.platform == "win32":
        raise OSError("the quad's cable is not read on Windows: give the log saved with the Betaflight Configurator (--log FILE)")
    import fcntl
    import termios
    import tty
    try:
        fd = os.open(port, os.O_RDWR | os.O_NOCTTY)
    except OSError as e:
        if e.errno == errno.EBUSY:
            raise OSError(errno.EBUSY, "the quad's port is in use: disconnect the Betaflight Configurator and run this again") from None
        if e.errno == errno.EACCES:
            raise OSError(errno.EACCES, f"this user may not open {port} (on Linux: join the dialout group, then log in again)") from None
        raise
    try:
        tty.setraw(fd)
        termios.tcflush(fd, termios.TCIOFLUSH)
        with contextlib.suppress(OSError):                  # this run's alone: another program's bytes would land in a reply
            fcntl.ioctl(fd, termios.TIOCEXCL)
    except BaseException:
        os.close(fd)
        raise
    return SerialLine(fd)


# ---- the quad's flash over MSP --------------------------------------------------------------------------------------

MSP_BOARD_INFO, MSP_NAME, MSP_STATUS = 4, 10, 101
MSP_DATAFLASH_SUMMARY, MSP_DATAFLASH_READ, MSP_DATAFLASH_ERASE = 70, 71, 72
FLASH_PIECE = 4096


class MspTimeout(OSError):
    def __init__(self):
        super().__init__("the flight controller stopped answering")


class MspRejected(OSError):
    def __init__(self, command: int):
        super().__init__(f"the flight controller rejected MSP command {command}")
        self.command = command


def crc8(data: bytes) -> int:
    """CRC-8/DVB-S2 (polynomial 0xD5), MSP v2's checksum; its check value for b"123456789" is 0xBC."""
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0xD5) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def frame(command: int, payload: bytes = b"", direction: bytes = b"<") -> bytes:
    """MSP v2 as Betaflight speaks it over USB: `$X<`, a flag byte, the command and the payload's size (u16, little
    endian), the payload, and the checksum over everything after the direction byte."""
    body = struct.pack("<BHH", 0, command, len(payload)) + payload
    return b"$X" + direction + body + bytes([crc8(body)])


def core_temp(status: bytes) -> int | None:
    """The MCU's core temperature from an MSP_STATUS reply: its last field since MSP API 1.46 (Betaflight 4.5), after
    the extra flight mode flag bytes (their count at 15), the arming flags and the config state. None when the
    firmware is older, and for 0: an MCU without the sensor says that."""
    p = 15
    if len(status) <= p:
        return None
    p += 1 + status[p] + 1 + 4 + 1
    if len(status) < p + 2:
        return None
    return struct.unpack_from("<h", status, p)[0] or None


def board_name(info: bytes) -> str:
    """The board's name from MSP_BOARD_INFO: after a 4-byte identifier, the hardware revision (u16) and two bytes,
    the length-prefixed target name and board name; the target when the board has no name, and nothing when the
    answer is too short to hold either."""
    def text(p: int) -> tuple[bytes, int]:
        n = info[p] if p < len(info) else 0
        return (info[p + 1:p + 1 + n] if p + 1 + n <= len(info) else b""), p + 1 + n
    target, p = text(8)
    board, _ = text(p)
    return (board or target).decode("ascii", "replace")


class Link:
    """Requests and their replies on a serial line: noise and stale replies are passed over until the command
    matches."""
    def __init__(self, line):
        self.line, self.buf = line, b""

    def _need(self, n: int, timeout: float) -> None:
        while len(self.buf) < n:
            got = self.line.read(timeout)
            if not got:
                raise MspTimeout()
            self.buf += got

    def request(self, command: int, payload: bytes = b"", timeout: float = 2.0) -> bytes:
        self.line.write(frame(command, payload))
        while True:
            self._need(3, timeout)
            # not the start of a reply: one byte on, so a `$` that is noise does not take the real one behind it along
            if self.buf[:2] != b"$X" or self.buf[2:3] not in (b">", b"!"):
                self.buf = self.buf[1:]
                continue
            self._need(8, timeout)
            _, answered, n = struct.unpack("<BHH", self.buf[3:8])
            self._need(9 + n, timeout)
            rejected, data, good = self.buf[2:3] == b"!", self.buf[8:8 + n], self.buf[8 + n] == crc8(self.buf[3:8 + n])
            self.buf = self.buf[9 + n:]
            if not good:
                raise OSError("MSP checksum mismatch")
            if answered != command:                         # a reply to something asked earlier
                continue
            if rejected:
                raise MspRejected(command)
            return data


Flash = namedtuple("Flash", "present ready used")
Saved = namedtuple("Saved", "path mark peak")


def mark_of(path) -> dict | None:
    """A log as a flash holds it: its size, and a SHA-256 over its first and its last 4096 bytes. None for a file
    that does not start like a blackbox log."""
    n = os.path.getsize(path)
    ends = min(FLASH_PIECE, n)
    with open(path, "rb") as f:
        head = f.read(ends)
        f.seek(n - ends)
        tail = f.read(ends)
    if not head.startswith(LOG_MAGIC):
        return None
    return {"size": n, "ends": hashlib.sha256(head + tail).hexdigest()}


class Blackbox:
    """The blackbox log read off a quad over USB, as the Configurator's "save flash to file" does it: only the used
    part of the flash. The flash is erased only on request, and only after a download on this line was verified or
    `holds` found the flash still holding a log that was."""
    def __init__(self, line, clock=None, pause=time.sleep, now=time.monotonic):
        self.link, self.clock, self.pause, self.now = Link(line), clock or (lambda: datetime.now().astimezone()), pause, now
        self.verified = False

    def temp(self) -> int | None:
        return core_temp(self.link.request(MSP_STATUS))

    def flash(self) -> Flash:
        s = self.link.request(MSP_DATAFLASH_SUMMARY)
        if len(s) < 13:
            raise OSError(f"a flash summary of {len(s)} bytes")
        flags, _, _, used = struct.unpack("<BIII", s[:13])
        return Flash(bool(flags & 2), bool(flags & 1), used)

    def _piece(self, at: int, want: int) -> bytes:
        r = self.link.request(MSP_DATAFLASH_READ, struct.pack("<IHB", at, want, 0))        # 0: not compressed
        if len(r) < 7:
            raise OSError(f"a bad flash read at {at}")
        address, n, compressed = struct.unpack("<IHB", r[:7])
        n = min(n, want)
        if address != at or compressed or not n or len(r) < 7 + n:
            raise OSError(f"a bad flash read at {at}")
        return r[7:7 + n]

    def _range(self, start: int, n: int) -> bytes:
        out = b""
        while len(out) < n:
            out += self._piece(start + len(out), min(FLASH_PIECE, n - len(out)))
        return out

    def download(self, folder, progress=None) -> Saved | None:
        """Save the used part of the flash into `folder`. None when there is nothing on it. The file is written
        under a .part name and renamed once it is as long as the flash said and starts like a log; anything else
        leaves no file and allows no erase. `progress` hears (bytes saved, bytes used, the core temperature), the
        temperature read once a second: the board sits on USB power with no air over it."""
        self.verified = False
        flash = self.flash()
        if not flash.present:
            raise OSError("this flight controller has no flash for logs")
        if not flash.used:
            return None
        craft = self.link.request(MSP_NAME).decode("utf-8", "replace")
        board = board_name(self.link.request(MSP_BOARD_INFO)) or "UNKNOWN"
        path = Path(folder) / log_name(craft, board, self.clock())
        part = path.with_name(path.name + ".part")
        temp = peak = polled = None
        try:
            with open(part, "wb") as out:
                at = 0
                while at < flash.used:
                    if polled is None or self.now() - polled >= 1:
                        polled, temp = self.now(), self.temp()
                        if temp is not None:
                            peak = temp if peak is None else max(peak, temp)
                    piece = self._piece(at, min(FLASH_PIECE, flash.used - at))
                    out.write(piece)
                    at += len(piece)
                    if progress:
                        progress(at, flash.used, temp)
                out.flush()
                os.fsync(out.fileno())
            mark = mark_of(part)
            if mark is None or mark["size"] != flash.used:
                raise OSError("what came off the flash is not a whole log")
            os.replace(part, path)
            self.verified = True
            return Saved(path, mark, peak)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(part)

    def holds(self, mark: dict) -> bool:
        """Whether the flash holds the very log `mark` was taken from: the same size, the same first and last piece.
        Yes allows the erase; a flash written or erased since, or another quad's, does not."""
        self.verified = False
        flash = self.flash()
        if not flash.present or not flash.ready or flash.used != mark["size"]:
            return False
        ends = min(FLASH_PIECE, mark["size"])
        got = hashlib.sha256(self._range(0, ends) + self._range(mark["size"] - ends, ends)).hexdigest()
        self.verified = got == mark["ends"]
        return self.verified

    def erase(self) -> None:
        """Erase the flash. The flight controller blocks while the chip erases and answers afterwards, or not at all;
        either way the summary is asked until it says ready and empty, for up to five minutes."""
        if not self.verified:
            raise RuntimeError("the flash is erased only after its log was saved and verified")
        self.verified = False
        try:
            self.link.request(MSP_DATAFLASH_ERASE, timeout=120)
        except MspTimeout:
            pass                                            # some chips keep the controller busy: the summary decides
        deadline = self.now() + 300
        while self.now() < deadline:
            self.pause(1)
            try:
                flash = self.flash()
            except MspTimeout:
                continue
            if flash.ready and not flash.used:
                return
        raise OSError("the erase did not finish within five minutes")


# ---- the card -------------------------------------------------------------------------------------------------------

CardFile = namedtuple("CardFile", "name path size modified")


class Card:
    """A DVR's card: the files in one folder, its DCIM folder as a rule."""
    def __init__(self, folder):
        self.folder = Path(folder)

    def files(self) -> tuple[list[CardFile], list[str]]:
        """(the clips in the DVR's recording order, which is their names'; the names of what else lies there). A
        link is no clip, and a folder no file of the card."""
        clips, others = [], []
        with os.scandir(self.folder) as entries:
            for e in entries:
                st = os.lstat(e.path)                       # asked as it is asked again before a clip is kept or deleted
                if stat.S_ISDIR(st.st_mode):
                    continue
                if stat.S_ISREG(st.st_mode) and is_clip(e.name):
                    clips.append(CardFile(e.name, Path(e.path), st.st_size, st.st_mtime_ns))
                else:
                    others.append(e.name)
        return sorted(clips), sorted(others)


def card_at(folder) -> Card:
    """The card the pilot points at: the folder's DCIM folder when it has one, else the folder itself."""
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError(f"{folder}: not a folder")
    return Card(_dcim(folder) or folder)


# ---- what this computer remembers ---------------------------------------------------------------------------------

class ListError(OSError):
    """The companion's list could not be written: this computer's trouble (a full disk), never the server's."""


def local(e) -> bool:
    """Whether an error is about a file on this computer, and not about the way to the server."""
    return isinstance(e, OSError) and bool(e.filename)


def _limits(device) -> dict:
    """What a server said its drop takes, as far as it is a number: {"quota": bytes}."""
    quota = device.get("quota") if isinstance(device, dict) else None
    return {"quota": quota} if isinstance(quota, int) and not isinstance(quota, bool) and quota > 0 else {}


def _listed(state: dict) -> bool:
    """Whether a list read from the disk is one this companion wrote: every part a run relies on is of its kind."""
    def text(x) -> bool:
        return isinstance(x, str)

    def number(x) -> bool:
        return isinstance(x, int) and not isinstance(x, bool) and x >= 0

    def item(i) -> bool:
        if not (isinstance(i, dict) and _plain(i.get("name")) and number(i.get("size")) and i.get("kind") in ("clip", "log")):
            return False
        if i["kind"] == "clip":
            return text(i.get("fingerprint"))
        return isinstance(i.get("mark"), dict) and number(i["mark"].get("size")) and text(i["mark"].get("ends"))

    def batch(b) -> bool:
        return (isinstance(b, dict) and text(b.get("id")) and re.fullmatch(_BATCH, b["id"]) is not None and text(b.get("date"))
                and text(b.get("created_at")) and b.get("stage") in ("pending", "committed", "done")
                and isinstance(b.get("items"), list) and all(item(i) for i in b["items"])
                and isinstance(b.get("kept", []), list) and isinstance(b.get("tags", []), list))

    placing = state.get("placing")
    return (isinstance(state.get("batches"), list) and all(batch(b) for b in state["batches"])
            and isinstance(state.get("said"), dict) and isinstance(state.get("limits"), dict)
            and all(isinstance(state.get(k), list) and all(text(f) for f in state[k]) for k in ("had", "unread"))
            and isinstance(state.get("gone"), list)
            and all(isinstance(g, dict) and text(g.get("id")) and re.fullmatch(_BATCH, g["id"]) is not None
                    and isinstance(g.get("names"), list) and all(text(n) for n in g["names"]) for g in state["gone"])
            and (placing is None or isinstance(placing, dict) and text(placing.get("batch")) and text(placing.get("name"))))


_BATCH = r"[0-9]{8}-[0-9]{6}-[a-z0-9]{1,16}"


class Store:
    """The companion's list, in one JSON file beside the batches' folders: the batches and their files, what the
    pilot said last, and the fingerprints the server said it has. A change is written before it counts: to a new
    file, synced, then renamed over the old one, so a computer that dies in the middle has the list before or the
    list after. The pairing is a file of its own, so the token is in one place."""
    def __init__(self, home):
        self.home = Path(home)
        self.state = self._load()

    def _load(self) -> dict:
        """The list as it is on the disk. One that is not this companion's (cut short, written over by something
        else) is not guessed at and not written over: the run stops, and says where the batches' files are."""
        fresh = {"version": 1, "batches": [], "said": {}, "had": [], "unread": [], "gone": [], "limits": {}, "placing": None}
        path = self.home / "state.json"
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return fresh
        except ValueError:
            state = None
        version = state.get("version", 1) if isinstance(state, dict) else 1
        if isinstance(version, int) and not isinstance(version, bool) and version > 1:
            raise RuntimeError(f"{path} was written by a newer companion: get the newer acroscope_companion.py")
        state = {**fresh, **state} if isinstance(state, dict) else None
        if state is None or version != 1 or not _listed(state):
            raise RuntimeError(f"{path} cannot be read as this companion's list, so nothing is done. Put a copy of it back, or move it "
                               f"away to start a new list. The files of the batches it listed stay in {self.home / 'batches'}: a folder "
                               "there is taken in again with --card FOLDER (its clips) and --log FILE (a log).")
        return state

    def _write(self, state: dict) -> None:
        path = self.home / "state.json"
        try:
            private_dir(self.home)
            write_private(path, json.dumps(state, indent=1, ensure_ascii=False).encode())
        except OSError as e:
            raise ListError(e.errno or errno.EIO, e.strerror or str(e), str(path)) from e

    def update(self, change):
        """`change(state)` on a copy, written and then taken; when it raises or cannot be written, nothing changed."""
        after = copy.deepcopy(self.state)
        out = change(after)
        if after != self.state:
            self._write(after)
            self.state = after
        return out

    def batch(self, batch: str) -> dict | None:
        return next((b for b in self.state["batches"] if b["id"] == batch), None)

    def dir(self, batch: str) -> Path:
        if not re.fullmatch(_BATCH, batch):
            raise ValueError(f"{batch}: not a batch id")
        return self.home / "batches" / batch

    @property
    def tmp(self) -> Path:
        return self.home / "tmp"

    @property
    def pairing(self) -> dict | None:
        f = self.home / "pairing.json"
        try:
            if os.name == "posix" and stat.S_IMODE(os.stat(f).st_mode) & 0o077:
                os.chmod(f, 0o600)
            p = json.loads(f.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None
        return p if isinstance(p, dict) and isinstance(p.get("url"), str) and isinstance(p.get("token"), str) else None

    def pair(self, url: str, token: str, device: str) -> None:
        private_dir(self.home)
        write_private(self.home / "pairing.json", json.dumps({"url": url, "token": token, "device": device}).encode())


# ---- a run ----------------------------------------------------------------------------------------------------------

class Stop(Exception):
    """What ends a step, in words for the pilot."""


def _ask(question: str, default: str = "") -> str:
    """The pilot's answer at the terminal; the default for Enter, and when nobody can be asked."""
    try:
        answer = input(question)
    except EOFError:
        print()
        return default
    return answer if answer.strip() else default


def title(batch: dict) -> str:
    """A batch as it is said: its day and its place."""
    return f"{batch['date']} · {batch['place']}" if batch.get("place") else batch["date"]


class Companion:
    """A run of the companion on this computer's list (`home`). `ask(question, default)` is the pilot, `say` and
    `warn` what they are told, `tick` a progress line; `quad(port)` opens the line to the quad (None: none is in),
    `cards()` finds the cards; `clock()` is now, with its offset."""
    def __init__(self, home=None, ask=None, say=None, warn=None, tick=None, clock=None, quad=None, cards=None,
                 connect=None, piece: int = SEND, pause=time.sleep, timeout: float = 90.0):
        self.home = Path(home) if home else default_home()
        self.ask = ask or _ask
        self._say = say or print
        self._warn = warn or say or (lambda line: print(line, file=sys.stderr))
        self._tick = tick
        self.clock = clock or (lambda: datetime.now().astimezone())
        self.quad = quad or self._find_quad
        self.cards = cards or find_cards
        self.connect = connect or (lambda url, token: DropClient(url, token, timeout=timeout, pause=pause))
        self.piece, self.pause = piece, pause
        self.store, self.trouble, self.batch, self.words, self.broken = None, 0, None, None, set()
        self._line_open = False

    # ---- what the pilot is told ----------------------------------------------------------------------------------

    def _end_line(self) -> None:
        if self._line_open:
            print()
            self._line_open = False

    def say(self, line: str) -> None:
        self._end_line()
        self._say(line)

    def fail(self, line: str) -> None:
        """Something the pilot has to know went wrong: the run goes on where it can, and ends as not all well."""
        self._end_line()
        self.trouble += 1
        self._warn(line)

    def tick(self, text: str) -> None:
        if self._tick:
            self._tick(text)
        elif self._say is print and sys.stdout.isatty():
            print("\r" + text[:78].ljust(78), end="", flush=True)
            self._line_open = True

    def yes(self, question: str) -> bool:
        """Only the word itself: a deletion is never an Enter away."""
        self._end_line()
        return self.ask(question, "").strip().lower() == "yes"

    # ---- pairing -------------------------------------------------------------------------------------------------

    def pair(self, code: str) -> str:
        """Pair with the server a code names, if that server takes it: the name this device is known by there."""
        try:
            url, token = parse_pairing(code)
        except ValueError as e:
            raise Stop(str(e)) from None
        try:
            server = self.connect(url, token)
            server.timeout = min(server.timeout, HELLO)     # a small question: a server that is not there is not waited for
            device = server.device()
        except DropError as e:
            if e.status == 401:
                raise Stop("the server does not take this code's token: pair a new device in the player (config page, devices tab).") from None
            raise Stop(f"what answers at {url} is not the drop: {e}") from None
        except (OSError, http.client.HTTPException) as e:
            raise Stop(f"the server does not answer at {url} ({why(e)}).") from None
        name = plain(device["name"], 80) or "this computer"
        with lock(self.home):
            store = Store(self.home)
            before = store.pairing
            store.pair(url, token, name)

            def change(s):
                if before and before["url"] != url:         # what another server said, it said of itself
                    s.update(had=[], unread=[], gone=[])
                s["limits"] = _limits(device)
            store.update(change)
        return name

    # ---- a run ---------------------------------------------------------------------------------------------------

    def run(self, card=None, quad=None, logs=(), offline: bool = False) -> int:
        """A flying day's run. 0 when all is well, 1 when something needs the pilot."""
        self.trouble, self.batch, self.words, self.broken = 0, None, None, set()
        try:
            with lock(self.home):
                self.store = Store(self.home)
                self._run(card, quad, [Path(f) for f in logs], offline)
        except (Busy, Stop, RuntimeError) as e:
            self.fail(str(e))
        except OSError as e:
            self.fail(f"stopped: {why(e)}{f' ({e.filename})' if e.filename else ''}. Nothing was deleted for it: run it again when that is put right.")
        except KeyboardInterrupt:
            self.fail("stopped. Nothing is lost: run it again to go on.")
            return 130
        return 1 if self.trouble else 0

    def _run(self, card, quad, logs: list[Path], offline: bool) -> None:
        self._mend()
        server = self._server(offline)
        if server:
            self._take_back(server)
            server = self._look_in(server)
        card = self._card(card)
        plan = None
        line = self._line(quad)
        try:
            box = Blackbox(line, self.clock, self.pause) if line else None
            job = self._flash(box) if box else None
            if card:
                plan, server = self._plan(card, server)
            logs = self._new_logs(logs)
            if (job and job[0] == "new") or logs or (plan and plan["new"]):
                self.words = self._words()
            if job:
                self._log(box, job)
        finally:
            if line:
                line.close()
        for f in logs:
            self._add_log(f)
        if plan:
            self._collect(plan)
        if server:
            self._upload(server)
            if card:
                self._free(card, server)
        self._summary()

    def _mend(self) -> None:
        """What a run that was stopped left behind: copies on their way in, a file whose place in its batch was noted
        and not taken, a copy that was to be deleted and was not. A batch whose folder the pilot deleted is off the
        list (that is how one is given up); one that misses a file is said, and so is a folder that is on no list."""
        if self.store.tmp.is_dir():
            for p in self.store.tmp.iterdir():
                with contextlib.suppress(OSError):
                    p.unlink()
        for b in self.store.state["batches"]:
            if b["stage"] == "done":
                self._clear(b, title(b))
        given_up = []

        def change(s):
            placing, s["placing"] = s["placing"], None
            if placing:
                b = next((b for b in s["batches"] if b["id"] == placing["batch"] and b["stage"] == "pending"), None)
                item = next((i for i in b["items"] if i["name"] == placing["name"]), None) if b else None
                f = self.store.dir(placing["batch"]) / placing["name"]
                if item and not (f.is_file() and f.stat().st_size == item["size"]):
                    b["items"].remove(item)
            for b in list(s["batches"]):
                if self.store.dir(b["id"]).is_dir():
                    continue
                if b["stage"] == "committed" or (b["stage"] == "pending" and b["items"]):
                    s["batches"].remove(b)
                    given_up.append(b)
                    if b["stage"] == "pending":             # what it left staged is taken back when the server is in reach
                        s["gone"] = (s["gone"] + [{"id": b["id"], "names": [i["name"] for i in b["items"]]}])[-50:]
                elif b.get("kept"):
                    b["kept"] = []
            s["batches"] = [b for b in s["batches"] if b["stage"] != "pending" or b["items"]]
            done = [b for b in s["batches"] if b["stage"] == "done" and not b.get("kept")]
            for old in done[:-30]:                           # the last thirty are remembered: their logs' marks with them
                s["batches"].remove(old)
        self.store.update(change)
        for b in given_up:
            logs = [i["name"] for i in b["items"] if i["kind"] == "log"]
            gone = f"{title(b)}: its folder is gone from this computer, so the batch is off the list. "
            if b["stage"] != "pending":
                self.say(gone + "It was handed in: the player says how it went.")
            elif logs:
                self.fail(gone + f"The quad's log it held ({', '.join(logs)}) went with it. Clips of it that are still on the card are new again.")
            else:
                self.say(gone + "Clips of it that are still on the card are new again.")
        for b in self.store.state["batches"]:
            if b["stage"] != "pending":
                continue
            for i in b["items"]:
                f = self.store.dir(b["id"]) / i["name"]
                if not f.is_file() or f.stat().st_size != i["size"]:
                    self.broken.add(b["id"])
                    self.fail(f"{i['name']} of {title(b)} is not on this computer as it was collected, so the batch is not handed in. "
                              f"Put the file back, or give the batch up. {self._way_out(b)}")
                    break
        listed, strays = {b["id"] for b in self.store.state["batches"]}, []
        with contextlib.suppress(OSError):
            for d in sorted((self.home / "batches").iterdir()):
                if d.name in listed or not d.is_dir():
                    continue
                try:
                    d.rmdir()                               # one a run made and never filled
                except OSError:
                    strays.append(d.name)
        if strays:
            one = len(strays) == 1
            self.say(f"{count(len(strays), 'folder')} in {self.home / 'batches'} {'is' if one else 'are'} on no list of this companion "
                     f"({', '.join(strays[:5])}{', ...' if len(strays) > 5 else ''}): nothing is done with {'it' if one else 'them'}. "
                     "Take the files in again (--card FOLDER for clips, --log FILE for a log), or delete the folder.")

    def _way_out(self, b: dict) -> str:
        """How a batch that cannot go is given up, and what must not go with it."""
        folder = self.store.dir(b["id"])
        logs = [i["name"] for i in b["items"] if i["kind"] == "log" and (folder / i["name"]).is_file()]
        return f"To give it up, delete its folder: {folder}." + (
            f" It holds the quad's log ({', '.join(logs)}): move that out first and give it again with --log FILE, or it is lost." if logs else "")

    def _clear(self, b: dict, named: str) -> bool:
        """This computer's copy of a batch the server is done with: every file but the clips that stay (`kept`).
        What cannot be deleted now (a file another program holds) is said, and the next run tries again."""
        folder, kept, left = self.store.dir(b["id"]), b.get("kept") or [], []
        if not folder.is_dir():
            return True
        for i in b["items"]:
            if i["name"] not in kept:
                try:
                    (folder / i["name"]).unlink()
                except FileNotFoundError:
                    pass
                except OSError as e:
                    left.append(f"{i['name']} ({why(e)})")
        if not kept and not left:
            shutil.rmtree(folder, ignore_errors=True)
        if left:
            self.fail(f"{named}: the server is done with it, but this computer's copy could not be deleted: {', '.join(left)}. "
                      f"The next run tries again: {folder}")
        return not left

    def _most(self) -> int:
        """The bytes a batch may hold: half of what the server's drop takes at most, as far as that is known."""
        quota = self.store.state["limits"].get("quota")
        return min(BATCH_BYTES, quota // 2) if quota else BATCH_BYTES

    # ---- the server ----------------------------------------------------------------------------------------------

    def _server(self, offline: bool):
        """The server, when this computer is paired and it answers; None otherwise, with a word why."""
        if offline:
            return None
        pairing = self.store.pairing
        if pairing is None:
            self.say("not paired with a server yet: this run only collects. Pair with: acroscope_companion.py pair")
            return None
        server = self.connect(pairing["url"], pairing["token"])
        patient, server.timeout = server.timeout, min(server.timeout, HELLO)
        try:
            limits = _limits(server.device())
        except DropError as e:
            if e.status == 401:
                self.fail("the server no longer takes this computer's token (was the device revoked?): pair again with "
                          "acroscope_companion.py pair. What waits here stays here.")
            else:
                self.fail(f"the server at {pairing['url']} cannot be used: {e}")
            return None
        except (OSError, http.client.HTTPException) as e:
            self.say(f"the server does not answer ({why(e)}): this run only collects. Run it again when the server is in reach.")
            return None
        finally:
            server.timeout = patient
        if limits != self.store.state["limits"]:
            self.store.update(lambda s: s.update(limits=limits))
        return server

    def _take_back(self, server) -> None:
        """What the batches given up since left staged on the server: taken back, so the server does not call their
        clips on their way for as long as it keeps a staging nobody finishes. A batch whose commit had arrived is
        the server's, and stays."""
        for g in list(self.store.state["gone"]):
            try:
                for name in [*g["names"], SIDECAR]:
                    if _plain(name):
                        server.delete(g["id"], name)
            except DropError as e:
                if not 400 <= e.status < 500:               # the server is in trouble: asked again at the next run
                    return
            except (OSError, http.client.HTTPException):    # handed in after all is a refusal (4xx): not ours to take, and let go
                return
            self.store.update(lambda s, g=g: s.update(gone=[x for x in s["gone"] if x["id"] != g["id"]]))

    def _known(self, server, fingerprints: list[str]) -> tuple[set, set]:
        """(the clips the server has, the ones on their way to it), of the ones asked about and of no other. An
        answer that is not two lists of fingerprints is not the drop's, and a clip said to be both is on its way."""
        have, arriving = set(), set()
        asked = list(dict.fromkeys(fingerprints))
        for i in range(0, len(asked), 1000):
            part = asked[i:i + 1000]
            try:
                out = server.known(part)
            except DropError as e:
                if e.status != 404:
                    raise
                raise DropError(404, "this server does not know the question: it is older than this companion. Update acroscope on the server") from None
            if not isinstance(out, dict) or not all(isinstance(out.get(k), list) and all(isinstance(f, str) for f in out[k]) for k in ("have", "arriving")):
                raise DropError(0, "asking which clips the server has: the answer is not the drop's")
            arriving |= set(out["arriving"]) & set(part)
            have |= set(out["have"]) & set(part)
        return have - arriving, arriving

    def _remember(self, have) -> None:
        """What the server said it has, for a collect in the field: there it cannot be asked."""
        if set(have) - set(self.store.state["had"]):
            self.store.update(lambda s: s.update(had=(s["had"] + sorted(set(have) - set(s["had"])))[-5000:]))

    def _look_in(self, server):
        """How the batches handed in are doing. This computer's copy of one goes when the server is done with it;
        of a clip, only when the server says it has that clip."""
        asked = [b for b in self.store.state["batches"] if b["stage"] == "committed" or (b["stage"] == "done" and b.get("kept"))]
        if not asked:
            return server
        try:
            rows = server.batches()
            for b in asked:
                row = rows.get(b["id"])
                if row is None:
                    self.fail(f"{title(b)}: the server does not know this batch as this computer's (was it paired again since?). "
                              f"Its files stay here: {self.store.dir(b['id'])}. When the day is in the player as it should be, delete that "
                              "folder and the batch is off the list.")
                elif row["status"] == "done":
                    self._done(server, b, row)
                elif row["status"] == "failed":
                    self.fail(f"{title(b)}: it failed on the server: {plain(row.get('error')) or 'the server does not say why'}. This computer keeps "
                              "its copy. Try the batch again in the player's inbox, then run this again.")
                else:
                    self.say(f"{title(b)}: handed in, the server is not done with it yet. This computer keeps its copy until it is.")
        except DropError as e:
            self.fail(f"the server could not say how the batches are doing: {e}. Nothing was deleted.")
            return None
        except (OSError, http.client.HTTPException) as e:
            if local(e):
                raise
            self.say(f"the server stopped answering ({why(e)}): this run only collects.")
            return None
        return server

    def _done(self, server, b: dict, row: dict) -> None:
        """A batch the server is done with: what it made of the clips is said, and this computer's copy goes, but
        for the clips the server does not have."""
        folder = self.store.dir(b["id"])
        clips = [i for i in b["items"] if i["kind"] == "clip" and (b["stage"] != "done" or i["name"] in b.get("kept", []))]
        have = self._known(server, [i["fingerprint"] for i in clips])[0] if clips else set()
        kept = [i["name"] for i in clips if i["fingerprint"] not in have]
        said = {k: plain(row.get(k), 80) for k in ("status", "session", "place") if isinstance(row.get(k), str)}
        named = title(dict(b, place=said.get("place") or b.get("place"), date=(said.get("session") or b["date"])[:10]))
        first = b["stage"] != "done"
        result = row.get("result") if isinstance(row.get("result"), dict) else {}

        def under(key: str) -> list[dict]:
            names = result.get(key) if isinstance(result.get(key), list) else []
            return [i for i in clips if i["name"] in names]
        short, unread = under("short"), under("broken")

        def change(s):
            mine = next(x for x in s["batches"] if x["id"] == b["id"])
            mine.update(stage="done", server=said, kept=kept)
            s["had"] = (s["had"] + sorted(have - set(s["had"])))[-5000:]
            s["unread"] = (s["unread"] + sorted({i["fingerprint"] for i in unread} - set(s["unread"])))[-5000:]
        self.store.update(change)                            # first what stays is noted, then the rest goes
        cleared = self._clear(self.store.batch(b["id"]), named)
        if kept:
            self.fail(f"{named}: the server is done with the batch, but it does not have {', '.join(kept)}. "
                      f"{'Its copy stays' if len(kept) == 1 else 'Their copies stay'} here: {folder}. "
                      "A clip that is still on the card goes up again by itself. For one that is not: copy it into a folder of its own and "
                      "run this with --card and that folder.")
        elif cleared:
            what = count(sum(1 for i in b["items"] if i["kind"] == "clip"), "clip") + ", " + count(sum(1 for i in b["items"] if i["kind"] == "log"), "log")
            self.say(f"{named}: the server is done with it ({what}). This computer's copy is deleted." if first
                     else f"{named}: the server has the rest of it now. This computer's copy is deleted.")
        if short:
            self.say(f"  {', '.join(i['name'] for i in short)}: too short to keep, the server binned {'it' if len(short) == 1 else 'them'}.")
        if unread:
            one = len(unread) == 1
            self.fail(f"  {', '.join(i['name'] for i in unread)}: the server could not read {'it' if one else 'them'}, and set aside what came. "
                      f"{'Its copy' if one else 'Their copies'} on the card {'is' if one else 'are'} not offered for deleting.")

    # ---- the card ------------------------------------------------------------------------------------------------

    def _card(self, pointed) -> Card | None:
        try:
            if pointed is not None:
                card = card_at(pointed)
            else:
                found = self.cards()
                if len(found) > 1:
                    self.fail("several cards with clips are in. Say which one with --card FOLDER:\n" + "\n".join(f"  {p}" for p in found))
                    return None
                if not found:
                    self.say("no card with clips is in (a card is a plugged-in drive with VID*.mov in its DCIM folder; --card FOLDER points at another folder).")
                    return None
                card = Card(found[0])
            mine, theirs = self.home.resolve(), card.folder.resolve()
            if theirs == mine or mine in theirs.parents or theirs in mine.parents:
                self.fail(f"{card.folder}: not a card: it is, or holds, the folder the companion keeps its own files in ({self.home}).")
                return None
            return card
        except (ValueError, OSError) as e:
            self.fail(f"the card: {e if isinstance(e, ValueError) else why(e)}")
            return None

    def _plan(self, card: Card, server):
        """What a collect would take from the card, and what the server says of its clips. The server, too, when it
        could not say: then it is not asked again in this run, and nothing is sent or freed on its word."""
        try:
            clips, others = card.files()
        except OSError as e:
            self.fail(f"the card cannot be read ({why(e)}).")
            return None, server
        here = {i["fingerprint"] for b in self.store.state["batches"] if b["stage"] in ("pending", "committed")
                for i in b["items"] if i["kind"] == "clip"}
        prints, first, unread, twins = {}, {}, [], []
        for c in clips:
            try:
                prints[c.name] = fingerprint(c.path)
            except OSError as e:
                unread.append(f"{c.name} ({why(e)})")
                continue
            if first.setdefault(prints[c.name], c.name) != c.name:
                twins.append(c.name)
        ask = [f for f in first if f not in here]
        have, arriving, asked = set(), set(), False
        if server and ask:
            try:
                have, arriving = self._known(server, ask)
                asked = True
            except DropError as e:
                self.fail(f"the server could not say which clips it has: {e}. Nothing is uploaded or freed in this run.")
                server = None
            except (OSError, http.client.HTTPException) as e:
                self.say(f"the server stopped answering ({why(e)}): this run only collects.")
                server = None
        if asked:
            self._remember(have)
        else:
            have = set(ask) & set(self.store.state["had"])
        fresh = [c for c in clips if c.name in prints and c.name not in twins and prints[c.name] not in here | have | arriving]
        large = [c for c in fresh if c.size > MAX_FILE]
        new = [c for c in fresh if c.size <= MAX_FILE]
        parts = [f"{len(new)} new ({size(sum(c.size for c in new))})"] if new else ["none new"]
        n_have = sum(1 for f in first if f in have)
        n_coming = sum(1 for f in first if f in arriving)
        n_here = sum(1 for f in first if f in here)
        if n_have:
            parts.append(f"{n_have} the server has" + ("" if asked else " (as it said last time)"))
        if n_coming:
            parts.append(f"{n_coming} on their way to the server")
        if n_here:
            parts.append(f"{n_here} collected on this computer already")
        self.say(f"the card ({card.folder}): {count(len(clips), 'clip')}: {', '.join(parts)}." if clips else f"the card ({card.folder}): no clips.")
        if others:
            self.say(f"  {count(len(others), 'other file')} there {'is' if len(others) == 1 else 'are'} left alone: "
                     f"{', '.join(others[:5])}{', ...' if len(others) > 5 else ''}")
        for name in twins:
            self.say(f"  {name} is the same recording as {first[prints[name]]}: it is left alone.")
        for line in unread:
            self.fail(f"  {line}: it cannot be read, and is left on the card.")
        for c in large:
            self.fail(f"  {c.name} is larger than the server takes ({size(c.size)}, and a file may have {size(MAX_FILE)}): it stays on the card.")
        return {"card": card, "new": new, "prints": prints}, server

    def _collect(self, plan: dict) -> None:
        """Copy the new clips into the run's batch. Each is copied aside under a .part name, checked against what the
        card said of it, and only then put in its batch. The card is only read."""
        new, prints = plan["new"], plan["prints"]
        if not new:
            return
        total, room = sum(c.size for c in new), free_bytes(self.home)
        if total + MARGIN > room:
            self.fail(f"not enough room on this computer: {count(len(new), 'clip')} need {size(total)}, {size(room)} are free "
                      f"and {size(MARGIN)} of that is kept free. Nothing was copied.")
            return
        self.store.tmp.mkdir(parents=True, exist_ok=True)
        done = 0
        for n, c in enumerate(new, 1):
            part = self.store.tmp / f"in-{os.getpid()}-{n}.part"
            try:
                copied = 0
                with open(c.path, "rb") as source, open(part, "wb") as out:
                    while True:
                        block = source.read(1 << 20)
                        if not block:
                            break
                        out.write(block)
                        copied += len(block)
                        self.tick(f"copying {c.name} ({n} of {len(new)}): {(done + copied) * 100 // max(total, 1)}%")
                    out.flush()
                    os.fsync(out.fileno())
                now = os.lstat(c.path)
                if copied != c.size or (now.st_size, now.st_mtime_ns) != (c.size, c.modified) or fingerprint(part) != prints[c.name]:
                    raise Stop("it changed on the card while it was copied")
                self._place(part, {"name": c.name, "size": c.size, "kind": "clip", "fingerprint": prints[c.name]})
                done += c.size
            except (OSError, Stop) as e:
                self.fail(f"{c.name}: not collected: {e if isinstance(e, Stop) else why(e)}. {n - 1} of {count(len(new), 'new clip')} "
                          "are collected; the rest is still on the card. Run this again to go on.")
                return
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(part)
        self.say(f"collected {count(len(new), 'clip')} ({size(total)}): {', '.join(c.name for c in new[:4])}{', ...' if len(new) > 4 else ''}")

    def _place(self, part: Path, item: dict) -> None:
        """A whole file from its .part into the run's batch. Its place on the list is noted first and marked as being
        taken (`placing`), then the file is renamed in and the mark taken off: a run that dies between the note and
        the rename is put right by the next (`_mend`). When the note cannot be written, nothing moved."""
        current = self.store.batch(self.batch) if self.batch else None
        new = None
        if current is None or len(current["items"]) >= BATCH_FILES or (
                current["items"] and sum(i["size"] for i in current["items"]) + item["size"] > self._most()):
            now = self.clock()
            new = {"id": batch_id(now), "place": self.words["place"], "date": self.words["date"], "created_at": now.isoformat(timespec="seconds"),
                   "tags": self.words["tags"], "note": self.words["note"], "stage": "pending", "items": []}
        batch = new["id"] if new else current["id"]
        if not new and any(i["name"].casefold() == item["name"].casefold() for i in current["items"]):
            raise Stop(f"a file named {item['name']} is in this batch already")
        folder = self.store.dir(batch)
        folder.mkdir(parents=True, exist_ok=True)

        def add(s):
            if new:
                s["batches"].append(copy.deepcopy(new))
            next(b for b in s["batches"] if b["id"] == batch)["items"].append(item)
            s["placing"] = {"batch": batch, "name": item["name"]}
        self.store.update(add)
        self.batch = batch
        try:
            os.replace(part, folder / item["name"])
        except Exception:
            def take_back(s):
                b = next(b for b in s["batches"] if b["id"] == batch)
                b["items"] = [i for i in b["items"] if i["name"] != item["name"]]
                s["placing"] = None
            self.store.update(take_back)
            raise
        # taken: the mark comes off, so a file that goes missing later is said, not mended away. Left standing by a
        # list that cannot be written, the next run reads it and finds the file in its place
        with contextlib.suppress(OSError):
            self.store.update(lambda s: s.update(placing=None))

    # ---- the quad and its log ------------------------------------------------------------------------------------

    def _find_quad(self, wanted):
        if wanted:
            return open_quad(wanted)
        ports = quad_ports()
        if len(ports) > 1:
            raise Stop("several ports could be the quad's. Say which one with --quad PORT:\n" + "\n".join(f"  {p}" for p in ports))
        return open_quad(ports[0]) if ports else None

    def _line(self, wanted):
        try:
            return self.quad(wanted)
        except (OSError, Stop) as e:
            self.fail(f"the quad: {e if isinstance(e, Stop) else why(e)}")
            return None

    def _saved_logs(self) -> list[tuple[dict, dict]]:
        """(batch, item) of every log on the list that is safe: the server is done with its batch, or it is on this
        computer as it was saved."""
        out = []
        for b in self.store.state["batches"]:
            for i in b["items"]:
                if i["kind"] != "log" or not i.get("mark"):
                    continue
                f = self.store.dir(b["id"]) / i["name"]
                if b["stage"] == "done" or (f.is_file() and f.stat().st_size == i["size"]):
                    out.append((b, i))
        return out

    def _flash(self, box: Blackbox):
        """What there is to do with the quad's flash: ("new", bytes) for a log to save, ("saved", item) for one this
        computer saved off it before and the flash still holds, ("file", item) for one the pilot gave as a file,
        None for nothing."""
        try:
            flash = box.flash()
            if not flash.present:
                self.say("the quad: this flight controller has no flash for logs.")
                return None
            if not flash.used:
                self.say("the quad: its flash is empty.")
                return None
            for _, item in self._saved_logs():
                if item["mark"]["size"] == flash.used and box.holds(item["mark"]):
                    return ("file" if item.get("from") == "file" else "saved"), item
            return "new", flash.used
        except OSError as e:
            self.fail(f"the quad does not answer as a Betaflight flight controller does ({why(e)}). Its flash is left as it is.")
            return None

    def _log(self, box: Blackbox, job) -> None:
        if job[0] == "file":                                # never read off the quad by this companion: no erase rests on it
            return self.say(f"the quad: its flash holds the log you gave as a file ({job[1]['name']}). It is not saved again, and not "
                            "erased from here: erase the flash in the Betaflight Configurator, where you saved it.")
        if job[0] == "saved":
            item = job[1]
            self.say(f"the quad: its flash still holds the log saved before ({item['name']}): it is not saved again.")
            return self._offer_erase(box, item["mark"], item["name"])
        self.store.tmp.mkdir(parents=True, exist_ok=True)
        saved = None
        try:
            saved = box.download(self.store.tmp, lambda done, total, temp: self.tick(
                f"saving the quad's log: {done * 100 // total}% of {size(total)}" + (f", core {temp} °C" if temp is not None else "")))
            if saved is None:
                return
            item = {"name": saved.path.name, "size": saved.mark["size"], "kind": "log", "mark": saved.mark}
            self._place(saved.path, item)
        except (OSError, Stop) as e:
            self.fail(f"the quad's log was not saved: {e if isinstance(e, Stop) else why(e)}. The flash is left as it is.")
            return
        finally:
            if saved:
                with contextlib.suppress(OSError):
                    os.unlink(saved.path)
        if saved.peak is not None:
            self.say(f"the quad's core temperature peaked at {saved.peak} °C while its log was read.")
        self._offer_erase(box, saved.mark, item["name"])

    def _offer_erase(self, box: Blackbox, mark: dict, name: str) -> None:
        """The flash is erased only after a yes, and only while it still holds the very log that was saved."""
        if not self.yes(f"The quad's log is saved and checked: {name} ({size(mark['size'])}). Erase the quad's flash now? Type yes to erase: "):
            self.say("the quad's flash is left as it is.")
            return
        try:
            if not box.holds(mark):
                self.fail("the quad's flash no longer holds that log (it was written to or erased since, or this is another quad): it is not erased.")
                return
        except OSError as e:
            self.fail(f"the quad does not answer any more ({why(e)}): its flash is not erased.")
            return
        self.say("erasing the quad's flash (a minute or two; keep it plugged in)...")
        try:
            box.erase()
        except OSError as e:
            self.fail(f"the erase did not end as it should ({why(e)}). Look in the Betaflight Configurator whether the flash is empty before you fly.")
            return
        self.say("the quad's flash is erased.")

    def _new_logs(self, files: list[Path]) -> list[Path]:
        """Of the saved logs the pilot gave, the ones to take in: each once, and not one this computer has."""
        marks = [i["mark"] for _, i in self._saved_logs()]
        out = []
        for f in files:
            try:
                mark = mark_of(f)
            except OSError as e:
                self.fail(f"{f.name}: {why(e)}")
                continue
            if mark is None:
                self.fail(f"{f.name}: not a blackbox log (it does not start like one).")
            elif mark in marks:
                self.say(f"{f.name}: this computer has this log already.")
            else:
                marks.append(mark)
                out.append(f)
        return out

    def _add_log(self, f: Path) -> None:
        """A log saved elsewhere (the Betaflight Configurator's "save flash to file") into the run's batch. It keeps a
        name in the Configurator's pattern; under any other it is named from its own header and the file's time."""
        self.store.tmp.mkdir(parents=True, exist_ok=True)
        part = self.store.tmp / f"in-{os.getpid()}-log.part"
        try:
            with open(f, "rb") as source, open(part, "wb") as out:
                shutil.copyfileobj(source, out, 1 << 20)
                out.flush()
                os.fsync(out.fileno())                      # through the handle that wrote it: Windows takes no other
            with open(part, "rb") as copied:
                head = copied.read(64 << 10)
            mark = mark_of(part)
            if mark is None or mark != mark_of(f):
                raise Stop("it changed while it was copied")
            name = f.name
            if not (_CONFIGURATOR.fullmatch(name) and is_log(name)):
                lines = [line for line in head.decode("latin-1").split("\n") if line.startswith("H ")]

                def header(key):
                    return next((line.split(":", 1)[1].strip() for line in lines if line.startswith(f"H {key}:")), "")
                board = header("Board information").split(" ")[-1] or "UNKNOWN"
                name = log_name(header("Craft name"), board, datetime.fromtimestamp(os.path.getmtime(f)))
            if mark in [i["mark"] for _, i in self._saved_logs()]:      # the cable brought the same log in this run
                return self.say(f"{f.name}: this computer has this log already.")
            self._place(part, {"name": name, "size": mark["size"], "kind": "log", "mark": mark, "from": "file"})
            self.say(f"the saved log is taken in as {name}.")
        except (OSError, Stop) as e:
            self.fail(f"{f.name}: not taken in: {e if isinstance(e, Stop) else why(e)}")
        finally:
            with contextlib.suppress(OSError):
                os.unlink(part)

    # ---- the pilot's words ---------------------------------------------------------------------------------------

    def _until(self, question: str, default: str, read, wrong: str):
        """An answer `read` can make something of: asked again, a few times, when it cannot. `-` takes back a default."""
        for _ in range(5):
            self._end_line()
            answer = self.ask(f"{question} [{default or 'none'}]: ", default)
            value = read("" if answer.strip() == "-" else answer)
            if value is not None:
                return value
            self.say(wrong)
        return read(default) if read(default) is not None else read("")

    def _words(self) -> dict:
        """Where it was flown, the day, the tags and the note, for the batches this run makes. The place is offered
        again every time; the day's tags and note for as long as it is that day."""
        today, said = self.clock().date().isoformat(), self.store.state["said"]
        same = said.get("on") == today

        def day(text):
            try:
                return date.fromisoformat(text).isoformat() if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text.strip()) else None
            except ValueError:
                return None

        def tags(text):
            names = [t for t in (x.strip() for x in text.split(",")) if t]
            if any(label(t) is None for t in names):
                return None
            return [t for n, t in enumerate(names) if t.casefold() not in {x.casefold() for x in names[:n]}][:20]
        words = {
            "place": self._until("Place (where you flew)", said.get("place", ""), lambda t: "" if not t.strip() else label(t),
                                 "a place's name is one line of at most 40 characters, without a comma."),
            "date": self._until("Day flown", said.get("date", today) if same else today, day, "a day is written YYYY-MM-DD, like 2026-12-28."),
            "tags": self._until("Tags, with commas between them", ", ".join(said.get("tags", [])) if same else "", tags,
                                "a tag is at most 40 characters."),
            # one line of what a file and a terminal can hold: a byte the terminal could not read comes as half a character
            "note": self._until("Note", said.get("note", "") if same else "",
                                lambda t: " ".join("".join(c for c in t if c.isprintable() or c.isspace()).split())[:2000], ""),
        }
        self.store.update(lambda s: s.update(said=dict(words, on=today)))
        if not words["place"]:
            self.say("no place: the server files the day as unsorted. Give it its place in the player.")
        return words

    # ---- the upload ----------------------------------------------------------------------------------------------

    def _upload(self, server) -> None:
        """Every batch that waits, oldest first; the first that cannot go stops the run, so they arrive in the order
        they were made (ingest numbers a day's clips in that order)."""
        for b in sorted((b for b in self.store.state["batches"] if b["stage"] == "pending"), key=lambda b: b["id"]):
            if b["id"] in self.broken:
                return
            try:
                self._hand_in(server, b)
            except Stop as e:
                return self.fail(str(e))
            except DropError as e:
                if e.status == 401:
                    return self.fail("the server no longer takes this computer's token: pair again with acroscope_companion.py pair. What waits here stays here.")
                if e.status == 507:
                    return self.fail(f"{title(b)}: the server has no room for it right now ({e}). Run this again later.")
                return self.fail(f"{title(b)}: not handed in: {e}")
            except (OSError, http.client.HTTPException) as e:
                if local(e):
                    raise
                return self.fail(f"{title(b)}: the connection broke ({why(e)}). What went up stays up: run it again to go on.")

    def _hand_in(self, server, b: dict) -> None:
        """One batch to the server: what it is called (its sidecar), every file declared with its length, then the
        files, then the commit. Before a clip's first byte the server is asked about it once more: one it has by now
        is left out and this computer's copy let go, and one another device is sending makes the batch wait."""
        batch, folder = b["id"], self.store.dir(b["id"])
        side = sidecar(b, (self.store.pairing or {}).get("device")).encode()
        items = sorted(b["items"], key=lambda i: (i["kind"] != "log", i["name"]))       # the logs first: small, and ingest wants them first
        total = sum(i["size"] for i in items)
        quota = _limits(server.device()).get("quota")
        if quota and total + len(side) > quota:
            raise Stop(f"{title(b)}: it is larger than the server's drop takes in all ({size(total)}, and the drop takes {size(quota)}), "
                       f"so it cannot go up as it is. {self._way_out(b)} Its clips that are still on the card are then collected again, "
                       "in batches that fit.")
        self.say(f"{title(b)}: uploading {count(len(items), 'file')}, {size(total)}.")
        try:
            server.put(batch, SIDECAR, side)
        except DropError as e:
            # a batch id the server has as handed in: when it is this device's (a commit whose answer was lost), the
            # batch is with the server
            row = server.batches().get(batch) if e.status == 409 else None
            if row is None:
                raise
            self._committed(batch, row)
            return self.say(f"{title(b)}: it was handed in before (the answer was lost then).")
        ups = {}
        try:
            for i in items:
                ups[i["name"]] = server.declare(batch, i["name"], i["size"])
        except DropError as e:
            if e.status == 507:                             # no room for all of it now: what has no byte there yet holds none either
                for name, upload in ups.items():
                    with contextlib.suppress(DropError, OSError, http.client.HTTPException):
                        if server.offset(upload) == 0:
                            server.delete(batch, name)
            raise
        sent, up = [], 0
        for i in items:
            if i["kind"] == "clip" and server.offset(ups[i["name"]]) < i["size"]:        # not whole here: so a yes is not about our own
                have, arriving = self._known(server, [i["fingerprint"]])
                if i["fingerprint"] in have:
                    server.delete(batch, i["name"])
                    self._let_go(batch, i)
                    self.say(f"  {i['name']}: the server has it already (another device sent it): it is not sent again, and this computer's copy is deleted.")
                    continue
                if i["fingerprint"] in arriving:
                    raise Stop(f"{title(b)}: {i['name']} is on its way to the server from another device, so it is not sent again and the batch waits. "
                               "Run this again when that device's batch is done. (Was that device this computer, before it was paired again? "
                               "Then revoke the old one on the player's config page, devices tab: what it left half up goes with it.)")
            before = up
            server.send(batch, i["name"], folder / i["name"], piece=self.piece,
                        progress=lambda at, i=i, before=before: self.tick(f"uploading {i['name']}: {(before + at) * 100 // max(total, 1)}% of {size(total)}"))
            up += i["size"]
            sent.append(i)
        if not sent:
            server.delete(batch, SIDECAR)
            self.store.update(lambda s: s.update(batches=[x for x in s["batches"] if x["id"] != batch]))
            shutil.rmtree(folder, ignore_errors=True)
            return self.say(f"{title(b)}: the server has all of it already: nothing was sent.")
        row = server.commit(batch, {**{i["name"]: i["size"] for i in sent}, SIDECAR: len(side)})
        self._committed(batch, row)
        self.say(f"{title(b)}: handed in. The server takes it from here; this computer keeps its copy until the server is done.")

    def _committed(self, batch: str, row: dict) -> None:
        said = {k: plain(row.get(k), 80) for k in ("status", "session", "place") if isinstance(row.get(k), str)}
        self.store.update(lambda s: next(x for x in s["batches"] if x["id"] == batch).update(stage="committed", server=said))

    def _let_go(self, batch: str, item: dict) -> None:
        """A clip the server has, out of a batch that waits: off the list first, then the file."""
        def change(s):
            b = next(x for x in s["batches"] if x["id"] == batch)
            b["items"] = [i for i in b["items"] if i["name"] != item["name"]]
            s["had"] = (s["had"] + [item["fingerprint"]])[-5000:]
        self.store.update(change)
        with contextlib.suppress(FileNotFoundError):
            (self.store.dir(batch) / item["name"]).unlink()

    # ---- freeing the card ----------------------------------------------------------------------------------------

    def _free(self, card: Card, server) -> None:
        """Delete from the card the clips the server has: asked about now, named to the pilot, and after a yes each
        one read off the card again right before it goes. On its way to the server is never enough, and a clip the
        server said it could not read is not offered."""
        try:
            clips, _ = card.files()
            prints = {}
            for c in clips:
                with contextlib.suppress(OSError):
                    prints[c.name] = fingerprint(c.path)
            have = self._known(server, list(prints.values()))[0] if prints else set()
        except DropError as e:
            return self.fail(f"the server could not say which clips it has: {e}. Nothing is deleted from the card.")
        except (OSError, http.client.HTTPException) as e:
            return self.say(f"the card is not freed: {why(e)}.")
        self._remember(have)
        unread = set(self.store.state["unread"])
        offer = [c for c in clips if prints.get(c.name) in have - unread]
        aside = [c for c in clips if prints.get(c.name) in have & unread]
        if aside:                                           # what is on the card may be the only copy that plays
            one = len(aside) == 1
            self.say(f"{', '.join(c.name for c in aside)}: the server could not read {'it' if one else 'them'}, so "
                     f"{'it stays' if one else 'they stay'} on the card. Play {'it' if one else 'them'} from the card, and delete "
                     f"{'it' if one else 'them'} there yourself if {'it is' if one else 'they are'} no good.")
        if not offer:
            return
        self.say(f"{count(len(offer), 'clip')} on the card {'is' if len(offer) == 1 else 'are'} on the server ({size(sum(c.size for c in offer))}):")
        for c in offer:
            self.say(f"  {c.name}  {size(c.size)}")
        these = "this 1 clip" if len(offer) == 1 else f"these {len(offer)} clips"
        if not self.yes(f"Delete {these} from the card ({card.folder})? Type yes to delete: "):
            return self.say("nothing was deleted from the card.")
        gone = freed = 0
        for c in offer:
            try:
                now = os.lstat(c.path)
                if not stat.S_ISREG(now.st_mode) or (now.st_size, now.st_mtime_ns) != (c.size, c.modified) or fingerprint(c.path) != prints[c.name]:
                    self.fail(f"  {c.name}: not deleted: it is no longer the recording the server has (it changed on the card).")
                    continue
                os.unlink(c.path)
                gone, freed = gone + 1, freed + c.size
            except OSError as e:
                self.fail(f"  {c.name}: not deleted: {why(e)}.")
        settle()
        self.say(f"deleted {count(gone, 'clip')} ({size(freed)}) from the card. Eject the card before you take it out.")

    def _summary(self) -> None:
        waiting = [b for b in self.store.state["batches"] if b["stage"] == "pending"]
        if waiting:
            what = ", ".join(title(b) for b in waiting[:3]) + (", ..." if len(waiting) > 3 else "")
            self.say(f"{count(len(waiting), 'batch')} wait{'s' if len(waiting) == 1 else ''} on this computer to go up ({what}): "
                     f"{self.home / 'batches'}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="acroscope_companion.py",
        description="acroscope's desktop companion: the quad's log and the goggles' clips of a flying day, to your acroscope server.",
        epilog="Run it without a command for a flying day. It deletes nothing without the server having it, and nothing on the "
               "card or the quad without a typed yes. The docs: docs/desktop.md in the acroscope repository.")
    ap.add_argument("command", nargs="?", choices=["run", "pair"], default="run",
                    help="run (the default): a flying day. pair: once, with the pairing code from the player's config page, devices tab")
    ap.add_argument("--card", metavar="FOLDER", help="the card's folder, when it is not found by itself: its DCIM folder is read when it has one, else the folder")
    ap.add_argument("--quad", metavar="PORT", help="the quad's serial port, when it is not found by itself (Linux, macOS)")
    ap.add_argument("--log", metavar="FILE", action="append", default=[],
                    help="a blackbox log saved with the Betaflight Configurator, in place of the cable; may be given more than once")
    ap.add_argument("--offline", action="store_true", help="do not talk to the server in this run: collect only (on a connection that costs)")
    ap.add_argument("--home", metavar="FOLDER", help="where the companion keeps its pairing, its list and the batches' files")
    ap.add_argument("--version", action="version", version=f"acroscope desktop companion {VERSION}")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):                 # a place's name a terminal cannot show is no reason to stop
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    c = Companion(a.home)
    if a.command == "pair":
        import getpass
        try:
            name = c.pair(getpass.getpass("The pairing code from the player (config page, devices tab). It is not shown as you paste it: "))
        except (Stop, Busy, RuntimeError) as e:             # a list that cannot be read, too: nothing is paired over it
            print(e, file=sys.stderr)
            return 1
        except OSError as e:
            print(f"not paired: {why(e)}{f' ({e.filename})' if e.filename else ''}.", file=sys.stderr)
            return 1
        except (EOFError, KeyboardInterrupt):
            print("\nnot paired.", file=sys.stderr)
            return 1
        print(f'Paired: the server knows this computer as "{name}". The token is kept in {c.home / "pairing.json"}.')
        return 0
    return c.run(card=a.card, quad=a.quad, logs=a.log, offline=a.offline)


if __name__ == "__main__":
    sys.exit(main())
