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

**A conformal interface needs one plane where both materials meet, and there was not one.** The
overlap also put the 20 um slab inside BOTH closed surfaces, which is the nested case that floods
OpenFOAM with `already marked as being in zone ...` once per cell.

## ANSWERED, and it was never a question for the customer

This section used to offer three readings and say only Corintis could pick one. That was wrong.
**The overlap is ours.** Measured by `devtools/semiconductor/register_chip.py`:

| | |
|---|---|
| `chip_fit.stl` | y 16.581178 .. 20.130178 mm, extent **3.549000248 mm** |
| the ECXML's SOLID stack, `chip_solder.3.1`.lo to `TIM_ASIC.1`.hi | z 3.600 .. 7.149 mm, extent **3.549000 mm** |
| agreement | **0.25 nm**, at both ends under one translation |

So the STL is a correct model of the solid stack and nothing else. The ECXML's own model top is
z **7.171 mm**, 22 um above the TIM, and that 22 um is the 2D heat-source footprints (`AID.1`,
`XCD0.1`..) carrying Icepak's **1 mm sentinel** in their size along their own normal. They are not
material - the same sentinel the 2D-plate gap rule exists for.

**And the customer's ECXML says nothing about where the chip sits relative to the plate.** Their
file is one part in its own frame; the plate is another. The registration between them was ours,
and ours put the TIM top 19.999221 um inside the plate. Translating the chip down by that amount
puts the TIM top exactly on the plate's bottom face: **one plane, to 0.000000 um**, with the same
96 triangles and the extent unchanged to 0.0000 nm.

It is not a bond layer either, and the file says so: `TIM_ASIC.1` is **300 um** thick, not 20, and
it is already in the stack.

**What the fix bought beyond the interface.** The 20 um had been forcing a 19.978 um blockMesh band
- one row against a 495.8 um cell, an aspect ratio of 25 - and it was costing the DEPTH AXIS its
commensurability. With the chip registered, the fin-field plan's y grid fit goes from **-0.58% to
+0.01%** and the operator harness's grid-fit line stops saying "the domain does not divide
onto this background". (That line was `plan.refuse_for_grid_fit`; it had no caller in `src/`
and now lives in `devtools/semiconductor/bodyfit_engine_three.py`, where the window is typed.
The product's own path is exact by construction - see `plan.commensurate_domain`.)
One placement error was quietly spoiling the third axis.

The refusal text in `plan.refuse_for_depth_planes` used to name this band as a fault in the
customer's CAD. That refusal is **deleted** (16 Dec 2026): it had no caller in `src/`, it fired on
every banded plan this route builds - the delivered plate included - and every band it could fire
on is one the stack meshes FINER than asked, because `plan.bands` rounds rows up. The band itself
is still reported, by `Plan.bands` (`thin`) and `Plan.describe` (`THIN`), and where it came from is
recorded here.

## What this changes

- The "chip interface extent is 2.02x uncertain" item is **closed**: it is 49.900 x 59.235 mm,
  measured, and `BODY_FITTED_PLAN.md:120` needs correcting.
- The question to Corintis narrows from "which footprint" to "what is the 20 micron overlap".
- The three-region build puts its cell plane at **y = 20.110179 mm**, which is also exactly the
  plate envelope's own bottom face, so snappy snaps nothing there - the same trick that took the
  channel floor from 50 um off the CAD to 59 nanometres.
