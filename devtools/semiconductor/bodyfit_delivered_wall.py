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

# Per-face area and normal, by Newell, from the packed connectivity.
off = np.zeros(len(sizes) + 1, dtype=np.int64)
np.cumsum(np.asarray(sizes, dtype=np.int64), out=off[1:])
area = np.zeros(len(ix))
nrm = np.zeros((len(ix), 3))
for k, f in enumerate(ix):
    v = np.asarray(pts[np.asarray(conn[off[f]:off[f + 1]], dtype=np.int64)], dtype=float)
    n = np.zeros(3)
    for i in range(len(v)):
        a, b = v[i], v[(i + 1) % len(v)]
        n[0] += (a[1] - b[1]) * (a[2] + b[2])
        n[1] += (a[2] - b[2]) * (a[0] + b[0])
        n[2] += (a[0] - b[0]) * (a[1] + b[1])
    nrm[k] = 0.5 * n
    area[k] = np.linalg.norm(nrm[k])
unit = nrm / np.where(area[:, None] > 0, area[:, None], 1.0)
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
