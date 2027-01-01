# Implementation Plan: JSON Export/Import for Templates & RuleGroups + RuleGroup Clone

Status: implemented (D1–D4 resolved: pipeline included, automatch, create-new-only, server-rendered pages only)
Scope: `dicom_handler` app (Django 6.0.11, SQLite, built-in auth permissions, cotton UI components)

## 1. Goals

1. **AutosegmentationTemplate export/import** (JSON): template + its `AutosegmentationModel`s + `AutosegmentationStructure`s + `StructureProperties`, plus (recommended) the linked `additional_structures_pipeline` subtree from `rule_based_segmentation`.
2. **RuleGroup export/import** (JSON): `RuleGroup` + all `RuleSet`s + all `Rule`s (DICOM tag references resolved by tag, never by internal UUID).
3. **RuleGroup clone**: one-click copy of a rulegroup (rulegroups → rulesets → rules) with new UUIDs, for quick editing.
4. **UI buttons** for export / import / clone on the template and rulegroup pages.
5. **Hardened JSON import**: schema-validated, size/depth-bounded, safe against malformed/malicious uploads.

No schema changes → **no migrations required**.

## 2. Data scope (what travels in each file)

### RuleGroup JSON
- `RuleGroup`: `rulegroup_name`, `associated_autosegmentation_template` (by **name**, nullable).
- `RuleSet[]`: `ruleset_name`, `ruleset_description`, `rulset_order` (keep the existing misspelled field name), `ruleset_combination_type` (AND/OR), `associated_autosegmentation_template` (by name, nullable).
- `Rule[]`: `rule_order`, `dicom_tag` (reference: `tag_id` e.g. `(0020,000D)` + `tag_name` for fallback), `operator_type`, `tag_value_to_evaluate`, `rule_combination_type` (AND/OR).

### Template JSON
- `AutosegmentationTemplate`: `template_name`, `template_description`.
- `AutosegmentationModel[]` (`autosegmentation_template_name` FK): `model_id`, `name`, `config`, `trainer_name`, `postprocess`.
- `AutosegmentationStructure[]` per model: `map_id`, `name`.
- `StructureProperties` per structure (when present): `roi_label`, `rt_roi_interpreted_type`, `roi_display_color`.
- `additional_structures_pipeline` (optional section, **decision D1 below**): `SegmentationPipeline` (name, description, is_active, `structures` JSON snapshot) + ordered `PipelineRule`s and their config subtrees (`BooleanExpressionNode` tree, `IntensityRange`, `CropBoundary`, `OverlapOther`, `ExpandSubtractOther`, `AvoidMarginRuleConfig` other-structure refs, etc.). `created_by` is re-stamped to the importing user on import.

Source internal UUIDs are recorded only under an optional `source_id` field for traceability; **new UUIDs are generated on import** (model defaults).

## 3. JSON format (v1)

RuleGroup file — filename `rulegroup_<slug>.json`:
```json
{
  "format": "draw-client-ruleset",
  "version": 1,
  "exported_at": "2026-01-01T00:00:00Z",
  "source": "draw-client-2.0",
  "rulegroup": {
    "name": "Head CT Rules",
    "associated_template": "Example Head Neck Template"
  },
  "rulesets": [
    {
      "name": "Head CT Series",
      "description": "...",
      "order": 1,
      "combination": "OR",
      "associated_template": "Example Head Neck Template",
      "rules": [
        {
          "order": 1,
          "combination": "AND",
          "operator": "EQUALS",
          "value": "HEAD",
          "tag": { "tag_id": "(0020,0010)", "tag_name": "BodyPartExamined" }
        }
      ]
    }
  ]
}
```

Template file — filename `template_<slug>.json`: same envelope (`format: "draw-client-template"`, `version: 1`), then
```json
{
  "template": { "name": "...", "description": "..." },
  "models": [
    {
      "model_id": 301, "name": "HeadNeckOAR",
      "config": "3d_fullres",
      "trainer_name": "nnUNetTrainerNoMirroring",
      "postprocess": ".../postprocessing.pkl",
      "structures": [
        { "map_id": 1, "name": "brain",
          "properties": { "roi_label": "BRAIN", "rt_roi_interpreted_type": "ORGAN",
                          "roi_display_color": "255\\0\\0" } }
      ]
    }
  ],
  "pipeline": null
}
```
`"pipeline"` is present as `null` in v1 when the template has no linked pipeline; decision D1 governs its populated form.

Export rules: deterministic ordering (`rulset_order`, `rule_order`), `json.dumps(..., indent=2)`, UTF-8.

## 4. Security model for JSON import (the "malicious JSON" requirement)

Threats & mitigations, in order:

| # | Risk | Mitigation |
|---|------|-----------|
| 1 | Resource exhaustion / recursion bomb (5000-deep nesting → Python recursion blowup) | **Pre-parse** nesting scan: single O(n) pass over raw bytes with an explicit stack tracking `[ {` depth (string-aware so brackets inside strings are ignored). Reject if depth > `MAX_DEPTH` (12) **before** `json.loads` ever runs. Also reject files with node count > 100k after parse. |
| 2 | Oversized / DoS upload | `FileField` validators: max bytes — 512 KB rulegroup / 2 MB template. Extension whitelist `.json` (case-insensitive). `DATA_UPLOAD_MAX_MEMORY_SIZE` left as backstop. |
| 3 | Non-UTF-8 / NUL-byte / BOM tricks | Decode `utf-8-sig` explicitly; reject `NUL` bytes and decode errors with a clear message. |
| 4 | `NaN`, `Infinity`, `-Infinity` (accepted by default `json.loads`, not valid JSON) | `json.loads(data, parse_constant=_reject)` → raises `ValueError` on any such token. |
| 5 | Code execution | JSON only. Never `pickle`, `eval`, `yaml.load`, template rendering of file content. |
| 6 | Schema confusion / extra keys / type smuggling (e.g. list where string expected, string where int) | **Strict allow-list schema validation** (a small custom validator, no new dependency): exact key set per object, exact JSON types, length caps matching model `max_length` (names ≤ 256, tag value ≤ 256, roi_label ≤ 54), enum membership against `OperatorType.choices`, `RuleCombinationType`, `RTROIInterpretedTypeChoices`, and (if D1) `PipelineRule.RULE_TYPE_CHOICES` etc. Unknown top-level `version`/`format` → reject with "unsupported or corrupt file" message. |
| 7 | Broken references (tag / template not present in target environment) | `DICOMTagType` matched by `tag_id` → exact `tag_name` fallback. **Missing tag = hard error** (a rule without a tag is meaningless; refuse the whole file). Missing associated template = **warning** (import proceeds with `associated_autosegmentation_template = NULL`), optionally re-selectable on the confirm step. |
| 8 | DB-level validation bypass | Import goes through normal model `save()` inside `transaction.atomic()`: `Rule.save()` already runs `clean()` (VR value/operator validation) and `PipelineRule.clean()` runs per-rule-type validators — malformed combos are rejected and the whole import rolls back. |
| 9 | Authorization / CSRF | Import views: `@login_required` + `@permission_required('dicom_handler.add_ruleset')` / `add_autosegmentationtemplate`. Standard POST form upload → Django CSRF middleware applies. Export views gated by the matching `view_*` permission. |
| 10 | Audit / logging | Log each import attempt: user, filename, size, result (created counts or validation errors) via `django` logger; never write uploaded bytes to disk. Filename used only for display/log after `os.path.basename` + slugify. |

Semantics decision: **import always creates new objects; it never updates or merges existing ones.** All-or-nothing: if any validation error exists, nothing is written and the full error list (JSON-path + message) is shown on the import page.

## 5. Clone design (RuleGroup)

- `POST /rulegroups/<uuid>/clone/` → view `rulegroup_clone` (permission `add_ruleset`).
- Within `transaction.atomic()`: copy `RuleGroup` (name + `" (copy)"` suffix, same associated template), then each `RuleSet` (preserving name, description, `rulset_order`, combination, template link), then each `Rule` (preserving order, tag, operator, value, combination). All IDs are fresh (model defaults handle this).
- Redirect to `rulegroup_detail` of the clone with a success message.
- Names are not unique-constrained anywhere in this tree, so no collision handling is needed (suffix is cosmetic).

## 6. UI changes

Buttons (existing visual language: plain anchor buttons with inline SVGs on rulegroup pages; `c-button` + Tailwind on template pages — extend `templates/cotton/button/index.html` with `download`, `upload`, `copy` icons if we want to use `c-button`):

| Page | New button | Target |
|------|-----------|--------|
| `template_list.html` | **Import Template (JSON)** (header, next to "Create New Template") | `template_import_json` |
| `template_detail.html` | **Export JSON** (header row, next to "Import XML Template" / "Edit Template") | `template_export_json/<id>` (GET) |
| `rulegroup_list.html` | **Import Rule Group (JSON)** (header) + per-row **Export** and **Clone** | `rulegroup_import_json`, `rulegroup_export_json/<id>`, `rulegroup_clone/<id>` (POST form) |
| `rulegroup_detail.html` | **Export JSON** + **Clone** (header row, next to "Edit Rule Group") | same as above |

New templates (modeled on the existing session-based `xml_template_wizard_*` flow, condensed to two steps):
- `templates/dicom_handler/rulegroup_import.html`
- `templates/dicom_handler/template_import.html`

Flow: **Step 1** upload (file input, `accept=".json"`) → server validates (section 4) → re-render page with a validation report (success summary: N rulesets, N rules, N structures; or red error list with JSON paths). **Step 2** confirm (parsed payload held in session, keyed by session-scoped token as in `xml_template_wizard`) → atomic save → redirect to the new object's detail page → success message. Import pages also show an "Export current" hint so users know the expected format.

New/changed files:
- `dicom_handler/serialization.py` (new): `JsonGuard` (size/depth/const checks), `validate_rulegroup_payload`, `validate_template_payload` (return list of `ImportIssue(path, message, severity)`), `export_rulegroup(rulegroup) -> str`, `export_template(template) -> str`, `import_rulegroup(payload) -> RuleGroup`, `import_template(payload, user) -> AutosegmentationTemplate`.
- `dicom_handler/views_import_export.py` (new): `rulegroup_export_json`, `rulegroup_import_json`, `rulegroup_clone`, `template_export_json`, `template_import_json`. (`views.py` is already 120 KB — keep it from growing.)
- `dicom_handler/forms.py`: `RuleGroupJsonImportForm`, `TemplateJsonImportForm` (FileField + extension/size validators + clean).
- `dicom_handler/urls.py`:
  - `rulegroups/import-json/` → `rulegroup_import_json`
  - `rulegroups/<uuid:rulegroup_id>/export-json/` → `rulegroup_export_json`
  - `rulegroups/<uuid:rulegroup_id>/clone/` → `rulegroup_clone`
  - `templates/import-json/` → `template_import_json`
  - `templates/<uuid:template_id>/export-json/` → `template_export_json`
- `templates/cotton/button/index.html`: add `download` / `upload` / `copy` icon branches (optional, if using `c-button`).
- Tests: `dicom_handler/tests/test_rulegroup_import_export.py`, `test_template_import_export.py`, `test_rulegroup_clone.py`, `test_malicious_json_import.py` (Django test client; seed `DICOMTagType` fixtures from `seed_data/dicom_dictionary.csv`).

## 7. Test plan

Functional (test client, DB fixtures):
- Export a rulegroup → assert JSON shape, version, ordering, tag references present.
- Round-trip import: export → import → new rulegroup with identical name/rules/combos/orders; UUIDs differ; associated template re-linked by name.
- Same for template (models/structures/properties round-trip; `roi_display_color` string integrity).
- Clone: counts preserved, order preserved, name suffixed, original untouched.
- Import with template present/absent → linked / null + warning.
- Import with one bad tag → whole file rejected, DB unchanged (atomicity).
- Import re-runs `Rule.clean()`: bad operator/VR combo from a hand-crafted JSON is rejected.

Malicious-input suite (parameterized):
- Depth bomb: `[` * 5000 → rejected **before** parse (assert no RecursionError, fast response).
- 10 MB file → rejected by size validator.
- `{"a": NaN}` / `Infinity` tokens → rejected.
- UTF-16 bytes, NUL bytes, latin-1 garbage → clean error message.
- Duplicate keys, array where object expected, string where int expected → schema errors with JSON paths.
- Unknown keys at every level; unknown `version`/`format`; empty file; `{}`; `[1,2,3]` (top-level non-object).
- Value over `max_length` (e.g. 300-char name) → rejected.
- Operator value not in `OperatorType.choices` → rejected.
- Filename like `../../../etc/passwd.json` → used for log/display only (assert no filesystem interaction).
- CSRF: import POST without token → 403 (framework behavior, include one test for regression).
- Permission: user without `add_ruleset` → 403.

## 8. Open decisions (need sign-off)

- **D1 — Pipeline in template export?** `AutosegmentationTemplate.additional_structures_pipeline` is a OneToOne into `rule_based_segmentation.SegmentationPipeline` with a recursive config tree (10 rule types, `BooleanExpressionNode` parent/child tree). Including it makes the template fully portable but adds the largest chunk of serialization code.
  - *Recommendation:* include it (Phase 3, separable); until then, template export/import works without pipelines and logs a warning ("this template has a linked pipeline; v1 import does not transfer it").
- **D2 — Import association UX**: auto-match template by name only (recommended, matches rulegroup behavior) vs. dropdown to pick the target template on the confirm step.
- **D3 — Overwrite option**: keep strict "always create new" (recommended) — no name-based matching/merge.
- **D4 — API vs pages**: server-rendered pages only (recommended; no new JSON API endpoints) vs. also expose programmatic `POST /api/...` import endpoints.

## 9. Phasing & effort estimate

| Phase | Contents | Est. |
|-------|----------|------|
| 1 | `JsonGuard` + rulegroup export/import (views, forms, 2 templates, urls) + tests incl. malicious suite | 1–2 d |
| 2 | RuleGroup clone (view + buttons) + tests | 0.5 d |
| 3 | Template export/import (models/structures/properties) + tests | 1 d |
| 4 (D1) | Pipeline subtree in template export/import + tests | 1–2 d |
| 5 | Polish: messages, empty states, docs/help-center note, manual QA | 0.5 d |

Implementation notes:
- Keep the existing `rulset_order` spelling (renaming would need migrations + code churn).
- `RuleGroupForm`/`RuleSetForm`/`RuleForm` in `forms.py` stay untouched; import does not reuse ModelForms (payload is already validated; ModelForms would re-introduce hidden flexibility).
- Export endpoints are GET (download); the browser can trigger them directly from an anchor button.
- Follow the existing precedent in `xml_template_views.py` (session-staged parsed data + `transaction.atomic` save step) so the import UX feels familiar.
