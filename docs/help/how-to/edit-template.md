---
title: Edit a template
summary: Update a template's name, description, model selection, and structure mappings.
updated: '2026-11-30'
status: current
audience: physicists
------

*Goal: change an existing autosegmentation template — its clinical name or
description, which model it uses, or the structure names and colors it
produces.*

**Prerequisites**

- The **edit autosegmentation template** permission
- You know which rule groups (if any) point at this template —
  [Manage rule groups](/help/how-to/manage-rule-groups/) — because changes
  affect future automatic processing with that rule group

![Template detail with Edit Template button](img/template-detail.png)

## Steps

1. Open **Segmentation Configuration → Automatic Segmentation → Templates**
   and open the template's detail page.
2. Click **Edit Template** (top-right).
   The edit form mirrors the
   [create flow](/help/how-to/create-template/):
   - **Step 1 — Template information:** change the **Template Name** and
     **Description** if needed.
   - **Step 2 — Models:** change the selected autosegmentation model if the
     API now offers a better one.
   - **Step 3 — Structures:** update clinical structure names, colors, and
     ROI types per model output. Each structure card on the detail page has
     its own **Edit Properties** button for quick single-structure edits.
3. **Save**. The list and detail pages reflect the change.

## What changes (and what doesn't)

- **Future processing** with this template uses the new model/mappings.
- **Already generated RT structure sets are not modified.** If a patient's
  contours need the new names, they must be re-segmented (or renamed in your
  planning system).
- Rule groups pointing at the template keep pointing at it; only the content
  behind the template changed.

Before using any automatically generated contours for treatment planning,
verify them per [Safety & verification](/help/explanation/safety-and-verification/).

## Troubleshooting

**Q: I can't find the template I edited.**
A: The Templates list is filterable by name — search for it. The detail page
  URL contains the template ID, which is stable.

**Q: After switching models, some mapped structures disappeared.**
A: Different models expose different outputs. Re-map the structures in step 3
  for the new model; unmapped outputs simply aren't generated.

## Related

- [Create an autosegmentation template](/help/how-to/create-template/)
- [Add additional structures to a template](/help/how-to/template-additional-structures/)
- [Manage rule groups](/help/how-to/manage-rule-groups/)
- [Statuses and error messages](/help/reference/statuses-and-errors/)
