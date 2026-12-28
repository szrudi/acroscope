"""The Bin: what is in trash/, why, how long it stays, and bringing a clip back.

trash/<day>/<session>/ holds the clips deleted that day (the player's 🗑, `session <s> delete`; their originals in
originals/ beside them), under short/ the clips ingest found too short to keep (`SHORT_CLIP`), and under broken/ the
ones it could not read nor rebuild (what ffprobe said kept on the batch's note; nothing brings one back); housekeeping
empties a day's folder after TRASH_DAYS, its broken/ after BROKEN_DAYS (it can be the only copy left). A deleted clip comes back as it went: the database keeps its row, matches,
moments and shares while it is in the Bin (`bin` table), and the session it goes back to follows a rename or a
merge. A clip too short to keep comes back the way its batch would have brought it: compressed, numbered next in its
day, its original kept, the batch's clip from then on.

A session deleted whole (`session delete-session`, the picker's delete) is one entry with its clips under it: they
are in trash/<day>/<session>/ like any deleted clip, its own logs in blackbox/ there, what else its folders held in
rest/, and the Bin's row of it (`bin.whole`) keeps what is no clip's. It comes back whole, as it went or into the
session by its name that there is by then; a clip of it can come back alone, into a session there is.

A clip is asked back (`ask_back`: the configuration page, `acroscope bin restore`), and the server brings it in on
its own turn (`jobs.bring_back_asked`: `bin restore --now` in a child, one clip at a time), the turn that runs the
batches: a batch picks its numbers when it starts and records them as it goes, so a clip numbered beside it could
take one of them.

An item is named by an id made from its place in trash/: the CLI and the API never take a path.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path

from . import clock, encode
from .. import ingest
from ..sources import osd, video
from ..store import edits, sessions, upkeep
from ..config import BLACKBOX_DIR, CACHE_DIR, DATA_DIR, VIDEOS_DIR


class NoSession(ValueError):
    """The session a deleted clip goes back to is gone (and no rename or merge says where): name one."""


class PreviewFailed(Exception):
    """The copy a browser plays could not be made (the server's log says why)."""
    status = 500


class NothingToPlay(PreviewFailed):
    """A clip that cannot be read: there is no copy to make (asked for, not failed)."""
    status = 409


def _id(path: str) -> str:
    return hashlib.sha1(path.encode()).hexdigest()[:10]


def _files() -> list[tuple[Path, str]]:
    """(file, kind) for every clip in trash/<day>/<session>/ ("deleted"), in its short/ ("short") and in its broken/
    ("broken"). A link, to a file or a folder, is none of them, nor a name that is no text."""
    root = DATA_DIR / "trash"
    out = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if d.is_symlink() or not (d.is_dir() and sessions.day(d.name)):
            continue                                       # not one of the trash's days
        for s in sorted(p for p in d.iterdir() if p.is_dir()):
            for sub, kind in ((s, "deleted"), (s / "short", "short"), (s / "broken", "broken")):
                for f in sorted(sub.iterdir()) if sub.is_dir() and not sub.is_symlink() else []:
                    if f.is_file() and not f.is_symlink() and f.suffix.lower() in sessions.VIDEO_EXT and _text(f):
                        out.append((f, kind))
    return out


def _text(f: Path) -> bool:
    try:
        str(f).encode()
        return True
    except UnicodeEncodeError:                             # put there by hand, from a disk that spoke another charset
        return False


def items() -> list[dict]:
    """Every clip in the Bin, the newest first: {id, path, kind, file, size (bytes), name, session (where it comes
    back to), day, left (days before housekeeping empties it; 0 = its last), and for a deleted clip `matches` and `moments` (what
    comes back with it), for one too short to keep `batch` and `length`, for one that cannot be read `batch` and
    `why` (what ffprobe said); `asked` and `error` once asked back}. A session deleted whole is an entry too (kind
    "session": `clips`, `logs`, `matches` and `moments` are what comes back with it, `size` all the trash holds of
    it, `place` where it was flown, for a list to say beside a key that says nothing), right before its clips, each
    of which names it (`of`)."""
    db = sessions.store()
    rows = db.bin_rows()
    today = ingest.now().date()
    out = []
    for f, kind in _files():
        try:
            size = f.stat().st_size
        except FileNotFoundError:
            continue                                       # brought back, or emptied, since the listing
        rel = str(f.relative_to(DATA_DIR))
        day, session = f.relative_to(DATA_DIR / "trash").parts[:2]
        row = rows.get(rel) or {}
        it = {"id": _id(rel), "path": rel, "kind": kind, "file": f.name, "size": size, "day": day,
              "left": max(0, (upkeep.BROKEN_DAYS if kind == "broken" else upkeep.TRASH_DAYS) - (today - date.fromisoformat(day)).days)}
        if kind == "deleted":
            keep = row.get("clip") or {}
            it.update(name=keep.get("row", {}).get("name") or f.stem, session=row.get("session") or session,
                      matches=len(keep.get("matches", [])), moments=len(keep.get("moments", [])))
        else:
            note = db.short_note(rel) or {}
            batch = db.batch(note["batch"]) if note else None
            it.update(name=note.get("source") or f.name, batch=note.get("batch"),
                      session=row.get("session") or (batch or {}).get("session") or session)
            it.update({"why": note.get("error")} if kind == "broken" else {"length": note.get("length")})
        if row.get("asked_at"):
            it["asked"] = row["asked_at"]
        if row.get("error"):
            it["error"] = row["error"]
        out.append(it)
    under: dict[str, list[dict]] = {}
    here = {c["path"]: c for c in out if c["kind"] == "deleted"}
    for path, row in db.bin_sessions().items():
        doc, day = row["whole"], Path(path).parts[1]
        mine = sorted((here[p] for p in doc["clips"] if p in here), key=lambda c: c["name"])
        kept = [k for k in [(rows.get(c["path"]) or {}).get("clip") for c in mine] + doc["gone"] if k]
        held = [b["trash"] for b in doc["blackbox"] if b["trash"]] + doc["rest"] + [k["original"] for k in kept if k.get("original")]
        it = {"id": _id(path), "path": path, "kind": "session", "name": doc["row"]["name"], "place": doc["row"].get("place"),
              "session": row["session"], "day": day,
              "left": max(0, upkeep.TRASH_DAYS - (today - date.fromisoformat(day)).days), "clips": len(mine) + len(doc["gone"]),
              "logs": len(doc["blackbox"]), "size": sum(c["size"] for c in mine) + sum(_bytes(DATA_DIR / p) for p in held),
              **{k: sum(c[k] for c in mine) + sum(len(g[k]) for g in doc["gone"]) for k in ("matches", "moments")}}
        for c in mine:
            c["of"] = it["id"]
        if row.get("asked_at"):
            it["asked"] = row["asked_at"]
        if row.get("error"):
            it["error"] = row["error"]
        under[it["id"]] = mine
        out.append(it)
    top = sorted((it for it in out if "of" not in it), key=lambda it: (it["day"], it["path"]), reverse=True)
    return [x for it in top for x in (it, *under.get(it["id"], []))]


def _bytes(p: Path) -> int:
    """What a file, or a folder's files, take; nothing for what is not there."""
    try:
        return p.stat().st_size if p.is_file() else sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
    except OSError:
        return 0


def find(item: str) -> dict:
    hit = next((it for it in items() if it["id"] == item), None)
    if hit is None:
        raise FileNotFoundError(f"{item}: not in the bin (brought back, or emptied after its days)")
    return hit


def asked() -> list[dict]:
    """The clips asked back that the server's turn has not brought in yet (one that failed waits to be asked again)."""
    return [it for it in items() if it.get("asked") and not it.get("error")]


def ask_back(item: str, to: str | None = None) -> dict:
    """A clip asked back (into `to`, else where it goes): the server's turn brings it in. A deleted clip goes into a
    session there is (NoSession: name one); one too short to keep makes its session when there is none."""
    it = find(item)
    _readable(it)
    if to:
        _check(to)
    if it["kind"] == "deleted":                         # its session named on its row: a rename or merge before the turn moves it
        _there(to or it["session"], it)
    sessions.store().ask_back(it["path"], to or (it["session"] if it["kind"] == "deleted" else None))
    return {**find(item), "asked": True}


def bring_back(item: str, to: str | None = None, log=print) -> dict:
    """An item back where it goes (or into `to`), here and now: what the server's turn runs for a clip asked back.
    A failure is said on its row in the Bin's own words (the exception, with its detail, goes on to the log).
    {video, name, session, ...}"""
    it = find(item)
    _readable(it)
    try:
        if to:
            _check(to)
        return _session(it, to) if it["kind"] == "session" else _deleted(it, to) if it["kind"] == "deleted" else _short(it, to, log)
    except Exception as e:
        sessions.store().bin_failed(it["path"], _said(e), asked=it.get("asked"))      # asked again meanwhile: that asking stands
        raise


def _readable(it: dict) -> None:
    if it["kind"] == "broken":
        raise ValueError(f"{it['name']} cannot be read ({it.get('why') or 'ffprobe refused it'}): nothing to bring back")


def _said(e: Exception) -> str:
    """A failure as the Bin's row says it: its own words, or the system's without the server's paths."""
    if isinstance(e, subprocess.SubprocessError):
        cmd = getattr(e, "cmd", None)
        cmd = cmd if isinstance(cmd, str) else str((cmd or [""])[0])
        prog = Path((cmd.split() or ["a program"])[0]).name
        return f"{prog} {'took too long' if isinstance(e, subprocess.TimeoutExpired) else 'failed'} on it (the server's log has more)"
    if isinstance(e, OSError):
        return f"{type(e).__name__}: {e.strerror or 'a file could not be moved'}"
    said = str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"
    for d, as_ in ((CACHE_DIR, "cache/"), (DATA_DIR, "")):      # a place in the data dir by its own name, never the server's
        said = said.replace(f"{d}/", as_)
    return said


def _check(session: str) -> None:
    sessions._check_name(session)
    edits.check_session(session)


def _there(session: str, it: dict) -> None:
    db = sessions.store()
    if not (db.exists(session) or (VIDEOS_DIR / session).is_dir()):
        raise NoSession(f"{session}: no such session (merged or renamed away by hand?): name the one {it['name']} comes back into")


def _name(session: str, want: str | None) -> str:
    """`want` when its day has it free, else the next number of the session's day."""
    if want and _numbered(want) and want not in sessions.store().names_on(want[:10]):
        return want
    return ingest.next_numbers(session[:10], 1)[0]


def _numbered(name: str) -> bool:
    return len(name) == 14 and sessions.day(name[:10]) is not None and name[10] == "_" and name.isascii() and name[11:].isdigit()


def _session(it: dict, to: str | None) -> dict:
    """A session deleted whole back as `to`, else under the name its row says: its logs into blackbox/, its clips
    and their originals and what else its folders held into its folders, then the rows (`Db.unbin_session`). A clip
    of it brought back alone meanwhile is not its any more. Every move is checked before one is made: nothing is
    written over, and a failure on the way puts back what moved."""
    db = sessions.store()
    doc = db.bin_sessions()[it["path"]]["whole"]
    session = to or it["session"]
    rows, here = db.bin_rows(), {str(f.relative_to(DATA_DIR)) for f, kind in _files() if kind == "deleted"}
    clips = [{"path": p, "file": Path(p).name, "keep": (rows.get(p) or {}).get("clip") or {}} for p in doc["clips"] if p in here]
    clips += [{"path": None, "file": k["row"]["file"], "keep": k} for k in doc["gone"]]
    moves = [(DATA_DIR / b["trash"], BLACKBOX_DIR / b["file"], f"blackbox/ has a {b['file']} already")
             for b in doc["blackbox"] if b["trash"] and (DATA_DIR / b["trash"]).is_file()]
    for c in clips:
        if c["path"]:
            moves.append((DATA_DIR / c["path"], VIDEOS_DIR / session / c["file"], f"{session}: has a clip {c['file']} already"))
        was = DATA_DIR / c["keep"]["original"] if c["keep"].get("original") else None
        if was and was.is_file():
            c["original"] = ingest.ORIGINALS_DIR / session / was.name
            moves.append((was, c["original"], f"{session}: has an original {was.name} already"))
    for p in doc["rest"]:
        if (DATA_DIR / p).exists():
            root = VIDEOS_DIR if Path(p).parts[-2] == "videos" else ingest.ORIGINALS_DIR
            moves.append((DATA_DIR / p, root / session / Path(p).name, f"{session}: has a {Path(p).name} already"))
    for _, dst, said in moves:                             # a rename onto a file replaces it without a word
        if dst.exists():
            raise ValueError(said)
    # a name its day still has free stays the clip's; the others are numbered after the day's last and after those
    given, late = set(), []
    for c in clips:
        want = c["keep"].get("row", {}).get("name") or Path(c["file"]).stem
        if _numbered(want) and want not in db.names_on(want[:10]):
            c["name"] = want
            given.add(want)
        else:
            late.append(c)
    first = max([int(ingest.next_numbers(session[:10], 1)[0][-3:])] + [int(n[-3:]) + 1 for n in given if n[:10] == session[:10]])
    for i, c in enumerate(late):
        c["name"] = f"{session[:10]}_{first + i:03d}"
    made = [d for d in dict.fromkeys([VIDEOS_DIR / session, *(dst.parent for _, dst, _ in moves)]) if not d.exists()]
    undo = []
    try:
        for d in made:
            d.mkdir(parents=True, exist_ok=True)
        for src, dst, _ in moves:
            os.rename(src, dst)
            undo.append(lambda src=src, dst=dst: os.rename(dst, src))
        out = db.unbin_session(it["path"], session, [
            {"path": c["path"], "file": c["file"], "name": c["name"],
             "original": str(c["original"].relative_to(DATA_DIR)) if c.get("original") else None,
             "original_until": c["keep"]["row"].get("original_until") if c["keep"] else None} for c in clips])
    except BaseException:
        _undo(undo, made)                                  # all or nothing: the files back in the Bin
        raise
    return out


def _deleted(it: dict, to: str | None) -> dict:
    db = sessions.store()
    src = DATA_DIR / it["path"]
    keep = (db.bin_rows().get(it["path"]) or {}).get("clip") or {}
    session = to or it["session"]
    _there(session, it)
    dst = VIDEOS_DIR / session / src.name
    if dst.exists() or any(v["file"] == src.name for v in db.load(session)["videos"]):
        raise ValueError(f"{session}: has a clip {src.name} already")      # never written over (a scan's row made on the way: unbin_clip)
    # its original: where the Bin's row says it went, else beside it by the clip's id (deleted before the Bin kept rows)
    was = DATA_DIR / keep["original"] if keep.get("original") else next(iter(sorted((src.parent / "originals").glob(src.stem + ".*"))), None)
    orig = ingest.ORIGINALS_DIR / session / was.name if was and was.is_file() else None
    if orig and orig.exists():
        raise ValueError(f"{session}: has an original {orig.name} already")
    name = _name(session, keep.get("row", {}).get("name") or src.stem)
    # its retention as it was (none: kept, an encode that did not verify); one deleted before the Bin kept rows: not
    # known, so kept
    until = keep["row"].get("original_until") if keep else None
    made = [d for d in (dst.parent, orig.parent if orig else None) if d and not d.exists()]
    undo = []
    try:
        for d in made:
            d.mkdir(parents=True, exist_ok=True)
        os.rename(src, dst)
        undo.append(lambda: os.rename(dst, src))
        if orig:
            os.rename(was, orig)
            undo.append(lambda: os.rename(orig, was))
        out = db.unbin_clip(it["path"], session, name, str(orig.relative_to(DATA_DIR)) if orig else None, until)
    except BaseException:
        _undo(undo, made)                                  # all or nothing: the files back in the Bin
        raise
    if not keep:
        sessions.refresh(session)                          # a bare clip: probed as the scan would
    return {**out, "session": session}


def _short(it: dict, to: str | None, log) -> dict:
    db = sessions.store()
    note = db.short_note(it["path"])
    if not note:                                          # put there by hand
        raise ValueError(f"{it['name']}: no batch noted it, so no batch takes it back")
    src = DATA_DIR / it["path"]
    cid = ingest.new_id()
    work = ingest.ORIGINALS_DIR / ".bin" / cid             # this run's own (housekeeping clears one a run that died left)
    work.mkdir(parents=True)
    part = work / f"{cid}.mp4"
    try:
        res = encode.compress(src, part)
        k = clock.fix_clock(part, res["kept"], lambda m: log(f"{it['name']}: {m}"))
        k = None if k in (None, 1.0) else k
        duration = video.probe(part)["duration"] if k else res["duration"]
        if os.geteuid() == 0:
            os.chown(part, 0, 0)
        session = to or find(it["id"])["session"]          # where it goes as it is now: a rename or merge while it was compressed
        name = ingest.next_numbers(session[:10], 1)[0]
        dst = VIDEOS_DIR / session / f"{cid}.mp4"
        orig = ingest.ORIGINALS_DIR / session / f"{cid}{src.suffix.lower()}"
        made = [d for d in (dst.parent, orig.parent) if not d.exists()]
        undo = []
        # the clip out of the Bin first (a second run finds nothing to take), then the files in place, then the
        # record: a failure on the way puts back what moved and leaves it in the Bin byte for byte
        try:
            for d in made:
                d.mkdir(parents=True, exist_ok=True)
            os.rename(src, orig)
            undo.append(lambda: os.rename(orig, src))
            shutil.move(part, dst)
            undo.append(dst.unlink)
            # a session this clip makes says what its batch said of it; one that is there keeps what it has
            says = None if db.exists(session) else db.batch_says(note["batch"])
            db.record_ingested(note["batch"], note["source"], session, dst.name, name, duration, res["codec"], repair=note.get("repair"),
                               said={"batch": note["batch"], **says} if says else None,
                               cuts=res["kept"], timescale=k, original=str(orig.relative_to(DATA_DIR)),
                               original_until=(ingest.now() + timedelta(days=ingest.ORIGINAL_DAYS)).isoformat() if res["verified"] else None)
        except BaseException:
            _undo(undo, made)
            raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    db.forget_bin([it["path"]])
    if not k:
        osd.carry_reading(part, dst)        # the reading was taken on the encode: automatch reuses it there
    log(f"{it['name']}: back as {name} in {session}")
    if db.load(session)["blackbox"]:
        ingest._cli("automatch", session, dst.name, "--write")
    db.set_batch(note["batch"], result=db.batch(note["batch"])["result"])      # stored as the record reads it now
    return {"video": dst.name, "name": name, "session": session, "batch": note["batch"]}


def _undo(steps: list, made: list[Path]) -> None:
    """What a bring-back did, undone in reverse, each step whatever the one before did; then the folders made for it
    alone (the scan would make a session of an empty one). A step that cannot be undone is said in the log."""
    for u in reversed(steps):
        try:
            u()
        except OSError as e:
            print(f"bin: could not undo a step: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    for d in made:
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()


_locks: dict[str, threading.Lock] = {}  # a browser asks for a clip twice at once: one copy made, not two into one file
_locks_guard = threading.Lock()


def _preview_name(it: dict) -> str:
    """The copy's name: the item's id and the file's size and time, so a clip filed later at the same place (the DVR
    numbers from 1 again once the card is freed) gets a copy of its own."""
    st = (DATA_DIR / it["path"]).stat()
    return f"{it['id']}-{st.st_size}-{st.st_mtime_ns}.mp4"


def preview(it: dict) -> Path:
    """A file the browser plays: the clip when it is H.264 already, else an H.264 copy in the cache (made once)."""
    if it["kind"] == "broken":
        raise NothingToPlay(f"{it['name']} cannot be read: there is nothing to play")
    if it["kind"] == "session":
        raise NothingToPlay(f"{it['name']} is a session: its clips are played, each by itself")
    src = DATA_DIR / it["path"]
    try:
        if (video.probe(src) or {}).get("codec") == "h264":
            return src
        px = CACHE_DIR / "bin" / _preview_name(it)
        with _locks_guard:
            lock = _locks.setdefault(it["id"], threading.Lock())
        with lock:
            if not px.exists():
                video.transcode(src, px)
        return px
    except Exception as e:  # noqa: BLE001  (ffprobe or ffmpeg refused it, the file went meanwhile)
        print(f"bin: the preview of {it['path']}: {type(e).__name__}: {e}", flush=True)
        raise PreviewFailed("the preview could not be made (the server's log has more)") from None


DAY = 86400


def tidy(log=print) -> list[str]:
    """After housekeeping emptied the trash's old days: the Bin's rows and previews of the clips no longer there,
    and the work folders of runs that died. The rows are read before the trash, so a clip deleted meanwhile keeps its
    row (its file is listed, its row was not)."""
    rows = sessions.store().bin_rows()
    have = {str(f.relative_to(DATA_DIR)) for f, _ in _files()}
    gone = [p for p in rows if p not in have]
    today = ingest.now().date()                            # a session's entry goes by its day: it may have had no file at all
    gone += [p for p in sessions.store().bin_sessions() if (today - date.fromisoformat(Path(p).parts[1])).days > upkeep.TRASH_DAYS]
    sessions.store().forget_bin(gone)
    keep = set()
    for p in have:
        try:
            keep.add(_preview_name({"id": _id(p), "path": p}))
        except FileNotFoundError:
            pass
    now = time.time()
    age = lambda p: now - p.stat().st_mtime
    for px in (CACHE_DIR / "bin").iterdir() if (CACHE_DIR / "bin").is_dir() else []:
        try:
            if px.name.endswith(".part.mp4") and age(px) < DAY:
                continue                                   # a copy being made
            if px.name not in keep:
                px.unlink(missing_ok=True)
        except FileNotFoundError:                          # finished (or gone) meanwhile
            pass
    for w in (ingest.ORIGINALS_DIR / ".bin").iterdir() if (ingest.ORIGINALS_DIR / ".bin").is_dir() else []:
        try:
            if age(w) > DAY:
                shutil.rmtree(w, ignore_errors=True)
        except FileNotFoundError:
            pass
    for p in gone:
        log(f"bin: {p} gone with the trash")
    return gone
