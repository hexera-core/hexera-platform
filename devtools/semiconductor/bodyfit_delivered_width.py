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


def window_geometry(ix, pts, sizes, conn, off):
    """Unit normal and area of the indexed faces `ix`, by `measure.face_geometry`.

    THE NEWELL SUM IS NOT WRITTEN HERE. It is `measure.face_geometry`, the same arithmetic
    `patch_geometry` and `internal_faces` read the engine's own meshes with, which matters most in
    this script: the delivered side is measured off the boundary index and the new side by
    `M.patch_geometry`, and the whole point of the comparison below is that both sides go through
    ONE instrument. A second copy of the Newell sum here would make it two again.

    THE GATHER IS WHY THERE IS ANY CODE AT ALL. `face_geometry` takes a CONTIGUOUS face range, and
    a window out of a boundary index is a scattered set, so the selected faces' vertices are packed
    into one array first and the helper is handed that with an identity connectivity. `off[k] + q`
    is exactly the slice `conn[off[k]:off[k + 1]]` the per-face loop here used to read, so no
    arithmetic happens in the gather.

    MEASURED against that loop, 2026-12-02 in WSL on the delivered fluid boundary index,
    16,622,416 faces, over this script's 40,000-face window and the two other scripts' windows: the
    area vector, the unit normal and the area are identical by `np.array_equal` in every case. Two
    runs, because the spread is wide: on this window 0.3696 to 0.4219 s at 94,806 to 108,226
    faces/s for the loop against 0.0098 to 0.0121 s at 3.30 M to 4.10 M faces/s here, 30.5x to
    43.3x. The whole script goes 0.90 to 0.98 s to 0.51 to 0.54 s, three runs each, back to back
    on one `measure.py`.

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
    unit, area = window_geometry(ix, pts, sizes, conn, off)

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
