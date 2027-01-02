# Working on acroscope

acroscope brings Rudi's FPV flights together: each flight's DVR clip and its blackbox log, matched and kept to find,
tag, measure and ask about. A flying day comes in through the companion app, the drop and ingest; the player, the
trick engine, an agent on the CLI and share links look back at it. It is agent CLI + player + API over one data
layer. `README.md` has the overview and the code layout; `docs/` is the reference, a page per area: the data layout,
the CLI, the API, ingest, the drop and the rest. This file is for the session that changes the code.

## Where things are
- Code: this repo (`szrudi/acroscope`, main). Venv `.venv` (`.venv/bin/acroscope`), Python 3.13; the dependencies are
  the stdlib plus orangebox, nothing else (no numpy: the container is python:3.13-slim). ffmpeg/ffprobe on the PATH.
  `gh` on this machine is logged in as `joan-grazo`, so issues and PRs filed from here carry that account.
- Package layout (#60), by the workflow's phases: `sources/` (the raw inputs, read: blackbox, video, the OSD reader,
  osdprofile, betaflight) and `store/` (db, remote, sessions: `store()`, the resolvers, the scan; edits, upkeep)
  underneath; the phases `ingest/` (the batch in `__init__`; intake, encode, clock, recut, drop, trash: the Bin, repair: an unfinished DVR recording rebuilt, prepare: a staged file's work done before its commit, fingerprints: what tells a clip from every other), `match/` (manual, pairing,
  planner, automatch), `analyse/` (metrics, lanes, events; `tricks/` beside it), `review/` (moments), `share/`; the
  surfaces on top, `cli/` (a module of commands per phase, each with its parser lines in `add()`; the groups are named
  like the packages they serve, so in `cli/__init__` a name like `store` or `share` is the group) and `server/` (the
  handler; `jobs`: child processes, the CLI proxy, the background; `drop`: the paired devices' door). A module imports from its own layer or an earlier
  one, never a later one (`tests/test_layers.py`; a new part of the package goes in its `LAYERS`); a layer that needs a
  later one's work runs it as a child (`python -m acroscope.cli`, as ingest runs automatch). New logic goes into the
  phases and the surfaces parse and print, so the CLI, the API and an MCP server can share it (#60 moved
  `automatch.run`, `events.on_clip`, `lanes.stick_frame` there); still in a surface: the OSD tab's profile building
  (`server.osd_derive`; the CLI's `osd-profile` builds its own), and the pilot's tricks layer read from the store and a
  tricks file imported (once per surface). Another module's functions are called through the module (`osd.read_timers`,
  never `from .osd import read_timers`), so a test's `patch.object(osd, ...)` reaches every caller. Imported by name:
  the `config` constants (each module holds its own copy: patch the module that uses one, as the tests do, or set the
  environment before import), classes and exceptions (`Arm`, `Library`, `RemoteError`), `db.now`, and the CLI's helpers
  in `cli/common` (`out`, `fmt_time`, `parse_time`, `_session`, `_arm_for`, `_segment_count`; patch the group module if
  a test needs one).
- Data: the data dir (`ACROSCOPE_DATA`) is the acroscope LXC's `/data`, a bind mount of the homelab's `Data/fpv` dataset
  (szrudi/homelab#102): `videos/`, `blackbox/`, `inbox/`, `originals/`, `state/`. Matches, moments, notes, tags and
  batches are in the server's SQLite database (`acroscope/store/db.py`), live at `/opt/acroscope/state/acroscope.db` on
  the LXC with a nightly copy in `/data/state/`. **joan has no data**: `~/.config/acroscope/url` points the CLI at
  the server, the store calls go to the API, and the commands that need clips, logs or the cache (`cli.PROXIED`)
  run on the server through `POST /api/cli` (a child process, allow-listed in `server.jobs.PROXIED`); frames and sheets
  come back through `GET /api/file` into the local cache. The server is `ACROSCOPE_URL`, else the URL file, so
  unsetting the variable still reaches the live server: a throwaway run needs `ACROSCOPE_URL=` (empty: a private
  local database, said on stderr); check with `acroscope --version` (it names the store) before anything that
  writes. joan's `~/gdrive/fpv` is Rudi's Drive folder: notes and gear docs only now (the flight-analysis session's
  `CLAUDE.md`, `app-handover.md`, `video-blackbox-index.md`); the clips and logs left it on 2026-10-10.
- Ingest (`acroscope/ingest/`): a batch reaches `inbox/` through the drop, or as a folder put there by hand on the
  server (`.done` last); the server numbers, compresses, files, decodes and automatches it. A batch is read as
  anyone's, a second wall behind the drop's own checks and the only one for a folder put there by hand: keep the
  regular-file/plain-name rules in
  `ingest/intake.py` (`batch_entries`/`plain_name`/`_take`). A clip's file name is its id; its readable
  `<date>_NNN` name is a column; `sessions.resolve_clip`/`clip_path` take either, or the number. Never
  `video.resolve_video` in a command.
- The drop (#75, `acroscope/ingest/drop.py`, routes `acroscope/server/drop.py`): the door a paired device (the
  companion app) uploads through, tus 1.0.0 plus a commit; `docs/drop.md` has the protocol and
  `tests/drop_client.py` the device's side. Its rules, each pinned in `tests/test_drop.py` or `tests/test_drop_api.py`:
  every path under `/drop/` asks for the device's token first (401 otherwise; never the server's own token, which the rest of the API asks for where it is set);
  a path with a `.` or `..` segment (in everything sent before the query, decoded: behind a `%2F`, a `;` or a `#` too) is a 404 on every route
  (`Handler._drop`), which is what keeps a proxy's
  login-free `/drop/*` rule from being a way to the API (the proxy matches the resolved path and forwards the written one);
  files are staged in `drop/<device>/<batch>/files/`, root's own and never inside `inbox/`; the commit is one rename
  with `.done` already written, onto nothing (a folder or a link by that name in the inbox refuses it); names go through
  `drop.batch_ok`/`name_ok`/`device_ok` before any path is built; a batch id is used once, since the app deletes its
  copy when the server reports that id done; a device sees and retries only its own batches (`batches.device`); the
  one thing it hears of a batch that is not its own is whether the server has a clip whose fingerprint it sends, or is
  getting it (#135, `POST /drop/fingerprints`, `drop.known`: two lists and nothing else, so no batch, device, file or
  session; `have` only for a clip that a batch which is done took in, or one held from before that no batch noted, so
  nothing lets a card be freed of a clip ingest never took in; `arriving` for one staged whole or in a batch not done; the staging read before the
  database, since a commit moves a clip from the first into the second); a clip's fingerprint is worked out by the
  server from bytes that are its own (a staged clip once it is whole, the commit, ingest's take, housekeeping's
  backfill; never one a device sent) by hashing two MiB of it, which reads the bytes and makes nothing of them, and
  the row of a clip its batch took in is never taken out or written over, whatever becomes of the clip (a session
  deleted whole and brought back among it, a commit under its batch's id too: `Db.set_fingerprints`), while what a
  commit noted of a batch it never moved goes with the staging (`drop._forget_unmoved`); it is of the clip as it came, never of an encode (one prepared ahead neither) or of a rebuilt
  recording, so a retry keeps what was noted of a clip an earlier run took (`note_fingerprint(over=False)`; a clip is in the
  work folder's `taken/` only once it is noted, in `taking/` before), and it is
  not `drop.file_stamp`, which tells a preparation which file on disk it is of without reading it; `ingest/fingerprints.py` and
  the app's `Fingerprint.kt` are one function, changed together, and `tests/data/fingerprints.json` is the vectors
  both sides' tests read; a
  body's end is known before any of it is read (a chunked one is refused, the connection ends); an answer carries the
  drop's own words, never the system's (an `OSError` names the server's paths: those go to the log; a batch's
  `error` from ingest is told without its folders, and the failure a retry answered (`retried`) and the commit's time (`committed_at`) not at all, `drop._public`).
  What is staged shows in the inbox as `uploading` rows (#112: `drop.staged`, merged in by `ingest.list_inbox`) and
  never through `/drop/`: the drop's own lookups (`_status`, `batches_of`) ask for `list_inbox(staged=False)`, which
  is also what keeps a commit from waiting on the lock it holds (`staged` takes `_meta`). One staged file is read for
  that row, the sidecar, for the session it plans (`_planned`: whole, 64 KiB at most, a name a folder can have). The
  server's part runs in request threads (the copying is I/O); nothing there decodes or probes what arrived. What is
  prepared before the commit (#112, `ingest/prepare.py`: a whole staged log's arms; a whole staged clip's look, encode
  and clock) is made by a child from the background turn (`server.jobs.prepare_staged`), only reads the staged file,
  lives under `prep/<device>/<batch>/<name>/` (`drop.prep`: a log's in the cache, a clip's in the data dir beside the
  staging, each one rename from where it ends up) and is a cache: ingest decides what it decided before and takes
  what was prepared only for the file with the same `drop.file_stamp` (inode, size, mtime) under the same name:
  a log's arms into a slot of the arms cache that has no current index (`prepare.adopt`), a clip's look and encode when
  they were made as they would be made now (`prepare.take`: the numbers in `prepare._made`, the OSD's
  `osd.stamp`, `prepare.VERSION`, which goes up with any other change to what a clip comes out as). Ingest and the
  preparation run the same two functions on a clip (`ingest._look`, `ingest._encoded`): a step added to a clip's
  ingest goes into one of them, or the two paths part. What was prepared goes with its file, batch or device
  (`terminate`, `expire`, `forget`, and ingest at the end of a batch that is done; one that failed keeps it for its
  retry); `tests/test_prepare.py` and `tests/test_prepare_clips.py` pin it, the with-and-without sameness first (the
  latter's last class with the real ffmpeg). Ingest records a log before it looks for its prepared arms, and nothing
  about what was prepared may fail a batch (`process_batch`'s `ahead`); the child has `jobs.PREPARE_TIMEOUT`
  (`PREPARE_CLIP_TIMEOUT` for a clip), is not started for a log over `jobs.PREPARE_MAX` and is stopped with the ffmpeg
  it started (`jobs._run`), a preparation that
  failed or was stopped is noted with the file and not tried again (`prepare.failed`), and nothing is prepared
  without room (`prepare.room`: `ACROSCOPE_PREP_MIN_FREE` on the cache's disk for a log, the clip's own size spare on
  the data's for a clip). A clip is prepared on a hard link of the preparation's own (the commit and ingest move
  the other name), and the inbox's rules refuse a file with two links (`intake.batch_entries`, `_take`): so the work
  folders a killed preparation left (the names with a dot before them) are cleared by a server that starts
  (`jobs.first_start`) and by ingest before it looks at a batch's files (`prepare.settle`), and that order stays.
  `ACROSCOPE_PREP_CLIPS=0` leaves the clips to ingest. Tokens are
  in the `devices` table as SHA-256 hashes: `db.add_device` returns the token once, nothing else may print or store it.
  `ACROSCOPE_DROP_URL` is the drop's own address when it has a host of its own: it goes into the pairing code, and a
  request that names it (in `Host`, `X-Forwarded-Host` or an absolute-form target; a host name by the name alone,
  read as loosely as a proxy reads one: any port, case, brackets; an IP address with its port) gets `/drop/` and
  nothing else (`Handler._at_the_drops_host`, `server.drop_host`), so the proxy and the server need not read a path
  alike; never the player's name. `serve` refuses a value with no host in it. Like `ACROSCOPE_SHARE_URL`, it and the
  vhost behind it are homelab settings (never in this repo).
- The companion app (#75, `android/`, its own README): Kotlin, two Gradle modules. `core` is plain JVM with no Android
  import in it (names and rules mirrored from the server in `Names`, the collector, the batch edits, the upload client
  `DropClient` and its orchestration, and `Msp`/`Blackbox`: the laptop's `bf-blackbox.py` ported with its vectors,
  tested against the stand-in controller `FakeFc`); `app` is the Android shell (card access through the storage access framework,
  WorkManager jobs, one Compose screen). Rules to keep: copying from the card only reads it, and the one change the app makes to it is deleting, on the
  pilot's press and yes (the clips the question named) or by itself at the end of a collect that copied new clips
  from that same card, all that was new on it, with that switched on (`Settings.autoFree`), the clips that went up in a batch the server reported done (name, size, time and
  the `Fingerprint` kept at the collect, checked against the card before each delete) and that no batch still on its
  way holds (`Collector.plan`'s `done`, `free`); a batch's copy on the phone goes
  when the server reports the batch done, never when the upload ends; nothing about an upload is remembered on the
  phone (the client asks the server where each file ends); before a batch's first byte the server hears what it is
  called and what it holds (`Uploader.handIn`: the sidecar, then a `declare` per file; #112, the inbox's uploading
  row has its total and its event from them), nothing of a batch that is not what was collected, and the sidecar
  again last, which is the one that counts; a batch is closed (`Batch.closed`, stored before the
  commit is asked for, never lifted) only once every file it holds is up, a collect never joins a closed batch, and
  a file is put in its batch (renamed into the folder, added to the list) in one `store.update`; the quad's flash is erased only on the pilot's press, or by
  itself right after a collect's own save when the pilot switched that on (`Settings.autoErase`), and only after its
  log was saved and verified: by the connection that saved it, or, once the screen was left and
  that line let go, by a new one to the same quad (its USB serial number) whose flash still holds that very log
  (`Blackbox.holds`: the size, the first and last piece; `Blackbox.erase` refuses otherwise; a collect erases
  only by that switch); the upload by itself (`Auto`, `AutoUploadWorker`, WorkManager's unmetered constraint) retries in silence
  what a later try can mend and tells the pilot, once, what only they can, and it is the same upload the button
  runs, in the foreground like it while the screen is or was there (`inForeground` asks at the run's start or when
  the screen comes, `Session.watched`: an ordinary job is paused when the phone dozes, two minutes after the screen
  goes off, and one that asks with the screen away is refused and then no longer stopped by WorkManager, which
  lists it as in the foreground before it asks; with the screen away it asks only where the phone lets the app run
  in the background, `Graph.background`, the pilot's answer to the phone's own question, which the app never
  changes, and an upload by itself refused then sends nothing in that run and is tried again without asking,
  `Session.refused`, so that it stays a job the phone stops when the Wi-Fi goes, and kept in the state,
  `State.foregroundRefused`, until the screen was there, since a later try can be started in a new process, which
  the phone refuses like the last (with the screen there by the time of the phone's answer nothing is kept, and the
  job asks once more before it sends); refused is also a job that asked
  and is not in the foreground when the phone is looked at, `Graph.foreground`, since WorkManager keeps the phone's
  no to `Service.startForeground` to itself, and one the phone stopped with -128, the day's `dataSync` time over by
  its count, which Android 15 to 17 gets wrong after an ask with the app in front: PR 148 has the trace; the jobs
  stay `dataSync` all the same, Rudi, 2026-12-26: `specialUse` has no time limit, and Google Play asks for a reason
  before it takes an app with it; each job runs one run at a time, `turns` in `Workers.kt`, since WorkManager starts
  the next try of a job it stopped before the stopped one has come to its end, and the next has to find what that
  one kept (a try that waits says so in the log); a job also looks every two seconds whether the phone holds the app's process for
  anything, `Graph.held`, since WorkManager 2.12.0, in an app the phone starts for a job after a swipe ended the
  last one, takes the swipe for a force stop, schedules its jobs again and ends up giving back the phone's job
  while the work runs on, and the phone freezes such an app ten seconds later: an upload by itself seen so sends
  nothing more and puts a new job in its place, `Runner.auto(anew = true)`, once since the app started,
  `Session.anew`, and is tried again later after that; the collect and the button's upload only say it to the
  activity log); a stop lets go of the piece on its way at once (`DropClient.call`'s
  `stop`, by giving the request up: the client speaks HTTP/1.1, where that closes the connection); a change to the drop's protocol changes `DropClient` and
  `tests/drop_client.py` in the same PR, and `DropContractTest` (the Kotlin client against an `acroscope serve` child
  from this checkout, `ACROSCOPE_PYTHON` naming the Python) is what says they still agree; the activity log
  (`ActivityLog`, #97: what the app did, which the pilot shares as text) never holds the device's token or a pairing
  code, of an address only a host name, of a file its name and size, and of a batch its id, never its place, tags or
  note: every line goes through `Scrub`, and whatever part of the app acts says so there, the jobs too
  (`ActivityLogTest`, `SessionLogTest`, `ScreenTest`'s share test). Building on joan:
  `android/scripts/setup.sh` once (JDK 21 in `~/.jdks`, the SDK in `~/Android/Sdk`, no root), then
  `JAVA_HOME=~/.jdks/temurin-21 ANDROID_HOME=~/Android/Sdk ./gradlew --no-daemon :core:test :app:testDebugUnitTest
  :app:assembleDebug` in `android/`. **Memory:** joan has 8 GB shared with other sessions; a run with daemons
  left up and no limits froze the machine on 2026-11-23, so always `--no-daemon`, never beside the Python suite, and
  `./gradlew --stop` if a daemon was used. No emulator here (no KVM): the screen is tested under Robolectric with
  stand-ins (`ScreenTest`; a dialog window holding a text field never comes to rest there, so text fields live in
  the screen itself), and what only a phone can say (the card in a reader, a real flight controller on `UsbSerial`, the jobs surviving
  the app being left)
  is said in the PR and checked on Rudi's Pixel. The debug keystore in `android/` is committed on purpose (debug
  builds from any machine update each other); a release key is never in the repo. The release build
  (`org.acroscope.companion`, #95) comes out of Gradle unsigned and stays so: the release build type gets no signing
  config (the build stops on one), `android/scripts/sign-apk.sh` signs with the key the environment hands it and with
  nothing else, and `check-apk.sh` says whether what came out is the release app under the certificate named. The key
  is a secret of the Actions environment `release` (main only), handed to one job, `sign` in `release.yml`: that job
  builds nothing, may only read, runs main's own scripts and GitHub's own actions at commits; `tests/test_version.py`
  (`SigningKeyTest`) holds that job, the job that builds the APK, the trigger and the two scripts beside the key
  (`sign-apk.sh`, `tools.sh`, by their SHA-256) word for word, so a change there changes the test in the same PR, and
  is read as what runs with the key. Never read, ask for or look for the
  key: `android/scripts/test-signing.sh` rehearses the path with a throwaway key, as every pull request's run does.
  `versionCode` rises with every PR that changes the app (`.github/scripts/app-version.sh` fails a run whose app
  changed since the last release under the old number).
- OSD reader (`acroscope/sources/osd.py`): every layout is a profile derived from Betaflight's own (#10,
  `sources/osdprofile.py` over `sources/betaflight.py`: the dump's `osd_*_pos`/`osd_tim1`/`osd_tim2`, the `.mcm`
  font rendered into digit templates, the DVR's grid at x 3, y -4, 24 x 36 px; STATS rows found by their labels). The
  six layouts Rudi has
  flown ship in `acroscope/sources/osd-profiles.json` (names kept: `air65f`, `air65f-b`, `otto`, `otto-bold`,
  `otto-bold-swap`, `otto-bold-v3`); a pilot's own are in the database (settings row `osd`, `osd.PROFILE_SOURCE` set
  by `cli.main` like the tricks layer); `osd.layouts()` is both, a tie keeps the shipped one. The hand-measured
  `LAYOUTS`, the learned templates and `osd-learn` are gone (2026-10-23, #64; the labels file is in the history).
  After an OSD change: a new dump and a profile on the config page's osd tab (fit the grid on a frame), not a
  survey. The Configurator's fonts are GPL-3.0: fetched by name (`betaflight.FONT_COMMIT`) into
  `~/.cache/acroscope-fonts` (`ACROSCOPE_FONTS` for a folder of them, offline), never committed; unit tests draw a
  synthetic font (`tests/osd_synthetic.py`), the OSD test servers get an empty `ACROSCOPE_FONTS`. Read cells from
  ASCII dumps, never from sheet thumbnails: a frame "at t" through the `fps` filter is about half a second after an
  `-ss` seek to t. The aligner (`match/`: pairing, planner, automatch): length and
  total alignment, then the boot's uptime (offset can only go down along a boot; a line video = a·uptime + b per
  boot, the two clocks differ by ~0.3 %), then arms with no run derived along the line. `OSD_LAG` = 0.25 s,
  `TENTHS_LAG` = 0.32 s for a timer with tenths. Which arm is which being settled, the arms of a boot take their starts
  from its line when that can be trusted (`pairing.boot_lines`, `on_line`, #171).
  The arms a run may be come from `pairing.flown_arms`, each with the boot's armed time before it: every decoded
  arm counts in that total, as it does in the OSD's, also one whose motors never spun (#111). Only
  `motors_spun` False keeps an arm from a run: None (a log with no motor data) counts as flown, as in the player.
  A boot there is an uptime run, so two power cycles can read as one (#125).
- Trick detection (`acroscope/tricks/`, #22): an engine (`segments.py` cuts an arm into windows, `features.py` measures
  them in `metrics.summary`'s vocabulary, `expr.py` is the condition language, never `eval`) plus the shipped
  `tricks.toml`, one entry per trick with `[params]` for the numbers; `library.py` loads and refuses a bad file at
  load. `events` is `tricks.detect`. A trick change: edit the TOML, `acroscope tricks explain <bbl>:<arm>` to see
  every window's verdict, add an `examples` entry for the real moment, `acroscope tricks check` (proxied: the
  server's logs). The pre-#22 detectors were ported window for window: on 234 real arms (eleven logs, 2026-10-07 to
  10-16) every event's tag, title, why, start and end were identical except the dives' tilt range (every frame now,
  not 40 samples) and the powerloops' inverted throttle (IMU tilt > 135, not integrated pitch, which for a loop
  entered from a dive measured the climb). The suggestions cache (`analyse/events.arm_events`) is keyed by the shipped
  file's mtime and the pilot's layer. The recall work (#31, #29, #20): `acroscope
  tricks eval <session>` scores the tricks against Rudi's tagged moments; on the eight tagged sessions of October
  2026 it went from 3 of 28 (10-14 alone) to orbits 24/25, split-S 6/6, rolls 11/13 (the two left are crashes),
  loops 3/3, barrel roll 1/1, dives 4/7; the 51 "dives" at an arm's first frame (the quad armed on the ground) and
  the crash tumbles are gone. The tuning loop: `eval` names the misses with arm and time, `explain` shows the
  window and the condition that failed, a param or a condition changes, the moment becomes an `examples` entry,
  `check` keeps it. The pilot's layer sits over the shipped file: skill presets, own
  params, per-craft sections by the header's `Craft name` (`Library.for_craft`). It lives in the database
  (`settings` row `tricks`, one JSON document shaped like the TOML tables; `tricks.LAYER_SOURCE` is how the server
  and the local CLI hand it to the library, so the package never opens a database on its own and tests set it
  explicitly): what `acroscope tricks set | unset | on | off | skill` and the player's configuration page (#45)
  write, checked by `tricks.check_layer` before it is stored. A tricks file is the exchange format, not storage
  (Rudi, 2026-10-17): `tricks export | import` and the page's share row, `toml_out.py` writes it. `GET /api/tricks` is `tricks.describe()`. The player's `/config` page
  (`acroscope/static/config.html`, one file like the player, six tabs; the tricks layer is the detection tab) edits that layer whole through
  `POST /api/tricks/layer`; its tests (`tests/test_config_page.py`, Playwright like the player's) check each knob
  against what the server then holds.
- Sessions (#127): a session says a place, tags and the note; its name no longer has to. `sessions.place` and
  `sessions.tags` are columns, the `places` table holds the pilot's places with a colour and an order
  (`store/db.py`: `describe`, `places`, `set_place`, `rename_place`, `delete_place`). The key is every table's key
  and the folder's name, its date the first ten characters: `<date>[-name]` for a session a name made, `<date>-<id>`
  (`db.session_key`, `db.id_keyed`: `s` and ten hex digits of the day and the place) for one a batch that says its
  `place` made. `Db.arrival` says which session a batch joins and `Db.arrive` what the session takes from it (the
  place only when it has none, the tags added, the note added once); `docs/ingest.md` has the rule. A session at
  another place is never joined, whatever its key (`session_key`'s `nth`): a place corrected is no rule for the next
  batch (Rudi, 2026-12-25). A batch says its words once (`batches.said`), so the pilot's edits win; a later batch of
  the same device and day carries over only what changed since (`Db._arrive`, `db.renote`). The sidecar is
  the device's: nothing it says may raise there, and what could not be a label is left out. An id is never shown
  as a name (`placed`, `sessionSays`, `sessionFrom` in the player; `drop.labels` leaves ids out of `events`; a
  batch's record carries its session's `place` for whoever lists it). The app's side: the field is still called
  `event` in its state and it is the place; the sidecar says `place`, `tags`, `note` and `session` once more for a
  server from before; the tags and the note are the day's (`State.say`, `tagsOn`, `noteOn`), the place stays; a
  waiting batch takes what changed in them (`Batch.say`, `dayTags`, `dayNote`) and keeps what was put right in it;
  `Names.label`, `planned`, `idKeyed` and `renoted` mirror the server's rules. Rules to keep,
  each pinned in `tests/test_places.py`: a label (a place, a tag) is one line of 1 to 40 characters without a comma
  (`Db._label`; the CLI and the picker's tag field split on commas); `describe` checks everything before it writes
  and never makes a session (`edits.describe` is the form's one save: the note and the date with them, all or none);
  a place is defined by being used and removing one leaves its sessions the word, which saying it again does not
  define; a batch gives a session its place once, and one taken off after that stays off; a merge keeps the place of the session
  merged into and both lists of tags. `sessions.listing()` is the list with
  what the picker shows: `air` and `crafts` come from the logs already decoded (`blackbox.arm_facts`, the cache's
  `arms.json` read again only when it changes), so the list never decodes. `sessions.resolve_session` takes a key
  or a fragment of one first, then words that are in the key, the place or a tag of exactly one session. The picker
  is in the player (`static/index.html`: the header's `#session` button, `PK`, `pkRender`, the form's `pkSave`): the
  year strip, the month, the list, the chips; it asks for the list again each time it opens. The form sends only the fields that differ from what it was drawn
  with (`PK.base`), so what another tab stored meanwhile stays. The places list is on
  the configuration page's tags tab. `docs/picker.png` and `docs/picker-phone.png` are rendered on made-up sessions
  by the test browser, never from Rudi's own.
- Who the server answers (#10 step 3, `acroscope/server/guard.py`, `docs/access.md`): every request comes in through
  `Handler._door` (every `do_*` is that one function): an address that cannot be read is a 400 (`_misspelt`), then
  the drop (`_drop`, its own door), then `_kept_out`, then the routes in `_get`, `_post`, `_delete`. A route goes into one of those three, never in front of
  `_kept_out` and never into a `do_*` of its own. `_kept_out`, in this order: a body whose end cannot be told is a
  400 (chunked, a length that is no number, two lengths, a header line the parser gave up on, `headers.defects`:
  what a proxy and this server could read differently), and
  so is a body on a GET or a HEAD (no route reads one; an answer given without the token must leave nothing on a
  connection it keeps, or a proxy's next request on it, somebody else's, finishes what was left: such an answer
  reads the whole body or ends the connection, `_refuse`);
  a `Host` that is a name is a 403 on a server that listens on its own machine alone and has no token (DNS
  rebinding; `srv.local`, set by `serve` from the address it bound, so a handler on a test's own
  `ThreadingHTTPServer` has neither this rule nor the `open` note); a write another site's page sent is a 403,
  token or not (`guard.foreign`: `Sec-Fetch-Site` where the browser gives it, else `Origin` against `Host` and
  `X-Forwarded-Host`; neither header is no browser); `/login` is the page that asks; then the token
  (`guard.carries`: `Authorization: Bearer`, or the cookie, which holds `guard.cookie_for(token)` and never the
  token). Without the token only `/login`, the way there from `/` and `/config`, and `/drop/` answer anything.
  After the route, `_door` reads and throws away a body the route did not read (`_body` says when it did), or ends
  the connection: a route that reads a body another way than `_body` says so the same way (`_body_read`).
  `_door` and `_kept_out` decide by `parts` alone, which is what the tests read; `RoutesReadTest` pins that.
  Every page the server sends carries `Content-Security-Policy: frame-ancestors 'self'` (`OWN_FRAMES`: by content
  type in `_file`, and in `_ask`), so no other origin's page shows it in a frame; the share preview is the
  player's own frame, of its origin. A page sent another way than those two sends the header too (the test asks
  every route). `/login` is the address of the page that asks for the token and no login: no accounts, no names.
  Rules to keep, each pinned in `tests/test_guard.py` (the server) or `tests/test_guard_page.py` (a browser): the
  token is never printed, logged (`Handler.log_message` takes it out of a request line), said back or read from an
  address; every comparison with it goes through `guard._same`; the server takes it from its environment alone
  (`config.TOKEN`), the CLI from the environment or `~/.config/acroscope/token` (`config.SERVER_TOKEN`, sent
  unredirected by `Remote._open`); `serve` does not start with one under 16 characters, and starts with none while
  saying what that means when other machines reach it (the hosted stack runs that way until its token is set). The
  tests read the routes off the handler's source (what it compares `parts` with): a route written another way (a
  table, `self.path`) needs that reading taught, and `RoutesReadTest` says so. A test's raw request to a server
  child needs a `Host` that is an address or `localhost`. The suite runs with no `ACROSCOPE_TOKEN` in the
  environment: a test's server child inherits it and would ask its clients for it; joan's CLI has its token in the
  file.
- Sharing (#57, `acroscope/share/`): `acroscope share <session> <moment>` renders `shares/<token>/` (a cut of the
  clip without sound or metadata, `static/share.html` filled with the stick samples and the text) and records it in
  the `shares` table; `unshare` takes one down, `shares` lists them, `housekeeping` removes expired bundles and
  day-old previews and re-renders the page of every active share older than `share.html` (`share.refresh_pages`:
  a bundle is static, so this is how a viewer change reaches the links already out). The three commands are proxied (the clips are on the server); the share text is in
  `server.jobs.FREE_TEXT`. The player's panel (⤴ on a moment, `index.html`) and the configuration page's shares tab use
  the API: `POST /api/share/preview` renders into the cache's `share-preview/<id>/` (served back at
  `/share-preview/<id>/`, the viewer in an iframe), `POST /api/share` publishes (a preview whose facts match is
  moved, not cut again), `GET /api/shares`, `DELETE /api/share/<token>`; `share.resolve` is the one place the
  window, the text, the sticks and the poster are decided. The server never serves a published share: a static server
  does (`compose.yaml`'s `shares` service, `shares.Caddyfile`, `:8071`), or `ACROSCOPE_SHARE_PUSH`/`_REVOKE` push the
  bundle elsewhere. `ACROSCOPE_SHARE_URL` is the public base URL; it and the vhost in front of `:8071` are homelab
  settings (never in this repo). The bundle must name nothing (no session, clip, log, craft, date, moment id) and
  fetch nothing but its own files: `tests/test_share.py`, `tests/test_share_api.py` and `tests/test_share_page.py`
  pin that (the panel and the tab are in `test_player.py` and `test_config_page.py`); keep them when the viewer
  changes. Tokens are `[a-z0-9]{24}` and `share.token_ok` guards every path built from one; preview ids likewise
  (`preview_ok`).
- `flightModeFlags` in the log is Betaflight's box-switch mask, not the flight modes (arming is bit 0, which is why a
  decoder calls an acro arm "ANGLE"); bit 31 is the crash-flip (turtle) switch on Rudi's quads (`blackbox.CRASH_FLIP_BIT`,
  2026-10-18: fifty arms, all throttle 0 throughout). `segments.flying` keeps every scan off those frames.
- Trick work needs real logs on joan: `acroscope fetch-log <fragment> --to <dir>/blackbox` (runs here, no deploy), then
  `ACROSCOPE_DATA=<dir> ACROSCOPE_CACHE=<cache> ACROSCOPE_URL=` with the branch's
  checkout on `PYTHONPATH` (a script run by path imports the main checkout's package otherwise): `arms` decodes, then
  `events`, `tricks check`, `tricks explain` work offline. `sessions <s> --json` saved from the server gives the
  matches and moments to score against by hand; `tricks eval` itself needs the database, so it runs on the server.
- The flight-analysis session's brief in the Drive folder (`~/gdrive/fpv/CLAUDE.md`) carries the acroscope workflow
  that session follows: keep its acroscope bullet in step with CLI changes.
- Cache: `~/.cache/acroscope` on joan (frames and sheets fetched from the server, the real-data test leftovers);
  `/opt/acroscope/cache` on the LXC (decoded arms, frames, OSD readings, probes). Disposable.
- Hosted player: Komodo stack `acroscope` on the homelab's acroscope LXC, behind the homelab's SSO. Git-backed
  against this repo but **not auto-deployed**: after `git push`, Rudi redeploys (or the Komodo API; the call, the
  addresses and the health check are in the homelab repo, private, see below). A redeploy rebuilds the image; the
  proxied CLI commands run the deployed code, so a change there is only testable from joan after a redeploy (or
  against a local server with data pulled through `/video/...` and `/api/file`). Hosting docs: homelab repo
  `services/acroscope/README.md`; `~/repos/homelab` is a shared checkout usually on another branch, so read it with
  `git show origin/main:services/acroscope/README.md`; any change there follows homelab's own CLAUDE.md.
- A local server for trying things: `ACROSCOPE_DB=/tmp/x.db ACROSCOPE_URL= acroscope serve --port 8071`, then the CLI
  against it with `ACROSCOPE_URL=http://127.0.0.1:8071`. `serve` refuses to run with a server URL set, and listens
  on 127.0.0.1 unless `--host` says otherwise. A local
  server on joan has no clips unless you pull some (the `d4` recipe: `/video/<session>/<file>` for the clip,
  `/api/file?path=/cache/arms/<stem>/...` for the decoded arms, an empty file with the log's name in `blackbox/`).
- Versions and releases (#10 step 3, `docs/releases.md`): the version is one line in `acroscope/__init__.py`
  (`pyproject.toml` takes it from there; the release workflow reads it by the line's shape, so the shape stays:
  `tests/test_version.py`). Main carries `X.Y.Z.devN`, which releases nothing. A plain `X.Y.Z` merged to main, newer
  than every release, is released by `.github/workflows/release.yml` once `tests.yml` is green on that commit: the
  image smoke-tested, built for amd64 and arm64 and pushed to ghcr.io, then the tag and the GitHub release in one
  call, last (what decides is `.github/scripts/release-version.sh`, asked again before the push: a failed job can
  be run again days later). **Never set a plain version unasked: that merge publishes.** The companion
  app keeps its own number. A build's commit (`acroscope.COMMIT`): an image has the `COMMIT` file the Dockerfile's
  first stage wrote beside the package (the build argument `GIT_SHA`, else the context's `.git`, which is why
  `.dockerignore` must never name `.git`: the live stack builds from a clone with no arguments); a checkout reads
  its own `.git` at import (`acroscope.commit_of`). `acroscope --version`, `GET /api/version` and the configuration
  page's last line say both. CI (`tests.yml`, every PR and main): `.github/scripts/suite.py <part>`, three parts
  side by side, in a container of the image's base with the Dockerfile's packages, as a user that is not root (the
  runner's own ffmpeg is newer than the image's, and three ingest tests fail on 8.0), where a skipped test fails
  the run unless the script lists it (`MAY_SKIP`: the real-data pins, and a test that needs a user namespace; a
  test that skips for another reason gets its reason there, or the container what it needs); beside them
  `_image-smoke.yml`, which builds the image three ways (the first through
  `compose.yaml`, as the live stack does) and starts it from `compose.example.yaml` (the file for other people: it
  pulls the image, publishes the port on 127.0.0.1 and takes a token from `.env`; the workflow starts it without
  one and with one). joan has no Docker: a
  change to the Dockerfile or to either compose file is tested by that workflow, on the PR. The homelab's
  `compose.yaml` builds the repo and is the live stack's: it stays as it is.
- Backlog: GitHub issues on `szrudi/acroscope`. The flight-analysis session files them; this session implements.

## Conventions
- **This repo is public.** No internal addresses, hostnames, network layout or security posture in the code, the docs,
  commit messages, issues or PR text: that goes in the homelab repo (private), and this side links to it. Committed
  examples, tests and issue text use neutral session and place names (the synthetic `2026-10-04-motor-jitter-testing`
  kind), not the parks around Rudi's house; the real-data pins, which name their real session, are the one exception.
- **Docs**: `README.md` is the front page (what acroscope is, the day's path, how to run it, the map of `docs/`, the
  code layout) and stays short. The reference is `docs/`, a page per area: `drop`, `ingest`, `bin`, `data`, `access`, `player`
  (with the configuration page), `matching`, `osd-profiles`, `tricks`, `sharing`, `cli`, `api`, `releases`. A change
  in behaviour
  changes its page in the same PR. A page is headings, lists and tables: a new fact is a sentence, a bullet or a row
  of its own under the heading it belongs to (a new heading when there is none), never one more clause on a sentence
  that is there (the README was one 600-line wall of those by 2026-12-05). A new command is a row in `docs/cli.md`,
  a new route one in `docs/api.md`, a new setting one in `docs/data.md`; a new page goes into the README's map
  (`tests/test_docs.py` holds the links, the anchors, the tables and the map together).
- **Several sessions share this checkout** (on 2026-10-11 two dev sessions were editing it at once, one on #9 and
  one on #11). Never switch branches in `~/repos/acroscope` itself and never `git add -A`: do branch work in a
  worktree (`git worktree add <scratchpad>/wt-<name> <branch>`, remove it when pushed), stage explicit paths,
  and when `git status` shows files you did not touch, leave them alone; they are another session's.
- Features and anything Rudi should see before it goes live go on a branch (`feat/...`) with a **draft PR** (since
  2026-10-11; #12 was the first); small fixes and docs may go to main. Commit as you go with full messages (the
  trail of how a conclusion was reached is the record); don't squash. Rudi reviews and merges; never self-merge
  anything, here or in the homelab repo. Komodo can deploy the stack from a branch to try a PR.
- `.venv/bin/python -m unittest discover tests` before committing: the database, the API against a server child,
  ingest end to end on a synthetic batch, the aligner on made-up data, the player in a headless browser, and the real-data pins (10-07 schammer by
  hand in `video-blackbox-index.md`; the #4 truths on 10-10 001) through the server. A pin of new behaviour is red
  until the server runs it. Red/green: write the test first for store, API, aligner and player work.
  A branch that moves, renames or deletes a module runs its suite in a venv without the editable install
  (`.venv`'s finder serves a module the worktree lacks from the main checkout: an old import path still works
  there, against main's code).
  A change to Markdown alone (the README, `docs/`, this file) or to a comment does not need the suite (Rudi,
  2026-12-05): grep `tests/` for the file and run what reads it. For the README and `docs/` that is
  `.venv/bin/python -m unittest tests.test_docs` (every link names a file that is there, every `#fragment` a
  heading, every table row has its header's cells, the README names every page; a second, no server). Say in the PR
  that the suite was not run and why.
- Smoke checks with known answers through the server, seconds each: `tricks check` (the tricks file's examples, the
  10-07 pins among them); `sessions 2026-10-07` (20 arms, 16 matches with arm 16 matched by hand in 008, 29
  moments); `events 2026-10-07 011 --shipped` (motor 1 power loss at 1:23.4, hard landing at 1:24.4; without `--shipped` the pilot's layer decides); `automatch 2026-10-07 008`
  without `--write` (arms 14/15/17 at about +4.75/+20.25/+64.25); `metrics 2026-10-07 007 1:20 1:25 --loop` (-385 deg
  pitch); `automatch 2026-10-10 001` (15 arms, arm 1 at 7.8, arm 9 at 150.3, boot fit a = 0.9972; 8.0 and 0.9971 with the hand
  layouts).
- A change to matching (`match/`, `osd.video_arms`, `blackbox.boots`) is replayed on the recorded clips before its
  PR: `.venv/bin/python tests/match_replay.py run --against origin/main` (`docs/matching.md` has the tool). It runs the
  checkout's automatch on recorded input, so it needs no deploy. The tape is joan's `~/.cache/acroscope-replay`: it
  names real sessions, so a PR gets the counts and neutral names, never its lines. `record` after new flying days
  (it only reads: the sessions, `arms --json`, `osd --json`; a reading the server no longer has cached is made
  again there, in about half the clip's length; `--since <day>` for the recent days alone). The tape starts after the pixel reader and the decoder: for a change to those it
  is stale until the server runs the change (`record --fresh`).
- `transcode --replace` rewrites clips in the data dir (a second lossy generation); Rudi's call, never run it unasked.
  Clips before 2026-10-09 are still HEVC; proxies in the cache are fine.
- Pure-Python work that takes seconds (decoding, the OSD reader, detection over many arms) must run in a child
  process inside the server: a thread starves requests through the GIL. ffmpeg is a subprocess, a thread is fine.
- orangebox 0.5.0's wheel has a broken script entry point; pip exits 1 after installing. The Dockerfile tolerates it.
- ffmpeg filter graphs: `:` in drawtext text must be escaped; concat of several inputs needs `trim=end_frame=1` per input.
- Conventions the metrics ship (`metrics.CONVENTIONS`) are the single place for sign/scaling facts. Keep them true.
- The player and the configuration page are tested in a headless Chromium (`tests/test_player.py`,
  `tests/test_config_page.py`, Playwright): a server child on a scratch
  data dir, the page driven at a desktop size and at Rudi's phone's (412 x 927 CSS px, and on its side), the layout measured, the
  dialogs answered, touch gestures dispatched. One-time setup per machine, no root: `scripts/browser-setup.sh`
  (Playwright into `.venv` as the `e2e` extra, the browser into `~/.cache/ms-playwright`, the five libraries
  trixie lacks unpacked into `~/.cache/acroscope-browser`); without it the tests skip. A player change gets a test
  there, red first like the rest. For a look, `page.screenshot()` and Read the PNG. What it cannot stand in for:
  the installed app's own viewport on the phone (system bars, 100dvh) and how a gesture feels; say so in the
  commit, Rudi's phone is the last check. A layout check measures the element itself (its `scrollWidth` against
  its `clientWidth`, a chip's right edge against the screen): what spills out of a panel can be clipped above it,
  so `document.documentElement.scrollWidth` stays at the screen's width and says nothing.
- New tests are mutation-checked before they are called coverage, and the check stays small and fast (Rudi,
  2026-11-26: a 50-minute run is not okay). Mutate only the guards the change adds or moves, each mutation naming
  the test meant to catch it, and run only that test; only a survivor is re-run against the whole class. A later
  round mutates only what it changed. For the Playwright tests, run every mutation in one process: the
  class's `setUpClass` once (the server child, the browser, the synthetic data), then per mutation write the
  file, run its tests as a `unittest.suite.BaseTestSuite` (no class fixtures redone), and restore it in a
  `finally`. The server reads `static/*.html` from disk on every request, so a mutation of the page needs no
  restart; one of a Python module does. Run it in a detached worktree at the commit under test, so fixes go on
  beside it. On the Kotlin side the same, with Gradle's `--tests` filter and the memory rules above.

## Known gaps / ideas (also as issues)
- #3: read the flight counter (top right since 2026-10-10, Betaflight stats on) so every arm names itself.
- Cruise metrics for indoor sessions (throttle variance, tilt excursions, speed-up/over-correct cycles): Rudi's current
  stage is indoor cruising, not tricks.
- The kept stretches of a compressed clip are in the database (`videos.cuts`) but not used yet; they would carry a
  boot offset across cut static exactly. Legacy `cuts.json` sidecars next to older clips are not read.
- An MCP server over the same store and metrics, for agents other than Claude Code.
- The container runs as root (the dataset is root-owned); a non-root user is a to-do with the homelab side.
- The server's door is one shared token (`ACROSCOPE_TOKEN`, #10 step 3): no accounts, no limit on wrong tokens
  (hence its length), no button to sign out, no https of its own. A server that other machines reach without a
  token answers all of them, by its operator's choice, and warns; whether the hosted stack has one is a homelab
  setting (its README). Path checks remain the only authorisation among those who are let in.
