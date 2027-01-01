"""Which acroscope this is, and what becomes a release: the version written once, the commit a build is of, the two
said by the CLI and the API (the configuration page's line is in test_config_page.py), the release workflow's
decision, where the companion app's signing key may go and what its version must do, and how CI runs the suite in
parts without a skipped test passing unseen. Nothing here needs the data."""
import hashlib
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


def jobs(workflow: str) -> dict[str, str]:
    """A workflow's jobs, each with its lines and without its comments. Read as text: the suite has no YAML reader."""
    text = "".join(line for line in (WORKFLOWS / workflow).read_text().splitlines(keepends=True) if not line.lstrip().startswith("#"))
    parts = re.split(r"^  ([\w-]+):\n", text.split("\njobs:\n", 1)[1], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def steps(job: str) -> list[str]:
    return re.split(r"^      - ", job.split("\n    steps:\n", 1)[1], flags=re.M)[1:]


def needs(job: str) -> set[str]:
    return set(re.search(r"^    needs: \[?([\w, -]+?)\]?$", job, flags=re.M).group(1).replace(",", " ").split())


def head(workflow: str) -> str:
    """A workflow before its jobs: what starts it, what it may do, what it hands on."""
    return "".join(line for line in (WORKFLOWS / workflow).read_text().split("\njobs:\n", 1)[0].splitlines(keepends=True)
                   if not line.lstrip().startswith("#"))


def said_to_run(job: str, name: str) -> str:
    """The shell lines of the step with that name, as the runner hands them to bash."""
    step = next(s for s in steps(job) if s.startswith(f"name: {name}\n"))
    return "".join(line[10:] + "\n" for line in step.split("        run: |\n", 1)[1].splitlines())


def what_runs(text: str) -> str:
    """The SHA-256 of a text's lines, without its comment lines and its empty ones."""
    lines = [line.rstrip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


class SigningKeyTest(unittest.TestCase):
    """The companion app's release key is a secret of the Actions environment `release`. Which job gets it, what that
    job may do, and what waits for it, read off the workflow files: a pull request that moves any of this moves
    these lines too, where a reviewer sees it."""

    KEY = ("ANDROID_KEYSTORE_BASE64", "ANDROID_KEY_PASSWORD")
    SECRETS = ("ACROSCOPE_ANDROID_KEYSTORE_BASE64", "ACROSCOPE_ANDROID_KEY_PASSWORD")      # what the environment calls them

    def test_one_job_has_the_key(self):
        """release.yml's `sign`, and no other job of any workflow, names the environment or one of its secrets. In
        that job one step is handed them: the one that runs sign-apk.sh, and nothing else."""
        holders = {(f.name, name) for f in WORKFLOWS.glob("*.yml") for name, job in jobs(f.name).items()
                   if "environment:" in job or any(k in job for k in self.KEY)}
        self.assertEqual(holders, {("release.yml", "sign")})
        sign = jobs("release.yml")["sign"]
        self.assertIn("\n    environment: release\n", sign)
        handed = [s for s in steps(sign) if "secrets." in s]
        self.assertEqual(len(handed), 1, handed)
        self.assertEqual(sorted(re.findall(r"secrets\.(\w+)", handed[0])), sorted(self.SECRETS))
        self.assertEqual(re.findall(r"^        run: (.+)$", handed[0], flags=re.M),
                         ['android/scripts/sign-apk.sh "$RUNNER_TEMP/unsigned/app-release-unsigned.apk" "$RUNNER_TEMP/signed.apk"'])
        self.assertNotIn("uses:", handed[0])
        # and the word is nowhere else but at the registry's login: not in a job's own `env`, not handed to a called
        # workflow, not read as a whole (`toJSON(secrets)`)
        named = re.findall(r"secrets\W*\w*", head("release.yml") + "".join(jobs("release.yml").values()))
        self.assertEqual(sorted(named), ["secrets.ACROSCOPE_ANDROID_KEYSTORE_BASE64", "secrets.ACROSCOPE_ANDROID_KEY_PASSWORD", "secrets.GITHUB_TOKEN"])

    def test_the_job_with_the_key_cannot_write_and_builds_nothing(self):
        """It may read the repository, and that is all. What it runs from outside is GitHub's own actions, each at a
        commit (a tag can be moved): no build tool, nothing fetched and run, no cache. The scripts it runs are main's
        own: its checkout names no commit, so nothing of the commit being released runs beside the key."""
        release = (WORKFLOWS / "release.yml").read_text()
        self.assertIn("\npermissions: {}", release)                     # no job gets more than it asks for
        sign = jobs("release.yml")["sign"]
        self.assertEqual(re.findall(r"^    permissions:\n((?:      .+\n)+)", sign, flags=re.M), ["      contents: read\n"])
        self.assertNotIn("write", sign)
        used = re.findall(r"uses: (\S+)", sign)
        self.assertEqual(len(used), 3, used)
        for action in used:
            self.assertRegex(action, r"^actions/(checkout|download-artifact|upload-artifact)@[0-9a-f]{40}$")
        self.assertIn("persist-credentials: false", sign)
        for word in ("ref:", "head_sha", "head_branch", "run-id", "github-token", "continue-on-error", "||"):
            self.assertNotIn(word, sign)
        for word in ("gradle", "pip ", "apt-get", "npm", "curl", "wget", "docker", "setup-", "cache", "python"):
            self.assertNotIn(word, sign)

    # What runs with the key, beside it, or decides that it is used: the SHA-256 of each one's lines (`what_runs`).
    PINNED = {
        "release.yml, what starts it": "f46396f4d527e082062e6d862c07b9d8233016dd3edfd99d4c3b3add29ad465c",
        "release.yml, the job version": "97795427ffd2a9c9d044503a1471f3d2254f661cf716d3cf477ac728beadbddf",
        "release.yml, the job sign": "a0382f0aa12c0c2a8052ada9cb417b87834e5bac7fbe2bd6579336296e800309",
        "_app.yml, what it hands on": "01b75d06f69d8f0fc15b42b48feb0933acb8a46ecc0e7b6eac721ab34f38389d",
        "_app.yml, the job apk": "6d74f3c2055b9d66aa49ad721e94e5661462f50b993855ed5bec23a95f32b905",
        "android/scripts/sign-apk.sh": "623be46288838e3e828df5e08a8cec5e87a69e48521bc08ed3e4adc732d0bc81",
        "android/scripts/tools.sh": "ffba66134a702274006058f64a119bc2afefb3d4ab292632e4dc9f98d10aae07",
        "android/scripts/check-apk.sh": "cd2670890ef1fae5fe1f291c551af1f0f804c676983922fd277bf0a9a0d0355a",
    }

    def test_what_runs_with_the_key_is_as_it_was_read(self):
        """The job that is handed the key, the scripts it runs, the job that builds what it signs, and what decides
        that a release starts: each as it was when somebody last read it with the key in mind. No list of words
        says what a script may not do with a key, so a change to one of these is a red test, whatever it is."""
        release, app = jobs("release.yml"), jobs("_app.yml")
        now = {"release.yml, what starts it": head("release.yml"), "release.yml, the job version": release["version"],
               "release.yml, the job sign": release["sign"], "_app.yml, what it hands on": head("_app.yml"),
               "_app.yml, the job apk": app["apk"]}
        now |= {path: (ROOT / path).read_text() for path in self.PINNED if path.startswith("android/")}
        self.assertEqual(set(now), set(self.PINNED))
        for what, text in now.items():
            with self.subTest(what=what):
                self.assertEqual(what_runs(text), self.PINNED[what],
                                 f"{what} changed. It runs with the companion app's release key, or decides what that key signs: "
                                 f"say so in the pull request, and once the change was read as that, write {what_runs(text)} in PINNED.")

    def test_a_release_starts_from_the_tests_on_main_alone(self):
        """One thing starts the workflow: the tests' run ending. Its first job goes on only for a push to this
        repository's main whose tests passed, and every other job waits for that one."""
        self.assertEqual(re.findall(r"^on:\n((?:  .+\n)+)", head("release.yml"), flags=re.M),
                         ["  workflow_run:\n    workflows: [tests]\n    types: [completed]\n    branches: [main]\n"])
        release = jobs("release.yml")
        self.assertIn("""    if: >-
      github.event.workflow_run.conclusion == 'success' &&
      github.event.workflow_run.event == 'push' &&
      github.event.workflow_run.head_branch == 'main' &&
      github.event.workflow_run.head_repository.full_name == github.repository
""", release["version"])
        for name in set(release) - {"version"}:
            self.assertIn("version", needs(release[name]), name)

    @unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "the workflow's own lines need git and bash")
    def test_a_release_is_of_a_commit_on_main(self):
        """A tag called `main` gives its run of the tests the branch's name, and its commit is whatever was pushed.
        So the first job asks git whether the commit is on main, before it runs anything of that commit: the
        workflow's own lines, on a checkout as the workflow has it (one commit) of a made-up repository."""
        version = jobs("release.yml")["version"]
        named = [s.split("\n", 1)[0] for s in steps(version)]
        self.assertEqual([n for n in named if n.startswith("name: ")], ["name: the commit is on main", "name: is there a version to release"])
        self.assertIn("          COMMIT: ${{ github.event.workflow_run.head_sha }}\n", steps(version)[1])
        lines = said_to_run(version, "the commit is on main")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            work, remote = tmp / "work", tmp / "remote.git"
            work.mkdir()
            git("init", "-q", "--bare", str(remote), cwd=tmp)
            git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=remote)
            git("init", "-q", cwd=work)

            def commit(text: str, *to: str) -> str:
                (work / "file").write_text(text)
                git("add", "file", cwd=work)
                git("commit", "-q", "-m", text, cwd=work)
                if to:
                    git("push", "-q", str(remote), *(f"HEAD:{ref}" for ref in to), cwd=work)
                return git("rev-parse", "HEAD", cwd=work)

            older = commit("one", "refs/heads/main")
            tip = commit("two", "refs/heads/main")
            tagged = commit("pushed as a tag called main", "refs/tags/main")
            git("reset", "-q", "--hard", tip, cwd=work)
            branch = commit("on a branch of its own", "refs/heads/feat/other")
            for what, sha, passes in (("main's tip", tip, True), ("an older commit of main", older, True),
                                      ("a tag called main", tagged, False), ("another branch", branch, False)):
                with self.subTest(what=what):
                    checkout = tmp / sha
                    checkout.mkdir()
                    git("init", "-q", cwd=checkout)
                    git("remote", "add", "origin", remote.as_uri(), cwd=checkout)
                    git("fetch", "-q", "--no-tags", "--depth", "1", "origin", sha, cwd=checkout)
                    git("checkout", "-q", "FETCH_HEAD", cwd=checkout)
                    r = subprocess.run(["bash", "-e", "-c", lines], cwd=checkout, env=os.environ | {"COMMIT": sha}, capture_output=True, text=True)
                    self.assertEqual(r.returncode == 0, passes, r.stderr)

    def test_the_apk_that_is_signed_is_the_one_that_was_built(self):
        """An artifact goes by its name, and any job of the run can put another file under it. The job that built
        the APK says its SHA-256 as its output, which no other job can change, and the job with the key compares
        what it downloaded with that before the key is used."""
        apk = jobs("_app.yml")["apk"]
        self.assertIn("    outputs:\n      unsigned: ${{ steps.unsigned.outputs.sha256 }}\n", apk)
        said = [s for s in steps(apk) if "id: unsigned\n" in s]
        self.assertEqual(len(said), 1)
        self.assertIn('sha256sum android/app/build/outputs/apk/release/app-release-unsigned.apk', said[0])
        self.assertRegex(head("_app.yml"), r"    outputs:\n      unsigned:\n(        description: .+\n)?        value: \$\{\{ jobs\.apk\.outputs\.unsigned \}\}\n")
        for job, built in ((jobs("release.yml")["sign"], "needs.app.outputs.unsigned"), (jobs("_app.yml")["rehearse"], "needs.apk.outputs.unsigned")):
            named = [s.split("\n", 1)[0] for s in steps(job)]
            compared = [i for i, s in enumerate(steps(job)) if "sha256sum --check" in s]
            signs = [i for i, s in enumerate(steps(job)) if "scripts/sign-apk.sh" in s or "scripts/test-signing.sh" in s]
            self.assertEqual((len(compared), len(signs)), (1, 1), named)
            self.assertIn(f"          SHA256: ${{{{ {built} }}}}\n", steps(job)[compared[0]])
            self.assertIn('run: echo "$SHA256  $RUNNER_TEMP/unsigned/app-release-unsigned.apk" | sha256sum --check\n', steps(job)[compared[0]])
            self.assertLess(compared[0], signs[0], named)

    @unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "the workflow's own lines need git and bash")
    def test_a_version_that_is_out_is_not_signed_again(self):
        """A failed job can be run again days later. By then the version may be out, from another commit: the job
        with the key asks before the key is used, and not knowing is no yes."""
        sign = jobs("release.yml")["sign"]
        named = [s.split("\n", 1)[0] for s in steps(sign)]
        first, then = "name: still a version to release", "name: signed, with the key this step alone is handed"
        self.assertLessEqual({first, then}, set(named))
        self.assertLess(named.index(first), named.index(then))
        self.assertIn("          TAG: ${{ needs.version.outputs.tag }}\n", sign)
        lines = said_to_run(sign, "still a version to release")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            work, remote = tmp / "work", tmp / "remote.git"
            work.mkdir()
            git("init", "-q", "--bare", str(remote), cwd=tmp)
            git("init", "-q", cwd=work)
            git("remote", "add", "origin", str(remote), cwd=work)
            git("commit", "-q", "--allow-empty", "-m", "a commit", cwd=work)
            git("tag", "v1.2.2", cwd=work)
            git("tag", "v1.2.30", cwd=work)
            git("push", "-q", "origin", "HEAD:refs/heads/main", "--tags", cwd=work)

            def asked(tag: str = "v1.2.3"):
                r = subprocess.run(["bash", "-e", "-c", lines], cwd=work, env=os.environ | {"TAG": tag}, capture_output=True, text=True)
                return r.returncode, r.stdout + r.stderr

            self.assertEqual(asked(), (0, ""))
            git("tag", "v1.2.3", cwd=work)
            git("push", "-q", "origin", "--tags", cwd=work)
            self.assertEqual(asked(), (1, "v1.2.3 is out already: nothing is signed\n"))
            shutil.rmtree(remote)
            self.assertNotEqual(asked()[0], 0)

    def test_the_script_that_signs_says_nothing_of_the_key(self):
        """sign-apk.sh: no tracing, and the key in no here-document (the shell may write one to a file of its own)."""
        script = (ROOT / "android" / "scripts" / "sign-apk.sh").read_text()
        code = "".join(line for line in script.splitlines(keepends=True) if not line.lstrip().startswith("#"))
        for word in ("set -x", "xtrace", "<<", "echo \"$ANDROID_KEY", "pass:"):
            self.assertNotIn(word, code)
        self.assertIn("--ks-pass env:ANDROID_KEY_PASSWORD", code)

    @unittest.skipUnless(shutil.which("bash"), "the script that signs needs bash")
    def test_without_a_key_nothing_is_signed(self):
        """A build that was handed no key stops and says so, and leaves no file under the name of a signed APK: not
        the one it was given, not one from a run before."""
        with tempfile.TemporaryDirectory() as tmp:
            unsigned, signed = Path(tmp) / "app-release-unsigned.apk", Path(tmp) / "signed.apk"
            unsigned.write_bytes(b"an APK")
            for given in ({}, {"ANDROID_KEYSTORE_BASE64": "a2V5"}, {"ANDROID_KEY_PASSWORD": "a password"}, {"ANDROID_KEYSTORE_BASE64": "", "ANDROID_KEY_PASSWORD": ""}):
                with self.subTest(given=sorted(given)):
                    signed.write_bytes(b"an older run's")
                    env = {k: v for k, v in os.environ.items() if k not in self.KEY} | given
                    r = subprocess.run(["bash", str(ROOT / "android" / "scripts" / "sign-apk.sh"), str(unsigned), str(signed)], env=env, capture_output=True, text=True)
                    self.assertEqual(r.returncode, 1, r.stderr)
                    self.assertIn("no key: ANDROID_KEYSTORE_BASE64 and ANDROID_KEY_PASSWORD are not both set. Nothing is signed", r.stderr)
                    self.assertFalse(signed.exists())
                    self.assertEqual(unsigned.read_bytes(), b"an APK")
                    self.assertNotIn("a password", r.stdout + r.stderr)

    def test_nothing_goes_out_before_the_app_is_signed(self):
        """The image is pushed only after the app was built, signed and checked, and the release is made after both:
        an app that does not build, or a key that is not there, leaves no image, no tag and no release. The key is
        used last of all that can fail without it: the signing waits for the image's smoke test too."""
        release = jobs("release.yml")
        self.assertEqual(needs(release["app"]), {"version"})
        self.assertEqual(needs(release["sign"]), {"version", "smoke", "app"})
        self.assertEqual(needs(release["image"]), {"version", "smoke", "sign"})
        self.assertEqual(needs(release["release"]), {"version", "image", "sign"})
        self.assertEqual({name for name, job in release.items() if ": write" in job}, {"image", "release"})
        for name in ("app", "sign", "image", "release"):
            self.assertIn("\n    if: needs.version.outputs.release == 'true'\n", release[name])

    def test_the_release_carries_the_apk_that_was_checked(self):
        """The job that makes the release takes the signed APK from the job that checked it, compares it with the
        SHA-256 that job said, and attaches it as the release is made: one call, so a release is made once, whole."""
        release = jobs("release.yml")
        self.assertIn("sha256: ${{ steps.apk.outputs.sha256 }}", release["sign"])
        made = release["release"]
        self.assertIn("SHA256: ${{ needs.sign.outputs.sha256 }}", made)
        self.assertIn("sha256sum --check", made)
        self.assertLess(made.index("sha256sum --check"), made.index("gh release create"))
        self.assertEqual(made.count("gh release create"), 1)
        self.assertNotIn("gh release upload", made)
        for action in re.findall(r"uses: (\S+)", made):                 # this job may write, and holds the signed APK
            self.assertRegex(action, r"^actions/(checkout|download-artifact)@[0-9a-f]{40}$")
        self.assertRegex(made, r'gh release create "\$TAG" "\$APK" "\$APK\.sha256" ')

    def test_the_certificate_is_written_the_same_everywhere(self):
        """The release key's certificate (public): what the workflow checks the signed APK against is what the two
        pages tell a pilot to look for."""
        colons = r"(?:[0-9A-F]{2}:){31}[0-9A-F]{2}"
        pinned = re.findall(rf"^          CERTIFICATE: ({colons})$", (WORKFLOWS / "release.yml").read_text(), flags=re.M)
        self.assertEqual(len(pinned), 1)
        for page in ("android/README.md", "docs/releases.md"):
            text = (ROOT / page).read_text()
            self.assertEqual(set(re.findall(colons, text)), set(pinned), page)
            self.assertLessEqual(set(re.findall(r"\b[0-9a-f]{64}\b", text)), {pinned[0].replace(":", "").lower()}, page)
            self.assertIn(pinned[0].replace(":", "").lower(), text, page)   # as apksigner prints it

    def test_a_pull_request_meets_no_secret(self):
        """What runs on a pull request (a fork's too) names no secret and no environment, and no workflow runs a pull
        request's code with the repository's own rights."""
        for f in WORKFLOWS.glob("*.yml"):
            text = f.read_text()
            self.assertNotIn("pull_request_target", text, f.name)
            if f.name != "release.yml":
                self.assertNotIn("secrets", text, f.name)
                self.assertNotIn("environment:", text, f.name)
                self.assertNotIn(": write", text, f.name)

    def test_a_release_builds_the_app_as_a_pull_request_did(self):
        """One workflow builds the app, for a pull request and for a release: the versionCode's check and the two
        builds in one job, the release build's signing rehearsed with a throwaway key in another, the tests in a
        third. The job that makes the APK a release signs runs the JDK and Gradle on the commit and nothing else:
        what the tests fetch as they run (a Python package, ffmpeg) is in their own job. The rehearsal runs where a
        release signs: a job that sets nothing up, with the runner's own JDK and build tools. A release's build takes
        nothing from a cache."""
        self.assertIn("    uses: ./.github/workflows/_app.yml\n", jobs("android.yml")["build"])
        app = jobs("release.yml")["app"]
        self.assertIn("    uses: ./.github/workflows/_app.yml\n", app)
        self.assertIn("      cache: false\n", app)
        built = jobs("_app.yml")
        self.assertEqual(set(built), {"apk", "rehearse", "test"})
        for line in ("bash .github/scripts/app-version.sh", ":app:assembleRelease"):
            self.assertIn(line, built["apk"])
            self.assertNotIn(line, built["rehearse"] + built["test"])
        self.assertIn('run: android/scripts/test-signing.sh "$RUNNER_TEMP/unsigned/app-release-unsigned.apk" "$RUNNER_TEMP/debug/app-debug.apk"\n', built["rehearse"])
        self.assertEqual(needs(built["rehearse"]), {"apk"})
        used = {name: re.findall(r"uses: (\S+)", built[name]) for name in ("apk", "rehearse")}
        self.assertEqual(sorted(a.split("@")[0] for a in used["apk"]),
                         ["actions/checkout", "actions/setup-java", "actions/upload-artifact", "actions/upload-artifact", "gradle/actions/setup-gradle"])
        self.assertEqual(sorted(a.split("@")[0] for a in used["rehearse"]), ["actions/checkout", "actions/download-artifact", "actions/download-artifact"])
        for action in used["apk"] + used["rehearse"]:                   # each at a commit: a tag can be moved
            self.assertRegex(action, r"@[0-9a-f]{40}$")
        self.assertEqual(set(used["rehearse"]), {a for a in re.findall(r"uses: (\S+)", jobs("release.yml")["sign"]) if "upload" not in a})
        for word in ("pip ", "apt-get", "npm", "curl", "wget", "docker", "sudo"):
            self.assertNotIn(word, built["apk"] + built["rehearse"])
        for name in ("apk", "test"):
            self.assertRegex(built[name], r"- uses: gradle/actions/setup-gradle@\S+( +#.*)?\n        if: inputs\.cache\n")
        for job in built.values():
            self.assertIn("persist-credentials: false", job)
            self.assertNotRegex(job, r"with:\n(          .+\n)*          cache:")   # setup-java's own cache
        self.assertIn(":core:test :app:testDebugUnitTest", built["test"])
        paths = re.findall(r"paths: (\[.*?\])", (WORKFLOWS / "android.yml").read_text(), flags=re.S)
        self.assertEqual(len(paths), 2)
        for listed in paths:                                            # a change to how it is built builds it
            for path in ('"android/**"', '".github/workflows/_app.yml"', '".github/scripts/app-version.sh"'):
                self.assertIn(path, listed)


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
