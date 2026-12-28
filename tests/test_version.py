"""Which acroscope this is, and what becomes a release: the version written once, the commit a build is of, the two
said by the CLI and the API (the configuration page's line is in test_config_page.py), the release workflow's
decision, and how CI runs the suite in parts without a skipped test passing unseen. Nothing here needs the data."""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import acroscope

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "89abcdef0123456789abcdef0123456789abcdef"


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "init.defaultBranch=main", *args],
                          cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class VersionTest(unittest.TestCase):
    def test_the_version_is_a_release_or_one_in_the_making(self):
        """X.Y.Z is what the release workflow releases, X.Y.Z.devN the next one in the making, which it leaves alone.
        Anything else it would leave alone too, without anybody having meant that."""
        self.assertRegex(acroscope.__version__, r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(\.dev(0|[1-9]\d*))?$")

    def test_it_is_written_once(self):
        """pyproject.toml takes the version from the package, where it is one line in the shape the release workflow
        reads (a sed: nothing of the commit is run to decide a release)."""
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        self.assertNotIn("version", project["project"])
        self.assertEqual(project["project"]["dynamic"], ["version"])
        self.assertEqual(project["tool"]["setuptools"]["dynamic"]["version"], {"attr": "acroscope.__version__"})
        written = re.findall(r'^__version__ = "(.*)"$', (ROOT / "acroscope" / "__init__.py").read_text(), flags=re.M)
        self.assertEqual(written, [acroscope.__version__])


class CommitTest(unittest.TestCase):
    """acroscope.commit_of(<the package's folder>): the COMMIT file an image's build wrote beside it, else the
    checkout it runs from, read off .git without git."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pkg = self.root / "acroscope"
        self.pkg.mkdir()
        self.git = self.root / ".git"

    def put(self, path: Path, text: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self) -> str:
        return acroscope.commit_of(self.pkg)

    def test_nothing_says(self):
        self.assertEqual(self.commit(), "")

    def test_the_file_the_build_wrote(self):
        self.put(self.pkg / "COMMIT", SHA + "\n")
        self.assertEqual(self.commit(), SHA)
        self.put(self.git / "HEAD", OTHER + "\n")                       # a checkout beside it: the build's word stands
        self.assertEqual(self.commit(), SHA)

    def test_a_build_that_knew_none_wrote_an_empty_file(self):
        self.put(self.pkg / "COMMIT", "\n")
        self.assertEqual(self.commit(), "")
        self.put(self.git / "HEAD", OTHER + "\n")
        self.assertEqual(self.commit(), OTHER)

    def test_a_checkout_on_a_branch(self):
        self.put(self.git / "HEAD", "ref: refs/heads/main\n")
        self.put(self.git / "refs" / "heads" / "main", SHA + "\n")
        self.assertEqual(self.commit(), SHA)

    def test_a_branch_whose_ref_is_packed(self):
        self.put(self.git / "HEAD", "ref: refs/heads/main\n")
        self.put(self.git / "packed-refs", f"# pack-refs with: peeled fully-peeled sorted \n{OTHER} refs/heads/main-2\n"
                                           f"{OTHER} refs/remotes/origin/refs/heads/main\n{SHA} refs/heads/main\n{OTHER} refs/tags/v1\n^{OTHER}\n")
        self.assertEqual(self.commit(), SHA)
        self.put(self.git / "refs" / "heads" / "main", OTHER + "\n")    # moved on since it was packed: the loose one is the ref
        self.assertEqual(self.commit(), OTHER)

    def test_a_detached_head(self):
        self.put(self.git / "HEAD", SHA + "\n")
        self.assertEqual(self.commit(), SHA)

    def test_a_worktree(self):
        """Its .git is a file naming its folder under the main checkout's .git: HEAD is there, the branches are the
        main checkout's (commondir)."""
        main = self.root / "elsewhere" / ".git"
        mine = main / "worktrees" / "wt"
        self.put(mine / "HEAD", "ref: refs/heads/feat/x\n")
        self.put(mine / "commondir", "../..\n")
        self.put(main / "refs" / "heads" / "feat" / "x", SHA + "\n")
        self.put(self.git, f"gitdir: {mine}\n")
        self.assertEqual(self.commit(), SHA)
        self.put(self.git, "gitdir: elsewhere/.git/worktrees/wt\n")     # named from the checkout, as git can write it
        self.assertEqual(self.commit(), SHA)
        (main / "refs" / "heads" / "feat" / "x").unlink()
        self.put(main / "packed-refs", f"{OTHER} refs/heads/feat/x\n")
        self.assertEqual(self.commit(), OTHER)
        self.put(mine / "HEAD", SHA + "\n")                             # detached, as a worktree at a commit is
        self.assertEqual(self.commit(), SHA)

    def test_what_names_no_commit(self):
        """A branch with no commit yet, a HEAD that is no hash, a .git that is neither a folder nor a pointer, bytes
        that are no text: no commit, and no error (this runs at every import)."""
        for head, more in (("ref: refs/heads/main\n", {}),
                           ("ref: refs/heads/main\n", {"packed-refs": f"{SHA} refs/heads/other\n"}),
                           ("ref: refs/heads/main\n", {"refs/heads/main": "not a hash\n"}),
                           ("ref: refs/heads/main\n", {"refs/heads/main": SHA[:6] + "\n"}),
                           ("ref: refs/heads/main\n", {"refs/heads/main": f"{SHA}<script>\n"}),
                           ("ref:\n", {}), ("HEAD\n", {}), ("", {})):
            with self.subTest(head=head, more=more):
                shutil.rmtree(self.git, ignore_errors=True)
                self.put(self.git / "HEAD", head)
                for name, text in more.items():
                    self.put(self.git / name, text)
                self.assertEqual(self.commit(), "")
        shutil.rmtree(self.git)
        self.put(self.git, "not a pointer\n")
        self.put(self.root / "HEAD", SHA + "\n")                        # no .git folder is named: the checkout itself is not read as one
        self.assertEqual(self.commit(), "")
        self.put(self.git, f"gitdir: {self.root / 'gone'}\n")
        self.assertEqual(self.commit(), "")
        self.git.unlink()
        self.git.mkdir()
        (self.git / "HEAD").write_bytes(b"\xff\xfe\x00 no text")
        self.assertEqual(self.commit(), "")
        self.put(self.pkg / "COMMIT", "v0.1.0\n")                       # a file that holds something else than a hash
        self.assertEqual(self.commit(), "")

    def test_this_checkout(self):
        """The real thing, against git itself: this checkout (a worktree on a dev machine, a detached merge commit in
        CI)."""
        if not (ROOT / ".git").exists():
            return self.assertEqual(acroscope.commit_of(ROOT / "acroscope"), "")     # an unpacked archive
        if not shutil.which("git"):
            self.skipTest("no git to ask")
        self.assertEqual(acroscope.commit_of(ROOT / "acroscope"), git("rev-parse", "HEAD", cwd=ROOT))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class BuildTest(unittest.TestCase):
    """A copy of the package with no checkout round it, as an image holds it: with the COMMIT file its build wrote,
    and without. The CLI and the server are children run from that copy."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        shutil.copytree(ROOT / "acroscope", cls.root / "acroscope", ignore=shutil.ignore_patterns("__pycache__", "COMMIT"))
        cls.env = dict(os.environ, ACROSCOPE_DB=str(cls.root / "x.db"), ACROSCOPE_DATA=str(cls.root / "data"), ACROSCOPE_CACHE=str(cls.root / "cache"),
                       ACROSCOPE_URL="", PYTHONDONTWRITEBYTECODE="1")
        cls.env.pop("PYTHONPATH", None)                                 # the copy, not the checkout a test run may name

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        (self.root / "acroscope" / "COMMIT").unlink(missing_ok=True)

    def version(self) -> str:
        r = subprocess.run([sys.executable, "-m", "acroscope.cli", "--version"], cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    @contextmanager
    def server(self):
        port = free_port()
        proc = subprocess.Popen([sys.executable, "-m", "acroscope.cli", "serve", "--host", "127.0.0.1", "--port", str(port), "--no-warm"],
                                cwd=self.root, env=dict(self.env, ACROSCOPE_DB=str(self.root / "served.db")), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/store", timeout=1).read()
                    break
                except Exception:  # noqa: BLE001
                    time.sleep(0.1)
            else:
                raise RuntimeError("server did not come up")
            yield f"http://127.0.0.1:{port}"
        finally:
            proc.terminate()
            proc.wait(5)

    def test_the_cli_says_the_version_first(self):
        """`acroscope --version`: the version, then what it said before it had one (the data, the cache, the store)."""
        rest = f"(data {self.root / 'data'}, cache {self.root / 'cache'}, store sqlite {self.root / 'x.db'})\n"
        self.assertEqual(self.version(), f"acroscope {acroscope.__version__} {rest}")
        (self.root / "acroscope" / "COMMIT").write_text(SHA + "\n")
        self.assertEqual(self.version(), f"acroscope {acroscope.__version__}, commit {SHA[:7]} {rest}")
        self.assertFalse((self.root / "x.db").exists())                 # still without opening the store

    def test_the_api_says_the_version_and_the_commit(self):
        with self.server() as url:
            self.assertEqual(json.loads(urllib.request.urlopen(url + "/api/version").read()), {"version": acroscope.__version__, "commit": None})
        (self.root / "acroscope" / "COMMIT").write_text(SHA + "\n")
        with self.server() as url:
            self.assertEqual(json.loads(urllib.request.urlopen(url + "/api/version").read()), {"version": acroscope.__version__, "commit": SHA})
            (self.root / "acroscope" / "COMMIT").write_text(OTHER + "\n")    # the files move on under a running server: it is the build it started as
            self.assertEqual(json.loads(urllib.request.urlopen(url + "/api/version").read())["commit"], SHA)
