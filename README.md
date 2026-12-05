![acroscope](acroscope/static/brand/banner.png)

# acroscope

Every FPV flight is recorded twice: the picture on the goggles' card, and the sticks, motors and battery in the
quad's blackbox. The two never meet. acroscope brings them together, flight by flight, and keeps them where you can
find them, tag them and ask about them: what the motors did just before it fell, whether that gap is getting
cleaner, how much you flew this month.

You fly; the phone copies the clips off the goggles' card and the log off the quad, and uploads them when you are
home (the laptop's import script still works too). The server compresses and numbers the clips, repairs the ones the
DVR did not finish, puts the too-short ones in a bin for a week, and matches each clip to the flight in the log it
shows, by reading the OSD's timers off the picture. Then you look back:

- **the player**: a clip with its log under it (sticks, throttle, tilt at the playhead), moments tagged with in and
  out points, the tricks and crashes the detector found offered as suggestions;
- **the trick engine**: flips, rolls, powerloops, split-S, dives and orbits found in the log, each a rule you can
  tune, for all quads or for one;
- **an AI agent** (Claude Code, through the CLI): the same metrics, events and frames, to coach from;
- **a share link**: one moment on a secret link, the sticks drawn over it, naming nothing.

One pilot, one server, one database: the player, the CLI, the phone and the API are doors to the same data.

![The player: a session's clips with their matched arms, the log under the video, the live readout, tags and moments](docs/player.png)
*The player on the 2026-10-09 attic session, at the start of the moment "First flight up to the attic" (clip 018,
0:21, the milestone tag picked): the clips with the arms automatch placed in them, the log strip under the video (arm
63 at the cursor), the readout at the current frame, the tag bar, and the three milestone moments with their
numbers.*

## From the field to the server

A flying day comes in as a batch: from the phone through the drop, or from the laptop's import script straight into
`inbox/`. Ingest files it, and the bin holds what was deleted or set aside on the way.

**The companion app** (`android/`, see its [README](android/README.md)) is how the clips and the log get off the
gear: an Android app that collects the DVR clips from the goggles' card and the blackbox log (off the quad over USB,
or a saved file) out in the field, keeps them on the phone, and hands them in at home through the drop. Its upload
client is tested against a real `acroscope serve` from this same checkout, so the two sides of the protocol change
together.

**The drop** (`acroscope/ingest/drop.py`, its routes in `acroscope/server/drop.py`): the inbox's second door, for a
device that has no rsync, such as a phone with the companion app (#75). The device is paired once (`acroscope devices
add <name>`, or the configuration page's **devices** tab) and gets a token, shown that one time and kept by the
server only as a hash; revoking the device stops the token. With it the device uploads a batch's files one at a
time over HTTP, each resumable from the last byte that arrived (the protocol is [tus](https://tus.io) 1.0.0: core,
creation, termination), and then commits the batch with its manifest:

```
POST   /drop/batches/<batch>/files           Upload-Length, Upload-Metadata: filename <base64>   -> 201, Location
HEAD   /drop/batches/<batch>/files/<name>                                                         -> Upload-Offset
PATCH  /drop/batches/<batch>/files/<name>    Upload-Offset, the next piece of the file           -> 204, Upload-Offset
DELETE /drop/batches/<batch>/files/<name>    take the file back
POST   /drop/batches/<batch>/commit          {"files": {name: bytes}}                            -> the batch's status
GET    /drop/batches                         this device's batches and their status   POST /drop/batches/<batch>/retry
GET    /drop/device                          who the token is, the quota and what is staged
GET    /drop/events                          what the recent sessions were called
```

Every request carries `Authorization: Bearer <token>` (and the tus ones `Tus-Resumable: 1.0.0`); without a valid
token every path under `/drop/` answers 401. A body comes with its `Content-Length`: a chunked one is refused. Where a reverse proxy with a login stands in front of the player, the
drop needs a way past it (a background upload cannot sign in): a host of its own that serves `/drop/*` and nothing
else, with `ACROSCOPE_DROP_URL` set to it so the pairing code sends the app there (unset, the code names the address
the configuration page was opened at). So that such a host is no way around the login, a request under its name is
served the drop and nothing else. For a host name, the name is what counts, whatever the port: `ACROSCOPE_DROP_URL`
names a host that is the drop's alone, never the player's. For an IP address, the address and its port count (the server
is reached by address too, on a port of its own). `serve` does not start when no host can be read from the
variable. The proxy hands the name on, as the `Host` (Caddy does by itself) or as `X-Forwarded-Host`. A proxy that
sends a `Host` of its own and takes a client's `X-Forwarded-Host` as it came (Caddy's `trusted_proxies` reaching the
clients' networks) leaves the choice of name to the client: on the drop's site, do neither. And the server answers
404 to any path with a `.` or `..` segment on every route, also one behind an encoded slash, a `;` or a `#`
(`/api/sessions/../../drop/x` matches a proxy's `/drop/*` with its dots resolved and arrives as written). Until the commit the files are staged under `drop/<device>/<batch>/`,
outside the inbox; the commit checks every file against the manifest, writes `.done` with it and renames the folder to
`inbox/<batch>/`, so ingest finds exactly what the laptop's push leaves there and nothing half-arrived is ever in
the inbox. A device is trusted like the push user, no further: a batch is named as the laptop names one
(`YYYYmmdd-HHMMSS-<suffix>`) and its id is used once, a file is one ingest takes (`VID*.mov`, `*.bbl`, `import.json`)
under a plain name, the declared sizes count against a quota (`ACROSCOPE_DROP_QUOTA`, 50 GB for all devices together)
and the room the disk keeps (`ACROSCOPE_DROP_MIN_FREE`, 5 GB), and a device reaches only its own staging. The quota is
on what is staged (a committed batch leaves it, and one device can hold all of it); what a device can put on the disk
in all is bounded by the room kept free. Nothing is
read back or listed through this door; a device hears about its own batches (status, what went wrong without the
server's folders in it, what they became as it stands now: `result` holds the `clips` and `logs` there now, and the
`gone`, `short`, `broken` and `repaired` clips by the names the device sent) and
the recent event names. A piece whose sender goes silent is let go after a minute, or as soon as the device is back with the
next piece for that file (it starts where the file ends: the old sender is stopped and the new one goes on from
there); a sender that breaks off in a piece is no error, what came is kept. A staged batch nothing was
added to for 7 days is dropped by the nightly housekeeping. `tests/drop_client.py` is the device's side in plain stdlib.

**Ingest** (`acroscope/ingest/`, the server runs it on complete batches, one at a time): the date and session from
the sidecar (else the import time; `<date>-unsorted` when unnamed); the logs first, moved to `blackbox/`, attached to
the session and decoded beside the encodes (a clip that fails no longer keeps its log out); a clip shorter than 8.5 s
(the DVR started and stopped on the ground) neither compressed nor numbered but put into `trash/<today>/<session>/short/`
as it came (the bin brings one back); a clip ffprobe cannot read (#76) rebuilt when it is a recording that never
finished (the goggles lost power: every frame there, no index; `ingest/repair.py` copies the complete frames into a
new file at the DVR's frame rate, taken from the settings it writes at the start only when their picture size is the
frames' and the audio between the frames, in whole chunks, keeps the same time, else not guessed; the sound is left
out, it has been silence so far), its original the file as it came off the card (a recut rebuilds it again), and set
aside into `trash/<today>/<session>/broken/` (kept 90 days) with what ffprobe said when it cannot be rebuilt, the rest
of the batch going on; a failure a retry may not meet again (the disk, the encoder, ffprobe killed, the rebuild's
write) still fails the batch, and an error carries ffmpeg's or ffprobe's own words; the other clips numbered `<date>_NNN` continuing the
day's sequence over all its sessions in card order, each compressed (no-signal runs of 5 s or more cut with 1 s of
padding: static is a flat frame that changes like noise, while a flat still picture such as dusk or a grey sky is
kept; libx264 crf 23, keyframe every 0.5 s) and verified against the kept stretches, re-timed when the OSD's arm
clock runs more than 5 % off the clip's, evenly through the clip, in the original's time (a DVR that wrote ~27 fps
stamped 60: timestamps scaled, audio dropped, the factor kept as the clip's `timescale`; a cut inside an arm or one
DVR stall is not a fast clock, and a clip whose OSD cannot be read stays as it is), each automatched once it is in
place when the session has a log (its arms to see while the next one compresses), then automatch over the new clips
planned whole (and, when the batch brought a log, the session's clips without a match: a log may come after its
clips), replacing the early matches except where they were changed by hand meanwhile. A failed batch stays in
`inbox/` with its error shown; a retry does not import a clip or a log twice, and keeps the failure it answers
(`retried`, which the inbox shows); it files what is left under the session the batch is in by then (merged or
renamed since: once a batch has a session, its sidecar no longer names it). The session comes with the first clip
or log kept, its folders with the first clip: a batch of short clips makes none, nor does one whose clips all failed
to encode. A batch a stopped server left running (a redeploy mid-ingest) is failed at the next start, so it can be
retried. A batch's record (the inbox, `acroscope inbox`, a device's status) is what it
brought over all its runs, as it stands now: its clips by their names in the session they are in now (a move, a merge
or a rename takes them along, and the batch's session is where most of them are; with no clip left, its own while
a log of it is attached there, else where most of its logs are), its logs still attached, and by the
names they came in under, the clips deleted since (`gone`), the ones too short to keep (`short`), the ones set aside
as unreadable (`broken`) and the ones rebuilt from a recording that never finished (`repaired`).

**The Bin** (`acroscope/ingest/trash.py`; the configuration page's **bin** tab, `acroscope bin`): every clip in
`trash/`, the newest first, with why it is there (deleted, with how many moments and matches; too short to keep, with
its length and its batch; unreadable, with what ffprobe said and its batch: nothing plays it or brings it back, and it
waits 90 days, not 7), its size, the session it comes back to and the days it has left. A clip is named by an id made from
its place in `trash/`, never by a path. ▶ plays it (one too short to keep is MJPEG as the DVR wrote it: the page gets
an H.264 copy, made once in the cache for the file at that place). **Bring back** asks a clip back, and the server
brings it in on its own turn, the one that runs the batches (`acroscope bin restore --now` in a child, before the
batches): a batch picks its numbers when it starts and records them as it goes, so a clip numbered beside it could
take one of them. Until then the bin says "coming back"; a failure is said on it in the bin's own words (the server's
log has the detail), and it waits to be asked again. A deleted clip comes back as it went: its file and original back
in place, its name, fields, matches, moments and their shares as they were (the database keeps them while the clip is
in the bin; a moment id the session gave away meanwhile gets the next free one, and a match on a log the session no
longer has stays out); a rename or a merge since takes its way back along, and a session gone otherwise is named when
it is asked back. A clip deleted before the bin kept its rows comes back bare, numbered next in its day (its original
kept with no end date: how long it was to stay is not known), as does a kept one whose number the day gave away. A
clip too short to keep comes back the way its batch would have brought it: compressed, numbered next in its day (not
between the clips flown around it), its original kept, its batch's clip from then on, into the session its batch is
in (made if the batch made none). Either way it is all or nothing: a failure on the way puts back what moved and
leaves the clip in the bin as it was. Housekeeping forgets the rows and the copies of what the trash let go.

## Data layout

The data dir (`ACROSCOPE_DATA`; on the server a bind mount of the homelab's `Data/fpv` dataset) holds the footage,
the logs, and what arrives:

```
videos/<YYYY-MM-DD[-session]>/<id>.mp4       clips: H.264, no-signal stretches cut; the file name is the clip's id,
                                             its readable name (<date>_NNN) is in the database (older clips still
                                             carry that name as the file name)
blackbox/*.bbl                               full flash dumps, many arms per file
inbox/<batch>/                               what the laptop drops: VID*.mov off the card, *.bbl off a quad, an optional
                                             import.json ({date, session, imported_at, host}) and a .done marker written
                                             last (optionally a manifest {"files": {name: size}}); consumed by ingest
drop/<device>/<batch>/                       what a paired device has sent of a batch so far (see *The drop*); whole and
                                             committed, it becomes inbox/<batch>/ in one step
originals/<session>/<id>.mov                 the originals, kept 90 days after the compressed clip verified
originals/.ingest/<batch>/                   a batch's clips taken out of the inbox and their encodes, until each is in place
                                             (what a crashed ingest left there, the retry finishes)
originals/.bin/<run>/                        the encode of a clip being brought back out of the bin, until it is in place
                                             (one a run that died left, housekeeping clears after a day)
trash/<date>/<session>/                      deleted clips (the clip and its original), under short/ the clips ingest
                                             found too short to keep and under broken/ the ones it could not read, by
                                             the names they came in under; a day's folder goes after 7 days, its broken/
                                             after 90 (the phone frees the card once a batch is done: it can be the only
                                             copy), and until then the bin brings a clip back (see *The Bin*; not a broken one)
state/acroscope-<date>.db                    nightly copies of the database (seven kept)
shares/<token>/index.html, clip.mp4          a moment published on a secret link (see *Sharing a trick*): a static web
                                             server serves this folder on a domain of its own, never acroscope itself
```

Everything acroscope knows about a session (its clips with duration and codec, its blackbox files, the matches
video <-> arm + offset, the moments, the notes) is in one SQLite database (`ACROSCOPE_DB`, default
`~/.local/share/acroscope/acroscope.db`), owned by the server. The server walks the data dir in the background (at
start, every 5 minutes, and on `refresh`): new session folders and clips are registered, a clip whose file is gone
is marked `missing_since` and keeps its matches and moments until an explicit `purge`. A folder that cannot be
listed, or lists no clip at all, marks nothing, so an unmounted or half-synced Drive never looks like a deletion.

A CLI on another machine does not open the database: set `ACROSCOPE_URL=http://<server>:8070` (or put it in
`~/.config/acroscope/url`) and it uses the server's API for everything in the database, and the commands that need
the clips, the logs or the cache (`arms`, `decode`, `metrics`, `events`, `frame`, `sheet`, `osd`, `automatch`,
`match`, `attach`, `detach`, `tag`, `sessions`, `inbox`, `bin`) run on the server; frames and sheets come back as files
into the local cache; such a command runs as a job on the server that the client polls (`POST /api/cli` with
`async`, `GET /api/cli/<job>`), so a long one (automatch over a whole session) hits no read timeout. Nothing on that machine needs the data dir. The pre-database `videos/<session>/session.json` files are imported once by
`acroscope import-json` (a server with an empty database does it at start) and not read afterwards.

The cache (`ACROSCOPE_CACHE`, default `~/.cache/acroscope`) holds decoded arms (`arms/<bbl>/arm-NN.bin` plus
`arms.json`), extracted frames, ffprobe results, OSD readings and H.264 proxies. Delete it any time.

`video time = arm time + offset`. The clips have static cut out, so an offset only holds within one arm; a clip can
have several matches.

## Code layout

The package follows the workflow: a package per phase, over the two layers every phase uses, under the two surfaces.

```
acroscope/
  config.py  where the data, the database and the cache are (the environment)
  sources/   the raw inputs, read: blackbox (decoded into the cache), video (probes, frames, proxies), osd (the timers
             read off the picture, and the arm runs they make), osdprofile and betaflight (a profile from a dump and
             a font)
  store/     the data layer: db (the SQLite database), remote (the same methods over the API), sessions (store(), the
             resolvers, the folder scan), edits (rename, re-date, move, merge, delete), upkeep (trash, backups)
  ingest/    1. a batch from inbox/ to numbered clips and attached logs: intake (the inbox's rules), encode (the
             static cut), clock (re-timing), recut; drop (a device's batch staged and handed to the inbox); trash
             (the Bin: what is in trash/, and bringing a clip back)
  match/     2. which arm is in which clip: pairing, planner (the session in one alignment), automatch, manual
  analyse/   3. what happened in an arm: metrics, lanes (the player's strip and sticks), events; tricks/ beside it is
             the trick engine
  review/    4. moments, tags, notes
  share/     5. a moment on a secret link
  cli/       the agent's surface: a module of commands per phase
  server/    the player's and a remote CLI's surface: the HTTP handler, jobs (child processes, the background), and
             drop (the paired devices' door)
  static/    the player, the configuration page, the share viewer
android/     the companion app (Kotlin; its own build, nothing of it in the Python package or the server's image)
```

A module imports from its own layer or an earlier one, never a later one; `tests/test_layers.py` pins it.

## Install

```
python3 -m venv .venv && .venv/bin/pip install -e .     # needs ffmpeg/ffprobe on the PATH
.venv/bin/acroscope --help
```

Tests: `.venv/bin/python -m unittest discover tests` (the database, the API against a server child, ingest on a
synthetic batch, the drop as a device uses it, the aligner, the real-data pins through a server when one is configured). The player's
end-to-end tests run in a headless Chromium and skip until `scripts/browser-setup.sh` has run once (Playwright as the
`e2e` extra, the browser and the libraries it needs under `~/.cache`, no root).

`pip install orangebox` ends with an "Invalid script entry point: bb2csv" error from orangebox 0.5.0's wheel;
the package is installed anyway (the Dockerfile tolerates it and checks the import).

The data dir on joan (`~/gdrive/fpv`) was Rudi's Drive folder and stops being updated with the move; the CLI there
works through the server (`ACROSCOPE_URL`).

## Deployment

The homelab runs it as the Komodo stack `acroscope` (one container from `Dockerfile` + `compose.yaml`: `acroscope
serve` over the LXC's bind mount of the `Data/fpv` dataset, szrudi/homelab#102), behind the homelab's SSO. The
live database is on the host in `/opt/acroscope/state`; a nightly copy lands in the data dir's `state/`, so clips
and index restore from one snapshot. A second container (`shares`) serves the data dir's `shares/` read-only on
`:8071` for the public share links (see *Sharing a trick*); its public name, like every address, is in the homelab
repo. Hosting notes (addresses, redeploy, who can reach the port) live there, `services/acroscope/README.md`.

## CLI (the agent side)

```
acroscope sessions [session]                     list sessions / show one: clips, arms with coverage, moments
acroscope scan                                   register every session folder (the server does it every 5 min)
acroscope refresh <session>                      the folder's clips in (durations, codecs), gone clips marked missing, bbl by date
acroscope purge <session> [clip] [--days N --yes]   remove clips marked missing, with their matches and moments
acroscope note <session> "<text>" [--clip NNN]   session or clip note
acroscope attach|detach <session> <bbl>          a blackbox file dated another day (detach drops its matches there)
acroscope import-json [session]                  one-off: the pre-database session.json files
acroscope session rename|date|move|merge|delete  rename a session (the date is its first ten characters), change its date,
                                                 move a clip to another session, merge one session into another, delete
                                                 a clip (the file into trash/<date>/ for 7 days, its rows kept by the bin)
acroscope inbox                                  the batches in inbox/ and their status, what became of them since
acroscope bin [restore <id> [--to <session>]]    the clips in trash/ (deleted, too short, unreadable), their size, why,
                                                 where they go back and the days left; `restore` asks one back, and the server brings
                                                 it in on its next turn (`--now`: here and now, what that turn runs)
acroscope ingest [batch...]                      consume batches now (the server does it on its own)
acroscope recut <session> <clip>                 compress a clip again from its kept original (a cut that took real
                                                 footage, or a mis-stamped frame rate); moments and matches move with
                                                 it, a match across an old cut or on a changed clock is listed under
                                                 `check`
acroscope devices [add <name> | revoke <id>]     the devices that may upload through the drop; `add` prints the new
                                                 device's token, once
acroscope housekeeping                           originals past retention go, trash/ days older than 7 go (their
                                                 broken/ after 90; the bin forgets them), a batch a device staged and
                                                 left for 7 days goes; the database is backed up into state/
acroscope arms <bbl>                             list the arms (decodes the whole file into the cache once, ~30 s)
acroscope fetch-log <bbl> [--to DIR]             the .bbl as it is, onto this machine (the player's ⤓; for blackbox_decode or
                                                 Blackbox Explorer); by file name or a fragment unique among the sessions' logs
acroscope decode <bbl> <arm> [--csv]             cache one arm; --csv dumps it like blackbox_decode for the old scripts
acroscope match <session> <video> <bbl> <arm> <offset>   record a video <-> arm match
acroscope metrics <session> <video> <from> <to> [--profile [STEP]] [--loop] [--orbit]
acroscope metrics --arm <bbl>:<n> <from> <to>    same, in arm seconds without a session
acroscope events <session> [video]               the tricks file's suggestions (flip, roll, powerloop, split-s, dive, crash, gyro-kick, motor-loss)
acroscope tricks [list|show <id>|features [kind]|check [id...]|explain <bbl>:<arm> [from] [to]|eval <session>] [--craft X]
                                                 the tricks in force, one in full, the names a condition may use, the
                                                 examples run against the logs, every window of an arm with each trick's
                                                 verdict, the tricks scored against a session's tagged moments
acroscope tricks layer | set <param> <value> | unset <param> | on <id> | off <id> | skill <name|none> [--craft X]
                                                 the pilot's layer in the database, and one change to it (checked first)
acroscope tricks export [file] | import <file> [--merge]   the layer as a tricks file to share, and one brought in
acroscope frame <session> <video> <t>... [--osd] JPEGs of frames; --osd enlarges the OSD strip (arm timer, total, vbat)
acroscope sheet <session> <video> <t>... | --from --to --every   one JPEG tiling several timestamped frames (one look for the agent)
acroscope tag <session> <video> <from> <to> "<title>" [--tags flip,crash] [--note ...] [--metrics] [--id mNN]
acroscope untag <session> <id>
acroscope moments <session>
acroscope share <session> <moment> [--pad 2 | --from T --to T] [--text "..."] [--expires 30d|never] [--no-sticks] [--audio] [--poster T] [--update TOKEN]
                                                 publish one moment on a secret link: the clip around it with the sticks
                                                 drawn over it, as a static bundle (see below); prints the link
acroscope unshare <token>                        take a share down     acroscope shares [--all]   the shares that are up
acroscope automatch <session> [clips...] [--write] [--unmatched]   match clips to arms from the OSD timers (see below);
                                                 --unmatched: only clips without a match (the player's 🎯 in the logs tab)
acroscope osd <session> <clip>                   the timer readings and arm runs of a clip
acroscope osd-profile [list] | show <name> | derive <dump> | save <name> <dump> | rm <name>  [--font NAME | --mcm FILE] [--grid X,Y]
                                                 OSD profiles from Betaflight's `diff all` and font (see *OSD profiles*)
acroscope osd-profile read <name> <session> <clip> <t> [--fit | --fonts]   what a profile reads on one frame; the grid
                                                 that reads it best; the Configurator's fonts ranked on it
acroscope transcode <session> [clips...] [--replace]   H.264 proxies in the cache, or replace the clips in place
acroscope serve [--port 8070]
```

Sessions and clips accept unique fragments: `acroscope events 10-07 007`. Times are seconds or `m:ss.s`.
`acroscope --version` says which store the CLI is using (the local database, or the server from `ACROSCOPE_URL`).

### API

What the player and the remote CLI use, JSON over HTTP on the server:

```
GET  /api/sessions                      the session list (counts of clips, missing clips, matches, moments)
GET  /api/session/<s>                   the session plus its arms (from the cache) and coverage
GET  /api/session/<s>/data              the session as stored: videos, blackbox, matches, moments
GET  /api/session/<s>/events?video=     detector suggestions for a clip
GET  /api/session/<s>/series?video=     throttle/tilt/vbat/gyro lanes per arm for the strip
GET  /api/session/<s>/sticks?video=     the sticks every 20 ms per arm (Mode 2, + = right/up, %) for the overlay
GET  /api/session/<s>/metrics?video=&from=&to=
POST /api/session/<s>/moment            {id?, video, start, end, title, tags, note, metrics?}   DELETE /api/session/<s>/moment/<id>
POST /api/session/<s>/match             {video, bbl, arm, offset, note}                        DELETE /api/session/<s>/match?video=&arm=
POST /api/session/<s>/note              {note, video?}
POST /api/session/<s>/blackbox          {add: [...], remove: [...]}
POST /api/session/<s>/refresh           {probe?}      walks the folder, returns the session
POST /api/session/<s>/purge             {video?, days?}
POST /api/session/<s>/rename            {name}        POST /api/session/<s>/date   {date}
POST /api/session/<s>/move              {video, to}   POST /api/session/<s>/merge  {into}
DELETE /api/session/<s>/clip?video=     the clip into trash/<date>/<s>/, its matches and moments kept by the bin
GET  /api/inbox                         batches and their status    POST /api/inbox/<batch>/retry
GET  /api/bin                           the clips in trash/ by id: kind, why, size, session, days left, asked/error
GET  /api/bin/<id>/play                 the clip as the browser plays it (an H.264 copy of one that is not)
POST /api/bin/<id>/restore              {to?}: a clip asked back for the server's turn ({asked: true, ...}); a deleted
                                        one whose session is gone, with no `to`: 409 with `session: true`
GET  /api/devices                       the devices paired for the drop (never a token), and the drop's own address
                                        when it has one                                       DELETE /api/devices/<id>   revoke one
POST /api/devices                       {name}: a new device with its token, in this answer only
     /drop/...                          the paired devices' own door, with their token: see *The drop*
GET  /api/tricks[?craft=]               the tricks in force: params with default and source, presets, crafts (declared
                                        and seen in the logs), segments, tricks, the feature names per segment kind
GET  /api/tricks/layer                  the pilot's layer kept in the database      POST /api/tricks/layer   {the layer, whole}
DELETE /api/tricks/layer                                                            (a bad layer: 400 with the place named)
GET  /api/tricks/export                 the layer as a tricks file (TOML)           POST /api/tricks/import  {text, mode: replace|merge}
GET  /api/osd                           the OSD profiles derived (cells, formats, warnings), the ones that do not derive,
                                        the Configurator fonts, the built-in layouts
GET  /api/osd/doc                       the profiles as kept     POST /api/osd/doc?etag=  {version, profiles: {name: ...}}, whole
DELETE /api/osd/doc                                              (every profile must derive; a stale etag is a 409)
POST /api/osd/derive                    {dump | settings | profile, font | mcm, grid?}: {profile (the font packed in),
                                        layout, glyphs}
POST /api/osd/probe                     {profile, session, video, t, op: probe | fit | fonts}: what the profile reads on
                                        that frame, cell by cell; the grid that reads it best; the fonts ranked
GET  /api/shares[?session=&all=1]       the shares that are up (with the clip's name and the moment's title), plus
                                        whether the server has a public URL      DELETE /api/share/<token>   take one down
POST /api/share/preview                 {session, moment | video, start?, end?, pad?, text?, sticks?, audio?, poster?}:
                                        the bundle rendered into the cache, served back at /share-preview/<id>/ (the
                                        player's look before publishing)          DELETE /api/share/preview/<id>
POST /api/share                         the same plus {expires?, preview?}: published (a preview whose facts still match
                                        is taken as it is), the share's row with its url
POST /api/share/<token>                 the same, as an edit of a share that is up: the bundle made again and swapped in
                                        under its token, the row updated, the expiry kept unless given
POST /api/scan   POST /api/import       GET /api/store
```

### Matching clips to arms

`acroscope automatch <session> [clips] --write` does it from the footage: it reads the two OSD timers (time since
arming, total armed time) at 2 fps with digit templates rendered from the OSD's font (an OSD profile, below), turns
the timer runs into arm
starts in video time, and aligns them to the log's arms by length and by the total counter against the boot's
cumulative length. Offsets come out within about half a second, and the method carries across the static stretches
`cobra-compress.py` cuts out. Arms shorter than about 2 s and arms whose timer never shows up readable stay
unmatched, as do clips without the OSD.

A clip it cannot read (no log covers it, a clip still syncing) is named on stderr, and with `--json` in `errors`
next to `results` (without errors the output is one clip's result, or the list, as it always was). The exit code is
1 when a clip named on the command line failed, or when a run over a whole session read no clip at all; a session
run where some clips have no log still exits 0.

What a clip may match is bounded by the other clips: an arm matched to another clip (in any session the log is
attached to) is taken, and clips are chronological, so a clip's arms lie after the arms of the clips named before it
and before those of the clips named after it (a run over a whole session carries its proposals from clip to clip
without `--write`). Within a clip the matches keep the log's order. A boot's line (video = a · uptime + b) that
needs more than 1 % clock difference, or two offsets further apart than the timer jitter, explains no clock: it
places and derives nothing, and the output says to check that boot's matches by hand. These matter most on the
cumulative-timer OSD, where a run's length is nearly all there is to go on.

A log that ended with the flash full (its last arm is cut off, `truncated` in `arms --json`) ends where the footage
says so: after each run the reader looks at the STATS screen Betaflight shows on disarm (TOTAL ARM, the armed time
on the pack, and BLACKBOX, how full the flash is). From the first run whose STATS shows BLACKBOX 100 %, in this clip
or an earlier one of the session after the log's last matched clip, nothing is in that log, and that run itself can
only be the cut-off last arm. `acroscope osd` lists the STATS reading after each run. Betaflight centres the STATS
list, so its rows move with the number of stats on: the reader finds TOTAL ARM and BLACKBOX by their labels.

By hand, when needed: `acroscope arms <bbl>` lists the arms and the **boots** (power cycles; the log's time field is
the FC uptime, so one offset covers every arm of a boot). Read one frame per boot with `acroscope frame ... --osd`,
record `acroscope match <session> <clip> <bbl> <arm> <offset> --boot`, and refine on a sharp event: an impact in
`acroscope events`, or the STATS screen the OSD shows right after a disarm (its TOTAL ARM equals the arm length).
`acroscope unmatch` removes matches. The OSD seconds are floor values, so a single frame gives ±1 s.

### OSD profiles

The reader's layouts are **OSD profiles**, derived from what Betaflight says (szrudi/acroscope#10, step 1), so a
pilot with another OSD needs no survey and no labels:

- **the dump** (`diff all` from the Betaflight CLI): where the timers are (`osd_tim_1_pos`, `osd_tim_2_pos`), what
  they count and at what precision (`osd_tim1`, `osd_tim2`), the flight counter (`osd_total_flights_pos`), NTSC or
  PAL. Only those settings are kept (`osd_*`, `vcd_video_system`, `stats_*`, `craft_name`).
- **the font** on the OSD chip, which is not in the dump: one of the Configurator's (`default`, `bold`, `impact`, …,
  fetched by name from betaflight-configurator, GPL-3.0, at a pinned commit) or the `.mcm` of your own. The digit
  templates are rendered from it; a profile carries its font, so reading never fetches anything.
- **the grid**: where the DVR puts Betaflight's 30 x 13 character grid in the picture (column 0, row 0, and the
  cell size, on the frame scaled to 720 x 480). The goggles flown here put it at x 3, y -4, 24 x 36 px cells; other
  goggles can differ by a few pixels, and `fit` finds it on a frame.

The OSDs flown on Rudi's quads ship as profiles (`acroscope/sources/osd-profiles.json`: `air65f`, `air65f-b`, `otto` on the
stock font until 2026-10-09; `otto-bold`, `otto-bold-swap`, `otto-bold-v3` on Impact since 10-10), each from the
dump of its day. Their fonts are fetched once into `~/.cache/acroscope-fonts`; `ACROSCOPE_FONTS` names a folder of
`.mcm` files to use instead, for a machine without the internet. A pilot's own profiles are tried next to them on
every clip (a tie keeps the shipped one), and the STATS screen's rows are found by their labels rendered from the
same font, whichever stats are on. The configuration page's **osd**
tab does it with a real frame: paste the dump, pick the font (or ask which one fits the frame), step to a frame
with the timers, see every cell boxed with what it reads (green, amber, red by how well), fit the grid, save. From
the CLI: `acroscope osd-profile save otto-impact diff-all.txt --font impact`, then `osd-profile read otto-impact
<session> <clip> 0:40` (on the server, where the clips are).

Until 2026-10-23 those six were measured by hand, with digit templates learned from labelled frames (`osd-learn`,
gone with them; the labels are in the history). On the same clips (the proofs on PRs #63 and #64): on Impact the
profiles read more frames and more arms than the learned templates, which missed digits never labelled (4 and 6) and
carried two mislabelled cells (10-10 001 at 1:10 and 1:20, a 3 labelled 9); 10-14 007's arm clock now fits (the hand
reading had a 4 read as 1 and one reading 6000 s off); on the stock font the same arm runs come out, with fewer
readings per run (its 6/8 and 3/5/9 differ by two font pixels the analog picture blurs).

## Tricks

`acroscope events` runs the **trick engine** (`acroscope/tricks/`) over an arm: a handful of **segmenters** cut it
into candidate windows (`rotation`: roll or pitch over a rate; `turn`: the nose's heading in the world turning one way;
`sustained`: one axis past a rate with gaps allowed; `throttle_cut`; `impact`: a g spike with a gyro jolt; `kick`;
`motor_drop`), each window is **measured** in the same
vocabulary `metrics` uses (`rotation_deg.roll`, `throttle_pct.min`, `tilt_deg.max`, … plus what the scan itself found,
and the arm's rate profile from the log's header, `arm.rates_max_dps.roll`), and the **tricks file** judges the windows.
One entry per trick, in `acroscope/tricks/tricks.toml`:

```toml
[[trick]]
id       = "split-s"
tag      = "split-s"
segment  = "fast-rotation"                       # [segment.fast-rotation]: kind = "rotation", threshold = 100, …
when     = ["split_s_roll_min <= abs(rotation_deg.roll) <= split_s_roll_max",
            "rotation_deg.pitch <= split_s_pull_deg", "throttle_pct.min < split_s_throttle_max"]
title    = "split-S"
why      = "roll {rotation_deg.roll:+} / pitch {rotation_deg.pitch:+} deg in {duration} s, throttle {throttle_pct.min} %"
priority = 20                                    # wins over a plain roll on the same window
examples = [{ log = "…20261007_212530….bbl", arm = 13, at = 29.0 }]
```

A trick that is a series of movements names `phases` instead of a segment: the split-S is a half roll that puts the
quad over (a `rotation` window) and then, starting within a second, a pull-through (a `sustained` pitch-back window);
a figure 8 is a turn one way then the other. Each phase judges its own window, the detection spans them all, and its
texts see every phase's numbers (`p1.rotation_peak_deg.roll`).

The numbers live in `[params]` (`flip_min_deg = 270`, `tumble_dps = 1500`, …), so tuning is editing a number, not
code. Conditions and the `{…}` holes in titles use a small language of their own (comparisons chained like Python's,
`and`/`or`/`not`, `abs min max round sqrt`), never Python: a tricks file from the internet cannot run code, and a
name it uses that is not a feature of its segment kind is refused when the file loads, with the entry named.
Precedence is in the file too: `priority` on one window, `suppress` across tricks (a crash swallows the rotation
around it and a motor "dropping" at the impact; a powerloop is not also a back flip). A trick `requires` log
fields (motor loss needs eRPM) and is skipped on a log without them. A feature the log cannot give is `none`, and a
condition on it is simply false. Frames with the crash-flip (turtle) switch on are not flight: no segmenter looks
at them, so nothing the quad does while flipping itself over on the ground is a trick or a crash.

**Your own tricks** are the **pilot's layer** over the shipped file, kept in the server's database: what the
configuration page and `acroscope tricks set | unset | on | off | skill` write (`tricks layer` shows it,
`GET/POST /api/tricks/layer` read and replace it, a bad one is refused with the place named and nothing changes). It
has the same shape as a tricks file: `skill = "beginner"` or `"advanced"`, a preset of the numbers (a beginner's
trick counts when it is nearly there; an advanced pilot's only when it is clean), your own `[params]` over the
preset (a quad's own preset goes over your numbers, its own numbers over that), a `[[trick]]` with an existing `id` to turn one off (`enabled = false`) or change a field, a new `[[trick]]`
of your own, and `[craft."OttoJr"]` sections keyed by the log header's craft name (matched in any case: Betaflight's `OttO` and
`Otto` are one quad): properties (`size_mm`,
`weight_g`, `hover_pct`: features too, as `craft.size_mm`, for conditions that scale with the quad), a `skill` for
that quad, `[craft."OttoJr".params]`, segment options (`[craft."OttoJr".segment.impact] g = 5`) and trick
overrides. `[craft.default]` is what any quad is unless its section says otherwise. A name that does not exist is
refused, and the server judges by the new layer on the next look, no restart.

**Sharing** is what the file is for: `acroscope tricks export [file]` (or the page's export) writes your layer as a
tricks file others can read, `acroscope tricks import <file> [--merge]` (or the page's import) brings one in, whole
or over your own, checked like everything else. `acroscope tricks` shows what is in force (`--craft OttoJr` for one
quad).

The player's `/config` page (see *Configuration page*) is the same library with knobs.

`acroscope tricks` lists the tricks in force, `tricks show <id>` one in full, `tricks features [kind]` the names a
condition may use, `tricks explain <bbl>:<arm> [from] [to]` every window with each trick's verdict (fired, the
condition it failed, lost to a higher priority, suppressed by whom), `tricks check` runs every trick's `examples` (a
real log, an arm, a moment) against the logs on the machine, each under the file that made the claim (the shipped
examples on the shipped file alone, the pilot's own on the whole: a preset or a trick switched off fails no shipped
example; a shared trick without an example is a guess), and
`tricks eval <session>` scores the tricks against the session's tagged moments: per tag the moments found and
missed (with the arm and time of each miss, ready for `explain`), and every detection on no tagged moment. The
shipped tricks: flips, rolls and barrel rolls (by the furthest the rotation got, with the stick behind it, holding its
direction; a trick that touched something and flew on is titled "ended with contact"), attempts short of a flip,
split-S, powerloop, orbit (named by the side the quad slides to, with laps, bank and throttle against the craft's
hover throttle), figure 8, dive (the quad flying before the cut, pointing down, not tumbling), impact and hard
landing, gyro yaw kick, motor loss. Each event says which `trick` fired; its `numbers` are the window's measurement, the same snapshot `metrics`
gives for that window, so an accepted suggestion stores it.

## Sharing a trick

`acroscope share <session> <moment>` publishes one moment (szrudi/acroscope#57): the clip from two seconds before it to
two seconds after (`--pad`), re-encoded with the sound and the metadata stripped, and a one-file viewer that loops it
with the pilot's sticks drawn over the picture (the four stick channels of that window, every 20 ms, from the
clip's blackbox match; `--no-sticks` shares a clip without one), slow motion at ¼× and ½×, a tap to hide the
sticks, and a line of text under it (`--text`; the moment's title by default, never the session or the date). The
command runs where the clips are (on the server, like `frame`), writes the bundle to `shares/<token>/` in the data
dir (`ACROSCOPE_SHARES` for another folder) and prints the link, `ACROSCOPE_SHARE_URL/<token>/`. `--audio` keeps the
clip's sound (off by default), `--poster <t>` puts the frame at that video time in the bundle as the page's poster
and the preview image a messenger shows (none by default: the title and the link are what a chat sees), `--from`
and `--to` set the window themselves.

In the player, ⤴ on a moment opens the share panel under the video: the window (the moment plus 2 s each side, or
what you type, `now` for the playhead), the text, the sticks (off, and said why, when no match covers the moment),
the sound, when it expires, and the preview image picked from frames across the window or `this frame` at the
playhead. `preview` renders the bundle into the server's cache and shows the viewer itself in the panel; `publish`
takes that preview as it is (nothing is cut twice) and shows the link to open or copy, and `take down`. With a
share up, the panel opens on it, filled as it was made: `update` makes the bundle again under the same link (the
expiry stays unless changed), `new link` publishes another. A shared moment carries 🔗 in the moments list. The configuration page's **shares** tab lists every share that is up (the
moment, the clip, the window, until when), opens or copies the link, takes one down, and shows the expired and
revoked ones on request.

**acroscope itself is never reachable from a share.** The server has no authentication of its own, so a share is a
static bundle: a web server serves the shares folder, read-only, on a domain of its own (`compose.yaml` runs one on
`:8071`, `shares.Caddyfile`: no listing, nothing hidden, `X-Robots-Tag: noindex`; the public name in front of it
is the host's business). Or the bundle is pushed elsewhere: `ACROSCOPE_SHARE_PUSH` is a command run after a bundle is
rendered (`rclone copy {dir} remote:bucket/{token}`, `rsync -a {dir}/ host:/srv/shares/{token}/`: split like a
shell line, `{dir}` and `{token}` filled in, no shell) and `ACROSCOPE_SHARE_REVOKE` the one that takes it down
(`rclone purge remote:bucket/{token}`), so a laptop with no server of its own publishes to a bucket. A push that
fails leaves no share; a revoke that fails leaves the share up and says so.

The link is the secret: 24 random characters (more than 120 bits), no index anywhere. A secret link is still not private
(links get forwarded, chat apps fetch them for a preview, a link pasted in public gets indexed), so a share
**expires after 30 days** unless `--expires` says otherwise (`12h`, `2w`, `never`); `acroscope unshare <token>`
takes one down at once, and the nightly housekeeping removes expired bundles. A bundle is static, so housekeeping
(at every server start too) also writes the page of every share that is up again when the viewer shipped with
acroscope is newer than it: a better viewer reaches the links already out; the clip and the link stay as they are. `acroscope shares` lists what is up
(`--all` with the expired and revoked ones). The bundle carries nothing that names the source: no session, clip,
log, craft, date or moment id, and the viewer fetches nothing but its own clip (no fonts, no scripts, no preview
image). The clip's picture is what it is, though: the OSD is burned into analog DVR footage, so the craft's name, the
timers and the battery are in every share; before sharing, look at the frames for anything that locates the place
(a house, a street) or shows other people, and think about what the flying itself shows; the issue has the
checklist.

## Configuration page

`/config` (the ⚙ in the player's header) is where the pilot sets what the log cannot say, over the shipped tricks,
in six tabs: **tags** (the tag manager, moved here from the player), **shares** (what is published on a secret link,
see *Sharing a trick*), **detection** (the tricks and the parameters that judge them, below), **osd** (the OSD profiles,
checked on a frame of a clip, see *OSD profiles*), **devices** (what may upload through the drop: pair one and read
its code, once; revoke one; see *The drop*) and **bin** (the clips in the server's trash: ▶ plays one, **bring back**
asks it back; see *The Bin*).

Detection reads summary first, for all quads or for one: the quads seen in the logs by their header name are chips at
the top, each with the count of its overrides. With *all quads* chosen a change applies to every quad; with a quad
chosen (its size, weight and hover throttle shown) it is an override for that quad's flights only, which a log gets by
itself through the craft name in its header, everything else coming from all quads. Then the skill preset, then the
*overrides*: what this scope sets, each item with its own ↺ (a trick entry's ↺ takes back its on/off; what else it
sets, the pilot's own trick or examples, is the raw layer's to change). With all quads, the default quad's section
(`[craft.default]`, which goes over the all-quads values for every quad) is listed as *every quad*, and a value or
switch that comes from it is changed there. Then the tricks in force with their
switches; a trick opens to the parameters it reads (the value in force, the shipped default where it differs, which other
tricks the parameter moves) and, folded under it, how it is found (its segments, conditions, title, examples). Folded at
the bottom: every parameter at once, filtered by parameter or trick; the checks (the examples against the server's logs, and
the tricks scored against a session's tagged moments: found, missed with arm and time, detections on no moment); and
the tricks file (export, import replacing or merging) with the raw layer as the server keeps it. The old links
(`#profile`, `#drones`, `#tricks`, `#settings`) open detection. Every change goes to
the server as the whole layer, checked as a tricks file is; a refused one shows its message and changes nothing. The
player's suggestions follow on the next look.

## Player

`acroscope serve` on the box that holds the data; open `http://<host>:8070/` in Chrome. Pick a session, pick a clip,
play. Keys: space, arrows (2 s, shift 10 s), `,` `.` (frame), `i` `o` (in/out), `t` (tag from in/out), `n` `p`
(next/previous moment), `l` (loop the current moment), `s` (virtual sticks on/off). The strip under the video shows
the moments, the suggested untagged events (hollow), the arm coverage and the throttle. The readout shows arm time,
throttle, tilt and vbat at the playhead. Over the picture, where a log covers it, the virtual sticks show the log's
sticks (Mode 2: throttle and yaw left, pitch and roll right), each dragging its last 0.8 s behind it.

The logs tab lists a session's logs by power cycle, each arm with the clip that covers it. On top, 🎯 runs automatch
on the session's clips without a match (a log that came after its clips; matches made by hand are left alone). On each
log: ⤓ downloads the .bbl (for Blackbox Explorer), ⇄ moves it to another session, 🗑 takes it out of this one (its
matches here are deleted, the file stays). A log taken out of a session stays out: the refresh attaches a session's
same-date logs only when it has none, and never one taken out by hand. Deep log reading stays in the Betaflight
App's blackbox viewer.

Beside the clips and the logs, the **inbox** tab shows the batches and what became of them. A clip deleted with 🗑
waits in the configuration page's **bin** for 7 days (see *The Bin*).

Chrome on Linux has no HEVC decoder: clips before the H.264 switch need `acroscope transcode <session>` (proxies in
the cache; `--replace` rewrites the files in the data dir).

## Units and conventions (from the log)

Every `metrics` result carries a `conventions` block with these facts, so they never need re-deriving.

`gyroADC`/`gyroUnfilt` in deg/s; `rcCommand[0..2]` ±500 = ±100 % stick, `rcCommand[3]` 1000–2000; `vbatLatest` in
0.01 V; `accSmooth` /2048 = g; `imuQuaternion` /32767. Roll + = right, pitch + = nose down, yaw + = nose left (stick
and gyro alike; checked against the picture on 10-10 001 and 005); a back flip or a powerloop integrates to a
negative pitch angle. The firmware's `flightModeFlags` labels are wrong (shows ANGLE while the OSD shows AIR).

## Brand

The mark (a powerloop seen through a scope), the wordmark, the favicon, the app icon and the banner above live in
`acroscope/static/brand/`. `BRAND.md` there has the concept, the palette, usage notes and the commands that
regenerate the PNGs; `scripts/brand.py` generates the geometry.

## License

Acroscope is free software, licensed under the GNU Affero General Public License v3.0 or later
(AGPL-3.0-or-later, see `LICENSE`). You may use, study, share and modify it; if you run a modified
version as a network service, you must offer users the source of your modified version.

Contributing is covered in `CONTRIBUTING.md`: code contributions are under the same AGPL-3.0-or-later,
and contributed trick data (footage, blackbox logs, labels) is under CC BY 4.0.
