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
- **The companion app** has a version number of its own (see [its README](../android/README.md#the-version)). A
  release of acroscope does not change it.
- **Every release after 0.1.0 carries the app** as it is at that commit: [The companion app](#the-companion-app).
- **The formats** have theirs too, and those are not this one: the tricks file's `version`, the OSD profiles'.

## Which build is running

A build knows its version, and the commit it was made from when something told it.

| Where | What it says |
|---|---|
| `acroscope --version` | `acroscope 0.1.0, commit 1a2b3c4 (data …, cache …, store …)`. Without a commit: `acroscope 0.1.0 (data …)`. |
| `GET /api/version` | `{"version": "0.1.0", "commit": "<the whole hash>"}`. `commit` is `null` without one. An open server adds `"open": true` ([Who the server answers](access.md#where-it-listens)). |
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

## The companion app

Every release after 0.1.0 has the [companion app](../android/README.md) for Android among its files:

| File | What it is |
|---|---|
| `acroscope-companion-<version>.apk` | The app, signed with acroscope's release key. `<version>` is the app's own. |
| `acroscope-companion-<version>.apk.sha256` | That file's SHA-256, as `sha256sum --check` reads it. |

- **0.1.0 has no APK.** It went out before the app was signed with a key of its own.
- **The app's version is not the release's.** The release's notes name the app's version and the APK's SHA-256.
- **A release whose app did not change** carries the same version of it again. A phone that has it needs nothing.
- **The app is not in the Play Store**, and it does not look for updates.

### Installing it

1. On the phone, open the release on the [releases page](https://github.com/szrudi/acroscope/releases) and download
   the APK. The browser may warn that a file of this kind can do harm: it says so of every APK.
2. Open the downloaded file. The phone asks whether the app it was opened from (the browser, the files app) may
   install apps, and shows the setting: allow it for this once. It can be switched off again afterwards.
3. Confirm the install. Google Play Protect may offer to scan an app it has not seen before: let it.
4. Open the app and pair it: [Pairing](drop.md#pairing).

- **A newer version** is installed the same way, over the one that is there: the pairing, the batches and the
  settings stay.
- **The phone refuses an APK that another key signed** as an update of this app, and one with a lower number than
  the app it has.
- **Coming from a debug build**, which is another app to the phone:
  [Moving from a debug build to the release app](../android/README.md#moving-from-a-debug-build-to-the-release-app).
- **The words on the screen** differ from phone to phone and from one Android version to the next.

### What "unknown" means

The phone calls an app unknown, or its source unknown, when it does not come from the Play Store.

- **It says where the app came from**, and nothing about what is in it.
- **It is said of every APK** that is downloaded and opened, this one like any other.
- **What tells that the APK is acroscope's** is the key that signed it.

### Whose key signed it

The release key's certificate has this SHA-256:

`7A:D8:28:8C:AC:4C:74:C7:05:BE:13:77:A4:FC:11:5F:AA:4E:F4:8F:B0:8B:F6:95:41:E2:96:97:AE:8C:54:9F`

On a computer with the Android SDK's build tools:

```
apksigner verify --print-certs acroscope-companion-<version>.apk
```

- **It prints the certificate** in a line that ends with `certificate SHA-256 digest:` and the same digits in
  lower case, without the colons: `7ad8288cac4c74c705be1377a4fc115faa4ef48fb08bf69541e29697ae8c549f`
- **How that line begins** depends on the build tools' version (`Signer #1`, or `V2 Signer:`), and a newer one
  prints it once for each way the APK is signed. It is the same certificate each time.
- **Another digest is another key**: not acroscope's APK, whatever it is called.
- **Once the app is installed, the phone checks every update by itself**: it installs only what the same key
  signed.
- **The file's own SHA-256** (`sha256sum --check acroscope-companion-<version>.apk.sha256`, with both files in one
  folder) says that the download is whole. It comes from the same page as the APK, so it does not say who made it.

## Making a release

1. A pull request sets `__version__` in `acroscope/__init__.py` to the new `X.Y.Z`. That one line is enough.
2. To start the release's notes by hand, the same pull request adds `.github/release-notes/v<X.Y.Z>.md`.
3. The pull request is merged.
4. The tests run on main. When they have passed, the release workflow does the rest.

What the release workflow does, in this order:

1. It reads the version of the commit the tests ran on. A version that is no plain `X.Y.Z`, that has its tag
   already, or that is older than the newest release ends the run: nothing to release.
2. It builds the image and runs it (the smoke test, the same one every pull request passes).
3. Beside that it tests and builds the companion app, as every pull request that touches the app does, then signs
   the APK with the release key and checks what came out.
4. It asks once more whether the version is still to be released, then builds the image for amd64 and arm64 and
   pushes it as `<X.Y.Z>` and `latest`.
5. It makes the GitHub release with the app's APK, and with it the tag `v<X.Y.Z>` on that commit. The notes are
   GitHub's generated ones (the pull requests merged since the release before), under the hand-written start when
   there is one and a line that names the app's version and its APK.

- **Merging anything else releases nothing**: a commit whose version is in the making, or already out, ends at
  step 1.
- **`latest` never goes back**: a version older than the newest release is not released, whatever run asks.
- **Releases wait for each other.** One release run works at a time, and the others wait their turn in the order
  they came.
- **After a release** main may go on under the same number, or a pull request sets the next one in the making
  (`X.Y.Z.dev0`).
- **The first release** makes the package on the registry, private as GitHub makes them. Its visibility is set to
  public once, in the package's settings on GitHub.
- **Nothing goes out before the app is signed.** The image is pushed only after the APK was signed and checked.
- **The release comes out with its APK.** It is made as a draft, the APK is put up, and only then is it brought
  out with its tag.
- **The app's `versionCode` must have risen** since the last release if the app changed since
  ([The version](../android/README.md#the-version)). A release that would carry a changed app under the old number
  stops before anything is built.
- **A release needs the app's key.** Without it the run stops at the signing, and nothing is left behind.

When something fails:

| What fails | What is left behind | What to do |
|---|---|---|
| The tests on main | Nothing. | Fix it on main. The next green run there releases. |
| The smoke test, or a build | Nothing: no image, no tag, no release. | The same, or run the failed job again. |
| The app's tests or its build, or its `versionCode` did not rise | The same nothing. | Fix it on main. The next green run there releases. |
| The app's signing, or the check of what was signed | The same nothing. | Put the key right in the environment, then run the failed job again. |
| Anything after the signing | The signed APK among the run's files, for as long as GitHub keeps those. It is the APK the release would have carried. | Nothing. |
| Making the release, after the image was pushed | The image under both names, no tag and no release. Should the job stop while the APK goes up, a draft of the release may be left, which only those who may write to the repository see. | Delete the draft if there is one, then run the failed job again: the tag and the release are made. |
| A failed job run again after the version came out from a later commit | Nothing changes: the job stops at its question. | Nothing. |

### The app's signing key

The release key signs every APK a release carries. A phone that has the app takes an update only from that key.

| What | Where |
|---|---|
| The key | A PKCS12 key store, the key under the alias `acroscope`, one password for both. It is in no repository. |
| GitHub's copy | Two secrets of the Actions environment `release`: `ACROSCOPE_ANDROID_KEYSTORE_BASE64` and `ACROSCOPE_ANDROID_KEY_PASSWORD`. |
| The certificate | Public: its SHA-256 is under [Whose key signed it](#whose-key-signed-it), and in `release.yml`. |

- **The environment is main's alone**: its rule lets only a run on main use it. A pull request's run gets no
  secret, a fork's neither.
- **That rule keeps branches out, not what is merged.** Whatever is on main runs with the key at the next
  release: a change to the workflows, to `android/scripts/` or to what Gradle loads is read with that in mind.
- **A release is of a commit on main.** The workflow asks git whether the commit it was started for is on main,
  before anything of that commit runs: a tag called `main` carries the branch's name too, and its commit is
  whatever was pushed.
- **One job is handed the key**, `sign` in `release.yml`. It may read the repository and nothing more.
- **That job builds nothing.** It takes the unsigned APK the job before it built, and runs the runner's own
  `apksigner` on it (`android/scripts/sign-apk.sh`). Gradle, its plugins and the app's libraries never run beside
  the key.
- **The scripts beside the key are main's own**, as main was when the run started: nothing of the commit being
  released runs in that job.
- **It signs the APK that was built**, by the SHA-256 the building job said. An artifact goes by its name, and
  another job of the run could put another file under it.
- **The job that builds the APK** runs the JDK and Gradle on the commit and nothing else. The app's tests, which
  fetch a Python package and ffmpeg as they run, are a job of their own.
- **What it runs from outside** is GitHub's own actions (checkout, and the two that pass a file between jobs),
  each at a commit.
- **The key store is written to the runner's temp dir**, in a folder of its own, and removed before the job's next
  step. Nothing of it is printed.
- **What came out is checked** against the certificate above (`android/scripts/check-apk.sh`): another key in the
  environment signs nothing that goes out. Nor does the debug key, a debug build or a debuggable one.
- **The release carries the APK that was checked**: the job that makes the release compares it with the SHA-256
  the `sign` job said.
- **A pull request signs with a throwaway key** made in its run, through the same two scripts
  (`android/scripts/test-signing.sh`), in a job shaped like the one that signs a release: the runner's own JDK and
  build tools. That APK is not kept.
- **`tests/test_version.py` holds the workflows to this**, word for word where it matters: the job with the key,
  the job that builds the APK, the trigger and the first job's conditions, and the two scripts that run beside the
  key. A change to any of them changes the test in the same pull request.
- **The key cannot be replaced.** An app signed with another key does not install over this one: a lost key means
  a new app, installed beside the old one or after it.

Setting the environment up, once, before the first release that carries the app:

1. Make the environment `release` (the repository's settings, Environments) before any workflow that names it
   runs: a run that names an environment that is not there makes it, with no rule.
2. Under its deployment branches and tags, choose **Selected branches and tags** and add one rule: the branch
   `main`. Not "Protected branches only", and no rule for a tag.
3. Add the repository's owner as a required reviewer, if each release should wait for a yes.
4. Only then add the two secrets, to the environment. The key store as one line of base64 (`base64 -w0`).
5. Read it back: the environment's page shows the one branch rule and the two secrets' names.

- **Not as the repository's secrets**: those reach every workflow on every branch, and the signing would work all
  the same.
- **A rule on tags** for the repository that lets nobody make a tag called `main` closes that door a second time.

A release is made once. To take one back:

1. A pull request sets main to a version in the making. While main carries the plain number and its tag is gone,
   the next green run on main releases that number again.
2. Delete the release and its tag on GitHub.
3. Delete the version of the image in the package's settings.

## The workflows

| File in `.github/workflows/` | Runs on | What it does |
|---|---|---|
| `tests.yml` | Every pull request, whatever its base, and main. | The Python suite in three parts side by side, the page tests in a headless browser among them, and beside them the image's smoke test. |
| `_image-smoke.yml` | Called by the two around it. | Builds the image three ways (from the clone through `compose.yaml`, with the commit as a build argument, from the files alone), and runs the first from `compose.example.yaml`: it must say its version and commit, serve its pages, and have ffmpeg. |
| `release.yml` | After `tests.yml` passed on main. | What is under [Making a release](#making-a-release). |
| `android.yml` | A change to the app, to how it is built or to the drop. | Calls `_app.yml`. |
| `_app.yml` | Called by the two above. | The companion app, in three jobs. One checks its `versionCode` against the last release's and makes a debug build and the release build (unsigned). One rehearses the release build's signing with a throwaway key. One runs the app's tests. |

- **The suite runs in the image's base** (`python:3.13-slim` with the Dockerfile's packages): on the Python and
  the ffmpeg a release ships, not on the runner's own.
- **A skipped test fails the suite there.** On a dev machine the page tests skip until the browser is set up; on
  GitHub that would be a green run that tested no page.
- **What may skip all the same** is listed in `.github/scripts/suite.py`, each with its reason: the real-data pins
  (they need clips that are not in the repository), and one test that needs a user namespace, which the suite's
  container does not give. The log names each one that did.
- **The parts** are in `.github/scripts/suite.py`. A test file no part names runs in the part called `rest`.
- **What decides a release** is `.github/scripts/release-version.sh`, tested in `tests/test_version.py`.
- **Whether the app's number rose** is `.github/scripts/app-version.sh`, tested there too.
- **A release's build of the app uses no cache**: it is made from the commit and what Gradle fetches for it.
