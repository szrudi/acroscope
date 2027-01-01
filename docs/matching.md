# Matching clips to arms

A match says which arm of a log is in a clip, and where: `video time = arm time + offset`. The clips have static cut
out, so an offset only holds within one arm; a clip can have several matches.

[Ingest](ingest.md#matching) matches every new clip by itself. `acroscope automatch <session> [clips] --write` does
it on demand, as does 🎯 in the player's logs tab for the clips without a match.

## Automatch

It works from the footage:

1. It reads the two OSD timers (time since arming, total armed time) at 2 fps, with digit templates rendered from the
   OSD's font (an [OSD profile](osd-profiles.md)).
2. It turns the timer runs into arm starts in video time.
3. It aligns them to the log's arms by length, and by the total counter against the boot's cumulative length.
4. It puts the arms of a boot on one line, where that can be trusted ([below](#where-an-arm-starts)).

The boot's cumulative length is the armed time of the power cycle before the arm, which is what the OSD's total
shows. Every decoded arm of the boot counts in it, also one whose motors never spun. No run is matched to such an
arm.

An arm from a log with neither eRPM nor a motor column says nothing about its motors: it is matched like any other.

A boot is a run of arms whose uptime keeps rising. Two power cycles are read as one boot when the first ends earlier
in uptime than the second's first arm starts (#125). The second pack's totals are then off by the first one's armed
time. The boot's uptime line then spans both power cycles.

The method carries across the static stretches the compression
cuts out.

What stays unmatched: arms shorter than about 2 s, arms whose timer never shows up readable, and clips without the
OSD.

### Where an arm starts

An arm's own timer gives its start to a tenth or two: the timer starts a little sooner or later than the log, arm by
arm. But the log's time is the FC's uptime, so a boot's arms all lie on one line in the clip
(video = a · uptime + b). Once it is settled which arm each run is, an arm takes its start from that line.

The line is trusted when all of this holds:

- At least 4 arms make it, each with 8 readings or more of its timer (about 4 s), over a minute or more.
- Every one of them is within 0.2 s of it. None is left out to get a line.
- The two clocks differ by 0.6 % at most.
- The boot's pairs are not ones no clock explains ([below](#what-a-clip-may-match)).

Otherwise every arm of the boot keeps the start from its own timer.

| Case | Where the arm starts |
|---|---|
| Static cut out between a boot's arms, two power cycles read as one boot, a long run paired with the wrong arm | No line: each from its own timer. |
| A boot of one to three arms in the clip, or of short ones | No line: each from its own timer. |
| A pack over two clips | Each clip has its own line, or none. |
| A short run close to the line | On the line. |
| A short run off the line, between two arms on it | On the line. Nothing was cut out there, so the run is misread or is the hop beside it. |
| A short run off the line, before its first arm or after its last | From its own timer: there may be a cut. |
| A timer without tenths, or the total armed time alone | From its own timer. |
| An arm whose timer was not read | Derived, on the same line. Not on a side of it where a short run kept its own start: there as without a line. |
| A match set by hand | As it was set. |

The match's note says which: "start from the timer", or "start from the line of 9 arms (-0.07 s from the timer's)".

Measured against the picture's motion and the gyro on 63 arms, a start is off 0.02 s on the median arm and 0.07 s at
the 90th percentile. An offset is right in the middle of its arm: the clocks differ by about 0.3 %, which is up to
0.1 s at both ends of an arm of a minute.

### What a clip may match

What a clip may match is bounded by the other clips:

- **An arm matched to another clip is taken**, in any session the log is attached to.
- **Clips are chronological**: a clip's arms lie after the arms of the clips named before it and before those of the
  clips named after it. A run over a whole session carries its proposals from clip to clip without `--write`.
- **Within a clip** the matches keep the log's order.
- **A boot's line must explain a clock.** A line (video = a · uptime + b) that needs more than 1 % clock difference,
  or two offsets further apart than the timer jitter, explains none: it places and derives nothing, and the output
  says to check that boot's matches by hand.

These matter most on the cumulative-timer OSD, where a run's length is nearly all there is to go on.

### A log that ended with the flash full

Such a log's last arm is cut off (`truncated` in `arms --json`), and it ends where the footage says so.

- After each run the reader looks at the STATS screen Betaflight shows on disarm: TOTAL ARM (the armed time on the
  pack) and BLACKBOX (how full the flash is).
- From the first run whose STATS shows BLACKBOX 100 %, in this clip or an earlier one of the session after the log's
  last matched clip, nothing is in that log. That run itself can only be the cut-off last arm.
- Betaflight centres the STATS list, so its rows move with the number of stats on: the reader finds TOTAL ARM and
  BLACKBOX by their labels.

`acroscope osd` lists the STATS reading after each run.

### What it prints

- A clip it cannot read (no log covers it, a clip still syncing) is named on stderr, and with `--json` in `errors`
  next to `results`. Without errors the `--json` output is one clip's result, or the list.
- The exit code is 1 when a clip named on the command line failed, or when a run over a whole session read no clip
  at all. A session run where some clips have no log still exits 0.

## By hand

When automatch cannot do it:

1. `acroscope arms <bbl>` lists the arms and the **boots** (power cycles). The log's time field is the FC uptime, so
   one offset covers every arm of a boot.
2. Read one frame per boot with `acroscope frame ... --osd`. The OSD seconds are floor values, so a single frame
   gives ±1 s.
3. Record it: `acroscope match <session> <clip> <bbl> <arm> <offset> --boot`.
4. Refine on a sharp event: an impact in `acroscope events`, or the STATS screen the OSD shows right after a disarm
   (its TOTAL ARM equals the arm length).

`acroscope unmatch` removes matches.

## Trying a change on recorded clips

A change to matching can be tried on every real clip before it is deployed. `tests/match_replay.py` replays the real
automatch on recorded input and shows which clips come out differently. It is a tool for the checkout, not a command
of acroscope.

| Command | What it does |
|---|---|
| `python tests/match_replay.py record` | Brings the tape in line with the server the CLI talks to. It only reads there. |
| `python tests/match_replay.py run` | Replays the checkout's automatch over the tape and compares with the stored matches. |
| `python tests/match_replay.py run --against origin/main` | Replays that commit's package too and lists the clips the two match differently. |
| `python tests/match_replay.py diff A.json B.json` | Compares two results written with `run --out`. |

### The tape

- It holds what automatch reads and nothing automatch made: each session's clips, logs and stored matches, each
  attached log's arm index, each clip's timer readings frame by frame.
- It is the folder `ACROSCOPE_REPLAY` names, else `~/.cache/acroscope-replay`. It names real sessions, so it is never
  in the repo.
- `record` takes every session again, and the logs and readings the tape lacks. `--fresh` takes all of them again.
- A clip that was compressed again is read again: its duration changed.
- A session or a clip gone from the server leaves the tape.
- `record --session <name>` takes that session alone, `record --since <day>` the sessions from that day on.
- A reading the server no longer has in its cache is made again there, which takes about half the clip's length.
- The newest sessions are taken first. A recording that was stopped goes on from there the next time.

### The replay

- The sessions are loaded into a scratch database without their matches and matched day by day, as a new day
  arrives on the server. `--keep-hand` begins with the matches set by hand.
- Everything from the readings on is the checkout's: the arm runs, the boots, the session plan, the pairing.
- The stored matches are what the result is compared with. The ones set by hand are counted apart: how many of them
  the replay finds again.
- `run --session <name>` replays that session alone, among the others as stored.
- `--tol` is how far apart two offsets may be and still be the same match (0.3 s).

### What it cannot say

- Nothing about reading digits off a frame or decoding a log: the tape starts after both.
- A tape taken by another reader or decoder version than the checkout's is named as stale. `record --fresh` brings
  it up to date once the server runs the change.
- The STATS screens are not on the tape, so [the flash-full rule](#a-log-that-ended-with-the-flash-full) does not
  run. The sessions it would have run in are named.
- Ingest matched batch by batch. The replay takes a session whole.
- The stored matches are not the truth: automatch wrote most of them, as it was on that day.
