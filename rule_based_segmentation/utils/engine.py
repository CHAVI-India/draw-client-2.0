"""Pipeline execution engine for rule-based segmentation."""

import logging
import os
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import numpy as np
import SimpleITK as sitk

from dicom_handler.models import DICOMSeries
from dicom_handler.utils.structure_generation import (
    OperationExecutionError,
    execute_operation,
    lattice_aux_color,
)

from ..models import PipelineRule
from .expression_evaluator import (
    RuleEvaluationError,
    collect_boolean_roi_names,
    evaluate_boolean_tree,
    get_boolean_root,
)
from .rtstruct_io import (
    RTStructBuilder,
    add_mask_as_roi,
    load_roi_masks,
    load_rtstruct_and_image,
    regenerate_instance_uids,
    save_rtstruct,
    _rtutils_to_sitk_array,
)

logger = logging.getLogger(__name__)

# Eclipse Clinical-Goal naming allows up to 54 characters. This is the cap
# applied when a dedup suffix would otherwise push a renamed ROI over the limit.
RULE_NAME_LIMIT = 54


def _trim_to_limit(base: str, suffix: int, limit: int) -> str:
    """Build '<base>_<suffix>' truncated so the total length is <= limit."""
    tail = f"_{suffix}"
    return f"{base[: limit - len(tail)]}{tail}"


_MISSING = object()  # sentinel: not present in the mask cache


class LazyMaskCache:
    """Dict-like mask store that decodes ROI contours **lazily**.

    ``load_roi_masks`` eagerly decodes *every* ROI contour into a mask. For a
    RTStruct with 50+ ROIs that dominates a pipeline step (roughly 1.2s per
    ROI × 52 ≈ 64s), even though a single rule only touches the few structures
    it references. This cache decodes a contour on first access and reuses it
    afterwards.

    * ``keys()`` / ``__contains__`` list the known structure names without
      decoding any mask (cheap).
    * ``__getitem__(name)`` decodes the named ROI on demand and caches it.
    * ``__setitem__(name, mask)`` stores rule-produced masks (already SimpleITK
      images, no decode needed).

    The object supports the subset of the dict API the engine actually uses
    (``keys``, ``__contains__``, ``__getitem__``, ``__setitem__``, ``get``).
    """

    def __init__(self, rtstruct: RTStructBuilder, ct_image: sitk.Image):
        self._rtstruct = rtstruct
        self._ct_image = ct_image
        self._cache: Dict[str, sitk.Image] = {}
        self._roi_names = frozenset(rtstruct.get_roi_names())

    def keys(self):
        return set(self._roi_names) | set(self._cache)

    def __contains__(self, name: str) -> bool:
        return name in self._cache or name in self._roi_names

    def __getitem__(self, name: str) -> sitk.Image:
        cached = self._cache.get(name, _MISSING)
        if cached is not _MISSING:
            return cached
        if name in self._roi_names:
            mask_array = self._rtstruct.get_roi_mask_by_name(name)  # (Y, X, Z)
            mask = _rtutils_to_sitk_array(mask_array, self._ct_image)
            self._cache[name] = mask
            return mask
        raise KeyError(name)

    def __setitem__(self, name: str, mask: sitk.Image) -> None:
        self._cache[name] = mask

    def get(self, name: str, default=None):
        try:
            return self[name]
        except KeyError:
            return default

    def __len__(self) -> int:
        return len(self.keys())

    def __iter__(self):
        return iter(self.keys())


class SegmentationEngine:
    """Execute a SegmentationPipeline on an RTStruct."""

    def __init__(self, rtstruct_path: str, series_instance_uid: str):
        self.rtstruct_path = rtstruct_path
        self.rtstruct, self.image, self.series = load_rtstruct_and_image(
            rtstruct_path, series_instance_uid
        )
        self.available_masks = LazyMaskCache(self.rtstruct, self.image)
        self.summary: Dict[str, Any] = {
            "created_rois": [],
            "replaced_rois": [],
            "intermediate_rois": [],
            "failed_rules": [],
        }
        # Names of auxiliary ROIs written by the most recent run_rule call
        # (SFRT Lattice Sphere/Rods high/low/voids/core/inverse). Read by the
        # callers (job_service / inline runner) for approval bookkeeping.
        self.last_aux_roi_names: List[str] = []

    @classmethod
    def from_workdir(cls, workdir_root: str) -> "SegmentationEngine":
        """
        Load engine state from a job work dir (see utils/job_workdir.py).

        Loads working.dcm (all previously completed rules applied) against the
        persisted instance copies in <workdir_root>/images, and the reference
        image from the NifTI cache. self.series is None — no rule evaluation
        path requires the DICOMSeries object.
        """
        images_dir = os.path.join(workdir_root, "images")
        working_path = os.path.join(workdir_root, "working.dcm")
        rtstruct = RTStructBuilder.create_from(
            dicom_series_path=images_dir,
            rt_struct_path=working_path,
        )
        image = sitk.ReadImage(os.path.join(workdir_root, "image.nii.gz"))
        engine = cls.__new__(cls)
        engine.rtstruct_path = working_path
        engine.rtstruct = rtstruct
        engine.image = image
        engine.series = None
        engine.available_masks = LazyMaskCache(rtstruct, image)
        # INTERMEDIATE (not-exported) rule outputs are persisted under
        # <root>/intermediate/ (never in working.dcm) so that later steps —
        # each running in its own process — can resolve them by name.
        from .job_workdir import load_intermediate_masks

        for name, mask in load_intermediate_masks(workdir_root).items():
            engine.available_masks[name] = mask
        engine.summary = {
            "created_rois": [],
            "replaced_rois": [],
            "intermediate_rois": [],
            "failed_rules": [],
        }
        return engine

    @classmethod
    def from_rtstruct(cls, rtstruct, image, series=None) -> "SegmentationEngine":
        """Build an engine around in-memory objects (no file, no work dir).

        Used by :class:`inline_runner.InlineSegmentationRunner` to evaluate a
        list of rules against an already-loaded RTStruct + reference image, so
        generated ROIs can be folded into an existing structure set in place.
        """
        engine = cls.__new__(cls)
        engine.rtstruct_path = None
        engine.rtstruct = rtstruct
        engine.image = image
        engine.series = series
        engine.available_masks = LazyMaskCache(rtstruct, image)
        engine.summary = {
            "created_rois": [],
            "replaced_rois": [],
            "intermediate_rois": [],
            "failed_rules": [],
        }
        return engine

    def run_pipeline(
        self,
        pipeline,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        output_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Execute all rules in the pipeline in order.

        Args:
            pipeline: SegmentationPipeline instance.
            progress_callback: Optional callback(current, total, message).
            output_path: Optional path to save the modified RTStruct. If not
                provided, the input file is overwritten in-place.

        Returns:
            Summary dictionary.
        """
        rules = list(pipeline.rules.all().order_by("order"))
        self._validate_rule_inputs(rules)

        total = len(rules)
        for idx, rule in enumerate(rules, start=1):
            if progress_callback:
                progress_callback(idx, total, f"Processing rule {idx}/{total}: {rule.name}")

            try:
                output_name = self.run_rule(rule)
                if rule.output_action == "INTERMEDIATE":
                    # already recorded in intermediate_rois by _add_rule_output_to_rtstruct
                    pass
                elif rule.output_action == "REPLACE_EXISTING":
                    self.summary["replaced_rois"].append(output_name)
                else:
                    self.summary["created_rois"].append(output_name)
            except Exception as e:
                logger.error(f"Rule {rule.order} ({rule.name}) failed: {e}")
                self.summary["failed_rules"].append(
                    {"order": rule.order, "name": rule.name, "error": str(e)}
                )
                raise

        self.summary["sop_instance_uid"], self.summary["series_instance_uid"] = (
            regenerate_instance_uids(self.rtstruct)
        )
        save_rtstruct(self.rtstruct, output_path or self.rtstruct_path)
        return self.summary

    def _validate_rule_inputs(self, rules: List[PipelineRule]) -> None:
        """Ensure all referenced structures exist or are produced by earlier rules."""
        produced: Set[str] = set(self.available_masks.keys())

        for rule in rules:
            required = self._collect_required_structures(rule)
            missing = required - produced
            if missing:
                raise RuleEvaluationError(
                    f"Rule '{rule.name}' references missing structures: {sorted(missing)}"
                )
            produced.add(rule.name)

    def _collect_required_structures(self, rule: PipelineRule) -> Set[str]:
        """Collect all structure names referenced by a rule.

        Raises a descriptive ``RuleEvaluationError`` when a source-based rule is
        missing the input it needs (an empty/absent ``source`` or a required
        secondary structure), so a bad rule fails here with a clear message
        instead of a cryptic ``KeyError`` deep inside the evaluator.
        """
        names: Set[str] = set()
        rt = rule.rule_type

        if rt == "EMPTY":
            return names

        if rt == "BOOLEAN":
            try:
                root = get_boolean_root(rule)
                names.update(collect_boolean_roi_names(root))
            except RuleEvaluationError:
                pass
            return names

        if rt == "INTENSITY":
            config = getattr(rule, "intensity_config", None)
            if config is None:
                return names
            if config.seed_type == "STRUCTURE" and not config.seed_roi:
                raise RuleEvaluationError(
                    f"Intensity rule '{rule.name}' is seeded from a structure "
                    "but no seed ROI is selected."
                )
            if config.seed_type == "BOUNDARY" and not config.boundary_roi:
                raise RuleEvaluationError(
                    f"Intensity rule '{rule.name}' is seeded from a boundary "
                    "structure but no boundary ROI is selected."
                )
            if config.seed_type == "STRUCTURE" and config.seed_roi:
                names.add(config.seed_roi)
            if config.boundary_roi:
                names.add(config.boundary_roi)
            return names

        if rt in ("MARGIN", "CLEANUP", "RING"):
            config = getattr(rule, f"{rt.lower()}_config", None)
            if config is None or not config.source:
                raise RuleEvaluationError(
                    f"{rt} rule '{rule.name}' needs a source structure "
                    "(the source field is empty)."
                )
            names.add(config.source)
            return names

        if rt == "CROP":
            config = getattr(rule, "crop_config", None)
            if config is None or not config.source:
                raise RuleEvaluationError(
                    f"Crop rule '{rule.name}' needs a source structure "
                    "(the source field is empty)."
                )
            names.add(config.source)
            boundaries = list(config.boundaries.all())
            if not boundaries:
                raise RuleEvaluationError(
                    f"Crop rule '{rule.name}' needs at least one boundary structure."
                )
            names.update(b.boundary_roi for b in boundaries)
            return names

        if rt == "OVERLAP":
            config = getattr(rule, "overlap_config", None)
            if config is None or not config.source:
                raise RuleEvaluationError(
                    f"Overlap rule '{rule.name}' needs a source structure "
                    "(the source field is empty)."
                )
            names.add(config.source)
            others = list(config.others.all())
            if not others:
                raise RuleEvaluationError(
                    f"Overlap rule '{rule.name}' needs at least one other structure."
                )
            names.update(o.other_roi for o in others)
            return names

        if rt == "EXPAND_SUBTRACT":
            config = getattr(rule, "expand_subtract_config", None)
            if config is None or not config.source:
                raise RuleEvaluationError(
                    "Expand & Subtract rule "
                    f"'{rule.name}' needs a source structure (the source field is empty)."
                )
            names.add(config.source)
            other_rois = [o.other_roi for o in config.others.all().order_by("order")]
            if not other_rois and config.subtract:
                other_rois = [config.subtract]
            if not other_rois:
                raise RuleEvaluationError(
                    f"Expand & Subtract rule '{rule.name}' needs at least one other structure."
                )
            names.update(other_rois)
            return names

        if rt == "AVOID_MARGIN":
            config = getattr(rule, "avoid_margin_config", None)
            if config is None or not config.source:
                raise RuleEvaluationError(
                    f"Avoid-with-Margin rule '{rule.name}' needs a source structure "
                    "(the source field is empty)."
                )
            names.add(config.source)
            if not config.avoid:
                raise RuleEvaluationError(
                    f"Avoid-with-Margin rule '{rule.name}' needs an avoid structure."
                )
            names.add(config.avoid)
            return names

        if rt in ("LATTICE_SPHERE", "LATTICE_RODS"):
            accessor = "lattice_sphere_config" if rt == "LATTICE_SPHERE" else "lattice_rods_config"
            config = getattr(rule, accessor, None)
            if config is None or not config.source:
                raise RuleEvaluationError(
                    f"{rt} rule '{rule.name}' needs a source structure "
                    "(the source field is empty)."
                )
            names.add(config.source)
            return names

        return names

    def _evaluate_rule(self, rule: PipelineRule) -> sitk.Image:
        if rule.rule_type == "EMPTY":
            return self._empty_mask()
        if rule.rule_type == "BOOLEAN":
            return self._evaluate_boolean_rule(rule)
        if rule.rule_type == "INTENSITY":
            return self._evaluate_intensity_rule(rule)
        if rule.rule_type == "MARGIN":
            return self._evaluate_margin_rule(rule)
        if rule.rule_type == "CROP":
            return self._evaluate_crop_rule(rule)
        if rule.rule_type == "CLEANUP":
            return self._evaluate_cleanup_rule(rule)
        if rule.rule_type == "RING":
            return self._evaluate_ring_rule(rule)
        if rule.rule_type == "OVERLAP":
            return self._evaluate_overlap_rule(rule)
        if rule.rule_type == "EXPAND_SUBTRACT":
            return self._evaluate_expand_subtract_rule(rule)
        if rule.rule_type == "AVOID_MARGIN":
            return self._evaluate_avoid_margin_rule(rule)
        if rule.rule_type == "LATTICE_SPHERE":
            return self._evaluate_lattice_sphere_rule(rule)
        if rule.rule_type == "LATTICE_RODS":
            return self._evaluate_lattice_rods_rule(rule)
        raise RuleEvaluationError(f"Unknown rule type: {rule.rule_type}")

    def _empty_mask(self) -> sitk.Image:
        """A zero-voxel mask matching the reference image geometry.

        Used by the EMPTY rule type, which creates an (empty) additional
        structure that references no input ROI and carries no config.
        """
        image = self.image
        size = image.GetSize()  # (X, Y, Z)
        arr = np.zeros((size[2], size[1], size[0]), dtype=np.uint8)  # (Z, Y, X)
        mask = sitk.GetImageFromArray(arr)
        mask.CopyInformation(image)
        return mask

    def _evaluate_boolean_rule(self, rule: PipelineRule) -> sitk.Image:
        root = get_boolean_root(rule)
        return evaluate_boolean_tree(root, self.available_masks)

    def _evaluate_intensity_rule(self, rule: PipelineRule) -> sitk.Image:
        config = rule.intensity_config
        seed_mask = None
        boundary_mask = None

        if config.seed_type == "STRUCTURE" and config.seed_roi:
            seed_mask = self.available_masks[config.seed_roi]
        elif config.seed_type == "BOUNDARY" and config.boundary_roi:
            seed_mask = self.available_masks[config.boundary_roi]

        if config.boundary_roi:
            boundary_mask = self.available_masks[config.boundary_roi]

        ranges = [{"min": r.min_value, "max": r.max_value} for r in config.ranges.all()]
        return execute_operation(
            "intensity_range",
            {"seed": seed_mask, "boundary": boundary_mask},
            {"ranges": ranges},
            image=self.image,
        )

    def _directional_margin_params(self, config, prefix: str) -> Dict[str, Any]:
        """Build margin params from the six patient-anatomical directional
        fields (``{prefix}_l_mm`` ... ``{prefix}_f_mm``; for the generic
        margin rule, negative = contract).

        Falls back to the legacy uniform/anisotropic params for pre-existing
        rules that have no directional values set, so they keep working.
        """
        keys = ("l", "r", "a", "p", "h", "f")
        directional = self._six_directional_params(config, prefix)
        if any(directional.values()):
            return directional
        return {
            "variant": config.variant,
            f"{prefix}_mm": getattr(config, f"{prefix}_mm") or 0.0,
            f"{prefix}_x_mm": getattr(config, f"{prefix}_x_mm") or 0.0,
            f"{prefix}_y_mm": getattr(config, f"{prefix}_y_mm") or 0.0,
            f"{prefix}_z_mm": getattr(config, f"{prefix}_z_mm") or 0.0,
            "kernel_type": config.kernel_type or "ball",
        }

    @staticmethod
    def _six_directional_params(config, prefix: str) -> Dict[str, float]:
        """The six patient-anatomical directional params
        (``{prefix}_l_mm`` ... ``{prefix}_f_mm``), 0.0 when unset.

        Used for rules that have ONLY the six directional fields (no legacy
        uniform/anisotropic fallback), e.g. Crop-to-Boundary.
        """
        keys = ("l", "r", "a", "p", "h", "f")
        return {
            f"{prefix}_{k}_mm": (getattr(config, f"{prefix}_{k}_mm") or 0.0)
            for k in keys
        }

    def _evaluate_margin_rule(self, rule: PipelineRule) -> sitk.Image:
        config = rule.margin_config
        source_mask = self.available_masks[config.source]
        self._ensure_mask_not_empty(source_mask, config.source)
        params = self._directional_margin_params(config, "margin")
        return execute_operation("margin", {"source": source_mask}, params)

    def _evaluate_ring_rule(self, rule: PipelineRule) -> sitk.Image:
        """Ring/shell: expand(source, thickness) - source."""
        config = rule.ring_config
        source_mask = self.available_masks[config.source]
        self._ensure_mask_not_empty(source_mask, config.source)
        params = self._directional_margin_params(config, "thickness")
        if self._params_all_zero(params, "thickness"):
            raise RuleEvaluationError(
                f"Ring/Shell rule '{rule.name}' has zero thickness (all direction "
                "thicknesses are 0); the shell would be empty. Set a per-direction "
                "thickness."
            )
        return execute_operation("ring", {"source": source_mask}, params)

    def _evaluate_overlap_rule(self, rule: PipelineRule) -> sitk.Image:
        """Overlap: source ∩ (other1 ∪ other2 ∪ …)."""
        config = rule.overlap_config
        source_mask = self.available_masks[config.source]
        others = list(config.others.values_list("other_roi", flat=True).order_by("order"))
        if not others:
            raise RuleEvaluationError("Overlap rule requires at least one other structure.")
        roles = {"source": source_mask, "others": [self.available_masks[n] for n in others]}
        return execute_operation("overlap", roles, {})

    def _params_all_zero(self, params: Dict[str, Any], prefix: str) -> bool:
        """True if a margin-like rule's distances/margins are all unset/zero.

        Used to catch the silent no-op trap: an expand/ring/avoid with no
        distance set produces an identical (or empty) result that looks like
        the input structure rather than a derived one. ``params`` is the dict
        returned by :meth:`_directional_margin_params` (six-directional or the
        legacy uniform/anisotropic fallback).
        """
        keys = ("l", "r", "a", "p", "h", "f")
        if any(f"{prefix}_{k}_mm" in params for k in keys):
            return not any(params.get(f"{prefix}_{k}_mm") for k in keys)
        if params.get("variant") == "ANISOTROPIC":
            return not (
                params.get(f"{prefix}_x_mm")
                or params.get(f"{prefix}_y_mm")
                or params.get(f"{prefix}_z_mm")
            )
        return not params.get(f"{prefix}_mm")

    def _evaluate_expand_subtract_rule(self, rule: PipelineRule) -> sitk.Image:
        """Expand & Subtract: expand(source, distance) − (others ∪ …).

        The source is expanded by the six per-direction distances, then the
        (union of) other structure(s) are subtracted from it. Falls back to the
        legacy single ``subtract`` field when no ``others`` rows exist.
        """
        config = rule.expand_subtract_config
        source_mask = self.available_masks[config.source]
        self._ensure_mask_not_empty(source_mask, config.source)
        params = self._directional_margin_params(config, "distance")
        if self._params_all_zero(params, "distance"):
            raise RuleEvaluationError(
                f"Expand & Subtract rule '{rule.name}' has no expansion distance "
                "set (all direction distances are 0); the result would equal the "
                "source structure. Set a per-direction distance."
            )
        other_rois = [o.other_roi for o in config.others.all().order_by("order")]
        if not other_rois and config.subtract:
            other_rois = [config.subtract]
        if not other_rois:
            raise RuleEvaluationError(
                f"Expand & Subtract rule '{rule.name}' needs at least one other structure."
            )
        others_masks = []
        for roi in other_rois:
            m = self.available_masks[roi]
            if not np.any(sitk.GetArrayFromImage(m)):
                logger.warning(
                    f"Expand & Subtract rule '{rule.name}': other structure "
                    f"'{roi}' is empty; it will have no effect."
                )
            others_masks.append(m)
        roles = {"source": source_mask, "others": others_masks}
        return execute_operation("expand_subtract", roles, params)

    def _evaluate_avoid_margin_rule(self, rule: PipelineRule) -> sitk.Image:
        """Avoid with Margin: source - expand(avoid, margin)."""
        config = rule.avoid_margin_config
        source_mask = self.available_masks[config.source]
        self._ensure_mask_not_empty(source_mask, config.source)
        avoid_mask = self.available_masks[config.avoid]
        self._ensure_mask_not_empty(avoid_mask, config.avoid)
        params = self._directional_margin_params(config, "margin")
        if self._params_all_zero(params, "margin"):
            raise RuleEvaluationError(
                f"Avoid with Margin rule '{rule.name}' has a zero margin (all "
                "direction margins are 0); nothing would be avoided. Set a "
                "per-direction margin."
            )
        roles = {"source": source_mask, "avoid": avoid_mask}
        return execute_operation("avoid_margin", roles, params)

    # ---- SFRT lattice rules ("Lattice Sphere" / "Lattice Rods") ----------

    _SPHERE_PARAM_FIELDS = (
        "pattern", "radius_mm", "spacing_mm", "x_shift_mm", "y_shift_mm",
        "lateral_spacing_factor", "full_sphere_pct", "optimize_high_spheres",
        "optimize_seed", "optimize_coarse", "optimize_fine",
    )

    def _lattice_sphere_params(self, config) -> Dict[str, Any]:
        """Build the catalog/sfert param dict from a LatticeSphere config.

        One dict is shared by the primary + all aux sphere ops so they hit the
        same sfert placement cache entry (the optimizer runs exactly once).
        """
        return {f: getattr(config, f) for f in self._SPHERE_PARAM_FIELDS}

    @staticmethod
    def _mask_nonempty(mask: sitk.Image) -> bool:
        return bool(np.any(sitk.GetArrayFromImage(mask) > 0))

    def _evaluate_lattice_sphere_rule(self, rule: PipelineRule) -> sitk.Image:
        """Lattice Sphere: fill source with a close-packed sphere lattice."""
        config = rule.lattice_sphere_config
        source_mask = self.available_masks[config.source]
        self._ensure_mask_not_empty(source_mask, config.source)
        roles = {"source": source_mask}
        return execute_operation(
            "lattice_sphere", roles, self._lattice_sphere_params(config),
            image=self.image,
        )

    def _evaluate_lattice_rods_rule(self, rule: PipelineRule) -> sitk.Image:
        """Lattice Rods: fill source with a 2D grid of cylindrical rods."""
        config = rule.lattice_rods_config
        source_mask = self.available_masks[config.source]
        self._ensure_mask_not_empty(source_mask, config.source)
        params = {
            "radius_mm": config.radius_mm,
            "spacing_x_mm": config.spacing_x_mm,
            "spacing_y_mm": config.spacing_y_mm,
            "offset_x_mm": config.offset_x_mm,
            "offset_y_mm": config.offset_y_mm,
            "tilt_x_deg": config.tilt_x_deg,
            "tilt_y_deg": config.tilt_y_deg,
            "center_x_mm": config.center_x_mm,
            "center_y_mm": config.center_y_mm,
            "z_start": config.z_start,
            "z_end": config.z_end,
        }
        roles = {"source": source_mask}
        return execute_operation("lattice_rods", roles, params, image=self.image)

    def _lattice_aux_outputs(self, rule: PipelineRule, source_mask: sitk.Image, primary_mask: sitk.Image) -> Dict[str, sitk.Image]:
        """Evaluate the requested, non-empty auxiliary SFRT outputs.

        Returns an ordered ``{suffix: mask}`` mapping, where suffix is one of
        ``High`` / ``Low`` / ``Voids`` / ``CoreVoid`` / ``Inverse``. Only
        outputs the config requests AND that are non-empty are returned, so
        empty ROIs are never written. Aux sphere ops reuse the primary op's
        cached placement (same source mask + params), so the optimizer is not
        re-run.
        """
        out: Dict[str, sitk.Image] = {}
        if rule.rule_type == "LATTICE_SPHERE":
            config = rule.lattice_sphere_config
            params = self._lattice_sphere_params(config)
            roles = {"source": source_mask}
            if config.optimize_high_spheres:
                high = execute_operation("lattice_high", roles, params, image=self.image)
                if self._mask_nonempty(high):
                    out["High"] = high
                low = execute_operation("lattice_low", roles, params, image=self.image)
                if self._mask_nonempty(low):
                    out["Low"] = low
            if config.create_voids:
                voids = execute_operation("lattice_voids", roles, params, image=self.image)
                if self._mask_nonempty(voids):
                    out["Voids"] = voids
                core = execute_operation("lattice_core_voids", roles, params, image=self.image)
                if self._mask_nonempty(core):
                    out["CoreVoid"] = core
        elif rule.rule_type == "LATTICE_RODS":
            config = rule.lattice_rods_config
            if config.create_inverse:
                inverse = execute_operation(
                    "subtract", {"primary": source_mask, "others": [primary_mask]},
                    {},
                )
                if self._mask_nonempty(inverse):
                    out["Inverse"] = inverse
        return out

    def _evaluate_crop_rule(self, rule: PipelineRule) -> sitk.Image:
        """Crop: source − expand(boundaries ∪ …).

        The source is kept; the boundary ("other") structures are first
        expanded (or contracted) by the six per-direction margins, then their
        union is subtracted from the source. With all margins at 0 this is
        plain ``source − (boundaries)``.
        """
        config = rule.crop_config
        source_mask = self.available_masks[config.source]
        self._ensure_mask_not_empty(source_mask, config.source)
        boundaries = [self.available_masks[b.boundary_roi] for b in config.boundaries.all()]
        for b in boundaries:
            self._ensure_mask_not_empty(b, "(crop boundary)")
        params = self._six_directional_params(config, "margin")
        roles = {"source": source_mask, "boundaries": boundaries}
        return execute_operation("crop_to_boundary", roles, params)

    def _evaluate_cleanup_rule(self, rule: PipelineRule) -> sitk.Image:
        config = rule.cleanup_config
        source_mask = self.available_masks[config.source]
        self._ensure_mask_not_empty(source_mask, config.source)
        operation = config.operation

        if operation == "SMOOTH_STRUCTURE":
            return execute_operation(
                "smooth",
                {"source": source_mask},
                {"smoothing_mm": config.smoothing_mm or 2.0,
                 "iterations": config.iterations or 1},
            )
        if operation == "GAUSSIAN_SMOOTH":
            return execute_operation(
                "gaussian_smooth",
                {"source": source_mask},
                {"sigma_mm": config.sigma_mm or 1.0,
                 "threshold": config.threshold if config.threshold is not None else 0.5},
            )
        if operation == "FILL_HOLES":
            return execute_operation(
                "fill_holes",
                {"source": source_mask},
                {"fully_connected": config.fully_connected or False},
            )
        if operation == "REMOVE_SMALL_COMPONENTS":
            return execute_operation(
                "remove_small_components",
                {"source": source_mask},
                {"min_size_mm3": config.min_size_mm3 or 100.0},
            )
        if operation == "KEEP_LARGEST_COMPONENT":
            return execute_operation("keep_largest", {"source": source_mask}, {})
        if operation == "KEEP_N_LARGEST_COMPONENT":
            return execute_operation(
                "keep_n_largest", {"source": source_mask}, {"n": config.n or 1}
            )
        if operation == "CLOSE_GAPS":
            return execute_operation(
                "close_gaps", {"source": source_mask},
                {"gap_size_mm": config.gap_size_mm or 2.0},
            )
        if operation == "REMOVE_PROTRUSIONS":
            return execute_operation(
                "remove_protrusions", {"source": source_mask},
                {"protrusion_size_mm": config.protrusion_size_mm or 2.0},
            )

        raise RuleEvaluationError(f"Unknown cleanup operation: {operation}")

    def run_rule(self, rule: PipelineRule) -> str:
        """
        Evaluate a single rule and append its output to the in-memory RTStruct.

        Returns the (possibly dedup-suffixed) output ROI name. Does not save
        the RTStruct — persistence is the caller's job (see JobWorkdir).
        """
        self._validate_rule_inputs([rule])
        try:
            mask = self._evaluate_rule(rule)
        except OperationExecutionError as e:
            raise RuleEvaluationError(
                f"Rule '{rule.name}' ({rule.rule_type}) failed: {e}"
            ) from e
        self.available_masks[rule.name] = mask
        primary_name = self._add_rule_output_to_rtstruct(rule, mask)
        # SFRT auxiliary outputs (Lattice Sphere high/low/voids/core, Lattice
        # Rods inverse). Written only for CREATE_NEW/REPLACE rules; recorded in
        # self.last_aux_roi_names for approval bookkeeping.
        self.last_aux_roi_names = []
        if rule.rule_type in ("LATTICE_SPHERE", "LATTICE_RODS") and \
                rule.output_action != "INTERMEDIATE":
            source_name = self._resolve_source_name(rule)
            source_mask = self.available_masks[source_name]
            try:
                aux = self._lattice_aux_outputs(rule, source_mask, mask)
            except OperationExecutionError as e:
                raise RuleEvaluationError(
                    f"Rule '{rule.name}' ({rule.rule_type}) aux outputs failed: {e}"
                ) from e
            for suffix, aux_mask in aux.items():
                aux_name = self._add_aux_roi(rule, primary_name, suffix, aux_mask)
                self.last_aux_roi_names.append(aux_name)
        return primary_name

    def _ensure_mask_not_empty(self, mask: sitk.Image, name: str) -> None:
        """Raise a clear error if a referenced structure mask contains no voxels."""
        arr = sitk.GetArrayFromImage(mask)
        if not np.any(arr):
            raise RuleEvaluationError(
                f"Structure '{name}' is empty (no segmented voxels). "
                "Margin or cleanup operations cannot be applied to an empty structure."
            )

    def _add_rule_output_to_rtstruct(self, rule: PipelineRule, mask: sitk.Image) -> str:
        color = self._parse_color(rule.output_color)
        name = rule.name

        if rule.output_action == "INTERMEDIATE":
            # Hold in memory for later rules; do NOT write to the RTStruct.
            self.available_masks[name] = mask
            if name not in self.summary["intermediate_rois"]:
                self.summary["intermediate_rois"].append(name)
            return name

        # CREATE_NEW outputs must be unique in the RTStruct. If the name
        # already exists, append a numeric suffix to avoid duplicates.
        if rule.output_action == "CREATE_NEW" and name in self.rtstruct.get_roi_names():
            suffix = 1
            base = name
            while f"{base}_{suffix}" in self.rtstruct.get_roi_names():
                suffix += 1
            name = _trim_to_limit(base, suffix, RULE_NAME_LIMIT)
            logger.warning(
                f"ROI name '{rule.name}' already exists; renamed output to '{name}'"
            )

        self.available_masks[name] = mask
        roi_type = rule.output_roi_type or "ORGAN"
        # Lattice rules always produce PTV ROIs (the UI hides the type picker).
        if rule.rule_type in ("LATTICE_SPHERE", "LATTICE_RODS"):
            roi_type = "PTV"
        # When a rule leaves color/type unset, inherit them from its primary
        # source structure so a derived PTV keeps the PTV's color/type instead
        # of falling back to the yellow / ORGAN default.
        if not rule.output_color or not rule.output_roi_type:
            source_name = self._resolve_source_name(rule)
            if source_name:
                src_color, src_type = self._read_roi_color_type(source_name)
                if not rule.output_color and src_color:
                    color = src_color
                if not rule.output_roi_type and src_type:
                    roi_type = src_type
        add_mask_as_roi(
            self.rtstruct,
            mask,
            name,
            color,
            roi_type=roi_type,
            replace_existing=(rule.output_action == "REPLACE_EXISTING"),
        )
        return name

    def _add_aux_roi(self, rule: PipelineRule, base_name: str, suffix: str, mask: sitk.Image) -> str:
        """Write one SFRT auxiliary ROI named ``{base_name}_{suffix}``.

        Always CREATE_NEW with the same dedup rule as the primary. Inherits the
        rule's color/type, falling back to the source structure's (exactly like
        the primary). Returns the (possibly dedup-suffixed) name written.
        """
        base = f"{base_name}_{suffix}"
        if len(base) > RULE_NAME_LIMIT:
            base = base[:RULE_NAME_LIMIT]
        if base in self.rtstruct.get_roi_names():
            n = 1
            while f"{base}_{n}" in self.rtstruct.get_roi_names():
                n += 1
            name = _trim_to_limit(base, n, RULE_NAME_LIMIT)
        else:
            name = base
        if rule.rule_type in ("LATTICE_SPHERE", "LATTICE_RODS"):
            # The derived ROIs get a triadic colour derived from the rule's base
            # colour (the user picks one colour; the engine derives the triad),
            # and are PTV. No source-inheritance for the aux ROIs.
            base_color = self._parse_color(rule.output_color)
            color = list(lattice_aux_color(base_color, suffix))
            roi_type = "PTV"
        else:
            color = self._parse_color(rule.output_color)
            roi_type = rule.output_roi_type or "ORGAN"
            if not rule.output_color or not rule.output_roi_type:
                source_name = self._resolve_source_name(rule)
                if source_name:
                    src_color, src_type = self._read_roi_color_type(source_name)
                    if not rule.output_color and src_color:
                        color = src_color
                    if not rule.output_roi_type and src_type:
                        roi_type = src_type
        self.available_masks[name] = mask
        add_mask_as_roi(
            self.rtstruct,
            mask,
            name,
            color,
            roi_type=roi_type,
            replace_existing=False,
        )
        return name

    def _resolve_source_name(self, rule: PipelineRule) -> Optional[str]:
        """Return the primary input structure name a rule derives from.

        Used to inherit color/type when the rule leaves them unset.
        """
        if rule.rule_type == "BOOLEAN":
            try:
                root = get_boolean_root(rule)
                names = collect_boolean_roi_names(root)
                return sorted(names)[0] if names else None
            except RuleEvaluationError:
                return None
        if rule.rule_type == "INTENSITY":
            config = getattr(rule, "intensity_config", None)
            if config:
                return config.seed_roi or config.boundary_roi
            return None
        accessor = {
            "MARGIN": "margin_config",
            "CLEANUP": "cleanup_config",
            "CROP": "crop_config",
            "RING": "ring_config",
            "OVERLAP": "overlap_config",
            "EXPAND_SUBTRACT": "expand_subtract_config",
            "AVOID_MARGIN": "avoid_margin_config",
            "LATTICE_SPHERE": "lattice_sphere_config",
            "LATTICE_RODS": "lattice_rods_config",
        }.get(rule.rule_type)
        if accessor:
            config = getattr(rule, accessor, None)
            if config:
                return getattr(config, "source", None)
        return None

    def _read_roi_color_type(self, name: str) -> Tuple[Optional[List[int]], Optional[str]]:
        """Read an existing ROI's ROIDisplayColor and RTROIInterpretedType."""
        ds = self.rtstruct.ds
        roi_number = None
        for roi in getattr(ds, "StructureSetROISequence", []) or []:
            if str(getattr(roi, "ROIName", "")) == name:
                roi_number = int(getattr(roi, "ROINumber", 0))
                break
        if roi_number is None:
            return None, None
        color = None
        for contour in getattr(ds, "ROIContourSequence", []) or []:
            if int(getattr(contour, "ReferencedROINumber", 0)) == roi_number:
                dc = getattr(contour, "ROIDisplayColor", None)
                if dc is not None:
                    color = [int(c) for c in dc]
                break
        roi_type = None
        for obs in getattr(ds, "RTROIObservationsSequence", []) or []:
            if int(getattr(obs, "ReferencedROINumber", 0)) == roi_number:
                t = getattr(obs, "RTROIInterpretedType", None)
                if t:
                    roi_type = str(t)
                break
        return color, roi_type

    def _parse_color(self, color_string: Optional[str]) -> List[int]:
        if not color_string:
            return [255, 255, 0]
        color = color_string.strip()
        if color.startswith("#"):
            try:
                hex_val = color[1:]
                if len(hex_val) == 3:
                    return [int(c * 2, 16) for c in hex_val]
                return [int(hex_val[i:i+2], 16) for i in (0, 2, 4)]
            except (ValueError, IndexError):
                logger.warning(f"Invalid color string '{color_string}', using default yellow")
                return [255, 255, 0]
        parts = [p.strip() for p in color.split("\\")]
        if len(parts) == 3:
            try:
                return [int(p) for p in parts]
            except ValueError:
                pass
        logger.warning(f"Invalid color string '{color_string}', using default yellow")
        return [255, 255, 0]


def run_segmentation_pipeline(
    rtstruct_path: str,
    series_instance_uid: str,
    pipeline,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Convenience function to run a pipeline and return the summary."""
    engine = SegmentationEngine(rtstruct_path, series_instance_uid)
    return engine.run_pipeline(pipeline, progress_callback=progress_callback)
