# Body-fitted: what is wired and what is left

9 Dec 2026. A 15-agent read-only audit of `engines/bodyfit` plus five runs of the real cold plate
through the product as a customer. 24 confirmed defects, 10 of them able to stop a delivery.
Nothing here is a guess: every row was reproduced before it was written down, and every fix has at
least one test that fails against the commit before it.

## Closed

| what was wrong | why it mattered |
|---|---|
| Nothing wrote a machine decision, so the plan was priced against Cloud Run's 30.9 GB share | The plate's correct 69,704,256-cell plan was refused against a 19,207,307 gate. Now routes to n2-highmem-32; ceiling 153.7 M. |
| `run_timeout` was `min(72_000, OPENFOAM_COMMAND_TIMEOUT * 20)` = 30,000 s | The VM self-deletes at `run_timeout + 3600`, so the plate got a 9.33 h box against a build this engine records at 28.34 h. Now a 40 h floor the environment may lengthen and cannot shorten. |
| A size refusal advised "'standard' instead of 'max'" to a run that was standard | The only action offered changed nothing. The engine now states the rung below the one in force. |
| The recommendation never said the body-fitted requirement was what decided it | A customer could not tell whether we had heard the requirement. |
| A customer who said nothing about walls was never told the mesh would be staircased | Silence read as agreement on the one property they care most about. |
| `finalize.quality_of` whitelisted `mean_m` and `p50_m`, which `wall_position_error` never returns | **The gate that proves "body-fitted" could never pass.** A flawless delivery with the wall 0.000407 um from the CAD was refused with "area_weighted_mean_m=None is not a finite measurement". |
| `area_share_over` is keyed by a float and a manifest goes through json | `.get(5.0e-6)` answered None against the key `"5e-06"`, so the tail arm refused a mesh for carrying no tail measurement when it carried one. Matched by value now. |
| `_gate_across` rebuilt a three-key dict | **The cells-across gate could never pass.** Its quantisation arm never saw the width populations and its `all_gaps_off` arm could not fire. |
| The chain required `cells_across`, a field its gate never reads and nothing filled | The only caller now fills it, dividing by the pitch measured off the mesh. |
| A stall came home as the wall | RUN-5 read a hang as "still working" and re-ran the identical stuck case on a VM with a 20 h wall. One line, keyed on rc -8. |
| The whole post-mesh stretch wrote no workspace log | A correct, finished, measured mesh was killed for silence. The measurement is ~17 min and the index pass runs over 186,654,298 faces against a 1,020 s grace. Both stretches are watched now. |
| The shipped conjugate solver case wrote `relaxationFactors { equations { ".*" 1; } }` | `".*"` matches `h`, so **every case we ship relaxed the energy equation**. Measured: -21.45% imbalance with the key, +0.002% without. A factor of 1 is not absence. The guard is repo-wide. |
| `report["zones"]` was parsed out of the topoSet LOG with the reader for the `cellZones` FILE | So it was `{}` on every run: the manifest published a 61,512,000-cell delivery as **no cells at all**, and the interior-export guard priced the mesh at 0, so a refused mesh of any size still exported a second copy of every cell. |
| The review was bounded by `run_timeout`, which the spec itself labels "AN ESTIMATE, NOT A CAP" | A build that ran longer than the estimate reached the review with 0.0 s and skipped BOTH passes on a mesh already on disk, including the REQUIRED surface. Now priced against `native_time.wall_for`, the machine's real wall, and the required surface is pinned at a spent budget in both directions. |
| The spec told intake to ask what to call the inlet and the outlet, and nothing in the bundle can write a patch under a user name | A customer who answered got a mesh built for hours and then refused by the blocking `patch_contract` gate. The route now declares the whole outer boundary is one patch and refuses a declared boundary at the DECLARED phase, in seconds. A single declared `wall` slipped every check, because the arity rule sits behind `len(walls) > 1`. |
| The only interior was a ~5.15 GiB fluid `internal.vtu`, 4.29x over the review worker's read ceiling | `build_backend` declined it, so every cut came back empty, `expand_region_targets` offered NO region, and a delivery that passed every gate ended as reviewer_evidence_missing. A slab of the coolant is now cut where the mesh and the memory are, thin along the streamwise axis the plan names, and published in its place. |
| The layers verdict read the SNAP stage's log with the reader for a layer pass | `native.stages` says layers cannot be added in the snap pass, so that log carries no `Layer mesh : cells:` line. A post-split pass that extruded 211,328 -> 255,104 cells reported "no layer pass ran" and the blocking layers gate refused it. `layers_only_verdict` existed for this and had no caller anywhere. |
| The console's own buttons could not pick three of the eight engines | `_tokens` substituted clause breaks BEFORE engine names, so a label's own comma and parentheses split the name. A customer clicking "Use Conjugate, body-fitted walls (coolant + metal)" was answered with the measured recommendation instead, and shown that its walls are staircased. bodyfit, cfmesh_conjugate and snapgrid were all unpickable; the five clean labels worked. |
| The body-fitted requirement had one reader, and it needed the geometry measured inside 45.0 s | The first real customer assembly measures at 41.3 s and 42.7 s. A turn that misses it left "body-fitted walls and 12-15 cells across the channel" constraining nothing, and the catalog prose steered the model to snappyHexMesh multi-region, whose own turf row declares it outside on a sealed-coolant plate. There is now a refusal at the point of choice that needs no measurement. |
| A refused review surface told its reader to raise `CONJUGATE_RUN_TIMEOUT_S` | That is cfmesh_conjugate's env knob and governs nothing on this route. The shared builder names no engine's knob now, and bodyfit's own message says the budget is the machine's wall. |
| The delivered `controlDict` said `application simpleFoam;` | On a bundle labelled "OpenFOAM case (conjugate, body-fitted walls)". snappy_multiregion had the same copy. Both fixed, and a registry-wide guard now holds every scaffold's `application` key against the solvers its engine declares. |
| bodyfit's review renderer and viewer had no executing test | `VISUAL` was a three-engine tuple, so none of the ~52 parametrized adapter behaviours covered this engine. With `BodyfitReviewRenderer.open` and `bodyfit_viewer` both replaced by a raise, **731 tests passed**. The viewer half needed a drawable mesh rather than a parametrize entry, so it has its own file. |
| The angled-wall gate had no caller in the product | `measure.offaxis_share` and `gates.gate_angle` were written together, tested together, and the share was called by nothing, so the one failure a distance cannot see went unjudged: a snap that follows the axis-parallel walls and flattens the 22-26 degree segments. Now measured per region in one box, with the CAD normals taken from the winding because every facet of the customer STL stores (0,0,0), and judged as an arm of the wall-position gate. |

## Open

| # | what | why it is still open |
|---|---|---|
| 23 | `validation_evidence.json` has no row for `('bodyfit', 'solid-assembly', 'multiregion-volume')` | Needs a real job id, which needs a run that finishes. See the ceiling below. |

## The ceiling I cannot move from inside the engine

The engine's own `validation_notes` record a plate at **61,512,000 cells in 28.34 h**, built by hand
on a box with no lifetime. Through the product the run is capped by
`native_time.VM_WALL_S = 20 h`, itself a backstop under the worker task's **24 h** limit. So a full
body-fitted plate cannot finish in one job, and raising the engine's own numbers does not change
that. The snap is a serial pass, so a bigger machine does not shorten it either, which also makes
RUN-5's "off the wall, try a bigger box" the wrong answer on this route even now the stall flag is
right.

> **15 Dec 2026, corrected: the snap is NOT a serial pass.** Measured on the identical baffled
> window arm, `Finished meshing` is 226.14 s on one rank against a 51.27 s median on eight - 4.41x,
> 55% efficiency. The sentence above is wrong and a reader who believed it would discard the one
> axis the snap does scale on. What survives is the CONCLUSION, by a different route: ranks cannot
> rescue this route because the snap is not what breaks the budget. With the snap stage taken out
> the delivered chain still spends 11,618.4 s, which is 1.61x the customer's 2 h ceiling on its own
> (`plan.BODYFIT_NONSNAP_SECONDS`). A bigger box is still the wrong answer; "because the snap is
> serial" was the wrong reason. The window cannot price the PLATE's rank scaling either - at 32
> ranks it holds 7,707 cells a rank where the plate would hold 2.17 M, it is 226.14 s on one rank
> against 51.27 at eight, 49.26 at sixteen and 140.43 at thirty-two, and those last two are the
> window running out of work rather than a ceiling.

> **16 Dec 2026, corrected again: 15,669.5 s was a CROSS-RUN SUBTRACTION.** It was job e98d484a's
> 17,998 s VM clock minus the harvest job's 2,328.5 s snap stage, and e98d484a clocked no stage at
> all, so 2,328.5 was never its. On the harvest run's own ledger the engine clock is 13,946.9 s and
> the non-snap figure is 11,618.4 s - 1.61x the ceiling, not 2.18x. The conclusion that ranks cannot
> rescue the route survives, because a free snap still misses the ceiling; the claim that it misses
> "by more than a factor of two" does not. And the figure that DOES matter is the one that was
> hidden under the subtraction: 6,234.9 s of that chain is the unnamed measurement and index block,
> and with it out the rest is 7,712.0 s - 512 s over the ceiling, and inside it once the snap stage
> goes too. The rank rows above are measurements of the window and no longer sit in product code:
> nothing could read them, and `determinism.SNAPPY_HARD_MAX_RANKS` is the user's own decision.

## What I am not claiming

The gates now pass on a flawless report built from the real measurement key sets, read back off
disk, and the console reads its own buttons. That is not the same as a delivery having passed them
end to end: no body-fitted mesh has been through the product since these fixes, because of the 24 h
ceiling above. The next honest step is a part small enough to finish inside one job, which is what
closes row 23 with a real job id.

One fix of mine was wrong and came back out. I had suppressed the region obligation when no cut yet
had a picture on disk, which made `reviewer_evidence_missing` go away by removing the requirement
rather than by meeting it. The reviewer suite caught it: naming the published cuts by exact id is
what every region engine does, and dropping it would let a review pass with no interior looked at
on an engine whose `review_requires_the_interior` is True. The slab is the fix; that guard was not.

## The convergence case, 9 Dec

To judge whether a delivered body-fitted mesh supports a conjugate solve that closes, I cut a 1 mm
slab out of the delivered plate on a self-deleting n2-highmem-32 and gated the solve behind a
conformality check. Two questions: H1, does the mesh support a closing solve, and H2, does
per-region subsetting leave the interfaces conformal.

**H2 is refuted, and measured.** The cut itself is right: 1,232,061 cells against a plan of
1,230,240, under 12 minutes including a 16 GB copy. But of the same wall, `fluid/fluid_to_solid`
came out with 162,121 faces and `solid/solid_to_fluid` with 108,835, 11.4% apart in total area,
on a mesh whose interface is 2,749,185 faces on BOTH sides before the cut. The chip/solid pair came
out exact: 32,035 faces both sides, areas equal to 1.4e-16 relative.

The mechanism is not a tolerance. `subsetMesh` keeps a cell when its CENTRE is inside the box.
An interface face survives on the fluid side when its fluid cell is kept and on the solid side when
its solid cell is kept, and across that wall the two cells are different sizes, so their centres
sit at different distances from a box plane: the box keeps one and drops the other. The chip/solid
pair matched because those cells are the same size there. `oldInternalFaces` exists on all three
regions, so the faces the cut exposed went there and were not absorbed into the interface patch -
the counts above are real retained-interface faces.

So one box per region cannot preserve a conformal interface on a graded mesh, and no repair
afterwards changes that. The fix is the ordering: cut first, split second, which is what the
cut-cell conjugate route already does. That run is in flight against
`bf2_presplit_20261206.tgz`, the mesh before `splitMeshRegions`.

**H1 is still open.** No solve has run, because the check gated it, which is the behaviour I want:
a non-conformal pair makes every closure number downstream meaningless, and no solver time was
spent on a mesh that could not have closed.


## A merged point file carries rank-dependent duplicate points. The delivered mesh does not. 14 Dec, blast radius corrected 15 Dec

**Read the last block of this section before quoting any of it.** The mechanism below is real,
reproduced twice, and bounded; the headline it shipped under - "a delivered mesh carries duplicate
points today" - is REFUTED on the delivered artifact, which has zero.

I had told the user the rank count does not change the delivered mesh. On the ARM MEASURED HERE it
changes the points. On the delivered plate it does not, which is the correction at the end.

Measured on arm A of the 24-arm sweep (`/home/rehaan/cust/clk2`, fluid 55,132 cells + solid 68,636)
by running the real post-snap tail - `decomposePar`, parallel `snappyHexMesh`, parallel `topoSet`
zones, parallel `splitMeshRegions -cellZonesOnly`, then `reconstructParMesh -constant -region <r>`
per region, which is exactly `native.stages` - at six rank counts:

| ranks | fluid points | duplicate pairs | solid points | duplicate pairs | fluid cells / faces / internal |
|---|---|---|---|---|---|
| 1 | 71,519 | 0 | 87,647 | 0 | 55,132 / 180,325 / 158,945 |
| 8 | 71,528 | 9 | 87,651 | 4 | identical |
| **12** | **71,526** | **7** | **87,650** | **3** | identical |
| 16 | 71,531 | 12 | 87,653 | 6 | identical |
| 24 | 71,541 | 22 | 87,659 | 12 | identical |
| 32 | 71,537 | 18 | 87,657 | 10 | identical |

`nCells`, `nFaces`, `nInternalFaces` and the patch list are invariant at every rank count. The
excess points EQUAL the duplicate pairs at every rank count, so nothing is lost - points are added.

**And it is deterministic, not noise.** Two independent sweeps of this tail agree to the point: the
32-rank fluid mesh reads 71,537 points in both, with an identical md5 of its own
`points`+`faces`+`owner` (`8bac96848e8933...`), and the per-rank-count signatures all differ from
each other. So the point file is bit-reproducible for a GIVEN rank count and changes when the rank
count does, which is what makes this a property of where the decomposition cut fell.

**They are bit-identical, not near-coincident.** The duplicate test is on the coordinate text in
`constant/<region>/polyMesh/points` itself, so the two copies of each pair are the same characters;
there is no tolerance at which they are distinct. **So a merge tolerance cannot be the cause, and
is not.** `reconstructParMesh` does carry one - `-mergeTol <scalar>`, "the merge distance relative
to the bounding box size (default 1e-7)" - and it does nothing here. Taking the 1-rank fluid mesh,
decomposing it and merging it straight back, with nothing meshed in parallel at all:

| ranks | flags | points | duplicate pairs |
|---|---|---|---|
| 12 | (defaults) | 71,613 | 94 |
| 24 | (defaults) | 71,613 | 94 |
| 12 | `-fullMatch` | 71,613 | 94 |
| 12 | `-mergeTol 1e-4` | 71,613 | 94 |
| 12 | `-mergeTol 1e-2` | 71,613 | 94 |

Five orders of magnitude of tolerance and the slower geometric match on every boundary face, and
the answer never moves. **The merge itself is what duplicates them**, on a mesh the parallel snap
never touched, and the count is a property of where the cut fell rather than of how many ranks cut
it. In every pair the two copies are used by DISJOINT sets of faces - a seam, not a doubled face -
which is why no face or cell count moves.

**Where it bites on arm A.** At 12 ranks - the binding cap
(`determinism.SNAPPY_HARD_MAX_RANKS`, whose value is the user's and is untouched here) - this arm's
fluid carries 7 coincident pairs and its solid 3. The faces touching them are 3 internal, 2 on
`domain_box` and 26 on `fluid_to_solid`, the conjugate interface, so the patch a reviewer looks at
has a slit in it where two faces that meet geometrically share no point label.

**checkMesh does not see it.** Run on the 12-rank merged fluid region it reads `points: 71526` and
`Point usage OK.`, and its verdict on that mesh is about skewness. So the quality gate cannot
refuse this and has never mentioned it. Nothing downstream of the solver cares - finite volume
reads faces, and every face's geometry is computed from its own point list - but the point file is
not reproducible across rank counts, and anything that rebuilds a surface from point indices
(`render/exact_surface`, the boundary index) sees the seam.

### THE DELIVERED MESH IS CLEAN, and I told the user it probably was not

The blast radius was wrong in two ways at once and both are measured here, 15 Dec.

**The delivered run was 8 ranks, not 12.** `result.json` of the delivered job says so in its own
words: `report.ranks = {"ranks": 8, "why": "MESH_THREADS (8): no CPU quota"}`. The 12 above is arm
A's binding cap on a box with a CPU quota, and it was carried into a sentence about the delivery.

**And at those 8 ranks the delivered plate has ZERO duplicate points.** Both point files extracted
out of the delivered `output.tar.gz` (`/home/rehaan/harvest/output.tar.gz`,
`constant/<region>/polyMesh/points`, ASCII, `label=32`) and tested on the coordinate text itself,
the same test as the table above:

| region | rows in `points` | `points:` in the delivered log.checkMesh | duplicate coordinate strings |
|---|---|---|---|
| fluid | 39,825,848 | 39,825,848 | **0** |
| solid | 41,883,964 | 41,883,964 | **0** |

81,709,812 points, not one of them repeated, and the row counts agree with that run's own
`log.checkMesh.fluid:32` and `.solid:32` exactly. Both regions also read `Max skewness = 3 OK.` and
`Mesh OK.`

So: the mechanism is confirmed and reproduces on arm A at every rank count above 1 that was tried -
8, 12, 16, 24 and 32 - and it is NOT in the delivered artifact at the rank count the delivery ran
at. The rank count alone therefore does not predict it: arm A at 8 ranks carries 9 pairs in the
fluid and 4 in the solid, and the plate at 8 ranks carries none, so where the cut falls relative to
the mesh is the variable and the rank count is only half of it. Nothing here is known about where
the boundary between the two cases lies.

Not fixed, and nothing has to be: there is no defect in a delivered mesh to fix. If it is ever
worth closing, `-mergeTol` is refuted, so it would be a point-merge pass of our own
(`mergeOrSplitBaffles`/`stitchMesh` do faces, not stray points) or delivering decomposed, which is
already on the lever list for other reasons.

**Why this correction is worth its own heading.** An alarm that overstates its blast radius gets
ignored the next time it fires. "A delivered mesh carries duplicate points today" is a sentence
about the artifact a customer holds; what was measured was a sentence about a 55,132-cell test arm.
Those are not the same claim and the second does not license the first.

## Two plate figures that were projections, corrected

Neither was ever written into this repository; both were said. Recorded here with the factor so
they are not repeated.

- **"92.7 GB peak at plate scale" for the concurrent merge.** That is one small-mesh measurement
  multiplied straight through the origin. MEASURED HERE, by sampling `/proc/<pid>/status` VmHWM
  every 20 ms around a 12-rank `reconstructParMesh` rebuilt from arm A's own merged meshes:

  | region | cells | peak RSS | through the origin |
  |---|---|---|---|
  | fluid | 55,132 | 75,236 kB | 1,397.4 B a cell |
  | solid | 68,636 | 85,888 kB | 1,281.4 B a cell |

  A line through those two points is **807.7 B a cell marginal plus 32.5 MB fixed**, and the two
  through-origin rates are not even equal to each other, which is what tells you the origin is the
  wrong anchor. At the plate's 67,845,128 cells the through-origin form off the fluid point gives
  **94.8 GB** - that is where 92.7 GB came from - and the two-point fit gives **54.8 GB**, 1.7x
  less. Both are PROJECTIONS, and the factor is **1,231x in cells** (67,845,128 / 55,132) from the
  larger measured point, over a range where nothing was measured at all. Quote one only with that
  factor attached, or measure a real plate merge: `report["seconds"]` already carries the
  per-region keys to hang a peak-RSS reading on.
- **"the snap collapses at 32 ranks".** It reproduces and its size does not: three runs of the same
  arrangement on this 32-logical-core box give **13.15 s, 18.15 s and 19.66 s** for the 32-rank
  snap against **3.16-3.36 s** at 24 ranks. So the collapse is real (4-6x) and the magnitude varies
  **1.5x** between runs; and 32 ranks on a 32-core box leaves the OS nothing, so this is an
  oversubscription measurement on a laptop and not a property of the chain on the mesh VM.

## The serial tail ROSE from 24.1% to 31.6%. Three denominators, named. 15 Dec

**I have now published this ratio wrong three times.** 43.8% to 16.4%, then "24.1% to 16.4%", and
both of those mixed denominators. The numerators were never wrong; every second below is read
straight out of a recorded run. Only the thing each was divided by was.

**Both runs are the same mesh**, which is what makes a before and an after possible at all: fluid
35,253,389 + solid 34,060,243 = 69,313,632 cells in each. The delivered run built it at **8 ranks**
(`/home/rehaan/harvest/result.json`, `report.ranks.ranks` = 8) and job **743e489f** rebuilt it at
**12** (`/home/rehaan/cust/743/bodyfit_report.json`, `ranks.ranks` = 12).

| | stages counted | seconds | DENOMINATOR, spelled out | share |
|---|---|---|---|---|
| the 43.8%, wrong | merge + split + zones + checkMesh | 3,337.2 | the delivered run's 26 mesh stages, 7,625.5 s | 43.76% |
| **BEFORE, like for like** | merge + checkMesh, the two that are still serial | 1,835.4 | the same 26 mesh stages, 7,625.5 s | **24.07%** |
| the 16.4%, wrong | reconstructParMesh + checkMesh, both regions | 1,363.6 | **all 32 keys** of 743e489f, 8,311.8 s | 16.41% |
| **AFTER, like for like** | the same four stages | 1,363.6 | 743e489f's **27 mesh stages**, 4,316.0 s | **31.59%** |

**So the serial tail RISES, 24.1% to 31.6%.** It does not fall. That is the direction a reader has
to take away: parallelising the mesh stages made the whole mesh 1.77x faster (7,625.5 -> 4,316.0 s)
and left the merge and the per-region checkMesh almost untouched, so what is left of the clock is
MORE serial than before, not less. Which is the ordinary arithmetic of Amdahl and is the reason the
merge is still on the lever list.

### Why the 16.4% was a third mixed denominator

8,311.8 s is not a mesh time. It is every key the engine recorded, and **3,995.8 s of it are stages
the 7,625.5 s denominator does not contain at all**:

| key in 743e489f and not in the delivered 26 | seconds |
|---|---|
| `review_aids` | 2,574.7 |
| `bodyfit_measure` | 1,360.2 |
| `boundary_index.solid` | 32.0 |
| `boundary_index.fluid` | 28.9 |
| `coupled_case` | 0.0 |
| | **3,995.8** |

Those are the post-mesh passes - the review surface, the wall and width measurement, the boundary
index, the solver case - and the delivered run's `report.seconds` has no key for any of them. So
1,363.6 / 8,311.8 divides a MESH numerator by a mesh-plus-review denominator, which is the same
shape of error as the two it was written to correct. Mesh over mesh it is 1,363.6 / 4,316.0.

### And it should never have been marked UNMEASURED

The previous version of this section said "the 16.4% end I did not re-derive here" and
"743e489f's priced breakdown is not on this laptop". It is on this laptop, at
`/home/rehaan/cust/743/bodyfit_report.json`, and it was one line away:

```python
sec = json.load(open("/home/rehaan/cust/743/bodyfit_report.json"))["seconds"]
# 32 keys, sum 8311.8; reconstructParMesh.{fluid,solid} + checkMesh.{fluid,solid} = 1363.6
# mesh-only denominator = 8311.8 - (review_aids + bodyfit_measure + boundary_index.* + coupled_case)
```

Calling a figure unmeasured when the file that settles it is on disk is its own defect: it leaves a
wrong number standing with a label that says nobody has to act on it. The composition question the
old text raised is also answered by that file - `checkMesh` is still SERIAL per region in 743e489f
(284.4 s fluid + 289.9 s solid) and `reconstructParMesh` is split per region (393.7 + 395.6), so
the AFTER is four stages and not one.

### The arithmetic, so the next reader can check it without the files

Delivered run, 26 keys summing to 7,625.5 s: `reconstructParMesh` 1,028.3, `splitMeshRegions`
903.6, `zones` 598.2, `checkMesh.fluid` 401.9, `checkMesh.solid` 405.2. So 3,337.2 / 7,625.5 =
43.76% and 1,835.4 / 7,625.5 = 24.07%. `splitMeshRegions` and `zones` went under mpirun, so
counting them in the BEFORE and not in the AFTER prices the parallelisation twice, which is what
made 43.8% the wrong end.

743e489f, 32 keys summing to 8,311.8 s, of which the 27 mesh stages sum to 4,316.0 s:
`snappyHexMesh` 1,227.5, `refine8` 540.9, `reconstructParMesh.solid` 395.6,
`reconstructParMesh.fluid` 393.7, `redistributePar` 389.0, `checkMesh.solid` 289.9,
`checkMesh.fluid` 284.4, `splitMeshRegions` 69.3, `zones` 43.0, and eighteen smaller keys. So
1,363.6 / 4,316.0 = 31.59% and 1,363.6 / 8,311.8 = 16.41%.

**The rule this section is here to enforce: write the denominator next to the ratio, every time.**
Three of the four shares above are arithmetically correct and only two of them answer the question
"how much of the mesh is still serial".
