---
title: Compare autosegmented contours with a reference
summary: Upload an expert-contoured reference RT structure and compute spatial overlap metrics against the autosegmented structures.
updated: '2026-11-30'
status: current
audience: physicists
------

*Goal: measure how well an autosegmented RT structure set matches an
expert-contoured reference — Dice, Jaccard, Hausdorff, surface distance, MDC
and more — using the **Compare Autosegmented with Reference RT Structure**
workflow.*

**Prerequisites**

- A series with autosegmented contours (one or more received RT structure
  sets) — [Browse patients, studies, and
  series](/help/how-to/browse-patients/)
- A reference RT structure file (DICOM RTSTRUCT) that was manually contoured
  and references the **same image series**

## Steps

1. From **Segmentation Configuration → RTStructs**, click **Compare with
   Reference** to open the **Compare Autosegmented with Reference RT Structure**
   workflow.
   ![Step 1 — select the series](img/overlap-compare-step1.png)
   The **Workflow Steps** bar shows the four stages:
   1 **Select Series** → 2 **Upload Reference** → 3 **Select VOI Pairs** →
   4 **Compute Metrics**.
2. **Select Series with Autosegmented Contours.** Pick the series with radio
   buttons (search by patient ID, name, or description; the table shows
   modality, date, RT-structure count, and series UID). Click
   **Continue to RT Structure Selection**.
   ![Step 2 — pick the autosegmented structure and upload the reference](img/overlap-compare-step2.png)
3. **Select RT Structure for Comparison.**
   - **1. Select Autosegmented RT Structure:** choose which of the series'
     autosegmented RT structure sets to compare (each card shows its SOP
     Instance UID, status, and **Reidentified file available** when the
     re-identified copy exists).
   - **2. Upload Reference RT Structure:** upload the expert RT structure
     file (DICOM). The **Validation Requirements** box states the rules:
     the file must have **RTSTRUCT** modality and must reference the **same
     image series** (the required Series UID is shown for you).
   - Click **Continue to VOI Selection**.
4. **Select VOI Pairs.** Choose which structures (VOIs) from the
   autosegmented set to compare against which structures in the reference
   (same-named pairs are pre-selected). You can pick several pairs.
5. **Compute Metrics.** Confirm to start the computation. For a single
   comparison this runs synchronously; for many pairs or large structures the
   system runs the metrics in the background (bulk/async) with progress, and
   you can return later.

## Reading the results

- The **Comparison Detail** page shows the **Reference VOI** and **Test VOI**
  cards (ROI name, ROI number, RT structure set, patient ID, referenced
  series UID) plus the **Spatial Overlap Metrics** table:
  ![Comparison detail with metrics](img/overlap-comparison-detail.png)
  ![Metrics table](img/overlap-comparison-metrics.png)
  For MDC-family metrics the page also shows slice-wise distance data and a
  histogram (under-/over-contouring distances across slices).
- The **All Spatial Overlap Metrics** page lists every computed metric
  across all comparisons, filterable by metric type, with a **Download CSV**:
  see [Browse and export spatial overlap metrics](/help/how-to/browse-export-metrics/).

### The metrics

| Metric | Meaning | Good direction |
|---|---|---|
| **Dice Similarity Coefficient (DSC)** | 2·(A∩B)/(A+B); 0–1 overlap similarity | higher |
| **Jaccard Similarity Coefficient (JSC)** | (A∩B)/(A∪B); 0–1 overlap similarity | higher |
| **Hausdorff Distance 95th percentile (HD95)** | 95th-percentile max surface distance, mm | lower |
| **Mean Surface Distance (MSD)** | mean nearest-surface distance, mm | lower |
| **Mean Distance to Conformity (MDC)** | overall mean under/over-contouring distance, mm | lower |
| **Undercontouring MDC** | mean distance of under-contoured region, mm | lower |
| **Overcontouring MDC** | mean distance of over-contoured region, mm | lower |
| **Surface Dice Similarity Coefficient** | DSC on the surface band (τ=3 mm) | higher |
| **Volume Overlap Error (VOE)** | (A∪B−A∩B)/(A∪B) | lower |
| **Added Path Length (APL)** | boundary path added by the difference, mm | lower |
| **Cosine Similarity (CS)** | 0–1 similarity of the voxel vectors | higher |
| **Variation of Information (VI)** | information distance between the two segmentations | lower |

Before treating these as a clinical acceptance test, understand what they
measure — see [Safety & verification](/help/explanation/safety-and-verification/).
A high DSC alone does not guarantee a clinically safe contour.

## Troubleshooting

**Q: The reference file is rejected.**
A: It must be an RTSTRUCT that references the exact image series of the
   selected autosegmented set. Check the required **Series UID** in the
   Validation Requirements box and the reference file's `Referenced Series
   Sequence`.

**Q: No autosegmented RT structure set is selectable.**
A: The series has no received/re-identified RT structure set yet — check the
   processing state
   ([Statuses and error messages](/help/reference/statuses-and-errors/)).

**Q: Metrics take a long time.**
A: Large structures and many VOI pairs run asynchronously; the page reports
   progress. You can navigate away and return to the comparison later.

## Related

- [Browse and export spatial overlap metrics](/help/how-to/browse-export-metrics/)
- [Rate contour quality](/help/how-to/rate-contour-quality/)
- [Safety & verification](/help/explanation/safety-and-verification/)
- [Glossary](/help/reference/glossary/)
