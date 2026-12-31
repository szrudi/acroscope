# acroscope companion (Android)

The phone's side of acroscope (#75): collect the DVR clips and the blackbox log in the field, keep them on the
phone, hand them to the server at home. It does what the laptop's import script does, without the laptop.

The minor version counts the app's steps in #75: 0.1 collects from the card and uploads by hand, 0.2 adds the log
over USB, 0.3 the upload by itself; the patch number counts fixes after that.

What it does now (0.3):

- **Pick the place** (home, park, sports hall…). It is the session's place: a batch joins the day's session at that
  place, and makes one when there is none (#127). The one chosen stands
  on its own, with the three newest names used before under it (this phone's first, then the server's). The search
  icon beside it opens a field that only looks: every name, narrowed as it is typed, and a new one goes in with
  **Use** or the keyboard's Done. A name is offered once, as ingest cleans it and in any case (one with other letters
  than ASCII's by itself, in any case); one typed another way is taken as typed. A name held down
  goes off the list, on this phone (the server's too), until it is typed again.
- **Say what the outing was**, under the place, both optional and both the day's (the next day starts with none;
  the place stays):
  - **Tags**: chips to switch on, the ones used before a tap away (this phone's first, then the server's), a new
    one typed after **+ tag**. They are added to the session's tags.
  - **A note**: a field in the screen itself, kept when it is left (Start, Upload and **Add a saved log** leave
    it). It is added to the session's note on a line of its own.
  - **Changed during the day**, they change in the day's batches of that place that still wait to go up. A batch that
    went up already hears of it with the next one of that day and place; with none, change it in the player.
  - **Put right in a waiting batch** (Change), they stay so: only what is said anew after that joins it.
- **Opens on the plug.** Plugged in, the card's reader and the quad both bring up Android's "Choose an app for
  the USB device" with this app on it; chosen with **Always**, it opens by itself from then on.
- **Collect from the card.** The goggles' card in a USB-C reader is allowed once, then **Start** copies what is new
  on it (`DCIM/VID*.mov`, in the DVR's recording order). Copying only reads the card: it stays the second copy
  until the server has the clips (then they can go, below). What was collected is remembered by name, size and time and skipped next time. A clip without its index
  (the DVR lost power while recording) is collected and flagged. A collect that does not fit on the phone is
  refused before it starts. With nothing left to collect the card's line says the app has nothing open on it;
  **Eject the card…** opens the phone's own storage screen, where it is ejected (an app may not eject a card).
- **Free the card.** The clips on the card that went up in a batch the server reported done, and that no batch
  still on its way holds, can be deleted from it: **Free the card…**, then **Delete** after a question that says
  how many and how much (or by itself, below). Nothing still on its way is deleted, and nothing but the clips the
  question named (by itself: the clips it would have named). A clip is told by its name, size and time on the card, and by a fingerprint of its first and last
  MiB taken at the collect and checked against the card again right before it goes, so another recording that
  happens to share the name, size and time stays, and is collected as new. It needs the card's folder allowed once more, this time with
  changes (**Allow changes to the card**). While it deletes, the card is not to be ejected and nothing else starts
  on it. A clip deleted on the server since counts as done too: the card's copy only has to last until the server
  has the clip. What it does not reach: clips collected before 0.3.6 (no fingerprint was kept), and clips of batches
  older than the last 20 the phone remembers. The server keeps each clip's fingerprint now and says which clips it has (#135, `DropClient.known`); the app does not ask it yet (#137), which will lift both.
- **The log off the quad.** With the quad on USB, **Start** saves its blackbox flash first (MSP, as the
  Configurator's "save flash to file" does: the used part only), named
  `BTFL_BLACKBOX_LOG_<CRAFT>_<date>_<time>_<board>.bbl` with the phone's time. The file is kept only when it is as
  long as the flash said and starts like a log. After that, and only then, **Erase the quad's flash** is offered (or
  the erase goes by itself, below),
  for as long as that quad stays plugged in and its saved log stays on the phone (removed or discarded, the offer
  goes). Leaving the app lets go of the quad, so the Betaflight app can have it; the offer stays, and the erase
  then goes out on a new line only to the same quad (its USB serial number) whose flash still holds that very log:
  the same size, the same first and last 4 KB. A flash flown or erased since, or another quad, is not erased.
  While the chip erases the controller may take nothing over USB, which the app waits through. A quad that
  drops off USB under the erase (some restart, or lose USB power) is waited for: 30 s to come back by the same name
  (and the same USB serial number, which Betaflight makes of the MCU's id, when the saving line had one), then its
  flash is asked on a new line for up to five minutes. It is called erased only when it says ready and empty and
  all of where the log lay reads back as erased; with its log still there it is not erased; anything else says to
  erase it in the Betaflight app before flying (the quad's line reads only what the flash says it holds, which a
  cut-off erase can get wrong). Start is off during an erase.
  Only one app can hold the flight controller: close the Betaflight app first. While the app is on the screen the
  quad's line says how much log is on its flash, or that the flash is empty: then there is nothing for **Start** to
  save, also right after an erase.
- **How warm the quad is.** On USB the board has power and no air over it. While a quad is plugged in and the app
  is on the screen, its MCU's core temperature is read every few seconds and shown (not during an erase: the
  controller does not answer while the chip erases); from 65 °C the line turns into
  a warning to unplug it, with a buzz and a tone every two seconds until it has cooled or is unplugged. With the
  app not on the screen nothing is read and nothing sounds, and the quad's line is free for another app.
- **Add a saved log**: a `.bbl` saved by the Betaflight app's "save flash to file", for when the quad is not at
  hand. It keeps a name in the Configurator's pattern; under another name it is named from its own header.
- **Change it before it goes up**: the place, the date (it defaults to the day of the first collect), the tags (a
  comma between them) and the note, a file out, the whole batch away.
- **A batch's line** says its day and its place (`2026-12-12 · park`), before it goes up and after. The session's
  key is the server's to choose, and one made of a date and an id is never shown.
- **Upload**: every pending batch, oldest first, resumable from the last byte the server has. Collecting goes on
  meanwhile: a file that joins a batch before its last file is up goes with it; once a batch is closed for handing
  in, what comes after starts another batch, which the same run sends next. A batch whose commit the server took
  but whose answer was lost is found handed in by the next run. The phone's copy of a
  batch is deleted when the server reports it done, not when the upload ends: the server is looked in on
  afterwards, also with the app closed. A failed batch can be tried again on the server from here. The section
  with the server shows the five newest batches, and older ones only while the server has not finished them (failed,
  or still on them); the rest are behind **Show N more…**. A finished batch says what became of it since, each time
  the server is asked: the session its clips are in now (merged or moved on the server), and how many were deleted
  there since or were too short to keep (under 8.5 s: the server binned them).
- **The server knows a batch before its first byte**: a run first says what the batch is called (its sidecar) and
  declares every file it holds with its length, then sends them. A server that lists what is arriving shows the
  batch with its whole size, its day and its place; a drop with no room for the batch says so then, not an hour into the
  upload. A file that joins the batch later is declared when its turn comes. The sidecar goes again last: a place,
  a date, a tag or the note changed meanwhile is what the server files the batch under. A run that is told to stop declares no
  further file.
- **What the screen says stays true**: a finished job's line (collected, log saved, flash erased, uploaded) goes
  when the card or quad it was about is another one or gone, when a new collect starts, and when you leave the
  screen; what went wrong stays until the next try.
- **Settings** (the gear at the top, shown and hidden in the screen itself): the pairing, and the switches for what
  the app does by itself (below). With the erase or the free by itself on, the Collect section says what **Start**
  also does; with the upload by itself on, what waits to go up says so.
- **Upload by itself** (in Settings, once the app is paired): when the phone is on a network that costs nothing and
  the server answers, what waits goes up without the app being opened, also after a restart of the phone. A run
  the phone cuts short, or one that finds no server (not at home), is tried again later; what went up stays. What
  only you can put right (the device revoked, a file gone) is said in a notification and not tried again.
  - **Started anew**: a job runs inside the app, and an app the phone holds for nothing (no job of the phone's own
    in it, no foreground, no screen) it stops within seconds, without a word. A run for which the phone started
    the app after it was swiped away can end up in such an app: WorkManager, which the jobs run under, takes the
    swipe for a force stop, schedules its jobs again, and gives back the phone's job while the work runs on.
  - **What the app does about it**: a job looks every two seconds whether the phone holds the app, and says so in
    the activity log when it does not. An upload by itself then sends nothing more and puts a new job in its
    place, which the phone starts at once and holds the app for.
  - **Once**: for each start of the app. A run not held after that is tried again later, like one the phone cut
    short.
- **Upload in the background** (in Settings, once the app is paired): whether the phone lets the app run in the
  background, as the phone says it, with **Allow…** for the phone's own question ("Let app always run in
  background?") and, once allowed, **Phone settings** for the page where it is taken back (the app's battery use).
  - **Why**: the phone gives a job the foreground (which is what keeps an upload going with the screen off) only
    while the app is in front, or to an app it lets run in the background. Without that, an upload by itself that
    starts with the app closed, or starts again there after the network broke, is an ordinary job: the phone holds
    it back and pauses it, and it goes on when the app is opened.
  - **Allowed**: such a run asks for the foreground at its start and goes on under its notification, like one that
    started with the screen there.
  - **Not given all the same**: the app looks whether the phone really has the run in the foreground. One that is
    not sends nothing and is tried again as the ordinary job, which the phone can stop when the Wi-Fi goes.
  - **The ordinary job's time**: the phone ends an ordinary job after half an hour at most, and after ten minutes
    once three of the app's jobs ran ten minutes or longer within a day (Android's own numbers). Such a run is
    tried again like any the phone cuts short, with what went up kept.
  - **The day's time**: the phone gives jobs of this kind six hours in the foreground a day. When it stops a run
    for that, the next runs are ordinary jobs too.
  - **One run at a time**: WorkManager starts the next try of a run the phone stopped without waiting for that
    run to come to its end. The next try waits for it, so that it finds what the stopped one kept.
  - **A try that waits** says so in the activity log, and so does one the phone stops while it waits.
  - **Kept when the app is closed**: what the phone did not give is stored with the app's state. A later try for
    which the phone starts the app anew asks for nothing either: the phone would refuse it like the last, and the
    try would be lost to the asking.
  - **Asked again**: once the app was opened, which is also what gives that time back.
  - **Opened in that moment**: a refusal that comes while the app is being opened is not kept. A run not given the
    foreground asks once more with the app in front, before it sends anything.
  - **A flaw in the phone's count** (seen on Android 17; the same code is in 15 and 16): a job put in the
    foreground with the app in front books all the time the phone has been awake since it was switched on. A run
    in a pocket is not touched by it while the app was open in the last six hours. One for which the phone had to
    start the app (it was swiped away, or the phone closed it) is stopped at its start, and goes up as the
    ordinary job on the next try.
  - **The app changes nothing here itself**: the answer is yours, in the phone's question or its settings.
- **A job's notification** shows its progress every few seconds, not at every step.
- **Erase the quad by itself** (in Settings): **Start** erases the quad's flash right after it saved and checked the
  log, before it copies the clips, so the quad can come off USB (where it only warms) while they copy. It is the
  button's erase: on the line that saved the log, or, with the app left meanwhile, on a new one to the same quad
  whose flash still holds that log. The screen, and the collect's notification with the app left, say to keep the
  quad plugged in meanwhile; the collect's line (its notification too) says what came of it, and a failure, or an
  erase that could not start (the quad or its saved log gone first), as one. The log is then only on the phone
  until it goes up. A collect stopped before the erase leaves it on offer.
- **Free the card by itself** (in Settings, once the app is paired): at the end of a **Start** that copied new
  clips from the card, all that was new on it, the clips **Free the card…** would offer are deleted without the
  question, from that card only (looked at again first, for what the server finished meanwhile). While it deletes,
  the card's line, and the collect's notification with the app left, say to keep it in; the collect's line (its
  notification too) says how many went. A failure is said as one: a clip the card would not let go, a card the app
  may not change yet (**Allow changes to the card**, then **Free the card…**), or one that could not be read again
  (pulled or swapped; the same card allowed again under its DCIM folder is still that card). A
  look at the card deletes nothing by itself, nor does a Start that ended early, was stopped, or copied nothing new
  from the card.
- **Activity log** (in Settings, **Show**): what the app did, a line each with the phone's time, the newest first,
  in the place of the screen's list until **Back**. **Share** hands all of it on as text, to whichever app you
  pick, for when something went wrong in the field.
  - **What is in it**: a card or a quad seen, a collect and each clip it kept (name and size), a log saved and
    verified, an erase, a free and each clip it deleted, each upload run with every file it sent, how it ended and
    what the server answered, what the server said of a batch since, a pairing, and what you switched or changed.
  - **The jobs write to it too**, also with the app closed: a job's start (which try, the screen there or away),
    whether the phone let it into the foreground, why the phone stopped it, and each start of the app's process.
    Whether the phone lets the app run in the background is said when it changes.
  - **What is never in it**: the device's token, a pairing code, anything of a file's content.
  - **Of the server's address, its host name only**: no scheme, port or path, and no IP address beside a name or in
    place of one (a server paired by its address is called by that address).
  - **A batch is said by its id**, as the server's own log says it: never by its place, tags or note.
  - **Bounded**: 100 000 characters, some thousand lines; past that the oldest lines go. It is one file in the
    app's own storage, beside the state.
- **The version** is the last line of the screen (`version 0.3.25-debug` on a debug build, for one), taken from the build.

Not yet: a QR code for pairing.

## Installing

The app is not in the Play Store. Every release of acroscope after 0.1.0 carries its APK:
[The companion app](../docs/releases.md#the-companion-app) says how it is installed, what the phone asks on the way,
and how to check whose key signed it.

| Build | Its id | Signed with | Where it comes from |
|---|---|---|---|
| The release app | `org.acroscope.companion` | acroscope's release key | a release's `acroscope-companion-<version>.apk` |
| A debug build | `org.acroscope.companion.debug` | the debug key in this folder, which anyone has | a checkout, or a pull request's run |

- **The release key's certificate** has this SHA-256: `7A:D8:28:8C:AC:4C:74:C7:05:BE:13:77:A4:FC:11:5F:AA:4E:F4:8F:B0:8B:F6:95:41:E2:96:97:AE:8C:54:9F`.
- **As `apksigner` prints it**: `7ad8288cac4c74c705be1377a4fc115faa4ef48fb08bf69541e29697ae8c549f`.
- **The two are two apps to the phone.** They install side by side, and each has its own pairing, batches, settings
  and log.
- **Both are called acroscope.** The last line of the screen tells them apart: a debug build's version ends in
  `-debug`.
- **An update goes over the app that is there** and keeps what it holds. The phone takes it only when the same key
  signed it and its number (`versionCode`) is not lower.
- **The app does not look for updates.** A newer one is on the
  [releases page](https://github.com/szrudi/acroscope/releases).

## Moving from a debug build to the release app

Nothing moves by itself: the phone gives one app nothing of another's. What stays behind in the debug build:

| What | In the release app |
|---|---|
| The pairing (the server's address and this device's token) | It is paired anew, as a device of its own. |
| The batches that wait to go up, and their copies on the phone | They go up from the debug build, before it is removed. |
| What was collected from the card already | Not known: see below. |
| The place, the tags and the note, the recent ones, the switches in Settings | Set again. |
| What the phone was asked: notifications, running in the background, the card's folder, the quad on USB | Asked again. |
| The activity log | Starts empty. Share the old one first if it is wanted. |

- **A new install collects the whole card again.** The app skips a clip it remembers collecting, and a new install
  remembers none.
- **The server does not stop it.** It can say which clips it has ([Which clips the server has](../docs/drop.md#which-clips-the-server-has)),
  but the app does not ask before a collect yet (#137).
- **A clip sent again is filed again**, as one more clip of its day: the server takes a batch's clips as they come.
- **A blackbox log sent again is kept once**: the server knows a log it holds, byte for byte.
- **The release app frees only what it sent itself.** A clip the debug build sent stays on the card until that
  build frees it, or until it went up a second time.

So the card is emptied with the debug build first:

1. In the debug build, **Upload** what is pending, and wait until the server has finished every batch: nothing is
   left under **Waiting to go up**, and under **With the server** no batch is still worked on or failed (**Check
   now** asks the server). A failed batch is tried again from the app that sent it (**Try again on the server**).
2. With the card in, **Start** once more, upload that too, and then **Free the card…**: what the server has is
   deleted from the card. What is left on it is no clip, or one the server does not have.
3. With the quad on USB, **Erase the quad's flash** if its log went up. The release app erases only a log it saved
   itself; a log it saves again does no harm.
4. Install the release app ([Installing it](../docs/releases.md#installing-it)).
5. On the server's configuration page, devices tab, pair a device under a name of its own. Paste the code into
   the release app (Settings, **Pair**). The code's link is no help here: Android offers it to both apps, and both
   are called acroscope.
6. In the release app's Settings: the switches again, and with **Upload in the background** the phone's question
   whether the app may always run in the background. Allow its notifications when the phone asks.
7. Open the release app, plug in the card, and **Allow the card** there. Should Android ask which app to open for
   the card, both are on its list under the same name: choose **Just once**, and go back to the release app if the
   other one opened. The same with the quad (**Allow the quad**).
8. With a clip on the card that the server does not have, **Start** and **Upload** in the release app show that
   it works.
9. Remove the debug build from the phone. Its token, its log and whatever it still held go with it.
10. On the devices tab, revoke the device the debug build was paired as.

- **After the debug build is gone** the plug's question has one acroscope on it, and **Always** opens it from then
  on.

## Pairing

On the server's configuration page, devices tab: pair a device. Open the code's link on the phone, or paste the code
into the app (Settings, **Pair**). The code holds the server's address and this device's token; the app keeps both
in its own storage and talks to no other host.

## Layout

```
core/   the app's logic in plain Kotlin, no Android in it: names and rules shared with the server (Names), the
        index check (Mp4), the stored state (Store, Model), collecting (Collector), edits (Batches), the upload
        client (DropClient) and its orchestration (Uploader), the upload by itself (Auto), MSP and the blackbox
        download (Msp, Blackbox), the temperature limit (Heat), the activity log and what it may not say
        (ActivityLog, Scrub); in testFixtures a stand-in flight controller (FakeFc) for both modules' tests
app/    the Android application: card access through the storage access framework (Cards), the flight
        controller's USB serial port (Quads), the collect, the upload, the upload by itself and the look-in on the
        server as WorkManager jobs (Workers), what the screen shows and asks for (Session, Screen)
```

The split is deliberate: everything in `core` is tested on any machine with a JDK, and `DropContractTest` runs the
upload client against a real `acroscope serve` child started from this checkout.

## Building

`scripts/setup.sh` puts a JDK 21 and the Android SDK under your home directory (no root, about 1.2 GB). Then:

```
export JAVA_HOME=~/.jdks/temurin-21 ANDROID_HOME=~/Android/Sdk
./gradlew --no-daemon :core:test :app:testDebugUnitTest :app:assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

The build is kept small in memory (`gradle.properties`); on a machine with little RAM use `--no-daemon` so nothing
stays behind, and do not run it next to the Python suite. The debug build installs as `org.acroscope.companion.debug`,
beside a release build, and is signed with the keystore in this folder (`debug.keystore`, the standard debug
password: it is not a secret and signs nothing else), so a build from any machine or from CI updates the one on the
phone without losing what it holds.

### The release build

```
./gradlew --no-daemon :app:assembleRelease :app:assembleDebug
scripts/test-signing.sh
```

- **Gradle never signs it.** `:app:assembleRelease` makes `app/build/outputs/apk/release/app-release-unsigned.apk`
  and says so. No phone installs an unsigned APK.
- **A signing config on the release build type stops the build**: the debug key under the release app's id would
  be an app anyone can replace.
- **`scripts/sign-apk.sh <unsigned.apk> <signed.apk>`** signs it, with the SDK's `apksigner` and the key the
  environment hands it: `ANDROID_KEYSTORE_BASE64` (a PKCS12 key store, base64, the key under the alias `acroscope`)
  and `ANDROID_KEY_PASSWORD` (the store's and the key's).
- **Without both it stops** and signs nothing. It never falls back to another key.
- **The key store is written to a folder of its own** under the temp dir, readable by the user alone, and removed
  when the script ends. Nothing of the key or its password is printed.
- **`scripts/check-apk.sh <signed.apk> <a certificate's SHA-256>`** passes when the APK verifies, one key signed it
  and that key's certificate is the one named and not the debug key's, its id is `org.acroscope.companion`, it is
  not debuggable, its version is a plain `X.Y.Z`, and it is aligned.
- **`scripts/test-signing.sh`** rehearses the two with a key it makes and throws away, shaped like the release key
  (PKCS12, the alias `acroscope`, one password, RSA 4096), and tries everything the two must refuse. The run of
  every pull request that touches the app does this, so the path is known to work before a release needs it.
- **The release key is in no checkout** and on no dev machine: [The app's signing key](../docs/releases.md#the-apps-signing-key).
- **Not minified.** The release build is the debug build's code, not debuggable: an APK of about 28 MB.
- **R8 would make it about 3.5 MB.** No test here runs what R8 makes of the code, and the app's own lines name an
  exception by its class, which R8 renames.

### The version

`versionCode` and `versionName` are in `app/build.gradle.kts`, the app's own and not acroscope's.

- **A pull request that changes the app raises both.**
- **Since the last release `versionCode` must have risen** if anything that goes into the APK changed: all of
  `android/` but this README, `scripts/` and the tests. `.github/scripts/app-version.sh` says so on every pull
  request that touches the app, and again before a release is built.
- **The last release is acroscope's newest**, whether it carried the app or not. 0.1.0 did not: the app is
  compared with its source as it was at that tag.
- **A phone goes by `versionCode` alone**: it refuses an APK with a lower one than the app it has.

## Tests

- `:core:test`: the logic, and the client against the server (set `ACROSCOPE_PYTHON` to a Python that has
  acroscope's dependencies, else `.venv/bin/python` at the repo's root is used; without one those tests skip).
  One of them takes a batch through the server's ingest, which looks at every clip with ffprobe: it needs ffprobe
  on the PATH, as the server does, and fails without it.
- `:app:testDebugUnitTest`: the screen driven as a pilot drives it, under Robolectric, with stand-ins for the card,
  the quad and the server (`ScreenTest`); the upload by itself (`AutoUploadTest`); what the activity log holds of a
  day's work (`SessionLogTest`); the activity started with a link and told of a plug (`MainActivityTest`); and the
  manifest's USB device filter, matched the way Android matches one (`PluggedInTest`).
- Only a phone can say: that Android offers the app on the plug, that the card in the reader is found and read
  (`SafCards`), that a flight controller's serial port opens and answers (`UsbSerial`; the protocol above it is
  tested against a stand-in controller), that the jobs survive leaving the app, how it feels in the hand. Also:
  whether the card's file times shift with daylight saving or the time zone (every clip would then look new),
  and whether claiming the port (`claimInterface(face, true)`) takes it from the Betaflight app instead of failing.
  Those are checked on a real phone and said so in the PR.
- A USB-C hub's network adapter is the communications class too (an AX88179A, in its NCM mode, was taken for the
  quad on the phone): a flight controller is told by the class's ACM subclass, or by ST's or Artery's virtual COM
  port ids (`SerialPortsTest`), and the device filter asks for that subclass (`PluggedInTest`).
