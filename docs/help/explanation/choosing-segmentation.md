---
title: Choosing the right segmentation path
summary: When to use AI autosegmentation and when to use rule-based (deterministic) segmentation.
updated: '2026-11-30'
status: current
audience: all
------

*Understanding: DRAW offers two complementary ways to produce structures.
Picking the right one (or both) for a given task is most of the skill.*

## The two paths

### 1. AI autosegmentation (the default)

A deep-learning model runs on the CT and *draws* anatomical structures (organs,
tumors). You control which model and which named structures it should output
via a **template**, and which incoming series use it automatically via
**rule groups**.

**Use it when:**

- the task is to *identify anatomy* (organs-at-risk, a gross tumor),
- a trained model is available for that anatomy/site,
- and you've configured a template (+ rule group for automation).

This is the path for the day-to-day "segment this planning CT" workflow:
[Monitor processing](/help/how-to/monitor-series-processing/) /
[Manual autosegmentation](/help/how-to/manual-autosegmentation/).

### 2. Rule-based segmentation (deterministic)

A **pipeline** applies exact geometric rules to *existing* structures — no
model involved, fully deterministic and reproducible: margins, Boolean
combines, intensity, crop, cleanup, ring/shell, SFRT lattices.

**Use it when:**

- you're *deriving* structures from ones that already exist (e.g.
  **PTV = CTV + 5 mm**, **Kidneys = Kidney_L ∪ Kidney_R**, remove small
  islands, fill holes),
- no model is available for what you need, or
- you need a rule you can run on demand against any RT structure set
  (a **job**).

See [Create a pipeline](/help/how-to/create-rbs-pipeline/) /
[Run a job](/help/how-to/run-rbs-job/).

## How they combine

In most real sites you use **both**, in sequence:

1. **AI** autosegments the anatomy (organs, GTV).
2. **Rule-based** rules derive the planning volumes and clean up:
   - attached to the **template** as an additional-structures pipeline (runs
     automatically after every autosegmentation), or
   - run as a standalone **RBS job** when you need it ad hoc.

```
CT ──AI model──▶ organs/GTV ──rules (margin/union/cleanup)──▶ PTVs, OARs, …
```

## Decision checklist

| Question | If yes → |
|---|---|
| Do I need to *find* anatomy that isn't there yet? | AI autosegmentation |
| Is there a trained model + template for this site/anatomy? | AI (configure a template + rule group) |
| Do I need to *derive* structures from existing ones? | Rule-based pipeline |
| Must the result be exactly reproducible for a given input? | Rule-based (it's deterministic) |
| Do I need PTV margins every time this template runs? | Template additional-structures pipeline |
| Do I want to run a rule set on any RTStruct, on demand? | Standalone RBS pipeline + job |
| Should this happen automatically on arrival? | Rule group (AI) or template pipeline (derived ROIs) |

## What not to rely on

- AI output is **not** a finished contour — it requires
  [verification](/help/explanation/safety-and-verification/) before use.
- A high [overlap metric](/help/how-to/compare-structures/) on one patient
  doesn't prove the pipeline is safe for the next one.
- (Earlier versions had a legacy "generated-contour" pipeline; it is no
  longer user-visible — the paths above are the complete set.)

## Related

- [Templates vs rule groups vs pipelines](/help/explanation/concepts/)
- [How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)
- [Safety & verification](/help/explanation/safety-and-verification/)
