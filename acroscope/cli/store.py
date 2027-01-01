"""The store's commands: sessions, describe, places, place, refresh, scan, purge, import-json, session (rename, date,
move, merge, delete) and housekeeping.
"""
import sys
from pathlib import Path

from .. import ingest, share
from ..ingest import fingerprints, trash
from ..sources import blackbox, video
from ..store import edits, sessions, upkeep
from ..config import DATA_DIR
from .common import _segment_count, _session, fmt_time, out


# ---- commands ---------------------------------------------------------------------------------------------------

def cmd_sessions(a):
    if not a.session:
        rows = sessions.listing()
        if a.json:
            return out(rows)
        print(f"# {sessions.store()}")
        print(f"{'session':40} {'place':16} {'clips':>5} {'gone':>4} {'match':>5} {'mom.':>4} {'air':>7}  blackbox")
        for r in rows:
            air = fmt_time(r["air"]) if r.get("air") is not None else "-"
            tags = f"  [{', '.join(r['tags'])}]" if r.get("tags") else ""
            print(f"{r['session']:40} {r.get('place') or '-':16} {r['videos']:5} {r['missing'] or '-':>4} {r['matches']:5} {r['moments']:4} {air:>7}  "
                  f"{', '.join(b[25:40] for b in r['blackbox'])}{tags}")
        return
    name = _session(a.session)
    for b in sessions.load(name)["blackbox"]:     # decoding happens here, with progress, not silently inside the view
        try:
            blackbox.index_bbl(b, progress=lambda m: print(m, file=sys.stderr))
        except FileNotFoundError as e:
            print(f"{b}: {e}", file=sys.stderr)
    s = sessions.overview(name)
    if a.json:
        return out(s)
    said = " · ".join(x for x in (s.get("place"), ", ".join(s.get("tags") or [])) if x)
    print("  ".join(x for x in (f"# {s['session']}", said, s.get("note", "")) if x))
    print(f"blackbox: {', '.join(s['blackbox']) or '-'}")
    print("\n## videos")
    for v in s["videos"]:
        ms = [m for m in s["matches"] if m["video"] == v["file"]]
        cov = "; ".join(f"arm {m['arm']} @ +{m['offset']}s" for m in ms) or "no log"
        d = fmt_time(v["duration"]) if v.get("duration") else "?"
        gone = f"  MISSING since {v['missing_since'][:10]}" if v.get("missing_since") else ""
        if v.get("timescale"):
            gone += f"  RE-TIMED x{v['timescale']:g} (mis-stamped frame rate, no sound)"
        label = v["file"] if v.get("name") in (None, Path(v["file"]).stem) else f"{v['name']} ({v['file']})"
        print(f"  {label:24} {d:>7}  {cov}{gone}" + (f"  | {v['note']}" if v.get("note") else ""))
    print("\n## arms")
    for b in s["blackbox"]:                       # one block per log, so three "arm 4" rows can't be confused
        rows = [r for r in s.get("arms", []) if r["bbl"] == b]
        if b in s.get("arms_pending", []):
            print(f"  {b}: not decoded yet (run `acroscope arms {b[25:40]}`)")
            continue
        if not rows:
            print(f"  {b}: no arms" + ("" if (DATA_DIR / 'blackbox' / b).exists() else " (file not found)"))
            continue
        print(f"  {b}  ({_segment_count(rows)}, {sum(1 for r in rows if r['videos'])} with a clip)")
        names = {v["file"]: (v.get("name") or v["file"]) for v in s["videos"]}
        for r in rows:
            if r.get("frames") == 0:
                print(f"    segment {r['index']:2}  no frames: {r.get('error') or 'empty'}")
                continue
            vids = ", ".join(f"{names.get(x['video'], x['video'])[-3:]} +{x['offset']}" for x in r["videos"]) or "no clip"
            flags = (" (motors off)" if r.get("motors_spun") is False else "") + ("" if r["complete"] else " (cut off)")
            vb = f"{r['vbat_start']:.2f}→{r['vbat_end']:.2f} V" if r.get("vbat_start") is not None else "no frames"
            print(f"    arm {r['index']:2}  {r['length']:6.1f} s  {vb:12}  {vids}{flags}")
    print("\n## moments")
    for m in s["moments"]:
        print(f"  {m['id']:4} {m['video'][-7:-4]} {fmt_time(m['start'])}-{fmt_time(m['end'])}  {m['title']}  [{', '.join(m['tags'])}]" + (f"  | {m['note']}" if m.get("note") else ""))


def cmd_describe(a):
    s = _session(a.session)
    what = {}
    if a.place is not None:
        what["place"] = a.place
    if a.tags is not None:
        what["tags"] = [t.strip() for t in a.tags.split(",") if t.strip()]
    if what:
        sessions.store().describe(s, **what)
    d = sessions.load(s)
    out({"session": s, "place": d.get("place"), "tags": d.get("tags", []), "note": d.get("note", "")})


def cmd_places(a):
    rows = sessions.store().places()
    if a.json:
        return out(rows)
    for p in rows:
        print(f"{p['name']:24} {p['color']}  {p['sessions']} session{'' if p['sessions'] == 1 else 's'}")


def cmd_place(a):
    st = sessions.store()
    if a.rm:
        return out({"removed": st.delete_place(a.name)})
    if a.rename is not None:
        return out(st.rename_place(a.name, a.rename))
    out(st.set_place(a.name, a.color))


def cmd_refresh(a):
    name = a.session if (video.VIDEOS_DIR / a.session).is_dir() else _session(a.session)   # a new folder is not known yet
    s = sessions.refresh(name, probe_videos=not a.no_probe)
    out({"session": s["session"], "videos": len(s["videos"]), "missing": [v["file"] for v in s["videos"] if v.get("missing_since")],
         "blackbox": s["blackbox"], "store": repr(sessions.store())})


def cmd_scan(a):
    rows = sessions.scan()
    out([{k: r[k] for k in ("session", "videos", "missing", "matches", "moments")} for r in rows])


def cmd_purge(a):
    s = _session(a.session)
    if a.clip is None and not a.yes:
        gone = [v for v in sessions.load(s)["videos"] if v.get("missing_since")]
        print(f"{len(gone)} clip(s) marked missing in {s}; add --yes to remove those missing for more than {a.days} days, "
              f"or name one clip", file=sys.stderr)
        return out([{"video": v["file"], "missing_since": v["missing_since"]} for v in gone])
    out(edits.purge(s, a.clip, a.days))


def cmd_import_json(a):
    out(sessions.import_json(_session(a.session) if a.session else None))


def cmd_session(a):
    if (a.arg is None) != (a.action == "delete-session"):
        sys.exit("acroscope: session delete-session <session> takes the session alone (delete <session> <clip> deletes one clip)"
                 if a.action == "delete-session" else f"acroscope: session {a.action} <session> needs what it is about (see --help)")
    s = _session(a.session)
    if a.action == "rename":
        r = edits.rename_session(s, a.arg)
    elif a.action == "date":
        r = edits.set_date(s, a.arg)
    elif a.action == "move":
        r = edits.move_clip(s, a.arg, a.to)
    elif a.action == "merge":
        r = edits.merge_sessions(s, a.arg)
    elif a.action == "delete":
        return out(edits.delete_clip(s, a.arg))
    elif a.action == "delete-session":
        d = sessions.load(s)
        if not a.yes and (d["moments"] or d["matches"]):      # tagging and matching work: not thrown away in passing
            n, m = len(d["moments"]), len(d["matches"])
            sys.exit(f"acroscope: {s}: its {n} moment{'' if n == 1 else 's'} and {m} match{'' if m == 1 else 'es'} go with it "
                     f"(the bin keeps them for {upkeep.TRASH_DAYS} days): add --yes")
        return out(edits.delete_session(s))
    out({"session": r["session"], "videos": len(r["videos"]), "matches": len(r["matches"]), "moments": len(r["moments"])})


def cmd_housekeeping(a):
    """The night's steps, each by the name its result has, in this order. A step that fails is said (`failed`: its
    name and why, and a line on stderr) and has no result; the steps after it still run, so no step takes the
    backup down with it, and the run ends 1."""
    if sessions.remote():
        sys.exit("housekeeping runs on the server")
    say = lambda m: print(m, file=sys.stderr)
    steps = {"fingerprints_noted": fingerprints.backfill,     # first: from the originals and the trash, before any of them goes
             "originals_removed": lambda: ingest.cleanup_originals(log=say),
             "trash_emptied": lambda: upkeep.cleanup_trash(log=say),
             "bin_forgotten": lambda: trash.tidy(log=say),    # the rows of what the trash let go
             "shares_taken_down": lambda: share.cleanup_expired(log=say),
             "shares_refreshed": lambda: share.refresh_pages(log=say),
             "backup": lambda: str(upkeep.backup_db() or ""),
             # after the backup: it reads what devices left behind, and whatever that does to it, the database was copied
             "staged_dropped": lambda: ingest.drop.expire(log=say)}
    result, failed = {}, {}
    for name, step in steps.items():
        try:
            result[name] = step()
        except Exception as e:  # noqa: BLE001  (whatever it is: the next step is not this one's to stop)
            failed[name] = f"{type(e).__name__}: {e}"
            say(f"housekeeping: {name}: {failed[name]}")
    out(result | ({"failed": failed} if failed else {}))
    if failed:
        sys.exit(1)


def add(sp) -> None:
    """This group's subcommands."""
    p = sp.add_parser("sessions", help="list sessions, or show one (videos, arms, matches, moments)")
    p.add_argument("session", nargs="?"); p.add_argument("--json", action="store_true"); p.set_defaults(f=cmd_sessions)
    p = sp.add_parser("describe", help="a session's place and tags: say them, or set those named ('' takes the place or the tags off)")
    p.add_argument("session"); p.add_argument("--place", help="where it was flown; a new name joins the places")
    p.add_argument("--tags", help="what the outing was, comma-separated: this list replaces the one it has"); p.set_defaults(f=cmd_describe)
    p = sp.add_parser("places", help="the places sessions are flown at, with their colour and how many sessions each has")
    p.add_argument("--json", action="store_true"); p.set_defaults(f=cmd_places)
    p = sp.add_parser("place", help="define a place or change its colour; --rename gives it another name (its sessions follow), --rm drops it from the list")
    p.add_argument("name"); one = p.add_mutually_exclusive_group()
    one.add_argument("--color", help="#rrggbb"); one.add_argument("--rename", metavar="NEW"); one.add_argument("--rm", action="store_true")
    p.set_defaults(f=cmd_place)
    p = sp.add_parser("refresh", help="bring a session in line with its folder: new clips in, gone clips marked missing")
    p.add_argument("session"); p.add_argument("--no-probe", action="store_true", help="skip ffprobe (durations)"); p.set_defaults(f=cmd_refresh)
    p = sp.add_parser("scan", help="register every session folder in the database (the server also does this every 5 min)"); p.set_defaults(f=cmd_scan)
    p = sp.add_parser("purge", help="remove clips marked missing (one clip, or with --yes every one missing for more than --days), with their matches and moments")
    p.add_argument("session"); p.add_argument("clip", nargs="?"); p.add_argument("--days", type=float, default=7); p.add_argument("--yes", action="store_true")
    p.set_defaults(f=cmd_purge)
    p = sp.add_parser("import-json", help="one-off: import the pre-database videos/<session>/session.json files")
    p.add_argument("session", nargs="?"); p.set_defaults(f=cmd_import_json)
    p = sp.add_parser("session", help="edit a session: rename <new>, date <YYYY-MM-DD>, move <clip> <to-session>, merge <into-session>, delete <clip> (into trash/ for 7 days), "
                                      "delete-session (the session whole into trash/ for 7 days, no clip named; `bin restore` brings it back)")
    p.add_argument("action", choices=["rename", "date", "move", "merge", "delete", "delete-session"]); p.add_argument("session"); p.add_argument("arg", nargs="?")
    p.add_argument("to", nargs="?", help="for move: the session the clip goes to")
    p.add_argument("--yes", action="store_true", help="for delete-session: also when the session has moments or matches"); p.set_defaults(f=cmd_session)
    p = sp.add_parser("housekeeping", help="delete originals past their retention, drop what a device staged and never finished, note the fingerprints of clips held from before, back the database up into the data dir")
    p.set_defaults(f=cmd_housekeeping)
