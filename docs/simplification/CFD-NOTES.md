# CAD simplification - CFD notes (phase P4)

Branch `raymond/cad-simplification`. Design: `docs/superpowers/specs/2026-11-19-cad-simplification-design.md`
(phase P4). Written in the devlog's style for the main session to fold into `DEVLOG.md`: what was run,
what it measured, what failed. Every number below was read from a `result.json` on `dev-raymond-cfd`;
the commands that produced them are listed with each part.

## Where it stands

| | |
|---|---|
| Phase | P4 ground truth: one feature removed at a time, mesh and solve both, compare against a measured noise floor |
| Harness | `devtools/simplify/cfd_harness.py` (imports `harness.py` for read/recognise/remove; edits none of the FEA files) |
| Flow cases | EXTERNAL (part in a box tunnel) and INTERNAL (the through-passage of the part) both run end to end |
| Physics | steady incompressible `simpleFoam` (SIMPLEC), laminar, 4 parts (2 external, 2 internal), 99 of 99 counted solves converged (plus 3 pilots); k-omega SST started and stopped unconverged |
| Mesher | `snappyHexMesh`, castellated + snap, no prism layers, curvature-driven refinement (`resolveFeatureAngle 20`) plus explicit feature edges |
| Toolchain | the repo's mesh image, OpenFOAM v2412, `us-central1-docker.pkg.dev/hexera-dev/mesh/mesh@sha256:02756d09ddc2...` (newest on 2026-11-19), pulled by the VM's service account without trouble |
| VM | `dev-raymond-cfd`, n2-standard-16, us-central1-a, 200 GB pd-balanced, Ubuntu 24.04 |

## Compute

- `devtools/simplify/cfd_startup.sh` is the startup script: docker.io, the mesh image pinned by digest
  and tagged `hexera-mesh:cfd`, a uv venv at `/opt/bench/venv` with `cadquery-ocp==7.9.3.1.1` (the
  bench's OCP pin) for the geometry side, and `bench_startup.sh`'s 45-minute idle watchdog, widened to
  count a running container or an OpenFOAM process as busy. The image login uses the metadata-server
  token (`docker login -u oauth2accesstoken`), so no gcloud on the VM is needed.
- Labels `app=hexera, deployment-id=dev-raymond, component=simplify-cfd, managed-by=hand`.
- Geometry (OCP: recognise, defeature, tessellate, build the internal fluid) runs on the host venv;
  every OpenFOAM step runs in a container, one per case: `docker run --name cfd-<run>-<case>
  --cpuset-cpus=<core>`, killed by name on timeout (`timeout docker run` would not stop it). Each stage
  runs under `/usr/bin/time -v`, which the image lacks; the host's binary is bind-mounted read-only and
  works in the jammy container.
- Code and parts reach it by `gcloud compute scp` into `~/bench/{code,corpus}`.
- Results stay on the VM's disk (`~/bench/results/<run>/`, 6.7 GB with the case directories); every
  `result.json` quoted here is also copied to `../corpus/results/cfd/<run>.json` (outside the repo,
  beside the FEA results). `mf3.json` is the INVALID first manifold run kept as the record of the
  boundary-face defect; `mf3i.json` is the valid one. The VM is left STOPPED.

```bash
gcloud compute instances start dev-raymond-cfd --zone us-central1-a --project hexera-dev
gcloud compute ssh dev-raymond-cfd --zone us-central1-a --project hexera-dev
cd ~/bench && /opt/bench/venv/bin/python -I code/cfd_harness.py corpus/ftc09.stp --out results/ftc09 \
    --re 500 --aoa 8 --levels 2,4 --jobs 14 --core-offset 3
/opt/bench/venv/bin/python -I code/cfd_harness.py --report results/ftc09/result.json   # the tables below
gcloud compute instances stop dev-raymond-cfd --zone us-central1-a --project hexera-dev
```

## The harness

Per part:

1. **Recognise**: `harness.recognise` (holes, torus and part-cylinder blends) plus a CFD-side
   addition, **freeform blends**: connected B-spline faces whose smallest principal radius of curvature
   is under 3% of the diagonal. The synthetic tees' junction fillets are B-splines, invisible to
   `harness.recognise`, and the bore-side one is the only flow-relevant feature on the part.
2. **Remove** each feature alone with `harness.remove` (so the "unchanged shape" refusal applies). A
   whole simplified part can be added as one more variant with `--extra name=file.step` (used for the
   corpus's `__simplified.step` packages).
3. **Flow case, BCs on exact faces.**
   - EXTERNAL: a blockMesh box fixed by the ORIGINAL part's bounding box (0.6 diagonal upstream, 1.5
     downstream, 0.5 each side) - identical for every variant and every jittered mesh, so inlet,
     outlet and the four slip sides are the same planes in every run. Inlet fixed velocity, outlet
     fixed pressure, part no-slip. Flow along the part's longest axis, lift along its shortest; `--aoa`
     turns the part about its middle axis. QoIs: drag, lift and side force (the `forces` function
     object on the part patch), pressure drop = area-average p on the inlet minus the outlet's.
   - INTERNAL: fluid = (part's bounding box) minus part, keeping the solids that do not reach a box
     corner. The openings are the fluid's own planar faces on the box planes - exact B-rep faces,
     written as separate STL solids, which snappy keeps as patches. The largest opening is the inlet
     (fixed velocity), the others are outlets at p = 0. QoIs: pressure drop inlet to outlet, the
     mass-flow split between outlets (absolute change of the fraction), the wall force.
   - DRY features (internal): a feature whose faces lie further than 1e-6 x diagonal from the fluid
     cannot change it and is not solved.
4. **Mesh**: STL at a fixed tessellation (chordal 2e-4 x diagonal, 0.15 rad) for every variant;
   background cell h0 = L / `--base`; `refinementSurfaces` level (lmin lmax) with `resolveFeatureAngle
   20` (a cell is refined toward lmax while the surface normal turns by more than 20 degrees inside
   it, so a small radius costs cells); feature edges (`surfaceFeatureExtract`, 150 degrees) at lmax; a
   distance band at lmin around the part; no layers. `checkMesh` gives the cell count.
5. **Solve**: `simpleFoam`, SIMPLEC, `linearUpwind` for U, limited-corrected 0.33 laplacian. Stated
   tolerance: initial residuals p < 1e-5 and U < 1e-6 (`residualControl`), at most 3000 iterations; a
   run that stopped on the tolerance is CONVERGED. Each row also records how much each QoI moved over
   its last 10% of iterations (all laminar runs: under 0.04% of the QoI).
6. **Noise floor**: the original at h0 x (0.96, 0.98, 1.02, 1.04) - the divisions are re-rounded, the
   box stays put - and the floor of a QoI is max - min over those plus the original, relative to the
   median (lift and side force relative to drag, a split as an absolute fraction). A change is bold in
   the tables when its magnitude is above that floor.

Per row: cells saved, mesh and solve seconds, iterations and convergence, and every QoI's change.

**Timing is not a cost metric here, cells are.** 14 single-core cases at once on 8 physical cores:
the ftc09 original took 87 s to mesh and 235 s to solve when it shared the VM with two other cases,
and 155 s / 575 s inside the 14-wide run; identical meshes in the same run spread 291-684 s of solve.
The same lesson as the FEA bench.

**Same mesh, same answer.** The original run alone (pilot) and inside the 14-wide run gave bit-identical
QoIs: snappy and simpleFoam are deterministic, so a change between two variants is the geometry plus
how the mesher responded to it, never run-to-run scatter.

## 2026-11-19 - nist_ftc_09, external, laminar

The NIST part is a **3.04 mm plate**, 190.5 x 279.4 mm (diagonal 338 mm), with 29 through holes and
their countersinks and pocket-corner blends. Scaled to metres; flow along the 279 mm axis, Re 500 on
the diagonal (U = 1 m/s, nu = 6.76e-4), the plate turned **8 degrees** about its 190 mm axis so it
carries lift and so a through hole connects a pressure side to a suction side. Re 100 at 0 degrees
was the first pilot: a plate edge-on to a viscous flow gives the holes nothing to do. h0 = diagonal /
14 = 24.2 mm, levels 2-4 (6.0 mm to 1.5 mm at the wall).

```bash
python -I code/cfd_harness.py corpus/ftc09.stp --out results/ftc09 --re 500 --aoa 8 --levels 2,4 --jobs 14 --core-offset 3
```

Original: **244,144 cells, mesh 87 s, solve 235 s, 201 iterations, converged** (p 9.8e-8, Ux 9.5e-7),
peak RSS 386 MB meshing, 393 MB solving (isolated pilot; 155 s / 575 s inside the 14-wide run).
59 features recognised, 12 refused by `remove()` (11 "left the shape unchanged", as in the FEA run),
47 solved. **All 52 runs converged**, 194-202 iterations. Wall time of the whole part: 52 min.

| noise floor (5 meshes, 217k-249k cells) | |
|---|---|
| drag | 0.176% |
| lift / drag | 0.298% |
| pressure drop | 0.289% |
| side force / drag | 0.004% (the side force is ~6e-4 of the drag: a near-zero QoI has a near-zero floor) |

Mesh convergence of the original, lmax 4 -> 5 (pilot, 244k -> 850k cells, 3.5x, solve 235 s -> 3277 s
when sharing the box): drag +0.16%, lift +0.42%, pressure drop +0.15%. The discretisation error at the
working mesh is the same size as the jitter floor.

Above the floor:

| feature | r mm | cells saved | drag | lift / drag | dp |
|---|---|---|---|---|---|
| `hole13` (the largest hole) | 9.52 | -0.05% (costs cells) | +0.054% | **+0.81%** | +0.002% |
| `blend42` (concave pocket corner) | 6.35 | -0.06% | -0.053% | **+0.34%** | -0.095% |
| `blend46` | 6.35 | -0.04% | +0.009% | +0.19% (below) | -0.003% |
| everything else (44 rows) | 0.4-4.6 | -0.01% to +0.03% | under 0.04% | under 0.07% | under 0.05% |

(Nine rows show a bold side-force change of 0.004-0.011% of drag. Each removes one of a mirror pair of
features and so breaks the part's symmetry; it is real and of no consequence, and it shows why a
threshold has to be an absolute budget, not "above the floor" of a QoI that is zero by symmetry.)

What this says:

- **Filling the 19 mm hole raises lift by 0.8% of drag** - the only clear finding. Physical: at 8
  degrees the hole bleeds flow from the pressure to the suction side; filled, the plate holds more
  pressure difference. Drag and pressure drop do not see it.
- **Removing a feature saved no cells on this part** (largest saving 0.03%; hole13 and the 6.35 mm
  blends ADD 0.04-0.06%). At lmax 4 the cell is 1.5 mm, half the plate thickness: every face of a 3 mm
  plate already sits at lmax because a cell that holds both faces of the plate sees its normal turn by
  180 degrees: 173k of the 244k cells (71%) are at level 4, in the original and with `hole13`
  filled alike. The thickness, not the features, sets the cost. Same lesson as FEA's `hole13` (+18.8%
  cells): cost is not monotone in "simpler", and on a thin part it is not attributable to features at
  all.
- Every hole moves drag and pressure drop by under 0.05% and lift by under 0.07% of drag, a fifth of
  the floor; the small holes (r 2 mm) move nothing at 1e-5. For this part and flow, the defeaturing
  answer is "everything is free to remove, and removing it buys nothing".

## 2026-11-19 - heatsink_8f_tips, external, laminar

`corpus/synthetic/heatsink/heatsink_8f_tips.step`: 120 x 80 mm base 6 mm thick, eight 3 mm fins 30 mm
tall along the 120 mm axis, r 2 concave fin-root fillets, r 1 convex fin-tip rounds, a 1 mm base chamfer,
four 3.4 mm mounting holes. Flow along the fins (x), Re 500 on the diagonal (148.6 mm), lift along the
fin height (z), no incidence. h0 = 12.4 mm, levels 3-4 (1.55 mm, 0.77 mm: 4 cells across a fin, 6 across
a 5 mm fin gap). The part is mirror-symmetric in y, so one feature of each mirror pair was run, plus
three mirrors as a check (`hole2`, `blend5`, `blend7`); 36 recognised (4 holes, 16 root fillets, 16 tip
rounds; the base chamfer is not recognised), 21 run, plus the corpus's `__simplified.step` package.

```bash
python -I code/cfd_harness.py corpus/heatsink_8f_tips.step --out results/hs8 --re 500 --base 12 --levels 3,4 \
    --jobs 10 --core-offset 6 --features hole0,hole1,hole2,blend4,...,blend34 --extra simplified=corpus/heatsink_8f_tips__simplified.step
```

Original: **476,009 cells (82% at level 4), mesh 440 s, solve 1331 s, 248 iterations, converged**, peak
RSS 783 MB meshing, 721 MB solving - with 10-16 cases on the box; not measured alone. **All 27 runs
converged** (237-258 iterations). Wall time of the part: 65 min on 10 cores.

| noise floor (5 meshes, 441k-541k cells) | |
|---|---|
| drag | 0.259% |
| lift / drag | 0.321% |
| pressure drop | 0.417% |

| | cells saved | drag | lift / drag | dp |
|---|---|---|---|---|
| 4 mounting holes (r 1.7), each | +0.08 to +0.09% | +0.002% | +0.003% | +0.002% |
| 8 fin-root fillets (r 2, concave), each | -0.10 to +1.34% | +0.001 to +0.006% | under 0.01% | under 0.01% |
| 9 fin-tip rounds (r 1, convex), each | -0.40 to +0.52% | +0.003 to +0.059% | under 0.05% | +0.005 to +0.077% |
| **package** (all of the above + base chamfer) | **-0.88% (costs cells)** | **+1.26%** | -0.11% | **+1.43%** |

What this says:

- **No single feature is above the floor; the package is, at 5x it.** Sharp fin tips (tip rounds
  removed) raise drag by up to 0.06% each, the other features by under 0.01%. Sixteen tip rounds at
  ~0.04% plus the rest add up to ~0.7%, against 1.26% for the package: the remainder is the base chamfer
  (no single-feature row; `recognise` has no chamfers) and interaction. **Per-feature verdicts do not
  certify a package**: the spec's error ledger ("errors from independent features roughly add") is
  right in direction and has to be checked by a T3 run of the package, as here.
- **And it buys nothing**: the package mesh is 0.88% LARGER. A sharp tip edge is refined to lmax along
  its length like the round it replaced; the root fillets' curvature is already resolved by the fin and
  base at lmax. Single removals scatter -0.4% to +1.3% in cells for the same reason - the castellation
  re-decides near the edit.
- The mirror check: `hole0`/`hole2` agree on drag, lift and dp to the printed 0.001% and flip the sign
  of the side force, as mirror images should; `blend4`/`blend5` (root fillets) agree to 0.002% of drag;
  `blend6`/`blend7` (tip rounds) to 0.001% on drag and dp, side force again flipped.

## 2026-11-19 - tee_dn50_4b, internal, laminar

`corpus/synthetic/tee/tee_dn50_4b.step`: flanged near-equal tee, run bore r 26, branch bore r 24, 4
bolt holes per flange, r 8 outer junction fillet, r 4 bore-junction round (the one the corpus marks
flow-relevant), r 4 flange-root fillets. Re 100 on the inlet's hydraulic diameter (52 mm), inlet the
run's -x end, outlets the run's +x end and the branch, both at p = 0.

Recognition and removal, 19 features: 12 bolt holes, 3 flange-root fillets and the outer junction fillet
(`fblend17`, freeform) are **DRY** - 6 mm or more from the fluid - and are not solved. The two bores are
recognised as holes and `remove()` refuses them ("left the shape unchanged"; good - filling the bore is
not a simplification). **The bore-junction round (`fblend18`, freeform, convex) is recognised but
`BRepAlgoAPI_Defeaturing` cannot remove it** ("left the shape unchanged"), so it was measured through the
corpus's `tee_dn50_4b__simplified.step` (every listed feature removed; on the fluid side that is exactly
the bore round, the rest being dry): fluid volume -0.024%.

The DRY test is on the faces, not on the rebuilt fluid: removing a flange-root fillet moved the
recomputed fluid volume by 6e-8 although no wetted face changed (boolean round-off), so "volume
unchanged" would have sent two dry features to the solver.

```bash
python -I code/cfd_harness.py corpus/tee_dn50_4b.step --mode internal --out results/tee2 --re 100 --base 8 \
    --levels 2,4 --noise 0.94,0.96,0.98,1.02,1.04,1.06 --extra simplified=corpus/tee_dn50_4b__simplified.step
```

| mesh | original cells | mesh s | solve s / it | floor dp | floor split | package: cells saved | dp | split to the run outlet |
|---|---|---|---|---|---|---|---|---|
| levels 1-3 (`results/tee`, 4 jitters) | 46,294 | 80 | 72 / 102 | 3.84% | 0.26% | 5.26% | +1.09% | **+0.71%** |
| levels 2-4 (`results/tee2`, 6 jitters) | 154,157 | 279 | 340 / 145 | 1.43% | 0.10% | 2.43% | +1.06% | **+0.72%** |

All 14 runs converged (81-146 iterations). Mass balance closes to 1e-9.

What this says:

- **Removing the 4 mm bore-junction round sends 0.72% more of the flow down the run** (0.7476 -> 0.7548
  of the inlet flow), 7x the split's floor on the finer mesh and the same on both meshes. Pressure
  drop +1.06%, below the 1.43% floor - not a finding, though it repeats on both meshes too.
- The package saves 2.4% of the cells (5.3% on the coarse mesh): a convex round at the junction is
  refined to lmax by curvature; the sharp edge left behind is refined too, but along a shorter line.
- **The floor is set by one coarse realisation per mesh level**: on the fine mesh the jitters x1.04 and
  x1.06 gave 132-134k cells instead of 150-167k (snappy's levels are integers, so a few percent of h0
  can drop a whole band of the bore a level), and x1.06 alone moved dp by 1.2%. Without it the dp
  spread is 0.17%. Max - min is the honest floor for "a different mesh"; it is also a reminder that a
  jitter can land on a different refinement regime.
- The 16 dry features are free for the flow QoIs by construction, which is the spec's "wetted vs dry"
  idea working: 16 of 19 candidates settled by a distance query, no solve.

## 2026-11-19 - manifold_3port, internal, laminar

`corpus/synthetic/manifold/manifold_3port.step`: drilled block 120 x 60 x 50 mm, a 12 mm gallery from
the -x face, three 8 mm ports to the top and one side port, 0.6 mm-deep thread grooves (3 per port)
and 0.8 mm port-mouth chamfers on the wetted side, 1.5 mm block-edge chamfers and four counterbored
mounting holes on the dry side. Re 100 on the gallery bore (12 mm); inlet the gallery, four outlets at
p = 0.

Feature by feature it gives nothing: 8 candidates (mounting holes, counterbores) are DRY, and the 29
others are bores, groove roots and lands that `recognise` calls holes and whose removal closes a port.
So it was measured as the corpus's `__simplified.step` package (grooves, mouth chamfers, edge chamfers,
mounting holes removed; on the fluid side: grooves and mouth chamfers, fluid volume -1.31%).

The first run compared two different problems (the mouth chamfers ARE the openings; see the failures
table: dp -51%). Run again with `--inset 1.2`: the openings are cut 1.2 mm inside the block, past the
0.8 mm chamfers and short of the first groove (2.0 mm down), so they are identical exact planes in
both variants (opening area change 0.0 on all five):

```bash
python -I code/cfd_harness.py corpus/manifold_3port.step --mode internal --out results/mf3i --re 100 --base 8 \
    --levels 1,3 --inset 1.2 --features none --extra simplified=corpus/manifold_3port__simplified.step
```

Original 199,065 cells, mesh 236 s, solve 195 s / 101 iterations, converged; all 6 runs converged
(101-107 iterations).

| | floor (5 meshes, 184k-213k cells) | package |
|---|---|---|
| cells saved | | **48.1%** (199k -> 103k) |
| mesh / solve s | | 141 / 92 vs 236 / 195 |
| pressure drop | 0.75% | **-0.90%** |
| split to the side port | 0.071 pp | **+0.22 pp** |
| splits to the three top ports | 0.02-0.09 pp | -0.08, -0.07, -0.08 pp (two above their floors) |
| wall force | 0.59% | -0.64% |

What this says: **the threads are half the mesh** - 12 grooves 1 mm wide and 0.6 mm deep, refined to
lmax by curvature - and removing them (with the mouth chamfers) moves the pressure drop by 0.9% and the
flow split by at most 0.2 percentage points. Above the floor, so a measurement, and the first case in
these runs where a simplification buys real cost (half the cells, half the solve) for an error near a
1% budget. Where the cost lives decides everything: here it is on the wetted surface, in features far
smaller than the flow's length scale.

## 2026-11-19 - k-omega SST: started, not converged, stopped

`--turbulence kOmegaSST` writes k, omega (1% inlet intensity, mixing length 0.07 L) and nut with wall
functions (`kqRWallFunction`, `omegaWallFunction`, `nutUSpaldingWallFunction`; no layers, so y+ is
whatever the castellated wall gives). Run on ftc09 at Re 1e6, 8 degrees, the same 244k-cell mesh: the
original, four jitters and six features (`hole1, hole13, hole17, blend29, blend44, blend49`).

```bash
python -I code/cfd_harness.py corpus/ftc09.stp --out results/ftc09_sst --re 1e6 --aoa 8 --levels 2,4 \
    --turbulence kOmegaSST --iters 2000 --jobs 6 --core-offset 0 --features hole1,hole13,hole17,blend29,blend44,blend49
```

Stopped after 36-152 iterations per case: 3.5-6.6 s per iteration with the heat sink sharing the box
(vs 1.2 s laminar alone), initial residuals still p 5e-4 to 1e-2 and k ~1e-3, and the original's drag
still moving 3% between iteration 25 and 100 (lift/drag ~4 at this Re, vs 0.86 laminar). At that rate
the 1e-5 tolerance is hours per case, if it is reached at all on a mesh without layers. **No SST
result is reported.** To do it properly: prism layers (snappy `addLayers`) sized for the wall
treatment, `decomposePar` over 4-8 cores per case, and a convergence rule on QoI drift rather than
residuals - and a turbulent noise floor measured first, because it will be larger than the laminar
one.

## What failed, and the defects found on the way

| | what happened | state |
|---|---|---|
| `BRepAlgoAPI_Defeaturing` on freeform blends | the tee's bore-junction round (`fblend18`, the flow-relevant feature) is refused: "left the shape unchanged". ftc09: 11 of 30 blends refused, as in FEA | open. Measured through the corpus's `__simplified.step` package instead (`--extra`) |
| chamfers, bosses, logos | `harness.recognise` has none of them; the heat sink's base chamfer and the Ahmed body's stilts and badge are invisible to the harness | open (FEA has the same gap). Only the `__simplified` package covers them |
| k-omega SST | not converged in 36-152 iterations, stopped (section above) | open |
| tee jitter x1.04 / x1.06 | landed on a coarser refinement regime (132k vs 150-167k cells) and dominates the dp floor | kept in the floor - it is a real mesh of the same problem |
| outlet BC regex | `"(outlet1|outlet2)"` declared before the wall's `"part.*"`: OpenFOAM tries regex keys last-declared first, so the outlets got the wall's zeroGradient p and every internal run died "Unable to set reference cell for field p" | fixed: outlets written by exact name |
| SIGFPE banner | "Floating point exception trapping enabled (FOAM_SIGFPE)" is printed by every solver at start; matching on "Floating point exception" marked converged runs as diverged | fixed: a run fails on `FOAM FATAL`, a `sigFpe::sigHandler` stack, a nan residual, or no `End` |
| `forces` patches | `patches (("part.*"))` - a list inside a list - killed the first heat-sink and SST launches at iteration 0 | fixed |
| DRY by volume | boolean round-off moved a dry feature's rebuilt fluid volume by 6e-8 | fixed: DRY is a face-to-fluid distance test |
| `pkill -f <pattern>` over `gcloud compute ssh --command` | matched the ssh command's own command line and killed the session twice | worked around: find the PID, then kill it in a second call |
| `timeout docker run` | (known) does not stop the container | every case is `--name`d and `docker kill`ed on timeout |
| a feature ON an opening | `manifold_3port`'s package removes the port-mouth chamfers, which ARE the inlet and outlet faces: inlet area -22%, outlets -31%, so at fixed inlet velocity the flow rate fell and dp "changed" -51%, drag -55% - two different problems compared | fixed twice: a variant whose opening areas differ is refused ("an opening (a boundary-condition face) changed area"), and `--inset` cuts the openings on exact planes inside the straight bore, past the chamfers (FEA's trimmed ends, again) |
| openings named by face order | variants' openings could be numbered differently from the original's, which would have put the inlet BC on an outlet | fixed: named by plane, then centroid |
| exterior-air test by bbox corner | took `manifold_3port`'s passage (three openings meeting at a block corner) for the outside air | fixed: the outside air reaches all six box planes, a passage fewer; the largest passage is kept (a through bolt hole is a passage of its own) |
| plane tolerance 1e-6 x diagonal | `Bnd_Box` pads by the shape tolerance, 1e-7 m whatever the part's size; on the 142 mm manifold no opening was found | fixed: 1e-5 x diagonal |
| thread grooves | `recognise` sees each groove root and land as a coaxial concave cylinder - a "hole" - and removing one closes the port ("openings changed": 29 of the 37 manifold candidates, bores and groove pieces alike). A groove is root + two flanks | open; measured only inside the package |

## 2026-11-19 - a first T1 for holes: the pressure across the hole, from the original's solve

`devtools/simplify/cfd_t1.py results/ftc09`: from the ORIGINAL's converged solution only, probe p on
each hole's axis just outside both mouths (OpenFOAM `probes` via `postProcess -latestTime -fields '(p)'`
in the mesh image; ~1 min for all 29 holes) and form eta = |p_a - p_b| x pi r^2 - the normal force a cap
over the hole would carry - relative to the drag. Compared with what T3 (the harness) measured for the
same 29 holes:

| | |
|---|---|
| Spearman(eta, \|T3 lift/drag\|) | **0.76** (n = 29) |
| Spearman(eta, \|T3 drag\|) | 0.60 |
| T1 top 3 | `hole13`, `hole2`, `hole3` |
| T3 above the floor | `hole13` only - T1 ranks it first |
| magnitude | eta(`hole13`) = 0.17% of drag vs T3 +0.81%: uncalibrated, it ranks only |

The big hole has the SMALLEST pressure difference across it (0.033 vs 0.07-0.29 for the 6 mm holes,
kinematic Pa): it already passes enough flow to equalise. Its eta leads on area alone. A cap force
measured on the solution that the hole has already relieved under-predicts what filling it does, which
is why the constant is off by 5x; a version that reads the flux through the hole as well would be the
next step. Holes only: a blend has no "across", and needs the surface-sensitivity screen below.

## What this says, across the parts

- **The noise floor is ~0.2-0.3% for global external QoIs** (drag, pressure drop) on a 250k-500k cell
  laminar snappy mesh, and ~0.1% absolute for an internal flow split; a single coarse realisation can
  lift a floor to 1-4%. That is 5-10x the FEA bench's global floor (0.02-0.06% compliance with BCs on
  exact faces): castellation re-decides which cells are cut when h0 moves 2%, where a tet mesh only moves
  its nodes. Any accept threshold for CFD must sit above ~0.5% on global QoIs, or the mesh must be
  frozen away from the feature (below).
- **Same background mesh, same answer**: two runs of one STL are bit-identical, and on the
  mirror-symmetric heat sink, mirror-image removals agree to 0.002% of drag - a paired comparison on
  one background mesh is ~100x more repeatable than the jitter floor. But the two meshes still differ
  near the edit, and whether that local difference is below 0.002% in general is not shown by a mirror
  pair (it sees the same local re-meshing twice). Until the frozen-mesh floor of "Next" is measured, the
  jitter floor is what a change must beat.
- **Cells saved were ~zero on every external part** (ftc09 <= 0.03%; the heat sink -0.4% to +1.3% per
  feature and -0.88% for its whole package - many removals cost cells), 2.4% on the tee, and **48% on the manifold**, whose cost is its thread grooves. With
  curvature-driven castellation a small feature costs cells only if it is the thing forcing lmax; on a thin plate the thickness already does, on a heat sink the fin gaps
  and fin edges do. The cost attribution the spec asks for (cells near the feature above what its
  surroundings already need) has to come first, or CFD defeaturing will "simplify" for nothing.
- **What did move the answers**: the heat sink's whole package (drag +1.3%, no single feature above
  the floor), a 19 mm through hole at incidence (lift, 0.8% of drag), a 6.35 mm
  concave pocket blend (lift, 0.34%), a 4 mm bore-junction round (flow split, 0.72 percentage points)
  and the manifold's threads and mouth chamfers (dp -0.9%, split 0.2 pp). The three single features
  are ones the flow goes through or turns around; the two packages are many small features whose
  effects add up. No single small hole in a wall the flow runs along moved anything.

## Recommendation: the CFD tiers

**T0 / DRY (free, exact)**: for internal flow, a feature whose faces are further than a tolerance from
the fluid cannot change any flow QoI. The face-to-fluid distance settled 16 of 19 tee candidates with
no solve. For external flow every face is wetted, so T0 there is the geometric check only.

**Cost gate (one mesh, before any solve)**: mesh the original once, and attribute cells to a feature as
those inside its padded box at a refinement level above what the surrounding surface gets with the
feature gone (snappy's per-level counts are in its log; a cell-to-face map would make it exact). On
ftc09 this would have said "nothing to save" for all 47 features before 52 solves.

**T1 (one solve, ranks)**: the **adjoint surface sensitivity** of each QoI. OpenFOAM v2412 (the image's
version) ships `adjointOptimisationFoam`; its `libadjointOptimisation.so` in the image carries the
objectives `objectiveForce`, `objectivePtLosses` and `objectiveFlowRatePartition` (drag/lift, pressure
loss, flow split - exactly these QoIs) and the sensitivities `sensitivitySurface`,
`sensitivitySurfacePoints` and `sensitivityShapeESI` (checked with `strings` on the library; not yet run); one primal plus one adjoint solve per QoI gives dJ/dn on every wall face. A
removal is a known normal displacement field between the original and simplified surfaces (the signed
distance between their STLs), so dJ ~ integral(S_n dn dA) per feature, for all features from one pair
of solves. Two cautions from these runs: (1) filling a THROUGH hole is a topology change, which the
shape derivative does not cover - for holes use the measured screen above (pressure across the hole,
Spearman 0.76 against T3 on ftc09, ranking the only real finding first; next: add the flux through the
hole) or a topological derivative; (2) like the FEA T1, its constant must be calibrated against T3
before it can accept anything. Run it on the ORIGINAL (where the feature still is), since a feature
the simplified solution never saw has no sensitivity there.

**T2 (local, certifies local QoIs)**: a sub-domain around the feature, cut from the fluid and driven by
the GLOBAL simplified solution: velocity mapped onto the cut faces where flow enters, pressure where it
leaves (`mapFields` or `timeVaryingMappedFixedValue`), solved with and without the feature on the
same frozen background mesh (snapping only the feature region differs), so the jitter floor drops out
of the comparison. The Saint-Venant check becomes a **flux check**: mass and momentum flux through each
cut face, with vs without the feature; if they differ, the box grows. Unlike FEA the box must be
asymmetric - a few feature sizes upstream and across, several downstream - because a wake carries the
disturbance downstream instead of letting it decay. For internal flow the natural T2 piece is the
junction or fitting itself with a few diameters of pipe each side and the global outlet pressures on
its cuts: the tee's flow split is decided there. For scale: the 46k-cell tee meshed and solved in 2.5
min on one core with 14 other cases on the box; the 244k-cell ftc09 global took 5.4 min nearly alone
and 12 min inside the 14-wide run.

**T3** is this harness, as it is for FEA.

## Next

1. Cost gate first (cells per level near each feature, from the mesher's own output), and stop solving
   features it says are free.
2. Freeze the background mesh for the original/variant pair (same blockMesh, same castellation outside
   the feature's padded box) and measure the floor THAT gives - it should be far below the jitter floor,
   and is the floor a T2 comparison actually faces.
3. Adjoint T1 on ftc09 and the tee: does dJ rank `hole13`, `blend42` and the bore round first?
4. A removal path for freeform blends (`BRepAlgoAPI_Defeaturing` refuses the tee's bore round), and
   chamfer/boss recognition, before the CFD corpus can be run feature by feature rather than by package.
5. SST with layers, parallel per case, and a QoI-drift convergence rule - then a turbulent floor.
6. More internal parts: `manifold_3port` (thread grooves and port-mouth chamfers on the wetted surface)
   is the obvious next one.

## 2026-12-12 - the cost gate as a mode of this harness: `--mesh-only`

CFD simplification starts from where the cells are. `--mesh-only` meshes the original, the noise runs and every
single-feature removal exactly as a full run does (same placement, background box and snappy dictionary) and stops after
checkMesh: per feature, the cells its removal saves, and per run snappy's last "Cells per refinement level" table
(`cells_per_level`), with no flow solved. A feature whose removal saves cells inside the cell count's own jitter (the
noise runs) is not worth a flow check; the first corpus run decides which feature kinds are. Checked by `--prepare-only`
on nist_ftc_09 (cases written, the solve left out of Allrun) and by `--reread` over fake logs (summary and report);
the meshing itself waits for the CFD VM (gcloud login lapsed, 12 Dec).

## 2026-12-12 - the cost gate on 8 parts: where the cells are, and what removing features does to them

`--mesh-only` on `dev-raymond-cfd` (the commands: `cost.sh`, `cost2.sh`, `cost3.sh` in the session scratchpad; every
number below read from a `result.json`). External parts at Re 500, base 12, surface levels 3-4; the manifold internal as
before (inset 1.2, Re 100, base 8, levels 1-3). Mesh only: no flow was solved, so nothing here says a removal is SAFE -
only what it costs or saves.

**One feature at a time, feature edges at the surface level (4).** Almost nothing: on ftc09, hpr2, hs19 and the Ahmed
body no removal saves 0.05% and many add cells; ctc05's best is a 19 mm hole at 0.5% (34 of 61 save exactly nothing);
the 8-fin heat sink's best 1.3%. The exception is sk08: each of its 4 holes saves 3.7-4.6%. The manifold's threads,
removed together (its `__simplified` package), save **48.1%**; its other 37 features are dry and cost nothing.

**Feature edges two levels above the surface (6), as the product's sizing allows (`recommend_refinement`: feature level
up to surface + 2).** The mesh is 4x larger and levels 5-6 hold 71-73% of the cells: the feature edges are where the cells
go. One at a time, ftc09's best saves 2.1% (25 of 47 over 0.5%), ctc05's 1.2%, sk08's holes 5.9-6.5% each.

**Every feature that came off alone, removed together (`--package`).**

| part | features | at level 4 | at level 6 | volume |
|---|---|---|---|---|
| sk08 | 4 holes | -15.8% cells | **-24.9%** | +11.4% |
| ftc09 | 47 (holes and blends) | -0.3% | **-23.4%** | +3.0% |
| ctc05 | 61 | -0.7% | -4.6% | +0.4% |
| hpr2 | 16 holes | +0.1% | **+13.0%** | +1.1% |
| hs19 | 70 blends (0.25 mm) | -0.1% | **+14.2%** | +0.3% |
| heatsink_8f_tips | 36 blends | +1.3% | **+62.8%** | -0.7% |

**What it says.**
- *Removing features can make a CFD mesh much LARGER.* A round has no sharp edge; take it off and the part has one, which
  snappy refines at the feature level (`surfaceFeatureExtract includedAngle 150` and the eMesh edges at level 6): the heat
  sink's 36 fin fillets, removed, cost 63% more cells. A hole's removal takes its edges away instead (sk08, ftc09). hpr2's
  holes go the wrong way too, not yet understood.
- *So CFD simplification needs the gate per part, not a rule per kind:* mesh the package once, with the settings the run
  will use, and keep it only if it saves cells. At the surface-level settings the same packages move by under 1.5%
  (except sk08), so the gate must use the real feature level.
- *Where it pays, it pays a lot:* a quarter of the cells on sk08 and ftc09, half on the manifold's threads. At the
  customer's ~350M cells a quarter is ~90M.
- Nothing above is a flow result. A package that saves cells still needs the flow check (T2 of the recommendation) before
  it may be kept; the hole at incidence and the pocket blend that moved ftc09's lift (2026-11-19) are in its package.

## 2026-12-12 - the two packages that save a quarter of the cells, solved

`flow4.sh`: the original, the package and two jittered meshes (the noise floor), laminar simpleFoam at Re 500, feature
edges at level 6, all converged (213-256 iterations).

| part | cells saved | drag | lift / drag | side / drag | dp | floor (drag, dp) |
|---|---|---|---|---|---|---|
| ftc09, 47 features | 23.4% | -0.079% | -0.009% | -0.004% | -0.088% | 0.063%, 0.094% |
| sk08, 4 holes (+11.4% volume) | 24.9% | **-2.191%** | +0.000% | **-1.740%** | **-3.715%** | 0.153%, 0.073% |

- **ftc09 is what CFD simplification should be:** a quarter of the cells gone, every flow quantity within 0.1% - drag just
  above its 0.063% floor, the rest at or under theirs.
- **sk08 is what it must refuse:** the same quarter, and drag and pressure drop move 2-4%, 15-50x their floors. Its four
  holes are a ninth of the part's volume; the flow goes through them.
- So the cost gate alone is not enough and the flow check is not optional: the same saving can be free or wrong. The two
  together - mesh the package (keep it only if it saves cells), then compare the flow on the original and the package
  (keep it only if every quantity moves less than the budget) - would have kept ftc09's and refused sk08's.
- Solve time for each 500k-700k-cell pair: 12-18 min per solve on one core, beside the meshing (6-15 min).

## 2026-12-14 - into the product: the plan, and the first measurement

The FEA simplification saves no CFD cells (DEVLOG 14 Dec: 156 bench parts, wall cells at 350M -0.04% / +0.01%) - it
removes what stiffness allows and keeps the smallest feature, the one snappy's refinement follows. CFD runs are kept
out of it at the run's start (`application/pipeline_run.py`: any purpose but `structural` drops the tick); snappy runs
remotely (Cloud Run mesh job or a GCE VM - the worker has no OpenFOAM), its levels from `recommend_refinement` under the
run's budget (`CELL_HARD_LIMIT`, 8M by default), the feature level up to surface + 2.

**The slices** (owner, 12 Dec: a cost gate, then a flow check; 0.5% on every flow quantity):

1. *Does a small gate mesh predict the run's?* (below, running). If a package's relative cell change at a small
   budget, rendered by the product's own `render_snappy_case`, matches the change at the run's budget, the gate is two
   small meshes; if not, the package is meshed at the run's own settings.
2. *Shadow in the product*: on a CFD run (`CAD_SIMPLIFY_CFD=shadow`, personal environments only), the package is built
   (recognise, the eligibility rules less the FEA load case's, fastener seats kept), meshed with the run's dictionaries
   AFTER the run's own mesh - nobody waits - and the cells it would save recorded beside the run. Nothing is promoted.
3. *The flow check* on the bench: the original/package pair solved on a coarser check mesh, shown to agree with the
   pair at the delivery mesh (owner, 12 Dec) before it may decide anything.
4. *Live*: the gate and the flow check before the run's mesh; the package's mesh delivered only when it saves cells
   and every flow quantity moves less than 0.5%.

**Slice 1, the measurement** (`devtools/simplify/cfd_gate.py`: the product's analysis, refinement, surface preparation
and `render_snappy_case` for an STL at a chosen budget, external box 2 L / 5 L / 2 L; run as the product's mesh runner
runs it - blockMesh, surfaceFeatureExtract, snappyHexMesh in parallel, checkMesh - in `hexera-mesh:cfd` on
`dev-raymond-cfd`). Seven of the 12 Dec cost-gate pairs (`__orig` and `__all`), at 0.5M, 2M and 8M.

First results: a part planned at the cells that seal it is meshed the SAME at 0.5M and 2M - holeplate_r2 1,077,088 ->
814,525 (-24.4%) and holeplate_r4 1,191,815 -> 814,525 (-31.7%) at both; SK08 grows with the budget (its package
665,104 at 0.5M, 1,366,956 at 2M), its 0.5M pair 1,065,122 -> 665,104 (-37.6%). The rendered plans show how a package
saves: its smallest feature is larger, so its feature level is lower (SK08 6 -> 4, the hole plates 6 -> 5).

**The package in the product** (`cad/simplify/cfd_package.build_package`): every candidate the rules let through - slot
ends, occupied holes, fastener seats, reviewer keeps and features across solids stay; the FEA check's test-load zones,
inside-corner rule and 5% volume cap do not apply (the volume change is recorded for the flow check) - removed
together, the smallest first (snappy's feature level follows the smallest feature), up to
`CAD_SIMPLIFY_CFD_MAX_FEATURES` (200), on `CAD_SIMPLIFY_CFD_REMOVE_S` (300 s), each kernel call in a child stopped after
`CAD_SIMPLIFY_CFD_CALL_S` (3 s) plus 0.25 s per face it removes, a stopped call counted as a failed removal. nist_ftc_06:
22 removed in 6 s, its 20 fastener seats kept.

**What the kernel cannot do.** pedal_driven_pump (an assembly, 899 candidates): nothing comes off. Its smallest features
are 0.19 mm rounds on a dozen small solids; OpenCASCADE's defeaturing takes 52-64 s to FAIL on one (measured
in-process), and on its other small solids 3-10 s a call, mostly failing. The cap stops a call early, a solid whose
removal failed is not tried again on its copies moved without turning (`simplify._copy_key` - pedal's are turned, so
it does not help there), and the clock still runs out. On real assemblies the CFD package is bounded by what
BRepAlgoAPI_Defeaturing can remove, not by the gate.

**Slice 1, phase 1 (0.5M and 2M, every pair meshed; 14 Dec).** Cells by checkMesh, the product's dictionaries:

| part | orig 0.5M | package 0.5M | saved | orig 2M | package 2M | saved |
|---|---|---|---|---|---|---|
| SK08 | 1,065,122 | 665,104 | 37.6% | 2,452,002 | 1,366,956 | 44.3% |
| lbracket_b | 992,617 | 685,934 | 30.9% | 2,071,046 | 1,314,403 | 36.5% |
| holeplate_r4 | 1,191,815 | 814,525 | 31.7% | 1,191,815 | 814,525 | 31.7% |
| holeplate_r2 | 1,077,088 | 814,525 | 24.4% | 1,077,088 | 814,525 | 24.4% |
| nist_ctc_04 | 980,009 | 764,143 | 22.0% | 2,199,601 | 1,831,446 | 16.7% |
| nist_ftc_07 | 1,222,022 | 1,070,071 | 12.4% | 3,169,929 | 2,910,765 | 8.2% |
| nist_ctc_05 | 1,321,789 | 1,244,898 | 5.8% | 1,326,339 | 1,249,385 | 5.8% |

The small mesh gives the sign every time, the same ranking but for one swap, and the size within 7 points (SK08 and
the L bracket save more at 2M, the NIST parts less). For a gate - does the package save cells, and about how many - the
0.5M pair agrees with the 2M pair on all seven. A part planned at the cells that seal it meshes the same at either.
Each 0.5M mesh took 18-55 min on two cores; the 8M phase is running (SK08's package already the same at 8M as at 2M,
1,366,970 against 1,366,956: a package saturates at its own size).

**Slice 1, answered (8M phase in, 14 Dec).** Cells saved by the package, the product's own dictionaries:

| part | 0.5M | 2M | 8M |
|---|---|---|---|
| SK08 | 37.6% | 44.3% | 45.0% |
| lbracket_b | 30.9% | 36.5% | 37.5% |
| holeplate_r4 | 31.7% | 31.7% | 31.5% |
| holeplate_r2 | 24.4% | 24.4% | 24.3% |
| nist_ctc_04 | 22.0% | 16.7% | 16.9% |
| nist_ftc_07 | 12.4% | 8.2% | 8.2% |
| nist_ctc_05 | 5.8% | 5.8% | 5.8% |

**2M is 8M to within a point on all seven** - these parts mesh to about 2.5M cells even when 8M is allowed (the budget
is a ceiling: a part is planned at what its features need), and **0.5M has the sign and the ranking, within 7 points.**
On 8 cores the 8M meshes took 2-11 min; on 2 cores the 0.5M took 18-55. So the gate need not mesh the run's budget: a
pair at a modest budget gives the cell saving of these parts, and a 0.5M pair says which way and roughly how far. Open:
a part whose own mesh is far larger (the customer's 350M) - whether its saving at 2M holds at its size is not shown
here.

## 2026-12-14 - the flow check on a coarser mesh: the same verdict at a quarter of the time

The owner's condition (12 Dec): the flow check may solve the original/package pair on a coarser check mesh only once the
bench shows it agrees with the pair at the delivery mesh. The 12 Dec pairs (level 6: sk08 refused, ftc09 accepted)
again one level coarser (c5: surface 2-3, feature 5) and two (c4: surface 2, feature 4), the same harness, Re 500,
the noise runs at each:

| part | check mesh | cells | solve | drag | side/drag | dp | worst | at 0.5% |
|---|---|---|---|---|---|---|---|---|
| sk08 | L6 | 684,607 | 1028 s | -2.191% | -1.740% | -3.715% | 3.715% | refuse |
| sk08 | c5 | 313,497 | 283 s | -2.219% | -1.853% | -3.728% | 3.728% | refuse |
| sk08 | c4 | 117,790 | 113 s | -2.352% | -1.779% | -3.908% | 3.908% | refuse |
| ftc09 | L6 | 638,287 | 1085 s | -0.079% | -0.004% | -0.088% | 0.088% | accept |
| ftc09 | c5 | 247,935 | 250 s | -0.112% | -0.002% | -0.105% | 0.112% | accept |
| ftc09 | c4 | 100,489 | 87 s | +0.283% | -0.002% | +0.349% | 0.349% | accept |

**One level coarser reads the fine change to within 0.03 percentage points**, in a quarter of the solve; two levels
keep the verdict in a tenth, but read ftc09's change four times too large (and drag with the wrong sign, inside a 0.11%
floor) - closer to the budget, so more refusals, never a false accept here. Two parts are not a rule: running
ctc05 (external) and the manifold and tee (internal; the manifold's threads save 48% of cells and moved dp 0.9% on
19 Nov) fine against one level coarser.

**Three more parts, fine against one level coarser** (ctc05 external at L6 / c5; the manifold and the tee internal at
levels 1-3 / 1-2, Re 100, their `__simplified` packages):

| part | flow | fine: worst change (floor) | verdict | coarse: worst change (floor) | verdict |
|---|---|---|---|---|---|
| ctc05 | external | dp -0.048% (0.148%) | accept | lift/drag -0.099% (0.128%) | accept |
| tee_dn50_4b | internal | dp +1.103% (0.655%), split 0.725 pp | refuse | dp +1.186% (0.822%), split 0.767 pp | refuse |
| manifold_3port | internal | dp -0.903% (0.545%) | refuse | dp **+3.180%** (0.810%) | refuse |

**Five of five verdicts agree**, sk08 and ftc09 included; the numbers agree closely on the external parts and the tee,
and not on the manifold (its threads, resolved at the fine levels and not at the coarse, turn dp from -0.9% to +3.2%).
Two consequences for the product:

- **An internal flow cannot be ACCEPTED at 0.5% on these meshes**: its noise floor on dp is 0.55-0.82%, the budget's
  size or more, so a change under 0.5% is not distinguishable from the mesh's own jitter. It can be refused. Pairing the
  original and the package on one frozen background mesh ("Next", item 2) is what would let it accept.
- **The coarse mesh misreads the cells saved** (the manifold: 15% coarse, 48% fine; ctc05 2.8% / 4.6%), so the gate
  meshes with the run's own dictionaries and the coarse mesh is for the flow quantities only - which is how slice 1 set
  it.

Solve times, one core: external c5 250-361 s against 923-1085 s fine; internal 9-31 s against 19-120 s.

## 2026-12-14 - MESH-LEVEL simplification: half the cells, inside the budget

The other kind (owner, 14 Dec: build both): the geometry left as it is, and snappy told not to refine down to the
smallest features - the run's strategy asks for a feature level one or two below the one the product recommends
(`render_snappy_case` honours a strategy's `feature_level` downwards, never under the surface level; nothing else
changes). The same three external parts, surface levels 3-4, the original meshed at feature level 6 (the reference)
and at 5 and 4, the standard test flow (laminar, Re 500), each part along its own flow axis:

| part | feature level | cells | saved | drag | lift/drag | side/drag | at 0.5% |
|---|---|---|---|---|---|---|---|
| sk08 | 6 | 684,607 | - | - | - | - | - |
| sk08 | 5 | 338,182 | 50.6% | -0.477% | +0.000% | +0.153% | accept |
| sk08 | 4 | 177,667 | 74.0% | -0.289% | -0.000% | +0.176% | accept |
| ftc09 | 6 | 638,287 | - | - | - | - | - |
| ftc09 | 5 | 285,935 | 55.2% | -0.267% | +0.020% | +0.003% | accept |
| ftc09 | 4 | 157,824 | 75.3% | **-1.056%** | +0.011% | +0.004% | refuse |
| ctc05 | 6 | 643,123 | - | - | - | - | - |
| ctc05 | 5 | 299,693 | 53.4% | -0.118% | +0.017% | -0.003% | accept |
| ctc05 | 4 | 152,600 | 76.3% | -0.382% | -0.014% | -0.006% | accept |

**One level down halves the mesh and keeps every flow quantity inside 0.5% on all three** - against 5-25% for the B-rep
packages, sk08's refused at 3.7%. Two levels saves three quarters and ftc09's drag moves 1.06%: the check, not a rule,
decides how far. It needs no kernel (it never touches the geometry), so it applies to any input - an assembly whose
rounds OpenCASCADE cannot remove (pedal_driven_pump), threads, an STL upload.

What it is and is not: the change measured is the mesh's own (discretisation at feature level 6 against 5), under the
standard test flow; a customer's turbulent flow may be more sensitive to the wall's resolution near features than a
laminar Re 500 one. The check judges the candidate against the run's own reference mesh, so its verdict is about this
part's flow, not a rule about feature levels.

## 2026-12-15 - the shadow, live on dev-raymond

Deployed 007d47ec1 (`CAD_SIMPLIFY_CFD=shadow` on the raymond slug by the cad_simplify tick). Two external CFD runs
through the console (a solid body, flow around it along +x), each delivered its mesh; the run's end queued the shadow
on the geometry queue; it rendered the original and each candidate at 1M planned cells in one box (2.7 s and 7 s), one
c2d-standard-32 VM meshed and solved the cases one after another, each on all its ranks, the watch looked every two minutes (0.1 s each), and the
verdict was recorded and the VM deleted ten to twelve minutes after the run delivered.

| part | case | cells | saved | drag | verdict |
|---|---|---|---|---|---|
| SK08 | original (feature level 5) | 1,044,427 | - | - | meshed + solved in 202 s |
| SK08 | relax1 | 707,506 | 32.3% | +0.59% | refuse |
| SK08 | relax2 | 599,046 | 42.6% | +2.51% | refuse |
| SK08 | B-rep package | - | - | - | skipped: its four removable features are all screw seats |
| holeplate_r4 | original | 1,185,604 | - | - | meshed + solved in 229 s |
| holeplate_r4 | B-rep package (16 removed, volume +4.1%) | 815,749 | 31.2% | +0.79% | refuse |
| holeplate_r4 | relax1 | 880,961 | 25.7% | +0.05% | **keep** |
| holeplate_r4 | relax2 | 706,671 | 40.4% | +0.26% | **keep** |

Lift and side force moved under 0.01% of drag everywhere. What these say:

- **SK08's package is empty by the owner's rule**: hole0/2/3/4 are counterbored or countersunk seats (kept), slot_end1
  is not removable. The bench gate's 37.6% was its remove-everything variant, which ignores seats.
- **The reference is the product's own level, and the verdict depends on it**: SK08 one level down was -0.48% against
  the harness's level-6 reference (above), +0.59% against the product's level 5 here.
- **holeplate_r4's package is not the bench's, and the check saw the difference** (+0.79% live, +0.04% bench, meshes of
  the same size): the live package took the plate's twelve holes AND its four outline rounds, leaving a plain box (12
  triangles, 200 x 80 x 6 exactly); the bench's variant still had the rounds (268 triangles, 95,813 mm3). Same original
  surface, box and levels, so the rounds are the difference between the two.

So a second B-rep candidate, `holes`: the package with the rounds and chamfers kept (`cfd_package.SHAPING`,
`build_package(kinds=)`), made unless the whole package removed none of those, when it would be the same part. The check
judges each on its own; nothing assumes a hole is harmless.

**The holes candidate, live** (83567e140, holeplate_r4): 1,185,604 -> 811,578 cells, 31.5% saved, drag +0.031%: **keep**,
beside the whole package's +0.79%, refused, in the same check. The relaxed cases and SK08's two repeated their first
run's cells and verdicts exactly. SK08's `holes` is skipped as its package is: every hole is a seat.

**The mesh-level candidates on the bench** (the product's meshes at a 0.5M and a 2M plan, one core, the same flow check;
the worst of drag, lift/drag, side/drag against the original at the same plan; budget 0.5%):

| part | case | cells saved, 0.5M / 2M | worst change, 0.5M | worst change, 2M | same verdict |
|---|---|---|---|---|---|
| SK08 | relax1 | 33.0% / 31.1% | drag +0.63% | drag +1.05% | refuse, both |
| SK08 | relax2 | 43.8% / 41.7% | drag +2.36% | drag +1.55% | refuse, both |
| ctc04 | relax1 | 36.8% / 39.3% | lift +0.38% | lift +0.60% | **no: keep, then refuse** |
| ctc04 | relax2 | 50.0% / 51.8% | drag +1.37% | lift +0.68% | refuse, both |
| ctc05 | relax1 | 37.7% / 37.9% | drag +0.41% | drag +0.36% | keep, both |
| ctc05 | relax2 | 48.8% / 49.0% | lift -0.78% | lift -0.65% | refuse, both |
| ftc07 | relax1 | 26.9% / 25.6% | side +0.56% | not solved | - |
| ftc07 | relax2 | 37.3% / 35.1% | side +1.34% | not solved | - |
| holeplate_r4 | relax1 | 25.8% | drag +0.06% | the same mesh | - |
| holeplate_r4 | relax2 | 40.7% | drag +0.26% | the same mesh | - |

The bench at 0.5M and the live check at 1M agree to 0.15 points on SK08 and holeplate_r4, all four verdicts the same.
But ctc05's relaxed meshes and all of holeplate_r4's are the same at both plans, so only SK08 and ctc04 test the plan's
size: a change there moved by 0.2 to 0.8 points between the two, and one verdict of four turned. **A keep near the
budget belongs to the mesh size it was checked at**; live mode must not carry it to another size as settled.

**A solve that never converges** (found on the bench, 15 Dec): lbracket_b's product meshes ran to SIMPLE's 3,000-iteration
cap with the residuals flat (p ~1e-4, U ~1e-3 from iteration 250 on) - a bluff part's laminar wake at Re 500 settling
into an oscillation, not a steady state. Its last iteration's force is one instant of that oscillation. The check now
keeps the last ten of every hundredth iteration (`flow_check.TAIL_EVERY`/`TAIL_KEEP`), reads an unconverged solve's
force as their mean and half their range as how far it may be off, and widens each change by both cases' spread before
the budget judges it (`flow_check.uncertainty`). A converged solve is read at its last time, as before.

**lbracket_b live, and what an unsettled flow costs** (83567e140): original 2,107,112 cells, relax1 1,467,217 (30.4%
saved), relax2 1,209,047 (42.6%), every solve at the 3,000 cap unconverged. Drag changes +3.3% and +2.9%, but uncertain
by 5.8 and 7.7 points, lift by 14 and 20: refused, though nothing could have been kept against that original. The
verdict took 68 minutes, 30 of them the original's, where a settled part takes 10 to 12 - and five such cases would not
fit the check's two hours.

The bracket's force every 50 iterations (bench, 0.5M plan, the original to 1,950 and both relaxed cases to 3,000), drag
and half its range over a window:

| case | 550-1000 | 1050-1500 | 1500-1950 | 2050-2500 | 2550-3000 |
|---|---|---|---|---|---|
| original | 0.002558 +-6.5% | 0.002542 +-4.4% | 0.002528 +-3.1% | - | - |
| relax1 | 0.002558 +-3.8% | 0.002562 +-4.2% | 0.002545 +-1.6% | 0.002574 +-2.6% | 0.002591 +-5.2% |
| relax2 | 0.002616 +-1.9% | 0.002608 +-3.9% | 0.002596 +-2.6% | 0.002593 +-3.1% | 0.002614 +-2.9% |

Lift swings by 4% to 13% of the drag in every window. No window, early or late, comes near the 0.5% budget: iterating
on buys nothing. So:

- **The cap is 1,000** (`flow_check.ITERATIONS`), every solve that converged having done so within 542; the tail is the
  last ten of every fiftieth iteration (550 to 1,000).
- **The original is solved first** (`cfd_check_job`, the manifest's `reference`). If what its tail still moves is past
  the budget on its own (`flow_check.settled`), no candidate could be kept, so they are meshed for their cells and not
  solved, and their verdict is `undecided` - not a refusal, which would read as the candidate's fault.
- **No slower test flow for such a part.** Tried on the bench (below) and taken out: it would keep what the standard
  one refuses.

**A slower flow settles, and flatters the candidate** (bench, 15 Dec, 0.5M plan, the same meshes at Re 100 and 200).
All eighteen solves converged, lbracket_b's included, in 282 to 526 iterations. The worst change of drag, lift/drag and
side/drag against the original at the same speed:

| part | case | Re 100 | Re 200 | Re 500 | verdict at 200 / 500 |
|---|---|---|---|---|---|
| SK08 | relax1 | drag +0.16% | drag +0.23% | drag +0.63% | **keep / refuse** |
| SK08 | relax2 | drag +0.53% | drag +1.02% | drag +2.36% | refuse / refuse |
| ctc04 | relax1 | lift -0.09% | drag +0.12% | lift +0.38% | keep / keep (refused at 2M) |
| ctc04 | relax2 | drag +0.61% | drag +0.79% | drag +1.37% | refuse / refuse |
| lbracket_b | relax1 | drag +0.18% | drag +0.33% | does not settle | keep / - |
| lbracket_b | relax2 | drag +0.60% | drag +1.19% | does not settle | refuse / - |

Every worst change grows with the speed, by 1.7 to 3.3 times from 200 to 500 and by a different factor for each part, so a
budget scaled to the slower flow would be a guess. A keep at 200 is not a keep at 500; the bracket stays `undecided`.

**The same bracket on the new check** (b0c6725e2, live): judged in 18 minutes, where it had taken 68. The original
(2,107,112 cells) stopped at the 1,000 cap with its drag still moving by +-3.7% and its lift by +-8.2% of the drag, so
relax1 (30.4% saved) and relax2 (42.6%) were meshed, not solved, and are `undecided`.

**The check sent its meshes back** (found in the exchange bucket, 15 Dec): each case's `VTK/` export, the one a run's
reviewer slices, came home for nobody - 26 to 114 MB a case, 395 MB for ctc04's five - and stayed until the bucket's
two-day rule. It is now trimmed with the mesh: the next live check (5739e3ff8, ctc04) left nothing behind.

**ctc04 live, every candidate judged** (5739e3ff8, 1M plan; original 2,211,527 cells, settled in 408 iterations):

| case | cells saved | drag | lift/drag | side/drag | verdict |
|---|---|---|---|---|---|
| package (57 removed) | **-15.9%** | +0.55% | -0.46% | -0.01% | refuse |
| holes (22 removed) | 3.7% | +0.01% | +0.06% | -0.01% | **keep** |
| relax1 | 39.0% | +0.34% | +0.60% | -0.06% | refuse |
| relax2 | 52.1% | +0.55% | +0.72% | -0.10% | refuse |

- **The check's plan stays at 1M** (`CAD_SIMPLIFY_CFD_CHECK_CELLS`): relax1 reads +0.60% on lift here as at the bench's
  2M, and both refuse it; at 0.5M it read +0.38% and was kept.
- **The package costs cells**: taking the rounds off leaves sharp edges the mesher refines along. Its flow was solved all
  the same, for a candidate that could not be kept. A case that meshes to no fewer cells than the original is now not
  solved (`cfd_check_job`), and is refused on its cost.

**Six parts live in one batch** (625a6142b, 16 Dec; external, flow along +x, 1M plan, budget 0.5%). ctc04 repeated its
table above to the last digit, its package refused unsolved; nothing was left in the bucket by any check.

| part | original | package | holes | relax1 | relax2 | best kept |
|---|---|---|---|---|---|---|
| ahmed_25deg | 1,279,855 | -0.5%, not solved | none | 16.3%, lift +0.14%: keep | 22.5%, lift +0.37%: keep | 22.5% |
| ctc05 | 1,324,731 | 0.8%, lift +0.23%: keep | the kernel removed none | 37.2%, lift -0.66%: refuse | 48.9%, drag +0.68%: refuse | 0.8% |
| heatsink_8f_tips | 1,207,238 | -42.7%, not solved | 1.0%, +0.02%: keep | 27.5%, drag +0.28%: keep | 38.8%, drag +0.45%: keep | 38.8% |
| nema-17-bracket | 1,329,599 | 4.5% | same as package | 36.9% | 48.7% | undecided |
| KP08 housing | 2,047,914 | 2.1%, lift -0.28%: keep | 3.1%, lift -0.35%: keep | 41.8%, drag +0.38%: keep | 55.5%, drag +0.92%: refuse | 41.8% |

With the three others before it, nine parts have been through the live check: four save 22% to 42% inside the budget
(KP08 41.8%, holeplate_r4 40.4%, the heat sink 38.8%, the Ahmed body 22.5%), three next to nothing (ctc04, ctc05,
SK08), two are undecided (the L bracket and the NEMA bracket: wakes that do not settle). Relaxing the mesh is what
saves; removing features saves more than 5% on one part of the nine (holeplate_r4, whose holes set its cells) and adds
cells on three. All on one mesh each, which the next section takes back for three of them.

**The check's own noise is not small beside its budget.** ctc05's relax1 on the bench and live is the same candidate,
its share of cells saved within a point, and its change in lift reads -0.26% on the bench at 0.5M, -0.12% at 2M and
-0.66% live; the drag agrees (+0.41%, +0.35%, +0.43%). So a verdict near 0.5% may be where the mesh's cells fell and not
the candidate.

**Measured** (16 Dec, bench): ctc05, KP08, the heat sink and ctc04, the original and one and two levels relaxed, each on
three placements of the background grid (the box moved by 0, 1/3 and 2/3 of a background cell along every axis), 1M plan,
flow along +x; 36 cases, every one converged. Each candidate against the original on the same placement, the largest
change of the three quantities, with the live check's reading as a fourth:

| candidate | placement 0 | 1/3 | 2/3 | live | verdicts on one mesh | mean of the four (drag, lift) |
|---|---|---|---|---|---|---|
| ctc05 relax1 | 0.44 | 0.21 | 0.36 | 0.66 | 3 keep, 1 refuse | +0.36, -0.33: keep |
| ctc05 relax2 | 0.68 | 0.56 | 0.49 | 0.68 | 1 keep, 3 refuse | +0.60, -0.39: refuse |
| KP08 relax1 | 0.38 | 0.31 | 0.35 | 0.38 | 4 keep | +0.35, 0.00: keep |
| KP08 relax2 | 0.92 | 1.00 | 1.00 | 0.92 | 4 refuse | +0.96, -0.07: refuse |
| heat sink relax1 | 0.24 | 0.34 | 0.28 | 0.28 | 4 keep | +0.28, +0.17: keep |
| heat sink relax2 | 0.45 | 0.67 | 0.93 | 0.45 | 2 keep, 2 refuse | +0.62, +0.39: refuse |
| ctc04 relax1 | 0.52 | 0.16 | 0.16 | 0.60 | 2 keep, 2 refuse | +0.24, +0.34: keep |
| ctc04 relax2 | 0.57 | 0.49 | 0.55 | 0.72 | 1 keep, 3 refuse | +0.53, +0.51: refuse |

- **One standard deviation of a change from placement to placement is 0.13% in lift, 0.11% in drag and 0.05% in side
  force** (pooled over the eight). Five of the eight candidates got both verdicts.
- Setting a candidate beside the original on the SAME placement matters: on ctc05 and the heat sink, beside the original
  on another one the lift change varies three to five times as much.
- On the means one level is inside the budget on all four parts and two levels on none. Three live verdicts were the
  mesh's: ctc05 and ctc04 saved 37% and 39%, not 0.8% and 3.7%; the heat sink 27.5%, not 38.8%.

**So the check measures again where one mesh cannot tell** (`flow_check.verdict`, `cfd_check_job`). What is judged is the
mean over placements. A candidate is decided once its mean stands two standard errors clear of the budget on either side,
and otherwise measured on the next placement beside the original on the same one, three in all, when the mean alone
decides. At 0.13% one mesh keeps what reads under 0.24% and refuses what reads over 0.76%. Replayed over the readings
above, in every order of three out of the four, each candidate gets one verdict. These are the same readings the 0.13%
came from; parts outside the eight have yet to test it. A check that ends before it can tell says `undecided`. A further
placement is rendered with the first by the product's own code and travels as the two dictionaries that differ. The wall
(7200 s) is unchanged: a round is the original and whichever candidates are still open, so ctc04, the slowest so far at
some 20 minutes a round, should come to about an hour.

**Relaxing only the sheltered edges: estimated, not built** (16 Dec). Between one level (inside the budget on the four
parts measured) and two (outside on all four) lies relaxing by one everywhere and by two only where the flow is slow:
inside holes, pockets and slots. The share of each part's feature-edge length (edges turning more than 30 degrees) lying
deeper under its convex hull than 2% of its length:

| ctc05 | ctc03 | KP08 | SK08 | ctc04 | KFL08 | SHF08 | heat sink | holeplate_r4 | ahmed_25deg |
|---|---|---|---|---|---|---|---|---|---|
| 63% | 51% | 45% | 33% | 26% | 23% | 17% | 2% | 0% | 0% |

The whole second level is worth 11 to 14 points of the original's cells on the four parts, so if cells follow edge length
the sheltered share of it is worth some 7 points on ctc05, 6 on KP08, 3 on ctc04 and nothing on the heat sink - for a second
edge file in every case and one more candidate to solve. Not worth it before the candidates there are have proved out
live. (The hull does not see the gaps between fins as shelter; a better measure would move the heat sink, and not the
second level's ceiling.)

**The check that measures again, live** (e2c60d936, 16 Dec; external, flow along +x, 1M plan, budget 0.5%). The largest
of the three changes on each mesh, and the verdict on their mean:

| part | relax1 | on each mesh | relax2 | on each mesh | best kept | before, on one mesh |
|---|---|---|---|---|---|---|
| heatsink_8f_tips | 28.8%: keep | 0.29, 0.34 | 39.7%: refuse | 0.45, 0.53, 0.93 | 28.8% | 38.8% |
| ctc05 | 36.1%, lift -0.45%: keep | 0.66, 0.21, 0.48 | 49.8%: refuse | 0.68, 0.57, 0.67 | 36.1% | 0.8% |
| ctc04 | 39.9%, lift +0.31%: keep | 0.60, 0.16, 0.22 | 55.0%: refuse | 0.72, 0.48, 0.53 | 39.9% | 3.7% |
| SK08 | 32.6%, drag +1.27%: refuse | 0.59, 1.81, 1.43 | 42.6%: refuse | one, over | nothing | nothing |
| KFL08 housing (*) | 25.6%: keep | 0.21, 0.41, 0.42 | 42.0%: keep | 0.08, 0.20 | 42.0% | - |
| SHF08 | 33.5%: keep | 0.25, 0.24 | 47.9%: refuse | 0.78 alone | 33.5% | - |
| ctc03 | 27.8%, lift +0.44%: keep | 0.50, 0.22, 0.60 | 38.1%, lift +1.13%: refuse | one, over | 27.8% | - |
| holeplate_r4 | 25.7%: keep | 0.05 alone | 38.1%: keep | 0.26, 0.26 | 38.1% | 40.4% |

(*) run again on ec561581f, where a keep takes two meshes; the first time each of its keeps stood on one.
Seven of the eight save 28% to 42% in this flow, and two levels hold on two of them. The share saved is the mean over
the placements too, so it can differ by a few points from the same candidate's on one mesh.

The three the bench had measured came out as its means said. A check took 18 minutes (KFL08 the first time, nothing repeated)
to 72 (ctc04, three rounds); KFL08 again, three rounds, 61 from the start of its run.

- **SK08 is five times noisier than the parts the noise was measured on**: its three readings stand 0.6% apart (one
  standard deviation). The rule takes a part's own spread where that is more, but one reading has none, and a part like
  it could be kept on a low first one. So **a keep now takes two meshes** (`flow_check.KEEP_PLACEMENTS`); a refusal may
  stand on one, since a wrong one costs only cells. The hole plate's relax1 is from before that, on one mesh.
- **The package filled KFL08's two plain 5.5 mm mounting holes** (4.3% of its volume each). Fastener holes are kept
  (owner, 13 Dec), but a plain hole in a single part is no fastener's seat by its geometry (`cad/simplify/fasteners`), and
  the CFD package has neither the FEA path's reviewer nor its marks to say so. A customer's run should not remove
  features until something can; relaxing the mesh touches no geometry and is where the cells are.

**One level relaxed in a TURBULENT flow: not what the laminar check says** (bench, 16 Dec; open). The check's own cases,
meshed the same, solved by simpleFoam with kOmegaSST at Re 100,000 (1% inlet turbulence, wall functions, 2,000
iterations, the forces' mean over the last 500), relax1 against the original on placement 0:

| part | drag | lift/drag | how far drag still swings | drag, laminar |
|---|---|---|---|---|
| heatsink_8f_tips | **+4.97%** | -4.60% | 0.35% | +0.24% |
| ahmed_25deg | **+1.08%** | +0.32% | 0.27% | +0.06% |
| KP08 housing | -0.49% | +0.77% | 2.75% | +0.38% |
| ctc05 | -0.15% | +2.54% | 2.66% | +0.44% |

On the other two the wake swings by more than could be read (the twelve cases after them in that set were not run).
The two whose drag holds still, again on the other two placements, each beside the original on the same one:

| part | drag, on each placement | mean | one sd | lift/drag, on each | mean |
|---|---|---|---|---|---|
| heatsink_8f_tips | +4.97, +3.98, +3.70 | **+4.22%** | 0.66 | -4.60, -1.90, -2.05 | -2.85% |
| ahmed_25deg | +1.08, +0.12, -0.16 | +0.35% | 0.65 | +0.32, -0.67, -1.21 | -0.52% |

(Lift here is the change over the original's drag.)

- **The heat sink's change is real**: 4.2% with a standard error of 0.4, on a candidate the laminar check keeps on two
  meshes at 0.3%. The Ahmed body's first reading was mostly its placement. So the laminar check cannot stand for a
  turbulent run: a `keep` says only that the standard laminar flow does not see the change.
- **A turbulent reading is five times noisier**: 0.65% in drag from placement to placement on both parts (laminar 0.11%).
  Three placements leave a standard error of 0.4%, so a 0.5% budget cannot be decided there; a change of 2% can.
- The original's own drag moves 0.3% from placement to placement, the relaxed one's 0.8 to 0.9%: the coarser edge is
  also the less repeatable.

**At the mesh the run itself would have** (bench, 16 Dec). The heat sink's plan is one level finer on its faces and its
edges from 4M cells up than at the check's 1M; the same turbulent cases at 4M, two placements:

| plan | original | relax1 saves | drag, on each placement | mean | drag of the original against the 4M one's |
|---|---|---|---|---|---|
| 1M | 1.2M cells | 29% | +4.97, +3.98, +3.70 | +4.22% | +2.9% |
| 4M | 3.2M cells | 22% | +1.32, +2.10 | **+1.71%** | - |

- **The check read the wrong mesh.** Its 1M plan was taken as a stand-in for the run's (14 Dec, laminar, cells saved); for
  a turbulent drag it is none. It is now planned at the fewest cells that give the part the run's own background cell,
  surface level and feature level (`cfd_check_case.run_level_cells`).
- **What a budget buys stops early**: on the six parts asked (heat sink, Ahmed body, ctc04, ctc05, KP08, SHF08) the plan
  is the same on the part from 4M cells to 350M, and on five of them from 1M. So the run's own mesh is affordable to
  check, and a relaxation's change does not shrink with a larger budget alone - only with sizes the customer asks for.
- The mesh's own error is of the size of what is being judged: going from 1.2M to 3.2M cells moves the drag 2.9%.

**How long a turbulent solve has to run.** The heat sink at 1M again, its forces kept every 50 iterations from the first:
both cases' drag is steady in the mean from iteration 300, and relax1's change reads +4.6 to +4.8% over any part of 300 to
2,000. Around that mean the drag swings 0.22% and the lift 1.6 to 1.8% of the drag (one sd) for good, and two readings 50
iterations apart are unrelated. The Ahmed body starts 17% off and is steady from iteration 400: relax1 reads +1.02 to
+1.09% over any part from there on, its drag swinging 0.12 to 0.16% and its lift 0.5%. So a turbulent solve runs the 1,000
iterations a laminar one may, its last 12 readings (from 450) are averaged, and how far off that average is counts as noise between placements and not as an allowance on each
(`flow_check.read_flow`, `sampled`).

**In the check since** (16 Dec): a run is tested in its own regime - k-omega SST at its own Reynolds number, from the fluid
and the speed its plan states, from Re 5,000 up; the standard laminar flow below that, or when the plan gives none - on
its own mesh, and a level further is not tried once the one before it is refused. Not yet live on a turbulent run.
