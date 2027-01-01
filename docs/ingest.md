# Ingest

Ingest (`acroscope/ingest/`) turns a batch in `inbox/` into numbered, compressed clips and attached logs. The server
runs it by itself on complete batches, one at a time; `acroscope ingest [batch...]` runs it now. The player's
**inbox** tab and `acroscope inbox` show the batches and what became of them.

## A batch

`inbox/<batch>/` holds what came off the gear:

| File | What it is |
|---|---|
| `VID*.mov` | the clips, as they came off the goggles' card |
| `*.bbl` | the logs, off a quad |
| `import.json` | optional, [the sidecar](#the-sidecar) |
| `.done` | the marker, written last: with it the batch is complete. Optionally a manifest, `{"files": {name: size}}` |

A batch gets there two ways:

- from a paired device, through [the drop](drop.md);
- as a folder put there [by hand](#by-hand), on the server's own machine.

### By hand

A folder put into `inbox/` is a batch like one a device hands in.

1. Make the folder, under a name no batch had before: the day and the time will do.
2. Copy the clips and the logs into it, and the sidecar when there is one.
3. Write `.done` last: an empty file, or the manifest.

Where the folder goes:

- `inbox/` is in the data dir. With [a released image](releases.md#running-a-released-version) that is
  `data/inbox/` beside the compose file.
- The server makes `inbox/` only when a device hands its first batch in. Make it when it is not there.
- A data dir that Docker made on Linux is root's, unless Docker itself runs without root: making a folder in it
  takes root too (`sudo`).
- A server that runs as root, as the image does, takes the files whoever owns them. What it files is root's.
- A server that runs as another user has to own the files, and be able to write in the folder and in `inbox/`: it
  moves the files out, sets their mode and removes the folder.
- The inbox lists the batches by name, in the player the last one first. A name that begins as a device's batch
  id does, `20261231-153000`, keeps a batch in the order it came.

What counts in it:

- A clip is a file whose name begins with `VID` and ends in `.mov`, `.mp4` or `.avi`.
- A log is a file whose name ends in `.bbl`.
- A name that begins with a dot and ends in `.bbl` is a log too: `._FLIGHT.bbl`, which macOS leaves beside a copy on
  a card or a share, is taken as one. Remove such files first.
- Capitals and small letters are the same in both.
- A file under any other name is left in the folder, and nothing says so: the batch is `done` without it.
- A file under another name that begins with a dot (`.DS_Store`, `._VID0001.mov`) is removed with the marker
  instead.
- With a manifest every size it names is checked before anything is taken: a copy cut short fails the batch. A file
  it does not name is not checked.
- Without a sidecar the batch goes to `<date>-unsorted`, by the folder's time.
- The folder's time is the day the folder was last changed, on the server's clock: UTC in the image.
- It is not the day in the folder's name. The day flown is for [the sidecar](#the-sidecar) to say.

What becomes of it:

- Without `.done` the folder is listed as `arriving`, and nothing is taken out of it.
- The server looks every 20 s. The batch is `pending` until its turn, `running` with the clip it is at, and `done`
  with its session.
- A folder with nothing left in it goes.
- A batch that fails is `failed` with its error, and stays until it is [tried again](#when-a-batch-fails).
- A folder under the name of a batch that is done is taken for that batch, and waits. Under a new name it is a
  new batch.
- Nothing of it is [prepared before the commit](#before-the-commit): it has no commit.
- [The inbox's rules](#the-inboxs-rules) hold for it as for every batch.

### The inbox's rules

Ingest reads every batch as anyone's, whoever put it there:

- Only regular files with one name count: a link, a folder or a file with a second name (a hard link) fails the
  batch.
- A name is one path component, in the folder and in the manifest.
- `.done` and the sidecar are read without following a link.
- A file is taken by a rename, and looked at again on the server's side before anything is made of it.

The drop checks a device's batch before its commit. These rules are a second wall behind that, and the only one for
a folder put there by hand.

## The sidecar

`import.json` says what the files cannot. Every field is optional.

| Field | What it is |
|---|---|
| `date` | the day flown, `YYYY-MM-DD` |
| `place` | where it was flown: a place's name, as the companion app says it |
| `tags` | what the outing was: a list of names |
| `note` | free text for the session's note |
| `day_tags`, `day_note` | the device's tags and note of the day, said where this batch's own were put right on it |
| `session` | a name for the session, from before places: an older app says only this |
| `imported_at` | when the batch was made, with its offset; its day stands in for a missing `date` |
| `host` | the machine it came from |

One written by hand, for a folder put there [by hand](#by-hand):

```json
{"date": "2026-10-04", "place": "park", "tags": ["cruising"], "note": "new props"}
```

- A place or a tag that could not be a name (more than 40 characters, a comma, more than one line) is left out. The
  batch is filed all the same.
- A field of another type than the table's is left out the same way.
- A sidecar that is no JSON object fails the batch.

## The session a batch joins

A sidecar that says a `place`:

1. The day's session at that place, when there is one. Of several, the one batches made, else the first.
2. Else the day's session named after the place (`<date>-<name>`) that has no place yet: a batch that said only a
   name made it. The name has to be the whole of the place's: one with other letters than ASCII's has no such session.
3. Else a new session keyed `<date>-<id>`.

- The id comes from the day and the place, so a batch of logs and a batch of clips make the same key whichever is
  first.
- The key says nothing of the place: a place renamed or corrected renames no folder.
- A session put at another place since is not joined from the old one. The next batch that says the old place makes a
  session of its own there, and the place joins the list again if it was gone.

A sidecar that says only a `session` name:

- It goes to `<date>-<name>`, the name cleaned to letters, digits, `_` and `-`.
- When the name is one of the pilot's places, the session gets that place, and the day's session at that place is
  joined when there is one.

A sidecar that says neither goes to `<date>-unsorted`.

What the session takes from its batch:

| From the sidecar | What happens |
|---|---|
| the place | set when the session has none and no batch gave it one before; a place the pilot set or took off stays so |
| the tags | added to the session's, 20 in all at most; a tag in another case is the same tag |
| the note | added on a line of its own unless it is there already, as much of it as fits in 2000 characters; the note that is there is never cut |

- A batch says it once, with its first file: what the pilot changes in the session after that stays, whatever the
  batch still brings.
- A batch of logs alone makes the session too, with all of this.
- The file and these words are one write: a run that stops there does both on its retry.
- A session renamed or merged while its batch is being taken takes the rest of the batch along.

A device says its day's tags and note whole with every batch. A later batch of the same device in the same session,
put together on the same day (`imported_at`), brings them up to date:

| On the device since its last batch | In the session |
|---|---|
| a tag switched on, a line added to the note | joins |
| a tag switched off, the note cleared | goes, when it came from the device |
| the note changed | takes the place of what the device said before |
| nothing | nothing |

- What was put right in one batch on the device is that batch's: `day_tags` and `day_note` say what the day's were, and
  the next batch is compared with those.
- What the pilot changed in the session meanwhile stays: a tag taken off there does not come back, and of a note
  rewritten there only the device's new lines join.
- A batch older than the last one taken changes nothing.
- A change on the device reaches the server with its next batch, not before.
- A retry of the batch keeps the session of its first run.

## What happens to a batch

1. **The date and the session** come from the sidecar: see [The session a batch joins](#the-session-a-batch-joins).
   - The date is the first real `YYYY-MM-DD` day of: the sidecar's `date`, its `imported_at`, the folder's time.
   - A date written in another script's digits is no date.
2. **The logs go first**: moved to `blackbox/`, attached to the session and decoded beside the encodes. A clip that
   fails no longer keeps its log out. See [A log's way in](#a-logs-way-in). A decode has a time limit: see
   [A log that takes too long to decode](#a-log-that-takes-too-long-to-decode).
3. **Each clip's fingerprint is noted** as the clip is taken out of the inbox, from the bytes as they came: see
   [A clip's fingerprint](#a-clips-fingerprint).
4. **Each clip is sorted.** One shorter than 8.5 s is [too short to keep](#a-clip-too-short-to-keep). One ffprobe
   cannot read is [rebuilt](#an-unfinished-recording) when it is a recording that never finished, else
   [set aside](#an-unreadable-clip). The other clips go on.
5. **Numbered** `<date>_NNN`, continuing the day's sequence over all its sessions, in card order.
6. **Compressed**, the no-signal stretches cut, and verified against the kept stretches: see
   [Compression](#compression).
7. **Re-timed** when the DVR stamped the wrong frame rate: see [A wrong clock](#a-wrong-clock).
8. **Matched** to the arms in the log: see [Matching](#matching).

The session comes with the first clip or log kept, its folders with the first clip: a batch of short clips makes
none, nor does one whose clips all failed to encode.

What such a batch said of its session is kept in its record. The session made when one of its clips is
[brought back](bin.md#a-clip-too-short-to-keep) says it then.

## A log's way in

1. Taken out of the inbox to the server's side of the batch, `originals/.ingest/<batch>/logs/`.
2. Linked into `blackbox/` under the name it gets there. A link is refused on a name that is taken, so no log
   replaces another.
3. Recorded: attached to the session, and noted as the batch's.
4. Its name on the server's side removed.

- A log that is in `blackbox/` already under its name or a counter of it (`<name>-2.bbl`), byte for byte, is kept
  once: the batch is given the one there. The same dump under another name is kept again.
- The bytes are compared as the log comes in. The take is a rename, so a writer that still holds a log open (a copy
  into a folder put there by hand) can change it after it was kept once.
- Two of a batch's logs that come to one file in `blackbox/` are both noted as the batch's.
- The second of them is not attached again: one the pilot took out of the session stays out.
- Another dump under a name that is taken gets a counter: `<name>-2.bbl`.
- Each log goes all the way in before the next is taken: one that is refused leaves the ones before it in.
- The data dir's filesystem needs hard links: `originals/` and `blackbox/` are on one filesystem.

## A log that takes too long to decode

In ingest the decode of one log has 15 minutes. A real log is done in about a minute. A file made of very many tiny
segments takes days, and the batch waits for its logs' decodes, with every batch behind it.

- Past the limit the decode is stopped, and the batch says so in the server's log.
- The log is kept in `blackbox/` and attached to the session, with no arms: nothing is matched to it.
- The cache holds a note in place of its arms. While the note is there, nothing decodes the log again by itself.
- An arm file the stopped decode left is not read: the note names no arms.
- The batch goes on and ends done.
- `acroscope arms <log> --force` decodes it by hand. `acroscope arms <log>` says that the decode was stopped.
- From a client that command runs on the server for an hour at most. A longer decode is run on the server itself.
- The limit is each log's own: a batch with several such logs waits for each in turn.

The limit is ingest's alone. The server's scan and the decode a session's page asks for have none, and they decode
every log the cache has no index of. They meet such a log:

- after the cache was cleared,
- after a new version of the index, which reads the old note as none,
- when the server was restarted before the limit had passed.

## A clip's fingerprint

What tells one recording from every other (#135): SHA-256 over the clip's size, its first MiB and its last MiB, as
the companion app works it out on the card. With it [the drop](drop.md#which-clips-the-server-has) tells a device
which clips the server has.

- It is taken from the server's own copy of the clip, before the clip is probed, rebuilt or compressed.
- It is kept in the database by the batch and the name the clip came under (the `fingerprints` table).
- It stays when the clip is deleted, when its bin is emptied and when its original goes after its 90 days.
- A copy put over a clip a run failed on has its own: the retry notes that one in place of the first.
- A clip a failed run had taken and left on the server's side keeps what was noted of it. The retry notes it only
  when nothing was: by then a rebuilt recording may lie under its name.
- A clip is taken in two steps, with the note between them: out of the inbox into the batch's `taking/`, and on into
  its `taken/` once the fingerprint is noted. A run that stops before the note leaves the clip in `taking/`, and
  the retry notes it there, over what was noted of a copy before it.
- A clip [prepared before its commit](#before-the-commit) is noted like any other: from the staged file at the
  commit, and from the file ingest takes. Never from its encode in `prep/`, nor from a recording as it was rebuilt.
- The clips held from before get theirs from the nightly housekeeping, each from its original or from the bin's
  copy as it came.
- A deleted clip's original is read where the bin keeps it, a clip of a [session deleted whole](bin.md#a-deleted-session) too.
- A recording that never finished and was too short to keep lies in the trash rebuilt: what came is gone, and it
  gets none from there.
- One of those brought back from the bin has the rebuild as its original. Held from before, it gets the rebuild's
  fingerprint from the housekeeping: that matches no clip on a card, so it frees nothing.

It is not the stamp a preparation knows its file by ([Before the commit](#before-the-commit)):

| | The fingerprint | The stamp |
|---|---|---|
| Made of | the clip's bytes: its size, its first MiB and its last | the file's inode, length and time of writing: nothing is read |
| The same | on the card, in the staging, in `originals/` | only while it is that very file on the server's disk |
| Tells | whether the server has a recording, to a device | which staged file a preparation is of, to ingest |
| Kept | in the database, for good | in `prep.json`, until the batch is done |

## A clip too short to keep

A clip shorter than 8.5 s is the DVR started and stopped on the ground. It is neither compressed nor numbered: it
goes into `trash/<today>/<session>/short/` as it came (a rebuilt recording that short, as rebuilt).
[The Bin](bin.md) brings one back.

That a clip is too short is [checked](#the-word-that-sets-a-clip-aside-is-checked) before it goes there.

## An unfinished recording

A clip ffprobe cannot read is rebuilt when it is a recording that never finished (#76): the goggles lost power, so
every frame is there and the index is not.

- `ingest/repair.py` copies the complete frames into a new file, at the DVR's frame rate.
- The frame rate is taken from the settings the DVR writes at the start of the file, and only when their picture
  size is the frames' and the audio between the frames, in whole chunks, keeps the same time. Otherwise it is not
  guessed, and the clip is [set aside](#an-unreadable-clip).
- The sound is left out: it has been silence so far.
- The clip's original is the file as it came off the card, so a recut rebuilds it again.

## An unreadable clip

A clip ffprobe cannot read, and that cannot be rebuilt, is set aside into `trash/<today>/<session>/broken/` with what
ffprobe said. It is kept 90 days, and the rest of the batch goes on.

A failure a retry may not meet again (the disk, the encoder, ffprobe killed, the rebuild's write) still
[fails the batch](#when-a-batch-fails).

### A clip the server could not look at

ffprobe's end is a word on the clip only when ffprobe got to look at it. None of these sets a clip aside:

| ffprobe's end | What it is |
|---|---|
| killed by a signal | the server's memory ran out, or the server was stopped |
| exit 126 to 159 | it never ran, or was killed behind a wrapper: the shell's and the loader's exits |
| an exit above 0 without a word | nothing said of the file |
| words of the server's own trouble, with any exit | its memory, its disk, its file handles, its threads, its right to read the file, a file or a mount that is gone |
| an end as if all were well, with no answer | it looked at nothing |

- The batch fails at that clip. Its error is `<clip>: the server could not look at it, which says nothing of the
  clip: it is kept, and the next try looks again (a clip that every try ends on like this may be damaged after
  all)`, and after it ffprobe's own words.
- That sentence stands first because a device is told the start of a long error only.
- Nothing goes into the bin. The clip waits on the server's side of the batch, and the retry looks at it again.
- The server does not say it has the clip: its [fingerprint](#a-clips-fingerprint) is answered as arriving.
- The clips before it in the batch are in. The ones after it wait in the inbox with it.
- The rebuild of an [unfinished recording](#an-unfinished-recording) is held to the same: its ffmpeg, and ffprobe's
  look at the rebuilt file.
- In doubt whether a failure is the clip's or the server's, the clip is not judged. A damaged clip can make ffprobe
  speak of memory (`Cannot allocate memory`: a count in its index read as a size), and then every try ends on it.
  Nothing takes such a clip out of its batch yet.

### The word that sets a clip aside is checked

ffprobe names the server's disk only when its first read fails. A read that fails after that comes out as a word on
the data (`moov atom not found`), or as an answer with a wrong length. So before a clip goes into the bin, as
[unreadable](#an-unreadable-clip) or as [too short](#a-clip-too-short-to-keep), that word is checked:

- The server reads the file whole. A disk that does not give the bytes fails the batch: `<clip>: Input/output error,
  as the server read the file whole`.
- ffprobe is asked a second time, with nothing kept of the first look. Two looks that say two things fail the batch:
  `<clip>: two looks at it said two things: too short (0.2 s), then kept (600.0 s)`.
- Either way the clip is one [the server could not look at](#a-clip-the-server-could-not-look-at): kept, not held,
  looked at again by the retry.
- A recording that is rebuilt is rebuilt a second time for this check.
- A clip that is kept is not checked this way: its length is ffprobe's one answer.

## Compression

- No-signal runs of 5 s or more are cut, with 1 s of padding. Static is a flat frame that changes like noise; a flat
  still picture such as dusk or a grey sky is kept.
- The encode is libx264, crf 23, a keyframe every 0.5 s.
- The result is verified against the kept stretches.
- The original is kept for 90 days after the compressed clip verified. `acroscope recut <session> <clip>` compresses
  a clip again from it (a cut that took real footage, or a mis-stamped frame rate): see the
  [CLI](cli.md#getting-clips-in).

## A wrong clock

A DVR that stamped the wrong frame rate (one wrote ~27 fps stamped 60) shows as the OSD's arm clock running off the
clip's, evenly through the clip. When it runs off that way by more than 5 %, in the original's time, the clip is
re-timed: the timestamps scaled, the audio dropped, the factor kept as the clip's `timescale`.

A cut inside an arm or one DVR stall is not a fast clock, and a clip whose OSD cannot be read stays as it is.

## Matching

- When the session has a log, each clip is automatched once it is in place: its arms to see while the next one
  compresses.
- At the end automatch plans the new clips whole and, when the batch brought a log, the session's clips without a
  match (a log may come after its clips).
- That replaces the early matches, except where they were changed by hand meanwhile.
- Each run is in the server's log: how many of its clips it matched, how it ended, and what automatch itself said.
- When the whole run fails, a clip it left with no match gets its early matches back, and the batch says it failed
  (`automatch` in its record, which the inbox shows).

How automatch works is in [Matching clips to arms](matching.md).

## Before the commit

A batch a device sends through [the drop](drop.md) is ingested at its commit, as ever. What ingest does to one file
that needs neither the session, a number nor the rest of the batch can be done while the batch is still arriving:
a log's decode, and a clip's look, encode and clock. Ingest then takes the result instead of doing the work.

The server's turn (every 20 s, after the batches that are complete) takes one staged file that is here whole and
has nothing prepared, and prepares it in a child. One file a turn; of a batch, its logs before its clips. After a
file was prepared the turn looks for complete batches again and goes on to the next file without the 20 s pause.

The turn takes the files of the lowest batch id first. An id begins with the time its device gave it: that is the
device's word for when the batch began, not when it arrived.

### A log

- Its arms are decoded into the cache under `prep/<device>/<batch>/<name>/`, with a `prep.json` that says which file
  they are of: the file's stamp, which is the file itself (its inode), its length and when it was last written.
- At the commit nothing changes for them. When ingest has given the log its name in `blackbox/` and recorded it
  ([A log's way in](#a-logs-way-in)), it takes the prepared arms if they are of that very file (the stamp is
  the same: a rename keeps all three, and so does a link) and the log kept its name. The batch's log line says
  `decoded ahead`, and no decode runs.
- Anything else is decoded as ever: a log sent again since, one filed under another name because `blackbox/` held
  another by that name, arms of another decoder version, a preparation that failed or was cut short.
- A dump that `blackbox/` holds already, byte for byte, is the log that is kept. That is another file than the one
  prepared, so its own arms stay and the prepared ones go.
- A log a run stopped on is taken by the retry, and what was prepared of it is still there for that.
- The cache's own index for a log's name counts first, prepared or not: where the cache already has one, nothing
  replaces it.
- A commit that comes while a log is being decoded moves the file away under the decoder. That decode is thrown
  away, and ingest decodes the log.

### A clip

- It is looked at as ingest looks at one: its length by ffprobe, the rebuild of a recording that never finished, or
  that it cannot be read and why.
- A clip that is kept (8.5 s or more) is compressed, and its clock is set right by the OSD's, exactly as in
  [a batch](#a-batch): the same two functions do it for both.
- The encode goes into `prep/<device>/<batch>/<name>/` in the data dir, beside the staging and one rename from
  `videos/`. Its `prep.json` carries the file's stamp, what the look found, the stretches kept, the codec, the
  lengths, the factor a clock was re-timed by, and how it was made.
- The OSD's reading is in the cache, as ever. Ingest carries it on to the clip's place in `videos/`, so automatch
  does not read the OSD again.
- At the commit ingest takes a clip out of the inbox and asks for what was prepared of that very file. It takes it
  when the stamp is the same and it was made as it would be made now: the same numbers of the cut, the
  encode and the clock, the same OSD layouts, the same `prepare.VERSION`.
- The record carries the encode's size too. Ingest takes an encode only when the file is that long: one that did
  not reach the disk whole (the host went down as it was written) is compressed again.
- A clip that is taken is not probed, rebuilt, compressed or read again. The batch's log line says
  `prepared ahead`, and its progress shows `prepared` for that clip.
- What the clock step found of such a clip (re-timed, and by how much) is said in the batch's log too, from the
  record.
- Whether a clip is too short is ingest's to say when it runs, from its own look: that word is not taken from what
  was prepared, as it sends a clip into the bin.
- A short clip that was rebuilt is rebuilt again by ingest (a second's work): no rebuild is kept ahead.
- That a clip cannot be read is never taken from what was prepared. ffprobe says so too when the server is short
  of memory or of file handles, so ingest looks at that clip itself.
- Anything else is done by ingest as ever: a clip sent again since, one prepared with other numbers or layouts, a
  preparation that failed or was cut short, a record whose encode is gone.

A commit that comes while a clip is being prepared costs nothing:

- The preparation works on a link of its own to the staged file, in its work folder. The commit and ingest move
  the other name; the bytes stay where they are read.
- The turn that started the preparation waits for it, then ingests the batch, which takes what was made.
- The link is why a work folder a preparation left when it was killed is cleared before anything else: the inbox
  takes no file that has two names. A server that starts clears every one, and ingest clears a batch's before it
  looks at the batch's files.

### What it is, and is not

What was prepared is a cache and nothing more:

- No row is written, nothing in the library is touched, and the staged file's bytes are only read.
- A staged clip has a second name while it is prepared (the link above); a staged log has none.
- A log's record is written before the prepared arms are looked for. Whatever goes wrong with taking or clearing
  what was prepared is a line in the batch's log, and the batch goes on as without it.
- A batch comes out the same with or without it: its clips' rows, cuts, clocks and numbers, what went to the trash
  and why, its record, its logs' index and arms.
- Its log says the same too, with the one line more for each clip that was prepared.
- There are two differences, both in the cache's own folder and neither in a record.
- Arms that are taken replace what an earlier decode that was cut short left in the slot. A decode writes over it
  and leaves the rest.
- Two logs of one batch whose names differ only in their ending's case (`X.BBL`, `X.bbl`) share a slot of the arms
  cache. Without preparing it holds the arms of the one ingest decodes first; with only the other prepared, that
  one's.
- It goes with what it was prepared for: a file taken back, a batch dropped after its 7 days, a device revoked, and
  at the end of the batch's ingest. A batch that fails keeps it for its retry. The daily housekeeping removes what
  is left for a batch that is neither staged nor in the inbox.
- A batch put into the inbox [by hand](#by-hand) has nothing prepared: only what a device stages is.

What bounds it:

- **Time.** A log's decode may take 5 minutes, a clip's preparation 35 (`server.jobs.PREPARE_TIMEOUT`,
  `PREPARE_CLIP_TIMEOUT`). The turn waits for it, and so does every batch, so a child still running then is
  stopped, with the ffmpeg it started.
- The child has a temp folder of its own, which goes when the child has: one that is stopped tidies nothing up.
- A clip's limit is past the two tries of 15 minutes the no-signal analysis gives itself, so an analysis that
  hangs ends by itself and says why.
- **One try.** A preparation that failed, was stopped or ended badly is noted in the file's `prep.json`, and that
  file is not tried again, also not by a server started later. A child that left nothing at all is not started
  again by the same server. Ingest does the work in every one of these cases. The server's log says why a
  preparation failed.
- A preparation that was done when its child was stopped or ended badly stands: the record and what was made
  were in place by then.
- **Room for a log.** What is decoded of a log is some four times its size, on the cache's disk, which the drop's
  quota does not see. No log is prepared while that disk has less than `ACROSCOPE_PREP_MIN_FREE` free (1 GB).
- **Room for a clip.** A clip's encode and its rebuild are on the data's disk, each smaller than the clip. No clip
  is prepared unless its own size is spare there, beyond what the drop keeps free (`ACROSCOPE_DROP_MIN_FREE`) and
  what the declared files still to come will take.
- A recording that never finished has its rebuild on the disk while that is compressed: twice the clip in all. The
  child asks for the clip's size again once it is rebuilt, and holds the clip back when that is not there.
- The turn cannot know a clip will be rebuilt. The child says so by an exit of its own (76), and for that clip the
  turn asks twice the clip's size from then on, so the rebuild is not made again turn after turn for nothing.
- **Prepared clips are given back for an upload.** When the drop has no room for a file a device declares, it
  removes the encodes of clips that were prepared, as many as that file needs, before it says it is full: the
  highest batch id first, and in a batch the last name.
- Only the encode goes. The record stays and says the clip was prepared, so no server prepares it again only to
  give it back again.
- Ingest finds no encode for such a clip and compresses it at the commit.
- The server's log says which clip gave way, and for which file.
- A declaration is enough for it: no byte of the file need have come, and taking the file back brings nothing
  back.
- Nothing is given back for a file that would not fit even then.
- A preparation that is still running is not given back: only what is finished.
- A preparation that failed keeps its note, and a short clip its look: neither holds an encode.
- The server's log says so, once, when it holds a file back for room. The file is prepared when there is room
  again. A log held back holds no clip back, nor a clip a log.
- A clip held back holds back the clips after it, a smaller one too: what is prepared takes room the upload may
  need.
- **Held back is not failed.** The child asks for room too and says by its exit (75) that it was held back.
  Nothing is noted with the file, and the turn starts it again.
- Whether a file was held back is the child's exit alone. After a child that ended well the disk may be short for
  that child's own work, and the file is one prepared.
- A disk that fills under the work is held back the same way: what was written goes, and the exit is the same.
- ffmpeg says a full disk by its own exit. A clip's failure met while the data's disk is short of the clip's room
  is taken for the disk's, and the clip is held back.
- After a child that was held back the turn rests its 20 s before it looks again.
- **A log's size.** A log over 64 MB (`server.jobs.PREPARE_MAX`) is not decoded ahead. At the decoder's rate (a
  16 MB flash dump takes half a minute) a much longer one would not be done within the 5 minutes: it would hold the
  turn for them and be thrown away. The server's log says so once, and ingest decodes the log at the commit.
- **Memory.** The decoder holds a whole log in memory, so the ceiling on a log's size bounds that as well.
- The command run by hand has no ceiling: the ceiling is there for the turn's time.
- **No limit on a clip's size** beyond its time and its room: ingest has none on what it compresses either.
- A clip that needs longer than its limit costs the turn that time and saves nothing: it is noted with the file,
  and ingest compresses it at the commit.
- **A preparation that is running is not stopped** when its file is taken back, its batch is dropped after its 7
  days or its device is revoked. It ends by itself or at its limit, and what it made is removed: it is nobody's.
- The turn waits for it meanwhile: one file's limit at most, for work that is thrown away.
- **A switch.** `ACROSCOPE_PREP_CLIPS=0` leaves the clips to ingest. Logs are still decoded ahead.
- With the switch off, a clip prepared before it was set is not taken either: ingest compresses it, and what was
  prepared goes with its batch.

What it rests on:

- The stamp tells two files apart by the file system's own word: another inode, or another time of writing.
- A freed inode is handed straight back as a rule (ext4 does), so for a file taken back and sent again it is the
  time of writing that tells.
- A file system that keeps its times to the second as well could give two files of one length the same stamp.
- A clip's work folder is on the file system the staging is on: a link does not cross to another. Where it cannot
  be made, the preparation fails and ingest does the work.
- A change to how a clip is looked at, cut, compressed or clocked that is not one of the numbers in the record
  (`prepare._made`) takes `prepare.VERSION` up. Otherwise a clip prepared before a deploy and committed after it
  is taken as the code before made it.
- The cache is readable through `GET /api/file` by exact path, like the rest of it. So are a staged log's arms once
  they are prepared, before its commit. A clip's encode is in the data dir, which that route does not serve.

`acroscope prepare <device> <batch> <name>` is the child the turn runs.

- In the server's log a file's preparation is one line when it starts, and one more when it failed, was stopped or
  was held back for room.
- Run by hand on a terminal, the command says what the work says of itself: each arm of a log as it is decoded, a
  clip's steps.

## When a batch fails

- A failed batch stays in `inbox/` with its error shown. An error carries ffmpeg's or ffprobe's own words.
- It is not tried again by itself. Once what failed is put right, **retry** on its row in the player's inbox tab
  tries it again.
- `acroscope ingest <batch>` tries it again too, at once, where the server runs: with the image that is
  `docker compose exec acroscope acroscope ingest <batch>`.
- A batch picks its clip numbers when it starts. One run by hand and one the server starts beside it could give
  two clips of a day the same number.
- A retry does not import a clip or a log twice, and keeps the failure it answers (`retried`, which the inbox shows).
- A run that stops on a log (the server dies, the database refuses the record) leaves the log on the server's side of
  the batch, with its name in `blackbox/` when it got that far. The retry finds it there as the very same file,
  records it and decodes it.
- A log put there again before the retry is met after the one the run stopped on: the same dump is kept once, another
  dump under its name is kept beside it.
- Both reads of a log put there again are the batch's, in its record. The second is noted under
  `<name>/<its name in blackbox/>`: no file in the inbox has a `/` in its name.
- A log the run recorded is not recorded again. One the pilot took out of the session before the retry stays out.
- A retry files what is left under the session the batch is in by then, merged or renamed since: once a batch has a
  session, its sidecar no longer names it.
- A batch a stopped server left running (a redeploy mid-ingest) is failed at the next start, so it can be retried.
- A batch is said done while its folder and its marker are still in the inbox. A run that fails on that last write
  leaves both, so the retry finds the batch, has nothing left to take, and says done.
- A done batch's folder is cleared out of the inbox after that. One that cannot be cleared is said in the log and
  stays: the batch is done all the same, and no run takes it up again.

## The batch's record

A batch's record (the inbox, `acroscope inbox`, a device's status) is what it brought over all its runs, as it stands
now:

- **its clips**, by their names in the session they are in now: a move, a merge or a rename takes them along;
- **its session**, where most of its clips are; with no clip left, its own while a log of it is attached there, else
  where most of its logs are;
- **its place**, that session's, when it has one: a key of a date and an id says nothing, so a list says the day
  and the place;
- **its logs** still attached.

And, by the names they came in under:

| Key | The clips |
|---|---|
| `gone` | deleted since |
| `short` | too short to keep |
| `broken` | set aside as unreadable |
| `repaired` | rebuilt from a recording that never finished |

`automatch` is there when the batch's last automatch failed: its exit code.

Beside its `result`, a batch carries its times:

| Key | When |
|---|---|
| `committed_at` | a device committed the batch through [the drop](drop.md#an-upload-in-the-inbox); a batch put there [by hand](#by-hand) has none |
| `started_at` | ingest began with it, the last time |
| `finished_at` | ingest was done with it, or failed in it; a batch failed by a restart of the server keeps the time it had |

From `committed_at` to `finished_at` is what the batch waited and what ingest took.
