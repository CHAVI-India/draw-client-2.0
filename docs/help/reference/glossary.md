---
title: Glossary
summary: Plain-language definitions of the clinical, imaging, and DRAW terms used throughout the help center.
updated: '2026-11-30'
status: current
audience: all
------

*Reference: terms as they are used in the DRAW client help. Where a term has a
DICOM-standard meaning, it is noted.*

## Imaging & data

- **DICOM** — the medical imaging standard; the format of CT/MR/RT files that
  the system stores and moves.
- **Modality** — the imaging type of a series (e.g. `CT`, `MR`, `RTSTRUCT`,
  `RTDOSE`). A DICOM tag `(0008,0060)`.
- **Study / Series / Instance** — DICOM hierarchy: a *study* groups *series*
  (e.g. one planning CT); a *series* groups *instances* (images/slices).
- **Study/Series/SOP Instance UID** — the unique IDs of a study, a series, and
  a single file (SOP = Service-Object Pair). Quote these when contacting
  support.
- **Frame of Reference UID** — identifies the coordinate system the RT
  structures are defined in; contours register to this.
- **PACS** — Picture Archiving and Communication System; the hospital's
  image store.
- **Modality (device)** — the machine that produces the images (CT scanner,
  MR scanner, simulator).
- **Scout / Localizer / Topogram** — a quick 2D "survey" image; excluded from
  segmentation by default.
- **Secondary Capture** — a stored image (e.g. a screenshot) that may report a
  CT/MR modality but isn't a real diagnostic series; excluded by default.

## RT & treatment planning

- **RT structure (set)** — a DICOM object (`RTSTRUCT`) containing contours
  (outlines) for organs-at-risk (OARs) and target volumes.
- **Contour** — the outline of a structure on the image slices.
- **VOI / ROI** — Volume/Region of Interest; one named structure (e.g.
  *Bladder*, *PTV*).
- **GTV / CTV / PTV** — Gross / Clinical / Planning Target Volume; the PTV is
  typically a margin around a CTV/GTV.
- **OAR** — organ at risk.
- **Margin** — a distance added (or removed) around a structure, e.g.
  *PTV = CTV + 5 mm*.
- **SFRT** — Stereotactic body/organ radiotherapy; the system supports
  lattice-based seed-placement rules (Lattice Sphere / Lattice Rods).
- **TG263** — the AAPM task-group report on naming ROIs; structure labels in
  DRAW follow its convention (short, ≤ 16 characters).

## DRAW concepts

- **De-identification** — removing/replacing patient identifiers before the
  series leaves the site; **re-identification** restores them on the way back.
  (This is why UIDs change between the original and processed data.)
- **DRAW API** — the remote service that runs the deep-learning models; the
  client sends de-identified zips to it and receives RT structure sets back.
  The **API health pill** reflects this connection.
- **Template** — a bundle of: which model(s) to run, and which clinical
  structure names/colors/ROI types to produce from the model outputs.
- **Rule group / rule set / rule** — the automatic routing: rules compare
  DICOM tag values (e.g. *Modality Equals CT*); rules combine within a
  ruleset (And/Or); rulesets combine within a rule group (And/Or); a matched
  group triggers its template.
- **Pipeline (rule-based)** — an ordered list of ROI operations (Boolean,
  Margin, Cleanup, …) run on an input RT structure set; each step's output
  feeds later steps.
- **Output action** — what a pipeline step does with its result: **Create new
  ROI** (exported), **Replace existing ROI**, or **Intermediate** (kept only
  for later steps).
- **Contour quality rating** — a structured record of how a reviewer modified
  an autosegmented set (overall 0–10 score; per-structure *No / Minor / Major
  Modification / Not Segmented*; time; comments).

## Quality metrics (spatial overlap)

- **DSC (Dice Similarity Coefficient)** — 2·(A∩B)/(A+B); 1 = identical.
- **JSC (Jaccard Similarity Coefficient)** — (A∩B)/(A∪B); 1 = identical.
- **VOE (Volume Overlap Error)** — the non-overlapping fraction of A∪B.
- **HD95 (Hausdorff 95th percentile)** — the 95th-percentile maximum surface
  distance (mm); robust to single outliers.
- **MSD (Mean Surface Distance)** — average nearest-surface distance (mm).
- **MDC (Mean Distance to Conformity)** — mean contouring distance; split into
  **undercontouring** (structure too small) and **overcontouring** (too big).
- **Surface DSC** — DSC computed only on the surface band.
- **APL (Added Path Length)** — length of boundary added by the difference
  (mm).
- **CS (Cosine Similarity)** — vector similarity of the two volumes (0–1).
- **VI (Variation of Information)** — information-theoretic distance between
  the two segmentations; 0 = identical.

## DICOM networking

- **SCP / SCU** — Service Class Provider (the service that answers) /
  Service Class User (the one that calls).
- **AE Title** — Application Entity title; the name a DICOM endpoint
  advertises (e.g. `DRAW_SCP`, a PACS's AE title).
- **C-ECHO** — "ping": verify the connection works.
- **C-STORE** — send/store objects (push or pull a file set).
- **C-FIND** — query metadata (find studies/series by patient, modality…).
- **C-MOVE / C-GET** — retrieve objects from a remote node (move to us / get
  directly).
- **Transfer syntax** — the encoding of a DICOM object (endianness,
  compression). The server accepts a configured set.
- **SOP class** — the kind of DICOM object (CT Image, MR Image, RT Structure
  Set, RT Plan, RT Dose, Secondary Capture).

## Roles

- **Oncologist / referring clinician** — requests and reviews results.
- **Medical physicist** — configures templates, rules, pipelines, and
  validates quality.
- **Technologist** — runs day-to-day processing and exports.
- **Administrator (staff)** — system configuration, DICOM server, logs, and
  Django admin.

## Related

- [Application inventory](/help/reference/application-inventory/)
- [DICOM tags, operators, and rule matching](/help/reference/dicom-tags-rules/)
- [Safety & verification](/help/explanation/safety-and-verification/)
