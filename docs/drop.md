# The drop

The door into the inbox for a device, such as a phone with the
[companion app](../android/README.md) (#75). A paired device uploads a batch's files one at a time over HTTP, each
resumable from the last byte that arrived, and then commits the batch with its manifest. The batch reaches `inbox/`
whole, so [ingest](ingest.md) never finds half of one.

The code is `acroscope/ingest/drop.py`, its routes `acroscope/server/drop.py`. `tests/drop_client.py` is the device's
side in plain stdlib. The companion app's upload client is tested against a real `acroscope serve` from this same
checkout, so the two sides of the protocol change together.

## Pairing

A device is paired once: `acroscope devices add <name>`, or the configuration page's **devices** tab. It gets a
token, shown that one time and kept by the server only as a hash. Revoking the device stops the token.

## The protocol

The files go by [tus](https://tus.io) 1.0.0 (core, creation, termination); the commit and the rest are the drop's own.

| Request | Carries | Answer |
|---|---|---|
| `POST /drop/batches/<batch>/files` | `Upload-Length`, `Upload-Metadata: filename <base64>` | 201, `Location` |
| `HEAD /drop/batches/<batch>/files/<name>` | | `Upload-Offset` |
| `PATCH /drop/batches/<batch>/files/<name>` | `Upload-Offset`, the next piece of the file | 204, `Upload-Offset` |
| `DELETE /drop/batches/<batch>/files/<name>` | | 204: the file taken back |
| `POST /drop/batches/<batch>/commit` | `{"files": {name: bytes}}` | the batch's status |
| `GET /drop/batches` | | this device's batches and their status |
| `POST /drop/batches/<batch>/retry` | | a failed batch of this device's, tried again |
| `GET /drop/device` | | who the token is, the quota and what is staged |
| `GET /drop/events` | | [what to offer for the next batch](#what-a-device-offers): the places' names, the tags |
| `POST /drop/fingerprints` | `{"fingerprints": [...]}` | `{"have": [...], "arriving": [...]}`: [which of these clips the server has](#which-clips-the-server-has) |

- Every request carries `Authorization: Bearer <token>`. Without a valid token every path under `/drop/` answers 401.
- The tus requests carry `Tus-Resumable: 1.0.0`.
- A body comes with its `Content-Length`: a chunked one is refused.


## What a device offers

`GET /drop/events` answers with the names a device offers the pilot for the next batch, 20 of each at most:

| Key | What it is |
|---|---|
| `events` | the names for where it was flown: the pilot's places, then what the sessions without a place are called after their date |
| `tags` | the sessions' tags, the latest session's first, each once |

- The places come in this order: the ones flown at last first, then the ones never flown at, in the pilot's order.
- `events` never says `unsorted`, never an id, and never a place's name twice.
- A place and a tag are said once whatever their case.
- A server from before places answers with `events` alone, what its sessions were called.
- What the device sends back is the batch's [sidecar](ingest.md#the-sidecar): `place`, `tags` and `note`
  (with `day_tags` and `day_note` where they differ from the day's), and `session` holding the place for a server from
  before places.

## From staging to the inbox

Until the commit the files are staged under `drop/<device>/<batch>/`, outside the inbox. The commit checks every file
against the manifest, writes `.done` with it and renames the folder to `inbox/<batch>/`. Nothing half-arrived is
ever in the `inbox/` folder.

A commit reads each clip for its [fingerprint](#which-clips-the-server-has) before it changes anything. A staged clip
the server cannot read (its disk gives an error) refuses the commit:

- The answer is 400 and names the clip: `<clip>: the server cannot read the copy it has of this clip, so the batch is
  not handed in. That is the server's trouble, not the clip's, and your copy is untouched: the server's log says why`.
- A device shows its pilot a 400. A 5xx it tries again by itself, without a word.
- Nothing is changed: the batch stays staged whole, and the same commit hands it in once the clip can be read.
- The system's own words are in the server's log, as they name its folders.

## An upload in the inbox

A batch on its way shows in the inbox's list before its commit, as `uploading` (#112): on the player's **inbox**
tab, in `acroscope inbox` and in `GET /api/inbox`. Its row says what the server has of it:

| Key | What it says |
|---|---|
| `device`, `device_name` | whose batch it is: the device's id, and the name it was paired under |
| `files`, `complete` | the clips and logs declared so far, and how many of them are here whole |
| `clips`, `logs` | the declared files of each kind |
| `bytes`, `declared` | the bytes here, of the bytes declared |
| `current` | the file arriving now, `{name, bytes, declared}`, or none |
| `planned` | the session the sidecar plans, once the sidecar is here whole: `<date> · <place>` when it says a place, else the key its name makes |
| `last`, `quiet`, `expires` | when something last came, for how many seconds nothing has, and when the batch is dropped if nothing does |

- The sidecar is no file of the counts.
- The total is what the device has declared so far. A device that declares each file as it sends it shows a total
  that grows.
- The file arriving is the one a piece is on. With a piece on none, it is the file short of its length that was
  written to last, within a minute.
- `acroscope inbox` runs beside the server and does not see the pieces: there the file arriving is always found that
  second way.
- `planned` is provisional: the device may send another sidecar before the commit.
- A sidecar that names a session longer than a folder's name can be (255 bytes) plans nothing.
- Two devices may stage the same batch id. Each is a row of its own, told apart by `device`.
- A look that meets a commit shows the batch once: uploading, or handed in.
- A look that falls between a commit's note and its move shows both for that one look, as a commit cut short does.
- A staging whose `files/` folder is gone is no row: a commit that was cut short after its move leaves one behind,
  until it is dropped.
- No staged batch is listed through `/drop/`: a device hears of the batches it handed in.
- Of the staging a device hears one number: the bytes all devices have staged together (`GET /drop/device`).
- And of a clip it asks about by its fingerprint, that the clip is [arriving](#which-clips-the-server-has).

The commit's time is kept on the batch as `committed_at`:

- A batch put into the inbox [by hand](ingest.md#by-hand) has none.
- It is noted before the move. A commit cut short leaves the time it was asked at, and the commit that finishes it
  writes its own.
- A device is not told it.

A staged file that is here whole is prepared before the commit, in the server's own turn and never in a request:
see [Before the commit](ingest.md#before-the-commit).

- A log is decoded. The staged file is only read, and what was decoded is kept in the cache, not in the staging.
- A clip is compressed and its clock read. Its bytes are only read; while that runs it has a second name, a link
  in the server's own `prep/` folder beside the staging.
- A clip's encode is kept in the data dir's `prep/`, not in the staging and never in the inbox.

## Which clips the server has

Two devices may read the same card: the phone and a laptop. So that neither sends a clip the other sent, nor keeps
one on the card that is safe on the server, a device asks (#135): `POST /drop/fingerprints` with the fingerprints of
clips it holds.

A clip's fingerprint is SHA-256 over its size (eight bytes, big-endian), its first MiB and its last MiB, written as
64 hex digits in lower case.

- The companion app works it out on the card (`Fingerprint.kt`).
- The server works it out from the bytes it received (`acroscope/ingest/fingerprints.py`): it is never sent one.
- `tests/data/fingerprints.json` holds the vectors both sides check.

The answer is two lists of the fingerprints asked about, each in the order asked:

| Key | The clips |
|---|---|
| `have` | ingest is done with the batch that brought the clip |
| `arriving` | on their way: staged whole by any device, or in a batch ingest is not done with (pending, running, failed) |

- A clip in neither list is not on the server: its device sends it.
- A clip that is `arriving` is not sent again, and stays on the card.
- Only a clip the server has may be freed from the card.

What `have` means:

- **It is kept for good.** The server keeps the fingerprint, not the clip: a clip deleted since, and its bin emptied,
  is still `have`. It went up, and no card offers it again.
- **Whatever ingest made of the clip**: filed, [too short to keep](ingest.md#a-clip-too-short-to-keep) or
  [set aside as unreadable](ingest.md#an-unreadable-clip).
- **Only what ingest took in.** A done batch has the clips its record names. One a failed run left behind, and that
  never came through, is not `have`.
- **A failed batch has nothing yet**: its clips stay `arriving` until a retry is done with it.
- **A commit changes nothing of a clip its batch took in.** Should one come under a batch's id again, what is noted
  of a clip ingest took in stays, and no other file gets a fingerprint under that clip's name: ingest takes no clip
  twice.

What `arriving` means:

- **From the clip's last byte on.** A clip partly here has no fingerprint yet: its last MiB is part of it.
- **Not before the upload.** A clip another device collected and has not sent yet is not known to the server.
- **No longer, once it leaves the staging**: taken back, replaced by another file, dropped with a batch nobody
  finished, or gone with its device.
- **A commit that was cut short** before its batch moved to the inbox leaves the clips staged. They are arriving as
  staged clips are, and no longer: what that commit noted of them is forgotten at the next question.

Where a fingerprint comes from:

| When | Which clips |
|---|---|
| the drop's commit | the clips the manifest names |
| ingest takes a clip out of the inbox | every clip, also of a batch put there by hand: from the bytes as they came, before anything is made of them |
| the nightly housekeeping | the clips held from before the server kept fingerprints, from their original or from the bin's copy as it came |

- A clip of a batch put there by hand is known from when ingest takes it, not while the batch waits in the inbox.
- A clip from before whose bytes are gone (its original past its days, its bin emptied) has no fingerprint: a card
  that still holds it sends it once more.
- A clip [prepared before the commit](ingest.md#before-the-commit) is arriving like any staged clip, and its
  fingerprint is the staged file's: never its encode's.
- A [session deleted whole](bin.md#a-deleted-session), in the bin or brought back, changes nothing: its clips are still `have`.
- The fingerprint is not the stamp a preparation knows a staged file by: see
  [A clip's fingerprint](ingest.md#a-clips-fingerprint).

The bounds:

- A question has at most 1 MiB: some 15,000 fingerprints.
- A larger one is refused (413).
- A fingerprint asked twice is answered once.
- A fingerprint that is not 64 hex digits in lower case refuses the whole question (400).

## What a device may do

A device is trusted to hand batches in, no further:

- **A batch** is named by its time and a suffix (`YYYYmmdd-HHMMSS-<suffix>`), and its id is used once.
- **A file** is one ingest takes (`VID*.mov`, `*.bbl`, `import.json`), under a plain name.
- **The room**: the declared sizes count against a quota (`ACROSCOPE_DROP_QUOTA`, 50 GB for all devices together)
  and against the room the disk keeps (`ACROSCOPE_DROP_MIN_FREE`, 5 GB). The quota is on what is staged: a committed
  batch leaves it, and one device can hold all of it. What a device can put on the disk in all is bounded by the
  room kept free.
- **Clips prepared ahead give way to an upload.** When the disk is short of the room for a declared file, the
  encodes of clips that were [prepared before their commit](ingest.md#before-the-commit) are removed first, and
  the file is refused only if that does not make the room.
- They may be another device's. What that device loses is the head start: ingest compresses its clips at the
  commit.
- The declaration is enough for it: no byte of the file need have come, and taking the file back brings nothing
  back.
- **The counts**: a file is at most 4 GiB (the largest a FAT32 card holds), a batch at most 500 files, and a device
  has at most 20 batches staged at a time.
- **A log that is here whole is decoded before any commit**, onto the cache's disk, which the quota does not
  count. That is bounded on its own: one log a turn, a time limit, a ceiling on the log's size, a floor of free
  room ([Before the commit](ingest.md#before-the-commit)).
- **A clip that is here whole is prepared before any commit**, onto the data's disk, which the quota does not
  count either. That is bounded too: one file a turn, a time limit, the clip's own size spare beyond the room the
  drop keeps, and it gives way to an upload.
- **A device reaches only its own staging.**
- **Nothing is read back** or listed through this door.
- **It asks about a clip by its fingerprint**: working one out takes the clip's size, its first MiB and its last.
  The answer says whether the server has that clip or is getting it, and nothing else of it.

## What a device hears

- **Its own batches**: the status, what went wrong (without the server's folders in it) and what they became, as it
  stands now. `result` holds the `clips` and `logs` there now, and the `gone`, `short`, `broken` and `repaired`
  clips by the names the device sent (see [the batch's record](ingest.md#the-batchs-record)).
- **The recent event names**.
- **Of a clip it holds, whether the server has it** or is getting it, whichever device sent it
  ([Which clips the server has](#which-clips-the-server-has)). This is the one thing a device hears of a batch that
  is not its own, and it is so on purpose: the devices are one pilot's. The answer names no batch, device, file or
  session.

## An upload that stops

- A piece whose sender goes silent is let go after a minute, or as soon as the device is back with the next piece
  for that file. The new piece starts where the file ends: the old sender is stopped and the new one goes on from
  there.
- A sender that breaks off in a piece is no error: what came is kept.
- A staged batch nothing was added to for 7 days is dropped by the nightly housekeeping.

## Behind a reverse proxy

Where a reverse proxy with a login stands in front of the player, the drop needs a way past it: a background upload
cannot sign in. That way is a host of its own that serves `/drop/*` and nothing else, with `ACROSCOPE_DROP_URL` set
to it, so the pairing code sends the app there. Unset, the code names the address the configuration page was opened
at.

So that such a host is no way around the login:

- **A request under the drop's name is served the drop and nothing else.** For a host name, the name is what counts,
  whatever the port: `ACROSCOPE_DROP_URL` names a host that is the drop's alone, never the player's. For an IP
  address, the address and its port count (the server is reached by address too, on a port of its own).
- **`serve` does not start** when no host can be read from the variable.
- **The proxy hands the name on**, as the `Host` (Caddy does by itself) or as `X-Forwarded-Host`. A proxy that sends
  a `Host` of its own and takes a client's `X-Forwarded-Host` as it came (Caddy's `trusted_proxies` reaching the
  clients' networks) leaves the choice of name to the client: on the drop's site, do neither.
- **A path with a `.` or `..` segment is a 404 on every route**, also one behind an encoded slash, a `;` or a `#`.
  `/api/sessions/../../drop/x` matches a proxy's `/drop/*` with its dots resolved and arrives as written.
