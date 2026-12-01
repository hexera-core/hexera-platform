# The 4-pitch result does not extrapolate, and what the route is actually worth

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.
>
> **Corrected again 2026-11-30: the plate is 67,845,128 cells, not ~53.0M.** The three places this file quoted ~53.0M now read the stack figure, and every cell count in the bind table is labelled with the basis it is on. The ~53.0M is the uniform-background arithmetic and no mesh on this route has it. Working in [COMMENSURABILITY.md](COMMENSURABILITY.md), "The plate is 67.9M cells". This is NOT a return to the 67,665,412 the audit above struck out: that figure came from `fine_box_divisions` rounding where `boxToCell` counts centres, and it is a different number that happens to sit close to this one.

2026-11-30. Reproduce with
`.venv/bin/python3 -I devtools/semiconductor/bodyfit_engine_three.py <case> --wide=5`.

Every measurement on this route so far came from one window of four channel pitches. At five times
that window the recipe degrades, and the comparison with the delivered mesh changes shape.

## What five times the window does

| | 4 pitches | 5x | |
|---|---|---|---|
| Total cells | 11,616 | **309,760** | |
| Wall faces measured | 1,168 | **38,638** | |
| Wall position, area-weighted | 0.4273 um | **1.9164 um** | 4.5x worse |
| Wall position, p99 | 0.9581 um PASS | **3.7757 um FAIL** | |
| Cells across | **12.00** | **13.00** | each window's OWN delivered cell: 8.3858 um and 7.8617 um |
| Width CV | **0.00%** | **3.19%** | |
| Width populations | 1 | **2** | |
| Max non-orthogonality | 30.58 | **28.99** | slightly better |
| Average non-orthogonality | 2.93 | **2.72** | slightly better |
| `checkMesh` | Mesh OK | **Mesh OK** | |
| Both interfaces conformal | yes | **yes**, areas equal to 0.000e+00 | |

So the MESH is fine and gets slightly better; what degrades is how well it follows the CAD.

**Why, and this REPLACES the explanation I first published.** It is not a phase drift. The
delivered cell CHANGED between the two windows, because blockMesh takes an integer division count:

| window | raw divisions | taken | delivered cell | 12 cells | 13 cells |
|---|---|---|---|---|---|
| 4 pitches | 6.49998 | 6 | 8.385813 um | **100.630 um, -0.000%** | 109.016 um, +8.333% |
| 5x | 32.49992 | 32 | 7.861699 um | **94.340 um, -6.250%** | **102.202 um, +1.562%** |

The measured 5x mesh is 78.9% at 102.20 um and 21.1% at 94.34. Those are 13 cells and 12 cells of
its own delivered cell, to four digits, and the 7.86 um between them is one such cell. At 4 pitches
12 cells landed on the channel to five decimal places, which is why that window's CV measured
exactly 0.00%.

So the bias is set by how well the delivered cell divides the channel, and the delivered cell is set
by the DOMAIN. On the plate, 177.5 mm over 358 divisions gives 7.74693 um, so 13 cells is 100.710 um
against 100.63: **+0.08%**, with the next whole number 7.6% away and unreachable. The plate should
come out unimodal. That is arithmetic, not a measured mesh.

## The comparison, both sides on one instrument

| | NEW, castellate false, 5x window | DELIVERED cfMesh, whole fin field |
|---|---|---|
| Channel gaps measured | 38 | 619 |
| Populations | **78.9% at 102.20 um**, 21.1% at 94.34 | **92.57% at 100.6 um**, 5.17% at 125.8, 2.26% at 75.4 |
| Apart by | 7.86 um = **one 7.74 um cell** | 25.2 um = **one 25.16 um cell** |
| Median | 102.20 um, a **+1.56% bias** | 100.60 um, essentially unbiased |
| CV | 3.19% | 6.73% |
| Conductance ratio between populations | **1.27x** | **4.64x** |
| Share of channels off nominal | **21.1%** | **7.4%** |
| Cells across a channel | **13.00** | **3.9988** |

**Read it carefully, because it cuts both ways.** The new mesh's error is SMALLER (1.27x against
4.64x) and affects MORE channels (21% against 7.4%). On flow split - which is what a
topology-optimised network cares about - the new mesh is about **2x tighter**: CV 3.19% against
6.73%, and flow goes as width cubed so roughly 10% against 20% spread. But it carries a
**+1.56% median width bias** that the delivered mesh does not, because the delivered lattice is
commensurate (100.63 / 25.1578 = 4.0000 exactly) and this one is not after the drift.

## So what the route is worth, stated plainly

**It is worth the resolution.** 13.00 cells across against 3.9988 is the requirement Corintis gave
in those words, and it is a 3.3x improvement that nothing here qualifies.

**It is worth about 2x on flow split**, measured, with a small systematic width bias against it.

**It is NOT categorically better on wall position.** 1.92 um area-weighted at 5x the window against
the delivered mesh's 0.323 um. The castellated recipe does reach 0.119 um and cannot be used with a
localised fine box, which is the bind in `THE_REFINEMENT_CONSTRAINT.md`.

## The bind, as it now stands

| Recipe | Follows the CAD | Works with local refinement | Plate cells |
|---|---|---|---|
| castellate **true** + refineMesh | yes, CV 0.44% | **NO** - snappy aborts in `hexRef8` | - |
| castellate **false** + refineMesh | grid-quantised, CV 3.19% at scale | yes | **67.8M** |
| castellate **true**, uniform fine, no refineMesh | yes | n/a | **9.0e9** |
| structured multi-block | yes | n/a (tensor product) | **557M** |

**The bases of that last column, because they are not the same arithmetic.** 67.8M is the block
stack `blockMesh` builds for this recipe - 358 x 100 x 251, the depth count summed over four bands
of whole rows - which is the mesh the chain runs; it is the only row that changed, and it used to
read ~53.0M, the same domain priced as a uniform background. 9.0e9 is the fine cell over the whole
domain. 557M is the structured grid's tensor product, which already sums per-block divisions the way
the stack does. Neither of those two moves with this correction.

Nothing in that table is both CAD-following and affordable. The two candidates for a delivery are
**castellate false at 67.8M with a 3.19% width CV**, or **castellate true at 557M via multi-block
with a 0.44% CV** - and 557M is larger than the 328.7M already delivered, so it is not a delivery.

## What the whole plate costs, priced the way the chain meshes it

The plate's cell count was open in these docs and I said I would not quote one number. It is
computed now and it is one number.

| | divisions | cells | peak at 1,610 B/cell |
|---|---|---|---|
| uniform background, as declared | 358 x **98** x 251 | 52,950,580 | 85.3 GB |
| uniform background, padded commensurate | 359 x 98 x 251 | 67,690,010 | 109.0 GB |
| **the block stack, as declared** - what the chain builds | 358 x **100** x 251 | **67,845,128** | **109.2 GB** |
| **the block stack, padded commensurate** | 359 x **101** x 251 | **67,960,337** | **109.4 GB** |

With the 1.25x margin the stack needs **136.5 GB** on the as-declared domain. The two domains are
0.17% apart as a stack, so the commensurate padding is free.

The stack is 28.1% above the uniform figure, and the 14.9 million comes from two places:

- **the depth division count is 100, not 98.** Each band takes a whole number of rows and they
  round UP, because the background cell is the coarsest the surrounding metal may be. `ceil` on
  four bands adds two rows that `round(extent / background)` does not have.
- **the fine box spans FOUR rows of the fin band, not the three `_centres_in` counts.** The fine
  box's own faces ARE depth planes, so its rows are counted and not guessed. Three rows of the
  delivered 426.898 um background cover 1,280.7 um of a 1,500 um band and under-cover it by
  219.3 um, which is coolant that would have taken the metal cell.

`refuse_for_memory` was reading the uniform figure, so a plate needing a 137 GB box passed as a fit
on a 107 GB one. `Plan.depth_planes` is a field of the plan now rather than a keyword on
`dicts.block_mesh` and `native.stages`, `Plan.stack_cells` / `uniform_cells` / `stack_divisions`
are new, `Plan.total_cells` returns the stack's figure when the plan carries planes, and
`dicts.block_mesh` refuses a planes argument that disagrees with the plan it was handed. Covered by
`tests/unit/engines/test_a_bodyfit_plan_prices_the_mesh_the_chain_will_build.py`, 15 tests.

**One more option worth pricing, and it is the obvious one.** Make the DOMAIN the fin band alone -
57.71 x 1.5000 x 50.01 mm at the target cell is 7455 x 14 x 497 = **51.9M cells**, all-hex, no
transitions, so castellation runs and the walls follow the CAD. That 51.9M is a single uniform
block's own tensor product, with no fine box and no bands, so the stack correction does not touch
it - but what it is compared against moved: against the stack's 67.8M the band alone is 23.5% fewer
cells, where against the uniform figure it looked like a wash. The plate metal above and below the
band is then a separate conformal problem, and conformality forces its in-plane divisions to match,
which is the tensor product again. Unless the metal outside the band is delivered as a separate
NON-conformal mesh - which was measured at +34% / -40% local flux error and refused.

So the next decision is genuinely a trade for the customer's convergence test, not an engineering
choice we can settle alone:

1. **castellate false, 67.8M** - 109.2 GB in one process, 136.5 GB with the margin - 13 cells
   across, walls to 1.9 um, widths quantised to 7.74 um with a 2x tighter flow split than the
   delivered mesh.
2. **The band alone at 51.9M**, 13 cells across, walls following the CAD, and the plate metal
   outside the band either absent or non-conformal.

Phase 3 decides, and it should be run on (1) first because it is the whole plate and it is built.
