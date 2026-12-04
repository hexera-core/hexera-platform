# CRS v5: local re-surfacing (design + prototype, 2026-11-30)

Status: PROTOTYPE. The op is registered (`resurface_region`, `repair_v4/ops/resurface.py`, `v5_class_only`) but sits
in NO class menu. This lifts the spec's deferred item "local re-surfacing (approximating patch) of unrepairable
regions" (`2026-11-24-crs-v5-defect-class-repair.md`) for an owner decision on whether to wire it.

## Why
Six fixes (#562-#570) made v5 more honest but turned no broken file clean. What is left are in-body defects that no
existing op removes. Sliver strips that continue smoothly into a long neighbour are one. Near-tangent creases between
two curved strips are another; their facets sag through each other. merge_sliver, remove_small, defeature,
collapse_edge, split_angle and unify_same_domain either leave these in place or decline. The why-analysis (fix #8)
puts up to 38 files in the "only in-body classes left" bucket.

## The op contract
`resurface_region(targets=[F...], tol_mm, continuity, grow_deg, grow_width_mm, surface, interior_points)`

- **In:** seed faces at a located defect, all in one shell.
- **Region:** the seeds plus every neighbour that continues them smoothly (dihedral <= `grow_deg`) and is itself
  narrow (inertia width <= `grow_width_mm`). It grows to at most 16 faces. So a strip's small companions join it, but
  the big faces it runs into stay outside as boundary constraints. The region must have ONE closed outline.
- **Out:** ONE face on that outline. The region is declared removed and the face added, as refit_cluster does.
  Everything outside the region keeps its TShape (ShapeBuild_ReShape on the whole part, `faces._swap_in_shell`).
- **Surface:**
  1. Canonical first: `ShapeAnalysis_CanonicalRecognition` on the region's shell at `tol_mm` (plane, cylinder, cone,
     sphere), then `faces._face_on_surface` on copies of the outline.
  2. Otherwise a constrained fill: `BRepOffsetAPI_MakeFilling` (GeomPlate) on copies of the outline edges, G1 to the
     outside face across every outline edge whose original dihedral is <= `grow_deg`. A sharp edge stays C0. The fill
     can be pulled toward an `interior_points` x `interior_points` grid of each region face. That is what makes it an
     approximating patch rather than a soap film.
- **Sewing and validity:** this reuses faces.py and builds no new machinery. `_isolate` copies the edges with their
  pcurves. `_match_pairs` rebinds the neighbours to the copies. `_first_valid` tries both orientations and applies
  `_guard`, which keeps the solid count, adds no free edge, keeps a valid part valid, and adds no invalid faces.
- **Measured, never gated (owner, 2026-11-29):** two-way deviation (`_two_way`), area and volume change, the measured
  tangent error at every G1 edge, which surface strategy won, and the region it took.

## Plugging into the one engine
- One op in the existing registry (`OPS` in its own module, like every faces.py op). It goes in the `surface_refit`
  family and in `DET_UNREACHABLE_OPS`, and is `v5_class_only`, so the v4 arms and the proposer never see it.
- **When wired (not now):** a row in the existing menus. It goes after `merge_sliver` in the shared sliver tuple
  (`low_quality:sliver`, `facet_crossing_local:sliver`) and in `KIND_REPAIRS` for the near-tangent adjacent cause.
  Its parameters are computed in `seq.params_for` from the cause already measured (`sliver_facts`: neighbours,
  dihedrals, widths). `grow_deg` = the class's `FEATURE_ANGLE_DEG`, `grow_width_mm` from the strip width, and `tol_mm`
  and the interior-point ladder from `limits.py`, as data. There is no new loop, mode, flag or per-class branch.
- **ONE ENGINE cleanup when wired:** `refit_cluster` is resurface_region with a fixed region, an unconstrained grid
  fit and no canonical try. On the prototype part it declines on the same pair ("the fitted face is not valid"). Fold
  it in (its grid fit becomes a third `surface` strategy, or is dropped) and delete it. `to_canonical` stays: it keeps
  the face's own topology.

## Deviation and review
Least change still wins. The tournament ranks entrants by the existing verdict and least-change order. A patch
legitimately moves geometry, so every delivered resurface (> 0.1 mm by nature) goes to the review screen. The UX copy
stays plain ("Smoothed a crease between two rounded edges"). A volume or size change over 10% is a review flag, and
only catastrophic loss is refused, as today.

## Prototype result: f9501251fb30 (shaft-in-bore, 477 faces, 7 solids)
The input is the state v5's class loop sees: the heal output `delivered.brep` of wave snap-nrm-202611290944. The
located defect "facets cross F376-F370 (adjacent)" is kernel F314 x F450. These are two R 3.175 mm quarter-cylinder
fillet strips (4.8 mm wide, about 63 mm long) along edges that meet at 15 deg. The strips meet in a 10.6 deg mitre
crease. It is real design geometry, not a broken face; the crease is what the meshers trip on. A mirror-twin mitre
sits at y = +44.45.

| state | BRepCheck | panel (prod / default / alt / netgen) | max deviation | op time |
|---|---|---|---|---|
| heal output (before) | valid | 0/4: HXT fail / facets cross F314xF450 / SICN 1.0e-4 / SICN 0.0032 | - | - |
| site 1, fill + 3x3 pts | valid | 1/4: HXT fail / facets cross **at the mirror twin** / SICN 3.4e-5 / **pass 0.024** | 0.36 mm | 2.1 s |
| both mitres, fill + 3x3 pts | valid | **1/4**: HXT fail / **no crossing**, SICN 0.0016 elsewhere / SICN 1.7e-6 elsewhere / **pass 0.019** | 0.39 mm | 2.1 s per site |

- Per site: old to new 0.36 / 0.39 mm, new to old 0.19 / 0.20 mm. Area change 0.8% / 0.6%, volume change 1.3e-4 /
  1.2e-4 (relative). G1 is held on 3 of 5 constrained edges (< 0.75 deg). On the other 2 it is not achieved (13.8 to
  14.2 deg).
- The targeted defect class is gone. After both mitres, gmsh_default reports no facet crossing anywhere and meshes.
  The file is still not clean. The failures left are other defects. Two pairs of solids are coaxial with zero
  clearance (shaft in bore: F24/F406 R 9.525 mm, 0.04 mm apart, and F5/F22 R 6.35 mm in input numbering). There are
  also a tiny-edge corner (F341/F343/F344, edges of 0.2 and 0.6 mm) and a thin-plate quality problem in solid 5
  (F268/F271).
- Variants that lost:
  - Canonical declines correctly: two cylinders whose axes are 15 deg apart are not one cylinder.
  - refit_cluster declines.
  - Fill with no interior points: 1.0 mm deviation, 0/4.
  - 5x5 interior points: 1.6 mm deviation, tangent error up to 75 deg, 0/4.
  - Grown region of 4 faces: 1.17 mm, 0/4.
  - More MakeFilling effort (30 points, 6 iterations, degree 10, 20 segments): 75-129 s, 3.4 mm, 0/4.
- Aside: the raw input scores 1/4 (Netgen passes) but the heal output scores 0/4. The heal loses Netgen on this part.

## Risks and failure modes
- **Fill quality is sensitive and not monotone.** Interior points 0 / 3 / 5 gave 1.0 / 0.36 / 1.6 mm. This must be a
  small ladder of tournament entrants (least change wins), never a single tuned value.
- **G1 is requested, not guaranteed.** The tangent error is measured, and 2 of 5 edges missed. A crease can be left
  at the patch boundary, and a mesher may then fail there instead.
- **Defects move.** Fixing one site exposed its mirror twin, which the loop's next round handles. A patch can also
  create its own low-quality spot.
- **Limits:** one shell and one closed outline only. No seam or closed faces, no regions touching another body
  (contact is the conformal class's job), at most 16 faces.
- **Region growth can run away** on a fillet network. It is capped at 16 faces, and growth only takes narrow faces.
- **Cost:** about 2 s per entrant here. It is unbounded on large regions, so it needs the existing per-op timeout.

## How it is measured
1. Offline dry run (no wiring) on every located in-body sliver or near-tangent site in the 38-file bucket. Count
   sites made valid and crossing-free by the local check, plus deviation and time.
2. When wired: paired subset runs `crossing_sliver` (11) and `low_quality` (32) plus 10 clean controls. Use the
   honest metric (repaired X of N broken), 0 clean-control regressions, inconclusive count, and the deviation spread.
   Also count per-defect "gone", "moved" and "still there".
