"""The matcher replayed on recorded input: a change to matching tried on every real clip, before any deploy.

    python tests/match_replay.py record                  what automatch reads, from the server onto the tape
    python tests/match_replay.py run [--against REF]     this checkout's automatch over the tape, compared
    python tests/match_replay.py diff A.json B.json      two results compared

The tape (ACROSCOPE_REPLAY, else ~/.cache/acroscope-replay) is raw input and nothing the matcher made of it: every
session as stored (its clips, its logs, its matches), every attached log's arm index, every clip's timer readings
frame by frame, and of each OSD layout whether it counts a total alone. It names real sessions, so it stays out of
the repo. `record` only reads: the store's sessions, and the `arms` and `osd` commands on the server.

`run` loads the tape's sessions into a scratch database without their matches (`--keep-hand`: with the ones set by
hand), hands the real `automatch.run` the recorded readings and indexes in place of the clips and the logs, day by
day, and compares what it writes: with the stored matches, or with the same replay of another commit's package
(`--against origin/main`). Everything from the readings on is this checkout's: the runs, the boots, the session
plan, the pairing.

What it cannot say: anything about reading digits off a frame or decoding a log (the tape starts after both: a
tape taken by another reader or decoder version is named as stale), the rule that reads the flash filling up (the
STATS screens are not on the tape: those sessions are named), and what ingest did batch by batch (a session is
replayed whole).
"""
import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
PACKAGE_ENV = "ACROSCOPE_REPLAY_PACKAGE"       # a child's: the folder holding the `acroscope` package to replay
TAPE_VERSION = 1
READS = ("arms", "osd")                        # the commands record runs on the server: both only read
AUTOMATCH_NOTES = ("osd automatch:", "derived from the boot's fit")     # how automatch's own matches begin their note


def tape_dir() -> Path:
    return Path(os.environ.get("ACROSCOPE_REPLAY") or Path.home() / ".cache" / "acroscope-replay")


def _plain(name) -> str:
    """A session, a clip or a log as one path segment: the names come from a server's answers."""
    if not isinstance(name, str) or not name or name in (".", "..") or any(c in name for c in "/\\\0"):
        raise ValueError(f"{name!r}: not a plain name")
    return name


class Tape:
    """The recorded input, a folder: tape.json, layouts.json, sessions/<session>.json, logs/<log>.json,
    osd/<session>/<clip>.json."""

    def __init__(self, root):
        self.root = Path(root)

    def _read(self, *parts):
        p = self.root.joinpath(*parts)
        return json.loads(p.read_text()) if p.is_file() else None

    def _write(self, doc, *parts) -> None:
        p = self.root.joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        part = p.with_name(p.name + ".part")
        part.write_text(json.dumps(doc))
        part.replace(p)

    def meta(self) -> dict:
        return self._read("tape.json") or {}

    def put_meta(self, doc: dict) -> None:
        self._write({"v": TAPE_VERSION, **doc}, "tape.json")

    def layouts(self) -> dict:
        return self._read("layouts.json") or {}

    def put_layouts(self, doc: dict) -> None:
        self._write(doc, "layouts.json")

    def sessions(self) -> list[dict]:
        d = self.root / "sessions"
        return sorted((json.loads(p.read_text()) for p in d.glob("*.json")), key=lambda s: s["session"]) if d.is_dir() else []

    def session(self, name: str) -> dict | None:
        return self._read("sessions", _plain(name) + ".json")

    def put_session(self, s: dict) -> None:
        self._write(s, "sessions", _plain(s["session"]) + ".json")

    def drop_session(self, name: str) -> None:
        (self.root / "sessions" / (_plain(name) + ".json")).unlink(missing_ok=True)
        shutil.rmtree(self.root / "osd" / name, ignore_errors=True)

    def logs(self) -> list[dict]:
        d = self.root / "logs"
        return [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))] if d.is_dir() else []

    def log(self, bbl: str) -> dict | None:
        return self._read("logs", _plain(bbl) + ".json")

    def put_log(self, idx: dict, name: str | None = None) -> None:
        self._write(idx, "logs", _plain(name or idx["file"]) + ".json")

    def _taken(self, session: str, file: str) -> dict | None:
        return self._read("osd", _plain(session), _plain(file) + ".json")

    def reading(self, session: str, file: str) -> dict | None:
        """A clip's timers as the reader gave them: {layout, rows}."""
        d = self._taken(session, file)
        return d["reading"] if d else None

    def put_reading(self, session: str, file: str, duration, reading: dict) -> None:
        self._write({"duration": duration, "reading": reading}, "osd", _plain(session), _plain(file) + ".json")

    def drop_reading(self, session: str, file: str) -> None:
        (self.root / "osd" / _plain(session) / (_plain(file) + ".json")).unlink(missing_ok=True)

    def readings(self, session: str) -> list[str]:
        d = self.root / "osd" / _plain(session)
        return sorted(p.name[:-5] for p in d.glob("*.json")) if d.is_dir() else []


# ---- record ---------------------------------------------------------------------------------------------------

def _ask(store, *args):
    """What a reading command run on the server prints with --json. Nothing but READS: record changes nothing there."""
    if args[0] not in READS:
        raise ValueError(f"{args[0]}: record only reads ({', '.join(READS)})")
    r = store.cli([str(a) for a in args] + ["--json"])
    if r["code"] != 0:
        said = (r.get("stderr") or "").strip().splitlines()
        raise RuntimeError(said[-1] if said else f"exit {r['code']}")
    return json.loads(r["stdout"])


def _kept(s: dict) -> dict:
    """The part of a stored session the matcher reads. Its notes, its moments and its place stay where they are."""
    return {"session": s["session"], "date": s.get("date"),
            "videos": [{k: v[k] for k in ("file", "name", "duration", "codec", "missing_since", "cuts", "timescale") if v.get(k) is not None}
                       for v in s["videos"]],
            "blackbox": list(s["blackbox"]),
            "matches": [{k: m.get(k) for k in ("video", "bbl", "arm", "offset", "note")} for m in s["matches"]]}


def _finish(store, tape: Tape) -> list[str]:
    """What a replay needs to know of the readings on the tape: of each layout they name whether it counts a total
    alone (from the profiles as the server reads them, the pilot's own among them), and which reader took them.
    The layouts that do not derive on this machine, as lines for `failed`."""
    from acroscope.sources import osd
    seen = set()
    for s in tape.sessions():
        for f in tape.readings(s["session"]):
            layout = tape.reading(s["session"], f).get("layout")
            if isinstance(layout, str):
                seen.add(layout)
    row, was = store.setting("osd"), osd.PROFILE_SOURCE
    osd.PROFILE_SOURCE = (lambda: (row["value"], row["updated_at"])) if row else None
    try:
        known = osd.layouts(fresh=True)
    finally:
        osd.PROFILE_SOURCE = was
    tape.put_layouts({n: {"cumulative": bool(known[n]["cumulative"])} for n in sorted(seen) if n in known})
    tape.put_meta({"recorded": datetime.now(timezone.utc).isoformat(timespec="seconds"), "osd_version": osd.OSD_VERSION})
    return [f"layout {n}: not to be derived here (its font?): its clips will not replay" for n in sorted(seen - set(known))]


def record(store, tape: Tape, only: list[str] | None = None, fresh: bool = False, log=print) -> dict:
    """Bring the tape in line with the server behind `store`: every session again (its matches change), and the
    logs and readings the tape lacks (`fresh`: all of them again). A reading is taken again when its clip's duration
    changed (compressed again). A session gone from the server leaves the tape, unless `only` names the sessions to
    record. A reading the server has no longer cached is made again there, which takes about half the clip's length:
    the newest sessions go first, and a recording that is stopped goes on from there the next time.
    {sessions, logs, readings: how many were taken, failed: [what could not be]}."""
    names = sorted(s["session"] for s in store.sessions())
    if not names:
        raise ValueError("the server lists no sessions: nothing recorded, the tape is as it was")
    for s in only or []:
        if s not in names:
            raise ValueError(f"{s}: no such session on the server")
    said = {"sessions": 0, "logs": 0, "readings": 0, "failed": []}
    if not only:
        for s in tape.sessions():
            if s["session"] not in names:
                tape.drop_session(s["session"])
                log(f"{s['session']}: gone from the server, off the tape")
    asked = set()                                   # a log attached to two sessions is asked for once
    try:
        for name in sorted(only or names, reverse=True):       # the newest first: a recording cut short has the recent days
            s = _kept(store.load(name))
            tape.put_session(s)
            said["sessions"] += 1
            t0, took = time.monotonic(), 0
            for b in s["blackbox"]:
                if b in asked or (not fresh and tape.log(b) is not None):
                    continue
                asked.add(b)
                try:
                    tape.put_log(_ask(store, "arms", b), b)
                    said["logs"] += 1
                except (RuntimeError, json.JSONDecodeError) as e:
                    said["failed"].append(f"{b}: {e}")
            present = {v["file"] for v in s["videos"]}
            for f in tape.readings(name):
                if f not in present:
                    tape.drop_reading(name, f)
            for v in s["videos"]:
                if v.get("duration") is None or v.get("missing_since"):
                    continue                            # not probed yet, or gone: automatch has nothing to read there
                have = tape._taken(name, v["file"])
                if have and not fresh and have["duration"] == v["duration"]:
                    continue
                try:
                    tape.put_reading(name, v["file"], v["duration"], _ask(store, "osd", name, v["file"]))
                    said["readings"] += 1
                    took += 1
                except (RuntimeError, json.JSONDecodeError) as e:
                    tape.drop_reading(name, v["file"])  # an older reading of a clip that changed is no reading of it
                    said["failed"].append(f"{name} {v['file']}: {e}")
            if took:
                log(f"{name}: {took} readings in {time.monotonic() - t0:.0f} s")
    finally:                                        # cut short or not, the tape says what its readings need
        said["failed"] += _finish(store, tape)
    return said


# ---- replay ---------------------------------------------------------------------------------------------------

def _by_hand(m: dict) -> bool:
    return not (m.get("note") or "").startswith(AUTOMATCH_NOTES)


def _probed(s: dict) -> list[dict]:
    """The clips automatch goes through when it is given a session."""
    return [v for v in s["videos"] if v.get("duration")]


def stored(tape: Tape) -> dict:
    """The tape's own matches in a result's shape, each with whether it was set by hand: what a replay is compared
    with when nothing else is named."""
    out = {"code": "the stored matches", "sessions": {}}
    for s in tape.sessions():
        names = {v["file"]: v.get("name") or v["file"] for v in s["videos"]}
        clips = {v["file"]: {"name": names[v["file"]], "matches": []} for v in _probed(s)}
        for m in s["matches"]:
            c = clips.setdefault(m["video"], {"name": names.get(m["video"], m["video"]), "matches": []})
            c["matches"].append({"bbl": m["bbl"], "arm": m["arm"], "offset": m["offset"], "hand": _by_hand(m)})
        out["sessions"][s["session"]] = {"clips": clips}
    return out


def _stale(tape: Tape) -> list[str]:
    """Why the tape may no longer be what the server would give: it was taken by another reader, or decoder."""
    from acroscope.sources import blackbox, osd
    out = []
    v = tape.meta().get("osd_version")
    if v is not None and v != osd.OSD_VERSION:
        out.append(f"the readings are reader version {v}'s, this code reads as version {osd.OSD_VERSION}: "
                   "record --fresh once the server runs it")
    old = [i["file"] for i in tape.logs() if i.get("v") != blackbox.INDEX_VERSION]
    if old:
        out.append(f"{len(old)} logs were indexed by another decoder version than this code's {blackbox.INDEX_VERSION}: "
                   "record --fresh once the server runs it")
    return out


def _load(db, s: dict, matches: list[dict]) -> None:
    name = s["session"]
    db.ensure_session(name, s.get("date"))
    for v in s["videos"]:
        db.upsert_video(name, v["file"], v.get("duration"), v.get("codec"), v.get("missing_since"), name=v.get("name"))
        more = {k: v[k] for k in ("cuts", "timescale") if v.get(k) is not None}
        if more:
            db.set_video_fields(name, v["file"], **more)
    for m in matches:
        db.set_match(name, m["video"], m["bbl"], m["arm"], m["offset"], m.get("note") or "")
    db.set_blackbox(name, s["blackbox"])            # after the matches: a match attaches its log, this is the list as stored


@contextlib.contextmanager
def _seam(tape: Tape, db, clips: Path, missing: set):
    """automatch's ways to the store, the clips and the logs, turned to the scratch database and the tape."""
    from acroscope.sources import blackbox, osd
    from acroscope.store import sessions
    known, resolve = tape.layouts(), sessions.resolve_clip

    def index(name, *_, **__):
        idx = tape.log(Path(str(name)).name)
        if idx is None:
            missing.add(Path(str(name)).name)
            raise FileNotFoundError(f"{name}: not on the tape")
        return {**idx, "boots": blackbox.boots(idx.get("arms") or [])}      # this code's boots, not the decoder's of the day

    def timers(path, *_, **__):
        rt = tape.reading(path.parent.name, path.name)
        if rt is None:
            raise FileNotFoundError(f"{path.name}: no reading on the tape")
        return rt

    def layout(name):
        if not isinstance(name, str) or name not in known:
            raise ValueError(f"{name}: no such OSD layout on the tape")
        return known[name]

    with contextlib.ExitStack() as stack:
        for target, attr, new in ((sessions, "_store", db), (sessions, "SERVER_URL", ""),       # no server, whatever this machine names
                                  (sessions, "clip_path", lambda s, f: clips / s / resolve(s, f)),
                                  (blackbox, "index_bbl", index), (osd, "read_timers", timers), (osd, "_layout", layout),
                                  (osd, "read_stats", lambda path, runs, layout: [{} for _ in runs]),
                                  # no clip, no finer reading of a start: each keeps the recorded reading's (a package from before it has none)
                                  *([(osd, "fine_start", lambda *_: None)] if hasattr(osd, "fine_start") else [])):
            stack.enter_context(mock.patch.object(target, attr, new))
        if sessions.store() is not db:
            raise RuntimeError("the replay's store is not its scratch database")
        yield


def replay(tape: Tape, keep_hand: bool = False, only: list[str] | None = None) -> dict:
    """The tape's sessions through this code's automatch, written into a scratch database, in the order of their
    days (an arm another day's clip holds is taken, as on the server). Each begins without its stored matches, or
    with `keep_hand` with the ones set by hand. With `only`, those sessions alone, among the others as stored.
    {sessions: {name: {clips: {file: {name, matches: [{bbl, arm, offset, derived}], runs, ambiguous, error?}}}},
    missing_logs, without_stats, stale, package}."""
    import acroscope
    from acroscope.match import automatch
    from acroscope.store.db import Db
    every = tape.sessions()
    todo = [s["session"] for s in every if not only or s["session"] in only]
    out = {"code": None, "package": str(Path(acroscope.__file__).resolve().parent), "sessions": {}, "stale": _stale(tape)}
    missing: set = set()
    with tempfile.TemporaryDirectory() as tmp:
        db = Db(Path(tmp) / "replay.db")
        try:
            for s in every:
                _load(db, s, [m for m in s["matches"] if s["session"] not in todo or (keep_hand and _by_hand(m))])
            with _seam(tape, db, Path(tmp) / "clips", missing):
                for name in todo:
                    res = automatch.run(name, write=True, log=lambda m: None) or {"results": [], "errors": []}
                    after = db.load(name)
                    names = {v["file"]: v.get("name") or v["file"] for v in after["videos"]}
                    clips = {r["clip"]: {"name": r["name"], "runs": len(r["video_arms"]), "ambiguous": bool(r.get("ambiguous")), "matches": []}
                             for r in res["results"]}
                    for e in res["errors"]:
                        clips[e["clip"]] = {"name": names.get(e["clip"], e["clip"]), "matches": [], "error": e["error"]}
                    for m in after["matches"]:
                        c = clips.setdefault(m["video"], {"name": names.get(m["video"], m["video"]), "matches": []})
                        c["matches"].append({"bbl": m["bbl"], "arm": m["arm"], "offset": m["offset"],
                                             "derived": (m.get("note") or "").startswith(AUTOMATCH_NOTES[1])})
                    out["sessions"][name] = {"clips": clips}
        finally:
            db.c.close()
    out["missing_logs"] = sorted(missing)
    cut_off = {i["file"] for i in tape.logs() if i.get("arms") and i["arms"][-1].get("truncated")}
    out["without_stats"] = [s["session"] for s in every if s["session"] in todo and cut_off & set(s["blackbox"])]
    return out


def replay_at(ref: str, tape: Tape, keep_hand: bool = False, only: list[str] | None = None) -> dict:
    """The same replay by the `acroscope` package of another commit: exported into a scratch folder and run in a
    child, so nothing of this checkout's package is in it. The harness is this file either way."""
    if ref.startswith("-"):
        raise ValueError(f"{ref}: not a commit")
    with tempfile.TemporaryDirectory() as tmp:
        got = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", ref, "acroscope"], capture_output=True)
        if got.returncode:
            raise ValueError(f"{ref}: {got.stderr.decode(errors='replace').strip()}")
        with tarfile.open(fileobj=io.BytesIO(got.stdout)) as t:
            t.extractall(tmp, filter="data")
        out = Path(tmp) / "result.json"
        cmd = [sys.executable, str(Path(__file__).resolve()), "run", "--tape", str(tape.root), "--out", str(out), "--quiet"]
        cmd += ["--keep-hand"] if keep_hand else []
        cmd += [x for s in only or [] for x in ("--session", s)]
        r = subprocess.run(cmd, env={**os.environ, PACKAGE_ENV: tmp, "PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"the replay of {ref} failed: {r.stderr.strip()[-2000:]}")
        res = json.loads(out.read_text())
    res["code"] = ref
    return res


# ---- compare --------------------------------------------------------------------------------------------------

def diff(was: dict, now: dict, tol: float = 0.3) -> dict:
    """Two results clip by clip: {clips, same, changed: [{session, clip, name, moved, gained, lost}], matches:
    {same, moved, gained, lost}, hand: {set, found}}. A match is the same when both hold the arm for the clip within
    `tol` seconds; `hand` counts the matches `was` marks as set by hand and how many of them `now` holds the same."""
    out = {"was": was.get("code"), "now": now.get("code"), "clips": 0, "same": 0, "changed": [],
           "matches": {"same": 0, "moved": 0, "gained": 0, "lost": 0}, "hand": {"set": 0, "found": 0}}
    for session in sorted(set(was["sessions"]) | set(now["sessions"])):
        a, b = (r["sessions"].get(session, {}).get("clips", {}) for r in (was, now))
        for clip in sorted(set(a) | set(b)):
            am, bm = ({(m["bbl"], m["arm"]): m for m in side.get(clip, {}).get("matches", [])} for side in (a, b))
            both = sorted(set(am) & set(bm))
            moved = [{"bbl": k[0], "arm": k[1], "was": am[k]["offset"], "now": bm[k]["offset"]}
                     for k in both if abs(am[k]["offset"] - bm[k]["offset"]) > tol]
            lost = [{"bbl": k[0], "arm": k[1], "was": am[k]["offset"], **({"hand": True} if am[k].get("hand") else {})}
                    for k in sorted(set(am) - set(bm))]
            gained = [{"bbl": k[0], "arm": k[1], "now": bm[k]["offset"]} for k in sorted(set(bm) - set(am))]
            out["clips"] += 1
            for key, n in (("same", len(both) - len(moved)), ("moved", len(moved)), ("gained", len(gained)), ("lost", len(lost))):
                out["matches"][key] += n
            hand = [k for k, m in am.items() if m.get("hand")]
            out["hand"]["set"] += len(hand)
            out["hand"]["found"] += sum(1 for k in hand if k in bm and abs(am[k]["offset"] - bm[k]["offset"]) <= tol)
            if moved or lost or gained:
                name = (b.get(clip) or a.get(clip) or {}).get("name") or clip
                out["changed"].append({"session": session, "clip": clip, "name": name, "moved": moved, "gained": gained, "lost": lost})
            else:
                out["same"] += 1
    return out


def summary(d: dict) -> str:
    m, h = d["matches"], d["hand"]
    return (f"{d['clips']} clips: {d['same']} the same, {len(d['changed'])} differ "
            f"(matches: {m['same']} the same, {m['moved']} moved, {m['gained']} more, {m['lost']} fewer)"
            + (f"; set by hand: {h['set']}, found again: {h['found']}" if h["set"] else ""))


def report(d: dict) -> list[str]:
    """A diff for a human: the summary, then a line for each clip that differs."""
    lines = [summary(d)]
    for c in d["changed"]:
        parts = [f"arm {m['arm']}: {m['was']:.2f} -> {m['now']:.2f}" for m in c["moved"]]
        parts += [f"+ arm {m['arm']} @ {m['now']:.2f}" for m in c["gained"]]
        parts += [f"- arm {m['arm']} @ {m['was']:.2f}" + (" (by hand)" if m.get("hand") else "") for m in c["lost"]]
        lines.append(f"{c['session']} {c['name']}   " + "   ".join(parts))
    return lines


# ---- the commands ---------------------------------------------------------------------------------------------

def _describe() -> str:
    try:
        r = subprocess.run(["git", "-C", str(REPO), "describe", "--always", "--dirty"], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else "this checkout"
    except OSError:
        return "this checkout"


def _only(result: dict, sessions: dict) -> dict:
    return {**result, "sessions": {k: v for k, v in result["sessions"].items() if k in sessions}}


def _cmd_record(a) -> None:
    from acroscope.store import sessions
    if not sessions.remote():
        sys.exit("record reads a server: name it in ACROSCOPE_URL or ~/.config/acroscope/url")
    tape, store, only = Tape(a.tape or tape_dir()), sessions.store(), a.session
    if a.since:
        only = sorted(set(only or []) | {s["session"] for s in store.sessions() if s["session"][:10] >= a.since})
        if not only:
            sys.exit(f"no session since {a.since}")
    said = record(store, tape, only=only, fresh=a.fresh, log=lambda m: print(m, flush=True))
    print(f"{said['sessions']} sessions, {said['logs']} logs and {said['readings']} readings taken onto {tape.root}")
    for f in said["failed"]:
        print(f"  not taken: {f}")


def _cmd_run(a) -> None:
    tape = Tape(a.tape or tape_dir())
    if not tape.sessions():
        sys.exit(f"{tape.root}: no tape here (record one first)")
    t0 = time.monotonic()
    now = replay(tape, keep_hand=a.keep_hand, only=a.session)
    now["code"] = _describe()
    if a.out:
        Path(a.out).write_text(json.dumps(now))
    if a.quiet:
        return
    clips = [c for s in now["sessions"].values() for c in s["clips"].values()]
    print(f"tape {tape.root}: {len(tape.sessions())} sessions, recorded {tape.meta().get('recorded', 'by hand')}")
    print(f"replayed by {now['code']}: {len(now['sessions'])} sessions, {len(clips)} clips in {time.monotonic() - t0:.0f} s")
    for line in now["stale"]:
        print(f"  stale: {line}")
    unread = [c for c in clips if c.get("error")]
    if unread:
        print(f"  {len(unread)} clips not matched for an error (the first: {unread[0]['name']}: {unread[0]['error']})")
    if now["missing_logs"]:
        print(f"  {len(now['missing_logs'])} attached logs are not on the tape")
    if now["without_stats"]:
        print(f"  the flash-full rule did not run (no STATS screens on the tape) in: {', '.join(now['without_stats'])}")
    was = _only(stored(tape), now["sessions"])
    if a.against:
        other = json.loads(Path(a.against).read_text()) if Path(a.against).is_file() else replay_at(a.against, tape, a.keep_hand, a.session)
        print(f"against {other['code']}:")
        for line in report(diff(_only(other, now["sessions"]), now, a.tol)):
            print(f"  {line}")
        print("against the stored matches:")
        print(f"  {other['code']}: {summary(diff(was, _only(other, now['sessions']), a.tol))}")
        print(f"  {now['code']}: {summary(diff(was, now, a.tol))}")
    else:
        print("against the stored matches:")
        for line in report(diff(was, now, a.tol)):
            print(f"  {line}")


def _cmd_diff(a) -> None:
    was, now = (json.loads(Path(p).read_text()) for p in (a.was, a.now))
    print(f"{now.get('code')} against {was.get('code')}:")
    for line in report(diff(was, now, a.tol)):
        print(f"  {line}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="match_replay", description="The matcher replayed on recorded input.")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="what automatch reads, from the server onto the tape (only reads there)")
    r.add_argument("--session", action="append", help="this session alone (repeatable); nothing leaves the tape")
    r.add_argument("--since", metavar="YYYY-MM-DD", help="the sessions from that day on; nothing leaves the tape")
    r.add_argument("--fresh", action="store_true", help="every log and reading again, not only what the tape lacks")
    r.set_defaults(f=_cmd_record)
    u = sub.add_parser("run", help="this checkout's automatch over the tape, compared with the stored matches")
    u.add_argument("--session", action="append", help="this session alone (repeatable), among the others as stored")
    u.add_argument("--keep-hand", action="store_true", help="begin with the matches set by hand, not with none")
    u.add_argument("--against", help="a commit (its package replayed too) or a result file to compare with")
    u.add_argument("--out", help="write the result here")
    u.add_argument("--quiet", action="store_true", help="print nothing")
    u.set_defaults(f=_cmd_run)
    d = sub.add_parser("diff", help="two results compared")
    d.add_argument("was")
    d.add_argument("now")
    d.set_defaults(f=_cmd_diff)
    for q in (r, u):
        q.add_argument("--tape", help="the tape's folder (ACROSCOPE_REPLAY, else ~/.cache/acroscope-replay)")
    for q in (u, d):
        q.add_argument("--tol", type=float, default=0.3, help="seconds two offsets may differ and be the same match (0.3)")
    a = p.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    # run by path, the first `acroscope` on the path is an installed one: this checkout's goes first, or the package
    # a parent exported for its child
    sys.path.insert(0, os.environ.get(PACKAGE_ENV) or str(REPO))
    main()
