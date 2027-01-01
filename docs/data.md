# Data layout

The **data dir** holds the footage, the logs and what arrives; the **database** what acroscope knows about them;
the **cache** what can be made again. The [settings](#settings) say where each is.

`video time = arm time + offset`. The clips have static cut out, so an offset only holds within one arm; a clip can
have several matches.

## The data dir

`ACROSCOPE_DATA` names it.

| Path | What is there |
|---|---|
| `videos/<YYYY-MM-DD[-session]>/<id>.mp4` | The clips: H.264, no-signal stretches cut. The file name is the clip's id; its readable name (`<date>_NNN`) is in the database. Older clips still carry that name as the file name. |
| `blackbox/*.bbl` | Full flash dumps, many arms per file. |
| `inbox/<batch>/` | What arrives, until [ingest](ingest.md#a-batch) consumes it. |
| `drop/<device>/<batch>/` | What a paired device has sent of a batch so far (see [The drop](drop.md)). Whole and committed, it becomes `inbox/<batch>/` in one step. |
| `originals/<session>/<id>.mov` | The originals, kept 90 days after the compressed clip verified. |
| `prep/<device>/<batch>/<name>/` | The encode of a clip prepared while its batch was still arriving through the drop, until ingest takes it or its batch goes: see [Before the commit](ingest.md#before-the-commit). An encode is removed earlier when the drop needs its room for an upload. |
| `originals/.ingest/<batch>/` | A batch's clips taken out of the inbox and their encodes, until each is in place. Its logs (`logs/`), until each is in `blackbox/` and recorded. What a crashed ingest left there, the retry finishes. |
| `originals/.bin/<run>/` | The encode of a clip being brought back out of the bin, until it is in place. One that a run that died left, housekeeping clears after a day. |
| `trash/<date>/<session>/` | Deleted clips (the clip and its original); under `short/` the clips ingest found too short to keep, under `broken/` the ones it could not read. See [The Bin](bin.md). |
| `trash/<date>/<session>/blackbox/`, `rest/` | Of a session deleted whole: its own logs, and what else its folders held. See [A deleted session](bin.md#a-deleted-session). |
| `state/acroscope-<date>.db` | Nightly copies of the database (seven kept). |
| `shares/<token>/` | A moment published on a secret link (`index.html`, `clip.mp4`; see [Sharing a trick](sharing.md)). A static web server serves this folder on a domain of its own, never acroscope itself. |

## The database

Everything acroscope knows about a session is in one SQLite database, owned by the server: its clips with duration
and codec, its blackbox files, the matches (video <-> arm + offset), the moments, the notes. `ACROSCOPE_DB` names the
file.

It also keeps what outlives a clip: the [fingerprint](ingest.md#a-clips-fingerprint) of every clip a batch brought,
so a card is never asked for a clip twice.

The server walks the data dir in the background: at start, every 5 minutes, and on `refresh`.

- New session folders and clips are registered.
- A clip whose file is gone is marked `missing_since`, and keeps its matches and moments until an explicit `purge`.
- A folder that cannot be listed, or lists no clip at all, marks nothing: an unmounted or half-synced Drive never
  looks like a deletion.

The pre-database `videos/<session>/session.json` files are imported once by `acroscope import-json` (a server with
an empty database does it at start) and not read afterwards.

## What a session says of itself

A session is described by fields, beside the key its folder is named by:

| Field | How many | What it is |
|---|---|---|
| place | one, or none | Where it was flown: a name from the places (`home`, `park`). |
| tags | any number | What the outing was (`race-practice`, `gear-test`). A moment's tags say what happened in it. |
| note | one | Free text. |

- **The places** are a list the pilot keeps, each with a colour, in the order they were first named. A place is
  defined by being used: a name not in the list joins it with the next colour. A name in another case is the same place.
- **A place dropped from the list** leaves its sessions their word for it, as a moment keeps a tag nobody defines.
  Editing or merging those sessions does not bring it back. Named again, in any case, it has those sessions again.
- **A place's and a tag's name** is one line of at most 40 characters, without a comma, and without a `.` or `..`
  between slashes.
- **The key** is `<date>-<name>` for a session a name made, and `<date>-<id>` for one a batch that says its place
  made (`s` and ten hex digits). Either way its first ten characters are its date.
- **A key of a date and an id** is not shown for a name: the player and the lists say the day and the place
  (`2026-10-04 · park`, the second of one day and place `2026-10-04 · park (2)`). The key itself, which is the folder's
  name, is in the head of the picker's form, in the tooltips and in the CLI.
- **Which session a batch joins**, and what the session takes from it, is in
  [The session a batch joins](ingest.md#the-session-a-batch-joins).
- **A merge** leaves the session merged into its place, or gives it the other's when it has none, and adds the
  other's tags to its own.
- **A note both had** is there once after a merge. What both had, a tag or a note, is no longer a device's to take back
  (see [The session a batch joins](ingest.md#the-session-a-batch-joins)).

The session list shows more, counted and never stored:

| In the list | What it is | From |
|---|---|---|
| `duration` | The seconds of its clips. | the database |
| `flights` | The arms a clip of it covers. An arm matched in two clips is one flight. | the matches |
| `air` | The seconds of those arms. `null` while none of them is decoded. | the decoded cache |
| `crafts` | Their `Craft name`s. | the decoded cache |
| `moment_tags` | How many of its moments carry each tag. | the moments |

Nothing is decoded for the list: an arm not in the cache yet counts as a flight and adds no air time.

## A CLI on another machine

A CLI on another machine does not open the database. Set `ACROSCOPE_URL=http://<server>:8070`, or put the URL in
`~/.config/acroscope/url`, and:

- everything in the database goes through the server's [API](api.md);
- the commands that need the clips, the logs or the cache run on the server: `arms`, `decode`, `metrics`, `events`,
  `tricks` (all but `export` and `import`), `frame`, `sheet`, `osd`, `osd-profile read`, `automatch`, `match`, `attach`,
  `detach`, `tag`, `recut`, `sessions`, `inbox`, `bin`, `share`, `unshare`, `shares` (the list is `cli.PROXIED`);
- frames and sheets come back as files into the local cache;
- such a command runs as a job on the server that the client polls (`POST /api/cli` with `async`,
  `GET /api/cli/<job>`), so a long one (automatch over a whole session) hits no read timeout;
- a server with a token is sent it: `ACROSCOPE_TOKEN`, or the one line of `~/.config/acroscope/token`
  ([From the CLI](access.md#from-the-cli)).

Nothing on that machine needs the data dir. `acroscope --version` says which store the CLI is using: the local
database, or the server.

## The cache

`ACROSCOPE_CACHE` holds decoded arms (`arms/<bbl>/arm-NN.bin` plus `arms.json`), extracted frames, ffprobe results,
OSD readings and H.264 proxies. Delete it any time.

The frames, probes, OSD readings and proxies are filed under the clip's session. A session rename or date change, a
clip move and a merge take them along, never over what is already there. Decoded arms are filed by the log's name
and stay where they are.

`prep/<device>/<batch>/<name>/` holds the arms of a log decoded while its batch was still arriving through the
drop, until ingest takes them or their batch goes: see [Before the commit](ingest.md#before-the-commit).

A clip prepared the same way has its encode in the data dir's `prep/`, and only its OSD reading here.

## Settings

All of them are environment variables.

| Variable | What it sets | Unset |
|---|---|---|
| `ACROSCOPE_DATA` | the data dir | `~/gdrive/fpv` |
| `ACROSCOPE_DB` | the database file | `~/.local/share/acroscope/acroscope.db` |
| `ACROSCOPE_CACHE` | the cache | `~/.cache/acroscope` |
| `ACROSCOPE_URL` | the server a CLI on another machine talks to | the one line of `~/.config/acroscope/url`, else the local database. Set but empty: the local database, the file not read |
| `ACROSCOPE_TOKEN` | on a server: the token every request is asked for ([Who the server answers](access.md#the-token)). On a CLI on another machine: the token it sends that server | a server asks for none. A CLI reads the one line of `~/.config/acroscope/token`, else sends none. Set but empty: none, the file not read |
| `ACROSCOPE_LABEL` | a word for this server, shown beside the name in the pages' header and first in the tab's title: for a host that runs two ([A build of a branch beside a release](releases.md#a-build-of-a-branch-beside-a-release)). At most 24 characters | nothing is shown |
| `ACROSCOPE_FONTS` | a folder of `.mcm` fonts for the [OSD profiles](osd-profiles.md), for a machine without the internet | fetched once into `~/.cache/acroscope-fonts` |
| `ACROSCOPE_DROP_URL` | the drop's own address, when it has a host of its own ([Behind a reverse proxy](drop.md#behind-a-reverse-proxy)) | the address the configuration page was opened at |
| `ACROSCOPE_DROP_QUOTA` | bytes all devices together may have staged | 50 GB |
| `ACROSCOPE_DROP_MIN_FREE` | bytes the data dir keeps free of staged files. Clips prepared [before a commit](ingest.md#before-the-commit) are kept out of that room too. | 5 GB |
| `ACROSCOPE_PREP_MIN_FREE` | bytes the cache's disk keeps free of what is decoded of a log [before a commit](ingest.md#before-the-commit) | 1 GB |
| `ACROSCOPE_PREP_CLIPS` | `0`: no clip is prepared before its commit (logs still are). None that was prepared before it was set is taken either. Any value but `1`, `true`, `on`, `yes` or none switches it off. | clips are prepared |
| `ACROSCOPE_SHARES` | the folder the share bundles are written to | `shares/` in the data dir |
| `ACROSCOPE_SHARE_URL` | the public base URL a share's link is printed with | `share` prints no link |
| `ACROSCOPE_SHARE_PUSH` | a command run after a bundle is rendered ([Where a share is served](sharing.md#where-a-share-is-served)) | nothing is pushed |
| `ACROSCOPE_SHARE_REVOKE` | the command that takes a pushed bundle down | nothing is run. With a push command and no revoke command, nothing is published or taken down: set both |
