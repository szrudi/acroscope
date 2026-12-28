"""Editing sessions: rename one, change its date, move a clip to another, merge two, delete a clip or a whole session,
purge the clips marked missing. The folders under videos/ and the database rows move together.
"""
import os
import re
import secrets
from pathlib import Path

from . import sessions
from ..config import BLACKBOX_DIR, CACHE_DIR, DATA_DIR, VIDEOS_DIR
from .db import KEEP, now, renote


def purge(session: str, vid: str | None = None, days: float = 0) -> list[dict]:
    return sessions.store().purge(session, sessions.resolve_clip(session, vid) if vid else None, days)


# ---- editing sessions (folders and rows move together) -------------------------------------------------------------

SESSION_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(-[A-Za-z0-9_-]+)?\Z")      # ASCII digits, and no newline after it


def check_session(name: str) -> None:
    """A session's name as an edit gives one: a real day written YYYY-MM-DD, alone or with -<name> after it."""
    if not SESSION_RE.match(name) or not sessions.day(name[:10]):
        raise ValueError(f"{name}: a session is named YYYY-MM-DD or YYYY-MM-DD-<name>, on a real day")


def _mounted() -> None:
    """Folders and rows move together: with the data dir unmounted, an edit would move rows only."""
    if not sessions.session_dirs():
        raise ValueError("data dir not mounted (no session folders): nothing is moved")


def _itself(old: Path, new: Path) -> bool:
    """`new` is the folder `old` under another spelling. Where the file system does not tell upper case from lower a
    folder answers for its name in any case and is listed by the one it was given: no entry is spelled `new`, and
    what answers for it is `old`."""
    try:
        return new.name not in os.listdir(new.parent) and old.samefile(new)
    except OSError:
        return False


def _respell(old: Path, new: Path) -> None:
    """The folder `old` gets the spelling `new`, by a name of its own in between: asked for in one step, the system
    says it is done and leaves the name as it was (the two are one file to it)."""
    via = old.with_name(f".{new.name}.{secrets.token_hex(4)}")
    old.rename(via)
    try:
        via.rename(new)
    except BaseException:
        via.rename(old)
        raise


def _move_dir(old: Path, new: Path) -> None:
    if old.is_dir():
        if _itself(old, new):
            return _respell(old, new)
        if new.exists():
            raise ValueError(f"{new} exists")
        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)


# the caches that file what they hold for a clip under its folder, the session's name (a log's arms are by the log)
SESSION_CACHES = ("osd", "probe", "frames", "h264")


def _carry_cache(session: str, to: str, file: str | None = None) -> None:
    """What the cache holds for the session's clips (OSD readings, probes, frames, proxies), or for the one clip
    `file`, goes with them to `to`: left under the old name it is never found again, and the OSD alone takes minutes
    a clip to read. A clip's entries are the ones its name starts, then a "." or "_". Nothing there is replaced, and
    the cache is disposable: what cannot move stays behind."""
    for kind in SESSION_CACHES:
        old, new = CACHE_DIR / kind / session, CACHE_DIR / kind / to
        try:
            if not old.is_dir():
                continue
            if file is None and _itself(old, new):
                _respell(old, new)
                continue
            if file is None and not new.exists():
                old.rename(new)
                continue
            stem = Path(file).stem if file else None
            for p in list(old.iterdir()):
                if stem is None or p.name.startswith((stem + ".", stem + "_")):
                    new.mkdir(parents=True, exist_ok=True)
                    if not (new / p.name).exists():
                        p.rename(new / p.name)
            if not any(old.iterdir()):
                old.rmdir()
        except OSError:
            continue


def rename_session(session: str, new: str, **what) -> dict:
    """videos/<session> and originals/<session> become <new>; every row follows. The date is the new name's. `what`
    else is stored of the session (`Db.describe`'s fields) is stored with it. When the rows cannot be written the
    folders go back to where the rows say they are."""
    if sessions.remote():
        return sessions.store().rename_session(session, new, **what)      # it takes no `what`: `describe` goes there whole, before this
    sessions._check_name(session)
    _mounted()
    check_session(new)
    roots = (VIDEOS_DIR, VIDEOS_DIR.parent / "originals")
    if any((r / new).exists() and not _itself(r / session, r / new) for r in roots) or sessions.store().exists(new):
        raise ValueError(f"{new} exists")
    moved = []
    try:
        for root in roots:
            if (root / session).is_dir():
                _move_dir(root / session, root / new)
                moved.append(root)
        sessions.store().rename_session(session, new, **what)
    except BaseException as e:
        for root in moved:
            try:
                _move_dir(root / new, root / session)
            except (OSError, ValueError) as stuck:
                why = getattr(stuck, "strerror", None) or (f"{session} is there too" if (root / session).exists() else type(stuck).__name__)
                e.add_note(f"{root.name}/{new} is still there, while the database has it as {session}: {why}")    # no path: the API answers with it
        raise
    _carry_cache(session, new)
    return sessions.load(new)


def set_date(session: str, date: str, **what) -> dict:
    if not sessions.day(date):
        raise ValueError(f"{date}: not a date")
    rest = session[10:] if SESSION_RE.match(session) else "-" + session
    return rename_session(session, date + rest, **what)


def describe(session: str, **what) -> dict:
    """What the picker's form says of a session in one go: `place`, `tags`, `note` and `date`, those named, all of
    them or, when one is refused, none. Another date gives it another key: {session, date, place, tags, note} as it is
    after."""
    if sessions.remote():
        return sessions.store().describe(session, **what)
    db, date = sessions.store(), what.pop("date", KEEP)
    db.described(**what)                                # all that can be refused is, before the folders move
    if not db.exists(session):
        raise FileNotFoundError(f"{session}: no such session")
    if date is not KEEP and date != db.load(session)["date"]:
        session = set_date(session, date, **what)["session"]
    else:
        db.describe(session, **what)
    s = sessions.load(session)
    return {k: s[k] for k in ("session", "date", "place", "tags", "note")}


def move_clip(session: str, vid: str, to: str) -> dict:
    """A clip, its original, its matches and its moments go to session `to` (created if new)."""
    if sessions.remote():
        return sessions.store().move_clip(session, vid, to)
    sessions._check_name(session)
    _mounted()
    check_session(to)
    file = sessions.resolve_clip(session, vid)
    v = next((x for x in sessions.load(session)["videos"] if x["file"] == file), None) or {"file": file}
    _check_moves(session, [v], to)
    _move_clip(session, v, to)
    return sessions.load(to)


def _check_moves(session: str, clips: list[dict], to: str) -> None:
    """Refuse before anything moves: a clip whose file, original or row is already in `to` (a rename onto an
    existing file replaces it without a word, and the row would clash halfway). Names every clash at once."""
    there = {v["file"] for v in sessions.load(to)["videos"]}
    clash = []
    for v in clips:
        if (VIDEOS_DIR / session / v["file"]).exists() and (VIDEOS_DIR / to / v["file"]).exists():
            clash.append(str(VIDEOS_DIR / to / v["file"]) + " exists")
        elif v["file"] in there:
            clash.append(f"{v['file']} is in {to} already")
        if v.get("original") and (DATA_DIR / v["original"]).exists() and (DATA_DIR / "originals" / to / Path(v["original"]).name).exists():
            clash.append(f"originals/{to}/{Path(v['original']).name} exists")
    if clash:
        raise ValueError("nothing moved: " + "; ".join(clash))


def _move_clip(session: str, v: dict, to: str) -> None:
    file = v["file"]
    src, dst = VIDEOS_DIR / session / file, VIDEOS_DIR / to / file
    if src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
    if v.get("original"):
        o = DATA_DIR / v["original"]
        no = DATA_DIR / "originals" / to / o.name
        if o.exists():
            no.parent.mkdir(parents=True, exist_ok=True)
            o.rename(no)
        # its place in the new session either way: an original ingest has not put in place yet goes there on the retry
        sessions.store().set_video_fields(session, file, original=str(no.relative_to(DATA_DIR)))
    sessions.store().move_clip(session, file, to)
    _carry_cache(session, to, file)


def delete_clip(session: str, vid: str) -> dict:
    """A clip goes (a no-signal recording, a test): its file and its original into trash/<today>/<session>/, where
    housekeeping empties a day's folder after TRASH_DAYS, and its row with its matches and moments out of the
    database, kept by the Bin while its file is there (`acroscope bin restore` brings it back whole).
    {video, trash, matches, moments}."""
    if sessions.remote():
        return sessions.store().delete_clip(session, vid)
    file = sessions.resolve_clip(session, vid)
    v = next((x for x in sessions.load(session)["videos"] if x["file"] == file), None)
    if v is None:
        raise ValueError(f"{session}: no clip {vid}")
    trash = DATA_DIR / "trash" / now()[:10] / session
    went, moved = {}, []
    try:
        for kind, src in [("clip", VIDEOS_DIR / session / file)] + ([("original", DATA_DIR / v["original"])] if v.get("original") else []):
            if src.is_file():
                t = trash / ("originals" if kind == "original" else "") / src.name
                if t.exists():
                    raise ValueError(f"{session}: the bin has a {src.name} from today already")
                t.parent.mkdir(parents=True, exist_ok=True)
                src.rename(t)
                moved.append((t, src))
                went[kind] = str(t.relative_to(DATA_DIR))
        # the Bin keeps the row of a clip whose file it has (one already missing has nothing to come back with)
        out = sessions.store().delete_clip(session, file, trash=went.get("clip"), original=went.get("original") if "clip" in went else None)
    except BaseException:
        for t, src in reversed(moved):                    # all or nothing: the files back where they were, with their row
            t.rename(src)
        raise
    return {**out, "trash": went.get("clip") or went.get("original")}


def delete_session(session: str) -> dict:
    """A session goes whole (a test batch, an import under the wrong name, a day of no signal). Into
    trash/<today>/<session>/: every clip and its original, as a clip deleted by itself goes; under blackbox/ there its
    logs (one another session has too stays where it is); under rest/ whatever else its folders held. The folders go,
    since the scan makes a session of one, and its rows leave the database, kept by the Bin while its files are there
    (`acroscope bin restore` brings it back whole). Every move is checked before one is made, and all are undone when
    the database refuses. {session, trash, clips, logs, matches, moments}."""
    if sessions.remote():
        return sessions.store().delete_session(session)
    sessions._check_name(session)
    _mounted()
    db = sessions.store()
    if not db.exists(session):
        raise FileNotFoundError(f"{session}: no such session")
    if db.running_into(session):
        raise ValueError(f"{session}: a batch is being brought into it: delete it once the batch is done")
    s = db.load(session)
    trash = DATA_DIR / "trash" / now()[:10] / session
    rel = lambda p: str(p.relative_to(DATA_DIR))
    folders = {"videos": VIDEOS_DIR / session, "originals": DATA_DIR / "originals" / session}
    moves, clips, logs, rest = [], {}, {}, []
    for v in s["videos"]:
        went = clips.setdefault(v["file"], {})
        for kind, src in (("clip", folders["videos"] / v["file"]), ("original", DATA_DIR / v["original"] if v.get("original") else None)):
            if src and src.is_file():
                moves.append((src, trash / ("originals" if kind == "original" else "") / src.name))
                went[kind] = rel(moves[-1][1])
    for b in s["blackbox"]:
        if (BLACKBOX_DIR / b).is_file() and db.attached_to(b) == [session]:
            moves.append((BLACKBOX_DIR / b, trash / "blackbox" / b))
            logs[b] = rel(moves[-1][1])
    planned = {src for src, _ in moves}
    for sub, d in folders.items():
        for p in sorted(d.iterdir()) if d.is_dir() else []:
            if p in planned:
                continue
            if sub == "videos" and p.is_file() and p.suffix.lower() in sessions.VIDEO_EXT:   # a clip the scan has not seen yet
                moves.append((p, trash / p.name))
                clips[p.name] = {"clip": rel(moves[-1][1])}
            else:
                moves.append((p, trash / "rest" / sub / p.name))
                rest.append(rel(moves[-1][1]))
    to = set()
    for _, t in moves:                                    # a rename onto a file replaces it without a word
        if t in to or t.exists():
            raise ValueError(f"{session}: the bin has a {t.name} from today already")
        to.add(t)
    moved = []
    try:
        for src, t in moves:
            t.parent.mkdir(parents=True, exist_ok=True)
            src.rename(t)
            moved.append((t, src))
        out = db.bin_session(session, rel(trash), clips, logs, rest)
    except BaseException:
        for t, src in reversed(moved):                    # all or nothing: the files back where they were, with their rows
            t.rename(src)
        raise
    for d in folders.values():
        try:
            d.rmdir()
        except OSError:                                   # not there, or a file landed in it meanwhile: that one stays
            pass
    return {**out, "trash": rel(trash)}


def merge_sessions(session: str, into: str) -> dict:
    """Every clip and log of `session` goes to `into`; the emptied session is removed."""
    if sessions.remote():
        return sessions.store().merge_sessions(session, into)
    sessions._check_name(session)
    _mounted()
    if into == session:
        raise ValueError(f"{session}: cannot merge a session into itself")
    check_session(into)
    s = sessions.load(session)
    _check_moves(session, s["videos"], into)            # all or nothing: a clash at clip 5 must not leave 1-4 moved
    for v in s["videos"]:
        _move_clip(session, v, into)
    for b in s["blackbox"]:
        sessions.store().attach(into, b)
    sessions.store().carry_detached(session, into)
    sessions.store().disown(session, into)
    if s.get("note"):
        t = sessions.load(into).get("note", "")
        sessions.store().set_note(into, renote(t, "", "", s["note"].strip()).strip())       # one that stands there already is not said twice
    sessions.store().merge_described(session, into)
    sessions.store().rehome_batches(session, into)
    sessions.store().rehome_bin(session, into)
    sessions.store().delete_session(session)
    for d in (VIDEOS_DIR / session, VIDEOS_DIR.parent / "originals" / session):
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    return sessions.load(into)
