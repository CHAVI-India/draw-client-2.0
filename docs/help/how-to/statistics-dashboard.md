---
title: Use the statistics dashboard
summary: See throughput and failure rates for the processing pipeline across today, this week, and the past week.
updated: '2026-11-30'
status: current
audience: all
------

*Goal: check how much the system processed and how it performed — volumes,
completions, failures, and median processing time — without digging through
individual series.*

**Prerequisites**

- Any logged-in account with the **Configuration** menu

![Statistics Dashboard](img/stats-dashboard.png)

## Steps

1. Open **Configuration → Statistics**.
   The page header shows when the statistics were **Last updated**.
2. Read the three period cards — **Today**, **This Week**, **Past Week** —
   each with **Patients**, **Studies**, **Series**, and **Median Processing
   Time** for that period.
3. In the per-period **Processing** cards, check:
   - **Instances** — total DICOM instances processed,
   - **RT Structures** — RT structure sets received,
   - **Matched Rulesets** — series that matched an automatic rule group,
   - **Completed** / **Exported** — successes (green),
   - **Failed Segmentation** / **Failed Deidentification** /
     **Failed Exports** — failures by stage (red).
4. Look at the **Current Processing Status Breakdown** — how many series sit
   in each state right now (for example `RTSTRUCTURE_EXPORTED`,
   `RULE_NOT_MATCHED`, `UNPROCESSED`). These labels are the machine state
   names; see [Statuses and error
   messages](/help/reference/statuses-and-errors/) for what each means.
5. Compare **Median Processing Time** across periods
   (**Median Processing Time Comparison**). The median excludes zero values
   and represents the middle value of all processing times in the period —
   a rising median can indicate a slow API or a network problem.

## Reading the numbers

- A healthy day: most series **Completed** and **Exported**, few or zero
  failure rows, and a stable median processing time.
- **Matched Rulesets** lower than expected: series are arriving without a
  matching rule group — they'll sit as **Rule Not Matched**. Add or widen
  rules in [Manage rule groups](/help/how-to/manage-rule-groups/).
- **Failed Deidentification** rows: check the [Log
  Console](/help/how-to/view-logs/) for the de-identification errors.
- **Failed Exports** rows: usually a file/re-identification problem — open
  the affected series in
  [Series Processing Status](/help/how-to/monitor-series-processing/) and see
  [Statuses and error messages](/help/reference/statuses-and-errors/).

## Troubleshooting

**Q: The numbers look stale.**
A: The dashboard aggregates from the database on a schedule — check the
   **Last updated** line. For live detail, use
   [Series Processing Status](/help/how-to/monitor-series-processing/).

**Q: A period shows 0 patients but I know series were received.**
A: Check the period boundaries (today vs. this week vs. past week) and that
   the series' dates fall inside. The breakdown section always reflects the
   *current* state of all series, regardless of period.

## Related

- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
- [Statuses and error messages](/help/reference/statuses-and-errors/)
- [View the Log Console](/help/how-to/view-logs/)
- [How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)
