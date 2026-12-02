#!/usr/bin/env python3
"""Three regions with a MULTI-BLOCK y, so every measured plane lands exactly on a cell face.

WHY A SINGLE BLOCK IS NOT GOOD ENOUGH, measured. three2.py uses one uniform y block and lands the
chip interface exactly while leaving the coolant floor 88.5 nm off - 0.08% of a cell, which looked
negligible. It is not:

    eng2  (floor exactly on a cell face)   wall error area-weighted 0.0004 um, p99 0.0235
    tri3  (floor 88.5 nm off)              wall error area-weighted 0.1261 um, p99 3.0864

A 35x amplification from 88.5 NANOMETRES. And it does not land where you would guess. The floor and
ceiling faces - the ones normal to the misaligned axis - are only 0.55 um out and carry 1.4% of the
area. The damage is in the FIRST ROW OF SIDEWALL CELLS just above the floor, at y 21.6216 to
21.6236 mm, whose normals come out tilted about 12.5 degrees: (-0.976, -0.217, -0.007). The snap has
to move the floor, and in doing so it drags the bottom edge of every adjacent sidewall face sideways.

So: a sub-100-nanometre misalignment on a coarse axis does NOT stay on that axis. The snap
redistributes it into the fine-axis faces, amplified. Align every plane, or pay for it somewhere
you were not looking.

THE FIX. blockMesh takes several blocks that share faces, and blocks adjacent along y need only
agree on nx and nz, which they do. So one block per band, each with its own uniform division, and
every one of the three measured planes is a block boundary.

Run: .venv/bin/python3 -I /home/rehaan/af/three3.py [case dir]
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")

IMAGE = "us-central1-docker.pkg.dev/hexera-dev/mesh/mesh:semi-60c50209-20261125-0054"
BASHRC = "/usr/lib/openfoam/openfoam2412/etc/bashrc"
FLUID = "/home/rehaan/corintis_fitted/fluid.stl"
CHIP = "/home/rehaan/clean_stl/chip_fit.stl"

IFACE_Y = 0.020110179      # plate envelope bottom face
CHIP_TOP = 0.020130178     # chip top face: 19.999 um ABOVE the plate bottom
BAND_LO = 0.021610178      # coolant floor
BAND_HI = 0.023110000      # coolant ceiling

WIN_X = (0.01995333, 0.020758368)
WIN_Z = (0.040400, 0.041205038)
FINE_X = 7.7408e-6
Z_CELL = 100.63e-6
BAND_NY = 14
CHIP_CELLS = 4


def head(cls, loc, obj):
    return (f"FoamFile\n{{\n    version 2.0; format ascii; class {cls};\n"
            f"    location \"{loc}\"; object {obj};\n}}\n")


def main(argv):
    case = Path(argv[1] if len(argv) > 1 else "/home/rehaan/af/tri4")
    x0, x1 = WIN_X
    z0, z1 = WIN_Z
    nx = max(1, round((x1 - x0) / FINE_X))
    nz = max(1, round((z1 - z0) / Z_CELL))

    # One block per band. Every boundary is a MEASURED plane, so every one lands exactly.
    # The chip zone will reach up to CHIP_TOP, so that is a plane too: four y levels, three blocks.
    band_cell = (BAND_HI - BAND_LO) / BAND_NY
    levels = [CHIP_TOP - CHIP_CELLS * band_cell, CHIP_TOP, BAND_LO, BAND_HI]
    counts = [CHIP_CELLS,
              max(1, round((BAND_LO - CHIP_TOP) / band_cell)),
              BAND_NY]
    names = ["chip slab", "metal", "coolant band"]

    print(f"window   x {x0 * 1e3:.4f}..{x1 * 1e3:.4f}  z {z0 * 1e3:.4f}..{z1 * 1e3:.4f} mm")
    print(f"band cell {band_cell * 1e6:.4f} um   nx {nx}  nz {nz}")
    tot = 0
    for i, (n, k) in enumerate(zip(names, counts)):
        h = levels[i + 1] - levels[i]
        print(f"  block {i} {n:<13} y {levels[i] * 1e3:.6f}..{levels[i + 1] * 1e3:.6f} mm  "
              f"{k:3d} cells of {h / k * 1e6:8.4f} um")
        tot += nx * k * nz
    print(f"  total    {tot:,} cells")
    print("  every one of the four y levels IS a block boundary, so it lands exactly")

    if case.exists():
        shutil.rmtree(case)
    (case / "constant" / "triSurface").mkdir(parents=True)
    (case / "system").mkdir(exist_ok=True)
    shutil.copy(FLUID, case / "constant" / "triSurface" / "coolant.stl")
    shutil.copy(CHIP, case / "constant" / "triSurface" / "chip.stl")

    from meshpipeline.engines.bodyfit import dicts as D
    for name, text in D.case_skeleton().items():
        (case / "system" / name).write_text(text)

    # Vertices by Z level, with X innermost, because a block's division triple follows its OWN
    # local axes: i is vertex 0->1, j is 0->3 and k is 0->4. The canonical OpenFOAM ordering makes
    # the first four vertices the k=0 face walked x then y, which gives i=+x, j=+y, k=+z. Order
    # them any other way and (nx ny nz) is applied to scrambled axes - blockMesh catches it as a
    # "Sub-division mismatch" between the shared faces of two stacked blocks.
    L = len(levels)

    def ix(zi, yi, xi):
        return zi * (L * 2) + yi * 2 + xi

    verts = []
    for z in (z0, z1):
        for y in levels:
            for x in (x0, x1):
                verts.append((x, y, z))
    vtxt = "\n".join("    ({:.12g} {:.12g} {:.12g})".format(*p) for p in verts)

    blocks = []
    for i, k in enumerate(counts):
        b = [ix(0, i, 0), ix(0, i, 1), ix(0, i + 1, 1), ix(0, i + 1, 0),
             ix(1, i, 0), ix(1, i, 1), ix(1, i + 1, 1), ix(1, i + 1, 0)]
        blocks.append(f"    hex ({' '.join(str(v) for v in b)}) ({nx} {k} {nz}) "
                      "simpleGrading (1 1 1)")

    # defaultPatch takes every face not shared between two blocks, so the outer boundary of a
    # stack needs no hand-written face lists - which for three blocks would be twenty-two of them.
    (case / "system" / "blockMeshDict").write_text(
        head("dictionary", "system", "blockMeshDict") + "scale 1;\n"
        "vertices\n(\n" + vtxt + "\n);\n"
        "blocks\n(\n" + "\n".join(blocks) + "\n);\n"
        "edges ();\n"
        "defaultPatch { name window; type patch; }\n"
        "boundary ();\n"
        "mergePatchPairs ();\n")

    (case / "system" / "surfaceFeatureExtractDict").write_text(
        head("dictionary", "system", "surfaceFeatureExtractDict")
        + "".join(f"{s}\n{{\n    extractionMethod extractFromSurface;\n"
                  "    includedAngle 150;\n"
                  "    subsetFeatures { nonManifoldEdges no; openEdges yes; }\n"
                  "    writeObj no;\n}\n" for s in ("coolant.stl", "chip.stl")))

    inside = ((x0 + x1) / 2, 0.5 * (CHIP_TOP + BAND_LO), (z0 + z1) / 2)
    min_vol = max(1e-30, min(FINE_X, band_cell, Z_CELL) ** 3 * 1e-4)
    print("inside   the metal at ({:.9f} {:.9f} {:.9f})".format(*inside))

    surf = "".join(
        f"        {n}\n        {{\n            level (0 0);\n"
        f"            cellZone {z};\n            faceZone {z};\n"
        "            cellZoneInside inside;\n        }\n"
        for n, z in (("coolant", "fluid"), ("chip", "chip")))
    (case / "system" / "snappyHexMeshDict").write_text(
        head("dictionary", "system", "snappyHexMeshDict")
        + "castellatedMesh true;\nsnap true;\naddLayers false;\n"
          "geometry { coolant.stl { type triSurfaceMesh; name coolant; }\n"
          "           chip.stl { type triSurfaceMesh; name chip; } }\n"
          "castellatedMeshControls\n{\n"
          "    maxLocalCells 100000000;\n    maxGlobalCells 200000000;\n"
          "    minRefinementCells 0;\n    maxLoadUnbalance 0.10;\n    nCellsBetweenLevels 3;\n"
          "    features ( { file \"coolant.eMesh\"; level 0; }"
          " { file \"chip.eMesh\"; level 0; } );\n"
          "    refinementSurfaces\n    {\n" + surf + "    }}\n"
          "    resolveFeatureAngle 30;\n    refinementRegions {{}}\n"
          "    locationInMesh ({:.12g} {:.12g} {:.12g});\n".format(*inside) +
          "    allowFreeStandingZoneFaces true;\n}\n"
          "snapControls\n{\n    nSmoothPatch 3;\n    tolerance 2.0;\n    nSolveIter 100;\n"
          "    nRelaxIter 8;\n    nFeatureSnapIter 15;\n    implicitFeatureSnap false;\n"
          "    explicitFeatureSnap true;\n    multiRegionFeatureSnap true;\n}\n"
          "addLayersControls\n{\n    relativeSizes true;\n    layers {}\n"
          "    expansionRatio 1.5;\n    finalLayerThickness 0.5;\n    minThickness 0.1;\n"
          "    nGrow 0;\n    featureAngle 120;\n    nSmoothSurfaceNormals 5;\n"
          "    maxThicknessToMedialRatio 0.6;\n    nLayerIter 10;\n    nRelaxedIter 3;\n}\n"
          "meshQualityControls\n{\n    maxNonOrtho 75;\n    maxBoundarySkewness 20;\n"
          "    maxInternalSkewness 4;\n    maxConcave 80;\n"
          f"    minVol {min_vol:.3g};\n    minTetQuality 1e-15;\n    minArea -1;\n"
          "    minTwist 0.02;\n    minDeterminant 0.001;\n    minFaceWeight 0.02;\n"
          "    minVolRatio 0.01;\n    minTriangleTwist -1;\n    nSmoothScale 4;\n"
          "    errorReduction 0.75;\n}\nmergeTolerance 1e-8;\n")

    (case / "system" / "topoSetDict.complement").write_text(
        head("dictionary", "system", "topoSetDict")
        + "actions\n(\n"
          "    { name metalCells; type cellSet; action new; source zoneToCell;"
          " zones (fluid chip); }\n"
          "    { name metalCells; type cellSet; action invert; }\n"
          "    { name solid; type cellZoneSet; action new; source setToCellZone;"
          " set metalCells; }\n);\n")
    print("case written")

    uid = os.getuid()
    stages = ("blockMesh > log.blockMesh 2>&1; "
              "surfaceFeatureExtract > log.sfe 2>&1; "
              "snappyHexMesh -overwrite > log.snappyHexMesh 2>&1; "
              "topoSet -dict system/topoSetDict.complement > log.topoSet 2>&1; "
              "splitMeshRegions -cellZonesOnly -overwrite > log.split 2>&1; "
              "checkMesh -constant -allRegions > log.checkMesh 2>&1; true")
    subprocess.run(f"docker run --rm -u {uid}:{uid} -v {case.resolve()}:/case -w /case "
                   f"--entrypoint bash {IMAGE} -lc \"source {BASHRC}; {stages}\"",
                   shell=True, check=False)

    bm = case / "log.blockMesh"
    if bm.exists():
        t = bm.read_text(errors="replace")
        for key in ("inside-out", "FATAL", "Creating topology blocks", "End"):
            if key in t:
                print(f"blockMesh {key}")
    from meshpipeline.engines.bodyfit import native as N
    log = case / "log.snappyHexMesh"
    if log.exists():
        t = log.read_text(errors="replace")
        v = N.snappy_verdict(t)
        print(f"snap     finished={v['finished']} illegal={v['illegal']} "
              f"cells={v['snapped_cells']} {v['why']}")
        print(f"         flood line x{t.count('already marked as being in zone')}")
    zf = case / "constant" / "polyMesh" / "cellZones"
    if zf.exists():
        z = N.cell_zones(zf.read_text(errors="replace"))
        print("zones    " + ", ".join(f"{k} {n:,}" for k, n in z.items())
              + f"   (sum {sum(z.values()):,})")
    sl = case / "log.split"
    if sl.exists():
        print(f"split    {N.split_verdict(sl.read_text(errors='replace'))}")
    cm = case / "log.checkMesh"
    if cm.exists():
        for line in cm.read_text(errors="replace").splitlines():
            if any(w in line for w in ("cells:", "hexahedra", "polyhedra:", "Max aspect",
                                       "non-orthogonality", "Max skewness", "Mesh OK", "Failed")):
                print("check    " + line.strip())

    # and the measurement that justified the multi-block
    try:
        from meshpipeline.engines.bodyfit import gates as G
        p = M_patch(case)
        print()
        print("the number this was all for:")
        # `gate_position` takes `measure.wall_position_error`'s REPORT and a cell, not a
        # patch. Handing it the patch raised inside the gate and the except below printed
        # "could not measure the wall", so this devtool has never shown the number it says
        # it is all for.
        err = M.wall_position_error(p, M_tri(case)) if "M_tri" in dir() else None
        if err is None:
            print("  (this devtool has no CAD surface to measure against; "
                  "use bodyfit_engine_three.py --measure-only)")
        else:
            print("  " + G.gate_position(err, M.cell_from_patch_areas(p).get("cell_m")).line())
    except Exception as e:                                        # noqa: BLE001
        print(f"(could not measure the wall: {e})")
    return 0


def M_patch(case: Path):
    from meshpipeline.engines.bodyfit import measure as M
    p = M.patch_geometry(case / "constant" / "fluid" / "polyMesh", "fluid_to_solid")
    with open(FLUID, "rb") as f:
        f.read(80)
        n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
        raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
    tri = raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)
    tlo, thi = tri.min(axis=1), tri.max(axis=1)
    c = p.centre
    keep = np.ones(len(tri), dtype=bool)
    for i in range(3):
        keep &= (thi[:, i] >= c[:, i].min() - 3e-3) & (tlo[:, i] <= c[:, i].max() + 3e-3)
    return M.wall_position_error(p, tri[keep], band=(BAND_LO, BAND_HI))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
