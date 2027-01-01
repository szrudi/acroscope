# Versions and releases

acroscope has one version number. A release is that number as a git tag, an image on GitHub's container registry and
a GitHub release, made by a workflow when the version on main becomes a plain `X.Y.Z`.

## The numbers

| Version | What it is |
|---|---|
| `X.Y.Z` | A release. On main it is released once, when the tests of its commit have passed. |
| `X.Y.Z.devN` | `X.Y.Z` in the making: what main carries between releases. Nothing is released. |

- **`X`** stays 0 until acroscope calls itself stable.
- **`Y`** counts the releases that add something, or that need something done by whoever runs them (a setting, the
  data dir, a newer companion app). What has to be done is at the top of that release's notes.
- **`Z`** counts the releases that only fix.
- **The version is written once**, in `acroscope/__init__.py` (`__version__`). `pyproject.toml` and the release
  workflow read it from there.
- **The companion app** has a version number of its own (see [its README](../android/README.md)). A release of
  acroscope does not change it.
- **The formats** have theirs too, and those are not this one: the tricks file's `version`, the OSD profiles'.

## Which build is running

A build knows its version, and the commit it was made from when something told it.

| Where | What it says |
|---|---|
| `acroscope --version` | `acroscope 0.1.0, commit 1a2b3c4 (data …, cache …, store …)`. Without a commit: `acroscope 0.1.0 (data …)`. |
| `GET /api/version` | `{"version": "0.1.0", "commit": "<the whole hash>"}`. `commit` is `null` without one. An open server adds `"open": true` ([Who the server answers](access.md#where-it-listens)). A server with `ACROSCOPE_LABEL` set adds `"label": "<that word>"`. |
| The configuration page | A line under every tab: `acroscope 0.1.0 · 1a2b3c4`, the whole hash on hover. |

- **`acroscope --version` on another machine** is that machine's CLI. The server's own build is what its
  configuration page and `GET /api/version` say.
- **Between releases** the version alone does not tell two builds apart: the commit does.

Where the commit comes from:

| How acroscope runs | Its commit |
|---|---|
| A released image | The commit the release was built from. |
| An image built from a clone (`docker compose build`, `docker build .`) | The clone's `HEAD`, read off its `.git` while building. No git is needed. |
| An image built with `--build-arg GIT_SHA=<hash>` | That hash. It wins over the clone's. |
| An image built from the files alone (an unpacked archive), or from a git worktree | None. |
| A checkout (`pip install -e .`) | The checkout's `HEAD`, read when the process starts. A server keeps saying the commit it started on. |

## Running a released version

The releases are on the repository's [releases page](https://github.com/szrudi/acroscope/releases). Each has an
image for amd64 and arm64. While that page is empty there is no image to pull, and acroscope runs from a checkout
([Run it](../README.md#run-it)).

| Image | What it is |
|---|---|
| `ghcr.io/szrudi/acroscope:<X.Y.Z>` | That release, for good. |
| `ghcr.io/szrudi/acroscope:latest` | The newest release. |

With Docker and its compose plugin:

1. Save [`compose.example.yaml`](../compose.example.yaml) as `compose.yaml` in a folder of its own.
2. `docker compose up -d` in that folder.
3. Open `http://127.0.0.1:8070/` in Chrome.

- **The three folders** `data/`, `state/` and `cache/` are made beside the file. [Data layout](data.md) says what
  is in each.
- **Back up `data/`.** A nightly copy of the database (`state/`) goes into it.
- **A newer release**: `docker compose pull`, then `docker compose up -d`.
- **To stay on one release**, name it in the file's `image:` line instead of `latest`.
- **The settings** go into the file's `environment:` ([Settings](data.md#settings)).
- **A day gets in** as a folder in `data/inbox/` ([Ingest](ingest.md#a-batch)).
- **From the phone**, through [the drop](drop.md), it gets in once the phone reaches the server: not with the
  port as the example file publishes it (see below).
- **The server warns in its log** (`docker compose logs`) while it has no token: in a container it cannot see that
  the port is kept to this machine.
- **The CLI** is in the image: `docker compose exec acroscope acroscope sessions`.

### Who reaches it

[Who the server answers](access.md) has the rules. With the example file:

- **The port is published on the machine's own address** (`127.0.0.1:8070:8070`), where no other machine reaches
  it.
- **Docker Engine before 28.0.0** let machines on the same network segment reach a port published that way.
- **Every program on that machine reaches it**, and without a token it answers them all. That includes a page from
  anywhere that has its own name point at the machine ([Under a name](access.md#under-a-name)): a token keeps it
  out.
- **A phone does not reach it**, so the companion app cannot upload until the port is opened or a reverse proxy
  stands in front.

To open it to the other machines of a network:

1. Make a token: `openssl rand -hex 32`.
2. Put it in a file named `.env` beside `compose.yaml`, as one line: `ACROSCOPE_TOKEN=<the token>`.
3. Change the `ports:` line to `"8070:8070"`.
4. `docker compose up -d`. The warning is gone from the log.
5. Open `http://<this machine>:8070/` on the phone or the other computer, and give the token once.
6. Pair the phone's companion app on the configuration page's devices tab ([Pairing](drop.md#pairing)). The app
   needs no token of the server's.

- **A CLI on another machine** sends the token too: [From the CLI](access.md#from-the-cli).
- **`8070:8070` without a token** opens everything to every machine that can reach this one.
- **Behind a reverse proxy that asks for a login**, the companion app needs a way past that login for `/drop/`
  alone: [Behind a reverse proxy](drop.md#behind-a-reverse-proxy).

## A build of a branch beside a release

A host that runs a released version can run a second acroscope beside it, built from a branch: a pull request
tried on real clips before it is merged, on data of its own. [`compose.yaml`](../compose.yaml) is the file for
that build. Every name, port and folder of the host's in it is a variable.

| Variable | Unset | What it is |
|---|---|---|
| `ACROSCOPE_IMAGE` | `acroscope:local` | The name the build is kept under. |
| `ACROSCOPE_CONTAINER` | `acroscope` | The server's container. The shares container is `<this>-shares`. |
| `ACROSCOPE_HOST_PORT` | `8070` | The host's port for the player and the API. |
| `ACROSCOPE_HOST_SHARES_PORT` | `8071` | The host's port for the shares. |
| `ACROSCOPE_HOST_DATA` | `/data` | The data dir, on the host. |
| `ACROSCOPE_HOST_CACHE` | `/opt/acroscope/cache` | The cache, on the host. |
| `ACROSCOPE_HOST_STATE` | `/opt/acroscope/state` | The folder of the database, on the host. |
| `ACROSCOPE_CPUS` | no limit | The cores the server's container may use: `1`, `1.5`. |
| `ACROSCOPE_MEMORY` | no limit | The memory it may use, swap included: `1g`, `1536m`. |

- **Unset, they give the one instance of a host**: what the file had before it had variables.
- **They are compose's**, read when the stack starts, and not [settings](data.md#settings) of the server. In the
  container the three folders stay `/data`, `/cache` and `/state`.
- **Where a stack manager deploys the file**, they go into the stack's environment. By hand, into a `.env` beside
  it.

The second instance, in a clone of the branch:

1. Make three folders for it, and put a copy of a few sessions into the first (see below).
2. Write a `.env` beside `compose.yaml` that sets **every** variable of the table to a value of its own, and the
   two addresses when it has them:
   ```
   ACROSCOPE_IMAGE=acroscope:branch
   ACROSCOPE_CONTAINER=acroscope-branch
   ACROSCOPE_HOST_PORT=8170
   ACROSCOPE_HOST_SHARES_PORT=8171
   ACROSCOPE_HOST_DATA=/srv/acroscope-branch/data
   ACROSCOPE_HOST_CACHE=/srv/acroscope-branch/cache
   ACROSCOPE_HOST_STATE=/srv/acroscope-branch/state
   ACROSCOPE_CPUS=1
   ACROSCOPE_MEMORY=1536m
   ACROSCOPE_SHARE_URL=https://shares-branch.example.org
   ACROSCOPE_DROP_URL=https://drop-branch.example.org
   ACROSCOPE_LABEL=branch
   ```
3. `docker compose -p acroscope-branch config`, and read it: no container name, port or folder in it is the first
   instance's.
4. `docker compose -p acroscope-branch up -d --build`.
5. `http://<the host>:8170/api/version` says the branch's commit.

What keeps the two apart:

- **One variable left out is the first instance's.** A second server on the first one's database folder writes
  into that database. Nothing in acroscope notices: SQLite lets two servers in.
- **The project name is its own too** (`-p`, or the stack's name in a stack manager). Under the first one's,
  compose takes the first instance's containers for this stack's and replaces them.
- **The image's name is its own.** Kept under the first one's, the branch's build is what the first instance
  starts from next time.
- **Where a stack manager can run a command before a deploy**, have it refuse the deploy unless what
  `docker compose config` prints is the second instance's stack, whole: keep that output as it should be and
  compare the two, each service's `environment` apart. The file comes from the branch, and a branch can change
  it. A check that only looks for its own folders, names and ports lets through the key nobody thought of: a
  second tag under `build:` that is the first instance's image, or the Docker socket handed to the container.
- **A clone made with a token holds the token**, in its `.git/config`, and `.git` is in the build's context
  (the build reads the commit off it). A branch's `Dockerfile` can copy it out. This repository is public: give
  the second instance's stack no account to clone with.
- **A branch's code can write in the second instance's folders**, so it can put a link where `shares/` is in
  its data dir. Docker follows a link at a mount's source, and the shares container then serves what the link
  points to on the host, from its next start. That is a reason to run only branches you would run by hand.
- **`ACROSCOPE_LABEL`** puts a word beside the name in the header of the second instance's pages, and first in
  the tab's title, so that the two are told apart at a glance. The first instance, without one, looks as it did.
- **The limits** leave the first instance its cores and its memory while the second one encodes a batch.
- **The first instance's port** is as open to the second one's container as to any machine of the network. A
  token on the first ([Who the server answers](access.md)) keeps a branch's code out of it.
- **The root disk is shared** when both are on one host: the images, the build cache and the containers' logs.
  `docker builder prune` after a while.

Its data is a copy, never the first instance's folders:

- **Not the same folders, and not read-only either.** The server writes into its data dir: what arrives, the
  originals, the shares, the nightly copy of the database. On one it cannot write it starts, and each of those
  fails. A read-only mount also shows the branch's code the first instance's share bundles and the nightly copies
  of its database.
- **A few sessions are enough**: their folders under `videos/` and `originals/`, and their logs in `blackbox/`
  ([Data layout](data.md)).
- **The database is copied with SQLite**, not with `cp`: `sqlite3 <the database> ".backup <the copy>"`, or the
  newest nightly copy in the data dir's `state/`. The newest writes of a running server are in the `-wal` file
  beside its database.
- **The copy carries the first instance's secrets.** `devices` holds the hash of every paired phone's token, and
  a phone paired with the first would be let in by the second. `shares` holds the tokens the public links are
  made of. Empty both in the copy, and `batches`, `batch_clips`, `fingerprints` and `bin` with them: they are
  about files the copy does not have. Then `VACUUM`, so that the deleted rows leave the file.
- **The sessions left out** go from `sessions` and from every table with a `session` column. A session whose
  folder is missing is otherwise listed with its clips gone.

The phone:

- **A phone pairs with one server.** The companion app's debug build installs beside a release build
  ([its README](../android/README.md)), so one of them can be paired with each instance.
- **`ACROSCOPE_DROP_URL` and `ACROSCOPE_SHARE_URL`** name the second instance's own addresses. With the first
  one's, its pairing codes send the phone to the first instance and its share links point at bundles that are not
  there.
- **Do not free the card on the second instance's word.** The app deletes from the card what its server says it
  has, and the second instance's data is a copy that is made again.

## Making a release

1. A pull request sets `__version__` in `acroscope/__init__.py` to the new `X.Y.Z`. That one line is enough.
2. To start the release's notes by hand, the same pull request adds `.github/release-notes/v<X.Y.Z>.md`.
3. The pull request is merged.
4. The tests run on main. When they have passed, the release workflow does the rest.

What the release workflow does, in this order:

1. It reads the version of the commit the tests ran on. A version that is no plain `X.Y.Z`, that has its tag
   already, or that is older than the newest release ends the run: nothing to release.
2. It builds the image and runs it (the smoke test, the same one every pull request passes).
3. It asks once more whether the version is still to be released, then builds the image for amd64 and arm64 and
   pushes it as `<X.Y.Z>` and `latest`.
4. It makes the GitHub release, and with it the tag `v<X.Y.Z>` on that commit. The notes are GitHub's generated
   ones (the pull requests merged since the release before), under the hand-written start when there is one.

- **Merging anything else releases nothing**: a commit whose version is in the making, or already out, ends at
  step 1.
- **`latest` never goes back**: a version older than the newest release is not released, whatever run asks.
- **Releases wait for each other.** One release run works at a time, and the others wait their turn in the order
  they came.
- **After a release** main may go on under the same number, or a pull request sets the next one in the making
  (`X.Y.Z.dev0`).
- **The first release** makes the package on the registry, private as GitHub makes them. Its visibility is set to
  public once, in the package's settings on GitHub.
- **The companion app's APK** is not part of a release yet: it waits for a signing key that is not the public
  debug one (#95).

When something fails:

| What fails | What is left behind | What to do |
|---|---|---|
| The tests on main | Nothing. | Fix it on main. The next green run there releases. |
| The smoke test, or a build | Nothing: no image, no tag, no release. | The same, or run the failed job again. |
| Making the release, after the image was pushed | The image under both names, no tag and no release. | Run the failed job again: the tag and the release are made. |
| A failed job run again after the version came out from a later commit | Nothing changes: the job stops at its question. | Nothing. |

A release is made once. To take one back:

1. A pull request sets main to a version in the making. While main carries the plain number and its tag is gone,
   the next green run on main releases that number again.
2. Delete the release and its tag on GitHub.
3. Delete the version of the image in the package's settings.

## The workflows

| File in `.github/workflows/` | Runs on | What it does |
|---|---|---|
| `tests.yml` | Every pull request, whatever its base, and main. | The Python suite in three parts side by side, the page tests in a headless browser among them, and beside them the image's smoke test. |
| `_image-smoke.yml` | Called by the two around it. | Builds the image three ways (from the clone through `compose.yaml`, with the commit as a build argument, from the files alone), and runs the first from `compose.example.yaml`: it must say its version and commit, serve its pages, and have ffmpeg. Then it starts `compose.yaml` as [a second instance](#a-build-of-a-branch-beside-a-release) beside that one: on its own names, ports and folders, limited, and the first one untouched. |
| `release.yml` | After `tests.yml` passed on main. | What is under [Making a release](#making-a-release). |
| `android.yml` | A change to the app or to the drop. | The companion app's tests and a debug build. |

- **The suite runs in the image's base** (`python:3.13-slim` with the Dockerfile's packages): on the Python and
  the ffmpeg a release ships, not on the runner's own.
- **A skipped test fails the suite there.** On a dev machine the page tests skip until the browser is set up; on
  GitHub that would be a green run that tested no page.
- **What may skip all the same** is listed in `.github/scripts/suite.py`, each with its reason: the real-data pins
  (they need clips that are not in the repository), and one test that needs a user namespace, which the suite's
  container does not give. The log names each one that did.
- **The parts** are in `.github/scripts/suite.py`. A test file no part names runs in the part called `rest`.
- **What decides a release** is `.github/scripts/release-version.sh`, tested in `tests/test_version.py`.
