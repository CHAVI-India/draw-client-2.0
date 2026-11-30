---
title: Monitor automatic DICOM series processing
summary: Watch planning CT series move through the automatic segmentation pipeline and find out what a state means.
updated: '2026-11-30'
status: current
audience: all
------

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
3. Read the state column. States progress through the pipeline, for example
   **Unprocessed → Rule Matched → Deidentified Successfully → Sent to Draw
   Server → RT Structure Received → RT Structure Exported**. Failed states are
   shown in red (e.g. **Rule Not Matched**, **Deidentification Failed**,
   **Failed Transfer to Draw Server**, **Invalid RT Structure Received**,
   **RT Structure Export Failed**). Every state and its meaning is documented
   in [Statuses and error messages](/help/reference/statuses-and-errors/).
4. If a series is in a failed state, open its row for the detail and follow the
   matching entry in [Statuses and error messages](/help/reference/statuses-and-errors/).
   The two most common causes are:
   - No matching rule set: create one in [Manage rule groups](/help/how-to/manage-rule-groups/).
   - API error: check the API health pill in the top-right of every page; if it
     says **API: Error** or **API: Offline**, the DRAW API is unreachable —
     contact your system administrator.
5. When the state is **RT Structure Exported**, the RT structure set has been
   re-identified and placed back with the series. Find it under the patient:
   [Browse patients, studies, and series](/help/how-to/browse-patients/).

Before using any automatically generated contours for treatment planning, verify
them per [Safety & verification](/help/explanation/safety-and-verification/).

## Troubleshooting

**Q: The list looks empty even though I pushed a CT to the server.**
A: Check (1) the DICOM server received it — see the transaction log on the
[DICOM server dashboard](/help/how-to/configure-dicom-server/);
(2) the calling AE title is allowed — see Allowed AE Titles on the same page;
(3) a rule group matches the series metadata — unmatched series stay
**Rule Not Matched** and are not segmented automatically.

**Q: When does the page refresh?**
A: The list updates as the background workers progress; use your browser refresh
if a state seems stuck for more than a few minutes, then check the
[Statistics dashboard](/help/how-to/statistics-dashboard/) for throughput.

## Related

- [Start autosegmentation manually](/help/how-to/manual-autosegmentation/)
- [Statuses and error messages](/help/reference/statuses-and-errors/)
- [How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)
