---
title: Manage rule groups
summary: Define which DICOM series are autosegmented automatically — and with which template — using rules on DICOM tags.
updated: '2026-11-30'
status: current
audience: physicists
------

*Goal: make automatic processing route the right series to the right
autosegmentation template, by defining rule groups, rulesets, and rules on
DICOM tags.*

**Prerequisites**

- The **create/edit rule group** permission
- At least one autosegmentation template
  ([Create an autosegmentation template](/help/how-to/create-template/))
- You know which DICOM tag values identify each series type on your site
  (e.g. Modality = CT, Protocol Name contains "Prostate", Body Part Examined)

## How matching works

- A **rule group** belongs to one **autosegmentation template** — when the
  group matches a series, that template is used for automatic segmentation.
- A rule group contains one or more **rulesets**; each ruleset is combined with
  the others using **And** (all must match) or **Or** (any may match).
- A ruleset contains one or more **rules**; each rule compares a **DICOM tag**
  with a **value** using an **operator**, and rules are combined with **And**
  or **Or** ("Combine with next").
- Series that match no rule group stay **Rule Not Matched** and are not
  segmented automatically —
  [Statuses and error messages](/help/reference/statuses-and-errors/).

![Rule groups list](img/rulegroup-list.png)

## Create a rule group

1. From **Segmentation Configuration → Automatic Segmentation → Rule
   Groups**, click **Create Rule Group**.
   ![Rule group creation — information](img/rulegroup-create-step1.png)
2. **Rule group information.** Enter the rule group **Name**, optional
   **Description**, and the **Associated autosegmentation template**
   (the template used when this group matches).
3. **Rulesets & rules.** Add rulesets; each ruleset has:
   - a **Ruleset name** and **Ruleset description**,
   - a **Rule combination type** — **And** or **Or** — defining how this
     ruleset combines with other rulesets in the group,
   - one or more rules. Each rule has:
     - **DICOM Tag** — search by tag name (e.g. *Modality*, *Protocol Name*),
     - **Operator** — e.g. **Equals**, **Not Equals**, **Case Sensitive
       String Contains**, **Case Insensitive String Exact Match** (the
       available operators depend on the tag's value representation — a
       **VR Guidance** panel lists them),
     - **Value** — the value to evaluate against,
     - **Combine with next** — **And** or **Or**, how this rule combines with
       the following rule.
     ![Rules with a VR guidance panel](img/rulegroup-create-step2-rules.png)
4. **Save** the rule group. The detail page shows the **Matching Logic
   Summary** — a plain-language restatement of when the group will match:
   ![Rule group detail with matching logic summary](img/rulegroup-detail.png)

Example: a group for prostate CT could use one ruleset with a single rule
**Modality Equals CT**; add a second ruleset **Or**
**Protocol Name (Case Insensitive) Contains "Prostate"** if you want either
condition to trigger the template.

## Troubleshooting

**Q: My series shows **Rule Not Matched**.**
A: The series' tags don't satisfy any rule group. Check the group's
   **Matching Logic Summary**, verify the tag values of a failing series
   (use a DICOM viewer or the series metadata), and remember **And** means
   *all* rules must hold.

**Q: The **Value** field rejects what I typed.**
A: Values are validated against the tag's DICOM value representation (VR) —
   a short string (LO) tag won't accept long free text or invalid characters.
   The **VR Guidance** panel under each rule lists the compatible operators
   and value rules.

**Q: Which rule group fires when several match?**
A: All matching groups are reported; the resulting state (for example
   **Multiple Rules Matched**) tells you the ambiguity — adjust the rules so
   only one group matches, or resolve it manually via
   [Start autosegmentation manually](/help/how-to/manual-autosegmentation/).

## Related

- [Create an autosegmentation template](/help/how-to/create-template/)
- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
- [Templates vs rule groups vs pipelines](/help/explanation/concepts/)
