# Corintis: the account, their part, and what we still do not know

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.

Every other document in this folder is about our mesh. This one is about them. Written because
their side of the engagement existed only scattered through a 4,758 line devlog, which is no use
to anyone picking this up.

Each fact below is marked by where it comes from. **(them)** is something they told us or that is
in a file they sent. **(measured)** is something we measured off their files ourselves.
**(published)** is from their own public work, found in research, not from them directly. The
distinction matters because we have twice treated our own number as theirs.

This is an internal engineering document, like everything else in this folder. Nothing here is
written to be sent anywhere.

## Who they are

EPFL spinout. They build branching microchannel cold plates for semiconductor cooling: the
coolant path is a topology-optimised tree rather than a set of parallel channels, so flow splits
and recombines many times across the plate. **(published)**

They design with a 2.5D depth-averaged two-layer FEM model on linear triangles, assuming a
parabolic out-of-plane profile. They say in their own methods that a full 3D model of the network
"would involve tens of millions of degrees of freedom, making the simulation computationally
expensive, and the optimization unfeasible". Published error for that class of model against full
3D is 7.27 to 24.8% on Nusselt and 12.6 to 16.3% on inlet velocity. **(published)**

That last paragraph is the commercial position in one line: they cannot currently simulate the
part they designed. We can.

## Their part

`PlateAndChip.step`, sent August 2025. 6 plate solids and 19 chip solids, pinned to our rebuilt
domain by a 0.005% volume match. **(them, then measured)**

| | | |
|---|---|---|
| plate extent in x | 177.500 mm | measured |
| channel width | 100.04 um, core CV 0.89% | measured |
| fin width | 101.25 um | measured |
| channel+fin pitch | 201.263 um, core CV 0.46% | measured |
| channel depth | 1500.0 um, constant | measured |
| named port solids | `Inlet:1` and `Outlet:1` | them |
| chip power map | every `powerDissipation` in the FILE is zero, all 44 of them | them |

Their published optimised designs carry channel widths from 90 to 371 um, so the uniform array we
measured is probably one region of a family, not the whole design space. **(published)**

Worth knowing: the array is uniform to half a percent. That is what makes the fix in
[MESH_QUANTISATION.md](MESH_QUANTISATION.md) free, and it may not hold on their next part.

## The six readings they asked for by name

This is the spec the work was built against, in their words. **(them)**

> the mesh count, quality metrics to know if the mesh is of good quality, number of boundary
> layers in the fluid, min and max cell sizes, cell types and count per type, highlight of
> poor-quality cells

| # | what they asked | where our answer is | state |
|---|---|---|---|
| 1 | mesh count | viewer and [COUPLED_MESH_DELIVERY.md](COUPLED_MESH_DELIVERY.md) | measured |
| 2 | quality metrics | [MESH_QUALITY_ASSESSMENT.md](MESH_QUALITY_ASSESSMENT.md) | measured, but see the bar below |
| 3 | boundary layers in the fluid | zero. **The reason we recorded was wrong, see below** | needs restating |
| 4 | min and max cell sizes | viewer | measured |
| 5 | cell types and count per type | viewer | measured |
| 6 | highlight of poor-quality cells | viewer, `POOR_CELLS` is its own part kind | measured, clickable |

All six render in a browser. Three of them had been measured on every run and displayed on none
until late October, because `render/mesh_facts` keeps an allow-list and a metric left off it never
reaches a reader however faithfully it was measured.

On reading 6: their plate had **28,132 poor cells, 27,932 of them in the metal**. A count without
a location says there is a problem without saying where, so the cells are written out as sets and
drawn flat and hot, at full resolution. **(measured)**

## Three things we have recorded that are wrong

**Reading 3, boundary layers.** We recorded zero, by construction, on the grounds that a prism
layer inserted on one side of a conformal interface leaves every face without its partner. **That
reasoning is refuted.** Measured on 6 November: `snappyHexMesh` run as a pure layer adder on the
split fluid region adds graded layers and the interface face count does not move, because layers
shrink the interior and insert cells rather than moving the extrusion base.
`MESH_QUALITY_ASSESSMENT` section 5 says "cfMesh cannot put them there", which is true about
cfMesh and the wrong conclusion to draw. Where reading 3 actually stands: zero in the mesh we
built, achievable on it without a remesh, and deliberately not done yet because doing it alone
makes the integrated heat number worse.

**The quality bar.** We have written "zero faces over 50 degrees out of 47.7M". Our own delivery
note puts the bar at 70, and our measured max is 51.46, so there is at least one face over 50. We
were overstating a number to ourselves. Separately, the shipped `meshQualityDict` has
`minVol 1e-13` against the 1.8e-15 a 22 um cell produces, so any `checkMesh -meshQuality` report
built with the shipped dict flagged all 47.7M faces as failing and is worthless.

**The 700M ceiling is Rehaan's, not theirs.** DEVLOG line 3982 says so plainly: "inside Rehaan's
700M ceiling". I have twice written it up as the customer's constraint, including in the brief I
gave the research sweep, which then produced a recommendation built on that premise. If Corintis
have never stated a cell ceiling, the premise was mine. **Worth Rehaan confirming, because it is
load-bearing in the sweep's conclusions.**

Our real ceiling is about 600 to 650M on this image regardless: at a measured 3.02 faces per cell,
2^31 faces is roughly 711M cells, so the 32-bit face label is the binding limit. **(measured)**

## What the earlier documents in this folder do not reflect

All three findings below postdate the delivery note and the quality assessment, so anything built
from those two alone is out of date.

- The channel quantisation defect. The grid rounds every 100 um channel to 88, 110 or 132 um, so
  two channels the CAD made identical come out exactly (5/4)^3 = 1.953x apart on flow. On a part whose purpose is
  controlling flow split, this is the finding that matters most.
- The measured error budget: chip-to-coolant dT about 1.4% low, Nusselt about 4% high, pressure
  drop about 10% low, staircase wetted area 7.8% high overall and 11.6% on the channels.
- That boundary layers are reachable on the mesh as built, and why they are not the first move.

## What they required, 30 November 2026 **(them)**

A call. Everything in this section is theirs, not ours. It supersedes what this folder assumed.

| | Requirement |
|---|---|
| Walls | **Body-fitted.** Unqualified, no tolerance offered |
| Resolution | **12 to 15 cells across a channel.** Her words: "4 isn't enough to solve thermal boundary layers, 12-15 is needed" |
| Structure | Plate and chip meshed **separately**, and **conformal** at their interface |
| Scope | **The whole plate.** Not a representative section |
| Deliverable | **Mesh only.** They build the case |
| Acceptance | **A conjugate case converges.** That is the whole bar |
| Validation data | **None, and none coming.** They would not share any |
| Mesher, solver, file format | They would not say, and said it does not matter to us |
| Deadline | Next week, soft. "However much is possible is due" |

Answered on the same call, closing items 1 to 5 of the list below:

- **Conjugate**, not conduction. (closes 1)
- **`port_a` is the OUTLET and `port_b` the INLET**, from them, not by exclusion. (closes 6)
- The ECXML's 25 heat sources are the **operating case**. **CORRECTED 30 Nov: their FOOTPRINTS
  are, and their WATTS are not in the file.** Measured: all **44** `<powerDissipation>` elements
  read exactly 0, `powerDissipation` is the only power-bearing field, and the file's root `<name>`
  is `dfsi_units W_m2`, which reads as a companion DFSI power map in W/m2 that we do not have. So
  item 5 below is NOT closed, and it blocks Phase 3. See `ECXML_CHIP.md` section 4.

  This is NOT the same situation as the voids: the voids ARE declared in the file and our reader
  dropped one of them. The powers are genuinely absent.
- **Laminar.**
- **Layer count is ours to choose.**
- There are supposed to be **fills for the two voids in the chip stack, in the ECXML itself**. She
  knew 70 um and 50 um by heart. So the gap is our reader's, not their file's.

### The number that caused this, and it was ours

We told her **4 cells across a passage**, quoting the 11 Nov delivery. The part has two passage
scales and 4 is the worse one:

| Passage | Width **(measured)** | Cells across, as delivered |
|---|---|---|
| Broad: serpentine and manifold | 2.11 mm | **12** |
| Thin: fin channels | 100.601 um (median) | **3.9988** (median; 3.51% of channels at only 3) |

Our own product rule is `engines/passage.py: PASSAGE_CELLS_ACROSS = 13`, which sits inside her
12-15. The conjugate engine ignores it, sizes from `CELLS_ACROSS_BY_FIDELITY` (4 to 8), and
reports the shortfall **ungated**. So we quoted a customer a number our own product would have
refused. See `BODY_FITTED_PLAN.md`.

### What this costs

cfMesh cannot produce a body-fitted wall at any setting - its walls are a cut-cell staircase by
construction.

**CORRECTION, 30 Nov.** The 92.84% figure that used to stand here reproduces on no sidecar and
nothing in `src/` or `devtools/` computes it. Measured on `sidecar/deliver`, patch
`fluid_to_solid`, 16,619,777 faces: **98.9574%** within half a degree of an axis. cbox8 98.9607%,
cbox2b 98.2675%.

**And the angle is the wrong metric anyway.** In the fin band the delivered cfMesh wall is
**100.0000%** within half a degree over 11,900,872 faces, while **the CAD itself is 90.17%**,
because the channel sidewalls genuinely ARE axis-parallel. So a perfect body-fitted mesh scores
about 90 and a pure staircase scores 100: the test is inverted and would pass the mesh it exists
to reject.

The honest evidence of the staircase is POSITION, not angle **(measured)**:

| | Channel width, measured on the DELIVERED index 30 Nov |
|---|---|
| CAD | 100.63 um, unimodal, CV 0.89% |
| Delivered cfMesh | **92.57% at 100.6 um**, 5.17% at 125.8, 2.26% at 75.4 |
| New route | 100.65 um, unimodal, CV 0.44% |

**CORRECTED 30 Nov.** The trimodal 88 / 110 / 132 figure belongs to a **22.0035 um** cell and was
fixed before delivery - see `MESH_QUANTISATION.md` and `ROUTE_TO_FINAL_MESH.md`. The delivered cell
is 25.1578 um and **100.63 / 25.1578 = 4.0000 exactly**, so its lattice is commensurate and 92.6% of
channels are right. The 7.4% that land a cell off differ by 4.6x in conductance from each other.

**So the route change rests on RESOLUTION and nothing else**: 3.9988 cells across against the 12 to
15 they asked for. Which is what they said. See `PHASE_1_1_SNAPPY.md` and
`/home/rehaan/af/CORRECTIONS.md`.

So the route
changes, not the settings. Work moved to branch `rehaan/body-fitted`.

## What is still unknown

Inputs the mesh and any solve depend on, which nothing in our files settles. Carried from
[MESH_PLAN.md](MESH_PLAN.md):

1. ~~Conduction or conjugate.~~ **ANSWERED 30 Nov: conjugate. (them)**
2. Flow rate and coolant composition. **Still open** - asked on 30 Nov and not answered;
   they did not discuss it. Laminar is confirmed, the rate is not.
3. ~~Which solver.~~ **ANSWERED 30 Nov: they would not say, and said it does not matter.**
4. Where the chip bonds to the plate, and in what orientation.
5. ~~Whether a chip power map exists.~~ **ANSWERED 30 Nov: the 25 sources ARE the operating
   case (them).** Every `powerDissipation` in the file reads exactly 0, and that is THE FILE and
   not our reader: all 44 elements carry 0, `powerDissipation` is the only power-bearing field,
   and the root carries `dfsi_units W_m2`. This line used to blame our reader and it was wrong -
   it contradicted the measurement in the ECXML section above.

Added since:

6. **Which port is the inlet.** Their STEP names two solids `Inlet:1` and `Outlet:1`, and we
   established by exclusion that our `port_a` is at `Outlet:1` and `port_b` at `Inlet:1`. The
   patches are named `port_a` and `port_b` and were deliberately not renamed, because a solid
   called `Inlet` is a designer's label on a fitting and not a flow boundary condition, so
   renaming would turn their unverified label into one we assert. The mapping is recorded in the
   delivery note.
7. **Which quantity the mesh is for.** It changes which mesh is right. For junction temperature we
   are within about 1.4% today. For pressure drop we are about 10% low. For per-channel flow
   split, the quantisation defect dominates everything else.
8. **The thermal boundary condition.** The four candidates span Nusselt 2.907 to 7.214 for this
   aspect ratio, a factor of 2.5, which is larger than every mesh error above put together. Any
   Nusselt number recorded anywhere has to name its BC or it means nothing.

Their published work mentions a 150 mbar pressure drop constraint. **(published, not from them)**
A single straight 100.76 x 1500.0 um channel 55 mm long would need 1.94 bar at 1 m/s, so the real
per-channel path must be a few millimetres, which is consistent with a branching tree. Do not
record the 150 mbar as a requirement they gave us; we read it in a paper.

## Where everything is

| | |
|---|---|
| their CAD and the clean STL set | `~/clean_stl` on the laptop, and archived into `dev-rehaan` |
| the mesh we built, 413.27M cells | `cbox2`, archived; the live box is deleted |
| what makes the viewer work without the mesh | the boundary index sidecar, about 3 GB, `~/corintis_view/sidecar` |
| the newest surviving plate | `ws_shell`, 270.5M cells. The 328M plate does not exist |
| full history | [DEVLOG.md](DEVLOG.md), chronological, later entries correct earlier ones |

## Reading order for someone new

1. This document.
2. [COUPLED_MESH_DELIVERY.md](COUPLED_MESH_DELIVERY.md), what the mesh is and what was checked.
3. [MESH_QUALITY_ASSESSMENT.md](MESH_QUALITY_ASSESSMENT.md), how good it is. Note its section 5
   conclusion is marked superseded.
4. [MESH_QUANTISATION.md](MESH_QUANTISATION.md), the defect found afterwards, and the free fix.
5. The last entry of [DEVLOG.md](DEVLOG.md) for the plan that came out of all of it.
