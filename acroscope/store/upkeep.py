"""The store's part of keeping the data dir tidy: a deleted clip's trash/<date>/ emptied after TRASH_DAYS (a clip
ingest could not read, in its broken/, after BROKEN_DAYS), and the
database copied into state/ so clips and index restore from one snapshot. `acroscope housekeeping` runs these with
ingest's (originals past retention) and share's (expired links).
"""
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import sessions
from ..config import DATA_DIR


STATE_DIR = DATA_DIR / "state"
TRASH_DAYS = 7             # a deleted clip waits this long in trash/<date>/ (edits.delete_clip)
BROKEN_DAYS = 90           # one ingest could not read, in trash/<date>/<session>/broken/: the phone frees the card once
                           # its batch is done, so it can be the only copy left (as long as an original, ORIGINAL_DAYS)


def cleanup_trash(root: Path | None = None, today: str | None = None, days: int = TRASH_DAYS, log=print,
                  broken_days: int = BROKEN_DAYS) -> list[str]:
    """Empty the trash/<date>/ folders older than `days` (what edits.delete_clip and ingest put there), all but the
    clips ingest could not read (<session>/broken/), which wait `broken_days`. Returns the dates anything went from."""
    root = root or DATA_DIR / "trash"
    today_d = datetime.fromisoformat(today).date() if today else datetime.now(timezone.utc).date()
    gone = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        try:
            day = datetime.fromisoformat(d.name).date()
        except ValueError:
            continue                                   # not one of ours
        age = (today_d - day).days
        if not d.is_dir() or d.is_symlink() or age <= days:
            continue
        if age > broken_days:
            shutil.rmtree(d)
            gone.append(d.name)
            log(f"trash emptied: {d.name}")
            continue
        went = False
        for s in sorted(d.iterdir()):
            for p in sorted(s.iterdir()) if s.is_dir() and not s.is_symlink() else [s]:
                if p.name == "broken" and p.parent != d and p.is_dir() and not p.is_symlink():
                    continue
                shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
                went = True
            if s.is_dir() and not s.is_symlink() and not any(s.iterdir()):
                s.rmdir()
        if not any(d.iterdir()):
            d.rmdir()
        if went:
            gone.append(d.name)
            log(f"trash emptied: {d.name} (its unreadable clips, if any, wait {broken_days} days)")
    return gone


def backup_db(keep: int = 7) -> Path | None:
    """A consistent copy of the database into the data dir's state/, so clips and index restore together."""
    db = sessions.store()
    if not hasattr(db, "backup_to"):
        return None
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    dst = STATE_DIR / f"acroscope-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.db"
    db.backup_to(dst)
    old = sorted(STATE_DIR.glob("acroscope-*.db"))[:-keep]
    for p in old:
        p.unlink()
    return dst
