"""Real-data end-to-end test of the SFRT Lattice rules.

Runs ``LATTICE_SPHERE`` and ``LATTICE_RODS`` through the production
``SegmentationEngine`` against the de-identified thorax CT + RTStruct under
``tests/dicom_data`` (the same dataset the physics mega-pipeline test uses),
on the real ``LUNG_RT`` ROI.

This is the "does it actually work on real anatomy" companion to
``test_sfert_rules.py`` (which uses synthetic masks) and
``test_pipeline_e2e_physics.py`` (which exercises the non-lattice ops). The
optimizer budget is kept short so the test stays fast; the point is to verify
the wiring + geometry on a real, irregular organ, not to chase the optimum.

Skipped when the dataset is not present (so the suite is safe without it).
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np
import SimpleITK as sitk
from django.contrib.auth import get_user_model
from django.test import TestCase

from ..models import (
    LatticeRodsRuleConfig,
    LatticeSphereRuleConfig,
    PipelineRule,
    SegmentationPipeline,
)
from ..utils import rtstruct_registry
from ..utils.engine import SegmentationEngine
from ..utils.dicom_image_importer import import_uploaded_image_series
from .helpers import make_in_memory_file
from .test_pipeline_e2e_physics import _find_dataset

DICOM_DATA_DIR = os.path.join(os.path.dirname(__file__), "dicom_data")


def _dataset_available():
    try:
        _find_dataset()
        return True
    except Exception:
        return False


@unittest.skipUnless(_dataset_available(), "real DICOM dataset not present")
class LatticeRealDataTests(TestCase):
    """Lattice Sphere / Rods on the real LUNG_RT ROI."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = get_user_model().objects.create_user(
            username="sfert_real", password="x", email="sfert@x.y")

        src_rtstruct, cls.series_uid, ct_files = _find_dataset()
        cls.src_rtstruct = src_rtstruct

        cls.work_dir = tempfile.mkdtemp(prefix="rbs_sfert_real_")
        cls.series_dir = os.path.join(cls.work_dir, "ct_series")
        os.makedirs(cls.series_dir, exist_ok=True)

        patcher = mock.patch(
            "rule_based_segmentation.utils.dicom_image_importer"
            "._get_series_target_directory",
            return_value=cls.series_dir,
        )
        patcher.start()
        cls.addClassCleanup(patcher.stop)

        uploads = [
            make_in_memory_file(os.path.basename(p), open(p, "rb").read())
            for p in ct_files
        ]
        import_uploaded_image_series(uploads, expected_series_instance_uid=cls.series_uid)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work_dir, ignore_errors=True)
        super().tearDownClass()

    def _fresh_rt_path(self):
        rt_path = os.path.join(self.work_dir, f"rt_{os.urandom(4).hex()}.dcm")
        shutil.copy2(self.src_rtstruct, rt_path)
        return rt_path

    def _engine(self):
        return SegmentationEngine(self._fresh_rt_path(), self.series_uid)

    def test_lattice_sphere_on_real_lung(self):
        """HCP, r=2.5 mm (5 mm dia), touching (s=2r) on LUNG_RT.

        Verifies the primary + High/Low aux ROIs are written, are non-empty,
        and that the primary is a subset of the lung (the fit test trims every
        sphere to the source).
        """
        eng = self._engine()
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_SPHERE", name="Lattice",
            output_action="CREATE_NEW", output_color="255\\0\\0")
        LatticeSphereRuleConfig.objects.create(
            pipeline_rule=rule, source="LUNG_RT", pattern="HCP",
            radius_mm=2.5, spacing_mm=5.0, full_sphere_pct=100.0,
            optimize_high_spheres=True, optimize_seed=0,
            optimize_coarse=6, optimize_fine=3,
            optimize_time_fast_s=0.5, optimize_time_final_s=8.0,
            full_shell_only=True)

        primary = eng.run_rule(rule)
        self.assertEqual(primary, "Lattice")
        names = set(eng.rtstruct.get_roi_names())
        self.assertIn("Lattice", names)
        self.assertIn("Lattice_High", names)
        self.assertIn("Lattice_Low", names)
        # touching (s == 2r) -> no voids
        self.assertNotIn("Lattice_Voids", names)
        self.assertEqual(set(eng.last_aux_roi_names), {"Lattice_High", "Lattice_Low"})

        def arr(name):
            return sitk.GetArrayFromImage(eng.available_masks[name]).astype(bool)

        lung = arr("LUNG_RT")
        allm, high, low = arr("Lattice"), arr("Lattice_High"), arr("Lattice_Low")
        self.assertGreater(int(allm.sum()), 0)
        self.assertGreater(int(high.sum()), 0)
        self.assertGreater(int(low.sum()), 0)
        # Every sphere voxel lies inside the lung (fit test).
        self.assertEqual(int((allm & lung).sum()), int(allm.sum()))
        # High/Low partition the primary exactly.
        self.assertEqual(int((high & low).sum()), 0)
        self.assertEqual(int((high | low).sum()), int(allm.sum()))

    def test_lattice_rods_on_real_lung(self):
        """Rods grid (r=10 mm, 30x30 mm) on LUNG_RT, with the inverse aux."""
        eng = self._engine()
        pipeline = SegmentationPipeline.objects.create(name="p")
        rule = PipelineRule.objects.create(
            pipeline=pipeline, order=1, rule_type="LATTICE_RODS", name="Rods",
            output_action="CREATE_NEW", output_color="0\\255\\0")
        LatticeRodsRuleConfig.objects.create(
            pipeline_rule=rule, source="LUNG_RT", radius_mm=10.0,
            spacing_x_mm=30.0, spacing_y_mm=30.0, create_inverse=True)

        primary = eng.run_rule(rule)
        self.assertEqual(primary, "Rods")
        names = set(eng.rtstruct.get_roi_names())
        self.assertIn("Rods", names)
        self.assertIn("Rods_Inverse", names)
        self.assertEqual(eng.last_aux_roi_names, ["Rods_Inverse"])

        def arr(name):
            return sitk.GetArrayFromImage(eng.available_masks[name]).astype(bool)

        lung, rods, inv = arr("LUNG_RT"), arr("Rods"), arr("Rods_Inverse")
        self.assertGreater(int(rods.sum()), 0)
        self.assertGreater(int(inv.sum()), 0)
        # Rods lie inside the lung; inverse = lung - rods (disjoint from rods).
        self.assertEqual(int((rods & lung).sum()), int(rods.sum()))
        self.assertEqual(int((rods & inv).sum()), 0)
        # rods + inverse == lung (the full source is partitioned).
        self.assertEqual(int((rods | inv).sum()), int(lung.sum()))
