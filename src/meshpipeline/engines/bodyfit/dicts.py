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

  2. `minVol`. The shipped `meshQualityDict` carries an ABSOLUTE face-pyramid volume of 1e-13 m3.
     A 7.74 um cube's pyramids are 7.7e-17, which is 2,156,011x below it, so every face of a
     perfect mesh reads illegal and layers go to 0% AT EXIT CODE 0. It is set from the cell here.
     `minTetQuality` is NOT cleared: it is volume over length cubed, dimensionless and
     scale-invariant, so it was never the blocker and clearing it only disables inverted-cell
     detection.

  3. The blockMesh vertex ORDER. Going 0 -> 1 -> 2 -> 3 the right-hand normal must point from face
     0123 toward face 4567, or blockMesh refuses the block as "inside-out" after printing six
     negative-pyramid-volume warnings that read like a geometry problem and are not.

  4. `zoneToCell`, not `cellToCell`. snappy writes a cell ZONE; `cellToCell` looks for a cell SET
     of that name and dies with `cannot find file ".../polyMesh/sets/coolant"`. And the second
     zone is not optional: `splitMeshRegions -cellZonesOnly` refuses any mesh with one unzoned
     cell and names the first it finds.

  5. ONE surface in `refinementSurfaces`, not two. A plate envelope CONTAINS the coolant volume, so
     a coolant cell is inside both surfaces, the later dict entry wins, and OpenFOAM floods
     `findCellZoneInsideWalk ... but already marked as being in zone <name>` once per cell. The
     second material is the COMPLEMENT and `topoSet` makes it after meshing.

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

#: How far below the smallest cell edge the absolute face-pyramid floor sits. Four orders is far
#: enough that no real cell is near it and close enough that a degenerate one still trips.
MIN_VOL_SAFETY = 1e-4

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
        "application simpleFoam;\n"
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


def block_mesh(plan: Plan, *, patch: str = "domain_box") -> str:
    """One hex block over the plan's domain, at the plan's background divisions.

    THE VERTEX ORDER IS LOAD-BearING. See trap 3. The first four vertices walk the low face of the
    THIRD axis in x then y, so the right-hand normal points along +z and the block extrudes toward
    4567. Get it backwards and blockMesh calls the block "inside-out".
    """
    d = plan.domain
    x0, y0, z0 = d.lo
    x1, y1, z1 = d.hi
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    verts = "\n".join("    ({:.12g} {:.12g} {:.12g})".format(*p) for p in v)
    faces = ("(0 3 2 1)", "(4 5 6 7)", "(0 4 7 3)", "(1 2 6 5)", "(0 1 5 4)", "(3 7 6 2)")
    nx, ny, nz = plan.divisions()
    return (HEAD.format(cls="dictionary", loc="system", obj="blockMeshDict") +
            "scale 1;\n"
            "vertices\n(\n" + verts + "\n);\n"
            f"blocks\n(\n    hex (0 1 2 3 4 5 6 7) ({nx} {ny} {nz}) simpleGrading (1 1 1)\n);\n"
            "edges ();\n"
            f"boundary\n(\n    {patch} {{ type patch; faces ( " + " ".join(faces) + " ); }\n);\n"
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


def complement_zone(have: str, want: str) -> str:
    """Make the second material's cellZone as the complement of the first.

    `zoneToCell`, not `cellToCell`: see trap 4. And this is not optional - `splitMeshRegions
    -cellZonesOnly` refuses a mesh with any unzoned cell and names the first one it finds.
    """
    return (HEAD.format(cls="dictionary", loc="system", obj="topoSetDict") +
            "actions\n(\n"
            f"    {{ name {want}Cells; type cellSet; action new; source zoneToCell;"
            f" zones ({have}); }}\n"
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


def min_vol_for(plan: Plan) -> float:
    """The absolute face-pyramid floor, from the plan's own smallest cell edge. See trap 2."""
    return max(1e-30, min(plan.target_m) ** 3 * MIN_VOL_SAFETY)


def snappy(plan: Plan, *, surface: str, zone: str, inside_solid: tuple[float, float, float],
           layers: int = 0, layer_patch: str = "") -> str:
    """The snap, with one surface carrying one cellZone, and the solid as the complement.

    `inside_solid` is a point in the material that is NOT the named zone, so the castellation keeps
    the whole background and simply marks the inside of the closed surface. Put it in the fluid and
    the solid is deleted, leaving nothing for `complement_zone` to work with.

    `surface_levels` from the plan go on the surface isotropically, which is right for a passage
    wide enough not to need anisotropy: the broad serpentine measures 2.112 mm and two levels
    carry it from 4.26 to 17.1 cells across, paid for only near the surface.
    """
    lv = int(plan.surface_levels)
    mv = min_vol_for(plan)
    name = surface.rsplit(".", 1)[0]
    layer_block = "    layers {}\n"
    if layers and layer_patch:
        layer_block = ("    layers\n    {\n"
                       f"        {layer_patch} {{ nSurfaceLayers {layers}; }}\n"
                       "    }\n")
    return (HEAD.format(cls="dictionary", loc="system", obj="snappyHexMeshDict") +
            "castellatedMesh true;\n"
            "snap            true;\n"
            f"addLayers       {'true' if layers else 'false'};\n"
            f"geometry {{ {surface} {{ type triSurfaceMesh; name {name}; }} }}\n"
            "castellatedMeshControls\n{\n"
            "    maxLocalCells 100000000;\n"
            "    maxGlobalCells 2000000000;\n"
            "    minRefinementCells 0;\n"
            "    maxLoadUnbalance 0.10;\n"
            "    nCellsBetweenLevels 3;\n"
            f'    features ( {{ file "{name}.eMesh"; level {lv}; }} );\n'
            # ONE surface, carrying ONE cellZone. See trap 5.
            "    refinementSurfaces\n    {\n"
            f"        {name}\n        {{\n"
            f"            level ({lv} {lv});\n"
            f"            cellZone {zone};\n"
            f"            faceZone {zone};\n"
            "            cellZoneInside inside;\n"
            "        }\n    }\n"
            "    resolveFeatureAngle 30;\n"
            "    refinementRegions {}\n"
            "    locationInMesh (%.12g %.12g %.12g);\n" % inside_solid +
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
            "addLayersControls\n{\n"
            "    relativeSizes true;\n"
            + layer_block +
            "    expansionRatio 1.5;\n"
            "    finalLayerThickness 0.5;\n"
            "    minThickness 0.1;\n"
            "    nGrow 0;\n"
            # 120 and 5 are the two knobs measured as mattering for concave cells on this part,
            # against five others that did nothing.
            "    featureAngle 120;\n"
            "    nSmoothSurfaceNormals 5;\n"
            # 0.6, not 0.3: the difference between a 15.11 um and a 22 um stack per side here.
            "    maxThicknessToMedialRatio 0.6;\n"
            # 10 / 3, not 50 / 20: measured 11.0x faster with slightly BETTER coverage on the full
            # part, 90.71% against 89.77%.
            "    nLayerIter 10;\n"
            "    nRelaxedIter 3;\n"
            "}\n"
            "meshQualityControls\n{\n"
            "    maxNonOrtho 75;\n"
            "    maxBoundarySkewness 20;\n"
            "    maxInternalSkewness 4;\n"
            "    maxConcave 80;\n"
            f"    minVol {mv:.3g};\n"
            "    minTetQuality 1e-15;\n"
            "    minArea -1;\n"
            "    minTwist 0.02;\n"
            "    minDeterminant 0.001;\n"
            "    minFaceWeight 0.02;\n"
            "    minVolRatio 0.01;\n"
            "    minTriangleTwist -1;\n"
            "    nSmoothScale 4;\n"
            "    errorReduction 0.75;\n"
            "}\n"
            "mergeTolerance 1e-8;\n")
