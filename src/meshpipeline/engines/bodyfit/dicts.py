# Responsibility: Render every OpenFOAM dictionary the body-fitted chain needs, with each non-default value justified where it is written.
# Owns: blockMeshDict, topoSetDict, refineMeshDict, snappyHexMeshDict and the case skeleton for this route.
# Boundaries: text only. Sizing is engines/bodyfit/plan.py; running the stages is native.py.
"""The dictionaries, and the five traps that are silent if they are got wrong.

Every one of these cost a run on the real part before it was found, and every one fails in a way
that looks like success:

  1. `writePrecision`. OpenFOAM defaults to 6 significant digits and the repo's own case scaffold
     does not set it. This part sits at x ~ 20 mm with a 7.74 um cell, so snappy derives a merge
     distance of 1.97e-11 m and REFUSES TO START: "Change to binary writeFormat, or increase the
     writePrecision". Taking the first suggestion makes the polyMesh unreadable to the boundary
     index and the viewer, so take the second.

  2. `minVol`. The shipped `meshQualityDict` carries an ABSOLUTE face-pyramid volume of 1e-13 m3,
     and a cell's face pyramids are about a sixth of its volume. The ANISOTROPIC cell this route
     builds - 7.74 x 107.1 x 100.6 um - has pyramids of 1.39e-14 m3, so the shipped floor sits
     7.19x ABOVE them and every face of a perfect mesh reads illegal while layers go to 0% AT EXIT
     CODE 0. (The 2,156,011x this note used to quote is the ratio to `min_vol_for`'s own output,
     not to a face pyramid, and the 7.7e-17 was the smallest EDGE cubed - which is not a volume
     this mesh has anywhere, because the cell is 13x longer on its other two axes.) It is set from
     the cell's own volume here. `minTetQuality` is NOT cleared: it is volume over length cubed,
     dimensionless and scale-invariant, so it was never the blocker and clearing it only disables
     inverted-cell detection.

  3. The blockMesh vertex ORDER. Going 0 -> 1 -> 2 -> 3 the right-hand normal must point from face
     0123 toward face 4567, or blockMesh refuses the block as "inside-out" after printing six
     negative-pyramid-volume warnings that read like a geometry problem and are not.

  4. `zoneToCell`, not `cellToCell`. snappy writes a cell ZONE; `cellToCell` looks for a cell SET
     of that name and dies with `cannot find file ".../polyMesh/sets/coolant"`. And the second
     zone is not optional: `splitMeshRegions -cellZonesOnly` refuses any mesh with one unzoned
     cell and names the first it finds.

  5. NO ZONED SURFACE MAY CONTAIN ANOTHER in `refinementSurfaces`, which is NOT the rule "only
     one". A plate envelope CONTAINS the coolant volume, so a coolant cell is inside both
     surfaces - and MEASURED, image 1:bd444ec2fa19, two nested boxes rendered by `snappy` and
     `block_mesh` onto an 8,000-cell background: `zoneOuter size:12802  zoneInner size:0`, snappy
     exit 0 - WITH THE CONTAINING SURFACE LISTED FIRST. Swap the two pairs and the same case
     gives `zoneInner size:512  zoneOuter size:12290` (512 + 12290 = 12802): what nesting
     empties is the entry listed SECOND. When that is the contained material it gets NO zone
     at all, `splitMeshRegions -cellZonesOnly` then looks for a region that is not there, and
     the only trace is two lines of a log. DISJOINT
     surfaces are fine and that is measured the same way: `zoneLeft size:10272  zoneRight
     size:10272` on the same background, and the three-region deliverable's two (coolant from y
     21.610 up, chip from 20.130 down) came out as three regions.

     THERE IS NO CHECK OF THIS RULE IN THE PRODUCT, BECAUSE THE PRODUCT CANNOT BREAK IT.
     `driver.drive` cuts ONE surface out of the CAD and writes `zoned` as the one-element literal
     `[[fluid.stl, fluid]]` - the only writer of that key in `src/` - and the CONTAINING material
     is never a zoned surface at all: it is the COMPLEMENT, which `topoSet` makes after meshing,
     and `_checked_pairs` raises if its name turns up among the pairs. One zoned surface cannot
     contain another. `plan.zones_are_separable` used to be cited here as "the check" and is
     DELETED: it had no caller in `src/`, and its one caller anywhere
     (`devtools/semiconductor/bodyfit_engine_three.py`) built both boxes from the same x/z with y
     bands that cannot overlap, so it returned "" for every `--wide` and `--window` that file
     accepts. It also said the failure was a flood of `findCellZoneInsideWalk ... but already
     marked as being in zone <name>` once per cell - that line appeared ZERO times on either
     nested arm. "The later dict entry wins" is backwards: the entry listed FIRST takes the
     overlap and the later one gets only what is left.

And one that is not a trap but a lever worth 2x: `locationInMesh` goes in the SOLID, not the fluid.
In the fluid the castellation deletes the solid and there is nothing left for a second zone to be
made out of.
"""
from __future__ import annotations

from meshpipeline.engines.bodyfit.plan import Box, Plan

HEAD = ("FoamFile\n{{\n    version 2.0; format ascii; class {cls};\n"
        "    location \"{loc}\"; object {obj};\n}}\n")

#: Significant digits in every ASCII write. See trap 1: the default of 6 cannot express the merge
#: distance this geometry implies, and snappy refuses to start rather than silently losing it.
WRITE_PRECISION = 12

#: How far below the plan's own nominal FACE PYRAMID the absolute floor sits - see `min_vol_for`.
#: Four orders is far enough that no real cell is near it and close enough that a degenerate one
#: still trips. Applied to the smallest cell EDGE cubed, as it was, the headroom on this route's
#: anisotropic cell is 5.48 orders rather than four, because the cell's volume is 169x the cube of
#: its shortest edge.
MIN_VOL_SAFETY = 1e-4

#: WHAT A BAFFLED SNAP IS ALLOWED TO DO TO A CELL, and the three numbers that differ from the
#: shipped set. A snap that moves nothing passes every quality control there is, which is how the
#: delivered staircase read `Mesh OK` with non-orthogonality exactly 0: the controls are what the
#: motion solver UNDOES a point displacement against, so on a mesh with no displacement they are
#: free. Give the snap an interface to attract and they become the thing that decides how far it
#: gets.
#:
#: `maxBoundarySkewness` 1 and not 20. The baffled interface is an INTERNAL face of the root mesh
#: that snappy holds as a pair of boundary faces while the baffles exist, so this is the control
#: that sees it. Tightening it is what keeps the attracted faces usable; the shipped 20 lets the
#: snap drag a face into a shape `checkMesh` then refuses.
#:
#: `minVolRatio` and `minFaceWeight` OFF, at -1. Both are brakes on the neighbour-to-neighbour
#: ratio either side of a face, and -1 is OpenFOAM's own "do not check" - what arm q10 was built
#: with.
#:
#: AND THE BRAKES ARE NOT WHAT STOPS THE SNAP, which is a correction: this said "at the shipped
#: 0.01 / 0.02 they stop the snap at the first cell the interface passes through - the arm that
#: keeps them stalls with the wall still on the lattice", and the author's own arm refutes it.
#: /home/rehaan/cust/pB IS this recipe with both brakes KEPT and it does not stall - same 15 morph
#: iterations, same `Created 35541 baffles`, and it moves the wall FURTHER off the axes than q10
#: does: 13.1007% of its wetted area off-axis against q10's 10.5317%, with its median wetted face
#: moved to 7.118e-10 m where q10's sits at 3.634e-13 m.
#:
#: WHAT THE BRAKES COST IS QUALITY, and that is the whole justification. checkMesh on pB reads max
#: skewness 9.36809678313 (fluid) / 9.57719520843 (solid) on 507 / 461 highly skew faces, against
#: q10's 4.09397225225 / 4.12261148536 on FOUR faces each - 2.29x the maximum and 126x the count.
#: The released brakes buy a usable interface, not a reachable one.
#:
#: MEASURED, arm q10 on the delivered lattice (/home/rehaan/cust/q10): 32.88% of the CAD's
#: off-axis wall area kept at 10 degrees - its own 10.5317% off-axis share over the CAD's 32.0293%
#: in the same box - against the staircase's 0.0000%, and ZERO extra cells.
#:
#: AND THE WALL IS 2.01x CLOSER TO THE CAD, NOT 45x. This said "the median wetted face 0.068 um
#: from the CAD against 3.057 um" and neither number is reproducible. Driving
#: `measure.wall_position_error` over the WHOLE `fluid_to_solid` patch (35,541 faces, band=None,
#: exact point-to-triangle distance to `constant/triSurface/fluid.stl`) the MEDIAN is sub-
#: nanometre on both arms - 3.634e-13 m on q10 against the staircase's 3.842e-14 m - and reads the
#: STAIRCASE as the better wall, because the axis-parallel majority of this patch sits exactly on
#: the CAD either way. The number that moves is the area-weighted mean, which is what a conjugate
#: case feels: 8.873 um on q10 against the staircase's 17.811 um, with p95 11.351 um against
#: 39.937 um and the same 226.080 um maximum on both.
#:
#: AND IT IS NOT A FREE TRADE: arm q10 is REFUSED by the interface skewness gate, on four faces
#: of 35,541 per region, at 4.09397225225 (fluid) and 4.12261148536 (solid) against checkMesh's
#: hard 4.0 - and the arm this dictionary builds at the 8 ranks `native.mesh_ranks` returns
#: (/home/rehaan/cust/rbz/baf) is worse, seven faces of 35,564 at 5.74151166835 / 5.73983714137.
#: The refusal is the route's answer to report, not a reason to move the bar.
BAFFLED_MAX_BOUNDARY_SKEWNESS = 1
BAFFLED_MIN_VOL_RATIO = -1
BAFFLED_MIN_FACE_WEIGHT = -1

#: includedAngle for feature extraction. The value the shipped multiregion runner already uses, and
#: the channel corners are the features that decide a channel's width.
INCLUDED_ANGLE = 150


def case_skeleton() -> dict[str, str]:
    """controlDict / fvSchemes / fvSolution, as this route needs them.

    `writeFormat ascii` is load-bearing twice over: a binary polyMesh is unreadable to the boundary
    index and to the viewer, and the solvability gate silently falls back to checkMesh-only on one.
    """
    return {
        "controlDict": HEAD.format(cls="dictionary", loc="system", obj="controlDict") +
        # THE SOLVER THIS ENGINE DECLARES, which is not simpleFoam. The deliverable ships
        # system/ as a required member and is labelled "OpenFOAM case (conjugate,
        # body-fitted walls)", so a customer who opened this controlDict was told the case
        # was a single-region incompressible flow case. The binary is in the mesh image and
        # is the one the solver work was measured on (docs/semiconductor/SOLVER_STATE.md,
        # row 1: the 12,000-cell control closes its energy balance to -0.001033%).
        "application chtMultiRegionSimpleFoam;\n"
        "startFrom startTime; startTime 0; stopAt endTime; endTime 1;\n"
        "deltaT 1; writeControl timeStep; writeInterval 1;\n"
        f"writeFormat ascii; writeCompression off; writePrecision {WRITE_PRECISION};\n",
        "fvSchemes": HEAD.format(cls="dictionary", loc="system", obj="fvSchemes") +
        "ddtSchemes { default steadyState; }\n"
        "gradSchemes { default Gauss linear; }\n"
        "divSchemes { default none; }\n"
        "laplacianSchemes { default Gauss linear limited corrected 0.333; }\n"
        "interpolationSchemes { default linear; }\n"
        "snGradSchemes { default limited corrected 0.333; }\n",
        "fvSolution": HEAD.format(cls="dictionary", loc="system", obj="fvSolution") +
        "solvers {}\n"
        "SIMPLE { nNonOrthogonalCorrectors 0; }\n",
    }


def block_mesh(plan: Plan, *, patch: str = "domain_box",
               depth_planes: tuple[float, ...] | None = None, depth_axis: int = 1) -> str:
    """The background block, or a STACK of them so every named plane lands on a cell face.

    WHY A STACK. A coarse direction has to land on a real geometric plane, and a multi-region
    deliverable has several: the chip interface, the coolant floor, the coolant ceiling. One uniform
    block can land one of them exactly and leaves the rest wherever the division falls. `depth_planes`
    names the planes and this writes one block per band between them, each with its own uniform
    division, so every one is a block boundary.

    HOW MUCH THAT MATTERS. Measured: a single block that left the coolant floor 88.5 nanometres off -
    0.08% of a cell - still produced 3.1 um of wall error, because the snap does not keep the
    misalignment on the misaligned axis. It drags the bottom edge of every adjacent sidewall face
    sideways, tilting them about 12.5 degrees. The floor faces themselves were only 0.55 um out.

    THE VERTEX ORDER IS LOAD-BEARING, TWICE OVER.

      A block's division triple follows its OWN local axes: i is vertex 0->1, j is 0->3 and k is
      0->4. Order the vertices any other way and (nx ny nz) is applied to scrambled axes, which
      blockMesh reports as a "Sub-division mismatch" between the shared faces of two stacked
      blocks. So the vertices are laid out by the LAST axis with the first innermost, which is the
      canonical OpenFOAM ordering.

      And going 0 -> 1 -> 2 -> 3 the right-hand normal must point toward 4567, or blockMesh calls
      the block "inside-out" after six negative-pyramid-volume warnings that read like a geometry
      problem and are not.

    `defaultPatch` takes every face not shared between two blocks, so the outer boundary of a stack
    needs no hand-written face lists - which for three blocks would be twenty-two of them, each of
    them wrong-able.
    """
    d = plan.domain
    x0, y0, z0 = d.lo
    x1, y1, z1 = d.hi
    nx, ny, nz = plan.divisions()
    # THE PLAN IS THE SOURCE OF TRUTH FOR THE PLANES, as it already is for the row counts below.
    # A caller that passes its own planes while the plan carries none gets the stack it asked for
    # and a plan that priced a different mesh - 52,950,580 cells against the 67,845,128 the stack
    # builds on the real plate. Pass them to `plan_for_passages` instead.
    if depth_planes is None:
        depth_planes = plan.depth_planes

    if not depth_planes:
        v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
             (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
        verts = "\n".join("    ({:.12g} {:.12g} {:.12g})".format(*p) for p in v)
        faces = ("(0 3 2 1)", "(4 5 6 7)", "(0 4 7 3)", "(1 2 6 5)", "(0 1 5 4)", "(3 7 6 2)")
        return (HEAD.format(cls="dictionary", loc="system", obj="blockMeshDict") +
                "scale 1;\n"
                "vertices\n(\n" + verts + "\n);\n"
                f"blocks\n(\n    hex (0 1 2 3 4 5 6 7) ({nx} {ny} {nz}) simpleGrading (1 1 1)\n);\n"
                "edges ();\n"
                f"boundary\n(\n    {patch} {{ type patch; faces ( " + " ".join(faces) + " ); }\n);\n"
                "mergePatchPairs ();\n")

    if depth_axis != 1:
        raise ValueError(f"a stack is only implemented along y, not {'xyz'[depth_axis]}")
    levels = sorted({float(d.lo[1]), float(d.hi[1]), *(float(p) for p in depth_planes)})
    if levels[0] < d.lo[1] - 1e-12 or levels[-1] > d.hi[1] + 1e-12:
        raise ValueError(f"a depth plane lies outside the domain {d.lo[1]}..{d.hi[1]}")
    # THE ROW COUNTS COME FROM THE PLAN, so the dict and the plan cannot disagree about what
    # this mesh is. They used to be computed here with `round` on the uniform cell, which gave
    # the 1,480 um band 3 rows of 493.333 um - 23% coarser than the 400 um it was sized for -
    # while `plan.bands` said 4 of 370.000. `plan.bands` rounds UP, because the background is
    # the COARSEST the surrounding metal may be, so a band's row is never coarser than the
    # background - `rows = ceil(extent / bg)` gives `row = extent / rows <= bg` - and INSIDE the
    # fine box the halvings divide that further, so an `in_fine` band's cell is never coarser than
    # the target either. OUTSIDE the fine box the cell IS the row, so it is coarser than the target
    # by up to `2 ** halvings`: two of the four bands below are, by 3.45x and 3.96x, and that is
    # the background the metal out there is meant to get. What the stack
    # delivers per band is `plan.bands()`, which is the row below and the only description of this
    # mesh's depth cell; `Plan.delivered_m` on a banded axis is the uniform-background figure and
    # no band has it (the plate's four bands are 19.978, 370.000, 93.750 and 423.913 um against a
    # 107.143 um target). `plan.refuse_for_depth_planes` used to be named here as the thing that
    # "reports what the stack delivers against what was asked for"; it was never called from
    # `src/` and is deleted - it could only ever fire on a band the stack meshes FINER than asked.
    counts = [b["rows"] for b in plan.bands(tuple(depth_planes))]
    if sum(counts) != plan.stack_divisions()[depth_axis]:            # pragma: no cover - a guard
        raise ValueError(
            f"this dict would build {sum(counts)} rows through the depth where the plan prices "
            f"{plan.stack_divisions()[depth_axis]}. The plan's own depth planes are "
            f"{plan.depth_planes} and this call passed {tuple(depth_planes)}, so the mesh and its "
            f"price are two different meshes")

    # Vertices by the LAST axis, with the FIRST innermost: the canonical ordering, so each block's
    # i is +x, j is +y and k is +z and the division triple means what it says.
    rows = []
    for z in (z0, z1):
        for y in levels:
            for x in (x0, x1):
                rows.append((x, y, z))
    verts = "\n".join("    ({:.12g} {:.12g} {:.12g})".format(*p) for p in rows)
    span = len(levels) * 2

    def ix(zi, yi, xi):
        return zi * span + yi * 2 + xi

    blocks = []
    for i, k in enumerate(counts):
        b = [ix(0, i, 0), ix(0, i, 1), ix(0, i + 1, 1), ix(0, i + 1, 0),
             ix(1, i, 0), ix(1, i, 1), ix(1, i + 1, 1), ix(1, i + 1, 0)]
        blocks.append(f"    hex ({' '.join(str(q) for q in b)}) ({nx} {k} {nz}) "
                      "simpleGrading (1 1 1)")
    return (HEAD.format(cls="dictionary", loc="system", obj="blockMeshDict") +
            "scale 1;\n"
            "vertices\n(\n" + verts + "\n);\n"
            "blocks\n(\n" + "\n".join(blocks) + "\n);\n"
            "edges ();\n"
            f"defaultPatch {{ name {patch}; type patch; }}\n"
            "boundary ();\n"
            "mergePatchPairs ();\n")


def box_to_cell_set(box: Box, *, name: str | None = None) -> str:
    """A cellSet of everything inside a box, which is what a single-axis refinement is applied to."""
    n = name or box.name
    lo = " ".join(f"{v:.12g}" for v in box.lo)
    hi = " ".join(f"{v:.12g}" for v in box.hi)
    return (HEAD.format(cls="dictionary", loc="system", obj="topoSetDict") +
            "actions\n(\n"
            f"    {{ name {n}; type cellSet; action new; source boxToCell;"
            f" box ({lo}) ({hi}); }}\n"
            ");\n")


def refine_one_axis(axis: int, *, cell_set: str) -> str:
    """Double the cells along ONE axis, inside a cellSet.

    This is the whole reason the route is affordable. snappy's own refinement halves all three
    axes at once, so it cannot take a coarse background to a fine cell in x alone. Measured on the
    shipped image: three x-only refinements of a 25,000-cell block gave 25,357 / 26,022 / 27,320
    cells with the max aspect ratio going 1 -> 2 -> 4 -> 8 and checkMesh OK at every step. The
    aspect ratio climbing IS the proof; an isotropic refinement would have left it at 1.

    `useHexTopology true` splits each hex through the middle of its edges, which is what keeps the
    refined cells hexahedral. The transition at the boundary of the set is polyhedral - measured at
    2.2% of a small probe's cells - and that is the price.
    """
    tan1 = [0, 0, 0]
    tan2 = [0, 0, 0]
    tan1[axis] = 1
    tan2[(axis + 1) % 3] = 1
    return (HEAD.format(cls="dictionary", loc="system", obj="refineMeshDict") +
            f"set {cell_set};\n"
            "coordinateSystem global;\n"
            f"globalCoeffs {{ tan1 ({tan1[0]} {tan1[1]} {tan1[2]});"
            f" tan2 ({tan2[0]} {tan2[1]} {tan2[2]}); }}\n"
            "directions ( tan1 );\n"
            "useHexTopology  true;\n"
            "geometricCut    false;\n"
            "writeMesh       false;\n")


def complement_zone(have, want: str) -> str:
    """Make the containing material's cellZone as the complement of every zone that was named.

    `have` is one zone name or several. On the three-region deliverable it is both the coolant and
    the chip, and the plate metal is what is left: `zones (fluid chip)` then `invert`.

    `zoneToCell`, not `cellToCell`: see trap 4. And this is not optional - `splitMeshRegions
    -cellZonesOnly` refuses a mesh with any unzoned cell and names the first one it finds.
    """
    zones = " ".join([have] if isinstance(have, str) else list(have))
    return (HEAD.format(cls="dictionary", loc="system", obj="topoSetDict") +
            "actions\n(\n"
            f"    {{ name {want}Cells; type cellSet; action new; source zoneToCell;"
            f" zones ({zones}); }}\n"
            f"    {{ name {want}Cells; type cellSet; action invert; }}\n"
            f"    {{ name {want}; type cellZoneSet; action new; source setToCellZone;"
            f" set {want}Cells; }}\n"
            ");\n")


def feature_extract(surface: str) -> str:
    return (HEAD.format(cls="dictionary", loc="system", obj="surfaceFeatureExtractDict") +
            f"{surface}\n{{\n"
            "    extractionMethod extractFromSurface;\n"
            f"    includedAngle {INCLUDED_ANGLE};\n"
            "    subsetFeatures { nonManifoldEdges no; openEdges yes; }\n"
            "    writeObj no;\n"
            "}\n")


def surface_to_cell_zones(zoned, outside_point, *, want: str,
                          surface_dir: str = "constant/triSurface") -> str:
    """Make a cellZone per surface from the surface itself, plus the containing material by
    complement. Needed when `castellatedMesh false` means no castellation made them.

    `useSurfaceOrientation true` is what lets a closed surface say which side is inside, and
    `outside_point` disambiguates it. `includeCut false` keeps a cell out of the zone unless its
    centre is genuinely inside, which is what makes each channel a whole number of cells.

    The containing material is still the COMPLEMENT and never a zoned surface, for the same reason
    as in `snappy`: a surface that contains another cannot carry its own zone.
    """
    pairs = tuple(zoned)
    acts = []
    for surf, zone in pairs:
        acts.append(
            f"    {{ name {zone}Cells; type cellSet; action new; source surfaceToCell;\n"
            f"      file \"{surface_dir}/{surf}\"; useSurfaceOrientation true;\n"
            f"      outsidePoints (({outside_point[0]:.12g} {outside_point[1]:.12g} "
            f"{outside_point[2]:.12g})); includeCut false;\n"
            "      includeInside true; includeOutside false; nearDistance -1;\n"
            "      curvature -100; }\n"
            f"    {{ name {zone}; type cellZoneSet; action new; source setToCellZone;"
            f" set {zone}Cells; }}\n")
    names = " ".join(z for _, z in pairs)
    acts.append(
        f"    {{ name {want}Cells; type cellSet; action new; source zoneToCell;"
        f" zones ({names}); }}\n"
        f"    {{ name {want}Cells; type cellSet; action invert; }}\n"
        f"    {{ name {want}; type cellZoneSet; action new; source setToCellZone;"
        f" set {want}Cells; }}\n")
    return (HEAD.format(cls="dictionary", loc="system", obj="topoSetDict")
            + "actions\n(\n" + "".join(acts) + ");\n")


#: The dictionary `native.stages` runs BEFORE the snap on a baffled plan, by name, because
#: `topoSetDict.zones` is a different file that runs AFTER it. The two carry the same cellZone
#: algebra on purpose - the post-snap pass has to re-read the surface once the cell centres have
#: moved - and only this one goes on to build the faceZone.
PRE_SNAP_DICT = "topoSetDict.pre"

#: The faceSet the interface is collected into before it becomes a faceZone. One per zoned
#: material, suffixed with the zone's name, so two zoned materials cannot overwrite each other's.
IFACE_SET = "iface"


def pre_snap_face_zones(zoned, outside_point, *, want: str,
                        surface_dir: str = "constant/triSurface") -> str:
    """Fill the interface faceZone BEFORE snappy runs, which is what makes the snap body-fit.

    THE DELIVERED PLATE LEFT THIS ZONE DECLARED AND EMPTY. `dicts.snappy` writes
    `faceZone <zone>` under `refinementSurfaces`, so the zone's NAME is in the mesh - and with
    `castellatedMesh false` nothing ever puts a face in it: `faceLabels List<label> 0()` in the
    delivered run's own `faceZones`, which is the same header-versus-contents trap
    `native.cell_zones` warns about. snappy's `createZoneBaffles` then had nothing to convert, so
    all 15 morph iterations attracted 0 of 0 points and the cells, faces and points came out
    bit-identical - a 2,328.5 s no-op billed as a body-fitted wall.

    `createZoneBaffles` HAS NO DICT KEY, and that is why this is a topoSet stage and not an entry.
    Checked against the shipped binary (`strings` over snappyHexMesh and libsnappyHexMesh.so,
    image 1:bd444ec2fa19): the only symbols are `meshRefinement::createZoneBaffles`,
    `getZoneBafflePatches` and `mergeZoneBaffles` - C++ methods, no keyword anywhere. The switch
    is whether the mesh carries a NON-EMPTY faceZone when snappy opens it, so the switch is this
    dictionary and nothing else.

    THE ALGEBRA, and every action here is load-bearing:

        surfaceToCell -> cellSet <zone>Cells ; setToCellZone <zone>
        zoneToCell + invert -> cellSet <want>Cells ; setToCellZone <want>
        faceSet iface_<zone> = cellToFace(<zone>Cells, all), subset cellToFace(<want>Cells, all)
        faceZoneSet <zone> = setsToFaceZone(faceSet iface_<zone>, cellSet <want>Cells)

    The intersection of the two `cellToFace` sets is exactly the faces with one owner in the fluid
    and one in the solid, which is the conjugate interface. `setsToFaceZone`'s cellSet is the
    ORIENTATION and not a filter: a face whose owner lies in it is flipped, so every face of the
    zone points the same way across the interface and the baffles come back as a conformal pair.

    AND THE CELLS COME BACK UNCHANGED. The baffles are merged again at the end of the snap
    (`mergeZoneBaffles`), so nothing is added: measured on the delivered lattice at 246,624 cells /
    766,016 faces / 273,456 points in AND out of both arms, with `Created 35541 baffles` in the
    baffled one.

    THE SPLIT IS NOT THE SAME EITHER WAY, which is a correction: this said "144,938 + 101,686
    either way", and that is the CONTROL's split quoted as the baffled arm's. The snap moves points
    before `splitMeshRegions` classifies cells, so the arm THIS CODE BUILDS lands differently -
    measured on the arms themselves (nCells off `constant/<region>/polyMesh/owner`, interface faces
    and conformality off `measure.conformality`):

        arm                      fluid     solid    interface   worst centre distance
        /home/rehaan/cust/rbz/ctl   control  144,938   101,686      35,541   1.3877788e-17 m
        /home/rehaan/cust/rbz/baf   8 ranks  144,955   101,669      35,564   1.4304896e-17 m
        /home/rehaan/cust/rbz/rser  serial   144,950   101,674      35,549   1.5122969e-17 m

    Every arm sums to the same 246,624 cells, and every arm is conformal. snappy baffles the
    PRE-SNAP zone, which is 35,541 faces in all three; the post-snap interface is what differs.

    AND EVERY INTERFACE BETWEEN TWO ZONED MATERIALS GETS ITS OWN ZONE, which the first version of
    this algebra did not and which silently under-baffled the three-region deliverable. Each zone
    was intersected against the CONTAINING material only, so on a two-zone mesh the faces between
    the two zoned materials sat in NEITHER faceZone. Measured at 8 ranks on the window with a chip
    box touching the coolant (/home/rehaan/cust/rbz/tri): the fluid zone came out at 23,844 faces
    against the one-zone arm's 35,541 - 11,697 faces of the fluid's own interface left unbaffled -
    `Created 27603 baffles`, and the chip region came back at checkMesh max skewness
    28.9789491831 on 340 of 15,456 interface faces where the unbaffled control arm reads
    1.66404478507 and `Mesh OK`. The chip's wall was still dragged by the neighbouring snap with
    no surface of its own to attract it, which is the worst of both recipes.

    So every pair gets a zone of its own, `<a>_<b>`, and the per-material zones keep their names
    and their meaning - that material against the complement - so a ONE-ZONE plan renders the
    byte-identical dictionary it rendered before. A pair zone is EMPTY when the two materials do
    not touch, which is the real deliverable's own shape (the plate's coolant runs from y 21.610 up
    and its chip sits from 20.130 down), and an empty zone costs a name in `preserveFaceZones` and
    nothing else.

    The containing material is the COMPLEMENT and never a zoned surface, for the same reason as in
    `snappy` and `surface_to_cell_zones`: a surface that contains another cannot carry its own
    zone.
    """
    pairs = _checked_pairs(zoned, want)
    # the cellZones first, because the faceZone's orientation set is one of them
    acts = [surface_to_cell_zones(pairs, outside_point, want=want, surface_dir=surface_dir)
            .split("actions\n(\n", 1)[1].rsplit(");", 1)[0]]
    for near, far in _interfaces(pairs, want):
        zone = near if far == want else f"{near}_{far}"
        iset = f"{IFACE_SET}_{zone}"
        acts.append(
            f"    {{ name {iset}; type faceSet; action new; source cellToFace;\n"
            f"      set {near}Cells; option all; }}\n"
            f"    {{ name {iset}; type faceSet; action subset; source cellToFace;\n"
            f"      set {far}Cells; option all; }}\n"
            f"    {{ name {zone}; type faceZoneSet; action new; source setsToFaceZone;\n"
            f"      faceSet {iset}; cellSet {far}Cells; }}\n")
    return (HEAD.format(cls="dictionary", loc="system", obj="topoSetDict")
            + "actions\n(\n" + "".join(acts) + ");\n")


def _checked_pairs(zoned, want: str) -> tuple[tuple[str, str], ...]:
    """The (surface, zone) pairs, refused if they cannot carry a faceZone each."""
    pairs = tuple(zoned)
    if not pairs or not all(s and z for s, z in pairs):
        raise ValueError("the pre-snap faceZone needs at least one (surface, zone) pair")
    if want in {z for _, z in pairs}:
        raise ValueError(
            f"the containing material {want!r} is also a zoned surface here. It is made by "
            f"complement, so zoning it would leave `zoneToCell ... invert` selecting nothing and "
            f"the faceZone would be empty - the delivered staircase's own shape")
    names = [z for _, z in pairs]
    if len(set(names)) != len(names):
        raise ValueError(f"two surfaces here carry the same zone name, so one of the faceZones "
                         f"would be overwritten by the other: {names}")
    return pairs


def _interfaces(pairs, want: str) -> tuple[tuple[str, str], ...]:
    """Every pair of materials here that can share a face, as (near, far).

    `(<zone>, <want>)` first and in the order given, so a one-zone plan renders exactly the
    dictionary it rendered before the pair zones existed; then every unordered pair of zoned
    materials, which is the interface the first version of this algebra dropped.
    """
    zones = [z for _, z in pairs]
    return tuple([(z, want) for z in zones]
                 + [(a, b) for i, a in enumerate(zones) for b in zones[i + 1:]])


def pre_snap_zone_names(zoned, want: str) -> tuple[str, ...]:
    """Every faceZone `pre_snap_face_zones` builds, in the order it builds them.

    THE PARALLEL CONSTRAINT HAS TO NAME ALL OF THEM. `decompose_par`'s `preserveFaceZones` keeps
    the owner and the neighbour of every face of the zones it names on one rank, and a zone it does
    NOT name FOAM-FATALs the snap at `meshRefinementBaffles.C:937` - so the pair zones a multi-zone
    plan adds have to travel with the per-material ones. One function, read by `native.stages` for
    that constraint and by `native.baffles_expected` for the count it compares the snap against, so
    the three cannot drift apart.
    """
    return tuple(near if far == want else f"{near}_{far}"
                 for near, far in _interfaces(_checked_pairs(zoned, want), want))


def min_vol_for(plan: Plan) -> float:
    """The absolute face-pyramid floor, from the plan's own cell VOLUME. See trap 2.

    `min(target) ** 3` is not a volume this mesh has. The cell is anisotropic by design - 7.74 x
    107.1 x 100.6 um - so the shortest edge cubed is 169x smaller than the cell, and a floor built
    from it carried 5.48 orders of headroom where the constant claims four. A face pyramid is about
    a sixth of the cell, which is the quantity `minVol` is compared against.

    Built from `delivered_m` and not `target_m`: the floor has to sit under the cell the mesh
    actually has, and on a domain that does not divide onto the background those differ.

    AND FROM `wall_cell_m`, NOT `delivered_m`, because this floor is compared against the pyramids
    of the cells the SNAP is moving and those sit at the surface. On a castellated plan the two
    differ by `2 ** surface_levels` PER AXIS, so the floor was out by `2 ** (3 * levels)`.
    Measured, window arm D on the real Corintis surface - background 120.9135 x 11836.0 x 1599.9956
    um, `level (4 4)`, wall cell 7.5571 x 739.75 x 99.9997 um: `delivered_m` gave minVol 3.82e-14
    where the wall cell's own face pyramid is 9.32e-14, a floor at 41% of a healthy cell against
    the 0.01% `MIN_VOL_SAFETY` asks for, and the run finished with 1,908 illegal faces, max
    non-orthogonality 88.26 and max skewness 9.99. `wall_cell_m` gives 9.32e-18. The two properties
    are identical on every plan with no surface level, which is every plan shipped before this.
    """
    import math
    cell = math.prod(plan.wall_cell_m)
    return max(1e-30, cell / 6.0 * MIN_VOL_SAFETY)


#: The outermost layer, as a fraction of the local cell, with `relativeSizes true`. MEASURED AND
#: NOT CHOSEN, so it is a parameter: at 0.5 of a 7.74 um cell the post-split pass on the 4-pitch
#: window delivered **0.139 layers of the 4 it was asked for** - 3.69% of the stack, 344 nm - and
#: the extrusion was not lost at the end but removed face by face over the iterations (80.1% kept,
#: then 57.0, 38.0, 30.5, 19.0, 16.1 ... 3.48%), with `Reducing layer thickness at 0 nodes` every
#: time. So it is not the medial axis: the run ends at 70.39 max non-orthogonality against
#: `maxNonOrtho 65` with `relaxed 75`, sitting on the relaxed limit and dropping extrusion to stay
#: inside it. A THINNER STACK WAS THEN TRIED AND IS THE WRONG LEVER, which is the opposite of
#: what this comment used to say: at 0.25 the pass extruded nothing at all on iteration 0, and
#: 1.00 is the only one of the three measured points that delivered more than one layer of the
#: four (1.93). The table and the reason are under `MIN_LAYER_FRACTION` below. It stays a KEYWORD
#: because 0.5 is a measured point and not a derived value, so a sweep can move it without
#: editing this module - `add_layers_only` and `_add_layers_controls` both take it, and
#: `native.stages` forwards `layer_final_fraction` when a caller sets one. See
#: `docs/semiconductor/LAYER_PATH.md`.
FINAL_LAYER_FRACTION = 0.5

#: The minimum OVERALL thickness of the whole layer stack, as a fraction of the local cell.
#: OpenFOAM's own annotated dict: "Minimum overall thickness of total layers. If for any reason
#: layer cannot be above minThickness do not add layer."
#:
#: NOT THE BINDING CONSTRAINT, and I published that it was before checking. At
#: `finalLayerThickness 0.25` the stack is 0.602 of a cell - 4.66 um - against this 774 nm floor,
#: so it clears it sixfold, and the pass still extruded ZERO faces. The floor that matters is
#: `maxNonOrtho`, measured three ways on the 4-pitch window:
#:
#:   final   wanted near-wall   faces over 65 deg   layers delivered of 4   extrusion
#:   0.25    573 nm             8,874               0.000                   0% on iteration 0
#:   0.50    1.147 um           8,034               0.139                   80.1% -> 3.48%
#:   1.00    2.294 um           7,226               1.93                    86.4% -> 65.9%
#:
#: A THINNER LAYER CELL IS MORE NON-ORTHOGONAL, NOT LESS, which is the counter-intuitive part and
#: the reason a thinner stack is the wrong lever: a very flat cell against a snapped, stepped wall
#: has its face normal far off the line between cell centres, so the quality control removes the
#: extrusion. `minVol` is 1.382775e-18 in all three runs and gates nothing.
#:
#: See `docs/semiconductor/LAYER_PATH.md`.
MIN_LAYER_FRACTION = 0.1


# Every key OpenFOAM 2412 demands of `addLayersControls`, and that is not a style point: most of
# them are read with `get<>`, so a missing one is a FATAL ERROR raised when the layer pass STARTS,
# which is after the castellation and the whole snap have been paid for. Six were missing here
# (`nRelaxIter`, `nSmoothNormals`, `nSmoothThickness`, `maxFaceThicknessRatio`,
# `minMedialAxisAngle`, `nBufferCellsNoExtrude`), so any layered run on this route would have died
# hours in with the mesh already built. The values are the shipped
# `caseDicts/mesh/generation/snappyHexMeshDict`'s own defaults except where a comment says
# otherwise.
#
# ONE COPY, read by both the snap dict and the post-split layers-only dict: `snappy` and
# `add_layers_only` both call this and neither spells a key itself. Two copies of a mandatory key
# list is how six of them went missing in the first place. THIS COMMENT BELONGS ON THIS FUNCTION
# and had drifted two constants above it, where it described a single float.
def _add_layers_controls(layer_block: str, final_fraction: float = FINAL_LAYER_FRACTION,
                         min_fraction: float = MIN_LAYER_FRACTION) -> str:
    if not 0.0 < final_fraction <= 4.0:
        raise ValueError(f"the final layer is a fraction of the local cell, so it has to be in "
                         f"(0, 4]; got {final_fraction}")
    if not 0.0 < min_fraction < final_fraction:
        raise ValueError(f"the minimum layer ({min_fraction}) has to be positive and under the "
                         f"final layer ({final_fraction}), or every layer is rejected before the "
                         f"pass starts")
    return (
        "addLayersControls\n{\n"
        "    relativeSizes true;\n"
        + layer_block +
        "    expansionRatio 1.5;\n"
        f"    finalLayerThickness {final_fraction:g};\n"
        f"    minThickness {min_fraction:g};\n"
        "    nGrow 0;\n"
        # 120 and 5 are the two knobs measured as mattering for concave cells on this part,
        # against five others that did nothing. The shipped defaults are 100 and 1.
        "    featureAngle 120;\n"
        "    slipFeatureAngle 30;\n"
        "    nSmoothSurfaceNormals 5;\n"
        "    nSmoothNormals 3;\n"
        "    nSmoothThickness 10;\n"
        "    maxFaceThicknessRatio 0.5;\n"
        # 0.6, not 0.3: the difference between a 15.11 um and a 22 um stack per side here.
        "    maxThicknessToMedialRatio 0.6;\n"
        "    minMedialAxisAngle 90;\n"
        "    nMedialAxisIter 10;\n"
        "    nBufferCellsNoExtrude 0;\n"
        "    nRelaxIter 5;\n"
        # 10 / 3, not 50 / 20: measured 11.0x faster with slightly BETTER coverage on the full
        # part, 90.71% against 89.77%.
        "    nLayerIter 10;\n"
        "    nRelaxedIter 3;\n"
        "}\n")


def layer_block_for(patch: str, layers: int) -> str:
    """The `layers {}` entry. THE KEY IS A PATCH NAME, which is the whole of what was wrong.

    `layerParameters` matches patch and group names only, and it says so: asked for a faceZone it
    prints `Cannot find any patch or group names matching fluid` / `Layer specification for fluid
    does not match any patch`, then `No layers to generate ...`, then exits 0. Measured on the
    4-pitch window: 211,328 cells in, 211,328 cells out.

    And with `castellatedMesh false` there is NO interface patch to name during the snap. Measured
    on the same run: the pre-split root mesh carries exactly ONE patch, `domain_box` with 30,168
    faces, and both faceZones are EMPTY (`names 2 ( fluid chip )` in the header, `faceLabels
    List<label> 0()` in each). The patch the layers belong on, `fluid_to_solid` with 25,916 faces,
    does not exist until `splitMeshRegions` makes it. So a layer pass cannot run in the same
    snappy invocation as a castellate-false mesh, whatever the entry is called.
    """
    if not patch or layers < 1:
        return "    layers {}\n"
    return ("    layers\n    {\n"
            f"        {patch} {{ nSurfaceLayers {layers}; }}\n"
            "    }\n")


def add_layers_only(plan: Plan, *, patch: str, layers: int, region: str = "",
                    final_fraction: float = FINAL_LAYER_FRACTION,
                    min_fraction: float = MIN_LAYER_FRACTION) -> str:
    """A snappyHexMeshDict that ONLY adds layers, for a region the split has already made.

    `castellatedMesh false; snap false; addLayers true;` on a mesh that is already built, so the
    only thing it does is extrude `patch`. This is the route the research sweep measured working:
    4 graded layers, 100% extrusion, all-hex, Mesh OK, interface area unchanged to 2.5e-7%. It is
    POST-SPLIT by necessity and not by preference - see `layer_block_for`.

    No geometry and no surfaces: there is nothing to snap to and nothing to refine, and naming a
    surface here would invite snappy to re-read an STL it does not need.
    """
    if layers < 1:
        raise ValueError(f"a layers-only pass needs at least one layer, got {layers}")
    if not patch:
        raise ValueError("a layers-only pass needs the patch to extrude from, by name")
    mv = min_vol_for(plan)
    where = f" on region {region}" if region else ""
    return (HEAD.format(cls="dictionary", loc="system",
                        obj="snappyHexMeshDict" + (f".layers.{region}" if region else ".layers")) +
            f"// layers only{where}: the mesh is built, this pass extrudes {patch} and nothing else\n"
            "castellatedMesh false;\n"
            "snap            false;\n"
            "addLayers       true;\n"
            "mergePatchFaces false;\n\n"
            "geometry {}\n\n"
            "castellatedMeshControls\n{\n"
            "    maxLocalCells 100000000;\n"
            "    maxGlobalCells 2000000000;\n"
            "    minRefinementCells 0;\n"
            "    maxLoadUnbalance 0.10;\n"
            "    nCellsBetweenLevels 1;\n"
            "    features ();\n"
            "    refinementSurfaces {}\n"
            "    resolveFeatureAngle 30;\n"
            "    refinementRegions {}\n"
            "    locationInMesh (0 0 0);\n"
            "    allowFreeStandingZoneFaces false;\n"
            "}\n"
            "snapControls\n{\n"
            "    nSmoothPatch 3;\n"
            "    tolerance 2.0;\n"
            "    nSolveIter 100;\n"
            "    nRelaxIter 8;\n"
            "    nFeatureSnapIter 15;\n"
            "    implicitFeatureSnap false;\n"
            "    explicitFeatureSnap true;\n"
            "    multiRegionFeatureSnap true;\n"
            "}\n"
            + _add_layers_controls(layer_block_for(patch, layers), final_fraction,
                                   min_fraction) +
            "meshQualityControls\n{\n"
            "    maxNonOrtho 65;\n"
            "    maxBoundarySkewness 20;\n"
            "    maxInternalSkewness 4;\n"
            "    maxConcave 80;\n"
            f"    minVol {mv:.6e};\n"
            "    minTetQuality -1e30;\n"
            "    minArea -1;\n"
            "    minTwist 0.02;\n"
            "    minDeterminant 0.001;\n"
            "    minFaceWeight 0.02;\n"
            "    minVolRatio 0.01;\n"
            "    minTriangleTwist -1;\n"
            "    nSmoothScale 4;\n"
            "    errorReduction 0.75;\n"
            "    relaxed { maxNonOrtho 75; }\n"
            "}\n"
            "mergeTolerance 1e-06;\n")


def snappy(plan: Plan, *, inside_solid: tuple[float, float, float],
           surface: str = "", zone: str = "",
           zoned: tuple[tuple[str, str], ...] = (),
           castellate: bool = True, baffled: bool | None = None,
           layers: int = 0, layer_patch: str = "") -> str:
    """The snap. One entry per ZONED SURFACE, and the material that contains them is the complement.

    `zoned` is a sequence of (surface file, zone name) pairs; `surface` and `zone` are the
    one-surface shorthand. The three-region deliverable - plate, coolant, chip - needs two.

    THE RULE IS: NO ZONED SURFACE MAY CONTAIN ANOTHER, and what it costs is measured on the
    dictionary THIS FUNCTION renders - two nested boxes (outer 0.2..0.8, inner 0.4..0.6 m), one
    `refinementSurfaces` entry each, 8,000-cell background from `block_mesh`, image 1:bd444ec2fa19:
    `zoneOuter size:12802  zoneInner size:0`, exit 0 - and that is the ORDER, not the
    containment. The same boxes, background and `locationInMesh` with the two pairs SWAPPED
    give `zoneInner size:512  zoneOuter size:12290` (512 + 12290 = 12802), both zones
    populated: the entry listed FIRST takes the overlap. Nesting is silent damage when the
    CONTAINING surface is listed first, and `splitMeshRegions -cellZonesOnly` then looks for
    a region that is not there. The plate
    envelope CONTAINS the coolant, which is why the plate is never a zoned surface.

    It is NOT "only one surface", and that is measured the same way: `zoneLeft size:10272
    zoneRight size:10272` for two disjoint boxes on the same background, and on the real part
    coolant and chip are disjoint - coolant from y 21.610 up, chip from 20.130 down - with a
    two-zone run producing three regions (fluid 5,824 / chip 3,328 / solid 17,472, two conformal
    interfaces, 100% hexahedra, Mesh OK).

    NOTHING HERE CHECKS THE RULE, BECAUSE NOTHING HERE CAN BREAK IT. The product's `zoned` is
    `driver.drive`'s one-element literal and the containing material is the complement, so `pairs`
    is length 1 on every path in `src/`; see this module's trap 5 for the whole argument and for
    the two claims about the failure mode that the measurement above refutes.

    `inside_solid` is a point in the material that is NOT any named zone, so the castellation keeps
    the whole background and simply marks the inside of each closed surface. Put it in the fluid
    and the solid is deleted, leaving nothing for `complement_zone` to work with: measured 11,648
    cells kept against 1,352.

    `surface_levels` from the plan go on every surface isotropically, which is right for a passage
    wide enough not to need anisotropy: the broad serpentine measures 2.112 mm and two levels
    carry it from 4.26 to 17.1 cells across, paid for only near the surface.

    `castellate=False` WAS SOLD AS A WAY PAST A HARD BLOCK AND IT IS NOT ONE. snappy does abort in
    hexRef8 on a mesh `refineMesh` has left transition cells in - `cell 355 of level 0 uses more
    than 8 points of equal or lower level` - and the trigger, `danglingCellRefine`, really has no
    dict control anywhere in the shipped dicts or in libsnappyHexMesh.so. Every word of that is
    still true. What does not follow is the conclusion: `refineMesh` is the only local refiner here
    ONLY BECAUSE castellation is off. Take the ladder away and let castellation do the local
    refinement and there are no transition cells to abort on. Measured on the real customer surface,
    14 Dec 2026 - `castellatedMesh true` with NO `refineMesh` pass finishes, snaps, splits and reads
    `Mesh OK`. The full table and the arms are in `native.stages`.

    The earlier "castellate True ABORTS" line was measured on a window that had 48 transition cells
    in it, i.e. after a `refineMesh` ladder. It is a true statement about that mesh and it was being
    read as a statement about castellation.

    With castellation off the cellZones cannot come from it: `surface_to_cell_zones` makes them. And
    off is still the DEFAULT, for a cost reason rather than a block: hexRef8 halves all three axes
    per level, so a castellated plan sizes its background at `delivered_cell * 2 ** levels`
    (`plan.plan_castellated`) and the real plate then prices, at its cheapest level, at
    289,315,193 cells against the delivered 69,704,256 - 4.151x (`plan.CASTELLATED_PLATE_PRICE`,
    which is the one table this tree quotes). THAT IS ARITHMETIC: a wetted area
    measured off the customer's surface times a shell factor measured on four window meshes, with
    nothing at plate scale ever built. The 205,076,034 and the "2.96x" this note used to carry are
    not reachable from this code at any level; `native.stages` has the table. What castellation
    buys for the 4.151x is the only thing the customer asked for - 95.0% of the angled wall kept at
    10 degrees against the staircase's 0.0%, and a wall 0.227 um from the CAD area-weighted against
    10.903 um - and it costs mesh quality the staircase does not: only two of the six measured arms
    read `Mesh OK` on both regions, again `native.stages`.
    """
    pairs = tuple(zoned) if zoned else ((surface, zone),)
    if not all(s and z for s, z in pairs):
        raise ValueError("snappy needs at least one (surface, zone) pair")
    if len({z for _, z in pairs}) != len(pairs):
        raise ValueError(f"two surfaces claim the same zone: {pairs}")
    lv = int(plan.surface_levels)
    # THE STAIRCASE SHAPE IS NOT RENDERABLE. `refinementSurfaces { level (n n); }` inside a dict
    # whose `castellatedMesh` is false is the exact dictionary that delivered a mesh called
    # body-fitted whose wall was 100.0000% axis-aligned: snappy reads the level, does not
    # castellate, and the level is a line of text. The refusal used to live in
    # `runner._run_bodyfit_local` and only against a payload key, so every caller that rendered the
    # dict directly - `native.stages` included, which passes its own `castellate` kwarg - could
    # still write it. A contradiction between the plan and the dict is refused HERE, where the text
    # is written, rather than hours later or not at all.
    if lv > 0 and not castellate:
        raise ValueError(
            f"this plan asks for surface level {lv} and `castellate` is False. snappy would write "
            f"`refinementSurfaces {{ level ({lv} {lv}); }}` into a dict with `castellatedMesh "
            f"false` and then refine nothing - the shape that delivered a staircase and called it "
            f"body-fitted. A plan with a level on its surfaces IS the castellated recipe "
            f"(`Plan.castellated`); pass `castellate=True`, or plan with no level")
    mv = min_vol_for(plan)
    # THE SNAP CONTROLS ARE THE PLAN'S OWN ANSWER, like `castellate` - see `Plan.baffled`. The
    # kwarg exists so a harness can render both arms off one plan; the product passes nothing.
    baf = bool(plan.baffled) if baffled is None else bool(baffled)
    bskew = BAFFLED_MAX_BOUNDARY_SKEWNESS if baf else 20
    fweight = BAFFLED_MIN_FACE_WEIGHT if baf else 0.02
    vratio = BAFFLED_MIN_VOL_RATIO if baf else 0.01
    names = [s.rsplit(".", 1)[0] for s, _ in pairs]
    layer_block = layer_block_for(layer_patch, layers)
    geometry = "".join(f"    {s} {{ type triSurfaceMesh; name {n}; }}\n"
                       for (s, _), n in zip(pairs, names))
    features = "".join(f'{{ file "{n}.eMesh"; level {lv}; }} ' for n in names)
    surfaces = "".join(
        f"        {n}\n        {{\n"
        f"            level ({lv} {lv});\n"
        f"            cellZone {z};\n"
        f"            faceZone {z};\n"
        "            cellZoneInside inside;\n"
        "        }\n"
        for n, (_, z) in zip(names, pairs))
    return (HEAD.format(cls="dictionary", loc="system", obj="snappyHexMeshDict") +
            f"castellatedMesh {'true' if castellate else 'false'};\n"
            "snap            true;\n"
            f"addLayers       {'true' if layers else 'false'};\n"
            "geometry\n{\n" + geometry + "}\n"
            "castellatedMeshControls\n{\n"
            "    maxLocalCells 100000000;\n"
            "    maxGlobalCells 2000000000;\n"
            "    minRefinementCells 0;\n"
            "    maxLoadUnbalance 0.10;\n"
            "    nCellsBetweenLevels 3;\n"
            f"    features ( {features});\n"
            "    refinementSurfaces\n    {\n" + surfaces + "    }}\n"
            "    resolveFeatureAngle 30;\n"
            "    refinementRegions {{}}\n"
            "    locationInMesh ({:.12g} {:.12g} {:.12g});\n".format(*inside_solid) +
            "    allowFreeStandingZoneFaces true;\n"
            "}\n"
            "snapControls\n{\n"
            # 100 / 8, not the tutorials' 30 / 5: the snap has to move points up to half a cell
            # inside a 13-cell gap, and 100 / 8 is where it was measured landing the wall within
            # 0.0002 um of the CAD, area-weighted, over 784 interface faces.
            "    nSmoothPatch 3;\n"
            "    tolerance 2.0;\n"
            "    nSolveIter 100;\n"
            "    nRelaxIter 8;\n"
            "    nFeatureSnapIter 15;\n"
            "    implicitFeatureSnap false;\n"
            "    explicitFeatureSnap true;\n"
            "    multiRegionFeatureSnap true;\n"
            "}\n"
            # ONE COPY, from `_add_layers_controls`. This block was inline here AND in
            # `add_layers_only`, which is the second-source-of-truth shape that let six mandatory
            # keys go missing in the first place - and the second copy appeared the moment a
            # layers-only dict was added. Whatever the snap pass needs, the layers-only pass needs
            # the same.
            + _add_layers_controls(layer_block) +
            # All thirteen are the shipped `meshQualityDict.cfg`'s own values except `minVol`,
            # which trap 2 explains, and `minTetQuality`, which is left at the shipped 1e-15
            # BECAUSE it is dimensionless: volume over length cubed is scale-invariant, so unlike
            # `minVol` it never needed changing for a 7.74 um cell. Nothing here is a guess.
            "meshQualityControls\n{\n"
            "    maxNonOrtho 75;\n"
            f"    maxBoundarySkewness {bskew:g};\n"
            "    maxInternalSkewness 4;\n"
            "    maxConcave 80;\n"
            f"    minVol {mv:.3g};\n"
            "    minTetQuality 1e-15;\n"
            "    minArea -1;\n"
            "    minTwist 0.02;\n"
            "    minDeterminant 0.001;\n"
            f"    minFaceWeight {fweight:g};\n"
            f"    minVolRatio {vratio:g};\n"
            "    minTriangleTwist -1;\n"
            "    nSmoothScale 4;\n"
            "    errorReduction 0.75;\n"
            # MANDATORY ONCE THE LAYER LOOP REACHES `nRelaxedIter`, and that is iteration 3 here,
            # so a layered run hits it. `relaxed` is read with `subDict`, which is a fatal error
            # when absent - another way a layer pass dies after the whole snap is paid for. The
            # value is the shipped `meshQualityDict.cfg`'s own.
            "    relaxed { maxNonOrtho 75; }\n"
            "}\n"
            # 1e-8 is RELATIVE to the bounding box, so on this 0.2 m part it is 2 nm - a hundredth
            # of the 0.2 um the snap moves a point and four orders under the 7.74 um cell. It is
            # named because it is the real cause of trap 1: snappy multiplies it by the bounding
            # box to get the merge distance it then refuses to write at 6 digits, and that refusal
            # fires on a geometry as ordinary as a unit cube.
            "mergeTolerance 1e-8;\n")


def decompose_par(ranks: int, *, preserve_face_zones: tuple[str, ...] = ()) -> str:
    """The decomposition the MESH stages run under, read by both decomposePar and redistributePar.

    `scotch`, which is the OPPOSITE of what the solve needs, and the reason it is safe here is
    worth writing down. A conjugate SOLVE must use `simple` with a matched `n`: a face on
    `fluid_to_solid` and its partner on `solid_to_fluid` have to land on the same rank, or the
    mapped-patch map becomes a distributed all-to-all search - measured as the difference between
    a run that never finished an iteration and one that takes 15.4 s.

    THE SPLIT RUNS DECOMPOSED NOW, so the old reason written here - "the mapped patches do not
    EXIST until `splitMeshRegions` makes them" - is not the reason any more.
    `native._parallelise` puts `splitMeshRegions -cellZonesOnly` under mpirun on the arrangement
    it measured, and its own comment records what that writes: `fluid_to_solid` and
    `solid_to_fluid` as `mappedWall` INSIDE the processor directories, before any merge. What
    makes `scotch` safe is that nothing opens them there: NO STAGE RUNS between the split and the
    per-region `reconstructParMesh` (the one thing the runner reads at that point is processor0's
    `system/<region>/` dicts, not a boundary file), `checkMesh` is deliberately held until after
    the merges so it reads the files that are delivered, and a merge leaves ZERO processor
    patches - so the decomposition this dictionary chose is gone before anything can build a
    mapped-patch map on it, and the solve decomposes the delivered mesh itself with `simple`.
    NOBODY HAS MEASURED A MAPPED-PATCH MAP BUILT ON A SCOTCH DECOMPOSITION HERE, so what one would
    cost on this chain is unknown rather than cheap. (On `_parallelise`'s fallback arrangement - a
    plan that asks for layers, or a tail it does not recognise - the mesh is merged first and the
    tail including the split runs on one core, so the question does not arise there at all.)

    `preserve_face_zones` IS NOT OPTIONAL ON A BAFFLED PLAN AND THE ROUTE IS DEAD IN PARALLEL
    WITHOUT IT. A faceZone whose faces straddle a processor boundary cannot be baffled: snappy
    FOAM-FATALs at `meshRefinementBaffles.C:937` with

        Had 2815 baffles to create but encountered 2667 slave faces originating from patcheable
        faces

    measured at 8 ranks on this part. The constraint tells the decomposer to keep every face of
    the named zones on one rank, and `redistributePar` then prints `Selecting
    decompositionConstraint preserveFaceZones` and snappy prints the serial baffle count exactly -
    `Created 20389 baffles` on the arm that was re-run both ways, and 35,541 on four arms at 8
    ranks. `native._parallelise` puts it on `redistributePar` and NOT on `decomposePar`, because
    the ladder's own `decomposePar` runs before the faceZone exists: there is nothing to preserve
    yet, and the zone is built decomposed in the stage after it.

    So the only thing this decomposition has to do is put an equal number of cells on each rank.

    It must balance CELLS and not space. The refinement is local to the plan's fine box, so a
    coordinate split of the background is already wrong before the first halving and gets worse
    with every one. Measured on a shrunken copy of the real chain with `simple; n (8 1 1)`:
    snappy reported `unbalance:1.94`, which caps an 8-rank speedup near 4.1x however well the
    stage itself scales. `redistributePar` reads this same dictionary after the last halving, so a
    cell-counting method re-levels the mesh immediately before the snap - the stage that holds
    most of the wall clock.
    """
    if int(ranks) < 2:
        raise ValueError(f"a decomposition needs at least 2 subdomains, got {ranks!r}")
    keep = tuple(str(z) for z in preserve_face_zones)
    cons = ""
    if keep:
        cons = ("constraints\n{\n"
                f"    faces {{ type preserveFaceZones; zones ({' '.join(keep)}); enabled true; }}\n"
                "}\n")
    return (HEAD.format(cls="dictionary", loc="system", obj="decomposeParDict") +
            f"numberOfSubdomains {int(ranks)};\n"
            "method          scotch;\n" + cons)
