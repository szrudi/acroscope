"""The server's child processes and its background. A client's CLI command (only the PROXIED ones, names checked: a
client names sessions, clips and logs, never a path here) runs in a child process, at once or as a job the client
polls. Decoding and the OSD reader are pure Python for seconds, so they run in a child too, never in a thread that
would hold the GIL against every request; ffprobe is a subprocess, so a thread is fine. And the background: the data
dir walked every SCAN_EVERY s, complete inbox batches ingested every INBOX_EVERY s and after them one staged file
prepared ahead of its commit, housekeeping once a day. (The OSD tab's look, osd_probe, runs its child from the
handler's module, beside the request checks it shares with it.)
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from .. import ingest
from ..ingest import drop, prepare, trash
from ..sources import blackbox
from ..store import sessions


_busy: set[str] = set()          # blackbox files being decoded / sessions being probed right now
_busy_lock = threading.Lock()
SCAN_EVERY = 300                 # seconds between background walks of the data dir
# CLI commands a client may run here (they need the clips, the logs or the cache, which only the server has);
# each runs in a child process, so the reader's pure-Python work never holds this process's GIL
PROXIED = {"arms", "decode", "metrics", "events", "tricks", "frame", "sheet", "osd", "automatch", "tags", "sessions", "moments", "inbox", "match", "attach", "detach", "tag", "recut",
           "share", "unshare", "shares", "osd-profile", "bin"}        # osd-profile: `read` only (_check_proxied)
INBOX_EVERY = 20                 # seconds between looks at inbox/ for a complete batch


def _background(key: str, fn):
    """Run fn once in a thread, keyed so repeated requests don't start it twice."""
    with _busy_lock:
        if key in _busy:
            return
        _busy.add(key)

    def run():
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"background {key}: {type(e).__name__}: {e}")
        finally:
            with _busy_lock:
                _busy.discard(key)
    threading.Thread(target=run, name=key, daemon=True).start()


def _cli(*args: str, said: bool = False, timeout: float | None = None) -> int:
    """Run an acroscope CLI command in a child process. Decoding is pure Python and would hold the GIL for
    30 s per file inside this server; a child process keeps requests responsive and uses another core. With
    `said`, what the child says on stderr goes into the server's log. Its exit code. With `timeout`, a child still
    running after that many seconds is killed, and subprocess.TimeoutExpired raised."""
    return _run([sys.executable, "-m", "acroscope.cli", *args], said, timeout)


def _run(cmd: list[str], said: bool = False, timeout: float | None = None) -> int:
    """_cli's child. One with a `timeout` runs in a session of its own, so that past its time it is stopped with
    everything it started: ffmpeg is the child's child, and would go on compressing for nobody. It has a temp folder
    of its own too, gone when it has: one that is stopped removes nothing it left there (the no-signal analysis
    keeps its numbers in one). The folder's name is the server's: such paths go into a filter graph."""
    env = dict(os.environ, ACROSCOPE_URL="")      # the child writes the database directly, never through this server
    out = dict(stdout=subprocess.DEVNULL, stderr=None if said else subprocess.DEVNULL, env=env)
    if timeout is None:
        return subprocess.run(cmd, check=False, **out).returncode
    try:
        tmp = tempfile.mkdtemp(prefix="acroscope-child-")
    except OSError:                               # no room for it: the child runs with the system's, and says what it finds
        tmp = None
    try:
        p = subprocess.Popen(cmd, start_new_session=True, **dict(out, env=dict(env, TMPDIR=tmp) if tmp else env))
        try:
            return p.wait(timeout)
        except BaseException:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait()
            raise
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


FREE_TEXT = {"title", "note", "tags", "text"}   # a client's command may say anything here; every other value names something


def _check_proxied(args: list[str]) -> None:
    """Only PROXIED commands, and only names (sessions, clips, logs, times) where a value names something: a path
    would let a client point ffmpeg or the decoder at any file on this host. Free text (a moment's title, a note,
    tags) may hold a '/' ("725 deg/s", #32): the command is parsed with the CLI's own parser to tell which is which."""
    if not args or args[0] not in PROXIED:
        raise ValueError(f"not a command a client may run here: {args[:1]}")
    from .. import cli
    try:
        ns = cli.parser().parse_args(args)
    except SystemExit:                                   # argparse's own error (or --help): not a command to run
        raise ValueError(f"not a valid command: {' '.join(args)}") from None
    for k, v in vars(ns).items():
        if k in FREE_TEXT:
            continue
        for x in v if isinstance(v, list) else [v]:
            if isinstance(x, str) and "/" in x:
                raise ValueError("paths are not accepted here: name the session, the clip and the log instead")
    if args[0] == "tricks" and len(args) > 1 and args[1] in ("export", "import"):
        raise ValueError("tricks export/import read and write a file on the client: not through the server")
    if args[0] == "osd-profile" and getattr(ns, "what", None) != "read":
        raise ValueError("osd-profile: only `read` runs here (a profile is made from a dump and a font on the client)")
    if args[0] == "bin" and getattr(ns, "now", False):
        raise ValueError("bin restore --now runs in the server's own turn, not for a client: without --now it asks the clip back")


def run_cli(args: list[str], timeout: float = 1800) -> dict:
    """A client's CLI command, run here: {stdout, stderr, code}."""
    _check_proxied(args)
    env = dict(os.environ, ACROSCOPE_URL="", ACROSCOPE_NAMES_ONLY="1")   # and a bare name never means a file in our cwd
    r = subprocess.run([sys.executable, "-m", "acroscope.cli", *args], capture_output=True, text=True, env=env, timeout=timeout)
    return {"stdout": r.stdout, "stderr": r.stderr, "code": r.returncode}


# A client's command as a job: POST /api/cli with "async" answers {job} at once, GET /api/cli/<job> gives {done}
# until it has finished, then the result (once). An automatch over a whole session takes longer than any HTTP
# read timeout the client can sensibly wait on (#9). The child is a subprocess, so a thread is fine.
_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()
JOB_TIMEOUT = 3600               # seconds a job's child may run
JOB_KEEP = 3600                  # seconds a finished job nobody fetched is kept


def start_job(args: list[str]) -> str:
    """A new job, or the one already running the very same command (a player reloaded during its 🎯 presses it
    again: two `automatch --write` children on one session would race each other's matches)."""
    _check_proxied(args)
    jid = uuid.uuid4().hex[:12]
    now = time.time()
    with _jobs_lock:
        for k in [k for k, j in _jobs.items() if j["done"] and now - j["finished"] > JOB_KEEP]:
            del _jobs[k]
        same = next((k for k, j in _jobs.items() if not j["done"] and j["args"] == args), None)
        if same:
            return same
        _jobs[jid] = {"done": False, "args": args, "started": now}

    def run():
        try:
            r = run_cli(args, timeout=JOB_TIMEOUT)
        except Exception as e:  # noqa: BLE001  (the child timed out, ...)
            r = {"stdout": "", "stderr": f"{type(e).__name__}: {e}\n", "code": 1}
        with _jobs_lock:
            _jobs[jid] = {"done": True, "finished": time.time(), **r}
    threading.Thread(target=run, name=f"job:{jid}", daemon=True).start()
    return jid


def job(jid: str) -> dict | None:
    """{done: False, seconds} while running; the result once done (and the job is forgotten); None if unknown."""
    with _jobs_lock:
        j = _jobs.get(jid)
        if j is None:
            return None
        if not j["done"]:
            return {"done": False, "seconds": round(time.time() - j["started"])}
        del _jobs[jid]
    return {"done": True, "stdout": j["stdout"], "stderr": j["stderr"], "code": j["code"]}


def decode_async(bbl: str):
    _background(f"decode:{bbl}", lambda: _cli("arms", bbl))


def log_state(bbl: str) -> str:
    """"ready" when the log's arms are in the cache, "gone" when the log file is, else "decoding": the decode starts
    in a child, as a request thread must never decode (30 s with the GIL held freezes every other request)."""
    try:
        if blackbox.index_bbl(bbl, cached_only=True) is not None:
            return "ready"
    except FileNotFoundError:            # nothing to show, nothing to decode
        return "gone"
    decode_async(bbl)
    return "decoding"


def indexed(bbl: str) -> bool:
    return log_state(bbl) == "ready"


def probe_async(session: str):
    # ffprobe is a subprocess, so a thread is fine here (unlike decoding)
    _background(f"probe:{session}", lambda: sessions.refresh(session))


def scan_all(decode: bool = True) -> None:
    """Walk the data dir: register new session folders, refresh every session (new clips probed, gone clips marked
    missing), and decode blackbox files that are not in the cache yet (one child process at a time)."""
    if not sessions.session_dirs():
        print(f"scan: no clips in {sessions.VIDEOS_DIR} yet (if there should be: is the data dir mounted?)", flush=True)
        return
    for row in sessions.scan():
        try:
            s = sessions.refresh(row["session"])
        except Exception as e:  # noqa: BLE001
            print(f"scan {row['session']}: {type(e).__name__}: {e}", flush=True)
            continue
        if decode:
            for b in s["blackbox"]:
                if blackbox.index_bbl(b, cached_only=True) is None:
                    _cli("arms", b)


INTERRUPTED = "Interrupted: the server stopped during the run"


def first_start() -> None:
    """A batch a run left running when the server stopped (its child, gone with it) is failed, so it can be tried
    again. An empty database next to a data dir with the old session.json files: import them once."""
    if sessions.remote():
        return
    for b in sessions.store().fail_interrupted(INTERRUPTED):
        print(f"ingest {b}: {INTERRUPTED}", flush=True)
    drop.settle()                                   # what a preparation left that stopped with the server before this one
    if not sessions.store().sessions():
        done = sessions.import_json()
        if done:
            print(f"imported {len(done)} session file(s) into {sessions.store()}", flush=True)


BIN_STOPPED = "the run stopped before it was done"


def bring_back_asked() -> None:
    """The clips asked back out of the Bin, one at a time in a child, in ingest's turn: one may take the next number
    of its day, so none runs beside a batch. A child that ends without saying why (killed) leaves that said, and the
    clip waits to be asked again rather than being tried over and over; one asked again while it ran is tried again."""
    for it in trash.asked():
        print(f"bin: bringing back {it['name']}", flush=True)
        if _cli("bin", "restore", it["id"], "--now", said=True):
            sessions.store().bin_failed(it["path"], BIN_STOPPED, first=True, asked=it["asked"])


def ingest_pending() -> None:
    """One batch at a time, in a child process (ffmpeg, the decoder and the OSD reader live there); the clips asked
    back out of the Bin first (a Bin that cannot be read holds no batch back)."""
    try:
        bring_back_asked()
    except Exception as e:  # noqa: BLE001
        print(f"bin: {type(e).__name__}: {e}", flush=True)
    for b in ingest.pending():
        print(f"ingest {b}", flush=True)
        _cli("ingest", b, said=True)                # each clip as it goes, and a failure whole: the batch keeps only its last


PREPARE_TIMEOUT = 300            # seconds a staged log's decode may take: the loop waits for it, and so does every batch
PREPARE_MAX = 64 << 20           # bytes of a log that is decoded ahead: a much longer one would not be done in that
                                 # time (a flash dump is 16 MB and takes half a minute), and the decoder holds a log
                                 # in memory
PREPARE_CLIP_TIMEOUT = 2100      # and a staged clip's preparation, which takes about as long as the clip plays: past
                                 # the no-signal analysis' own two tries (encode.ANALYSIS_TIMEOUT), which then end by
                                 # themselves and say why
_prepared: set[tuple] = set()    # the staged files a prepare child was started for, each by its stamp
_no_room: set[bool] = set()      # a log (True) or a clip was held back for its disk being short of room: said once, not every turn
_twice: set[tuple] = set()       # the staged files a child held back though the turn saw room for them: asked twice their size
_SHORT = {True: "the cache's disk is short of room, no staged log is decoded ahead",
          False: "the data's disk is short of room, no staged clip is prepared ahead"}


def prepare_staged() -> bool:
    """One staged file that is here whole prepared in a child, before its batch is committed (ingest.prepare: a
    log decoded, a clip compressed and its clock read): one a turn, so a batch committed meanwhile waits for one
    file's work at most, and that no longer than PREPARE_TIMEOUT for a log, PREPARE_CLIP_TIMEOUT for a clip. True
    when a child ran and was not held back: the next file may be waiting, and the loop goes on without its pause.

    A log over PREPARE_MAX is not started on: said once, and ingest decodes it at the commit, as it decodes every
    log that was not prepared.

    A file is tried once. A child that took too long or did not end well is noted with the file (prepare.failed), so
    a server started later does not try it either; one that left nothing at all is not started again by this
    server. Ingest does the work anyway. A file is held back while its disk is short of room (the child asks too,
    and says so by its exit: the disk can fill between the two), and tried when there is room again; a log held
    back holds no clip back, nor a clip a log: they are on two disks. Whether a file was held back is the child's
    exit alone: after one that ended well the disk may be short for its own work's sake."""
    held = set()
    for f in prepare.waiting():
        key = (f["device"], f["batch"], f["name"], *f["stamp"])
        log = drop.is_log(f["name"])
        if key in _prepared or log in held:
            continue
        if log and f["stamp"][1] > PREPARE_MAX:
            _prepared.add(key)
            print(f"prepare {f['batch']}/{f['name']}: {f['stamp'][1]} bytes, over the {PREPARE_MAX} a log is decoded ahead up to: left to ingest", flush=True)
            continue
        if not prepare.room(f["name"], f["stamp"][1] * (2 if key in _twice else 1)):
            if log not in _no_room:
                print(f"prepare: {_SHORT[log]}", flush=True)
            _no_room.add(log)
            held.add(log)
            continue
        _no_room.discard(log)
        _prepared.add(key)
        print(f"prepare {f['batch']}/{f['name']}", flush=True)
        what, limit = ("the decode", PREPARE_TIMEOUT) if log else ("it", PREPARE_CLIP_TIMEOUT)
        try:
            code = _cli("prepare", f["device"], f["batch"], f["name"], said=True, timeout=limit)
            why = f"{what} ended with {code}" if code not in (0, prepare.HELD_BACK, prepare.HELD_BACK_TWICE) else None
        except subprocess.TimeoutExpired:
            why = f"{what} took over {limit} s"
        if why:
            print(f"prepare {f['batch']}/{f['name']}: {why}", flush=True)
            prepare.failed(f["device"], f["batch"], f["name"], f["stamp"], why)
        elif code:
            _prepared.discard(key)                  # the child found the disk short itself (or it filled under the
            if code == prepare.HELD_BACK_TWICE:     # work): held back, not tried, and the loop rests before it looks
                _twice.add(key)                     # again. A recording is rebuilt before it is compressed, twice the
            return False                            # clip in all, which only the child finds out: asked that from now on
        return True                                 # it ended well: tried, whatever room there is after its own work
    _no_room.intersection_update(held)              # what is held back no longer: the next time it is, is said
    return False


def inbox_turn() -> bool:
    """One look at what came in: the complete batches first, then what can be prepared of the ones still arriving,
    and after a file was prepared the complete batches again: one committed meanwhile does not wait a turn more.
    Neither's failure stops the other, or the loop. True when a file was prepared: the next may be waiting."""
    def step(what: str, do):
        try:
            return do()
        except Exception as e:  # noqa: BLE001
            print(f"{what}: {type(e).__name__}: {e}", flush=True)
    step("ingest", ingest_pending)
    if step("prepare", prepare_staged):
        step("ingest", ingest_pending)
        return True
    return False


def background_scans():
    """Every INBOX_EVERY s: ingest complete batches, prepare one staged file, and the next without that pause for as
    long as one was prepared. Every SCAN_EVERY s: walk the data dir. Once a day: originals past retention go, the
    database is backed up into the data dir."""
    def run():
        first_start()
        last_scan, last_day = 0.0, None
        while True:
            if time.time() - last_scan >= SCAN_EVERY:
                t = time.time()
                scan_all()
                print(f"scan done in {time.time() - t:.0f} s", flush=True)
                last_scan = time.time()
            busy = inbox_turn()
            day = time.strftime("%Y-%m-%d")
            if day != last_day:
                _cli("housekeeping", said=True)             # what it let go and what failed of it, in the server's log
                last_day = day
            if not busy:
                time.sleep(INBOX_EVERY)
    threading.Thread(target=run, name="scan", daemon=True).start()
