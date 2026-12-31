# CLI

The agent side. Every command below is `acroscope <command>`. `acroscope --help` lists them, and
`acroscope <command> --help` has the options.

- **Sessions and clips accept unique fragments**: `acroscope events 10-07 007`.
- **A session is also found by what it says of itself**: words that fit one session only, each in its key, its place
  or one of its tags, in any case (`acroscope events "10-14 park" 007`). A fragment only one key has wins over them.
- **Times** are seconds or `m:ss.s`.
- **Output** is a table or a line for humans; `--json` gives JSON on the commands that list or measure.
- **`acroscope --version`** says which store the CLI is using: the local database, or the server from
  `ACROSCOPE_URL` (see [A CLI on another machine](data.md#a-cli-on-another-machine)).
- **A server with a token** gets it from the CLI's `ACROSCOPE_TOKEN`, or from `~/.config/acroscope/token`
  ([From the CLI](access.md#from-the-cli)). Without it every command ends with one line that says so.
- **It starts with the CLI's own version**, and the commit when its build knows it
  (see [Which build is running](releases.md#which-build-is-running)).

## Sessions and clips

| Command | What it does |
|---|---|
| `sessions [session]` | Lists the sessions with their place, tags and air time, or shows one: clips, arms with coverage, moments. |
| `describe <session> [--place <name>] [--tags a,b]` | A session's place and tags: says them, or sets those named. `--tags` replaces the list; `''` takes the place or the tags off. |
| `places` | The places, with their colour and how many sessions each has. |
| `place <name> [--color #rrggbb \| --rename <new> \| --rm]` | Defines a place or changes its colour. `--rename` gives it another name and its sessions follow; `--rm` drops it from the list. |
| `scan` | Registers every session folder (the server does it every 5 min). |
| `refresh <session>` | Brings a session in line with its folder: the clips in (durations, codecs), gone clips marked missing, the logs of its date attached when the session has none. |
| `purge <session> [clip] [--days N --yes]` | Removes clips marked missing, with their matches and moments. |
| `note <session> "<text>" [--clip NNN]` | The note of a session, or of one clip. |
| `session rename <session> <new>` | Renames a session (the date is its first ten characters). The date must be a real day, here and for `move` and `merge`. The same name in another case is another name. |
| `session date <session> <YYYY-MM-DD>` | Changes its date. |
| `session move <session> <clip> <to-session>` | Moves a clip to another session. |
| `session merge <session> <into-session>` | Merges one session into another. |
| `session delete <session> <clip>` | Deletes a clip: the file into `trash/<date>/` for 7 days, its rows kept by [the bin](bin.md). |
| `session delete-session <session> [--yes]` | Deletes a session whole: its clips, its own logs and its rows into [the bin](bin.md#a-deleted-session) for 7 days. `--yes` when moments or matches go with it. |
| `transcode <session> [clips...] [--replace]` | H.264 proxies in the cache, or with `--replace` the clips replaced in place. |
| `import-json [session]` | One-off: the pre-database `session.json` files. |

## Getting clips in

| Command | What it does |
|---|---|
| `inbox` | The batches in `inbox/` and their status, and what became of them since. A batch a device is still uploading is listed as `uploading`, with what has arrived of it. |
| `ingest [batch...]` | Consumes batches now (the server does it on its own). See [Ingest](ingest.md). |
| `prepare <device> <batch> <name>` | Prepares a file a device has staged, ahead of its batch's commit: a log decoded, a clip compressed and its clock read (the server does it on its own, and only there). See [Before the commit](ingest.md#before-the-commit). |
| `recut <session> <clip>` | Compresses a clip again from its kept original (a cut that took real footage, or a mis-stamped frame rate). Moments and matches move with it; a match across an old cut or on a changed clock is listed under `check`. |
| `bin` | The clips in `trash/` (deleted, too short, unreadable): their size, why, where they go back and the days left. A session deleted whole is one line, its clips indented under it. |
| `bin restore <id> [--to <session>]` | Asks one back, and the server brings it in on its next turn. `--now`: here and now, what that turn runs. See [The Bin](bin.md). |
| `bin restore <session's id> [--to <session>]` | Asks a deleted session back whole. `--to`: under another name, or into a session there is. |
| `devices` | The devices that may upload through [the drop](drop.md). |
| `devices add <name>` | Pairs one, and prints its token, once. |
| `devices revoke <id>` | Stops a device's token; what it had staged goes. |
| `housekeeping` | The [fingerprints](ingest.md#a-clips-fingerprint) of clips held from before are noted, before anything goes; originals past retention go; `trash/` days older than 7 go (their `broken/` after 90; the bin forgets them); a batch a device staged and left for 7 days goes; expired shares go; the database is backed up into `state/`. A step that fails is named with its error under `failed` in the result and on stderr; the steps after it still run, and the command ends 1. The server's nightly run says the same in its log. |

## Logs and matching

| Command | What it does |
|---|---|
| `arms <bbl>` | Lists the arms (decodes the whole file into the cache once, ~30 s). `--force` decodes it again: also a log whose decode [ingest stopped](ingest.md#a-log-that-takes-too-long-to-decode). |
| `fetch-log <bbl> [--to DIR]` | The .bbl as it is, onto this machine (the player's ⤓; for blackbox_decode or Blackbox Explorer). By file name, or a fragment unique among the sessions' logs. |
| `decode <bbl> <arm> [--csv]` | Caches one arm. `--csv` dumps it like blackbox_decode, for the old scripts. |
| `attach <session> <bbl>`, `detach <session> <bbl>` | A blackbox file dated another day, added to a session or taken out (detach drops its matches there). |
| `automatch <session> [clips...] [--write] [--unmatched]` | Matches clips to arms from the OSD timers. It proposes; `--write` records. `--unmatched`: only the clips without a match (the player's 🎯 in the logs tab). See [Matching clips to arms](matching.md). |
| `match <session> <video> <bbl> <arm> <offset> [--boot]` | Records a video <-> arm match by hand. `--boot`: every other arm of the same power cycle too. |
| `unmatch <session> <video> [arm]` | Removes a clip's matches: all, or one arm's. |
| `osd <session> <clip>` | The timer readings and arm runs of a clip. |

## Measuring

| Command | What it does |
|---|---|
| `metrics <session> <video> <from> <to>` | Numbers for a window: a summary and the rotation segments. `--profile [STEP]` for a table, `--loop` adds the powerloop summary, `--orbit` the orbit table. |
| `metrics --arm <bbl>:<n> <from> <to>` | The same, in arm seconds, without a session. |
| `events <session> [video]` | The tricks file's suggestions: flip, roll, powerloop, split-s, dive, crash, gyro-kick, motor-loss. |
| `events ... --shipped` | The same from the shipped tricks file alone, without the pilot's layer (what the real-data pins read). |
| `frame <session> <video> <t>... [--osd]` | JPEGs of frames. `--osd` enlarges the OSD strip (arm timer, total, vbat). |
| `sheet <session> <video> <t>...`, or `--from --to --every` | One JPEG tiling several timestamped frames: one look for the agent. |

## Tricks

More in [Tricks](tricks.md).

| Command | What it does |
|---|---|
| `tricks [list]` | The tricks in force. |
| `tricks show <id>` | One trick in full. |
| `tricks features [kind]` | The names a condition may use. |
| `tricks check [id...]` | The examples run against the logs. |
| `tricks explain <bbl>:<arm> [from] [to]` | Every window of an arm with each trick's verdict. |
| `tricks eval <session>` | The tricks scored against a session's tagged moments. |
| `tricks layer` | The pilot's layer in the database. |
| `tricks set <param> <value>`, `unset <param>`, `on <id>`, `off <id>`, `skill <name\|none>` | One change to the layer, checked first. |
| `tricks export [file]` | The layer as a tricks file to share. |
| `tricks import <file> [--merge]` | A tricks file brought in, whole or over your own. |

`--craft X` is for one quad: `list`, `show`, `check`, `explain` and `eval` judge as that quad's section has it, and
the changes (`set`, `unset`, `on`, `off`, `skill`) go into that section.

## Moments and tags

| Command | What it does |
|---|---|
| `tag <session> <video> <from> <to> "<title>"` | Adds a moment, or with `--id mNN` replaces one. `--tags flip,crash`, `--note ...`, `--metrics` (stores a metrics snapshot; needs a match). |
| `untag <session> <id>` | Removes a moment. |
| `moments <session>` | Lists a session's moments. |
| `tags [session]` | The tag vocabulary by category, with how many moments use each tag. |
| `tagdef <name> --category C [--color #rrggbb]` | Defines a tag in a category, or moves it there. `--rm` drops the definition. |
| `category <name> [--color #rrggbb]` | Creates a tag category (needs `--color`) or changes its colour. `--rm` drops an empty one. |
| `import-xspf <session>` | One-off: imports `videos/<session>/moments.xspf`. |

## Sharing

More in [Sharing a trick](sharing.md).

| Command | What it does |
|---|---|
| `share <session> <moment>` | Publishes one moment on a secret link: the clip around it with the sticks drawn over it, as a static bundle. Prints the link. Options: `--pad S` (default 2, and 0 for a moment of 10 s or longer) or `--from T --to T`, `--text "..."`, `--expires 30d\|never`, `--no-sticks`, `--audio`, `--poster T`, `--update TOKEN`. An update names the share's own moment: another one is refused. |
| `unshare <token>` | Takes a share down. |
| `shares [--all]` | The shares that are up; `--all` with the expired and revoked ones. |

## OSD profiles

More in [OSD profiles](osd-profiles.md).

| Command | What it does |
|---|---|
| `osd-profile [list]` | The stored profiles. |
| `osd-profile show <name>` | One stored profile, derived. |
| `osd-profile derive <dump>` | A profile from Betaflight's `diff all`, not stored. |
| `osd-profile save <name> <dump>` | A profile from a dump, stored under a name. |
| `osd-profile rm <name>` | Removes a stored profile. |
| `osd-profile read <name> <session> <clip> <t>` | What a profile reads on one frame. `--fit`: the grid that reads it best. `--fonts`: the Configurator's fonts ranked on it. |

`derive` and `save` take the font as `--font NAME` or `--mcm FILE`, and `--grid X,Y`.

## The server

| Command | What it does |
|---|---|
| `serve [--host 127.0.0.1] [--port 8070]` | Runs the player and the API, on this machine alone. `--host 0.0.0.0` opens it to every machine that reaches this one: set `ACROSCOPE_TOKEN` then, or it warns at its start ([Who the server answers](access.md)). `--no-warm`: without the background loop, so no scan every 5 minutes (nor the decoding and probing at start), no ingest of the inbox, no daily housekeeping. |

## Units and conventions (from the log)

Every `metrics` result carries a `conventions` block with these facts, so they never need re-deriving.

| What | Unit or sign |
|---|---|
| `gyroADC`, `gyroUnfilt` | deg/s |
| `rcCommand[0..2]` | ±500 = ±100 % stick |
| `rcCommand[3]` | 1000–2000 |
| `vbatLatest` | 0.01 V |
| `accSmooth` | /2048 = g |
| `imuQuaternion` | /32767 |
| roll | + = right |
| pitch | + = nose down |
| yaw | + = nose left |

- The signs hold for stick and gyro alike; they were checked against the picture on 10-10 001 and 005.
- A back flip or a powerloop integrates to a negative pitch angle.
- The firmware's `flightModeFlags` labels are wrong (shows ANGLE while the OSD shows AIR).
