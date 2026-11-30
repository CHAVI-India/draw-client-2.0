---
title: Templates vs rule groups vs pipelines
summary: The four configuration objects — template, rule group, pipeline, job — and how they relate.
updated: '2026-11-30'
status: current
audience: all
------

*Understanding: one table to untangle the objects that configure segmentation,
so you know which one to open when you want to change a given behavior.*

## The one-table version

| Object | UI location | What it is | You change it when… |
|---|---|---|---|
| **Template** | Segmentation Configuration → **Templates** | Which AI model(s) to run **and** which clinical structures (names, colors, ROI types) it should produce | The model changes, or your site's structure names/colors should change |
| **Rule group** (of rule sets of rules) | Segmentation Configuration → **Rule Groups** | Which *incoming series* are autosegmented **automatically**, with **which template** (rules on DICOM tags) | A new scanner/protocol/department starts sending series, or a series is being mis-routed |
| **Pipeline (template)** | on a template's detail page → **Add additional structures** | Extra *deterministic* structure rules (margins, Boolean, cleanup…) attached to a template, run after its model | You need PTVs/kidneys/etc. derived from the model's output automatically |
| **Pipeline (RBS)** | Segmentation Configuration → **Pipelines** | A standalone, named program of ROI rules you can run against *any* RT structure set | You want to derive ROIs on demand, share the recipe, or it doesn't belong to any one template |
| **Job** | Segmentation Configuration → **Jobs** | One *run* of an RBS pipeline against one input RT structure set | (it's the execution, not a config — you just run and watch it) |

## How they connect

```
incoming CT
   │
   ▼
rule group matches? ──no──▶ Rule Not Matched (segment manually if needed)
   │ yes
   ▼
template  ──▶  DRAW API runs the model(s)  ──▶  model's structures
   │
   └── (template) pipeline rules ──▶  additional ROIs (margins, unions, …)
   │
   ▼
RT structure set (re-identified, back in the series)
```

Separately:

```
RBS pipeline ──run──▶ job ──▶ output RT structure set (download)
```

## Quick decisions

- **"I want different structure names for our site"** → edit the **template**.
- **"Our new CT protocol isn't being picked up automatically"** → add a
  **rule group** rule
  ([Manage rule groups](/help/how-to/manage-rule-groups/)).
- **"I need PTV = CTV + 5 mm for every prostate case"** → add a **pipeline**
  rule to the template
  ([Add additional structures](/help/how-to/template-additional-structures/)).
- **"I want to compute margins on this one RT structure set"** → create/run an
  **RBS pipeline** ([Run a job](/help/how-to/run-rbs-job/)).
- **"Which one caused this behavior?"** → follow the series' states and the
  matched template
  ([Statuses and error messages](/help/reference/statuses-and-errors/)).

## A note on naming

"Pipeline" means two related things in DRAW: a **template's**
additional-structures pipeline (attached to a template, runs automatically
after its model) and a **standalone RBS pipeline** (a reusable program you run
as a **job**). The *rule language* is the same; the difference is what triggers
it and whether it's tied to a template. (An older "generated-contour"
pipeline existed in earlier versions and is no longer user-visible.)

## Related

- [Create an autosegmentation template](/help/how-to/create-template/)
- [Manage rule groups](/help/how-to/manage-rule-groups/)
- [Add additional structures to a template](/help/how-to/template-additional-structures/)
- [Create a rule-based segmentation pipeline](/help/how-to/create-rbs-pipeline/)
- [How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)
