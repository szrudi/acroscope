"""The Bin: what is in trash/, why, how long it stays, and bringing a clip back.

trash/<day>/<session>/ holds the clips deleted that day (the player's 🗑, `session <s> delete`; their originals in
originals/ beside them) and, under short/, the clips ingest found too short to keep (`SHORT_CLIP`); housekeeping
empties a day's folder after TRASH_DAYS. A deleted clip comes back as it went: the database keeps its row, matches
and moments while it is in the Bin (`bin` table), and the session it goes back to follows a rename or a merge. A
clip too short to keep comes back the way its batch would have brought it: compressed, numbered next in its day,
its original kept, the batch's clip from then on. The server does that in ingest's turn (`jobs.bring_back_asked`),
one at a time with the batches, so a number cannot be taken twice; `acroscope bin restore` does it at once.

An item is named by an id made from its place in trash/: the CLI and the API never take a path.
"""
import hashlib
import os
import shutil
import threading
from datetime import date, timedelta
from pathlib import Path

from . import clock, encode
from .. import ingest
from ..sources import osd, video
from ..store import edits, sessions, upkeep
from ..config import CACHE_DIR, DATA_DIR, VIDEOS_DIR


class NoSession(ValueError):
    """The session a deleted clip goes back to is gone (and no rename or merge says where): name one."""


def _id(path: str) -> str:
    return hashlib.sha1(path.encode()).hexdigest()[:10]


def _day(name: str) -> date | None:
    try:
        return date.fromisoformat(name)
    except ValueError:
        return None


def _files() -> list[tuple[Path, str]]:
    """(file, kind) for every clip in trash/<day>/<session>/ ("deleted") and in its short/ ("short")."""
    root = DATA_DIR / "trash"
    out = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if not (d.is_dir() and _day(d.name)):
            continue                                       # not one of the trash's days
        for s in sorted(p for p in d.iterdir() if p.is_dir()):
            for sub, kind in ((s, "deleted"), (s / "short", "short")):
                for f in sorted(sub.iterdir()) if sub.is_dir() else []:
                    if f.is_file() and not f.is_symlink() and f.suffix.lower() in sessions.VIDEO_EXT:
                        out.append((f, kind))
    return out


def items() -> list[dict]:
    """Every clip in the Bin, the newest first: {id, path, kind, file, name, session (where it comes back to), day,
    left (days before housekeeping empties it; 0 = its last), and for a deleted clip `matches` and `moments` (what
    comes back with it), for one too short to keep `batch` and `length`; `asked` and `error` once asked back}."""
    db = sessions.store()
    rows = db.bin_rows()
    today = ingest.now().date()
    out = []
    for f, kind in _files():
        rel = str(f.relative_to(DATA_DIR))
        day, session = f.relative_to(DATA_DIR / "trash").parts[:2]
        row = rows.get(rel) or {}
        it = {"id": _id(rel), "path": rel, "kind": kind, "file": f.name, "day": day,
              "left": max(0, upkeep.TRASH_DAYS - (today - date.fromisoformat(day)).days)}
        if kind == "deleted":
            keep = row.get("clip") or {}
            it.update(name=keep.get("row", {}).get("name") or f.stem, session=row.get("session") or session,
                      matches=len(keep.get("matches", [])), moments=len(keep.get("moments", [])))
        else:
            note = db.short_note(rel) or {}
            batch = db.batch(note["batch"]) if note else None
            it.update(name=note.get("source") or f.name, batch=note.get("batch"), length=note.get("length"),
                      session=row.get("session") or (batch or {}).get("session") or session)
        if row.get("asked_at"):
            it["asked"] = row["asked_at"]
        if row.get("error"):
            it["error"] = row["error"]
        out.append(it)
    return sorted(out, key=lambda it: (it["day"], it["path"]), reverse=True)


def find(item: str) -> dict:
    hit = next((it for it in items() if it["id"] == item), None)
    if hit is None:
        raise FileNotFoundError(f"{item}: not in the bin (brought back, or emptied after its days)")
    return hit


def asked() -> list[dict]:
    """The clips asked back that ingest's turn has not brought in yet (one that failed waits to be asked again)."""
    return [it for it in items() if it.get("asked") and not it.get("error")]


def ask_back(item: str, to: str | None = None) -> dict:
    """A clip too short to keep, asked back (into `to`, else where its batch is then): the server brings it in on
    ingest's turn (a deleted clip needs none: bring_back)."""
    it = find(item)
    if to:
        _check(to)
    sessions.store().ask_back(it["path"], to)
    return {**find(item), "asked": True}


def bring_back(item: str, to: str | None = None, log=print) -> dict:
    """An item back where it goes (or into `to`): {video, name, session, ...}."""
    it = find(item)
    if to:
        _check(to)
    return _deleted(it, to) if it["kind"] == "deleted" else _short(it, to, log)


def _check(session: str) -> None:
    sessions._check_name(session)
    if not edits.SESSION_RE.match(session):
        raise ValueError(f"{session}: a session is named YYYY-MM-DD or YYYY-MM-DD-<name>")


def _name(session: str, want: str | None) -> str:
    """`want` when its day has it free, else the next number of the session's day."""
    if want and _numbered(want) and want not in sessions.store().names_on(want[:10]):
        return want
    return ingest.next_numbers(session[:10], 1)[0]


def _numbered(name: str) -> bool:
    return len(name) == 14 and _day(name[:10]) is not None and name[10] == "_" and name[11:].isdigit()


def _deleted(it: dict, to: str | None) -> dict:
    db = sessions.store()
    src = DATA_DIR / it["path"]
    keep = (db.bin_rows().get(it["path"]) or {}).get("clip") or {}
    session = to or it["session"]
    if not (db.exists(session) or (VIDEOS_DIR / session).is_dir()):
        raise NoSession(f"{session}: no such session (merged or renamed away by hand?): name the one {it['name']} comes back into")
    dst = VIDEOS_DIR / session / src.name
    if dst.exists():
        raise ValueError(f"{session}: has a clip {src.name} already")
    # its original: where the Bin's row says it went, else beside it by the clip's id (deleted before the Bin kept rows)
    was = DATA_DIR / keep["original"] if keep.get("original") else next(iter(sorted((src.parent / "originals").glob(src.stem + ".*"))), None)
    orig = ingest.ORIGINALS_DIR / session / was.name if was and was.is_file() else None
    if orig and orig.exists():
        raise ValueError(f"{session}: has an original {orig.name} already")
    name = _name(session, keep.get("row", {}).get("name") or src.stem)
    # its retention as it was (none: kept, an encode that did not verify); one deleted before the Bin kept rows: anew
    until = keep["row"].get("original_until") if keep else (ingest.now() + timedelta(days=ingest.ORIGINAL_DAYS)).isoformat()
    moved = []
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.rename(src, dst)
        moved.append((dst, src))
        if orig:
            orig.parent.mkdir(parents=True, exist_ok=True)
            os.rename(was, orig)
            moved.append((orig, was))
        out = db.unbin_clip(it["path"], session, name, str(orig.relative_to(DATA_DIR)) if orig else None, until)
    except BaseException:
        for now_at, back in reversed(moved):              # all or nothing: the files back in the Bin
            os.rename(now_at, back)
        raise
    if not keep:
        sessions.refresh(session)                          # a bare clip: probed as the scan would
    return {**out, "session": session}


def _short(it: dict, to: str | None, log) -> dict:
    db = sessions.store()
    note = db.short_note(it["path"])
    if not note:                                          # put there by hand: said on its row, as a failure is
        why = f"{it['name']}: no batch noted it, so no batch takes it back"
        db.bin_failed(it["path"], why)
        raise ValueError(why)
    session = to or it["session"]
    src = DATA_DIR / it["path"]
    work = ingest.ORIGINALS_DIR / ".bin" / it["id"]
    shutil.rmtree(work, ignore_errors=True)               # half an encode from a run that died
    work.mkdir(parents=True)
    cid = ingest.new_id()
    part = work / f"{cid}.mp4"
    try:
        try:
            res = encode.compress(src, part)
            k = clock.fix_clock(part, res["kept"], lambda m: log(f"{it['name']}: {m}"))
            k = None if k in (None, 1.0) else k
            duration = video.probe(part)["duration"] if k else res["duration"]
            if os.geteuid() == 0:
                os.chown(part, 0, 0)
            name = ingest.next_numbers(session[:10], 1)[0]
            dst = VIDEOS_DIR / session / f"{cid}.mp4"
            orig = ingest.ORIGINALS_DIR / session / f"{cid}{src.suffix.lower()}"
            # the files first, then the record: a run that dies in between leaves a clip the scan finds, never one
            # with no file, and the bytes are never out of sight
            dst.parent.mkdir(parents=True, exist_ok=True)
            orig.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(part, dst)
            os.rename(src, orig)
            try:
                db.record_ingested(note["batch"], note["source"], session, dst.name, name, duration, res["codec"],
                                   cuts=res["kept"], timescale=k, original=str(orig.relative_to(DATA_DIR)),
                                   original_until=(ingest.now() + timedelta(days=ingest.ORIGINAL_DAYS)).isoformat() if res["verified"] else None)
            except BaseException:
                os.rename(orig, src)
                dst.unlink()
                for d in (dst.parent, orig.parent):      # folders made for it alone go too: the scan would make a session of one
                    if not any(d.iterdir()):
                        d.rmdir()
                raise
        except Exception as e:
            db.bin_failed(it["path"], f"{type(e).__name__}: {e}")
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


_previews = threading.Lock()      # a browser asks for a clip twice at once: one copy made, not two into one file


def preview(it: dict) -> Path:
    """A file the browser plays: the clip when it is H.264 already, else an H.264 copy in the cache (made once)."""
    src = DATA_DIR / it["path"]
    if (video.probe(src) or {}).get("codec") == "h264":
        return src
    px = CACHE_DIR / "bin" / f"{it['id']}.mp4"
    with _previews:
        if not px.exists():
            video.transcode(src, px)
    return px


def tidy(log=print) -> list[str]:
    """After housekeeping emptied the trash's old days: the Bin's rows and previews of clips no longer there."""
    have = {str(f.relative_to(DATA_DIR)) for f, _ in _files()}
    gone = [p for p in sessions.store().bin_rows() if p not in have]
    sessions.store().forget_bin(gone)
    ids = {_id(p) for p in have}
    for px in (CACHE_DIR / "bin").glob("*.mp4") if (CACHE_DIR / "bin").is_dir() else []:
        if px.stem not in ids:
            px.unlink()
    for p in gone:
        log(f"bin: {p} gone with the trash")
    return gone
