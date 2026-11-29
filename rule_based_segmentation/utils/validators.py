"""Rule-type-specific validators for pipeline rules."""

from django.core.exceptions import ValidationError


def _has_directional(config, prefix: str) -> bool:
    """True if any of the six per-directional ``{prefix}_{l,r,a,p,h,f}_mm``
    fields is set on a margin-like config."""
    return any(
        getattr(config, f"{prefix}_{k}_mm") is not None
        for k in ("l", "r", "a", "p", "h", "f")
    )


def validate_boolean_rule(rule):
    """Validate a boolean rule has exactly one well-formed tree."""
    try:
        root_nodes = rule.boolean_nodes.filter(parent=None)
    except Exception:
        return

    count = root_nodes.count()
    if count == 0:
        raise ValidationError({"__all__": "Boolean rule requires at least one expression node."})
    if count > 1:
        raise ValidationError({"__all__": "Boolean rule must have exactly one root expression node."})

    root = root_nodes.first()
    _validate_boolean_node(rule, root)


def _validate_boolean_node(rule, node):
    """Recursively validate a boolean expression node."""
    node.clean()

    if node.node_type == "OPERATION":
        children = rule.boolean_nodes.filter(parent=node).order_by("order")
        child_count = children.count()

        if node.operation_type == "XOR":
            if child_count != 2:
                raise ValidationError(
                    {"__all__": f"XOR operation requires exactly 2 operands, got {child_count}."}
                )
        elif child_count < 2:
            raise ValidationError(
                {"__all__": f"{node.operation_type} operation requires at least 2 operands, got {child_count}."}
            )

        for child in children:
            _validate_boolean_node(rule, child)
    else:
        if rule.boolean_nodes.filter(parent=node).exists():
            raise ValidationError({"__all__": f"ROI node '{node.roi_name}' cannot have children."})


def validate_intensity_rule(rule):
    """Validate an intensity-range rule."""
    try:
        config = rule.intensity_config
    except Exception:
        return

    if config.seed_type not in {"STRUCTURE", "IMAGE", "BOUNDARY"}:
        raise ValidationError({"seed_type": "Invalid seed type."})

    if config.seed_type == "STRUCTURE" and not config.seed_roi:
        raise ValidationError({"seed_roi": "Seed structure is required when seed type is 'Structure'."})

    if config.seed_type == "BOUNDARY" and not config.boundary_roi:
        raise ValidationError({"boundary_roi": "Boundary structure is required when seed type is 'Boundary'."})

    try:
        ranges = config.ranges.all()
    except Exception:
        ranges = []

    if not ranges:
        raise ValidationError({"__all__": "At least one intensity range is required."})

    for r in ranges:
        r.clean()


def validate_margin_rule(rule):
    """Validate a margin rule."""
    try:
        config = rule.margin_config
    except Exception:
        return

    if config.variant not in {"UNIFORM", "ANISOTROPIC"}:
        raise ValidationError({"variant": "Margin variant must be Uniform or Anisotropic."})

    if not config.source:
        raise ValidationError({"source": "Source structure is required."})

    # Six-directional margins (preferred): any set value makes this a
    # directional margin; unset directions are treated as 0 (no change).
    directional = [
        v
        for v in (
            config.margin_l_mm,
            config.margin_r_mm,
            config.margin_a_mm,
            config.margin_p_mm,
            config.margin_h_mm,
            config.margin_f_mm,
        )
        if v is not None
    ]
    if directional:
        return

    if config.variant == "UNIFORM":
        if config.margin_mm is None:
            raise ValidationError({"margin_mm": "Uniform margin requires margin_mm."})
    else:
        missing = []
        if config.margin_x_mm is None:
            missing.append("margin_x_mm")
        if config.margin_y_mm is None:
            missing.append("margin_y_mm")
        if config.margin_z_mm is None:
            missing.append("margin_z_mm")
        if missing:
            raise ValidationError(
                {f: "Anisotropic margin requires this value." for f in missing}
            )


def validate_crop_rule(rule):
    """Validate a crop-to-boundary rule."""
    try:
        config = rule.crop_config
    except Exception:
        return

    if not config.source:
        raise ValidationError({"source": "Source structure is required."})

    try:
        boundaries = config.boundaries.all()
    except Exception:
        boundaries = []

    if not boundaries:
        raise ValidationError({"__all__": "At least one boundary structure is required."})


def validate_cleanup_rule(rule):
    """Validate a cleanup/refinement rule."""
    try:
        config = rule.cleanup_config
    except Exception:
        return

    if not config.source:
        raise ValidationError({"source": "Source structure is required."})

    required_params = {
        "SMOOTH_STRUCTURE": ["smoothing_mm", "iterations"],
        "GAUSSIAN_SMOOTH": ["sigma_mm", "threshold"],
        "FILL_HOLES": ["fully_connected"],
        "REMOVE_SMALL_COMPONENTS": ["min_size_mm3"],
        "KEEP_LARGEST_COMPONENT": [],
        "KEEP_N_LARGEST_COMPONENT": ["n"],
        "CLOSE_GAPS": ["gap_size_mm"],
        "REMOVE_PROTRUSIONS": ["protrusion_size_mm"],
    }

    params = required_params.get(config.operation, [])
    missing = [p for p in params if getattr(config, p) is None]
    if missing:
        raise ValidationError(
            {f: f"{config.operation} requires this parameter." for f in missing}
        )


def validate_ring_rule(rule):
    """Validate a RING (ring/shell) rule."""
    try:
        config = rule.ring_config
    except Exception:
        return

    if not config.source:
        raise ValidationError({"source": "Source structure is required."})

    # Six-directional thicknesses (preferred): any set value makes this a
    # directional ring; unset directions are treated as 0 (no change).
    if _has_directional(config, "thickness"):
        return

    # Legacy uniform/anisotropic fallback.
    if config.variant not in {"UNIFORM", "ANISOTROPIC"}:
        raise ValidationError({"variant": "Ring variant must be Uniform or Anisotropic."})

    if config.variant == "UNIFORM":
        if config.thickness_mm is None:
            raise ValidationError({"thickness_mm": "Uniform ring requires thickness_mm."})
    else:
        missing = []
        if config.thickness_x_mm is None:
            missing.append("thickness_x_mm")
        if config.thickness_y_mm is None:
            missing.append("thickness_y_mm")
        if config.thickness_z_mm is None:
            missing.append("thickness_z_mm")
        if missing:
            raise ValidationError(
                {f: "Anisotropic ring requires this value." for f in missing}
            )


def validate_overlap_rule(rule):
    """Validate an OVERLAP rule."""
    try:
        config = rule.overlap_config
    except Exception:
        return

    if not config.source:
        raise ValidationError({"source": "Source structure is required."})

    if config.others.count() == 0:
        raise ValidationError({"others": "At least one other structure is required."})


def validate_expand_subtract_rule(rule):
    """Validate an EXPAND_SUBTRACT rule."""
    try:
        config = rule.expand_subtract_config
    except Exception:
        return

    if not config.source:
        raise ValidationError({"source": "Source structure is required."})

    if not config.subtract:
        raise ValidationError({"subtract": "Structure to subtract is required."})

    # Six-directional distances (preferred).
    if _has_directional(config, "distance"):
        return

    # Legacy uniform/anisotropic fallback.
    if config.variant not in {"UNIFORM", "ANISOTROPIC"}:
        raise ValidationError({"variant": "Expand & Subtract variant must be Uniform or Anisotropic."})

    if config.variant == "UNIFORM":
        if config.distance_mm is None:
            raise ValidationError({"distance_mm": "Uniform expand & subtract requires distance_mm."})
    else:
        missing = []
        if config.distance_x_mm is None:
            missing.append("distance_x_mm")
        if config.distance_y_mm is None:
            missing.append("distance_y_mm")
        if config.distance_z_mm is None:
            missing.append("distance_z_mm")
        if missing:
            raise ValidationError(
                {f: "Anisotropic expand & subtract requires this value." for f in missing}
            )


def validate_avoid_margin_rule(rule):
    """Validate an AVOID_MARGIN rule."""
    try:
        config = rule.avoid_margin_config
    except Exception:
        return

    if not config.source:
        raise ValidationError({"source": "Source structure is required."})

    if not config.avoid:
        raise ValidationError({"avoid": "Structure to avoid is required."})

    # Six-directional margins (preferred).
    if _has_directional(config, "margin"):
        return

    # Legacy uniform/anisotropic fallback.
    if config.variant not in {"UNIFORM", "ANISOTROPIC"}:
        raise ValidationError({"variant": "Avoid with Margin variant must be Uniform or Anisotropic."})

    if config.variant == "UNIFORM":
        if config.margin_mm is None:
            raise ValidationError({"margin_mm": "Uniform avoid with margin requires margin_mm."})
    else:
        missing = []
        if config.margin_x_mm is None:
            missing.append("margin_x_mm")
        if config.margin_y_mm is None:
            missing.append("margin_y_mm")
        if config.margin_z_mm is None:
            missing.append("margin_z_mm")
        if missing:
            raise ValidationError(
                {f: "Anisotropic avoid with margin requires this value." for f in missing}
            )


# Lattice patterns supported by the SFRT "Lattice Sphere" rule.
LATTICE_PATTERNS = {"HCP", "SCP", "AC"}


def validate_lattice_sphere_rule(rule):
    """Validate a LATTICE_SPHERE rule (SFRT Lattice Sphere)."""
    try:
        config = rule.lattice_sphere_config
    except Exception:
        return

    if not config.source:
        raise ValidationError({"source": "Source structure is required."})

    if (config.pattern or "").upper() not in LATTICE_PATTERNS:
        raise ValidationError({"pattern": f"Pattern must be one of {sorted(LATTICE_PATTERNS)}."})

    if config.radius_mm is None or config.radius_mm <= 0:
        raise ValidationError({"radius_mm": "Sphere radius must be > 0 mm."})
    if config.spacing_mm is None or config.spacing_mm <= 0:
        raise ValidationError({"spacing_mm": "Lattice spacing must be > 0 mm."})

    # C# constraint: radius <= spacing / 2 (spheres may at most touch at the
    # base lateral pitch).
    if config.radius_mm > config.spacing_mm / 2.0 + 1e-9:
        raise ValidationError(
            {"radius_mm": "Sphere radius must be <= spacing / 2 (spheres would overlap)."}
        )

    if config.lateral_spacing_factor is not None and config.lateral_spacing_factor <= 0:
        raise ValidationError({"lateral_spacing_factor": "Lateral spacing factor must be > 0."})

    if config.full_sphere_pct is not None and not (0.0 <= config.full_sphere_pct <= 100.0):
        raise ValidationError({"full_sphere_pct": "Full-sphere threshold must be 0-100 %."})

    for field in ("optimize_seed", "optimize_coarse", "optimize_fine"):
        v = getattr(config, field)
        if v is not None and v < 0:
            raise ValidationError({field: f"{field} must be >= 0."})
    for field in ("optimize_time_fast_s", "optimize_time_final_s"):
        v = getattr(config, field)
        if v is not None and v < 0:
            raise ValidationError({field: f"{field} must be >= 0 s."})


def validate_lattice_rods_rule(rule):
    """Validate a LATTICE_RODS rule (SFRT Lattice Rods)."""
    try:
        config = rule.lattice_rods_config
    except Exception:
        return

    if not config.source:
        raise ValidationError({"source": "Source structure is required."})

    if config.radius_mm is None or config.radius_mm <= 0:
        raise ValidationError({"radius_mm": "Rod radius must be > 0 mm."})
    if config.spacing_x_mm is None or config.spacing_x_mm <= 0:
        raise ValidationError({"spacing_x_mm": "Spacing X must be > 0 mm."})
    if config.spacing_y_mm is None or config.spacing_y_mm <= 0:
        raise ValidationError({"spacing_y_mm": "Spacing Y must be > 0 mm."})

    # Explicit z-range, if given, must be ordered.
    if config.z_start is not None and config.z_end is not None and config.z_start > config.z_end:
        raise ValidationError({"z_start": "Z start must be <= Z end."})

    # Rod-axis tilt must stay away from vertical (|tilt| < 90 deg).
    for field in ("tilt_x_deg", "tilt_y_deg"):
        v = getattr(config, field)
        if v is not None and abs(v) >= 90.0:
            raise ValidationError({field: "Rod tilt must be < 90 degrees."})
