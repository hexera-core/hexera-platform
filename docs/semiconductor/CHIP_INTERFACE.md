# The chip-to-plate interface, measured off their own CAD

2026-11-30. Reproduce with `.venv/bin/python3 -I /home/rehaan/af/interface.py`.

## The extent question is answered by the CAD, and both of our figures were wrong

| Surface | Plane | Faces | Area | Footprint |
|---|---|---|---|---|
| Plate envelope, bottom face | y = **20.110179 mm** | 67 | **3462.4070 mm2** | the whole plate |
| Chip, top face | y = **20.130178 mm** | 2 | **2955.8463 mm2** | **49.900 x 59.235 mm** |
| Coolant, floor | y = **21.610178 mm** | 9,230 | 717.8847 mm2 | the fin field |

**The chip's mating face is 49.900 x 59.235 mm.** That is the `TIM_ASIC.1` footprint from
`chip.ecxml` (49.9 x 59.2354 mm) to four decimal places. The **70.0 x 78.6 mm** figure is the chip
BODY's bounding box - `chip_solder.3.1` and `chip_substrate.3.1` - which overhangs the mating face.

So `BODY_FITTED_PLAN.md`'s **49.8 x 54.8 mm** is wrong in both dimensions, and so was my reading
that the body size and the interface size were rival candidates. They are different faces of the
same part, and the CAD says which one touches the plate.

Cross-check: the plate's bottom face measures 3462.4070 mm2 against the 3465.0000 mm2 footprint the
STEP sections gave for the fin band. 0.07% apart, independently measured.

## The sharper question: the two surfaces INTERPENETRATE by 20 microns

The chip's top face sits at y = 20.130178 mm and the plate's bottom at y = 20.110179 mm, so the
chip pokes **19.999 um** INTO the plate. Two of the chip's 96 triangles are at or above the plate's
bottom face.

**A conformal interface needs one plane where both materials meet, and there is not one.** The
overlap also puts the 20 um slab inside BOTH closed surfaces, which is the nested case that floods
OpenFOAM with `already marked as being in zone ...` once per cell.

It is not the TIM: `chip.ecxml` makes `TIM_ASIC.1` **300 um** thick, not 20.

Three readings, and only they can say which:

1. The 20 um is a deliberate modelling interference to guarantee contact, and the interface belongs
   at the plate's bottom face, **y = 20.110179 mm**.
2. The chip is 20 um too tall in this export and should be trimmed to the plate's bottom face,
   which comes to the same plane.
3. The 20 um is meant to be a bond layer, in which case it is a FOURTH region and not an interface.

**Reading 1 or 2 gives the same mesh**, so the work is not blocked: put the cell plane at
y = 20.110179 mm and clip the chip surface there. Reading 3 changes the deliverable, so it is worth
one question.

## What this changes

- The "chip interface extent is 2.02x uncertain" item is **closed**: it is 49.900 x 59.235 mm,
  measured, and `BODY_FITTED_PLAN.md:120` needs correcting.
- The question to Corintis narrows from "which footprint" to "what is the 20 micron overlap".
- The three-region build puts its cell plane at **y = 20.110179 mm**, which is also exactly the
  plate envelope's own bottom face, so snappy snaps nothing there - the same trick that took the
  channel floor from 50 um off the CAD to 59 nanometres.
