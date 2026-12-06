---
title: Application inventory
summary: Every area of the DRAW client, what it does, and which roles can see it.
updated: '2026-12-06'
status: current
audience: all
------

*Reference: a map of the whole application — the menu structure, what each
page is for, and the permissions that control visibility.*

## Menus and permissions

Visibility is permission-based; your administrator assigns permissions to
groups/roles. The **API health pill** (top-right) is visible to everyone and
shows the connection to the DRAW API: **Healthy**, **Degraded**, **Error**,
or **Offline**.

| Menu | Items | Who sees it |
|---|---|---|
| **Patient Processing** | Series Processing Status, Manual Processing, Patients | Users with *view DICOM series* (clinical roles) |
| **Segmentation Configuration** | Templates, Rule Groups, Pipelines, Jobs, RTStructs, Comparisons, RT Structure Ratings | Logged-in users; *Templates* needs *view autosegmentation template*, *Rule Groups* needs *view rule set* (physics/admin roles) |
| **Configuration** | Statistics, Configuration (System), DICOM Configuration, System Check, Logs | Statistics/DICOM/System Check: logged-in users (System Configuration needs *view system configuration*); *Logs* is **staff-only** |
| **Help** | the in-app help center | everyone, including before login |
| **Account** menu | User Account, Admin, Log out | *Admin* is staff-only; anonymous users see **Log in** / **Sign up** |

## What each area does

### Patient Processing (`dicom_handler`)
The day-to-day clinical workflow.

- **Series Processing Status** — the main operational page: every DICOM
  series with its processing state; search by patient; multi-select actions
  (**Manual Autosegmentation**, **Export DICOM Series**).
  → [Monitor automatic DICOM series
  processing](/help/how-to/monitor-series-processing/),
  [Export a DICOM series](/help/how-to/export-dicom-series/)
- **Manual Processing** — progress of manually started segmentation jobs.
- **Patients** — browse patients → studies → series → RT structure sets;
  open the DICOM viewer; record and view ratings.
  → [Browse patients, studies, and
  series](/help/how-to/browse-patients/)

### Automatic segmentation configuration (`dicom_handler`)
- **Templates** — autosegmentation templates: the models used and the
  clinical structure names/colors/types they produce.
  → [Create](/help/how-to/create-template/),
  [Edit](/help/how-to/edit-template/),
  [Import XML](/help/how-to/import-xml-template/),
  [Additional structures](/help/how-to/template-additional-structures/)
- **Rule Groups** — which series are segmented automatically, with which
  template. → [Manage rule groups](/help/how-to/manage-rule-groups/)

### Rule-based segmentation (`rule_based_segmentation`)
- **Pipelines** — named, ordered ROI operations (margins, Boolean, cleanup…)
  → [Create a pipeline](/help/how-to/create-rbs-pipeline/)
- **Jobs** — run a pipeline against an RT structure set; step status;
  download results. → [Run a job](/help/how-to/run-rbs-job/)

### Structure analysis (`spatial_overlap`)
- **RTStructs** — local and autosegmented RT structure sets; upload
  references; start the guided comparison workflow.
  → [Compare autosegmented contours with a reference](/help/how-to/compare-structures/)
- **Comparisons** — pairwise VOI comparisons; recompute; delete.
- **RT Structure Ratings** — the ratings dataset + CSV export.
  → [Export RT structure ratings](/help/how-to/export-ratings/)
- (All-metrics table reachable from Comparisons →)
  [Browse and export spatial overlap metrics](/help/how-to/browse-export-metrics/)

### DICOM server (`dicom_server`)
- **DICOM Configuration** (dashboard) — the standalone SCP service's storage
  and transaction health, configured remote nodes, and quick actions.
  → [Configure the DICOM server](/help/how-to/configure-dicom-server/)
- **Remote DICOM Nodes** — remote PACS/modality connections (AE titles,
  capabilities, test connection).
- **Query / Retrieve / Send** — C-FIND, C-MOVE/C-GET, C-STORE.
  → [Query a remote PACS](/help/how-to/query-remote-pacs/)

### System
- **Statistics** — pipeline throughput and failure rates.
  → [Statistics dashboard](/help/how-to/statistics-dashboard/)
- **Configuration** — API connection, tokens, DICOM datastore folder,
  processing filters. → [System configuration](/help/how-to/system-configuration/)
- **System Check** — one-page health check of tasks (beat schedule, last
  runs of the export/import chains), services (worker, beat, DICOM SCP,
  broker, database, DRAW API) and configuration.
  → [Run the system check](/help/how-to/system-check/)
- **Logs** — live log console (staff). → [View the Log
  Console](/help/how-to/view-logs/)
- **Home** — landing page with quick actions and the pipeline overview.
  → [How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)
- **Admin** — the Django administration interface (staff).

## Related

- [Glossary](/help/reference/glossary/)
- [Statuses and error messages](/help/reference/statuses-and-errors/)
- [DICOM tags, operators, and rule matching](/help/reference/dicom-tags-rules/)
- [Safety & verification](/help/explanation/safety-and-verification/)
