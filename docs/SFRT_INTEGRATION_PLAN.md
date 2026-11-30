# SFRT Lattice Sphere + Lattice Rods → Rule-Based Segmentation Integration Plan

Status: DRAFT (research/analysis complete, implementation not started)
Source repo studied: `Varian-MedicalAffairsAppliedSolutions/MAAS-SFRThelper` (cloned to `/tmp/MAAS-SFRThelper`, commit `3948b34`)
Target: `rule_based_segmentation/` (RBS), reusing the shared operation layer in `dicom_handler/utils/structure_generation/`.

---

## 1. Executive summary

MAAS-SFRThelper is a .NET/Eclipse (ESAPI) WPF add-in. Two of its tabs are the
subject of this plan:

1. **Lattice Sphere** (C# tab: *SphereLattice*) — rasterizes a 3D lattice of small spheres ("peaks") inside
 a selected PTV, optionally with complementary "valley" (void) spheres, using
 one of the placement patterns (HCP — the default —, SCP, alternating-cubic,
   CVT3D; the C# tab also has Mayo-MC, which is **not implemented in our port**
   per user decision).
 Core code: `MAAS-SFRThelper/ViewModels/SphereDialogViewModel.cs` (2167 lines).
2. **Lattice Rods** (C# tab: *RapidRods*) — rasterizes a 2D grid of
(optionally tilted) cylindrical rods
 through the selected PTV, optionally also emitting the inverse (PTV − rods).
 Core code: `MAAS-SFRThelper/ViewModels/GridDialogViewModel.cs` (530 lines;
 the tab is mounted in `Views/MainWindow.xaml(.cs)` as `RapidRodsTab`).

Both operate on a **single source ROI** (a PTV), which matches the RBS rule
model exactly. The plan is to add **two new rule types** to RBS:

- `LATTICE_SPHERE` (UI: "Lattice Sphere") — config: pattern (**default HCP**,
also SCP / alternating-cubic; Mayo MC not implemented),
radius, spacing, x/y shift, lateral spacing factor, full-spheres threshold,
create-voids (**default on**), plus the **placement optimizer** (default on):
coordinates-first pipeline, a closed-form **perfect-colouring** High/Low split
(one colour class = a provably-maximum independent set of the pattern's
nearest-neighbour graph: 50 % High for simple cubic, 25 % for HCP/FCC),
lattice-offset search that maximises interior depth, single rasterization
pass. Outputs: rule ROI =
union of all spheres (single structure, always), aux single-structure ROIs
`{name}_High` / `{name}_Low` (optimizer) and `{name}_Voids` (default on),
`{name}_CoreVoid` when `spacing > 6·radius` (§6.4, §6.11). `name` is
user-selectable in the UI like every other operation; aux ROIs are labelled
from it. The builder shows the **packing ratio** live (§6.12).
- `LATTICE_RODS` (UI: "Lattice Rods") — config: radius, spacing X/Y, offset
X/Y, tilt X/Y, z-range, create-inverse.

They execute as mask operations in the shared operation layer
(`structure_generation`), so they are automatically available to any consumer
of that catalog. Implementation notes, deviations from the C# reference, the
full change list, and a phased rollout are in the sections below.

> ⚠️ **Licensing note (read first):** the MAAS-SFRThelper repo is **not open
> source**. It is distributed under a *Varian Limited Use Software License
> Agreement* (`license.txt`, `docs/index.md`): internal use only, no
> redistribution of the software *or modifications*, no third-party disclosure.
> Consequences for this project:
>
> - Re-implement the **algorithms** in Python from the mathematics/papers
> (HCP lattice geometry, Lloyd relaxation for
> CVT3D) rather than doing a literal line-by-line translation. (Mayo MC is out
> of scope — user decision — so its source, Deufel et al. 2024, is not ported.)
> - Keep the repo **out of the codebase** (do not vendor the .cs files or copy
> non-trivial verbatim code blocks).
> - Add an attribution line to the new module(s) and to
> `docs/THIRD_PARTY_NOTICES_PYTHON.md` crediting the source project and, where
> applicable, the underlying publications (e.g. the CVT3D/Lloyd method).
> - Confirm with MAAS that porting the *functionality* into the Draw platform
> is permitted under the agreement before the code ships.

---

## 2. Source code map (MAAS-SFRThelper)

Everything relevant, with what each file contributes:

### Lattice Sphere (C# tab: *SphereLattice*)


| File                                                                  | Role                                                                                                                                                                                                                                                                                                                                             |
| --------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `MAAS-SFRThelper/ViewModels/SphereDialogViewModel.cs` (2167 lines)    | **All** SphereLattice logic: UI state, lattice builders (`BuildHexGrid`, `BuildGrid`, `BuildAlternatingCubicGrid`), CVT3D + Mayo orchestration (`BuildSpheres`), sphere/void rasterization (`BuildSphere`, `CreateContour`), centroid alignment (`CalculateVolumeCentroid`), structure creation (`CreateStructure`), CSV export (`ExportData*`). |
| `Voronoi3d/CVT3D.cs` (272)                                            | Lloyd-relaxation CVT3D: `GenerateRandomPoints` (Halton / HexGrid engines), `LloydRelaxation`, `ComputeCentroid`.                                                                                                                                                                                                                                 |
| `Voronoi3d/RandomEngines/*`                                           | `HaltonSequence3D`, `HexGrid3D`, `RandomEngineFactory` (sampling engines for CVT3D).                                                                                                                                                                                                                                                             |
| `Voronoi3d/CVTSettings.cs`                                            | Settings bag (generator count, sampling method, void flag, hex seed points).                                                                                                                                                                                                                                                                     |
| `MAAS-SFRThelper/Services/MayoLattice/MayoPlacementService.cs` (305)  | Orchestrator: feasible region → slice COMs → Monte Carlo; constraint QA. Ref: Deufel et al. 2024. **Reference only — NOT ported (user decision).**                                                                                                                                                                                                                                                |
| `MAAS-SFRThelper/Services/MayoLattice/MayoConstraints.cs` (271)       | Mayo parameters (RSphere, DGtv, DOar, DCenter, ZSep, DCoAxial, Mu, seed, …) + `Validate()`.                                                                                                                                                                                                                                                      |
| `MAAS-SFRThelper/Services/MayoLattice/FeasibleRegionBuilder.cs` (298) | Builds PPossible: GTV eroded by DGtv+RSphere minus OARs dilated by DOar+RSphere; rasterized to a point list.                                                                                                                                                                                                                                     |
| `MAAS-SFRThelper/Services/MayoLattice/HdbscanClustering.cs` (879)     | HDBSCAN (vendored) for axial slice COM detection.                                                                                                                                                                                                                                                                                                |
| `MAAS-SFRThelper/Services/MayoLattice/MonteCarloEngine.cs` (598)      | Metropolis MC placement with centralization pressure (Mu) + gradient-walk refinement.                                                                                                                                                                                                                                                            |
| `MAAS-SFRThelper/Services/MayoLattice/SliceCOMCalculator.cs` (191)    | Per-axial-slice center-of-mass via HDBSCAN clustering of feasible points.                                                                                                                                                                                                                                                                        |


### Lattice Rods (C# tab: *RapidRods*)


| File                                                      | Role                                                                                                                                                                                                                                                              |
| --------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `MAAS-SFRThelper/ViewModels/GridDialogViewModel.cs` (530) | **All** RapidRods logic: target scan (`ScanTarget`), 2D grid construction (`Create2Dgrid`, `GetOrCreateForInGrid`), canvas coordinate mapping (`CoordinateConverter`), rod rasterization (`CreateGridStructure`), outputs (`CreateGrid`, `CreateGridAndInverse`). |
| `MAAS-SFRThelper/ViewModels/CoordinateConverter.cs`       | mm ↔ canvas px mapping (UI only, not needed for the port).                                                                                                                                                                                                        |
| `MAAS-SFRThelper/Models/Circle.cs`, `BaseObject.cs`       | UI drawing objects (grid circles the user can select/deselect).                                                                                                                                                                                                   |
| `MAAS-SFRThelper/Views/MainWindow.xaml(.cs)`              | Tab wiring: `RapidRodsTab.Content = new GridDialog(esapiWorker)`.                                                                                                                                                                                                 |


### Not relevant to this plan

`GridBlockCreator.cs` (Eclipse script launcher + EULA/expiration), `GridTest/`
and `GridBlockJoiner/` (separate helper projects), SCART / Optimization /
Evaluation tabs, `SphereExtractor.cs`, `StructureExtension.cs`,
`EsapiWorker.cs` (thread-dispatch wrapper for ESAPI calls).

### Key C# ESAPI calls the port must replace


| ESAPI call                                                        | Python replacement                                                           |
| ----------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| `sc.Image.ZRes`, `sc.Image.Origin.z`                              | `image.GetSpacing()`, `image.GetOrigin()`                                    |
| `structure.MeshGeometry.Bounds`                                   | `get_structure_bounding_box(mask)` (structure\_generation/geometry.py)       |
| `ptv.Margin(m)` / `ptv.LargeMargin(m)`                            | `operations.apply_sdf_margin(mask, m)` (scipy EDT — true 3D mm margin)       |
| `struct.IsPointInsideSegment(pt)`                                 | boolean mask lookup at the voxel index of `pt`                               |
| `struct.AddContourOnImagePlane(contour, z)`                       | vectorized 3D ball/rod rasterization on the mask grid (see §6)               |
| `struct.SegmentVolume = a.And(b)` / `.Or(c)` / `target.Sub(grid)` | `sitk.And/Or` / `operations.boolean_subtraction`                             |
| `sc.PlanSetup.Beams.First().IsocenterPosition`                    | **no equivalent in RBS** → use the source PTV's in-plane centroid (see §6.5) |
| `structure.ConvertToHighResolution()`                             | n/a (masks are already at image resolution; contours extracted by rt-utils)  |


---

## 3. Lattice Sphere (C# tab: *SphereLattice*) — full algorithm analysis

All code in `SphereDialogViewModel.cs` unless noted. Units are mm; the C#  
"spacing" is a multiple of the CT slice thickness (z-res) chosen from a  
dropdown; in our port spacing is a free number (validated against voxel size). 

**COMMENT: Our sphere lattice algorithm need not erode the target structure.**
✅ **Resolved (see §6.11):** adopted. The port computes one Euclidean distance
transform (EDT) of the source ROI per run (cached) and tests each candidate
center with `edt[center_voxel] ≥ r·(full_sphere_pct/100)` instead of building
eroded "retract" masks. This is more accurate (exact continuous distance, no
1.01/1.35 fudge factors) and enables the **optimal-placement** extension: every
pattern maps out sphere *centroids first*, the High/Low split is a closed-form
perfect-colouring (a provably-maximum independent set of the lattice's
nearest-neighbour graph), a lattice offset is chosen, and rasterization happens
**once**. The C# erosion
steps below are reference only.

### 3.1 Inputs / UI state


| Option                                  | C# field                                                | Notes                                                                                                                                    |
| --------------------------------------- | ------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| Target                                  | `TargetSelected`                                        | structures whose `DicomType` contains "TV" (PTV/CTV/GTV…); non-empty only                                                                |
| Pattern                                 | `IsHex` / `IsRect` / `IsRectAlt` / `IsCVT3D` / `IsMayo` | HCP (**default**) / SCP / AC / CVT3D — Mayo MC **not ported** (user decision)                                                                                   |
| Radius                                  | `Radius`                                                | sphere radius; must be > 0 and ≤ spacing/2 (`CanCreateLattice`); warning (not error) if spacing < 1.1× diameter (`PreSpheres`)           |
| Spacing                                 | `SpacingSelected`                                       | center-to-center distance; C# restricts to integer multiples of z-res (1..79)                                                            |
| Lattice X/Y Shift                       | `XShift`, `YShift`                                      | lateral (transverse) translation applied after centroid alignment                                                                        |
| Lateral Spacing Factor                  | `LateralScalingFactor`                                  | multiplies X/Y spacing only (z unaffected)                                                                                               |
| Full Spheres Only slider                | `VThresh` (0–100, 100 = full)                           | fit threshold: a sphere of radius `r·pct/100` must fit fully inside the PTV (EDT test, §6.11)                                              |
| Create spheres as single structure only | `CreateSingle`                                          | merges all spheres into one ROI (vs `Sphere_0..N`). **COMMENT: We will need this as a default option.** ✅ **Resolved:** single-structure output is the *only* mode in RBS — always on, no parameter (per-sphere ROIs deferred, §6.9).                                  |
| Create void structures                  | `CreateNullsVoids`                                      | also rasterizes valley spheres (see 3.7) **COMMENT : This needst o be done as default. Also These spheres need to be single structure.** ✅ **Resolved:** `create_voids` defaults to **True**; voids are always a **single** aux ROI `{name}_Voids` (plus optional `{name}_CoreVoid`, §6.4). |
| Export CSV                              | `ExportData*`                                           | config/positions/statistics CSVs — **low priority for us** (user: skip for now)                                                          |


### 3.2 Pipeline (per run, `BuildSpheres(alignGrid=True)`)

1. **(C# only — not ported.)** The C# code erodes the PTV into "retract"
   control volumes used as center-placement regions. **This plan has no
   retract volume**: the EDT fit test (§6.11) decides for each candidate
   center whether the sphere fits, replacing erosion entirely.
2. **z start snap**: `z0 = origin.z + round((boundsZ − origin.z)/zRes)·zRes`
 (snap lattice start to the nearest slice plane).
3. **Lattice generation** per pattern (inside the PTV bounding box) → list of
 points, each tagged `Sphere` or `Void`. Points are kept only if the sphere of
 the appropriate radius fits fully inside the PTV (C#: `IsPointInsideSegment`
 against the eroded volume; our port: the EDT test, §6.11).
4. **Centroid alignment**: offset = centroid of the center-placement region −
 mean(sphere positions). All points (spheres and voids) are translated by
 `offset + (XShift, YShift, 0)` and **re-tested** for fit (translated points
 that no longer fit are dropped; §6.11).
5. **Rasterize spheres**: for each sphere center, a circle of in-plane radius
 `r_z = sqrt(r² − (z_slice − z_c)²)` is drawn on every slice whose z is within
 r of the center (500-point circle, `CreateContour`); each sphere is then
 intersected with the *original* PTV (crop), and unioned into the main
 structure (`LatticeHex`/`LatticeRect`/`LatticeAltCubic`/`CVT3D`/`LatticeMayo`).
 With `CreateSingle=false`, each sphere also gets its own `Sphere_N` structure
 (we do not port per-sphere structures — see §6.4).
6. **Voids** (if enabled): valley spheres at the Void points, radius
 `voidRadius = (spacing − 2r)/4`, only where the point lies inside the
 *bounding box of the generated spheres*; each void sphere is intersected
 with the PTV and unioned into a `Voids` structure. If `voidRadius > r`,
 a second, smaller "core" sphere of radius `voidRadius/2` is unioned into a
 `coreVoid` structure (guides dose to the middle of each valley).
7. Cleanup: pre-existing `Sphere*` structures are deleted before the run;
 transient helper structures are removed at the end (in our port they are
 masks, so nothing to clean up).

### 3.3 Pattern math (from `BuildGrid`, `BuildAlternatingCubicGrid`, `BuildHexGrid`)

Let `s` = spacing, `L` = lateral spacing factor, bbox = (X,Y,Z) from the PTV.

**SCP (simple cubic)** — `BuildGrid`:

- spheres on a grid: `x = Xstart + i·s` (i = 0..), `y` similarly, `z = z0 + k·s`.
Lateral scaling: `pt = (x·L, y·L, z)` (note: L multiplies the *coordinate*,
so the effective lateral spacing becomes `s·L`).
- voids: same grid shifted by `(s/2, s/2, s/2)` before scaling:
`ptVoid = ((x + s/2)·L, (y + s/2)·L, z + s/2)`; kept if the void sphere fits (EDT test, §6.11).

**AC (alternating cubic)** — `BuildAlternatingCubicGrid`:

- single grid `x = Xstart + i·s, y = Ystart + j·s, z = Zstart + k·s`,
scaled laterally by L.
- role by parity: `(i + j + k) % 2 == 0` → **sphere**, else **void**
(checkerboard; spheres and voids share the same cubic lattice, so the
"valleys" are exactly the non-sphere nodes).

**HCP (hexagonal close-packed)** — `BuildHexGrid`:

- nearest-neighbor distance = s (i.e. `ipA = s`).
- lattice vectors: `a1 = (s·L, 0, 0)`,
`a2 = (−0.5·s·L, (√3/2)·s·L, 0)`, `a3 = (0, 0, c)` with
`c = √(8/3)·s` (ideal HCP c/a ratio).
- 2 atoms per unit cell at fractional positions `(0,0,0)` and
`(1/3, 2/3, 1/2)` → converted with `a1,a2,a3` and added to
`globalOffset + i·a1 + j·a2 + k·a3`. These are the **spheres**.
- 2 octahedral void positions per cell at `(2/3, 1/3, 1/4)` and
`(2/3, 1/3, 3/4)` (converted the same way) → the **voids**.
- grid extents: `nx = ceil(Xsize/(s·L)) + 2` etc. (2-cell padding).

**CVT3D** (Phase 2, see §6.6): seeds = HCP sphere points (same call as above);
Lloyd relaxation (Voronoi3d) with a Halton sample set inside the PTV,
then a min-distance filter (`2.10·r` between kept sphere generators) and a
separate relaxation pass for the void sample set with filter `1.01·r`.

**Mayo MC** (NOT ported — reference only): no lattice at all — constrained Monte-Carlo
sphere placement (Deufel et al. 2024); no voids; OAR avoidance; centralization
parameter μ (slider shows 1−μ, default 0.8); optional gradient walk; optional
seed. Defaults (paper Table 1): r=7.5, dGTV=5, dOAR=10, dCenter=30,
zSep=20, dCoAxial=80 (mm).

### 3.4 Validation (port as our validators)

- `radius > 0`; `radius ≤ spacing/2` (hard error, `CanCreateLattice`).
- `spacing ≥ 1.1 · (2·radius)` → warning only in C# (we: warning in the job
summary / allow but log).
- VThresh ∈ [0, 100].
- A pattern must be selected (exactly one).
- For Mayo: `MayoConstraints.Validate()` (dCenter ≥ 2r, dCoAxial > dCenter, …) *(not ported)*.

### 3.5 Output structure naming (C#)

Main: `LatticeHex` / `LatticeRect` / `LatticeAltCubic` / `CVT3D` / `LatticeMayo`
(recreated/overwritten on each run). Voids: `Voids`, `coreVoid`. Per-sphere
(optional): `Sphere_0..N`. In RBS the main name comes from the rule's
`name` field; voids/core become aux outputs `{name}_Voids`,
`{name}_CoreVoid` (see §6.4).

### 3.6 Performance observations (informs our implementation)

- C# rasterizes each sphere as up to ~60 per-slice 500-point contours and
issues one ESAPI `AddContourOnImagePlane` call per slice per structure —
slow, but it runs inside Eclipse. Our numpy rasterization (one boolean cube
per center, or a batched distance field) will be orders of magnitude faster
for the same lattice size.
- `CalculateVolumeCentroid` samples the source volume on a 2 mm grid and
tests every sample point with `IsPointInsideSegment` — O(hundreds of
thousands of ESAPI calls). We replace this with
`scipy.ndimage.center_of_mass` on the source mask (exact, fast).
- The whole C# run is interactive (progress bars, MessageBox confirmations).
In RBS the rule runs headless inside a Celery step (soft limit 600 s):
no dialogs; a "sphere volume ratio" info line goes to logs/step summary.

---

## 4. Lattice Rods (C# tab: *RapidRods*) — full algorithm analysis

All code in `GridDialogViewModel.cs`. UI: a 2D canvas preview of the
transverse plane at slice `ZShown` showing the PTV polygon and a draggable /
selectable grid of circles.

### 4.1 Inputs


| Option            | C# field                 | Default                   | Notes                                                                |
| ----------------- | ------------------------ | ------------------------- | -------------------------------------------------------------------- |
| Target            | `TargetSelected` (index) | plan target if resolvable | structures with `DicomType == "PTV"` only                            |
| Radius            | `Radius`                 | 10                        | rod radius (mm)                                                      |
| Spacing X / Y     | `SpacingX`, `SpacingY`   | 30 / 30                   | grid pitch in the transverse plane (mm)                              |
| Offset X / Y      | `OffsetX`, `OffsetY`     | 0 / 0                     | translates the whole grid                                            |
| Tilt X / Y        | `TiltX`, `TiltY`         | 0                         | rod axis tilt in degrees, about Y (for TiltX) and X (for TiltY)      |
| Z range           | `ZStart`, `ZEnd`         | auto                      | auto = first/last slice where the PTV has contours (`ScanTarget`)    |
| Per-rod selection | `Circle.Selected`        | all selected              | user can delete individual grid rods in the preview (UI convenience) |
| Grid center       | `centerX`, `centerY`     | **first beam isocenter**  | `sc.PlanSetup.Beams.First().IsocenterPosition`                       |


### 4.2 Grid construction (`Create2Dgrid`)

With the PTV bounding box (bbXs..bbXe, bbYs..bbYe in image plane coords):

```
startX = floor(−(centerX + OffsetX − bbXs + radius)/SpacingX) − 2
endX   = 1 + floor((bbXe + radius − centerX − OffsetX)/SpacingX) + 2
startY/endY analogously
rod(i, j) center at z-plane:
    cx = centerX + OffsetX + i·SpacingX
    cy = centerY + OffsetY + j·SpacingY
```

i.e. the grid is a lattice in integer multiples of the spacing centered on the
(plan) isocenter, extended to cover the PTV bbox + one radius + 2-cell pad.

### 4.3 Rasterization (`CreateGridStructure`)

```
zCenter = (zEnd + zStart)/2 · zRes + zOrigin          # mid-plane of the PTV z-range
for z in zStart..zEnd:
    zCoord = z·zRes + zOrigin
    tiltXOffset = (zCoord − zCenter)·tan(TiltX°)
    tiltYOffset = (zCoord − zCenter)·tan(TiltY°)
    for each selected rod:
        draw 32-point circle of radius R at
        (cx + tiltXOffset, cy + tiltYOffset, zCoord)
grid = grid ∩ target
```

So: each rod is a straight cylinder whose axis passes through the rod center
in the mid-plane and is tilted in X and/or Y as z moves away from the
mid-plane. All rods share the same tilt. The final `And(target)` crops rods to
the PTV (rods are not required to be fully inside — partial rods are kept).

### 4.4 Outputs

- `CreateGrid()` → structure `Grid` (rods ∩ PTV).
- `CreateGridAndInverse()` → `Grid` plus `GridInv = PTV − Grid`
(the "valley" structure between rods).
- (An older `CRTest` method for single-sphere placement is commented out and
not part of the feature.)

### 4.5 Behaviors / gaps relevant to the port

- The **grid center is the first beam's isocenter** — beam data is not
available in RBS (RTStruct + CT only). Design decision: default the grid
center to the **in-plane centroid of the source PTV**, with explicit
`center_x/center_y` override params (see §6.2, §6.5).
- Tilt is defined about the *mid-plane of the z-range* (not about each rod's
own entry point) — port that exactly.
- The UI lets the user delete individual rods; there is no "rod mask"
parameter in the data model. In RBS we start without per-rod deletion
(grid is full); a future extension could add a free-form exclusion.
- "Rods length, diameter, spacing … under development" per the README: the
implemented feature is exactly what §4.1–4.4 describe (diameter = 2·Radius;
length = z-range of PTV). Nothing hidden elsewhere in the repo.
- `ScanTarget` takes the *first contour per slice* for bbox/z-range
(multiple contours per slice not specially handled) — we use the full mask.

---

## 5. RBS architecture — how a rule flows (all touchpoints)

Understanding this is required before the design. A rule is a
`PipelineRule` row plus, for most types, a **1:1 config model**. It is
executed by `SegmentationEngine` which calls the shared `execute_operation`
dispatcher. The operation catalog is the single source of truth for op
ids/roles/params and is rendered by both the RBS pipeline builder (JS) and the
legacy auto-segmentation pipeline builder.

### 5.1 The execution path (job / Celery)

```
PipelineRule (rule_type, name, output_action, color, roi_type)
   └─ <RuleType>Config  (1:1, holds `source` + params)
SegmentationEngine.run_rule(rule)                 # rule_based_segmentation/utils/engine.py
   ├─ _validate_rule_inputs → _collect_required_structures(rule)   # must resolve `source`
   ├─ _evaluate_rule(rule) → sitk mask           # dispatch on rule_type
   │     └─ execute_operation(op_id, roles, params, image)  # dicom_handler/.../execution.py
   │           └─ _h_<op>(roles, params, image)  # calls .operations / .advanced_operations
   └─ _add_rule_output_to_rtstruct(rule, mask)   # writes ROI (or holds INTERMEDIATE)
```

The job runs rule-by-rule as a Celery chain
(`prepare_job → run_rule_step(1..N) → finalize_job`); each step reloads state
from the job work dir and commits one rule's output to `working.dcm`
(INTERMEDIATE masks go to `<workdir>/intermediate/`). `finalize_job` builds the
output RTStruct and registers per-ROI approval (created/replaced = UNAPPROVED).

### 5.2 The inline path (task2 / templates)

`InlineSegmentationRunner.run_rules(rules)` reuses `SegmentationEngine.run_rule`
against an in-memory RTStruct (no work dir, no DB writes). So any rule type we
add automatically works in *both* paths — we do **not** need to touch
`dicom_handler`'s task2 code. (Optionally, the legacy `roi_generation_logic`
JSON could later synthesize these ops via `legacy_synthesis`, but that is out
of scope.)

### 5.3 Every touchpoint a new rule type must be wired into

Numbered for the change list in §7:

1. **`models.py`** — add the `rule_type` choice; add the `<RuleType>Config`
 model; dispatch in `PipelineRule.clean()` to a validator.
2. **Migration** — new migration (add choices + new config table).
3. **`utils/validators.py`** — `validate_<ruletype>_rule`.
4. **`utils/engine.py`** —
   - `_collect_required_structures` (must report `source`, else the input
    validation can't catch a missing ROI),
   - `_evaluate_rule` (call `execute_operation`),
   - `_resolve_source_name` (for color/type inheritance when unset).
5. **`utils/pipeline_persistence.py`** — `_save_<ruletype>_config`,
 `rule_to_json`, `_required_input_error`, `_collect_required_structure_names`.
6. **`views.py`** — `_describe_rule_source` (source-accessor map) and
 `_duplicate_rule` (clone the config on pipeline duplicate).
7. **`operation_catalog.py`** — `OperationSpec` entry (id, roles, params,
 category, icon/color).
8. **`execution.py`** — `_h_<op>` handler + register in `_HANDLERS`.
9. **`operations.py` / new module** — the actual geometry primitives.
10. **`static/js/rule_based_pipeline_builder.js`** — `RULE_TYPES` fallback,
 `_defaultConfig`, `_render<Rule>Editor`, `_collectConfigFromEditor`,
 `_summarizeRule`, `_collectRequiredStructureNames`.
11. **`tests/helpers.py`** — `_create_<ruletype>_config` for test factories.
12. **Tests** — engine-level + primitive-level + persistence round-trip.

> Note the **two parallel "type" registries**: the Django `rule_type`
> (RBS rule model) and the catalog op `id` (execution layer). A single RBS
> rule type may map to one op, or (for our aux outputs) to a small family of
> ops. We keep them distinct but aligned by naming.

---

## 6. Integration design

### 6.1 Two new rule types

Added to `PipelineRule.RULE_TYPE_CHOICES`:

```
("LATTICE_SPHERE", "Lattice Sphere (SFRT)"),
("LATTICE_RODS",   "Lattice Rods (SFRT)"),
```

(Both fit `max_length=20`.) Each has a single required source ROI — matching
the "source structure is a single ROI in the pipeline" requirement.

### 6.2 Parameter mapping (C# → RBS)

`LatticeSphereRuleConfig` (1:1, `limit_choices_to={"rule_type": "LATTICE_SPHERE"}`):


| RBS field                  | C# source                             | Type / default                                                                                                                                                                                                 | Notes                                                                |
| -------------------------- | ------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------- |
| `source`                   | `TargetSelected`                      | CharField(256)                                                                                                                                                                                                 | the PTV                                                              |
| `pattern`                  | IsHex/IsRect/IsRectAlt/IsCVT3D       | Choice: HCP, SCP, AC, CVT3D (Phase 2)                                                                                                                                                                              | default HCP                                                          |
| `radius_mm`                | `Radius`                              | Float                                                                                                                                                                                                          | &gt; 0, ≤ spacing/2                                                  |
| `spacing_mm`               | `SpacingSelected`                     | Float                                                                                                                                                                                                          | &gt; 0 (free value; C# restricted to z-res multiples)                |
| `x_shift_mm`, `y_shift_mm` | `XShift`, `YShift`                    | Float, 0                                                                                                                                                                                                       | transverse shift                                                     |
| `lateral_spacing_factor`   | `LateralScalingFactor`                | Float, 1.0                                                                                                                                                                                                     | X/Y only                                                             |
| `full_sphere_pct`          | `VThresh`                             | Float 0–100, 100                                                                                                                                                                                               | "allow partial spheres (pct)" — 100 = full only (keeps C# semantics) |
| `create_voids`             | `CreateNullsVoids`                    | Bool, **True** | aux voids/core outputs (single structure)                                  |
| `optimize_high_spheres`    | *(new, §6.11)*                        | Bool, **True** | run the perfect-colouring High/Low split + lattice-offset search (off → C#-style fixed lattice, no `_High`/`_Low`) |
| `optimize_seed`            | *(new, §6.11)*                        | Int, 0 | RNG seed for the offset search (reproducibility)                                |
| `optimize_coarse`          | *(new, §6.11)*                        | Int, 30 | random offsets over one full High/Low period (2 lattice cells)                   |
| `optimize_fine`            | *(new, §6.11)*                        | Int, 15 | Gaussian refinement steps (σ = 0.25·radius) around the best offset               |
| `optimize_time_fast_s`   | *(new, §6.11)*                        | Float, 1.0 | **accepted, ignored** — the colouring is closed-form, no per-trial solve          |
| `optimize_time_final_s`  | *(new, §6.11)*                        | Float, 30.0 | **accepted, ignored** — no time-limited solve any more                            |
| `full_shell_only`          | *(new, §6.11)*                        | Bool, **True** | **accepted, ignored** — the perfect-colouring *is* the independent-set certificate |


`LatticeRodsRuleConfig` (1:1, `limit_choices_to={"rule_type": "LATTICE_RODS"}`):


| RBS field                      | C# source              | Type / default     | Notes                                                                   |
| ------------------------------ | ---------------------- | ------------------ | ----------------------------------------------------------------------- |
| `source`                       | target                 | CharField(256)     | the PTV                                                                 |
| `radius_mm`                    | `Radius`               | Float, 10.0        | rod radius                                                              |
| `spacing_x_mm`, `spacing_y_mm` | `SpacingX/Y`           | Float, 30.0        | transverse pitch                                                        |
| `offset_x_mm`, `offset_y_mm`   | `OffsetX/Y`            | Float, 0           | grid translation                                                        |
| `tilt_x_deg`, `tilt_y_deg`     | `TiltX/Y`              | Float, 0           | shared rod-axis tilt                                                    |
| `center_x_mm`, `center_y_mm`   | *(isocenter)*          | Float, null → auto | **auto = in-plane centroid of `source`** (see §6.5)                     |
| `z_start`, `z_end`             | `ZStart/ZEnd`          | Int, null → auto   | auto = first/last slice where `source` has voxels (image slice indices) |
| `create_inverse`               | `CreateGridAndInverse` | Bool, False        | aux ROI `source − rods`                                                 |


### 6.3 Catalog ops

New entries in `operation_catalog.py` (new category `sfert`, or reuse
`composite`; icon/color per house style). All ops are **coordinates-first**
(§6.11): candidate centers are computed and (for spheres) optimized *before*
any rasterization.

- `lattice_sphere` — role `source`; params as §6.2 (incl. the §6.11 optimizer
  block) → runs the full pipeline (colouring → fit → offset search → paint once)
  and returns the **all-spheres** mask (union, cropped to source). The op
  *also* stashes the `labels` array (0/1/2) on the (dict) return via an
  internal key the RBS engine reads — the shared public contract (one
  `sitk.Image`) is preserved for external consumers.
- `lattice_high` — role `source`; same params → returns the **high** mask
  (`labels == 2`).
- `lattice_low` — role `source`; same params → returns the **low** mask
  (`labels == 1`).
  (High/Low reuse the parent op's labels via the module-level cache keyed by
  a hash of (mask, params) so the expensive optimizer is never re-run per aux
  op. If `optimize_high_spheres=False` these return empty.)
- `lattice_voids` — role `source`; same params → returns the **voids** mask
  (union of valley spheres, cropped to source). Same context/EDT, different
  point set + radius, so recomputation is cheap (positions are O(cells)).
- `lattice_core_voids` — role `source`; same → the **core** mask (only
  meaningful when `voidRadius > radius`, i.e. `spacing > 6·radius`; else empty).
- `lattice_rods` — role `source`; params as §6.2 → returns the **rods** mask
  (union, cropped to source). Rods are parametric (no colouring/offset search).
- *(inverse needs no new op: `execute_operation("subtract", {"primary": source, "others": [rods]}, {})`).*

`requires_image=True` for all (they need the reference CT for geometry /
world-coordinate placement).

### 6.4 Aux outputs (high/low / voids / core / inverse) — design decision

RBS's rule model is *one rule → one primary output ROI* (its `name`). The C#
tool (and the reference optimizer script) write several structures per run.
We keep the one-primary contract and support **aux outputs**:

- **Naming (user-selectable, like every other RBS operation):** the rule's
`name` is entered in the builder UI exactly like any other op's output name.
All aux ROIs are labelled from that chosen name: e.g. the user types
`Lattice` → the run produces `Lattice` (all spheres), `Lattice_High`,
`Lattice_Low`, `Lattice_Voids` (voids are ON by default and carry the same
name prefix), `Lattice_CoreVoid` (when applicable). The builder previews
these derived names live as the user types (read-only hint under the name
field).

- The engine's `run_rule` returns the primary ROI name (as today). For
`LATTICE_SPHERE`/`LATTICE_RODS`, if the config requests aux outputs, the
engine additionally evaluates the aux op(s) and writes each aux mask as a
new ROI named `{rule.name}_{Suffix}` (`_High`, `_Low` (optimizer), `_Voids`,
`_CoreVoid`, `_Inverse`),
deduplicated the same way as the primary (54-char limit, `_N` suffix).
- Aux ROIs inherit the rule's `output_color` / `output_roi_type` (or fall back
to the source's, exactly like the primary).
- **Bookkeeping for approval**: `RuleStep` gains a JSON field
`extra_output_roi_names` (default `[]`). `job_service.execute_rule_step`
stores the aux names returned by the engine; `finalize_job` unions them into
`created_rois` so they are registered UNAPPROVED (not inherited from the
input file) — matching the "new ROI must be re-reviewed" policy.
- The inline runner (task2) folds aux ROIs straight into the caller's
in-memory RTStruct and lists them in its `created` summary.
- If an aux name would collide with an *existing* ROI, the same dedup suffix
rule applies (aux names are treated as CREATE_NEW).

This keeps every existing consumer of `execute_operation` (single-image
return contract) untouched — the multi-ROI behavior lives in the engine, not
the shared dispatcher.

### 6.5 Coordinate-system & centering decisions (key deviations from C#)

The C# code works in ESAPI patient space where `image.Origin.z` and per-slice
`z·zRes + origin.z` are assumed. In RBS we work with a SimpleITK mask that
carries `origin / spacing / direction`. We adopt:

- **World coordinates** for all placement math, obtained via the mask's own
geometry (`TransformIndexToPhysicalPoint` / its inverse). This handles
oblique acquisitions correctly, which the C# `sliceSign` hack only
half-handles.
- **Grid/lattice centering**: C# (RapidRods) centers on the *first beam
isocenter*. RBS has no beam data. We therefore default the center to the
**in-plane (x,y) centroid of the source PTV** (computed from the mask via
`scipy.ndimage.center_of_mass` projected to the transverse plane), with
explicit `center_x/center_y` overrides for users who know the isocenter.
This is the single biggest semantic difference; flag it in the rule's help
text and in any user-facing docs.
- **LATTICE_SPHERE with the optimizer ON (§6.11)** the centering question is
*optimized away*: the C# centroid alignment is baked into the candidate-grid
origin, and the shift search then explores every position within one lattice
unit cell, so the fixed "center on X" choice only sets the search's starting
point (and still applies when the optimizer is OFF — C# behaviour).
- **Slice "z"**: use the image's slice-normal axis (array axis 2 in the
numpy view) and its physical extent. The lattice `z0` snap (to the nearest
slice) becomes: round the PTV's min-z (world) to the nearest slice plane and
use it as the first lattice row.

### 6.6 New primitive module: `structure_generation/sfert.py`

New file `dicom_handler/utils/structure_generation/sfert.py` (kept separate
from `operations.py` which is boolean/margin-focused). Public functions
(**no eroded masks — one EDT context**, §6.11):

```
# shared context (built ONCE per rule run, cached in a module-level dict
# keyed by (id(mask), shape) so aux ops reuse it)
def make_context(image, source_mask) -> Ctx
    # Ctx: edt (distance_transform_edt of pad(source,1), sampling=|spacing|,
    #      cropped back), bbox in mm (negative-spacing robust), per-slice z
    #      positions from the DICOM series, origin, |spacing|, label array

def world_to_index(ctx, wx, wy, wz) -> (iz, iy, ix)
def in_bounds(ctx, iz, iy, ix) -> bool

# sphere lattice (coordinates-first)
def pattern_candidates(ctx, pattern, spacing_mm, lateral_spacing_factor,
                       x_shift_mm, y_shift_mm)
    # -> (sphere_centers, void_centers, sphere_indices)
    # 1. raw candidate lattice per pattern (§3.3; HCP at pitch = spacing_mm)
    # 2. sphere_indices = (i,j,k) [SCP/AC] or (i,j,k,basis) [HCP] per site —
    #    the lattice coordinates the perfect-colouring acts on (NOT the fit test;
    #    the fit test is applied to centers after the offset search)
def high_color_mask(pattern, sphere_indices) -> bool array
    # closed-form maximum independent set of the pattern's NN graph:
    #   SCP: (i+j+k) % 2 == 0          -> 50% High
    #   HCP: (i+j+3*basis) % 4 == 0    -> 25% High
    #   AC/FCC: (j+2k) % 4 == 0        -> 25% High
    # O(n), deterministic; no solver, no time limit.
def paint_labels(ctx, centers, labels, radius) -> np.uint8 array (0/1/2)
    # ball stencil precomputed in physical space; low (1) then high (2)

def lattice_void_radius(spacing_mm, radius_mm) -> float   # (spacing-2r)/4
def void_placement(ctx, placement, full_sphere_pct) -> void centers
    # fit-tested on the SAME edt (>= void_radius); kept inside the sphere
    # centers' bbox (C# guard)
def rasterize_rods(image, source_mask, radius_mm, spacing_x, spacing_y,
                   offset_x, offset_y, tilt_x_deg, tilt_y_deg,
                   z_start, z_end, center_xy) -> sitk.Image
    # per rod: cylinder = voxels within radius of the tilted axis through
    # (cx,cy,z_center), direction (tan(tx),tan(ty),1); single pass; AND source
```

Each handler in `execution.py` composes these:

- `_h_lattice_sphere` → `make_context` + `pattern_candidates` + `paint_labels`
  → sitk of `(labels>0)`, AND source. (Labels exposed to aux ops via cache.)
- `_h_lattice_high` / `_h_lattice_low` → reuse cached labels; return
  `labels==2` / `labels==1` (empty when optimizer OFF).
- `_h_lattice_voids` → `void_placement` + `paint_labels` at `void_radius`.
- `_h_lattice_core_voids` → same at `void_radius/2` (only when spacing>6r).
- `_h_lattice_rods` → `rasterize_rods` + crop.
All take the reference `image` (for world geometry) and the `source` role mask.

### 6.7 Rasterization approach (vectorized, fast)

Instead of C#'s per-slice 500-pt contours, we rasterize in one numpy pass —
and **only once**, after the optimizer has fixed the centers (§6.11):

- Precompute the **ball stencil** in physical space: every integer offset
  `(i,j,k)` with `(i·dz)²+(j·dy)²+(k·dx)² < r²` (reference `paint`). Painting
  = scatter the stencil at each center's index (low values first, high last).
- Equivalent for rods: for each rod, evaluate distance-from-tilted-line over
  the same cube swept across the z-range.
- Fit/void tests use the **EDT context** (exact continuous distance), not
  eroded masks — the 1.01/1.35 erosion fudge factors of C# are gone.
- Final `AND source` enforces cropping (the C# `.And(target)` step).
- Result is a single union mask (the "single structure only" mode). We do not
generate per-sphere `Sphere_N` ROIs (see §6.4 / §6.9).
- Complexity: O(num_centers · (2r/voxel)³) for painting — with ~hundreds of
  spheres this is well under a second; the offset search (O(n) per trial,
  no solver) is the other cost and is also sub-second for a typical PTV.

### 6.8 Pattern porting specifics

- **SCP / AC / HCP**: pure numpy mesh/loop over the integer cell indices using
the formulas in §3.3. HCP uses the exact `a1,a2,a3` and fractional atom/void
positions from `BuildHexGrid`. Lateral scaling multiplies the *lateral
coordinates* (x,y), not z — port precisely (C# applies `·L` to x,y and leaves
z, and for HCP scales inside `a1,a2`).
- **CVT3D (Phase 2)**: port `Voronoi3d`'s Lloyd relaxation. Replace
`MeshGeometry3D` inside-tests with index lookups into the source mask;
replace the Halton/HexGrid engines with a Halton sequence generator (small
numpy impl) and, for the void pass, seed from the hex/sphere points as C#
does. Apply the min-distance filters (`2.10·r` spheres, `1.01·r` voids) via a
pairwise distance check (vectorized, or scipy `cKDTree`).
- **Mayo MC**: **not implemented** (user decision). If requested later: port
the `MayoLattice` services (feasible region, per-slice COM via HDBSCAN,
Metropolis MC with centralization + gradient walk), add the `oar_rois` input,
gate on the optional `hdbscan` package, and mark it *experimental* in the UI.

### 6.9 Explicitly deferred (out of scope for the first integration)

- **Mayo MC** (user decision: out of scope for this integration; see §6.8).
- **Per-sphere ROIs** (`Sphere_0..N` / `createSingle=false`): the C# tool can
emit one ROI per sphere. RBS rules emit one primary ROI; a future extension
could add a "per-sphere export" option (N aux ROIs) — rejected for now to
keep RTStruct size and plan-structure count sane (Eclipse limits).
- **CSV export of positions/specs** (user: not important at this stage):
cheap to add later as a job artifact (write to the job work dir /
`result_summary`); the positions are already computed in-memory.
- **Per-rod selection/deletion in a preview canvas** (Lattice Rods UI): RBS has
no interactive preview; the grid is parametric (center/offset/spacing/tilt).
- **`WashU` template preset** (C# hard-codes radius 7.5 / spacing 30 and
disables pattern/shift/threshold): expose as *default parameter values* in
the builder instead of a hidden preset.
- **Optimization/Evaluation/SCART tabs**: unrelated to this task.

### 6.10 Validation & error behavior (mirrors C# + RBS conventions)

- `radius_mm ≤ 0` or `spacing_mm ≤ 0` → `ValidationError` at authoring time
(`PipelineRule.clean` → validator) and a clear `RuleEvaluationError` at run
time.
- `radius_mm > spacing_mm / 2` → error (spheres would overlap); same rule as
C# `CanCreateLattice`.
- `spacing_mm < 1.1 · (2·radius)` → allowed but logged as a warning (C# shows
a confirm dialog; we log + note in the step summary).
- `full_sphere_pct` outside [0,100] → error.
- Empty source → `RuleEvaluationError` (same as other source-based rules via
`_ensure_mask_not_empty`).
- `spacing > 6·radius` (voidRadius > radius) → core-void aux ROI is produced;
otherwise only the main voids ROI.
- Lattice Rods: `radius_mm ≤ 0` → error; `spacing ≤ 0` → error; `z_start ≥ z_end` (if explicit) → error.
- Optimizer (§6.11): `optimize_coarse/fine` ≥ 0 (int); `optimize_time_fast_s` / `optimize_time_final_s` > 0 (float, **accepted but ignored**); `optimize_seed` ≥ 0; `full_shell_only` is a flag (**accepted but ignored** — the colouring is the certificate). When `optimize_high_spheres=False`, the remaining optimizer fields are ignored (but still range-checked if set).
- Feasibility: the fit radius (≈ radius) must be ≥ worst voxel size on the source — reuse the existing `_check_sdf_margin_feasible` guard so a sub-voxel fit fails loudly instead of silently misplacing centers. (Now enforced on the EDT context, §6.11 — no eroded masks involved.)
- Optimizer infeasibility at run time: if **no** center fits at any searched shift → `RuleEvaluationError` ("No sphere fits inside the ROI. Reduce radius or spacing.") — mirrors the reference script's `RuntimeError`.

### 6.11 Optimal sphere placement — coordinates first, rasterize once (REQUIRED EXTENSION)

The C# tool only decides *where the lattice is*; it never asks *which subset
of spheres gives the most high-dose peaks without two adjacent (nearest-
neighbour) spheres both being high*. The required extension: **every pattern
maps out sphere-centroid coordinates first**, the High/Low split is applied
as a **closed-form perfect-colouring** of the lattice's nearest-neighbour
graph (one colour class is a provably-maximum independent set — 50 % High for
simple cubic, 25 % for HCP/FCC), a lattice-offset search then chooses where
those High peaks land, and only afterwards are masks rasterized — once. The
High/Low assignment is *not* a time-limited MILP: the perfect-colouring is
exact, deterministic, O(n), and its certificate ("no two lattice-neighbours
share a colour") holds at **every** spacing, touching or not.

Design principles:
1. **Coordinates are the unit of optimization.** Pattern builders
   (SCP/AC/HCP, later CVT3D) output *center coordinates* (mm) + role tag
   (sphere/void) only. No rasterization happens until placement is final.
   The optimizer is therefore pattern-agnostic: it consumes any candidate set.
2. **One EDT, no erosion.** Context built once per rule run (the
   `make_context` step):
   - `edt = distance_transform_edt(pad(source_mask, 1), sampling=|spacing|)`,
     cropped back to the mask shape — the 1-voxel pad makes the *image
     boundary count as outside*, so edge spheres can't falsely "fit".
   - ROI bbox in mm (robust to negative spacing, as in the reference).
   - Geometry from the reference **sitk image**: origin (`GetOrigin`),
     spacing (`GetSpacing`), and per-slice z positions derived from the
     geometry (origin + direction·spacing·i along axis 2). For standard axial
     stacks this is exactly the reference script's `ImagePositionPatient`
     list (its median-Δz is the sitk spacing); for oblique stacks the
     direction cosines make it correct where the DICOM-only approach isn't.
     (The reference script reads the DICOM series via `rt_utils`; we only
     ever have the sitk reference image in `execute_operation`, so we derive
     the same quantities from it.)
3. **Fit test (replaces C# erosion + `IsPointInsideSegment`):** a candidate
   center at voxel index `v` accommodates a full sphere iff
   `edt[v] ≥ r`; for partial-sphere tolerance `full_sphere_pct = p`,
   `edt[v] ≥ r·p/100` (same heuristic intent as C#'s VThresh; the 1.01/1.35
   fudge factors disappear because the test is exact).

#### 6.11.1 Pipeline per `LATTICE_SPHERE` run (optimizer ON, default)
```
ctx   = make_context(source_mask, geo)                 # once
spheres, voids, sidx = pattern_candidates(ctx, pattern, s, L, x_shift, y_shift)
        # sidx = lattice indices (i,j,k[,basis]) per site
is_high = high_color_mask(pattern, sidx)               # §6.11.2 (closed form)
align   = com_world - mean(spheres)                    # C# centroid alignment
base_s  = spheres + align
trial(shift) =
   keep  = fit_test(base_s + shift, ctx.edt, r, full_sphere_pct)   # §6.11
   hk    = is_high & keep
   if not any(hk): return infeasible
   return (sum(min(edt[hk], 4r)), shift)               # interior-depth score
best  = trial(zeros)            # centroid baseline (never worse than offset 0)
      → coarse_random_search(2*cell, n_coarse, trial)
      → local_gaussian_refine(best, n_fine, σ=0.25r)
final = keep_and_depth(best.shift); centers = base_s[keep] + best.shift
paint  = rasterize once (§6.11.3)
```
Deterministic when `optimize_seed` is set (seeded `np.random.default_rng`).
The offset search **maximises the summed interior depth** (distance to the
organ boundary) of the kept High peaks, capped at `4·radius` per peak so a few
extremely-deep peaks can't dominate; it is seeded with the centroid (offset 0)
so it never returns a result worse than plain centroid alignment. Each trial is
O(n) — no solver, so a large PTV still finishes in a fraction of a second.

#### 6.11.2 High-sphere assignment (perfect-colouring = maximum independent set)
The High/Low split is **not** a time-limited MILP. It is a *closed-form
perfect-colouring* of the pattern's **nearest-neighbour** graph, where each
colour class is a *maximum independent set* — i.e. the largest set with no two
spheres lattice-adjacent (the clinical "no two adjacent both High" rule).
Adjacency is the **lattice nearest-neighbour distance** `d_nn` (SCP: `s`,
HCP: `s`, FCC: `√2·s`), *not* physical contact `2r` — so the rule holds at
**every** spacing, touching or not. The assignment depends only on the lattice
indices (i,j,k[,basis]), is O(n), deterministic, and has a hard certificate:

| Pattern | Neighbour graph | Colour rule | Colours | Max High |
| ------- | --------------- | ----------- | ------- | -------- |
| Simple cubic (SCP) | 6-neighbour (bipartite) | `(i+j+k) % 2 == 0` | 2 | **50 %** |
| HCP | 12-neighbour | `(i+j+3·basis) % 4 == 0` | 4 | **25 %** |
| FCC ("AC") | 12-neighbour | `(j+2k) % 4 == 0` | 4 | **25 %** |

(Verified empirically with `cKDTree`: **0** lattice-adjacent pairs share a
colour, and each colour class is exactly the stated fraction of interior
sites. HCP's ceiling of 25 % was confirmed by greedy + local search — no
independent set beats it. The 25 % is *lower* than SCP's 50 % because an HCP
High sphere blocks all 12 of its neighbours, whereas a cubic High sphere
blocks only 6.)

- **Why not a MILP?** The LP relaxation of the independent-set problem is very
  loose (all-½ is feasible, upper bound ≈ n/2), so within a time limit HiGHS
  returns an essentially arbitrary feasible set — measured 0.1–13 % High
  depending on the matrix format, versus the true 25/50 % maximum. The
  perfect-colouring is exact and needs no solver at all.
- **`full_shell_only` / `optimize_time_*`** are accepted for backward
  compatibility but **ignored** by the colouring (the colour class *is* the
certificate; edge spheres are still colourable).

#### 6.11.3 Rasterize once (`paint`)
Precompute the ball stencil **once** in *physical* space (the reference's
`paint`): all integer offsets `(i,j,k)` with
`(i·dz)² + (j·dy)² + (k·dx)² < r²` (dz/dy/dx from `abs(spacing)`). Then paint a
single `labels` volume (uint8, 0/1/2) by adding the stencil at each fitted
center, low (1) painted first, high (2) last (stable argsort by value — a
later paint overwrites, and high spheres win any pixel overlap; with the
colouring a High and a Low sphere can sit closer than 2r at non-touching
spacing, so the paint order still matters). Derive:
- `{name}`        = `(labels == 1) | (labels == 2)`  — all spheres (single structure, always)
- `{name}_High`   = `labels == 2`  (the reference's `PTV_high`)
- `{name}_Low`    = `labels == 1`  (the reference's `PTV_low`)
All are then cropped to the source mask (`& source`) as a guard (centers are
already inside; the stencil may touch the boundary).
**Voids (default ON):** fit-tested against the *same* EDT —
`edt[v] ≥ void_radius` (full void sphere; C#'s `2.7r` retract was a coarser
proxy and is dropped). As in the C# tool, a void is kept iff its sphere fits
inside the source — independent of which neighboring spheres were accepted.
Rasterized with the same stencil at `void_radius` → `{name}_Voids` (single
structure); when `spacing > 6r` also `{name}_CoreVoid` at `void_radius/2`.
**Lattice Rods** also follows coordinates-first (centers/axes computed
parametrically before any rasterization), but the coloring/offset machinery
does
*not* apply to rods (no high/low concept); rods keep their straight/tilted
parametric grid.

#### 6.11.4 New parameters (LATTICE_SPHERE config + `lattice_sphere` op)
| Param                | Type/Default        | Meaning                                                        |
| -------------------- | ------------------- | -------------------------------------------------------------- |
| `optimize_high_spheres` | Bool, **True**   | run the perfect-colouring High/Low split + offset search (False = C#-style fixed lattice, no `_High`/`_Low` aux) |
| `optimize_seed`        | Int, null (→ 0)    | RNG seed for the offset search (reproducibility)                |
| `optimize_coarse`      | Int, 30            | random offsets over one full High/Low period (2 lattice cells) (coarse stage)        |
| `optimize_fine`        | Int, 15            | Gaussian refinement steps (σ = 0.25·r) around the best offset    |
| `optimize_time_fast_s` | Float, 1.0         | **accepted, ignored** — the colouring is closed-form, no per-trial solve |
| `optimize_time_final_s`| Float, 30.0        | **accepted, ignored** — no time-limited solve any more         |
| `full_shell_only`      | Bool, True         | **accepted, ignored** — the colour class *is* the independent-set certificate (see §6.11.2)  |
Each search trial is O(n) (no solver), so worst-case wall time ≈
`coarse + fine` O(n) evaluations ≈ a fraction of a second for a typical PTV —
far inside the 600 s per-step soft limit (§8.3 risk). All seven are exposed in
the UI as an "Optimizer" fieldset (collapsible, defaults shown).
Outputs when optimizer ON: `{name}`, `{name}_High`, `{name}_Low` (+ voids).
When OFF: `{name}` only (+ voids) — no High/Low distinction.

### 6.12 Packing ratio — shown live in the UI (REQUIRED)

The user must see, before running, what fraction of the PTV the selected
algorithm will fill. Two numbers:

**(a) Theoretical packing ratio** — pure geometry of pattern + radius +
sampling + lateral factor `L` (no mask needed, computed client-side in the
builder, updated live on any field change):

| Pattern | Atoms/cell | Cell volume | f(r, s, L) = atoms·(4/3)πr³ / cell |
| ------- | --------- | ----------- | ----------------------------------- |
| HCP     | 2         | √2 · L² · s³ | (8/3√2)·π(r/s)³/L² ≈ 5.924·(r/s)³/L² |
| SCP     | 1         | L² · s³      | (4/3)·π(r/s)³/L²                     |
| AC (BCC)| 2         | L² · s³      | (8/3)·π(r/s)³/L²                     |
| CVT3D   | n/a       | n/a          | shown after run as realized ratio (b) |

Check: HCP at s = 2r, L = 1 → 74.05 % (the close-packing limit ✓).
UI display: `Packing ratio ≈ 32 %` next to the pattern/radius/spacing fields,
e.g. "HCP, r = 7.5 mm, spacing = 30 mm, lateral 1.0 → ≈ 19 %". **Warning**
state when f > 74.05 % (geometrically impossible — the spheres would overlap;
the High/Low colouring still applies, but note the spheres physically overlap
in this regime, §6.11.2) and when
f < 5 % (likely too sparse — info only).

**(b) Realized packing ratio** — measured after rasterization:
`volume(all spheres painted) / volume(source)` (and, optimizer ON, the high
fraction `volume(_High)/volume(source)`). Written to the Celery step summary
and the job `result_summary` (the C# "sphere volume ratio" info line, §3.6,
but as data instead of a MessageBox). Shown in the rule's run-status panel.

---

## 7. Per-file change list

Ordered by dependency. `≈` = lines to change (estimate).

### 7.1 New files


| File                                                          | Content                                                                                                                                                                                                                                                      |
| ------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `dicom_handler/utils/structure_generation/sfert.py` (\~990)   | All geometry + optimizer primitives (§6.6/§6.11): `make_context` (EDT + bbox + slice z list), `pattern_candidates` (SCP/AC/HCP coordinates-first, returns lattice indices), `high_color_mask` (closed-form perfect-colouring = maximum independent set), interior-depth offset search, `paint_labels` (ball-stencil rasterize-once), `void_placement`, `rasterize_rods`. (Mayo MC: not ported.) **No new dependencies** (numpy/scipy only). |
| `rule_based_segmentation/migrations/0017_sfert_rule_types.py` | Add the 2 choices + `LatticeSphereRuleConfig`, `LatticeRodsRuleConfig` tables; add `RuleStep.extra_output_roi_names`.                                                                                                                                          |
| `rule_based_segmentation/tests/test_sfert_operations.py`      | Primitive-level unit tests (boxes/spheres, known lattices, cropping, tilt).                                                                                                                                                                                  |
| `rule_based_segmentation/tests/test_sfert_rules.py`           | Engine-level: rule→mask, aux outputs, validation, persistence round-trip.                                                                                                                                                                                    |


### 7.2 `rule_based_segmentation/models.py`

- `PipelineRule.RULE_TYPE_CHOICES`: add `("LATTICE_SPHERE", …)`,
`("LATTICE_RODS", …)`.
- New `LatticeSphereRuleConfig` (§6.2 fields + `created_at/updated_at`).
- New `LatticeRodsRuleConfig` (§6.2 fields).
- `PipelineRule.clean()`: `elif self.rule_type == "LATTICE_SPHERE": validate_lattice_sphere_rule(self)` / same for LATTICE_RODS.
- `RuleStep.extra_output_roi_names = JSONField(default=list)`.

### 7.3 `rule_based_segmentation/utils/validators.py`

- `validate_lattice_sphere_rule` (source set; radius/spacing/pct; pattern
valid; optimizer block §6.10).
- `validate_lattice_rods_rule` (source set; radius/spacing; z-range if explicit).

### 7.4 `rule_based_segmentation/utils/engine.py`

- `_collect_required_structures`: branch for LATTICE_SPHERE / LATTICE_RODS
(add `config.source`).
- `_evaluate_rule`: branch →
`execute_operation("lattice_sphere", {"source": mask}, params, image=self.image)`
and `execute_operation("lattice_rods", …)`.
- `_resolve_source_name`: add `{"LATTICE_SPHERE": "lattice_sphere_config", "LATTICE_RODS": "lattice_rods_config"}`.
- New: after `run_rule` returns for these types, if the config requests aux
outputs, evaluate the aux ops and write aux ROIs (dedup + color/type
inherit). Record returned aux names on `self` (e.g. `self._last_aux_rois`)
for the job step to persist. Keep the single-image `execute_operation`
contract intact.

### 7.5 `rule_based_segmentation/utils/pipeline_persistence.py`

- `_save_rule`: dispatch to `_save_lattice_sphere_config` /
`_save_lattice_rods_config`.
- `rule_to_json`: serialize both configs (mirror §6.2 fields).
- `_required_input_error` + `_collect_required_structure_names`: add
`source` for the two types.

### 7.6 `rule_based_segmentation/views.py`

- `_describe_rule_source`: add the two config accessors to the map.
- `_duplicate_rule`: clone both new configs on pipeline duplicate.

### 7.7 `dicom_handler/utils/structure_generation/operation_catalog.py`

- 6 `OperationSpec` entries (§6.3: `lattice_sphere`, `lattice_high`,
`lattice_low`, `lattice_voids`, `lattice_core_voids`, `lattice_rods`) with
`structure_roles=[StructureRole("source", …)]`, `requires_image=True`, and the
§6.2 parameter schemas (number/select/bool).

### 7.8 `dicom_handler/utils/structure_generation/execution.py`

- Handlers `_h_lattice_sphere`, `_h_lattice_high`, `_h_lattice_low`,
`_h_lattice_voids`, `_h_lattice_core_voids`, `_h_lattice_rods`; register in
`_HANDLERS`. Each reads `source` + params and calls `sfert.*` (aux sphere ops
reuse the cached labels from `_h_lattice_sphere`).

### 7.9 `dicom_handler/utils/structure_generation/__init__.py`

- Re-export the new `sfert` public functions (optional; keeps module API
discoverable and consistent with `operations`/`advanced_operations`).

### 7.10 `rule_based_segmentation/tasks.py` + `utils/job_service.py`

- `execute_rule_step`: after `engine.run_rule`, persist aux names into
`step.extra_output_roi_names` (from `engine._last_aux_rois`).
- `finalize_job`: union `extra_output_roi_names` into `created_rois` so aux
ROIs are registered UNAPPROVED (approval policy, §6.4).

### 7.11 `static/js/rule_based_pipeline_builder.js`

- `RULE_TYPES` fallback map: add both types, display names **"Lattice
  Sphere"** and **"Lattice Rods"**.
- `_defaultConfig`: §6.2 defaults — `pattern: "HCP"` (**HCP is the default
  packing algorithm**), `create_voids: true` (voids ON by default),
  `optimize_high_spheres: true` (the deprecated `full_shell_only` /
`optimize_time_*` are hidden ignored defaults).
- `_renderRuleEditorContent`: add `_renderLatticeSphereEditor` /
`_renderLatticeRodsEditor` (select + number inputs; the `name` field works
exactly like other ops, with a live hint showing the derived aux names
§6.4; a **live packing-ratio label** per §6.12, recomputed on every
pattern/radius/spacing/lateral change; checkboxes for create_voids /
create_inverse; a collapsible **Optimizer** fieldset with the §6.11.4
params, defaulting to ON).
- `_collectConfigFromEditor`: read the new fields back into `cfg`.
- `_summarizeRule`: short human summary (e.g. "HCP spheres r=7.5 s=30 in PTV").
- `_collectRequiredStructureNames`: add `source`.
- (Backend `rule_type_choices` drives the dropdown; the JS map is only the
fallback, so the new types appear automatically once the model ships.)

### 7.12 `rule_based_segmentation/tests/helpers.py`

- `_create_lattice_sphere_config` / `_create_lattice_rods_config` for the
`create_pipeline_with_rules` factory.

### 7.13 Docs

- `docs/THIRD_PARTY_NOTICES_PYTHON.md`: attribution to MAAS-SFRThelper and to
the CVT3D (Lloyd) method (Phase 2).
- Brief section in `rule_based_segmentation/README.md` describing the two new
operations + the isocenter→PTV-centroid centering difference (§6.5).

---

## 8. Phases, test plan, risks

### 8.1 Phased rollout

**Phase 1 — Core (the deliverable the user asked for):**

- Both rule types end-to-end with patterns **SCP, AC, HCP** (the three
deterministic, well-specified patterns) and **straight + tilted** rods.
- **Optimal placement** (§6.11, REQUIRED): coordinates-first pipeline, EDT
fit, perfect-colouring High/Low split + interior-depth offset search, paint-once,
`{name}_High` / `{name}_Low` outputs.
- **Packing ratio** (§6.12): live theoretical ratio in the builder (HCP /
SCP/AC closed forms, L=1 and L≠1; warning > 74.05 %) + realized ratio in the
step summary.
- **Defaults**: HCP pattern, voids ON, optimizer ON; `name` user-selectable
with live derived-aux-name hint (§6.4).
- Full parameter set from §6.2 (shifts, lateral factor, full-sphere %, optimizer
block, create_voids **default on**, create_inverse, center/z overrides).
- Aux outputs (high/low / voids/core/inverse) + approval bookkeeping.
- All validation (§6.10), UI editors (incl. Optimizer fieldset), persistence, tests.
- Result: "two additional operations" usable in the pipeline builder.

**Phase 2 — CVT3D:** port the Lloyd relaxation (`sfert.cvt3d_lloyd`), Halton
sampling, min-distance filters. Gated behind `pattern=CVT3D`.

**Phase 3 (nice-to-have, deferred):** CSV position/spec export as a job
artifact; per-sphere ROI export; interactive preview.

### 8.2 Test plan (mirrors existing `rule_based_segmentation` conventions)

Primitive-level (`test_sfert_operations.py`), using `create_box_mask` /
`create_sphere_mask` (tests/helpers.py) on 1 mm synthetic grids so ground
truth is exact:

- **SCP**: known box + spacing/radius → assert exact expected center count and
that every center is inside the source; assert the union mask equals the OR
of independently-built single-sphere masks (like `create_sphere_mask`).
- **AC**: assert the checkerboard parity (sphere vs void) and that voids sit at
the half-cell offsets.
- **HCP**: assert nearest-neighbor center distance ≈ spacing within tolerance;
assert c-axis layering (√(8/3)·s) and the 2-atom motif.
- **Cropping**: place a lattice so some centers fall outside a small source →
those centers dropped; union mask ⊆ source mask.
- **Full vs partial sphere**: `full_sphere_pct=100` keeps only centers with
`edt ≥ r`; `=50` keeps `edt ≥ 0.5r`; assert more centers survive at 50.
- **EDT context**: the 1-voxel pad makes the image boundary count as outside —
a sphere centered exactly on the ROI edge must *not* fit at pct=100.
- **Optimizer (perfect-colouring)**: on a clean box, assert the High set is a
  *maximum independent set of the lattice NN graph* — **0** lattice-neighbour
  pairs both High (verified with `cKDTree.query_pairs(d_nn·1.02)`), and the
  High fraction equals the pattern's maximum (SCP 50 %, HCP/FCC 25 %, within a
  boundary band). The rule holds at **every** spacing (adjacency = lattice NN,
  not physical contact). Determinism: same seed → identical offset + labels.
  `full_shell_only` / `optimize_time_*` are accepted but ignored (no-op).
- **Offset search**: an asymmetric organ (slab cut out) must not return a
  result *worse* than centroid alignment (the search is seeded with offset 0).
- **Optimizer OFF**: `optimize_high_spheres=False` → no `_High`/`_Low` aux;
fixed centroid-aligned lattice (C# behaviour).
- **Packing ratio**: unit-test the closed forms — HCP f(2r, L=1) = 74.05 %,
SCP f(2r) = 52.36 %, AC f(4r/√3) = 68.02 %; L = 2 halves the ratio (L² in the
denominator). Realized ratio: on a synthetic box, painted sphere volume /
box volume matches the theoretical value within the boundary-fitting
rounding (±1 %).
- **Voids**: `lattice_void_radius` formula; void mask non-empty only when
`create_voids`; core ROI present only when `spacing > 6·radius`.
- **Rods (straight)**: a grid of rods through a box → each rod is a cylinder;
assert a rod's voxel footprint matches an independently-built tilted-line
distance field.
- **Rods (tilted)**: tilt about the mid-plane → assert the rod axis shifts by
`(z−zCenter)·tan(tilt)` in the expected direction.
- **Centering**: with explicit `center_x/y` the grid shifts by that offset;
with null the default equals the source in-plane COM.
Engine-level (`test_sfert_rules.py`):
- A `LATTICE_SPHERE` rule on a box produces the primary ROI + `_High` + `_Low`
(default optimizer ON) + `_Voids` (default ON); assert High∪Low = primary,
High∩Low = ∅, `RuleStep.extra_output_roi_names` is populated, and aux ROIs
are UNAPPROVED after finalize (reuse the job-service fixtures).
- A `LATTICE_RODS` rule with `create_inverse` produces the primary +
`_Inverse`; assert `_Inverse = source − rods` exactly.
- Validation: radius&gt;spacing/2, empty source, bad pattern, bad pct → clean
errors at authoring and run time.
- Persistence round-trip: save→`rule_to_json`→re-save preserves all §6.2 fields.
- Color/type inheritance: aux ROIs inherit the rule's (or source's) color/type.

### 8.3 Risks / open questions

- **Isocenter vs PTV-centroid centering (Lattice Rods).** Biggest semantic shift.
If clinical users expect the grid centered on the beam isocenter, they must
set `center_x/center_y`. Mitigation: prominent help text + a documented
recipe for computing the isocenter. *Open question: confirm with MAAS which
default they prefer for the Draw port.*
- **Licensing.** See §1. Must confirm with MAAS before shipping; keep the
source out of the repo; attribute in THIRD_PARTY_NOTICES.
- **EDT fit vs Eclipse `Margin`/`LargeMargin`.** The exact EDT distance test is
more accurate than C#'s discretized erosion, so a C# run in Eclipse and our
run may place a *different (arguably better) set of* centers near the boundary
(sub-voxel / 1-voxel differences). Acceptable for a planning aid; note it. If
pixel-exact parity with an existing Eclipse plan is ever required, that is a
separate, tighter spec.
- **Optimizer runtime.** The perfect-colouring is O(n) and the offset search
  is O(n) per trial (no solver), so a typical PTV finishes in a fraction of a
  second — far inside the 600 s per-step soft limit. The only real risk is a
  pathologically fine spacing on a huge PTV yielding many candidates; measure
  on the de-identified dataset (`tests/dicom_data`). The `optimize_coarse/fine`
  knobs still let a user trade off search effort.
- **ROI name length.** Aux names are `{rule.name}_{Suffix}`; with a 54-char
rule name the suffix can push past the limit — the existing dedup/trim
(`_trim_to_limit`) already caps this; test the edge.
- **No interactive preview.** Users can't drag individual rods/spheres. This is
inherent to the parametric RBS model; acceptable, but set expectations.

### 8.4 Definition of done (Phase 1)

- Both rule types ("Lattice Sphere" / "Lattice Rods") selectable in the
pipeline builder, fully parameterized, with correct editors, live packing-ratio
label, derived-aux-name hint, and summaries.
- Jobs run headless and produce correct, cropped, single-structure outputs +
aux ROI(s) (`_High`/`_Low`/`_Voids`/`_CoreVoid`/`_Inverse`), registered
UNAPPROVED; realized packing ratio in the step summary.
- All §8.2 tests green; existing RBS + dicom_handler suites still pass
(`./venv/bin/python manage.py test rule_based_segmentation dicom_handler --keepdb`).
- `rule_based_segmentation/README.md` + `THIRD_PARTY_NOTICES_PYTHON.md`
updated; centering difference documented.
