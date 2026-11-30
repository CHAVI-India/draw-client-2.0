---
title: Browse patients, studies, and series
summary: Find a patient's CT studies, series, processing state, and RT structure sets.
updated: '2026-11-30'
status: current
audience: all
------

*Goal: locate a patient's DICOM data in the system — from the patient list down
to the RT structure sets produced for a series.*

**Prerequisites**

- A user account with the "view DICOM series" permission
- The patient's data has been received by the client (pushed to the DICOM
  server or polled from the shared directory)

![Patient list with search](img/patient-list.png)

## Steps

1. Open **Patient Processing → Patients**.
   The list shows every patient the client knows about, with patient ID, name,
   and the number of studies/series.
2. Find the patient using the search box
   ("Search by name, patient ID, or deidentified ID…") or scroll the list.
   Click the patient row to open **Patient Details**.
   ![Patient details](img/patient-details.png)
3. On the details page, expand the patient's **studies**. Each study shows its
   date and its series.
   ![Series section](img/patient-details-series.png)
4. Each series card shows:
   - **Series Instance UID** and **Frame of Reference UID** (the UIDs to quote
     when contacting the DRAW developers),
   - **Series Description** and **Series Date**,
   - a colored **processing state** badge (green = success states, red =
     failure states, yellow = in-progress/ambiguous, grey = unprocessed).
     See [Statuses and error messages](/help/reference/statuses-and-errors/)
     for what each state means.
5. Open the **RT Structure Sets** for a series to see which RT structure sets
   were received, with their structure tables:
   ![RT structure sets tab](img/patient-rt-structures.png)
   From here you can:
   - **View in DICOM viewer** — inspect the contours on the CT slices
     ([Use the DICOM viewer](/help/how-to/use-dicom-viewer/)),
   - **Rate contours** — record a contour quality rating
     ([Rate contour quality](/help/how-to/rate-contour-quality/)),
   - **View ratings** — see ratings already recorded for this series.

## Troubleshooting

**Q: The patient is not in the list.**
A: Their series has not reached the client yet — check
[Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
or the [DICOM server dashboard](/help/how-to/configure-dicom-server/). If the
data is there but the patient is invisible to you, your account may lack the
view-DICOM-series permission — ask a system administrator.

**Q: A series shows no RT structure sets.**
A: Segmentation has not completed (or failed) for that series. Check its state
badge and [Statuses and error messages](/help/reference/statuses-and-errors/).
You can also start it manually —
[Start autosegmentation manually](/help/how-to/manual-autosegmentation/).

## Related

- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
- [Use the DICOM viewer](/help/how-to/use-dicom-viewer/)
- [Export a DICOM series](/help/how-to/export-dicom-series/)
- [Glossary](/help/reference/glossary/)
