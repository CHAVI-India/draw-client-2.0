---
title: Your first manual autosegmentation
summary: 'Hands-on: pick a series, choose a template, and run autosegmentation manually — then watch it finish and view the result.'
updated: '2026-11-30'
status: current
audience: all
------

*Learning goal: run autosegmentation on one series using a template you choose,
instead of waiting for the automatic rule matching. Same end result as the
automatic path — you just drive the first step.*

## Before you start

- [ ] You're logged in and the **API: Healthy** pill is green.
- [ ] At least one **template** exists
      ([Create a template](/help/how-to/create-template/)).
- [ ] The series you want is present on **Series Processing Status** and has
  *not* already been processed (its checkbox will be selectable).

## 1. Go to Series Processing Status

Open **Patient Processing → Series Processing Status**.
![Series Processing Status](img/processing-series-status.png)

## 2. Select the series

Tick the checkbox on the series you want to segment. (Use **Select All** to
choose several. If a series' box is greyed out, it's already been processed —
see the troubleshooting box below.)

## 3. Open Manual Autosegmentation

With one or more series selected, click the **Manual Autosegmentation**
button in the action bar.
![Manual Autosegmentation modal](img/processing-manual-autoseg-modal.png)

A dialog opens listing your selected series.

## 4. Pick a template for each series

For each series, choose a template from its **Select Template** dropdown.
Different series can use different templates. Make sure each series has
exactly one template selected — the system validates this before it starts.

> Choose the template that matches the series' modality and anatomical
> region.

## 5. Confirm and watch it run

Confirm to start. Each series goes through the same
[8-step pipeline](/help/explanation/how-the-pipeline-works/) as the automatic
path (de-identify → upload → segment → download → verify → re-identify) — you
just skipped the rule-matching step.

Track progress on **Patient Processing → Manual Processing Status**.

## 6. View and rate the result

When a series completes, open
**Patient Processing → Patients** → your patient → the series →
**RT Structure Sets** → **View in DICOM viewer**, review the contours
([Use the DICOM viewer](/help/how-to/use-dicom-viewer/)), and
[rate them](/help/how-to/rate-contour-quality/).

## Troubleshooting

- **A series isn't selectable (checkbox greyed out).** It already has an RT
  structure set — manual autosegmentation only applies to *unprocessed*
  series.
- **The template dropdown is empty.** No templates exist (or your account can't
  see them). Ask a senior staff member to
  [create one](/help/how-to/create-template/).

## Related

- [Your first patient, start to finish](/help/tutorials/first-autosegmentation/)
- [Start autosegmentation manually (full how-to)](/help/how-to/manual-autosegmentation/)
- [How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)
- [Safety & verification](/help/explanation/safety-and-verification/)
