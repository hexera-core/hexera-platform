# snappy cannot refine a mesh refineMesh has touched, and that decides the recipe

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.

> **CORRECTED 30 Nov, later the same day.** The plate figure this file set 557M against was
> **53.0M**, the uniform-background arithmetic. Priced the way the chain meshes it, as a block
> stack, the plate is **67,845,128 cells**: 358 x 100 x 251, 109.2 GB peak at 1,610 B/cell. That is
> measured in [COMMENSURABILITY.md](COMMENSURABILITY.md), section "The plate is 67.9M cells", and it
> closes open item 1 below.

2026-11-30. Found by building the three-region deliverable, which had never been attempted.

## The block

```
--> FOAM FATAL ERROR: (openfoam-2412 patch=260127)
cell 355 of level 0 uses more than 8 points of equal or lower level
Points so far:8(498 499 505 506 596 597 603 604)
    From Foam::labelListList Foam::hexRef8::setRefinement(...)
#5  Foam::snappyRefineDriver::danglingCellRefine(...)
```

`hexRef8` requires every cell to be a hex with exactly eight corner points at its own level.
`refineMesh` leaves **polyhedral transition cells** at the boundary of every refined set - measured
at 48 of 11,616 on this window, 0.4% - and those are not hexes. The moment snappy's refine driver
selects one, it aborts.

**The trigger is `danglingCellRefine`**, which ran before any surface refinement and picked
**24 of 11,616** cells:

```
Shell refinement iteration 0
Marked for refinement due to distance to explicit features : 0 cells.
Marked for refinement due to refinement shells             : 0 cells.
Selected for internal refinement : 0 cells (out of 11616)
Dangling coarse cells refinement iteration 0
Selected for refinement : 24 cells (out of 11616)      <-- then hexRef8 aborts
```

**There is no control for it.** `nDangling` and any variant appear nowhere in
`/usr/lib/openfoam/openfoam2412/etc/caseDicts/` nor in the strings of `libsnappyHexMesh.so`; the
only matches are the log line and the mangled symbol itself.

**And it is conditional, which is worse than fatal.** An earlier two-region window had the same 40
transition cells and snappy ran clean, because `danglingCellRefine` happened to select nothing
there. With two zoned surfaces it selected 24. So the chain works until it does not, and a run that
passes proves nothing about the next one.

---

## Why that threatened the whole cell count

`refineMesh` is the only source of **local** refinement on this route. Every alternative is
structured, and a structured multi-block grid has **global grid lines per axis**, so its cell count
is a tensor product:

```
cells = (sum of nx over the x blocks) x (sum of ny) x (sum of nz)
```

For this plate, with the fine cell only under the fin field and 400 um metal elsewhere:

```
sum nx = 7455 (57.71 mm at 7.7408 um) + 300 (119.8 mm at 400 um) = 7755
sum ny =   14 ( 1.500 mm at 107.13 um) + 101 ( 40.3 mm at 400 um) =  115
sum nz =  497 (50.01 mm at 100.63 um) + 128 ( 51.0 mm at 400 um) =  625

         7755 x 115 x 625 = 557,000,000 cells
```

**557M against the 67,845,128 the chain builds, 8.2x, and larger than the 328.7M already
delivered.** A structured grid cannot refine locally; that is the classic limitation and it applies
here in full.

I had this line at 53.0M. That is the uniform-background count for the same plate, 52,950,580, and
it is 14.9 million short of the block stack `dicts.block_mesh` writes: each band takes a whole
number of rows and the rows round UP, so the depth axis is 100 divisions and not 98, and the fine
box spans four rows of the fin band rather than the three a centre count gives. 67,845,128 is not
the 67,665,412 that was withdrawn earlier the same day - that one was `fine_box_divisions` rounding
where `boxToCell` counts centres. The two numbers are close by coincidence and have nothing in
common.

The other options are no better: uniform at the fine cell is **9.0e9**, and snappy's own isotropic
refinement from a coarse background is **10.0e9**.

All three alternatives above are nominal-cell-into-nominal-extent counts with no block stack under
them, and I have left all three on that basis rather than re-derive one of them and leave the other
two. Whole rows per band only ever add divisions, never remove them, so 557M is a floor and the
direction of the comparison holds either way.

So without `refineMesh` the route has no cell-count advantage at all.

---

## The way through: `castellatedMesh false`

It skips the entire refine driver, `danglingCellRefine` included, and snaps the mesh it is handed.
The cellZones then cannot come from castellation, so `topoSet` makes them from the surfaces with
`surfaceToCell` and `useSurfaceOrientation true`.

Measured on a window whose fine box is a strict subset, so 48 transition cells are present:

| | castellate **true** | castellate **false** |
|---|---|---|
| snappy | **ABORTS** in `hexRef8` | finished, **0 illegal**, 11,616 cells |
| hexahedra / polyhedra | - | 11,568 / 48 |
| Max aspect ratio | - | 12.78 |
| Max non-orthogonality | 74.99 (when it runs at all) | **30.58** |
| Average non-orthogonality | 10.35 | **2.93** |
| Max skewness | 3.75 | **1.28** |
| `checkMesh` | - | **Mesh OK** |
| Wall position, area-weighted | 0.119 um | 0.427 um |
| Wall position, p99 | 3.109 um **FAIL** | **0.958 um PASS** |
| Cells across | 13.00, CV 0.44% | 13.00, **CV 0.00%** |
| Conformal | yes | yes, areas equal to **0.000e+00** |

Both `Cells across` figures are the old gate's answer, the channel width over the 7.7408 um cell I
asked for, and so is every mention of 13 cells further down this file. Read off the mesh's own point
planes this window delivers **12.00**, which is the figure the resolution claim carries. I left both
columns on the published basis rather than convert one of the two.

Three regions from the engine's own modules, nothing hand-written:

```
stages   14: blockMesh -> topoSet/refine x4 -> surfaceFeatureExtract
             -> snappyHexMesh -> zones -> splitMeshRegions -> checkMesh
zones    fluid 5,376, chip 192, solid 6,048   (sum 11,616, every cell zoned)
split    Number of regions: 3  ->  constant/{chip,fluid,solid}
ROSTER   PASS  (position, across, and both interfaces)
```

---

## It is a trade, not a free win, and the honest reading

**`castellate false` is grid-quantised.** Every channel comes out a whole number of cells, which is
why its width CV is exactly **zero** - the mesh cannot represent a channel that is not 13 cells
wide, and the CAD's own channels vary by 0.89%. `castellate true` follows that variation (CV 0.44%)
and puts the wall at 0.119 um.

**And its 0.427 um wall is no better than the delivered mesh.** Measured with the same instrument in
the same window, the delivered cfMesh wall is **0.323 um** area-weighted. So on wall position this
recipe is slightly *worse* than what Corintis already has.

**So the route's case is RESOLUTION and nothing else**: 12.00 cells across as the probe window delivers (12.99 on the plate) against the 3.9988 that
was delivered, which is what they asked for in those words. What `castellate false` buys is that the
cell count is reachable at all, and a non-orthogonality a third of the alternative's.

Which roster a delivery is built on is for the convergence test to settle, and that is Phase 3.

---

## What is encoded where

| | |
|---|---|
| `dicts.snappy(castellate=...)` | the flag, with the abort and the tensor product in its docstring |
| `dicts.surface_to_cell_zones` | the zones when castellation did not make them |
| `Plan.depth_planes` | the planes, as a FIELD of the plan; they used to be a keyword the plan knew nothing about |
| `dicts.block_mesh` | one block per band, so every measured plane is a block boundary, and it refuses a planes argument that disagrees with the plan it was handed |
| `Plan.stack_cells` / `uniform_cells` / `stack_divisions` | the stack's count beside the uniform one, and `total_cells` returns the stack's whenever the plan carries planes |
| the zone rule - no zoned surface may contain another | NOT checked in the product, because the product cannot break it: `driver.drive` writes `zoned` as a one-element literal and the containing material is `dicts.complement_zone`'s invert. `plan.zones_are_separable` used to be cited as the check and is DELETED: no caller in `src/`, and its one caller anywhere (`devtools/semiconductor/bodyfit_engine_three.py`) built both boxes from the same x/z with non-overlapping y bands, so it could not refuse anything. Measured cost of breaking the rule (image 1:bd444ec2fa19): `zoneOuter size:12802  zoneInner size:0`, snappy exit 0 - but only with the CONTAINER LISTED FIRST; swapping the pairs gives `zoneInner size:512  zoneOuter size:12290`, so what is emptied is the entry listed second. NOT the `already marked as being in zone` flood the old docstrings claimed, which appeared zero times on either arm |
| `native.stages(castellate=False)` | the default, because the other one cannot be used with a localised fine box |
| `tests/unit/engines/test_the_bodyfit_chain_survives_a_localised_refinement.py` | 19 tests over all of it |
| `tests/unit/engines/test_a_bodyfit_plan_prices_the_mesh_the_chain_will_build.py` | 15 tests over the count and what `refuse_for_memory` reads |

## Still open

1. ~~**The 53.0M figure needs re-deriving on this recipe.** It was computed for a chain whose snappy
   refines, and `castellate false` changes what the transition cells cost. The arithmetic in
   `plan.total_cells` is unchanged and still an over-count, which is the safe direction, but the
   number should be measured on a bigger window before it is quoted again.~~
   **CLOSED 30 Nov, same day, and the direction I guessed was wrong.** `plan.total_cells` priced a
   uniform background while `dicts.block_mesh` wrote a block stack, so it was an UNDER-count:
   52,950,580 against the 67,845,128 the stack builds. The priced figure sat 22% below the mesh it
   was about to write, and the stack is 28.1% more cells. Priced as a stack the as-declared and the
   commensurate domains land 0.17% apart, 67,845,128 against 67,960,337, so the padding is free and
   the plate is one number and never a 53M-or-68M range. And the under-count was what
   `refuse_for_memory` read, so a plate needing 136.5 GB with the 1.25x margin passed as a fit on a
   107 GB box. Measured in [COMMENSURABILITY.md](COMMENSURABILITY.md).
2. **Grid quantisation against the CAD's own variation.** At CV 0.00% the mesh gives every channel
   13 cells. Whether forcing a 99 um channel to 100.63 matters is a convergence question, and the
   delivered mesh's own 7.4% off-by-one-cell channels are the comparison.
3. **`danglingCellRefine` with castellation on** is still unexplained: why it selects cells on a
   mesh where nothing was marked for refinement. Not worth chasing while the answer is to skip it.
