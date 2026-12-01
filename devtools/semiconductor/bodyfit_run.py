#!/usr/bin/env python3
"""Run the body-fitted chain from the ENGINE's own modules, not from a hand-written case.

This is the check that matters for Phase 2: `engines/bodyfit/plan.py` sizes it,
`engines/bodyfit/dicts.py` writes every dictionary and `engines/bodyfit/native.py` orders the
stages and reads the verdicts. If a dict value drifts from what was measured, this is where it
shows, because the mesh either comes out or it does not.

It runs a WINDOW by default - a few channel pitches - because the full plate is 67.8M cells and
needs 109.2 GB in one process, 136.5 GB at the 1.25x margin, which `plan.refuse_for_memory` will
tell you about in those words.

  usage: bodyfit_run.py <case dir> [--window=x0,x1,z0,z1] [--fine=x0,x1,z0,z1]
                        [--across=N] [--metal=UM] [--no-run]

    --fine    the box that gets the fine cell, as a strict SUBSET of the window. Without it
              the whole window is refined and refineMesh's transition cells at the boundary
              of the refined set are never exercised - which is where this route's
              non-hexahedral cells come from.
    --metal   the cell the surrounding metal needs, in um. It decides how coarse the
              background may be, and rounding it the wrong way is worth a factor of two.

  e.g.  bodyfit_run.py /home/rehaan/bf/eng
        bodyfit_run.py /home/rehaan/bf/eng_ang --window=36.0975,36.9025,52.0975,52.9025

All command-line lengths are MILLIMETRES; everything written into the case is metres.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from meshpipeline.engines.bodyfit import native
from meshpipeline.engines.bodyfit import plan as P

IMAGE = "us-central1-docker.pkg.dev/hexera-dev/mesh/mesh:semi-60c50209-20261125-0054"
COOLANT_STL = "/home/rehaan/corintis_fitted/fluid.stl"

#: Measured on the real STEP by devtools/semiconductor/prismatic_check.py --bands --bisect: the
#: fin band is prismatic over this, with the break bisected to a 63 nanometre window.
BAND = (21.610162e-3, 23.110000e-3)
#: Measured by chord scan on the delivered mesh.
CHANNEL_M = 100.63e-6
#: Four channel pitches in x, starting on a measured channel wall.
REF_WINDOW_MM = (19.95333, 20.758368, 40.400, 41.205038)


def find_inside_solid(stl: str, window_mm, y_mid: float):
    """A point in the METAL, by chord-scanning the real coolant surface.

    In the metal, not the coolant: with `locationInMesh` in the coolant the castellation deletes
    the metal and there is nothing left for the complement zone to be made out of. This measured
    2x the cells kept (11,648 against 1,352) and is the difference between a two-region mesh and a
    one-region one.
    """
    import numpy as np
    with open(stl, "rb") as f:
        f.read(80)
        n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
        raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
    tri = raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)
    x0, x1, z0, z1 = [v * 1e-3 for v in window_mm]
    zc = 0.5 * (z0 + z1)
    A, B, C = tri[:, 0], tri[:, 1], tri[:, 2]
    d = ((B[:, 1] - A[:, 1]) * (C[:, 2] - A[:, 2]) - (C[:, 1] - A[:, 1]) * (B[:, 2] - A[:, 2]))
    ok = np.abs(d) > 1e-20
    w1 = np.zeros(len(A))
    w2 = np.zeros(len(A))
    w1[ok] = (((y_mid - A[ok, 1]) * (C[ok, 2] - A[ok, 2])
               - (C[ok, 1] - A[ok, 1]) * (zc - A[ok, 2])) / d[ok])
    w2[ok] = (((B[ok, 1] - A[ok, 1]) * (zc - A[ok, 2])
               - (y_mid - A[ok, 1]) * (B[ok, 2] - A[ok, 2])) / d[ok])
    hit = ok & (w1 >= 0) & (w2 >= 0) & (w1 + w2 <= 1)
    xs = np.sort((A[:, 0] + w1 * (B[:, 0] - A[:, 0]) + w2 * (C[:, 0] - A[:, 0]))[hit])
    if len(xs) < 3:
        raise SystemExit(f"only {len(xs)} crossings at y={y_mid:.6f} z={zc:.6f}")
    segs = [(xs[i], xs[i + 1]) for i in range(0, len(xs) - 1, 2)]
    gaps = [(segs[i][1], segs[i + 1][0]) for i in range(len(segs) - 1)]
    inwin = [(a, b) for a, b in gaps if b > x0 and a < x1]
    if not inwin:
        raise SystemExit("no metal gap inside the window")
    a, b = max(inwin, key=lambda s: min(s[1], x1) - max(s[0], x0))
    return (0.5 * (max(a, x0) + min(b, x1)), y_mid, zc)


def main(argv) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags = {a.split("=", 1)[0]: (a.split("=", 1)[1] if "=" in a else "")
             for a in argv[1:] if a.startswith("--")}
    if not args:
        print(__doc__)
        return 2
    case = Path(args[0])
    win = (tuple(float(v) for v in flags["--window"].split(","))
           if flags.get("--window") else REF_WINDOW_MM)
    across = int(flags.get("--across", str(P.TARGET_CELLS_ACROSS)))

    x0, x1, z0, z1 = [v * 1e-3 for v in win]
    # The window IS the domain and the fine box: there is nothing coarse to pay for here, so every
    # axis needs zero halvings and the background is the target cell.
    box = P.Box("window", (x0, BAND[0], z0), (x1, BAND[1], z1))
    if flags.get("--fine"):
        f = [float(v) * 1e-3 for v in flags["--fine"].split(",")]
        fine = P.Box("fine", (f[0], BAND[0], f[2]), (f[1], BAND[1], f[3]))
    else:
        fine = box
    # The metal cell decides how coarse the background may be. With no fine box there is nothing
    # coarse to pay for, so it collapses to the channel width and every axis needs zero halvings.
    metal = (float(flags["--metal"]) * 1e-6 if flags.get("--metal")
             else (400e-6 if flags.get("--fine") else CHANNEL_M))
    plan = P.plan_for_passages(box, fine, CHANNEL_M, BAND[1] - BAND[0],
                               across_axis=0, depth_axis=1, cells_across=across,
                               metal_cell_m=metal)
    print("\n".join(plan.describe()))
    print()
    why = P.refuse_for_resolution(plan, CHANNEL_M)
    if why:
        print("REFUSED: " + why)
        return 1
    # MemAvailable, NOT `SC_AVPHYS_PAGES`. AVPHYS is the kernel's `free` column, which excludes
    # reclaimable page cache: on this box it read 0.5 GB while `free` reported 11 GB available,
    # and the memory refusal then killed a 317,000-cell probe that fits twenty times over.
    def _available() -> float:
        try:
            for line in open("/proc/meminfo"):
                if line.startswith("MemAvailable:"):
                    return float(line.split()[1]) * 1024.0
        except OSError:
            pass
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")

    free = int(_available())
    why = P.refuse_for_memory(plan, free)
    if why:
        print("REFUSED: " + why)
        return 1
    print(f"memory  {free / 1e9:.1f} GB available, plan needs "
          f"{plan.peak_bytes() * 1.25 / 1e9:.2f} GB")

    inside = find_inside_solid(COOLANT_STL, win, 0.5 * (BAND[0] + BAND[1]))
    print("inside the metal at ({:.9f} {:.9f} {:.9f})".format(*inside))

    st = native.stages(plan, surface="coolant.stl", fluid_zone="fluid", solid_zone="solid",
                       inside_solid=inside)
    print(f"{len(st)} stages: " + " -> ".join(s.name for s in st))

    if case.exists():
        shutil.rmtree(case)
    (case / "constant" / "triSurface").mkdir(parents=True)
    (case / "system").mkdir(exist_ok=True)
    shutil.copy(COOLANT_STL, case / "constant" / "triSurface" / "coolant.stl")
    from meshpipeline.engines.bodyfit import dicts
    for name, text in dicts.case_skeleton().items():
        (case / "system" / name).write_text(text)
    for s in st:
        if s.dict_name:
            out_path = case / "system" / s.dict_name
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(s.dict_text)
    print("case written from the engine's own modules")
    if "--no-run" in flags:
        return 0

    uid = os.getuid()
    script = "; ".join(f"{' '.join(s.argv)} > {s.log_name()} 2>&1" for s in st) + "; true"
    cmd = (f"docker run --rm -u {uid}:{uid} -v {case.resolve()}:/case -w /case "
           f"--entrypoint bash {IMAGE} -lc 'source {native.BASHRC}; {script}'")
    print("+ " + cmd)
    subprocess.run(cmd, shell=True, check=False)

    print()
    snap_log = case / "log.snappyHexMesh"
    if snap_log.exists():
        v = native.snappy_verdict(snap_log.read_text(errors="replace"))
        print("snap      finished={} illegal={} cells={} {}".format(v["finished"], v["illegal"], v["snapped_cells"], v["why"]))
    zf = case / "constant" / "polyMesh" / "cellZones"
    if zf.exists():
        print("zones     " + ", ".join(
            f"{k} {n:,}" for k, n in native.cell_zones(zf.read_text(errors="replace")).items()))
    sl = case / "log.split"
    if sl.exists():
        sv = native.split_verdict(sl.read_text(errors="replace"))
        print("split     regions={} {}".format(sv["regions"], sv["why"]))
    cm = case / "log.checkMesh"
    if cm.exists():
        for line in cm.read_text(errors="replace").splitlines():
            if any(w in line for w in ("cells:", "hexahedra", "polyhedra:", "Max aspect",
                                       "non-orthogonality", "Max skewness", "Mesh OK", "Failed")):
                print("check     " + line.strip())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
