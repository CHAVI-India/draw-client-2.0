---
title: Your first patient, start to finish
summary: A hands-on walkthrough of one complete automatic DRAW cycle — from login to a verified, rated contour set.
updated: '2026-11-30'
status: current
audience: all
------

*Learning goal: do one full autosegmentation cycle yourself, slowly, so you
know what each screen means. This assumes a fresh install that already has at
least one template and one rule group (the default).*

## Before you start

Checklist — if any of these are missing, set them up first:

- [ ] A user account you can log in with.
- [ ] At least one **template**
      ([Create a template](/help/how-to/create-template/)).
- [ ] At least one **rule group** that matches your CT series
      ([Manage rule groups](/help/how-to/manage-rule-groups/)).
- [ ] The DRAW API reachable (you'll see a green **API: Healthy** pill).

## 1. Log in

![Login screen](img/account-login.png)

Enter your credentials. When you land on the home page, look at the top-right
— the **API health pill** should read **API: Healthy**. (If it reads *Error*
or *Offline*, stop and check
[System configuration](/help/how-to/system-configuration/) with an
administrator.)

## 2. Watch the series get processed

Open **Patient Processing → Series Processing Status**.
![Series Processing Status](img/processing-series-status.png)

Find your patient's planning CT. Its state will move through the pipeline —
see [What each state means](/help/reference/statuses-and-errors/). Wait until
it reaches a green success state (**RT Structure Exported**). If it stops at a
red state, see
[Statuses and error messages](/help/reference/statuses-and-errors/) for the
fix.

## 3. Open the patient

Open **Patient Processing → Patients** and click your patient, then their
study and the CT series.
![Patient details](img/patient-details.png)

Expand the series' **RT Structure Sets** — the autosegmented set is there,
with its structure table.
![RT structure sets](img/patient-rt-structures.png)

## 4. Look at the contours

Click **View in DICOM viewer**.
![Viewer with slices and structures](img/viewer-slices.png)

Step through the slices and **eyeball at least three key structures** (an
organ that will be dose-constrained and the target). Toggle structures on/off
with the checkboxes on the right to see each contour on its own. For more on
the viewer, see [Use the DICOM viewer](/help/how-to/use-dicom-viewer/).

## 5. Rate it

Record how good the contours were — this doubles as your verification record.
See [Rate contour quality](/help/how-to/rate-contour-quality/) for the full
form; the short version:

- fill in **Assessor Name**, **Time Required**, **Date Contour Reviewed**, and
  an **Overall Quality (0–10)**,
- for each structure you checked, pick its modification level
  (**No / Minor / Major Modification**),
- click **Save All Ratings**.

## You did it

You just completed a full DRAW cycle: a CT arrived, the system de-identified
it, ran the model, brought the contours back, re-identified them, and you
reviewed and rated the result.
![Overall rating form](img/viewer-rating-overall-form.png)

From here, the normal workflow is to
[export the series](/help/how-to/export-dicom-series/) when you're done — but
the cycle itself is complete.

## If something went wrong

- **A red state** → [Statuses and error messages](/help/reference/statuses-and-errors/).
- **Contours look wrong** → this is expected sometimes; fix and record it via
  [Rate contour quality](/help/how-to/rate-contour-quality/), and read
  [Safety & verification](/help/explanation/safety-and-verification/).

## Related

- [Start autosegmentation manually](/help/tutorials/first-manual-segmentation/)
- [How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)
- [Application inventory](/help/reference/application-inventory/)
