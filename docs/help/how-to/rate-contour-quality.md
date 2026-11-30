---
title: Rate contour quality
summary: Record how good an autosegmented structure set is — overall and per structure — using the three rating entry points.
updated: 2026-11-30
status: current
audience: all
---

*Goal: record a structured quality rating for an autosegmented RT structure
set. Ratings build the audit/improvement dataset the DRAW team uses to measure
segmentation quality and improve models.*

**Prerequisites**

- A series with an RT structure set
  ([Browse patients, studies, and series](/help/how-to/browse-patients/))
- You have actually reviewed the contours (see
  [Use the DICOM viewer](/help/how-to/use-dicom-viewer/)) — ratings record your
  review, they don't replace it.

## Which page do I use?

There are three places ratings appear. Use the one that fits your workflow:

| Surface | Where | When to use |
|---|---|---|
| **(a) In the DICOM viewer** | Open a series in the viewer, select structures | While you are reviewing slices — rate overall and per structure in one place, then **Save All Ratings** |
| **(b) Standalone Rate Contour Quality page** | **Patient Processing → Series Processing Status** row action, the patient's **RT Structure Sets** tab (**Rate contours**), or the **RT Structure Ratings** list | When you want to rate without the viewer, or re-rate a specific imported structure set |
| **(c) Read-only views** | Per-series **View ratings**; global **RT Structure Ratings** list | To see what has already been rated and to export the data (CSV) |

## Steps (surface a — the recommended workflow)

1. Open the series in the
   [DICOM viewer](/help/how-to/use-dicom-viewer/).
2. Check the boxes of the structures you reviewed. The
   **Overall Structure Set Quality** form appears above the viewer:
   ![Overall quality form in the viewer](img/viewer-rating-overall-form.png)
3. Fill in the overall form:
   - **Assessor Name** — your name (required),
   - **Time Required (min)** — minutes you spent modifying the contours
     (required; do not include time spent creating structures that the
     template was not supposed to autosegment),
   - **Date Contour Reviewed** (required),
   - **Overall Quality (0–10)** — 10 = excellent, 0 = worst possible.
4. Expand each reviewed structure (chevron in its row) and record its
   per-structure rating:
   ![Per-structure rating expanded for one structure](img/viewer-rating-per-structure.png)
   - **Contour Modification** — one of **No Modification**,
     **Minor Modification**, **Major Modification**, or **Not Segmented**.
     *Major* includes complete redraws, wrong-side errors, significant
     underdose/overdose risk, or any axial-plane correction exceeding
     1 cm — document your reasoning in the comments.
   - **Modification Type (if applicable)** — checkboxes such as "Contour did
     not cover the entire structure properly hence edited", "Contour was drawn
     on the incorrect side…", "Contour was empty hence was drawn again", etc.
   - **Comments** — free text.
5. Click **Save All Ratings**. A success message confirms the save; the series
   is now marked as rated.

## Steps (surface b — standalone page)

1. From **Series Processing Status**, the patient's **RT Structure Sets** tab,
   or the **RT Structure Ratings** list, click **Rate contours** for the
   series.
   ![Standalone rating form](img/ratings-standalone-form.png)
2. Complete the same fields as above (overall form, then per-structure
   entries) and save. If the series was rated before, the form is pre-filled
   with the existing values so you can correct them.

## Reading ratings (surface c)

- **View ratings** (per series) shows the recorded assessor, date, overall
  quality, modification level, time, and per-structure details:
  ![Series ratings](img/ratings-series-detail.jpeg)
- **Segmentation Configuration → Structure Analysis → RT Structure Ratings**
  lists every rating in the system and can be exported to CSV —
  see [Export RT structure ratings](/help/how-to/export-ratings/).

Before using any automatically generated contours for treatment planning, verify
them per [Safety & verification](/help/explanation/safety-and-verification/).

## Troubleshooting

**Q: "This structure set has already been rated".**
A: A rating exists for this imported structure set. Open the existing rating
  (View ratings) and re-rate to correct it — re-rating updates the record
  rather than creating a duplicate.

**Q: The overall form doesn't appear in the viewer.**
A: It appears only while at least one structure is checked in the
  **RT Structures & Quality Rating** panel.

**Q: Which modification level should I pick?**
A: **No Modification** — usable as-is. **Minor Modification** — small
  adjustments, no clinical risk if unmodified. **Major Modification** — any
  of the major cases listed in step 4. **Not Segmented** — the structure was
  blank; you drew it from scratch.

## Related

- [Use the DICOM viewer](/help/how-to/use-dicom-viewer/)
- [Export RT structure ratings](/help/how-to/export-ratings/)
- [Safety & verification](/help/explanation/safety-and-verification/)
