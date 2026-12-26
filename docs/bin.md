# The Bin

The Bin is every clip in `trash/`: the ones deleted, and the ones [ingest](ingest.md) set aside. The configuration
page's **bin** tab and `acroscope bin` list them, and bring one back. The code is `acroscope/ingest/trash.py`.

## What is in it

| The clip | Why, as the bin says it | Stays | Comes back |
|---|---|---|---|
| deleted (the player's 🗑, `acroscope session delete`) | deleted, with how many moments and matches | 7 days | as it went |
| too short to keep | its length and its batch | 7 days | the way its batch would have brought it |
| unreadable | what ffprobe said, and its batch | 90 days | no: nothing plays it or brings it back |

The list is the newest first. Each clip also has its size, the session it comes back to and the days it has left.

On disk it is `trash/<date>/<session>/`: a deleted clip and its original, under `short/` the clips too short to keep
and under `broken/` the unreadable ones, both by the names they came in under. A day's folder goes after 7 days, its
`broken/` after 90: the phone frees the card once a batch is done, so that can be the only copy.
Only a folder named by a real day, written `YYYY-MM-DD`, is one of the bin's days; anything else in `trash/` is left
alone.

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

## Housekeeping

Housekeeping forgets the rows and the copies of what the trash let go. The encode of a clip on its way back sits in
`originals/.bin/<run>/` until it is in place; one that a run that died left there is cleared after a day.
