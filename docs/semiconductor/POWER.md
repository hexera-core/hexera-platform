# The chip's heat load: decided, because their file carries none

1 Dec 2026. Their file has the heat-source FOOTPRINTS and no watts, so a load had to be chosen for
a conjugate case to run at all. **Every number below is an assumption. Not one watt came from the
customer.**

## What the file does and does not say, re-measured two ways

Walking the raw XML and again through the repo's reader: **954 elements, 44 `<powerDissipation>`
elements, every one the literal `0`, and zero XML attributes anywhere in the document.**
`powerDissipation` is the only power-bearing field, so there is no watt figure and no field that
could hold one. The root `<name>` is **`dfsi_units W_m2`**, which names a companion DFSI power map
in W/m2 that we do not have. **This whole exercise is a stand-in for one missing file.**

## The 25 sources, and the part they describe

| group | count | footprint each | area | z |
|---|---|---|---|---|
| `AID.1` | 1 | 25.5290 x 56.4342 mm | 1440.709 mm2 | 6.1550 mm |
| `XCD0.1` .. `XCD7.1` | 8 | 10.4111 x 10.2144 mm | 106.343 each | 6.1710 mm |
| `HBM_A.1.1` .. `HBM_H.1.1` | 8 | 3.2000 x 8.9000 mm | 28.480 each | 6.1500 mm |
| `HBM_A.2` .. `HBM_H.2` | 8 | 2.8000 x 8.9000 mm | 24.920 each | 6.1500 mm |

**THE AREAS DO NOT ADD UP, AND THAT MATTERS.** All **8 of 8** XCD footprints lie FULLY inside the
AID footprint in plan, 16.0 um above it: they are stacked planes, not disjoint patches. So the
naive sum of 2718.654 mm2 double-counts, and the **unique plan-view heated footprint is
1867.909 mm2**. Checked by an exact rectangle arrangement over all 25.

**The names are AMD's own nomenclature**: AID = Active Interposer Die, XCD = Accelerator Complex
Die, 8 XCDs, 8 HBM stacks A-H. There is **no XCD solid** - `ASIC.1` is one lumped silicon block
holding both source planes at physically correct depths, the XCD plane exactly at the bottom of
`Wafer bond.1`, which is where a face-down hybrid-bonded XCD's active layer sits. The measured
106.343 mm2 per XCD source against AMD's published **110 mm2/XCD** is a 3.3% match, consistent with
the source being the active area inside the die. **That identification is an inference from names
and dimensions; the labels could be the customer's own.**

## The load

**1000 W total.** It is a published AMD TDP for two SKUs in this exact 8-XCD/8-HBM family (MI325X,
MI350X air); it is IRDS' own 2026 figure for a high-end GPU socket, which is an independent
roadmap anchor on the same number; it is the OCP OAM module design point; and Corintis' own
literature uses "has exceeded 1 kW" as its anchor. It is the midpoint of the published
**750-1400 W** band, so being wrong costs 1.4x either way rather than 1.9x. Deliberately round, so
nobody mistakes it for a derived result.

**Split weighted, not by area.** Uniform-by-area is wrong here and the file shows why: it would
give the AID 529.9 W and the eight XCDs only 312.9 W, because the lumped AID rectangle is 1.7x the
XCD area. HBM share **27.3%** is HIR's own 2026 8-stack module row. XCD share of the remaining
compute, **80%**, has no published source and is chosen because the XCDs hold the compute and the
AID the cache, memory controllers and SerDes.

| block | power | per unit | flux on its own source area |
|---|---|---|---|
| 8 x XCD | 581.8 W | 72.7 W/die | 68.4 W/cm2 |
| AID | 145.5 W | | 10.1 W/cm2 |
| 8 x HBM | 272.7 W | 34.1 W/stack | 63.8 W/cm2 on the strips |
| **through-thickness at an XCD** | | | **78.5 W/cm2** |
| averaged over `TIM_ASIC.1` | 1000 W | | 33.8 W/cm2 |

**It fits the published band.** 78.5 W/cm2 sits inside OCP's measured 50-90 W/cm2 accelerator band,
beside their H100 at 86.0 and MI300X at 73.7. At 1400 W it is 109.9, near Blackwell Ultra and Vera
Rubin, which is the right place for a 2026 direct-liquid part. Corintis' own Glacierware case
(~114 W/cm2 average with 400 W/cm2 hotspots) brackets the 1400 W row. Nothing here approaches
van Erp's 1.7 kW/cm2 and nothing should: that is a 0.08 cm2 GaN device, not a reticle-scale die.

**If only one case is affordable, run 1400 W.** It is a published AMD direct-liquid TDP, the file
carries `inlet` and `outlet` monitor points so a liquid plate is the intended context, and a
cooling qualification should be sized to the worst published case.

## THE MESH DOES NOT DEPEND ON THE POWER

For a single-phase conjugate case with temperature-independent properties the flow field is
decoupled from the energy equation, and the energy equation is **linear in the source term**:
double the watts and every temperature RISE doubles exactly. The thermal boundary layer's
thickness, and so the near-wall cell count, is set by Reynolds and Prandtl and not by the flux
magnitude.

**So the missing watts never blocked the mesh**, and they do not block it now. The mesh is valid
across the whole 750-2000 W span. What the number changes is on the solver side:

- **property feedback**: water's viscosity roughly halves from 25 to 60 C and silicon's k falls, so
  the linear scaling is first-order only; at 2x, re-solve with temperature-dependent properties
  rather than scaling;
- **the verdict, not the geometry**: at 2000 W the stacked XCD flux is 157 W/cm2, crossing HIR's
  170 W/cm2 single-phase water figure, and the HBM at 68.2 W/stack against its **85 C** limit
  (against 100 C for logic) becomes the binding constraint before the compute die does;
- **boiling**: above roughly 2x it may not be single-phase at all, which is different physics on
  the same mesh.

Sensitivity of the split itself is small and measured: moving the XCD share from 70% to 90% moves
the stacked flux only 75.0 to 82.0 W/cm2, +-4.5%. **The total is what carries the uncertainty**,
at -25% / +40% on 1000 W.

## What to ask them, in priority order

1. **The DFSI W/m2 power map their own root `<name>` points at.** That is the real answer and it
   exists somewhere.
2. Total package watts, and whether the SKU is the 750, 1000 or 1400 W part.
3. The XCD / AID / HBM split and the per-stack HBM watts.
4. **Which footprint is the bonded interface** - `TIM_ASIC.1` at 49.9 x 59.2354 mm or the substrate
   at 70.0 x 78.6154 mm. Unlike the power, **this one does block geometry.**
5. Junction limits (100 C compute / 85 C HBM assumed from their own preprint), inlet temperature
   and flow rate. None are in this file either.
