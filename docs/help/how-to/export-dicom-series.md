---
title: Export a DICOM series
summary: Download a patient's CT series together with its RT structure set as a DICOM zip.
updated: '2026-11-30'
status: current
audience: all
------

*Goal: get a DICOM file (zip) of a processed series — the CT images plus the
received RT structure set, with patient identifiers restored — so you can move
it to your planning system or archive.*

**Prerequisites**

- The series has reached a successful end state (RT structure received and
  exported) — see [Statuses and error messages](/help/reference/statuses-and-errors/)
- A user account with the "view DICOM series" permission

## Steps

1. Open **Patient Processing → Series Processing Status**.
   ![Series Processing Status with the export action](img/processing-series-status.png)
2. Select one or more series using the checkboxes. Only series with a
   completed RT structure set can be exported; other series are not eligible.
3. Click **Export DICOM Series** in the action bar above the list.
   ![Export details dialog](img/processing-export-dialog.png)
4. Review the export details dialog — it lists exactly what will be included
   for each selected series (CT instances and the re-identified RT structure
   set).
5. Confirm. The system bundles the series and downloads a DICOM zip file to
   your machine.
6. Unzip and verify: the patient name/ID should be present (identifiers are
   restored before export), and the RT structure set should open in your
   planning system against the same series.

## Troubleshooting

**Q: The Export button is disabled / no series are selectable.**
A: The selected series has not finished processing. Check its state
  ([Statuses and error messages](/help/reference/statuses-and-errors/)) —
  export is only offered once the RT structure has been received and exported.

**Q: The exported RT structure doesn't match the CT in my planning system.**
A: Compare the **Series Instance UID** and **Frame of Reference UID** shown on
  the [patient details page](/help/how-to/browse-patients/) with the files you
  imported. A mismatch means the wrong series was imported.

**Q: The download is slow or fails.**
A: Large series (many CT instances) take longer to bundle. Retry; if it fails
  repeatedly, check the API health pill and contact your administrator.

## Related

- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
- [Browse patients, studies, and series](/help/how-to/browse-patients/)
- [Download rule-based segmentation results](/help/how-to/run-rbs-job/)
