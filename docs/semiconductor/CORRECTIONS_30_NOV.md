# What I claimed today, what reproduces, and what the route change actually rests on

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.
>
> **Plate cell count corrected again, later the same day.** The audit left it on the uniform-background arithmetic. It is now priced the way the chain builds the plate and is updated in place in section 1, with the working in [COMMENSURABILITY.md](COMMENSURABILITY.md), "The plate is 67.9M cells".

2026-11-30, written after re-measuring every headline figure with one instrument on both sides.

Four of my own claims do not survive. The route change does, but on one leg rather than three, and
that leg is the customer's own stated reason rather than anything I added.

---

## 1. The comparison, measured with ONE instrument on both sides

Every row below is measured today. The delivered figures come off its boundary index - the real cell
faces, 16,622,416 of them - and the new figures off the three-region mesh. Same code.

| | Delivered cfMesh | New route | |
|---|---|---|---|
| **Cells across a 100.6 um channel** | **3.9988** (median) | **13.00** | the customer asked for 12-15 |
| Wall position vs the CAD, area-weighted | **0.323 um** | **0.118 um** | 2.7x, not 100x |
| Channel widths | **92.6% at 100.6 um**, 5.2% at 125.8, 2.3% at 75.4 | unimodal, CV 0.44%, spread 1.07 um | |
| Cells, whole plate | 328,714,251 | **67,845,128** (priced as a block stack) | **4.8x fewer** |
| Conformal interfaces | yes | yes, to 1e-17 m | both fine |

**So the route change is justified by RESOLUTION and nothing else.** 3.9988 cells across against a
required 12 to 15 is a 3.0 to 3.75x gap, it is unambiguous, and it is exactly what Corintis said:
"4 isn't enough to solve thermal boundary layers, 12-15 is needed". Everything I added on top of
that is weaker than I presented it.

### The plate row: 52,950,580 was the uniform arithmetic, not the mesh the chain builds

| plate priced as | divisions | cells | vs delivered | peak at 1,610 B/cell |
|---|---|---|---|---|
| uniform background, as declared | 358 x 98 x 251 | 52,950,580 | 6.2x fewer | 85.3 GB |
| **the block stack, as declared** | 358 x **100** x 251 | **67,845,128** | **4.8x fewer** | **109.2 GB** |
| the block stack, padded commensurate | 359 x **101** x 251 | 67,960,337 | 4.8x fewer | 109.4 GB |

The chain builds the stack, so **67,845,128 is the plate**, and the two domains land 0.17% apart so
the padding is free. The row as I wrote it was worse than one wrong number: 52,950,580 is the
uniform arithmetic, and the 4.9x beside it is the ratio of the 67,665,412 figure the audit had
already retired, so the count and the ratio in a single row came from two different calculations.

The 14.9 million the uniform arithmetic was missing comes from two places. The depth division count
is 100 and not 98: each band takes a whole number of rows and they round UP, because the background
cell is the coarsest the surrounding metal may be, and `ceil` on four bands adds two rows that
`round(extent / background)` does not have. And the fine box spans FOUR rows of the fin band rather
than the three `_centres_in` counts: the box's own faces ARE depth planes, so its rows are counted
and not guessed, and three rows of the delivered 426.898 um background under-cover the 1,500 um band
by 219.3 um.

The price is what the refusal reads. The stack needs **136.5 GB** with the 1.25x margin, and
`refuse_for_memory` was reading the uniform figure, so a plate needing a 137 GB box passed as a fit
on a 107 GB one. The planes are a field of the plan now (`Plan.depth_planes`), `Plan.total_cells`
returns the stack's figure when the plan carries them, `dicts.block_mesh` refuses a planes argument
that disagrees with the plan it was handed, and 15 tests in
`tests/unit/engines/test_a_bodyfit_plan_prices_the_mesh_the_chain_will_build.py` hold it.

67,845,128 is not the retired 67,665,412 reappearing. That one was `fine_box_divisions` rounding
where the count should have been of centres; this one is the stack's own division counts. They are
close by coincidence and nothing should read them as the same figure.

Nothing else in the table at the top of this section is on a whole-plate cell basis, so this is the
only row the re-pricing moves. The 6.2x above is what that row should have read on the uniform
basis.

---

## 2. The four claims that do not reproduce

### "The delivered channel widths are trimodal at 88.014 / 110.017 / 132.021 um"

**Measured across 619 channel gaps in 35 windows spanning the whole fin field:**

| Width | Share | Cells at the 25.1578 um lattice |
|---|---|---|
| 75.4 um | **2.26%** | 3 |
| **100.6 um** | **92.57%** | **4** |
| 125.8 um | **5.17%** | 5 |

It IS trimodal, and the modes are exactly 3, 4 and 5 lattice cells. But **the dominant mode is the
CORRECT width** - 100.6 against the CAD's 100.63 - and only **7.4%** of channels come out a cell
off. The figure on record has the three modes at 88 / 110 / 132 with shares of 36.1 / 52.7 / 6.4%,
which is a far worse mesh than the one that was delivered.

**And the repo's own docs say where it came from and that it was FIXED.**
`MESH_QUANTISATION.md` records it at a **22.0035 um** cell: 88.014 / 110.017 / 132.021 um with a
3.38x flow spread, because a 100.04 um channel is 4.546 cells at 22.0035 and no whole number fits.
`ROUTE_TO_FINAL_MESH.md` then records the fix as a before/after table - cell 22.0035 to 20.1263 um,
widths to **100.631 um, +0.6%**, flow spread 3.38x to **1.73x** - and `MESH_QUALITY_CBOX2B.md`
attributes the trimodal figure to **cbox2**, an earlier mesh.

So the figure was never the delivery's. I quoted the BEFORE column of a fix the repo already
recorded, and built a customer-facing argument on it.

**Why the delivered mesh is 92.6% correct: its lattice is COMMENSURATE, deliberately.** The
delivered cell is 25.1578 um (402.5248 / 16, per the manifests), and:

    100.63 um channel / 25.1578 = 4.0000 cells exactly
    201.26 um pitch   / 25.1578 = 8.0000 cells exactly

A channel that is a whole number of cells wide can be represented exactly, so it is. The residual
7.4% is the CAD's OWN width variation meeting a 4-cell quantum: the part's channels have a CV of
0.89%, so one that is a few per cent wide or narrow tips to 5 or 3 cells. That is a much smaller and
much better-understood defect than the one on record.

It also sharpens something I wrote the other way round. For the snappy route I noted
"commensurability does not set the channel width, the SNAP does", which the measurements support
there. For the cfMesh route commensurability demonstrably DID set it: that is the whole mechanism
by which 92.6% of channels came out exact. The two statements are both true and about different
engines.

**What survives.** Slot flow goes as width cubed, so the 7.4% that are a cell off differ by
(125.8 / 75.4)^3 = **4.6x** in conductance from each other and by 1.95x and 0.42x from the correct
width. A 7.4% minority of channels with a 2x conductance error is a real defect worth naming. It is
not "two channels the CAD made identical came out 3.4x apart" as a general description.

### "The delivered wall quantises by 11 to 22 um"

**Measured: 0.323 um area-weighted, median 0.3118, p95 0.7386, max 0.8075**, over 5,120 delivered
faces in the reference window, by exact point-to-triangle distance.

The 11 to 22 um was never a face position. It was the width error restated as if it were one. A
cut-cell wall is a staircase whose steps straddle the true surface, so each FACE sits close to it
while the channel it bounds can come out a whole cell wide.

### "The new interface is on the CAD to 59 nanometres / 0.0002 um / 0.0004 um"

**Those patches contain ZERO faces normal to the depth axis.** A block whose y runs exactly from the
channel floor to its ceiling puts both on the domain BOUNDARY, so they leave the wall patch and the
error reported over it is a sidewall error. Measured across six meshes built today:

| Mesh | y-normal faces | y-area | Area-weighted | p99 |
|---|---|---|---|---|
| floor inside the domain, misaligned | 40 | 3.05% | 1.1159 um | 49.60 |
| **floor on the boundary** | **0** | **0.00%** | 0.0590 / 0.0004 / 0.0002 um | 1.88 / 0.02 / 0.01 |
| floor inside, three regions | 136 | 1.44% | 0.1261 um | 3.09 |
| floor inside, multi-block | 117 | 1.16% | **0.1180 um** | 3.11 |

Any mesh a customer receives contains the floor, so **0.118 um is the figure**.

And the "aligning the band took the floor from 50 um to 59 nm" story is wrong about the mechanism:
it moved the floor OUT of the patch. What aligning genuinely bought is quality, independently
measured from checkMesh and unaffected by any of this: Failed-1-check to **Mesh OK**, average
non-orthogonality 18.98 to **11.15**, max skewness 12.83 to **2.76**, 100% hexahedra.

### "92.84% of the delivered wall is within half a degree of an axis"

Retracted earlier today. Reproduces on no sidecar; measured 98.9574%. And the metric is inverted
anyway: the CAD in that band is 90.17% and a staircase is 100%.

---

## 3. Why four claims in one day, and the one structural fix

All four share a shape: **a number measured one way, compared against a number measured another
way, on a configuration that hid what was being measured.**

- The floor-free patches: the instrument could not say what it left out.
- The 11-22 um: a width error quoted as a position error.
- The 88 / 110 / 132: the BEFORE column of a fix the repo had already recorded, on a different
  mesh, carried forward as the delivered state.
- The 92.84%: a figure nothing in the repo computes.

The structural fix is the first one. `measure.wall_position_error` now returns the per-axis area
share and `gates.gate_position` says in words when a patch has no faces normal to the depth axis.
A measurement that cannot state what it omitted will omit something again.

The other three are a discipline rather than a code change: **both sides of a ratio must come from
the same instrument, run today.** The register exists for exactly this and it still did not stop the
88/110/132 figure, because the register records what each artifact IS and not which figure got
quoted from which - and in this case the repo ALSO had a before/after table of the fix, two
directories away, and that did not stop it either. Reading the register is not the same as checking
whether a figure you already believe is in it.

---

## 4. What this does and does not change

**Does not change.** The requirement is Corintis's: body-fitted walls and 12 to 15 cells across.
The delivered mesh gives 3.9988. The new route gives 13.00 at 4.8x fewer cells, builds three
conformal regions, and passes checkMesh. None of that moved.

**Changes.** The customer-facing argument. "We are replacing a mesh whose walls are 11 to 22 um out
and whose channels differ 3.4x in conductance" is not supportable. "We are replacing a mesh that
resolves a 100.6 um channel with 4 cells where you need 12 to 15, and in doing so we also tighten
the 7.4% of channels that come out a lattice cell wide or narrow" is, and every number in it is
measured.

**Still to do.** The deck and `CORINTIS.md` carry the width-quantisation argument. They need the
measured shares, and the deck is the one a customer sees.
