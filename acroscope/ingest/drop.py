"""The drop (#75): a paired device hands a batch in over HTTP, file by file, and the inbox gets it whole.

A phone has no rsync. Its app sends a batch's files one at a time, each resumable from where it stopped, and then
commits the batch with its manifest. Until the commit the files are staged under drop/<device>/<batch>/files/:
outside inbox/ and out of the push user's reach, so nothing half-arrived is ever in the inbox. The commit checks
every file against the manifest, writes the .done marker and renames the folder to inbox/<batch>/: what the laptop's
push leaves there, appearing in one step. Ingest and its rules for the inbox are untouched.

A device is trusted no further than the push user. It names the batch and the files, so a batch id has the shape of
the laptop's (a time and a suffix: ids sort in the order the batches were made) and a file is one ingest would take
(a clip, a log, the sidecar) under a plain name. It declares each file's length before sending it; the declared
lengths of everything staged are held against a quota and against the room left on the disk, so a device cannot fill
the data dir. It reaches only its own staging: every path here starts at drop/<device>/. And a batch id is used once:
a device deletes its own copy when the server reports that id done, so a second batch under an id the inbox or the
database already has is refused.

One process stages (the server); `expire` also runs from housekeeping, on batches nothing has touched for days.

A staged file that is here whole can be prepared before its batch is committed (#112, `prepare`): `whole_files` says
which, each with its stamp (`file_stamp`: which file on disk it is), and what is prepared sits under
prep/<device>/<batch>/<name>/ (`prep`: a log's in the cache, a clip's on the data's disk beside the staging), where it
goes when its file, its batch or its device goes here. A clip's is held against the room on that disk too (`spare`).

What is staged shows in the inbox's list while it is on its way (`staged`, #112), to whoever looks at the inbox. No
staged batch is listed to a device: it hears of the batches it handed in, and of the staging only the total held
against the quota (`usage`).

One thing a device hears of a batch that is not its own (`known`, #135): of the clips it asks about by their
fingerprint (`fingerprints`), which the server has and which are on their way to it. Working a fingerprint out
takes the clip's size and its two ends, and the answer names no batch, device or file. The
devices are one pilot's: two of them reading the same card must not send a clip twice, nor keep on the card one the
other sent.
"""
import errno
import json
import os
import re
import shutil
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import fingerprints, intake
from .. import ingest
from ..store import db as dbmod, sessions
from ..config import CACHE_DIR, DATA_DIR, DROP_DIR, DROP_MIN_FREE, DROP_QUOTA


BATCH_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[a-z0-9]{1,16}")
DEVICE_RE = re.compile(r"d[0-9a-f]{10}")
MAX_FILE = 4 << 30         # bytes in one file: the largest a FAT32 card holds, so the longest clip a DVR writes
MAX_FILES = 500            # files in one batch
MAX_BATCHES = 20           # batches one device has staged at a time
STALE_DAYS = 7             # a staged batch nothing was added to for this long is dropped
TAKEOVER = 5               # seconds a piece waits for the sender before it to let go of the file
IN_FLIGHT = 60             # seconds: a file short of its length that was written to within this is taken as arriving
SIDECAR_MAX = 1 << 16      # bytes of a staged sidecar read for the session it plans (one is a few hundred)
NAME_MAX = 255             # bytes: the longest name a folder can have
CHUNK = 1 << 20


class Refused(ValueError):
    """A request the drop does not take, for a reason the device can act on."""


class Conflict(Refused):
    """It does not fit what is here: a piece at the wrong offset, a batch id that is taken."""


class TooLarge(Refused):
    """More bytes than a file may have, or than were declared."""


class Full(Refused):
    """No room: the quota, the disk, or the count of files and batches."""


class Busy(Refused):
    """Another request is writing that file right now."""


_meta = threading.Lock()         # held for every look at and change to what is declared
_busy: dict[Path, object] = {}   # the staged files a piece is arriving on, each with the way to stop its sender (or None)
_prints: dict[Path, tuple] = {}   # the staged clips read for their fingerprint: file -> ((size, when written), fingerprint)


# ---- names -------------------------------------------------------------------------------------------------------

def batch_ok(batch) -> str:
    if not isinstance(batch, str) or not BATCH_RE.fullmatch(batch):
        raise ValueError(f"{batch!r}: a batch is named YYYYmmdd-HHMMSS-<suffix>, the suffix of lower-case letters and digits")
    return batch


def name_ok(name) -> str:
    """A file a batch may hold: what ingest takes (a clip, a log, the sidecar), under a plain name. One a file system
    can hold (200 bytes, as it counts them; half a surrogate pair, which JSON can spell, is no text at all) and no
    command takes for an option."""
    if not isinstance(name, str) or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError(f"{name!r}: not a plain file name")
    try:
        long = len(name.encode()) > 200
    except UnicodeEncodeError:
        long = True
    if long or name.startswith("-"):
        raise ValueError(f"{name!r}: not a plain file name")
    intake.plain_name(name)
    if name.startswith(".") or not (name == "import.json" or intake.CLIP_RE.match(name) or name.lower().endswith(".bbl")):
        raise ValueError(f"{name!r}: a batch holds clips (VID*.mov), logs (*.bbl) and import.json")
    return name


def device_ok(device) -> str:
    if not isinstance(device, str) or not DEVICE_RE.fullmatch(device):
        raise ValueError(f"{device!r}: not a device")
    return device


def _stage(device, batch) -> Path:
    return DROP_DIR / device_ok(device) / batch_ok(batch)


def _whole(n) -> bool:
    return isinstance(n, int) and not isinstance(n, bool) and n >= 0


# ---- what is staged ----------------------------------------------------------------------------------------------

def _lengths(d: Path) -> dict:
    """{file name: declared length} of a staged batch. A list that is not there or cannot be read (cut short by a
    crash) declares nothing: its files are sent again, and no other batch is held up by it."""
    try:
        lengths = json.loads((d / "lengths.json").read_text())
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return {}
    return lengths if isinstance(lengths, dict) and all(_whole(n) and n <= MAX_FILE for n in lengths.values()) else {}


def _save_lengths(d: Path, lengths: dict) -> None:
    tmp = d / "lengths.json.new"
    tmp.write_text(json.dumps(lengths))
    os.replace(tmp, d / "lengths.json")


def _all_staged() -> dict[Path, dict]:
    """{staging dir: its declared lengths}, every batch of every device."""
    if not DROP_DIR.is_dir():
        return {}
    staged = {}
    for dev in sorted(DROP_DIR.iterdir()):
        try:
            staged.update((d, _lengths(d)) for d in sorted(dev.iterdir()) if d.is_dir())
        except (FileNotFoundError, NotADirectoryError):     # a device's folder that went with its last batch while this looked
            pass
    return staged


def _arrived(d: Path, name: str) -> int:
    try:
        return os.lstat(d / "files" / name).st_size
    except FileNotFoundError:
        return 0


def file_stamp(f: Path) -> list[int] | None:
    """What tells a file's bytes from any other's without reading them: which file it is, how long, when last
    written. A staged file that is whole cannot change (a piece past its end is refused): it can only be taken back
    and declared again, and that is another file. A rename keeps all three, and so does a link: the commit, ingest's
    move to its own side and the name a log is given in blackbox/ leave a file what it was. None for what is no plain
    file.

    It rests on the file system: a file sent again is told apart when its inode is another one or its time of
    writing differs. A freed inode is handed straight back as a rule (ext4 does), so there the time of writing
    tells; a file system that keeps its times to the second as well could give two files of one length the same
    three."""
    st = os.lstat(f)
    return [st.st_ino, st.st_size, st.st_mtime_ns] if stat.S_ISREG(st.st_mode) else None


def is_log(name: str) -> bool:
    return name.lower().endswith(".bbl")


def whole_files() -> list[dict]:
    """The staged logs and clips that are here whole, with no piece arriving on them: what can be prepared before the
    commit. [{device, batch, name, stamp}], the lowest batch id first (its device's word for when the batch began),
    and of a batch its logs first: they are seconds of work, and every clip's match waits for them."""
    out = []
    with _meta:
        for d, lengths in _all_staged().items():
            for name, n in lengths.items():
                f = d / "files" / name
                if not (is_log(name) or intake.CLIP_RE.match(name)) or f in _busy:
                    continue
                try:
                    stamp = file_stamp(f)
                except OSError:
                    continue
                if stamp and stamp[1] == n:
                    out.append({"device": d.parent.name, "batch": d.name, "name": name, "stamp": stamp})
    return sorted(out, key=lambda f: (f["batch"], f["device"], not is_log(f["name"]), f["name"]))


def staged_file(device: str, batch: str, name: str) -> tuple[Path, int | None]:
    """Where a staged file is, and the length it was declared with (None: not declared)."""
    d, name = _stage(device, batch), name_ok(name)
    return d / "files" / name, _lengths(d).get(name)


RECORD = "prep.json"        # what a preparation says of itself, in its folder (ingest.prepare writes and reads it)


def _roots() -> tuple[Path, Path]:
    """The two places what is prepared is kept in, each on the disk where it ends up, one rename away: the cache
    for a log's arms, the data's disk (beside the staging) for a clip's encode."""
    return CACHE_DIR / "prep", DROP_DIR.with_name("prep")


def prep(device: str, batch: str, name: str) -> Path:
    """Where what is prepared for one file of a staged batch is kept. By the device too: two devices may stage a
    batch under one id."""
    return _roots()[not is_log(name_ok(name))] / device_ok(device) / batch_ok(batch) / name


def _preps(device: str, batch: str) -> list[Path]:
    """A staged batch's folders of what is prepared, one in each place."""
    return [root / device_ok(device) / batch_ok(batch) for root in _roots()]


def unprepare(device: str, batch: str, name: str | None = None, made: bool = True) -> None:
    """What was prepared for a batch, or for one file of it, gone; the folders above it with their last. With the
    file's goes what a preparation of it that was cut short left beside it (prepare's work folders, named after
    the file); without `made`, only that goes and what was made stays."""
    if name is None:
        for d in _preps(device, batch):
            shutil.rmtree(d, ignore_errors=True)
            _prune(d.parent)
        return
    d = prep(device, batch, name)
    if made:
        shutil.rmtree(d, ignore_errors=True)
    work = re.compile(re.escape(f".{name}.") + "[a-z0-9_]{8}")           # tempfile's own eight after the name
    for left in _listed(d.parent):
        if work.fullmatch(left.name):
            shutil.rmtree(left, ignore_errors=True)
    _prune(d.parent)


def settle(device: str | None = None, batch: str | None = None) -> None:
    """What preparations that were cut short left (their work folders: the names with a dot before them, which no
    staged file has), gone: a batch's, or everyone's when none is named. For when no preparation is running: a
    server that starts, ingest before it looks at a batch. A clip's work folder holds a second name for the staged
    file, and the inbox takes no file that has two.

    As the daily sweep: only prep/<device>/<batch>/ by the names a device and a batch have, and only real folders
    are gone into. A link is never followed."""
    batches = _preps(device, batch) if batch else [b for root in _roots() for dev in _named(root, DEVICE_RE) for b in _named(dev, BATCH_RE)]
    for b in batches:
        if b.is_symlink() or b.parent.is_symlink():
            continue
        for left in _listed(b):
            if left.name.startswith(".") and not left.is_symlink():
                shutil.rmtree(left, ignore_errors=True)
        _prune(b)


def _named(d: Path, names: re.Pattern) -> list[Path]:
    """The real folders in `d` by such a name: never a link, never one named otherwise."""
    return [p for p in _listed(d) if names.fullmatch(p.name) and not p.is_symlink() and p.is_dir()]


def _give_back(short: int, wanted: str) -> int:
    """Prepared clips' encodes given back for `short` bytes of room on the data's disk (for `wanted`, the file that
    was declared): the room that made, by the sizes of the files as they went (a disk may take its time to say it
    is free again, and one that could not be removed, or that ingest took meanwhile, made none). As many as it
    takes and no more, the highest batch id first and in a batch the last name. None when all of them together
    would not make the room.

    Only out of a finished preparation, a real folder under prep/<device>/<batch>/ named as a file is: a work
    folder may have a child writing in it, and a link is never followed. The record stays. It says the file was
    prepared, so no server prepares it again only to give it back again; ingest finds no encode and compresses
    the clip. A record alone (a clip that is short, a preparation that failed) gives no room and is left."""
    def encodes(d: Path) -> list[Path]:
        return [f for f in _listed(d) if f.name != RECORD and not f.is_symlink() and f.is_file()]

    def size(f: Path) -> int:
        try:
            return f.lstat().st_size
        except OSError:
            return 0
    held = [(b.name, d.name, d) for dev in _named(_roots()[1], DEVICE_RE) for b in _named(dev, BATCH_RE)
            for d in _listed(b) if not d.name.startswith(".") and not d.is_symlink() and d.is_dir()]
    if sum(size(f) for *_, d in held for f in encodes(d)) < short:
        return 0
    made = 0
    for batch, name, d in sorted(held, key=lambda h: h[:2], reverse=True):
        if made >= short:
            break
        went = 0
        for f in encodes(d):
            try:
                n = f.lstat().st_size
                f.unlink()
            except OSError:
                continue
            went += n
        if went:
            made += went
            print(f"prepare {batch}/{name}: its encode given back, the drop needed room for {wanted}", flush=True)
    return made


def _listed(d: Path) -> list[Path]:
    """What a folder holds; nothing when it is no folder, or went while this looked."""
    try:
        return sorted(d.iterdir())
    except OSError:
        return []


def _prune(d: Path) -> None:
    """The prep folders from `d` up that hold nothing any more."""
    while d not in (CACHE_DIR, DROP_DIR.parent):
        try:
            d.rmdir()
        except OSError:
            return
        d = d.parent


def _free() -> int:
    return shutil.disk_usage(DROP_DIR).free


def spare() -> int:
    """The room on the data's disk beyond what is kept free and what the declared files still to come will take:
    what a clip's preparation may use."""
    with _meta:
        staged = _all_staged()
        to_come = sum(sum(v.values()) for v in staged.values()) - sum(_arrived(d, n) for d, v in staged.items() for n in v)
        return _free() - to_come - DROP_MIN_FREE


def usage() -> dict:
    return {"quota": DROP_QUOTA, "staged": sum(sum(v.values()) for v in _all_staged().values()), "max_file": MAX_FILE}


def _last(d: Path) -> float:
    """When something last came for a staged batch: the newest change under its folder."""
    return max(p.stat().st_mtime for p in (d, *d.rglob("*")))


def _stamp(t: float) -> str:
    return datetime.fromtimestamp(int(t), timezone.utc).isoformat()


def _planned(d: Path, lengths: dict, here: dict) -> str | None:
    """The session ingest would file a staged batch under as it stands: its sidecar's, once that is here whole with no
    piece arriving on it; its day and its place when it says a place (the key is the store's to choose at the
    commit). The device may still send another (the app sends it anew before the commit). A sidecar
    that cannot be read plans nothing, nor does one naming a session longer than a folder's name can be (no clip
    could be filed under it): ingest says what is wrong with it, at the commit."""
    f = d / "files" / "import.json"
    n = lengths.get("import.json")
    if not n or n > SIDECAR_MAX or here["import.json"][0] != n or f in _busy:      # none, or an empty one: its file may not even be there
        return None
    try:
        planned = ingest.planned_label(d / "files", intake.sidecar(d / "files"))
    except (ValueError, OSError, RecursionError):
        return None
    return planned if len(planned.encode()) <= NAME_MAX else None


def staged(now: float | None = None) -> list[dict]:
    """Every staged batch as the inbox shows one still on its way: whose it is, how many of its clips and logs are
    declared and how many of those are whole, the bytes here of the bytes declared, the file arriving now, the
    session its sidecar plans, how long nothing came and when the batch is dropped if nothing does.

    The file arriving is the one a piece is on. With a piece on none (between two pieces; or seen from beside the
    server, as the CLI's `inbox` sees it, where the pieces do not show) it is the file short of its length that was
    written to last, within IN_FLIGHT seconds. The sidecar is no file of the counts.

    A staging with no files/ folder is what a commit cut short after its move left behind: no batch on its way.

    Read under the lock every change to the staging holds; nothing here is for a device to hear."""
    now = time.time() if now is None else now
    out = []
    with _meta:
        for d, lengths in _all_staged().items():
            if not (d / "files").is_dir():
                continue
            here = {}                                   # name -> (bytes here, when it was last written to)
            try:
                last = _last(d)
                for name in lengths:
                    try:
                        st = os.lstat(d / "files" / name)
                        here[name] = (st.st_size, st.st_mtime)
                    except FileNotFoundError:
                        here[name] = (0, 0.0)
            except OSError:                             # gone while this looked (a process beside the server holds no lock)
                continue
            files = [n for n in lengths if n != "import.json"]
            short = [n for n in files if here[n][0] < lengths[n]]
            arriving = [n for n in short if d / "files" / n in _busy] \
                or sorted((n for n in short if here[n][0] and now - here[n][1] < IN_FLIGHT), key=lambda n: here[n][1])[-1:]
            out.append({
                "id": d.name, "device": d.parent.name, "status": "uploading",
                "files": len(files), "complete": sum(1 for n in files if here[n][0] == lengths[n]),
                "clips": sum(1 for n in files if intake.CLIP_RE.match(n)), "logs": sum(1 for n in files if n.lower().endswith(".bbl")),
                "bytes": sum(here[n][0] for n in files), "declared": sum(lengths[n] for n in files),
                "current": {"name": arriving[0], "bytes": here[arriving[0]][0], "declared": lengths[arriving[0]]} if arriving else None,
                "planned": _planned(d, lengths, here),
                "last": _stamp(last), "expires": _stamp(last + STALE_DAYS * 86400), "quiet": max(0, int(now - last))})
    if out:                                             # by the name it was paired under; one no device row knows, by its id alone
        names = {x["id"]: x["name"] for x in sessions.store().devices()}
        for b in out:
            b["device_name"] = names.get(b["device"])
    return out


def _taken(batch: str, device: str) -> bool:
    """A batch by that id was handed in: it is in the inbox, or the database knows it. Not so the device's own batch
    whose commit was cut short before the move: the database has it, the inbox never did, and its device may go on
    with it (the app sends the sidecar anew before every commit)."""
    if os.path.lexists(ingest.INBOX_DIR / batch):       # a link there too: followed or not, the name is not free
        return True
    row = sessions.store().batch(batch)
    return row is not None and not (row.get("device") == device and row["status"] == "pending")


# ---- a file ------------------------------------------------------------------------------------------------------

def create(device: str, batch: str, name: str, length: int) -> int:
    """Declare a file of `length` bytes in a device's batch; its bytes follow through append(). Returns how many are
    here already: declaring the same file again is the same upload, picked up where it stopped.

    When the disk is short of the room for it, the encodes of clips that were prepared ahead are given back first
    (_give_back): they are a head start, and the file is the day's flying. The declaration is enough for that, no
    byte of the file need have come, and taking the file back brings nothing back."""
    d, name = _stage(device, batch), name_ok(name)
    if not _whole(length):
        raise ValueError("a file's length is a whole number of bytes")
    if length > MAX_FILE:
        raise TooLarge(f"{name}: {length} bytes, and a file may have {MAX_FILE}")
    with _meta:
        staged = _all_staged()
        mine = staged.get(d, {})
        if _taken(batch, device):
            raise Conflict(f"{batch}: a batch by that id was already handed in")
        if name in mine:
            if mine[name] != length:
                raise Conflict(f"{name}: already declared with {mine[name]} bytes; take it back first to send another file")
            (d / "files").mkdir(parents=True, exist_ok=True)       # there again, should its bytes have gone from under the name
            os.close(os.open(d / "files" / name, os.O_WRONLY | os.O_CREAT, 0o644))
            return _arrived(d, name)
        if len(mine) >= MAX_FILES:
            raise Full(f"{batch}: a batch holds {MAX_FILES} files")
        if d not in staged and sum(1 for x in staged if x.parent == d.parent) >= MAX_BATCHES:
            raise Full(f"{MAX_BATCHES} batches are staged already: commit one or let it go first")
        declared = sum(sum(v.values()) for v in staged.values())
        if declared + length > DROP_QUOTA:
            raise Full(f"the drop is full: {declared} of {DROP_QUOTA} bytes are staged, {name} has {length}")
        DROP_DIR.mkdir(parents=True, exist_ok=True)
        to_come = declared - sum(_arrived(x, n) for x, v in staged.items() for n in v)
        short = DROP_MIN_FREE - (_free() - to_come - length)
        if short > 0 and _give_back(short, f"{batch}/{name}") < short:
            raise Full(f"no room on the server's disk for {name} ({length} bytes)")
        (d / "files").mkdir(parents=True, exist_ok=True)
        os.close(os.open(d / "files" / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644))
        _prints.pop(d / "files" / name, None)           # another file from here on, whatever was read under the name
        _save_lengths(d, {**mine, name: length})
    return 0


def offset(device: str, batch: str, name: str) -> tuple[int, int]:
    """(bytes here, bytes declared) of a staged file."""
    d, name = _stage(device, batch), name_ok(name)
    length = _lengths(d).get(name)
    if length is None:
        raise FileNotFoundError(f"{batch}/{name}: not declared")
    return _arrived(d, name), length


def append(device: str, batch: str, name: str, at: int, stream, n: int, stop=None) -> int:
    """`n` bytes from `stream` (a buffered reader: its read1 gives what has arrived) onto a staged file, which must
    end at `at`. Returns where it ends now: short of at + n when the stream ended early. What came is kept either
    way, also when the stream breaks or goes silent and raises.

    `stop` ends this piece from outside: called from another thread, it makes `stream` end. A piece that fits a file
    another one is still arriving on is its device come back (only that device reaches the file, and it knows where
    the file ends): the sender before it is stopped and this piece goes on from there, instead of waiting until a
    connection that died without a word is given up."""
    d, name = _stage(device, batch), name_ok(name)
    if not _whole(at) or not _whole(n):
        raise ValueError("an offset and a size are whole numbers of bytes")
    f = d / "files" / name
    patience = time.monotonic() + TAKEOVER
    while True:
        with _meta:
            length = _lengths(d).get(name)
            if length is None:
                raise FileNotFoundError(f"{batch}/{name}: not declared")
            here = _arrived(d, name)
            if at != here:
                raise Conflict(f"{name}: {here} bytes are here, not {at}")
            if at + n > length:
                raise TooLarge(f"{name}: {at + n} bytes are more than the {length} declared")
            if f not in _busy:
                _busy[f] = stop
                break
            before = _busy[f]
            if before is None or time.monotonic() >= patience:
                raise Busy(f"{name}: another upload is writing it")
            try:
                before()                                # under the lock: it still holds the file, so this is its sender
            except OSError:
                pass
        time.sleep(0.02)
    try:
        left = n
        with open(f, "r+b", buffering=0) as out:        # unbuffered: what arrived is in the file, and offset() says so
            out.seek(at)
            try:
                while left:
                    piece = stream.read1(min(CHUNK, left))
                    if not piece:
                        break
                    rest = memoryview(piece)
                    while rest:                         # a write straight to the file may take part of it and say so
                        took = out.write(rest)
                        if not took:
                            raise OSError(errno.ENOSPC, "the disk took nothing of a piece")
                        rest = rest[took:]
                    left -= len(piece)
            finally:
                os.fsync(out.fileno())
        return at + n - left
    finally:
        with _meta:
            _busy.pop(f, None)


def terminate(device: str, batch: str, name: str) -> None:
    """Take a staged file back: its bytes go, its name and its room are free again."""
    d, name = _stage(device, batch), name_ok(name)
    with _meta:
        lengths = _lengths(d)
        if name not in lengths:
            raise FileNotFoundError(f"{batch}/{name}: not declared")
        if d / "files" / name in _busy:
            raise Busy(f"{name}: an upload is writing it")
        (d / "files" / name).unlink(missing_ok=True)
        del lengths[name]
        if lengths:
            _save_lengths(d, lengths)
            unprepare(device, batch, name)
        else:
            _clear(d)
            unprepare(device, batch)


def _clear(d: Path) -> None:
    """A staged batch gone, and its device's folder with its last one."""
    shutil.rmtree(d, ignore_errors=True)
    try:
        d.parent.rmdir()
    except OSError:
        pass


# ---- the batch ---------------------------------------------------------------------------------------------------

def _manifest(man) -> dict:
    files = man.get("files") if isinstance(man, dict) else None
    if not isinstance(files, dict) or not files:
        raise ValueError('a commit carries the manifest: {"files": {name: bytes}}')
    for name, size in files.items():
        name_ok(name)
        if not _whole(size):
            raise ValueError(f"{name}: its size is a whole number of bytes")
    if all(name == "import.json" for name in files):
        raise ValueError("nothing to ingest: the manifest names no clip and no log")
    return files


# an absolute path in quotes (Python quotes one with an apostrophe in it with "), and its last part
_QUOTED = re.compile(r"""'/[^'\n]*/([^/'\n]*)'|""" + r'"/[^"\n]*/([^/"\n]*)"')
# the folders of one that stands bare, from where a word starts: after a space, a quote, a bracket or a separator
_FOLDERS = re.compile(r"""(?<![^\s'"(\[=,|:])(?:~?/)?(?:[^/\s'"|:,()\[\]]+/)+""")
_NO_FOLDERS = ("Input/output error", "I/O error")     # the system's own words with a / in them


def _public(b: dict) -> dict:
    """A batch as its device is told of it: not who handed it in, and what went wrong without where. Ingest keeps the
    system's own words for a failure and the inbox shows them whole; they name the folders the server keeps things
    in. Those come out, the file's own name stays, and it is kept short."""
    told = {k: v for k, v in b.items() if k not in ("device", "retried", "committed_at")}     # a failure a retry answered, when it was handed in: the inbox's
    if told.get("error"):
        said = _QUOTED.sub(lambda m: m[0][0] + (m[1] if m[1] is not None else m[2]) + m[0][0], str(told["error"]))
        for root in sorted({str(DATA_DIR), str(CACHE_DIR)}, key=len, reverse=True):     # by name: a space may be in one
            said = said.replace(root + "/", "").replace(root, "")
        said = _FOLDERS.sub(lambda m: m[0] if said.startswith(_NO_FOLDERS, m.start()) else "", said)
        told["error"] = said if len(said) <= 300 else said[:300] + "..."
    return told


def _status(batch: str) -> dict:
    """A batch handed in, as its device is told of it. Never what is staged: that is not a device's to hear, and
    listing it takes the lock a commit is holding when it asks."""
    return _public(next((b for b in ingest.list_inbox(staged=False) if b["id"] == batch), {"id": batch, "status": "pending"}))


def commit(device: str, batch: str, manifest: dict) -> dict:
    """Hand a staged batch to the inbox: every file the manifest names must be here whole, anything else staged is
    left out, .done gets the manifest and the folder moves to inbox/<batch>/ in one rename. Returns the batch as the
    inbox lists it. A commit of a batch this device already handed in gives that answer again (its reply may have
    been lost); one cut short between the database and the rename is finished by the next."""
    d = _stage(device, batch)
    files = d / "files"
    db = sessions.store()
    with _meta:
        row = db.batch(batch)
        if not files.is_dir():
            if row and row.get("device") == device:
                return _status(batch)
            raise FileNotFoundError(f"{batch}: nothing staged")
        want = _manifest(manifest)
        if any(f.parent == files for f in _busy):
            raise Busy(f"{batch}: a file is still arriving")
        lengths = _lengths(d)
        for name, size in want.items():
            if name not in lengths:
                raise ValueError(f"{name}: not uploaded")
            here = _arrived(d, name)
            if here != lengths[name]:
                raise ValueError(f"{name}: {here} of {lengths[name]} bytes are here")
            if size != here:
                raise ValueError(f"{name}: {here} bytes are here, the manifest says {size}")
        target = ingest.INBOX_DIR / batch
        if _taken(batch, device):
            raise Conflict(f"{batch}: a batch by that id was already handed in")
        # read before anything changes: a clip that cannot be read refuses the commit whole
        prints = {name: _read(batch, files / name) for name in want if intake.CLIP_RE.match(name)}
        _save_lengths(d, {name: lengths[name] for name in want})     # first: whatever fails next, nothing gone is still declared
        for f in files.iterdir():
            if f.name not in want:
                f.unlink()
        with open(files / ".done", "w") as f:
            f.write(json.dumps({"files": want}))
            f.flush()
            os.fsync(f.fileno())
        db.set_batch(batch, device=device, committed_at=ingest.now().isoformat())    # noted before the move; the commit that moves it writes last
        db.set_fingerprints(batch, prints)      # its clips' too: from the move on they are found there, not in the staging (known)
        ingest.INBOX_DIR.mkdir(parents=True, exist_ok=True)
        os.rename(files, target)         # onto a name that turned up meanwhile: a full folder or a link refuses, as it should
        for name in prints:
            _prints.pop(files / name, None)     # read here as staged files: they are none any more
        _clear(d)
    return _status(batch)


# ---- which clips the server has -----------------------------------------------------------------------------------

def _read(batch: str, f: Path) -> str:
    """A staged clip's fingerprint for its commit. A clip the server cannot read (its disk gives an error, the file
    is not its to read) is a refusal in the drop's own words, which a device shows its pilot: unsaid, it was a
    failure the device tries again in silence for as long as the batch is there. The system's words name the
    server's folders and go to the log."""
    try:
        return _print(f)
    except OSError as e:
        print(f"drop: {batch}/{f.name} cannot be read, its commit refused: {type(e).__name__}: {e}", flush=True)
        raise Refused(f"{f.name}: the server cannot read the copy it has of this clip, so the batch is not handed in. That is the server's "
                      "trouble, not the clip's, and your copy is untouched: the server's log says why") from None


def _print(f: Path) -> str:
    """A staged clip's fingerprint, read once for as long as the file stays as it is. Under the lock: create, the one
    way another file comes under a name, drops what was read of the one before."""
    st = os.lstat(f)
    key = (st.st_size, st.st_mtime_ns)
    if _prints.get(f, (None, None))[0] != key:
        _prints[f] = (key, fingerprints.of(f))
    return _prints[f][1]


def _staged_prints() -> set[str]:
    """The fingerprints of the clips staged whole, every device's. One short of its length has none yet (its last
    bytes are part of it), nor has one a piece is arriving on. Read under the lock every change to the staging
    holds, and what is no longer staged is forgotten: what was read of it here, and what a commit that never moved
    its batch noted of it (_forget_unmoved)."""
    out, here = set(), set()
    with _meta:
        for d, lengths in _all_staged().items():
            for name, length in lengths.items():
                f = d / "files" / name
                if not intake.CLIP_RE.match(name) or f in _busy:
                    continue
                try:
                    if os.lstat(f).st_size == length:
                        out.add(_print(f))
                        here.add(f)
                except OSError:                         # gone while this looked (dropped from beside the server), or not to be read
                    pass
        for f in set(_prints) - here:
            del _prints[f]
        try:
            _forget_unmoved()
        except Exception as e:  # noqa: BLE001  (a tidying: the question is answered without it, as the notes say)
            print(f"drop: what a commit noted of a batch it never moved stays for now: {type(e).__name__}: {e}", flush=True)
    return out


def _forget_unmoved() -> None:
    """What a commit noted of a batch it never moved (cut short between its note and the rename), forgotten. Such a
    batch is pending and not in the inbox, and its clips are found in the staging for as long as they are staged.
    Noted beside that, one taken back since, or gone with its batch or its device, would be arriving for good, and no
    device would send it. Under the lock a commit holds from its note to its move.

    The folder in the inbox is what tells such a batch from one that is waiting for ingest or that a run stopped on
    (its clips taken and not yet recorded: `forget_fingerprints` leaves only the recorded ones). So nothing is
    forgotten unless the folder is known to be gone: an inbox that is not there or cannot be looked at (the data's
    disk not mounted) says nothing. What is noted of a clip ingest recorded stays whatever the folder: a batch whose
    last write failed after its folder left the inbox reads like one that never moved."""
    db = sessions.store()
    for batch in db.noted_ahead():
        try:
            os.lstat(ingest.INBOX_DIR / batch)
        except FileNotFoundError:
            if ingest.INBOX_DIR.is_dir():
                db.forget_fingerprints(batch)
        except OSError:
            pass


def known(asked) -> dict:
    """Of the clips a device asks about by their fingerprints, the ones the server has (`have`: ingest is done with
    the batch that brought the clip, whatever became of the clip since) and the ones on their way to it
    (`arriving`: staged whole by any device, or in a batch ingest is not done with), each in the order asked. One in
    neither is not here: for its device to send.

    The staging is read before the database: a commit takes a clip out of the first and into the second, so a
    question that meets one finds the clip in one of them."""
    if not isinstance(asked, list) or not all(fingerprints.ok(f) for f in asked):
        raise ValueError('the question is {"fingerprints": [...]}, each one the 64 hex digits of a clip\'s fingerprint, in lower case')
    asked = list(dict.fromkeys(asked))
    staged = _staged_prints()
    noted = sessions.store().fingerprints(asked)
    return {"have": [f for f in asked if noted.get(f) == "have"],
            "arriving": [f for f in asked if noted.get(f) == "arriving" or (f in staged and f not in noted)]}


def batches_of(device: str) -> list[dict]:
    """The batches a device handed in, as the inbox lists them. Not the ones it has staged."""
    return [_public(b) for b in ingest.list_inbox(staged=False) if b.get("device") == device]


def retry(device: str, batch: str) -> dict:
    """A device's own failed batch back to pending, for ingest to try again."""
    db = sessions.store()
    row = db.batch(batch_ok(batch))
    if row is None or row.get("device") != device:
        raise FileNotFoundError(f"{batch}: no such batch")
    if row["status"] != "failed":
        raise Conflict(f"{batch} is {row['status']}: only a failed batch is tried again")
    db.retry_batch(batch)
    return _status(batch)


def labels(limit: int = 20) -> dict:
    """What a device offers for the next batch, `limit` of each at most: {events, tags}.
    - `events`: the names for where it was flown. The pilot's places, the ones flown at last first and the ones never
      flown at after them in the pilot's order; then what the sessions without a place are called after their date
      (never `unsorted`, never an id), a place's name not said twice.
    - `tags`: the sessions' tags, the latest session's first, each once."""
    listed = [p["name"] for p in sessions.store().places()]
    spelled = {p.casefold(): p for p in listed}                      # a place and a tag are known once, in any case
    places, tags, names = {}, {}, []
    for s in sorted(sessions.all_sessions(), key=lambda s: (s.get("date") or "", s["session"]), reverse=True):
        if s.get("place"):
            places.setdefault(s["place"].casefold(), spelled.get(s["place"].casefold(), s["place"]))
        for t in s.get("tags") or []:
            tags.setdefault(t.casefold(), t)
        m = re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-(.+)", s["session"])
        if m and not s.get("place") and m.group(1) != "unsorted" and not dbmod.id_keyed(s["session"]) and m.group(1) not in names:
            names.append(m.group(1))
    places = list({**places, **{k: p for k, p in spelled.items() if k not in places}}.values())
    said = {dbmod.slug(p).casefold() for p in places}
    events = places + [n for n in names if n.casefold() not in said]
    tags = list(tags.values())
    return {"events": events[:limit], "tags": tags[:limit]}


# ---- upkeep ------------------------------------------------------------------------------------------------------

def expire(days: float = STALE_DAYS, now: float | None = None, log=print) -> list[str]:
    """Drop the staged batches nothing was added to for `days`: an app uninstalled, a batch given up."""
    cutoff = (time.time() if now is None else now) - days * 86400
    gone = []
    for d in _all_staged():
        try:
            fresh = _last(d) >= cutoff
        except OSError:                        # committed or taken back while this looked: not stale
            continue
        if not fresh:
            _clear(d)
            gone.append(f"{d.parent.name}/{d.name}")
            log(f"staged batch dropped: {gone[-1]}")
    _sweep()
    return gone


def _sweep() -> None:
    """What was prepared for a batch that is neither staged nor in the inbox any more goes: one just dropped, one
    whose ingest failed before it got to its logs and that was removed since, one a crash left.

    Only prep/<device>/<batch>/ by the names a device and a batch have, and only real folders are gone into: a link
    is never followed (a listing of one is its target's), and what is named otherwise is not known to be this
    one's. A link or a file by a gone batch's name in a device's own folder goes itself."""
    for root in _roots():
        for dev in _listed(root):
            if not DEVICE_RE.fullmatch(dev.name) or dev.is_symlink() or not dev.is_dir():
                continue
            for b in _listed(dev):
                # the staging first: a commit moves a batch into the inbox before its staging goes
                if not BATCH_RE.fullmatch(b.name) or (DROP_DIR / dev.name / b.name).is_dir() or os.path.lexists(ingest.INBOX_DIR / b.name):
                    continue
                if b.is_dir() and not b.is_symlink():
                    shutil.rmtree(b, ignore_errors=True)
                else:
                    try:
                        b.unlink()
                    except OSError:
                        pass
            _prune(dev)


def forget(device: str) -> None:
    """Everything a device has staged, gone. Under the lock a commit holds, so not from under a batch on its way into
    the inbox; and the pieces arriving for the device are stopped first, as a piece come back stops the one before
    it. One that cannot be stopped is waited for as long as a takeover waits.

    That is so in the server. From another process (the CLI on the server's own host) the lock and the senders are
    not this one's: the token stops at once, the folder goes as it stands."""
    root = DROP_DIR / device_ok(device)
    patience = time.monotonic() + TAKEOVER
    while True:
        with _meta:
            arriving = [stop for f, stop in _busy.items() if root in f.parents]
            if not arriving or time.monotonic() >= patience:
                shutil.rmtree(root, ignore_errors=True)
                for kept in _roots():
                    shutil.rmtree(kept / device, ignore_errors=True)
                    _prune(kept)
                return
            for stop in arriving:
                try:
                    if stop is not None:
                        stop()
                except OSError:
                    pass
        time.sleep(0.02)


def revoke(device: str) -> bool:
    """A device's token stopped, and what it had staged gone with it. False when it was not paired (any more)."""
    revoked = sessions.store().revoke_device(device_ok(device))
    forget(device)
    return revoked
