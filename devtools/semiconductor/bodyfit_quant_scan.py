#!/usr/bin/env python3
"""Is the delivered mesh's channel quantisation real, and where?

The figure on record - one 100.6 um channel coming out as three populations at 88.014 / 110.017 /
132.021 um - is the central evidence for the route change. In the one window measured today it does
NOT reproduce: median 100.5996 um, CV 0.05%, ONE population, spread 0.101 um, which is tighter than
the new mesh in its own window.

Three possibilities, and only a scan can separate them:

  the defect is LOCALISED, and this window happens to sit where the lattice aligns
  the figure belongs to a DIFFERENT mesh - the register says 22.0035 um appears in no manifest and
    the delivered cell is 25.1578 um, so 88/110/132 may be from an earlier 22 um run
  the figure was overstated

So scan many windows across the fin field and report the width distribution of each.

Read-only on the delivered boundary index.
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
#: The fin field, measured: 57.71 x 50.01 mm from a centroid histogram of the band.
FIELD_X = (-0.0058, 0.0520)
FIELD_Z = (0.0170, 0.0670)
WIN = 5.0e-3          # 5 mm of x per window: about 25 channels
Z_SLAB = 1.0e-3       # a 1 mm slab in z, so one scan line per window


def main():
    meta = json.load(open(IDX / "meta.json"))
    nf = int(meta["n_faces"])
    pts = np.memmap(IDX / "points.f32", dtype="<f4", mode="r").reshape(-1, 3)
    sizes = np.asarray(np.memmap(IDX / "sizes.u8", dtype=np.uint8, mode="r")[:nf], dtype=np.int64)
    conn = np.memmap(IDX / "conn.u32", dtype="<u4", mode="r")
    cent = np.asarray(np.memmap(IDX / "centroids.f32", dtype="<f4",
                                mode="r").reshape(nf, 3), dtype=float)
    off = np.zeros(nf + 1, dtype=np.int64)
    np.cumsum(sizes, out=off[1:])

    inband = (cent[:, 1] >= BAND[0]) & (cent[:, 1] <= BAND[1])
    print(f"delivered index: {nf:,} faces, {int(inband.sum()):,} in the band")
    print()
    print(f"{'x window, mm':<18} {'z slab, mm':<14} {'faces':>8} {'gaps':>5} "
          f"{'median um':>10} {'CV %':>7} {'modes':>6} {'spread um':>10}")

    allw = []
    nx = int((FIELD_X[1] - FIELD_X[0]) / WIN)
    nz = 4
    for i in range(nx):
        x0 = FIELD_X[0] + i * WIN
        x1 = x0 + WIN
        for j in range(nz):
            z0 = FIELD_Z[0] + j * (FIELD_Z[1] - FIELD_Z[0]) / nz
            z1 = z0 + Z_SLAB
            sel = (inband & (cent[:, 0] >= x0) & (cent[:, 0] <= x1)
                   & (cent[:, 2] >= z0) & (cent[:, 2] <= z1))
            ix = np.nonzero(sel)[0]
            if len(ix) < 200:
                continue
            nrm = np.zeros((len(ix), 3))
            area = np.zeros(len(ix))
            for k, f in enumerate(ix):
                v = np.asarray(pts[np.asarray(conn[off[f]:off[f + 1]], dtype=np.int64)],
                               dtype=float)
                n = np.zeros(3)
                for q in range(len(v)):
                    a, b = v[q], v[(q + 1) % len(v)]
                    n[0] += (a[1] - b[1]) * (a[2] + b[2])
                    n[1] += (a[2] - b[2]) * (a[0] + b[0])
                    n[2] += (a[0] - b[0]) * (a[1] + b[1])
                nrm[k] = 0.5 * n
                area[k] = np.linalg.norm(nrm[k])
            u = nrm / np.where(area[:, None] > 0, area[:, None], 1.0)
            p = M.Patch("d", cent[ix], u, area)
            r = M.cells_across(p, 0, CHANNEL, band=BAND, tol_frac=0.45)
            if r["median_m"] is None:
                continue
            w = np.array(r["widths_m"]) * 1e6
            allw.append(w)
            print(f"{x0 * 1e3:7.2f}..{x1 * 1e3:<9.2f} {z0 * 1e3:6.2f}..{z1 * 1e3:<6.2f} "
                  f"{len(ix):>8,} {len(w):>5} {r['median_m'] * 1e6:>10.4f} "
                  f"{r['cv'] * 100:>7.2f} {len(r['modes']):>6} {w.max() - w.min():>10.3f}")

    if allw:
        W = np.concatenate(allw)
        print()
        print(f"EVERY window pooled: {len(W):,} channel gaps")
        print(f"  median {np.median(W):.4f} um   mean {W.mean():.4f}   CV {100 * W.std() / W.mean():.2f}%")
        print(f"  min {W.min():.3f}   max {W.max():.3f}   spread {W.max() - W.min():.3f} um")
        hist, edges = np.histogram(W, bins=np.arange(70, 145, 2.0))
        for h, e in zip(hist, edges):
            if h:
                print(f"    {e:6.1f}-{e + 2:5.1f} um : {h:6,}  {100 * h / len(W):5.2f}%")
        print()
        print("the figure on record was 88.014 (36.1%) / 110.017 (52.7%) / 132.021 um (6.4%)")
        print(f"the CAD channel is {CHANNEL * 1e6:.2f} um")


if __name__ == "__main__":
    main()
