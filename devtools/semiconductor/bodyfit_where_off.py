#!/usr/bin/env python3
"""Which faces carry the position error, and does 88.5 nm of plane misalignment explain 3 um of it?

eng2 and tri3 mesh the same window at the same across-channel cell. eng2's y block runs exactly from
the coolant floor to its ceiling, so both planes land on cell faces. tri3's y block reaches down
through the chip interface, which lands exactly, leaving the coolant floor 88.5 nm off.

eng2 reports an area-weighted wall error of 0.0004 um and a p99 of 0.0235. tri3 reports 0.1275 and
3.0939. If the misalignment is the cause, the error should sit on the FLOOR and CEILING faces - the
ones normal to the coarse axis - and not on the sidewalls.
"""
import sys

import numpy as np

sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")
from pathlib import Path  # noqa: E402

from meshpipeline.engines.bodyfit import measure as M  # noqa: E402

BAND = (0.021610178, 0.023110000)
FLUID = "/home/rehaan/corintis_fitted/fluid.stl"


def nbr(tri, c, pad=3.0e-3):
    tlo, thi = tri.min(axis=1), tri.max(axis=1)
    keep = np.ones(len(tri), dtype=bool)
    for i in range(3):
        keep &= (thi[:, i] >= c[:, i].min() - pad) & (tlo[:, i] <= c[:, i].max() + pad)
    return tri[keep]


# `measure` DOES HAVE AN STL READER, so this is not here because none exists.
# `measure._stl_triangles` handles both ASCII and binary, and on this devtool's own `fluid.stl` it
# returns exactly what the read below returns: both are (52334, 3, 3) float64 and `np.array_equal`
# is True, max absolute difference 0.0. The inline copy is kept only because a devtool should not
# reach for a private name. What WAS dead is the probe this read used to sit under,
# `tri = M._read_stl(FLUID) if hasattr(M, "_read_stl") else None`: `_read_stl` exists nowhere in
# the tree, so that branch could not be taken. The same dead probe was deleted from
# `devtools/semiconductor/bodyfit_engine_three.py`; this was the copy that was missed. 80-byte header, uint32 triangle count, then 50 bytes per triangle: a 12-byte normal,
# three 12-byte vertices, a 2-byte attribute word. The stored normal is dropped, because every
# consumer here recomputes it off the vertices.
with open(FLUID, "rb") as f:
    f.read(80)
    n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
    raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
tri = raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)

for case in ("/home/rehaan/bf/eng2", "/home/rehaan/af/tri3"):
    p = M.patch_geometry(Path(case) / "constant" / "fluid" / "polyMesh", "fluid_to_solid")
    m = (p.centre[:, 1] >= BAND[0]) & (p.centre[:, 1] <= BAND[1])
    c, u, a = p.centre[m], p.normal[m], p.area[m]
    d = M.distance_to_surface(c, nbr(tri, c), chunk=200) * 1e6

    ynorm = np.abs(u[:, 1]) > 0.9           # floor and ceiling: normal to the COARSE axis
    xnorm = np.abs(u[:, 0]) > 0.9           # sidewalls: normal to the FINE axis
    other = ~(ynorm | xnorm)

    print(f"\n{case}")
    print(f"  faces in band {len(d)}   area-weighted {float((d * (a / a.sum())).sum()):.4f} um   "
          f"p99 {np.percentile(d, 99):.4f}   max {d.max():.4f}")
    for name, sel in (("y-normal (floor/ceiling, COARSE axis)", ynorm),
                      ("x-normal (sidewalls, FINE axis)", xnorm),
                      ("other", other)):
        if not sel.sum():
            print(f"  {name:<38} none")
            continue
        print(f"  {name:<38} {int(sel.sum()):5d} faces  "
              f"mean {d[sel].mean():8.4f}  p99 {np.percentile(d[sel], 99):8.4f}  "
              f"max {d[sel].max():8.4f} um  "
              f"{100 * a[sel].sum() / a.sum():5.1f}% of area")
    # where do the worst faces sit in y, relative to the band?
    worst = np.argsort(-d)[:6]
    print("  worst faces:")
    for i in worst:
        print(f"     {d[i]:8.4f} um at y {c[i, 1] * 1e3:.6f} mm  "
              f"normal ({u[i, 0]:6.3f} {u[i, 1]:6.3f} {u[i, 2]:6.3f})")
