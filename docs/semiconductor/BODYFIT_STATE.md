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


## The rank count changes the delivered point file, 14 Dec

I had told the user the rank count does not change the delivered mesh. It changes the POINTS.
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

**A delivered mesh at 12 ranks carries duplicate points today.** 12 is the binding cap
(`determinism.SNAPPY_HARD_MAX_RANKS`, whose value is the user's and is untouched here), the chain
merges per region after the split, and at 12 ranks this arm's fluid carries 7 coincident pairs and
its solid 3. At arm A's scale the faces touching them are 3 internal, 2 on `domain_box` and 26 on
`fluid_to_solid` - the conjugate interface - so the patch a reviewer looks at has a slit in it
where two faces that meet geometrically share no point label.

**checkMesh does not see it.** Run on the 12-rank merged fluid region it reads `points: 71526` and
`Point usage OK.`, and its verdict on that mesh is about skewness. So the quality gate cannot
refuse this and has never mentioned it. Nothing downstream of the solver cares - finite volume
reads faces, and every face's geometry is computed from its own point list - but the delivered
artifact is not reproducible across rank counts, and anything that rebuilds a surface from point
indices (`render/exact_surface`, the boundary index) sees the seam.

Not fixed here, and the cheapest fix is not obvious: `-mergeTol` is refuted, so it would be a
point-merge pass of our own (`mergeOrSplitBaffles`/`stitchMesh` do faces, not stray points) or
delivering decomposed, which is already on the lever list for other reasons.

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

## The serial tail did not fall from 43.8% to 16.4%

Also not in this repository, also said: "the serial tail fell from 43.8% to 16.4%". The two ends
are different numerators over different denominators.

| | stages counted | seconds | denominator | share |
|---|---|---|---|---|
| the 43.8% | merge + split + zones + checkMesh | 3,337.2 | the delivered run's 26-stage sum, 7,625.5 s | 43.8% |
| like for like | merge + checkMesh, the two that are STILL serial | 1,835.4 | the same 7,625.5 s | **24.1%** |
| the 16.4% | reconstructParMesh + checkMesh, both regions | 1,363.6 | job 743e489f's priced engine, 8,311.8 s | 16.4% |

`splitMeshRegions` and `zones` went under mpirun, so counting them in the BEFORE and not in the
AFTER prices the parallelisation twice. Against the same stage sum the two that stayed serial were
24.1%, so the fall is **24.1% to 16.4%** and not 43.8% to 16.4%.

Every second in the 43.8% row is read straight out of the delivered run's own `result.json` -
`report.seconds` has 26 keys summing to 7,625.5 s, with `reconstructParMesh` 1,028.3,
`splitMeshRegions` 903.6, `zones` 598.2 and `checkMesh.fluid` 401.9 + `checkMesh.solid` 405.2 -
so 3,337.2/7,625.5 = 43.76% and 1,835.4/7,625.5 = 24.07% are arithmetic on recorded numbers.

**The 16.4% end I did not re-derive here**, and it should be checked before it is quoted again:
743e489f's priced breakdown is not on this laptop, and `native` records that `checkMesh` now runs
decomposed too (51 s -> 10 s at 8 ranks on the shrunken chain), which would leave the merge alone
as the serial stage rather than merge + checkMesh. So the composition of the AFTER number is
open - what is settled is that the BEFORE number was 43.8% of a denominator that the AFTER number
does not share, and that like for like the BEFORE is 24.1%. Every absolute second above
reproduces; only the ratios were wrong.
