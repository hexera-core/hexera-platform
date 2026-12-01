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
