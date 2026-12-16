# What the 500-division mesh has to read for the beat to be the cause

2026-12-02. Written while the 500-division mesh is still building, before any number has been read
off it. Every threshold below is fixed by this file and nothing in it may move afterwards. The
control is `bodyfit-plate2`, 59,058,510 cells, 497 z divisions, measured 2026-12-02 and recorded in
`docs/semiconductor/COMMENSURABILITY.md`.

## 0. The model predicted the control to one picometre, and says the fix is PARTIAL

Both columns come from the same two inputs and no mesh: each case's own `system/blockMeshDict` for
the z span and division count, and `measure.surface_lattice` on `/home/rehaan/corintis_fitted/fluid.stl`
for the part's own z planes. Both columns were produced by
`devtools/semiconductor/bodyfit_beat_split.py --predict`, which reads the span out of the case's own
dictionary, or takes it with `--span` when the case is on a box this one cannot read:

```sh
P=devtools/semiconductor/bodyfit_beat_split.py
.venv/bin/python -B $P <any case> --predict --span 0.0169096,0.0669096      --divisions 497
.venv/bin/python -B $P <any case> --predict --span 0.016909599,0.066909596 --divisions 500
```

| | 497, delivered | 500, building |
|---|---|---|
| z span, divisions | 16.909600 to 66.909600 mm, 497 | 16.909599 to 66.909596 mm, 500 |
| mesh z pitch | 100.603622 um | 99.999994 um |
| mesh pitch minus the part's 100.000001 um | +0.603621 um per step | -0.000007 um per step |
| worst of the 12 fin-band z planes | **49.698343 predicted, 49.698342 MEASURED** | 0.004377 |
| mean over those 12 | 17.170069 | 0.001436 |
| worst over all 25 in-domain z planes | 49.698343 | **42.012707 at z 37.9676 mm** |
| in-domain z planes over 20 / 40 um | 15 / 4 of 25 | 3 / 1 of 25 |
| worst as a fraction of the z cell | 0.4940 | 0.4201 |

**The 497 column predicts 49.698343 um against the 49.698342 um the mesh measured. One picometre.**
That is the only reason the 500 column is worth reading at all.

**And the loudest sentence in this document: the fix is PARTIAL, by a known amount. The predicted
new worst z-normal error is 42.0 um, not 0.004 um.** 25 of the part's 64 z-normal planes lie inside
the meshed domain and only 12 of them are on the part's 100.000 um grid. After the fix 3 of the 25
are still over 20 um and 1 is over 40 um, worst 42.012707 um at z = 37.9676 mm, because those planes
are not on the part's lattice and no division count puts them there. The overall wall maximum barely
moves on top of that, because 51.430% of the z-normal face population is the diagonal staircase and
z was not refined. **A refutation table built on 0.004 um would read the model's own prediction as a
refutation of the model.** Table 1 is built on 42.0 um instead.

The sign convention above is the mesh's pitch minus the part's, so positive means the mesh steps
long. My brief wrote the same magnitudes with the opposite sign.

### 0.1 Every in-domain plane, both columns

Offsets in um. "band lattice" is whether the plane is one of the 12 `surface_lattice` fits in the
fin band. The five planes that survive the fix carry small CAD area, and that is the whole of why
the area-weighted rows below move more than the maximum does.

| z (mm) | 497 offset | 500 offset | band lattice | CAD area (mm2) |
|---|---|---|---|---|
| 16.909599 | 0.000696 | 0.000304 | yes | 13.785591 |
| 17.109599 | 1.208279 | 0.000024 | yes | 130.655756 |
| 17.209599 | 1.812071 | 0.000187 | yes | 72.149563 |
| 17.609598 | 4.227237 | 0.000843 | no | 58.500008 |
| 28.909599 | 28.168423 | 0.001129 | no | 55.900008 |
| 29.309599 | 25.753256 | 0.000473 | yes | 78.914612 |
| 29.509598 | 24.545673 | 0.000145 | yes | 70.759432 |
| 29.909598 | 22.130507 | 0.000510 | no | 55.900008 |
| 35.436753 | 16.086253 | **27.154761** | no | 0.523270 |
| 36.014989 | 9.299110 | **5.391164** | no | 0.191596 |
| 37.967585 | 31.828086 | **42.012707** | no | 2.557689 |
| 39.412786 | 32.025389 | **3.188229** | no | 3.529920 |
| 41.409597 | 47.286901 | 0.000729 | no | 58.500008 |
| 41.809600 | **49.698343** | 0.002341 | yes | 45.747997 |
| 42.009600 | 49.697696 | 0.002013 | yes | 45.747997 |
| 42.409599 | 47.282530 | 0.001357 | no | 58.500008 |
| 53.909600 | 22.133016 | 0.003001 | no | 55.900008 |
| 54.309599 | 24.548182 | 0.002346 | yes | 70.759432 |
| 54.509599 | 25.755765 | 0.002018 | yes | 78.914612 |
| 54.909598 | 28.170932 | 0.001362 | no | 55.900008 |
| 59.936752 | 31.197991 | **27.155689** | no | 0.523109 |
| 66.209599 | 4.224728 | 0.003334 | no | 58.500008 |
| 66.609599 | 1.809561 | 0.002678 | yes | 72.149563 |
| 66.709600 | 1.207632 | 0.004377 | yes | 130.655756 |
| 66.909596 | 0.003676 | 0.000324 | yes | 13.785591 |

Three things this table settles.

The 497 column's distinct values, over the band-lattice planes alone, are 1.208, 1.810, 1.812,
24.546, 24.548, 25.753, 25.756 and 49.698 um, plus 0.001 and 0.004 on the two planes that ARE the
domain's own z boundary and therefore leave the wall patch. Those eight are exactly the eight
discrete offsets the control's roster carried. The spectrum is predicted from the CAD, not fitted
to the measurement.

The five planes that survive the fix carry 7.3256 mm2 of 1,288.9515 mm2, which is **0.568%** of the
in-domain z-normal CAD area, and the single plane over 40 um carries 0.198%. So the maximum moves by
7.7 um while the area-weighted mean collapses.

Admitting the planes at 16.909599 and 66.909596 mm needs a nanometre of slack on the span end: they
sit 1 nm and 4 nm outside it. Without that slack the counts read 24 and 11 instead of 25 and 12 and
the fin-band mean reads 18.730921 instead of 17.170069, which is the only number in the headline
table that is sensitive to the convention. No worst, no over-20 and no over-40 count moves.

### 0.2 The prediction is an UPPER BOUND, measured twice

A plane with CAD area on it need not carry a wall FACE: the mesh's own domain boundary takes some
of them out of the patch entirely, which `wall_position_error` documents and
`COMMENSURABILITY.md` already notes ("49.698342 um is the worst of the planes that have faces, not
the worst the beat can produce"). Measured on two meshes of the same window at two z division
counts, `bf/comm` at 39 and `bf/incomm` at 40:

| | predicted band-lattice planes | measured beat offsets | predicted worst in-domain | measured max |
|---|---|---|---|---|
| `bf/incomm`, 40 divisions | 0.783347, 0.476493 | **0.783, 0.476** | 3.299301 at an off-lattice plane | 0.783347 |
| `bf/comm`, 39 divisions | 13.113797, 16.358943 | **13.114, 16.359** | 22.849235 at an off-lattice plane | 16.358943 |

The band-lattice predictions land on the measured values at the 1 nm binning in both cases, across a
20x range of beat magnitude. In both cases the predicted worst plane is off-lattice and carries no
face, so the all-planes prediction over-predicts. **42.012707 um is therefore the ceiling on the
beat's worst face after the fix and not a point prediction**, and whether a face sits there is what
section 4.1's classifier answers.

## 1. The thresholds

`T` marks a row that tests the claim. `R` marks a row that is reported and does not test it. `V`
marks a row that voids the comparison rather than refuting it; those are in table 2.

| # | quantity | control, 497 | predicted, 500 | merely imprecise | REFUTES the beat |
|---|---|---|---|---|---|
| T1 | worst face whose nearest CAD wall is on one of the 12 fin-band z planes | 49.698342 um | at or under 0.0100 um | 0.010 to 1.2080 um | at or above 1.2080 um, the smallest offset the control took |
| T2 | worst face over the whole beat population, all 25 in-domain planes | 49.698342 um | 0.004377 to 42.0127 um, a range whose BOTH ends are predicted | - | above 42.0227 um, which is the 42.0127 ceiling plus the same 10 nm T3 carries. The tolerance is not slack: the ceiling moves with the z SPAN, and a mesh built on the delivered 497 span rather than one re-snapped to the CAD planes predicts 42.014973 um, 2.27 nm above the bare ceiling. V11 pins which span was built, so if V11 holds the bar is 42.0127 + 10 nm; if it does not, re-run `--predict --span <the dict's own>` and read the ceiling off that before judging T2 |
| T3 | the beat's offset spectrum, at 1 nm resolution | the eight values 1.2080, 1.8100, 1.8120, 24.5460, 24.5480, 25.7530, 25.7560, 49.6980 um, and zero area in all 23 other 2 um bins | every measured value within 10 nm of one of the 25 offsets in section 0.1, and the four off-lattice values 3.188, 5.391, 27.155 and 42.013 um are PREDICTED rather than refuting | one or two values off the predicted set by under 50 nm | any of the eight control values surviving within 10 nm with more than 1% of the beat's area, or a value more than 50 nm from every one of the 25 |
| T4 | z per-axis area-weighted mean, over faces within 1 degree of z | 13.9174 um, 0.1383 of a 100.6036 um cell | 5.2 to 6.3 um, 0.052 to 0.063 of a 100.0000 um cell | 6.3 to 11.0 um | above 11.0 um, which is less than a fifth off a quantity the beat carries 46.348% of |
| T5 | area beyond 5.0 um, which is the gated tail arm | 4.607%, **from my brief and not in the tree** | 2.5 to 4.0% | 4.0 to 4.55% | at or above the control value, no fall at all |
| T6 | wall position, area-weighted over the whole band | 2.6813 um | 2.05 to 2.20 um | 2.20 to 2.60 um | at or above 2.60 um |
| T7 | beat population, share of the z-normal faces | 46.348% | 43 to 49% | 38 to 43% or 49 to 54% | outside 38 to 54%, which means the classifier is not reading the population the control read, and no other row in this table can be compared |
| R1 | z per-axis worst face, all z-normal faces together | 49.698342 um | 48.4753 um, the staircase's worst, since 42.0127 is the beat's ceiling and sits below it | - | nothing. **This is the row that will look like a refutation and is not.** A reading near 48.5 um is the predicted outcome |
| R2 | p99 over all faces in the band | 49.6983 um | 36 to 49 um | - | nothing. The percentile is over face count and the x/z count split was not carried into the control's lane |
| R3 | faces beyond 40 um | not readable from the control's report at all | 300 to 3,000, every one of them classified staircase | - | nothing on the count. It refutes only if any of them sits within 10 nm of one of the eight control values |
| R4 | staircase population, worst face | 48.7679 um on a 100.6036 um cell | 48.4753 um, the same 0.9695 of half a cell | - | nothing. Refining z is the only lever on this population and z was not refined |
| R5 | x per-axis mean | 1.9141 um, 0.2473 of a 7.7390 um cell, 89.67% of area (**the 89.67% is from my brief and not in the tree**) | the same within 0.02 um | - | nothing. See the note under table 2 on the x arm's verdict |
| R6 | y per-axis mean | 0.0001 um over 3.40% of area (**both from my brief and not in the tree**) | the same | - | nothing |
| R7 | wall position gate, overall verdict | FAIL | FAIL | - | nothing. The gate fails on the 5.0 um tail arm in both, and a FAIL is not a refutation |

**On R3, and this is a correction.** An earlier version of this row said the count was "not carried
into the control's lane", which blames the lane. The real constraint is narrower and permanent:
`measure.wall_position_error` builds `area_share_over` at `measure.py:1960` over the bars
`(1.0e-6, 2.0e-6, 5.0e-6, 1.0e-5, 5.0e-5)`, which is 1, 2, 5, 10 and 50 um, and each entry is
`a[d > b].sum() / a.sum()`, an AREA SHARE. There is no 40 um bar and there is no face count at any
bar. So no 40 um face count is readable from that report whatever lane runs it, and R3's control
cell is empty for a reason in the code rather than an omission in a run.
`bodyfit_beat_split.py --measure` reports counts and area shares at 1, 2, 5, 10, 20, 40 and 50 um
for this reason.

**Where T4's prediction comes from**, since it is the one arithmetic row. `COMMENSURABILITY.md` puts
the staircase at 51.430% of the z faces with a mean of 0.1020 x cell_z and the beat at 46.348%, and
`gates.py:270` records the control's z mean as 13.9174 um. Attributing the control's mean to the two
populations leaves the staircase and the unclassified remainder at about 11.1 um, which scales with
the cell to about 11.03 um at 99.999994 um. The beat's post-fix contribution is between 0.0014 and
0.115 um depending on whether the five off-lattice planes carry faces in proportion to their CAD
area, so the predicted mean is 0.5365 x 11.03 + 0.46348 x (0.0014 to 0.115), which is 5.92 to
5.97 um. That sits inside the 5.2 to 6.3 um band this row already carried, which is why the band did
not move when the headline did.

T1, T2, T3, T7 and R3's refutation clause need the population split, which nothing in `src/`
measures. Section 4.1 is the script that does, written and exercised before the numbers exist.

## 2. The checks that void the comparison

A row here failing does not refute the beat. It means I measured something other than the 500
mesh, or the two meshes differ in more than the z division count, and then no row in table 1 is a
single-variable comparison.

| # | quantity | control, 497 | required on the 500 | where it is read |
|---|---|---|---|---|
| V1 | measured z cell | 100.6036 um | 100.0000 um within 0.001 um | the position gate's z clause, off `cell_from_patch_areas` |
| V2 | z divisions in the dict | 497 | 500, identically in all three blocks | `bodyfit_beat_split.py --predict`, which refuses when the blocks disagree |
| V3 | cells, three regions summed | 59,058,510 | exactly 59,415,000 | `log.checkMesh.<region>` |
| V4 | measured x cell | 7.7390 um | the same within 0.001 um | the position gate's x clause |
| V5 | cells across | 13.0000 | 13.0000 within ACROSS_TOL, 0.0105 | the across gate |
| V6 | width CV | 8.24% against the CAD's own 0.89% (**both from my brief and not in the tree**) | 7.5 to 9.0% | the across gate |
| V7 | both conformal gates | PASS, 4,434,103 and 206,752 faces, 0.000e+00 relative area, worst centre distance 1.5516e-17 m | PASS, face counts up 0.4 to 0.7%, same area and distance order | the conformal gates |
| V8 | checkMesh, each of the three regions | Mesh OK, 0 illegal faces | Mesh OK, 0 illegal faces | `log.checkMesh.<region>` |
| V9 | the part's own z lattice | 100.000001 um pitch, phase 9.598671 um, worst residual 2.9036 nm, 12 of 12 planes, 100.000% of that axis's area | identical, same CAD and same code path | `bodyfit_beat_split.py --predict`, or the driver's `lattice` line |
| V10 | the part's x lattice | refused: 1,184 band planes of 2,114, phase uniform -0.4996 to +0.4999, gaps 0.1031 to 649.2948 um | still refused | the driver's `lattice` line |
| V11 | the z SPAN in the dict, not just the division count | 16.909600 to 66.909600 mm, span 50.000000 mm | 16.909599 to 66.909596 mm, span 49.999997 mm | the `vertices` block of the case's own `system/blockMeshDict`. **Read this BEFORE judging T2.** V1 and V2 cannot separate the two candidate spans: a span re-snapped to the CAD planes delivers a 99.999994 um cell and the delivered 497 span delivers exactly 100.000000 um, and both clear V1's 0.001 um. The beat CEILING differs between them, 42.0127 against 42.014973 um, so T2's bar is only readable once this row is settled |

On V1 the artifact identifies itself, which is the cheapest stale-mesh check there is: a run that
prints a 100.6036 um z cell measured the 497 mesh whatever the directory was called.

**The x arm's verdict.** My brief predicted that the per-axis x gate should still FAIL. Against the
committed arithmetic it does not. `gates.POSITION_MEAN_CELL_FRAC` is 0.25 and `gate_position` fails
an axis only when `mean_i > POSITION_MEAN_CELL_FRAC * cell_i`: 1.9141 um against 0.25 x 7.7390 =
1.9348 um, so the x arm clears by 1.07% and is predicted to clear by the same 1.07% on the 500
mesh. What fails is the tail arm, 4.607% of the area beyond 5.0 um against a 0.1% allowance, and
the gate as a whole with it. R7 is written against the gate and not against the arm. The 0.2473
figure is in `gates.py:271`; the 4.607% is from my brief.

## 3. What `--measure-only` writes and runs

Read at `devtools/semiconductor/bodyfit_engine_three.py:586`, commit c6a219c90.

| | |
|---|---|
| skipped by the guard | `shutil.rmtree(case)`; `mkdir` of `constant/triSurface` and `system`; copying both STLs into `constant/triSurface`; `dicts.case_skeleton()` into `system/`; every stage dict into `system/` and `system/<region>/`; the `docker run` that executes all twenty stages |
| written inside the case | nothing |
| written outside the case | `__pycache__` in the source tree, unless the interpreter gets `-B` |
| read | `log.blockMesh`, `log.snappyHexMesh`, `log.addLayers.*`, `log.split`, `log.checkMesh.<region>`, `constant/polyMesh/cellZones`, `constant/polyMesh` for the pitch walk, `constant/<region>/polyMesh` for each region, and the two STLs at their own paths |

The guard starts at the branch and not at the docker call, which is the whole of its history: the
first version wrapped only the stage run, so `rmtree` above it deleted the 59,058,510 cell mesh it
had been asked to measure, and every `log.*` beside it.

**What the guard does not cover is the five exits above it.** `--measure-only` still runs the whole
plan, and an unreadable surface, `refuse_for_surface_coverage`, `refuse_for_resolution` and
`refuse_for_memory` each return 1, and a malformed `--window` returns 2, all before a single face
is read. The grid-fit line is printed and not returned, so it refuses nothing here, and it is
this file's own `_refuse_for_grid_fit` now: `plan.refuse_for_grid_fit` had no caller in
`src/` and was deleted on 16 Dec 2026, because `geometry.compose` makes every plan it builds
exact.
`refuse_for_depth_planes` used to be a sixth and is DELETED (16 Dec 2026): it had no caller in
`src/`, and the only arm of this file that reached it, `--plate --nofine`, exited 1 on a fine band
getting 15 cells of 100.0000 um where 14 of 107.1301 um were asked - finer than asked, which is
every state it can reach (`plan.bands` rounds rows UP, so `row_m <= background`). `zones_are_separable` used to be a seventh and is DELETED: it could not return a
refusal for any `--wide` or `--window` this file accepts, because the coolant box and `chip_box`
share x0/x1/z0/z1 and their y bands come from constants 1.5 mm apart. `refuse_for_memory` is the one that bites:
`plan.peak_bytes()` x 1.25 is 95.7 x 1.25 = **119.6 GB of MemAvailable**, required to measure a
mesh that is already built and will not be rebuilt. A box with the solve on it refuses the
measurement for a reason that is not about the mesh. Section 4.2 is how to get the wall numbers
without going through any of that.

## 4. The command sequence

`$RUN` is `/mnt/work/run500`. `$TREE` is the repo copy the mesh was built from. Nothing below
writes into `$RUN`.

**These commands cannot evaluate T1, T2, T3 or T7, and R3's refutation clause with them.** Steps 1
to 6 run the driver's `--measure-only`, whose whole report is `wall_position_error`, and that
function buckets faces by the MESH face's own normal and never looks at which CAD wall is nearest.
Its z bucket therefore holds the beat and the staircase together, which is exactly the thing R1
warns about. Step 7 is a separate command and is the only one in this document that tests the
headline prediction.

```sh
RUN=/mnt/work/run500
TREE=/home/rehaan/hexera-platform-semi          # see the note under step 2
LOG=/home/rehaan/run500_measure.log             # OUTSIDE the run directory

# 1. the mesh identifies itself before I spend 31 minutes on it (V2, V3, V9)
cd "$TREE"
.venv/bin/python3 -B devtools/semiconductor/bodyfit_beat_split.py "$RUN" --predict
for r in fluid chip solid; do
  printf '%s ' "$r"; grep -m1 'cells:' "$RUN/log.checkMesh.$r"
done

# 2. which source tree the devtool will import, with its OWN path insert reproduced
python3 -c 'import sys; sys.path.insert(0,"/home/rehaan/hexera-platform-semi/src");
from meshpipeline.engines.bodyfit import measure as M, plan as P, gates as G, native as N
print(M.__file__); print(P.__file__); print(G.__file__); print(N.__file__)'
md5sum "$TREE"/src/meshpipeline/engines/bodyfit/{measure,plan,gates,native}.py
git -C "$TREE" rev-parse HEAD
git -C "$TREE" status --porcelain | head

# 3. freshness, keyed on a cutoff and never on ls -t
T=$(stat -c %Y "$RUN"/system/blockMeshDict)
find "$RUN" -maxdepth 1 -name 'log.*' -newermt "@$T" -printf 'FRESH %TY-%Tm-%Td %TH:%TM %p\n' | sort
find "$RUN" -maxdepth 1 -name 'log.*' ! -newermt "@$T" -printf 'STALE %TY-%Tm-%Td %TH:%TM %p\n'

# 4. the plan's own memory refusal sits above the guard: 119.6 GB or it will not start
awk '/MemAvailable/{printf "MemAvailable %.1f GB\n", $2*1024/1e9}' /proc/meminfo

# 5. the roster, uncapped, unbuffered, detached, with the BUILD's own argv plus --measure-only
date -u +%FT%TZ > "$LOG"
setsid nohup .venv/bin/python3 -B -u devtools/semiconductor/bodyfit_engine_three.py \
    "$RUN" --plate --measure-only \
    >> "$LOG" 2>&1 < /dev/null &
echo $! > /home/rehaan/run500_measure.pid

# 6. after it exits: a stage that started must have ended, and the roster must be there
grep -c 'done in' "$LOG"; grep -n 'FAILED\|Traceback\|ROSTER' "$LOG"
grep -n 'one core\|fallback' "$LOG"
dmesg -T | grep -i -e 'out of memory' -e 'oom-kill' | tail -5

# 7. T1, T2, T3 and T7, which step 5 cannot answer. No pitch walk, no plan, no refusals.
setsid nohup .venv/bin/python3 -B -u devtools/semiconductor/bodyfit_beat_split.py \
    "$RUN" --predict --measure --json /home/rehaan/run500_split.json \
    >> /home/rehaan/run500_split.log 2>&1 < /dev/null &
```

Step 5's argv must be copied from the build's own record, not retyped. `--plate`, `--layers=`,
`--layerfinal=`, `--layermin=`, `--chipy=`, `--nofine`, `--oneblock`, `--nochipfine` and
`--castellate` all change the plan the driver prints and the stage list it expects, and a plan that
does not describe the mesh on disk prices a mesh nobody built. The band the wall is measured in is a
module constant and does not move with argv.

Do not pass `timeout`. Do not pass `-I`: it drops PYTHONPATH, and in
`bodyfit_engine_three.py` the only thing that then decides which tree is imported is the hardcoded
`sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")` at line 19.

### 4.1 The population split, in `devtools/semiconductor/bodyfit_beat_split.py`

T1, T2, T3, T7 and R3's refutation clause need each face's nearest CAD wall, and
`measure.distance_to_surface` returns distances and not indices, so there is no triangle id to read
a normal off. The script does not re-implement a nearest-triangle search. It PARTITIONS the culled
triangles by their own normal's angle to z, takes `distance_to_surface` against each part
separately, and uses the minimum and the argmin. The three parts are disjoint and exhaust the set,
so the minimum is exactly the distance against the whole set and the argmin is the class: no
tolerance, no tie-break, and it cannot disagree with the engine's own distance because it is the
engine's own distance. The per-point cost is the same order as one pass over the union, because each
query sees fewer candidate triangles.

| | |
|---|---|
| face set | `patch_geometry(constant/fluid/polyMesh, "fluid_to_solid")`, centres inside the band 21.610178 to 23.110000 mm, mesh normal within 1 degree of z |
| triangle set | the same cull the driver uses, the patch box grown 3 mm |
| beat part | the triangle's own normal within 5 degrees of z |
| staircase part | the triangle's own normal 15 to 35 degrees off z, measured at 22.5 to 25.0 |
| other part | everything else, reported separately and folded into neither |
| per population | faces, face share, area share, plain mean, area-weighted mean, p99, max |
| the beat's spectrum | every distinct distance at 1 nm, each with its FACE count, face share and area share |
| bars | face count AND area share at 1, 2, 5, 10, 20, 40 and 50 um, because `area_share_over` has no 40 um bar and no counts |
| all of it | 2 um bins with the empty ones counted, so an empty bin is a statement and not a gap in a list |

The control's three shares are 46.348%, 51.430% and 2.222%, and the last of those is faces whose
nearest triangle is x-normal. T7 is the acceptance test for the classifier itself.

**What the two runs in section 0.2 exercised, and what they did not.** On `bf/incomm` and `bf/comm`
the beat arm and the other arm both carried faces and both predictions landed. The staircase arm
found **zero** triangles in those windows, because a 4 mm z window of this part contains no wall at
15 to 35 degrees off z, so the staircase arm is written and linted and has never classified a face.
T7 is what finds out whether it works on the plate.

Two things the script fixed in itself, and both were live defects in this directory's pattern.

The hardcoded `sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")` that every other devtool
here carries sits at index 0, ahead of PYTHONPATH, so a copy of the devtool in a worktree imports
the LIVE tree's `measure.py`. The first run of this file printed exactly that with PYTHONPATH set to
the worktree. It now prefers the directory it is itself in and keeps the shared checkout as the
fallback, and it prints `M.__file__` on every run so the tree is in the output beside the numbers.
This is the same failure `docs/semiconductor/MUTATION_PROOF.md` documents inside a pytest process.

A span containing no CAD plane is a refusal and not a crash. A narrow window, and the aspect and
layer sweeps all mesh one, can contain no z-normal CAD plane at all: `bf/eng2` is 0.805 mm of z and
contains none of the part's 64. The first version indexed into the empty array and died with a
`TypeError` on `None` inside the printer, which reads as a broken script rather than as the right
answer about a window nobody should predict on.

### 4.2 Skipping the pitch walk, which the committed tree already does in two places

I recommend skipping it, and this section is a correction: an earlier version of it said the
committed tree has no way to skip it and that nobody could have obtained the 497 verdict without it.
Both claims were wrong.

| | pay | skip |
|---|---|---|
| what it measures | the x cell, by counting the root mesh's internal face planes along **axis 0** | nothing |
| what it costs | about 178.2 M internal faces at the measured 565,193 faces/s, so about 5.26 minutes, at a peak of about 101 GB, which is 14.60x a roughly 6.94 GB `faces` file. **The 178.2 M is DERIVED and not measured**: the tree's figure is 177,175,530 for the 497 mesh (`bodyfit_engine_three.py:213`), scaled by 59,415,000 / 59,058,510 to give 178,245,000. I say so because 178.2 and 177.2 are one transposition apart and a reader cannot otherwise tell which one this is | nothing |
| what it buys | a second independent instrument for the x cell. The two agreed on the control | about 5.26 minutes, and no OOM exposure |
| what it risks | an OOM in this stage loses the wall numbers too, because every number prints after it | the across gate stands on one instrument. If `cell_from_patch_areas` refuses its one-area-per-axis precondition, there is no cells-across number at all |

The argument for skipping is that the pitch walk measures axis 0 and the change under test is on
axis 2. The z cell, which is the quantity the fix moves, comes off `measure.cell_from_patch_areas`,
which reads the interface patch the wall stage has already loaded and costs nothing extra. So the
pitch walk is about 5 minutes and about 101 GB spent on the axis that did not change, in front of
every number I want.

**How to skip it: measure the wall off the patch instead of running the driver.** Two committed
devtools already do, and neither calls `cell_pitch` or touches the root mesh.

| call site | what it does |
|---|---|
| `devtools/semiconductor/bodyfit_three3.py:248-261` | `M_patch` takes an existing case, reads `patch_geometry(case/constant/fluid/polyMesh, "fluid_to_solid")`, reads `/home/rehaan/corintis_fitted/fluid.stl` itself, culls the triangles to the patch box grown 3 mm, and returns `measure.wall_position_error(p, tri[keep], band=(BAND_LO, BAND_HI))`. The only cell it uses is `cell_from_patch_areas(p)` at line 242. There is no `cell_pitch` in the file |
| `devtools/semiconductor/bodyfit_where_off.py:41-50` | loops over two existing cases, `patch_geometry` on each, a band mask on the depth axis, `distance_to_surface`, then per-normal-bucket mean, p99, max and area share. No cell at all, no pitch, no plan and none of the seven refusals above the guard |

`bodyfit_beat_split.py --measure` is a third, and step 7 of section 4 is how it is run. So the
measurement does not need a `--nopitch` flag in the driver: the driver is one way to get the wall
numbers and it is the most expensive one.

My earlier arithmetic also does not do what I claimed for it. 5,387,302 interface faces at the
measured 333 points/s per core over 16 physical cores is 1,011 s, which is 16.85 min, and the pitch
walk at 178.2 M faces (derived: 177,175,530 x 59,415,000 / 59,058,510) and 565,193 faces/s is 315 s, which is 5.26 min. Those sum to 22.11 min and
the verdict took about 31 min, which leaves 8.89 min for the patch, cad, across, areas and
conformal stages. **The 31 minutes does not exclude the walk.** It is consistent with the walk being
in it and consistent with it not being, so it says nothing either way and I should not have read it
as evidence.

## 5. Every way this measurement could mislead, and the check

| the failure | how it happens here | the check |
|---|---|---|
| a stale artifact read as fresh | `clear_previous_run` does not delete `log.solve*`, and a run directory reused from the 497 build can hold 497 logs, 497 region meshes or a 497 `blockMeshDict` beside the new ones. The engine reads whatever is at the path | V1, V2, V3 in table 2, plus step 3's `find -newermt` against the `blockMeshDict` mtime. Never `ls -t`: it sorts, it does not threshold, and it reads a one-second-old file and a one-day-old file the same way. V1 is the strongest of these because the mesh states its own z cell |
| a capped experiment reported as a measurement | the control's own wall measurement ran 2 h 26 m and was killed to get the mesh off the box inside its cap. A killed run prints start lines and no verdict | no `timeout`, `setsid nohup` so a dropped session does not take it with it, and step 6: every stage label that printed a start must have printed `done in`, and `ROSTER` must be in the log. An `--measure-only` whose last line is a start line is not a measurement of anything. Also `dmesg` for an OOM kill, which is the pitch stage's failure mode, and `grep` for the parallel fallback, since one core is a 4.5 hour answer to a 17 minute question |
| a measurement that reads a different source tree | line 19 of `bodyfit_engine_three.py` is `sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")`, at index 0, ahead of PYTHONPATH and ahead of the editable install. On a box where that path exists and is not `$TREE`, the measurement silently runs another commit's `measure.py`, `plan.py` and `gates.py`. `python -I` does not help: it drops PYTHONPATH, which is the only thing that could have competed | step 2 reproduces the devtool's own insert in a two second process and prints all four `__file__`. Every one must start with `$TREE/src/`. With the md5 of the four modules and `git rev-parse HEAD` beside it, so the numbers carry the tree they were measured by. `bodyfit_beat_split.py` prints its own `measure.__file__` on every run and prefers its own directory. `docs/semiconductor/MUTATION_PROOF.md` is the same failure in a pytest process, where a conftest imports `meshpipeline` before the test file's own path insert runs |
| a decimated viewer payload mistaken for a mesh | `*_viewer_data.json` carries a triangle budget of about 800,000 for transport, and a wall position measured off it is a measurement of the decimation | every number in table 1 comes from `constant/<region>/polyMesh` and from the STL at its own path. The arithmetic check is the face count the patch stage prints: the control's interface patch is 5,387,302 faces and the conformal gate counts 4,434,103 and 206,752. Any interface figure in the hundreds of thousands is a payload |
| the plan's number read as the mesh's | the driver prints `cell x y z DELIVERED` off `plan.py` before it measures anything, and the planned z cell is 99.999994 um by construction. This project has already shipped `13.0000 cells across` taken from the cell the plan asked for | V1 and V4 read the per-axis cells out of the position gate's own clause, which is fed `cell_from_patch_areas`. The `lattice` and `cell` lines above the measurement are the request. The gate lines are the measurement |
| the gate's FAIL read as the fix failing | the wall position gate fails in both meshes, on the 5.0 um tail arm, because the diagonal staircase carries z faces with a mean near 10.2 um and the tail allowance is 0.1% | R7 and T5. The fix is tested by T1 to T7, not by the roster |
| **the predicted 0.004 um read as the prediction** | the 0.004377 um applies to the 12 fin-band planes alone. 13 of the 25 in-domain planes are not on the part's lattice and the worst of those is predicted at 42.012707 um | section 0, T1 against T2. A reading of 42 um on the beat's worst face is the model working, not failing |
| the z worst face read as the fix failing | the z-normal bucket holds both populations, and the staircase's worst face is 48.7679 um in the control. Predicted at 48.4753 um after the fix, which is ABOVE the beat's 42.0127 um ceiling, so the z worst face hardly moves | R1 and R4. The beat's worst face is T1 and T2 and needs the classifier in 4.1. Without the split there is no row that can see the headline prediction at all |
| a confident table out of a mis-parsed dictionary | a blockMeshDict parser that matches every parenthesised triple also matches the division count: `hex (0 1 3 2 8 9 11 10) (466 4 500)` offers `(466 4 500)` as a vertex. Run on `bf/comm`, a naive regex returns 22 triples instead of 16 and a z span of 0.0404 to **39.0** metres, where 39 is the division count | `bodyfit_beat_split.read_block_z` slices `vertices ( ... );` by paren depth and takes the divisions from `hex (<8 ids>) (nx ny nz)` in the `blocks` block, and refuses when the blocks disagree on the z count. Step 1 prints the vertex count and the block count so a 22 is visible |
| `surface_lattice`'s planes read as floats | `planes` is a list of `(position_m, area_m2)` TUPLES, built at `measure.py:737`. Iterating it into a float array raises, and unpacking it the wrong way round silently sorts by area | every read of it in `bodyfit_beat_split.py` unpacks the pair, and section 0.1 prints the area beside the position so a position/area swap is visible in the table |

## 6. What the 500 divisions do not fix, so nothing here claims it

| | |
|---|---|
| the 13 in-domain z planes that are not on the part's lattice | 3 stay over 20 um and 1 over 40 um, worst 42.012707 um at z 37.9676 mm. They carry 0.568% of the in-domain z-normal CAD area between them, which is why the mean falls and the maximum does not |
| the 51.430% diagonal staircase | refining z is the only lever, and z was not refined |
| the x floor, 1.7164 um of the control's 2.6813 um | x is on no lattice. 1,184 band planes of 2,114, phase uniform from -0.4996 to +0.4999, gaps from 0.1031 to 649.2948 um |
| the retired 1.0 um absolute bar | the x contribution alone is 1.72x it, by construction, at 12 to 15 cells across |
| the width CV, 8.24% against the CAD's 0.89% | the part's own pitch variation accumulating against a fixed grid, measured over four windows |

## 7. Where each control number comes from

**Three provenance classes, and the middle one is the correction.** `tree` means I can point at the
file. `brief` means it is a real measurement from a run earlier today that is not in the repository,
so this document must not cite the tree for it. `here` means this document measured it.

| number | class | source |
|---|---|---|
| 59,058,510 cells, 497 divisions, z cell 100.603622 um | tree | `COMMENSURABILITY.md`, off `system/blockMeshDict` on `bodyfit-plate2-12011917`, all three blocks `(466 N 497)` |
| 2.6813 um, 49.698342 um | tree | `COMMENSURABILITY.md`, and 49.698342 is also in `plan.py`, `measure.py` and `gates.py` |
| 13.9174 um and 0.1383 of a cell, 0.2473 of a cell | tree | `gates.py:270-271` |
| 46.348 / 51.430 / 2.222% and 48.7679 um, and 0.1020 x cell_z | tree | `COMMENSURABILITY.md:214-223`. The per-value area and face shares did not reach that lane |
| the eight offsets and the 23 empty bins, at 1 nm | tree | `COMMENSURABILITY.md`. Reproduced from the CAD in section 0.1 |
| **4.607% beyond 5.0 um** | **brief** | my brief. `grep` finds it nowhere in the repository, so T5's control cell and its refutation bar both rest on a number this document cannot source |
| **89.67% x area share, 3.40% y area share, 6.93% z area share** | **brief** | my brief. The three sum to 100.00% and none of them is in the repository. R5 and R6 quote them and no row tests them |
| **8.24% width CV, 0.89% CAD CV** | **brief** | my brief. V6's band is set against a number this document cannot source |
| 100.000001 um pitch, 9.598671 um phase, 2.9036 nm residual, 12 band planes | tree and here | `measure.surface_lattice` docstring at `measure.py:626-640`, and re-measured here on `/home/rehaan/corintis_fitted/fluid.stl` |
| 59,415,000 cells, 500 x 99.999994 um | tree | the driver's own plan at commit c6a219c90, and 500 x 118,830 |
| **the whole of section 0 and 0.1: 49.698343, 0.004377, 17.170069, 0.001436, 42.012707 at z 37.9676 mm, 15/4 and 3/1 of 25, 0.4940 and 0.4201, and the 25-plane table** | **here** | `bodyfit_beat_split.py --predict` on each case's own span and division count, with `surface_lattice` on the customer STL. The 0.0014 um my brief gave as the headline was the MEAN over the 12 fin-band planes and not the worst, and commit d8a330a0e carried it as the worst |
| **the 0.783347 / 0.476493 and 13.113797 / 16.358943 pairs** | **here** | `bodyfit_beat_split.py --predict --measure` on `bf/incomm` and `bf/comm` |
| 0.568% of the in-domain z-normal CAD area, and 97.861% at 497 | here | printed by `--predict` as `CAD area on the planes still over 1 um` |
| 0.198% for the one plane over 40 um | here | 2.557689 of 1,288.9515 mm2, the CAD areas in section 0.1, summed |
| 565,193 faces/s, 14.60x, 333 points/s per core, 16 physical cores | tree | `ROOT_FACES_PER_S`, `PARSE_PEAK_PER_FACES_BYTE` and the `distance_to_surface` table |
| 119.6 GB | tree | `plan.refuse_for_memory`, 95.7 GB x the 1.25 margin |
| the 1, 2, 5, 10 and 50 um bars, as area shares and no counts | tree | `measure.py:1960-1961` |
