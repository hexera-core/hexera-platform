# Responsibility: Size a body-fitted mesh - the background cell, the per-axis refinement ladder, the cell budget and the memory it needs.
# Owns: every number the bodyfit chain is built from, and the refusal when a plan does not fit the machine.
# Boundaries: arithmetic only. No I/O, no OpenFOAM, no dict rendering (engines/bodyfit/dicts.py), no stage running (native.py).
"""How many cells a body-fitted mesh of this part needs, and whether the box can hold them.

WHY THIS IS NOT `cfmesh_conjugate/budget.py`. That module is octree arithmetic: one cubic cell
halved uniformly, so a level is a factor of eight and the only lever is where the levels go. This
route is the opposite shape. Its cell is ANISOTROPIC by design and each axis refines on its own, so
a plan is three independent ladders and the levers are per-axis. Its `PEAK_BYTES_PER_CELL = 748.1`
is cfMesh's measured figure and does not transfer either.

THE THREE FACTS THE SIZING TURNS ON, all measured on the real Corintis plate on 2026-11-30.

  1. A channel needs 12 to 15 cells ACROSS it and nothing much along it or through its depth. The
     channel is 100.63 um wide, 1.500 mm deep and millimetres long, so resolving it isotropically
     at 7.74 um is 193x more cells than resolving it across only. Isotropic at 12.95 across is
     10.0e9 cells for the fin band alone; anisotropic is 51.9M.

  2. The plate is 177.5 mm wide and the fine cell is 7.74 um, so a background fine in x
     EVERYWHERE is 9.0e9 cells. The fine cell has to be LOCAL.

  3. snappy's own refinement cannot make it local, because a level halves all three axes at once:
     taking a coarse background to 7.74 um in x also takes it to 12.58 um in y and z, which is
     case 1's isotropic disaster again. `refineMesh` with `directions ( tan1 )` doubles ONE axis
     inside a named cellSet, measured on the shipped image taking a block's aspect ratio 1 -> 2 ->
     4 -> 8 with checkMesh OK at every step.

So: the ANISOTROPY comes from blockMesh and the LOCALITY comes from refineMesh, one axis at a time.
A plan is a coarse anisotropic background plus a per-axis refinement count for each named box.

AND THE BACKGROUND IS CHOSEN FROM THE TARGET, NOT THE OTHER WAY ROUND. Each axis's background cell
is the target cell times a power of two, so the target is reached exactly - EXCEPT that blockMesh
takes an integer division count and divides the DOMAIN by it, so what the mesh actually gets is
`extent / divisions / 2 ** halvings` and not the target. See `delivered_m`, which is the only cell
size anything downstream may quote. Asking for 13.00 across a 100.63 um channel and reporting 13.00
without reading what blockMesh built is how a customer comes to be told a number the mesh does not
have - it happened on this route and the real figure was 12.00.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

#: The region directories a body-fitted deliverable writes, under ONE case root. Not `plate/` plus
#: `chip/`: `manifest._patch_face_counts`, `bundled_delivery.cells_in_archive` and
#: `cfmesh_conjugate.gates.meshed_regions` all glob `constant/*/polyMesh` at the workspace root and
#: every one of them answers EMPTY, without raising, on any other layout. Held by
#: tests/unit/engines/test_three_regions_live_under_one_case_root.py.
CASE_LAYOUT = "constant/<region>/polyMesh"

#: Cells across a passage. The customer's own range is 12 to 15 and the product's own rule,
#: `engines/passage.py: PASSAGE_CELLS_ACROSS`, is 13, which sits inside it. 13 is the target here
#: for that reason and not by preference.
#:
#: IT IS A TARGET AND NOT A RESULT. `cells_across` answers off `delivered_m`, never off this.
TARGET_CELLS_ACROSS = 13
FLOOR_CELLS_ACROSS = 12
CEILING_CELLS_ACROSS = 15

#: Where the snap stops working, measured on the real coolant surface at a 4-pitch window:
#:
#:   3.23 across  (30.96 um)  ->  "Finished meshing with 25 illegal faces"
#:   6.46 across  (15.48 um)  ->  clean
#:  12.95 across  ( 7.74 um)  ->  clean, average non-orthogonality 0.66
#:
#: So the snap degrades below about 4 across and is clean at and above about 6.5. A plan under this
#: is refused rather than run, because the failure is 25 illegal faces at EXIT CODE 0.
SNAP_FLOOR_CELLS_ACROSS = 6.5

#: Cells through a channel's depth. The depth is a millimetre-scale gradient direction, so this
#: buys accuracy nowhere near as fast as the across-channel count; 14 over 1.500 mm is 107.14 um.
DEPTH_CELLS = 14

#: Cells along a channel. One per channel width keeps the cell from being needlessly long without
#: paying for resolution the flow does not need.
#:
#: IT IS A DEFAULT AND NOT A LAW. `plan_for_passages(along_pitch_m=...)` overrides it, because the
#: channel's WIDTH is not the part's own feature pitch on the along axis and on the delivered plate
#: they are different numbers. Measured 2026-12-02 on `/home/rehaan/corintis_fitted/fluid.stl`: the
#: CAD's z-normal coolant walls in the fin band sit on an exact 100.000 um grid, phase 9.5987 um,
#: spread 4.065 nm, while the channel is 100.6300 um wide. Sizing the along cell from the width put
#: the mesh's z lattice 0.603622 um per 100 um off the part's, which walks half a cell in 8.33 mm
#: of z, and the worst wall face came out 49.698342 um against a 1.0 um bar - the beat alone
#: predicts 49.6992 um, so the two agree to 0.9 nanometres.
ALONG_CELLS_PER_WIDTH = 1.0

#: Peak resident bytes per output cell. Everything about whether a plan is runnable comes off this
#: one number, so it is named once and re-measured on each new box rather than carried over - see
#: `refuse_for_memory`.
#:
#: MEASURED ON THIS CHAIN, 2026-11-30, by reading the container's own cgroup `memory.peak` after
#: every stage of three runs on the real coolant surface:
#:
#:     window     cells    peak      bytes/cell   peak held by
#:     0.805 mm   10,752    58.6 MB      5,448    snappy / split
#:     1.610 mm   23,296    74.0 MB      3,176    snappy / split
#:     3.220 mm   46,592   107.5 MB      2,306    snappy / split
#:
#: The per-cell figure falls because a fixed part of it does not scale with the mesh - OpenFOAM's
#: startup, the 2.6 MB surface and its feature mesh. Fitted on these three points that intercept is
#: 45.4 MB from the first pair and 40.5 MB from the second, so "about 40 to 45 MB", and the number
#: that extrapolates is the MARGINAL one: 15.4 MB for 12,544 more cells is 1,228 B/cell, and
#: 33.5 MB for 23,296 more is 1,438.
#:
#: SO 1,610 STAYS, and deliberately. It is above the measured marginal slope, the slope itself is
#: an extrapolation across three orders of magnitude, and a constant that decides a refusal errs
#: toward refusing. At 1,438 the plate plan is 76 GB rather than 85, which changes no decision:
#: either way it does not fit a 13 GB laptop and needs a box that does not exist yet.
PEAK_BYTES_PER_CELL = 1610.0

#: WHAT THE CELL ESTIMATE LEAVES OUT, as a multiplier on the peak: refineMesh's polyhedral
#: transition cells at the boundary of each refined set (2.2% on a small probe) and the snap's own
#: point and face growth. Named rather than left as a keyword default because `refuse_for_memory`
#: and the machine choice in `driver` must price with the SAME margin: a machine chosen on a
#: smaller one is a machine the gate then refuses, and a machine chosen on a larger one buys
#: memory to be told it is not needed. One number, read by both.
MEMORY_MARGIN = 1.25

#: WHAT THE FINISHED MESH OCCUPIES ON DISK, which is what sizes a VM's disk (the Cloud Run job
#: holds it in memory instead, which is why `mesh_machine.choose` adds it there and not on a VM).
#: 909 bytes a cell measured on a finished OpenFOAM mesh (devtools/semiconductor), doubled because
#: this chain writes the whole block AND the regions it is cut into. It is the MESH and only the
#: mesh: foamToVTK's second copy, the boundary .vtp tree and the review surface are not counted
#: here but where they are spent, on the VM's disk share
#: (adapters/mesh_execution/gce_vm.DISK_PER_WORKSPACE_GIB multiplies this).
#:
#: Declared here rather than imported from cfmesh_conjugate's budget, which carries the same two
#: numbers for the same reason: an engine bundle reaching into another engine's internals is what
#: tests/unit/architecture/test_engine_contract_layers forbids, and the figure is a property of
#: the polyMesh format rather than of either engine.
WRITTEN_BYTES_PER_CELL = 1818.0

#: How many cells a castellated shell is BUILT with per cell the surface cuts. MEASURED on FOUR
#: DISTINCT window meshes on the real Corintis coolant surface, 14 Dec 2026, each built by the
#: shipped chain in the delivered mesh image at `nCellsBetweenLevels 3`. `shell built` is that
#: arm's own `Snapped mesh : cells:` less its `Initial mesh : cells:`, both read out of
#: log.snappyHexMesh, and `cut` is read back through `Plan.castellated_cells` itself so the ratio
#: and the estimator cannot drift apart:
#:
#:     arm  levels  wall cell um                  cut      shell built   shell/cut
#:     B4      4     30.2284 x  52.8393 x 24.9999   57,894      312,235     5.3932
#:     B6      6      7.5571 x  13.2098 x  6.2500  926,312    6,835,213     7.3790
#:     D4      4      7.5571 x 739.7500 x 99.9997   11,165      108,248     9.6949
#:     E4      4      7.5571 x  banded  x 99.9997   36,312      208,362     5.7380
#:
#: FOUR ARMS, NOT FIVE, AND THE CORROBORATION THIS NOTE CLAIMED DOES NOT EXIST. A fifth arm D3 ran,
#: at 3 levels off a 512-cell background where D4 runs at 4 off 64, and the two logs are the SAME
#: MESH: `cells:108312  faces:363692  points:148065` in both. Its ratio comes out 9.6548 against
#: D4's 9.6949, and that 0.4% is arithmetic from subtracting a different background from one mesh -
#: not two independent readings agreeing. D3 is still evidence, for something else: that trading a
#: level against a background size reproduces the mesh cell for cell. It is not a point in this
#: range, and the B6 row above also carried 6,833,211 built cells where its own log says 6,836,109.
#:
#: 9.695 is the TOP of the four, because this figure gates a run against a machine through
#: `refuse_for_memory` and under-counting is the direction that kills a finished mesh. It therefore
#: over-prices B4 by 1.80x, B6 by 1.31x and E4 by 1.69x. THE SPREAD HAS NO MEASURED EXPLANATION
#: HERE: the four differ in level count, in background aspect and in how much surface their window
#: holds, and none of those orders the ratios (B4 lv4 5.39, E4 lv4 5.74, B6 lv6 7.38, D4 lv4 9.69).
#: So the constant rests on four points spanning 1.80x and on the decision to take the top of them,
#: and a plate-scale build is what would narrow it. See `Plan.castellated_cells`.
SHELL_CELLS_PER_CUT = 9.695

#: WHAT THE CASTELLATED RECIPE COSTS ON THE REAL PLATE, PER LEVEL: {levels: total cells}.
#:
#: ONE TABLE, AND IT IS THIS ONE. Two different tables stood in this tree and NEITHER was
#: reproducible from the code that quoted it, which is the defect this constant exists to close -
#: every other place that quotes a plate price now quotes this mapping by name, and
#: `tests/unit/engines/test_the_castellated_plate_price_is_one_table.py` re-derives every row
#: through `plan_castellated`, `commensurate_domain` and `Plan.total_cells` with the CAD
#: measurement frozen as data, so a drift is a failing test and not a stale comment.
#:
#: THE DERIVATION, NAMED. `geometry.compose(rec, fluid.stl, surface_levels=N)` where `rec` is the
#: DELIVERED Corintis plate's own extraction record, read back from the `bodyfit_plan.json` of
#: 10 Dec 2026 at `/home/rehaan/ptest/src`, and `fluid.stl` is the customer's own coolant surface
#: (md5 6eeda216...). The validation is level 0 through the SAME call: it comes back at exactly
#: 69,704,256 cells, the count that run delivered, so the domain, the axes, the fine box, the along
#: pitch and the four depth planes are all the delivered plate's and not a reconstruction of them.
#:
#: WHERE THE TWO OLD TABLES CAME FROM, because "which one is right" was not answerable from either:
#:
#:   `native.stages`, `dicts.snappy` and `Plan.castellated_cells` carried 292,222,205 / 287,774,502
#:   / 346,142,764 / 458,555,879 at 438 / 431 / 519 / 688 GiB, and priced them "vs delivered
#:   69,313,632" - a baseline that is not this plate, whose delivered plan is 69,704,256. That table
#:   IS reproducible, on the LEVEL-0 commensurate domain held fixed across every level, and that is
#:   a domain no castellated plan is ever built on: `geometry.compose` commensurates the domain PER
#:   LEVEL, because the background is `wall * 2 ** levels` and differs by 16x between levels 2 and
#:   5. Priced on the fixed domain, levels 3, 4 and 5 do not get the cell they ask for at all - at
#:   level 3 the plan asks for a 6763.4284 um depth cell and gets 6199.8094, at level 5 it asks
#:   27053.7138 and gets 37198.8565 - so that table prices three meshes no plan of this code is.
#:   (Those figures are `Plan.grid_fit`'s, read off the fixed domain. No refusal runs on them:
#:   `compose` commensurates per level, which is why the state cannot occur on the product's own
#:   path - see `commensurate_domain`.)
#:   Level 2 is the one row where the level-0 domain happens to be commensurate with the level's own
#:   background, and it is exactly the row the two old tables agreed on. Against the product's own
#:   path, its levels 3, 4 and 5 are 1,540,691 low, 301,850 high and 3,745,639 low.
#:
#:   `driver` carried 292,222,205 / 289,315,189 / 345,840,910 / 462,301,514 at 470.5 / 465.8 /
#:   556.8 / 744.3 GB against the right baseline. Levels 3, 4 and 5 are each exactly 4 cells under
#:   a re-derivation at HEAD and level 2 is 3,398 OVER - because that row was carried across from
#:   the older table unchanged rather than re-derived, which is why it is the only row the two
#:   tables agreed on.
#:
#: So one table was off by a domain and the other by a copied row, and both agreed on the figure
#: that was wrong. The peaks are quoted in GB (1e9 B) throughout, because `refuse_for_memory` and
#: the preflight facts both divide by 1e9 and a GB figure read against a GiB limit is its own bug.
CASTELLATED_PLATE_PRICE: dict[int, int] = {0: 69_704_256, 2: 292_218_807, 3: 289_315_193,
                                           4: 345_840_914, 5: 462_301_518}

#: THE INTEGER CEILING A DELIVERY HAS TO FIT UNDER: 701,226,715 cells on this part.
#:
#: It is OpenFOAM's int32 face addressing, not a budget of ours, and it has already thrown away one
#: FINISHED mesh on this project - a 283M-cell plate was marked FAILED after it was built. It was
#: quoted as prose in `native.stages` and `preflight.refuse_for_wall_fit` and defined nowhere, so
#: nothing could refuse against it; `refuse_for_integer_ceiling` below is what reads it.
INT32_DELIVERY_CEILING_CELLS = 701_226_715

#: WHAT A BODY-FITTED WALL COSTS ON THE PLATE, AND WHETHER IT LANDS ON THE CAD. Seventeen arms,
#: `arm -> (wall cell m, share of wall area beyond gates.POSITION_TAIL_BAR_M, plate cells)`.
#:
#: Each arm is snappy's own castellation on an anisotropic blockMesh background, built in the same
#: 8 x 14 x 8 window of the delivered plate's own background cell on the same corner of the
#: customer's coolant surface, so the only thing that differs between rows is the WALL CELL. The
#: tail share is `measure.wall_position_error` over the whole `fluid_to_solid` patch against that
#: CAD, in the arm's own blockMeshDict depth band. The price is `plan_castellated` +
#: `commensurate_domain` + `Plan.total_cells` on the REAL plate at that wall cell, at the cheapest
#: level - the path `CASTELLATED_PLATE_PRICE` is re-derived down, and
#: `test_a_body_fitted_wall_costs_more_than_the_integer_ceiling` re-derives every row of this one.
#:
#: WHAT THE TABLE SAYS, and it is the answer to "is a body-fitted wall deliverable at all":
#:
#:   arm     wall cell um (across x depth x along)   tail %    plate cells    x ceiling
#:   D4      7.5571 x 739.7500 x 99.9997            33.2759     289,253,689    0.4125  fits
#:   Y02     7.5571 x 369.8750 x 99.9997            10.5668     326,071,599    0.4650  fits
#:   H5      7.5571 x 369.8750 x 99.9997             7.4051     326,071,599    0.4650  fits
#:   Y04     7.5571 x 184.9375 x 99.9997             6.5704     413,892,286    0.5902  fits
#:   Y07     7.5571 x 105.6786 x 99.9997             4.1727     524,176,486    0.7475  fits
#:   A04     7.5571 x 369.8750 x 49.9999             5.3507     569,184,270    0.8117  fits
#:   B4h    30.2284 x  52.8393 x 24.9999             0.0831     588,495,890    0.8392  fits
#:   Y11     7.5571 x  67.2500 x 99.9997             3.6873     657,757,048    0.9380  fits
#:   G04x04  7.5571 x 184.9375 x 49.9999             3.1194     669,447,018    0.9547  fits
#:   G11x04  7.5571 x  67.2500 x 49.9999             1.1575     939,082,584    1.3392
#:   Y20     7.5571 x  36.9875 x 99.9997             3.1166     979,897,826    1.3974
#:   A08     7.5571 x 369.8750 x 24.9999            14.8288   1,055,451,851    1.5052
#:   G20x04  7.5571 x  36.9875 x 49.9999             0.0284   1,294,123,869    1.8455
#:   Y56     7.5571 x  13.2098 x 99.9997             2.5550   2,360,571,249    3.3663
#:   G56x04  7.5571 x  13.2098 x 49.9999             0.0278   2,815,249,155    4.0147
#:   B6h     7.5571 x  13.2098 x  6.2500             0.0000   9,181,056,634   13.0929
#:   C4h     7.5571 x  13.2098 x  6.2500             0.0000   9,181,056,634   13.0929
#:
#: THE DEPTH CELL IS NOT THE LEVER, which is what this ladder was built to test and the answer is
#: no. Holding the delivered across and along cells and coarsening only the depth cell, the tail
#: falls from 33.2759% at 739.7500 um to 2.5550% at 13.2098 um and STOPS - 25x over the 0.100%
#: `gates.POSITION_TAIL_SHARE` at a depth cell 5x finer than the ceiling can pay for - while the
#: depth axis's own error is 0.0391 um and contributes nothing to it. Only D4's 739.7500 um cell
#: fails in depth at all, at 278.7159 um; every finer rung reads 0.0875 um or better.
#:
#: THE ALONG CELL IS THE LEVER. Y56 and G56x04 hold the same across and depth cells and differ only
#: in the along cell: 99.9997 um reads 2.5550% and 49.9999 um reads 0.0278%, and the across axis's
#: own error collapses with it, 2.0030 um to 0.0329 um on the SAME 7.5571 um across cell. So the
#: 1.9 um "across floor" this engine quoted was the along cell all along. Every one of the eight
#: arms at the delivered 99.9997 um along cell misses the bar, at every depth cell from 739.7500 um
#: to 13.2098 um.
#:
#: IT IS NOT MONOTONE AND THIS TABLE IS NOT A MODEL. A08 is finer on the along axis than A04 and
#: THREE TIMES WORSE (14.8288% against 5.3507%): at a 369.8750 um depth cell the snap loses the
#: channel floor entirely and the depth error goes to 84.1863 um. So a cell that is not a row of
#: this table is UNMEASURED, and the two refusals below are written to read rows and an exact
#: price, never to interpolate between them.
#:
#: AND B4h IS THE ROW THAT DOES BOTH, which is why it is kept. Its wall clears the bar at 0.0831%
#: and it fits the ceiling at 0.8392x - on a 30.2284 um across cell, which is 3.25 cells across the
#: 98.2422 um passage against the 12 `FLOOR_CELLS_ACROSS` asks for. `refuse_for_resolution` refuses
#: it before it is built, and the test holds that. There is no other row that does both.
WALL_POSITION_FRONTIER: dict[str, tuple[tuple[float, float, float], float, int]] = {
    "D4": ((7.557093390624997e-06, 0.0007397499864999996, 9.999972374999996e-05),
           0.332759, 289_253_689),
    "Y02": ((7.557093390624997e-06, 0.0003698749932499998, 9.999972374999996e-05),
            0.105668, 326_071_599),
    "H5": ((7.557093390624997e-06, 0.0003698749932499998, 9.999972374999996e-05),
           0.074051, 326_071_599),
    "Y04": ((7.557093390624997e-06, 0.0001849374966249999, 9.999972374999996e-05),
            0.065704, 413_892_286),
    "Y07": ((7.557093390624997e-06, 0.00010567856949999997, 9.999972374999996e-05),
            0.041727, 524_176_486),
    "A04": ((7.557093390624997e-06, 0.0003698749932499998, 4.999986187499998e-05),
            0.053507, 569_184_270),
    "B4h": ((3.0228373562499987e-05, 5.283928474999999e-05, 2.499993093749999e-05),
            0.000831, 588_495_890),
    "Y11": ((7.557093390624997e-06, 6.724999877272725e-05, 9.999972374999996e-05),
            0.036873, 657_757_048),
    "G04x04": ((7.557093390624997e-06, 0.0001849374966249999, 4.999986187499998e-05),
               0.031194, 669_447_018),
    "G11x04": ((7.557093390624997e-06, 6.724999877272725e-05, 4.999986187499998e-05),
               0.011575, 939_082_584),
    "Y20": ((7.557093390624997e-06, 3.6987499324999984e-05, 9.999972374999996e-05),
            0.031166, 979_897_826),
    "A08": ((7.557093390624997e-06, 0.0003698749932499998, 2.499993093749999e-05),
            0.148288, 1_055_451_851),
    "G20x04": ((7.557093390624997e-06, 3.6987499324999984e-05, 4.999986187499998e-05),
               0.000284, 1_294_123_869),
    "Y56": ((7.557093390624997e-06, 1.3209821187499997e-05, 9.999972374999996e-05),
            0.02555, 2_360_571_249),
    "G56x04": ((7.557093390624997e-06, 1.3209821187499997e-05, 4.999986187499998e-05),
               0.000278, 2_815_249_155),
    "B6h": ((7.557093390624997e-06, 1.3209821187499997e-05, 6.249982734374997e-06),
            0.0, 9_181_056_634),
    "C4h": ((7.557093390624997e-06, 1.3209821187499997e-05, 6.249982734374997e-06),
            0.0, 9_181_056_634),
}

#: THE ALONG WALL CELL EVERY ARM MISSED THE POSITION BAR AT: 99.9997 um, the cell the DELIVERED
#: plate has on that axis. Eight arms over seven distinct depth cells - H5 and Y02 reach the same
#: wall cell at different levels, which is its own check - the whole depth axis swept from 739.7500
#: um to
#: 13.2098 um, tail 2.5550% to 33.2759% - never once inside 0.100%. It is the one generalisation
#: `WALL_POSITION_FRONTIER` supports over an axis, because it is the axis that was swept.
ALONG_CELL_OFF_THE_CAD_M = 9.999972374999996e-05

#: THE PLATE'S PRE-SNAP INTERFACE faceZone, IN FACES. 7,928,859. This is the one number that
#: decides how a baffled plate is priced, and it is MEASURED off the delivered plate's own
#: artifacts rather than projected from the window.
#:
#: WHAT IT IS. The zone `dicts.pre_snap_face_zones` builds is
#: `cellToFace(fluidCells) INTERSECT cellToFace(solidCells)` - exactly the internal faces with one
#: owner in the fluid and one in the solid. `splitMeshRegions -cellZonesOnly` counts that same set
#: and prints it, so the delivered run reports it three times over: `log.split` reads
#: `Interface 0 / Region 0 / Region 1 / Faces 7928859`, and both delivered boundary files carry it
#: as the mappedWall size (`constant/fluid/polyMesh/boundary` has `fluid_to_solid nFaces 7928859`,
#: `constant/solid/polyMesh/boundary` the same on `solid_to_fluid`).
#:
#: WHY A POST-SNAP COUNT IS THE PRE-SNAP COUNT HERE, which is the only step in this that needs an
#: argument. `topoSetDict.zones` runs AFTER snappy on the delivered chain, so 7,928,859 is read off
#: the post-snap mesh - but that snap was a provable no-op. `Initial mesh` and `Snapped mesh` are
#: the same line to the cell (69,313,632 cells / 212,270,708 faces / 73,652,256 points), every one
#: of the 15 morph iterations prints `Attraction: linear : max:(0 0 0)`, and the face-error census
#: is identical before and after (8,304 interpolation weights, 4,370,316 volume ratios, both
#: times). An unmoved lattice hands `surfaceToCell` the same cell centres, so the pre-snap
#: cellZones ARE the delivered ones and the interface between them is the same face set.
#:
#: SERIAL IS THE HONEST COUNT, AND THAT SPLIT WAS SERIAL (`nProcs : 1`). A faceZone built under
#: mpirun is inflated by the faces that straddle a processor boundary: measured on the window at
#: 35,541 serial against 37,215 at 8 ranks, 40,801 at 16 and 42,229 at 32. snappy baffles the
#: SERIAL count whatever the rank count is - `Created 35541 baffles` on every one of those arms -
#: so the plate would create 7,928,859 baffles and the per-face model's multiplier is right.
PLATE_PRE_SNAP_FACEZONE: int = 7_928_859

#: HOW MANY MESH-WIDE MOTION PASSES THE SNAP TAKES, BY BAFFLE COUNT: 18 with none, 288 with either
#: baffle count that was built. The key is the baffle count and 0 is the control arm.
#:
#: THIS IS THE SCALING LAW, and it is why pricing the baffles per baffled FACE is wrong. snappy
#: prints one `Moving mesh using displacement scaling` line per motion pass and re-checks every
#: face after each. The baffled arm takes 288 passes where the control takes 18 - 16.0x - and that
#: count is INVARIANT over everything that was varied: all 12 of the paired draws behind
#: `BAFFLED_PLATE_SNAP_HOURS`, three rank counts (8, 16, 32), and BOTH baffle counts (27,603 on
#: the two-zone arm and 35,541 on the one-zone arm). A pass costs mesh-wide, per-CELL time; it does
#: not cost per-baffle time.
#:
#: KEYED BY BAFFLE COUNT SO THE INVARIANCE IS SAYABLE, which is a correction. It was
#: `{"control", "baffled"}`, a shape that CANNOT express "two different baffle counts gave the same
#: pass count" - the one claim the per-stage model rests on - and the test that was meant to guard
#: that claim ended up asserting 288 == 288 against two literals in its own file with this constant
#: never entering. `native.snappy_verdict` now counts the passes a run actually took and
#: `gates.gate_snap` reads them against this table, so a run whose pass count has moved off the
#: measurement says so on the run that moved it.
#:
#: SO THE COST LANDS WHERE THE CELLS ARE. Over the 12 draws the extra wall (baffled minus control)
#: is a median 79.50% `Moved mesh` (min 77.14, max 80.68), 15.47% `Patch points smoothed` and
#: 4.27% `Displacement smoothed`, 98.78% of the extra between them pooled over the 12. Only the
#: patch-point term is zone-point work; the other two are mesh-wide.
BAFFLED_SNAP_MOTION_PASSES: dict[int, int] = {0: 18, 27_603: 288, 35_541: 288}

#: THE PLATE'S OWN CONTROL SNAP, STAGE BY STAGE, in seconds - the per-cell costs the baffled
#: projection multiplies. Read off the delivered run's own `log.snappyHexMesh`
#: (/home/rehaan/harvest/logs, 69,313,632 cells, 8 ranks) by summing every `<stage> in = N s` line
#: of that log: `Moved mesh` over its 15 morph iterations, `Displacement smoothed` likewise,
#: `Patch points smoothed` once, and `untouched` for the stages a faceZone does not enter - read
#: mesh 46.31, surface intersections 90.23, checked initial mesh 46.17, wrote mesh 29.99, added
#: patches 0.92, repatched 1.50, shell refinement 0.30, features 0.11, surfaces 0.04, curvature
#: 0.03.
#:
#: NOTHING PER-CELL TRAVELS ACROSS SCALE. The window's draws contribute dimensionless multipliers
#: and nothing else; every second below is the plate's. The four rows sum to 2,195.34 of the
#: 2,288.37 s `Finished meshing` that log reports - the 93.03 s outside them is `Created 0 baffles`
#: 4.73, `Calculated surface displacement` 2.03 and 86.27 s snappy never attributes to a stage, and
#: it is left out of the projection rather than scaled by a multiplier measured on something else.
PLATE_CONTROL_SNAP_STAGES: dict[str, float] = {"Moved mesh": 744.46,
                                               "Displacement smoothed": 1078.01,
                                               "Patch points smoothed": 157.27,
                                               "untouched": 215.60}

#: THE 12 PAIRED DRAWS, as (`Moved mesh`, `Displacement smoothed`, `Patch points smoothed`)
#: baffled/control multipliers. Fresh draws of the identical control and baffled arms on the
#: 246,624-cell window, run strictly one container at a time on an idle 32-core box, each arm's own
#: `log.snappyHexMesh` read for the three stage totals (/home/rehaan/cust/dist/rows.txt).
#:
#: THE RAW DRAWS ARE HERE BECAUSE A FROZEN TRIPLE CANNOT BE CHECKED. `BAFFLED_PLATE_SNAP_HOURS`
#: shipped as three literals that nothing could re-derive, and they were wrong: re-derived from
#: these draws the projection is 5.2636 / 6.0868 / 9.3612 h against the 5.31 / 6.13 / 9.41 that was
#: published. Below, the triple is COMPUTED from this table and the plate's own stage ledger, so
#: there is no literal left to drift.
#:
#: THE SPREAD IS THE FINDING AND NOT THE MEDIAN. Over these draws the whole-snap baffled/control
#: ratio is median 8.2983 over min 7.0154 and max 12.9419; with the three historical draws of the
#: same pair folded in (12.058, 9.558, 8.888) it is n=15, median 8.735, min 7.015, max 12.942 - a
#: 1.84x spread. The 9.432 that shipped with the recipe (76e9fb4a4) is a HIGH draw of that
#: distribution, not a typical one.
BAFFLED_DRAW_MULTIPLIERS: tuple[tuple[float, float, float], ...] = (
    (23.738854, 1.791506, 19.270270),
    (21.186047, 1.571429, 22.189189),
    (35.946667, 2.454545, 32.666667),
    (35.921053, 2.522059, 27.500000),
    (20.291667, 1.465278, 19.950000),
    (25.013158, 1.957198, 17.108108),
    (25.676329, 1.972973, 27.333333),
    (22.326203, 1.510145, 19.428571),
    (22.916230, 1.638554, 20.487179),
    (19.591716, 1.419872, 20.967742),
    (21.129032, 1.585271, 18.937500),
    (23.698529, 1.724280, 22.344828))

#: THE WINDOW'S OWN BAFFLE DENSITY, in faces of pre-snap faceZone per cell: 35,541 of 246,624.
#: Only the patch-point term is zone-point work, so only that term is rescaled from the window's
#: density to the plate's - see `baffle_density_factor`.
WINDOW_BAFFLE_DENSITY = (35_541, 246_624)

#: THE DELIVERED PLATE'S OWN CELL COUNT, the denominator of its baffle density and of every share
#: quoted against it: 69,313,632 (`report.snap.snapped_cells`, /home/rehaan/harvest/result.json).
DELIVERED_PLATE_CELLS: int = 69_313_632


def baffle_density_factor() -> float:
    """The plate's pre-snap faceZone per cell over the window's - 0.793776.

    THE PLATE IS LESS BAFFLE-DENSE THAN THE WINDOW, which is why a per-cell reading of the window
    is not a per-face one: 0.1143910 interface faces per cell on the plate against 0.1441101 on the
    window. The patch-point term is the only zone-point work in the snap, so it is the only term
    the projection rescales by this.
    """
    wb, wc = WINDOW_BAFFLE_DENSITY
    return (PLATE_PRE_SNAP_FACEZONE / DELIVERED_PLATE_CELLS) / (wb / wc)


def projected_baffled_snap_hours() -> tuple[float, float, float]:
    """(min, median, max) hours of snap for a body-fitted PLATE, over the 12 paired draws.

    PER STAGE, with every per-cell cost the plate's own. For each draw, that draw's measured
    multipliers are applied to `PLATE_CONTROL_SNAP_STAGES` - the plate's own control snap, stage by
    stage - with the patch-point term rescaled by `baffle_density_factor`. Nothing per-cell is
    extrapolated across scale; only the dimensionless multipliers travel, and the stages a faceZone
    does not enter are carried at the plate's own cost.

    WHICH REFUTES THE PER-FACE MODEL AND ACQUITS THE RATIO MODEL. Priced per baffled face the plate
    snap is 3.05 h, under the minimum of this range. The reason is in `BAFFLED_SNAP_MOTION_PASSES`:
    a median 79.50% of the extra is a mesh-wide motion loop the baffle count does not enter, so the
    per-face model is the optimistic end of a range it does not reach rather than a competing
    estimate. Scaling the whole snap by the ratio instead gives 2,288.37 x 9.432 = 6.00 h, 2.3% off
    the median here, because `Moved mesh` is a similar share of the control snap at both scales
    (27% on the window, 33% on the plate). The 1.96x the two models disagreed by was one model
    right and one wrong, not two readings of the same evidence.
    """
    dens = baffle_density_factor()
    hours = sorted((PLATE_CONTROL_SNAP_STAGES["Moved mesh"] * m
                    + PLATE_CONTROL_SNAP_STAGES["Displacement smoothed"] * d
                    + PLATE_CONTROL_SNAP_STAGES["Patch points smoothed"] * p * dens
                    + PLATE_CONTROL_SNAP_STAGES["untouched"]) / 3600.0
                   for m, d, p in BAFFLED_DRAW_MULTIPLIERS)
    mid = len(hours) // 2
    median = hours[mid] if len(hours) % 2 else (hours[mid - 1] + hours[mid]) / 2.0
    return hours[0], median, hours[-1]


#: WHAT A BODY-FITTED PLATE COSTS, in hours of snap: (min, median, max) = 5.2636 / 6.0868 / 9.3612.
#: DERIVED, not frozen - see `projected_baffled_snap_hours` for the method and
#: `BAFFLED_DRAW_MULTIPLIERS` for the draws it is derived from.
BAFFLED_PLATE_SNAP_HOURS: tuple[float, float, float] = projected_baffled_snap_hours()

#: THE DELIVERED STAIRCASE'S OWN CLOCK, in seconds: 13,946.9. ONE RUN, ONE LEDGER - every figure
#: below comes from /home/rehaan/harvest/result.json and nothing is subtracted across runs.
#:
#: THE PRICE USED TO BE A CROSS-RUN SUBTRACTION AND THAT IS WHAT THIS FIXES. `BODYFIT_NONSNAP_
#: SECONDS` was 15,669.5 s: job **e98d484a**'s 17,998 s VM clock minus the **harvest** job's
#: 2,328.5 s snap stage. Two provably distinct artifacts - e98d484a reported 23 stages with NO
#: clock on any of them (so its snap stage has no wall to subtract and 2,328.5 cannot be its),
#: 4,371,696 illegal faces, a serial tail, `cr_ws_zo2qkj7p_0` in the member that refused it, and
#: its result was discarded on extraction; harvest reported 26 CLOCKED stages, 4,378,620 illegal
#: faces, a decomposed tail and `cr_ws__ddil2zq_0`. The two differ in their returned bytes as well
#: (44,280,598,536 against 43,718,737,739 raw). A difference of two runs' clocks is not a duration.
#:
#: THE HARVEST LEDGER CLOSES, TO 0.2 s. `report["seconds"]` sums to 7,625.5 s over 26 clocked
#: stages (snap 2,328.5, the other 25 stages 5,297.0); the unnamed measurement and index block that
#: `runner` records adds 6,234.9, and 7,625.5 + 6,234.9 = 13,860.4 = `reproducibility.seconds`
#: exactly. Add `return_seconds.scope` 86.2 and `vm_seconds.input` 0.5 and it is 13,947.1 against
#: `vm_seconds.engine_and_scope` 13,946.9. So there is 86.5 s of time outside the engine on this
#: run - NOT the 4,137.6 s "VM time outside the engine" that was published, which was the same
#: cross-run subtraction's remainder and is retracted with it.
DELIVERED_ENGINE_SECONDS: float = 13_946.9

#: The snap STAGE wall on that run, `report["seconds"]["snappyHexMesh"]` - what the chain spent on
#: the stage. snappy's own `Finished meshing in = 2288.37 s` is the INNER clock and is the figure to
#: scale when projecting the snap itself (`PLATE_CONTROL_SNAP_STAGES` is read off that log); the
#: 40.13 s between them is mpirun launch and teardown. Mixing the two is a 40.13 s error, the same
#: shape as the 45.0%-against-44.7% denominator bug `runner` records.
DELIVERED_SNAP_STAGE_SECONDS: float = 2_328.5

#: NOT A CONSTANT HERE: the unnamed measurement and index block, 6,234.9 s on that run - the
#: interface measurement, the wall position against the CAD, the conformality check, the coupled
#: case and the index loop, none of which writes a stage log. It is 44.7% of this run's engine clock
#: and 2.7x its snap, and it is not mesh construction, which makes it the one lever on the budget
#: (see `BODYFIT_NONSNAP_SECONDS` below). `runner` carries the derivation and the block is timed
#: where it runs; nothing in this module would read a copy of the figure, and a constant nothing
#: reads is what this whole pass was written to remove.

#: WHAT THE CHAIN SPENDS WITH THE SNAP TAKEN OUT: 11,618.4 s, 3.227 h, 1.6137x the 2 h ceiling
#: Corintis call the maximum (their target is 1 h, which it is 3.2272x). DERIVED from the two
#: figures above, both of them the same run's.
#:
#: THE FINDING SURVIVES THE CORRECTION BUT NOT AT THE OLD SIZE. The retracted 15,669.5 was quoted
#: as "2.18x the ceiling ON ITS OWN"; the honest figure is 1.61x. A snap reduced to zero still
#: misses the ceiling, so body-fitting is still not the whole of what puts this route outside the
#: budget - but it misses by 1.61x and not by more than two, and the claim that "a free snap would
#: still miss it by more than a factor of two" is withdrawn.
#:
#: WHERE IT GOES, from the same ledger: 5,297.0 s in the 25 non-snap stages (`reconstructParMesh`
#: 1,028.3, `splitMeshRegions` 903.6, `refine8` 637.5, `zones` 598.2, `redistributePar` 492.4, the
#: two `checkMesh` 807.1 between them) and 6,234.9 s in the unnamed measurement and index block.
#: TAKE THAT BLOCK OUT AND THE REST IS 512.0 s OVER: 13,946.9 - 6,234.9 = 7,712.0 s, 1.0711x the
#: ceiling, and 5,383.5 s - 0.7477x, INSIDE it - with the snap stage out as well. The block that is
#: not mesh construction is the one that decides whether this route can be inside the budget at
#: all, which is the opposite of where a 15,669.5 s non-snap figure pointed.
BODYFIT_NONSNAP_SECONDS: float = DELIVERED_ENGINE_SECONDS - DELIVERED_SNAP_STAGE_SECONDS


def projected_baffled_build_hours() -> tuple[float, float, float]:
    """(best, median, worst) hours a BODY-FITTED plate build would take, end to end.

    `BODYFIT_NONSNAP_SECONDS` is this engine's measured cost with the snap taken out, and the snap
    is the only stage the baffles change - every other stage runs on the same lattice with the same
    cell count, which is what `BAFFLED_SNAP_MOTION_PASSES` and the invariant 246,624 cells in and
    out of all three rank counts establish. So the build is the one plus the other: 8.49 h at the
    most favourable of twelve draws, 9.31 h median, 12.59 h at the worst.

    WHAT READS THIS. `preflight.refuse_for_wall_fit` - the refusal that stops a baffled plan before
    the mesher - quotes it, because the cost of the attempt is why the refusal is worth having. It
    reports HOURS and not a verdict: the ceiling they are judged against is a customer's number
    (Corintis say 1 h, 2 h maximum) and not this engine's, and hard-coding one customer's budget as
    an engine constant is how a bar nobody can trace gets shipped.
    """
    return tuple((BODYFIT_NONSNAP_SECONDS + h * 3600.0) / 3600.0  # type: ignore[return-value]
                 for h in BAFFLED_PLATE_SNAP_HOURS)


#: HOW WIDE A FLOAT MAY MISS A BAND FACE AND STILL BE ON IT, in metres. 1 pm: the depth planes
#: this route lands on are measured off a CAD surface in millimetres and carried through a JSON
#: round trip, so a coordinate that is the same plane can differ in the last bit, while the planes
#: themselves are never closer together than the 19.978 um thin band.
BAND_TOL_M = 1e-12


def band_index(bands: list[dict], depth_m: float) -> int | None:
    """Which band of `Plan.bands()` a depth coordinate sits in, or None when it sits in none.

    THE RULE IS HALF-OPEN `[lo, hi)` WITH THE LAST BAND CLOSED, and it exists in one place because
    two callers had written it separately and both had written it wrong in the same direction - an
    epsilon added to an upper bound that is also the NEXT band's lower bound, so a coordinate
    exactly on a shared face satisfied both:

      `measure.wetted_area_by_band` tested `lo - tol <= d < hi + tol` per band, so every triangle
      whose centroid lands on a depth plane was added to the band below it AND the band above it.
      On the real Corintis coolant surface over the plate domain that is 14,237 of 52,332
      triangles, 26.3066% of the in-domain area, and it inflated `area_y` by 1.906618x - the
      floors and ceilings of this part ARE its depth planes, which is why they were chosen.

      `Plan.castellated_cells` matched a row to a band by `b["lo"] - tol <= row.lo < b["hi"] + tol`
      and took the FIRST match, so every row after the first was priced at the PREVIOUS band's
      depth cell. On the plate at level 4 that charged the 1.000 mm band at 93.75 um instead of
      62.5 um and the 25.363 mm band at 331.25 um instead of 792.59 um.

    WHAT EACH ONE WAS WORTH, SEPARATED, and the first report of this got the reader's share wrong.
    Measured on the plate's level-4 cut with the two readers coexisting under private names, so
    each bug could be turned on alone:

        both bugs                   62,244,697.8   1.7460x
        READER double-count alone   56,822,825.4   1.5939x
        PRICER off-by-one alone     41,071,943.2   1.1521x
        both fixed                  35,650,070.8   1.0000x

    The reader was reported as worth "a further 1.2525x". It is 1.5939x, read directly off the
    level-4 cut with only that bug on. 1.2525 is not the ratio of any two of the four figures above,
    so there is no pairing to point at; it was simply published wrong.

    THE TWO DO NOT MULTIPLY: 1.5939 x 1.1521 = 1.8363 against a measured 1.7460, 1.0517x apart. They
    are EXACTLY ADDITIVE instead, and the reason is that they act on DISJOINT terms of the same sum:

      the double-count only ever inflated `area_y` (1.906618x over the plate domain), because a
      triangle whose centroid lands on a depth plane is a triangle on one of this part's floors or
      ceilings - normal to y, which is WHY the plane is there - and its x and z projections are
      zero, so doubling it adds nothing to `area_x` or `area_z`;

      the off-by-one only ever moved the depth cell, and the `area_y` term is `area_y / (dx * dz)`,
      which has no depth cell in it. So the band shift cannot reach the term the double-count
      inflated, and the double-count cannot reach the terms the band shift re-priced.

    Measured, which is how that was established rather than argued: the reader adds 21,172,754.7
    cells of cut and the pricer adds 5,421,872.4, and the pricer's figure is 5,421,872.4 under the
    one-pass reader AND under the double-counting one - the same number to the last decimal.
    35,650,070.8 + 21,172,754.7 + 5,421,872.4 = 62,244,697.9, the both-bugs figure. Multiplying the
    two ratios invents the cross term: (1 + 0.5939)(1 + 0.1521) = 1.7460 + 0.0903, and the 0.0903 is
    the product of two offsets against one baseline, which is nothing that happened. (The first
    report of this said the two "partly cancel"; they do not cancel at all, they do not interact.)
    Either way nothing lets them be composed as a product: both are measured against the fixed code
    or not at all.

    Both are fixed by this function, and a test asserts the two callers agree with it.
    """
    if not bands:
        return None
    if (depth_m < float(bands[0]["lo"]) - BAND_TOL_M
            or depth_m > float(bands[-1]["hi"]) + BAND_TOL_M):
        return None
    for k, b in enumerate(bands[:-1]):
        if depth_m < float(b["hi"]) - BAND_TOL_M:
            return k
    return len(bands) - 1


#: `gmshToFoam`'s own figure, measured at 970 B/cell on an 8,028,776-cell mesh in 52.22 s, serial.
#: It does NOT apply to this route, which writes polyMesh directly. It is here so nobody reaches
#: for the wrong constant when the Gmsh route comes back as v2.
GMSH_TO_FOAM_BYTES_PER_CELL = 970.0


@dataclass(frozen=True)
class Axis:
    """One axis of the plan: where the cell starts coarse and how many halvings reach the target."""

    name: str                 # "x", "y" or "z"
    target_m: float           # the cell the fine box must end up with
    halvings: int             # how many times refineMesh doubles this axis inside the box

    @property
    def background_m(self) -> float:
        return self.target_m * (2 ** self.halvings)

    def __post_init__(self) -> None:
        if not math.isfinite(self.target_m) or self.target_m <= 0:
            raise ValueError(f"{self.name}: target cell must be a positive finite length, got "
                             f"{self.target_m}")
        if not 0 <= self.halvings <= 12:
            raise ValueError(f"{self.name}: {self.halvings} halvings is outside 0..12")


@dataclass(frozen=True)
class Box:
    """A named region of the domain that gets refined, in metres.

    ORDERED AND NON-EMPTY, checked on construction. An inverted or zero-extent box is not a smaller
    plan, it is a plan whose arithmetic is meaningless: a zero-extent domain divides to one cell per
    axis and passes every refusal in this module, and a fine box outside the domain still prices
    its full refined cell count. Both were reachable before this check and neither raised.
    """

    name: str
    lo: tuple[float, float, float]
    hi: tuple[float, float, float]

    def __post_init__(self) -> None:
        for i, ax in enumerate("xyz"):
            a, b = self.lo[i], self.hi[i]
            if not (math.isfinite(a) and math.isfinite(b)):
                raise ValueError(f"box {self.name!r}: {ax} bound is not finite ({a}, {b})")
            if b <= a:
                raise ValueError(f"box {self.name!r}: {ax} runs {a} to {b}, which is empty or "
                                 f"inverted. A box with no extent prices as one cell and passes "
                                 f"every refusal in this module")

    def extent(self) -> tuple[float, float, float]:
        return tuple(self.hi[i] - self.lo[i] for i in range(3))     # type: ignore[return-value]

    def volume(self) -> float:
        return math.prod(max(0.0, self.hi[i] - self.lo[i]) for i in range(3))

    def inside(self, other: Box, *, tol: float = 0.0) -> bool:
        """Is this box wholly within `other`."""
        return all(self.lo[i] >= other.lo[i] - tol and self.hi[i] <= other.hi[i] + tol
                   for i in range(3))


@dataclass(frozen=True)
class Refined:
    """A second box with its own per-axis halvings, for a material the fine box does not cover.

    WHY THIS EXISTS, measured. A plan used to carry exactly ONE fine box, so on the three-region
    deliverable - plate, coolant, chip - the chip got no refinement at all and lived at the
    background cell. Built end to end, every stage exited 0, `splitMeshRegions` reported 3 regions,
    and the chip region was ONE CELL: six faces, no internal faces. The only trace anywhere was
    `cellSet chipCells now size 1`, in a log no chain code reads.

    A silicon die is a conduction problem through its own thickness, so it needs its own ladder -
    typically a y refinement and nothing in x or z, which is the opposite shape from the coolant's.
    """

    box: Box
    halvings: tuple[int, int, int]

    def __post_init__(self) -> None:
        if len(self.halvings) != 3 or any(not 0 <= h <= 12 for h in self.halvings):
            raise ValueError(f"{self.box.name}: halvings {self.halvings} must be three counts in "
                             f"0..12")


@dataclass(frozen=True)
class Plan:
    """A sized body-fitted plan: the background, the boxes, and what it costs."""

    domain: Box
    axes: tuple[Axis, Axis, Axis]
    fine: Box
    #: Isotropic snappy levels on a named surface, for passages wide enough not to need anisotropy.
    #: The broad serpentine measures 2.112 mm, where the background already gives 4.26 across, so
    #: two isotropic levels bring it to 17.1 - and a 2.1 mm passage does not want a 7.74 um cell.
    surface_levels: int = 0
    #: Which axis a passage is narrow along, and which it is swept along. NAMED, because
    #: `cells_across` used to answer off the smallest target over all three axes, which let a plan
    #: that resolved its passage at 6.6 across report the depth axis's count instead and pass.
    across_axis: int = 0
    depth_axis: int = 1
    #: Further boxes with their own ladders - see `Refined`.
    extra: tuple[Refined, ...] = field(default_factory=tuple)
    #: The measured planes the background must land on, which makes this a BLOCK STACK and not a
    #: uniform background - see `bands`. THEY BELONG ON THE PLAN, because the stack's depth
    #: division count is the sum of the bands' rows and that is a different mesh from the uniform
    #: one: on the real plate 67,845,128 cells against the 52,950,580 the uniform arithmetic
    #: priced, 28.1% more, and `refuse_for_memory` was reading the uniform figure. A plan that
    #: does not know how it will be built cannot price what it will cost.
    depth_planes: tuple[float, ...] = field(default_factory=tuple)
    #: The CAD's wetted area, clipped to this domain, as `(lo, hi, area_x, area_y, area_z)` ONE
    #: ROW PER DEPTH BAND - `measure.wetted_area_by_band` builds it and a plan with no depth planes
    #: gets a single row over the whole domain. ONLY a castellated plan needs it, and it needs it
    #: because castellation's cost is an area and not a box, and because a BANDED background has a
    #: different depth cell in every band: on the real plate those run 62.5 to 792.6 um at level 4,
    #: and pricing the lot at the uniform figure under-counted a measured window by 2.1x while
    #: pricing it at the finest band over-counted the plate by 2.9x. See `castellated_cells`.
    #: Empty on every plan the ladder refines, which is every plan shipped before 14 Dec 2026.
    wetted_area_by_band_m2: tuple[tuple[float, float, float, float, float], ...] = field(
        default_factory=tuple)
    #: Fill the conjugate interface's faceZone BEFORE the snap, so `createZoneBaffles` has faces
    #: to baffle and the snap attracts them onto the CAD. THIS IS THE OTHER WAY TO BODY-FIT, and
    #: it is the cheap one: it changes no cell, adds no cell, and needs no level - the ladder
    #: builds the same lattice it always did and the interface moves off the axes inside it.
    #:
    #: WHY IT IS A FIELD ON THE PLAN AND NOT A KWARG BESIDE ONE. `castellate` was a payload literal
    #: sitting next to a `surface_levels` that could say the opposite, and nothing downstream could
    #: reconcile the two - see `native.stages`. The recipe a mesh is built with belongs to the plan
    #: that priced it, so `native.stages` reads this and nothing overrides it.
    #:
    #: MEASURED, on the delivered plate's own lattice (/home/rehaan/cust/pcase, 246,624 cells,
    #: background 483.653977 x bands x 399.998895 um, 6/0/2 halvings, 13.0000 cells across the
    #: 98.242214 um passage). The control arm and the baffled arm came out at 246,624 cells /
    #: 766,016 faces / 273,456 points IN AND OUT OF BOTH, and snappy logged `Created 35541
    #: baffles`.
    #:
    #: THE SPLIT IS THE 8-RANK BAFFLED ARM'S AND IS NOT THE CONTROL'S - this said "144,938 fluid +
    #: 101,686 solid either way with a 35,541-face interface, conformal to 1.387779e-17 m", which
    #: is the CONTROL's split and the CONTROL's conformality. The arm this field builds at the rank
    #: count `native.mesh_ranks` returns (/home/rehaan/cust/rbz/baf) splits 144,955 fluid + 101,669
    #: solid with a 35,564-face interface, conformal to 1.4304896e-17 m with its area equal to
    #: 1.9594542e-16 relative; the serial arm (rbz/rser) splits 144,950 + 101,674 with 35,549 at
    #: 1.5122969e-17 m and 0.0; the control (rbz/ctl) is the 144,938 + 101,686 / 35,541 /
    #: 1.3877788e-17 m / 1.8932158e-16 row. All three sum to 246,624 cells and all three are
    #: conformal.
    #:
    #: WHAT THE BAFFLES BUY is the only thing the customer asked for: 35.68% of the CAD's off-axis
    #: wall area kept at the 10 degree test - the arm's own 11.1273% off-axis share over the CAD's
    #: 31.1901% in the same box - against the staircase's 0.0000%.
    #:
    #: AND THE WALL IS 2.08x CLOSER TO THE CAD, NOT 45x. This said "the median wetted face 0.068 um
    #: from the CAD against the staircase's 3.057 um"; `measure.wall_position_error` over the WHOLE
    #: `fluid_to_solid` patch (band=None, exact point-to-triangle distance to the staged
    #: `fluid.stl`) reproduces neither, and its median reads the STAIRCASE as the better wall -
    #: 3.842e-14 m against the baffled arm's 1.116e-13 m - because the axis-parallel majority of
    #: this patch sits on the CAD whatever the snap does. The figure that moves is the
    #: area-weighted mean, which is what a conjugate case feels: 8.555 um against the staircase's
    #: 17.811 um, p95 11.925 um against 39.937 um.
    baffled: bool = False
    notes: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if len(self.axes) != 3:
            raise ValueError(f"a plan has three axes, got {len(self.axes)}")
        if self.across_axis == self.depth_axis or not all(
                0 <= i <= 2 for i in (self.across_axis, self.depth_axis)):
            raise ValueError(f"across_axis {self.across_axis} and depth_axis {self.depth_axis} "
                             f"must differ and be in 0..2")
        lo, hi = self.domain.lo[self.depth_axis], self.domain.hi[self.depth_axis]
        for p in self.depth_planes:
            if not math.isfinite(p) or not lo - 1e-12 <= p <= hi + 1e-12:
                raise ValueError(
                    f"depth plane {p} is not inside the domain's "
                    f"{self.axes[self.depth_axis].name} "
                    f"range {lo} .. {hi}. blockMesh cannot put a block face outside the block, so "
                    f"this plan would price a mesh the run cannot build")
        for row in self.wetted_area_by_band_m2:
            if len(row) != 5:
                raise ValueError(
                    f"wetted_area_by_band_m2 rows are (lo, hi, area_x, area_y, area_z), got "
                    f"{len(row)} values. `castellated_cells` reads them positionally and a short "
                    f"row would price the mesh off the wrong axis")
            if not (row[1] > row[0]):
                raise ValueError(
                    f"wetted_area_by_band_m2 row runs {row[0]} to {row[1]}, which is empty or "
                    f"inverted, so no band of this plan would ever match it and its area would be "
                    f"priced at nothing")
        if int(self.surface_levels) > 0 and any(a.halvings for a in self.axes):
            raise ValueError(
                f"surface_levels is {self.surface_levels} and the ladder asks for halvings "
                f"{tuple(a.halvings for a in self.axes)}. snappy aborts in hexRef8 - "
                f"`danglingCellRefine`, no dict control - on a mesh `refineMesh` has left "
                f"transition cells in, so castellation and the ladder cannot both run. Pick one: "
                f"`plan_castellated` for the levels, `plan_for_passages` for the ladder")
        if self.baffled and self.castellated:
            # THE TWO MECHANISMS ARE ALTERNATIVES AND NOT A STACK. Castellation MAKES the
            # interface faceZone as it cuts, and snappy baffles that zone itself - which is why
            # the castellated arms snapped without anything being pre-filled. Filling a zone
            # beforehand on a mesh hexRef8 is about to split renumbers every face in it, and
            # nothing has ever been run that way. Each one reaches the wall on its own: the
            # baffles at zero extra cells on the ladder's lattice, castellation at 4.151x.
            raise ValueError(
                f"this plan asks for the pre-snap faceZone AND surface level "
                f"{self.surface_levels}. Castellation builds the interface faceZone itself as it "
                f"cuts and baffles that, so a zone filled before it is one hexRef8 renumbers, and "
                f"no mesh has been built that way. Pick one: `baffled` on the ladder's own "
                f"lattice costs no cells, `plan_castellated` costs 4.151x and no level")
        for b in (self.fine, *(r.box for r in self.extra)):
            if not b.inside(self.domain):
                raise ValueError(
                    f"box {b.name!r} {b.lo} .. {b.hi} is not inside the domain "
                    f"{self.domain.lo} .. {self.domain.hi}. `boxToCell` selects nothing outside "
                    f"the mesh, so this plan would price cells the run cannot build")

    @property
    def background_m(self) -> tuple[float, float, float]:
        return tuple(a.background_m for a in self.axes)             # type: ignore[return-value]

    @property
    def target_m(self) -> tuple[float, float, float]:
        return tuple(a.target_m for a in self.axes)                 # type: ignore[return-value]

    def divisions(self) -> tuple[int, int, int]:
        """blockMesh divisions for the background, over the whole domain."""
        ext = self.domain.extent()
        return tuple(max(1, round(ext[i] / self.axes[i].background_m))
                     for i in range(3))                             # type: ignore[return-value]

    @property
    def delivered_background_m(self) -> tuple[float, float, float]:
        """The background cell blockMesh ACTUALLY builds: the domain over an integer count."""
        ext, d = self.domain.extent(), self.divisions()
        return tuple(ext[i] / d[i] for i in range(3))               # type: ignore[return-value]

    @property
    def delivered_m(self) -> tuple[float, float, float]:
        """The fine cell the mesh ACTUALLY gets, per axis.

        THE ONLY CELL SIZE ANYTHING DOWNSTREAM MAY QUOTE. `target_m` is a request; this is what
        `extent / round(extent / background) / 2 ** halvings` comes to. On the 805 um probe window
        the two differ by 8.3858 um against 7.7408, which is 12.00 cells across a 100.63 um channel
        and not the 13.00 that was published - the window is 6.500000 background cells, a perfect
        rounding tie, so 13 was not reachable at all.
        """
        bg = self.delivered_background_m
        return tuple(bg[i] / (2 ** self.axes[i].halvings)
                     for i in range(3))                             # type: ignore[return-value]

    @property
    def wall_cell_m(self) -> tuple[float, float, float]:
        """The cell AT THE SNAPPED SURFACE, which is `delivered_m` only when nothing is castellated.

        `surface_levels` is an ISOTROPIC snappy level on every zoned surface, and hexRef8 halves
        all three axes at every level. So a castellated plan's cell at the wall is
        `delivered_m / 2 ** surface_levels` per axis, and `delivered_m` is the cell the mesh keeps
        AWAY from the surface. Nothing in this module read the difference, which made two separate
        numbers wrong on any plan with a level on it:

          `dicts.min_vol_for` built `minVol` out of `delivered_m`, so on the measured window arm D
          (background 120.91 x 11836.0 x 1600.0 um, level 4, wall cell 7.5571 x 739.75 x 99.9997
          um) the dict carried minVol 3.82e-14 against a face-pyramid volume of 9.32e-14 - a floor
          at 41% of a HEALTHY cell, where MIN_VOL_SAFETY asks for 0.01%. 4096x too strict, and the
          run it was measured on finished with 1,908 illegal faces, max non-orthogonality 88.26 and
          max skewness 9.99;

          `cells_across` divided the passage by `delivered_m`, so the same plan reported 0.81 cells
          across a 98.2422 um passage when the mesh delivers 13.00.

        The aspect ratio is what makes this route work at all: hexRef8 preserves the background's
        own aspect at every level, so a background sized at `delivered * 2 ** levels` reaches an
        ANISOTROPIC target with snappy's own isotropic castellation and no `refineMesh` pass -
        measured on the real Corintis surface at 13.0000 cells across the passage. See
        `plan_castellated`.
        """
        lv = 2 ** int(self.surface_levels)
        d = self.delivered_m
        return tuple(d[i] / lv for i in range(3))                   # type: ignore[return-value]

    @property
    def castellated(self) -> bool:
        """Does this plan get its LOCAL refinement from snappy instead of from `refineMesh`.

        The two are mutually exclusive on this route and that is the whole of why the body-fitted
        wall was unreachable - see `native.stages`. A plan with a level on its surfaces and no
        halvings on any axis emits no `refineMesh` stage at all, so there are no transition cells
        for `hexRef8`'s `danglingCellRefine` to abort on.
        """
        return int(self.surface_levels) > 0 and not any(a.halvings for a in self.axes)

    def bands(self, depth_planes: tuple[float, ...] | None = None) -> list[dict]:
        """What a BLOCK STACK actually builds, band by band, which is not what `delivered_m` says.

        `dicts.block_mesh(depth_planes=...)` writes one block per band so every measured plane is a
        cell face, and it has to give each band a WHOLE number of rows. So the depth axis's cell is
        per band, and `delivered_m` - which is the uniform-background figure - stops being the
        cell the mesh has. Measured on the real plate with the chip interface, the coolant floor
        and its ceiling named:

            band                       extent      rows   row        the band s own cell
            20.1102 .. 20.130178 mm     19.978 um    1     19.978 um   19.978 um  (thin)
            20.130178 .. 21.610178    1480.000       4    370.000     370.000
            21.610178 .. 23.110178    1500.000       4    375.000      93.750  <- the fin band, 16 cells
            23.110178 .. 61.9462    38836.022      91    426.769     426.769

        The halvings apply only INSIDE the fine box, so only the fin band divides further.
        So the fin band comes out at **16 cells of 93.750 um** where the plan asked for 14 of
        107.143 and reports 106.724. Same class of error as the headline one, one axis over: a
        number that was chosen rather than read.

        AND 14 IS UNREACHABLE AT TWO HALVINGS, which is arithmetic and not bad luck: the band gets
        `rows` background rows and `rows * 2 ** halvings` cells, so the count through the depth is
        always a multiple of `2 ** halvings`. 14 is not a multiple of 4. 16 is more than was asked
        for and therefore fine; what is not fine is reporting 14.

        SO THIS IS THE ONLY DESCRIPTION OF A BANDED DEPTH CELL, and `delivered_m` is not one: on
        the axis the planes sit on it is the uniform-background figure and no band has it.

        WHICH WAY A BAND MISSES DEPENDS ON WHETHER IT IS IN THE FINE BOX, and the unqualified
        claim that stood here - "a band's cell is never coarser than `target_m[depth_axis]`" - is
        true of `in_fine` bands only. There, `rows = ceil(extent / background)` leaves
        `row_m <= background` and the halvings then divide that further, so the cell cannot be
        coarser than the target. OUTSIDE the fine box nothing divides the row (`g = 1` below), so
        the cell IS the row and it is coarser than the target by up to `2 ** halvings` - which is
        the BACKGROUND, the cell the surrounding metal is meant to get, and not a miss. Measured on
        the delivered plate's own planes, 16 Dec 2026, on the commensurate domain `compose` builds:
        the four bands are 19.978, 370.000, 93.750 and 423.913 um against a 107.143 um target, and
        TWO OF THE FOUR are 3.45x and 3.96x coarser than it - both of them outside the fine box.

        `refuse_for_depth_planes` used to state the gap as a REFUSAL; it had no caller in `src/`,
        it fired on every banded plan this route builds (the delivered plate included, on both of
        its arms), and every state IT could reach is one the stack meshes FINER than asked -
        because its cell arm judged `in_fine` bands only (`if not b["in_fine"]: continue`) and its
        thin arm fires on a band given ONE row, which is finer again. So it is deleted and this is
        what reports the stack.

        `ROWS ARE ROUNDED UP`, not to nearest, because the background cell is a CEILING: it is the
        coarsest the surrounding metal may be. Rounding to nearest gave the 1,480 um band three
        rows of 493.333 um, which is 23% coarser than the 400 um it was sized for.
        """
        planes = self.depth_planes if depth_planes is None else depth_planes
        lo, hi = self.domain.lo[self.depth_axis], self.domain.hi[self.depth_axis]
        levels = sorted({float(lo), float(hi), *(float(p) for p in planes)})
        bg = self.axes[self.depth_axis].background_m
        gain = 2 ** self.axes[self.depth_axis].halvings
        flo = self.fine.lo[self.depth_axis]
        fhi = self.fine.hi[self.depth_axis]
        out = []
        for a, b in zip(levels[:-1], levels[1:]):
            rows = max(1, math.ceil((b - a) / bg - 1e-9))
            # The halvings apply ONLY inside the fine box, so outside it a band's cell is
            # its row and nothing divides it further.
            inside = a >= flo - 1e-12 and b <= fhi + 1e-12
            g = gain if inside else 1
            out.append({"lo": a, "hi": b, "extent_m": b - a, "rows": rows,
                        "row_m": (b - a) / rows,
                        "in_fine": inside,
                        "cell_m": (b - a) / rows / g,
                        "cells": rows * g,
                        "thin": (b - a) < bg / 2})
        return out

    def lattice(self) -> tuple[dict, ...]:
        """Per axis: the integer count blockMesh is given, and the pitch that count delivers.

        THE 497-VERSUS-500 FACT, visible before anything is meshed. Nothing in `target_m`,
        `background_m` or `grid_fit` shows an integer, so a plan that asks for a 100.6300 um
        background and gets 100.603622 um reads as -0.03% and looks like rounding noise. It is not
        noise, it is which integer `round(extent / background)` landed on, and the only way to see
        that is to print the integer.

        MEASURED on the delivered plate, 2026-12-02, through this module on the driver's own
        arguments: the z axis is 50.000000 mm of domain, the background asked is 100.630000 um,
        `round` takes 496.869 to **497**, and the delivered pitch is 100.603622 um. The CAD's
        z-normal coolant walls in that band are on an exact 100.000 um grid, so that +0.603622 um
        per 100 um beat walks half a cell in 8.33 mm of z and the worst wall face measured
        49.698342 um against a 1.0 um bar. The same domain at **500** divisions delivers exactly
        100.000000 um. One integer is the whole defect and it was never printed.

        `divisions` is the STACK's count - the same `stack_divisions()` that `describe` and
        `stack_cells` read - so this is not a second source of truth. AND ON THE DEPTH AXIS OF A
        PLAN WITH DEPTH PLANES THERE IS NO SINGLE DELIVERED PITCH, so `pitch_m` is None there and
        `bands()` is the answer. Measured on the same plate: the depth axis takes 33 rows where
        `divisions()` says 32, and the three bands come out 107.130, 100.000 and 107.130 um, none
        of which is the 107.1357 um `delivered_background_m` divides to.
        """
        d, ext = self.stack_divisions(), self.domain.extent()
        out = []
        for i in range(3):
            banded = bool(self.depth_planes) and i == self.depth_axis
            asked = self.axes[i].background_m
            pitch = None if banded else ext[i] / d[i]
            out.append({
                "name": self.axes[i].name,
                "divisions": d[i],
                "asked_m": asked,
                "pitch_m": pitch,
                "error": None if pitch is None else pitch / asked - 1.0,
                "cell_m": None if pitch is None else pitch / (2 ** self.axes[i].halvings),
                "banded": banded,
            })
        return tuple(out)

    def grid_fit(self) -> tuple[tuple[str, float, float, float], ...]:
        """Per axis: (name, target, delivered, signed relative error)."""
        got = self.delivered_m
        return tuple((self.axes[i].name, self.axes[i].target_m, got[i],
                      got[i] / self.axes[i].target_m - 1.0) for i in range(3))

    def background_cells(self) -> int:
        d = self.divisions()
        return d[0] * d[1] * d[2]

    def _centres_in(self, box: Box) -> tuple[int, int, int]:
        """How many background cell CENTRES fall inside a box, per axis.

        EXACT, where this used to be `round(extent / background)` and over-counted by 27.8% on the
        real plate: `boxToCell` selects a cell when its CENTRE is inside the box, and a span of 3.5
        background cells rounds to 4 while the grid offers 3. Measured against the mesher itself on
        the probe case: the rounding form predicted 16 cells and `refineMesh` read 8 from the set.

        The centres are at `domain.lo + (k + 0.5) * h` with `h = extent / divisions`, so the count
        is an integer range and not an estimate. A relative epsilon keeps a centre that lands
        exactly on a bound from flipping on the last bit - OpenFOAM's `boundBox::contains` is
        inclusive, so an exact hit is IN.
        """
        d, L, ext = self.divisions(), self.domain.lo, self.domain.extent()
        out = []
        for i in range(3):
            h = ext[i] / d[i]
            eps = 1e-9
            k_lo = math.ceil((box.lo[i] - L[i]) / h - 0.5 - eps)
            k_hi = math.floor((box.hi[i] - L[i]) / h - 0.5 + eps)
            k_lo, k_hi = max(0, k_lo), min(d[i] - 1, k_hi)
            out.append(max(0, k_hi - k_lo + 1))
        return tuple(out)                                           # type: ignore[return-value]

    def fine_box_divisions(self) -> tuple[int, int, int]:
        """How many BACKGROUND cells the fine box spans - see `_centres_in`."""
        return self._centres_in(self.fine)

    def fine_cells(self) -> int:
        """Cells inside the fine box after every per-axis refinement."""
        d = self.fine_box_divisions()
        gain = 2 ** sum(a.halvings for a in self.axes)
        return d[0] * d[1] * d[2] * gain

    def extra_cells(self) -> int:
        """Cells the extra boxes add beyond the coarse cells they replace."""
        total = 0
        for r in self.extra:
            d = self._centres_in(r.box)
            coarse = d[0] * d[1] * d[2]
            total += coarse * (2 ** sum(r.halvings)) - coarse
        return total

    def stack_divisions(self) -> tuple[int, int, int]:
        """The division counts a BLOCK STACK builds: the bands' rows summed on the depth axis.

        x and z are uniform so their counts are `divisions()`. The depth axis is not: each band
        takes a whole number of rows and the stack's count is their sum. On the real plate that is
        100 rows where `divisions()` says 98, because `ceil` on four bands adds two.
        """
        d = list(self.divisions())
        if self.depth_planes:
            d[self.depth_axis] = sum(b["rows"] for b in self.bands())
        return tuple(d)                                             # type: ignore[return-value]

    def stack_cells(self) -> int:
        """Cells the chain actually builds, given this plan's depth planes.

        THE NUMBER THAT DECIDES WHETHER THE PLATE FITS ON A MACHINE, and it is not
        `background_cells() - coarse + fine_cells()`, because that arithmetic prices a uniform
        background and `dicts.block_mesh` writes a stack. Two things differ:

          the depth division count is the sum of the bands' rows, not `round(extent/background)`;

          the fine box spans EXACTLY the rows of the bands inside it, which is not
          `_centres_in(fine)` on the depth axis - the fine box's own faces are depth planes, so no
          cell centre has to be guessed. On the plate `_centres_in` takes 3 rows where the stack
          takes 4, which under-covers the 1.5 mm fin band by 208 um and under-counts the mesh.

        Measured, real plate, planes at the chip interface, the coolant floor and its ceiling:
        67,845,128 cells against 52,950,580 uniform - 28.1% more, 109.2 GB against 85.3 GB at
        1,610 B/cell. The uniform figure is what `refuse_for_memory` used to read, so a plan that
        needed a 137 GB box was being priced at 107.
        """
        if not self.depth_planes:
            return self.total_cells()
        bands = self.bands()
        rows_fine = sum(b["rows"] for b in bands if b["in_fine"])
        d = self.stack_divisions()
        fine_span = list(self._centres_in(self.fine))
        fine_span[self.depth_axis] = rows_fine
        gain = 2 ** sum(a.halvings for a in self.axes)
        background = math.prod(d)
        coarse = math.prod(fine_span)
        return background - coarse + coarse * gain + self.extra_cells()

    def coverage(self) -> dict:
        """Where this plan's domain sits relative to the surfaces it is meant to zone.

        TWO NUMBERS PER BOX, read on every run. The REFUSAL is `refuse_for_domain_placement`, in
        `preflight.check_plan`, and it is taken against the measured surface bounds rather than
        against these boxes - because `plan_castellated` sets `fine = domain` and this reading then
        has nothing to compare, which is the blind spot the paragraph below names. This is the
        reading that is LOGGED, on both kinds of plan, beside the refusal.

        `window_inside` is the share of the domain's x-z footprint inside the box; `surface_held` is
        the share of the box the domain contains. The pair is what tells a domain on the part from a
        domain next to it: a domain with the fin field's exact SIZE at an origin 42.03 mm along x
        from where the fin field starts passes the resolution check, the grid fit, the zone rule,
        the depth-plane check and the memory check, and then meshes blank metal for five hours and
        fifty minutes.

        The boxes are the plan's OWN: `fine` and each `extra` box, which is where this route's local
        refinement goes. Nothing is passed in, so there is no way for a caller to forget it.

        A BOX THAT IS THE DOMAIN IS LEFT OUT RATHER THAN SCORED 100%. `plan_castellated` sets
        `fine = domain`, because castellation IS its local refinement and it has no refined box; a
        domain compared against itself reads 1.0, and 1.0 here reads as "the domain is on the part"
        when it says nothing at all. An empty answer is the honest one.
        """
        boxes = {self.fine.name: self.fine, **{r.box.name: r.box for r in self.extra}}
        bounds = {n: (b.lo, b.hi) for n, b in boxes.items()
                  if (b.lo, b.hi) != (self.domain.lo, self.domain.hi)}
        return {"window_inside": {k: round(v, 6)
                                  for k, v in window_inside(self.domain, bounds).items()},
                "surface_held": {k: round(v, 6)
                                 for k, v in surface_held(self.domain, bounds).items()}}

    def castellated_cells(self) -> int:
        """What snappy's own castellation adds, which no box arithmetic in this module can see.

        A CASTELLATED PLAN IS PRICED BY WETTED AREA AND NOT BY A BOX. `fine_cells` multiplies a
        box's background cells by `2 ** sum(halvings)`; castellation refines the cells the SURFACE
        cuts and a buffer around them, so its cost is an area divided by a cell's cross-section.
        With `surface_levels` ignored, every one of `uniform_cells`, `stack_cells`, `total_cells`,
        `peak_bytes` and therefore `refuse_for_memory` priced a castellated plan as if the levels
        were free - on the real plate at level 4, the 601,216-cell block stack this plan is without
        the area against the 345,840,914 the area gives (`CASTELLATED_PLATE_PRICE`).

        THAT FIGURE IS ARITHMETIC AND NOT A MEASUREMENT, and the note here used to call the figure
        it carried "measured". Nothing at plate scale has ever been built on this route at this
        recipe. The largest castellated mesh that exists on this part is arm B6's 6,836,109 cells on
        a 3.869 x 11.836 x 3.200 mm window; everything at plate scale is a measured area times a
        measured shell factor. `CASTELLATED_PLATE_PRICE` is the whole level table and the only one
        this tree quotes; the "515,328-cell background" that stood here belongs to no level of
        either pass - the sizing pass on the raw domain prices level 4 at 257,664 cells and the plan
        that gets built carries a 601,216-cell stack.

        THE ARITHMETIC, and every term is a reading. A triangle of area `a` and unit normal `u`
        cuts about `a * (|u.x|/(dy*dz) + |u.y|/(dx*dz) + |u.z|/(dx*dy))` cells of the wall cell
        `(dx, dy, dz)` - one term per axis, because an oblique face crosses cells on more than one
        at once. `measure.wetted_area_by_band` has already done the `a * |u.i|` projection, so the
        three areas in a row are divided here and summed; they do not add up to the surface area and
        are not meant to. The BUFFER around it is `nCellsBetweenLevels` cells deep at every level, so the built
        shell is a multiple of the cut count, and that multiple is measured rather than derived:

        `SHELL_CELLS_PER_CUT` carries that multiple and the FOUR arms it was read off (this said
        five, which the constant's own note had already corrected: D3 and D4 are one mesh), and it is
        the TOP of their range because this figure gates a run against a machine and under-counting
        is the unsafe direction. Every plate figure derived from it is in `CASTELLATED_PLATE_PRICE`,
        which is also where the two unreproducible tables this tree used to carry are accounted for.

        AND IT IS BAND BY BAND, because a block STACK has a different depth cell in every band and
        the wetted area is not spread evenly down the depth axis. On the real plate at level 4 the
        bands' wall cells run 62.5, 93.75, 252.25, 331.25 and 792.59 um: pricing every triangle at
        the uniform `wall_cell_m` figure prices the measured window at 108,313 cells against the
        208,490 it built, 1.92x UNDER, and pricing them all at the finest band takes the plate's cut
        from 35,650,070 to 67,449,348, 1.89x over. Each row is matched to its band by `band_index`,
        which is also where the off-by-one this used to carry is written down: a `+1e-12` on an
        upper bound that is also the next band's lower bound charged every row after the first to
        the band BELOW it, and on the plate at level 4 that priced the 1.000 mm band's wall at
        93.75 um instead of 62.5 and the 25.363 mm band's at 331.25 instead of 792.59.

        With `wetted_area_by_band_m2` unset this returns 0 and the plan prices as it always did -
        correct for every plan with no level on it. `measure.wetted_area_by_band` fills it.
        """
        if not self.castellated or not self.wetted_area_by_band_m2:
            return 0
        lv = 2 ** int(self.surface_levels)
        bands = self.bands() if self.depth_planes else []
        cut = 0.0
        for lo, hi, *areas in self.wetted_area_by_band_m2:
            # THE CELL IS BUILT BY AXIS AND NOT BY POSITION. This unpacked `dx, _dy, dz` and then
            # substituted the band cell for `dy`, which is the right cell only when the depth axis
            # IS y: on `depth_axis` 0 or 2 two of the three cross-sections below divided by the
            # wrong pair. `geometry.choose_axes` picks the depth axis from the part's thinnest
            # extent, so which axis it is is the CAD's choice and not this module's.
            #
            # HOW BIG IT WAS DEPENDS ON WHAT THE AREA IS ON, and the note that stood here quoted
            # one condition beside the other one's numbers. On a 10 mm cube with wall cell
            # (10.0000, 416.6667, 80.6452) um, both read off the committed code at level 4:
            #
            #     area on x ALONE (the row the per-axis test builds, commented there as
            #     "x-normal area and nothing else"):
            #         depth_axis 1  9,927    2  79,421 (8.0005x)    0  615,516 (62.0042x)
            #     area on ALL THREE axes (5e-5, 3e-5, 2e-5 m2):
            #         depth_axis 1  410,013  2  694,937 (1.6949x)   0  2,892,925 (7.0557x)
            #
            # The old note said "x-normal area only" and printed the all-three row, which
            # understates the defect 4.7x at `depth_axis` 2 and 8.8x at `depth_axis` 0 on the very
            # case it names. The all-three row is the SMALLER spread because the `area_y` and
            # `area_z` terms are priced off cross-sections the positional unpack happened to get
            # right, so they dilute the one it got wrong. This line prices every area off the
            # cross-section perpendicular to its own axis, so all three columns are now one number
            # (9,927 and 410,013) whatever the plan calls its depth.
            cell = list(self.wall_cell_m)
            k = band_index(bands, 0.5 * (float(lo) + float(hi)))
            if k is not None:
                b = bands[k]
                cell[self.depth_axis] = (b["hi"] - b["lo"]) / b["rows"] / lv
            for i in range(3):
                j, m = (a for a in range(3) if a != i)
                cut += areas[i] / (cell[j] * cell[m])
        return int(cut * SHELL_CELLS_PER_CUT)

    def total_cells(self) -> int:
        """What this plan costs: the stack's count when it has depth planes, else the uniform one.

        `stack_cells` is the real figure and `uniform_cells` is the one this used to return in
        every case. Everything that prices a plan - `peak_bytes`, `refuse_for_memory`, `describe`,
        the preflight facts - reads THIS, so a plan carrying depth planes is priced as the mesh it
        will become.

        AND `castellated_cells` ON TOP, for the same reason: a plan whose local refinement comes
        from snappy instead of from `refineMesh` has a cost no box in this module describes.
        """
        base = self.stack_cells() if self.depth_planes else self.uniform_cells()
        return base + self.castellated_cells()

    def uniform_cells(self) -> int:
        """The background, with each refined box's coarse cells replaced by its refined ones.

        An ESTIMATE, and deliberately a slight under-count: refineMesh leaves polyhedral transition
        cells at the boundary of each refined set, measured at 2.2% of a small probe's cells
        (25,000 -> 25,357 -> 26,022 -> 27,320 over three x-only refinements). The estimate is used
        to refuse plans that cannot fit, so under-counting is the unsafe direction and
        `refuse_for_memory` carries a margin for it.
        """
        d = self.fine_box_divisions()
        return (self.background_cells() - d[0] * d[1] * d[2] + self.fine_cells()
                + self.extra_cells())

    def cells_across(self, passage_m: float) -> float:
        """Cells across a passage of this width, at the DELIVERED cell on the ACROSS axis.

        Two corrections live in this one line. It reads `delivered_m` and not `target_m`, because
        blockMesh builds the domain over an integer count and the two differ. And it reads the
        across axis by name and not `min()` over all three, because the smallest target can belong
        to another axis entirely - which let a plan resolving its passage at 6.6 report the depth
        axis's count and clear the floor.

        This is an arithmetic prediction. What the mesh DELIVERS is measured by a chord scan over
        the mesh's own point pitch - `measure.cells_across` with `measure.cell_pitch` - and never
        by dividing a width by a cell this module chose.

        AND IT READS `wall_cell_m`, NOT `delivered_m`. A passage is resolved by the cell at its
        WALL, and on a castellated plan those differ by `2 ** surface_levels`: the measured window
        arm D reported 0.81 cells across a 98.2422 um passage off `delivered_m` and the mesh came
        back with 13.00. The two properties are the same thing when no surface carries a level,
        which is every plan this route has shipped so far.
        """
        return passage_m / self.wall_cell_m[self.across_axis]

    def width_quantisation(self, passage_m: float) -> list[tuple[int, float, float]]:
        """The whole-cell widths this mesh can give a passage, as (cells, width, relative bias).

        THIS IS THE WHOLE WIDTH STORY ON THIS ROUTE, and it replaces a wrong explanation.
        `castellate false` leaves a fixed grid, so a channel comes out a WHOLE NUMBER of delivered
        cells and nothing in between. Which whole numbers are available, and how far each sits from
        the real channel, is decided by the delivered cell - which is decided by the domain's
        integer division count.

        Measured on two windows of the same part, same recipe, same target cell:

            window      raw divisions   taken   delivered cell   12 cells      13 cells
            4 pitches      6.49998        6        8.385813 um   100.630 um    109.016 um
                                                                 -0.000%       +8.333%
            5x            32.49992       32        7.861699 um    94.340 um    102.202 um
                                                                 -6.250%       +1.562%

        and the measured mesh at 5x came out 78.9% at 102.20 um and 21.1% at 94.34 - which is
        13 cells and 12 cells of its own delivered cell, to four digits. The two populations sit
        7.86 um apart and the delivered cell is 7.8617 um.

        So the +1.56% median width bias that was published against this route is NOT a property of
        the route. It is a property of that probe window: 805.038 um of domain rounds to 6
        divisions and 4,025.19 um rounds to 32, and those two integers give cells 6.2% apart. The
        earlier explanation - "the part's own pitch varies +-1% and the grid phase drifts a whole
        cell over forty pitches" - does not survive the arithmetic, because both populations are
        exact multiples of one cell.

        AND THE SPREAD IS NOT THIS. Commensurability sets the median; the part's own pitch
        variation sets the spread. Measured: at 32 pitches the widths are ONE population at
        CV 0.00%, and at 64 pitches, with the SAME cell commensurate to -0.0002%, they are TWO at
        CV 2.16% - because the part's measured pitch runs 99.53 to 101.52 um and that accumulates
        against a fixed grid until it passes half a cell. So the first explanation this route was
        given (the pitch varies and the phase drifts) and the second (the delivered cell changed)
        are BOTH right, about different halves of the measurement, and neither alone accounts for
        it. See `commensurate_domain`.
        """
        cell = self.wall_cell_m[self.across_axis]
        n = passage_m / cell
        return [(k, k * cell, k * cell / passage_m - 1.0)
                for k in range(max(1, int(n) - 1), int(n) + 3)]

    def peak_bytes(self) -> float:
        return self.total_cells() * PEAK_BYTES_PER_CELL

    def describe(self) -> list[str]:
        # The stack s counts where there is a stack, so this never prints two counts for one mesh.
        d, fd = self.stack_divisions(), list(self.fine_box_divisions())
        if self.depth_planes:
            # THE STACK S OWN SPAN, not _centres_in: the fine box faces ARE depth planes, so its
            # rows are counted and not guessed, and printing the guess beside the stack total
            # would be a second source of truth for the same mesh.
            fd[self.depth_axis] = sum(b["rows"] for b in self.bands() if b["in_fine"])
        bg = self.delivered_background_m
        got = self.delivered_m
        out = [
            "domain      {:.3f} x {:.3f} x {:.3f} mm".format(*tuple(v * 1e3 for v in self.domain.extent())),
            "background  %.2f x %.2f x %.2f um  (%d x %d x %d = %s cells)"
            % (bg[0] * 1e6, bg[1] * 1e6, bg[2] * 1e6, d[0], d[1], d[2],
               f"{math.prod(d):,}"),
            "cell        %.4f x %.4f x %.4f um DELIVERED  (halvings %d / %d / %d)"
            % (got[0] * 1e6, got[1] * 1e6, got[2] * 1e6, *[a.halvings for a in self.axes]),
            "            asked for %.4f x %.4f x %.4f um, off by %+.2f%% / %+.2f%% / %+.2f%%"
            % (*tuple(v * 1e6 for v in self.target_m), *tuple(100 * g[3] for g in self.grid_fit())),
        ]
        # THE INTEGER DIVISION COUNT BESIDE THE PITCH IT DELIVERS - see `lattice`. Everything
        # above this prints a length, and the defect this reports is which integer `round` chose.
        for ax in self.lattice():
            if ax["banded"]:
                out.append(
                    "lattice     {} {:4d} row(s) over {} band(s), {:10.6f} um asked - a band "
                    "takes a whole number of rows, so the pitch is per band in the table "
                    "below".format(ax["name"], ax["divisions"], len(self.bands()),
                                   ax["asked_m"] * 1e6))
            else:
                out.append(
                    "lattice     {} {:4d} x {:10.6f} um DELIVERED = {:10.6f} mm  ({:10.6f} um "
                    "asked, {:+.4f}%)  fine cell {:10.6f} um".format(
                        ax["name"], ax["divisions"], ax["pitch_m"] * 1e6,
                        ax["divisions"] * ax["pitch_m"] * 1e3, ax["asked_m"] * 1e6,
                        100 * ax["error"], ax["cell_m"] * 1e6))
        out += [
            "fine box    %-12s %.2f x %.2f x %.2f mm  (%d x %d x %d coarse -> %s cells)"
            % (self.fine.name, *[v * 1e3 for v in self.fine.extent()], *fd,
               f"{math.prod(fd) * 2 ** sum(a.halvings for a in self.axes):,}"),
        ]
        for r in self.extra:
            e = self._centres_in(r.box)
            out.append("extra box   %-12s %.2f x %.2f x %.2f mm  (%d x %d x %d coarse, halvings "
                       "%d / %d / %d)"
                       % (r.box.name, *[v * 1e3 for v in r.box.extent()], e[0], e[1], e[2],
                          *r.halvings))
        if self.depth_planes:
            sd = self.stack_divisions()
            out.append(
                "block stack {} band(s) on {} named plane(s), {} x {} x {} rows  "
                "(the uniform arithmetic prices {} cells, {:.1f}% low)".format(
                    len(self.bands()), len(self.depth_planes), sd[0], sd[1], sd[2],
                    f"{self.uniform_cells():,}",
                    100 * (1.0 - self.uniform_cells() / self.stack_cells())))
            for b in self.bands():
                out.append(
                    "            {:10.6f} .. {:10.6f} mm  {:8.3f} um in {:3d} row(s) of "
                    "{:8.3f} um -> {:4d} cell(s) of {:8.3f} um{}{}".format(
                        b["lo"] * 1e3, b["hi"] * 1e3, b["extent_m"] * 1e6, b["rows"],
                        b["row_m"] * 1e6, b["cells"], b["cell_m"] * 1e6,
                        "  FINE" if b["in_fine"] else "", "  THIN" if b["thin"] else ""))
        out.append("total       {} cells, peak {:.1f} GB at {:.0f} B/cell".format(
            f"{self.total_cells():,}", self.peak_bytes() / 1e9, PEAK_BYTES_PER_CELL))
        if self.surface_levels:
            out.append("surface     %d isotropic level(s) on the named surface, for broad passages"
                       % self.surface_levels)
        out += list(self.notes)
        return out


def commensurate_domain(domain: Box, axes: tuple[Axis, Axis, Axis], *,
                        grow_only: bool = True) -> Box:
    """The same domain, moved so EVERY axis divides into a whole number of background cells.

    THE CHEAPEST LEVER ON THIS ROUTE, and it is worth saying what it buys and what it does not.

    `blockMesh` divides the domain by an integer count, so the cell it builds is only the cell that
    was asked for when the extent is a whole multiple of the background. Make it one and the cell
    is exact. Measured on four windows of the real part, the MEDIAN channel width then lands on the
    channel to five decimal places, and the walls normal to each axis come back to the snap's own
    residual - 0.75 um and 0.63 um, against 2.02 um and 13.45 um when that axis was off by 1.56%
    and 0.99%.

    WHAT IT DOES NOT BUY is a single width population. At 32 pitches the widths are one population
    at CV 0.00%; at 64 pitches, with the SAME cell commensurate to -0.0002%, they are two at
    CV 2.16%. That is the part's own pitch variation - measured at 99.53 to 101.52 um, +-1% -
    accumulating against a fixed grid until it exceeds half a cell, and no choice of domain fixes
    it. So commensurability sets the BIAS and the part sets the SPREAD.

    On the real plate the padding is small and outside the part: x grows 351.9 um to 359 divisions
    and z grows 32.5 um to 251, which is 0.2% and 0.03% of each dimension. `grow_only` keeps it
    that way - shrinking would clip the part - at the cost of up to one background cell of material
    that is not there, on an outer face.

    AND THIS IS WHAT ENFORCES THE GRID FIT, which used to be stated as a refusal
    (`refuse_for_grid_fit`, deleted 16 Dec 2026 - it had no caller in `src/`). The background a
    plan is built on does not depend on its domain: `plan_for_passages` reads the target off the
    part and `halvings_for_target` sizes the background from `metal_cell_m`, and
    `plan_castellated` takes `wall_cell * 2 ** levels` - so growing the domain to `n * background`
    here makes `delivered_m == target_m` EXACTLY, on every axis, and `geometry.compose` runs this
    on every plan it builds. Measured through `compose` on 16 Dec: the error is 0 to 17 significant
    digits on all three axes, for the ladder and for a castellated plan, on two parts. Where the
    domain is SMALLER than one background cell this still holds - `n` floors at 1 and the domain
    grows to exactly one cell - so `plan_castellated`'s clamp cannot leave a plan quoting a cell it
    does not get either.

    WHAT AN AXIS THAT MISSES COSTS, and it is that axis's own walls and nothing else. Four windows
    of the same part, same recipe:

        window   x cell error   z cell error   x-normal wall   z-normal wall   widths
        k=4        -0.0002%       -0.0002%        0.75 um         0.63 um      1 pop, CV 0.00%
        k=4.923    -0.0000%       +0.9862%        1.06 um        13.45 um      1 pop, CV 0.00%
        k=5        +1.5622%       -0.0002%        2.02 um         0.63 um      2 pop, CV 3.19%
        k=8        -0.0002%       -0.0002%           (1.80 um area-weighted)   2 pop, CV 2.16%

    0.99% on z cost 13.45 um on the z-normal wall while the x-normal wall stayed at 1.06; 1.56% on
    x cost 2.02 um on the x-normal wall while z stayed at 0.63. The gap itself is pure integer
    rounding, so it is small on a real domain and large on a probe window - 177.500 mm of domain on
    a 495.41 um background takes 358 of 358.3 divisions and delivers 0.08% coarse; 0.805 mm takes 2
    of 1.6 and delivers 19% FINE - and -0.0002% is what this function reaches.
    """
    lo = domain.lo
    ext = domain.extent()
    hi = []
    for i in range(3):
        bg = axes[i].background_m
        n = max(1, round(ext[i] / bg))
        if grow_only and n * bg < ext[i]:
            n += 1
        hi.append(lo[i] + n * bg)
    return Box(domain.name, lo, tuple(hi))      # type: ignore[arg-type]


#: The cell the surrounding metal needs, which sets how coarse the background may be. A plate
#: conducts heat over millimetres, so this is a conduction scale and not a geometry scale.
METAL_CELL_M = 400e-6

#: How much finer than `metal_cell_m` an axis's background may be without buying a halving.
#:
#: WHY A BAND AND NOT A BARE `ceil`. The halvings exist to keep the background no FINER than the
#: scale the surrounding metal needs, so the count is `ceil(log2(metal_cell_m / target))` - and
#: `ceil` on its own puts a CLIFF at an arbitrary place. Measured on the delivered plate,
#: 2026-12-02, priced through this module on the driver's own `--plate` arguments, where
#: `metal_cell_m` is the channel at 100.6300 um and the along-axis pitch the part's own z-normal
#: walls sit on is 100.0000 um, 0.63% finer:
#:
#:     along target   halvings    background z    z divisions   delivered z         cells
#:     100.6300 um    4 / 0 / 0   100.6300 um         497       100.603622 um   59,058,510
#:     100.0000 um    4 / 0 / 1   200.0000 um         250       200.000000 um   55,803,500
#:     100.0000 um    4 / 0 / 0   100.0000 um         500       100.000000 um   59,415,000
#:
#: The middle row is the cliff, and 0.63% bought it. The fine box is 52,192,000 cells in BOTH of
#: the last two rows, so every one of the 3,611,500 cells the middle row is lighter is the solid
#: outside the fine box being given a 200.0000 um z cell instead of a 100.0000 um one, and the fine
#: box takes a fifth refineMesh pass on top (4 + 0 + 1, where today it is 4 + 0 + 0). That is a
#: coarsening dressed as a saving.
#:
#: SO THE RULE IS: as many halvings as it takes to put the background at or above
#: `metal_cell_m * (1 - BACKGROUND_TOLERANCE)`, and `ceil` everywhere else. It can only ever
#: REMOVE a halving relative to a bare `ceil`, and only the one that would have left the background
#: inside the band, so no plan whose target is further than 5% from the metal's scale changes at
#: all - which is every plan on this route today: the plate's x target is 13x finer than the
#: channel and its y target is coarser than it.
#:
#: 5% RATHER THAN 1%: the part's own pitch varies, measured at 99.53 to 101.52 um against a
#: 100.63 um nominal, about +-1%, so a target read off the part can legitimately sit about 1% from
#: a `metal_cell_m` set from the nominal and the band has to clear that with room. 5% RATHER THAN
#: 40%: a halving is a factor of two, so a band near 50% would start suppressing halvings that are
#: really needed. The cost of the band being wrong is bounded at 5% of one axis's cells; the cost
#: of the cliff is the factor of two on that axis's background measured above.
#:
#: ROUNDING THE HALVING COUNT TO NEAREST IN LOG SPACE was considered and rejected. It removes the
#: cliff too - it moves it to sqrt(2), 41.4% finer - and it changes no halving on any plan in this
#: tree, but it admits a background up to 41% finer than the metal's scale, which is unmeasured and
#: in the expensive direction. `floor` is already known to be worse than either: see
#: `halvings_for_target`.
BACKGROUND_TOLERANCE = 0.05


def halvings_for_target(target_m: float, metal_cell_m: float, *,
                        tolerance: float = BACKGROUND_TOLERANCE) -> int:
    """How many times refineMesh must double this axis for the fine box to reach `target_m`.

    One halving per factor of two between the target and the cell the surrounding metal needs.
    The metal's own scale is the COARSE end: a plate conducts heat over millimetres, so anything
    finer than a few hundred microns out there is paid for and unused.

    ROUNDED UP, and the direction is worth nearly a factor of two in the total. Rounding down puts
    the background BELOW the metal's scale, which buys nothing and costs cells everywhere: on this
    plate `floor` takes the halvings to (5, 1, 1) and the stack to 122,484,111 cells against
    67,845,128, for the same fine box and the same count across. Both measured 30 Nov. The 95.1M
    against 53.0M this comment used to carry is reproducible from nothing in this module on any
    rounding rule, so it was re-measured rather than relabelled.
    Rounded up, the broad serpentine then gets 4.26 cells across at the background, which two
    isotropic snappy levels on its surface carry to 17.1 - and that is paid for only near the
    surface rather than through the whole slab.

    AND THE LAST HALVING IS DROPPED when the background it would replace is only a hair finer than
    the metal's scale. See `BACKGROUND_TOLERANCE` for the cliff that removes and what it cost.
    """
    for label, v in (("target_m", target_m), ("metal_cell_m", metal_cell_m)):
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"{label} must be a positive finite length, got {v}")
    if not math.isfinite(tolerance) or not 0.0 <= tolerance < 0.5:
        raise ValueError(
            f"tolerance must be in 0.0 .. 0.5, got {tolerance}. A halving is a factor of two, so a "
            f"band at or above 0.5 suppresses halvings that are really needed")
    h = max(0, math.ceil(math.log2(metal_cell_m / target_m)))
    # ONE `if` AND NOT A LOOP, which is arithmetic and not luck: `ceil` leaves
    # `target_m * 2 ** (h - 1) < metal_cell_m`, so dropping a SECOND halving would leave the
    # background under half the metal's scale, and the band is narrower than that for every
    # tolerance this function accepts.
    if h > 0 and target_m * 2 ** (h - 1) >= metal_cell_m * (1.0 - tolerance):
        h -= 1
    return h


def plan_for_passages(domain: Box, fine: Box, across_passage_m: float, depth_m: float,
                      *, across_axis: int = 0, depth_axis: int = 1,
                      cells_across: int = TARGET_CELLS_ACROSS,
                      depth_cells: int = DEPTH_CELLS,
                      metal_cell_m: float = METAL_CELL_M,
                      along_pitch_m: float | None = None,
                      background_tolerance: float = BACKGROUND_TOLERANCE,
                      surface_levels: int = 0,
                      baffled: bool = False,
                      extra: tuple[Refined, ...] = (),
                      depth_planes: tuple[float, ...] = ()) -> Plan:
    """Size a plan from the passage the customer cares about, not from a background cell.

    `across_axis` is the axis a passage is narrow along, and `depth_axis` the one it is swept along.
    The third axis runs along the passage and gets one cell per passage width, unless
    `along_pitch_m` gives it the part's OWN measured feature pitch on that axis instead - see
    `ALONG_CELLS_PER_WIDTH` for the 49.698342 um wall face the difference cost on the real plate,
    and `Plan.lattice` for the integer division count that makes such a target land or miss.

    The halvings per axis are chosen so the background is a power of two above the target: that way
    the fine box reaches the target to within the domain's own integer division count, which
    `Plan.grid_fit` reports and `commensurate_domain` drives to zero. Choosing the background first
    and letting the fine cell fall out is how a mesh comes to have a cell nobody asked for.
    """
    if cells_across < SNAP_FLOOR_CELLS_ACROSS:
        raise ValueError(
            f"{cells_across} cells across is below the measured snap floor of "
            f"{SNAP_FLOOR_CELLS_ACROSS}: at 3.23 across the snap reported 25 illegal faces at exit "
            f"code 0, so a plan this coarse is refused rather than run")
    along_axis = 3 - across_axis - depth_axis
    if sorted((across_axis, depth_axis, along_axis)) != [0, 1, 2]:
        raise ValueError(f"across_axis {across_axis} and depth_axis {depth_axis} must differ and "
                         f"be in 0..2")
    # CHECKED HERE AND NOT ONLY IN `Axis`, because the arithmetic below reaches zero and negative
    # inputs first: a zero passage raised ZeroDivisionError and a negative one "math domain error"
    # out of log2, so `Axis`'s own positive-target guard was unreachable through this function and
    # the caller got a traceback from inside a library instead of a sentence.
    checks = [("across_passage_m", across_passage_m), ("depth_m", depth_m),
              ("metal_cell_m", metal_cell_m)]
    if along_pitch_m is not None:
        checks.append(("along_pitch_m", along_pitch_m))
    for label, v in checks:
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"{label} must be a positive finite length, got {v}")
    if depth_cells < 1:
        raise ValueError(f"depth_cells must be at least 1, got {depth_cells}")

    target = [0.0, 0.0, 0.0]
    target[across_axis] = across_passage_m / cells_across
    target[depth_axis] = depth_m / depth_cells
    # THE CHANNEL WIDTH IS THE DEFAULT AND NOT THE ONLY ANSWER. `along_pitch_m` is the part's own
    # measured feature pitch on this axis, which on the real plate is 100.000 um against a
    # 100.6300 um width - see `ALONG_CELLS_PER_WIDTH`.
    target[along_axis] = (across_passage_m * ALONG_CELLS_PER_WIDTH if along_pitch_m is None
                          else along_pitch_m)

    # The rule, its rounding and the measured cost of each direction are in `halvings_for_target`
    # and `BACKGROUND_TOLERANCE`. It lives in a named function because the pricing of the cliff it
    # removes has to be reproducible from outside this call.
    names = ("x", "y", "z")
    axes = [Axis(names[i], target[i],
                 halvings_for_target(target[i], metal_cell_m, tolerance=background_tolerance))
            for i in range(3)]

    notes = (
        "the across axis is %s at %.4f um asked, %d cells across a %.2f um passage"
        % (names[across_axis], target[across_axis] * 1e6, cells_across, across_passage_m * 1e6),
        "a COARSE axis must land on a real geometric plane. Measured: a single block that left "
        "the coolant floor under 100 nanometres off (88.5 nm) still cost 3.1 um of wall error, "
        "because the snap drags the misalignment sideways into the adjacent sidewall faces rather "
        "than keeping it on the misaligned axis. Name the planes and let block_mesh write one "
        "block per band",
    )
    if along_pitch_m is not None:
        notes += (
            f"the along axis is {names[along_axis]} at {along_pitch_m * 1e6:.4f} um asked, which "
            f"is the part's own measured feature pitch and not the "
            f"{across_passage_m * ALONG_CELLS_PER_WIDTH * 1e6:.4f} um passage width. The mesh's "
            f"lattice lands on the part's own planes only when the domain also divides onto it - "
            f"see `Plan.lattice` for the integer",)
    return Plan(domain=domain, axes=tuple(axes), fine=fine,          # type: ignore[arg-type]
                depth_planes=tuple(float(p) for p in depth_planes),
                surface_levels=surface_levels, baffled=bool(baffled),
                across_axis=across_axis, depth_axis=depth_axis,
                extra=tuple(extra), notes=notes)



def plan_castellated(domain: Box, *, wall_cell_m: tuple[float, float, float],
                     levels: int, across_axis: int = 0, depth_axis: int = 1,
                     wetted_area_by_band_m2: tuple[tuple[
                         float, float, float, float, float], ...] = (),
                     depth_planes: tuple[float, ...] = ()) -> Plan:
    """A plan whose LOCAL refinement is snappy's own castellation, with no `refineMesh` ladder.

    THE ONE IDEA, and it is the whole reason a body-fitted wall is reachable at all. hexRef8 halves
    all three axes at every level, so a cell's ASPECT RATIO is the background's own aspect ratio at
    every level. Size the background at `wall_cell_m * 2 ** levels` and snappy's ISOTROPIC
    castellation lands on an ANISOTROPIC target - which is exactly what the ladder was there to
    reach, and the ladder is what put the transition cells in front of `danglingCellRefine`. With no
    ladder there is nothing to abort on.

    Measured on a 3.869 x 11.836 x 3.200 mm window of the real customer surface, 14 Dec 2026, asking
    for the delivered plate's own cell (7.5571 x 845.4286 x 99.9997 um) at `levels=4`: the built
    background came to 120.9135 x 11836.0 x 1599.9956 um, the wall cell to 7.5571 x 739.75 x 99.9997
    um, and `cells_across(98.2422 um)` to 13.0000 - the delivered resolution, from a 64-cell
    background. The chain ran blockMesh -> surfaceFeatureExtract -> snappyHexMesh -> topoSet ->
    splitMeshRegions with no refinement stage in it, the snap CONSIDERED 23,575 master points where
    the shipped recipe considers 0, and the wall came back 17.5014% off-axis against the CAD's own
    18.4205% in the same box. CONSIDERED, not attracted: `total master points :N of which attracted
    to` counts what the snap looked at, and D4's split of that 23,575 is feature point 122, feature
    edge 3,291, nearest surface 0, rest 20,162. Its mesh is not clean either - both regions
    `Failed 1 mesh checks` on skewness, see `native.stages` for every arm's checkMesh.

    `wall_cell_m` IS THE CELL AT THE WALL AND NOT A BACKGROUND, deliberately, because that is the
    quantity the customer's resolution is quoted in and the one `Plan.wall_cell_m` reads back. The
    background is derived; naming the background and letting the wall cell fall out is how a mesh
    comes to have a cell nobody asked for (`plan_for_passages` says the same about its own target).

    `levels` is a cost knob and not a resolution knob - the wall cell is the same at every level.
    More levels means a coarser background and a thicker buffer stack; fewer means a background that
    can outweigh the shell. It is bounded above by the domain: `wall_cell * 2 ** levels` has to fit
    inside it on every axis, and on this part the depth axis is what binds - 845.4286 um at level 6
    asks for a 54.1 mm background cell in a plate 37.07 mm deep.
    """
    lv = int(levels)
    if lv < 1:
        raise ValueError(f"a castellated plan needs at least one surface level, got {levels}")
    if lv > 12:
        raise ValueError(f"{levels} levels is outside 1..12; hexRef8's own cap is 2**levels on "
                         f"each axis and this plan would ask for a background cell "
                         f"{2 ** lv}x the wall cell")
    names = ("x", "y", "z")
    ext = domain.extent()
    clamped = []
    for i in range(3):
        if not math.isfinite(wall_cell_m[i]) or wall_cell_m[i] <= 0:
            raise ValueError(f"{names[i]}: the wall cell must be a positive finite length, got "
                             f"{wall_cell_m[i]}")
        if wall_cell_m[i] * 2 ** lv > ext[i]:
            clamped.append(i)
    axes = tuple(Axis(names[i], wall_cell_m[i] * 2 ** lv, 0) for i in range(3))
    notes = ()
    # WHERE THE DOMAIN IS SMALLER THAN THE BACKGROUND THE ASKED CELL IS NOT WHAT THIS PLAN GETS,
    # and it has to SAY so rather than let `divisions`' own `max(1, round(...))` clamp it quietly.
    # The clamp is always in the safe direction for resolution - one background row over the whole
    # axis, halved `lv` times, is FINER than the cell that was asked for, never coarser - but it is
    # never free, and `castellated_cells` prices the finer cell it actually produces. Measured on
    # the 11.836 mm window: a 845.4286 um depth cell at 4 levels asks for a 13.5269 mm background,
    # the domain gives one 11.836 mm row, and the wall cell comes out at 739.75 um.
    if clamped:
        notes += tuple(
            f"{names[i]}: a {wall_cell_m[i] * 1e6:.4f} um wall cell at {lv} levels asks for a "
            f"{wall_cell_m[i] * 2 ** lv * 1e6:.1f} um background and the domain is "
            f"{ext[i] * 1e6:.1f} um across, so blockMesh takes ONE row and the wall cell comes out "
            f"at {ext[i] / 2 ** lv * 1e6:.4f} um, finer than asked and priced as such"
            for i in clamped)
    wall_um = ", ".join(f"{v * 1e6:.4f}" for v in wall_cell_m)
    bg_um = ", ".join(f"{a.background_m * 1e6:.4f}" for a in axes)
    notes += (
        f"the local refinement is snappy's own castellation at level {lv}, so this plan emits NO "
        f"refineMesh stage and there are no transition cells for danglingCellRefine to abort on",
        f"the background is the wall cell times 2**{lv} on every axis, because hexRef8 halves all "
        f"three at every level and a cell's aspect ratio is therefore the background's: wall "
        f"({wall_um}) um from background ({bg_um}) um",
    )
    return Plan(domain=domain, axes=axes, fine=domain, depth_planes=tuple(
                    float(v) for v in depth_planes),
                surface_levels=lv, across_axis=across_axis, depth_axis=depth_axis,
                wetted_area_by_band_m2=tuple(
                    tuple(float(v) for v in row) for row in wetted_area_by_band_m2),
                notes=notes)


#: How much of the domain has to lie inside a zoned surface before a run is worth starting.
#:
#: THIS IS THE FRACTION OF THE WINDOW, NOT OF THE PART, and the direction is the whole point. The
#: first version of this refusal measured how much of the SURFACE the window held, which catches
#: the plate window and also refuses the 0.8 mm reference probe the route was developed on - 0.02%
#: of the fin field, and a perfectly good window, wholly inside it.
#:
#: What went wrong was never that too little of the part was in the window. It was that too much of
#: the window was outside the part: 19.81% wetted, and the other 80% blank metal meshed for five
#: hours and fifty minutes.
#:
#: 0.50 rather than something near 1: a domain is allowed a margin of metal around the coolant, and
#: the solid is a region of the mesh in its own right. Half is the line between a window on the
#: part and a window mostly next to it.
#:
#: ONE-SIDED, AND THAT IS WHY IT BELONGS TO THE OPERATOR'S HARNESS AND NOT TO THE PRODUCT.
#: `devtools/semiconductor/bodyfit_engine_three.py` calls `window_inside` and
#: `refuse_for_surface_coverage` on every run against the `--window` / `--plate` box an operator
#: typed, and a typed window that is mostly off the part is simply a typo. The product never types
#: one: `geometry.part_box` makes the domain the PART'S OWN bounding box, which is allowed to be
#: much bigger than the coolant inside it - and measured against the DELIVERED Corintis plate's own
#: `bodyfit_plan.json` of 10 Dec 2026 that domain scores 18.7986% here, so THIS floor on its own
#: would refuse the mesh the customer was shipped.
#:
#: WHAT THE PRODUCT REFUSES ON IS THE PAIR - see `refuse_for_domain_placement`, which is wired into
#: `preflight.check_plan` and runs on every job. The delivered domain is 18.80% inside the fin field
#: and HOLDS 100.00% of it; the 5 h 50 m window is 20.81% inside and holds 20.81%. One number cannot
#: tell those apart and two can, which is the correction to the note that used to stand here: it
#: concluded from the 18.80% that no refusal could be wired in at all.
MIN_WINDOW_INSIDE = 0.50


def _plan_overlap(domain: Box, lo, hi) -> float:
    """Fraction of the domain's plan footprint that lies within lo..hi.

    PLAN, ignoring depth, on purpose. Every proven run on this route cuts its surfaces in depth:
    the die is 3.549 mm thick in a 3.428 mm domain, and the fin band is 1.5 mm of it. A depth term
    would report every correct window as a failure.
    """
    f = 1.0
    for ax in (0, 2):
        span = domain.hi[ax] - domain.lo[ax]
        if span <= 0.0:
            return 0.0
        over = min(domain.hi[ax], hi[ax]) - max(domain.lo[ax], lo[ax])
        f *= max(0.0, over) / span
    return f


def window_inside(domain: Box, bounds: dict) -> dict:
    """Per surface, the fraction of the DOMAIN that lies inside that surface's bounds.

    `bounds` maps a surface name to ((xlo, ylo, zlo), (xhi, yhi, zhi)) in metres, and for the
    coolant it must be the bounds IN THE FIN BAND: the coolant is a manifold running y 21.61 to
    58.68 mm whose whole bounding box spans x -59.58 to 110.63, where the fin field spans -5.93 to
    51.77. Read against the first of those, nothing is read.

    ONE SIDE OF A TWO-SIDED READING. `refuse_for_surface_coverage` puts a 0.50 floor on this number
    alone for `devtools/semiconductor/bodyfit_engine_three.py`, whose `--window` / `--plate` box is
    typed - and one typed 42 mm away from the fin field meshed blank metal for five hours and fifty
    minutes. That floor alone cannot move into `preflight.check_plan`: `geometry.part_box` makes the
    product's domain the PART'S own bounding box, and measured against the DELIVERED Corintis
    plate's own `bodyfit_plan.json` that domain scores **18.7986%** here, so it would refuse the
    mesh the customer was shipped. `refuse_for_domain_placement` is what preflight runs instead,
    and it needs `surface_held` beside this: the delivered domain holds 100.00% of the fin field
    and the 5 h 50 m window holds 20.81% of it.
    """
    return {name: _plan_overlap(domain, lo, hi) for name, (lo, hi) in bounds.items()}


def surface_held(domain: Box, bounds: dict) -> dict:
    """Per surface, the fraction of that SURFACE the domain contains.

    THE OTHER HALF OF THE PLACEMENT READING, and it cannot be gated on ALONE either: the 0.8 mm
    reference window this route was developed on holds 0.02% of the fin field and is a perfectly
    good window, wholly inside it. What each number is blind to the other sees - see
    `refuse_for_domain_placement` for the conjunction preflight runs and the three measured cases
    that fix it.
    """
    out = {}
    for name, (lo, hi) in bounds.items():
        held = 1.0
        for ax in (0, 2):
            full = hi[ax] - lo[ax]
            if full <= 0.0:
                continue
            over = min(domain.hi[ax], hi[ax]) - max(domain.lo[ax], lo[ax])
            held *= max(0.0, over) / full
        out[name] = held
    return out


def refuse_for_surface_coverage(domain: Box, bounds: dict,
                                *, floor: float = MIN_WINDOW_INSIDE) -> str:
    """Refuse a domain that lies mostly outside every surface it is meant to zone.

    EVERY surface has to clear the floor, not just the best one, because a surface that is not in
    the domain produces NO REGION. Measured: a 1 mm window at x 60 to 61, z 50 to 51 sits inside
    the chip STL's bounds and has no coolant within 8 mm of it, and the mesh came out as 20,400
    cells in one solid region with fluid 0 and chip 0. Gating on the best surface accepts that.

    THIS IS THE CHECK THAT WAS MISSING. Every other refusal here is about the mesh: how fine it is,
    whether it divides, whether the zones separate, whether it fits in memory. All five passed on a
    window with the fin field's exact SIZE at an origin 42.03 mm along x and 11.69 mm along z from
    where the fin field starts.
    """
    inside = window_inside(domain, bounds)
    if not inside:
        return ""
    worst = min(inside.values())
    if worst >= floor - 1e-9:
        return ""
    # The epsilon above is float slack, not a loosening: a window cut to exactly half computes as
    # 0.49999999999999994 and a bare comparison refuses it for a reason that is not about the mesh.
    held = surface_held(domain, bounds)
    says = ", ".join(
        f"{k}: {v * 100:.2f}% of the window is inside it, and it holds {held[k] * 100:.2f}% of it"
        for k, v in sorted(inside.items()))
    where = ", ".join(
        f"{k} spans x {lo[0] * 1e3:.4f} to {hi[0] * 1e3:.4f}, z {lo[2] * 1e3:.4f} to "
        f"{hi[2] * 1e3:.4f} mm" for k, (lo, hi) in sorted(bounds.items()))
    return (f"the domain lies mostly outside something it is meant to mesh. {says}; the worst of "
            f"those is {worst * 100:.2f}% against a floor of {floor * 100:.0f}%. The domain is x "
            f"{domain.lo[0] * 1e3:.4f} to {domain.hi[0] * 1e3:.4f}, z "
            f"{domain.lo[2] * 1e3:.4f} to {domain.hi[2] * 1e3:.4f} mm, and {where}. A window of "
            "the right SIZE in the wrong PLACE passes every other check here and meshes blank "
            "metal for hours.")


def refuse_for_domain_placement(domain: Box, bounds: dict,
                                *, floor: float = MIN_WINDOW_INSIDE) -> str:
    """Why this domain is not on the geometry it is meant to mesh, or "" when it is.

    THE REFUSAL THE PRODUCT RUNS, where `refuse_for_surface_coverage` above is the operator
    harness's. Both read the same two numbers; the difference is that this one refuses a surface
    only when BOTH readings are under the floor, and that is the whole of why it can be wired in.

    WHAT ONE NUMBER CANNOT TELL APART, measured on the real files:

        case                                          inside   holds   verdict
        the DELIVERED plate, 10 Dec (plan json)       18.80%  100.00%  accepted
        the 5 h 50 m `--plate` window                 20.81%   20.81%  REFUSED
        the 0.8 mm reference probe                   100.00%    0.02%  accepted
        a 1 mm window inside the die, no coolant       0.00%    0.00%  REFUSED

    The delivered domain is the PART'S OWN bounding box, so it is mostly metal by construction and
    it holds every bit of the coolant - a margin of solid around the fins is a region of the mesh
    in its own right and is wanted. The 5 h 50 m window is the same SIZE as the fin field at an
    origin 42.03 mm along x from it, so it is neither on the part nor holding it, and it passed the
    resolution check, the grid fit, the zone rule, the depth-plane check and the memory check
    before meshing blank metal. The probe is wholly inside the fins and holds almost none of them,
    which is what every probe this route was developed on looks like.
    A ONE-SIDED FLOOR ON `window_inside` ACCEPTS THE SECOND CASE AND REFUSES THE FIRST, at 20.81%
    against 18.80%: it refuses the mesh that was shipped and admits the one that wasted the day.
    That is the measurement the note on `MIN_WINDOW_INSIDE` used to read the other way round.

    `bounds` maps a surface name to ((xlo, ylo, zlo), (xhi, yhi, zhi)) in metres and must be the
    bounds the plan was SIZED from - `geometry.Composed.fine_field`, which is the fine scale's own
    box for a part with two scales and the whole coolant for a part with one. The coolant's whole
    bounding box is the wrong comparand on a manifold: the real plate's spans x -59.58 to 110.63 mm
    where its fin field spans -5.93 to 51.77, and against the first of those nothing is read.

    PLAIN, BECAUSE THE CUSTOMER READS IT. The text says the measured percentage, which geometry it
    is a percentage of, and what the two numbers mean together, in the same voice as the resolution
    and memory refusals beside it.
    """
    inside = window_inside(domain, bounds)
    if not inside:
        return ""
    held = surface_held(domain, bounds)
    # The epsilon is float slack, not a loosening: a domain cut to exactly half computes as
    # 0.49999999999999994 and a bare comparison refuses it for a reason that is not about the mesh.
    bad = sorted(k for k, v in inside.items()
                 if v < floor - 1e-9 and held.get(k, 0.0) < floor - 1e-9)
    if not bad:
        return ""
    says = "; ".join(
        f"{k}: only {inside[k] * 100:.2f}% of the box to be meshed is inside your {k}, and it "
        f"covers only {held[k] * 100:.2f}% of that {k}" for k in bad)
    where = "; ".join(
        f"your {k} spans x {bounds[k][0][0] * 1e3:.4f} to {bounds[k][1][0] * 1e3:.4f}, z "
        f"{bounds[k][0][2] * 1e3:.4f} to {bounds[k][1][2] * 1e3:.4f} mm" for k in bad)
    return (f"the box we would mesh is not on the geometry it is meant to mesh. {says}, against a "
            f"floor of {floor * 100:.0f}% on both. The box is x {domain.lo[0] * 1e3:.4f} to "
            f"{domain.hi[0] * 1e3:.4f}, z {domain.lo[2] * 1e3:.4f} to {domain.hi[2] * 1e3:.4f} mm; "
            f"{where}. A box of the right SIZE in the wrong PLACE passes every other check before "
            f"the mesher and then meshes blank metal for hours, so it is refused here instead. "
            f"A box that is mostly metal is fine on its own - the solid around the passages is a "
            f"region of the mesh - and so is a small box wholly inside them; it is failing both at "
            f"once that says the two are not in the same place.")


def refuse_for_memory(plan: Plan, available_bytes: float, *,
                      margin: float = MEMORY_MARGIN) -> str:
    """Why this plan cannot run on this machine, or "" when it can.

    The margin covers two measured things the cell estimate leaves out: refineMesh's polyhedral
    transition cells at the boundary of each refined set (2.2% on a small probe) and the snap's own
    point and face growth. A refusal is cheap and a run that dies at 80% is not.

    NOT MEMORY, AND THIS FILE USED TO SAY OTHERWISE IN CAPITALS. The first plate-scale run
    measured it: 59,058,510 cells on a 256 GB box held 42 GB resident with 190 GB free, for the
    whole run. What it is short of is time in ONE THREAD. snappy's snap is single-threaded, pegged
    at 99.9% of one core out of 32, and it took about 14 minutes per morph iteration - 154 minutes
    to start twelve of the fifteen the dict asks for. The 86 minutes of blockMesh and six
    refineMesh passes ahead of it were never the constraint.

    So the ceiling of this route is SERIAL SNAP TIME. The memory refusal below is real and worth
    keeping - a plan that does not fit in RAM cannot run - but it is the secondary guard, and there
    is no guard at all for the limit that binds. Parallel snappy is not the escape: the measured
    parallel path aborts in `fvMeshDistribute::findNonEmptyPatch` on a region whose only patches
    are mapped or coupled, which is exactly an enclosed chip region. The levers that do move it are
    the snap's own iteration counts, `nSolveIter` and `nFeatureSnapIter`, which were tuned on an
    845k-cell window where the whole snap cost minutes.
    """
    need = plan.peak_bytes() * margin
    if need <= available_bytes:
        return ""
    return (f"this plan is {plan.total_cells():,} cells, which needs about "
            f"{need / 1e9:.1f} GB at {PEAK_BYTES_PER_CELL:.0f} B/cell with a {margin:.2f}x margin, "
            f"against {available_bytes / 1e9:.1f} GB available. The ceiling is memory in ONE "
            f"process: the measured parallel path aborts on a mapped-only region. Either mesh on a "
            f"box with the memory, or cut the fine box.")


def refuse_for_resolution(plan: Plan, passage_m: float) -> str:
    """Why this plan does not resolve the passage it was built for, or "" when it does.

    Answers off the DELIVERED cell on the ACROSS axis, which is the whole point of
    `Plan.cells_across`.
    """
    got = plan.cells_across(passage_m)
    if got < SNAP_FLOOR_CELLS_ACROSS:
        return (f"{got:.2f} cells across a {passage_m * 1e6:.2f} um passage is below the measured "
                f"snap floor of {SNAP_FLOOR_CELLS_ACROSS}: at 3.23 across snappy reported 25 "
                f"illegal faces and still exited 0, so this is refused before it runs")
    if got < FLOOR_CELLS_ACROSS:
        return (f"{got:.2f} cells across a {passage_m * 1e6:.2f} um passage is under the declared "
                f"floor of {FLOOR_CELLS_ACROSS}")
    return ""


def cheapest_wall_on_the_cad(*, bar: float | None = None,
                             across_m: float | None = None) -> tuple[str, tuple, float, int] | None:
    """The cheapest arm of `WALL_POSITION_FRONTIER` whose wall landed inside the position bar.

    `(arm, wall cell m, tail share, plate cells)`, or None when no arm qualifies. `bar` defaults to
    `gates.POSITION_TAIL_SHARE`, imported inside the call because gates reads this module.

    `across_m` RESTRICTS IT TO ONE ACROSS CELL, AND THAT MATTERS. The cheapest clearing arm in the
    whole table is B4h at 588,495,890 cells, which FITS the ceiling - on a 30.2284 um across cell
    that puts 3.25 cells across the 98.2422 um passage, four times under `FLOOR_CELLS_ACROSS`. A
    refusal that offered that as the alternative would be offering a mesh `refuse_for_resolution`
    throws out one arm earlier. So a caller with an across cell to hold passes it, and gets the
    cheapest clearing arm AT THAT CELL - on the plate's own 7.5571 um that is G20x04 at
    1,294,123,869, 1.8455x the ceiling.
    """
    if bar is None:
        from meshpipeline.engines.bodyfit.gates import POSITION_TAIL_SHARE
        bar = POSITION_TAIL_SHARE
    on_cad = [(n, w, t, c) for n, (w, t, c) in WALL_POSITION_FRONTIER.items()
              if t <= bar and (across_m is None
                               or abs(w[0] - across_m) <= 1e-6 * max(w[0], across_m))]
    return min(on_cad, key=lambda r: r[3]) if on_cad else None


def dearest_wall_under_the_ceiling(*, ceiling: int = INT32_DELIVERY_CEILING_CELLS
                                   ) -> tuple[str, tuple, float, int]:
    """The arm of `WALL_POSITION_FRONTIER` that fits the ceiling with the most cells to spare used.

    `(arm, wall cell m, tail share, plate cells)` - the best a plan that FITS has ever measured on
    position, which is what makes the refusal below a price and not an opinion.
    """
    fits = [(n, w, t, c) for n, (w, t, c) in WALL_POSITION_FRONTIER.items() if c <= ceiling]
    if not fits:
        raise ValueError(f"WALL_POSITION_FRONTIER carries no arm under {ceiling:,} cells")
    return max(fits, key=lambda r: r[3])


def refuse_for_integer_ceiling(plan: Plan, *, ceiling: int = INT32_DELIVERY_CEILING_CELLS) -> str:
    """Why this plan cannot be DELIVERED however well it meshes, or "" when it can.

    A mesh over OpenFOAM's int32 face addressing is not a mesh that is merely expensive: a FINISHED
    283M-cell plate on this project was marked FAILED after it was built, and nothing in this tree
    defined the ceiling that threw it away until `INT32_DELIVERY_CEILING_CELLS`.

    WHY THE REFUSAL CARRIES THE WALL-POSITION TABLE WITH IT. A size refusal normally has an obvious
    answer - coarsen. Here it does not, and that is the finding: `WALL_POSITION_FRONTIER` is the
    measured map of what coarsening costs on the wall, and every cell in it that fits the ceiling
    was measured 31x to 333x outside the position bar. So a customer told "too big, use a coarser
    cell" would be sent to a mesh this engine's own `gate_position` refuses. The refusal says the
    cheapest body-fitted wall that has ever landed on this CAD and what it prices at, so the gap is
    a number and not a hope.
    """
    cells = plan.total_cells()
    if cells <= ceiling:
        return ""
    head = (f"this plan is {cells:,} cells, {cells / ceiling:.4f}x the {ceiling:,} that OpenFOAM's "
            f"int32 face addressing can deliver, so the mesh would be built and then refused - a "
            f"finished 283M-cell plate on this part was marked FAILED for exactly that")
    across = plan.wall_cell_m[plan.across_axis]
    on_cad = cheapest_wall_on_the_cad(across_m=across)
    if on_cad is None:
        return (f"{head}. plan.WALL_POSITION_FRONTIER carries no measured arm at this plan's "
                f"{across * 1e6:.4f} um across cell, so what a coarser wall would do to the wall "
                f"position here is UNMEASURED and this refusal is the price alone")
    arm, wall, _tail, on_cad_cells = on_cad
    dear, _dw, dear_tail, _dc = dearest_wall_under_the_ceiling(ceiling=ceiling)
    return (f"{head}. Coarsening is not the answer here and that is measured, not assumed: of the "
            f"{len(WALL_POSITION_FRONTIER)} wall cells in plan.WALL_POSITION_FRONTIER, the "
            f"cheapest whose wall landed inside the position bar at this {across * 1e6:.4f} um "
            f"across cell is arm {arm} at {wall[0] * 1e6:.4f} x {wall[1] * 1e6:.4f} x "
            f"{wall[2] * 1e6:.4f} um, {on_cad_cells:,} cells - {on_cad_cells / ceiling:.4f}x this "
            f"same ceiling - while the dearest cell that FITS ({dear}) leaves "
            f"{dear_tail * 100:.4f}% of its wall area beyond the bar. There is no body-fitted wall "
            f"under this ceiling for this part")


def refuse_for_along_cell(plan: Plan) -> str:
    """Why this castellated plan's ALONG cell cannot put the wall on the CAD, or "" when it can.

    THE ONE GENERALISATION THE FRONTIER SUPPORTS, and it is supported because that axis was swept.
    Eight arms sat at the delivered 99.9997 um along cell with the depth cell taken from 739.7500 um
    to 13.2098 um underneath it, and all seven missed the position bar - 2.5550% of the wall area
    beyond 5.0 um at the finest, 33.2759% at the coarsest, against an allowance of 0.100%. The same
    across and depth cells at 49.9999 um along read 0.0278%. So the along cell decides it.

    A plan at or coarser than `ALONG_CELL_OFF_THE_CAD_M` on that axis is refused HERE, before a
    mesher spends the hours, rather than by `gate_position` after them.

    IT REFUSES ON THE AXIS AND NOT ON THE PRICE, which is why it is separate from
    `refuse_for_integer_ceiling`: Y11 and G04x04 both FIT the ceiling comfortably (0.9380x and
    0.9547x) and both miss the bar, so a price refusal alone would let them through.

    A plan that is not castellated is not this recipe and is not refused here: the ladder's own
    lattice is a staircase by construction and `refuse_for_angled_wall` answers for it.

    AND IT REFUSES NOTHING IT HAS NOT MEASURED. The frontier is seventeen arms on ONE customer
    surface, so a plan whose across cell is not one the table carries is a shape this measurement
    says nothing about, whatever its along cell is - the along pitch of another part is that part's
    own feature pitch and lands wherever it lands. Refusing on the strength of a measurement of a
    different geometry is the same error as the error-per-cell ratio this strand refuted, so an
    unmeasured across cell returns "" and the plan goes to the gates.
    """
    if not plan.castellated:
        return ""
    along = next(i for i in range(3) if i not in (plan.across_axis, plan.depth_axis))
    got = plan.wall_cell_m[along]
    if got < ALONG_CELL_OFF_THE_CAD_M * (1 - 1e-9):
        return ""
    across = plan.wall_cell_m[plan.across_axis]
    if not any(abs(w[0] - across) <= 1e-6 * max(w[0], across)
               for w, _t, _c in WALL_POSITION_FRONTIER.values()):
        return ""
    at_bar = [n for n, (w, t, _c) in WALL_POSITION_FRONTIER.items()
              if abs(w[2] - ALONG_CELL_OFF_THE_CAD_M) <= 1e-12 * ALONG_CELL_OFF_THE_CAD_M]
    worst = max(WALL_POSITION_FRONTIER[n][1] for n in at_bar)
    best = min(WALL_POSITION_FRONTIER[n][1] for n in at_bar)
    return (f"this plan's wall cell is {got * 1e6:.4f} um along the passage, at or coarser than the "
            f"{ALONG_CELL_OFF_THE_CAD_M * 1e6:.4f} um at which {len(at_bar)} measured arms "
            f"({', '.join(sorted(at_bar))}) all left the CAD - {best * 100:.4f}% to "
            f"{worst * 100:.4f}% of the wall area beyond the position bar, with the depth cell "
            f"swept from 739.7500 um to 13.2098 um underneath it and the across cell held at "
            f"{plan.wall_cell_m[plan.across_axis] * 1e6:.4f} um. The along cell and not the depth "
            f"cell is what puts the wall on the CAD: the same across and depth cells at 49.9999 um "
            f"along read 0.0278% (plan.WALL_POSITION_FRONTIER, arms Y56 and G56x04). This mesh "
            f"would be built and then refused by gates.gate_position, so it is refused here")
