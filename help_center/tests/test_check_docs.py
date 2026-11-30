import shutil
import tempfile
from pathlib import Path

from django.core.management import CommandError
from django.core.management import call_command
from django.test import TestCase, override_settings
from io import StringIO

GOOD_DOC = """---
title: Good
summary: s
updated: 2026-11-30
---
Body with [a link](/help/how-to/other/) and ![shot](img/exists.png)
"""
BAD_DOC = """---
title: Bad
summary: s
updated: 2026-11-30
---
Broken image: ![x](img/missing.png)
Broken link: [y](/help/how-to/nope/)
"""


@override_settings(HELP_DOCS_ROOT=tempfile.gettempdir() + "/hc-check")
class CheckDocsTests(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.gettempdir() + "/hc-check")
        if self.tmp.exists():
            shutil.rmtree(self.tmp)
        (self.tmp / "how-to").mkdir(parents=True)
        (self.tmp / "img").mkdir()
        (self.tmp / "how-to" / "good.md").write_text(GOOD_DOC, encoding="utf-8")
        (self.tmp / "how-to" / "other.md").write_text(GOOD_DOC, encoding="utf-8")
        (self.tmp / "img" / "exists.png").write_bytes(b"png")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_clean_tree_passes(self):
        out = StringIO()
        call_command("check_docs", stdout=out)
        self.assertIn("OK", out.getvalue())

    def test_bad_images_and_links_fail(self):
        (self.tmp / "how-to" / "bad.md").write_text(BAD_DOC, encoding="utf-8")
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command("check_docs", stdout=out)
        self.assertIn("img/missing.png", out.getvalue())
        self.assertIn("/help/how-to/nope/", out.getvalue())

    def test_frontmatter_error_fails(self):
        (self.tmp / "how-to" / "unterm.md").write_text(
            "---\ntitle: X\nno close\n", encoding="utf-8"
        )
        with self.assertRaises(CommandError):
            call_command("check_docs", stdout=StringIO())
