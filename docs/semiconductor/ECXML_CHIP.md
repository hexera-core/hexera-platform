# The customer's chip ECXML, measured

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.

2026-11-30. `/home/rehaan/corintis_in/chip.ecxml`, md5 `478f6d1e0fb2b2a32395b33ea2749004`.

Reproduce everything here with:

```
.venv/bin/python3 -I devtools/semiconductor/chip_void_probe.py /home/rehaan/corintis_in/chip.ecxml
```

---

## 1. Two findings, and they are not the same finding

Corintis said the file declares fills for two voids in the chip stack and knew the 70 um and 50 um
sizes by heart. We had those voids listed as an open question for them. **It was not a question for
them.** Both fills are declared in the file. One was built correctly; the other was not, and the
one that was not also did damage somewhere else.

| Void | Declared | Built, before | Built, after |
|---|---|---|---|
| 50 um above the interposer metallization | `AID_UF_uBump.1`, declared 5e-05 against a 5e-05 gap | **correct**, 1.427908e-07 m3 | unchanged, 1.427908e-07 m3 |
| 70 um above the substrate | `Interposer_UF_C4.1`, declared `<size><z>0.001</z>` | **0.00% occupancy. Air** | **filled**, 2.069093e-07 m3 |
| The TIM, `TIM_ASIC.1` | 49.9 x 59.2354 x 0.300 mm = 8.867539e-07 m3 | **3.517457e-07 m3, 60.3% overwritten** | **8.867539e-07 m3, whole** |

---

## 2. What was wrong: one rule, in one function

Icepak writes a **sentinel** in a `solid2dBlock`'s size along its own normal. The existing comment
in the size reader already records **3333 metres** having been seen in that field. Our reader took
the declared 1 mm literally and built the C4 underfill **1 mm upward** from the interposer's bottom
face at z = 0.00603, so:

```
z 0.003900 .. 0.005960   chip_substrate.3.1
         70 um GAP               <-- EMPTY. air.
z 0.006030 .. 0.006090   Interposer.1
z 0.006030 .. 0.007030   Interposer_UF_C4.1    <-- 1000 um, straight up through everything
z 0.006090 .. 0.006100   Interposer metallization.1
z 0.006100 .. 0.006150   AID_UF_uBump.1
z 0.006150 .. 0.006849   ASIC.1 / 8x HBM / mold.1
z 0.006849 .. 0.007149   TIM_ASIC.1            <-- 181 um of it eaten
```

**One defect, two consequences, and the second is the worse one.**

1. A 70 um layer of k_z = 16.2 W/mK underfill became air at 0.026, so **623x the resistance**. The
   empty void ended up **78.4%** of the whole chip stack's through-plane resistance, inflating it
   **4.60x**.
2. **535.008 mm3 of the misplaced slab overwrote 60.3% of the TIM**, because an embedded solid wins
   (Icepak, JEP181A 4.5.1). The TIM is the chip-to-plate interface, which is the one surface the
   whole conformal-mesh requirement is about. The build said so in its own notes and nothing read
   them:

   > `Overlap: Interposer_UF_C4.1 overwrite(s) 535.008 mm3 of TIM_ASIC.1 (60.3% of it; the embedded solid wins (Icepak), JEP181A 4.5.1).`

**The rule.** A `solid2dBlock`'s thickness is **the gap its declared plane actually sits against**,
not the number in `<size>`. Implemented as `_gap_against` beside `_plate`, called from both of
`_plate`'s call sites, so the build, the placement, the sidecar, the STEP and the mesh all see it.

It only overrides the declaration when building it as declared **would drive the plate through
other solids**. A plate whose declaration fits its gap is untouched, which is the case the same
file also contains: the 50 um underfill declares its true thickness and comes out right both
before and after.

**The gap is measured against a pre-pass**, `_volume_spans`, not against the parts placed so far.
A gap read off what happens to have been placed already depends on where in the file the plate was
declared. On this file the order happens to work. Relying on that is how the second file breaks.

**The sidecar now reports the box AS BUILT.** It used to write `snapped(o)`, the declared box, in
every region's `objects[].box_m`. With the thickness coming from the gap that would have made the
sidecar a second source of truth disagreeing with the geometry printed beside it, which is the
exact defect class that cost a delivery once already.

---

## 3. What the voids become in the mesh, stated rather than assumed

Measured, not reasoned: `ecxml_place.place` returns `thin_layers == []` and
`thin_layers_meshed == []`, and `ecxml_films.decide` weighs aspect ~45 for the 70 um layer and ~63
for the 50 um one against `MAX_LAYER_ASPECT = 1000.0`, so neither is collapsed to a resistance.

So **both underfills ship as ordinary meshed solid regions**, and at the body-fitted target cell of
6.7 to 8.4 um they get about 9 and 6 cells through thickness, which is comfortable.

**But the mesh does not carry their anisotropy, and that has to be said.** `orthotropic` appears
once in `src/` outside `cad/ingest`, at `application/thermal_view.py:313`. No engine reads it. Both
underfills are strongly anisotropic:

| Layer | Material | k_x | k_y | k_z | Ratio |
|---|---|---|---|---|---|
| 70 um, C4 | `Interposer UF` | 0.5 | 0.5 | 16.2 | **32x** |
| 50 um, uBump | `AID_UF.1` | 0.54 | 0.54 | 24.3 | **45x** |

An isotropic average would be wrong in both directions. So the handover says: these ship as
**separate named cell zones** so the customer can assign an orthotropic k per zone, and we do not
set it because we deliver the mesh and they build the case.

---

## 4. The power map is not in this file

| | |
|---|---|
| `<powerDissipation>` elements | **44**: 17 on `solid3dBlock`, 2 on `solid2dBlock`, 25 on `source2dBlock` |
| Non-zero | **0** |
| Total | **0.00 W** |
| Other power-bearing field | none. `powerDissipation` is the only one, and the XML has no attributes anywhere |
| The file's root `<name>` | **`dfsi_units W_m2`** |

The 25 `source2dBlock` elements ARE the 25 heat sources, and they carry geometry: location, size,
plane +xy. So **the footprints are the operating case and the watts are not in the file.** The root
name reads as a companion DFSI power map in W/m2 that we do not have.

`CORINTIS.md` and `BODY_FITTED_PLAN.md` both said "the 25 heat sources are the operating case. Not
placeholders". Half of that is right. The half that is wrong **blocks Phase 3**, because the
acceptance test is a converging conjugate case and a conjugate case needs a heat load.

**This is NOT the same situation as the voids.** The voids are declared in the file and our reader
dropped one. The powers are genuinely absent. One is ours, one is a question for them.

---

## 5. The file, as a census

954 elements, root `neutralXML`, producer Icepak, **no attributes anywhere**, no `solutionDomain`
and no `ambientConditions`, so the domain is the bounding box of every object, z 0.003600 to
0.007149 m, and the one fluid region `air` is 3.2356e-06 m3.

| Objects | Count |
|---|---|
| `solid3dBlock` | 17 |
| `source2dBlock` | 25 |
| `monitorPoint` | 7 |
| **`solid2dBlock`** | **2** - not in the previously recorded census, and the entire subject of this work |
| `assembly` | 6 |

**33 declared materials, only 11 referenced.** The 22 unused ones include near-duplicate pairs that
differ by real numbers and are easy to pick wrongly:

| Used | Unused look-alike |
|---|---|
| `Silicon (Pure)` rho 2300 | `Silicon(Pure)` rho 2330 |
| `Wafer bond mat` k = 2 | `Wafer bond material` k = 7.5 |
| `HBM_eff.mat` k_z = 12 | `HBM_eff.mat.1..8` at k_z 10 / 14 / 12 |

No material is referenced-but-undeclared and `model.ignored_elements` is empty, so **the reader
ignores no element in this file. The defect was interpretation, not coverage.**

`monitorPoint` `inlet` and `outlet` (x = 0.051, z = 0.03079 m) are correctly dropped as outside the
chip domain: they belong to the system model, not the chip.

---

## 6. The chip footprint, which contradicts the requirements doc

| Source | Footprint |
|---|---|
| `chip.ecxml` `solid3dBlock` `chip_solder.3.1` and `chip_substrate.3.1` | x 0.07, y 0.0786154 m = **70.0 x 78.6 mm** |
| `/home/rehaan/clean_stl/chip_fit.stl` | matches the above |
| `TIM_ASIC.1`, the bonded layer itself | **49.9 x 59.2354 mm** |
| `BODY_FITTED_PLAN.md:120` | 49.8 x 54.8 mm |

So the chip BODY is 70.0 x 78.6 mm and the TIM that bonds it is 49.9 x 59.2 mm. Neither is the
49.8 x 54.8 mm our own requirements doc states, and the difference matters because a conformal
interface needs a cell plane at a known extent. **Ask them which is the bonded interface.**

---

## 7. The gaps the build reports, before and after

| | Smallest gaps it listed |
|---|---|
| Before | 70 um (`Interposer_1` / `chip_substrate_3_1`), then a **false 10 um** between `Interposer_1` and `AID_UF_uBump_1` that is in fact completely full of `Interposer_metallization_1` (Cu, z 0.00609..0.00610). `tolerances_m.smallest_gap` named that false gap as the smallest in the model |
| After | 50 um (`Interposer_metallization_1` / `mold_1`), then 60 um, then 120 um. The 70 um void is gone from the list because it is now filled |

**Still open:** an unoccupied gap between two solids of a declared stack should be a HELD item that
says so, not a line in a report nobody reads. The existing fill check cannot catch it: "solids plus
air fill the domain to 0.0e+00" already passed on this file, because air is a legitimate fill. The
gap data is already there, in `sidecar["thin_gaps"]` and in `build_report`, which said

> `Smallest gap between parts: 70 um (air between Interposer_1 and chip_substrate_3_1)`

all along. Raising it into a gate is the remaining work.
