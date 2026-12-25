"""The README and the pages in docs/ hold together: every relative link names a file that is there, every #fragment a
heading of that page, every table row has its header's cells, and the README's map names every page. Nothing here
starts a server or reads the data: a change to the docs alone runs this file, not the suite.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = sorted((ROOT / "docs").glob("*.md"))
PAGES = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "android" / "README.md", *DOCS]
LINK = re.compile(r"\]\(([^)\s]+)\)")


def prose(page: Path) -> str:
    """The page without its fenced code (a `](` in an example is no link, a `|` there no table)."""
    return re.sub(r"^\s*```.*?^\s*```[^\n]*$", "", page.read_text(), flags=re.S | re.M)


def anchors(page: Path) -> set[str]:
    """The fragments GitHub gives the page's headings: lower case, the punctuation dropped, a dash for each space,
    and -1, -2 for a heading that repeats."""
    out, seen = set(), {}
    for h in re.findall(r"^#{1,6}\s+(.+?)\s*$", prose(page), flags=re.M):
        h = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", h.replace("`", "")).lower()
        slug = re.sub(r"[^\w\- ]", "", h).replace(" ", "-")
        n = seen.get(slug, 0)
        seen[slug] = n + 1
        out.add(f"{slug}-{n}" if n else slug)
    return out


def links(page: Path) -> list[tuple[Path, str, str]]:
    """(the file a relative link names, its fragment, the link as written) for every link that stays in the repo."""
    out = []
    for target in LINK.findall(prose(page)):
        if re.match(r"[a-z][a-z0-9+.-]*:", target):                # https:, mailto:
            continue
        path, _, fragment = target.partition("#")
        out.append(((page.parent / path).resolve() if path else page, fragment, target))
    return out


class Docs(unittest.TestCase):
    def test_a_link_names_a_file_that_is_there(self):
        gone = [f"{p.relative_to(ROOT)}: {t}" for p in PAGES for dest, _, t in links(p) if not dest.exists()]
        self.assertEqual(gone, [])

    def test_a_fragment_names_a_heading_of_its_page(self):
        lost = [f"{p.relative_to(ROOT)}: {t}" for p in PAGES for dest, frag, t in links(p)
                if frag and dest.suffix == ".md" and dest.exists() and frag not in anchors(dest)]
        self.assertEqual(lost, [])

    def test_a_table_row_has_its_headers_cells(self):
        """A `|` inside a cell's code must be written \\|, or GitHub cuts the cell there."""
        off = []
        for p in PAGES:
            want = None
            for i, line in enumerate(prose(p).splitlines(), 1):
                s = line.strip()
                if not s.startswith("|"):
                    want = None
                    continue
                cells = len(re.findall(r"(?<!\\)\|", s)) - 1
                want = cells if want is None else want
                if cells != want:
                    off.append(f"{p.relative_to(ROOT)}: {s[:60]}: {cells} cells, its header has {want}")
        self.assertEqual(off, [])

    def test_the_readme_names_every_page(self):
        named = {dest for dest, _, _ in links(ROOT / "README.md")}
        self.assertEqual([p.name for p in DOCS if p not in named], [])
        self.assertTrue(DOCS, "docs/ has no page")


if __name__ == "__main__":
    unittest.main()
