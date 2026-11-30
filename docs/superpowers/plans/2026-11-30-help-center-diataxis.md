# Help Center (Diátaxis) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A dedicated in-app Help section (navbar "Help" link) with Diátaxis-organized,
screenshot-illustrated, maintainer-tracked help documentation for clinical end users
(oncologists, medical physicists, technologists).

**Architecture:** A new `help_center` Django app renders Markdown files stored under
`docs/help/{tutorials,how-to,reference,explanation}/` (Diátaxis's four quadrants).
Each file carries YAML frontmatter (`title`, `summary`, `updated`, `status`, `audience`)
for freshness tracking. Screenshots live in `docs/help/img/` and are served by a
path-traversal-guarded view. A staff-only `/help/status/` page flags stale docs; a
`check_docs` management command validates frontmatter, image links, and internal links
(CI-runnable gate). The existing orphaned `manual_autosegmentation_help.html` content is
migrated into `how-to/manual-autosegmentation.md`.

**Tech Stack:** Django 6.0, `markdown` package (new dependency), PyYAML (already in
requirements), hand-rolled `help.css` (no Tailwind typography plugin — none is installed).

**Spec:** `docs/help-audit-2026-11-30.md` — the template audit. Confusing areas are
labeled C1–C16 there; §4 maps them to the 30 planned documents; §5 is the system
design. The executor must read the audit before writing any content.

## Global Constraints

- Content lives in plain Markdown + YAML frontmatter under `docs/help/`. No CMS, no
  database models, no new JS libraries.
- Frontmatter schema (enforced by loader + `check_docs`):
  - `title` (string, required, non-empty)
  - `summary` (one line, required — used on index + search)
  - `updated` (`YYYY-MM-DD`, required — set to the real last-content-change date)
  - `status` (`current` | `draft`, default `current`)
  - `audience` (`all` | `physicists` | `admin-staff`, default `all`)
  - `section` is **not** in frontmatter — it is the directory name.
- Diátaxis discipline (see https://diataxis.fr): Tutorials = learning-oriented, first
  steps only; How-to = task-oriented imperative guides (the primary focus of this
  project); Reference = accurate factual descriptions of pages/fields/statuses;
  Explanation = concepts and background. Do not mix genres in one file.
- Help content is public (no login required, no permission checks) except
  `/help/status/` (staff only).
- Stale threshold: `HELP_STALE_DAYS = 180` (setting).
- Screenshot convention: `docs/help/img/<area>-<page>-<state>.png`, referenced in
  Markdown as `![alt text](img/<file>.png)`. The renderer rewrites `src="img/` to
  `src="/help/img/`.
- Medical-safety rule: the canonical disclaimer lives in
  `explanation/safety-and-verification.md`; every how-to that produces AI
  segmentation output must include the line:
  "Before clinical use, verify all contours per [Safety & verification](/help/explanation/safety-and-verification/)."
- Every how-to ends with a `## Troubleshooting` section (at least one Q&A) and a
  `## Related` section (links to sibling docs).
- Settings added to `draw_client/settings.py`: `HELP_DOCS_ROOT = BASE_DIR / "docs" / "help"`,
  `HELP_STALE_DAYS = 180`, and `'help_center'` in `INSTALLED_APPS` (after
  `'dicom_server'`).
- URL namespace: `help_center`; project mount point: `path("help/", include("help_center.urls"))`.
- Commit after every task. Commit messages: imperative mood, one line (repo style).
- Test command: `./venv/bin/python manage.py test help_center -v 1`
  (all `help_center` tests must pass after each task).
- The live-docs tree under `docs/help/` is the *production* content; tests use a
  temporary fixture tree via `@override_settings(HELP_DOCS_ROOT=...)`. Never point
  tests at the real tree.

## File Structure

```
help_center/                         NEW Django app
  __init__.py
  apps.py                            HelpCenterConfig
  urls.py                            help_index / help_status / help_img / help_page
  views.py                           4 views + render_markdown()
  utils/__init__.py
  utils/docs.py                      Doc dataclass, frontmatter parser, DocsIndex, load_docs
  management/__init__.py
  management/commands/__init__.py
  management/commands/check_docs.py  frontmatter/image/internal-link validator
  tests/__init__.py
  tests/test_docs.py                 loader unit tests (fixture tree)
  tests/test_views.py                index/page/img/status view tests (fixture tree)
  tests/test_check_docs.py           command tests (fixture tree)
templates/help_center/               NEW
  base_help.html                     sidebar layout (extends base.html)
  index.html                         landing: section cards + client-side search
  page.html                          single doc render
  status.html                        staff-only freshness table
static/help_center/help.css          NEW hand-rolled typography for .help-prose
docs/help/                           NEW content root (the Diátaxis tree)
  tutorials/   (2 docs)
  how-to/      (20 docs)
  reference/   (4 docs)
  explanation/ (4 docs)
  img/         (screenshots; renamed from screenshots/ + new captures)
```

Modified existing files:

```
draw_client/settings.py              +INSTALLED_APPS entry, +HELP_DOCS_ROOT, +HELP_STALE_DAYS
draw_client/urls.py                  +path("help/", include("help_center.urls"))
requirements.txt                      +markdown (pinned)
templates/cotton/navbar/index.html   +Help link (desktop nav + mobile menu)
README.md                            +Help Center section (content layout, update workflow)
screenshots/                         moved to docs/help/img/ (git mv, renamed)
```

## Task Map (14 tasks, dependency order)

| # | Task | Deliverable |
|---|------|-------------|
| 1 | App scaffold + settings + dependency | `GET /help/` returns a placeholder page |
| 2 | Docs loader (`utils/docs.py`) | `load_docs()` parses frontmatter; unit tests |
| 3 | Markdown rendering + page view + layout | `GET /help/how-to/<slug>/` renders a doc |
| 4 | Index view + client-side search | `GET /help/` lists all docs, live filter |
| 5 | Navbar Help link | Desktop + mobile links; visible without login |
| 6 | `check_docs` management command | CI gate for frontmatter/images/links |
| 7 | Screenshot capture + relocation | `docs/help/img/` complete per §Task 7 table |
| 8 | Content A: patient processing, autoseg, viewer, templates (9 how-tos) | docs/help/how-to/* batch A |
| 9 | Content B: RBS, spatial overlap, ratings (7 how-tos) | docs/help/how-to/* batch B |
| 10 | Content C: DICOM server, configuration, logs, statistics (5 how-tos) | docs/help/how-to/* batch C + migrate orphaned help page |
| 11 | Reference docs (4) | inventory, glossary, statuses, operations catalog |
| 12 | Explanation (4) + Tutorials (2) | concept docs, canonical disclaimer, first-run tutorials |
| 13 | Staff Documentation Status page | stale-flag table at /help/status/ |
| 14 | README/maintenance workflow + final gate | `check_docs` clean; full test suite green |

---

### Task 1: App scaffold + settings + dependency

**Files:**
- Create: `help_center/__init__.py`, `help_center/apps.py`, `help_center/urls.py`, `help_center/views.py`, `help_center/utils/__init__.py`, `help_center/tests/__init__.py`, `help_center/tests/test_views.py`
- Modify: `draw_client/settings.py` (INSTALLED_APPS + 2 settings), `draw_client/urls.py`, `requirements.txt`

**Interfaces:**
- Consumes: nothing
- Produces: URL names `help_center:help_index` (and later `help_page`, `help_img`,
  `help_status`), settings `HELP_DOCS_ROOT` (Path) and `HELP_STALE_DAYS` (int).

- [ ] **Step 1: Install and pin the `markdown` dependency**

```bash
./venv/bin/pip install markdown
./venv/bin/pip freeze | grep '^markdown==' >> requirements.txt   # append sorted position later is fine
```

Edit `requirements.txt` to keep the alphabetical grouping (place `markdown==<version>`
between `lazy-loader` and `matplotlib`).

- [ ] **Step 2: Create the app package**

`help_center/apps.py`:

```python
from django.apps import AppConfig


class HelpCenterConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "help_center"
```

`help_center/__init__.py` and `help_center/utils/__init__.py` and
`help_center/tests/__init__.py`: empty files.

`help_center/views.py` (placeholder — replaced in Tasks 3–4):

```python
from django.shortcuts import render


def help_index(request):
    """Placeholder landing page; real implementation in Task 4."""
    return render(request, "help_center/index.html")
```

- [ ] **Step 3: Create a minimal index template**

`templates/help_center/index.html`:

```html
{% extends 'base.html' %}

{% block title %}DRAW Help{% endblock %}

{% block content %}
<h1 class="text-2xl font-bold text-gray-900">Help Center</h1>
<p class="text-gray-600 mt-2">Loading… (content wired up in a later task)</p>
{% endblock %}
```

- [ ] **Step 4: Wire settings and URLs**

In `draw_client/settings.py` `INSTALLED_APPS`, append `'help_center',` after
`'dicom_server',`. Near `STATIC_URL` add:

```python
HELP_DOCS_ROOT = BASE_DIR / "docs" / "help"
HELP_STALE_DAYS = 180
```

In `draw_client/urls.py` add the import `from django.urls import include, path`
(already present) and append:

```python
    path('help/', include('help_center.urls')),
```

`help_center/urls.py`:

```python
from django.urls import path
from . import views

app_name = "help_center"

urlpatterns = [
    path("", views.help_index, name="help_index"),
    # help_status, help_img and help_page are added in Tasks 3 and 4.
]
```

- [ ] **Step 5: Write the failing test**

`help_center/tests/test_views.py`:

```python
from django.test import TestCase
from django.urls import reverse


class HelpIndexSmokeTest(TestCase):
    def test_help_index_is_public_and_renders(self):
        response = self.client.get(reverse("help_center:help_index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Help Center")
```

- [ ] **Step 6: Run the test and verify it passes**

Run: `./venv/bin/python manage.py test help_center -v 2`
Expected: PASS (1 test).

- [ ] **Step 7: Commit**

```bash
git add help_center/ draw_client/settings.py draw_client/urls.py requirements.txt \
    requirements.txt.bak-20261127 templates/help_center/index.html
git commit -m "Add help_center app scaffold with public /help/ landing page"
```

Note: only add `requirements.txt.bak-20261127` if it was modified by your tooling;
otherwise drop it from the `git add`.

---

### Task 2: Docs loader (`help_center/utils/docs.py`)

**Files:**
- Create: `help_center/utils/docs.py`, `help_center/tests/test_docs.py`

**Interfaces:**
- Consumes: setting `HELP_DOCS_ROOT` (used by views, not the loader itself — loader
  takes an explicit `root: Path`)
- Produces:
  - `Doc` (frozen dataclass): `section`, `slug`, `title`, `summary`, `updated`
    (`datetime.date`), `status`, `audience`, `body` (str, Markdown without
    frontmatter), `path` (`Path`)
  - `DocError` (frozen dataclass): `path`, `message`
  - `DocsIndex` with `.docs`, `.errors`, `.by_slug(section, slug) -> Doc | None`,
    `.sectioned() -> dict[str, list[Doc]]` (always all four sections, each list
    sorted by title case-insensitively)
  - `load_docs(root: Path) -> DocsIndex`
  - `SECTIONS = ("tutorials", "how-to", "reference", "explanation")`
  - `SECTION_TITLES: dict[str, str]`

- [ ] **Step 1: Write the failing tests**

`help_center/tests/test_docs.py`:

```python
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
        sections = self.index.sectioned()
        self.assertEqual(set(sections), set(SECTIONS))
        self.assertEqual([d.slug for d in sections["explanation"]], ["a", "b"])

    def test_missing_section_directory_is_not_an_error(self):
        index = load_docs(self.tmp)  # only how-to/ exists
        self.assertEqual(index.sectioned()["tutorials"], [])
```

- [ ] **Step 2: Run tests and verify they fail**

Run: `./venv/bin/python manage.py test help_center.tests.test_docs -v 2`
Expected: FAIL with `ModuleNotFoundError: No module named 'help_center.utils.docs'`.

- [ ] **Step 3: Implement the loader**

`help_center/utils/docs.py`:

```python
"""Load help documentation from Markdown files with YAML frontmatter.

The content tree is ``docs/help/`` with one subdirectory per Diataxis section:
``tutorials``, ``how-to``, ``reference``, ``explanation``. Each ``*.md`` file
starts with a ``---`` frontmatter block (YAML mapping) containing:

    title:    required, non-empty
    summary:  required, non-empty one-line description
    updated:  required, ISO date (YYYY-MM-DD)
    status:   "current" (default) or "draft"
    audience: "all" (default), "physicists", or "admin-staff"
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

SECTIONS = ("tutorials", "how-to", "reference", "explanation")
SECTION_TITLES = {
    "tutorials": "Tutorials",
    "how-to": "How-to Guides",
    "reference": "Reference",
    "explanation": "Explanation",
}
_STATUSES = ("current", "draft")
_AUDIENCES = ("all", "physicists", "admin-staff")


@dataclass(frozen=True)
class Doc:
    section: str
    slug: str
    title: str
    summary: str
    updated: date
    status: str
    audience: str
    body: str
    path: Path


@dataclass(frozen=True)
class DocError:
    path: Path
    message: str


class DocsIndex:
    def __init__(self, docs, errors):
        self.docs = docs
        self.errors = errors

    def by_slug(self, section, slug):
        for doc in self.docs:
            if doc.section == section and doc.slug == slug:
                return doc
        return None

    def sectioned(self):
        return {
            name: sorted(
                (d for d in self.docs if d.section == name),
                key=lambda d: d.title.lower(),
            )
            for name in SECTIONS
        }


def _parse_frontmatter(text):
    """Split a Markdown file into (meta_dict, body). Raises ValueError on bad input."""
    if not text.startswith("---"):
        raise ValueError("file does not start with a frontmatter block")
    end = text.find("\n---", 3)
    if end == -1:
        raise ValueError("unterminated frontmatter block")
    raw = text[3:end].strip()
    body = text[end + 4:].lstrip("\n")
    meta = yaml.safe_load(raw) or {}
    if not isinstance(meta, dict):
        raise ValueError("frontmatter must be a YAML mapping")
    return meta, body


def _validate(doc: Doc) -> None:
    if not doc.title:
        raise ValueError("title must be non-empty")
    if not doc.summary:
        raise ValueError("summary must be non-empty")
    if doc.status not in _STATUSES:
        raise ValueError(f"status must be one of {_STATUSES}")
    if doc.audience not in _AUDIENCES:
        raise ValueError(f"audience must be one of {_AUDIENCES}")


def load_docs(root):
    root = Path(root)
    docs, errors = [], []
    for section in SECTIONS:
        section_dir = root / section
        if not section_dir.is_dir():
            continue
        for md_path in sorted(section_dir.glob("*.md")):
            try:
                meta, body = _parse_frontmatter(md_path.read_text(encoding="utf-8"))
                doc = Doc(
                    section=section,
                    slug=md_path.stem,
                    title=str(meta["title"]).strip(),
                    summary=str(meta["summary"]).strip(),
                    updated=date.fromisoformat(str(meta["updated"])),
                    status=str(meta.get("status", "current")).strip(),
                    audience=str(meta.get("audience", "all")).strip(),
                    body=body,
                    path=md_path,
                )
                _validate(doc)
                docs.append(doc)
            except (KeyError, ValueError, TypeError) as exc:
                errors.append(DocError(md_path, str(exc)))
    return DocsIndex(docs, errors)
```

- [ ] **Step 4: Run tests and verify they pass**

Run: `./venv/bin/python manage.py test help_center -v 2`
Expected: PASS (all tests).

- [ ] **Step 5: Commit**

```bash
git add help_center/utils/docs.py help_center/tests/test_docs.py
git commit -m "Add help docs loader with frontmatter validation"
```

---

### Task 3: Markdown rendering + page view + help layout

**Files:**
- Create: `templates/help_center/base_help.html`, `templates/help_center/page.html`, `static/help_center/help.css`
- Modify: `help_center/views.py` (add `render_markdown`, `help_page`, `_toc_items`), `help_center/urls.py` (add `help_page`), `help_center/tests/test_views.py`

**Interfaces:**
- Consumes: `load_docs`, `DocsIndex`, `SECTIONS`, `SECTION_TITLES` (Task 2); setting
  `HELP_DOCS_ROOT`
- Produces: view `help_page(request, section, slug)`; URL name `help_center:help_page`
  (route `<section>/<slug:slug>/`); view context contract used by `base_help.html`:
  `toc_items` = list of `{"key", "title", "docs", "active"}` dicts; `section_titles`
  (dict, for template title blocks).

- [ ] **Step 1: Write the failing tests**

Append to `help_center/tests/test_views.py`:

```python
import tempfile
from pathlib import Path
from django.test import override_settings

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
```

- [ ] **Step 2: Run tests and verify they fail**

Run: `./venv/bin/python manage.py test help_center.tests.test_views -v 2`
Expected: FAIL (page route not found / view missing).

- [ ] **Step 3: Implement rendering and the page view**

Replace `help_center/views.py` with:

```python
"""Views for the in-app Help Center (Diataxis-organized Markdown docs)."""
from pathlib import Path

import markdown
from django.conf import settings
from django.http import Http404
from django.shortcuts import render

from .utils.docs import SECTIONS, SECTION_TITLES, load_docs

_MD_EXTENSIONS = ["tables", "fenced_code", "sane_lists"]


def render_markdown(body):
    """Render doc Markdown to HTML, rewriting local image paths to /help/img/."""
    html = markdown.markdown(body, extensions=_MD_EXTENSIONS)
    return html.replace('src="img/', 'src="/help/img/')


def _index():
    return load_docs(Path(settings.HELP_DOCS_ROOT))


def _toc_items(index, active_section=None):
    sections = index.sectioned()
    return [
        {
            "key": name,
            "title": SECTION_TITLES[name],
            "docs": sections[name],
            "active": name == active_section,
        }
        for name in SECTIONS
    ]


def help_index(request):
    """Placeholder landing page; real implementation in Task 4."""
    return render(request, "help_center/index.html")


def help_page(request, section, slug):
    if section not in SECTIONS:
        raise Http404
    index = _index()
    doc = index.by_slug(section, slug)
    if doc is None:
        raise Http404
    return render(
        request,
        "help_center/page.html",
        {
            "page_title": doc.title,
            "doc": doc,
            "html_body": render_markdown(doc.body),
            "toc_items": _toc_items(index, active_section=section),
        },
    )
```

Add to `help_center/urls.py` `urlpatterns` (order: `status/` and `img/` before the
catch-all section route — not strictly required, keep it explicit):

```python
    path("<section>/<slug:slug>/", views.help_page, name="help_page"),
```

- [ ] **Step 4: Create the layout, page template, and CSS**

`templates/help_center/base_help.html`:

```html
{% extends 'base.html' %}
{% load static %}

{% block title %}{{ page_title }} — DRAW Help{% endblock %}

{% block content %}
<link rel="stylesheet" href="{% static 'help_center/help.css' %}">
<div class="max-w-7xl mx-auto flex gap-8 items-start">
    <!-- Sidebar -->
    <aside class="hidden lg:block w-64 shrink-0">
        <nav class="sticky top-8 space-y-5 pr-2" aria-label="Help sections">
            {% for item in toc_items %}
            <div>
                <p class="text-xs font-semibold uppercase tracking-wide
                           {% if item.active %}text-amber-600{% else %}text-gray-400{% endif %}">
                    {{ item.title }}
                </p>
                <ul class="mt-1.5 space-y-1">
                    {% for doc in item.docs %}
                    <li>
                        <a href="{% url 'help_center:help_page' doc.section doc.slug %}"
                           class="block text-sm {% if item.active and doc.slug == slug %}text-ink-900 font-semibold{% else %}text-gray-600 hover:text-ink-900{% endif %}">
                            {{ doc.title }}
                        </a>
                    </li>
                    {% empty %}
                    <li class="text-xs text-gray-400">No documents yet</li>
                    {% endfor %}
                </ul>
            </div>
            {% endfor %}
        </nav>
    </aside>

    <!-- Main content -->
    <main class="flex-1 min-w-0 bg-white rounded-xl border border-gray-200 shadow-sm p-8">
        {% block help_content %}{% endblock %}
    </main>
</div>
{% endblock %}
```

Note: the sidebar's "active doc" check uses `slug`, so `page.html` must pass
`slug=doc.slug` in context — add it to the `help_page` context dict (extend the dict
in Step 3 with `"slug": doc.slug`).

`templates/help_center/page.html`:

```html
{% extends 'help_center/base_help.html' %}

{% block help_content %}
<div class="help-prose max-w-3xl">
    <h1>{{ doc.title }}</h1>
    <p class="help-meta">
        Updated {{ doc.updated }}
        · {% if doc.status == 'draft' %}Draft{% else %}Reviewed{% endif %}
        · {{ doc.summary }}
    </p>
    {{ html_body|safe }}
</div>
{% endblock %}
```

`static/help_center/help.css` (hand-rolled typography; no Tailwind typography
plugin is installed):

```css
/* Typography for rendered help Markdown (.help-prose) */
.help-prose { color: #374151; line-height: 1.65; font-size: 0.95rem; }
.help-prose h1 { font-size: 1.9rem; font-weight: 700; color: #111827; margin: 0 0 .75rem; line-height: 1.2; }
.help-prose h2 { font-size: 1.35rem; font-weight: 600; color: #111827; margin: 1.75rem 0 .5rem; padding-bottom: .25rem; border-bottom: 1px solid #e5e7eb; }
.help-prose h3 { font-size: 1.1rem; font-weight: 600; color: #1f2937; margin: 1.25rem 0 .4rem; }
.help-prose p { margin: .65rem 0; }
.help-prose ul, .help-prose ol { margin: .65rem 0; padding-left: 1.4rem; }
.help-prose li { margin: .3rem 0; }
.help-prose ul { list-style: disc; }
.help-prose ol { list-style: decimal; }
.help-prose a { color: #2563eb; text-decoration: underline; }
.help-prose code { background: #f3f4f6; border: 1px solid #e5e7eb; border-radius: .25rem; padding: .1rem .3rem; font-size: .85em; }
.help-prose pre { background: #0b1526; color: #e5e7eb; border-radius: .5rem; padding: .9rem 1rem; overflow-x: auto; margin: .9rem 0; }
.help-prose pre code { background: transparent; border: 0; padding: 0; color: inherit; }
.help-prose table { width: 100%; border-collapse: collapse; margin: .9rem 0; font-size: .9rem; }
.help-prose th { text-align: left; background: #f9fafb; }
.help-prose th, .help-prose td { border: 1px solid #e5e7eb; padding: .5rem .65rem; }
.help-prose img { max-width: 100%; border: 1px solid #e5e7eb; border-radius: .5rem; margin: .9rem 0; box-shadow: 0 1px 3px rgba(0,0,0,.08); }
.help-prose blockquote { border-left: 3px solid #f59e0b; background: #fffbeb; padding: .6rem .9rem; margin: .9rem 0; border-radius: 0 .375rem .375rem 0; color: #92400e; }
.help-prose hr { border: 0; border-top: 1px solid #e5e7eb; margin: 1.5rem 0; }
.help-meta { color: #6b7280; font-size: .85rem; margin-bottom: 1.25rem; padding-bottom: .75rem; border-bottom: 1px solid #f3f4f6; }
```

- [ ] **Step 5: Run tests and verify they pass**

Run: `./venv/bin/python manage.py test help_center -v 2`
Expected: PASS (all tests).

- [ ] **Step 6: Manual verification**

Start the dev server (`./venv/bin/python manage.py runserver`), create a scratch
doc at `docs/help/how-to/scratch.md` (valid frontmatter + a table + an image
reference), open `http://localhost:8000/help/how-to/scratch/`. Verify the sidebar,
typography, and that a missing image 404s gracefully until the image-serving view
at the end of this task lands (see "Image-serving view" below). Delete
`scratch.md` before committing.

- [ ] **Step 7: Commit**

```bash
git add help_center/views.py help_center/urls.py help_center/tests/test_views.py \
    templates/help_center/base_help.html templates/help_center/page.html \
    static/help_center/help.css
git commit -m "Render help docs with sidebar layout and Markdown support"
```

**Image-serving view (small addition, same task):** add to `help_center/views.py`:

```python
from django.http import FileResponse, Http404

def help_img(request, img_path):
    """Serve screenshots from docs/help/img/ with path-traversal protection."""
    img_dir = Path(settings.HELP_DOCS_ROOT) / "img"
    target = (img_dir / img_path).resolve()
    if not str(target).startswith(str(img_dir.resolve())) or not target.is_file():
        raise Http404
    return FileResponse(target)
```

and to `help_center/urls.py`:

```python
    path("img/<path:img_path>", views.help_img, name="help_img"),
```

Add to `help_center/tests/test_views.py`:

```python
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
```

(Folder `/etc/passwd` must not be served. Django's WSGI test client normalizes
`../` in URLs; if the traversal test passes because the client itself rejects the
URL, additionally verify the guard logic by calling
`help_img(self.client, "img_dir/..%2Fsecret")` style input is not applicable —
instead unit-test the guard directly:)

```python
    def test_img_guard_rejects_siblings_of_img_dir(self):
        from django.http import Http404
        from help_center.views import help_img
        # A doc sitting next to img/ must not be reachable.
        (self.tmp / "sibling.png").write_bytes(b"secret")
        with self.assertRaises(Http404):
            help_img(self.client, "..%2Fsibling.png".replace("%2F", "/"))
```

Include these in Step 5's passing run.

---

### Task 4: Index view + client-side search

**Files:**
- Modify: `help_center/views.py` (replace placeholder `help_index`), `templates/help_center/index.html` (replace placeholder), `help_center/tests/test_views.py`

**Interfaces:**
- Consumes: Task 2/3 (`_index`, `_toc_items`, `DocsIndex`)
- Produces: `GET /help/` listing all docs grouped by section with a live
  client-side filter (no JS libraries).

- [ ] **Step 1: Write the failing test**

Append to `help_center/tests/test_views.py`:

```python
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
        self.assertContains(response, 'data-search=\'[{"section": "how-to"')
```

(Keep `setUpClass` from the parent; the fixture tree already exists.)

- [ ] **Step 2: Run test, verify failure**

Run: `./venv/bin/python manage.py test help_center.tests.test_views -v 2`
Expected: FAIL.

- [ ] **Step 3: Implement the index view**

In `help_center/views.py`, replace the placeholder `help_index`:

```python
import json


def help_index(request):
    index = _index()
    search_items = [
        {"section": d.section, "slug": d.slug, "title": d.title, "summary": d.summary}
        for d in index.docs
    ]
    return render(
        request,
        "help_center/index.html",
        {
            "page_title": "Help",
            "toc_items": _toc_items(index),
            "search_json": json.dumps(search_items, separators=(",", ":")),
            "doc_count": len(index.docs),
        },
    )
```

- [ ] **Step 4: Implement the index template**

Replace `templates/help_center/index.html`:

```html
{% extends 'help_center/base_help.html' %}
{% load static %}

{% block help_content %}
<div class="help-prose max-w-3xl">
    <h1>DRAW Help Center</h1>
    <p class="help-meta">{{ doc_count }} documents · organized by the
        <a href="https://diataxis.fr" target="_blank" rel="noopener">Diátaxis</a>
        framework: Tutorials (learn), How-to (do), Reference (look up),
        Explanation (understand).</p>

    <div class="relative mb-6">
        <input type="search" id="help-search-input" placeholder="Search help topics…"
               class="w-full border border-gray-300 rounded-lg px-4 py-2.5 text-sm
                      focus:outline-none focus:ring-2 focus:ring-amber-400"
               autocomplete="off">
    </div>
    <div id="help-search-results" class="space-y-2"></div>

    {% for item in toc_items %}
    <h2>{{ item.title }}</h2>
    <ul class="help-index-list">
        {% for doc in item.docs %}
        <li>
            <a href="{% url 'help_center:help_page' doc.section doc.slug %}">{{ doc.title }}</a>
            <span class="text-gray-500"> — {{ doc.summary }}</span>
        </li>
        {% empty %}
        <li class="text-gray-400">No documents yet.</li>
        {% endfor %}
    </ul>
    {% endfor %}
</div>
{% endblock %}

{% block extra_js %}
<script id="help-search-data" type="application/json">{{ search_json }}</script>
<script>
(function () {
    const data = JSON.parse(document.getElementById("help-search-data").textContent);
    const input = document.getElementById("help-search-input");
    const results = document.getElementById("help-search-results");
    const list = document.querySelector(".help-index-list");
    let active = false;

    function esc(s) { return s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }

    function applyFilter() {
        const q = input.value.trim().toLowerCase();
        if (!q) {
            results.innerHTML = "";
            document.querySelectorAll(".help-index-list li").forEach(li => li.style.display = "");
            active = false;
            return;
        }
        active = true;
        document.querySelectorAll(".help-index-list li").forEach(li => li.style.display = "none");
        const hits = data.filter(d =>
            d.title.toLowerCase().includes(q) || d.summary.toLowerCase().includes(q)
        );
        results.innerHTML = hits.length
            ? hits.map(d =>
                `<a class="block border border-gray-200 rounded-lg px-3 py-2 hover:bg-amber-50"
                   href="/help/${d.section}/${d.slug}/">
                   <strong class="text-sm text-gray-900">${esc(d.title)}</strong>
                   <span class="block text-xs text-gray-500">${esc(d.summary)}</span>
                 </a>`).join("")
            : `<p class="text-sm text-gray-500">No help topics match “${esc(input.value)}”.</p>`;
    }

    input.addEventListener("input", applyFilter);
    input.addEventListener("focus", applyFilter);
    input.addEventListener("blur", () => setTimeout(() => {
        if (!input.value) { results.innerHTML = ""; active = false;
            document.querySelectorAll(".help-index-list li").forEach(li => li.style.display = ""); }
    }, 150));
})();
</script>
{% endblock %}
```

- [ ] **Step 5: Run tests, verify pass**

Run: `./venv/bin/python manage.py test help_center -v 2`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add help_center/views.py templates/help_center/index.html help_center/tests/test_views.py
git commit -m "Add help index page with client-side search"
```

---

### Task 5: Navbar Help link

**Files:**
- Modify: `templates/cotton/navbar/index.html` (desktop nav + mobile menu), `help_center/tests/test_views.py`

**Interfaces:**
- Consumes: URL name `help_center:help_index`
- Produces: a "Help" link visible to everyone (logged-in and anonymous), on desktop
  and mobile.

- [ ] **Step 1: Write the failing test**

Append to `help_center/tests/test_views.py`:

```python
class NavbarHelpLinkTest(TestCase):
    def test_home_page_shows_help_link(self):
        response = self.client.get("/")
        self.assertContains(response, '<a href="/help/"')
```

- [ ] **Step 2: Run test, verify failure**

Run: `./venv/bin/python manage.py test help_center.tests.test_views -v 2`
Expected: FAIL.

- [ ] **Step 3: Add the desktop link**

In `templates/cotton/navbar/index.html`, inside the desktop
`<div class="hidden lg:flex items-center gap-1">`, immediately AFTER the closing
`</div>` of the "Configuration" dropdown (the third dropdown) and BEFORE the
`<!-- Status, Profile & Auth -->` div, insert:

```html
                <a href="{% url 'help_center:help_index' %}"
                   class="font-nav text-sm font-medium text-slate-300 hover:text-white hover:bg-white/10 px-3 py-2 rounded-md transition-colors inline-flex items-center gap-1.5">
                    <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8.228 9c.549-1.165 2.032-1.875 3.772-1.875 2.5 0 4 1.4 4 3.5 0 2.5-1.5 4.5-4.5 4.5-1.5 0-3 .25-3.5 1.5M12 22h.01M12 22a1 1 0 01-1-1v-1a1 1 0 011-1 1 1 0 011 1v1a1 1 0 01-1 1z"></path>
                    </svg>
                    Help
                </a>
```

- [ ] **Step 4: Add the mobile link**

In the mobile menu (`<div ... id="mobile-menu">`), immediately AFTER the "Home"
link, insert:

```html
                <a href="{% url 'help_center:help_index' %}" class="font-nav block text-slate-200 hover:text-white hover:bg-white/10 px-3 py-2 rounded-md text-base font-medium">
                    Help
                </a>
```

- [ ] **Step 5: Run test, verify pass**

Run: `./venv/bin/python manage.py test help_center -v 2`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add templates/cotton/navbar/index.html help_center/tests/test_views.py
git commit -m "Add Help link to desktop and mobile navigation"
```

---

### Task 6: `check_docs` management command

**Files:**
- Create: `help_center/management/__init__.py`, `help_center/management/commands/__init__.py`, `help_center/management/commands/check_docs.py`, `help_center/tests/test_check_docs.py`

**Interfaces:**
- Consumes: `load_docs` (Task 2), setting `HELP_DOCS_ROOT`
- Produces: `./venv/bin/python manage.py check_docs` — exits 0 when clean; raises
  `CommandError` (non-zero exit) when any check fails. Checks: (1) frontmatter
  errors from the loader; (2) every `![…](img/<path>)` reference resolves to a
  file under `<root>/img/`; (3) every internal help link `](/help/<section>/<slug>/)`
  resolves to a loaded doc.

- [ ] **Step 1: Write the failing test**

`help_center/tests/test_check_docs.py`:

```python
import shutil
import tempfile
import unittest
from io import StringIO
from pathlib import Path

from django.core.management import CommandError
from django.core.management import call_command
from django.test import override_settings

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
class CheckDocsTests(unittest.TestCase):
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
```

- [ ] **Step 2: Run test, verify failure**

Run: `./venv/bin/python manage.py test help_center.tests.test_check_docs -v 2`
Expected: FAIL (`check_docs` not found).

- [ ] **Step 3: Implement the command**

Create the `__init__.py` files (empty), then
`help_center/management/commands/check_docs.py`:

```python
"""Validate the help documentation tree (frontmatter, image links, internal links).

Exit 0 when clean; CommandError (non-zero) otherwise. CI-friendly: pure stdout.
"""
import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from pathlib import Path

from help_center.utils.docs import SECTIONS, load_docs

IMAGE_REF = re.compile(r"!\[[^\]]*\]\((img/[^)\s]+)\)")
HELP_LINK = re.compile(r"\]\((/help/([a-z-]+)/([a-z0-9-]+)/)\)")


class Command(BaseCommand):
    help = "Validate docs/help frontmatter, image references, and internal links."

    def handle(self, *args, **options):
        root = Path(settings.HELP_DOCS_ROOT)
        index = load_docs(root)
        problems = []

        for err in index.errors:
            problems.append(f"frontmatter: {err.path.name}: {err.message}")

        slugs = {(d.section, d.slug) for d in index.docs}
        img_dir = root / "img"

        for doc in index.docs:
            for ref in IMAGE_REF.findall(doc.body):
                if not (img_dir / ref).is_file():
                    problems.append(f"image: {doc.section}/{doc.slug}: missing {ref}")
            for url, section, slug in HELP_LINK.findall(doc.body):
                if (section, slug) not in slugs and section in SECTIONS:
                    problems.append(f"link: {doc.section}/{doc.slug}: unknown target {url}")

        if problems:
            for p in problems:
                self.stdout.write(self.style.ERROR(f"- {p}"))
            raise CommandError(f"{len(problems)} problem(s) found in {root}")

        self.stdout.write(
            self.style.SUCCESS(f"OK: {len(index.docs)} docs, 0 problems ({root})")
        )
```

- [ ] **Step 4: Run test, verify pass**

Run: `./venv/bin/python manage.py test help_center -v 2`
Expected: PASS.

- [ ] **Step 5: Run against the real (still mostly empty) tree**

Run: `./venv/bin/python manage.py check_docs`
Expected: `OK: 0 docs, 0 problems (...)` (or however many real docs exist by now).

- [ ] **Step 6: Commit**

```bash
git add help_center/management/ help_center/tests/test_check_docs.py
git commit -m "Add check_docs management command for content validation"
```

---

### Task 7: Screenshot relocation + capture

**Files:**
- Move: `screenshots/*` → `docs/help/img/` (git mv + rename)
- Create: `docs/help/img/README.md` (capture convention + provenance)

**Interfaces:**
- Consumes: nothing (pure asset task)
- Produces: every image filename listed in the table below, present in
  `docs/help/img/`. Content tasks 8–12 reference these exact names.

**Convention** (write into `docs/help/img/README.md`):
- Names: `<area>-<page>-<state>.png`, lowercase, hyphens. Areas: `processing`,
  `patient`, `viewer`, `template`, `wizard`, `rulegroup`, `rbs`, `overlap`,
  `ratings`, `dicom-server`, `qr`, `stats`, `config`, `logs`, `account`.
- Capture with a consistent browser width (1440px) so images scale uniformly.
- Mask patient names/IDs in every image (use synthetic or de-identified data).
- When a UI element changes, recapture and update the doc's `updated:` date.

- [ ] **Step 1: Relocate existing screenshots**

```bash
mkdir -p docs/help/img
```

Rename-map (source in `screenshots/` → target in `docs/help/img/`):

| Source | Target |
|---|---|
| `login_screen.png` | `account-login.png` |
| `initial_screen.png` | `processing-home.png` |
| `processing_status.png` | `processing-series-status.png` |
| `date_pull_start.png` | `processing-series-status-filtered.png` |
| `manual_segmentation.png` | `processing-manual-autoseg-modal.png` |
| `template_step1.png` | `template-create-step1-name.png` |
| `template_step2.png` | `template-create-step2-models.png` |
| `template_step3.png` | `template-create-step3-structures.png` |
| `template_selection.png` | `template-create-step2-models-selected.png` |
| `templates.png` | `template-list.png` |
| `ruleset_step1.png` | `rulegroup-create-step1.png` |
| `ruleset_step2.png` | `rulegroup-create-step2-rules.png` |
| `rulset_list.png` | `rulegroup-list.png` |
| `system_config.png` | `config-system.png` |
| `rating.jpeg` | `viewer-rating-form.jpeg` |
| `rating_form.jpeg` | `viewer-rating-overall.jpeg` |
| `view_ratings.jpeg` | `ratings-series-detail.jpeg` |
| `periodic_tasks.png` | `dicom-server-periodic-tasks.png` |
| `task_defination.png` | `dicom-server-task-definition.png` |
| `token_set.png` | `config-token-set.png` |
| `user_groups.png` | `account-user-groups.png` |
| `staff_user.png` | `account-staff-user.png` |
| `admin_page.png` | `account-admin.png` |
| `CHAVI Relational architecture.png` | `explanation-architecture.png` |

(`git mv` each; delete `screenshots/` when empty — it must not remain, so the repo
has exactly one image home.)

- [ ] **Step 2: Capture the missing screenshots**

Use a local dev instance with the seed data in `seed_data/`. Capture each (URL →
target file):

| # | Page / state | Target file |
|---|---|---|
| 1 | Patients list with search box | `patient-list.png` |
| 2 | Patient details (studies/series) | `patient-details.png` |
| 3 | Patient details → Series tab (status badge + series fields) | `patient-details-series.png` |
| 4 | RT structure set list for a series | `patient-rt-structures.png` |
| 4 | DICOM viewer, 3D/slice with structures overlaid | `viewer-slices.png` |
| 5 | Viewer structure panel expanded | `viewer-structures.png` |
| 6 | Viewer rating form, overall quality | `viewer-rating-overall-form.png` |
| 7 | Viewer rating form, per-structure section | `viewer-rating-per-structure.png` |
| 8 | Series Processing Status → Export DICOM dialog | `processing-export-dialog.png` |
| 9 | Template detail (models & structures) | `template-detail.png` |
| 10 | Template pipeline editor with 2 rules | `template-pipeline-editor.png` |
| 11 | XML wizard: upload step | `wizard-step1-upload.png` |
| 12 | XML wizard: mapping step | `wizard-step2-map.png` |
| 13 | XML wizard: review step | `wizard-step3-review.png` |
| 14 | Rule group detail with rulesets | `rulegroup-detail.png` |
| 15 | RBS pipeline list | `rbs-pipeline-list.png` |
| 16 | RBS pipeline form, rules editor | `rbs-pipeline-form.png` |
| 17 | RBS "Run Pipeline" input selection | `rbs-job-create.png` |
| 18 | RBS job status with completed steps | `rbs-job-status.png` |
| 19 | Spatial overlap: guided compare step 1 (series list) | `overlap-compare-step1.png` |
| 20 | Spatial overlap: guided compare step 2 (VOI pairs) | `overlap-compare-step2.png` |
| 21 | Comparison detail with metric chart/table | `overlap-comparison-detail.png` |
| 22 | All metrics table | `overlap-all-metrics.png` |
| 23 | RT structure ratings list | `ratings-list.png` |
| 24 | DICOM server dashboard | `dicom-server-dashboard.png` |
| 25 | DICOM server configuration | `dicom-server-config.png` |
| 26 | Allowed AE titles | `dicom-server-ae-titles.png` |
| 27 | Remote nodes list + add form | `qr-nodes.png` |
| 28 | C-FIND query form + results | `qr-query.png` |
| 29 | Retrieve jobs | `qr-retrieve-jobs.png` |
| 30 | C-STORE push interface | `qr-cstore-push.png` |
| 31 | Statistics dashboard | `stats-dashboard.png` |
| 32 | Log console | `logs-console.png` |
| 33 | Navbar with Help link highlighted | `navbar-help.png` |
| 34 | Standalone Rate Contour Quality page (contour_rating form) | `ratings-standalone-form.png` |
| 35 | Comparison detail with metric panels | `overlap-comparison-metrics.png` |

- [ ] **Step 3: Verify**

```bash
ls docs/help/img | wc -l   # expect 24 (relocated) + 35 (new) = 59
```

Commit:

```bash
git add docs/help/img/ -u screenshots/
git commit -m "Relocate and extend help screenshots under docs/help/img"
```

---

### Task 8: Content A — patient processing, autosegmentation, viewer, templates (9 how-tos)

**Files (all under `docs/help/how-to/`):**
- Create: `monitor-series-processing.md`, `manual-autosegmentation.md`,
  `browse-patients.md`, `use-dicom-viewer.md`, `rate-contour-quality.md`,
  `export-dicom-series.md`, `create-template.md`, `edit-template.md`,
  `template-additional-structures.md`

**Interfaces:**
- Consumes: screenshots from Task 7 (`processing-*`, `patient-*`, `viewer-*`,
  `template-*`, `config-token-set`)
- Produces: 9 how-tos; the `manual-autosegmentation` doc replaces the orphaned
  `templates/dicom_handler/manual_autosegmentation_help.html` (that template is
  deleted in Task 10).

**Content rules (apply to every doc in this and later content tasks):**
- Frontmatter per the Global Constraints schema. `updated:` = today's date.
- Open with a one-sentence **Goal** (italic `*Goal: …*`) and a **Prerequisites**
  bullet list (permissions / data required).
- Numbered `## Steps` with **bold UI labels exactly as they appear in the UI**
  (e.g. click **Manual Autosegmentation**, not "the manual button").
- Each key step gets a screenshot: `![alt](img/<file>.png)`.
- End with `## Troubleshooting` (≥1 Q&A) and `## Related` (internal help links).
- Any doc that starts AI segmentation includes the canonical safety sentence
  (Global Constraints) linking `/help/explanation/safety-and-verification/`
  (the target file lands in Task 12 — `check_docs` will flag the link until then;
  that is expected and acceptable mid-plan. Task 14's gate is the binding one.)

**Exemplar — write `monitor-series-processing.md` exactly like this** (other docs in
this task follow the same shape; their content specs are the outline tables below):

```markdown
---
title: Monitor automatic DICOM series processing
summary: Watch planning CT series move through the automatic segmentation pipeline and find out what a state means.
updated: 2026-11-30
status: current
audience: all
---

*Goal: confirm that incoming CT series are being segmented automatically, and
understand what you see on the Series Processing Status page.*

**Prerequisites**

- A user account with the "view DICOM series" permission (any clinical role)
- The DICOM server service running (see [Configure the DICOM server](/help/how-to/configure-dicom-server/))

![Series Processing Status page](img/processing-series-status.png)

## Steps

1. Open **Patient Processing → Series Processing Status** from the top menu.
   The page lists every DICOM series the client has seen, newest first, with a
   processing state, patient name/ID, modality, and dates.
2. Filter the list by patient name or ID in the search box at the top
   ("Enter patient name or ID…").
   ![Filtered list](img/processing-series-status-filtered.png)
3. Read the state column. Common states: **Received**, **Processing**,
   **Completed**, **Failed**. Every state and its meaning is documented in
   [Statuses and error messages](/help/reference/statuses-and-errors/).
4. If a series is **Failed**, open its row for the error detail and follow the
   matching entry in [Statuses and error messages](/help/reference/statuses-and-errors/).
   The two most common causes are:
   - No matching rule set: create one in [Manage rule groups](/help/how-to/manage-rule-groups/).
   - API error: check the API health pill in the top-right of every page; if it
     says **API: Error** or **API: Offline**, the DRAW API is unreachable —
     contact your system administrator.
5. When the state is **Completed**, the RT structure set has been re-identified
   and placed back with the series. Find it under the patient:
   [Browse patients, studies, and series](/help/how-to/browse-patients/).

Before using any automatically generated contours for treatment planning, verify
them per [Safety & verification](/help/explanation/safety-and-verification/).

## Troubleshooting

**Q: The list looks empty even though I pushed a CT to the server.**
A: Check (1) the DICOM server received it — see the transaction log on the
[DICOM server dashboard](/help/how-to/configure-dicom-server/#transaction-log);
(2) the calling AE title is allowed — see Allowed AE Titles on the same page;
(3) a rule group matches the series metadata — unmatched series are not
segmented automatically.

**Q: When does the page refresh?**
A: The list updates as the background workers progress; use your browser refresh
if a state seems stuck for more than a few minutes, then check the
[Statistics dashboard](/help/how-to/statistics-dashboard/) for throughput.

## Related

- [Start autosegmentation manually](/help/how-to/manual-autosegmentation/)
- [Statuses and error messages](/help/reference/statuses-and-errors/)
- [How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)
```

**Outline specs for the other 7 docs** (H2 structure + required content, in order):

| File | Required H2s / content (with exact UI elements) |
|---|---|
| `manual-autosegmentation.md` | Migrate the content of the orphaned `manual_autosegmentation_help.html` (4 steps: select series via checkboxes on Series Processing Status → click **Manual Autosegmentation** in the selection action bar → pick a template per series in the modal → confirm) PLUS: which series are selectable (unprocessed only), the validation behavior, tracking progress on **Manual Processing Status**, safety sentence, screenshots `processing-manual-autoseg-modal.png`. Troubleshooting: "no templates listed" (none created — link create-template), "series greyed out" (already processed). |
| `browse-patients.md` | **Patient Processing → Patients**; search box "Search by name, patient ID, or deidentified ID…"; drill-down Patients → **Studies** (study number, date) → **Series** (per-series card: Series Instance UID, Frame of Reference UID, Series Description, Series Date, and the colored processing-status badge) → **RT Structure Sets** tab (per-RTStruct: structure table, **View in DICOM viewer**, **Rate contours**, **View ratings** actions); screenshots `patient-list.png`, `patient-details.png`, `patient-details-series.png`, `patient-rt-structures.png`. Point to the statuses reference for what the badge means. Troubleshooting: patient not visible (permissions, or series not yet processed). |
| `rate-contour-quality.md` | Explain the three rating surfaces and when to use each — table: (a) **embedded form in the DICOM viewer** (Overall Structure Set Quality: quality rating, date reviewed, reviewer name, modification level **No Modification / Minor Modification / Major Modification**, minutes spent, comments; then Individual Structure Ratings per structure) — use while reviewing slices; (b) **standalone Rate Contour Quality page** — entry points: patient details → RT structures tab (**Rate contours**), Series Processing Status row actions, RT Structure Ratings list; supports re-rating a specific RT import; (c) **read-only**: per-series **View ratings** and the global **RT Structure Ratings** list (export in `export-ratings.md`). Purpose: build a contour-quality audit/improvement dataset. Already-rated state ("This structure set has already been rated"); screenshots `viewer-rating-overall-form.png`, `viewer-rating-per-structure.png`, `ratings-standalone-form.png`. Explain where ratings go: **RT Structure Ratings** list + CSV. Safety sentence. |
| `use-dicom-viewer.md` | The viewer itself, independent of rating: open a series' RT structure set (**View in DICOM viewer** from the RT structures tab); slice navigation (previous/next, jump, CT images vs RT structures tabs); structure panel: show/hide structures, colors, selected structure details; windowing/zoom controls (transcribe exactly what the viewer UI offers — verify against `dicom_viewer.html` before writing); what the loading flow does (start-load/progress); screenshot `viewer-slices.png`, `viewer-structures.png`. Troubleshooting: "No ROI structures found" (series has no RTStruct yet), slow initial load (progress indicator, browser memory). |
| `export-dicom-series.md` | From Series Processing Status: select series (checkbox), **Export DICOM Series** action; what is included (CT + RT structure set, re-identified); export details dialog (`series_export_details`); where the file lands; screenshots `processing-export-dialog.png`. Troubleshooting: export disabled (state must be Completed). |
| `create-template.md` | 3-step wizard: Step 1 name + description (screenshot `template-create-step1-name.png`); Step 2 select models from the API catalog (`select_models` page, checkboxes, screenshot `template-create-step2-models.png`, selected state `template-create-step2-models-selected.png`); Step 3 map model output structures to clinical ROI names + properties (color, ROI type, label) (screenshot `template-create-step3-structures.png`); save; then verify on **Templates** list (screenshot `template-list.png`). Permission note: requires template-create permission (admin/senior staff — see inventory doc). Safety sentence. Troubleshooting: API health (models come from the API), mapping errors. |
| `edit-template.md` | **Templates → click a template → Edit**; change info (name/description); change model selections; edit mapped structures via **Edit Structure Properties** (color/ROI type/label, max length 54 per Eclipse convention); delete a template (consequences: rule groups referencing it stop matching); screenshot `template-detail.png`. |
| `template-additional-structures.md` | On template detail: **Additional Structures** (pipeline editor, screenshot `template-pipeline-editor.png`); explain the rule list = ordered operations (SOURCE/BOOLEAN/SPATIAL/CLEANUP/MARGIN — link [Structure operations catalog](/help/reference/structure-operations/)); **output action** semantics: CREATE_NEW = exported structure, INTERMEDIATE = working ROI not exported; "one pipeline per template" rule; save behavior (Phase 5 single-pipeline model); screenshot `template-pipeline-editor.png`. Safety sentence. |

- [ ] **Step 1: Write all 9 docs** per the exemplar + outline specs above (exemplar
  doc verbatim; the other 8 as full prose, not stubs).

- [ ] **Step 2: Verify rendering**

Start the dev server; open `/help/how-to/monitor-series-processing/` and
`/help/how-to/create-template/`; confirm tables, screenshots, and internal links
render. Run `./venv/bin/python manage.py check_docs` — unresolved "unknown target"
links are expected here ONLY for docs that later tasks create (e.g.
`configure-dicom-server`, `manage-rule-groups`, `safety-and-verification`);
frontmatter and image errors must be zero. Task 12's gate is the first
fully-clean run.

- [ ] **Step 3: Commit**

```bash
git add docs/help/how-to/
git commit -m "Add help how-to guides for processing, autosegmentation, and templates"
```

---

### Task 9: Content B — rule groups, RBS, spatial overlap, ratings (7 how-tos)

**Files (all under `docs/help/how-to/`):**
- Create: `manage-rule-groups.md`, `import-xml-template.md`, `create-rbs-pipeline.md`,
  `run-rbs-job.md`, `compare-structures.md`, `browse-export-metrics.md`,
  `export-ratings.md`

(That is 7 files — the task map says 6; this batch is the larger one and is kept
together because all docs cross-link each other.)

**Interfaces:**
- Consumes: Task 7 screenshots (`rulegroup-*`, `wizard-*`, `rbs-*`, `overlap-*`,
  `ratings-*`); Task 8 docs for cross-links
- Produces: 7 how-tos

**Outline specs** (same content rules as Task 8 — goal line, prerequisites, bold
UI labels, screenshots, Troubleshooting, Related, safety sentence where AI
segmentation output is produced):

| File | Required content (H2s + specifics) |
|---|---|
| `manage-rule-groups.md` | Explain the matching model: **Rule Group** = bundle of one or more **RuleSets**; each rule set matches DICOM tag values (operators: equals/contains/regex per UI) against an autosegmentation template. Steps: **Segmentation Configuration → Rule Groups → Create New Rule Group**; form fields (name, description); add rule sets (tag key search with VR-validated value entry — dates only accept dates, etc., screenshots `rulegroup-create-step1.png`, `rulegroup-create-step2-rules.png`); edit; add existing rule set to a group (**Add RuleSet to …**); list view (screenshot `rulegroup-list.png`, detail `rulegroup-detail.png`). Explain: a series matches the FIRST matching group (document the precedence exactly as `dicom_handler` views implement it — verify in `views.py`/`utils/manual_autosegmentation.py` before writing); legacy individual ruleset pages still exist but Rule Groups is the current path. Troubleshooting: series not auto-matched (tag mismatch, group order, API model availability). |
| `import-xml-template.md` | 4-step wizard (from **Templates** list, **Import XML Template**): Step 1 upload (supported formats: StructureTemplate + Clinical Protocol XML, ≤10 MB, screenshot `wizard-step1-upload.png`); Step 2 map XML structures to template structures (screenshot `wizard-step2-map.png`); Step 3 review mappings (**Ready to Import**, screenshot `wizard-step3-review.png`); Step 4 additional structures (optional; link `template-additional-structures.md`). Explain what the wizard does with protocol rules vs structure definitions. Troubleshooting: file rejected (format/size), structure name mismatch (case sensitivity). |
| `create-rbs-pipeline.md` | **Segmentation Configuration → Rule-Based Segmentation → Pipelines → New Pipeline**: name, description, **Public (visible to all authenticated users)** toggle, sample RTStruct selector (seeds available structure names, screenshot `rbs-pipeline-form.png`); add rules in order: pick rule type (SOURCE / BOOLEAN / SPATIAL / CLEANUP / MARGIN), parameters, **output action** (CREATE_NEW / REPLACE_EXISTING / INTERMEDIATE — screenshot `rbs-pipeline-form.png`); validate (API `validate-pipeline`); save; detail page (screenshot `rbs-pipeline-list.png` for the list). Link [Structure operations catalog](/help/reference/structure-operations/). Explain when to choose RBS vs template autosegmentation (link `choosing-segmentation.md`, Task 12 — acceptable forward link until Task 12). Safety sentence. |
| `run-rbs-job.md` | From pipeline detail: **Run** → input selection (screenshot `rbs-job-create.png`): use an existing RTStruct (uploaded or auto-segmented, searchable) or **Upload a new RTStruct**; optional image-series upload when CT is missing (`upload_image_series`); **remote retrieve** of an RTStruct from a remote DICOM node (screenshot — reuse `qr-retrieve-jobs.png` note: separate `rbs-remote-retrieve.png` capture if different, otherwise reference Task 7 #18 state); **Send result back to** a remote node or "Do not send (keep locally only)"; job tracking (step list, retry on failure, screenshot `rbs-job-status.png`); download output (single + bulk download). Troubleshooting: job failed at step N (link statuses doc), missing images (upload flow). |
| `compare-structures.md` | Two entry points and when to use each: (a) **guided** — **Structure Analysis → Compare Autosegmented with Reference** (3-step workflow: select series with autosegmented contours → upload/reference the reference RTStruct → choose VOI pairs → **Compute Metrics**; "How This Works" box; previous comparisons shown; screenshots `overlap-compare-step1.png`, `overlap-compare-step2.png`, `overlap-comparison-detail.png`); (b) **free-form** — **RTStructs → select two sets → Select VOI Pairs** (`select_comparison_pairs`, `create_comparisons`). **Metric computation** — make the compute lifecycle explicit (verify against `spatial_overlap/views.py::compute_metrics/batch_compute_metrics/bulk_compute_metrics_async` before writing): per-comparison **Compute** on the detail page ("No Metrics Computed Yet" + "Requirements for Metric Computation"), batch compute from the comparisons list, and the async bulk compute with a progress indicator ("Computing Metrics"). Document the per-VOI results panels exactly as shown in `comparison_detail.html`: **Spatial Overlap Metrics** (DSC etc.), **Volume**, **Per-Slice Statistics**, **Distance to Conformity Analysis** (Over/Undercontouring: Over/Under Count, Over/Under Mean mm, Conformity Error Distribution All Slices). Comparison list row states: **Computed**, **Computing Metrics**, **Error checking progress**, **Files Unavailable** (link statuses doc); filters **All Pairs**/**All Patients**/**Computed**. Delete a comparison; per-series history (**All Comparisons for Series**). Define **Reference VOI** (trusted/hand-drawn) vs **Test VOI** (segmentation under evaluation) inline, and point to the glossary. List the exact metric names from the code (read `spatial_overlap/utils/` — DSC, surface/volume metrics — do not invent). Troubleshooting: "Not Enough RT Structure Sets" (need both sets for the same series), "Files Unavailable" (source images/RTStructs no longer on disk — re-upload or re-retrieve), compute stuck (bulk async; check status + Statistics dashboard). |
| `browse-export-metrics.md` | **Structure Analysis → All Metrics**: filter by patient/series/VOI; table columns (metric, value, computed at, reference vs test); **Download CSV** button (`download_metrics_csv`); use cases (audit reports, model comparison). Screenshot `overlap-all-metrics.png`. |
| `export-ratings.md` | **Structure Analysis → RT Structure Ratings** (`rt_structure_ratings_list`): table of all ratings; filter; **Export CSV** (`export_rt_structure_ratings_csv`); per-series detail (**View series ratings**, screenshot `ratings-series-detail.jpeg`, list `ratings-list.png`); how ratings relate to viewer rating entry (link `rate-contour-quality.md`). |

- [ ] **Step 1: Verify precedence/semantic claims against the code** before writing
  `manage-rule-groups.md` (read the matching logic in `dicom_handler/views.py` and
  `dicom_handler/utils/manual_autosegmentation.py`) and the metric list for
  `compare-structures.md` (read `spatial_overlap/utils/`). Write only what the code
  confirms.

- [ ] **Step 2: Write all 7 docs** (full prose per the specs).

- [ ] **Step 3: Verify** — open each new page on the dev server; run `check_docs`
  (new forward-links to Task 12 files are the only allowed unresolved items).

- [ ] **Step 4: Commit**

```bash
git add docs/help/how-to/
git commit -m "Add help how-to guides for rule groups, RBS, overlap, and ratings"
```

---

### Task 10: Content C — DICOM server, QR, configuration, statistics, logs (5 how-tos) + migrate orphaned help page

**Files:**
- Create: `docs/help/how-to/configure-dicom-server.md`, `query-remote-pacs.md`,
  `statistics-dashboard.md`, `system-configuration.md`, `view-logs.md`
- Delete: `templates/dicom_handler/manual_autosegmentation_help.html`
  (content migrated in Task 8; template is orphaned dead code — verify no
  references before deleting: `grep -rn manual_autosegmentation_help` must return
  nothing)

**Interfaces:**
- Consumes: Task 7 screenshots (`dicom-server-*`, `qr-*`, `stats-dashboard.png`,
  `config-system.png`, `logs-console.png`)
- Produces: 5 how-tos; orphan template removed

**Outline specs** (same content rules; C4 mitigation: every DICOM term gets a
one-line plain-language explanation on first use, with a glossary link):

| File | Required content |
|---|---|
| `configure-dicom-server.md` | **Configuration → DICOM Configuration** (dashboard, screenshot `dicom-server-dashboard.png`): service start/stop/restart buttons; storage used; transaction statistics (24 h); **Allowed AE Titles** (what an AE title is — "the DICOM name a machine uses when connecting"; add/delete/enable, screenshot `dicom-server-ae-titles.png`); **Configuration** page (network: AE title, port, PDU; storage paths and limits; transfer syntaxes — link glossary; DIMSE services C-STORE/C-ECHO/C-FIND/C-MOVE/C-GET one-line each, screenshot `dicom-server-config.png`); **Transaction Log** filterable audit trail (anchor `#transaction-log` — the Task 8 doc links here; make sure the H2 exists). Troubleshooting: modality can't connect (AE title not allowed, firewall/port), service stopped (button + status pill). |
| `query-remote-pacs.md` | **DICOM Configuration → Query/Retrieve** area (screenshot `qr-nodes.png`): add a remote node (name, AE title, IP, port, capabilities — which box does what: C-FIND = can query, C-MOVE = can send us files, C-STORE = can receive our files); **Test connection**; **Query (C-FIND)** form (patient/study fields, screenshot `qr-query.png`) → results → retrieve a study/series (C-MOVE) → **Retrieve Jobs** list (`qr-retrieve-jobs.png`); **Send Files (C-STORE push)** to a remote node (filter series, execute; connection test; screenshot `qr-cstore-push.png`). Explain in plain language: "query = ask a remote PACS what it has; retrieve = pull it here; push = send our stored series to it." |
| `statistics-dashboard.md` | **Configuration → Statistics** (screenshot `stats-dashboard.png`): metric cards (Patients, Studies, Series, Instances, Matched Rulesets, RT Structures, Median Processing Time); Today / This Week / Past Week toggle; what "Matched Rulesets" means (series that auto-matched vs not = proxy for rule coverage); troubleshooting: zero counts (worker down — link statuses doc). |
| `system-configuration.md` | **Configuration → Configuration** (screenshot `config-system.png`): DRAW API base URL, API endpoints list, authentication (client ID/token, screenshot `config-token-set.png`); who should touch this page (system administrator only — `view_systemconfiguration` permission); what happens if the API is wrong (API health pill goes red on every page). audience: admin-staff. |
| `view-logs.md` | **Configuration → Logs** (staff only, screenshot `logs-console.png`): live console, filters, download single / download all; identifier masking note (patient identifiers are masked in logs by design — link `how-the-pipeline-works.md` Task 12); when to send a log download to the DRAW developers. audience: admin-staff. |

- [ ] **Step 1: Verify no references to the orphan template remain**, then delete it:

```bash
grep -rn "manual_autosegmentation_help" . --include='*.py' --include='*.html' | grep -v venv | grep -v node_modules
# expect: no output
git rm templates/dicom_handler/manual_autosegmentation_help.html
```

- [ ] **Step 2: Write the 5 docs** per the specs.

- [ ] **Step 3: Verify** — render each page; `check_docs` (only Task 12 forward
  links may be unresolved).

- [ ] **Step 4: Commit**

```bash
git add docs/help/how-to/ templates/dicom_handler/manual_autosegmentation_help.html
git commit -m "Add DICOM server and administration help guides; retire orphaned help template"
```

---

### Task 11: Reference docs (4)

**Files (all under `docs/help/reference/`):**
- Create: `application-inventory.md`, `glossary.md`, `statuses-and-errors.md`,
  `structure-operations.md`

**Interfaces:**
- Consumes: audit §1 (feature inventory) and §3 (findings C1–C16); Task 7
  screenshots where helpful; code as the single source of truth for statuses and
  operations
- Produces: the 4 reference pages that every how-to links to

**Genre rule (Diátaxis Reference):** factual and accurate, present-tense, no
instructions ("click here" is banned except in a single "see how-to X" pointer at
the end of each page).

**Outline specs:**

| File | Required content |
|---|---|
| `application-inventory.md` | User-friendly version of audit §1: one H2 per area (Patient Processing / Automatic segmentation / Rule-based segmentation / Structure analysis / DICOM server / System), each a table: Page (nav path) | What it does | Who sees it (role). The role column comes from `docs/CONSOLIDATED_DOCUMENTATION.md`'s role matrix (Admin / Senior Staff / Junior Staff) — re-verify each permission gate in `templates/cotton/navbar/index.html` (perms like `view_dicomseries`, `view_autosegmentationtemplate`, `view_ruleset`, `view_systemconfiguration`, `is_staff`) and note the two non-navbar entries (Home, account pages) visible to all. End with "Where is Help?" — this navbar (screenshot `navbar-help.png`). |
| `glossary.md` | Alphabetical H3-per-term entries (1–3 sentences + "See also" link). Mandatory terms: Autosegmentation template, Boolean rule, CLEANUP rule, C-STORE / C-FIND / C-MOVE / C-GET, DSC (Dice), De-identification / Re-identification, AE title, INTERMEDIATE / output action, Margin rule, Patient / Study / Series / Instance, Reference VOI vs Test VOI, RT structure set (RTStruct), Rule group, Rule set, Rule-based segmentation, SPATIAL rule, SOURCE rule, SOP class, Transfer syntax, Template (AI), Transmission of patient data (what leaves the site and what doesn't), VOI. Verify DICOM definitions against the DICOM standard (C-FIND etc. per DICOM PS3.4) and DSC against the spatial_overlap code. |
| `statuses-and-errors.md` | (1) Series processing states: enumerate EXACTLY the states the UI shows. The authoritative machine values live in `patient_details_series.html` (the colored badge) — transcribe them verbatim: `UNPROCESSED`, `RULE_MATCHED`, `MULTIPLE_RULES_MATCHED`, `RULE_NOT_MATCHED`, `DEIDENTIFIED_SUCCESSFULLY`, `DEIDENTIFICATION_FAILED`, `PENDING_TRANSFER_TO_DRAW_SERVER`, `SENT_TO_DRAW_SERVER`, `FAILED_TRANSFER_TO_DRAW_SERVER`, `RTSTRUCTURE_RECEIVED`, `INVALID_RTSTRUCTURE_RECEIVED`, `RTSTRUCTURE_EXPORTED`, `RTSTRUCTURE_EXPORT_FAILED` (rendered via `get_series_processsing_status_display` — note the green/red/yellow/grey/blue badge mapping in the same template). Add a table: State | display text | Meaning | Typical next step, and cross-check against the states shown on `series_processing_status.html`. (2) RBS job step states (from `job_status.html` / `SegmentationJob` fields). (3) API health pill values (Healthy / Degraded / Error / Offline — from the navbar JS). (4) Retrieve job states (C-MOVE). (5) Spatial-overlap comparison states (Computed / Computing Metrics / Error checking progress / Files Unavailable — from `list_comparisons.html`). (6) Top-10 error messages users actually see (grep the templates/views for `messages.error` / exception text) with cause + remedy + link to the relevant how-to. |
| `structure-operations.md` | Catalog of every rule operation in the structure-operations engine, grouped: SOURCE (which input to take), BOOLEAN (UNION / INTERSECTION / SUBTRACT / XOR — from `BooleanExpressionNode.OPERATION_TYPE_CHOICES`), SPATIAL (from `PipelineRule`/operation catalog — enumerate each with its parameters), CLEANUP (the 8 `CleanupRuleConfig.OPERATION_CHOICES`: SMOOTH_STRUCTURE, GAUSSIAN_SMOOTH, FILL_HOLES, REMOVE_SMALL_COMPONENTS, KEEP_LARGEST_COMPONENT, KEEP_N_LARGEST_COMPONENT, CLOSE_GAPS, REMOVE_PROTRUSIONS — with their parameter fields: smoothing_mm, iterations, min_size_mm3, sigma_mm, threshold, n, gap_size_mm, protrusion_size_mm), MARGIN. Each entry: name | what it does (1–2 sentences) | parameters | typical use. Source: `rule_based_segmentation/models.py`, `dicom_handler/api_views.structure_operations_catalog`, `rule_based_segmentation/utils/engine.py`. Also document the three **output actions** and the INTERMEDIATE semantics (from the RBS README) and the inherited color/ROI-type behavior. |

- [ ] **Step 1: Read the code sources listed in the specs** (models, views, engine,
  status templates) and transcribe — do not invent names.

- [ ] **Step 2: Write the 4 docs** (frontmatter: `section` by directory;
  `audience: all` except inventory which is `all`; `status: current`).

- [ ] **Step 3: Verify** — every internal link used in earlier how-tos now resolves;
  run `check_docs` (only Task 12 forward links may remain unresolved).

- [ ] **Step 4: Commit**

```bash
git add docs/help/reference/
git commit -m "Add help reference docs: inventory, glossary, statuses, operations"
```

---

### Task 12: Explanation (4) + Tutorials (2)

**Files:**
- Create: `docs/help/explanation/how-the-pipeline-works.md`,
  `docs/help/explanation/concepts.md`,
  `docs/help/explanation/choosing-segmentation.md`,
  `docs/help/explanation/safety-and-verification.md`,
  `docs/help/tutorials/first-autosegmentation.md`,
  `docs/help/tutorials/first-manual-segmentation.md`

**Interfaces:**
- Consumes: all how-tos (Task 8–10), audit §3 (C1, C2, C10, C16), home.html
  8-step explainer (canonical source for the pipeline story)
- Produces: the explanation pages every how-to's safety sentence points at; the
  two learning-first tutorials; final content set (all 31 docs)

**Genre rule:** Explanation = understanding, no steps (link to the how-to instead).
Tutorial = a single beginner, hands-on, one patient, no jargon without
immediate definition.

**Outline specs:**

| File | Required content |
|---|---|
| `how-the-pipeline-works.md` | Canonical retelling of home.html's 8 steps (Poll Directory → Parse & Match Rules → Deidentify & Prepare (YAML) → Upload to Server → Poll Server Status → Download RT Structure → Verify Integrity (checksum + metadata) → Reidentify & Restore). What leaves your site (de-identified CT only) vs what never leaves (identifiers; the mapping is kept locally and deleted after restore — verify the retention claim in `dicom_handler` import/export services before writing). Architecture screenshot `explanation-architecture.png`. Link: why de-identification exists (patient privacy), what the YAML job file is. |
| `concepts.md` | Resolves C1/C3: "Template vs Rule group vs Pipeline vs Job — one table": Template = which AI model(s) + which structures it should draw; Rule group/rule set = which incoming series automatically uses which template; Pipeline (template) = extra deterministic structure rules attached to a template; Pipeline (RBS) = standalone rule program over any RTStruct; Job = one RBS pipeline run. Use the exact UI names. Include a small ASCII/mermaid-free flow: incoming CT → (rules match?) → template → (extra structures?) → RTStruct. |
| `choosing-segmentation.md` | Resolves C2: when to use AI autosegmentation (anatomical, model available, template + rules configured — the default path) vs rule-based segmentation (deterministic derivations: margins, unions, cleanups, custom logic; or no model available). Note the deprecated legacy "generated-contour" pipeline is not user-visible (RBS README) so users never need it. Decision checklist. |
| `safety-and-verification.md` | THE canonical disclaimer page (C16): AI segmentation can make mistakes; mandatory verification by experienced personnel; final approval and responsibility rest with the treating oncologist; no liability (use the exact home.html disclaimer text as the base); what "verify" means in practice (viewer workflow link `rate-contour-quality.md`, modification types as a record of changes); when to re-run (failed/failed-state series). Linked from every segmentation how-to (Task 8–10). |
| `first-autosegmentation.md` | Tutorial (learning-oriented): "Your first patient, start to finish." Assumes a fresh install with at least one template + one rule group (prereq checklist with links). Steps: log in (screenshot `account-login.png`) → confirm API pill green → open Series Processing Status (screenshot) → wait for Completed → browse to the patient (link) → open viewer and eyeball 3 key structures (screenshot `viewer-slices.png`) → rate (link) → done. Celebratory close: "You just completed a full DRAW cycle." No sub-10-step digressions; every click gets a screenshot. |
| `first-manual-segmentation.md` | Tutorial variant for the manual path: same shape; picks the series, opens the modal (screenshot `processing-manual-autoseg-modal.png`), chooses the template, watches **Manual Processing Status**, lands in the viewer. One troubleshooting box (only two allowed: "series not selectable", "no templates"). |

- [ ] **Step 1: Write the 4 explanation docs** per spec (verify the de-identification
  retention claim in code first — `dicom_handler/import_services/` +
  `export_services/`).

- [ ] **Step 2: Write the 2 tutorials** per spec.

- [ ] **Step 3: Verify** — `./venv/bin/python manage.py check_docs` must now be
  **completely clean** (all 30 docs, all internal links resolve, all images exist).

- [ ] **Step 4: Commit**

```bash
git add docs/help/explanation/ docs/help/tutorials/
git commit -m "Add explanation and tutorial help docs; complete help content set"
```

---

### Task 13: Staff Documentation Status page

**Files:**
- Modify: `help_center/views.py` (add `help_status`), `help_center/urls.py` (add route)
- Create: `templates/help_center/status.html`
- Modify: `help_center/tests/test_views.py`

**Interfaces:**
- Consumes: Task 2 (`load_docs`, `DocsIndex`), settings `HELP_STALE_DAYS`
- Produces: `GET /help/status/` — staff-only table of every doc: section, title,
  updated, status (current/draft), stale? (yes/no), doc-link. Plus summary counts
  (total, stale count, draft count).

- [ ] **Step 1: Write the failing tests**

Append to `help_center/tests/test_views.py`:

```python
from datetime import date, timedelta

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
        User.objects.create_user("nobody", password="pw", is_staff=False)
        self.client.force_login("nobody")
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
        self.assertContains(response, "id=\"doc-status-table\"")
        # the stale row carries the marker
        self.assertContains(response, 'data-stale="true"')
```

- [ ] **Step 2: Run test, verify failure**

Run: `./venv/bin/python manage.py test help_center.tests.test_views -v 2`
Expected: FAIL (404).

- [ ] **Step 3: Implement the view and route**

In `help_center/views.py`:

```python
from datetime import timedelta
from django.contrib.admin.views.decorators import staff_member_required
from django.utils import timezone


@staff_member_required
def help_status(request):
    index = _index()
    today = date.today()
    stale_before = today - timedelta(days=settings.HELP_STALE_DAYS)
    rows = []
    for doc in sorted(index.docs, key=lambda d: (d.updated, d.title)):
        rows.append(
            {
                "doc": doc,
                "stale": doc.updated < stale_before,
                "draft": doc.status == "draft",
                "days_old": (today - doc.updated).days,
            }
        )
    for err in index.errors:
        rows.append({"error": err, "stale": True, "draft": False, "days_old": None})
    return render(
        request,
        "help_center/status.html",
        {
            "page_title": "Documentation Status",
            "rows": rows,
            "total": len(index.docs),
            "stale_count": sum(1 for r in rows if r.get("stale") and r.get("doc")),
            "draft_count": sum(1 for r in rows if r.get("draft")),
            "stale_days": settings.HELP_STALE_DAYS,
        },
    )
```

Also add `from datetime import date` at the top of `views.py` (replace the
`timedelta`-only import with `from datetime import date, timedelta`).

Add to `help_center/urls.py` `urlpatterns`:

```python
    path("status/", views.help_status, name="help_status"),
```

- [ ] **Step 4: Create the template**

`templates/help_center/status.html`:

```html
{% extends 'help_center/base_help.html' %}

{% block help_content %}
<div class="max-w-4xl">
    <h1 class="text-2xl font-bold text-gray-900 mb-2">Documentation Status</h1>
    <p class="text-sm text-gray-600 mb-6">
        {{ total }} documents · {{ stale_count }} stale (&gt; {{ stale_days }} days) ·
        {{ draft_count }} draft. Keep docs current when features change: edit the
        Markdown in <code>docs/help/</code> and update its <code>updated:</code> date.
    </p>
    <table id="doc-status-table" class="w-full text-sm border border-gray-200 rounded-lg overflow-hidden">
        <thead class="bg-gray-50 text-left text-gray-600">
            <tr>
                <th class="px-3 py-2">Section</th>
                <th class="px-3 py-2">Document</th>
                <th class="px-3 py-2">Updated</th>
                <th class="px-3 py-2">Days old</th>
                <th class="px-3 py-2">Status</th>
            </tr>
        </thead>
        <tbody>
            {% for row in rows %}
            <tr data-stale="{{ row.stale|yesno:'true,false' }}"
                class="border-t border-gray-100 {% if row.stale %}bg-red-50{% endif %}">
                {% if row.error %}
                <td class="px-3 py-2" colspan="5 text-red-700">
                    ⚠ Frontmatter error: {{ row.error.path.name }} — {{ row.error.message }}
                </td>
                {% else %}
                <td class="px-3 py-2 text-gray-500">{{ row.doc.section }}</td>
                <td class="px-3 py-2">
                    <a class="text-blue-700 hover:underline"
                       href="{% url 'help_center:help_page' row.doc.section row.doc.slug %}">
                        {{ row.doc.title }}</a>
                </td>
                <td class="px-3 py-2">{{ row.doc.updated }}</td>
                <td class="px-3 py-2">{{ row.days_old }}</td>
                <td class="px-3 py-2">
                    {% if row.draft %}<span class="text-amber-700">draft</span>{% endif %}
                    {% if row.stale %}<span class="text-red-700 font-semibold">stale</span>{% endif %}
                </td>
                {% endif %}
            </tr>
            {% endfor %}
        </tbody>
    </table>
</div>
{% endblock %}
```

- [ ] **Step 5: Run tests, verify pass**

Run: `./venv/bin/python manage.py test help_center -v 2`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add help_center/views.py help_center/urls.py templates/help_center/status.html help_center/tests/test_views.py
git commit -m "Add staff documentation-status page with stale detection"
```

---

### Task 14: README/maintenance workflow + final gate

**Files:**
- Modify: `README.md` (add "Help Center (user documentation)" section)
- Create: `docs/help/README.md` (authoring + maintenance guide for developers)
- Modify: `.github/` CI workflow if one exists — add the `check_docs` step
  (verify with `ls .github/workflows/`; if none exists, skip CI and document the
  manual command instead)

**Interfaces:**
- Consumes: everything
- Produces: maintained-docs workflow documented in-repo; final `check_docs` green;
  full test suite green

- [ ] **Step 1: Add the README section** (insert after "Technology Stack Used"):

```markdown
## Help Center (in-app user documentation)

End-user help lives at **Help** in the top navigation (any user, including
anonymous). Content is Diátaxis-organized Markdown in `docs/help/`:

- `docs/help/tutorials/`   — learning-oriented first steps
- `docs/help/how-to/`      — task-oriented guides (primary)
- `docs/help/reference/`   — pages, fields, statuses, glossary, operations
- `docs/help/explanation/` — concepts and background
- `docs/help/img/`         — screenshots (naming: `<area>-<page>-<state>.png`)

Maintenance rules:
1. When a UI feature changes, update the affected help doc in the same PR and
   bump its `updated:` date (frontmatter).
2. Recapture changed screenshots into `docs/help/img/` (convention:
   `docs/help/img/README.md`); mask patient data.
3. Run `./venv/bin/python manage.py check_docs` — it must pass (validates
   frontmatter, image links, internal links).
4. Staff can see freshness at `/help/status/` (stale = >180 days old).
5. The initial template audit and the confusing-areas register (C1–C16) is
   `docs/help-audit-2026-11-30.md` — re-audit when adding a major feature.
```

- [ ] **Step 2: Write `docs/help/README.md`** — the developer-facing authoring
  guide: the frontmatter schema (exact fields + allowed values), the Diátaxis
  quadrant decision rule ("Which quadrant? Tutorials for newcomers learning;
  How-to for a specific job; Reference for lookup; Explanation for understanding —
  if a doc serves two, split it"), the screenshot convention + capture checklist,
  the `check_docs` command, the stale policy, and a "new feature" checklist
  (doc? screenshot? updated? inventory row? status legend?).

- [ ] **Step 3: Wire CI (if workflows exist)**

If `.github/workflows/*.yml` exist, add to the main one:

```yaml
  - name: Validate help docs
    run: ./venv/bin/python manage.py check_docs
```

(adapt to the workflow's environment setup; if no Python job exists, add a minimal
job with the repo's standard setup steps). If no workflows exist, do nothing here.

- [ ] **Step 4: Final gate**

```bash
./venv/bin/python manage.py test help_center -v 2     # all green
./venv/bin/python manage.py test                      # full suite green
./venv/bin/python manage.py check_docs                # OK: 31 docs, 0 problems
```

Spot-check on the dev server: `/help/` (search works), one doc per quadrant,
`/help/status/` as staff (stale flag visible on a deliberately old fixture —
verify, then restore), navbar Help link on desktop and mobile widths, and that the
safety sentence link from a how-to lands on `safety-and-verification`.

- [ ] **Step 5: Commit**

```bash
git add README.md docs/help/README.md .github/
git commit -m "Document help center maintenance workflow and enable doc validation"
```

---

## Self-Review Notes (run at plan completion)

- **Spec coverage:** audit C1→concepts/glossary; C2→choosing-segmentation +
  structure-operations; C3→manage-rule-groups + inventory; C4→glossary +
  DICOM-server how-tos; C5→inventory role table; C6→statuses-and-errors +
  monitor doc; C7→rate-contour-quality (three-surface table) + use-dicom-viewer;
  C8→compare-structures + glossary;
  C9→inventory + system-configuration; C10→how-the-pipeline-works;
  C11→import-xml-template; C12→export-dicom-series / run-rbs-job /
  browse-export-metrics / export-ratings; C13→navbar + index; C14→Task 7;
  C15→frontmatter + status page + check_docs; C16→safety-and-verification. All 16
  covered.
- **Placeholder scan:** content tasks carry outline specs + one verbatim exemplar;
  no "TBD/TODO" anywhere; code steps contain full code.
- **Type consistency:** `Doc`/`DocsIndex`/`load_docs` signatures used identically in
  Tasks 2–6, 13; URL names `help_index/help_page/help_img/help_status` consistent
  across Tasks 1, 3, 4, 5, 13; setting names `HELP_DOCS_ROOT`/`HELP_STALE_DAYS`
  consistent; screenshot filenames in Task 7 match the references used in
  Tasks 8–12.

## Execution Handoff

**Plan complete and saved to `docs/superpowers/plans/2026-11-30-help-center-diataxis.md`. Two execution options:**

1. **Subagent-Driven (recommended)** — fresh subagent per task, review between tasks, fast iteration
2. **Inline Execution** — execute tasks in this session with batched checkpoints

Which approach?
