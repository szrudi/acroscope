# OSD profiles

[Automatch](matching.md) reads the OSD's timers off the picture, so it has to know where they are and what the
digits look like. That is an **OSD profile**, derived from what Betaflight says (szrudi/acroscope#10, step 1): a
pilot with another OSD needs no survey and no labels.

## What a profile is made of

| Part | What it says | Where it comes from |
|---|---|---|
| **The dump** | Where the timers are (`osd_tim_1_pos`, `osd_tim_2_pos`), what they count and at what precision (`osd_tim1`, `osd_tim2`), the flight counter (`osd_total_flights_pos`), NTSC or PAL. | `diff all` from the Betaflight CLI. Only those settings are kept: `osd_*`, `vcd_video_system`, `stats_*`, `craft_name`. |
| **The font** | What the digits look like: the digit templates are rendered from it. | It is on the OSD chip, not in the dump: one of the Configurator's (`default`, `bold`, `impact`, …) or the `.mcm` of your own. |
| **The grid** | Where the DVR puts Betaflight's 30 x 13 character grid in the picture: column 0, row 0 and the cell size, on the frame scaled to 720 x 480. | The goggles flown here put it at x 3, y -4, with 24 x 36 px cells. Other goggles can differ by a few pixels, and `fit` finds it on a frame. |

A profile you make carries its font, packed in when it is derived, so reading with it never fetches anything.

## The shipped profiles

The OSDs flown on Rudi's quads ship as profiles in `acroscope/sources/osd-profiles.json`, each from the dump of its
day:

| Profiles | Font | Flown |
|---|---|---|
| `air65f`, `air65f-b`, `otto` | the stock font | until 2026-10-09 |
| `otto-bold`, `otto-bold-swap`, `otto-bold-v3` | Impact | since 2026-10-10 |

The shipped profiles name their font, and it is [fetched once](#fonts). A pilot's own profiles are tried next to
them on every clip; a tie keeps the shipped one. The STATS screen's rows are found by their labels, rendered from
the same font, whichever stats are on.

## Making a profile

**On the configuration page**, the **osd** tab does it with a real frame:

1. paste the dump;
2. pick the font, or ask which one fits the frame;
3. step to a frame with the timers;
4. see every cell boxed with what it reads (green, amber, red by how well);
5. fit the grid;
6. save.

**From the CLI:**

```
acroscope osd-profile save otto-impact diff-all.txt --font impact
acroscope osd-profile read otto-impact <session> <clip> 0:40        # on the server, where the clips are
```

`osd-profile read` also finds the grid that reads a frame best (`--fit`) and ranks the Configurator's fonts on it
(`--fonts`). Every `osd-profile` command is in the [CLI reference](cli.md#osd-profiles).

## Fonts

The Configurator's fonts are fetched by name from betaflight-configurator (GPL-3.0), at a pinned commit, once, into
`~/.cache/acroscope-fonts`. `ACROSCOPE_FONTS` names a folder of `.mcm` files to use instead, for a machine without
the internet.

## Against the hand-measured layouts

Until 2026-10-23 the six shipped layouts were measured by hand, with digit templates learned from labelled frames
(`osd-learn`, gone with them; the labels are in the history). On the same clips (the proofs are on PRs #63 and #64):

- **On Impact** the profiles read more frames and more arms than the learned templates, which missed digits never
  labelled (4 and 6) and carried two mislabelled cells (10-10 001 at 1:10 and 1:20, a 3 labelled 9).
- **10-14 007's arm clock now fits**: the hand reading had a 4 read as 1 and one reading 6000 s off.
- **On the stock font** the same arm runs come out, with fewer readings per run: its 6/8 and 3/5/9 differ by two font
  pixels the analog picture blurs.
