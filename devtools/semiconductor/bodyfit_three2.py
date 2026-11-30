#!/usr/bin/env python3
"""Build a THREE-region case - coolant, plate metal, chip - which has never been attempted.

Every mesh this route has produced is two regions. Corintis asked for the plate and the chip meshed
separately and conformal at their interface, so three is the deliverable shape and two is a
rehearsal.

TWO THINGS A FIRST ATTEMPT GOT WRONG, both worth writing down.

  CLIPPING THE CHIP SURFACE DESTROYS IT. chip_fit.stl is 96 triangles for a 70 x 78.6 mm part, so
  its top face is TWO triangles spanning the whole footprint. Clipped to an 0.8 mm window it is a
  flat plane and not a closed surface, and snappy has nothing to be inside of. So the surfaces go
  in WHOLE, exactly as the two-region recipe does: closed surfaces, window-sized background,
  locationInMesh in the metal.

  A UNIFORM y BLOCK CANNOT LAND ON THREE ARBITRARY PLANES. The first attempt summed three division
  counts and then spread them uniformly, which put the interface 24,977 nm from the nearest cell
  face - and the whole reason the channel floor went from 50 um off the CAD to 59 nanometres is that
  a coarse direction lands on a real plane. So the cell is DERIVED from the planes:
  (BAND_HI - IFACE_Y) / 28 = 107.136 um puts the coolant floor exactly 14 cells above the interface,
  because the two measured gaps happen to be 1.499999 and 1.499822 mm.

THE ZONE STRUCTURE, and why it is not just "add a second surface". Two NESTED closed surfaces each
carrying cellZoneInside make every inner cell a member of both, the later entry wins, and OpenFOAM
floods `already marked as being in zone` once per cell. The plate envelope CONTAINS the coolant,
which is why the two-region recipe zones ONE surface and makes the metal by complement. Coolant and
chip are DISJOINT - coolant from y 21.610 up, chip from 20.130 down - so each can carry a zone and
the metal is the complement of both. That is the structure under test, and the run reports how many
times that flood line appears.

Run: .venv/bin/python3 -I /home/rehaan/af/three2.py [case dir]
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

#: Measured off the surfaces themselves - see /home/rehaan/af/INTERFACE_FINDING.md.
IFACE_Y = 0.020110179      # plate envelope bottom face, 67 faces, 3462.4070 mm2
CHIP_TOP = 0.020130178     # chip top face, 2 faces, 49.900 x 59.235 mm
BAND_LO = 0.021610178      # coolant floor, 9,230 faces
BAND_HI = 0.023110000      # coolant ceiling

WIN_X = (0.01995333, 0.020758368)       # four channel pitches, on a measured wall
WIN_Z = (0.040400, 0.041205038)
FINE_X = 7.7408e-6                      # 13.00 across a 100.63 um channel
Z_CELL = 100.63e-6
BAND_NY = 14
CHIP_CELLS = 4                          # cells below the interface, in this window


def head(cls, loc, obj):
    return (f"FoamFile\n{{\n    version 2.0; format ascii; class {cls};\n"
            f"    location \"{loc}\"; object {obj};\n}}\n")


def main(argv):
    case = Path(argv[1] if len(argv) > 1 else "/home/rehaan/af/tri3")
    x0, x1 = WIN_X
    z0, z1 = WIN_Z

    # The y cell comes FROM the planes. 28 cells from the interface to the coolant ceiling puts the
    # coolant floor exactly 14 up, because the two measured gaps are 1.499999 and 1.499822 mm.
    ycell = (BAND_HI - IFACE_Y) / (2 * BAND_NY)
    y0 = IFACE_Y - CHIP_CELLS * ycell
    y1 = BAND_HI
    ny = CHIP_CELLS + 2 * BAND_NY
    nx = max(1, round((x1 - x0) / FINE_X))
    nz = max(1, round((z1 - z0) / Z_CELL))

    print(f"window   x {x0 * 1e3:.4f}..{x1 * 1e3:.4f}  y {y0 * 1e3:.6f}..{y1 * 1e3:.6f}  "
          f"z {z0 * 1e3:.4f}..{z1 * 1e3:.4f} mm")
    print(f"y cell   {ycell * 1e6:.4f} um, derived from (ceiling - interface) / {2 * BAND_NY}")
    print(f"cells    {nx} x {ny} x {nz} = {nx * ny * nz:,}")
    edges = y0 + ycell * np.arange(ny + 1)
    for name, plane in (("chip/metal", IFACE_Y), ("metal/coolant", BAND_LO),
                        ("chip top (20 um over)", CHIP_TOP)):
        off = float(np.min(np.abs(edges - plane)))
        print(f"         {name:<24} {off * 1e9:9.3f} nm from the nearest cell face")

    if case.exists():
        shutil.rmtree(case)
    (case / "constant" / "triSurface").mkdir(parents=True)
    (case / "system").mkdir(exist_ok=True)
    # WHOLE surfaces, not clipped. See the docstring.
    shutil.copy(FLUID, case / "constant" / "triSurface" / "coolant.stl")
    shutil.copy(CHIP, case / "constant" / "triSurface" / "chip.stl")

    from meshpipeline.engines.bodyfit import dicts as D
    for name, text in D.case_skeleton().items():
        (case / "system" / name).write_text(text)

    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    verts = "\n".join("    ({:.12g} {:.12g} {:.12g})".format(*p) for p in v)
    faces = ("(0 3 2 1)", "(4 5 6 7)", "(0 4 7 3)", "(1 2 6 5)", "(0 1 5 4)", "(3 7 6 2)")
    (case / "system" / "blockMeshDict").write_text(
        head("dictionary", "system", "blockMeshDict") + "scale 1;\n"
        "vertices\n(\n" + verts + "\n);\n"
        f"blocks\n(\n    hex (0 1 2 3 4 5 6 7) ({nx} {ny} {nz}) simpleGrading (1 1 1)\n);\n"
        "edges ();\n"
        "boundary\n(\n    window { type patch; faces ( " + " ".join(faces) + " ); }\n);\n"
        "mergePatchPairs ();\n")

    (case / "system" / "surfaceFeatureExtractDict").write_text(
        head("dictionary", "system", "surfaceFeatureExtractDict")
        + "".join(f"{s}\n{{\n    extractionMethod extractFromSurface;\n"
                  "    includedAngle 150;\n"
                  "    subsetFeatures { nonManifoldEdges no; openEdges yes; }\n"
                  "    writeObj no;\n}\n" for s in ("coolant.stl", "chip.stl")))

    # A point in the METAL: between the chip top and the coolant floor, where neither surface is.
    inside = ((x0 + x1) / 2, 0.5 * (CHIP_TOP + BAND_LO), (z0 + z1) / 2)
    min_vol = max(1e-30, min(FINE_X, ycell, Z_CELL) ** 3 * 1e-4)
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

    from meshpipeline.engines.bodyfit import native as N
    log = case / "log.snappyHexMesh"
    if log.exists():
        t = log.read_text(errors="replace")
        v = N.snappy_verdict(t)
        print(f"snap     finished={v['finished']} illegal={v['illegal']} "
              f"cells={v['snapped_cells']} {v['why']}")
        n_flood = t.count("already marked as being in zone")
        print(f"         the nested-surface flood line appears {n_flood} times"
              + ("  <-- the two zoned surfaces are NOT disjoint after all" if n_flood else
                 "  <-- two disjoint zoned surfaces are fine"))
        for key in ("out of 1 regions", "Selected for keeping"):
            for line in t.splitlines():
                if key in line:
                    print("         " + line.strip()[:130])
                    break
    zf = case / "constant" / "polyMesh" / "cellZones"
    if zf.exists():
        z = N.cell_zones(zf.read_text(errors="replace"))
        print("zones    " + ", ".join(f"{k} {n:,}" for k, n in z.items())
              + f"   (sum {sum(z.values()):,})")
    sl = case / "log.split"
    if sl.exists():
        print(f"split    {N.split_verdict(sl.read_text(errors='replace'))}")
        txt = sl.read_text(errors="replace")
        if "Sizes of interfaces" in txt:
            tail = txt.split("Sizes of interfaces", 1)[1].splitlines()[:8]
            for line in tail:
                if line.strip():
                    print("         " + line.strip())
    regions = sorted(p.name for p in (case / "constant").iterdir()
                     if p.is_dir() and p.name not in ("triSurface", "polyMesh",
                                                      "extendedFeatureEdgeMesh"))
    print(f"regions  {len(regions)}: " + ", ".join(regions))
    cm = case / "log.checkMesh"
    if cm.exists():
        for line in cm.read_text(errors="replace").splitlines():
            if any(w in line for w in ("cells:", "hexahedra", "polyhedra:", "Max aspect",
                                       "non-orthogonality", "Max skewness", "Mesh OK", "Failed")):
                print("check    " + line.strip())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
