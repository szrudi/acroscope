"""A device's side of the drop (#75) for the tests: the desktop companion's own client (#136), loaded from the one
file a pilot runs (desktop/acroscope_companion.py). The drop has two clients, the Android app's in Kotlin and this
one in Python: the tests here and the companion speak through the same code.

    POST   /drop/batches/<batch>/files          Upload-Length, Upload-Metadata: filename <base64>   -> 201, Location
    HEAD   <location>                                                                             -> Upload-Offset
    PATCH  <location>                           Upload-Offset, the bytes                          -> 204, Upload-Offset
    POST   /drop/batches/<batch>/commit         {"files": {name: bytes}}                          -> the batch's status
    POST   /drop/fingerprints                   {"fingerprints": [...]}                           -> {"have": [...], "arriving": [...]}

every request with `Authorization: Bearer <the device's token>` and `Tus-Resumable: 1.0.0`."""
import importlib.util
import sys
from pathlib import Path

COMPANION = Path(__file__).resolve().parent.parent / "desktop" / "acroscope_companion.py"


def _load():
    """The companion as a module, once per process: it is no part of the package and is run as a file."""
    spec = importlib.util.spec_from_file_location("acroscope_companion", COMPANION)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[spec.name]
        raise
    return module


companion = sys.modules.get("acroscope_companion") or _load()
DropClient, upload_url = companion.DropClient, companion.upload_url
