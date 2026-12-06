---
title: Query a remote PACS
summary: Search a remote PACS (C-FIND), pull studies to DRAW (C-MOVE/C-GET), and push series out (C-STORE).
updated: '2026-12-06'
status: current
audience: admin-staff
------

*Goal: move data with remote PACS — find studies on them, retrieve them into
DRAW so they flow through the pipeline, and send series out to other nodes.*

**Prerequisites**

- At least one configured remote DICOM node
  ([Configure the DICOM server](/help/how-to/configure-dicom-server/#controlling-who-can-push-ae-titles))
- The **Configuration → DICOM Configuration** menu

## Query (C-FIND)

1. On the **DICOM Server Dashboard**, use the **Query Remote Nodes** quick
   action (or **Configuration → DICOM Configuration → Query**) to open the
   **DICOM Query (C-FIND)** page:
   ![C-FIND query form](img/qr-query.png)
2. Pick the **Remote DICOM Node** and the **Query Level**
   (typically **Study Level**).
3. Fill in the search fields — **Patient ID / Patient Name**
   (`*` matches partial strings), **Study Date From/To**, **Study
   Description**, **Accession Number**, **Modality** (the **Common
   Modalities** chips fill this in). Leave fields empty to match anything.
4. Click **Search**. The **Query Results** page opens, listing the matching
   studies/series on the remote node, each with actions to retrieve them
   (C-MOVE/C-GET) into DRAW. **Query History** shows past queries; **Manage
   Nodes** returns to the node list.

> **Query Tips** (shown on the page): use `*` as a wildcard; leave fields
> empty to match all; patient/study queries are most common; series queries
> require a Study UID; date ranges narrow results.

## Query results: filter, then retrieve

The results page (one per query) shows a **Query Details** card (level, node,
initiated time, status) above the result cards.

![Query results with search/filter and bulk selection](img/qr-query-results.png)

**Search & filter (scoped to this query's results).** A filter bar above the
results lets you narrow a large result set without re-running the C-FIND:

- **Search** — free text across patient name/ID, study or series description,
  and modality.
- **Modality** — dropdown (defaults to *All*).
- **From date / To date** — study-date range.
- **Filter** applies; a **×** button appears to clear the active filters.

**Bulk selection & retrieve.** When the node supports C-MOVE or C-GET, each
result card has a checkbox and a sticky **bulk bar** appears above the list:

- Tick results (or **Select all on this page**) — the bar shows **N selected**.
- **Retrieve selected (Series)** or **Retrieve selected (Study)** queues one
  retrieve job per selection at that level. The page reports how many jobs
  were queued (and how many were skipped because they'd already been
  retrieved) and then auto-updates until they finish.
- Already-retrieved results show a green **Retrieved** badge and their
  checkbox is disabled, so you can't re-retrieve them by accident.

A single result can also be retrieved on its own with the **Retrieve Series**
/ **Retrieve Study** buttons on its card. Each retrieve shows a progress box
(completed/total instances, with a link to Retrieve Jobs) that updates in
place — you can close the page and pick up where you left off in **Retrieve
Jobs**.

**States to know.**

- **Running** — a blue banner with a spinner: the C-FIND is queued/running on
  the DICOM service; the page reloads itself when it completes.
- **Failed** — a red **Query failed** banner with the error message. Typical
  causes: the node's C-FIND is disabled, the node is unreachable, or the
  association was aborted (see Troubleshooting below and the *failed* query
  state in [Statuses and error
  messages](/help/reference/statuses-and-errors/)).

## Retrieve (C-MOVE / C-GET)

1. From the query results, start a retrieve for the studies you want — either
   a single **Retrieve Series/Study** button, or a **bulk retrieve** of several
   selected results (above). A retrieve job is created and runs in the
   background — the remote node sends the DICOM objects to DRAW's DICOM
   service, which stores and processes them like any received series.
2. Monitor progress on the **Retrieve Jobs** page
   (**Configuration → DICOM Configuration → Retrieve Jobs**):
   ![Retrieve Jobs](img/qr-retrieve-jobs.png)
   - Filter with **All / In Progress / Completed / Failed**.
   - **New Query** starts another C-FIND.
   - Retrieved series then appear in
     [Series Processing Status](/help/how-to/monitor-series-processing/) and
     follow the normal pipeline
     ([How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)).

## Send (C-STORE)

1. From a remote node card (or the dashboard's **Send Files (C-STORE)**
   action), open the send page:
   ![Send Files (C-STORE)](img/qr-cstore-push.png)
2. The **Destination Node Information** shows the target AE title, host, and
   status.
3. **Filter Series** by **Patient ID** and/or **Study UID** and click
   **Apply Filters**. Only *completed or exported* series are sendable.
4. Select series (**Select All** / **Deselect All** / checkboxes) and click
   **Send Selected Series**. The transfer runs in the background; the node's
   last-connection time and the transaction log update when it completes.

## Troubleshooting

**Q: The query returns nothing.**
A: Check the node's **Query/Retrieve Model** (e.g. *Study Root Query/Retrieve*),
  that **C-FIND** is enabled on the node, and that your search criteria
  actually exist on that PACS. Run **Test Connection** first to confirm the
  node is reachable.

**Q: A query shows **Failed** with an association/abort error.**
A: The remote node dropped the association mid-query (a C-FIND can abort if
  the peer times out or rejects the presentation context). Confirm the node
  is reachable (**Test Connection**), that **C-FIND** is enabled on it, and
  that your search level/criteria are supported. Re-run the query; if it
  aborts consistently, check the remote node's logs and the [Log
  Console](/help/how-to/view-logs/) filtered to **DICOM**.

**Q: A retrieve job is stuck in **In Progress**.**
A: Retrieve speed depends on the remote node and the series size (a CT can be
  hundreds of instances). If it hangs for a long time, check both nodes'
  connectivity (Test Connection) and the [Log
  Console](/help/how-to/view-logs/).

**Q: **No Series Available** on the send page.**
A: Only series in a *completed or exported* state can be pushed. Wait for
  processing to finish
  ([Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/))
  or adjust the filters.

## Related

- [Configure the DICOM server](/help/how-to/configure-dicom-server/)
- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
- [View the Log Console](/help/how-to/view-logs/)
- [Glossary](/help/reference/glossary/)
