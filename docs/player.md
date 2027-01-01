# The player and the configuration page

`acroscope serve` on the box that holds the data; open `http://127.0.0.1:8070/` in Chrome there, or
`http://<host>:8070/` from another machine once the server is [opened to it](access.md). Pick a session, pick a
clip, play.

A server with a token asks for it once, on a page of its own, and the browser keeps it
([In a browser](access.md#in-a-browser)).
It is one shared token: there are no accounts.

![The player: a session's clips with their matched arms, the log under the video, the live readout, tags and moments](player.png)

## What is on the screen

- **The strip** under the video shows the moments, the suggested untagged events (hollow), the arm coverage and the
  throttle.
- **A suggestion is hidden once it is saved**: by a moment of its tag that covers it, or that is the nearest to it
  within a second. The next trick of the same kind stays suggested, however close it follows.
- **A flip and a power loop** hide each other's suggestion when one covers the other: it is one turn, which you
  and the detector can name differently. Other tags do not: an orbit in a longer moment stays suggested.
- **The readout** shows arm time, throttle, tilt and vbat at the playhead.
- **The virtual sticks**, over the picture where a log covers it, show the log's sticks (Mode 2: throttle and yaw
  left, pitch and roll right), each dragging its last 0.8 s behind it.
- **⤴ on a moment** opens the share panel under the video: see [Sharing a trick](sharing.md#in-the-player).

## Picking a session

The button in the header says the session on screen: its day (with the year, when that is not this one), its place
and its tags. On a phone it says the day and the place. It opens the picker.

![The session picker: the year as a strip, the month as a calendar with a dot a session, the month's sessions beside it](picker.png)

- **The calendar** shows a month, Monday first. A dot is a session, in its place's colour; a grey one is a session
  without a place. Three dots are three sessions or more.
- **‹ and ›** turn the month, and so do ← and → while the picker is open.
- **The strip above the calendar** is the year, a square a day in its place's colour. A square turns the calendar to
  its month and marks its session. A month's letter under the strip turns to that month. A press in the gap between
  two squares is a press on the square beside it.
- **The list** is the month's sessions, newest first. On a phone it is under the calendar.
- **A day** on the calendar marks its session in the list and brings the row into view. Pressed again it goes to the
  day's next session. Nothing is opened by that.
- **A row** opens its session and closes the picker.
- **Escape**, the button again or a press beside the picker closes it without opening anything. In a field of a
  session's form the first Escape leaves the field.
- The player's keys wait while the picker is open.
- The list is asked from the server again each time the picker opens. When none comes, the picker says so and keeps
  the one it had.

On a phone:

![The session picker on a phone: the calendar, the chips in a row, the list under them](picker-phone.png)

A row says, of its session:

| Part | What it is |
|---|---|
| the day | the weekday and the day of the month |
| the place | where it was flown; for a session without a place, what its key says after the date |
| the tags | what the outing was |
| the counts | clips, flights, time in the air, the crafts flown |
| the moments | how many of each tag |
| the note | its first line |

**The chips** under the calendar are the places and the tags, each with the number of sessions that have it:

- A chip narrows the list to those sessions over all months, under a heading a month.
- The calendar keeps its month and dims the dots that do not fit.
- A place and a tag together narrow to the sessions that have both.
- The chip pressed again takes the filter off.

### Editing a session

✎ on a row turns it into a form:

| Field | What it sets |
|---|---|
| place | where it was flown: one of the pilot's places, or a new one by typing it |
| tags | what the outing was, with commas between; the tags other sessions have are chips to press |
| note | free text |
| date | the session's day; another day renames the session, since its key begins with its date |

- **save**, or enter in a field, stores what was changed. What the server refuses is said in the form, and nothing is
  stored. What another tab changed in the other fields meanwhile stays.
- **cancel** leaves the session as it was.
- **rename or merge…** asks for the session's key. An existing session's key merges this one into it.
- **delete…** asks, saying what goes with the session, and puts it whole into the configuration page's **bin** for 7
  days (see [A deleted session](bin.md#a-deleted-session)). Deleting the session on screen opens another.
- The calendar, the chips and the other rows wait while the form is open. On a phone the form has the picker to
  itself.

What a place and a tag are, and what the counts are counted from, is in
[What a session says of itself](data.md#what-a-session-says-of-itself).

## A phone on its side

A phone held sideways (a screen wider than tall, and at most 520 px tall) gets a layout of its own.

![The player on a phone on its side: the lists in a column at the left, the picture, the strip and the readout in the middle, the buttons in a rail at the right](player-on-its-side.png)

| Where | What is there |
|---|---|
| the left edge | a column: the session's button and ⚙, the five tabs, the tags that filter (on moments and suggested), the open tab's list |
| the middle | the picture as tall as the screen lets it, the strip and the readout under it at its width |
| the right edge | a rail of the seven buttons: sticks, loop, in, out, tag, ◀◀, ▶▶ |

- Turning the phone lays the same page out anew. The clip stays where it was, and the open tab, a form or the picker
  stay open.
- The status line is written at the end of the readout's line.
- A moment's four buttons show on the moment that is on, and on no other row.
- A moment's form and the share panel take the column's place, so the picture and the strip stay in sight.
- A moment's form opens without the keyboard. A tap on the title brings it.
- A question (a clip's new session, a name) is asked over the top of the picture.
- The picker has the whole screen: the month under the session's button, the year across the top, the month's
  sessions under the year, the chips in a row under the month. The session's button closes it.
- A session's form is alone beside the column, in the upper half of the screen.
- The header stays: a drag up does not hide it.
- Pull to refresh starts on the header and is as long as it is upright.
- A swipe on the picture turns to the next or the previous clip.

A taller screen (a tablet) and a desktop window keep their own layouts.

## Keys

| Key | What it does |
|---|---|
| space | play, pause |
| ← → | 2 s back or on; with shift 10 s |
| `,` `.` | a frame back or on |
| `i` `o` | the in and the out point |
| `t` | tag from in to out |
| `n` `p` | the next, the previous moment |
| `l` | loop the current moment, on or off. The loop goes along to the next moment you jump to; a jump to a spot outside the moment ends it |
| `s` | the virtual sticks on, off |

## The tabs

**Clips** is the session's clips. A clip deleted with 🗑 waits in the configuration page's **bin** for 7 days (see
[The Bin](bin.md)).

**Logs** lists a session's logs by power cycle, each arm with the clip that covers it.

- 🎯 on top runs automatch on the session's clips without a match (a log that came after its clips). Matches made by
  hand are left alone.
- ⤓ on a log downloads the .bbl (for Blackbox Explorer).
- ⇄ moves it to another session.
- 🗑 takes it out of this one: its matches here are deleted, the file stays. A log taken out of a session stays out:
  the refresh attaches a session's same-date logs only when it has none, and never one taken out by hand.

Deep log reading stays in the Betaflight App's blackbox viewer.

**Inbox** shows the batches and what became of them (see [Ingest](ingest.md#the-batchs-record)).

A session keyed by a date and an id is said by its day and its place (`2026-10-04 · park`): in the inbox, and in the
questions that move or take out a clip or a log, rename a session or merge one, which take those words for it. The
second session of one day and place is `2026-10-04 · park (2)`, and one without a place `2026-10-04 · no place`.

A batch a device is still uploading is in the inbox too, before its commit (see
[The drop](drop.md#an-upload-in-the-inbox)):

- the device it comes from, and the session its sidecar plans;
- the files whole of the files declared, the bytes here of the bytes declared, and the file arriving;
- when nothing arrives: for how long nothing came, and from a day on, when the batch is dropped.

## Older clips

Chrome on Linux has no HEVC decoder: clips before the H.264 switch need `acroscope transcode <session>` (proxies in
the cache; `--replace` rewrites the files in the data dir).

## The configuration page

`/config` (the ⚙ in the player's header) is where the pilot sets what the log cannot say, over the shipped tricks. It
has six tabs:

| Tab | What it holds | More |
|---|---|---|
| **tags** | the moments' tags and their categories; the places | below |
| **shares** | what is published on a secret link | [Sharing a trick](sharing.md) |
| **detection** | the tricks and the parameters that judge them | below, and [Tricks](tricks.md) |
| **osd** | the OSD profiles, checked on a frame of a clip | [OSD profiles](osd-profiles.md) |
| **devices** | what may upload through the drop: pair one and read its code, once; revoke one | [The drop](drop.md) |
| **bin** | the clips in the server's trash: ▶ plays one, **bring back** asks it back; a deleted session is one line, its clips folded under it | [The Bin](bin.md) |

Under every tab, a line says which build the server is: its version, and the start of its commit when the build
knows it (see [Which build is running](releases.md#which-build-is-running)).

Under that, a second line says when the server is open: other machines reach it and it asks for no token
([Who the server answers](access.md)).

### The tags tab

- **Categories and tags** are the moments' tags, each with its colour.
- **Places** are where sessions are flown. A place's colour is its sessions' dot on the picker's calendar.
- A place's name can be changed in its box: its sessions follow.
- ✕ takes a place off the list. Its sessions keep the word, without a colour.
- A place is added here, or by typing a new one into a session's form in the picker.

### The detection tab

Detection reads summary first, for all quads or for one. From the top:

1. **The quads** seen in the logs, by their header name, are chips, each with the count of its overrides. With *all
   quads* chosen a change applies to every quad. With a quad chosen (its size, weight and hover throttle shown) a
   change is an override for that quad's flights only, which a log gets by itself through the craft name in its
   header; everything else comes from all quads.
2. **The skill preset.**
3. **The overrides**: what this scope sets, each item with its own ↺. A trick entry's ↺ takes back its on/off; what
   else it sets (the pilot's own trick, or examples) is the raw layer's to change. With all quads, the default
   quad's section (`[craft.default]`, which goes over the all-quads values for every quad) is listed as *every
   quad*, and a value or switch that comes from it is changed there.
4. **The tricks in force**, with their switches. A trick opens to the parameters it reads: the value in force, the
   shipped default where it differs, which other tricks the parameter moves. Folded under it is how it is found: its
   segments, conditions, title, examples.

Folded at the bottom:

- **every parameter at once**, filtered by parameter or trick;
- **the checks**: the examples against the server's logs, and the tricks scored against a session's tagged moments
  (found, missed with arm and time, detections on no moment);
- **the tricks file** (export, import replacing or merging), with the raw layer as the server keeps it.

Every change goes to the server as the whole layer, checked as a tricks file is. A refused one shows its message and
changes nothing. The player's suggestions follow on the next look. The old links (`#profile`, `#drones`, `#tricks`,
`#settings`) open detection.
