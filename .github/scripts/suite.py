#!/usr/bin/env python3
"""The suite as CI runs it: in parts that run side by side, and with no skipped test passing unseen.

    python .github/scripts/suite.py <part>        (from the repo's root)

A part runs the test files it names below. `rest` runs every file no part names, so a new test file runs without
being put anywhere. A skipped test fails the run and is named: on a dev machine a page test skips until the browser
is set up, and here that would be a green run that tested no page. What may skip here is listed, with why, and is
printed when it does.
"""
import sys
import unittest
from pathlib import Path

# by where the minutes are, and by what a part's machine is given: ingest's encodes, and the files that drive a
# browser (only `pages` has one: a browser test in another part skips, which fails the run)
PARTS = {
    "ingest": ["test_ingest"],
    "pages": ["test_player", "test_config_page", "test_share_page", "test_guard_page"],
}
# a module, or a class in one: what may skip here, and nothing else may
MAY_SKIP = {
    "tests.test_realdata": "the real-data pins need Rudi's clips, on his server",
    "tests.test_sessions.RealFoldingTest": "a tmpfs that folds case in a user namespace: CI's container gives none",
}


def files(part: str) -> list[str]:
    if part in PARTS:
        return PARTS[part]
    if part != "rest":
        sys.exit(f"suite.py: no part {part!r} ({', '.join([*PARTS, 'rest'])})")
    named = {name for names in PARTS.values() for name in names}
    return sorted(p.stem for p in Path("tests").glob("test*.py") if p.stem not in named)     # `discover`'s own pattern


def where(test) -> tuple[str, str]:
    """(what a skipped entry is called, the module or class it belongs to). A test, or a subtest of one, is its
    id and its class; a class or a module skipped in its setup comes as "setUpClass (<module>.<class>)" or
    "setUpModule (<module>)"."""
    test = getattr(test, "test_case", test)                       # a subtest: the test it is in
    if isinstance(test, unittest.TestCase):
        return test.id(), f"{type(test).__module__}.{type(test).__qualname__}"
    return str(test), str(test).rpartition("(")[2].rstrip(")")


def main(part: str) -> int:
    sys.path.insert(0, "")                        # the checkout, as `python -m unittest` has it
    suite = unittest.defaultTestLoader.loadTestsFromNames([f"tests.{name}" for name in files(part)])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    unseen = 0
    for test, why in result.skipped:
        name, owner = where(test)
        allowed = next((reason for may, reason in MAY_SKIP.items() if owner == may or owner.startswith(may + ".")), None)
        unseen += allowed is None
        print(f"skipped, as it may here ({allowed}): {name}: {why}" if allowed else f"skipped, which CI does not let pass: {name}: {why}")
    if not result.testsRun:
        print(f"suite.py: no test ran in {part!r}")
    return 0 if result.wasSuccessful() and result.testsRun and not unseen else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
