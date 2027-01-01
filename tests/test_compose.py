"""compose.yaml, the file a stack that builds this repo runs, as text: what each of its variables is when nobody
sets it, and that the page which tells a second instance what to set names them all. Nothing here needs Docker;
the image's smoke test starts the file, once as it is and once as a second instance beside another.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = (ROOT / "compose.yaml").read_text()
# the host's side of the stack: unset, each is what the file had before it had variables, which is what the one
# instance of a host runs on. A changed default here moves that instance's container, port or folder at its next
# deploy, away from its data.
HOST = {
    "ACROSCOPE_IMAGE": "acroscope:local",
    "ACROSCOPE_CONTAINER": "acroscope",
    "ACROSCOPE_HOST_PORT": "8070",
    "ACROSCOPE_HOST_SHARES_PORT": "8071",
    "ACROSCOPE_HOST_DATA": "/data",
    "ACROSCOPE_HOST_CACHE": "/opt/acroscope/cache",
    "ACROSCOPE_HOST_STATE": "/opt/acroscope/state",
    "ACROSCOPE_CPUS": "0",
    "ACROSCOPE_MEMORY": "0",
}


def code(text: str) -> str:
    """The file without its comments."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


class Compose(unittest.TestCase):
    def test_unset_every_variable_of_the_hosts_is_what_the_file_always_had(self):
        before, _, environment = code(COMPOSE).partition("    environment:\n")
        _, _, shares = environment.partition("\n  shares:\n")
        found = re.findall(r"\$\{(\w+):-([^}]*)\}", before + shares)
        self.assertEqual({name: default for name, default in found}, HOST)
        # a variable read twice (the container's name, the data dir, the memory) falls back to the same both times
        self.assertEqual(sorted(set(found)), sorted(HOST.items()))

    def test_no_name_port_or_folder_of_the_hosts_is_written_out(self):
        """A second instance changes them all by its environment alone: one written out in the file would be the
        first instance's under any environment."""
        lines = code(COMPOSE).splitlines()
        for key in ("image: acroscope", "container_name:"):
            for line in (l for l in lines if l.strip().startswith(key)):
                self.assertIn("${ACROSCOPE_", line)
        services = COMPOSE.partition("\nservices:\n")[2]
        for block in ("ports", "volumes"):
            for chunk in re.findall(rf"^    {block}:\n((?:      .*\n?)+)", services, flags=re.M):
                for entry in (l.strip() for l in code(chunk).splitlines() if l.strip().startswith("- ")):
                    if entry.startswith("- ./"):               # a file of the clone's own, beside compose.yaml
                        continue
                    self.assertRegex(entry, r"^- \"?\$\{ACROSCOPE_HOST_\w+:-[^}]+\}", entry)

    def test_the_page_for_a_second_instance_names_every_variable(self):
        page = (ROOT / "docs" / "releases.md").read_text()
        rows = dict(re.findall(r"^\| `(ACROSCOPE_\w+)` \| (.+?) \|", page, flags=re.M))
        self.assertEqual(sorted(rows), sorted(HOST))
        for name, default in HOST.items():
            self.assertEqual(rows[name], "no limit" if default == "0" else f"`{default}`", name)


if __name__ == "__main__":
    unittest.main()
