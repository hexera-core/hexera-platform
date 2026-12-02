#!/usr/bin/env python3
"""Measure the DELIVERED mesh's wall against the CAD with the SAME instrument as the new meshes.

The claim on record is that the new route is about 100x better than the delivered cut-cell mesh.
But the two sides of that comparison were measured differently: the new meshes by exact
point-to-triangle distance, and the delivered one by its channel-WIDTH modes (88.014 / 110.017 /
132.021 um, so 11 to 22 um of quantisation). A ratio between two different measurements is not a
measurement.

So: take the same 4-pitch window out of the delivered mesh's boundary index and run the same
distance. The index carries the real cell faces - 16,622,416 of them on the coolant - so this is
the delivered geometry and not a decimated payload.

Read-only. Nothing is written into the repo or the sidecar.
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")
from meshpipeline.engines.bodyfit import measure as M  # noqa: E402

IDX = Path("/home/rehaan/corintis_view/sidecar/deliver/constant/fluid/polyMesh/boundaryIndex")
FLUID = "/home/rehaan/corintis_fitted/fluid.stl"
BAND = (0.021610178, 0.023110000)
#: The same window every new mesh was measured in.
WIN_X = (0.01995333, 0.020758368)
WIN_Z = (0.040400, 0.041205038)


def window_geometry(ix, pts, sizes, conn, off):
    """Unit normal and area of the indexed faces `ix`, by `measure.face_geometry`.

    THE NEWELL SUM IS NOT WRITTEN HERE. It is `measure.face_geometry`, the same arithmetic
    `patch_geometry` and `internal_faces` read the engine's own meshes with, because a second copy
    of a Newell sum is a thing that drifts, and a drift here is a wrong wall position with nothing
    to compare it against.

    THE GATHER IS WHY THERE IS ANY CODE AT ALL. `face_geometry` takes a CONTIGUOUS face range, and
    a window out of a boundary index is a scattered set, so the selected faces' vertices are packed
    into one array first and the helper is handed that with an identity connectivity. `off[k] + q`
    is exactly the slice `conn[off[k]:off[k + 1]]` the per-face loop here used to read, so no
    arithmetic happens in the gather.

    MEASURED against that loop, 2026-12-02 in WSL on the delivered fluid boundary index,
    16,622,416 faces, over this script's 5,120-face window and the two other scripts' windows: the
    area vector, the unit normal and the area are identical by `np.array_equal` in every case. Two
    runs, because the spread is wide: 94,806 to 109,138 faces/s for the loop against 3.30 M to
    4.10 M here, 30.5x to 43.3x. On this window, 0.0469 to 0.0500 s against 0.0014 s.

    THE SCRIPT DOES NOT GET FASTER, and that is the honest number for it. The window is 5,120
    faces, so the loop was 0.05 s of the 2.52 to 2.84 s the script took, and `distance_to_surface`
    against the CAD is the rest: 2.60 to 2.75 s after, three runs each, back to back on one
    `measure.py`.

    THE ONE PLACE IT IS NOT BIT-IDENTICAL, measured on the same index. `_unit_and_area` takes the
    norm as `np.linalg.norm(nvec, axis=1)`, an `add.reduce(x * x)`, where the loop here took
    `np.linalg.norm(nrm[k])` on a 1-D 3-vector, which numpy sends to a BLAS dot. On a scattered
    1,315-face selection spanning vertex counts 4, 5, 6, 7 and 8 the AREA VECTORS were identical at
    a max difference of 0.0, and 30 of the 1,315 areas differed by exactly 1 ulp. All 30 have all
    THREE normal components nonzero; every face with one or two nonzero components agreed exactly,
    which is why a window of axis-aligned staircase wall agrees exactly. The ulp belongs to the
    reduction and not to this gather, and it is the reduction `patch_geometry` and `internal_faces`
    already measure every other mesh in this chain with.
    """
    ix = np.asarray(ix, dtype=np.int64)
    nv = np.asarray(sizes[ix], dtype=np.int64)
    off2 = np.zeros(len(ix) + 1, dtype=np.int64)
    np.cumsum(nv, out=off2[1:])
    total = int(off2[-1])
    gather = np.repeat(off[ix] - off2[:-1], nv) + np.arange(total, dtype=np.int64)
    P = np.asarray(pts[np.asarray(conn[gather], dtype=np.int64)], dtype=float)
    _, nvec = M.face_geometry(P, np.arange(total, dtype=np.int64), off2, 0, len(ix))
    return M._unit_and_area(nvec)


def read_index(d: Path):
    meta = json.load(open(d / "meta.json"))
    nf = int(meta["n_faces"])
    pts = np.memmap(d / "points.f32", dtype="<f4", mode="r").reshape(-1, 3)
    sizes = np.memmap(d / "sizes.u8", dtype=np.uint8, mode="r")[:nf]
    conn = np.memmap(d / "conn.u32", dtype="<u4", mode="r")
    cent = np.memmap(d / "centroids.f32", dtype="<f4", mode="r").reshape(nf, 3)
    return meta, pts, sizes, conn, cent


meta, pts, sizes, conn, cent = read_index(IDX)
print(f"index    {IDX}")
print(f"         {int(meta['n_faces']):,} faces, {len(pts):,} points")

c = np.asarray(cent, dtype=float)
sel = ((c[:, 0] >= WIN_X[0]) & (c[:, 0] <= WIN_X[1])
       & (c[:, 2] >= WIN_Z[0]) & (c[:, 2] <= WIN_Z[1])
       & (c[:, 1] >= BAND[0]) & (c[:, 1] <= BAND[1]))
ix = np.nonzero(sel)[0]
print(f"window   x {WIN_X[0] * 1e3:.4f}..{WIN_X[1] * 1e3:.4f}  "
      f"z {WIN_Z[0] * 1e3:.4f}..{WIN_Z[1] * 1e3:.4f} mm, band y "
      f"{BAND[0] * 1e3:.4f}..{BAND[1] * 1e3:.4f}")
print(f"         {len(ix):,} delivered faces in it")
if not len(ix):
    print("no faces there; the delivered index may use a different frame")
    sys.exit(1)

# Per-face area and normal, by the engine's own Newell sum, from the packed connectivity.
off = np.zeros(len(sizes) + 1, dtype=np.int64)
np.cumsum(np.asarray(sizes, dtype=np.int64), out=off[1:])
unit, area = window_geometry(ix, pts, sizes, conn, off)
cc = c[ix]

with open(FLUID, "rb") as f:
    f.read(80)
    n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
    raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
tri = raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)
tlo, thi = tri.min(axis=1), tri.max(axis=1)
keep = np.ones(len(tri), dtype=bool)
for i in range(3):
    keep &= (thi[:, i] >= cc[:, i].min() - 3e-3) & (tlo[:, i] <= cc[:, i].max() + 3e-3)
print(f"cad      {int(keep.sum()):,} triangles in the neighbourhood")

d = M.distance_to_surface(cc, tri[keep], chunk=200) * 1e6
w = area / area.sum()
yn = np.abs(unit[:, 1]) > np.cos(np.radians(1.0))
xn = np.abs(unit[:, 0]) > np.cos(np.radians(1.0))

print()
print("THE DELIVERED CUT-CELL WALL, same instrument as the new meshes")
print(f"  faces {len(d):,}   area-weighted {float((d * w).sum()):.4f} um   "
      f"median {np.median(d):.4f}   p95 {np.percentile(d, 95):.4f}   "
      f"p99 {np.percentile(d, 99):.4f}   max {d.max():.4f}")
print(f"  y-normal (floor/ceiling) {int(yn.sum()):>7,} faces, "
      f"{100 * area[yn].sum() / area.sum():5.2f}% of area, "
      f"mean {d[yn].mean() if yn.sum() else float('nan'):.4f} um")
print(f"  x-normal (sidewalls)     {int(xn.sum()):>7,} faces, "
      f"{100 * area[xn].sum() / area.sum():5.2f}% of area, "
      f"mean {d[xn].mean() if xn.sum() else float('nan'):.4f} um")
print()
print("against the new meshes, measured the same way:")
print("  three regions, floor INSIDE the patch   0.1180 um area-weighted, p99 3.1072")
print("  two regions, floor on the boundary      0.0004 um area-weighted, p99 0.0235")
