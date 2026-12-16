# Responsibility: Decide whether a body-fitted mesh may be delivered - body-fitted walls, the across-channel count, and a conformal interface.
# Owns: the four gate decisions and the bars they use, each bar carrying the measurement that set it.
# Boundaries: decisions only. Measuring is engines/bodyfit/measure.py; sizing and its refusals are plan.py.
"""Four gates, the fifth one that was proposed and is refuted, and the three ways a gate lies.

THE GATE THAT DOES NOT WORK, stated first so nobody builds it again. "How much of the wall area
points along an axis" is inverted on this part:

    delivered cut-cell wall, fin band   100.0000%   within half a degree of an axis
    the CAD itself, same band            90.1651%

So a perfect body-fitted mesh scores about 90 and a pure staircase scores 100. The metric would
PASS the mesh it exists to reject, and it has 9.8 points of range on a 100-point scale. The
published 92.84% figure reproduces on no sidecar and nothing in the repo computes it.

WHAT WORKS IS THE WIDTH DISTRIBUTION, and this used to be headed "position", which credited the
wrong gate. A cut-cell mesh can only put a wall on a lattice line, so it quantises the wall and
splits one channel population into several. On the delivered mesh, measured over 619 gaps in the fin
field: 92.57% at 100.6 um, 5.17% at 125.8 and 2.26% at 75.4, which is one 25.16 um cell either side
of nominal, where the CAD is unimodal at CV 0.89%. Slot flow goes as width cubed, so two channels
the CAD made identical came out 4.64x apart in conductance.

AND THE POSITION GATE DOES NOT REFUSE THAT MESH. Measured with the same instrument in the same
window, the delivered cut-cell wall sits 0.323 um from the CAD, which is 0.0128 of its own
25.1578 um cell, because its lattice is commensurate - 100.63 / 25.1578 = 4.0000 exactly - so its
walls land ON the CAD planes. It is `gate_across` that refuses it, on three populations and on
3.9988 cells across against the customer's twelve.

(The 88.014 / 110.017 / 132.021 um triple this file used to quote is the BEFORE column of a fix the
repo already recorded: that mesh was built at 22.0035 um and the delivered one is 25.1578 um. It is
not the delivered distribution and must not be quoted as one.)

AND THE ANGLE GATE IS KEPT, re-pointed at the CAD. It catches the one thing position alone can
miss: a mesh that gets the axis-parallel walls right and flattens the angled segments. 9.83% of
this band's wall area sits at 22 to 26 degrees, so the test is "did the mesh keep the angled wall
the CAD has HERE", with N/A when the CAD here has none. On the reference window the CAD is 0.0000%
off-axis and the gate correctly declines to judge.

ITS PUBLISHED PROOF WAS TWO DIFFERENT WINDOWS, which is the correction that matters here. The pair
"on an angled window the CAD is 12.51% and the mesh measured 97.71%" put a measurement of the WHOLE
fin band (12.51%, where most of the wall is axis-parallel) next to a measurement of the WINDOW
(97.71%), and called the ratio 781% retention - which the gate then PASSED, because it had a floor
and no ceiling. Re-measured with one instrument inside one box (`bf/ang_aniso`, patch `coolant`,
1,542 faces against 34 CAD triangles):

    axis tolerance   mesh off-axis   CAD off-axis   kept
       0.5 deg          91.44%          78.08%      117.1%
       1.0 deg          89.31%          78.08%      114.4%
       5.0 deg          85.71%          76.47%      112.1%
      10.0 deg          84.15%          76.47%      110.0%
      15.0 deg          78.57%          75.52%      104.0%

So the snap IS following the angled wall - 110% at the tolerance this gate uses - and the finding
is stable across every tolerance from half a degree to fifteen. The tolerance is a second-order
effect; the first-order error was the window. Both shares now come from `measure.offaxis_share`
with the tolerance recorded in the verdict, and the ratio is bounded above as well as below.

AND THE ABSOLUTE POSITION BAR COULD NOT EXPRESS WHAT IT WAS FOR. `POSITION_BAR_M = 1.0e-6` was one
number for all three axes. Three measurements retire it:

  - NOTHING IN THIS TREE SETS IT. The commit that introduced it (f089b0e6f) justifies the
    area-weighting and the refusal to gate the raw max, and carries no number setting 1.0 um.
    `PHASE_1_1_SNAPPY.md:111` only USES it, to say that nothing passes it on every face.
  - IT IS UNMEETABLE ON x BY CONSTRUCTION. On the delivered plate x carries 0.896718 x 1.9141 =
    1.7164 um of the 2.6813 um area-weighted mean, which is 64% of it and 1.72x this bar, and the
    best possible uniform 7.7390 um x lattice over this CAD leaves 1.8530 um. So the bar cannot be
    met together with the customer's 12 to 15 cells across, on this route, by construction.
  - IT REFUSES THIS ROUTE'S OWN RECORDED TARGET. `COMMENSURABILITY.md:122-129` records "this
    route, commensurate, at scale" as 1.80 um area-weighted and 3.87 um max = half a fine cell, and
    the k=8 window that produced it is commensurate on both axes to -0.0002%, Mesh OK in all three
    regions, both interfaces conformal, 13.0000 cells across. Its 1.8017 um fails a 1.0 um bar.

So the bar is per axis and a fraction of THAT axis's own cell, which separates an x wall sitting at
its construction floor from a z wall sitting at half a coarse cell - a distinction one absolute
number provably cannot make, because 0.25 of a 7.7390 um cell is 1.93 um and 0.25 of a 100.6036 um
cell is 25.15 um. WHAT THAT FRACTION DOES NOT REFUSE is a coarse axis whose lattice missed a plane
the part has: that error is bounded by half that axis's cell too, so it clears the fraction. Both
recorded instances are refused by the absolute TAIL arm instead, which keeps its own measurement:
the plate's z beat at 49.698342 um on a 100.6036 um cell, and the pre-fix channel floor at 50.09 um
on a 115 um y cell, eight faces at y = 21.668 mm with a normal of (0, -1, 0), left one cell above
the CAD because the snap would not pull a face 58 um.

THE FIVE WAYS A GATE HERE LIED, all measured, all now closed:

  1. IT PASSED ON A NUMBER THAT WAS NOT A NUMBER. `awm > BAR` is False for NaN, so one non-finite
     distance anywhere in the array turned a mesh that fails by 16.8 um into a PASS. A gate that
     cannot read its input refuses it.
  2. IT COUNTED CELLS WITHOUT READING A CELL. The across arm divided a measured width by a cell
     size the PLAN chose, so "13.00 cells across" was a width check wearing a cell-count name and
     could only ever answer 13. It now takes the pitch measured off the mesh's own points.
  3. IT REPORTED N/A AND WAS READ AS A PASS. `judge` returned True for a roster of nothing but
     N/A, and for an empty roster, and the CLI printed ROSTER PASS and exited 0. A mesh so wrong
     that every gate declined to judge it scored the same as a good one.
  4. IT PRINTED ANOTHER ENGINE'S NUMBERS AS THIS MESH'S. The across arm's quantisation message
     interpolated only the population COUNT and then quoted "92.57% at 100.6 um with 5.17% at
     125.8 and 2.26% at 75.4, one 25.16 um cell either side" as literals, on any mesh with more
     than one population. That is the delivered cfMesh plate's distribution, and 25.1578 um is 4,
     5 and 3 cells of ITS cell; on this route's 7.7390 um lattice the same spacing is 3.25 cells,
     which no grid can produce. It was read up the chain as this mesh's measurement. The arm now
     prints the populations `measure.cells_across` returned, in microns AND in cells of the cell
     the gate was handed, so a share that cannot be a whole number of cells is visible on its face.
  5. ITS POSITION BAR WAS ONE ABSOLUTE NUMBER FOR THREE AXES, which is the section above.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

#: THE WALL'S POSITION IS A FRACTION OF THE CELL IT WAS QUANTISED ONTO, PER AXIS. This replaces a
#: single absolute `POSITION_BAR_M = 1.0e-6`; the module docstring carries why that number had to
#: go. Area-weighted, never the raw maximum: what a conjugate case feels is the wetted area and the
#: hydraulic diameter and both are area integrals, and gating on the max would have failed a mesh
#: whose wall sits on the CAD to a few nanometres over a handful of slivers.
#:
#: 0.25 IS A MEASUREMENT AND NOT A ROUND NUMBER. A wall quantised onto a lattice whose phase
#: against the part is uniform has mean |offset| = cell/4 and max = cell/2, and the delivered plate
#: reads it per axis: x 1.9141 um on a 7.7390 um cell is 0.2473, and the best possible uniform
#: 7.7390 um lattice over this CAD leaves 1.8530 um, which is 0.2394. So a quarter of the cell IS
#: the construction floor on an axis whose features are not on a grid - measured, this CAD's 2,114
#: x-normal planes have phase uniform from -0.4996 to +0.4999 of a cell and gaps from 0.1031 to
#: 649.2948 um - and nothing tighter is reachable there. `COMMENSURABILITY.md:122-129` records this
#: route's own target as 1.80 um area-weighted at a 7.7408 um fine cell, which is 0.2326 of it.
#: 0.25 AND IT STAYS AT 0.25, which is worth writing down because it was moved to 0.30 and put
#: back. THE ARGUMENT FOR MOVING IT: a wall quantised onto a lattice whose phase is uniform
#: against it reads a mean offset of cell/4 by construction, and this CAD's x-normal planes
#: have phase uniform from -0.4996 to +0.4999 of a cell, so the plate's x IS that null and at
#: 0.25 it cleared the bar by 1.07% (1.9141 um against 1.934750 um). A bar at the expected
#: value of its own null decides a correct wall on noise.
#:
#: WHY THAT IS WRONG ANYWAY: cell/4 is not a floor, and this module's own fixtures measure the
#: alternative. A COMMENSURATE x reads 0.7497 um on a 7.740750 um cell, which is **0.0969** -
#: a tenth of its cell, not a quarter (k=4, both axes commensurate to -0.0002%). And k=5, the
#: single-variable run whose z cell is exact and whose x cell is +1.5622% out, reads x at
#: 0.2574. So 0.25 is the only number in this gate that separates "this axis landed on the
#: part" at about 0.10 from "this axis is on an unrelated lattice" at about 0.25, and 0.30
#: passes k=5 and loses that.
#:
#: BOTH READINGS HOLD BECAUSE THEY ARE DIFFERENT SCALES. k=4 is a 0.805 mm window whose few x
#: planes can sit on one lattice. At PLATE scale the part carries 2,114 x-normal planes with
#: uniform phase and gaps from 0.1031 to 649.2948 um: they are on no grid, so no x pitch can
#: land on them and the plate's x is pinned at the null. The plate failing this arm by 1.07% is
#: this gate reporting something true about the part, not a bar set too tight.
POSITION_MEAN_CELL_FRAC = 0.25

#: Half a cell is the most a snap can move a face off a fixed grid, so this is the scale the worst
#: face is REPORTED against and it is not gated, for the reason above.
#: `COMMENSURABILITY.md:129` records max 3.87 um = half a fine cell, and the measured wall maximum
#: in every slipping run is 3.84 to 3.87 um against a 7.7408 um cell.
POSITION_MAX_CELL_FRAC = 0.5

#: AND THE TAIL IS GATED TOO, which the area-weighted mean and the p99 between them do not do.
#: Measured: a mesh with 1.9% of its wall area sitting 50 um off the CAD passed both, because 1.9%
#: of the area moves the mean by under a micron and the p99 sits below the 98th percentile of a
#: distribution with a 2% tail. Real 46 um faces hid inside a passing mesh. So no more than
#: `POSITION_TAIL_SHARE` of the area may sit beyond `POSITION_TAIL_BAR_M`.
POSITION_TAIL_BAR_M = 5.0e-6
POSITION_TAIL_SHARE = 0.001

#: The channel width distribution must be this tight. The CAD's own tessellation measures 0.89%, so
#: twice that leaves room for the snap without admitting a second population.
#:
#: THAT 0.89% DOES NOT REPRODUCE THROUGH `measure.cells_across`, AND THE BAR IS LEFT WHERE IT IS
#: UNTIL SOMEBODY RE-DERIVES IT. Driven 16 December over `corintis_fitted/fluid.stl` and
#: `fluid_fine.stl` with this module's own instrument and nothing changed, the customer's coolant
#: surface reads `CAD_MEASURED_CV` - 9.5248% over 449 gaps on the WHOLE part, 7 populations - and
#: 10.9751% with 6 populations clipped to the 3.869 x 11.836 x 3.200 mm snapexp window. Both are
#: over this bar, so in that window no mesh clears the CV arm, a perfect one included. What DOES
#: reproduce is which arm matches the part: B6h and C4h, whose walls sit 0.0027 um from the CAD,
#: return the CAD's own six populations to a median 0.1157 um and a worst 1.5291 um, CV ratio
#: 1.0280 - while arm A, the pure staircase, collapses those six onto TWO at exactly 12.0000 and
#: 13.0000 of its own 7.5571 um cell and reads CV 3.8222%, 0.3483 of the CAD's. So on this part a
#: LOW CV is the quantisation and a CV near the CAD's is the fidelity, and this arm ranks the
#: staircase above the body-fitted mesh.
#:
#: AND THE 0.89% IS LOCATED, which corrects the paragraph above: the "619 gaps in the fin field" at
#: the head of this module is the DELIVERED MESH's gap set, not the CAD's, so searching the CAD for
#: a 619-gap clip was the wrong search. What sets the CV is this instrument's OWN ADMISSION WINDOW,
#: `cells_across(tol_frac=...)`, which the product leaves at the default 0.30. Measured 16 December
#: on `fluid_fine.stl` at a declared passage of 100.6 um: CV 0.7403% over 299 gaps and ONE mode at
#: tol_frac 0.02, 0.7979% over 307 and one mode at 0.03, 1.0024% at 0.05, 1.8934% at 0.10, and
#: 9.3596% with seven modes at the shipped 0.30. A +-30% window about a 98.2422 um passage admits
#: every gap from 68.77 to 127.71 um, which is about 130 non-channel gaps beside the ~319 real
#: ones, so the 9.5% is the WINDOW's spread and not the part's.
#:
#: AND A TIGHTER WINDOW IS NOT THE FIX, WHICH IS THE ANSWER TO THAT. Driven 16 December on the
#: arms themselves (`/home/rehaan/snapexp_measure/tol_frac_settles.py`), at the same declared
#: 98.2422 um passage, mesh and CAD in the same box:
#:
#:     tol_frac   arm A, the pure staircase          C4h, wall 0.0027 um from the CAD
#:     0.30       3 gaps,  3.8222% CV, 2 modes FAIL  15 gaps, 11.2827% CV, 6 modes FAIL
#:     0.10       3 gaps,  3.8222% CV, 2 modes FAIL   8 gaps,  7.3287% CV, 2 modes FAIL
#:     0.05       1 gap,   0.0000% CV, 1 mode  PASS  every gap off the window, so FAIL
#:     0.03       1 gap,   0.0000% CV, 1 mode  PASS  every gap off the window, so FAIL
#:     0.02       1 gap,   0.0000% CV, 1 mode  PASS  every gap off the window, so FAIL
#:
#: **Tightening the window INVERTS the gate**: at 0.05 and below it PASSES the staircase and
#: REFUSES the body-fitted mesh. It passes the staircase because a +-5% window about 98.2422 um
#: leaves arm A exactly ONE surviving gap - 98.2422 um, 13.0000 of its own 7.5571 um cell - and one
#: gap has a CV of zero and one population by definition. It refuses C4h because the part's
#: channels in that window are about 105 um, so none of C4h's 19 gaps is within 5% of the DECLARED
#: passage. The 0.7403% / one-mode reading of the whole CAD is the same artefact one scale up.
#:
#: TWO OF THOSE READINGS CANNOT FALSIFY ANYTHING AT ALL, by arithmetic. A gap set confined to
#: [(1-t)P, (1+t)P] has a maximum possible CV of exactly t, with half the mass at each end, so at
#: t <= this bar the CV arm cannot fail whatever the geometry is; and the window is 2tP wide
#: against `measure._modes`'s bounded 5 um clustering tolerance, so at 2tP < 5 um - t < 0.0255 at a
#: 98.2422 um passage - every admitted gap is ONE population by construction. At t = 0.02 both
#: hold, so that reading is the window reported back and not a measurement of the part.
#:
#: WHAT AN INDEPENDENT INSTRUMENT SAYS. Ray-casting `fluid.stl` along x (no admission window, no
#: cluster tolerance, 52,334 facets, `cad_width_raycast.py`): in the arms' own box the fluid runs
#: are median 110.0050 um at 15.6160% CV, minimum 102.5468 and maximum 250.8357, with 9.86% of them
#: in 96 to 104 um. There is no ~100 um channel population in that box at all. So the 10.9751% this
#: instrument reads there is the PART, and the arm is not refusing a defect the mesh invented.
#:
#: SO THE BAR IS STILL NOT MOVED AND NEITHER IS THE WINDOW. The shipped 0.30 is the only one of the
#: five at which both arms can fail and the staircase does fail. What separates a quantised wall
#: from a body-fitted one AT that window is not the CV and not the mode count but the PHASE: arm A's
#: width populations sit 0.0000 of a cell off a whole number of its own cells, while C4h's worst
#: sits 0.4160 off and the CAD's own worst sits 0.4214. That statistic is already computed inside
#: `_populations`, which prints every population in cells; it is not an arm of this gate, and
#: making it one needs its own battery and its own measured bar.
WIDTH_CV_BAR = 0.02

#: WHAT THIS MODULE'S OWN INSTRUMENT READS FOR THE CUSTOMER'S CAD, so the verdict quotes a figure
#: that can be re-measured instead of one that cannot be found. `measure.cells_across` AT ITS
#: DEFAULT `tol_frac` 0.30 over the whole of `corintis_fitted/fluid_fine.stl`, 449 gaps, 7
#: populations; `fluid.stl` reads 9.5512% over 448 gaps, and a window that isolates the channel
#: population reads under 1% (see `WIDTH_CV_BAR`), so this is a reading of the 0.30 window.
#: `gate_across` prints it - but only on a report that carries a `cell_m`, because
#: `gate_chain._gate_across` refuses for a missing cell before it calls the gate. THAT IS NO
#: LONGER WHAT HAPPENS ON A BODY-FITTED ARM: `measure.delivered_cell` reads the cell off the
#: octree area ladder when the lattice ruler refuses, so the gate now runs on all ten arms and
#: REFUSES C4h on this arm and on the mode count - 11.2827% CV and 6 populations against the
#: CAD's own 10.9751% and 6 in the same window, a ratio of 1.0280. The 10 Dec delivered plate's
#: `cell_m` cannot be re-read either way: that mesh is gone.
CAD_MEASURED_CV = 0.095248

#: A width distribution with more than this many populations is quantised, whatever its CV.
#: MEASURED AGAINST THE SAME CAD AND NOT MET BY IT: the part itself returns 7 populations whole and
#: 6 in the snapexp window, so like `WIDTH_CV_BAR` this is an arm no mesh of this part clears.
#:
#: AND IT CANNOT BE RESCUED BY NARROWING `cells_across(tol_frac=...)` EITHER - see `WIDTH_CV_BAR`
#: for the five-row table. Below tol_frac 0.0255 at a 98.2422 um passage the admission window is
#: narrower than `measure._modes`'s own 5 um bounded clustering tolerance, so this arm reads ONE
#: population by construction; and at 0.05 the window leaves arm A, a pure staircase, a single
#: surviving gap and PASSES it. Both bars stay where they are.
MAX_WIDTH_MODES = 1

#: The customer's range, and the product's own `passage.PASSAGE_CELLS_ACROSS` of 13 sits inside it.
ACROSS_FLOOR = 12
ACROSS_CEILING = 15

#: How much the measured count may miss the range by before it is a miss, RELATIVE.
#:
#: The count is a measured width over a measured cell, and the cell comes from
#: `measure.cell_pitch` counting internal face planes - whose own scan moves by one plane in 96
#: across its plateau, which is 1.05%. So a count of 11.9984 is a mesh with twelve cells across
#: each channel, measured to within the instrument, and failing it on 0.0016 would be reporting
#: the instrument's resolution as the mesh's shortfall.
#:
#: It is deliberately NOT half a cell. Half a cell of slack on a floor of 12 admits a mesh at
#: 11.5, which is a real cell short. 1% is the measurement's own uncertainty and nothing more.
ACROSS_TOL = 0.0105

#: Keep at least this share of the angled wall area the CAD has in the same window. A staircase
#: keeps 0%.
ANGLE_RETENTION = 0.8

#: AND NO MORE THAN THIS, which the retention floor alone does not bound. Measured: a mesh with
#: 5.8x the CAD's angled-wall area PASSED and the verdict printed "kept 580.9%". Five times the
#: angled area the CAD has is not a better snap, it is a different window, a wrong band or a wall
#: the snap has rotated; either way the comparison is void and a PASS is a lie.
ANGLE_CEILING = 1.5

#: Below this the CAD here has no angled wall worth judging and the angle gate is N/A rather than
#: passed-by-default.
ANGLE_MEANINGFUL_PCT = 1.0

#: The axis tolerance BOTH shares must be measured at, which is `measure.AXIS_TOL_DEG`. Named here
#: as well because this gate is the only thing that compares them, and it refuses a pair measured
#: at a tighter one: at 1 degree the mesh's own snap noise on an axis-parallel wall counts as
#: angled wall, which is how a mesh reading 97.71% against a CAD reading 12.51% came to be
#: recorded as a PASS at 781% retention.
ANGLE_AXIS_TOL_DEG = 10.0

#: Interface areas must agree to this, relative. Measured surviving a layer pass at 2.5e-9, and a
#: real two-region split agrees to 1.2e-15.
AREA_REL_BAR = 2.5e-9

#: checkMesh's own skewness threshold, read out of the shipped library rather than a doc page:
#: `Foam::primitiveMesh::skewThreshold_` is a writable `.data` symbol in
#: `platforms/linux64GccDPInt32Opt/lib/libOpenFOAM.so` (openfoam-2412 patch=260127) holding
#: 0x4010000000000000 = 4.0, beside `setSkewThreshold(double)`. It is a DEFAULT, not a constant.
CHECKMESH_SKEW_BAR = 4.0

#: THE SAME 4.0, APPLIED TO A DIFFERENT MEASUREMENT, which is the whole reason this constant has
#: its own name instead of reusing the one above. checkMesh has ONE threshold and THREE kernels,
#: and that is read off the shipped library, not off a comment.
#:
#: THE DISPATCHER IS `polyMeshTools::faceSkewness` AND NOT THE `primitiveMeshTools` ONE. An earlier
#: version of this note named `Foam::primitiveMeshTools::faceSkewness(const primitiveMesh&, ...)`
#: (0x565930) as the function checkMesh calls. That symbol exists and does dispatch two ways, but
#: CHECKMESH NEVER REACHES IT: `checkGeometry.C:745` calls `mesh.checkFaceSkewness(true, &faces)`
#: on a polyMesh, and `polyMesh` OVERRIDES that virtual - `nm` shows
#: `Foam::polyMesh::checkFaceSkewness(bool, HashSet*)` at 0x559d50 with a non-virtual thunk at
#: 0x559dd0 beside it, forwarding to the seven-argument `polyMesh::checkFaceSkewness` at 0x559690,
#: which calls
#:
#:     Foam::polyMeshTools::faceSkewness(const polyMesh&, p, fCtrs, fAreas, cellCtrs)   0x556a10
#:
#: at 0x55975b and then loads `primitiveMesh::skewThreshold_` through its GOT slot at 0x88f180
#: (`readelf -rW`: R_X86_64_GLOB_DAT -> 0x89c2c8, whose eight `.data` bytes are
#: `00 00 00 00 00 00 10 40` = 4.0) to test the field against. So: one threshold, and the field it
#: tests comes from the POLY mesh tool.
#:
#: AND THAT TOOL DISPATCHES THREE WAYS, not two. Disassembled, 0x556a10 calls
#:
#:     0x556b44  primitiveMeshTools::faceSkewness(..., ownCc, neiCc)          internal faces
#:     0x556b94  syncTools::swapBoundaryCellPositions(const polyMesh&, ...)   the far-side centres
#:     0x556c8f  primitiveMeshTools::boundaryFaceSkewness(..., ownCc)         UNCOUPLED patches
#:     0x556e68  primitiveMeshTools::faceSkewness(..., ownCc, neiCc)          COUPLED patches
#:
#: and the two kernels it calls are:
#:
#:     two-centre  sv = Cf - (ownCc + lambda*(neiCc - ownCc))    lambda from the face plane
#:                 skew = |sv| / max(0.2*|neiCc - ownCc|, face half-extent along sv)
#:     owner-only  sv = (Cf - ownCc) - normal*((Cf - ownCc) & normal)    tangential part only
#:                 skew = |sv| / max(0.4*|normal part|, face half-extent along sv)
#:
#: The two-centre kernel asks "does the owner-to-neighbour line cross the face near its centre";
#: the owner-only kernel asks "is the owner cell centre square to this face". On an INTERFACE those
#: are not the same question about the same mesh, because splitMeshRegions turns one internal face
#: into two boundary faces with two different owners.
#:
#: WHICH MAKES THE ARGUMENT STRONGER THAN THE TWO-KERNEL VERSION OF IT. OpenFOAM does not reach for
#: the mirror-cell fiction wherever a face is on a boundary - it reaches for it only where the far
#: side is OUT OF REACH. For a coupled patch (processor, cyclic) it swaps the real far-side cell
#: centre in over MPI and measures that face with the two-centre kernel, which is precisely what
#: this gate wants done to a region interface. A `mappedWall` is a wall patch and does not override
#: `polyPatch::coupled()`, so a conjugate interface falls to the owner-only branch - the one class
#: of face where the far-side cell exists, is real, and is merely in another region directory
#: instead of on another rank.
#:
#: AND OPENFOAM SAYS SO ITSELF, in the comment that sits on that exact branch. The source copy to
#: hand (api=2412 patch=0, against the installed patch=260127) carries `primitiveMeshTools.C` and
#: `primitiveMeshCheck.C` but NOT `polyMeshTools.C`, so what is quoted here is the SIBLING of the
#: function that ran - `primitiveMeshTools.C:417-452, 529-577` and `primitiveMeshCheck.C:42,
#: 580-620`. The disassembly above is the authority for which branches the shipped
#: `polyMeshTools::faceSkewness` has; the comment is the authority for what OpenFOAM thinks the
#: owner-only branch is:
#:
#:     // Boundary faces: consider them to have only skewness error.
#:     // (i.e. treat as if mirror cell on other side)
#:
#: A MIRROR CELL IS A FICTION THAT AN INTERFACE DOES NOT NEED. On an external wall there is nothing
#: on the far side and assuming a mirror is the best available guess. On a conjugate interface the
#: real cell on the far side EXISTS, it is the other region's, and it is not the owner's mirror -
#: so the owner-only kernel is applying that fiction to the one class of face where the truth is on
#: disk, while the same tool fetches the truth over MPI for a processor face. And on the threshold
#: itself:
#:
#:     // Check if the skewness vector is greater than the PN vector.
#:     // This does not cause trouble but is a good indication of a poor mesh.
#:
#: "does not cause trouble", and `checkFaceSkewness` returning true still does `++nFailedChecks`
#: (`primitiveMeshCheck.C:1802`), which is how `Failed 1 mesh checks.` comes to be printed for it.
#: That is an argument for saying what the number is, NOT for ignoring it: the same file gates
#: negative pyramid volumes, which no scheme can integrate over, through the identical counter.
#:
#: MEASURED ON arm q10 (/home/rehaan/cust/q10, 246,624 cells, the delivered lattice), the same four
#: geometric faces, matched by face centre to 1.04e-17 m, read:
#:
#:     base face   fluid side   solid side   INTERNAL, before the split
#:       383730     4.088853     4.117409          0.055829
#:       650198     4.093968     4.122608          0.055877
#:       176860     4.072575     4.100940          0.055729
#:       683103     4.093972     4.122611          0.055877
#:
#: a factor of 73.8. checkMesh on the unsplit post-snap mesh says `Max skewness = 2.77743719868 OK`
#: and `Mesh OK.`; checkMesh on the two regions of that identical mesh says
#: `***Max skewness = 4.09397225225` / `4.12261148536` and `Failed 1 mesh checks.` twice. Nothing
#: else moved: over the 730,475 faces that are NOT on the interface, region and unsplit agree to
#: 4.0e-12. The entire verdict change is the interface, and on the interface the two regions
#: disagree about one face by up to 2.97 skewness units - which side reads higher is only which
#: side splitMeshRegions made the owner.
#:
#: AND IT IS NOT PECULIAR TO q10. The 12,240-cell conjugate control that converges in 500
#: iterations and closes heat to 0.00% on both interfaces
#: (/home/rehaan/bodyfit_dx/arc/ev/wincht) reads, on the 1,168 faces of its own fluid/solid
#: interface paired one-to-one by face centre to 7.2e-10 m: fluid side max 0.000000000, solid side
#: max 3.144681238, worst per-face disagreement 3.144681238. Its unsplit mesh reads 1.342339286.
#: So the split alone took that case from 34% of the bar to 79% of it, on a mesh whose fluid region
#: is exactly orthogonal, and the solve did not care.
#:
#: WHY THE BAR IS STILL 4.0 ANYWAY. Two authorities say the boundary measurement deserves a looser
#: one and this repo is already one of them: OpenFOAM ships
#: `etc/caseDicts/mesh/generation/meshQualityDict.cfg` with `maxInternalSkewness 4;` beside
#: `maxBoundarySkewness 20;`, and `render/face_quality.py` already declares
#: `INTERNAL_SKEW_LIMIT = 4.0` and `BOUNDARY_SKEW_LIMIT = 20.0`, so the viewer already colours an
#: interface face against 20 while this gate refuses the mesh for it at 4. THAT IS STILL NOT A
#: REASON TO MOVE IT, and the reason is no longer that nothing measured it: a conjugate solve has
#: now measured it and found the metric predicts nothing either way, which is the paragraph below.
#: The 20 is snappy's snap-time tolerance, not a solver finding, and at
#: `maxBoundarySkewness 20` this route's own frontier produced 13.502 / 15.717 - a mesh I would not
#: ship.
#:
#: THE RUN THIS NOTE WAS WAITING ON HAS NOW BEEN TAKEN, AND IT RETIRES THIS BAR AS A PREDICTOR.
#: This block used to say "UNMEASURED, and named so the run that measures it can move this number:
#: whether four faces of 35,541 at 4.09 on a mappedWall cost a conjugate solve anything. It was not
#: run here". It was run - `devtools/semiconductor/skew_accuracy.py`, on a 12,240-cell conjugate
#: control against a three-grid Richardson reference (12,240 / 97,920 / 783,360 cells, interface
#: 1,168 / 4,672 / 18,688 faces, interface area equal to 2.3e-16 relative), peak chip temperature
#: converging at observed order 0.9890 to 333.38517021278335 K with GCI +-45.884 mK while THE
#: CONTROL IS ITSELF 144.609 mK SHORT OF IT. Three findings, and all three say this number does not
#: decide anything:
#:
#:   1. THE METRIC DOES NOT RANK THE DAMAGE. At rungs where this metric and OpenFOAM's own
#:      non-orthogonal correction |k| are identical BY CONSTRUCTION (every over-bar face is in the
#:      `0.4*|d_n|` floor branch, where skew = 2.5*|k| exactly), driving the SAME skewness two
#:      different ways moves peak chip temperature by 9.786 mK or 205.849 mK - a factor of 21.0, and
#:      19.8x at 5.0, 18.8x at 6.2744. A gate cannot bound an error with a quantity the error is not
#:      a function of.
#:   2. AT q10's OWN GOVERNING RATIO THE COST IS 9.786 mK: 6.8% of the 144.609 mK the control mesh
#:      is already wrong by and 0.21x the reference band. SAID AS A SURROGATE AND NOT AS A
#:      MEASUREMENT OF q10, which cannot be solved - it has no inlet or outlet - so this is the arm
#:      that matches its governing `L/d_n`, carried across.
#:   3. AND THE BAR IS NOT CONSERVATIVE. The best PASSING arm (uniform +y 20 um, interface max
#:      skewness 3.930852, /home/rehaan/cust/acc/pass_dy20) is `Mesh OK` on all three regions with
#:      ZERO failing checks, and solving it moves peak chip temperature -160.082 mK: 16.4x the arm
#:      this bar REFUSES, 110.7% of the mesh's own error and 3.5x the reference band.
#:
#: SO THIS CONSTANT IS A REPORTED DIAGNOSTIC AND NOT A BOUND, and the refusal below must not claim
#: otherwise. WHAT IT IS STILL NOT is a licence to raise it, because no replacement survived either:
#: the one quantity that does track the damage on those arms is the interface's discrete wall
#: conductance `sum(A_f/d_n_f)` (R2 0.9537 against skewness's 0.6111 through the origin, 0.9607
#: against 0.7841 with an intercept, damage per unit spanning 2.20x against skewness's 54.59x), and
#: IT INVERTS THE ONE PAIR A GATE HAS TO GET RIGHT. Of the five forms it can be put in, four put q10
#: 79.32x, 106.83x, 154.81x and 983.19x FURTHER from its reference than pass_dy20, because q10's
#: wall is in a different PLACE from the lattice's and that is the whole product. The fifth, the
#: area-weighted mean standoff, DOES admit q10 and refuse pass_dy20, and was still not shipped: it
#: is 1.54x of separation against 3.65x of scatter, it reads q10 WORSE than three arms costing
#: 9.786, 22.817 and 39.892 mK, and the pre-snap reference it needs is destroyed by
#: `snappyHexMesh -overwrite` on a route that never meshes locally.
#: AND A SIXTH WAY, which is the one a reader reaches for next and the only one that passes the
#: acceptance test cleanly: take the conductance change WITH ITS SIGN and refuse increases alone. It
#: separates all ten points, 39.892 mK admitted against 160.082 mK refused, and it is refused anyway
#: - 9 of 9 solved points moved the conductance UP, so it admits q10 on a half-line nothing was
#: solved on, and 80.3% of q10's reading is the staircase's excess wetted area being removed.
#: `skew_accuracy.conductance_forms` is that measurement and all six forms, and
#: `test_a_conductance_gate_would_invert_the_known_pair.py` under tests/unit/engines pins the
#: inversion, the one form that came close, and the sixth.
#:
#: SO WHAT THIS BAR IS, AFTER THE MEASUREMENT, IS A CONFORMANCE CHECK AND NOT AN ACCURACY BOUND. It
#: equals `CHECKMESH_SKEW_BAR` so that this route never ships a mesh the tool the customer runs
#: calls bad, and no mesh refused before this constant existed is accepted after it. THAT IS THE
#: WHOLE JUSTIFICATION, and the one it used to give was false: this block used to end "relaxing it
#: with nothing in its place would admit pass_dy20's 160.082 mK as well". IT WOULD NOT. pass_dy20's
#: interface reads 3.930852 (`log.checkMesh.solid`, `Mesh OK`, zero failing checks), which is UNDER
#: 4.0, so this bar admits it at 4.0 and would admit it at 20 - the bar's level is not what lets it
#: through, and keeping 4.0 keeps nothing out that pass_dy20 shows needs keeping out. The honest
#: reading of the pair is that this number is uncorrelated with the damage in BOTH directions, and
#: `test_the_bar_admits_pass_dy20_at_every_level_it_could_be_set_to` holds that.
#: What this constant changed, and all it changed, is that the refusal says WHICH faces, from WHICH
#: side, and what the other side read.
#:
#: AND AT 4.0 IT SHAPES A MESSAGE RATHER THAN DECIDING ANYTHING - SAID HERE AND NOT ONLY AT THE
#: COMPARISON. `gate_interface_skew`'s PASS arm for an all-interface region is `worst <=
#: INTERFACE_SKEW_BAR`, and while this equals `CHECKMESH_SKEW_BAR` THAT ARM IS UNREACHABLE:
#: checkMesh puts a face in `skewFaces` only for EXCEEDING `skewThreshold_`
#: (`skewness[facei] > skewThreshold_`, primitiveMeshCheck.C:597), so every located face is already
#: over 4 and the printed maximum is too. A region with interface skew faces therefore ALWAYS takes
#: the refusing arm, and a region with none never reaches the comparison at all. Read it as a live
#: gate only once somebody raises it: at 20 the arm fires and the two numbers q10's regions print
#: become a PASS, which is the whole reason the bar's own test monkeypatches it to 20 rather than
#: asserting a pass at 4. Nothing below rounds or re-tests the membership rule, so this is a
#: property of checkMesh's `>`, not of this module.
INTERFACE_SKEW_BAR = 4.0


@dataclass(frozen=True)
class Verdict:
    name: str
    passed: bool | None          # None means N/A: there was nothing here to judge
    why: str

    def line(self) -> str:
        state = "N/A " if self.passed is None else ("PASS" if self.passed else "FAIL")
        return f"{state}  {self.name}: {self.why}"


def _unreadable(name: str, **values) -> Verdict | None:
    """FAIL when any measurement handed to a gate is not a finite number.

    NOT N/A and not a pass. Every comparison in this module is `>` or `<`, and both are False for
    NaN, so a non-finite input silently clears every bar it is tested against. Measured: one NaN in
    a distance array turned a mesh failing by 16.8 um into a PASS.
    """
    bad = [f"{k}={v!r}" for k, v in values.items()
           if v is None or not isinstance(v, (int, float)) or not math.isfinite(float(v))]
    if not bad:
        return None
    return Verdict(name, False,
                   f"refused: {', '.join(bad)} is not a finite measurement, and every bar in this "
                   f"module is a comparison that a non-finite value clears silently")


def _axis_cells(cell) -> tuple[tuple[float, ...] | None, str]:
    """The three delivered cell edges, or None and why they are not readable.

    THE SHAPE IS `measure.delivered_cell`'s `cell_m` FIELD: three lengths in metres in axis
    order, each solved from one patch's own face areas. Nothing planned or requested may enter
    here; the bar is a fraction of the cell the mesh HAS.

    AND IT IS NO LONGER NULL ON A BODY-FITTED WALL. `cell_from_patch_areas` alone is a lattice
    ruler - it needs one face area per axis, which a wall snapped onto the CAD does not have -
    so this arm refused C4h, whose wall is 0.0027 um from the part, FOR BEING BODY-FITTED.
    `measure.delivered_cell` falls back to `cell_from_face_rungs`, which reads the cell off the
    mesher's own 4**k area ladder, and the runner now publishes that. A null `cell_m` here now
    means BOTH rulers refused.
    """
    if cell is None:
        return None, ("no per-axis cell reached this gate, so there is no bar to judge the "
                      "per-axis wall error against and the per-axis arm cannot be cleared. Pass "
                      "`measure.delivered_cell(p)['cell_m']` as `cell_m`, or carry it on "
                      "the report under the same key. Both of its rulers have to refuse for "
                      "that field to be absent: the lattice one on a snapped wall, and the "
                      "octree-ladder one on a patch with more than one cell size per axis")
    try:
        trip = tuple(float(c) for c in cell)
    except (TypeError, ValueError):
        return None, f"the per-axis cell {cell!r} is not three lengths"
    if len(trip) != 3:
        return None, f"the per-axis cell {cell!r} is {len(trip)} length(s) and not three"
    unusable = [f"{'xyz'[i]}={c!r}" for i, c in enumerate(trip)
                if not math.isfinite(c) or c <= 0.0]
    if unusable:
        return None, (f"the per-axis cell is not a length on {', '.join(unusable)}, and a bar "
                      f"that is a fraction of it would be a comparison against nothing")
    return trip, ""


def _share_over(over, bar: float):
    """The area share beyond `bar`, found by VALUE rather than by key identity.

    `measure.wall_position_error` keys `area_share_over` by the float bar itself, and
    `GateCtx.manifest_or_load` reads the manifest back off disk - so json turns the key 5.0e-6
    into the string "5e-06" and a plain `.get(POSITION_TAIL_BAR_M)` answers None. The same
    position dict passed in memory and failed after a round trip, and the gate then refused the
    mesh for carrying "no area share beyond 5.0 um" when it carried exactly that.
    """
    if not isinstance(over, dict):
        return None
    for k, v in over.items():
        try:
            if abs(float(k) - bar) <= bar * 1e-9:
                return v
        except (TypeError, ValueError):
            continue
    return None


def gate_position(error: dict, cell_m=None) -> Verdict:
    """Is the wall where the CAD says it is, PER AXIS, against that axis's own cell.

    `error` is `measure.wall_position_error`'s report. `cell_m` is the delivered cell along each
    axis, three lengths in metres in axis order, which is `measure.delivered_cell`'s
    `cell_m` field; it is read off `error["cell_m"]` when the caller passes nothing.

    WHY PER AXIS. A wall quantised onto a lattice can only sit on a lattice plane, so its error
    scales with the cell of the axis it was quantised along and with nothing else. Measured on the
    delivered plate: x 1.9141 um on a 7.7390 um cell, z 13.9174 um on a 100.6036 um cell, y exact.
    Those are 0.2473 and 0.1383 of their own cells - the x arm at its construction floor and the z
    arm at an eighth of a coarse cell - and one absolute number calls the first worse than the
    second. The module docstring carries the three measurements that retired that number.

    AND THE PER-AXIS ARM IS NOT THE WHOLE GATE. It cannot refuse a coarse axis whose lattice missed
    a plane the part has, because that error is bounded by half that axis's cell as well; the
    absolute tail arm is what refuses those, and it keeps its own measurement.
    """
    if not error.get("faces"):
        return Verdict("wall position", None, error.get("why") or "no faces to measure")
    awm = error.get("area_weighted_mean_m")
    p99 = error.get("p99_m")
    mx = error.get("max_m")
    refused = _unreadable("wall position", area_weighted_mean_m=awm, p99_m=p99, max_m=mx)
    if refused is not None:
        return refused

    tail = _share_over(error.get("area_share_over"), POSITION_TAIL_BAR_M)
    bad = []
    if tail is None:
        bad.append(f"the report carries no area share beyond {POSITION_TAIL_BAR_M * 1e6:.1f} um, "
                   f"so the tail is unmeasured and cannot be cleared")
    elif tail > POSITION_TAIL_SHARE:
        bad.append(f"{tail * 100:.3f}% of the wall area sits beyond "
                   f"{POSITION_TAIL_BAR_M * 1e6:.1f} um, over the "
                   f"{POSITION_TAIL_SHARE * 100:.3f}% tail allowance")

    # THE PER-AXIS ARM, and every way it can fail to be judged is a FAIL and not a silent pass -
    # the same decision as the tail arm one block up, for the same reason. A report with no
    # `per_axis`, a patch with no axis-aligned face, and a caller that handed over no cell all
    # leave the arm with no reading to compare, and an arm that switches itself off on a report
    # missing a key is the silent pass the across gate's quantisation arm was already fixed for.
    per_axis = error.get("per_axis")
    cells, why_cell = _axis_cells(cell_m if cell_m is not None else error.get("cell_m"))
    lines: list[str] = []
    #: Axes judged on the plain per-axis mean because the report carried no area-weighted one.
    #: Named once in the verdict rather than inside each axis's clause, so the clause keeps the
    #: format eight tests read it by.
    unweighted_axes: list[str] = []
    judged = 0.0
    if per_axis is None:
        bad.append("the report carries no per-axis wall error, so the per-axis arm has nothing to "
                   "judge and cannot be cleared")
    elif not per_axis:
        bad.append("no face in this patch lies within a degree of an axis, so there is no "
                   "per-axis reading and the per-axis arm cannot be cleared")
    elif cells is None:
        bad.append(why_cell)
    else:
        for i, ax in enumerate("xyz"):
            rec = per_axis.get(ax)
            if not rec:
                continue
            # THE AREA-WEIGHTED MEAN, which is what this bar is justified against. `mean_m`
            # is a plain mean over the axis's faces and is kept for continuity with every earlier
            # reading; a report that carries only the plain one is judged on it and says so,
            # because refusing a whole mesh over a field name is worse than judging the number
            # that is there and naming it.
            mean_i = rec.get("mean_area_weighted_m")
            weighted = mean_i is not None
            if not weighted:
                mean_i = rec.get("mean_m")
            max_i = rec.get("max_m")
            share_i = rec.get("area_share")
            r = _unreadable("wall position", **{f"{ax}_mean_m": mean_i, f"{ax}_max_m": max_i,
                                                f"{ax}_area_share": share_i})
            if r is not None:
                return r
            cell_i = cells[i]
            judged += share_i
            if not weighted:
                unweighted_axes.append(ax)
            lines.append(f"{ax} {mean_i * 1e6:.4f} um = {mean_i / cell_i:.4f} of its "
                         f"{cell_i * 1e6:.4f} um cell over {share_i * 100:.2f}% of the area, "
                         f"worst face {max_i * 1e6:.4f} um = {max_i / cell_i:.3f} of it")
            if mean_i > POSITION_MEAN_CELL_FRAC * cell_i:
                bad.append(f"{ax} sits {mean_i * 1e6:.4f} um off the CAD, which is "
                           f"{mean_i / cell_i:.4f} of its own {cell_i * 1e6:.4f} um cell and over "
                           f"the {POSITION_MEAN_CELL_FRAC:.2f} that a lattice with uniform phase "
                           f"reads, so this axis is not quantised onto the CAD: it is off it")
        if not lines:
            bad.append("the report's per-axis block names no axis, so the per-axis arm has "
                       "nothing to judge and cannot be cleared")

    why = (f"area-weighted {awm * 1e6:.4f} um over {error['faces']:,} faces, p99 "
           f"{p99 * 1e6:.4f} um; worst single face {mx * 1e6:.4f} um, which is reported and not "
           f"gated"
           + ("" if tail is None else
              f"; {tail * 100:.3f}% of the area beyond {POSITION_TAIL_BAR_M * 1e6:.1f} um"))
    if lines:
        why += (f"; per axis against {POSITION_MEAN_CELL_FRAC:.2f} of that axis's own cell: "
                + ", ".join(lines)
                + f" (half a cell is {POSITION_MAX_CELL_FRAC:.2f} and is the most a snap can move "
                  f"a face off a grid); the per-axis arm judged {judged * 100:.2f}% of the area "
                  f"and the tail arm judges all of it"
                + ("" if not unweighted_axes else
                   f"; {'/'.join(unweighted_axes)} judged on the plain per-axis mean because the "
                   f"report carries no area-weighted one, and this bar is justified against an "
                   f"area integral"))

    # WHICH WALLS WERE MEASURED, in words. A patch whose depth-axis share is zero does not contain
    # the channel floor or ceiling, because a block running exactly from floor to ceiling puts both
    # on the domain boundary. Three headline numbers were quoted off such patches before this said
    # so, and any mesh a customer receives contains the floor.
    share = error.get("area_share")
    axis = int(error.get("depth_axis", 1))
    if share is not None and share[axis] <= 0.0:
        why += (f"; THIS PATCH HAS NO FACES NORMAL TO {'xyz'[axis]}, so the channel floor and "
                f"ceiling are not in this measurement and this is a SIDEWALL error. A block whose "
                f"{'xyz'[axis]} runs from floor to ceiling puts both on the domain boundary")
    elif share is not None:
        why += (f"; {100 * share[axis]:.2f}% of the area is normal to {'xyz'[axis]}, so the floor "
                f"and ceiling ARE in this measurement")
    return Verdict("wall position", not bad, why + ("; " + "; ".join(bad) if bad else ""))


def _populations(modes, cell_m: float) -> tuple[list[str] | None, str]:
    """Each width population as THIS mesh measured it, in microns and in cells of THIS mesh's cell.

    IN CELLS, BECAUSE THAT IS WHAT MAKES A FOREIGN NUMBER VISIBLE ON ITS FACE. This arm used to
    quote the delivered cfMesh plate's "92.57% at 100.6 um with 5.17% at 125.8 and 2.26% at 75.4,
    one 25.16 um cell either side" as literals, interpolating only the population count, on any
    mesh with more than one population. Those three are 4, 5 and 3 cells of that mesh's 25.1578 um
    cell; on this route's 7.7390 um lattice the same 25.16 um step is 3.25 cells, which a
    `castellate false` grid cannot build. `measure.cells_across` already returns the populations as
    (width, share) pairs, so there was never anything to compute.
    """
    out = []
    for k, m in enumerate(modes):
        try:
            width, share = m
            width, share = float(width), float(share)
        except (TypeError, ValueError):
            return None, (f"width population {k} is {m!r} and not a (width, share) pair, so the "
                          f"quantisation arm cannot be cleared")
        if not (math.isfinite(width) and math.isfinite(share)):
            return None, (f"width population {k} is {m!r}, which is not a finite measurement, and "
                          f"every bar in this module is a comparison a non-finite value clears")
        out.append(f"{share * 100:.2f}% at {width * 1e6:.4f} um ({width / cell_m:.4f} cells)")
    return out, ""


def gate_across(across: dict, across_cell_m: float) -> Verdict:
    """Does the mesh span the passage the number of times the customer asked for.

    `across` is `measure.cells_across`'s report and `across_cell_m` MUST be the pitch measured off
    the mesh's own points - `measure.cell_pitch`. Handing it a cell size the plan chose makes this
    a channel-WIDTH check wearing a cell-count name: it answered 13.00 on a mesh that delivers
    12.00 because it divided by the cell that had been asked for, and no arrangement of the mesh
    could have made it answer anything else.
    """
    refused = _unreadable("cells across", across_cell_m=across_cell_m)
    if refused is not None:
        return refused
    if across_cell_m <= 0:
        return Verdict("cells across", False,
                       f"the across cell is {across_cell_m!r}, which is not a length")

    # A MESH WHOSE EVERY GAP IS WRONG USED TO ESCAPE TO N/A. `measure.cells_across` filters gaps to
    # +-30% of the declared passage before it reports anything, so a mesh that fused most of its
    # channels into metal had no gap left in the window and came back with median_m None - which
    # read as "nothing here to judge" and scored the same as a good mesh. That is a FAIL: the
    # passages were measured, and none of them is the passage.
    if across.get("all_gaps_off"):
        return Verdict("cells across", False,
                       (across.get("why") or "no gap is near the declared passage")
                       + ". Every gap was measured and none is the passage, so this is a mesh "
                         "whose channels are wrong and not a window with nothing in it")
    if across.get("median_m") is None:
        return Verdict("cells across", None, across.get("why") or "no passage measured")

    med = across["median_m"]
    cv = across.get("cv")
    refused = _unreadable("cells across", median_m=med, cv=cv)
    if refused is not None:
        return refused

    n = med / across_cell_m
    bad = []
    lo = ACROSS_FLOOR * (1.0 - ACROSS_TOL)
    hi = ACROSS_CEILING * (1.0 + ACROSS_TOL)
    if not (lo <= n <= hi):
        bad.append(f"{n:.4f} across is outside {ACROSS_FLOOR} to {ACROSS_CEILING} "
                   f"(the bars are {lo:.4f} and {hi:.4f}, which carry the "
                   f"{ACROSS_TOL * 100:.2f}% the plane-count instrument is good to)")
    if cv > WIDTH_CV_BAR:
        # THE CAD'S OWN FIGURE, RE-MEASURABLE. This used to read "(the CAD's own is 0.89%)", which
        # no clip of either customer STL reproduces through this instrument - and a mesh whose wall
        # is ON the CAD returns the CAD's own spread, so quoting a figure 10x tighter than the part
        # told the reader the mesh had a defect the part has. See `WIDTH_CV_BAR`.
        bad.append(f"width CV {cv * 100:.2f}% is over {WIDTH_CV_BAR * 100:.0f}% "
                   f"(this instrument reads {CAD_MEASURED_CV * 100:.2f}% on the customer's own "
                   f"CAD, which is over the bar too, so this arm may be refusing the part)")
    # A MISSING `modes` KEY USED TO BE A SILENT PASS: `len(across.get("modes") or [])` is 0, which
    # is never over the ceiling, so the quantisation arm switched itself off on any report that did
    # not carry the key - including every report built by hand or by an older measure.
    shares = ""
    if "modes" not in across or across["modes"] is None:
        bad.append("the report carries no width populations, so the quantisation arm has nothing "
                   "to judge and cannot be cleared")
    else:
        pops, why_pops = _populations(across["modes"], across_cell_m)
        if pops is None:
            bad.append(why_pops)
        else:
            shares = ", ".join(pops)
            modes = len(across["modes"])
            if modes > MAX_WIDTH_MODES:
                # THIS MESH'S OWN POPULATIONS, which is defect 4 in the module docstring: this
                # message used to quote the delivered cfMesh plate's distribution as literals on
                # any mesh with more than one population, and it was read up the chain as the
                # measurement of whatever mesh was being gated.
                bad.append(f"{modes} width populations, so the wall is quantised: {shares}, "
                           f"measured on THIS mesh at its own {across_cell_m * 1e6:.4f} um cell")

    modes_n = len(across["modes"]) if across.get("modes") else 0
    why = (f"{n:.4f} cells across a median {med * 1e6:.4f} um passage at a measured "
           f"{across_cell_m * 1e6:.4f} um cell, CV {cv * 100:.2f}%, {modes_n} population(s)"
           + (f" - {shares}" if shares else ""))
    # A GRID-QUANTISED MESH HAS AN INTEGER ANSWER. `castellate false` makes every channel a whole
    # number of cells, so when the widths are one population the honest reading is that integer,
    # and the fractional part is the instrument. Said out loud so nobody reads 11.9984 as a mesh
    # that fell short of twelve.
    if modes_n == 1 and abs(n - round(n)) <= ACROSS_TOL * max(1.0, n):
        why += (f"; the widths are one population and this is a grid, so the mesh has "
                f"{round(n)} cells across every channel and the {abs(n - round(n)):.4f} is the "
                f"instrument")
    return Verdict("cells across", not bad, why + ("; " + "; ".join(bad) if bad else ""))


def gate_angle(mesh_offaxis_pct: float, cad_offaxis_pct: float, *,
               axis_tol_deg: float = ANGLE_AXIS_TOL_DEG) -> Verdict:
    """Did the mesh keep the angled wall the CAD has in the same window.

    Referenced to the CAD here and not to the axes, because the axes answer the wrong question on
    this part. N/A when the CAD here is essentially axis-parallel: a window with nothing angled in
    it cannot test whether a mesh flattens angles, and saying PASS there would be a lie of
    omission.

    BOUNDED ON BOTH SIDES. Too little angled wall is a staircase; far too much is not a better
    snap but a mismatched window, and a mesh at 5.8x the CAD PASSED while printing "kept 580.9%".
    """
    refused = _unreadable("angled wall", mesh_offaxis_pct=mesh_offaxis_pct,
                          cad_offaxis_pct=cad_offaxis_pct, axis_tol_deg=axis_tol_deg)
    if refused is not None:
        return refused
    # THE TOLERANCE IS RECORDED IN THE VERDICT because both shares must come from the same
    # instrument in the same box - see the module docstring. Re-measured across 0.5 to 15 degrees
    # the ratio moves 117% to 104%, so the tolerance is second order; the window is not.
    if cad_offaxis_pct < ANGLE_MEANINGFUL_PCT:
        return Verdict("angled wall", None,
                       f"the CAD here is {cad_offaxis_pct:.4f}% off-axis, so there is no angled "
                       f"wall to flatten and this window cannot judge it")
    floor = ANGLE_RETENTION * cad_offaxis_pct
    ceiling = ANGLE_CEILING * cad_offaxis_pct
    kept = mesh_offaxis_pct / cad_offaxis_pct
    why = (f"the mesh is {mesh_offaxis_pct:.4f}% off-axis against the CAD's {cad_offaxis_pct:.4f}% "
           f"here, both measured {axis_tol_deg:g} degrees off axis, so it kept {kept * 100:.1f}% "
           f"of the angled wall; the band is {floor:.4f}% to {ceiling:.4f}%. A staircase keeps 0%")
    if mesh_offaxis_pct > ceiling:
        why += (f". {kept * 100:.1f}% is more angled wall than the CAD has, which is a mismatched "
                f"window or a rotated wall and not a better snap")
    return Verdict("angled wall", floor <= mesh_offaxis_pct <= ceiling, why)


def gate_conformal(conf: dict) -> Verdict:
    """Do the two regions SHARE their interface faces.

    `conf` is `measure.conformality`'s report. Equal face counts are necessary and not sufficient:
    they stay equal while the geometry drifts, which is why the nearest-neighbour DISTANCE between
    the two face-centre sets is the test that decides. Matching two separately built meshes
    afterwards was measured on this part at +34% / -40% local flux error over 21,708,529 faces and
    refused.
    """
    if conf.get("why"):
        return Verdict("conformal interface", False, conf["why"])
    na, nb = conf["faces"]
    # AN INTERFACE WITH NO FACES IS A FAIL AND NOT AN ERROR. `measure.conformality` used to raise
    # an unhandled ValueError on a zero-face patch, so this gate was never reached at all on
    # exactly the split that had gone wrong.
    if not na or not nb:
        return Verdict("conformal interface", False,
                       f"the interface has {na:,} faces on one side and {nb:,} on the other, so "
                       f"the two regions do not meet. A split that produced no shared face is a "
                       f"failed split, not an unmeasurable one")
    refused = _unreadable("conformal interface", area_rel_diff=conf.get("area_rel_diff"),
                          worst_centre_distance_m=conf.get("worst_centre_distance_m"))
    if refused is not None:
        return refused
    bad = []
    if not conf["count_match"]:
        bad.append(f"{na:,} faces against {nb:,}")
    if conf["area_rel_diff"] > AREA_REL_BAR:
        bad.append(f"areas differ by {conf['area_rel_diff']:.3e}, over the {AREA_REL_BAR:.1e} bar")
    if not conf["position_match"]:
        bad.append(f"a face centre sits {conf['worst_centre_distance_m']:.3e} m from its nearest "
                   f"neighbour on the other side, over a {conf['tol_m']:.3e} m tolerance, so the "
                   f"faces are matched rather than shared - equal counts do not prove otherwise")
    why = (f"{na:,} faces each side, areas equal to {conf['area_rel_diff']:.3e} relative, worst "
           f"face-centre distance {conf['worst_centre_distance_m']:.3e} m against a "
           f"{conf['tol_m']:.3e} m tolerance")
    return Verdict("conformal interface", not bad, why + ("; " + "; ".join(bad) if bad else ""))


def gate_check_mesh(region: str, text: str | None) -> Verdict:
    """checkMesh's own verdict on one region, put into the roster.

    MEASURED: a log carrying `Number of regions: 59`, `***Max non-orthogonality 89.9 > 70`,
    `Max skewness = 18.2 FAILED` and `Failed 5 mesh checks.` was printed in full by the engine and
    then scored ROSTER PASS with exit 0, because it was never appended to the roster.

    A MISSING LOG IS NOT A PASS and neither is the wrong mesh. `-allRegions` reads
    constant/regionProperties, which this chain never writes, so checkMesh warned once and checked
    the PRE-SPLIT root mesh - every `Mesh OK` the chain reported before that was fixed was about a
    different mesh than the one being delivered. That shows up as `No regionProperties` in the log
    and it is a FAIL, not a note.
    """
    name = f"checkMesh {region}"
    if text is None:
        return Verdict(name, False,
                       f"there is no log.checkMesh.{region}, so this region has not been checked. "
                       f"An unchecked region is not a clean one")
    if "No regionProperties" in text:
        return Verdict(name, False,
                       "checkMesh fell back to the default region, so it checked the PRE-SPLIT "
                       "root mesh and not this region. Its verdict is about a different mesh")
    failed = [ln.strip() for ln in text.splitlines()
              if "Failed" in ln and "mesh check" in ln]
    if failed:
        bad = [ln.strip() for ln in text.splitlines()
               if ln.strip().startswith("***") or "FAILED" in ln][:4]
        return Verdict(name, False,
                       f"{failed[-1]} " + (" | ".join(bad) if bad else ""))
    if "Mesh OK" not in text:
        return Verdict(name, False,
                       "the log carries neither `Mesh OK` nor a `Failed N mesh checks` line, so "
                       "checkMesh did not reach a verdict on this region")
    keep = [ln.strip() for ln in text.splitlines()
            if any(w in ln for w in ("cells:", "Number of regions", "Max aspect",
                                     "non-orthogonality", "Max skewness"))][:5]
    return Verdict(name, True, "Mesh OK: " + " | ".join(keep))


#: `Max skewness = 4.09397225225, 4 highly skew faces detected ...` / `Max skewness = 3 OK.`
_SKEW_MAX = re.compile(r"Max skewness\s*=\s*([0-9.eE+\-]+)")
#: How many checkMesh said it found, which is the cross-check on how many indices were handed over.
_SKEW_COUNT = re.compile(r",\s*(\d+)\s+highly skew faces detected")
_INTERNAL_FACES = re.compile(r"^\s*internal faces:\s*(\d+)\s*$", re.M)
#: checkMesh's own patch table, which is where the patch extents come from rather than a second
#: read of `constant/<region>/polyMesh/boundary`: `              domain_box     2445     3139  ok`
_PATCH_ROW = re.compile(r"^\s{2,}(\w[\w.\-:]*)\s+(\d+)\s+(\d+)\s+\S", re.M)
#: WHERE THAT TABLE IS, because the row shape alone is not enough to find it. checkMesh prints four
#: name-then-two-numbers tables in a row - patches, faceZones, cellZones, pointZones - and
#: `_PATCH_ROW` matches a row of ANY of them. Measured on the real three-region wincht run
#: (/home/rehaan/bodyfit_dx/arc/ev/wincht): scanning the whole log built SEVEN patches for a fluid
#: region whose patch table has two, the extras being `fluid 0`, `chip 0` off the faceZone table
#: and `fluid 5376`, `chip 0`, `solid 0` off the cellZone table - and on the chip log a phantom
#: `chip 768` from the cellZone row, a patch of 768 faces on a mesh with 2,576. Nothing was
#: misattributed by it, because every phantom lands past `nFaces` and `interface_suffix` matched
#: none of their names, but the docstring below said the parse read the patch table and it did not.
#: So the scan is bounded: from checkMesh's own header to the next `Checking ...` block.
_PATCH_TABLE = re.compile(r"^Checking patch topology[^\n]*\n(.*?)(?=^Checking |\Z)",
                          re.M | re.S)


def skew_face_split(text: str | None, skew_faces, *, interface_suffix: str = "_to_") -> dict:
    """Which faces checkMesh's ONE skewness number is actually about, bucketed by patch.

    THE PARSE IS HERE AND NOT IN `measure.py` ON PURPOSE AND NOT BY PREFERENCE: `gate_check_mesh`
    already reads this same log text line by line for its verdict, so a second reader of the same
    string in another module would be the thing to justify. The region's own checkMesh log carries
    every number this needs except the face indices - `internal faces:` and the `Patch Faces
    Points Surface topology` table, whose rows are in `boundary`-file order, so each patch's
    `startFace` is the running total from `internal faces:`. The indices come from the set checkMesh
    writes itself (`<<Writing N skew faces to set skewFaces`).

    AND IT IS THAT TABLE AND NOT ANY OTHER, which is what `_PATCH_TABLE` is for and what the first
    version of this reader got wrong on a three-region log. A log with no `Checking patch topology`
    header at all still falls back to the whole text, which is what this did everywhere: that keeps
    an unfamiliar log shape parsing exactly as it used to rather than turning every boundary index
    into an unplaced one. No real checkMesh log to hand is in that case: the header is present in
    all three wincht logs, both q10 logs, both logs of the high-aspect-ratio case built for
    `runner._write_interface_skew`, and clk2's. That is "every one I have", not "unconditional" -
    `checkTopology` is not in the source copy here, so this is the fallback and not an assertion.

    RETURNS A MEASUREMENT AND NO VERDICT. `None` for `max_skew` and an empty `by_patch` are what an
    unreadable or absent log look like, and `gate_interface_skew` fails on them rather than
    treating a silence as a clean interface.
    """
    out: dict = {"max_skew": None, "internal": 0, "boundary": 0, "interface": 0,
                 "by_patch": {}, "n_skew": 0, "n_internal_faces": None, "unplaced": 0,
                 "interface_faces": 0, "n_reported": 0, "interface_patch_faces": {}}
    if not text:
        return out
    mc = _SKEW_COUNT.search(text)
    if mc:
        out["n_reported"] = int(mc.group(1))
    m = _SKEW_MAX.search(text)
    if m:
        try:
            out["max_skew"] = float(m.group(1))
        except ValueError:
            out["max_skew"] = None
    mi = _INTERNAL_FACES.search(text)
    if mi is None:
        return out
    n_int = int(mi.group(1))
    out["n_internal_faces"] = n_int
    patches: list[tuple[str, int, int]] = []
    start = n_int
    mt = _PATCH_TABLE.search(text)
    table = mt.group(1) if mt else text
    for row in _PATCH_ROW.finditer(table):
        nm, nf = row.group(1), int(row.group(2))
        if nm in ("Patch",):
            continue
        patches.append((nm, nf, start))
        start += nf
        if interface_suffix in nm:
            out["interface_faces"] += nf
            out["interface_patch_faces"][nm] = out["interface_patch_faces"].get(nm, 0) + nf
    idx = sorted(int(i) for i in (skew_faces or []))
    out["n_skew"] = len(idx)
    for i in idx:
        if i < n_int:
            out["internal"] += 1
            continue
        out["boundary"] += 1
        for nm, nf, sf in patches:
            if sf <= i < sf + nf:
                out["by_patch"][nm] = out["by_patch"].get(nm, 0) + 1
                if interface_suffix in nm:
                    out["interface"] += 1
                break
        else:
            out["unplaced"] += 1
    return out


def _skew_num(v) -> str:
    """A skewness as six decimals, EXCEPT where six decimals would print it as zero.

    `0.000000` is what `{:.6f}` makes of wincht's fluid side, whose log says
    `Max skewness = 5.24531016663e-13 OK.`, and a refusal that says a region reads zero when its
    log says 5.2e-13 is saying something the log does not. Everything the bar is ever compared
    against is O(1), so this only ever fires on a region that is orthogonal to rounding.
    """
    if not isinstance(v, float):
        return "no printed maximum"
    return f"{v:.6f}" if v == 0.0 or abs(v) >= 1e-6 else f"{v:.3e}"


def interface_partners(region: str, split: dict, *, interface_suffix: str = "_to_") -> dict:
    """{the region on the far side: how many faces this region names for it}, off the patch names.

    `splitMeshRegions -cellZonesOnly` names each interface patch `<mine>_to_<theirs>`, so the patch
    table in the region's own checkMesh log already says who is on the other side of what. THIS IS
    THE ONLY HONEST WAY TO SAY "THE OTHER SIDE": picking the other region by whose skewness reads
    higher names the wrong one as soon as there are three regions, and that is measured, not
    feared - on the real wincht run (/home/rehaan/bodyfit_dx/arc/ev/wincht, fluid + solid + chip)
    the solid's 3.144681238 is on its 1,168-face interface with the FLUID, and the by-maximum pick
    printed `the other side of the same surface, chip` - a 48-face interface - because chip's
    1.86e-09 beats fluid's 5.25e-13.
    """
    out: dict = {}
    for nm, nf in (split.get("interface_patch_faces") or {}).items():
        head, sep, tail = str(nm).partition(interface_suffix)
        if sep and head == region and tail:
            out[tail] = out.get(tail, 0) + int(nf)
    return out


def gate_interface_skew(region: str, split: dict, *, others=(),
                        n_interface_faces: int | None = None,
                        interface_suffix: str = "_to_") -> Verdict:
    """Say which skewness number this is, and what the far side of each shared surface read.

    THE DEFECT THIS GATE EXISTS FOR IS A SENTENCE, not a bar. `gate_check_mesh` refuses a region on
    `Failed 1 mesh checks` and quotes `***Max skewness = 4.09397225225`, and that reads as a
    property of this region's mesh. On a two-region deliverable it is usually a property of the
    INTERFACE and of which side `splitMeshRegions` made the owner - see `INTERFACE_SKEW_BAR` for
    the kernel-level reason and the q10 numbers. Two regions then refuse the same surface twice,
    with two different numbers, and the run reports whichever is worse as if it were the mesh.

    `others` IS EVERY OTHER REGION AND NOT ONE CHOSEN FOR ME, which is the correction to how this
    first shipped. It took a single `other=(name, split)` that the runner picked by whose maximum
    was higher, and then called it "the other side of the same surface" - true of two regions and
    FALSE of three, measured on wincht (see `interface_partners`). Only a region this one names a
    `<mine>_to_<theirs>` patch for is quoted as a far side, each against ITS OWN matching patch,
    and the bar is applied over this region and those partners alone.

    THIS GATE DOES NOT MOVE THE BAR. `INTERFACE_SKEW_BAR == CHECKMESH_SKEW_BAR`, so every mesh
    `gate_check_mesh` refuses is still refused - and at that value the PASS arm it reaches for is
    unreachable, which `INTERFACE_SKEW_BAR` now says in its own right. What it adds is the split
    (internal against the hard threshold, interface against its own named one), the share of the
    interface involved, and the far side's reading of the same patch printed BESIDE this one
    instead of in place of it.

    AND A SKEW FACE THAT IS NOT ON THE INTERFACE IS NOT EXCUSED. `by_patch` is reported in full, so
    a count on `domain_box` or on an unplaced index reads as what it is.
    """
    name = f"interface skewness {region}"
    if split.get("n_internal_faces") is None:
        return Verdict(name, False,
                       "this region's checkMesh log does not carry an `internal faces:` count, so "
                       "where its skewness number sits was not established. A skewness that was "
                       "not located is not an interface artifact and not a clean interior")
    mx = split.get("max_skew")
    n_int, n_bnd, n_if = split["internal"], split["boundary"], split["interface"]
    unplaced = split.get("unplaced", 0)
    # THE SET IS THE ONLY THING NOT READ FROM THE LOG, so it is the only thing that can go missing
    # without the log saying so, and a missing set reads as "no skew faces" - which is this gate
    # passing a region checkMesh refused. checkMesh prints its own count beside the maximum, so the
    # two are cross-checked: a binary `sets/skewFaces`, a truncated read, or a set that did not
    # come home all land here rather than on the PASS branch.
    reported = split.get("n_reported", 0)
    if reported and split.get("n_skew", 0) != reported:
        return Verdict(name, False,
                       f"checkMesh reported {reported:,} highly skew faces and this run located "
                       f"{split.get('n_skew', 0):,} of them, so where that number sits was not "
                       f"established. The maximum it printed is "
                       + (f"{mx:.6f}" if isinstance(mx, float) else "not readable")
                       + "; an unread `sets/skewFaces` is not an empty one")
    total_if = n_interface_faces or split.get("interface_faces") or 0
    partners = interface_partners(region, split, interface_suffix=interface_suffix)
    share = ""
    if total_if:
        share = f", {100.0 * n_if / total_if:.4f}% of the {total_if:,} interface faces"
        # AND WHICH INTERFACES THOSE ARE, once there is more than one. The denominator above is
        # every interface face this region has, which on a three-region mesh is two surfaces
        # summed - wincht's solid is 1,168 to the fluid plus 48 to the chip - so a share quoted
        # against it is not a share of the surface the maximum came off.
        if len(partners) > 1:
            share += (" across " + str(len(partners)) + " interfaces ("
                      + ", ".join(f"{region}{interface_suffix}{p} {n:,}"
                                  for p, n in sorted(partners.items())) + ")")
    where = ", ".join(f"{k} {v:,}" for k, v in sorted(split["by_patch"].items())) or "none"
    said = (f"max skewness {_skew_num(mx)}" if isinstance(mx, float)
            else "max skewness not printed")
    osplits = {str(nm): sp for nm, sp in (others or ()) if sp}
    far: list[str] = []
    far_read: list[float] = []
    for p, nf in sorted(partners.items()):
        osp = osplits.get(p)
        if osp is None:
            continue
        omx = osp.get("max_skew")
        opatch = f"{p}{interface_suffix}{region}"
        if isinstance(omx, float):
            far_read.append(omx)
        far.append(
            f"; the far side of {region}{interface_suffix}{p} ({nf:,} faces) is {p}'s {opatch}, "
            f"which reads "
            + _skew_num(omx)
            + f" and puts {(osp.get('by_patch') or {}).get(opatch, 0):,} of its own skew faces "
              f"there")
    # THE DISAGREEMENT IS ARITHMETIC BETWEEN TWO NUMBERS, so it is only stated when both of them
    # are about ONE surface: one partner, and every one of this region's located skew faces on
    # that partner's patch. With two partners the two maxima can be off two different surfaces,
    # which is exactly the subtraction that reached the customer on the three-region path.
    if len(partners) == 1 and len(far_read) == 1 and isinstance(mx, float):
        only = next(iter(partners))
        if n_bnd and n_if == n_bnd and split["by_patch"].get(
                f"{region}{interface_suffix}{only}", 0) == n_if:
            far.append(f", a disagreement of {abs(far_read[0] - mx):.6f} on one surface")
    why = (f"{said} over {split['n_skew']:,} skew faces: {n_int:,} INTERNAL, {n_bnd:,} boundary "
           f"of which {n_if:,} on the interface{share} ({where})" + "".join(far))
    if n_int:
        return Verdict(name, False,
                       f"{why}; {n_int:,} of them are INTERNAL faces, judged by the same kernel "
                       f"that set the {CHECKMESH_SKEW_BAR:g} threshold, so this is interior "
                       f"skewness and not a split artifact")
    if unplaced:
        return Verdict(name, False,
                       f"{why}; {unplaced:,} skew face indices fall in no patch this log names, so "
                       f"they were not located and cannot be attributed to the interface")
    if n_bnd and not n_if:
        return Verdict(name, False,
                       f"{why}; every skew face is on a boundary that is not the interface, so "
                       f"nothing here is explained by the split")
    if not n_bnd:
        return Verdict(name, True, f"{why}; nothing over the threshold")
    # THE ONLY ARM THE NAMED BAR IS COMPARED AT, and AT 4.0 ONE SIDE OF IT CANNOT BE REACHED.
    # Raising `INTERFACE_SKEW_BAR` has to be able to change this answer or the constant is a
    # comment and the real bar is still checkMesh's 4 deciding set membership - and it can, at 20.
    # At 4.0 it cannot: checkMesh put these faces in the set for EXCEEDING 4, so `worst > 4` is
    # already true of every one of them and the PASS return below is dead code today. Which makes
    # the honest description of this constant at its shipped value "it shapes the message", not
    # "it binds"; `INTERFACE_SKEW_BAR`'s own docstring says so now rather than only this comment.
    worst = max((v for v in [mx] + far_read if isinstance(v, float)), default=None)
    if worst is None:
        return Verdict(name, False,
                       f"{why}; every skew face is on the interface but neither side printed a "
                       f"maximum, so there is no number to compare against the "
                       f"{INTERFACE_SKEW_BAR:g} bar")
    if worst <= INTERFACE_SKEW_BAR:
        return Verdict(name, True,
                       f"{why}; all of it is interface and the worst of this region and its "
                       f"{len(far_read)} named far side(s) reads {worst:.6f} against the "
                       f"{INTERFACE_SKEW_BAR:g} interface bar")
    return Verdict(name, False,
                   f"{why}; all of it is interface, measured by checkMesh's owner-cell-only "
                   f"boundary kernel, and the worst of this region and its {len(far_read)} named "
                   f"far side(s) reads {worst:.6f} against the {INTERFACE_SKEW_BAR:g} interface "
                   f"bar - which is still the interior number. THIS NUMBER IS NOT A BOUND ON THE "
                   f"ERROR: a conjugate solve against a three-grid reference moved peak chip "
                   f"temperature by 9.786 mK or 205.849 mK at the SAME skewness depending on how "
                   f"it was driven, and a mesh reading 3.930852 - under this bar, Mesh OK on every "
                   f"region - moved it 160.082 mK. What the bar does is keep this route from "
                   f"accepting anything checkMesh already refused; see gates.INTERFACE_SKEW_BAR "
                   f"for the 73.8x the two kernels differ by on these faces and for the measured "
                   f"reason this is a reported diagnostic and not a guarantee")


def gate_regions(found, expected) -> Verdict:
    """Every region the deliverable is made of has to be on the mesh.

    MEASURED: a case with `regions 1: fluid` ran ZERO conformal gates - the loop that pairs regions
    silently skips a pair whose region is absent - and the two gates that did run carried it to
    ROSTER PASS with exit 0. The chip was never mentioned again. A three-region deliverable that
    arrives with one region is not a pass; it is a mesh that lost two regions.
    """
    have = sorted(str(r) for r in found)
    want = sorted(str(r) for r in expected)
    missing = [r for r in want if r not in have]
    if missing:
        return Verdict("regions", False,
                       f"{missing} missing from the mesh, which carries {have}. Every gate that "
                       f"needs a missing region is silently not run, so a roster without it is "
                       f"shorter rather than worse")
    extra = [r for r in have if r not in want]
    return Verdict("regions", True,
                   f"all of {want} present" + (f", and also {extra}" if extra else ""))


#: WHY A PIECE COUNT OVER ONE IS REPORTED AND NOT REFUSED, per material, and both halves of it are
#: measured. A gate that refused either of these would be wrong about a part we have already read.
#:
#:   fluid  THIS CUSTOMER'S COOLANT IS LEGITIMATELY IN TWO PIECES. Measured on our own watertight
#:          extraction, within 0.046% of the CAD's declared volume: the plate channels 52,140.3
#:          mm3 and an 8 mm outlet bore 1,496.8 mm3, separated by a flat 0.500 mm of metal that
#:          belongs to the ASSEMBLY and not to us; `Inlet` opens on the first, `Outlet` on the
#:          second. AND IT IS ALSO WHAT A REAL DEFECT LOOKS LIKE: a 283M-cell run was refused on 6
#:          fluid pieces of which 4 were 247.998 mm3 of METAL mislabelled as fluid - ordinary
#:          background cells 3.3 to 3.9 mm deep in the metal, winding number 0.0000 against both
#:          shells. The count alone cannot tell those two apart.
#:   solid  A FACE-DISCONNECTED SOLID IS A PINCH, NOT A GAP. Measured on this part: each island
#:          shares exactly 36 POINTS and ZERO faces with the main body, 59 pieces at 8-across and 5
#:          at 2-across. checkMesh counts regions by FACE connectivity, so it calls a pinch a
#:          separate region; the metal is one body and refusing it would refuse the part.
#:
#: AND THE RUN'S OWN REVIEWER BRIEF ASKS FOR THIS, which is how little of it is a new idea: job
#: 743e489f's `review_brief.txt` opens by asking to "Verify that the channel walls follow the CAD
#: geometry and that the internal passages remain open and connected as represented by the part".
#: Connected as represented by the part is a piece count, and no gate on this route produced one.
#:
#: AND WHAT WOULD MOVE THIS TO A VERDICT, stated so the run that earns it can be recognised: the
#: geometry scout ALREADY read this part before meshing - "6 parts, 58 candidate caps, 70 regions,
#: 2 passages, 52,144.5599 + 1,517.227 mm3", the scout's own reading as the record carries it,
#: which nothing here re-measured - so the number the fluid's count should be compared against
#: EXISTS. It is not reachable from here: `manifest["flow_topology"]` is `""` on
#: job 743e489f, `quality` carries no passage count, `GateCtx` carries workspace, engine, domain,
#: intake patches, engine params and the manifest and nothing else, and
#: `cad/fluid_passages.staged_passage_count` reads a `passages_read.json` that this route never
#: writes because it never stages passages (the job's workspace holds no such file). Put the
#: scout's passage count in the manifest and the fluid arm becomes `pieces > passages` - a
#: comparison, still not a threshold. Until then this gate reports and says it is not judging.
#: EVERY SENTENCE HERE IS ABOUT A PART THIS GATE IS NOT LOOKING AT. These are keyed on a region's
#: MATERIAL, so a job reaches its row by having a region typed `fluid` or `solid` and nothing
#: else - not by being the part the measurement was taken on. The first version of this table read
#: "this customer's coolant is in two pieces in the CAD" and "measured on this part, each island
#: shares exactly 36 points", which told any future job those were facts about ITS part; and the
#: solid row ended "so the metal is one body and this count is not a defect", publishing the very
#: verdict the surrounding gate says it is not reaching. Both are now attributed to the run they
#: came from, and the solid row's verdict is struck. The 36-points/59-pieces reading is also not
#: this route's: `cfmesh_conjugate/conjugate.py:2091,2095` measured it on the STAIRCASE route at
#: 8-across and 2-across, and nothing has measured a body-fitted run's islands at all.
PIECE_COUNT_UNJUDGED: dict[str, str] = {
    "fluid": ("nothing on this route carries the number this should be compared against: the "
              "geometry scout reads a passage count off the part before meshing, but its reading "
              "is not in the mesher's workspace and this route stages no passages, so there is no "
              "passage count here to compare a piece count with. More than one piece is not a "
              "defect on its face and it is also the shape of a real one, and both readings are "
              "off OTHER runs, not this part: one customer assembly's coolant is genuinely in two "
              "CAD pieces (channels 52,140.3 mm3 and an 8 mm outlet bore 1,496.8 mm3, separated "
              "by 0.500 mm of the assembly's own metal), while a 283M-cell run was refused on 6 "
              "fluid pieces of which 4 were 247.998 mm3 of metal mislabelled as fluid. Which of "
              "those this count is has not been established here"),
    "solid": ("a solid in face-disconnected pieces can be a PINCH rather than a gap, and on the "
              "one part where that was measured - the staircase route at 8-across and 2-across, "
              "not this one - each island shared exactly 36 points and ZERO faces with the main "
              "body across 59 and 5 pieces. Nothing has measured whether these pieces are pinches, "
              "so the count is reported and not judged"),
}

#: The answer for a region whose material this gate has no reading for, which is neither of the two
#: above. It says the same thing without borrowing either measurement.
PIECE_COUNT_UNJUDGED_ANY = (
    "nothing on this route carries the number this should be compared against, and this gate has "
    "no measurement of its own for this material, so the count is reported and not judged"
)


def gate_mesh_pieces(region: str, v: dict, *, region_type: str = "") -> Verdict:
    """How many separate pieces a delivered region came out in - EVIDENCE first, verdict second.

    MEASURED, job 743e489f, and the reason this exists: `log.checkMesh.fluid:62` says
    `*Number of regions: 3` and `:105` says `Mesh OK.`, `log.checkMesh.solid:68` says 2 and `:110`
    says `Mesh OK.` - one asterisk, no `Failed N mesh checks`, so `gate_check_mesh` PASSES both
    and `gate_regions` passes because both NAMED regions exist. The count did reach the manifest,
    inside the prose of `checkmesh_why`, where nothing parses it and where it survives only
    because `gate_check_mesh` keeps five evidence lines and this is one of them. A delivered
    coolant in pieces is what this product has been refused on before, and no gate said a word.

    THE RULE, and `PIECE_COUNT_UNJUDGED` above carries the measurements behind it:
      - no count in the log: N/A, saying so. A count that was not reported is not a clean one, but
        it is also not this gate's to invent, and the log need not have come home.
      - exactly one piece: PASS. One connected body is the only answer this gate can call clean on
        its own, and checkMesh prints it without an asterisk.
      - more than one: the count and every piece's cell count are reported, and the verdict is
        N/A - UNJUDGED, naming why. Both materials have a recorded reading that says a count over
        one is not by itself a defect, and nothing reachable from a gate says what the right count
        is. An invented threshold here would refuse this customer's own CAD.

    N/A AND NOT A FAIL IS DELIBERATE, and so is N/A rather than a PASS. `judge` scores a roster of
    nothing but N/A as a FAIL, so this verdict must not be the only thing a roster carries for a
    region; `gate_chain._gate_checkmesh` keeps each region's own checkMesh verdict beside it.
    THAT IS NOT THE ARRANGEMENT THIS FIRST CLAIMED: it said "exactly the arrangement `gate_angle`
    has beside `gate_position`", and `gate_angle` genuinely goes through `_verdicts` -> `judge`
    (`gate_chain.py:190-192`) while this verdict is only stringified into `logger.info` and into
    the refusal join (`gate_chain.py:153-159`). So `None` against `True` changes the `N/A` against
    `PASS` prefix of a logged line and nothing a roster scores today. It is still the honest
    prefix - nothing here reached a verdict - but it buys no safety, and what the choice is really
    for is the change that DOES score this verdict. A FAIL would send the pipeline into
    another attempt of a chain that is deterministic in this: job 743e489f's 8,311.8 s would be
    spent again to produce the same three pieces, which is the error the snap gate was just
    corrected for.
    """
    name = f"pieces {region}" if region else "pieces"
    n = v.get("pieces")
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        return Verdict(name, None, str(v.get("why") or "no piece count was read for this region"))
    cells = [int(c) for c in (v.get("cells") or []) if isinstance(c, int)]
    if n == 1:
        return Verdict(name, True, "one connected body: checkMesh found no part of this region "
                                   "that is disconnected from the rest by face")
    said = f"{region or 'this region'} came out in {n} separate pieces that share no face"
    if cells:
        said += (" (" + ", ".join(f"{c:,} cell" + ("" if c == 1 else "s")
                                  for c in sorted(cells, reverse=True)) + ")")
        total = v.get("region_cells")
        if isinstance(total, int) and total > 0:
            said += (f"; they sum to this region's own {total:,} cells exactly"
                     if sum(cells) == total else
                     f"; they sum to {sum(cells):,} against this region's own {total:,} cells, so "
                     f"this reading is not the whole of what checkMesh printed")
        # THE SMALLEST PIECE IS THE FACT A READER MOST NEEDS, so it is not nested under whether
        # the region's own `cells:` line was readable. It used to sit inside the `region_cells`
        # branch above, which made the one fact that distinguishes "a second passage" from "a
        # single stray cell" disappear whenever that line could not be read.
        said += (f", and the smallest of them is {min(cells):,} cell"
                 + ("" if min(cells) == 1 else "s"))
    elif v.get("why"):
        said += f", and {v['why']}"
    return Verdict(name, None, said + ". UNJUDGED: "
                   + PIECE_COUNT_UNJUDGED.get(str(region_type or ""), PIECE_COUNT_UNJUDGED_ANY))


#: WHAT THE CAPTION'S TOTAL IS MADE OF, which is the whole reason this gate reads a breakdown
#: instead of a number. `Finished meshing with N illegal faces (concave, zero area or negative cell
#: pyramid volume)` is hard-coded text: it names three of the nine checks snappy prints
#: IMMEDIATELY ABOVE IT and is printed whatever actually fired. Two runs of this route, each
#: summing to its caption exactly:
#:
#:     job 743e489f, 2026-12-14, the real Corintis plate, N = 4,381,369
#:         volume ratio of neighbour cells < 0.01      4,373,065     99.81%
#:         interpolation weights (0..1) < 0.02             8,304
#:         the other seven, face pyramid volume included       0
#:
#:     bf2, 2026-12-06, the same part, N = 47,341
#:         non-orthogonality > 75 degrees                 47,192     99.69%
#:         face-decomposition tet quality < 1e-15            113
#:         concavity > 80 degrees                             28
#:         determinant < 0.001                                 6
#:         face twist < 0.02                                   2
#:         face pyramid volume                                 0
#:
#: In BOTH the caption's three named conditions account for 0 and 28 faces, and in both the
#: pyramid-volume test - the INVERTED-CELL one, the only class in that caption no solver can
#: integrate over - is zero. Read literally, the caption made a neighbour-volume-ratio count look
#: like negative-volume cells.
#:
#: THE CHECKS A NON-ZERO COUNT OF WHICH THIS GATE DEFERS, AND WHO - IF ANYONE - JUDGES EACH ONE ON
#: THIS ROUTE. Two of the four are judged here and two are judged by nobody, and the difference is
#: stated because the sentence this gate prints says it to a customer. A check this module's table
#: cannot name is not deferred at all:
#:
#:     non_orthogonality      JUDGED, by `gate_check_mesh`: it reads the `Mesh non-orthogonality
#:                            Max:` line of the SAME mesh's own checkMesh and fails on its
#:                            `Failed N mesh checks`. On job 743e489f that line is `Max: 50.26
#:                            Non-orthogonality check OK` beside snappy's 0.
#:                            (`openfoam_criteria.MAX_NON_ORTHO` states the 65-degree bar with
#:                            `gating=False`, so it is the number, not the judge.)
#:     skewness               JUDGED, by `gate_check_mesh`, the same way: `Max skewness = 3  OK`
#:                            on job 743e489f, on the same mesh snappy was counting, and that
#:                            gate keeps the line in its evidence.
#:     interpolation_weights  NOT JUDGED ON THIS ROUTE, and this gate says so rather than naming a
#:     volume_ratio           judge. All three reasons were checked, not assumed:
#:                              - `openfoam_criteria.MIN_FACE_WEIGHT` (0.02) and `MIN_VOL_RATIO`
#:                                (0.01) are both declared `gating=False`, so neither is a bar
#:                                anything refuses on;
#:                              - `engines/bodyfit/criteria.py` publishes NEITHER row, so this
#:                                route has no per-region minimum to draw a bar on;
#:                              - this route's checkMesh runs WITHOUT `-allGeometry`
#:                                (`native.stages`: `checkMesh -constant -region <name>`), and
#:                                without it checkMesh never prints either class at all - job
#:                                743e489f's `log.checkMesh.fluid` goes from `Max skewness = 3`
#:                                straight to `Coupled point location match`.
#:                            These two were 100% of job 743e489f's count, so on that run the
#:                            whole of what was deferred was deferred to nobody. The gate reports
#:                            the count and names the gap; it does not invent a judge for it.
#:
#: WHY THOSE TWO BARS ARE NOT THIS GATE'S VERDICT, in measurements:
#:
#:   - THE SNAP DID NOT DO IT. On job 743e489f the identical block, every sub-count equal, is
#:     printed at line 148 for the mesh handed TO snappy (`Detected 4381369 illegal faces`,
#:     `Checked initial mesh in = 22.48 s`) and at line 1296 for the mesh written out. A gate on
#:     the SNAP that refuses these refuses the PLAN's lattice, and the pipeline's answer to this
#:     gate is to run the identical chain again: that run went to attempt 2 of 5 on a mesh of
#:     69,313,632 cells that took 8,311.8 s to build.
#:   - THE LATTICE IS ANISOTROPIC BY DESIGN, because Corintis require body-fitted walls. The
#:     plan's cell is (7.5571, 845.4286, 99.9997) um, an aspect of 111.8, which the same mesh's
#:     checkMesh reports as `Max aspect ratio = 106.813554849  OK`. Its own `Min volume
#:     3.77853682502e-13` over `Max volume 1.63557501397e-10` is 0.00231, under the 0.01 bar
#:     before a single face is examined, so the coarse-to-fine grading cannot clear minVolRatio
#:     on this lattice at all.
#:   - A DELIVERED MESH CARRIES BOTH MISSES. Job f55ef23e, the conjugate route, published weight
#:     minima 0.0166905 and 0.0197908 against the 0.02 bar and volume ratios 0.00551243 and
#:     0.0018164 against the 0.01 bar - both regions under both bars - and was delivered and
#:     solved (`engines/cfmesh_conjugate/criteria.py`, which carries those six numbers).
#:   - UNMEASURED: what 4,373,065 faces under 0.01 (2.06% of this mesh's 212,270,708 faces) costs
#:     the solve on THIS route. `MIN_VOL_RATIO`'s own rationale says first-order accuracy locally
#:     rather than a refusal, and this route publishes no per-region minimum to draw a bar on -
#:     `engines/bodyfit/criteria.py` declares neither of these two rows. This gate does not claim
#:     the cost is zero. It claims the count is not a verdict on the snap and not a reason to
#:     rebuild a byte-identical mesh.
SNAP_DEFERRED_CHECKS: tuple[str, ...] = (
    "non_orthogonality", "skewness", "interpolation_weights", "volume_ratio",
)

#: THE CLASS NO LIST MAY DEFER, subtracted from the deferred set rather than merely absent from
#: it, so that adding `face_pyramid_volume` to the tuple above cannot turn this gate into "ignore
#: illegal faces". `face pyramid volume` is the inverted/zero-volume-cell test and it is
#: `openfoam_criteria.FATAL_TOPOLOGY` in the shared table - gating=True, "No solver or scheme can
#: integrate over them". `tet_quality` is beside it because checkMesh calls that one an Error in
#: its own words: `***Error in face tets: 22 faces with low quality or negative volume
#: decomposition tets` is, per `cfmesh_conjugate/foam_exec.py`, the only line in either of the
#: plate's two checkMesh reports that checkMesh itself labels an Error.
SNAP_FATAL_CHECKS: tuple[str, ...] = ("face_pyramid_volume", "tet_quality")

#: EVERY OTHER CHECK BLOCKS BY DEFAULT - concavity, face twist, determinant, and any row the
#: breakdown carries that `native.FACES_IN_ERROR_CHECKS` cannot name. This is the conservative
#: direction and it is NOT a measured harm threshold:
#:
#:   - `determinant`: `render/mesh_facts.py:127` records that a count under the 0.001 floor is not
#:     by itself a folded cell ("a POSITIVE minimum means nothing is folded however many sit under
#:     the advisory floor"), and this gate has only the count. (`cfmesh_conjugate/foam_exec.py:78`
#:     and `:84-86` carry the determinant MEASUREMENT, not that sentence - this block cited them
#:     for it.)
#:   - `concavity`: a DELIVERED conjugate mesh carried 3,676,061 concave cells by checkMesh's own
#:     extended check (same file), so a non-zero count here is not known to be fatal.
#:
#: They block anyway because nothing on THIS route has measured snappy's own counts for them
#: against anything, and the two errors are not symmetric: being wrong in this direction costs one
#: rebuild of a mesh that exists, and being wrong in the other ships a mesh that cannot be solved.
#: A run refused on one of these three alone is the measurement that would move it, and the
#: refusal names the check and the count so that run can be found.
#:
#: How each key is spelled in a sentence a customer or a reviewer reads. No threshold is restated
#: here: the one that varies with the mesh is the pyramid-volume floor (`< 1.06e-17` on job
#: 743e489f, `< 1e-15` on bf2) and the rest are the case's own `meshQualityControls`, echoed at the
#: top of every snappy log.
SNAP_CHECK_LABELS: dict[str, str] = {
    "non_orthogonality": "non-orthogonality over the relaxed bar",
    "face_pyramid_volume": "face pyramid volume under the floor (the inverted-cell test)",
    "tet_quality": "face-decomposition tet quality",
    "concavity": "concavity over the bar",
    "skewness": "skewness over the bar",
    "interpolation_weights": "interpolation weights under the bar",
    "volume_ratio": "volume ratio of neighbour cells under the bar",
    "face_twist": "face twist under the bar",
    "determinant": "cell determinant under the floor",
}

#: WHO JUDGES A DEFERRED CHECK ON THIS ROUTE, and `None` where the honest answer is nobody. The
#: table above carries the evidence for each entry; this is the half of it the gate says out loud,
#: because the alternative - one sentence reading "every one of them is in a check this gate defers
#: to another judge" - was FALSE for 100% of job 743e489f's 4,381,369 faces. A key absent from this
#: map is not deferred at all (`_snap_blockers` blocks it), so the gate cannot defer to a judge
#: this map does not name.
SNAP_DEFERRED_JUDGES: dict[str, str | None] = {
    "non_orthogonality": "this mesh's own checkMesh, read by gate_check_mesh",
    "skewness": "this mesh's own checkMesh, read by gate_check_mesh",
    "interpolation_weights": None,
    "volume_ratio": None,
}

#: WHY THE TWO UNJUDGED ONES ARE UNJUDGED, in one sentence a customer reads, every clause of it
#: checked against the tree rather than assumed. See the block above SNAP_DEFERRED_CHECKS.
SNAP_UNJUDGED_WHY = (
    "NO gate on this route judges these: openfoam_criteria declares both advisory "
    "(MIN_FACE_WEIGHT 0.02 and MIN_VOL_RATIO 0.01, gating=False), bodyfit/criteria.py publishes "
    "neither row, and this route's checkMesh runs without -allGeometry so it never prints either "
    "class at all"
)


def _snap_blockers(rows: dict[str, int], unnamed: dict[str, int]) -> list[tuple[str, int]]:
    """The (label, count) pairs this gate refuses a mesh on, largest first.

    DEFERRAL IS SUBTRACTED FROM, NOT CHECKED BEFORE: `SNAP_FATAL_CHECKS` is removed from the
    deferred set here, so a later edit that adds `face_pyramid_volume` to `SNAP_DEFERRED_CHECKS`
    still refuses an inverted cell. An `unnamed` row is never deferred - a check this reader
    cannot name is a check nobody has decided about.
    """
    deferred = set(SNAP_DEFERRED_CHECKS) - set(SNAP_FATAL_CHECKS)
    named = [(SNAP_CHECK_LABELS.get(k, k), n) for k, n in rows.items()
             if n > 0 and k not in deferred]
    return sorted(named + [(k, n) for k, n in unnamed.items() if n > 0], key=lambda r: -r[1])


def _baffle_counts(v: dict) -> tuple[int | None, int | None]:
    """(baffles created, baffles asked for), each None when the verdict does not carry it."""
    def num(key):
        x = v.get(key)
        return int(x) if isinstance(x, int) and not isinstance(x, bool) else None
    return num("baffles"), num("baffles_expected")


def _motion_pass_corroboration(v: dict) -> str:
    """The snap's own motion-pass count, when it is a SECOND signature of the same no-op.

    THE PASS COUNT IS AN INDEPENDENT WITNESS, and this is the one place it decides anything. snappy
    prints one `Moving mesh using displacement scaling` per mesh-wide motion pass, and measured on
    the identical pair a baffled snap takes 288 of them where an unbaffled one takes 18
    (`plan.BAFFLED_SNAP_MOTION_PASSES`, invariant over two baffle counts and three rank counts). So
    a run that claims to be baffled and took the CONTROL arm's pass count did control-arm work -
    the baffle count and the pass count agree that nothing was attracted, and they agree from two
    different lines of the log. Silent when the pass count is not the control one or was not read,
    because then it corroborates nothing and the refusal stands on the zones alone.
    """
    from meshpipeline.engines.bodyfit.plan import BAFFLED_SNAP_MOTION_PASSES

    n = v.get("motion_passes")
    if not isinstance(n, int) or isinstance(n, bool):
        return ""
    control = BAFFLED_SNAP_MOTION_PASSES.get(0)
    baffled = max(BAFFLED_SNAP_MOTION_PASSES.values())
    if n != control:
        return ""
    return (f". Its {n} motion passes say the same thing from a second line: a baffled snap takes "
            f"{baffled} on this pair and an unbaffled one takes {control}")


def _baffle_shortfall(v: dict) -> str:
    """Why the baffle count is a refusal, or "" when it is not one to judge.

    THE NUMBER HAD NOTHING TO COMPARE IT AGAINST, which is this project's recurring defect and not
    a new one: the snap that attracted "0 of 0 points" reported success, and the coverage check had
    no caller. There are TWO comparisons here because the under-baffled two-zone mesh passes the
    obvious one - `Created 27603 baffles` against a faceZones file holding exactly 27,603, agreeing
    with itself while 11,697 faces of the fluid's own interface were never in a zone at all.

    SO THE FIRST COMPARISON IS BY NAME. `dicts.pre_snap_zone_names` enumerates one zone per
    interface between two materials, and it is the SAME function that names the zones for
    `preserveFaceZones`, so a plan cannot ask the decomposer to preserve a zone and this gate to
    forget it. A name that was asked for and is not in the mesh is an interface nothing attracted.

    THE SECOND IS BY FACE, and it catches the other half: every face of every faceZone becomes one
    baffle, measured to the face on both built arms, so a shortfall is a zone snappy could not
    convert and a surplus is a zone this reader did not see.

    AND THE THIRD IS BY EMPTINESS, which is the hole the first two left open and the one that cost
    this project a 2,103.73 s snap that changed nothing. Three zones DECLARED and all three EMPTY,
    with `Created 0 baffles`, is the delivered staircase's own shape: nothing is missing by name,
    the counts agree with each other - 0 asked for, 0 made - and `made != want` cannot fire on it.
    That is the exact defect this whole mechanism was shipped to make visible, and it passed. A
    baffled plan whose every declared zone is empty baffled NO interface at all, so there is no
    body-fitted wall anywhere in that mesh; it is refused here. `baffle_zones_asked` is what makes
    the branch reachable and safe: it is non-empty only on a plan that ASKED to be baffled, so a
    staircase plan - which declares no zone and asks for none - cannot reach it. A zone that is
    empty while a SIBLING zone is filled is not this shape and is not refused: that is the
    legitimate pair zone between two materials that do not touch, and `want` is above zero on it.

    SIX SHAPES, and only two of them are silence:
      - no `Created N baffles` line at all: silence. Every run before the pre-snap faceZone
        existed, and `native._BAFFLES` returns None for them.
      - 0 created and nothing asked for: silence. That is a plan that is not baffled, and the
        number is not this gate's business on one.
      - a zone that was asked for by name and is not in the mesh: REFUSED, naming it.
      - every zone the plan asked for present and EMPTY, with nothing baffled: REFUSED.
      - a count with no faceZone reading to check it against: REFUSED. An unfalsifiable number is
        what this whole mechanism was shipped to stop being.
      - created != the faces those zones hold: REFUSED, with both numbers and the breakdown.
    """
    made, want = _baffle_counts(v)
    if made is None or (made == 0 and want is None):
        return ""
    rows = {str(k): int(n) for k, n in dict(v.get("baffle_zone_faces") or {}).items()
            if not isinstance(n, bool)}
    missing = [str(z) for z in (v.get("baffle_zones_missing") or ())]
    asked = [str(z) for z in (v.get("baffle_zones_asked") or ())]
    if missing:
        return (f"the plan asked for a faceZone on every interface and the mesh the snap was "
                f"handed carries none called {missing} - it holds {dict(sorted(rows.items()))}. "
                f"An interface with no zone is dragged by the neighbouring snap with no surface to "
                f"attract it, which is how a three-region mesh came back at 28.98 max skewness")
    if asked and made == 0 and want == 0:
        return (f"the plan asked to baffle {len(asked)} interface(s) {sorted(asked)} and the mesh "
                f"the snap was handed carries every one of those zones EMPTY "
                f"{dict(sorted(rows.items()))}, so the snap created 0 baffles of 0 asked for and "
                f"no interface in this mesh was body-fitted at all. The counts agree with each "
                f"other and agree about nothing: this is the no-op that was delivered as a "
                f"body-fitted wall, 2,103.73 s of `Mesh snapped` that moved no point"
                + _motion_pass_corroboration(v))
    if want is None:
        return (f"the snap created {made:,} baffles and no faceZone count was read to check it "
                f"against, so an under-filled interface zone is indistinguishable from a healthy "
                f"run. Refused for want of a comparison")
    if made != want:
        side = "short of" if made < want else "more than"
        return (f"the snap created {made:,} baffles, {abs(want - made):,} {side} the {want:,} faces "
                f"the pre-snap faceZones hold {dict(sorted(rows.items()))}. Every face of every "
                f"faceZone becomes one baffle, so this interface was not baffled as asked")
    return ""


def _baffle_line(v: dict) -> str:
    """The baffle count AND the count it was asked for, on a passing verdict too.

    A number nobody can check is the shape this gate exists to refuse, so the evidence rides with
    the pass as well as with the refusal.
    """
    made, want = _baffle_counts(v)
    if made is None or want is None:
        return ""
    return f", {made:,} baffles of {want:,} asked for"


def gate_snap(v: dict) -> Verdict:
    """What snappyHexMesh ACTUALLY REPORTED about the mesh it wrote, put into the roster.

    MEASURED: `snap finished=True illegal=7431` scored ROSTER PASS and exit 0, and so did
    `finished=False illegal=None`, which is a stage that DIED rather than one that passed.
    `native.snappy_verdict` already draws that distinction in words - "A missing verdict is not a
    clean one" - and the roster threw it away. Both still fail here, and the second of them fails
    on the same line it always did.

    AND THEN IT OVERSHOT. Tightened from "ignore the count" to "any non-zero count is a refusal",
    this gate refused job 743e489f on 2026-12-14: a two-region 69,313,632-cell body-fitted plate,
    8,311.8 s of chain, `rc 0`, `mesh_ok True`, `Mesh OK.` from checkMesh on BOTH regions - and
    `[MESH] FAIL  snap`, then attempt 2 of 5 on an identical mesh. 99.81% of that count is one
    check, the neighbour volume ratio, which the same mesh's checkMesh passes and which was
    already there in the mesh handed to the snap. See `SNAP_DEFERRED_CHECKS` above for the
    breakdown of both measured runs and for who judges each check.

    AND THE BAFFLE COUNT IS JUDGED BEFORE ANY OF THAT, because an interface that was never baffled
    is not a mesh whose illegal faces are worth counting. `_baffle_shortfall` above holds that rule
    and the two comparisons it takes - by zone NAME and by face - with the measurement behind each.
    It is silent on a plan that is not baffled, which is every plan this route has delivered.

    THE RULE, AND IT IS NOT "IGNORE ILLEGAL FACES":
      - no verdict, or no count: FAIL, unchanged.
      - a count with no breakdown, or a breakdown that does not SUM to the caption: FAIL. A block
        parsed wrong is worse than one not parsed, so an unattributed count gets the strict answer
        this gate had before, with the caption named as the caption rather than as a diagnosis.
      - any face in `SNAP_FATAL_CHECKS`, or in any check that is not deferred, or in a row this
        reader cannot name: FAIL, naming the check and its count.
      - every flagged face in a deferred check: PASS, naming the counts and, per check,
        `SNAP_DEFERRED_JUDGES`' answer to who judges it on this route - including when that answer
        is NOBODY, which it was for 100% of job 743e489f's faces.

    AND THE PASS SENTENCE NAMED A JUDGE THAT DOES NOT EXIST, which is the second correction here.
    It read "every one of them is in a check this gate defers to another judge", and on job
    743e489f both checks that fired - interpolation weights and volume ratio, 4,381,369 faces
    between them - are judged by nothing on this route: both bars are `gating=False`,
    `bodyfit/criteria.py` publishes neither row, and this route's checkMesh runs without
    `-allGeometry` so it never prints either class. This file's own UNMEASURED note said as much
    four paragraphs above the sentence that contradicted it. The count is still not a refusal, for
    the three measurements above; what changes is that the gate now says the count is UNJUDGED and
    by whom it is not judged, instead of borrowing a judge's authority.

    WHERE THAT PUTS THE TWO RUNS ON THE RECORD. bf2's 47,341 still FAILS - on its 113
    tet-quality faces, 28 concave and 8 more, not on the 47,192 non-orthogonal ones that are
    99.69% of its caption. The docstring's own `illegal=7431` still FAILS too: no breakdown was
    ever recorded for it, so it is refused for want of attribution. Neither verdict moves; what
    moves is the sentence, and the one shape that is now a PASS is a mesh whose every flagged face
    is in a bar `openfoam_criteria` declares advisory and checkMesh passes on the same mesh.
    """
    if not v.get("finished"):
        return Verdict("snap", False, v.get("why") or "the snap did not reach a verdict")
    illegal = v.get("illegal")
    if illegal is None:
        return Verdict("snap", False,
                       "the snap reports no illegal-face count, so it did not reach a verdict")
    cells = v.get("snapped_cells")
    tail = f", {cells:,} cells" if isinstance(cells, int) else ""
    short = _baffle_shortfall(v)
    if short:
        return Verdict("snap", False, short + tail)
    tail = _baffle_line(v) + tail
    if illegal == 0:
        return Verdict("snap", True, "finished with no illegal faces" + tail)

    rows_in, unnamed_in = v.get("faces_in_error"), v.get("faces_in_error_unnamed") or {}
    try:
        rows = {str(k): int(n) for k, n in dict(rows_in or {}).items()}
        unnamed = {str(k): int(n) for k, n in dict(unnamed_in).items()}
    except (TypeError, ValueError):
        rows, unnamed = {}, {}
    # THE READER'S OWN SUM AND NOT ONE RECOMPUTED HERE. The point of the comparison is that the
    # figures this gate is about to judge are the whole of what snappy printed, so the sum has to
    # come from the reader that parsed the block; adding these rows up again would agree with
    # itself whatever it missed. A sum that is absent or not a number is therefore the same answer
    # as a sum that disagrees - judged below, where the mismatch is reported - rather than a
    # `{None:,}` on the way out.
    total_in = v.get("faces_in_error_sum")
    total = total_in if isinstance(total_in, int) and not isinstance(total_in, bool) else None
    # THE CAPTION IS NOT A DIAGNOSIS AND AN UNREAD BLOCK IS NOT AN ABSENT ONE. Either way the
    # answer is the strict one, because what fired is unknown - and the sentence says that rather
    # than repeating the caption's three names as if they were the finding.
    if not rows and not unnamed:
        return Verdict("snap", False,
                       f"the snap's caption totals {illegal:,} face(s) in error and no per-check "
                       f"breakdown could be read, so which of its nine checks fired is unknown: "
                       f"{v.get('faces_in_error_why') or 'no breakdown on this verdict'}. The "
                       f"caption names three checks whatever fired, so it cannot stand in for "
                       f"one. Refused for want of attribution" + tail)
    if total != illegal:
        return Verdict("snap", False,
                       f"the snap's per-check breakdown sums to "
                       f"{f'{total:,}' if total is not None else 'no readable figure'} and its "
                       f"caption says {illegal:,}, so this gate did not read what snappy printed: "
                       f"{dict(sorted(rows.items()))}"
                       + (f" plus unnamed {dict(sorted(unnamed.items()))}" if unnamed else "")
                       + ". A breakdown parsed wrong is worse than one not parsed, so the count "
                         "is refused unattributed rather than judged per check" + tail)

    blocking = _snap_blockers(rows, unnamed)
    # THE KEY TRAVELS WITH THE LABEL, because the sentence below has to look each check's judge up
    # in `SNAP_DEFERRED_JUDGES` - and the honest answer for two of the four is that there is none.
    deferred_hit = [(k, SNAP_CHECK_LABELS.get(k, k), n) for k, n in sorted(rows.items())
                    if n > 0 and k in set(SNAP_DEFERRED_CHECKS) - set(SNAP_FATAL_CHECKS)]
    said = ", ".join(f"{lab} {n:,}" for lab, n in blocking)
    aside = (f", and the {sum(n for *_x, n in deferred_hit):,} face(s) in deferred checks ("
             + ", ".join(f"{lab} {n:,}" for _k, lab, n in deferred_hit)
             + ") are not what this refuses") if deferred_hit else ""
    # THE HANDOVER COUNT, said only when it is equal, because that is the measurement: the same
    # faces were already in the mesh snappy was given, so "the snap finished with N" was not just
    # unattributed, it credited the wrong stage.
    before = v.get("illegal_before_snap")
    handover = (f". The same {illegal:,} was reported for the mesh handed TO the snap, so the snap "
                f"neither created nor removed any of them" if before == illegal else "")
    if blocking:
        return Verdict("snap", False,
                       f"the snap flagged {sum(n for _l, n in blocking):,} face(s) in check(s) "
                       f"this gate does not defer: {said}{aside}. Its caption's total of "
                       f"{illegal:,} names three checks whatever fired, so these counts are the "
                       f"finding and the caption is not{handover}" + tail)
    # WHO JUDGES WHAT, CHECK BY CHECK, and `None` said as nobody. Grouped by judge so a run whose
    # faces are split between a judged check and an unjudged one reads as two statements and not as
    # one averaged claim.
    judged: dict[str, list[str]] = {}
    unjudged: list[str] = []
    for k, lab, n in deferred_hit:
        who = SNAP_DEFERRED_JUDGES.get(k)
        if who:
            judged.setdefault(who, []).append(f"{lab} {n:,}")
        else:
            unjudged.append(f"{lab} {n:,}")
    parts = [", ".join(hits) + f" - judged by {who}" for who, hits in judged.items()]
    if unjudged:
        parts.append(", ".join(unjudged) + f" - {SNAP_UNJUDGED_WHY}")
    return Verdict("snap", True,
                   f"finished with {illegal:,} face(s) in error, none of them in a check this "
                   f"gate blocks on: " + "; ".join(parts)
                   + f". The inverted-cell test (face pyramid volume) is "
                     f"{rows.get('face_pyramid_volume', 0):,}, and the breakdown sums to the "
                     f"caption exactly{handover}" + tail)


def gate_block_mesh(text: str | None) -> Verdict:
    """blockMesh either built the background or it did not.

    MEASURED: `blockMesh FATAL: the blocks do not fill the domain` scored ROSTER PASS and exit 0.
    A missing log is N/A rather than a FAIL, because a case can legitimately be measured after
    being built by another path; a log that says FATAL is not open to interpretation.
    """
    if text is None:
        return Verdict("blockMesh", None, "no log.blockMesh, so this stage is not being judged")
    if "FOAM FATAL" in text or "FATAL" in text:
        after = ""
        for i, ln in enumerate(text.splitlines()):
            if "FATAL" in ln:
                after = " ".join(x.strip() for x in text.splitlines()[i + 1:i + 3] if x.strip())
                break
        return Verdict("blockMesh", False, f"FATAL: {after[:200]}")
    return Verdict("blockMesh", True, "no FATAL in the log")


def gate_split(v: dict, expected: int) -> Verdict:
    """splitMeshRegions has to have produced the regions the deliverable needs.

    MEASURED: a split log with no `Number of regions:` line at all scored ROSTER PASS and exit 0,
    and so did one reporting a single region - which `native.split_verdict` describes as the split
    having "found one region and did nothing, so the zones were not formed".
    """
    n = v.get("regions")
    if n is None:
        return Verdict("split", False, v.get("why") or "the split log carries no region count")
    if n < expected:
        return Verdict("split", False,
                       f"the split produced {n} region(s) and the deliverable needs {expected}"
                       + (f": {v['why']}" if v.get("why") else ""))
    return Verdict("split", True, f"{n} region(s), which is the {expected} needed or more")


def gate_layers(zone: str, added: bool, why: str, *, requested: bool) -> Verdict:
    """A layer pass that was asked for and added nothing is a failure, not a note.

    MEASURED: `layers fluid: NONE. the log has no 'Layer mesh : cells:' line` scored ROSTER PASS
    and exit 0. `native.layers_only_verdict` is explicit that a missing line is not a pass.
    """
    name = f"layers {zone}"
    if not requested:
        return Verdict(name, None, "no layer pass was asked for on this run")
    if not added:
        return Verdict(name, False, why or "the layer pass added nothing")
    return Verdict(name, True, why or "layers added")


#: Stages whose non-zero exit is ALREADY judged from their log, with more information than an exit
#: code carries. Judging the code as well would report the same defect twice and the second report
#: would be the worse of the two.
#:
#: `checkMesh` exits non-zero exactly when it prints `Failed N mesh checks`, and `gate_check_mesh`
#: reads that log and names WHICH checks failed. That is the whole set, and the reason the set is
#: that small is counted, not guessed. The plate chain runs 20 stages and this is every one of
#: them against whether anything in this tree reads its result:
#:
#:     blockMesh              log.blockMesh              READ, for FATAL
#:     topoSet.1 .. 6         log.topoSet.<n>            nothing reads it
#:     refineMesh.1 .. 6      log.refineMesh.<n>.<set>   nothing reads it
#:     surfaceFeatureExtract  log.surfaceFeatureExtract  nothing reads it
#:     snappyHexMesh          log.snappyHexMesh          READ, by snappy_verdict
#:     zones                  log.topoSet.zones          log unread, but constant/polyMesh/
#:                                                       cellZones is read, so it has an instrument
#:     splitMeshRegions       log.split                  READ, by split_verdict
#:     checkMesh.<region> x3  log.checkMesh.<region>     READ, by gate_check_mesh
#:
#: So 13 of the 20 have no instrument of any kind, and for those thirteen the exit code is the only
#: evidence that exists. A refineMesh pass that failed left no trace anything looked at.
#:
#: The `log.topoSet` and `log.surfaceFeatureExtract` readers a grep turns up live in
#: `engines/snappy_multiregion/native.py`, which is a different engine, and in devtools that build
#: their own chains. None of them reads this one's logs.
EXIT_REPORTED_NOT_GATED = ("checkMesh",)

#: Stage NAMES whose result is read somewhere, so a failure of theirs would be caught by something
#: other than the exit code. Keyed on the name and not on argv[0], because it has to separate the
#: `zones` stage from the six `topoSet.<n>` stages and both run the same `topoSet` binary: the
#: zones stage writes `constant/polyMesh/cellZones`, which the driver reads, and the other six
#: write a cellSet nothing looks at.
EXIT_INSTRUMENTED_STAGES = ("blockMesh", "snappyHexMesh", "zones", "splitMeshRegions")


def gate_stage_exits(exits, *, reported: tuple[str, ...] = EXIT_REPORTED_NOT_GATED) -> Verdict:
    """FAIL when any mesh-BUILDING stage exited non-zero.

    `exits` is a sequence of (stage name, argv[0], returncode). An EMPTY sequence is N/A, which is
    what `--measure-only` hands it: nothing was run, so there is nothing to judge, and that is not
    a pass. `None` is the same answer for the same reason.

    A MALFORMED ENTRY IS A FAIL AND NOT A RAISE, for the reason `_unreadable` exists: this module's
    comparisons all read False for a value they cannot handle, so the quiet outcome of a bad input
    is a gate that clears every bar it is tested against. A gate that cannot read its input says
    so.
    """
    if not exits:
        return Verdict("stage exits", None,
                       "no stage was run, so there is no exit code to judge")
    rows = []
    for e in exits:
        try:
            name, argv0, rc = e
            rows.append((str(name), str(argv0), int(rc)))
        except (TypeError, ValueError):
            return Verdict("stage exits", False,
                           f"refused: {e!r} is not a (stage name, argv[0], returncode) triple, so "
                           f"this gate cannot tell which stages exited how")
    gated = [r for r in rows if r[1] not in reported]
    told = [r for r in rows if r[1] in reported]
    bad = [r for r in gated if r[2] != 0]
    # The ones whose exit code is the ONLY evidence. Counting `bad` here instead would claim that
    # of `blockMesh`, whose log IS read for FATAL.
    blind = [r for r in bad if r[0] not in EXIT_INSTRUMENTED_STAGES]
    # The reported arm is named in the `why` either way, so a reader can see what this gate chose
    # not to judge rather than having to know.
    aside = ""
    if told:
        nz = [f"{n} exit {rc}" for n, _a, rc in told if rc != 0]
        aside = (f". {len(told)} {'/'.join(sorted({a for _n, a, _r in told}))} stage(s) are "
                 f"reported and not gated here"
                 + (f", and {len(nz)} of them exited non-zero ({', '.join(nz)}), which is the "
                    f"`Failed N mesh checks` that gate_check_mesh reads and names"
                    if nz else ", all of which exited 0"))
    if bad:
        return Verdict("stage exits", False,
                       f"{len(bad)} of {len(gated)} mesh-building stage(s) exited non-zero: "
                       + ", ".join(f"{n} exit {rc}" for n, _a, rc in bad)
                       + (f". {len(blind)} of the failing stage(s) "
                          f"({', '.join(n for n, _a, _r in blind)}) have no instrument in this "
                          f"tree other than this exit code, so for those a non-zero code is the "
                          f"whole of the evidence" if blind else
                          ". Each of these stages also has a log something reads, so look there "
                          "for what went wrong") + aside)
    return Verdict("stage exits", True,
                   f"all {len(gated)} mesh-building stage(s) exited 0" + aside)


def judge(*verdicts: Verdict) -> tuple[bool, list[str]]:
    """The whole roster. An N/A does not fail, and IT DOES NOT PASS EITHER.

    Measured: this returned True for a roster of nothing but N/A, and for an EMPTY roster, and the
    CLI printed `ROSTER PASS` and exited 0 either way. A mesh so wrong that every gate declined to
    judge it scored exactly what a good mesh scores. So the roster passes only when at least one
    gate actually reached a PASS and none reached a FAIL, and the reason is in the lines.
    """
    lines = [v.line() for v in verdicts]
    if not verdicts:
        return False, ["FAIL  roster: no gate was run at all, which is not a pass"]
    passed = [v for v in verdicts if v.passed is True]
    failed = [v for v in verdicts if v.passed is False]
    if failed:
        return False, lines
    if not passed:
        return False, lines + [
            f"FAIL  roster: all {len(verdicts)} gate(s) answered N/A, so nothing was judged. "
            f"An unjudged mesh is not a cleared one"]
    return True, lines
