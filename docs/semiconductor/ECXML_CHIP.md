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

## 8. The rule was right about one file and wrong about ten other shapes

30 Nov 2026. The gap rule above was written against this one chip and it is correct on it, which
the five real-file tests still prove. Then I built ten configurations this file does not contain
and measured every one of them against the version that shipped.

| configuration | was | is |
|---|---|---|
| the void is BELOW the plane, open air above | **the void left as AIR**, plate built upward | filled |
| the plane is INSIDE a solid | the declared box **cut 33.3% out of that solid** | not built, with the reason |
| two plates declared in ONE gap | they came out **SWAPPED**, each in the other's place | each in its own |
| a 3333 m sentinel in a real 70 um gap | **dropped from the mesh** | filled |
| a 200 um wide plate with a 1 mm sentinel | **dropped from the mesh** | filled |
| a plate under a HEAT SINK base | **66.4% of the sink overwritten** | sink whole |
| a plate under an ENCLOSURE floor | **30.2% of the enclosure overwritten** | enclosure whole |
| a plate in a CYLINDER's bbox corner | a gap measured against **air** | measured against the ellipse |
| `-xy` with room on both sides | built on the **+** side | built on the `-` side |
| equal gaps on both sides | resolved upward **in silence** | the sign, and the note says so |

**THE SIGN OF THE PLANE IS NOT AN INSTRUCTION, and this file is the proof.** Both its
`solid2dBlock`s are declared `+xy` and they need OPPOSITE sides: `AID_UF_uBump.1`'s void is above
its plane and `Interposer_UF_C4.1`'s 70 um void is below it. Every 2D object in the file is `+xy`,
so the sign names the plane family and not a direction. A fix that honoured the sign would have
broken the only real file we have, which is why I measured the file before designing the rule
rather than after.

So the geometry decides wherever it can and the sign only breaks a tie the geometry leaves:

1. the declaration **is** a gap exactly, on one side only: that is the void it was drawn for;
2. it **fits** one side and not the other;
3. it fits neither, so it is a sentinel, and exactly one side has a gap to fill;
4. nothing above decides it: the sign's side, and the note says the file was ambiguous and prints
   both gaps.

### Four mechanisms, not ten defects

**Only the up gap was ever tested.** The trigger was `thickness > up + noise`, so a declaration
that fitted the open air above was kept even when the void below was exactly its thickness. And
when it did fire it took `"up" if up >= down else "down"` - the LARGER gap - which is backwards for
a sentinel whose other side is open to the domain.

**A side the domain closes was read as a gap.** `_gap_against` returned two distances and nothing
about what closed them, so "70 um of void" and "2 mm of room" were the same kind of answer. It
returns a `_Gap` now, which carries whether each side is bounded and by what, and the note says
which.

**Three kinds of material were invisible.** An enclosure contributed nothing, although its wall
slabs are material; a heat sink's blocks were skipped by name, because the main loop skips them to
GROUP them and the skip was copied into the span pre-pass; and a cylinder contributed its BOUNDING
BOX, whose four corners are air. A cylinder's span is marked elliptical and tested with the exact
rectangle-meets-ellipse test, not an inscribed box - an inscribed box would read the gap too LARGE,
which drives a plate through the post instead of under-sizing it.

**The span test ran before the gap rule.** `thickness <= span` compared the DECLARATION against
the smallest cross size, so the most extreme sentinel never reached the rule written for it: 3333
metres into a real 70 um gap was dropped, with a note asking the customer to "give it its real
thickness in the authoring tool" - asking them to correct the authoring tool's own sentinel. It now
asks whether the thickness that will be BUILT is thinner than the plate is wide, which is what "a
plate is thinner than it is wide" always meant.

### Two plates in one gap was the worst of them

A wrong thickness is a rounding question. Two materials in each other's places is a different
thermal stack, and the only report was a benign-sounding overlap note.

In a 100 um gap, a plate declared at the floor and a plate declared 60 um above it: `_volume_spans`
held no plates at all, so each was invisible to the other, both measured the whole 100 um, and the
upper one took the larger gap - downward - landing exactly on the lower one's territory. The lower
one then had 60 um cut out of it by the overlap rule.

The fix is that **a plate's own declared plane is a boundary for the other plates' gaps**, which is
not circular: a plane is a surface the file states and it never depends on how any plate was sized.
That is why both file orders now give the same answer, which is checked on its own, because an
order-dependent answer is a different kind of defect from a wrong one - it cannot be reproduced
from the file alone.

### Verified

`tests/unit/cad/test_a_2d_plate_lands_on_the_side_of_its_plane_the_stack_puts_it.py`, 17 tests, of
which **15 fail on the commit before and 14 of those for behavioural reasons** rather than because
a name is new. The two that pass on both are the ones that were already right: order independence
(it was order-independent and wrong in both orders) and a zero-thickness plate staying a baffle.

The eight tests in `test_the_fill_a_2d_block_declares_lands_in_the_gap_it_belongs_to.py` all still
pass, including the five that build this customer's real file. The rule is unchanged on it to the
last digit.

### The corpus caught one I got wrong

A differential run over the whole `.ecxml_lab` corpus - 34 files, built with both versions, every
solid box compared - moved exactly one: `shipped/ducted_board.ecxml`'s 1 mm shield, by a
millimetre. My first rule required a SOLID on a side before the declaration could be said to fit
there, so a shield declared at y = 30 mm with 90 mm of domain above it and a 16.5 mm bounded gap
below was pushed DOWN into the bounded gap. The same mistake appeared twice: in the "fits one
side" rung, and again in the sign tie-break, which left the sign's side whenever it was merely
unbounded.

**A side the domain closes is unmeasured, not unavailable.** A plate can sit in open air. "Fits
one side and not the other" has to mean the other side is too SMALL, and the sign's side is
abandoned only when the plate does not fit there and does fit the other.

With that corrected the corpus is **identical to the previous version on all 34 files**, and the
only difference in the whole output is one added note: the shield now says that nothing in the
model decided which side its material lies on. All ten of my hand-built cases missed this, so both
halves are tests of their own, named for being my regression rather than the rule's.

### The gap is not one number over a whole footprint

The 15-agent audit of this rule ran 113 probes over eight lenses and returned 47 measured findings.
Most are the ten above. Four were not, and three of those are a single mechanism: **the gap was
measured as if a footprint had one gap.**

| configuration | was | is |
|---|---|---|
| a post overlapping a 10 mm plate by **10 um** | the **whole** layer built at 10 um where 99.9% of it had 500 um | 500 um, and the 0.1% ceded |
| a 0.1 mm pin **crossing** the plane over 1% of the footprint | the whole plate read as buried and **vanished from the mesh** | built, and the pin keeps 77% of itself |
| half the footprint at 70 um, half at 500 um | 500 um, which **overwrote 43% of the lower lid** | 70 um, both lids whole, the note says the gap varies |
| a **3333 m sentinel on a domain face** | `thickness_m: 3.333e+09 um` of aluminium shipped as a conducting wall, **no warning anywhere** | refused as a thickness, with a warning |

**The share of the footprint a body covers is the weight.** Each body's gap is taken with the share
of the plate it lies over, and the plate takes **the thinnest gap that covers half of itself** -
the only choice that cannot overlap what the plate mostly faces. The same half decides whether the
plane is "inside a solid": one pin crossing 1% of a plate is not a buried plate.

Half is the only non-arbitrary bar available here, and it earned its exactness: an exact
half-and-half split fell through a strict `>` to the THICKER gap, and the plate then overwrote 43%
of the lid it was supposed to sit under. It is `>=`.

**A wall patch's thickness is a claim too.** That path returns before the gap rule, because there
is no gap outside the domain to measure against, so a sentinel there cannot be corrected - only
refused. The test is the plate's own width: a wall thicker than it is wide is not a wall thickness.
No bar is invented, and the real file's 50 um on a 50 mm plate is nowhere near it. The patch now
carries `thickness_is_usable: false` and a reason, and the customer's own warning list says so,
where before it said only "-z: walled (wall)".

### What this cost, and what it leaves open

A pin crossing a plate's plane now pierces the plate rather than deleting it, and the **overlap
rule gives the plate the 1% it crosses**, so the pin loses 23.3% of itself. A 7 mm3 declared layer
against 0.07 mm3 of a pin is the right trade, and it is reported, but **it is the overlap rule
choosing by file order and not this rule choosing**. A pin through an underfill should make the
layer go around it. `_resolve_overlaps`'s precedence for a plate whose thickness this rule derived
is a question of its own and is left open on purpose.

**A 200 nm gap still becomes a 200 nm layer.** An export rounding artifact and a real 200 nm film
are the same thing in the file, so there is nothing to measure that tells them apart. The note
states the thickness it built, and no bar is invented to guess. The real chip's 50 um underfill on
a 50 mm plate is 1/1000 of its width, so any aspect-ratio bar tight enough to catch 200 nm would
have caught the one layer we know is right.

### And six the completeness critic found, five of them in the fix itself

The audit's last agent asked what its eight lenses had missed, ran 23 cases of its own, and
archived the tree it measured against so it could re-run every case on both: **all six produce
byte-identical geometry on the frozen and the live tree**, and **none of them touches the real
customer file**, which it verified object by object.

| configuration | was | is |
|---|---|---|
| two blockers overlapping **each other** in plan, 40% + 40% at 70 um and 600 um | shares ADDED to 0.8, bar crossed, **the farther gap taken**: 85.8% of a 4 W block replaced | 70 um, the block whole |
| a standoff crossing **51%** of a plate | the whole plate deleted, told "its plane lies inside X, so there is no gap for it on either side" | still not built, and the sentence says **51% buried and what the other 49% faces** |
| a plate **flush between two solids** | told its plane "lies inside" the thing resting on it | told what is flush above and below, and asked for a void |
| two sentinel plates on the **two faces of one void** | both took the whole void; grease won the overlap, the **solder layer was dropped** under "precedence", and in the PLACED path both occupied the same 84 mm3 | **both refused**, naming each other and the gap |
| a **zero-thickness** plate, "not in the mesh" | bounded a real bond line: half a declared TIM shipped as air | no volume, no boundary |
| a plate hanging **out of the air box** | every blocker a minority of its DECLARED footprint, rule off, 1 mm kept against a 70 um void | footprint clipped to the domain first |

**THE FOOTPRINT IS AN ARRANGEMENT NOW, NOT A SUM OF SHARES.** Each body's share was its own
rectangle ratio of the plate, and two bodies that overlap *each other* were both counted in full,
so the total stopped being the fraction of the plate covered by anything. The footprint is cut
into the rectangles the candidates' own edges make, each piece takes the nearest gap over it, and
the vote is **over the blocked area and not over the whole plate**: the open part of a footprint
faces no solid, so it has no gap to vote with. That is the same half, asked about the right
denominator - a 10 um sliver over 0.1% of a plate still loses, because 0.1% is not half of
anything.

**A RIVAL THAT DIVIDES NOTHING IS THE REFUSAL CASE.** Two planes 60 um apart *inside* a 100 um
void genuinely partition it, and there the other plate's plane is what bounds my gap. A plate
sitting *on* the solid that already bounded me gives the same number the solid gave, so neither is
a boundary for the other and both are sized to the whole void. The file does not say how that void
divides, so neither does this: both plates are refused, each naming the other, and because the
detection is symmetric the answer does not depend on file order.

**The sixth, and I had written down the wrong fix for it.** `ecxml_place._closing` slides a plane
so the neighbour of a collapsed thin layer grows into its place, keyed by COORDINATE, so it catches
every face on that plane - and it runs before the gap pre-passes. Measured: a 0.3 um barrier
collapsed in one stack slid an unrelated pad's face 20 mm away, and the bond line above that pad
came out **69.7 um in `place()` against 70.0 um in `build()`**.

I had noted that the move should be keyed by object. It should not: the coordinate keying is
exactly what makes the collapse conformal, because the neighbour has to grow into the plane the
layer vacated, and `ecxml_films` already guards the collateral at 1% of any part's thickness.

**The fix is two frames, and each answers what it is entitled to.** A plate's THICKNESS is a
reading of the stack the customer declared, so `_volume_spans`, `_plate_planes` and `_gap_against`
all read the boxes as the file gives them, before any collapse. The POSITION follows the mesh, or
the plate would overlap the neighbour that grew. Both paths say 70 um now, with identical notes,
and the plate sits on the face the mesh actually has.

What is left belongs to the collapse's own design: the plate keeps its 70 um and therefore reaches
0.3 um into the lid above, because the floor under it moved up and the void in the file did not.
Bounded by `MOVE_THICKNESS_SHARE`.

**Verified:** 35 tests in
`tests/unit/cad/test_a_2d_plate_lands_on_the_side_of_its_plane_the_stack_puts_it.py`, 8 of them
failing on the commit before. The `.ecxml_lab` corpus is identical to the branch's first commit
across all 34 files, and the real chip's three region volumes are unchanged to the digit with the
same two `not_built` rows (`inlet` and `outlet`, outside the solution domain, on both versions).
