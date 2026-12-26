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

1. **The date and the session** come from the sidecar. An unnamed batch goes to `<date>-unsorted`.
   - The date is the first real `YYYY-MM-DD` day of: the sidecar's `date`, its `imported_at`, the folder's time.
   - A date written in another script's digits is no date.
2. **The logs go first**: moved to `blackbox/`, attached to the session and decoded beside the encodes. A clip that
   fails no longer keeps its log out. See [A log's way in](#a-logs-way-in).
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

## A log's way in

1. Taken out of the inbox to the server's side of the batch, `originals/.ingest/<batch>/logs/`.
2. Linked into `blackbox/` under the name it gets there. A link is refused on a name that is taken, so no log
   replaces another.
3. Recorded: attached to the session, and noted as the batch's.
4. Its name on the server's side removed.

- A log that is in `blackbox/` already under its name or a counter of it (`<name>-2.bbl`), byte for byte, is kept
  once: the batch is given the one there. The same dump under another name is kept again.
- The bytes are compared as the log comes in. The take renames the push user's own file, so a writer they kept
  open across it can still change a log after it was kept once.
- Two of a batch's logs that come to one file in `blackbox/` are both noted as the batch's.
- The second of them is not attached again: one the pilot took out of the session stays out.
- Another dump under a name that is taken gets a counter: `<name>-2.bbl`.
- Each log goes all the way in before the next is taken: one that is refused leaves the ones before it in.
- The data dir's filesystem needs hard links: `originals/` and `blackbox/` are on one filesystem.

## A clip's fingerprint

What tells one recording from every other (#135): SHA-256 over the clip's size, its first MiB and its last MiB, as
the companion app works it out on the card. With it [the drop](drop.md#which-clips-the-server-has) tells a device
which clips the server has.

- It is taken from the server's own copy of the clip, before the clip is probed, rebuilt or compressed.
- It is kept in the database by the batch and the name the clip came under (the `fingerprints` table).
- It stays when the clip is deleted, when its bin is emptied and when its original goes after its 90 days.
- A copy pushed over a clip a run failed on has its own: the retry notes that one in place of the first.
- The clips held from before get theirs from the nightly housekeeping, each from its original or from the bin's
  copy as it came.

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

## When a batch fails

- A failed batch stays in `inbox/` with its error shown. An error carries ffmpeg's or ffprobe's own words.
- A retry does not import a clip or a log twice, and keeps the failure it answers (`retried`, which the inbox shows).
- A run that stops on a log (the server dies, the database refuses the record) leaves the log on the server's side of
  the batch, with its name in `blackbox/` when it got that far. The retry finds it there as the very same file,
  records it and decodes it.
- A log pushed again before the retry is met after the one the run stopped on: the same dump is kept once, another
  dump under its name is kept beside it.
- Both reads of a log pushed again are the batch's, in its record. The second is noted under
  `<name>/<its name in blackbox/>`: no file in the inbox has a `/` in its name.
- A log the run recorded is not recorded again. One the pilot took out of the session before the retry stays out.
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
