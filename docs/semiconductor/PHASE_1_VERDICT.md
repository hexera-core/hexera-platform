# Phase 1: the route gate, decided

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.

> **CORRECTED 30 Nov, same day.** The sub-nanometre and 59-nanometre position figures below were
> measured on wall patches containing **ZERO** faces normal to the depth axis. A block whose y runs
> exactly from the channel floor to its ceiling puts both on the domain BOUNDARY, so they leave the
> wall patch and the error reported over it is a **sidewall** error. Measured: y-normal faces went
> from 40 on an overhanging block to **0** on an aligned one.
>
> The honest figure for a patch that CONTAINS the floor - which every delivered mesh does - is
> **0.118 to 0.126 um area-weighted with a p99 near 3.1 um**, measured on the three-region meshes.
> That is still about **100x** better than the 11 to 22 um a cut-cell mesh quantises EVERY wall by,
> and the channel widths are still unimodal at CV 0.43 to 0.57% against trimodal 88 / 110 / 132 um.
> The route's case stands. The number does not.
>
> What aligning the band genuinely bought is QUALITY, and that part is independently measured from
> checkMesh: Failed-1-check to **Mesh OK**, average non-orthogonality 18.98 to **11.15**, max
> skewness 12.83 to **2.76**, 100% hexahedra. Those readings never involved the wall patch.
>
> `measure.wall_position_error` now reports the per-axis area share and `gates.gate_position` says
> in words when a patch has no faces normal to the depth axis, so this cannot recur quietly.

2026-11-30. Both candidates were tested on the real Corintis geometry, today, on this laptop.

## The verdict

> **The route is snappyHexMesh on an anisotropic background, localised with single-axis
> `refineMesh`.** It passes all three gate requirements on measurement. The Gmsh 2.5D swept route
> becomes v2, and its proven recipe is refuted in the form it was proven in.

| Gate | snappy | Gmsh swept |
|---|---|---|
| Body-fitted walls | **PASS.** On a patch containing the channel floor: area-weighted **0.118 um**, p99 3.1 um, about 100x better than a cut-cell wall. The 0.0002 um first reported was floor-free - see the correction below | untested at scale; conformal by construction in the proof |
| 12 to 15 cells across | **PASS. 13.00** across a measured 100.63 um channel; widths unimodal at CV 0.57% | **6.72** reached, and the 12-across sweep was not run |
| Conformal chip interface | **PASS**, proven three ways: 784 faces each side, areas equal to 4.0e-16 relative, worst face-centre distance 8.5e-18 m against a 1.8e-15 m tolerance (a DISTANCE, not a coordinate hash: the hash false-fails on a rounding boundary) | by construction, but the real part's ports and manifold are in no band of its plan |
| Affordable at full scale | **PASS. 53.0M** cells for the fin band plus plate metal | **no supported estimate.** The 80-130M figure came from the recipe that is refuted |

---

## Why Gmsh became v2, and it is not a matter of taste

The proven 2.5D recipe does not transfer. The two-sided 2D `BoundaryLayer` field fails
`Edge not recovered` on the real section in **all nine** configurations tried: hfar
0.20 / 0.040 / 0.030, Thickness 0.030 / 0.020 / 0.012 / 0.008 / 0.004, `Mesh.Algorithm` 5 and 6,
`MeshSizeExtendFromBoundary` 0 and 1, `FanPointsList` present and absent, two-material and
coolant-only. It fails on the coolant alone with a single field, so the field is the problem and
not the two-material trick.

What does work there is a different mechanism entirely: an anisotropic metric field,
`AttractorAnisoCurve` with `Mesh.Algorithm 7` (BAMG), measured at 729,387 2D cells in 316.6 s and
0.78 GB, anisotropy p95/p5 = 10.99, and **6.72** cells across. Reaching 12 needs a sweep that has
not been run.

And its ceiling is hard: `gmshToFoam` is serial, ASCII MSH2 only, and needs **970 bytes per cell**,
so 130M cells is 126 GB in one process.

So Gmsh is not dead, it is **unproven at the thing that matters**, while snappy is proven at all
three. `RESEARCH_BOUNDARY_LAYERS.md` section 10 says the opposite of this and needs a dated
correction note.

---

## The thing that made snappy affordable, and nobody had checked it

snappy at 12.95 cells across on an **isotropic** background is **10.0 billion cells** for the fin
band. The fix is an **anisotropic** background: fine only across the channel, coarse along it and
through its depth. That is 193x fewer cells, and it was measured working: same 12.00 across as delivered, walls
on the CAD, all hexahedra.

But the plate is **177.5 mm wide** and the cell is **7.74 um**, so a background fine in x
*everywhere* is **9.0 billion cells**. Priced in full:

| Background | Cells |
|---|---|
| A: the band's own cell over the whole plate | **9.00e9** |
| B: fine x and z everywhere, y graded to 800 um in the metal | **1.47e9** |
| C: fine only under the fin footprint | **ALIVE** - see below |

**And snappy's own refinement cannot deliver C**, because a level halves **all three** axes. Taking
a coarse background down to 7.74 um in x also takes it to 12.58 um in y and z, which is the
isotropic case again.

**The lever is `refineMesh` with `directions`, and it is in the image.**
`coordinateSystem global`, `globalCoeffs { tan1 (1 0 0); }`, `directions ( tan1 )` doubles cells in
**one axis only**, inside a named `cellSet`. Measured on this image today:

| | Cells | Hex | Poly | Max aspect | Max non-orth | Max skew | checkMesh |
|---|---|---|---|---|---|---|---|
| blockMesh, 400 um isotropic | 25,000 | 25,000 | 0 | 1 | - | - | - |
| + refine x, once | 25,357 | 25,026 | 331 | **2** | 14.04 | 0.50 | **Mesh OK** |
| + refine x, twice | 26,022 | 25,572 | 450 | **4** | 20.56 | 0.88 | **Mesh OK** |
| + refine x, three times | 27,320 | 26,729 | 591 | **8** | 23.63 | 1.00 | **Mesh OK** |

The aspect ratio going 1, 2, 4, 8 while the mesh stays OK **is** the proof: an isotropic refinement
would have left it at 1.

---

## The chain, every stage of which has now run on this image

```
blockMesh                               coarse ANISOTROPIC background
  -> topoSet                            a box around the fin field
  -> refineMesh -dict ... x 10          ONE axis at a time: x6, y2, z2
  -> snappyHexMesh -overwrite           the snap
  -> topoSet (zoneToCell + invert)      the metal zone as the complement
  -> splitMeshRegions -cellZonesOnly    two conformal regions
```

---

## The price, on measured inputs

The background is chosen so the target cell is a whole number of halvings away on each axis,
otherwise the fine cell is not the cell that was asked for.

| | Value |
|---|---|
| Plate | 177.500 x 41.836 x 101.000 mm **(measured)** |
| Fin band | y 21.610178 .. 23.110178 mm, 1.500 mm **(measured, bisected to 63 nm)** |
| Fin field | 57.71 x 50.01 mm **(measured)** |
| Target cell ASKED FOR | **7.7408 x 107.1313 x 100.6300 um** = 13.00 across a 100.63 um channel |
| Cell DELIVERED on the probe window | **8.3858125 um** across, which is **12.00** across the channel. 805.038 / 123.8523 is 6.49998 divisions and blockMesh takes 6 |
| Background | **495.41 x 428.53 x 402.52 um** = 7.7408 x 2^6, 107.13 x 2^2, 100.63 x 2^2 |
| Background divisions | 358 x 98 x 251 = **8,806,084** cells |
| Fin box at background | 116 x 4 x 124 = 57,536 cells |
| Fin box after x64 in x, x4 in y, x4 in z | **58,916,864** cells |
| **Plate + fin band** | **52,950,580 cells** |
| Plus a manifold allowance | **83,480,420 cells** |

Against the delivered mesh: **328,714,251 cells at a median 3.9988 across**. So
**3.94x fewer cells at 3.25x the resolution.**

The broad serpentine and manifold passages measure 2.112 mm and the background gives 4.26 across in
x and 5.25 in z, so they need **2 isotropic levels** on the manifold surface, which brings them to
17.1 and 21.0 across. Isotropic is the right tool there: a 2.1 mm passage does not need anisotropy.

---

## The ceiling, and the machine that does not exist

At the research's measured **1.61 kB per output cell**:

| | Cells | snappy RAM |
|---|---|---|
| The background block alone | 8.8M | **14.2 GB** |
| Fin band + plate metal | 53.0M | **108.9 GB** |
| With the manifold | 83.5M | **134.4 GB** |
| This laptop, at 13 GB available | **8.1M** | 13 GB |

So **even the coarse background does not fit on this laptop**, and the full run needs a VM with
about 160 GB. `mesh-bench` was handed back and its disk archived, so that machine does not exist
yet. Window probes stay here; the run goes to a box that has to be provisioned, and the three-point
RAM ladder must be re-measured on it before the real run rather than carried over.

`gmshToFoam`'s 970 bytes per cell does not apply to this route: snappy writes `polyMesh` directly.

Parallel snappy may not be usable at all. `RESEARCH_BOUNDARY_LAYERS.md:977` has it aborting in
`fvMeshDistribute::findNonEmptyPatch` on a region whose only patches are mapped or coupled, which
is exactly the enclosed chip region, and `:984` has `reconstructParMesh -overwrite` returning exit
1 in this build. So plan serial and treat any parallel gain as a bonus.

---

## What is carried into Phase 2, and what is still open

**Carried in as decided:**

- One root case, three region directories, cut by `splitMeshRegions`.
- The across-channel count is a chord scan, measured by the engine, never a mean-edge-length
  division.
- The background must land on real geometric planes in every COARSE direction. Measured: putting
  the y faces on the band took the channel floor from **50 um** off the CAD OUT OF THE WALL
  PATCH ALTOGETHER, onto the domain boundary - so the 59 nanometres that followed is a
  sidewall figure. What it genuinely bought is quality: Mesh OK, average non-orthogonality
  18.98 to 11.15, max skewness 12.83 to 2.76,
  and turned a failing mesh into Mesh OK with 100% hexahedra.
- `minVol` from the cell, never the shipped absolute 1e-13 which is 2,156,011x too large here.
- `writePrecision 12`, because snappy refuses to start at the default 6 on this geometry.
- The only verdict line in a snappy log is the final `Finished meshing ...`.

**Still open, in the order they bite:**

1. **No machine.** 160 GB, serial, and nothing is provisioned.
2. **Quality on the angled segments.** 317 highly skew faces of 3,665 on a window centred at
   23 deg, against 0 of 4,766 on an axis-parallel one. The walls are in the right place either way;
   this is about whether a conjugate case converges on them, which is the customer's actual bar.
3. **The chip interface extent** is 2.02x uncertain: `chip.ecxml` makes the chip body
   70.0 x 78.6 mm and the TIM that bonds it 49.9 x 59.2354 mm.
4. **The manifold allowance is an allowance**, not a measurement. Its worst case, 2 isotropic
   levels over the whole 9.336 mm slab, is 126.5M cells on its own.
5. **Non-commensurate cells are untested.** Both cells ever run, 7.7408 (pitch/26) and 15.48
   (pitch/13), were commensurate with the pitch, and the walls came out identical to 0.01 um at
   both. That points at the snap, not commensurability, setting the width.
