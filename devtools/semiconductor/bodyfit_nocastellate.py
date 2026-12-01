#!/usr/bin/env python3
"""Can snappy SNAP a refineMesh-transitioned mesh if it is not allowed to REFINE it?

The blocker: snappy aborts in hexRef8 on a mesh refineMesh has left transition cells in -
`cell 355 of level 0 uses more than 8 points of equal or lower level`. The trigger is
`danglingCellRefine`, which selected 24 of 11,616 cells and has NO dict control: there is no
nDangling key anywhere in the shipped dicts or in libsnappyHexMesh.so.

It matters because refineMesh is the only thing that gives LOCAL refinement. The alternatives are
all structured, and a structured multi-block grid has global grid lines per axis, so its cell count
is the TENSOR PRODUCT (sum nx)(sum ny)(sum nz) - about 557M on this plate against the 67.7M the
plan claims.

So: `castellatedMesh false; snap true;` skips the whole refine driver, danglingCellRefine included.
The cellZones then cannot come from castellation, so topoSet makes BOTH of them with surfaceToCell.

If this works the route stands. If it does not, the 67.7M figure does not.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")
from meshpipeline.engines.bodyfit import dicts as D  # noqa: E402
from meshpipeline.engines.bodyfit import native as N
from meshpipeline.engines.bodyfit import plan as P

IMAGE = "us-central1-docker.pkg.dev/hexera-dev/mesh/mesh:semi-60c50209-20261125-0054"
FLUID = "/home/rehaan/corintis_fitted/fluid.stl"
BAND_LO = 0.021610178
BAND_HI = 0.023110000
WIN_X = (0.01995333, 0.020758368)
WIN_Z = (0.040400, 0.041205038)
CHANNEL = 100.63e-6


def head(cls, obj):
    return (f"FoamFile\n{{\n    version 2.0; format ascii; class {cls};\n"
            f"    location \"system\"; object {obj};\n}}\n")


def main(argv) -> int:
    case = Path(argv[1] if len(argv) > 1 else "/home/rehaan/af/nocast")
    x0, x1 = WIN_X
    z0, z1 = WIN_Z
    # A domain TALLER than the band, so the fine box is a strict subset and refineMesh must leave
    # transition cells - which is the whole point of the test.
    band_cell = (BAND_HI - BAND_LO) / P.DEPTH_CELLS
    y0 = BAND_LO - 4 * band_cell
    domain = P.Box("win", (x0, y0, z0), (x1, BAND_HI, z1))
    fine = P.Box("band", (x0, BAND_LO, z0), (x1, BAND_HI, z1))
    plan = P.plan_for_passages(domain, fine, CHANNEL, BAND_HI - BAND_LO, metal_cell_m=CHANNEL,
                               depth_planes=(BAND_LO,))
    print(f"background {plan.background_m[0] * 1e6:.2f} x {plan.background_m[1] * 1e6:.2f} x "
          f"{plan.background_m[2] * 1e6:.2f} um, divisions {plan.divisions()}")
    print(f"halvings   {[a.halvings for a in plan.axes]}, so refineMesh WILL leave transitions")

    if case.exists():
        shutil.rmtree(case)
    (case / "constant" / "triSurface").mkdir(parents=True)
    (case / "system").mkdir(exist_ok=True)
    shutil.copy(FLUID, case / "constant" / "triSurface" / "coolant.stl")
    for name, text in D.case_skeleton().items():
        (case / "system" / name).write_text(text)
    # the planes come from the plan, so the dict and the price are one mesh
    (case / "system" / "blockMeshDict").write_text(D.block_mesh(plan))
    (case / "system" / "topoSetDict.fine").write_text(D.box_to_cell_set(plan.fine, name="fine"))
    (case / "system" / "refineMeshDict.x").write_text(D.refine_one_axis(0, cell_set="fine"))
    (case / "system" / "surfaceFeatureExtractDict").write_text(D.feature_extract("coolant.stl"))

    # castellatedMesh FALSE: no refine driver at all, so no danglingCellRefine.
    snap = D.snappy(plan, surface="coolant.stl", zone="fluid", inside_solid=(0, 0, 0))
    snap = snap.replace("castellatedMesh true;", "castellatedMesh false;")
    (case / "system" / "snappyHexMeshDict").write_text(snap)

    # The zones cannot come from castellation now, so topoSet makes BOTH with surfaceToCell.
    (case / "system" / "topoSetDict.zones").write_text(
        head("dictionary", "topoSetDict")
        + "actions\n(\n"
          "    { name fluidCells; type cellSet; action new; source surfaceToCell;\n"
          "      file \"constant/triSurface/coolant.stl\"; useSurfaceOrientation true;\n"
          "      outsidePoints ((0.0199 0.0217 0.0405)); includeCut false;\n"
          "      includeInside true; includeOutside false; nearDistance -1;\n"
          "      curvature -100; }\n"
          "    { name fluid; type cellZoneSet; action new; source setToCellZone;"
          " set fluidCells; }\n"
          "    { name solidCells; type cellSet; action new; source zoneToCell;"
          " zones (fluid); }\n"
          "    { name solidCells; type cellSet; action invert; }\n"
          "    { name solid; type cellZoneSet; action new; source setToCellZone;"
          " set solidCells; }\n"
          ");\n")

    uid = os.getuid()
    stages = ("blockMesh > log.blockMesh 2>&1; "
              + "".join("topoSet -dict system/topoSetDict.fine > /dev/null 2>&1; "
                        f"refineMesh -dict system/refineMeshDict.x -overwrite > log.rx{i} 2>&1; "
                        for i in range(plan.axes[0].halvings))
              + "checkMesh -constant > log.mid 2>&1; "
                "surfaceFeatureExtract > log.sfe 2>&1; "
                "snappyHexMesh -overwrite > log.snappyHexMesh 2>&1; "
                "topoSet -dict system/topoSetDict.zones > log.zones 2>&1; "
                "splitMeshRegions -cellZonesOnly -overwrite > log.split 2>&1; "
                "checkMesh -constant -allRegions > log.checkMesh 2>&1; true")
    subprocess.run(f"docker run --rm -u {uid}:{uid} -v {case.resolve()}:/case -w /case "
                   f"--entrypoint bash {IMAGE} -lc \"source {N.BASHRC}; {stages}\"",
                   shell=True, check=False)

    mid = case / "log.mid"
    if mid.exists():
        for line in mid.read_text(errors="replace").splitlines():
            if any(w in line for w in ("    cells:", "hexahedra", "polyhedra:")):
                print("after refineMesh " + line.strip())
    log = case / "log.snappyHexMesh"
    if log.exists():
        t = log.read_text(errors="replace")
        v = N.snappy_verdict(t)
        print(f"snap       finished={v['finished']} illegal={v['illegal']} "
              f"cells={v['snapped_cells']}")
        if "FATAL" in t:
            print("           FATAL: " + t.split("FATAL")[1].splitlines()[1].strip()[:110])
        print(f"           dangling pass present: {'Dangling' in t}")
    zl = case / "log.zones"
    if zl.exists() and "FATAL" in zl.read_text(errors="replace"):
        t = zl.read_text(errors="replace")
        print("zones      FATAL: " + t.split("FATAL")[1].splitlines()[1].strip()[:110])
    zf = case / "constant" / "polyMesh" / "cellZones"
    if zf.exists():
        z = N.cell_zones(zf.read_text(errors="replace"))
        print("zones      " + ", ".join(f"{k} {n:,}" for k, n in z.items()))
    sl = case / "log.split"
    if sl.exists():
        print(f"split      {N.split_verdict(sl.read_text(errors='replace'))}")
    cm = case / "log.checkMesh"
    if cm.exists():
        for line in cm.read_text(errors="replace").splitlines():
            if any(w in line for w in ("    cells:", "hexahedra", "polyhedra:", "Mesh OK",
                                       "Failed", "non-orthogonality")):
                print("check      " + line.strip())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
