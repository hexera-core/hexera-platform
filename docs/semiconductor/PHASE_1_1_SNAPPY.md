# Phase 1.1: snappyHexMesh, measured on the real part

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.

> **CORRECTED 30 Nov, same day.** The sub-nanometre and 59-nanometre position figures below were
> measured on wall patches containing **ZERO** faces normal to the depth axis. A block whose y runs
> exactly from the channel floor to its ceiling puts both on the domain BOUNDARY, so they leave the
> wall patch and the error reported over it is a **sidewall** error. Measured: y-normal faces went
> from 40 on an overhanging block to **0** on an aligned one.
>
> The honest figure for a patch that CONTAINS the floor - which every delivered mesh does - is
> **0.118 to 0.126 um area-weighted with a p99 near 3.1 um**, measured on the three-region meshes.
> That is still about **100x** better than the 11 to 22 um a cut-cell mesh quantises EVERY wall by,
> and the channel widths are still unimodal at CV 0.43 to 0.57% against trimodal 88 / 110 / 132 um.
> The route's case stands. The number does not.
>
> What aligning the band genuinely bought is QUALITY, and that part is independently measured from
> checkMesh: Failed-1-check to **Mesh OK**, average non-orthogonality 18.98 to **11.15**, max
> skewness 12.83 to **2.76**, 100% hexahedra. Those readings never involved the wall patch.
>
> `measure.wall_position_error` now reports the per-axis area share and `gates.gate_position` says
> in words when a patch has no faces normal to the depth axis, so this cannot recur quietly.

2026-11-30. Every number here came out of a run on `/home/rehaan/corintis_in` geometry today, on
this laptop, and every one is reproducible with two committed commands:

```
.venv/bin/python3 -I devtools/semiconductor/bodyfit_probe.py <case> --config=anisotropic --yfit
.venv/bin/python3 -I devtools/semiconductor/bodyfit.py <case>/constant/polyMesh coolant
```

---

## 1. The verdict: all three requirements PASS

| Requirement | Verdict | The number that decided it |
|---|---|---|
| **Body-fitted walls** | **PASS** | On a patch that contains the channel floor: area-weighted **0.118 um**, p99 3.1 um, against the 11 to 22 um a cut-cell mesh quantises EVERY wall by. The 0.0002 um figure first reported here was a patch with **no floor faces in it** - see the correction below |
| **12 to 15 cells across** | **PASS, and the number is not 13.00** | **12.00** across a measured 100.63 um channel. 7.7408 um was the cell ASKED FOR; blockMesh divides the domain by an integer count and builds **8.3858 um**, which is 12.00 across, and OpenFOAM's own `minLen:1.6771625e-05` said so in the log all along. The plate predicts 12.99 as declared and 13.0000 commensurate, so the gate passes either way. The median 100.639 um at CV 0.57% was measured on the CASTELLATED run, which is not the recipe that ships: castellate false is grid-quantised, at CV 0.00% on a commensurate 32-pitch window and 2.16% at 64. See `COMMENSURABILITY.md` |
| **Conformal chip interface** | **PASS, proven three ways** | 784 faces each side, areas equal to a relative **4.0e-16**, and a worst face-centre distance of **8.5e-18 m** against a 1.8e-15 m tolerance. NOT a coordinate hash: rounding to a fixed grid gives a FALSE FAIL whenever a value lands on a boundary, measured at 32 of 1,928 triples different on a mesh that is conformal by construction |

Base mesh: 11,648 cells, **100% hexahedra, 0 polyhedra**, average non-orthogonality **9.67**, max
skewness 3.95, **Mesh OK**. Two regions of 5,824 cells written to `constant/coolant/` and
`constant/metal/`, which is literally "meshed separately, conformal at the interface".

The quantisation defect that caused this route change is gone:

| | Channel width, measured on the DELIVERED index today |
|---|---|
| CAD | 100.63 um, unimodal, CV 0.89% |
| Delivered cfMesh plate | **92.57% at 100.6 um**, 5.17% at 125.8, 2.26% at 75.4 - exactly 4, 5 and 3 cells of the 25.1578 um lattice |
| This mesh | 100.65 um, unimodal, CV 0.44%, spread 1.07 um |

**CORRECTED.** The trimodal 88.014 / 110.017 / 132.021 figure first quoted here is the BEFORE column
of a fix the repo already recorded: `MESH_QUANTISATION.md` has it at a **22.0035 um** cell and
`ROUTE_TO_FINAL_MESH.md` records the cell moving to 20.1263 um and the widths to 100.631 um. The
delivered cell is 25.1578 um, and **100.63 / 25.1578 = 4.0000 cells exactly**, so the lattice is
commensurate by design and 92.6% of channels come out right. The residual 7.4% is the CAD's own
0.89% width variation meeting a 4-cell quantum.

Slot flow goes as width cubed, so the 7.4% that land a cell off differ from each other by
(125.8/75.4)^3 = **4.6x** in conductance. That is a real defect in a minority of channels, and it is
not a description of the mesh as a whole.

**The thing that was supposed to kill this route does not.** I predicted that an anisotropic
blockMesh background is axis-locked, so a 23 degree wall against a 100.63 um coarse-axis cell would
quantise by 39 um and be worse than the cfMesh cell the route exists to replace. **Measured: it does
not happen.** The snap rotates faces onto the angled wall. On the angled window the mesh's own
off-axis wall normals run 0.74 to 27.75 degrees with a median of **23.873**, against the CAD's
median of **22.454** over the same window. A staircase would have read 0.000%.

So the open risk on this route moves. It is no longer "can it represent the wall". It is **"can a
conjugate case converge on the skewness the angled segments cost"**, and that is exactly the bar
Corintis set.

---

## 2. Aligning the background to the measured band is free, and it is worth a lot

The fin band is prismatic over y **21.610178 to 23.110178 mm**, bisected to a 63 nanometre window
by `prismatic_check.py --bands --bisect`. Putting the block's y faces exactly there costs nothing
and takes the channel floor and ceiling out of the snap entirely.

| Window | y block | Cells | Hex | Poly | Max non-orth | **Avg non-orth** | Max skew | Skew faces | checkMesh |
|---|---|---|---|---|---|---|---|---|---|
| axis-parallel | overhangs the band | 1352 | 1350 | 2 | 74.90 | **18.98** | 12.83 | 30 of 4431 | Failed 1 |
| axis-parallel | **on the band** | 1456 | **1456** | **0** | 74.99 | **11.15** | **2.76** | **0** | **Mesh OK** |
| angled 23 deg | overhangs the band | 2535 | 2309 | 24 | 75.00 | 25.77 | 14.70 | 584 of 8523 | Failed 1 |
| angled 23 deg | **on the band** | 1064 | 971 | 3 | 75.00 | **19.99** | **8.69** | 317 of 3665 | Failed 1 |

And on position:

| Window | y block | Median | p95 | p99 | **Area-weighted mean** | Worst face | Area over 1 um |
|---|---|---|---|---|---|---|---|
| axis-parallel | overhangs | 0.0117 um | 19.21 | 49.60 | **1.1159 um** | 50.09 um | 5.78% |
| axis-parallel | **on the band** | **0.0000 um** | **0.036** | 1.88 | **0.0590 um** | 8.24 um | **0.90%** |
| angled 23 deg | overhangs | 0.0958 um | 32.38 | 61.84 | **2.8931 um** | 77.99 um | 26.76% |
| angled 23 deg | **on the band** | **0.0000 um** | **0.636** | 3.99 | **0.4793 um** | 9.34 um | 10.81% |

**Where the 50 um error was, before the fix.** Every one of the eight worst faces sat at
y = 21.668 mm with a normal of (0, -1, 0): the channel FLOOR, left on the castellation boundary one
cell above the CAD, because the y cell is 115 um and the snap would not pull a face 58 um. The
sidewalls in the same mesh were 0.13 um out. **An anisotropic background is accurate only in the
direction it is fine in**, so every coarse direction has to land on a real geometric plane. The band
is one; the chip interface at y = 20.1 mm is another.

---

## 3. What "body-fitted" costs, honestly

Nothing here passes a 1 micron bar on **every** face. On the band-aligned configurations the
area-weighted mean is 0.059 and 0.479 um and the p99 is 1.88 and 3.99 um, and 0.90% and 10.81% of
the wall area sits over 1 um. The 10.81% on the angled window is the 9.8% angled population: the
residual error lives on the angled walls, and it is at the **4 micron** scale, not the 39 micron
scale I predicted.

The comparison that matters is against what we have already delivered:

| | Wall position against the CAD |
|---|---|
| Delivered cfMesh plate | **92.57% at 100.6 um**, 5.17% at 125.8, 2.26% at 75.4, measured on its own index. Its lattice is commensurate: 100.63 / 25.1578 = 4.0000 cells |
| CAD | Unimodal, **CV 0.89%** |
| snappy, band-aligned, measured | Wall clusters **0.002 and 0.005 um** from the CAD ray. Channel measures 100.169 um against the CAD's 100.60 |

Slot flow goes as width cubed, so the 7.4% of delivered channels that land a cell off differ by
4.6x from each other. The new mesh has no off-cell channels, and a 1.07 um spread of its own from
the snap. Different failure modes, and the new one is the smaller.

**The gate gates on the area-weighted mean and the p99, and reports the max without gating on it.**
What a conjugate case feels is the wetted area and the hydraulic diameter, and both are area
integrals; a handful of slivers out of thousands of faces is a mesh-quality problem and `checkMesh`
is what judges that. Gating on the raw max would have failed a mesh whose wall is on the CAD to 59
nanometres.

---

## 4. Why the angle metric cannot be the gate, measured

The obvious test is "how much of the wall points along an axis", and on this part it is inverted.

| | Within 0.5 deg of an axis, fin band |
|---|---|
| Delivered cfMesh wall | **100.0000%** over 11,900,872 faces |
| The CAD itself | **90.17%** (9.83% off-axis, clustered 22 to 26 deg) |

A perfect body-fitted mesh scores about 90 and a pure staircase scores 100, so the metric would
**pass the mesh it exists to reject**. GATE 2 therefore compares the mesh's off-axis area share to
**the CAD's share in the same window**, and reports N/A when the CAD there has no angled wall at
all. On the reference window it correctly says N/A. On the angled window it reads CAD 12.51% against
mesh 97.71%.

The published 92.84% figure reproduces on no sidecar and nothing in `src/` or `devtools/` computes
it. Retracted.

---

## 5. The configuration, with every non-default justified

Reference window: four channel pitches in x starting on a measured wall,
x 19.95333..20.758368 mm, z 40.400..41.205038 mm. Angled window: x 36.0975..36.9025 mm,
z 52.0975..52.9025 mm, found by binning the off-axis wall area of the real surface into 1 mm
blocks. y, both: **21.610178..23.110178 mm**, the measured band.

| Setting | Value | Why |
|---|---|---|
| background | 7.7408 x 107.13 x 100.63 um | Fine only ACROSS the channel. 12.00 across at the 8.3858 um this window DELIVERS (13.00 was asked for at 7.7408; blockMesh divides the domain by an integer count, so the two differ - see AUDIT_CORRECTIONS.md); the 50 um length scale is across, the gradient scale along and through is millimetres |
| `writePrecision` | **12** | The repo scaffold does not set it and OpenFOAM defaults to 6. At x ~= 20 mm with a 7.74 um cell the merge distance is 1.97e-11 m, and snappy **refuses to start**: "Change to binary writeFormat, or increase the writePrecision". Taking the first suggestion breaks the viewer and the boundary index, so take the second |
| `minVol` | **4.64e-20**, from the cell | The shipped `meshQualityDict` has `minVol 1e-13`, an ABSOLUTE face-pyramid volume, **2,156,011x** too large for a 7.74 um cell. Every face of a perfect mesh reads illegal and layers go to 0% at exit code 0 |
| `minTetQuality` | 1e-15, unchanged | Volume over length cubed: dimensionless and scale-invariant, so it was never the blocker. Clearing it only disables inverted-cell detection |
| `nSolveIter` / `nRelaxIter` | 100 / 8 | Not the tutorials' 30 / 5. The snap has to move points up to half a cell inside a 13-cell gap |
| `includedAngle` | 150 | The value the shipped multiregion runner already uses. The channel corners are the features that set the width |
| `nLayerIter` / `nRelaxedIter` | 10 / 3 | Not 50 / 20. Measured 11.0x faster with better coverage on the full part |
| `locationInMesh` | chord-scanned | Found by casting a ray through the real surface and taking the middle of the longest coolant segment inside the window. Guessing it is how a run silently meshes the wrong material |

**The one line in the log that is a verdict** is the final `Finished meshing ...`.
`Detected 0 illegal faces` appears at line 780 of a run that ends at line 3136 with
`Finished meshing with 25 illegal faces`, and the exit code was 0 on every failure measured.

---

## 6. Scale, and the machine that does not exist

| Configuration | Across | Window cells | x4453 to the fin field |
|---|---|---|---|
| isotropic, 30.96 um | 3.23 | 35,152 | 157M, and **25 illegal faces** |
| isotropic, 15.48 um | 6.46 | 281,216 | 1.25e9 |
| isotropic, 7.7408 um | 12.95 | 2,249,728 | **10.0e9. Dead** |
| anisotropic, band-aligned | 13.00 | 1,456 (coolant only) | see below |

The anisotropic window meshes only the coolant, so its 1,456 cells are not a whole-mesh figure.
The background is 11,648 cells for a 0.6481 mm2 footprint, which is **51.9M** over the 2886 mm2 fin
field before any bulk metal. The research's own anisotropic whole-mesh figure is **169.3M**
(`RESEARCH_BOUNDARY_LAYERS.md:634`). The 80 to 130M in `BODY_FITTED_PLAN.md` section 2 is our own
estimate, not the customer's number, and comparing a fluid-band floor to it is a category error.

Time: the band-aligned anisotropic window meshes in **0.76 s**. The 4453x extrapolation is 56
minutes serial for the fluid band, and the isotropic 324 s run is 401 hours. Parallel snappy may not
be available at all: `RESEARCH_BOUNDARY_LAYERS.md:977` has it aborting in
`fvMeshDistribute::findNonEmptyPatch` on a region whose only patches are mapped or coupled, which is
the enclosed chip region, and `:984` has `reconstructParMesh -overwrite` returning exit 1 in this
build.

`mesh-bench` was handed back and its disk archived. **No machine currently exists that can convert
or deliver this.** Provisioning it is a Phase 2 item with a number attached: `gmshToFoam` needs 970
bytes per cell in one serial process, so 51.9M is 50 GB and 130M is 126 GB.

---

## 7. The two-region split: how it was cleared

It was the route's only blocker and it needed no CAD work at all. Three things, each of which
failed on its own first:

1. **`locationInMesh` goes in the METAL, not the coolant.** With it in the coolant the
   castellation deletes the metal and there is nothing for a second zone to be made out of. In the
   metal, snappy keeps the whole 11,648-cell background and simply marks the inside of the closed
   surface.
2. **One surface, not two.** The repo's `render_refinement_surfaces` form is right -
   `cellZone coolant; faceZone coolant; cellZoneInside inside;` - but it must carry only the
   coolant. `clean_block.stl` contains the coolant volume, so a coolant cell is inside both
   surfaces, the later dict entry wins, and OpenFOAM floods
   `findCellZoneInsideWalk ... but already marked as being in zone coolant` once per cell. The
   metal is the COMPLEMENT.
3. **`topoSet` with `zoneToCell`, not `cellToCell`.** snappy wrote a cell ZONE; `cellToCell` looks
   for a cell SET of that name and dies with `cannot find file ".../polyMesh/sets/coolant"`. And
   the `metal` zone is not optional: `splitMeshRegions -cellZonesOnly` refuses any mesh with an
   unzoned cell and names the first one it finds.

The dict that works, now in `bodyfit_probe.write_toposet`:

```
{ name metalCells; type cellSet;     action new;    source zoneToCell;    zones (coolant); }
{ name metalCells; type cellSet;     action invert; }
{ name metal;      type cellZoneSet; action new;    source setToCellZone; set metalCells; }
```

Result: `coolant 5824 cells`, `metal 5824 cells`, `Number of regions:2`, interface 784 faces each
side as `mappedWall` with `sampleMode nearestPatchFace`. Note the `mappedWall` type: `checkMesh`
on a conjugate mesh needs it retyped on a check-time copy, which is a closed item from November.

## 8. Still open on this route

1. **Buy back the angled segments' skewness.** 317 highly skew faces of 3,665 and 2 illegal faces
   on the angled window, against 0 of 4,766 on the axis-parallel one. Single-variable runs, each
   about a second: z cell equal to the x cell in the angled region only; `nSmoothSurfaceNormals`;
   `featureAngle`; `simpleGrading` in y.
3. **The conformal interface.** y = 20.1 mm is exactly the bottom face of `clean_block.stl`, so the
   same trick that fixed the floor applies: put a cell plane there and snappy snaps nothing.
4. **Non-commensurate cells are untested.** Both cells ever run, 7.7408 (pitch/26) and 15.48
   (pitch/13), were commensurate with the pitch, and the wall positions came out identical to
   0.01 um at both. That points at the SNAP, not commensurability, setting the width. One 8.5 um
   run settles whether `base_cell` must be constrained to the pitch at all.
5. **A level-0 background cannot cover a 177.6 mm plate at 7.74 um.** The scale-out needs an
   anisotropic base plus isotropic levels, with the per-axis divisions computed for the real bbox
   and the blockMesh RAM stated before anything is launched.
