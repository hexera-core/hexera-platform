# The 4-pitch result does not extrapolate, and what the route is actually worth

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.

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
| castellate **false** + refineMesh | grid-quantised, CV 3.19% at scale | yes | ~53.0M |
| castellate **true**, uniform fine, no refineMesh | yes | n/a | **9.0e9** |
| structured multi-block | yes | n/a (tensor product) | **557M** |

Nothing in that table is both CAD-following and affordable. The two candidates for a delivery are
**castellate false at ~53.0M with a 3.19% width CV**, or **castellate true at 557M via multi-block
with a 0.44% CV** - and 557M is larger than the 328.7M already delivered, so it is not a delivery.

**One more option worth pricing, and it is the obvious one.** Make the DOMAIN the fin band alone -
57.71 x 1.5000 x 50.01 mm at the target cell is 7455 x 14 x 497 = **51.9M cells**, all-hex, no
transitions, so castellation runs and the walls follow the CAD. The plate metal above and below the
band is then a separate conformal problem, and conformality forces its in-plane divisions to match,
which is the tensor product again. Unless the metal outside the band is delivered as a separate
NON-conformal mesh - which was measured at +34% / -40% local flux error and refused.

So the next decision is genuinely a trade for the customer's convergence test, not an engineering
choice we can settle alone:

1. **castellate false, ~53.0M**, 13 cells across, walls to 1.9 um, widths quantised to 7.74 um with
   a 2x tighter flow split than the delivered mesh.
2. **The band alone at 51.9M**, 13 cells across, walls following the CAD, and the plate metal
   outside the band either absent or non-conformal.

Phase 3 decides, and it should be run on (1) first because it is the whole plate and it is built.
