---
title: Browse and export spatial overlap metrics
summary: See every computed overlap metric, filter by metric type, and download a CSV.
updated: 2026-11-30
status: current
audience: physicists
---

*Goal: review all spatial overlap metrics computed so far — across
comparisons — filter them, open the underlying comparison, and export the
numbers to CSV.*

**Prerequisites**

- At least one completed comparison
  ([Compare autosegmented contours with a
  reference](/help/how-to/compare-structures/))

![All Spatial Overlap Metrics page](img/overlap-all-metrics.png)

## Steps

1. From **Segmentation Configuration → Structure Analysis → Spatial Overlap**,
   open **All Metrics** (the "All Spatial Overlap Metrics" page).
2. Read the table. Each row is one metric with:
   - **Metric ID** and **Metric Type** (the named metric, e.g. *Dice
     Similarity Coefficient*, *Mean Distance to Conformity*),
   - **Value** — the computed number,
   - **Patient Info** — patient ID / name,
   - **First ROI / Second ROI** — the two structures that were compared
     (and the RT structure set each came from),
   - **Created** — when the metric was computed,
   - **Actions** — **View Comparison** opens the comparison detail with the
     full metric panel and any slice-wise data
     ([Comparison Detail](/help/how-to/compare-structures/#reading-the-results)).
   The header shows **Total Metrics** and a **Back to Comparisons** link.
3. **Filter by Metric Type** — use the dropdown (e.g. to see only *Mean
   Distance to Conformity* rows) and click **Apply Filter**.
4. **Download CSV** — export every (filtered) metric as a CSV file for
   spreadsheets, reports, or the quality dataset.

## The metric list

The same metrics are available here as in a single comparison — see the
metric table in [Compare autosegmented contours with a
reference](/help/how-to/compare-structures/#the-metrics).

## Troubleshooting

**Q: The table is empty.**
A: No metrics have been computed yet. Run a comparison first
   ([Compare autosegmented contours with a
   reference](/help/how-to/compare-structures/)).

**Q: I filtered but the count didn't change.**
A: You must click **Apply Filter** after changing the dropdown; the table
   only refreshes on that action.

**Q: A row's **View Comparison** shows fewer metrics than the list.**
A: The comparison detail shows the full set for that pair; the metrics list
   is flattened across all comparisons and metric types, so the same
   comparison contributes one row per metric.

## Related

- [Compare autosegmented contours with a reference](/help/how-to/compare-structures/)
- [Export RT structure ratings](/help/how-to/export-ratings/)
- [Safety & verification](/help/explanation/safety-and-verification/)
