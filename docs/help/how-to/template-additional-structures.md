---
title: Add additional structures to a template
summary: Build an additional-structures pipeline (margins, Boolean combinations, cleanups) on top of a template's autosegmented structures.
updated: '2026-11-30'
status: current
audience: physicists
------

*Goal: extend an autosegmentation template with derived ROIs — for example
margins (PTV = GTV + 5 mm), Boolean combinations (Kidneys = Kidney_L or
Kidney_R), or cleanup passes — so they are generated automatically alongside
the template's native structures.*

**Prerequisites**

- The template you are extending exists
  ([Create an autosegmentation template](/help/how-to/create-template/))
- The **create/edit pipeline** permission

![Additional Structures pipeline editor](img/template-pipeline-editor.png)

## The editor at a glance

The page header tells you which template you are editing. The **Pipeline
Rules** list is ordered: every rule's output is available as input to later
rules. The note above the list states the contract:

> Every "Create new" rule below becomes an additional ROI. Use
> "Intermediate" for working ROIs and "Empty" for an empty ROI.

Each rule row shows: a drag handle (reorder), the rule's ROI name, a badge for
its operation, a badge for its **output action** ("Create"), and a summary
line (for example "Empty ROI" or "Kidney_L or Kidney_R"). Per-row buttons:
move up/down, edit (pencil), delete (trash). At the bottom, **Save Pipeline**
persists everything.

## Steps

1. On the template's detail page, click **+ Add additional structures**.
   (This opens the page shown above; you can also reach it from the
   **Additional Structures** section of the same page.)
2. Click **+ Add Rule** and pick an **Operation** from the dropdown:

   | Operation | What it does |
   |---|---|
   | **Boolean Expression** | Combine ROIs with union / intersection / subtraction / XOR (for example `Kidney_L or Kidney_R`) |
   | **Margin** | Grow or shrink a ROI by a distance (for example PTV = CTV + 5 mm) |
   | **Intensity Range** | Derive a ROI from voxel intensity values within a boundary |
   | **Crop to Boundary** | Keep only the part of a ROI inside a boundary ROI |
   | **Cleanup / Refinement** | Remove small components, fill holes, smooth, keep largest component, etc. |
   | **Ring / Shell** | Create a shell between two ROIs |
   | **Overlap** | Detect / operate on overlapping regions |
   | **Expand & Subtract** | Grow then subtract for shell-like shapes |
   | **Avoid with Margin** | Subtract a margin-expanded avoidance ROI |
   | **Lattice Sphere (SFRT)** / **Lattice Rods (SFRT)** | Generate SFRT lattice seed placements |
   | **Create empty ROI** | Create an empty ROI with a known name (for downstream steps) |

3. Fill in the rule's inputs:
   - **ROI name** — the clinical name of the ROI this rule produces
     (≤ 16 characters, TG263 style — see [Glossary](/help/reference/glossary/)).
   - **Operation parameters** — e.g. the Boolean expression text, margin
     distance, or intensity window, depending on the operation.
   - **Output action** — **Create new ROI** (default; appears in the exported
     RT structure set), **Replace existing ROI** (overwrites a same-named
     ROI), or **Intermediate** (in-memory only, used by later rules but not
     exported).
4. Reorder rules with the arrows or the drag handle when a later rule must
   run before another (order matters).
5. Click **Save Pipeline**. Back on the template detail page, the
   **Additional Structures** section now lists the ROIs the pipeline
   produces.

The pipeline runs every time this template is used (automatic or manual
processing), after the model's structures are generated.

Before using any automatically generated contours — including margin and
Boolean-derived PTVs — for treatment planning, verify them per
[Safety & verification](/help/explanation/safety-and-verification/).

## Troubleshooting

**Q: After saving, the Additional Structures section is empty.**
A: Rules whose output action is **Intermediate** do not appear as final ROIs —
they exist only inside the pipeline. At least one rule must use
**Create new ROI** (or **Replace existing ROI**) to show up.

**Q: A rule references a ROI that doesn't exist.**
A: Inputs are the template's autosegmented structures plus outputs of earlier
rules. Check the spelling of the ROI name and the rule order (the referenced
ROI's rule must come first, or it must be a native template structure).

**Q: The pipeline fails for one patient but not another.**
A: Usually an input ROI was empty for that patient (e.g. the model did not
segment the organ). Check the series' processing state and the job details
  ([Run a rule-based segmentation job](/help/how-to/run-rbs-job/)), then decide
  whether to add a guard rule or treat that case manually.

## Related

- [Create a rule-based segmentation pipeline](/help/how-to/create-rbs-pipeline/)
- [Run a rule-based segmentation job](/help/how-to/run-rbs-job/)
- [Templates vs rule groups vs pipelines](/help/explanation/concepts/)
- [Safety & verification](/help/explanation/safety-and-verification/)
