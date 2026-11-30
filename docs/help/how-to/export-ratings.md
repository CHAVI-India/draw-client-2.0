---
title: Export RT structure ratings
summary: View and export contour quality ratings as a CSV (one row per VOI).
updated: 2026-11-30
status: current
audience: physicists
---

*Goal: review the contour quality ratings your team has recorded and export
them as a CSV for analysis, audit, or the model-improvement dataset.*

**Prerequisites**

- At least one recorded rating
  ([Rate contour quality](/help/how-to/rate-contour-quality/))

![RT Structure Ratings page](img/ratings-list.png)

## Steps

1. From **Segmentation Configuration → Structure Analysis → RT Structure
   Ratings**, open the ratings list.
   - The counter card shows **Total Rated RT Structures**.
   - Each row is one rated RT structure set: **Patient ID / Name**, **Series
     UID**, **Review Date**, **Assessor**, **Overall Rating** (e.g. 8/10), and
     **Modification Time (min)**.
   - If no ratings exist yet, the page offers a **Go to Processing Status**
     shortcut to start recording some.
2. To inspect a single rating in context, open the series' **View ratings**
   from the patient's RT structure sets
   ([Browse patients, studies, and series](/help/how-to/browse-patients/)).
3. Click **Export to CSV**. The export is in **long format, one row per VOI
   (Volume of Interest)**, so a structure set with five structures produces
   five rows. Each row includes:
   - **Patient data:** ID, name, gender, date of birth,
   - **RT Structure data:** review date, modification time, assessor name,
     overall rating,
   - **VOI data:** volume name, modification level, modification types,
     comments.
   Patient and RT structure data are repeated for each VOI in the structure
   set.

## Troubleshooting

**Q: The export is empty / has only headers.**
A: No ratings have been recorded yet (the counter reads 0). Record ratings
   first — [Rate contour quality](/help/how-to/rate-contour-quality/).

**Q: A patient's rating doesn't appear in the list.**
A: The list only includes structure sets that have a recorded review date.
   If the series was rated in the viewer but the **Review Date** was left
   blank, it is not counted — re-open the rating and set the date, then save.

## Related

- [Rate contour quality](/help/how-to/rate-contour-quality/)
- [Browse and export spatial overlap metrics](/help/how-to/browse-export-metrics/)
- [Safety & verification](/help/explanation/safety-and-verification/)
