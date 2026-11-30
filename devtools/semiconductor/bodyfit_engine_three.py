#!/usr/bin/env python3
"""Build the THREE-REGION deliverable shape entirely from the engine's own modules.

Nothing in this file writes a dictionary. `plan.plan_for_passages` sizes it,
`plan.zones_are_separable` checks the zone rule, `native.stages` orders every stage and renders
every dict through `dicts`, and `measure`/`gates` judge the result. If any of that has drifted from
what was measured, the mesh either does not come out or does not pass.

Run: .venv/bin/python3 -I /home/rehaan/af/engine_three.py [case dir]
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")

from meshpipeline.engines.bodyfit import gates as G  # noqa: E402
from meshpipeline.engines.bodyfit import measure as M
from meshpipeline.engines.bodyfit import native as N
from meshpipeline.engines.bodyfit import plan as P

IMAGE = "us-central1-docker.pkg.dev/hexera-dev/mesh/mesh:semi-60c50209-20261125-0054"
FLUID = "/home/rehaan/corintis_fitted/fluid.stl"
CHIP = "/home/rehaan/clean_stl/chip_fit.stl"

#: Measured planes - see docs/semiconductor/CHIP_INTERFACE.md.
CHIP_TOP = 0.020130178
BAND_LO = 0.021610178
BAND_HI = 0.023110000
WIN_X = (0.01995333, 0.020758368)
WIN_Z = (0.040400, 0.041205038)
#: --wide multiplies the window in x and z, to test whether the 4-pitch result extrapolates.
def _wide(win, k):
    lo, hi = win
    return (lo, lo + (hi - lo) * k)
CHANNEL = 100.63e-6


def main(argv) -> int:
    case = Path(argv[1] if len(argv) > 1 else "/home/rehaan/af/eng3")
    k = next((float(a.split("=")[1]) for a in argv if a.startswith("--wide=")), 1.0)
    x0, x1 = _wide(WIN_X, k)
    z0, z1 = _wide(WIN_Z, k)
    band_cell = (BAND_HI - BAND_LO) / P.DEPTH_CELLS
    y0 = CHIP_TOP - 4 * band_cell

    domain = P.Box("window", (x0, y0, z0), (x1, BAND_HI, z1))
    fine = (domain if "--nofine" in sys.argv
            else P.Box("band", (x0, BAND_LO, z0), (x1, BAND_HI, z1)))
    plan = P.plan_for_passages(domain, fine, CHANNEL, BAND_HI - BAND_LO,
                               across_axis=0, depth_axis=1, metal_cell_m=CHANNEL)
    print("\n".join(plan.describe()))

    # THE ZONE RULE, checked before anything runs.
    boxes = {
        "coolant": P.Box("coolant", (x0, BAND_LO, z0), (x1, BAND_HI, z1)),
        "chip": P.Box("chip", (x0, y0, z0), (x1, CHIP_TOP, z1)),
    }
    why = P.zones_are_separable(boxes)
    print(f"zone rule  {why or 'the two zoned surfaces are separable'}")
    if why:
        return 1
    for name, fn in (("resolution", lambda: P.refuse_for_resolution(plan, CHANNEL)),
                     ("memory", lambda: P.refuse_for_memory(
                         plan, os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")))):
        w = fn()
        print(f"{name:<10} {w or 'fits'}"[:150])
        if w:
            return 1

    inside = ((x0 + x1) / 2, 0.5 * (CHIP_TOP + BAND_LO), (z0 + z1) / 2)
    st = N.stages(plan, zoned=(("coolant.stl", "fluid"), ("chip.stl", "chip")),
                  solid_zone="solid", inside_solid=inside,
                  castellate="--castellate" in sys.argv,
                  depth_planes=() if "--oneblock" in sys.argv else (CHIP_TOP, BAND_LO))
    print(f"stages     {len(st)}: " + " -> ".join(s.name for s in st))

    if case.exists():
        shutil.rmtree(case)
    (case / "constant" / "triSurface").mkdir(parents=True)
    (case / "system").mkdir(exist_ok=True)
    shutil.copy(FLUID, case / "constant" / "triSurface" / "coolant.stl")
    shutil.copy(CHIP, case / "constant" / "triSurface" / "chip.stl")
    from meshpipeline.engines.bodyfit import dicts
    for name, text in dicts.case_skeleton().items():
        (case / "system" / name).write_text(text)
    for s in st:
        if s.dict_name:
            (case / "system" / s.dict_name).write_text(s.dict_text)
    print("case written from the engine's own modules, no hand-written dicts")

    uid = os.getuid()
    script = "; ".join(f"{' '.join(s.argv)} > {s.log_name()} 2>&1" for s in st) + "; true"
    subprocess.run(f"docker run --rm -u {uid}:{uid} -v {case.resolve()}:/case -w /case "
                   f"--entrypoint bash {IMAGE} -lc \"source {N.BASHRC}; {script}\"",
                   shell=True, check=False)

    bm = (case / "log.blockMesh")
    if bm.exists():
        t = bm.read_text(errors="replace")
        print("blockMesh  " + ("FATAL: " + t.split("FATAL")[1].splitlines()[1].strip()
                               if "FATAL" in t else "ok"))
    log = case / "log.snappyHexMesh"
    if log.exists():
        t = log.read_text(errors="replace")
        v = N.snappy_verdict(t)
        print(f"snap       finished={v['finished']} illegal={v['illegal']} "
              f"cells={v['snapped_cells']} {v['why']}"[:160])
        print(f"           nested-surface flood line x{t.count('already marked as being in zone')}")
    zf = case / "constant" / "polyMesh" / "cellZones"
    if zf.exists():
        z = N.cell_zones(zf.read_text(errors="replace"))
        print("zones      " + ", ".join(f"{k} {n:,}" for k, n in z.items())
              + f"   (sum {sum(z.values()):,})")
    sl = case / "log.split"
    if sl.exists():
        print(f"split      {N.split_verdict(sl.read_text(errors='replace'))}")
    regions = sorted(p.name for p in (case / "constant").iterdir()
                     if p.is_dir() and p.name not in ("triSurface", "polyMesh",
                                                      "extendedFeatureEdgeMesh"))
    print(f"regions    {len(regions)}: " + ", ".join(regions))
    cm = case / "log.checkMesh"
    if cm.exists():
        for line in cm.read_text(errors="replace").splitlines():
            if any(w in line for w in ("cells:", "hexahedra", "polyhedra:", "Max aspect",
                                       "non-orthogonality", "Max skewness", "Mesh OK", "Failed")):
                print("check      " + line.strip())

    print()
    if (case / "constant" / "fluid" / "polyMesh").exists():
        import numpy as np
        p = M.patch_geometry(case / "constant" / "fluid" / "polyMesh", "fluid_to_solid")
        tri = M._read_stl(FLUID) if hasattr(M, "_read_stl") else None
        if tri is None:
            with open(FLUID, "rb") as f:
                f.read(80)
                n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
                raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
            tri = raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)
        tlo, thi = tri.min(axis=1), tri.max(axis=1)
        keep = np.ones(len(tri), dtype=bool)
        c = p.centre
        for i in range(3):
            keep &= (thi[:, i] >= c[:, i].min() - 3e-3) & (tlo[:, i] <= c[:, i].max() + 3e-3)
        err = M.wall_position_error(p, tri[keep], band=(BAND_LO, BAND_HI))
        across = M.cells_across(p, 0, CHANNEL, band=(BAND_LO, BAND_HI))
        vs = [G.gate_position(err), G.gate_across(across, min(plan.target_m))]
        for a, b in (("fluid", "solid"), ("chip", "solid")):
            if (case / "constant" / a).exists() and (case / "constant" / b).exists():
                vs.append(G.gate_conformal(M.conformality(case, a, b)))
        ok, lines = G.judge(*vs)
        for line in lines:
            print(line[:200])
        print()
        print(f"ROSTER     {'PASS' if ok else 'FAIL'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
