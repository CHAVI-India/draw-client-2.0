"""Pipeline (de)serialization shared by the RBS UI and the template-driven path.

Centralizes turning the builder's JSON into ``PipelineRule`` rows (and back), so
both the RBS pipeline views and the ``dicom_handler`` additional-structure views
author pipelines through one code path.

Public helpers:
- ``parse_pipeline_data(post_data)`` -> dict | None
- ``save_pipeline_from_dict(data, user, pipeline=None)`` -> SegmentationPipeline
- ``pipeline_data_from_pipeline(pipeline)`` -> dict (for the builder)
- ``pin_final_rule(pipeline, name, color, roi_type)`` (binding-aware finalization)
"""

import json

from django.db import transaction

from ..models import (
    AvoidMarginRuleConfig,
    BooleanExpressionNode,
    CleanupRuleConfig,
    CropBoundary,
    CropRuleConfig,
    ExpandSubtractOther,
    ExpandSubtractRuleConfig,
    IntensityRange,
    IntensityRuleConfig,
    LatticeRodsRuleConfig,
    LatticeSphereRuleConfig,
    MarginRuleConfig,
    OverlapOther,
    OverlapRuleConfig,
    PipelineRule,
    RingRuleConfig,
    SegmentationPipeline,
)


# ---------------------------------------------------------------------------
# Save direction (builder JSON -> rows)
# ---------------------------------------------------------------------------

def parse_pipeline_data(post_data):
    """Parse pipeline JSON from form data. Returns a dict or None."""
    json_data = post_data.get("pipeline_data")
    if not json_data:
        return None
    try:
        return json.loads(json_data)
    except json.JSONDecodeError:
        return None


def referenced_structure_names(rules):
    """Union of all structure names a rule list references (inputs only)."""
    names = set()
    for rule in rules:
        names |= _collect_required_structure_names(rule)
    return names


def save_pipeline_from_dict(data, user, pipeline=None):
    """Create or update a pipeline and all its rules from parsed builder JSON."""
    rules = data.get("rules", [])
    _validate_pipeline_rules(rules)

    with transaction.atomic():
        structures = data.get("structures", [])
        if pipeline is None:
            pipeline = SegmentationPipeline.objects.create(
                name=data.get("name", "Unnamed Pipeline"),
                description=data.get("description", ""),
                is_public=data.get("is_public", False),
                created_by=user,
                structures=structures,
            )
        else:
            pipeline.name = data.get("name", pipeline.name)
            pipeline.description = data.get("description", pipeline.description)
            pipeline.is_public = data.get("is_public", pipeline.is_public)
            pipeline.structures = structures
            pipeline.save()
            pipeline.rules.all().delete()

        for idx, rule_data in enumerate(rules, start=1):
            _save_rule(pipeline, idx, rule_data)

    return pipeline


def _validate_pipeline_rules(rules):
    """Validate pipeline rule ordering, output-name uniqueness, and that each
    source-based rule has the input structure(s) it needs."""
    name_max_len = PipelineRule._meta.get_field("name").max_length

    output_names = set()
    for idx, rule in enumerate(rules, start=1):
        name = rule.get("name", "").strip()
        if not name:
            raise ValueError(f"Rule {idx} has no output ROI name.")
        if len(name) > name_max_len:
            raise ValueError(
                f"Rule {idx} output ROI name '{name}' is too long "
                f"({len(name)} characters); the maximum is {name_max_len} characters."
            )
        if name in output_names:
            raise ValueError(
                f"Rule '{name}' is used more than once. Output ROI names must be unique."
            )
        output_names.add(name)

    for idx, rule in enumerate(rules, start=1):
        missing = _required_input_error(rule)
        if missing:
            raise ValueError(
                f"Rule {idx} ('{rule.get('name', '').strip()}') {missing}."
            )

    produced_by_index = {}
    for idx, rule in enumerate(rules, start=1):
        produced_by_index[rule.get("name", "").strip()] = idx

    for idx, rule in enumerate(rules, start=1):
        for required in _collect_required_structure_names(rule):
            required_source = produced_by_index.get(required)
            if required_source is not None and required_source >= idx:
                raise ValueError(
                    f"Rule '{rule.get('name')}' references '{required}', which is produced by "
                    f"rule {required_source}. Move the source rule before this rule."
                )


def _required_input_error(rule_data):
    """Return a human-readable error if a source-based rule is missing a required
    input structure, else ``None``. Catches bad rules at authoring time (the
    builder may leave a source field empty) so they never reach the engine.
    """
    rt = rule_data.get("rule_type")
    cfg = rule_data.get("config") or {}

    def _has(value):
        return bool((value or "").strip())

    if rt in ("MARGIN", "CLEANUP", "RING"):
        if not _has(cfg.get("source")):
            return f"needs a source structure ({rt})"
    elif rt == "CROP":
        if not _has(cfg.get("source")):
            return "needs a source structure (Crop)"
        if not any(_has(b) for b in (cfg.get("boundaries") or [])):
            return "needs at least one boundary structure (Crop)"
    elif rt == "OVERLAP":
        if not _has(cfg.get("source")):
            return "needs a source structure (Overlap)"
        if not any(_has(o) for o in (cfg.get("others") or [])):
            return "needs at least one other structure (Overlap)"
    elif rt == "EXPAND_SUBTRACT":
        if not _has(cfg.get("source")):
            return "needs a source structure (Expand & Subtract)"
        if not any(_has(o) for o in (cfg.get("others") or [])):
            return "needs at least one other structure (Expand & Subtract)"
    elif rt == "AVOID_MARGIN":
        if not _has(cfg.get("source")):
            return "needs a source structure (Avoid-with-Margin)"
        if not _has(cfg.get("avoid")):
            return "needs an avoid structure (Avoid-with-Margin)"
    elif rt in ("LATTICE_SPHERE", "LATTICE_RODS"):
        if not _has(cfg.get("source")):
            return f"needs a source structure ({'Lattice Sphere' if rt == 'LATTICE_SPHERE' else 'Lattice Rods'})"
    elif rt == "INTENSITY":
        if cfg.get("seed_type") == "STRUCTURE" and not _has(cfg.get("seed_roi")):
            return "needs a seed structure (Intensity)"
        if cfg.get("seed_type") == "BOUNDARY" and not _has(cfg.get("boundary_roi")):
            return "needs a boundary structure (Intensity)"
    return None


def _collect_required_structure_names(rule):
    """Collect structure names referenced by a rule from builder JSON."""
    names = set()
    rule_type = rule.get("rule_type")
    config = rule.get("config", {})

    if rule_type == "BOOLEAN":
        _collect_boolean_operand_names(config, names)
    elif rule_type == "INTENSITY":
        if config.get("seed_type") == "STRUCTURE" and config.get("seed_roi"):
            names.add(config["seed_roi"])
        if config.get("boundary_roi"):
            names.add(config["boundary_roi"])
    elif rule_type in ("MARGIN", "CLEANUP"):
        if config.get("source"):
            names.add(config["source"])
    elif rule_type == "CROP":
        if config.get("source"):
            names.add(config["source"])
        for boundary in config.get("boundaries", []):
            if boundary:
                names.add(boundary)
    elif rule_type == "RING":
        if config.get("source"):
            names.add(config["source"])
    elif rule_type == "OVERLAP":
        if config.get("source"):
            names.add(config["source"])
        for other in config.get("others", []):
            if other:
                names.add(other)
    elif rule_type == "EXPAND_SUBTRACT":
        if config.get("source"):
            names.add(config["source"])
        for other in config.get("others", []):
            if other:
                names.add(other)
    elif rule_type == "AVOID_MARGIN":
        if config.get("source"):
            names.add(config["source"])
        if config.get("avoid"):
            names.add(config["avoid"])
    elif rule_type in ("LATTICE_SPHERE", "LATTICE_RODS"):
        if config.get("source"):
            names.add(config["source"])

    return names


def _collect_boolean_operand_names(config, names):
    """Recursively collect ROI names from a boolean expression config."""
    if config.get("operation"):
        for operand in config.get("operands", []):
            _collect_boolean_operand_names(operand, names)
    elif config.get("name"):
        names.add(config["name"])


def _save_rule(pipeline, order, rule_data):
    """Create a PipelineRule and its related configuration."""
    rule = PipelineRule.objects.create(
        pipeline=pipeline,
        order=order,
        rule_type=rule_data.get("rule_type"),
        name=(rule_data.get("name") or "").strip(),
        output_action=rule_data.get("output_action", "CREATE_NEW"),
        output_color=_hex_to_rgb_dicom(rule_data.get("output_color") or "255\\255\\0"),
        output_roi_type=rule_data.get("output_roi_type", "ORGAN"),
    )

    config = rule_data.get("config", {})
    if rule.rule_type == "BOOLEAN":
        _save_boolean_tree(rule, config)
    elif rule.rule_type == "INTENSITY":
        _save_intensity_config(rule, config)
    elif rule.rule_type == "MARGIN":
        _save_margin_config(rule, config)
    elif rule.rule_type == "CROP":
        _save_crop_config(rule, config)
    elif rule.rule_type == "CLEANUP":
        _save_cleanup_config(rule, config)
    elif rule.rule_type == "RING":
        _save_ring_config(rule, config)
    elif rule.rule_type == "OVERLAP":
        _save_overlap_config(rule, config)
    elif rule.rule_type == "EXPAND_SUBTRACT":
        _save_expand_subtract_config(rule, config)
    elif rule.rule_type == "AVOID_MARGIN":
        _save_avoid_margin_config(rule, config)
    elif rule.rule_type == "LATTICE_SPHERE":
        _save_lattice_sphere_config(rule, config)
    elif rule.rule_type == "LATTICE_RODS":
        _save_lattice_rods_config(rule, config)

    return rule


def _save_boolean_tree(rule, config, parent=None):
    """Recursively save a boolean expression tree."""
    node_type = "OPERATION" if config.get("operation") else "ROI"
    node = BooleanExpressionNode.objects.create(
        pipeline_rule=rule,
        parent=parent,
        node_type=node_type,
        operation_type=config.get("operation") if node_type == "OPERATION" else None,
        roi_name=config.get("name") if node_type == "ROI" else None,
        order=parent.children.count() + 1 if parent else 1,
    )
    if node_type == "OPERATION":
        for child_data in config.get("operands", []):
            _save_boolean_tree(rule, child_data, parent=node)
    return node


def _save_intensity_config(rule, config):
    intensity_config = IntensityRuleConfig.objects.create(
        pipeline_rule=rule,
        seed_type=config.get("seed_type", "IMAGE"),
        seed_roi=config.get("seed_roi", ""),
        boundary_roi=config.get("boundary_roi", ""),
        modality_hint=config.get("modality_hint", ""),
    )
    for idx, r in enumerate(config.get("ranges", []), start=1):
        IntensityRange.objects.create(
            intensity_rule=intensity_config,
            min_value=r.get("min"),
            max_value=r.get("max"),
            order=idx,
        )


def _save_margin_config(rule, config):
    MarginRuleConfig.objects.create(
        pipeline_rule=rule,
        variant=config.get("variant", "UNIFORM"),
        source=config.get("source", ""),
        margin_mm=config.get("margin_mm"),
        margin_x_mm=config.get("margin_x_mm"),
        margin_y_mm=config.get("margin_y_mm"),
        margin_z_mm=config.get("margin_z_mm"),
        kernel_type=config.get("kernel_type", "ball"),
        margin_l_mm=config.get("margin_l_mm"),
        margin_r_mm=config.get("margin_r_mm"),
        margin_a_mm=config.get("margin_a_mm"),
        margin_p_mm=config.get("margin_p_mm"),
        margin_h_mm=config.get("margin_h_mm"),
        margin_f_mm=config.get("margin_f_mm"),
    )


def _save_crop_config(rule, config):
    crop_config = CropRuleConfig.objects.create(
        pipeline_rule=rule,
        source=config.get("source", ""),
        margin_l_mm=config.get("margin_l_mm"),
        margin_r_mm=config.get("margin_r_mm"),
        margin_a_mm=config.get("margin_a_mm"),
        margin_p_mm=config.get("margin_p_mm"),
        margin_h_mm=config.get("margin_h_mm"),
        margin_f_mm=config.get("margin_f_mm"),
    )
    for idx, boundary in enumerate(config.get("boundaries", []), start=1):
        CropBoundary.objects.create(
            crop_rule=crop_config,
            boundary_roi=boundary,
            order=idx,
        )


def _save_cleanup_config(rule, config):
    CleanupRuleConfig.objects.create(
        pipeline_rule=rule,
        operation=config.get("operation", ""),
        source=config.get("source", ""),
        smoothing_mm=config.get("smoothing_mm"),
        iterations=config.get("iterations"),
        min_size_mm3=config.get("min_size_mm3"),
        fully_connected=config.get("fully_connected"),
        sigma_mm=config.get("sigma_mm"),
        threshold=config.get("threshold"),
        n=config.get("n"),
        gap_size_mm=config.get("gap_size_mm"),
        protrusion_size_mm=config.get("protrusion_size_mm"),
    )


def _save_ring_config(rule, config):
    RingRuleConfig.objects.create(
        pipeline_rule=rule,
        variant=config.get("variant", "UNIFORM"),
        source=config.get("source", ""),
        thickness_mm=config.get("thickness_mm"),
        thickness_x_mm=config.get("thickness_x_mm"),
        thickness_y_mm=config.get("thickness_y_mm"),
        thickness_z_mm=config.get("thickness_z_mm"),
        kernel_type=config.get("kernel_type", "ball"),
        thickness_l_mm=config.get("thickness_l_mm"),
        thickness_r_mm=config.get("thickness_r_mm"),
        thickness_a_mm=config.get("thickness_a_mm"),
        thickness_p_mm=config.get("thickness_p_mm"),
        thickness_h_mm=config.get("thickness_h_mm"),
        thickness_f_mm=config.get("thickness_f_mm"),
    )


def _save_overlap_config(rule, config):
    overlap_config = OverlapRuleConfig.objects.create(
        pipeline_rule=rule,
        source=config.get("source", ""),
    )
    for idx, other in enumerate(config.get("others", []), start=1):
        if other:
            OverlapOther.objects.create(
                overlap_rule=overlap_config,
                other_roi=other,
                order=idx,
            )


def _save_expand_subtract_config(rule, config):
    expand_subtract_config = ExpandSubtractRuleConfig.objects.create(
        pipeline_rule=rule,
        variant=config.get("variant", "UNIFORM"),
        source=config.get("source", ""),
        subtract="",
        distance_mm=config.get("distance_mm"),
        distance_x_mm=config.get("distance_x_mm"),
        distance_y_mm=config.get("distance_y_mm"),
        distance_z_mm=config.get("distance_z_mm"),
        kernel_type=config.get("kernel_type", "ball"),
        distance_l_mm=config.get("distance_l_mm"),
        distance_r_mm=config.get("distance_r_mm"),
        distance_a_mm=config.get("distance_a_mm"),
        distance_p_mm=config.get("distance_p_mm"),
        distance_h_mm=config.get("distance_h_mm"),
        distance_f_mm=config.get("distance_f_mm"),
    )
    for idx, other in enumerate(config.get("others", []), start=1):
        if other:
            ExpandSubtractOther.objects.create(
                expand_subtract_rule=expand_subtract_config,
                other_roi=other,
                order=idx,
            )


def _save_avoid_margin_config(rule, config):
    AvoidMarginRuleConfig.objects.create(
        pipeline_rule=rule,
        variant=config.get("variant", "UNIFORM"),
        source=config.get("source", ""),
        avoid=config.get("avoid", ""),
        margin_mm=config.get("margin_mm"),
        margin_x_mm=config.get("margin_x_mm"),
        margin_y_mm=config.get("margin_y_mm"),
        margin_z_mm=config.get("margin_z_mm"),
        kernel_type=config.get("kernel_type", "ball"),
        margin_l_mm=config.get("margin_l_mm"),
        margin_r_mm=config.get("margin_r_mm"),
        margin_a_mm=config.get("margin_a_mm"),
        margin_p_mm=config.get("margin_p_mm"),
        margin_h_mm=config.get("margin_h_mm"),
        margin_f_mm=config.get("margin_f_mm"),
    )


def _save_lattice_sphere_config(rule, config):
    LatticeSphereRuleConfig.objects.create(
        pipeline_rule=rule,
        source=config.get("source", ""),
        pattern=config.get("pattern", "HCP"),
        radius_mm=config.get("radius_mm"),
        spacing_mm=config.get("spacing_mm"),
        x_shift_mm=config.get("x_shift_mm", 0.0),
        y_shift_mm=config.get("y_shift_mm", 0.0),
        lateral_spacing_factor=config.get("lateral_spacing_factor", 1.0),
        full_sphere_pct=config.get("full_sphere_pct", 100.0),
        create_voids=config.get("create_voids", True),
        optimize_high_spheres=config.get("optimize_high_spheres", True),
        optimize_seed=config.get("optimize_seed", 0),
        optimize_coarse=config.get("optimize_coarse", 30),
        optimize_fine=config.get("optimize_fine", 15),
    )


def _save_lattice_rods_config(rule, config):
    LatticeRodsRuleConfig.objects.create(
        pipeline_rule=rule,
        source=config.get("source", ""),
        radius_mm=config.get("radius_mm", 10.0),
        spacing_x_mm=config.get("spacing_x_mm", 30.0),
        spacing_y_mm=config.get("spacing_y_mm", 30.0),
        offset_x_mm=config.get("offset_x_mm", 0.0),
        offset_y_mm=config.get("offset_y_mm", 0.0),
        tilt_x_deg=config.get("tilt_x_deg", 0.0),
        tilt_y_deg=config.get("tilt_y_deg", 0.0),
        center_x_mm=config.get("center_x_mm"),
        center_y_mm=config.get("center_y_mm"),
        z_start=config.get("z_start"),
        z_end=config.get("z_end"),
        create_inverse=config.get("create_inverse", False),
    )


# ---------------------------------------------------------------------------
# Load direction (rows -> builder JSON)
# ---------------------------------------------------------------------------

def _rgb_dicom_to_hex(color_string):
    """Convert a stored ROI color to a UI hex string (#RRGGBB).

    Tolerates both the canonical DICOM R\\G\\B form and a hex value (a row that
    predates the R\\G\\B normalization). A hex input is normalized to 6-digit
    uppercase hex rather than being lost to the yellow default (this is what
    previously caused colors to turn yellow when a UI-built pipeline was
    re-opened).
    """
    if not color_string:
        return "#FFFF00"
    s = color_string.strip()
    if s.startswith("#"):
        try:
            hv = s[1:]
            if len(hv) == 3:
                hv = "".join(c * 2 for c in hv)
            if len(hv) == 6:
                return "#" + hv.upper()
        except (ValueError, IndexError):
            pass
        return "#FFFF00"
    parts = [p.strip() for p in color_string.split("\\")]
    if len(parts) != 3:
        return "#FFFF00"
    try:
        return "#" + "".join(f"{int(p):02X}" for p in parts)
    except ValueError:
        return "#FFFF00"


def _hex_to_rgb_dicom(color_string):
    """Normalize a color to the canonical DICOM R\\G\\B string (the inverse of
    :func:`_rgb_dicom_to_hex`).

    Accepts a hex value (#RGB / #RRGGBB) and converts it to R\\G\\B; a value that
    is already R\\G\\B (or blank) is returned as-is. Used so the DB column is
    always stored in the DICOM-native format.
    """
    if not color_string:
        return color_string
    s = color_string.strip()
    if s.startswith("#"):
        hv = s[1:]
        try:
            if len(hv) == 3:
                hv = "".join(c * 2 for c in hv)
            return f"{int(hv[0:2], 16)}\\{int(hv[2:4], 16)}\\{int(hv[4:6], 16)}"
        except (ValueError, IndexError):
            return s
    return s


def _boolean_node_to_json(node):
    if node.node_type == "ROI":
        return {"name": node.roi_name}
    return {
        "operation": node.operation_type,
        "operands": [
            _boolean_node_to_json(child)
            for child in node.children.all().order_by("order")
        ],
    }


def rule_to_json(rule):
    """Convert a saved PipelineRule to the builder's rule format."""
    data = {
        "rule_type": rule.rule_type,
        "name": rule.name,
        "output_action": rule.output_action,
        "output_color": _rgb_dicom_to_hex(rule.output_color),
        "output_roi_type": rule.output_roi_type,
        "config": {},
    }

    if rule.rule_type == "BOOLEAN":
        root = rule.boolean_nodes.filter(parent=None).first()
        data["config"] = _boolean_node_to_json(root) if root else {}
    elif rule.rule_type == "INTENSITY":
        cfg = rule.intensity_config
        data["config"] = {
            "seed_type": cfg.seed_type,
            "seed_roi": cfg.seed_roi or "",
            "boundary_roi": cfg.boundary_roi or "",
            "modality_hint": cfg.modality_hint or "",
            "ranges": [
                {"min": r.min_value, "max": r.max_value} for r in cfg.ranges.all()
            ],
        }
    elif rule.rule_type == "MARGIN":
        cfg = rule.margin_config
        data["config"] = {
            "variant": cfg.variant,
            "source": cfg.source,
            "margin_mm": cfg.margin_mm,
            "margin_x_mm": cfg.margin_x_mm,
            "margin_y_mm": cfg.margin_y_mm,
            "margin_z_mm": cfg.margin_z_mm,
            "kernel_type": cfg.kernel_type,
            "margin_l_mm": cfg.margin_l_mm,
            "margin_r_mm": cfg.margin_r_mm,
            "margin_a_mm": cfg.margin_a_mm,
            "margin_p_mm": cfg.margin_p_mm,
            "margin_h_mm": cfg.margin_h_mm,
            "margin_f_mm": cfg.margin_f_mm,
        }
    elif rule.rule_type == "CROP":
        cfg = rule.crop_config
        data["config"] = {
            "source": cfg.source,
            "boundaries": [b.boundary_roi for b in cfg.boundaries.all()],
            "margin_l_mm": cfg.margin_l_mm,
            "margin_r_mm": cfg.margin_r_mm,
            "margin_a_mm": cfg.margin_a_mm,
            "margin_p_mm": cfg.margin_p_mm,
            "margin_h_mm": cfg.margin_h_mm,
            "margin_f_mm": cfg.margin_f_mm,
        }
    elif rule.rule_type == "CLEANUP":
        cfg = rule.cleanup_config
        data["config"] = {
            "operation": cfg.operation,
            "source": cfg.source,
            "smoothing_mm": cfg.smoothing_mm,
            "iterations": cfg.iterations,
            "min_size_mm3": cfg.min_size_mm3,
            "fully_connected": cfg.fully_connected,
            "sigma_mm": cfg.sigma_mm,
            "threshold": cfg.threshold,
            "n": cfg.n,
            "gap_size_mm": cfg.gap_size_mm,
            "protrusion_size_mm": cfg.protrusion_size_mm,
        }
    elif rule.rule_type == "RING":
        cfg = rule.ring_config
        data["config"] = {
            "variant": cfg.variant,
            "source": cfg.source,
            "thickness_mm": cfg.thickness_mm,
            "thickness_x_mm": cfg.thickness_x_mm,
            "thickness_y_mm": cfg.thickness_y_mm,
            "thickness_z_mm": cfg.thickness_z_mm,
            "kernel_type": cfg.kernel_type,
            "thickness_l_mm": cfg.thickness_l_mm,
            "thickness_r_mm": cfg.thickness_r_mm,
            "thickness_a_mm": cfg.thickness_a_mm,
            "thickness_p_mm": cfg.thickness_p_mm,
            "thickness_h_mm": cfg.thickness_h_mm,
            "thickness_f_mm": cfg.thickness_f_mm,
        }
    elif rule.rule_type == "OVERLAP":
        cfg = rule.overlap_config
        data["config"] = {
            "source": cfg.source,
            "others": [o.other_roi for o in cfg.others.all().order_by("order")],
        }
    elif rule.rule_type == "EXPAND_SUBTRACT":
        cfg = rule.expand_subtract_config
        others = [o.other_roi for o in cfg.others.all().order_by("order")]
        if not others and cfg.subtract:
            others = [cfg.subtract]
        data["config"] = {
            "variant": cfg.variant,
            "source": cfg.source,
            "others": others,
            "distance_mm": cfg.distance_mm,
            "distance_x_mm": cfg.distance_x_mm,
            "distance_y_mm": cfg.distance_y_mm,
            "distance_z_mm": cfg.distance_z_mm,
            "kernel_type": cfg.kernel_type,
            "distance_l_mm": cfg.distance_l_mm,
            "distance_r_mm": cfg.distance_r_mm,
            "distance_a_mm": cfg.distance_a_mm,
            "distance_p_mm": cfg.distance_p_mm,
            "distance_h_mm": cfg.distance_h_mm,
            "distance_f_mm": cfg.distance_f_mm,
        }
    elif rule.rule_type == "AVOID_MARGIN":
        cfg = rule.avoid_margin_config
        data["config"] = {
            "variant": cfg.variant,
            "source": cfg.source,
            "avoid": cfg.avoid,
            "margin_mm": cfg.margin_mm,
            "margin_x_mm": cfg.margin_x_mm,
            "margin_y_mm": cfg.margin_y_mm,
            "margin_z_mm": cfg.margin_z_mm,
            "kernel_type": cfg.kernel_type,
            "margin_l_mm": cfg.margin_l_mm,
            "margin_r_mm": cfg.margin_r_mm,
            "margin_a_mm": cfg.margin_a_mm,
            "margin_p_mm": cfg.margin_p_mm,
            "margin_h_mm": cfg.margin_h_mm,
            "margin_f_mm": cfg.margin_f_mm,
        }
    elif rule.rule_type == "LATTICE_SPHERE":
        cfg = rule.lattice_sphere_config
        data["config"] = {
            "source": cfg.source,
            "pattern": cfg.pattern,
            "radius_mm": cfg.radius_mm,
            "spacing_mm": cfg.spacing_mm,
            "x_shift_mm": cfg.x_shift_mm,
            "y_shift_mm": cfg.y_shift_mm,
            "lateral_spacing_factor": cfg.lateral_spacing_factor,
            "full_sphere_pct": cfg.full_sphere_pct,
            "create_voids": cfg.create_voids,
            "optimize_high_spheres": cfg.optimize_high_spheres,
            "optimize_seed": cfg.optimize_seed,
            "optimize_coarse": cfg.optimize_coarse,
            "optimize_fine": cfg.optimize_fine,
        }
    elif rule.rule_type == "LATTICE_RODS":
        cfg = rule.lattice_rods_config
        data["config"] = {
            "source": cfg.source,
            "radius_mm": cfg.radius_mm,
            "spacing_x_mm": cfg.spacing_x_mm,
            "spacing_y_mm": cfg.spacing_y_mm,
            "offset_x_mm": cfg.offset_x_mm,
            "offset_y_mm": cfg.offset_y_mm,
            "tilt_x_deg": cfg.tilt_x_deg,
            "tilt_y_deg": cfg.tilt_y_deg,
            "center_x_mm": cfg.center_x_mm,
            "center_y_mm": cfg.center_y_mm,
            "z_start": cfg.z_start,
            "z_end": cfg.z_end,
            "create_inverse": cfg.create_inverse,
        }

    return data


def pipeline_data_from_pipeline(pipeline):
    """Build the builder payload for an existing pipeline (or empty if None)."""
    if pipeline is None:
        return {"rules": [], "structures": []}
    return {
        "rules": [rule_to_json(r) for r in pipeline.rules.all().order_by("order")],
        "structures": list(pipeline.structures or []),
    }


# ---------------------------------------------------------------------------
# Binding-aware finalization (template-driven additional structures)
# ---------------------------------------------------------------------------

def pin_final_rule(pipeline, name, color, roi_type):
    """Pin the last rule to the target ROI identity; mark the rest INTERMEDIATE.

    This mirrors ``synthesize_rules``: for a single target additional structure,
    the exported ROI is named ``name`` with the binding's color/type, and every
    earlier rule is held in memory (INTERMEDIATE).
    """
    rules = list(pipeline.rules.all().order_by("order"))
    if not rules:
        return pipeline
    for rule in rules[:-1]:
        if rule.output_action != "INTERMEDIATE":
            rule.output_action = "INTERMEDIATE"
            rule.save(update_fields=["output_action"])
    final = rules[-1]
    final.name = name
    final.output_action = "CREATE_NEW"
    if color:
        final.output_color = color
    if roi_type:
        final.output_roi_type = roi_type
    final.save()
    return pipeline
