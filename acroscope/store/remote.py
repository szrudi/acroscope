"""A client of a running acroscope server: the same methods as db.Db, over its JSON API.

Used by the CLI when ACROSCOPE_URL (or ~/.config/acroscope/url) names a server: the store operations map to the
server's endpoints, and the commands that need the clips, the logs or the cache go through cli() (POST /api/cli)
with frames and sheets fetched back through fetch() (GET /api/file). Nothing on the client machine needs the data.
"""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request


class RemoteError(RuntimeError):
    pass


class Remote:
    def __init__(self, url: str, token: str = ""):
        # a header carries one line of plain ASCII, and refuses anything else with an error that quotes it: said
        # here instead, without what was found
        if token and not re.fullmatch(r"[!-~]+", token):
            raise RemoteError(f"the token for {url} is no token: one line of plain ASCII with no space in it, in ACROSCOPE_TOKEN or as the one line of "
                              "~/.config/acroscope/token (a file that can be read)")
        self.url, self._token = url.rstrip("/"), token

    def __repr__(self):
        return f"server {self.url}"

    def _open(self, url: str, data: bytes | None = None, method: str = "GET"):
        """One request to the server, with its token when the client has one. The token goes to the server it is for
        and no further: where the answer sends the client on (a proxy's login on another host), it is left behind."""
        req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"} if data is not None else {})
        if self._token:
            req.add_unredirected_header("Authorization", f"Bearer {self._token}")
        return urllib.request.urlopen(req, timeout=600)

    @staticmethod
    def _said(e: urllib.error.HTTPError) -> str:
        """What a refusal says: the server's own words when it gave them."""
        try:
            return json.loads(e.read()).get("error", str(e))
        except Exception:  # noqa: BLE001
            return str(e)

    def _call(self, method: str, path: str, body: dict | None = None, **query):
        q = {k: v for k, v in query.items() if v is not None}
        url = self.url + path + ("?" + urllib.parse.urlencode(q) if q else "")
        data = json.dumps(body).encode() if body is not None else None
        try:
            with self._open(url, data, method) as r:
                out = json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raise RemoteError(f"{method} {path}: {self._said(e)}") from None
        except urllib.error.URLError as e:
            raise RemoteError(f"{self.url}: {e.reason}") from None
        if isinstance(out, dict) and "error" in out and len(out) == 1:
            raise RemoteError(f"{method} {path}: {out['error']}")
        return out

    def _s(self, session: str) -> str:
        return "/api/session/" + urllib.parse.quote(session, safe="")

    def sessions(self) -> list[dict]:
        return self._call("GET", "/api/sessions")

    def exists(self, session: str) -> bool:
        return any(s["session"] == session for s in self.sessions())

    def load(self, session: str) -> dict:
        return self._call("GET", self._s(session) + "/data")

    def set_note(self, session, note, video=None):
        self._call("POST", self._s(session) + "/note", {"note": note, **({"video": video} if video else {})})

    def describe(self, session, **what) -> dict:
        """`place`, `tags`, `note` and `date`, those named: {session, date, place, tags, note} as it is after."""
        return self._call("POST", self._s(session) + "/describe", what)

    def places(self) -> list[dict]:
        return self._call("GET", "/api/places")

    def set_place(self, name, color=None) -> dict:
        return self._call("POST", "/api/places", {"name": name, "color": color})

    def rename_place(self, old, new) -> dict:
        return self._call("POST", "/api/places", {"name": old, "rename": new})

    def delete_place(self, name) -> bool:
        return self._call("DELETE", "/api/places/" + urllib.parse.quote(name, safe=""))["removed"]

    def attach(self, session, bbl):
        return self._call("POST", self._s(session) + "/blackbox", {"add": [bbl]})

    def detach(self, session, bbl):
        return self._call("POST", self._s(session) + "/blackbox", {"remove": [bbl]})

    def move_log(self, session, bbl, to):
        return self._call("POST", self._s(session) + "/move-log", {"bbl": bbl, "to": to})

    def set_match(self, session, video, bbl, arm, offset, note=""):
        return self._call("POST", self._s(session) + "/match", {"video": video, "bbl": bbl, "arm": arm, "offset": offset, "note": note})

    def unmatch(self, session, video, arm=None) -> int:
        return self._call("DELETE", self._s(session) + "/match", video=video, arm=arm)["removed"]

    def tag(self, session, video, start, end, title, tags, note="", metrics=None, mid=None) -> dict:
        return self._call("POST", self._s(session) + "/moment", {"id": mid, "video": video, "start": start, "end": end,
                                                                  "title": title, "tags": tags, "note": note, "metrics": metrics})

    def untag(self, session, mid) -> bool:
        return self._call("DELETE", self._s(session) + "/moment/" + urllib.parse.quote(mid))["removed"]

    def purge(self, session, video=None, days=0) -> list[dict]:
        return self._call("POST", self._s(session) + "/purge", {"video": video, "days": days})

    def tags(self) -> dict:
        return self._call("GET", "/api/tags")

    def rename_session(self, session, new) -> dict:
        return self._call("POST", self._s(session) + "/rename", {"name": new})

    def move_clip(self, session, video, to) -> dict:
        return self._call("POST", self._s(session) + "/move", {"video": video, "to": to})

    def delete_session(self, session) -> dict:
        return self._call("DELETE", self._s(session))

    def delete_clip(self, session, video) -> dict:
        return self._call("DELETE", self._s(session) + "/clip", video=video)

    def merge_sessions(self, session, into) -> dict:
        return self._call("POST", self._s(session) + "/merge", {"into": into})

    def cli(self, args: list[str]) -> dict:
        """{stdout, stderr, code} of a CLI command run on the server: started as a job and polled, so a command
        that runs for many minutes (automatch over a whole session) outlasts no read timeout. A server from
        before jobs answers with the result straight away."""
        r = self._call("POST", "/api/cli", {"args": args, "async": True})
        if "job" not in r:
            return r
        jid, wait = r["job"], 0.2
        while True:
            time.sleep(wait)
            wait = min(wait * 1.5, 2.0)
            r = self._call("GET", "/api/cli/" + jid)
            if r.get("done"):
                return {k: r[k] for k in ("stdout", "stderr", "code")}

    def fetch(self, path: str, dest):
        """A file the server's CLI made (under its cache dir) into `dest`."""
        q = urllib.parse.urlencode({"path": path})
        try:
            with self._open(self.url + "/api/file?" + q) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            raise RemoteError(f"GET /api/file: {self._said(e)}") from None
        except urllib.error.URLError as e:
            raise RemoteError(f"{self.url}: {e.reason}") from None
        with open(dest, "wb") as f:
            f.write(data)
        return dest

    def fetch_log(self, name: str, dest):
        """A .bbl as it is (GET /blackbox/<file>, the player's ⤓) into `dest`. Nothing is written when it is refused."""
        try:
            with self._open(self.url + "/blackbox/" + urllib.parse.quote(name)) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            raise RemoteError(f"GET /blackbox/{name}: {self._said(e)}") from None
        except urllib.error.URLError as e:
            raise RemoteError(f"{self.url}: {e.reason}") from None
        with open(dest, "wb") as f:
            f.write(data)
        return dest

    def batches(self) -> list[dict]:
        """The batches the server's database has. Its inbox also lists what a device is still uploading: staged
        there, no batch of the store's yet."""
        return [b for b in self._call("GET", "/api/inbox") if b.get("status") != "uploading"]

    def devices(self) -> list[dict]:
        return self._call("GET", "/api/devices")["devices"]

    def add_device(self, name: str) -> dict:
        return self._call("POST", "/api/devices", {"name": name})

    def revoke_device(self, device: str) -> bool:
        return self._call("DELETE", "/api/devices/" + urllib.parse.quote(device, safe=""))["revoked"]

    def names_on(self, date: str) -> list[str]:
        return [v["name"] for s in self.sessions() for v in self.load(s["session"])["videos"] if (v.get("name") or "").startswith(date + "_")]

    def set_category(self, name, color=None) -> dict:
        return self._call("POST", "/api/tag-categories", {"name": name, "color": color})

    def set_tag(self, name, category, color=None) -> dict:
        return self._call("POST", "/api/tags", {"name": name, "category": category, "color": color})

    def delete_tag(self, name) -> bool:
        return self._call("DELETE", "/api/tags/" + urllib.parse.quote(name, safe=""))["removed"]

    def delete_category(self, name) -> bool:
        return self._call("DELETE", "/api/tag-categories/" + urllib.parse.quote(name, safe=""))["removed"]

    def tricks(self, craft=None) -> dict:
        return self._call("GET", "/api/tricks", craft=craft)

    # the settings the server keeps, and the endpoint each is behind (the tricks layer, the OSD profiles)
    SETTINGS = {"tricks": ("/api/tricks/layer", "layer"), "osd": ("/api/osd/doc", "doc")}

    def _setting_path(self, key: str) -> tuple[str, str]:
        if key not in self.SETTINGS:
            raise RemoteError(f"setting {key!r}: the server keeps only {', '.join(self.SETTINGS)}")
        return self.SETTINGS[key]

    def setting(self, key: str) -> dict | None:
        path, field = self._setting_path(key)
        r = self._call("GET", path)
        return {"value": r[field], "updated_at": r["updated_at"]} if r.get("updated_at") else None

    def set_setting(self, key: str, value, etag: str | None = None) -> dict:
        path, field = self._setting_path(key)
        r = self._call("POST", path, value, etag=etag)
        return {"value": r[field], "updated_at": r["updated_at"]}

    def delete_setting(self, key: str) -> bool:
        return self._call("DELETE", self._setting_path(key)[0])["removed"]

    def tag_usage(self, session=None) -> dict:
        return self._call("GET", "/api/tag-usage", session=session)

    # the server does these against its own mount of the data dir
    def refresh(self, session: str, probe_videos: bool = True) -> dict:
        return self._call("POST", self._s(session) + "/refresh", {"probe": probe_videos})

    def scan(self) -> list[dict]:
        return self._call("POST", "/api/scan")

    def import_json(self, session: str | None = None) -> list[dict]:
        return self._call("POST", "/api/import", {"session": session})
