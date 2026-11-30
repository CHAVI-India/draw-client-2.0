import shutil
import tempfile
import unittest
from pathlib import Path

from help_center.utils.docs import SECTIONS, load_docs

VALID_MD = """---
title: Test Doc
summary: A test document.
updated: 2026-11-30
status: current
---
# Heading

Body text.
"""


def make_fixture_tree():
    tmp = Path(tempfile.mkdtemp())
    (tmp / "how-to").mkdir(parents=True)
    (tmp / "how-to" / "my-doc.md").write_text(VALID_MD, encoding="utf-8")
    return tmp


class LoaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_fixture_tree()
        self.index = load_docs(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_loads_valid_doc_with_frontmatter_stripped(self):
        doc = self.index.by_slug("how-to", "my-doc")
        self.assertIsNotNone(doc)
        self.assertEqual(doc.title, "Test Doc")
        self.assertEqual(doc.summary, "A test document.")
        self.assertEqual(doc.status, "current")
        self.assertEqual(doc.audience, "all")
        self.assertIn("Body text.", doc.body)
        self.assertNotIn("summary:", doc.body)
        self.assertEqual(len(self.index.errors), 0)

    def test_missing_required_field_is_reported_as_error_not_exception(self):
        (self.tmp / "how-to" / "bad.md").write_text(
            "---\ntitle: X\n---\nbody\n", encoding="utf-8"
        )
        index = load_docs(self.tmp)
        self.assertEqual(len(index.errors), 1)
        self.assertEqual(index.errors[0].path.name, "bad.md")
        self.assertIsNone(index.by_slug("how-to", "bad"))

    def test_invalid_status_is_an_error(self):
        (self.tmp / "how-to" / "bad-status.md").write_text(
            VALID_MD.replace("status: current", "status: wip"), encoding="utf-8"
        )
        index = load_docs(self.tmp)
        self.assertEqual(len(index.errors), 1)

    def test_unterminated_frontmatter_is_an_error(self):
        (self.tmp / "how-to" / "unterm.md").write_text(
            "---\ntitle: X\nsummary: s\nupdated: 2026-11-30\nbody without close\n",
            encoding="utf-8",
        )
        index = load_docs(self.tmp)
        self.assertEqual(len(index.errors), 1)

    def test_sectioned_returns_all_four_sections_sorted_by_title(self):
        (self.tmp / "explanation").mkdir()
        (self.tmp / "explanation" / "b.md").write_text(
            VALID_MD.replace("Test Doc", "Zebra"), encoding="utf-8"
        )
        (self.tmp / "explanation" / "a.md").write_text(
            VALID_MD.replace("Test Doc", "Alpha"), encoding="utf-8"
        )
        sections = load_docs(self.tmp).sectioned()
        self.assertEqual(set(sections), set(SECTIONS))
        self.assertEqual([d.slug for d in sections["explanation"]], ["a", "b"])

    def test_missing_section_directory_is_not_an_error(self):
        index = load_docs(self.tmp)  # only how-to/ exists
        self.assertEqual(index.sectioned()["tutorials"], [])
