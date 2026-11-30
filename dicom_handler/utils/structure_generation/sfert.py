"""
SFRT lattice geometry primitives ("Lattice Sphere" + "Lattice Rods").

A Python/numpy re-implementation of the algorithms from the Varian
MAAS-SFRThelper Eclipse add-in (its "SphereLattice" and "RapidRods" tabs;
see ``docs/THIRD_PARTY_NOTICES_PYTHON.md``). No ESAPI: everything operates on
SimpleITK binary masks + the reference-image geometry.

Design (see ``docs/SFRT_INTEGRATION_PLAN.md`` §6.11): **coordinates first,
rasterize once** --

  1. :func:`make_context`        -- one EDT of the source ROI + geometry.
  2. :func:`pattern_candidates`  -- raw sphere/void center coordinates (mm) +
                                    the lattice-site index of every sphere.
  3. :func:`optimize_placement`  -- EDT fit test + perfect-colouring High/Low
                                    assignment (a maximum independent set of the
                                    pattern's neighbour graph, closed form) + an
                                    interior-depth offset search (each trial is
                                    O(n); no solver).
  4. :func:`paint_labels` / :func:`lattice_rods` -- rasterize the final
                                    centers/axes exactly once.

High/Low rule: two *adjacent* (nearest-neighbour) spheres may never both be
High. Each pattern's neighbour graph has a **perfect colouring**, so the High
spheres are exactly one colour class -- a *closed-form* maximum independent set
(50 % High for simple cubic, 25 % for HCP/FCC), valid at every lattice spacing
and fully deterministic (no MILP, no randomisation in the assignment). The
offset search then picks the lattice translation whose High peaks sit deepest
in the (possibly irregular) organ, not merely at its centroid.

Licensing: the source project is under a Varian Limited Use agreement, so this
module is a clean re-implementation from the underlying mathematics (HCP/SCP/
FCC lattice geometry + their perfect colourings); no non-trivial code is copied.
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections import OrderedDict
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import numpy as np
import SimpleITK as sitk
from scipy.ndimage import center_of_mass, distance_transform_edt

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

S3 = math.sqrt(3.0)
S83 = math.sqrt(8.0 / 3.0)  # ideal HCP c/a ratio (|a3| / |a1|)

# Cap on the per-peak interior depth used by the offset-search score, expressed
# in units of the sphere radius: a High peak deeper than this is "as good as it
# gets", so deeper peaks are not rewarded further (keeps the score ~count-like
# while still preferring central over edge placements).
_DEPTH_CAP_R = 4.0

# Known closed-form close-packing fractions (L = 1, at the touching pitch).
# HCP/FCC ~ 74.05 %, BCC ~ 68.02 %, SCP ~ 52.36 %.
_PACKING_WARN_ABOVE = 0.7405  # theoretical maximum (HCP at s = 2r)


class PlacementInfeasible(Exception):
    """No sphere (or rod) can fit inside the source ROI with the given params."""


# ---------------------------------------------------------------------------
# Context (built ONCE per rule run)
# ---------------------------------------------------------------------------


@dataclass
class SFertContext:
    """Everything that does NOT depend on the lattice shift/params.

    Coordinates: world space is millimetres in the DICOM patient coordinate
    system; arrays are numpy ``(z, y, x)``. The geometry (origin, spacing,
    direction cosines) comes from the mask's own SimpleITK image information,
    which for RBS rules always matches the reference CT.
    """

    source_mask: sitk.Image
    mask: np.ndarray            # (z, y, x) bool
    edt: np.ndarray             # (z, y, x) float -- distance to the OUTSIDE (mm)
    shape: Tuple[int, int, int]  # (z, y, x)
    origin: np.ndarray          # (3,) world mm
    spacing: np.ndarray         # (3,) |spacing| as (sx, sy, sz) mm
    D: np.ndarray               # (3, 3) rows = patient direction of image axis
    bbox_lo: np.ndarray         # (3,) world mm (min over mask bbox voxel centres)
    bbox_hi: np.ndarray         # (3,) world mm
    com_world: np.ndarray       # (3,) world mm (source centre of mass)
    voxel_count: int

    @property
    def spacing_zyx(self) -> Tuple[float, float, float]:
        """Spacing in numpy-array order (z, y, x)."""
        return (self.spacing[2], self.spacing[1], self.spacing[0])

    def world_to_index(self, w: np.ndarray) -> np.ndarray:
        """World mm (N,3) or (3,) -> rounded array indices (N,3) in (z, y, x)."""
        d = np.atleast_2d(np.asarray(w, dtype=float)) - self.origin
        # D is orthonormal (direction cosines): image-axis coords = D^T @ d.
        img = np.einsum("ij,nj->ni", self.D.T, d)  # columns (x_img, y_img, z_img)
        ix = img[:, 0] / self.spacing[0]
        iy = img[:, 1] / self.spacing[1]
        iz = img[:, 2] / self.spacing[2]
        return np.stack([iz, iy, ix], axis=1).round().astype(np.int64)

    def index_to_world(self, idx_zyx: np.ndarray) -> np.ndarray:
        """Array indices (z, y, x), shape (N, 3) or (3,) -> world mm."""
        idx_zyx = np.atleast_2d(np.asarray(idx_zyx, dtype=float))
        iz, iy, ix = idx_zyx[..., 0], idx_zyx[..., 1], idx_zyx[..., 2]
        img = np.stack(
            [
                ix * self.spacing[0],
                iy * self.spacing[1],
                iz * self.spacing[2],
            ],
            axis=-1,
        )
        patient = np.einsum("ij,nj->ni", self.D, img)
        return self.origin + patient

    def slice_world_z(self, iz: int) -> float:
        """World z of array slice ``iz`` (z is the image's third axis)."""
        return float(self.origin[2] + self.D[2, 2] * self.spacing[2] * iz)


def make_context(source_mask: sitk.Image) -> SFertContext:
    """Build the per-run context: one padded EDT + geometry + bbox + COM.

    The 1-voxel pad makes the *image boundary count as outside*, so a sphere
    centred exactly on the ROI edge cannot falsely "fit".
    """
    mask = sitk.GetArrayFromImage(source_mask) > 0
    if mask.ndim != 3 or mask.size == 0 or not mask.any():
        raise PlacementInfeasible(
            "Source ROI is empty (no segmented voxels); nothing to place in."
        )

    shape = mask.shape
    spacing = np.abs(np.asarray(source_mask.GetSpacing(), dtype=float))  # (sx, sy, sz)
    if np.any(spacing <= 0):
        raise PlacementInfeasible("Source mask has a non-positive voxel size.")
    sampling = (float(spacing[2]), float(spacing[1]), float(spacing[0]))

    edt_full = distance_transform_edt(np.pad(mask, 1), sampling=sampling)
    edt = edt_full[1:-1, 1:-1, 1:-1]

    origin = np.asarray(source_mask.GetOrigin(), dtype=float)
    D = np.asarray(source_mask.GetDirection(), dtype=float).reshape(3, 3)

    # Bounding box in world space, robust to negative spacing / obliquity:
    # take the world positions of the 8 corner voxel centres and min/max them.
    idx = np.argwhere(mask)  # (M, 3) in (z, y, x)
    lo_idx, hi_idx = idx.min(axis=0), idx.max(axis=0)
    ctx = SFertContext(
        source_mask=source_mask,
        mask=mask,
        edt=edt,
        shape=shape,
        origin=origin,
        spacing=spacing,
        D=D,
        bbox_lo=np.zeros(3),
        bbox_hi=np.zeros(3),
        com_world=np.zeros(3),
        voxel_count=int(mask.sum()),
    )
    corners = np.array(
        [
            [iz, iy, ix]
            for iz in (lo_idx[0], hi_idx[0])
            for iy in (lo_idx[1], hi_idx[1])
            for ix in (lo_idx[2], hi_idx[2])
        ],
        dtype=float,
    )
    corner_world = ctx.index_to_world(corners)
    ctx.bbox_lo = corner_world.min(axis=0)
    ctx.bbox_hi = corner_world.max(axis=0)

    c = center_of_mass(mask)  # (iz, iy, ix) floats
    ctx.com_world = ctx.index_to_world(np.array([[c[0], c[1], c[2]]]))[0]
    return ctx


def _check_feasible(ctx: SFertContext, radius_mm: float) -> None:
    """Refuse a fit radius smaller than one voxel on any axis (loud failure).

    Mirrors the SDF-margin feasibility guard used by the margin operations:
    with an EDT fit, a sub-voxel radius would not shift that axis by even one
    voxel, so the result would silently differ from the requested mm.
    """
    worst = float(ctx.spacing.max())
    if radius_mm + 1e-9 < worst:
        axis = ("X", "Y", "Z")[int(np.argmax(ctx.spacing))]
        raise PlacementInfeasible(
            f"Radius {radius_mm:g} mm is smaller than the voxel size along the "
            f"{axis} axis ({worst:g} mm) — not feasible at this resolution. "
            f"Set a radius of at least {worst:g} mm or run on a finer series."
        )


# ---------------------------------------------------------------------------
# Pattern candidate generation (coordinates only -- no rasterization yet)
# ---------------------------------------------------------------------------

PATTERNS = ("HCP", "SCP", "AC")


def pattern_candidates(
    ctx: SFertContext,
    pattern: str,
    spacing_mm: float,
    lateral_spacing_factor: float,
    x_shift_mm: float,
    y_shift_mm: float,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Raw candidate centers (world mm) for a pattern, anchored at the bbox.

    Returns ``(sphere_centers, void_centers, sphere_indices)``. The first two
    are ``(N, 3)`` world-mm arrays; ``sphere_indices`` is the integer lattice
    index of every sphere -- ``(i, j, k)`` for SCP/AC, ``(i, j, k, b)`` for HCP
    -- in the same row order as ``sphere_centers``. The indices label the
    lattice sites and are what the High/Low perfect-colouring acts on.

    The grid is anchored at ``ctx.bbox_lo`` with a 2-cell padding past
    ``ctx.bbox_hi`` (the C# behaviour); it is NOT yet centroid-aligned or
    fit-tested -- :func:`optimize_placement` does that.

    ``lateral_spacing_factor`` (L) scales the X/Y pitch (effective lateral
    spacing ``s·L``); the z pitch stays ``s``.
    """
    pattern = (pattern or "HCP").upper()
    if pattern not in PATTERNS:
        raise ValueError(f"Unknown lattice pattern: {pattern!r}")

    s = float(spacing_mm)
    L = float(lateral_spacing_factor)
    if s <= 0:
        raise ValueError("Spacing must be > 0.")
    if L <= 0:
        raise ValueError("Lateral spacing factor must be > 0.")

    lo, hi = ctx.bbox_lo, ctx.bbox_hi
    dx, dy, dz = hi - lo

    if pattern == "SCP":
        spheres, voids, sidx = _scp_candidates(lo, dx, dy, dz, s, L)
    elif pattern == "AC":
        spheres, voids, sidx = _ac_candidates(lo, dx, dy, dz, s, L)
    else:  # HCP
        spheres, voids, sidx = _hcp_candidates(lo, dx, dy, dz, s, L)

    # C# applies XShift/YShift laterally, after centroid alignment; that is
    # equivalent (a translation commutes with the mean-based alignment) to
    # shifting the raw candidates here. The indices label the lattice sites,
    # which a translation does not change.
    if x_shift_mm or y_shift_mm:
        off = np.array([float(x_shift_mm), float(y_shift_mm), 0.0])
        spheres = spheres + off
        voids = voids + off
    return spheres, voids, sidx


def _grid_extents(dx, dy, dz, px, py, pz):
    """Integer cell counts covering the bbox plus a 2-cell pad (C# behaviour)."""
    nx = int(math.ceil(dx / px)) + 2
    ny = int(math.ceil(dy / py)) + 2
    nz = int(math.ceil(dz / pz)) + 2
    return nx, ny, nz


def _scp_candidates(lo, dx, dy, dz, s, L):
    """Simple cubic: spheres on a cubic grid; voids at the half-cell offsets.

    Returns ``(spheres, voids, sphere_indices)`` with ``sphere_indices`` the
    ``(i, j, k)`` grid index (C-order, matching the row order of ``spheres``).
    """
    nx, ny, nz = _grid_extents(dx, dy, dz, s * L, s * L, s)
    i, j, k = np.meshgrid(np.arange(nx), np.arange(ny), np.arange(nz), indexing="ij")
    pts = lo[None, None, None, :] + np.stack(
        [i * (s * L), j * (s * L), k * s], axis=-1
    )
    pts = pts.reshape(-1, 3)
    voids = pts + np.array([0.5 * s * L, 0.5 * s * L, 0.5 * s])
    idx = np.stack([i.ravel(), j.ravel(), k.ravel()], axis=1).astype(np.int64)
    return pts, voids, idx


def _ac_candidates(lo, dx, dy, dz, s, L):
    """Alternating cubic (checkerboard): (i+j+k) parity splits sphere/void.

    The even-parity spheres form an FCC lattice (the checkerboard of a simple
    cubic grid at pitch ``s``): nearest-neighbour = ``sqrt(2)·s`` (L = 1),
    12 neighbours, close-packing 74.05 % at ``s = r·sqrt(2)``. With lateral
    factor L the cell is stretched in-plane (tetragonal distortion).
    """
    nx, ny, nz = _grid_extents(dx, dy, dz, s * L, s * L, s)
    i, j, k = np.meshgrid(np.arange(nx), np.arange(ny), np.arange(nz), indexing="ij")
    pts = lo[None, None, None, :] + np.stack(
        [i * (s * L), j * (s * L), k * s], axis=-1
    )
    pts = pts.reshape(-1, 3)
    parity = ((i + j + k) % 2).reshape(-1)  # match pts' C-order flattening
    idx = np.stack([i.ravel(), j.ravel(), k.ravel()], axis=1).astype(np.int64)
    spheres = pts[parity == 0]
    voids = pts[parity == 1]
    return spheres, voids, idx[parity == 0]


def _hcp_candidates(lo, dx, dy, dz, s, L):
    """Hexagonal close-packed: 2 atoms + 2 octahedral voids per unit cell.

    Lattice vectors (ideal HCP, c/a = sqrt(8/3)):
        a1 = (s·L, 0, 0)
        a2 = (-0.5·s·L, (√3/2)·s·L, 0)
        a3 = (0, 0, √(8/3)·s)
    Atoms at fractional (0,0,0) and (1/3, 2/3, 1/2); octahedral voids at
    (2/3, 1/3, 1/4) and (2/3, 1/3, 3/4).
    """
    a1 = np.array([s * L, 0.0, 0.0])
    a2 = np.array([-0.5 * s * L, 0.5 * S3 * s * L, 0.0])
    a3 = np.array([0.0, 0.0, S83 * s])
    nx, ny, nz = _grid_extents(dx, dy, dz, s * L, 0.5 * S3 * s * L, S83 * s)
    i, j, k = np.meshgrid(np.arange(nx), np.arange(ny), np.arange(nz), indexing="ij")
    base = (
        lo[None, None, None, :]
        + i[..., None] * a1[None, None, None, :]
        + j[..., None] * a2[None, None, None, :]
        + k[..., None] * a3[None, None, None, :]
    )  # (nx, ny, nz, 3)

    def frac_points(fractions):
        out = []
        for fx, fy, fz in fractions:
            out.append(base + fx * a1 + fy * a2 + fz * a3)
        return np.concatenate([o.reshape(-1, 3) for o in out])

    spheres = frac_points([(0.0, 0.0, 0.0), (1.0 / 3.0, 2.0 / 3.0, 0.5)])
    voids = frac_points([(2.0 / 3.0, 1.0 / 3.0, 0.25), (2.0 / 3.0, 1.0 / 3.0, 0.75)])
    # Per-site lattice index (i, j, k, b): the two basis atoms are stacked
    # (all b=0 first, then all b=1), each in C-order over (nx, ny, nz).
    ijk = np.stack([i.ravel(), j.ravel(), k.ravel()], axis=1).astype(np.int64)
    b0 = np.zeros((len(ijk), 1), dtype=np.int64)
    b1 = np.ones((len(ijk), 1), dtype=np.int64)
    idx = np.concatenate([np.hstack([ijk, b0]), np.hstack([ijk, b1])], axis=0)
    return spheres, voids, idx


def lattice_cell_extent(pattern: str, spacing_mm: float, lateral_spacing_factor: float):
    """One lattice unit cell in world-mm along (x, y, z) -- the shift-search box.

    Shifting by this vector maps the lattice onto itself, so the search only
    needs to explore this box.
    """
    pattern = (pattern or "HCP").upper()
    s = float(spacing_mm)
    L = float(lateral_spacing_factor)
    if pattern == "HCP":
        return np.array([s * L, 0.5 * S3 * s * L, S83 * s])
    return np.array([s * L, s * L, s])


# ---------------------------------------------------------------------------
# Fit test (replaces the C# eroded "retract" volumes)
# ---------------------------------------------------------------------------


def fit_centers(
    ctx: SFertContext,
    centers: np.ndarray,
    radius_mm: float,
    full_sphere_pct: float = 100.0,
) -> Tuple[np.ndarray, np.ndarray]:
    """Keep the centers whose sphere fits fully inside the ROI.

    A center at voxel ``v`` accommodates a full sphere iff ``edt[v] >= r``;
    for a partial-sphere tolerance ``full_sphere_pct = p`` the test is
    ``edt[v] >= r·p/100`` (the C# VThresh intent, but exact).

    Returns ``(kept_centers_world, kept_voxel_indices (z, y, x))``.
    """
    if centers.size == 0:
        return centers[:0], np.zeros((0, 3), dtype=np.int64)
    r_eff = float(radius_mm) * (float(full_sphere_pct) / 100.0)
    idx = ctx.world_to_index(centers)
    nz, ny, nx = ctx.shape
    ok = (
        (idx[:, 0] >= 0) & (idx[:, 0] < nz)
        & (idx[:, 1] >= 0) & (idx[:, 1] < ny)
        & (idx[:, 2] >= 0) & (idx[:, 2] < nx)
    )
    if not ok.any():
        return centers[:0], np.zeros((0, 3), dtype=np.int64)
    idx = idx[ok]
    c = centers[ok]
    inside = ctx.edt[idx[:, 0], idx[:, 1], idx[:, 2]] >= r_eff - 1e-9
    return c[inside], idx[inside]


# ---------------------------------------------------------------------------
# High/Low assignment (perfect-colouring maximum independent set) + offset search
# ---------------------------------------------------------------------------


@dataclass
class Placement:
    """The optimized (or fixed) placement, ready for rasterization."""

    centers: np.ndarray       # (N, 3) world mm -- fitted sphere centers
    labels: np.ndarray        # (N,) uint8: 1 = low, 2 = high
    void_centers: np.ndarray  # (M, 3) world mm -- fitted void centers
    shift: np.ndarray         # (3,) world mm shift that won the search
    n_high: int
    n_centers: int
    packing_realized: float   # painted volume fraction (filled in by the caller)


def high_color_mask(pattern: str, sphere_indices: np.ndarray) -> np.ndarray:
    """Boolean ``(N,)`` mask: True where the lattice site is a **High** sphere.

    The High spheres are one *colour class* of the pattern's perfect
    colouring -- a closed-form maximum independent set of the pattern's
    neighbour graph, so **no two nearest-neighbour spheres are both High**
    (guaranteed by construction; no solver). The High fraction is:

      * simple cubic (SCP): 50 %  --  ``c = (i+j+k) mod 2``
      * FCC (AC) and HCP:   25 %  --  the 4-colourings below

    Valid at every lattice spacing and every lateral factor (it acts on the
    lattice indices, not the physical distances). ``sphere_indices`` is
    ``(N, 3)`` = ``(i, j, k)`` for SCP/AC, or ``(N, 4)`` = ``(i, j, k, b)`` for
    HCP (``b`` = which of the two basis atoms in the cell).
    """
    pattern = (pattern or "HCP").upper()
    idx = np.asarray(sphere_indices, dtype=np.int64)
    if idx.size == 0:
        return np.zeros(0, dtype=bool)
    if pattern == "SCP":
        return (idx[:, 0] + idx[:, 1] + idx[:, 2]) % 2 == 0
    if pattern == "AC":  # FCC (even-parity spheres of a cubic grid)
        return (idx[:, 1] + 2 * idx[:, 2]) % 4 == 0
    # HCP: idx is (i, j, k, b)
    return (idx[:, 0] + idx[:, 1] + 3 * idx[:, 3]) % 4 == 0


def optimize_placement(
    ctx: SFertContext,
    sphere_centers: np.ndarray,
    void_centers: np.ndarray,
    *,
    sphere_indices: np.ndarray,
    pattern: str,
    radius_mm: float,
    spacing_mm: float,
    lateral_spacing_factor: float = 1.0,
    full_sphere_pct: float = 100.0,
    optimize: bool = True,
    seed: int = 0,
    n_coarse: int = 30,
    n_fine: int = 15,
    # -- accepted for backward compatibility; no longer used (the assignment is
    #    now the closed-form perfect-colouring, and each search trial is O(n)) --
    time_fast_s: float = 1.0,      # noqa: ARG001
    time_final_s: float = 30.0,    # noqa: ARG001
    full_shell_only: bool = True,  # noqa: ARG001
) -> Placement:
    """Centroid-align, then (optionally) search the best lattice offset.

    The High/Low split is the pattern's *perfect-colouring* (one colour class
    = a maximum independent set of the neighbour graph: 50 % High for simple
    cubic, 25 % for HCP/FCC). It is applied at *every* candidate offset; the
    search only chooses the offset.

    With ``optimize=True``: a seeded coarse search over one full High/Low
    period (2 lattice cells) + a local refinement around the best offset. Each
    offset is scored by the **summed interior depth** (distance to the organ
    boundary) of the High peaks that fully fit -- so the winning offset places
    the High peaks deepest in the (possibly irregular) organ, not merely at its
    centroid. Deterministic for a given ``seed``.

    With ``optimize=False``: the fixed centroid-aligned lattice (offset 0),
    still carrying the High/Low colouring.
    """
    rng = np.random.default_rng(int(seed) if seed is not None else 0)
    pattern = (pattern or "HCP").upper()
    is_high = high_color_mask(pattern, sphere_indices)
    cell = lattice_cell_extent(pattern, spacing_mm, lateral_spacing_factor)
    search_cell = 2.0 * cell  # one full High/Low period
    void_radius = lattice_void_radius(spacing_mm, radius_mm)
    r_eff = float(radius_mm) * (float(full_sphere_pct) / 100.0)
    depth_cap = _DEPTH_CAP_R * float(radius_mm)
    nz, ny, nx = ctx.shape

    # Centroid alignment (C# behaviour): put the lattice centroid on the source COM.
    align = ctx.com_world - np.mean(sphere_centers, axis=0)
    base_s = sphere_centers + align
    base_v = void_centers + align

    def keep_and_depth(shift):
        """(kept_mask, summed interior depth of kept High peaks) at ``shift``.

        ``kept_mask`` is over the N raw lattice sites; depth is -1.0 when no
        High peak fully fits (an invalid candidate).
        """
        idx = ctx.world_to_index(base_s + shift)
        ok = (
            (idx[:, 0] >= 0) & (idx[:, 0] < nz)
            & (idx[:, 1] >= 0) & (idx[:, 1] < ny)
            & (idx[:, 2] >= 0) & (idx[:, 2] < nx)
        )
        keep = np.zeros(len(idx), dtype=bool)
        if ok.any():
            keep[ok] = ctx.edt[idx[ok, 0], idx[ok, 1], idx[ok, 2]] >= r_eff - 1e-9
        hk = is_high & keep
        if not hk.any():
            return keep, -1.0
        d = ctx.edt[idx[hk, 0], idx[hk, 1], idx[hk, 2]]
        return keep, float(np.sum(np.minimum(d, depth_cap)))

    if not optimize:
        keep, _ = keep_and_depth(np.zeros(3))
        centers = base_s[keep]
        if centers.size == 0:
            raise PlacementInfeasible(
                "No sphere fits inside the ROI. Reduce radius or spacing "
                "(or lower the full-spheres threshold)."
            )
        labels = np.where(is_high[keep], 2, 1).astype(np.uint8)
        voids = _fit_voids(ctx, base_v, void_radius)
        return Placement(
            centers=centers,
            labels=labels,
            void_centers=voids,
            shift=np.zeros(3),
            n_high=int((labels == 2).sum()),
            n_centers=len(centers),
            packing_realized=0.0,
        )

    def trial(shift):
        _, depth = keep_and_depth(shift)
        return None if depth < 0.0 else (depth, shift)

    # Baseline: the fixed centroid-aligned lattice (offset 0). The search only
    # moves away from it if a sampled offset places the High peaks deeper into
    # the organ (or fits more of them). Seeding with offset 0 guarantees the
    # search never returns a result worse than the plain centroid alignment.
    best = trial(np.zeros(3))
    for shift in rng.uniform(0.0, search_cell, size=(max(1, int(n_coarse)), 3)):
        t = trial(shift)
        if t is not None and (best is None or t[0] > best[0]):
            best = t

    if best is None:
        raise PlacementInfeasible(
            "No High peak fits inside the ROI at any searched offset. Reduce "
            "radius or spacing (or lower the full-spheres threshold)."
        )

    for _ in range(max(0, int(n_fine))):
        shift = np.clip(
            best[1] + rng.normal(0.0, 0.25 * float(radius_mm), 3), 0.0, search_cell
        )
        t = trial(shift)
        if t is not None and t[0] > best[0]:
            best = t

    shift = best[1]
    keep, _ = keep_and_depth(shift)
    centers = base_s[keep] + shift
    if centers.size == 0:
        raise PlacementInfeasible(
            "No sphere fits inside the ROI at the best offset. Reduce radius or spacing."
        )
    labels = np.where(is_high[keep], 2, 1).astype(np.uint8)
    voids = _fit_voids(ctx, base_v + shift, void_radius)
    n_high = int((labels == 2).sum())
    logger.info(
        "Lattice %s: %d spheres fitted, %d high (offset mm %s)",
        pattern, len(centers), n_high, np.round(shift, 2),
    )
    return Placement(
        centers=centers,
        labels=labels,
        void_centers=voids,
        shift=shift,
        n_high=n_high,
        n_centers=len(centers),
        packing_realized=0.0,
    )




# ---------------------------------------------------------------------------
# Voids (valley spheres)
# ---------------------------------------------------------------------------


def lattice_void_radius(spacing_mm: float, radius_mm: float) -> float:
    """Valley-sphere radius: ``(spacing - 2r) / 4`` (the C# formula).

    <= 0 when the spheres touch (spacing <= 2r) -- then there is no valley
    and no voids are created.
    """
    return max(0.0, (float(spacing_mm) - 2.0 * float(radius_mm)) / 4.0)


def _fit_voids(
    ctx: SFertContext,
    void_centers: np.ndarray,
    void_radius: float,
) -> np.ndarray:
    """Fit-test void centers (same EDT; the void sphere must fit fully).

    As in the C# tool, a void is kept iff the valley sphere fits inside the
    source ROI -- independent of which neighboring spheres were accepted.
    """
    if void_radius <= 0 or void_centers.size == 0:
        return np.zeros((0, 3))
    kept, _ = fit_centers(ctx, void_centers, void_radius, 100.0)
    return kept


# ---------------------------------------------------------------------------
# Rasterize once (ball / disk stencils in physical space)
# ---------------------------------------------------------------------------


def _ball_stencil(radius_mm: float, spacing_zyx) -> np.ndarray:
    """All voxel offsets ``(dz, dy, dx)`` whose world distance is < radius_mm.

    Precomputed once per (radius, spacing) -- painting is then a scatter of
    this stencil at each center.
    """
    sz, sy, sx = spacing_zyx
    nz = int(math.ceil(radius_mm / sz))
    ny = int(math.ceil(radius_mm / sy))
    nx = int(math.ceil(radius_mm / sx))
    g = np.mgrid[-nz:nz + 1, -ny:ny + 1, -nx:nx + 1]
    d2 = (g[0] * sz) ** 2 + (g[1] * sy) ** 2 + (g[2] * sx) ** 2
    # argwhere yields 0-based *positions*; the coordinate values are position
    # minus the lower bound (nz, ny, nx). Return true offsets centred on 0.
    pos = np.argwhere(d2 < radius_mm * radius_mm - 1e-12)
    return pos - np.array([nz, ny, nx])  # (M, 3) in (z, y, x)


def _disk_stencil(radius_mm: float, spacing_xy) -> np.ndarray:
    """All in-plane voxel offsets ``(dy, dx)`` with world distance < radius."""
    sy, sx = spacing_xy
    ny = int(math.ceil(radius_mm / sy))
    nx = int(math.ceil(radius_mm / sx))
    g = np.mgrid[-ny:ny + 1, -nx:nx + 1]
    d2 = (g[0] * sy) ** 2 + (g[1] * sx) ** 2
    pos = np.argwhere(d2 < radius_mm * radius_mm - 1e-12)
    return pos - np.array([ny, nx])  # (M, 2) in (y, x)


def paint_labels(
    ctx: SFertContext,
    centers_world: np.ndarray,
    labels: np.ndarray,
    radius_mm: float,
) -> np.ndarray:
    """Paint the ball stencil at each center into a uint8 label volume.

    Low (1) is painted first, high (2) last (stable argsort by value): a later
    paint overwrites, so high spheres win any pixel overlap (which is
    impossible anyway -- high spheres are mutually non-touching).
    """
    out = np.zeros(ctx.shape, dtype=np.uint8)
    if centers_world.size == 0:
        return out
    idx = ctx.world_to_index(centers_world)
    off = _ball_stencil(radius_mm, ctx.spacing_zyx)
    nz, ny, nx = ctx.shape
    order = np.argsort(labels, kind="stable")
    for k in order:
        p = idx[k] + off
        m = (
            (p[:, 0] >= 0) & (p[:, 0] < nz)
            & (p[:, 1] >= 0) & (p[:, 1] < ny)
            & (p[:, 2] >= 0) & (p[:, 2] < nx)
        )
        p = p[m]
        out[p[:, 0], p[:, 1], p[:, 2]] = labels[k]
    return out


def _as_sitk(arr: np.ndarray, ctx: SFertContext) -> sitk.Image:
    """Wrap a (z, y, x) boolean/uint8 array as a sitk mask on the geometry."""
    result = sitk.GetImageFromArray(arr.astype(np.uint8))
    result.CopyInformation(ctx.source_mask)
    return result


def sphere_masks_from_placement(ctx: SFertContext, placement: Placement, radius_mm: float):
    """Rasterize the placement -> (all_spheres, high, low) sitk masks.

    All masks are cropped to the source ROI (the C# `.And(target)` step).
    """
    labels = paint_labels(ctx, placement.centers, placement.labels, radius_mm)
    all_m = (labels > 0) & ctx.mask
    high_m = (labels == 2) & ctx.mask
    low_m = (labels == 1) & ctx.mask
    return _as_sitk(all_m, ctx), _as_sitk(high_m, ctx), _as_sitk(low_m, ctx)


def void_masks_from_placement(
    ctx: SFertContext,
    placement: Placement,
    spacing_mm: float,
    radius_mm: float,
) -> Tuple[sitk.Image, sitk.Image]:
    """Rasterize voids -> (voids, core_voids) sitk masks.

    The core void (radius ``void_radius/2``) is only produced when it is
    smaller than the void itself, i.e. ``spacing > 6·radius`` (C# behaviour);
    otherwise the returned core mask is empty.
    """
    void_r = lattice_void_radius(spacing_mm, radius_mm)
    if void_r <= 0 or placement.void_centers.size == 0:
        empty = _as_sitk(np.zeros(ctx.shape, dtype=bool), ctx)
        return empty, empty
    vlabels = paint_labels(ctx, placement.void_centers, np.ones(len(placement.void_centers), dtype=np.uint8), void_r)
    voids = (vlabels > 0) & ctx.mask
    if float(spacing_mm) > 6.0 * float(radius_mm):
        clabels = paint_labels(ctx, placement.void_centers, np.ones(len(placement.void_centers), dtype=np.uint8), void_r / 2.0)
        core = (clabels > 0) & ctx.mask
    else:
        core = np.zeros(ctx.shape, dtype=bool)
    return _as_sitk(voids, ctx), _as_sitk(core, ctx)


# ---------------------------------------------------------------------------
# Lattice Rods (2D grid of straight / tilted cylindrical rods)
# ---------------------------------------------------------------------------


def lattice_rods(
    source_mask: sitk.Image,
    *,
    radius_mm: float,
    spacing_x_mm: float,
    spacing_y_mm: float,
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
    tilt_x_deg: float = 0.0,
    tilt_y_deg: float = 0.0,
    z_start_mm: Optional[float] = None,
    z_end_mm: Optional[float] = None,
    center_x_mm: Optional[float] = None,
    center_y_mm: Optional[float] = None,
) -> sitk.Image:
    """Rasterize a 2D grid of (optionally tilted) cylindrical rods.

    Coordinates first: the rod centers/axes are computed parametrically
    (below), then the cylinders are painted in one pass. The grid is centered
    on ``center_x/y`` (default: the source ROI's in-plane centre of mass);
    each rod is a column of disk slices whose centers move by
    ``(z - z_center)·tan(tilt)`` per slice (the C# tilt behaviour). The result
    is cropped to the source ROI.
    """
    ctx = make_context(source_mask)
    _check_feasible(ctx, radius_mm)
    if spacing_x_mm <= 0 or spacing_y_mm <= 0:
        raise PlacementInfeasible("Rod grid spacing must be > 0 in both directions.")

    r = float(radius_mm)
    sx, sy = float(spacing_x_mm), float(spacing_y_mm)
    ox, oy = float(offset_x_mm or 0.0), float(offset_y_mm or 0.0)
    tan_x = math.tan(math.radians(float(tilt_x_deg or 0.0)))
    tan_y = math.tan(math.radians(float(tilt_y_deg or 0.0)))

    # Grid center: explicit isocenter override, else the source in-plane COM.
    if center_x_mm is None or center_y_mm is None:
        cx = float(center_x_mm) if center_x_mm is not None else float(ctx.com_world[0])
        cy = float(center_y_mm) if center_y_mm is not None else float(ctx.com_world[1])
    else:
        cx, cy = float(center_x_mm), float(center_y_mm)

    # Z range: explicit or the source's z extent (world z, slice-normal axis).
    z_lo = ctx.bbox_lo[2] if z_start_mm is None else float(z_start_mm)
    z_hi = ctx.bbox_hi[2] if z_end_mm is None else float(z_end_mm)
    if z_lo > z_hi:
        z_lo, z_hi = z_hi, z_lo
    z_center = 0.5 * (z_lo + z_hi)

    # Grid extent: cover the source's in-plane bbox (one extra rod each side).
    gx_lo = math.floor((ctx.bbox_lo[0] - cx) / sx) - 1
    gx_hi = math.ceil((ctx.bbox_hi[0] - cx) / sx) + 1
    gy_lo = math.floor((ctx.bbox_lo[1] - cy) / sy) - 1
    gy_hi = math.ceil((ctx.bbox_hi[1] - cy) / sy) + 1
    gxs = np.arange(gx_lo, gx_hi + 1)
    gys = np.arange(gy_lo, gy_hi + 1)
    gx, gy = np.meshgrid(gxs, gys, indexing="ij")
    base_ix = cx + gx * sx + ox
    base_iy = cy + gy * sy + oy

    out = np.zeros(ctx.shape, dtype=np.uint8)
    disk = _disk_stencil(r, (ctx.spacing[1], ctx.spacing[0]))
    nz = ctx.shape[0]
    dxz = ctx.D[2, 2] * ctx.spacing[2]  # world z per slice index
    if abs(dxz) < 1e-12:
        raise PlacementInfeasible("Cannot resolve the slice-normal axis from the mask direction.")

    iz_start = int(math.floor((z_lo - ctx.origin[2]) / dxz))
    iz_end = int(math.ceil((z_hi - ctx.origin[2]) / dxz))
    for iz in range(max(0, iz_start), min(nz, iz_end + 1)):
        z_w = ctx.origin[2] + dxz * iz
        if not (z_lo - 1e-9 <= z_w <= z_hi + 1e-9):
            continue
        shift_x = (z_w - z_center) * tan_x
        shift_y = (z_w - z_center) * tan_y
        x_w = base_ix + shift_x
        y_w = base_iy + shift_y
        # Per-slice world -> in-plane index (exact along x/y for any direction).
        d = np.stack([x_w.ravel(), y_w.ravel(), z_w * np.ones(x_w.size)], axis=1) - ctx.origin
        img = np.einsum("ij,nj->ni", ctx.D.T, d)
        iy = np.rint(img[:, 1] / ctx.spacing[1]).astype(np.int64)
        ix = np.rint(img[:, 0] / ctx.spacing[0]).astype(np.int64)
        base = np.stack([iy, ix], axis=1)  # (R, 2) in (y, x)
        p = base[:, None, :] + disk[None, :, :]  # (R, M, 2) outer sum
        m = (
            (p[:, :, 0] >= 0) & (p[:, :, 0] < ctx.shape[1])
            & (p[:, :, 1] >= 0) & (p[:, :, 1] < ctx.shape[2])
        )
        if m.any():
            py = p[m][:, 0]
            px = p[m][:, 1]
            out[iz, py, px] = 1

    out &= ctx.mask
    return _as_sitk(out, ctx)


# ---------------------------------------------------------------------------
# Packing ratio (theoretical, for the live UI label)
# ---------------------------------------------------------------------------


def theoretical_packing_ratio(
    pattern: str,
    radius_mm: float,
    spacing_mm: float,
    lateral_spacing_factor: float = 1.0,
) -> Optional[float]:
    """Fraction of space filled by the lattice's spheres, before any cropping.

    Closed forms per pattern (atoms·(4/3)πr³ / cell volume, lateral factor L
    scales the in-plane cell area by L²):

      HCP: (8 / 3√2)·π·(r/s)³/L²   -> 74.05 % at s = 2r, L = 1 (close packing)
      SCP: (4/3)·π·(r/s)³/L²       -> 52.36 % at s = 2r
      AC : (2/3)·π·(r/s)³/L²       -> 74.05 % at s = r·√2, L = 1 (FCC close packing)

    CVT3D (and friends) have no fixed lattice -- returns ``None`` (the caller
    shows the *realized* ratio after a run instead).
    """
    pattern = (pattern or "").upper()
    if pattern not in PATTERNS or spacing_mm <= 0:
        return None
    q = (float(radius_mm) / float(spacing_mm)) ** 3 / (float(lateral_spacing_factor) ** 2)
    if pattern == "HCP":
        return (8.0 / (3.0 * math.sqrt(2.0))) * math.pi * q
    if pattern == "SCP":
        return (4.0 / 3.0) * math.pi * q
    return (2.0 / 3.0) * math.pi * q  # AC (FCC checkerboard)


# ---------------------------------------------------------------------------
# Triadic colouring of the derived ROIs
# ---------------------------------------------------------------------------
# The rule's single output colour is the base. The auxiliary ROIs (High/Low for
# Lattice Sphere, Inverse for Lattice Rods) are coloured from the same base via
# a *triadic* scheme (hues 120° apart on the colour wheel), so the physicist
# picks one colour and the engine derives a coherent, distinguishable triad.
# This mirrors the front-end swatch preview exactly (see the JS
# ``_triadicRGB`` in rule_based_pipeline_builder.js).

# Neutral greys for the void / core-void ROIs (secondary, not part of the triad).
_VOID_GREY = (150, 150, 150)
_CORE_VOID_GREY = (190, 190, 190)


def _rgb_to_hsl(r: int, g: int, b: int) -> Tuple[float, float, float]:
    """Return (h, s, l) with h in [0, 360), s/l in [0, 1]."""
    rn, gn, bn = r / 255.0, g / 255.0, b / 255.0
    mx, mn = max(rn, gn, bn), min(rn, gn, bn)
    l = (mx + mn) / 2.0
    if mx == mn:
        return 0.0, 0.0, l
    d = mx - mn
    s = d / (2.0 - mx - mn) if l > 0.5 else d / (mx + mn)
    if mx == rn:
        h = ((gn - bn) / d + (6.0 if gn < bn else 0.0))
    elif mx == gn:
        h = ((bn - rn) / d + 2.0)
    else:
        h = ((rn - gn) / d + 4.0)
    return h * 60.0, s, l


def _hsl_to_rgb(h: float, s: float, l: float) -> Tuple[int, int, int]:
    h = (h % 360.0) / 360.0
    if s == 0.0:
        v = int(round(l * 255.0))
        return (v, v, v)

    def f(p: float, q: float, t: float) -> float:
        if t < 0.0:
            t += 1.0
        if t > 1.0:
            t -= 1.0
        if t < 1.0 / 6.0:
            return p + (q - p) * 6.0 * t
        if t < 0.5:
            return q
        if t < 2.0 / 3.0:
            return p + (q - p) * (2.0 / 3.0 - t) * 6.0
        return p

    q = l * (1.0 + s) if l < 0.5 else l + s - l * s
    p = 2.0 * l - q
    return (
        int(round(f(p, q, h + 1.0 / 3.0) * 255.0)),
        int(round(f(p, q, h) * 255.0)),
        int(round(f(p, q, h - 1.0 / 3.0) * 255.0)),
    )


def rotate_hue_rgb(rgb: Tuple[int, int, int], deg: float) -> Tuple[int, int, int]:
    """Rotate a colour's hue by ``deg`` (saturation/lightness preserved)."""
    h, s, l = _rgb_to_hsl(int(rgb[0]), int(rgb[1]), int(rgb[2]))
    return _hsl_to_rgb(h + deg, s, l)


def triadic_rgb(base: Tuple[int, int, int]) -> Tuple[Tuple[int, int, int],
                                                     Tuple[int, int, int],
                                                     Tuple[int, int, int]]:
    """The triadic set: (base, base+120°, base+240°)."""
    return (tuple(base), rotate_hue_rgb(base, 120.0), rotate_hue_rgb(base, 240.0))


def lattice_aux_color(
    base: Tuple[int, int, int], suffix: str
) -> Tuple[int, int, int]:
    """Colour for a lattice auxiliary ROI, derived triadically from ``base``.

    High/Low (and Rods' Inverse) take the two triadic partners; the void /
    core-void ROIs use a neutral grey (secondary, outside the triad).
    """
    s = (suffix or "").lower()
    if s in ("high", "inverse"):
        return rotate_hue_rgb(base, 120.0)
    if s == "low":
        return rotate_hue_rgb(base, 240.0)
    if s == "corevoid":
        return _CORE_VOID_GREY
    if s == "voids":
        return _VOID_GREY
    return tuple(base)



# ---------------------------------------------------------------------------
# Top-level API (used by the execution handlers)
# ---------------------------------------------------------------------------

# Small LRU cache so the aux ops (high / low / voids / core) reuse the
# expensive placement computed by the primary ``lattice_sphere`` op instead of
# re-running the optimizer. Keyed by a hash of the source mask (shape + voxel
# count) + the placement params + the mask geometry, so a stale hit is
# impossible while the live mask object is alive (the engine keeps it in its
# LazyMaskCache for the whole step).
_PLACEMENT_CACHE: "OrderedDict[str, Placement]" = OrderedDict()
_PLACEMENT_CACHE_MAX = 8


def _placement_cache_key(source_mask: sitk.Image, params: Dict) -> str:
    arr = sitk.GetArrayFromImage(source_mask)
    h = hashlib.sha1()
    h.update(str(arr.shape).encode("ascii"))
    h.update(str(arr.dtype).encode("ascii"))
    h.update(str(int(arr.sum())).encode("ascii"))
    h.update(repr(sorted((str(k), str(v)) for k, v in (params or {}).items())).encode("utf-8"))
    h.update(np.asarray(source_mask.GetOrigin()).tobytes())
    h.update(np.asarray(source_mask.GetSpacing()).tobytes())
    h.update(np.asarray(source_mask.GetDirection()).tobytes())
    return h.hexdigest()


def compute_placement(source_mask: sitk.Image, params: Dict) -> Placement:
    """Full Lattice-Sphere pipeline: context -> candidates -> fit/optimize.

    Cached (LRU) per (source mask, params) so the aux ops share the result.
    ``params``: pattern, radius_mm, spacing_mm, lateral_spacing_factor,
    x_shift_mm, y_shift_mm, full_sphere_pct, optimize_high_spheres,
    optimize_seed, optimize_coarse, optimize_fine. (``optimize_time_*`` and
    ``full_shell_only`` are accepted but ignored -- the High/Low assignment is
    now the closed-form perfect-colouring, not a time-limited MILP.)
    """
    key = _placement_cache_key(source_mask, params)
    cached = _PLACEMENT_CACHE.get(key)
    if cached is not None:
        _PLACEMENT_CACHE.move_to_end(key)
        return cached

    ctx = make_context(source_mask)
    radius_mm = float(params["radius_mm"])
    spacing_mm = float(params["spacing_mm"])
    _check_feasible(ctx, radius_mm)

    spheres, voids, sidx = pattern_candidates(
        ctx,
        params.get("pattern", "HCP"),
        spacing_mm,
        float(params.get("lateral_spacing_factor", 1.0) or 1.0),
        float(params.get("x_shift_mm", 0.0) or 0.0),
        float(params.get("y_shift_mm", 0.0) or 0.0),
    )
    placement = optimize_placement(
        ctx,
        spheres,
        voids,
        sphere_indices=sidx,
        pattern=params.get("pattern", "HCP"),
        radius_mm=radius_mm,
        spacing_mm=spacing_mm,
        lateral_spacing_factor=float(params.get("lateral_spacing_factor", 1.0) or 1.0),
        full_sphere_pct=float(params.get("full_sphere_pct", 100.0) or 100.0),
        optimize=bool(params.get("optimize_high_spheres", True)),
        seed=int(params.get("optimize_seed", 0) or 0),
        n_coarse=int(params.get("optimize_coarse", 30) or 0),
        n_fine=int(params.get("optimize_fine", 15) or 0),
        time_fast_s=float(params.get("optimize_time_fast_s", 1.0) or 1.0),
        time_final_s=float(params.get("optimize_time_final_s", 30.0) or 30.0),
        full_shell_only=bool(params.get("full_shell_only", True)),
    )
    _PLACEMENT_CACHE[key] = placement
    if len(_PLACEMENT_CACHE) > _PLACEMENT_CACHE_MAX:
        _PLACEMENT_CACHE.popitem(last=False)
    return placement


def sphere_masks(source_mask: sitk.Image, params: Dict) -> Tuple[sitk.Image, sitk.Image, sitk.Image]:
    """(all_spheres, high, low) sitk masks for a Lattice-Sphere op (cached)."""
    placement = compute_placement(source_mask, params)
    ctx = make_context(source_mask)
    return sphere_masks_from_placement(ctx, placement, float(params["radius_mm"]))


def void_masks(source_mask: sitk.Image, params: Dict) -> Tuple[sitk.Image, sitk.Image]:
    """(voids, core_voids) sitk masks (cached placement; cheap re-rasterization)."""
    placement = compute_placement(source_mask, params)
    ctx = make_context(source_mask)
    return void_masks_from_placement(
        ctx, placement, float(params["spacing_mm"]), float(params["radius_mm"])
    )


def placement_summary(source_mask: sitk.Image, params: Dict) -> Dict:
    """Stats for the step/job summary (realized packing ratio, high count).

    Uses the cached placement (cheap if the masks were already computed).
    """
    placement = compute_placement(source_mask, params)
    ctx = make_context(source_mask)
    labels = paint_labels(ctx, placement.centers, placement.labels, float(params["radius_mm"]))
    painted = int((labels > 0).sum())
    high_vox = int((labels == 2).sum())
    return {
        "pattern": str(params.get("pattern", "HCP")).upper(),
        "spheres": placement.n_centers,
        "high_spheres": placement.n_high,
        "spheres_voxels": painted,
        "high_spheres_voxels": high_vox,
        "source_voxels": ctx.voxel_count,
        "packing_realized": float(painted) / float(ctx.voxel_count) if ctx.voxel_count else 0.0,
        "high_fraction": float(high_vox) / float(painted) if painted else 0.0,
    }


def clear_placement_cache() -> None:
    """Drop all cached placements (tests / memory hygiene)."""
    _PLACEMENT_CACHE.clear()


__all__ = [
    "Placement",
    "PlacementInfeasible",
    "SFertContext",
    "PATTERNS",
    "make_context",
    "pattern_candidates",
    "lattice_cell_extent",
    "fit_centers",
    "high_color_mask",
    "optimize_placement",
    "lattice_void_radius",
    "paint_labels",
    "sphere_masks",
    "void_masks",
    "lattice_rods",
    "theoretical_packing_ratio",
    "compute_placement",
    "placement_summary",
    "clear_placement_cache",
]
