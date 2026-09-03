"""Checks on the documentation set.

These automate the two manual checks the documentation change claimed: that every
English document has a Japanese counterpart with the same structure, and that every
relative Markdown link resolves.
"""

import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(REPO, "docs")
L10N = os.path.join(DOCS, "l10n")
SUFFIX = "_ja.md"

FENCE_RE = re.compile(r"^\s*(```|~~~)")
HEADING_RE = re.compile(r"^(#{1,6})\s+\S")
LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")


def markdown_files(root):
    for directory, _, names in os.walk(root):
        if ".git" in directory.split(os.sep):
            continue
        for name in sorted(names):
            if name.endswith(".md"):
                yield os.path.join(directory, name)


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def heading_levels(text):
    """Heading depths in document order, ignoring anything inside a code fence."""
    levels = []
    in_fence = False
    for line in text.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = HEADING_RE.match(line)
        if match:
            levels.append(len(match.group(1)))
    return levels


def translation_of(path):
    relative = os.path.relpath(path, DOCS)
    return os.path.join(L10N, os.path.splitext(relative)[0] + SUFFIX)


def source_of(path):
    relative = os.path.relpath(path, L10N)
    return os.path.join(DOCS, relative[: -len(SUFFIX)] + ".md")


def english_documents():
    return [p for p in markdown_files(DOCS) if not p.startswith(L10N + os.sep)]


def japanese_documents():
    return list(markdown_files(L10N)) if os.path.isdir(L10N) else []


class LocalizationPairingTest(unittest.TestCase):
    """Each document under docs/ is paired with a translation under docs/l10n/."""

    def test_documents_exist(self):
        self.assertTrue(english_documents(), "no documents found under docs/")

    def test_every_english_document_has_a_translation(self):
        for path in english_documents():
            with self.subTest(document=os.path.relpath(path, REPO)):
                self.assertTrue(
                    os.path.isfile(translation_of(path)),
                    f"missing {os.path.relpath(translation_of(path), REPO)}",
                )

    def test_every_translation_has_a_source(self):
        for path in japanese_documents():
            with self.subTest(document=os.path.relpath(path, REPO)):
                self.assertTrue(path.endswith(SUFFIX), f"{path} does not end with {SUFFIX}")
                self.assertTrue(
                    os.path.isfile(source_of(path)),
                    f"missing {os.path.relpath(source_of(path), REPO)}",
                )

    def test_paired_documents_share_a_heading_structure(self):
        for path in english_documents():
            translation = translation_of(path)
            if not os.path.isfile(translation):
                continue
            with self.subTest(document=os.path.relpath(path, REPO)):
                self.assertEqual(
                    heading_levels(read(path)),
                    heading_levels(read(translation)),
                    "heading structure diverged from the translation",
                )


class RelativeLinkTest(unittest.TestCase):
    """Every relative Markdown link points at a file that exists."""

    def test_links_resolve(self):
        roots = [DOCS, os.path.join(REPO, ".github")]
        paths = [p for root in roots if os.path.isdir(root) for p in markdown_files(root)]
        paths += [os.path.join(REPO, name) for name in ("README.md", "AGENTS.md")
                  if os.path.isfile(os.path.join(REPO, name))]

        for path in paths:
            for target in LINK_RE.findall(read(path)):
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                resolved = os.path.normpath(
                    os.path.join(os.path.dirname(path), target.split("#")[0])
                )
                with self.subTest(document=os.path.relpath(path, REPO), link=target):
                    self.assertTrue(os.path.exists(resolved), f"unresolved link: {target}")


if __name__ == "__main__":
    unittest.main()
