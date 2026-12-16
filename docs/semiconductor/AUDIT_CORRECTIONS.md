# What a 15-agent audit found in the body-fitted engine, and what I did about it

2026-11-30. I ran an adversarial audit over everything this route produced today: seven dimensions,
each with a finder and a verifier told to refute it, plus a critic looking for what nobody attacked.
It found things I had missed, and the biggest one changes a number I had already published.

Every finding below is either CONFIRMED by a second agent reproducing it, or measured by me
afterwards. The ones the verifier refuted are not in this list.

## The numbers that changed

| | was published | is | why |
|---|---|---|---|
| Cells across, probe window | 13.00 | **12.00** | the delivered cell is 8.3858 um, not the 7.7408 asked for |
| Cells across, 5x window | 13.20 | **13.00** | same, at that window's own 7.8617 um cell |
| Cells across, plate | 13.00 | **12.99** | 177.5 mm over 358 divisions is 7.74693 um |
| Plate cell count | 67,665,412 | ~~52,950,580~~ **67,845,128** | the fine-box count rounded where `boxToCell` counts centres, and then this row's own answer was superseded the same day - below |
| Plate peak memory | 109 GB | ~~85 GB (106 GB with the margin)~~ **109.2 GB** (136.5 GB with the 1.25x margin) | follows the cell count, so it was superseded with it |
| Median width bias, plate | +1.56% | **+0.08%** | the +1.56% was the 4 mm probe window's, not the plate's |
| Angled wall kept | 781% "PASS" | **110.0% PASS** | the proof compared a window to a whole band |
| Fin band depth | 1.4998 mm | **1.500000 mm**, y 21.610178 .. 23.110178 | |
| CAD axis-parallel share, fin band | 90.5106% | **90.1651%** | |
| Shipped `minVol` over this cell's pyramid | 2,156,011x | **7.19x** | the old ratio was to the shortest edge cubed, which is not a volume this mesh has |

**Both plate rows were superseded later the same day, and not by this audit.** The audit was right
that 67,665,412 was wrong and right about why. What it put in that row's place, 52,950,580, is the
UNIFORM-background arithmetic, and `dicts.block_mesh` writes a block STACK: one block per measured
depth plane, each band taking a whole number of rows. The depth division count is therefore 100
and not 98, and the fine box spans four rows of the fin band and not the three `_centres_in`
counts. That is 358 x 100 x 251 and **67,845,128** cells, **109.2 GB** at 1,610 B/cell and
**136.5 GB** at the 1.25x margin `refuse_for_memory` applies - which is also the defect, because
the refusal was reading the uniform figure and passing a 137 GB plate as a fit on a 107 GB box.

The stack figure is **not** the 67,665,412 this table retired arriving back by another road. That
one came from `fine_box_divisions` rounding where `boxToCell` counts centres; this one is the band
rows. They sit 179,716 cells and two unrelated mistakes apart. Open item 1 at the end of this
document carries the measurement, and `COMMENSURABILITY.md`, "The plate is 67.9M cells", carries
the working.

## 1. The plan published a cell the mesh does not have

`blockMesh` takes an integer division count per axis and divides the DOMAIN by it. So the cell it
builds is `extent / divisions / 2 ** halvings`, and the target the plan chose is only a request.

On the probe window every number on this route came from:

```
window         805.038 um
background     123.8523 um   (100.63/13 x 2^4, metal_cell_m = CHANNEL)
raw divisions  6.49998  ->  6 taken
delivered      805.038 / 6 / 16 = 8.3858125 um
across         100.63 / 8.3858125 = 12.00003
```

OpenFOAM said so in the log all along. `log.rx1` carries
`x aligned : number:6480 minLen:1.6771625e-05`, and half of that is 8.3858. And the fluid cellZone
is `5376` cells, which is 48 x-layers over 4 pitches, which is 12 per pitch.

**And my gate could only ever have answered 13.** `devtools/semiconductor/bodyfit.py` divided the
measured channel width by `CELL_DEFAULT_M = CHANNEL / 13`, the cell I had asked for. That is a
channel-width check wearing a cell-count name, and no arrangement of the mesh would have changed
its answer.

What I did: `Plan.delivered_m` is now the only cell size anything may quote, `Plan.describe` prints
it beside the request with the error, `refuse_for_grid_fit` refuses a plan whose domain does not
divide onto its background within 2% (that refusal is deleted as of 16 Dec 2026 - it
never had a caller in `src/`, and `commensurate_domain` makes the error zero on the path the
product takes), and `measure.cell_pitch` reads the cell off the mesh's own
point planes so `gates.gate_across` is fed a measurement and not an assumption.

## 2. The width bias belongs to the window, not the route

This is the finding I am most glad came out, because the explanation I had published was wrong.

I had written that `castellate false` leaves a fixed grid, the part's own pitch varies +-1%, and the
grid phase drifts a whole cell over forty pitches. That does not survive the arithmetic. Both
measured populations at 5x are exact whole multiples of that window's own delivered cell:

| window | raw divisions | taken | delivered cell | 12 cells | 13 cells |
|---|---|---|---|---|---|
| 4 pitches | 6.49998 | 6 | 8.385813 um | **100.630 um, -0.000%** | 109.016 um, +8.333% |
| 5x | 32.49992 | 32 | 7.861699 um | **94.340 um, -6.250%** | **102.202 um, +1.562%** |

The measured 5x mesh came out 78.9% at 102.20 um and 21.1% at 94.34. Those are 13 cells and 12
cells, to four digits, and the 7.86 um between them is one delivered cell.

So the channel takes a whole number of whichever cell the domain's integer rounding happened to
give, and nothing between. At 4 pitches 12 cells landed on the channel to five decimal places,
which is why the width CV measured exactly 0.00%. At 5x the cell came out 6.2% finer and the
channels split between 12 and 13.

**And I then went one step too far with it, which three more runs caught.** I wrote that the plate
"should come out unimodal", reasoning that at +0.08% the next whole number is 7.6% away. That is
wrong, and `--wide=8` proves it: a window commensurate on BOTH axes to **-0.0002%**, 64 pitches
long, comes out at **two populations and CV 2.16%**. The same cell at 32 pitches comes out at one
population and CV 0.00%. So the number of populations is set by how many pitches the window spans,
not by the commensurability - it is the part's own measured +-1% pitch variation accumulating
against a fixed grid until it passes half a cell, which is the FIRST explanation I gave this route
and then retracted.

**Both explanations are right, about different halves of the measurement:**

| | sets | fixed by |
|---|---|---|
| the delivered cell against the nominal pitch | the **bias** | `commensurate_domain`, exactly |
| the part's own pitch variation | the **spread**, and the wall maximum | nothing on this route |

Full measurement in `COMMENSURABILITY.md`, including the cleanest result of the four runs: **each
axis's walls are spoiled by that axis's own error and nothing else.** With x exact and z 0.99% out,
the x-normal wall sits at 1.06 um and the z-normal wall at 13.45 um; with z exact and x 1.56% out,
it is 0.63 um and 2.02 um; with both exact, 0.75 and 0.63. And `GRID_FIT_BAR` was 2%, which passes
the 0.99% that cost 13.45 um, so it was forty times too loose and is now 0.1%.

## 3. Every `Mesh OK` this chain reported was a check of the wrong mesh

The verdict stage ran `checkMesh -constant -allRegions`. `-allRegions` means "every region named in
`constant/regionProperties`", and nothing in this chain ever wrote that file. So OpenFOAM printed
`Warning: No regionProperties, assume default region` once and checked the unsplit root mesh that
`splitMeshRegions -overwrite` leaves on disk.

Measured on the probe case:

| | the chain read | with `regionProperties` supplied |
|---|---|---|
| regions | `Number of regions: 1 (OK)` over 8,232 cells | fluid: `Number of regions: 4 - not connected by any face`, 16 / 1536 / 1536 / 1024 cells |
| aspect ratio | fine | 88.3 |
| non-orthogonality | fine | 94 severely non-orthogonal faces |

This repo documents this exact trap for the cfMesh engine at `cfmesh_conjugate/conjugate.py`
lines 1101-1111. Bodyfit was the one engine that had not acted on it.

What I did: one `checkMesh -constant -region <name>` per delivered region. It needs no
`regionProperties` and cannot fall back to anything.

## 4. The three-region chip was one cell

Nobody had built the three-region case. Built from `native.stages` with two zoned surfaces: all 26
stages exit 0, `splitMeshRegions` reports 3 regions, and the chip region is **one cell** - six
faces, no internal faces. The only trace anywhere is `cellSet chipCells now size 1`, in a log no
chain code reads.

The cause is in the plan: it carried exactly ONE fine box, so a second zoned material got no
refinement at all and lived at the 400 um background. A silicon die is a conduction problem through
its own thickness and needs its own ladder, which is a different shape from the coolant's.

What I did: `plan.Refined` carries extra boxes with their own per-axis halving counts,
`Plan.extra_cells` prices them, and `native.stages` emits a `topoSet` + `refineMesh` ladder per box.

## 5. The angle gate's proof was a window against a whole band

I had published: "on an angled window the CAD is 12.51% off-axis and the mesh measured 97.71%, so
the snap is following the wall." The 12.51% was a measurement of the WHOLE fin band, where most of
the wall is genuinely axis-parallel. The 97.71% was one window. The gate read the ratio as the mesh
keeping **781%** of the angled wall, and PASSED it, because it had a floor and no ceiling.

Re-measured with one instrument inside one box (`bf/ang_aniso`, patch `coolant`, 1,542 mesh faces
against 34 CAD triangles in the same bounding box):

| axis tolerance | mesh off-axis | CAD off-axis | kept |
|---|---|---|---|
| 0.5 deg | 91.44% | 78.08% | 117.1% |
| 1.0 deg | 89.31% | 78.08% | 114.4% |
| 5.0 deg | 85.71% | 76.47% | 112.1% |
| **10.0 deg** | **84.15%** | **76.47%** | **110.0%** |
| 15.0 deg | 78.57% | 75.52% | 104.0% |

So the snap really is following the angled wall, and the result is stable across every tolerance
from half a degree to fifteen. The tolerance is second order; the window was first order.

What I did: `measure.offaxis_share` is one instrument both sides are fed from, `ANGLE_CEILING` bounds
the ratio above at 1.5x, and the verdict records the tolerance it was measured at.

## 6. The layer pass was going to die after the whole snap was paid for

`addLayersControls` reads most of its keys with `get<>`, which is fatal when the key is absent - and
the read happens when the LAYER pass starts, after castellation and the snap. Six keys were missing
against the shipped `caseDicts/mesh/generation/snappyHexMeshDict`:

```
nRelaxIter   nSmoothNormals   nSmoothThickness   maxFaceThicknessRatio
minMedialAxisAngle   nBufferCellsNoExtrude
```

And `meshQualityControls` had no `relaxed` sub-dict, which is read with `subDict` once the layer loop
reaches `nRelaxedIter` - iteration 3 on this route, so a layered run reaches it.

And the layers entry named `fluid_to_solid`, which `splitMeshRegions` makes and snappy runs before.
With that name the layer pass added zero layers, exited 0 and printed a warning nothing reads: the
same silent-zero failure `native.layers_were_added` exists to catch. It now names the faceZone.

**Also `minVol`.** It is an absolute face-pyramid volume and a pyramid is about a sixth of a cell,
but the floor was built from `min(target) ** 3` - the shortest EDGE cubed, which on this anisotropic
cell is 169x smaller than the cell. That is 5.48 orders of headroom where the constant claims four.
It is now built from the cell's own volume, off `delivered_m`. The shipped 1e-13 sits **7.19x** above
this cell's real pyramid of 1.39e-14, which is still the trap; the 2,156,011x I had quoted was the
ratio to my own output measured against an edge.

## 7. The gates had three ways of passing a mesh they existed to refuse

| | what happened |
|---|---|
| NaN | every bar is `>` or `<`, both False for NaN, so one non-finite distance turned a mesh failing by 16.8 um into a PASS |
| an all-N/A roster | `judge` returned True, the CLI printed `ROSTER PASS` and exited 0. A mesh so wrong every gate declined to judge it scored what a good mesh scores. An empty roster too |
| a missing key | `len(across.get("modes") or [])` is 0, never over the ceiling, so the quantisation arm switched itself off on any report without the key |
| the tail | 1.9% of the wall area at 50 um off the CAD cleared both the area-weighted mean and the p99. Real 46 um faces hid inside a passing mesh |
| no angle ceiling | see 5 above |
| a zero-face interface | `measure.conformality` raised an unhandled ValueError, so `gate_conformal` was never reached on exactly the split that had gone wrong |
| a mesh with every gap wrong | `cells_across` filters gaps to +-30% before reporting, so a mesh that fused its channels into metal came back `median_m None`, which read as "nothing to judge" |

All seven are closed, each with a test that fails against the old behaviour.

## 8. Six measurements returned a confident wrong answer instead of an error

| | what it did |
|---|---|
| `_body` | cut the FoamFile header at its FIRST closing brace, so on any header with a nested `note` block the cut landed inside and left `object faces;` at the head of the body |
| `read_points` | never checked its declared count and accepted `nan` and `inf`. The reader everything else is built on, and the one that did not get the hardening `read_faces` got |
| `read_boundary` | never checked its declared patch count, and its name pattern silently skipped a patch it did not admit, so a renamed patch read as a missing one |
| `_point_triangle` | reported distance ZERO from every point in space to a zero-normal triangle. One collapsed triangle in a surface put the whole wall exactly on the CAD, and the radius prefilter cannot catch it because a collapsed triangle has radius 0 |
| `wall_clusters`, `_modes` | single-linkage, so rows a tolerance apart chained into one cluster of unbounded width: a staircase read as one smooth wall, and twelve real populations merged into "1 population(s)" |
| `conformality` | chunked `pa` at 512 and materialised the WHOLE of `pb` each time. On a real 21.7M-face interface that is one 266 GB allocation, so the gate its own docstring calls "the one that decides" could not run on anything but a toy |

## 9. The refusal was correct, deterministic, and told the customer nothing

`contracts/failure_cause.py` builds the customer's two sentences from named keys, and says nothing
rather than guess when one is missing. Preflight wrote the first of each pair and not the second:

| cause | reads | was written | the sentence that came out |
|---|---|---|---|
| UNDER_RESOLVED | `cells_across` + `needed` | `cells_across` only | "The mesh is too coarse where the passage is narrowest." |
| CELL_BUDGET | `cells` + `limit` | `cells` only | "The mesh came out too big for one job." |

Both true, neither actionable. And the refusal was marked retryable: `retry_can_help` only stops a
retry when a deterministic refusal also says `ladder_exhausted`, and this is pure arithmetic over
the same inputs, so a second attempt builds the identical plan.

## The ECXML gap rule, which has fourteen confirmed defects

The rule I added today for a 2D plate's thickness is wrong in more ways than it is right, and all
fourteen were confirmed by a second agent. The ones that change a build:

1. The override picks `max(up, down)`, not the gap the plate was declared against. **Two plates
   declared in one gap come out swapped.**
2. The fit test only ever tests `up`, so a declaration matching the gap BELOW to the digit is called
   a sentinel and overridden.
3. No gap either side keeps the sentinel and builds the plate THROUGH a solid. The third branch the
   comment describes does not exist.
4. A heat sink does not close a gap, so a plate under one is built through it. Same for an enclosure
   wall, so a plate under a lid is built through the lid.
5. A `solidCylinder`'s bounding-box CORNER counts as material, which can read a closed gap where
   there is open air and disable the override entirely.
6. A solid wholly outside the solution domain masks a real gap.
7. The noise band is file-dependent and is 2.793e-16 m on the real customer file, not the 1e-08 the
   finding text assumes, so the tolerance arguments need redoing on real numbers.
8. The rule never reads `sign_of_plane`, so "the side it was declared toward" is always +axis.
9. `snapgrid` still ships the sentinel box, so one of the two producers is unfixed and a consumer
   puts its inspection cut outside the part.

**None of the nine configurations is present in the real Corintis file**, which is the only reason
this did not cost a run. I have not fixed these. They are the next thing I would do on the intake
side and they are not on the path to a mesh this week.

## Rebuilt, so the fixes are measured and not asserted

`devtools/semiconductor/bodyfit_engine_three.py /home/rehaan/bf/three_fixed2`, 20 stages, every
dict from the engine's own modules:

```
cell        8.3858 x 106.5107 x 100.6298 um DELIVERED  (halvings 4 / 0 / 0)
            asked for 7.7408 x 107.1301 x 100.6300 um, off by +8.33% / -0.58% / -0.00%
grid        REFUSED: the domain does not divide onto this background
quantised   12 cells = 100.6298 um (-0.000%), 13 cells = 109.0156 um (+8.333%)
zones       fluid 5,376, chip 768, solid 6,048   (sum 12,192)
split       3 regions -> constant/{chip,fluid,solid}
cell        8.3858 um MEASURED: 95 internal face planes over 805.0380 um is 96 cells
ROSTER      PASS
```

Four things to read off that:

1. **The chip is 768 cells where it was 1.** Its slab is 4 depth cells thick, which is ONE cell of
   the 428 um background, and `Refined(chip_box, (0, 2, 0))` gives it four through its thickness.
2. **The measured cell and the predicted cell agree to five digits**, by two independent routes:
   `Plan.delivered_m` says 8.38581 um from `extent / 6 / 16`, and `measure.cell_pitch` says
   8.38581 um from counting 95 internal face planes. Neither is the 7.7408 that was asked for.
3. **The across gate now answers 12.0000**, and the same roster answered 13.0000 an hour earlier
   on the same mesh, because it was being handed the plan's cell. One line changed the answer by a
   whole cell, and nothing about the mesh changed at all.
4. **Per-region `checkMesh` immediately said something `-allRegions` had hidden**: the fluid region
   reports `*Number of regions: 4`. On THIS window that is correct geometry and not a defect - four
   channel pitches with no manifold in the window are four disconnected bodies of coolant. The
   point is that the chain can now see it. The old reading was `Number of regions: 1 (OK)`, which
   was the pre-split root mesh and would have said the same thing about a mesh that really was
   broken.

## What is still open

1. **The plate has not been meshed on this route.** Its cell count is no longer open: priced the
   way the chain meshes it - a block stack - it is **67,845,128 cells as declared and 67,960,337
   commensurate**, 0.17% apart, so the padding is free and the plate is one number. The 52,950,580
   figure is the uniform arithmetic and belongs to `Plan.uniform_cells`; the stack's depth division
   count is 100 rather than 98 and the fine box spans four rows of the fin band rather than three.
   `refuse_for_memory` was reading the uniform figure, so a plate needing a 137 GB box passed as a
   fit on a 107 GB one. Fixed: the planes are a field of the plan, `block_mesh` refuses a planes
   argument that disagrees with it, and 15 tests cover it. **It needs about 110 GB in one process
   and 137 GB with the margin, and no box is provisioned.** See `COMMENSURABILITY.md`.

2. **The largest window built so far is 845,312 cells** (`--wide=8`, 64 pitches), all three regions
   Mesh OK and both interfaces conformal to 0.000e+00. The next step up is the plate and there is
   nothing in between.
3. **The layer path has never run end to end.** The six keys are in now, so the next run is the
   first real test of it.
4. **The three-region case needs rebuilding** with the chip's own ladder, and re-checking per region.
5. ~~**`prismatic_check`'s band ladder resolves nothing finer than span/23.**~~ **CLOSED.** The
   resolution is `span / (steps - 1)`, which at the default 24 samples over the 41.836 mm plate is
   **1.8117 mm against a 1.500 mm fin band**, and it was never printed or checked: a band thinner
   than one step can sit inside one interval and never change the cross-section signature, so the
   run printed `SWEEP BANDS 1. One sweep covers the part.` from an instrument that could not see
   the feature. The break at 21.6102 mm was found because a sample happened to land inside the
   band. A single band is never an unqualified pass now: without `--finest=MM` the verdict states
   its own resolution and says it is not a pass, and with it a ladder too coarse is refused and
   told the count it needs (`--steps=29` resolves 1.500 mm). Two more in the same function: the
   0.2% end inset is 83.7 um of blindness at each cap, and a failed section was being read as a
   band boundary. 11 tests, all 11 failing on the commit before.
6. ~~**The ECXML gap rule.**~~ **CLOSED**, and it was ten configurations rather than one rule.
   See `ECXML_CHIP.md` sections 8 onward: the plane's SIGN is not an instruction and the customer's
   own file proves it, two plates in one gap came out SWAPPED, and the gap was being measured as if
   a footprint had one gap. 24 tests, 22 failing on the commit this branch started from, and the
   `.ecxml_lab` corpus is identical across all 34 files.
7. ~~**Nine docs still carry retracted figures.**~~ **CLOSED.** The numbers this document lists are
   corrected; the plate's own count was corrected again afterwards and across every doc that
   published it (see `COMMENSURABILITY.md`, "The plate is 67.9M cells"); the Gmsh 2.5D
   boundary-layer route now carries its refutation at every place that presented it as live, with
   the evidence named - the two-sided 2D `BoundaryLayer` field fails `Edge not recovered` in all
   nine configurations tried; and `RESEARCH_BOUNDARY_LAYERS.md` says the sweep axis is y.
8. **Still genuinely open, and these need a decision rather than a commit:** a machine for the
   plate (109.2 GB in one process, 136.5 GB at the margin, nothing provisioned); the power map,
   because all 44 `powerDissipation` elements in the customer's chip read 0; the 20 um the chip and
   the plate interpenetrate by, which is a fault in the CAD; whether a 3.87 um wall-position floor
   is acceptable in exchange for 13 cells across against 4; and the layer path, which has never
   been run end to end.
