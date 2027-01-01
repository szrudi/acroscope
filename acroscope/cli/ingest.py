"""Phase 1's commands: inbox, ingest, prepare, recut, and the devices that may hand a batch in through the drop.
"""
import math
import sys
from datetime import datetime

from .. import ingest
from ..ingest import prepare, recut, trash
from ..store import sessions
from .common import _session, out


def _span(seconds: float, up: bool = False) -> str:
    """A stretch of time in the unit that says it: 12 min, 3 h, 2 days. Whole units, the one begun counted with `up`."""
    for unit, name in ((86400, "day"), (3600, "h"), (60, "min")):
        if seconds >= unit or name == "min":
            n = max(1, math.ceil(seconds / unit) if up else int(seconds // unit))
            return f"{n} {name}{'s' if name == 'day' and n != 1 else ''}"


def _uploading(b: dict) -> str:
    """The line of a batch a device is still sending: its files whole of its files declared, the bytes here of the
    bytes declared in the unit of the whole, whose it is, the file arriving and the session its sidecar plans. With
    no file arriving for a minute: for how long nothing came, and from a day on, when the batch is dropped."""
    unit, name = (1e9, "GB") if b["declared"] >= 1e9 else (1e6, "MB") if b["declared"] >= 1e6 else (1e3, "kB")
    c = b.get("current")
    now = f"  {c['name']} {c['bytes'] * 100 // c['declared']}%" if c else ""
    plan = f"  -> {b['planned']} (planned)" if b.get("planned") else ""
    wait = ""
    if not c and b["quiet"] >= 60:
        left = (datetime.fromisoformat(b["expires"]) - datetime.fromisoformat(b["last"])).total_seconds() - b["quiet"]
        wait = f"  (nothing for {_span(b['quiet'])}"
        if b["quiet"] >= 86400:
            wait += f", dropped in {_span(left, up=True)}" if left > 0 else ", dropped by the next housekeeping"
        wait += ")"
    return (f"  {b['id']:30} {b['status']:9} {b['complete']} of {b['files']} files  {b['bytes'] / unit:.1f} of {b['declared'] / unit:.1f} {name}"
            f"  from {b.get('device_name') or b['device']}{now}{plan}{wait}")


def cmd_inbox(a):
    rows = ingest.list_inbox()
    if a.json:
        return out(rows)
    if not rows:
        return print(f"inbox empty ({ingest.INBOX_DIR})")
    for b in rows:
        if b["status"] == "uploading":       # not in the inbox yet: what has arrived of it
            print(_uploading(b))
            continue
        extra = f"  -> {b['session']}" + (f" ({b['place']})" if b.get("place") else "") if b.get("session") else ""       # the place: its key may say nothing of it
        prog = b.get("progress") or {}
        pct = "" if prog.get("pct") is None else prog["pct"]         # none to show: a clip that was prepared ahead
        p = f"  {prog.get('step', '')} {prog.get('clip', '')} {pct}%".rstrip(" %") if prog else ""
        r = b.get("result") or {}
        since = "".join(f", {len(r[k])} {w}" for k, w in (("gone", "deleted"), ("short", "too short"), ("broken", "unreadable"), ("repaired", "repaired")) if r.get(k))
        err = f"  ERROR {b['error']}" if b.get("error") else ""
        again = f"  (tried again after: {b['retried']})" if b.get("retried") else ""
        print(f"  {b['id']:30} {b['status']:9} {b.get('clips', '?'):>3} clips {b.get('logs', '?'):>2} logs{since}{extra}{p}{err}{again}")


def cmd_ingest(a):
    if sessions.remote():
        sys.exit("ingest runs where the data is: on the server (unset ACROSCOPE_URL there)")
    batches = a.batches or ingest.pending()
    if not batches:
        return print("nothing to ingest")
    failed = 0
    for b in batches:
        try:
            out(ingest.process_batch(b, log=lambda m: print(m, file=sys.stderr)))
        except Exception as e:  # noqa: BLE001
            print(f"{b}: FAILED {type(e).__name__}: {e}", file=sys.stderr)
            failed += 1
    if failed:
        sys.exit(1)


def cmd_prepare(a):
    if sessions.remote():
        sys.exit("prepare runs where the data is: on the server (unset ACROSCOPE_URL there)")
    # what the work says of itself as it goes only for someone at a terminal: the server's child has the server's log
    # for its stderr, and how many segments a staged log has is its device's to choose. There it says what failed, once.
    progress = (lambda m: print(m, file=sys.stderr)) if sys.stderr.isatty() else None
    try:
        rec = prepare.prepare(a.device, a.batch, a.name, progress=progress)
    except prepare.NoRoom as e:              # by its exit to the server's turn, which starts it again; in words to its log
        twice = isinstance(e, prepare.NoRoomTwice)
        held = "its disk is short of the room for its rebuild and its encode" if twice else "its disk is short of room"
        print(f"prepare {a.batch}/{a.name}: held back, {held}", file=sys.stderr)
        out({"batch": a.batch, "name": a.name, "prepared": False, "held": held})
        sys.exit(prepare.HELD_BACK_TWICE if twice else prepare.HELD_BACK)
    if rec and "error" in rec:               # into the server's log: ingest will do the work, and this is why it was not done ahead
        print(f"prepare {a.batch}/{a.name}: {rec['error']}", file=sys.stderr)
    out({"batch": a.batch, "name": a.name, "prepared": bool(rec and "error" not in rec)} | ({"error": rec["error"]} if rec and "error" in rec else {}))


def cmd_devices(a):
    if a.action == "add":
        if not a.arg:
            sys.exit("devices add <name>")
        d = sessions.store().add_device(a.arg)
        print("the token is shown this once: the app is paired with the server's address and this token", file=sys.stderr)
        return out(d)
    if a.action == "revoke":
        if not a.arg:
            sys.exit("devices revoke <id>")
        return out({"revoked": ingest.drop.revoke(a.arg)})
    rows = sessions.store().devices()
    if a.json:
        return out(rows)
    if not rows:
        return print("no device paired (acroscope devices add <name>, or the configuration page's devices tab)")
    for d in rows:
        state = f"revoked {d['revoked_at'][:10]}" if d["revoked_at"] else "paired"
        seen = f"last seen {d['last_seen_at'][:10]}" if d["last_seen_at"] else "not seen yet"
        print(f"  {d['id']:12} {state:18} {d['name']}  (since {d['created_at'][:10]}, {seen})")


def _size(n: int) -> str:
    """A file's size as the bin says it: 812 kB, 12.4 MB, 340 MB, 1.2 GB."""
    if n >= 1e9:
        return f"{n / 1e9:.1f} GB"
    if n >= 1e6:
        return f"{n / 1e6:.1f} MB" if n < 1e8 else f"{n / 1e6:.0f} MB"
    return f"{max(1, round(n / 1e3))} kB"


def cmd_bin(a):
    if a.action == "restore":
        if not a.item:
            sys.exit("bin restore <id> [--to <session>] [--now]")
        if not a.now:
            return out(trash.ask_back(a.item, a.to))
        if sessions.remote():
            sys.exit("bin restore --now runs where the data is, in the server's own turn (without --now it asks)")
        return out(trash.bring_back(a.item, a.to, log=lambda m: print(m, file=sys.stderr)))
    rows = trash.items()
    if a.json:
        return out(rows)
    if not rows:
        return print("the bin is empty")
    for it in rows:
        if it["kind"] == "short":
            length = '?' if it['length'] is None else f"{it['length']:.1f}"
            why = f"too short ({length} s), batch {it['batch']}"
        elif it["kind"] == "broken":
            why = f"unreadable ({it['why'] or '?'}), batch {it['batch']}"
        elif it["kind"] == "session":
            n = lambda k, w: f"{k} {w}{'' if k == 1 else 's'}"
            why = f"session deleted, {n(it['clips'], 'clip')} and {n(it['logs'], 'log')}, with {it['moments']} moments and {it['matches']} matches"
        else:
            why = f"deleted, with {it['moments']} moments and {it['matches']} matches"
        left = "last day" if not it["left"] else f"{it['left']} day{'' if it['left'] == 1 else 's'} left"
        state = f"  ERROR {it['error']}" if it.get("error") else "  (asked back)" if it.get("asked") else ""
        place = f" ({it['place']})" if it.get("place") else ""             # the place: a session's key may say nothing of it
        print(f"{'    ' if it.get('of') else ''}  {it['id']}  {it['name']} ({_size(it['size'])}) {why} -> {it['session']}{place}  {left}{state}")


def cmd_recut(a):
    out(recut.recut(_session(a.session), a.clip, log=lambda m: print(m, file=sys.stderr)))


def add(sp) -> None:
    """This group's subcommands."""
    p = sp.add_parser("inbox", help="the batches in inbox/ and their status"); p.add_argument("--json", action="store_true"); p.set_defaults(f=cmd_inbox)
    p = sp.add_parser("ingest", help="consume inbox batches now (all pending ones, or the named ones); the server does this on its own")
    p.add_argument("batches", nargs="*"); p.set_defaults(f=cmd_ingest)
    p = sp.add_parser("prepare", help="prepare a file a device has staged, ahead of its batch's commit (a log decoded, a clip compressed and its clock read); the server does this on its own")
    p.add_argument("device"); p.add_argument("batch"); p.add_argument("name"); p.set_defaults(f=cmd_prepare)
    p = sp.add_parser("bin", help="the bin: the clips in trash/ (deleted, or too short to keep), why and for how long; restore <id> asks one back, "
                                  "and the server brings it in on its next turn")
    p.add_argument("action", nargs="?", choices=["restore"]); p.add_argument("item", nargs="?")
    p.add_argument("--to", help="the session a clip comes back into (else the one it went from, or its batch's)")
    p.add_argument("--now", action="store_true", help="bring it back here and now: what the server's turn runs (beside a batch "
                                                       "being ingested it could take a number the batch is about to)")
    p.add_argument("--json", action="store_true"); p.set_defaults(f=cmd_bin)
    p = sp.add_parser("recut", help="compress a clip again from its kept original (a cut that took real footage); its moments and matches move with it")
    p.add_argument("session"); p.add_argument("clip"); p.set_defaults(f=cmd_recut)
    p = sp.add_parser("devices", help="the devices that may upload through the drop: list them, add <name> (prints its token, once), revoke <id>")
    p.add_argument("action", nargs="?", choices=["add", "revoke"]); p.add_argument("arg", nargs="?"); p.add_argument("--json", action="store_true")
    p.set_defaults(f=cmd_devices)
