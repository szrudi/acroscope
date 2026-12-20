# The player and the configuration page

`acroscope serve` on the box that holds the data; open `http://<host>:8070/` in Chrome. Pick a session, pick a clip,
play.

![The player: a session's clips with their matched arms, the log under the video, the live readout, tags and moments](player.png)

## What is on the screen

- **The strip** under the video shows the moments, the suggested untagged events (hollow), the arm coverage and the
  throttle.
- **The readout** shows arm time, throttle, tilt and vbat at the playhead.
- **The virtual sticks**, over the picture where a log covers it, show the log's sticks (Mode 2: throttle and yaw
  left, pitch and roll right), each dragging its last 0.8 s behind it.
- **⤴ on a moment** opens the share panel under the video: see [Sharing a trick](sharing.md#in-the-player).

## Keys

| Key | What it does |
|---|---|
| space | play, pause |
| ← → | 2 s back or on; with shift 10 s |
| `,` `.` | a frame back or on |
| `i` `o` | the in and the out point |
| `t` | tag from in to out |
| `n` `p` | the next, the previous moment |
| `l` | loop the current moment |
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
| **tags** | the tag manager | |
| **shares** | what is published on a secret link | [Sharing a trick](sharing.md) |
| **detection** | the tricks and the parameters that judge them | below, and [Tricks](tricks.md) |
| **osd** | the OSD profiles, checked on a frame of a clip | [OSD profiles](osd-profiles.md) |
| **devices** | what may upload through the drop: pair one and read its code, once; revoke one | [The drop](drop.md) |
| **bin** | the clips in the server's trash: ▶ plays one, **bring back** asks it back | [The Bin](bin.md) |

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
