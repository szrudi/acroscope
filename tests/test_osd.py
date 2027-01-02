"""The aligner's pure parts on made-up runs and arms (no video, no log)."""
import unittest
from pathlib import Path

from acroscope.match import pairing, planner
from acroscope.sources import osd


def logs_of(boot_arms):
    """[(index, uptime_start, length)] -> log arm dicts in one boot, with cumulative totals."""
    out, cum = [], 0.0
    for i, u, l in boot_arms:
        out.append({"index": i, "length": l, "cum_before": round(cum, 1), "boot": 0, "uptime_start": u})
        cum += l
    return out


class AlignerTest(unittest.TestCase):
    def test_fit_measures_the_clock_difference(self):
        # the clip's clock runs 0.3 % slow against the FC: video = 0.997 * uptime + 10
        logs = logs_of([(1, 20, 10), (2, 50, 5), (3, 100, 20), (4, 200, 8), (5, 260, 6)])
        runs = [{"start": round(0.997 * l["uptime_start"] + 10, 2), "length": l["length"], "readings": 10} for l in logs]
        pairs = [(i, i) for i in range(5)]
        f = pairing.fit_boots(runs, logs, pairs)[0]
        self.assertAlmostEqual(f["a"], 0.997, places=4)
        self.assertAlmostEqual(f["b"], 10.0, places=1)
        self.assertEqual(f["n"], 5)
        # two pairs: no line, the median offset with a = 1
        f = pairing.fit_boots(runs[:2], logs[:2], [(0, 0), (1, 1)])[0]
        self.assertEqual(f["a"], 1.0)

    def test_short_arms_derived_inside_the_clip(self):
        logs = logs_of([(1, 20, 10), (2, 50, 1.5), (3, 100, 20), (4, 200, 8), (5, 260, 6), (6, 400, 5)])
        runs = [{"start": round(0.997 * logs[i]["uptime_start"] + 10, 2), "length": logs[i]["length"], "readings": 10} for i in (0, 2, 3, 4)]
        pairs = [(0, 0), (1, 2), (2, 3), (3, 4)]
        fits = pairing.fit_boots(runs, logs, pairs)
        derived = pairing.derive_unread(logs, pairs, fits, duration=300.0)
        self.assertEqual([logs[li]["index"] for li, _ in derived], [2])       # arm 6 lies past the clip's end
        self.assertAlmostEqual(derived[0][1], 0.997 * 50 + 10, delta=0.05)

    def test_place_by_boot_uses_the_line(self):
        logs = logs_of([(1, 20, 10), (2, 50, 5), (3, 100, 20), (4, 200, 8), (5, 260, 30)])
        runs = [{"start": round(0.997 * l["uptime_start"] + 10, 2), "length": l["length"], "readings": 10} for l in logs]
        runs[4]["length"] = 12.0                                                # the last arm's end was unreadable
        pairs = pairing.place_by_boot(runs, logs, [(0, 0), (1, 1), (2, 2), (3, 3)])
        self.assertIn((4, 4), pairs)

    def test_fit_beyond_one_percent_is_rejected(self):
        # three runs of one boot that no clock explains (-9 %): the line is not used to place or derive arms (#9)
        logs = logs_of([(1, 20, 10), (2, 50, 2), (3, 100, 20), (4, 200, 8)])
        runs = [{"start": round(0.91 * logs[i]["uptime_start"] + 10, 2), "length": logs[i]["length"], "readings": 10} for i in (0, 2, 3)]
        pairs = [(0, 0), (1, 2), (2, 3)]
        fits = pairing.fit_boots(runs, logs, pairs)
        self.assertTrue(fits[0]["rejected"])
        self.assertEqual(pairing.derive_unread(logs, pairs, fits, duration=300.0), [])
        # two pairs whose offsets disagree by more than the timer jitter: no median offset to trust either
        two = [{"start": 30.0, "length": 10, "readings": 10}, {"start": 50.0, "length": 20, "readings": 10}]
        self.assertTrue(pairing.fit_boots(two, logs, [(0, 0), (1, 2)])[0]["rejected"])
        # a real 0.3 % passes
        ok = [{"start": round(0.997 * l["uptime_start"] + 10, 2), "length": l["length"], "readings": 10} for l in logs]
        self.assertNotIn("rejected", pairing.fit_boots(ok, logs, [(i, i) for i in range(4)])[0])

    def test_in_order_drops_a_pair_out_of_time_order(self):
        # arms 61-64 in order and arm 53 between 62 and 63: a clip's arms come in log order (#9, 10-02 002)
        logs = [{"index": i, "length": 10} for i in (53, 61, 62, 63, 64)]
        runs = [{"start": t, "length": 10, "readings": 8} for t in (10, 30, 50, 70, 90)]
        pairs = [(0, 1), (1, 2), (2, 0), (3, 3), (4, 4)]
        self.assertEqual(pairing.in_order(runs, logs, pairs), [(0, 1), (1, 2), (3, 3), (4, 4)])
        # of two that cross, the one with more readings stays
        runs[2]["readings"] = 50
        self.assertEqual(pairing.in_order(runs, logs, [(1, 2), (2, 0)]), [(2, 0)])

    def test_arm_window_from_the_other_clips(self):
        # clips are chronological: a clip's arms come after the previous clip's and before the next one's
        others = [("2026-10-02_001", 58), ("2026-10-02_002", 61), ("2026-10-02_002", 74), ("2026-10-02_003", 75),
                  ("2026-10-03_001", 80)]
        self.assertEqual(planner.arm_window("2026-10-02_009", others), (75, 80))
        self.assertEqual(planner.arm_window("2026-10-01_001", others), (None, 58))
        self.assertEqual(planner.arm_window("2026-10-04_001", others), (80, None))
        self.assertEqual(planner.arm_window("x", []), (None, None))
        # a clip without a readable name (its id) has no place in time, and neither has a match in one
        self.assertEqual(planner.arm_window("c1a2b3.mp4", others), (None, None))
        self.assertEqual(planner.arm_window("2026-10-02_009", others + [("c1a2b3.mp4", 77)]), (75, 80))

    def test_stats_values(self):
        # (digit, score) per cell; the % glyph and a frame without the STATS screen score low (survey of #9)
        self.assertEqual(osd.stats_value([("1", .8), ("0", .87), ("0", .88)], "pct"), 100)
        self.assertEqual(osd.stats_value([("5", .84), ("5", .84), ("2", .29)], "pct"), 55)
        self.assertEqual(osd.stats_value([("6", .93), ("6", .93), ("2", .47)], "pct"), 66)
        self.assertEqual(osd.stats_value([("4", .9), ("2", .4), ("2", .3)], "pct"), 4)
        self.assertIsNone(osd.stats_value([("4", .32), (None, 0), (None, 0)], "pct"))
        self.assertEqual(osd.stats_value([("0", .8), ("2", .91), ("1", .73), ("9", .79)], "mmss"), 139)
        self.assertIsNone(osd.stats_value([("3", .26), ("2", .29), ("2", .28), (None, 0)], "mmss"))
        self.assertIsNone(osd.stats_value([("0", .8), ("2", .91), ("7", .73), ("9", .79)], "mmss"))     # 02:79



class BootLineTest(unittest.TestCase):
    """The line a boot's arms take their starts from (#171), and when there is none."""
    # (uptime, length): the clip's clock 0.25 % slow, video = 0.9975 * uptime + 5
    ARMS = [(20, 10), (50, 90), (160, 12), (200, 20), (240, 30)]

    def boot(self, arms=None, off=None, a=0.9975, **more):
        """Runs as the timer reads them, an arm's start right in its middle; `off`: {run: seconds its own start is off}."""
        logs = logs_of([(i + 1, u, l) for i, (u, l) in enumerate(arms or self.ARMS)])
        runs = []
        for i, l in enumerate(logs):
            m = l["length"] / 2
            s = a * (l["uptime_start"] + m) + 5 - m + (off or {}).get(i, 0)
            runs.append({"start": round(s, 2), "first": s + 1, "end": s + l["length"] - 1, "length": l["length"], "tenths": True,
                         "readings": int(2 * l["length"]), **more})
        return runs, logs

    def starts(self, runs, logs):
        """What each run's arm gets from the line, less where the line is: 0.0, or None for its own; None without a line."""
        line = pairing.boot_lines(runs, logs, [(i, i) for i in range(len(runs))]).get(0)
        true, _ = self.boot([(l["uptime_start"], l["length"]) for l in logs])
        return line and [None if (s := pairing.on_line(line, v, l)) is None else round(s - t["start"], 1) for v, l, t in zip(runs, logs, true)]

    def test_a_run_says_what_the_line_needs(self):
        """Off the readings of a timer with tenths: where they begin and end, and a start TENTHS_LAG before its keys."""
        rows = [{"t": 10 + i / 2, "top": round(i / 2 + 0.2, 1), "bottom": 3, "conf": 1.0} for i in range(1, 9)]
        [run] = osd.arms_from_timers(rows)
        self.assertEqual((run["first"], run["end"], run["tenths"], run["start"]), (10.5, 14.0, True, round(9.8 + 0.05 - 0.32, 2)))
        [run] = osd.arms_from_timers([dict(r, top=float(int(r["top"]))) for r in rows])
        self.assertFalse(run["tenths"])

    def test_the_line_of_a_pack(self):
        runs, logs = self.boot()
        [(boot, line)] = pairing.boot_lines(runs, logs, [(i, i) for i in range(5)]).items()
        self.assertEqual((boot, line["n"], line["from"], line["to"]), (0, 5, 25.0, 255.0))
        self.assertAlmostEqual(line["a"], 0.9975, places=4)
        self.assertEqual([pairing.on_line(line, v, l) for v, l in zip(runs, logs)], [v["start"] for v in runs])
        # the 90 s arm's start as it is right in its middle: at its first frame the same line is 0.11 s further
        self.assertAlmostEqual(line["a"] * 50 + line["b"] - runs[1]["start"], 0.11, delta=0.01)

    def test_the_sides_of_a_line(self):
        line = {"from": 25.0, "to": 255.0}
        self.assertEqual([pairing.side(line, {"uptime_start": u, "length": 10.0}) for u in (19, 20, 100, 250, 251)], [-1, 0, 0, 0, 1])

    def test_an_arm_read_in_part(self):
        """The timer read only near the end of a long arm: its start is right there, not in the arm's middle."""
        runs, logs = self.boot()
        s = 0.9975 * (50 + 80) + 5 - 80                                        # the line at the arm's second 80
        runs[1] = dict(runs[1], start=round(s, 2), first=s + 75, end=s + 85)
        line = pairing.boot_lines(runs, logs, [(i, i) for i in range(5)])[0]
        self.assertAlmostEqual(line["a"], 0.9975, places=4)
        self.assertAlmostEqual(pairing.on_line(line, runs[1], logs[1]), s, delta=0.011)

    def test_the_timers_own_tenth_goes(self):
        runs, logs = self.boot(off={0: 0.08, 1: -0.09, 2: -0.05, 3: 0.1, 4: -0.04})
        line = pairing.boot_lines(runs, logs, [(i, i) for i in range(5)])[0]
        for v, l, t in zip(runs, logs, self.boot()[0]):
            self.assertAlmostEqual(pairing.on_line(line, v, l), t["start"], delta=0.05)

    def test_no_line(self):
        self.assertIsNotNone(self.starts(*self.boot(self.ARMS[1:])))
        self.assertIsNone(self.starts(*self.boot(self.ARMS[2:])))                                   # three arms
        self.assertIsNone(self.starts(*self.boot([(20, 8), (32, 8), (44, 8), (78, 8)])))            # within a minute
        self.assertIsNotNone(self.starts(*self.boot([(20, 8), (32, 8), (44, 8), (81, 8)])))
        self.assertIsNotNone(self.starts(*self.boot(a=0.9955)))
        self.assertIsNone(self.starts(*self.boot(a=0.9935)))                                         # no clock of a DVR
        self.assertIsNone(self.starts(*self.boot(a=1.007)))
        self.assertIsNone(self.starts(*self.boot(off={2: 0.3})))                                    # one of them off: a wrong pair
        self.assertIsNone(self.starts(*self.boot(off={2: -0.3})))
        self.assertIsNone(self.starts(*self.boot(tenths=False)))                                    # a whole-second timer, the total
        runs, logs = self.boot()
        self.assertEqual(pairing.boot_lines(runs, [dict(l, boot=None) for l in logs], [(i, i) for i in range(5)]), {})
        self.assertEqual(pairing.boot_lines(runs, [dict(l, uptime_start=None) for l in logs], [(i, i) for i in range(5)]), {})

    def test_a_cut_between_the_arms(self):
        """Static cut out after the second or third arm (or a second power cycle read as the same boot): two lines, so
        none. Also where the arms lie so that one line comes close to all of them: then it is no clock."""
        for after in (2, 3):
            self.assertIsNone(self.starts(*self.boot(off={i: -3.5 for i in range(after, 5)})))
        far = [(20, 10), (35, 10), (470, 10), (485, 10)]
        self.assertIsNotNone(self.starts(*self.boot(far)))
        self.assertIsNone(self.starts(*self.boot(far, off={2: -3.5, 3: -3.5})))

    def test_a_short_arm_off_the_line(self):
        """A run read a few times does not make or break the line. Between two arms on it, its arm is where the line says;
        before the first or after the last there may be a cut, and it keeps its own start."""
        short = [(5, 1.5), *self.ARMS, (290, 1.5)]
        middle = [*self.ARMS[:2], (150, 1.5), *self.ARMS[2:]]
        self.assertEqual(self.starts(*self.boot(middle, off={2: 1.5})), [0.0] * 6)
        self.assertEqual(self.starts(*self.boot(middle, off={2: -6.0})), [0.0] * 6)
        self.assertEqual(self.starts(*self.boot(short, off={0: 1.5, 6: -3.5})), [None, *[0.0] * 5, None])
        self.assertEqual(self.starts(*self.boot(short, off={0: 0.18, 6: -0.18})), [0.0] * 7)
        self.assertIsNone(self.starts(*self.boot([(20, 3.5), (50, 3.5), (160, 3.5), (200, 3.5)])))    # 7 readings each
        self.assertIsNotNone(self.starts(*self.boot([(20, 4), (50, 4), (160, 4), (200, 4)])))

    def test_a_boot_of_its_own(self):
        """Two packs in one clip: each has its own line, or none."""
        (r1, l1), (r2, l2) = self.boot(), self.boot(self.ARMS[:2])
        logs = l1 + [dict(l, boot=1) for l in l2]
        runs = r1 + [dict(v, **{k: v[k] + 300 for k in ("start", "first", "end")}) for v in r2]
        self.assertEqual(list(pairing.boot_lines(runs, logs, [(i, i) for i in range(7)])), [0])


class DetectLayoutRateTest(unittest.TestCase):
    """Review on #30: detect_layout scored a layout by readings that count on at 1 s/s (a step of 2 +- 0.6 s at
    0.5 fps); a clock running 2.2x the clip (2026-10-14 007) steps about 4.4 s, so no layout scored and 007's
    layout won 2 to 0 by chance. When nothing counts at 1 s/s, other rates are tried."""

    def detect(self, readings):
        from unittest import mock
        from acroscope.sources import osd
        frames = lambda path, fps, names: ((i * 2.0, {n: n for n in names}) for i in range(len(readings["A"])))
        seq = {n: iter(r) for n, r in readings.items()}
        with mock.patch.object(osd, "layouts", lambda fresh=False: {"A": {}, "B": {}}), mock.patch.object(osd, "_load_templates", lambda n: {"x": 1}), \
                mock.patch.object(osd, "_frames_by_layout", frames), mock.patch.object(osd, "read_frame", lambda buf, tpl, name: next(seq[name])):
            return osd.detect_layout(Path("clip.mp4"))

    def test_the_detection_and_the_reading_share_the_bar(self):
        """The detection goes through the whole clip before the reading starts: one bar from 0 to 1 over the two, half
        each, whatever the number of layouts, and never back."""
        import tempfile
        from unittest import mock
        three = {"A": {}, "B": {}, "C": {}}
        once = lambda path, fps, names: ((i / fps, {n: n for n in names}) for i in range(int(60 * fps)))   # a 60 s clip
        frames = lambda path, fps, layout=None: ((i / fps, layout) for i in range(int(60 * fps)))
        heard = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(osd, "layouts", lambda fresh=False: three), \
                mock.patch.object(osd, "_load_templates", lambda n: {"x": 1}), mock.patch.object(osd, "_frames", frames), \
                mock.patch.object(osd, "_frames_by_layout", once), \
                mock.patch.object(osd, "read_frame", lambda buf, tpl, name: (None, None, 1.0)), \
                mock.patch.object(osd.video, "probe", lambda path: {"duration": 60.0}), \
                mock.patch.object(osd, "_timers_cache", lambda path, fps: Path(tmp) / "t.json"):
            rt = osd.read_timers(Path("clip.mp4"), 2.0, progress=heard.append)
        self.assertEqual(len(rt["rows"]), 120)
        self.assertEqual(heard, sorted(heard))
        self.assertEqual([len([x for x in heard if x < 0.5]), len([x for x in heard if x >= 0.5])], [30, 122])   # 30 frames, then 120, each end said
        self.assertEqual((heard[0], heard[-1]), (0.0, 1.0))
        self.assertAlmostEqual(heard[1], 2 / 60 / 2)                         # the detection's second frame

    def test_a_fast_clock_finds_its_layout(self):
        fast = [(round(i * 4.4, 1), round(i * 4.4, 1), 1.0) for i in range(30)]                  # 2.2x: 4.4 s a sample
        junk = [(7.0, 3.0, 1.0)] * 30                                                            # static text read as digits
        self.assertEqual(self.detect({"A": junk, "B": fast}), "B")

    def test_a_dead_second_row_does_not_win(self):
        """2026-10-10 001: a v3 profile read the arm timer on row 11 as its own total, cleanly, and nothing in its other
        row; the right layout read both timers but missed half its digits (the learned templates had no 4 or 6). A
        two-timer layout scores only the pairs where both its timers count together."""
        from unittest import mock
        from acroscope.sources import osd
        two = {"formats": ["dd:dd", "dd:dd.d"], "cumulative": False}
        dead_row = [(None, i * 2.0, 1.0) for i in range(30)]                            # one row counts, the other never reads
        patchy = [(i * 2.0 if i % 4 < 2 else None, i * 2.0 + 30 if i % 4 < 2 else None, 1.0) for i in range(30)]   # both, half the time
        frames = lambda path, fps, names: ((i * 2.0, {n: n for n in names}) for i in range(30))
        seq = {"A": iter(dead_row), "B": iter(patchy)}
        with mock.patch.object(osd, "layouts", lambda fresh=False: {"A": two, "B": two}), \
                mock.patch.object(osd, "_load_templates", lambda n: {"x": 1}), mock.patch.object(osd, "_frames_by_layout", frames), \
                mock.patch.object(osd, "read_frame", lambda buf, tpl, name: next(seq[name])):
            self.assertEqual(osd.detect_layout(Path("clip.mp4")), "B")

    def test_counting_at_one_rate_still_wins(self):
        on_time = [(i * 2.0, i * 2.0, 1.0) for i in range(30)]
        fast = [(round(i * 4.4, 1), round(i * 4.4, 1), 1.0) for i in range(30)]
        self.assertEqual(self.detect({"A": on_time, "B": fast}), "A")                          # 1 s/s first


if __name__ == "__main__":
    unittest.main()
