#!/usr/bin/env python3
"""Measure the DELIVERED channel widths with the same chord scan as the new meshes.

Two figures have been compared across instruments, which is not a comparison:

  the delivered mesh    "11 to 22 um of quantisation"   from its channel WIDTH modes
  the new meshes        "0.0002 to 0.118 um"            from point-to-surface DISTANCE

Running the distance on the delivered mesh gives 0.3230 um area-weighted, not 11 to 22. So the
11-22 was never a face position: a cut-cell wall is a staircase whose steps straddle the true
surface, so each FACE is close to it while the channel it bounds comes out the wrong WIDTH.

This measures the widths on both sides with one instrument, so the width claim can be stated
without borrowing a number from somewhere else.
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")
from meshpipeline.engines.bodyfit import measure as M  # noqa: E402

IDX = Path("/home/rehaan/corintis_view/sidecar/deliver/constant/fluid/polyMesh/boundaryIndex")
BAND = (0.021610178, 0.023110000)
CHANNEL = 100.63e-6
#: A wider window than the 4-pitch probe, so there are enough channels for a distribution.
WIN_X = (0.0195, 0.0245)
WIN_Z = (0.0404, 0.0414)


def main():
    meta = json.load(open(IDX / "meta.json"))
    nf = int(meta["n_faces"])
    pts = np.memmap(IDX / "points.f32", dtype="<f4", mode="r").reshape(-1, 3)
    sizes = np.memmap(IDX / "sizes.u8", dtype=np.uint8, mode="r")[:nf]
    conn = np.memmap(IDX / "conn.u32", dtype="<u4", mode="r")
    cent = np.asarray(np.memmap(IDX / "centroids.f32", dtype="<f4",
                                mode="r").reshape(nf, 3), dtype=float)

    sel = ((cent[:, 0] >= WIN_X[0]) & (cent[:, 0] <= WIN_X[1])
           & (cent[:, 2] >= WIN_Z[0]) & (cent[:, 2] <= WIN_Z[1])
           & (cent[:, 1] >= BAND[0]) & (cent[:, 1] <= BAND[1]))
    ix = np.nonzero(sel)[0]
    print(f"delivered: {len(ix):,} faces in x {WIN_X[0] * 1e3:.2f}..{WIN_X[1] * 1e3:.2f}, "
          f"z {WIN_Z[0] * 1e3:.2f}..{WIN_Z[1] * 1e3:.2f} mm, in the band")

    off = np.zeros(len(sizes) + 1, dtype=np.int64)
    np.cumsum(np.asarray(sizes, dtype=np.int64), out=off[1:])
    nrm = np.zeros((len(ix), 3))
    area = np.zeros(len(ix))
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

    p = M.Patch("delivered", cent[ix], unit, area)
    r = M.cells_across(p, 0, CHANNEL, band=BAND)
    print()
    print("DELIVERED, chord scan, same code as the new meshes")
    if r["median_m"] is None:
        print("  " + r["why"])
    else:
        print(f"  {r['walls']} wall clusters, {len(r['widths_m'])} channel gaps")
        print(f"  median {r['median_m'] * 1e6:.4f} um   CV {r['cv'] * 100:.2f}%   "
              f"{len(r['modes'])} population(s)")
        for m, share in r["modes"]:
            print(f"    mode {m * 1e6:9.4f} um  {share * 100:5.1f}% of the passages")
        w = np.array(r["widths_m"]) * 1e6
        print(f"  widths: min {w.min():.3f}  max {w.max():.3f}  spread {w.max() - w.min():.3f} um")

    # the same scan on the new three-region mesh, in ITS window
    print()
    print("NEW (three regions), chord scan, same code")
    q = M.patch_geometry(Path("/home/rehaan/af/tri4") / "constant" / "fluid" / "polyMesh",
                         "fluid_to_solid")
    rn = M.cells_across(q, 0, CHANNEL, band=BAND)
    if rn["median_m"] is None:
        print("  " + rn["why"])
    else:
        print(f"  {rn['walls']} wall clusters, {len(rn['widths_m'])} channel gaps")
        print(f"  median {rn['median_m'] * 1e6:.4f} um   CV {rn['cv'] * 100:.2f}%   "
              f"{len(rn['modes'])} population(s)")
        w = np.array(rn["widths_m"]) * 1e6
        print(f"  widths: min {w.min():.3f}  max {w.max():.3f}  spread {w.max() - w.min():.3f} um")
    print()
    print(f"the CAD channel, for reference: {CHANNEL * 1e6:.2f} um")


if __name__ == "__main__":
    main()
