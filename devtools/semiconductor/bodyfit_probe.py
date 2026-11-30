#!/usr/bin/env python3
"""Run one snappyHexMesh window on the real Corintis coolant surface and measure the wall it made.

WHY A WINDOW. The whole fin band at 12-15 cells across is 50M to 10,000M cells depending on the
background, and this laptop has 13 GB. A window of four channel pitches is 11,648 cells on the
anisotropic background and 2.25M on the isotropic one, so a configuration can be judged in seconds
instead of hours. The surface is the REAL one: never a synthesised channel.

WHAT IT ANSWERS. Three separate questions, and they are not the same question.

  1. POSITION. Where did the snap put each channel wall, against where the CAD says it is. This is
     the body-fitted test, and it is the only one that matters first. A Cartesian cut-cell mesh
     quantises the wall to the lattice: the delivered cfMesh plate turned one 100.6 um channel
     population into three, 88 / 110 / 132 um. The bar is every wall cluster within 1.0 um of the
     CAD, and 0.25 um has already been measured.

  2. COUNT. How many cells span the channel, measured by chord scan and never by an edge-length
     average. The product's own passage reader divides the width by the MEAN WALL EDGE LENGTH,
     which on an anisotropic wall is the tangential and depth edges: a mesh with a true 13 across
     can be reported at under 1 across. That mis-measurement is how a customer came to be quoted
     four.

  3. QUALITY. checkMesh, and specifically the FINAL "Finished meshing ..." line. Nothing else in
     the log is a verdict. "Detected 0 illegal faces" appears inside runs that end with 25 illegal
     faces, and the exit code was 0 on every failure measured so far.

THE CONFIGURATIONS, and why there are only two that matter.

  isotropic   A cubic background at the target cell. Body-fitted and beautifully orthogonal
              (average non-orthogonality 0.66 measured) and it costs 10.0e9 cells for the fin
              band, because it resolves the channel depth and length at the width scale for
              nothing.

  anisotropic A background that is fine only ACROSS the channel: 7.74 x 115 x 100.63 um. Same
              12.95 across, same walls, 193x fewer cells. It pays with average non-orthogonality
              19.67. This is the only snappy configuration that is arithmetically shippable.

  The anisotropic one is AXIS-LOCKED, and that is what this script exists to test. 9.83% of the
  fin band wall area sits at 22 to 26 degrees off the axes. At 100.63 um along the coarse axis a
  23 degree wall is sampled every 39.2 um of true wall travel, which is 1.6x the cfMesh cell the
  whole route change exists to replace. Measure that, do not argue it.

  usage: bodyfit_probe.py <case dir> [--config=isotropic|anisotropic] [--level=N]
                          [--window=x0,x1,z0,z1]  [--cell=UM] [--zcell=UM] [--yfit] [--ny=N]
                          [--zones] [--no-run]

    --zcell   the cell ALONG the channel, in um. Default is the channel width, 100.63 um, which is
              an aspect of 13 against the 7.74 um across-channel cell. Aspect is what the angled
              segments cost: measured 317 highly skew faces of 3,665 at aspect 48.6, 324 at 98.7,
              and ZERO at 4.1. This is the dial for finding what intermediate aspect is both clean
              and affordable.

    --yfit    put the block y faces EXACTLY on the measured band, 21.610162 and 23.110000 mm, so
              the channel floor and ceiling land on cell faces and need no snap at all. Without
              it the block overhangs the band and the floor is left wherever the castellation put
              it: measured 50 um off the CAD, against 0.13 um on the sidewalls.

  e.g.  bodyfit_probe.py /tmp/ref   --config=anisotropic
        bodyfit_probe.py /tmp/ang   --config=anisotropic --window=36.0975,36.9025,52.0975,52.9025

All lengths on the command line are MILLIMETRES. Everything written into the case is metres.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

IMAGE = "us-central1-docker.pkg.dev/hexera-dev/mesh/mesh:semi-60c50209-20261125-0054"
BASHRC = "/usr/lib/openfoam/openfoam2412/etc/bashrc"
COOLANT_STL = "/home/rehaan/corintis_fitted/fluid.stl"

# The fin band, from the STEP sections (devtools/semiconductor/prismatic_check.py --bands).
BAND_LO_M = 0.0216102
BAND_HI_M = 0.0231100

# The reference window: four channel pitches in x, starting on a measured channel wall. Keep this
# fixed so every configuration is comparable to every other one.
REF_WINDOW_MM = (19.95333, 20.758368, 40.400, 41.205038)
# y is padded a little past the band so the channel floor and ceiling are inside the domain.
WINDOW_Y_M = (0.021550, 0.023160080)

PITCH_UM = 201.26          # measured channel pitch
CHANNEL_UM = 100.63        # measured channel width


def sh(cmd: str, cwd: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    print(f"+ {cmd}")
    return subprocess.run(cmd, shell=True, cwd=cwd, check=check,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def write_skeleton(case: Path) -> None:
    """controlDict / fvSchemes / fvSolution, verbatim from the repo scaffold.

    writeFormat ascii is load-bearing: a binary polyMesh is unreadable to the boundary index and
    to the viewer, and the solvability gate silently falls back to checkMesh-only on one.

    writePrecision 12 is load-bearing for the SAME reason and the repo scaffold does not set it.
    OpenFOAM defaults to 6 significant digits, and snappyHexMesh refuses to start when the merge
    distance it derives from the bounding box falls below what ASCII at that precision can write.
    This part sits at x ~= 20 mm with a 7.74 um cell, so the matching distance is 1.97e-11 m and
    6 digits cannot express it: "Change to binary writeFormat, or increase the writePrecision".
    Taking the first suggestion would break the viewer, so take the second.
    """
    sysd = case / "system"
    sysd.mkdir(parents=True, exist_ok=True)
    (sysd / "controlDict").write_text(
        "FoamFile\n{\n    version 2.0; format ascii; class dictionary;\n"
        "    location system; object controlDict;\n}\n"
        "application simpleFoam;\n"
        "startFrom startTime; startTime 0; stopAt endTime; endTime 1;\n"
        "deltaT 1; writeControl timeStep; writeInterval 1;\n"
        "writeFormat ascii; writeCompression off; writePrecision 12;\n")
    (sysd / "fvSchemes").write_text(
        "FoamFile\n{\n    version 2.0; format ascii; class dictionary;\n"
        "    location system; object fvSchemes;\n}\n"
        "ddtSchemes { default steadyState; }\n"
        "gradSchemes { default Gauss linear; }\n"
        "divSchemes { default none; }\n"
        "laplacianSchemes { default Gauss linear limited corrected 0.333; }\n"
        "interpolationSchemes { default linear; }\n"
        "snGradSchemes { default limited corrected 0.333; }\n")
    (sysd / "fvSolution").write_text(
        "FoamFile\n{\n    version 2.0; format ascii; class dictionary;\n"
        "    location system; object fvSolution;\n}\n"
        "solvers {}\n"
        "SIMPLE { nNonOrthogonalCorrectors 0; }\n")


def write_block_mesh(case: Path, box, div) -> None:
    """One hex block with explicit vertices, in the canonical OpenFOAM order.

    The order is load-bearing and silent when wrong. Going 0 -> 1 -> 2 -> 3 the right-hand normal
    must point from face 0123 toward face 4567, or blockMesh refuses the block as "inside-out"
    after printing six negative-pyramid-volume warnings that read like a geometry problem and are
    not. Here the first four vertices are the z-min face walked x then y, so the normal is +z and
    the block extrudes toward 4567.
    """
    (x0, x1, y0, y1, z0, z1) = box
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    verts = "\n".join("    ({:.12g} {:.12g} {:.12g})".format(*p) for p in v)
    faces = ("(0 3 2 1)", "(4 5 6 7)", "(0 4 7 3)", "(1 2 6 5)", "(0 1 5 4)", "(3 7 6 2)")
    (case / "system" / "blockMeshDict").write_text(
        "FoamFile\n{\n    version 2.0; format ascii; class dictionary;\n"
        "    location system; object blockMeshDict;\n}\n"
        "scale 1;\n"
        "vertices\n(\n" + verts + "\n);\n"
        "blocks\n(\n    hex (0 1 2 3 4 5 6 7) (%d %d %d) simpleGrading (1 1 1)\n);\n" % div +
        "edges ();\n"
        "boundary\n(\n    window { type patch; faces ( " + " ".join(faces) + " ); }\n);\n"
        "mergePatchPairs ();\n")


def write_feature_dict(case: Path) -> None:
    # includedAngle 150 is the value the shipped multiregion runner already uses. The channel
    # corners are the features that decide the width, so they must be snapped explicitly.
    (case / "system" / "surfaceFeatureExtractDict").write_text(
        "FoamFile\n{\n    version 2.0; format ascii; class dictionary;\n"
        "    location system; object surfaceFeatureExtractDict;\n}\n"
        "coolant.stl\n{\n"
        "    extractionMethod extractFromSurface;\n"
        "    includedAngle 150;\n"
        "    subsetFeatures { nonManifoldEdges no; openEdges yes; }\n"
        "    writeObj no;\n"
        "}\n")


def write_snappy_dict(case: Path, level: int, inside_pt, min_vol: float,
                      zones: bool = False) -> None:
    """The snap dict, with every number that is not a tutorial default justified in place.

    zones=True asks for the TWO-REGION form the repo already ships
    (multiregion_runner.render_refinement_surfaces): `cellZone` + `faceZone` + `cellZoneInside
    inside`, which marks every cell inside the closed coolant surface as a zone instead of
    deleting the outside. It needs a CLOSED surface, which /home/rehaan/corintis_fitted/fluid.stl
    is (edges_once 0, edges_twice 78,501), and a locationInMesh in the METAL so nothing is
    removed.

    What it must NOT do is put both materials' surfaces in the dict with cellZoneInside on each.
    clean_block.stl contains the coolant volume, so a coolant cell is inside both surfaces, the
    later entry wins, and OpenFOAM floods `findCellZoneInsideWalk ... but already marked as being
    in zone coolant` once per cell. The metal zone is the COMPLEMENT, and topoSet makes it after
    meshing, which is what native.NATIVE_STAGES already does.
    """
    surf = ("    refinementSurfaces\n    {\n        coolant\n        {\n"
            "            level (%d %d);\n"
            "            cellZone coolant;\n"
            "            faceZone coolant;\n"
            "            cellZoneInside inside;\n"
            "        }\n    }\n" % (level, level)) if zones else (
            "    refinementSurfaces { coolant { level (%d %d); patchInfo { type wall; } } }\n"
            % (level, level))
    (case / "system" / "snappyHexMeshDict").write_text(
        "FoamFile\n{\n    version 2.0; format ascii; class dictionary;\n"
        "    location system; object snappyHexMeshDict;\n}\n"
        "castellatedMesh true;\n"
        "snap            true;\n"
        "addLayers       false;\n"
        "geometry { coolant.stl { type triSurfaceMesh; name coolant; } }\n"
        "castellatedMeshControls\n{\n"
        "    maxLocalCells 100000000;\n"
        "    maxGlobalCells 200000000;\n"
        "    minRefinementCells 0;\n"
        "    maxLoadUnbalance 0.10;\n"
        "    nCellsBetweenLevels 3;\n"
        '    features ( { file "coolant.eMesh"; level %d; } );\n' % level +
        surf +
        "    resolveFeatureAngle 30;\n"
        "    refinementRegions {{}}\n"
        "    locationInMesh ({:.12g} {:.12g} {:.12g});\n".format(*tuple(inside_pt)) +
        "    allowFreeStandingZoneFaces true;\n"
        "}\n"
        "snapControls\n{\n"
        # nSolveIter 100 not the tutorials' 30, and nRelaxIter 8 not 5: the snap has to move
        # points up to half a cell inside a 13-cell gap, and 100/8 is where it was measured
        # converging to 0.24 um of the CAD.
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
        "    layers {}\n"
        "    expansionRatio 1.5;\n"
        "    finalLayerThickness 0.5;\n"
        "    minThickness 0.1;\n"
        "    nGrow 0;\n"
        "    featureAngle 120;\n"
        "    nSmoothSurfaceNormals 5;\n"
        "    maxThicknessToMedialRatio 0.6;\n"
        "    nLayerIter 10;\n"
        "    nRelaxedIter 3;\n"
        "}\n"
        "meshQualityControls\n{\n"
        "    maxNonOrtho 75;\n"
        "    maxBoundarySkewness 20;\n"
        "    maxInternalSkewness 4;\n"
        "    maxConcave 80;\n"
        # THE TRAP. The shipped meshQualityDict carries minVol 1e-13. It is an ABSOLUTE
        # face-pyramid volume and a 7.74 um cube's pyramids are 7.7e-17 m3, 1300x below it, so
        # every face of a perfect mesh reads illegal and layers go to 0% at exit code 0.
        f"    minVol {min_vol:.3g};\n" +
        # minTetQuality is volume over length cubed: dimensionless and scale-invariant, so it was
        # never the blocker. Clearing it would only disable inverted-cell detection.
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


def write_toposet(case: Path) -> None:
    """Make the metal zone as the COMPLEMENT of the coolant zone.

    snappy marks only what is inside the closed surface, so after meshing exactly one zone exists.
    The other material is everything else, and that is a set operation, not a second surface: two
    `cellZoneInside inside` entries on nested surfaces make every coolant cell a member of both and
    OpenFOAM floods `already marked as being in zone coolant` once per cell.

    It has to be `zoneToCell`, not `cellToCell`. snappy wrote a cell ZONE; `cellToCell` looks for
    a cell SET of that name and dies with `cannot find file ".../polyMesh/sets/coolant"`. And the
    `metal` zone is not optional: `splitMeshRegions -cellZonesOnly` refuses a mesh with any
    unzoned cell, naming the first one it finds.
    """
    (case / "system" / "topoSetDict.zoned").write_text(
        "FoamFile\n{\n    version 2.0; format ascii; class dictionary;\n"
        "    location system; object topoSetDict;\n}\n"
        "actions\n(\n"
        "    { name metalCells; type cellSet; action new; source zoneToCell;"
        " zones (coolant); }\n"
        "    { name metalCells; type cellSet; action invert; }\n"
        "    { name metal; type cellZoneSet; action new; source setToCellZone;"
        " set metalCells; }\n"
        ");\n")


def read_cell_zones(case: Path) -> list[tuple[str, int]]:
    """Per-zone cell counts out of constant/polyMesh/cellZones.

    Read the `cellLabels List<label> N` counts, NEVER the `names 2 ( coolant metal )` header: the
    header is present and correct even when both zones are empty, and that trap cost one wrong
    read during planning.
    """
    f = case / "constant" / "polyMesh" / "cellZones"
    if not f.exists():
        return []
    t = f.read_text(errors="replace")
    out = []
    for m in re.finditer(r"([A-Za-z_][\w]*)\s*\{[^}]*?cellLabels\s+List<label>\s*(\d+)",
                         t, re.S):
        out.append((m.group(1), int(m.group(2))))
    return out


def _read_stl(path: str):
    import numpy as np
    with open(path, "rb") as f:
        f.read(80)
        n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
        raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
    return raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)


def find_inside_point(stl: str, window_mm, y_m, metal: bool = False):
    """A point inside the coolant, found by chord-scanning the real surface.

    snappy keeps the side of the surface that locationInMesh falls on, so this decides whether the
    window becomes coolant or metal. Guessing it is how a run silently meshes the wrong material.
    """
    import numpy as np
    tri = _read_stl(stl)
    x0, x1, z0, z1 = [v * 1e-3 for v in window_mm]
    yc = 0.5 * (max(y_m[0], BAND_LO_M) + min(y_m[1], BAND_HI_M))
    zc = 0.5 * (z0 + z1)
    A, B, C = tri[:, 0], tri[:, 1], tri[:, 2]
    py, pz = yc, zc

    d = ((B[:, 1] - A[:, 1]) * (C[:, 2] - A[:, 2]) - (C[:, 1] - A[:, 1]) * (B[:, 2] - A[:, 2]))
    ok = np.abs(d) > 1e-20
    w1 = np.zeros(len(A))
    w2 = np.zeros(len(A))
    w1[ok] = (((py - A[ok, 1]) * (C[ok, 2] - A[ok, 2])
               - (C[ok, 1] - A[ok, 1]) * (pz - A[ok, 2])) / d[ok])
    w2[ok] = (((B[ok, 1] - A[ok, 1]) * (pz - A[ok, 2])
               - (py - A[ok, 1]) * (B[ok, 2] - A[ok, 2])) / d[ok])
    hit = ok & (w1 >= 0) & (w2 >= 0) & (w1 + w2 <= 1)
    xs = A[:, 0] + w1 * (B[:, 0] - A[:, 0]) + w2 * (C[:, 0] - A[:, 0])
    xs = np.sort(xs[hit])
    if len(xs) < 2:
        raise SystemExit(f"no coolant crossings at y={yc:.6f} z={zc:.6f}; pick another window")
    # Crossings alternate outside/inside along the ray for a closed surface.
    segs = [(xs[i], xs[i + 1]) for i in range(0, len(xs) - 1, 2)]
    inwin = [(a, b) for a, b in segs if b > x0 and a < x1]
    if not inwin:
        raise SystemExit(f"coolant crossings exist but none inside the window x {x0 * 1e3:.4f}..{x1 * 1e3:.4f} mm")
    if metal:
        # The gaps BETWEEN coolant segments are metal. Take the middle of the widest one that
        # falls inside the window, so the castellation keeps the whole window instead of deleting
        # the metal and leaving nothing for the second zone to be made out of.
        gaps = [(segs[i][1], segs[i + 1][0]) for i in range(len(segs) - 1)]
        gw = [(g0, g1) for g0, g1 in gaps if g1 > x0 and g0 < x1]
        if not gw:
            raise SystemExit("no metal gap inside the window; pick another window")
        a, b = max(gw, key=lambda s: min(s[1], x1) - max(s[0], x0))
    else:
        a, b = max(inwin, key=lambda s: min(s[1], x1) - max(s[0], x0))
    xm = 0.5 * (max(a, x0) + min(b, x1))
    print("ray at y=%.6f z=%.6f: %d crossings, %d coolant segments, %d in window"
          % (yc, zc, len(xs), len(segs), len(inwin)))
    print(f"  chosen segment {a * 1e3:.4f} .. {b * 1e3:.4f} mm, midpoint {xm * 1e3:.6f} mm")
    return (xm, yc, zc)


def report(case: Path) -> None:
    """Print only the lines that are verdicts, and say when one is missing."""
    for name, pats in (("log.blockMesh", ("FATAL", "inside-out", "End")),
                       ("log.snappyHexMesh", ("Snapped mesh :", "Layer mesh :",
                                              "Finished meshing", "illegal faces", "FATAL")),
                       ("log.checkMesh", ("cells:", "hexahedra", "polyhedra",
                                          "Max aspect ratio", "non-orthogonality",
                                          "skewness", "Mesh OK", "Failed", "FATAL"))):
        f = case / name
        print(f"--- {name} ---")
        if not f.exists():
            print("   MISSING")
            continue
        shown = 0
        for line in f.read_text(errors="replace").splitlines():
            if any(p in line for p in pats):
                print("   " + line.strip())
                shown += 1
        if not shown:
            print("   (no verdict line; tail follows)")
            for x in f.read_text(errors="replace").splitlines()[-8:]:
                print("   " + x)


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags = {a.split("=", 1)[0]: (a.split("=", 1)[1] if "=" in a else "")
             for a in argv[1:] if a.startswith("--")}
    if not args:
        print(__doc__)
        return 2
    case = Path(args[0])
    config = flags.get("--config", "anisotropic")
    level = int(flags.get("--level", "0") or 0)
    cell_um = float(flags.get("--cell", "7.7408"))
    win = REF_WINDOW_MM
    if flags.get("--window"):
        win = tuple(float(v) for v in flags["--window"].split(","))
        if len(win) != 4:
            print("--window takes x0,x1,z0,z1 in mm")
            return 2

    x0, x1, z0, z1 = [v * 1e-3 for v in win]
    # The band is prismatic and its extent is measured exactly, so a background commensurate with
    # it costs nothing and removes the floor and ceiling from the snap entirely.
    y0, y1 = (BAND_LO_M, BAND_HI_M) if "--yfit" in flags else WINDOW_Y_M
    box = (x0, x1, y0, y1, z0, z1)
    sx, sy, sz = x1 - x0, y1 - y0, z1 - z0

    base = cell_um * 1e-6 * (2 ** level)      # the BACKGROUND cell; each level halves it
    if config == "isotropic":
        div = (max(1, round(sx / base)), max(1, round(sy / base)), max(1, round(sz / base)))
    elif config == "anisotropic":
        # Fine only across the channel (x). Coarse along it (z, one cell per channel width) and
        # through its depth (y, 14 cells over the 1.51 mm band).
        ny = int(flags.get("--ny", "14") or 14)
        zc = float(flags.get("--zcell") or CHANNEL_UM) * 1e-6 * (2 ** level)
        div = (max(1, round(sx / base)), ny, max(1, round(sz / zc)))
    else:
        print("--config must be isotropic or anisotropic")
        return 2

    cells_bg = div[0] * div[1] * div[2]
    cell_x, cell_y, cell_z = sx / div[0], sy / div[1], sz / div[2]
    # The absolute face-pyramid floor, set from the geometry. A cell's pyramid volume is about
    # (cell/2)^3 / 3, so 1e-4 of the smallest edge cubed is four orders below any real cell.
    min_vol = max(1e-30, (min(cell_x, cell_y, cell_z) ** 3) * 1e-4)

    print(f"case     {case}")
    print("config   %s, level %d" % (config, level))
    print(f"window   x {x0 * 1e3:.4f}..{x1 * 1e3:.4f} mm   y {y0 * 1e3:.4f}..{y1 * 1e3:.4f} mm   z {z0 * 1e3:.4f}..{z1 * 1e3:.4f} mm")
    print(f"          {sx * 1e3:.3f} x {sy * 1e3:.3f} x {sz * 1e3:.3f} mm, footprint {sx * sz * 1e6:.4f} mm2")
    print("divisions %d x %d x %d = %d background cells" % (div + (cells_bg,)))
    print(f"cell      {cell_x * 1e6:.4f} x {cell_y * 1e6:.4f} x {cell_z * 1e6:.4f} um  (aspect 1 : {cell_y / cell_x:.1f} : {cell_z / cell_x:.1f})")
    print(f"across    {CHANNEL_UM / (cell_x * 1e6 / (2 ** level)):.2f} cells over a {CHANNEL_UM:.2f} um channel at the final cell")
    print(f"minVol    {min_vol:.3g}  (the shipped 1e-13 is {1e-13 / min_vol:.0f}x too large here)")

    zones = "--zones" in flags
    inside = find_inside_point(COOLANT_STL, win, (y0, y1), metal=zones)
    print("inside    ({:.9f} {:.9f} {:.9f})   {}".format(
        *inside, "in the METAL, so nothing is removed" if zones else "in the COOLANT"))

    if case.exists():
        shutil.rmtree(case)
    (case / "constant" / "triSurface").mkdir(parents=True)
    shutil.copy(COOLANT_STL, case / "constant" / "triSurface" / "coolant.stl")
    write_skeleton(case)
    write_block_mesh(case, box, div)
    write_feature_dict(case)
    write_snappy_dict(case, level, inside, min_vol, zones=zones)
    if zones:
        write_toposet(case)
    print("case written")

    if "--no-run" in flags:
        return 0

    uid = os.getuid()
    stages = ("blockMesh > log.blockMesh 2>&1; "
              "surfaceFeatureExtract > log.surfaceFeatureExtract 2>&1; "
              "snappyHexMesh -overwrite > log.snappyHexMesh 2>&1; "
              "checkMesh -constant > log.checkMesh 2>&1; true")
    if zones:
        stages = ("blockMesh > log.blockMesh 2>&1; "
                  "surfaceFeatureExtract > log.surfaceFeatureExtract 2>&1; "
                  "snappyHexMesh -overwrite > log.snappyHexMesh 2>&1; "
                  "topoSet -dict system/topoSetDict.zoned > log.topoSet 2>&1; "
                  "splitMeshRegions -cellZonesOnly -overwrite > log.split 2>&1; "
                  "checkMesh -constant -allRegions > log.checkMesh 2>&1; true")
    # -u is NOT optional: the image runs as uid 1000 and a root-owned case refuses every log write.
    cmd = ("docker run --rm -u %d:%d -v %s:/case -w /case --entrypoint bash %s "
           "-lc 'source %s; %s'" % (uid, uid, case.resolve(), IMAGE, BASHRC, stages))
    sh(cmd, check=False)
    report(case)
    if zones:
        zl = read_cell_zones(case)
        print("--- cellZones ---")
        if not zl:
            print("   none written")
        for n, k in zl:
            print("   %-12s %d cells" % (n, k))
        for log in ("log.topoSet", "log.split"):
            f = case / log
            if not f.exists():
                print(f"   MISSING {log}")
                continue
            for line in f.read_text(errors="replace").splitlines():
                if any(w in line for w in ("Number of regions", "Only one region",
                                           "Sizes of interfaces", "already marked",
                                           "out of 1 regions", "FATAL", "Writing", "Created")):
                    print(f"   {log}: {line.strip()[:140]}")
                    break
            else:
                continue
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
