---
title: Import a template from Eclipse XML
summary: Import structure names, types, and colors from a Varian Eclipse structure template into an autosegmentation template.
updated: '2026-11-30'
status: current
audience: physicists
------

*Goal: populate an autosegmentation template's structure properties (ROI
labels, types, colors) from a Varian Eclipse XML structure template or
clinical protocol, instead of entering them by hand.*

**Prerequisites**

- An existing autosegmentation template
  ([Create an autosegmentation template](/help/how-to/create-template/))
- The XML file from Eclipse (Structure Template or Clinical Protocol),
  ≤ 10 MB
- The **create autosegmentation template** permission

![Wizard step 1 — upload the XML](img/wizard-step1-upload.png)

## Steps

1. On the template's detail page, click **Import XML Template**.
   The import wizard opens with a three-step progress bar
   (1 Upload XML → 2 Map Structures → 3 Review & Save) and shows which
   template you are importing into.
2. **Step 1 — Upload XML.** Choose the XML file
   (**Choose File** / drag-and-drop). Only **Varian Eclipse XML files** are
   supported:
   - Structure Templates (`StructureTemplate`)
   - Clinical Protocols (`Protocol`)
   The XML must contain structure definitions with names, types, and colors.
   Click **Next: Map Structures**.
   ![Wizard step 2 — mapping table](img/wizard-step2-map.png)
3. **Step 2 — Map Structures.** The page shows the **XML Template
   Information** (template ID, diagnosis, treatment site, description) and a
   mapping table with one row per **autosegmentation structure** in your
   template:
   - In the **Map to XML Structure** dropdown, pick the XML structure that
     matches that autosegmentation structure. **Auto-suggested matches are
     highlighted in green.**
   - The **ROI Label**, **Type**, and **Color** columns fill in
     automatically from the selected XML structure — adjust them if your site
     convention differs.
   - Leave a dropdown empty to *not* import properties for that structure.
   The footer shows **Total structures** and how many were **Auto-matched**.
   Click **Next: Review Mappings**.
   ![Wizard step 3 — review](img/wizard-step3-review.png)
4. **Step 3 — Review & Save.** Review the confirmed mappings (the green
   **Ready to Import** banner states how many structure properties will be
   imported) and the note that existing properties of mapped structures are
   **updated** with the new XML values.
   Click **Next: Additional Structures** to finish — the wizard continues to
   the template's [additional-structures
   pipeline](/help/how-to/template-additional-structures/) so you can save
   everything together.

## Troubleshooting

**Q: The XML is rejected.**
A: Only Varian Eclipse StructureTemplate/Protocol XML is parsed. Other
  planning-system exports are not supported — export from Eclipse. Files over
  10 MB are rejected at upload.

**Q: Nothing is auto-matched.**
A: Auto-matching is based on name similarity between the XML structures and
  the template's autosegmentation structures. Map the rows manually — the
  green highlight only appears when a match is suggested.

**Q: I imported mappings but a structure's color didn't change.**
A: Check that the row was actually mapped (not left empty) and that you
  completed the wizard through the save step. Re-open the template detail
  page to confirm.

## Related

- [Create an autosegmentation template](/help/how-to/create-template/)
- [Edit a template](/help/how-to/edit-template/)
- [Add additional structures to a template](/help/how-to/template-additional-structures/)
