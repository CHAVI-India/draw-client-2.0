from django.test import TestCase
from django.urls import reverse
import tempfile
from datetime import date, timedelta
from pathlib import Path
from django.test import override_settings


class HelpIndexSmokeTest(TestCase):
    def test_help_index_is_public_and_renders(self):
        response = self.client.get(reverse("help_center:help_index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Help Center")


DOC_MD = """---
title: Rate Contour Quality
summary: Review contours and record a quality rating.
updated: 2026-11-30
---
## Steps

| Field | Example |
|-------|---------|
| Overall | Good |

```python
print("code fence works")
```
"""


def docs_tree(root):
    (Path(root) / "how-to").mkdir(parents=True)
    (Path(root) / "how-to" / "rate-contour-quality.md").write_text(DOC_MD, encoding="utf-8")


@override_settings(HELP_DOCS_ROOT=tempfile.gettempdir() + "/hc-test")
class HelpPageTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tmp = Path(tempfile.gettempdir() + "/hc-test")
        if cls.tmp.exists():
            import shutil
            shutil.rmtree(cls.tmp)
        docs_tree(cls.tmp)

    def test_page_renders_markdown_title_table_and_code(self):
        response = self.client.get("/help/how-to/rate-contour-quality/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Rate Contour Quality")
        self.assertContains(response, "<table>")
        self.assertContains(response, "code fence works")

    def test_unknown_slug_is_404(self):
        response = self.client.get("/help/how-to/does-not-exist/")
        self.assertEqual(response.status_code, 404)

    def test_unknown_section_is_404(self):
        response = self.client.get("/help/bogus/rate-contour-quality/")
        self.assertEqual(response.status_code, 404)

    def test_image_paths_are_rewritten_to_help_url(self):
        (self.tmp / "how-to" / "img-doc.md").write_text(
            "---\ntitle: Img Doc\nsummary: s\nupdated: 2026-11-30\n---\n"
            "![screenshot](img/foo.png)\n",
            encoding="utf-8",
        )
        response = self.client.get("/help/how-to/img-doc/")
        self.assertContains(response, 'src="/help/img/foo.png"')


@override_settings(HELP_DOCS_ROOT=tempfile.gettempdir() + "/hc-test")
class HelpImgTest(HelpPageTest):
    def test_img_serves_file(self):
        img_dir = self.tmp / "img"
        img_dir.mkdir(parents=True, exist_ok=True)
        (img_dir / "foo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
        response = self.client.get("/help/img/foo.png")
        self.assertEqual(response.status_code, 200)

    def test_img_blocks_path_traversal(self):
        response = self.client.get("/help/img/../../etc/passwd")
        self.assertEqual(response.status_code, 404)

    def test_img_guard_rejects_siblings_of_img_dir(self):
        from django.http import Http404
        from help_center.views import help_img
        (self.tmp / "sibling.png").write_bytes(b"secret")
        with self.assertRaises(Http404):
            help_img(self.client, "../sibling.png")

    def test_img_guard_rejects_sibling_dir_with_img_prefix(self):
        from django.http import Http404
        from help_center.views import help_img
        # A dir named img-evil (img + suffix) must not be reachable via prefix.
        (self.tmp / "img-evil").mkdir(exist_ok=True)
        (self.tmp / "img-evil" / "x.png").write_bytes(b"secret")
        with self.assertRaises(Http404):
            help_img(self.client, "../img-evil/x.png")


@override_settings(HELP_DOCS_ROOT=tempfile.gettempdir() + "/hc-test")
class HelpIndexTest(HelpPageTest):
    def test_index_lists_doc_title_and_section_heading(self):
        response = self.client.get("/help/")
        self.assertContains(response, "Rate Contour Quality")
        self.assertContains(response, "How-to Guides")
        self.assertContains(response, 'id="help-search-input"')
        self.assertContains(response, 'id="help-search-results"')

    def test_index_includes_search_json_items(self):
        response = self.client.get("/help/")
        self.assertContains(response, 'id="help-search-data"')
        self.assertContains(response, '"section":"how-to"')
        self.assertContains(response, '"title":"Rate Contour Quality"')


class NavbarHelpLinkTest(TestCase):
    def test_home_page_shows_help_link(self):
        response = self.client.get("/")
        self.assertContains(response, '<a href="/help/"')


STALE_DOC = """---
title: Stale Doc
summary: s
updated: 2020-01-01
---
body
"""


@override_settings(HELP_DOCS_ROOT=tempfile.gettempdir() + "/hc-status")
class HelpStatusTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tmp = Path(tempfile.gettempdir() + "/hc-status")
        if cls.tmp.exists():
            import shutil
            shutil.rmtree(cls.tmp)
        (cls.tmp / "how-to").mkdir(parents=True)
        (cls.tmp / "how-to" / "fresh.md").write_text(
            "---\ntitle: Fresh Doc\nsummary: s\nupdated: %s\n---\nbody\n"
            % date.today().isoformat(),
            encoding="utf-8",
        )
        (cls.tmp / "how-to" / "stale.md").write_text(STALE_DOC, encoding="utf-8")

    def test_status_requires_staff(self):
        from django.contrib.auth.models import User
        user = User.objects.create_user("nobody", password="pw", is_staff=False)
        self.client.force_login(user)
        response = self.client.get("/help/status/")
        # staff_member_required redirects non-staff to the admin login page
        self.assertIn(response.status_code, (302, 403))

    def test_status_forbidden_for_anonymous(self):
        response = self.client.get("/help/status/")
        self.assertIn(response.status_code, (302, 403))

    def test_status_lists_docs_with_stale_flag(self):
        from django.contrib.auth.models import User
        user = User.objects.create_user("staff1", password="pw", is_staff=True)
        self.client.force_login(user)
        response = self.client.get("/help/status/")
        self.assertContains(response, "Fresh Doc")
        self.assertContains(response, "Stale Doc")
        self.assertContains(response, 'id="doc-status-table"')
        # the stale row carries the marker
        self.assertContains(response, 'data-stale="true"')
