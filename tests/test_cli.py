"""The CLI's small helpers: time parsing and formatting, and --version not touching the database."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from acroscope import cli
from acroscope.cli import ingest as cli_ingest
from acroscope.cli import match as cli_match
from acroscope.cli.common import fmt_time, parse_time


class CliTest(unittest.TestCase):
    def test_times(self):
        self.assertEqual(parse_time("1:32.7"), 92.7)
        self.assertEqual(parse_time("5"), 5.0)
        self.assertEqual(fmt_time(92.7), "1:32.7")
        self.assertEqual(fmt_time(59.96), "1:00.0")          # never "0:60.0"
        self.assertEqual(fmt_time(119.99), "2:00.0")
        self.assertEqual(fmt_time(-0.2), "-0:00.2")          # an event that starts before the clip does: not at 0
        self.assertEqual(fmt_time(-75.0), "-1:15.0")
        self.assertEqual(fmt_time(-0.04), "0:00.0")          # rounds to zero: no "-0:00.0"

    def test_an_uploading_batchs_line(self):
        """`inbox` on a batch still on its way through the drop (#112): the files whole of the files declared, the
        bytes in the unit of the whole, whose it is, the file arriving; and when nothing arrives, for how long, and
        from a day on when the batch is dropped."""
        row = {"id": "20261219-101500-ab12", "status": "uploading", "device": "d0123456789", "device_name": "Rudi's Pixel", "files": 5, "complete": 3,
               "clips": 4, "logs": 1, "bytes": 1_200_000_000, "declared": 3_400_000_000,
               "current": {"name": "VID00061.mov", "bytes": 409_999_999, "declared": 1_000_000_000}, "planned": "2026-12-19-park",
               "last": "2026-12-19T10:20:00+00:00", "expires": "2026-12-26T10:20:00+00:00", "quiet": 4}
        line = cli_ingest._uploading(row)
        self.assertEqual(line.split(), "20261219-101500-ab12 uploading 3 of 5 files 1.2 of 3.4 GB from Rudi's Pixel VID00061.mov 40% -> 2026-12-19-park (planned)".split())
        quiet = lambda s, **more: cli_ingest._uploading(dict(row, current=None, planned=None, quiet=s, **more)).split("Pixel", 1)[1].strip()
        self.assertEqual(quiet(59), "")                                      # between two pieces
        self.assertEqual(quiet(60), "(nothing for 1 min)")
        self.assertEqual(quiet(3599), "(nothing for 59 min)")
        self.assertEqual(quiet(3600), "(nothing for 1 h)")
        self.assertEqual(quiet(86399), "(nothing for 23 h)")
        self.assertEqual(quiet(86400), "(nothing for 1 day, dropped in 6 days)")
        self.assertEqual(quiet(2 * 86400 + 7200), "(nothing for 2 days, dropped in 5 days)")           # within five days
        self.assertEqual(quiet(6 * 86400 + 3600), "(nothing for 6 days, dropped in 23 h)")
        self.assertEqual(quiet(7 * 86400 - 60), "(nothing for 6 days, dropped in 1 min)")
        self.assertEqual(quiet(7 * 86400), "(nothing for 7 days, dropped by the next housekeeping)")
        self.assertEqual(quiet(9 * 86400), "(nothing for 9 days, dropped by the next housekeeping)")
        self.assertNotIn("nothing for", cli_ingest._uploading(dict(row, quiet=7200)))                  # a piece is on a file: it is not waiting
        small = cli_ingest._uploading(dict(row, bytes=400, declared=6_252, device_name=None, current=None, planned=None))
        self.assertEqual(small.split(), "20261219-101500-ab12 uploading 3 of 5 files 0.4 of 6.3 kB from d0123456789".split())
        self.assertIn("12.0 of 340.5 MB", cli_ingest._uploading(dict(row, bytes=12_000_000, declared=340_500_000)))
        self.assertIn("0.3 of 1.0 MB", cli_ingest._uploading(dict(row, bytes=300_000, declared=1_000_000)))            # the unit is the whole's
        self.assertIn("0.4 of 1.0 GB", cli_ingest._uploading(dict(row, bytes=400_000_000, declared=1_000_000_000)))
        self.assertIn("0 of 0 files  0.0 of 0.0 kB", cli_ingest._uploading(dict(row, files=0, complete=0, bytes=0, declared=0, current=None)))

    def test_version_opens_no_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, ACROSCOPE_DB=f"{tmp}/x.db", ACROSCOPE_URL="")
            r = subprocess.run([sys.executable, "-m", "acroscope.cli", "--version"], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("x.db", r.stdout)
            self.assertFalse(Path(tmp, "x.db").exists())

    def test_a_name_that_is_not_there_is_one_line(self):
        """An unknown session (or clip) is a message and exit 1, not a traceback: the flight-analysis session and
        the player's jobs read stderr."""
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, ACROSCOPE_DB=f"{tmp}/x.db", ACROSCOPE_DATA=tmp, ACROSCOPE_URL="")
            r = subprocess.run([sys.executable, "-m", "acroscope.cli", "sessions", "2026-01-01-nope"], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertNotIn("Traceback", r.stderr)
            self.assertEqual(r.stderr.splitlines()[-1], "acroscope: 2026-01-01-nope: 0 sessions match (need exactly 1)")


if __name__ == "__main__":
    unittest.main()


class AutomatchLinesTest(unittest.TestCase):
    """What `automatch` prints for a person, a clip at a time (the player's 🎯 reads the counts off the first line).
    The result itself is the aligner's and pinned with it; these are the lines made of one."""

    # a clip whose three runs gave two matches (one read, one placed by the boot's line), one run left over
    CLIP = {"clip": "c0ffee00001.mp4", "name": "2026-10-10_001", "readable": 40, "readings": 50,
            "video_arms": [{"start": 7.9, "length": 41.5}, {"start": 65.0, "length": 12.5}, {"start": 150.3, "length": 30.0}],
            "matches": [{"arm": 1, "offset": 7.9, "video_length": 41.5, "log_length": 41.2, "written": True},
                        {"arm": 12, "offset": 150.25, "video_length": None, "log_length": 30.1, "derived": True, "written": False}],
            "unmatched_video_arms": [{"start": 65.0, "length": 12.5}],
            "boot_fits": {1: {"a": 0.9965, "b": 7.9, "n": 15}}}

    def said(self, r: dict, write: bool = False) -> list[str]:
        to = io.StringIO()
        with contextlib.redirect_stdout(to):
            cli_match._say(r, write)
        return to.getvalue().splitlines()

    def test_a_clips_lines(self):
        """The counts (the runs, and the matches: not the same number), a line an arm with its offset and how it was
        placed, the boot's clock when it is not 1, a line for each run no arm explains."""
        self.assertEqual(self.said(self.CLIP), [
            "c0ffee00001.mp4: 40/50 frames readable, 3 arm runs, 2 matched",
            "   arm  1 @ +   7.90  video run  41.5 s vs log  41.2 s",
            "   arm 12 @ + 150.25  derived from the boot's fit, log  30.1 s",
            "   boot 1: video = 0.99650 x uptime + 7.90 (15 arms; -0.35 % clock difference)",
            "   unmatched run at 1:05.0: 12.5 s"])

    def test_written_or_kept(self):
        """With --write the first line says so, and each arm says whether its match was written or one that was there
        (the pilot's own, without --overwrite) was kept."""
        said = self.said(self.CLIP, write=True)
        self.assertEqual(said[0], "c0ffee00001.mp4: 40/50 frames readable, 3 arm runs, 2 matched (written)")
        self.assertEqual([line.rsplit("  ", 1)[1] for line in said[1:3]], ["written", "kept existing"])
        self.assertNotIn("written", "".join(self.said(self.CLIP)))
        self.assertNotIn("kept", "".join(self.said(self.CLIP)))

    def test_the_command_says_written_when_it_wrote(self):
        """`automatch --write` tells the lines it wrote; without it, or with --json, they say nothing of the kind."""
        def run(s, videos, write, each, **how):
            if each:
                each(self.CLIP)
            return {"results": [self.CLIP], "errors": []}
        for args, first in ((["--write"], "c0ffee00001.mp4: 40/50 frames readable, 3 arm runs, 2 matched (written)"),
                            ([], "c0ffee00001.mp4: 40/50 frames readable, 3 arm runs, 2 matched")):
            a, to = cli.parser().parse_args(["automatch", "2026-10-10-s", *args]), io.StringIO()
            with mock.patch.object(cli_match.automatch, "run", run), mock.patch.object(cli_match, "_session", lambda s: s), contextlib.redirect_stdout(to):
                a.f(a)
            self.assertEqual(to.getvalue().splitlines()[0], first, args)

    def test_a_clip_its_boot_fit_settled(self):
        said = self.said(self.CLIP | {"ambiguous": True})
        self.assertEqual(said[0], "c0ffee00001.mp4: 40/50 frames readable, 3 arm runs, 2 matched (ambiguous in the session plan, settled by its boot fit)")
        self.assertEqual(self.said(self.CLIP | {"ambiguous": True}, write=True)[0],
                         "c0ffee00001.mp4: 40/50 frames readable, 3 arm runs, 2 matched (written) (ambiguous in the session plan, settled by its boot fit)")

    def test_a_boot_fit_that_explains_no_clock(self):
        """A fit that was rejected is no clock difference to report: it says nothing was placed by it, and to check."""
        boots = lambda fits: [x for x in self.said(self.CLIP | {"boot_fits": fits}) if x.startswith("   boot ")]
        [line] = boots({2: {"a": 1.31, "b": -40.0, "n": 3, "rejected": True}})
        limit = f"{100 * cli_match.pairing.MAX_CLOCK:g} %"                               # the aligner's, whatever it is set to
        self.assertEqual(line, f"   boot 2: video = 1.31000 x uptime + -40.00 (3 arms) explains no clock (beyond {limit} or offsets apart: a cut in the "
                               "clip, or a wrong pair): nothing placed or derived from it, check its matches by hand")
        self.assertEqual(boots({1: {"a": 1.0, "b": 7.9, "n": 2}}), [])                    # on time: nothing to say

    def test_the_flash_filled(self):
        """STATS showed the blackbox full: in this clip (its run is the log's cut-off last arm), or in an earlier one
        (nothing here is in the log)."""
        full = lambda clip: [x for x in self.said(self.CLIP | {"flash_full": {"clip": clip, "run": 2, "at": 150.3}}) if "flash" in x]
        self.assertEqual(full("2026-10-10_001"), ["   flash full: STATS shows BLACKBOX 100 % after the run at 2:30.3 in 2026-10-10_001; "
                                                  "that run can only be the log's cut-off last arm, nothing after it is in the log"])
        self.assertEqual(full("2026-10-09_004"), ["   flash full: STATS shows BLACKBOX 100 % after the run at 2:30.3 in 2026-10-09_004; "
                                                  "nothing in this clip is in the log"])
        self.assertEqual([x for x in self.said(self.CLIP | {"flash_full": None}) if "flash" in x], [])

    def test_the_arms_other_clips_leave(self):
        """A clip between its neighbours' matches: the arms left to it are after one and before another."""
        left = lambda lo, hi: [x for x in self.said(self.CLIP | {"arm_window": (lo, hi)}) if "other clips" in x]
        self.assertEqual(left(3, 9), ["   other clips leave arms after 3 and arms before 9"])
        self.assertEqual(left(3, None), ["   other clips leave arms after 3"])
        self.assertEqual(left(None, 9), ["   other clips leave arms before 9"])
        self.assertEqual(left(None, None), [])
