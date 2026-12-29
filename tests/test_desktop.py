"""The desktop companion's parts (#136), each on its own: that the one file stands alone, the names and rules it
shares with the server and the Android app (the same vectors), the pairing code, MSP and the quad's flash against a
stand-in controller, where a card and a quad are looked for on each system, and its state. A flying day against a
real server is in tests/test_desktop_day.py."""
import ast
import errno
import json
import os
import random
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

try:
    from tests.drop_client import COMPANION, companion
    from tests.desktop_standins import FakeFc, log
except ImportError:
    from drop_client import COMPANION, companion
    from desktop_standins import FakeFc, log


VECTORS = json.loads((Path(__file__).parent / "data" / "fingerprints.json").read_text(encoding="utf-8"))
TOKEN = "sII2Bs1adMHfku5e1T3FYIh9W1U7m8OASln7pIJCU08"
AT = datetime(2026, 10, 10, 12, 30, 23, tzinfo=timezone(timedelta(hours=2)))
POSIX = os.name == "posix"


def pattern(n: int, seed: int) -> bytes:
    period = bytes((i * 31 + seed) % 251 for i in range(251))
    return (period * (n // 251 + 1))[:n]


class Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)


class StandsAloneTest(Tmp):
    """One file a pilot fetches and runs: nothing of acroscope and nothing to install."""
    # what one system has and another lacks: imported where it is used, never at the top
    ONE_SYSTEMS = {"termios", "tty", "fcntl", "msvcrt", "ctypes", "pwd", "grp", "winreg", "resource", "readline", "_winapi"}

    def test_it_imports_the_standard_library_and_nothing_else(self):
        tree = ast.parse(COMPANION.read_text(encoding="utf-8"))
        names = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                names |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                self.assertEqual(n.level, 0, "a relative import: the file is run alone")
                names.add((n.module or "").split(".")[0])
        self.assertEqual(names - set(sys.stdlib_module_names), set())
        self.assertNotIn("acroscope", names)

    @unittest.skipIf(sys.version_info < (3, 12), "Python 3.11 itself would have refused the file")
    def test_no_f_string_needs_a_newer_python(self):
        """Since 3.12 an f-string may reuse its own quote inside its braces, and hold a backslash, a comment or a
        line break there. Python 3.11 takes none of that, and `ast.parse(feature_version=...)` does not tell."""
        import tokenize
        inside = []
        with open(COMPANION, "rb") as f:
            for tok in tokenize.tokenize(f.readline):
                where = f"line {tok.start[0]}: {tok.line.strip()}"
                if tok.type == tokenize.FSTRING_START:
                    for quote in inside:
                        self.assertNotIn(quote, tok.string, where)
                    inside.append(tok.string.lstrip("rRfF"))
                elif tok.type == tokenize.FSTRING_END:
                    inside.pop()
                elif inside and tok.type == tokenize.STRING:
                    self.assertNotIn("\\", tok.string, where)
                    for quote in inside:
                        self.assertNotIn(quote, tok.string, where)
                elif inside and tok.type in (tokenize.NL, tokenize.COMMENT):
                    self.assertEqual(len(inside[-1]), 3, where)

    def test_text_is_read_as_utf8_whatever_the_system_would_choose(self):
        """Windows reads a text file in its own code page unless told otherwise. The companion writes its list as
        UTF-8 bytes, so every read of text names that, and every file is opened as bytes."""
        tree = ast.parse(COMPANION.read_text(encoding="utf-8"))
        seen = 0
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call):
                continue
            name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            if name in ("read_text", "write_text"):
                seen += 1
                self.assertIn("encoding", [k.arg for k in n.keywords], f"line {n.lineno}")
            if name == "open" and isinstance(n.func, ast.Name):
                seen += 1
                mode = n.args[1].value if len(n.args) > 1 and isinstance(n.args[1], ast.Constant) else ""
                self.assertIn("b", mode, f"line {n.lineno}: a file opened as text")
        self.assertGreater(seen, 5)

    def test_what_only_one_system_has_is_imported_where_it_is_used(self):
        """Windows has no termios and no fcntl, the others no msvcrt: an import of one at the top of the file would
        keep it from starting there."""
        tree = ast.parse(COMPANION.read_text(encoding="utf-8"))
        top = set()
        for n in tree.body:
            if isinstance(n, ast.Import):
                top |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                top.add((n.module or "").split(".")[0])
        self.assertEqual(top & self.ONE_SYSTEMS, set())

    def test_it_is_written_for_python_3_11(self):
        ast.parse(COMPANION.read_text(encoding="utf-8"), feature_version=(3, 11))

    def test_it_runs_from_anywhere_with_nothing_installed(self):
        """Copied to an empty folder and run isolated (no site-packages, no folder of its own on the path)."""
        alone = self.root / "elsewhere" / "acroscope_companion.py"
        alone.parent.mkdir()
        alone.write_bytes(COMPANION.read_bytes())
        bare = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT")}      # Windows starts no Python without the second
        r = subprocess.run([sys.executable, "-I", "-S", str(alone), "--version"], capture_output=True, text=True, cwd=self.root, env=bare)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(r.stdout.strip(), f"acroscope desktop companion {companion.VERSION}")
        r = subprocess.run([sys.executable, "-I", "-S", str(alone), "--help"], capture_output=True, text=True, cwd=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        for word in ("pair", "--card", "--quad", "--log", "--offline"):
            self.assertIn(word, r.stdout)


class NamesTest(unittest.TestCase):
    """The Android app's vectors (NamesTest.kt), which are the server's rules."""
    def test_a_clip_is_what_ingest_takes_for_one(self):
        for good in ("VID00001.mov", "vid_2.MP4", "VID0003.avi", "Vid.MOV"):
            self.assertTrue(companion.is_clip(good), good)
        for bad in ("clip.mov", "VID00001.mov.part", "VID00001.mkv", "xVID00001.mov", "VID00001.mov\n", "", ".VID00001.mov", "._VID00001.mov"):
            self.assertFalse(companion.is_clip(bad), bad)

    def test_a_log_is_a_bbl_file_that_is_not_hidden(self):
        for good in ("x.bbl", "LOUD.BBL", "BTFL_BLACKBOX_LOG_OTTO_20261010_203503_BETAFPVG473_V2.bbl", "dump #2.bbl"):
            self.assertTrue(companion.is_log(good), good)
        for bad in (".bbl", ".hidden.bbl", "x.bbl.part", "x.txt", "", "sub/x.bbl", "x\n.bbl", "-x.bbl", "x" * 197 + ".bbl"):
            self.assertFalse(companion.is_log(bad), bad)

    def test_a_places_or_a_tags_name(self):
        for said, name in (("park", "park"), ("  City Park ", "City Park"), ("fő tér", "fő tér"), ("x" * 40, "x" * 40), ("🛩" * 40, "🛩" * 40),
                           ("?!", "?!"), ("field / hall", "field / hall"), (".x", ".x")):
            self.assertEqual(companion.label(said), name, said)
        for bad in ("", "   ", "x" * 41, "a,b", "park, ", "a\nb", "a\tb", "a\u007fb", "a\u0085b", "a\u2028b", "a\u2029b", "half \ud83d", ".", "..", "../park", "a/./b"):
            self.assertIsNone(companion.label(bad), bad)

    def test_a_batch_id_is_the_time_and_a_suffix(self):
        at = datetime(2026, 12, 12, 9, 5, 7)
        one = companion.batch_id(at, random.Random(1))
        self.assertRegex(one, r"^20261212-090507-[a-z0-9]{6}$")
        self.assertNotEqual(one, companion.batch_id(at, random.Random(2)))             # two in one second do not share an id
        self.assertLess(one, companion.batch_id(at + timedelta(seconds=1), random.Random(1)))   # ids sort as they were made

    def test_a_log_is_named_as_the_configurator_names_one(self):
        self.assertEqual(companion.log_name("OttO", "BETAFPVG473_V2", AT), "BTFL_BLACKBOX_LOG_OTTO_20261010_123023_BETAFPVG473_V2.bbl")
        self.assertEqual(companion.log_name("AIR65 F", "X", AT), "BTFL_BLACKBOX_LOG_AIR65_F_20261010_123023_X.bbl")
        self.assertEqual(companion.log_name("  ", "X", AT), "BTFL_BLACKBOX_LOG_20261010_123023_X.bbl")
        odd = companion.log_name("OttO", "G4 7/3", AT)
        self.assertEqual(odd, "BTFL_BLACKBOX_LOG_OTTO_20261010_123023_G4_7_3.bbl")
        self.assertTrue(companion.is_log(odd))


class FingerprintTest(Tmp):
    def test_the_vectors_the_server_and_the_app_check_too(self):
        """tests/data/fingerprints.json, read by tests/test_fingerprints.py and FingerprintTest.kt as well: the three
        cannot come to tell a clip apart differently."""
        self.assertEqual(VECTORS["piece"], companion.PIECE)
        f = self.root / "VID00001.mov"
        for v in VECTORS["vectors"]:
            f.write_bytes(pattern(v["size"], v["seed"]))
            self.assertEqual(companion.fingerprint(f), v["fingerprint"], v)

    @unittest.skipUnless(POSIX, "links as POSIX has them")
    def test_a_link_is_not_read_through(self):
        f = self.root / "VID00001.mov"
        f.write_bytes(b"a clip")
        link = self.root / "VID00002.mov"
        link.symlink_to(f)
        with self.assertRaises(OSError):
            companion.fingerprint(link)


class PairingCodeTest(unittest.TestCase):
    """PairingTest.kt's cases: the code the configuration page hands out, and what is not one."""
    def test_the_code_from_the_configuration_page(self):
        want = ("https://acroscope.example.org", TOKEN)
        self.assertEqual(companion.parse_pairing(f"acroscope://pair?url=https%3A%2F%2Facroscope.example.org&token={TOKEN}"), want)
        self.assertEqual(companion.parse_pairing(f"  acroscope://pair?token={TOKEN}&url=https%3A%2F%2Facroscope.example.org%2F \n"), want)
        self.assertEqual(companion.parse_pairing(f"acroscope://pair?url=https%3A%2F%2Facroscope.example.org%3A8443%2Fbase%2F&token={TOKEN}")[0],
                         "https://acroscope.example.org:8443/base")

    def test_a_server_on_this_machine_or_the_home_network_may_be_plain_http(self):
        for url in ("http://127.0.0.1:8070", "http://localhost:8070", "http://10.0.2.2:8070", "http://192.168.1.20:8070", "http://172.16.0.9", "http://172.31.255.1"):
            self.assertEqual(companion.parse_pairing(f"acroscope://pair?url={url.replace(':', '%3A').replace('/', '%2F')}&token={TOKEN}")[0], url)

    def test_what_is_not_a_code_says_why(self):
        cases = {
            "": "code", "hello": "code", "https://acroscope.example.org/config#devices": "code",
            "acroscope://pair?url=https%3A%2F%2Fx.example.org": "token",
            f"acroscope://pair?token={TOKEN}": "no server address",
            f"acroscope://pair?url=ftp%3A%2F%2Fx.example.org&token={TOKEN}": "no server address",
            f"acroscope://pair?url=not%20a%20url&token={TOKEN}": "no server address",
            f"acroscope://pair?url=https%3A%2Fonly-a-path&token={TOKEN}": "no server address",
            f"acroscope://pair?url=http%3A%2F%2Facroscope.example.org&token={TOKEN}": "must be https",
            f"acroscope://pair?url=http%3A%2F%2F172.32.0.9&token={TOKEN}": "must be https",
            f"acroscope://pair?url=http%3A%2F%2F172.15.0.9&token={TOKEN}": "must be https",
            f"acroscope://pair?url=http%3A%2F%2F11.0.0.1&token={TOKEN}": "must be https",
            f"acroscope://pair?url=http%3A%2F%2F10.example.com&token={TOKEN}": "must be https",
            f"acroscope://pair?url=http%3A%2F%2F127.0.0.1.example.com&token={TOKEN}": "must be https",
            f"acroscope://pair?url=http%3A%2F%2Flocalhost.example.com&token={TOKEN}": "must be https",
            f"acroscope://pair?url=https%3A%2F%2Fhome.example.org&token={TOKEN}&url=https%3A%2F%2Fother.example.org": "twice",
            f"acroscope://pair?url=https%3A%2F%2Fx.example.org&token={TOKEN}&token={TOKEN}": "twice",
            f"acroscope://pair?url=%&token={TOKEN}": "damaged",
            f"acroscope://pair?url=https%3A%2F%2Fx.example.org%zz&token={TOKEN}": "damaged",
            "acroscope://pair?url=https%3A%2F%2Fx.example.org&token=short": "token",
            f"acroscope://pair?url=https%3A%2F%2Fx.example.org&token={TOKEN}%20x": "token",
            f"acroscope://other?url=https%3A%2F%2Fx.example.org&token={TOKEN}": "code",
        }
        for text, why in cases.items():
            with self.assertRaises(ValueError, msg=text) as no:
                companion.parse_pairing(text)
            self.assertIn(why, str(no.exception), text)
            self.assertNotIn(TOKEN, str(no.exception), text)                    # what is wrong with a code never repeats its token


class Line:
    """A line that plays back what a controller would send, five bytes at a time."""
    def __init__(self, out: bytes):
        self.out, self.written = out, []

    def write(self, data: bytes) -> None:
        self.written.append(data)

    def read(self, timeout: float) -> bytes:
        got, self.out = self.out[:5], self.out[5:]
        return got


class MspTest(unittest.TestCase):
    """MSP as bf-blackbox.py spoke it and the app speaks it: MspTest.kt's vectors."""
    def test_the_checksum_is_crc_8_dvb_s2(self):
        self.assertEqual(companion.crc8(b"123456789"), 0xBC)

    def test_frames_are_byte_for_byte_the_downloaders(self):
        c = companion
        self.assertEqual(c.frame(c.MSP_NAME).hex(), "24583c000a000000dd")
        self.assertEqual(c.frame(c.MSP_DATAFLASH_READ, struct.pack("<IHB", 4096, 4096, 0)).hex(), "24583c004700070000100000001000c7")
        self.assertEqual(c.frame(c.MSP_NAME, b"OttO", b">").hex(), "24583e000a0004004f74744f2a")
        self.assertEqual(c.frame(c.MSP_DATAFLASH_ERASE, direction=b"!").hex(), "245821004800000090")

    def test_a_reply_is_found_after_noise_and_a_stale_reply(self):
        c = companion
        stale = c.frame(c.MSP_BOARD_INFO, b"x", b">")
        line = Line(b"junk$X>" + stale[3:] + c.frame(c.MSP_NAME, b"OttO", b">"))
        self.assertEqual(c.Link(line).request(c.MSP_NAME), b"OttO")
        self.assertEqual(line.written, [c.frame(c.MSP_NAME)])

    def test_a_stray_start_of_a_frame_does_not_take_the_reply_along(self):
        c = companion
        for noise in (b"$", b"$X", b"$$X", b"$X$", b"x$X?", b"$Xjunk$", b"$?>", b"$Y!", b"$$>"):
            self.assertEqual(c.Link(Line(noise + c.frame(c.MSP_NAME, b"OttO", b">"))).request(c.MSP_NAME), b"OttO", noise)

    def test_a_broken_or_refused_reply_and_silence_are_told_apart(self):
        c = companion
        good = c.frame(c.MSP_NAME, b"OttO", b">")
        broken = good[:9] + b"x" + good[10:]
        with self.assertRaisesRegex(OSError, "checksum"):
            c.Link(Line(broken)).request(c.MSP_NAME)
        with self.assertRaises(c.MspRejected):
            c.Link(Line(c.frame(c.MSP_DATAFLASH_ERASE, direction=b"!"))).request(c.MSP_DATAFLASH_ERASE)
        for quiet in (b"", good[:-2], c.frame(c.MSP_STATUS, bytes(3), b">")):      # nothing, cut off, only an answer to something else
            with self.assertRaises(c.MspTimeout):
                c.Link(Line(quiet)).request(c.MSP_NAME)

    def test_the_boards_name_or_its_target_when_it_has_none(self):
        info = b"S474" + bytes(4) + bytes([9]) + b"STM32G47X" + bytes([14]) + b"BETAFPVG473_V2" + bytes([4]) + b"BEFH"
        self.assertEqual(companion.board_name(info), "BETAFPVG473_V2")
        self.assertEqual(companion.board_name(b"S474" + bytes(4) + bytes([9]) + b"STM32G47X" + bytes([0])), "STM32G47X")
        self.assertEqual(companion.board_name(b"S474" + bytes(4) + bytes([9]) + b"STM32G47X"), "STM32G47X")
        for short in (b"", b"S474", b"S474" + bytes(4), b"S474" + bytes(4) + bytes([9]) + b"STM"):     # an older firmware's answer
            self.assertEqual(companion.board_name(short), "", short)

    def test_the_core_temperature_when_the_firmware_tells_it(self):
        status = bytes(15) + bytes([1, 0xAA]) + bytes([26]) + bytes(4) + bytes([0])
        self.assertEqual(companion.core_temp(status + struct.pack("<h", 47)), 47)
        self.assertEqual(companion.core_temp(status + struct.pack("<h", -5)), -5)
        for none in (status, status + bytes(2), status + bytes([47]), b"", bytes(15)):
            self.assertIsNone(companion.core_temp(none))
        two = bytes(15) + bytes([2, 1, 2]) + bytes([26]) + bytes(4) + bytes([0])
        self.assertEqual(companion.core_temp(two + struct.pack("<h", 47)), 47)


class BlackboxTest(Tmp):
    """The quad's flash, against a stand-in controller: saved as the Configurator saves it, and erased only when it
    still holds the very log that was saved and verified."""
    def box(self, fc):
        self.clock = [0.0]

        def pause(s):
            self.clock[0] += s
        return companion.Blackbox(fc, clock=lambda: AT, pause=pause, now=lambda: self.clock[0])

    def test_the_used_part_of_the_flash_is_saved_under_the_name_the_aligner_reads(self):
        fc = FakeFc(log(10_000))
        fc.temps = [41, 44, 43]
        seen = []
        saved = self.box(fc).download(self.root, progress=lambda done, total, temp: seen.append((done, total, temp)))
        self.assertEqual(saved.path.name, "BTFL_BLACKBOX_LOG_OTTO_20261010_123023_BETAFPVG473_V2.bbl")
        self.assertEqual(saved.path.read_bytes(), fc.flash)
        self.assertEqual(seen[-1][:2], (len(fc.flash), len(fc.flash)))
        self.assertEqual(saved.peak, 41)                                    # asked once a second, and this took none
        self.assertEqual(list(self.root.iterdir()), [saved.path])           # no .part beside it
        self.assertNotIn(str(companion.MSP_DATAFLASH_ERASE), fc.asked)
        self.assertEqual(saved.mark["size"], len(fc.flash))

    def test_an_empty_flash_is_nothing_to_save_and_a_board_without_one_says_so(self):
        self.assertIsNone(self.box(FakeFc(b"")).download(self.root))
        fc = FakeFc(log())
        fc.present = False
        with self.assertRaisesRegex(OSError, "no flash"):
            self.box(fc).download(self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_what_is_not_a_whole_log_leaves_no_file_and_allows_no_erase(self):
        c = companion

        def short(command, reply):                                  # a read that says another address than was asked
            return c.frame(command, struct.pack("<IHB", 7, 10, 0) + bytes(10), b">") if command == c.MSP_DATAFLASH_READ else reply

        def compressed(command, reply):
            return reply[:14] + b"\x01" + reply[15:] if command == c.MSP_DATAFLASH_READ else reply   # breaks the checksum too

        def silent(command, reply):
            return None if command == c.MSP_DATAFLASH_READ else reply
        for flash, spoil, why in ((b"not a log at all" * 600, None, "not a whole log"), (log(), short, "bad flash read"),
                                  (log(), compressed, "checksum"), (log(), silent, "stopped answering")):
            fc = FakeFc(flash)
            fc.spoil = spoil
            box = self.box(fc)
            with self.assertRaisesRegex(OSError, why):
                box.download(self.root)
            self.assertEqual(list(self.root.iterdir()), [], why)
            with self.assertRaisesRegex(RuntimeError, "saved and verified"):
                box.erase()
            self.assertNotIn(str(c.MSP_DATAFLASH_ERASE), fc.asked, why)
            self.assertEqual(fc.flash, flash)

    def test_a_file_shorter_than_the_flash_said_is_no_whole_log(self):
        """What is on the disk is what counts, not what was written to it."""
        fc = FakeFc(log())
        box = self.box(fc)
        real = companion.mark_of
        with mock.patch.object(companion, "mark_of", lambda path: dict(real(path), size=real(path)["size"] - 1)):
            with self.assertRaisesRegex(OSError, "not a whole log"):
                box.download(self.root)
        self.assertEqual(list(self.root.iterdir()), [])
        with self.assertRaisesRegex(RuntimeError, "saved and verified"):
            box.erase()

    def test_the_flash_is_erased_only_after_a_verified_download_and_once(self):
        fc = FakeFc(log())
        box = self.box(fc)
        with self.assertRaisesRegex(RuntimeError, "saved and verified"):
            box.erase()
        saved = box.download(self.root)
        self.assertTrue(saved.path.is_file())
        fc.busy_polls = 3
        box.erase()
        self.assertEqual(fc.flash, b"")
        self.assertEqual(fc.asked.count(str(companion.MSP_DATAFLASH_ERASE)), 1)
        with self.assertRaisesRegex(RuntimeError, "saved and verified"):   # the yes was for that log: a second erase needs its own
            box.erase()

    def test_a_flash_that_still_holds_the_saved_log_may_be_erased_on_a_new_line(self):
        flash = log(20_000)
        saved = self.box(FakeFc(flash)).download(self.root)
        fc = FakeFc(flash)                                           # the same quad, plugged in again
        box = self.box(fc)
        self.assertTrue(box.holds(saved.mark))
        self.assertEqual([a for a in fc.asked if a.startswith("read")], ["read@0+4096", f"read@{len(flash) - 4096}+4096"])
        box.erase()
        self.assertEqual(fc.flash, b"")

    def test_a_flash_written_or_erased_since_or_another_quads_is_not_erased(self):
        flash = log(20_000)
        saved = self.box(FakeFc(flash)).download(self.root)
        longer = flash + b"another flight"
        head = b"H Product:Blackbox other" + flash[24:]
        tail = flash[:-1] + bytes([flash[-1] ^ 1])
        for other in (longer, head, tail, b"", flash[:-1]):
            fc = FakeFc(other)
            box = self.box(fc)
            self.assertFalse(box.holds(saved.mark))
            with self.assertRaisesRegex(RuntimeError, "saved and verified"):
                box.erase()
            self.assertEqual(fc.flash, other)
        fc = FakeFc(flash)
        fc.ready = False                                              # busy: not to be judged, so not erased
        self.assertFalse(self.box(fc).holds(saved.mark))
        fc = FakeFc(flash)
        fc.spoil = lambda command, reply: None if command == companion.MSP_DATAFLASH_READ else reply
        with self.assertRaises(OSError):                              # it cannot be read back: no yes
            self.box(fc).holds(saved.mark)

    def test_a_log_shorter_than_a_piece_is_compared_whole(self):
        flash = log(100)
        saved = self.box(FakeFc(flash)).download(self.root)
        self.assertTrue(self.box(FakeFc(flash)).holds(saved.mark))
        self.assertFalse(self.box(FakeFc(flash[:-1] + b"x")).holds(saved.mark))

    def test_holding_another_log_takes_back_what_a_download_allowed(self):
        fc = FakeFc(log())
        box = self.box(fc)
        saved = box.download(self.root)
        fc.flash = log(seed=2)                                        # flown again while the question stood
        self.assertFalse(box.holds(saved.mark))
        with self.assertRaisesRegex(RuntimeError, "saved and verified"):
            box.erase()
        self.assertEqual(fc.flash, log(seed=2))

    def test_an_erase_that_gets_no_answer_is_judged_by_the_flash(self):
        fc = FakeFc(log())
        fc.erase_answers = False
        box = self.box(fc)
        box.download(self.root)
        box.erase()
        self.assertEqual(fc.flash, b"")

    def test_an_erase_that_never_ends_is_given_up_on_after_five_minutes(self):
        fc = FakeFc(log())
        fc.erase_never_ends = True
        box = self.box(fc)
        box.download(self.root)
        with self.assertRaisesRegex(OSError, "five minutes"):
            box.erase()
        self.assertGreaterEqual(self.clock[0], 300)

    def test_noise_on_the_line_does_not_spoil_a_download(self):
        fc = FakeFc(log(10_000))
        fc.noise = b"$X junk $"
        self.assertEqual(self.box(fc).download(self.root).path.read_bytes(), fc.flash)

    @unittest.skipUnless(POSIX, "a serial line as POSIX has one")
    def test_the_line_itself_over_a_pseudo_terminal(self):
        """The real line (termios, select) with a controller behind a pty: what Linux and macOS open for a quad."""
        master, slave = os.openpty()
        fc = FakeFc(log(30_000))
        stop = threading.Event()

        def serve():
            import select
            while not stop.is_set():
                if select.select([master], [], [], 0.05)[0]:
                    try:
                        fc.write(os.read(master, 65536))
                    except OSError:
                        return
                    while True:
                        out = fc.read(0)
                        if not out:
                            break
                        os.write(master, out)
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        try:
            line = companion.open_quad(os.ttyname(slave))
            try:
                saved = companion.Blackbox(line, clock=lambda: AT).download(self.root)
                self.assertEqual(saved.path.read_bytes(), fc.flash)
                # the line is this run's alone: a second program's bytes would land in the middle of a reply
                if not sys.platform.startswith("linux"):
                    # macOS takes the request, and opens a pseudo terminal a second time all the same: what its
                    # serial port does is for a Mac with a quad on it to show
                    import fcntl
                    import termios
                    fcntl.ioctl(line.fd, termios.TIOCEXCL)
                elif os.geteuid():                                   # root may open what is another's alone
                    with self.assertRaisesRegex(OSError, "in use"):
                        companion.open_quad(os.ttyname(slave))
            finally:
                line.close()
            companion.open_quad(os.ttyname(slave)).close()             # let go of: the Configurator can have it
        finally:
            stop.set()
            t.join(2)
            os.close(master)
            os.close(slave)


class SystemsTest(Tmp):
    """What differs per system, each with stand-ins for the systems this machine is not."""
    def test_where_the_companion_keeps_its_things(self):
        home = Path("/home/pilot")
        self.assertEqual(companion.default_home("linux", {}, home), home / ".local" / "share" / "acroscope-companion")
        self.assertEqual(companion.default_home("linux", {"XDG_DATA_HOME": "/data/x"}, home), Path("/data/x/acroscope-companion"))
        self.assertEqual(companion.default_home("darwin", {}, home), home / "Library" / "Application Support" / "acroscope-companion")
        self.assertEqual(companion.default_home("win32", {"LOCALAPPDATA": "C:/Users/pilot/AppData/Local"}, home), Path("C:/Users/pilot/AppData/Local/acroscope-companion"))
        self.assertEqual(companion.default_home("win32", {}, home), home / "AppData" / "Local" / "acroscope-companion")
        for system in ("linux", "darwin", "win32"):                    # said by the pilot, it is that folder on every system
            self.assertEqual(companion.default_home(system, {"ACROSCOPE_COMPANION_HOME": "/elsewhere"}, home), Path("/elsewhere"))

    def test_where_a_card_is_looked_for(self):
        self.assertEqual(companion.card_roots("linux", {"USER": "pilot"}), [Path("/media/pilot"), Path("/run/media/pilot"), Path("/media")])
        self.assertEqual(companion.card_roots("darwin", {}), [Path("/Volumes")])
        self.assertEqual(companion.card_roots("win32", {}), [])       # there a card is a drive that says it can be taken out

    def card(self, name: str, *files: str, dcim: str = "DCIM") -> Path:
        d = self.root / "media" / name / dcim
        d.mkdir(parents=True)
        for f in files:
            (d / f).write_bytes(b"x")
        return d

    def test_a_card_is_a_mounted_volume_with_clips_in_its_dcim_folder(self):
        a = self.card("A", "VID0001.mov", "notes.txt")
        self.card("B", "holiday.jpg")                                # a camera's card: no clip
        self.card("C")                                               # an empty DCIM
        (self.root / "media" / "D").mkdir()                          # no DCIM at all
        (self.root / "media" / "D" / "VID0001.mov").write_bytes(b"x")
        e = self.card("E", "vid7.MP4", dcim="dcim")                  # in any case
        found = companion.find_cards([self.root / "media", self.root / "nowhere"], mounted=lambda p: True)
        self.assertEqual(found, [a, e])
        # the same folders, not mounted: a folder that only looks like a card is none
        self.assertEqual(companion.find_cards([self.root / "media"], mounted=lambda p: False), [])
        self.assertEqual(companion.find_cards([self.root / "media"], mounted=lambda p: p.name == "E"), [e])

    @unittest.skipUnless(POSIX, "links as POSIX has them")
    def test_a_link_is_no_card_and_no_clip(self):
        real = self.card("A", "VID0001.mov")
        (self.root / "media" / "L").symlink_to(self.root / "media" / "A")       # a volume by another name (macOS links the boot volume)
        (real / "VID0002.mov").symlink_to(real / "VID0001.mov")
        linked = self.root / "media" / "B"                                      # a volume whose DCIM is a link to somewhere else
        linked.mkdir()
        (linked / "DCIM").symlink_to(real)
        self.assertEqual(companion.find_cards([self.root / "media"], mounted=lambda p: True), [real])
        self.assertEqual(companion.card_at(linked).folder, linked)
        clips, others = companion.Card(real).files()
        self.assertEqual([c.name for c in clips], ["VID0001.mov"])
        self.assertEqual(others, ["VID0002.mov"])

    def test_the_folder_the_pilot_points_at(self):
        """Its DCIM folder when it has one, else the folder itself (the app's rule for the folder a pilot allows)."""
        d = self.card("A", "VID0002.mov", "VID0001.mov", "notes.txt")
        (d / "100MEDIA").mkdir()
        for pointed in (d, d.parent):
            card = companion.card_at(pointed)
            self.assertEqual(card.folder, d)
            clips, others = card.files()
            self.assertEqual([c.name for c in clips], ["VID0001.mov", "VID0002.mov"])      # in the DVR's recording order
            self.assertEqual(others, ["notes.txt"])                                         # a folder is not a file of the card
            self.assertEqual((clips[0].size, clips[0].path), (1, d / "VID0001.mov"))
        for wrong in (self.root / "nowhere", d / "VID0001.mov"):
            with self.assertRaisesRegex(ValueError, "not a folder"):
                companion.card_at(wrong)

    def test_where_a_quad_is_looked_for(self):
        def glob(found):
            return lambda pattern: sorted(found.get(pattern, []))
        by_id = "/dev/serial/by-id/usb-Betaflight_BETAFPVG473_0x8000000-if00"
        self.assertEqual(companion.quad_ports("linux", glob({"/dev/serial/by-id/*Betaflight*": [by_id], "/dev/ttyACM*": ["/dev/ttyACM0", "/dev/ttyACM1"]})), [by_id])
        # no name to tell by: a modem or a printer is the same kind of port, so none is taken unasked
        self.assertEqual(companion.quad_ports("linux", glob({"/dev/ttyACM*": ["/dev/ttyACM0"]})), [])
        self.assertEqual(companion.quad_ports("darwin", glob({"/dev/cu.usbmodem*": ["/dev/cu.usbmodem0x80000001"]})), ["/dev/cu.usbmodem0x80000001"])
        self.assertEqual(companion.quad_ports("win32", glob({})), [])

    def test_the_cable_is_for_linux_and_macos(self):
        with mock.patch.object(companion.sys, "platform", "win32"), self.assertRaisesRegex(OSError, "saved with the Betaflight Configurator"):
            companion.open_quad("COM3")

    def test_one_run_at_a_time(self):
        with companion.lock(self.root):
            with self.assertRaises(companion.Busy):
                with companion.lock(self.root):
                    self.fail("two runs at once")
        with companion.lock(self.root):                               # let go of: the next run has it
            pass


class StoreTest(Tmp):
    def test_a_change_is_written_whole_or_not_at_all(self):
        store = companion.Store(self.root / "home")
        store.update(lambda s: s["batches"].append({"id": "20261010-123023-abcdef", "date": "2026-10-10", "created_at": "2026-10-10T12:30:23+02:00",
                                                    "stage": "pending", "items": []}))
        self.assertEqual(companion.Store(self.root / "home").state["batches"][0]["id"], "20261010-123023-abcdef")
        before = (self.root / "home" / "state.json").read_bytes()

        def full(*a, **k):
            raise OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(companion.os, "fsync", full), self.assertRaises(OSError):
            store.update(lambda s: s["batches"].clear())
        self.assertEqual(len(store.state["batches"]), 1)              # what is in hand is what is on the disk
        self.assertEqual((self.root / "home" / "state.json").read_bytes(), before)
        self.assertEqual(sorted(p.name for p in (self.root / "home").iterdir()), ["state.json"])

    def test_a_change_that_raises_changes_nothing(self):
        store = companion.Store(self.root / "home")

        def change(s):
            s["batches"].append({"id": "x"})
            raise RuntimeError("half way")
        with self.assertRaises(RuntimeError):
            store.update(change)
        self.assertEqual(store.state["batches"], [])

    @unittest.skipUnless(POSIX, "modes as POSIX has them")
    def test_the_token_is_in_a_file_only_the_user_can_read(self):
        self.addCleanup(os.umask, os.umask(0o022))                    # a mask that would leave the file open to all
        store = companion.Store(self.root / "home")
        store.pair("https://acroscope.example.org", TOKEN, "laptop")
        f = self.root / "home" / "pairing.json"
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.root / "home").stat().st_mode), 0o700)
        self.assertEqual(companion.Store(self.root / "home").pairing, {"url": "https://acroscope.example.org", "token": TOKEN, "device": "laptop"})
        self.assertNotIn(TOKEN, (self.root / "home" / "state.json").read_text() if (self.root / "home" / "state.json").exists() else "")
        f.chmod(0o644)                                               # loosened since: tightened again when it is read
        companion.Store(self.root / "home").pairing
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)

    @unittest.skipUnless(POSIX, "modes as POSIX has them")
    def test_a_folder_that_was_there_keeps_its_mode(self):
        """--home on a folder the pilot shares: the token's file is the pilot's alone, the folder stays as it was."""
        home = self.root / "shared"
        home.mkdir()
        home.chmod(0o755)
        companion.Store(home).pair("https://acroscope.example.org", TOKEN, "laptop")
        self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE((home / "pairing.json").stat().st_mode), 0o600)

    def test_a_list_that_cannot_be_read_is_not_guessed_at(self):
        home = self.root / "home"
        home.mkdir()
        good = {"id": "20261010-123023-abcdef", "date": "2026-10-10", "created_at": "2026-10-10T12:30:23+02:00", "stage": "pending",
                "items": [{"name": "VID0001.mov", "size": 3, "kind": "clip", "fingerprint": "a" * 64}]}
        wrong = [b"", b"{", b"[]", b"\xff\xfe", b'{"version": 1, "batches": 5}', b'{"version": 1, "batches": [], "had": 7}',
                 b'{"version": 1, "batches": [], "said": []}', b'{"version": 1, "batches": [], "placing": "x"}',
                 b'{"version": 1, "batches": [], "gone": [{"id": "../x", "names": []}]}',
                 b'{"version": 1, "batches": [], "gone": [{"id": "20261010-123023-abcdef", "names": [5]}]}']
        for change in ({"id": "../x"}, {"stage": "lost"}, {"items": {}}, {"date": 5}, {"items": [{"name": "VID0001.mov"}]},
                       {"items": [dict(good["items"][0], name="../VID0001.mov")]}, {"items": [dict(good["items"][0], size="3")]},
                       {"items": [dict(good["items"][0], kind="log")]}, {"items": [dict(good["items"][0], fingerprint=None)]}):
            wrong.append(json.dumps({"version": 1, "batches": [dict(good, **change)]}).encode())
        for text in wrong:
            (home / "state.json").write_bytes(text)
            with self.assertRaisesRegex(RuntimeError, "cannot be read", msg=text):
                companion.Store(home)
            self.assertEqual((home / "state.json").read_bytes(), text)
        (home / "state.json").write_text(json.dumps({"version": 1, "batches": [good]}))
        self.assertEqual(companion.Store(home).state["batches"], [good])

    def test_a_state_from_a_newer_companion_is_not_written_over(self):
        home = self.root / "home"
        home.mkdir()
        (home / "state.json").write_text(json.dumps({"version": 99, "batches": []}))
        with self.assertRaisesRegex(RuntimeError, "newer"):
            companion.Store(home)


if __name__ == "__main__":
    unittest.main()
