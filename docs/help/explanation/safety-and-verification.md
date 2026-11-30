---
title: Safety & verification
summary: The medical disclaimer for AI autosegmentation, and what "verify before use" means in practice.
updated: '2026-11-30'
status: current
audience: all
------

*This is the canonical safety page. Every workflow in this help center that
produces or consumes AI-generated contours points back to it.*

## The disclaimer

> **AI based automatic segmentation can make mistakes.** All contours
> generated using the DRAW autosegmentation system should be checked
> carefully by experienced personnel before approval. The final approval and
> responsibility rests with the treating oncologist. The DRAW system or its
> developers assume no liability from the use of the system and any errors
> arising out of the use of autosegmentation generated contours.

In plain terms:

- Autosegmentation is a **decision-support tool**, not a replacement for the
  treating team's judgment.
- **Every** autosegmented contour set must be reviewed by experienced
  personnel **before** it is used in treatment planning.
- **Final approval and responsibility** for any contour — including one the
  system produced — rests with the **treating oncologist**.
- The DRAW system and its developers **assume no liability** for errors
  arising from the use of autosegmented contours.

## What "verify" means in practice

A verification pass is a real review, not a click. In the
[DICOM viewer](/help/how-to/use-dicom-viewer/):

1. **Look at the anatomy.** Step through the slices and confirm each
   structure is on the right anatomy, the right side, and complete (no
   missing slices, no stray blobs).
2. **Check the clinically important ones** first (organs that will be
   constrained; the target).
3. **Fix what's wrong.** Adjust contours as needed.
4. **Record it.** Capture the review as a
   [contour quality rating](/help/how-to/rate-contour-quality/) — the
   *modification type* you choose (**No / Minor / Major Modification**,
   **Not Segmented**) is the durable record of how much the system needed.
   This record feeds the quality dataset and [metric
   comparisons](/help/how-to/compare-structures/).

A **Major Modification** (complete redraw, wrong side, a > 1 cm axial-plane
correction, or anything that would have caused significant under/overdose) is
a signal worth acting on — note it in the rating's comments.

## When to re-run

- A series ends in a **failed state** (see
  [Statuses and error messages](/help/reference/statuses-and-errors/)) —
  fix the cause and
  [re-run](/help/how-to/manual-autosegmentation/).
- A rule/`[Multiple] Rules Matched` routed the series to the **wrong
  template** — correct the
  [rule groups](/help/how-to/manage-rule-groups/) and re-run.
- The model/template was updated and you want the new result.

## The quality feedback loop

Verification isn't just a safety step — it's how the system improves:

- **Ratings** (per-structure modification levels) →
  [export](/help/how-to/export-ratings/) for the improvement dataset.
- **Overlap metrics** vs. expert references →
  [browse/export](/help/how-to/browse-export-metrics/) to track model
  performance over time.
- **Failed states** and log evidence → feed the
  [support workflow](/help/how-to/view-logs/).

## Related

- [Use the DICOM viewer](/help/how-to/use-dicom-viewer/)
- [Rate contour quality](/help/how-to/rate-contour-quality/)
- [Compare autosegmented contours with a reference](/help/how-to/compare-structures/)
- [Statuses and error messages](/help/reference/statuses-and-errors/)
