"""Preparing before the commit (#112): what ingest does to a file that needs neither the batch's session, a number nor
the rest of the batch can be done while the batch is still on its way, and ingest takes the result when the very
same file reaches it.

A log, so far: its arms decoded, the pure-Python seconds to a minute of a log's ingest. They go into the cache's
prep/<device>/<batch>/<name>/arms/ (drop.prep), beside where a log's arms end up, with prep.json saying which file
they are of: its stamp (drop.file_stamp: which file, how long, when last written). At the commit nothing
changes for it: the folder is named by the device and the batch, and the commit renames neither.

What was prepared is a cache and nothing else. Ingest decides everything it decided before; where it would decode a
log it took, it first looks here (`adopt`), and takes the arms only for the file with that stamp, filed under
the name it was staged under. Missing, of another file, of another version, failed: the log is decoded as ever. No
row is written here, nothing in the library is touched, and the staged file is only read.

`prepare` runs in a child the server starts (the decoder would hold a request thread's GIL), one file a turn, after
the batches that are complete (server.jobs.prepare_staged). A child that does not end is stopped there, and `failed`
notes it as a decode that failed is noted: neither is tried again. The laptop's push is left out: the inbox is the
push user's ground.

The quota a device's staging is held against is of the data's disk. What is decoded of a log is some four times its
size, on the cache's: nothing is prepared while that disk has less than PREP_MIN_FREE free (`room`, `NoRoom`). A
file held back for that is not one that failed: it is prepared when there is room again.
"""
import errno
import json
import os
import shutil
import tempfile
from pathlib import Path

from . import drop
from ..config import PREP_MIN_FREE
from ..sources import blackbox


VERSION = 1          # of prep.json: what was prepared under another is not taken
HELD_BACK = 75       # the exit of a `prepare` child that was held back for room (sysexits' "try again later")


class NoRoom(Exception):
    """The cache's disk is short of the room kept free, or filled under the work: nothing was prepared, and that
    says nothing of the file."""


def room() -> bool:
    """Whether the cache's disk has the room that is kept free of what is prepared."""
    d = drop.CACHE_DIR
    while not d.exists() and d != d.parent:
        d = d.parent
    return shutil.disk_usage(d).free >= PREP_MIN_FREE


def _made(stamp: list) -> dict:
    """What every record says of how it was made: under which versions, of which file."""
    return {"v": VERSION, "index": blackbox.INDEX_VERSION, "stamp": stamp}


def _record(folder: Path) -> dict | None:
    """A prepared file's prep.json; None when there is none that can be read."""
    try:
        rec = json.loads((folder / "prep.json").read_text())
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def waiting() -> list[dict]:
    """The whole staged logs nothing is prepared for, the lowest batch id first (drop.whole_files). One whose
    preparation failed is not among them: its record says so, of that very file. A record made under another
    version is none."""
    def done(f: dict) -> bool:
        rec = _record(drop.prep(f["device"], f["batch"], f["name"])) or {}
        return all(rec.get(k) == v for k, v in _made(f["stamp"]).items())
    return [f for f in drop.whole_files() if not done(f)]


def prepare(device: str, batch: str, name: str, progress=None) -> dict | None:
    """One staged log decoded ahead of its batch's commit: its record, or None when there is nothing to prepare (not
    a log, not here whole) or the file was taken back or sent again meanwhile. The record and the arms appear under
    the file's name together, in one rename, once the file was seen unchanged: a preparation cut short is none.
    NoRoom when the cache's disk is short of room before it starts, or fills under the work: nothing is left then."""
    try:
        return _prepare(device, batch, name, progress)
    except OSError as e:
        if e.errno in (errno.ENOSPC, errno.EDQUOT):
            raise NoRoom(name) from e
        raise


def _prepare(device: str, batch: str, name: str, progress) -> dict | None:
    src, declared = drop.staged_file(device, batch, name)
    folder = drop.prep(device, batch, name)
    try:
        stamp = drop.file_stamp(src)
    except OSError:
        return None
    if not name.lower().endswith(".bbl") or stamp is None or stamp[1] != declared:
        return None
    if not room():
        raise NoRoom(name)
    # this run's own, so no two ever write the same arms; beside where it ends up (one rename away, on one disk) and
    # named after its file, so what a run that was killed left can go with the file (drop.unprepare)
    for again in (True, False):
        try:
            folder.parent.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix=f".{name}.", dir=folder.parent))
            break
        except FileNotFoundError:           # a folder above went as it was made or between the two (drop._prune, as
            if not again:                   # another file of the batch was taken back): made again, once
                raise
    try:
        rec = _made(stamp) | {"name": name}
        try:
            blackbox.decode_into(src, work / "arms", progress)
        except Exception as e:  # noqa: BLE001  (not a log the decoder reads: ingest will say what it finds)
            if isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT):
                raise                       # the disk filled under it: nothing of the file's, and nothing is noted
            rec["error"] = f"{type(e).__name__}: {e}".replace(str(src), name)[:200]
        try:
            same = drop.file_stamp(src) == stamp
        except OSError:
            same = False
        if not same:                                                    # taken back or sent again: what was read is nobody's
            return None
        if "error" in rec:
            shutil.rmtree(work / "arms", ignore_errors=True)
        (work / "prep.json").write_text(json.dumps(rec))
        shutil.rmtree(folder, ignore_errors=True)
        os.rename(work, folder)
        return rec
    finally:
        shutil.rmtree(work, ignore_errors=True)
        drop._prune(folder.parent)


def failed(device: str, batch: str, name: str, stamp: list, error: str) -> None:
    """The server's own note that preparing a staged file did not end (its child took too long, or was killed):
    the record a failed decode leaves, so that the file is not tried again, by this server or the next. What the
    child left of its work goes. Nothing is noted of a file that is not that one any more."""
    drop.unprepare(device, batch, name)
    try:
        if drop.file_stamp(drop.staged_file(device, batch, name)[0]) != stamp:
            return
        folder = drop.prep(device, batch, name)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "prep.json").write_text(json.dumps(_made(stamp) | {"name": name, "error": error[:200]}))
    except OSError:                                                     # the file or its batch went meanwhile
        drop.unprepare(device, batch, name)


def adopt(device: str, batch: str, name: str, dst: Path) -> bool:
    """Ingest took the batch's log `name` to `dst` in blackbox/. When arms were prepared of that very file, they
    become the cache's arms of the log and True is returned; otherwise nothing changes. An OSError when they are
    that file's and the cache cannot take them (blackbox.adopt): something to say, not a quiet no."""
    folder = drop.prep(device, batch, name)
    rec = _record(folder)
    if not rec or rec.get("v") != VERSION or "error" in rec:
        return False
    try:
        stamp = drop.file_stamp(dst)
    except OSError:
        return False
    if stamp is None or stamp != rec.get("stamp"):                      # no plain file has no stamp: never "the same"
        return False
    return blackbox.adopt(folder / "arms", dst)


def clear(device: str, batch: str) -> None:
    """Everything prepared for a batch, gone: ingest is past the point where it could use it."""
    drop.unprepare(device, batch)
