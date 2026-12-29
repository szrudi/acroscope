"""A clip's fingerprint (#135): what tells one recording from every other, on a card and on the server alike.

SHA-256 over the clip's size (eight bytes, big-endian), its first PIECE bytes and its last PIECE: what the companion
app works out on the card (android/core/.../Fingerprint.kt), so a device can ask the server about a clip it holds
without sending it (`ingest.drop.known`). Two recordings differ in their first frames, and a finished clip's last
bytes are its index with its own times; the middle is not read, so a clip costs two MiB whatever its length.
tests/data/fingerprints.json holds the vectors both sides check.

The server works a fingerprint out from bytes that are its own: at a drop's commit, when ingest takes a clip out of
the inbox, and for the clips it held before it kept fingerprints (`backfill`). They are in the database by the batch
that brought the clip (the `fingerprints` table) and, of a clip its batch took in, stay there whatever becomes of
the clip: one deleted since, its bin emptied, still went up.

Always from the clip as it came: never from its encode (one made ahead of the commit neither, `prepare`), nor from
the rebuild of a recording that never finished. It is not `drop.file_stamp` either, which tells a preparation which
file on the server's disk it is of without reading it: a fingerprint is of the bytes, the same on the card.
"""
import hashlib
import os
import re
import struct

from ..store import sessions
from ..config import DATA_DIR


PIECE = 1 << 20
_HEX = re.compile(r"[0-9a-f]{64}")


def ok(fingerprint) -> bool:
    """Whether this is a fingerprint as it is written: the digest's 64 hex digits, lower case."""
    return isinstance(fingerprint, str) and _HEX.fullmatch(fingerprint) is not None


def _read(fd: int, n: int, at: int) -> bytes:
    """Up to `n` bytes of an open file from `at`: fewer only where the file ends."""
    out = bytearray()
    while len(out) < n:
        piece = os.pread(fd, n - len(out), at + len(out))
        if not piece:
            break
        out += piece
    return bytes(out)


def of(path) -> str:
    """The fingerprint of the file at `path`, opened without following a link. A file shorter than two pieces is
    read once, whole."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        size = os.fstat(fd).st_size
        sha = hashlib.sha256(struct.pack(">q", size))
        head = _read(fd, PIECE, 0)
        sha.update(head)
        sha.update(_read(fd, PIECE, max(len(head), size - PIECE)))
        return sha.hexdigest()
    finally:
        os.close(fd)


def backfill() -> int:
    """The fingerprints of the clips held from before the server kept them, from the bytes as each came, wherever
    those still are: a clip's original, the trash's copy of one too short to keep or unreadable (not of one that
    was rebuilt: the rebuild lies there), the original a deleted clip took into the Bin, by itself or with its
    session deleted whole. Housekeeping runs it before it lets anything go. How many were noted: a clip whose bytes
    are gone stays without, and is looked for again the next time."""
    db = sessions.store()
    noted = 0
    for batch, source, place in db.unprinted():
        try:
            fingerprint = of(DATA_DIR / place)
        except OSError:                                    # past its days, or emptied with the trash
            continue
        db.note_fingerprint(batch, source, fingerprint)
        noted += 1
    return noted
