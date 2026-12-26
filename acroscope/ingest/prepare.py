"""Preparing before the commit (#112): what ingest does to a file that needs neither the batch's session, a number nor
the rest of the batch can be done while the batch is still on its way, and ingest takes the result when the very
same file reaches it.

A log, so far: its arms decoded, the pure-Python seconds to a minute of a log's ingest. They go into the cache's
prep/<device>/<batch>/<name>/arms/ (drop.prep), beside where a log's arms end up, with prep.json saying which file
they are of: its fingerprint (drop.fingerprint: which file, how long, when last written). At the commit nothing
changes for it: the folder is named by the device and the batch, and the commit renames neither.

What was prepared is a cache and nothing else. Ingest decides everything it decided before; where it would decode a
log it took, it first looks here (`adopt`), and takes the arms only for the file with that fingerprint, filed under
the name it was staged under. Missing, of another file, of another version, failed: the log is decoded as ever. No
row is written here, nothing in the library is touched, and the staged file is only read.

`prepare` runs in a child the server starts (the decoder would hold a request thread's GIL), one file a turn, after
the batches that are complete (server.jobs.prepare_staged). A child that does not end is stopped there, and `failed`
notes it as a decode that failed is noted: neither is tried again. The laptop's push is left out: the inbox is the
push user's ground.

The quota a device's staging is held against is of the data's disk. What is decoded of a log is some four times its
size, on the cache's: nothing is prepared while that disk has less than PREP_MIN_FREE free (`room`).
"""
import json
import os
import shutil
import tempfile
from pathlib import Path

from . import drop
from ..config import PREP_MIN_FREE
from ..sources import blackbox


VERSION = 1          # of prep.json: what was prepared under another is not taken


def room() -> bool:
    """Whether the cache's disk has the room that is kept free of what is prepared."""
    d = drop.CACHE_DIR
    while not d.exists() and d != d.parent:
        d = d.parent
    return shutil.disk_usage(d).free >= PREP_MIN_FREE


def _made(fingerprint: list) -> dict:
    """What every record says of how it was made: under which versions, of which file."""
    return {"v": VERSION, "index": blackbox.INDEX_VERSION, "fingerprint": fingerprint}


def _record(folder: Path) -> dict | None:
    """A prepared file's prep.json; None when there is none that can be read."""
    try:
        rec = json.loads((folder / "prep.json").read_text())
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def waiting() -> list[dict]:
    """The whole staged logs nothing is prepared for, the oldest batch first (drop.whole_files). One whose
    preparation failed is not among them: its record says so, of that very file. A record made under another
    version is none."""
    def done(f: dict) -> bool:
        rec = _record(drop.prep(f["device"], f["batch"], f["name"])) or {}
        return all(rec.get(k) == v for k, v in _made(f["fingerprint"]).items())
    return [f for f in drop.whole_files() if not done(f)]


def prepare(device: str, batch: str, name: str, progress=None) -> dict | None:
    """One staged log decoded ahead of its batch's commit: its record, or None when there is nothing to prepare (not
    a log, not here whole) or the file was taken back or sent again meanwhile. The record and the arms appear under
    the file's name together, in one rename, once the file was seen unchanged: a preparation cut short is none."""
    src, declared = drop.staged_file(device, batch, name)
    folder = drop.prep(device, batch, name)
    try:
        fp = drop.fingerprint(src)
    except OSError:
        return None
    if not name.lower().endswith(".bbl") or fp is None or fp[1] != declared or not room():
        return None
    folder.parent.mkdir(parents=True, exist_ok=True)
    # this run's own, so no two ever write the same arms; beside where it ends up (one rename away, on one disk) and
    # named after its file, so what a run that was killed left can go with the file (drop.unprepare)
    work = Path(tempfile.mkdtemp(prefix=f".{name}.", dir=folder.parent))
    try:
        rec = _made(fp) | {"name": name}
        try:
            blackbox.decode_into(src, work / "arms", progress)
        except Exception as e:  # noqa: BLE001  (not a log the decoder reads: ingest will say what it finds)
            rec["error"] = f"{type(e).__name__}: {e}".replace(str(src), name)[:200]
        try:
            same = drop.fingerprint(src) == fp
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


def failed(device: str, batch: str, name: str, fingerprint: list, error: str) -> None:
    """The server's own note that preparing a staged file did not end (its child took too long, or was killed):
    the record a failed decode leaves, so that the file is not tried again, by this server or the next. What the
    child left of its work goes. Nothing is noted of a file that is not that one any more."""
    drop.unprepare(device, batch, name)
    try:
        if drop.fingerprint(drop.staged_file(device, batch, name)[0]) != fingerprint:
            return
        folder = drop.prep(device, batch, name)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "prep.json").write_text(json.dumps(_made(fingerprint) | {"name": name, "error": error[:200]}))
    except OSError:                                                     # the file or its batch went meanwhile
        drop.unprepare(device, batch, name)


def adopt(device: str, batch: str, name: str, dst: Path) -> bool:
    """Ingest took the batch's log `name` to `dst` in blackbox/. When arms were prepared of that very file, they
    become the cache's arms of the log and True is returned; otherwise nothing changes."""
    folder = drop.prep(device, batch, name)
    rec = _record(folder)
    if not rec or rec.get("v") != VERSION or "error" in rec:
        return False
    try:
        if drop.fingerprint(dst) != rec.get("fingerprint"):
            return False
    except OSError:
        return False
    return blackbox.adopt(folder / "arms", dst)


def clear(device: str, batch: str) -> None:
    """Everything prepared for a batch, gone: ingest is past the point where it could use it."""
    drop.unprepare(device, batch)
