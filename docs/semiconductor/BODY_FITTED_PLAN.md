# Body-fitted route: the plan, end to end

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.
>
> **The plate cell count was corrected again the same day, after the audit.** It is **67,845,128**, priced the way the chain meshes the plate, and that figure supersedes the 52,950,580 in the audit's own table. Section 2 below.

Opened 2026-11-30, after the Corintis call. Supersedes the cfMesh conjugate path, which is
**frozen** — not abandoned for taste, but because two of their requirements are things a Cartesian
octree cannot do at any setting.

---

## 1. Requirements of record

Everything below came from Corintis on 2026-11-30 unless marked. Nothing here is inferred.

| | Requirement | Note |
|---|---|---|
| Walls | **Body-fitted** | Hard, unqualified. cfMesh gives a cut-cell staircase by construction |
| Resolution | **12-15 cells across the fin channels** | Channel measures 100.601 um (median), so a **6.7-8.4 um** cell. We shipped a **25.1578 um** cell at a median of **3.9988** across, with 3.51% of channels at only 3 |
| Structure | Plate and chip meshed **separately**, **conformal** at the interface | Confirmed conformal, not mapped |
| Scope | **The whole plate** | Not a representative section. They run end-to-end sims |
| Physics | Laminar | Re ~34–800, Dh 187 µm |
| Ports | `port_a` = OUTLET, `port_b` = INLET | Confirmed by them, no longer our inference |
| Powers | The 25 heat-source **FOOTPRINTS** are the operating case | **The watts are NOT in the file.** All 44 `powerDissipation` elements read 0; root `<name>` is `dfsi_units W_m2`. Blocks Phase 3 |
| Layers | **Our call** | No count specified |
| Deliverable | **Mesh only** | They build the case |
| Acceptance | **A CHT case converges** | Not checkMesh. No validation data exists or is coming |
| Deadline | Next week, soft | "How much ever is possible is due." Do not trade quality for it |

They would not name their current mesher. Best guess is Simcenter STAR-CCM+ or Fluent
Watertight/Mosaic — both give body-fitted walls with prism layers, which is exactly the pair of
things they asked for.

### Why the quoted "4" caused this

The part has two passage scales and we quoted the worse one as if it were the whole story:

| Passage | Width | Cells across, as delivered |
|---|---|---|
| Broad (serpentine, manifold) | 2.11 mm | **12** |
| Thin (fin channels) | 100.601 um (median) | **3.9988** (median) |

Our own product rule, `engines/passage.py: PASSAGE_CELLS_ACROSS = 13`, sits inside her 12–15
range. The conjugate engine ignores it and sizes from `CELLS_ACROSS_BY_FIDELITY` (4–8), reporting
the shortfall **ungated**. That is the open `passage_resolution` item, and it is the root of this.

---

## 2. Expected size

Measured density from the proven swept route is 10,137 3D cells per mm² of footprint at 2.0 µm
wall, ~13 across, 14 layers through the channel depth.

> **WHERE THE FIN FIELD IS.** Measured off `fluid.stl` inside the fin band y 21.6102 to 23.1102 mm:
> **x −5.9275 to 51.7744, z 16.9096 to 66.9096 mm.** The `--plate` flag used to be
> `36.1,93.8,28.6,78.6`, which is the right SIZE (57.700 × 50.000 against the measured 57.7019 ×
> 50.0000, agreeing to two microns) at an origin 42.03 mm along x and 11.69 mm along z from where
> the fin field starts. That window is 19.81% wetted and holds 20.81% of the fin field, and it
> meshed for five hours and fifty minutes on 2026-12-01 before anyone counted the cells. The
> coolant has to be measured IN THE BAND: it is a manifold running y 21.61 to 58.68 mm whose whole
> bounding box spans x −59.58 to 110.63 mm. `plan.refuse_for_surface_coverage` refuses a domain
> that lies mostly outside something it is meant to zone, in the operator harness; the PRODUCT
> refuses on the pair through `plan.refuse_for_domain_placement` in `preflight.check_plan`, because
> the one-sided floor has it backwards on the real plate - this window scores 20.81% on
> `window_inside` and the DELIVERED plate's own domain scores 18.80%, so a floor on that number
> alone refuses the mesh that shipped and admits the one that wasted the day. What tells them apart
> is that the delivered domain HOLDS 100.00% of the fin field and this window holds 20.81%.

The fin field measures 57.71 × 50.01 mm =
2,886 mm².

| Part | Cells | Today |
|---|---|---|
| Coolant: fin field at 13 across, 14 z layers | 29M | — |
| Coolant at the top of her range + finer z | **40-60M** | 102.6M at 3.9988 across |
| Metal: in-plane spacing it inherits + graded z layers | **26–51M** | 199.4M |
| Manifold + chip, separate volumes | **10–20M** | 15.7M chip |
| **Total** | ~~**~80-130M**~~ ~~**53.0M**~~ **67,845,128** | **317.7M** |

**The part rows and the Total row are on different bases, and only the Total has been re-priced.**
The four part rows are the swept route's own 10,137 cells/mm² density applied part by part, so they
are an estimate off a route that is refuted; they are left as they stand because the split between
coolant, metal and manifold is still the useful thing in them. The Total is `plan.py` arithmetic on
the route that works. It has been wrong twice: ~80-130M came off the Gmsh 2.5D route, and 53.0M was
the uniform background rather than the block stack the chain builds. See "The plate is 67,845,128
cells" below.

**Three times the resolution for a fifth of the cells.** 67.8M against today's 317.7M is 4.7x
fewer. A Cartesian octree pays for a 177 × 101 × 101 mm background block plus the grading shells
needed to step down to the fine cell, which is where today's 63%-metal goes. A snapped or swept
mesh pays only for what is inside the channels, and the metal carries in-plane spacing plus a few
layers through thickness.

**The conversion is the ceiling, not the mesher.** `gmshToFoam` is serial, ASCII MSH2 only, about
102 bytes per 3D cell is the MSH FILE SIZE and not memory; `gmshToFoam`'s measured resident cost is **970 B/cell** on an 8,028,776-cell mesh. Reported trouble past ~80M, comfortable below it. 130M is a ~13 GB ASCII
file. Meshing plate and chip separately — which they want anyway — splits that load.

### The plate is 67,845,128 cells

I would not quote one number for the plate until it was priced the way the chain meshes it, which is
a stack of blocks with one block per measured depth plane and not a uniform background. It is priced
now, and it is one number rather than a range.

| | divisions | cells | peak at 1,610 B/cell |
|---|---|---|---|
| uniform background, as declared | 358 x **98** x 251 | 52,950,580 | 85.3 GB |
| uniform background, padded commensurate | 359 x 98 x 251 | 67,690,010 | 109.0 GB |
| **the block stack, as declared** | 358 x **100** x 251 | **67,845,128** | **109.2 GB** |
| **the block stack, padded commensurate** | 359 x **101** x 251 | **67,960,337** | **109.4 GB** |

The two stack domains land **0.17% apart**, so the padding is free. With the 1.25x margin the
as-declared domain needs **136.5 GB in one process**, and no box is provisioned for it.

Two causes of the 14.9 million the uniform arithmetic was missing:

- **the depth division count is 100 and not 98.** Each band takes a whole number of rows and they
  round UP, because the background cell is the coarsest the surrounding metal may be, and `ceil` on
  four bands adds two rows that `round(extent / background)` does not have.
- **the fine box spans FOUR rows of the fin band and not the three `_centres_in` counts.** The fine
  box's own faces ARE depth planes, so its rows are counted and not guessed. Three rows of the
  delivered 426.898 um background under-cover the 1,500 um band by 219.3 um.

And `refuse_for_memory` was reading the uniform figure, so a plate needing a 137 GB box passed as a
fit on a 107 GB one.

What changed: `Plan.depth_planes` is a FIELD of the plan, where it used to be a keyword on
`dicts.block_mesh` and `native.stages` while the plan itself knew nothing about it;
`Plan.stack_cells` / `Plan.uniform_cells` / `Plan.stack_divisions` are new, `Plan.total_cells`
returns the stack's figure when the plan carries planes, and `dicts.block_mesh` refuses a planes
argument that disagrees with the plan it was handed. Covered by
`tests/unit/engines/test_a_bodyfit_plan_prices_the_mesh_the_chain_will_build.py`, 15 tests. Written
up in [COMMENSURABILITY.md](COMMENSURABILITY.md), section "The plate is 67.9M cells".

**Two near-identical numbers that are not the same finding.** 52,950,580 is `Plan.uniform_cells`
and prices a mesh this route does not build. The 67,665,412 in the audit's own table is a separate,
earlier error - `fine_box_divisions` rounding where `boxToCell` counts centres - and it is not
67,845,128 arriving by another road, even though the two sit 0.27% apart.

---

## 3. Phase 0 — Ground truth

No cloud spend. Mostly measurement and bookkeeping, because today proved recall is not reliable
on a part with this many artifacts.

- **0.1 `MESH_REGISTER.md`.** One row per mesh artifact, built by MEASURING each file, not from
  memory: cells, across broad/thin, fine cell, layers, where it lives, delivered or not. Covers
  cbox2, cbox2b, bl3, bl8, cbox8, deliver, exact_all, the 279M, the 317.7M, the 440M. These
  numbers currently live in six memory files and some of them disagree.
- **0.2 `CORINTIS.md`.** Section 1 above, as the requirements of record, with dates.
- **0.3 `FIXES.md`.** Brought fully current: what landed, what is decided-no, what is **moot under
  this route**, what is actually left.
- **0.4 THE TAPER CHECK.** Section the real STEP at 10 / 50 / 90 % of channel depth and compare
  cross-sections. Their patent EP4591205A1 claims 1–10° of DRIE sidewall taper. **This decides
  whether anything swept is possible at all.** Hours of work, and it gates Phase 1.2.
- **0.5 The chip voids.** She knew the 70 µm and 50 µm by heart and says the fill is in the ECXML,
  so our reader is dropping it. This is our defect, not their question.

---

## 4. Phase 1 — Route decision, as a gate

Two candidates, both tested on the REAL geometry, not a test case.

**1.1 snappyHexMesh.** Castellate, then **snap points onto the CAD surface**, then `addLayers`.
The snap step is what makes it body-fitted, unlike cfMesh's pure cut-cell, and we already own the
engine. The sweep measured `addLayers` working post-split on the fluid region: 4 graded layers,
100% extrusion, all-hex, Mesh OK, interface area unchanged to 2.5e-7%. Target ~8 µm in the
channels.

**1.2 Gmsh 2.5D swept. REFUTED, and this is the plan of record saying so.** The two-sided 2D
`BoundaryLayer` field fails `Edge not recovered` in all **nine** configurations tried, and fails on
the coolant alone with a single field, so the recipe as proven does not transfer. The gate below
was decided by 1.1 alone. What was proven, and on what, is kept:

Proven at 2.0 µm wall, conformal by construction (0 duplicated
coordinates), zero tets, zero pyramids, 4.6× lighter per mm². But proven on a **7,959-node**
test case of 5 channels and 6 fins with one T-junction — the real part adds a serpentine manifold,
two ports, a tapered nose and a chip.

**The gate — all three, or it does not pass:**

1. Body-fitted walls
2. 12–15 cells across the fin channels
3. Conformal chip-to-plate interface

Whichever passes is the route. The other becomes v2.

---

## 5. Phase 2 — Build the engine

- A new engine under `src/meshpipeline/engines/` for the chosen route
- **One root case, three region directories** (`constant/fluid`, `constant/solid`,
  `constant/chip`), cut apart by `splitMeshRegions`, which is what "meshed separately, conformal at
  the interface" means and is proven conformal by a face-centre DISTANCE of 8.5e-18 m, not by a coordinate hash - the hash false-fails on a rounding boundary. NOT a second case
  directory: three route-independent readers glob `constant/<region>/polyMesh` at the workspace
  root. See `BODY_FITTED_DETAIL.md` D2.
- The interface plane is y = 20.1 mm, which is exactly the bottom face of `clean_block.stl`, so a
  background cell plane there needs no snap at all.
- **The interface EXTENT is unresolved and it matters.** `chip.ecxml` makes the chip body
  **70.0 × 78.6 mm** and the TIM that bonds it **49.9 × 59.2354 mm**. Neither is the 49.8 × 54.8 mm
  this doc used to state. Ask them which is the bonded interface. See `ECXML_CHIP.md` section 6.
- 12–15 across the fins throughout the field
- Budget and measure the conversion path, which is the real ceiling

---

## 6. Phase 3 — The acceptance test

Their bar. **This section used to say it was the one thing we had never built, and that was
wrong.** `devtools/semiconductor/cht.py` is a full conjugate harness with a four-way energy audit,
`semi solve` drives it end to end, the mesh image carries `chtMultiRegionSimpleFoam` and both
coupled temperature conditions, and six parallel solves completed on 2026-10-22. One of them,
`unit_cell_100um-5across`, ran 1000 iterations, converged, and closed its energy balance: 6.5 W in
against 6.49998923 W through the coolant interface, mass in and out equal to the digit.

What was missing was three regions. The harness was written for two, the body-fitted engine builds
fluid, chip and solid, and five things fail SILENTLY on a three-region mesh: the die's interface
becomes an adiabatic wall, nothing measures the watts going in, the plate is called silicon, the
patch map can be dropped by a mid-run controlDict rewrite, and a named inlet carries no direction.
All five are fixed and tested.

What is left, and it is real work:

- `checkMesh` on each region. **Done at plate scale, 2026-12-01:** three regions out of 59,058,510
  cells, every region `Mesh OK`, fluid non-orthogonality max **0**, 100% hexahedra in the fluid and
  the chip, interfaces conformal at 977,758 and 63,979 faces.
- **A real CHT convergence run on a body-fitted mesh.** `devtools/semiconductor/bodyfit_solve.py`
  is the driver; it reads the regions off the mesh, cuts an inlet and an outlet out of the outer
  patch, and runs the audit over both interfaces.
- Evidence pack: residual history and convergence behaviour, not adjectives

---

## 7. Phase 4 — Delivery

- Two meshes, conformal at the chip interface
- Viewer and report rebuilt on the numbers that now matter
- The deck's "four cells span a 101 µm passage" line goes — she rejected that number by name

---

## 8. What dies with the route

Real findings, now moot. Stop spending on them:

- The 28× isolated-point gap
- Tighten the solid's fine band to 3.5 cells
- `CONJUGATE_FINE_CELL_M` per-part
- Pre-layer checkMesh
- The layer-deficit chase

**What survives, because it is route-independent:** the ECXML reader, the reviewer, the viewer,
delivery, and the gates. Most of the fixes landed on 2026-11-30 live there.

---

## 9. Risks, ranked

1. **The channels taper.** Kills the swept route outright and makes snappy the only option.
   Phase 0.4 answers it in hours; do it first.
2. **Extrapolation.** The swept proof is 7,959 nodes; the plate prices at 67,845,128 cells with
   features the proof never saw.
3. **`gmshToFoam` throughput.** Serial, ASCII, trouble past ~80M.
4. **We have never run a CHT case.** It is now the acceptance test.
5. **snappy on 100 µm channels.** Snapping thin features is where snappy is weakest; it may pass
   the body-fitted gate and fail on quality.
