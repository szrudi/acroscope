![acroscope](acroscope/static/brand/banner.png)

# acroscope

FPV flights are recorded twice: the video feed on the goggles' card, and the sticks, motors and battery in the
quad's blackbox. The two never meet. acroscope brings them together, flight by flight, and keeps them where you can
find them, tag them and ask about them: what the motors did just before it fell, whether that line is getting
cleaner, or stats like how much you flew this month.

You fly; then with your phone you copy the clips off the goggles' card and the log off the quad, and upload them
when you like, e.g. on Wi-Fi at home. The server compresses and numbers the clips, repairs the ones the DVR did not
finish, puts the too-short ones in a bin for a week, and matches each clip to the flight in the log it shows, by
reading the OSD's timers off the picture. Then you look back:

- **[the player](docs/player.md)**: a clip with its log under it (sticks, throttle, tilt at the playhead), moments
  tagged with in and out points, the tricks and crashes the detector found offered as suggestions;
- **[the trick engine](docs/tricks.md)**: flips, rolls, powerloops, split-S, dives and orbits found in the log, each
  a rule you can tune, for all quads or for one;
- **an AI agent** (Claude Code, through the [CLI](docs/cli.md)): the same metrics, events and frames, to coach from;
- **[a share link](docs/sharing.md)**: one moment on a secret link, the sticks drawn over it.

One pilot, one server, one database: the player, the CLI, the phone and the API are doors to the same data.

![The player: a session's clips with their matched arms, the log under the video, the live readout, tags and moments](docs/player.png)
*The player on the 2026-10-09 attic session, at the start of the moment "First flight up to the attic" (clip 018,
0:21, the milestone tag picked): the clips with the arms automatch placed in them, the log strip under the video (arm
63 at the cursor), the readout at the current frame, the tag bar, and the three milestone moments with their
numbers.*

## From the field to the server

A flying day comes in as a batch: from the phone, through the drop, into `inbox/`. Ingest files it, and the bin
holds what was deleted or set aside on the way.

1. **[The companion app](android/README.md)** (Android) collects the DVR clips from the goggles' card and the
   blackbox log (off the quad over USB, or a saved file) out in the field, keeps them on the phone, and hands them
   in at home.
2. **[The drop](docs/drop.md)** is the door it hands them in through: a paired device uploads a batch file by file,
   each resumable, and commits it, so the batch reaches the inbox whole.
3. **[Ingest](docs/ingest.md)** is the server's part, one batch at a time: the logs attached and decoded, the clips
   numbered and compressed with the no-signal stretches cut, an unfinished recording rebuilt, a mis-stamped clock
   re-timed, each clip matched to its arms.
4. **[The Bin](docs/bin.md)** is every clip in `trash/`: deleted, too short to keep, or unreadable. A deleted or a
   too-short one waits there 7 days, to be played or brought back; an unreadable one is kept 90. A session deleted
   whole waits there too, and comes back with its logs, matches and moments.

## Run it

With Docker and its compose plugin, in a folder of its own:

```
mkdir acroscope && cd acroscope
curl -fsSL https://raw.githubusercontent.com/szrudi/acroscope/main/compose.example.yaml -o compose.yaml
docker compose up -d
```

The player is then on `http://127.0.0.1:8070/`, in Chrome, and no other machine reaches it. Updates, settings and
opening it to a phone: [Running a released version](docs/releases.md#running-a-released-version).

**The first clips go in by hand**, as a folder in `data/inbox/`, `.done` last:

```
sudo mkdir -p data/inbox/first-day
sudo cp /path/to/the/card/VID*.mov /path/to/the/log.bbl data/inbox/first-day/
echo '{"date": "2026-10-04", "place": "park"}' | sudo tee data/inbox/first-day/import.json
sudo touch data/inbox/first-day/.done
```

- **`sudo`** because the container made `data/`, as root. Docker Desktop needs none.
- **`import.json`** says the day flown and the place. Without it the clips get the day of the folder itself, in a
  session named `<date>-unsorted`.
- **The inbox tab** shows the batch within half a minute, and the session follows clip by clip.
- **More about it**, and what to do when a batch fails: [By hand](docs/ingest.md#by-hand).

### From a checkout

```
git clone https://github.com/szrudi/acroscope.git && cd acroscope
python3 -m venv .venv
.venv/bin/pip install orangebox        # ends with an error, installed anyway (see below)
.venv/bin/pip install -e .
ACROSCOPE_DATA=/path/to/data .venv/bin/acroscope serve
```

It needs Python 3.11 or newer, and ffmpeg and ffprobe on the PATH. The player is then on `http://127.0.0.1:8070/`,
in Chrome.

- **The data dir** holds the clips, the logs and what arrives; the database and the cache have places of their own.
  [Data layout](docs/data.md) has the folders and every setting.
- **A day gets in** as a folder in the data dir's `inbox/`: what is in one is in [Ingest](docs/ingest.md#a-batch).
- **The OSD** is how a clip finds its flight by itself. The layouts flown on Rudi's quads ship; another OSD needs a
  profile, made from a Betaflight dump and a font: [OSD profiles](docs/osd-profiles.md). A match can always be
  [made by hand](docs/matching.md#by-hand).
- **The CLI** on the server's machine opens the database itself. On another machine, `ACROSCOPE_URL=http://<server>:8070`
  makes it a client of the server: `acroscope sessions`, `acroscope events 10-07 007` (sessions and clips accept
  unique fragments).
- **`serve` listens on its own machine alone**, and asks for nothing there.
- **For other machines** (a phone, a CLI elsewhere), give the server a token and open it. Make one with
  `openssl rand -hex 32` and keep it, then start the server with it on one line:
  `ACROSCOPE_TOKEN=<the token> acroscope serve --host 0.0.0.0`. The browser asks for the token once, the CLI
  sends it, a paired phone needs none: [Who the server answers](docs/access.md).
- **The token is one, shared by everybody who uses the server.** There are no accounts and nobody logs in.
- **Opened without a token** it answers whoever reaches it, and says so at its start.
- **`pip install orangebox` ends with an error** from orangebox 0.5.0's wheel ("Invalid script entry point:
  bb2csv"). The package is installed anyway, which is why it goes first: `pip install -e .` alone stops at that
  error on a new venv, before acroscope is installed. The Dockerfile does the same and checks the import.

## Documentation

| Page | What is in it |
|---|---|
| [The companion app](android/README.md) | The Android app: what it does on the card and the quad, installing it, its build. |
| [The drop](docs/drop.md) | Pairing a device, the upload protocol, what a device may do and hears, a host of its own behind a reverse proxy. |
| [Ingest](docs/ingest.md) | What happens to a batch, step by step: short, unfinished and unreadable clips, compression, a wrong clock, failures and retries, the batch's record. |
| [The Bin](docs/bin.md) | What is in the trash and for how long, and how a clip comes back. |
| [Data layout](docs/data.md) | The data dir, the database, the cache, a CLI on another machine, the settings. |
| [Who the server answers](docs/access.md) | Where it listens, the token, in a browser and from the CLI, another site's page, a reverse proxy in front. |
| [The player and the configuration page](docs/player.md) | The screen, the keys, the tabs; the configuration page's six tabs. |
| [Matching clips to arms](docs/matching.md) | Automatch from the OSD's timers, what bounds it, matching by hand, replaying a change on recorded clips. |
| [OSD profiles](docs/osd-profiles.md) | A layout from a Betaflight dump, a font and a grid. |
| [Tricks](docs/tricks.md) | The trick engine, the tricks file, your own layer over it, the commands to tune with. |
| [Sharing a trick](docs/sharing.md) | A moment on a secret link: the bundle, the panel, where it is served, how private it is. |
| [CLI](docs/cli.md) | Every command, and the units and conventions of the log. |
| [API](docs/api.md) | Every route. |
| [Versions and releases](docs/releases.md) | What the numbers mean, which build is running, running a released image, the companion app's APK and whose key signed it, how a release is made. |

## Code layout

The package follows the workflow: a package per phase, over the two layers every phase uses, under the two surfaces.

```
acroscope/
  config.py  where the data, the database and the cache are (the environment)
  sources/   the raw inputs, read: blackbox (decoded into the cache), video (probes, frames,
             proxies), osd (the timers read off the picture, and the arm runs they make),
             osdprofile and betaflight (a profile from a dump and a font)
  store/     the data layer: db (the SQLite database), remote (the same methods over the API),
             sessions (store(), the resolvers, the folder scan), edits (rename, re-date, move,
             merge, delete), upkeep (trash, backups)
  ingest/    1. a batch from inbox/ to numbered clips and attached logs: intake (the inbox's
             rules), encode (the static cut), clock (re-timing), recut; drop (a device's batch
             staged and handed to the inbox); trash (the Bin: what is in trash/, and bringing a
             clip back); repair (an unfinished recording rebuilt); prepare (a staged log decoded
             before its batch's commit)
  match/     2. which arm is in which clip: pairing, planner (the session in one alignment),
             automatch, manual
  analyse/   3. what happened in an arm: metrics, lanes (the player's strip and sticks), events;
             tricks/ beside it is the trick engine
  review/    4. moments, tags, notes
  share/     5. a moment on a secret link
  cli/       the agent's surface: a module of commands per phase
  server/    the player's and a remote CLI's surface: the HTTP handler, jobs (child processes,
             the background), and drop (the paired devices' door)
  static/    the player, the configuration page, the share viewer
android/     the companion app (Kotlin; its own build, nothing of it in the Python package or
             the server's image)
```

A module imports from its own layer or an earlier one, never a later one; `tests/test_layers.py` pins it.

## Tests

`.venv/bin/python -m unittest discover tests`: the database, the API against a server child, ingest on a synthetic
batch, the drop as a device uses it, the aligner, the real-data pins through a server when one is configured.

The player's end-to-end tests run in a headless Chromium and skip until `scripts/browser-setup.sh` has run once
(Playwright as the `e2e` extra, the browser and the libraries it needs under `~/.cache`, no root).

Every pull request runs the suite on GitHub, with the browser, and builds and starts the image
([The workflows](docs/releases.md#the-workflows)).

## Deployment

The homelab runs it as the Komodo stack `acroscope` (one container from `Dockerfile` + `compose.yaml`: `acroscope
serve` over the LXC's bind mount of the `Data/fpv` dataset, szrudi/homelab#102), behind the homelab's SSO.

- **The database** is live on the host in `/opt/acroscope/state`; a nightly copy lands in the data dir's `state/`,
  so clips and index restore from one snapshot.
- **A second container** (`shares`) serves the data dir's `shares/` read-only on `:8071` for the public share links
  (see [Sharing a trick](docs/sharing.md#where-a-share-is-served)); its public name, like every address, is in the
  homelab repo.
- **Hosting notes** (addresses, redeploy, who can reach the port) live there, `services/acroscope/README.md`.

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
