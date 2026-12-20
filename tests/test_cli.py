"""The CLI's small helpers: time parsing and formatting, and --version not touching the database."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from acroscope.cli import ingest as cli_ingest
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
