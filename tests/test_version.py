"""Which acroscope this is, and what becomes a release: the version written once, the commit a build is of, the two
said by the CLI and the API (the configuration page's line is in test_config_page.py), the release workflow's
decision, what the companion app's version must do, and how CI runs the suite in
parts without a skipped test passing unseen. Nothing here needs the data."""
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
SCRIPTS = ROOT / ".github" / "scripts"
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


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "the release workflow's script needs git and bash")
class ReleaseDecisionTest(unittest.TestCase):
    """.github/scripts/release-version.sh, the release workflow's first step: what it would do with a checkout. A
    made-up checkout (the one line it reads) and a made-up remote with the tags a test gives it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work, self.remote = Path(tmp.name) / "work", Path(tmp.name) / "remote.git"
        (self.work / "acroscope").mkdir(parents=True)
        git("init", "-q", "--bare", str(self.remote), cwd=tmp.name)
        git("init", "-q", cwd=self.work)
        git("commit", "-q", "--allow-empty", "-m", "a commit", cwd=self.work)

    def tags(self, *names, branches=()):
        for n in names:
            git("tag", n, cwd=self.work)
        for b in branches:
            git("branch", b, cwd=self.work)
        git("push", "-q", str(self.remote), "--all", cwd=self.work)
        git("push", "-q", str(self.remote), "--tags", cwd=self.work)

    def decide(self, version: str | None, remote: Path | None = None):
        """(exit code, the outputs it wrote for the workflow)."""
        (self.work / "acroscope" / "__init__.py").write_text('"""acroscope."""\n' + (f'__version__ = "{version}"\n' if version is not None else ""))
        r = subprocess.run(["bash", str(SCRIPTS / "release-version.sh"), str(remote or self.remote)], cwd=self.work, capture_output=True, text=True)
        return r.returncode, dict(line.split("=", 1) for line in r.stdout.splitlines())

    def test_a_plain_version_without_its_tag_is_released(self):
        self.assertEqual(self.decide("0.1.0"), (0, {"version": "0.1.0", "tag": "v0.1.0", "release": "true"}))
        self.assertEqual(self.decide("12.0.34"), (0, {"version": "12.0.34", "tag": "v12.0.34", "release": "true"}))

    def test_one_in_the_making_is_not(self):
        self.assertEqual(self.decide("0.1.0.dev0"), (0, {"version": "0.1.0.dev0", "tag": "v0.1.0.dev0", "release": "false"}))

    def test_nothing_but_a_plain_version_is(self):
        for v in ("0.1", "0.1.0.0", "v0.1.0", "0.1.0rc1", "0.1.0-rc1", "0.1.0+local", "0.1.0 ", " 0.1.0", "00.1.0", "0.01.0", "0.1.00", "0.1.x",
                  "0x1.0", "0.1x0", "0.1.0;id", "", None):
            with self.subTest(version=v):
                code, out = self.decide(v)
                self.assertEqual((code, out.get("release")), (0, "false"))

    def test_a_version_that_has_its_tag_is_not_released_again(self):
        self.tags("v0.1.0")
        self.assertEqual(self.decide("0.1.0"), (0, {"version": "0.1.0", "tag": "v0.1.0", "release": "false"}))
        self.assertEqual(self.decide("0.1.1")[1]["release"], "true")

    def test_only_its_own_tag_counts(self):
        """And only a tag that is a release's: no other one is a version that is out, or one to be newer than."""
        self.tags("0.1.0", "v0.1.00", "v0.1.0-rc1", "v0.1", "x/v0.1.0", "v9.9.9-rc1", "v99", "vnext", "x/v9.9.9", branches=["v0.1.0", "v9.9.9"])
        self.assertEqual(self.decide("0.1.0")[1]["release"], "true")

    def test_a_version_older_than_the_newest_release_is_not_released(self):
        """`latest` never goes back: a version below the newest release is a slip (or an old run started again),
        not a release. The numbers are compared as numbers: 0.10.0 is newer than 0.9.0."""
        self.tags("v0.2.0", "v0.10.0", "v0.9.0")
        for v, release in (("0.1.0", "false"), ("0.3.0", "false"), ("0.9.1", "false"), ("0.10.0", "false"), ("0.10.1", "true"), ("0.11.0", "true"), ("1.0.0", "true")):
            with self.subTest(version=v):
                self.assertEqual(self.decide(v), (0, {"version": v, "tag": f"v{v}", "release": release}))

    def test_a_remote_that_does_not_answer_releases_nothing(self):
        """Not knowing whether the tag is there is no "it is not there": the image of a version already out would be
        built again from a later commit, and pushed over it."""
        code, out = self.decide("0.1.0", remote=self.remote.with_name("gone.git"))
        self.assertNotEqual(code, 0)
        self.assertNotEqual(out.get("release"), "true")


class WorkflowsTest(unittest.TestCase):
    def test_the_release_waits_for_the_tests_by_their_name(self):
        """`workflow_run` finds the tests workflow by its name: renamed in one file only, no release would ever start."""
        name = re.search(r"^name: (.+)$", (WORKFLOWS / "tests.yml").read_text(), flags=re.M).group(1)
        self.assertIn(f"\n    workflows: [{name}]\n", (WORKFLOWS / "release.yml").read_text())


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "the app's version check needs git and bash")
class AppVersionTest(unittest.TestCase):
    """.github/scripts/app-version.sh: the companion app's versionCode must have risen since the last release when
    the app changed since. A made-up checkout with the one file it reads, and a made-up remote with the releases."""

    BUILD = "android/app/build.gradle.kts"
    SOURCE = "android/app/src/main/kotlin/App.kt"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.work, self.remote = self.tmp / "work", self.tmp / "remote.git"
        self.work.mkdir()
        git("init", "-q", "--bare", str(self.remote), cwd=self.tmp)
        git("init", "-q", cwd=self.work)
        self.app(7)
        self.put(self.SOURCE, "class App\n")
        self.commit()

    def put(self, path: str, text: str):
        (self.work / path).parent.mkdir(parents=True, exist_ok=True)
        (self.work / path).write_text(text)

    def app(self, code: int | str, name: str = "0.3.7"):
        self.put(self.BUILD, f'android {{\n    defaultConfig {{\n        targetSdk = 36\n        versionCode = {code}\n        versionName = "{name}"\n    }}\n}}\n')

    def commit(self):
        git("add", "-A", cwd=self.work)
        git("commit", "-q", "-m", "a commit", cwd=self.work)

    def released(self, tag: str):
        git("tag", tag, cwd=self.work)
        git("push", "-q", str(self.remote), "HEAD:refs/heads/main", "--tags", cwd=self.work)

    def check(self, work: Path | None = None, remote: Path | str | None = None):
        r = subprocess.run(["bash", str(SCRIPTS / "app-version.sh"), str(remote or self.remote)], cwd=work or self.work, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def test_before_the_first_release_there_is_nothing_to_compare(self):
        self.put(self.SOURCE, "class App // changed\n")
        code, said = self.check()
        self.assertEqual(code, 0, said)
        self.assertIn("no release yet", said)

    def test_an_app_that_did_not_change_keeps_its_number(self):
        self.released("v0.1.0")
        self.put("acroscope/__init__.py", '__version__ = "0.2.0"\n')
        self.commit()
        code, said = self.check()
        self.assertEqual(code, 0, said)
        self.assertIn("The companion app is as it was released in v0.1.0 (versionCode 7)", said)

    def test_a_changed_app_whose_number_did_not_rise_fails_in_plain_words(self):
        self.released("v0.1.0")
        self.put(self.SOURCE, "class App // changed\n")
        self.put("android/core/src/main/kotlin/Names.kt", "object Names\n")
        for committed in (False, True):                                 # as a dev machine has it, and as CI does
            with self.subTest(committed=committed):
                if committed:
                    self.commit()
                code, said = self.check()
                self.assertEqual(code, 1, said)
                self.assertIn("The companion app changed since the release v0.1.0", said)
                self.assertIn("its versionCode is still 7", said)
                self.assertIn("Raise versionCode in android/app/build.gradle.kts", said)
                self.assertIn(self.SOURCE, said)                        # what changed, by name
        self.assertIn(f"(2 files, {self.SOURCE} among them)", self.check()[1])

    def test_a_changed_app_whose_number_rose_passes(self):
        self.released("v0.1.0")
        self.put(self.SOURCE, "class App // changed\n")
        self.app(8, "0.3.8")
        code, said = self.check()
        self.assertEqual(code, 0, said)
        self.assertIn("its versionCode rose from 7 to 8", said)
        self.app(8)                                                     # the number alone decides: the name is for people
        self.assertEqual(self.check()[0], 0)

    def test_a_number_that_went_down_fails(self):
        self.released("v0.1.0")
        self.app(6)
        code, said = self.check()
        self.assertEqual(code, 1, said)
        self.assertIn("its versionCode went down from 7 to 6", said)

    def test_what_is_not_in_the_apk_does_not_count(self):
        """The app's README, the scripts beside it and its tests are not in the APK: a change there asks for no new
        number."""
        self.released("v0.1.0")
        for path in ("android/README.md", "android/scripts/sign-apk.sh", "android/app/src/test/kotlin/AppTest.kt", "android/core/src/test/kotlin/NamesTest.kt",
                     "android/core/src/testFixtures/kotlin/Fake.kt", "tests/test_version.py"):
            self.put(path, "changed\n")
        self.commit()
        code, said = self.check()
        self.assertEqual(code, 0, said)
        self.assertIn("as it was released in v0.1.0", said)
        for path in ("android/gradle/libs.versions.toml", "android/core/src/main/kotlin/Names.kt", "android/app/src/main/AndroidManifest.xml", "android/settings.gradle.kts"):
            with self.subTest(path=path):
                self.put(path, "changed\n")
                self.assertEqual(self.check()[0], 1)
                (self.work / path).unlink()
                git("add", "-A", cwd=self.work)

    def test_the_newest_release_is_the_one_it_is_compared_with(self):
        """By the releases' numbers, 0.10.0 after 0.9.0, and only a release's tag is one."""
        for tag, number in (("v0.9.0", 9), ("v0.10.0", 12), ("v0.2.0", 3), ("v9.9.9-rc1", 99), ("x/v9.9.9", 98)):
            self.app(number)
            self.commit()
            self.released(tag)
        self.put(self.SOURCE, "class App // changed\n")
        for number, passes in ((12, False), (13, True), (10, False)):
            with self.subTest(versionCode=number):
                self.app(number)
                code, said = self.check()
                self.assertEqual(code == 0, passes, said)
                self.assertIn("v0.10.0", said)

    def test_a_checkout_without_history_as_ci_has_it(self):
        """A workflow's checkout holds one commit and no tag: the release is fetched, one commit of it. A whole
        checkout is left whole."""
        self.released("v0.1.0")
        self.put(self.SOURCE, "class App // changed\n")
        self.commit()
        git("push", "-q", str(self.remote), "HEAD:refs/heads/main", cwd=self.work)
        shallow = self.tmp / "shallow"
        git("clone", "-q", "--depth", "1", "--no-tags", "--branch", "main", self.remote.as_uri(), str(shallow), cwd=self.tmp)
        code, said = self.check(work=shallow, remote=self.remote.as_uri())
        self.assertEqual(code, 1, said)
        self.assertIn("The companion app changed since the release v0.1.0", said)
        self.assertEqual(self.check()[0], 1)
        self.assertEqual(git("rev-parse", "--is-shallow-repository", cwd=self.work), "false")
        self.assertEqual(git("tag", cwd=shallow), "")                   # and no tag is made in the checkout

    def test_a_remote_that_does_not_answer_is_an_error(self):
        """Not knowing the releases is no pass."""
        code, said = self.check(remote=self.remote.with_name("gone.git"))
        self.assertNotEqual(code, 0)
        self.assertNotIn("no release yet", said)

    def test_a_build_file_without_the_number_is_an_error(self):
        for number in ("", "0", "seven", "1.5", "07"):
            with self.subTest(versionCode=number):
                self.app(number)
                code, said = self.check()
                self.assertEqual(code, 1, said)
                self.assertIn("no versionCode", said)

    def test_it_reads_the_app_as_it_is(self):
        """The real build file has the one line the script reads."""
        self.put(self.BUILD, (ROOT / self.BUILD).read_text())
        code, said = self.check()
        self.assertEqual(code, 0, said)
        self.assertRegex(said, r"no release yet: nothing to compare the companion app's versionCode [1-9]\d* with")


class SuiteInPartsTest(unittest.TestCase):
    """.github/scripts/suite.py, how CI runs the suite: in parts, every test file in exactly one, and a skipped test
    is a failure there unless it is one the script lists (the real-data pins: those need Rudi's clips). On a made-up
    tests/ folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "tests").mkdir()

    def file(self, name: str, body: str):
        (self.root / "tests" / f"{name}.py").write_text("import unittest\n\n\nclass T(unittest.TestCase):\n" + body)

    def run_part(self, part: str):
        r = subprocess.run([sys.executable, str(SCRIPTS / "suite.py"), part], cwd=self.root, capture_output=True, text=True,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        return r.returncode, r.stdout + r.stderr

    PASS = "    def test_it(self):\n        pass\n"
    SKIP = "    @unittest.skip('no headless browser: run scripts/browser-setup.sh')\n    def test_it(self):\n        pass\n"
    SKIP_IN_SETUP = "    @classmethod\n    def setUpClass(cls):\n        raise unittest.SkipTest('no server')\n\n    def test_it(self):\n        pass\n"

    def test_a_part_that_passes(self):
        self.file("test_one", self.PASS)
        code, out = self.run_part("rest")
        self.assertEqual(code, 0, out)
        self.assertIn("test_it (tests.test_one.T.test_it) ... ok", out)

    def test_a_failure_fails(self):
        self.file("test_one", "    def test_it(self):\n        self.fail('no')\n")
        self.assertEqual(self.run_part("rest")[0], 1)

    def test_a_skipped_test_fails_and_is_named(self):
        self.file("test_one", self.PASS)
        self.file("test_page", self.SKIP)
        code, out = self.run_part("rest")
        self.assertEqual(code, 1, out)
        self.assertIn("skipped, which CI does not let pass: tests.test_page.T.test_it: no headless browser: run scripts/browser-setup.sh", out)

    def test_a_class_skipped_in_its_setup_fails_too(self):
        self.file("test_one", self.PASS)                              # so that it is the skip that fails the run, not a run of no test
        self.file("test_page", self.SKIP_IN_SETUP)
        code, out = self.run_part("rest")
        self.assertEqual(code, 1, out)
        self.assertIn("skipped, which CI does not let pass: setUpClass (tests.test_page.T): no server", out)

    SKIP_IN_MODULE_SETUP = "    def test_it(self):\n        pass\n\n\ndef setUpModule():\n    raise unittest.SkipTest('no server')\n"
    SKIP_IN_SUBTEST = "    def test_it(self):\n        with self.subTest(pin='tests.test_realdata.T'):\n            self.skipTest('no clip')\n"

    def test_the_real_data_pins_may_skip(self):
        """However they skip: a test, a subtest, a class in its setup, the module in its own. Each is printed."""
        for body in (self.SKIP, self.SKIP_IN_SUBTEST, self.SKIP_IN_SETUP, self.SKIP_IN_MODULE_SETUP):
            with self.subTest(body=body):
                self.file("test_realdata", body)
                self.file("test_one", self.PASS)
                code, out = self.run_part("rest")
                self.assertEqual(code, 0, out)
                self.assertNotIn("does not let pass", out)
                self.assertIn("skipped, as it may here (the real-data pins need Rudi's clips, on his server): ", out)

    def test_what_may_skip_is_named_whole(self):
        """One class of test_sessions may (it wants a user namespace), not its neighbours; a module is no other module that
        starts like it; a subtest that only mentions a pin is no pin."""
        self.file("test_sessions", self.PASS + "\n\nclass RealFoldingTest(unittest.TestCase):\n" + self.SKIP)
        code, out = self.run_part("rest")
        self.assertEqual(code, 0, out)
        self.assertIn("skipped, as it may here (a tmpfs that folds case", out)
        for name, body, said in (("test_sessions", self.PASS + "\n\nclass RealFoldingTestToo(unittest.TestCase):\n" + self.SKIP, "tests.test_sessions.RealFoldingTestToo.test_it"),
                                 ("test_realdata_more", self.SKIP, "tests.test_realdata_more.T.test_it"),
                                 ("test_page", self.SKIP_IN_SUBTEST, "tests.test_page.T.test_it"),
                                 ("test_page", self.SKIP_IN_MODULE_SETUP, "setUpModule (tests.test_page)")):
            with self.subTest(name=name, body=body):
                for old in (self.root / "tests").glob("*.py"):
                    old.unlink()
                self.file(name, body)
                code, out = self.run_part("rest")
                self.assertEqual(code, 1, out)
                self.assertIn(f"skipped, which CI does not let pass: {said}", out)

    def test_every_file_is_in_exactly_one_part(self):
        """A part runs the files it names; `rest` runs whatever no part names, so a new file runs without being put
        anywhere. Read off the script: each part's files, and that they share none."""
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import suite
        self.addCleanup(sys.modules.pop, "suite")
        named = [m for part in suite.PARTS.values() for m in part]
        self.assertEqual(len(named), len(set(named)), "a file in two parts")
        self.assertNotIn("rest", suite.PARTS)
        real = {p.stem for p in (ROOT / "tests").glob("test_*.py")}
        self.assertEqual(set(named) - real, set(), "a part names a file that is not there")
        for name in named + ["test_new", "testnew"]:                  # `discover` takes test*.py: so does this
            self.file(name, self.PASS)
        self.file("helper", self.PASS)
        ran = {}
        for part in [*suite.PARTS, "rest"]:
            code, out = self.run_part(part)
            self.assertEqual(code, 0, out)
            ran[part] = set(re.findall(r"\(tests\.(\w+)\.T\.test_it\) \.\.\. ok", out))
        for part, files in suite.PARTS.items():
            self.assertEqual(ran[part], set(files))
        self.assertEqual(ran["rest"], {"test_new", "testnew"})

    def test_a_part_nobody_named_runs_nothing(self):
        self.file("test_one", self.PASS)
        code, out = self.run_part("pagse")
        self.assertNotEqual(code, 0)
        self.assertNotIn("... ok", out)

    def test_a_part_with_no_test_in_it_fails(self):
        """An empty tests/ (a wrong folder) is no green run."""
        self.assertNotEqual(self.run_part("rest")[0], 0)


if __name__ == "__main__":
    unittest.main()
