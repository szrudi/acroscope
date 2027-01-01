"""Preparing before the commit (#112): what ingest does to a file that needs neither the batch's session, a number nor
the rest of the batch can be done while the batch is still on its way, and ingest takes the result when the very
same file reaches it.

A log: its arms decoded, the pure-Python seconds to a minute of a log's ingest. They go into the cache's
prep/<device>/<batch>/<name>/arms/ (drop.prep), beside where a log's arms end up.

A clip: the minutes of a clip's ingest. It is looked at as ingest looks at one (ingest._look: its length, or the
rebuild of a recording that never finished, or that it cannot be read), and one that is kept is compressed and its
clock set right by the OSD's (ingest._encoded). The encode goes into prep/<device>/<batch>/<name>/ on the data's disk,
beside the staging and one rename from videos/; the OSD's reading is in the cache, filed under where the encode was
made. The work is done on a link of the preparation's own to the staged file: the commit and ingest move the other
name, and the bytes stay where they are read. (That link is why what a preparation cut short left is cleared before
ingest looks at a batch, `settle`: the inbox takes no file with two names.)

prep.json says which file a preparation is of: its stamp (drop.file_stamp: which file, how long, when last
written), and how it was made (`_made`; a clip's also the OSD layouts its clock was read with). At the commit
nothing changes for it: the folder is named by the device and the batch, and the commit renames neither.

What was prepared is a cache and nothing else. Ingest decides everything it decided before; where it would decode a
log or look at and compress a clip it took, it first looks here (`adopt`, `take`), and takes what is there only for
the file with that stamp, staged under that name, made as it would make it now. Missing, of another file, made
otherwise, failed: ingest does the work as ever. No row is written here, nothing in the library is touched, and the
staged file is only read.

`prepare` runs in a child the server starts (the decoder would hold a request thread's GIL), one file a turn, after
the batches that are complete (server.jobs.prepare_staged). A child that does not end is stopped there, and `failed`
notes it as a preparation that failed is noted: neither is tried again. A batch put into the inbox by hand is left
out: only what a device stages is prepared.

The quota a device's staging is held against counts what it declares. What is decoded of a log is some four times
its size, on the cache's disk: none is prepared while that disk has less than PREP_MIN_FREE free. A clip's encode
and its rebuild are on the data's, each smaller than the clip: none is prepared unless the clip's own size is spare
there beyond what the staging keeps free and what is still to come (`room`, `NoRoom`). A file held back for room is
not one that failed: it is prepared when there is room again.
"""
import errno
import json
import os
import secrets
import shutil
import tempfile
from pathlib import Path

from . import clock, drop, encode, intake
from .. import ingest
from ..config import PREP_CLIPS, PREP_MIN_FREE
from ..sources import blackbox, osd


VERSION = 1          # of prep.json, and of how a clip is looked at, compressed and clocked where that is not one of
                     # `_made`'s numbers: what was prepared under another is not taken
HELD_BACK = 75       # the exit of a `prepare` child that was held back for room (sysexits' "try again later")
HELD_BACK_TWICE = 76  # and of one held back with its recording rebuilt and no room for the encode beside it (NoRoomTwice)


class NoRoom(Exception):
    """The file's disk is short of the room its preparation needs, or filled under the work: nothing was prepared,
    and that says nothing of the file."""


class NoRoomTwice(NoRoom):
    """A recording that never finished was rebuilt, and there is no room for its encode beside the rebuild: this
    clip needs twice its size, which only the look could find out."""


def room(name: str, size: int) -> bool:
    """Whether there is room to prepare a staged file of `size` bytes: on the cache's disk what is kept free of
    what is prepared, for a log; on the data's the clip's own size to spare (drop.spare), for a clip. A clip's
    encode is no larger than the clip, and neither is the rebuild of a recording that never finished, which is on
    the disk beside its encode: for that one the preparation asks again once it is rebuilt."""
    if not drop.is_log(name):
        return drop.spare() >= size
    d = drop.CACHE_DIR
    while not d.exists() and d != d.parent:
        d = d.parent
    return shutil.disk_usage(d).free >= PREP_MIN_FREE


def _made(stamp: list, name: str) -> dict:
    """What every record says of how it was made: of which file, under which version, and with what its result
    comes out of besides: the decoder's version for a log; for a clip the numbers of the cut, the encode and the
    clock."""
    if drop.is_log(name):
        return {"v": VERSION, "index": blackbox.INDEX_VERSION, "stamp": stamp}
    return {"v": VERSION, "stamp": stamp,
            "how": [encode.RATE, encode.THRESHOLD, encode.CHANGE, encode.MIN_GAP, encode.PAD, *encode.H264_ARGS, clock.CLOCK_TOL, clock.CLOCK_EVEN]}


def _record(folder: Path) -> dict | None:
    """A prepared file's prep.json; None when there is none that can be read."""
    try:
        rec = json.loads((folder / drop.RECORD).read_text())
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def waiting() -> list[dict]:
    """The whole staged files nothing is prepared for, the lowest batch id first and its logs before its clips
    (drop.whole_files). One whose preparation failed is not among them: its record says so, of that very file. A
    record made otherwise than one would be made now is none. No clip waits while clips are left out (PREP_CLIPS)."""
    def done(f: dict) -> bool:
        rec = _record(drop.prep(f["device"], f["batch"], f["name"])) or {}
        return all(rec.get(k) == v for k, v in _made(f["stamp"], f["name"]).items())
    return [f for f in drop.whole_files() if (PREP_CLIPS or drop.is_log(f["name"])) and not done(f)]


def _clip(own: Path, name: str, work: Path, said) -> dict:
    """A clip's part of its record: what ingest would find of it and make of it. {broken}: it cannot be read;
    {length, repair}: what it is, and for one that is kept (ingest.SHORT_CLIP) its encode in `work` and what
    ingest._encoded says of it, with its size and the OSD layouts its clock was read with. The rebuild of a recording that never
    finished is not kept: its encode is, and a short one's is a second's work for ingest."""
    rebuilt = work / "repaired" / name                                  # as ingest names it: what the record says of a
                                                                        # rebuild that failed reads as ingest's note does
    try:
        seen = ingest._look(own, name, rebuilt)
        if "error" in seen:
            return {"broken": seen["error"]}
        if seen["length"] < ingest.SHORT_CLIP:
            return seen
        if seen["repair"] and not room(name, own.stat().st_size):       # the rebuild is on the disk now, and its encode
            raise NoRoomTwice(name)                                     # comes beside it: twice the clip in all
        clip = work / f"{secrets.token_hex(4)}.mp4"                     # a name of its own: its reading is filed under it
        read_with = []

        def clocking() -> None:
            """Asked as the clock's reading starts, minutes after the work began: the layouts as they are stored
            then are the ones it is read with and filed under, and the record's."""
            read_with.append(osd.stamp(fresh=True))
        made = ingest._encoded(rebuilt if seen["repair"] else own, clip, said, clocking=clocking)
        asked = read_with[0] if read_with else osd.stamp(fresh=True)   # an encode that never asked: the layouts as stored now
        return seen | {"clip": clip.name, "size": clip.stat().st_size, "osd": asked} | made   # its size: what `take` knows a whole encode by
    finally:
        shutil.rmtree(rebuilt.parent, ignore_errors=True)


def prepare(device: str, batch: str, name: str, progress=None) -> dict | None:
    """One staged file prepared ahead of its batch's commit: its record, or None when there is nothing to prepare
    (not here whole, no log or clip) or the file was taken back or sent again meanwhile. The record and what was
    made appear under the file's name together, in one rename, once the file was seen to be the one that was
    staged or handed in: a preparation cut short is none. NoRoom when its disk is short of room before the work
    starts, or fills under it: nothing is left then. `progress` hears what the work says of itself."""
    try:
        return _prepare(device, batch, name, progress)
    except OSError as e:
        if e.errno in (errno.ENOSPC, errno.EDQUOT):
            raise NoRoom(name) from e
        raise


def _prepare(device: str, batch: str, name: str, progress) -> dict | None:
    src, declared = drop.staged_file(device, batch, name)
    folder = drop.prep(device, batch, name)
    log = drop.is_log(name)
    try:
        stamp = drop.file_stamp(src)
    except OSError:
        return None
    if not (log or (PREP_CLIPS and intake.CLIP_RE.match(name))) or stamp is None or stamp[1] != declared:
        return None
    if not room(name, stamp[1]):
        raise NoRoom(name)
    # this run's own, so no two ever write the same files; beside where it ends up (one rename away, on one disk) and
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
        rec = _made(stamp, name) | {"name": name}
        own = work / f"source{src.suffix.lower()}"                      # a clip's bytes under a name nothing else moves
        try:
            if log:
                blackbox.decode_into(src, work / "arms", progress)
            else:
                os.link(src, own)
                if drop.file_stamp(own) != stamp:                      # another file came under the name before the link
                    return None
                rec |= _clip(own, name, work, progress or (lambda m: None))
        except Exception as e:  # noqa: BLE001  (not a file this can prepare, or not now: ingest will say what it finds)
            if isinstance(e, NoRoom) or (isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT)):
                raise                       # the disk is short, or filled under it: nothing of the file's, nothing noted
            if not log and not room(name, stamp[1]):
                raise NoRoom(name) from e   # ffmpeg says a full disk by its exit: a failure met while the disk is
                                            # short of the clip's room is taken for the disk's
            rec["error"] = f"{type(e).__name__}: {e}".replace(str(src), name).replace(str(own), name)[:200]
        finally:
            own.unlink(missing_ok=True)
        if not _still(device, batch, name, stamp, moved=not log):       # taken back or sent again: what was read is nobody's
            return None
        if "error" in rec:
            for left in drop._listed(work):                             # whatever of it is still there
                shutil.rmtree(left, ignore_errors=True) if left.is_dir() else left.unlink(missing_ok=True)
        (work / drop.RECORD).write_text(json.dumps(rec))
        shutil.rmtree(folder, ignore_errors=True)
        os.rename(work, folder)
        if rec.get("clip") and not rec.get("timescale"):
            try:
                osd.carry_reading(work / rec["clip"], folder / rec["clip"])  # read where it was made, filed where it is now
            except Exception:  # noqa: BLE001  (it saves automatch a reading: the preparation is done and stands without it)
                pass
        return rec
    finally:
        shutil.rmtree(work, ignore_errors=True)
        drop._prune(folder.parent)


def _still(device: str, batch: str, name: str, stamp: list, moved: bool) -> bool:
    """Whether the file a preparation read is still the one staged under its name or, with `moved` (a clip's: it
    was read through a link of its own, wherever the file went), the one its commit put in the inbox."""
    places = [drop.staged_file(device, batch, name)[0]] + ([ingest.INBOX_DIR / batch / name] if moved else [])
    for f in places:
        try:
            if drop.file_stamp(f) == stamp:
                return True
        except OSError:
            pass
    return False


def failed(device: str, batch: str, name: str, stamp: list, error: str) -> None:
    """The server's own note that preparing a staged file did not end (its child took too long, or was killed):
    the record a failed preparation leaves, so that the file is not tried again, by this server or the next. What
    the child left of its work goes, and with it its link to the file. Nothing is noted of a file that is not
    that one any more.

    A preparation that was done by then stands: the child's last step comes after the record and what was made are
    in place, and one stopped or gone wrong there has done the work."""
    rec = _record(drop.prep(device, batch, name)) or {}
    done = "error" not in rec and all(rec.get(k) == v for k, v in _made(stamp, name).items())
    drop.unprepare(device, batch, name, made=not done)
    if done:
        return
    try:
        if drop.file_stamp(drop.staged_file(device, batch, name)[0]) != stamp:
            return
        folder = drop.prep(device, batch, name)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / drop.RECORD).write_text(json.dumps(_made(stamp, name) | {"name": name, "error": error[:200]}))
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


def take(device: str, batch: str, name: str, taken: Path, out: Path) -> dict | None:
    """Ingest took the batch's clip `name` to `taken`. When that very file was prepared, as it would be prepared
    now: what ingest would have found of it, {length, repair}; and for a clip that is kept its encode, moved into
    `out` (`clip`: where it is now; `read`: where it was when its clock was read, which is what its reading is
    filed under) with what ingest._encoded said of it. None, and nothing moved, otherwise: ingest then looks and
    compresses itself.

    That a clip cannot be read is never taken from here: ffprobe says so too when the server is short of memory
    or of file handles, and from a cache that word would stand for days. Ingest's own look is milliseconds.

    With the clips switched off (PREP_CLIPS) none is taken, one prepared before that neither.

    Whether a clip is short is ingest's to say as it runs (ingest.SHORT_CLIP), and of a clip that is, nothing is
    taken from here either: that word sends a clip into the trash, and a look whose read of the index failed can
    say it of a good one. Ingest looks itself, and twice (ingest._sure). One that is kept and has no encode here
    (prepared when it counted as short) is not taken either."""
    folder = drop.prep(device, batch, name)
    rec = _record(folder)
    if not PREP_CLIPS or not rec or "error" in rec or any(rec.get(k) != v for k, v in _made(drop.file_stamp(taken), name).items()):
        return None
    if "broken" in rec:
        return None
    seen = {"length": float(rec["length"]), "repair": None if rec["repair"] is None else str(rec["repair"])}
    if seen["length"] < ingest.SHORT_CLIP:
        return None
    if not rec.get("clip"):                                             # kept by now, prepared when it counted as short
        return None
    made = folder / intake.plain_name(str(rec["clip"]))
    if rec.get("osd") != osd.stamp(fresh=True) or made.is_symlink() or not made.is_file():
        return None
    if made.stat().st_size != rec.get("size"):                          # not all of it reached the disk (the host went down
        return None                                                     # between the record and the encode's last bytes)
    if rec["codec"] is not None and not isinstance(rec["codec"], str):  # it goes into the clip's row as it stands
        return None
    seen |= {"kept": [[float(a), float(b)] for a, b in rec["kept"]], "codec": rec["codec"], "verified": bool(rec["verified"]),
             "encoded": float(rec["encoded"]), "duration": float(rec["duration"]),
             "timescale": None if rec["timescale"] is None else float(rec["timescale"])}
    out.mkdir(parents=True, exist_ok=True)
    os.rename(made, out / made.name)
    return seen | {"clip": out / made.name, "read": made}


def settle(device: str, batch: str) -> None:
    """What preparations of a batch's files that were cut short left, gone, before ingest looks at the batch (no
    preparation of it runs then: the server ingests and prepares in one loop). One left a second name for a clip,
    and ingest takes no file that has two."""
    drop.settle(device, batch)


def clear(device: str, batch: str) -> None:
    """Everything prepared for a batch, gone: ingest is past the point where it could use it."""
    drop.unprepare(device, batch)
