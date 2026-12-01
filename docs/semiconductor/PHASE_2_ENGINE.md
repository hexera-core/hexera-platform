# Phase 2: the bodyfit engine

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.
>
> **Plate cell count corrected again, later the same day.** The audit left it on the uniform-background arithmetic. The chain builds a block stack, so the plate is **67,845,128** cells and **109.2 GB** at 1,610 B/cell, and the open "53M or 68M" question closes on one number. Corrected in place in "What unblocks the first delivery", with the working in [COMMENSURABILITY.md](COMMENSURABILITY.md), "The plate is 67.9M cells". The cell counts in "The angled segments" are relative comparisons between recipes priced on the uniform background: they are labelled as such rather than re-priced.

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

2026-11-30. `src/meshpipeline/engines/bodyfit/`.

## What is built, and what it has been proven on

| Module | What it owns | Proven by |
|---|---|---|
| `plan.py` | the background cell, the per-axis refinement ladder, the cell budget, and four refusals (memory, resolution, depth planes, grid fit) | prices the mesh the chain BUILDS, which is a block stack: **67,845,128** cells on 358 x 100 x 251, at **12.99** across, off the DELIVERED cell. The uniform-background arithmetic on the same plate is 52,950,580 and no mesh on this route has it. 14 tests, plus 17 on the delivered cell and the exact fine-box count, plus 15 on the stack price |
| `dicts.py` | every dictionary, with each non-default value justified where it is written | the chain it writes meshes the real coolant surface. 18 tests, with the five silent traps pinned |
| `native.py` | the stage order, and the one line in each log that is a verdict | fed the shapes of the real failing logs, including the one where `Detected 0 illegal faces` and `with 25 illegal faces` are both present |
| `measure.py` | the chord scan, the width modes, the exact point-to-surface distance, conformality | reads **13.001** across and **0.4 nanometres** position error on the engine's own mesh. 10 tests |
| `gates.py` | the four decisions, and the refuted fifth recorded in place | passes the real snapped numbers, fails the real quantised ones, 15 tests |

**End to end on the real part**, driven from the modules by
`devtools/semiconductor/bodyfit_run.py`:

```
14 stages: blockMesh -> topoSet1 -> refine1 -> ... -> refine4
           -> surfaceFeatureExtract -> snappyHexMesh
           -> complement -> splitMeshRegions -> checkMesh

snap       finished, 0 illegal, 10,752 cells
zones      fluid 5,376, solid 5,376
split      regions=2
checkMesh  10,752 cells, 100% hexahedra, 0 polyhedra, Mesh OK
           average non-orthogonality 9.38, max skewness 3.61
POSITION   784 faces, area-weighted 0.0004 um, p99 0.0235, max 0.0705
           ^ SIDEWALLS ONLY: this patch has 0% of its area normal to y, so the channel
             floor and ceiling are not in it. A three-region mesh that CONTAINS the floor
             measures 0.118 um area-weighted with a p99 of 3.1 um
ACROSS     7 walls, median 100.6401 um, CV 0.5739%, ONE population, 13.001 across
ANGLE      N/A, correctly: the CAD in this window is 0.0000% off-axis
CONFORMAL  784 faces each side, areas equal to 1.203e-15, hashes identical
ROSTER     PASS
```

---

## The layout decision, and why it is a test

`CASE_LAYOUT = "constant/<region>/polyMesh"`, under ONE case root.

The tempting reading of "meshed separately, conformal at the interface" is two case directories,
`plate/` and `chip/`. It is wrong twice.

1. `splitMeshRegions` already gives them exactly that: independent `polyMesh` directories coupled by
   interface patches with matched faces, conformal by construction rather than matched afterwards.
2. Three readers that have nothing to do with which mesher ran all glob `constant/*/polyMesh/...`
   at the WORKSPACE ROOT: `manifest._patch_face_counts`,
   `bundled_delivery.cells_in_archive` and `cfmesh_conjugate.gates.meshed_regions`. On any other
   layout every one of them answers **EMPTY**, and none of them raises. So the manifest ships with
   no patch counts, the bundle claims no cells and the gate sees no meshed region, with nothing
   anywhere saying so.

`tests/unit/engines/test_three_regions_live_under_one_case_root.py` holds all three answering on
the chosen layout, and holds all three answering empty on the other one.

---

## The test baseline, as a file rather than a recollection

`docs/semiconductor/TEST_BASELINE.txt`, captured at commit `a5ed93ab` in a git worktree carrying
no `.env` - a real `.env` makes about 172 local tests fail that pass in CI, so a baseline taken in
the working tree is not one.

```
tests/unit/engines tests/unit/render tests/unit/pipeline
  1 failed, 5764 passed, 47 skipped, 248 warnings in 733.86s
```

The one failure is pre-existing:
`tests/unit/engines/test_case_contract_preflight.py::test_the_composition_root_installs_the_pre_flight`.

Every later claim about this suite is measured against those three numbers.

---

## Registration is DEFERRED, and the repo's own contract is why

The engine is not in `registry.ENGINE_CATALOG`, has no `spec.py`, and no row in
`dispatch.engine_runners()`. That is deliberate.

`EngineSpec` states the rule in its own comments:

> a capability either appears in `capabilities` - meaning it is production-supported, T5-backed,
> artifact-reconciled and selectable - or it does not exist as a capability and admission rejects
> the request. There is no experimental / wrapper-supported / hidden middle state; unfinished work
> lives on a development branch or in roadmap prose, never in this registry.

This engine has never delivered a mesh, there is no machine that can run it at full scale, and the
chip interface extent is 2.02x uncertain. Registering it would put a row in the catalog that the
contract forbids, and `registry._discover` correctly cannot see a package without `spec.py`, so the
package sits here without being offered to anyone. `test_the_catalog_and_the_shipped_bundles_agree`
filters on `(p / "spec.py").exists()` and is unaffected.

**What registration then costs, when it is earned** - measured by reading the roster, not guessed:

| Edit | Where |
|---|---|
| `spec.py` with `SPEC.name == "bodyfit"`, declaring `gates`, `criteria` and `review_rubric` | `registry._discover` raises if the name and the folder disagree; `test_engine_runtime_contract` requires all three declarations |
| `adapter.py` with `class ENGINE` exposing `name` and `run_cartesian_mesh` | `test_every_implemented_engine_exposes_the_uniform_adapter_seam` |
| one row in `dispatch.engine_runners()` | `dispatch.run_engine_local` raises `ModuleNotFoundError` otherwise |
| `_OPENFOAM_ENGINES` membership, decided explicitly | this route DOES run OpenFOAM dicts, so either join it with a `foam_exec` clone or state in writing why not, as snapgrid does |
| `EXPECTED_ENGINES` and `engine_contract_keys.json` | `test_engine_contract_authorities` holds the catalog and the ledger equal |
| `FIVE_ENGINES` | `test_patch_contract_two_layer` names the roster by hand |
| the exact-set assertions | `test_engine_select`, `test_engine_catalog`, `test_user_engine_control` |
| `DeliveredMesh.cells` for this route's cell kind | `cells='hex-dominant'` is a false declaration and `engine_fallback` acts on it |

Those land in ONE commit, with the baseline above as the comparison. Until then nothing in the
product can select an engine that cannot yet deliver.

---

## What unblocks the first delivery, in the order it bites

1. **A machine.** The plate is **67,845,128** cells.

   | plate priced as | divisions | cells | peak at 1,610 B/cell |
   |---|---|---|---|
   | uniform background, as declared | 358 x 98 x 251 | 52,950,580 | 85.3 GB |
   | uniform background, padded commensurate | 359 x 98 x 251 | 67,690,010 | 109.0 GB |
   | **the block stack, as declared** | 358 x **100** x 251 | **67,845,128** | **109.2 GB** |
   | the block stack, padded commensurate | 359 x **101** x 251 | 67,960,337 | 109.4 GB |

   The chain builds the stack, so **109.2 GB** is the plate's peak and **136.5 GB** is what
   `refuse_for_memory` asks for at its 1.25x margin. The two domains land 0.17% apart, so the
   padding is free. 83.7M with the manifold allowance needs **134.7 GB**, and even the 9.0M coarse
   background block is 14.5 GB. Both on the stack basis: the 83.5M and 8.8M this item used to
   carry were the manifold total off the retracted plate figure, and the uniform background. This
   laptop has 13 GB available, which buys 8.1M cells. `mesh-bench` was handed back and its disk
   archived. The run is serial, because the measured parallel path aborts in
   `fvMeshDistribute::findNonEmptyPatch` on a region whose only patches are mapped or coupled -
   which is exactly an enclosed chip region. So this is one big box, not many, and it has to be
   provisioned. `plan.refuse_for_memory` says so in those words rather than letting a run die at
   80%.

   **What this item said before, and why it was wrong.** It read "53.0M cells needs 109 GB", and
   the two halves came from different calculations: 53.0M is the uniform-background arithmetic,
   which at 1,610 B/cell is 85.3 GB, and the 109 GB came off the retired 67,665,412 figure. The
   109 GB is right for the stack. The count was not. Two things the uniform arithmetic missed,
   14.9 million cells between them. The depth division count is 100 and not 98: each band takes a
   whole number of rows and they round UP, because the background cell is the coarsest the
   surrounding metal may be, so `ceil` on four bands adds two rows that `round(extent /
   background)` does not have. And the fine box spans FOUR rows of the fin band rather than the
   three `_centres_in` counts: the fine box's own faces ARE depth planes, so its rows are counted
   and not guessed, and three rows of the delivered 426.898 um background under-cover the 1,500 um
   band by 219.3 um.

   The price is what the refusal reads, and `refuse_for_memory` was reading the uniform figure, so
   a plate needing a 137 GB box passed as a fit on a 107 GB one. `Plan.depth_planes` is a FIELD of
   the plan now rather than a keyword on `dicts.block_mesh` and `native.stages`,
   `Plan.stack_cells` / `Plan.uniform_cells` / `Plan.stack_divisions` price both sides,
   `Plan.total_cells` returns the stack's figure when the plan carries planes, and
   `dicts.block_mesh` refuses a planes argument that disagrees with the plan it was handed. Held by
   `tests/unit/engines/test_a_bodyfit_plan_prices_the_mesh_the_chain_will_build.py`, 15 tests. The
   working is in [COMMENSURABILITY.md](COMMENSURABILITY.md), "The plate is 67.9M cells".

   67,845,128 is not the retired 67,665,412 reappearing. That one was `fine_box_divisions` rounding
   where `boxToCell` counts centres; this one is the band rows. They sit about 180,000 cells apart
   for unrelated reasons, and only one of them counts the mesh the chain builds.

2. **The chip interface extent.** `chip.ecxml` makes the chip body 70.0 x 78.6 mm and the TIM that
   bonds it 49.9 x 59.2354 mm. A conformal interface needs a cell plane at a known extent.
3. **The angled segments' quality, now a measured frontier rather than an unknown.** See the
   section below: there is no configuration that is both clean on the angled segments and
   affordable, so the decision belongs to the convergence test and not to `checkMesh`.
4. **The manifold allowance is an allowance.** Its worst case, two isotropic levels over the whole
   9.336 mm slab, is 126.5M cells on its own.

---

## Decisions this engine carries, each with the measurement that set it

| Decision | Because |
|---|---|
| The background is a power of two above the TARGET, per axis | choose the background first and the fine cell is whatever falls out, which is how a customer was told four cells across |
| The background rounds toward the metal's own scale, UP | rounding down takes the halvings to (5, 1, 1) and the plate to **122,484,111** cells against **67,845,128**, for the same fine box and the same count across. Both sides measured on the block stack basis, 30 Nov. The 95.1M against 53.0M this row used to quote is reproducible from nothing in `plan_for_passages` on any rounding rule, so it was re-measured rather than relabelled |
| Every COARSE axis lands on a real geometric plane | it turned a failing mesh into **Mesh OK** with 100% hexahedra, average non-orthogonality 18.98 to **11.15** and max skewness 12.83 to **2.76**. It did NOT take the floor from 50 um to 59 nm: it moved the floor onto the domain boundary and out of the wall patch, so the 59 nm was a sidewall figure |
| The across-channel count is a chord scan | an edge-length division reports under 1 across on a mesh with a true 13, and that mis-measurement is what started this |
| `minVol` comes from the cell | the shipped absolute 1e-13 is 2,156,011x too large here, and every face of a perfect mesh reads illegal at exit code 0 |
| `writePrecision 12` | snappy REFUSES TO START at the default 6 on this geometry, and offers binary, which breaks the viewer and the boundary index |
| ONE surface carries a cellZone | two nested surfaces make every inner cell a member of both and OpenFOAM floods `already marked as being in zone ...` once per cell |
| `locationInMesh` in the SOLID | in the fluid the castellation deletes the solid and there is nothing for the complement to be made out of: 11,648 cells kept against 1,352 |
| `zoneToCell`, not `cellToCell` | snappy wrote a ZONE; `cellToCell` looks for a SET and dies |
| `-cellZonesOnly`, not `-cellZones` | `-cellZones` also splits on connectivity and abandons the zone names: 11 regions called domain0..domain10 |
| The verdict is the FINAL `Finished meshing ...` line | `Detected 0 illegal faces` appears at line 780 of the 3,136-line log that ends with 25 of them |
| Layers are judged on cells added | a layer pass reported 281,216 -> 281,216 at exit code 0 with no error |
| The position gate is area-weighted, the max reported, AND it names the walls it judged | a conjugate case feels area integrals, so gating on the max fails a mesh over a few slivers. And it must say when a patch has no depth-axis faces: three headline numbers were quoted off floor-free patches before it did |
| The angle gate is referenced to the CAD, and answers N/A | referenced to the axes it scores a staircase 100% and the CAD 90.17%, so it would pass the mesh it exists to reject |

---

## The angled segments: the frontier, measured

9.83% of the fin band's wall area sits at 22 to 26 degrees off the axes. The walls there are in the
right place - area-weighted 0.479 um on a window centred at 23 degrees - so this was never about
whether the mesh can represent them. It is about the skewness they cost, and whether a conjugate
case converges on it.

Single-variable runs on that window, varying ONLY the cell ALONG the channel:

| Along-channel cell | Window cells | Hex | Poly | Max aspect | Max non-orth | Avg non-orth | Max skew | Highly skew faces | Illegal | `checkMesh` |
|---|---|---|---|---|---|---|---|---|---|---|
| 100.63 um (1x channel) | 1,064 | 971 | 3 | 48.60 | 75.00 | 19.99 | 8.69 | **317** | 2 | FAIL |
| 50.32 um | 5,418 | 4,962 | 6 | 40.52 | 74.15 | 16.18 | 11.20 | **306** | 4 | FAIL |
| **30.96 um** | 8,834 | 8,135 | 5 | 38.93 | 74.95 | **12.06** | 8.10 | **10** | **0** | FAIL |
| 15.48 um | 17,598 | 16,368 | 2 | 38.57 | 52.89 | **4.71** | 5.31 | 12 | 0 | FAIL |
| 7.7408 um (isotropic) | 35,322 | 34,080 | 6 | 88.50 | 69.73 | **3.39** | 3.93 | **0** | 0 | **Mesh OK** |

**The cliff is between 50.32 and 30.96 um**: the highly-skew face count falls from 306 to **10**,
the illegal faces from 4 to **0**, and the average non-orthogonality from 16.18 to 12.06. For
completeness, an axis-parallel window at the same 100.63 um reports **0 skew faces of 4,766**, so
every one of these is the angled segments' own cost.

Across-channel resolution is 13.00 in every row. This is purely a cell-count trade.

**A local refinement does not save much, because the angled wall is spatially DIFFUSE.** Only 9.83%
of the wall AREA is angled, but it is spread right across the field:

| Box size | Boxes holding angled wall | Footprint |
|---|---|---|
| 0.5 mm | 1,630 of 3,931 (41.5%) | 407 mm2 of 2,886 (14.1%) |
| 1.0 mm | 836 of 1,816 (46.0%) | 836 mm2 (29.0%) |
| 2.0 mm | 350 of 687 (50.9%) | 1,400 mm2 (48.5%) |

So a `refineMesh` cellSet around the angled segments has to cover about half the field, and two z
halvings inside it cost, every row priced on the UNIFORM background so that the multipliers compare
like with like:

| | Cells, uniform basis |
|---|---|
| no z refinement, 317 skew faces on the angled 9.8% | **52,950,580** |
| LOCAL, 1 mm boxes over 46.0% of the field | **149,032,975** (2.20x) |
| LOCAL, 2 mm boxes over 50.9% | 157,713,020 (2.33x) |
| GLOBAL, two z halvings everywhere | 244,416,004 (3.61x) |
| isotropic, zero skew faces | ~2.2e9. Not available |

The first row IS the plate, and priced as the block stack the chain builds it is **67,845,128**
rather than 52,950,580, a factor of 1.2813. I have not re-priced the other four rows on the stack
basis, so the whole table stays on the uniform one and the multipliers are what it is for. Read the
absolutes as floors.

**So no configuration is both clean on the angled segments and affordable.** The frontier:

| Option | Cells, uniform basis | Angled-segment quality |
|---|---|---|
| A | **53.0M** | 317 highly skew faces per 3,665 on the angled 9.8%, 2 illegal |
| B | **149.0M** | 10 highly skew faces, **0 illegal** |
| C | 2.2e9 | 0 skew faces. Not available |

A is the plate, so as the stack it is **67.8M** and not 53.0M. B and C are not re-priced, so the
column stays on the one basis.

**The decision is Phase 3's, not `checkMesh`'s.** Corintis set the bar at a conjugate case
converging, not at `checkMesh` passing, and `checkMesh`'s skewness limit of 4 is a generic default
rather than a convergence threshold. Ten highly-skew faces out of thousands may converge perfectly
well, and 317 may too. Option B is also still **2.2x smaller** than the 328,714,251 cells already
delivered at a median 3.9988 across, so it is affordable in the sense that matters. That 2.2x puts a
uniform-basis estimate against a real mesh, so it is the best case and the stack price narrows it.
What it is not is free.

Run the convergence ladder on A first because it is the cheap one, and move to B only if A does not
converge. That is the measurement deciding the cell count, rather than a default deciding it.
