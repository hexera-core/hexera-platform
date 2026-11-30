# Body-fitted route: every phase, in depth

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

Opened 2026-11-30. Companion to `BODY_FITTED_PLAN.md`, which is the one-page version. This is
the working document: every step, what it measures, what it is done when, and which of the two
routes it decides.

Fourteen planners read the real repo, the real CAD and the real meshes to build this, seven
planning and seven critiquing them. Where a planner and its critic disagreed I took the critic,
because the critic re-ran the measurement. Anything neither of them measured is marked
**(unmeasured)** and is not allowed to size anything.

---

## 0. What the planning pass actually found, and how much of Phase 0 and 1 it closed

Four of the things this plan was going to spend a week finding out are now answered, and two of
the routes it was going to compare are already half dead.

| | Was | Now | Closes |
|---|---|---|---|
| Does the channel taper | Patent claims 1-10 deg DRIE, unknown in this part | **ZERO.** 8524 planar faces, every one exactly horizontal or vertical to 1.0e-14. Five cylinders, axes 0.000000 deg off Y. Sections at 2/10/50/90/98% of depth are bit-identical | **0.4 PASSED** |
| Is snappy body-fitted | Assumed yes, never measured | **YES, measured.** Every channel wall within **0.24 um** of the CAD against a 7.74 um cell. 100% hexahedra, average non-orthogonality 0.661502, Mesh OK | 1.1 part 1 |
| Can snappy reach 12-15 across | Assumed hard | **YES at 12.95 across**, and isotropically it costs **10.0 BILLION cells** for the fin band. Arithmetically dead | 1.1 part 2 |
| Does the proven swept recipe transfer | RESEARCH section 10 said yes | **NO.** The two-sided 2D BoundaryLayer field fails `Edge not recovered` in all **9** configurations tried, and fails on the coolant alone with a single field. The field is the problem, not the two-material trick | 1.2 refuted |

### The thing both surviving routes turned out to be

Strip the mesher names off and the two live candidates are the same idea:

> **Cells that are fine only ACROSS the channel, and coarse along it and through its depth.**

The channel is 100.6 um wide, 1.500 mm deep and millimetres long. Resolving it isotropically at
7.7 um is 193x more cells than resolving it across only. Both routes have a measured prototype of
that single idea:

| Carrier | Measured | Cells, fin band | Cost |
|---|---|---|---|
| snappy, anisotropic blockMesh background 7.74 x 115 x 100.63 um | 12.95 across, walls on CAD to 0.24 um, all hex, 0 illegal faces, 11,648 cells in 4.89 s | **51.9M** | average non-orthogonality **19.67**, 2 skew faces per 11,648 cells |
| gmsh, BAMG anisotropic metric field (`AttractorAnisoCurve`, Algorithm 7) | 6.72 across, anisotropy p95/p5 = 10.99, 729,387 2D cells in 316.6 s, 0.78 GB | ~10.2M 3D at 6.72 across **(not yet at 12)** | conversion RAM, 970 B/cell |

**So Phase 1 is not "which mesher". It is "which anisotropy carrier", and there is one experiment
that decides it.** See 1.0.

---

## 1. Decisions of record

Five things that were open. I am closing them here so no later step re-opens them.

### D1. **ANSWERED 30 Nov, and it went the other way.** See `PHASE_1_1_SNAPPY.md`

The prediction below was wrong and the measurement is in `PHASE_1_1_SNAPPY.md`. snappy's snap is
**not** axis-locked: on a window centred on the 23 degree segments the mesh's own off-axis wall
normals run 0.74 to 27.75 degrees with a median of **23.873**, against the CAD's **22.454** over the
same window. A staircase would have read 0.000%. The predicted 39 um quantisation does not happen;
the residual error on the angled walls is at the **4 micron** scale.

Two things came out of it that matter more than the prediction did:

- **Aligning the background to the measured band is free and worth a lot.** Putting the block's y
  faces exactly on 21.610178 and 23.110178 mm takes the channel floor and ceiling out of the snap:
  axis-parallel window goes from Failed-1-check, average non-orthogonality 18.98, max skewness 12.83
  and a **50 um** floor error, to **Mesh OK**, 100% hexahedra, average 11.15, max skewness 2.76 and
  an area-weighted wall error of **59 nanometres** - which is a SIDEWALL-ONLY figure, because
  aligning the block moved the floor onto the domain boundary and out of the wall patch; a
  patch containing the floor measures 0.118 um. An anisotropic background is accurate only in
  the direction it is fine in, so every coarse direction has to land on a real geometric plane.
- **The open risk moves to quality, not representation.** The angled segments cost 317 highly skew
  faces of 3,665 against 0 of 4,766 on the axis-parallel window. Which is exactly the bar Corintis
  set: a conjugate case converging.

The original reasoning is kept below because the experiment was designed from it.

### D1 as originally written: the route gate is decided by ONE experiment, and it runs first

**9.49% of the fin band wall area is not axis-parallel.** Measured on the CAD, 26,514 triangles in
the band: 90.1651% within 0.5 deg of an axis, and the remaining 9.8349% clusters tightly at
**22.93 to 24.75 deg**. Those are the angled channel segments.

snappy anisotropy is **axis-locked**: its fine direction is a blockMesh axis. On a 23 deg wall
with a 100.63 um cell along the coarse axis, the wall quantises by **42.7 um**. That is worse than
the 25.1578 um cfMesh cell this whole route exists to replace.

gmsh BAMG anisotropy is **curve-locked**: the metric follows the boundary curve, so a 23 deg
segment gets its fine direction rotated with it, for free.

> **D1: run the anisotropic snappy config on a window centred on an angled segment before
> anything else.** It is a 5 second run. If the wall-position error there is a cell-scale number,
> snappy-anisotropic is dead and the route is gmsh-BAMG. If it holds, both routes are live and the
> cell count and the conversion ceiling decide.

The current evidence for snappy-anisotropic comes from **one window covering 0.02% of the part**,
and every wall in it is axis-parallel. Nothing may be committed on that.

### D2. One root case, three region directories. NOT `plate/` + `chip/`

Corintis asked for plate and chip **meshed separately and conformal at the interface**. That is
what `splitMeshRegions` already produces: independent `polyMesh` directories coupled by interface
patches with matched face counts. It does not need a second case directory, and a second case
directory breaks three readers that are otherwise route-independent:

| Reader | Breaks how |
|---|---|
| `manifest._patch_face_counts` (manifest.py:82) | Globs `constant/<region>/polyMesh` at the workspace root |
| `bundled_delivery.cells_in_archive` (bundled_delivery.py:151-153) | Same prefix assumption |
| `gates.meshed_regions` (gates.py:37) | Same, and the plan said to leave this untouched |

`cbox2` already delivered in the root layout. **Layout: `constant/fluid/`, `constant/solid/`,
`constant/chip/` at the workspace root.** Each ships as its own directory in the bundle, which is
the literal thing they asked for.

### D3. "12 to 15 cells across" is a CHORD SCAN, and the engine measures it

`passage.measure_passage` divides the passage width by the **mean wall edge length**. On an
anisotropic wall the wall edges are the tangential and depth edges, which are 10 to 15 times the
across-channel edge. So a mesh that genuinely has 13 cells across can be reported at under 1
across by our own instrument.

That is the exact failure class that caused this route change: **we quoted a customer a number our
own product mis-measured.** So:

> **D3: the across-channel count is measured by casting a ray along the channel normal and
> counting cell faces crossed, never by an edge-length average.** `devtools/semiconductor/chan_quant.py`
> already does this correctly and measures the delivered coolant at a median of **4.0** across. The
> engine gets the same code, as a gate, not a devtools script.

### D4. The ceiling is conversion RAM, not mesher time and not the face-label limit

Measured today, on the real part:

| Stage | Peak RSS | Notes |
|---|---|---|
| gmsh meshing | **0.34 kB/cell**, flat | 0.92 GB at 2.68M, 2.63 GB at 8.03M, 5.21 GB at 16.09M |
| MSH2 ASCII on disk | 100-117 B per 3D cell | ASCII only, `gmshToFoam` reads no binary |
| `gmshToFoam` | **970 B/cell** | 7.43 GB for 8,028,776 cells in 52.22 s. Serial |
| `splitMeshRegions` | 677 B/cell | 5.44 GB, 43.37 s |

At 970 B/cell a 130M mesh needs **126 GB** in one serial process. This laptop has 15.4 GB and caps
at about **15M cells**. `mesh-bench` was handed back and its disk archived, so **no machine
currently exists that can convert the deliverable.** That is a Phase 2 provisioning item with a
number attached, not a vague worry.

### D5. The ECXML carries no power, and our own docs say the opposite

Measured: `/home/rehaan/corintis_in/chip.ecxml` has exactly **44** `<powerDissipation>` elements,
17 on `solid3dBlock`, 2 on `solid2dBlock`, 25 on `source2dBlock`. **Every one reads `0`.** Total
0.00 W. `powerDissipation` is the only power-bearing field in the file. The root element is
`<name>dfsi_units W_m2</name>`, which reads as a companion DFSI power map in W/m2 that we do not
have.

The 25 `source2dBlock` elements are the 25 heat sources and they do carry geometry: location, size,
plane +xy. So the **footprints are the operating case and the watts are not in the file.**

`CORINTIS.md` and `BODY_FITTED_PLAN.md` both currently say "the 25 heat sources are the operating
case. Not placeholders". That is half right and the half that is wrong blocks Phase 3. Corrected in
both, and it is a question to send.

**This is NOT the same situation as the voids.** The voids ARE declared in the file and our reader
drops one of them. The powers are genuinely absent. Two different findings.

---

## 2. Phase 0: ground truth

No cloud spend. Everything here is local measurement and bookkeeping.

### 0.1 `MESH_REGISTER.md`, built by measuring

Every mesh number we own currently lives in six memory files and some of them disagree. The
register is **two** tables plus a disagreement ledger, because the thing that got confused was not
two meshes, it was a mesh and a viewer payload.

**Table A, one row per volume MESH:** cells, fine cell, cells across broad and thin, layers,
quality, where it lives, delivered or not. Covers cbox2, cbox2b, bl3, bl8, cbox8, deliver,
t3work/B4, the 279M, the 317.7M, the 440M.

**Table B, one row per VIEWER PAYLOAD:** decimated / exact-merged / neither, and which mesh it
draws. `deliver_viewer_data.json` carries **no cell count anywhere in 160 MB**, which is how it got
read as a mesh.

Instrument: new `devtools/semiconductor/mesh_register.py`. Verified end to end during planning:
**22 of the 23** boundary indexes on disk open with the product's own `open_index`.

Corrections the register must carry, both already measured:

| Quoted | Measured | Source |
|---|---|---|
| 4.46 cells across the thin channels | **median 3.9988, mean 4.0902.** 83.95% at 4, 12.54% at 5, **3.51% at 3** | `chan_quant.py` on sidecar/deliver, core band |
| 22.0 um fine cell | **25.1578 um.** dx 25.0 / dz 25.0 / dy 75.0, scaleY 3 | densest-plane measurement |
| channel width 100.6 um | **median 100.601 um, CV 9.54%** | same scan |

Three things the planner got wrong and the critic caught, fix before running:
1. Discovery must use `find -L`, or four symlinked trees and nine more outside `corintis_view` are
   silently missed while the DONE-WHEN still passes.
2. The layer-count grep misses V7 wording entirely.
3. "never touch `chan_quant`" cannot coexist with "every value is a sourced triple, byte-identical
   on rerun". Pick: wrap it, do not edit it.

**DONE WHEN:** the register lists every artifact with a measured value and a source for each
number, reruns byte-identical, and the disagreement ledger names each conflict with the winner and
why. `CORINTIS.md` is corrected in the same commit.

### 0.2 `CORINTIS.md`: requirements of record

Landed `c8ffbe86a`. Two corrections now due:

- **The 92.84% staircase figure does not reproduce and nothing in `src/` or `devtools/` computes
  it.** Measured on `sidecar/deliver`, patch `fluid_to_solid`, 16,619,777 faces: **98.9574%**
  within 0.5 deg. cbox8 98.9607%, cbox2b 98.2675%. In the **fin band** specifically, the delivered
  cfMesh wall is **100.0000%** within 0.5 deg over 11,900,872 faces.
- The 12-15 and the powers rows need D5.

And the metric itself has to change, because it saturates. The CAD in that band is **90.1651%**
within 0.5 deg, so a perfect body-fitted mesh scores about 90.5 and a pure staircase scores 100.
The test has 9.5 points of range and it would **pass cfMesh**. The honest evidence of the staircase
is the width distribution, not the angle:

| | Channel width distribution |
|---|---|
| CAD | unimodal, **CV 0.89%** |
| Delivered cfMesh | **trimodal: 88.014 um (36.1%), 110.017 um (52.7%), 132.021 um (6.4%)** |
| snappy, measured | every wall cluster within **0.24 um** of the CAD |

That is a stronger customer-facing argument than 92.84% ever was, and it is reproducible.

### 0.3 `FIXES.md`: current

Landed `11b9cbb19`. Add: the 0.4 row as passed, the powers blocker against Phase 3, the host
blocker against Phase 2, and the 92.84% retraction.

### 0.4 THE TAPER CHECK: **PASSED**

Answered twice, by two independent instruments, on the real STEP.

**Instrument 1, analytic face census.** Every face normal against the sweep axis, which beats
sectioning because an analytic plane gives the angle directly instead of sampled.

| Part | Faces | Tilted | Max abs(n.Y) over verticals |
|---|---|---|---|
| `Microfluidics_Core:1` | 8524 planes + 5 cylinders, **0 cones** | **0** | **1.047e-14** |
| `Board_cooling:1` | 166 planes + 163 cylinders | 0 | same bound |
| `Splits:1` | | 20 | worst 45.0000 deg |
| `Inlet:1`, `Outlet:1` | | 38 each | worst 65.0022 deg |

All five core cylinder axes are **0.000000 deg** off Y.

**Instrument 2, ray-cast chord scan.** Wall crossings along X at y = 21.8, 22.3 and 23.0 mm,
z = 40.4 mm, identical at all three to the printed precision: 19852.07, 19953.33, 20052.99,
20154.38, 20254.59, 20355.84, 20455.82, 20556.89, 20657.11, 20758.36, 20857.89, 20959.41 um.
**Zero measurable sidewall taper over the full 1.500 mm channel depth.**

**The bar, written down so this is a gate and not an opinion.** Primary, exact: max abs(n.Y) over
the band sidewall planes <= 1e-9. Secondary, engineering: the channel width change over the full
depth must be under ONE in-plane cell. At 13 across a 100.42 um channel the cell is 7.72 um, so the
bar is a sidewall half-angle of atan(3.86/1500) = **0.147 deg**. Measured 0.000 deg. For scale, the
patent's smallest claim of 1 deg moves each wall 26.2 um, so **52.4 um off a 100.42 um channel**,
52% of the channel and 6.8 cells. Unmissable by either test. The patent claim is about the process
envelope, not about this part.

**The off-axis population, placed.** The band off-axis area (9.8349%) sits at 22.93-24.75 deg with
**no 1-10 deg population at all**. The whole coolant surface does carry a distinct ~4.99 deg
population, so that lives in the manifold or the tapered nose, not in the fin channels.

**What zero taper does NOT mean, and the planner got this wrong.** Zero tilted faces and a hard
step in cross-section coexist. Measured: `Microfluidics_Core:1` sections give **10 edges** at
y = 20.5, 21.0, 21.5 mm and **7810 edges** at 21.7602 and above. The core is **two stacked prisms**:
a 1.5 mm plain base slab, then the 1.500 mm finned band. `Board_cooling:1` steps from 40 edges at
y = 26.0 to 299 at y = 29.0. And the product's own gate agrees: `prismatic_axis` on the whole
circuit `fluid.stl` returns **None**, and on the band-clipped `fluid_fine.stl` returns
`(1, 0.0694)`.

> **Sweepable extent is y 21.610178 to 23.110178, not 20.1102 to 23.1102.** The manifold cannot be
> swept in one piece. Anything that hands Phase 1.2 a 3.0 mm extent is wrong by 2x.

**Still to land as code**, because right now it is a transcript:
- `devtools/semiconductor/prismatic_check.py`, reading parts through `cad.regions.components_of`
  (regions.py:63; hold the `doc` in scope for the whole run or every label goes stale and
  `GetShape_s` answers null).
- It must call `BRepAdaptor_Surface(TopoDS.Face_s(ex.Current()))`. `TopExp_Explorer` yields
  `TopoDS_Shape` and the bare constructor raises `TypeError: incompatible constructor arguments`.
- It must read **`Cone().SemiAngle()`**. Cones with SemiAngle 45.0000 deg whose AXIS is 0.0000 deg
  off Y exist in `Top_Lid:1` (6), `Splits:1` (10), `Inlet:1` and `Outlet:1`. Reading only the axis
  reports those as aligned, which is the exact failure mode the gate exists to catch. Fail closed
  on any surface type not recognised: Torus, Sphere and BSpline all occur here.
- Reporting window must be the same 1e-9 as the bar, not 1e-7.
- A **constant-cross-section test**, separate from the tilt test: section every part on a ladder
  through its full Y extent and report every y where the edge count or signature changes, then
  bisect each step. That is what produces the sweep-band list, and no step in the first draft
  looked for it.

### 0.5 The chip voids: our defect, measured, with the fix in one function

**Both voids are declared in the file**, as two `solid2dBlock` elements with named orthotropic
underfill materials. They are two different situations and that is the thing to get right.

| Void | Declared | Built | Verdict |
|---|---|---|---|
| 50 um above the interposer metallization | `AID_UF_uBump.1`, declared 5e-05 against a 5e-05 gap | **100.00% occupancy, 1.42791e-07 m3** | **Already correct. Must not change** |
| 70 um above the substrate | `Interposer_UF_C4.1`, declared `<size><z>0.001</z>` | **0.00% occupancy** | Broken |

**Root cause.** `_plate` (ecxml_build.py:1200, the `if noise < thickness <= span:` branch around
:1217) takes Icepak's `<size><z>0.001</z>` **sentinel** literally and builds the C4 underfill 1 mm
UPWARD from the interposer's bottom face instead of 70 um downward into the gap. The existing
comment at :1108 already records that 3333 m has been seen in that field.

**One defect, two consequences:**
1. A 70 um layer of k_z = 16.2 W/mK underfill becomes air. **623x the resistance**, which inflates
   the whole chip stack **4.60x** and makes the empty void 78.4% of it.
2. **535.008 mm3 of that misplaced underfill eats 60.3% of the TIM.** `TIM_ASIC_1` is built at
   3.51746e-07 m3 against a declared box of 8.8676e-07 m3. That lands exactly on the chip-to-plate
   interface the conformal requirement is about.

**The fix.** One rule in one function with exactly two call sites, both verified: ecxml_build.py:849
and ecxml_place.py:205.

> A `solid2dBlock`'s thickness is the gap its declared plane actually sits against, not the number
> in `<size>`.

Three branches: declared thickness matches a gap on either side within noise, keep today's
behaviour (the 50 um case, unchanged); matches neither, treat `<size>` as a sentinel and build into
the adjacent gap (the 70 um case: gap above 0, gap below 7.00e-05, so 70 um downward); no gap
either side, fall through to `records["baffles"]` unchanged. Add a note on the part saying the
thickness came from the gap and what the file declared, the way :1222 already does.

**Test first, and it must be non-circular.**
`tests/unit/cad/test_the_fill_a_2d_block_declares_lands_in_the_gap_it_belongs_to.py`.
The written fixture declares `0.001` and the assertion is about `7e-05`. Two independent numbers, so
it can only pass if the reader derives the thickness from the stack. Plus a `skipif`-gated test on
the real file, the pattern already used at
`tests/unit/cad/test_a_joined_assembly_names_every_body_it_places.py:36` and `:105`.
**Both must FAIL on `c8ffbe86a` with a measured 0.00% occupancy in the message, and the 50 um
assertion must PASS on HEAD**, which is what proves the test does not just reject everything.

**The gate, scoped down.** The planner wanted to add an occupancy test to `_thin_gaps`
(ecxml_build.py:673). The critic measured that `_thin_gaps` **already carries** the occupancy test,
already lists the 70 um void as its FIRST row, and that the false 10 um gap comes from
`_measure_plain`, not from `thin_gaps`. So the only real work there is **the gate itself**: an
unoccupied gap between two solids of a declared stack is a held item that says so. Do not reuse the
existing fill check: "solids plus air fill the domain to 0.0e+00" already passes on this file,
because air is a legitimate fill, so that gate structurally cannot catch this.

**What the voids become in the mesh, stated rather than assumed.** Measured: `ecxml_place.place`
returns `thin_layers == []` and `thin_layers_meshed == []`, and `ecxml_films.decide`
(ecxml_films.py:155) weighs aspect ~45 (70 um) and ~63 (50 um) against `MAX_LAYER_ASPECT = 1000.0`,
so neither is collapsed. Both underfills are **ordinary meshed solid regions** and at 6.7-8.4 um
they get about 9 and 6 cells through thickness. But the anisotropy does not reach the mesh:
`orthotropic` appears once in `src/` outside `cad/ingest`, at `application/thermal_view.py:313`. No
engine carries it, and both underfills are strongly anisotropic (`Interposer UF` 0.5/0.5/16.2, 32x;
`AID_UF.1` 0.54/0.54/24.3, 45x). So the handover says: these ship as separate named cell zones so
the customer CAN assign an orthotropic k per zone, and we do not set it because we deliver the mesh
and they build the case.

**The file census, so Phase 1 and 2 are not planned against a half-read model.** md5
`478f6d1e0fb2b2a32395b33ea2749004`. 954 elements, root `neutralXML`, producer Icepak, **no
attributes anywhere**, no `solutionDomain` and no `ambientConditions`, so the domain is the bounding
box of every object (z 0.0036..0.007149 m) and the one fluid region `air` is 3.2356e-06 m3. Objects:
`solid3dBlock` x17, `source2dBlock` x25, `monitorPoint` x7, **`solid2dBlock` x2** (not in the
previously recorded census and the entire subject of this phase), `assembly` x6. 33 declared
materials, **only 11 referenced**, 22 unused including near-duplicate pairs that differ by real
numbers and are easy to pick wrongly: `Silicon (Pure)` rho 2300 used vs `Silicon(Pure)` rho 2330
unused; `Wafer bond mat` k=2 used vs `Wafer bond material` k=7.5 unused; `HBM_eff.mat` k_z=12 used
vs `HBM_eff.mat.1..8` at 10/14/12 unused. No material is referenced-but-undeclared and
`model.ignored_elements` is empty, so **the reader ignores no element in this file. The defect is
interpretation, not coverage.** `monitorPoint` `inlet` and `outlet` (x=0.051, z=0.03079 m) are
correctly dropped as outside the chip domain: they belong to the system model.

**Chip footprint contradiction, unresolved and it matters.** `chip.ecxml` `solid3dBlock`
`chip_solder.3.1` and `chip_substrate.3.1` both carry size x 0.07, y 0.0786154 m, so
**70.0 x 78.6 mm**, matching `/home/rehaan/clean_stl/chip_fit.stl`. `BODY_FITTED_PLAN.md:120` says
the bonded interface is **49.8 x 54.8 mm**. That is **2.02x** different in area. The module
footprint used by the void probe is 0.0499 x 0.0592354 m, which is the 49.9 x 59.2 mm figure again.
Resolve before any step commits to a cell plane or an interface area.

---

## 3. Phase 1: the route gate

Three requirements, and a route passes only on all three.

1. Body-fitted walls
2. 12 to 15 cells across the fin channels, measured by chord scan (D3)
3. Conformal chip-to-plate interface

### 1.0 THE DECIDING EXPERIMENT, first (D1)

Run the anisotropic snappy config on **two more windows**: one centred on an angled channel segment
(22.93-24.75 deg), one on the serpentine manifold. Same two configs, same gate, same chord scan.

**DONE WHEN:** the angled window reports its Config B sidewall-position error as a **number**
against the CAD. If it is cell-scale (tens of um), snappy-anisotropic is dead and the route is
gmsh-BAMG. Cost: about 5 seconds of compute per run.

Also free, and run in the same sitting:
- **One non-commensurate cell** (8.5 um, pitch/23.7) at the reference window. Both cells ever run
  (7.7408 = pitch/26 and 15.48 = pitch/13) were commensurate, so the commensurability lever is
  **untested**, and the planner's own result (identical wall positions to 0.01 um at both) points at
  the **snap**, not commensurability, setting the width. This is what decides whether `base_cell`
  must be constrained to the pitch at all.

### 1.1 snappyHexMesh, in detail

**Reference harness.** `devtools/semiconductor/bodyfit_probe.sh`, writing `system/blockMeshDict`,
`system/snappyHexMeshDict`, `system/surfaceFeatureExtractDict` (`includedAngle 150`, the value
`snappy_multiregion/multiregion_runner.py:configure_mesh` already uses), and
controlDict/fvSchemes/fvSolution verbatim from `snappy_multiregion/case_scaffold.py:write_case_skeleton`.
Note its `writeFormat ascii`: a binary polyMesh is unreadable to the boundary index and the viewer.

Run as:

```
docker run --rm -u 1000:1000 -v <case>:/case -w /case --entrypoint bash \
  us-central1-docker.pkg.dev/hexera-dev/mesh/mesh:semi-60c50209-20261125-0054 \
  -lc "source /usr/lib/openfoam/openfoam2412/etc/bashrc; blockMesh; surfaceFeatureExtract; snappyHexMesh -overwrite"
```

`-u 1000:1000` is **not optional**. The image runs as uid 1000 and a root-owned case refuses every
log write.

Reference window, 4 channel pitches in x starting on a measured channel wall:
x 0.01995333..0.020758368, y 0.021550..0.023160080, z 0.040400..0.041205038 m.

**The configurations, measured.**

| Config | Background cell | Across | Cells (window) | Time | Max aspect | Max non-orth | Avg non-orth | Max skew | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| A, isotropic L3 | 7.7408 um cubic | 12.95 | 2,249,728 | 324.0 s | 2.38 | 48.50 | **0.661502** | 1.00 | Mesh OK |
| B, anisotropic | 7.74 x 115.0 x 100.63 um | 12.95 | **11,648** | 4.89 s | 57.65 | 65.61 | **19.67** | 4.14 | 1 check failed, 2 skew faces of 37,344 |
| L2 isotropic | 15.48 um | 6.46 | 281,216 | 36.2 s | | | | | clean |
| L1 isotropic | 30.96 um | 3.23 | 35,152 | 7.44 s | | | | | **25 illegal faces** |

**Extrapolated to the fin field** (window footprint 0.6481 mm2, fin field 2886 mm2, factor 4453):

| Config | Fin-band cells |
|---|---|
| A isotropic L3, 12.95 across | **10.0e9. Dead** |
| L2, 6.46 across | 1.25e9. Dead |
| L1, 3.23 across | 157M, but 25 illegal faces |
| **B anisotropic, 12.95 across** | **51.9M** |

51.9M is a **fluid-band floor with zero bulk metal**, and the 80-130M in `BODY_FITTED_PLAN.md`
section 2 is a whole-mesh estimate of ours, not the customer's number. Do not compare them. The
research's own anisotropic whole-mesh figure is **169.3M** (`RESEARCH_BOUNDARY_LAYERS.md:634`).

**The traps, every one measured.**

- **`minVol 1e-13` silently zeroes everything.** The shipped
  `/usr/lib/openfoam/openfoam2412/etc/caseDicts/meshQualityDict` carries `minVol 1e-13`, it is an
  **absolute** face-pyramid volume, and a 7.74 um cube's pyramids are 7.7e-17 m3, **1,300x below
  it**. So every face of a perfect mesh is illegal and layers go to 0% at **exit code 0**. Set
  `minVol 1e-20`. Do NOT also clear `minTetQuality`: it is volume over length cubed, dimensionless
  and scale-invariant, so 1e-15 was never the blocker and clearing it only disables inverted-cell
  detection. `snappy/snappy_runner.py:layer_min_vol` already computes the scale-aware bar correctly
  and the multiregion renderer does not call it. That is a real repo bug.
- **Pre-split layers fail silently on this geometry.** `addLayers true` with
  `layers { coolant_to_metal { nSurfaceLayers 3; } }` on the faceZone reported
  `Layers added in = 0.61 s` and `Finished meshing without any errors` while cells went
  281,216 -> 281,216. **Zero cells added, exit 0, no error.** Gate on
  `Layer mesh : cells:N` strictly greater than `Snapped mesh : cells:M`, never on the exit code.
- **`Detected 0 illegal faces` is a false signal.** That string appears once at line 780 of
  `/tmp/snapL1/log.snappy`, in the run that ends at line 3136 with
  `Finished meshing with 25 illegal faces`. Only the final `Finished meshing ...` line carries the
  verdict and the count.
- **The `names 2 ( coolant metal )` header in `cellZones` is correct even when both zones are
  empty.** Read the per-zone `cellLabels List<label> N` counts, not the header. That trap cost one
  wrong read during planning.
- **Naming the region's own side patches at `nSurfaceLayers 0`** measured 93.1% coverage with 92
  polyhedra and non-orthogonality 62.09. Saying nothing about them gave **100% and all-hex**. Leave
  ports and outer walls unnamed.
- **`nLayerIter 10; nRelaxedIter 3`**, not the shipped 50/20. Measured 11.0x faster with slightly
  BETTER coverage, 90.71% vs 89.77%, on the full part.
- **Parallel snappy may not be usable at all.** `RESEARCH_BOUNDARY_LAYERS.md:977`: it aborts in
  `fvMeshDistribute::findNonEmptyPatch` on a region whose only patches are mapped or coupled, which
  is exactly the enclosed chip region; and `:984`: `reconstructParMesh -overwrite` returns exit 1 in
  this build. So 6.05 h serial for the band is the only honest figure. "25 min on 16 ranks" is
  unsupported.

**The open blocker: the cellZone split.** Every run so far put **all** cells into ONE region.
OpenFOAM prints the cause: `For cellZone coolant found point (...) in global region 0 out of 1
regions.` The window is a box cut out of the middle of the plate, so the coolant surface is **open**
at the window faces and no inside/outside test can separate it. `Selected for keeping : 11648 cells`
(nothing removed) proves snappy never formed a closed barrier.

**Test the free fix before doing any CAD work.** Run the repo's own
`render_refinement_surfaces` form (per-surface `cellZone`/`faceZone`/`cellZoneInside inside`, ONE
`locationInMesh` outside every region) feeding the **full already-watertight surfaces**:

| Surface | Measured |
|---|---|
| `/home/rehaan/corintis_fitted/fluid.stl` | 52,334 tris, 24,723 unique points, **edges_once 0, edges_twice 78,501, edges_other 0**, volume 5.3637e-5 m3 (research 5.34194e-5, 0.4% apart), bbox 170.2 x 37.1 x 97.0 mm from y=21.60 mm |
| `/home/rehaan/clean_stl/clean_block.stl` | 27,696 tris, watertight, 177.5 x 41.8 x 101.0 mm, 2.763643e-4 m3, **bottom face at y = 20.1 mm** |
| metal = block minus coolant | 2.22727e-4 m3 against research 2.22054e-4 |

Both are already closed, so the inside test has a barrier with **no boolean at all**. If that
passes, the boolean sub-volume work is optional and the route's only blocker clears in minutes.

**Conformality, for free.** y = 20.1 mm is exactly the bottom face of `clean_block.stl`. Choose the
blockMesh y origin and division so 0.0201 falls on a cell face at every refinement level, and
snappy snaps nothing there: the two regions share faces by construction. Mesh plate and chip as ONE
snappy run with three cellZones and let `splitMeshRegions -cellZones` cut them apart. Meshing them
separately and matching afterwards is the AMI route, already measured at **+34% / -40% local flux
error over 21,708,529 matched faces** and refused.

Verify conformality properly: `multiregion_runner.py:check_interfaces` compares
`_parse_boundary_nfaces` and `snappy_multiregion/gates.py:_gate_interfaces_conformal` refuses on a
mismatch, but **equal face counts prove nothing**, they stay equal while geometry drifts. Add an
order-sensitive md5 over the patch-face point coordinates on each side plus an independent area
integral. Bar: identical face count and area equal to better than **2.5e-7%**, which is what was
measured surviving a layer pass. Note which side `splitMeshRegions` names first: the delivered
sidecar types the fluid side `mappedWall`, and a name mismatch has already refused a perfect 279.3M
mesh once. The layer patch is **`coolant_to_metal`**, from `multiregion_runner.py:263
interface_name(a, b) -> f"{a}_to_{b}"`, not `fluid_to_solid`.

**The body-fitted gate: two metrics, and not the one originally proposed.**

- **GATE 1, POSITION, primary.** Take the faceZone sidewall faces (abs(n.X) within 1 deg), cluster
  their centroid x, compare each cluster to the CAD wall positions from the chord scan. CAD walls at
  y = 22.3 mm, z = 40.4 mm: 19852.07, 19953.33, 20052.99, 20154.38, 20254.59, 20355.84, 20455.82,
  20556.89, 20657.11, 20758.36, 20857.89, 20959.41 um. **Threshold: every cluster within 1.0 um**
  (0.25 um is already achieved), and the width distribution unimodal with CV within 2x the CAD's
  measured 0.89%, against cfMesh's trimodal 88/110/132 um.
- **GATE 2, ANGLE, secondary, referenced to the CAD not to the axes.** Off-axis area share in the
  fin band **>= 8%**, against the CAD's measured 9.8349% and cfMesh's 0.0000%.

Implement both as `devtools/semiconductor/bodyfit.py` reading the sidecar format directly (meta.json
+ points.f32 + sizes.u8 + conn.u32, Newell normal per face, area-weighted) so it runs on a delivered
mesh and a probe alike. The 16.6M-face delivered wall reads in **5.6 s**.

**The resolution floor, as a preflight refusal.** The snap degrades below about 4 cells across (L1:
25 illegal faces) and is clean at and above about 6.5 (L2). Meanwhile
`cfmesh_conjugate/budget.py:CELLS_ACROSS_BY_FIDELITY` sizes from 4-8 with `FLOOR_CELLS_ACROSS = 4`,
right on the edge, while `passage.py:PASSAGE_CELLS_ACROSS = 13` and `PASSAGE_FLOOR_CELLS = 12` sit
safely above it. So: before any full run, run the 4-pitch window at the planned cell and **refuse**
on any illegal face at exit. Wire it into `engines/preflight.py`, not into a devtools script, so a
bad base cell is caught by the engine and not by whoever remembers.

### 1.2 Gmsh 2.5D swept, re-pointed

**The proven recipe is refuted on this part and that has to be written down first.** The two-sided
2D `BoundaryLayer` field fails `Edge not recovered` in all **9** configurations tried: hfar
0.20/0.040/0.030, Thickness 0.030/0.020/0.012/0.008/0.004, `Mesh.Algorithm` 5 and 6,
`MeshSizeExtendFromBoundary` 0 and 1, `FanPointsList` present and absent, two-material and
coolant-only. `RESEARCH_BOUNDARY_LAYERS.md` section 10 lines 719-784 says the opposite and needs a
dated correction note. Reproduce with `/home/rehaan/real_mesh.py` and `/home/rehaan/coolonly.py`.
Section 9 risk 2 ("Extrapolation") is no longer a risk, it is a measured failure.

Also correct `:719`, which reads "prismatic in **z** (vertical walls, constant 1500.0 um depth)".
Every measurement says the sweep axis is **Y**, and the `Extrude` direction would be written off
that line.

**What replaces it: the anisotropic metric field.** `AttractorAnisoCurve` with `CurvesList` = all
7814 coolant boundary curves. The **only** size options it accepts are `lMinNormal`, `lMinTangent`,
`lMaxNormal`, `lMaxTangent`, `dMin`, `dMax`, `Sampling`. `Lcmin`, `lcmin`, `Lcmax`, `lcmax`,
`SizesNormal`, `SizesTangent` are **silently rejected**. Then `setAsBackgroundMesh`,
`Mesh.Algorithm 7` (BAMG), `MeshSizeFromPoints 0`, `MeshSizeFromCurvature 0`,
`MeshSizeExtendFromBoundary 0`.

Measured at lMinNormal 0.0067 / lMinTangent 0.040 / lMaxNormal 0.040 / lMaxTangent 0.20 / dMin
0.005 / dMax 0.050 / Sampling 20: **729,387 2D cells, 316.6 s, 0.78 GB, p5 edge 0.01496 mm,
anisotropy p95/p5 = 10.99, 6.72 cells across.** The requested 0.0067 came out as 0.01496, so sweep
lMinNormal down (0.0030, 0.0020) and Sampling up (20, 50, 100).

**GATE:** p5 edge <= 0.0084 mm (>= 12 across) and >= 0.0067 mm (<= 15 across), anisotropy p95/p5
>= 5, 2D cell count and peak RSS recorded. **If 12 across cannot be reached under 4M 2D coolant
cells, 1.2 FAILS and the route is snappy.**

**The Y-stack, pinned.** Run `/home/rehaan/ystack.py` and `/home/rehaan/sect3.py` with the repo
venv. Bisect each break to 1e-4 mm the way 21.610178 was bisected.

| Band | y, mm | Section |
|---|---|---|
| solid 0, plain slab | 20.110 .. 21.6102 | 10 edges |
| **FIN FIELD** | **21.610178 .. 23.110178** (1.500 mm) | **7810 edges, 13377.5104 mm. Metal 2744.4836 mm2, coolant 720.5164 mm2, footprint 3465.0000 mm2** |
| lid fillet | 23.110 .. 23.335 | |
| lid prismatic | 23.335 .. 23.935 | 42 edges |
| lid fillet | 23.935 .. 24.110 | |
| manifold A | 24.110 .. ~26.11 | 40 edges |
| manifold B | ~26.11 .. ~28.11 | 54 edges |
| manifold serpentine | ~28.11 .. 33.446 | 299 edges |
| top fillet | 33.446 .. 34.896 | |
| top prismatic | 34.896 .. 38.296 | 26 edges |
| top | 38.396 .. 40.496 | |

The coolant section is **3 faces, not 1**: 717.884 mm2 plus two islands totalling 2.632 mm2. Decide
in writing what happens to the islands. The fillet bands (0.175 to 2.1 mm) cannot be swept: decide
and write down whether each is extruded coarsely, approximated, or carried by a different method.

**The section extractor, as a module.** Promote `/home/rehaan/real_section.py` into
`engines/<new>/section.py`. `STEPControl_Reader` (11 s), walk `TopAbs_SOLID` (6 solids), build the
footprint face from `BRepBuilderAPI_MakePolygon` + `BRepBuilderAPI_MakeFace` at the band mid-plane.
**Never** from `BRepBuilderAPI_MakeFace(pln, umin, umax, vmin, vmax)`: its u,v are plane-local and it
silently gave a wrong rectangle. Then `BRepAlgoAPI_Common(plate, foot)` for metal,
`BRepAlgoAPI_Cut(foot, plate)` for coolant, `BRepTools.Write_s` a compound. Reproduces metal 717
faces / 2744.4836 mm2, coolant 3 faces / 720.5164 mm2, sum exactly 3465.0000 mm2, 11.3 MB BREP,
under 45 s.

**The one in-plane mesh, undecided and it is the budget.** The in-plane topology changes at every
band, so the stack cannot share one section per band and cannot be conformal across bands with
different sections. The planner's answer was to imprint ALL band cross-sections onto one plane with
`occ.fragment` and extrude that single overlay through the whole stack. The critic measured the
problem: that carries 8 um in-plane cells through the **19.4 mm of plate above the fin band** and
blows the budget on the upper bands alone. **Cost both in the same table** (single overlay vs fine
only under the fin footprint and coarse elsewhere) and choose in writing. There is currently **no
supported size estimate for this route**, because 80-130M came from the BL recipe that is refuted.

**Extrude and name, the proven half.** `occ.extrude(surfaces, 0, DEPTH, 0, numElements=[1]*NZ,
heights=cumulative_fractions, recombine=True)`. The axis is **+Y with DEPTH 1.5000**, not Z as in
the proof. `addPhysicalGroup(3, ...)` per region and `addPhysicalGroup(2, ...)` for **every**
boundary patch. `Mesh.MshFileVersion 2.2`, `Mesh.Binary 0`, `Mesh.SaveAll 0`. Reference
`/home/rehaan/chain25.py`. The probe left **43,216 faces in `defaultFaces`** because they were not
named, and a wrong or missing patch name has already refused a finished 279M mesh.

**The ports are in no band, no extractor and no patch check, and they are requirements of record.**
`port_a` is the OUTLET and `port_b` the INLET; they sit at y 33.942..67.320, outside the fin
footprint. Add them to the band table and the naming step.

**Convert and split, proven end to end.** In the mesh image, source
`/usr/lib/openfoam/openfoam2412/etc/bashrc` first (OpenFOAM 2412, label=32, tools are not on PATH
until sourced), then `gmshToFoam <file>.msh` and `splitMeshRegions -cellZonesOnly -overwrite`.
**`-cellZonesOnly`, NOT `-cellZones`:** with `-cellZones` the measured result was **11 regions named
domain0..domain10**, because it also splits on connectivity and then abandons the zone names. With
`-cellZonesOnly`, exactly 2 regions named `coolant` and `metal` from the Physical Volumes. There is
no `/usr/bin/time` in the image; wrap with `/home/rehaan/bf_probe/runstage.py`
(`resource.getrusage(RUSAGE_CHILDREN)`). Measured at 8M cells: coolant 3,807,300 + metal 4,221,476
= 8,028,776, exactly the gmsh total, interface 14,000 faces each side at 271k scale.

**The chip, without a second mesher.** Do not mesh it separately. Extend the same stack **downward**
below y = 20.110 with the chip footprint imprinted into the overlay, give the chip its own Physical
Volume, and let `splitMeshRegions -cellZonesOnly` produce `constant/chip/polyMesh`. Regions from
`splitMeshRegions` **are** independent polyMesh directories coupled by matched-face interface
patches, which is literally "meshed separately, conformal at the interface".

---

## 4. Phase 2: build the engine

### What is new, and it is only three things

Almost everything that cost the last months is route-independent and gets reused unchanged: the
gate machinery, the manifest writer, the port-area check, the boundary index and per-face quality,
the review cuts and picture bars, the bundle builder, the reviewer, the delivery path, the ECXML
reader, `case_contract`, `port_binding`, `declared_boundary`, `quality_criteria`,
`openfoam_criteria`.

Genuinely new:
1. **Sizing and plan for a body-fitted route.** `cfmesh_conjugate/budget.py` is octree arithmetic
   and does not transfer. Its `PEAK_BYTES_PER_CELL = 748.1` is cfMesh's, not this route's.
2. **The mesher driver** plus its MSH2 -> `gmshToFoam` conversion stage (gmsh route) or the
   anisotropic background + snap + split stage (snappy route).
3. **A three-region delivery** that today's one-case/three-region `Deliverable` can mostly already
   express, given D2.

### The mechanics, exactly

A new engine is `src/meshpipeline/engines/<name>/` that the registry auto-discovers the moment it
contains `spec.py` with a module-level `SPEC: EngineSpec` whose `SPEC.name` **equals the folder
name** (`registry._discover`, registry.py:18, raises `RuntimeError` otherwise), plus `adapter.py`
with a class `ENGINE`, plus one row in `dispatch.engine_runners()` (dispatch.py:130).

**Build order: everything BEFORE `spec.py`.** `spec.py` is what trips five roster tests at once, so
it lands last, in one registration commit.

### Order of work

| # | Step | DONE WHEN |
|---|---|---|
| P2.-1 | Prove `gmshToFoam` is in the image: `source $OPENFOAM_BASHRC && command -v gmshToFoam` | A path prints. The whole gmsh route is void otherwise |
| P2.0a | **Case layout, per D2.** Name it in `plan.py` | `manifest._patch_face_counts(ws)`, `bundled_delivery.cells_in_archive(names, prefix)` and `gates.meshed_regions(ws)` each return NON-EMPTY on a hand-written fixture of the chosen layout |
| P2.0b | **Capture the real test baseline into a file before the first edit**, in a clean worktree with no `.env` | `/tmp/baseline.txt` exists and its counts are quoted in every later DONE-WHEN instead of "~20" |
| P2.1-5 | The mesher driver, section extractor, sizing module, gates | Each has its own unit test and the baseline is unchanged |
| P2.6b | Author `_target_obligations(manifest, engine_params, purpose)` and its own `_region_names(manifest)`, copied from `cfmesh_conjugate/spec.py:84` and `:216`. **Nothing in `base.py` supplies either**, and the review-obligation claim rests on `base._region_names`, which reads intake geometry and not the manifest at all | `eligibility.missing_target_obligations` is empty against a manifest with three region rows, and `TargetObligation.exact_ids` names all three |
| P2.9a | Decide `_OPENFOAM_ENGINES` membership (dispatch.py:15) explicitly: leave it OUT, the snapgrid precedent, and say why, or add `<name>/foam_exec.py` | `dispatch.run_engine_local(ws, engine='<name>', timeout=1)` returns a dict rather than raising `ModuleNotFoundError` |
| P2.9b | **DELETE** the `case_contract._READERS`/`_AUTHOR` edit and record why in the module header, beside the existing sentence about split-after-meshing engines | `read_case_boundary(ws, '<name>')` returns None |
| P2.9c | Resolve `DeliveredMesh.cells` for a prism mesh. `cells='hex-dominant'` is a **false declaration** and the fallback ladder acts on it. Either add a third `CELL_KINDS` entry and audit `engine_fallback.py:584,609,1187,1207`, or declare an existing kind with a written justification | `engine_fallback` offers or refuses the new engine correctly in a unit test against `cfmesh_conjugate` as the approved engine |
| P2.9d | Author the full `RunPolicy` (nine fields) and the `engine_contract_keys.json` row **last**, after the gate set is frozen | `tests/unit/engines/test_engine_contract_authorities.py` passes without editing any other engine's row |
| P2.9e | Update **every** exact-set roster assertion in ONE commit, eight-plus files, not two | `pytest tests/unit -p no:randomly -q` returns to the P2.0b baseline |
| P2.9f | Resolve the registration deadlock: registering breaks `test_two_state_contract.py` because no delivery evidence exists yet. Either land `spec.py` with a provisional `validation_evidence.json` row and xfail the roster tests for exactly one commit, or run the first delivery with the spec present so `_engine_serves_region_slices` and `_deliverable_marker_exists` see a registered engine | The first real delivery's manifest carries a non-empty `inspection_regions` and the reviewer reaches a verdict |

### If snappy wins: three edits and one replacement, not a rewrite

`snappy_multiregion` already has `adapter.py` (a class `ENGINE` with `name`,
`run_cartesian_mesh`, `check_solvability`, `check_domain_extents` and a `__getattr__` forwarding to
the runner), `spec.py`, and `native.py:NATIVE_STAGES` (the literal sequence: `blockMesh`,
`surfaceFeatureExtract`, `snappyHexMesh -overwrite`, `topoSet -dict system/topoSetDict.zoned`,
`subsetMesh zoned -overwrite -patch exterior`, `splitMeshRegions -cellZones -overwrite`).

| Change | From | To | Why |
|---|---|---|---|
| `render_snappy_multiregion_dict` minVol | hard-coded `1e-13` | the scale-aware bar `snappy_runner.py:layer_min_vol` already computes | 1,300x above a 7.74 um cell's pyramid volume, silently zeroes layers at exit 0 |
| `maxThicknessToMedialRatio` | 0.3 | **0.6** | the difference between a 15.11 um and a 22 um stack per side in this channel |
| `nLayerIter` / `nRelaxedIter` | 50 / 20 | **10 / 3** | 11.0x faster with better coverage, measured |
| `multiregion_runner.py:background_box` | rounds divisions per axis independently | pad chosen so the padded extent is an integer number of cells on each axis | measured 7.855 x 7.9925 x 7.751 um at level 10, three different wall cells on three axes |
| `configure_mesh` base cell | `diag / BACKGROUND_DIVISIONS (40.0)` = 5.214 mm on a 208.6 mm diagonal, so 10.18 or 5.09 um at any level | **an input** | 5.214 mm / 2^L is never the commensurate 7.7408 um |

### The host, which does not currently exist

Sized from D4. `mesh-bench` is gone. Before Phase 2 produces anything deliverable:

| Target cells | `gmshToFoam` RSS at 970 B/cell | Needs |
|---|---|---|
| 15M | 14.6 GB | this laptop, at the edge |
| 51.9M | 50.3 GB | a VM |
| 130M | **126 GB** | a VM, and the conversion is serial so it is one big box, not many |

Also re-run the three-point RSS ladder **on the target box** and re-pin the constants there before
the real run. And raise WSL memory in `.wslconfig` today rather than treating 15.4 GB as hardware.

---

## 5. Phase 3: the acceptance test

Their bar, and the one thing we have never built. **Most of the case already exists.**

`cfmesh_conjugate/solver_case.py` (317 lines) writes a complete `chtMultiRegionFoam` case with every
physical number deliberately left as `<<HEXERA_FILL_THIS_IN>>`. The mesh image sitting locally
carries OpenFOAM v2412 with both `chtMultiRegionFoam` and the **steady** `chtMultiRegionSimpleFoam`,
plus `-dry-run`, `foamLog`, `subsetMesh` and `createPatch`. Confirmed present:
`decomposePar -allRegions`, `createPatch -allRegions/-regions`, `subsetMesh -region/-patch/-patches`,
and `writeResidualFields` **does** exist in v2412 (`strings` on `libutilityFunctionObjects.so`
carries both `writeResidualFields` and `Foam::functionObjects::solverInfo::createResidualField`).
`gnuplot` and the tutorials are absent.

### Four measured defects in that writer, to close first

| Defect | Measured |
|---|---|
| Knows two regions | The delivered mesh has three |
| Gravity on the wrong axis | `g = (0 0 -9.81)`. This part's normal is **Y** |
| Transient against steady | Scaffold root scheme is `steadyState`, per-region is Euler/PIMPLE |
| `nNonOrthogonalCorrectors 0` | In both writers, against a measured max non-orthogonality of **79.1055** |

The case is also **missing two startup-required dictionaries plus a pressure reference**, so even
Tier 0's own DONE-WHEN is unreachable as the steps were first written. `scan_case_dicts` walks only
`system/` and `constant/`.

### The ladder, and the thing that makes it answer the right question

| Tier | Mesh | Purpose |
|---|---|---|
| 1 | `t3work/B4`, 1,902,464 cells, 5 regions, Mesh OK | Does our setup converge at all |
| 2 | A `subsetMesh` section of the real body-fitted mesh | Does the real mesh converge |

Run both with a **byte-identical physics set**, so a Tier-1 pass with a Tier-2 fail isolates the
fault to the mesh and a Tier-1 fail isolates it to us. That identity is what makes "mesh problem vs
setup problem" answerable instead of arguable.

**The critic found the keystone cracked:** byte-identical does not survive B4's actual region and
patch names. Fix that before the ladder means anything, by renaming on one side or by templating the
names out of the physics set.

**And it needs a heat load, which the file does not have (D5).** The acceptance test is a converging
conjugate run and a conjugate run needs a boundary condition. Do not guess a power. Ask, and in the
meantime run the ladder on a stated load with its provenance written next to it.

---

## 6. Phase 4: delivery

- Three region directories, conformal at the chip interface, in one root case.
- Viewer and report rebuilt on the numbers that now matter: wall position against CAD, width
  distribution, chord-scan count across.
- The deck's "four cells span a 101 um passage" line is already gone. She rejected that number by
  name.
- The handover carries the chip region table with declared k tensors and the explicit sentence that
  the mesh does not encode orthotropic conductivity.

---

## 7. Measured constants: the one table everything sizes from

| Quantity | Value | Where measured |
|---|---|---|
| Fin band | y **21.610178 .. 23.110178** mm, 1.500 mm | STEP sections, bisected |
| Band section | 7810 edges, 13377.5104 mm | `BRepAlgoAPI_Section` |
| Band areas | metal 2744.4836 mm2, coolant 720.5164 mm2, footprint 3465.0000 mm2 | same |
| Coolant section | **3 faces**: 717.884 + 2.632 mm2 (two islands) | same |
| Channel width | median **100.601 um**, CV 9.54% | chord scan, delivered |
| Channel pitch | 201.26 um | wall-position clusters |
| Fin width | 101.3 um | same |
| Taper | **0.000 deg**, bar 0.147 deg | two instruments |
| Fin field footprint | 57.71 x 50.01 mm = 2886 mm2 | centroid histogram |
| Off-axis band wall area | **9.8349%**, clustered 22.93-24.75 deg | CAD, 26,514 tris |
| Delivered cells across, thin | median **3.9988**, 3.51% at only 3 | `chan_quant.py` |
| Delivered fine cell | **25.1578 um** (dx 25.0, dz 25.0, dy 75.0, scaleY 3) | densest plane |
| Delivered wall, within 0.5 deg | **98.9574%** whole, **100.0000%** fin band | sidecar, 16,619,777 faces |
| Delivered width modes | 88.014 (36.1%) / 110.017 (52.7%) / 132.021 um (6.4%) | chord scan |
| snappy snap accuracy | **0.24 um** against a 7.74 um cell | probe |
| snappy clean floor | >= ~6.5 across. 3.23 across gives 25 illegal faces | L1/L2/L3 ladder |
| gmsh RSS | **0.34 kB/cell**, flat | 2.68M / 8.03M / 16.09M |
| gmsh time | N^1.37 | same three |
| MSH2 ASCII | 100-117 B per 3D cell | same |
| `gmshToFoam` RSS | **970 B/cell**, serial | 7.43 GB at 8,028,776 cells, 52.22 s |
| `splitMeshRegions` RSS | 677 B/cell | 5.44 GB, 43.37 s |
| Coolant volume | 5.3637e-5 m3 | `fluid.stl`, watertight |
| Plate block | 177.5 x 41.84 x 101.0 mm | `DEVLOG.md:2187` |
| Chip footprint | **70.0 x 78.6 mm** per `chip.ecxml`, vs 49.8 x 54.8 in the plan. **UNRESOLVED** | `solid3dBlock` size |
| Chip interface plane | y = 20.1 mm, exactly `clean_block.stl` bottom face | bbox |

---

## 8. Refuted. Do not retry

| Claim | Refuted by |
|---|---|
| The 2D `BoundaryLayer` field recipe transfers to this part | `Edge not recovered`, 9 configurations, including coolant-only with a single field |
| Isotropic snappy at 12-15 across is affordable | **10.0e9 cells** for the fin band |
| 92.84% of the delivered wall is within half a degree of an axis | Measured 98.9574%. Nothing in the repo computes 92.84% |
| The angle metric can gate body-fittedness | The CAD itself is 90.1651% in that band and a staircase is 100%. It would pass cfMesh |
| `Detected 0 illegal faces` means the run was clean | Appears once in the run that ends with 25 illegal faces |
| Exit code 0 means layers were added | 281,216 -> 281,216 cells, exit 0, no error |
| `names 2 ( coolant metal )` means two zones exist | Header is correct while both zones are empty |
| Equal interface face counts prove conformality | They stay equal while geometry drifts |
| `minTetQuality` was the layer blocker | Dimensionless and scale-invariant. `minVol` is the absolute one |
| Non-conformal AMI matching is good enough | +34% / -40% local flux error over 21,708,529 faces |
| `-cellZones` keeps the Physical Volume names | 11 regions named domain0..domain10 |
| "The 25 heat sources are the operating case, not placeholders" | 44 `powerDissipation` elements, all 0 W |
| The channels taper, per the patent | Zero, two instruments |
| `prismatic_axis` can see a 1 deg taper | It is an area-weighted cap-fraction statistic on a tessellation. It is the product gate, never the evidence |
| 51.9M is "inside the customer's 80-130M" | 51.9 < 80, and 80-130M is our own whole-mesh estimate, not theirs, and 51.9M is a fluid floor with no bulk metal |
| Parallel snappy will give 16x | Aborts in `fvMeshDistribute::findNonEmptyPatch` on mapped-only regions; `reconstructParMesh -overwrite` exits 1 in this build |
| Commensurability sets the channel width | Both cells ever run were commensurate, and the wall positions are identical to 0.01 um. The SNAP sets it. Untested either way |

---

## 9. Open questions for Corintis

Ordered by what they block.

1. **The power map.** The ECXML carries the 25 source footprints with **0 W** on each, and the root
   element is named `dfsi_units W_m2`. Where is the power map and in what units. **Blocks Phase 3.**
2. **The bonded interface.** `chip.ecxml` says the chip is 70.0 x 78.6 mm. Our requirements say the
   bonded interface is 49.8 x 54.8 mm. Which is the interface. **Blocks Phase 1.1 S9 and Phase 2.**
3. Flow rate and coolant composition. Asked on 30 Nov, not answered. Laminar is confirmed, the rate
   is not.

---

## 10. Risks, re-ranked after measurement

| Was | Now |
|---|---|
| 1. The channels taper | **Struck. Measured zero** |
| 2. Extrapolation of the swept proof | **Promoted to a measured failure.** The BL field does not work on this part at all |
| 3. `gmshToFoam` throughput | **Promoted to #1, and it is RAM not time.** 970 B/cell, serial, and no machine currently exists that can convert the deliverable |
| 4. We have never run a CHT case | **#2, and worse than thought.** The writer has four defects, two missing dictionaries, no pressure reference, and the file has no heat load |
| 5. snappy on 100 um channels | **Partly struck for quality, replaced by a sharper one.** The snap is excellent (0.24 um). The risk is that its anisotropy is **axis-locked** and 9.49% of the band is at 23 deg |
| new | **#3: no supported size estimate for the gmsh route.** 80-130M came from the refuted recipe |
| new | **#4: the chip interface area is 2.02x uncertain** |
