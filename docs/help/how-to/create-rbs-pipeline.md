---
title: Create a rule-based segmentation pipeline
summary: Define an ordered set of ROI operations (margins, Boolean logic, cleanup…) that turn input structures into derived ROIs.
updated: 2026-11-30
status: current
audience: physicists
---

*Goal: build a rule-based segmentation pipeline — a named, reusable sequence
of ROI operations that you can run against any RT structure set, and share
with other users if you mark it public.*

**Prerequisites**

- The **create RBS pipeline** permission
- Ideally, a sample RT structure set whose structure names you want to use
  (optional — you can type structure names instead)

![Pipeline list with New Pipeline button](img/rbs-pipeline-list.png)

## Steps

1. From **Segmentation Configuration → Structure Analysis → Rule-Based
   Segmentation → Pipelines**, click **+ New Pipeline**.
   ![Pipeline editor](img/rbs-pipeline-form.png)
2. **Pipeline details.** Set the **Pipeline Name** and optional
   **Description**. Tick **Public (visible to all authenticated users)** to
   share it; otherwise only you (and admins) can see and run it.
3. **Sample RTStruct (optional).** Search and select an existing RT structure
   set — or upload one — to pre-fill structure names, colors, and types in
   the rules. This is a *reference only*: the names saved with the pipeline
   can be edited later, and every structure field also accepts a typed name
   (useful for structures that exist only in your target RT structure sets).
4. **Pipeline Rules.** Build the ordered rule list with **+ Add Rule**:
   - Pick the **Operation** (see the table below),
   - give the rule's ROI a name,
   - set the operation parameters (e.g. margin distance, Boolean expression),
   - set the **output action**: **Create new ROI** (exported to the result),
     **Replace existing ROI** (overwrites a same-named ROI), or
     **Intermediate** (in-memory only, for later rules).
   Order matters — later rules can reference ROIs created by earlier rules.

   | Operation | What it does |
   |---|---|
   | **Boolean Expression** | Combine ROIs with union / intersection / subtraction / XOR |
   | **Margin** | Grow or shrink a ROI by a distance (e.g. PTV = CTV + 5 mm) |
   | **Intensity Range** | Derive a ROI from voxel intensity values |
   | **Crop to Boundary** | Keep only the part of a ROI inside a boundary ROI |
   | **Cleanup / Refinement** | Remove small components, fill holes, smooth, etc. |
   | **Ring / Shell** | Create a shell between two ROIs |
   | **Overlap** | Operate on overlapping regions |
   | **Expand & Subtract** | Grow then subtract (shell-like shapes) |
   | **Avoid with Margin** | Subtract a margin-expanded avoidance ROI |
   | **Lattice Sphere (SFRT)** / **Lattice Rods (SFRT)** | SFRT lattice seed placements |
   | **Create empty ROI** | Create an empty ROI with a known name |
5. Click **Save Pipeline**. The pipeline appears in the list with its rule
   count and a **Public** badge when shared.

Note: templates can also carry their own additional-structures pipeline,
applied automatically after autosegmentation — see
[Add additional structures to a template](/help/how-to/template-additional-structures/).
Standalone pipelines here are for running manually on any input.

## Troubleshooting

**Q: I can't see a pipeline in the list.**
A: Private pipelines are visible only to their creator (and admins). Ask the
  owner to mark it **Public**.

**Q: A rule's input structure "doesn't exist" when I run the pipeline.**
A: Inputs must exist in the *input* RT structure set you choose at run time —
  the sample RTStruct used while editing is not part of the run. See
  [Run a rule-based segmentation job](/help/how-to/run-rbs-job/).

## Related

- [Run a rule-based segmentation job](/help/how-to/run-rbs-job/)
- [Add additional structures to a template](/help/how-to/template-additional-structures/)
- [Templates vs rule groups vs pipelines](/help/explanation/concepts/)
