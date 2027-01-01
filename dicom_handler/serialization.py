"""JSON (de)serialization for AutosegmentationTemplate and RuleGroup import/export.

Exports:
- ``export_rulegroup(rulegroup) -> str``  (RuleGroup + RuleSets + Rules)
- ``export_template(template) -> str``    (Template + Models + Structures
                                           + StructureProperties + the linked
                                           additional-structures pipeline)

Imports (always create-new, all-or-nothing, inside ``transaction.atomic``):
- ``import_rulegroup(envelope, user) -> RuleGroup``
- ``import_template(envelope, user) -> AutosegmentationTemplate``

Security model (``JsonGuard``):
- strict file-size caps per payload kind
- UTF-8(-sig) decode with NUL-byte rejection
- string-aware nesting-depth pre-scan (rejects recursion bombs *before*
  ``json.loads`` parses)
- ``parse_constant`` hook rejecting NaN/Infinity (not valid JSON)
- total node-count cap (post-parse)
- strict allow-list schema validation: exact key sets, exact JSON types,
  length caps matching model ``max_length``, enum membership, and
  referential checks (DICOM tag must exist; missing associated template is
  a warning, not an error)

The pipeline subtree is (de)serialized through the canonical
``rule_based_segmentation.utils.pipeline_persistence`` helpers
(``pipeline_data_from_pipeline`` / ``save_pipeline_from_dict``) so imports
always go through the same validation as the pipeline builder UI.
"""

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from django.db import transaction
from django.core.exceptions import ValidationError

from .models import (
    AutosegmentationModel,
    AutosegmentationStructure,
    AutosegmentationTemplate,
    DICOMTagType,
    OperatorType,
    Rule,
    RuleCombinationType,
    RuleGroup,
    RuleSet,
    RTROIInterpretedTypeChoices,
    StructureProperties,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

RULEGROUP_FORMAT = "draw-client-ruleset"
TEMPLATE_FORMAT = "draw-client-template"
FORMAT_VERSION = 1
SOURCE_LABEL = "draw-client-2.0"

MAX_RULEGROUP_BYTES = 512 * 1024      # 512 KB
MAX_TEMPLATE_BYTES = 2 * 1024 * 1024  # 2 MB (pipelines can be verbose)
MAX_NESTING_DEPTH = 12
MAX_TOTAL_NODES = 100_000

# JSON types that are accepted for "scalar" values
_BOOL = bool
_INT = int
_FLOAT = float
_STR = str


class JsonImportError(Exception):
    """Raised when a file cannot even be parsed as an envelope (no DB involved)."""


@dataclass
class ImportIssue:
    """One validation finding. severity: 'error' blocks import, 'warning' does not."""

    path: str
    message: str
    severity: str = "error"

    def __str__(self):
        return f"{self.path}: {self.message}"


# ---------------------------------------------------------------------------
# JsonGuard: raw-bytes -> validated envelope dict
# ---------------------------------------------------------------------------

def _reject_json_constant(name):
    raise ValueError(f"'{name}' is not valid JSON (NaN/Infinity are rejected)")


def _max_nesting_depth(text, limit):
    """String-aware single pass that returns the nesting depth or None if
    ``limit`` is exceeded. Returns before ``json.loads`` ever runs, so deep
    nesting cannot consume the Python recursion stack."""
    depth = 0
    in_string = False
    escape = False
    for ch in text:
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > limit:
                return None
        elif ch in "}]":
            depth -= 1
    if in_string:
        raise JsonImportError("Unterminated string: malformed JSON file.")
    return depth


def _count_nodes(value, limit):
    count = 0
    stack = [value]
    while stack:
        item = stack.pop()
        count += 1
        if count > limit:
            raise JsonImportError(
                f"JSON file contains too many elements (limit {limit})."
            )
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return count


def _load_envelope(raw, kind):
    """Parse raw bytes into a dict, enforcing size/depth/shape. Returns the
    payload dict (top-level object). Raises ``JsonImportError`` on any
    malformed or malicious input."""
    max_bytes = MAX_RULEGROUP_BYTES if kind == "rulegroup" else MAX_TEMPLATE_BYTES
    expected_format = RULEGROUP_FORMAT if kind == "rulegroup" else TEMPLATE_FORMAT

    if len(raw) > max_bytes:
        raise JsonImportError(
            f"File too large ({len(raw):,} bytes); the limit for this import "
            f"is {max_bytes:,} bytes."
        )

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise JsonImportError("File is not valid UTF-8 text.")

    if "\x00" in text:
        raise JsonImportError("File contains null bytes; rejecting.")
    text = text.strip()
    if not text:
        raise JsonImportError("File is empty.")

    depth = _max_nesting_depth(text, MAX_NESTING_DEPTH)
    if depth is None:
        raise JsonImportError(
            f"JSON nesting too deep (limit {MAX_NESTING_DEPTH} levels)."
        )

    try:
        payload = json.loads(text, parse_constant=_reject_json_constant)
    except json.JSONDecodeError as exc:
        raise JsonImportError(f"Invalid JSON: {exc}")
    except ValueError as exc:
        raise JsonImportError(f"Invalid JSON: {exc}")

    if not isinstance(payload, dict):
        raise JsonImportError("Top level must be a JSON object.")

    _count_nodes(payload, MAX_TOTAL_NODES)

    fmt = payload.get("format")
    if fmt != expected_format:
        raise JsonImportError(
            f"Unrecognized file type (format '{fmt}'); expected '{expected_format}'."
        )
    version = payload.get("version")
    if version != FORMAT_VERSION:
        raise JsonImportError(
            f"Unsupported file version '{version}'; this import supports version {FORMAT_VERSION}."
        )
    return payload


def guard_load(raw, kind):
    """Public entry point: raw bytes -> validated envelope dict."""
    return _load_envelope(raw, kind)


# ---------------------------------------------------------------------------
# Strict schema helpers
# ---------------------------------------------------------------------------

class _Checker:
    """Accumulates ImportIssue entries while walking a payload strictly."""

    def __init__(self):
        self.issues = []

    def error(self, path, message):
        self.issues.append(ImportIssue(path, message))

    def warning(self, path, message):
        self.issues.append(ImportIssue(path, message, severity="warning"))

    def is_object(self, value, path):
        if isinstance(value, dict):
            return True
        self.error(path, "must be a JSON object.")
        return False

    def is_list(self, value, path, allow_empty=True):
        if isinstance(value, list):
            if not allow_empty and not value:
                self.error(path, "must not be empty.")
            return True
        self.error(path, "must be a JSON array.")
        return False

    def strict_keys(self, obj, path, allowed):
        """Reject unknown keys; returns True if the object may continue."""
        unknown = set(obj) - allowed
        if unknown:
            self.error(path, f"unknown key(s): {', '.join(sorted(unknown))}.")
            return False
        return True

    def req_str(self, obj, key, path, max_len, allow_empty=True):
        value = obj.get(key)
        if value is None and key not in obj:
            self.error(f"{path}.{key}", "missing required field.")
            return None
        if not isinstance(value, _STR):
            self.error(f"{path}.{key}", "must be a string.")
            return None
        if len(value) > max_len:
            self.error(f"{path}.{key}", f"too long ({len(value)} > {max_len} characters).")
            return None
        if not allow_empty and not value.strip():
            self.error(f"{path}.{key}", "must not be empty.")
            return None
        return value

    def opt_str(self, obj, key, path, max_len):
        if key not in obj:
            return ""
        value = obj.get(key)
        if not isinstance(value, _STR):
            self.error(f"{path}.{key}", "must be a string or omitted.")
            return None
        if len(value) > max_len:
            self.error(f"{path}.{key}", f"too long ({len(value)} > {max_len} characters).")
            return None
        return value

    def opt_or_null_str(self, obj, key, path, max_len):
        """String-or-null field (e.g. associated template)."""
        if key not in obj:
            return None
        value = obj.get(key)
        if value is None:
            return None
        if not isinstance(value, _STR):
            self.error(f"{path}.{key}", "must be a string or null.")
            return None
        if len(value) > max_len:
            self.error(f"{path}.{key}", f"too long ({len(value)} > {max_len} characters).")
            return None
        return value

    def req_int(self, obj, key, path, minimum=1):
        value = obj.get(key)
        if value is None and key not in obj:
            self.error(f"{path}.{key}", "missing required field.")
            return None
        if isinstance(value, _BOOL) or not isinstance(value, _INT):
            self.error(f"{path}.{key}", "must be an integer.")
            return None
        if value < minimum:
            self.error(f"{path}.{key}", f"must be >= {minimum}.")
            return None
        return value

    def opt_int_or_null(self, obj, key, path, minimum=None):
        if key not in obj:
            return None
        value = obj.get(key)
        if value is None:
            return None
        if isinstance(value, _BOOL) or not isinstance(value, _INT):
            self.error(f"{path}.{key}", "must be an integer or null.")
            return None
        if minimum is not None and value < minimum:
            self.error(f"{path}.{key}", f"must be >= {minimum}.")
            return None
        return value

    def req_bool(self, obj, key, path):
        value = obj.get(key)
        if value is None and key not in obj:
            self.error(f"{path}.{key}", "missing required field.")
            return None
        if not isinstance(value, _BOOL):
            self.error(f"{path}.{key}", "must be a boolean.")
            return None
        return value

    def opt_num_or_null(self, obj, key, path):
        """Optional number-or-null (FloatField-compatible)."""
        if key not in obj:
            return None
        value = obj.get(key)
        if value is None:
            return None
        if isinstance(value, _BOOL) or not isinstance(value, (_INT, _FLOAT)):
            self.error(f"{path}.{key}", "must be a number or null.")
            return None
        return value

    def req_enum(self, obj, key, path, allowed_values, display="one of: "):
        value = obj.get(key)
        if value is None and key not in obj:
            self.error(f"{path}.{key}", "missing required field.")
            return None
        if not isinstance(value, _STR) or value not in allowed_values:
            allowed = ", ".join(sorted(allowed_values))
            self.error(f"{path}.{key}", f"must be {display}{allowed}.")
            return None
        return value


# ---------------------------------------------------------------------------
# RuleGroup validation
# ---------------------------------------------------------------------------

def resolve_dicom_tag(tag_id, tag_name):
    """Find the local DICOMTagType for an exported tag reference.

    Prefers an exact match on both id and name; falls back to id alone, then
    name alone. Always ordered deterministically."""
    if tag_id and tag_name:
        tag = (
            DICOMTagType.objects.filter(tag_id=tag_id, tag_name__iexact=tag_name)
            .order_by("created_at", "id")
            .first()
        )
        if tag:
            return tag
    if tag_id:
        return (
            DICOMTagType.objects.filter(tag_id=tag_id)
            .order_by("created_at", "id")
            .first()
        )
    if tag_name:
        return (
            DICOMTagType.objects.filter(tag_name__iexact=tag_name)
            .order_by("created_at", "id")
            .first()
        )
    return None


def resolve_template_by_name(name):
    """Auto-match an associated template by exact name (D2: automatch)."""
    if not name:
        return None
    return (
        AutosegmentationTemplate.objects.filter(template_name__iexact=name)
        .order_by("created_at")
        .first()
    )


def _check_envelope_meta(payload, checker):
    """The exported_at / source fields are informational; type-check them."""
    for key in ("exported_at", "source"):
        if key in payload and payload[key] is not None and not isinstance(payload[key], _STR):
            checker.error(f"$.{key}", "must be a string or omitted.")


def _validate_rulegroup_payload(envelope):
    checker = _Checker()
    payload = envelope

    unknown = set(payload) - {"format", "version", "exported_at", "source", "rulegroup", "rulesets"}
    if unknown:
        checker.error("$", f"unknown top-level key(s): {', '.join(sorted(unknown))}.")
    _check_envelope_meta(payload, checker)

    rg = payload.get("rulegroup")
    if not checker.is_object(rg, "rulegroup"):
        return checker.issues
    if not checker.strict_keys(rg, "rulegroup", {"name", "associated_template"}):
        return checker.issues
    checker.req_str(rg, "name", "rulegroup", 256, allow_empty=False)
    rg_template_name = checker.opt_or_null_str(rg, "associated_template", "rulegroup", 256)
    if rg_template_name and not resolve_template_by_name(rg_template_name):
        checker.warning(
            "rulegroup.associated_template",
            f"template '{rg_template_name}' not found locally; the imported "
            "rule group will be created without an associated template.",
        )

    rulesets = payload.get("rulesets")
    if not checker.is_list(rulesets, "rulesets"):  # empty allowed: RG can start with no rulesets
        return checker.issues

    for i, rs in enumerate(rulesets):
        p = f"rulesets[{i}]"
        if not checker.is_object(rs, p):
            continue
        if not checker.strict_keys(
            rs, p, {"name", "description", "order", "combination", "associated_template", "rules"}
        ):
            continue
        checker.req_str(rs, "name", p, 256, allow_empty=False)
        checker.opt_str(rs, "description", p, 256)
        checker.req_int(rs, "order", p)
        checker.req_enum(
            rs, "combination", p, set(RuleCombinationType.values), display="AND or OR."
        )
        rs_template_name = checker.opt_or_null_str(rs, "associated_template", p, 256)
        if rs_template_name and not resolve_template_by_name(rs_template_name):
            checker.warning(
                f"{p}.associated_template",
                f"template '{rs_template_name}' not found locally; will import as null.",
            )

        rules = rs.get("rules")
        if not checker.is_list(rules, f"{p}.rules"):
            continue
        for j, rule in enumerate(rules):
            rp = f"{p}.rules[{j}]"
            if not checker.is_object(rule, rp):
                continue
            if not checker.strict_keys(
                rule, rp, {"order", "combination", "operator", "value", "tag"}
            ):
                continue
            order = checker.req_int(rule, "order", rp)
            combination = checker.req_enum(
                rule, "combination", rp, set(RuleCombinationType.values), display="AND or OR."
            )
            operator = checker.req_enum(
                rule, "operator", rp, set(OperatorType.values), display="a valid operator."
            )
            value = checker.req_str(rule, "value", rp, 256, allow_empty=False)

            tag = rule.get("tag")
            tag_id = None
            tag_name = None
            if tag is None:
                checker.error(f"{rp}.tag", "missing required field.")
            elif not checker.is_object(tag, f"{rp}.tag"):
                pass
            else:
                if not checker.strict_keys(tag, f"{rp}.tag", {"tag_id", "tag_name"}):
                    pass
                tag_id = checker.opt_or_null_str(tag, "tag_id", f"{rp}.tag", 256)
                tag_name = checker.opt_or_null_str(tag, "tag_name", f"{rp}.tag", 256)
                if not tag_id and not tag_name:
                    checker.error(f"{rp}.tag", "must provide tag_id and/or tag_name.")

            # Referential + VR validation (dry run through the model's own clean)
            if operator and value and (tag_id or tag_name):
                tag_obj = resolve_dicom_tag(tag_id, tag_name)
                if tag_obj is None:
                    checker.error(
                        f"{rp}.tag",
                        f"DICOM tag ({tag_id or tag_name}) does not exist in the local "
                        "DICOM tag dictionary; the whole import is blocked.",
                    )
                else:
                    try:
                        dry = Rule(
                            rule_order=order or 1,
                            dicom_tag_type=tag_obj,
                            operator_type=operator,
                            tag_value_to_evaluate=value,
                            rule_combination_type=combination or "AND",
                        )
                        dry.clean()
                    except ValidationError as exc:
                        for field, msgs in (exc.message_dict or exc.messages_dict or {}).items():
                            if isinstance(msgs, (list, tuple)):
                                for m in msgs:
                                    checker.error(f"{rp}.{field}", m)
                            else:
                                checker.error(f"{rp}.{field}", msgs)
                    except Exception as exc:  # defensive: never crash the upload
                        checker.error(rp, f"rule validation failed: {exc}")

    return checker.issues


# ---------------------------------------------------------------------------
# Pipeline subtree validation (structural; save-time re-validates canonically)
# ---------------------------------------------------------------------------

_PIPELINE_RULE_KEYS = {"rule_type", "name", "output_action", "output_color", "output_roi_type", "config"}
_RULE_TYPES = {
    "BOOLEAN", "INTENSITY", "MARGIN", "CROP", "CLEANUP", "RING", "OVERLAP",
    "EXPAND_SUBTRACT", "AVOID_MARGIN", "LATTICE_SPHERE", "LATTICE_RODS", "EMPTY",
}
_OUTPUT_ACTIONS = {"CREATE_NEW", "REPLACE_EXISTING", "INTERMEDIATE"}
_BOOL_OPERATIONS = {"UNION", "INTERSECTION", "SUBTRACT", "XOR"}

_PER_TYPE_LIST_KEYS = {
    "INTENSITY": {"ranges"},
    "CROP": {"boundaries"},
    "OVERLAP": {"others"},
    "EXPAND_SUBTRACT": {"others"},
}
_PER_TYPE_INT_KEYS = {
    "CLEANUP": {"iterations", "n"},
    "LATTICE_SPHERE": {"optimize_seed", "optimize_coarse", "optimize_fine"},
    "LATTICE_RODS": {"z_start", "z_end"},
}
_PER_TYPE_BOOL_KEYS = {
    "CLEANUP": {"fully_connected"},
    "LATTICE_SPHERE": {"create_voids", "optimize_high_spheres"},
    "LATTICE_RODS": {"create_inverse"},
}


def _check_boolean_node(node, path, checker, depth=0):
    if depth > MAX_NESTING_DEPTH:
        checker.error(path, "boolean expression nested too deep.")
        return
    if not isinstance(node, dict):
        checker.error(path, "boolean node must be an object.")
        return
    if "operation" in node:
        extra = set(node) - {"operation", "operands"}
        if extra:
            checker.error(path, f"unknown key(s): {', '.join(sorted(extra))}.")
        op = node.get("operation")
        if not isinstance(op, _STR) or op not in _BOOL_OPERATIONS:
            checker.error(f"{path}.operation", "must be one of UNION, INTERSECTION, SUBTRACT, XOR.")
            return
        operands = node.get("operands")
        if not isinstance(operands, list) or not operands:
            checker.error(f"{path}.operands", "must be a non-empty array.")
            return
        for k, child in enumerate(operands):
            _check_boolean_node(child, f"{path}.operands[{k}]", checker, depth + 1)
    elif "name" in node:
        if set(node) - {"name"}:
            checker.error(path, "unknown key(s): " + ", ".join(sorted(set(node) - {"name"})) + ".")
        name = node.get("name")
        if not isinstance(name, _STR) or not name.strip() or len(name) > 256:
            checker.error(f"{path}.name", "must be a non-empty string (<= 256 chars).")
    else:
        checker.error(path, "boolean node must contain 'operation' (with operands) or 'name'.")


def _check_pipeline_rule(rule, path, checker):
    if not isinstance(rule, dict):
        checker.error(path, "rule must be an object.")
        return
    if not checker.strict_keys(rule, path, _PIPELINE_RULE_KEYS):
        return
    rule_type = checker.req_enum(rule, "rule_type", path, set(_RULE_TYPES), display="a known rule type.")
    checker.req_str(rule, "name", path, 54, allow_empty=False)
    checker.req_enum(rule, "output_action", path, _OUTPUT_ACTIONS, display="a known output action.")
    color = rule.get("output_color")
    if color is not None and (not isinstance(color, _STR) or len(color) > 32):
        checker.error(f"{path}.output_color", "must be a short color string (e.g. '#FF0000').")
    roi_type = rule.get("output_roi_type", "ORGAN")
    if roi_type is not None and (not isinstance(roi_type, _STR) or len(roi_type) > 32):
        checker.error(f"{path}.output_roi_type", "must be a short ROI type string.")

    config = rule.get("config")
    if not isinstance(config, dict):
        checker.error(f"{path}.config", "must be an object.")
        return

    if rule_type == "BOOLEAN":
        if set(config) & _PIPELINE_RULE_KEYS:
            checker.error(f"{path}.config", "unexpected keys.")
        _check_boolean_node(config, f"{path}.config", checker)
        return

    allowed = set()
    if rule_type == "INTENSITY":
        allowed = {"seed_type", "seed_roi", "boundary_roi", "modality_hint", "ranges"}
    elif rule_type == "MARGIN":
        allowed = {"variant", "source", "margin_mm", "margin_x_mm", "margin_y_mm", "margin_z_mm",
                   "kernel_type", "margin_l_mm", "margin_r_mm", "margin_a_mm",
                   "margin_p_mm", "margin_h_mm", "margin_f_mm"}
    elif rule_type == "CROP":
        allowed = {"source", "boundaries", "margin_l_mm", "margin_r_mm", "margin_a_mm",
                   "margin_p_mm", "margin_h_mm", "margin_f_mm"}
    elif rule_type == "CLEANUP":
        allowed = {"operation", "source", "smoothing_mm", "iterations", "min_size_mm3",
                   "fully_connected", "sigma_mm", "threshold", "n", "gap_size_mm",
                   "protrusion_size_mm"}
    elif rule_type == "RING":
        allowed = {"variant", "source", "thickness_mm", "thickness_x_mm", "thickness_y_mm",
                   "thickness_z_mm", "kernel_type", "thickness_l_mm", "thickness_r_mm",
                   "thickness_a_mm", "thickness_p_mm", "thickness_h_mm", "thickness_f_mm"}
    elif rule_type == "OVERLAP":
        allowed = {"source", "others"}
    elif rule_type == "EXPAND_SUBTRACT":
        allowed = {"variant", "source", "others", "subtract", "distance_mm", "distance_x_mm",
                   "distance_y_mm", "distance_z_mm", "kernel_type", "distance_l_mm",
                   "distance_r_mm", "distance_a_mm", "distance_p_mm", "distance_h_mm",
                   "distance_f_mm"}
    elif rule_type == "AVOID_MARGIN":
        allowed = {"variant", "source", "avoid", "margin_mm", "margin_x_mm", "margin_y_mm",
                   "margin_z_mm", "kernel_type", "margin_l_mm", "margin_r_mm", "margin_a_mm",
                   "margin_p_mm", "margin_h_mm", "margin_f_mm"}
    elif rule_type == "LATTICE_SPHERE":
        allowed = {"source", "pattern", "radius_mm", "spacing_mm", "x_shift_mm", "y_shift_mm",
                   "lateral_spacing_factor", "full_sphere_pct", "create_voids",
                   "optimize_high_spheres", "optimize_seed", "optimize_coarse",
                   "optimize_fine"}
    elif rule_type == "LATTICE_RODS":
        allowed = {"source", "radius_mm", "spacing_x_mm", "spacing_y_mm", "offset_x_mm",
                   "offset_y_mm", "tilt_x_deg", "tilt_y_deg", "center_x_mm", "center_y_mm",
                   "z_start", "z_end", "create_inverse"}
    # EMPTY: no config keys allowed

    unknown = set(config) - allowed
    if unknown:
        checker.error(f"{path}.config", f"unknown key(s) for {rule_type}: {', '.join(sorted(unknown))}.")
        return

    for key, value in config.items():
        kp = f"{path}.config.{key}"
        if rule_type in _PER_TYPE_LIST_KEYS and key in _PER_TYPE_LIST_KEYS[rule_type]:
            if not isinstance(value, list):
                checker.error(kp, "must be an array.")
                continue
            if key == "ranges":
                for k, rng in enumerate(value):
                    rp = f"{kp}[{k}]"
                    if not isinstance(rng, dict):
                        checker.error(rp, "range must be an object with min/max.")
                        continue
                    if set(rng) - {"min", "max"}:
                        checker.error(rp, f"unknown key(s): {', '.join(sorted(set(rng) - {'min', 'max'}))}.")
                    for mk in ("min", "max"):
                        mv = rng.get(mk)
                        if isinstance(mv, _BOOL) or not isinstance(mv, (_INT, _FLOAT)):
                            checker.error(f"{rp}.{mk}", "must be a number.")
            else:  # boundaries / others: array of strings
                for k, item in enumerate(value):
                    if not isinstance(item, _STR) or len(item) > 256:
                        checker.error(f"{kp}[{k}]", "must be a string (<= 256 chars).")
        elif key in _PER_TYPE_INT_KEYS.get(rule_type, set()):
            if value is not None and (isinstance(value, _BOOL) or not isinstance(value, _INT)):
                checker.error(kp, "must be an integer or null.")
        elif key in _PER_TYPE_BOOL_KEYS.get(rule_type, set()):
            if value is not None and not isinstance(value, _BOOL):
                checker.error(kp, "must be a boolean or null.")
        elif key.endswith("_mm") or key.endswith("_mm3") or key.endswith("_deg") or key.endswith("_pct"):
            if value is not None and (isinstance(value, _BOOL) or not isinstance(value, (_INT, _FLOAT))):
                checker.error(kp, "must be a number or null.")
        else:
            if value is not None and not isinstance(value, _STR):
                checker.error(kp, "must be a string or null.")


def _validate_rgb_color(value, path, checker):
    """Color must be 'R\\G\\B' with integers 0-255 (mirrors StructurePropertiesForm)."""
    parts = value.split("\\")
    if len(parts) != 3:
        checker.error(path, "color must have exactly 3 RGB values separated by backslashes (e.g. 255\\0\\0).")
        return
    for part in parts:
        try:
            v = int(part.strip())
        except ValueError:
            checker.error(path, f"color part '{part.strip()}' must be an integer.")
            return
        if v < 0 or v > 255:
            checker.error(path, f"RGB value {v} must be between 0 and 255.")
            return


def _validate_pipeline_payload(pipeline, checker):
    if pipeline is None:
        return
    if not checker.is_object(pipeline, "pipeline"):
        return
    if not checker.strict_keys(
        pipeline, "pipeline", {"name", "description", "is_public", "structures", "rules"}
    ):
        return
    checker.req_str(pipeline, "name", "pipeline", 256, allow_empty=False)
    checker.opt_str(pipeline, "description", "pipeline", 4096)
    checker.req_bool(pipeline, "is_public", "pipeline")
    structures = pipeline.get("structures")
    if not checker.is_list(structures, "pipeline.structures"):
        return
    for i, s in enumerate(structures):
        sp = f"pipeline.structures[{i}]"
        if not isinstance(s, dict):
            checker.error(sp, "must be an object.")
            continue
        if set(s) - {"name", "color", "roi_type"}:
            checker.error(sp, f"unknown key(s): {', '.join(sorted(set(s) - {'name', 'color', 'roi_type'}))}.")
        for key in ("name", "color", "roi_type"):
            if key in s and s[key] is not None and (not isinstance(s[key], _STR) or len(s[key]) > 256):
                checker.error(f"{sp}.{key}", "must be a string (<= 256 chars).")
    rules = pipeline.get("rules")
    if not checker.is_list(rules, "pipeline.rules"):
        return
    for i, rule in enumerate(rules):
        _check_pipeline_rule(rule, f"pipeline.rules[{i}]", checker)


# ---------------------------------------------------------------------------
# Template validation
# ---------------------------------------------------------------------------

def _validate_template_payload(envelope):
    checker = _Checker()

    unknown = set(envelope) - {"format", "version", "exported_at", "source", "template", "models", "pipeline"}
    if unknown:
        checker.error("$", f"unknown top-level key(s): {', '.join(sorted(unknown))}.")
    _check_envelope_meta(envelope, checker)

    tpl = envelope.get("template")
    if not checker.is_object(tpl, "template"):
        return checker.issues
    if not checker.strict_keys(tpl, "template", {"name", "description"}):
        return checker.issues
    checker.req_str(tpl, "name", "template", 256, allow_empty=False)
    checker.opt_str(tpl, "description", "template", 256)

    models = envelope.get("models")
    if not checker.is_list(models, "models"):
        return checker.issues

    for i, m in enumerate(models):
        mp = f"models[{i}]"
        if not checker.is_object(m, mp):
            continue
        if not checker.strict_keys(
            m, mp, {"model_id", "name", "config", "trainer_name", "postprocess", "structures"}
        ):
            continue
        checker.opt_int_or_null(m, "model_id", mp, minimum=0)
        checker.req_str(m, "name", mp, 256, allow_empty=False)
        checker.req_str(m, "config", mp, 256)
        checker.req_str(m, "trainer_name", mp, 256)
        checker.req_str(m, "postprocess", mp, 256)

        structures = m.get("structures")
        if not checker.is_list(structures, f"{mp}.structures"):
            continue
        for j, s in enumerate(structures):
            sp = f"{mp}.structures[{j}]"
            if not checker.is_object(s, sp):
                continue
            if not checker.strict_keys(s, sp, {"map_id", "name", "properties"}):
                continue
            checker.opt_int_or_null(s, "map_id", sp, minimum=0)
            checker.req_str(s, "name", sp, 256, allow_empty=False)

            props = s.get("properties")
            if props is None:
                continue
            if not checker.is_object(props, f"{sp}.properties"):
                continue
            if not checker.strict_keys(
                props, f"{sp}.properties",
                {"roi_label", "rt_roi_interpreted_type", "roi_display_color"},
            ):
                continue
            checker.opt_or_null_str(props, "roi_label", f"{sp}.properties", 54)
            rt_type = props.get("rt_roi_interpreted_type")
            if rt_type is not None:
                if (
                    not isinstance(rt_type, _STR)
                    or rt_type not in set(RTROIInterpretedTypeChoices.values)
                ):
                    checker.error(
                        f"{sp}.properties.rt_roi_interpreted_type",
                        f"must be one of: {', '.join(sorted(RTROIInterpretedTypeChoices.values))}.",
                    )
            checker.opt_or_null_str(props, "roi_display_color", f"{sp}.properties", 256)
            color = props.get("roi_display_color")
            if color:
                _validate_rgb_color(color, f"{sp}.properties.roi_display_color", checker)

    _validate_pipeline_payload(envelope.get("pipeline"), checker)
    return checker.issues


def validate_rulegroup(envelope):
    """Full validation of a rulegroup envelope. Returns list[ImportIssue]."""
    return _validate_rulegroup_payload(envelope)


def validate_template(envelope):
    """Full validation of a template envelope. Returns list[ImportIssue]."""
    return _validate_template_payload(envelope)


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _now():
    return datetime.now(timezone.utc).isoformat()


def export_rulegroup(rulegroup):
    """Serialize a RuleGroup (with rulesets + rules) to a JSON string."""
    associated = rulegroup.associated_autosegmentation_template
    rulesets = []
    for rs in RuleSet.objects.filter(rulegroup=rulegroup).order_by("rulset_order"):
        rs_associated = rs.associated_autosegmentation_template
        rules = []
        for rule in Rule.objects.filter(ruleset=rs).select_related("dicom_tag_type").order_by("rule_order"):
            tag = rule.dicom_tag_type
            rules.append({
                "order": rule.rule_order,
                "combination": rule.rule_combination_type,
                "operator": rule.operator_type,
                "value": rule.tag_value_to_evaluate,
                "tag": {
                    "tag_id": tag.tag_id,
                    "tag_name": tag.tag_name,
                } if tag else None,
            })
        rulesets.append({
            "name": rs.ruleset_name,
            "description": rs.ruleset_description,
            "order": rs.rulset_order,
            "combination": rs.ruleset_combination_type,
            "associated_template": rs_associated.template_name if rs_associated else None,
            "rules": rules,
        })
    payload = {
        "format": RULEGROUP_FORMAT,
        "version": FORMAT_VERSION,
        "exported_at": _now(),
        "source": SOURCE_LABEL,
        "rulegroup": {
            "name": rulegroup.rulegroup_name,
            "associated_template": associated.template_name if associated else None,
        },
        "rulesets": rulesets,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def export_template(template):
    """Serialize an AutosegmentationTemplate (models, structures, properties,
    and the linked additional-structures pipeline) to a JSON string."""
    models = []
    for model in AutosegmentationModel.objects.filter(
        autosegmentation_template_name=template
    ).prefetch_related(
        "autosegmentationstructure_set",
        "autosegmentationstructure_set__structureproperties",
    ).order_by("id"):
        structures = []
        for structure in model.autosegmentationstructure_set.all():
            props_obj = None
            props = getattr(structure, "structureproperties", None)
            if props is not None:
                props_obj = {
                    "roi_label": props.roi_label,
                    "rt_roi_interpreted_type": props.rt_roi_interpreted_type,
                    "roi_display_color": props.roi_display_color,
                }
            structures.append({
                "map_id": structure.map_id,
                "name": structure.name,
                "properties": props_obj,
            })
        models.append({
            "model_id": model.model_id,
            "name": model.name,
            "config": model.config,
            "trainer_name": model.trainer_name,
            "postprocess": model.postprocess,
            "structures": structures,
        })

    pipeline = None
    linked = getattr(template, "additional_structures_pipeline", None)
    if linked is not None:
        from rule_based_segmentation.utils.pipeline_persistence import (
            pipeline_data_from_pipeline,
        )

        data = pipeline_data_from_pipeline(linked)
        pipeline = {
            "name": linked.name,
            "description": linked.description or "",
            "is_public": linked.is_public,
            "structures": data.get("structures", []),
            "rules": data.get("rules", []),
        }

    payload = {
        "format": TEMPLATE_FORMAT,
        "version": FORMAT_VERSION,
        "exported_at": _now(),
        "source": SOURCE_LABEL,
        "template": {
            "name": template.template_name,
            "description": template.template_description,
        },
        "models": models,
        "pipeline": pipeline,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Import (always create-new; validated payloads assumed, atomic)
# ---------------------------------------------------------------------------

def import_rulegroup(envelope, user=None):
    """Create a new RuleGroup tree from a validated envelope.

    Returns the new RuleGroup. Raises ValueError/ValidationError on failure
    (the caller rolls back)."""
    associated_name = envelope["rulegroup"].get("associated_template")
    associated = resolve_template_by_name(associated_name)

    with transaction.atomic():
        rulegroup = RuleGroup.objects.create(
            rulegroup_name=envelope["rulegroup"]["name"],
            associated_autosegmentation_template=associated,
        )
        for rs_data in envelope.get("rulesets", []):
            rs_associated_name = rs_data.get("associated_template")
            rs_associated = resolve_template_by_name(rs_associated_name)
            ruleset = RuleSet.objects.create(
                rulegroup=rulegroup,
                ruleset_name=rs_data["name"],
                ruleset_description=rs_data.get("description", ""),
                rulset_order=rs_data["order"],
                ruleset_combination_type=rs_data.get("combination", "AND"),
                associated_autosegmentation_template=rs_associated,
            )
            for rule_data in rs_data.get("rules", []):
                tag_ref = rule_data.get("tag") or {}
                tag = resolve_dicom_tag(
                    tag_ref.get("tag_id"), tag_ref.get("tag_name")
                )
                if tag is None:
                    raise ValueError(
                        f"DICOM tag not found: {tag_ref.get('tag_id') or tag_ref.get('tag_name')}"
                    )
                rule = Rule(
                    ruleset=ruleset,
                    rule_order=rule_data.get("order", 1),
                    dicom_tag_type=tag,
                    operator_type=rule_data["operator"],
                    tag_value_to_evaluate=rule_data["value"],
                    rule_combination_type=rule_data.get("combination", "AND"),
                )
                rule.save()  # runs Rule.clean() VR validation

    logger.info(
        "Imported rulegroup '%s' (%d rulesets) by %s",
        rulegroup.rulegroup_name,
        len(envelope.get("rulesets", [])),
        getattr(user, "username", "unknown"),
    )
    return rulegroup


def import_template(envelope, user=None):
    """Create a new AutosegmentationTemplate tree from a validated envelope.

    The linked pipeline (if present) is saved through the canonical
    ``save_pipeline_from_dict`` with the fixed template pipeline conventions."""
    from .utils.template_pipeline import template_pipeline_name

    with transaction.atomic():
        template = AutosegmentationTemplate.objects.create(
            template_name=envelope["template"]["name"],
            template_description=envelope["template"].get("description", ""),
        )

        for model_data in envelope.get("models", []):
            model = AutosegmentationModel.objects.create(
                autosegmentation_template_name=template,
                model_id=model_data.get("model_id"),
                name=model_data["name"],
                config=model_data.get("config", ""),
                trainer_name=model_data.get("trainer_name", ""),
                postprocess=model_data.get("postprocess", ""),
            )
            for structure_data in model_data.get("structures", []):
                structure = AutosegmentationStructure.objects.create(
                    autosegmentation_model=model,
                    map_id=structure_data.get("map_id"),
                    name=structure_data["name"],
                )
                props = structure_data.get("properties")
                if props:
                    StructureProperties.objects.create(
                        autosegmentation_structure=structure,
                        roi_label=props.get("roi_label"),
                        rt_roi_interpreted_type=props.get("rt_roi_interpreted_type"),
                        roi_display_color=props.get("roi_display_color"),
                    )

        pipeline_data = envelope.get("pipeline")
        if pipeline_data:
            from rule_based_segmentation.utils.pipeline_persistence import (
                save_pipeline_from_dict,
            )

            pipe = dict(pipeline_data)
            # Enforce the fixed convention (same as template_pipeline_save).
            pipe["name"] = template_pipeline_name(template)
            pipe["is_public"] = False
            pipeline = save_pipeline_from_dict(pipe, user)
            pipeline.is_public = False
            pipeline.is_active = True
            pipeline.save(update_fields=["is_public", "is_active"])
            template.additional_structures_pipeline = pipeline
            template.save(update_fields=["additional_structures_pipeline"])

    logger.info(
        "Imported template '%s' (%d models, pipeline=%s) by %s",
        template.template_name,
        len(envelope.get("models", [])),
        "yes" if envelope.get("pipeline") else "no",
        getattr(user, "username", "unknown"),
    )
    return template


# ---------------------------------------------------------------------------
# Summary (for the confirm step)
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"^[0-9a-f]{32,64}$")


def safe_session_token(token):
    """Only accept session tokens we generated (hex 32-64) - never build a
    session key from arbitrary user input."""
    return token if _TOKEN_RE.match(token or "") else None


def rulegroup_summary(envelope):
    rulesets = envelope.get("rulesets", [])
    total_rules = sum(len(rs.get("rules", [])) for rs in rulesets if isinstance(rs, dict))
    return {
        "name": envelope.get("rulegroup", {}).get("name", ""),
        "associated_template": envelope.get("rulegroup", {}).get("associated_template"),
        "ruleset_count": len(rulesets),
        "rule_count": total_rules,
    }


def template_summary(envelope):
    models = envelope.get("models", [])
    total_structures = sum(
        len(m.get("structures", [])) for m in models if isinstance(m, dict)
    )
    pipeline = envelope.get("pipeline")
    return {
        "name": envelope.get("template", {}).get("name", ""),
        "model_count": len(models),
        "structure_count": total_structures,
        "has_pipeline": bool(pipeline),
        "pipeline_rule_count": len(pipeline.get("rules", [])) if isinstance(pipeline, dict) else 0,
    }
