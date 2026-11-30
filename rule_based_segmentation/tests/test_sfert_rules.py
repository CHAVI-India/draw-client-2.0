"""Engine-level tests for the SFRT Lattice Sphere / Lattice Rods rules.

Covers, in the SegmentationEngine:
  * ``_collect_required_structures`` (source requirement + missing-source error)
  * ``_resolve_source_name`` (colour/type inheritance source)
  * ``_evaluate_lattice_sphere_rule`` / ``_evaluate_lattice_rods_rule``
  * ``_lattice_aux_outputs`` (high/low/voids/core/inverse, on/off, empty-skip)
  * ``run_rule`` end-to-end writing the aux ROIs + recording
    ``last_aux_roi_names`` (uses a real synthetic RTStruct + image)
  * aux-ROI name dedup
"""

import os
import shutil
import tempfile

import numpy as np
import SimpleITK as sitk
from django.test import TestCase

from ..models import (
    LatticeRodsRuleConfig,
    LatticeSphereRuleConfig,
    PipelineRule,
    SegmentationPipeline,
)
from ..utils.engine import LazyMaskCache, RuleEvaluationError, SegmentationEngine
from ..utils.rtstruct_io import load_rtstruct_and_image
from .helpers import (
    create_dicom_models,
    create_synthetic_ct_series,
    create_synthetic_rtstruct,
)


def _ball_mask(shape=(48, 48, 48), center=(24, 24, 24), radius=20.0,
               spacing=(1.0, 1.0, 1.0)):
    g = np.ogrid[tuple(slice(0, s) for s in shape)]
    d2 = sum(((g[i] - center[i]) * spacing[i]) ** 2 for i in range(3))
    arr = (d2 <= radius ** 2).astype(np.uint8)
    img = sitk.GetImageFromArray(arr)
    img.SetSpacing(spacing)
    return img


class _EngineHarness:
    """Build a SegmentationEngine with in-memory masks (no RTStruct needed)."""

    @staticmethod
    def build(masks, image):
        eng = SegmentationEngine.__new__(SegmentationEngine)
        eng.available_masks = dict(masks)
        eng.image = image
        eng.series = None
        eng.summary = {
            "created_rois": [], "replaced_rois": [],
            "intermediate_rois": [], "failed_rules": [],
        }
        eng.last_aux_roi_names = []
        return eng


class CollectRequiredStructuresTests(TestCase):
    def test_lattice_sphere_requires_source(self):
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_SPHERE", name="Lattice")
        LatticeSphereRuleConfig.objects.create(
            pipeline_rule=rule, source="PTV", pattern="HCP",
            radius_mm=7.5, spacing_mm=15.0)
        eng = _EngineHarness.build({}, _ball_mask())
        self.assertEqual(eng._collect_required_structures(rule), {"PTV"})

    def test_lattice_rods_requires_source(self):
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_RODS", name="Rods")
        LatticeRodsRuleConfig.objects.create(
            pipeline_rule=rule, source="PTV", radius_mm=5.0,
            spacing_x_mm=20.0, spacing_y_mm=20.0)
        eng = _EngineHarness.build({}, _ball_mask())
        self.assertEqual(eng._collect_required_structures(rule), {"PTV"})

    def test_missing_source_raises(self):
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_SPHERE", name="Lattice")
        LatticeSphereRuleConfig.objects.create(
            pipeline_rule=rule, source="", pattern="HCP",
            radius_mm=7.5, spacing_mm=15.0)
        eng = _EngineHarness.build({}, _ball_mask())
        with self.assertRaises(RuleEvaluationError):
            eng._collect_required_structures(rule)


class ResolveSourceNameTests(TestCase):
    def test_lattice_returns_source(self):
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_SPHERE", name="Lattice")
        LatticeSphereRuleConfig.objects.create(
            pipeline_rule=rule, source="PTV", pattern="HCP",
            radius_mm=7.5, spacing_mm=15.0)
        eng = _EngineHarness.build({}, _ball_mask())
        self.assertEqual(eng._resolve_source_name(rule), "PTV")


class EvaluateRuleTests(TestCase):
    def test_lattice_sphere_evaluate(self):
        src = _ball_mask(radius=22.0)
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_SPHERE", name="Lattice")
        LatticeSphereRuleConfig.objects.create(
            pipeline_rule=rule, source="src", pattern="HCP",
            radius_mm=7.5, spacing_mm=15.0, full_shell_only=False,
            optimize_coarse=8, optimize_fine=4,
            optimize_time_fast_s=5.0, optimize_time_final_s=8.0)
        eng = _EngineHarness.build({"src": src}, src)
        mask = eng._evaluate_lattice_sphere_rule(rule)
        arr = sitk.GetArrayFromImage(mask) > 0
        self.assertGreater(int(arr.sum()), 0)
        # Cropped to the source ROI.
        self.assertEqual(int((arr & (sitk.GetArrayFromImage(src) > 0)).sum()),
                         int(arr.sum()))

    def test_lattice_rods_evaluate(self):
        src = _ball_mask(radius=22.0)
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_RODS", name="Rods")
        LatticeRodsRuleConfig.objects.create(
            pipeline_rule=rule, source="src", radius_mm=4.0,
            spacing_x_mm=15.0, spacing_y_mm=15.0)
        eng = _EngineHarness.build({"src": src}, src)
        mask = eng._evaluate_lattice_rods_rule(rule)
        self.assertGreater(int((sitk.GetArrayFromImage(mask) > 0).sum()), 0)


class AuxOutputsTests(TestCase):
    def _sphere_rule(self, **overrides):
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_SPHERE", name="Lattice")
        fields = dict(source="src", pattern="HCP", radius_mm=7.5, spacing_mm=15.0,
                      full_shell_only=False, optimize_coarse=8, optimize_fine=4,
                      optimize_time_fast_s=5.0, optimize_time_final_s=8.0)
        fields.update(overrides)
        LatticeSphereRuleConfig.objects.create(pipeline_rule=rule, **fields)
        return rule

    def test_touching_gives_high_and_low_no_voids(self):
        src = _ball_mask(radius=22.0)
        rule = self._sphere_rule()  # s = 2r -> touching, void radius 0
        eng = _EngineHarness.build({"src": src}, src)
        primary = eng._evaluate_lattice_sphere_rule(rule)
        aux = eng._lattice_aux_outputs(rule, src, primary)
        self.assertIn("High", aux)
        self.assertIn("Low", aux)
        self.assertNotIn("Voids", aux)  # touching -> no valley
        self.assertNotIn("CoreVoid", aux)

    def test_optimizer_off_has_no_high_low(self):
        src = _ball_mask(radius=22.0)
        rule = self._sphere_rule(optimize_high_spheres=False)
        eng = _EngineHarness.build({"src": src}, src)
        primary = eng._evaluate_lattice_sphere_rule(rule)
        aux = eng._lattice_aux_outputs(rule, src, primary)
        self.assertNotIn("High", aux)
        self.assertNotIn("Low", aux)

    def test_non_touching_gives_voids(self):
        src = _ball_mask(shape=(64, 64, 64), center=(32, 32, 32), radius=30.0)
        rule = self._sphere_rule(spacing_mm=30.0)  # s = 4r -> voids exist
        eng = _EngineHarness.build({"src": src}, src)
        primary = eng._evaluate_lattice_sphere_rule(rule)
        aux = eng._lattice_aux_outputs(rule, src, primary)
        self.assertIn("Voids", aux)
        self.assertIn("High", aux)  # perfect-colouring always yields High peaks
        self.assertIn("Low", aux)   # ...and Low spheres, even when non-touching
        self.assertNotIn("CoreVoid", aux)  # s = 4r not > 6r

    def test_rods_inverse(self):
        src = _ball_mask(radius=22.0)
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_RODS", name="Rods")
        LatticeRodsRuleConfig.objects.create(
            pipeline_rule=rule, source="src", radius_mm=4.0,
            spacing_x_mm=15.0, spacing_y_mm=15.0, create_inverse=True)
        eng = _EngineHarness.build({"src": src}, src)
        primary = eng._evaluate_lattice_rods_rule(rule)
        aux = eng._lattice_aux_outputs(rule, src, primary)
        self.assertIn("Inverse", aux)
        # inverse = source - rods, so it is the complement within the source.
        inv = sitk.GetArrayFromImage(aux["Inverse"]) > 0
        rods = sitk.GetArrayFromImage(primary) > 0
        src_arr = sitk.GetArrayFromImage(src) > 0
        self.assertEqual(int((inv & rods).sum()), 0)


class RunRuleAuxTests(TestCase):
    """run_rule end-to-end on a real synthetic RTStruct + image."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.temp_dir = tempfile.mkdtemp(prefix="rbs_sfert_")
        cls.series_uid = "1.2.3.4.5.6.7.8.9"
        cls.study_uid = "1.2.3.4.5.6.7.8.10"
        cls.ct_files = create_synthetic_ct_series(
            cls.temp_dir, num_slices=40, rows=64, cols=64,
            spacing=(1.0, 1.0, 1.0), series_uid=cls.series_uid,
            study_uid=cls.study_uid)
        cls.series = create_dicom_models(cls.ct_files, cls.series_uid, cls.study_uid)
        # Box PTV: 30mm z x 40mm y x 40mm x (z 5..35, y 12..52, x 12..52).
        mask_array = np.zeros((40, 64, 64), dtype=bool)
        mask_array[5:35, 12:52, 12:52] = True
        cls.rtstruct_path = os.path.join(cls.temp_dir, "sfert_rtstruct.dcm")
        create_synthetic_rtstruct(
            cls.rtstruct_path, cls.ct_files, roi_name="PTV", mask_array=mask_array)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.temp_dir, ignore_errors=True)
        super().tearDownClass()

    def _engine(self, roi_names_extra=()):
        rtstruct, image, series = load_rtstruct_and_image(
            self.rtstruct_path, self.series_uid)
        for extra in roi_names_extra:
            # Pre-create an (empty-ish) ROI to force aux-name dedup.
            pass
        eng = SegmentationEngine.__new__(SegmentationEngine)
        eng.rtstruct = rtstruct
        eng.image = image
        eng.series = series
        eng.available_masks = LazyMaskCache(rtstruct, image)
        eng.summary = {"created_rois": [], "replaced_rois": [],
                       "intermediate_rois": [], "failed_rules": []}
        eng.last_aux_roi_names = []
        return eng

    def _make_sphere_rule(self, name="Lattice", **cfg):
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_SPHERE", name=name,
            output_action="CREATE_NEW", output_color="255\\0\\0")
        fields = dict(source="PTV", pattern="HCP", radius_mm=7.5, spacing_mm=15.0,
                      full_shell_only=False, optimize_coarse=10, optimize_fine=5,
                      optimize_time_fast_s=5.0, optimize_time_final_s=10.0)
        fields.update(cfg)
        LatticeSphereRuleConfig.objects.create(pipeline_rule=rule, **fields)
        return rule

    def test_run_rule_writes_aux_rois(self):
        eng = self._engine()
        rule = self._make_sphere_rule()
        primary = eng.run_rule(rule)
        self.assertEqual(primary, "Lattice")
        names = set(eng.rtstruct.get_roi_names())
        self.assertIn("Lattice", names)
        self.assertIn("Lattice_High", names)
        self.assertIn("Lattice_Low", names)
        # Touching lattice (s=2r): no voids.
        self.assertNotIn("Lattice_Voids", names)
        self.assertEqual(set(eng.last_aux_roi_names), {"Lattice_High", "Lattice_Low"})
        # Aux ROIs are non-empty.
        self.assertGreater(int((sitk.GetArrayFromImage(eng.available_masks["Lattice_High"]) > 0).sum()), 0)
        self.assertGreater(int((sitk.GetArrayFromImage(eng.available_masks["Lattice_Low"]) > 0).sum()), 0)

    def test_run_rule_aux_dedup(self):
        eng = self._engine()
        # Pre-create an ROI named "Lattice_High" so the aux must be deduped.
        from ..utils.rtstruct_io import add_mask_as_roi
        pre = np.zeros_like(sitk.GetArrayFromImage(eng.available_masks["PTV"]))
        pre[10, 10, 10] = 1
        pre_mask = sitk.GetImageFromArray(pre.astype(np.uint8))
        pre_mask.CopyInformation(eng.image)
        add_mask_as_roi(eng.rtstruct, pre_mask, "Lattice_High", [0, 0, 255])
        self.assertIn("Lattice_High", eng.rtstruct.get_roi_names())
        rule = self._make_sphere_rule()
        eng.run_rule(rule)
        names = set(eng.rtstruct.get_roi_names())
        # The pre-existing "Lattice_High" must be preserved, and the aux
        # written under a dedup-suffixed name.
        self.assertIn("Lattice_High", names)
        aux = [n for n in eng.last_aux_roi_names if n.startswith("Lattice_High")]
        self.assertTrue(any(n != "Lattice_High" for n in aux),
                        f"expected a deduped High aux, got {eng.last_aux_roi_names}")

    def test_rods_run_rule_writes_inverse(self):
        eng = self._engine()
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_RODS", name="Rods",
            output_action="CREATE_NEW", output_color="0\\255\\0")
        LatticeRodsRuleConfig.objects.create(
            pipeline_rule=rule, source="PTV", radius_mm=4.0,
            spacing_x_mm=15.0, spacing_y_mm=15.0, create_inverse=True)
        primary = eng.run_rule(rule)
        self.assertEqual(primary, "Rods")
        names = set(eng.rtstruct.get_roi_names())
        self.assertIn("Rods", names)
        self.assertIn("Rods_Inverse", names)
        self.assertEqual(eng.last_aux_roi_names, ["Rods_Inverse"])

    def test_run_rule_lattice_aux_colors_triadic(self):
        """High/Low ROIs get the triadic partners of the base colour, all PTV."""
        eng = self._engine()
        rule = self._make_sphere_rule()  # base colour is red (255\\0\\0), touching
        eng.run_rule(rule)
        colors = {n: eng._read_roi_color_type(n)[0]
                  for n in ("Lattice", "Lattice_High", "Lattice_Low")}
        types = {n: eng._read_roi_color_type(n)[1]
                 for n in ("Lattice", "Lattice_High", "Lattice_Low")}
        # base = red; High = +120 (green); Low = +240 (blue).
        self.assertEqual(colors["Lattice"], [255, 0, 0])
        self.assertEqual(colors["Lattice_High"], [0, 255, 0])
        self.assertEqual(colors["Lattice_Low"], [0, 0, 255])
        # High and Low are distinct (the triad is non-degenerate).
        self.assertNotEqual(colors["Lattice_High"], colors["Lattice_Low"])
        # All three ROIs are PTV.
        self.assertEqual(set(types.values()), {"PTV"})

    def test_rods_inverse_color_triadic(self):
        eng = self._engine()
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_RODS", name="Rods",
            output_action="CREATE_NEW", output_color="255\\0\\0")
        LatticeRodsRuleConfig.objects.create(
            pipeline_rule=rule, source="PTV", radius_mm=4.0,
            spacing_x_mm=15.0, spacing_y_mm=15.0, create_inverse=True)
        eng.run_rule(rule)
        rods, inv = (eng._read_roi_color_type(n)[0] for n in ("Rods", "Rods_Inverse"))
        self.assertEqual(rods, [255, 0, 0])       # base
        self.assertEqual(inv, [0, 255, 0])        # +120 triadic partner
        self.assertEqual(eng._read_roi_color_type("Rods")[1], "PTV")
        self.assertEqual(eng._read_roi_color_type("Rods_Inverse")[1], "PTV")
