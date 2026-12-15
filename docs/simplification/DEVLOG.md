# CAD simplification - devlog

Branch `raymond/cad-simplification`. Design: `docs/superpowers/specs/2026-11-19-cad-simplification-design.md`.
A working log, not a document: chronological, dead ends included, and later entries correct earlier
ones. For the design, read the spec.

## Where it stands

| | |
|---|---|
| Phase | P1, ground-truth harness (one feature removed at a time, mesh and solve both, compare) |
| Environment | `dev-raymond` (two-run first deploy, 2026-11-19), bench VM `dev-raymond-bench` |
| Corpus | NIST MBE PMI test parts, AP203 geometry-only (public domain, "can be used without any restrictions"), 10 of 11 usable |
| Solver | CalculiX 2.21 (Ubuntu `calculix-ccx`), C3D10 from gmsh 4.15.2, linear static |

## Compute

Nothing heavy runs on the laptop. Fast gates (`make check-fast`) run there; meshing and solving run on
`dev-raymond-bench`:

- `n2-standard-16` (16 vCPU, 64 GB), `us-central1-a`, 200 GB pd-balanced, Ubuntu 24.04. About
  $0.78/h while running. c2d-standard-16 was the first choice and was stocked out in all four
  `us-central1` zones on 2026-11-19.
- Labels `app=hexera, deployment-id=dev-raymond, component=simplify-bench, managed-by=hand`, so the
  `destroy-env` sweep reports it.
- `devtools/simplify/bench_startup.sh` is its startup script: installs CalculiX, a Python 3.12 venv at
  `/opt/bench/venv` with the repo's pinned gmsh/OCP/meshio/trimesh, and an **idle watchdog** that
  powers it off after 45 min with no ssh session and no ccx/gmsh/bench-python process. A stopped VM
  costs only its disk.
- Code and parts reach it by `gcloud compute scp` into `~/bench/{code,corpus}`; results come back the
  same way. `devtools/simplify/run_corpus.sh` runs the harness over every part, skipping finished ones.

```bash
gcloud compute instances start dev-raymond-bench --zone us-central1-a --project hexera-dev
gcloud compute ssh dev-raymond-bench --zone us-central1-a --project hexera-dev
gcloud compute instances stop dev-raymond-bench --zone us-central1-a --project hexera-dev
```

`make seed-secrets SLUG=raymond` (handover step 0) was **not** run: it derives the project
`hexera-dev-<slug>` from the one-project-per-developer era. In `hexera-dev`, a slug's deploy reuses
the shared secret containers and mints its own `minio-secret-key-<slug>`
(`.github/workflows/deploy.yml`, target job).

## 2026-11-19 - harness, first part

`devtools/simplify/harness.py`. Per part: recognise holes (concave full cylinders, with coaxial cones)
and blends (tori and part-cylinders of radius < 3% of the diagonal); invent a load case (fixed at the
low end of the longest axis, 1000 N bending at the high end); remove each feature alone with
`BRepAlgoAPI_Defeaturing`; mesh with gmsh (10-node tets, size diag/30, 12 elements per 2π of
curvature, so small features cost cells); solve in CalculiX; compare compliance, tip deflection, max
displacement and max von Mises away from the ends and away from the removed feature's own zone.

**nist_ftc_09** (158 faces, diagonal 338 mm): 59 features, 7 skipped (touch an end), 52 solved, 203 s
wall on 16 cores. Original: 64,467 tets, 6.6 s mesh, 48 s solve.

| | |
|---|---|
| noise floor (same part, size x0.93) | compliance -0.02%, tip -0.02%, max disp -0.06%, far stress **+1.64%** |
| best single removal | `hole17` (r 1.98 mm): -8.2% cells, compliance -0.05%, far stress -0.7% |
| worst global error | `blend44` (concave, r 6.35): compliance -1.1% |
| a removal that COSTS cells | `hole13` (r 9.52): **+18.8% cells** - filling a large hole adds volume to mesh |

Signs are physical: filling a hole stiffens (compliance down), removing a concave fillet removes
material (compliance up).

What this says:

- Far-field stress below about 2% is inside the meshing noise on this load case. Global QoIs resolve
  to about 0.1%. Any accept/reject threshold must sit above the floor of the QoI it judges.
- Cost is not monotone in "simpler". A feature must be cost-attributed before it is proposed.
- **Solve wall time is not a cost metric here**: 16 concurrent jobs on one box moved it by ±40% on
  identical meshes. Elements and nodes are the cost; timing needs isolated runs.

**Defect found and fixed**: `BRepAlgoAPI_Defeaturing.IsDone()` is true when OCCT could not remove the
faces - it hands the input back and records a warning. 12 "removed" blends had dV ~ 1e-15 and an
identical mesh, which read as free, harmless simplifications. `remove()` now refuses a result with
the same face count and volume. Most of the 12 are 180° concave part-cylinders - slot ends, not
fillets - so the blend recogniser also needs to tell a full round from a fillet.

Open (superseded by the next entry where marked):

| | |
|---|---|
| full NIST corpus | running on the bench |
| slot ends vs fillets | recogniser treats every concave part-cylinder < 3% diag as a blend |
| stress probes | far stress is a weak QoI on a bending load (noise 1.6%); add a local QoI at named points |
| invented load case | one bending case per part; a second (torsion or axial) to see whether rankings hold |

## 2026-11-19 - the ground truth was noise; fixed; T1 and T2 measured against it

**Correction to the entry above.** Its noise floor (0.02% on compliance) was one sample, and the
load case behind it (a force on faces wholly inside a 1% end band) found no such faces on
nist_ctc_01/03, so the corpus run gave those parts no load case. The fix tried next (every NODE in a
3% end band fixed or loaded, force-controlled) raised the floor to 0.29%, and displacement control
on the same node bands did not lower it: 0.31%.

`converge.py` (five meshes of the same part per size, sizes x0.96-x1.04) said why:

| size (diag / N) | elements | compliance spread, node-band BC | spread, trimmed-face BC |
|---|---|---|---|
| 20 | 58-60k | 0.18% | 0.035% |
| 30 | 63-64k | **1.07%** | **0.042%** |
| 45 | 70k | 0.47% | 0.013% |
| 60 | 76-78k | 0.30% | 0.009% |

With the node band, coarser meshes came out SOFTER - which a displacement-based FE model cannot do on
its own: the band's edge cut through elements, so how much material was clamped depended on the
mesh. `prepare()` now trims 3% off each end with two planes and puts the clamp and the prescribed
displacement on the two planar cut faces, the same continuum problem for every mesh. Refinement now
converges the right way (5.0735 -> 5.0766 -> 5.0787 -> 5.0802 e-5, finer is softer).

Also: elements barely grow with the background size (58k -> 76k for a 3x finer h_max), because the
curvature rule (12 per 2 pi) and the features set the size almost everywhere. Features ARE the cost.

**nist_ftc_09 on the trimmed BC**, 38 removable features, T3 = one global solve each:

| | |
|---|---|
| noise floor (original, size x0.93) | compliance **+0.003%**, max disp -0.001%, far stress +0.35% |
| largest effects | blend40 -1.25%, hole20 -0.69%, hole4 -0.62%, hole25 -0.60%; median ~0.06% |
| sign physics | filling a hole stiffens every time; removing a convex blend softens (blend35 +0.43%) |

**T2 (local.py, k = 3, local mesh h/2)** against T3, compliance change: Spearman **0.970**, Pearson
0.886, sign agreement **37/38**, median |T2/T3| **0.62** - consistently low. Local pieces: about 10k
elements (orig + simp) against 64k for the global part. **T1 (holes, one solve)** against |T3|:
Spearman **0.984**.

Read with care:

- T2 under-reads by ~40%. Two misses are larger than that: hole20 (T3 -0.69%, T2 -0.11%) and hole25
  (-0.60% vs -0.06%), both with a small cut mismatch (0.008), so the cut check did not flag them.
  T1 ranks both near the top (eta 4.6e-3, 4.2e-3). Screening with T1 before trusting T2 catches them;
  T2 alone would not. Whether the under-read is the box or the first-order energy argument is what
  the k = 6 run is for.
- "max von Mises away from the feature" is not a usable QoI: about 20 holes all show the same
  +5.45% because the peak sits at a sharp corner that moves with the mesh, not with the feature.
  Replace with stress at fixed probe points, or a region mean.
- One part, one invented load case. Nothing here generalises yet.

**Earlier runs of this entry, superseded** (kept so the path is honest): with node-band BCs T2 vs
T3 gave Spearman 0.86 (force control) and 0.49 (displacement control), T1 0.72 and 0.37, and a median
|T2/T3| of 0.19 / 0.10 - all of it the 0.3-1% mesh noise in T3, not the estimators.

## 2026-11-19 - product slice 1: inspection only, the way CAD repair started

Integrated as CAD repair is (spec, "How it fits the repository"):

- `cad/simplify/` - `contracts.py` (`SimplifyResult` etc., source identity reused from CRS's
  `RepairInput`), `recognise.py` (holes, blends, and a new `slot_end` class that is reported but
  never removable - the 12 no-op "removals" above), `inspect.py:inspect_features`.
- `pipeline/simplify_inspect.py:node_simplify_inspect`, wired `node_repair_attempt ->
  node_simplify_inspect -> node_geometry_admission`, one unconditional edge, no geometry returned,
  inconclusive on timeout / exception / oversize, a `simplify_inspect` capture row.
- State v16 (`simplify_status`, `simplify_report`), `data_contract` entries, settings
  `CAD_SIMPLIFY_INSPECT_TIMEOUT_S` / `_MAX_BYTES` in their own inventory group, rulebook 73 (TIME-6
  now names the simplification inspection clock).
- Cost per feature is an ESTIMATE: surface triangles at the PLAN-fea-4 hot-spot size. To be
  calibrated against the harness's measured cells saved.

No kill switch yet: nothing in this slice can change geometry, and CRS's `CAD_REPAIR_ENABLED`
arrived with the code it guards.

## 2026-11-19 - the clamp bug in T2, and the first cross-part run

**The two T2 misses on nist_ftc_09 were a bug, not the method.** hole20 and hole25 sit 23 mm from
the clamped (trimmed) face; their twins hole0/hole13 at the loaded end change compliance 17x less
(-0.04% vs -0.69%), which is the bending moment, so T3 was right. Their local region reached past the
clamp face, and the piece treated that face as FREE. `local.py` now drives any trimmed face inside a
region with the global field (zero at the clamp, the prescribed displacement at the load). Also:
`--k` did not move the region for small features (the `zone + 4h` floor dominates); `--grow` scales
the whole padding. k = 6 and k = 3 gave identical regions and identical answers, which is that bug.

**Corpus.** 30 downloaded parts and 7 synthetic families (58 STEP files with known features),
licences in `hexera-work/corpus/manifest.json` (public domain, CC-BY/CC-BY-SA, LGPL, Apache, or
generated). Excluded as unclear for company use: ABC/DeepCAD, unlicensed repos, GPL-origin test
files. Copied to the bench at `~/bench/corpus2/corpus`.

**First FEA set** (`run_set.sh fea_set1.txt`, scored with `score.py`; a row counts as a measurement
when |T3| clears 3x its own part's noise floor; budget 0.1% on compliance):

| part | noise | removals | measured | T2 rank | T2 linear | sign | T2/T3 | T1 rank | max abs T3 |
|---|---|---|---|---|---|---|---|---|---|
| NIST D2MI 904 (B-spline surfaces) | 0.007% | 7 | 4 | 1.00 | 1.00 | 1.00 | 1.02 | 0.20 | 1.48% |
| NIST D2MI 906 (same part, analytic) | 0.014% | 9 | 3 | n/a | 1.00 | 1.00 | 0.96 | n/a | 1.48% |
| holeplate_graded (r 1-10) | 0.006% | 10 | 10 | 0.98 | 1.00 | 1.00 | 0.94 | 0.88 | 1.13% |
| lbracket_b (pre-fix local) | 0.020% | 4 | 4 | 0.60 | 1.00 | 1.00 | 0.84 | 1.00 | 4.50% |
| lbracket_c | 0.029% | 2 | 2 | n/a | n/a | 1.00 | 0.49 | n/a | 0.22% |
| tee_dn50_4b | 0.012% | 5 | 0 | | | | | | 0.013% |
| KP08 housing | **0.268%** | 4 | 0 | | | | | | 0.27% |
| SHF08 | **1.224%** | 2 | 0 | | | | | | 0.05% |
| KFL08 housing | original did not mesh (gmsh high-order optimiser abort) | | | | | | | | |
| KiCad heat sink 125x35x50 | original did not mesh (same abort; ~1.1M tets a variant) | | | | | | | | |

Pooled, 43 removals, 23 measured: **T2 vs T3 rank 0.99, linear 0.99, sign 23/23, median ratio
0.94**; **T1 rank 0.98** (22 holes). At the 0.1% budget T2 alone accepts 24 removals correctly, makes
**one false accept** (holeplate hole6: T3 -0.112%, T2 -0.086%) and no false reject. The truly
acceptable removals each save a median 3.1% of cells, at most 17.8%.

Read with care: 23 measured rows is small; KP08 and SHF08 have noise floors (0.27%, 1.2%) that
swallow every feature, so the invented load case suits them badly (probably small, curved trimmed
ends); the 904/906 pair is the same part stored two ways and agrees with itself (1.480% vs 1.481%),
which is the recogniser holding across surface representations.

Fixed for the reruns: `harness._job` retries a mesh once without high-order optimisation when gmsh
aborts with "Failed to reach critical value ... ScaledJac".

## 2026-11-19 - CFD bench (summary of CFD-NOTES.md)

Laminar simpleFoam in the product's mesh image, BCs on exact faces, the same one-at-a-time method,
99 converged solves. The CFD result is different in kind from the FEA one:

- single small features saved ~no cells and rarely cleared the noise floor (drag 0.18-0.26%, dp
  0.29-1.43%); on nist_ftc_09 71% of the cells are at the finest level because of the plate's
  thickness, so removals cannot save anything;
- WHOLE PACKAGES did: the manifold's thread grooves were 48% of its mesh (199,065 -> 103,344 cells) for
  dp -0.90%; on the heat sink the single-feature changes summed to ~0.7% of the package's drag change
  (+1.26%), so per-feature verdicts did not certify the package;
- the flow-relevant features are few and specific (the tee's bore-junction round: split +0.72 pp on
  46k and 154k meshes) and most candidates of an internal part are DRY (16 of 19 on the tee) and need
  no solve at all;
- k-omega SST did not converge; no SST result is claimed.

Consequences for the design: T0 for CFD is a dry-feature filter plus a cell-cost gate before any
solve; verdicts must be on PACKAGES, which is what `package.py` now measures for FEA.

## 2026-11-19 - FEA packages: the savings are in packages, and the sum of errors is a safe ledger

`package.py`, on the eight parts whose original solved: `accepted` = every feature whose own removal
moved compliance by at most 0.1%, `all` = every removed-and-solved feature; each removed in ONE
defeaturing call (OCCT took every union), solved once, against the harness's reference solve.

| part | package | members | true dC | sum of members | ratio | cells saved | sum of members' cells |
|---|---|---|---|---|---|---|---|
| nist_ftc_09 | accepted | 24 | -0.284% | -0.716% | 0.40 | **54.3%** | 92.1% |
| nist_ftc_09 | all | 38 | -4.596% | -5.224% | 0.88 | 80.2% | 117.8% |
| D2MI 904 | accepted | 6 | -0.034% | -0.134% | 0.25 | 3.2% | 12.2% |
| D2MI 904 | all | 7 | -1.519% | -1.614% | 0.94 | 5.2% | 15.5% |
| D2MI 906 | accepted | 8 | +0.033% | -0.066% | -0.51 | **22.3%** | 30.8% |
| D2MI 906 | all | 9 | -1.452% | -1.547% | 0.94 | 25.6% | 34.8% |
| holeplate_graded | all | 10 | -5.398% | -5.448% | 0.99 | 92.6% | 125.8% |
| lbracket_c | all | 2 | -0.449% | -0.427% | 1.05 | 11.4% | 12.0% |
| tee_dn50_4b | accepted = all | 5 | -0.011% | -0.049% | 0.23 | **23.4%** | 25.9% |
| KP08 housing | accepted | 2 | +0.081% | +0.063% | 1.28 | **26.3%** | 27.3% |
| KP08 housing | all | 4 | +0.367% | +0.506% | 0.72 | 49.8% | 54.6% |
| SHF08 | accepted = all | 2 | +0.049% | +0.066% | 0.73 | 14.3% | 14.8% |

- **The savings are in packages.** One harmless feature saves a median 3%; the package of all of a
  part's harmless features saves 14-54% here, at a true compliance change of at most 0.08% except
  nist_ftc_09 (-0.28% for 54% fewer cells - over a 0.1% budget, inside a 0.5% one).
- **For FEA the SUM of members' errors is a conservative ledger.** Where the package effect is well
  above noise (`all`), the true change is 0.88-0.99x the sum (0.72-1.05x everywhere). Where it is
  small (`accepted`), the sum overstates it 2.5-4x - the members' individual T3 values each carry a
  little remeshing bias, and 24 small biases add while the package pays one. The only package above
  its sum is KP08 accepted (1.28x, 0.081% vs 0.063%), inside that part's 0.27% noise floor. So a
  ledger that sums member errors would have kept every package inside the budget it claimed.
- **Cells saved are sub-additive** (the sum overstates by 4-60%): features share the refinement zones
  around them. A cost estimate must be made for the package, not summed.
- Contrast CFD (entry above): there the members did NOT add up to the heat-sink package. The design
  therefore keeps a final package-level check, and for CFD it is mandatory.

## 2026-11-19 - full first set with the clamp fix; an acceptance margin

Reruns: `KFL08` now solves in the straight-sided mode (one feature measurable, noise 0.23%); the
KiCad heat sink and nist_ctc_04 ran past the 90-minute per-stage limit (each variant ~1.1M and ~2.1M
tets, ~1 h per CalculiX solve on one core) and are re-queued with `PART_TIMEOUT=14400`.

`score.py` over ten parts, 82 removals, 58 above 3x their part's noise floor:

| | |
|---|---|
| T2 vs T3, compliance | rank **0.99**, linear **1.00**, sign **58/58**, median ratio **0.88** |
| nist_ftc_09 alone, after the clamp fix | rank 0.99 (was 0.96), ratio 0.75 (was 0.61); hole20/hole25 no longer missed |
| T1 vs abs T3 (holes) | rank **0.96**, n = 48 |
| acceptable removals (abs T3 <= 0.1%), each alone | median 3.8% of cells saved, max 26.1% |

The remaining under-read shows at the budget's edge: four false accepts at 0.1%, every one just over
it (T3 0.111-0.133%, read as 0.086-0.097%). An acceptance MARGIN - accept only when abs T2 <= m x
budget:

| m | accepted | false accepts | false rejects (of 49 truly acceptable) |
|---|---|---|---|
| 1.00 | 50 | 4 | 3 |
| 0.90 | 48 | 2 | 3 |
| **0.80** | **45** | **0** | **4** |
| 0.70 | 44 | 0 | 5 |
| 0.60 | 40 | 0 | 9 |
| 0.50 | 38 | 0 | 11 |

m = 0.8 is the operating point on this data: no false accept, 45 of 49 harmless removals kept.
**It was chosen on the same 82 removals it is scored on**, so it is a hypothesis until it holds on
parts it has not seen (the heavy pair queued now is the first such test).

## 2026-11-19 - speed: solver settings, a one-solve fast path, and two corrections to the bench

**Solver settings** (CalculiX 2.21, Ubuntu build, SPOOLES; nist_ftc_09 original, 64k tets):

| setting | wall | peak RSS | reaction vs reference |
|---|---|---|---|
| SPOOLES, 1 thread (what the bench used) | 32.2 s | 1.5 GB | reference |
| **SPOOLES, 16 threads** | **17.4 s** | 2.6 GB | identical |
| ITERATIVE CHOLESKY, 1 / 16 threads | 95.5 / 93.8 s | 0.4 / 1.0 GB | **+1.9% / +1.7% wrong** (not converged) |
| ITERATIVE SCALING, 16 threads | 271.5 s | 1.0 GB | +0.001% |

No PaStiX in this build. A faster solver (AMG-preconditioned CG on the same mesh, proven against
CalculiX to 1e-6) is being built separately.

**Correction 1: the bench never applied PLAN-fea-3** (at least two elements through every wall). The
wall thickness (rays cast inward, 10th percentile, `harness.wall_thickness`) against the size used:

| part | wall | h used (diag/30) | h the rule asks (wall/2) |
|---|---|---|---|
| nist_ftc_09 | 3.04 | 11.27 | 1.52 |
| lbracket_b | 4.40 | 5.21 | 2.20 |
| holeplate_graded | 6.00 | 7.18 | 3.00 |
| tee_dn50_4b | 6.00 | 13.46 | 3.00 |
| D2MI 906 | 1.17 | 4.20 | 0.59 |
| KP08 housing | 1.38 | 2.11 | 0.69 |
| SHF08 | 1.89 | 1.67 | 0.95 |

Every part had one or two elements through its walls. T2 and T3 were computed at the same resolution,
so their AGREEMENT stands; the SIZE of the errors and of the cells saved does not, because removing a
feature let the mesher coarsen where it had been, and that stiffening was read as the feature's
effect. `harness.py` now caps h at wall/2 (`--no-wall-rule` restores the old sizing). The ground
truth has to be re-run under it.

**Correction 2: a mesh can miss part of its volume silently.** A region cut out of nist_ftc_09's
defeatured package was a shape OCCT calls invalid (healing made it valid; gmsh then failed with
"1D mesh not forming a closed loop"); in the run itself gmsh meshed it without raising, at a twelfth
of the tets of the same region of the original, and the simplified piece read 29% stiff. `mesh_brep`
now refuses any mesh whose tets do not add up to the CAD volume within 0.5%. Region pieces are now
made by cutting the ORIGINAL and defeaturing inside the piece.

**The fast path** (`local.py --driver-brep`): every feature's local check driven by ONE global solve
of the part with the whole package removed, instead of one global solve per feature. nist_ftc_09, 38
features, package `all` (a 4.6% compliance change - the hardest case for a shared driver):

| | global solves | wall | T2 rank | sign | false accepts at 0.1%, margin 1.0 / 0.8 / 0.5 |
|---|---|---|---|---|---|
| per-feature drivers | 38 | ~36 CPU-min | 0.99 | 1.00 | 3 / 0 / 0 |
| one driver, size 30 | 1 (4.7 s) | **61 s** | 0.88 | 0.94 | 4 / 1 / 0 |
| one coarse driver, size 15 | 1 (3.1 s) | **51 s** | 0.96 | 0.94 | 4 / 1 / 0 |

About 40x less compute for a stricter margin: at m = 0.5 the shared driver keeps 17-18 of 24 harmless
removals with no false accept (per-feature drivers keep 21 at m = 0.8). Two stages follow: the
one-solve screen settles the clear cases, and only features reading between about 0.5x and 1.2x the
budget get a driver of their own.

`package_local.py` (merged regions from one coarse solve) was accurate where it worked (hole plate:
-5.31% vs a true -5.40%) but is not a speed-up: dense features merge into one region the size of the
part, meshed finer than the global solve. Per-feature regions from one driver are the fast path.

## 2026-11-19 - fast_solve: CalculiX's answer on the same mesh, 3-16x faster, and past its memory wall

`devtools/simplify/fast_solve.py` solves the bench's problem (C3D10, isotropic, prescribed
displacements only) with CalculiX's own discretisation: its shape functions, its 4-point Gauss rule,
its Gauss-to-node extrapolation (with its 5-decimal weights) and plain nodal averaging, RF as the
element internal force, ELSE as the Gauss sum of sigma:eps/2. Dirichlet conditions by elimination.
Assembly in numba (parallel, element colouring, Morton node order, 3x3 blocks). Two solvers, `auto`
picking by size (direct up to 1M dofs):

- `pardiso`: MKL PARDISO, SPD, all cores, through `pardiso_64` (ctypes). The 32-bit interface that
  pypardiso wraps fails with error -2 once the factor passes 2^31 entries.
- `pmg`: PETSc CG to ||r|| <= 1e-10 ||b||, one MPI rank per physical core. The preconditioner is a
  two-level p-multigrid: Chebyshev(1) with point-block Jacobi on P2, then a Galerkin projection onto
  the corner-node P1 space and one GAMG V-cycle there (aggressive first coarsening). The matrix is
  assembled straight into /dev/shm and each rank maps its own rows.

API: `solve_meshed(m, [("NFIX", 1, 3, 0.0), ("NLOAD", d, d, delta)])` on a `harness.Meshed`, with no
deck (per-node values go in as `(tags, k, k, values)`, as local.py's cut faces need). Also
`solve(xyz, conn_rows, rows, comps, vals)` and `solve_deck("job.inp")`. All three return u, nodal s,
per-node reaction f and energy. Checked: `solve_meshed` and `solve_deck` give bit-identical results.
`bench_solvers.py` runs each solver in a fresh process and compares it with ccx.

Measured on dev-raymond-cfd (n2-standard-16: 8 cores, 16 threads, 62 GB), CalculiX 2.21 SPOOLES at 16
threads. Wall time is the whole process, interpreter start (about 0.6 s) included. Memory is the peak
summed PSS of the process tree. fast_solve's time is split into assemble / setup / solve:

| deck | tets | CalculiX | fast_solve, in memory | split (s) | iterations |
|---|---|---|---|---|---|
| nist_ftc_09, size 30 | 62,808 | 17.7 s, 2.6 GB | pardiso **5.6 s**, 2.8 GB (from the deck: 5.9 s) | 0.6 / 3.8 / 0.4 | direct |
| nist_ftc_09, size 290 | 460,581 | 312 s, 29.6 GB | pmg **20.1 s**, 8.2 GB (from the deck: 22.9 s) | 2.9 / 6.2 / 9.3 | 41 |
| | | | pardiso 50.2 s, 22.7 GB | 2.6 / 41.8 / 2.9 | direct |
| nist_ctc_04, size 30 | 2,090,620 | **killed by the OOM killer at 64.5 GB, after 20 min** | pmg **96 s**, 29.7 GB (from the deck: 108 s) | 12.0 / 22.2 / 55.1 | 59 |

How closely the two agree, as relative differences. The .dat prints 7 digits and the .frd prints 6, so
the run adds `*NODE PRINT, NSET=NALL / U` to get u from the .dat:

| deck | max \|u\| | reaction = compliance | strain energy | max nodal von Mises |
|---|---|---|---|---|
| 62,808 tets | 3.1e-9 | 6.4e-8 | 3.1e-8 | 6.3e-7 |
| 460,581 tets | 3.6e-9 | 3.1e-8 | 6.3e-8 | 1.6e-7 |
| five local pieces, 1.5k-22k tets | <= 1.4e-7 | per-node cut RF <= 4.2e-7 of the largest | <= 2.5e-7 | <= 1.3e-6 |

The von Mises figures needed CalculiX's own extrapolation weights, 1.92705 and -0.30902 (the exact
values are 1.9270510 and -0.3090170). With the exact weights the max differed by 7e-6 to 9e-6.
With CalculiX's, the whole field agrees to within 2.3e-6 once rounded to the .frd's 6 digits. CalculiX
cannot run the 2.1M deck on this VM, so there it is checked against itself: rtol 1e-10 against 1e-12
moves max |u| by 3e-10, the u field by 9e-9 and max von Mises by 5e-9.

Local pieces, the same five decks (1.5k / 4.8k / 7.2k / 9.4k / 21.7k tets). CalculiX takes 0.4 / 1.0 /
1.7 / 2.0 / 5.6 s. fast_solve in a fresh process takes 1.1 / 1.4 / 1.6 / 1.7 / 2.8 s. Inside an
already-running Python process it takes 0.5 / 0.8 / 1.0 / 1.1 / 2.0 s. The CalculiX times leave out
writing the deck and parsing the .frd in Python. So the crossover is around 5k tets: below it,
CalculiX's start-up is cheaper than loading numba's cache.

Notes from the measurements:

- **CalculiX at 16 threads gave a wrong answer in 2 of 11 runs of the same 64k deck.** In one, the
  reaction was 11,622 N instead of 5,503.68 and the energy 70,509 instead of 768.86, with lateral
  reactions of 25 and 319 N. In the other, the reaction was right but the energy was 28,517. The
  other nine runs, and the 1-thread run, were right. local.py's driver solve uses 16 threads, so a
  single 16-thread ccx run per mesh is not a reliable reference.
- **PARDISO cannot do the 2.1M deck either.** Its ordering predicts a factor of 24e9 entries
  (192 GB). SPOOLES's peak at 460k tets (29.6 GB) points the same way. A direct solver stops near
  half a million tets on a 64 GB machine, which is why the iterative path exists.
- **Alternatives that lost:**
  - pyamg smoothed aggregation (BSR, rigid-body modes, CG): 300 iterations on the 64k deck without
    converging (3.6e-8), in 214 s.
  - CHOLMOD (scikit-sparse 0.5.1): its factorisation took 3x as long as PARDISO's.
  - Plain GAMG on P2: 44 iterations at 460k tets, but 96 s of setup.
  - BoomerAMG (nodal): 978 iterations at 64k tets.
- **The 64k nist_ftc_09 mesh has slivers.** Its worst corner tet has a volume quality of 1e-5, against
  0.08 for the 460k mesh of the same part. On it, every iterative method needed 300-635 iterations,
  even with an exact coarse solve (211). That is the second reason small systems are factorised.
- **The P1 coarse operator's own GAMG hierarchy densifies.** At 2.1M tets it spent 45 s in Galerkin
  products until the first level was coarsened aggressively (11 s). The fine smoother at Chebyshev
  degree 1 does as well per iteration as degree 3.
- **numba compiles on the first call after an edit** (about 20 s); every later process loads the
  cache.

Dependencies (bench venv): numpy 2.5.5, numba 0.68.1, mkl 2026.2.1, psutil. For `pmg`, also petsc
3.24.6, petsc4py 3.24.6 and mpi4py 4.1.1 from PyPI, built against Ubuntu's Open MPI (apt
`libopenmpi-dev openmpi-bin`). Build the petsc wheel with `setuptools<75` as a build constraint, and
petsc4py without build isolation, with `CFLAGS=-I$PETSC_DIR/include`. Expect about 15 minutes.

## 2026-11-19 - fast_solve adopted by the bench; the 16-thread CalculiX fault reproduced

**Reproduced independently** on a different deck (lbracket_c original, 78k tets, dev-raymond-bench):
ccx 2.21, the same deck, once at 1 thread and ten times at 16. The 1-thread energy was 33.74006;
one 16-thread run read 33.74089 (+2.5e-5, the size of the bench's best noise floor), the others
33.74006. So a 16-thread ccx run is not a measurement. Every remaining ccx call on the bench is one
thread (every caller of `harness.run_ccx` passes 1), and the product verifier uses one
thread too.

**Adopted.** `harness.mesh_and_solve` solves with `fast_solve.solve_meshed` (`--solver ccx` or
`BENCH_SOLVER=ccx` restores CalculiX; a missing numba/mkl falls back to it, and result.json records
which ran). gmsh always meshes on one thread, so a mesh does not depend on how many jobs ran beside
it. The original is now solved alone on every core before the variants start; the variants get
cores / jobs threads each. `local._solve_piece` uses fast_solve above 5,000 tets and ccx (1 thread)
below, where ccx's start-up is cheaper than loading numba's cache.

Checked against the ccx (1 thread) ground truth of the same four parts (results3), harness rerun
with fast_solve: every mesh came out identical (same element count, gmsh on one thread both times),
and every row agreed:

| part | tets | original compliance, rel. diff | worst \|dC\| difference over its rows | harness wall time |
|---|---|---|---|---|
| lbracket_c | 78,370 | 4.3e-9 | 1.2e-9 | 259 s -> 66 s |
| lbracket_b | 37,006 | 2.4e-7 | 5.7e-7 | 63 s -> 33 s |
| SHF08 | 35,650 | 7.2e-8 | 1.7e-7 | 101 s -> 25 s |
| KP08 housing | 65,658 | 1.2e-7 | 4.6e-7 | 158 s -> 52 s |

The fast runs shared the machine with a PETSc build, so their times are upper bounds. The
original's solve alone went from 110 s to 19 s on lbracket_c.

### The small parts at the wall-rule size (fast3: lbracket_b, lbracket_c, SHF08, KP08 housing)

Rerun end to end with fast_solve: harness, per-feature local check (k 3, refine 2), packages, and
the one-solve driver (`--driver-brep geom/package_all.brep`).

- **With PLAN-fea-3 in force, removing these features saves almost nothing.** Cells saved by the
  whole package (`all`): lbracket_c 2.6%, lbracket_b 0.3%, SHF08 **-2.1%** (the simplified part meshed
  into MORE cells), KP08 12.1%. Before the wall rule the same packages read 11-92%. The wall rule, not
  the features, now sets the element size on these parts; a feature only pays for itself when it
  forces elements smaller than wall/2. This is the attribution step's job (estimate (a), the size the
  feature forces against the size the part needs anyway) and it should rank these features as
  costing nothing, so they are never proposed.
- **KP08's package broke the sum bound once**: the accepted pair changed compliance by +0.138%
  against a member sum of +0.119% (ratio 1.16), the whole package 0.99. Every pre-wall-rule package
  had ratio <= 1. So the sum of members is not a guaranteed bound, and the package-level check before
  promotion (loop step 6) is load-bearing, not a formality.
- **Two of the four parts cannot be judged at a 0.1% budget**: their noise floor (the original
  meshed at h and at 0.93 h) is 0.275% (SHF08) and 0.063% (KP08; 3x is 0.19%). A removal smaller than
  that has no ground truth at this resolution. `score.py` now counts such rows apart ("no truth")
  instead of as false accepts. On the remaining rows: T2 vs T3 spearman 0.93, pearson 1.00, sign
  8/8, median ratio 0.96 (per-feature drivers) and 0.94 (one driver). No false accepts, but also no
  truly acceptable row: every resolvable removal here costs more than 0.1%. The decision evidence has
  to come from the larger parts.
- Times with fast_solve, per part: per-feature local 35-71 s, packages 10-20 s, one-driver local
  43-76 s (driver solve 4-10 s). On parts this small the one-driver path is no faster than reusing the
  harness's per-feature fields, which already exist; its saving is the per-feature global solves the
  product would otherwise have to run.

### The larger parts at the wall-rule size (results3, 2026-11-21: 904, 906, KFL08, ftc_09; heatsink and ctc_04 did not run)

Same chain as fast3, all twelve parts re-scored together (`score.py results3`).

- **Out of sample, the one-driver T2 still ranks perfectly.** Pooled over 81 removals, 52 above 3x
  their part's noise floor: T2 vs T3 spearman 1.00, pearson 1.00, sign 52/52, median ratio 0.94 (T2
  reads about 6% low). T1 vs |T3| on holes: spearman 0.97 (n 40). The new parts alone: 906 rho 1.00,
  ftc_09 0.99 over 22 resolvable removals, 904 sign 3/3.
- **One false accept at the bare budget, none at the shipped margin.** ftc_09 blend41 is T3 -0.106%
  against T2 -0.091%: inside 0.1% by T2, just outside by T3. The product screens at margin 0.5 (it
  keeps a feature only when |T2| <= 0.05%), so it rejects that blend. With the 0.94 median ratio, 0.5
  leaves wide room; 0.8 (the bench margin for the per-feature driver) would also reject it. The
  decision table at the budget: 43 truly acceptable, 1 false accept, 1 false reject, 5 "no truth".
- **Packages still add up, apart from one sign flip near zero.** `all` packages: ratio 0.95-0.98
  (904, 906, ftc_09). The accepted package on 906 measured +0.065% against a member sum of -0.035%,
  both inside the budget. Small members with opposite signs cancel in the sum and not in the
  package. That is one more argument for the package-level re-check (slice 2b), even though this
  case passes.
- **The cell saving does not add up, and on these parts it is small.** ftc_09: the 23 accepted
  removals save 3.7% of cells together against a member sum of 38.4% (`all`: 5.7% against 61.9%);
  904 and 906 save -0.8% to +1.9%. The per-feature cell saving is mostly remeshing noise, a few
  percent each way, which the sum accumulates. On parts governed by the wall rule, a package's real
  saving is a few percent. That is the PLAN-fea-3 finding again, now on larger parts. The attribution
  step has to rank by the size a feature forces, not by its measured remesh delta.
- **Two parts do not fit the 62 GB bench at the wall-rule size.** Heatsink 125x35x50: the original's
  global solve was killed (exit -9, out of memory) after the fins drove h to wall/2. ctc_04: the
  original and later features ran out of temporary space (ENOSPC; the root disk was 8% full
  afterwards, so the scratch was transient). Both need a high-memory VM or the PETSc path with
  its scratch on disk. They are also the parts where simplification could pay, because their
  features are far below wall/2.
- Times: driver mesh plus solve 38-74 s at 250k-590k tets. Per-part chains took 20-60 min, most of
  it per-feature T3 truth solves, which the product does not run.

## 2026-11-29 - first live runs on a personal environment; what the deployed check accepts; the load case is the limit

Deployed `raymond/cad-simplification-v2` to dev-raymond (`cad_simplify=true`) and drove the console in a real
browser with the test account. Every number below is from the deployed API, the deployed worker image
(`mesh/app@sha256:3350a936...`, run locally with `CAD_SIMPLIFY_ENABLED=true`), or the product's own FEA size plan
(`engines/fea_plan_options.plan_staged`, which read 61,271 for lbracket_a against the live run's "about 61k").

**End to end, both outcomes, on the live environment.**

| run | box | outcome | planned | built | run time |
|---|---|---|---|---|---|
| lbracket_a `f4436eee` | ticked | refused: hole4/hole6 each about -2.4% against 0.1%, 7 others at the load case's ends | 61k | 58.5k | 4 min |
| heat-sink-19x19x5mm `32e2085a` | ticked | **simplified: 24 fillets, package +0.0015%** (driver reused), volume +0.087% | 113k | **119,668** | 6 min 39 s |
| heat-sink-19x19x5mm `0c1fbf7b` | unticked | not asked, no card | 136k | 142,258 | 2 min 52 s |

The ticked heat sink delivered `simplified_cad` (702,195 bytes; 188 faces against the original's 212), so
migration 0026 is live, and the card, the API section and the download all read as designed. The check cost about
3.5 min on the e2-standard-4 worker (110 s on a laptop). On the delivered decks, one CalculiX thread solved the
simplified mesh in 29.6 s against 37.4 s (-21%).

**What the deployed check does with 47 corpus parts** (screened in the worker image): 1 simplified (the heat sink),
11 measured with nothing inside the budget, 10 with no candidate, 13 with no answer because the part needs more than
`CAD_SIMPLIFY_MAX_SOLVE_TETS` (200k) at wall/2 (8 of them within 1.75x: Nema-17 200k, stc_06, Schenkel, PVC elbow,
Ahmed x3, tee_dn50_8b, DN15 flange), 5 refused by the 5% volume cap, 1 mesher failure. Bench accepts on D2MI 906 and
tee_dn50_4b are size-cap abstentions here (927k and 269k tets). Single-thread CalculiX is what the cap protects: a
driver near 200k quadratic tets took over 8 minutes on the laptop.

**The product mesher, not the bench mesher, is where simplification pays.** Planned elements, full rules:
lbracket_a 61,271 -> 10,849 with every candidate removed (-82%), lbracket_c 139,132 -> 17,609 (-87%), the heat sink
136,072 -> 112,931 at 24 features (-17%) and 89,741 at 64 (42 kept, -34%, 183 s). The bench's "a few percent" was
its uniform wall/2 mesh; the product refines around every small feature.

**The 0.1% holds for the check's load case and not for every load.** On matched uniform meshes of the original
and the 24-fillet heat sink (gmsh, same h, same supports), clamping the base and pushing the fin tips sideways read
+0.226% (h 0.5 mm) and +0.200% (h 0.4 mm): the removed rounds are on the fin tips, the very faces being pushed. A
sideways body load with the base clamped read +0.757% and +0.781%: the sharp corners put material at the end of
the longest lever. The check clamps and pulls along the longest axis and leaves alone only features near ITS ends;
it cannot know the customer's supports and loads. So:

- the card, the box and the confirmation now say the 0.1% is under a standard test load and that loads on or next
  to a removed feature can move the result more;
- the feature cap stays at 24 (64 was measured and reverted): more removals only widen the gap above until the check
  knows where the part is held and loaded;
- coarsening the check's mesh to fit the size cap (down to one element per wall) was prototyped and dropped for the
  same reason.

**Fixed on the way.** One large feature past the volume cap no longer sinks the small ones (each feature's own
volume change is measured and the smallest are kept inside the cap; Gantry plate, SK08, KP08 and ctc_03 now reach
the stiffness check). The per-feature pieces leave the package check 2.5 driver solves of the clock, so pieces that
eat the deadline can no longer leave every accepted feature unmeasured. A refusal now says what was checked and by
how much; a check that gave no answer says the part was too large, not that the features matter. The confirmed card
says when simplification was asked for.

**Next, in order.** (1) User-named supports and loads, or at least the faces the user marks as loaded, kept out of
the removable set and used as the check's load case - the open item that now limits accuracy. (2) A faster global
solve in the worker (scipy and pyamg are in the image; the bench's PETSc path is not), which is what the size cap
waits on. (3) Then raise the feature cap.

## 2026-11-30 - customer-marked supports and loads; an iterative solver in the worker lifts the size cap to 500k

**Supports and loads (next item 1, done).** With "Simplify for faster solves" ticked, the FEA stage offers "Mark where
it's held" and "Mark where it's loaded"; the faces are re-read against the face map at confirmation, carried in
the run's state (v19) and resolved on the worker by index, then by area and centroid after a repair. The check then
clamps the held faces and moves the loaded ones along their mean inward normal, and never removes a feature on or
next to either. Heat sink, base held and fin tops loaded: nothing removed (correct - those rounds move the answer
about 0.2%). One end held, the opposite end loaded: 24 fillets removed, estimate +0.0011% against a converged
re-solve of +0.001%. Without marks the standard load is used and the card says so.

**The solver (next item 2, done).** `cad/simplify/fe_solve.py` ports the bench's `fast_solve` to what the worker image
already has (numpy, scipy, pyamg - no numba, MKL or PETSc): CalculiX's C3D10 with its 4-point rule, Dirichlet by
elimination, reactions from the unmodified stiffness, conjugate gradients to 1e-9 under the bench's P2 -> P1
two-level preconditioner (Chebyshev/3x3 block Jacobi on P2, one smoothed-aggregation V-cycle on the Galerkin P1
operator). `verify.solve` uses it from 10k tets, CalculiX below, and CalculiX again if the iterative solve fails on a
mesh CalculiX can hold (<= 200k).

Against CalculiX (1 thread) on the same driver meshes, worker image, 4 CPUs / 16 GB:

| part | tets | relative energy diff | iterative | CalculiX |
|---|---|---|---|---|
| SHF08 | 35,650 | 5.2e-8 | 8.0 s | 17.4 s |
| lbracket_a | 45,446 | 3.6e-8 | 9.4 s | 14.1 s |
| KP08 housing | 65,658 | 1.1e-7 | 16.0 s | 26.9 s |
| lbracket_c | 78,370 | 6.2e-8 | 13.9 s | 48.1 s |
| heat sink 19x19 | 100,883 | 6.3e-8 | 23.2 s | 22.0 s |
| d2mi 906 | 585,237 | - | **84 s, 6.8 GB** | failed at the 16 GB limit after 500 s |

Reactions agree to <= 5e-6, the displacement field to <= 5e-7. lbracket_c refined to 629k tets: 62 s (assemble 17,
setup 20, 21 iterations 24), 6.5 GB peak.

What it took, measured on the way: pyamg's default coarse solver (a dense pseudo-inverse, 65 s on 6k unknowns) ->
sparse LU; per-batch `bincount` over the whole pattern -> batched B^T D B on 4 threads and one `np.add.at` (assembly
34 s -> 7.5 s at 304k); scipy's BSR product is 3x slower than CSR, and four CSR row slabs on threads 1.7x faster than
one; building the slabs straight from the blocks and forming P^T K P slab by slab took the peak from 12.4 to 6.5 GB at
629k. Strength 0.08 with a 500-unknown coarse level beat 0.0 (16 iterations against 25 at 304k). Chebyshev degree
1/2/3 made no difference worth keeping; the P1 V-cycle is most of an iteration.

`CAD_SIMPLIFY_MAX_SOLVE_TETS` 200k -> 500k: every part the corpus screen refused for size short of a million tets
falls under it.

**Re-screen of the 13 parts the 200k cap refused** (deployed settings plus this code, worker image, two at a time):

| part | outcome | kept | package check (two global solves) | wall |
|---|---|---|---|---|
| ahmed 00/25/35 | simplified | 4 blends each | +0.004% / -0.022% / -0.030% | 133-135 s |
| tee_dn50_8b | simplified | 7 holes | -0.0012% | 314 s |
| tee_reducing | simplified | 4 holes | +0.0002% | 275 s |
| impeller_6radial | simplified | 6 blends | +0.084% | 577 s |
| Nema-17 bracket | simplified | 2 blends | -0.040% | 98 s |
| Schenkel | simplified | 2 holes | -0.072% | 409 s |
| PVC elbow | none within budget | - | - | 95 s |
| impeller_8swept | none: the package check timed out | - | - | 593 s |
| DN15 flange | no trimmed end faces to load | - | - | 22 s |
| nist_ftc_07 | gmsh: 1D mesh not a closed loop | - | - | 107 s |
| nist_stc_06 | gmsh PLC error on the original | - | - | 231 s |

8 of 13 simplified, every package measured inside the 0.1% budget. With the 1 of 47 the deployed check simplified
before, that is 9 of 47. Two runs used most of the 600 s; on an e2-standard-4 (2 physical cores) they may time out,
which leaves the part as uploaded.

**Next, in order.** (1) Deploy and run one of these parts live (tee_dn50_8b) to read the worker's own times. (2) The
payoff of these eight with the product mesher. (3) The gmsh failures on the trimmed solving copy (3 of the 5 misses)
- a straight-sided retry exists for the driver; the package check's original solve has none. (4) Raise the feature
cap where marks are given.

## 2026-11-30 (later) - the monotone bound replaces most per-feature pieces; 16 of 47 corpus parts simplify

**The payoff of this morning's eight** (product FEA size plan, `engines/fea_plan_options.plan_staged`, full rules):
Ahmed x3 -85%, impeller_6radial -30%, tee_dn50_8b -11%, Schenkel -10%, tee_reducing -7%, Nema-17 -0.7%. Four real wins,
and the check spent 93 s on Nema-17 to save 0.7%.

**Where the check's time went.** A per-job timeline on impeller_6radial (585 s): every "local" piece meshed to 257k
tets, more than the whole 236k driver - at h/2 a region a quarter of the part's size is as large as the part at h -
so each feature cost 62 s, eight took 480 s and the ninth ran out of clock.

**The bound** (`verify._bound_package`, tried before any piece). Both load cases are displacement control (faces
clamped or moved, no applied force), so W = min over admissible fields of the strain energy can only grow with
material: the best field of the larger part, restricted to the smaller, is admissible there and stores less. Removing
a hole or a convex round adds material (A); squaring a concave fillet takes it away (R) (`simplify.adds_material`,
from the recogniser's `concave`). Every subset of the removals holds orig - R and lies inside orig + A, so its W lies
between theirs. When both are within the budget of W(orig), every subset is: everything is kept on two global solves
(one-signed: the driver and the original) or four (mixed). Containment is checked by Booleans first (`_contained`,
1% of the group's own volume change); on nist_stc_06 it caught a defeaturing that "added 3.1e6" - the whole part -
when its fillets were removed together. When only one group is inside the budget, it is kept on its own measurement
and only the other group's features get pieces, the ledger starting from what the kept group spent; the package
check then reuses the original's solve.

The measured groups are not exactly monotone: the Ahmed fillet groups read -0.022% and -0.030% (removing material
read stiffer), KFL08's adding group +0.020%. That is the discretization difference between two meshes at wall/2 -
the earlier package checks measured the same -0.030% on Ahmed 35 - so the bound holds to the noise floor the package
check already accepts, not beyond it.

**Fixed on the way.**
- gmsh's Delaunay rejects nist_stc_06's trimmed original ("PLC Error", at every size and 2D algorithm tried); the
  frontal 3D algorithm meshes it. `MESH_MODES` = (curved, Delaunay), (straight, Delaunay), (curved, frontal), tried in
  turn by the driver and by the package check's original - and the package is then solved in the original's mode, not
  reused from the driver's.
- The frontal mesh left 80 of 689k nodes in no element; the iterative solve failed on a shape mismatch. Such nodes are
  now left out of the solve and out of the saved field.
- A stc_06 piece failed in the field lookup with "'x' must be finite": non-finite mesh coordinates passed the volume
  test (every comparison with NaN is false). `mesh_brep` now refuses them.
- The smoother: Schenkel (266k tets, a slender lever) took 70 iterations against 18-48 elsewhere. With the exact P1
  solve it took 49, so the floor was the smoother, not the AMG: Chebyshev on [0.3, 1.1] lambda_max instead of PETSc's
  [0.1, 1.1], and two block Gauss-Seidel sweeps on P1, took it to 40 (73 s -> 49 s); degree 3 took more (76). The heat
  sink and lbracket_c were unchanged (29 -> 27, 17 -> 16 iterations).

**Times, worker image, 4 CPUs, two parts at a time:**

| part | before (per-feature pieces) | now | kept |
|---|---|---|---|
| impeller_6radial | 585 s | 92 s | 8 blends (was 6-7) |
| tee_dn50_8b | 316 s | 178 s | 7 holes + 1 blend (was 7 holes) |
| tee_reducing | 301 s | 165 s | 4 holes + 1 blend (was 4) |
| Ahmed 00 | 136 s | 83 s | 4 blends |
| Schenkel | 433 s | 375 s | 2 holes + 1 blend (was 2 holes) |

**The corpus, all 47 parts** (one screen; the parts it reached after the smoother change ran with it - the answers
agree to the solver's tolerance, the times are a mix): **16 simplified** (9 this morning, 1 on the deployed check),
every package measured inside 0.1% (largest holeplate_r2 -0.067%). Planned elements, original -> simplified:

| part | kept | package | planned elements | wall |
|---|---|---|---|---|
| ahmed 00/25/35 | 4 blends each | +0.004% / -0.022% / -0.030% | ~89.8k -> ~13.9k (**-85%**) | 75-83 s |
| SK08 | 1 hole | +0.001% | 100,467 -> 55,833 (**-44%**) | 20 s |
| impeller_6radial | 8 blends | +0.036% | 367,659 -> 215,482 (**-41%**) | 92 s |
| nist_ctc_05 | 13 | +0.032% | 815,833 -> 622,531 (-24%) | 416 s |
| nist_ctc_01 | 1 blend | +0.0001% | 303,951 -> 236,526 (-22%) | 249 s |
| tee_dn50_8b | 8 | +0.0004% | 370,613 -> 293,946 (-21%) | 178 s |
| heat sink 19x19 | 24 blends | +0.0015% | 136,072 -> 112,931 (-17%) | 52 s |
| impeller_8swept | 4 blends | +0.046% | 495,912 -> 421,534 (-15%) | 589 s |
| KFL08 housing | 1 blend | +0.020% | 333,166 -> 286,753 (-14%) | 68 s |
| holeplate_r2 | 2 holes | -0.067% | 98,860 -> 86,460 (-13%) | 137 s |
| tee_reducing | 5 | -0.0002% | 313,945 -> 280,162 (-11%) | 165 s |
| Schenkel (rerun) | 3 | -0.022% | 661,448 -> 595,949 (-10%) | 375 s |
| PVC elbow | 1 blend | -0.002% | 317,523 -> 312,554 (-1.6%) | 112 s |
| Nema-17 | 2 blends | -0.040% | 139,831 -> 138,836 (-0.7%) | 76 s |

The other 31: no candidate 9; nothing inside the budget 12 (including nist_stc_06, out of clock at 593 s);
too large even at 500k 7 (the manifolds, KP08, lbracket_d, ctc_03, ctc_04); mesher 2 (blower: no tetrahedra;
ftc_07: its trimmed original meshes to 3.19M tets against an estimate of 482k - the estimate ignores curvature
refinement); no trimmed end faces to load 1 (DN15).

**Next, in order.** (1) Live: tee_dn50_8b on the deployed worker (2 physical cores) for real times; impeller_8swept,
nist_ctc_05 and Schenkel are the ones near the 600 s line. (2) Skip the check where the plan says it cannot pay:
planning the all-candidates part costs 1-13 s, and Nema-17 / PVC elbow spent 76-112 s for under 2%. (3) A tet
estimate that sees curvature refinement (a 2D mesh first), so a part like ftc_07 is refused in seconds, not minutes.

## 2026-11-30 (evening) - live: a squared inside fillet doubled the mesh; no removal may leave a sharp inside corner

**Live on dev-raymond** (deploy run 46513486202, commit 05384759), tee_dn50_8b, standard load, test account:

| run | simplify | removed | planned | built | time |
|---|---|---|---|---|---|
| `3351d6e5` | ticked | 8 holes + 1 inside fillet (r 4), est. 0.000% | 709k | 620k cells | 8 min 19 s (check ~3.5 min) |
| `3fc96463` | unticked | - | 371k | 323k cells | 3 min 41 s |

The simplified run was WORSE. Its `fea_plan.json` says why: squaring the fillet left a 90-degree inside corner,
188 mm long. The plan's rules cap it (PLAN-fea-5, 1.5 mm) - planned without the AI step that file reads 294k, so the
corner alone is cheap - but the AI step (AI-fea-1) then saw a "static stress raiser" and refined every remaining
fillet to 10 elements per quarter-turn (0.63 mm against 1.05) and the holes to 0.94 mm against 1.57; on the
unsimplified part it refined nothing. The stiffness check cannot see any of this: a sharp inside corner barely
moves stiffness, and it is a stress singularity in the customer's stress analysis.

**So the payoff column of the entry above was measured without the AI step and credits removals that make
corners.** BRepOffset_Analyse counts the inside corners exactly as the plan does (Nema-17 6 -> 8, live tee 0 -> 1).
Seven of the sixteen kept sets added inside corners: Ahmed x3 (+4 each - every Ahmed blend is an inside fillet, so
their -85% was all corners), nist_ctc_01 (+6), both tees (+1), and Nema-17 (+2, from two CONVEX rounds: the faces
beside a removed round were extended until they met at 127 degrees).

**The rule now** (`simplify.eligible`, `simplify.corner_making`): an inside fillet is never a candidate, and a
removal that leaves more inside corners within two radii of it than were there before is put back, the rest removed
again from the original. The one-signed bound now checks containment by Boolean too, as the mixed one did.

Rerun (worker image, 4 CPUs): tee_dn50_8b 8 holes in 95 s, planned 370,613 -> 324,329 (-12%), no corner;
tee_reducing 4 holes in 92 s, 313,945 -> 292,375 (-7%); Nema-17 refused in 0.6 s ("every removal would leave a sharp
inside corner"); nist_ctc_01 and Ahmed x3 refused (nothing else to remove); the heat sink unchanged (24 rounds, no
new corner). **The corpus stands at 11 of 47**: heat sink, KFL08, PVC elbow, SK08, Schenkel, nist_ctc_05,
holeplate_r2, impeller_6radial, impeller_8swept, tee_dn50_8b, tee_reducing - none adding an inside corner.

**What this does not settle.** The AI step is a model's decision; it may refine an unsimplified part one day and
a simplified one the next. The honest measure of payoff is the built mesh of the run with and without, on the
deployed product, which is what the next live pair must read.

**Next, in order.** (1) Push, deploy, and rerun the live pair on tee_dn50_8b (holes only now). (2) The same pair on
impeller_6radial (-41% planned, the largest remaining). (3) Skip the check where the plan says it cannot pay.

## 2026-11-30 (night) - the live tee again: the AI step, not the geometry, sets the mesh

**The run.** deddf24da on dev-raymond, tee_dn50_8b with "Simplify for faster solves" ticked (run 9abe36af). The
check removed the 8 holes and nothing else (0.004% of a 0.10% limit, no inside corner). The plan was 834k elements,
the mesh 728k cells, 9 min 22 s - against 371k / 323k / 3 min 41 s unticked (run 3fc96463). Worse than the run
with the corner.

**Why.** The AI step (engines/fea_ai, AI-fea-1) refined all 19 hot spots of the simplified part ("branch transition
fillet is a static stress raiser", "hole edge can govern local static stress"); on the part as uploaded it refined
none ("no loaded face or critical region was identified"). Its brief carries nothing about simplification. The
decision cache runs in `reuse`, keyed by the brief, so each geometry gets ONE model answer, replayed forever: the
ticked and the unticked run are two independent draws, and on this part they fell opposite ways.

**Same decision, both geometries** (the product's planner, `choose_plan`, with no AI choice and with every hole,
fillet and notch zone refined; the tee's two cells reproduce the live estimates exactly):

| part | no AI refinement | every hot spot refined | AI swing on the original |
|---|---|---|---|
| heat sink | -17.0% | -17.0% | x1.00 |
| KFL08 | -13.9% | -7.7% | x1.39 |
| PVC elbow | -1.6% | -0.1% | x1.80 |
| SK08 | -44.4% | -34.4% | x1.52 |
| Schenkel | -9.9% | -23.4% | x1.48 |
| nist_ctc_05 | -23.7% | -29.0% | x2.30 |
| holeplate_r2 | -12.5% | -15.2% | x2.87 |
| impeller_6radial | -41.4% | -56.6% | x2.84 |
| impeller_8swept | -15.0% | -20.1% | x2.90 |
| tee_dn50_8b | -12.5% | -15.6% | x2.66 |
| tee_reducing | -6.9% | -9.7% | x2.24 |

Simplification pays on all 11 under either choice. The AI's own choice moves the plan by up to 2.9x, so a
with/without pair on the live product measures the model's coin flip unless both runs get the same judgement.

**The fix this points to (not built).** When the run's geometry is a simplified one, ask the AI about the part as
uploaded - the same brief, so the same cache key and the same answer as an unticked run with the same words - and
carry its zone choices onto the simplified part's zones by location and kind (a choice on a removed feature
drops). Ticking simplify then never changes the AI's judgement, and the table above is the payoff. It sits at the
AI call in engines/fea_driver (FA.decide) and needs one extra measurement of the original.

**Blocked.** The dev-console test account is out of credits; fresh draws (to tell chance from a systematic lean)
need the credit gate off for the raymond slug (repository variable API_EXTRA_ENV_RAYMOND) or a grant.

## 2026-11-30 (late night) - one AI judgement for the part, simplified or not (AI-fea-10)

**Built.** `engines/fea_ai_simplified.py`, called from `engines/fea_driver` just before the AI step when the run
carries `simplify_lineage`. It stages and measures the geometry the simplification replaced (1.1 s on the tee; the
measure cache usually has it from the stage card), asks the AI step about it with the brief an unticked run sends
(same decision-cache key, same answer), and carries each zone and micro-detail choice to the simplified part's zone of
the same kind with exactly the same faces (faces matched by kind, area and centre - cad/face_map's tolerances). The
carried answer goes through the plan step's `kept` path, so fea_ai checks it on the simplified brief as it checks any
saved answer. Anything missing (no original on the worker, an assembly, no answer) falls back to asking on the
simplified part, as before. It also closes a latent mismatch: the plan step's answer (NOTE-26) was made on the upload
and would have been checked against the simplified part's renumbered ids.

**On the real tee** (worker image, no model): 34 of 44 original faces match; all 19 of the simplified part's hot-spot
zones carry from the original, and the 8 removed holes drop. A refine-everything answer carries 19 choices and drops 8.

**Gates.** lint, typecheck (0 new), check-fast 63 passed, 414 unit tests (`fea_driver or rules or fea_ai or simplif
or decision_record`), 10 new in `tests/unit/engines/test_fea_ai_simplified.py`.

**Next.** Live: the ticked tee should now reuse the unticked run's cached "refine nothing" (same words, same brief) and
plan about 324k (-12.5%). Still blocked on the test account's credits.

## 2026-12-01 - live: the simplified tee plans and builds smaller with one AI judgement

`1b4ff2669` on dev-raymond (credit gate off for the slug: repository variable API_EXTRA_ENV_RAYMOND), tee_dn50_8b,
ticked, the same words as the unticked run 3fc96463. Run f6a92d59: the AI section reads `source: the part as
uploaded`, carried from key 48bc49f51efc506b - the unticked run's own key, so its "refine nothing" was replayed, not
re-drawn; 34 faces matched, nothing to carry or drop.

| tee_dn50_8b | planned | built | check | design | mesh | review |
|---|---|---|---|---|---|---|
| unticked (3fc96463) | 371k | 323k cells | - | 0:11 | 2:17 | 1:06 |
| ticked, before AI-fea-10 (9abe36af) | 834k | 728k cells | ~2:00 | 0:25 | 3:07 | 1:23 |
| ticked, AI-fea-10 (f6a92d59) | 324k | 282k cells | ~2:07 | 0:08 | 2:17 | 0:56 |

-12.7% built cells, as the planner said (-12.5%). On this part the run itself is not faster: the check costs about two
minutes and the 282k mesh took the same 2:17 to build as the 323k one; the saving is the customer's solve. (The
console's 9:49 for f6a92d59 includes about four minutes waiting for a worker after the redeploy.)

## 2026-12-01 (later) - live: SK08 builds a third smaller and runs faster; the impellers no longer simplify

**impeller_6radial was not a live test.** Ticked (run dfc40beb) it was refused before any check: its only candidates
are 12 inside (blade-root) fillets, which the inside-corner rule always keeps, and one slot end that is never
removable. Rerunning the current code on the 11 parts the "evening" entry listed: 9 still simplify. impeller_6radial
has no eligible candidate; impeller_8swept's convex rounds change stiffness by 0.11% (over the 0.10% budget). The
impeller rows of the "night" table were planned on simplified files made before the rule. **The corpus stands at 9 of
47**: heat sink, KFL08, PVC elbow, SK08, Schenkel, nist_ctc_05, holeplate_r2, tee_dn50_8b, tee_reducing.

**SK08** (the largest remaining planned saving, -44%), same words both runs:

| SK08 | planned | built | check+engine | design | mesh | review | total |
|---|---|---|---|---|---|---|---|
| unticked (c790856b) | 152k | 128k cells | 0:05 | 0:11 | 2:13 | 1:13 | 3:43 |
| ticked (465ba114) | 100k | 84k cells | 0:18 | 0:05 | 1:13 | 0:58 | 2:34 |

One hole removed (0.001% of a 0.10% limit). -34% built cells, and the run itself 31% faster with the check included.
The AI step's judgement was the upload's (key 44a7d8874af4eb0b, AI-fea-10): it refined 7 zones there; 5 carried, the
removed hole (H7) and a corner whose faces the removal changed (C2) dropped - that corner keeps the rules' own cap
(PLAN-fea-5).

## 2026-12-01 (night) - live: nist_ctc_05 and the heat sink build smaller but run slower; inch originals now carry

Same words both runs, unticked first:

| part | built | check+engine | design | mesh | review | total |
|---|---|---|---|---|---|---|
| nist_ctc_05 unticked (3d644dd2) | 721k cells | 0:07 | 0:46 | 3:28 | 1:20 | 5:43 |
| nist_ctc_05 ticked (aefb3649), 13 holes + 2 fillets, 0.069% | 549k cells | 5:59 | 0:28 | 2:46 | 1:32 | 10:46 |
| heat sink unticked (f3109d43) | 142k cells | 0:06 | 0:01 | 2:03 | 1:15 | 3:26 |
| heat sink ticked (054b2bcb), 24 fillets | 119k cells | 1:00 | 0:04 | 1:53 | 1:12 | 4:08 |

-24% and -16% built cells, but the run is slower: the check (one solve pair per removed feature) costs ~6 min on
nist_ctc_05 against 42 s saved meshing. The cells saved are the user's own solve, which these totals do not include.
A cap on what the check costs (or a payoff gate) is the open decision.

**Inch originals did not carry (fixed).** nist_ctc_05's carry matched 0 faces and dropped all 6 micro choices. The
original was staged at its interpretation's scale_to_metres (0.0254), but the reader has already applied the file's
inches, so the run stages at 0.001 (cad/staging: from_occ_transfer). Staged 25.4x too large, it had a different
brief (so not the unticked run's decision) and no face could match. engines/fea_ai_simplified now takes the run's own
staging factor; offline on the same two files 120 faces match. Millimetre parts (tee, SK08, heat sink: 155 matched)
were unaffected.

Live after the fix (run 32b64236, deploy 46789298097): the carried judgement's key is b61c69ec91341734, the
unticked run's own (3d644dd2), against 6995934191b2d991 before; 120 faces matched, 4 of the 6 micro choices carried,
M5 and M6 (on removed features) dropped. Built 549k cells as before; check 6:04, mesh 2:48. The run total (14:22)
also holds ~4 min of fresh-fleet start after the redeploy, outside the stages.

## 2026-12-02 - the check gets its own 120 s clock (CAD_SIMPLIFY_CHECK_S)

Where nist_ctc_05's 6 min went (worker image, 4 CPUs, 16 GB): driver 29 s, the bound (1.36%, over budget) 43 s,
20 features' pieces two at a time 250 s, the package 27 s. The pieces scale with the feature count, and the mesh the
check saves does not: 42 s here. So the check now has its own clock, CAD_SIMPLIFY_CHECK_S = 120 s, started at the
check, inside the attempt's 600 s. A feature not verified by then stays in the part; nothing unverified is removed.

The first try under the clock lost everything on nist_ctc_05: one hole verified, then the package check (that hole
removed - nearly the original, 40 s) ran out of a reserve sized on the driver (1.5 x 25 s). Once the bound has
solved the original, the package is reserved 1.5 x the larger of the driver's and the original's solves
(PACKAGE_RESERVE_LARGER); without the bound it is 2.5 drivers as before. A check the clock stopped now says so
("could not verify the removals within its 120 s limit") rather than "accepted no removed feature".

| part (local) | check before | under the clock | kept |
|---|---|---|---|
| nist_ctc_05 | 349 s, 15 removed | 69 s | nothing (no time for a piece after the reserve) |
| tee_dn50_8b | 88 s | 88 s | the 8 holes, as before |
| heat sink | 48 s | 48 s | every fillet, as before |
| SK08 (live) | 18 s | - | unchanged |

Live under the clock (deploy 46811107548, same words as before):

| run | check+engine | design | mesh | review | total | result |
|---|---|---|---|---|---|---|
| nist_ctc_05 ticked, before the clock (aefb3649) | 5:59 | 0:28 | 2:46 | 1:32 | 10:46 | 15 removed, 549k cells |
| nist_ctc_05 ticked, under the clock (07cbbb12) | 1:42 | 0:22 | 3:27 | 1:19 | 8:54 | nothing removed, 720k cells |
| nist_ctc_05 unticked (3d644dd2) | 0:07 | 0:46 | 3:28 | 1:20 | 5:43 | 721k cells |
| heat sink ticked, under the clock (b4f57395) | 1:20 | 0:04 | 2:23 | 1:14 | 5:02 | 24 fillets removed, 120k cells |

nist_ctc_05's total includes 2:03 queued for the freshly deployed fleet (created 04:59:26, started 05:01:29); its
stages sum to 6:50, so a ticked run that removes nothing costs ~1:40 over an unticked one, not 5 min. The page said
"Removing the features would change the result too much" - wrong for a check its clock stopped. The check now
records `check_out_of_time` (features whose own solves it stopped) and `check_stopped` ("driver" or "package"), and
pipeline/simplify_result says "The simplification check could not finish within its 120 s limit" for those, and
counts the unreached features apart when some others were measured.

Live after the wording fix (run 9f4756a8, deploy 46822771853): the page says "The simplification check could not
finish within its 120 s limit, so the part was meshed as uploaded."; the API section carries out_of_time 20,
checked_count 0. Check 1:42, 719k cells; the 9:09 total again holds 2:14 queued for the fresh fleet.

## 2026-12-02 (later) - the check twice as fast, every estimate the same

Profiling one nist_ctc_05 piece (21k tets, 5.7 s): 16 CG iterations 3.7 s, most of it threads waiting on locks;
each 100k-entry vector norm 5 ms where it needs 0.1 (BLAS sized to the host oversubscribing the solver's own
threads). Changed (cad/simplify/verify): pieces run four at once on ONE solver thread each (PIECE_JOBS 4,
PIECE_THREADS 1), whole-part solves keep four (WHOLE_THREADS), and every solve child runs BLAS/OpenMP at one thread
(CHILD_ENV). Measured on nist_ctc_05, no clock, the worker image pinned like an e2-standard-4 (2 cores + their
hyperthreads):

| configuration | check | pieces | kept |
|---|---|---|---|
| before (2 pieces x 4 threads, BLAS free) | 176 s | 113 s | 15 |
| 4 pieces x 1 thread, everything 1 thread | 131 s | 65 s | 15 |
| 2 pieces x 2 threads, BLAS 1 | 124 s | 75 s | 15 |
| **now** (4 pieces x 1, whole parts x 4, BLAS 1) | **94 s** | 52 s | 15 |

Every feature's estimate identical to the 7th digit in all four; the package's measured change agrees to 9 digits
(0.069371%). Under the 120 s clock (same pinning):

| part | before | now |
|---|---|---|
| nist_ctc_05 | nothing (no time for a piece) | 13 kept in 96 s, 0.032%; 6 not reached stay |
| Schenkel | nothing | nothing in 72 s: 3 fillets' regions need ~580k tets (over 500k), 3 holes' pieces stopped |
| nist_stc_06 | nothing | nothing, 120 s |

The corpus under the clock (unpinned run before this change): SK08 20 s, KFL08 72 s, PVC elbow 93 s, holeplate_r2
101 s, tee_reducing 89 s, tee_dn50_8b 88 s, heat sink 48 s all still simplify; with nist_ctc_05 back that is 8 of
the 9 (Schenkel the one lost to the clock).

**What the user's own solve gains.** The two decks delivered for nist_ctc_05 (mesh.inp), solved by the check's
iterative solver (cad/simplify/fe_solve) under one clamp-and-bend load on the whole part (1% end bands of the
longest axis, the far end moved 0.1% of the length along the second), on e2-standard-4-like cores:

| delivered deck | C3D10 | nodes | solve | CG its | strain energy |
|---|---|---|---|---|---|
| unticked (3d644dd2) | 721k | 1.10M | 75.5 s | 42 | 1.068933e-05 |
| ticked, 15 removed (aefb3649) | 549k | 0.85M | 57.3 s | 37 | 1.066771e-05 |

-24% on the solve itself. The energies differ by 0.20% - not a check of the 0.069% estimate: the two are different
meshes (different sizes; that ticked run predates the inch fix, so its micro refinement differed too) and the end
bands catch different nodes (549 against 561 clamped), so mesh-to-mesh differences of this order are expected.

**The merge with main left two Alembic heads** (main's 0026_review_item_change_origin and our 0026_simplified_cad,
both behind 0025), and the deploy's migration job refused it - nothing rolled out. As 0025_repair_bypass_reconcile
did for 0023: main's 0026 goes first, ours keeps its applied id behind it, and 0027_review_origin_reconcile writes
main's constraint on a database that ran ours first (raymond), where Alembic will never run main's 0026.

**The pieces' memory.** Four pieces at once could, in principle, be four pieces near the 500k cap (one whole-part
solve fits 16 GB; four would not). verify.TetBudget lets the pieces running at once hold at most max_tets estimated
tets together: nist_ctc_05's pieces (7-31k each) run four at once unchanged (151.7 s against 151.9 s with the
budget off, same load), and a large piece runs alone.

## 2026-12-02 (afternoon) - the corpus under the clock, and a clock on the removal

**The corpus, clean** (all 47, the code at 3d810751c frozen, three e2-standard-4-like containers): **8 of 47 simplify**
- heat sink, PVC elbow, SK08, holeplate_r2, tee_dn50_8b, tee_reducing, KFL08, nist_ctc_05. Schenkel is the one lost
since the 9 (its holes now measure over the budget; its fillets' regions are too large to solve). The 39 others: no
candidate feature 14; every feature checked and over the budget 13; the part too large for the check 6; the check's
clock 5 (nist_ftc_07, nist_ctc_04, nist_stc_06, impeller_8swept, impeller_12swept); the driver solve failed 2; every
removal leaves an inside corner 1. (A first screen was void: it read the live tree while verify.py was mid-edit, and
its solve children died on a SyntaxError. Screens now mount a git-archive snapshot.)

**The removal had no clock.** nist_ftc_07 took 289 s against a 120 s check: 168 s of it in remove_features, before
the check - the one-call defeaturing failed, then 15 single-feature kernel calls on the whole part at ~10 s each (12
of them changing nothing). CAD_SIMPLIFY_REMOVE_S = 60 s: no kernel call starts after it (one in flight finishes), a
feature not tried stays in the part, and a part that lost every feature to it says so ("could not be removed within
its 60 s limit"). nist_ftc_07: 289 s -> 81 s, refused either way. The 8 that simplify are unchanged (same features,
48-68 s each).

## 2026-12-02 (evening) - the live worker's times, and a check that wastes less of them

**Live, with the new `seconds`** (8e20ccf3c on dev-raymond, ticked, the same words as before):

| part | outcome | remove | check | driver mesh | driver solve | driver tets |
|---|---|---|---|---|---|---|
| tee_dn50_8b | 8 holes removed, 0.004% | 3.9 s | 96.1 s | 17.3 s | 28.3 s | 203k |
| nist_ctc_05 | refused: the 120 s clock | 2.5 s | 88.5 s | 10.2 s | 14.8 s | 118k |

The same jobs at the local e2-standard-4 pin: nist's driver 4.6 + 6.8 s, the tee's check 44 s. **The live worker is
2.2x slower per solve** - as its cores would make it (older server parts at 2-3 GHz against this Ryzen's 5.2 GHz); contention from the geometry_checks container on the same VM is not ruled out.
Local timings must be doubled to predict live ones. nist refused with 32 s of its clock still unspent and
`out_of_time: 20`, `checked: 0`: the driver and the original took ~65 s one after the other, and what was left was
less than the 1.5 x 35 s reserved for the package check, so no piece started.

**Where a check's time goes** (nist_ctc_05, local pin, one job at a time): a piece's child spends 1.0-1.5 s of its
2-4 s before meshing - interpreter, OpenCASCADE (0.36 s, for the CAD volume), scipy, gmsh - and the 40 pieces pay it
40 times. The driver and the original are independent solves made one after the other (10.4 + 17.4 s; side by side
21 s). The pieces' geometry (OpenCASCADE, the parent) waited for both.

**Two changes, no answer changed:**
- **The original solves beside the driver**, and the pieces' regions are cut in the parent while both solve
  (`_drive`, `_cut_pieces`); the bound reuses that original. Only when the two estimates fit one solve's memory
  (`max_tets`) together - the tee's (268k + 263k estimated) do not, and stay one after the other - and only in the
  driver's usual mesher mode.
- **Pooled piece children** (`ChildPool`): a piece runs in a kept child (`--serve`, one spec per line, its answer
  written as a fresh child's is), so the start is paid once per child. Same bounds: a job past its budget kills the
  child's group; a child that dies or answers anything else is dropped, and only a clean answer puts a child back.
  Whole-part solves keep a fresh child (one holds gigabytes). `malloc_trim` after each job.

| check, local e2 pin, 120 s clock | before | overlap | + pool |
|---|---|---|---|
| nist_ctc_05 (15 kept) | 93.2 s | 85.8 s | 74.0 s |
| tee_dn50_8b (8 kept) | 43.9 s | 43.6 s | no pieces |
| heat sink (24 kept) | 17.4 s | 13.0 s | no pieces |

The same features kept and the same estimates to 1e-11 in every column. At the live 2.2x, nist's check needs ~160 s,
still over its 120 s; this narrows the gap, it does not close it.

**The reserve, re-sized.** The package check's reserve was 1.5 x the original's solve time. Side by side, each solve
runs 1.23-1.46x slower than alone (four readings, nist and heat sink), and the package solves alone, so a reserve on
the side-by-side time would have taken back what the overlap saved - live, enough again to start no piece on nist.
It is now sized on the time alone (`SIDE_BY_SIDE_SLOWDOWN = 1.25`).

**A clock on the regions' cutting.** Rescreening the five parts the clock refused: impeller_12swept now refuses at
64 s (was 113 s; the original and driver side by side, then no room for its large pieces), impeller_8swept at 71 s
(was 85 s), nist_ftc_07 and nist_stc_06 as before. But nist_ctc_04 took 150 s (was 122 s): its driver meshes to 2.3M
tets and is refused, while the parent cut regions for 138 s - one uninterruptible kernel call on the whole part per
feature, with no clock between them, and holding the interpreter lock, which delays the solve children's time-outs.
The cutting now reads the clock and the driver before each feature (a feature not cut is out of time); nist_ctc_04
126.6 s.

**The corpus, rescreened** (6462dec54 frozen, all 47, three e2-like containers): the same 8 of 47 simplify with
identical kept feature lists, and every refusal is the same as the clean screen's (nist_ftc_07 now stops at the
removal clock, as above). The screen's 47 attempts took 1312 s against 1454 s.

**Live, the overlap** (2927e76f0): nist_ctc_05's check 88.5 s -> 57.4 s, the engine stage 1:38 -> 1:07 - and still no
piece started. The driver's meshing (one thread) took the same time beside the original (10.0 s against 10.2), but its
solve took 30.5 s against 14.8: two four-thread solves on the worker's four vCPUs ran each 2.06x slower than alone,
not the 1.25x of the local pin, and the reserve sized on those times left the pieces nothing. Side by side, each now
solves on half the threads (two on two physical cores lose nothing: 10.8 s against 10.4 locally; side by side 1.21
and 1.18x, `SIDE_BY_SIDE_SLOWDOWN = 1.2`), and the run's `seconds` carry the original's solve too, so the live
slowdown is read rather than assumed.

## 2026-12-02 (night) - live, the pieces start; and the package check's own noise

**Live (cc04979e5), nist_ctc_05:** with half the threads each, the driver's solve took 18.6 s beside the original (was
30.5 s on four threads; 14.8 s alone) and the original's 28.4 s, and the pieces started: hole2 and hole3 were checked
(+0.0027%, -0.0032%), 18 features ran out of the clock. Then the package of those two measured **+0.1076%**, over the
0.10% budget, and nothing was kept. Reproduced locally with exactly those two pieces: the same +0.1076%.

**That reading is impossible.** Filling holes adds material, and under displacement control W can only grow, so the
change must be <= 0. Mesh-to-mesh noise, measured (the trimmed original and the two-hole package, each at h x 0.98, 1,
1.02):

| part | package | h x 0.98 | h x 1 | h x 1.02 | original alone across the three |
|---|---|---|---|---|---|
| nist_ctc_05 | hole2 + hole3 | -0.0041% | **+0.1076%** | -0.0070% | 0.29% |
| heat sink | all 24 | -0.0124% | -0.0066% | +0.0012% | 0.036% |
| tee_dn50_8b | all 8 | -0.0014% | -0.0014% | +0.0007% | 0.0074% |

Pairing the package with the original at the same size cancels most of the noise, and on the tee and the heat sink what
remains is a hundredth of the budget. On nist_ctc_05 the whole-part solves themselves move 0.29% with a 2% change of
size, and one paired reading in three was off by the whole budget: there the package check decides by chance - it can
refuse two harmless holes (as live), and in principle accept a package over the budget. The ledger still bounds the
sum of the members (<= the budget), so the exposure is the interaction excess the package check exists to catch.

**Next (not built).** A package check whose noise is measured, not assumed: re-measure at a second mesh size when the
first reading has the impossible sign for a one-signed package or lies near the budget, and decide only when the
readings agree; or check interactions only within clusters of features whose regions overlap, in a local piece (finer,
far less noisy) - features apart do not interact to first order. Either is a change to the rule that the package
decides, and both cost solves the live clock does not have on nist_ctc_05.

**Built, the honest half of it.** A one-signed package that measures the impossible way by more than a tenth of the
budget (`PACKAGE_SIGN_TOL`) is now NOT MEASURED (`noise` set) rather than over the budget - the outcome is the same, a
refusal, and the customer is told why: "Checked 2 holes with a local simulation. Each changes stiffness by less than
0.10% on its own (largest 0.0032%), but the whole-part check of them removed together is not precise enough on this
part to confirm it." A package truly over the budget still reads "measured +x% (limit 0.10%)". The re-measurement that
could rescue such parts is the open item above.

**Live, the rest (cc04979e5):** the heat sink simplifies (24 fillets, 0.002%) with a 36.3 s check, the original solved
beside the driver (driver 6.6 + 14.7 s, original 8.4 + 22.3 s). The tee simplifies (8 holes, 0.004%) with a 102.9 s
check: its pair is over the side-by-side memory limit, so its driver (18.0 + 30.6 s) and original still solve one after
the other.

**Live again (54ed3436f), nist_ctc_05:** the same two-thread side-by-side solves took 28.2 s (driver) and 33.4 s
(original) where an hour earlier they took 18.6 and 28.4, and this time no piece started (check 55.6 s, `out_of_time:
20`). The worker's times move by half from run to run - it shares its VM with the geometry_checks workers and the
stage's background sizing, which the worker logs would show (gcloud reauth pending). On this worker nist_ctc_05 sits on
the edge of its 120 s clock either way; the noise wording was proved locally and in unit tests, not live.

## 2026-12-02 (late night) - a package read against its sign is measured again; on nist_ctc_05 it is bias, not noise

**Built (`verify._remeasure`).** A one-signed package that reads the impossible way (`_against_its_sign`) is measured
again: the trimmed original and the package at 1.02 and then 0.98 x the driver's mesh size (`PACKAGE_REMEASURE`), each
pair side by side on half the threads when both fit the solve memory. It is decided only when every new reading is
possible for its sign and they agree to a quarter of the budget (`PACKAGE_AGREE_TOL`), and then on the larger of them.
The first pair to read the impossible way again ends it. It is not started unless the clock holds both pairs, because
one reading alone cannot show that the meshes agree. A part whose package reads its own way, even over the budget, is
never measured again. The result section times each pair (`seconds.remeasure`), and a refusal after both pairs says
"... not precise enough on this part to confirm it, even measured again at two other mesh sizes."

**nist_ctc_05, locally (worker pin, 120 s check).** This run reached fifteen accepted features (the earlier live runs
reached two). Together they read **+0.0694%**, the impossible way. The re-measurement needed 2 x 25 s and had 37 s
left, so it did not start, and the part is refused. Before `45324399e` the same reading (0.069% < 0.1%) was accepted.
So the honest refusal costs nist_ctc_05 its simplification locally: the 47-part rescreen of this build differs from
the last one in that one part only.

**Given 240 s instead**, the re-measurement read **+0.0882%** at 1.02 x the size, against its sign again, and stopped.
I first read this as a bias of the whole-part mesh around the holes. **That was wrong** (see the next entry): moving
the end trim by about 0.1 mm made the same fifteen features read **-0.0202%**. The whole-part readings of this part
move by about 0.1% with any small change of its meshes, and the two nearby sizes happened to move the same way. The
rule still did what it should: it did not decide on readings that contradicted the physics.

| run | package | 1.00 h | 1.02 h | 0.98 h | outcome |
|---|---|---|---|---|---|
| live cc04979e5 | hole2 + hole3 | +0.1076% | (-0.0070%, bench) | (-0.0041%, bench) | would rescue if time allowed |
| local, 120 s | 15 features | +0.0694% | not started (37 s left of 50) | - | refused |
| local, 240 s | 15 features | +0.0694% | +0.0882% | not solved | refused |

**Rescreen (47 parts, three pinned containers):** identical to the last rescreen except nist_ctc_05 (above). The total
was 1432 s against 1313 s, spread a few seconds per part with no part's outcome or check path changed. The machine was
running other jobs meanwhile.

**What would rescue nist_ctc_05:** a package check finer than the whole-part mesh, which the clock cannot afford, or
the cluster-local check (features apart do not interact to first order, so measure interactions only where regions
overlap, in a piece at h/2). KP08's 1.16x, the one case that made the package decide, was 0.138% against a sum of
0.119% on a part whose own noise floor is 0.063% (DEVLOG 2026-11-21), so it is weak evidence of interaction.

## 2026-12-02 (late night, later) - the standard load is placed on the part's real extent

**The bug.** `bbox_of` is OpenCASCADE's quick box, which reaches a B-spline's control points. DN15_Stamped_Flange's
round edge is a B-spline: its quick box is +-51.4 where the part ends at +-47.5, so the 3% end trim (+-48.3) cut
nothing. Every driver, in all three mesher modes, then failed with "no trimmed end faces to load" (82 s locally, the
whole 120 s clock live). The load case is now built on `tight_bbox_of` (`BRepBndLib.AddOptimal`, the quick box as
fallback), in `simplify._load_case` and in `verify_package`'s default. The part's diagonal, and with it h, still comes
from the quick box, so no other part's mesh size moves. A trimmed part with no flat face on each end cut now abstains
before any mesh (`_has_end_faces`, the same test `_driver_pick` makes on the mesh), and that failure is never retried
in another mesher mode.

**Which corpus parts it moves** (all 47 scanned; the other 41 have the same cut planes to 1e-4 of their length, so
their screens cannot change):

| part | load case | before | after |
|---|---|---|---|
| DN15_Stamped_Flange | trim moved 3.9%, ends now exist | driver failed, no end faces (82 s) | the driver meshes (391k tets) but its solve does not finish inside 120 s: out of time |
| PVC_90d_Elbow_32mm | longest axis X -> Y (a near-tie the quick box broke wrongly) | kept blend9 | kept blend6 (bound 0.074%, 51.6 s) |
| KFL08 housing | trim moved 0.23% | kept blend4 | kept blend4 |
| Hirth joint | axis changes | no candidate | no candidate |
| nist_ctc_03, nist_ftc_07 | no end face under either box | refused (too large; removal clock) | the same |

## 2026-12-03 - the mesh's size includes what curvature refines; nist_ctc_04 refused in 9 s, the tee's pair side by side

**The estimate was off up to 8x.** `estimated_tets` counts the part's volume at h (half the thinnest wall). The
check's mesher also refines every curved face to 12 elements a turn (`Mesh.MeshSizeFromCurvature`), which the volume
does not see. Meshed originals against the estimate, 23 corpus parts: from 0.63x (SHF08) to 8.2x (impeller_12swept);
nist_ctc_01 8.0x, DN15_Stamped_Flange 6.5x, holeplate_r2 6.1x, KFL08 6.1x, nist_ctc_05 3.1x. The estimate decides
whether the original solves beside the driver (the pair must fit the 500k-tet solve limit), so DN15's 409k + 440k
tets ran side by side as "68k each", while the tee's 199k + 203k were kept apart as "263k each".

**`mesh_tets`** = 0.75 x the volume estimate + 19 x the surface triangles curvature adds (`refined_triangles`: on
each curved face, size 2 pi r / 12 at its median curvature radius over a 3 x 3 sample, where that is under h). Fitted
on the same 23 parts: log error 0.38 rms (x1.47) against 1.00 (x2.7). Worst now 0.31x (holeplate_r2, whose many close
holes keep the whole plate fine) and 2.2x (KFL08). It costs 0.01-0.04 s a part. It is used for:
- the side-by-side decision and the re-measurement's pairs: the driver's and the original's mesh_tets must fit
  together;
- a new early refusal when the simplified part's or the ORIGINAL's mesh_tets is over 1.5x the limit (every kept
  removal solves the original). The 1.5 leaves room for the fit's 2.2x worst over-estimate. The old volume-only gate
  stays as it was. The pieces' memory budget still uses the volume estimate, because changing it changes how many
  pieces run at once, which needs its own timing.

**Rescreen (47 parts, three pinned containers)** against the last screen, with the load-case fix as the baseline for
its six parts:

| part | before | after |
|---|---|---|
| tee_dn50_8b | kept 8 holes, 54.9 s (pair one after the other) | the same, **33.9 s** (side by side) |
| tee_reducing | kept 4 holes, 65.0 s | the same, **42.5 s** |
| PVC_90d_Elbow | kept blend6, 51.6 s | the same, 41.9 s |
| nist_ctc_04 | out of time at 120 s (135.7 s total; its original meshes to 1.33M tets) | **refused in 8.7 s**: "needs about 844106 tets ... finer on its curved faces" (after the original gate, rerun alone) |
| nist_ctc_05 | refused (package +0.0694%, against its sign) | **kept 15 features**, package -0.0202% |
| Schenkel, impeller_12swept, KFL08 | refused / kept as before | the same, 11-19 s slower (pairs now one after the other: Schenkel's is 532k tets) |

Total 1465 s -> 1404 s before the original gate (nist_ctc_04 alone then saves another 127 s). No other outcome changed.

**nist_ctc_05 is the noise again.** Its tight box moved the end trim by under 1e-4 of the part's length (about 0.1 mm).
The original then meshed to 173,543 tets instead of 167,458, and the same fifteen features read -0.0202% (possible
sign, inside the budget) where they had read +0.0694% and +0.0882%. The per-feature ledger (pieces at h/2) sums to
about -0.08%. So the accept now agrees with the ledger, but on this part the whole-part package check is about as
precise as the budget itself. Whether it accepts depends on sub-millimetre geometry. The cluster-local check (DEVLOG
2 Dec, late night) is the way to make it not depend on that.

## 2026-12-03 (later) - the package measured locally as well: clusters of overlapping features in one piece each

**The experiment** (`scratchpad prof/cluster_exp.py`, bench only, 16 vCPU). Each part's kept features were grouped
by overlapping regions (transitively). Each cluster was measured in one piece at the pieces' size, with all its
members removed together and the package (the part with those features removed) as the driver. The cluster-local
package is the clusters' estimates plus the lone features' own, summed. It was compared with the whole-part package
(original against package) at several mesh sizes. Changes are in % of the part's stiffness:

| part | clusters | cluster-local | sum of members | whole at h | finer whole solves |
|---|---|---|---|---|---|
| nist_ctc_05 (15 features) | 4 (3, 4, 5, 3) | -0.082 | -0.114 | -0.177 / -0.071 / -0.105 (1.00 / 1.02 / 0.98 h); elsewhere +0.069, +0.088, -0.020, -0.011 | -0.039 (h/1.5), **-0.071 (h/2)** |
| tee_dn50_8b (8 holes) | 1 (all 8) | -0.0014 | **+0.0376** | -0.0042 | -0.0024 |
| tee_reducing (4 holes) | none | +0.0009 | +0.0009 | +0.0001 | -0.0001 |
| holeplate_r2 (2 holes) | none | -0.064 | -0.064 | -0.069 | -0.071 |
| heat sink (24 fillets) | 2 | -0.0000 | +0.0000 | +0.0033 | +0.0022 |
| PVC elbow (1 fillet) | - | -0.078 | -0.078 | -0.074 | -0.044 |
| KFL08 (1 fillet) | - | **+0.099** | +0.099 | -0.039 | +0.039 (h/1.5), +0.033 (h/2), -0.013 (h/2.5) |

- The cluster-local reading agrees with the best whole-part reading to about 0.01% wherever the whole part is precise
  (the tees, the heat sink, holeplate_r2). On nist_ctc_05 it is within 0.011% of the h/2 solve, while the whole part
  at the driver's size reads anywhere from -0.18% to +0.09%.
- The sum of members is worse than the clusters: the tee's 8 holes sum to +0.038% (the impossible sign) against
  -0.0014% for the cluster. Nearby holes shadow each other (nist clusters 0.81x and 0.89x their members' sum).
- **A single piece can be off by the whole budget**: KFL08's fillet reads +0.099% in its piece where the part solved
  at h/2 and h/2.5 reads +0.033% and -0.013%. That error is the safe direction, but nothing says the next one will be.
  On the parts where the whole-part solve is precise, it is the only guard against a piece that reads low.

**So both decide** (`PACKAGE_BY_CLUSTERS`, `_with_clusters`):
- The whole-part package is solved as before. Over the budget (and read the possible way), it refuses, and the
  clusters are not solved.
- Inside the budget, the clusters are solved too (lone features add their own estimates, no new solve). The package
  is kept only when the clusters' reading is also inside, and it reports the larger of the two. The clusters' sum is
  divided by `CLUSTER_READS` = 0.9, because pieces read low (bench median 0.94x; holeplate_r2 0.92x).
- Read against its sign (the whole part shown to be noise), the clusters decide alone. That replaces the
  re-measurement wherever the clusters can be cut.
- A cluster that cannot be measured here (its region the whole part, too large, a cut that moved) leaves the
  whole-part rules as they were. A cluster the clock stops keeps nothing.

This is never less safe than before, except that a whole-part reading against its sign is now decided by the
clusters instead of refused.

**Rescreen (47 parts):**

| part | before | after |
|---|---|---|
| holeplate_r2 | kept 2 holes, 58.8 s | kept, 66.9 s: whole -0.069%, clusters (2 lone holes) -0.064 / 0.9; package -0.072% |
| nist_ctc_05 | kept 15 (whole read -0.020%) | **refused**: the whole read -0.011%; the clusters started at 95 s and cluster2 ran out of the clock (119.6 s) |
| nist_ctc_04 | out of time, 135.7 s | refused in 9.0 s (the previous commit) |

The six bound-path parts are unchanged, as is everything else. Total 1404 s -> 1334 s.

nist_ctc_05 loses its local simplification to the clock, not to a reading. Its earlier keep rested on a whole-part
reading that this part makes anywhere from -0.18% to +0.09%. Live it could not finish the check anyway (2.2x slower).
**Next for it:** solve the clusters beside the whole-part package instead of after it (independent work; the
OpenCASCADE cuts must stay in one thread). That saves about the package's 14 s, which is roughly what cluster2 lacked.

**Clusters beside the whole part (same day).** Every geometry step (`_write_package`, the clusters' cuts) is now made
first, in the one thread that may run OpenCASCADE. Then the whole-part package solve (half the solver threads, its
tets held against the pieces' memory) and the clusters' pieces run at once, so a whole-part reading over the budget
no longer saves the clusters' solves. nist_ctc_05, locally (worker pin):

| run | whole part | clusters (local sum / 0.9) | check | outcome |
|---|---|---|---|---|
| clusters after the whole part | -0.011% | cluster2 out of time | 118.1 s | refused: out of time |
| clusters beside it | inside | -0.0923% / 0.9 = **-0.1026%** | 114 s | refused: over the 0.1% budget |

Its four clusters read -0.026% (hole2, 3, 9 against a members' sum of -0.019%) and so on. The part solved at h/2 put
this package at -0.071%, so the margin `CLUSTER_READS` adds is what refuses it: nist_ctc_05 sits at the budget, and
the check now says so on a measurement instead of deciding on chance. holeplate_r2: kept as before, 53.1 s against
66.9 s.

The refusal now reads "... but removed together they measured -0.1026% (limit 0.10%)." The old wording said
"the whole-part check", which is wrong when the clusters decide.

## 2026-12-03 (night) - live: the tee's pair side by side (103 s -> 64 s); the elbow on its real axis; nist out of time early

| build | part | check | outcome |
|---|---|---|---|
| 00178a61c (load on the tight box) | PVC_90d_Elbow_32mm | 67.5 s (driver 17.2 + 41.0 s, original 19.5 + 45.0 s, side by side) | removed 1 fillet (blend6), 0.074%; run 5:38, 502k cells |
| 994da4cb7 (mesh_tets) | tee_dn50_8b | **64.4 s** (was 102.9 s on cc04979e5): driver 18.6 + 38.3 s and original 19.1 + 40.0 s, now side by side | removed 8 holes, 0.004% |
| b9d47ed85 (clusters beside the whole part) | nist_ctc_05 | 66.2 s | refused, no piece started: the pair took about 60 s live, and the package's reserve (1.5 x the larger solve, made alone) left the pieces nothing |

**Locally on b9d47ed85**, on a quiet machine (the worker pin, twice): nist_ctc_05 107.2 s and 108.3 s, refused both times
on its clusters' -0.1026% (the same to 1e-11). A 47-part rescreen of b9d47ed85 has the same outcomes as f0a37f658's.
Its times were not usable: the sharded unit suite ran on the same machine, and its later pytest invocations escaped
the CPU pinning. Suite on f0a37f658: 26,443 passed; the one failure is the PYTHONPATH artefact of running it from a
worktree (it passes in the main tree). On b9d47ed85, tests/unit/cad and tests/unit/pipeline: 6,834 passed.

**Live on b9d47ed85, the rest:** holeplate_r2 removed 2 holes (0.072%, both readings inside) with a 95.8 s check.
The heat sink removed 24 fillets (0.003%) with a 28.6 s check (36.3 s on cc04979e5).

## 2026-12-03 (late night) - the pieces' memory by mesh_tets; a free whole-part reading taken before the clusters

- **The pieces' memory** (`TetBudget`) now holds max(volume estimate, `mesh_tets`) for each piece. nist_ctc_05's
  fifteen pieces meshed to 0.78-1.05x of mesh_tets and to 0.9-1.8x of the volume estimate. The volume estimate still
  decides which regions are too large to cut, so which features are checked does not change. Only how many large
  pieces solve at once can.
- **SHF08 lost 24 s to b9d47ed85**: every feature kept, so its whole-part reading is the driver against the original
  already solved, free. It read -0.405%, over the budget, but the clusters were still cut and solved beside it. When
  the whole part's reading costs nothing it is now taken first, and the clusters are solved only when it has not
  refused the package. SHF08: 59.8 s -> 33.0 s.

Rescreen (47 parts, quiet machine, three pinned containers): the same seven parts kept with the same features (heat
sink 23.3 s, KFL08 45.8, elbow 46.9, SK08 6.6, holeplate_r2 63.5, tee 33.7, tee_reducing 41.5). Total 1360 s ->
1303 s. nist_ctc_05 is at its clock's edge locally with three containers on the machine. With the previous build it
read -0.1021% over the budget, and with this one cluster2 missed the clock (119.4 s). Its pieces, and so its clusters,
differ from run to run as the clock cuts them. Alone it finishes in 107-108 s.

## 2026-12-03 (late night, later) - a piece read the impossible way leaves its feature not verified

KFL08's fillet showed that one piece can be off by a whole budget: +0.099% where the part solved at h/2 and h/2.5 reads
+0.033% and -0.013%. The package's sign rule now applies to each feature's own estimate
(`_piece_against_its_sign`). When removing the feature can only move W one way (a hole or a convex round adds
material, a concave fillet takes it away) and its piece read the other way by more than `PACKAGE_SIGN_TOL` of the
budget, the feature is NOT VERIFIED and never accepted. An impossible reading means the two pieces' meshes differ by
more than the reading, so its size says nothing either. Before, a small one (inside the 0.05% screen) was accepted on
its size. A piece that contradicts a feature's own label is refused the same way, because one of the two is wrong.

Rescreen (47 parts): no part's verdicts changed apart from nist_ctc_05, whose pieces differ with the clock from run
to run (this run read -0.1021% again, over the budget). The same seven parts are kept with the same features. The
rule costs nothing on today's corpus and closes the hole KFL08 showed.

## Where the check stands (3 Dec)

**How a removal is kept, end to end**
1. Inspection ranks candidates. Features near the load case's ends are never removed (the fixed and loaded faces).
2. Size gates, before any mesh. The volume estimate and `mesh_tets` (the original as well as the simplified part)
   must fit the 500k-tet solve limit. The load case is placed on the part's real extent (`tight_bbox_of`), and the
   trimmed part must have faces at both cuts.
3. The bound: the driver and the original solve side by side when their `mesh_tets` fit together. When every subset
   of the removals is provably within the budget, everything is kept on those two (or four) solves.
4. Otherwise each feature gets a piece pair (memory by `mesh_tets`). Estimates read against the feature's own sign
   are not verified. The screen (0.5 x budget) and the ledger (sum <= budget) follow.
5. The package: the whole-part solve, and beside it the clusters of overlapping features in one piece each. Both must
   be inside the budget, at the larger reading. The clusters alone decide when the whole part read against its sign;
   the whole part alone when no cluster can be cut. The clock (120 s) stops anything unfinished, which then keeps
   nothing.

**Verified, and how**
- Unit: tests/unit/cad/test_simplify_verify.py (74) and test_simplify_result.py, every path above with a fake runner.
  Native: 4 tests with the real gmsh and solver in the worker image, one of them a real cluster. Full sharded suite on
  4ced06446: 26,445 passed (one artefact of running from a worktree).
- Corpus: 47 parts screened locally on the worker pin after every change. The same seven parts simplify with the same
  features: heat sink, KFL08, PVC elbow, SK08, holeplate_r2, tee_dn50_8b, tee_reducing. nist_ctc_05 is at its clock's
  edge and, when it finishes, measures -0.102%: refused.
- Live (raymond): tee 64 s and heat sink 29 s checks, both simplified; holeplate_r2 simplified on clusters and whole
  part (96 s); PVC elbow simplified on its corrected axis; nist_ctc_05 refused at 66 s with no time for pieces.

**Open**
- The live worker solves about 2.2x slower than the local pin and varies by about half from run to run. Its logs
  need `gcloud auth login`.
- A payoff gate: the check is worth running only when the cells it can save outweigh its time. That needs the
  product's own size plan (the AI's), not the check's h.
- The 0.9 in `CLUSTER_READS` and the 0.5 screen margin are fitted in sample (bench median 0.94; 82 removals).

## 2026-12-04 - a part the check could never solve is refused before any removal

`verify.too_large_to_check`: the same size gates as the check (the volume estimate, and `mesh_tets` against 1.5x the
limit), applied to the ORIGINAL before the removal starts. They need only the original. nist_ftc_07 spent its 60 s
removal clock (112.5 s in all) and the check would then have refused its 1.6M-tet original anyway; now it is refused in
2.9 s. KP08 12.1 s -> 2.2 s, nist_ctc_03 7.8 -> 0.5. The blower impeller, which failed in the driver's mesh ("no
tetrahedra"), is refused up front on its 716k tets. The sizes quoted for the parts already refused on size change
slightly, because they are now the original's, not the simplified part's.

**On a copy.** The first version trimmed the uploaded shape itself. An OpenCASCADE Boolean may widen its argument's
tolerances, and everything after (removal, the check, the delivered STEP) works on that shape. KFL08's driver and
original then meshed a few dozen tets differently, its bound read -0.115% instead of -0.039%, its piece read
+0.099% (not verified, by the sign rule), and it was refused. The gate now works on a `BRepBuilderAPI_Copy`, and
KFL08 is again identical (106,874 / 153,983 tets, -0.0387%, kept).

**KFL08 is fragile**, open: a tolerance-level change moved its whole-part reading by 0.08%. That is the same mesh
noise nist_ctc_05 has, here on the bound path, which the clusters do not cross-check. Its finer solves put the truth
near zero (h/2 +0.033%, h/2.5 -0.013%), so today's keep is right, but on a measurement with that much noise.

Rescreen (47 parts, gate on a copy): the seven parts kept before are kept with the same features. Total 1471 s ->
1247 s. nist_ctc_05 kept 12 of its features this time, on the clusters alone (-0.0169%): its whole-part reading was
against its sign, and the clock left out hole19, hole25 and hole9, its three largest.

## 2026-12-04 (later) - one shared mesh for the original and the simplified part: the whole-part noise goes away (bench)

**Why the whole-part readings are noisy.** The original and the package are meshed independently, everywhere. Their
meshes differ far from any removed feature, and those differences, not the features, set the reading on parts like
nist_ctc_05 and KFL08.

**The shared mesh** (`scratchpad prof/shared_mesh.py`, bench only). The trimmed original and the trimmed package are
imported into gmsh together and fragmented (`occ.fragment`). The result is the material both share (core), the
material only the original has, and the material only the package has (each filled region its own piece). That is
meshed ONCE with conforming interfaces, and solved twice: the original on core + its own pieces, the package on core
+ the filled pieces. The meshes are identical away from the features, so their errors cancel in the difference.

nist_ctc_05, fifteen features:

| method | 1.00 h | 1.02 h | 0.98 h |
|---|---|---|---|
| independent meshes | -0.177% (and +0.069, +0.088, -0.020, -0.011 in other runs) | -0.071% | -0.105% |
| **shared mesh** | **-0.0802%** | **-0.0804%** | **-0.0803%** |

For reference, the clusters read -0.082% and the part solved at h/2 -0.071%.

- gmsh's default Boolean tolerance leaves two coincident faces ("Invalid boundary mesh (overlapping facets)") in the
  Delaunay and HXT meshers. The frontal mesher meshes it, but in 112-244 s at twice the tets. With
  `Geometry.ToleranceBoolean` = 1e-5 x the diagonal (0.01 mm), the fragment is clean and the default mesher meshes
  it in 19 s to 172k / 188k tets, the size of the original's own mesh. It reads -0.0803%.
- Every filled region is its own piece (17 for 15 features). So one shared mesh holds the original, the whole
  package, and every subset of the removals: a subset's package is core + its features' pieces, one more solve on
  the same mesh.

**Next (being validated):** the same on the other kept parts, then in the product, in stages. (1) The driver and the
original as one shared-mesh job, so the bound reads without the noise. (2) The package of the accepted subset
solved on that same mesh. (3) The independent meshes kept as the fallback when the fragment fails.

**The shared mesh in the product (off for now).** `verify.mesh_shared` and a `PAIR` job (`run_job`) mesh the trimmed
original and the trimmed simplified part together, and solve both. `_drive_shared` uses them for the bound's driver
and original, and falls back to meshing them apart when the shared mesh cannot be made. Tests: unit (the pieces of a
shared mesh, the fallback, the clock) and native (a plate's two holes read the same on one shared mesh as on two).
On the worker pin:

| part | shared mesh | check | meshed apart |
|---|---|---|---|
| tee_dn50_8b | bound -0.0014% | 43.6 s | -0.0042%, ~35 s |
| heat sink | bound -0.0000% | 28.1 s | ~25 s |
| PVC elbow | bound -0.0546% | 61.7 s | -0.074%, ~48 s |
| nist_ctc_05 | the pair in 41.8 s; 8 features kept | 102.0 s | - |
| **KFL08** | **the shared mesh did not finish in 120 s** | 118.8 s | kept, 34 s |

A removed convex round's filled piece is a wedge tapering to nothing. Its thickness (2V/A) against h: KFL08 0.027,
heat sink 0.058, elbow 0.125, the tee's holes 1.45. KFL08's does not mesh in any useful time, and the heat sink's,
only 2x thicker, meshed in 23 s, so the thickness alone does not give a safe cut-off. Solving the two parts one after
the other also cost the tee and the elbow 7-13 s. In the corpus the bound's noise mattered only on KFL08, the part
the shared mesh cannot mesh, and nist_ctc_05's noise is in its accepted subset's package, which the clusters already
cross-check. So `SHARED_MESH = False`: the job and its tests stay. It goes on once (a) the subset's package is read on
the same mesh, (b) the wedge has a guard (a piece too thin to mesh, found in the child right after the fragment, sends
the part back to the meshes apart within seconds), and (c) the two solves run side by side in the child.

**The shared mesh, guarded and side by side (still off).** Two of the three conditions are now built:
- (b) A piece thinner than `SHARED_MIN_THICKNESS` = 0.04 h (2V/A) is refused right after the fragment. KFL08: "a
  filled piece 0.027 h thick, too thin to mesh with the part" in 0.9 s, then the two meshed apart, kept as before
  (49.7 s).
- (c) The two solves run side by side in the child, each on half the solver's threads.

With both on (worker pin): tee 45.5 s, heat sink 33.8, elbow 64.4, tee_reducing 46.4 s, every outcome as before. Meshed
apart they take about 35, 25, 48 and 41 s. Solving side by side did not win the time back, because the time is in
the meshing. One gmsh mesh of the fragmented model runs on one core (12-21 s), where the two parts meshed apart run
on two cores at once. So the shared mesh costs 5-15 s on every bound part for a precision that changes no outcome in
the corpus. It stays off until (a), the accepted subset's package read on the same mesh with no second mesh, gives
it a saving to set against that cost.

**Live on e63bff8d6 (the early size refusal):**
- nist_ftc_07: the run's "Choosing the engine" stage, which holds the simplification, took 0:21, against about 2 min
  before. The part was then meshed as uploaded (about 6M elements planned).
- KFL08: removed its fillet, 0.039% (the same reading as before the copy fix), with a 67.6 s check.
- tee_dn50_8b: removed 8 holes, 0.004%, with an 82.1 s check (64.4 s a day earlier). Its two solves took 57.7 and
  60.4 s side by side, against 38.3 and 40.0: the live worker's run-to-run spread again.

## 2026-12-04 (night) - the shared mesh, stage 2: the subset's package on the same mesh (still off; verdict: not worth it)

**Built.** The PAIR job saves its shared mesh. A `PIECES` job solves any choice of its pieces with no new mesh.
`_piece_owners` matches each filled (or removed) piece to the one feature around it, and `_shared_package` reads the
accepted subset's package as core + the accepted features' filled pieces + the unaccepted ones' removed pieces. When
every feature is accepted, the driver is the package. That reading holds none of two meshes' noise, so it decides
alone (no clusters). When the pieces cannot be matched, or the solve fails, the package is measured as before.
Native test: on a saved shared mesh, all filled pieces give the driver's energy, none the original's (both to 1e-9),
and one hole lands between.

**Measured, with SHARED_MESH on** (worker pin):

| part | what happened | check | off |
|---|---|---|---|
| nist_ctc_05 | the shared mesh refused: its two removed fillets fill to wedges 0.011 h thick | 120.8 s, out of time (as off) | 114-119 s |
| holeplate_r2 | package on the shared mesh: -0.0698% (whole -0.069%, clusters -0.071%), kept | **94.3 s** | 63.5-66.9 s |
| tee / heat sink / elbow | bound on the shared mesh | 39.6 / 24.9 / 43.2 s | 34-37 / 23-26 / 47-49 s |
| KFL08 | refused (wedge 0.027 h), meshed apart, kept | 32.8 s | 33-46 s |

The part it was built for, nist_ctc_05, cannot use it: its driver removes fillets as well as holes, and a removed
round's fill is too thin to mesh. On holeplate_r2 it reads precisely but costs 30 s more. Its driver, meshed with its
filled holes, carries 176k tets against 19k for the simplified part meshed alone, and every piece interpolates its
boundary from that denser field. So the shared mesh stays off. The clusters plus the whole part already decide
reliably at less cost. The PAIR/PIECES jobs and their tests are kept as a measured, working alternative. If nothing
uses them, they are a candidate for removal.

**Removed from the product (same night).** The shared mesh (`mesh_shared`, the PAIR and PIECES jobs, `_drive_shared`,
`_shared_package`) came out of `cad/simplify/verify.py` again, with its tests. It was off, measured as not worth
turning on, and about 400 lines of a check that has to stay reviewable. The code is now byte-identical to e63bff8d6,
the build tested and deployed with it absent. The three entries above and commits aa6684594, a161917cc and 39422a2b4
keep it, for a part where two meshes' noise is the only thing left between it and a decision.

## 2026-12-04 (later) - level with main again; "mesh as uploaded" says why nothing was simplified

Merged origin/main (7 commits). The conflicts were pipeline_run.py and the two theme.css copies, resolved with both
sides kept. The repaired file handed back after a simplification is the geometry it replaced, and it is in the
customer's own format when the upload was not a STEP (#596). Main's new per-run "Mesh my file as uploaded (skip CAD
repair)" (#597) routes a run past repair and simplification alike. A run that had also asked for simplification said
only "The part was meshed as uploaded"; it now says "Not simplified: you chose to mesh your file as uploaded."

Verified: the sharded unit suite on 21a05d475 passed 26,603 tests (one PYTHONPATH artefact). Live on raymond
(21a05d475, app+fleet+console):
- the heat sink simplified (24 fillets, 0.003%, 27.1 s check);
- the heat sink with "mesh as uploaded" ticked (the console's .rc-asis-box) succeeded, and its section reads "Not
  simplified: you chose to mesh your file as uploaded."

**The console follows (85d503c4e).** Ticking "Mesh my file as uploaded" now unticks the FEA stage's simplify box (its
marked faces dropped), disables it, and shows why: "Not with 'Mesh my file as uploaded': your file is meshed exactly as
you uploaded it." Unticking gives it back, and a form that opens as uploaded starts that way. The repair radios and the
auto-accept box already behaved like this. Tests: two in tests/ui/test_fea_stage_simplify.py, and 101 repair/simplify
UI tests pass. Live on raymond (console deploy of 85d503c4e): with simplify ticked, ticking the box read back
{asis: true, simplify_checked: false, simplify_disabled: true, note shown}; unticking it read back simplify enabled.

## 2026-12-04 (night) - a review of the branch: nine defects found and fixed

A correctness review of the whole branch against main (code-review, high) found nine defects. All are fixed and tested
(e22d06ce6, c8381112d, 4bdd981a7):

| # | defect | fix |
|---|---|---|
| 1 | a MESH-2 handback that repaired the simplified part made the run hand back the upload as "repaired geometry" | the order of the two promotions decides (`simplify_promote.repaired_cad_state`): the replaced file is the repaired one only when the repair came first |
| 2 | ...and the simplified STEP as the part the mesh was built from, though the mesh came from the handback's bytes | handed back only while it is what was meshed (`simplified_cad_is_meshed`) |
| 3 | picks matched on the quick box, which is 8% wide on round parts, failed every 2% area match | matched on `tight_bbox_of` |
| 4 | one role marked (held only, or loaded only) was dropped silently, breaking "never removes a feature on a face you mark" | kept: its faces protect nearby features (`on_marked_face`) under the standard load; the declaration, form and card say so |
| 5 | inspection ran on every meshing run (STEP read and recognition, up to 60 s) though only a ticked run uses it | runs only when enabled and requested |
| 6 | the new-inside-corner check ran on the first removal only | repeats until clean, runs after the volume cap's re-removal, and refuses a part whose accepted-only rebuild leaves a corner |
| 7 | a repaired, not-simplified part was "meshed as uploaded" | "the repaired part was meshed without simplification" |
| 8 | an API client could tick simplify on a flow or thermal confirmation | carried in only where the stage offers it (FEA, switch on) |
| 9 | the card said marked faces "could not be found" when they were found but made no load | reason codes `picks_lost`, `one_role`, `load_case_invalid`, each worded |

Verified:
- Sharded suite on 4bdd981a7: 26,616 passed. One failure is the worktree PYTHONPATH artefact. test_repair_bounded_child is a
  timing test, untouched by this branch, that passes alone 3/3.
- Simplify UI tests pass.
- 47-part rescreen: the same seven parts are kept with the same features. nist_ctc_05 flips at its clock's edge, as before.
- Live on raymond (4bdd981a7): the heat sink kept 24 fillets (0.003%, 28.0 s check) and the tee kept 8 holes (0.004%,
  63.8 s check).

## 2026-12-04 (late) - a third review: eight defects fixed, and how the branch will be split

A third correctness review of the branch found eight defects in the product and one process point. All eight are
fixed and tested in this change:

| # | defect | fix |
|---|---|---|
| 1 | a solver past its own deadline answers "the solve ran past its time", which no out-of-time matcher read, so a check that ran out of time was told as "removing the features would change the result too much" | one matcher, `verify.out_of_time` (the clock's words plus `timed_out`), used by `_ran_out`, the cluster package and `_retry_mesh`; both solvers' timeouts set `timed_out` |
| 2 | an inspection that fell over or ran out of time was told as "no small holes or fillets were found" | its own outcome, `inspection_inconclusive`, worded "could not be inspected for small holes or fillets" |
| 3 | AI-fea-10 staged and measured the upload with no bound, before the run's own AI step | at most `MEASURE_ORIGINAL_S` (60 s) and never past `ai_wait_s`; skipped when that is 0 |
| 4 | ...and turned a fenced worker's `StaleWorkerFenced` / `StaleExecutionPublish` into a quiet fallback | both re-raised, as the run's own AI step does |
| 5 | one lost mark replaced the reason the customer's load was not used ("you marked only where it is held", "no load could be made") with "the faces could not all be found" | the lost marks are the reason only when they caused the fallback (both roles marked and one lost, or every mark lost); otherwise the reason stays and "some of the faces you marked could not be found" is added |
| 6 | with both roles marked, the declaration said the check uses "a standard test load", then that it "solves under the supports and loads marked" | the marks are read first; the simplify sentence then names the customer's load |
| 7 | while marking loads, a click on a face marked held dropped it from held (and the reverse) | a click toggles only the active role's row; a face in the other role is refused with "A face is either where the part is held or where it is loaded, not both"; the full-row limit is now said while marking too |
| 8 | a `cad_simplify` tick on a run aimed at shared dev or production would have turned simplification on there | the flag is keyed on the target: only a personal environment states it |

**How the branch will be split (point 9).** No pull request yet: the branch is not at the quality bar. When it is, it
goes in as four reviewable pull requests, each green on its own and each off by default (CAD_SIMPLIFY_ENABLED):
1. the kernel and the check: `cad/simplify/` (recognise, remove, verify, fe_solve, inspect) with its unit tests and
   the settings (about 3.6k lines);
2. the run: the inspection node, the attempt, promotion, the result section, the simplified STEP's delivery and its
   migration (about 1k lines);
3. the customer's choice: the FEA stage's box and marks, the confirmation and declaration, the console, and the
   deploy flag (about 0.5k lines);
4. AI-fea-10: the upload's AI judgement carried to the simplified part (about 0.25k lines).

Verified (8b4fd5e0f; 746e9e465 only rewords the inconclusive-inspection sentence, covered by its unit test):
- Gates: lint, typecheck (0 new) and check-fast pass. The sharded unit suite passed 26,647 tests; the one failure is the
  worktree PYTHONPATH artefact. The simplify marking UI tests pass in headless Chrome (15).
- 47-part rescreen: 46 parts are identical to the last one, and the checks are about 10% faster. nist_ctc_05, at its
  clock's edge as always (115.9 s of 120), kept 13 features this time; its package was measured at 0.067% against
  the 0.1% limit (clusters and whole part).
- Live on raymond (app+fleet+console, cad_simplify): the console serves the new marking code; the heat sink kept 24
  fillets (0.003%, 27.5 s check); nist_ctc_04 was refused before any check, worded "The part is too large for the
  simplification check to measure within its limits".

## 2026-12-04 (late) - a fourth review: five defects fixed, and the split plan widened

A fourth correctness review of the branch found three important defects and two small ones. All are fixed and tested:

| # | defect | fix |
|---|---|---|
| 1 | after a repair that declined, the repair view drew the run's geometry as "original" - the SIMPLIFIED part once a simplification was promoted, its problems pinned on faces that may be gone | the original is the geometry the simplification replaced (`repair_viewer.paths_of`) |
| 2 | the delivery manifest said nothing of a simplification: a simplified run read as "we meshed your file", and a simplified STEP that never uploaded was no gap | the final result keeps `simplify_lineage` (`simplify_promote.simplify_lineage_record`: identities, what was removed, and whether the mesh was built from it); the manifest says `built_from_simplified_geometry`, names the source, and lists a missing simplified STEP as a gap |
| 3 | a run that asked and stopped before simplification (parked for review, a standalone repair, a lost approved repair, a failure first) told the customer "The part was meshed as uploaded" | its own outcome, `not_reached`: "Not simplified: the run stopped before simplification." A dispute's re-review says nothing, and the card is not drawn |
| 4 | an API confirmation with "mesh as uploaded" and simplify ticked declared "Simplify: on" and stored the marks, though the run routes past simplification | the server drops the tick and the marks, as the console does |
| 5 | the inspection's timeout was cited under the repair clock's rule name | `TIME_SIMPLIFY_CLOCK`, as the attempt's are |

**The split, widened (the review's sixth point).** Beside the four product pull requests planned above, two more carry
what is not product: (5) the bench and research harnesses under `devtools/simplify/` (about 4.4k lines), and (6) the
design spec and this DEVLOG (about 2.3k lines). The product pull requests stay reviewable without them.

## 2026-12-04 (late) - a fifth review: one defect and five small ones fixed

| # | defect | fix |
|---|---|---|
| 1 | when a mesher handback repaired the simplified part, the delivery stopped saying the mesh came from simplified geometry, and named the simplified intermediate - a file the customer never saw - as its source | a repair's lineage carries the customer's `upload` whatever it replaced (an earlier repair's, else the geometry a simplification replaced); the record says `repaired_after`, and the manifest keeps `built_from_simplified_geometry` and names the upload |
| 2 | the staging proof had its own full CAD_SIMPLIFY_TIMEOUT_S after the simplification's, so a run could wait twice the setting | one clock for both: the proof gets what is left |
| 3 | an IGES or STL upload with the box ticked was told "could not be inspected" | the file's format is checked before the inspection's answer: "Only STEP files can be simplified" |
| 4 | the settings, .env.example and the inventory said inspection runs regardless | it runs only with the switch on and the box ticked; the three texts say so (.env.example regenerated) |
| 5 | the declaration and the box's help promised "under 0.1%" whatever CAD_SIMPLIFY_BUDGET is | both are worded from the budget the deployment runs (the stage's proposal carries `simplify_budget_pct`) |
| 6 | the run read the stored confirmation twice, so a re-confirmation in between could pair one tick with another's marks | one read (`confirmed_simplify_choice`) |

The review's last point is the branch's size again: the split into six pull requests is planned above.

Verified (the fourth review's fixes, 3683aae47, and the fifth's, efefc76a2):
- Gates: lint, typecheck (0 new) and check-fast pass on both. The sharded unit suite on 3683aae47 passed 26,658 tests
  (one worktree PYTHONPATH artefact). On efefc76a2 the tests of every changed area passed (6,538); the UI tests of the
  stage's box, the marks and the result card pass in headless Chrome.
- The 47-part rescreen was not rerun: neither change touches the kernel or the check.
- Live on raymond: on 3683aae47 the heat sink simplified (24 fillets, 0.003%) and its delivery manifest read
  built_from_simplified_geometry true, 24 removed, the source named, no gaps, simplified_cad delivered. On efefc76a2
  the same again (repaired_after false), and the FEA stage's box names "under 0.1%" - this deployment's budget. A 0.5%
  budget is proved by the unit and UI tests.

## 2026-12-04 (late) - a sixth review: five defects and one small one fixed

| # | defect | fix |
|---|---|---|
| 1 | marking left on when the customer moved to another part kept every click on the new stage going into a hidden role row | a stage opened for another part ends marking and drops the marks (`face_pick.bindStage`), and so does a form without the box |
| 2 | a dispute's re-review was never told which features the disputed job removed on purpose, so a filled hole could read as a lost one | the disputed job's `simplify_lineage` is read from its terminal record into the dispute (`job_service.parent_simplify_lineage`) and the reviewer's note reads it there |
| 3 | a change of unit after confirming rebuilt the declaration without the repair choice, "Simplify: on" or the marks, though the run still acts on them | one helper words the form's choices (`choice_sentences`), at confirmation and when the record is re-read |
| 4 | "Repair CAD only" with the box ticked promised a simplified STEP from a run that meshes nothing | the server drops the tick and marks for it, and the console's box stands aside with "Not with 'Repair CAD only': nothing is meshed, so there is nothing to simplify for." |
| 5 | the volume cap's smaller set got the removal clock the first removal had spent, and a clock-stopped trim was told as "too much volume" | the trim gets its own slice inside the attempt's deadline; stopped by it, the refusal is `late` and worded as the removal limit |
| 6 | a mark the face map no longer had (the check re-ran) failed the whole confirmation with a 422 | the marks are optional: one not found is dropped and the declaration says so; with none left, the standard load is used |

**Open for the owner: the screen margin.** The review noted the shipped CAD_SIMPLIFY_SCREEN_MARGIN is 0.5, where the
decision approved on 19 Nov was 0.8. What the record shows: 0.8 was measured with a driver per feature; the
shared-driver fast path made one false accept at 0.8 and none at 0.5 on nist_ftc_09 ("The fast path", above). Left at
0.5 and raised with the owner rather than decided here. The review's last point is the branch's size: the six-way
split is planned above.

Verified (the sixth review's fixes, dc827d725):
- Gates: lint, typecheck (0 new) and check-fast pass. The tests of every changed area pass (4,387), and so do the 27 UI
  tests of the box, the marks and the result card in headless Chrome. The sharded unit suite passed but for the known
  worktree PYTHONPATH artefact and `test_a_shape_answer_is_still_silence_when_the_budget_runs_out`.
- That second failure is not the branch's: the test fails on main too (1 in 10 on main, 3 in 10 on the branch, run in
  turn on one machine), and the branch does not touch it or `bounded_child`. Its probe slept 0.5 s on a 1.0 s budget
  while a warm child starts and answers in about 0.52 s, so a fast child answered inside the budget. The probe now
  sleeps 3.0 s: the contract (a child stopped by its budget gives None) is unchanged, and it passes 10 in 10.
- The 47-part rescreen: 46 of 47 parts identical to the last one. nist_ctc_05 kept 12 features rather than 13 - its
  hole13 came back not_verified at 115.1 s against the 120 s check clock, the edge it has sat on before - and its
  package stayed sound (-0.017%).
- Live on raymond: "Repair CAD only" makes the box stand aside with its note, the heat sink simplified (24 fillets,
  check 25.1 s), and its delivery manifest names the source with no gaps.

## 2026-12-04 (late) - a seventh review: three defects and two small ones fixed

| # | defect | fix |
|---|---|---|
| 1 | the staging proof was sized for the whole CAD_SIMPLIFY_TIMEOUT_S while the attempt waits only for what is left, so its first rung could outlast the wait and the cheaper rungs were never reached (`not_proved` for a part that would have staged) | `promote` takes `budget_s`; the attempt hands it the time left, which `stages_for` divides across the ladder |
| 2 | the corner loop's re-removals, the volume cap's final removal and the rebuild of the accepted set called the kernel with no deadline: when the joint call fails, one call per feature per round could run long past every clock, the thread abandoned beside the mesher | each keeps to a clock - the removal's, the trim's slice, and a fresh removal slice for the rebuild, all inside the attempt's deadline; a rebuild its clock stopped is refused as `late` |
| 3 | on a simplified run the AI step could be waited for twice: the carry's question on the upload, then the run's own question when the carry came back empty | one AI clock (`until`) for both, taken before the carry; the fallback gets what is left |
| 4 | small: a parked review with no repair but a promoted simplification stored the simplified file's digest as the upload's | `source_sha256` reads the repair's `upload`, its `original`, then the simplification's `original`, before the geometry |
| 5 | small: inspection read and recognised IGES or BREP files the attempt always declines as `format` | inspection skips them; the attempt checks the file before the report, so the outcome stays `format` |

The review's last point is the branch's size again. It is deliberate for now: the branch is not up for merge, and
when it is, it goes as the six pull requests planned above, not as one.

Verified (the seventh review's fixes, 961d1b8a0): lint, typecheck (0 new) and check-fast pass; the cad, pipeline,
application and FEA engine tests pass (10,205). The 47-part rescreen: 46 of 47 identical to the last one, and
nist_ctc_05 back to 13 kept (hole13 verified at 115.5 s against the 120 s check clock - the edge it flips on).

## 2026-12-04 (late) - an eighth review: three defects and one small one fixed

| # | defect | fix |
|---|---|---|
| 1 | a refusal made after the check passed features (the rebuild of only those: late, failed, an inside corner, volume, shape, write) was told as "none could be shown to change stiffness by less than the limit" | its own words: "The simulation check passed N features, but removing only those would leave a sharp inside corner, ..." (`AFTER_CHECK_WORDS`) |
| 2 | every abstention of the check was told as "too large", including a standard load with no faces to sit on and a failed driver solve | each by its reason (`ABSTAINED_BY_WHY`); the load's tells the customer that marking where the part is held and loaded lets the check use theirs |
| 3 | after a handback repaired the simplified part, an IGES upload's repaired CAD was the copy made of the repair before the simplification - the removed features back, the handback's fix missing | that copy is handed back only when the repaired CAD is the repair it was made of (`native_copy_path`) |
| 4 | small: the features' change measured together was printed with a "+" on an unsigned value | "removed together they changed stiffness by 0.1200%" |

Verified (the eighth review's fixes, c3a749fd8): lint, typecheck (0 new) and check-fast pass; the affected pipeline,
application and API tests pass (1,027). Live on raymond, 961d1b8a0: the heat sink simplified (24 fillets, 0.003%;
check 27.9 s, staging proof 2.2 s), its manifest built from simplified geometry, the source named, no gaps.

## 2026-12-04 (late) - a ninth review: two defects and two small ones fixed, one kept on purpose

| # | defect | fix |
|---|---|---|
| 1 | a face picked in a note for a size (NOTE-17) was kept only under its own number, and removing features numbers the faces afresh, so an untouched picked face could be dropped as "no longer on the model" | a pick is its numbered face when that still has its area and centre, else the ONE face that does (`face_map.find_face`, the rule `resolve_picks` already used); two that fit are never guessed between |
| 2 | the staging proof gives each rung at least 60 s, so a simplification that ran to its last second left the proof a wait its first rung outlasts: an accepted simplification lost as `not_proved` | the attempt's own deadline keeps 90 s back for the proof (`STAGING_RESERVE_S`) |
| 3 | small: a run parked for a review of its repair said "the run stopped before simplification", though it resumes through it | parked, the section says nothing yet (`waiting_for_review`) |
| 4 | small: the tick was carried onto a part meshed as a shell, which simplification (a closed solid's rewrite) can only refuse | dropped at confirmation, as for "Mesh as uploaded" and "Repair CAD only" |

Kept on purpose: the review asked that the job API's `simplification` section serve only words and rows. Its codes
(`outcome`, `refusal`, `together`, `stopped`) are stable values a client can act on, and `seconds` is where the
attempt's time went - nothing secret, and what the live checks read; said so where the section is served.

A known limit, told rather than silent: a face picked in a note that is itself on a feature simplification removes
(a hole filled) is gone from the part, and the run says so ("the face you picked ... is no longer on the model as
meshed"). Keeping such features would need the note's picks scaled onto the part before removal, as the stage's marks
are; not done here.

## 2026-12-04 (late) - a tenth review: two defects and five small ones fixed

| # | defect | fix |
|---|---|---|
| 1 | a shell asked for in a note after Proceed (or a stored "mixed") reached the run as `fea_mesh_as`, which neither simplify node read: the part was defeatured and checked as a solid, then shell-meshed | both nodes stand aside for a shell or mixed mesh (outcome `shell`, "Not simplified: the part is meshed as a shell, and simplification works on solid parts."); the confirmation drops the tick for "mixed" too |
| 2 | a dispute's rebuild meshes the run's own, unsimplified geometry, yet every review in the run was told the disputed job's removals were by design | only the first review (`retry_count` 0, the graph's own test for the disputed mesh) is told |
| 3 | small: features under the limit but past the screen margin's share of it were told "none could be shown to change stiffness by less than 0.10%" | "Each changes stiffness by less than 0.10% (largest 0.0700%), but not clearly enough under that limit to be removed."; the mixed case says "clearly less than" |
| 4 | small: a missing estimate reached the reviewer as 0.000% | no number when none was measured |
| 5 | small: a clock of 95 s or less left the attempt no time at all after the staging reserve | the reserve is at most a quarter of the clock |
| 6 | small: the training row of a promoted simplification carried the worker's local paths | identities only |
| 7 | small: a dispute naming no parent job warned that its simplification could not be read | no id, no read and no warning; a failed read still warns |

## 2026-12-04 (late) - an eleventh review: three defects and two small ones fixed

| # | defect | fix |
|---|---|---|
| 1 | an unreadable face map at confirmation (a store timeout, a corrupt map) failed the whole confirmation with a 500, though the marks are optional | the marks are dropped and said, and the confirmation goes on under the standard load |
| 2 | the run read the tick and its marks from the session's confirmation AT RUN START: a queued, redelivered or resumed job took a later re-confirmation of the same session (an unticked baseline simplified after the ticked twin was confirmed) | the choice is read once at approval and carried in the dispatch (`simplify`: {requested, faces}), exactly as `repair_goal`; registered in the data contract and checked by the dispatch contract; a payload without it reads the confirmation as before |
| 3 | a dispute of a dispute lost the note: a dispute run promotes nothing, so its record named no removals, though it delivered the simplified mesh again | a dispute that re-delivered the disputed mesh (`retry_count` 0) records the removals it inherited (`inherited_from`, never `meshed` - the manifest's claims are unchanged), and the reader accepts them |
| 4 | small: matching a renumbered pick looked every face up by name, O(N^2) per pick | one vectorised pass over the map |
| 5 | small: two picks that now find one face dropped the second without a word | it is told as gone |

## 2026-12-04 (late) - a twelfth review: three defects and three small ones fixed, one checked and dismissed

| # | defect | fix |
|---|---|---|
| 1 | the approval's read of the choice could not tell a store that failed from "not confirmed", so a blip wrote "not asked" into the dispatch for good | a strict read raises on a failed store; the approval then carries nothing and the run reads the confirmation at start |
| 2 | the simplified STEP was handed back on a failed run, offered as the part a mesh that does not exist was built from | handed back only on a run that succeeded |
| 3 | a dispute that delivered the parent's simplified mesh again said it was not built from simplified geometry | the inherited record carries the parent's identities; the manifest counts `inherited_from` as simplified, names the source, and does not ask for a STEP that was delivered with the job it names |
| 4 | small: the API deployed with cad_simplify but without fleet would put a key in every dispatch that older workers refuse | the deploy workflow refuses `cad_simplify` with `app` unless `fleet` is ticked too |
| 5 | small: with several picks, a pick that still named its face could be told as gone when a renumbered pick was matched onto it first | picks on their own numbers are resolved first; a renumbered one is matched only onto a face no pick names |
| 6 | small: marks dropped for an unreadable face map were stored as ids, others as labels | labels on both paths |

Checked and dismissed: that a timed-out attempt's check solves outlive the node's wait. They run in child processes
bounded by the attempt's own deadline (less CHILD_MARGIN_S) and killed as a process group on it, and that deadline
falls before the wait ends (DEADLINE_MARGIN_S plus the staging reserve); kernel calls in the thread start no later
than it (the seventh review).

Verified (the eleventh review's fixes, deda44d4d), live on raymond as a pair on one deployment: the heat sink
unticked reads asked false, not simplified, no gaps; ticked, 24 fillets removed (check 36.1 s), built from simplified
geometry, no gaps - the choice now rides the dispatch and each run keeps its own.

## 2026-12-04 (late) - a thirteenth review: one defect and two small ones fixed, two kept with reasons

| # | defect | fix |
|---|---|---|
| 1 | the simplified STEP was registered before the mesh delivery, whose failure downgrades the run: a failed job could list it | it is registered after the delivery, on the status the delivery left (the manifest is built from the stored rows when read, so order changes nothing there) |
| 2 | small: a check that recorded no estimate went into the lineage as 0.0 | kept as None |
| 3 | small: on a repaired run, an abstention still said "so it was meshed as uploaded" | reworded as every other reason is: "the repaired part was meshed without simplification" |

Kept, with reasons:
- That a fleet rolled back to an older image under an API with simplification on would refuse the new `simplify` key.
  Shared dev and production never turn the setting on (deploy.yml keys it off the target), and in a personal
  environment the workflow now refuses `cad_simplify` with `app` unless `fleet` moves too. Carrying the key only when
  ticked would bring back the defect it fixes: an unticked run would read a later tick at start.
- That the attempt reads and recognises the STEP the inspection already read. They are separate nodes as in CAD repair
  (the inspection has its own clock and size bound and its own record), and state carries no shapes; on the parts
  measured live the second read is a few seconds (the heat sink's whole removal is 4.5 s). Folding the inspection into
  the attempt is a structural change for later, if a part shows it matters.

Verified (the twelfth review's fixes, 2544d0ef8), live on raymond (deployed with fleet, as the new guard asks): the
heat sink ticked removed 24 fillets (0.003%, check 26.8 s), asked true, outcome simplified, built from simplified
geometry, no gaps.

## 2026-12-04 (late) - a fourteenth review: three defects and three small ones fixed

| # | defect | fix |
|---|---|---|
| 1 | when the joint removal left some features in place, the part kept them half-removed while the record counted only the clean ones | the removal is redone from the original with only the features that came out cleanly |
| 2 | a pooled check process that died while idle was handed the next piece, whose solve then failed as a solver crash | a dead idle child is reaped and replaced before a piece is handed out |
| 3 | a simplified run that failed was told its evidence lacked the simplified STEP, which is withheld from failed runs on purpose | that gap is asked for only when the run is ready to deliver |
| 4 | small: when the marks could not be read from the store, the choice said nothing about them | they are kept as unchecked and the choice says the standard test load is used |
| 5 | small: the check's time-out reason named the whole budget, not the time that was left to it | it names both |
| 6 | small: after renumbering, a held pick and a loaded pick could land on one face, held and loaded at once | that face is neither and is counted as not found |

Kept (noted again): the branch's size. The split into six reviewable PRs is planned above and is done when the
owner calls the bar met.

Rescreened (the fourteenth review's removal change, 4187a0b33, rs18): 46 of 47 parts identical to rs17. nist_ctc_05
went from 13 features kept to none: more of its pieces finished inside the 120 s check clock (hole19 verified,
hole21 screened), the ledger filled to the budget's edge, and the package measured -0.102% against 0.10%, so it kept
nothing. Rerun twice alone on the same snapshot: -0.1026% both times, refused both times. Not the removal change
(that runs after the check); a cliff in the ledger, fixed below.

## 2026-12-04 (late) - a fifteenth review: one defect and four small ones fixed, two dismissed; the ledger's headroom

| # | defect | fix |
|---|---|---|
| 1 | the picks were placed on the part with the ratio of the upload's diagonal to the part's: a repair that moved the extent (a removed fin) moved every pick and every protection box, so a feature beside a marked face could be removed | the scale is the length unit the two diagonals agree on (within 25%); only a ratio near no unit is kept as it is |
| 2 | small: a ticked box was dropped without a word when the part settled as a shell | the confirmation stores why (`simplify_declined`) and the declaration says simplification works on solid parts |
| 3 | small: a result section that could not be built said "meshed as uploaded" of any run | a simplified run (by its lineage) says it was simplified and the details could not be shown; any other says nothing |
| 4 | small: a face marked held and loaded was refused after the shell check had started | refused before anything with an effect |
| 5 | small: on a worker with simplification off, every run read the stored confirmation at start for a choice it cannot act on | not read there; the run is not asked |
| 6 | small: the box's help said a standard test load is always used, the marking below it that the customer's is | it names both |

Dismissed, with reasons:
- That `built_from_simplified_geometry` is true on a run whose mesh failed. It says which geometry the run worked on,
  as `built_from_repaired_geometry` does for repair; whether a mesh arrived is `required_ready`, and the parcel's gaps
  say so ("the required mesh deliverables are not all ready"). Simplification mirrors repair here.

THE LEDGER'S HEADROOM (rs18's nist_ctc_05). Accepted features entered the ledger while their summed |estimate| stayed
within the whole budget, and the package - measured whole, and the decider - can read above that sum: KP08 1.28x
(inside its noise floor, the table above), ctc_05 1.11x of its clusters' sum. A ledger filled to the edge then refuses
every feature of the part. The ledger now fills LEDGER_FILL = 0.8 of the budget (a package up to 1.25x its sum fits);
a part whose ledger stayed under that is unchanged. This trades a feature at the edge for the part's whole package.
It is separate from the screen margin (0.5 shipped vs 0.8 approved), which is still the owner's.

Verified (the fourteenth review's fixes, 4187a0b33), live on raymond as a pair on one deployment: the heat sink
unticked reads asked false, nothing removed, no gaps; ticked, 24 fillets removed (0.003%, check 29.7 s), simplified,
built from simplified geometry, no gaps.

Rescreened (the fifteenth review, a04e686a8, rs19): 46 of 47 identical to rs18, nist_ctc_05 back to 13 kept - but in
that run hole19 was not reached, so the headroom was not what decided it. Run alone twice on the same snapshot (where
on 4187a0b33 every piece finished and the package read -0.1026%, refused), it now keeps 14 features at -0.056% both
times: hole13 and hole19 left out over the ledger's 0.8, hole9 and hole25 kept. The headroom does what it was for.

## 2026-12-05 - a sixteenth review: two defects and one small one fixed, two dismissed

| # | defect | fix |
|---|---|---|
| 1 | a flow or thermal run of a session whose FEA form was ticked (or an older dispatch read from that confirmation) was asked to simplify: a stiffness check would fill holes of the fluid's geometry | the run takes the tick only when its purpose is structural, after every way the choice is seeded |
| 2 | two FEA forms outside any stage (chat cards) shared the key "" for their marks, so one card's marked faces were sent with another part's confirmation and accepted against its face map | such a form is keyed on its own element: another card clears the marks (a browser test binds two) |
| 3 | small: the held-and-loaded refusal, moved before the shell check in the fifteenth review, also refused marks the confirmation drops anyway (as uploaded, CAD only, not offered) | it runs after those declines and still before the shell check starts |

Dismissed, with reasons:
- That picking while marking does not wait for the stage to settle (`iv-plain`). Marking exists only while the
  stage's confirmation form is open, which is before the stage settles - requiring it would turn marking off. A pick
  needs a hit on the geometry drawn, carried into the skin's frame (frameOf), and is resolved by the server against
  the face map of the session the stage was bound to (bindStage clears marks on another session).
- That the deploy guard asks for `fleet` with `cad_simplify` and `app` even when the fleet is current. It cannot tell
  a current fleet from an older one, and a warning would let back the defect it closes (older workers refusing the
  `simplify` key); the cost is a longer deploy of a personal environment, never shared dev or production.

## 2026-12-05 - a seventeenth review: two defects fixed, two answered before

| # | defect | fix |
|---|---|---|
| 1 | the held-and-loaded refusal, moved early in the fifteenth and sixteenth reviews, still came before the shell decline: a shell part with such marks could not be confirmed, though its marks were about to be dropped | the early call is gone; the refusal runs only in `_marked_faces`, after every decline. The fifteenth review's reason for moving it was wrong: `shell_check.start_if_asked` starts the shell check once per session and only when a shell was asked for, so a refused confirmation that started it costs nothing and a retry starts nothing again |
| 2 | one feature at a time (the joint call failed), a feature was counted removed whenever the kernel returned a shape - the joint call's test that its faces are gone was not made, so a feature still in the part could be reported removed | the same test: a feature whose faces are still there is "left in place", and that call's output is not taken |

Answered before: the API's `simplify` key refused by workers on an older image during a rollout (kept with reasons
in the thirteenth review; the deploy guard asks for `fleet` with it in a personal environment), and the branch's size
(the split into six reviewable PRs, above).

Verified (the fifteenth review's fixes, a04e686a8), live on raymond as a pair on one deployment: unticked asks
nothing, nothing removed, no gaps; ticked, 24 fillets removed (0.003%, check 28.5 s), simplified, built from simplified
geometry, no gaps. Rescreened (the seventeenth review's removal change, 65fbacff5, rs20): all 47 identical to rs19.

## 2026-12-05 - an eighteenth review: one defect and four small ones fixed, two kept with reasons

| # | defect | fix |
|---|---|---|
| 1 | a dispute run that delivered nothing (it failed before any rebuild) still recorded the parent's simplified mesh as inherited, so its manifest said it was built from simplified geometry and a dispute of it was told the same | the terminal record is told whether the run delivered (status succeeded); only then is the parent's record inherited |
| 2 | small: the job schema said `simplification` is None on a run that recorded none, while every run that ends now records `{asked: false, ran: false}` | the schema and the API say so: read `asked`, never whether the section is there |
| 3 | small: a face that matched both a held and a loaded mark was counted as "could not be found" | its own note ("matched both ... used as neither"); the customer's words say the marks "could not all be matched", which is true of both |
| 4 | small: a marked load with no clear direction pushed across the quick box's second axis, where the standard load reads the tight box | the tight box |
| 5 | small: a ticked run switched to "Repair CAD only" in the chat said "the run stopped before simplification" | its own words: the customer chose to repair the CAD only, so nothing was meshed |

Kept, with reasons:
- That a simplified run whose AI carry fails late gives the fallback decision no time of its own. One AI clock for the
  carry and its fallback is the seventh review's choice (a slow model is waited for once); with no time the decision
  is the saved one for the same question when there is one, else the rules' own plan with a note saying so. The plan
  step's answer cannot stand in: it names the upload's zones, which reach a simplified part only through the carry.
- The deploy guard's cost on an app-only redeploy (the sixteenth review's answer).

Rescreened (the eighteenth review, 158def375, rs21): 46 of 47 identical to rs20; nist_ctc_05 keeps 13 again with hole19
in place of hole13 - which of the two borderline holes' pieces finish inside the check's clock, the variance seen in
rs16-rs19. The eighteenth review's kernel changes are in the marked-faces paths, which the rescreen (standard load, no
marks) does not run.

Verified (the sixteenth and seventeenth reviews, 65fbacff5), live on raymond as a pair: the heat sink unticked asks
nothing, nothing removed, no gaps; ticked, 24 fillets removed (0.003%, check 38.3 s), simplified, built from simplified
geometry, no gaps - a ticked FEA run still carries the purpose "structural", so the structural-only gate keeps it.

## 2026-12-05 - a nineteenth review: no defect; three small ones fixed, four kept with reasons

The first review of the branch with nothing above a small finding.

| # | small finding | fix |
|---|---|---|
| 1 | a joint removal that took nothing off handed back the kernel's output, which may be reshaped round what it left | the part as it was |
| 2 | a part whose volume read 0 passed the volume cap ("no change") | refused: the material moved cannot be bounded |
| 3 | the deploy guard refused a shared-dev run that ticked `cad_simplify`, where the setting is never on | the guard applies with a slug only |

Kept, with reasons:
- That when the driver solve fails, the check waits for the original's solve beside it before abstaining. A cost on a
  rare path (no driver), bounded by the check's clock, never a wrong answer; stopping a running child needs a cancel
  path through the runner that nothing else needs yet. Noted for later.
- That a tick is not told about on a worker with simplification off when the dispatch carried no choice. That needs
  the approval's store read to fail on a deployment whose API offers the box while its workers have it off: the run is
  the off deployment's own, and reading the confirmation at every run's start there is what the fifteenth review removed.
- That CG accepts a residual within 10x its tolerance: RTOL is 1e-9, so 1e-8 - four orders below the 1e-4 energy changes
  the check reads.
- The screen margin, 0.5 shipped against 0.8 approved: the owner's, recorded above.

Rescreened (the nineteenth review, cf7e4403d, rs22): all 47 identical to rs21.

## 2026-12-05 - a twentieth review: one defect and one small one fixed, three kept with reasons

| # | defect | fix |
|---|---|---|
| 1 | the run's one AI clock started before the carry staged and measured the upload (up to MEASURE_ORIGINAL_S, 60 s, on a cache miss): a carry that then failed left the fallback AI step about no time, where the same part unticked has its whole wait - ticking simplify changed the plan, which AI-fea-10 is there to prevent | the measure has its own bound and the clock starts when a model may first be asked (after it); a carry that never started it leaves the AI step its whole wait. A slow model is still waited for once. This sharpens the eighteenth review's "kept": that answer was right about the model and wrong to count the measure on its clock |
| 2 | small: a tick an API client sent with "Mesh my file as uploaded" or "Repair CAD only" was dropped without a word (the console holds the box for both) | the confirmation records why, as for a shell part, and the declaration says it |

Kept, with reasons:
- That an API with simplification off carries no choice, so a worker with it on reads the session's confirmation. That
  takes a partial deploy of a personal environment (the API's tick dropped, the fleet's not); carrying an explicit
  "not asked" when off would put the key into every shared-dev and production dispatch, where an older fleet refuses it.
- Marking before the stage settles, and the deploy guard's cost: the sixteenth review's answers.

Verified (the nineteenth review's fixes, cf7e4403d), live on raymond as a pair: unticked asks nothing, nothing removed,
no gaps; ticked, 24 fillets removed (0.003%), simplified, built from simplified geometry, no gaps.

## 2026-12-05 - a twenty-first review: one defect said (its structural fix left open), one small one fixed

| # | defect | fix |
|---|---|---|
| 1 | a dispute that rebuilds meshes the run's own geometry - the upload, from the parent's dispatch (agents/builder/attempt.prepare stages `materialized(state)`) - and passes no simplification node (pipeline/graph.py: reviewer -> classifier -> builder): a customer who asked for simplification got the removed features back, and the section said nothing (`said` "" for any dispute run) | SAID: a dispute run that rebuilt says "this mesh was rebuilt from your part as uploaded", and, when the parent had removed features, that they "are back in it" |
| 2 | small: on a run that then delivered no mesh, every decline still ended "so the part was meshed as uploaded" | the section is told whether the run delivered; one that did not ends "so the part was not simplified" |

OPEN (owner): the rebuild itself. CAD repair has the same shape - a dispute's rebuild of a repaired job meshes the
unrepaired upload, because the rebuild stages the run's own geometry and passes no repair node either. The fix is the
same for both: seed a dispute run's geometry from what its parent meshed (the repaired or simplified STEP its delivery
kept), so a rebuild changes the mesh and never the part. That changes how every dispute run is seeded, for repair as
well as simplification, so it is left for a separate change rather than folded into this branch.

Kept, with reasons:
- `meshed: true` on a simplified run whose mesher then failed: the fourteenth/fifteenth reviews' answer (the flag says
  which geometry the run worked on, as `built_from_repaired_geometry` does; `required_ready` says whether a mesh came).
- The held-and-loaded refusal after the shell check starts: the seventeenth review's answer (it starts once per
  session, and only when a shell was asked for).
- The download label "(.step)" on a `.stp` file: the same format, and the same label repaired and returned CAD carry.
- The branch's size: the split into six PRs, above.

## 2026-12-05 - a twenty-second review: one defect said, two kept with reasons

| # | defect | fix |
|---|---|---|
| 1 | a simplified run whose AI-fea-10 carry failed (the upload not measured in time, no answer that held on it, no faces matched) planned on its own, and the plan could differ from the one costed at the plan step, without a word | the plan's words say so: the AI's choices for the part as uploaded could not be carried over, so the mesh was planned on its own and can differ from the plan shown before the run. The plan step's answer cannot stand in uncarried (it names the upload's zones), and where the upload was not measured there is no map to carry it by; where it holds on the upload the carry already uses it without asking a model |

Kept, with reasons:
- That a pooled child's `readline()` could block past its budget after `select` saw a partial line. The child answers
  with one short line (its spec path) in one flushed write, under PIPE_BUF, which a pipe delivers whole: readable
  means the line is there.
- The branch's size: the split into six PRs, above.

Verified (the twentieth review's AI clock, 7742f3702), live on raymond as a pair: unticked asks nothing, nothing
removed, no gaps; ticked, 24 fillets removed (0.003%, check 29.9 s), simplified, built from simplified geometry, no gaps.

## 2026-12-05 - a twenty-third review: two defects and three small ones fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | a carried AI-fea-10 answer that the simplified part's own brief refused made `decide()` ask the model again, and the plan said nothing (`not_carried` was set only when there was no carried answer) | not carried is said whenever the answer used is not the carried one |
| 2 | marks that could not be checked at confirmation (the face map unreadable) were stored as "unchecked" and protected nothing: a feature on a face the customer marked could be removed, against the stage's promise | the confirmation is refused (503, nothing stored) and confirmed again; the console keeps the marks on a refused confirmation. The fourteenth review's "unchecked" words stay for records stored before |
| 3 | small: with the FEA AI step off, every simplified plan said the AI's choices could not be carried over | never with the AI step off |
| 4 | small: a flow or thermal run on a worker with simplification on read the stored confirmation at start, then threw the answer away | not read for a run that is not structural |
| 5 | small: a simplified run that then delivered no mesh still said the features were removed "to make the mesh smaller and the solve faster" | "before meshing, but no mesh was delivered" |

Kept: the screen margin (the owner's) and the branch's size (the split, above).

## 2026-12-05 - a twenty-fourth review: one defect fixed, small ones kept with reasons

| # | defect | fix |
|---|---|---|
| 1 | a stage form drawn again after a confirmation (a reload, a change of unit) came back with the tick but without the held and loaded marks; confirmed again, it stored none, and the run fell back to the standard load case | the offer carries the confirmed marks (`simplify_marks`, as `{id, label}`, capped at the face limit) and the console puts them back as chips when the box comes back ticked and no marks are shown |

Kept, with reasons:
- The "unchecked" marks wording: no new record can carry it since the twenty-third review, but records stored
  before it still can, and their result must still say the marks protected nothing.
- A measure of the upload that overruns its bound keeps running in its thread until the kernel returns; the run
  no longer waits for it (the AI clock starts at the bound), and the thread holds no lock the run needs.
- The screen margin (the owner's) and the branch's size (the split, above).

## 2026-12-05 - a twenty-fifth review: two defects and two small ones fixed, one kept

| # | defect | fix |
|---|---|---|
| 1 | a joint removal the kernel called a success but that took nothing off (a reshaped body, every feature still there) was refused as "could not be removed cleanly" without trying the features one at a time, which runs only when the joint call fails outright | a joint call that removed none of several features is treated as a failed one: each is tried alone, under the same clock and the same left-in-place test |
| 2 | a mark that could not be matched on the part protected only a square of its area round its centre, short of the ends of a long or curved face (a 100 mm bore protected over about 56 mm): a fillet at its mouth could be removed from a face the customer marked | the face map's signature carries the face's own box from its triangles (`box_m`), and the protection uses it; a mark stored before keeps the square. Matching a face still compares its area and centre only, so the box costs one pass over the triangles per mark, never one per face matched |
| 3 | small: a simplified run that failed but still shows the mesh the reviewer would not pass said "no mesh was delivered" | "the run ended without a signed-off mesh" |
| 4 | small: a dispute's rebuild that failed still said "this mesh was rebuilt from your part as uploaded" | "the mesh was to be rebuilt from your part as uploaded, but the run ended without a signed-off mesh" |

Kept, with reasons: the measure of the upload that overruns its bound (the twenty-fourth review's reason, checked
this time): its `_PENDING` entry is keyed on its own temporary workspace, and with the suspect checks off it only
reads the measure cache, never writes it, so nothing it touches is shared with the run. What it costs is CPU until
it returns, and only when the upload was not measured before (the stage card measured this same file, so the cache
usually answers at once). The simplified STEP stays offered on a delivered run only: a run that failed delivers
nothing. The screen margin (the owner's) and the branch's size (the split, above).

Verified (the twenty-third and twenty-fourth reviews, 22d930639), live on raymond as a pair: unticked asks nothing,
nothing removed, no gaps; ticked, 24 fillets removed (0.003%, check 39.2 s), simplified, built from simplified
geometry, no gaps. (The twenty-second review's deploy, e3f7a4071: ticked the same, 0.003%, check 34.1 s; its unticked
drive did not see the stage's box within five minutes of a cold start and made no run, so the drive now waits ten.)

Rescreened (the twenty-fifth review, rs23): 46 of 47 identical to rs22. nist_ctc_05 was refused at the check's
120 s limit (verify 118.1 s) where rs22 kept 13 at 115.6 s; rerun alone, twice each, the commit before this review
and this one both refuse it at 118.1 s with the test suite loading the machine's other cores: the part sits at its
limit, which is load, not the change (the package check calls the kernel directly, not the removal this review
changed). A refusal meshes it as uploaded.

Rescreened again on a quiet machine (the twenty-fifth review, 242914075): nist_ctc_05 alone keeps 14 at 99.2 s, as the
ledger's proof did - the rs23 refusal was the load beside it.

Verified (the twenty-fifth review, 242914075), live on raymond as a pair: unticked asks nothing, nothing removed, no
gaps; ticked, 24 fillets removed (0.003%, check 41 s), simplified, built from simplified geometry, no gaps.

## 2026-12-05 - a twenty-sixth review: one defect, two small ones fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | when a mesher's handback repaired the simplified part, the repair card offered a "Repaired STEP" that is the simplified part, missing the features simplification removed, with nothing saying so - it read as the customer's own part repaired | the repair card says it ("This repaired STEP is your part after simplification: the small features it removed before meshing are not in it."), and the simplification card says where the part went (repaired before it would mesh, handed back as the repaired STEP). The file is not delivered twice under two names |
| 2 | small: marks brought back with the confirmed tick (the twenty-fourth review) were chips only, not lit on the part, and their chip's x had no light to take | brought back through the face pick itself (`restoreMark`): asked for by id (`GET .../check/faces/by-id/{id}`, scoped as the click lookup is), lit, and dropped with the chip. The FEA form is bound before its scene, so the marks wait for the scene's session, and binding it never clears them as another part's |
| 3 | small: the state contract said the run reads its choice from the stored confirmation | it names the dispatch, frozen at approval, with the confirmation as the older API's fallback |

Kept, with reasons:
- The API's `simplify` key refused by an older worker (the thirteenth review's answer: only while the image and the
  setting arrive together, which the deploy guard covers in a personal environment, and never in shared dev or
  production, where the setting is turned on over an image that already reads it). A fleet redeployed from another
  branch under this branch's API is a mismatch any change to the dispatch has.
- The "unchecked" marks wording, for records stored before the twenty-third review (the twenty-fourth's answer).
- The branch's size: the split into six PRs, above.

## 2026-12-05 - a twenty-seventh review: one defect and one small one fixed, one kept

| # | defect | fix |
|---|---|---|
| 1 | the check trimmed the very shapes it was handed (`verify_package`: a plain Boolean on `original` and `simplified`), and a Boolean may widen its arguments' tolerances: the caller then wrote that `simplified` as the delivered STEP, and rebuilt, corner-checked and T0-checked on that `original` - with a marked load the trim is the part itself, so the clusters' removals ran on the original too. The same drift `too_large_to_check` copies to avoid (KFL08, 3 Dec) | both are trimmed as copies (`verify._copy`, the one `too_large_to_check` now uses too) |
| 2 | small: a confirmed mark whose face the part no longer has (its face map gone: 404) logged an error each time its form was drawn again | skipped quietly |

Kept, with a reason: a held and a loaded mark that land on one face are said as "could not all be matched" - chosen
in an earlier review ("matched", not "found") so the words hold for that case too; it ends the same as a lost mark
(the standard load, and the marks' places protected).

Rescreened (the twenty-seventh review, rs24): 46 of 47 identical to rs22; nist_ctc_05 keeps 13 with hole13 in place
of hole19 as its last, borderline one - the part's known timing variance in which borderline hole the clock reaches.

## 2026-12-05 - a twenty-eighth review: one defect and three small ones fixed, one kept

| # | defect | fix |
|---|---|---|
| 1 | marking for simplification outlived the intake: the face pick's reset (another upload) cleared the chat's chips but left marking on and the held/loaded rows full, and the next stage, finding no old stage to compare, cleared neither - every click on the next part went into the last part's hidden row, and counted as ready before its stage settled | the reset turns marking off and clears both rows |
| 2 | small: a refusal whose package went over the limit, beside a feature over it on its own, fell through to "none could be shown to change stiffness clearly less than" the limit - though the package's features each were | the "together" sentence is of the features under the limit alone ("4 of them change stiffness by less than 0.10% each on their own ..., but removed together ...") |
| 3 | small: one feature whose kernel call failed was tried again one at a time - the same call, the same answer, about 10 s more of the removal's clock on a large part | asked once |
| 4 | small: inspection counted inside fillets as removable, which the attempt always skips (`inside_corner`): a part with only those was "candidates", said "N removable features", and its attempt read and recognised the part again only to refuse | inspection counts what the attempt could remove (`contracts.could_remove`); such a part is "none", and its run says no feature could be removed. The attempt still records each inside fillet's reason beside anything it can remove |

Kept: the deploy guard's cost on an app-only redeploy (the sixteenth review's answer).

Rescreened (the twenty-eighth review, rs25): 46 of 47 identical to rs24; nist_ctc_05 keeps 12, its last borderline
hole not reached within the clock with the test suite loading the machine (its known variance).

Verified (the twenty-sixth review, 5d693e763), live on raymond: the pair as before (unticked asks nothing, nothing
removed, no gaps; ticked, 24 fillets, 0.003%, check 29.7 s, simplified, built from simplified geometry, no gaps), and
the new by-id face lookup on a session before its run: `Face_1` answered 200 with its triangles and its box, a face
the part does not have answered `{"id": null}`.

Verified (the twenty-seventh and twenty-eighth reviews, 66ef3d7dc), live on raymond as a pair: unticked asks nothing,
nothing removed, no gaps; ticked, 24 fillets removed (0.003%), simplified, built from simplified geometry, no gaps.

## 2026-12-05 - a twenty-ninth review: three defects fixed, one small one fixed, one kept, one for the owner

| # | defect | fix |
|---|---|---|
| 1 | a confirmed mark whose face was also a chip under the chat box was skipped when its form was drawn again (`restoreMark` looked with `chipOf`, which with marking off searches the chat's chips): confirmed again, the mark was gone and the run fell back to the standard load | it looks in its own row only |
| 2 | measuring the upload for the AI-fea-10 carry ran in a thread that its bound only stopped waiting for: on a measure-cache miss it went on ray-tracing beside the run's own measuring and meshing (kept twice before, on the ground that the cache usually answers - but a large part's first run misses) | measured in a child process (`cad/midsurface.run_bounded`, a new interpreter, JSON in and out) that is killed with everything it started at the bound; it hands back the record, each face's place and the diagonal |
| 3 | a simplified run restarted from its checkpoint on another worker fetches its geometry again - the upload - and the simplified file stayed on the first worker: the mesh was of the upload, while the card said the features were removed "to make the mesh smaller" | the card says it: "The features were removed, but the run then restarted on another machine and meshed your part as uploaded, so this mesh still has them." The record already said not meshed simplified, and no simplified STEP is offered |
| 4 | small: the chat card (a part shown off any stage) offered "Mark where it's held" with no part to click - a click could only fail, or mark another part still bound | no marking buttons off a stage; marks confirmed before still come back and can still be dropped |

Kept, with a reason: an attempt past its own clock is abandoned in its thread, as the repair's is - each of its
phases runs on the same deadline (the removal clock, the check's deadline, the solver children carry it and are
killed), so only a kernel call already under way can run on, and what it writes is never read: the run has already
declined and meshes the geometry it had.

For the owner: a resumed run re-deriving its geometry. The resume fetches the upload (`fenced_checkpointer`), so a
run that promoted a repair or a simplification on a worker that then died meshes the upload on the next one - the
repair's lineage has the same gap. Keeping the derived file (uploading it at promotion, fetching it on resume) is the
structural fix, and it is shared with the repair, so it is left for the owner; the simplification now says what
happened.

## 2026-12-05 - a thirtieth review: one defect and two small ones fixed

| # | defect | fix |
|---|---|---|
| 1 | on a run resumed on another worker (it meshes the upload: the twenty-ninth review), the reviewer was still told the removed features were missing "by design and not a finding" - a feature the mesher really lost would pass - and the FEA plan still carried the upload's AI answer and said the part was simplified | one test of whether the run still meshes the simplified part (`simplify_promote.simplified_part_in_use`: its geometry is the simplified file, or a handback's repair of it), read by the reviewer's note, the AI-fea-10 carry and the plan's "not carried" words alike, and by the result section |
| 2 | small: the resumed card replaced only its sentence, so it still drew the "simplified" heading, the stiffness meter and the removed list beside words saying the mesh still has them | outcome `resumed`, `ran` false, the sentence alone |
| 3 | small: the declaration's "could not be checked just now" words for "unchecked" marks, which nothing has written since the twenty-third review | removed. They were kept for records stored before that review - but those exist only in this branch's personal environment: the branch never shipped |

## 2026-12-05 - a thirty-first review: two defects and one small one fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | after a resume (the upload fetched again) and then a mesher repair of it, the repaired CAD handed back was the file the simplification replaced - left on the first worker, or the upload under that path - never the repair the mesh was built from | the replaced file is handed back only while the run still meshes the simplified part (`simplified_part_in_use`); otherwise the run's own geometry, and no native-format copy of an earlier repair |
| 2 | the removal clock could be overrun: the joint kernel call, the redo of a partial joint removal and each round that puts back corner-making features started without looking at it (TIME-6: no kernel call starts past it) | every one goes through `remove_features`, which now looks first: past the clock nothing starts and the features stay in as late |
| 3 | small: the state contract said `simplify_requested` is true only where the worker's switch is on | a ticked dispatch reaching a worker with it off stays true, by design: the attempt declines as `off` and the card says so |

Kept, with reasons:
- That inspection and the attempt each read and recognise the part. OpenCASCADE shapes do not cross nodes or
  checkpoints, so the attempt reads the part again whatever it is given, and recognising on the very shape it removes
  from ties the face numbers to that shape - numbers carried from another reading could name the wrong faces.
- The deploy guard's cost (the sixteenth review's answer) and the branch's size (the split, above).

Rescreened (the thirty-first review, rs26): 46 of 47 identical to rs24. nist_ctc_05 was refused (its package of the
six features checked in time measured -0.111%, over the budget), where rs24 kept 13. Rerun beside the commit before
this review, each on its own cores with the test suite loading the rest, the two refused it identically (-0.114%),
then both ran out of the check's clock: the part's outcome follows the time the machine gives it (on a quiet machine
it keeps 14), not this change - which only stops kernel calls starting past the removal clock, and the removal here
took under 3 s. A refusal meshes it as uploaded.

## 2026-12-05 - a thirty-second review: one defect and two small ones fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | a hole of any size was removable: only blends had a size limit (`BLEND_RATIO`), so a pipe fitting's bore, a bearing seat or a fan shroud (radius 0.13 to 0.33 of the diagonal on the rescreen set) was a candidate, kept out only by the stiffness check | `recognise.HOLE_RATIO` = 0.08: a hole of that radius over the diagonal or more is reported and never removable, like a slot end. On the 47-part rescreen the largest hole ever kept was 0.064 (an SK08 mounting hole); 13 of 540 holes sit between 0.05 and 0.1 |
| 2 | small: the reviewer was told the recogniser's ids ("blend3, hole0"), which mean nothing on a picture | the kinds counted: "removed 24 small fillets and 2 small holes on purpose" |
| 3 | small: the simplification box's fieldset carried the repair choice's class, which `readRepairChoice` reads the first of - right today only because the repair choice is drawn first | its own class (`sc-choice`), styled with the repair choice's rule |

Kept, with reasons:
- A run resumed after a repair that came before the simplification hands back the upload under the repair's name. It
  is the same gap as the twenty-ninth review's: the derived files are not kept across workers, and the structural
  fix (upload them at promotion, fetch them on resume) is shared with the repair and left for the owner.
- The deploy guard's cost (the sixteenth review's answer) and the branch's size (the split, above).

Live (the thirtieth review, ee9433909, deploy 47223498493), heat-sink-19x19x5mm: unticked run 989dfa94 not asked and
nothing removed; ticked run a6af33d9 removed 24 fillets at 0.003% (limit 0.10%), the driver beside the original's
check, no gaps.

Rescreened (the thirty-second review, rs27): 46 of 47 identical to rs24. nist_ctc_05 again ran out of the check's
clock with the test suite loading the other cores (a cluster timed out); rerun alone it keeps 14, as before. Its one
hole over the new limit (hole6, 0.14 of the diagonal) was never kept.

## 2026-12-05 - a thirty-third review: two defects and one small one fixed, one kept

| # | defect | fix |
|---|---|---|
| 1 | a feature the customer had asked to mesh finely could be removed first: faces picked on the model with a note ("0.2 mm elements here", NOTE-17) were never kept, so the fillet went, and the plan then said the picked face "is no longer on the model" and applied nothing | at dispatch, when simplification is ticked, the faces picked with the user's own notes ride the marks as `noted` (with the part's diagonal when no mark carried it: `pipeline_run._with_noted_faces`); `pick_boxes` keeps every feature on or next to them, under the standard load - a noted face is neither a support nor a load. The card's words say "a face you marked or picked" |
| 2 | after a resume, a declined repair's view drew nothing: it took the original from the file the simplification replaced, whose path is the first worker's | that file only while the run still meshes the simplified part (`simplified_part_in_use`); otherwise the run's own geometry - the upload fetched again, as before simplification existed |
| 3 | small: the confirmation promised "the simplified STEP is delivered with the mesh", which a handback repair or a resume does not do | "when the part meshed is a simplified one, its STEP is delivered with the mesh" |

Kept: a resumed run hands back the upload as the repaired CAD (the thirty-second review's kept item, and the
twenty-ninth's gap): the owner's.

Rescreened (the thirty-third review, rs28): 47 of 47 identical to rs24, nist_ctc_05 included (it kept its 13).

## 2026-12-05 - a thirty-fourth review: two defects in the thirty-third's fix, one kept

| # | defect | fix |
|---|---|---|
| 1 | the faces picked with notes were read to the marks' cap of 20: a customer who picked 30 across two notes had the last 10 unprotected | no cap for noted faces (the notes bound how many there are); the marks keep theirs (`simplify.MAX_MARKS`) |
| 2 | the noted faces carried the signature stored when the note was sent, scaled by the diagonal read at confirmation or at the run's start: a unit confirmed in between (inches, then millimetres) put their boxes 25 times away from the faces | read again at dispatch from the session's face map in the unit in force, with the diagonal they are measured against (`face_pick.noted_faces` -> `noted_diag_m`); `pick_boxes` scales each set by its own diagonal. A face no longer on the map is left out |

Found while testing the fix: with noted faces and no marks, the picks were resolved for a load case they do not
have and said "the marked faces came without the part's size"; picks are resolved now only where supports or loads
were marked.

Kept: the branch's size (the split, above).

Rescreened (the thirty-fourth review, rs29): 46 of 47 identical to rs24; nist_ctc_05 kept 10 with the suite loading
the other cores, and 14 rerun alone. The rescreen carries no picks, so nothing this review changed is on its path.

## 2026-12-05 - a thirty-fifth review: one defect fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | a ticked confirmation with marks went through when the session's face map was gone (the check re-ran, or its map object was missing): every mark was dropped, the run used the standard load with nothing protected, and a feature on a face the customer marked could be removed - the promise the store-failure refusal (503) keeps | refused (409, `MARKS_NO_MAP`), nothing stored: the part is reloaded, and the stage offers marking only where there is a map. A mark missing from a map that is still there is dropped and said, as before |

Kept, with reasons:
- With the API's switch off and the workers' on (an app-only redeploy that unticked `cad_simplify`), approval carries
  no choice and the worker reads the stored confirmation. Sending `{requested: false}` instead would reach workers of
  a fleet not yet carrying the key; the deploy guard's cost was settled in the sixteenth review. A personal-environment
  configuration, not a product path.
- Assembly pick ids (`Part_k_Face_n`, `Region_n`) are matched by area and centroid, not by number: the per-part number
  is not the part's TopExp order, and two faces only collide when both their areas and their centres agree.

## 2026-12-05 - a thirty-sixth review: one small defect from the thirty-fifth fixed, one wording, four kept

Live (the thirty-fourth review, 00fe9c3cc, deploy 47239593632), heat-sink-19x19x5mm: unticked run 268062f9 not asked,
nothing removed; ticked run 6aeb0146 removed 24 fillets, built from the simplified part, no gaps. And the
thirty-second's (3a64ee4b7, deploy 47232236101): 44b4bcc1 not asked; 73515bfd 24 fillets at 0.003%, no gaps.

| # | defect | fix |
|---|---|---|
| 1 | small, made by the thirty-fifth review's refusal: with the face map gone, the stage still showed the confirmed marks again on every reload, so every confirmation carried them and was refused - "reload and mark them again" could never pass | the check shows the confirmed marks again only where it kept a face map (`simplify_offer(has_faces=)`); the tick is still shown |
| 2 | wording: the job API promised a `simplification` section on every ended run; a run the reaper finalized after a crash has none | the schema comment and `simplification_section_of` say so |

Kept, with reasons:
- A dispatch carrying `simplify` reaches workers of an older image that refuse the key, in a personal environment
  whose fleet is redeployed from another branch while its API keeps the switch on. Once merged every worker carries
  the key; until then the deploy guard (the sixteenth review's answer) covers the one-run case.
- An attempt past its clock is abandoned in its thread, as the repair's is (the twenty-ninth review's answer).
- A resumed run hands back the upload as the repaired CAD: the owner's item (the twenty-ninth review).
- The branch's size (the split, above).

## 2026-12-05 - a thirty-seventh review: nothing important; two small ones fixed, five kept

| # | defect | fix |
|---|---|---|
| 1 | small: when the section could not be built, its fallback said "the part was simplified" from the lineage alone - also of a run resumed elsewhere, which meshed the upload | the fallback says what the main path says there (`resumed`) |
| 2 | small: a removal that worked but was put back for inside corners, whose redo then started past the removal clock, was refused as "could not be removed within the removal limit" | the corners are named as the cause when every failure is a corner, or a corner and the rest late (`inside_corner`) |

Kept, with reasons:
- The resumed run's repaired CAD (the owner's item, twenty-ninth review).
- The API's switch read for the offer while the workers' decides (a fleet-only redeploy that drops it): the same
  personal-environment configuration as the thirty-sixth review's first kept item.
- A store failure while approval reads the choice leaves the dispatch without it, and the worker reads the
  confirmation at the start: a later re-confirmation reaches the run only with that failure and a re-confirmation
  while it is queued. Refusing the approval instead would fail the customer's approval on a transient store error.
- The original's whole-part solve beside the driver is waited for when the driver fails: the failure path only, and
  the solve is bounded by the check's clock.
- The branch's size (the split, above).

Rescreened (the thirty-seventh review, rs30): 46 of 47 identical to rs24; nist_ctc_05 kept 12 with the suite loading
the other cores, and 14 rerun alone.

## 2026-12-05 - a thirty-eighth review: one defect in the thirty-sixth's fix, four kept

Live (the thirty-sixth review, d8c8f716a, deploy 47247123313), heat-sink-19x19x5mm: unticked run 0e373321 not asked,
nothing removed; ticked run 5be65156 removed 24 fillets, built from the simplified part, no gaps.

| # | defect | fix |
|---|---|---|
| 1 | the check judged "a face map is kept" by its token, the confirmation by whether the map loads: with the token left and the map object gone, the marks were still shown again and every confirmation refused - the loop the thirty-sixth review closed, by another door | the check asks as the confirmation does (`_has_face_map`: `face_pick.current`), only where marks were confirmed with the tick; a store that fails to read shows them (the confirmation then answers 503, to be pressed again) |

Kept, with reasons:
- A store failure at approval and again at the run's start reads the tick as not asked, said nowhere. It needs two
  store failures in a row; the run is then the run as it always was.
- The staging proof's reserve (90 s) covers one rung, not the three: a file whose first rung fails can end
  `not_proved` and be meshed as uploaded - the safe outcome, said on the card.
- The deploy guard's cost (the sixteenth review's answer) and the branch's size (the split, above).

## 2026-12-05 - a thirty-ninth review: one defect and one small one fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | confirmed marks were shown again on any face map that loads: a check run again keeps a new map, which may number the faces anew, and the restored "Face_12" was then re-checked against - and tied to - whatever face that map numbers 12, protecting the wrong face and solving under the wrong support | the marks are stored with the token of the map they were checked against (`simplify_faces.map`; a new token for every map the check keeps), and shown again only while that map is in force and loads (`face_pick.current_token`). On a new map they are not shown: the customer marks again |
| 2 | small: a ticked box was dropped without a word when the deployment stopped offering simplification between drawing the form and Proceed | said, as the other drops are (`unavailable`) |

Kept, with reasons:
- A worker with the switch off and a dispatch without the choice (an API switched off too) reads the tick as not
  asked: both halves of the deployment are off. A tick confirmed before they went off is then not said on the card -
  a deployment switched off under a confirmed session, in a personal environment until this merges.
- An attempt past its clock is abandoned in its thread (the twenty-ninth review's answer).

## 2026-12-05 - a fortieth review: two defects fixed, four kept

| # | defect | fix |
|---|---|---|
| 1 | a face picked with a note was looked up by its id alone and signed again from whatever face now has that id: after a check run again (faces numbered anew) the wrong place was kept, and the feature beside the face the customer picked could be removed | each noted face is checked against the signature the note stored (`face_map.find_face`: the same id with that area and centre, else the one face that has them, under the unit the note was signed in - each common unit ratio tried, the current one first) and only then signed again in the unit in force. One no longer on the model is left out and logged, never guessed |
| 2 | marks that did not all match the face map still left a ticked confirmation: the lost ones protected nothing (and a lost role changed the load case), said only in one sentence of the declaration | refused (409, `MARKS_GONE`), nothing stored, to be marked again - as with no map at all (the thirty-fifth review). The declaration's "could not be found" sentence went with it: no record carries dropped marks now |

Kept, with reasons: the resumed run's repaired CAD (the owner's item); an attempt past its clock abandoned in its thread
(the twenty-ninth review); inspection and the attempt each reading the part (the thirty-first review); the branch's
size (the split, above).

Live (the thirty-eighth review, 55e604796, deploy 47254405432), heat-sink-19x19x5mm: unticked run 9e15a87b not asked,
nothing removed; ticked run eb46efef removed 24 fillets, built from the simplified part, no gaps.

## 2026-12-05 - a forty-first review: one defect and one small one fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | a stepped hole joined by a chamfer (a bearing seat over a smaller bore: cylinder, cone, cylinder) is one feature, but it was sized by whichever cylinder seeded it: with the seat below, the bore - so the size limit (HOLE_RATIO) passed a seat of 0.105 of the diagonal, and the protection pad was the bore's | sized by its widest cylinder; its mesh cost stays the seed's. A flat step parts the two, each then sized by its own cylinder |
| 2 | small: the "not available" drop of a tick said "the part is meshed as uploaded", also on a run whose part is repaired first | it says only that simplification was not used |

Kept, with reasons:
- A refused marks check comes after the confirmation has fixed a converter's unit and may have started the shell
  check: both are what the confirmation would do anyway, once per session, and the refusal stores nothing of the
  choice.
- Marking counts the stage as ready before it settles (`ready()`'s `|| marking`): that is how marking works on the
  FEA stage, and every mark is checked again at confirmation (MARKS_GONE, the fortieth review).
- The branch's size (the split, above).

Rescreened (the forty-first review, rs31): 46 of 47 identical to rs24; nist_ctc_05 kept 13 (a different last hole)
with the suite loading the other cores, and 14 rerun alone, as before. None of the 540 holes of the set changed size
under the stepped-hole rule: no chamfer-joined steps there.

## 2026-12-05 - a forty-second review: one defect fixed, three kept

Live (the fortieth review, f788b3abd, deploy 47261041517), heat-sink-19x19x5mm. The marks' contract through the API on
a fresh session (`live_marks.sh`, no run started): marks on Face_1 (held) and Face_2 (loaded) confirmed (200) and came
back with the tick; a confirmation marking a face not on the model was refused (409, "Some of the faces you marked are
no longer on the model as checked now") and the marks confirmed before stayed. The pair: unticked run a9bbcba1 not
asked, nothing removed; ticked run 9d329b21 removed 24 fillets, built from the simplified part, no gaps.

| # | defect | fix |
|---|---|---|
| 1 | the marks check read the face map four times (is there one, the held marks, the loaded marks, the diagonal) and its token a fifth: a check keeping a new map in between could store the old map's faces under the new map's token, which then showed them again on the renumbered map | one read of the map and its token (`face_pick.snapshot`), every mark checked and measured against that map (`verify_on`, `diag_on`) and stored under its token |

Kept, with reasons:
- A chat card for the part (no stage, no part to click) replaces the stage's form: the marks made on the stage are
  cleared with it, so the card shows exactly what its confirmation sends - no marks, the standard load, said.
- The engine ladder can mesh the simplified part with an engine other than the one its staging was proved for: the
  repaired part's promotion proves staging the same way (simplification mirrors the repair), and an engine that cannot
  stage it fails over as for any geometry.
- The resumed run's repaired CAD (the owner's item) and the branch's size (the split, above).

## 2026-12-05 - a forty-third review: one small defect fixed, one wording, three kept

| # | defect | fix |
|---|---|---|
| 1 | small: a face picked with two notes - once under a number a renumbering gave another face, once under its own - was listed twice among the noted faces (find_face's own-number match does not look at the faces already taken) | listed once |
| 2 | wording: `face_pick.snapshot` claimed no map could be paired with another's token; one window is left (keep() stores the session's map object before the check records the new token) | said, with its outcome: marks stored in that window are hidden on the next draw, never shown on a map they were not checked against |

Kept, with reasons:
- "A delivered mesh on a run that did not succeed shows a false simplified-STEP gap": no such run exists - the mesh is
  delivered only on a run that succeeded, and a delivery that fails hands back nothing (`deliver_succeeded_run`), so
  the gap's `required_ready` and the simplified STEP's `succeeded` agree.
- Marks confirmed before marks carried their map's token are not shown again: such records exist only in this
  branch's personal environment (the branch never shipped).
- The branch's size (the split, above).

## 2026-12-05 - a forty-fourth review: two small ones fixed, four kept

Live (the forty-second review, d0f5a5c1e, deploy 47267422938), heat-sink-19x19x5mm: the marks' contract as before
(200, back with the tick; a face not on the model refused 409; the earlier marks kept); unticked run c0dd22a3 not
asked, nothing removed; ticked run 48173d6c removed 24 fillets, built from the simplified part, no gaps.

| # | defect | fix |
|---|---|---|
| 1 | small: confirmed marks whose map is no longer the one in force were hidden without a word - the box came back ticked, and Proceed then stored a tick that protects nothing | the offer says so (`simplify_marks_lost`) and the form shows a line: the faces marked before are not on the part as checked now, mark them again or the standard load is used |
| 2 | small: a worker with the switch off still read the face map to place the noted faces, for an attempt that declines as `off` | placed only where the worker can simplify |

Kept, with reasons:
- The deploy guard (cad_simplify with app needs fleet): the owner's answer in the sixteenth review.
- A chat card (no part to click) shows restored marks it cannot redo: removing them is the way to confirm without them,
  as the refusal's words say ("or confirm without marks").
- The screen margin (0.5 shipped, 0.8 approved): the owner's call, recorded.
- The branch's size (the split, above).

The forty-fourth review's suite had one failure, `test_fea_driver::test_the_same_plan_gives_the_same_mesh` (a gmsh
determinism test this branch does not touch), and 252f59784 was pushed before it was looked at. It is a load flake:
it passed three times alone and its file (56 tests) twice, and the next full run was green. From here a commit waits
for a suite with no failures.

## 2026-12-05 - a forty-fifth review: two defects fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | a mark was checked by its face id alone against the map in force at Confirm: a check that ran again while the form was open (or a store that failed when marks were shown again) could number the faces anew, and the same id then named another face - protected and loaded instead of the one clicked, with nothing said | every face read (`face_at`, `face_by_id`) names the map it was read on (`map`, its token); a mark carries it (`MarkRef`), marks shown again carry the token they were stored against, and a mark on any other map refuses the confirmation (409, mark again) |
| 2 | a face picked in the notes that could not be placed at run start (the map unreadable or gone, or the face no longer found) was left out and the simplification ran on, free to remove a feature on a face asked to be meshed finely | `noted_faces` counts what it could not place; any such face sets `noted_lost`, and the attempt refuses before the file is read (`noted_lost`, said on the card) |

Kept, with reasons:
- The staging reserve covers one rung of the staging ladder, not three: the ladder and its floor are repair's
  (`repair_promote.stages_for`), and simplification mirrors repair; reserving the whole ladder would take a quarter of
  the clock from every part for a slow first-rung failure. Recorded before as the engine-ladder staging.
- A timed-out simplification's thread runs on (the twenty-ninth review): recorded there.
- The branch's size (the split, above).

## 2026-12-05 - a forty-sixth review: one defect and two small ones fixed, one kept

Rescreen rs32 (9d43b2782): 47 parts, outcomes as rs24 except nist_ctc_05, the part that moves with load (13 kept,
one hole another; the review ran beside it); alone on cpus 0,1,16,17 it kept 14, as before.

| # | defect | fix |
|---|---|---|
| 1 | a refusal in which the check measured no feature (every solve failed for a reason not the clock) said "Removing the features would change the result too much"; `cut_mismatch` estimates - the check's own "too small to judge" - were claimed as "would change stiffness by at least X%"; and an unexpected exception of ours was told as "the features could not be removed cleanly" | nothing measured says so (`UNMEASURED_WORDS`); a size is claimed only when every estimate is one the check could judge (else "none could be shown to change stiffness clearly less than" the limit); `failed` says the problem was on our side |
| 2 | small: a noted face not found in the unit in force was searched for over the whole map at every unit ratio, where an unrelated face could fit and be protected in place of the one picked (and `noted_lost` never set) | under another unit only the same face id is taken: a unit change numbers no face anew |
| 3 | small: a mark sent with no map token was told its faces are "no longer on the model" (409), which no reload changes | its own 422 (`MARKS_UNPLACED`) |

Kept, with reasons:
- The branch's size (the split, above).

## 2026-12-05 - a forty-seventh review: nothing to fix, four kept

Live (the forty-fifth review, 9d43b2782, deploy 47277873264), heat-sink-19x19x5mm: a mark carrying its map's token
confirms (200) and comes back with it; one with another map's token is refused (409), as is a face not on the model;
unticked run 359a5b81 not asked, nothing removed; ticked run 4c687396 removed 24 fillets, built from the simplified
part, no gaps. The forty-sixth review's b482739fb (deploy 47283104191): the same - marks 200 / stale 409 / gone 409,
unticked 4b5ee9f6 nothing removed, ticked 8bfe36db 24 fillets, built from the simplified part, no gaps.

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item, shared with repair (recorded above).
- An API with the switch off carries no `simplify` in the dispatch, so a worker whose switch is still on (a fleet not
  redeployed since) reads the stored confirmation: carrying `{"requested": false}` instead would break every dispatch
  to a fleet on an image older than the key (it refuses a payload key it does not know) - the reason the deploy guard
  exists. Shared dev and production never turn the switch on, and the tick so read was the customer's own, made where
  the box was offered.
- The deploy guard (cad_simplify with app needs fleet), twice: the owner's answer in the sixteenth review.

## 2026-12-05 - a forty-eighth review: clean

No correctness defect found (the dispatch plumbing, graph wiring, lineage and delivery, migrations, the marks' route
and its token, the UI and its console copy were read). Kept: the deploy guard (the owner's answer in the sixteenth
review) and the branch's size (the split, above). Two clean reviews in a row (forty-seventh, forty-eighth). The
numerical core (`verify.py`'s judge, package and child pool; `fe_solve.py`) was read least deeply: a review of it
alone follows.

## 2026-12-05 - a review of the numerical core: seven defects fixed, one kept

The forty-eighth review read `verify.py` and `fe_solve.py` least deeply; a review of them alone:

| # | defect | fix |
|---|---|---|
| 1 | a work directory is solved in twice (the bound's package, then the accepted subset, both in `package{m}`; `package_original0` likewise), and `_write_spec` left the first answer there: a second child that died before writing (an OOM kill) handed back the first solve's answer as its own | the answer and the field are deleted before a child starts |
| 2 | the bound accepted a reading of the impossible sign (a one-signed package or group read the wrong way by more than `PACKAGE_SIGN_TOL` of the budget) that every other path calls the meshes disagreeing (`_against_its_sign`) | such a side is `noise`: neither the whole package nor that group is kept on it, and the pieces decide |
| 3 | `by_clusters` divided a bounded group's change - a whole-part reading - by `CLUSTER_READS` with the local estimates, overstating it 11% (a group the bound kept could push the package over) | only the local estimates are divided |
| 4 | a folded mesh (nonpositive jacobians) was found only after the CG, which on an indefinite stiffness can run to the deadline: told as a time-out, and a time-out is never retried, so the straight-sided mesh that would solve was never tried | refused right after assembly, in the words `_retry_mesh` retries |
| 5 | the solve read its clock only every fifth CG iteration: assembly, the Galerkin product, the AMG setup and the power iterations ran unchecked, so a child could pass its deadline by the whole setup and be killed by the parent with its answer lost | read after assembly, before and after the setup, and every iteration |
| 6 | the parent's whole-part geometry (the bound's group Booleans, `_write_package`, its `mesh_tets`) started whatever the clock said | not started once the check's clock is spent ("out of time") |
| 7 | a solver child runs in its own session, so nothing signalled it when its worker died (an OOM kill, a hard task timeout): it went on meshing beside the next job | a watchdog thread in every child kills its own process group once its parent is gone |

Kept, with reasons:
- The Chebyshev smoother's upper bound is 1.1 x a 12-step power estimate, which approaches lambda_max from below: the
  usual margin, and a preconditioner it spoils shows as a CG that does not converge - raised, and the solve falls back
  (ccx below its size limit) rather than giving a wrong number.

Each fix has a test that fails on the code before it (eight).

Rescreen rs33: 47 parts, outcomes as rs24 except nist_ctc_05 under the suite's load (12 kept); alone on cpus
0,1,16,17 it kept 14, as before. Time 1312 s against rs31's 1329 s: a clock read every CG iteration costs nothing.

## 2026-12-06 - a forty-ninth review: two small ones fixed, four kept

Rescreen rs34: outcomes as rs24 except nist_ctc_05 under load (12 kept), as rs33.

| # | defect | fix |
|---|---|---|
| 1 | small: a host without the check's tools (ccx, gmsh, scipy) found out at the check, after recognition, the removals (minutes of kernel calls) and T0 | asked before the file is read (`unavailable` at once) |
| 2 | small: every poll of GET /check read the check record a second time, for a confirmation with marks, to learn its map's token | taken from the record the poll already read; the map's load is cached per token |

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item, shared with repair.
- A worker whose switch outlives its API's reads the stored tick: the forty-seventh review's reason.
- A failed run whose simplification was promoted keeps `meshed` (the manifest's `built_from_simplified_geometry`):
  as repair's `built_from_repaired_geometry`, which a failed run keeps too - it says which bytes the attempts were
  built from; `status` and `required_ready` say no mesh arrived. Simplification mirrors repair.
- The branch's size (the split, above).

## 2026-12-06 - a fiftieth review: one small defect (the forty-ninth's) fixed, four kept

Live (the numerical-core review, cbb53989b, deploy 47292984263): unticked run 9764d42a nothing removed; ticked run
e5da334f removed 24 fillets, built from the simplified part, no gaps (check 22.8 s). Its marks step asked for the
face map's token before the check had kept the map (`map: false`) and was refused 422 as a mark with no token is -
the step now waits for the map before marking.

| # | defect | fix |
|---|---|---|
| 1 | small, the forty-ninth review's: GET /check read the marks' map token from the served payload, which a time-boxed view (a failed or retry check) serves without facts - the confirmed marks were then hidden as lost while their map was fine | read from the stored record |

Kept, with reasons:
- The staging reserve (one rung, not three): the engine-ladder staging, recorded in the forty-fifth review.
- A refused confirmation may already have started the shell check: whether the part settles as a shell decides
  whether its marks are checked at all (a shell drops the tick and its marks, and a contradiction in them is then not
  the customer's problem), and that is known only from the shell check; its start is once per session, so a
  confirmation pressed again starts nothing more.
- A timed-out simplification's thread runs on: the twenty-ninth review.
- The branch's size (the split, above).

## 2026-12-06 - a fifty-first review: three small ones fixed, five kept

Rescreen rs36: 47 parts, outcomes identical to rs24 (nist_ctc_05 included).

Live (the forty-ninth review, 6d62fe446, deploy 47298505494): the marks step, now waiting for the face map, as
before - a mark on another map refused 409, marks on the map confirm (200) and come back with its token, a face not on
the model refused 409; unticked run 145edebf nothing removed, ticked run 5319d115 removed 24 fillets, built from the
simplified part, no gaps.

| # | defect | fix |
|---|---|---|
| 1 | small: a driver that failed beside the original's solve still waited for that solve (leaving the block waits for both), holding the abstain - and the run's meshing - for the rest of the check's clock beside a solve nobody reads | the pool tracks its whole-part children (told through a per-thread hook, so `run_job_in_child` keeps its `(spec, budget_s)` contract - a first cut that added a parameter broke the bench's wrapper, rs35); a failed driver kills the original's solve before abstaining |
| 2 | small: the declaration promised the simplified STEP "is delivered with the mesh"; after a handback repaired the simplified part it is handed back as the repaired STEP | said so: "(as the repaired STEP when it needed a repair to mesh)" |
| 3 | small: GET faces/by-id took any string up to 80 characters as a face id, where every pick and mark is pattern-checked | the same pattern (`FACE_ID_PATTERN`, shared with FaceRef), 422 otherwise |

Kept, with reasons:
- The deploy guard (cad_simplify with app needs fleet): the owner's answer in the sixteenth review.
- A fleet redeployed without cad_simplify switches the workers off while the API still offers the box: the deploy is
  declarative, and the run says so in plain words ("Simplification is not available here yet") - never silent;
  shared dev and production never turn it on.
- A timed-out simplification's thread runs on: the twenty-ninth review.
- The branch's size (the split, above).

## 2026-12-06 - a fifty-second review: one defect (the fiftieth's) fixed, three kept

Live (4bf697bdc, deploy 47305975603) showed it: marks confirmed (200) came back empty (`held: []`) on the map they
were made on. The marks step's own check (`map_back`) passed on the empty list; it now needs marks shown.

| # | defect | fix |
|---|---|---|
| 1 | the fiftieth review's fix read the marks' map token from `stored["facts"]` - but the payload served is that same dict whenever the check is not time-boxed, and its facts are popped before the offer is made: every reload hid confirmed marks as lost, and a confirmation pressed again sent none. Its test read the source, not the behaviour | the stored facts are kept when the record is read; a test through GET /check (marks back on their map, lost on another) fails on the fiftieth's code |

Kept, with reasons:
- A tick confirmed with "Repair CAD only" or "Mesh my file as uploaded" is dropped and said so; a chat that later
  changes the repair goal does not bring it back: the form showed those choices as excluding the box (it is disabled
  there), and the declaration says why simplification was not used - ticking it again is the customer's to do.
- A resumed run hands back the upload as its repaired CAD: the owner's item, shared with repair.
- The branch's size (the split, above).

## 2026-12-06 - a fifty-third review: one defect fixed, three kept

Live (3077f173a, deploy 47310965698): marks confirmed come back on the map they were made on (`held: [Face_1]`,
`loaded: [Face_2]`, `map_back: true`); a stale or gone map is refused (409). Pair: unticked asked false, removed 0;
ticked simplified, 24 fillets, 0.003%, delivered, no gaps.

| # | defect | fix |
|---|---|---|
| 1 | the new-corner guard (`corner_making`) counted inside-corner edge points near each removed feature before and after. The count followed how the kernel splits edges, not the geometry: an old corner edge cut in two refused a harmless removal, and two pieces joined again hid a new corner made beside them | corners are found by WHERE they are: an inside-corner edge after the removal, sampled every half radius, with a point in the feature's padded box farther than 2.5 of its radii from every inside-corner point before. Measured: squaring an outside round carries the corner beside it up to 1.80 r across (nist_ctc_05 blend53, blend55 - kept, as before); Nema-17's new corners lie 3.61-4.24 r from any old one (still refused). A test covers split, joined, joined-with-a-new-corner and carried-across |

Rescreen rs38 (47 parts): identical to rs24 but for nist_ctc_05, whose blend53, blend55 and hole13 ran out of time
unjudged beside the test suite (its known load variance); alone it kept 14, blend53 and blend55 among them.

Kept, with reasons:
- When the meshing engine falls back, its staging is the repair path's own (pre-existing, and mirrors repair).
- The simplified STEP is uploaded best-effort: a failed upload shows as a gap in the run's manifest, as repaired
  CAD's does.
- The branch's size (the split, above).

## 2026-12-06 - a fifty-fourth review: two defects fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | a face picked in the notes, found on a face map with no size (`diag_on` 0), was dropped without `noted_lost`: the run simplified with that face unprotected and nothing said | a noted face with no size to place it by sets `noted_lost`, as one not found does, and the simplification refuses |
| 2 | supports and loads marked but stored without the part's size (a confirmation from before `diag_m` was kept), or without their face, protected nothing: `resolve_picks` found no face, the standard load was used, `pick_boxes` drew no box, and features on the marked faces could be removed - against the promise that a marked face is kept found or not | `pick_boxes` counts the picks it can draw no box for; any one refuses the attempt before a removal (refusal `marks_unplaced`, worded on the card). Tests cover no size, no face, a centroid that is not a place, and a noted face with no size |

Rescreen rs39 (47 parts): outcomes identical to rs24.

Kept, with reasons:
- The screen margin default: the owner's call.
- The branch's size (the split, above).

## 2026-12-06 - a fifty-fifth review: three defects and one wrong comment fixed

Its reviewer read the branch against `origin/main` (the local `main` is stale).

| # | defect | fix |
|---|---|---|
| 1 | the new-corner guard passed any inside corner within 2.5 radii of an old one: a long new corner running beside an old corner was taken for the old one | a second rule: more than 4.5 radii of inside corner off every old one is new, however near. Measured on the parts: the straight pieces squaring a round puts where its curved end edge was total 2.99-3.46 r (nist_ctc_05 blend53, blend55: still kept) and lie up to 1.80 r out - they are not on the old edge's line (0.4-1.7 r off it), so a collinearity test cannot tell them apart; Nema-17's new corners total 4.93-6.00 r and lie 3.61-4.24 r out (still refused) |
| 2 | the guard sampled every inside-corner edge of the whole part, original and simplified, every round, with no clock: minutes on a large part with a tiny round | only the edges whose box meets a removed feature's padded box are sampled (the original's padded further by the 2.5 r reach): 0.02-0.17 s a check on the corpus parts |
| 3 | `noted_lost`'s sentence (and the fifty-fourth's `marks_unplaced`) ended "and the part was meshed as uploaded", which neither the promoted-repair rewrite nor the no-mesh rewrite reads: a refused run on a repaired part told the customer the upload was meshed | both end ", so the part was meshed as uploaded."; a test holds every refusal sentence to the endings the rewrites read |
| 4 | the sample cap's comment said a sparser long edge "can only refuse, never pass" - false for the simplified side, where a short new corner on a long joined edge could fall between samples | every point of an edge sampled more sparsely than the step counts as new, so the comment is now true; a test covers it |

Rescreen rs40 (47 parts): identical to rs24 but for nist_ctc_05, which kept 4 beside the test suite - its features'
solves ran out of the check's clock unjudged (`not_verified`, no other reason), its widest load swing yet (rs38: 10,
rs39: 13). Run alone on the same code it kept the same 14 as before the change, blend53 and blend55 among them.

## 2026-12-06 - a fifty-sixth review: nothing to fix, three kept

Read against `origin/main`. Kept, with reasons:
- A face picked in a note is skipped, not counted lost, when it resolves to a face an earlier (renumbered) pick
  already took: both picks' stored signatures then fit that one face within the area and centroid tolerances, so the
  box drawn from it covers both. Counting it lost would refuse a run whose one face was picked twice across a recheck.
- `cad_simplify` with `app` needs `fleet` (the deploy guard): the owner's item.
- A timed-out attempt's thread runs on beside the mesher: the twenty-ninth review's reason stands.

Live: 865191770 (deploy 47318115023) and 94c7b192f (deploy 47323461596) - marks back on their map (`held: [Face_1]`,
`loaded: [Face_2]`), stale and gone maps refused (409); unticked asked false, removed 0; ticked simplified, 24
fillets, delivered, no gaps.

## 2026-12-06 - a fifty-seventh review: nothing to fix, six kept

Read against `origin/main`. Kept, with reasons:
- Marking counts the stage as ready before it settles (`ready()`'s `|| marking`), a third time: marking exists only
  while the confirmation form is open, which is before the stage settles. A click on the stage lands on the skin it
  draws, in metres, so no frame is carried; a click before the skin is drawn hits nothing; and every mark carries its
  map's token and is checked again at confirmation (MARKS_GONE).
- A resumed run hands back the upload as its repaired CAD: the owner's item (pre-existing, shared with repair).
- The deploy guard: the owner's item.
- `faceById` reads every 404 as "no face map", the route's "Session not found" too: a restored mark on a session the
  user no longer owns stays dark - the page around it cannot work on that session either, and nothing is sent.
- The bounded-child test sleeps 3 s on a 1 s budget: at 0.5 s it raced a warm child's 0.52 s answer and failed on
  `main` too (eac616681); a kill landing between the BREP and the JSON cannot be timed deterministically from a test.
- The branch's size (the split, above).

## 2026-12-06 - a fifty-eighth review: three defects and one race fixed, one kept

| # | defect | fix |
|---|---|---|
| 1 | the corner guard sampled every feature at half the SMALLEST radius in the set: a tiny round removed beside a hole could get the hole refused (a long corner capped at that step counted as new), and the verdict moved with what else was in the round | each feature's padded box is sampled every half of ITS radius; the inside-corner edges are classified once per shape and sampled per feature |
| 2 | the length rule added up all the off-corner length in a feature's box, neighbours' reshaped ends too: two adjacent rounds each leaving ~3 r would refuse each other | the length rule is per CONNECTED PIECE: one piece of corner off every old one longer than 2.75 r is new. Measured: the reshaped ends of nist_ctc_05 blend53, blend55 are pieces of 1.48-1.98 r (kept); Nema-17's new corners have pieces of 3.43-3.50 r (refused, as by the distance rule). A long corner shared by two features is one piece, so it is never split between them |
| 3 | an edge the kernel could not sample raised out of `corner_making` and failed the whole attempt | every per-edge step is inside the guard: an unsampled edge gives its box's middle at an infinite spacing, new wherever it lies (refuses, never passes); an unsampled OLD edge locates nothing |
| 4 | `kill_whole` missed a whole-part solve between `Popen` and telling the pool: it ran out its budget while the attempt waited | the pool marks itself stopping; a child registering after that is killed as it registers, and none starts after (a test kills between the two) |

Kept, with reasons:
- `ChildPool.close` waits 5 s a child after the kill and moves on: a child in uninterruptible I/O cannot be reaped by
  anything until that I/O returns, and a whole-part child is reaped by its own thread's `communicate`.

Rescreen rs41 (47 parts): identical to rs24 but for nist_ctc_05, refused beside the test suite: its cluster solves ran
out of the check's clock and the whole-part package measured -0.114% against the 0.1% budget (alone, by clusters,
-0.056%). Run alone on the same code it kept the same 14 as before, blend53 and blend55 among them.

Suite on the change: one test failed once in the combined run beside rs41 (its name not printed); the same set rerun
in two halves passed whole - 1,215 and 9,864, 0 failed - so it is recorded as a flake under load, as 252f59784's was.

Live: 7ac375a60 (deploy 47328986898) - marks back on their map, stale and gone refused (409); unticked asked false,
removed 0. Its first ticked run (b2ba2195) sat about 40 min in the in-run repair check ("Checking your part for
repair...") before it went on to simplify (58.6 s: 24 fillets, 0.003%, delivered, no gaps); the worker logs could not be
read (gcloud's login had lapsed). Run again it took 4.5 min end to end (simplification 45.5 s, the same 24 fillets):
the wait was in the repair stage, before simplification, and did not come back.

Live, the customer's own load (7ac375a60, run 63c3e5de; new script `live_load.sh`): on the heat sink, the stage's own
marking path - "Mark where it's held" / "Mark where it's loaded", then a pick at a point on the face (only the canvas ray
skipped) - marked Face_4 (the lowest downward face) held and Face_34 (the highest upward face) loaded; the run solved
under them (`load_source: user`), removed the same 24 fillets, delivered from the simplified part, no gaps. Its card
said the change was "0.000%", which reads as a missing number: a change that rounds to nothing is now said as "less
than 0.001%".

## 2026-12-06 - a fifty-ninth review: one cleanup made, one kept

| # | defect | fix |
|---|---|---|
| 1 | four readers no run calls - `confirmed_simplify`, `confirmed_simplify_faces` (`geometry_confirmation`), `current_token`, `part_diag_m` (`face_pick`) - named in docstrings and `__all__`: a reader sent to the first two would read the confirmation twice, the race `confirmed_simplify_choice` closes | removed; the docstrings name the readers the run uses (`confirmed_simplify_choice`, `snapshot`, `token_of`, `diag_on`), and the tests read through them (the marks check now counts its one read of the record) |

Kept, with reasons:
- The attempt reads and scans the STEP the inspection just scanned: the graph's state is checkpointed between nodes
  and cannot carry a kernel shape, and the read and scan cost seconds (the heat sink's removal stage, read included,
  is 5.5-6.9 s) against the attempt's minutes.

## 2026-12-06 - a sixtieth review: one pre-existing window closed, three small ones fixed, one kept

| # | defect | fix |
|---|---|---|
| 1 | (pre-existing) the face map is one object per session, cached by `(session, token)`: a check that kept a new map but had not yet recorded its token let another API process load the NEW map under the OLD token - marks clicked there carried the old token with the new numbering, and a confirmation landing on a process holding the old map checked those ids against it | the stored map starts with its own token (`keep` seals it); `_load` reads it under no other token - a mismatch is no map at all (not cached), so a token only ever names its own faces. A map kept before the seal still loads. Account erasure still finds the one fixed-named object. Tests: the old token reads no map while the new one is unrecorded, the new token reads it once recorded (both fail on the old code) |
| 2 | a dispatch without `simplify` (approval's read failed) on a worker with the switch off set `simplify_requested` False: a ticked run's card said nothing, where a dispatch carrying the tick says "not available here" | the worker reads the confirmation whatever its switch: a tick it cannot honour declines as `off` and the card says so |
| 3 | the reviewer's brief said a change that rounds to nothing as "0.000%" | "less than 0.001%", as the card says it |
| 4 | the reviewer's brief counted a removed slot end as "a feature" | named "slot end", the card's word |

Kept, with reasons:
- The branch's size (the split, above).

## 2026-12-06 - a sixty-first review: one rollout hazard (the sixtieth's) and one form slip fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | the sixtieth's seal put the token IN FRONT of the archive: an API or worker on an image from before it hands those bytes to `np.load`, which fails - every face pick on a newly checked part errors until both are redeployed | the token is one more array inside the archive (`map_id`): a reader from before reads the arrays it knows and ignores it, and `_load` still reads a map under no token but its own. Tests: the plain reader reads a sealed map; a map from before the seal loads |
| 2 | "Repair CAD only", then "Mesh my file as uploaded" ticked and unticked, gave the Simplify box back: its listener ran before `repair_choice.js` (on the document) gave the radios back, so "Repair CAD only" read as not chosen | read again once the change has been handled (`setTimeout(follow, 0)`): the repair-only choice still holds the box. A browser test, failing on the old code. Console copy identical |

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item (pre-existing, shared with repair).
- The branch's size (the split, above).

## 2026-12-06 - a sixty-second review: one silent drop fixed, one poll made cheap, four kept

| # | defect | fix |
|---|---|---|
| 1 | a ticked choice was silently dropped when the store failed twice: approval's read failing carries no choice, and the run-start read was the lenient one, so a store error there read as "not asked" - the run meshed the upload as is and the card said nothing about the tick | the run-start read is strict and tried again (0.5, 1, 2 s, `_read_simplify_choice`); still unread, the attempt is not made and the faces say `choice_unread` - the card says "Whether you asked to simplify this part could not be read when the run started, so the part was meshed as uploaded." (`OUTCOME_WORDS`, the card's `shown`, the stream's gate). Tests: a store that fails twice then reads; one that never reads; the card for it (browser) |
| 2 | (nit) GET /check is polled every few seconds and `token_of` answered it by loading the map: the map cache holds 4, so with more stages open each poll fetched and unpacked a map again | the `(session, token)` pairs whose map has loaded are kept (512) and answered without the map; a token not seen still loads. Test: a second poll does not read the map, a cleared set does |

Kept, with reasons:
- A multi-part `Part_k_Face_j` pick is placed by searching the faces of every part for its signature: correct, and
  the parts are a handful.
- `bounded_child`'s test waits on wall time: its bounds are seconds wide and it has not flaked.
- A resumed run hands back the upload as its repaired CAD: the owner's item (pre-existing, shared with repair).
- The branch's size (the split, above).

## 2026-12-06 - a sixty-third review: one exposure (the sixty-second's) and two small ones fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | the sixty-second's `choice_unread` reached deployments with simplification OFF: approval carries no choice there, so every FEA run reads it at start - a store error waited through the retries, then showed a card about an option the customer was never offered (production has the switch off) | a worker with the switch off reads once, and an error there reads as not asked (no card, no wait): a tick it reads still declines as `off`. Test: one read, nothing said; a tick read still carried (fails on the old code) |
| 2 | (nit) `token_of` remembered only maps that loaded: a recorded token whose map is gone or was replaced was fetched again on every poll | remembered for 30 s too (a recorded token's map does not come back: keep uploads before the token is recorded); a store error still raises and is not remembered. Test: two polls, one read; read again once the wait is over |
| 3 | (nit) the card's meter and rows said a change that rounds to nothing as "0.000%" where its sentence says "less than 0.001%" | `amount` in the card, as `_amount` on the server. A browser test. Console copy identical |

Kept, with reasons:
- A simplified run that delivered a mesh but did not succeed would show the "cannot download" gap: it cannot happen -
  mesh artifacts upload only when the status is `succeeded`, and after that it changes only by the delivery's
  downgrade (a required class not delivered) or a park (failed runs only), so `required_ready` is false on every
  run that did not succeed, and the gap needs it.
- The branch's size (the split, above).

Live, 6f786851c: marks (held Face_1, loaded Face_2, map back; stale and gone 409); unticked as uploaded; ticked
simplified 24 fillets, 0.003%, built from simplified, no gaps. The own-load run's marks reached the confirmation
(held Face_4, loaded Face_34, on its map) but its Proceed was refused by the API's rate limit - the test script
listed the 212 faces 25 requests at a time; it now lists 5 at a time and presses only a visible Proceed.

## 2026-12-06 - a sixty-fourth review: one stale answer (the sixty-second's) fixed, four kept

| # | defect | fix |
|---|---|---|
| 1 | the sixty-second's remembered tokens had no end: a process that once loaded map A kept answering GET /check with "A's map loads" after a re-check put map B under the object and its map cache moved on - the marks were shown again, and every confirmation on that process refused them (MARKS_NO_MAP), reload after reload | a read that finds another map under the object (the confirmation's) forgets the token as loaded and drops it from the map cache: the next poll says the marks are lost - at most one refused confirmation per process, as before the sixty-second. Test: remembered, the confirmation's read finds B, the poll says so (fails on the old code) |

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item (pre-existing, shared with repair).
- The attempt's thread outlives its clock and may still write `<stem>-simplified.step` into the workspace: kept
  before (the abandoned thread) - the kernel's removals cannot be interrupted, the file is never promoted, and the
  workspace goes with the job.
- Marks confirmed without a map token read as lost: only sessions of this unreleased branch carry such marks.
- The branch's size (the split, above).

## 2026-12-06 - a sixty-fifth review: nothing to fix, two kept

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item (pre-existing, shared with repair).
- The deploy guard asks for `fleet` with `cad_simplify` but not `data`, and `simplified_cad` is a new enum label
  (migration 0026): the owner's item (the guard). An environment first deployed with `data` has it; a worker
  that cannot write the row says so in its log and the manifest names the gap - never a failed run.

Found while driving the console live, outside simplification (pre-existing, not changed here): a plan-bar Proceed
whose send is refused (the API's rate limit) stays disabled - `rc-go` is disabled on the press and enabled again
only when the bar is drawn anew, and the error path does not draw it - so "Try again" can only be done by typing
"go"; and a plan left two hours answers "go" with "the engine selection behind that summary is no longer
confirmed" and the plan again, with no Proceed.

## 2026-12-06 - a sixty-sixth review: one stale answer across processes fixed, one misplaced guard moved, three kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the sixty-fourth forgets a replaced token only where a read finds the newer map: a process that answers the polls but never serves a confirmation kept offering marks the others refuse | a remembered token lives 60 s; then the store is read afresh (the map cache, which would answer for the same old map, dropped with it). Test: within its while from memory, after it the newer map is found (fails on the old code) |
| 2 | (nit) the `cad_simplify` guard sat between the empty-selection comment and the check it explains | moved above the comment |

Kept, with reasons:
- With simplification switched off on the API but on in the fleet (an `app` deploy without `cad_simplify` - a
  personal environment only: shared dev and production never turn it on), a run of a session ticked while the box
  was offered is simplified: the worker's switch is what stops simplification, the API's is the offer, and a tick
  the customer made is theirs. Carrying "the API is off" in the dispatch would put the key in every production
  payload, which a worker on an older image refuses.
- A resumed run hands back the upload as its repaired CAD: the owner's item (pre-existing, shared with repair).
- The branch's size (the split, above).

Live, 060fde391 (passes 62-64): marks confirm on the map in force and come back (held Face_1, loaded Face_2), stale
and gone refuse 409; unticked meshed as uploaded; ticked simplified 24 fillets, 0.003%, built from simplified, no
gaps; own load (held Face_4, loaded Face_34, marked through the stage) simplified 24 fillets "Under the supports and
loads you marked, a local simulation estimates the stiffness changes by less than 0.001% (limit 0.10%)" - the
wording of the fifty-ninth, live.

## 2026-12-06 - a sixty-seventh review: one gap tied to the handback's own condition, one kept

| # | defect | fix |
|---|---|---|
| 1 | the "simplified geometry the customer cannot download" gap was guarded by "a mesh was delivered" where the handback is guarded by "the run succeeded": the same on every path today (mesh artifacts upload only on a succeeded run - the sixty-third's reasoning) but two conditions that must agree | the gap also asks for a succeeded run: the very condition the worker hands the STEP back on. Test: a run recorded failed beside a mesh gets no gap |

Kept, with reasons:
- The deploy guard (`cad_simplify` with `app` needs `fleet`): the owner's item.

## 2026-12-06 - a sixty-eighth review: nothing to fix, two kept

Kept, with reasons:
- Between a re-check keeping its new map and recording its token, a confirmation with marks is refused as "no map"
  (409, reload and mark again) where it might be asked to retry: a retry would not pass - the marks were made on the
  old map, and once the new token is recorded they are refused as made on another map (409, MARKS_GONE). Marking
  again is the right instruction either way; face picks in that window answer "no map" for the same seconds.
- The branch's size (the split, above).

## 2026-12-06 - a sixty-ninth review: one edge of the sixty-sixth and one misstated decision fixed

| # | defect | fix |
|---|---|---|
| 1 | (nit) a token pushed out of the 512 remembered while its map was still among the 4 cached was answered from the map cache for as long as it held it - the sixty-sixth's fresh read never came | any token not remembered now is read from the store afresh, its cached map dropped. Test: pushed out with its map cached, the newer map is found (fails on the old code) |
| 2 | (nit) `verify.py` called the 0.5 screen margin "approved for slice 2": slice 2 approved 0.8, and 0.5 is what ships | the docstring says so, and that which stands is the owner's (`CAD_SIMPLIFY_SCREEN_MARGIN`). Docstring only: no rescreen |

Live, bdd5e503b (passes 66-67): marks confirm and come back, stale and gone 409; unticked as uploaded; ticked 24
fillets, 0.003%, built from simplified, no gaps; own load (Face_4 held, Face_34 loaded) 24 fillets, "less than
0.001%" under the marked supports and loads.

## 2026-12-06 - a seventieth review: one false card on a dispute (the sixty-second's) fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | a dispute run reads the choice at start too: a store error there waited through the retries and set `choice_unread`, which the card says before its dispute branches - "meshed as uploaded" of a mesh the dispute redelivers or rebuilds; and a ticked dispute read the face map for noted faces no attempt would use | a dispute reads once, an error reading as not asked (no wait, no card), and the card never says `choice_unread` on a dispute; the noted faces are placed only where an attempt can follow. Tests: one read, nothing said; the card on a dispute's state |

Kept, with reasons:
- The staging proof's ladder gives each rung at least 60 s (`repair_promote.stages_for`, the repair's own floor -
  CRS rule 1, generous per-call bounds), so with only the ~95 s reserve left the last rung may not run: it needs a
  check that ended just short of its clock AND a part whose first staging rung hangs, and the outcome is safe - the
  attempt declines `not_proved` and says so, the part meshed as uploaded. The shared floor is not changed for
  simplification.
- The deploy guard: the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - a seventy-first review: one stuck session (the sixtieth's seal) fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | the sixtieth's seal made a token load only its own map, and the object is one per session: a re-check that stored its map and then failed before recording its token (or two overlapping checks whose older record landed last) left the record naming a map no longer stored - every face pick, mark confirmation and noted face of the session failed until it was checked again | the map in force is moved to `faces.prev.npz` before a new one is stored, and a token not on the map in force loads from there when it is that one's: a recorded token finds its map across one failed or overtaken re-check. A fixed name, so the erasure deletes it by name (`_CHECK_RECORDS`). Best effort: a copy that fails still keeps the new map. Tests: a re-check that never recorded leaves the map before in force (fails on the old code); two since, the old token loads nothing; the erasure names it |

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item (pre-existing, shared with repair).
- The branch's size (the split, above).

## 2026-12-06 - a seventy-second review: one hole in the seventy-first and one ladder that did not fit fixed, one kept

| # | defect | fix |
|---|---|---|
| 1 | the seventy-first moved whatever map was stored to `faces.prev.npz`: a second failed re-check moved the first one's orphan there, pushing out the map the record still names - the stuck session again, two failures deep | the map is moved only when it is the recorded one (its seal is the record's token, or it has none); an orphan is overwritten and the map before stays. Tests: two re-checks that never recorded still leave the recorded map; a recorded re-check then an orphan leaves the old token nothing |
| 2 | (raised by the seventieth, kept then) the staging proof gets what is left of the clock (~95 s at worst) and `stages_for` gave each of its three rungs at least the repair's 60 s: the third rung was never reached | `stages_for` takes the floor (`min_attempt_s`, the repair's 60 s by default - CRS unchanged), and the simplification's proof passes `STAGE_RUNG_MIN_S` = 10 s, so its ladder fits what it is given. Tests: the proof passes its floor; 95 s divides to three rungs inside 95 s; the repair still gets 60 s |

Kept, with reasons:
- Marks confirmed before a re-check stay in the stored confirmation while the stage says they are lost: a re-check
  after a confirmation comes only through a restage, which deletes the confirmation (`geometry_hold.reopen_stage`),
  so the run reads the new one - made on the form that no longer shows them.

Live, 5c7ad12ad (pass 70): marks confirm and come back, stale and gone 409; unticked as uploaded; ticked 24 fillets,
0.003%, no gaps; own load (Face_4 held, Face_34 loaded) simplified "less than 0.001%" under the marked supports and
loads - with 22 fillets, where the same marks removed 24 on 6f786851c and bdd5e503b (blend3 and blend29 kept this
time; check 116 s against 104-107 s, the same 84,720-tet driver). No change on this path between them: a run-to-run
difference in whether those two pass, in the safe direction. Their per-feature reasons are in the worker's log, not
read (gcloud's login has expired). The test script's first own-load attempt here was refused by the API's rate limit
(240 a minute per user): it listed all 212 faces by id on every run. It now takes the heat sink's two faces from a
file (`load_points.json`), and lists only when that is absent.

## 2026-12-06 - a seventy-third review: one wasted cut removed, three kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the package check cut the clusters (uninterruptible kernel cuts) before testing whether the package could be written, and threw them away when it could not | cut only once the package is written. No output changes (the cut was never used on that path), so no rescreen; no test - the branch is inside the verifier's closures, behind a whole check |

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item (pre-existing, shared with repair).
- The manifest says both "built from repaired geometry" and "built from simplified geometry" when a repaired part
  was then simplified: both are true of the bytes meshed (the repair's part, simplified), and the lineage records
  carry each step.
- The branch's size (the split, above).

## 2026-12-06 - a seventy-fourth review: one clock recorded as a refusal fixed, four kept

| # | defect | fix |
|---|---|---|
| 1 | (nit; more likely since the seventy-second's 10 s rungs) a staging ladder whose last rung ran past its share of the clock came back "did not stage" and was recorded as the simplified part refused (`not_promoted`, status refused) - our clock decided, not the part | the ladder's "ran past" raises `ProofOutOfTime` (a `PromotionRefused`), recorded as `not_proved`, inconclusive, as the wait running out is. Test: a ladder out of time is not proved, never refused |

Kept, with reasons:
- The deploy guard: the owner's item (a `fleet`-only deploy without the tick turns the workers' switch off while
  the API offers the box; the card then says simplification is not available - honest, if unwanted).
- A store error at approval leaves the choice to be read at run start, where a re-confirmation in between would
  change it: once a session is dispatched its confirmation is refused (`confirm_check`: 409 "already dispatched"), so
  what the run start reads is what was confirmed when it was approved.
- The attempt's thread outlives its clock (the abandoned thread, kept before): the kernel's removals cannot be
  interrupted; a child process for the removal stage is a change of its own, for after this branch.
- The branch's size (the split, above).

Live, cb3d1f10e (passes 71-72): marks confirm and come back, stale and gone 409; unticked as uploaded; ticked 24
fillets, 0.003%, no gaps. Own load (Face_4 held, Face_34 loaded): the check ran out of its 120 s
(CAD_SIMPLIFY_CHECK_S) - 24 tried, 16 checked, 8 out of time, stopped before the package - and the part was meshed
as uploaded, said so. Under the marked loads the heat sink's check takes 104-118 s on every run so far (the
standard load: 27-37 s), so it sits on its clock: 24 removed twice, 22 once, none now. Open: why a marked load costs
three to four times the standard one, investigated next.

## 2026-12-06 - a seventy-fifth review: one card of a resumed run that failed fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) a simplified run resumed on another worker (which meshes the upload) and then failed was told "Removed ... before meshing, but the run ended without a signed-off mesh": the resume check ran on the delivered path only | the resumed check runs whether or not the run delivered: "The features were removed, but the run then restarted on another machine, which worked on your part as uploaded, and it ended without a signed-off mesh." Test beside the delivered one |

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item (pre-existing, shared with repair).
- The branch's size (the split, above).

## 2026-12-06 - the check under marked loads gets 240 s (CAD_SIMPLIFY_CHECK_MARKED_S)

Why the heat sink's own-load check sat on its 120 s clock, reproduced locally (the rescreen image, the live marks:
held Face_4, loaded Face_34; 4 CPUs): the whole-part bound came back +0.0197% for a package that only adds material -
read the impossible way by more than PACKAGE_SIGN_TOL, so the two whole-part meshes disagree and it is noise (the
standard load's bound: +0.0033%, inside the tolerance, accepted in one go). A 2.28 x 0.5 mm loaded face concentrates
the energy where the two meshes differ most. The check then does what it should - every feature solved on its own
(24 pairs, 20 s here), the package in two clusters (14 s) - 49.5 s against the standard load's 14.2 s; the worker
runs about 2.3x slower, so 104-118 s against 120.

So the check under the customer's marks gets its own clock, 240 s (inside the attempt's 600 s); the standard load
keeps 120 s. Only marked runs are affected, so no rescreen (the corpus runs the standard load). Test: a marked check
is given the marked clock, a standard one the standard clock. Declared in the settings catalogue (settings/inventory), the reference
roster regenerated; `tests/unit/settings` now runs with every pass's suite (it holds the roster's own tests).

Open, for after this branch: skipping the per-feature screen when the package is one-signed - every subset of a
one-signed package changes the part less than the whole package does (the bound's own argument), so a cluster reading
of the package inside the per-feature margin would cover every feature. That saves about 20 s here, but the clusters
are built from the screen's regions and lone features read their own pieces, so it is a restructuring of
verify_package and needs its own bench.

## 2026-12-06 - a seventy-sixth review: one blip that cancelled a simplification fixed

| # | defect | fix |
|---|---|---|
| 1 | a brief error reading the face map at run start (any exception from face_pick.noted_faces) set `noted_lost` at once: the simplification was cancelled, and the card said a picked face "could not be found on the part" when the store simply had not answered | `_with_noted_faces` reads again on SIMPLIFY_CHOICE_RETRY_S (0.5/1/2 s, as the stored choice is). Still unread: `noted_unread` with `noted_lost`, refusal `noted_unread`, and the card says "The faces you picked in your notes could not be read when the run started, ..." - never "not found". Tests: a store failing once still places the picks; a store that stays down is read four times, refused as unread; simplify_step_file refuses `noted_unread` under its own refusal |

Live, 133fb1a4d (the marked clock): own load (held Face_4, loaded Face_34) simplified - 24 fillets, "less than
0.001%", the check 141.2 s, past the old 120 s clock and inside the new 240 s. A first own-load attempt made no run:
the script's picks came back empty (the harness, not the product). Marks: stale 409, ok 200, the marks back with their
map, gone 409. Ticked under the standard load: 24 fillets, 0.003%, the check 35.3 s.

## 2026-12-06 - a seventy-seventh review: one switch the workers did not obey fixed, one wrong light fixed, one kept

| # | defect | fix |
|---|---|---|
| 1 | the API's simplification switch did not reach the run: with it off, approval carries no choice, and the worker then read the stored tick itself - a fleet still on after the API was turned off (app and fleet are deployed apart) would defeature a part the deployment no longer offers to simplify | a dispatch without `simplify` is not asked: the worker never reads the stored tick behind the API's switch. Approval now carries a store it could not read as `{"requested": false, "faces": {}, "unread": true}` (checked by the dispatch contract), and only that is read at run start (with its retries; a worker switched off still declines a read tick as `off`). Production, off everywhere, no longer reads the confirmation at the start of every FEA run. Tests: unread carried and kept by the request; a malformed `unread` refused; none carried seeds not-asked |
| 2 | (nit) a restored mark was lit on whatever face the server's face map names by its id now: after a check run again renumbered the faces, the light could sit on another face while the confirmation would refuse the mark | the by-id answer's `map` must be the mark's own map, or the face is not lit (the chip stays, and the confirmation refuses it in its own words). UI test: a mark from another map is asked for and never lit |

Kept, with reasons:
- The branch's size (the split, above).

Live, 42071587a (a missing choice is not asked): own load simplified - 24 fillets, "less than 0.001%", the check
151.5 s; marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no simplification section;
ticked under the standard load: 24 fillets, 0.003%, the check 36.4 s. Every ticked and unticked dispatch now carries
the choice, so the not-asked path is the API-off one alone.

## 2026-12-06 - a seventy-eighth review: one shared output name fixed, one lost restore fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | a timed-out simplification's thread is abandoned, not stopped, and it kept writing `<stem>-simplified.step`: a later attempt in the same workspace (a redelivery, a retry) writes, hashes and promotes that same name, so the old thread finishing could change the bytes under the promoted identity | each attempt writes a name of its own (`<stem>-simplified.<12 hex>.step`) and moves it to `<stem>-simplified.step` only once it is awaited back - an abandoned thread never reaches the shared name; a refused or failed attempt deletes its own (a timed-out one cannot: its thread may still be writing). Tests: written under its own name and moved whole; two attempts never share one; a refusal leaves none behind |
| 2 | (nit) bindStage spent the restored marks whichever part's stage it bound: another part's stage bound first dropped them, and the form's marks were never lit (or were cleared when their own stage bound) | only this session's restored marks are spent; another part's stay waiting for their own scene. UI test: marks restored before any stage, another part's stage bound first, then their own - kept and asked for by id (fails on the old line) |

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item (pre-existing, shared with repair).
- That a store failure reading the notes' faces refuses even when no note picked a face: it cannot - noted_faces
  returns before any read when none was picked, so no retry and no refusal. A resumed run keeps its checkpoint's
  faces, the decision made when the run first started, by design.
- That picking while marking does not wait for the stage to settle: dismissed before (marking exists only before the
  stage settles).
- The branch's size (the split, above).

## 2026-12-06 - a seventy-ninth review: one mark dropped on parts of several solids fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | resolve_picks tried a mark's own face first only for `Face_N` ids: a part of several solids names its faces `Part_k_Face_j` (cad/fea_assembly), so its marks always went to the whole-part search, which drops a mark two faces fit (the two sides of a thin plate) - the customer's load replaced by the standard one | a `Part_k_Face_j` id is its face by the face map's own naming (global_face_names, in the MapShapes order both sides number by), tried first as `Face_N` is. Test: two thin plates in one compound, a mark on each big face of the second, both fitting one signature - each resolves to its own face (fails on the old code). Only marked runs reach it, so no rescreen (the corpus runs the standard load) |

Kept, with reasons:
- Picking while marking does not wait for the stage to settle: dismissed before (marking exists only before the
  stage settles; a pick is a hit on the skin drawn, resolved against the bound session's face map).
- A timed-out attempt's scratch file stays in the job's workspace, and a promotion refused leaves
  `<stem>-simplified.step`: the worker's own disk sweep removes a finished job's workspace
  (application/maintenance/worker_disk.py), and an abandoned thread may still be writing the file.
- A repair choice changed in chat after the tick is not read at approval: the run's graph routes past
  simplification on that goal and the card says it was not used; the cost is the run-start reads (a few seconds
  only on a failing store).

Live, 39af79611 (passes 78-79: each attempt's own file, Part_k_Face_j marks): own load simplified - 24 fillets, "less
than 0.001%", the check 139.2 s; marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no
section; ticked under the standard load: 24 fillets, 0.003%, the check 37 s. Both simplified runs succeeded on the
attempt's own file moved into place (the new path of pass 78).

## 2026-12-06 - an eightieth review: three small ones fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) a timed-out attempt's scratch file stayed in the job's workspace: the thread is abandoned, not stopped, and writes it after the attempt gave up | the thread runs `_simplify_into`, which deletes its own file when it ends if the attempt has stopped waiting (`abandoned`); the timeout deletes one already written (an unlink while the thread writes only orphans what it writes). Test: a thread that writes after the timeout leaves nothing once it ends |
| 2 | (nit) with less of the attempt's clock left than the ladder's floors add up to (3 x STAGE_RUNG_MIN_S), the staging proof outlived its wait, and the abandoned proof went on staging beside the builder's own meshing | each rung gets min(STAGE_RUNG_MIN_S, 0.9 x left / rungs): the ladder ends inside the wait (and a rung out of time is `not_proved`, as before). Test: 5 s left, the rungs add up to no more |
| 3 | (nit) a session whose map was kept before the seal lost the map-before fallback: `_keep_previous` moved the plain map aside, but `_load` reads the map before only under its own seal | the map before is sealed with the token its record names when it has none. Test: a plain map, a re-check that stores and never records - the plain map still loads under its token (fails on the old code) |

Kept, with reasons:
- A fallback engine meshes the simplified part without a staging proof of its own: pre-existing and shared with the
  repair lineage (`engine_staged_for`); the builder stages for real, and a failure there is the run's own fallback.
- 409 MARKS_NO_MAP, not 503, when the recorded map does not load (a re-check stored its map, its token not yet
  recorded): a 503 "confirm again" would loop for good when that re-check failed - the record then names a map that
  never loads - while the reload the 409 asks for offers marking only where a map loads.
- The branch's size (the split, above).

## 2026-12-06 - an eighty-first review: one dead floor removed, one stale comment fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the eightieth left STAGE_RUNG_MIN_S with no effect: min(floor, share) handed to stages_for's max(floor, share) is always the share, while the comment promised each rung 10 s | the constant is gone and the proof passes no floor (`min_attempt_s=0.0`): each rung its share of what is left, said so. Tests: the floor passed is 0; with 5 s left the ladder stages_for builds fits the 5 s |
| 2 | (nit) STAGING_RESERVE_S's comment said the proof gives each rung at least 60 s | it says what the proof does now: what is left, divided among the rungs, no floor |

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item.
- A ticked run reads the faces picked in notes at start even when a chat choice later routes past simplification:
  the confirmation already drops the tick for "off" and "standalone" (geometry.py), so only a chat override after
  it remains; a shell is decided inside the graph, not at run start. The cost is a few seconds on a failing store.
- The branch's size (the split, above).

Live, 9afbd8026 (passes 80-81: abandoned threads clean up, the proof's rungs their share): own load simplified - 24
fillets, "less than 0.001%", the check 135.5 s, the staging proof 3.4 s; marks: stale 409, ok 200, back with their
map; unticked: succeeded, no section; ticked under the standard load: 24 fillets, 0.003%, the check 33.6 s.

## 2026-12-06 - an eighty-second review: no correctness finding; one stale reference fixed, three kept

The review traced the run state and promotion, handbacks, resumes and delivery, the face-map seal and snapshot, the
timeouts and abandoned threads, and the migrations, and found no correctness bug it could back with a failure.

| # | defect | fix |
|---|---|---|
| 1 | (nit) TIME-6 cited the simplification clocks as "rulebook 73" and "rulebook 74", numbers from when the branch began (the book is at 140) | the version references dropped; the modules named stay |

Kept, with reasons:
- The screen margin ships at 0.5 where slice 2 approved 0.8: the owner's item (verify.py's docstring says so).
- The repair staging proof's 60 s rung floor as a default argument of stages_for: the value main had inline
  (`max(60.0, ...)`), unchanged - CRS rule 1 governs changing a limit, and none changed; simplification passes its own.
- The branch's size (the split, above).

## 2026-12-06 - an eighty-third review: no correctness finding; one leftover file removed, two kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) a declined promotion (not staged, the proof out of time, the wait run out, a file that could not be adopted) left `<stem>-simplified.step` in the job's workspace, though nothing reads it unless it is promoted | every decline after the move deletes it; an abandoned proof that then finds it gone only fails, and its answer is not waited for. Tests: not promoted and not proved each leave no simplified file |

Kept, with reasons:
- The repair's 60 s rung floor as stages_for's default: answered in the eighty-second (the value main had inline,
  unchanged; no limit changed).
- The branch's size (the split, above).

## 2026-12-06 - an eighty-fourth review: one shared name fixed for good, two kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the seventy-eighth still moved each attempt's file onto one name per workspace (`<stem>-simplified.step`): a second attempt in the same workspace replaced the bytes an earlier promoted identity had hashed | nothing is moved: each attempt writes, hashes and promotes its own `<stem>-simplified.<12 hex>.step`, carrying `<stem>-simplified.step` as the customer's name (delivery keys the file by digest). Tests: two attempts, the first's file still its hashed bytes, both named `part-simplified.step`; the timeout test caught a wrong name in the thread's own cleanup on the way |

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item.
- The marks are checked after confirm_check has started the shell check: that start is once per session (only when
  none was started) and is reused by the next press, the other refusals after it (UNIT_FIRST, the stage's question)
  already follow it, and a shell settled there drops the marks - checked first, they would refuse marks never used.

Live, 938b7e640 (passes 82-84: each attempt promotes its own file): own load simplified - 24 fillets, "less than
0.001%", the check 116.6 s, the staging proof 2.3 s; the delivery manifest built from the simplified part with no
gaps (7 deliverables) - the per-attempt file promoted and handed back; marks: stale 409, ok 200, back with their map,
gone 409; unticked: succeeded, no section; ticked under the standard load: 24 fillets, 0.003%, the check 29 s.

## 2026-12-06 - an eighty-fifth review: no correctness finding; two wordings fixed, two kept

The review traced the run-start choice, the graph edges and the dispatch check, delivery and the manifest, the
face-map seal and the map before, the confirmation's marks, the AI carry's units and the migrations, and found no
correctness bug.

| # | defect | fix |
|---|---|---|
| 1 | (nit) the box's help ("each one is checked ... and removed only if stiffness changes by under 0.1%") and the declaration read the budget as each feature's, where it is the removed features' total (verify_package) | the help: "removed only if all of them together change stiffness by under 0.1%"; the declarations: "(together under 0.1% change in stiffness ...)". Tests: the help and both declarations say it |
| 2 | (nit) the card and the sentences said the limit to 2 decimals: a small CAD_SIMPLIFY_BUDGET (0.002%) read "0.00%" beside a 0.001% estimate | one rule on both sides - 2 decimals ("0.10%"), as many as 4 when the budget needs them (simplify_result._limit, simplify_result.js limit()). Tests: the sentence and the card say "0.002%", never "0.00%" |

Kept, with reasons:
- The deploy guard (cad_simplify with app needs fleet): the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - an eighty-sixth review: no correctness finding; one noisy redraw fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) once the run started, the face lookup by id answers 409, but the form drawn again still restores the confirmed marks and asks for each: faceById threw on the 409, and every redraw warned "a confirmed mark could not be lit" | faceById reads 409 as it reads 404 - no face to light: the chip stays, unlit, and nothing is said. UI test: by-id answering 409, the mark's chip kept, unlit, no warning (fails on the old code) |

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item.
- The branch's size (the split, above).

Live, e190323fc (passes 85-86: the budget as the total, the limit's decimals, a started run's lookup): own load
simplified - 24 fillets, "less than 0.001%", the check 139.5 s, the staging proof 2.4 s; the card on the run page
reads "Estimated stiffness change less than 0.001% of a 0.10% limit" (the limit still to 2 decimals); marks: stale
409, ok 200, back with their map; unticked: succeeded, no section; ticked: 24 fillets, 0.003%, the check 25.7 s.

## 2026-12-06 - an eighty-seventh review: nothing to fix, six kept

Kept, with reasons:
- (raised as important) The staging proof's rungs get only ~28 s each when ~95 s of the attempt's clock is left. That
  is left only when the work before the proof ran the attempt's 600 s down to STAGING_RESERVE_S, and it cannot by its
  own clocks: the removal stops at CAD_SIMPLIFY_REMOVE_S (60 s) and the check at CAD_SIMPLIFY_CHECK_S (120 s; 240 s
  marked), so the proof normally has 250-400 s (rungs of 75-120 s). Live, the proof took 2-3 s. A 60 s floor would
  bring back the ladder that outlives its wait (the seventy-second, the eightieth).
- (raised as important) A staging proof whose wait runs out goes on staging beside the builder: the ladder now ends
  inside 0.9 x what is left (the eighty-first), and each rung's gmsh child is stopped at its own `stage_timeout_s`
  (gmsh_runner._stage_guarded), so the overlap is at most one child being stopped.
- The upload is measured again before the AI carry, outside the AI clock: the carry's own decision (its docstring,
  the seventh review's one clock) - measuring is not the model, bounded by MEASURE_ORIGINAL_S, and usually served by
  the measure cache from the stage card.
- The STEP is read and recognised twice (inspection, then the attempt): the attempt needs the shape's own faces to
  remove, and an in-process cache would not survive a resume between the two nodes. Open, for speed: hand the
  attempt the inspection's candidates and a digest-keyed shape when both nodes run in one process.
- The screen margin 0.5 against the approved 0.8: the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - an eighty-eighth review: one stale contract comment fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the state contract (`simplify_requested`) still said a dispatch without `simplify` reads the stored confirmation at run start - the behaviour the seventy-seventh removed | it says a dispatch without one is not asked, and only one marked `unread` reads the confirmation at start; the dispatch test's header and comment said "read as before" too, corrected |

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item.
- The STEP read and recognised twice: open, for speed (the eighty-seventh).
- A fleet-only redeploy without `cad_simplify` turns the workers' switch off while the API offers the box: the
  deploy guard is the owner's item, and the run then says truthfully that simplification is not available here
  (`off`), never a silent mesh.

## 2026-12-06 - an eighty-ninth review: three small ones fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) a part whose own volume reads as nothing or less (an inside-out solid: OCC's signed mass) was refused as `shape` - "Removing the features did not leave a valid solid" - of a valid, closed simplified shape | T0 marks it `unmeasured` and one helper (_t0_kind) names every T0 refusal: `volume`, `unmeasured` or `shape`. The card: "The part's volume could not be measured, and without it the material removing the features moves cannot be checked, so the part was meshed as uploaded." Tests: a zero and a negative volume are `unmeasured`, and the words say so |
| 2 | (nit) the attempt's whole clock running out was said as "The simplification check ran out of time" - the clock covers reading, recognising and the removal too, and the check has its own words | "Simplification ran past its time limit, so the part was meshed as uploaded." |
| 3 | (nit) a piece reaching a closed ChildPool started a fresh solver child outside close()'s and kill_whole()'s reach | a closed pool starts nothing: a piece answers "the check was stopped", a whole-part solve as no longer wanted (a pooled child that could not be started still falls back to a fresh one). Test: a closed pool runs a piece and a driver, and no child is started |

No rescreen: nothing removed or kept changes (a refusal's name, a card's words, and a pool already closed).

Kept, with reasons:
- The deploy guard: the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - a ninetieth review: one lost face across units fixed, one lost tick fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | (raised as important) a face picked in a note was searched for under the other units from a hand-listed set of ratios that left out m/cm (100) and m/in (39.37): after such a change of unit the face counted as lost, and a ticked run was refused ("could not be placed") with the face exactly there | the ratios are every a/b over the units a part can be read in (contracts/geometry_units.SCALE_TO_METRES), so no pair is missed. Test: every pair of units finds the same face again (fails on the old set). The simplifier's own unit snap (_UNIT_SCALES: metres per unit) already lists every unit |
| 2 | (nit) a moment on "Mesh my file as uploaded" or "Repair CAD only" unticked the box and dropped every mark; chosen away from, the box came back empty | the tick and the marks are held back while the other choice stands and put back with it (each mark with its own map, lit again as a restored one). UI test: tick, mark, as uploaded, back - ticked, the face marked, and sent (fails on the old code) |

Kept, with reasons:
- The staging proof's rung floor passed inline: answered in the eighty-second and eighty-third (no CRS limit
  changed; the simplification passes its own share).
- The branch's size (the split, above).

The ninetieth's first suite had one failure, the known gmsh load flake (`test_the_same_plan_gives_the_same_mesh`, the
forty-fourth): it passed three times alone and its file (56) once; the suite run again was green (11,450) before the
commit.

Live, 14d5b1a98 (passes 87-89: the unmeasured refusal, the clock's words, a closed pool): own load simplified - 24
fillets, "less than 0.001%", the check 100 s, the staging proof 2.2 s, the mesh built from the simplified part (no
gaps); marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no section; ticked: 24 fillets,
0.003%, the check 27.1 s.

## 2026-12-06 - a ninety-first review: one word fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) a simplified run resumed from its checkpoint was told it "restarted on another machine": a pending resume fetches the upload again on whichever worker relaunches it, the same one included | the words make no claim about the machine: "The features were removed, but the run then restarted and meshed your part as uploaded, so this mesh still has them." (and its undelivered twin) |

No rescreen: a card's words only.

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item (main does the same).
- The screen margin 0.5 against the recorded 0.8: the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - a ninety-second review: one open file fixed, four kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the driver's field archive (and the interpolator's) was opened with `np.load` and never closed: an NpzFile holds its file until collected, once per check in a long-lived worker | both are read inside `with np.load(...)`: the arrays are read out (an npz member is read whole, never mapped) and the file closed at once |

No rescreen: the same arrays, read the same way.

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item.
- "Simplified geometry (.step)" on a .stp upload: .stp is STEP, and the label names the format, as "Repaired geometry
  (.step)" on main does for the same file kinds.
- The deploy guard (cad_simplify with app needs fleet): the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - a ninety-third review: one cause fixed, four kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) a staging proof whose earlier rung ran out of its share and whose last rung then crashed was refused as the part's fault ("could not be used"): the ladder's error carried only the last rung's reason, and simplify_promote tells our clock from the part by "ran past" | the ladder says an earlier rung's clock with the last reason ("the CAD kernel stopped (exit 1) (an earlier way it ran past 6 s)"), so the proof is `not_proved`. Test: `full` stopped by its clock, every later way crashes - the reason says both (fails on the old code). The repair's message gains the same words, and nothing reads them but people and this check |

No rescreen: what a refusal is called, not what is removed.

Kept, with reasons:
- (raised as important) a change request (VER-9) runs the simplification again from the upload, under its own clock,
  and its noted faces protect the features on them: every run of a change starts from the upload, the CAD repair
  included (simplification mirrors CRS), and the new run's own card says what it removed. Re-using the parent's
  simplified part is a product question for the owner, not a defect.
- The marks cleared when the chat card's FEA panel is bound: the card is the fallback drawn only when the 3D stage
  cannot open, so the two are not live together, and clearing is the deliberate side (a mark never sent with another
  part's confirmation).
- `meshed` (built_from_simplified_geometry) on a run that then failed: the same as main's built_from_repaired_geometry
  (the geometry the run worked from); the manifest's not-ready gap says what is missing, and no simplified STEP is
  handed back.
- The staging proof squeezed to its 1 s floor when the rebuild and write overran the clock: it ends `not_proved`
  (our clock, said as that) and the part is meshed as uploaded - the honest outcome; declining a second sooner
  changes nothing the customer sees.

Live, d515c3515 (passes 90-92: units across every pair, the held-back tick, no machine claim, closed archives): own
load simplified - 24 fillets, "less than 0.001%", the check 84.5 s, the staging proof 2.1 s, the mesh built from the
simplified part (no gaps); marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no section;
ticked: 24 fillets, 0.003%, the check 23.3 s.

## 2026-12-06 - a ninety-fourth review: nothing to fix, four kept

Kept, with reasons:
- (raised as important, against the ninety-third) a proof whose earlier rung ran out of its share and whose last
  rung failed for the part's own reason is now `not_proved`, not refused: a ladder any rung of which its clock cut
  short never finished asking whether the part stages (`full` given its real time might have staged it - it is not
  the same kernel path as `occ`), so "could not be proved in time" is true and "could not be used" would claim what
  was not shown. Either way the part is meshed as uploaded.
- A stored payload carrying `simplify` is refused by a fleet rolled back past this branch (disputes, changes and
  relaunches copy it): so is every payload key a branch adds - a rollback past a contract addition is the platform's
  general rule, and the deploy guard (the owner's item) covers fresh approvals.
- A confirmation refused for its marks after the shell check was started: `start_if_asked` starts it once per session
  (a second confirmation starts nothing) and `shell_elements.start` only reads; the marks are checked after the shell
  is settled on purpose - a part meshed as a shell drops the simplification, and its stale marks must not refuse it.
- The branch's size (the split, above).

Live, bc9e84b4a (pass 93: a ladder cut short by its clock says so): own load simplified - 24 fillets, "less than
0.001%", the check 85.9 s, the staging proof 2.2 s; marks: stale 409, ok 200, back with their map, gone 409;
unticked: succeeded, no section; ticked: 24 fillets, 0.003%, the check 25.9 s. (The ladder's new words are on the
refusal path only; every proof here staged on its first rung.)

## 2026-12-06 - a ninety-fifth review: two words brought in line, three kept

The ninety-third's "not proved" for a ladder an earlier rung of which its clock cut short was raised again, with one
true point: ProofOutOfTime's docstring and the attempt's comment still said "the last rung". Both now say any rung
(the last, or an earlier one a later crash did not settle). The classification stays, for the ninety-fourth's reasons.

Kept, with reasons:
- The classification itself (the ninety-fourth).
- The deploy guard (cad_simplify with app needs fleet): the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - a ninety-sixth review: one resume fixed, two small ones fixed, three kept

| # | defect | fix |
|---|---|---|
| 1 | (raised as important) simplified, a mesher handback repaired the simplified part, then the run resumed (the upload fetched again): `simplified_part_in_use` answered yes through `repair_followed_simplification`, which reads only the two lineages - the card said the features were removed and then repaired, the record set `repaired_after` (so the manifest built_from_simplified_geometry), the reviewer was told the features were missing by design, the AI-fea-10 carry ran and the repair card was flagged, all of a mesh of the upload | `handback_repair_in_use`: the handback's repair counts only while the run's geometry is still that repair (`repair_lineage.repaired`), as `simplified_cad_is_meshed` already compares against the simplified file. It answers for `simplified_part_in_use`, the record's `repaired_after`, the card's repaired-after line and the repair card's flag. Test: simplified, handback repaired, resumed - the card says resumed, the record neither meshed nor repaired after, no reviewer note, no flag (fails on the old code) |
| 2 | (nit) a package checked in full whose staging proof our clock cut short (`not_proved`, both the wait and ProofOutOfTime) left no `simplify_attempt` training row, though "a decline is still a training row" and the refused and not-promoted rows are kept | both write a `not_proved` row with every operation and measurement. The whole clock's timeout still writes none: its thread is still running and has measured nothing it has handed back. Tests: both declines log one `not_proved` row |
| 3 | (nit) a face map read but not placed through (arrays out of step) made `noted_faces` raise, which the run start reads again (3.5 s of waits) and then says as "the faces picked in the notes could not be read" | only the map's read may raise; a placement that fails counts every pick as not placed (the simplification refuses, as for a lost face), logged. Test: a placement that raises gives every pick lost, never raised (fails on the old code) |

No rescreen: what is removed is not changed (which part a run says it meshed, a training row, and a refusal's cause).

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item (main does the same).
- The staging proof's classification (the ninety-fourth).
- The branch's size (the split, above).

Live, cea708aee (pass 96: a handback repair counts only while meshed, not_proved rows, placement errors): own load
simplified - 24 fillets, "less than 0.001%", the check 106.8 s, the staging proof 2.2 s; marks: stale 409, ok 200,
back with their map, gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%, the check 28.4 s.

## 2026-12-06 - a ninety-seventh review: an offer narrowed, a hash moved off the loop, four kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the box was offered on every FEA part - a BREP, a Parasolid, a mesh - though the run simplifies only STEP: ticked, the declaration promised a simplified STEP and the card then said "Only STEP files can be simplified" | offered only where the upload can reach the simplifier as STEP (the check's `source_format`: STEP, or IGES, which the repair writes as STEP); a check that did not say is offered as before. An API client's tick on another file is dropped and said: "Simplification was not used: only STEP and IGES parts can be simplified." Tests: the offer by format; a BREP part's tick dropped with those words |
| 2 | (nit) the simplified STEP was hashed (`_derived_source`) on the worker's event loop, where heartbeats and lease renewals run | hashed in a thread, as every other heavy step of the node is |

No rescreen: what is removed is not changed (where the box is offered, and where a file is hashed).

Kept, with reasons:
- The staging proof squeezed to its floor when the rebuild and write overran: the ninety-third's answer (not_proved,
  our clock, said as that).
- The double read and recognise: the open speed item, recorded above.
- `faces/by-id` answers a store that failed with a 500: as main's own `faces/at` (the click) does; the console lights
  nothing either way, so a 503 would change only the log.
- The branch's size (the split, above).

## 2026-12-06 - a ninety-eighth review: the offer narrowed to STEP, one rounding fixed, one kept

| # | defect | fix |
|---|---|---|
| 1 | (raised as important, against the ninety-seventh) the box was offered on an IGES upload on the word that the repair writes it as STEP - it does only when triage recommends a repair and repair is on, so most IGES runs declined as `format` after the declaration promised a simplified STEP; and the two `format` sentences disagreed ("Only STEP files" on the card, "STEP and IGES parts" in the declaration) | offered for STEP only (the run's own `_SIMPLIFIABLE_SUFFIXES`); the declaration's dropped-tick words now say "only STEP files can be simplified", as the card does. Test: IGES is not offered |
| 2 | (nit) a refused feature just over the limit was said at 2 decimals - "would change stiffness by 0.10% (limit 0.10%)" for 0.1003% - which reads as a pass refused anyway | said to as few decimals (2 to 4) as keep it over the limit: "0.1003% (limit 0.10%)", "0.103%". Test: both |

No rescreen: what is removed is not changed (where the box is offered, and how a refusal says its size).

Kept, with reasons:
- The branch's size (the split, above).

Live, 524e9f468 (passes 97-98: offered for STEP only, the hash in a thread, an over-limit estimate said over it): the
STEP heat sink is still offered the box and ticks it; own load simplified - 24 fillets, "less than 0.001%", the check
97.9 s, the staging proof 2.3 s; marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no
section; ticked: 24 fillets, 0.003%, the check 28.4 s.

## 2026-12-06 - a ninety-ninth review: one download saved, three kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) every face map kept first downloaded the map before it, to keep it as PREVIOUS - on a session's first check too, where no record names a map and the copy can never be read (the map before is read only under the recorded token, `_load`) | the record is read first; with no recorded token nothing is downloaded or kept. A re-check still copies (the store has no server-side copy). Test: a first check fetches no map and keeps none (fails on the old code) |

No rescreen: what is removed is not changed.

Kept, with reasons:
- `meshed` (built_from_simplified_geometry) on a run that then failed: the ninety-third's answer - main's
  built_from_repaired_geometry is the same claim about the geometry the run worked from, and the manifest's not-ready
  gap says no mesh arrived. A failed run is disputable only when its mesh reached the reviewer (api/v1/simulation
  `_finished_parent`) - a mesh that WAS built from the simplified part - so its record is right to say so.
- The screen margin 0.5 against the recorded 0.8: the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - a hundredth review: the upload named through a dispute, two causes said right

| # | defect | fix |
|---|---|---|
| 1 | (raised as important) a dispute that delivered again a mesh its parent simplified AFTER A REPAIR named the repaired part as its manifest's `source_identity` - a file the customer never uploaded: the dispute has no repair of its own, so the manifest fell to the inherited record's `original`, which is the repaired part then | the terminal record names the customer's upload (`upload`: the repair lineage's own, else the geometry the simplification replaced - never the simplified part a handback repaired), the parent's lookup and the inherited record carry it, and the manifest prefers it. Tests: a repair first names the upload; a handback never names the simplified part; the parent's lookup and the inheritance carry it; the dispute's manifest names it |
| 2 | (nit) a package measured over the limit whose size was not recorded was said "removed together they could not be measured" | "removed together they changed stiffness by more than 0.10%." Test |
| 3 | (nit) a set inside the volume cap that the kernel then would not remove was refused as `volume` ("would change the part's volume by more than simplification allows") | the trim hands back what failed, and the refusal is `removal_failed` (or `late` past the trim's clock). Tests: the trim's return; the simplifier's refusal |

No rescreen: what is removed is not changed (a record's identity, a sentence, and the name of a refusal on a part
that was refused either way).

Live, 25fdfcbbe (passes 99-100: no map fetched on a first check, the upload named through a dispute, two causes): own
load simplified - 24 fillets, "less than 0.001%", the check 117.1 s, the staging proof 2.4 s; marks (the first check
keeping no map before): stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no section; ticked: 24
fillets, 0.003%, the check 28.8 s.

## 2026-12-06 - a hundred-and-first review: two small ones fixed, one kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) a removal that would leave an inside corner, whose redo of the others then ran past the removal clock, was said only as "The features could not be removed within its 60 s limit": the card read the late count before the refusal, though simplify_step_file names the corners as the cause | said as both, corners first: "Removing some of the features would leave sharp inside corners, which spoil stress results, and the rest could not be removed again within its 60 s limit, so the part was meshed as uploaded." Test |
| 2 | (nit) a stored face map that downloads but will not parse (truncated, corrupt) raised from `_load`: every confirmation carrying marks answered 503 "confirm again" - forever, the same bytes every time - and the marks kept being shown again | a map that will not parse is no map: the marks are not shown again and a confirmation with them is told to mark again (MARKS_NO_MAP); a store that fails still raises (503, to be pressed again). Test: corrupt bytes give no map and no token (fails on the old code) |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The branch's size (the split, above).

## 2026-12-06 - a hundred-and-second review: one name made safe, six kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) `verify_package` reassigned its `original` parameter (the part's shape) to the original's solve - `(solved, 0)` or None - inside the bound: nothing read the shape after it, but any later use would get a tuple | the solve is `original_solve`; the shape keeps its name. No behaviour changes (verify tests unchanged) |

No rescreen: a local renamed.

Kept, with reasons:
- An abandoned staging proof's thread runs on: the ladder is sized to 0.9 of the time it was given (stages_for), so
  it ends within a rung's share of the wait running out, on a file already deleted (it then fails at once).
- Approval's choice unread and a re-confirmation before the worker reads it: cannot happen - approval links the job
  to the session and commits before the choice is read (`_open_transaction`), and confirm_check refuses a session
  with a job (409 "already been dispatched").
- `token_of` re-reads the map once a `_SEEN_S` per open stage with marks, and a re-check copies the map before: the
  store has no server-side copy, the ninety-ninth spared the first check, and the minute is the design's.
- The screen margin 0.5 against the recorded 0.8: the owner's item.
- The bounded-child test's probe (0.5 s to 3.0 s): answered in the sixth review - it raced a warm child's 0.52 s
  answer and failed on main too.
- The branch's size (the split, above).

Live, b9779662a (passes 101-102: corners said as the cause, a corrupt map is no map, a local renamed): own load
simplified - 24 fillets, "less than 0.001%", the check 108.1 s, the staging proof 2.3 s; marks: stale 409, ok 200,
back with their map, gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%, the check 23.5 s.

## 2026-12-06 - a hundred-and-third review: no number from no number, four kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) an estimated change that is no number (NaN or infinity, a degenerate energy) passed through `_estimate`, `_pct` and the reviewer's note: the brief could read "stiffness by nan%" | each treats a non-finite estimate as none measured: no size is claimed. Tests: the note, the card's percentage and the attempt's estimate |

No rescreen: what is removed is not changed.

Kept, with reasons:
- (raised as important) a simplified part promoted on its staging proof alone has no way back to the replaced
  geometry if the mesher then fails on it (a handback repairs it, or the run fails, where unticked it might have
  meshed): the repair's promotion rests on the same proof and has no way back either - simplification mirrors CRS,
  and removing holes and fillets makes a part easier to mesh, not harder. A fallback to `replaced_geometry` is a
  design question for the owner (the attempt's header promises the worst case of not having tried only up to
  promotion).
- A resumed run hands back the upload as its repaired CAD: the owner's item (main does the same).
- The deploy guard (cad_simplify with app needs fleet): the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - a hundred-and-fourth review: a proof with no time is not started, three kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the staging proof was started with as little as 1 s left (`max(1.0, ...)`): each rung got about 0.3 s, which stages nothing, and the abandoned thread went on staging a deleted file beside the builder | below PROOF_MIN_S (3 s: under a second a rung) the attempt is not proved at once - no thread started, the file deleted, the training row kept. Test: a clock spent by the check starts no proof |

No rescreen: what is removed is not changed.

Kept, with reasons:
- (raised as important) the proof's rungs get 0.9 of what is left over three, with no floor: answered in the
  eightieth and eighty-first - a floor past the share outlives the wait and stages beside the builder; the live proof
  takes 2-3 s on its first rung, and a part whose staging needs more than the reserve's share is `not_proved` (our
  clock, said as that). A reserve that scales with the part is the open speed item's.
- The ladder's classification ("ran past" in the joined reason): the ninety-fourth and ninety-fifth.
- A dispute reading a newer confirmation when its choice is unread: cannot happen - the session is linked to the
  parent's job, so confirm_check refuses any re-confirmation (409), and a dispute's record is the parent's.
- The branch's size (the split, above).

Live, 195fb7bc6 (passes 103-104: no number from no number, a proof with no time not started): own load simplified -
24 fillets, "less than 0.001%", the check 95.7 s, the staging proof 2.2 s (started: the clock had time); marks:
stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%, the
check 36.5 s.

## 2026-12-06 - a hundred-and-fifth review: nothing new, three kept

The reviewer found no bug this branch introduces. Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item (main does the same).
- The staging ladder's classification (an earlier rung's clock said with the last reason is `not_proved`): the
  ninety-fourth's reasons, raised now for the fifth time. Both outcomes mesh the part as uploaded and only the card's
  words and the training row's label differ; it is listed for the owner beside the margin as a judgement call.
- The branch's size (the split, above).

## 2026-12-06 - a hundred-and-sixth review: one reason said right, three kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the hundred-and-fourth's proof that is not started (under PROOF_MIN_S left) was recorded as "the staging proof did not finish in the 1s left" - the clamped `left` of a proof that never ran | "no staging proof was started: the simplification's 600s had 0.4s left, so it was not proved". Test. The clock-sharing test, whose 1.6 s clock now fell under PROOF_MIN_S and so no longer started a proof (it passed on the shared words), lowers PROOF_MIN_S to keep testing a started one |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The screen margin 0.5 against the recorded 0.8: the owner's item.
- Picking while marking does not wait for the stage to settle: answered in the sixteenth review - marking exists only
  while the confirmation form is open, before the stage settles; a mark made on a map a re-check replaced is refused
  (409 MARKS_GONE) and marked again.
- The branch's size (the split, above).

## 2026-12-06 - a hundred-and-seventh review: nothing new, five kept

The reviewer found no bug that blocks merging and none this branch introduces. Kept, with reasons:
- (pre-existing) an engine fallback meshes a promoted geometry the proof staged for another engine: the same for a
  promoted repair on main; it belongs with the owner's question of a way back to the replaced geometry (the
  hundred-and-third).
- The staging ladder's classification: the ninety-fourth (listed for the owner).
- Picking while marking before the stage settles: the sixteenth and the hundred-and-sixth. A pick is carried into
  the skin's frame by the view it was made in (frameOf), whatever is drawn over it.
- The screen margin and where the whole-part check runs: the owner's items.
- The branch's size (the split, above).

Live, 649ba9c30 (passes 105-107: a proof not started says so): own load simplified - 24 fillets, "less than 0.001%",
the check 94.3 s, the staging proof 2.2 s; marks: stale 409, ok 200, back with their map, gone 409; unticked:
succeeded, no section; ticked: 24 fillets, 0.003%, the check 25.3 s.

## 2026-12-06 - a hundred-and-eighth review: the lost-marks words made true, a solve with no time not started

| # | defect | fix |
|---|---|---|
| 1 | (raised as important) after a re-check the stage hid the confirmed marks and said "Mark them again, or the check uses the standard load and keeps nothing in particular" - not what the run does: the confirmation still holds them, approval sends them, and the worker finds each on the part by its area and centroid (resolve_picks), whatever the face map numbers it; one not found refuses the simplification (`marks_unplaced`) and the part is meshed as uploaded. A record from before the map token shows the same line | the words say what happens: "The faces you marked before cannot be shown on the part as checked now, but they are still used: the check finds each one on the part by its size and place, and if one is not found the part is meshed as uploaded. Mark them again to see or change them." (both copies). UI test |
| 2 | (nit) a CalculiX solve was started with at least 1 s whatever was left (`max(1.0, budget_s)`): solves begun with nothing left ran past the check's deadline, into the staging proof's reserve | under SOLVE_MIN_S (0.5 s) it is answered as run past its time and not started; above it, the time left is its timeout. Test |

No rescreen: a solve that had under half a second was going to time out; what the check removes is otherwise
unchanged.

Kept, with reasons:
- The double read and recognise: the open speed item, recorded above.

## 2026-12-06 - a hundred-and-ninth review: marks the form cannot show are kept on a confirmation

| # | defect | fix |
|---|---|---|
| 1 | (raised as important, against the hundred-and-eighth) the stage now said marks it could not show "are still used", but the form had none to send back: confirmed again with the tick (Proceed pressed again, or after any other change), the stored marks were replaced by none - the run used the standard load and could remove a feature on a face the customer marked | a ticked confirmation that sends no marks keeps the stored ones when they were made on a face map no longer in force (or none, or before the map token) - the very marks the form showed as lost (`_hidden_marks_kept`). Marks the form DID show, sent back without them, were removed by the customer: dropped. Unticked drops them. A record or map that cannot be read refuses the confirmation (503), never drops them unchecked. The stage's line: "...but they are kept: ... Mark them again to see or change them, or untick the box to drop them." Tests: kept on another map and on none, dropped on the map in force and when unticked, refused when unreadable (three fail on the old code); UI test |

No rescreen: what is removed is not changed.

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item.
- The branch's size (the split, above).

Live, 6298d0b38 (passes 108-109: lost marks kept and said so, no solve with no time): own load simplified - 24
fillets, "less than 0.001%", the check 88.1 s, the staging proof 2.1 s; marks: stale 409, ok 200, back with their
map, gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%, the check 25.7 s.

## 2026-12-06 - a hundred-and-tenth review: the customer's staging words restored, the run says it is simplifying

| # | defect | fix |
|---|---|---|
| 1 | (nit) the ninety-third's "(an earlier way it ran past N s)" was added to the staging failure of EVERY gmsh staging - a message that reaches the customer ("the geometry could not be staged for gmsh: ...") - not only to the simplification's proof | the message is the last rung's reason again; the clock travels as a flag (`StagingCrashed.clock_cut`), and only a caller that asks (`stages_for(say_clock=True)`: the simplification's proof) has it said in its `why`. The repair's `why` is as it was. Tests: the ladder's message and flag; the proof told, the repair not |
| 2 | (nit) a ticked run said nothing while the removal and its check ran - up to the attempt's 10 minutes - so the run looked hung on the repair's row | a line when they start ("Simplifying the part: small holes and fillets that barely change the result are removed, each checked first with a local simulation (up to 10 minutes).") and one with what it came to ("Simplified: N small features removed; ..." or "Not simplified: the part is meshed as uploaded (the result's Simplification section says why)."), under the stage `simplify`, which the console's row table puts on the engine's row (both copies). Tests: both lines, none for a run that never starts the removal |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The deploy guard: the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - a hundred-and-eleventh review: two small ones fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the hundred-and-tenth's last line said "the part is meshed as uploaded" on a run whose repair was promoted - the repaired part is meshed then, as the card says (_as_meshed) | "Not simplified: the repaired part is meshed (...)" there. Test |
| 2 | (nit) a stored `simplify_lineage` whose `features` is no list (an older writer, a hand-edited record) raised outside the guarded read: a dispute of it could not start, though the lookup promises "{} when it cannot be read"; the reviewer's note and the inherited record read it the same way | all three read features that are no list as none. Tests: the dispute's lookup, the note, the inherited record |

No rescreen: what is removed is not changed.

Kept, with reasons:
- (raised as important, the third time) picking while marking before the stage settles: the sixteenth and the
  hundred-and-sixth - marking exists only while the confirmation form is open, before the stage settles; a pick is
  carried into the skin's frame by the view it was made in (toStage/frameOf); the server resolves it on the
  session's face map and a mark made on a map the check replaced is refused (409 MARKS_GONE).
- The branch's size (the split, above).

## 2026-12-06 - a hundred-and-twelfth review: hidden marks judged by what the form showed

| # | defect | fix |
|---|---|---|
| 1 | (raised as important, against the hundred-and-ninth) whether the form had hidden the stored marks was judged at confirm time, from the face map in force then: a re-check between the form's draw (which SHOWED the marks) and Proceed made marks the customer had removed look hidden, and they came back - the run solving under and protecting faces the customer took off | the form says it: a ticked form that shows the "cannot be shown" line and sends no marks sends `simplify_marks_lost`, and only then are the stored marks kept. Nothing is judged from the map at confirm time; a console from before the field keeps none (as before the hundred-and-ninth). Tests: kept only on the form's word, whatever the map now (the race: shown on t1, re-checked to t2, removed - dropped); unticked drops them; an unreadable record refuses (503); the UI sends the word only when it hid marks |

No rescreen: what is removed is not changed.

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item.
- The deploy guard: the owner's item.
- The branch's size (the split, above).

Live, 9ef99db84 (pass 110): own load simplified - 24 fillets, "less than 0.001%", the check 116.6 s, the staging
proof 2.3 s; marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no section; ticked: 24
fillets, 0.003%, the check 26.9 s. BUT THE NEW PROGRESS LINES WERE NOT ON THE RUN PAGE (neither the start nor the
end): the stream accepts only the stages it knows (events.STAGES), `simplify` was not one, so E.note refused the
event and `_progress` swallowed the refusal without a word. The unit tests stood `_progress` in and never built the
event. And the two lines shared one op id, so the end would have been taken for a replay of the start.

Fixed: `simplify` is a stage the stream knows (after `repair`; the console's row table already maps it to the
engine's row, and the UI's contract test checks every stage has a row); the two lines are keyed apart
(`simplify:started`, `simplify:ended`); a line that is not published is logged. Test: the real event is built for
both lines with their own ops (fails without the stage).

## 2026-12-06 - a hundred-and-thirteenth review: the untick drops what it says it drops; any timeout is the clock

| # | defect | fix |
|---|---|---|
| 1 | (raised as important, against the hundred-and-twelfth) the "cannot be shown" line says "untick the box to drop them", but an untick only hid the line inside the marks block: ticked again, the form still said it had hidden marks and the server kept them | a user's untick removes the line, so a tick again sends no `simplify_marks_lost`; the untick for "Mesh my file as uploaded" or "Repair CAD only" (follow) is not the user's and keeps it. UI test: an untick and a tick drop the word, a moment as uploaded keeps it (fails on the old code) |
| 2 | (nit) the proof told our clock from the part only by the words "ran past" (gmsh's ladder): another engine's timeout - a TimeoutExpired, or an error raised from one - was refused as the part's fault | `stages_for(say_clock=True)` reads the clock from the exception: gmsh's `clock_cut`, or a TimeoutError / TimeoutExpired it is or was raised from. Test: an engine's TimeoutExpired under a staging error is the clock for the simplification, and the repair's `why` is as it was |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The progress lines' op ids are the same on every run of a job: keyed per job AND execution generation, which a new
  claim (a re-run, a resume) changes - as the repair's own `repair:said` is.
- The noted faces are placed at run start for a ticked run that then finds nothing to remove: the read is one map,
  the waits only when the store fails; "as uploaded" and "CAD only" untick the box at confirmation, so they never
  reach it.
- The branch's size (the split, above).

The hundred-and-thirteenth's first suite had one failure, the known gmsh load flake
(`test_the_same_plan_gives_the_same_mesh`, the forty-fourth); the suite run again was green (11,498) before the
commit.

Live, f6266dafa (pass 112 and the stage): THE PROGRESS LINES ARE ON THE RUN PAGE - "Simplifying the part: small holes
and fillets that barely change the result are removed, each checked first with a local simulation (up to 10
minutes)." and "Simplified: 24 small features removed; the mesh is built from the simplified part." (the engine's row).

Live, f6266dafa in full: own load simplified - 24 fillets, "less than 0.001%", the check 91.5 s, the staging proof
4.1 s, both progress lines on the page; marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded,
no section; ticked: 24 fillets, 0.003%, the check 25.1 s, both progress lines on the page.

## 2026-12-06 - a hundred-and-fourteenth review: nothing new, two owner's items

The reviewer traced the choice into the run, the graph's order, the clocks and the files, the records and delivery,
the marked faces and the cleanup, and found no blocking bug in the new code. Kept: a resumed run hands back the
upload as its repaired CAD (the owner's item; main does the same), and the screen margin 0.5 against the recorded
0.8 (the owner's item).

Live, 3485025b3 (pass 113: the untick drops what it says, any timeout is the clock): own load simplified - 24
fillets, "less than 0.001%", the check 105.4 s, the staging proof 2.2 s, both progress lines on the page; marks: stale
409, ok 200, back with their map, gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%, both lines.

## 2026-12-06 - a hundred-and-fifteenth review: three small ones fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the AI-fea-10 carry moved the zone and feature ids but not the answer's own words: "refine Z7 and M3", shown in the plan, kept the upload's numbering - another zone, or a hole that was removed, on the simplified part | a sentence (`words`, `matters`) naming an id that moved or did not carry is left out (`unsaid` counts them); ids that kept their name are still said. Test |
| 2 | (nit) the plan said the AI's choices "could not be carried over" on a simplified ASSEMBLY, which the carry never takes on - there was no answer to carry | not on an assembly (the driver's gate reads the part's bodies). Test |
| 3 | (nit) a refusal with nothing measured and no code it can be said by was told "Removing the features would change the result too much" - a stiffness verdict nobody measured | "The features could not be removed safely, so the part was meshed as uploaded." A measured refusal still says its sizes, a coded one its cause. Tests (three updated: they kept the old sentence for records from before the codes, which no shipped run has) |

No rescreen: what is removed is not changed.

Kept, with reasons:
- A run whose approval could not read the choice reads it at start, and a re-confirmation while queued: cannot happen
  - the session is linked to its job before the choice is read, and confirm_check refuses a session with a job (the
  hundred-and-second).
- The branch's size (the split, above).

## 2026-12-06 - a hundred-and-sixteenth review: nothing new

Kept: a resumed run hands back the upload as its repaired CAD (the owner's item; main does the same), the deploy
guard (the owner's item), and the branch's size (the split, above).

## 2026-12-06 - a hundred-and-seventeenth review: the carry's words checked against every id the upload had

| # | defect | fix |
|---|---|---|
| 1 | (raised as important, against the hundred-and-fifteenth) the carry left out sentences naming ids that moved or that the answer's rows named and did not carry - but an id the WORDS name that no row lists ("Z4 is the critical bolt hole", rows only for Z2), removed or renumbered on the simplified part, passed: the plan named another zone, or a hole that is gone | `carry` is given every id the upload's brief showed (its zones and micro details): any that does not keep its own name on the simplified part is stale, row or no row. Test |

No rescreen: what is removed is not changed.

Kept, with reasons:
- `token_of` drops the cached map when its minute is over: it then loads it again itself (`_load`, which caches it),
  so the poll pays the once-a-minute read the design asks for and the next click finds the map cached.

Live, 3de0708de (pass 115: the carry's words, honest refusal words): own load simplified - 24 fillets, "less than
0.001%", the check 105.8 s, the staging proof 3.6 s, both progress lines; marks: stale 409, ok 200, back with their
map, gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%, both lines.

## 2026-12-06 - a hundred-and-eighteenth review: noted picks placed exact-first, no false "running long", a 503

| # | defect | fix |
|---|---|---|
| 1 | (raised as important) a renumbered noted pick searched for before a pick still on its own number fitted both (the two halves of a split bore): two fits, never guessed between, so a pick still on the part was counted lost and the simplification refused (`noted_lost`) | the picks still on their own numbers are placed first (as part_words.with_picks does) and are never offered to another; a renumbered pick whose one fit is such a face is the same face picked twice - kept once, never lost. Test: both halves placed (fails on the old code), and the same face twice |
| 2 | (nit) the simplify lane sits on the engine's row, whose soft limit is a minute: every ticked run said "Past 1 min - still running." (and was marked slow) well inside its own 10-minute clock, under the row's generic words | the lane has its words ("Simplifying your part…") and its own soft limit (11 min: the attempt's clock and its inspection), held by the row while it is open - the admission after it is not "Past 1 min" at once (both copies). UI test |
| 3 | (nit, answered as main's in the ninety-seventh) `faces/by-id` answered a store that failed with a 500 - once per mark on every redraw of the form | 503 in plain words; the console leaves the mark unlit as for a 404 (both copies). Test |

No rescreen: what is removed is not changed.

Live, e0a6163b0 (passes 117-118): own load simplified - 24 fillets, "less than 0.001%", the check 89.5 s, the staging
proof 2.2 s; MID-RUN the run line read "Simplifying your part…" with no "Past 1 min" note; both progress lines on the
page; marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no section; ticked: 24 fillets,
0.003%, both lines.

## 2026-12-06 - a hundred-and-nineteenth review: the long lane's limit is its own; a torn record is not waited on

| # | defect | fix |
|---|---|---|
| 1 | (nit, against the hundred-and-eighteenth) the simplify lane's 11-minute soft limit stayed on the engine's row after it ended: a stuck admission after a 30 s simplification was not "Past 1 min" until minute 11 | each lane's limit is timed from its own opening after a long lane: the simplification its 11 minutes, the lane after it the row's minute from when it opened (both copies). UI test: the admission 90 s after it opened is "Past 1 min" |
| 2 | (nit) a confirmation read but not a record (a partial write) was read again three times at run start (3.5 s), the same bytes every time | read once and said as unread at once; the card still says the choice could not be read - a tick it may hold is not guessed either way (reading it as "not asked" would drop one silently). Test |

No rescreen: what is removed is not changed.

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item.
- The screen margin: the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - a hundred-and-twentieth review: a map with no seal read only while it agrees with its record

| # | defect | fix |
|---|---|---|
| 1 | a face map with no seal was read under any token: during a rollout a re-check on an older image (which writes no seal) could replace the map while the record still named the one before - marks made on that one were then checked against faces numbered anew, and the wrong face protected or loaded | an unsealed map is read only while its face and triangle counts agree with those its record kept; otherwise it is no map (marks are made again). Main's own maps carry no seal, so refusing every unsealed one would take face picks from every session open at a deploy - the counts keep those and catch another check's map. Test: the same map unsealed still loads; one whose counts differ is no map and has no token (fails on the old code) |

No rescreen: what is removed is not changed.

Kept: the screen margin (the owner's item).

Live, c2e812453 (passes 119-120: each lane's own limit, a torn record read once, an unsealed map against its record):
own load simplified - 24 fillets, "less than 0.001%", the check 111.7 s, the staging proof 2.2 s, both progress
lines; marks (sealed maps, read against their record): stale 409, ok 200, back with their map, gone 409; unticked:
succeeded, no section; ticked: 24 fillets, 0.003%, both lines.

## 2026-12-06 - a hundred-and-twenty-first review: the attempt node never ends a run, four kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the attempt's steps before its first guarded block (the materialised geometry, the inspection report's candidates) ran unguarded: a checkpointed report of another shape (its `report` no mapping) raised out of the node and failed the run, though the node's promise is to leave the run as it was | the node guards the whole attempt: anything unexpected declines as `failed` and the run meshes the geometry it had; a lost claim (StaleExecutionPublish, StaleWorkerFenced) still stops the worker. Test (fails on the old code) |

No rescreen: what is removed is not changed.

Kept, with reasons:
- (raised as important, the fourth time) a run whose approval could not read the choice and a re-confirmation while
  it is queued: cannot happen - `_open_transaction` links the job to the session under the row lock and commits
  before the choice is read, and confirm_check refuses a session with a job (409).
- The staging ladder's classification: the ninety-fourth (listed for the owner).
- The simplify lane's 11-minute soft limit is the shipped clocks' (600 s + 60 s): a deployment that raises them sees
  "Past 11 min - still running" - a note, never a stop; serving the clocks to the console is not worth a field.
- A resumed run hands back the upload as its repaired CAD: the owner's item.
- The branch's size (the split, above).

## 2026-12-06 - a hundred-and-twenty-second review: nothing new

Kept: a resumed run hands back the upload as its repaired CAD (the owner's item), the simplify lane's 11-minute soft
limit (the hundred-and-twenty-first), the branch's size (the split, above).

## 2026-12-06 - a hundred-and-twenty-third review: two words made true, three kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the run's last simplification line said the part "is meshed" - before any mesh exists, on runs that then fail or stop for a review | "Simplified: N small features removed; the run goes on with the simplified part." / "Not simplified: the run goes on with the part as uploaded (or the repaired part) (...)". Tests |
| 2 | (nit) promotion's "the unit may not move" compares two interpretations the attempt derives one from the other, so it cannot fire on the attempt's own path, though it reads as a check of the bytes | the comment says what it guards (a caller handing in another interpretation) and why the bytes keep the unit: the simplified STEP is written in the unit its source was read in; reading it back would read the whole file again on every promotion |

No rescreen: what is removed is not changed.

Kept, with reasons:
- A resumed run hands back the upload as its repaired CAD: the owner's item.
- The deploy guard: the owner's item.
- Marking before the stage settles: the sixteenth, hundred-and-sixth and hundred-and-eleventh (a mark on a map a
  re-check replaced is refused, 409, and marked again).

Live, 6d48c408b (passes 121-123: the node guarded whole, the last line's words): own load simplified - 24 fillets,
"less than 0.001%", the check 94.1 s, the staging proof 2.2 s; the lines read "Simplifying the part: ..." and
"Simplified: 24 small features removed; the run goes on with the simplified part."; marks: stale 409, ok 200, back
with their map, gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-twenty-fourth review: the inspection node guarded whole, two kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the inspection's checks before it ran (materialising the geometry, the file's size) were unguarded: a geometry that cannot be materialised, or a file gone between two reads, raised out of a node documented as never deciding a run's outcome | the node guards the whole inspection: anything unexpected is an inconclusive report and the run goes on, as the hundred-and-twenty-first guarded the attempt; a lost claim still stops the worker. Test (fails on the old code) |

No rescreen: what is removed is not changed.

Kept, with reasons:
- An abandoned staging proof's thread runs on: the hundred-and-second (its ladder is sized to 0.9 of the time it was
  given, and under 3 s none is started - the hundred-and-fourth).
- The noted faces read at run start for a run the attempt declines as `shell` or `format`: a tick on a shell or a
  file that is not STEP is dropped at confirmation (the shell settled there, the box offered for STEP only), so such a
  run is not ticked; a shell asked for in a note after Proceed is the one way in, and it pays one map read.

## 2026-12-06 - a hundred-and-twenty-fifth review: the map before is checked as the map in force is

| # | defect | fix |
|---|---|---|
| 1 | (raised as important, against the hundred-and-twentieth) `_keep_previous` sealed an unsealed stored map with the record's token without the counts check `_load` makes: another check's map (an older image during a rollout) became the sealed "map before" under T1, and read under T1 its faces - numbered anew - were taken for the recorded ones ever after | an unsealed map is kept as the map before only while its counts agree with the record's; otherwise it is not kept (the faces are marked again). Test: the rollout case keeps no map before and gives no map (fails on the old code) |

No rescreen: what is removed is not changed.

Kept: the resume's repaired CAD, the deploy guard (the owner's items), the simplify lane's 11-minute soft limit (the
hundred-and-twenty-first), the branch's size.

## 2026-12-06 - a hundred-and-twenty-sixth review: the lost-marks line says what a new mark does

| # | defect | fix |
|---|---|---|
| 1 | (raised as important) beside the line "they are kept", marking one new face confirmed that face alone: the marks the form could not show were replaced without a word, and a held face the customer had marked was no longer protected | the line says it: "Marking faces again replaces them all; untick the box to drop them." Merging the two instead would put marks of two face maps (two numberings) in one record, which the stage then shows on the map in force by their ids. UI test |

No rescreen: what is removed is not changed.

Kept, with reasons:
- An engine fallback meshes the simplified part the proof staged for another engine: the hundred-and-seventh (the
  owner's question of a way back to the replaced geometry, the same for a promoted repair).
- A resumed run hands back the upload as its repaired CAD: the owner's item.
- The branch's size.

## 2026-12-06 - a hundred-and-twenty-seventh review: nothing new

The reviewer traced the dispatch from approval to run, the graph, the four lineage helpers, the face-map seal and
the map before, the confirmation's refusals, the card's words and the deploy, and found no bug this branch
introduces. Kept: the resume's repaired CAD and the deploy guard (the owner's items), the branch's size.

Live, 5181de04f (passes 124-125: the inspection guarded, the map before checked): own load simplified - 24 fillets,
"less than 0.001%", the check 112.1 s, the staging proof 2.2 s, both lines; marks: stale 409, ok 200, back with their
map, gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-twenty-eighth review: three small ones fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) the card listed the recogniser's ids ("hole3", "blend7") beside each feature - names that mean nothing on the customer's part (the reviewer's note already avoided them) | each feature by its kind and a running number of that kind ("fillet 3"); the id is kept as the row's title, for support (both copies). UI tests |
| 2 | (nit) the plan said the AI's choices for the part as uploaded "could not be carried over" when the upload had no answer at all (its AI step failed or had no time, and the plan step saved none) | said only when there was an answer to carry: the plan step's, or one the upload's AI step gave (`answered`). Test |
| 3 | (nit) a tick an API client sent on a flow or thermal stage was dropped without a word | dropped and said: "Simplification was not used: it is for parts meshed for a structural (FEA) analysis." Test |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The staging ladder's classification: the ninety-fourth (listed for the owner).
- The double read and recognise: the open speed item. The ids are matched on the same file read the same way
  (recognition is deterministic for one reader); every feature is still checked before it is removed.

## 2026-12-06 - a hundred-and-twenty-ninth review: nothing new

Kept, with reasons:
- A tick on a flow stage on a deployment with simplification off is said as `not_structural` ("it is for parts meshed
  for a structural (FEA) analysis"), not `unavailable`: both are true there, and the route's is the one that holds
  whatever the deployment.
- The resume's repaired CAD and the screen margin: the owner's items.

## 2026-12-06 - a hundred-and-thirtieth review: nothing new

Everything raised was answered before: the resume's repaired CAD (the owner's item), the simplify lane's soft limit
(the hundred-and-twenty-first), "(.step)" on a .stp upload (the ninety-second: the label names the format, as main's
"Repaired geometry (.step)" does), the bounded-child probe (the sixth and the hundred-and-second: at 0.5 s it raced a
warm child's 0.52 s answer, on main too), the branch's size.

Live, 81aeb6950 (passes 126-128): own load simplified - 24 fillets, "less than 0.001%", the check 113.5 s, the
staging proof 2.2 s, both lines; THE CARD'S ROWS read "fillet 1 less than 0.001%", "fillet 2 ...", "fillet 3 ..." -
no recogniser ids; marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no section; ticked:
24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-thirty-first review: "no news" waits for the long lane's own limit

| # | defect | fix |
|---|---|---|
| 1 | (nit, beside the soft limit already kept) the simplification says nothing between its first and last line, so the generic "No news for 10 minutes" could show inside its own 10-minute clock | a long lane's quiet note waits for its own limit too (both copies). UI test (fails on the old code) |

No rescreen: what is removed is not changed.

Kept: the resume's repaired CAD and the engine fallback's way back (the owner's items), the soft limit's shipped
clocks (the hundred-and-twenty-first), the branch's size.

Live, d295bde35 (pass 131: "no news" waits for the long lane): own load simplified - 24 fillets, "less than 0.001%",
the check 94.2 s, the staging proof 2.2 s, both lines, the rows "fillet 1/2/3"; marks: stale 409, ok 200, back with
their map, gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-thirty-second review: the lost-marks line made true again; no key for an unticked run

| # | defect | fix |
|---|---|---|
| 1 | (raised as important, against the hundred-and-ninth's words) the line beside marks the form cannot show said that one the check cannot find means "the part is meshed as uploaded" - the worker does not do that: each mark still protects the features where it was made, from what was stored of it (pick_boxes), and one resolve_picks cannot find is said on the result (`marks_lost`), the load falling back where a role is left with none. Only a mark with nothing stored of it refuses (`marks_unplaced`) | "...but they are kept: no feature where they were made is removed, and the check looks for each face on the part by its size and place to hold or load it there - the result says if one was not found. Marking faces again replaces them all; untick the box to drop them." (both copies, and the comment). UI test |
| 2 | (nit; the ninety-fourth kept the rollback case) every approval on a deployment with simplification on carried a `simplify` key, which a fleet from before it refuses - a slug redeployed from another branch then failed every redelivered or re-run job, ticked or not | an unticked run carries no key at all - the payload it always was; the run reads none as not asked, as it did. A ticked run (and a choice that could not be read) still carries it. Test |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The confirmation's earlier steps before a refusal of its marks: the ninety-fourth (the shell check starts once per
  session; the unit is recorded as the user set it, each time the same).
- The simplify lane's soft limit: the hundred-and-twenty-first. The branch's size.

## 2026-12-06 - a hundred-and-thirty-third review: words brought in line with the hundred-and-thirty-second

| # | defect | fix |
|---|---|---|
| 1 | (nit) comments still said a dispatch with no `simplify` key came from an API with simplification off - after the hundred-and-thirty-second it also means not ticked | the payload builder, JobRequest, the dispatch contract and the test say both |
| 2 | (nit) the lost-marks line promised "the result says if one was not found" - the result says so only when the part was simplified (a refusal or a timeout has its own sentence) | "...if the part is simplified, the result says if one was not found." (both copies) |

No rescreen: what is removed is not changed.

Kept, with reasons:
- A choice that could not be read at approval still carries the key (`unread`), which a fleet from before it refuses:
  that run cannot be dispatched as "not asked" without guessing a tick it may hold; it needs a store failure and a
  rolled-back fleet at once. The unticked run - nearly every run - no longer carries it.
- The simplify lane's soft limit: the hundred-and-twenty-first.

Live, 31d411260 (passes 132-133: no key for an unticked run, the lost-marks words): own load simplified - 24 fillets,
"less than 0.001%", the check 105.5 s, the staging proof 2.2 s, both lines; marks: stale 409, ok 200, back with their
map, gone 409; UNTICKED (its dispatch now without the key): succeeded, no section; ticked: 24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-thirty-fourth review: only a body that does not parse is "not a record"; four kept

| # | defect | fix |
|---|---|---|
| 1 | (nit, against the hundred-and-nineteenth) the run start read any ValueError as "read, but not a record" and stopped at once - a store client's own ValueError is a read that failed | only `json.JSONDecodeError` is "not a record"; anything else is read again. Test: a client's ValueError is read four times |

No rescreen: what is removed is not changed.

Kept, with reasons:
- (raised as important) a simplification past its clock leaves its thread running in the worker while the run goes on
  to staging and meshing - kernel work in two threads of one process: the thread is bounded by the attempt's own
  deadlines (the removal's, the check's, the rebuild's), so the overlap is at most the kernel call that was running,
  on a shape of its own; the check's solves already run in children. Moving the removal into a child process is a
  design change for the owner (with the mesher fallback of the hundred-and-third), not a review fix.
- The noted faces are placed at every run start, not frozen at approval: they are read against the face map the run
  meshes with; a store that fails is read again (3.5 s), then said - a redelivered run reads them as its first did.
- A note's picks counted lost when no map loads under the recorded token (a re-check raced the record): "could not be
  found on the part as checked now" is what the run can say; it cannot tell a map that moved from a face that did.
- The branch's size.

## 2026-12-06 - a hundred-and-thirty-fifth review: a cancelled run abandons its thread too

| # | defect | fix |
|---|---|---|
| 1 | (nit) only the clock told the simplification's thread it was abandoned: a run cancelled while it ran (the job's cancel, a guard above) left the thread uninformed, and the file it then wrote stayed in the workspace; the staging proof's wait the same | a cancel sets `abandoned` and deletes the file, as the clock does, and goes on up; the proof's wait deletes the file too. Test: a cancelled run leaves no file once its thread ends, and the cancel is not swallowed (fails on the old code) |

No rescreen: what is removed is not changed.

Kept: the screen margin (the owner's item), the branch's size.

## 2026-12-06 - a hundred-and-thirty-sixth review: the inspection opens the lane

| # | defect | fix |
|---|---|---|
| 1 | (nit) the simplify lane opened only with the attempt's first line, after the inspection (up to a minute) - the inspection was timed by the engine row's minute, and a slow one read "Past 1 min - still running", though the lane's limit says the inspection is covered | the inspection says its own line when it starts ("Looking for small holes and fillets that could be removed…"), opening the lane and its limit there; nothing is said for a run that does not inspect. Test |

No rescreen: what is removed is not changed.

Kept, with reasons:
- (raised as important) a fleet redeployed from a branch without the key while the API keeps simplification on fails
  every TICKED run: the deploy guard is the owner's item; since the hundred-and-thirty-second an unticked run carries
  no key and runs on such a fleet, and a rollback past a contract addition is the platform's general rule.
- The resume's repaired CAD and the screen margin: the owner's items. The branch's size.

## 2026-12-06 - a hundred-and-thirty-seventh review: nothing new

Kept, with reasons:
- (raised as important) an API on this branch with a fleet from before it refuses every ticked run (and one whose
  choice could not be read): CAD_SIMPLIFY_ENABLED is on only in a personal environment - the deploy keys it off the
  target, so shared dev and production never carry the key - and there the guard moves the API and the fleet
  together; `_OPTIONAL_DISPATCH_DEFAULTS` fills keys a payload lacks, it cannot make an older worker take one it does
  not know. An unticked run carries no key (the hundred-and-thirty-second).
- `token_of`'s eviction: the hundred-and-seventeenth (it loads the map again itself, so the next click finds it).
- The map before copied on a re-check: the ninety-ninth and hundred-and-second (no server-side copy; the first check
  spared).
- The screen margin: the owner's item. The branch's size.

Live, e532377dd (passes 134-135: a torn record read once, a cancel abandons the thread): own load simplified - 24
fillets, "less than 0.001%", the check 114.8 s, the staging proof 2.5 s, both lines; marks: stale 409, ok 200, back
with their map, gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%.

Live, 0a6b9b788 (passes 136-137: the inspection opens the lane): own load simplified - 24 fillets, "less than
0.001%", the check 109.9 s, the staging proof 2.2 s; THE THREE LINES on the page, in order: "Looking for small holes
and fillets that could be removed…", "Simplifying the part: ...", "Simplified: 24 small features removed; the run
goes on with the simplified part."; marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no
section; ticked: 24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-thirty-eighth review: three small ones fixed, four kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) "the repaired part was meshed without simplification" (the card) and "the run goes on with the repaired part" (the last line) rested on the repair lineage alone - after a resume that fetched the upload again, the upload was meshed | both ask `repair_in_use`: the repaired file, or the part simplified from it, is the run's geometry. Tests |
| 2 | (nit) a staging proof given no time (a budget of 0 or less) was staged with no bound at all - stages_for caps its rungs only for a positive budget | not proved at once, never staged. Test |
| 3 | (nit) the inspection's line opens the lane, but the attempt said its ending only after a removal started: a run declined before it (no candidates, inspection inconclusive) left the feed on "Looking for small holes..." | the ending is said whenever the lane was opened, by the inspection or the removal. Test |

No rescreen: what is removed is not changed.

Kept, with reasons:
- (raised as important) "when only some features pass, the part delivered is never measured": it is - the package
  check solves the trimmed original with ONLY the accepted features removed (`_check_package` / `_write_package`:
  "package.brep, the trimmed original with only the accepted features removed"), and the delivered file is that
  subset, rebuilt and then corner- and T0-checked.
- (raised as important) an engine fallback meshes the simplified part the proof staged for another engine: the
  owner's question (the hundred-and-third).
- A CRS limit "inline" (the staging rung's 60 s floor as `stages_for`'s default): the value and its place are main's
  (`max(60.0, ...)` there); the simplification passes its own share, and no CRS limit changed.
- The resume's repaired CAD: the owner's item.

## 2026-12-06 - a hundred-and-thirty-ninth review: three small ones fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) an inspection with candidates none of which was removable handed the simplifier an empty set; it refused as `no_candidates` in words blaming inside fillets, the load's zones or marked faces | declined in the node as nothing to remove ("No small holes or fillets were found that could be removed"). Test |
| 2 | (nit) the chat card hides every marking control (no part to click) but its help still sent the customer to "the supports and loads you mark below" | the help drops that clause where there is no marking (both copies). UI test |
| 3 | (nit) the confirmation body's comment said marks are "both or neither"; one role alone is accepted (its faces kept, under the standard load) | the comment says so |

No rescreen: what is removed is not changed.

Kept, with reasons:
- (raised as important) the engine fallback and the simplified part: the owner's question (the hundred-and-third).
- The mesh-hints sidecar on a simplified run: it is the repair's deliverable for the STEP the repair hands back (the
  part as uploaded, `returned`), and describes that file - not the simplified one beside it.

## 2026-12-06 - a hundred-and-fortieth review: a record that is no record is said as unread

| # | defect | fix |
|---|---|---|
| 1 | (nit) a stored confirmation that is not UTF-8 was read again with waits (only a JSON parse error was "not a record"), and one that parses to no object (a list) read as "not asked" - a tick it held dropped without a word | a strict read raises `NotARecord` for JSON that is no object; the run start says unread at once for that, a parse error or a decode error; the approval reads all of them as unread too. The lenient read is as before. Tests |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The engine fallback: the owner's question (the hundred-and-third).
- The simplify lane's soft limit: the hundred-and-twenty-first.
- The help's budget by replacing "under 0.1%": the help says the shipped budget, and its tests fail if the phrase
  stops being replaced (the eighty-fifth's budget test and the UI's small-limit test).
- The branch's size.

Live, a734dd1bb (passes 138-139): unticked succeeded, no section; ticked: 24 fillets, 0.003%. The first own-load
check could not pick its faces (both picks null, "the marks were not made: no run started") and the marks check
after it timed out - run again on the same deploy minutes later, both passed: the faces picked (Face_4, Face_34), the
run simplified under the marked load ("less than 0.001%"), marks stale 409, ok 200, back with their map. A stage not
yet ready right after the rollout, not the change (pass 139 touched only the help of a form with no part to click).

## 2026-12-06 - a hundred-and-forty-first review: a cancel during the hash leaves no file

| # | defect | fix |
|---|---|---|
| 1 | (nit) a run cancelled while the simplified STEP was hashed (before the proof) left the file in the workspace - the outer handler caught Exception, and a cancel is not one | a cancel anywhere before promotion deletes the file and goes on up. Test (fails on the old code) |

No rescreen: what is removed is not changed.

Kept, with reasons:
- (raised as important) the engine fallback: the fallback node re-ranks engines for the run's geometry and never
  touches a promoted geometry - a repair's or a simplification's - so the gap is the platform's, the owner's question
  (the hundred-and-third).
- The resume's repaired CAD: the owner's item.
- `meshed` on a run that then failed: the ninety-third and ninety-ninth (a failed run disputable is one whose mesh
  reached the reviewer - built from the simplified part).
- The simplify lane's soft limit: the hundred-and-twenty-first.

Live, 873d46e78 (passes 140-141: a record that is no record, a cancel during the hash): own load simplified - 24
fillets, the check 93.2 s, the staging proof 2.2 s, the three lines; marks: stale 409, ok 200, back with their map,
gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-forty-second review: nothing new to fix

Kept, with reasons:
- (raised as important, unconfirmed) a staging proof that does not honour its rung's share: checked - gmsh's ladder
  does; netgen's staging is OCC's own tessellation in the process and accepts `stage_timeout_s` only to ignore it (its
  docstring says so, as main's cad_tessellate does). The attempt's wait is bounded (`left`) either way; on netgen an
  abandoned proof's thread ends when that tessellation ends. The repair's proof stages netgen the same way - an
  engine's own clock is the engine's, not the simplification's.
- `token_of` reading the map on a poll: the hundred-and-seventeenth.
- The screen margin: the owner's item. The branch's size.

## 2026-12-06 - a hundred-and-forty-third review: the map before read when none is in force; AI-fea-10's words

| # | defect | fix |
|---|---|---|
| 1 | (nit) a re-check that kept the map before and then failed to store its own left no map in force: `_load` answered "no map" at once, though the record's map was stored as the map before - marks shown as lost, every confirmation with them refused (MARKS_NO_MAP) | with no map in force, the map before is read when the token is its. Test (fails on the old code) |
| 2 | (nit) AI-fea-10 and the plan's words said the carried judgement was made "on the part as uploaded" - after a promoted repair it is made on the repaired part (the geometry the simplification replaced) | "the part before simplification" (the source, the plan's words, the rule and the comments): as uploaded, or as repaired when a repair came first |

No rescreen: what is removed is not changed.

Kept, with reasons:
- An abandoned staging proof's thread: the hundred-and-second and hundred-and-forty-second.
- The noted faces read at run start with waits: the hundred-and-thirty-fourth; a run whose notes pick no face reads
  no map at all (`noted_faces` returns before the read).
- The branch's size.

## 2026-12-06 - a hundred-and-forty-fourth review: two small ones fixed, two kept

| # | defect | fix |
|---|---|---|
| 1 | (nit) a geometry state that cannot be read made `simplified_part_in_use` answer no - "resumed on the upload", the reviewer's note dropped, the simplified STEP not handed back - though its docstring says the lineage decides when there is nothing to compare | it does: an unreadable geometry leaves the lineage to decide. Test |
| 2 | (nit) a file over the inspection's size bound returned before the inspection's opening line, so the feed showed the attempt's ending with no start | the lane opens before the size bound. Test |

No rescreen: what is removed is not changed.

Kept: the resume's repaired CAD and the screen margin (the owner's items), the branch's size.

## 2026-12-06 - a hundred-and-forty-fifth review: nothing found

The reviewer read the integration code line by line (the API's marks, offer and declines; the run start and
delivery; approval and the dispatch contract; the four pipeline nodes; face maps and picks; the manifest and the
reviewer's note; the graph, migrations, deploy and Dockerfile; the console's four modules) and found no bug - every
candidate it raised was already handled. The one item kept is the branch's size (the split, above).

## 2026-12-06 - a hundred-and-forty-sixth review: nothing new to fix

Kept, with reasons:
- (raised as important) a tick confirmed while the API had simplification on, then the API's switch turned off before
  approval: the dispatch carries no key and the run says nothing of the tick. An API with the switch off reads no
  stored choice at all, by design (production has it off and must not depend on that read, nor on what a stale
  record says); the switch is set only in a personal environment, where turning it off between a confirmation and its
  approval is the developer's own redeploy. A worker with it off says "not available" for a tick it is handed.
- A fleet-only redeploy that turns the workers' switch off while the API keeps offering the box: the deploy guard,
  the owner's item.
- The branch's size.

Live, 33c4673b2 (passes 142-144: the map before when none is in force, AI-fea-10's words, the lineage decides an
unreadable geometry, the lane before the size bound): own load simplified - 24 fillets, the check 108.1 s, the
staging proof 2.2 s, the three lines; marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded,
no section; ticked: 24 fillets, 0.003%, the three lines.

## 2026-12-06 - a hundred-and-forty-seventh review: a repair counts only when the simplification replaced it

| # | defect | fix |
|---|---|---|
| 1 | (raised as important, against the hundred-and-thirty-eighth) a run that resumed BETWEEN its repair's promotion and its simplification simplified the upload (the resume's refresh), yet `repair_in_use` answered yes - it took any simplified part on a repaired run for the repaired part simplified - so the card and the last line said "the repaired part" | the repair counts as what the simplified part was made of only when the simplification replaced the repaired file (`simplify_lineage.original` is `repair_lineage.repaired`). Test: the resume between the two is not the repaired part (fails on the old code) |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The repaired CAD handed back after a resume (the upload, in this case too): the owner's item - the delivery is
  main's behaviour, kept as is until the owner decides it; only the words that rest on the repair are corrected.
- The branch's size.

Live, b802df5c5 (passes 145-147: a repair counts only when the simplification replaced it): own load simplified - 24
fillets, the check 88.6 s, the staging proof 2.2 s, the three lines; marks: stale 409, ok 200, back with their map,
gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-forty-eighth review: nothing to fix

Kept, with reasons:
- The tick dropped for "as uploaded" or "CAD only" on a deployment whose repair-goal posture is off: the customer's
  goal is not behind the posture - `repair_goal.from_state` honours a validated, stored goal on every deployment (CRS
  v5 beta, Decision 1); the posture gates only the operator's admin route. The drop holds everywhere.
- A fleet-only redeploy that turns the workers' switch off: the deploy guard, the owner's item.
- The branch's size.

## 2026-12-06 - a hundred-and-forty-ninth review: a timeout from inside is a failure, not the clock

| # | defect | fix |
|---|---|---|
| 1 | (nit) the wait's `except TimeoutError` caught a TimeoutError raised INSIDE the simplification too (a store's or a helper's own, the builtin since 3.11): seconds in, the run was recorded as "the simplification exceeded 600s", a time limit noted, and the customer told it ran past its limit | when the deadline has not passed, it is the failure it is ("failed"); only the clock is the clock. Test (fails on the old code) |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The staging ladder's classification: the ninety-fourth (listed for the owner).
- The simplify lane's soft limit: the hundred-and-twenty-first.
- The map before copied on a re-check: the ninety-ninth and hundred-and-second.
- The branch's size.

## 2026-12-06 - a hundred-and-fiftieth review: notes naming two faces by one id; the map-before path forgets

| # | defect | fix |
|---|---|---|
| 1 | (raised as important) the noted picks were kept once per face id across every note: two notes either side of a re-check that named two faces by the same id (the map numbered anew) kept only the first - the later face neither placed nor counted lost, so a feature on it could be removed with nothing said | once per id AND what was stored of it: each is placed (or counted lost). Test: both faces placed (fails on the old code) |
| 2 | (nit, the hundred-and-forty-third's path) with no map in force and the map before not this token's, `_load` returned without forgetting the token as loaded - `token_of` went on offering marks it could no longer confirm for up to a minute | that path forgets it too, as every other no-map path does |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The proof's rungs with no floor: the eightieth, eighty-first and hundred-and-fourth.
- An abandoned simplification thread beside the builder: the hundred-and-thirty-fourth (the owner's design question).
- The branch's size.

## 2026-12-06 - a hundred-and-fifty-first review: one clock for the node and the simplifier

| # | defect | fix |
|---|---|---|
| 1 | (nit) the simplifier took its deadline from when its thread began, the node from before it handed the work over - "one clock" in the comments, two in fact: a thread that started late (a busy pool) spent the staging proof's reserve, and an accepted simplification could be lost as not proved, or to the outer wait | the node passes its start (`started_at`, the same process's monotonic clock) and the simplifier measures its deadline from it (from entry when not given, never later than now). Tests: the node passes its start; the removal's deadline is measured from it (fails on the old code) |

No rescreen: the clock starts at most a thread's start-up sooner; what the check decides on a part is unchanged.

Kept, with reasons:
- The simplify lane's soft limit and the help's shipped budget when the proposal names none: the
  hundred-and-twenty-first and the hundred-and-fortieth (a proposal without `simplify_budget_pct` is one from before
  the field; the box is drawn from the proposal the same API serves).
- The branch's size.

The hundred-and-fifty-first's first suite failed one test of its own making: an exact-keyword assertion on what the
node hands the simplifier, which now carries `started_at` - updated to expect it; the suite run again was green
(11,520) before the commit.

Live, d58e4e3a8 (passes 148-150: an inner timeout a failure, two notes by one id): own load simplified - 24 fillets,
the check 88.9 s, the staging proof 2.1 s, the three lines; marks: stale 409, ok 200, back with their map, gone 409;
unticked: succeeded, no section; ticked: 24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-fifty-second review: only a rung's own clock is the proof's clock

| # | defect | fix |
|---|---|---|
| 1 | (nit, against the hundred-and-thirteenth) `_clock_stopped` took ANY TimeoutError in the chain for the proof's clock: a store's or a socket's under the staging was recorded `not_proved` ("ran past its time") | only a rung's own: gmsh's `clock_cut`, or an engine's staging child stopped by its timeout (subprocess's TimeoutExpired). A plain TimeoutError is a failure. Test |

No rescreen: what is removed is not changed.

Kept: the simplify lane's soft limit (the hundred-and-twenty-first), "(.step)" on a .stp upload (the ninety-second),
the screen margin (the owner's item), the branch's size.

Live, 56eefeda5 (passes 151-152: one clock, only a rung's own clock): own load simplified - 24 fillets, the check
87.5 s, the staging proof 2.1 s, the three lines; marks: stale 409, ok 200, back with their map, gone 409; unticked:
succeeded, no section; ticked: 24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-fifty-third review: nothing new

Everything raised was answered before: the deploy guard (the owner's item), the staging ladder's classification (the
ninety-fourth, listed for the owner), the simplify lane's soft limit (the hundred-and-twenty-first), the branch's
size.

## 2026-12-06 - a hundred-and-fifty-fourth review: an unreadable record asks for the marks again

| # | defect | fix |
|---|---|---|
| 1 | (nit) the confirmation that keeps the marks the form could not show (`_hidden_marks_kept`) took a stored record that does not parse for a store that failed: 503 "confirm again" - the same bytes every press, so a ticked confirmation never went through | a store that fails is still 503; a record read but not one is 409 MARKS_UNREADABLE: "The faces you marked before can no longer be read, so nothing was confirmed. Mark them again, or untick the box to confirm without simplifying." - the marks cannot be kept unread. Test |

No rescreen: what is removed is not changed.

Kept: the resume's repaired CAD (the owner's item), the simplify lane's soft limit, "(.step)" on a .stp upload, the
branch's size.

## 2026-12-06 - a hundred-and-fifty-fifth review: a record that parses to no object is unreadable too

| # | defect | fix |
|---|---|---|
| 1 | (nit, beside the hundred-and-fifty-fourth) a stored confirmation that parses but is no object (a list) kept no hidden marks and said nothing - the confirmation went through with the tick and no faces, where the form had said they were kept | 409 MARKS_UNREADABLE, as for one that does not parse. Test: both kinds |

No rescreen: what is removed is not changed.

Kept, with reasons:
- (raised as important) marks cleared when another FEA form binds: the ninety-third - the chat card is drawn only
  when the stage cannot open (one session, one form at a time), and clearing on a new form is the deliberate side (a
  mark never sent with another part's confirmation).
- The screen margin: the owner's item. The branch's size.

Live, 5c137a0fc (passes 153-155: an unreadable record asks for the marks again): own load simplified - 24 fillets,
the check 91.7 s, the staging proof 2.2 s, the three lines; marks: stale 409, ok 200, back with their map, gone 409;
unticked: succeeded, no section; ticked: 24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-fifty-sixth review: nothing new to fix

Kept, with reasons:
- The simplified STEP delivered without checking its file is on this worker: it is checked - every delivery here goes
  through `_deliver_file`, which delivers nothing for a path that is not a file.
- The resume's repaired CAD and the engine fallback: the owner's items.
- The branch's size.

## 2026-12-06 - a hundred-and-fifty-seventh review: one face picked twice kept once; a broken attempt's file deleted

| # | defect | fix |
|---|---|---|
| 1 | (raised as important, against the hundred-and-eighteenth) the noted picks still on their own numbers are taken first and never offered to another - so ONE face picked twice under two numbers (two notes either side of a re-check, the same stored area and centre) had its old-numbered pick searched for with the face itself taken, and placed by elimination on a neighbour that also fits (the other half of a split bore): a face nobody picked | a pick that stored the same area and centre as one already placed, or one still on its own number, is that face picked again: kept once, never searched for. Test (fails on the old code); the hundred-and-eighteenth's two halves now store what two faces would (the test had given both one record) |
| 2 | (nit) a break after the simplified file was written and outside the attempt's own handlers (reading what it returned, the record after the promotion) declined the run as failed but left the file in the workspace | the node remembers the file the attempt makes and deletes it when the attempt breaks. Test: a break after the promotion leaves no file (fails on the old code) |

No rescreen: what is removed is not changed.

Kept, with reasons:
- (raised as important) the staging ladder's classification: the ninety-fourth (listed for the owner).
- Marking before the stage settles: the sixteenth and after.
- The branch's size.

## 2026-12-06 - a hundred-and-fifty-eighth review: no correctness bug

The reviewer found no correctness bug and traced every new path failing safe: the choice, the marks and the noted
faces at run start; the attempt's clocks, cancels, cleanup and proof; the lineage across repair, simplification and
handback; the deliveries and manifest; the face map and the map before; the migrations. Kept: the deploy guard, the
screen margin (the owner's items) and the branch's size.

## 2026-12-06 - a hundred-and-fifty-ninth review: nothing new

Everything raised was answered before: the simplify lane's soft limit (the hundred-and-twenty-first), the noted
faces read at run start (the hundred-and-thirty-fourth; a shell tick is dropped at confirmation), marking before the
stage settles (the sixteenth and after), "(.step)" on a .stp upload (the ninety-second), the map before copied on a
re-check (the ninety-ninth), the branch's size.

Live, 265163fdc (passes 156-157): marks: stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no
section; ticked: 24 fillets, 0.003%. The first own-load check after the deploy again could not pick its faces (the
second time, as on a734dd1bb); run again minutes later it passed - Face_4 and Face_34 picked, simplified under the
marked load ("less than 0.001%"), the check 114.5 s, the staging proof 2.2 s, the three lines. The cause is the
harness, not the product: it waited at most 2 minutes for the session's face map before picking, and the first check
after a deploy runs on cold instances. Its wait is now 5 minutes (a pick on a session with no face map yet is a 404,
which the console reads as no face there - the same as before any check).

## 2026-12-06 - a hundred-and-sixtieth review: marks kept from before a re-check said as looked for

| # | defect | fix |
|---|---|---|
| 1 | (nit) marks the form could not show, kept on a confirmation (`_hidden_marks_kept`), were declared as the faces the check solves under - stated as fact, though they were made on a face map since replaced and the worker may not find them | the confirmation records that they were kept (`simplify_faces_kept`), and the declaration adds: "They were marked before the part was checked again: the check looks for each on the part by its size and place, and the result says if one was not found." A change of unit re-reads it the same way. Test |

No rescreen: what is removed is not changed.

Kept, with reasons:
- "Not carried" beside an AI step that had no time: the result says both - the step's own "no time" note and why
  the plan was its own (the hundred-and-fifteenth's test pairs them).
- The map before copied on a re-check, the simplify lane's soft limit: answered before.

Live, 35a85c3d2 (passes 158-160: kept marks said as looked for): own load simplified at the first attempt (the
harness's 5-minute face-map wait) - 24 fillets, the check 97.4 s, the staging proof 2.2 s, the three lines; marks:
stale 409, ok 200, back with their map, gone 409; unticked: succeeded, no section; ticked: 24 fillets, 0.003%.

## 2026-12-06 - a hundred-and-sixty-first review: the route's label names where the run goes

| # | defect | fix |
|---|---|---|
| 1 | (nit) `route_after_repair_attempt` returned and declared "node_geometry_admission", which the path map sent to `node_simplify_inspect`: a later branch returning that label to mean "straight to the gate" (as route_after_engine_select's mesh-only one does) would silently run the simplification | the label is "node_simplify_inspect", in the return, its Literal, the docstring and the path map. Tests updated (the graph's map, the dispatch route) |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The noted picks read against the map in force at run start, not frozen at approval: the hundred-and-thirty-fourth
  (they are placed on the map the run meshes with; one the map no longer holds is said, never guessed).
- The double read and recognise: the open speed item. The simplify lane's soft limit. The branch's size.

## 2026-12-06 - a hundred-and-sixty-second review: an unread choice carried only where it is read

| # | defect | fix |
|---|---|---|
| 1 | (raised as important; the hundred-and-thirty-third kept the unread case) a choice the approval could not read was carried on EVERY run - a flow or thermal one too, which never simplifies and reads no choice at start - so a store failure at approval made a fleet from before the key refuse a CFD run | carried only on an FEA run (where the worker reads the stored choice at start); a tick is carried on any. Test |

No rescreen: what is removed is not changed.

Kept, with reasons:
- The resume's repaired CAD and its native copy: the owner's item (the two decisions are main's resume behaviour,
  kept until the owner decides it).
- The shell check started before a marks refusal: the ninety-fourth (started once per session).
- The branch's size.

## 2026-12-06 - a hundred-and-sixty-third review: the help's budget a placeholder

| # | defect | fix |
|---|---|---|
| 1 | (nit, raised before and kept) the box's help named the budget by replacing the phrase "under 0.1%" - a rewording of the help would silently leave 0.1% beside a deployment that runs another | the budget is a placeholder in the words (`{budget}`), filled with the proposal's budget or the shipped 0.1% (both copies). UI test: a served budget, none served, and no placeholder left |

No rescreen: what is removed is not changed.

Kept: the simplify lane's soft limit (the hundred-and-twenty-first), the branch's size.

Live, a53df9159 (passes 161-162: the repair route's label, an unread choice carried only where it is read): own load
simplified - 24 fillets, under the marked supports and loads less than 0.001% (limit 0.10%), the check 101 s, the
staging proof 2.2 s; the three progress lines on the page; marks: stale 409, ok 200; unticked: succeeded, no
simplification section; ticked: succeeded, 24 fillets at 0.003% under the standard load.

## 2026-12-06 - a hundred-and-sixty-fourth review: no marking buttons without a face map

| # | defect | fix |
|---|---|---|
| 1 | (important) the box's "Mark where it's held/loaded" buttons were drawn whatever the check kept: a part with no face map (none kept, or not yet - the stage opens while the part is still being named) showed buttons every click of which failed, and a help sending the customer to them | the offer says whether faces can be marked (`simplify_can_mark`, from the face map's token where the box is offered - `_can_mark`; a store that fails to read leaves them offered); without a map the buttons, their intro and hint are hidden and the help drops "the supports and loads you mark below", as on a chat card. The stage's poll follows it (`followSimplifyChoice`): a map that lands brings the buttons back, one gone ends a marking under way |
| 2 | (nit) a "late" refusal with no out-of-time count - the trim's clock can run out before any feature is tried - fell to the generic "could not be removed safely" | the result's late branch is keyed on the refusal too, naming the removal's limit; `REFUSAL_WORDS["late"]` for one without its limit |

Kept: switching the deployment's simplification off after a tick drops the tick silently (the hundred-and-forty-sixth).

No rescreen: what is removed is not changed.

## 2026-12-06 - a hundred-and-sixty-fifth review: the stage's follow tested where it runs

No defect. Nits taken: the new UI test followed a detached form, so the stage's own update line - the fix for a map
that lands after the stage opened - could be deleted with every test passing; a stage test now opens it without a map
and polls one in (it fails with that line removed). Kept: the extra face-map read while a part waiting on its shell
check is polled (one a minute per session, as `_has_face_map` already reads for confirmed marks); the endpoint's wiring
checked by its source (as the face map's other checks are).

## 2026-12-07 - a hundred-and-sixty-sixth review (passes 161-165 together): one wording for a late refusal

| # | defect | fix |
|---|---|---|
| 1 | (nit) `REFUSAL_WORDS["late"]` could never be said - the widened late branch takes every late refusal first - and its "within its time limit" had no clear "its" | the late branch says it when no limit was recorded ("within the removal's time limit"); one recorded is still named |

No rescreen: what is removed is not changed.

## 2026-12-07 - a hundred-and-sixty-seventh review (the worker's path, fresh): a measured feature is the volume

| # | defect | fix |
|---|---|---|
| 1 | (nit, reproduced) the volume cap's trim, when nothing fit, was called "late" whenever the clock had passed by its end - a part whose every feature was measured and each alone over the cap, measured one at a time past the 60 s slice, was told the removal ran out of time, its rows `not_verified` | the trim says why it kept nothing (`why_none`): "late" only for a feature the clock left unmeasured, counted as such; the rows keep the cap's reason |

Kept: a corner refusal whose causes are mixed with a kernel failure names one of them (rare; the part is meshed as
uploaded either way, and the result says so).

No rescreen: what is removed is not changed.

Live, bbd151f98 (passes 164-165: no marking buttons without a face map): own load simplified - 24 fillets under the
marked supports and loads, less than 0.001% (limit 0.10%), the check 136 s, staging 3.3 s; the buttons shown on a part
with its map and the picks made; the three progress lines; marks: stale 409, ok 200; unticked: succeeded, no section;
ticked: succeeded, 24 fillets at 0.003% under the standard load (check 38 s).

## 2026-12-07 - a 487-part breadth screen, and a removal call that never ran past its clock

A colleague's complex_cad set (487 STEP parts: ABC/Onshape, FreeCAD, KiCad, NIST, SO-ARM and others; kept off the
repo, the ABC licence is internal testing only) run through `simplify_step_file` at 9839cb097 on the bench, four
slots each pinned to two physical cores (the e2-standard-4 worker), product settings. Also main's snappy wall bill
(analysis + wall_price) before and after each simplification.

| outcome | parts |
|---|---|
| simplified | 34 (7%): check mesh -8% median, -36% to -55% at best; 155 blends, 66 holes |
| too large for the check (500k tets) | 134 (28%) |
| nothing removable | 107 (22%) |
| the check's 120 s clock ran out | 79 (16%) - 21 of them would have cut the check mesh by 20% or more |
| the removal's 60 s clock | 37 (8%) |
| nothing within the budget | 38 (8%) |
| the kernel removed nothing | 24 (5%) |
| killed by the screen at 20 min | 9 |

**The defect: a removal kernel call ran on past its clock.** The removal's clock only stopped new calls: on 41 parts
one `BRepAlgoAPI_Defeaturing` call ran past 60 s - 28 past 2 min, 17 past 5, 7 past 10, and the 9 killed past 20
(two probed: stuck in `verify.defeature` from `remove_features`). In the worker that is the attempt's whole 600 s spent
and its thread left holding a core - about 3% of parts - for a refusal. Fix: each removal call runs in a pooled child
(`verify.defeature_in_child`, kind `defeature` in ChildPool: the part out and back as BREP, as every job of the module)
killed `REMOVE_GRACE_S` (15 s) past the removal's clock; a stopped call leaves its features late, the refusal and its
words unchanged. The grace: the one simplified part whose removal overran 60 s took 64.8 s. Bench, the four worst
(18 to over 20 min before): 77-83 s each, refused late, as before. A kernel crash in the call now fails the call, not
the worker. The check's own Booleans (pieces, the bound's groups, the package) stay in-process, bounded by the
attempt's clock.

**CFD: the FEA simplification does nothing for snappy** - main's wall estimate moved +0.2% median on the 34. The
feature-edge band is 54% of the wall median, and on 435 of 478 parts main's +2 cap already holds the edge level below
what min_feature asks. One edge level less: -44% wall median (estimate). Real snappyHexMesh on main's own written cases
(8 parts): -22% to -40% cells; filling small holes -2% to -45% (only where they set the level). Flow checks
(cfd_harness, laminar Re 500, edge s+2 vs s+1, 6 parts): cells -8% to -55%, drag and pressure drop -0.1% to -0.5%
against a 0.03-0.23% mesh-noise floor (a small consistent low bias). Turbulent (k-omega SST, same parts, 2000 iterations): inconclusive - no case
converged, no prism layers, and the two largest timed out at 3 h on the finer level; noise floors 1.6-9.5% (Ahmed body
-45% cells, drag +0.54% against a 1.6% floor; hpr2 pressure drop +11.1% against 9.5%). So one edge level less is not
proposed as a default until it is run on the customer's own turbulent case (their dicts, layers, converged).

Kept: the check's clock is the next limit (79 parts, the costliest originals: the bound must solve the original, then
keeps back 1.5 of that solve for the package); the check's mesh is no proxy for the delivered one (PVC elbow -9% in the
check, +0.1% delivered; tee_dn50 +2%, -12%), so no "no gain" gate is built on it.

Live breadth (10 parts, ticked against unticked, delivered elements): SK08 -34%, heat sink -16%, KFL08 -15%, tee_dn50
-12%, tee_reducing -10%, PVC elbow +0.1% (said "to make the mesh smaller"); refused: holeplate_r2 and nist_ctc_05 (the
check's clock), lbracket_a (budget), Nema-17 bracket (corners). A spot preemption mid-run (nist_ctc_05) was re-run by
main's reaper 35 min later.

Live, f02f94258 (the removal bounded): own load simplified - 24 fillets under the marked supports and loads, less than
0.001% (check 101 s, staging 2.2 s); the three progress lines; marks: stale 409, ok 200; unticked: succeeded; ticked:
24 fillets at 0.003% (check 31 s). The heat block whose removal ran past 20 min on the bench: removal stopped at 75.1 s,
the simplification 81.7 s, meshed as uploaded. Its sentence read "within its 60 s limit" - no clear "its"; now "within
the 60 s removal limit", as the corner sentence and the refusals say.

Bench, every part whose removal overran or hung in the screen (50), again with the bound: the simplification 409 min
in all before, 71 after; the longest 215 s (over 20 min before); none lost - the one simplified stayed simplified
(149 s to 122 s) and one more simplified (its removal 55 s, inside the clock this time); the 9 killed refused.
Live 28da7809c: the heat block "could not be removed within the 60 s removal limit", removal 75.1 s.

Bench, the 79 parts refused for the check's clock, again with the clock at 240 s (an experiment; the product stays at
120 s): 12 simplified, 67 refused - 46 still out of time at 240 s, 16 accepted no removed feature, 5 other. Check-mesh
change of the 12: -54%, -26%, -19%, -17%, then -8% to +4%; their checks took 71-236 s (median 152 s). So doubling the
clock buys a worthwhile saving on 4 of 79 (1% of the corpus) for up to 2 more minutes per attempt; the check's clock
is not the lever. What holds these parts is the bound itself (the whole original solved, then 1.5 of that kept back
for the package), and the 134 too large to check refuse for the same reason. Kept for the owner: the check's rigour on
large parts (a coarser bound solve, or a cheaper bound for large originals), not its clock.

## 2026-12-08 - where the simplification stops generalising, a chamfer recogniser, and a removal held to what it can move

**The 487-part screen as a funnel.** 18,745 features recognised, 222 kept (1.2%): never eligible as inside fillets
6,037 (32% - over half the fillets found), as slot ends or holes over the size limit 942 (5%); near the standard load's
held and loaded ends 3,968 (21%); over the 24-feature cap 3,211 (17%); removal failed or ran out of time 1,047 (6%); not
verified - the check's clock or the part's size - 3,065 (16%); rejected on measurement 128 (1%). The recogniser knew
three kinds (holes, fillets, slot ends): no chamfers, steps, bosses, pockets, text, threads or slivers. On the 34 parts
that simplified, main's snappy wall estimate moved +0.2% median: what the FEA check removes is not what CFD pays for.

**Chamfers (recognise.py).** A narrow flat or conical strip (under 3% of the diagonal wide) whose two long sides each
meet a neighbour at a bevel (10-80 degrees), the same way on both: convex (an outside edge cut off) or concave (an inside
corner filled). Not a chamfer: a strip whose long-side neighbour is itself such a strip (a hexagonal bar's flats), and a
sloped step (convex at the top, concave at the foot). A seed is 2.5x as long as wide with its long sides holding 70% of
its edges; it grows over touching strips of its kind and over the small corner patches where three chamfers meet
(left out, the kernel squared a chamfered block's edges and left its corners cut: 10.7 mm3 short of 80,000). Its size
is its width; an inside chamfer is `inside_corner`, as an inside fillet; an outside one adds material when removed.
Built shapes: a block's chamfered edges (one run of 20 faces, removed to the block exactly), a shaft's conical end
chamfers, an L's inside chamfer (concave, never offered), a hexagonal bar and a step (nothing). Corpus: 854 outside and
244 inside chamfers on 127 of 487 parts; recognition 0.09 s median per part (1.9 s worst).

**A removal held to what it can move (simplify.remove_features `bounds`, material_bound).** The kernel called 25
chamfer removals done that took material AWAY: abc_00015106_002's three-face conical chamfer cut 448 mm3 (2.2% of the
part; a free-form neighbour extended the wrong way), abc_00012095_002's 0.35 mm chamfer 2.05 mm3 where it can give back
at most 0.13. The check would refuse such a package, after spending its clock on it. Now each removal is held to its
kind: a hole or an outside fillet or chamfer only adds material, an inside fillet only takes it away (to 1e-6 of the
part, the kernel's noise), and an outside chamfer adds at most 0.5 x width x area (the 45-degree prism, w x area / 4,
twice over). Outside that, together the set is tried one at a time; alone the feature stays, its row saying why. On the
127 chamfered parts: 663 of 818 chamfers removed; refused by the bound 25 (15 the wrong way, 10 over what they hold - up
to 862 mm3); the kernel left 91 in place, 35 unchanged, 4 invalid.

**The pipeline with chamfers, the 127 chamfered parts (bench, CHECK_S 120):** 16 simplified against 5 before; 18
chamfers kept on 12 parts, 6 of them parts with no removable feature before. Check mesh -13% (nist_ctc_01) to +2%, most
within 1%; main's snappy wall estimate -0% to -2.5%. Where the chamfers go: 333 near the standard load's ends, 278 not
verified, 179 inside, 121 over the cap. Two parts lost their simplification on the same holes and fillets as before
(abc_00011498_014, fc_LinearSlide_MGN15x_Block): the whole-part package read 0.103% and -0.147% where it had read up
to 17x less - the chamfers changed the driver's shape, so its mesh; the whole-part package's jitter near the budget is
the existing check's, not the chamfers'. Three parts near the 120 s clock simplified this run without a chamfer
(nist_ctc_05 among them): the clock's edge moves run to run.

## 2026-12-08 - option 1 (a coarser check mesh) measured against references: not shipped; and a load that strains nothing

**References.** Every package the 1.0, 1.5 and 2.0 screens delivered (35, 57, 54) was solved again with no clock, the
trimmed original beside the trimmed package, at the product's mesh size x 1.0 and x 0.8 (bench, 3 at a time, 8 solver
threads each). The two reference meshes agree to 0.013% median, 0.126% at the 90th percentile, so a package over the
0.1% budget on both is over it, and one over on one only is the reference's own noise.

| screen | delivered | over 0.1% at x0.8 | over on both references |
|---|---|---|---|
| 1.0 (today) | 35 | 3 | 1 (abc_00017571_016: -0.140%, -0.090%) |
| 1.5 | 56 read | 8 | 5 (one of them -146%: below) |
| 2.0 | 54 | 5 | 3 |

**Verdict: option 1 stays out.** It simplifies 18 (1.5) or 22 (2.0) more parts, but delivers three to five times the
real overruns, flips verdicts on the parts the 1.0 screen already judged (9 and 4 at 1.5, 6 and 5 at 2.0), and its
larger parts run the check's in-process Booleans past the clock (abc_00017797_003 1066 s, abc_00012734_000 372 s), which
nothing can interrupt. Revisit only once the check's own cuts run in a bounded child, as the removals do.

**A load that strains nothing (verify._unstrained, DRIVER_ENERGY_FLOOR).** abc_00013845_009 delivered at 1.5 read
-146% and +100% in the references. It is two solids; the standard load holds one and moves the other, which translates
as a rigid body: the driver's strain energy was -2.5e-11 (roundoff, below zero), the bound's ratio of two such numbers
said +41%, the clusters said 0, and the check accepted two blends with "spent 0". A reaction check existed, but only for
an exactly zero reaction. Now the driver is refused when its energy is not above 1e-12 of E x delta^2 x L (a square bar
300 times longer than thick stores 1.5e-11 of it). Across the 194 parts any screen solved a driver for, the ratio is
either at or below 1e-15 (18 parts, 9%) or at least 1e-9: six empty decades either side of the floor. The other 17
were refused already, after their whole check clock; they now abstain after the driver solve, and the customer reads that
the test load does not pass through the part. On the bench the new code refuses abc_00013845_009 (-8e-16 of its scale)
and solves abc_00013626_001 and abc_00000113_005 as before.

## 2026-12-08 - every whole-part Boolean of the check in a child its clock can stop

The removal's kernel calls went into killable children on 7 Dec. The check still made its whole-part Booleans in the
worker's own process, where nothing can stop them, and three of them ran far past any clock on the bench:

| call | part | in the worker's process |
|---|---|---|
| the load case's end trim, before any removal (too_large_to_check) | abc_00016055_000 | 15 minutes, then "too large" (1081-1090 s per attempt) |
| the bound's one-signed test (_contained: part against package) | abc_00012734_000 at 2x mesh | 5.5 minutes, check 447 s against 120 |
| each feature's region cut (_cut_pieces) | abc_00017797_003 at 1.5x mesh | check 1066 s against 240 |

Now each is a job in a pooled child (verify: TRIM, CONTAIN, CUT; the bound's group removals and the package's removal
use DEFEATURE, as the removal does), given what is left of the clock and killed at its end. The end trim before any
removal runs in the removal's children with at most TRIM_TIMEOUT_S (60 s, a hang-catcher, inside the attempt's
deadline); one that does not finish refuses the part ("check_trim": the check could not prepare the part for its test
load in time). The part goes to a child once per check as BREP; the cut child keeps it between cuts. A child's piece is
the in-process piece to 1e-16 of its volume, with the same faces and tets (nist_ctc_01, abc_00000179_009, every feature).

**Bench, the 127 chamfered parts, old and new code run at once on one machine (two rounds):** the same outcome and
accepted set on 126 and 122 parts; simplified 10/11 old against 11/10 new; check seconds median +0.0 and +0.1. The parts
that move are the clock's and the whole-part package's edge cases, both ways (abc_00016029_003 changes every round); old
against itself moved 1, new against itself 5 (the trims now made on a BREP copy order the meshes a little differently).
abc_00016055_000 is refused in 65 s, abc_00012734_000 at 2x stops at 118 s, and the longest attempt of the 127 is 178 s
where it was 1090 s.

The bench came back from its stop on a host about 1.2x slower (driver meshing, solving, the removal and main's CFD
wall estimate alike): a first comparison against the 6 Dec rows lost 6 simplifications that, run old and new side by
side, both codes lost. A comparison across machines is not one.

## 2026-12-08 - where the check's clock goes, the original measured once, and the solver stopped at 1e-7

**Stage profile (bench, 461 corpus parts that mesh, each stage of the check timed in process).** The whole-part solves
are most of the check: the original's solve alone is about 74% of the driver's time, and assembly plus the multigrid
setup is a near-fixed 15-26 s per 200-470k tets. Of the in-process steps, one was redundant: the size gate
(too_large_to_check) trimmed the original and measured its wall, and the check then did both again inside its clock. The
second wall measurement took 1.0 s median, over 5 s on 24 parts and 19 s at worst; the second trim took up to 10 s.

**The original measured once (verify.Prepared).** `verify.prepare` trims the original and measures its wall and mesh
size once, before any removal. The size gate and the check both read it, and the original's mesh count is computed on
first use and kept. A check handed a prepared original neither trims nor measures it again; one that is not handed one
behaves as before. The tests count the trims (2 without, 1 with) and make a second wall measurement raise, and the
reused run gives the same mesh size, wall, accepted set and estimates.

**CG stops at 1e-7 (was 1e-9).** The check reads relative energy changes near 1e-4, and CG's energy error goes as the
square of its residual. On two corpus originals (182k and 220k tets, the driver's load), 1e-7 moves the energy 4.6e-9 and
4.7e-9 against 1e-9, under this solver's own agreement with CalculiX (3e-8 to 6e-8). It takes 26 and 29 iterations
against 58 and 45, and the solve is 37% and 25% shorter. 1e-6 moved the energy 1.2e-6 and 2.4e-7, too near the readings
to keep. The reactions the check reads (non-zero tests, and the cut mismatch against 10%) are far coarser than either
tolerance. A unit test holds the shipped tolerance to under 1e-7 relative energy against a tight solve, with fewer
iterations.

**Bench A/B (114 parts, old and new code run at once on one machine).**

| | old | new |
|---|---|---|
| simplified | 31 | 32 |
| same outcome and accepted set | 111 of 114 | |
| driver solve, median (70 pairs) | 32.5 s | 25.1 s (new/old 0.83) |
| original's solve, median (52 pairs) | 31.4 s | 24.7 s (new/old 0.83) |
| check, the 30 parts both simplified, median | 59.5 s | 51.5 s (new/old 0.88) |
| check, the 74 refused on the clock, median | 117.9 s | 117.8 s |

Across the corpus the solves are 17% shorter, not the 25-37% of the two parts the tolerance was chosen on: assembly and
the multigrid setup, which the tolerance does not touch, are a larger share of a smaller mesh. The driver meshes are
identical on all 85 that report one. On the 30 parts both codes simplified with the same set, the package's measured
change moved by at most 1.4e-8 on 29 and by 3.0e-7 on abc_00018575_000 (-0.019900% to -0.019930%), against a budget of
1e-3 read with a margin of 0.8. The three flips are the clock's edge: abc_00016029_003 (refused at 61.6 s, then
simplified at 102.2 s; it changes every round, 8 Dec) and abc_00019465_000 gained, abc_00016461_001 lost at 118 s.

**Live, dev-raymond at 93324f8 (nist_ctc_05, the same words, unticked then ticked).** Both runs succeeded. The ticked run
did what the 8 Dec run did: 22 features tried, refused on the 120 s clock, the same meshes (driver 119,465 tets,
original 170,451). Its solves read 18.4 s and 39.1 s against 19.1 s and 32.3 s on 8 Dec. One pair on a shared
four-core worker does not resolve a 17% change, and the original's solve, beside the driver, moved 7 s the other way.
The console asked "CFD or FEA?" on both runs, as it did on 8 Dec (the run's chat history): the purpose reader
(application/purpose_map) counts "fluid" in "no fluid" as a flow cue, and with the FEA cues that makes the words read
"both". It is unchanged since 30 Nov and outside simplification. The driver rebuilt after the reboot did not answer it at
first, so that pair never started; it now answers FEA.

## 2026-12-11 - the test load reaches only what is joined to both its ends

**Where the 74 clock refusals went.** Of the 70 the 114-part A/B refused on the clock with the new solver tolerance, 30
never had a driver: its solve did not finish. Run to the end on the bench (the product's path up to the check, then the
driver in-process with 900 s): 11 went to CalculiX after conjugate gradients stalled at a residual of 1e-1 to 1e-4 in
2000 iterations, and CalculiX took 170-870 s each; 5 more were too large for CalculiX and ran CG past 900 s. 18 of 19
of them are assemblies of 2 to 40 solids, meshed as as many disconnected pieces, most joined to one end of the test
load or to neither. Such a piece only moves rigidly, so the stiffness is singular and the multigrid's coarse direct solve
breaks on it. The other one (abc_00013215_002, one solid, 546 tets under a tenth of the regular shape's quality) is
conditioning; 9 are meshes of 300-500k tets the clock cannot hold.

**The same fact accepted removals untested.** A feature on a solid the test load does not reach reads zero in every
measurement - the driver's field there is a rigid shift, and the solid is in neither energy of the bound. Run through
the real check, the 32 parts the A/B simplified: on abc_00016029_003 (six solids, one joined to both ends) all four
accepted holes sat on solids the driver never strained; on abc_00010257_000 the one accepted hole touches an unreached
solid. The other 28 that could be read were single solids or had their accepted features on the joined solid.

**The rule.** The standard load tests only material on a path from its held end to its moved end:

- `verify.solve` leaves out every piece of the mesh whose prescribed values a rigid shift meets exactly - direction by
  direction one value, or none (`rigid_pieces`). Exactly: such a piece holds no energy and no reaction. Its nodes read
  no displacement and are returned as "unsolved". The test that splits four boxes (held and moved, held, moved, neither)
  reads the joined box's energy and reaction alone to 1e-9, by CG.
- The driver refuses before any solve when no piece holds both the held and the moved nodes
  (`joined_through_material`; "the held and moved faces are not joined through material"). Another mesher mode is not
  tried: it joins nothing.
- The driver's field carries the unsolved nodes' coordinates. A feature with one inside its box widened by 2h is not
  judged: not verified, "the test load does not reach it", kept - in the bound (which holds for every subset, so the
  reached features keep it) and in the pieces (no piece is cut for it). When no feature is reached the check abstains.

**Bench, 114 parts, old (e1b3c6f) and new at once on one machine.** 111 of 113 the same outcome and accepted set;
simplified 31 old, 29 new: the two flips are abc_00010257_000 and abc_00016029_003, both refusing what the load did not
reach. Every one of the 93 comparable driver meshes is identical. The 114th, abc_00000065_006, dumped core on the new side;
run twice again with the new code it simplified both times with the old code's two blends and change (-5.6027e-05). On the 30 driver failures: 18 now refuse in 5-30 s
("not joined") where they took 118 s - their check median 117.9 s to 19.0 s, 3538 s to 1561 s in all, about 100 s off
each such customer run with the same answer; abc_00017570_015 and abc_00019415_015 (one solid joined to both ends)
now solve their driver by CG in 43 s and 32 s and refuse on their unreached features and the clock; 10 still reach the
clock (the meshes above, abc_00013215_002, and abc_00000118_010, whose curved-mesh optimisation runs it out). Check
seconds over all 113: mean -19.6.

Two tests read every job the runner saw where they meant the driver's, and a region cut beside a failing driver could
land in the list; they count the driver's jobs now.

Nothing here makes an assembly simplify: each solid would need its own test load. That is the next lever for these 18
parts (16% of this corpus), and it is a design question, not a fix.

**Live, dev-raymond at f34592794.** nist_ctc_05 ticked: the 8 Dec answer (22 features tried, the 120 s clock, driver
119,465 and original 170,451 tets). abc_00013845_009 ticked (two solids the load does not join): refused in a 6.3 s
check, simplify 10.1 s in all, where it held the run for the clock. It told the customer "the check's own simulation of
the part failed": the table of reasons (pipeline/simplify_result.ABSTAINED_BY_WHY) knew the energy floor's words for this
and not the mesh's. Both now say the load does not pass through the part, and a check whose every feature is unreached
says so, where it fell to "too large".

## 2026-12-11 - an assembly is checked solid by solid

**The design.** The standard test load strains only material joined to both its ends, and the solids of an assembly are
not joined through material: one load across the whole part tests one solid at most. So a part of several solids under
the standard load (never the customer's own: their supports and loads are kept as given) is checked as its solids
(`verify.verify_by_solid`):

- each solid is its own part: trimmed 3% in from its own ends along its own longest axis, held at one and moved at the
  other along its own second-longest (`load_case` of its own box), meshed at its own size (its own diagonal and wall);
- a feature is chosen against its own solid's ends (`eligible(load_of=...)`): one that would carry or crowd that solid's
  load stays, wherever it sits in the whole part; a feature on no single solid is never removed (`across_solids`);
- each solid with a removed feature is trimmed (in the kernel child, the trims sharing the one `TRIM_TIMEOUT_S`),
  prepared and gated on its own size; one that cannot be keeps its features, and the part is refused only when none can;
- after the removal each solid is found again in the simplified part by the faces no removal touched (the nearest box
  breaking a tie); another count of solids, or two solids taking one, judges nothing (`SOLIDS_CHANGED`);
- each solid runs `verify_package` against its OWN budget - the 0.1% is of that solid's stiffness answer, never diluted
  by a stiffer neighbour's energy, which one shared load would do - on a share of the check's clock by its original mesh,
  rolled on when a solid finishes early. The part's verdict is each feature's own; its budget figures are the solid that
  spent most of its own, and the summary says so.

**Bench, 114 parts, 09f78ae and this at once on one machine.** 103 the same outcome and accepted set; simplified 35 old,
42 new. Nine assemblies now simplify, keeping 1 to 13 features each (abc_00013893_002: 13 over four solids, each within
its own budget at 0.015-0.030%; abc_00016029_003: one hole on each of four small solids, the four the old load never
reached; abc_00018528_000 and abc_00018574_000, which the whole-part check ran out the clock on, in 55 s and 104 s).
Two went the other way. abc_00016879_000 is one solid - the same code path - and its package solve met the clock at
118 s where the old side finished at 100 s. abc_00019370_000 is two solids: the whole part's load bent its first solid
along z and the bound read its three blends at 0.0003%; under the solid's own load it bends along y, and its pieces read
the same blends at 0.16-0.51%, over the screen. The stricter answer stands: each is the standard load applied to that
solid, and a removal that matters to one direction of bending is not one to make on the other's word. Four assemblies
whose every feature sits at its own solid's ends now refuse in about a second ("no candidate feature may be removed")
where they spent 8-118 s; the check's seconds over all 114: median +0.0, mean +5.6. No crash on either side.

**Live, dev-raymond at 0cf27276.** abc_00014654_002 (three solids; the whole-part check refused it, "not joined") ticked:
removed 2 holes, the check 27 s, simplify 32.1 s, as the bench kept them. It told the customer "the stiffness changes by
0.041%" under "a standard test load", which for an assembly is the solid that changed most under its own; the sentence
now says each solid was checked under its own load and the figure is the most-changed one's, against the limit for each.

## 2026-12-11 - how long the check needs: the clock to 300 s

**The run.** Every part of the A/B above whose check the 120 s clock stopped, or that finished within 20 s of it (55),
was run again with this branch and a 600 s check clock (1200 s attempt), eight at once on the bench as in the A/B.

**What more time keeps.** 20 of the 55 keep features at 600 s, against 6 at 120 s. The clock decides how many features
are judged, never how strictly: each is judged as before, and one not reached stays in the part. By the check's
seconds when each finished: 4 by 120, 8 by 180, 10 by 240, 13 by 300, 16 by 400, 20 by 600. The large gains come by 300 s:
nist_ctc_05 keeps 14 features at 201 s where it kept 4, its CFD refinement 9 levels down to 7 (smallest feature 0.65 mm
to 2.62 mm) and the check's mesh 37% smaller; abc_00016879_000, 28% smaller, at 273 s; cs_00001969, 7 levels to 6, at
227 s. Of those past 300 s, nist_stc_06 (18% smaller) and abc_00015606_000 (19%) gain on the FEA mesh and little for CFD,
and the rest save under 10% either way.

**What it costs.** 35 of the 55 still refuse at 600 s, 32 of them having measured and accepted nothing, and they waited a
median 279 s (mean 336 s) to say so. A refusal costs up to the clock.

**Decided (the owner leaves the clock to judgement, weighing a meaningful simplification against the wait).**
`CAD_SIMPLIFY_CHECK_S` 120 -> 300 s, and `CAD_SIMPLIFY_CHECK_MARKED_S` 240 -> 360 s so the customer's own load keeps the
longer clock. The attempt's 600 s holds both: the removal's 60 + 15 s, the trims' 60 s and a 300 s check fit inside its
505 s before the staging reserve. Against a 350M-cell CFD run, a few minutes of checking is small; a refusal now costs up
to five.

**Two findings for later.** The CFD estimate got worse on two kept parts: abc_00011120_055's smallest feature went from
0.76 mm to 0.22 mm (refinement 5 to 7 levels) and abc_00010308_000 went from 5 to 6 levels. A removal can leave a
smaller feature than it took away, and nothing yet refuses one that does. And most of the long refusals end with nothing
accepted: a check that could tell early that no feature will pass would give the time back.

**A piece that holds its whole solid.** abc_00018111_001 (40 solids) refused all 24 features "no cut faces": each
feature's region was larger than its small solid, so the piece had no cut plane, only the solid's two trimmed ends. Driven
there it is the driver's own problem, solved with and without the feature, and the piece job now does that; only a
piece with neither a cut nor a trimmed end is refused. On the bench all 24 are now measured: 6 over the screen, 18 not
finished on the clock's share each of its small solids gets; nothing kept. abc_00013893_002 and abc_00016029_003 keep
the same 13 and 4.

**Live, dev-raymond at a90c7b5f (main merged in).** nist_ctc_05 ticked under the 300 s clock: removed 12 holes and 2
fillets, the stiffness answer moving 0.059% against 0.10%, in a 213.5 s check (driver 119,465 tets, its solve 23.7 s;
the original's 170,451 beside it, 32.0 s), simplify 222.7 s in all. Every live run of it before refused on the 120 s
clock with nothing removed. The bench's 600 s run kept the same 14.

**The two "smaller feature" parts were not a removal's doing.** abc_00011120_055 rebuilt locally with the same five
removals and read by cad/analysis.analyze_surface on cad_tessellate's surface reproduces the bench's 0.758 -> 0.217 mm.
Its feature size (the 1%-of-area triangle scale) is 0.758 and 0.782 mm; what moved is the facing-surface gap, 0.124 mm
before and 0.217 mm after, every one of them on the one plane z = 13.0 mm in both. The analysis trusts a gap only
between 0.25x and 4x the feature size (0.196-3.1 mm here): 0.124 mm fell under that and was ignored, and the removal,
which left the thinnest gap thicker, brought it inside. abc_00010308_000 moved 2.165 -> 2.073 mm, across a level's edge.
No guard is added to simplification. The gate itself - a thinner gap ignored, a thicker one forcing refinement - is
cad/analysis's, outside this branch.

**A copy is checked once.** abc_00018111_001's 24 features sit one each on 24 identical solids, and checked one by one
each solid had a 24th of the clock: 18 ran out. A solid that is another moved without turning - the same load case
shifted, every face of the original and of the simplified solid matched by kind, area and its centroid moved alike, and
each removed feature one of the other's of its kind and size, moved alike - meets the same test load and gets the same
answer, so it takes the other's verdicts (`verify._moved_copy`). A turned copy meets the standard load along other axes
of its own and is checked itself; so is a copy with its features elsewhere. Bench, the 34 multi-solid parts, 36f8b3c
and this at once: every outcome and accepted set the same. abc_00018111_001: 22 of its 24 solids copies, the check
264.6 s -> 26.3 s, and all 24 features measured (each over the screen) where 18 ran out the clock; abc_00016029_003:
2 copies, the same 4 kept, 37.3 s -> 29.9 s. abc_00012002_008 dumped core on the new side: the two sides wrote and read
one simplified STEP in the shared output folder at once ("unexpected end of file"), which is likely what dumped
abc_00000065_006's core in the reach A/B too. Run twice alone it kept the old side's one blend both times. The A/B
scripts now want an output folder per side.

**A whole part too large to solve is unread, not over the budget.** In the 600 s clock run, 8 of the 55 measured every
feature and then refused the package on one thing: the original, solved whole for the package, meshed past the
500k tets the check solves ("the original did not solve: 627k tets is more than this check solves"). Its estimate had
passed the gate, which allows 1.5x: nist_ftc_06's 231k read 567k, abc_00015612_004's 410k 627k. That is no reading at
all, and the package treated it as a refusal, so the clusters - the local measure of the same package - were never
read. It is now `unread`, as a reading against its sign is `noise`: the clusters decide alone, and when they cannot be
measured nothing is kept, as before (`verify._unread_whole`). Bench, those 8, 2479fd0 and this at once, each side its
own output folder: abc_00013691_000 keeps 1 feature (the clusters -0.031%) and nist_ftc_06_e2 2 (-0.028%), both refused
before; abc_00015983_000 reached its clusters and they ran out the clock; the other five stop on the 300 s clock first,
the same on both sides to the second. Nothing else moved.

**Live, dev-raymond at 2479fd03.** abc_00016029_003 (six solids, two of them copies) ticked: removed 4 holes, the solid
that moved most 0.069% against 0.10% for each, a 32.3 s check, simplify 39.7 s - the bench's 4.

**Live, dev-raymond at 5206be37.** nist_ftc_06_e2 ticked: refused, "could not finish within its 300 s limit", after a
158.2 s check. Not a short clock: the live worker meshed its 326k-tet driver in 31 s and solved it in 71.4 s, and the
pieces start only while 2.5x the driver's time is left for the package's whole-part solves (PACKAGE_RESERVE_DRIVERS), so
none of its 13 features started. The bench (about 1.6x faster on this part) kept 2 in 182 s. Its package reserve is
spent on an original that meshes past what the check solves (567k), which the reserve cannot know from the 231k
estimate.

**Where the branch stands (5206be3, its shipped settings, the 114 parts, eight at once on the bench).** 54 simplified,
where 09f78ae this morning simplified 35: 20 gained (the assemblies solid by solid, the 300 s clock, the copies, an
unread whole part), 1 lost (abc_00019370_000, refused under its solid's own load, above). The 60 refusals: 28 accepted
no feature within the budget, 18 could not finish on the clock, 5 removal clock, 5 no candidate (every feature at its
solid's ends), 2 the kernel removed nothing, 1 the volume cap's set not removable in time, 1 too large. The check's
seconds: median 99, mean 125, the most 298. CFD refinement on the 54: 3 a level down, 1 a level up (the gap gate,
above).

## 2026-12-12 - an assembly's removal never pushes one solid into another

**The risk.** Filling a hole adds material where the hole was. In an assembly a pin or a bolt can sit in that hole, and
filled, the hole would hold both: two solids overlapping in the delivered part, which neither mesher nor solver takes
for an assembly. The check judges each solid alone and cannot see it. Nothing refused it before this branch either; it
matters more now that assemblies simplify. Measured on the 11 multi-solid parts the branch simplifies (their kept
features rebuilt, every pair of solids met by a Boolean, before and after): no kept removal overlapped another solid.

**Not by the feature's box.** A first rule - another solid's material inside the feature's box keeps the feature - kept
4 to 12 candidates on a dozen of the 34 multi-solid parts, and among them all 8 that abc_00018574_000 keeps: the box of a
round on a hub's rim holds the shaft through the hub, while the sliver its removal fills never reaches it. A hole's box
is the hole; a round's is not.

**By the material.** `simplify.overlap_making`, in the same loop as the inside corners (`_without_new_corners`): after a
removal, each solid a feature came off is found again (verify.match_solids), what it gained (it, less its original) is
met with every other original solid whose box it reaches, and where they share material (over 1e-6 of the smaller
solid) the features of that solid whose boxes reach the shared material go back in the part ("removing it would push
material into another solid of the part"), the rest removed again, until nothing is shared. The rebuild of only the
accepted features is checked the same way and refuses if it shares any. When every removal shares, the part is refused
with `overlap`, said as such. Tests: a pin in one of two holes under a stacked plate (the pinned hole stays, the other
goes: the plate touching the box shares nothing), a hub's round round its shaft (removed), a part whose one removal
pins (refused, the check never run).

**Bench, the 34 multi-solid parts, 5206be3 and this at once.** 33 the same outcome and accepted set. It put back two
holes that a pin sits in, abc_00012141_000's hole9 and abc_00012119_026's hole5 - both measured and rejected by the
check before, so nothing overlapping was ever delivered, but by chance. With hole5 back, abc_00012119_026's third solid
is checked on its other feature alone and keeps it: 2 kept where 1 was. The removal's seconds: median +0.0, the most +0.1.

**Live, dev-raymond at 2cb92179.** abc_00012119_026 ticked: removed 1 hole and 1 chamfer (chamfer28 and hole2 - the
bench's two; hole5, the pinned one, put back), the solid that moved most 0.043% against 0.10% for each, a 30.3 s
check, simplify 42.5 s.

## 2026-12-12 - an original too large to solve leaves its reserve to the pieces

**The waste.** The pieces start only while the package's whole-part solves are left their time (2.5 driver solves,
PACKAGE_RESERVE_DRIVERS). On 8 of the 114 parts the bound has by then meshed the original past what the check solves
(TOO_MANY_TETS: nist_ftc_06's 231k estimate read 567k), and the package would mesh the same original again only to be
`unread` (`verify._unread_whole`, 11 Dec): the reserve kept a clock for a reading that cannot be made. Those 8 all ended with
time on the clock - their checks 120 s to 263 s of the 300 - and pieces "out of time"; live, nist_ftc_06_e2 started
none of its 13.

**Now.** Once the bound has meshed the original too large (and once the original meshed beside the driver has, which the
bound no longer meshes again), the package takes the clusters alone without a whole-part solve, and the reserve is one
driver solve for the clusters' pieces when two features' regions overlap, none when none do (PACKAGE_RESERVE_UNREAD).
The reserve is in the driver's record (`reserve_s`). Test: the bound's original too large, with the driver at 60 s of a
120 s clock - 2.5 solves would have started no piece - the regions apart reserve 0 s and overlapping 60 s, the original
meshed once, no package solve, both holes kept by the clusters.

**Live, dev-raymond at 2b15ad8b.** nist_ftc_06_e2 ticked, refused at 5206be37 with none of its pieces started: removed 2
holes, 0.028% against 0.10% (the bench's two at 5206be3), a 196 s check on its 326k-tet driver (meshed 32.7 s, solved
69.4 s), simplify 205.7 s. The bench A/B on the 8 parts waits for the bench: its gcloud login had lapsed.

**Live at 2b15ad8b, the other parts: not enough.** nist_ftc_06_rd, the kicad terminal block, abc_00015612_004 and
abc_00012380_006 still ran out of the clock, their checks ending 210 s to 240 s with 7 to 22 features unstarted: the live
driver alone takes 137 s to 193 s there, and one driver solve kept back for the clusters still left the pieces nothing.
abc_00015983_000 (a 35 s driver) spends its clock elsewhere, before the pieces. The clusters' pieces are pieces, a tenth of
the driver's size or less, so the reserve is now sized on them (CLUSTER_RESERVE_SLACK): their cuts at the pieces' cut
seconds each, and their pieces at the largest cluster's estimated tets times the seconds per estimated tet the pieces
solved so far took - the driver's before any has - in as many rounds as the solver jobs need, 1.5x over, at most one
driver solve. The reserve, read as each piece may start, is recorded as it stood after the pieces.

**Live at 81824add.** abc_00015983_000 removed 1 fillet (0.022%), refused live before. nist_ftc_06_rd still ran out
of the clock (a 197 s check, 7 features unstarted). nist_ftc_06_e2 went the other way: every piece now measured (none out
of time) and 5 holes accepted, but "removed together they could not be measured" - the check stopping at 217 s of its
300, so not the clock: with more holes accepted their regions overlap, and a cluster whose pieces cannot be measured (this
part's pieces often fail to mesh, "PLC Error") refused the whole package. 2b15ad8 had kept 2.

**A cluster that cannot be measured holds back only its members.** The clusters act on each other only through the
driver's field (_clusters), so where they decide alone - the whole part unread or read against its sign - the rest read
the same without them: they are kept on their own clusters' reading, and the unmeasured cluster's members are not
(package_not_verified, "removed with the features beside it, it could not be measured"), the ledger's spend less theirs.
Beside a whole-part reading of every member nothing changes: a cluster out of time leaves the package unmeasured, and one
that cannot be measured leaves it to the whole part. Test: three holes, two overlapping and one apart, the whole part
too large to solve and the pair's cluster unmeasurable - the lone hole kept, the pair held back.

**Live at 81824add, the rest of the 9.** abc_00013571_004 removed 1 fillet (0.044%, a 218.5 s check) and
abc_00013283_003 1 fillet (0.036%, 207.6 s), both refused on the bench at 5206be3 with every feature out of time; with
abc_00015983_000 above, 3 of the 9 gained live. Still out of the clock: nist_ftc_06_rd, abc_00015612_004 (204 s, 8
unstarted) and abc_00012380_006 (218 s, 22 unstarted) - each a live driver of 101 s to 139 s - and the kicad terminal
block's run outlasted the driver script's 40 min poll. The ones that gained solved their drivers in 25 s to 70 s. Why the
slow-driver parts stop 80 s to 100 s before the clock with features unstarted wants the worker's log (the reserve as each
piece may start), which waits for the gcloud login.

**The clusters' reserve, for what has passed.** abc_00013691_000 live at 81824add removed 2 fillets (0.037%, the bench at
5206be3 kept 1): 4 of the 9 gained live. The three that still stopped short with features unstarted each have many
features whose regions meet (abc_00012380_006 22), and the reserve was sized on the worst-case cluster of all of them -
at its one-driver cap of 101 s to 142 s live, more than was left after the driver. The clusters are measured only among
the ACCEPTED features, so the reserve is now the time of the clusters among the features that have passed the screen so
far: nothing before any has, so the pieces start, growing as they pass (kept_back, read as each piece may start). Test:
two overlapping holes, neither passing - nothing kept back, every piece solved.

**Live at 7a7c92cd.** The three that stopped short now simplify: abc_00012380_006 1 fillet (0.002%, a 298.1 s check),
nist_ftc_06_rd 2 holes (0.029%, 198.6 s), abc_00015612_004 2 fillets (0.046%, 298.1 s). With the four above, 7 of the 9
whose original meshes past what the check solves simplify live, where the bench at 5206be3 simplified 2 and the live
worker 0. nist_ftc_06_e2 sits at the clock's edge live and has swung 2, 0, 1 and now 0 holes across the deploys: this
time 4 holes passed, every one in a cluster whose pieces could not be measured.

**A held-back cluster's members kept alone where they can be.** Of a cluster that cannot be measured, the members whose
regions meet no other kept feature's region are kept after all, smallest change first: alone, a feature's own piece is
its reading, as for any lone feature. A pair whose cluster fails keeps one of the two. Tests: the pair alone keeps one; a
lone hole and a failed pair keep the lone hole and one of the pair.

**Live at 60983130.** nist_ftc_06_e2 removed 3 holes (0.044%, a 208 s check) - its most yet, the holes of its unmeasured
clusters kept alone; abc_00013283_003 2 fillets (0.075%, 298.1 s), 1 at 81824add.

**The kicad terminal block live at 60983130: the clock, plainly.** Its driver is 495k tets, at the 500k the check
solves, and the live worker meshed and solved it in 253 s of the 300: refused, 8 features unstarted, a 298.4 s check. No
reserve frees what the driver itself spends. 8 of the 9 simplify live.

**A live regression sample at 60983130** (the bench lapsed): 6 parts the bench at 5206be3 simplified, chosen where today's
changes reach - three whose whole part read against its sign (the clusters decide alone), two with clusters, the heat
sink as a control. Each kept as many as the bench: abc_00017571_016 3 holes, abc_00018528_000 6 fillets,
abc_00019286_011 1 hole, abc_00013776_006 12 fillets, abc_00000125_000 a hole and a fillet, fc_heat_sink_19x19x5mm 24
fillets; checks 36 s to 63 s. The 114-part bench A/B is still owed.

**Two clock refusals that are not the driver (bench at 5206be3, read for the next lever).** abc_00016461_001: a 12 s
driver, 20 of 23 holes accepted, the whole part reading them together at -0.0016% - and one cluster of all 20 (their
regions meet in a chain) timed out, which leaves the package unmeasured beside a whole-part reading. That cluster's piece
spans most of the part at the pieces' finer size, so it costs more than the whole-part solve. Letting the whole part decide
alone when a cluster runs out of time would loosen the guard against a whole part that reads low (KFL08), so it waits for
the bench. abc_00016543_083: gmsh meshed its 88k-tet driver in 165 s and the original in 125 s - a mesher slowdown, not
the check.

**A review of today's changes, and what it found.** An independent read of 5269a7c..e658ac6 (verify.py and its tests)
found no crash, race or ledger error that keeps a feature on an invalid reading where the changes were meant to act - and
three behaviour changes outside it, now put back:
- *A package read against its sign with an unmeasurable cluster had lost its re-measure.* The clusters' partial reading
  replaced the noise package before `_remeasure` could run, where before the re-measure at two other sizes could keep every
  feature. The partial reading now stands at once only beside an unread whole part; beside one read against its sign it
  is taken only once the re-measure has left no reading.
- *Beside a whole-part reading, any cluster out of time refused the package*, where before the first cluster that failed
  decided (out of time: unmeasured; otherwise: the whole part alone). The fallback is the old rule again, exactly.
- *An assembly reported the package of a solid that had held a member back as the one that refused* (any `package_`
  reason), losing `check_stopped` and the "together" figure of the solid that really refused. A refusing solid is now one
  with a `package_` reason and nothing kept.
Also: the piece rates are read and written under the answers' lock, and the cut seconds are per feature actually cut.
Tests: an unmeasurable cluster beside a reading against its sign is measured again first and keeps both; when the
re-measure disagrees, one of the pair is kept on the clusters; an assembly reports the refusing solid's package.

**Live at 0e6e5729.** abc_00017571_016 3 holes (0.039%), abc_00018528_000 6 fillets (0.001%) and nist_ftc_06_e2 3 holes
(0.044%, a 223.8 s check): each as at 60983130.

**A second live regression sample at 0e6e5729: 10 parts the bench at 5206be3 simplified**, the most features and the
clusters. 9 kept exactly the bench's count: abc_00010039_000 10, abc_00012794_001 24, abc_00013893_002 13,
abc_00014204_001 16, abc_00018574_000 8, cs_00001969 8, nist_ctc_05 14, kicad_IDC_Header_2x07 14, abc_00019465_000 16.
abc_00016879_000 was refused on the clock (298.2 s, the package unmeasured): its bench check took 271.2 s of the 300 and
the live worker is slower, and it flipped at the clock's edge before (the per-solid A/B, 11 Dec) - its path here (a
whole-part reading beside one cluster) is the old rule again, so this is the clock, not the change. With the first
sample, 15 of 16 simplified parts as on the bench.

**The bench A/B, at last (the login back): 2cb9217 against 0e6e572, the 114 parts, at once, each side its own output
folder.** 49 simplified -> 58, none lost; 104 the same outcome and accepted set; the check's seconds median +0.0, mean +7.8
(the gained parts now use the clock they were refused on). Gained: the eight whose original meshes past what the check
solves (abc_00013283_003 1, abc_00013571_004 1, abc_00013691_000 3, abc_00015612_004 3, abc_00015983_000 1, the kicad
terminal block 1, nist_ftc_06_e2 3, nist_ftc_06_rd 2) and abc_00012141_000, an assembly whose solid 0 now keeps 5 of 19.
One smaller set: abc_00015606_000 6 -> 5, both sides on the clock with 13 and 14 features unmeasured and blend26 timed
out on the new side - its reserve is the old formula (only recorded now), so the clock's edge, not the change.

## 2026-12-13 - real assemblies, the recogniser measured, and a reviewer

**The baseline.** The 43 real assemblies of `unsimplified_cad` (printers, toolheads, robot arms, a valve, a pump; up to
1,259 solids) through the branch at 4db70dc: 6 of 41 simplified. 17 ran out of the 60 s removal clock, 5 the kernel
removed nothing, 4 too large to check, 4 every feature over the limit, 1 every removal overlapping, 1 crashed
(so101_arm: `Standard_NullObject` in the wall-thickness rays on a degenerate face).

**Removal by solid** (1bde50e). A removal on an assembly was a kernel call on the whole assembly, and the signatures of
all its faces were taken again around every call (cr10_printer: 32,407 faces, 8.7 s each, against 0.035 s for one
solid); and the material check measured every solid's volume twice a call (the 63-solid drone: 142 calls, 13.6 s).
Now each solid that loses a feature is defeatured alone and put back where it was (BRepTools_ReShape, location ignored:
measured, it replaces only the occurrence named - a copy sharing its geometry elsewhere, and a solid inside a placed
sub-assembly, stay as they were), its faces are found among the solids whose boxes hold them (`verify.sig_index`), and
the volume and the validity are measured on the changed solids only. A solid the kernel cannot measure for the check is
left out of it (`check_prepare`) instead of ending the part. Bench, the 43 assemblies and the 34 multi-solid parts, old
and new at once: the removal's seconds median 14.3 -> 3.0 (ender3 116.5 -> 1.9, prexz_printer 70.2 -> 1.0); 74 of 77
the same; so101 no longer crashes; abc_00011120_055 lost its package on the clock's edge (both sides 298.1 s); and
abc_00012119_026 kept 1 where it kept 2 - not the removal: both hand the check the same solid (377.646 -> 388.249),
and the driver of that 6k-element solid read 0.2908 against 0.2914 on two meshes of it, so hole2's verdict at 0.1%
sits inside the mesh's own noise. Small solids are noise-limited: worth its own guard.

**The recogniser measured** (docs/simplification/RECOGNISER-REVIEW.md). 66 candidates of 9 parts rendered (the
candidate's faces in orange, the part see-through, along the feature and oblique) and labelled by hand: on the machined
corpus parts every one is the feature it is called; on the real assemblies 9 of 42 are not (a valve's flow bore called a
hole, gear tooth roots called holes, a header's bent pins called fillets, a hinge's pin barrel called a slot end), and
16 are holes a fastener passes through - of which only the modelled ones are occupied.

**Occupancy** (always on, exact): a hole another solid holds a point of the axis of is kept (`occupied`): on the
pneumatic cylinder 11, every one right (the end caps' screw holes, the bores holding the piston). Coaxial holes through
two solids are recorded as a joint (9 on the toolhead, 63 on the quadruped frame). **Validity by the changed solids**:
8 of the 43 refused "not valid" / "not a closed solid" for solids no removal touched; a removal now may not make the
solids it changed less valid or less closed than they were.

**The reviewer** (`agents/simplify_review`, `CAD_SIMPLIFY_REVIEWER` off / shadow / live): the candidates drawn eight to a
sheet in the bounded child, the STEP read there (`cad/simplify/views`, 3.5 s for ten), shown with their facts and the
customer's words to the CRS image route, the answer forced through a `review_candidates` tool: a role (cosmetic,
functional, fastener_seat, passage, misread, unsure), keep or try, a confidence, a reason. It only ever keeps a feature.
Shadow in every personal environment on the simplification tick; `devtools/simplify/review_eval.py` scores it against
the labels when a model key is at hand.

## 2026-12-13 - fastener seats kept; a failed piece meshed again; a mesh measured with its curved mid-nodes

**Fastener seats** (owner: fastener holes are never removed; `cad/simplify/fasteners.py`, skip reason
`fastener_seat`): a counterbored hole (the recogniser reads the counterbore as a second coaxial hole, so two touching
coaxial holes a step apart are both kept), a countersunk one (a cone opening wider than its bore - the first version
also kept NIST ftc_06's two blind drilled holes by the drill point's cone, found live and fixed), a hole on one axis
with a hole of another solid, and the round at the mouth of such a hole or an occupied one (its ring's radius near the
hole's: a collar's rim round on a bored shaft shares the axis, not the radius). NIST ftc_06: 20 of its 22 holes.

**Why NIST ftc_06 then simplified nothing** (live, "could not measure the features"): with its holes kept, its three
rounds went to the check alone, and every piece failed to mesh - gmsh's Delaunay "PLC Error" on three, nodes at no
finite position on one. The driver already tried the mesher's modes in turn (`MESH_MODES`); the pieces never did. A
pair the mesher failed is now meshed again, BOTH pieces, in each other mode until one meshes them (one mode per pair
still: the two are compared only with each other). The three rounds: the frontal algorithm meshes them, accepted at
0.0013% together. CalculiX unpacked into a scratch directory (no install) ran this check on the workstation.

**A mesh measured as the solver has it**: the mesh-volume gate (0.5%, against gmsh meshing a twelfth of a region
silently) read the 10-node tets by their corners, so a curved boss read short by its facets - NIST's hole pieces 1.1%
in every mode, refused. Integrated exactly (a 5-point rule, the Jacobian of a 10-node tet being cubic), the same mesh
holds the CAD volume to 0.001%; a straight-sided mesh still reads by its facets, as it is. The holes now mesh and are
refused for what they are: their region too small to judge them (the cut's resultant moved 100%). The framework13
mainboard's blend239 ("piece mesh volume -0.96%", 13 Dec A/B) is the same gate.

**The same two on five real assemblies** (workstation, old 0c5a23670 against new, one at a time; the ones whose bench
rows were full of the volume gate): framework13_hinge_r 2 -> 6 removed, abc_00012119_026 1 -> 3, pedal_driven_pump
refused -> 2 (its whole-solid mesh had read +0.6% by corners), framework13_mainboard_case 3 -> 3 (blend239 now meshes and
is refused for its region), voron_tap_r8 refused both (the removal's 60 s); six NIST parts the same but stc_06 refused ->
1. A retry now tries the mode most likely to mesh first (another 3D algorithm after "PLC Error", "overlapping facets" or
"no tetrahedra"; straight-sided elements after anything else) - correct, though it saved little: a Delaunay failure is
fast. The hinge's 12 features on its body stay unmeasured: that solid arrives with two coincident faces back to back
(0.9 mm^2 at y = -4, a zero-width slit), valid to OpenCASCADE and unmeshable in every mode - a repair's defect, not the
check's.

## 2026-12-13 - an assembly's removal: the cap filled by what can be checked, each solid on its own share of the clock

**The cap** (24) was filled before the solids were prepared, so it went to features of solids too large to check: of
the 43 real assemblies 27 gave places so, 9 all 24 (ender3, voron_v1_printer's 1,412 turned away). It now counts only
features on solids the check can reach, each solid prepared as its first feature comes up. A solid far past the check
(its least possible trimmed volume over 2x the limit at its untrimmed wall) is called too large before its trim, so the
trims' shared minute is not spent on it (framework13_laptop's two small solids lost their trims to two such).

**That moved the wall to the removal**: 24 features reached it and 9 assemblies ran out of its 60 s. Where it went,
on low_cost_robot_follower: 3.3 s of kernel calls, 55 s of `overlap_making` - 119 Booleans of all a solid's gained
material against every neighbour its one box touched. Now: each removed feature's sliver met with the neighbours ITS box
touches (the same material, piece by piece), each solid's answer kept between rounds; each solid removed from on its own
(its joint call, its one-at-a-time) on its features' share of the clock, a slow or failing solid costing only its own
features; and a solid none of whose features a round put back keeps its removal, with no kernel call, even past the
clock.

**Two of my own side effects, found by the bench and fixed**: the size screen's wall rays triangulated the original
solid, and the trim and check after it read that triangulation (fclib_pneumatic_cylinder's solid meshed 26,410 tets
against 26,958 and its package flipped over the budget); it measures a copy now, and the overlap Booleans run on copies.

Bench (df559e190 against this, same boot, the 77 multi-solid parts), first 29: humblebee_3in_drone refused -> 1,
low_cost_robot_follower refused -> 3, low_cost_robot_leader refused -> 3, pedal_driven_pump 2 -> 11, voron_mobius_m4
refused -> 1; none worse.

**What the cap exposed on the largest assembly** (voron_v1_printer, 78 MB: no answer in the bench's 40 minutes on the
new side, 13 Dec): walking every eligible feature, the solids were prepared with no clock but the trims'; the inside
corners were classified on every edge of the assembly (130 s) though only the features' boxes are sampled; and its
volume was measured whole before and after (21 s each). Now: no solid is started past the trims' clock (its features
late); only the solids a feature's widest box reaches are classified; an assembly's volume after is the one before
and what its changed solids moved. Workstation, removal-only: 687 s -> 537 s, the rest its reading and recognition.

Bench, the 77 multi-solid parts (df559e190 against 3ba1c6091): 18 -> 23 simplified, 74 -> 94 features, none worse.
The 114 single parts (69387d6d4 against df559e190, the fastener seats and the piece re-mesh): 62 -> 59 simplified,
324 -> 308 features - the seats: abc_00014204_001 16 -> 0 (its 16 were counterbored holes; its other 5 refused on
their merits on both sides, the same on the workstation), abc_00019143_001 and lcr_follower_shoulder_to_elbow left no
candidate, abc_00012380_006's kept fillets left a 530k-tet mesh, fc_LinearSlide 8 -> 2.

**Live, dev-raymond (14 Dec)**: pedal_driven_pump on 3ba1c6091 kept 2 (twice, the same estimate) where the bench and
the workstation kept 11 - with both clocks scaled to the slower worker the workstation still kept 11, so it was not the
check's clock. On 41b72a3d1 it kept 11 live, solid by solid as the bench (the new `node_simplify_attempt: record` line,
8d0d35b07: solid 1's nine rounds, the two chamfers and their copy; remove 27.2 s, check 211.1 s): the whole-assembly
inside-corner classification had spent the slower worker's removal clock. Two things seen on the way, not
simplification's: a worker that retired mid-mesh left the run to start again from nothing ("checkpoint absent"), and
a cancelled run carries no `simplification` section though its simplification had finished hours before (the cancel
writes the terminal record without the run's state) - a known gap.

## 2026-12-14 - an assembly's check: the clock by mesh or features, and 450 s for it

Live on dev-raymond (8d0d35b07, the attempt record now in the worker's log), against the bench: pedal_driven_pump 11
= 11, voron_tap_r8 2 = 2, framework13_hinge_r 6 = 6; low_cost_robot_follower 1 against 3 and humblebee_3in_drone 0
against 1, each with 8-10 features unsolved; nist_ftc_06 2 against 3 (its blind holes, candidates again, take their
share of the check). The live worker solves at about half the bench's pace.

**The clock went where the mesh was.** verify_by_solid gave each solid a share by its original mesh, what it left
rolling on: humblebee's solid of 6 features had 13.5 s and solved none, while the later solids used a third of theirs.
A solid now gets the larger of its mesh's share and its features' share. Workstation at 136 s (the live worker's 300 s
at its pace): humblebee unsolved 10 -> 1 (it keeps 1: the rest refused on their merits), low_cost_robot_follower 1 ->
3, pedal_driven_pump 11 -> 11.

**The check's clock to 450 s** (owner, 14 Dec): CAD_SIMPLIFY_CHECK_S 300 -> 450, CAD_SIMPLIFY_CHECK_MARKED_S 360 ->
510 (kept 60 s above), CAD_SIMPLIFY_TIMEOUT_S 600 -> 750 (the same room beside the check for the removal, the trims and
the proof). The most a run waits for its simplification is 12.5 minutes.

**Live on 508689446** (450 s, the clock by mesh or features): low_cost_robot_follower 3 (was 1), humblebee_3in_drone
1 (was 0), nist_ftc_06 3 (was 2), none left unsolved (checks 180, 285, 246 s). With pedal_driven_pump 11,
voron_tap_r8 2 and framework13_hinge_r 6, the six parts run live keep what the bench keeps.

**The overlap check on the removal's clock.** It ran in this process with no clock: voron0_minisb_bowden spent 302 s
in four calls of it, and past the attempt's own deadline an abandoned check goes on running Booleans beside the mesh
on the worker's four cores. Now no Boolean of it starts past the removal's clock; a solid not judged by then is not
named, its features go back as late, and the next round removes the rest again from what it already has (the
memo): a partial answer, never a stall. minisb: 302 s -> 19 s (one Boolean already running), the part still refused
for its 48 s kernel call. Tried and dropped: one Boolean per neighbour with every piece that reaches it - the same
verdicts on six assemblies, no faster (the time is the neighbours' size, not the number of calls).

## 2026-12-14 - the session, measured whole; and what it does for CFD

Bench, 69387d6d4 (before 13 Dec) against 53d743dee, the same boot, 156 parts: simplified 60 -> 64, features 306 ->
333 (20 parts more, 9 fewer - the fastener seats). The 42 real assemblies: 4 -> 7 simplified, 7 -> 23 features, none
fewer. Live (dev-raymond) keeps what the bench keeps on the six parts run; the customer is told the seats it kept
(87fcc03d0, NIST ftc_06: "20 other features are where the part is fastened ... left alone").

**For CFD it saves nothing.** The screen's snappy estimate at the 350M budget: wall cells 91,915,891 over the 156,
-0.04% before and +0.01% after; 3 and 4 parts drop a feature refinement level. The check removes what the FEA
stiffness allows, by FEA surface cost, and keeps the part's smallest feature - the one CFD refinement follows. The CFD
customer (~350M cells, snappyHexMesh) needs the cost gate and the flow check (CFD-NOTES.md, owner 12 Dec): that track
starts now.

## 2026-12-15 - a cancelled run says what its repair and simplification had done

The gap seen live on 14 Dec: a cancel wrote the terminal record from the job's row alone, so a run cancelled hours after
its simplification finished carried no `simplification` (nor a full `repair`) section. The cancel now reads the last
state that execution checkpointed (application/run_sections: its own thread, 3 s at most, after the worker is evicted)
and says the two sections as a run that ended without a mesh does. A state that cannot be read is no section and never a
failed cancel; a repair that waited for a review no longer says it does (the cancel closes the park). The section views
and the thread's name moved there from pipeline_run, which uses the same ones. Tried on a real Postgres: a run cut off
after its simplification read in 8 ms; no tables, or another generation, is no state.

The two other endings written from outside the run had the same gap and now say the same: the reaper's for a lost worker
(read before the row is written) and the redelivery cap's. A run that never started has no state and is not read.

Beside it, a test leak a random order exposed: test_fea_driver's module `plate` is built before the per-test object
store, so it read back the record the healing test had kept of the same plate (its first reading made to fail) and the
two plans differed by that note. The fixture now starts from a store of its own. The product's cache was right.
