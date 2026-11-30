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
3. **No plate run has ever passed `checkMesh`.** Every delivered manifest says `mesh_ok False`,
   and that is route-independent: it was true before the route change and it is the thing Phase 3
   has to answer, because the customer's bar is a converging conjugate case rather than
   `checkMesh`.
