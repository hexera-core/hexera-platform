# Three regions: the deliverable shape, built

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.

2026-11-30. Reproduce with `.venv/bin/python3 -I /home/rehaan/af/three2.py /home/rehaan/af/tri3`.

Every mesh this route had produced was **two** regions. Corintis asked for the plate and the chip
meshed separately and conformal at their interface, so three is the deliverable shape and two was a
rehearsal. It now builds.

```
zones    fluid 5,824, chip 3,328, solid 17,472   (sum 26,624 - every cell zoned)
split    Number of regions: 3   ->  constant/{chip,fluid,solid}/polyMesh
         interface 1<->2   832 faces
         interface 0<->2 1,200 faces
check    26,624 cells, 100% hexahedra, 0 polyhedra, Mesh OK
         max aspect 35.34, average non-orthogonality 10.18, max skewness 3.35
```

Both interfaces conformal, measured:

| Interface | Faces each side | Area, relative | Worst face-centre distance | Tolerance |
|---|---|---|---|---|
| `fluid_to_solid` / `solid_to_fluid` | 1,200 | 5.814e-16 | **1.041e-17 m** | 1.797e-15 |
| `chip_to_solid` / `solid_to_chip` | 832 | 2.916e-15 | **7.758e-18 m** | 1.084e-15 |

`solid` carries both `solid_to_chip` and `solid_to_fluid` as `mappedWall`, which is the shape
`chtMultiRegionFoam` reads.

---

## The structural question this answers

The documented trap is that two **nested** closed surfaces each carrying `cellZoneInside inside`
make every inner cell a member of both, the later dict entry wins, and OpenFOAM floods
`already marked as being in zone ...` once per cell. That is why the two-region recipe zones ONE
surface and makes the metal by complement.

Coolant and chip are **disjoint** - coolant from y 21.610 up, chip from y 20.130 down - so the
hypothesis was that each can carry its own zone with the metal as the complement of both. The run
reports the flood line count directly:

> the nested-surface flood line appears **0** times

So **the rule is not "one zoned surface". It is "no zoned surface may contain another."** Disjoint
surfaces zone independently. The metal is still the complement, now of two zones rather than one:

```
{ name metalCells; type cellSet;     action new;    source zoneToCell; zones (fluid chip); }
{ name metalCells; type cellSet;     action invert; }
{ name solid;      type cellZoneSet; action new;    source setToCellZone; set metalCells; }
```

---

## Two things a first attempt got wrong

**Clipping the chip surface destroys it.** `chip_fit.stl` is 96 triangles for a 70 x 78.6 mm part,
so its top face is TWO triangles spanning the whole footprint. Clipped to an 0.8 mm window it is a
flat plane and not a closed surface, and snappy has nothing to be inside of: the first attempt got
zero triangles after clipping. The surfaces go in **whole**, exactly as the two-region recipe does.

**A uniform y block cannot land on three arbitrary planes.** The first attempt summed three division
counts and spread them uniformly, which put the interface **24,977 nm** from the nearest cell face -
and the entire reason the channel floor went from 50 um off the CAD to 59 nanometres is that a coarse
direction lands on a real plane. So the cell is **derived from the planes**:

```
y cell = (coolant ceiling - chip interface) / 28 = 107.1365 um

  chip/metal plane         0.000 nm from the nearest cell face
  metal/coolant plane     88.500 nm
  chip top face       19,999.000 nm   <- the 20 um interpenetration, see below
```

28 works because the two measured gaps happen to be 1.499999 and 1.500022 mm, 177 nm apart, so a
single uniform block can land one exactly and the other within half the difference. Getting both
exact needs a multi-block blockMesh, and 88.5 nm is 0.08% of a cell, so it is not worth one yet.

---

## The 20 micron interpenetration decides where the interface lands

Measured off their own surfaces:

| | Plane | Faces | Area | Footprint |
|---|---|---|---|---|
| Plate envelope, bottom face | y = **20.110179 mm** | 67 | 3462.4070 mm2 | the whole plate |
| Chip, top face | y = **20.130178 mm** | 2 | 2955.8463 mm2 | **49.900 x 59.235 mm** |

The chip pokes **19.999 um** into the plate, so there is no single plane where the two materials
meet. The mesh therefore puts the chip/metal interface on the **chip's top face at 20.130178**, not
on the plate's bottom at 20.110179, because the chip surface is what carries the zone. That is
correct behaviour on this CAD and it may not be the intended geometry.

**The extent question is answered by the CAD, and both of our figures were wrong.** The chip's
mating face is **49.900 x 59.235 mm**, which is the `TIM_ASIC.1` footprint from `chip.ecxml`
(49.9 x 59.2354 mm) to four decimals. The **70.0 x 78.6 mm** figure is the chip BODY's bounding box,
which overhangs. `BODY_FITTED_PLAN.md`'s **49.8 x 54.8 mm** is wrong in both dimensions.

Cross-check: the plate's bottom face measures 3462.4070 mm2 against the 3465.0000 mm2 footprint the
STEP sections gave for the fin band. 0.07% apart, independently measured.

**One question for Corintis**, narrower than before: the chip and plate surfaces interpenetrate by
20 um. Is that a deliberate modelling interference, is the chip 20 um too tall in this export, or is
the 20 um meant to be a bond layer? The first two give the same mesh and do not block the work. The
third makes it a fourth region.

It is **not** the TIM: `chip.ecxml` makes `TIM_ASIC.1` 300 um thick.

---

## What this changes in the engine

`dicts.snappy` takes ONE surface and one zone. The three-region shape needs **a list** of
(surface, zone) pairs, with the complement taking a list of zones, and a check that no zoned
surface contains another - which is the rule, stated as a rule, rather than the "only one surface"
workaround. `native.stages` then emits one `surfaceFeatureExtract` entry per surface.

Until that lands, `/home/rehaan/af/three2.py` is the working reference and it reads
`bodyfit.dicts.case_skeleton` and `bodyfit.native` for everything else.
