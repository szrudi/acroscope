"""acroscope: each FPV flight's DVR clip and blackbox log brought together, to find, play, tag, measure and share."""
import re
from pathlib import Path

# The version, written here and nowhere else: pyproject.toml takes it from this line, and so does the release
# workflow, by the line's shape (.github/scripts/release-version.sh). A plain X.Y.Z on main is released once its
# tests have passed; X.Y.Z.devN is the next one in the making and releases nothing (docs/releases.md).
__version__ = "0.1.0.dev0"


def commit_of(package: Path) -> str:
    """The commit a copy of the package is a build of, '' when nothing says: the COMMIT file an image's build wrote
    beside it (the Dockerfile), else the checkout it runs from, read off its .git as git keeps it (HEAD, and the
    ref HEAD names, loose or packed; a worktree's .git is a file naming its own folder, whose branches are the main
    checkout's). No git is run: the image has none, and this is read at every import. A repository that keeps its
    refs another way (git's reftable format) names none here.
    """
    try:
        said = (package / "COMMIT").read_text().strip() if (package / "COMMIT").is_file() else ""
        if not said:
            git = package.parent / ".git"
            if git.is_file():
                folder = git.read_text().partition("gitdir:")[2].strip()
                if not folder:
                    return ""
                git = package.parent / folder
            said = (git / "HEAD").read_text().strip()
            if said.startswith("ref:"):
                ref = said[4:].strip()
                shared = git / (git / "commondir").read_text().strip() if (git / "commondir").is_file() else git
                if (shared / ref).is_file():
                    said = (shared / ref).read_text().strip()
                else:
                    packed = (shared / "packed-refs").read_text().splitlines() if (shared / "packed-refs").is_file() else []
                    said = next((line.split()[0] for line in packed if line.split()[1:] == [ref]), "")
    except (OSError, ValueError):                 # unreadable, or bytes that are no text
        return ""
    return said if re.fullmatch(r"[0-9a-f]{7,64}", said) else ""


# read once: a checkout that moves on under a running server does not change which build that server is
COMMIT = commit_of(Path(__file__).resolve().parent)
