# The Bin

The Bin is every clip in `trash/`: the ones deleted, and the ones [ingest](ingest.md) set aside. The configuration
page's **bin** tab and `acroscope bin` list them, and bring one back. The code is `acroscope/ingest/trash.py`.

A session deleted whole waits there too: see [A deleted session](#a-deleted-session).

## What is in it

| What | Why, as the bin says it | Stays | Comes back |
|---|---|---|---|
| a clip deleted (the player's 🗑, `acroscope session delete`) | deleted, with how many moments and matches | 7 days | as it went |
| a session deleted (the picker's **delete…**, `acroscope session delete-session`) | session deleted, with how many clips, logs, moments and matches | 7 days | whole, as it went |
| a clip too short to keep | its length and its batch | 7 days | the way its batch would have brought it |
| an unreadable clip | what ffprobe said, and its batch | 90 days | no: nothing plays it or brings it back |

The list is the newest first. Each clip also has its size, the session it comes back to and the days it has left.

On disk it is `trash/<date>/<session>/`: a deleted clip and its original, under `short/` the clips too short to keep
and under `broken/` the unreadable ones, both by the names they came in under. A day's folder goes after 7 days, its
`broken/` after 90: the phone frees the card once a batch is done, so that can be the only copy.
Only a folder named by a real day, written `YYYY-MM-DD`, is one of the bin's days; anything else in `trash/` is left
alone.

A clip is unreadable only by what ffprobe said of the clip itself. One the server
[could not look at](ingest.md#a-clip-the-server-could-not-look-at) (ffprobe killed or never started, the server's
memory or disk in its words) is not in the bin: it stays in its batch, which fails.

Both words that bring a clip here from ingest, unreadable and too short, are
[checked](ingest.md#the-word-that-sets-a-clip-aside-is-checked) first.

A session deleted whole adds two folders there: `blackbox/` for its own logs, and `rest/` for what else its folders
held.

A clip is named by an id made from its place in `trash/`, never by a path.

## Playing a clip

▶ plays it. A clip too short to keep is MJPEG as the DVR wrote it: the page gets an H.264 copy, made once in the cache
for the file at that place.

## Bringing a clip back

**Bring back** (`acroscope bin restore <id> [--to <session>]`) asks a clip back, and the server brings it in on its
own turn, the one that runs the batches (`acroscope bin restore --now` in a child, before the batches). A batch picks
its numbers when it starts and records them as it goes, so a clip numbered beside it could take one of them.

- Until then the bin says "coming back".
- A failure is said on the clip in the bin's own words (the server's log has the detail), and the clip waits to be
  asked again.
- It is all or nothing: a failure on the way puts back what moved and leaves the clip in the bin as it was.

### A deleted clip

It comes back as it went:

- its file and its original back in place;
- its name, fields, matches, moments and their shares as they were: the database keeps them while the clip is in the
  bin;
- a moment id the session gave away meanwhile gets the next free one;
- a match on a log the session no longer has stays out;
- a number the day gave away meanwhile becomes the next in its day;
- a rename or a merge since takes its way back along. A session gone otherwise is named when the clip is asked back
  (`--to`).

A clip deleted before the bin kept its rows comes back bare, numbered next in its day. Its original is kept with no
end date: how long it was to stay is not known.

### A clip too short to keep

It comes back the way its batch would have brought it:

- compressed, its original kept;
- numbered next in its day, not between the clips flown around it;
- its batch's clip from then on;
- into the session its batch is in, made if the batch made none:
  - a session it makes says what its batch said of it, the place, the tags and the note;
  - a session that is there keeps what it has.

## A deleted session

**delete…** in the picker's form (`acroscope session delete-session <session>`, `DELETE /api/session/<s>`) deletes a
session whole. Nothing of it is lost for 7 days.

### What goes, and what stays

| Of the session | Where it goes |
|---|---|
| its clips and their originals | `trash/<date>/<session>/`, like any deleted clip |
| a log no other session has | `trash/<date>/<session>/blackbox/` |
| a log another session has too | it stays in `blackbox/`, and only this session lets go of it |
| what else its folders held | `trash/<date>/<session>/rest/` |
| its row (place, tags, note, date), its logs' order, its matches and moments | the database keeps them while it is in the bin |
| a share of one of its moments | the link stays up, as it does for a deleted clip |
| its clips' fingerprints | they stay in the database for good: the drop still says [`have`](drop.md#which-clips-the-server-has) for a clip of it, in the bin, emptied or brought back |

- Its folders in `videos/` and `originals/` go, so a scan does not make it again.
- The CLI wants `--yes` when moments or matches go with it. The picker asks, and says how many.
- It is all or nothing: a failure on the way puts back what moved, and the session stays as it was.

It is refused, and nothing moves:

- while a batch is being brought into the session;
- while the bin holds a session by that name deleted the same day (bring that one back, or wait a day).

### In the bin

A deleted session is one entry, with its clips under it.

- The entry says when it went, how many clips and logs come back with it, how many moments and matches, and all it
  holds in the trash.
- On the bin tab its clips are folded under it until ▸ shows them.
- A clip of it is played like any other. The session itself is not played.
- A session keyed by a date and an id is said by its day and its place, as everywhere; `acroscope bin` says the place
  beside the key.

### Bringing it back

**Bring back** on the session's entry asks it back whole, for the server's turn like a clip.

- Its clips, their originals, its logs and what else its folders held go back in place.
- Its row, its logs' order, its matches, its moments and their shares are as they were.
- `--to <session>` brings it back under another name. A name that is no session yet is made, with the date its name
  begins with.
- Nothing is written over. A file in the way (a log by that name in `blackbox/`, a clip in the session's folder)
  leaves the session in the bin, and the entry says which.

When a session by its name is there again, it comes back into that one:

- the session that is there keeps its place, and gets the deleted one's when it has none;
- the tags are both sessions' tags;
- the notes are joined;
- its logs come after the ones that are there;
- a log either of them has attached is attached, whichever of them took it out by hand;
- a clip's number and a moment's id that were given away meanwhile become the next free ones.

A clip of it can come back alone (**bring back** on the clip, `acroscope bin restore <clip's id> --to <session>`):

- it goes into a session there is, with its matches and moments, as a deleted clip does;
- the session's entry then holds one clip less, and still comes back with the rest;
- while the session itself is coming back, its clips come with it and have no button of their own.

## Housekeeping

A deleted session's entry goes after its 7 days, with or without files in the trash.

Housekeeping forgets the rows and the copies of what the trash let go. The encode of a clip on its way back sits in
`originals/.bin/<run>/` until it is in place; one that a run that died left there is cleared after a day.
