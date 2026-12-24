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
| `import.json` | optional, the sidecar: `{date, session, imported_at, host}` |
| `.done` | the marker, written last: with it the batch is complete. Optionally a manifest, `{"files": {name: size}}` |

A batch gets there from the laptop's import script, or from a paired device through [the drop](drop.md).

## What happens to a batch

1. **The date and the session** come from the sidecar, else from the import time. An unnamed batch goes to
   `<date>-unsorted`.
2. **The logs go first**: moved to `blackbox/`, attached to the session and decoded beside the encodes. A clip that
   fails no longer keeps its log out.
3. **Each clip is sorted.** One shorter than 8.5 s is [too short to keep](#a-clip-too-short-to-keep). One ffprobe
   cannot read is [rebuilt](#an-unfinished-recording) when it is a recording that never finished, else
   [set aside](#an-unreadable-clip). The other clips go on.
4. **Numbered** `<date>_NNN`, continuing the day's sequence over all its sessions, in card order.
5. **Compressed**, the no-signal stretches cut, and verified against the kept stretches: see
   [Compression](#compression).
6. **Re-timed** when the DVR stamped the wrong frame rate: see [A wrong clock](#a-wrong-clock).
7. **Matched** to the arms in the log: see [Matching](#matching).

The session comes with the first clip or log kept, its folders with the first clip: a batch of short clips makes
none, nor does one whose clips all failed to encode.

## A clip too short to keep

A clip shorter than 8.5 s is the DVR started and stopped on the ground. It is neither compressed nor numbered: it
goes into `trash/<today>/<session>/short/` as it came (a rebuilt recording that short, as rebuilt).
[The Bin](bin.md) brings one back.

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

The server's turn (every 20 s, after the batches that are complete) takes the oldest staged file that is here whole
and has nothing prepared, and prepares it in a child. One file a turn; of a batch, its logs before its clips. After
a file was prepared the turn looks for complete batches again and goes on to the next file without the 20 s pause.

### A log

- Its arms are decoded into the cache under `prep/<device>/<batch>/<name>/`, with a `prep.json` that says which file
  they are of: its fingerprint, which is the file itself (its inode), its length and when it was last written.
- At the commit nothing changes for them. When ingest has moved the log to `blackbox/`, it takes the prepared arms
  if they are of that very file (the fingerprint is the same: a rename keeps all three) and the log kept its name.
  The batch's log line says `decoded ahead`, and no decode runs.
- Anything else is decoded as ever: a log sent again since, one filed under another name because `blackbox/` held
  another by that name, arms of another decoder version, a preparation that failed or was cut short.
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
  `videos/`. Its `prep.json` carries the fingerprint, what the look found, the stretches kept, the codec, the
  lengths, the factor a clock was re-timed by, and how it was made.
- The OSD's reading is in the cache, as ever. Ingest carries it on to the clip's place in `videos/`, so automatch
  does not read the OSD again.
- At the commit ingest takes a clip out of the inbox and asks for what was prepared of that very file. It takes it
  when the fingerprint is the same and it was made as it would be made now: the same numbers of the cut, the
  encode and the clock, the same OSD layouts, the same `prepare.VERSION`.
- A clip that is taken is not probed, rebuilt, compressed or read again. The batch's log line says
  `prepared ahead`, and its progress shows `prepared` for that clip.
- Whether a clip is too short is ingest's to say when it runs. A short clip that was rebuilt is rebuilt again by
  ingest (a second's work): no rebuild is kept ahead.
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

- No row is written, nothing in the library is touched, and the staged file is only read.
- A log's record is written before the prepared arms are looked for. Whatever goes wrong with taking or clearing
  what was prepared is a line in the batch's log, and the batch goes on as without it.
- A batch comes out the same with or without it: its clips' rows, cuts, clocks and numbers, what went to the trash
  and why, its record, its logs' index and arms.
- One difference is in the cache's own folder: arms that are taken replace what an earlier decode that was cut
  short left there, where a decode writes over it and leaves the rest.
- It goes with what it was prepared for: a file taken back, a batch dropped after its 7 days, a device revoked, and
  at the end of the batch's ingest. A batch that fails keeps it for its retry. The daily housekeeping removes what
  is left for a batch that is neither staged nor in the inbox.
- A pushed batch (the laptop's) has nothing prepared: the inbox is the push user's ground.

What bounds it:

- **Time.** A log's decode may take 5 minutes, a clip's preparation 30 (`server.jobs.PREPARE_TIMEOUT`,
  `PREPARE_CLIP_TIMEOUT`). The turn waits for it, and so does every batch, so a child still running then is
  stopped, with the ffmpeg it started.
- **One try.** A preparation that failed, was stopped or ended badly is noted in the file's `prep.json`, and that
  file is not tried again, also not by a server started later. A child that left nothing at all is not started
  again by the same server. Ingest does the work in every one of these cases. The server's log says why a
  preparation failed.
- **Room for a log.** What is decoded of a log is some four times its size, on the cache's disk, which the drop's
  quota does not see. No log is prepared while that disk has less than `ACROSCOPE_PREP_MIN_FREE` free (1 GB).
- **Room for a clip.** A clip's encode and its rebuild are on the data's disk, each smaller than the clip. No clip
  is prepared unless its own size is spare there, beyond what the drop keeps free (`ACROSCOPE_DROP_MIN_FREE`) and
  what the declared files still to come will take.
- The server's log says so, once, when it holds a file back for room. The file is prepared when there is room
  again. A log held back holds no clip back, nor a clip a log.
- A clip held back holds back the clips after it, a smaller one too: what is prepared takes room the upload may
  need.
- **No limit on a file's size** beyond those: ingest has none on what it decodes or compresses either.
- **A switch.** `ACROSCOPE_PREP_CLIPS=0` leaves the clips to ingest. Logs are still decoded ahead.

What it rests on:

- The fingerprint tells two files apart by the file system's own word: another inode, or another time of writing.
  A file system that hands a freed inode straight back and keeps its times to the second could give two files of
  one length the same fingerprint.
- A clip's work folder is on the file system the staging is on: a link does not cross to another. Where it cannot
  be made, the preparation fails and ingest does the work.
- A change to how a clip is looked at, cut, compressed or clocked that is not one of the numbers in the record
  (`prepare._made`) takes `prepare.VERSION` up. Otherwise a clip prepared before a deploy and committed after it
  is taken as the code before made it.
- The cache is readable through `GET /api/file` by exact path, like the rest of it. So are a staged log's arms once
  they are prepared, before its commit. A clip's encode is in the data dir, which that route does not serve.

`acroscope prepare <device> <batch> <name>` is the child the turn runs.

## When a batch fails

- A failed batch stays in `inbox/` with its error shown. An error carries ffmpeg's or ffprobe's own words.
- A retry does not import a clip or a log twice, and keeps the failure it answers (`retried`, which the inbox shows).
- A retry files what is left under the session the batch is in by then, merged or renamed since: once a batch has a
  session, its sidecar no longer names it.
- A batch a stopped server left running (a redeploy mid-ingest) is failed at the next start, so it can be retried.

## The batch's record

A batch's record (the inbox, `acroscope inbox`, a device's status) is what it brought over all its runs, as it stands
now:

- **its clips**, by their names in the session they are in now: a move, a merge or a rename takes them along;
- **its session**, where most of its clips are; with no clip left, its own while a log of it is attached there, else
  where most of its logs are;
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
| `committed_at` | a device committed the batch through [the drop](drop.md#an-upload-in-the-inbox); a pushed batch has none |
| `started_at` | ingest began with it, the last time |
| `finished_at` | ingest was done with it, or failed in it; a batch failed by a restart of the server keeps the time it had |

From `committed_at` to `finished_at` is what the batch waited and what ingest took.
