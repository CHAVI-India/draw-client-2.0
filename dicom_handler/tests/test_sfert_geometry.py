"""Primitive-level unit tests for the SFRT lattice geometry module (``sfert``).

Covers the "Lattice Sphere" and "Lattice Rods" building blocks in
``dicom_handler/utils/structure_generation/sfert.py``:

  * context / EDT fit-test boundary behaviour
  * SCP / AC / HCP candidate generation (counts, density, nearest-neighbour,
    void placement)
  * MILP high-sphere assignment (independent set, parity/optimality,
    determinism, early exit, full-shell filter)
  * paint / label rasterization (high overwrites low)
  * void radius + fitting
  * lattice rods (grid, tilt)
  * theoretical packing ratio closed forms
  * end-to-end compute_placement + masks + summary (determinism, cache)
  * infeasibility guards

These are pure numpy/scipy/SimpleITK tests (no Django models) but run under the
Django test runner for consistency with the rest of the suite.
"""

import math
import unittest

import numpy as np
import SimpleITK as sitk

from dicom_handler.utils.structure_generation import sfert
from dicom_handler.utils.structure_generation.sfert import (
    PlacementInfeasible,
    fit_centers,
    lattice_aux_color,
    lattice_rods,
    lattice_void_radius,
    make_context,
    milp_high,
    optimize_placement,
    paint_labels,
    pattern_candidates,
    rotate_hue_rgb,
    theoretical_packing_ratio,
    triadic_rgb,
)


def _box(shape=(48, 48, 48), spacing=(1.0, 1.0, 1.0)):
    arr = np.zeros(shape, dtype=np.uint8)
    arr[:] = 1
    img = sitk.GetImageFromArray(arr)
    img.SetSpacing(spacing)
    return img


def _ball(shape=(48, 48, 48), center=(24, 24, 24), radius=20.0, spacing=(1.0, 1.0, 1.0)):
    g = np.ogrid[tuple(slice(0, s) for s in shape)]
    d2 = sum(((g[i] - center[i]) * spacing[i]) ** 2 for i in range(3))
    arr = (d2 <= radius ** 2).astype(np.uint8)
    img = sitk.GetImageFromArray(arr)
    img.SetSpacing(spacing)
    return img


class ContextTests(unittest.TestCase):
    def test_empty_mask_raises(self):
        empty = sitk.GetImageFromArray(np.zeros((8, 8, 8), dtype=np.uint8))
        with self.assertRaises(PlacementInfeasible):
            make_context(empty)

    def test_edt_boundary_does_not_fit(self):
        # 48mm box, spacing 1mm. A centre on the x=0 face is ~1mm from outside,
        # so a 5mm sphere cannot fit there; the box centre is ~24mm in, so it
        # can.
        ctx = make_context(_box())
        self.assertEqual(ctx.voxel_count, 48 ** 3)
        # Centre on the boundary face (world x=0): EDT there is ~1mm, so a
        # 5mm sphere cannot fit; the box centre is deep inside, so it can.
        on_edge = fit_centers(ctx, np.array([[0.0, 24.0, 24.0]]), 5.0)
        self.assertEqual(len(on_edge[0]), 0, "edge-centred sphere must not fit")
        # Centre at the middle of the box (EDT ~24mm).
        mid = fit_centers(ctx, np.array([[24.0, 24.0, 24.0]]), 20.0)
        self.assertEqual(len(mid[0]), 1, "mid-box 20mm sphere must fit")
        # Larger than the half-width: must not fit.
        big = fit_centers(ctx, np.array([[24.0, 24.0, 24.0]]), 30.0)
        self.assertEqual(len(big[0]), 0, "30mm sphere exceeds the half-width")

    def test_full_sphere_pct_relaxes_fit(self):
        ctx = make_context(_box())
        # Centre voxel EDT is ~24mm: a full 25mm sphere does not fit, but its
        # 50% (12.5mm) does.
        full = fit_centers(ctx, np.array([[24.0, 24.0, 24.0]]), 25.0, 100.0)
        half = fit_centers(ctx, np.array([[24.0, 24.0, 24.0]]), 25.0, 50.0)
        self.assertEqual(len(full[0]), 0)
        self.assertEqual(len(half[0]), 1)

    def test_sub_voxel_radius_rejected(self):
        ctx = make_context(_box(spacing=(3.0, 3.0, 3.0)))
        with self.assertRaises(PlacementInfeasible):
            sfert._check_feasible(ctx, radius_mm=2.0)


class PatternCandidateTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_context(_box())
        # Approximate bbox extent (world mm): ~48mm cube.
        self.dx = float(self.ctx.bbox_hi[0] - self.ctx.bbox_lo[0])

    def _n_in_box(self, pts):
        lo, hi = self.ctx.bbox_lo, self.ctx.bbox_hi
        return int(((pts >= lo - 1e-6) & (pts <= hi + 1e-6)).all(axis=1).sum())

    def _nn_distance(self, pts, frac=True):
        from scipy.spatial import cKDTree

        t = cKDTree(pts)
        d = t.query(pts, k=2)[0][:, 1]
        return float(d.min())

    def test_scp_count_and_pitch(self):
        s = 12.0
        sp, vo = pattern_candidates(self.ctx, "SCP", s, 1.0, 0.0, 0.0)
        # Nearest-neighbour of a cubic lattice at pitch s*L is s.
        self.assertAlmostEqual(self._nn_distance(sp), s, delta=1e-6)
        # Void offset is the half-cell.
        self.assertTrue(np.allclose(vo - sp, np.array([s / 2, s / 2, s / 2]), atol=1e-9))

    def test_ac_fcc_parity(self):
        s = 12.0
        sp, vo = pattern_candidates(self.ctx, "AC", s, 1.0, 0.0, 0.0)
        # Checkerboard of a cubic grid = FCC: nearest-neighbour = sqrt(2)·s.
        self.assertAlmostEqual(self._nn_distance(sp), s * math.sqrt(2.0), delta=1e-6)
        # Every sphere sits on an integer cubic grid point (multiple of s).
        rel = sp - self.ctx.bbox_lo
        self.assertTrue(np.allclose(rel / (s * 1.0), np.round(rel / (s * 1.0)), atol=1e-6))

    def test_hcp_density_and_pitch(self):
        s = 15.0
        sp, vo = pattern_candidates(self.ctx, "HCP", s, 1.0, 0.0, 0.0)
        # HCP nearest-neighbour = s (touching pitch).
        self.assertAlmostEqual(self._nn_distance(sp), s, delta=1e-6)
        # Two atoms per cell; density ~ HCP close-packing of the point set.
        lo, hi = self.ctx.bbox_lo, self.ctx.bbox_hi
        in_box = ((sp >= lo - 1e-6) & (sp <= hi + 1e-6)).all(axis=1)
        n = int(in_box.sum())
        cell_vol = math.sqrt(2.0) * s ** 3
        expected = (self.dx ** 3) / cell_vol * 2.0
        # Allow generous slack for the 2-cell padding and bbox approximation.
        self.assertGreater(n, expected * 0.6)
        self.assertLess(n, expected * 1.6)

    def test_hcp_voids_are_interstices(self):
        s = 15.0
        sp, vo = pattern_candidates(self.ctx, "HCP", s, 1.0, 0.0, 0.0)
        from scipy.spatial import cKDTree

        t = cKDTree(sp)
        # Every void must be inside the convex hull region of spheres: its 6
        # nearest spheres form the octahedral shell. Just assert a void has
        # nearby spheres (distance < s) and is not coincident with a sphere.
        v = vo[0]
        d, _ = t.query(v, k=7)
        self.assertGreater(d[0], 1e-6, "void must not coincide with a sphere")
        self.assertLess(d[1], s, "void must sit between spheres")

    def test_lateral_scaling_scales_inplane_pitch(self):
        s = 12.0
        # Doubling L doubles the in-plane (x) pitch (z pitch stays s, so the
        # overall NN distance does NOT double -- measure the x pitch instead).
        sp1, _ = pattern_candidates(self.ctx, "SCP", s, 1.0, 0.0, 0.0)
        sp2, _ = pattern_candidates(self.ctx, "SCP", s, 2.0, 0.0, 0.0)

        def x_pitch(pts):
            xs = np.unique(np.round(pts[:, 0], 6))
            return float(np.diff(xs).min())

        self.assertAlmostEqual(x_pitch(sp1), s, delta=1e-6)
        self.assertAlmostEqual(x_pitch(sp2), 2 * s, delta=1e-6)

    def test_unknown_pattern_raises(self):
        with self.assertRaises(ValueError):
            pattern_candidates(self.ctx, "NOPE", 10.0, 1.0, 0.0, 0.0)


class MilpHighTests(unittest.TestCase):
    def _line(self, n, d):
        """n spheres in a line, centres d apart (touching when d = 2r)."""
        return np.array([[i * d, 0.0, 0.0] for i in range(n)])

    def test_no_contacts_all_high(self):
        centers = self._line(6, d=100.0)  # far apart
        high = milp_high(centers, radius_mm=5.0, ideal_degree=6,
                         full_shell_only=False, time_limit_s=5.0)
        self.assertTrue(high.all())

    def test_independent_set_property(self):
        # Touching line: no two selected high spheres may be within 2r*1.02.
        centers = self._line(7, d=10.0)
        high = milp_high(centers, radius_mm=5.0, ideal_degree=2,
                         full_shell_only=False, time_limit_s=10.0)
        sel = centers[high]
        from scipy.spatial import cKDTree

        if len(sel) >= 2:
            t = cKDTree(sel)
            d = t.query(sel, k=2)[0][:, 1].min()
            self.assertGreaterEqual(d, 2 * 5.0 * 1.02 - 1e-6)

    def test_path_graph_parity(self):
        # Max independent set of a path with n nodes = ceil(n/2).
        for n in (5, 6, 7, 8):
            centers = self._line(n, d=10.0)
            high = milp_high(centers, radius_mm=5.0, ideal_degree=2,
                             full_shell_only=False, time_limit_s=10.0)
            self.assertEqual(int(high.sum()), math.ceil(n / 2.0)), f"n={n}"

    def test_full_shell_only_excludes_edge(self):
        # A line of 7 touching spheres: edge nodes have degree 1, interior
        # nodes degree 2 (ideal). full_shell_only=True must never select an
        # edge node.
        centers = self._line(7, d=10.0)
        high = milp_high(centers, radius_mm=5.0, ideal_degree=2,
                         full_shell_only=True, time_limit_s=10.0)
        self.assertFalse(high[0], "left edge node must be excluded")
        self.assertFalse(high[6], "right edge node must be excluded")
        self.assertTrue(high[1:5].any(), "some interior node must be high")
        # Still an independent set: no two highs touch.
        sel = centers[high]
        from scipy.spatial import cKDTree

        if len(sel) >= 2:
            d = cKDTree(sel).query(sel, k=2)[0][:, 1].min()
            self.assertGreaterEqual(d, 2 * 5.0 * 1.02 - 1e-6)

    def test_determinism(self):
        centers = self._line(9, d=10.0)
        a = milp_high(centers, 5.0, 2, False, 10.0)
        b = milp_high(centers, 5.0, 2, False, 10.0)
        self.assertTrue(np.array_equal(a, b))


class PaintLabelTests(unittest.TestCase):
    def test_high_overwrites_low(self):
        ctx = make_context(_box())
        # Two overlapping spheres 10mm apart, r=8 (they overlap).
        centers = np.array([[20.0, 24.0, 24.0], [30.0, 24.0, 24.0]])
        labels = np.array([1, 2], dtype=np.uint8)  # first low, second high
        out = paint_labels(ctx, centers, labels, 8.0)
        self.assertEqual(set(np.unique(out)), {0, 1, 2})
        # The overlap region (midway) must be label 2 (high painted last).
        mid = ctx.world_to_index(np.array([[25.0, 24.0, 24.0]]))[0]
        self.assertEqual(int(out[mid[0], mid[1], mid[2]]), 2)

    def test_paint_cropped_to_shape(self):
        ctx = make_context(_box())
        centers = np.array([[0.0, 0.0, 0.0]])  # corner
        out = paint_labels(ctx, centers, np.array([2], dtype=np.uint8), 6.0)
        self.assertEqual(out.shape, ctx.shape)
        self.assertGreater(int(out.sum()), 0)


class VoidTests(unittest.TestCase):
    def test_radius_formula(self):
        self.assertAlmostEqual(lattice_void_radius(30.0, 7.5), 3.75)
        self.assertAlmostEqual(lattice_void_radius(15.0, 7.5), 0.0)  # touching
        self.assertAlmostEqual(lattice_void_radius(10.0, 7.5), 0.0)  # < 2r clamped

    def test_voids_fit_in_source(self):
        # Large ball source, s > 2r so voids exist; every fitted void must fit.
        src = _ball(radius=40.0)
        ctx = make_context(src)
        s, r = 30.0, 7.5
        sp, vo = pattern_candidates(ctx, "HCP", s, 1.0, 0.0, 0.0)
        kept, _ = fit_centers(ctx, vo, lattice_void_radius(s, r), 100.0)
        # Each kept void's EDT at its voxel >= void radius (by construction).
        vr = lattice_void_radius(s, r)
        for c in kept[:20]:
            idx = ctx.world_to_index(c)[0]
            self.assertGreaterEqual(ctx.edt[idx[0], idx[1], idx[2]], vr - 1e-6)


class TheoreticalPackingTests(unittest.TestCase):
    def test_hcp_close_packing(self):
        self.assertAlmostEqual(theoretical_packing_ratio("HCP", 7.5, 15.0, 1.0),
                               0.7405, delta=1e-3)

    def test_scp(self):
        self.assertAlmostEqual(theoretical_packing_ratio("SCP", 7.5, 15.0, 1.0),
                               0.5236, delta=1e-3)

    def test_ac_fcc_close_packing(self):
        # FCC (checkerboard) close-packs at s = r*sqrt(2): 74.05 %.
        r = 7.5
        s = r * math.sqrt(2.0)
        self.assertAlmostEqual(theoretical_packing_ratio("AC", r, s, 1.0),
                               0.7405, delta=1e-3)

    def test_lateral_factor(self):
        base = theoretical_packing_ratio("HCP", 7.5, 15.0, 1.0)
        doubled = theoretical_packing_ratio("HCP", 7.5, 15.0, 2.0)
        self.assertAlmostEqual(doubled, base / 4.0, places=6)

    def test_unknown_returns_none(self):
        self.assertIsNone(theoretical_packing_ratio("CVT3D", 7.5, 15.0))


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        sfert.clear_placement_cache()

    def tearDown(self):
        sfert.clear_placement_cache()

    def test_non_touching_all_high_and_voids(self):
        # Ball ROI, s = 4r (non-touching) -> all spheres high, voids present.
        src = _ball(radius=45.0)
        params = {
            "pattern": "HCP", "radius_mm": 7.5, "spacing_mm": 30.0,
            "lateral_spacing_factor": 1.0, "x_shift_mm": 0.0, "y_shift_mm": 0.0,
            "full_sphere_pct": 100.0, "optimize_high_spheres": True,
            "optimize_seed": 0, "optimize_coarse": 8, "optimize_fine": 4,
            "optimize_time_fast_s": 5.0, "optimize_time_final_s": 10.0,
            "full_shell_only": True,
        }
        all_m, high_m, low_m = sfert.sphere_masks(src, params)
        arr_all = sitk.GetArrayFromImage(all_m) > 0
        arr_hi = sitk.GetArrayFromImage(high_m) > 0
        arr_lo = sitk.GetArrayFromImage(low_m) > 0
        # Non-touching: no low spheres; high == all.
        self.assertTrue(np.array_equal(arr_all, arr_hi))
        self.assertEqual(int(arr_lo.sum()), 0)
        self.assertGreater(int(arr_all.sum()), 0)
        # Voids exist and are disjoint from the spheres.
        voids_m, core_m = sfert.void_masks(src, params)
        arr_v = sitk.GetArrayFromImage(voids_m) > 0
        self.assertGreater(int(arr_v.sum()), 0)
        self.assertEqual(int((arr_v & arr_all).sum()), 0)

    def test_touching_high_low_split(self):
        # Ball ROI, s = 2r (touching HCP) -> MILP must split into high+low.
        src = _ball(radius=45.0)
        params = {
            "pattern": "HCP", "radius_mm": 7.5, "spacing_mm": 15.0,
            "lateral_spacing_factor": 1.0, "x_shift_mm": 0.0, "y_shift_mm": 0.0,
            "full_sphere_pct": 100.0, "optimize_high_spheres": True,
            "optimize_seed": 0, "optimize_coarse": 8, "optimize_fine": 4,
            "optimize_time_fast_s": 5.0, "optimize_time_final_s": 10.0,
            "full_shell_only": False,  # small ROI: allow edge spheres as high
        }
        all_m, high_m, low_m = sfert.sphere_masks(src, params)
        arr_all = sitk.GetArrayFromImage(all_m) > 0
        arr_hi = sitk.GetArrayFromImage(high_m) > 0
        arr_lo = sitk.GetArrayFromImage(low_m) > 0
        self.assertGreater(int(arr_hi.sum()), 0, "touching lattice must have highs")
        self.assertGreater(int(arr_lo.sum()), 0, "touching lattice must have lows")
        # high and low are disjoint and their union is all.
        self.assertEqual(int((arr_hi & arr_lo).sum()), 0)
        self.assertTrue(np.array_equal(arr_all, arr_hi | arr_lo))

    def test_determinism_and_cache(self):
        src = _ball(radius=45.0)
        params = {
            "pattern": "HCP", "radius_mm": 7.5, "spacing_mm": 15.0,
            "lateral_spacing_factor": 1.0, "x_shift_mm": 0.0, "y_shift_mm": 0.0,
            "full_sphere_pct": 100.0, "optimize_high_spheres": True,
            "optimize_seed": 42, "optimize_coarse": 8, "optimize_fine": 4,
            "optimize_time_fast_s": 5.0, "optimize_time_final_s": 10.0,
            "full_shell_only": False,
        }
        p1 = sfert.compute_placement(src, params)
        p2 = sfert.compute_placement(src, params)  # cache hit
        self.assertIs(p1, p2, "second call must be the cached placement")
        s1 = sfert.placement_summary(src, params)
        self.assertGreaterEqual(s1["spheres"], 1)
        self.assertGreaterEqual(s1["packing_realized"], 0.0)
        self.assertLessEqual(s1["packing_realized"], 1.0)

    def test_infeasible_empty_source(self):
        empty = sitk.GetImageFromArray(np.zeros((16, 16, 16), dtype=np.uint8))
        with self.assertRaises(PlacementInfeasible):
            sfert.compute_placement(empty, {"pattern": "HCP", "radius_mm": 5.0,
                                             "spacing_mm": 15.0})

    def test_placement_summary_keys(self):
        src = _ball(radius=45.0)
        params = {"pattern": "HCP", "radius_mm": 7.5, "spacing_mm": 30.0,
                  "optimize_high_spheres": True, "optimize_coarse": 6,
                  "optimize_fine": 3, "optimize_time_fast_s": 5.0,
                  "optimize_time_final_s": 8.0}
        s = sfert.placement_summary(src, params)
        for k in ("pattern", "spheres", "high_spheres", "spheres_voxels",
                  "high_spheres_voxels", "source_voxels", "packing_realized",
                  "high_fraction"):
            self.assertIn(k, s)


class LatticeRodTests(unittest.TestCase):
    def test_rods_fill_grid(self):
        # Flat box source; a grid of straight rods should produce multiple
        # disjoint blobs (one per rod).
        src = _box(shape=(40, 40, 40), spacing=(1.0, 1.0, 1.0))
        rods = lattice_rods(src, radius_mm=3.0, spacing_x_mm=10.0,
                            spacing_y_mm=10.0)
        arr = sitk.GetArrayFromImage(rods) > 0
        self.assertGreater(int(arr.sum()), 0)
        self.assertLess(int(arr.sum()), int(np.prod(src.GetSize())))  # not the whole box

    def test_tilted_rods_still_inside(self):
        src = _box(shape=(40, 40, 40), spacing=(1.0, 1.0, 1.0))
        rods = lattice_rods(src, radius_mm=3.0, spacing_x_mm=12.0,
                            spacing_y_mm=12.0, tilt_x_deg=20.0)
        arr = sitk.GetArrayFromImage(rods) > 0
        self.assertGreater(int(arr.sum()), 0)
        # Cropped to the source ROI.
        self.assertEqual(int((arr & (sitk.GetArrayFromImage(src) > 0)).sum()),
                         int(arr.sum()))

    def test_spacing_must_be_positive(self):
        src = _box()
        with self.assertRaises(PlacementInfeasible):
            lattice_rods(src, radius_mm=3.0, spacing_x_mm=0.0, spacing_y_mm=10.0)


class TriadicColorTests(unittest.TestCase):
    """The triadic colouring of the derived ROIs (mirrors the JS preview)."""

    def test_known_hue_rotations(self):
        # Red -> green (+120) -> blue (+240): the classic triad.
        self.assertEqual(triadic_rgb((255, 0, 0)),
                         ((255, 0, 0), (0, 255, 0), (0, 0, 255)))
        # Yellow -> cyan -> magenta.
        self.assertEqual(triadic_rgb((255, 255, 0)),
                         ((255, 255, 0), (0, 255, 255), (255, 0, 255)))

    def test_base_is_unchanged(self):
        base = (51, 102, 204)
        self.assertEqual(triadic_rgb(base)[0], base)

    def test_grey_is_invariant(self):
        # A grey has no hue, so the triad collapses to the same grey.
        self.assertEqual(triadic_rgb((136, 136, 136)),
                         ((136, 136, 136), (136, 136, 136), (136, 136, 136)))

    def test_deterministic(self):
        self.assertEqual(triadic_rgb((26, 43, 76)), triadic_rgb((26, 43, 76)))

    def test_aux_color_mapping(self):
        base = (255, 0, 0)
        self.assertEqual(lattice_aux_color(base, "High"), rotate_hue_rgb(base, 120))
        self.assertEqual(lattice_aux_color(base, "Low"), rotate_hue_rgb(base, 240))
        self.assertEqual(lattice_aux_color(base, "Inverse"), rotate_hue_rgb(base, 120))
        self.assertEqual(lattice_aux_color(base, "Voids"), (150, 150, 150))
        self.assertEqual(lattice_aux_color(base, "CoreVoid"), (190, 190, 190))
        # Unknown suffix falls back to the base.
        self.assertEqual(lattice_aux_color(base, "SomethingElse"), base)


if __name__ == "__main__":
    unittest.main()
