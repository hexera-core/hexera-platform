# Mesh register: every artifact, measured

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.

2026-11-30. Built by running, not by recalling:

```
.venv/bin/python3 devtools/semiconductor/mesh_register.py --roots=/home/rehaan --json=register.json
```

51 boundary indexes, 17 viewer payloads, 63 mesh manifests. 46 of the 51 indexes open with the
product's own `open_index`.

**Discovery uses `find -L`.** Without it four symlinked trees and nine more indexes are silently
missed while the run still looks complete: a plain `find` reports 23 where there are 51.

---

## 1. Why this is three tables and not one

The thing that got confused was not two meshes. It was a mesh and a **viewer payload**.

`deliver_viewer_data.json` is 160 MB and carries **no cell count anywhere in it**. It was read as
a mesh and its display triangles were read as cells. They are a decimation of 19,599,615 faces at
a **524.0 um** resolution, which is 21x coarser than the 25.1578 um mesh they came from.

And a boundary index knows how many FACES a patch has, never how many CELLS the mesh had. The
delivered sidecar carries no `polyMesh` at all, only `boundary`, `boundaryIndex` and
`boundaryQuality`. So **a cell count quoted without naming its manifest is a recollection.**

| Table | Answers |
|---|---|
| A, indexes | how many wall faces, over what bounding box, and does it still open |
| B, payloads | which mesh it draws, how lossy, and whether it knows a cell count (mostly: no) |
| C, manifests | the cell count, the background cell, the stretch, and the quality verdict |

---

## 2. Table C: the cell counts, and the disagreements they caused

Every plate run, largest first. `bg` is `engine_params.background_cell_m`.

| Where | Cells | bg, um | levels | stretch_y | across asked | max non-orth | mesh_ok |
|---|---|---|---|---|---|---|---|
| `corintis_view` | **328,714,251** | 264.042 | 1 | **6.0** | - | 79.11 | **False** |
| `adv11/real`, `realframes_6dd6703c`, `run_scratch_20261119` | 283,429,764 | 402.5248 | - | - | 10 | 74.32 | False |
| `vi2`, `cutwork/real`, `probe57b`, `keep/0ff6f9e5`, `attempt1_keep` | 283,410,955 | 402.5248 | - | - | 10 | 71.12 | False |
| `rv/b8f09ae9` | 279,294,127 | 402.5248 | - | - | 10 | 70.84 | False |
| `rv2`, `replay_ws` | 279,286,964 | 402.5248 | - | - | 10 | 70.84 | False |
| **`rv/cba7ac69`, `sp`** | **279,281,786** | 402.5248 | - | - | 10 | 70.84 | False |

### The disagreement ledger

| The claim | What the artifacts say |
|---|---|
| "the 279M mesh", "the 283M mesh", "the 317.7M mesh", "the 328.7M mesh" | **Four different runs, all real.** 279,281,786 is the one DELIVERED, job `cba7ac69`. 283.4M is an earlier chain. 328,714,251 is the `stretch_y 6.0` run at a 264.042 um background, which is the one that took 38.5 hours |
| "the fine cell is 22.0 um" | **25.1578 um.** The background is 402.5248 um and the fine band is four halvings in: 402.5248 / 16 = 25.1578. 22.0 um appears in no manifest |
| "the background is 403 um" | **Correct.** 402.5248 um, so the deck's 403 um stands |
| "4.46 cells across the thin channels" | **median 3.9988**, mean 4.0902, measured by chord scan on `sidecar/deliver`. 83.95% at 4, 12.54% at 5, **3.51% at only 3** |
| "we asked for 4 across" | The manifests record `cells_across_asked` = **10**, which is the BROAD passage ask. The thin channels got 3.9988 as a consequence, not as a request. That distinction is the whole of why a customer was quoted the wrong number |
| "the delivered mesh passed" | **No plate run has `mesh_ok` True.** Every one of the six above is False |
| "92.84% of the wall is within half a degree of an axis" | Reproduces on no sidecar. Measured 98.9574% on `deliver/fluid`, 98.9607% on cbox8, 98.2675% on cbox2b. Retracted |

---

## 3. Table A: the boundary indexes

Largest first, and the duplicates are the finding. Faces are **wall faces**, not cells.

| Case / region | Faces | Bounding box, mm | MB |
|---|---|---|---|
| cbox2b / solid, cbox2bslab / solid | 28,014,657 | 177.4 x 41.9 x 101.1 | 1324.5 each |
| bl3 / fluid, cbox2b / fluid, cbox2bslab / fluid | 25,690,081 | 170.2 x 37.0 x 96.9 | 1214.5 each |
| cbox2 / solid | 23,651,176 | 177.5 x 41.8 x 101.0 | 1118.1 |
| cbox2 / fluid | 21,711,994 | 170.2 x 37.0 x 97.2 | 1026.5 |
| **cbox8 / solid, deliver / solid** | **18,104,116** | 177.6 x 41.7 x 101.1 | 856.4 each |
| tree / solid | 17,076,059 | 177.6 x 41.8 x 101.1 | 807.4 |
| **cbox8 / fluid, deliver / fluid, sidecar / fluid** | **16,622,416** | 170.3 x 37.0 x 97.0 | 786 each |
| tree / fluid | 16,593,173 | 170.3 x 37.1 x 97.0 | 784.6 |
| plate / solid | 15,311,386 | 177.8 x 41.8 x 101.2 | 724.1 |
| cbox2b / chip, cbox2bslab / chip | 2,755,916 | 70.0 x 3.5 x 78.6 | 130.2 each |
| cbox2 / chip | 2,309,716 | 70.1 x 3.6 x 78.7 | 109.2 |
| **cbox8 / chip, deliver / chip** | **1,763,676** | 70.0 x 3.5 x 78.7 | 83.5 each |
| chip / constant | 855,688 | 70.0 x 78.6 x 3.5 | 40.4 |
| slabw / slab | 196,433 | 165.2 x 11.8 x 97.0 | 9.3 |
| slab8 / slab | 28,774 | 20.0 x 11.8 x 0.2 | 1.4 |

**`cbox8` and `deliver` are the SAME mesh**, face for face, in all three regions. So are `cbox2b`
and `cbox2bslab`. `bl3 / fluid` is the same fluid as `cbox2b / fluid`. That is about 3.6 GB of
duplicate sidecar on this disk.

**The chip's bounding box is 70.0 x 78.6 mm in every index that has one** (and `chip / constant`
reports the same extents with the axes written in a different order). That is the measurement that
contradicts the 49.8 x 54.8 mm in `BODY_FITTED_PLAN.md`. The TIM layer that actually bonds it is
49.9 x 59.2354 mm. Neither is 49.8 x 54.8.

**Five indexes do not open**, and the reasons are not the same:

| Index | Why |
|---|---|
| `plate / fluid` | `IndexUnavailable`, and it is 695 MB on disk. A real index that the reader refuses |
| `extract_tree / fluid`, `result_tar_tree / fluid`, `result_tar_tree / solid`, `B_small / solid` | `FileNotFoundError`: a `meta.json` with no data files beside it. 0 bytes of payload |

---

## 4. Table B: the viewer payloads

| Payload | MB | Lossy | Resolution | Knows its cell count |
|---|---|---|---|---|
| `exact_all_viewer_data.json` | 169.7 | coplanar-merged | lossless in shape | NO |
| **`deliver_viewer_data.json`** | **160.0** | **decimated** | **524.0 um** | **NO** |
| `exact_viewer_data.json` | 90.0 | coplanar-merged | lossless in shape | NO |
| `cbox8_viewer_data.json` | 76.6 | decimated | 631.3 um | yes |
| `assembly_viewer_data.json` | 33.4 | decimated | 1907.2 um | NO |
| `viewer_build/viewer_data.json` | 37.1 | unknown | - | yes |
| `corintis_view/viewer_data.json` | 24.5 | unknown | - | yes |
| `chip_viewer_data.json` | 19.1 | unknown | - | yes |
| `cbox2b_viewer_data.json` | 18.4 | decimated | 1365.4 um | yes |
| `cbox2bslab_viewer_data.json` | 18.4 | decimated | 1365.4 um | NO |
| `rehaan/viewer_data.json` | 18.7 | decimated | 2038.1 um | NO |
| `bl3_viewer_data.json` | 17.3 | decimated | 1292.4 um | yes |
| `cbox2_viewer_data.json` | 17.2 | decimated | 1369.1 um | NO |
| `plate_viewer_data.json` | 14.3 | decimated | 1907.2 um | NO |
| `slabw_viewer_data.json` | 12.2 | unknown | - | NO |
| `slab8_viewer_data.json` | 1.8 | unknown | - | NO |
| `slabcut_viewer_data.json` | 0.1 | unknown | - | NO |

**Ten of seventeen carry no cell count.** The biggest one of all, the one named `deliver`, is both
the most decimated of the lot in absolute terms and silent about what it came from.

**Never draw a mesh picture from a decimated payload.** Its triangles are display geometry at 524
to 2038 um, so they look like coarse tetrahedra and read as the mesh. For pictures use
`exact_all` (lossless in shape, but coplanar faces merged so the cell grid is gone) or the
**boundary index**, which carries the real cell faces: 16,622,416 of them on the delivered
coolant, at about 4.00 vertices each.

---

## 5. Small meshes worth keeping, from Table C

These are the ones a CHT ladder or a regression can actually run on this laptop.

| Where | Cells | Engine | mesh_ok | max non-orth |
|---|---|---|---|---|
| **`t3work/B4`** | **1,902,464** | snappy_multiregion | **True** | 41.53 |
| `t3work/B1` | 1,839,541 | snappy_multiregion | True | 56.99 |
| `t3work/B3` | 1,822,720 | snappy_multiregion | True | 45.46 |
| `t3work/B2` | 1,822,720 | snappy_multiregion | True | 70.26 |
| `runs/chain/manifold_two_level` | 1,790,335 | cfmesh_conjugate | True | 24.47 |
| `t3work/H1` | 1,006,112 | snappy_multiregion | False | 41.62 |
| **`t3work/stack`** | **81,200** | **gmsh** | True | - |
| `t3work/R0` | 0 | snappy_multiregion | False | - |

`t3work/B4` is the Tier 1 candidate for the CHT ladder: five regions, Mesh OK, and small enough to
run here. `t3work/stack` is the only gmsh artifact on the disk.

---

## 6. What this register is for

Three rules that come out of it:

1. **Quote a cell count with its manifest path**, or it is a recollection. Six plate runs between
   279.3M and 328.7M exist and they are all real.
2. **A payload is not a mesh.** Check Table B before drawing anything or counting anything.
3. **No cfMesh plate run ever passed `checkMesh`.** Every delivered manifest in Table C says
   `mesh_ok False`, and that was true of every route we had until 2026-12-02. **It is no longer
   true in general:** both body-fitted plate runs in Table D pass `checkMesh` on all three regions.
   That does not retire the Phase 3 question, because the customer's bar is a converging conjugate
   case rather than `checkMesh`, and it does change which route is carrying the delivery.


---

## 7. Table D: the body-fitted plate runs

Two runs, a day apart, both from `devtools/semiconductor/bodyfit_engine_three.py`, and both
**59,058,510 cells to the digit**. Same total, very different mesh, because the first window was in
the wrong place. The spans were right to 2 um, so nothing about the SIZE of it looked wrong.
`bodyfit-plate2`'s total rebuilds to the digit off its own `blockMeshDict`: the `(466 N 497)`
background times the band stack gives 59,058,510, which is 497 x 118,830 exactly.

| Run | window x, z in mm | wetted | fin field held | fluid | chip | solid |
|---|---|---|---|---|---|---|
| `bodyfit-plate`, 2026-12-01 | 36.1 to 93.8, 28.6 to 78.6 | 19.81% | 20.81% | 2,878,428 | 881,328 | 55,298,754 |
| `bodyfit-plate2`, 2026-12-02 | -5.9275 to 51.7744, 16.9096 to 66.9096 | **95.50%** | **100%** | **12,865,748** | 3,180,800 | 43,011,962 |

The first window is offset +42.03 mm in x and +11.69 mm in z. The cost of that is visible in one
number: the corrected run holds **4.5x the coolant cells in the same cell budget**, because the
first one spent most of its budget meshing solid copper.

Per-region `checkMesh` on the corrected run, read out of `log.checkMesh.<region>`:

| Region | Cells | hexahedra | max non-orth | max skewness | max aspect | Total volume, m3 |
|---|---|---|---|---|---|---|
| fluid | 12,865,748 | **100%** | **0** | 1.80e-12 | 13.84 | 1.07311077293e-06 |
| chip | 3,180,800 | **100%** | **0** | 2.49e-09 | 4.62 | 1.06122107976e-06 |
| solid | 43,011,962 | 99.46% | 29.27, avg 2.73 | 2.90 | 13.84 | 7.75676002167e-06 |

All three read `Mesh OK` and `Number of regions: 1 (OK)`. The solid carries 231,602 polyhedra and
the other two carry none. **Interface conformality on this run is NOT measured yet.** It was
measured on the first run, at 977,758 and 63,979 faces, and it is not carried over here: these are
different meshes and the point of the register is that a number without its own measurement is a
recollection.

**The cell size in this table is not in this table.** Volume over cells gives an isotropic
equivalent of 43.7 um for the fluid, which is not the resolution of anything: the refinement is in
x alone because x is what resolves channel width, so the cell is about 8.4 um across the channel and
about 100 um along the fin and through the depth, and the aspect ratio of 13.84 is that. Any single
number called "the cell" for a body-fitted mesh needs its axis named. See
[[project-hexera-mesh-register]] and `ACCEPTANCE.md`.

Archive and logs: `gs://dev-rehaan-artifacts-224734058693/corintis/bodyfit-plate2/20261201-1917/`.
`OUTCOME.txt` there reads `exit_code=0`, `wetted=95.50pct`, `fin_field_held=100pct`.

### 7.1 The mesh was built by one process, so the solve's MPI fault never touched it

On 2026-12-02 a plate solve was found to be spending every large MPI message on a syscall the
container is forbidden to make: 68,548 copies of `Read -1, expected <N>, errno = 1`, which is EPERM,
because Open MPI's vader component moves large messages with `process_vm_readv` and Docker's default
seccomp profile gates that syscall behind `CAP_SYS_PTRACE`. The question that matters for this
register is whether the MESH could have been affected, and it could not.

`grep` finds neither `mpirun` nor `-parallel` anywhere in `src/meshpipeline/engines/bodyfit/` or in
`devtools/semiconductor/bodyfit_engine_three.py`. All twenty stages, `blockMesh` through the three
`checkMesh` runs, execute in one container in one process. That is also why the build peaks at
95.1 GB at 1610 B/cell: one process holds the whole mesh. Only the solve is parallel, and the solve
does not write the mesh.

### 7.2 A reconstruction off the solve directory would not have been a measurement

On the same day the run root held **30 `processor*` directories while 16 ranks were running**. The
30 came from an earlier attempt that decomposed into 30 and then had its solver refuse the rank
count; the next attempt decomposed into 16. `decomposePar -force` rewrites `processor0` through
`processor15` and leaves `processor16` through `processor29` holding the previous decomposition's
data, and nothing in the product removes them. The directories' own mtimes all read 03:34, the
earlier attempt's time, because `decomposePar` rewrites their CONTENTS and not the directories.

`reconstructPar` counts the processor directories it finds. Thirty present where sixteen were used
is therefore either a refusal or a reconstruction across two different decompositions, and a cell
count read off that is not a measurement of this mesh. Which of the two it does was not tested; the
directories were removed instead. **A cell count for these runs comes from `checkMesh` on the
regions as they sit in `constant/`, which is where the numbers in Table D come from, and not from a
reconstruction.**

### 7.3 The z lattice is 497 divisions where the part wants 500

I measured the wall position on `bodyfit-plate2` on 2026-12-02. The mesh is right in size and
wrong in phase: its along-channel lattice and the part's own z features have different pitches.

| | measured |
|---|---|
| wall position, area-weighted | **2.6813 um** |
| worst single face | **49.698342 um** |

The two pitches, and the beat between them:

| | |
|---|---|
| the mesh's z pitch | 50.000000 mm (exactly) over **497** divisions = **100.603622 um** |
| the part's z-normal coolant walls in the fin band | an exact **100.000 um** grid: pitch **100.000001 um**, phase **9.598671 um**, worst residual **2.9036 nm**, over **12 of 12** planes carrying **100.000%** of that axis's area |
| the beat | **+0.603622 um per 100 um** |
| predicted worst face | **49.6992 um** |
| **measured worst face** | **49.698342 um** |

Prediction and measurement agree to about **one nanometre**, which is what makes the beat the
cause of the worst wall error and not a candidate for it. The 2.9036 nm residual is the binary
STL's float32 floor at a 67 mm coordinate rather than the part's own flatness, so it bounds what
the file can resolve and is not a figure for the part.

The divisions come off the delivered run's own `blockMeshDict`: z runs 0.0169096 to 0.0669096 m
and all three blocks are `(466 N 497)`. That span is exactly 500 of the part's 100.000 um steps,
so the domain was already phase-correct and only the division count is wrong.

| z divisions | z cell | cells | status |
|---|---|---|---|
| 497 | 100.603622 um | **59,058,510** | delivered and measured, Table D above |
| **500** | **100.000 um** | **59,415,000** | **PREDICTED, +356,490 cells. BUILDING as I write this, and NOT measured** |

**59,415,000 is not a result.** It is the delivered dict's own block divisions re-priced at 500,
and until a `checkMesh` on that run is read out it belongs in no table of delivered meshes. See
`COMMENSURABILITY.md` for the derivation, for the diagonal-wall population the integer does not
touch, and for what asking for 100.000 um directly costs.

**What `bodyfit-plate2` now has** is that measured wall position. `bodyfit-plate` has none, and
**neither run has a measured cells-across at plate scale.**
The engine measures those after the mesh, and on the plate that measurement is
O(patch faces x STL triangles): it ran 2 h 26 m on a 5.39 M face patch without finishing and had to
be killed to get the mesh off the box inside its cap. That cost is fixed, and `--measure-only` runs
the measurement over a case that is already meshed.

### 7.4 Side by side: the 497 that was delivered and the 500 that is building

Both lattices come off each case's own `system/blockMeshDict` and the part's planes off
`measure.surface_lattice` on the customer STL, so neither column is a plan's arithmetic. **Every
entry in the 500 column is a PREDICTION: that mesh is still building and nothing has been measured
on it.** Lengths are um unless the row says otherwise.

| | 497, delivered | 500, building (PREDICTED) |
|---|---|---|
| z span / divisions | 16.909600 to 66.909600 mm, 497 | 16.909599 to 66.909596 mm, 500 |
| delivered pitch | **100.603622** | **99.999994** |
| beat vs the part's 100.000001 pitch | **+0.603621** per step, half a cell in **8.333 mm** | **-0.000007** per step, half a cell in **732 m** |
| worst of the 12 fin-band z planes | 49.698343 predicted, **49.698342 MEASURED** | **0.004377** |
| mean over those 12 | 17.170069 | 0.001436 |
| worst over all 25 in-domain z planes | 49.698343 | **42.012707**, at z 37.9676 mm |
| in-domain z planes over 20 / 40 um | **15 / 4** of 25 | **3 / 1** of 25 |

The beat is signed mesh pitch minus part pitch, so the 497 cell is the larger of the two, and its
half a cell in 8.333 mm is 50.301811 / 0.603621 = 83.3 steps of 100 um. 7.3's +0.603622 is the same
beat taken against an exact 100.000000. The 500 row's 732 m comes off the unrounded span; the
millimetres as printed in the first row give 714 m, and either way the row says hundreds of metres
against 8.333 mm.

**Predicted 49.698343 against a measured 49.698342 is agreement to one picometre**, so the beat is
the explanation of the worst wall face and not a story about it. 7.3's 49.6992 is the same quantity
predicted off the pitch and phase alone; 49.698343 is it predicted off all 12 planes, and that is
the one to quote. It also explains why the worst face is not the full half cell, 50.301811: only 12
planes sample the phase, and the worst of them lands at 0.4940 of a cell.

**The fix is partial and by a known amount.** The 12 fin-band planes sit exactly on the part's
100.000 um grid, so at 500 divisions they go to 4 nm. 25 of the part's 64 z-normal planes lie
inside the meshed domain and only the fins are on that grid: after the fix 3 of those 25 are still
over 20 um and 1 is over 40 um, the worst 42.012707 um at z = 37.9676 mm, which is 0.4201 of a
cell. **42.0 um is the predicted new worst, not 0.004 um.** The overall wall max barely moves on
top of that, because 51.430% of the wall faces are the diagonal staircase that commensurability
does not touch at all.
