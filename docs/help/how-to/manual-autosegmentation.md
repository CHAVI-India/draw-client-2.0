---
title: Start autosegmentation manually
summary: Bypass automatic rule matching and process a DICOM series with a template you choose.
updated: '2026-11-30'
status: current
audience: all
------

*Goal: run autosegmentation on one or more series using a specific template you
pick, instead of relying on automatic rule matching.*

**Prerequisites**

- At least one autosegmentation template exists
  ([Create a template](/help/how-to/create-template/))
- The series you want to process are present in
  **Patient Processing → Series Processing Status**

Manual autosegmentation lets you bypass the automatic template matching system
and choose which autosegmentation template is used for each series. This gives
you complete control over the processing workflow.

![Manual Autosegmentation modal](img/processing-manual-autoseg-modal.png)

## Steps

1. Navigate to **Patient Processing → Series Processing Status**.
2. Select the series you want to process using the checkboxes.
   - Use **Select All** to choose all visible series.
   - Only series that have not been processed yet can be selected.
   - Use the patient search box and filters to narrow the list first.
3. Click the **Manual Autosegmentation** button in the action bar that appears
   above the list. The button only appears when one or more series are selected.
   A dialog opens showing your selected series.
4. For each series, select an appropriate autosegmentation template from the
   **Select Template** dropdown.
   - Each series must have exactly one template selected.
   - Templates show their name and description.
   - Different series can use different templates.
   - The system validates your selections before processing starts.
5. Confirm to start processing. Each selected series is de-identified, sent to
   the DRAW API, and the RT structure set is returned and re-identified — the
   same 8-step pipeline as automatic processing
   ([How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)).

> **Important:** Make sure to select the appropriate template for the imaging
> modality and anatomical region of each series.

Track progress on **Patient Processing → Manual Processing Status**, then
continue with [Browse patients, studies, and series](/help/how-to/browse-patients/)
to find the result.

Before using any automatically generated contours for treatment planning, verify
them per [Safety & verification](/help/explanation/safety-and-verification/).

## Troubleshooting

**Q: The dropdown shows no templates.**
A: No autosegmentation templates have been created yet (or your account cannot
see them). Ask a senior staff member to create one —
[Create an autosegmentation template](/help/how-to/create-template/).

**Q: A series' checkbox is greyed out.**
A: That series has already been processed (it already has an RT structure set).
Manual autosegmentation only applies to unprocessed series.

**Q: The processing appears to hang after confirming.**
A: Check the API health pill in the top-right corner. If it reads
**API: Error** or **API: Offline**, the DRAW API is unreachable. Also check
**Manual Processing Status** for per-series progress.

## Related

- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
- [Create an autosegmentation template](/help/how-to/create-template/)
- [Use the DICOM viewer](/help/how-to/use-dicom-viewer/)
- [Statuses and error messages](/help/reference/statuses-and-errors/)
