---
title: Use the DICOM viewer
summary: Navigate CT slices, show and hide structure overlays, and window the images in the built-in viewer.
updated: '2026-11-30'
status: current
audience: all
------

*Goal: inspect an RT structure set on top of the CT slices in DRAW's built-in
DICOM viewer.*

**Prerequisites**

- The series has an RT structure set
  ([Browse patients, studies, and series](/help/how-to/browse-patients/))

![DICOM Viewer with slice and structure panel](img/viewer-slices.png)

## Steps

1. From the patient's **RT Structure Sets** list, click **View in DICOM viewer**
   for the RT structure set you want to inspect.
   The viewer opens with a slice of the CT (axial by default) and the header
   showing the patient, study date, and instance count.
2. Use the toolbar above the slice:
   - **Pan** — drag to move the slice window.
   - **Zoom** — magnify the image.
   - **Window/Level** — adjust brightness/contrast for the current slice.
   - **Slice Nav** — move to previous/next slices or jump to a slice.
   - **Mode** — the current tool mode (for example **None**).
3. On the right, the **RT Structures & Quality Rating** panel lists every
   structure in the set with its color swatch:
   ![Structure panel with one structure selected](img/viewer-structures.png)
   - **Select All / Deselect All** — show or hide every contour at once.
   - Check or uncheck a structure's box to show or hide its contour on the
     image. The checked structure's outline is overlaid on the slice.
4. Expand a structure's entry (chevron on the right of its row) to see its
   per-structure rating controls — see
   [Rate contour quality](/help/how-to/rate-contour-quality/).
5. When finished, use **Back to RT Structure List** (top-right) to return to
   the series.

The viewer loads slices progressively; for large series (hundreds of
instances) the first slice may take a short while to appear.

## Troubleshooting

**Q: "No ROI structures found".**
A: The series has no RT structure set yet (segmentation not completed, or the
set failed validation). Check the series' processing state —
[Statuses and error messages](/help/reference/statuses-and-errors/).

**Q: The slice stays black / loading is slow.**
A: The viewer downloads and decodes CT files on the fly; a large series (for
example 250+ instances) can take a minute on the first open. Watch for the
progress indicator, and make sure the browser tab is not throttled (keep it
focused). If nothing appears after several minutes, refresh the page.

**Q: The overlay does not match the anatomy I expect.**
A: Confirm you are looking at the correct frame of reference — structures are
registered to the series' **Frame of Reference UID** (shown on the patient
details page). If contours truly look wrong, record it with a rating:
[Rate contour quality](/help/how-to/rate-contour-quality/).

## Related

- [Rate contour quality](/help/how-to/rate-contour-quality/)
- [Browse patients, studies, and series](/help/how-to/browse-patients/)
- [Glossary](/help/reference/glossary/)
