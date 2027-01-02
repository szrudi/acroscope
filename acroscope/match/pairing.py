"""A clip's arm runs (read off its OSD) paired with a log's arms: by length and the OSD's total first, then along a
power cycle's uptime (a boot's fit, video = a * uptime + b: the two clocks differ by a few tenths of a percent), and
the arms a clip shows no run for derived along that line.
"""


# The two clocks (DVR and FC) differ by a few tenths of a percent (#4: 0.3 %). A boot's line beyond this is pairs
# that are not one boot in one clip (duration-only matches on the cumulative timer, #9), not a clock.
MAX_CLOCK = 0.01

# When a boot's line is good enough to take the arms' starts from (boot_lines, #171). On 314 real clips 122 of
# the 125 boots with arms enough pass; of the others one has a stretch cut out, two span little more than a minute.
LINE_ARMS = 4              # arms that make the line, at the least
LINE_READINGS = 8          # of an arm's timer, for it to be one of them: a hop of a second or two is misread, or paired
                           # with the hop beside it, often enough (every start more than 0.3 s off its line but a cut's)
LINE_SPAN = 60             # seconds from the first of them to the last
LINE_OFF = 0.2             # seconds each of them may be off the line; a start read at 2 fps is off up to 0.15
LINE_CLOCK = 0.006         # the clocks differ by 0.0 to 0.45 % on those boots. A cut of 3 s (the shortest the encode makes)
                           # bends the line beyond it in a clip of up to eight minutes, wherever its arms are


def flown_arms(idx: dict) -> list[dict]:
    """A log's arms a run may be matched to (decoded, motors not known to have stayed still), in log order, each
    with its boot and `cum_before`: the armed seconds of that power cycle before the arm, which is what the OSD's
    total shows when it begins. The OSD counts every armed second, so an arm whose motors never spun counts in the
    total though no run is matched to it (three of them at the start of a pack put every later run of the pack 25 s
    off its arm). An arm the decoder could not read is in no boot and has no length to count. A log with neither eRPM
    nor a motor column says nothing about the motors (`motors_spun` None): such an arm may be matched, as the player
    counts it flown. A boot is an uptime run (`blackbox.boots`), not a proven power cycle: one that ends earlier in
    uptime than the next one's first arm starts is read as one boot with it, and its armed time then counts in the
    next pack's totals; the boot's uptime line spans both too (#125)."""
    boot_of = {i: k for k, bt in enumerate(idx.get("boots", [])) for i in bt["arms"]}
    cum, out = {}, []
    for a in idx["arms"]:
        if not a.get("frames"):
            continue
        k = boot_of.get(a["index"])
        if a.get("motors_spun") is not False:
            out.append({"bbl": idx["file"], "index": a["index"], "length": a["length"], "vbat_start": a.get("vbat_start"),
                        "cum_before": round(cum.get(k, 0.0), 1) if k is not None else None,
                        "boot": k, "uptime_start": a.get("uptime_start")})
        if k is not None:
            cum[k] = cum.get(k, 0.0) + a["length"]
    return out


def _elapsed(v: dict, l: dict) -> float | None:
    """For a run the clip starts inside: how far into log arm `l` the clip begins, from the totals (None if unknown)."""
    if v.get("partial_start") and v.get("total_before") is not None and l.get("cum_before") is not None:
        return v["total_before"] - l["cum_before"]
    return None


def _may(v: dict, l: dict) -> bool:
    """Whether run v may be log arm l at all: not after the flash filled (no_log), and the run at which it filled
    only the log's cut-off last arm (only_arm)."""
    return not v.get("no_log") and v.get("only_arm", l["index"]) == l["index"]


def align(video_arms: list[dict], log_arms: list[dict], tol: float = 2.0, w_total: float = 0.3) -> list[tuple[int, int]]:
    """Order-preserving alignment of detected arms to log arms. Cost of a pair = |length difference| +
    w_total * |OSD total-before - log cumulative length in the boot| (when both known); skipping either side costs tol.
    A run the clip starts inside (partial_start) is compared against what is left of the log arm after the point
    the totals say the clip begins. Both lists are in time order. Returns (video index, log index) pairs."""
    n, m = len(video_arms), len(log_arms)
    INF = float("inf")
    cost = [[INF] * (m + 1) for _ in range(n + 1)]
    back = [[None] * (m + 1) for _ in range(n + 1)]
    cost[0][0] = 0.0
    for i in range(n + 1):
        for j in range(m + 1):
            c = cost[i][j]
            if c == INF:
                continue
            if i < n and j < m:
                v, l = video_arms[i], log_arms[j]
                e = _elapsed(v, l)
                if e is not None:
                    d = abs(v["length"] - (l["length"] - e)) if e >= -1 else INF
                else:
                    d = abs(v["length"] - l["length"])
                    if v.get("total_before") is not None and l.get("cum_before") is not None:
                        d += w_total * abs(v["total_before"] - l["cum_before"])
                if d <= 2 * tol and _may(v, l) and c + d < cost[i + 1][j + 1]:
                    cost[i + 1][j + 1], back[i + 1][j + 1] = c + d, ("m", i, j)
            if i < n and c + tol < cost[i + 1][j]:
                cost[i + 1][j], back[i + 1][j] = c + tol, ("v", i, j)
            if j < m and c + tol < cost[i][j + 1]:
                cost[i][j + 1], back[i][j + 1] = c + tol, ("l", i, j)
    pairs, i, j = [], n, m
    while back[i][j]:
        kind, pi, pj = back[i][j]
        if kind == "m":
            pairs.append((pi, pj))
        i, j = pi, pj
    return pairs[::-1]


def consistent_pairs(video_arms: list[dict], log_arms: list[dict], pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Drop pairs that break the one thing a boot guarantees: the log's time field is the FC uptime, so within a
    boot `video start - uptime start` is the boot's offset, and it can only go DOWN along the boot (the compressor
    cuts video out, never adds any). A stray run that pairs with a short arm far from where the boot puts it
    makes that offset jump up; of two such pairs the one with fewer readings goes."""
    kept: list[tuple[int, int]] = []
    last: dict = {}                                   # boot -> (boot offset, index into kept)
    for vi, li in pairs:
        v, l = video_arms[vi], log_arms[li]
        if l.get("boot") is None or l.get("uptime_start") is None:
            kept.append((vi, li))
            continue
        off = v["start"] - l["uptime_start"]
        prev = last.get(l["boot"])
        if prev and off > prev[0] + 2.0:          # the starts read off a whole-second timer jitter by about a second
            pv = video_arms[kept[prev[1]][0]]
            if v["readings"] <= pv["readings"]:
                continue                              # the newcomer is the stray
            kept.pop(prev[1])                         # the earlier pair was the stray
            last = {b: (o, k if k < prev[1] else k - 1) for b, (o, k) in last.items() if k != prev[1]}
        kept.append((vi, li))
        last[l["boot"]] = (off, len(kept) - 1)
    return kept


def _least_squares(xy: list[tuple[float, float]]) -> dict:
    mx, my = sum(x for x, _ in xy) / len(xy), sum(y for _, y in xy) / len(xy)
    a = round(sum((x - mx) * (y - my) for x, y in xy) / sum((x - mx) ** 2 for x, _ in xy), 5)
    return {"a": a, "b": round(my - a * mx, 3)}


def fit_boots(video_arms: list[dict], log_arms: list[dict], pairs: list[tuple[int, int]]) -> dict:
    """Per boot, video time as a line in the FC uptime: video = a * uptime + b, from the pairs. The two clocks
    differ by a few tenths of a percent (#4: about 0.3 % on the Cobra SD against this FC), half a second over a
    four-minute clip, so one offset per boot is not enough. Least squares when three or more pairs span a minute;
    the median offset with a = 1 otherwise. {boot: {a, b, n}}, with rejected=True when no clock explains the pairs
    (a line beyond MAX_CLOCK, or offsets further apart than the timer jitter and MAX_CLOCK allow): such a fit
    places and derives nothing."""
    pts: dict = {}
    for vi, li in pairs:
        l = log_arms[li]
        if l.get("boot") is not None and l.get("uptime_start") is not None:
            pts.setdefault(l["boot"], []).append((l["uptime_start"], video_arms[vi]["start"]))
    out = {}
    for b, xy in pts.items():
        xs, ys = [x for x, _ in xy], [y for _, y in xy]
        if len(xy) >= 3 and max(xs) - min(xs) >= 60:
            out[b] = {**_least_squares(xy), "n": len(xy)}
            if abs(out[b]["a"] - 1) > MAX_CLOCK:
                out[b]["rejected"] = True
        else:
            offs = sorted(y - x for x, y in xy)
            out[b] = {"a": 1.0, "b": round(offs[len(offs) // 2], 3), "n": len(xy)}
            if offs[-1] - offs[0] > 2.0 + MAX_CLOCK * (max(xs) - min(xs)):     # whole-second timers jitter by a second
                out[b]["rejected"] = True
    return out


def _at(fit: dict, uptime: float) -> float:
    return fit["a"] * uptime + fit["b"]


def _middle(v: dict) -> float:
    """The arm's own time in the middle of a run's readings. Its start is right there (it is the median of what the
    readings say) and, the clocks being different, up to 0.1 s off at both ends of a long arm."""
    return (v["first"] + v["end"]) / 2 - v["start"]


def boot_lines(video_arms: list[dict], log_arms: list[dict], pairs: list[tuple[int, int]]) -> dict:
    """The boots whose line can be trusted for its arms' starts, {boot: {a, b, n, from, to}}: an arm's timer starts a
    tenth sooner or later than the log does, the line through a pack's arms does not. At least LINE_ARMS arms read
    LINE_READINGS times or more, over LINE_SPAN s, each of them within LINE_OFF of the line, and a clock within
    LINE_CLOCK. One that is not (static cut out between them, two power cycles read as one boot, a wrong pair), and
    the boot has no line: no arm is left out to get one. Arms read fewer times do not count either way. Only timers
    with tenths. `from` and `to`: the uptime the line's arms span."""
    pts: dict = {}
    for vi, li in pairs:
        v, l = video_arms[vi], log_arms[li]
        if v.get("tenths") and v["readings"] >= LINE_READINGS and l.get("boot") is not None and l.get("uptime_start") is not None:
            pts.setdefault(l["boot"], []).append((l["uptime_start"] + _middle(v), v["start"] + _middle(v)))
    out = {}
    for b, xy in pts.items():
        lo, hi = min(x for x, _ in xy), max(x for x, _ in xy)
        if len(xy) < LINE_ARMS or hi - lo < LINE_SPAN:
            continue
        f = _least_squares(xy)
        if abs(f["a"] - 1) <= LINE_CLOCK and all(abs(y - _at(f, x)) <= LINE_OFF for x, y in xy):
            out[b] = {**f, "n": len(xy), "from": round(lo, 2), "to": round(hi, 2)}
    return out


def side(line: dict, l: dict) -> int:
    """Where an arm is along a boot's line: -1 before its first arm, 1 after its last, 0 between them."""
    mid = l["uptime_start"] + l["length"] / 2
    return (mid > line["to"]) - (mid < line["from"])


def on_line(line: dict, v: dict, l: dict) -> float | None:
    """Where a boot's line (boot_lines) puts the start of run v's arm l; None when the run keeps its own. That is a run
    further than LINE_OFF from the line before its first arm or after its last: what was cut out there moves every
    arm beyond it. Between two arms on the line nothing was cut out, so there the run is misread, or another arm's,
    and the arm is where the line says all the same."""
    at = l["uptime_start"] + _middle(v)
    start = round(_at(line, at) - _middle(v), 2)
    return start if line["from"] < at < line["to"] or abs(start - v["start"]) <= LINE_OFF else None


def place_by_boot(video_arms: list[dict], log_arms: list[dict], pairs: list[tuple[int, int]], tol: float = 2.0) -> list[tuple[int, int]]:
    """Second pass: the pairs give each boot's line (fit_boots), which puts every other arm of the boot at a known
    place in the video. An unmatched run whose start sits within `tol` of exactly one unmatched arm's place is that
    arm, however long the run reads: a run's length is only what the timer showed, and the end of an arm is often
    unreadable (a crash, a broken-up picture, the STATS screen)."""
    fits = {b: f for b, f in fit_boots(video_arms, log_arms, pairs).items() if not f.get("rejected")}
    used_v, used_l = {vi for vi, _ in pairs}, {li for _, li in pairs}
    out = list(pairs)
    for vi, v in enumerate(video_arms):
        if vi in used_v or v.get("partial_start"):
            continue
        hits = [li for li, l in enumerate(log_arms) if li not in used_l and l.get("boot") in fits and _may(v, l)
                and abs(v["start"] - _at(fits[l["boot"]], l["uptime_start"])) <= tol and v["length"] <= l["length"] + tol]
        if len(hits) == 1:
            out.append((vi, hits[0]))
            used_v.add(vi); used_l.add(hits[0])
    out.sort()
    return out


def derive_unread(log_arms: list[dict], pairs: list[tuple[int, int]], fits: dict, duration: float | None) -> list[tuple[int, float]]:
    """Arms of a fitted boot that no run was read for (too short for the reader, or unreadable), placed by the
    boot's line when they fall inside the clip: [(log index, video start)]. Marked as derived in the match note."""
    used_l = {li for _, li in pairs}
    out = []
    for li, l in enumerate(log_arms):
        if li in used_l or l.get("boot") not in fits or l.get("uptime_start") is None:
            continue
        f = fits[l["boot"]]
        if f["n"] < 2 or f.get("rejected"):
            continue
        start = _at(f, l["uptime_start"])
        if start < -0.5 or (duration is not None and start + l["length"] > duration + 0.5):
            continue
        out.append((li, round(start, 2)))
    return out


def in_order(video_arms: list[dict], log_arms: list[dict], pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The pairs that keep a clip's arms in the log's order: a clip is one stretch of time, so a later run is a
    later arm. The alignment preserves order, but placing by a boot's line and partial runs need not. Keeps the
    order-preserving subset with the most readings (a longest increasing subsequence, weighted)."""
    ps = sorted(pairs, key=lambda p: (video_arms[p[0]]["start"], p[1]))
    best, prev = [], []
    for k, (vi, li) in enumerate(ps):
        w = video_arms[vi].get("readings", 1)
        cands = [(best[j], j) for j in range(k) if log_arms[ps[j][1]]["index"] < log_arms[li]["index"]]
        b, j = max(cands, default=(0, None))
        best.append(b + w)
        prev.append(j)
    if not ps:
        return []
    k = max(range(len(ps)), key=lambda i: best[i])
    out = []
    while k is not None:
        out.append(ps[k])
        k = prev[k]
    return sorted(out)
