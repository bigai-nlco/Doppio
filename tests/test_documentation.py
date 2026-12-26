"""Keep the user guides navigable from a source archive without network access."""

import re
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
GUIDES = [
    *ROOT.glob("*.md"),
    *(ROOT / "docs").rglob("*.md"),
    ROOT / "benchmark/README.md",
    ROOT / "protocol/README.md",
    ROOT / "skills/create-avatar/SKILL.md",
]


def anchors(markdown):
    for heading in re.findall(r"^#{1,6} (.+)$", markdown, re.M):
        yield re.sub(r"[^\w\- ]", "", heading.lower()).strip().replace(" ", "-")


class DocumentationTests(unittest.TestCase):
    def test_local_references(self):
        for guide in GUIDES:
            text = guide.read_text(encoding="utf-8")
            for link in re.findall(r"""(?:\]\(|(?:href|src)=["'])([^)"'\s]+)""", text):
                url = urlsplit(link)
                if url.scheme or url.netloc:
                    continue
                target = (guide.parent / unquote(url.path)).resolve() if url.path else guide
                with self.subTest(guide=guide.relative_to(ROOT), link=link):
                    self.assertTrue(target.is_relative_to(ROOT) and target.exists())
                    if url.fragment and target.suffix == ".md":
                        self.assertIn(
                            unquote(url.fragment), set(anchors(target.read_text(encoding="utf-8")))
                        )

    def test_documented_commands(self):
        targets = set(re.findall(r"^([\w-]+):", (ROOT / "Makefile").read_text(), re.M))
        for guide in GUIDES:
            text = guide.read_text(encoding="utf-8")
            for command in re.findall(r"(?:^\s*|`|&& )make ([\w-]+)", text, re.M):
                with self.subTest(guide=guide.relative_to(ROOT), command=command):
                    self.assertIn(command, targets)
            for module in re.findall(r"\bpython(?:3)? -m (benchmark\.\w+)", text):
                with self.subTest(guide=guide.relative_to(ROOT), module=module):
                    path = ROOT.joinpath(*module.split("."))
                    self.assertTrue(
                        path.with_suffix(".py").is_file()
                        or (path / "__init__.py").is_file()
                        and (path / "__main__.py").is_file()
                    )
