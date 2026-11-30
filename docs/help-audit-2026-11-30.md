# DRAW Client — Application Template Audit (2026-11-30)

**Purpose:** Audit of all UI templates in `templates/` to (a) establish a complete
inventory of user-facing features, (b) identify what is confusing for new end users
(oncologists, medical physicists, technologists), and (c) drive the content plan for
the in-app Help Center (Diátaxis-organized, see `docs/superpowers/plans/2026-11-30-help-center-diataxis.md`).

**Audience:** Developers + content authors. This document is *not* published to users;
its findings are distilled into the user-facing `docs/help/reference/application-inventory.md`.

---

## 1. Feature inventory (what users can actually do)

Derived from `templates/` (91 templates), `*/urls.py`, and navbar
(`templates/cotton/navbar/index.html`).

### 1.1 Patient Processing (`dicom_handler`)
| UI page | Template | What it does |
|---|---|---|
| Series Processing Status | `series_processing_status.html` | Main operational page: all DICOM series with processing state; search by patient name/ID; multi-select; **Manual Autosegmentation** action; **Export DICOM Series** action. |
| Manual Processing Status | `manual_processing_status.html` | Tracks manually-started autosegmentation jobs. |
| Patients | `patient_list.html` → `patient_details*.html` | Browse patients → studies → series → RT structure sets; view structure tables. |
| RT Structure Set list | `rt_structure_list.html` | RT structs for a series. |
| DICOM Viewer | `dicom_viewer.html` (2184 lines) | Slice viewer with structure overlays; **contour quality rating** form (overall quality, per-structure ratings, modification types: No/Minor/Major Modification, modification time, reviewer, comments). |
| Rate Contour Quality | `contour_rating.html` | Standalone rating form for a series. |
| Series ratings | `view_series_ratings.html`, `rt_structure_ratings_list.html` | Browse ratings; **CSV export**. |
| Statistics Dashboard | `statistics_dashboard.html` | Aggregated pipeline stats (today/this week/past week): patients, studies, series, instances, matched rulesets, RT structures, median processing time. |
| System Configuration | `system_configuration.html` | DRAW API base URL, endpoints, authentication (staff). |

### 1.2 Automatic Segmentation configuration (`dicom_handler`)
| UI page | Template | What it does |
|---|---|---|
| Templates | `template_list.html`, `template_detail.html`, `create_template.html`, `select_models.html`, `edit_template.html` | CRUD for autosegmentation templates: name/description, model selection, mapped structures (ROI → model output mapping), structure properties (color, ROI type, label). |
| Template pipeline editor | `template_pipeline_editor.html` + modal | Per-template **Additional Structures** rules (structure generation rules: margins, boolean ops, cleanup). |
| XML Template Wizard | `xml_template_wizard_{upload,map,review,additional}.html` | 4-step import of Eclipse XML templates: upload (≤10MB) → map structures → review → additional structures. Handles `StructureTemplate` and Clinical Protocol XML. |
| Rule Groups / RuleSets | `rulegroup_list/detail/create_multi/edit/add_ruleset.html`, `ruleset_list/detail.html` | Rule Groups bundle one or more RuleSets; RuleSets match DICOM tag values (operators, VR-validated values) to a template. Legacy individual ruleset URLs still exist (marked legacy in `urls.py`). |
| Edit Structure Properties | `edit_structure_properties.html` | Edit color/ROI type/label of a mapped structure. |

### 1.3 Rule-Based Segmentation (`rule_based_segmentation`)
| UI page | Template | What it does |
|---|---|---|
| Pipelines | `pipeline_list.html`, `pipeline_form.html`, `pipeline_detail.html` | CRUD + duplicate for `SegmentationPipeline`s (ordered rules: SOURCE, BOOLEAN, SPATIAL, CLEANUP, MARGIN…; output actions CREATE_NEW / REPLACE_EXISTING / INTERMEDIATE). Public/private visibility. |
| Jobs | `job_list.html`, `job_status.html` | Run pipeline → job; step-by-step status; retry; download output RTStruct (single + bulk). |
| Run Pipeline | `job_create.html` | Choose input RTStruct source: existing (uploaded or auto-segmented) or upload new; optionally send result back to a remote node ("Do not send / Send result back to"). |
| Remote retrieve | `remote_retrieve.html`, `remote_retrieve_status.html` | Pull an RTStruct series from a remote DICOM node as job input. |
| Upload image series | `upload_image_series.html` | Upload missing CT image series required by the pipeline. |

### 1.4 Structure Analysis (`spatial_overlap`)
| UI page | Template | What it does |
|---|---|---|
| RT Structs | `list_rtstructs.html`, `rtstruct_detail.html`, `upload_rtstruct.html` | List RT structure sets (local + auto-segmented), detail w/ VOI table, upload reference RTStruct DICOM. |
| Compare (guided) | `compare_with_reference.html`, `select_rtstruct_for_comparison.html` | 3-step guided workflow: pick series w/ autosegmented contours → pick reference (upload or existing) → pick VOI pairs → **Compute metrics**. Has a "How This Works" box and shows previous comparisons for the series. |
| Comparisons | `list_comparisons.html`, `select_comparison_pairs.html`, `create_comparisons.html`, `comparison_detail.html`, `series_comparisons.html` | Free-form pairwise comparisons: pick two RT structs, choose VOI pairs, compute, view per-VOI metrics (DSC, etc.), delete. Bulk/async compute. |
| All Metrics | `all_metrics.html` | Filterable table of every computed metric; **CSV export**. |

### 1.5 DICOM Server (`dicom_server`)
| UI page | Template | What it does |
|---|---|---|
| Dashboard | `dashboard.html` | SCP service status, start/stop/restart, storage used, transaction stats, quick actions. |
| Configuration | `config.html` | Network (AE title, port, PDU), storage paths/limits, transfer syntaxes, DIMSE services, security. |
| Allowed AE Titles | `allowed_ae_titles.html` | Manage calling AE titles (add/delete/toggle) — connection allow-list. |
| Transaction Log | `transaction_log.html` | Filterable audit of C-STORE/C-FIND/etc. transactions. |
| Remote Nodes | `qr/remote_nodes_list.html` + form/delete/test | Manage remote PACS/modality nodes (AE title, IP, port, capabilities: C-FIND/C-MOVE/C-STORE push). |
| Query (C-FIND) | `qr/query_interface.html`, `query_results.html`, `query_history.html` | Query a remote node by patient/study; view results; retrieve study/series (C-MOVE) per result. |
| Retrieve Jobs | `qr/retrieve_jobs.html` | Track C-MOVE jobs. |
| Send Files (C-STORE push) | `qr/cstore_push_interface.html` | Push selected local series to a remote node; test connection. |

### 1.6 System
| UI page | Template | Notes |
|---|---|---|
| Home | `home.html` | Marketing-style landing: disclaimer, quick actions, 8-step workflow explainer. |
| Log Console | `log_console/console.html` | Staff-only log viewer. |
| Account (allauth) | `account/*.html` | Login, signup, email verification, password reset. |
| Admin | `admin/base_site.html` | Django admin (django-unfold). |

### 1.7 Navbar structure (`cotton/navbar/index.html`)
- **Patient Processing** dropdown: Series Processing Status, Manual Processing, Patients (perm `view_dicomseries`).
- **Segmentation Configuration** dropdown: Automatic Segmentation (Templates, Rule Groups — perm-gated), Rule-Based Segmentation (Pipelines, Jobs), Structure Analysis (RTStructs, Comparisons, RT Structure Ratings).
- **Configuration** dropdown: Statistics, Configuration (perm-gated), DICOM Configuration, Logs (staff).
- API health pill (Healthy/Degraded/Error/Offline), profile menu (User Account, Admin if staff, Log out).
- **No Help link exists anywhere.**

---

## 2. Existing help content (fragmented, no system)

| Location | Type | Problem |
|---|---|---|
| `home.html` | Explanation (workflow 8 steps + liability disclaimer) | Mixed into landing page; only place the pipeline is explained; disclaimer is prominent (good) but not referenced anywhere else. |
| `manual_autosegmentation_help.html` | How-to | **Only** dedicated help page — and it is *orphaned*: not referenced by any template, view, or URL (verified by grep across the repo). Hand-written HTML, not reusable. Its content is worth migrating to the Help Center. |
| `compare_with_reference.html` "How This Concepts" box | Explanation | Embedded in feature page. |
| `xml_template_wizard_additional.html` "About Additional Structures" | Explanation | Embedded; step 4 of wizard. |
| `dicom_server/README.md`, `CONFIG_SETTINGS_GUIDE.md`, `QUERY_RETRIEVE_SETUP.md` | Reference/How-to | Developer-facing docs, not in-app, not user phrased. |
| `rule_based_segmentation/README.md` | Reference | Developer-facing; contains key concept (INTERMEDIATE output action) users need. |
| `docs/CONSOLIDATED_DOCUMENTATION.md` | Mixed | Installation + role/permission matrix + config; stale sections; no Diátaxis discipline. |
| `screenshots/` (28 files) | Images | Not referenced by any template; partially outdated; no naming convention. |

**Conclusion:** help is ad-hoc HTML scattered across feature pages; no single entry
point; no screenshot system; no freshness tracking; docs rot when features evolve
(e.g. rulegroup refactor, RBS replacing legacy pipeline — the RBS README's "what
replaced what" table is the only record).

---

## 3. Confusion points for new end users (audit findings)

Numbered; each is addressed by at least one planned help document.

- **C1. Overlapping concept names.** "Templates" (AI autoseg), "Rule Groups", "RuleSets"
  (matching), "Pipelines" (RBS *and* per-template additional-structure rules), "Jobs".
  A physicist cannot tell which "pipeline" means what. *Fix: Explanation doc
  "Concepts" + Glossary.*
- **C2. Two (three) segmentation engines.** AI autosegmentation (template-driven,
  rule-matched or manual), rule-based segmentation (explicit pipelines), and the
  deprecated legacy generated-contour pipeline (RBS README: legacy entry points raise
  `NotImplementedError`). Users see "Automatic Segmentation" and "Rule-Based
  Segmentation" as siblings with no guidance on which to use. *Fix: Explanation doc
  "Choosing a segmentation approach".*
- **C3. "RuleSets" legacy URLs.** `urls.py` marks ruleset CRUD as legacy (managed
  within Rule Groups now) but the navbar only shows "Rule Groups" — users following
  old docs/links land on legacy pages. *Fix: inventory doc notes deprecation; how-to
  uses current paths only.*
- **C4. DICOM jargon in UI.** AE titles, C-FIND/C-MOVE/C-STORE-PUSH, SOP classes,
  transfer syntaxes — exposed verbatim to clinical users. *Fix: Glossary +
  "in plain language" explanation in DICOM Server how-tos.*
- **C5. Permission-driven navigation.** Different users see different navbars
  (Admin / Senior Staff / Junior Staff per `docs/CONSOLIDATED_DOCUMENTATION.md`).
  Users don't know what they lack or whom to ask. *Fix: inventory doc includes a
  page × role visibility table.*
- **C6. Status signals without legend.** Series processing states, job steps, API
  health pill (Healthy/Degraded/Error/Offline), retrieve job states. *Fix: Reference
  "Statuses & error messages" page.*
- **C7. Contour rating has three surfaces that are never distinguished.**
  (a) a rating form embedded in the DICOM viewer (overall quality + per-structure
  ratings, saved via the viewer API); (b) a standalone **Rate Contour Quality** page
  (`rate-contour/<series_uid>/`, linked from the patient's RT-structures tab, the
  Series Processing Status row actions, and the RT Structure Ratings list — supports
  re-rating a specific RT import via `?rt_import=`); (c) read-only surfaces: per-series
  **View ratings** and the global **RT Structure Ratings** list + CSV. Users
  cannot tell which to use, and the purpose of the exercise (quality audit /
  improvement dataset) is never explained. *Fix: how-to "Rate contour quality"
  with a which-surface-to-use table, plus a dedicated "Use the DICOM viewer" how-to.*
- **C8. Three spatial-overlap entry points.** Guided `compare_with_reference` flow,
  free-form `select_comparison_pairs`, and RTStruct "Quick Actions" — users don't
  know which to start from, and "Reference VOI" vs "Test VOI" is undefined. *Fix:
  how-to with decision guidance + Glossary.*
- **C9. "Configuration" appears 3 times** (DRAW API / System, DICOM Server, plus
  "Segmentation Configuration" for models/rules). *Fix: inventory doc maps each to
  its audience (admin vs physicist).*
- **C10. De-identification is invisible.** Home page explains the 8-step pipeline
  (deidentify → upload → poll → download → verify → reidentify) but no other page
  does; users cannot see YAML/intermediate states. *Fix: Explanation "How the DRAW
  pipeline works" (linked from processing-status page content).*
- **C11. XML import scope unknown.** Which Eclipse XML constructs map to what
  (StructureTemplate vs Clinical Protocol), 10MB limit, structure naming. *Fix:
  how-to "Import an Eclipse XML template".*
- **C12. No help for export/download paths.** Export DICOM Series (from processing
  status), RTStruct download/bulk download (RBS jobs), metrics CSV, ratings CSV —
  all reachable but undocumented. *Fix: how-to docs.*
- **C13. Home page is not a help entry point.** It's a marketing page; quick actions
  duplicate the navbar; the only real help (workflow explainer) is buried. *Fix:
  dedicated Help nav link + Help Center landing page; home keeps disclaimer and links
  to Help.*
- **C14. No screenshots in-app at all**, despite `screenshots/` existing. *Fix:
  screenshot capture convention + `docs/help/img/` served by the help app.*
- **C15. No freshness system.** Docs (if any) rot when features evolve (already
  happened with the RBS refactor). *Fix: frontmatter `updated:`/`status:`, staff
  "Documentation status" page with stale flag, `check_docs` management command in CI.*
- **C16. Medical disclaimer appears once.** The liability/disclaimer block on the
  home page should be surfaced in Help (explanation) and referenced from every
  autosegmentation how-to. *Fix: canonical disclaimer in Explanation "Safety";
  how-tos link to it.*

- **C17. Ruleset form renders `Format: [object Object]`.** The "VR Guidance" panel
  in the Create RuleSet form (step 2) shows the DICOM tag's *Format* line as
  `[object Object]` instead of the format string (e.g. for tag `(0018,1030)
  Protocol Name`, VR `LO`, format is an object the template stringifies). It
  confuses users about the compatible operators. *Fix: serialize the format
  object (e.g. its `type`/description) in the ruleset create/edit template;
  document the exact field in the how-to.* (Observed while capturing
  `rulegroup-create-step2-rules.png`.)

---

## 4. Diátaxis content plan (findings → documents)

Diátaxis quadrants: **Tutorials** (learning-oriented, "take me"), **How-to guides**
(task-oriented, "help me do this" — *primary focus*), **Reference**
(information-oriented, "tell me about"), **Explanation** (understanding-oriented,
"help me understand").

### Tutorials (`docs/help/tutorials/`)
| File | Covers findings |
|---|---|
| `first-autosegmentation.md` — first patient, end-to-end automatic flow | C6, C10, C16 |
| `first-manual-segmentation.md` — same, via Manual Autosegmentation | C6, C7 |

### How-to (`docs/help/how-to/`) — 21 docs
| File | Task (user goal) | Covers |
|---|---|---|
| `monitor-series-processing.md` | Watch/verify automatic processing of incoming CT series | C6, C10 |
| `manual-autosegmentation.md` | Segment a series with a chosen template (replaces the existing help page) | C13 |
| `browse-patients.md` | Find a patient's studies/series/structures (incl. series detail + status badge) | — |
| `use-dicom-viewer.md` | Navigate slices, toggle structures, window/zoom in the DICOM viewer | — |
| `rate-contour-quality.md` | Review contours and record a quality rating (3 entry surfaces explained) | C7, C16 |
| `export-dicom-series.md` | Export a DICOM series / RT structure set | C12 |
| `create-template.md` | Create an autosegmentation template (models + structure mapping) | C1, C11 |
| `edit-template.md` | Modify models, mapping, structure properties of a template | C1 |
| `template-additional-structures.md` | Add additional-structure generation rules to a template | C1, C2 |
| `import-xml-template.md` | Import an Eclipse XML template via the 4-step wizard | C11 |
| `manage-rule-groups.md` | Create/edit rule groups + rulesets so series auto-match templates | C1, C3 |
| `create-rbs-pipeline.md` | Author a rule-based segmentation pipeline | C1, C2 |
| `run-rbs-job.md` | Run a pipeline job (input selection, remote retrieve, image upload, download) | C12 |
| `compare-structures.md` | Compare autosegmented vs reference contours (guided + free-form) | C8 |
| `browse-export-metrics.md` | View/export spatial-overlap metrics (CSV) | C12 |
| `export-ratings.md` | Export RT structure ratings (CSV) | C12 |
| `configure-dicom-server.md` | Configure the DICOM SCP (network, AE titles, storage, services) | C4, C9 |
| `query-remote-pacs.md` | Add a remote node, C-FIND, retrieve (C-MOVE), push (C-STORE) | C4 |
| `statistics-dashboard.md` | Read the statistics dashboard | C6 |
| `system-configuration.md` | Configure DRAW API endpoints/auth | C9 |
| `view-logs.md` | Staff: browse/download logs | C5 |

### Reference (`docs/help/reference/`)
| File | Contents | Covers |
|---|---|---|
| `application-inventory.md` | Page-by-page inventory (user-friendly version of §1) incl. role visibility table | C5, C9 |
| `glossary.md` | VOI, RTStruct, template, rule set, rule group, pipeline, job, AE title, C-FIND/MOVE/STORE, de-identification, DSC… | C1, C4 |
| `statuses-and-errors.md` | Processing states, job states, API health pill, common error messages | C6 |
| `structure-operations.md` | Catalog of RBS/template rule operations (SOURCE/BOOLEAN/SPATIAL/CLEANUP/MARGIN, params, INTERMEDIATE semantics) | C2 |

### Explanation (`docs/help/explanation/`)
| File | Contents | Covers |
|---|---|---|
| `how-the-pipeline-works.md` | 8-step deidentify/upload/poll/download/verify/reidentify pipeline (canonical version of home.html section) | C10 |
| `concepts.md` | Templates vs rule groups vs pipelines vs jobs — which thing does what, when | C1, C3 |
| `choosing-segmentation.md` | AI autosegmentation vs rule-based segmentation — decision guidance | C2 |
| `safety-and-verification.md` | AI error risk, mandatory human verification, liability disclaimer (canonical copy) | C16 |

### Screenshot inventory needed (currently missing)
Existing in `screenshots/` (reusable after rename): `login_screen`, `processing_status`,
`manual_segmentation`, `template_step1..3`, `templates`, `template_selection`,
`ruleset_step1/2`, `rulset_list`, `system_config`, `rating`/`rating_form`/`view_ratings`,
`initial_screen`, `date_pull_start`, `periodic_tasks`, `task_defination`, `token_set`,
`user_groups`, `staff_user`, `admin_page`.
Missing (capture required): patient list/details, viewer + rating form, template
pipeline editor, XML wizard steps, rule groups, RBS pipeline form/detail, RBS job
status, spatial overlap pages (4), metrics table, DICOM server dashboard/config/AE
titles, QR node form/query results/retrieve jobs/C-STORE push, statistics dashboard,
log console, export dialogs.

---

## 5. System design decisions (feed the implementation plan)

1. **Help is an in-app section**, not a separate site: new `help_center` Django app;
   content is Markdown files in `docs/help/{tutorials,how-to,reference,explanation}/`
   with YAML frontmatter (`title`, `section`, `updated`, `status`, `audience`,
   `summary`). Rendered with the `markdown` package (new dependency).
2. **Freshness system:** `updated:` per doc; staff `/help/status/` page flags stale
   (>180 days) or `draft` docs; `check_docs` management command validates frontmatter,
   image links, and internal links (CI gate).
3. **Screenshots:** `docs/help/img/`, served by a secured view (`/help/img/<path>`,
   path-traversal-safe) — keeps content + images in one reviewable tree, no
   `collectstatic` coupling. Naming: `<area>-<page>-<state>.png`.
4. **Navbar:** single always-visible "Help" link (desktop + mobile), no permission
   gate (help must be available before login).
5. **Existing `manual_autosegmentation_help.html` content** is migrated into
   `how-to/manual-autosegmentation.md` (and the old page kept redirecting to it for
   the first release).
6. **Audit findings travel with the docs:** §3–§4 become `reference/application-inventory.md`
   and the content backlog; this file stays in `docs/` as the audit record.
