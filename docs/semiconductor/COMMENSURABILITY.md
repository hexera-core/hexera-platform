# The width story on this route, measured on four windows, and what each half of it is caused by

2026-11-30. Reproduce with
`.venv/bin/python3 -I devtools/semiconductor/bodyfit_engine_three.py <case> --wide=<k>`, then
`per_axis2.py <case>` for the per-axis breakdown.

I have now given this route two different explanations for its channel-width spread and both were
half right. Here is the measurement that separates them, on four windows of the same part with the
same recipe, from 32 to 64 channel pitches.

## The four windows

| | k=4 | k=4.923 | k=5 | k=8 |
|---|---|---|---|---|
| Pitches in x and z | 32 | 39 | 40 | 64 |
| Cells | 211,328 | 316,992 | 325,120 | **845,312** |
| x cell asked | 7.7408 um | 7.7408 | 7.7408 | 7.7408 |
| x cell **delivered** | 7.740750 | 7.740769 | **7.861699** | 7.740750 |
| x cell error | **-0.0002%** | **-0.0000%** | **+1.5622%** | **-0.0002%** |
| z cell delivered | 100.629750 | **101.622403** | 100.629750 | 100.629750 |
| z cell error | **-0.0002%** | **+0.9862%** | -0.0002% | -0.0002% |
| Median channel width | **100.6298 um** | **100.6300** | **102.2021** | **100.6298** |
| Median bias | **-0.000%** | **-0.000%** | **+1.562%** | **-0.000%** |
| Width populations | **1** | **1** | 2 | **2** |
| Width CV | **0.00%** | **0.00%** | 3.19% | **2.16%** |
| Cells across | 13.0000 | 13.0000 | 13.0000 | 13.0000 |
| x-normal wall, mean | **0.7497 um** | 1.0614 | **2.0237** | - |
| z-normal wall, mean | **0.6299 um** | **13.4530** | 0.6299 | - |
| y-normal wall, mean | 0.0001 | 0.0001 | 0.0001 | - |
| Wall, area-weighted | **0.7184 um** | 1.3331 | 1.9164 | 1.8017 |
| Wall, max | 2.7436 | 16.3589 | 3.8395 | 3.8701 |
| Area beyond 5 um | **0.000%** | 2.370% | 0.000% | 0.000% |
| `checkMesh`, all three regions | Mesh OK | Mesh OK | Mesh OK | **Mesh OK** |
| Both interfaces conformal | yes, 0.000e+00 | yes | yes | **yes, 0.000e+00** |

## What each half is caused by

**THE MEDIAN BIAS IS THE DELIVERED CELL.** `blockMesh` divides the domain by an integer count, so
the cell it builds is `extent / round(extent / background) / 2 ** halvings`. Make the extent a whole
multiple of the background and the cell is exact and the median channel width lands on the channel
to five decimal places: k=4, k=4.923 and k=8 all read -0.000%. Miss it by 1.56% and the median
misses by 1.56%: k=5 reads 102.2021 um where the channel is 100.63. `plan.commensurate_domain`
returns the padded domain that makes every axis exact.

**EACH AXIS'S WALLS ARE SPOILED BY THAT AXIS'S OWN ERROR AND NOTHING ELSE.** This is the cleanest
result of the four runs. In k=4.923 the x cell is exact and the z cell is 0.99% out: the x-normal
wall sits at 1.06 um and the z-normal wall at **13.45 um**. In k=5 the z cell is exact and the x cell
is 1.56% out: the z-normal wall sits at 0.63 um and the x-normal at **2.02 um**. In k=4 both are
exact and both walls come back to the snap's own residual, 0.75 and 0.63 um.

The z error costs thirteen times more than the x error for a smaller percentage, because the z cell
is thirteen times bigger - 0.99% of 101.6 um is 1.0 um of drift per pitch, where 1.56% of 7.74 um is
0.12 um.

**THE SPREAD IS THE PART, AND NO DOMAIN FIXES IT.** k=8 is commensurate on both axes to -0.0002%
and still comes out at **two populations and CV 2.16%**. k=4, the same cell, the same recipe, half
the length, comes out at one population and CV 0.00%. The difference is only how many pitches the
window spans, which means the cause is the part's own pitch variation - measured at 99.53 to
101.52 um, about +-1% - accumulating against a fixed grid until it exceeds half a cell, at which
point the channel takes 12 cells instead of 13. Half a fine cell is 3.87 um, and the wall maximum in
every slipping run is 3.84 to 3.87 um, which is that number.

So the two explanations this route has been given are both right about different halves:

| | sets | fixed by |
|---|---|---|
| the delivered cell against the nominal pitch | the **bias** | `commensurate_domain`, exactly |
| the part's own pitch variation | the **spread** and the wall maximum | nothing on this route |

## What that means for the plate, and what is not yet known

The fin field is 57.71 x 50.01 mm, which is **573 pitches** - nine times k=8. So the plate will slip,
and the honest prediction is two populations at 12 and 13 cells, a wall maximum near half a fine
cell, and a median exactly on the channel **if** the domain is padded. The padding is small and
outside the part: x grows 351.9 um to 359 divisions and z grows 32.5 um to 251, which is 0.2% and
0.03% of each dimension.

## The plate is 67.9M cells, and "53M or 68M" was never a range

I flagged this as an open number and said I would not quote one until it was computed the way the
chain meshes. It is computed now, and the answer closes the question rather than splitting it.

| | divisions | cells | peak at 1,610 B/cell |
|---|---|---|---|
| uniform background, as declared | 358 x **98** x 251 | 52,950,580 | 85.3 GB |
| uniform background, padded | 359 x 98 x 251 | 67,690,010 | 109.0 GB |
| **the block stack, as declared** | 358 x **100** x 251 | **67,845,128** | **109.2 GB** |
| **the block stack, padded** | 359 x **101** x 251 | **67,960,337** | **109.4 GB** |

Priced as a stack the two domains land **0.17% apart**, so the padding is free and the plate is one
number. The 14.9 million the uniform arithmetic was missing comes from two places:

- **the depth division count is 100, not 98.** Each band takes a whole number of rows and the
  rows round UP, because the background cell is the coarsest the metal may be. `ceil` on four bands
  adds two rows that `round(extent / background)` does not have.
- **the fine box spans four rows of the fin band, not three.** `_centres_in` asks how many
  background cell CENTRES fall inside the fine box, which is the right question for a uniform
  background and the wrong one for a stack: the fine box's own faces ARE depth planes, so its rows
  are counted and never guessed. Three rows of the delivered 426.898 um background cover 1,280.7 um
  of a 1,500 um band and **under-cover it by 219.3 um** - which is coolant that would have got the
  metal cell.

**AND THE PRICE IS WHAT THE REFUSAL READS.** `refuse_for_memory` divides by `peak_bytes`, so the
same plate that needs a 137 GB box was passing as a fit on a 107 GB one. The refusal exists to
stop a two-hour mesh dying at eighty per cent, and it was reading a number 22% below the mesh it
was about to build.

So the planes are a FIELD of the plan now (`Plan.depth_planes`) and not a keyword on the dict. They
used to be passed to `dicts.block_mesh` and `native.stages` while the plan knew nothing about them,
which is exactly how a dict came to build one mesh while the plan beside it priced another with
nothing comparing the two. `block_mesh` refuses a planes argument that disagrees with the plan it
was handed, and `Plan.describe` prints one cell count and the band table under it.

Measured by `devtools/semiconductor/bodyfit_price.py`, which prices the plate off this module now
rather than off a second copy of the arithmetic, and asserted in
`tests/unit/engines/test_a_bodyfit_plan_prices_the_mesh_the_chain_will_build.py`, 15 tests, 14 of
which fail on the commit before - and one of those is written in the OLD API so that it fails
because the behaviour was wrong and not because a keyword is new.

## The honest comparison with what Corintis already has

| | this route, commensurate, at scale | delivered cfMesh |
|---|---|---|
| Cells across a channel | **13.0000** | 3.9988 |
| Median width bias | **0.000%** | unbiased |
| Width CV | **2.16%** | 6.73% |
| Populations | 2 (12 and 13 cells) | 3 |
| Wall position, area-weighted | 1.80 um | **0.323 um** |
| Wall position, max | 3.87 um = half a fine cell | - |

The route is worth **3.3x the resolution** and about **3x the width CV**, and it costs about **5.6x
on wall position**. That last number is not a defect to be fixed: the snap can only move a point
about half a cell off a fixed grid, so half the fine cell is this route's floor on wall position,
where cfMesh's cells conform to the surface and have no such floor. Corintis asked for resolution
and body-fitted walls; this buys the resolution and gives up 1.5 um of wall.

---

## 2026-12-02: the plate ran INCOMMENSURATE in z, and this is the measured cost

Everything above was measured on probe windows. The plate is the first case where this route ran at
scale with an axis off the part's own pitch, so the cost of that is now measured and not a
prediction. The fix below is the other way round, and it says so.

The mesh is `bodyfit-plate2`, 59,058,510 cells, Table D of `MESH_REGISTER.md`. Its wall-position
gate FAILS:

| | measured | bar |
|---|---|---|
| wall position, area-weighted | **2.6813 um** | **1.0 um**, the absolute `POSITION_BAR_M` the gate carried when this was measured |
| worst single face | **49.698342 um** | - |
| this route's own target, :122-129 | - | 1.80 um area-weighted, 3.87 um max |

So it misses that bar by 2.68x and its OWN recorded target by 1.49x, and the worst face is 12.8x the
3.87 um that target calls half a fine cell. The absolute bar is being replaced as this is written,
which changes which axis is at fault but not the beat; that is a section of its own below.

**The cause is not resolution. The mesh's z lattice and the part's z features have different
pitches.**

This also supersedes the last paragraph of `MESH_REGISTER.md` section 7, which says no plate run has
a measured wall position. That was true until this measurement.

### The two pitches and the beat

| | |
|---|---|
| the CAD's z-normal coolant walls in the fin band | an exact **100.000 um** grid, phase 9.5987 um, spread **4.065 nm** |
| the mesh's z pitch | 50.000000 mm (exactly) over **497** divisions = **100.603622 um** |
| the beat | **+0.603622 um per 100 um**, which walks half a cell in **8.3333 mm** of z |
| predicted worst face | **49.6992 um** |
| **measured worst face** | **49.698342 um** |

Agreement to **0.9 nanometres**, and that is the whole finding.

The mesh's divisions are read off `/mnt/work/run/system/blockMeshDict` on
`bodyfit-plate2-12011917`: z runs 0.0169096 to 0.0669096 m and all three blocks are `(466 N 497)`.
Re-deriving the prediction from those 497 divisions and the measured 9.598745 um CAD phase gives
**49.699444 um**, for the CAD plane 249 steps above the domain's low face, which is 1.10 nm from the
measured face. The 0.2 nm between that and the 49.6992 above is the precision of the phase figure
and not a disagreement.

### The error distribution is QUANTISED, and that is what rules out a staircase

At 1 nm resolution the z-normal population's wall distances take **eight values and nothing else**,
with EXACTLY ZERO area in all 23 other 2 um bins. A staircase fills its bins. A lattice mismatch
does not.

Each value is one CAD plane's offset to its nearest mesh plane. The step index and the computed
offset are arithmetic on the two pitches above, not a second measurement:

| measured, um | CAD step m above the domain's low face | from the beat, um | gap |
|---|---|---|---|
| 1.2080 | 2 | 1.2085 | +0.50 nm |
| 1.8100 | 497 | 1.8096 | -0.39 nm |
| 1.8120 | 3 | 1.8121 | +0.12 nm |
| 24.5460 | 126 | 24.5460 | +0.03 nm |
| 24.5480 | 374 | 24.5485 | +0.54 nm |
| 25.7530 | 124 | 25.7533 | +0.27 nm |
| 25.7560 | 376 | 25.7558 | -0.22 nm |
| 49.6980 | 251 | 49.6969 | -1.07 nm |

Every one lands inside 1.1 nm of a specific plane. **The per-value area and face shares did not
reach this lane**, so this is a table of the values and not a histogram; whoever re-measures should
carry the shares with them.

Eight values over a 500-step domain also means only a handful of the 501 CAD planes carry z-normal
wall faces. The beat's own ceiling is half a z cell, **50.301811 um**, which the plane at m=250
reaches (50.300556 um by the same arithmetic), and **no measured face sits there**. So 49.698342 um
is the worst of the planes that have faces, not the worst the beat can produce.

### Two populations of z face, and this fixes one of them

| share of the z faces | what it is | the lever |
|---|---|---|
| **46.348%** | genuinely z-normal CAD walls on the wrong lattice plane | **the integer below** |
| **51.430%** | a real staircase: walls running **22.5 to 25.0 degrees** off z, because the channels are diagonal in the x-z plane | refining z, and nothing else |

The two do not sum to 100% and the remaining 2.222% was not carried into this lane.

The staircase population's error is uniform from 0 to half a z cell projected on the wall normal,
mean **0.1020 x cell_z**, max **48.7679 um**. **Predicted: about 1,075 faces stay above 40 um after
the beat is fixed.**

### The domain was ALREADY phase-correct, so the fix is one integer

| | |
|---|---|
| domain z lo | 0.0169096 m, which mod 100.000 um is **9.600000 um**, **1.255 nm** from the CAD's measured 9.598745 um |
| domain z hi | 66.9096 mm, **4 nm** from a CAD plane at 66.909596 mm |
| span | 50.000000 mm = **exactly 500** of the CAD's 100.000 um steps |

That is not luck. The `--plate` branch of `devtools/semiconductor/bodyfit_engine_three.py` MEASURES
the window off the coolant surface in the fin band
(`M.surface_bounds(FLUID, band=(BAND_LO, BAND_HI), axis=1)`) instead of taking a typed string, so
the domain's z faces ARE the fin field's own outermost z planes.

**So only the DIVISION COUNT is wrong: 497 where it wants 500.** Priced off the dict's own block
divisions, which reproduce the delivered mesh to the digit:

| z divisions | z halvings | background z | cells | |
|---|---|---|---|---|
| 497 | 0 | 100.603622 um | **59,058,510** | delivered |
| **500** | **0** | **100.000 um** | **59,415,000** | **PREDICTED: +356,490 cells, +0.6036%** |
| 250 | 1 | 200.000 um | 55,803,500 | the halving cliff, below |

59,058,510 is 497 x 118,830 exactly, and z is a global grid direction here because every
`refineMesh` pass is single-axis in x or y. So 500 is the same mesh with three more layers of it and
nothing else moves.

### THE TRAP: asking for 100.000 um costs a full halving

The root cause is one line of `src/meshpipeline/engines/bodyfit/plan.py`:

    target[along_axis] = across_passage_m * ALONG_CELLS_PER_WIDTH     # = 1.0, line 76

The along-channel cell is set to the channel WIDTH, 100.6300 um, with nothing tying it to the part's
own feature pitch. On this plate the along axis is z (`across_axis=0`, `depth_axis=1`).

**Simply asking for a 100.000 um along target does NOT work.** The halvings rule at `plan.py:675` is

    halvings = max(0, math.ceil(math.log2(metal_cell_m / target[i])))

and the driver passes `metal_cell_m=CHANNEL`, 100.63 um (`bodyfit_engine_three.py:458`). A target
0.63% FINER than `metal_cell_m` therefore buys a full halving, because `ceil(log2(1.0063))` is 1 and
not 0. What follows:

- background z 100.603622 um goes to **200.000 um**, so the solid's z resolution outside the fin
  band is **halved**;
- 497 divisions go to **250**;
- a **fifth** `refineMesh` pass appears, which puts a 2:1 z face mismatch on the fine box's y
  boundary at `BAND_LO` = 21.610178 mm, where today there is none;
- **55,803,500 cells** against today's 59,058,510, reproduced here to the digit off the dict's own
  divisions. The 5.5% saving is bought by that coarsening, so it is not a saving.

**What is wanted is 500 divisions at ZERO halvings**, which keeps `background_z` at 100.000 um and
leaves the fine box the resolution it has. Anybody repeating this hits the cliff first.

### x is NOT the same problem, and this was measured

Nobody should go looking for an x commensurability fix, because x is not on a grid at all:

| | |
|---|---|
| x-normal CAD planes | **2,114**, over **68.8%** of the culled area |
| their phase against the mesh x lattice | **UNIFORM** from -0.4996 to +0.4999 of a cell |
| mean absolute offset | **2.0011 um** |
| gaps between them | **0.1031 to 649.2948 um** |

(The 68.8% is the share of culled area those 2,114 planes account for. The share of area carried by
x-normal FACES is 0.896718, a different quantity.)

x alone carries 0.896718 x 1.9141 = **1.7164 um** of the 2.6813 um area-weighted mean, which is 64%
of it and **1.72x the 1.0 um bar on its own**. That is dx/4 (7.7390 / 4 = 1.9348 um), the
construction floor of a grid-quantised wall against a surface that is not on the grid: the best
possible uniform 7.7390 um x lattice over this CAD still leaves **1.8530 um**.

**So the 1.0 um bar cannot be met together with the customer's 12 to 15 cells across on this route,
by construction.** The bar this route can be held to is its own recorded one at :122-129, 1.80 um
area-weighted and 3.87 um max, which is half a fine x cell.

### The bar itself was being replaced while this was measured

Another lane retired the absolute bar on the same measurement. In the working tree
`src/meshpipeline/engines/bodyfit/gates.py` no longer defines `POSITION_BAR_M`: the mean is gated as
a fraction of the cell the wall was quantised onto, PER AXIS, at `POSITION_MEAN_CELL_FRAC = 0.25`,
with `POSITION_MAX_CELL_FRAC = 0.5` as a reporting scale that is not gated. **That is uncommitted at
the time of writing, so read it as the tree and not as the product.**

It changes which of the numbers above is a failure:

| | measured | as a fraction of its own cell |
|---|---|---|
| x-normal mean | 1.9141 um on a 7.7390 um cell | **0.2474**, under 0.25 |
| worst z-normal face | 49.698342 um on a 100.603622 um cell | **0.4940**, so 98.8% of all a snap can do |

So under the new bar the x axis passes at its construction floor, which is the whole point of the
replacement. **Whether the z-normal population passes the new per-axis mean was NOT computed in this
lane**, because the z-normal area share was not carried into it; the 2.6813 um total and the
1.7164 um x contribution are not enough to recover it without the y share. That is one subtraction
away for whoever has the report.

Either way the beat is a defect: a 100.603622 um cell against a 100.000 um feature pitch is the one
thing in this list that an integer removes.

### What this does NOT fix, so nobody overclaims it

- the **51.430%** diagonal staircase: refining z is the only lever on it, and about **1,075 faces
  are predicted to stay above 40 um**;
- the **x floor**, 1.7164 um of the 2.6813 um mean, which no integer touches;
- the **area-weighted total**, 2.6813 um, which stays over the 1.0 um absolute bar on the x
  contribution alone.

**THE FIX IS UNRUN.** Nothing here says the plate has been re-meshed or that the gate now passes.
The 497, the 2.6813 um and the 49.698342 um are measured on the mesh as it sits. The 500, the
59,415,000 cells and the 1,075 faces are predicted.

### Which z-normal plane count is which

Three passes counted the z-normal planes and got three answers, and each is right about a different
question:

| count | the question it answers |
|---|---|
| **12** | distinct z-normal wall planes in the FIN BAND, at one lane's clustering tolerance |
| **22** | the same band at another lane's tolerance |
| **89 to 99** | z-normal planes over the WHOLE part, by the verifiers; the range is the tolerance |

The beat arithmetic above is a statement about the fin band, so read it against 12 to 22. Eight
distinct offsets is the right order for a dozen or two planes rather than for ninety, though that is
an inference from the count and not a separate measurement.

### The mesh these numbers are measured on

root 59,058,510 cells; fluid 12,865,748; chip 3,180,800; solid 43,011,962. Every region `Mesh OK`,
0 illegal faces. Both conformal gates PASS perfectly: **4,434,103 and 206,752 faces** each side,
areas equal to 0.000e+00 relative, worst face-centre distance **1.5516e-17 m**. Cells across
**13.0000** at a measured 7.7390 um x cell. Delivered cell: x **7.7390**, y **107.1357**, z
**100.6036** um.

One number I could not reconcile: the dict's fin band runs 0.021610178 to 0.02311 m over 14 rows,
which is **107.1301 um**, 5.6 nm finer than the 107.1357 um reported as the delivered y cell. It
changes nothing here, because y-normal faces carry 0.0001 um of wall error in every window in this
file, but the two figures are not the same number.
