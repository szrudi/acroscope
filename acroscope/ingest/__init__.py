"""Ingest: batches in inbox/ become numbered, compressed clips and attached logs.

A batch is `inbox/<batch>/`: what the drop committed for a device, or a folder put there by hand. It holds the
Cobra's `VID*.mov` as they came off the card, any `*.bbl` off a quad, an optional `import.json` sidecar ({date,
place, tags, note, session, imported_at, host}, every field optional: the place, the tags and the note are the
session's, `session` is a name from before places) and a `.done` marker written last. `.done` may carry a manifest
({"files": {name: size}}); when it does, the sizes are checked before anything is touched, so a copy cut short is
never consumed.

Per batch: the date (sidecar, else the import time, else the batch's time) and the session (`batch_plan`: the day's
session at the sidecar's place, a new one keyed by the date and an id; for a name alone "<date>-<name>", and
"<date>-unsorted" when unnamed), the clips numbered <date>_NNN continuing the day's sequence over all its sessions in card order,
each original moved to originals/<session>/<id>.mov and compressed (no-signal stretches of 5 s or more cut: flat and
changing like noise; H.264 as the player wants it) into videos/<session>/<id>.mp4, verified against the kept stretches,
re-timed when its OSD clock runs off its own (fix_clock), and kept for
ORIGINAL_DAYS after that. The logs go first: moved to blackbox/ and attached before the first clip, their arms decoded
beside the encodes, so a clip that fails does not keep them out. (A log is taken to root's side of the batch,
linked into blackbox/ under the name it gets there, recorded, and then let go of on root's side: a run that stops
on one leaves it where the retry finds it, and a row never names a log that is not there. A file of a batch from the
drop may have been prepared while the batch was still arriving, a log decoded, a clip looked at, compressed and its
clock set right: that is taken instead of doing it again, see prepare.) With a log in the session, each clip is
automatched
once it is in place (bounded by the matches before it: its arms to see while the next one compresses); at the end
automatch plans the new clips whole, and when the batch brought a log, every clip of the session without a match (a
log that came after its clips), replacing the early matches unless they were changed meanwhile. Each run is logged with
what it matched and how it ended (the child's own words go to the same log); a whole run that fails puts back the
early matches of a clip it left with none, and the batch's result says it failed (`automatch`: the exit).

Each clip's fingerprint (`fingerprints`: what the companion app tells a recording by on the card) is noted as the clip
is taken, from the bytes as they came, so the drop can say which clips the server has (#135). Of the file that came,
whatever was prepared of it: never of its encode or a rebuild.

A clip under SHORT_CLIP seconds goes into trash/<today>/<session>/short/ instead, unnumbered. One ffprobe cannot read
is rebuilt when it is a recording that never finished (the goggles lost power: its frames but no index, `repair`),
its original the file as it came; one that cannot be rebuilt goes into trash/<today>/<session>/broken/ with what
ffprobe said (kept upkeep.BROKEN_DAYS), and the rest of the batch goes on. A failure that a later try may not meet
(the disk, the encoder, an ffprobe that did not get to look: killed, never started, the server's memory or disk in
its words) still fails the batch, and a clip it could not look at waits on root's side for the next try: in doubt
whether a failure is the clip's or the server's, nothing is set aside and nothing is said to be held. So the word
that sets a clip aside, unreadable or too short, is checked first: the file read whole, and looked at twice. The batch row in the
database carries the status, the progress and any error; a failed batch stays in inbox/ for a retry. Everything
heavy (ffmpeg, the decoder, the OSD reader) runs in child processes when the server drives this, so requests keep
flowing.

A batch is read as anyone's, whoever put it there (names, modes, links, the manifest): this runs as root, the
drop's own checks are a first wall for a device's batch and not the only one, and a folder put there by hand has
none before this. Only regular files with one link and a plain basename count, symlinks and directories fail the
batch, the marker and the sidecar are opened without following links, a file is looked at again once it sits in a
root-owned dir (where nothing swaps it any more), and what is filed is owned by root.
"""
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import clock, drop, encode, fingerprints, intake, prepare, repair
from ..sources import blackbox, osd, video
from ..store import db as dbmod, sessions
from ..config import BLACKBOX_DIR, DATA_DIR, VIDEOS_DIR


INBOX_DIR = DATA_DIR / "inbox"
ORIGINALS_DIR = DATA_DIR / "originals"
ORIGINAL_DAYS = 90         # an original is kept this long after its compressed clip verified (Rudi, 2026-10-18: the
                           # cutting still changes, and a clip is recut from its original; it was 7, then 60; 90 keeps
                           # October's into January, past December's dev time)
SHORT_CLIP = 8.5           # seconds (Rudi's number): a clip shorter than this is the DVR started and stopped on the
                           # ground; it goes into trash/ unnumbered instead of being compressed (the trash keeps it its days)


# what a batch's error says of a clip ffprobe did not get to look at, after ffprobe's own words (_look)
NOT_LOOKED_AT = ("the server could not look at it, which says nothing of the clip: it is kept, and the next try looks again "
                 "(a clip that every try ends on like this may be damaged after all)")


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


# ---- the inbox ------------------------------------------------------------------------------------------------

def list_inbox(staged: bool = True) -> list[dict]:
    """Every batch dir in inbox/: complete (has .done) or still arriving, with what the database knows about it. And,
    with `staged`, the batches a device is still sending through the drop, as `uploading` (drop.staged): not in the
    inbox yet, and told apart by their device, since an id is one device's own until its commit.

    The staging is read first: a commit takes a batch out of it and into what is read after, so a look that meets a
    commit finds the batch handed in, and what it had read as staged of it is left out. Never neither."""
    ups = drop.staged() if staged else []
    rows = {b["id"]: b for b in sessions.store().batches()}
    known = dict(rows)
    out = []
    if INBOX_DIR.is_dir():
        for d in sorted(p for p in INBOX_DIR.iterdir() if p.is_dir()):
            files = [f.name for f in d.iterdir() if f.is_file() and not f.name.startswith(".")]
            b = rows.pop(d.name, None) or {"id": d.name, "status": "pending" if (d / ".done").exists() else "arriving"}
            b = dict(b, files=len(files), clips=sum(1 for f in files if intake.CLIP_RE.match(f)), logs=sum(1 for f in files if f.lower().endswith(".bbl")))
            out.append(b)
    for b in rows.values():             # done or failed batches whose dir is gone: what they produced
        r = b.get("result") or {}
        out.append(dict(b, clips=len(r.get("clips", [])), logs=len(r.get("logs", []))))
    here = {b["id"]: b for b in out if "files" in b}
    for u in ups:
        # handed in by its device since the look at the staging: in the inbox now, or through ingest already. (A batch
        # noted and not moved, its commit cut short, is pending with no folder: that one is still staged.)
        r = known.get(u["id"])
        if u["id"] in here and not (r and r.get("device") == u["device"]):
            # its folder is in the inbox and the rows read before do not say it is this device's: a commit notes its
            # row before it moves the folder, so the row as it is now says whose the folder is
            r = sessions.store().batch(u["id"])
            if r and r.get("device") == u["device"]:
                here[u["id"]].update(r)
        if not (r and r.get("device") == u["device"] and (u["id"] in here or r["status"] != "pending")):
            out.append(u)
    # by id, whatever their state: the order they came in, since a device's id begins with its batch's time; a folder
    # put there by hand is in its place when it was named so (the player shows the list newest first;
    # with the folders first, a new batch went to the bottom and jumped to the top once done and its folder gone).
    # What is staged under an id comes after the batch handed in by it, device by device as the staging lists them:
    # it was added last, and the sort keeps what is equal in its order.
    return sorted(out, key=lambda b: b["id"])


def batch_date_session(d: Path, sc: dict) -> tuple[str, str]:
    imported = sc.get("imported_at")
    given = (sc.get("date"), imported[:10] if isinstance(imported, str) else None)
    date = next((g for g in given if sessions.day(g)), None)
    if not date:
        date = datetime.fromtimestamp(d.stat().st_mtime).strftime("%Y-%m-%d")
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", sc.get("session") or "").strip("-")
    return date, f"{date}-{name}" if name else f"{date}-unsorted"


def batch_plan(db, d: Path, sc: dict) -> dict:
    """Where a batch goes and what it says of the session there: {date, session, place, tags, note,
    made, day}, `made` being the day it was put together, whatever day it is dated, and `day` the device's tags and note
    of that day, where the batch's own were put right. The session is
    the store's to say (`Db.arrival`): the day's session at the sidecar's place, a key of the date and an id for a
    new one; for a sidecar that says only a name, the key `batch_date_session` gives."""
    date = batch_date_session(d, sc)[0]
    return {"date": date, **db.arrival(date, place=sc.get("place"), name=sc.get("session")), "tags": sc.get("tags"), "note": sc.get("note"),
            "made": (sc.get("imported_at") or "")[:10],
            "day": {"tags": sc.get("day_tags", sc.get("tags")), "note": sc.get("day_note", sc.get("note"))}}


def planned_label(d: Path, sc: dict) -> str:
    """A batch's session before ingest has seen it, for a list to show: `<date> · <place>` when its sidecar says a
    place (its key is the store's to choose), else the key a name makes. Reads no database."""
    date, key = batch_date_session(d, sc)
    place = dbmod.as_label(sc.get("place"))
    return f"{date} · {place}" if place else key


def next_numbers(date: str, count: int) -> list[str]:
    """<date>_NNN names continuing the day's sequence across all its sessions."""
    used = [int(m.group(1)) for n in sessions.store().names_on(date) if (m := re.search(r"_([0-9]{3})$", n))]
    start = max(used, default=0) + 1
    return [f"{date}_{start + i:03d}" for i in range(count)]


def new_id() -> str:
    return "c" + secrets.token_hex(5)


# ---- a batch -----------------------------------------------------------------------------------------------------

DECODE_LIMIT = 15 * 60     # seconds the decode of one log may take. A real one is done in about a minute: 15 MB, as
                           # much as the quads' flash holds, took 56 s on a busy machine. A log of very many tiny
                           # segments takes days, and the batch, with every batch behind it, waits for its decode


def _cli(*args: str) -> int:
    """A CLI command in a child (the decode, automatch): its exit. What it says on stderr goes where ingest's own
    lines go, the server's log: an automatch that fails, or leaves a clip for a hand match, says why there. The
    decode of a log (`arms`) has DECODE_LIMIT seconds: past them the child is stopped, and subprocess.TimeoutExpired
    says so."""
    env = dict(os.environ, ACROSCOPE_URL="")
    return subprocess.run([sys.executable, "-m", "acroscope.cli", *args], env=env, stdout=subprocess.DEVNULL,
                          timeout=DECODE_LIMIT if args[0] == "arms" else None).returncode


def _automatch(batch: str, session: str, clips: list[str], db, log) -> int:
    """automatch of `clips` in a child, written, and a line in the log: how many of them have a match after it, and
    how it ended. Its exit."""
    rc = _cli("automatch", session, *clips, "--write")
    s = db.load(session)
    have, names = {m["video"] for m in s["matches"]}, {v["file"]: v.get("name") or v["file"] for v in s["videos"]}
    log(f"{batch}: automatch {', '.join(names.get(c, c) for c in clips)}: {sum(c in have for c in clips)} of {len(clips)} matched"
        + (f", failed (exit {rc})" if rc else ""))
    return rc


def _unique(dst: Path) -> Path:
    """dst, or dst with the first counter free (`<stem>-2<suffix>`, ...) when a file already sits there: it never
    compares what is in them."""
    if not dst.exists():
        return dst
    i = 2
    while True:
        cand = dst.with_name(f"{dst.stem}-{i}{dst.suffix}")
        if not cand.exists():
            return cand
        i += 1


def _decode(logs: list[str]) -> None:
    """The arms of each log, decoded in a child unless the cache has them. A decode stopped at its limit leaves the
    log with an index that says so and has no arms (blackbox.stop_decode): the batch goes on, and automatch, which
    decodes what the cache lacks, does not start the same decode again."""
    for b in logs:
        if blackbox.index_bbl(b, cached_only=True) is None:
            try:
                _cli("arms", b)
            except subprocess.TimeoutExpired:
                blackbox.stop_decode(b, DECODE_LIMIT)


def _say_stopped(batch: str, logs: list[str], log) -> None:
    """A line in the batch's log for each of its logs whose decode was stopped: what happened, what it means, and
    the command that decodes it by hand."""
    for b in logs:
        after = blackbox.stopped(b)
        if after:
            log(f"{batch}: {b}: its decode took longer than {f'{after // 60} min' if after >= 60 else f'{after} s'} and was stopped. "
                f"The log is kept, with no arms: nothing is matched to it. `acroscope arms {shlex.quote(b)} --force` decodes it by hand.")


def _matches_of(s: dict, clip: str) -> list:
    return sorted((m["bbl"], m["arm"], m["offset"], m["note"]) for m in s["matches"] if m["video"] == clip)


def _place(taken: Path, part: Path, dst: Path, orig: Path) -> None:
    """A recorded clip's files into place: the encode under videos/, the source under originals/. Each step is a
    rename, and a retry after a crash in between does what is left."""
    if part.exists():
        shutil.move(part, dst)
    if taken.exists():
        os.rename(taken, orig)


def _tidy(work: Path) -> None:
    """The batch's work dir goes once nothing is left in it."""
    for sub in (work / "out", work / "repaired", work / "taking", work / "taken", work / "logs", work):
        if sub.is_dir() and not any(sub.iterdir()):
            sub.rmdir()


def _held(d: Path) -> dict[str, Path]:
    """The logs a run before this one took to root's side of the batch and stopped on: {name: file}."""
    return {f.name: f for f in sorted(d.iterdir())} if d.is_dir() else {}


def _same_bytes(a: Path, b: Path) -> bool:
    """Whether two files hold the same bytes: by their sizes first, then read."""
    if os.lstat(a).st_size != os.lstat(b).st_size:
        return False
    with open(a, "rb") as x, open(b, "rb") as y:
        while True:
            p, q = x.read(1 << 20), y.read(1 << 20)
            if p != q:
                return False
            if not p:
                return True


def _to_blackbox(f: Path, name: str) -> str:
    """A log on root's side of a batch given its name in blackbox/, and that name: `name`, or `name` with a counter
    when another dump sits under it. The log is linked there, never renamed: a link is refused on a name that is
    taken, where a rename replaces what is there without a word, so from that moment the name is this log's and
    no other ingest's. The same dump there already, byte for byte, is the one kept, and nothing is linked.

    `f` keeps its name on root's side until the log is recorded (process_batch). A run that stops in between leaves
    a log with two names, and the one in blackbox/ is found by its being the very same file. Every name of a log is
    root's own: a log that is no plain file, or has a name anywhere else, is refused as the inbox's files are."""
    st = os.lstat(f)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{name}: not a regular file")
    if st.st_nlink > 1:
        there = sorted(e.name for e in os.scandir(BLACKBOX_DIR) if os.path.samestat(e.stat(follow_symlinks=False), st))
        if len(there) != st.st_nlink - 1:
            raise ValueError(f"{name}: has {st.st_nlink} links")
        return there[0]
    i, dst = 1, BLACKBOX_DIR / name
    while True:
        if os.path.lexists(dst):
            if _same_bytes(f, dst):
                return dst.name                                          # the same dump again
            i += 1
            dst = BLACKBOX_DIR / f"{Path(name).stem}-{i}{Path(name).suffix}"
            continue
        try:
            os.link(f, dst)
            return dst.name
        except FileExistsError:
            pass                                                         # taken this instant: a look at what took it


def process_batch(batch: str, log=print) -> dict:
    """Consume inbox/<batch>/. Idempotent: a clip already recorded for this batch is not imported twice."""
    db = sessions.store()
    d = INBOX_DIR / intake.plain_name(batch)
    if not d.is_dir() or d.is_symlink():
        raise FileNotFoundError(f"inbox/{batch}: no such batch")
    work = ORIGINALS_DIR / ".ingest" / intake.plain_name(batch)                  # root's side of the batch, until each file is in place
    db.run_batch(batch, now().isoformat())
    device = (db.batch(batch) or {}).get("device")                       # a batch from the drop: files of it may be prepared already

    def ahead(step, *args):
        """What was prepared is a cache: whatever goes wrong with it is said, and the batch goes on as without it."""
        try:
            return step(device, batch, *args)
        except Exception as e:  # noqa: BLE001
            log(f"{batch}: what was prepared is left aside: {type(e).__name__}: {e}")
    try:
        if device:
            ahead(prepare.settle)                                        # before any look at the batch's files: see there
        man, sc = intake.manifest(d), intake.sidecar(d)
        staged = {f.name: f for f in intake.batch_entries(work / "taken")} if (work / "taken").is_dir() else {}
        # the clips a run before this one took and stopped on before it had noted their fingerprints
        taking = {f.name: f for f in intake.batch_entries(work / "taking")} if (work / "taking").is_dir() else {}
        held = _held(work / "logs")
        done_clips = db.batch_clips(batch)                               # {source name: file} from an earlier attempt
        intake.check_sizes(d, man, set(done_clips) | set(staged) | set(taking) | set(held))
        plan = batch_plan(db, d, sc)
        says = {k: plan[k] for k in ("place", "tags", "note", "made", "day")}
        session = db.file_batch(batch, plan["session"], plan["place"], says)     # its words kept: the sidecar goes with the batch
        date = session[:10]                                              # a session's name begins with its date
        said = {"batch": batch, **says}                                  # what it says of its session, once

        def at() -> None:
            """The session as it is called by now: a rename or a merge while the batch is taken takes the batch along."""
            nonlocal session
            session = db.file_batch(batch, session)

        def into() -> None:
            """The session's folders come with the first clip kept, just before its files go into place; the session
            came with that clip's record, or a log's, unless it was deleted since. A batch of short clips makes none,
            nor does one whose clip failed, nor a retry with nothing left."""
            db.ensure_session(session)
            (VIDEOS_DIR / session).mkdir(parents=True, exist_ok=True)
            (ORIGINALS_DIR / session).mkdir(parents=True, exist_ok=True)

        entries = intake.batch_entries(d)
        inbox = {f.name for f in entries if intake.CLIP_RE.match(f.name)}
        logs = [f for f in entries if f.name.lower().endswith(".bbl")]
        # the logs before the clips: their arms are there from the start, and a clip that fails does not keep them out
        BLACKBOX_DIR.mkdir(parents=True, exist_ok=True)
        attached = list(dict.fromkeys(f for s, f in done_clips.items() if s.lower().endswith(".bbl")))   # an earlier attempt took these, each once
        logged = dict(done_clips)                                        # the batch's record, kept up as this run adds to it

        def keep(name: str, f: Path) -> None:
            """A log on root's side into blackbox/, then its record, and only then its name here let go: wherever
            a run stops, the retry finds the log by that name (one in blackbox/ alone, with no row, no retry finds).
            A log the record names already (a run that stopped after it) is not recorded again: a record attaches,
            and the pilot may have taken the log out of the session since. A name of the batch's that comes to a file
            recorded under another (X.bbl the same dump as X-2.bbl) is noted, not attached: the retry's size check
            asks for every name. Another read of a log the batch has recorded under its name is recorded under a
            name of its own, `<name>/<kept>` (no inbox name has a /)."""
            kept = _to_blackbox(f, name)
            if kept not in logged.values():
                source = name if name not in logged else f"{name}/{kept}"
                at()
                db.record_log(batch, source, session, kept, said)       # a log makes the session too
                logged[source] = kept
            elif name not in logged:
                db.add_batch_clip(batch, name, kept, session)
                logged[name] = kept
            f.unlink()
            if kept not in attached:
                attached.append(kept)
            # after the log's record, and its name here let go: nothing about what was prepared costs a batch its log
            if device and ahead(prepare.adopt, name, BLACKBOX_DIR / kept):
                log(f"{batch}: {kept}: decoded ahead")
        for name, f in held.items():                 # what a run before this one stopped on, first
            keep(name, f)
        for f in logs:                               # one at a time, each onto root's side first: a log that
            keep(f.name, intake._take(f, work / "logs" / f.name))        # is refused leaves the ones before it in
        decode = threading.Thread(target=_decode, args=(attached,), name=f"decode {batch}")   # a child: the thread only waits
        decode.start()
        # an earlier attempt died after recording a clip and before its files were in place: put them there now
        recorded = {v["file"]: v for v in db.load(session)["videos"]}
        short = db.short_clips(batch)
        for source, file in done_clips.items():
            if source in staged and file in recorded:
                into()
                _place(staged.pop(source), work / "out" / file, VIDEOS_DIR / session / file, DATA_DIR / recorded[file]["original"])
            elif source in staged and not file:                         # noted for the trash, not in it yet
                _bin(batch, source, staged.pop(source), session, db=db, log=log, **short[source])
        for half in ("out", "repaired"):                                 # half an encode or a rebuild from a run that died
            shutil.rmtree(work / half, ignore_errors=True)
        (work / "out").mkdir(parents=True)
        todo = sorted((inbox | set(staged) | set(taking)) - set(done_clips))
        names = next_numbers(date, len(todo))     # a short clip takes none: the numbers left over are the last ones
        imported = []
        early = {}                       # clip -> its matches as its early automatch left them
        for i, source in enumerate(todo):
            src = d / source
            at()
            # onto root's side first (a new copy of a staged clip in the inbox replaces the staged copy), and in two
            # steps: into taking/, and on into taken/ once its fingerprint is noted
            fresh = intake._take(src, work / "taking" / source) if source in inbox else taking.get(source)
            # what tells this recording from every other (#135), from the bytes as they came and before anything is
            # made of them: noted now, so the clip is known to be on the server while it is compressed. Over what is
            # noted under its name (another copy this one was put over), and a run that stops before this note
            # leaves the clip in taking/, where the retry notes it over as well. A clip in taken/ is noted, and
            # keeps what is noted of it: the rebuild of a recording that never finished may lie under its name by
            # now (_triage, on a short one's way to the trash)
            if fresh:
                db.note_fingerprint(batch, source, fingerprints.of(fresh))
                taken = work / "taken" / source
                taken.parent.mkdir(parents=True, exist_ok=True)
                os.replace(fresh, taken)
            else:
                taken = staged[source]
                db.note_fingerprint(batch, source, fingerprints.of(taken), over=False)
            # what was made of this very file while its batch was arriving: the look at it, and its encode moved in here
            ready = ahead(prepare.take, source, taken, work / "out") if device else None
            kept = _triage(batch, source, taken, session, work, db, log, ready)
            if kept is None:
                continue
            use, fixed = kept                                            # the file to compress: a rebuilt one, or the one that came
            cid, name = new_id(), names.pop(0)
            prog = {"clip": name, "source": source, "step": "prepared" if ready else "compress", "done": i, "total": len(todo), "pct": None if ready else 0}
            db.set_batch(batch, progress=prog)
            log(f"{batch}: {source} -> {session}/{cid}.mp4 ({name})")
            part = work / "out" / f"{cid}.mp4"                           # not under videos/ until whole: the scan would take it

            def pct(x, prog=prog):
                prog["pct"] = round(x * 100)
                db.set_batch(batch, progress=prog)

            def clocking(prog=prog):
                tick = {**prog, "step": "clock", "pct": 0}       # the step's own count: reading the OSD takes minutes
                db.set_batch(batch, progress=tick)

                def read(x):
                    at = round(x * 100)
                    if at != tick["pct"]:
                        tick["pct"] = at
                        try:     # fix_clock takes any exception for an OSD it cannot read: a failed progress write is not one
                            db.set_batch(batch, progress=tick)
                        except Exception:  # noqa: BLE001  (a database locked past its timeout: the next write tries again)
                            pass
                return read
            try:
                if ready:
                    os.rename(ready["clip"], part)
                    made = ready
                    log(f"{batch}: {name}: prepared ahead")
                    if made["timescale"]:       # what the clock step said when it was prepared, said here: this is the batch's log
                        log(f"{batch}: {clock.retimed(part.name, made['timescale'], made['encoded'])}")
                else:
                    made = _encoded(use, part, lambda m: log(f"{batch}: {m}"), pct, clocking)
                k = made["timescale"]
                if os.geteuid() == 0:
                    os.chown(part, 0, 0)
                at()                                                     # the encode took minutes
                db.record_ingested(
                    batch, source, session, part.name, name, made["duration"], made["codec"], repair=fixed, said=said, cuts=made["kept"], timescale=k,
                    original=str((ORIGINALS_DIR / session / f"{cid}{src.suffix.lower()}").relative_to(DATA_DIR)),
                    original_until=(now() + timedelta(days=ORIGINAL_DAYS)).isoformat() if made["verified"] else None)
            except Exception:
                part.unlink(missing_ok=True)
                if use != taken:
                    use.unlink(missing_ok=True)
                if not os.path.lexists(src):
                    os.rename(taken, src)           # back into the batch: the retry takes it again (or a good copy put over it)
                raise
            at()                                                         # its record goes along with a rename: so do its files
            orig, dst = ORIGINALS_DIR / session / f"{cid}{src.suffix.lower()}", VIDEOS_DIR / session / part.name
            into()
            _place(taken, part, dst, orig)                              # the original as it came, a rebuilt clip's too
            if use != taken:
                use.unlink(missing_ok=True)
            if not k:
                # the reading was taken on the encode (ahead: where it was made): automatch reuses it there
                osd.carry_reading(ready["read"] if ready else part, dst)
            if not made["verified"]:
                log(f"{batch}: {name}: compressed clip is {made['encoded']} s, kept stretches add up to {sum(e - s for s, e in made['kept']):.1f} s: original kept")
            imported.append(dst.name)
            # its arms to see while the next clip compresses: the clip alone, bounded by the matches before it
            if db.load(session)["blackbox"]:
                decode.join()
                db.set_batch(batch, progress={**prog, "step": "automatch", "done": i + 1, "pct": None})
                _automatch(batch, session, [dst.name], db, log)
                early[dst.name] = _matches_of(db.load(session), dst.name)
        _tidy(work)
        decode.join()
        _say_stopped(batch, attached, log)
        at()
        # this batch's clips, and with a log: every clip of the session without a match yet (the log may come in a
        # batch of its own after its clips, as on 2026-10-14; a clip already matched keeps its matches)
        now_in = db.load(session)
        matched = {m["video"] for m in now_in["matches"]}
        to_match = [v["file"] for v in now_in["videos"] if v["file"] in imported
                    or (attached and v["file"] not in matched and not v.get("missing_since"))]
        # the early matches were each clip bounded by the ones before it; the whole plan replaces them, but not on a
        # clip whose matches changed since (set by hand in the player meanwhile): those are the pilot's
        replaced = [c for c, ms in early.items() if ms and _matches_of(now_in, c) == ms]
        for c in replaced:
            db.unmatch(session, c)
        db.set_batch(batch, progress={"step": "automatch", "clips": len(to_match)})
        rc = None
        if to_match and now_in["blackbox"]:  # in one run: the clips are planned together, not each bounded by the last (#26)
            rc = _automatch(batch, session, to_match, db, log)
            if rc:
                # a run that failed replaces nothing: a clip it left with no match has its early matches back
                after = db.load(session)
                back = [c for c in replaced if not _matches_of(after, c)]
                for c in back:
                    for bbl, arm, offset, note in early[c]:
                        db.add_match_if_attached(session, c, bbl, arm, offset, note)
                if back:
                    names = {v["file"]: v.get("name") or v["file"] for v in after["videos"]}
                    log(f"{batch}: the early matches put back: {', '.join(names.get(c, c) for c in back)}")
        # what the batch brought, over every run, as the record reads it: a retry with nothing left to do still names the clips
        result = db.batch(batch)["result"] or {"clips": [], "logs": []}
        if rc:                               # the batch says its automatch failed (the log has the child's own words)
            result["automatch"] = f"exit {rc}"
        if device:
            ahead(prepare.clear)             # taken or not: nothing looks for it any more (a batch that failed keeps it for its retry)
        # done is said while the batch's folder and its marker are still in the inbox: a write that fails here leaves
        # what a run looks for (pending), and the retry of the failed batch finds one with nothing left to take and
        # says it then. The other way round, a batch that had let go of its folder and then failed to say done was
        # taken up by no run again: pending for good, its clips on their way for good
        db.set_batch(batch, status="done", finished_at=now().isoformat(), progress=None, result=result)
        _let_go(d, batch, log)
        return {"batch": batch, "session": session, "clips": imported, "logs": attached, "short": result.get("short", [])}
    except Exception as e:  # noqa: BLE001
        _tidy(work)
        db.set_batch(batch, status="failed", finished_at=now().isoformat(), error=f"{type(e).__name__}: {e}")
        raise


def _let_go(d: Path, batch: str, log) -> None:
    """A done batch's marker and sidecar out of the inbox, and its folder when nothing else is in it. The batch is
    done by now, so whatever keeps this from happening is said and changes nothing: a done batch whose folder stays
    is taken up by no run (pending), and its id stays taken."""
    try:
        for f in intake.batch_entries(d):
            if f.name.startswith(".") or f.name == "import.json":
                f.unlink()
        if not any(d.iterdir()):
            d.rmdir()
    except Exception as e:  # noqa: BLE001  (the disk, something in the folder that is no plain file: none undoes a done batch)
        log(f"{batch}: done; its folder in the inbox could not be cleared ({type(e).__name__}: {e})")


def _look(clip: Path, source: str, rebuilt: Path) -> dict:
    """What a clip is, by ffprobe: {length, repair: None}; one it cannot read, rebuilt into `rebuilt` when it is a
    recording that never finished: {length, repair: how}; one that cannot be: {error: what ffprobe said and why
    not}. Nothing but `rebuilt` is written. A failure a later try may not meet (ffprobe or the rebuild's ffmpeg
    killed or never started, the server's memory, its disk: video.no_word_on_the_file) is raised, as it is no word
    on the clip (_not_looked_at)."""
    try:
        try:
            return {"length": video.probe(clip)["duration"], "repair": None}
        except video.Unreadable as e:
            e.stderr = (e.stderr or "").replace(str(clip), source)    # by the clip's own name, never the server's folders,
            said = str(e)                                             # before its lines are cut to length
            try:
                r = repair.rebuild(clip, rebuilt)
            except repair.NotRepairable as why:
                return {"error": f"{said} ({why})"}
            return {"length": r["duration"], "repair": repair.said(r)}
    except video.Failed as e:
        raise _not_looked_at(e, source, (e.stderr or "").replace(str(rebuilt), source).replace(str(clip), source))


def _not_looked_at(e: video.Failed, source: str, said: str) -> video.Failed:
    """`e` as a batch's error says it: what it means for the clip first, by the clip's name, and after it the last of
    the tool's own words. In that order because a device is told the start of a long error only (drop._public)."""
    e.stderr = "\n".join([f"{source}: {NOT_LOOKED_AT}", *[x for x in said.splitlines() if x.strip()][-2:]])
    return e


def _sure(clip: Path, source: str, rebuilt: Path, first: dict) -> dict:
    """The check of a look that would set a clip aside, as unreadable or as too short: the look again, when it holds.

    ffprobe names the server's trouble only when its first read fails. A read that fails later comes out as words on
    the data, or as an answer with a wrong length, and a good clip would go into the trash on that, its batch done.
    So before that is done the server reads the file whole itself: a disk that does not give the bytes says so
    there. And it looks a second time, asking ffprobe anew: a failure that passed gives another word then. Either
    is no word on the clip, and raised like one (_look). What the first look left for a later one to read is
    dropped before anything else, so that no try after this one starts from it."""
    video.forget(clip)
    try:
        with open(clip, "rb") as f:
            while f.read(1 << 20):
                pass
    except OSError as e:
        why = f"{source}: {os.strerror(e.errno) if e.errno else type(e).__name__}, as the server read the file whole"
        raise _not_looked_at(video.Failed(0, "the server's read"), source, why) from None
    second = _look(clip, source, rebuilt)
    if _word(second) != _word(first):
        why = f"{source}: two looks at it said two things: {_word(first, True)}, then {_word(second, True)}"
        raise _not_looked_at(video.Failed(0, "ffprobe"), source, why)
    return second


def _word(seen: dict, said: bool = False) -> str:
    """What a look means for the clip: it cannot be read, it is too short to keep, or it is kept. `said`: with its length."""
    if "error" in seen:
        return "cannot be read"
    return ("too short" if seen["length"] < SHORT_CLIP else "kept") + (f" ({seen['length']} s)" if said else "")


def _encoded(use: Path, part: Path, log, pct=None, clocking=None) -> dict:
    """A clip's encode made at `part` and its clock set right: {kept, codec, verified, encoded: the encode's
    length, duration: the clip's as it is left, timescale: what it was re-timed by or None}. `pct` hears how far
    the compression is; `clocking` is asked, once that is done, for what hears how far the OSD's reading is."""
    res = encode.compress(use, part, pct)
    # the clock on the encode, before the clip is recorded: a crash here is redone by the retry
    k = clock.fix_clock(part, res["kept"], log, clocking() if clocking else None)
    k = None if k in (None, 1.0) else k
    return {"kept": res["kept"], "codec": res["codec"], "verified": res["verified"], "encoded": res["duration"],
            "duration": video.probe(part)["duration"] if k else res["duration"], "timescale": k}


def _triage(batch: str, source: str, taken: Path, session: str, work: Path, db, log, seen: dict | None = None) -> tuple[Path, str | None] | None:
    """What a clip goes on as: (the file to compress, how it was rebuilt or None), or None when it went into the
    trash. One ffprobe cannot read is rebuilt when it is a recording that never finished, and set aside into broken/
    with what ffprobe said when it cannot be; one under SHORT_CLIP seconds goes into short/ (a rebuilt one as
    rebuilt: it plays there and can come back, the DVR's bytes go). Either word is checked before it is acted on
    (_sure). `seen`: the look at it, when that was taken ahead (prepare.take: only of a clip that is kept)."""
    use = taken
    if seen is None:
        seen = _look(taken, source, work / "repaired" / source)
        if _word(seen) != "kept":            # into the trash on this word: checked first
            seen = _sure(taken, source, work / "repaired" / source, seen)
        if seen.get("repair"):
            use = work / "repaired" / source
    if "error" in seen:
        _bin(batch, source, taken, session, None, db, log, error=seen["error"])
        return None
    fixed, length = seen["repair"], seen["length"]
    if fixed:
        log(f"{batch}: {source}: {fixed}")
    if length < SHORT_CLIP:
        if fixed:
            os.replace(use, taken)
        _bin(batch, source, taken, session, length, db, log, repair=fixed)
        return None
    return use, fixed


def _bin(batch: str, source: str, taken: Path, session: str, length: float | None, db, log, error: str | None = None,
         repair: str | None = None) -> None:
    """A clip too short to keep (into short/) or, with `error`, one that cannot be read (into broken/) noted as the
    batch's, then moved into trash/<today>/<session>/ under the name it came in with (a second one by that name
    beside it). The note first, as a clip's row comes before its files: a retry finds a noted clip still staged
    and moves it then, without looking at it again."""
    dst = _unique(DATA_DIR / "trash" / now().date().isoformat() / session / ("broken" if error else "short") / source)
    db.add_batch_clip(batch, source, "", session, trash=str(dst.relative_to(DATA_DIR)), length=length, error=error, repair=repair)
    db.forget_bin([str(dst.relative_to(DATA_DIR))])     # a clip brought back from this place before: its asking is not this one's
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.rename(taken, dst)
    why = f"cannot be read ({error})" if error else f"{'?' if length is None else f'{length:.1f}'} s, under {SHORT_CLIP} s"
    log(f"{batch}: {source}: {why}: into {dst.relative_to(DATA_DIR)}")


def pending() -> list[str]:
    """Batch dirs with a .done marker that are pending (a failed one waits for a retry, which sets it pending)."""
    return [b["id"] for b in list_inbox(staged=False) if b.get("status") == "pending" and (INBOX_DIR / b["id"] / ".done").exists()]


# ---- housekeeping ---------------------------------------------------------------------------------------------------

def cleanup_originals(log=print) -> list[str]:
    """Delete originals past their retention date (and clear the fields)."""
    db = sessions.store()
    gone = []
    for session, file, original in db.expired_originals(now().isoformat()):
        p = DATA_DIR / original
        if p.exists():
            p.unlink()
        db.set_video_fields(session, file, original=None, original_until=None)
        gone.append(original)
        log(f"original removed: {original}")
    return gone
