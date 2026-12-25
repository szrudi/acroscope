# Tricks

`acroscope events` runs the **trick engine** (`acroscope/tricks/`) over an arm, in three steps:

1. **Segmenters** cut the arm into candidate windows.
2. Each window is **measured**, in the same vocabulary `metrics` uses.
3. The **tricks file** judges the windows: one entry per trick, in `acroscope/tricks/tricks.toml`.

The numbers that judge are parameters, so tuning is editing a number, not code. Your own numbers and tricks are a
[layer](#your-own-tricks) over the shipped file, per quad where it matters.

## The shipped tricks

- **flips, rolls and barrel rolls**: by the furthest the rotation got, with the stick behind it, holding its
  direction. A trick that touched something and flew on is titled "ended with contact".
- **attempts** short of a flip
- **split-S**
- **powerloop**
- **orbit**: named by the side the quad slides to, with laps, bank and throttle against the craft's hover throttle
- **figure 8**
- **dive**: the quad flying before the cut, pointing down, not tumbling
- **impact** and **hard landing**
- **gyro yaw kick**
- **motor loss**

Each event says which `trick` fired. Its `numbers` are the window's measurement, the same snapshot `metrics` gives
for that window, so an accepted suggestion stores it.

## How a trick is found

### Segmenters

| Kind | A window is | Such as |
|---|---|---|
| `rotation` | roll or pitch over a rate | flips, rolls, the split-S's half roll |
| `turn` | the nose's heading in the world turning one way | orbits, a figure 8's halves |
| `sustained` | one axis past a rate, with gaps allowed | powerloops, the split-S's pull-through |
| `throttle_cut` | throttle under a level for a while, blips allowed | dives |
| `impact` | a g spike with a gyro jolt | crashes, landings |
| `kick` | a raw yaw spike with the yaw stick centred | gyro kicks |
| `motor_drop` | one motor's eRPM falling while its command is at full | motor loss |

Frames with the crash-flip (turtle) switch on are not flight: no segmenter looks at them, so nothing the quad does
while flipping itself over on the ground is a trick or a crash.

### Measurements

A window's features are the names `metrics` uses (`rotation_deg.roll`, `throttle_pct.min`, `tilt_deg.max`, …), plus
what the scan itself found, and the arm's rate profile from the log's header (`arm.rates_max_dps.roll`).
`acroscope tricks features [kind]` lists them.

### A trick's entry

```toml
[[trick]]
id       = "powerloop"
tag      = "powerloop"
segment  = "pitch-back"     # [segment.pitch-back]: kind = "sustained", axis = "pitch", rate = -40, gap = 0.6
when     = ["duration >= loop_min_dur", "rotation_deg.pitch <= -loop_min_deg",
            "peak_rate_dps.pitch <= tumble_dps", "not (motor_min == 0)"]
title    = "powerloop"
why      = "{rotation_deg.pitch} deg pitch in {duration} s, peak {peak_rate_dps.pitch} dps, throttle inverted {throttle_inverted_pct.mean} %"
priority = 20
suppress = [{ tags = ["flip", "roll", "barrel-roll", "split-s"], margin = 0 }]      # a slow loop is not also a back flip
examples = [{ log = "…20261007_212530….bbl", arm = 13, at = 29.0 }]
```

- **Parameters.** The numbers live in `[params]` (`flip_min_deg = 270`, `tumble_dps = 1500`, …).
- **Conditions** and the `{…}` holes in titles use a small language of their own: comparisons chained like Python's,
  `and`/`or`/`not`, `abs min max round sqrt`. It is never Python: a tricks file from the internet cannot run code.
  A name that is not a feature of the trick's segment kind is refused when the file loads, with the entry named.
- **Precedence** is in the file too: `priority` on one window, `suppress` across tricks. A crash swallows the
  rotation around it and a motor "dropping" at the impact; a powerloop is not also a back flip.
- **`requires`** names log fields: motor loss needs eRPM, and is skipped on a log without them.
- **A feature the log cannot give** is `none`, and a condition on it is simply false.

### A series of movements

A trick that is a series of movements names `phases` instead of a segment. The split-S is a half roll that puts the
quad over (a `rotation` window) and then, starting within a second, a pull-through (a `sustained` pitch-back
window); a figure 8 is a turn one way, then the other. Each phase judges its own window, the detection spans them
all, and its texts see every phase's numbers (`p1.rotation_peak_deg.roll`).

## Your own tricks

Your own tricks are the **pilot's layer** over the shipped file, kept in the server's database. It is what the
[configuration page](player.md#the-detection-tab) and `acroscope tricks set | unset | on | off | skill` write. The
page is the same library with knobs.

The layer has the same shape as a tricks file:

| In the layer | What it does |
|---|---|
| `skill = "beginner"` or `"advanced"` | A preset of the numbers: a beginner's trick counts when it is nearly there, an advanced pilot's only when it is clean. |
| `[params]` | Your own numbers, over the preset. |
| a `[[trick]]` with an existing `id` | Turns one off (`enabled = false`) or changes a field. |
| a new `[[trick]]` | A trick of your own. |
| `[craft."OttoJr"]` | A quad's own section, keyed by the log header's craft name. It is matched in any case: Betaflight's `OttO` and `Otto` are one quad. |
| `[craft.default]` | What any quad is, unless its section says otherwise. |

A quad's section holds:

- properties: `size_mm`, `weight_g`, `hover_pct`. They are features too (`craft.size_mm`), for conditions that scale
  with the quad;
- a `skill` for that quad. A quad's own preset goes over your numbers;
- `[craft."OttoJr".params]`: the quad's own numbers, over that;
- segment options: `[craft."OttoJr".segment.impact] g = 5`;
- trick overrides.

A layer is checked before it is kept: a name that does not exist, or any other bad layer, is refused with the place
named, and nothing changes. The server judges by the new layer on the next look, no restart. `acroscope tricks layer`
shows it; `GET` and `POST /api/tricks/layer` read and replace it.

## Sharing a tricks file

Sharing is what the file is for.

- `acroscope tricks export [file]`, or the page's export, writes your layer as a tricks file others can read.
- `acroscope tricks import <file> [--merge]`, or the page's import, brings one in, whole or over your own, checked
  like everything else.

## Looking and tuning

| Command | What it shows |
|---|---|
| `acroscope tricks` | the tricks in force (`--craft OttoJr` for one quad) |
| `tricks show <id>` | one trick in full |
| `tricks features [kind]` | the names a condition may use |
| `tricks explain <bbl>:<arm> [from] [to]` | every window with each trick's verdict: fired, the condition it failed, lost to a higher priority, suppressed by whom |
| `tricks check` | every trick's `examples` (a real log, an arm, a moment) run against the logs on the machine |
| `tricks eval <session>` | the tricks scored against the session's tagged moments: per tag the moments found and missed (with the arm and time of each miss, ready for `explain`), and every detection on no tagged moment |

`check` runs each example under the file that made the claim: the shipped examples on the shipped file alone, the
pilot's own on the whole. So a preset or a trick switched off fails no shipped example. A shared trick without an
example is a guess.
