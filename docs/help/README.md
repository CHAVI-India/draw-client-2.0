# Help Center authoring guide (for developers)

The in-app Help Center (`/help/`) is rendered from plain Markdown in this
directory. There is no database and no CMS: the `help_center` app scans
`docs/help/` at request time, parses each file's YAML frontmatter, and renders
the body as HTML (with a small hand-rolled prose stylesheet; images are served
from `docs/help/img/` via `/help/img/<path>` with path-traversal protection).

## Directory layout (Diátaxis)

```
docs/help/
├── tutorials/     # learning-oriented: "do this once, understand it"
├── how-to/        # task-oriented guides (the primary audience content)
├── reference/     # lookup: pages, fields, statuses, tags, glossary
├── explanation/   # understanding: concepts, pipeline, safety
└── img/           # screenshots + capture.py + setup_fixtures.py + README
```

**Which quadrant?** Tutorials = a newcomer learning; How-to = a specific job
to do; Reference = fast factual lookup; Explanation = understanding why/how.
If a document serves two quadrants well, split it.

## Frontmatter schema

Every doc starts with this YAML block (all five fields required):

```yaml
---
title: Rate contour quality          # shown in the sidebar and <title>
summary: One-line description        # shown under the title and in search
updated: 2026-11-30                  # ISO date; bump on every content change
status: current                      # current | draft
audience: all                        # all | physicists | admin-staff
---
```

- `updated` drives **stale detection**: staff see "stale" on
  `/help/status/` when it is older than `HELP_STALE_DAYS` (default 180).
- `status: draft` shows a "draft" badge on the status page; draft docs are
  still published in the Help Center (the badge is for the maintainers).
- `audience` is informational (used for filtering in future UIs); it does not
  gate access.
- `check_docs` validates the frontmatter (missing fields or unparsable YAML
  fail the build), every `![](img/...)` reference, and every internal
  `/help/...` link.

## Screenshots

- Convention: `img/<area>-<page>-<state>.png` (see `img/README.md` for the
  full table of captures and which docs use them).
- Capture with `img/capture.py` (Playwright) against a local dev instance;
  `img/setup_fixtures.py` (re)creates the synthetic fixture data the
  screenshots depend on. Re-run after UI changes that affect captured pages.
- **Mask patient identifiers before publishing externally.** Dev-DB patient
  names (e.g. `DAS^PRAMOD KUMAR`) appear in some captures; the synthetic
  fixtures (comparison #1, sample rule group, sample node, sample rating) are
  marked in `img/README.md`.

## Content rules (house style)

- How-tos: *Goal* line (italic) → **Prerequisites** → numbered **Steps** with
  the exact on-screen UI labels in **bold** → **Troubleshooting** (Q&A) →
  **Related** (internal links).
- Every how-to that starts or produces AI segmentation includes the safety
  sentence linking `/help/explanation/safety-and-verification/`.
- UI labels must match the app exactly (verify against the live template or a
  fresh screenshot).
- No dead links: `manage.py check_docs` catches them.

## New-feature checklist

When you ship a feature (or a meaningful UI change):

- [ ] Is there a doc that must change? (how-to for the task, reference for the
      new fields/statuses, glossary for new terms)
- [ ] New or changed screenshot? Re-capture via `img/capture.py`.
- [ ] Bump `updated:` in every doc you touched.
- [ ] New state/metric/operation? Add it to
      `reference/statuses-and-errors.md` / `reference/glossary.md` /
      `reference/dicom-tags-rules.md` as applicable.
- [ ] New page in the nav? Add a row to
      `reference/application-inventory.md`.
- [ ] Run `./venv/bin/python manage.py check_docs` → must be clean.
- [ ] Run `./venv/bin/python manage.py test help_center` → must pass.
- [ ] Staff: review `/help/status/` after the stale window rolls.

## Tooling

| Command | What it does |
|---|---|
| `./venv/bin/python manage.py check_docs` | CI gate: frontmatter, images, internal links, required fields. Non-zero exit on problems. |
| `./venv/bin/python manage.py test help_center` | Unit tests: loader, views, img guard, check_docs, status page. |
| `/help/status/` (staff-only) | Per-doc freshness table (stale > 180 days, drafts, frontmatter errors). |
| `img/capture.py [--only name]` | Playwright re-capture of the documented pages. |
| `img/setup_fixtures.py` | Idempotent synthetic fixture creation for captures. |
