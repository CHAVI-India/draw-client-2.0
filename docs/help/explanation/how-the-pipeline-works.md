---
title: How the DRAW pipeline works
summary: The 8 steps that take a planning CT from arrival to a re-identified RT structure set — and what data leaves your site.
updated: '2026-11-30'
status: current
audience: all
------

*Understanding: how an incoming planning CT becomes an RT structure set, what
happens at each step, and where patient data stays.*

## The 8 steps

When a planning CT arrives (pushed to the DICOM server or pulled from the
configured data folder), the pipeline runs these steps in order:

1. **Poll Directory** — the system monitors the central DICOM directory for
   new series.
2. **Parse & Match Rules** — DICOM metadata is read and matched against the
   configured rule groups
   ([Manage rule groups](/help/how-to/manage-rule-groups/)). A match selects
   the series' autosegmentation template; no match leaves the series as
   **Rule Not Matched**.
3. **Deidentify & Prepare** — patient identifiers are removed (names, IDs,
   UIDs, dates) and a **job YAML file** is generated. The YAML describes the
   selected template: which models to run and which clinical structures (names,
   colors, ROI types) to produce from their outputs. No patient data is in the
   YAML.
4. **Upload to Server** — the de-identified series (as a zip, with checksum)
   is transferred to the DRAW API server.
5. **Poll Server Status** — the client watches the API for job completion.
6. **Download RT Structure** — the completed RT structure set (still
   de-identified) is retrieved.
7. **Verify Integrity** — the checksum is validated and the returned DICOM
   metadata tags are confirmed. A set that fails validation ends up
   **Invalid RT Structure Received**.
8. **Reidentify & Restore** — patient identifiers are restored from the
   locally kept mapping, and the RT structure set is written back into the
   series' folder, ready for export.

Each step corresponds to a processing state — see
[Statuses and error messages](/help/reference/statuses-and-errors/).

## What leaves your site

- **Leaves:** the *de-identified* CT images (identifiers replaced) and the
  template YAML.
- **Never leaves:** patient identifiers. The mapping between original and
  de-identified UIDs/identifiers is kept **only in the local client
  database** (the `deidentified_*` fields on the patient/study/series records)
  — it is not sent to the API and is not written into any exported file. The
  re-identification in step 8 is done locally using that mapping.

> De-identification exists so that a remote AI service can process studies
> without ever seeing who the patient is.

## Where the pieces live

```
incoming CT ──▶ rules match? ──yes──▶ template (model + structures)
                                   │        │
                                   │        └──▶ optional additional-structures
                                   │              pipeline (deterministic rules)
                                   ▼
                            de-identified zip + template YAML
                                   │
                                   ▼
                              DRAW API (models run)
                                   │
                                   ▼
                       RT structure set (de-identified)
                                   │
                                   ▼
                        verify → reidentify → back in the series
```

The figure below is the broader CHAVI relational architecture the client
integrates with (patient / imaging / diagnosis / outcomes):
![CHAVI relational architecture](img/explanation-architecture.png)

## Manual path

The same 8 steps run when you start
[autosegmentation manually](/help/how-to/manual-autosegmentation/) — the only
difference is that step 2 (rule matching) is bypassed and you choose the
template yourself.

## Related

- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
- [Templates vs rule groups vs pipelines](/help/explanation/concepts/)
- [Safety & verification](/help/explanation/safety-and-verification/)
- [Glossary](/help/reference/glossary/)
