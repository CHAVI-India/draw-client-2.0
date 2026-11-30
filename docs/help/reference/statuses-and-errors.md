---
title: Statuses and error messages
summary: Every processing state a series can be in, what it means, and what to do about it.
updated: '2026-11-30'
status: current
audience: all
------

*Reference: the complete set of processing states shown on
[Series Processing Status](/help/how-to/monitor-series-processing/), the
patient details pages, and the
[statistics dashboard](/help/how-to/statistics-dashboard/), plus the typical
cause and fix for each.*

## The states

Series progress through the pipeline in order; a failure in any step leaves
the series in the matching failed state.

| State | Meaning | Typical cause → fix |
|---|---|---|
| **Unprocessed** | Received; not yet matched to a rule group (or matching not yet run). | Waiting for the matcher to run, or no rule group matches → [Manage rule groups](/help/how-to/manage-rule-groups/). |
| **Rule Matched** | A rule group matched; the associated template is queued. | Normal. If it stays here, check the API health pill and the [Log Console](/help/how-to/view-logs/). |
| **Multiple Rules Matched** | More than one rule group matched. | Ambiguous routing — narrow the rules so one group wins, or process manually → [Start autosegmentation manually](/help/how-to/manual-autosegmentation/). |
| **Rule Not Matched** | No rule group matched this series. | No/incorrect rules → add a rule group for this series type → [Manage rule groups](/help/how-to/manage-rule-groups/); or segment manually. |
| **Deidentified Successfully** | De-identification finished; ready to send to the API. | Normal intermediate state. |
| **Deidentification Failed** | De-identification failed. | Check the [Log Console](/help/how-to/view-logs/) for the de-identification error (often an unreadable/corrupt file). |
| **Pending Transfer to Draw Server** | De-identified zip queued for upload. | Normal intermediate state. |
| **Sent to Draw Server** | Uploaded; awaiting segmentation results. | Normal. If it stalls, the API is slow/unreachable — check the health pill. |
| **Failed Transfer to Draw Server** | Upload failed. | Network/API problem — check the [System configuration](/help/how-to/system-configuration/) and API health; the series can be retried. |
| **RT Structure Received** | The RT structure set came back from the API. | Normal. |
| **Invalid RT Structure Received** | The returned RT structure failed validation. | Model produced an unusable set — re-run with a different template ([Manual autosegmentation](/help/how-to/manual-autosegmentation/)) and report the case to the DRAW team (quote the Series UID). |
| **RT Structure Exported** | Re-identified and written back with the series. | **Done** — find it under the patient → [Browse patients, studies, and series](/help/how-to/browse-patients/). |
| **RT Structure Export Failed** | Re-identification/export failed. | Check the [Log Console](/help/how-to/view-logs/); often a file-system or re-identification issue. |

Colors on the UI: green = success states, red = failure states,
yellow/amber = in-progress or ambiguous, grey = unprocessed.

## Reading a failed series

1. Open the series row on **Series Processing Status** and note the state.
2. Open the patient → series detail to copy the **Series Instance UID** and
   **Frame of Reference UID** (needed for support).
3. Match the state to the table above.
4. For transfer/API failures, check the **API health pill** (top-right of
   every page) and the [Log Console](/help/how-to/view-logs/) filtered to
   **Error**.
5. Re-drive the series: fix the cause, then run
   [Manual autosegmentation](/help/how-to/manual-autosegmentation/) on it if
   it didn't auto-retry.

## Related

- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
- [How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)
- [Glossary](/help/reference/glossary/)
