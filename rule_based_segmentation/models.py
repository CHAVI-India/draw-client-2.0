import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from .utils.validators import (
    validate_avoid_margin_rule,
    validate_boolean_rule,
    validate_cleanup_rule,
    validate_crop_rule,
    validate_expand_subtract_rule,
    validate_intensity_rule,
    validate_lattice_rods_rule,
    validate_lattice_sphere_rule,
    validate_margin_rule,
    validate_overlap_rule,
    validate_ring_rule,
)


class SegmentationPipeline(models.Model):
    """Reusable pipeline template containing an ordered list of rules."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=256, help_text="Pipeline template name")
    description = models.TextField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_pipelines",
    )
    is_public = models.BooleanField(
        default=False,
        help_text="Public pipelines are visible to all authenticated users.",
    )
    is_active = models.BooleanField(default=True)
    # Snapshot of the ROI structures (name, color, roi_type) that were available
    # when the pipeline was created/edited, so the structure dropdowns can be
    # re-populated later without the original RTStruct. Stored as a list of
    # {"name": ..., "color": ..., "roi_type": ...}.
    structures = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        permissions = [
            ("view_public_pipeline", "Can view public pipelines"),
        ]

    def __str__(self):
        return self.name


class PipelineRule(models.Model):
    """One step inside a pipeline."""

    RULE_TYPE_CHOICES = [
        ("BOOLEAN", "Boolean Expression"),
        ("INTENSITY", "Intensity Range"),
        ("MARGIN", "Margin"),
        ("CROP", "Subtract a Structure after Expanding Others"),
        ("CLEANUP", "Cleanup / Refinement"),
        ("RING", "Ring / Shell"),
        ("OVERLAP", "Overlap"),
        ("EXPAND_SUBTRACT", "Expand a Structure and Subtract from Others"),
        ("AVOID_MARGIN", "Avoid with Margin"),
        ("LATTICE_SPHERE", "Lattice Sphere (SFRT)"),
        ("LATTICE_RODS", "Lattice Rods (SFRT)"),
        ("EMPTY", "Create empty ROI"),
    ]

    OUTPUT_ACTION_CHOICES = [
        ("CREATE_NEW", "Create new ROI"),
        ("REPLACE_EXISTING", "Replace existing ROI"),
        ("INTERMEDIATE", "Intermediate (in-memory only, not exported)"),
    ]

    ROI_TYPE_CHOICES = [
        ("EXTERNAL", "EXTERNAL"),
        ("PTV", "PTV"),
        ("CTV", "CTV"),
        ("GTV", "GTV"),
        ("TREATED_VOLUME", "TREATED_VOLUME"),
        ("IRRAD_VOLUME", "IRRAD_VOLUME"),
        ("OAR", "OAR"),
        ("BOLUS", "BOLUS"),
        ("AVOIDANCE", "AVOIDANCE"),
        ("ORGAN", "ORGAN"),
        ("MARKER", "MARKER"),
        ("REGISTRATION", "REGISTRATION"),
        ("ISOCENTER", "ISOCENTER"),
        ("CONTRAST_AGENT", "CONTRAST_AGENT"),
        ("CAVITY", "CAVITY"),
        ("BRACHY_CHANNEL", "BRACHY_CHANNEL"),
        ("BRACHY_ACCESSORY", "BRACHY_ACCESSORY"),
        ("BRACHY_SRC_APP", "BRACHY_SRC_APP"),
        ("BRACHY_CHNL_SHLD", "BRACHY_CHNL_SHLD"),
        ("SUPPORT", "SUPPORT"),
        ("FIXATION", "FIXATION"),
        ("DOSE_REGION", "DOSE_REGION"),
        ("CONTROL", "CONTROL"),
        ("DOSE_MEASUREMENT", "DOSE_MEASUREMENT"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pipeline = models.ForeignKey(
        SegmentationPipeline,
        on_delete=models.CASCADE,
        related_name="rules",
    )
    order = models.PositiveIntegerField()
    rule_type = models.CharField(max_length=20, choices=RULE_TYPE_CHOICES)
    name = models.CharField(
        max_length=54,
        help_text="Output ROI name (up to 54 chars for Eclipse Clinical-Goal "
                  "naming). Must be unique within the RTStruct or will be "
                  "replaced/renamed.",
    )
    output_action = models.CharField(
        max_length=20,
        choices=OUTPUT_ACTION_CHOICES,
        default="CREATE_NEW",
    )
    output_color = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        help_text="DICOM color string e.g. '255\\0\\0'. Defaults to yellow if blank.",
    )
    output_roi_type = models.CharField(
        max_length=32,
        choices=ROI_TYPE_CHOICES,
        null=True,
        blank=True,
        default="ORGAN",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["pipeline", "order"]
        unique_together = [["pipeline", "order"]]

    def clean(self):
        super().clean()
        if not self.output_color:
            self.output_color = "255\\255\\0"

        if self.rule_type == "BOOLEAN":
            validate_boolean_rule(self)
        elif self.rule_type == "INTENSITY":
            validate_intensity_rule(self)
        elif self.rule_type == "MARGIN":
            validate_margin_rule(self)
        elif self.rule_type == "CROP":
            validate_crop_rule(self)
        elif self.rule_type == "CLEANUP":
            validate_cleanup_rule(self)
        elif self.rule_type == "RING":
            validate_ring_rule(self)
        elif self.rule_type == "OVERLAP":
            validate_overlap_rule(self)
        elif self.rule_type == "EXPAND_SUBTRACT":
            validate_expand_subtract_rule(self)
        elif self.rule_type == "AVOID_MARGIN":
            validate_avoid_margin_rule(self)
        elif self.rule_type == "LATTICE_SPHERE":
            validate_lattice_sphere_rule(self)
        elif self.rule_type == "LATTICE_RODS":
            validate_lattice_rods_rule(self)

    def __str__(self):
        return f"{self.order}. {self.name} ({self.rule_type})"

    def is_intermediate(self) -> bool:
        """True if this rule's output is held in memory and not exported."""
        return self.output_action == "INTERMEDIATE"


class BooleanExpressionNode(models.Model):
    """Self-referential tree for boolean rules."""

    NODE_TYPE_CHOICES = [
        ("OPERATION", "Operation"),
        ("ROI", "ROI Reference"),
    ]
    OPERATION_TYPE_CHOICES = [
        ("UNION", "Union"),
        ("INTERSECTION", "Intersection"),
        ("SUBTRACT", "Subtract"),
        ("XOR", "Exclusive OR"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pipeline_rule = models.ForeignKey(
        PipelineRule,
        on_delete=models.CASCADE,
        related_name="boolean_nodes",
        limit_choices_to={"rule_type": "BOOLEAN"},
    )
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="children",
    )
    node_type = models.CharField(max_length=20, choices=NODE_TYPE_CHOICES)
    operation_type = models.CharField(
        max_length=20,
        choices=OPERATION_TYPE_CHOICES,
        null=True,
        blank=True,
    )
    roi_name = models.CharField(max_length=256, null=True, blank=True)
    order = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["pipeline_rule", "order"]

    def clean(self):
        super().clean()
        if self.node_type == "OPERATION":
            if not self.operation_type:
                raise ValidationError(
                    {"operation_type": "Operation nodes require an operation_type."}
                )
            if self.roi_name:
                raise ValidationError(
                    {"roi_name": "Operation nodes cannot have roi_name."}
                )
        else:
            if not self.roi_name:
                raise ValidationError({"roi_name": "ROI nodes require roi_name."})
            if self.operation_type:
                raise ValidationError(
                    {"operation_type": "ROI nodes cannot have operation_type."}
                )

    def __str__(self):
        if self.node_type == "OPERATION":
            return f"{self.operation_type} node"
        return f"ROI {self.roi_name}"


class IntensityRuleConfig(models.Model):
    """Configuration for an intensity-range rule."""

    SEED_TYPE_CHOICES = [
        ("STRUCTURE", "Structure"),
        ("IMAGE", "Full image"),
        ("BOUNDARY", "Boundary structure"),
    ]

    pipeline_rule = models.OneToOneField(
        PipelineRule,
        on_delete=models.CASCADE,
        related_name="intensity_config",
        limit_choices_to={"rule_type": "INTENSITY"},
    )
    seed_type = models.CharField(max_length=20, choices=SEED_TYPE_CHOICES)
    seed_roi = models.CharField(max_length=256, null=True, blank=True)
    boundary_roi = models.CharField(max_length=256, null=True, blank=True)
    modality_hint = models.CharField(max_length=16, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class IntensityRange(models.Model):
    """A single intensity range inside an intensity rule."""

    intensity_rule = models.ForeignKey(
        IntensityRuleConfig,
        on_delete=models.CASCADE,
        related_name="ranges",
    )
    min_value = models.FloatField()
    max_value = models.FloatField()
    order = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order"]

    def clean(self):
        super().clean()
        if self.min_value >= self.max_value:
            raise ValidationError("min_value must be less than max_value.")


class MarginRuleConfig(models.Model):
    """Configuration for a margin rule."""

    VARIANT_CHOICES = [
        ("UNIFORM", "Uniform"),
        ("ANISOTROPIC", "Anisotropic"),
    ]
    KERNEL_CHOICES = [
        ("ball", "Ball"),
        ("box", "Box"),
        ("cross", "Cross"),
    ]

    pipeline_rule = models.OneToOneField(
        PipelineRule,
        on_delete=models.CASCADE,
        related_name="margin_config",
        limit_choices_to={"rule_type": "MARGIN"},
    )
    variant = models.CharField(max_length=20, choices=VARIANT_CHOICES)
    source = models.CharField(max_length=256)
    margin_mm = models.FloatField(null=True, blank=True)
    margin_x_mm = models.FloatField(null=True, blank=True)
    margin_y_mm = models.FloatField(null=True, blank=True)
    margin_z_mm = models.FloatField(null=True, blank=True)
    kernel_type = models.CharField(
        max_length=16,
        choices=KERNEL_CHOICES,
        default="ball",
        null=True,
        blank=True,
    )
    # Six patient-anatomical directional margins (mm) in the DICOM coordinate
    # system: L/R, A/P, H(=superior)/F(=inferior). A negative value contracts
    # that side. These are the canonical margin fields; the uniform/anisotropic
    # fields above are kept for backward compatibility with existing rules.
    margin_l_mm = models.FloatField(null=True, blank=True)
    margin_r_mm = models.FloatField(null=True, blank=True)
    margin_a_mm = models.FloatField(null=True, blank=True)
    margin_p_mm = models.FloatField(null=True, blank=True)
    margin_h_mm = models.FloatField(null=True, blank=True)
    margin_f_mm = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class CropRuleConfig(models.Model):
    """Configuration for a CROP rule: source − expand(others).

    Semantics: expand (or contract) the ``CropBoundary`` "other" ROIs by the
    six per-direction margins (mm; negative contracts, 0 leaves a side
    unchanged), then subtract that union from the source. Result is
    ``source − expand(boundaries ∪ …)``. With all margins at 0 this is just
    ``source minus the boundaries``.
    """

    pipeline_rule = models.OneToOneField(
        PipelineRule,
        on_delete=models.CASCADE,
        related_name="crop_config",
        limit_choices_to={"rule_type": "CROP"},
    )
    source = models.CharField(max_length=256)
    # Six patient-anatomical directional margins (mm) in the DICOM coordinate
    # system: L/R, A/P, H(=superior)/F(=inferior). A negative value contracts
    # that side. Applied to the UNION of the boundary ("other") ROIs, which
    # are then subtracted from the source.
    margin_l_mm = models.FloatField(null=True, blank=True)
    margin_r_mm = models.FloatField(null=True, blank=True)
    margin_a_mm = models.FloatField(null=True, blank=True)
    margin_p_mm = models.FloatField(null=True, blank=True)
    margin_h_mm = models.FloatField(null=True, blank=True)
    margin_f_mm = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class CropBoundary(models.Model):
    """A single boundary ROI used by a crop rule."""

    crop_rule = models.ForeignKey(
        CropRuleConfig,
        on_delete=models.CASCADE,
        related_name="boundaries",
    )
    boundary_roi = models.CharField(max_length=256)
    order = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order"]


class CleanupRuleConfig(models.Model):
    """Configuration for a cleanup/refinement rule."""

    OPERATION_CHOICES = [
        ("SMOOTH_STRUCTURE", "Smooth Surface"),
        ("GAUSSIAN_SMOOTH", "Gaussian Smooth"),
        ("FILL_HOLES", "Fill Holes"),
        ("REMOVE_SMALL_COMPONENTS", "Remove Small Components"),
        ("KEEP_LARGEST_COMPONENT", "Keep Largest Component"),
        ("KEEP_N_LARGEST_COMPONENT", "Keep N Largest Components"),
        ("CLOSE_GAPS", "Close Gaps"),
        ("REMOVE_PROTRUSIONS", "Remove Protrusions"),
    ]

    pipeline_rule = models.OneToOneField(
        PipelineRule,
        on_delete=models.CASCADE,
        related_name="cleanup_config",
        limit_choices_to={"rule_type": "CLEANUP"},
    )
    operation = models.CharField(max_length=30, choices=OPERATION_CHOICES)
    source = models.CharField(max_length=256)
    smoothing_mm = models.FloatField(null=True, blank=True)
    iterations = models.PositiveIntegerField(null=True, blank=True)
    min_size_mm3 = models.FloatField(null=True, blank=True)
    fully_connected = models.BooleanField(null=True, blank=True)
    sigma_mm = models.FloatField(null=True, blank=True)
    threshold = models.FloatField(null=True, blank=True)
    n = models.PositiveIntegerField(null=True, blank=True)
    gap_size_mm = models.FloatField(null=True, blank=True)
    protrusion_size_mm = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class RingRuleConfig(models.Model):
    """Configuration for a RING (ring/shell) rule: expand(source, d) - source."""

    VARIANT_CHOICES = [
        ("UNIFORM", "Uniform"),
        ("ANISOTROPIC", "Anisotropic"),
    ]
    KERNEL_CHOICES = [
        ("ball", "Ball"),
        ("box", "Box"),
        ("cross", "Cross"),
    ]

    pipeline_rule = models.OneToOneField(
        PipelineRule,
        on_delete=models.CASCADE,
        related_name="ring_config",
        limit_choices_to={"rule_type": "RING"},
    )
    # Legacy uniform/anisotropic fields (kept for backward compatibility with
    # pre-existing rules; no longer editable in the UI).
    variant = models.CharField(max_length=20, choices=VARIANT_CHOICES)
    source = models.CharField(max_length=256)
    thickness_mm = models.FloatField(null=True, blank=True)
    thickness_x_mm = models.FloatField(null=True, blank=True)
    thickness_y_mm = models.FloatField(null=True, blank=True)
    thickness_z_mm = models.FloatField(null=True, blank=True)
    kernel_type = models.CharField(
        max_length=16,
        choices=KERNEL_CHOICES,
        default="ball",
        null=True,
        blank=True,
    )
    # Six patient-anatomical directional thicknesses (mm): L/R, A/P,
    # H(=superior)/F(=inferior). These are the canonical ring fields; the
    # uniform/anisotropic fields above are used only as a read-side fallback
    # when none of these are set.
    thickness_l_mm = models.FloatField(null=True, blank=True)
    thickness_r_mm = models.FloatField(null=True, blank=True)
    thickness_a_mm = models.FloatField(null=True, blank=True)
    thickness_p_mm = models.FloatField(null=True, blank=True)
    thickness_h_mm = models.FloatField(null=True, blank=True)
    thickness_f_mm = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class OverlapRuleConfig(models.Model):
    """Configuration for an OVERLAP rule: source ∩ (union of others)."""

    pipeline_rule = models.OneToOneField(
        PipelineRule,
        on_delete=models.CASCADE,
        related_name="overlap_config",
        limit_choices_to={"rule_type": "OVERLAP"},
    )
    source = models.CharField(max_length=256)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Overlap config for {self.pipeline_rule_id}"


class OverlapOther(models.Model):
    """One selected 'other' structure for an OVERLAP rule (ordered)."""

    overlap_rule = models.ForeignKey(
        OverlapRuleConfig,
        on_delete=models.CASCADE,
        related_name="others",
    )
    other_roi = models.CharField(max_length=256)
    order = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order"]
        unique_together = [("overlap_rule", "order")]

    def __str__(self):
        return f"{self.order}: {self.other_roi}"


class ExpandSubtractRuleConfig(models.Model):
    """Configuration for an EXPAND_SUBTRACT rule: expand(source, d) - others.

    ``others`` (see :class:`ExpandSubtractOther`) is the ordered set of ROIs
    subtracted from the expanded source. The legacy single ``subtract`` field
    is kept for backward compatibility with pre-existing rules and is used only
    as a read-side fallback when no ``others`` rows exist.
    """

    VARIANT_CHOICES = [
        ("UNIFORM", "Uniform"),
        ("ANISOTROPIC", "Anisotropic"),
    ]
    KERNEL_CHOICES = [
        ("ball", "Ball"),
        ("box", "Box"),
        ("cross", "Cross"),
    ]

    pipeline_rule = models.OneToOneField(
        PipelineRule,
        on_delete=models.CASCADE,
        related_name="expand_subtract_config",
        limit_choices_to={"rule_type": "EXPAND_SUBTRACT"},
    )
    # Legacy uniform/anisotropic fields (kept for backward compatibility;
    # no longer editable in the UI).
    variant = models.CharField(max_length=20, choices=VARIANT_CHOICES)
    source = models.CharField(max_length=256)
    # Legacy single subtract structure (pre-dates the multi-others design).
    # Kept for backward compatibility; new rules use the ``others`` rows instead.
    subtract = models.CharField(max_length=256)
    distance_mm = models.FloatField(null=True, blank=True)
    distance_x_mm = models.FloatField(null=True, blank=True)
    distance_y_mm = models.FloatField(null=True, blank=True)
    distance_z_mm = models.FloatField(null=True, blank=True)
    kernel_type = models.CharField(
        max_length=16,
        choices=KERNEL_CHOICES,
        default="ball",
        null=True,
        blank=True,
    )
    # Six patient-anatomical directional distances (mm): L/R, A/P,
    # H(=superior)/F(=inferior). Canonical fields; legacy fields above are a
    # read-side fallback only.
    distance_l_mm = models.FloatField(null=True, blank=True)
    distance_r_mm = models.FloatField(null=True, blank=True)
    distance_a_mm = models.FloatField(null=True, blank=True)
    distance_p_mm = models.FloatField(null=True, blank=True)
    distance_h_mm = models.FloatField(null=True, blank=True)
    distance_f_mm = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class ExpandSubtractOther(models.Model):
    """One selected "other" structure for an EXPAND_SUBTRACT rule (ordered).

    These are the ROIs subtracted from the expanded source (in order).
    """

    expand_subtract_rule = models.ForeignKey(
        ExpandSubtractRuleConfig,
        on_delete=models.CASCADE,
        related_name="others",
    )
    other_roi = models.CharField(max_length=256)
    order = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order"]
        unique_together = [("expand_subtract_rule", "order")]

    def __str__(self):
        return f"{self.order}: {self.other_roi}"


class AvoidMarginRuleConfig(models.Model):
    """Configuration for an AVOID_MARGIN rule: source - expand(avoid, margin)."""

    VARIANT_CHOICES = [
        ("UNIFORM", "Uniform"),
        ("ANISOTROPIC", "Anisotropic"),
    ]
    KERNEL_CHOICES = [
        ("ball", "Ball"),
        ("box", "Box"),
        ("cross", "Cross"),
    ]

    pipeline_rule = models.OneToOneField(
        PipelineRule,
        on_delete=models.CASCADE,
        related_name="avoid_margin_config",
        limit_choices_to={"rule_type": "AVOID_MARGIN"},
    )
    # Legacy uniform/anisotropic fields (kept for backward compatibility;
    # no longer editable in the UI).
    variant = models.CharField(max_length=20, choices=VARIANT_CHOICES)
    source = models.CharField(max_length=256)
    avoid = models.CharField(max_length=256)
    margin_mm = models.FloatField(null=True, blank=True)
    margin_x_mm = models.FloatField(null=True, blank=True)
    margin_y_mm = models.FloatField(null=True, blank=True)
    margin_z_mm = models.FloatField(null=True, blank=True)
    kernel_type = models.CharField(
        max_length=16,
        choices=KERNEL_CHOICES,
        default="ball",
        null=True,
        blank=True,
    )
    # Six patient-anatomical directional margins (mm): L/R, A/P,
    # H(=superior)/F(=inferior). Canonical fields; legacy fields above are a
    # read-side fallback only.
    margin_l_mm = models.FloatField(null=True, blank=True)
    margin_r_mm = models.FloatField(null=True, blank=True)
    margin_a_mm = models.FloatField(null=True, blank=True)
    margin_p_mm = models.FloatField(null=True, blank=True)
    margin_h_mm = models.FloatField(null=True, blank=True)
    margin_f_mm = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class LatticeSphereRuleConfig(models.Model):
    """Configuration for a LATTICE_SPHERE rule (SFRT Lattice Sphere).

    Fills ``source`` with a close-packed lattice of spheres. The optimizer is
    ON by default: a closed-form **perfect-colouring** splits the lattice into
    a maximum High/Low independent set (no two adjacent spheres both High) and
    an **interior-depth offset search** places the High peaks deep in the organ
    (SFRT_INTEGRATION_PLAN §6.11). The auxiliary outputs (high/low/voids/core)
    are derived from the rule's ``name`` (see §6.4).
    """

    PATTERN_CHOICES = [
        ("HCP", "Hexagonal close-packed (default)"),
        ("SCP", "Simple cubic"),
        ("AC", "Alternating cubic (FCC checkerboard)"),
    ]

    pipeline_rule = models.OneToOneField(
        PipelineRule,
        on_delete=models.CASCADE,
        related_name="lattice_sphere_config",
        limit_choices_to={"rule_type": "LATTICE_SPHERE"},
    )
    source = models.CharField(max_length=256)
    pattern = models.CharField(max_length=8, choices=PATTERN_CHOICES, default="HCP")
    radius_mm = models.FloatField()
    spacing_mm = models.FloatField()
    x_shift_mm = models.FloatField(default=0.0)
    y_shift_mm = models.FloatField(default=0.0)
    lateral_spacing_factor = models.FloatField(default=1.0)
    # "Allow partial spheres" threshold (C# VThresh): 100 = full spheres only.
    full_sphere_pct = models.FloatField(default=100.0)
    # Aux-void outputs (single {name}_Voids structure + optional _CoreVoid).
    create_voids = models.BooleanField(default=True)
    # Optimizer block (§6.11): interior-depth offset search over the lattice
    # (the High/Low split itself is a closed-form perfect-colouring, not a
    # solver — so there are no per-trial time limits or a full-shell filter).
    optimize_high_spheres = models.BooleanField(default=True)
    optimize_seed = models.PositiveIntegerField(default=0)
    optimize_coarse = models.PositiveIntegerField(default=30)
    optimize_fine = models.PositiveIntegerField(default=15)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class LatticeRodsRuleConfig(models.Model):
    """Configuration for a LATTICE_RODS rule (SFRT Lattice Rods).

    Fills ``source`` with a 2D grid of (optionally tilted) cylindrical rods.
    ``center_x/y_mm`` / ``z_start`` / ``z_end`` are auto (source-derived) when
    null. ``create_inverse`` adds the aux ROI ``source - rods``.
    """

    pipeline_rule = models.OneToOneField(
        PipelineRule,
        on_delete=models.CASCADE,
        related_name="lattice_rods_config",
        limit_choices_to={"rule_type": "LATTICE_RODS"},
    )
    source = models.CharField(max_length=256)
    radius_mm = models.FloatField(default=10.0)
    spacing_x_mm = models.FloatField(default=30.0)
    spacing_y_mm = models.FloatField(default=30.0)
    offset_x_mm = models.FloatField(default=0.0)
    offset_y_mm = models.FloatField(default=0.0)
    tilt_x_deg = models.FloatField(default=0.0)
    tilt_y_deg = models.FloatField(default=0.0)
    # Isocentre override; null => in-plane centroid of ``source``.
    center_x_mm = models.FloatField(null=True, blank=True)
    center_y_mm = models.FloatField(null=True, blank=True)
    # Slice range override (image slice indices); null => source z-extent.
    z_start = models.IntegerField(null=True, blank=True)
    z_end = models.IntegerField(null=True, blank=True)
    create_inverse = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class SegmentationJob(models.Model):
    """Tracks execution of a pipeline on a specific RTStruct."""

    INPUT_TYPE_CHOICES = [
        ("UPLOAD", "Uploaded RTStruct"),
        ("IMPORT", "Auto-segmented RTStructureFileImport"),
    ]

    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("STARTED", "Started"),
        ("SUCCESS", "Success"),
        ("FAILED", "Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pipeline = models.ForeignKey(
        SegmentationPipeline,
        on_delete=models.PROTECT,
        related_name="jobs",
    )
    input_type = models.CharField(
        max_length=10,
        choices=INPUT_TYPE_CHOICES,
    )
    input_upload = models.ForeignKey(
        "spatial_overlap.RTStructureSetFile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="segmentation_jobs",
    )
    input_import = models.ForeignKey(
        "dicom_handler.RTStructureFileImport",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="segmentation_jobs",
    )
    dicom_series = models.ForeignKey(
        "dicom_handler.DICOMSeries",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="segmentation_jobs",
    )
    destination_node = models.ForeignKey(
        "dicom_server.RemoteDicomNode",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="rule_based_jobs",
        help_text="Remote DICOM node to C-STORE the processed RTStruct back to",
    )
    output_file_path = models.CharField(max_length=512, null=True, blank=True)
    backup_file_path = models.CharField(max_length=512, null=True, blank=True)
    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default="PENDING",
    )
    error_message = models.TextField(null=True, blank=True)
    result_summary = models.JSONField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Job {self.id} - {self.pipeline.name} ({self.status})"


class RuleStep(models.Model):
    """Execution record for one pipeline rule within a job (one chain step)."""

    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("RUNNING", "Running"),
        ("SUCCESS", "Success"),
        ("FAILED", "Failed"),
    ]

    job = models.ForeignKey(
        SegmentationJob,
        on_delete=models.CASCADE,
        related_name="steps",
    )
    rule = models.ForeignKey(
        PipelineRule,
        on_delete=models.CASCADE,
    )
    order = models.PositiveIntegerField()
    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default="PENDING",
    )
    output_roi_name = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        help_text="ROI name actually written (may carry a dedup suffix).",
    )
    extra_output_roi_names = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Auxiliary ROI names written by this rule (SFRT Lattice Sphere/Rods "
            "high/low/voids/core/inverse). Unioned into the job's created_rois "
            "so they are registered UNAPPROVED."
        ),
    )
    error = models.TextField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["job", "order"]
        constraints = [
            models.UniqueConstraint(
                fields=["job", "order"],
                name="uniq_rulestep_job_order",
            ),
        ]

    def __str__(self):
        return f"Job {self.job_id} step {self.order} ({self.status})"
