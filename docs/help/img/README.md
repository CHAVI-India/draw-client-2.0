# Help screenshots

Images used by the in-app Help Center (`/help/`).

## Conventions

- **Naming:** `<area>-<page>-<state>.png` (lowercase, hyphens). Areas:
  `account`, `patient`, `processing`, `viewer`, `template`, `wizard`,
  `rulegroup`, `rbs`, `overlap`, `ratings`, `dicom-server`, `qr`, `stats`,
  `config`, `logs`, `navbar`, `explanation`.
- **Viewport:** captured at 1440×900, full-page where the page is short;
  viewport-height shots for very long pages (e.g. comparison detail).
- **Referencing in docs:** `![alt text](img/<file>.png)` — the help renderer
  rewrites it to `/help/img/<file>.png`. `manage.py check_docs` fails when a
  referenced image is missing.

## Provenance

- Images prefixed with `account-`, `processing-home`, `template-create-step*`,
  `template-list`, `rulegroup-create-step*`, `rulegroup-list`, `config-*`,
  `dicom-server-periodic-tasks`, `dicom-server-task-definition`,
  `processing-manual-autoseg-modal`, `processing-series-status*`,
  `rating*`/`viewer-rating-*.jpeg`, `ratings-series-detail` and
  `explanation-architecture` were taken over time by the development team
  (formerly in `screenshots/`) and renamed on 2026-11-30.
- All other images were captured on 2026-11-30 by `capture.py` against a local
  dev instance (Postgres dev DB `draw_client`).

**Synthetic fixture data** (created by `setup_fixtures.py` for the screenshots):

- `rulegroup-list` / `rulegroup-detail`: sample rule group "Documentation Sample
  Rule Group" (modality = CT) linked to the Example Prostate Template.
- `qr-*`: sample remote node "Documentation Remote PACS" + allowed AE title
  `DOCPACS`.
- `overlap-comparison-detail` / `overlap-comparison-metrics` /
  `overlap-all-metrics`: comparison #1 (Bladder vs Bladder) with 12 synthetic
  metric results — values are illustrative, not measured.
- `viewer-*` and `ratings-standalone-form`: the captured series carries a sample
  rating ("Documentation Assessor", overall 8/10) so the rating UI is visible.

**Live (non-fixture) captures, re-captured 2026-12-06:**

- `qr-query-results.png`: a real completed C-FIND against the dev Orthanc node
  (query `af364fac-402f-4ee4-a5d6-229210f70569`, study level) — shows the
  search/filter bar, bulk selection (2 of 3 retrievable results selected), and
  two **Retrieved** badges. Patient names are real dev-environment data.
- `system-check.png`: the live System Check page (real task/service state).
- `dicom-server-dashboard.png` / `dicom-server-config.png` /
  `dicom-server-ae-titles.png`: re-captured after the standalone-process
  cutover (no Start/Stop buttons, no Auto-start or Transfer-Syntax sections).

**Patient data:** screenshots may show real dev-environment patient names/IDs
(e.g. `DAS^PRAMOD KUMAR`). Mask identifiers before publishing externally.

## Re-capturing after UI changes

1. Start the app: `./venv/bin/python manage.py runserver 127.0.0.1:8932`
2. (Re)create fixture data: `./venv/bin/python manage.py shell < docs/help/img/setup_fixtures.py`
3. Capture: `./venv/bin/python docs/help/img/capture.py` (add `--only name1,name2`
   to re-capture a subset; `--base` to point at another instance).
4. Update the `updated:` date in the frontmatter of every help doc that uses a
   changed image.

`capture.py` requires the `playwright` package in the venv
(`./venv/bin/pip install playwright`; browsers are cached under
`~/.cache/ms-playwright`).

## Captures and where they are used

| Image | Help doc(s) |
|---|---|
| patient-list / patient-details / patient-details-series / patient-rt-structures | how-to/browse-patients |
| viewer-slices / viewer-structures / viewer-rating-overall-form / viewer-rating-per-structure | how-to/use-dicom-viewer, how-to/rate-contour-quality |
| processing-series-status(-filtered) / processing-export-dialog / processing-manual-autoseg-modal | how-to/monitor-series-processing, how-to/manual-autosegmentation, how-to/export-dicom-series |
| template-list / template-detail / template-create-step1..3 / template-pipeline-editor | how-to/create-template, how-to/edit-template, how-to/template-additional-structures |
| wizard-step1-upload / wizard-step2-map / wizard-step3-review | how-to/import-xml-template |
| rulegroup-list / rulegroup-detail / rulegroup-create-step1..2 | how-to/manage-rule-groups |
| rbs-pipeline-list / rbs-pipeline-form / rbs-job-create / rbs-job-status | how-to/create-rbs-pipeline, how-to/run-rbs-job |
| overlap-compare-step1..2 / overlap-comparison-detail / overlap-comparison-metrics / overlap-all-metrics | how-to/compare-structures, how-to/browse-export-metrics |
| ratings-list / ratings-standalone-form / ratings-series-detail | how-to/rate-contour-quality, how-to/export-ratings |
| dicom-server-dashboard / dicom-server-config / dicom-server-ae-titles | how-to/configure-dicom-server |
| qr-nodes / qr-query / qr-query-results / qr-retrieve-jobs / qr-cstore-push | how-to/query-remote-pacs |
| system-check | how-to/system-check |
| stats-dashboard / config-system / logs-console | how-to/statistics-dashboard, how-to/system-configuration, how-to/view-logs |
| account-login / navbar-help | tutorials/*, reference/application-inventory |
