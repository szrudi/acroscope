"""Stand-ins for what the desktop companion (#136) meets and the tests cannot plug in: the pilot at the terminal, a
flight controller on the line, a connection that breaks, and a server that answers wrongly."""
import errno
import json
import socket
import struct
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from tests.drop_client import companion
except ImportError:
    from drop_client import companion


LOG = b"H Product:Blackbox flight data recorder by Nicholas Sherlock\nH Craft name:OttO\nH Board information:BEFH BETAFPVG473_V2\n"


def log(n: int = 9000, seed: int = 1) -> bytes:
    """A flash's worth of log: it starts like one, and its bytes differ with `seed`."""
    return LOG + bytes((i * 7 + seed) % 251 for i in range(n))


class Pilot:
    """The pilot at the terminal: an answer for each question that holds one of the given words (a callable is asked
    at that moment, so a test can change the card or the quad while the question stands), the default for every
    other, and for an empty answer: that is Enter. What was asked is kept."""
    def __init__(self, **answers):
        self.answers, self.asked = answers, []

    def __call__(self, question: str, default: str = "") -> str:
        self.asked.append(question)
        for word, answer in self.answers.items():
            if word.replace("_", " ") in question:
                typed = answer() if callable(answer) else answer
                return typed if typed.strip() else default
        return default

    def was_asked(self, word: str) -> list[str]:
        return [q for q in self.asked if word in q]


class FakeFc:
    """A flight controller on the other end of the line (android/core's FakeFc, as far as the companion goes): it
    answers the commands the downloader uses out of a flash the test sets, and misbehaves on request."""
    def __init__(self, flash: bytes = b""):
        self.flash, self.present, self.ready, self.craft = flash, True, True, "OttO"
        self.board = b"S474" + bytes(4) + bytes([9]) + b"STM32G47X" + bytes([14]) + b"BETAFPVG473_V2"
        self.temps = [41]                 # one per status request, the last one repeated
        self.asked = []                   # every request, as "<command>" or "read@<address>+<size>"
        self.noise = b""                  # sent before every reply
        self.spoil = None                 # (command, reply) -> the reply sent instead, or None for none at all
        self.erase_answers = True         # False: the erase command gets no reply
        self.busy_polls = 0               # summaries after an erase that still say not ready
        self.erase_never_ends = False
        self.gone = False                 # unplugged: nothing more goes out or comes in
        self.closed = False
        self._in, self._out, self._erasing = b"", b"", False

    def write(self, data: bytes) -> None:
        if self.gone:
            raise OSError(errno.EIO, "the line is gone")
        self._in += data
        while len(self._in) >= 9:
            assert self._in[:3] == b"$X<", "not a request"
            _, command, size = struct.unpack("<BHH", self._in[3:8])
            if len(self._in) < 9 + size:
                return
            assert companion.crc8(self._in[3:8 + size]) == self._in[8 + size], "a request with a bad checksum"
            payload, self._in = self._in[8:8 + size], self._in[9 + size:]
            reply = self._answer(command, payload)
            if reply is not None and self.spoil is not None:
                reply = self.spoil(command, reply)
            if reply is not None:
                self._out += self.noise + reply

    def _summary(self, ready: bool, used: int) -> bytes:
        flags = (1 if ready else 0) | (2 if self.present else 0)
        return companion.frame(companion.MSP_DATAFLASH_SUMMARY, struct.pack("<BIII", flags, 64, 16 << 20, used), b">")

    def _answer(self, command: int, payload: bytes):
        c = companion
        self.asked.append(f"read@{struct.unpack('<I', payload[:4])[0]}+{struct.unpack('<H', payload[4:6])[0]}" if command == c.MSP_DATAFLASH_READ else str(command))
        if command == c.MSP_DATAFLASH_SUMMARY:
            if self._erasing:
                if self.busy_polls > 0 or self.erase_never_ends:
                    self.busy_polls -= 1
                    return self._summary(False, len(self.flash))
                self._erasing, self.flash = False, b""
            return self._summary(self.ready, len(self.flash))
        if command == c.MSP_NAME:
            return c.frame(command, self.craft.encode(), b">")
        if command == c.MSP_BOARD_INFO:
            return c.frame(command, self.board, b">")
        if command == c.MSP_STATUS:
            t = self.temps.pop(0) if len(self.temps) > 1 else self.temps[0]
            return c.frame(command, bytes(15) + bytes([1, 0x55, 26]) + bytes(4) + bytes([0]) + struct.pack("<h", t), b">")
        if command == c.MSP_DATAFLASH_READ:
            at, want = struct.unpack("<IH", payload[:6])
            piece = self.flash[at:at + want]
            return c.frame(command, struct.pack("<IHB", at, len(piece), 0) + piece, b">")
        if command == c.MSP_DATAFLASH_ERASE:
            self._erasing = True
            return c.frame(command, b"", b">") if self.erase_answers else None
        return c.frame(command, b"", b"!")

    def read(self, timeout: float) -> bytes:
        if self.gone:
            raise OSError(errno.EIO, "the line is gone")
        out, self._out = self._out[:300], self._out[300:]      # in dribbles, as a serial line gives them
        return out

    def close(self) -> None:
        self.closed = True


class Cutter:
    """A way to the server that breaks: it passes every connection on to `port`, and cuts the ones `cut` picks.
    `cut(n, head)` is asked once per connection with its number and the request's first line and headers; it answers
    how many of the request's bytes pass before both ends are closed (None: all of them), or "answer" to pass the
    whole request and close before a byte of the answer is passed back."""
    def __init__(self, port: int, cut=lambda n, head: None):
        self.to, self.cut, self.heads, self.passed = port, cut, [], []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client):
        server = socket.create_connection(("127.0.0.1", self.to))
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                got = client.recv(65536)
                if not got:
                    return
                head += got
            n = len(self.heads)
            self.heads.append(head.split(b"\r\n\r\n")[0].decode("latin-1"))
            self.passed.append(0)
            limit = self.cut(n, self.heads[n])
            back = threading.Thread(target=self._back, args=(server, client, limit == "answer"), daemon=True)
            back.start()
            data = head
            while data:
                if isinstance(limit, int) and self.passed[n] + len(data) >= limit:
                    server.sendall(data[:limit - self.passed[n]])
                    self.passed[n] = limit
                    return
                server.sendall(data)
                self.passed[n] += len(data)
                data = client.recv(65536)
            back.join(10)
        except OSError:
            pass
        finally:
            for s in (client, server):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                s.close()

    @staticmethod
    def _back(server, client, swallow: bool):
        try:
            while True:
                got = server.recv(65536)
                if not got:
                    break
                if swallow:                             # the server answered: the client never hears it
                    client.shutdown(socket.SHUT_RDWR)
                    break
                client.sendall(got)
        except OSError:
            pass

    def close(self):
        self.sock.close()


class WrongDrop:
    """A drop that is not to be believed: it holds what is sent to it in memory and answers as the real one does,
    except where the test puts another answer in `say`: {(method, path): (request body) -> (status, headers, body)}.
    `asked` keeps every request's method and path."""
    def __init__(self):
        self.say, self.asked, self.files, self.batches, self.have = {}, [], {}, {}, set()
        drop = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _answer(self, status, headers=None, body=b""):
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _json(self, obj, status=200):
                self._answer(status, {"Content-Type": "application/json"}, json.dumps(obj).encode())

            def _any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                drop.asked.append((self.command, self.path))
                other = drop.say.get((self.command, self.path)) or drop.say.get((self.command, "*"))
                if other:
                    return self._answer(*other(body))
                parts = self.path.strip("/").split("/")
                if self.path == "/drop/device":
                    return self._json({"id": "d0000000001", "name": "laptop", "quota": 1 << 40, "staged": 0, "max_file": 4 << 30})
                if self.path == "/drop/batches":
                    return self._json([{"id": b, **st} for b, st in drop.batches.items()])
                if self.path == "/drop/fingerprints":
                    asked = json.loads(body)["fingerprints"]
                    return self._json({"have": [f for f in asked if f in drop.have], "arriving": []})
                if len(parts) == 4 and parts[3] == "files" and self.command == "POST":
                    import base64
                    name = base64.b64decode(self.headers["Upload-Metadata"].split(" ")[1]).decode()
                    key = (parts[2], name)
                    drop.files.setdefault(key, [int(self.headers["Upload-Length"]), b""])
                    return self._answer(201, {"Location": f"/drop/batches/{parts[2]}/files/{name}", "Upload-Offset": str(len(drop.files[key][1]))})
                if len(parts) == 5 and parts[3] == "files":
                    key = (parts[2], parts[4])
                    if self.command == "DELETE":
                        return self._answer(204 if drop.files.pop(key, None) else 404)
                    if key not in drop.files:
                        return self._json({"error": "not declared"}, 404)
                    if self.command == "PATCH":
                        drop.files[key][1] += body
                    return self._answer(204 if self.command == "PATCH" else 200, {"Upload-Offset": str(len(drop.files[key][1]))})
                if len(parts) == 4 and parts[3] == "commit":
                    drop.batches[parts[2]] = {"status": "pending"}
                    return self._json({"id": parts[2], "status": "pending"})
                self._json({"error": "not found"}, 404)

            do_GET = do_POST = do_HEAD = do_PATCH = do_DELETE = _any

        class Quiet(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                if not isinstance(sys.exc_info()[1], ConnectionError):       # a client that hung up is part of the tests
                    super().handle_error(request, client_address)

        self.httpd = Quiet(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
