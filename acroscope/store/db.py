"""The database: sessions, clips, blackbox files, matches and moments in one SQLite file.

One process owns it (the server); other processes on the same host may open it too (SQLite WAL, busy timeout), and
a CLI elsewhere goes through the server (remote.Remote has the same methods). Every read returns the plain dicts the
rest of the package has always used: load() gives {session, date, note, videos, blackbox, matches, moments}.

Clips are never deleted by a scan: a clip whose file is gone gets `missing_since` set (and cleared when it comes
back); purge() is the only thing that removes rows, and it is explicit.
"""
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  name TEXT PRIMARY KEY, date TEXT, note TEXT NOT NULL DEFAULT '', created_at TEXT, updated_at TEXT,
  place TEXT,                          -- where it was flown: a name, with its colour in `places` while that defines it
  tags TEXT NOT NULL DEFAULT '[]');    -- what the outing was, as the pilot says it (a moment's tags say what happened in it)
-- the places the pilot flies at, in the order they were first named
CREATE TABLE IF NOT EXISTS places (name TEXT PRIMARY KEY, color TEXT NOT NULL, pos INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS videos (
  session TEXT NOT NULL REFERENCES sessions(name) ON DELETE CASCADE, file TEXT NOT NULL,
  name TEXT, duration REAL, codec TEXT, note TEXT NOT NULL DEFAULT '', missing_since TEXT,
  cuts TEXT, original TEXT, original_until TEXT, timescale REAL,
  PRIMARY KEY (session, file));
CREATE TABLE IF NOT EXISTS blackbox (
  session TEXT NOT NULL REFERENCES sessions(name) ON DELETE CASCADE, file TEXT NOT NULL, pos INTEGER NOT NULL,
  PRIMARY KEY (session, file));
-- logs taken out of a session by hand: the refresh does not attach them back by their date
CREATE TABLE IF NOT EXISTS detached (
  session TEXT NOT NULL REFERENCES sessions(name) ON DELETE CASCADE, file TEXT NOT NULL,
  PRIMARY KEY (session, file));
CREATE TABLE IF NOT EXISTS matches (
  session TEXT NOT NULL REFERENCES sessions(name) ON DELETE CASCADE, video TEXT NOT NULL, bbl TEXT NOT NULL,
  arm INTEGER NOT NULL, offset REAL NOT NULL, note TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (session, video, bbl, arm));
CREATE TABLE IF NOT EXISTS moments (
  session TEXT NOT NULL REFERENCES sessions(name) ON DELETE CASCADE, id TEXT NOT NULL, video TEXT NOT NULL,
  start REAL NOT NULL, end REAL NOT NULL, title TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '[]',
  note TEXT NOT NULL DEFAULT '', metrics TEXT, created_at TEXT, updated_at TEXT,
  PRIMARY KEY (session, id));
CREATE TABLE IF NOT EXISTS batches (
  id TEXT PRIMARY KEY, status TEXT NOT NULL, session TEXT, date TEXT, started_at TEXT, finished_at TEXT,
  error TEXT, progress TEXT, result TEXT,
  device TEXT,    -- the device that handed the batch in through the drop; NULL = pushed into inbox/ directly
  committed_at TEXT,   -- when its device committed it into the inbox; NULL = pushed (a push has no such moment)
  retried TEXT,   -- the failure the last retry answered (`error` is the run's own, cleared when it runs again)
  said TEXT);     -- what it says of its session (JSON): `planned`, the place it was filed for, and once its session took them, its words (`arrive`)
-- what a batch brought, one row per file, written by the run that took it (so a retry knows what is done): a clip
-- with the id it got and the session it is in (a move takes the row along), a log by its name in blackbox/, and a
-- clip too short to keep or one that cannot be read with no id (file ''), where it went in trash/, its length or what
-- ffprobe said of it (`error`: set aside as unreadable), and how a clip whose recording never finished was rebuilt
CREATE TABLE IF NOT EXISTS batch_clips (
  batch TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE, source TEXT NOT NULL, file TEXT NOT NULL, session TEXT NOT NULL,
  trash TEXT, length REAL, error TEXT, repair TEXT,
  PRIMARY KEY (batch, source));
CREATE TABLE IF NOT EXISTS tag_categories (name TEXT PRIMARY KEY, color TEXT NOT NULL, pos INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS tags (
  name TEXT PRIMARY KEY, category TEXT NOT NULL REFERENCES tag_categories(name), color TEXT, pos INTEGER NOT NULL);
-- what the pilot set in the player, as JSON documents: the tricks layer under 'tricks' (#45)
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
-- a moment published as a static bundle on a secret link (#57): what was shared, the window, until when; the row
-- stays after a revoke or an expiry as the record of what was public (the bundle itself is in the shares dir)
CREATE TABLE IF NOT EXISTS shares (
  token TEXT PRIMARY KEY, session TEXT NOT NULL, video TEXT NOT NULL, moment TEXT, start REAL NOT NULL, end REAL NOT NULL,
  text TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, expires_at TEXT, revoked_at TEXT,
  sticks INTEGER, audio INTEGER, poster REAL,   -- what the bundle was made with, so an edit starts from it
  down_at TEXT);   -- when the bundle was taken out of the world (here and where it was pushed); NULL = may still be up
-- a device that may upload batches through the drop (a phone with the companion app): its token is kept only as a
-- hash; the row stays after a revoke as the record of what was paired
CREATE TABLE IF NOT EXISTS devices (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
  last_seen_at TEXT, revoked_at TEXT);
-- the Bin: a clip in trash/ (`path`, under the data dir) and how it comes back. A deleted clip's row, matches,
-- moments and shares as they were (`clip`, JSON) and the session it goes back to; any clip, once asked back
-- (`asked_at`, to the microsecond; the server's turn brings it in, `error` when that failed). A session deleted whole
-- has a row too, by its folder in trash/: what it had that is no clip's (`whole`, JSON), beside its clips' own rows
CREATE TABLE IF NOT EXISTS bin (
  path TEXT PRIMARY KEY, session TEXT, clip TEXT, binned_at TEXT, asked_at TEXT, error TEXT, whole TEXT);
-- a clip's fingerprint (#135; ingest.fingerprints: its size, its first MiB and its last, as the companion app works
-- it out on the card), by the batch that brought the clip and its name there; `batch` '' and the clip's file for one
-- held from before that no batch noted. Written when the bytes are the server's own (a drop's commit, ingest's take)
-- and, once its batch took the clip in, kept whatever becomes of the clip: deleted, its bin emptied, its session
-- gone, it still went up
CREATE TABLE IF NOT EXISTS fingerprints (
  batch TEXT NOT NULL, source TEXT NOT NULL, fingerprint TEXT NOT NULL,
  PRIMARY KEY (batch, source));
CREATE INDEX IF NOT EXISTS fingerprints_by_value ON fingerprints (fingerprint);
"""

# The tag vocabulary a new database starts with: categories with a colour, tags with the colour the player used
# per tag before categories existed (so the strip looks the same). Free-text tags on moments need no definition.
# tricks: the manoeuvres. milestones: firsts. poi: nice views and other things worth seeing again.
# technical: what went wrong with the quad (crashes, gyro kicks, motor loss).
SEED_CATEGORIES = [("tricks", "#f5a524"), ("milestones", "#5fd68b"), ("poi", "#9aa3b2"), ("technical", "#ff6b6b")]
SEED_TAGS = [("flip", "tricks", "#f5a524"), ("roll", "tricks", "#ffd166"), ("powerloop", "tricks", "#4cc2ff"),
             ("split-s", "tricks", "#8ab4ff"), ("dive", "tricks", "#9b7bff"), ("orbit", "tricks", "#5fd68b"),
             ("milestone", "milestones", None), ("poi", "poi", None),
             ("crash", "technical", "#ff6b6b"), ("gyro-kick", "technical", "#ff9f6b"), ("motor-loss", "technical", "#ff6bd6")]


# The colours places take in turn, the first eight each their own: told apart by lightness as well as hue on the
# player's dark ground.
PLACE_COLORS = ("#f5a524", "#4cc2ff", "#5fd68b", "#b79bff", "#ff6bd6", "#ffd166", "#ff9f6b", "#8ab4ff")
LABEL_MAX = 40          # a place's or a session tag's name: it is a chip in the player and in the app
KEEP = object()         # describe(): the field not named
TAGS_MAX = 20           # the tags a session's batches may give it in all
NOTE_MAX = 2000         # the note a session's batches may give it in all
_ID_KEY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-s[0-9a-f]{10}")


def slug(name: str) -> str:
    """A name as it goes into a session's key: ASCII letters, digits, `_` and `-`, anything else a `-`."""
    return re.sub(r"[^A-Za-z0-9_-]+", "-", name or "").strip("-")


def session_key(date: str, place: str, nth: int = 0) -> str:
    """The key of the session a batch that names its place makes: the date and an id, `<date>-s<ten hex digits>`. It
    says nothing of the place, so a place renamed or corrected renames no folder; it comes from the day and the
    place as first said, so every batch of that day and place makes the same one. `nth`: the next one, for when the
    session by the key before it is at another place now."""
    more = f"\n{nth}" if nth else ""
    return f"{date}-s{hashlib.sha256(f'{date}\n{place.casefold()}{more}'.encode()).hexdigest()[:10]}"


def renote(note: str, was: str, wrote: str, now: str) -> str:
    """`note` with a device's word in it brought up to date: `was` is all it said before, `wrote` the part of that
    standing in the note as it was put there ('' when it was not whole), `now` what it says. Said the same: nothing
    changes. Where the old word still stands the new one takes its place; where it was rewritten since, only the lines
    that are new join. The app does the same to a batch waiting to go up (`Names.renoted`)."""
    if now == was:
        return note
    if wrote and f"\n{wrote}\n" in f"\n{note}\n":
        return f"\n{note}\n".replace(f"\n{wrote}\n", f"\n{now}\n" if now else "\n", 1)[1:-1]
    have = {*was.split("\n"), *note.split("\n")} if was else set()
    more = "\n".join(l for l in now.split("\n") if l not in have) if was else now
    return note if not more or f"\n{more}\n" in f"\n{note}\n" else f"{note}\n{more}" if note else more


def id_keyed(session: str) -> bool:
    """A key of a date and an id, with no name in it for a list to show."""
    return bool(_ID_KEY.fullmatch(session))


def as_label(text) -> str | None:
    """`text` as a place's or a tag's name, or None when it could not be one."""
    try:
        return Db._label(text, "label")
    except ValueError:
        return None


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def etag_of(doc) -> str:
    """A short hash of a settings document: what a writer says it started from, so two writers do not lose each
    other's changes (`updated_at` is whole seconds). The tricks layer's and the OSD profiles' writes both carry one."""
    return hashlib.sha1(json.dumps(doc or {}, sort_keys=True).encode()).hexdigest()[:12]


def last_moment(ids) -> int:
    """The highest N among the moment ids m<N> (0 with none): the next id comes after it. N in ASCII digits."""
    return max((int(i[1:]) for i in ids if re.fullmatch(r"m[0-9]+", i)), default=0)


def _words(tags: str) -> list[str]:
    """A moment's stored tags for counting: each once, and only what is a word."""
    return list(dict.fromkeys(t for t in json.loads(tags) if isinstance(t, str)))


class Db:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.c.executescript(SCHEMA)
        self._migrate()
        if not self.c.execute("SELECT 1 FROM tag_categories LIMIT 1").fetchone():
            for name, color in SEED_CATEGORIES:
                self.set_category(name, color)
            for name, cat, color in SEED_TAGS:
                self.set_tag(name, cat, color)

    def __repr__(self):
        return f"sqlite {self.path}"

    @property
    def c(self) -> sqlite3.Connection:
        """A connection per thread. The server answers requests from threads; one sqlite3 connection shared between
        them fails under load (statement state is per connection) and a BEGIN in one thread swallows the others'
        writes into its transaction."""
        c = getattr(self._local, "c", None)
        if c is None:
            c = self._local.c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
        return c

    @contextmanager
    def _whole(self):
        """The writes inside it all, or none of them. The write lock first: a read-then-write transaction cannot wait
        out a concurrent commit. Inside another one it is part of that one."""
        if self.c.in_transaction:
            yield
            return
        self.c.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.c.execute("COMMIT")
        except BaseException:
            if self.c.in_transaction:                      # SQLite ends some itself (a full disk): the error is the one to tell
                self.c.execute("ROLLBACK")
            raise

    def _migrate(self) -> None:
        """Columns added after a table first shipped (CREATE TABLE IF NOT EXISTS does not add them)."""
        have = {r["name"] for r in self.c.execute("PRAGMA table_info(sessions)")}
        for col, decl in (("place", "TEXT"), ("tags", "TEXT NOT NULL DEFAULT '[]'")):
            if col not in have:
                self.c.execute(f"ALTER TABLE sessions ADD COLUMN {col} {decl}")
        have = {r["name"] for r in self.c.execute("PRAGMA table_info(videos)")}
        for col, decl in (("name", "TEXT"), ("cuts", "TEXT"), ("original", "TEXT"), ("original_until", "TEXT"), ("timescale", "REAL")):
            if col not in have:
                self.c.execute(f"ALTER TABLE videos ADD COLUMN {col} {decl}")
        have = {r["name"] for r in self.c.execute("PRAGMA table_info(batches)")}
        for col in ("result", "device", "retried", "committed_at", "said"):
            if col not in have:
                self.c.execute(f"ALTER TABLE batches ADD COLUMN {col} TEXT")
        have = {r["name"] for r in self.c.execute("PRAGMA table_info(batch_clips)")}
        for col, decl in (("trash", "TEXT"), ("length", "REAL"), ("error", "TEXT"), ("repair", "TEXT")):
            if col not in have:
                self.c.execute(f"ALTER TABLE batch_clips ADD COLUMN {col} {decl}")
        have = {r["name"] for r in self.c.execute("PRAGMA table_info(shares)")}
        for col, decl in (("sticks", "INTEGER"), ("audio", "INTEGER"), ("poster", "REAL")):
            if col not in have:
                self.c.execute(f"ALTER TABLE shares ADD COLUMN {col} {decl}")
        if "down_at" not in have:
            self.c.execute("ALTER TABLE shares ADD COLUMN down_at TEXT")
            self.c.execute("UPDATE shares SET down_at = revoked_at WHERE revoked_at IS NOT NULL")   # taken down when revoked, as it was then
        if "whole" not in {r["name"] for r in self.c.execute("PRAGMA table_info(bin)")}:
            self.c.execute("ALTER TABLE bin ADD COLUMN whole TEXT")
        self._backfill_batch_results()

    def _backfill_batch_results(self) -> None:
        """A done batch from before results were recorded: its clips from batch_clips, its logs those attached to
        its session whose download stamp (YYYYmmdd_HHMMSS in the file name) is the batch's own stamp."""
        for b in self.c.execute("SELECT id, session FROM batches WHERE status = 'done' AND result IS NULL").fetchall():
            clips = [r["name"] or r["file"] for r in self.c.execute(
                "SELECT v.name, v.file FROM batch_clips bc JOIN videos v ON v.session = bc.session AND v.file = bc.file "
                "WHERE bc.batch = ? ORDER BY v.name", (b["id"],))]
            stamp = b["id"][:15].replace("-", "_")          # 20261010-203503-564331 -> 20261010_203503
            logs = [r["file"] for r in self.c.execute("SELECT file FROM blackbox WHERE session = ? AND file LIKE ?",
                                                      (b["session"], f"%_{stamp}_%"))] if b["session"] else []
            self.c.execute("UPDATE batches SET result = ? WHERE id = ?", (json.dumps({"clips": clips, "logs": logs}), b["id"]))
        # the readable name of a clip imported before ids: its file name without the extension
        rows = self.c.execute("SELECT session, file FROM videos WHERE name IS NULL OR name = '' OR name LIKE '%.'").fetchall()
        self.c.executemany("UPDATE videos SET name = ? WHERE session = ? AND file = ?",
                           [(Path(r["file"]).stem, r["session"], r["file"]) for r in rows])

    # ---- sessions ---------------------------------------------------------------------------------------------

    def sessions(self) -> list[dict]:
        """Every session with what the database alone says of it: its place and tags, how many clips (and their
        seconds), matches and moments, the flights a clip covers (an arm matched in two clips is one) and how many
        moments carry each tag."""
        rows = self.c.execute("""
            SELECT s.name, s.date, s.note, s.place, s.tags,
              (SELECT count(*) FROM videos v WHERE v.session = s.name) AS videos,
              (SELECT count(*) FROM videos v WHERE v.session = s.name AND v.missing_since IS NOT NULL) AS missing,
              (SELECT COALESCE(sum(v.duration), 0) FROM videos v WHERE v.session = s.name) AS duration,
              (SELECT count(*) FROM matches m WHERE m.session = s.name) AS matches,
              (SELECT count(*) FROM (SELECT DISTINCT bbl, arm FROM matches m WHERE m.session = s.name)) AS flights,
              (SELECT count(*) FROM moments m WHERE m.session = s.name) AS moments
            FROM sessions s ORDER BY s.name""").fetchall()
        used: dict[str, dict[str, int]] = {}
        for r in self.c.execute("SELECT session, tags FROM moments"):
            for t in _words(r["tags"]):
                used.setdefault(r["session"], {})[t] = used.get(r["session"], {}).get(t, 0) + 1
        return [{"session": r["name"], "date": r["date"], "note": r["note"], "place": r["place"], "tags": json.loads(r["tags"]),
                 "videos": r["videos"], "missing": r["missing"], "duration": r["duration"], "matches": r["matches"],
                 "flights": r["flights"], "moments": r["moments"], "moment_tags": used.get(r["name"], {}),
                 "blackbox": self._blackbox(r["name"])} for r in rows]

    def flown(self) -> dict[str, list[tuple[str, int]]]:
        """{session: the arms a clip of it covers, as (log, arm)}: what its flights and its air time are counted from."""
        out: dict[str, list[tuple[str, int]]] = {}
        for r in self.c.execute("SELECT DISTINCT session, bbl, arm FROM matches ORDER BY session, bbl, arm"):
            out.setdefault(r["session"], []).append((r["bbl"], r["arm"]))
        return out

    def exists(self, session: str) -> bool:
        return self.c.execute("SELECT 1 FROM sessions WHERE name = ?", (session,)).fetchone() is not None

    def ensure_session(self, session: str, date: str | None = None) -> None:
        self.c.execute("INSERT OR IGNORE INTO sessions (name, date, created_at, updated_at) VALUES (?, ?, ?, ?)",
                       (session, date or session[:10], now(), now()))

    def load(self, session: str) -> dict:
        """The session as one dict; an unknown session gives the empty shape (nothing is created)."""
        s = self.c.execute("SELECT * FROM sessions WHERE name = ?", (session,)).fetchone()
        out = {"session": session, "date": s["date"] if s else session[:10], "note": s["note"] if s else "",
               "place": s["place"] if s else None, "tags": json.loads(s["tags"]) if s else [],
               "videos": [], "blackbox": [], "matches": [], "moments": []}
        if not s:
            return out
        for r in self.c.execute("SELECT * FROM videos WHERE session = ? ORDER BY name, file", (session,)):
            v = {"file": r["file"], "name": r["name"] or r["file"], "duration": r["duration"], "codec": r["codec"], "note": r["note"]}
            for k in ("missing_since", "cuts", "original", "original_until", "timescale"):
                if r[k]:
                    v[k] = json.loads(r[k]) if k == "cuts" else r[k]
            out["videos"].append(v)
        out["blackbox"] = self._blackbox(session)
        out["matches"] = [dict(r) for r in self.c.execute(
            "SELECT video, bbl, arm, offset, note FROM matches WHERE session = ? ORDER BY video, offset", (session,))]
        out["moments"] = [self._moment(r) for r in self.c.execute(
            "SELECT * FROM moments WHERE session = ? ORDER BY video, start", (session,))]
        return out

    def _blackbox(self, session: str) -> list[str]:
        return [r["file"] for r in self.c.execute("SELECT file FROM blackbox WHERE session = ? ORDER BY pos", (session,))]

    @staticmethod
    def _moment(r) -> dict:
        m = {"id": r["id"], "video": r["video"], "start": r["start"], "end": r["end"], "title": r["title"],
             "tags": json.loads(r["tags"]), "note": r["note"]}
        if r["metrics"]:
            m["metrics"] = json.loads(r["metrics"])
        return m

    def _touch(self, session: str) -> None:
        self.c.execute("UPDATE sessions SET updated_at = ? WHERE name = ?", (now(), session))

    def set_note(self, session: str, note: str, video: str | None = None) -> None:
        self.ensure_session(session)
        if video:
            self.c.execute("UPDATE videos SET note = ? WHERE session = ? AND file = ?", (note, session, video))
        else:
            self.c.execute("UPDATE sessions SET note = ? WHERE name = ?", (note, session))
        self._touch(session)

    # ---- what a session says of itself: a place and tags -----------------------------------------------------------

    @staticmethod
    def _label(text, what: str) -> str:
        """A place's or a tag's name: one line of 1 to LABEL_MAX characters, without a comma (the CLI lists by them),
        text a file can hold (JSON may carry half a character, which none can) and no . or .. between slashes: a
        place is removed by its name in a path, where those are nowhere."""
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > LABEL_MAX or "," in text \
                or any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in text.strip()) \
                or any(s in (".", "..") for s in text.strip().split("/")):
            raise ValueError(f"{what} {text!r}: one line of 1 to {LABEL_MAX} characters, without a comma")
        return text.strip()

    def _place_named(self, name: str) -> str | None:
        """The place by that name as the list spells it: a name in another case is the same place."""
        for r in self.c.execute("SELECT name FROM places ORDER BY pos"):
            if r["name"].casefold() == name.casefold():
                return r["name"]
        return None

    def places(self) -> list[dict]:
        """[{name, color, pos, sessions}] in the order they were first named, each with how many sessions are there."""
        return [dict(r) for r in self.c.execute(
            "SELECT p.name, p.color, p.pos, (SELECT count(*) FROM sessions s WHERE s.place = p.name) AS sessions FROM places p ORDER BY p.pos")]

    def set_place(self, name: str, color: str | None = None) -> dict:
        """Define a place or change its colour: {name, color, pos}. A new one named without a colour takes the next of
        PLACE_COLORS; one that is there keeps its own."""
        name, color = self._label(name, "place"), self._color(color)
        with self._whole():
            have = self._place_named(name)
            if have:
                if color:
                    self.c.execute("UPDATE places SET color = ? WHERE name = ?", (color, have))
            else:
                pos = self.c.execute("SELECT COALESCE(MAX(pos) + 1, 0) FROM places").fetchone()[0]
                self.c.execute("INSERT INTO places (name, color, pos) VALUES (?, ?, ?)", (name, color or PLACE_COLORS[pos % len(PLACE_COLORS)], pos))
                self._adopt(name)
            return dict(self.c.execute("SELECT name, color, pos FROM places WHERE name = ?", (have or name,)).fetchone())

    def _adopt(self, name: str) -> None:
        """The sessions that kept this place's word from before it was taken off the list, in whatever case, say it
        as the list spells it now."""
        for r in self.c.execute("SELECT DISTINCT place FROM sessions WHERE place IS NOT NULL AND place != ?", (name,)).fetchall():
            if r["place"].casefold() == name.casefold():
                self.c.execute("UPDATE sessions SET place = ? WHERE place = ?", (name, r["place"]))

    def rename_place(self, old: str, new: str) -> dict:
        """A place under another name, its sessions with it; its colour and its spot in the list stay."""
        new = self._label(new, "place")
        with self._whole():
            have = self._place_named(old) if isinstance(old, str) else None
            if not have:
                raise ValueError(f"place {old}: no such place")
            if self._place_named(new) not in (None, have):
                raise ValueError(f"place {new} exists")
            self.c.execute("UPDATE places SET name = ? WHERE name = ?", (new, have))
            self.c.execute("UPDATE sessions SET place = ? WHERE place = ?", (new, have))
            self._adopt(new)
            return dict(self.c.execute("SELECT name, color, pos FROM places WHERE name = ?", (new,)).fetchone())

    def delete_place(self, name: str) -> bool:
        """Drop the place from the list; the sessions flown there keep its name, as a moment keeps an undefined tag."""
        return self.c.execute("DELETE FROM places WHERE name = ?", (self._place_named(name) or name,)).rowcount > 0

    @classmethod
    def described(cls, place=KEEP, tags=KEEP, note=KEEP) -> dict:
        """What describe() is asked, checked and as it is stored; a ValueError says what cannot be."""
        out = {}
        if place is not KEEP and place is not None and not isinstance(place, str):
            raise ValueError(f"place {place!r}: a name, or nothing")
        if place is not KEEP:
            out["place"] = cls._label(place, "place") if place and place.strip() else None
        if tags is not KEEP:
            if not isinstance(tags, list):
                raise ValueError("tags: a list of names")
            out["tags"] = list(dict.fromkeys(cls._label(t, "tag") for t in tags))
        if note is not KEEP:
            if not isinstance(note, str) or any(unicodedata.category(c) == "Cs" for c in note):
                raise ValueError("note: text")
            out["note"] = note
        return out

    def describe(self, session: str, place=KEEP, tags=KEEP, note=KEEP) -> dict:
        """Set a session's place, its tags, its note, those named, and say the first two as it has them now: {place,
        tags}. A place not in the list yet joins it; None or '' takes the place off. What is not named stays. All of
        it is checked before any is written. A session that is not there is not made."""
        what = self.described(place, tags, note)
        with self._whole():
            r = self.c.execute("SELECT place FROM sessions WHERE name = ?", (session,)).fetchone()
            if r is None:
                raise FileNotFoundError(f"{session}: no such session")
            if what.get("place", r["place"]) != r["place"]:                   # the word it has: a place off the list stays off
                self.c.execute("UPDATE sessions SET place = ? WHERE name = ?", (self.set_place(what["place"])["name"] if what["place"] else None, session))
            if "tags" in what:
                self.c.execute("UPDATE sessions SET tags = ? WHERE name = ?", (json.dumps(what["tags"], ensure_ascii=False), session))
            if "note" in what:
                self.c.execute("UPDATE sessions SET note = ? WHERE name = ?", (what["note"], session))
            self._touch(session)
        r = self.c.execute("SELECT place, tags FROM sessions WHERE name = ?", (session,)).fetchone()
        return {"place": r["place"], "tags": json.loads(r["tags"])}

    def arrival(self, date: str, place=None, name=None) -> dict:
        """The session a batch of `date` joins, by what its sidecar says: {session, place}. `place` is the sidecar's
        word for where it was flown, `name` what a sidecar from before places says (its `session`).
        - A place: the day's session at that place (of several, the one the batches made, else the first). Else the
          day's session keyed by the place's whole name with no place on it, as a batch that said only a name made it.
          Else a key of the date and an id: the same for a day and a place whichever batch asks first, so a batch
          of logs and one of clips meet before either has made the session. A session the pilot put at another place
          since is not joined, whatever its key: the next key is made.
        - A name alone: the key it always made, `<date>-<name>`. When the name is one of the places (as ingest cleans
          a name, in any case) the place is that one, and the day's session there is joined when there is one.
        - Neither: `<date>-unsorted`.
        Asking makes nothing, and nothing a device can say raises."""
        said, text = as_label(place), name if isinstance(name, str) else ""
        old = f"{date}-{slug(text) or 'unsorted'}"
        if said:
            where = self._place_named(said) or said
        else:
            key = slug(text).casefold()
            where = next((p["name"] for p in self.places() if key and slug(p["name"]).casefold() == key), None)
        if not where:
            return {"session": old, "place": None}
        day = {r["name"]: r["place"] for r in self.c.execute("SELECT name, place FROM sessions WHERE date = ? OR name LIKE ? ORDER BY name", (date, f"{date}-%"))}
        there = [n for n, p in day.items() if p and p.casefold() == where.casefold()]
        elsewhere = {n for n, p in day.items() if p} - set(there)
        own = next(k for k in (session_key(date, where, i) for i in range(len(elsewhere) + 1)) if k not in elsewhere)
        if there:
            return {"session": own if own in there else there[0], "place": where}
        # the place's name as a key, when all of it is in there: what is left of a name in another script is another's too
        whole = slug(where) and all(c.isascii() for c in where if c.isalnum())
        before = [n for n, p in day.items() if not p and whole and n.casefold() == f"{date}-{slug(where)}".casefold()]
        return {"session": before[0] if before else own if said or old in elsewhere else old, "place": where}

    @contextmanager
    def _arriving(self, session: str, said: dict | None):
        """A batch's writes that may make `session`, and what it says of it (`arrive`), one transaction: ingest takes
        a file whose record failed again from the start."""
        with self._whole():
            yield
            if said:
                self._arrive(session, **said)

    def arrive(self, session: str, **said) -> None:
        """What a batch says of the session it joined (`place`, `tags`, `note`), taken more carefully than the pilot's
        own word:
        - its place when the session has none and no batch gave it one before (then the pilot took it off);
        - its tags added to the ones there (TAGS_MAX in all; a tag in another case is the same tag);
        - its note on a line of its own unless it is there already (what fits in NOTE_MAX; what is there is never cut).
        What could not be a label is left out, and a session that is not there is not made.

        A `batch` says it once: asked again (its next clip, a retry) nothing changes, so what the pilot changed
        meanwhile stays. A device says its words whole with every batch, so a later batch of the same device in the
        same session, `made` on the same day, is that word brought up to date: what the device gave the session and no
        longer says goes, what it says anew joins, and what it says again stays as the pilot left it. `day` is
        {tags, note} of the day where the batch's own were put right on the device: the day's are what the next batch
        is compared with. A batch older than the last one taken says nothing more."""
        with self._whole():
            self._arrive(session, **said)

    def _arrive(self, session: str, place=None, tags=None, note=None, batch: str | None = None, made: str | None = None, day: dict | None = None) -> None:
        def labels(said) -> list[str]:
            ok = [t for t in map(as_label, said if isinstance(said, list) else []) if t]
            return [t for i, t in enumerate(ok) if t.casefold() not in {x.casefold() for x in ok[:i]}]

        def text(said) -> str:                                          # half a character: no database holds it
            said = said.strip() if isinstance(said, str) else ""
            return "" if any(0xD800 <= ord(c) <= 0xDFFF for c in said) else said[:NOTE_MAX].rstrip()

        def keys(tags) -> set[str]:
            return {t.casefold() for t in tags}
        r = self.c.execute("SELECT place, tags, note FROM sessions WHERE name = ?", (session,)).fetchone()
        done = self._said(batch) if batch else {}
        if r is None or "tags" in done:                                 # no session, or its words were taken
            return
        place, tags, note = as_label(place), labels(tags), text(note)
        day = {"tags": labels(day.get("tags")), "note": text(day.get("note"))} if day else {"tags": tags, "note": note}
        device = self.c.execute("SELECT device FROM batches WHERE id = ?", (batch,)).fetchone() if batch else None
        taken = [(b["id"], b["device"], json.loads(b["said"])) for b in
                 self.c.execute("SELECT id, device, said FROM batches WHERE session = ? AND said IS NOT NULL ORDER BY id", (session,))]
        taken = [b for b in taken if "tags" in b[2]]
        mine = [b for b in taken if device and device["device"] and b[1] == device["device"] and b[2]["made"] == made]
        last = mine[-1][2] if mine else {"day": {"tags": [], "note": ""}, "gave": [], "wrote": ""}
        words = {"place": place, "tags": tags, "note": note, "day": day, "made": made, "gave": [], "wrote": ""}
        if mine and mine[-1][0] > batch:                                # a later word was taken: this one is old
            return self._say(batch, {**done, **words})
        what = {}
        if place and not r["place"] and not any(b[2]["place"] for b in taken):
            what["place"] = place
        before, gave = json.loads(r["tags"] or "[]"), keys(last["gave"])
        have = [t for t in before if t.casefold() not in gave or t.casefold() in keys(tags)]
        known = keys(have) | (keys(day["tags"]) & keys(last["day"]["tags"]))      # said before and not there: the pilot took it off
        more = [t for t in tags if t.casefold() not in known][:max(0, TAGS_MAX - len(have))]
        if have + more != before:
            what["tags"] = have + more
        if what:
            self.describe(session, **what)
        own, was, wrote = r["note"] or "", last["day"]["note"], last["wrote"]
        put, most = note, max(NOTE_MAX, len(own))
        new = renote(own, was, wrote, put)
        if len(new) > most:                                             # only as much of its end as there is room for
            put = note[:max(0, len(note) - (len(new) - most))].rstrip()
            new = renote(own, was, wrote, put)
            new = new if len(new) <= most else own
        if new != own:
            self.set_note(session, new)
        if batch:
            # what of the day's words is there because the device put it there: its next word takes that back
            words["gave"] = [t for t in have + more if (t.casefold() in gave or t in more) and t.casefold() in keys(day["tags"])]
            if note == day["note"] and new == own:
                words["wrote"] = wrote if f"\n{wrote}\n" in f"\n{new}\n" else ""
            elif note == day["note"] and (f"\n{wrote}\n" in f"\n{own}\n" if wrote else new == (f"{own}\n{put}" if own else put)):
                words["wrote"] = put                                    # whole; its new lines beside the pilot's are no word of its own
            self._say(batch, {**done, **words})

    def _said(self, batch: str) -> dict:
        r = self.c.execute("SELECT said FROM batches WHERE id = ?", (batch,)).fetchone()
        return json.loads(r["said"]) if r and r["said"] else {}

    def _say(self, batch: str, said: dict) -> None:
        self.c.execute("UPDATE batches SET said = ? WHERE id = ?", (json.dumps(said), batch))

    def merge_described(self, session: str, into: str) -> None:
        """What `session` says of itself goes to the one it is merged into: its place when that has none (the word
        alone, which defines no place), its tags after that one's."""
        s, t = self.load(session), self.load(into)
        self.c.execute("UPDATE sessions SET place = COALESCE(place, ?), tags = ? WHERE name = ?",
                       (s["place"], json.dumps(list(dict.fromkeys(t["tags"] + s["tags"])), ensure_ascii=False), into))

    # ---- clips and logs ---------------------------------------------------------------------------------------

    def upsert_video(self, session: str, file: str, duration=None, codec=None, missing_since: str | None = None,
                     keep_probe: bool = True, name: str | None = None) -> None:
        """Add or update a clip. With keep_probe, a known duration/codec is not overwritten by None. The readable
        name defaults to the file name without its extension and is kept once set."""
        self.ensure_session(session)
        self.c.execute("""INSERT INTO videos (session, file, name, duration, codec, missing_since) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (session, file) DO UPDATE SET
              name = COALESCE(?, videos.name),
              duration = CASE WHEN excluded.duration IS NULL AND ? THEN videos.duration ELSE excluded.duration END,
              codec = CASE WHEN excluded.codec IS NULL AND ? THEN videos.codec ELSE excluded.codec END,
              missing_since = excluded.missing_since""",
                       (session, file, name or Path(file).stem, duration, codec, missing_since, name, keep_probe, keep_probe))
        self._touch(session)

    def set_video_fields(self, session: str, file: str, **fields) -> None:
        """Set name, cuts (a list), original, original_until, codec, duration, timescale (the factor a mis-stamped clip
        was re-timed by; None = on time) on a clip."""
        allowed = {"name", "cuts", "original", "original_until", "codec", "duration", "timescale"}
        cols = {k: (json.dumps(v) if k == "cuts" and v is not None else v) for k, v in fields.items() if k in allowed}
        if cols:
            self.c.execute(f"UPDATE videos SET {', '.join(k + ' = ?' for k in cols)} WHERE session = ? AND file = ?",
                           (*cols.values(), session, file))
            self._touch(session)

    def names_on(self, date: str) -> list[str]:
        """Every clip name starting with a date, over all sessions: numbering continues across the day's sessions."""
        return [r["name"] for r in self.c.execute("SELECT name FROM videos WHERE name LIKE ?", (date + "_%",))]

    def set_blackbox(self, session: str, files: list[str]) -> None:
        self.ensure_session(session)
        self.c.execute("DELETE FROM blackbox WHERE session = ?", (session,))
        self.c.executemany("INSERT INTO blackbox (session, file, pos) VALUES (?, ?, ?)",
                           [(session, f, i) for i, f in enumerate(files)])
        self._touch(session)

    def set_blackbox_if_there(self, session: str, files: list[str]) -> bool:
        """The session's logs, when the session is still there. A probe that outlived a rename or a merge has the
        old name: it must not make a session of it again. The look and the write are one transaction."""
        with self._whole():
            if not self.exists(session):
                return False
            self.set_blackbox(session, files)
            return True

    def attach(self, session: str, bbl: str) -> list[str]:
        self.c.execute("DELETE FROM detached WHERE session = ? AND file = ?", (session, bbl))
        files = self._blackbox(session)
        if bbl not in files:
            self.set_blackbox(session, files + [bbl])
        return self._blackbox(session)

    def detach(self, session: str, bbl: str) -> list[str]:
        """The log out of the session, with its matches there (they would point at a log the session has not), and
        remembered as taken out, so the refresh does not attach it back by its date."""
        self.c.execute("BEGIN IMMEDIATE")
        try:
            self._detach(session, bbl)
            self.c.execute("COMMIT")
        except Exception:
            self.c.execute("ROLLBACK")
            raise
        self._touch(session)
        return self._blackbox(session)

    def _detach(self, session: str, bbl: str) -> None:
        self.c.execute("DELETE FROM matches WHERE session = ? AND bbl = ?", (session, bbl))
        self.c.execute("DELETE FROM blackbox WHERE session = ? AND file = ?", (session, bbl))
        if self.exists(session):
            self.c.execute("INSERT OR IGNORE INTO detached (session, file) VALUES (?, ?)", (session, bbl))

    def carry_detached(self, session: str, into: str) -> None:
        """A merge: the logs taken out of `session` stay out of `into`, unless `into` has them."""
        self.c.execute("""INSERT OR IGNORE INTO detached (session, file) SELECT ?, file FROM detached WHERE session = ?
            AND file NOT IN (SELECT file FROM blackbox WHERE session = ?)""", (into, session, into))

    def detached(self, session: str) -> set[str]:
        return {r["file"] for r in self.c.execute("SELECT file FROM detached WHERE session = ?", (session,))}

    def move_log(self, session: str, bbl: str, to: str) -> None:
        """A log out of one session (as detach) and into another, in one transaction; `to` must exist."""
        if not self.exists(session):
            raise ValueError(f"{session}: no such session")
        if to == session:
            return
        self.c.execute("BEGIN IMMEDIATE")
        try:
            if not self.exists(to):
                raise ValueError(f"{to}: no such session")
            if bbl not in self._blackbox(session):
                raise ValueError(f"{session}: no log {bbl}")
            if bbl not in self._blackbox(to):
                pos = self.c.execute("SELECT COALESCE(MAX(pos) + 1, 0) FROM blackbox WHERE session = ?", (to,)).fetchone()[0]
                self.c.execute("INSERT INTO blackbox (session, file, pos) VALUES (?, ?, ?)", (to, bbl, pos))
            self.c.execute("DELETE FROM detached WHERE session = ? AND file = ?", (to, bbl))
            self._detach(session, bbl)
            self.c.execute("COMMIT")
        except Exception:
            self.c.execute("ROLLBACK")
            raise
        self._touch(session); self._touch(to)

    # ---- matches ----------------------------------------------------------------------------------------------

    def set_match(self, session: str, video: str, bbl: str, arm: int, offset: float, note: str = "") -> dict:
        self.ensure_session(session)
        self.c.execute("""INSERT INTO matches (session, video, bbl, arm, offset, note) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (session, video, bbl, arm) DO UPDATE SET offset = excluded.offset, note = excluded.note""",
                       (session, video, bbl, arm, round(offset, 2), note))
        self.attach(session, bbl)
        return {"video": video, "bbl": bbl, "arm": arm, "offset": round(offset, 2), "note": note}

    def add_match_if_attached(self, session: str, video: str, bbl: str, arm: int, offset: float, note: str = "",
                              replace: bool = False) -> bool:
        """automatch's write: the match goes in only while the log is in the session, checked in the same statement
        (set_match would attach a log taken out meanwhile back); an existing match stays unless replace. True if
        written."""
        cur = self.c.execute(f"""INSERT INTO matches (session, video, bbl, arm, offset, note)
            SELECT ?, ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM blackbox WHERE session = ? AND file = ?)
            ON CONFLICT (session, video, bbl, arm) DO {"UPDATE SET offset = excluded.offset, note = excluded.note" if replace else "NOTHING"}""",
                             (session, video, bbl, arm, round(offset, 2), note, session, bbl))
        if cur.rowcount:
            self._touch(session)
        return cur.rowcount > 0

    def unmatch(self, session: str, video: str, arm: int | None = None) -> int:
        if arm is None:
            cur = self.c.execute("DELETE FROM matches WHERE session = ? AND video = ?", (session, video))
        else:
            cur = self.c.execute("DELETE FROM matches WHERE session = ? AND video = ? AND arm = ?", (session, video, arm))
        self._touch(session)
        return cur.rowcount

    # ---- moments ----------------------------------------------------------------------------------------------

    def next_id(self, session: str) -> str:
        ids = [r["id"] for r in self.c.execute("SELECT id FROM moments WHERE session = ?", (session,))]
        return f"m{last_moment(ids) + 1:02d}"

    def tag(self, session: str, video: str, start: float, end: float, title: str, tags: list[str], note: str = "",
            metrics: dict | None = None, mid: str | None = None) -> dict:
        """Add a moment, or replace the one with id `mid` (a replace without metrics keeps the stored snapshot)."""
        self.ensure_session(session)
        mid = mid or self.next_id(session)
        self.c.execute("""INSERT INTO moments (session, id, video, start, end, title, tags, note, metrics, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (session, id) DO UPDATE SET video = excluded.video, start = excluded.start, end = excluded.end,
              title = excluded.title, tags = excluded.tags, note = excluded.note,
              metrics = COALESCE(excluded.metrics, moments.metrics),
              updated_at = excluded.updated_at""",
                       (session, mid, video, round(start, 2), round(end, 2), title, json.dumps(tags), note,
                        json.dumps(metrics) if metrics else None, now(), now()))
        self._touch(session)
        return self._moment(self.c.execute("SELECT * FROM moments WHERE session = ? AND id = ?", (session, mid)).fetchone())

    def untag(self, session: str, mid: str) -> bool:
        cur = self.c.execute("DELETE FROM moments WHERE session = ? AND id = ?", (session, mid))
        if cur.rowcount:                                   # the next moment may get this id: a share made from it keeps no pointer
            self.c.execute("UPDATE shares SET moment = NULL WHERE session = ? AND moment = ?", (session, mid))
        self._touch(session)
        return cur.rowcount > 0

    # ---- removal (explicit only) ------------------------------------------------------------------------------

    def purge(self, session: str, video: str | None = None, days: float = 0) -> list[dict]:
        """Remove clips marked missing (one clip, or every clip missing for more than `days`), with their matches
        and moments. Returns what was removed."""
        q = "SELECT file, missing_since FROM videos WHERE session = ? AND missing_since IS NOT NULL"
        rows = [dict(r) for r in self.c.execute(q, (session,))]
        if video:
            rows = [r for r in rows if r["file"] == video]
        else:
            cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
            rows = [r for r in rows if datetime.fromisoformat(r["missing_since"]).timestamp() <= cutoff]
        out = []
        for r in rows:
            n_m = self.c.execute("DELETE FROM matches WHERE session = ? AND video = ?", (session, r["file"])).rowcount
            n_t = self.c.execute("DELETE FROM moments WHERE session = ? AND video = ?", (session, r["file"])).rowcount
            self.c.execute("UPDATE shares SET moment = NULL WHERE session = ? AND video = ?", (session, r["file"]))
            self.c.execute("DELETE FROM videos WHERE session = ? AND file = ?", (session, r["file"]))
            out.append({"video": r["file"], "missing_since": r["missing_since"], "matches": n_m, "moments": n_t})
        if out:
            self._touch(session)
        return out

    def delete_clip(self, session: str, video: str, trash: str | None = None, original: str | None = None) -> dict:
        """A clip's row with its matches and moments (the file is the caller's): {video, matches, moments}. With
        `trash`, where its file went (and `original`, where its original did), the Bin keeps the three as they were,
        so the clip can come back whole."""
        self.c.execute("BEGIN IMMEDIATE")
        try:
            row = self.c.execute("SELECT * FROM videos WHERE session = ? AND file = ?", (session, video)).fetchone()
            if not row:
                raise ValueError(f"{session}: no clip {video}")
            if trash:
                self.c.execute("INSERT OR REPLACE INTO bin (path, session, clip, binned_at) VALUES (?, ?, ?, ?)",
                               (trash, session, json.dumps(self._keep(row, original)), now()))
            n_m = self.c.execute("DELETE FROM matches WHERE session = ? AND video = ?", (session, video)).rowcount
            n_t = self.c.execute("DELETE FROM moments WHERE session = ? AND video = ?", (session, video)).rowcount
            self.c.execute("UPDATE shares SET moment = NULL WHERE session = ? AND video = ?", (session, video))   # the shares stay: the record
            self.c.execute("DELETE FROM videos WHERE session = ? AND file = ?", (session, video))
            self._touch(session)
            self.c.execute("COMMIT")
        except BaseException:
            self.c.execute("ROLLBACK")
            raise
        return {"video": video, "matches": n_m, "moments": n_t}

    # ---- the Bin ----------------------------------------------------------------------------------------------

    def _keep(self, row, original: str | None) -> dict:
        """What the Bin keeps of a clip: its row, its matches, its moments and the shares made from it, as they are,
        and where its original went."""
        at = (row["session"], row["file"])
        return {"row": dict(row),
                "matches": [dict(r) for r in self.c.execute("SELECT * FROM matches WHERE session = ? AND video = ?", at)],
                "moments": [dict(r) for r in self.c.execute("SELECT * FROM moments WHERE session = ? AND video = ? ORDER BY start", at)],
                "shares": [dict(r) for r in self.c.execute("SELECT token, moment FROM shares WHERE session = ? AND video = ?", at)],
                "original": original}

    def bin_rows(self) -> dict[str, dict]:
        """{path: {session, clip (parsed), binned_at, asked_at, error}} for every clip the Bin has a row of."""
        out = {}
        for r in self.c.execute("SELECT * FROM bin WHERE whole IS NULL"):
            out[r["path"]] = {**dict(r), "clip": json.loads(r["clip"]) if r["clip"] else None}
        return out

    def bin_sessions(self) -> dict[str, dict]:
        """{path: {session, whole (parsed), binned_at, asked_at, error}} for every session deleted whole: `path` its
        folder in trash/, `session` the one it comes back as."""
        return {r["path"]: {**dict(r), "whole": json.loads(r["whole"])} for r in self.c.execute("SELECT * FROM bin WHERE whole IS NOT NULL")}

    def running_into(self, session: str) -> bool:
        """A batch is being brought into the session right now."""
        return self.c.execute("SELECT 1 FROM batches WHERE status = 'running' AND session = ?", (session,)).fetchone() is not None

    def attached_to(self, bbl: str) -> list[str]:
        """The sessions that have the log attached."""
        return [r["session"] for r in self.c.execute("SELECT session FROM blackbox WHERE file = ? ORDER BY session", (bbl,))]

    def bin_session(self, session: str, trash: str, clips: dict[str, dict], logs: dict[str, str], rest: list[str]) -> dict:
        """A session whole into the Bin, its rows out of the database: {session, clips, logs, matches, moments}, what
        went. `trash` is its folder there. `clips` says where each clip's files went ({file: {clip, original}}, a clip
        the scan had not seen yet among them), `logs` where each log that left blackbox/ did, `rest` what else its
        folders held. A clip whose file is in the Bin gets the row a clip deleted by itself gets. The session's own
        row (`whole`) keeps what is no clip's: what it says of itself, its logs in their order, the ones taken out by
        hand, and the clips whose file was gone already. The snapshot first, then the session's row, which takes its
        clips, logs, matches and moments with it. One transaction: all of it, or the session as it was."""
        with self._whole():
            row = self.c.execute("SELECT * FROM sessions WHERE name = ?", (session,)).fetchone()
            if not row:
                raise FileNotFoundError(f"{session}: no such session")
            if self.c.execute("SELECT 1 FROM bin WHERE path = ?", (trash,)).fetchone():
                raise ValueError(f"{session}: the bin has a session by this name from today already (bring that one back, or wait a day)")
            doc = {"row": dict(row), "clips": [], "gone": [], "rest": rest, "detached": sorted(self.detached(session)),
                   "blackbox": [{"file": r["file"], "pos": r["pos"], "trash": logs.get(r["file"])}
                                for r in self.c.execute("SELECT file, pos FROM blackbox WHERE session = ? ORDER BY pos", (session,))]}
            rows = self.c.execute("SELECT * FROM videos WHERE session = ? ORDER BY name, file", (session,)).fetchall()
            for v in rows:
                went = clips.get(v["file"]) or {}
                keep = self._keep(v, went.get("original"))
                if went.get("clip"):
                    self.c.execute("INSERT OR REPLACE INTO bin (path, session, clip, binned_at) VALUES (?, ?, ?, ?)",
                                   (went["clip"], session, json.dumps(keep), now()))
                    doc["clips"].append(went["clip"])
                else:
                    doc["gone"].append(keep)                 # no file to wait in trash/: its rows wait here
            unseen = [w["clip"] for f, w in sorted(clips.items()) if w.get("clip") and f not in {v["file"] for v in rows}]
            doc["clips"] += unseen
            out = {"session": session, "clips": len(rows) + len(unseen), "logs": len(doc["blackbox"]),
                   **{t: self.c.execute(f"SELECT COUNT(*) FROM {t} WHERE session = ?", (session,)).fetchone()[0] for t in ("matches", "moments")}}
            self.c.execute("UPDATE shares SET moment = NULL WHERE session = ?", (session,))      # the shares stay: the record
            self.c.execute("DELETE FROM sessions WHERE name = ?", (session,))
            self.c.execute("INSERT INTO bin (path, session, whole, binned_at) VALUES (?, ?, ?, ?)", (trash, session, json.dumps(doc), now()))
        return out

    def short_note(self, path: str) -> dict | None:
        """The batch's note of a clip it put in trash/ (too short to keep, or unreadable), by where it went:
        {batch, source, session, length, error, repair}."""
        r = self.c.execute("SELECT batch, source, session, length, error, repair FROM batch_clips WHERE trash = ?", (path,)).fetchone()
        return dict(r) if r else None

    def unbin_clip(self, path: str, session: str, name: str, original: str | None, original_until: str | None) -> dict:
        """A deleted clip back into `session` from the Bin's row of it: the row (named `name`, its original at
        `original`), its matches and moments as they were (a moment id `session` uses by now gets the next free
        one; one still free stays the moment's), its shares pointed at them, its batch's note pointed at it; the
        Bin's row goes. Without a row (a clip deleted before the Bin kept them) the clip comes back bare. All in one
        transaction: back, or not at all. {video, name, matches, moments}"""
        file = Path(path).name
        with self._whole():
            self.ensure_session(session)
            self._make_way(session, file)
            r = self.c.execute("SELECT clip FROM bin WHERE path = ?", (path,)).fetchone()
            keep = json.loads(r["clip"]) if r and r["clip"] else {}
            matched, moments = self._put_back(keep, session, file, name, original, original_until, self._moment_ids(session, keep.get("moments", [])))
            self.c.execute("DELETE FROM bin WHERE path = ?", (path,))
            self._touch(session)
        return {"video": file, "name": name, "matches": matched, "moments": moments}

    def _moment_ids(self, session: str, moments: list[dict]) -> dict[str, str]:
        """The id each of `moments` comes back under in `session`: its own while that is free, else the next one free,
        after the ones kept."""
        taken = {r["id"] for r in self.c.execute("SELECT id FROM moments WHERE session = ?", (session,))}
        ids = {m["id"]: m["id"] for m in moments if m["id"] not in taken}
        for m in moments:
            if m["id"] not in ids:
                ids[m["id"]] = f"m{last_moment(taken | set(ids.values())) + 1:02d}"
        return ids

    def _put_back(self, keep: dict, session: str, file: str, name: str, original: str | None, original_until: str | None,
                  ids: dict[str, str], missing: str | None = None) -> tuple[int, int]:
        """What the Bin kept of a clip (`keep`) written back into `session`, inside the caller's transaction: its row
        (`missing`: its file was gone already when it went), its matches on the logs the session has (a log taken
        out since takes its matches along), its moments under `ids`, its shares pointed at them, its batch's note
        pointed at it. (matches, moments) as they came back."""
        row = {**keep.get("row", {}), "session": session, "file": file, "name": name, "original": original,
               "original_until": original_until if original else None, "missing_since": missing}
        cols = [c["name"] for c in self.c.execute("PRAGMA table_info(videos)") if c["name"] in row]
        self.c.execute(f"INSERT INTO videos ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [row[c] for c in cols])
        matched = 0
        for m in keep.get("matches", []):
            matched += self.c.execute("INSERT OR IGNORE INTO matches (session, video, bbl, arm, offset, note) SELECT ?, ?, ?, ?, ?, ? "
                                      "WHERE EXISTS (SELECT 1 FROM blackbox WHERE session = ? AND file = ?)",
                                      (session, file, m["bbl"], m["arm"], m["offset"], m["note"], session, m["bbl"])).rowcount
        moments = keep.get("moments", [])
        for m in moments:
            self.c.execute("INSERT INTO moments (session, id, video, start, end, title, tags, note, metrics, created_at, updated_at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (session, ids[m["id"]], file, m["start"], m["end"], m["title"], m["tags"],
                                                                     m["note"], m["metrics"], m["created_at"], now()))
        for sh in keep.get("shares", []):
            self.c.execute("UPDATE shares SET session = ?, moment = ? WHERE token = ? AND video = ?",
                           (session, ids.get(sh["moment"]) if sh["moment"] else None, sh["token"], file))
        self.c.execute("UPDATE batch_clips SET session = ? WHERE file = ?", (session, file))
        return matched, len(moments)

    def unbin_session(self, path: str, session: str, clips: list[dict]) -> dict:
        """A session deleted whole back out of the Bin as `session`: {session, clips, logs, matches, moments}, what
        came back. With no session by that name it is made again as it said itself (dated by the name it comes back
        under); into one there is it comes as a merge brings one, that one's note and tags first and its place kept.
        The parents before what hangs on them: the session, then its logs in their order (after the ones a session
        there has) and the ones taken out by hand out again, then `clips` ([{file, path (its row in the Bin; none for a
        clip whose file was gone when it went), name, original, original_until}]) with their matches and moments, a
        moment id the session uses by now the next free one after the ones kept. Its rows in the Bin go. One
        transaction: back, or not at all."""
        with self._whole():
            r = self.c.execute("SELECT whole FROM bin WHERE path = ?", (path,)).fetchone()
            if not r or not r["whole"]:
                raise FileNotFoundError(f"{path}: not a session in the bin")
            doc = json.loads(r["whole"])
            kept, there = doc["row"], self.c.execute("SELECT * FROM sessions WHERE name = ?", (session,)).fetchone()
            if there is None:
                row = {**kept, "name": session, "date": kept["date"] if session == kept["name"] else session[:10], "updated_at": now()}
                if row.get("place"):
                    row["place"] = self._place_named(row["place"]) or row["place"]     # as the list spells it now
                cols = [c["name"] for c in self.c.execute("PRAGMA table_info(sessions)") if c["name"] in row]
                self.c.execute(f"INSERT INTO sessions ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [row[c] for c in cols])
            else:
                self.c.execute("UPDATE sessions SET note = ?, place = COALESCE(place, ?), tags = ? WHERE name = ?",
                               ("\n".join(x for x in (there["note"], kept.get("note")) if x), kept.get("place"),
                                json.dumps(list(dict.fromkeys(json.loads(there["tags"]) + json.loads(kept.get("tags") or "[]"))), ensure_ascii=False), session))
            have = self._blackbox(session)
            last = self.c.execute("SELECT COALESCE(MAX(pos), -1) FROM blackbox WHERE session = ?", (session,)).fetchone()[0]
            for b in doc["blackbox"]:
                if b["file"] not in have:
                    last = b["pos"] if there is None else last + 1
                    self.c.execute("INSERT INTO blackbox (session, file, pos) VALUES (?, ?, ?)", (session, b["file"], last))
                    self.c.execute("DELETE FROM detached WHERE session = ? AND file = ?", (session, b["file"]))
            for f in doc["detached"]:
                if f not in self._blackbox(session):
                    self.c.execute("INSERT OR IGNORE INTO detached (session, file) VALUES (?, ?)", (session, f))
            keeps = []
            for c in clips:
                if c.get("path"):
                    b = self.c.execute("SELECT clip FROM bin WHERE path = ?", (c["path"],)).fetchone()
                    keeps.append(json.loads(b["clip"]) if b and b["clip"] else {})
                else:
                    keeps.append(next(k for k in doc["gone"] if k["row"]["file"] == c["file"]))
            ids = self._moment_ids(session, [m for k in keeps for m in k.get("moments", [])])
            matched = moments = 0
            for c, keep in zip(clips, keeps):
                self._make_way(session, c["file"])
                n = self._put_back(keep, session, c["file"], c["name"], c.get("original"), c.get("original_until"), ids,
                                   missing=None if c.get("path") else keep["row"].get("missing_since"))
                matched, moments = matched + n[0], moments + n[1]
            self.c.executemany("DELETE FROM bin WHERE path = ?", [(c["path"],) for c in clips if c.get("path")] + [(path,)])
            self._touch(session)
        return {"session": session, "clips": len(clips), "logs": len(doc["blackbox"]), "matches": matched, "moments": moments}

    def _make_way(self, session: str, file: str) -> None:
        """A row by the clip's file name: refused, unless it is the bare one a scan makes of the file on its way back
        (named by its file, no note or original, no match or moment): that one goes."""
        r = self.c.execute("SELECT name, note, original FROM videos WHERE session = ? AND file = ?", (session, file)).fetchone()
        if not r:
            return
        if r["name"] not in (None, Path(file).stem) or r["note"] or r["original"] or self.c.execute(
                "SELECT 1 FROM matches WHERE session = ? AND video = ? UNION ALL SELECT 1 FROM moments WHERE session = ? AND video = ?",
                (session, file, session, file)).fetchone():
            raise ValueError(f"{session}: has a clip {file} already")
        self.c.execute("DELETE FROM videos WHERE session = ? AND file = ?", (session, file))

    def ask_back(self, path: str, session: str | None = None) -> None:
        """A clip asked back out of the Bin (into `session`, else where it would go by then; a session asked for
        before stands): the server's turn brings it in. Asking again clears the failure of the try before. The time
        is exact to the microsecond: a turn tells a clip asked again while it ran from the one it took."""
        self.c.execute("INSERT INTO bin (path, session, asked_at) VALUES (?, ?, ?) ON CONFLICT (path) DO UPDATE SET "
                       "session = COALESCE(excluded.session, bin.session), asked_at = excluded.asked_at, error = NULL",
                       (path, session, datetime.now(timezone.utc).isoformat()))

    def bin_failed(self, path: str, error: str, first: bool = False, asked: str | None = None) -> None:
        """A clip asked back did not come: why (with `first`, only when no reason is noted yet; with `asked`, only
        when it was not asked again since)."""
        self.c.execute(f"UPDATE bin SET error = {'COALESCE(error, ?)' if first else '?'} WHERE path = ?"
                       + (" AND asked_at = ?" if asked else ""), (error, path) + ((asked,) if asked else ()))

    def forget_bin(self, paths: list[str]) -> None:
        self.c.executemany("DELETE FROM bin WHERE path = ?", [(p,) for p in paths])

    def rehome_bin(self, session: str, into: str) -> None:
        """The deleted clips of a session merged into another come back into the other."""
        self.c.execute("UPDATE bin SET session = ? WHERE session = ?", (into, session))

    # ---- editing sessions -------------------------------------------------------------------------------------

    def rename_session(self, old: str, new: str, **what) -> None:
        """Rename a session (and everything that names it); the date becomes the new name's first ten characters.
        `what` else it says of itself from now on (as `describe` takes it) is the same write."""
        if self.exists(new):
            raise ValueError(f"session {new} exists")
        row = self.c.execute("SELECT * FROM sessions WHERE name = ?", (old,)).fetchone()
        if not row:
            raise ValueError(f"session {old}: no such session")
        with self._whole():
            self.c.execute("INSERT INTO sessions (name, date, note, place, tags, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (new, new[:10], row["note"], row["place"], row["tags"], row["created_at"], now()))
            for t in ("videos", "blackbox", "detached", "matches", "moments", "batch_clips", "shares", "bin"):
                self.c.execute(f"UPDATE {t} SET session = ? WHERE session = ?", (new, old))
            self.c.execute("UPDATE videos SET original = replace(original, ?, ?) WHERE session = ? AND original LIKE ?",
                           (f"originals/{old}/", f"originals/{new}/", new, f"originals/{old}/%"))   # the folder moves too
            self.c.execute("UPDATE batches SET session = ? WHERE session = ?", (new, old))
            self.c.execute("DELETE FROM sessions WHERE name = ?", (old,))
            if what:
                self.describe(new, **what)

    def move_clip(self, session: str, file: str, to: str) -> None:
        """A clip and its matches and moments go to another session (the file keeps its name: it is the id)."""
        if to == session:
            return
        self.ensure_session(to, to[:10])
        self.c.execute("BEGIN IMMEDIATE")   # the write lock first: a read-then-write transaction cannot wait out a concurrent commit
        try:
            # moment ids count per session (m01, m02, ...): one that `to` already uses gets the next free id there
            for r in self.c.execute("SELECT id FROM moments WHERE session = ? AND video = ? ORDER BY start", (session, file)).fetchall():
                taken = self.c.execute("SELECT 1 FROM moments WHERE session = ? AND id = ?", (to, r["id"])).fetchone()
                new_id = self.next_id(to) if taken else r["id"]
                self.c.execute("UPDATE moments SET session = ?, id = ? WHERE session = ? AND id = ?", (to, new_id, session, r["id"]))
                self.c.execute("UPDATE shares SET session = ?, moment = ? WHERE session = ? AND video = ? AND moment = ?",   # a share follows its moment's new id
                               (to, new_id, session, file, r["id"]))
            self.c.execute("UPDATE matches SET session = ? WHERE session = ? AND video = ?", (to, session, file))
            self.c.execute("UPDATE batch_clips SET session = ? WHERE session = ? AND file = ?", (to, session, file))
            self.c.execute("UPDATE shares SET session = ? WHERE session = ? AND video = ?", (to, session, file))   # the rest: no moment, or one kept its id
            self.c.execute("UPDATE videos SET session = ? WHERE session = ? AND file = ?", (to, session, file))
            self.c.execute("COMMIT")
        except Exception:
            self.c.execute("ROLLBACK")
            raise
        self._touch(session); self._touch(to)

    def delete_session(self, session: str) -> None:
        self.c.execute("DELETE FROM sessions WHERE name = ?", (session,))

    # ---- ingest batches ---------------------------------------------------------------------------------------

    @staticmethod
    def _batch(r) -> dict:
        b = dict(r)
        b["progress"] = json.loads(b["progress"]) if b["progress"] else None
        b["result"] = json.loads(b["result"]) if b["result"] else None
        b["said"] = json.loads(b["said"]) if b["said"] else {}          # the store's own: `_placed` takes it off again
        return b

    def batches(self) -> list[dict]:
        return self._placed(self._records([self._batch(r) for r in self.c.execute("SELECT * FROM batches ORDER BY started_at")]))

    def batch(self, batch: str) -> dict | None:
        r = self.c.execute("SELECT * FROM batches WHERE id = ?", (batch,)).fetchone()
        return self._placed(self._records([self._batch(r)], batch))[0] if r else None

    def _placed(self, batches: list[dict]) -> list[dict]:
        """Each batch's `place`: the place of the session it is in now, when that has one, and until that session is
        made (its first clip is still being compressed) the one it was filed for. A key of a date and an id says
        nothing, so whoever lists a batch says the place beside its day."""
        places = {r["name"]: r["place"] for r in self.c.execute("SELECT name, place FROM sessions")}
        for b in batches:
            place = places.get(b["session"], b.pop("said").get("planned"))
            if b["session"] and place:
                b["place"] = place
        return batches

    def _records(self, batches: list[dict], only: str | None = None) -> list[dict]:
        """A batch's result as it stands now, from what its runs noted (every run's: a retry with nothing left
        to do does not hide what the run before it brought): its clips by their names where they are now (a move,
        a merge or a rename takes them along), its logs still attached, the clips deleted since (`gone`), the ones
        too short to keep (`short`) or that could not be read (`broken`) and the ones rebuilt from a recording that
        never finished (`repaired`), all by the names they came in under; the exit of its last automatch when that
        failed (`automatch`, as its run wrote it); and the session most of its clips
        are in now (the first clip's of a tie). With no clip left, the batch stays in its own session (a merge or a
        rename keeps it current) while a log of it is attached there, else it is where most of its logs are. A
        batch with no notes keeps the result its run wrote."""
        where, args = ("WHERE bc.batch = ?", (only,)) if only else ("", ())
        notes: dict[str, list] = {}
        for r in self.c.execute(
                "SELECT bc.batch, bc.source, bc.file, bc.trash, bc.error, bc.repair, v.session AS at, v.name FROM batch_clips bc "
                f"LEFT JOIN videos v ON v.session = bc.session AND v.file = bc.file {where} ORDER BY v.name, bc.source", args):
            notes.setdefault(r["batch"], []).append(r)
        if not notes:
            return batches
        # a log is found by its file name, one file in blackbox/; it can be attached to several sessions (the scan
        # gives a day's logs to a session of that day with none of its own)
        attached: dict[str, list[str]] = {}
        for r in self.c.execute("SELECT session, file FROM blackbox ORDER BY session"):
            attached.setdefault(r["file"], []).append(r["session"])
        for b in batches:
            rows = notes.get(b["id"])
            if not rows:
                continue
            clips, logs, gone, short, broken, repaired, at = [], [], [], [], [], [], []
            for r in rows:
                if r["repair"]:
                    repaired.append(r["source"])
                if r["trash"]:
                    (broken if r["error"] else short).append(r["source"])
                elif r["source"].lower().endswith(".bbl"):
                    if r["file"] in attached and r["file"] not in logs:      # two of a batch's names can be one file
                        logs.append(r["file"])
                elif r["at"]:
                    clips.append(r["name"] or r["file"])
                    at.append(r["at"])
                else:
                    gone.append(r["source"])
            for f in (b["result"] or {}).get("logs", []):     # a log its run attached before logs were noted
                if f in attached and f not in logs:
                    logs.append(f)
            b["result"] = {"clips": clips, "logs": logs, **{k: v for k, v in (("gone", gone), ("short", short), ("broken", broken),
                                                                              ("repaired", sorted(repaired))) if v},
                           **{k: v for k, v in (b["result"] or {}).items() if k == "automatch"}}   # how its last automatch ended
            if not at and not any(b["session"] in attached[f] for f in logs):
                at = [s for f in logs for s in attached[f]]
            if at:
                b["session"] = max(dict.fromkeys(at), key=at.count)      # the most, the first of a tie
        return batches

    def set_batch(self, batch: str, **fields) -> None:
        allowed = {"status", "session", "date", "started_at", "finished_at", "error", "progress", "result", "device", "committed_at"}
        cols = {k: (json.dumps(v) if k in ("progress", "result") and v is not None else v) for k, v in fields.items() if k in allowed}
        self.c.execute("INSERT OR IGNORE INTO batches (id, status) VALUES (?, 'pending')", (batch,))
        if cols:
            self.c.execute(f"UPDATE batches SET {', '.join(k + ' = ?' for k in cols)} WHERE id = ?", (*cols.values(), batch))

    def batch_clips(self, batch: str) -> dict:
        return {r["source"]: r["file"] for r in self.c.execute("SELECT source, file FROM batch_clips WHERE batch = ?", (batch,))}

    def add_batch_clip(self, batch: str, source: str, file: str, session: str, trash: str | None = None, length: float | None = None,
                       error: str | None = None, repair: str | None = None) -> None:
        self.c.execute("INSERT OR REPLACE INTO batch_clips (batch, source, file, session, trash, length, error, repair) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (batch, source, file, session, trash, length, error, repair))

    def run_batch(self, batch: str, started_at: str) -> None:
        """A run of the batch begins: the failure a run before it left is kept as the one this run answers."""
        self.set_batch(batch)
        self.c.execute("UPDATE batches SET status = 'running', started_at = ?, retried = COALESCE(error, retried), error = NULL "
                       "WHERE id = ?", (started_at, batch))

    def retry_batch(self, batch: str) -> bool:
        """A failed batch back to pending, its failure kept as the one the retry answers (the inbox shows it). False
        when there is no failed batch by that id: one done, or pending already, stays as it is."""
        return self.c.execute("UPDATE batches SET status = 'pending', retried = COALESCE(error, retried), error = NULL "
                              "WHERE id = ? AND status = 'failed'", (batch,)).rowcount == 1

    def file_batch(self, batch: str, session: str, place: str | None = None, says: dict | None = None) -> str:
        """The session a run files the batch under: the one it has from a run before (a merge or a rename since
        took it along), else `session`, the one its sidecar names, at `place`. Its date is that session's. `says` is
        what its sidecar says of that session, kept for a session made for it after the sidecar is gone
        (`batch_says`)."""
        if (place or says) and not self._said(batch):
            self._say(batch, {**({"planned": place} if place else {}), **({"says": says} if says else {})})
        self.c.execute("UPDATE batches SET session = COALESCE(session, ?) WHERE id = ?", (session, batch))
        self.c.execute("UPDATE batches SET date = substr(session, 1, 10) WHERE id = ?", (batch,))
        return self.c.execute("SELECT session FROM batches WHERE id = ?", (batch,)).fetchone()["session"]

    def batch_says(self, batch: str) -> dict | None:
        """What the batch's sidecar said of its session ({place, tags, note, made, day}, as `arrive` takes them), for
        a session made for it later: a batch of clips too short to keep makes none, until one is brought back out of
        the Bin. None for a batch filed before its words were kept."""
        return self._said(batch).get("says")

    def fail_interrupted(self, error: str) -> list[str]:
        """The batches a run left running when the server stopped (a redeploy mid-ingest: the run was its child),
        failed with `error`, so the player's retry and the device's take them again."""
        ids = [r["id"] for r in self.c.execute("SELECT id FROM batches WHERE status = 'running' ORDER BY id")]
        self.c.execute("UPDATE batches SET status = 'failed', error = ?, progress = NULL WHERE status = 'running'", (error,))
        return ids

    def short_clips(self, batch: str) -> dict[str, dict]:
        """The batch's clips it put in trash/ (too short to keep, or unreadable): {source name: {length, error, repair}}."""
        return {r["source"]: {"length": r["length"], "error": r["error"], "repair": r["repair"]} for r in self.c.execute(
            "SELECT source, length, error, repair FROM batch_clips WHERE batch = ? AND trash IS NOT NULL", (batch,))}

    def disown(self, session: str, into: str) -> None:
        """Before `session` is merged into `into`: a tag or a note both have is there once from then on, and one of
        the two may be the pilot's, so it is no longer a device's to take back."""
        a, b = self.load(session), self.load(into)
        both = {t.casefold() for t in a["tags"]} & {t.casefold() for t in b["tags"]}
        for r in self.c.execute("SELECT id, said FROM batches WHERE session IN (?, ?) AND said IS NOT NULL", (session, into)).fetchall():
            said = json.loads(r["said"])
            if "tags" not in said:
                continue
            said["gave"] = [t for t in said["gave"] if t.casefold() not in both]
            if all(f"\n{said['wrote']}\n" in f"\n{s['note']}\n" for s in (a, b)):
                said["wrote"] = ""
            self._say(r["id"], said)

    def rehome_batches(self, session: str, into: str) -> None:
        """The batches filed under a session merged into another: theirs is the other now."""
        self.c.execute("UPDATE batches SET session = ? WHERE session = ?", (into, session))

    def record_log(self, batch: str, source: str, session: str, bbl: str, said: dict | None = None) -> None:
        """A log a batch brought, attached to its session, and noted as the batch's (under batch_clips, with the
        clips: the retry's size check passes a log no longer in the batch), in one transaction."""
        with self._arriving(session, said):
            self.ensure_session(session)
            self.attach(session, bbl)
            self.add_batch_clip(batch, source, bbl, session)

    def record_ingested(self, batch: str, source: str, session: str, file: str, name: str, duration, codec, repair: str | None = None,
                        said: dict | None = None, **fields) -> None:
        """An ingested clip: its row, its fields and the batch's note of it, in one transaction. A clip is either
        recorded and done for the retry, or not there at all (half a row would show as missing and use up a number),
        nor its session when it made one."""
        with self._arriving(session, said):
            self.upsert_video(session, file, duration, codec, name=name)       # the session with it, when it makes one
            self.set_video_fields(session, file, **fields)
            self.add_batch_clip(batch, source, file, session, repair=repair)

    # ---- fingerprints -------------------------------------------------------------------------------------------

    def note_fingerprint(self, batch: str, source: str, fingerprint: str, over: bool = True) -> None:
        """The fingerprint of a clip a batch brought, over the one noted under that name before (another file
        pushed over it); without `over`, only when none is noted under that name. `batch` '' and the clip's file
        for a clip no batch noted."""
        self.c.execute(f"INSERT OR {'REPLACE' if over else 'IGNORE'} INTO fingerprints (batch, source, fingerprint) VALUES (?, ?, ?)",
                       (batch, source, fingerprint))

    def set_fingerprints(self, batch: str, prints: dict[str, str]) -> None:
        """What a batch brings as its commit names it, {source: fingerprint}, in place of what a commit before it
        noted: one cut short before the batch moved, since when the device took a clip out. Never in place of what
        is noted of a clip the batch took in (batch_clips), nor under the name of one: ingest takes no clip twice,
        so a file committed under that name since is not the batch's, and a done batch would be said to have it.
        In one transaction."""
        with self._whole():
            self.forget_fingerprints(batch)
            self.c.executemany("INSERT INTO fingerprints (batch, source, fingerprint) SELECT ?, ?, ? WHERE NOT EXISTS "
                               "(SELECT 1 FROM batch_clips WHERE batch = ? AND source = ?)",
                               [(batch, source, fingerprint, batch, source) for source, fingerprint in prints.items()])

    def forget_fingerprints(self, batch: str) -> None:
        """What is noted of a batch's clips that it has not taken in, gone: what a commit noted of a batch it never
        moved into the inbox. What is noted of a clip the batch took in stays, as it does for good. Taken in is
        recorded (batch_clips): a clip a run took out of the inbox and stopped on is not, so this is for a batch
        no run has begun on."""
        self.c.execute("DELETE FROM fingerprints WHERE batch = ? AND NOT EXISTS (SELECT 1 FROM batch_clips bc "
                       "WHERE bc.batch = fingerprints.batch AND bc.source = fingerprints.source)", (batch,))

    def noted_ahead(self) -> list[str]:
        """The pending batches from devices with something noted of a clip they have not taken in: the ones waiting
        for ingest in the inbox, and the ones a commit noted and was cut short before it moved them there."""
        return [r["id"] for r in self.c.execute(         # from the batches: the few pending ones, each one's notes by its id
            "SELECT b.id FROM batches b WHERE b.status = 'pending' AND b.device IS NOT NULL AND EXISTS "
            "(SELECT 1 FROM fingerprints f WHERE f.batch = b.id AND NOT EXISTS "
            "(SELECT 1 FROM batch_clips bc WHERE bc.batch = f.batch AND bc.source = f.source)) ORDER BY b.id")]

    def fingerprints(self, asked) -> dict[str, str]:
        """Of the fingerprints `asked`, the ones noted: 'have' for a clip a batch that is done took in, and for one
        held from before that no batch noted; 'arriving' for one that only batches still on their way bring. A done
        batch has what it noted as its own (batch_clips): a clip it never took in is not had by its being done."""
        out: dict[str, str] = {}
        asked = list(asked)
        for i in range(0, len(asked), 500):
            part = asked[i:i + 500]
            for r in self.c.execute(
                    "SELECT f.fingerprint, "
                    "MAX(f.batch = '' OR (COALESCE(b.status, '') = 'done' AND bc.batch IS NOT NULL)) AS have, "
                    "MAX(f.batch != '' AND COALESCE(b.status, '') != 'done') AS arriving "
                    "FROM fingerprints f LEFT JOIN batches b ON b.id = f.batch "
                    "LEFT JOIN batch_clips bc ON bc.batch = f.batch AND bc.source = f.source "
                    f"WHERE f.fingerprint IN ({', '.join('?' * len(part))}) GROUP BY f.fingerprint", part):
                if r["have"] or r["arriving"]:
                    out[r["fingerprint"]] = "have" if r["have"] else "arriving"
        return out

    def unprinted(self) -> list[tuple[str, str, str]]:
        """The clips with no fingerprint noted, each with where its bytes as they came would be, under the data dir:
        (batch, source, place), by the batch's note of the clip, or ('', the clip's file) for one no batch noted.
        A clip in a session by its original; one ingest put in trash/ (too short to keep, unreadable) by its place
        there, unless it was rebuilt (the rebuild lies there, and what came is gone); a deleted one in the Bin by
        where its original went, a clip of a session deleted whole among them (one whose file was gone by then is
        kept on the session's own row)."""
        noted = {(r["batch"], r["source"]) for r in self.c.execute("SELECT batch, source FROM fingerprints")}
        by_file = {r["file"]: (r["batch"], r["source"]) for r in self.c.execute("SELECT batch, source, file FROM batch_clips WHERE file != ''")}
        out = [(r["batch"], r["source"], r["trash"]) for r in self.c.execute(
            "SELECT batch, source, trash FROM batch_clips WHERE trash IS NOT NULL AND repair IS NULL")]
        kept = [(r["file"], r["original"]) for r in self.c.execute("SELECT file, original FROM videos WHERE original IS NOT NULL")]
        binned = [b["clip"] for b in self.bin_rows().values()] + [k for b in self.bin_sessions().values() for k in b["whole"].get("gone") or []]
        kept += [(k["row"]["file"], k["original"]) for k in binned if (k or {}).get("original") and (k.get("row") or {}).get("file")]
        out += [(*by_file.get(file, ("", file)), place) for file, place in kept]
        return [x for x in out if x[:2] not in noted]

    def expired_originals(self, before: str) -> list[tuple[str, str, str]]:
        return [(r["session"], r["file"], r["original"]) for r in self.c.execute(
            "SELECT session, file, original FROM videos WHERE original IS NOT NULL AND original_until IS NOT NULL AND original_until < ?", (before,))]

    def backup_to(self, path: Path) -> None:
        """A consistent copy of the whole database (SQLite's online backup)."""
        dst = sqlite3.connect(path)
        try:
            self.c.backup(dst)
        finally:
            dst.close()

    # ---- tag vocabulary ---------------------------------------------------------------------------------------

    def tags(self) -> dict:
        """{categories: [{name, color, pos}], tags: [{name, category, color, pos}]}, both in display order."""
        return {"categories": [dict(r) for r in self.c.execute("SELECT name, color, pos FROM tag_categories ORDER BY pos")],
                "tags": [dict(r) for r in self.c.execute("SELECT name, category, color, pos FROM tags ORDER BY pos")]}

    @staticmethod
    def _color(color: str | None) -> str | None:
        """#rrggbb, or None/'' as given: the player puts it into an attribute and a style, so nothing else goes in."""
        if color not in (None, "") and not (isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color)):
            raise ValueError(f"{color!r}: not a colour (#rrggbb)")
        return color

    def set_category(self, name: str, color: str | None = None) -> dict:
        """Create a category (colour required) or change its colour; the position is kept."""
        color = self._color(color)
        row = self.c.execute("SELECT * FROM tag_categories WHERE name = ?", (name,)).fetchone()
        if row:
            if color:
                self.c.execute("UPDATE tag_categories SET color = ? WHERE name = ?", (color, name))
        else:
            if not color:
                raise ValueError(f"category {name}: a colour is needed to create it")
            pos = self.c.execute("SELECT COALESCE(MAX(pos) + 1, 0) FROM tag_categories").fetchone()[0]
            self.c.execute("INSERT INTO tag_categories (name, color, pos) VALUES (?, ?, ?)", (name, color, pos))
        return dict(self.c.execute("SELECT name, color, pos FROM tag_categories WHERE name = ?", (name,)).fetchone())

    def set_tag(self, name: str, category: str, color: str | None = None) -> dict:
        """Define a tag in a category, or move it there; color None keeps the colour, '' clears it."""
        color = self._color(color)
        if not self.c.execute("SELECT 1 FROM tag_categories WHERE name = ?", (category,)).fetchone():
            raise ValueError(f"category {category}: no such category")
        row = self.c.execute("SELECT * FROM tags WHERE name = ?", (name,)).fetchone()
        if row:
            self.c.execute("UPDATE tags SET category = ?, color = ? WHERE name = ?",
                           (category, row["color"] if color is None else (color or None), name))
        else:
            pos = self.c.execute("SELECT COALESCE(MAX(pos) + 1, 0) FROM tags").fetchone()[0]
            self.c.execute("INSERT INTO tags (name, category, color, pos) VALUES (?, ?, ?, ?)", (name, category, color or None, pos))
        return dict(self.c.execute("SELECT name, category, color, pos FROM tags WHERE name = ?", (name,)).fetchone())

    def delete_tag(self, name: str) -> bool:
        """Drop the definition; moments keep the tag as free text."""
        return self.c.execute("DELETE FROM tags WHERE name = ?", (name,)).rowcount > 0

    def delete_category(self, name: str) -> bool:
        used = [r["name"] for r in self.c.execute("SELECT name FROM tags WHERE category = ?", (name,))]
        if used:
            raise ValueError(f"category {name} still has tags: {', '.join(used)}")
        return self.c.execute("DELETE FROM tag_categories WHERE name = ?", (name,)).rowcount > 0

    # ---- devices -------------------------------------------------------------------------------------------------

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()       # the token is 32 random bytes: a plain hash is enough

    def add_device(self, name: str) -> dict:
        """A new device: {id, name, token, created_at}. The token is in this answer and nowhere else."""
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60 or any(ord(c) < 32 for c in name):
            raise ValueError("a device's name is one line of 1 to 60 characters")
        d = {"id": "d" + secrets.token_hex(5), "name": name.strip(), "token": secrets.token_urlsafe(32), "created_at": now()}
        self.c.execute("INSERT INTO devices (id, name, token_hash, created_at) VALUES (?, ?, ?, ?)",
                       (d["id"], d["name"], self._token_hash(d["token"]), d["created_at"]))
        return d

    def devices(self) -> list[dict]:
        """Every device ever paired, in the order they were (the stamps are whole seconds: the rows' own order tells)."""
        return [dict(r) for r in self.c.execute("SELECT id, name, created_at, last_seen_at, revoked_at FROM devices ORDER BY rowid")]

    def device_for(self, token) -> dict | None:
        """The device a token belongs to ({id, name}), noted as seen now; None for a wrong or a revoked one."""
        if not isinstance(token, str) or not token:
            return None
        r = self.c.execute("SELECT id, name, last_seen_at FROM devices WHERE token_hash = ? AND revoked_at IS NULL", (self._token_hash(token),)).fetchone()
        if r is None:
            return None
        if (r["last_seen_at"] or "")[:16] != now()[:16]:        # to the minute: an upload is many requests
            self.c.execute("UPDATE devices SET last_seen_at = ? WHERE id = ?", (now(), r["id"]))
        return {"id": r["id"], "name": r["name"]}

    def revoke_device(self, device: str) -> bool:
        return self.c.execute("UPDATE devices SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (now(), device)).rowcount > 0

    # ---- settings ------------------------------------------------------------------------------------------------

    def setting(self, key: str) -> dict | None:
        """{value, updated_at} of a setting, or None."""
        r = self.c.execute("SELECT value, updated_at FROM settings WHERE key = ?", (key,)).fetchone()
        return {"value": json.loads(r["value"]), "updated_at": r["updated_at"]} if r else None

    def set_setting(self, key: str, value, etag: str | None = None) -> dict:
        """Store a setting. With `etag` (a hash of the document the writer started from, etag_of), the
        write is refused when the stored document is not that one any more: two writers never lose each other's
        changes silently."""
        if etag is not None:
            row = self.setting(key)
            if etag_of(row["value"] if row else None) != etag:
                raise ValueError(f"{key}: changed since you loaded it; load it again and redo the change")
        stamp = now()
        self.c.execute("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                       (key, json.dumps(value, allow_nan=False), stamp))
        self.c.commit()
        return {"value": value, "updated_at": stamp}

    def delete_setting(self, key: str) -> bool:
        n = self.c.execute("DELETE FROM settings WHERE key = ?", (key,)).rowcount
        self.c.commit()
        return n > 0

    def tag_usage(self, session: str | None = None) -> dict:
        """{tag: number of moments carrying it}, over one session or all."""
        q, args = "SELECT tags FROM moments", ()
        if session:
            q, args = q + " WHERE session = ?", (session,)
        out: dict[str, int] = {}
        for r in self.c.execute(q, args):
            for t in _words(r["tags"]):
                out[t] = out.get(t, 0) + 1
        return out

    # ---- shares (#57) ------------------------------------------------------------------------------------------

    @staticmethod
    def _share(r) -> dict:
        """A share row with its state: active, expired (past expires_at) or revoked. sticks and audio are booleans
        (None on a row from before they were kept)."""
        d = dict(r)
        d["state"] = "revoked" if d["revoked_at"] else ("expired" if d["expires_at"] and d["expires_at"] <= now() else "active")
        for k in ("sticks", "audio"):
            d[k] = None if d.get(k) is None else bool(d[k])
        return d

    def add_share(self, token: str, session: str, video: str, moment: str | None, start: float, end: float, text: str,
                  expires_at: str | None, sticks: bool | None = None, audio: bool | None = None, poster: float | None = None) -> dict:
        self.c.execute("INSERT INTO shares (token, session, video, moment, start, end, text, created_at, expires_at, sticks, audio, poster) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (token, session, video, moment, start, end, text, now(), expires_at,
                        None if sticks is None else int(sticks), None if audio is None else int(audio), poster))
        return self.share(token)

    def update_share(self, token: str, **fields) -> dict | None:
        """An edit of a share that is up: start, end, text, expires_at, sticks, audio, poster (the ones given); the
        row as it is then, or None for an unknown token."""
        allowed = {"start", "end", "text", "expires_at", "sticks", "audio", "poster"}
        cols = {k: (None if v is None else int(v)) if k in ("sticks", "audio") else v for k, v in fields.items() if k in allowed}
        if cols:
            self.c.execute(f"UPDATE shares SET {', '.join(k + ' = ?' for k in cols)} WHERE token = ?", (*cols.values(), token))
        return self.share(token)

    def share(self, token: str) -> dict | None:
        r = self.c.execute("SELECT * FROM shares WHERE token = ?", (token,)).fetchone()
        return self._share(r) if r else None

    def shares(self, all: bool = False) -> list[dict]:
        """The active shares, oldest first; with `all` the expired and revoked ones too."""
        rows = [self._share(r) for r in self.c.execute("SELECT * FROM shares ORDER BY created_at, token")]
        return rows if all else [r for r in rows if r["state"] == "active"]

    def revoke_share(self, token: str) -> bool:
        """Mark a share revoked (once). True when it was not yet."""
        return self.c.execute("UPDATE shares SET revoked_at = ? WHERE token = ? AND revoked_at IS NULL", (now(), token)).rowcount > 0

    def mark_down(self, token: str) -> bool:
        """The bundle is out of the world, here and wherever it was pushed (once)."""
        return self.c.execute("UPDATE shares SET down_at = ? WHERE token = ? AND down_at IS NULL", (now(), token)).rowcount > 0

    # ---- import of the old session.json files -----------------------------------------------------------------

    def import_json(self, path: Path) -> dict:
        """Upsert one videos/<session>/session.json (the pre-database format). Idempotent."""
        s = json.loads(Path(path).read_text())
        name = s["session"]
        self.ensure_session(name, s.get("date"))
        if s.get("note"):
            self.set_note(name, s["note"])
        for v in s.get("videos", []):
            self.upsert_video(name, v["file"], v.get("duration"), v.get("codec"))
            if v.get("note"):
                self.set_note(name, v["note"], v["file"])
        for b in s.get("blackbox", []):
            self.attach(name, b)
        for m in s.get("matches", []):
            self.set_match(name, m["video"], m["bbl"], m["arm"], m["offset"], m.get("note", ""))
        for m in s.get("moments", []):
            self.tag(name, m["video"], m["start"], m["end"], m.get("title", ""), m.get("tags", []), m.get("note", ""),
                     m.get("metrics"), m.get("id"))
        return {"session": name, "videos": len(s.get("videos", [])), "matches": len(s.get("matches", [])),
                "moments": len(s.get("moments", []))}
