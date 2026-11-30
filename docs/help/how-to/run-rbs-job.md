---
title: Run a rule-based segmentation job
summary: Run a pipeline against an RT structure set (uploaded, existing, or pulled from a remote PACS) and download the resulting RT structure.
updated: 2026-11-30
status: current
audience: physicists
---

*Goal: take an input RT structure set, run a pipeline's ROI operations on it
(margins, Boolean combinations, cleanup…), and download the resulting RT
structure set.*

**Prerequisites**

- A pipeline to run — [Create a rule-based segmentation
  pipeline](/help/how-to/create-rbs-pipeline/) (public, or one you created)
- An input RT structure set: a file to upload, one already in the system, or
  one you can pull from a remote DICOM node
  ([Query a remote PACS](/help/how-to/query-remote-pacs/))

![Run Pipeline — input selection](img/rbs-job-create.png)

## Steps

1. From **Segmentation Configuration → Structure Analysis → Rule-Based
   Segmentation → Pipelines**, click **Run** on the pipeline's row.
2. **Select RTStruct Input** — choose one of three:
   - **Upload a new RTStruct** — choose a DICOM RT structure file
     (**Choose File**).
   - **Use an existing RTStruct** — search and select one already in the
     system.
   - Or use the link **retrieve an RTStruct from a remote DICOM node
     (C-MOVE / C-GET)** to pull it from a configured remote node.
3. Click **Start Segmentation**. A job is created and runs in the background.
   ![Job status page](img/rbs-job-status.png)
4. Watch the **Rule-Based Segmentation Job** page:
   - **Status** — for example **Success** (green) when finished; in-progress
     states show while the background worker runs.
   - **Created / Processing started / Completed** timestamps.
   - **Steps** — each pipeline rule, shown as `input ROI → output ROI`, with a
     checkmark when its step finished.
   - **Result** — the **Created ROIs** and **Replaced ROIs** from this run.
5. Click **Download RTStruct** to get the resulting RT structure set as a
   DICOM file, or **Back to Jobs** to return to the job list.

## Troubleshooting

**Q: The job fails or a step doesn't run.**
A: Usually an input ROI was missing or empty in the RT structure set you
   supplied. Check the **Steps** list for the first failing step, verify the
   input structure names against your pipeline's rules, and re-run with a
   corrected input.

**Q: **Download RTStruct** is disabled.**
A: The job has not completed yet. Wait for **Status** to reach **Success**
   (refresh the page), then download.

**Q: The result is missing ROIs I expected.**
A: Rules whose output action is **Intermediate** never appear in the result —
   only **Create new ROI** / **Replace existing ROI** outputs do. Check the
   pipeline definition.

## Related

- [Create a rule-based segmentation pipeline](/help/how-to/create-rbs-pipeline/)
- [Query a remote PACS](/help/how-to/query-remote-pacs/)
- [Export a DICOM series](/help/how-to/export-dicom-series/)
- [Safety & verification](/help/explanation/safety-and-verification/)
