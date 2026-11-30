---
title: DICOM tags, operators, and rule matching
summary: Reference for the tags you can build rules on, the operators, value-representation rules, and how the matcher combines rules.
updated: '2026-11-30'
status: current
audience: physicists
------

*Reference: everything you need to write correct rules in
[Manage rule groups](/help/how-to/manage-rule-groups/).*

## How matching works

- Rules are evaluated against the **DICOM series** (the unit of matching).
- Each rule = one **DICOM tag** + one **operator** + one **value**.
- Rules within a ruleset combine with **And** or **Or** (the
  "Combine with next" control).
- Rulesets within a rule group combine with **And** or **Or** (the
  "RuleSet Combination" control).
- **And** = all conditions must hold; **Or** = any condition may hold.
- A series that satisfies a rule group is routed to that group's associated
  template. If none match → **Rule Not Matched**; if several match →
  **Multiple Rules Matched** (see
  [Statuses and error messages](/help/reference/statuses-and-errors/)).

## Operators

| Operator | Applies to |
|---|---|
| **Equals** / **Not Equals** | text, number, or UID |
| **Greater Than** / **Less Than** (+ **Or Equal To** variants) | numbers |
| **Case Sensitive String Contains** / **Case Insensitive String Contains** | text |
| **Case Sensitive String Does Not Contain** / **Case Insensitive String Does Not Contain** | text |
| **Case Sensitive String Exact Match** / **Case Insensitive String Exact Match** | text |

The exact operators offered for a tag depend on its **value representation
(VR)** — a **VR Guidance** panel under each rule lists the compatible
operators and value rules for the selected tag.

## Value representation (VR) quick reference

| VR | Type | Examples of values | Notes |
|---|---|---|---|
| **CS** | coded short string | `CT`, `MR`, `PROSTATE` | usually short, often uppercase; use **Exact Match** or **Contains** |
| **LO** | long string | `Protocol name`, a description | up to 64 chars; **Contains** is the common operator |
| **SH** | short string | an accession number | up to 16 chars |
| **ST** | short text | a longer free-text note | multi-line |
| **PN** | person name | `DAS^PRAMOD KUMAR` | components separated by `^` (Family^Given) |
| **DA** | date | `20261130` | `YYYYMMDD` |
| **TM** | time | `091500.000` | `HHMMSS[.ffffff]` |
| **DT** | datetime | `20261130091500` | `YYYYMMDDHHMMSS` |
| **IS** | integer string | `5`, `0005` | a number stored as text |
| **DS** | decimal string | `1.5`, `0.0031` | a float stored as text |
| **FL** | float | `0.0031` | binary float |
| **UL/US/SS** | integer | `4096`, `1200` | 16/32-bit integers |
| **UI** | unique identifier | a DICOM UID | long dotted string — match on a **prefix** with Contains |
| **SQ** | sequence | — | not directly comparable; the tag list shows it so you know it exists |

## Commonly used tags for routing

These are the tags most sites use to identify a series. The full
(≈ 3,700-entry) DICOM dictionary is available in the rule builder's tag
search; the useful routing tags are a small subset:

| Tag (name) | ID | VR | Typical rule |
|---|---|---|---|
| **Modality** | `(0008,0060)` | CS | `Equals CT` |
| **Modality LUT Sequence** presence* | — | — | use when you need "has a LUT" |
| **Series Description** | `(0008,103E)` | LO | `Contains "PROSTATE"` |
| **Protocol Name** | `(0018,1030)` | LO | `Case Insensitive Contains "Prostate"` |
| **Study Description** | `(0008,1030)` | LO | `Contains "planning CT"` |
| **Body Part Examined** | `(0018,0015)` | CS | `Equals PROSTATE` |
| **Patient ID** | `(0010,0020)` | LO | `Equals` / `Contains` |
| **Patient Name** | `(0010,0010)` | PN | `Contains` (rarely used for routing) |
| **Study Instance UID** | `(0020,000D)` | UI | `Contains` (a UID prefix) |
| **Series Instance UID** | `(0020,000E)` | UI | `Contains` (a UID prefix) |
| **Study Date** | `(0008,0020)` | DA | `Greater Than 20240101` |
| **Device Serial Number** | `(0018,1000)` | LO | `Equals` (a specific scanner) |

\* The rule builder lists concrete tags; pick the concrete tag your modalities
actually populate (many use **Series Description** or **Protocol Name**).

## Tips for robust rules

- **Prefer a combination**: e.g. `Modality Equals CT` **And**
  `Protocol Name (case-insensitive) Contains "prostate"` is more reliable than
  a single free-text tag.
- **Use case-insensitive** matching for text that varies in case.
- **Use `Contains`** for long/descriptive fields; **Exact Match** for coded
  fields (CS).
- **Test on a real series**: push (or simulate) a known series and watch it
  reach **Rule Matched** before relying on it.
- **Avoid overlap**: overlapping groups cause **Multiple Rules Matched**.
  Keep one "owner" group per series type.

## Related

- [Manage rule groups](/help/how-to/manage-rule-groups/)
- [Statuses and error messages](/help/reference/statuses-and-errors/)
- [Glossary](/help/reference/glossary/)
